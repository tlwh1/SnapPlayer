"""NVIDIA Parakeet-TDT-0.6B-v3 (INT8 ONNX · CPU) + Silero VAD 기반 초고속 ASR 어댑터.

RTX GPU VRAM을 점유하지 않고(CPU ONNX Runtime INT8) 영어 및 유럽 25개국어를
RTF ~0.03 수준으로 정확하게 인식하며, SentencePiece 토큰 타임스탬프와
Silero VAD·음성 발화 시작점(onset) 보정을 결합해 자연스러운 자막 큐를 생성합니다.
"""

from __future__ import annotations

import gc
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Sequence

import numpy as np

from config import ASR_PRESETS
from core.domain.interfaces import AsrEngineInterface
from core.domain.models import AsrSegment, AsrWord, PipelineOptions
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter
from core.infra.asr.vad_segmenter import (
    compute_chunk_speech_profile,
    detect_speech_onset_in_profile,
    detect_speech_windows,
    split_words_to_cues,
)
from core.infra.subtitle.postprocessor import is_hallucinated_text
from core.logger import get_logger


logger = get_logger("substream.asr.parakeet_onnx")

_SAMPLE_RATE = 16000
_DEFAULT_MAX_CHUNK_SEC = 12.0
_DEFAULT_MODEL_NAME = "istupakov/parakeet-tdt-0.6b-v3-onnx"
_ONNX_ASR_MODEL_TYPE = "nemo-parakeet-tdt-0.6b-v3"
PARAKEET_INT8_ALLOW_PATTERNS: tuple[str, ...] = (
    "config.json",
    "vocab.txt",
    "nemo128.onnx",
    "*.int8.onnx",
)

# NVIDIA Parakeet-TDT-0.6B-v3 공식 지원 25개 유럽 언어 코드
PARAKEET_SUPPORTED_LANGUAGES: frozenset[str] = frozenset(
    {
        "bg",
        "hr",
        "cs",
        "da",
        "nl",
        "en",
        "et",
        "fi",
        "fr",
        "de",
        "el",
        "hu",
        "it",
        "lv",
        "lt",
        "mt",
        "pl",
        "pt",
        "ro",
        "sk",
        "sl",
        "es",
        "sv",
        "ru",
        "uk",
    }
)


def is_parakeet_model_id(model_id: str) -> bool:
    """모델 식별자가 Parakeet ONNX 계열인지 판별합니다."""
    return "parakeet" in (model_id or "").lower()


def download_parakeet_int8_snapshot(model_id: str, cache_dir: Optional[Path] = None) -> Path:
    """Parakeet ONNX 저장소에서 INT8 실행에 필요한 최소 파일(~640MB)만 내려받습니다."""
    candidate = Path(model_id)
    if candidate.is_dir():
        return candidate

    from huggingface_hub import snapshot_download

    snapshot_path = snapshot_download(
        repo_id=model_id,
        cache_dir=str(cache_dir) if cache_dir else None,
        allow_patterns=list(PARAKEET_INT8_ALLOW_PATTERNS),
    )
    return Path(snapshot_path)


def tokens_to_words(
    tokens: Sequence[Any],
    timestamps: Sequence[Any],
    offset_sec: float,
    *,
    max_end_sec: Optional[float] = None,
) -> list[AsrWord]:
    """SentencePiece 토큰과 초 단위 타임스탬프를 단어 단위 AsrWord 목록으로 결합합니다."""
    words: list[AsrWord] = []
    cur_text = ""
    cur_start: Optional[float] = None
    cur_end: Optional[float] = None
    n = min(len(tokens), len(timestamps))
    if n == 0:
        return words

    def _clamp_ts(val: float) -> float:
        out = max(float(offset_sec), float(val))
        if max_end_sec is not None:
            out = min(float(max_end_sec), out)
        return out

    def _flush() -> None:
        if not cur_text or cur_start is None:
            return
        st = _clamp_ts(cur_start)
        raw_end = cur_end if cur_end is not None else st + 0.04
        ed = max(st + 0.04, _clamp_ts(raw_end))
        if max_end_sec is not None and ed > float(max_end_sec):
            ed = float(max_end_sec)
            st = min(st, max(float(offset_sec), ed - 0.02))
        words.append(
            AsrWord(
                text=cur_text,
                start_sec=round(st, 3),
                end_sec=round(ed, 3),
                probability=1.0,
            )
        )

    for i in range(n):
        raw_tok = str(tokens[i] or "")
        t = offset_sec + float(timestamps[i])
        t_next = offset_sec + (
            float(timestamps[i + 1]) if i + 1 < n else float(timestamps[i]) + 0.08
        )
        starts_new = raw_tok.startswith((" ", "\u2581")) or not cur_text
        clean_piece = raw_tok.lstrip(" \u2581")
        if not clean_piece:
            continue
        if starts_new and cur_text:
            _flush()
            cur_text = clean_piece
            cur_start = t
            cur_end = t_next
        else:
            if cur_start is None:
                cur_start = t
            cur_text += clean_piece
            cur_end = t_next

    _flush()
    return words


