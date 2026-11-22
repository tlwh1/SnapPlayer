"""FasterWhisperAsrAdapter 단위 테스트 (WAV float32 로더 및 distilled 모델 안전 가드 검증)."""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from config import ASR_PRESETS
from core.domain.models import PipelineOptions
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter


def test_distil_uses_actual_word_times_across_long_pauses(tmp_path: Path, monkeypatch: Any) -> None:
    from types import SimpleNamespace as NS

    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)
    words = [NS(word=" We", start=0.10, end=0.35, probability=0.9),
             NS(word=" arrived.", start=0.35, end=0.80, probability=0.9),
             NS(word=" Beautiful", start=7.20, end=7.65, probability=0.9),
             NS(word=" sunset.", start=7.65, end=8.10, probability=0.9)]

    class Model:
        feature_extractor = object()

    class Batched:
        def transcribe(self, audio, **kwargs):
            assert kwargs["word_timestamps"] is True
            assert kwargs["without_timestamps"] is True
            return [NS(start=0, end=9.0, text=" We arrived. Beautiful sunset.", words=words)], NS(language="en")

    adapter = FasterWhisperAsrAdapter()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda *args: Model())
    monkeypatch.setattr(adapter, "_get_batched_pipeline", lambda model: Batched())
    opts = PipelineOptions(video_path=wav_path, asr_preset="english_fast", source_lang="en", asr_batch_size=2)
    segments = list(adapter.transcribe_stream(wav_path, opts))
    assert [(s.start_sec, s.end_sec) for s in segments] == [(0.10, 0.80), (7.20, 8.10)]
    assert [s.text for s in segments] == ["We arrived.", "Beautiful sunset."]
    assert segments[1].words[0].start_sec == 7.20


def test_unaligned_model_never_invents_subsegment_timestamps(tmp_path: Path, monkeypatch: Any) -> None:
    from types import SimpleNamespace as NS

    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)
    paragraph = "長い文章の単語時刻がない場合も文字数から発話位置を作り出してはいけません。" * 3

    class Model:
        def transcribe(self, audio, **kwargs):
            return [NS(start=0.75, end=29.6, text=paragraph)], NS(language="ja")

    adapter = FasterWhisperAsrAdapter()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda *args: Model())
    monkeypatch.setitem(
        ASR_PRESETS,
        "test_unaligned",
        {**ASR_PRESETS["accurate_v3"], "word_timestamps": False},
    )
    segments = list(adapter.transcribe_stream(wav_path, PipelineOptions(video_path=wav_path, asr_preset="test_unaligned")))
    assert len(segments) == 1
    assert (segments[0].start_sec, segments[0].end_sec) == (0.75, 29.6)


def _create_sine_wav(path: Path, sample_rate: int = 16000, duration_sec: float = 0.25) -> None:
    """테스트용 16kHz Mono 16-bit PCM WAV 파일을 생성합니다."""
    total_frames = int(sample_rate * duration_sec)
    frames = bytearray()
    for i in range(total_frames):
        val = int(16000 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
        frames.extend(struct.pack("<h", val))

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))


def test_load_audio_input_returns_float32_ndarray_without_pyav(tmp_path: Path) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    adapter = FasterWhisperAsrAdapter()
    audio = adapter._load_audio_input(wav_path)

    assert isinstance(audio, np.ndarray)
    assert audio.dtype == np.float32
    assert audio.ndim == 1
    assert len(audio) == 4000
    assert -1.0 <= float(audio.min()) <= float(audio.max()) <= 1.0


def test_distilled_kotoba_model_disables_word_timestamps_and_passes_ndarray(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    captured: dict[str, Any] = {}

    class DummyInfo:
        language = "ja"
        language_probability = 0.99

    class DummySeg:
        def __init__(self) -> None:
            self.start = 0.0
            self.end = 0.25
            self.text = "テストです"
            self.avg_logprob = -0.1
            self.no_speech_prob = 0.05

    class DummyModel:
        def transcribe(self, audio_input: Any, **kwargs: Any) -> tuple[list[DummySeg], DummyInfo]:
            captured["audio_input"] = audio_input
            captured["kwargs"] = kwargs
            return [DummySeg()], DummyInfo()

    adapter = FasterWhisperAsrAdapter()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda m, d, c: DummyModel())
    monkeypatch.setitem(
        ASR_PRESETS,
        "test_word_ts",
        {
            **ASR_PRESETS["accurate_v3"],
            "word_timestamps": True,
            "hallucination_silence_threshold": 1.5,
        },
    )

    options = PipelineOptions(
        video_path=wav_path,
        asr_model="kotoba-tech/kotoba-whisper-v2.0-faster",
        asr_preset="test_word_ts",
    )
    segments = list(adapter.transcribe_stream(wav_path, options))

    assert len(segments) == 1
    assert isinstance(captured["audio_input"], np.ndarray)
    assert captured["kwargs"]["word_timestamps"] is False
    assert captured["kwargs"]["hallucination_silence_threshold"] is None


