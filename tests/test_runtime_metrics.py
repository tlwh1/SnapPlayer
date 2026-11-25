"""Phase 1: 최소 런타임 계측(연속 버퍼, 생산 속도 R, T_empty, TTS raw_duration_sec, heartbeat 연동) 테스트."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from config import AppSettings
from core.domain.interfaces import TtsEngineInterface
from core.domain.models import LivePlayerOptions
from core.domain.runtime_metrics import (
    LatencyWindowStats,
    ProductionRateTracker,
    compute_buffer_seconds,
    contiguous_ready_until,
    estimate_depletion_seconds,
)
from core.infra.tts.registry import TtsEngineRegistry
from core.service.live_player_service import LivePlayerSession
from core.service.tts_dubbing_service import TtsDubbingService


def _sine_wave(duration_sec: float, sr: int = 24000, freq: float = 220.0) -> np.ndarray:
    t = np.arange(int(duration_sec * sr), dtype=np.float32) / float(sr)
    return (0.35 * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)


class _DummyTtsEngine(TtsEngineInterface):
    engine_id = "supertonic"
    supports_native_speed = False
    supports_duration_control = False

    def __init__(self, duration_sec: float = 3.0, sr: int = 24000) -> None:
        self._dur = duration_sec
        self._sr = sr

    def list_voices(self) -> list[dict[str, str]]:
        return [{"id": "F1", "label": "F1", "gender": "female"}]

    def synthesize_waveform(self, text: str, **kwargs: Any) -> tuple[np.ndarray, int]:
        return _sine_wave(self._dur, sr=self._sr), self._sr


def test_contiguous_ready_until_buffer_and_depletion_math() -> None:
    intervals = [(0.0, 14.0), (20.0, 30.0)]
    assert contiguous_ready_until(intervals, 5.0) == 14.0
    assert compute_buffer_seconds(14.0, 5.0) == 9.0
    # 끊긴 틈(14~20)에 들어가면 연속 준비 끝은 현재 재생 위치로 제한
    assert contiguous_ready_until(intervals, 16.0) == 16.0
    assert compute_buffer_seconds(16.0, 16.0) == 0.0

    # P=1.0, R=0.8, B=8.0 -> T_empty = 40.0
    assert estimate_depletion_seconds(8.0, 1.0, 0.8) == 40.0
    # P=1.0, R=1.5 -> 고갈되지 않음(None)
    assert estimate_depletion_seconds(8.0, 1.0, 1.5) is None
    # 일시정지 / 배속 0 -> None
    assert estimate_depletion_seconds(8.0, 1.0, 0.2, paused=True) is None
    assert estimate_depletion_seconds(8.0, 0.0, 0.2) is None


def test_production_rate_tracker_handles_seek_and_intentional_idle() -> None:
    tracker = ProductionRateTracker(alpha=0.5, min_dt_sec=0.25)
    assert tracker.observe(10.0, 100.0, generation_id=1, is_working=True) is None
    # 2초 동안 타임라인 3.0초 전진 -> R = 1.5
    r1 = tracker.observe(13.0, 102.0, generation_id=1, is_working=True)
    assert r1 == pytest.approx(1.5, abs=0.01)

    # 버퍼 만충으로 의도적 idle(0초 전진) 시 R을 0으로 훼손하지 않음
    r2 = tracker.observe(13.0, 110.0, generation_id=1, is_working=False, buffer_full=True)
    assert r2 == pytest.approx(1.5, abs=0.01)

    # generation_id 변경(Seek) 시 기준 리셋
    r3 = tracker.observe(50.0, 112.0, generation_id=2, is_working=True)
    assert r3 is None
    r4 = tracker.observe(52.0, 114.0, generation_id=2, is_working=True)
    assert r4 == pytest.approx(1.0, abs=0.01)


def test_latency_window_stats_computes_last_and_p95() -> None:
    stats = LatencyWindowStats(maxlen=20)
    assert stats.snapshot() == {"last_ms": None, "p95_ms": None, "count": 0}
    for v in range(10, 210, 10):  # 10..200 (20개)
        stats.record(float(v))
    snap = stats.snapshot()
    assert snap["last_ms"] == 200.0
    assert snap["p95_ms"] == 190.0
    assert snap["count"] == 20


def test_tts_dubbing_service_and_api_expose_raw_duration_before_wsola(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = AppSettings(_env_file=None)
    registry = TtsEngineRegistry(settings)
    dummy = _DummyTtsEngine(duration_sec=2.8)
    monkeypatch.setattr(registry, "get", lambda _e="supertonic": dummy)

    svc = TtsDubbingService(registry)
    clip = svc.synthesize_clip(
        "길이 비교용 원시 길이 측정 문장입니다.",
        engine_id="supertonic",
        target_duration_sec=2.1,
        isochronous_mode=True,
    )
    assert clip is not None
    assert clip.isochronous_applied is True
    assert clip.raw_duration_sec == pytest.approx(2.8, abs=0.05)
    assert clip.duration_sec < clip.raw_duration_sec
    assert clip.synth_elapsed_ms >= 0.0

    # 동일 키 캐시 히트 시 raw_duration_sec는 유지되고 synth_elapsed_ms는 0.0
    cached = svc.synthesize_clip(
        "길이 비교용 원시 길이 측정 문장입니다.",
        engine_id="supertonic",
        target_duration_sec=2.1,
        isochronous_mode=True,
    )
    assert cached is not None
    assert cached.cached is True
    assert cached.raw_duration_sec == clip.raw_duration_sec
    assert cached.synth_elapsed_ms == 0.0

    import server as srv

    monkeypatch.setattr(srv.tts_registry, "get", lambda _e="supertonic": dummy)
    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50001))
    resp = client.post(
        "/api/tts/synthesize",
        json={
            "text": "헤더 원시 길이 노출 통합 검증 문장입니다.",
            "engine": "supertonic",
            "target_duration_sec": 2.0,
            "isochronous_mode": True,
        },
    )
    assert resp.status_code == 200
    raw_hdr = float(resp.headers["X-Substream-TTS-Raw-Duration"])
    dur_hdr = float(resp.headers["X-Substream-TTS-Duration"])
    synth_hdr = float(resp.headers["X-Substream-TTS-Synth-Ms"])
    assert raw_hdr == pytest.approx(2.8, abs=0.05)
    assert dur_hdr < raw_hdr
    assert synth_hdr >= 0.0


def test_live_session_heartbeat_exposes_stage_telemetry_and_backward_compat(tmp_path: Path) -> None:
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"00")
    opts = LivePlayerOptions(video_path=video, media_duration_sec=120.0)

    class _NoopExtractor:
        def get_media_duration(self, _p: Path) -> float:
            return 120.0

        def extract_pcm16_wav(self, *_args: Any, **_kwargs: Any) -> Path:
            raise AssertionError("not called")

    class _NoopCache:
        def get(self, *_a: Any, **_kw: Any) -> None:
            return None

        def put(self, *_a: Any, **_kw: Any) -> None:
            return None

    session = LivePlayerSession(
        session_id="test_metrics",
        options=opts,
        settings=AppSettings(_env_file=None),
        audio_extractor=_NoopExtractor(),
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=_NoopCache(),
    )
    with session._cond:
        session._asr_intervals.add(0.0, 45.0)
        session._intervals.add(0.0, 28.0)

    # 구버전 호출(position_sec, paused만 전달) 하위 호환 유지
    hb_legacy = session.heartbeat(10.0, paused=False)
    tel_legacy = hb_legacy["telemetry"]
    assert tel_legacy["contiguous_asr_ready_until"] == 45.0
    assert tel_legacy["contiguous_translation_ready_until"] == 28.0
    assert tel_legacy["asr_buffer_sec"] == 35.0
    assert tel_legacy["translation_buffer_sec"] == 18.0
    assert tel_legacy["contiguous_tts_ready_until"] is None
    assert tel_legacy["tts_active"] is False

    # 확장 호출(프론트엔드 TTS 버퍼·배속 전달)
    hb_full = session.heartbeat(
        10.0,
        paused=False,
        playback_rate=1.25,
        tts_ready_until_sec=22.0,
        tts_buffer_sec=12.0,
        tts_production_rate=0.75,
        tts_active=True,
    )
    tel_full = hb_full["telemetry"]
    assert tel_full["playback_rate"] == 1.25
    assert tel_full["contiguous_tts_ready_until"] == 22.0
    assert tel_full["tts_buffer_sec"] == 12.0
    assert tel_full["tts_production_rate"] == 0.75
    # 12.0 / (1.25 - 0.75) = 24.0
    assert tel_full["tts_t_empty_sec"] == 24.0
