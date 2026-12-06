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


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg 미설치 환경")
def test_ffmpeg_crossover_preserves_subbass_and_attenuates_center_vocals(tmp_path: Path) -> None:
    import subprocess
    import numpy as np

    sr = 44100
    t = np.linspace(0.0, 1.0, sr, endpoint=False)
    # 100Hz 중앙 킥/서브베이스 + 1200Hz 중앙 보컬 + 600Hz 스테레오 사이드 BGM
    sub_bass = 0.28 * np.sin(2 * np.pi * 100.0 * t)
    center_vocal = 0.32 * np.sin(2 * np.pi * 1200.0 * t)
    side_bgm = 0.24 * np.sin(2 * np.pi * 600.0 * t)
    left = sub_bass + center_vocal + side_bgm
    right = sub_bass + center_vocal - side_bgm
    stereo = np.stack([left, right], axis=1)
    pcm = np.clip(stereo * 32767.0, -32768, 32767).astype("<i2")

    in_wav = tmp_path / "mix_stereo.wav"
    with wave.open(str(in_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())

    sep = FfmpegCenterCancelSeparator()
    res = sep.separate(in_wav, tmp_path / "out_stereo", stem_id="crossover_stereo")
    decoded_wav = tmp_path / "decoded_out.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(res.instrumental_path),
            "-ar",
            str(sr),
            "-ac",
            "2",
            str(decoded_wav),
        ],
        check=True,
    )
    with wave.open(str(decoded_wav), "rb") as wf:
        out_samples = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float64) / 32768.0
    out_stereo = out_samples.reshape(-1, 2)
    mono_sum = 0.5 * (out_stereo[:, 0] + out_stereo[:, 1])
    side_diff = 0.5 * (out_stereo[:, 0] - out_stereo[:, 1])
    freqs = np.fft.rfftfreq(len(mono_sum), 1.0 / sr)
    spec_mid = np.abs(np.fft.rfft(mono_sum))
    spec_side = np.abs(np.fft.rfft(side_diff))

    def _band_peak(spec: np.ndarray, f_target: float) -> float:
        mask = (freqs >= f_target - 20.0) & (freqs <= f_target + 20.0)
        return float(np.max(spec[mask]))

    bass_out = _band_peak(spec_mid, 100.0)
    vocal_out = _band_peak(spec_mid, 1200.0)
    side_out = _band_peak(spec_side, 600.0)

    # 3밴드 크로스오버로 서브베이스(100Hz)와 사이드 BGM(600Hz)은 보존되고, 중앙 보컬(1200Hz)만 크게 감쇠됨
    assert bass_out > vocal_out * 2.5
    assert side_out > vocal_out * 2.0


def test_mel_band_roformer_adapter_reuses_loaded_model_and_enables_cuda_autocast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    import types

    created_calls: list[dict[str, Any]] = []
    load_calls: list[str] = []

    class _FakeSep:
        def __init__(self, **kwargs: Any) -> None:
            created_calls.append(kwargs)
            self.output_dir = kwargs["output_dir"]
            self.model_instance = types.SimpleNamespace(output_dir=kwargs["output_dir"])

        def load_model(self, *, model_filename: str) -> None:
            load_calls.append(model_filename)

        def separate(self, src: str) -> list[str]:
            out = Path(self.model_instance.output_dir)
            out.mkdir(parents=True, exist_ok=True)
            f = out / f"{Path(src).stem}_(Instrumental)_roformer.m4a"
            f.write_bytes(b"ROFORMER_INST" * 30)
            return [f.name]

    fake_mod = types.ModuleType("audio_separator.separator")
    fake_mod.Separator = _FakeSep  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
    monkeypatch.setitem(sys.modules, "audio_separator.separator", fake_mod)

    adapter = MelBandRoFormerAdapter(model_dir=tmp_path / "models")
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    monkeypatch.setattr(adapter, "_has_cuda_device", lambda: True)

    wav1 = _write_synthetic_stereo_wav(tmp_path / "a.wav", duration_sec=0.2)
    wav2 = _write_synthetic_stereo_wav(tmp_path / "b.wav", duration_sec=0.2)
    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"

    res1 = adapter.separate(wav1, out1, stem_id="s1")
    res2 = adapter.separate(wav2, out2, stem_id="s2")

    assert len(created_calls) == 1
    assert len(load_calls) == 1
    assert created_calls[0]["use_autocast"] is True
    assert created_calls[0]["output_single_stem"] == "Instrumental"
    assert created_calls[0]["mdxc_params"]["batch_size"] == 4
    assert res1.instrumental_path.parent == out1 and res1.instrumental_path.is_file()
    assert res2.instrumental_path.parent == out2 and res2.instrumental_path.is_file()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg 미설치 환경")