def test_word_splitter_breaks_long_multisentence_and_preserves_continuations(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    class DummyWord:
        def __init__(self, word: str, start: float, end: float, prob: float = 0.9) -> None:
            self.word = word
            self.start = start
            self.end = end
            self.probability = prob

    class DummyInfo:
        language = "ja"
        language_probability = 0.99

    class DummySeg:
        def __init__(self, start: float, end: float, text: str, words: list[DummyWord]) -> None:
            self.start = start
            self.end = end
            self.text = text
            self.words = words
            self.avg_logprob = -0.2
            self.no_speech_prob = 0.05

    # 첫 세그먼트: 문장 부호/휴지(0.5s)로 두 구절로 자연 분리, 조사 'て'로 시작하는 단어는 길이 한도에서 쪼개지 않음
    words_long = [
        DummyWord("今日", 1.0, 1.4, 0.92),
        DummyWord("ちょっと", 1.4, 1.8, 0.90),
        DummyWord("Vlog", 1.8, 2.3, 0.88),
        DummyWord("撮って。", 2.3, 2.8, 0.95),
        DummyWord("港区", 3.4, 3.9, 0.94),
        DummyWord("以外", 3.9, 4.4, 0.91),
        DummyWord("知ら", 4.4, 4.8, 0.90),
        DummyWord("ないかな。", 4.8, 5.4, 0.93),
    ]
    # 두 번째 세그먼트: 환각 문구는 단어 분할 전 단계에서 통째로 차단되어야 함
    seg_halluc = DummySeg(
        6.0,
        9.0,
        "ご視聴ありがとうございました",
        [DummyWord("ご視聴", 6.0, 7.0), DummyWord("ありがとうございました", 7.0, 9.0)],
    )
    seg_long = DummySeg(1.0, 5.4, "今日ちょっとVlog撮って。港区以外知らないかな。", words_long)

    class DummyModel:
        def transcribe(self, audio_input: Any, **kwargs: Any) -> tuple[list[DummySeg], DummyInfo]:
            return [seg_long, seg_halluc], DummyInfo()

    adapter = FasterWhisperAsrAdapter()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda m, d, c: DummyModel())

    options = PipelineOptions(
        video_path=wav_path,
        asr_model="Systran/faster-whisper-large-v3",
        asr_preset="accurate_v3",
    )
    segments = list(adapter.transcribe_stream(wav_path, options))

    assert [s.text for s in segments] == ["今日ちょっとVlog撮って。", "港区以外知らないかな。"]
    assert segments[0].start_sec == 1.0
    assert segments[0].end_sec == 2.8
    assert segments[1].start_sec == 3.4
    assert segments[1].end_sec == 5.4
    assert segments[0].avg_logprob is not None and segments[0].avg_logprob < 0.0


