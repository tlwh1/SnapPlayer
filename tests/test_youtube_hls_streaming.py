"""유튜브 HLS(.m3u8) 매니페스트 재작성, SSRF 차단 및 세그먼트 프록시 통합 테스트."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import server
from config import AppSettings
from core.infra.media.hls_proxy import YouTubeHlsProxy, validate_hls_upstream_url
from core.infra.media.youtube_resolver import YouTubeResolver, YouTubeStreamInfo


SAMPLE_MASTER_M3U8 = """#EXTM3U
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MEDIA:URI="https://manifest.googlevideo.com/api/manifest/hls_playlist/xtags/acont%3Ddubbed-auto:lang%3Dar/index.m3u8",TYPE=AUDIO,GROUP-ID="234",LANGUAGE="ar",NAME="العربية - dubbed-auto",DEFAULT=NO,AUTOSELECT=YES
#EXT-X-MEDIA:URI="https://manifest.googlevideo.com/api/manifest/hls_playlist/xtags/acont%3Ddubbed-auto:lang%3Dja/index.m3u8",TYPE=AUDIO,GROUP-ID="234",LANGUAGE="ja",NAME="日本語 - dubbed-auto",DEFAULT=NO,AUTOSELECT=YES
#EXT-X-MEDIA:URI="https://manifest.googlevideo.com/api/manifest/hls_playlist/xtags/acont%3Doriginal:lang%3Den-US/index.m3u8",TYPE=AUDIO,GROUP-ID="234",LANGUAGE="en-US",NAME="American English - original",YT-EXT-AUDIO-CONTENT-ID="en-US.4",DEFAULT=NO,AUTOSELECT=YES
#EXT-X-MEDIA:URI="https://manifest.googlevideo.com/api/manifest/hls_playlist/low/orig/index.m3u8",TYPE=AUDIO,GROUP-ID="233",LANGUAGE="en-US",NAME="American English - original",DEFAULT=NO,AUTOSELECT=YES
#EXT-X-MEDIA:URI="https://manifest.googlevideo.com/api/manifest/hls_timedtext_playlist/en/index.m3u8",TYPE=SUBTITLES,GROUP-ID="subs",LANGUAGE="en",NAME="English"
#EXT-X-STREAM-INF:BANDWIDTH=310000,CODECS="avc1.4D4015,mp4a.40.5",RESOLUTION=426x240,FRAME-RATE=30,AUDIO="233"
https://manifest.googlevideo.com/api/manifest/hls_playlist/240_233/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=395000,CODECS="avc1.4D4015,mp4a.40.2",RESOLUTION=426x240,FRAME-RATE=30,AUDIO="234"
https://manifest.googlevideo.com/api/manifest/hls_playlist/240_234/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=3600000,CODECS="vp09.00.40.08,mp4a.40.2",RESOLUTION=1920x1080,FRAME-RATE=30,AUDIO="234"
https://manifest.googlevideo.com/api/manifest/hls_playlist/1080_vp9/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=4690000,CODECS="avc1.640028,mp4a.40.2",RESOLUTION=1920x1080,FRAME-RATE=30,AUDIO="234"
https://manifest.googlevideo.com/api/manifest/hls_playlist/1080_avc1/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=18850000,CODECS="vp09.00.50.08,mp4a.40.2",RESOLUTION=3840x2160,FRAME-RATE=30,AUDIO="234"
https://manifest.googlevideo.com/api/manifest/hls_playlist/2160_vp9/index.m3u8
"""


def test_resolver_extracts_hls_manifest_and_variants(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    payload = {
        "id": "hlsVid12345",
        "title": "HLS Sample",
        "duration": 600.0,
        "language": "en-US",
        "formats": [
            {
                "format_id": "18",
                "ext": "mp4",
                "vcodec": "avc1.42001E",
                "acodec": "mp4a.40.2",
                "protocol": "https",
                "height": 360,
                "url": "https://rr1.googlevideo.com/18.mp4",
            },
            {
                "format_id": "139",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.5",
                "protocol": "https",
                "abr": 48.0,
                "language": "en-US",
                "format_note": "English original",
                "url": "https://rr1.googlevideo.com/139.m4a",
            },
            {
                "format_id": "234-9",
                "ext": "mp4",
                "vcodec": "none",
                "acodec": "none",
                "protocol": "m3u8_native",
                "language": "ja",
                "format_note": "Japanese - dubbed-auto",
                "url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/234-ja/index.m3u8",
                "manifest_url": "https://manifest.googlevideo.com/api/manifest/hls_variant/master.m3u8",
            },
            {
                "format_id": "234-18",
                "ext": "mp4",
                "vcodec": "none",
                "acodec": "none",
                "protocol": "m3u8_native",
                "language": "en-US",
                "format_note": "American English - original",
                "url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/234-orig/index.m3u8",
                "manifest_url": "https://manifest.googlevideo.com/api/manifest/hls_variant/master.m3u8",
            },
            {
                "format_id": "270",
                "ext": "mp4",
                "vcodec": "avc1.640028",
                "acodec": "none",
                "protocol": "m3u8_native",
                "height": 1080,
                "fps": 30,
                "tbr": 4200.0,
                "url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/270/index.m3u8",
                "manifest_url": "https://manifest.googlevideo.com/api/manifest/hls_variant/master.m3u8",
            },
            {
                "format_id": "313",
                "ext": "mp4",
                "vcodec": "vp09.00.50.08",
                "acodec": "none",
                "protocol": "m3u8_native",
                "height": 2160,
                "fps": 30,
                "tbr": 15000.0,
                "url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/313/index.m3u8",
                "manifest_url": "https://manifest.googlevideo.com/api/manifest/hls_variant/master.m3u8",
            },
        ],
    }
    resolver = YouTubeResolver(AppSettings(youtube_cache_dir=tmp_path / "yt_cache"))
    monkeypatch.setattr(resolver, "_run_yt_dlp_json", lambda url: payload)

    info = resolver.resolve("https://www.youtube.com/watch?v=hlsVid12345")
    assert info.has_hls() is True
    assert info.hls_manifest_url == "https://manifest.googlevideo.com/api/manifest/hls_variant/master.m3u8"
    assert info.hls_audio_url == "https://manifest.googlevideo.com/api/manifest/hls_playlist/234-orig/index.m3u8"
    assert [v["id"] for v in info.hls_variants] == ["2160p", "1080p"]
    assert info.language == "en-US"


def test_hls_proxy_rewrites_master_selects_original_audio_and_filters_dups() -> None:
    proxy = YouTubeHlsProxy()
    rewritten = proxy.rewrite_master_manifest(
        SAMPLE_MASTER_M3U8,
        video_id="hlsVid12345",
        base_url="https://manifest.googlevideo.com/api/manifest/hls_variant/master.m3u8",
        original_language="en-US",
    )

    assert "dubbed-auto" not in rewritten
    assert "TYPE=SUBTITLES" not in rewritten
    assert "American English - original" in rewritten
    assert "DEFAULT=YES,AUTOSELECT=YES" in rewritten
    assert "1080_avc1" not in rewritten
    assert "/api/media/youtube-hls/playlist?vid=hlsVid12345&tid=" in rewritten
    # 240p는 AUDIO="234"만 유지되고 AUDIO="233" 중복은 제거됨
    assert 'AUDIO="233"' not in rewritten
    # 1080p는 avc1.640028이 vp09보다 우선 선택됨
    assert 'CODECS="avc1.640028,mp4a.40.2"' in rewritten
    assert 'RESOLUTION=1920x1080' in rewritten
    assert 'RESOLUTION=3840x2160' in rewritten


def test_hls_proxy_rewrites_media_playlist_and_blocks_ssrf() -> None:
    proxy = YouTubeHlsProxy()
    playlist_text = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-MAP:URI="init.mp4"
#EXTINF:4.0,
https://rr7.googlevideo.com/seg0.ts
#EXTINF:4.0,
seg1.ts
"""
    rewritten = proxy.rewrite_media_playlist(
        playlist_text,
        video_id="hlsVid12345",
        base_url="https://manifest.googlevideo.com/api/manifest/hls_playlist/1080/index.m3u8",
    )
    assert "/api/media/youtube-hls/segment?vid=hlsVid12345&tid=" in rewritten
    assert "rr7.googlevideo.com" not in rewritten
    assert "init.mp4" not in rewritten

    for blocked in (
        "file:///C:/Windows/win.ini",
        "http://127.0.0.1:4900/secret",
        "http://localhost/admin",
        "http://192.168.0.1/router",
        "http://169.254.169.254/latest/meta-data/",
    ):
        with pytest.raises(HTTPException) as exc_info:
            validate_hls_upstream_url(blocked)
        assert exc_info.value.status_code in {400, 403}


