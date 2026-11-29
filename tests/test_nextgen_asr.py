"""차세대 ASR 프리셋(Anime-Whisper) 및 Qwen3-ASR 어댑터 단위 테스트."""

from __future__ import annotations

import builtins
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from cli import build_parser
from config import ASR_PRESETS, AppSettings, resolve_asr_backend
from core.domain.models import PipelineOptions
from core.infra.asr.qwen3_asr_adapter import Qwen3AsrAdapter, normalize_language_code
from core.infra.asr.registry import AsrEngineRegistry
from core.service.model_manager_service import ModelStorageService, build_default_catalog


def _write_pcm16_wav(path: Path, samples: np.ndarray, sr: int = 16000) -> None:
    pcm = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class _FakeTensor:
    def __init__(self, shape=(1, 4), floating: bool = False) -> None:
        self.shape = shape
        self._floating = floating
        self.moved_to: list[str] = []
        self.casted_to: list[object] = []

    def to(self, *args, **kwargs):
        if args and isinstance(args[0], str):
            self.moved_to.append(args[0])
        if "dtype" in kwargs and kwargs["dtype"] is not None:
            self.casted_to.append(kwargs["dtype"])
        return self

    def is_floating_point(self) -> bool:
        return self._floating


class _FakeBatch(dict):
    def to(self, device: str):
        for v in self.values():
            if hasattr(v, "to"):
                v.to(device)
        return self


class _FakeOutputIds:
    def __init__(self, prompt_len: int, gen_token: int) -> None:
        self._prompt_len = prompt_len
        self._gen_token = gen_token

    def __getitem__(self, item):
        return [self._gen_token]