def test_vocal_separation_service_progressive_two_stage(tmp_path: Path) -> None:
    import threading

    wav_path = _write_synthetic_stereo_wav(tmp_path / "long_clip.wav", duration_sec=1.6)
    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models")

    stage1_done = threading.Event()
    allow_stage2 = threading.Event()

    fake_roformer = MagicMock()
    fake_roformer.backend_id = "mel_band_roformer"
    fake_roformer.is_available.return_value = True

    def _do_separate(inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None) -> VocalSeparationResult:
        out_dir.mkdir(parents=True, exist_ok=True)
        is_preview = stem_id.endswith("_p1")
        if not is_preview:
            stage1_done.set()
            allow_stage2.wait(timeout=5.0)
        inst = out_dir / "instrumental.m4a"
        inst.write_bytes((b"PARTIAL_BGM_" if is_preview else b"FULL_BGM_") * 64)
        return VocalSeparationResult(
            stem_id=stem_id,
            instrumental_path=inst,
            vocals_path=None,
            backend_id="mel_band_roformer",
            model_name="bs_roformer_test",
            duration_sec=0.6 if is_preview else 1.6,
            cached=False,
        )

    fake_roformer.separate.side_effect = _do_separate
    reg.get = lambda _backend="auto": fake_roformer  # type: ignore[method-assign]

    svc = VocalSeparationService(
        registry=reg,
        cache_dir=tmp_path / "stems",
        max_cache_bytes=64 * 1024 * 1024,
        progressive_min_duration_sec=0.8,
        progressive_preview_sec=0.6,
    )
    job = svc.start_separation(media_source=wav_path, media_identity="long_video", backend="auto", initial_seek_sec=0.2)
    stem_id = job["stem_id"]

    assert stage1_done.wait(timeout=5.0)
    partial_status = svc.get_status(stem_id)
    assert partial_status is not None
    assert partial_status["status"] == "partial"
    assert partial_status["is_partial"] is True
    assert partial_status["revision"] == 1
    assert partial_status["instrumental_url"] == f"/api/audio/separation/{stem_id}/instrumental?stage=partial&rev=1"
    partial_file = svc.get_stem_path(stem_id, "instrumental")
    assert partial_file is not None and partial_file.read_bytes().startswith(b"PARTIAL_BGM_")

    allow_stage2.set()
    deadline = time.time() + 5.0
    final_status = None
    while time.time() < deadline:
        st = svc.get_status(stem_id)
        if st and st["status"] == "completed":
            final_status = st
            break
        time.sleep(0.05)

    assert final_status is not None
    assert final_status["is_partial"] is False
    assert final_status["revision"] >= 2
    assert final_status["instrumental_url"] == f"/api/audio/separation/{stem_id}/instrumental"
    full_file = svc.get_stem_path(stem_id, "instrumental")
    assert full_file is not None and full_file.read_bytes().startswith(b"FULL_BGM_")
    assert fake_roformer.separate.call_count == 2