def test_asr_batch_size_uses_batched_pipeline_and_falls_back_on_error(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    class DummyInfo:
        language = "ja"
        language_probability = 0.99

    class DummySeg:
        def __init__(self, start: float, end: float, text: str) -> None:
            self.start = start
            self.end = end
            self.text = text
            self.words = []
            self.avg_logprob = -0.2
            self.no_speech_prob = 0.05

    fallback_calls: list[dict[str, Any]] = []
    batched_calls: list[dict[str, Any]] = []
    should_fail = {"batched": False}

    class DummyModel:
        feature_extractor = object()

        def transcribe(self, audio_input: Any, **kwargs: Any) -> tuple[list[DummySeg], DummyInfo]:
            fallback_calls.append(kwargs)
            return [DummySeg(0.1, 0.8, "단일폴백문장")], DummyInfo()

    class DummyBatchedPipeline:
        def transcribe(self, audio_input: Any, **kwargs: Any) -> tuple[list[DummySeg], DummyInfo]:
            batched_calls.append(kwargs)
            if should_fail["batched"]:
                raise RuntimeError("CUDA out of memory")
            return [DummySeg(0.1, 0.9, "일괄파이프라인문장")], DummyInfo()

    adapter = FasterWhisperAsrAdapter()
    dummy_model = DummyModel()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda m, d, c: dummy_model)
    monkeypatch.setattr(adapter, "_get_batched_pipeline", lambda m: DummyBatchedPipeline())

    opts = PipelineOptions(
        video_path=wav_path,
        asr_model="Systran/faster-whisper-large-v3",
        asr_preset="accurate_v3",
        asr_batch_size=4,
    )
    segs_ok = list(adapter.transcribe_stream(wav_path, opts))
    assert [s.text for s in segs_ok] == ["일괄파이프라인문장"]
    assert len(batched_calls) == 1
    assert batched_calls[0]["batch_size"] == 4
    assert batched_calls[0]["chunk_length"] == 15
    assert len(fallback_calls) == 0

    should_fail["batched"] = True
    segs_fb = list(adapter.transcribe_stream(wav_path, opts))
    assert [s.text for s in segs_fb] == ["단일폴백문장"]
    assert len(batched_calls) == 2
    assert len(fallback_calls) == 1


def test_batched_generator_cuda_oom_unloads_and_recovers_single_stream(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    class DummyInfo:
        language = "ja"
        language_probability = 0.99

    class DummySeg:
        def __init__(self, start: float, end: float, text: str) -> None:
            self.start = start
            self.end = end
            self.text = text
            self.words = []
            self.avg_logprob = -0.2
            self.no_speech_prob = 0.05

    unload_calls = 0
    single_calls = 0

    class PoisonedModel:
        feature_extractor = object()

        def transcribe(self, audio_input: Any, **kwargs: Any):
            nonlocal single_calls
            single_calls += 1
            return [DummySeg(0.1, 0.9, "복구된단일스트림문장")], DummyInfo()

    class PoisonedBatchedPipeline:
        def transcribe(self, audio_input: Any, **kwargs: Any):
            def _lazy_oom_gen():
                if False:
                    yield None
                raise RuntimeError("CUDA failed with error out of memory")

            return _lazy_oom_gen(), DummyInfo()

    adapter = FasterWhisperAsrAdapter()
    adapter._model = PoisonedModel()
    adapter._loaded_key = ("Systran/faster-whisper-large-v3", "cuda", "float16")

    orig_unload = adapter.unload

    def tracked_unload() -> None:
        nonlocal unload_calls
        unload_calls += 1
        orig_unload()

    monkeypatch.setattr(adapter, "unload", tracked_unload)
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda m, d, c: PoisonedModel())
    monkeypatch.setattr(adapter, "_get_batched_pipeline", lambda m: PoisonedBatchedPipeline())

    opts = PipelineOptions(
        video_path=wav_path,
        asr_model="Systran/faster-whisper-large-v3",
        asr_preset="accurate_v3",
        asr_batch_size=4,
    )
    segs = list(adapter.transcribe_stream(wav_path, opts))
    assert [s.text for s in segs] == ["복구된단일스트림문장"]
    assert unload_calls >= 1
    assert single_calls == 1