class _FakeProcessor:
    def __init__(self, responses: list[dict[str, object]]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []
        self.decode_idx = 0

    def apply_transcription_request(self, *, audio, language=None, prompt=None):
        self.calls.append({"audio_len": len(audio), "language": language, "prompt": prompt})
        return _FakeBatch(
            {
                "input_ids": _FakeTensor(shape=(1, 5), floating=False),
                "input_features": _FakeTensor(shape=(1, 80, 100), floating=True),
            }
        )

    def decode(self, token_ids, return_format="parsed"):
        assert return_format == "parsed"
        item = self.responses[self.decode_idx]
        self.decode_idx += 1
        return item


class _FakeModel:
    def __init__(self) -> None:
        self.generate_calls = 0

    def generate(self, **kwargs):
        self.generate_calls += 1
        prompt_len = kwargs["input_ids"].shape[1]
        return _FakeOutputIds(prompt_len=prompt_len, gen_token=self.generate_calls)


def test_nextgen_asr_presets_and_backend_resolution() -> None:
    anime = ASR_PRESETS["anime_whisper"]
    assert anime["model"] == "quantumcookie/anime-whisper-ct2-fp16"
    assert anime["backend"] == "faster_whisper"
    assert anime["word_timestamps"] is True

    qwen_fast = ASR_PRESETS["qwen3_asr_fast"]
    qwen_pro = ASR_PRESETS["qwen3_asr_pro"]
    assert qwen_fast["model"] == "Qwen/Qwen3-ASR-0.6B-hf"
    assert qwen_fast["backend"] == "qwen3_asr"
    assert qwen_pro["model"] == "Qwen/Qwen3-ASR-1.7B-hf"
    assert qwen_pro["backend"] == "qwen3_asr"

    assert resolve_asr_backend("faster_whisper", "qwen3_asr_fast") == "qwen3_asr"
    assert resolve_asr_backend("qwen3_asr", "anime_whisper") == "faster_whisper"
    assert resolve_asr_backend("whisperjav_cli", "qwen3_asr_fast") == "whisperjav_cli"


def test_catalog_and_download_routing_for_nextgen_models(tmp_path: Path, monkeypatch) -> None:
    settings = AppSettings(models_cache_dir=tmp_path)
    specs = {spec.model_id: spec for spec in build_default_catalog(settings)}

    assert specs["quantumcookie/anime-whisper-ct2-fp16"].preset_id == "anime_whisper"
    assert specs["Qwen/Qwen3-ASR-0.6B-hf"].preset_id == "qwen3_asr_fast"
    assert specs["Qwen/Qwen3-ASR-1.7B-hf"].preset_id == "qwen3_asr_pro"
    assert specs["bullerwins/translategemma-12b-it-GGUF"].preset_id == "llm_local"
    idx9b = specs["IndexTeam/Index-Translate-9B-GGUF"]
    assert idx9b.category == "llm"
    assert idx9b.preset_id == "llm_local"
    assert idx9b.is_active_default is False
    assert idx9b.approx_gb == 5.8
    assert idx9b.recommended is True
    e2b = specs["17slever17/translate-gemma-4-sub-e2b-GGUF"]
    assert e2b.category == "llm"
    assert e2b.preset_id == "llm_local"
    assert e2b.is_active_default is False
    assert e2b.approx_gb == 3.2
    assert "mradermacher/translategemma-4b-it-GGUF" not in specs

    ct2_calls: list[tuple[str, str]] = []
    hf_calls: list[tuple[str, str]] = []
    gguf_calls: list[tuple[str, str, str]] = []

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper.utils",
        SimpleNamespace(download_model=lambda mid, cache_dir: ct2_calls.append((mid, cache_dir))),
    )
    monkeypatch.setitem(
        sys.modules,
        "huggingface_hub",
        SimpleNamespace(
            snapshot_download=lambda mid, cache_dir: hf_calls.append((mid, cache_dir)),
            hf_hub_download=lambda **kwargs: gguf_calls.append(
                (kwargs["repo_id"], kwargs["filename"], kwargs["cache_dir"])
            ),
        ),
    )

    ModelStorageService._default_download("quantumcookie/anime-whisper-ct2-fp16", "asr", tmp_path)
    ModelStorageService._default_download("Qwen/Qwen3-ASR-0.6B-hf", "asr", tmp_path)
    ModelStorageService._default_download("bullerwins/translategemma-12b-it-GGUF", "llm", tmp_path)
    ModelStorageService._default_download("IndexTeam/Index-Translate-9B-GGUF", "llm", tmp_path)
    ModelStorageService._default_download("17slever17/translate-gemma-4-sub-e2b-GGUF", "llm", tmp_path)

    assert ct2_calls == [("quantumcookie/anime-whisper-ct2-fp16", str(tmp_path))]
    assert hf_calls == [("Qwen/Qwen3-ASR-0.6B-hf", str(tmp_path))]
    assert gguf_calls == [
        ("bullerwins/translategemma-12b-it-GGUF", "translategemma-12b-it-Q4_K_M.gguf", str(tmp_path)),
        ("IndexTeam/Index-Translate-9B-GGUF", "Index-Translate-9B.Q4_K_M.gguf", str(tmp_path)),
        ("17slever17/translate-gemma-4-sub-e2b-GGUF", "translate_gemma4_sub-E2B-Q4_K_XL.gguf", str(tmp_path)),
    ]

    retired = ModelStorageService(settings, downloader_fn=lambda *args: pytest.fail("Retired model must not download"))
    with pytest.raises(ValueError, match="지원 목록에서 제외"):
        retired.start_download("mradermacher/translategemma-4b-it-GGUF")


def test_asr_registry_returns_qwen3_asr_adapter(tmp_path: Path) -> None:
    registry = AsrEngineRegistry(models_cache_dir=tmp_path)
    eng1 = registry.get_engine("qwen3_asr")
    eng2 = registry.get_engine("qwen3_asr")
    assert isinstance(eng1, Qwen3AsrAdapter)
    assert eng1 is eng2