def test_vocal_separation_service_and_roformer_cancel_mid_inference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    import threading
    import types

    from fastapi.testclient import TestClient

    import server as srv
    from core.infra.media.vocal_separator import VocalSeparationCancelled

    batch_started = threading.Event()
    proceed_next_batch = threading.Event()
    calls_made = 0

    class _FakeSlowSep:
        def __init__(self, **kwargs: Any) -> None:
            self.output_dir = kwargs["output_dir"]
            self.model_instance = types.SimpleNamespace(
                output_dir=kwargs["output_dir"],
                model_run=types.SimpleNamespace(parameters=lambda: iter([types.SimpleNamespace(device="cpu")])),
                _run_roformer_model=self._step_run,
            )

        def _step_run(self, _part: Any) -> str:
            nonlocal calls_made
            # 실제 MDXCSeparator.demix처럼 model_run.parameters()가 항상 동작해야 함
            assert next(self.model_instance.model_run.parameters()).device == "cpu"
            calls_made += 1
            batch_started.set()
            proceed_next_batch.wait(timeout=3.0)
            return "ok"

        def load_model(self, *, model_filename: str) -> None:
            return None

        def separate(self, src: str) -> list[str]:
            # RoFormer demix 루프처럼 _run_roformer_model을 여러 스텝 반복 호출
            for _ in range(10):
                self.model_instance._run_roformer_model(None)
            return []

    fake_mod = types.ModuleType("audio_separator.separator")
    fake_mod.Separator = _FakeSlowSep  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
    monkeypatch.setitem(sys.modules, "audio_separator.separator", fake_mod)

    adapter = MelBandRoFormerAdapter(model_dir=tmp_path / "models")
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    monkeypatch.setattr(adapter, "_has_cuda_device", lambda: False)

    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models")
    reg.get = lambda _backend="auto": adapter  # type: ignore[method-assign]
    svc = VocalSeparationService(
        registry=reg,
        cache_dir=tmp_path / "stems",
        progressive_min_duration_sec=9999.0,
    )
    monkeypatch.setattr(srv, "vocal_separation_service", svc)

    wav_path = _write_synthetic_stereo_wav(tmp_path / "slow.wav", duration_sec=0.4)
    job = svc.start_separation(media_source=wav_path, media_identity="slow_clip", backend="auto")
    stem_id = job["stem_id"]

    assert batch_started.wait(timeout=5.0)
    with TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        cancel_resp = client.post(f"/api/audio/separation/{stem_id}/cancel")
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == "cancelled"

    proceed_next_batch.set()
    deadline = time.time() + 5.0
    final_status = None
    while time.time() < deadline:
        st = svc.get_status(stem_id)
        if st and st["status"] == "cancelled":
            final_status = st
            break
        time.sleep(0.05)

    assert final_status is not None
    assert final_status["status"] == "cancelled"
    assert calls_made == 1  # 첫 스텝 후 10회까지 안 가고 즉시 중단
    assert isinstance(VocalSeparationCancelled("x"), RuntimeError)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg 미설치 환경")
def test_vocal_separation_service_rolling_crossfade_horizon(tmp_path: Path) -> None:
    # 100초 가상 장시간 영상(무음 WAV 빠르게 생성) -> 18s 프리뷰(rev=1) -> +75s 롤링 확장(rev=2) -> 꼬리 병합(completed) 검증
    import subprocess

    long_wav = tmp_path / "long_100s.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "100", str(long_wav)],
        check=True,
    )
    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models")
    sep_calls: list[str] = []

    class _FakeFastRoformer:
        backend_id = "mel_band_roformer"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None) -> VocalSeparationResult:
            sep_calls.append(stem_id)
            out_dir.mkdir(parents=True, exist_ok=True)
            out_m4a = out_dir / "instrumental.m4a"
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(inp), "-c:a", "aac", "-b:a", "96k", str(out_m4a)],
                check=True,
            )
            with wave.open(str(inp), "rb") as wf:
                dur = float(wf.getnframes()) / float(max(1, wf.getframerate()))
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=out_m4a,
                vocals_path=None,
                backend_id="mel_band_roformer",
                model_name="bs_roformer_test",
                duration_sec=dur,
                cached=False,
            )

    reg.get = lambda _backend="auto": _FakeFastRoformer()  # type: ignore[method-assign]
    svc = VocalSeparationService(
        registry=reg,
        cache_dir=tmp_path / "stems",
        progressive_min_duration_sec=45.0,
        progressive_preview_sec=18.0,
    )
    res = svc.start_separation(media_source=long_wav, media_identity="long_100s", backend="auto", run_async=False)
    assert res["status"] == "completed"
    assert res["is_partial"] is False
    # 1단계 18s(_p1) -> 2단계 롤링 확장(_r2, 93s) -> 꼬리 병합(_tail, 100s) 순차 실행 (전체 중복 재분리 없음!)
    assert len(sep_calls) == 3
    assert sep_calls[0].endswith("_p1")
    assert sep_calls[1].endswith("_r2")
    assert sep_calls[2].endswith("_tail")
    final_file = svc.get_stem_path(res["stem_id"], "instrumental")
    assert final_file is not None and final_file.is_file()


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


