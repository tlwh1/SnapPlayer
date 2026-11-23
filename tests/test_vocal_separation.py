"""1순위: 음원 분리(Mel-Band RoFormer · ClearerVoice · FFmpeg 폴백) 및 BGM 보존 서비스/API 테스트."""

from __future__ import annotations

import math
import shutil
import struct
import time
import wave
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from core.domain.models import VocalSeparationResult
from core.infra.media.vocal_separator import (
    ClearerVoiceSpeechEnhancer,
    FfmpegCenterCancelSeparator,
    MelBandRoFormerAdapter,
    VocalSeparatorRegistry,
)
from core.service.vocal_separation_service import VocalSeparationService


def _write_synthetic_stereo_wav(path: Path, duration_sec: float = 0.6, sample_rate: int = 16000) -> Path:
    """센터 보컬(440Hz 동일 위상) + 좌/우 패닝 BGM(220Hz/660Hz) 합성 스테레오 WAV를 생성합니다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(duration_sec * sample_rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            t = i / sample_rate
            vocal = 0.35 * math.sin(2.0 * math.pi * 440.0 * t)
            left = vocal + 0.3 * math.sin(2.0 * math.pi * 220.0 * t)
            right = vocal + 0.3 * math.sin(2.0 * math.pi * 660.0 * t)
            frames.extend(
                struct.pack(
                    "<hh",
                    max(-32767, min(32767, int(left * 32767))),
                    max(-32767, min(32767, int(right * 32767))),
                )
            )
        wf.writeframes(bytes(frames))
    return path


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg 미설치 환경")
def test_ffmpeg_center_cancel_separator_real_wav(tmp_path: Path) -> None:
    wav_path = _write_synthetic_stereo_wav(tmp_path / "sample.wav")
    sep = FfmpegCenterCancelSeparator()
    assert sep.is_available() is True

    out_dir = tmp_path / "out"
    result = sep.separate(wav_path, out_dir, stem_id="stem_test_01")
    assert isinstance(result, VocalSeparationResult)
    assert result.backend_id == "ffmpeg_center_cancel"
    assert result.instrumental_path.is_file()
    assert result.instrumental_path.stat().st_size > 100
    assert result.duration_sec > 0.3


def test_mel_band_roformer_adapter_mocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wav_path = _write_synthetic_stereo_wav(tmp_path / "in.wav", duration_sec=0.25)
    adapter = MelBandRoFormerAdapter(model_dir=tmp_path / "models")

    # audio_separator 미설치 시 명확한 오류 발생 검증
    monkeypatch.setattr(adapter, "is_available", lambda: False)
    with pytest.raises(RuntimeError):
        adapter.separate(wav_path, tmp_path / "out_err", stem_id="missing_pkg")

    # Mock Separator로 보컬/반주 스템 분리 경로 검증
    out_dir = tmp_path / "out_ok"
    out_dir.mkdir(parents=True, exist_ok=True)
    fake_inst = out_dir / "in_(Instrumental)_bs_roformer.m4a"
    fake_voc = out_dir / "in_(Vocals)_bs_roformer.m4a"

    class _FakeSeparator:
        def separate(self, src: str) -> list[str]:
            fake_inst.write_bytes(b"FAKE_M4A_INSTRUMENTAL" * 20)
            fake_voc.write_bytes(b"FAKE_M4A_VOCALS" * 20)
            return [fake_inst.name, fake_voc.name]

    monkeypatch.setattr(adapter, "is_available", lambda: True)
    monkeypatch.setattr(adapter, "_get_or_init_separator", lambda _out: _FakeSeparator())

    res = adapter.separate(wav_path, out_dir, stem_id="roformer_01")
    assert res.backend_id == "mel_band_roformer"
    assert res.instrumental_path.is_file()
    assert res.vocals_path is not None and res.vocals_path.is_file()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg 미설치 환경")
def test_clearervoice_enhancer_ffmpeg_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wav_path = _write_synthetic_stereo_wav(tmp_path / "noisy.wav", duration_sec=0.3)
    enhancer = ClearerVoiceSpeechEnhancer()
    monkeypatch.setattr(enhancer, "is_clearervoice_installed", lambda: False)

    out_wav = tmp_path / "enhanced.wav"
    res_path = enhancer.enhance(wav_path, out_wav)
    assert res_path == out_wav
    assert out_wav.is_file()
    assert out_wav.stat().st_size > 100


def test_vocal_separation_service_caching_and_lru(tmp_path: Path) -> None:
    wav_path = _write_synthetic_stereo_wav(tmp_path / "clip.wav", duration_sec=0.25)
    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models")

    fake_sep = MagicMock()
    fake_sep.backend_id = "fake_sep"
    fake_sep.is_available.return_value = True

    def _do_separate(inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None) -> VocalSeparationResult:
        out_dir.mkdir(parents=True, exist_ok=True)
        inst = out_dir / "instrumental.m4a"
        inst.write_bytes(b"X" * 2048)
        return VocalSeparationResult(
            stem_id=stem_id,
            instrumental_path=inst,
            vocals_path=None,
            backend_id="fake_sep",
            model_name="fake-roformer",
            duration_sec=0.25,
            cached=False,
        )

    fake_sep.separate.side_effect = _do_separate
    reg.get = lambda _backend="auto": fake_sep  # type: ignore[method-assign]

    svc = VocalSeparationService(registry=reg, cache_dir=tmp_path / "stems", max_cache_bytes=64 * 1024 * 1024)

    first = svc.start_separation(media_source=wav_path, media_identity="video_a", backend="auto")
    deadline = time.time() + 5.0
    while time.time() < deadline:
        status = svc.get_status(first["stem_id"])
        if status and status["status"] == "completed":
            break
        time.sleep(0.05)

    final_status = svc.get_status(first["stem_id"])
    assert final_status is not None
    assert final_status["status"] == "completed"
    assert final_status["instrumental_url"] == f"/api/audio/separation/{first['stem_id']}/instrumental"
    assert fake_sep.separate.call_count == 1

    # 동일 미디어 재요청 시 캐시 히트로 즉시 완료 반환
    second = svc.start_separation(media_source=wav_path, media_identity="video_a", backend="auto")
    assert second["status"] == "completed"
    assert fake_sep.separate.call_count == 1

    # 스템 파일 경로 조회 검증
    stem_file = svc.get_stem_path(first["stem_id"], "instrumental")
    assert stem_file is not None and stem_file.is_file()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg 미설치 환경")
def test_audio_separation_api_endpoints(tmp_path: Path) -> None:
    import server as srv

    wav_path = _write_synthetic_stereo_wav(tmp_path / "api_demo.wav", duration_sec=0.4)
    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    # 1) 백엔드 목록 조회
    resp = client.get("/api/audio/separation/backends")
    assert resp.status_code == 200
    body = resp.json()
    assert "backends" in body
    assert any(b["id"] == "ffmpeg_center_cancel" and b["available"] for b in body["backends"])

    # 2) 분리 작업 시작
    start_resp = client.post(
        "/api/audio/separation/start",
        json={"video_path": str(wav_path), "backend": "ffmpeg_center_cancel"},
    )
    assert start_resp.status_code == 200
    stem_id = start_resp.json()["stem_id"]

    # 3) 완료 폴링
    deadline = time.time() + 10.0
    st_body = {}
    while time.time() < deadline:
        st_resp = client.get(f"/api/audio/separation/{stem_id}")
        assert st_resp.status_code == 200
        st_body = st_resp.json()
        if st_body["status"] in ("completed", "failed"):
            break
        time.sleep(0.1)
    assert st_body["status"] == "completed", st_body

    # 4) 반주 파일 다운로드 및 HTTP Range (206 Partial Content) 지원 검증
    dl_resp = client.get(f"/api/audio/separation/{stem_id}/instrumental")
    assert dl_resp.status_code == 200
    assert len(dl_resp.content) > 100

    range_resp = client.get(
        f"/api/audio/separation/{stem_id}/instrumental",
        headers={"Range": "bytes=0-63"},
    )
    assert range_resp.status_code == 206
    assert len(range_resp.content) == 64


def test_proactor_winerror_10054_filter_isolates_only_benign_disconnect() -> None:
    import asyncio
    from types import SimpleNamespace
    from core.infra.asyncio_win_guard import (
        install_proactor_connection_reset_filter,
        is_benign_proactor_disconnect,
    )

    reset_exc = ConnectionResetError(10054, "현재 연결은 원격 호스트에 의해 강제로 끊겼습니다")
    assert (
        is_benign_proactor_disconnect(
            {
                "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
                "exception": reset_exc,
                "handle": SimpleNamespace(__repr__=lambda _s: "<Handle _ProactorBasePipeTransport._call_connection_lost(None)>"),
            }
        )
        is True
    )
    # 일반 비즈니스 로직 RuntimeError는 절대 억제되지 않아야 함
    assert (
        is_benign_proactor_disconnect(
            {
                "message": "Exception in callback something",
                "exception": RuntimeError("real bug"),
                "handle": None,
            }
        )
        is False
    )

    loop = asyncio.new_event_loop()
    try:
        captured: list[dict[str, Any]] = []
        loop.set_exception_handler(lambda _l, ctx: captured.append(ctx))
        assert install_proactor_connection_reset_filter(loop) is True
        assert install_proactor_connection_reset_filter(loop) is False  # 멱등성 보장

        loop.call_exception_handler(
            {
                "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
                "exception": reset_exc,
            }
        )
        assert captured == []

        loop.call_exception_handler(
            {
                "message": "Unhandled task exception",
                "exception": ValueError("unexpected"),
            }
        )
        assert len(captured) == 1
    finally:
        loop.close()