def test_qwen3_asr_adapter_transcribe_stream_vad_and_unload(tmp_path: Path, monkeypatch) -> None:
    wav_path = tmp_path / "sample.wav"
    _write_pcm16_wav(wav_path, np.zeros(16000 * 6, dtype=np.float32), sr=16000)

    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda audio, vad_options=None, sampling_rate=16000: [
            {"start": 0, "end": 32000},
            {"start": 40000, "end": 64000},
            {"start": 72000, "end": 96000},
        ],
    )

    fake_model = _FakeModel()
    fake_proc = _FakeProcessor(
        responses=[
            {"language": "Japanese", "transcription": "おはようございます。"},
            {"language": "Japanese", "transcription": "ご視聴ありがとうございました。"},  # 환각 필터 대상
            {"language": "Japanese", "transcription": "今日も始めましょう。"},
        ]
    )
    adapter = Qwen3AsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(
        adapter,
        "_get_or_load_model",
        lambda model_name, device, compute_type: (fake_model, fake_proc, "cpu", "float32"),
    )
    adapter._model = fake_model
    adapter._processor = fake_proc

    detected: list[tuple[str, float]] = []
    options = PipelineOptions(
        video_path=wav_path,
        asr_backend="qwen3_asr",
        asr_preset="qwen3_asr_fast",
        source_lang="auto",
        enable_hallucination_filter=True,
    )
    segments = list(
        adapter.transcribe_stream(
            wav_path,
            options,
            on_detected_language=lambda lang, prob: detected.append((lang, prob)),
        )
    )

    assert len(segments) == 2
    assert segments[0].index == 1
    assert segments[0].start_sec == pytest.approx(0.0)
    assert segments[0].end_sec == pytest.approx(2.0)
    assert segments[0].text == "おはようございます。"
    assert segments[0].language == "ja"
    assert segments[1].index == 2
    assert segments[1].start_sec == pytest.approx(4.5)
    assert segments[1].end_sec == pytest.approx(6.0)
    assert segments[1].text == "今日も始めましょう。"
    assert detected == [("ja", 1.0)]
    assert fake_proc.calls[0]["language"] is None

    released: list[bool] = []
    monkeypatch.setattr("core.infra.asr.qwen3_asr_adapter.release_cuda_memory", lambda: released.append(True))
    adapter.unload()
    assert released == [True]
    assert adapter._model is None
    assert adapter._processor is None


def test_qwen3_asr_adapter_cancel_and_language_norm(tmp_path: Path, monkeypatch) -> None:
    wav_path = tmp_path / "cancel.wav"
    _write_pcm16_wav(wav_path, np.zeros(16000 * 3, dtype=np.float32), sr=16000)

    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda audio, vad_options=None, sampling_rate=16000: [{"start": 0, "end": 32000}],
    )
    adapter = Qwen3AsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(
        adapter,
        "_get_or_load_model",
        lambda model_name, device, compute_type: (_FakeModel(), _FakeProcessor([]), "cpu", "float32"),
    )

    options = PipelineOptions(
        video_path=wav_path,
        asr_backend="qwen3_asr",
        asr_preset="qwen3_asr_pro",
        source_lang="ja",
    )
    segments = list(adapter.transcribe_stream(wav_path, options, cancel_check=lambda: True))
    assert segments == []
    assert normalize_language_code("English") == "en"
    assert normalize_language_code(None, fallback="ko") == "ko"


def test_cli_accepts_nextgen_asr_backend_and_presets() -> None:
    parser = build_parser()
    args = parser.parse_args(["movie.mp4", "--asr-backend", "qwen3_asr", "--preset", "qwen3_asr_pro"])
    assert args.asr_backend == "qwen3_asr"
    assert args.preset == "qwen3_asr_pro"
    assert resolve_asr_backend(args.asr_backend, args.preset) == "qwen3_asr"

    args2 = parser.parse_args(["anime.mkv", "--preset", "anime_whisper"])
    assert resolve_asr_backend(args2.asr_backend, args2.preset) == "faster_whisper"