class ParakeetOnnxAsrAdapter(AsrEngineInterface):
    """onnx-asr 기반 NVIDIA Parakeet-TDT-0.6B-v3 (INT8 CPU) 어댑터."""

    engine_id = "parakeet_onnx"

    def __init__(self, models_cache_dir: Optional[Path] = None) -> None:
        self._models_cache_dir = models_cache_dir
        self._model = None
        self._loaded_model_name: Optional[str] = None
        self._lock = threading.RLock()

    @staticmethod
    def _load_audio_array(audio_path: Path) -> np.ndarray:
        """오디오 파일을 16kHz 모노 float32 ndarray로 디코딩합니다."""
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
    def _resolve_effective_lang(options: PipelineOptions) -> str:
        raw = (options.source_lang or "").strip().lower()
        if not raw or raw == "auto":
            return "en"
        base = raw.split("-")[0].split("_")[0]
        if base in PARAKEET_SUPPORTED_LANGUAGES:
            return base
        logger.warning(
            "Parakeet v3는 '%s' 언어를 공식 지원하지 않아 영어/유럽어 기본 모드('en')로 처리합니다.",
            options.source_lang,
        )
        return "en"

    def _get_or_load_model(self, model_name: str):
        with self._lock:
            if self._model is not None and self._loaded_model_name == model_name:
                return self._model

            self.unload()
            import onnx_asr

            snapshot_dir = download_parakeet_int8_snapshot(
                model_name,
                cache_dir=self._models_cache_dir,
            )
            logger.info(
                "Parakeet ONNX(INT8 CPU) 모델 로드 중: model=%s, path=%s",
                model_name,
                snapshot_dir,
            )
            loaded = onnx_asr.load_model(
                _ONNX_ASR_MODEL_TYPE,
                path=str(snapshot_dir),
                quantization="int8",
                providers=["CPUExecutionProvider"],
            )
            self._model = loaded.with_timestamps()
            self._loaded_model_name = model_name
            return self._model

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        """오디오를 Silero VAD로 분할한 뒤 Parakeet INT8 ONNX로 인식해 스트리밍 방출합니다."""
        preset = ASR_PRESETS.get(options.asr_preset or "english_fast") or ASR_PRESETS["english_fast"]
        model_name = (options.asr_model or preset.get("model") or _DEFAULT_MODEL_NAME).strip()
        effective_lang = self._resolve_effective_lang(options)

        audio_arr = self._load_audio_array(audio_path)
        vad_params = dict(preset.get("vad_parameters") or {})
        max_chunk_sec = float(vad_params.get("max_speech_duration_s") or _DEFAULT_MAX_CHUNK_SEC)

        windows = detect_speech_windows(
            audio_arr,
            sample_rate=_SAMPLE_RATE,
            vad_params=vad_params,
            max_chunk_sec=max_chunk_sec,
            min_chunk_sec=0.08,
            pad_sec=0.08,
        )

        model = self._get_or_load_model(model_name)
        notified_lang = False
        idx = 0

        for window in windows:
            if cancel_check and cancel_check():
                return
            if len(window.audio) < int(0.05 * _SAMPLE_RATE):
                continue

            res = model.recognize(window.audio, sample_rate=_SAMPLE_RATE)
            if not notified_lang:
                notified_lang = True
                if on_detected_language is not None:
                    on_detected_language(effective_lang, 1.0)

            raw_text = str(getattr(res, "text", "") or "").strip()
            raw_tokens = getattr(res, "tokens", None) or []
            raw_timestamps = getattr(res, "timestamps", None) or []
            words = tokens_to_words(
                raw_tokens,
                raw_timestamps,
                window.start_sec,
                max_end_sec=window.end_sec,
            )

            cues: list[tuple[float, float, str, list[AsrWord]]] = []
            if words:
                split = split_words_to_cues(
                    words,
                    lang=effective_lang,
                    max_dur=5.2,
                    pause_gap=0.45,
                    max_chars=76,
                )
                for cue_start, cue_end, cue_text, _avg_p, cue_words in split:
                    cleaned = (cue_text or "").strip()
                    if cleaned:
                        cues.append((float(cue_start), float(cue_end), cleaned, cue_words))
            elif raw_text:
                cues.append((float(window.start_sec), float(window.end_sec), raw_text, []))

            if not cues:
                continue

            chunk_profile = compute_chunk_speech_profile(window.audio, _SAMPLE_RATE)
            for cue_start, cue_end, cue_text, cue_words in cues:
                if cancel_check and cancel_check():
                    return
                if options.enable_hallucination_filter and is_hallucinated_text(cue_text):
                    continue
                onset_abs = detect_speech_onset_in_profile(
                    cue_start,
                    cue_end,
                    text=cue_text,
                    profile=chunk_profile,
                    profile_start_sec=window.start_sec,
                )
                eff_end = max(round(onset_abs + 0.05, 3), round(cue_end, 3))
                yield AsrSegment(
                    index=idx,
                    start_sec=onset_abs,
                    end_sec=eff_end,
                    text=cue_text,
                    language=effective_lang,
                    words=cue_words,
                    speech_onset_sec=onset_abs,
                )
                idx += 1

    def unload(self) -> None:
        with self._lock:
            if self._model is not None:
                self._model = None
                self._loaded_model_name = None
                gc.collect()
