"""Microsoft Edge-TTS 클라우드 신경망 음성 합성 및 Supertonic-3 자동 폴백 어댑터.

로컬 GPU VRAM을 전혀 점유하지 않고 고음질 신경망 한국어·다국어 음성을 합성하며,
오프라인 상태나 네트워크 타임아웃 시 지정된 로컬 폴백 엔진(Supertonic-3)으로 자동 전환합니다.
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import threading
from typing import Any, Callable, Optional

import av
import numpy as np

from core.domain.interfaces import TtsEngineInterface
from core.logger import get_logger


logger = get_logger("substream.tts.edge")

_EDGE_VOICES: list[dict[str, str]] = [
    {"id": "ko-KR-SunHiNeural", "label": "여성 선희 (선명·자연스러움)", "gender": "female"},
    {"id": "ko-KR-InJoonNeural", "label": "남성 인준 (차분·아나운서)", "gender": "male"},
    {
        "id": "ko-KR-HyunsuMultilingualNeural",
        "label": "남성 현수 (부드러움·다국어)",
        "gender": "male",
    },
]

_EDGE_VOICE_BY_LOWER: dict[str, dict[str, str]] = {
    v["id"].lower(): v for v in _EDGE_VOICES
}

_EDGE_MALE_IDS = {
    "ko-kr-injoonneural",
    "ko-kr-hyunsumultilingualneural",
    "en-us-guyneural",
    "ja-jp-keitaneural",
    "zh-cn-yunxineural",
}

_LANG_DEFAULT_VOICES: dict[str, dict[str, str]] = {
    "ko": {"female": "ko-KR-SunHiNeural", "male": "ko-KR-InJoonNeural"},
    "en": {"female": "en-US-JennyNeural", "male": "en-US-GuyNeural"},
    "ja": {"female": "ja-JP-NanamiNeural", "male": "ja-JP-KeitaNeural"},
    "zh": {"female": "zh-CN-XiaoxiaoNeural", "male": "zh-CN-YunxiNeural"},
    "es": {"female": "es-ES-ElviraNeural", "male": "es-ES-AlvaroNeural"},
    "fr": {"female": "fr-FR-DeniseNeural", "male": "fr-FR-HenriNeural"},
    "de": {"female": "de-DE-KatjaNeural", "male": "de-DE-ConradNeural"},
    "it": {"female": "it-IT-ElsaNeural", "male": "it-IT-DiegoNeural"},
    "pt": {"female": "pt-BR-FranciscaNeural", "male": "pt-BR-AntonioNeural"},
    "ru": {"female": "ru-RU-SvetlanaNeural", "male": "ru-RU-DmitryNeural"},
    "vi": {"female": "vi-VN-HoaiMyNeural", "male": "vi-VN-NamMinhNeural"},
    "id": {"female": "id-ID-GadisNeural", "male": "id-ID-ArdiNeural"},
    "hi": {"female": "hi-IN-SwaraNeural", "male": "hi-IN-MadhurNeural"},
    "ar": {"female": "ar-SA-ZariyahNeural", "male": "ar-SA-HamedNeural"},
}


def is_edge_tts_available() -> bool:
    """현재 파이썬 환경에 edge-tts 패키지가 설치되어 있는지 반환합니다."""
    return importlib.util.find_spec("edge_tts") is not None


def _run_coro_sync(coro: Any) -> Any:
    """현재 스레드에 실행 중인 이벤트 루프가 있어도 안전하게 코루틴을 동기 실행합니다."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    box: dict[str, Any] = {}

    def _runner() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # pragma: no cover - 스레드 예외 전달
            box["error"] = exc

    th = threading.Thread(target=_runner, daemon=True)
    th.start()
    th.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _decode_mp3_bytes(mp3_bytes: bytes, target_sr: int = 24000) -> np.ndarray:
    """Edge-TTS MP3 바이트 스트림을 모노 float32 PCM 파형으로 디코딩합니다."""
    if not mp3_bytes:
        return np.zeros(0, dtype=np.float32)

    resampler = av.AudioResampler(format="flt", layout="mono", rate=target_sr)
    chunks: list[np.ndarray] = []
    with av.open(io.BytesIO(mp3_bytes), format="mp3") as container:
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                arr = resampled.to_ndarray()
                chunks.append(np.asarray(arr, dtype=np.float32).reshape(-1))
        for resampled in resampler.resample(None):
            arr = resampled.to_ndarray()
            chunks.append(np.asarray(arr, dtype=np.float32).reshape(-1))

    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)