def test_qwen3_asr_load_audio_decodes_non_16k_stereo_via_ffmpeg(tmp_path: Path) -> None:
    import shutil
    import subprocess

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        pytest.skip("ffmpeg 바이너리가 없어 비표준 WAV 디코딩 테스트를 건너뜁니다.")

    stereo48 = tmp_path / "stereo48.wav"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.0:sample_rate=48000",
            "-ac",
            "2",
            str(stereo48),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    arr = Qwen3AsrAdapter._load_audio_array(stereo48)
    assert arr.dtype == np.float32
    assert arr.ndim == 1
    assert 15500 <= len(arr) <= 16500


def test_parakeet_preset_backend_and_int8_download_filter(tmp_path: Path, monkeypatch) -> None:
    english = ASR_PRESETS["english_fast"]
    assert english["model"] == "istupakov/parakeet-tdt-0.6b-v3-onnx"
    assert english["backend"] == "parakeet_onnx"
    assert resolve_asr_backend("faster_whisper", "english_fast") == "parakeet_onnx"
    assert resolve_asr_backend("whisperjav_cli", "english_fast") == "whisperjav_cli"

    from core.infra.asr.parakeet_adapter import PARAKEET_INT8_ALLOW_PATTERNS, ParakeetOnnxAsrAdapter
    from core.infra.asr.registry import AsrEngineRegistry

    registry = AsrEngineRegistry(models_cache_dir=tmp_path)
    engine = registry.get_engine("parakeet_onnx")
    assert isinstance(engine, ParakeetOnnxAsrAdapter)

    snapshot_calls: list[tuple[str, str, list[str] | None]] = []
    monkeypatch.setitem(
        sys.modules,
        "faster_whisper.utils",
        SimpleNamespace(download_model=lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not call ct2"))),
    )
    monkeypatch.setitem(
        sys.modules,
        "huggingface_hub",
        SimpleNamespace(
            snapshot_download=lambda repo_id, cache_dir=None, allow_patterns=None: (
                snapshot_calls.append((repo_id, str(cache_dir), allow_patterns)) or str(tmp_path)
            ),
            hf_hub_download=lambda **_kw: None,
        ),
    )

    ModelStorageService._default_download("istupakov/parakeet-tdt-0.6b-v3-onnx", "asr", tmp_path)
    assert len(snapshot_calls) == 1
    assert snapshot_calls[0][0] == "istupakov/parakeet-tdt-0.6b-v3-onnx"
    assert snapshot_calls[0][2] == list(PARAKEET_INT8_ALLOW_PATTERNS)


def test_parakeet_tokens_to_words_and_transcribe_stream(tmp_path: Path, monkeypatch) -> None:
    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter, tokens_to_words

    words = tokens_to_words(
        ["\u2581Hello", ",", "\u2581world", "!"],
        [0.10, 0.35, 0.42, 0.78],
        offset_sec=1.0,
        max_end_sec=2.0,
    )
    assert [w.text for w in words] == ["Hello,", "world!"]
    assert words[0].start_sec == 1.1
    assert words[1].end_sec <= 2.0

    wav_path = tmp_path / "en_sample.wav"
    _write_pcm16_wav(wav_path, np.zeros(16000 * 3, dtype=np.float32), sr=16000)
    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda audio, vad_options=None, sampling_rate=16000: [{"start": 0, "end": 32000}],
    )

    class _FakeParakeetModel:
        def recognize(self, audio, sample_rate=16000):
            return SimpleNamespace(
                text="Hello, world! Testing Parakeet.",
                tokens=["\u2581Hello", ",", "\u2581world", "!", "\u2581Test", "ing", "\u2581Parakeet", "."],
                timestamps=[0.1, 0.3, 0.4, 0.7, 0.9, 1.0, 1.2, 1.6],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda model_name: _FakeParakeetModel())

    detected: list[tuple[str, float]] = []
    options = PipelineOptions(
        video_path=wav_path,
        asr_backend="parakeet_onnx",
        asr_preset="english_fast",
        source_lang="en",
    )
    segments = list(
        adapter.transcribe_stream(
            wav_path,
            options,
            on_detected_language=lambda lang, prob: detected.append((lang, prob)),
        )
    )
    assert detected == [("en", 1.0)]
    assert len(segments) >= 1
    joined = " ".join(seg.text for seg in segments)
    assert "Hello, world!" in joined
    assert "Testing Parakeet." in joined
    assert all(seg.language == "en" for seg in segments)
    adapter.unload()