def test_vocal_separation_progress_callback_and_eta_telemetry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import sys
    import types
    import core.infra.media.vocal_separator as vs

    wav = _write_synthetic_stereo_wav(tmp_path / "prog_in.wav", duration_sec=2.0)

    class _FakeProgSep:
        def __init__(self, **kwargs: Any) -> None:
            self.output_dir = Path(kwargs["output_dir"])
            self.model_instance = types.SimpleNamespace(
                output_dir=kwargs["output_dir"],
                model_run=types.SimpleNamespace(parameters=lambda: iter([types.SimpleNamespace(device="cpu")])),
                _roformer_chunk_starts=lambda *_args: [0, 100, 200, 300],
                _run_roformer_model=lambda *_args: "chunk_out",
            )

        def load_model(self, *, model_filename: str) -> None:
            return None

        def separate(self, inp_path: str) -> list[str]:
            starts = self.model_instance._roformer_chunk_starts(400, 100, 100)
            for _ in starts:
                self.model_instance._run_roformer_model(None)
            self.output_dir.mkdir(parents=True, exist_ok=True)
            inst = self.output_dir / "x_(Instrumental).wav"
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", inp_path, str(inst)],
                check=True,
            )
            return [str(inst)]

    fake_mod = types.ModuleType("audio_separator.separator")
    fake_mod.Separator = _FakeProgSep  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
    monkeypatch.setitem(sys.modules, "audio_separator.separator", fake_mod)

    adapter = vs.MelBandRoFormerAdapter(model_dir=tmp_path / "models")
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    monkeypatch.setattr(adapter, "_has_cuda_device", lambda: False)

    sep_out_dir = tmp_path / "sep_out"
    sep_out_dir.mkdir(parents=True, exist_ok=True)
    progress_events: list[tuple[int, int]] = []
    res = adapter.separate(
        wav,
        sep_out_dir,
        stem_id="prog_step_test",
        progress_callback=lambda done, total: progress_events.append((done, total)),
    )
    assert res.instrumental_path.is_file()
    assert progress_events == [(0, 4), (1, 4), (2, 4), (3, 4), (4, 4)]

    # 서비스 레이어가 progress_callback의 단계 비율과 ETA/단계 라벨을 job 상태에 반영해야 함
    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models")
    seen_pcts: list[float] = []

    class _FakeProgAdapter:
        backend_id = "mel_band_roformer"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None, progress_callback=None) -> VocalSeparationResult:
            out_dir.mkdir(parents=True, exist_ok=True)
            out_m4a = out_dir / "instrumental.m4a"
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(inp), "-c:a", "aac", "-b:a", "96k", str(out_m4a)],
                check=True,
            )
            if progress_callback:
                progress_callback(1, 2)
                snap = svc.get_status(stem_id)
                if snap:
                    seen_pcts.append(snap["progress_pct"])
                progress_callback(2, 2)
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=out_m4a,
                vocals_path=None,
                backend_id="mel_band_roformer",
                model_name="roformer_prog",
                duration_sec=2.0,
                cached=False,
            )

    reg.get = lambda _backend="auto": _FakeProgAdapter()  # type: ignore[method-assign]
    svc = VocalSeparationService(registry=reg, cache_dir=tmp_path / "stems2", progressive_min_duration_sec=100.0)
    final_job = svc.start_separation(media_source=wav, media_identity="prog_svc", backend="mel_band_roformer", run_async=False)
    assert final_job["status"] == "completed"
    assert final_job["progress_pct"] == 100.0
    assert final_job["eta_sec"] == 0.0
    assert "완료" in final_job["stage_label"]
    assert seen_pcts and 0.0 < seen_pcts[0] < 100.0


