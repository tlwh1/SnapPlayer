"""2순위: Streaming Sortformer 도착순서 화자 캐시 및 차세대 ASR(CrisperWhisper 2.0 · VibeVoice-ASR · Moonshine v2) 테스트."""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

import numpy as np
import pytest

from config import ASR_PRESETS, resolve_asr_backend
from core.domain.models import AsrSegment, PipelineOptions
from core.infra.asr.crisper_whisper_adapter import (
    CrisperWhisperAsrAdapter,
    apply_transcription_policy,
)
from core.infra.asr.nextgen_streaming_adapters import (
    MoonshineV2AsrAdapter,
    VibeVoiceAsrAdapter,
    parse_vibevoice_output,
    slice_wav_streaming_windows,
)
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.asr.speaker_diarizer import (
    ArrivalOrderSpeakerCache,
    OnlineSpeakerClusterer,
    SortformerNeMoDiarizer,
)


def _unit_vec(dim: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(dim).astype(np.float32)
    return v / float(np.linalg.norm(v))


def _noisy_variant(base: np.ndarray, noise_scale: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(base.shape).astype(np.float32)
    noise = noise / max(1e-6, float(np.linalg.norm(noise)))
    v = base + noise_scale * noise
    return v / float(np.linalg.norm(v))


def _write_mono_wav(path: Path, duration_sec: float = 3.2, sample_rate: int = 16000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(duration_sec * sample_rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        buf = bytearray()
        for i in range(n):
            sample = 0.25 * math.sin(2.0 * math.pi * 300.0 * (i / sample_rate))
            buf.extend(struct.pack("<h", int(sample * 32767)))
        wf.writeframes(bytes(buf))
    return path


def test_arrival_order_speaker_cache_prevents_permutation_flip_and_roundtrips() -> None:
    cache = ArrivalOrderSpeakerCache(max_slots=4, anchors_per_speaker=4)
    v_s1 = _unit_vec(192, seed=11)
    v_s2 = _unit_vec(192, seed=29)

    assert cache.register_or_update("S1", v_s1, quality_weight=2.0) == 0
    assert cache.register_or_update("S2", v_s2, quality_weight=1.8) == 1
    assert cache.arrival_order == ["S1", "S2"]

    # 변형 발화에서도 최초 도착 화자 슬롯과의 앵커 유사도가 높게 유지됨
    s1_sim = cache.max_anchor_similarity("S1", _noisy_variant(v_s1, 0.08, seed=101))
    s2_sim = cache.max_anchor_similarity("S2", _noisy_variant(v_s1, 0.08, seed=101))
    assert s1_sim is not None and s2_sim is not None
    assert s1_sim > 0.75 and s1_sim > s2_sim + 0.5

    # 스냅샷 직렬화·복원 검증
    snap = cache.export_state()
    restored = ArrivalOrderSpeakerCache()
    restored.import_state(snap)
    assert restored.arrival_order == ["S1", "S2"]
    assert restored.max_anchor_similarity("S1", v_s1) == pytest.approx(1.0, abs=1e-4)


def test_online_speaker_clusterer_with_arrival_cache_stability() -> None:
    clusterer = OnlineSpeakerClusterer(
        enable_gender=False,
        enable_neural_embedding=True,
        enable_arrival_cache=True,
        max_speakers=4,
    )
    v1 = _unit_vec(192, seed=7)
    v2 = _unit_vec(192, seed=42)

    assert clusterer.assign_embedding(v1, duration_sec=3.0) == "S1"
    assert clusterer.assign_embedding(v2, duration_sec=3.0) == "S2"
    # 여러 청크 건너뛴 뒤 약간 변형된 S1 발화가 들어와도 S1으로 안정 귀속
    assert clusterer.assign_embedding(_noisy_variant(v1, 0.12, seed=99), duration_sec=2.0) == "S1"
    assert clusterer.assign_embedding(_noisy_variant(v2, 0.12, seed=100), duration_sec=2.0) == "S2"

    snap = clusterer.export_arrival_cache()
    assert snap["order"] == ["S1", "S2"]


def test_sortformer_nemo_diarizer_graceful_unavailable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    diarizer = SortformerNeMoDiarizer()
    monkeypatch.setattr(SortformerNeMoDiarizer, "is_available", staticmethod(lambda: False))
    with pytest.raises(RuntimeError, match="nemo_toolkit"):
        diarizer.diarize_file(tmp_path / "dummy.wav")


def test_crisper_whisper_policy_intended_vs_verbatim(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw = "Um, [UH] I think, uh, Context7 works great."
    assert apply_transcription_policy(raw, policy="verbatim", lang="en") == raw
    intended = apply_transcription_policy(raw, policy="intended", lang="en")
    assert "[UH]" not in intended
    assert "Um" not in intended
    assert "Context7 works great." in intended

    adapter = CrisperWhisperAsrAdapter(models_cache_dir=tmp_path)
    fake_segments = [
        AsrSegment(index=1, start_sec=0.0, end_sec=2.0, text=raw, language="en"),
    ]
    from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter

    monkeypatch.setattr(FasterWhisperAsrAdapter, "transcribe_stream", lambda self, *a, **kw: iter(fake_segments))

    opts_intended = PipelineOptions(
        video_path=tmp_path / "v.mp4",
        asr_backend="crisper_whisper",
        asr_preset="crisper_verbatim",
        asr_transcription_policy="intended",
    )
    out_intended = list(adapter.transcribe_stream(tmp_path / "a.wav", opts_intended))
    assert len(out_intended) == 1
    assert "[UH]" not in out_intended[0].text

    opts_verbatim = PipelineOptions(
        video_path=tmp_path / "v.mp4",
        asr_backend="crisper_whisper",
        asr_preset="crisper_verbatim",
        asr_transcription_policy="verbatim",
    )
    out_verbatim = list(adapter.transcribe_stream(tmp_path / "a.wav", opts_verbatim))
    assert out_verbatim[0].text == raw


def test_vibevoice_asr_parsing_and_stream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 1) JSON 포맷 파싱
    segs_json = parse_vibevoice_output(
        {
            "language": "en",
            "segments": [
                {"start": 0.5, "end": 3.2, "speaker": "Speaker 1", "text": "Welcome to SnapPlayer."},
                {"start": 3.5, "end": 6.0, "speaker": "Speaker 2", "text": "Thanks for having me."},
            ],
        }
    )
    assert len(segs_json) == 2
    assert segs_json[0].speaker == "S1"
    assert segs_json[1].speaker == "S2"

    # 2) 타임스탬프 텍스트 포맷 파싱
    segs_txt = parse_vibevoice_output("[00:01.00 - 00:04.50] Speaker 1: Context7 MCP demo")
    assert len(segs_txt) == 1
    assert segs_txt[0].start_sec == 1.0 and segs_txt[0].end_sec == 4.5
    assert segs_txt[0].speaker == "S1"

    # 3) 어댑터 스트림 호출
    adapter = VibeVoiceAsrAdapter(api_url="http://127.0.0.1:8090")
    monkeypatch.setattr(
        adapter,
        "_call_endpoint",
        lambda _p, _o: {
            "language": "en",
            "segments": [{"start": 0.0, "end": 1.8, "speaker": "S1", "text": "Hello VibeVoice"}],
        },
    )
    detected: list[tuple[str, float]] = []
    out = list(
        adapter.transcribe_stream(
            tmp_path / "dummy.wav",
            PipelineOptions(video_path=tmp_path / "v.mp4", source_lang="auto", glossary="VibeVoice=바이브보이스"),
            on_detected_language=lambda l, p: detected.append((l, p)),
        )
    )
    assert len(out) == 1 and out[0].text == "Hello VibeVoice"
    assert detected and detected[0][0] == "en"


def test_moonshine_v2_windowing_and_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    wav_path = _write_mono_wav(tmp_path / "stream.wav", duration_sec=3.2)
    windows = slice_wav_streaming_windows(wav_path, window_sec=2.0, stride_sec=1.5)
    assert len(windows) == 2
    assert windows[0][0] == pytest.approx(0.0, abs=0.01)
    assert windows[0][1] == pytest.approx(2.0, abs=0.01)

    adapter = MoonshineV2AsrAdapter(window_sec=2.0, stride_sec=1.5)
    monkeypatch.setattr(adapter, "_transcribe_window", lambda _chunk, _model: "streaming hello")
    segs = list(adapter.transcribe_stream(wav_path, PipelineOptions(video_path=tmp_path / "v.mp4", source_lang="en")))
    assert len(segs) == 2
    assert segs[0].text == "streaming hello"

    # 레지스트리 및 프리셋 라우팅 검증
    reg = AsrEngineRegistry(models_cache_dir=tmp_path, vibevoice_api_url="http://127.0.0.1:8090")
    assert reg.get_engine("crisper_whisper").engine_id == "crisper_whisper"
    assert reg.get_engine("vibevoice_asr").engine_id == "vibevoice_asr"
    assert reg.get_engine("moonshine_v2").engine_id == "moonshine_v2"
    assert resolve_asr_backend("faster_whisper", "crisper_verbatim") == "crisper_whisper"
    assert resolve_asr_backend("faster_whisper", "vibevoice_asr") == "vibevoice_asr"
    assert resolve_asr_backend("faster_whisper", "moonshine_v2") == "moonshine_v2"
    assert "crisper_verbatim" in ASR_PRESETS
    assert "vibevoice_asr" in ASR_PRESETS
    assert "moonshine_v2" in ASR_PRESETS
