"""IndexTTS 2 / 2.5 (arXiv:2506.21619, arXiv:2601.03888) 등시성 발화 길이·감정 제어 TTS 어댑터.

핵심 기능:
1. 명시적 발화 길이 제어(Explicit Duration-Token Control): 자막 슬롯의 목표 길이(`target_duration_sec`)를
   IndexTTS 2의 목표 토큰 예산(`duration_tokens`)으로 변환해 원어 발화 길이와 일치하는 등시성 더빙을 생성합니다.
2. 음색-감정 분리 제어(Disentangled Timbre & Emotion Control): 화자 음색 참조(`ref_audio_path`)와
   독립적인 감정 프롬프트(`emotion_prompt`, `emotion_alpha`)를 조합합니다.
3. 로컬 IndexTTS HTTP 서버(`INDEXTTS_API_URL`) 미구동/오류 시 등록된 폴백 엔진(Supertonic)으로 무중단 전환합니다.
"""

from __future__ import annotations

import base64
import io
import json
import threading
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

from core.domain.interfaces import TtsEngineInterface
from core.logger import get_logger

logger = get_logger("substream.tts.indextts2")

DEFAULT_INDEXTTS_MODEL = "IndexTeam/IndexTTS-2.5"
INDEXTTS_TOKEN_RATE_HZ = 50.0  # IndexTTS 2 세만틱 토큰 초당 프레임 비율 근사치

INDEXTTS_VOICES: list[dict[str, str]] = [
    {"id": "auto", "label": "자동 · 원음 클론 + 등시성 제어", "gender": "auto"},
    {"id": "clone", "label": "원음 화자 클론 (음색+감정 분리)", "gender": "auto"},
    {"id": "neutral_f", "label": "여성 내레이터 (차분함)", "gender": "female"},
    {"id": "neutral_m", "label": "남성 내레이터 (차분함)", "gender": "male"},
    {"id": "expressive_f", "label": "여성 드라마/감정 표현", "gender": "female"},
    {"id": "expressive_m", "label": "남성 드라마/감정 표현", "gender": "male"},
]


def compute_duration_token_budget(
    target_duration_sec: Optional[float],
    *,
    token_rate_hz: float = INDEXTTS_TOKEN_RATE_HZ,
    min_tokens: int = 20,
    max_tokens: int = 1500,
) -> Optional[int]:
    """목표 발화 길이(초)를 IndexTTS 2 명시적 길이 제어용 토큰 수로 변환합니다."""
    if target_duration_sec is None or float(target_duration_sec) <= 0.15:
        return None
    raw = int(round(float(target_duration_sec) * float(token_rate_hz)))
    return max(min_tokens, min(max_tokens, raw))