def test_htdemucs_auto_priority_and_versioned_rolling_without_windows_file_lock(
    tmp_path: Path,
) -> None:
    import subprocess
    from core.infra.media.vocal_separator import HtDemucsAdapter

    # 1) 모델 디렉터리에 htdemucs.yaml + .th 가중치가 없으면 auto가 기존 폴백으로 동작, 있으면 htdemucs 최우선
    empty_models = tmp_path / "empty_models"
    empty_models.mkdir()
    reg_empty = VocalSeparatorRegistry(model_dir=empty_models)
    assert isinstance(reg_empty.get("auto"), (MelBandRoFormerAdapter, FfmpegCenterCancelSeparator))

    full_models = tmp_path / "full_models"
    full_models.mkdir()
    (full_models / "htdemucs.yaml").write_text("models:\n  - 955717e8\n", encoding="utf-8")
    (full_models / "955717e8-test.th").write_bytes(b"stub")
    reg_full = VocalSeparatorRegistry(model_dir=full_models)
    if reg_full._htdemucs.is_available():
        assert isinstance(reg_full.get("auto"), HtDemucsAdapter)

    # 2) 중간 시점(initial_seek_sec=30s) 시작 + rev=1 부분 파일을 열어 둔 상태(Windows 파일 잠금 시뮬레이션)에서도
    #    롤링이 WinError 32 없이 버전별 파일(r1 -> r2 -> tail -> head)로 끝까지 완료되어야 함
    long_wav = tmp_path / "long_130s.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "130", str(long_wav)],
        check=True,
    )
    sep_calls: list[str] = []
    held_handles: list[Any] = []

    class _FakeLockTestAdapter:
        backend_id = "htdemucs"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None, progress_callback=None) -> VocalSeparationResult:
            sep_calls.append(stem_id)
            # _r2 시작 시점에 rev=1 부분 파일이 실제로 열려 있는 Windows 스트리밍 상황 시뮬레이션
            if stem_id.endswith("_r2"):
                r1_files = list((tmp_path / "stems_lock").rglob("instrumental_partial_r1.*"))
                assert r1_files, "버전별 부분 파일(instrumental_partial_r1)이 생성되어야 합니다"
                held_handles.append(open(r1_files[0], "rb"))
            out_dir.mkdir(parents=True, exist_ok=True)
            out_m4a = out_dir / "instrumental.m4a"
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(inp), "-c:a", "aac", "-b:a", "96k", str(out_m4a)],
                check=True,
            )
            with wave.open(str(inp), "rb") as wf:
                dur = float(wf.getnframes()) / float(max(1, wf.getframerate()))
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=out_m4a,
                vocals_path=None,
                backend_id="htdemucs",
                model_name="htdemucs",
                duration_sec=dur,
                cached=False,
            )

    reg_lock = VocalSeparatorRegistry(model_dir=tmp_path / "models_lock")
    reg_lock.get = lambda _backend="auto": _FakeLockTestAdapter()  # type: ignore[method-assign]
    svc = VocalSeparationService(
        registry=reg_lock,
        cache_dir=tmp_path / "stems_lock",
        progressive_min_duration_sec=45.0,
        progressive_preview_sec=18.0,
    )
    try:
        res = svc.start_separation(
            media_source=long_wav,
            media_identity="long_130s_mid",
            backend="auto",
            initial_seek_sec=30.0,
            run_async=False,
        )
    finally:
        for h in held_handles:
            h.close()

    assert res["status"] == "completed"
    assert res["is_partial"] is False
    # 전체 재분리(stem_id 단독 호출) 없이 _p1 -> _r2 -> _tail -> _head로 중복 연산 0 완료!
    assert sep_calls[0].endswith("_p1")
    assert any(c.endswith("_r2") for c in sep_calls)
    assert any(c.endswith("_tail") for c in sep_calls)
    assert sep_calls[-1].endswith("_head")
    assert res["stem_id"] not in sep_calls


