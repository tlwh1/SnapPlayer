"""YouTube 탐색·검색 API 및 선택적 OAuth 계정 연동 라우터 회귀 테스트."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient


client = TestClient(__import__("server").app, base_url="http://127.0.0.1:4900", client=("127.0.0.1", 50000))


def _reset_yt_account_state(monkeypatch, tmp_path: Path, client_config: dict | None = None) -> Path:
    from api.routers import youtube_account as ya
    from core.service.youtube_subscription_feed import subscription_feed_service

    token_path = tmp_path / "youtube-account.dpapi"
    monkeypatch.setattr(ya, "TOKEN_PATH", token_path)
    monkeypatch.setattr(ya, "_pending", None)
    monkeypatch.setattr(ya, "_token", None)
    monkeypatch.setattr(ya, "_loaded", False)
    monkeypatch.setattr(ya, "_message", "")
    monkeypatch.setattr(ya, "_pages", {})
    subscription_feed_service.clear_cache()
    if client_config is None:
        monkeypatch.setattr(ya, "_client", lambda: None)
    else:
        monkeypatch.setattr(ya, "_client", lambda: client_config)
    monkeypatch.setattr(ya, "_protect", lambda data, decrypt=False: data)
    return token_path


def test_youtube_account_client_config_validation(tmp_path: Path, monkeypatch) -> None:
    from api.routers import youtube_account as ya

    cfg_file = tmp_path / "oauth.json"
    monkeypatch.setenv("SNAPPLAYER_YOUTUBE_OAUTH_CLIENT_FILE", str(cfg_file))

    cfg_file.write_text(json.dumps({"installed": {"client_id": "invalid.example", "client_secret": "sec"}}), encoding="utf-8")
    assert ya._client() is None

    cfg_file.write_text(
        json.dumps({"installed": {"client_id": "demo-app.apps.googleusercontent.com", "client_secret": "sec-123"}}),
        encoding="utf-8",
    )
    loaded = ya._client()
    assert loaded is not None
    assert loaded["client_id"] == "demo-app.apps.googleusercontent.com"


def test_youtube_account_oauth_pkce_flow_refresh_and_disconnect(tmp_path: Path, monkeypatch) -> None:
    from api.routers import youtube_account as ya

    cfg = {"client_id": "demo-client.apps.googleusercontent.com", "client_secret": "demo-secret"}
    token_path = _reset_yt_account_state(monkeypatch, tmp_path, client_config=cfg)

    status_unconn = client.get("/api/youtube-account/status")
    assert status_unconn.status_code == 200
    assert status_unconn.json() == {
        "configured": True,
        "connected": False,
        "pending": False,
        "message": "",
        "channel_name": "",
    }

    opened_urls: list[str] = []
    monkeypatch.setattr(ya.webbrowser, "open", lambda url: opened_urls.append(url) or True)
    conn_resp = client.post("/api/youtube-account/connect")
    assert conn_resp.status_code == 200
    assert conn_resp.json() == {"pending": True}
    assert len(opened_urls) == 1

    qs = parse_qs(urlparse(opened_urls[0]).query)
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["scope"] == [ya.SCOPE]
    state_val = qs["state"][0]

    bad_cb = client.get("/api/youtube-account/callback", params={"state": "wrong", "code": "abc"})
    assert bad_cb.status_code == 200
    assert bad_cb.headers["cache-control"] == "no-store"
    assert "만료되었거나 올바르지 않습니다" in bad_cb.text

    post_calls: list[tuple[str, dict]] = []

    class FakeResponse:
        def __init__(self, status_code: int, body: dict):
            self.status_code = status_code
            self._body = body
            self.is_success = 200 <= status_code < 300

        def raise_for_status(self) -> None:
            if not self.is_success:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> dict:
            return self._body

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def post(self, url: str, data: dict | None = None, **kwargs):
            post_calls.append((url, data or {}))
            if "revoke" in url:
                return FakeResponse(200, {})
            if (data or {}).get("grant_type") == "refresh_token":
                return FakeResponse(200, {"access_token": "tok-refreshed", "expires_in": 3600})
            return FakeResponse(200, {"access_token": "tok-1", "refresh_token": "ref-1", "expires_in": 3600})

        async def get(self, url: str, params: dict | None = None, headers: dict | None = None, **kwargs):
            if "channels" in url:
                return FakeResponse(200, {"items": [{"snippet": {"title": "My Channel"}}]})
            return FakeResponse(
                200,
                {
                    "items": [
                        {
                            "snippet": {
                                "resourceId": {"channelId": "UC1234567890123456789012"},
                                "title": "Tech Talks",
                                "thumbnails": {"default": {"url": "https://yt.example/avatar.jpg"}},
                            }
                        }
                    ],
                    "nextPageToken": "NEXT_2",
                },
            )

    monkeypatch.setattr(ya.httpx, "AsyncClient", FakeAsyncClient)

    ok_cb = client.get("/api/youtube-account/callback", params={"state": state_val, "code": "auth-code-1"})
    assert ok_cb.status_code == 200
    assert "연결했습니다" in ok_cb.text
    assert ya._token is not None and ya._token["channel_name"] == "My Channel"
    if ya.sys.platform == "win32":
        assert token_path.is_file()

    # 이미 연결된 상태에서 connect 재호출 시 409 거부
    assert client.post("/api/youtube-account/connect").status_code == 409

    # 만료 직전 토큰은 subscriptions 조회 시 자동으로 refresh_token 갱신 수행
    ya._token["expires_at"] = time.time() - 10
    subs = client.get("/api/youtube-account/subscriptions")
    assert subs.status_code == 200
    assert subs.json() == {
        "channels": [
            {
                "key": "channel/UC1234567890123456789012",
                "name": "Tech Talks",
                "avatar": "https://yt.example/avatar.jpg",
            }
        ],
        "cursor": "NEXT_2",
    }
    assert any(d.get("grant_type") == "refresh_token" for _, d in post_calls)

    # 연결 해제 시 토큰 초기화 및 revoke 호출
    disc = client.post("/api/youtube-account/disconnect")
    assert disc.status_code == 200
    assert disc.json() == {"connected": False, "revoked": True}
    assert ya._token is None


def test_youtube_channel_uploads_and_search_validation_and_bounds(monkeypatch) -> None:
    import server
    from api.routers import media

    assert client.get("/api/media/youtube/channel-uploads", params={"channel": "https://evil.example"}).status_code == 400
    assert client.get("/api/media/youtube/search", params={"q": "   "}).status_code == 400

    monkeypatch.setattr(server.youtube_resolver, "resolve_yt_dlp_bin", lambda: "yt-dlp")
    monkeypatch.setattr(
        media,
        "_channel_feed_dates",
        lambda channel_id, _bucket: {"dQw4w9WgXcQ": "2026-11-30T10:00:00+00:00"} if channel_id == "UCuAXFkgsw1L7xaCfnd5JJOw" else {},
    )

    def fake_run(cmd, **kwargs):
        url = cmd[-1]
        if url.startswith("ytsearch"):
            entries = [
                {"id": f"vid000000{idx:02d}", "title": f"Result {idx}", "channel": "Demo", "duration": 120}
                for idx in range(25)
            ]
            entries.append({"id": "invalid_short", "title": "Skip Me"})
            return SimpleNamespace(returncode=0, stdout=json.dumps({"entries": entries}))
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "channel_id": "UCuAXFkgsw1L7xaCfnd5JJOw",
                    "entries": [
                        {"id": "dQw4w9WgXcQ", "title": "Sample Upload", "duration": 212, "view_count": 1000},
                        {"id": "bad_id", "title": "Invalid"},
                    ],
                }
            ),
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    uploads = client.get("/api/media/youtube/channel-uploads", params={"channel": "@DemoChannel", "tab": "videos"})
    assert uploads.status_code == 200
    assert uploads.json() == {
        "entries": [
            {
                "id": "dQw4w9WgXcQ",
                "title": "Sample Upload",
                "duration": 212,
                "view_count": 1000,
                "timestamp": None,
                "upload_date": None,
                "published_at": "2026-11-30T10:00:00+00:00",
            }
        ]
    }

    search_resp = client.get("/api/media/youtube/search", params={"q": "python tutorial", "page": 1})
    assert search_resp.status_code == 200
    search_data = search_resp.json()
    assert len(search_data["entries"]) == 20
    assert search_data["has_more"] is True


def test_youtube_subscription_feed_batch_rss_enrichment_and_cache(tmp_path: Path, monkeypatch) -> None:
    from api.routers import youtube_account as ya
    from core.service.youtube_subscription_feed import parse_iso8601_duration, pick_localized_title

    assert parse_iso8601_duration("PT13M39S") == 819
    assert parse_iso8601_duration("PT1H2M3S") == 3723
    assert parse_iso8601_duration("invalid") is None
    assert pick_localized_title({"ko": {"title": "한국어 제목"}, "en": {"title": "English"}}, "ko-KR") == "한국어 제목"
    assert pick_localized_title({"en": {"title": "English"}}, "ko") is None

    cfg = {"client_id": "demo-client.apps.googleusercontent.com", "client_secret": "demo-secret"}
    _reset_yt_account_state(monkeypatch, tmp_path, client_config=cfg)

    # 미연결 상태에서는 401 반환
    unauth = client.post(
        "/api/youtube-account/subscription-feed",
        json={"channel_ids": ["channel/UC1111111111111111111111"]},
    )
    assert unauth.status_code == 401

    ya._token = {
        "client_id": cfg["client_id"],
        "access_token": "tok-live",
        "refresh_token": "ref-live",
        "expires_at": time.time() + 3600,
        "channel_name": "My Channel",
    }

    rss_ch1 = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <yt:videoId>vidShort001</yt:videoId>
    <title>Quick Short</title>
    <link rel="alternate" href="https://www.youtube.com/shorts/vidShort001"/>
    <published>2026-12-01T08:00:00+00:00</published>
    <media:group><media:community><media:statistics views="1200"/></media:community></media:group>
  </entry>
  <entry>
    <yt:videoId>bad</yt:videoId>
    <title>Skip Invalid</title>
  </entry>
</feed>"""
    rss_ch2 = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <yt:videoId>vidLong0002</yt:videoId>
    <title>Deep Dive</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=vidLong0002"/>
    <published>2026-12-01T06:00:00+00:00</published>
    <media:group><media:community><media:statistics views="5000"/></media:community></media:group>
  </entry>
