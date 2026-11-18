"""MKV/AC3/미지원 코덱 브라우저 미리보기 자동 호환(Remux/H.264 Transcode) 테스트."""

from __future__ import annotations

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