def test_parakeet_load_audio_decodes_non_16k_stereo_via_ffmpeg(tmp_path: Path) -> None:
    import shutil
    import subprocess

    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        pytest.skip("ffmpeg 바이너리가 없어 비표준 WAV 디코딩 테스트를 건너뜁니다.")

    stereo48 = tmp_path / "stereo48.wav"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.0:sample_rate=48000",
            "-ac",
            "2",
            str(stereo48),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    arr = ParakeetOnnxAsrAdapter._load_audio_array(stereo48)
    assert arr.dtype == np.float32
    assert arr.ndim == 1
    assert 15500 <= len(arr) <= 16500


def test_parakeet_recovers_undecoded_speech_tail_when_decoder_stops_early(tmp_path: Path, monkeypatch) -> None:
    import wave
    from types import SimpleNamespace

    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter

    sr = 16000
    wav_path = tmp_path / "early_stop.wav"
    audio = np.ones(sr * 6, dtype=np.float32) * 0.25
    pcm = (audio * 32767.0).astype(np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())

    import faster_whisper.vad as fw_vad

    monkeypatch.setattr(fw_vad, "get_speech_timestamps", lambda *a, **k: [{"start": 0, "end": sr * 6}])

    calls: list[int] = []

    class _EarlyStopParakeetModel:
        def recognize(self, arr: np.ndarray, sample_rate: int = 16000):
            calls.append(len(arr))
            if len(calls) == 1:
                return SimpleNamespace(
                    text="First half sentence.",
                    tokens=["\u2581First", "\u2581half", "\u2581sentence", "."],
                    timestamps=[0.1, 0.5, 0.9, 1.4],
                )
            return SimpleNamespace(
                text="Second recovered sentence.",
                tokens=["\u2581Second", "\u2581recovered", "\u2581sentence", "."],
                timestamps=[0.3, 0.9, 1.8, 2.5],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda model_name: _EarlyStopParakeetModel())
    opts = PipelineOptions(
        video_path=wav_path,
        asr_backend="parakeet_onnx",
        asr_preset="english_fast",
        source_lang="en",
    )
    segs = list(adapter.transcribe_stream(wav_path, opts))
    joined = " ".join(s.text for s in segs)
    assert len(calls) >= 2
    assert "First half sentence." in joined
    assert "Second recovered sentence." in joined