def test_word_splitter_preserves_abbreviations_and_absorbs_short_orphan_tail() -> None:
    from types import SimpleNamespace

    def _w(text: str, start: float, end: float):
        return SimpleNamespace(word=text, start=start, end=end, probability=0.95)

    # 1) "Mr." 약어에서 문장을 끊지 않아야 함
    seg_abbrev = SimpleNamespace(
        text="Are you lost, Mr. Potter?",
        words=[
            _w(" Are", 3.1, 3.3),
            _w(" you", 3.3, 3.5),
            _w(" lost,", 3.5, 4.0),
            _w(" Mr.", 4.0, 5.5),
            _w(" Potter?", 5.6, 6.0),
        ],
        avg_logprob=-0.2,
    )
    chunks_abbrev = FasterWhisperAsrAdapter._split_segment_by_words(seg_abbrev)
    assert chunks_abbrev is not None
    assert len(chunks_abbrev) == 1
    assert chunks_abbrev[0][2] == "Are you lost, Mr. Potter?"

    # 2) 문장 끝에 1어절 짧은 꼬리 단어("night")가 남으면 직전 그룹으로 흡수해야 함
    seg_tail = SimpleNamespace(
        text="So I'mma love you every night like it's the last night",
        words=[
            _w(" So", 17.8, 18.0),
            _w(" I'mma", 18.0, 18.4),
            _w(" love", 18.4, 18.7),
            _w(" you", 18.7, 18.9),
            _w(" every", 18.9, 19.3),
            _w(" night", 19.3, 19.8),
            _w(" like", 19.8, 20.1),
            _w(" it's", 20.1, 20.4),
            _w(" the", 20.4, 20.6),
            _w(" last", 20.6, 20.9),
            _w(" night", 20.92, 21.5),
        ],
        avg_logprob=-0.2,
    )
    chunks_tail = FasterWhisperAsrAdapter._split_segment_by_words(seg_tail)
    assert chunks_tail is not None
    assert len(chunks_tail) == 1
    assert chunks_tail[0][2].endswith("last night")


def test_build_asr_initial_prompt_excludes_noisy_title_and_uses_glossary(tmp_path) -> None:
    # 임의 영상 제목만 있는 경우 initial_prompt를 주입하지 않아야 Whisper 타임스탬프·청크 앞단 누락을 방지한다.
    opts_title_only = PipelineOptions(
        video_path=tmp_path / "sample.mp4",
        media_title='The Real Problem With "Purist" Photography.',
    )
    assert FasterWhisperAsrAdapter._build_asr_initial_prompt(opts_title_only) is None

    opts_glossary = PipelineOptions(
        video_path=tmp_path / "sample.mp4",
        media_title="[건강] 심박수 낮추는 러닝 핵심 가이드",
        glossary="심박수=심박수\nVO2Max=최대산소섭취량",
    )
    prompt = FasterWhisperAsrAdapter._build_asr_initial_prompt(opts_glossary)
    assert prompt is not None
    assert "VO2Max" in prompt
    assert "러닝 핵심 가이드" not in prompt
    assert len(prompt) <= 160

    opts_explicit = PipelineOptions(
        video_path=tmp_path / "sample.mp4",
        media_title="Ignored Title",
        glossary="VO2Max=최대산소섭취량",
        asr_initial_prompt="Custom domain hint.",
    )
    assert FasterWhisperAsrAdapter._build_asr_initial_prompt(opts_explicit) == "Custom domain hint."


def test_batched_uses_without_timestamps_true_while_single_fallback_uses_false(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    batched_wt: list[bool] = []
    single_wt: list[bool] = []

    class DummyInfo:
        language = "en"
        language_probability = 0.99

    class DummySeg:
        def __init__(self, start: float, end: float, text: str) -> None:
            self.start = start
            self.end = end
            self.text = text
            self.words = []
            self.avg_logprob = -0.1
            self.no_speech_prob = 0.05

    class DummyModel:
        feature_extractor = object()

        def transcribe(self, audio_input: Any, **kwargs: Any):
            single_wt.append(bool(kwargs.get("without_timestamps")))
            return [DummySeg(0.1, 0.9, "Single stream segment.")], DummyInfo()

    class DummyBatched:
        def transcribe(self, audio_input: Any, **kwargs: Any):
            batched_wt.append(bool(kwargs.get("without_timestamps")))
            return [DummySeg(0.1, 0.9, "Batched stream segment.")], DummyInfo()

    adapter = FasterWhisperAsrAdapter()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda *args: DummyModel())
    monkeypatch.setattr(adapter, "_get_batched_pipeline", lambda m: DummyBatched())

    segs_batched = list(
        adapter.transcribe_stream(
            wav_path,
            PipelineOptions(video_path=wav_path, asr_preset="accurate_v3", asr_batch_size=4),
        )
    )
    assert [s.text for s in segs_batched] == ["Batched stream segment."]
    assert batched_wt == [True]

    segs_single = list(
        adapter.transcribe_stream(
            wav_path,
            PipelineOptions(video_path=wav_path, asr_preset="accurate_v3", asr_batch_size=1),
        )
    )
    assert [s.text for s in segs_single] == ["Single stream segment."]
    assert single_wt == [False]
