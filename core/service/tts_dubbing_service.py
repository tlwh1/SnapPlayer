"""실시간 자막 더빙(TTS) 전처리, 무음 트리밍, 구간 맞추기(Pacing) 및 인메모리 LRU 캐시 서비스."""

from __future__ import annotations

import inspect
import io
import re
import threading
import time
import wave
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Mapping, Optional

import numpy as np

from core.domain.interfaces import TtsEngineInterface
from core.infra.financial_identifiers import normalize_retirement_plan_source
from core.infra.tts.pronunciation_ko import (
    normalize_ko_tts_pronunciation,
    sub_with_korean_josa,
)
from core.infra.tts.registry import TtsEngineRegistry
from core.infra.tts.time_stretch import (
    apply_prosody_contour,
    compact_internal_pauses,
    wsola_time_stretch,
)
from core.logger import get_logger


logger = get_logger("substream.service.tts")

_STAGE_DIRECTION_RE = re.compile(
    r"[\[(](?:음악|효과음|박수|웃음|한숨|배경음|BGM|SFX|music|applause|laughter|♪[^\])]*)[\])]",
    re.IGNORECASE,
)
# 외국어/원어 표기 뒤 한글 음역·번역 병기: "quinzee(퀸지)를" -> "퀸지를"
_FOREIGN_WITH_KO_GLOSS_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9\-_'’]*|[\u3040-\u30ff\u3400-\u9fff]+)\s*\(([가-힣][가-힣0-9\s·\-]*)\)"
)
# 한글/영문/숫자 뒤 괄호 원어 병기 제거: "퀸지(quinzee)를" -> "퀸지를", "도쿄(東京)에" -> "도쿄에"
_FOREIGN_PAREN_GLOSS_RE = re.compile(
    r"\s*\((?=[^)]*[A-Za-z\u3040-\u30ff\u3400-\u9fff])[A-Za-z0-9\s\-_.'’·,:;/!?+&~\u3040-\u30ff\u3400-\u9fff]+\)"
)
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_DOLLAR_RE = re.compile(r"\$\s*(\d+(?:,\d{3})*(?:\.\d+)?)")
_EURO_RE = re.compile(r"€\s*(\d+(?:,\d{3})*(?:\.\d+)?)")
_YEN_RE = re.compile(r"[¥￥]\s*(\d+(?:,\d{3})*(?:\.\d+)?)")
_VERSION_RE = re.compile(r"\bv\.?(\d+(?:\.\d+)+)\b", re.IGNORECASE)
_VS_TOKEN_RE = re.compile(r"(?<=\s)vs\.?(?=\s|$)", re.IGNORECASE)
_HAS_SPEECH_CHAR_RE = re.compile(r"[0-9A-Za-z가-힣ぁ-んァ-ヶ一-龥]")
_KO_TTS_DISALLOWED_RE = re.compile(r"[^0-9A-Za-z가-힣ぁ-んァ-ヶ一-龥\s.,?!]")
_GEN_TTS_DISALLOWED_RE = re.compile(r"[^0-9A-Za-z가-힣ぁ-んァ-ヶー一-龥\s.,?!'’\-。、？！]")
_JSON_TTS_ARTIFACT_RE = re.compile(r"\(\s*\}\s*\)\s*,?\s*\{?|\}\s*,?\s*\{|\{\s*\}|^\s*[)\]]+\s*,?\s*")
_DECORATIVE_TTS_SYMBOL_RE = re.compile(r"(?:>{2,}|<{2,}|[▶▷♪♫★☆※•·]+|ㅡ{2,}|─{2,}|—{2,}|--+)")
_KO_SINGLE_HUM_RE = re.compile(r"^(?:음음+|음(?:\s*\.{3,}|…+))[.!]?$")
_KO_SINGLE_HMM_RE = re.compile(r"^(?:흠흠+|흠(?:\s*\.{3,}|…+))[.!]?$")
_MAX_TTS_CHARS = 280