</feed>"""

    rss_calls: list[str] = []
    videos_api_calls: list[str] = []

    class FakeResponse:
        def __init__(self, status_code: int, *, content: bytes = b"", body: dict | None = None):
            self.status_code = status_code
            self.content = content
            self._body = body or {}
            self.is_success = 200 <= status_code < 300

        def raise_for_status(self) -> None:
            if not self.is_success:
                raise ya.httpx.HTTPStatusError("err", request=None, response=self)

        def json(self) -> dict:
            return self._body

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def get(self, url: str, params: dict | None = None, headers: dict | None = None, **kwargs):
            params = params or {}
            if "feeds/videos.xml" in url:
                cid = params["channel_id"]
                rss_calls.append(cid)
                if cid == "UC1111111111111111111111":
                    return FakeResponse(200, content=rss_ch1)
                if cid == "UC2222222222222222222222":
                    return FakeResponse(200, content=rss_ch2)
                return FakeResponse(503)
            if "googleapis.com/youtube/v3/videos" in url:
                videos_api_calls.append(params["id"])
                return FakeResponse(
                    200,
                    body={
                        "items": [
                            {
                                "id": "vidShort001",
                                "contentDetails": {"duration": "PT42S"},
                                "statistics": {"viewCount": "1500"},
                                "snippet": {"publishedAt": "2026-12-01T08:00:00Z"},
                            },
                            {
                                "id": "vidLong0002",
                                "contentDetails": {"duration": "PT19M01S"},
                                "statistics": {"viewCount": "5400"},
                                "snippet": {"publishedAt": "2026-12-01T06:00:00Z"},
                                "localizations": {"ko": {"title": "심층 분석"}, "en": {"title": "Deep Dive"}},
                            },
                        ]
                    },
                )
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(ya.httpx, "AsyncClient", FakeAsyncClient)

    channels = [
        "channel/UC1111111111111111111111",
        "channel/UC2222222222222222222222",
        "channel/UC3333333333333333333333",
        "invalid-channel",
    ]
    resp = client.post("/api/youtube-account/subscription-feed", json={"channel_ids": channels, "refresh": False})
    assert resp.status_code == 200
    body = resp.json()
    assert body["channels_checked"] == 3
    assert body["failed_channels"] == 1
    assert body["failed_channel_keys"] == ["channel/UC3333333333333333333333"]
    assert body["cached"] is False
    assert len(videos_api_calls) == 1
    assert [e["id"] for e in body["entries"]] == ["vidShort001", "vidLong0002"]
    assert body["entries"][0]["type"] == "shorts"
    assert body["entries"][0]["duration"] == 42
    assert body["entries"][0]["view_count"] == 1500
    assert body["entries"][1]["type"] == "videos"
    assert body["entries"][1]["duration"] == 1141

    # 동일 채널 묶음 재요청 시 서버 캐시 적중으로 외부 호출 없음
    prev_rss_count = len(rss_calls)
    prev_api_count = len(videos_api_calls)
    cached_resp = client.post("/api/youtube-account/subscription-feed", json={"channel_ids": channels[:3], "refresh": False})
    assert cached_resp.status_code == 200
    assert cached_resp.json()["cached"] is True
    assert len(rss_calls) == prev_rss_count
    assert len(videos_api_calls) == prev_api_count

    # 선호 언어(ko) 지정 시 공식 다국어 제목 적용 및 별도 캐시 키 사용
    ko_resp = client.post(
        "/api/youtube-account/subscription-feed",
        json={"channel_ids": channels[:3], "refresh": False, "preferred_lang": "ko"},
    )
    assert ko_resp.status_code == 200
    ko_entries = ko_resp.json()["entries"]
    assert ko_entries[1]["title"] == "심층 분석"
    assert ko_entries[1]["original_title"] == "Deep Dive"
    assert ko_entries[0]["title"] == "Quick Short"
