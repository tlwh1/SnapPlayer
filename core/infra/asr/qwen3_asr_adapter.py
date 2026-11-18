"""Transformers 네이티브 Qwen3-ASR + Silero VAD 기반 다국어 음성 인식 어댑터."""

from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import numpy as np

from config import ASR_PRESETS
from core.domain.interfaces import AsrEngineInterface
from core.domain.models import AsrSegment, PipelineOptions
from core.infra.asr.faster_whisper_adapter import (
    FasterWhisperAsrAdapter,
    is_cuda_runtime_error,
)
from core.infra.asr.qwen3_aligner import Qwen3ForcedAligner
from core.infra.asr.vad_segmenter import (
    build_aligned_segments,
    compute_chunk_speech_profile,
    detect_speech_onset_in_profile,
    detect_speech_windows,
)
from core.infra.subtitle.postprocessor import is_hallucinated_text
from core.logger import get_logger
from core.runtime_env import (
    bootstrap_cuda_dlls,
    release_cuda_memory,
    select_device,
)


logger = get_logger("substream.asr.qwen3_asr")

_SAMPLE_RATE = 16000
_DEFAULT_MAX_CHUNK_SEC = 12.0

_LANG_NAME_TO_CODE: dict[str, str] = {
    "japanese": "ja",
    "english": "en",
    "chinese": "zh",
    "mandarin": "zh",
    "cantonese": "yue",
    "korean": "ko",
    "french": "fr",
    "german": "de",
    "spanish": "es",
    "italian": "it",
    "portuguese": "pt",
    "russian": "ru",
    "arabic": "ar",
    "hindi": "hi",
    "indonesian": "id",
    "thai": "th",
    "vietnamese": "vi",
    "turkish": "tr",
}


def normalize_language_code(raw_lang: Optional[str], fallback: Optional[str] = None) -> str:
    """Qwen3-ASR 출력 언어명('Japanese' 등)을 표준 ISO 코드('ja' 등)로 정규화합니다."""
    if raw_lang:
        cleaned = str(raw_lang).strip()
        if cleaned:
            lowered = cleaned.lower()
            if lowered in _LANG_NAME_TO_CODE:
                return _LANG_NAME_TO_CODE[lowered]
            if len(lowered) <= 5:
                return lowered
    if fallback and fallback != "auto":
        return fallback
    return "ja"