def normalize_tts_text(
    raw_text: str,
    lang: str = "ko",
    *,
    custom_pronunciations: Optional[Mapping[str, str]] = None,
) -> str:
    """화면 자막 텍스트를 TTS 엔진이 오류 없이 낭독하도록 문자·발음·기본 구두점(. , ? !) 중심으로 정제합니다."""
    text = str(raw_text or "").replace("\r\n", " ").replace("\n", " ").strip()
    if not text:
        return ""
    text = _JSON_TTS_ARTIFACT_RE.sub(" ", text)
    text = _STAGE_DIRECTION_RE.sub(" ", text)
    text = _DECORATIVE_TTS_SYMBOL_RE.sub(" ", text)
    if (lang or "ko").strip().lower().startswith("ko"):
        # The parentheses in 401(k) are part of the identifier, not a pronunciation gloss.
        text = normalize_retirement_plan_source(text, compact=True)
        # 원어 병기 중복 발음 방지: "퀸지(quinzee)를" -> "퀸지를", "quinzee(퀸지)를" -> "퀸지를"
        text = _FOREIGN_WITH_KO_GLOSS_RE.sub(r"\2", text)
        text = _FOREIGN_PAREN_GLOSS_RE.sub("", text)
        text = re.sub(r"[()]", " ", text)
        text = sub_with_korean_josa(_PERCENT_RE, lambda m: f"{m.group(1)}퍼센트", text)
        text = sub_with_korean_josa(_DOLLAR_RE, lambda m: f"{m.group(1)}달러", text)
        text = sub_with_korean_josa(_EURO_RE, lambda m: f"{m.group(1)}유로", text)
        text = sub_with_korean_josa(_YEN_RE, lambda m: f"{m.group(1)}엔", text)
        text = sub_with_korean_josa(_VERSION_RE, lambda m: f"버전 {m.group(1)}", text)
        text = _VS_TOKEN_RE.sub("대", text)
        text = normalize_ko_tts_pronunciation(
            text,
            custom_pronunciations=custom_pronunciations,
        )
        # 단독 단음절 감탄사('음...', '음음', '흠...')는 두 번 끊어 읽지 않고 한 호흡 장음('으음.'/'흐음.')으로 합성
        stripped_hum = text.strip()
        if _KO_SINGLE_HUM_RE.match(stripped_hum):
            text = "으음."
        elif _KO_SINGLE_HMM_RE.match(stripped_hum):
            text = "흐음."
    elif custom_pronunciations:
        # 비한국어(영·일·중 등) 출력 시에도 사용자 통합 사전의 TTS 발음 치환을 최장 일치로 적용
        pairs = sorted(
            ((str(k).strip(), str(v).strip()) for k, v in custom_pronunciations.items() if str(k).strip() and str(v).strip()),
            key=lambda p: len(p[0]),
            reverse=True,
        )
        for src_p, dst_p in pairs:
            if src_p.lower() == dst_p.lower():
                continue
            starts_alnum = bool(re.match(r"[A-Za-z0-9]", src_p[0]))
            ends_alnum = bool(re.match(r"[A-Za-z0-9]", src_p[-1]))
            pre = r"(?<![A-Za-z0-9])" if starts_alnum else ""
            suf = r"(?![A-Za-z0-9])" if ends_alnum else ""
            text = re.sub(rf"{pre}{re.escape(src_p)}{suf}", lambda _m, d=dst_p: d, text, flags=re.IGNORECASE)
    text = re.sub(r"\s*\.{3,}\s*|…+", ", ", text)
    text = re.sub(r"\s*→\s*", "에서 ", text)
    # TTS 발화 안정성을 위해 글자·공백·문장부호(. , ? !) 외 특수문자·괄호·단독 자모 ㅡ 제거
    if (lang or "ko").strip().lower().startswith("ko"):
        text = re.sub(r"(?:^|\s)ㅡ+(?=\s|$|[.,?!])", " ", text)
        text = _KO_TTS_DISALLOWED_RE.sub(" ", text)
    else:
        text = _GEN_TTS_DISALLOWED_RE.sub(" ", text)
    text = re.sub(r"\s+([.,?!])", r"\1", text)
    text = re.sub(r"([?!])\.+", r"\1", text)
    text = re.sub(r"([.,?!])\1+", r"\1", text)
    text = re.sub(r",\s*\.", ".", text)
    text = re.sub(r"\.\s*,", ".", text)
    text = re.sub(r"\s+", " ", text).strip(" ,")
    if not _HAS_SPEECH_CHAR_RE.search(text):
        return ""
    if len(text) > _MAX_TTS_CHARS:
        text = text[:_MAX_TTS_CHARS].rstrip()
    return text