def test_parakeet_strips_tdt_silence_burst_hallucination_while_preserving_voiced_tail(tmp_path: Path, monkeypatch) -> None:
    import numpy as np
    from types import SimpleNamespace
    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter

    sr = 16000
    # 0.0~0.50초: "I think" 유성음, 0.55~1.05초: 완전 무음
    audio = np.zeros(int(1.05 * sr), dtype=np.float32)
    t_speech = np.arange(int(0.45 * sr), dtype=np.float32) / float(sr)
    audio[int(0.05 * sr) : int(0.50 * sr)] = (0.18 * np.sin(2.0 * np.pi * 210.0 * t_speech)).astype(np.float32)

    class _FakeWin:
        start_sec = 487.530
        end_sec = 488.580
        def __init__(self, arr: np.ndarray) -> None:
            self.audio = arr

    class _BurstParakeetModel:
        def recognize(self, arr, sample_rate=16000):
            return SimpleNamespace(
                text="I think it's a very good thing.",
                tokens=["\u2581I", "\u2581think", "\u2581it's", "\u2581a", "\u2581very", "\u2581good", "\u2581thing."],
                timestamps=[0.24, 0.40, 0.88, 0.88, 0.88, 0.88, 0.89],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    raw_text, words = adapter._recognize_window_with_recovery(_BurstParakeetModel(), _FakeWin(audio))
    assert raw_text == "I think"
    assert [w.text for w in words] == ["I", "think"]

    # 반대로 뒤쪽 꼬리에 실제 음성 에너지가 존재하면 빠른 발화여도 보존해야 함
    voiced_audio = audio.copy()
    t_tail = np.arange(int(0.30 * sr), dtype=np.float32) / float(sr)
    voiced_audio[int(0.70 * sr) : int(1.00 * sr)] = (0.15 * np.sin(2.0 * np.pi * 190.0 * t_tail)).astype(np.float32)
    raw_voiced, words_voiced = adapter._recognize_window_with_recovery(_BurstParakeetModel(), _FakeWin(voiced_audio))
    assert "good" in raw_voiced
    assert len(words_voiced) == 7


def test_parakeet_recovers_empty_active_speech_window_with_symmetric_padding(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter

    sr = 16000
    dur_sec = 4.0
    t_arr = np.arange(int(dur_sec * sr), dtype=np.float32) / float(sr)
    # 시작 직후(0.0초)부터 발화가 계속 이어져 선두 무음이 0.18초 미만인 활성 윈도우
    active_audio = (0.20 * np.sin(2.0 * np.pi * 220.0 * t_arr)).astype(np.float32)

    class _FakeWin:
        start_sec = 0.0
        end_sec = dur_sec

        def __init__(self, arr: np.ndarray) -> None:
            self.audio = arr

    calls: list[int] = []

    class _PadSensitiveParakeetModel:
        def recognize(self, arr: np.ndarray, sample_rate: int = 16000):
            calls.append(len(arr))
            # 비패딩 원본(len == 64000)은 TDT INT8 빈 출력('') 붕괴 재현, 양측 패딩 시 정상 복구
            if len(arr) <= int(dur_sec * sr):
                return SimpleNamespace(text="", tokens=[], timestamps=[])
            # 패딩 오프셋(0.10s)이 반영되어 0.04s 위치에 시작 토큰 배치
            return SimpleNamespace(
                text="As opposed to running workshops in places.",
                tokens=["\u2581As", "\u2581opposed", "\u2581to", "\u2581running", "\u2581workshops."],
                timestamps=[0.04, 0.25, 0.80, 1.15, 2.20],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    raw_text, words = adapter._recognize_window_with_recovery(_PadSensitiveParakeetModel(), _FakeWin(active_audio))

    assert len(calls) >= 2
    assert "workshops" in raw_text
    assert [w.text for w in words] == ["As", "opposed", "to", "running", "workshops."]
    assert words[0].start_sec >= 0.0
    assert words[-1].end_sec <= dur_sec


def test_parakeet_recovers_empty_active_speech_window_via_split_fallback(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter

    sr = 16000
    dur_sec = 6.0
    t_arr = np.arange(int(dur_sec * sr), dtype=np.float32) / float(sr)
    active_audio = (0.18 * np.sin(2.0 * np.pi * 210.0 * t_arr)).astype(np.float32)

    class _FakeWin:
        start_sec = 10.0
        end_sec = 16.0

        def __init__(self, arr: np.ndarray) -> None:
            self.audio = arr

    split_calls: list[int] = []

    class _SplitFallbackParakeetModel:
        def recognize(self, arr: np.ndarray, sample_rate: int = 16000):
            split_calls.append(len(arr))
            # 전체 길이(>= 5.8s)는 원본/패딩 모두 빈 문자열을 반환하는 극단 케이스
            if len(arr) >= int(5.8 * sr):
                return SimpleNamespace(text="", tokens=[], timestamps=[])
            # 절반 분할(~3.3s + 패딩) 호출에 순서대로 앞/뒤 구간 반환
            half_idx = sum(1 for n in split_calls if n < int(5.8 * sr))
            if half_idx == 1:
                return SimpleNamespace(
                    text="First half clause many",
                    tokens=["\u2581First", "\u2581half", "\u2581clause", "\u2581many"],
                    timestamps=[0.20, 0.80, 1.50, 2.85],
                )
            return SimpleNamespace(
                text="many times before.",
                tokens=["\u2581many", "\u2581times", "\u2581before."],
                timestamps=[0.20, 0.90, 1.80],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    raw_text, words = adapter._recognize_window_with_recovery(_SplitFallbackParakeetModel(), _FakeWin(active_audio))

    assert "First half clause many times before." == raw_text
    assert [w.text for w in words] == ["First", "half", "clause", "many", "times", "before."]


def test_parakeet_tokens_to_words_caps_span_splits_numbers_and_recovers_skip_gap(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from core.domain.models import AsrWord
    from core.infra.asr.coverage_guard import find_uncovered_speech_gaps
    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter, tokens_to_words

    # 1) 5초 이상 발화가 건너뛰어진 경우 직전 단어('together.')가 5.5s로 부풀어 CoverageGuard를 가리지 않아야 함
    sr = 16000
    dur_sec = 7.0
    t_arr = np.arange(int(dur_sec * sr), dtype=np.float32) / float(sr)
    audio = (0.18 * np.sin(2.0 * np.pi * 210.0 * t_arr)).astype(np.float32)
    words_gap = tokens_to_words(
        ["\u2581together", ".", "\u2581I"],
        [0.20, 0.35, 5.80],
        offset_sec=20.0,
        max_end_sec=27.0,
    )
    assert words_gap[0].end_sec < 21.0
    gaps = find_uncovered_speech_gaps(
        audio,
        sr,
        [SimpleNamespace(start_sec=0.0, end_sec=7.0)],
        [AsrWord(w.text, w.start_sec - 20.0, w.end_sec - 20.0, 1.0) for w in words_gap],
        min_gap_sec=1.25,
    )
    assert len(gaps) == 1 and gaps[0].duration_sec >= 4.0

    # 2) SentencePiece 숫자·화폐 앞 공백 누락 분리 + 기술 약어/모델명(CO2, MP3, Qwen3) 보존
    words_num = tokens_to_words(
        ["\u2581around", "$", "27", "\u2581by", "1600", "\u2581over", "90%", "\u2581CO", "2", "\u2581Qwen", "3"],
        [0.1, 0.3, 0.4, 0.7, 0.9, 1.2, 1.4, 1.7, 1.8, 2.1, 2.2],
        offset_sec=0.0,
    )
    assert [w.text for w in words_num] == ["around", "$27", "by", "1600", "over", "90%", "CO2", "Qwen3"]

    # 3) TDT 서브워드 스킵 갭('bloc' 0.56s -> 'porter') 감지 시 무음 패딩 재인식으로 온전한 단어 복원
    win3_dur = 3.8
    win3_audio = audio[: int(win3_dur * sr)].copy()

    class _FakeWin:
        start_sec = 15.5
        end_sec = 15.5 + win3_dur
        def __init__(self, arr: np.ndarray) -> None:
            self.audio = arr

    class _SkipGapParakeetModel:
        def recognize(self, arr: np.ndarray, sample_rate: int = 16000):
            if len(arr) <= int(win3_dur * sr):
                return SimpleNamespace(
                    text="it blocporter proteins",
                    tokens=["\u2581it", "\u2581blo", "c", "por", "ter", "\u2581proteins"],
                    timestamps=[1.8, 2.0, 2.24, 2.80, 2.96, 3.20],
                )
            return SimpleNamespace(
                text="it blocks transporter proteins",
                tokens=["\u2581it", "\u2581blo", "cks", "\u2581transp", "orter", "\u2581proteins"],
                timestamps=[1.95, 2.15, 2.40, 2.55, 2.90, 3.30],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    rec_txt, rec_words = adapter._recognize_window_with_recovery(_SkipGapParakeetModel(), _FakeWin(win3_audio))
    assert "blocks transporter" in rec_txt
    assert [w.text for w in rec_words] == ["it", "blocks", "transporter", "proteins"]
