"""YouTube 스토리보드 추출/프록시 및 로컬 -skip_frame nokey 타일 생성 회귀 테스트."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from core.infra.media.storyboard_extractor import LocalStoryboardService, compute_storyboard_sampling
from core.infra.media.youtube_formats import (
    YouTubeStreamInfo,
    _extract_storyboard_spec,
    is_valid_storyboard_url,
)


def test_extract_storyboard_spec_selects_hybrid_resolution_and_builds_public_proxy_urls() -> None:
    short_formats = [
        {
            "format_id": "sb3",
            "ext": "mhtml",
            "vcodec": "images",
            "width": 48,
            "height": 27,
            "rows": 10,
            "columns": 10,
            "fps": 0.2,
            "fragments": [{"url": "https://i.ytimg.com/sb/abc123def45/storyboard3_L0/default.jpg", "duration": 135.0}],
        },
        {
            "format_id": "sb1",
            "ext": "mhtml",
            "vcodec": "images",
            "width": 160,
            "height": 90,
            "rows": 5,
            "columns": 5,
            "fps": 0.2,
            "fragments": [
                {"url": "https://i.ytimg.com/sb/abc123def45/storyboard3_L2/M0.jpg?sqp=1", "duration": 125.0},
                {"url": "https://i.ytimg.com/sb/abc123def45/storyboard3_L2/M1.jpg?sqp=2", "duration": 10.0},
            ],
        },
        {
            "format_id": "sb0",
            "ext": "mhtml",
            "vcodec": "images",
            "width": 320,
            "height": 180,
            "rows": 3,
            "columns": 3,
            "fps": 0.2,
            "fragments": [
                {"url": "https://i.ytimg.com/sb/abc123def45/storyboard3_L3/M0.jpg?sqp=3", "duration": 45.0},
                {"url": "https://i.ytimg.com/sb/abc123def45/storyboard3_L3/M1.jpg?sqp=4", "duration": 45.0},
                {"url": "https://i.ytimg.com/sb/abc123def45/storyboard3_L3/M2.jpg?sqp=5", "duration": 45.0},
            ],
        },
    ]

    # 30분 이하 영상은 선명한 sb0(320x180) 우선 선택
    spec_short = _extract_storyboard_spec(short_formats, duration_sec=135.0)
    assert spec_short is not None
    assert spec_short["frame_width"] == 320
    assert spec_short["frame_height"] == 180
    assert len(spec_short["sheets"]) == 3
    assert spec_short["sheets"][0]["count"] == 9
    assert spec_short["sheets"][2]["start_sec"] == 90.0
    assert spec_short["sheets"][2]["end_sec"] == 135.0

    # 30분 초과 초장편은 시트 수가 적은 sb1(160x90) 우선 선택
    long_formats = [
        {
            "format_id": "sb1",
            "ext": "mhtml",
            "vcodec": "images",
            "width": 160,
            "height": 90,
            "rows": 5,
            "columns": 5,
            "fps": 0.05,
            "fragments": [{"url": "https://i.ytimg.com/sb/long0000001/storyboard3_L2/M0.jpg", "duration": 2400.0}],
        },
        {
            "format_id": "sb0",
            "ext": "mhtml",
            "vcodec": "images",
            "width": 320,
            "height": 180,
            "rows": 3,
            "columns": 3,
            "fps": 0.05,
            "fragments": [
                {"url": f"https://i.ytimg.com/sb/long0000001/storyboard3_L3/M{i}.jpg", "duration": 180.0}
                for i in range(14)
            ],
        },
    ]
    spec_long = _extract_storyboard_spec(long_formats, duration_sec=2400.0)
    assert spec_long is not None
    assert spec_long["frame_width"] == 160
    assert spec_long["frame_height"] == 90

    info = YouTubeStreamInfo(
        video_id="abc123def45",
        webpage_url="https://www.youtube.com/watch?v=abc123def45",
        title="Demo",
        duration_sec=135.0,
        playback_url="https://example.invalid/video.mp4",
        audio_url="https://example.invalid/audio.m4a",
        storyboard=spec_short,
    )
    pub = info.public_storyboard()
    assert pub is not None
    assert pub["kind"] == "youtube"
    assert pub["status"] == "ready"
    assert pub["sheets"][0]["url"].startswith("/api/media/youtube-storyboard?")
    assert "i.ytimg.com" not in pub["sheets"][0]["url"]


def test_storyboard_url_validator_blocks_untrusted_hosts() -> None:
    assert is_valid_storyboard_url("https://i.ytimg.com/sb/xyz/storyboard3_L2/M0.jpg") is True
    assert is_valid_storyboard_url("https://i9.ytimg.com/sb/xyz/M0.jpg") is True
    assert is_valid_storyboard_url("https://evil.example/sb.jpg") is False
    assert is_valid_storyboard_url("http://127.0.0.1:4900/internal") is False
    assert is_valid_storyboard_url("file:///c:/secret.jpg") is False


def test_youtube_storyboard_resolve_and_proxy_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.routers.media as media_router
    import server

    upstream_jpg = b"\xff\xd8\xff\xe0MOCK_STORYBOARD_SHEET"
    info = YouTubeStreamInfo(
        video_id="sbDemo00001",
        webpage_url="https://www.youtube.com/watch?v=sbDemo00001",
        title="Storyboard Demo",
        duration_sec=120.0,
        playback_url="https://rr1.googlevideo.com/v.mp4",
        audio_url="https://rr1.googlevideo.com/a.m4a",
        storyboard={
            "frame_width": 160,
            "frame_height": 90,
            "sheets": [
                {
                    "url": "https://i.ytimg.com/sb/sbDemo00001/storyboard3_L2/M0.jpg",
                    "cols": 5,
                    "rows": 5,
                    "count": 24,
                    "start_sec": 0.0,
                    "end_sec": 120.0,
                }
            ],
        },
    )
    with media_router._storyboard_cache_lock:
        media_router._storyboard_sheet_cache.clear()

    monkeypatch.setattr(server.youtube_resolver, "resolve", lambda url, **_kwargs: info)
    monkeypatch.setattr(server.youtube_resolver, "start_audio_prefetch", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(server.youtube_resolver, "inspect_subtitle_tracks", lambda *_args, **_kwargs: {})

    fetch_calls = 0

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url: str, headers=None):
            nonlocal fetch_calls
            fetch_calls += 1
            assert url == "https://i.ytimg.com/sb/sbDemo00001/storyboard3_L2/M0.jpg"
            return SimpleNamespace(
                status_code=200,
                content=upstream_jpg,
                headers={"content-type": "image/jpeg"},
            )

    monkeypatch.setattr(media_router.httpx, "AsyncClient", _FakeAsyncClient)

    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        res_meta = client.get(
            "/api/media/youtube/resolve",
            params={"url": "https://www.youtube.com/watch?v=sbDemo00001"},
        )
        assert res_meta.status_code == 200
        body = res_meta.json()
        assert body["storyboard"]["kind"] == "youtube"
        assert body["storyboard"]["sheets"][0]["count"] == 24

        sheet_res_1 = client.get(body["storyboard"]["sheets"][0]["url"])
        assert sheet_res_1.status_code == 200
        assert sheet_res_1.content == upstream_jpg
        assert fetch_calls == 1

        # 두 번째 요청은 인메모리 캐시 히트로 업스트림 재조회 생략
        sheet_res_2 = client.get(body["storyboard"]["sheets"][0]["url"])
        assert sheet_res_2.status_code == 200
        assert fetch_calls == 1

        bad_sheet = client.get(
            "/api/media/youtube-storyboard",
            params={"url": "https://www.youtube.com/watch?v=sbDemo00001", "sheet": 9},
        )
        assert bad_sheet.status_code == 404


def test_local_storyboard_service_and_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe") or "ffprobe"
    if not ffmpeg:
        pytest.skip("ffmpeg 미설치 환경")

    mp4_path = tmp_path / "local_demo.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x224466:s=320x180:d=12:r=10",
            "-g",
            "10",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(mp4_path),
        ],
        check=True,
        timeout=30,
    )

    audio_path = tmp_path / "audio_only.mp3"
    audio_path.write_bytes(b"ID3test")

    import server

    svc = LocalStoryboardService(tmp_path / "sb_cache", ffmpeg_bin=ffmpeg, ffprobe_bin=ffprobe)
    monkeypatch.setattr(server, "storyboard_service", svc)

    try:
        with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
            audio_res = client.get("/api/media/local-storyboard", params={"path": str(audio_path), "duration": 10.0})
            assert audio_res.status_code == 200
            assert audio_res.json()["status"] == "unavailable"

            ready_body = None
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                r = client.get("/api/media/local-storyboard", params={"path": str(mp4_path), "duration": 12.0})
                assert r.status_code == 200
                data = r.json()
                if data["status"] == "ready":
                    ready_body = data
                    break
                assert data["status"] == "generating"
                time.sleep(0.1)

            assert ready_body is not None
            assert ready_body["kind"] == "local"
            assert ready_body["frame_width"] == 176
            assert 98 <= ready_body["frame_height"] <= 102
            assert len(ready_body["sheets"]) == 1
            assert ready_body["sheets"][0]["count"] >= 4

            sheet_res = client.get(ready_body["sheets"][0]["url"])
            assert sheet_res.status_code == 200
            assert sheet_res.content.startswith(b"\xff\xd8")
    finally:
        svc.shutdown()


def test_compute_storyboard_sampling_caps_long_videos() -> None:
    frames_short, _ = compute_storyboard_sampling(15.0)
    frames_hour, _ = compute_storyboard_sampling(3600.0)
    assert 4 <= frames_short <= 25
    assert frames_hour == 150
