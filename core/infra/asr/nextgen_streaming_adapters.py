"""차세대 스트리밍·통합 ASR 어댑터 (VibeVoice-ASR · Moonshine v2).

참고 논문 및 오픈소스:
- VibeVoice-ASR (arXiv:2601.18184, arXiv:2609.02812, microsoft/VibeVoice-ASR / VibeASR.cpp):
  단일 패스로 ASR + 화자 분리 + 핫워드/용어집 문맥 주입을 수행하는 장문 통합 음성 모델.
- Moonshine v2 (arXiv:2602.12241, UsefulSensors/moonshine-streaming-medium):
  30초 제로패딩을 제거한 에르고딕 슬라이딩 윈도우 스트리밍 인코더 기반 저지연 온디바이스 ASR.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import re
import threading
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import numpy as np

from core.domain.interfaces import AsrEngineInterface
from core.domain.models import AsrSegment, PipelineOptions
from core.logger import get_logger

logger = get_logger("substream.asr.nextgen_streaming")

DEFAULT_VIBEVOICE_MODEL = "microsoft/VibeVoice-ASR"
DEFAULT_MOONSHINE_V2_MODEL = "UsefulSensors/moonshine-streaming-medium"

# VibeVoice-ASR 텍스트 포맷 예: "[00:01.20 - 00:04.50] Speaker 1: Hello world"
_VIBEVOICE_LINE_RE = re.compile(
    r"^\s*\[?\s*(?P<start>\d+(?::\d{2})?(?:\.\d+)?)\s*(?:-|-->|~)\s*(?P<end>\d+(?::\d{2})?(?:\.\d+)?)\s*\]?\s*"
    r"(?:(?P<speaker>Speaker\s*\d+|S\d+)\s*:\s*)?(?P<text>.+?)\s*$",
    re.IGNORECASE,
)


def _parse_timestamp_sec(raw: str) -> float:
    text = (raw or "").strip()
    if ":" in text:
        parts = text.split(":")
        try:
            if len(parts) == 2:
                return int(parts[0]) * 60.0 + float(parts[1])
            if len(parts) == 3:
                return int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2])
        except ValueError:
            return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def _normalize_speaker_label(raw: Optional[str]) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    digits = "".join(ch for ch in val if ch.isdigit())
    if digits:
        num = int(digits)
        return f"S{num if num >= 1 else 1}"
    return val[:12]


def parse_vibevoice_output(payload: Any, *, default_lang: str = "en") -> list[AsrSegment]:
    """VibeVoice-ASR JSON 또는 타임스탬프+화자 텍스트 출력을 AsrSegment 목록으로 변환합니다."""
    segments: list[AsrSegment] = []

    if isinstance(payload, dict):
        lang = str(payload.get("language") or default_lang or "en").strip().lower()
        raw_items = payload.get("segments")
        if isinstance(raw_items, list):
            for idx, item in enumerate(raw_items, start=1):
                if not isinstance(item, dict):
                    continue
                text = str(item.get("text") or item.get("content") or "").strip()
                if not text:
                    continue
                start_sec = float(item.get("start_sec", item.get("start", 0.0)) or 0.0)
                end_sec = float(item.get("end_sec", item.get("end", start_sec + 1.0)) or (start_sec + 1.0))
                if end_sec < start_sec:
                    end_sec = start_sec + 0.5
                speaker = _normalize_speaker_label(item.get("speaker") or item.get("speaker_id"))
                segments.append(
                    AsrSegment(
                        index=idx,
                        start_sec=round(start_sec, 3),
                        end_sec=round(end_sec, 3),
                        text=text,
                        language=lang,
                        speaker=speaker,
                    )
                )
            return segments
        # OpenAI 호환 text 단일 필드
        if isinstance(payload.get("text"), str):
            payload = payload["text"]

    if isinstance(payload, str):
        for line in payload.splitlines():
            m = _VIBEVOICE_LINE_RE.match(line)
            if not m:
                continue
            text = m.group("text").strip()
            if not text:
                continue
            start_sec = _parse_timestamp_sec(m.group("start"))
            end_sec = max(start_sec + 0.2, _parse_timestamp_sec(m.group("end")))
            speaker = _normalize_speaker_label(m.group("speaker"))
            segments.append(
                AsrSegment(
                    index=len(segments) + 1,
                    start_sec=round(start_sec, 3),
                    end_sec=round(end_sec, 3),
                    text=text,
                    language=default_lang or "en",
                    speaker=speaker,
                )
            )
    return segments


class VibeVoiceAsrAdapter(AsrEngineInterface):
    """Microsoft VibeVoice-ASR (arXiv:2601.18184 / 2609.02812) 통합 ASR+화자분리+핫워드 어댑터.

    로컬 `VibeASR.cpp` 또는 vLLM/FastAPI 호환 HTTP 엔드포인트(`api_url`)에 오디오와
    용어집/사전 핫워드(`options.asr_hotwords`, `options.glossary`)를 함께 전달해
    단일 패스로 타임스탬프·화자·텍스트를 수신합니다.
    """

    engine_id = "vibevoice_asr"

    def __init__(
        self,
        models_cache_dir: Optional[Path] = None,
        *,
        api_url: str = "",
        timeout_sec: float = 120.0,
    ) -> None:
        self._models_cache_dir = models_cache_dir
        self._api_url = (api_url or "").strip().rstrip("/")
        self._timeout_sec = max(5.0, float(timeout_sec))
        self._lock = threading.Lock()

    def is_available(self) -> bool:
        return bool(self._api_url)

    def _build_context_hotwords(self, options: PipelineOptions) -> str:
        parts: list[str] = []
        if getattr(options, "asr_hotwords", None):
            parts.append(str(options.asr_hotwords).strip())
        if getattr(options, "glossary", None):
            parts.append(str(options.glossary).strip())
        return "\n".join(p for p in parts if p)[:2000]

    def _call_endpoint(self, audio_path: Path, options: PipelineOptions) -> Any:
        if not self._api_url:
            raise RuntimeError(
                "VibeVoice-ASR 엔드포인트(`VIBEVOICE_API_URL`)가 설정되지 않았습니다. "
                "로컬 VibeASR.cpp 또는 vLLM VibeVoice-ASR 서버 주소를 .env에 설정해 주세요."
            )
        audio_b64 = base64.b64encode(audio_path.read_bytes()).decode("ascii")
        payload = {
            "model": options.asr_model or DEFAULT_VIBEVOICE_MODEL,
            "language": None if (options.source_lang or "auto") == "auto" else options.source_lang,
            "context_hotwords": self._build_context_hotwords(options),
            "diarize": True,
            "audio_base64": audio_b64,
            "audio_format": audio_path.suffix.lstrip(".").lower() or "wav",
        }
        endpoint = self._api_url if self._api_url.endswith("/transcribe") else f"{self._api_url}/transcribe"
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_sec) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.URLError as exc:
            raise RuntimeError(f"VibeVoice-ASR 서버 통신 실패({endpoint}): {exc}") from exc
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        if cancel_check and cancel_check():
            return
        with self._lock:
            raw_resp = self._call_endpoint(audio_path, options)
        default_lang = "en" if (options.source_lang or "auto") == "auto" else options.source_lang
        segments = parse_vibevoice_output(raw_resp, default_lang=default_lang)
        if on_detected_language and segments:
            on_detected_language(segments[0].language or default_lang, 0.95)
        for seg in segments:
            if cancel_check and cancel_check():
                return
            yield seg


def slice_wav_streaming_windows(
    audio_path: Path,
    *,
    window_sec: float = 8.0,
    stride_sec: float = 7.5,
) -> list[tuple[float, float, np.ndarray, int]]:
    """16kHz WAV를 30초 패딩 없이 가변 길이 슬라이딩 윈도우 배열로 분할합니다."""
    win = max(1.0, float(window_sec))
    stride = max(0.5, min(win, float(stride_sec)))
    with wave.open(str(audio_path), "rb") as wf:
        sr = wf.getframerate()
        n_ch = wf.getnchannels()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())

    if sw == 2:
        pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        pcm = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        pcm = np.frombuffer(raw, dtype=np.uint8).astype(np.float32) / 128.0 - 1.0

    if n_ch > 1:
        pcm = pcm.reshape(-1, n_ch).mean(axis=1)

    total_samples = pcm.size
    if total_samples == 0:
        return []

    win_samples = int(win * sr)
    stride_samples = int(stride * sr)
    windows: list[tuple[float, float, np.ndarray, int]] = []
    pos = 0
    while pos < total_samples:
        end = min(total_samples, pos + win_samples)
        chunk = pcm[pos:end]
        if chunk.size >= int(0.25 * sr):
            windows.append((pos / sr, end / sr, chunk, sr))
        if end >= total_samples:
            break
        pos += stride_samples
    return windows


class MoonshineV2AsrAdapter(AsrEngineInterface):
    """Moonshine v2 (arXiv:2602.12241) 에르고딕 슬라이딩 윈도우 스트리밍 ASR 어댑터.

    `moonshine_onnx` 패키지가 설치되어 있으면 ONNX 가속 런타임으로 가변 길이 윈도우를
    제로 패딩 없이 실시간 전사합니다.
    """

    engine_id = "moonshine_v2"

    def __init__(
        self,
        models_cache_dir: Optional[Path] = None,
        *,
        window_sec: float = 8.0,
        stride_sec: float = 7.5,
    ) -> None:
        self._models_cache_dir = models_cache_dir
        self._window_sec = max(2.0, float(window_sec))
        self._stride_sec = max(1.0, float(stride_sec))
        self._model: Any = None
        self._loaded_model_name: str = ""
        self._lock = threading.Lock()

    @staticmethod
    def is_available() -> bool:
        return importlib.util.find_spec("moonshine_onnx") is not None

    def _transcribe_window(self, samples: np.ndarray, model_name: str) -> str:
        if not self.is_available():
            raise RuntimeError(
                "Moonshine v2 실행을 위해 `pip install useful-moonshine-onnx` 설치가 필요합니다."
            )
        from moonshine_onnx import MoonshineOnnxModel, load_tokenizer  # type: ignore[import-not-found]

        with self._lock:
            if self._model is None or self._loaded_model_name != model_name:
                self._model = (MoonshineOnnxModel(model_name=model_name), load_tokenizer())
                self._loaded_model_name = model_name
            onnx_model, tokenizer = self._model
            tokens = onnx_model.generate(samples[np.newaxis, :])
            decoded = tokenizer.decode_batch(tokens)
        return (decoded[0] if decoded else "").strip()

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        model_name = options.asr_model or DEFAULT_MOONSHINE_V2_MODEL
        lang = "en" if (options.source_lang or "auto") == "auto" else options.source_lang
        if on_detected_language:
            on_detected_language(lang, 0.90)

        windows = slice_wav_streaming_windows(
            audio_path,
            window_sec=self._window_sec,
            stride_sec=self._stride_sec,
        )
        idx = 0
        for start_sec, end_sec, chunk, _sr in windows:
            if cancel_check and cancel_check():
                return
            # 무음 윈도우 빠른 스킵 (RMS 임계치)
            if float(np.sqrt(np.mean(np.square(chunk)))) < 0.004:
                continue
            text = self._transcribe_window(chunk, model_name)
            if not text:
                continue
            idx += 1
            yield AsrSegment(
                index=idx,
                start_sec=round(start_sec, 3),
                end_sec=round(end_sec, 3),
                text=text,
                language=lang,
            )

    def unload(self) -> None:
        with self._lock:
            self._model = None
            self._loaded_model_name = ""