def test_vocal_separation_preempt_and_wav_crossfade(tmp_path: Path) -> None:
    """영상 전환 선점 취소(preempt_other_active)와 무손실 NumPy WAV 크로스페이드를 검증합니다."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    import subprocess
    import threading

    wav_a = _write_synthetic_stereo_wav(tmp_path / "chunk_a.wav", duration_sec=1.0, sample_rate=44100)
    wav_b = _write_synthetic_stereo_wav(tmp_path / "chunk_b.wav", duration_sec=1.0, sample_rate=44100)

    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models_preempt")
    svc = VocalSeparationService(
        registry=reg,
        cache_dir=tmp_path / "stems_preempt",
        progressive_min_duration_sec=45.0,
        progressive_preview_sec=18.0,
    )

    merged_wav = tmp_path / "merged.wav"
    svc._crossfade_audio_files(wav_a, wav_b, merged_wav, overlap_sec=0.35)
    assert merged_wav.is_file()
    with wave.open(str(merged_wav), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getframerate() == 44100
        dur = float(wf.getnframes()) / float(wf.getframerate())
        assert 1.55 <= dur <= 1.75

    vid_a = tmp_path / "vid_a.wav"
    vid_b = tmp_path / "vid_b.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "2", str(vid_a)],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "2", str(vid_b)],
        check=True,
    )

    a_entered = threading.Event()
    a_cancelled = threading.Event()

    class _PreemptTestAdapter:
        backend_id = "htdemucs"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None, progress_callback=None) -> VocalSeparationResult:
            if "vid_a" in stem_id or stem_id == svc.build_stem_id("vid_a_id", backend="htdemucs"):
                a_entered.set()
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    if cancel_check and cancel_check():
                        a_cancelled.set()
                        raise RuntimeError("cancelled")
                    time.sleep(0.02)
            out_dir.mkdir(parents=True, exist_ok=True)
            out_m4a = out_dir / "instrumental.m4a"
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(inp), "-c:a", "aac", "-b:a", "96k", str(out_m4a)],
                check=True,
            )
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=out_m4a,
                vocals_path=None,
                backend_id="htdemucs",
                model_name="htdemucs",
                duration_sec=2.0,
                cached=False,
            )

    reg.get = lambda _backend="auto": _PreemptTestAdapter()  # type: ignore[method-assign]
    res_a = svc.start_separation(
        media_source=vid_a,
        media_identity="vid_a_id",
        backend="auto",
        run_async=True,
        preempt_other_active=True,
    )
    assert a_entered.wait(timeout=3.0), "기존 영상 A 분리 작업이 시작되어야 합니다"

    res_b = svc.start_separation(
        media_source=vid_b,
        media_identity="vid_b_id",
        backend="auto",
        run_async=True,
        preempt_other_active=True,
    )
    assert a_cancelled.wait(timeout=3.0), "새 영상 B 전환 시 기존 영상 A 분리 작업이 즉시 선점 취소되어야 합니다"
    status_a = svc.get_status(res_a["stem_id"])
    assert status_a is not None and status_a["status"] == "cancelled"

    deadline = time.monotonic() + 5.0
    status_b = None
    while time.monotonic() < deadline:
        status_b = svc.get_status(res_b["stem_id"])
        if status_b and status_b["status"] == "completed":
            break
        time.sleep(0.05)
    assert status_b is not None and status_b["status"] == "completed"


def test_urgent_vocal_sep_priority_and_rolling_r2_clamping(tmp_path: Path) -> None:
    """실시간 자막 버퍼 기준 양보 임계치(15s)와 긴급 BGM 2차 청크 20초 분할·위치 보고를 검증합니다."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    import subprocess
    import threading
    from core.runtime_env import (
        is_urgent_vocal_sep_busy,
        reset_urgent_vocal_sep_activity_for_tests,
        urgent_vocal_sep_activity,
    )
    from core.service.live_player_service import LivePlayerSession

    reset_urgent_vocal_sep_activity_for_tests()
    try:
        sess = LivePlayerSession.__new__(LivePlayerSession)
        sess.stop_flag = False

        # 1) 선행 자막이 15초 미만(8초)이면 긴급 보컬 분리 중에도 자막 우선 (즉시 복귀)
        with urgent_vocal_sep_activity():
            assert is_urgent_vocal_sep_busy() is True
            t0 = time.monotonic()
            sess._yield_for_gpu_tts(None, 8.0, max_wait_sec=1.0)
            assert (time.monotonic() - t0) < 0.08

        # 2) 선행 자막이 15초 이상(18초)이면 긴급 보컬 분리 완료까지 양보
        released = threading.Event()

        def _hold_urgent() -> None:
            with urgent_vocal_sep_activity():
                time.sleep(0.16)
            released.set()

        th = threading.Thread(target=_hold_urgent, daemon=True)
        th.start()
        time.sleep(0.03)
        t1 = time.monotonic()
        sess._yield_for_gpu_tts(None, 18.0, max_wait_sec=1.0)
        elapsed = time.monotonic() - t1
        th.join(timeout=2.0)
        assert released.is_set()
        assert elapsed >= 0.08
    finally:
        reset_urgent_vocal_sep_activity_for_tests()

    # 3) run_async=True + 긴급 BGM 상태(live_status_fn)에서 2차 청크(_r2)가 20초 폭으로 민첩 분할되는지 확인
    long_wav = tmp_path / "long_100s.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "100", str(long_wav)],
        check=True,
    )
    seen_calls: list[tuple[str, float]] = []

    class _SpanCheckAdapter:
        backend_id = "htdemucs"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None, progress_callback=None) -> VocalSeparationResult:
            with wave.open(str(inp), "rb") as wf:
                dur = float(wf.getnframes()) / float(max(1, wf.getframerate()))
            seen_calls.append((stem_id, dur))
            out_dir.mkdir(parents=True, exist_ok=True)
            out_wav = out_dir / "instrumental.wav"
            shutil.copyfile(inp, out_wav)
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=out_wav,
                vocals_path=None,
                backend_id="htdemucs",
                model_name="htdemucs",
                duration_sec=dur,
                cached=False,
            )

    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models_r2")
    reg.get = lambda _backend="auto": _SpanCheckAdapter()  # type: ignore[method-assign]
    svc = VocalSeparationService(
        registry=reg,
        cache_dir=tmp_path / "stems_r2",
        progressive_min_duration_sec=45.0,
        progressive_preview_sec=18.0,
    )
    started = svc.start_separation(
        media_source=long_wav,
        media_identity="long_100s_urgent",
        backend="auto",
        run_async=True,
        live_status_fn=lambda: (2.0, 25.0),
    )
    svc.report_playback_position(started["stem_id"], 5.5)

    deadline = time.monotonic() + 8.0
    final_st = None
    while time.monotonic() < deadline:
        final_st = svc.get_status(started["stem_id"])
        if final_st and final_st["status"] == "completed":
            break
        time.sleep(0.05)
    assert final_st is not None and final_st["status"] == "completed"
    r2_items = [dur for sid, dur in seen_calls if sid.endswith("_r2")]
    assert r2_items, f"_r2 청크가 호출되어야 합니다: {seen_calls}"
    # 20s 청크 + 0.35s overlap ≈ 20.35s (기존 40.35s 대비 절반 분할)
    assert r2_items[0] <= 21.5, f"긴급 BGM 시 _r2는 20초 상한이어야 합니다: {r2_items[0]}"