class Qwen3AsrAdapter(AsrEngineInterface):
    """Transformers 네이티브 Qwen3ASRForConditionalGeneration 기반 ASR 어댑터."""

    engine_id = "qwen3_asr"

    def __init__(self, models_cache_dir: Optional[Path] = None) -> None:
        self._models_cache_dir = models_cache_dir
        self._model: Any = None
        self._processor: Any = None
        self._aligner: Optional[Qwen3ForcedAligner] = None
        self._loaded_key: Optional[tuple[str, str, str]] = None
        self._lock = threading.RLock()

    def _get_or_load_model(
        self,
        model_name: str,
        device: str,
        compute_type: str,
    ) -> tuple[Any, Any, str, Any]:
        bootstrap_cuda_dlls()
        import torch

        resolved_device = select_device(device)
        if resolved_device == "cuda":
            if compute_type == "float16":
                torch_dtype = torch.float16
                dtype_tag = "float16"
            else:
                bf16_ok = bool(torch.cuda.is_available() and torch.cuda.is_bf16_supported())
                torch_dtype = torch.bfloat16 if bf16_ok else torch.float16
                dtype_tag = "bfloat16" if bf16_ok else "float16"
        else:
            torch_dtype = torch.float32
            dtype_tag = "float32"

        key = (model_name, resolved_device, dtype_tag)
        if self._model is not None and self._processor is not None and self._loaded_key == key:
            return self._model, self._processor, resolved_device, torch_dtype

        self.unload()
        from transformers import AutoProcessor, Qwen3ASRForConditionalGeneration

        cache_dir = str(self._models_cache_dir) if self._models_cache_dir else None
        logger.info(
            "Qwen3-ASR 모델 로드 중: %s (device=%s, dtype=%s)",
            model_name,
            resolved_device,
            dtype_tag,
        )
        processor = AutoProcessor.from_pretrained(model_name, cache_dir=cache_dir)
        model = Qwen3ASRForConditionalGeneration.from_pretrained(
            model_name,
            cache_dir=cache_dir,
            dtype=torch_dtype,
        )
        if hasattr(model, "to"):
            model = model.to(resolved_device)
        if hasattr(model, "eval"):
            model.eval()

        self._model = model
        self._processor = processor
        self._loaded_key = key
        return model, processor, resolved_device, torch_dtype

    @staticmethod
    def _load_audio_array(audio_path: Path) -> np.ndarray:
        """오디오 파일을 16kHz 모노 float32 ndarray로 디코딩합니다 (FFmpeg 폴백으로 PyAV 충돌 우회)."""
        loaded = FasterWhisperAsrAdapter._load_audio_input(audio_path)
        if isinstance(loaded, np.ndarray):
            return loaded.astype(np.float32, copy=False)

        ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(loaded),
                "-vn",
                "-sn",
                "-dn",
                "-f",
                "f32le",
                "-acodec",
                "pcm_f32le",
                "-ac",
                "1",
                "-ar",
                str(_SAMPLE_RATE),
                "pipe:1",
            ],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"FFmpeg 오디오 디코딩 실패 ({audio_path.name}): {err or proc.returncode}")
        if not proc.stdout:
            return np.zeros(0, dtype=np.float32)
        return np.frombuffer(proc.stdout, dtype=np.float32).copy()

    @staticmethod
    def _detect_speech_chunks(
        audio_arr: np.ndarray,
        preset: dict[str, Any],
    ) -> list[tuple[float, float, np.ndarray]]:
        """공용 Silero VAD + RMS 에너지 최저점 분할기로 발화 청크를 추출합니다."""
        if audio_arr.size == 0:
            return []

        vad_params = dict(preset.get("vad_parameters") or {})
        max_chunk_sec = float(vad_params.get("max_speech_duration_s", _DEFAULT_MAX_CHUNK_SEC) or _DEFAULT_MAX_CHUNK_SEC)
        max_chunk_sec = max(2.0, min(30.0, max_chunk_sec))

        if preset.get("vad_filter", True):
            windows = detect_speech_windows(
                audio_arr,
                sample_rate=_SAMPLE_RATE,
                vad_params=vad_params,
                max_chunk_sec=max_chunk_sec,
                min_chunk_sec=0.08,
                pad_sec=0.0,
            )
            return [(w.start_sec, w.end_sec, w.audio) for w in windows]

        windows: list[tuple[float, float, np.ndarray]] = []
        max_samples = int(max_chunk_sec * _SAMPLE_RATE)
        cur = 0
        while cur < len(audio_arr):
            nxt = min(len(audio_arr), cur + max_samples)
            if nxt - cur >= int(0.08 * _SAMPLE_RATE):
                windows.append((cur / _SAMPLE_RATE, nxt / _SAMPLE_RATE, audio_arr[cur:nxt]))
            cur = nxt
        return windows

    @staticmethod
    def _parse_decoded_output(decoded: Any, forced_lang: Optional[str]) -> tuple[str, str]:
        """processor.decode(..., return_format='parsed') 결과를 (텍스트, 언어코드)로 정규화합니다."""
        if isinstance(decoded, list):
            item = decoded[0] if decoded else {}
        else:
            item = decoded

        if isinstance(item, dict):
            raw_text = str(item.get("transcription") or "")
            raw_lang = item.get("language")
        else:
            raw_text = str(item or "")
            raw_lang = None

        text = raw_text.strip()
        lang_code = normalize_language_code(raw_lang, fallback=forced_lang)
        return text, lang_code

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        preset = ASR_PRESETS.get(options.asr_preset, ASR_PRESETS["qwen3_asr_fast"])
        model_name = options.asr_model or preset["model"]
        forced_lang = None if options.source_lang == "auto" else options.source_lang

        audio_arr = self._load_audio_array(audio_path)
        chunks = self._detect_speech_chunks(audio_arr, preset)
        if not chunks:
            return

        with self._lock:
            import torch

            model, processor, resolved_device, torch_dtype = self._get_or_load_model(
                model_name,
                options.device,
                options.compute_type,
            )

            notified_lang = False
            idx = 1
            for start_sec, end_sec, chunk_audio in chunks:
                if cancel_check is not None and cancel_check():
                    logger.info("사용자 요청으로 Qwen3-ASR 스트림이 중단되었습니다.")
                    break

                try:
                    inputs = processor.apply_transcription_request(
                        audio=chunk_audio,
                        language=forced_lang,
                        prompt=None,
                    )
                    if hasattr(inputs, "to"):
                        inputs = inputs.to(resolved_device)
                    else:
                        inputs = {
                            k: (v.to(resolved_device) if hasattr(v, "to") else v)
                            for k, v in dict(inputs).items()
                        }
                    for k, v in list(inputs.items()):
                        if hasattr(v, "is_floating_point") and v.is_floating_point():
                            inputs[k] = v.to(dtype=torch_dtype)

                    with torch.inference_mode():
                        output_ids = model.generate(**inputs, max_new_tokens=256)

                    prompt_len = int(inputs["input_ids"].shape[1])
                    generated_ids = output_ids[:, prompt_len:]
                    decoded = processor.decode(generated_ids[0], return_format="parsed")
                except Exception as exc:
                    if is_cuda_runtime_error(exc):
                        self.unload()
                    raise

                text, lang_code = self._parse_decoded_output(decoded, forced_lang)
                if not notified_lang:
                    notified_lang = True
                    if on_detected_language is not None:
                        on_detected_language(lang_code, 1.0)

                if not text:
                    continue
                if options.enable_hallucination_filter and is_hallucinated_text(text):
                    continue

                if self._aligner is None:
                    self._aligner = Qwen3ForcedAligner(device=options.device)
                forced_words = self._aligner.align_words(
                    chunk_audio,
                    text,
                    language=lang_code,
                    offset_sec=start_sec,
                )
                aligned_cues = build_aligned_segments(
                    text,
                    chunk_audio,
                    start_sec,
                    end_sec,
                    lang=lang_code,
                    forced_words=forced_words,
                )
                chunk_profile = compute_chunk_speech_profile(chunk_audio, _SAMPLE_RATE)
                for cue_start, cue_end, cue_text, cue_words in aligned_cues:
                    onset_abs = detect_speech_onset_in_profile(
                        cue_start,
                        cue_end,
                        text=cue_text,
                        profile=chunk_profile,
                        profile_start_sec=start_sec,
                    )
                    yield AsrSegment(
                        index=idx,
                        start_sec=onset_abs,
                        end_sec=cue_end,
                        text=cue_text,
                        language=lang_code,
                        words=cue_words,
                        speech_onset_sec=onset_abs,
                    )
                    idx += 1

    def unload(self) -> None:
        with self._lock:
            released = False
            if self._aligner is not None:
                self._aligner.unload()
                self._aligner = None
                released = True
            if self._model is not None or self._processor is not None:
                self._model = None
                self._processor = None
                self._loaded_key = None
                released = True
            if released:
                release_cuda_memory()
