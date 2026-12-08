"""유튜브 URL 해석 · HLS 스트리밍 · Range 프록시 · 스토리보드 · 미리보기 트랜스코딩 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_youtube_support.py]
# ══════════════════════════════════════════════════════════════════════════════

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

import server
from config import AppSettings
from core.domain.models import LivePlayerOptions, SubtitleSegment
from core.infra.ffmpeg_audio import FfmpegAudioExtractor
from core.infra.media.youtube_resolver import (
    YouTubeResolver,
    YouTubeStreamInfo,
    extract_youtube_video_id,
    is_remote_media_url,
    is_youtube_url,
    normalize_youtube_url,
    sanitize_media_title,
)
from core.infra.repository.session_state_repo import build_live_state_key
from core.service.live_player_service import LivePlayerManager


def test_youtube_url_parsing_variants() -> None:
    assert extract_youtube_video_id("https://www.youtube.com/watch?v=aqz-KE-bpKQ&list=PL123") == "aqz-KE-bpKQ"
    assert extract_youtube_video_id("https://youtu.be/aqz-KE-bpKQ?t=30") == "aqz-KE-bpKQ"
    assert extract_youtube_video_id("https://www.youtube.com/shorts/aqz-KE-bpKQ") == "aqz-KE-bpKQ"
    assert extract_youtube_video_id("https://m.youtube.com/live/aqz-KE-bpKQ") == "aqz-KE-bpKQ"
    assert extract_youtube_video_id("youtube.com/embed/aqz-KE-bpKQ") == "aqz-KE-bpKQ"
    assert normalize_youtube_url("https://youtu.be/aqz-KE-bpKQ?t=5") == "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    assert is_youtube_url("https://www.youtube.com/watch?v=aqz-KE-bpKQ") is True
    assert is_youtube_url(r"D:\Videos\movie.mp4") is False
    assert is_youtube_url("https://example.com/watch?v=1234567") is False
    assert is_remote_media_url("https://rr1.googlevideo.com/videoplayback") is True
    assert is_remote_media_url(Path("C:/temp/a.mp4")) is False


@pytest.mark.parametrize("endpoint,fallback_name,media_type", [
    ("youtube-stream", "ensure_local_playback", "video/mp4"),
    ("youtube-audio", "ensure_local_audio", "audio/mp4"),
])
def test_rejected_cdn_urls_fall_back_to_seekable_local_media(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, endpoint: str, fallback_name: str, media_type: str,
) -> None:
    info = YouTubeStreamInfo(
        video_id="aqz-KE-bpKQ", webpage_url="https://youtu.be/aqz-KE-bpKQ",
        title="Sample", duration_sec=120, playback_url="https://cdn.example/blocked.mp4",
        audio_url="https://cdn.example/blocked.m4a",
    )
    refreshes = []

    def resolve(url, **kwargs):
        refreshes.append(kwargs.get("force_refresh", False))
        return info

    sample = tmp_path / "playback.mp4"
    sample.write_bytes(b"0123456789")
    downloads = []

    def fallback(url):
        downloads.append(url)
        return sample

    responses = []

    def upstream(request):
        assert request.headers["range"] == "bytes=2-5"
        response = httpx.Response(403, request=request)
        responses.append(response)
        return response

    original_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(
        **kwargs, transport=httpx.MockTransport(upstream),
    ))
    monkeypatch.setattr(server.youtube_resolver, "resolve", resolve)
    monkeypatch.setattr(server.youtube_resolver, fallback_name, fallback)
    monkeypatch.setattr(server.youtube_resolver, "try_get_cached_audio", lambda url: None)
    monkeypatch.setattr(server.youtube_resolver, "start_audio_prefetch", lambda info: None)
    response = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)).get(
        f"/api/media/{endpoint}", params={"url": info.webpage_url}, headers={"Range": "bytes=2-5"},
    )
    assert response.status_code == 206
    assert response.content == b"2345"
    assert response.headers["content-range"] == "bytes 2-5/10"
    assert response.headers["content-type"] == media_type
    assert refreshes == [False, True]
    assert downloads == [info.webpage_url]
    assert len(responses) == 2 and all(response.is_closed for response in responses)


@pytest.mark.parametrize("paired", [False, True])
def test_playback_download_checks_formats_and_reuses_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paired: bool,
) -> None:
    resolver = YouTubeResolver(AppSettings(youtube_cache_dir=tmp_path))
    info = YouTubeStreamInfo(
        video_id="aqz-KE-bpKQ", webpage_url="https://youtu.be/aqz-KE-bpKQ", title="Sample",
        duration_sec=120, playback_url="https://cdn.example/blocked.mp4", audio_url="https://cdn.example/a.m4a",
        paired_audio=paired, audio_format_id="139-20",
    )
    commands = []

    def download(cmd, **kwargs):
        commands.append(cmd)
        Path(cmd[cmd.index("-o") + 1]).write_bytes(b"complete MP4")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(resolver, "resolve", lambda url: info)
    monkeypatch.setattr(resolver, "resolve_yt_dlp_bin", lambda: "yt-dlp")
    monkeypatch.setattr("core.infra.media.youtube_resolver.subprocess.run", download)
    first = resolver.ensure_local_playback(info.webpage_url)
    assert first == info.local_fallback_path
    assert first.name == "aqz-KE-bpKQ.mp4"
    assert info.paired_audio is False
    assert resolver.ensure_local_playback(info.webpage_url) == first
    assert len(commands) == 1
    assert "--check-formats" in commands[0]
    selector = commands[0][commands[0].index("-f") + 1]
    assert "protocol^=m3u8" in selector
    assert "+139-20" in selector


def test_sanitize_media_title_for_windows_filenames() -> None:
    assert sanitize_media_title('Test: <Video>? "EP/01"*  ') == "Test_ _Video_ _EP_01"
    assert sanitize_media_title("   ") == "youtube"
    assert len(sanitize_media_title("a" * 120, max_len=40)) <= 40


@pytest.mark.parametrize("paired", [False, True])
def test_resolver_finds_completed_playback_cache_after_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paired: bool,
) -> None:
    resolver = YouTubeResolver(AppSettings(youtube_cache_dir=tmp_path))
    video_id = "aqz-KE-bpKQ"
    cached = tmp_path / f"{video_id}.mp4"
    cached.write_bytes(b"completed muxed video")
    formats = [
        {"url": "https://cdn.example/v", "protocol": "https", "ext": "mp4",
         "vcodec": "avc1", "acodec": "none" if paired else "mp4a", "height": 720},
        {"url": "https://cdn.example/a", "protocol": "https", "ext": "m4a", "vcodec": "none", "acodec": "mp4a"},
    ]
    monkeypatch.setattr(resolver, "_run_yt_dlp_json", lambda url: {"id": video_id, "formats": formats})
    info = resolver.resolve(f"https://youtu.be/{video_id}")
    assert info.paired_audio is False
    assert info.local_fallback_path == cached


def test_resolver_remuxes_legacy_video_only_and_cached_audio_after_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    resolver = YouTubeResolver(AppSettings(youtube_cache_dir=tmp_path))
    video_id = "aqz-KE-bpKQ"
    legacy_video = tmp_path / f"{video_id}_video.mp4"
    legacy_video.write_bytes(b"video-only")
    cached_audio = tmp_path / f"{video_id}_audio_139-20.m4a"
    cached_audio.write_bytes(b"orig-audio")
    formats = [
        {"format_id": "139-20", "url": "https://cdn.example/a", "protocol": "https", "ext": "m4a",
         "vcodec": "none", "acodec": "mp4a.40.5", "language": "en-US", "format_note": "English original", "abr": 48},
        {"format_id": "18", "url": "https://cdn.example/18", "protocol": "https", "ext": "mp4",
         "vcodec": "avc1", "acodec": "mp4a.40.2", "language": "ar", "height": 360, "tbr": 500},
    ]
    remux_calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        remux_calls.append(list(cmd))
        out_file = Path(cmd[-1])
        out_file.write_bytes(b"muxed mp4")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(resolver, "_run_yt_dlp_json", lambda url: {"id": video_id, "language": "en-US", "formats": formats})
    monkeypatch.setattr(resolver, "_resolve_ffmpeg_bin", lambda: "ffmpeg")
    monkeypatch.setattr("core.infra.media.youtube_resolver.subprocess.run", fake_run)

    info = resolver.resolve(f"https://youtu.be/{video_id}")
    assert len(remux_calls) == 1
    assert info.local_fallback_path == tmp_path / f"{video_id}.mp4"
    assert info.local_fallback_path.read_bytes() == b"muxed mp4"
    assert info.paired_audio is False


def test_build_live_state_key_uses_media_key_for_youtube() -> None:
    opt1 = LivePlayerOptions(
        video_path=Path("output/title_a.mp4"),
        media_key="youtube:aqz-KE-bpKQ",
        source_lang="ja",
        target_lang="ko",
    )
    opt2 = LivePlayerOptions(
        video_path=Path("other_dir/title_b.mp4"),
        media_key="youtube:aqz-KE-bpKQ",
        source_lang="ja",
        target_lang="ko",
    )
    opt3 = LivePlayerOptions(
        video_path=Path("output/title_a.mp4"),
        media_key="youtube:otherVideo11",
        source_lang="ja",
        target_lang="ko",
    )
    assert build_live_state_key(opt1) == build_live_state_key(opt2)
    assert build_live_state_key(opt1) != build_live_state_key(opt3)


def test_ffmpeg_extractor_accepts_remote_url_with_reconnect(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if "ffprobe" in cmd[0]:
            payload = {
                "format": {"duration": "123.5", "size": "0"},
                "streams": [
                    {"codec_type": "audio", "codec_name": "aac", "sample_rate": "44100"},
                    {"codec_type": "video", "codec_name": "h264", "width": 640, "height": 360},
                ],
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
        out_wav = Path(cmd[-1])
        out_wav.write_bytes(b"RIFFfakewav")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("core.infra.ffmpeg_audio.subprocess.run", fake_run)

    extractor = FfmpegAudioExtractor(ffmpeg_bin="ffmpeg", ffprobe_bin="ffprobe")
    remote_url = "https://rr1---sn.googlevideo.com/videoplayback?id=123"
    info = extractor.probe(remote_url)
    assert info.has_audio is True
    assert info.duration_sec == 123.5

    wav_out = tmp_path / "chunk.wav"
    extractor.extract_wav(remote_url, wav_out, start_sec=10.0, duration_sec=18.0)
    assert wav_out.exists()
    ffmpeg_cmd = calls[1]
    assert "-reconnect" in ffmpeg_cmd
    assert remote_url in ffmpeg_cmd


def test_youtube_resolver_prefers_progressive_mp4_and_m4a_audio(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings = AppSettings(base_dir=tmp_path, youtube_cache_dir=tmp_path / "youtube_cache")
    resolver = YouTubeResolver(settings)

    sample_json = {
        "id": "aqz-KE-bpKQ",
        "title": "Big Buck Bunny: 60fps?",
        "duration": 635,
        "thumbnail": "https://i.ytimg.com/vi/aqz-KE-bpKQ/hqdefault.jpg",
        "uploader": "Blender Foundation",
        "channel_url": "https://www.youtube.com/@BlenderFoundation",
        "is_live": False,
        "formats": [
            {
                "format_id": "139",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.5",
                "protocol": "https",
                "abr": 48,
                "url": "https://audio.example/139.m4a",
                "http_headers": {"User-Agent": "TestUA"},
            },
            {
                "format_id": "18",
                "ext": "mp4",
                "vcodec": "avc1.42001E",
                "acodec": "mp4a.40.2",
                "protocol": "https",
                "height": 360,
                "tbr": 360,
                "url": "https://video.example/18.mp4",
                "http_headers": {"User-Agent": "TestUA"},
            },
        ],
    }

    run_count = 0

    def fake_run(cmd, **kwargs):
        nonlocal run_count
        run_count += 1
        return SimpleNamespace(returncode=0, stdout=json.dumps(sample_json), stderr="")

    monkeypatch.setattr(resolver, "resolve_yt_dlp_bin", lambda: "yt-dlp.exe")
    monkeypatch.setattr("core.infra.media.youtube_resolver.subprocess.run", fake_run)

    info1 = resolver.resolve("https://www.youtube.com/watch?v=aqz-KE-bpKQ")
    info2 = resolver.resolve("https://youtu.be/aqz-KE-bpKQ")
    assert info1.playback_url == "https://video.example/18.mp4"
    assert info1.audio_url == "https://audio.example/139.m4a"
    assert info1.title == "Big Buck Bunny: 60fps?"
    assert info1.channel_url == "https://www.youtube.com/@BlenderFoundation"
    assert info2 is info1
    assert run_count == 1  # TTL 캐시 적중


def test_youtube_resolver_prefers_original_non_drc_and_pairs_hd_on_dub_mismatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = AppSettings(base_dir=tmp_path, youtube_cache_dir=tmp_path / "youtube_cache")
    resolver = YouTubeResolver(settings)

    multi_json = {
        "id": "MW_OU5duS3w",
        "title": "Minimalist Survival Challenge",
        "duration": 974,
        "language": "en-US",
        "is_live": False,
        "formats": [
            {
                "format_id": "140-0",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.2",
                "protocol": "https",
                "language": "ar",
                "format_note": "Arabic, medium",
                "abr": 129.0,
                "url": "https://audio.example/140-ar.m4a",
            },
            {
                "format_id": "140-drc",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.2",
                "protocol": "https",
                "language": "en-US",
                "format_note": "English (US) original (default), medium, DRC",
                "abr": 129.0,
                "url": "https://audio.example/140-drc.m4a",
            },
            {
                "format_id": "139-20",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.5",
                "protocol": "https",
                "language": "en-US",
                "format_note": "English (US) original (default), low",
                "abr": 48.8,
                "url": "https://audio.example/139-orig.m4a",
            },
            {
                "format_id": "18",
                "ext": "mp4",
                "vcodec": "avc1.42001E",
                "acodec": "mp4a.40.2",
                "protocol": "https",
                "language": "ar",
                "height": 360,
                "tbr": 727.0,
                "url": "https://video.example/18-ar.mp4",
            },
            {
                "format_id": "136",
                "ext": "mp4",
                "vcodec": "avc1.4D401F",
                "acodec": "none",
                "protocol": "https",
                "height": 720,
                "tbr": 1008.0,
                "url": "https://video.example/136-720p.mp4",
            },
        ],
    }

    def fake_run(cmd, **kwargs):
        if "--dump-single-json" in cmd:
            return SimpleNamespace(returncode=0, stdout=json.dumps(multi_json), stderr="")
        out_idx = cmd.index("-o") + 1
        Path(cmd[out_idx]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[out_idx]).write_bytes(b"ftypM4A" + b"\x00" * 16 + b"mdat" + b"\x00" * 44)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(resolver, "resolve_yt_dlp_bin", lambda: "yt-dlp.exe")
    monkeypatch.setattr("core.infra.media.youtube_resolver.subprocess.run", fake_run)

    info = resolver.resolve("https://www.youtube.com/watch?v=MW_OU5duS3w")
    assert info.audio_format_id == "139-20"
    assert info.audio_url == "https://audio.example/139-orig.m4a"
    # 18이 아랍어(ar) 더빙이고 영상이 en-US이므로 paired_audio 활성화 + <video> 스피커 컨트롤 유지를 위해 18.mp4 선택
    assert info.paired_audio is True
    assert info.playback_url == "https://video.example/18-ar.mp4"

    # best_prog(18)가 아예 없는 경우에는 video-only(136-720p)로 폴백
    no_prog_json = {
        **multi_json,
        "id": "MW_OU5duS3w_no18",
        "formats": [f for f in multi_json["formats"] if f["format_id"] != "18"],
    }
    monkeypatch.setattr(
        resolver,
        "_run_yt_dlp_json",
        lambda url: no_prog_json,
    )
    info_no_prog = resolver.resolve("https://www.youtube.com/watch?v=MW_OU5duS3w", force_refresh=True)
    assert info_no_prog.paired_audio is True
    assert info_no_prog.playback_url == "https://video.example/136-720p.mp4"

    # 원어 오디오 다운로드 검증 (기존 multi_json 복원 후)
    monkeypatch.setattr(resolver, "resolve", lambda url, **kwargs: info)
    cached_path = resolver.ensure_local_audio("https://www.youtube.com/watch?v=MW_OU5duS3w")
    assert cached_path.exists()
    assert "MW_OU5duS3w_audio_139-20.m4a" in cached_path.name


def test_youtube_resolve_warmup_does_not_start_audio_or_media_download(monkeypatch: pytest.MonkeyPatch) -> None:
    from api.routers.media import resolve_youtube_media

    info = YouTubeStreamInfo(
        video_id="aqz-KE-bpKQ",
        webpage_url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
        title="Sample",
        duration_sec=120,
        playback_url="https://video.example/18.mp4",
        audio_url="https://audio.example/139.m4a",
    )
    resolve_options = []
    audio_prefetches = []

    def resolve(_url, **kwargs):
        resolve_options.append(kwargs)
        return info

    monkeypatch.setattr(server.youtube_resolver, "resolve", resolve)
    monkeypatch.setattr(server.youtube_resolver, "start_audio_prefetch", audio_prefetches.append)
    assert resolve_youtube_media(url=info.webpage_url, warmup=True) == {"video_id": info.video_id}
    assert resolve_options == [{"allow_download_fallback": False}]
    assert audio_prefetches == []


def test_youtube_endpoints_resolve_stream_and_download(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_info = YouTubeStreamInfo(
        video_id="aqz-KE-bpKQ",
        webpage_url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
        title="Sample: Talk Show",
        duration_sec=120.0,
        playback_url="https://video.example/18.mp4",
        audio_url="https://audio.example/139.m4a",
        http_headers={"User-Agent": "Mozilla/5.0"},
        thumbnail="https://i.ytimg.com/vi/aqz-KE-bpKQ/hqdefault.jpg",
        uploader="Channel",
        upload_date="20250314",
        view_count=482103,
    )
    monkeypatch.setattr(server.youtube_resolver, "resolve", lambda url, **kwargs: fake_info)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    res = client.get("/api/media/youtube/resolve", params={"url": "https://youtu.be/aqz-KE-bpKQ"})
    assert res.status_code == 200
    body = res.json()
    assert body["video_id"] == "aqz-KE-bpKQ"
    assert body["title"] == "Sample: Talk Show"
    assert body["uploader"] == "Channel"
    assert body["upload_date"] == "20250314"
    assert body["view_count"] == 482103
    assert "/api/media/youtube-stream?url=" in body["preview_url"]
    assert body["paired_audio"] is False

    # 원어 오디오 다운로드 서빙 엔드포인트 검증 (캐시 히트 시 즉시 FileResponse)
    sample_audio = tmp_path / "cached_orig.m4a"
    sample_audio.write_bytes(b"M4AAUDIO")
    monkeypatch.setattr(server.youtube_resolver, "try_get_cached_audio", lambda url: sample_audio)
    audio_resp = client.get("/api/media/youtube-audio", params={"url": "https://youtu.be/aqz-KE-bpKQ"})
    assert audio_resp.status_code == 200
    assert audio_resp.content == b"M4AAUDIO"

    # Range 프록시 모의 검증 (비디오 + 미캐시 오디오 실시간 스트림 프록시 포함)
    class FakeUpstreamResponse:
        status_code = 206
        headers = {
            "content-type": "video/mp4",
            "content-length": "5",
            "content-range": "bytes 0-4/100",
            "accept-ranges": "bytes",
        }

        async def aiter_bytes(self, chunk_size: int = 65536):
            yield b"ftypm"

        async def aclose(self) -> None:
            return None

    class FakeAsyncClient:
        def __init__(self, **kwargs) -> None:
            self.closed = False

        def build_request(self, method: str, url: str, headers: dict[str, str] | None = None):
            return SimpleNamespace(method=method, url=url, headers=headers or {})

        async def send(self, req, stream: bool = False):
            assert req.headers.get("Range") == "bytes=0-4"
            return FakeUpstreamResponse()

        async def aclose(self) -> None:
            self.closed = True

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    stream_resp = client.get(
        "/api/media/youtube-stream",
        params={"url": "https://www.youtube.com/watch?v=aqz-KE-bpKQ"},
        headers={"Range": "bytes=0-4"},
    )
    assert stream_resp.status_code == 206
    assert stream_resp.content == b"ftypm"
    assert stream_resp.headers["content-range"] == "bytes 0-4/100"

    monkeypatch.setattr(server.youtube_resolver, "try_get_cached_audio", lambda url: None)
    monkeypatch.setattr(server.youtube_resolver, "start_audio_prefetch", lambda info: None)
    audio_stream_resp = client.get(
        "/api/media/youtube-audio",
        params={"url": "https://www.youtube.com/watch?v=aqz-KE-bpKQ"},
        headers={"Range": "bytes=0-4"},
    )
    assert audio_stream_resp.status_code == 206
    assert audio_stream_resp.content == b"ftypm"

    # 세션 자막 내보내기 + 브라우저 다운로드 검증
    test_settings = AppSettings(base_dir=tmp_path, youtube_cache_dir=tmp_path / "youtube_cache")
    test_settings.ensure_directories()
    mgr = LivePlayerManager(test_settings)
    fake_session = MagicMock()
    fake_session.options = LivePlayerOptions(
        video_path=tmp_path / "output" / "Sample_ Talk Show.mp4",
        source_url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
        media_key="youtube:aqz-KE-bpKQ",
        media_title="Sample: Talk Show",
    )
    fake_session.get_segments_sorted.return_value = [
        SubtitleSegment(1, 0.0, 2.5, "こんにちは", "안녕하세요", "ja", "ko")
    ]
    mgr._sessions["yt-sess-1"] = fake_session
    monkeypatch.setattr(server, "player_manager", mgr)

    dl_resp = client.get("/api/player/sessions/yt-sess-1/download/srt")
    assert dl_resp.status_code == 200
    assert "안녕하세요" in dl_resp.text
    assert "Sample_ Talk Show.srt" in unquote(dl_resp.headers.get("content-disposition", ""))


def test_extract_audio_section_wav_slices_without_waiting_full_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    test_settings = AppSettings(base_dir=tmp_path, youtube_cache_dir=tmp_path / "youtube_cache")
    test_settings.ensure_directories()
    resolver = YouTubeResolver(test_settings)
    fake_info = YouTubeStreamInfo(
        video_id="MW_OU5duS3w",
        webpage_url="https://www.youtube.com/watch?v=MW_OU5duS3w",
        title="Long Stream",
        duration_sec=7200.0,
        playback_url="https://video.example/136.mp4",
        audio_url="https://audio.example/139.m4a",
        audio_format_id="139-20",
        audio_ext="m4a",
        paired_audio=True,
    )
    monkeypatch.setattr(resolver, "resolve", lambda url, **kwargs: fake_info)
    monkeypatch.setattr(resolver, "start_audio_prefetch", lambda info: None)
    monkeypatch.setattr(resolver, "resolve_yt_dlp_bin", lambda: "yt-dlp.exe")

    recorded_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        out_idx = cmd.index("-o") + 1
        Path(cmd[out_idx]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[out_idx]).write_bytes(b"SLICE_M4A")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("core.infra.media.youtube_resolver.subprocess.run", fake_run)

    extracted_calls: list[tuple[Path, float, float]] = []

    class FakeAudioExtractor:
        def extract_wav(self, source, wav_path, *, sample_rate=16000, audio_filter=None, start_sec=0.0, duration_sec=0.0):
            extracted_calls.append((Path(source), start_sec, duration_sec))
            wav_path.write_bytes(b"RIFF_WAV")
            return wav_path

    out_wav = tmp_path / "tmp" / "chunk_16.wav"
    res = resolver.extract_audio_section_wav(
        "https://www.youtube.com/watch?v=MW_OU5duS3w",
        out_wav,
        audio_extractor=FakeAudioExtractor(),
        start_sec=16.5,
        duration_sec=31.5,
        wait_cache_sec=0.0,
    )
    assert res == out_wav
    assert out_wav.read_bytes() == b"RIFF_WAV"
    assert recorded_cmds and "--download-sections" in recorded_cmds[0]
    sec_arg = recorded_cmds[0][recorded_cmds[0].index("--download-sections") + 1]
    assert sec_arg == "*00:00:16.500-00:00:48.000"
    assert extracted_calls and extracted_calls[0][1] == 0.0
    assert extracted_calls[0][2] == 31.5
    assert not out_wav.with_suffix(".slice.m4a").exists()


def test_extract_section_uses_cached_info_json_and_falls_back_on_failure(tmp_path: Path, monkeypatch: Any) -> None:
    from config import AppSettings
    from core.infra.media.youtube_resolver import YouTubeResolver, YouTubeStreamInfo

    settings = AppSettings(youtube_cache_dir=tmp_path / "yt_cache")
    resolver = YouTubeResolver(settings)
    info_json = tmp_path / "yt_cache" / ".vid123.info.json"
    info_json.parent.mkdir(parents=True, exist_ok=True)
    info_json.write_text('{"id":"vid123","formats":[]}', encoding="utf-8")

    fake_info = YouTubeStreamInfo(
        video_id="vid123",
        webpage_url="https://www.youtube.com/watch?v=vid123",
        title="Test",
        duration_sec=120.0,
        playback_url="https://cdn.example/video.mp4",
        audio_url="https://cdn.example/audio.m4a",
        audio_format_id="139",
        audio_ext="m4a",
        info_json_path=info_json,
    )
    monkeypatch.setattr(resolver, "resolve", lambda url, **kwargs: fake_info)
    monkeypatch.setattr(resolver, "start_audio_prefetch", lambda info: True)
    monkeypatch.setattr(resolver, "resolve_yt_dlp_bin", lambda: "yt-dlp.exe")

    recorded: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        recorded.append(list(cmd))
        out_idx = cmd.index("-o") + 1
        if "--load-info-json" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="expired")
        Path(cmd[out_idx]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[out_idx]).write_bytes(b"OK_M4A")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("core.infra.media.youtube_resolver.subprocess.run", fake_run)

    class FakeAudioExtractor:
        def extract_wav(self, source, wav_path, **kwargs):
            wav_path.write_bytes(b"WAV")
            return wav_path

    out_wav = tmp_path / "tmp" / "c0.wav"
    res = resolver.extract_audio_section_wav(
        "https://www.youtube.com/watch?v=vid123",
        out_wav,
        audio_extractor=FakeAudioExtractor(),
        start_sec=0.0,
        duration_sec=18.0,
        wait_cache_sec=1.2,
    )
    assert res == out_wav
    assert len(recorded) == 2
    assert "--load-info-json" in recorded[0]
    assert "https://www.youtube.com/watch?v=vid123" in recorded[1]


def test_start_audio_prefetch_deduplicates_active_video(tmp_path: Path, monkeypatch: Any) -> None:
    import threading
    import time

    from config import AppSettings
    from core.infra.media.youtube_resolver import YouTubeResolver, YouTubeStreamInfo

    settings = AppSettings(youtube_cache_dir=tmp_path / "yt_cache")
    resolver = YouTubeResolver(settings)
    gate = threading.Event()
    calls: list[str] = []

    def fake_ensure(url: str):
        calls.append(url)
        gate.wait(timeout=2.0)
        return tmp_path / "a.m4a"

    monkeypatch.setattr(resolver, "ensure_local_audio", fake_ensure)
    info = YouTubeStreamInfo(
        video_id="dupvid",
        webpage_url="https://www.youtube.com/watch?v=dupvid",
        title="Dup",
        duration_sec=30.0,
        playback_url="https://cdn.example/v.mp4",
        audio_url="https://cdn.example/a.m4a",
        audio_format_id="139",
        audio_ext="m4a",
    )
    assert resolver.start_audio_prefetch(info) is True
    assert resolver.start_audio_prefetch(info) is False
    gate.set()
    time.sleep(0.05)
    assert len(calls) == 1


def test_youtube_resolver_builds_multi_resolution_variants_preferring_avc1(
    tmp_path: Path, monkeypatch
) -> None:
    payload = {
        "id": "hdvid123456",
        "title": "HD Sample",
        "duration": 240.0,
        "formats": [
            {
                "format_id": "18",
                "ext": "mp4",
                "vcodec": "avc1.42001E",
                "acodec": "mp4a.40.2",
                "protocol": "https",
                "height": 360,
                "fps": 30,
                "tbr": 550.0,
                "url": "https://video.example/18_360p.mp4",
            },
            {
                "format_id": "136",
                "ext": "mp4",
                "vcodec": "avc1.4d401f",
                "acodec": "none",
                "protocol": "https",
                "height": 720,
                "fps": 30,
                "tbr": 1600.0,
                "url": "https://video.example/136_720p_avc1.mp4",
            },
            {
                "format_id": "399",
                "ext": "mp4",
                "vcodec": "av01.0.08M.08",
                "acodec": "none",
                "protocol": "https",
                "height": 1080,
                "fps": 60,
                "tbr": 2400.0,
                "url": "https://video.example/399_1080p_av1.mp4",
            },
            {
                "format_id": "299",
                "ext": "mp4",
                "vcodec": "avc1.64002a",
                "acodec": "none",
                "protocol": "https",
                "height": 1080,
                "fps": 60,
                "tbr": 3800.0,
                "url": "https://video.example/299_1080p_avc1.mp4",
            },
            {
                "format_id": "313",
                "ext": "webm",
                "vcodec": "vp9",
                "acodec": "none",
                "protocol": "https",
                "height": 2160,
                "fps": 30,
                "tbr": 12000.0,
                "url": "https://video.example/313_2160p_vp9.webm",
            },
            {
                "format_id": "140",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.2",
                "protocol": "https",
                "abr": 128.0,
                "url": "https://audio.example/140.m4a",
            },
        ],
    }
    resolver = YouTubeResolver(AppSettings(youtube_cache_dir=tmp_path / "yt_cache"))
    monkeypatch.setattr(resolver, "_run_yt_dlp_json", lambda url: payload)

    info = resolver.resolve("https://www.youtube.com/watch?v=hdvid123456")
    assert info.playback_url == "https://video.example/18_360p.mp4"
    assert info.default_quality == "360p"
    assert info.recommended_hd_quality == "1080p"
    assert [v["id"] for v in info.video_variants] == ["2160p", "1080p", "720p", "360p"]

    # 같은 1080p 내에서는 AV1(399)보다 H.264(avc1, 299)를 우선 채택
    v1080 = next(v for v in info.video_variants if v["id"] == "1080p")
    assert v1080["format_id"] == "299"
    assert v1080["label"] == "1080p60"
    assert v1080["has_audio"] is False

    url_1080, _hdrs, meta_1080 = info.select_video_variant("1080p")
    assert url_1080 == "https://video.example/299_1080p_avc1.mp4"
    assert meta_1080["id"] == "1080p"

    # 요청 해상도가 존재하지 않을 경우 이하 근접 해상도(1080p)로 안전 폴백
    url_1440, _hdrs, meta_1440 = info.select_video_variant("1440p")
    assert url_1440 == "https://video.example/299_1080p_avc1.mp4"
    assert meta_1440["id"] == "1080p"

    # auto는 빠른 시작 기본 스트림 반환
    url_auto, _hdrs, _ = info.select_video_variant("auto")
    assert url_auto == "https://video.example/18_360p.mp4"


def test_youtube_resolve_and_stream_quality_parameter(tmp_path: Path, monkeypatch) -> None:
    fake_info = YouTubeStreamInfo(
        video_id="hdapi123456",
        webpage_url="https://www.youtube.com/watch?v=hdapi123456",
        title="HD API Sample",
        duration_sec=180.0,
        playback_url="https://video.example/360p.mp4",
        audio_url="https://audio.example/140.m4a",
        http_headers={"User-Agent": "Mozilla/5.0"},
        paired_audio=False,
        default_quality="360p",
        recommended_hd_quality="1080p",
        video_variants=[
            {
                "id": "1080p",
                "label": "1080p60",
                "height": 1080,
                "fps": 60,
                "tbr": 3800.0,
                "has_audio": False,
                "vcodec": "avc1.64002a",
                "ext": "mp4",
                "format_id": "299",
                "url": "https://video.example/1080p.mp4",
                "headers": {"User-Agent": "Mozilla/5.0"},
            },
            {
                "id": "360p",
                "label": "360p",
                "height": 360,
                "fps": 30,
                "tbr": 550.0,
                "has_audio": True,
                "vcodec": "avc1.42001E",
                "ext": "mp4",
                "format_id": "18",
                "url": "https://video.example/360p.mp4",
                "headers": {"User-Agent": "Mozilla/5.0"},
            },
        ],
    )
    monkeypatch.setattr(server.youtube_resolver, "resolve", lambda url, **kwargs: fake_info)
    monkeypatch.setattr(server.youtube_resolver, "start_audio_prefetch", lambda info: False)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    # 기본(auto) 조회: 빠른 360p 시작 + 전체 화질 목록 및 오디오 프리뷰 URL 제공
    res_auto = client.get("/api/media/youtube/resolve", params={"url": fake_info.webpage_url})
    assert res_auto.status_code == 200
    body_auto = res_auto.json()
    assert body_auto["active_quality"] == "360p"
    assert body_auto["recommended_hd_quality"] == "1080p"
    assert body_auto["paired_audio"] is False
    assert body_auto["audio_preview_url"] is not None
    assert [q["id"] for q in body_auto["qualities"]] == ["1080p", "360p"]
    assert "url" not in body_auto["qualities"][0]

    # 명시적 1080p 요청: paired_audio=True 활성화 및 ?quality=1080p 프록시 URL 반환
    res_hd = client.get(
        "/api/media/youtube/resolve",
        params={"url": fake_info.webpage_url, "quality": "1080p"},
    )
    assert res_hd.status_code == 200
    body_hd = res_hd.json()
    assert body_hd["active_quality"] == "1080p"
    assert body_hd["paired_audio"] is True
    assert "quality=1080p" in body_hd["preview_url"]

    # youtube-stream?quality=1080p 호출 시 실제 1080p 업스트림 URL로 라우팅 검증
    requested_urls: list[str] = []

    class FakeResp:
        status_code = 206
        headers = {
            "content-type": "video/mp4",
            "content-length": "4",
            "content-range": "bytes 0-3/100",
            "accept-ranges": "bytes",
        }

        async def aiter_bytes(self, chunk_size: int = 65536):
            yield b"1080"

        async def aclose(self) -> None:
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            self.closed = False

        def build_request(self, method: str, target_url: str, headers=None):
            return SimpleNamespace(method=method, url=target_url, headers=headers or {})

        async def send(self, req, stream: bool = False):
            requested_urls.append(req.url)
            return FakeResp()

        async def aclose(self) -> None:
            self.closed = True

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    stream_resp = client.get(
        "/api/media/youtube-stream",
        params={"url": fake_info.webpage_url, "quality": "1080p"},
        headers={"Range": "bytes=0-3"},
    )
    assert stream_resp.status_code == 206
    assert stream_resp.content == b"1080"
    assert requested_urls == ["https://video.example/1080p.mp4"]


def test_youtube_resolver_and_api_expose_normalized_chapters(tmp_path: Path, monkeypatch) -> None:
    payload = {
        "id": "chapvid1234",
        "title": "Chapters Demo",
        "duration": 300.0,
        "chapters": [
            {"title": "Intro", "start_time": 0.0, "end_time": 45.0},
            {"title": "   ", "start_time": 45.0, "end_time": 120.5},
            {"title": "Invalid Zero", "start_time": 120.0, "end_time": 120.0},
            {"title": "Ending", "start_time": 120.5, "end_time": 300.0},
        ],
        "formats": [
            {
                "format_id": "18",
                "ext": "mp4",
                "vcodec": "avc1.42001E",
                "acodec": "mp4a.40.2",
                "protocol": "https",
                "height": 360,
                "url": "https://video.example/18.mp4",
            },
            {
                "format_id": "140",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.2",
                "protocol": "https",
                "url": "https://audio.example/140.m4a",
            },
        ],
    }
    resolver = YouTubeResolver(AppSettings(youtube_cache_dir=tmp_path / "yt_cache"))
    monkeypatch.setattr(resolver, "_run_yt_dlp_json", lambda url: payload)

    info = resolver.resolve("https://www.youtube.com/watch?v=chapvid1234")
    assert [c["title"] for c in info.chapters] == ["Intro", "챕터 2", "Ending"]
    assert info.chapters[1]["start_sec"] == 45.0

    monkeypatch.setattr(server.youtube_resolver, "resolve", lambda url, **kwargs: info)
    monkeypatch.setattr(server.youtube_resolver, "start_audio_prefetch", lambda si: False)
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.get("/api/media/youtube/resolve", params={"url": info.webpage_url})
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["chapters"]) == 3
    assert body["chapters"][2]["title"] == "Ending"


def test_youtube_resolver_rejects_and_cleans_corrupt_header_only_m4a_stub(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache_dir = tmp_path / "yt_cache"
    resolver = YouTubeResolver(AppSettings(youtube_cache_dir=cache_dir))
    video_id = "stubvid9999"
    corrupt_stub = cache_dir / f"{video_id}_audio_139-20.m4a"
    corrupt_stub.parent.mkdir(parents=True, exist_ok=True)
    # moov/moof/mdat 박스가 전혀 없는 71바이트 ftypM4A 손상 스텁 배치
    corrupt_stub.write_bytes(b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 55)

    payload = {
        "id": video_id,
        "title": "Corrupt Stub Test",
        "duration": 120.0,
        "formats": [
            {
                "format_id": "18",
                "ext": "mp4",
                "vcodec": "avc1.42001E",
                "acodec": "mp4a.40.2",
                "protocol": "https",
                "height": 360,
                "url": "https://video.example/18.mp4",
            },
            {
                "format_id": "139-20",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.5",
                "protocol": "https",
                "url": "https://audio.example/139.m4a",
            },
        ],
    }
    monkeypatch.setattr(resolver, "_run_yt_dlp_json", lambda url: payload)

    info = resolver.resolve(f"https://www.youtube.com/watch?v={video_id}")
    assert info.local_audio_path is None
    assert resolver.try_get_cached_audio(info.webpage_url) is None
    assert not corrupt_stub.exists()


def test_youtube_chapters_translate_endpoint_and_custom_menu_ui(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import server
    from core.infra.repository.sqlite_cache import SqliteTranslationCache

    calls: list[list[str]] = []

    class _FakeTranslator:
        def translate_batch(self, texts, *, source_lang: str, target_lang: str):
            calls.append(list(texts))
            mapping = {
                "Intro": "인트로",
                "Use Aperture Priority": "조리개 우선 모드 사용",
                "Focus Efficiency": "초점 효율성",
            }
            return [mapping.get(t, f"번역:{t}") for t in texts]

    cache_repo = SqliteTranslationCache(tmp_path / "chap_cache.db")
    monkeypatch.setattr(server.player_manager, "_cache", cache_repo)
    monkeypatch.setattr(
        "api.routers.media._resolve_instruct_translator_no_swap",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(
        server.player_manager._translator_registry,
        "get_translator",
        lambda _opts: _FakeTranslator(),
    )

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/youtube/chapters/translate",
        json={
            "titles": ["Intro", "이미 한국어", "USE APERTURE PRIORITY", "FOCUS EFFICIENCY"],
            "source_lang": "auto",
            "target_lang": "ko",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    # 이미 한국어인 항목은 스킵하고, 대문자 영어 제목은 자연스럽게 정규화 후 번역됨
    assert calls == [["Intro", "Use Aperture Priority", "Focus Efficiency"]]
    assert body["translated_titles"] == ["인트로", "이미 한국어", "조리개 우선 모드 사용", "초점 효율성"]
    assert body["translated_count"] == 3

    # 두 번째 호출은 SQLite 번역 캐시 히트로 번역기 호출 없이 즉시 반환
    resp2 = client.post(
        "/api/youtube/chapters/translate",
        json={
            "titles": ["Intro", "이미 한국어", "USE APERTURE PRIORITY", "FOCUS EFFICIENCY"],
            "source_lang": "auto",
            "target_lang": "ko",
        },
    )
    assert resp2.status_code == 200
    assert resp2.json()["cache_hits"] == 3
    assert len(calls) == 1

    root = Path(__file__).resolve().parents[1]
    html = (root / "ui" / "index.html").read_text(encoding="utf-8")
    css = (root / "ui" / "style.css").read_text(encoding="utf-8")
    js = (root / "ui" / "app.js").read_text(encoding="utf-8")
    assert 'id="liveChapterBtn"' in html
    assert 'id="liveChapterMenu"' in html
    assert "background: var(--panel-alt)" in css.split(".chapter-trigger-btn", 1)[1].split("}", 1)[0]
    assert "translateLiveChaptersAsync" in js
    assert "renderChapterMenuList" in js
    sync_fn = js.split("function syncCurrentChapterUI", 1)[1].split("function scrollLiveCardToCenter", 1)[0]
    assert "renderChapterMenuList" not in sync_fn


def test_resolve_yt_dlp_bin_prefers_local_runtime(tmp_path: Path) -> None:
    from types import SimpleNamespace

    fake_bin = tmp_path / "data" / "runtime" / "bin" / "yt-dlp.exe"
    fake_bin.parent.mkdir(parents=True, exist_ok=True)
    fake_bin.write_bytes(b"")

    settings = SimpleNamespace(
        base_dir=tmp_path,
        yt_dlp_bin=None,
        youtube_cache_dir=tmp_path / "yt_cache",
        resolve_path=lambda p: tmp_path / p,
    )
    resolver = YouTubeResolver(settings)  # type: ignore[arg-type]
    resolved = resolver.resolve_yt_dlp_bin()
    assert Path(resolved) == fake_bin


def test_youtube_age_restriction_auto_retries_browser_and_uses_cookies_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from core.infra.media.youtube_resolver import YouTubeResolveError

    cookies_file = tmp_path / "yt_cookies.txt"
    settings = AppSettings(
        youtube_cache_dir=tmp_path / "yt_cache",
        youtube_cookie_mode="auto",
        youtube_cookie_browser="firefox",
        youtube_cookies_path=cookies_file,
    )
    resolver = YouTubeResolver(settings)
    monkeypatch.setattr(resolver, "resolve_yt_dlp_bin", lambda: "yt-dlp")

    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if "--cookies-from-browser" in cmd and "firefox" in cmd:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"id": "tJbzMqJGH4k", "title": "Age Restricted Demo"}),
                stderr="",
            )
        if "--cookies" in cmd:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"id": "tJbzMqJGH4k", "title": "Cookies File Demo"}),
                stderr="",
            )
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="ERROR: [youtube] tJbzMqJGH4k: Sign in to confirm your age.",
        )

    monkeypatch.setattr("core.infra.media.youtube_resolver.subprocess.run", fake_run)

    # 1) cookies.txt 미존재 시 무인증 시도 -> 연령 제한 감지 후 firefox 쿠키 자동 재시도 성공
    payload = resolver._run_yt_dlp_json("https://www.youtube.com/watch?v=tJbzMqJGH4k")
    assert payload["title"] == "Age Restricted Demo"
    assert len(calls) == 2
    assert "--cookies-from-browser" not in calls[0]
    assert "--cookies-from-browser" in calls[1]
    # 성공한 쿠키 인자가 이후 다운로드에도 재사용되어야 함
    assert resolver._active_cookie_args("tJbzMqJGH4k") == ["--cookies-from-browser", "firefox"]

    # 2) cookies.txt 등록 시 즉시 --cookies <path> 우선 사용
    calls.clear()
    resolver.clear_memory_cache()
    cookies_file.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n", encoding="utf-8")
    payload2 = resolver._run_yt_dlp_json("https://www.youtube.com/watch?v=tJbzMqJGH4k")
    assert payload2["title"] == "Cookies File Demo"
    assert len(calls) == 1
    assert "--cookies" in calls[0]

    # 3) 모든 재시도 실패 시 한국어 안내 메시지 반환
    resolver.clear_memory_cache()
    cookies_file.unlink(missing_ok=True)
    monkeypatch.setattr(
        "core.infra.media.youtube_resolver.subprocess.run",
        lambda *_a, **_kw: SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="ERROR: [youtube] tJbzMqJGH4k: Sign in to confirm your age.",
        ),
    )
    with pytest.raises(YouTubeResolveError, match="연령 제한\\(19금\\)"):
        resolver._run_yt_dlp_json("https://www.youtube.com/watch?v=tJbzMqJGH4k")


def test_youtube_auth_api_endpoints_save_and_clear_cookies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cookies_target = tmp_path / "youtube_cookies.txt"
    prefs_target = tmp_path / "runtime_prefs.json"
    monkeypatch.setattr(server.settings, "youtube_cookies_path", cookies_target)
    monkeypatch.setattr(server.settings, "runtime_prefs_path", prefs_target)
    monkeypatch.setattr(server.settings, "youtube_cookie_mode", "auto")
    monkeypatch.setattr(server.settings, "youtube_cookie_browser", "firefox")

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    bad = client.post(
        "/api/system/youtube-auth",
        json={"mode": "file", "browser": "chrome", "cookies_content": "not a cookie"},
    )
    assert bad.status_code == 400

    ok = client.post(
        "/api/system/youtube-auth",
        json={
            "mode": "file",
            "browser": "chrome",
            "cookies_content": "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\txyz\n",
        },
    )
    assert ok.status_code == 200
    data = ok.json()
    assert data["mode"] == "file"
    assert data["browser"] == "chrome"
    assert data["has_cookies_file"] is True
    assert cookies_target.is_file()

    # GET 응답에는 쿠키 원문 내용이 노출되지 않아야 함
    got = client.get("/api/system/youtube-auth").json()
    assert got["has_cookies_file"] is True
    assert "xyz" not in json.dumps(got)

    cleared = client.post(
        "/api/system/youtube-auth",
        json={"mode": "auto", "browser": "firefox", "clear_cookies_file": True},
    )
    assert cleared.status_code == 200
    assert cleared.json()["has_cookies_file"] is False
    assert not cookies_target.exists()


def test_youtube_channel_avatar_extraction_cache_and_endpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from core.infra.media.youtube_resolver import (
        _extract_avatar_from_youtube_html,
        _normalize_youtube_avatar_url,
    )

    # 1) 허용되지 않은 도메인 차단 & 900px 대용량 URL 경량 정규화 확인
    assert _normalize_youtube_avatar_url("https://evil.example/avatar.jpg") == ""
    assert (
        _normalize_youtube_avatar_url("https://yt3.googleusercontent.com/abc=s900-c-k-c0x00ffffff-no-rj")
        == "https://yt3.googleusercontent.com/abc=s176-c-k-c0x00ffffff-no-rj"
    )

    # 2) HTML 내 og:image / JSON avatar 썸네일 파싱 확인
    sample_html = (
        '<html><head><meta property="og:image" '
        'content="https://yt3.googleusercontent.com/nigel123=s900-c-k-c0x00ffffff-no-rj"></head></html>'
    )
    assert (
        _extract_avatar_from_youtube_html(sample_html)
        == "https://yt3.googleusercontent.com/nigel123=s176-c-k-c0x00ffffff-no-rj"
    )

    # 3) 리졸버 디스크 캐시 영속성 + API 엔드포인트 검증
    settings = AppSettings(youtube_cache_dir=tmp_path / "yt_cache")
    resolver = YouTubeResolver(settings)
    fetch_calls: list[str] = []

    def fake_fetch(page_url: str, *, timeout_sec: float = 4.0) -> str:
        fetch_calls.append(page_url)
        return sample_html

    monkeypatch.setattr(resolver, "_fetch_youtube_html_snippet", fake_fetch)
    monkeypatch.setattr(server, "youtube_resolver", resolver)

    # SSRF 방지: 비유튜브 URL은 외부 HTTP 요청을 보내지 않아야 함
    assert resolver.resolve_channel_avatar(channel_url="https://127.0.0.1:9999/secret") == ""
    assert fetch_calls == []

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    res1 = client.get(
        "/api/media/youtube/channel-avatar",
        params={"channel_url": "https://www.youtube.com/@NigelDanson", "video_id": "aqz-KE-bpKQ"},
    )
    assert res1.status_code == 200
    assert res1.json() == {
        "channel_avatar": "https://yt3.googleusercontent.com/nigel123=s176-c-k-c0x00ffffff-no-rj",
        "cached": False,
    }
    assert fetch_calls == ["https://www.youtube.com/@NigelDanson"]

    # 재시작 후 새 YouTubeResolver 인스턴스에서도 디스크 캐시로 네트워크 호출 없이 즉시 적중해야 함
    resolver2 = YouTubeResolver(settings)
    monkeypatch.setattr(resolver2, "_fetch_youtube_html_snippet", fake_fetch)
    monkeypatch.setattr(server, "youtube_resolver", resolver2)
    res2 = client.get(
        "/api/media/youtube/channel-avatar",
        params={"channel_url": "https://www.youtube.com/@NigelDanson", "video_id": "aqz-KE-bpKQ"},
    )
    assert res2.status_code == 200
    assert res2.json()["cached"] is True
    assert len(fetch_calls) == 1


def test_youtube_dubbed_audio_tracks_resolve_and_stream_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """유튜브 다국어 공식 더빙 트랙 메타 노출(내부 URL 은닉) 및 audio_lang 스트리밍을 검증한다."""
    settings = AppSettings(youtube_cache_dir=tmp_path / "yt_cache")
    resolver = YouTubeResolver(settings)
    vid = "dQw4w9WgXcQ"
    sample_payload = {
        "id": vid,
        "webpage_url": f"https://www.youtube.com/watch?v={vid}",
        "title": "Multilingual Video",
        "duration": 120,
        "language": "en",
        "formats": [
            {
                "format_id": "18",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "mp4a",
                "protocol": "https",
                "height": 360,
                "url": "https://cdn.example/prog.mp4",
            },
            {
                "format_id": "139-en",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a",
                "protocol": "https",
                "language": "en",
                "format_note": "English original",
                "abr": 48,
                "url": "https://cdn.example/orig_en.m4a",
            },
            {
                "format_id": "140-ko",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a",
                "protocol": "https",
                "language": "ko",
                "format_note": "Korean, dubbed",
                "abr": 128,
                "url": "https://cdn.example/dub_ko.m4a",
            },
            {
                "format_id": "140-ko-drc",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a",
                "protocol": "https",
                "language": "ko-KR",
                "format_note": "Korean, dubbed, DRC",
                "abr": 128,
                "url": "https://cdn.example/dub_ko_drc.m4a",
            },
        ],
    }
    monkeypatch.setattr(resolver, "_run_yt_dlp_json", lambda url: sample_payload)
    monkeypatch.setattr(server, "youtube_resolver", resolver)

    cached_ko = resolver._build_cached_audio_path(vid, "140-ko", "m4a")
    cached_ko.parent.mkdir(parents=True, exist_ok=True)
    cached_ko.write_bytes(b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x08moov" + b"\x11" * 2048)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    res = client.get("/api/media/youtube/resolve", params={"url": f"https://www.youtube.com/watch?v={vid}"})
    assert res.status_code == 200
    body = res.json()
    assert body["original_language"] == "en"
    assert len(body["dubbed_audio_tracks"]) == 1
    track = body["dubbed_audio_tracks"][0]
    assert track["lang_base"] == "ko"
    assert track["label"] == "한국어"
    assert track["format_id"] == "140-ko"
    assert "url" not in track and "headers" not in track

    audio_ok = client.get(
        "/api/media/youtube-audio",
        params={"url": f"https://www.youtube.com/watch?v={vid}", "audio_lang": "ko"},
    )
    assert audio_ok.status_code == 200
    assert audio_ok.content.startswith(b"\x00\x00\x00\x18ftypM4A ")

    audio_missing = client.get(
        "/api/media/youtube-audio",
        params={"url": f"https://www.youtube.com/watch?v={vid}", "audio_lang": "ja"},
    )
    assert audio_missing.status_code == 404


def test_youtube_official_target_subtitle_passthrough_excludes_auto_captions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """유튜버 공식 목표언어 자막이 자동 자막과 구분되고 prefer_target_lang 시 원문과 짝지어 미처리 통과하는지 검증한다."""
    import json
    from core.infra.subtitle import extractor

    info_path = tmp_path / "sample.info.json"
    info_path.write_text(
        json.dumps(
            {
                "id": "abc12345678",
                "language": "en",
                "subtitles": {
                    "en-orig": [{"ext": "srt", "url": "https://sub.example/en.srt"}],
                    "ko": [{"ext": "srt", "url": "https://sub.example/ko.srt"}],
                },
                "automatic_captions": {
                    "ja": [{"ext": "srt", "url": "https://sub.example/auto_ja.srt"}],
                },
            }
        ),
        encoding="utf-8",
    )

    def fake_download(url: str, headers: Any = None, timeout: float = 15.0) -> str:
        if "ko.srt" in url:
            return "1\n00:00:00,000 --> 00:00:02,000\n안녕하세요\n"
        if "en.srt" in url:
            return "1\n00:00:00,000 --> 00:00:02,000\nHello there\n"
        return ""

    monkeypatch.setattr(extractor, "_download_subtitle_text", fake_download)

    res = extractor.extract_youtube_subtitle_segments(
        info_path,
        source_lang="auto",
        target_lang="ko",
        allow_auto_captions=False,
        prefer_target_lang=True,
    )
    assert res is not None
    assert res.is_auto is False
    assert res.already_translated is True
    assert res.target_language == "ko"
    assert res.language == "en"
    assert res.pretranslated_segments is not None and len(res.pretranslated_segments) == 1
    assert res.pretranslated_segments[0].source_text == "Hello there"
    assert res.pretranslated_segments[0].translated_text == "안녕하세요"

    # 자동 생성 자막만 있는 언어(ja)는 allow_auto_captions=False 시 선택되지 않아야 함
    no_auto = extractor.extract_youtube_subtitle_segments(
        info_path,
        source_lang="ja",
        target_lang="ko",
        allow_auto_captions=False,
        prefer_target_lang=False,
    )
    assert no_auto is None


def test_youtube_dubbed_tracks_exclude_descriptive_and_resolve_exposes_saved_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """화면해설/음성해설 트랙 제외, saved_state 노출 및 공식 자막의 언어(ENCC/JPCC) 전파를 검증한다."""
    import json as _json
    from core.domain.models import SavedSessionState
    from core.infra.media.youtube_formats import _extract_dubbed_audio_tracks
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository
    from core.infra.subtitle import extractor
    from core.infra.subtitle.writers import SmiSubtitleWriter
    from core.infra.media.youtube_resolver import YouTubeResolver

    # 1) descriptive / commentary / 음성 해설 트랙은 dubbed_audio_tracks에서 제외되어야 함
    fmts = [
        {
            "format_id": "140-ad",
            "ext": "m4a",
            "vcodec": "none",
            "acodec": "mp4a",
            "protocol": "https",
            "language": "ko",
            "format_note": "Korean, descriptive audio",
            "abr": 128,
            "url": "https://cdn.example/ad_ko.m4a",
        },
        {
            "format_id": "140-commentary",
            "ext": "m4a",
            "vcodec": "none",
            "acodec": "mp4a",
            "protocol": "https",
            "language": "ja",
            "format_note": "Japanese, commentary",
            "abr": 128,
            "url": "https://cdn.example/comm_ja.m4a",
        },
        {
            "format_id": "140-ko",
            "ext": "m4a",
            "vcodec": "none",
            "acodec": "mp4a",
            "protocol": "https",
            "language": "ko",
            "format_note": "Korean, dubbed",
            "abr": 128,
            "url": "https://cdn.example/dub_ko.m4a",
        },
    ]
    tracks = _extract_dubbed_audio_tracks(fmts, video_lang="en")
    assert len(tracks) == 1
    assert tracks[0]["format_id"] == "140-ko"
    assert tracks[0]["role"] == "dubbed"

    # 2) en -> ja 공식 자막 추출 시 SubtitleSegment.source_lang="en", target_lang="ja"가 보존되어 SMI에서 ENCC/JPCC 출력
    info_path = tmp_path / "en_ja.info.json"
    info_path.write_text(
        _json.dumps(
            {
                "id": "xyz98765432",
                "language": "en",
                "subtitles": {
                    "en-orig": [{"ext": "srt", "url": "https://sub.example/en.srt"}],
                    "ja": [{"ext": "srt", "url": "https://sub.example/ja.srt"}],
                },
            }
        ),
        encoding="utf-8",
    )

    def fake_dl(url: str, headers: Any = None, timeout: float = 15.0) -> str:
        if "ja.srt" in url:
            return "1\n00:00:00,000 --> 00:00:02,000\nこんにちは\n"
        return "1\n00:00:00,000 --> 00:00:02,000\nHello world\n"

    monkeypatch.setattr(extractor, "_download_subtitle_text", fake_dl)
    ext_res = extractor.extract_youtube_subtitle_segments(
        info_path,
        source_lang="auto",
        target_lang="ja",
        allow_auto_captions=False,
        prefer_target_lang=True,
    )
    assert ext_res is not None
    assert ext_res.pretranslated_segments is not None
    seg0 = ext_res.pretranslated_segments[0]
    assert seg0.source_lang == "en"
    assert seg0.target_lang == "ja"

    smi_path = tmp_path / "out.smi"
    SmiSubtitleWriter().write(ext_res.pretranslated_segments, smi_path, bilingual=True, title="Test")
    smi_text = smi_path.read_text(encoding="utf-8")
    assert ".ENCC" in smi_text and ".JPCC" in smi_text
    assert ".KRCC" not in smi_text

    # 3) /api/media/youtube/resolve가 saved_state 보유 여부와 교정 건수를 함께 반환해야 함
    settings = AppSettings(youtube_cache_dir=tmp_path / "yt_c2", session_state_db_path=tmp_path / "states.db")
    resolver = YouTubeResolver(settings)
    vid = "xyz98765432"
    canon_url = f"https://www.youtube.com/watch?v={vid}"
    monkeypatch.setattr(
        resolver,
        "_run_yt_dlp_json",
        lambda u: {
            "id": vid,
            "webpage_url": canon_url,
            "title": "Saved Check",
            "duration": 60,
            "language": "en",
            "formats": [
                {"format_id": "18", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "protocol": "https", "height": 360, "url": "https://cdn.example/v.mp4"},
            ],
        },
    )
    repo = SqliteSessionStateRepository(settings.session_state_db_path)
    repo.save(
        SavedSessionState(
            state_key="k_saved_yt",
            video_path=canon_url,
            duration_sec=60.0,
            playback_sec=12.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 60.0)],
            segments=[SubtitleSegment(1, 0.0, 2.0, "Hello", "수정된 번역")],
            has_user_edits=True,
            is_completed=True,
        )
    )
    monkeypatch.setattr(server, "youtube_resolver", resolver)
    monkeypatch.setattr(server.player_manager, "_state_repo", repo)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.get("/api/media/youtube/resolve", params={"url": canon_url})
    assert resp.status_code == 200
    saved_meta = resp.json()["saved_state"]
    assert saved_meta["has_saved"] is True
    assert saved_meta["segment_count"] == 1
    assert saved_meta["has_user_edits"] is True


def test_extract_audio_section_wav_falls_back_to_full_audio_when_slice_has_no_stream(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    test_settings = AppSettings(base_dir=tmp_path, youtube_cache_dir=tmp_path / "youtube_cache")
    test_settings.ensure_directories()
    resolver = YouTubeResolver(test_settings)
    fake_info = YouTubeStreamInfo(
        video_id="XNlfTH9XX5w",
        webpage_url="https://www.youtube.com/watch?v=XNlfTH9XX5w",
        title="Fallback Test",
        duration_sec=600.0,
        playback_url="https://video.example/136.mp4",
        audio_url="https://audio.example/139.m4a",
        audio_format_id="139-20",
        audio_ext="m4a",
        paired_audio=True,
    )
    monkeypatch.setattr(resolver, "resolve", lambda url, **kwargs: fake_info)
    monkeypatch.setattr(resolver, "start_audio_prefetch", lambda info: None)
    monkeypatch.setattr(resolver, "resolve_yt_dlp_bin", lambda: "yt-dlp.exe")

    def fake_run(cmd, **kwargs):
        out_idx = cmd.index("-o") + 1
        Path(cmd[out_idx]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[out_idx]).write_bytes(b"EMPTY_SLICE")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("core.infra.media.youtube_resolver.subprocess.run", fake_run)

    full_audio = tmp_path / "youtube_cache" / "XNlfTH9XX5w_audio_139-20.m4a"
    ensure_calls: list[str] = []

    def fake_ensure_local_audio(url, **kwargs):
        ensure_calls.append(url)
        full_audio.parent.mkdir(parents=True, exist_ok=True)
        full_audio.write_bytes(b"FULL_AUDIO_M4A")
        return full_audio

    monkeypatch.setattr(resolver, "ensure_local_audio", fake_ensure_local_audio)

    extracted_sources: list[Path] = []

    class FakeAudioExtractor:
        def extract_wav(self, source, wav_path, *, sample_rate=16000, audio_filter=None, start_sec=0.0, duration_sec=0.0):
            src_path = Path(source)
            extracted_sources.append(src_path)
            if src_path != full_audio:
                raise RuntimeError("FFmpeg 오디오 추출 실패: Output file does not contain any stream")
            wav_path.write_bytes(b"FALLBACK_RIFF_WAV")
            return wav_path

    out_wav = tmp_path / "tmp" / "chunk_1.wav"
    res = resolver.extract_audio_section_wav(
        fake_info.webpage_url,
        out_wav,
        audio_extractor=FakeAudioExtractor(),
        start_sec=0.0,
        duration_sec=35.0,
        wait_cache_sec=0.0,
    )
    assert res == out_wav
    assert out_wav.read_bytes() == b"FALLBACK_RIFF_WAV"
    assert len(ensure_calls) == 1
    assert any(p != full_audio for p in extracted_sources)
    assert extracted_sources[-1] == full_audio

    # 동일 (video_id, audio_format_id)에서 후속 청크는 실패한 --download-sections를 재호출하지 않아야 함
    slice_subproc_calls = 0

    def counting_run(cmd, **kwargs):
        nonlocal slice_subproc_calls
        if "--download-sections" in cmd:
            slice_subproc_calls += 1
        return fake_run(cmd, **kwargs)

    monkeypatch.setattr("core.infra.media.youtube_resolver.subprocess.run", counting_run)
    full_audio.unlink(missing_ok=True)
    out_wav_2 = tmp_path / "tmp" / "chunk_2.wav"
    res2 = resolver.extract_audio_section_wav(
        fake_info.webpage_url,
        out_wav_2,
        audio_extractor=FakeAudioExtractor(),
        start_sec=60.0,
        duration_sec=30.0,
        wait_cache_sec=0.5,
    )
    assert res2 == out_wav_2
    assert slice_subproc_calls == 0
    assert len(ensure_calls) == 2


# ══════════════════════════════════════════════════════════════════════════════
# [test_youtube_hls_streaming.py]
# ══════════════════════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════════════════════
# [test_stream_proxy.py]
# ══════════════════════════════════════════════════════════════════════════════

import asyncio
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from core.infra.media.stream_proxy import UpstreamMediaStreamProxy, parse_byte_range
from core.infra.media.youtube_resolver import YouTubeStreamInfo
import server


def test_parse_byte_range_variants() -> None:
    assert parse_byte_range(None) == (0, None, False, False)
    assert parse_byte_range("bytes=0-4") == (0, 4, True, False)
    assert parse_byte_range("bytes=1048576-") == (1048576, None, True, False)
    assert parse_byte_range("bytes=-512") == (0, None, True, True)


def test_stream_proxy_block_cache_prefetch_lru_and_403_refresh(tmp_path: Path) -> None:
    payload = bytes((i % 251 for i in range(900 * 1024)))
    total_len = len(payload)
    range_calls: list[str] = []
    version = {"expired": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if "expired=1" in str(request.url):
            return httpx.Response(403, content=b"forbidden")
        rng = request.headers.get("range", "")
        range_calls.append(rng)
        s, e, _, _ = parse_byte_range(rng)
        end = min(e if e is not None else total_len - 1, total_len - 1)
        body = payload[s : end + 1]
        return httpx.Response(
            206,
            content=body,
            headers={
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes {s}-{end}/{total_len}",
                "Content-Length": str(len(body)),
                "Accept-Ranges": "bytes",
            },
        )

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        proxy = UpstreamMediaStreamProxy(
            max_cache_bytes=16 * 1024 * 1024,
            block_bytes=256 * 1024,
            prefetch_blocks=2,
            prefetch_concurrency=2,
            small_probe_bytes=32 * 1024,
        )
        proxy._loop_clients[id(loop)] = httpx.AsyncClient(transport=httpx.MockTransport(handler))

        holder_info = SimpleNamespace(url="https://cdn.example/video.mp4?expired=1", is_live=False)

        def refresh_cb():
            version["expired"] = False
            return SimpleNamespace(url="https://cdn.example/video.mp4?expired=0", is_live=False)

        def make_req(range_hdr: str | None) -> SimpleNamespace:
            hdrs = {"range": range_hdr} if range_hdr else {}
            return SimpleNamespace(headers=hdrs)

        # 1) 첫 open-ended Range 요청: 403 자동 갱신 + 전체 본문 스트리밍 + 백그라운드 선행 프리패치 작동
        resp1 = await proxy.proxy_media(
            make_req("bytes=0-"),
            cache_key="vid1:1080p",
            info=holder_info,
            select_url=lambda si: si.url,
            select_headers=lambda si: {},
            refresh_info=refresh_cb,
        )
        assert resp1.status_code == 206
        assert resp1.headers["x-substream-stream-mode"] == "cached-pipeline"
        assert resp1.headers["content-range"] == f"bytes 0-{total_len - 1}/{total_len}"

        chunks1: list[bytes] = []
        async for chunk in resp1.body_iterator:
            chunks1.append(chunk)
        assert b"".join(chunks1) == payload
        assert version["expired"] is False

        # 백그라운드 프리패치 태스크 완료 대기
        if proxy._bg_tasks:
            await asyncio.gather(*list(proxy._bg_tasks), return_exceptions=True)

        calls_after_first = len(range_calls)
        assert calls_after_first >= 3

        # 2) 동일 영상 중간 Seek 재요청(쉐도잉 반복/화질 전환 시나리오): 업스트림 재호출 0회 (100% RAM 캐시 히트)
        resp2 = await proxy.proxy_media(
            make_req("bytes=262144-600000"),
            cache_key="vid1:1080p",
            info=SimpleNamespace(url="https://cdn.example/video.mp4?expired=0", is_live=False),
            select_url=lambda si: si.url,
            select_headers=lambda si: {},
        )
        assert resp2.status_code == 206
        chunks2: list[bytes] = []
        async for chunk in resp2.body_iterator:
            chunks2.append(chunk)
        assert b"".join(chunks2) == payload[262144 : 600000 + 1]
        assert len(range_calls) == calls_after_first

        stats = proxy.get_stream_stats("vid1:1080p")
        assert stats["measured_kbps"] > 0
        assert stats["prefetch_hits"] >= 1
        assert stats["cached_mb"] > 0

        await proxy.aclose()

    asyncio.run(scenario())


def test_youtube_stream_stats_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_info = YouTubeStreamInfo(
        video_id="statvid001",
        webpage_url="https://www.youtube.com/watch?v=statvid001",
        title="Stats Video",
        duration_sec=120.0,
        playback_url="https://video.example/360p.mp4",
        audio_url="https://audio.example/140.m4a",
        video_variants=[
            {"id": "1080p", "label": "1080p", "height": 1080, "url": "https://video.example/1080p.mp4"},
            {"id": "360p", "label": "360p", "height": 360, "url": "https://video.example/360p.mp4"},
        ],
    )
    monkeypatch.setattr(server.youtube_resolver, "resolve", lambda url, **kw: fake_info)
    server.stream_proxy._get_or_create_meta("statvid001:1080p", "video/mp4")
    server.stream_proxy._record_throughput("statvid001:1080p", 5 * 1024 * 1024, 1.0)

    try:
        with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
            res = client.get(
                "/api/media/youtube-stream-stats",
                params={"url": fake_info.webpage_url, "quality": "1080p"},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["ok"] is True
            assert body["quality"] == "1080p"
            assert body["measured_kbps"] > 30000
    finally:
        server.stream_proxy.invalidate_stream("statvid001:1080p")


def test_stream_proxy_403_recovers_with_local_fallback_file(tmp_path: Path) -> None:
    fallback_mp4 = tmp_path / "cached_fallback.mp4"
    fallback_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42fallbackbody")

    def always_403(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, content=b"forbidden")

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        proxy = UpstreamMediaStreamProxy(block_bytes=256 * 1024, prefetch_blocks=0)
        proxy._loop_clients[id(loop)] = httpx.AsyncClient(transport=httpx.MockTransport(always_403))

        resp = await proxy.proxy_media(
            SimpleNamespace(headers={"range": "bytes=0-"}),
            cache_key="vid403:1438p",
            info=SimpleNamespace(url="https://cdn.example/1438p.webm", is_live=False),
            select_url=lambda si: si.url,
            select_headers=lambda si: {},
            fallback_media_type="video/webm",
            local_fallback=lambda: fallback_mp4,
        )
        assert resp.status_code == 200
        assert resp.media_type == "video/mp4"
        assert Path(resp.path) == fallback_mp4
        await proxy.aclose()

    asyncio.run(scenario())


def test_stream_proxy_low_latency_handoff_still_uses_explicit_local_fallback_on_403(tmp_path: Path) -> None:
    fallback_m4a = tmp_path / "cached_audio.m4a"
    fallback_m4a.write_bytes(b"\x00\x00\x00\x18ftypM4A audiofallback")

    def always_403(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, content=b"forbidden")

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        proxy = UpstreamMediaStreamProxy(block_bytes=256 * 1024, prefetch_blocks=0)
        proxy._loop_clients[id(loop)] = httpx.AsyncClient(transport=httpx.MockTransport(always_403))

        resp = await proxy.proxy_media(
            SimpleNamespace(headers={"range": "bytes=0-"}),
            cache_key="vid403:audio",
            info=SimpleNamespace(url="https://cdn.example/audio.m4a", is_live=False),
            select_url=lambda si: si.url,
            select_headers=lambda si: {},
            fallback_media_type="audio/mp4",
            local_fallback=lambda: fallback_m4a,
            low_latency=True,
        )
        assert resp.status_code == 200
        assert Path(resp.path) == fallback_m4a
        await proxy.aclose()

    asyncio.run(scenario())


# ══════════════════════════════════════════════════════════════════════════════
# [test_storyboard.py]
# ══════════════════════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════════════════════
# [test_preview_transcoder.py]
# ══════════════════════════════════════════════════════════════════════════════

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from core.domain.models import MediaInfo
from core.infra.ffmpeg_audio import FfmpegAudioExtractor
from core.infra.media.preview_transcoder import MediaPreviewService
from server import app


def test_inspect_strategy_routing(tmp_path: Path, monkeypatch: Any) -> None:
    extractor = FfmpegAudioExtractor()
    svc = MediaPreviewService(tmp_path / "cache", extractor)

    def fake_probe(path: Path) -> MediaInfo:
        name = path.name
        if name == "ok.mp4":
            return MediaInfo(path, 10.0, True, audio_codec="aac", video_codec="h264")
        if name == "ac3.mkv":
            return MediaInfo(path, 10.0, True, audio_codec="ac3", video_codec="h264")
        if name == "hevc.mkv":
            return MediaInfo(path, 10.0, True, audio_codec="dts", video_codec="hevc")
        if name == "legacy.avi":
            return MediaInfo(path, 10.0, True, audio_codec="mp3", video_codec="mpeg4")
        raise RuntimeError("corrupt")

    monkeypatch.setattr(extractor, "probe", fake_probe)
    assert svc.inspect_strategy(tmp_path / "ok.mp4")[0] == "direct"
    assert svc.inspect_strategy(tmp_path / "ac3.mkv")[0] == "remux"
    assert svc.inspect_strategy(tmp_path / "hevc.mkv")[0] == "remux"
    assert svc.inspect_strategy(tmp_path / "hevc.mkv", force_h264=True)[0] == "transcode_h264"
    assert svc.inspect_strategy(tmp_path / "legacy.avi")[0] == "transcode_h264"
    assert svc.inspect_strategy(tmp_path / "broken.mp4")[0] == "direct"


def test_preview_cache_pruning_keeps_newest_file(tmp_path: Path) -> None:
    cache_dir = tmp_path / "preview_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    svc = MediaPreviewService(cache_dir, FfmpegAudioExtractor(), max_cache_files=2)

    f1 = cache_dir / "old1.mp4"
    f2 = cache_dir / "old2.mp4"
    f3 = cache_dir / "newest.mp4"
    for idx, p in enumerate((f1, f2, f3), start=1):
        p.write_bytes(b"x" * 1024)
        import os
        os.utime(p, (1000 + idx, 1000 + idx))

    svc._prune_cache(f3)
    assert not f1.exists()
    assert f2.exists()
    assert f3.exists()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg 미설치 환경")
def test_real_mkv_ac3_remux_and_force_h264_e2e(tmp_path: Path, monkeypatch: Any) -> None:
    import server

    sample_mkv = tmp_path / "sample_ac3.mkv"
    gen_cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "color=c=navy:s=320x240:d=1.5",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "ac3", "-b:a", "192k",
        "-shortest",
        str(sample_mkv),
    ]
    proc = subprocess.run(gen_cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0 and sample_mkv.is_file()

    isolated_cache = tmp_path / "preview_cache"
    isolated_preview = MediaPreviewService(isolated_cache, server.player_manager.audio_extractor)
    monkeypatch.setattr(server, "preview_service", isolated_preview)

    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    # 1) MKV + AC3 -> 고속 리먹스(H.264 copy + AAC) + Range 시크 지원
    resp = client.get("/api/media/preview", params={"path": str(sample_mkv)})
    assert resp.status_code == 200
    assert resp.headers.get("X-Substream-Preview-Mode") == "remux"
    assert resp.headers.get("accept-ranges") == "bytes"
    assert len(resp.content) > 1000

    range_resp = client.get(
        "/api/media/preview",
        params={"path": str(sample_mkv)},
        headers={"Range": "bytes=0-63"},
    )
    assert range_resp.status_code == 206
    assert len(range_resp.content) == 64

    cached_files = list(isolated_cache.glob("*.mp4"))
    assert len(cached_files) == 1
    probed = server.player_manager.audio_extractor.probe(cached_files[0])
    assert probed.video_codec == "h264"
    assert probed.audio_codec == "aac"

    # 2) force_h264=1 -> H.264 재인코딩 경로 검증
    h264_resp = client.get(
        "/api/media/preview",
        params={"path": str(sample_mkv), "force_h264": "1"},
    )
    assert h264_resp.status_code == 200
    assert h264_resp.headers.get("X-Substream-Preview-Mode") == "transcode_h264"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg 미설치 환경")
def test_preview_async_prepare_and_status_e2e(tmp_path: Path, monkeypatch: Any) -> None:
    import time
    import server

    sample_avi = tmp_path / "legacy_mpeg4.avi"
    gen_cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=1.5:size=320x240:rate=24",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
        "-c:v", "mpeg4", "-c:a", "ac3",
        str(sample_avi),
    ]
    proc = subprocess.run(gen_cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0 and sample_avi.is_file()

    isolated_cache = tmp_path / "preview_async_cache"
    isolated_preview = MediaPreviewService(isolated_cache, server.player_manager.audio_extractor)
    monkeypatch.setattr(server, "preview_service", isolated_preview)

    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    init_status = client.get("/api/media/preview/status", params={"path": str(sample_avi)})
    assert init_status.status_code == 200
    assert init_status.json()["state"] == "needed"

    prep = client.post("/api/media/preview/prepare", params={"path": str(sample_avi)})
    assert prep.status_code == 200
    assert prep.json()["state"] in {"running", "ready"}

    deadline = time.monotonic() + 15.0
    final_status = prep.json()
    while final_status.get("state") == "running" and time.monotonic() < deadline:
        time.sleep(0.1)
        sres = client.get("/api/media/preview/status", params={"path": str(sample_avi)})
        assert sres.status_code == 200
        final_status = sres.json()

    assert final_status["state"] == "ready"
    assert final_status["strategy"] == "transcode_h264"
    assert final_status["percent"] == 100.0


def test_inspect_strategy_caches_by_file_stat(tmp_path: Path, monkeypatch: Any) -> None:
    extractor = FfmpegAudioExtractor()
    svc = MediaPreviewService(tmp_path / "cache", extractor)
    sample = tmp_path / "movie.mp4"
    sample.write_bytes(b"mp4-v1")

    probe_calls = 0

    def fake_probe(path: Path) -> MediaInfo:
        nonlocal probe_calls
        probe_calls += 1
        return MediaInfo(path, 120.0, True, audio_codec="aac", video_codec="h264")

    monkeypatch.setattr(extractor, "probe", fake_probe)

    assert svc.inspect_strategy(sample)[0] == "direct"
    assert svc.inspect_strategy(sample)[0] == "direct"
    assert svc.inspect_strategy(sample)[0] == "direct"
    assert probe_calls == 1

    # force_h264=True는 별도 키로 동작하며 동일 파일 stat 캐시는 재사용됨
    assert svc.inspect_strategy(sample, force_h264=True)[0] == "transcode_h264"
    assert svc.inspect_strategy(sample, force_h264=True)[0] == "transcode_h264"
    assert probe_calls == 2

    # 파일 크기/mtime 변경 시 캐시 자동 무효화
    sample.write_bytes(b"mp4-v2-changed-size")
    assert svc.inspect_strategy(sample)[0] == "direct"
    assert probe_calls == 3


def test_bframe_missing_ctts_routes_to_dts2pts_remux(tmp_path: Path, monkeypatch: Any) -> None:
    import core.infra.media.preview_transcoder as pt

    extractor = FfmpegAudioExtractor()
    svc = MediaPreviewService(tmp_path / "cache", extractor)
    broken_mp4 = tmp_path / "broken_pts.mp4"
    broken_mp4.write_bytes(b"dummy-mp4-data")

    monkeypatch.setattr(
        extractor,
        "probe",
        lambda p: MediaInfo(p, 600.0, True, audio_codec="aac", video_codec="h264"),
    )
    monkeypatch.setattr(pt, "_stream_needs_bframe_pts_repair", lambda p, v: True)

    assert svc.inspect_strategy(broken_mp4)[0] == "remux"

    captured_cmds: list[list[str]] = []

    def fake_run(cmd, tmp_out, final_out, *, total_duration_sec=0.0, progress_cb=None):
        captured_cmds.append(list(cmd))
        final_out.parent.mkdir(parents=True, exist_ok=True)
        final_out.write_bytes(b"fixed-mp4")
        return True

    monkeypatch.setattr(svc, "_run_ffmpeg", fake_run)
    resolved_path, mode = svc.resolve_preview_file(broken_mp4)
    assert mode == "remux"
    assert resolved_path.is_file()
    assert len(captured_cmds) == 1
    assert "-bsf:v" in captured_cmds[0]
    assert "dts2pts" in captured_cmds[0]
    assert "-movflags" in captured_cmds[0]  # 소형 파일은 +faststart 유지


def test_mp4_has_ctts_atom_scanner(tmp_path: Path) -> None:
    import struct
    import core.infra.media.preview_transcoder as pt

    def _box(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I4s", 8 + len(payload), tag) + payload

    stbl_no_ctts = _box(b"stbl", _box(b"stts", b"\x00" * 16))
    mp4_no_ctts = tmp_path / "no_ctts.mp4"
    mp4_no_ctts.write_bytes(
        _box(b"ftyp", b"isom")
        + _box(b"moov", _box(b"trak", _box(b"mdia", _box(b"minf", stbl_no_ctts))))
    )
    assert pt._mp4_has_ctts_atom(mp4_no_ctts) is False

    stbl_with_ctts = _box(b"stbl", _box(b"stts", b"\x00" * 16) + _box(b"ctts", b"\x00" * 16))
    mp4_with_ctts = tmp_path / "with_ctts.mp4"
    mp4_with_ctts.write_bytes(
        _box(b"ftyp", b"isom")
        + _box(b"moov", _box(b"trak", _box(b"mdia", _box(b"minf", stbl_with_ctts))))
    )
    assert pt._mp4_has_ctts_atom(mp4_with_ctts) is True


def test_bframe_pts_repair_detects_real_lulu_anomaly_fast_if_available() -> None:
    import core.infra.media.preview_transcoder as pt

    sample = Path(r"E:\스트리밍\2D\LULU-144.mp4")
    if not sample.is_file():
        return
    assert pt._mp4_has_ctts_atom(sample) is False
    assert pt._stream_needs_bframe_pts_repair(sample, "h264") is True


def test_remux_preview_preserves_etag_and_if_range_seek(tmp_path: Path, monkeypatch: Any) -> None:
    import server
    import core.infra.media.preview_transcoder as pt

    isolated_cache = tmp_path / "preview_cache"
    svc = MediaPreviewService(isolated_cache, server.player_manager.audio_extractor)
    monkeypatch.setattr(server, "preview_service", svc)

    src_mp4 = tmp_path / "bframe_broken.mp4"
    src_mp4.write_bytes(b"src-bytes")
    payload = b"0123456789ABCDEF" * 16  # 256 bytes

    monkeypatch.setattr(
        svc._audio,
        "probe",
        lambda p: MediaInfo(p, 120.0, True, audio_codec="aac", video_codec="h264"),
    )
    monkeypatch.setattr(pt, "_stream_needs_bframe_pts_repair", lambda p, v: True)

    def fake_run(cmd, tmp_out, final_out, *, total_duration_sec=0.0, progress_cb=None):
        final_out.parent.mkdir(parents=True, exist_ok=True)
        final_out.write_bytes(payload)
        return True

    monkeypatch.setattr(svc, "_run_ffmpeg", fake_run)

    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    r1 = client.get(
        "/api/media/preview",
        params={"path": str(src_mp4)},
        headers={"Range": "bytes=0-31"},
    )
    assert r1.status_code == 206
    etag1 = r1.headers.get("etag")
    assert etag1

    # 연속 Range / If-Range 요청에서도 st_mtime 변경 없이 ETag가 고정되어 206을 반환해야 함
    r2 = client.get(
        "/api/media/preview",
        params={"path": str(src_mp4)},
        headers={"Range": "bytes=128-191", "If-Range": etag1},
    )
    assert r2.status_code == 206
    assert r2.headers.get("etag") == etag1
    assert r2.headers.get("content-range") == f"bytes 128-191/{len(payload)}"
    assert r2.content == payload[128:192]


def test_in_memory_lru_preserves_mtime_and_prunes_least_recent(tmp_path: Path, monkeypatch: Any) -> None:
    import os
    import time

    cache_dir = tmp_path / "preview_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    svc = MediaPreviewService(cache_dir, FfmpegAudioExtractor(), max_cache_files=2)

    f1 = cache_dir / "oldest.mp4"
    f2 = cache_dir / "newer.mp4"
    f3 = cache_dir / "brand_new.mp4"
    for idx, p in enumerate((f1, f2, f3), start=1):
        p.write_bytes(b"x" * 1024)
        os.utime(p, (1000 + idx, 1000 + idx))

    mtime_before = f1.stat().st_mtime
    svc._record_access(f1)
    assert f1.stat().st_mtime == mtime_before

    # f1은 디스크 mtime은 가장 오래됐지만 인메모리 최근 접근 기록으로 보호되어야 함
    time.sleep(0.01)
    svc._prune_cache(f3)
    assert f1.exists()
    assert not f2.exists()
    assert f3.exists()