def decode_wav_bytes_to_mono_float32(wav_bytes: bytes) -> tuple[np.ndarray, int]:
    """WAV(PCM16/PCM32) 바이트를 모노 float32 1D numpy 배열과 샘플레이트로 디코딩합니다."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        sr = int(wf.getframerate())
        n_ch = int(wf.getnchannels())
        sw = int(wf.getsampwidth())
        raw = wf.readframes(wf.getnframes())
    if sw == 2:
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        arr = np.frombuffer(raw, dtype=np.uint8).astype(np.float32) / 128.0 - 1.0
    if n_ch > 1:
        arr = arr.reshape(-1, n_ch).mean(axis=1)
    return arr.astype(np.float32, copy=False), sr


class IndexTts2Adapter(TtsEngineInterface):
    """IndexTTS 2 / 2.5 HTTP API 기반 등시성 길이·감정 제어 TTS 어댑터."""

    engine_id = "indextts2"
    supports_native_speed = False
    supports_duration_control = True

    def __init__(
        self,
        *,
        api_url: str = "",
        model_id: str = DEFAULT_INDEXTTS_MODEL,
        timeout_sec: float = 20.0,
        fallback_engine_factory: Optional[Callable[[], TtsEngineInterface]] = None,
        fallback_engine_name: str = "supertonic",
    ) -> None:
        self._api_url = (api_url or "").strip().rstrip("/")
        self._model_id = (model_id or DEFAULT_INDEXTTS_MODEL).strip()
        self._timeout_sec = max(3.0, float(timeout_sec))
        self._fallback_factory = fallback_engine_factory
        self._fallback_name = (fallback_engine_name or "supertonic").strip()
        self._lock = threading.Lock()
        self._sample_rate = 24000
        self._healthy = False

    def is_available(self) -> bool:
        return bool(self._api_url)

    @property
    def is_loaded(self) -> bool:
        return self._healthy

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    def list_voices(self) -> list[dict[str, str]]:
        return [dict(v) for v in INDEXTTS_VOICES]

    def build_request_payload(
        self,
        text: str,
        *,
        voice_id: str = "auto",
        lang: str = "ko",
        speed: float = 1.05,
        target_duration_sec: Optional[float] = None,
        ref_audio_path: Optional[str] = None,
        emotion_prompt: Optional[str] = None,
        emotion_alpha: float = 0.6,
        instruct: Optional[str] = None,
    ) -> dict[str, Any]:
        """IndexTTS 2 / 2.5 API 호출용 구조화 페이로드를 생성합니다."""
        dur_tokens = compute_duration_token_budget(target_duration_sec)
        payload: dict[str, Any] = {
            "model": self._model_id,
            "text": text,
            "voice_id": voice_id or "auto",
            "language": (lang or "ko").strip().lower()[:2],
            "speed": round(float(speed), 3),
            "duration_control": dur_tokens is not None,
        }
        if target_duration_sec is not None and float(target_duration_sec) > 0.15:
            payload["target_duration_sec"] = round(float(target_duration_sec), 3)
            payload["duration_tokens"] = dur_tokens
        eff_emo = (emotion_prompt or instruct or "").strip()
        if eff_emo:
            payload["emotion_prompt"] = eff_emo
            payload["emotion_alpha"] = round(max(0.0, min(1.0, float(emotion_alpha))), 2)
        if ref_audio_path:
            p = Path(ref_audio_path)
            if p.is_file():
                payload["speaker_ref_base64"] = base64.b64encode(p.read_bytes()).decode("ascii")
        return payload

    def _request_wav_bytes(self, payload: dict[str, Any]) -> bytes:
        endpoint = self._api_url if self._api_url.endswith("/synthesize") else f"{self._api_url}/synthesize"
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self._timeout_sec) as resp:
            content_type = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read()
        if "json" in content_type:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
            b64 = obj.get("audio_base64") or obj.get("wav_base64") or ""
            if not b64:
                raise RuntimeError("IndexTTS 응답 JSON에 오디오 데이터가 없습니다.")
            return base64.b64decode(b64)
        return raw

    def _synthesize_fallback(
        self,
        text: str,
        *,
        voice_id: str,
        lang: str,
        speed: float,
        steps: int,
        speaker_gender: str = "",
    ) -> tuple[np.ndarray, int]:
        if self._fallback_factory is None:
            raise RuntimeError(
                "IndexTTS 2 서버(`INDEXTTS_API_URL`)가 설정되지 않았고 폴백 엔진도 없습니다."
            )
        fb = self._fallback_factory()
        fb_voice = "M1" if (str(speaker_gender).lower() == "male" or "m" in str(voice_id).lower()) else "F1"
        return fb.synthesize_waveform(
            text,
            voice_id=fb_voice,
            lang=lang,
            speed=speed,
            steps=steps,
        )

    def synthesize_waveform(
        self,
        text: str,
        *,
        voice_id: str = "auto",
        lang: str = "ko",
        speed: float = 1.05,
        steps: int = 5,
        target_duration_sec: Optional[float] = None,
        ref_audio_path: Optional[str] = None,
        emotion_prompt: Optional[str] = None,
        emotion_alpha: float = 0.6,
        speaker_gender: str = "",
        instruct: Optional[str] = None,
        **_extra: Any,
    ) -> tuple[np.ndarray, int]:
        if not self.is_available():
            logger.debug("INDEXTTS_API_URL 미설정 — %s 폴백으로 합성합니다.", self._fallback_name)
            return self._synthesize_fallback(
                text,
                voice_id=voice_id,
                lang=lang,
                speed=speed,
                steps=steps,
                speaker_gender=speaker_gender,
            )

        payload = self.build_request_payload(
            text,
            voice_id=voice_id,
            lang=lang,
            speed=speed,
            target_duration_sec=target_duration_sec,
            ref_audio_path=ref_audio_path,
            emotion_prompt=emotion_prompt,
            emotion_alpha=emotion_alpha,
            instruct=instruct,
        )
        try:
            wav_bytes = self._request_wav_bytes(payload)
            samples, sr = decode_wav_bytes_to_mono_float32(wav_bytes)
            with self._lock:
                self._sample_rate = sr
                self._healthy = True
            return samples, sr
        except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError, wave.Error) as exc:
            logger.warning("IndexTTS 2 합성 실패 — %s 폴백으로 전환합니다: %s", self._fallback_name, exc)
            with self._lock:
                self._healthy = False
            return self._synthesize_fallback(
                text,
                voice_id=voice_id,
                lang=lang,
                speed=speed,
                steps=steps,
                speaker_gender=speaker_gender,
            )

    def warmup(self) -> dict[str, Any]:
        return {
            "engine": self.engine_id,
            "loaded": self._healthy,
            "available": self.is_available(),
            "sample_rate": self._sample_rate,
            "duration_control": True,
        }