def test_hls_endpoints_serve_master_playlist_and_segments_and_recover_403(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stale_info = YouTubeStreamInfo(
        video_id="hlsEndp1234",
        webpage_url="https://www.youtube.com/watch?v=hlsEndp1234",
        title="HLS Endpoint Demo",
        duration_sec=120.0,
        playback_url="https://rr1.googlevideo.com/blocked.mp4",
        audio_url="https://rr1.googlevideo.com/a.m4a",
        hls_manifest_url="https://manifest.googlevideo.com/stale/master.m3u8",
        hls_variants=[
            {
                "id": "1080p",
                "label": "1080p",
                "height": 1080,
                "fps": 30,
                "tbr": 4200.0,
                "has_audio": True,
                "vcodec": "avc1.640028",
                "ext": "m3u8",
                "format_id": "270",
                "url": "https://manifest.googlevideo.com/stale/1080.m3u8",
            }
        ],
        language="en-US",
    )
    fresh_info = YouTubeStreamInfo(
        video_id="hlsEndp1234",
        webpage_url="https://www.youtube.com/watch?v=hlsEndp1234",
        title="HLS Endpoint Demo",
        duration_sec=120.0,
        playback_url="https://rr1.googlevideo.com/blocked.mp4",
        audio_url="https://rr1.googlevideo.com/a.m4a",
        hls_manifest_url="https://manifest.googlevideo.com/fresh/master.m3u8",
        hls_variants=stale_info.hls_variants,
        language="en-US",
    )

    resolve_calls: list[bool] = []

    def fake_resolve(url: str, *, force_refresh: bool = False, **kwargs: Any) -> YouTubeStreamInfo:
        resolve_calls.append(force_refresh)
        return fresh_info if force_refresh else stale_info

    monkeypatch.setattr(server.youtube_resolver, "resolve", fake_resolve)
    monkeypatch.setattr(server.youtube_resolver, "start_audio_prefetch", lambda info: False)

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "stale/master.m3u8" in u:
            return httpx.Response(403, request=request)
        if "fresh/master.m3u8" in u:
            return httpx.Response(200, text=SAMPLE_MASTER_M3U8, request=request)
        if "1080_avc1/index.m3u8" in u:
            return httpx.Response(
                200,
                text="#EXTM3U\n#EXTINF:4.0,\nhttps://rr7.googlevideo.com/videoplayback/seg0.ts\n",
                request=request,
            )
        if "seg0.ts" in u:
            return httpx.Response(
                200,
                content=b"G\x40\x00\x10MPEGTS_DATA",
                headers={"content-type": "video/mp2t"},
                request=request,
            )
        return httpx.Response(404, request=request)

    orig_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: orig_async_client(**kwargs, transport=httpx.MockTransport(handler)),
    )

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    # 1) /resolve 응답에 hls_url 및 hls_available 포함 확인
    res_meta = client.get("/api/media/youtube/resolve", params={"url": stale_info.webpage_url})
    assert res_meta.status_code == 200
    meta = res_meta.json()
    assert meta["hls_available"] is True
    assert meta["hls_url"].startswith("/api/media/youtube-hls/master.m3u8?url=")

    # 2) master.m3u8 요청 시 403 -> force_refresh 후 정상 마스터 반환
    res_master = client.get(meta["hls_url"])
    assert res_master.status_code == 200
    assert res_master.headers.get("x-substream-stream-mode") == "hls-master"
    assert resolve_calls[-2:] == [False, True]
    playlist_urls = [ln for ln in res_master.text.splitlines() if ln.startswith("/api/media/youtube-hls/playlist")]
    assert playlist_urls

    # 3) 1080p 플레이리스트 -> 세그먼트 스트리밍까지 엔드투엔드 동작 확인 (playlist_urls: [240p, 1080p, 2160p])
    assert len(playlist_urls) == 3
    res_pl = client.get(playlist_urls[-2])
    assert res_pl.status_code == 200
    assert res_pl.headers.get("x-substream-stream-mode") == "hls-playlist"
    seg_urls = [ln for ln in res_pl.text.splitlines() if ln.startswith("/api/media/youtube-hls/segment")]
    assert len(seg_urls) == 1

    res_seg = client.get(seg_urls[0])
    assert res_seg.status_code == 200
    assert res_seg.headers.get("x-substream-stream-mode") == "hls-segment"
    assert res_seg.content == b"G\x40\x00\x10MPEGTS_DATA"