def test_vocal_separation_relocates_cursor_immediately_on_forward_seek(tmp_path: Path) -> None:
    """재생 커서가 처리 윈도우 밖으로 크게 스킵하면 중간 구간을 다 기다리지 않고 즉시 스킵 위치 스템을 분리합니다."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    import subprocess
    import threading

    long_wav = tmp_path / "long_150s.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "150", str(long_wav)],
        check=True,
    )
    sep_order: list[str] = []
    first_partial_seen = threading.Event()
    cur_playback = [2.0]

    class _JumpAdapter:
        backend_id = "htdemucs"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None, progress_callback=None) -> VocalSeparationResult:
            sep_order.append(stem_id)
            with wave.open(str(inp), "rb") as wf:
                dur = float(wf.getnframes()) / float(max(1, wf.getframerate()))
            out_dir.mkdir(parents=True, exist_ok=True)
            out_wav = out_dir / "instrumental.wav"
            shutil.copyfile(inp, out_wav)
            if stem_id.endswith("_p1"):
                cur_playback[0] = 95.0  # 1단계 완료 시점에 사용자가 95초로 크게 스킵한 상황 모사
                first_partial_seen.set()
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=out_wav,
                vocals_path=None,
                backend_id="htdemucs",
                model_name="htdemucs",
                duration_sec=dur,
                cached=False,
            )

    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models_jump")
    reg.get = lambda _backend="auto": _JumpAdapter()  # type: ignore[method-assign]
    svc = VocalSeparationService(
        registry=reg,
        cache_dir=tmp_path / "stems_jump",
        progressive_min_duration_sec=24.0,
        progressive_preview_sec=14.0,
    )
    started = svc.start_separation(
        media_source=long_wav,
        media_identity="long_150s_jump",
        backend="auto",
        run_async=True,
        live_status_fn=lambda: (cur_playback[0], 30.0),
    )
    deadline = time.monotonic() + 12.0
    final_st = None
    while time.monotonic() < deadline:
        final_st = svc.get_status(started["stem_id"])
        if final_st and final_st["status"] == "completed":
            break
        time.sleep(0.05)

    assert final_st is not None and final_st["status"] == "completed"
    assert sep_order[0].endswith("_p1")
    # 중간 구간(_r2)을 순차 분리하기 전에 스킵 위치(_j1)를 2번째로 즉시 분리해야 함
    assert sep_order[1].endswith("_j1"), f"expected immediate _j1 after _p1, got {sep_order}"
    assert sep_order[-1].endswith("_head")


def test_vocal_separation_prioritizes_initial_subtitles_and_trims_r2_when_subtitle_buffer_tight(tmp_path: Path) -> None:
    """실시간 우선순위: 초기 자막 10초 미확보 시 잠시 양보하고, 자막 여유 <18s 구간에서는 롤링 청크를 24초 이하로 절제합니다."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    import subprocess
    import threading

    long_wav = tmp_path / "long_110s_prio.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "110", str(long_wav)],
        check=True,
    )
    t_start = time.monotonic()
    p1_started_after_sub = []
    seen_calls: list[tuple[str, float]] = []
    sub_ahead = [1.5]
    cur_pb = [1.0]

    def _promote_sub_later() -> None:
        time.sleep(0.28)
        sub_ahead[0] = 13.0

    threading.Thread(target=_promote_sub_later, daemon=True).start()

    class _PriorityAdapter:
        backend_id = "htdemucs"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None, progress_callback=None) -> VocalSeparationResult:
            with wave.open(str(inp), "rb") as wf:
                dur = float(wf.getnframes()) / float(max(1, wf.getframerate()))
            seen_calls.append((stem_id, dur))
            if stem_id.endswith("_p1"):
                p1_started_after_sub.append((sub_ahead[0], time.monotonic() - t_start))
                # p1 이후 BGM은 20초 앞섰으나(18s+ 충족), 자막 버퍼는 13초(<18s)인 상황 유지
                cur_pb[0] = 2.0
            elif stem_id.endswith("_r2"):
                # _r2 청크 이후 번역 버퍼가 안전권(22초)으로 확장된 상태 모사
                sub_ahead[0] = 22.0
            out_dir.mkdir(parents=True, exist_ok=True)
            out_wav = out_dir / "instrumental.wav"
            shutil.copyfile(inp, out_wav)
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=out_wav,
                vocals_path=None,
                backend_id="htdemucs",
                model_name="htdemucs",
                duration_sec=dur,
                cached=False,
            )

    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models_prio")
    reg.get = lambda _backend="auto": _PriorityAdapter()  # type: ignore[method-assign]
    svc = VocalSeparationService(
        registry=reg,
        cache_dir=tmp_path / "stems_prio",
        progressive_min_duration_sec=45.0,
        progressive_preview_sec=22.0,
    )
    started = svc.start_separation(
        media_source=long_wav,
        media_identity="long_110s_prio",
        backend="auto",
        run_async=True,
        live_status_fn=lambda: (cur_pb[0], sub_ahead[0]),
    )
    deadline = time.monotonic() + 10.0
    final_st = None
    while time.monotonic() < deadline:
        final_st = svc.get_status(started["stem_id"])
        if final_st and final_st["status"] == "completed":
            break
        time.sleep(0.05)

    assert final_st is not None and final_st["status"] == "completed"
    assert p1_started_after_sub and p1_started_after_sub[0][0] >= 10.0
    r2_items = [dur for sid, dur in seen_calls if sid.endswith("_r2")]
    assert r2_items and r2_items[0] <= 25.0, f"자막 버퍼 13s(<18s)에서는 _r2가 24s(+overlap) 이하로 절제되어야 합니다: {r2_items}"