class EdgeTtsAdapter(TtsEngineInterface):
    """Edge-TTS WebSocket 스트리밍 합성 및 자동 폴백 어댑터."""

    engine_id: str = "edge_tts"
    # 첫 합성 시 Edge 네이티브 rate를 사용하고, 슬롯 길이에 맞춘 후속 배속은 WSOLA로 5ms 내 처리해 중복 네트워크 호출을 방지합니다.
    supports_native_speed: bool = False

    def __init__(
        self,
        *,
        default_voice: str = "ko-KR-SunHiNeural",
        timeout_sec: float = 6.0,
        sample_rate: int = 24000,
        fallback_engine_factory: Optional[Callable[[], TtsEngineInterface]] = None,
        fallback_engine_name: str = "supertonic",
    ) -> None:
        self._default_voice = str(default_voice or "ko-KR-SunHiNeural").strip()
        self._timeout_sec = max(1.5, float(timeout_sec))
        self._sample_rate = max(16000, int(sample_rate))
        self._fallback_engine_factory = fallback_engine_factory
        self._fallback_name = str(fallback_engine_name or "supertonic").strip()
        self._ready = False
        self._lock = threading.Lock()

    @property
    def is_loaded(self) -> bool:
        return self._ready

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    def list_voices(self) -> list[dict[str, str]]:
        return [dict(item) for item in _EDGE_VOICES]

    def warmup(self) -> dict[str, Any]:
        with self._lock:
            if not is_edge_tts_available():
                raise RuntimeError("edge-tts 패키지가 설치되어 있지 않습니다.")
            self._ready = True
        return {
            "engine": self.engine_id,
            "loaded": True,
            "sample_rate": self._sample_rate,
            "voices": self.list_voices(),
            "fallback": self._fallback_name,
        }

    def _infer_gender(self, voice_id: str, speaker_gender: str) -> str:
        low_gender = str(speaker_gender or "").strip().lower()
        if low_gender in ("male", "female"):
            return low_gender
        clean = str(voice_id or "").strip()
        low_voice = clean.lower()
        if low_voice in _EDGE_VOICE_BY_LOWER:
            return _EDGE_VOICE_BY_LOWER[low_voice]["gender"]
        if low_voice in _EDGE_MALE_IDS or (len(clean) == 2 and clean.upper().startswith("M")):
            return "male"
        return "female"

    def _resolve_voice(self, voice_id: str, lang: str, speaker_gender: str) -> str:
        norm_lang = (lang or "ko").strip().lower()[:2] or "ko"
        gender = self._infer_gender(voice_id, speaker_gender)
        clean = str(voice_id or "").strip()
        low = clean.lower()

        # 명시적 다국어/비한국어 Edge 음성이 지정된 경우 원형 유지
        if low in _EDGE_VOICE_BY_LOWER:
            canonical = _EDGE_VOICE_BY_LOWER[low]["id"]
            if norm_lang == "ko" or "multilingual" in low:
                return canonical
        elif "-" in clean and low.endswith("neural"):
            return clean

        lang_pair = _LANG_DEFAULT_VOICES.get(norm_lang)
        if lang_pair is not None:
            return lang_pair.get(gender, lang_pair["female"])
        return self._default_voice if norm_lang == "ko" else _LANG_DEFAULT_VOICES["en"][gender]

    @staticmethod
    def _format_rate(speed: float) -> str:
        safe_speed = max(0.7, min(1.6, float(speed)))
        pct = int(round((safe_speed - 1.0) * 100.0))
        return f"{pct:+d}%"

    async def _synthesize_edge_async(self, text: str, voice: str, rate_str: str) -> bytes:
        import edge_tts

        comm = edge_tts.Communicate(text=text, voice=voice, rate=rate_str)
        buf = bytearray()

        async def _collect() -> bytes:
            async for msg in comm.stream():
                if msg.get("type") == "audio":
                    data = msg.get("data")
                    if data:
                        buf.extend(data)
            return bytes(buf)

        return await asyncio.wait_for(_collect(), timeout=self._timeout_sec)

    def _synthesize_via_edge(self, text: str, voice: str, rate_str: str) -> np.ndarray:
        mp3_bytes = _run_coro_sync(self._synthesize_edge_async(text, voice, rate_str))
        pcm = _decode_mp3_bytes(mp3_bytes, target_sr=self._sample_rate)
        if pcm.size == 0:
            raise RuntimeError("Edge-TTS 응답에서 유효한 오디오 프레임을 디코딩하지 못했습니다.")
        return pcm

    def _synthesize_via_fallback(
        self,
        text: str,
        *,
        lang: str,
        speed: float,
        steps: int,
        gender: str,
    ) -> tuple[np.ndarray, int]:
        if self._fallback_engine_factory is None:
            raise RuntimeError("Edge-TTS 폴백 엔진이 구성되어 있지 않습니다.")
        fallback = self._fallback_engine_factory()
        if fallback is self:
            raise RuntimeError("Edge-TTS 폴백 엔진이 자기 자신을 가리킵니다.")
        fb_voice = "M3" if gender == "male" else "F1"
        norm_lang = (lang or "ko").strip().lower()[:2] or "ko"
        # supertonic 1.3.x는 zh 코드 지정 시 ValueError가 발생할 수 있어 na 폴백 전달
        fb_lang = "na" if norm_lang == "zh" else norm_lang
        return fallback.synthesize_waveform(
            text,
            voice_id=fb_voice,
            lang=fb_lang,
            speed=speed,
            steps=steps,
        )

    def synthesize_waveform(
        self,
        text: str,
        *,
        voice_id: str = "ko-KR-SunHiNeural",
        lang: str = "ko",
        speed: float = 1.05,
        steps: int = 5,
        speaker_gender: str = "",
    ) -> tuple[Any, int]:
        self._ready = True
        gender = self._infer_gender(voice_id, speaker_gender)
        resolved_voice = self._resolve_voice(voice_id, lang, gender)
        rate_str = self._format_rate(speed)

        try:
            pcm = self._synthesize_via_edge(text, resolved_voice, rate_str)
            return pcm, self._sample_rate
        except Exception as exc:
            if self._fallback_engine_factory is None:
                raise
            logger.warning(
                "Edge-TTS 합성 실패 → %s 자동 폴백 (voice=%s, lang=%s, err=%s)",
                self._fallback_name,
                resolved_voice,
                lang,
                exc,
            )
            return self._synthesize_via_fallback(
                text,
                lang=lang,
                speed=speed,
                steps=steps,
                gender=gender,
            )

    def unload(self) -> None:
        with self._lock:
            self._ready = False
