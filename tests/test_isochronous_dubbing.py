"""4순위: IndexTTS 2 / 2.5 등시성 발화 길이 제어 및 범용 Isochronous 더빙 테스트."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from config import AppSettings
from core.domain.interfaces import TtsEngineInterface
from core.infra.tts.indextts_adapter import (
    IndexTts2Adapter,
    compute_duration_token_budget,
    decode_wav_bytes_to_mono_float32,
)
from core.infra.tts.registry import TtsEngineRegistry
from core.service.tts_dubbing_service import TtsDubbingService, encode_wav_pcm16


def _sine_wave(duration_sec: float, sr: int = 24000, freq: float = 220.0) -> np.ndarray:
    t = np.arange(int(duration_sec * sr), dtype=np.float32) / float(sr)
    return (0.35 * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)


class _DummyEngine(TtsEngineInterface):
    engine_id = "supertonic"
    supports_native_speed = False
    supports_duration_control = False

    def __init__(self, duration_sec: float = 3.0, sr: int = 24000) -> None:
        self._dur = duration_sec
        self._sr = sr
        self.calls: list[dict[str, Any]] = []

    def list_voices(self) -> list[dict[str, str]]:
        return [{"id": "F1", "label": "F1", "gender": "female"}]

    def synthesize_waveform(self, text: str, **kwargs: Any) -> tuple[np.ndarray, int]:
        self.calls.append({"text": text, **kwargs})
        return _sine_wave(self._dur, sr=self._sr), self._sr


def test_supertonic_fits_moderately_short_speech_without_padding_reactions(monkeypatch):
    class DeferredEngine(_DummyEngine):
        def synthesize_waveform(self, text: str, *, defer_time_stretch=False, **kwargs):
            assert defer_time_stretch
            return super().synthesize_waveform(text, **kwargs)

    engine = DeferredEngine(duration_sec=1.5)
    registry = TtsEngineRegistry(AppSettings())
    monkeypatch.setattr(registry, "get", lambda _: engine)
    service = TtsDubbingService(registry)
    baseline = service.synthesize_clip("보통 길이의 문장이야.", target_duration_sec=1.75, max_duration_sec=2.2)
    aligned = service.synthesize_clip("보통 길이의 문장이야.", target_duration_sec=1.75,
                                      max_duration_sec=2.2, isochronous_mode=True)
    assert baseline and aligned
    assert baseline.duration_sec + 0.12 < aligned.duration_sec <= 1.75
    assert aligned.applied_speed >= 0.95

    engine._dur = 0.5
    reaction = service.synthesize_clip("응!", target_duration_sec=1.75,
                                       max_duration_sec=2.2, isochronous_mode=True)
    assert reaction and reaction.duration_sec < 0.55


def test_indextts2_duration_tokens_payload_and_http_mock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert compute_duration_token_budget(None) is None
    assert compute_duration_token_budget(2.4) == 120
    assert compute_duration_token_budget(0.2) == 20  # min_tokens 클램프

    ref_wav = tmp_path / "ref.wav"
    ref_wav.write_bytes(encode_wav_pcm16(_sine_wave(0.5), 24000))

    adapter = IndexTts2Adapter(api_url="http://127.0.0.1:7865")
    payload = adapter.build_request_payload(
        "안녕하세요, 스냅플레이어입니다.",
        voice_id="clone",
        lang="ko",
        target_duration_sec=2.4,
        ref_audio_path=str(ref_wav),
        emotion_prompt="cheerful and confident",
        emotion_alpha=0.75,
    )
    assert payload["duration_control"] is True
    assert payload["target_duration_sec"] == 2.4
    assert payload["duration_tokens"] == 120
    assert payload["emotion_prompt"] == "cheerful and confident"
    assert payload["emotion_alpha"] == 0.75
    assert "speaker_ref_base64" in payload

    # HTTP 모킹으로 WAV 디코딩 검증
    expected_wav = encode_wav_pcm16(_sine_wave(2.35, sr=24000), 24000)
    monkeypatch.setattr(adapter, "_request_wav_bytes", lambda _p: expected_wav)

    samples, sr = adapter.synthesize_waveform(
        "테스트 문장입니다.",
        target_duration_sec=2.4,
        emotion_prompt="calm",
    )
    assert sr == 24000
    assert abs((samples.size / sr) - 2.35) < 0.05
    assert adapter.is_loaded is True


def test_indextts2_graceful_fallback_when_unconfigured() -> None:
    fallback = _DummyEngine(duration_sec=1.5)
    adapter = IndexTts2Adapter(
        api_url="",
        fallback_engine_factory=lambda: fallback,
        fallback_engine_name="supertonic",
    )
    assert adapter.is_available() is False
    samples, sr = adapter.synthesize_waveform("폴백 테스트", speaker_gender="male")
    assert sr == 24000
    assert len(fallback.calls) == 1
    assert fallback.calls[0]["voice_id"] == "M1"
    assert samples.size > 0


def test_universal_isochronous_duration_fitting_compress_and_stretch(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1) 생성 오디오(3.0s) > 목표 슬롯(2.2s) -> 자연 범위 내 WSOLA 압축으로 등시성 맞춤
    dummy_long = _DummyEngine(duration_sec=3.0)

    class _FakeReg:
        def get(self, _engine_id: str) -> TtsEngineInterface:
            return dummy_long

        def list_engines(self) -> list[dict[str, Any]]:
            return []

    svc = TtsDubbingService(_FakeReg())  # type: ignore[arg-type]
    clip_fast = svc.synthesize_clip(
        "긴 문장을 목표 슬롯에 맞춰 등시성 압축합니다.",
        engine_id="supertonic",
        target_duration_sec=2.2,
        isochronous_mode=True,
    )
    assert clip_fast is not None
    assert clip_fast.isochronous_applied is True
    assert clip_fast.duration_sec < 2.5

    from core.service import tts_dubbing_service

    real_stretch = tts_dubbing_service.wsola_time_stretch
    passes = []

    def record_stretch(samples, sample_rate, factor):
        passes.append(factor)
        return real_stretch(samples, sample_rate, factor)

    monkeypatch.setattr(tts_dubbing_service, "wsola_time_stretch", record_stretch)
    combined = svc.synthesize_clip(
        "다음 발화에 맞추기 위해 슬롯 제한도 적용합니다.",
        target_duration_sec=2.7,
        max_duration_sec=2.1,
        isochronous_mode=True,
    )
    assert combined is not None
    assert combined.duration_sec <= 2.1
    assert len(passes) == 1

    # 2) 생성 오디오(1.2s) < 목표 슬롯(2.4s) -> 자연 하한(0.86x) 내에서 부드럽게 늘림
    dummy_short = _DummyEngine(duration_sec=1.2)
    svc_short = TtsDubbingService(
        type("_R", (), {"get": lambda self, _e: dummy_short, "list_engines": lambda self: []})()  # type: ignore[arg-type]
    )
    clip_slow = svc_short.synthesize_clip(
        "짧은 문장을 부드럽게 확장합니다.",
        engine_id="supertonic",
        target_duration_sec=2.4,
        isochronous_mode=True,
    )
    assert clip_slow is not None
    assert clip_slow.isochronous_applied is True
    assert clip_slow.duration_sec > 1.25


def test_tts_registry_lists_indextts2_and_api_schema_accepts_isochronous_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = AppSettings(_env_file=None, indextts_api_url="http://127.0.0.1:7865")
    reg = TtsEngineRegistry(settings)
    engines = reg.list_engines()
    idx_entry = next((e for e in engines if e["id"] == "indextts2"), None)
    assert idx_entry is not None
    assert idx_entry["duration_control"] is True
    assert idx_entry["voice_cloning"] is True
    assert idx_entry["available"] is True
    assert reg.get("indextts25").engine_id == "indextts2"

    # API 통합 확인 (/api/tts/voices 및 /api/tts/synthesize 등시성 헤더)
    import server as srv

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    voices_resp = client.get("/api/tts/voices", params={"engine": "indextts2"})
    assert voices_resp.status_code == 200
    assert any(e["id"] == "indextts2" for e in voices_resp.json()["engines"])

    # 실제 합성은 더미 엔진 모킹으로 고속 검증
    dummy = _DummyEngine(duration_sec=2.8)
    monkeypatch.setattr(srv.tts_registry, "get", lambda _e="supertonic": dummy)
    synth_resp = client.post(
        "/api/tts/synthesize",
        json={
            "text": "등시성 더빙 API 통합 테스트입니다.",
            "engine": "supertonic",
            "target_duration_sec": 2.1,
            "isochronous_mode": True,
            "emotion_prompt": "calm",
            "emotion_alpha": 0.5,
        },
    )
    assert synth_resp.status_code == 200
    assert synth_resp.headers.get("X-Substream-TTS-Isochronous") == "1"
    samples, sr = decode_wav_bytes_to_mono_float32(synth_resp.content)
    assert sr == 24000 and samples.size > 0