def test_vocal_separation_yields_when_subtitles_starved_and_resumes_after_sub_recovers(tmp_path: Path) -> None:
    """실시간 우선순위: BGM 안전 버퍼(>=14s) 확보 상태에서 자막 버퍼가 10초 미만이면 GPU를 양보하고 회복 후 재개합니다."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    import subprocess
    import threading

    long_wav = tmp_path / "long_95s_yield.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "95", str(long_wav)],
        check=True,
    )
    r2_started_at = []
    p1_finished_at = []
    sub_ahead = [12.0]
    cur_pb = [1.0]

    class _YieldCheckAdapter:
        backend_id = "htdemucs"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None, progress_callback=None) -> VocalSeparationResult:
            with wave.open(str(inp), "rb") as wf:
                dur = float(wf.getnframes()) / float(max(1, wf.getframerate()))
            if stem_id.endswith("_p1"):
                p1_finished_at.append(time.monotonic())
                # p1 완료 직후 자막 버퍼가 위험 구간(4.0s)으로 하락한 상태 모사 -> BGM은 최소 14s 있으므로 양보 대기해야 함
                sub_ahead[0] = 4.0

                def _recover_sub_after_delay() -> None:
                    time.sleep(0.45)
                    sub_ahead[0] = 20.0

                threading.Thread(target=_recover_sub_after_delay, daemon=True).start()
            elif stem_id.endswith("_r2"):
                r2_started_at.append((sub_ahead[0], time.monotonic()))
            out_dir.mkdir(parents=True, exist_ok=True)
            out_wav = out_dir / "instrumental.wav"
            shutil.copyfile(inp, out_wav)
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=out_wav,
                vocals_path=None,
                backend_id="htdemucs",
                model_name="htdemucs",
                duration_sec=dur,
                cached=False,
            )

    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models_yield")
    reg.get = lambda _backend="auto": _YieldCheckAdapter()  # type: ignore[method-assign]
    svc = VocalSeparationService(
        registry=reg,
        cache_dir=tmp_path / "stems_yield",
        progressive_min_duration_sec=40.0,
        progressive_preview_sec=18.0,
    )
    started = svc.start_separation(
        media_source=long_wav,
        media_identity="long_95s_yield",
        backend="auto",
        run_async=True,
        live_status_fn=lambda: (cur_pb[0], sub_ahead[0]),
    )
    deadline = time.monotonic() + 10.0
    final_st = None
    while time.monotonic() < deadline:
        final_st = svc.get_status(started["stem_id"])
        if final_st and final_st["status"] == "completed":
            break
        time.sleep(0.05)

    assert final_st is not None and final_st["status"] == "completed"
    assert r2_started_at and p1_finished_at
    assert r2_started_at[0][0] >= 10.0, f"자막 회복 전 BGM이 선점했습니다: {r2_started_at}"
    assert r2_started_at[0][1] - p1_finished_at[0] >= 0.35