def trim_silence(
    samples: np.ndarray,
    sample_rate: int,
    *,
    threshold: float = 0.0018,
    head_pad_sec: float = 0.025,
    tail_pad_sec: float = 0.065,
    fade_sec: float = 0.015,
) -> np.ndarray:
    """모델 앞뒤의 긴 디지털 무음 패딩(~0.4초+)을 제거하되 한국어 약한 끝음절/숨소리는 보존합니다."""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0 or sample_rate <= 0:
        return arr

    active_idx = np.flatnonzero(np.abs(arr) > float(threshold))
    if active_idx.size == 0:
        return np.zeros(0, dtype=np.float32)

    head_pad = int(max(0.0, head_pad_sec) * sample_rate)
    tail_pad = int(max(0.0, tail_pad_sec) * sample_rate)
    start = max(0, int(active_idx[0]) - head_pad)
    end = min(arr.size, int(active_idx[-1]) + 1 + tail_pad)
    sliced = np.array(arr[start:end], dtype=np.float32, copy=True)

    fade_len = min(int(max(0.0, fade_sec) * sample_rate), sliced.size // 4)
    if fade_len > 1:
        ramp_in = np.linspace(0.0, 1.0, fade_len, dtype=np.float32)
        ramp_out = np.linspace(1.0, 0.0, fade_len, dtype=np.float32)
        sliced[:fade_len] *= ramp_in
        sliced[-fade_len:] *= ramp_out

    peak = float(np.max(np.abs(sliced)))
    if peak > 0.96:
        sliced *= 0.96 / peak
    return sliced


def encode_wav_pcm16(samples: np.ndarray, sample_rate: int) -> bytes:
    """모노 float32 파형을 브라우저 Web Audio 디코딩용 16-bit PCM WAV 바이트로 인코딩합니다."""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    clipped = np.clip(arr, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype(np.int16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


@dataclass(frozen=True)
class TtsClipResult:
    """합성된 TTS 오디오 클립 결과."""

    wav_bytes: bytes
    duration_sec: float
    applied_speed: float
    sample_rate: int
    cached: bool = False
    isochronous_applied: bool = False
    raw_duration_sec: float = 0.0
    synth_elapsed_ms: float = 0.0
    effective_speed_cap: float = 1.58


def get_engine_speed_profile(
    engine_id: str = "supertonic",
    *,
    base_speed: float = 1.08,
    isochronous_mode: bool = False,
    supports_native_speed: Optional[bool] = None,
) -> dict[str, Any]:
    """TTS 엔진과 등시성 모드별 실제 유효 배속 상한 및 폐루프 적격성을 반환합니다."""
    clean_id = (engine_id or "supertonic").strip().lower()
    if clean_id in {"edge", "edge_tts"}:
        clean_id = "edge_tts"
    base = max(0.75, min(1.55, float(base_speed or 1.08)))
    if supports_native_speed is None:
        native = clean_id not in {"qwen3", "qwen3_clone"}
    else:
        native = bool(supports_native_speed)
    wsola_cap = 1.42
    native_cap = 1.58
    if clean_id == "supertonic":
        eff_cap = native_cap
    elif isochronous_mode and clean_id != "indextts2":
        eff_cap = round(min(1.78, max(native_cap if native else 1.58, base * wsola_cap)), 3)
    else:
        eff_cap = native_cap if native else round(min(1.78, max(1.58, base * 1.65)), 3)
    closed_loop_eligible = clean_id in {"supertonic", "indextts2"}
    return {
        "engine_id": clean_id,
        "supports_native_speed": native,
        "native_speed_cap": native_cap if native else None,
        "wsola_stretch_cap": wsola_cap,
        "isochronous_mode": bool(isochronous_mode),
        "effective_speed_cap": eff_cap,
        "closed_loop_eligible": closed_loop_eligible,
    }


class TtsDubbingService:
    """실시간 더빙 클립 합성·구간 길이 맞춤·인메모리 LRU 캐시 관리 서비스."""

    def __init__(
        self,
        registry: TtsEngineRegistry,
        *,
        max_cache_items: int = 320,
        max_cache_bytes: int = 96 * 1024 * 1024,
    ) -> None:
        self._registry = registry
        self._max_items = max(1, int(max_cache_items))
        self._max_bytes = max(1024, int(max_cache_bytes))
        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[tuple[Any, ...], TtsClipResult] = OrderedDict()
        self._cache_bytes = 0
        self._inflight_guard = threading.Lock()
        self._inflight_locks: dict[tuple[Any, ...], list[Any]] = {}
        self._gpu_activity_lock = threading.Lock()
        self._active_gpu_synths = 0
        self._last_gpu_activity_at = time.monotonic()

    @staticmethod
    def _is_gpu_tts_engine(engine_id: str) -> bool:
        return (engine_id or "").strip().lower() in {"qwen3", "qwen3_clone"}

    @contextmanager
    def _track_gpu_activity(self, engine_id: str) -> Iterator[None]:
        is_gpu = self._is_gpu_tts_engine(engine_id)
        if not is_gpu:
            yield
            return
        with self._gpu_activity_lock:
            self._active_gpu_synths += 1
            self._last_gpu_activity_at = time.monotonic()
        try:
            yield
        finally:
            with self._gpu_activity_lock:
                self._active_gpu_synths = max(0, self._active_gpu_synths - 1)
                self._last_gpu_activity_at = time.monotonic()

    def has_active_gpu_work(self) -> bool:
        """GPU TTS(Qwen3 등) 합성이 현재 실행 중인지 반환합니다."""
        with self._gpu_activity_lock:
            return self._active_gpu_synths > 0

    def last_gpu_activity_monotonic(self) -> float:
        """마지막 GPU TTS 합성·예열 완료 단조 시각(monotonic)을 반환합니다."""
        with self._gpu_activity_lock:
            return float(self._last_gpu_activity_at)

    @contextmanager
    def _acquire_key_lock(self, key: tuple[Any, ...]) -> Iterator[None]:
        with self._inflight_guard:
            entry = self._inflight_locks.get(key)
            if entry is None:
                entry = [threading.Lock(), 0]
                self._inflight_locks[key] = entry
            entry[1] += 1
            lock = entry[0]
        lock.acquire()
        try:
            yield
        finally:
            lock.release()
            with self._inflight_guard:
                cur = self._inflight_locks.get(key)
                if cur is entry:
                    cur[1] -= 1
                    if cur[1] <= 0:
                        self._inflight_locks.pop(key, None)

    def _cache_get(self, key: tuple[Any, ...]) -> Optional[TtsClipResult]:
        with self._cache_lock:
            item = self._cache.get(key)
            if item is None:
                return None
            self._cache.move_to_end(key)
            return TtsClipResult(
                wav_bytes=item.wav_bytes,
                duration_sec=item.duration_sec,
                applied_speed=item.applied_speed,
                sample_rate=item.sample_rate,
                cached=True,
                isochronous_applied=item.isochronous_applied,
                raw_duration_sec=item.raw_duration_sec,
                synth_elapsed_ms=0.0,
                effective_speed_cap=item.effective_speed_cap,
            )

    def _cache_put(self, key: tuple[Any, ...], result: TtsClipResult) -> None:
        size = len(result.wav_bytes)
        if size <= 0 or size > self._max_bytes:
            return
        with self._cache_lock:
            prev = self._cache.pop(key, None)
            if prev is not None:
                self._cache_bytes -= len(prev.wav_bytes)
            self._cache[key] = result
            self._cache_bytes += size
            while (len(self._cache) > self._max_items or self._cache_bytes > self._max_bytes) and self._cache:
                _, evicted = self._cache.popitem(last=False)
                self._cache_bytes -= len(evicted.wav_bytes)

    def list_engines(self) -> list[dict[str, Any]]:
        return self._registry.list_engines()

    def list_voices(self, engine_id: str = "supertonic") -> list[dict[str, str]]:
        return self._registry.get(engine_id).list_voices()

    def warmup(self, engine_id: str = "supertonic") -> dict[str, Any]:
        with self._track_gpu_activity(engine_id):
            return self._registry.get(engine_id).warmup()

    def get_cache_stats(self) -> dict[str, int]:
        with self._cache_lock:
            return {"items": len(self._cache), "bytes": int(self._cache_bytes)}

    def clear_cache(self) -> dict[str, int]:
        with self._cache_lock:
            freed = int(self._cache_bytes)
            cleared = len(self._cache)
            self._cache.clear()
            self._cache_bytes = 0
            return {"cleared_items": cleared, "freed_bytes": freed}

    @staticmethod
    def _normalize_voice_id(engine_id: str, voice_id: str, speaker_gender: str = "") -> str:
        if engine_id in ("edge_tts", "edge"):
            raw = (voice_id or "").strip()
            low = raw.lower()
            if low in ("", "auto", "f1", "m1"):
                return (
                    "ko-KR-InJoonNeural"
                    if low == "m1" or str(speaker_gender).strip().lower() == "male"
                    else "ko-KR-SunHiNeural"
                )
            return raw
        if engine_id == "supertonic":
            raw = (voice_id or "F1").strip().upper()
            return "F1" if raw in ("", "AUTO") else raw
        if engine_id == "qwen3_clone":
            return "clone"
        if engine_id == "indextts2":
            raw = (voice_id or "auto").strip().lower()
            return raw if raw else "auto"
        raw = (voice_id or "").strip().lower()
        if raw in ("", "auto", "f1", "m1"):
            if raw.startswith("m") or str(speaker_gender).strip().lower() == "male":
                return "ryan"
            return "sohee"
        return raw

    def predict_supertonic_duration(
        self, text: str, *, voice_id: str, speed: float,
        custom_pronunciations: Optional[Mapping[str, str]] = None,
    ) -> float | None:
        clean = normalize_tts_text(text, lang="ko", custom_pronunciations=custom_pronunciations)
        if not clean:
            return None
        engine = self._registry.get("supertonic")
        predict = getattr(engine, "predict_korean_duration", None)
        if not callable(predict):
            return None
        try:
            return predict(clean, voice_id=self._normalize_voice_id("supertonic", voice_id), speed=speed)
        except (AttributeError, ImportError, OSError, RuntimeError, ValueError, IndexError) as exc:
            logger.debug("Supertonic 발화 길이 예측 실패: %s", exc)
            return None

    @staticmethod
    def _invoke_synth(
        engine: Any,
        text: str,
        *,
        voice_id: str,
        lang: str,
        speed: float,
        steps: int,
        ref_audio_path: Optional[str],
        ref_text: str,
        ref_cache_key: str,
        speaker_gender: str,
        instruct: Optional[str],
        target_duration_sec: Optional[float] = None,
        emotion_prompt: Optional[str] = None,
        emotion_alpha: float = 0.6,
        defer_time_stretch: bool = False,
    ) -> tuple[Any, int]:
        kwargs: dict[str, Any] = {
            "voice_id": voice_id,
            "lang": lang,
            "speed": speed,
            "steps": steps,
        }
        try:
            sig = inspect.signature(engine.synthesize_waveform)
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            params = sig.parameters
        except (TypeError, ValueError):
            has_var_kw = False
            params = {}

        opt_values = {
            "ref_audio_path": ref_audio_path,
            "ref_text": ref_text,
            "ref_cache_key": ref_cache_key,
            "speaker_gender": speaker_gender,
            "instruct": instruct,
            "target_duration_sec": target_duration_sec,
            "emotion_prompt": emotion_prompt,
            "emotion_alpha": emotion_alpha,
            "defer_time_stretch": defer_time_stretch,
        }
        for k, v in opt_values.items():
            if has_var_kw or k in params:
                kwargs[k] = v
        return engine.synthesize_waveform(text, **kwargs)

    def synthesize_clip(
        self,
        text: str,
        *,
        engine_id: str = "supertonic",
        voice_id: str = "F1",
        lang: str = "ko",
        speed: float = 1.08,
        steps: int = 5,
        max_duration_sec: Optional[float] = None,
        target_duration_sec: Optional[float] = None,
        isochronous_mode: bool = False,
        ref_audio_path: Optional[str] = None,
        ref_text: str = "",
        ref_cache_key: str = "",
        speaker_gender: str = "",
        instruct: Optional[str] = None,
        emotion_prompt: Optional[str] = None,
        emotion_alpha: float = 0.6,
        pitch_shift_st: float = 0.0,
        gain_db: float = 0.0,
        custom_pronunciations: Optional[Mapping[str, str]] = None,
    ) -> Optional[TtsClipResult]:
        """텍스트를 더빙용 WAV 클립으로 합성합니다. 비언어/빈 자막이면 None을 반환합니다."""
        clean_lang = (lang or "ko").strip().lower()[:2] or "ko"
        clean_text = normalize_tts_text(
            text,
            lang=clean_lang,
            custom_pronunciations=custom_pronunciations,
        )
        if not clean_text:
            return None

        clean_engine = (engine_id or "supertonic").strip().lower()
        if clean_engine == "edge":
            clean_engine = "edge_tts"
        elif clean_engine in ("indextts", "indextts25", "indextts_2", "index_tts2"):
            clean_engine = "indextts2"
        clean_voice = self._normalize_voice_id(clean_engine, voice_id, speaker_gender)
        base_speed = max(0.75, min(1.55, float(speed)))
        safe_steps = max(2, min(12, int(steps)))
        slot_cap = round(float(max_duration_sec), 2) if max_duration_sec and max_duration_sec > 0 else 0.0
        target_dur = round(float(target_duration_sec), 2) if target_duration_sec and target_duration_sec > 0 else 0.0
        iso_enabled = bool(isochronous_mode) and target_dur >= 0.45
        ref_key = str(ref_cache_key or ref_audio_path or "")
        clean_instruct = str(instruct or "")
        clean_emo = str(emotion_prompt or "")
        safe_emo_alpha = round(max(0.0, min(1.0, float(emotion_alpha))), 2)
        safe_pitch_st = round(max(-2.2, min(2.2, float(pitch_shift_st or 0.0))), 2)
        safe_gain_db = round(max(-3.0, min(2.5, float(gain_db or 0.0))), 2)

        cache_key = (
            clean_engine,
            clean_voice,
            clean_lang,
            round(base_speed, 2),
            safe_steps,
            slot_cap,
            target_dur if (iso_enabled or clean_engine == "indextts2") else 0.0,
            iso_enabled,
            ref_key,
            str(speaker_gender or "").strip().lower(),
            clean_instruct,
            clean_emo,
            safe_emo_alpha if clean_emo else 0.0,
            safe_pitch_st,
            safe_gain_db,
            clean_text,
        )
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        with self._acquire_key_lock(cache_key):
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

            engine = self._registry.get(clean_engine)
            supports_dur_ctrl = bool(getattr(engine, "supports_duration_control", False))
            has_native_speed = getattr(engine, "supports_native_speed", True)
            try:
                _synth_sig = inspect.signature(engine.synthesize_waveform)
                supports_defer_stretch = "defer_time_stretch" in _synth_sig.parameters
            except (TypeError, ValueError):
                supports_defer_stretch = False
            defer_stretch = bool(not has_native_speed and not supports_dur_ctrl and supports_defer_stretch)
            t_synth_start = time.perf_counter()
            with self._track_gpu_activity(clean_engine):
                raw_wave, sr = self._invoke_synth(
                    engine,
                    clean_text,
                    voice_id=clean_voice,
                    lang=clean_lang,
                    speed=(1.0 if defer_stretch else base_speed),
                    steps=safe_steps,
                    ref_audio_path=ref_audio_path,
                    ref_text=ref_text,
                    ref_cache_key=ref_key,
                    speaker_gender=speaker_gender,
                    instruct=instruct,
                    target_duration_sec=(target_dur if target_dur >= 0.45 else None),
                    emotion_prompt=(clean_emo or None),
                    emotion_alpha=safe_emo_alpha,
                    defer_time_stretch=defer_stretch,
                )
            trimmed = trim_silence(raw_wave, sr)
            if trimmed.size == 0:
                return None

            applied_speed = 1.0 if defer_stretch else base_speed
            active_dur = trimmed.size / float(sr)
            raw_active_dur = (active_dur / max(0.5, base_speed)) if defer_stretch else active_dur
            isochronous_applied = supports_dur_ctrl and target_dur >= 0.45
            speed_prof = get_engine_speed_profile(
                clean_engine,
                base_speed=base_speed,
                isochronous_mode=iso_enabled,
                supports_native_speed=has_native_speed,
            )

            speech_target = min(target_dur, slot_cap) if slot_cap >= 0.45 else target_dur
            single_pass = clean_engine == "supertonic" and not has_native_speed and not supports_dur_ctrl
            max_eff_speed = 1.58 if has_native_speed else min(1.58, max(1.48, base_speed * 1.45))
            if defer_stretch:
                # Use some trailing silence only when matching the speech span would rush the delivery.
                fit_target = speech_target
                if iso_enabled and slot_cap > speech_target:
                    natural_target = active_dur / (base_speed * 1.06)
                    fit_target = min(slot_cap, max(speech_target, natural_target))
                # 어댑터 내부 WSOLA를 생략한 1.0x 원음에 대해 내부 휴지 선제 압축 + 단일 WSOLA를 1회만 적용
                max_cut = 0.0
                if iso_enabled and (active_dur / base_speed) > fit_target * 1.03:
                    max_cut = max(max_cut, (active_dur / base_speed) - fit_target)
                if slot_cap >= 0.45 and (active_dur / base_speed) > slot_cap * 1.02:
                    max_cut = max(max_cut, (active_dur / base_speed) - slot_cap)
                if max_cut > 0.02:
                    pause_kwargs = (
                        {"min_silence_sec": 0.065, "keep_silence_sec": 0.024, "rms_thresh": 0.008}
                        if max_cut > 0.10
                        else {}
                    )
                    compacted = compact_internal_pauses(
                        trimmed, sr, max_reduction_sec=max_cut * base_speed, **pause_kwargs
                    )
                    if compacted.size > 0 and compacted.size < trimmed.size:
                        trimmed = compacted
                        active_dur = trimmed.size / float(sr)

                desired_speed = base_speed
                if iso_enabled:
                    base_duration = active_dur / base_speed
                    ratio_base = base_duration / fit_target
                    if ratio_base > 1.03:
                        desired_speed = min(base_speed * speed_prof["wsola_stretch_cap"], active_dur / fit_target)
                        isochronous_applied = True
                    elif base_duration < speech_target * 0.94 and base_duration >= 0.70:
                        # Keep short reactions crisp and lengthen eligible speech without silence padding.
                        desired_speed = max(0.75, 0.88 * base_speed, active_dur / speech_target)
                        isochronous_applied = True
                desired_speed = min(desired_speed, speed_prof["effective_speed_cap"])
                if slot_cap >= 0.45 and (active_dur / max(0.5, desired_speed)) > slot_cap * 1.02:
                    desired_speed = min(max_eff_speed, (active_dur / slot_cap) * 1.03)
                if abs(desired_speed - 1.0) >= 0.015:
                    adjusted = wsola_time_stretch(trimmed, sr, desired_speed)
                    if adjusted.size:
                        trimmed = adjusted
                        active_dur = trimmed.size / float(sr)
                        applied_speed = desired_speed
            elif single_pass:
                # 목표 길이와 최종 슬롯 제한을 한 번에 적용하여 같은 파형의 재보정을 피한다.
                need_cut = 0.0
                if iso_enabled and active_dur > speech_target * 1.03:
                    need_cut = max(need_cut, active_dur - speech_target)
                if slot_cap >= 0.45 and active_dur > slot_cap * 1.02:
                    need_cut = max(need_cut, active_dur - slot_cap)
                if need_cut > 0.02:
                    pause_kwargs = (
                        {"min_silence_sec": 0.065, "keep_silence_sec": 0.024, "rms_thresh": 0.008}
                        if need_cut > 0.10
                        else {}
                    )
                    compacted = compact_internal_pauses(
                        trimmed, sr, max_reduction_sec=need_cut, **pause_kwargs
                    )
                    if compacted.size > 0 and compacted.size < trimmed.size:
                        trimmed = compacted
                        active_dur = trimmed.size / float(sr)
                stretch = 1.0
                if iso_enabled:
                    ratio = active_dur / speech_target
                    if ratio > 1.03:
                        stretch = min(speed_prof["wsola_stretch_cap"], ratio)
                    elif ratio < 0.72 and active_dur >= 0.80:
                        stretch = max(0.86, active_dur / target_dur)
                align_to_target = stretch != 1.0
                stretch = min(stretch, speed_prof["effective_speed_cap"] / base_speed)
                if slot_cap >= 0.45 and active_dur / stretch > slot_cap * 1.02:
                    # 다음 발화 앞에서 잘리지 않도록 기존의 짧은 슬롯 보정 여유를 유지한다.
                    stretch = min(max_eff_speed / base_speed, (active_dur / slot_cap) * 1.03)
                if abs(stretch - 1.0) >= 0.015:
                    adjusted = wsola_time_stretch(trimmed, sr, stretch)
                    if adjusted.size:
                        trimmed = adjusted
                        active_dur = trimmed.size / float(sr)
                        applied_speed = base_speed * stretch
                        isochronous_applied = align_to_target

            # 범용 등시성(Isochronous) 발화 길이 예산 맞춤:
            # IndexTTS 2 네이티브 길이 제어를 미지원하는 엔진에서도 target_duration_sec 기준으로
            # 자연 범위(0.86x ~ 1.42x) 내 피치 보존 WSOLA 정렬 수행
            if not defer_stretch and not single_pass and iso_enabled and not isochronous_applied:
                if active_dur > target_dur * 1.03:
                    compacted = compact_internal_pauses(trimmed, sr, max_reduction_sec=active_dur - target_dur)
                    if compacted.size > 0 and compacted.size < trimmed.size:
                        trimmed = compacted
                        active_dur = trimmed.size / float(sr)
                ratio = active_dur / target_dur
                if ratio > 1.03:
                    stretch = min(1.42, ratio)
                    stretched = wsola_time_stretch(trimmed, sr, stretch)
                    if stretched.size > 0:
                        trimmed = stretched
                        active_dur = trimmed.size / float(sr)
                        applied_speed = min(1.78, base_speed * stretch)
                        isochronous_applied = True
                elif ratio < 0.72 and active_dur >= 0.80:
                    stretch = max(0.86, ratio)
                    stretched = wsola_time_stretch(trimmed, sr, stretch)
                    if stretched.size > 0:
                        trimmed = stretched
                        active_dur = trimmed.size / float(sr)
                        applied_speed = max(0.70, base_speed * stretch)
                        isochronous_applied = True

            # 자막 허용 시간(slot_cap)보다 음성이 길면 음높이를 유지한 채 휴지 압축·WSOLA로 맞추어 브라우저 고피치 가속 최소화
            if (not defer_stretch and not single_pass and slot_cap >= 0.45
                    and active_dur > slot_cap * 1.02 and applied_speed < max_eff_speed - 0.04):
                if not has_native_speed:
                    compacted = compact_internal_pauses(trimmed, sr, max_reduction_sec=active_dur - slot_cap)
                    if compacted.size > 0 and compacted.size < trimmed.size:
                        trimmed = compacted
                        active_dur = trimmed.size / float(sr)
                if active_dur > slot_cap * 1.02:
                    target_speed = min(max_eff_speed, applied_speed * (active_dur / slot_cap) * 1.03)
                    if target_speed - applied_speed >= 0.05:
                        if has_native_speed and not isochronous_applied:
                            raw2, sr2 = self._invoke_synth(
                                engine,
                                clean_text,
                                voice_id=clean_voice,
                                lang=clean_lang,
                                speed=target_speed,
                                steps=safe_steps,
                                ref_audio_path=ref_audio_path,
                                ref_text=ref_text,
                                ref_cache_key=ref_key,
                                speaker_gender=speaker_gender,
                                instruct=instruct,
                            )
                            trimmed2 = trim_silence(raw2, sr2)
                            if trimmed2.size > 0:
                                trimmed = trimmed2
                                sr = sr2
                                active_dur = trimmed.size / float(sr)
                                applied_speed = target_speed
                        else:
                            rel_factor = target_speed / max(0.5, applied_speed)
                            stretched = wsola_time_stretch(trimmed, sr, rel_factor)
                            if stretched.size > 0:
                                trimmed = stretched
                                active_dur = trimmed.size / float(sr)
                                applied_speed = target_speed

            if (abs(safe_pitch_st) >= 0.15 or abs(safe_gain_db) >= 0.25) and trimmed.size >= 256:
                trimmed = apply_prosody_contour(
                    trimmed,
                    sr,
                    pitch_shift_st=safe_pitch_st,
                    gain_db=safe_gain_db,
                )

            wav_bytes = encode_wav_pcm16(trimmed, sr)
            synth_elapsed_ms = max(0.0, (time.perf_counter() - t_synth_start) * 1000.0)
            result = TtsClipResult(
                wav_bytes=wav_bytes,
                duration_sec=round(float(active_dur), 3),
                applied_speed=round(float(applied_speed), 2),
                sample_rate=int(sr),
                cached=False,
                isochronous_applied=isochronous_applied,
                raw_duration_sec=round(float(raw_active_dur), 3),
                synth_elapsed_ms=round(float(synth_elapsed_ms), 1),
                effective_speed_cap=float(speed_prof["effective_speed_cap"]),
            )
            self._cache_put(cache_key, result)
            return result
