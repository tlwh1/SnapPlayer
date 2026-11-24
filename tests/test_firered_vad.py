"""FireRedVAD ONNX + 4-State 히스테리시스 후처리기 및 VAD 라우팅 단위·회귀 테스트."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from core.infra.asr import speech_profile
from core.infra.asr.firered_vad import (
    FireRedVadOnnxDetector,
    FireRedVadPostprocessor,
)


def test_firered_postprocessor_4state_hysteresis_filters_spikes_and_bridges_short_pauses() -> None:
    sr = 16000
    # 총 400프레임 (4.0초, 1프레임=10ms=160샘플)
    probs = np.zeros(400, dtype=np.float32)
    # 0.30~0.34s (4프레임): 순간 클릭 스파이크 -> min_speech_frames=12 미만이라 무시되어야 함
    probs[30:34] = 0.92
    # 1.00~1.80s (80프레임): 실제 발화 + 중간 1.40~1.48s (8프레임) 짧은 숨 고르기
    probs[100:140] = 0.90
    probs[140:148] = 0.05  # min_silence_frames=20 미만이라 하나의 발화로 유지되어야 함
    probs[148:180] = 0.88
    # 2.80~3.40s (60프레임): 두 번째 실제 발화
    probs[280:340] = 0.85

    post = FireRedVadPostprocessor(
        smooth_window_size=3,
        speech_threshold=0.40,
        min_speech_frames=12,
        min_silence_frames=20,
        speech_pad_frames=10,
    )
    spans = post.probs_to_speech_timestamps(probs, total_samples=4 * sr, sample_rate=sr)
    assert len(spans) == 2

    s0_sec = (spans[0]["start"] / sr, spans[0]["end"] / sr)
    s1_sec = (spans[1]["start"] / sr, spans[1]["end"] / sr)
    # 스파이크(0.30s)는 무시되고 1.00~1.80s 구간이 패딩 포함 단일 구간으로 병합되어야 함
    assert 0.85 <= s0_sec[0] <= 1.05
    assert 1.85 <= s0_sec[1] <= 1.98
    assert 2.65 <= s1_sec[0] <= 2.85
    assert 3.45 <= s1_sec[1] <= 3.60


def test_firered_onnx_detector_fbank_cmvn_and_long_audio_block_chunking(tmp_path: Path, monkeypatch) -> None:
    sr = 16000
    cmvn_file = tmp_path / "cmvn.json"
    cmvn_file.write_text(
        json.dumps({"dim": 80, "means": [12.0] * 80, "inverse_std_variances": [0.25] * 80}),
        encoding="utf-8",
    )
    onnx_file = tmp_path / "model.onnx"
    onnx_file.write_bytes(b"fake-onnx")

    seen_shapes: list[tuple[int, int, int]] = []

    class _FakeSess:
        def get_inputs(self):
            return [SimpleNamespace(name="input")]

        def get_outputs(self):
            return [SimpleNamespace(name="output")]

        def run(self, out_names, feed):
            arr = feed["input"]
            seen_shapes.append(tuple(arr.shape))
            t_len = arr.shape[1]
            probs = np.zeros((1, t_len, 1), dtype=np.float32)
            # 특징 평균이 큰(발화 에너지 구간) 프레임만 높은 확률 반환
            active = arr.mean(axis=-1) > -2.0
            probs[0, active[0], 0] = 0.92
            return [probs]

    import onnxruntime as rt

    monkeypatch.setattr(rt, "InferenceSession", lambda *a, **k: _FakeSess())

    det = FireRedVadOnnxDetector(models_cache_dir=tmp_path)
    monkeypatch.setattr(det, "_download_asset", lambda fn: onnx_file if fn == "model.onnx" else cmvn_file)

    # 130초 장시간 오디오(>120s 블록 분할 테스트): 10~15초와 122~126초에만 유성음
    dur_sec = 130
    audio = np.zeros(dur_sec * sr, dtype=np.float32)
    t_sp1 = np.arange(5 * sr, dtype=np.float32) / float(sr)
    audio[10 * sr : 15 * sr] = (0.30 * np.sin(2.0 * np.pi * 220.0 * t_sp1)).astype(np.float32)
    t_sp2 = np.arange(4 * sr, dtype=np.float32) / float(sr)
    audio[122 * sr : 126 * sr] = (0.30 * np.sin(2.0 * np.pi * 240.0 * t_sp2)).astype(np.float32)

    spans = det.get_speech_timestamps(
        audio,
        sampling_rate=sr,
        threshold=0.40,
        min_speech_duration_ms=140,
        min_silence_duration_ms=250,
        speech_pad_ms=150,
    )
    assert len(seen_shapes) == 2  # 120s 블록 + 잔여 10s(좌측 2s 컨텍스트 포함) 2회 추론
    assert len(spans) == 2
    assert 9.5 <= spans[0]["start"] / sr <= 10.2
    assert 14.8 <= spans[0]["end"] / sr <= 15.5
    assert 121.5 <= spans[1]["start"] / sr <= 122.2
    assert 125.8 <= spans[1]["end"] / sr <= 126.5


def test_detect_speech_windows_routes_firered_and_falls_back_to_silero(monkeypatch) -> None:
    sr = 16000
    audio = np.ones(sr * 4, dtype=np.float32) * 0.2

    class _FakeFireRed:
        default_threshold = 0.40

        def get_speech_timestamps(self, arr, **kw):
            return [{"start": int(0.5 * sr), "end": int(3.2 * sr)}]

    monkeypatch.setattr(
        "core.infra.asr.firered_vad.get_shared_firered_vad_detector",
        lambda: _FakeFireRed(),
    )
    monkeypatch.setattr(speech_profile, "_is_silero_monkeypatched", lambda: False)

    wins_fr = speech_profile.detect_speech_windows(audio, sample_rate=sr, vad_backend="firered")
    assert len(wins_fr) == 1
    assert 0.40 <= wins_fr[0].start_sec <= 0.55
    assert 3.15 <= wins_fr[0].end_sec <= 3.30

    # FireRedVAD가 예외를 내면 Silero VAD로 투명하게 폴백해야 함
    class _BrokenFireRed:
        default_threshold = 0.40

        def get_speech_timestamps(self, arr, **kw):
            raise RuntimeError("offline")

    monkeypatch.setattr(
        "core.infra.asr.firered_vad.get_shared_firered_vad_detector",
        lambda: _BrokenFireRed(),
    )
    import faster_whisper.vad as fw_vad

    monkeypatch.setattr(
        fw_vad,
        "get_speech_timestamps",
        lambda *a, **k: [{"start": int(1.0 * sr), "end": int(2.5 * sr)}],
    )
    wins_fb = speech_profile.detect_speech_windows(audio, sample_rate=sr, vad_backend="firered")
    assert len(wins_fb) == 1
    assert 0.90 <= wins_fb[0].start_sec <= 1.05
    assert 2.45 <= wins_fb[0].end_sec <= 2.60
