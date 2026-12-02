"""Supertonic-3 (ONNX Runtime CPU) 실시간 다국어 TTS 어댑터.

RTX 4080 VRAM(Whisper Large-v3 + Gemma-3 점유 중)을 전혀 소모하지 않고
CPU ONNX 런타임만으로 한국어·영어·일본어 등 31개 언어를 초고속(RTF ~0.12) 합성합니다.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Optional

import numpy as np

from core.domain.interfaces import TtsEngineInterface
from core.infra.tts.time_stretch import wsola_time_stretch
from core.logger import get_logger


logger = get_logger("substream.tts.supertonic")

_SUPERTONIC_VOICES: list[dict[str, str]] = [
    {"id": "F1", "label": "여성 F1 (차분한 톤)", "gender": "female"},
    {"id": "F2", "label": "여성 F2 (또렷한 톤)", "gender": "female"},
    {"id": "F3", "label": "여성 F3 (부드러운 톤)", "gender": "female"},
    {"id": "F4", "label": "여성 F4 (밝은 톤)", "gender": "female"},
    {"id": "F5", "label": "여성 F5 (활기찬 톤)", "gender": "female"},
    {"id": "M1", "label": "남성 M1 (차분한 톤)", "gender": "male"},
    {"id": "M2", "label": "남성 M2 (또렷한 톤)", "gender": "male"},
    {"id": "M3", "label": "남성 M3 (부드러운 톤)", "gender": "male"},
    {"id": "M4", "label": "남성 M4 (중저음 톤)", "gender": "male"},
    {"id": "M5", "label": "남성 M5 (묵직한 톤)", "gender": "male"},
]


def has_supertonic_weights(model_dir: Optional[Path]) -> bool:
    """Supertonic-3 ONNX 가중치 및 설정 파일이 로컬에 실제로 존재하는지 확인합니다."""
    if model_dir is None or not model_dir.is_dir():
        return False
    onnx_dir = model_dir / "onnx"
    has_onnx = onnx_dir.is_dir() and any(onnx_dir.glob("*.onnx"))
    if has_onnx:
        return True
    return any(model_dir.glob("*.onnx")) and (
        (model_dir / "tts.json").is_file() or (model_dir / "config.json").is_file()
    )


class SupertonicTtsAdapter(TtsEngineInterface):
    """Supertone Supertonic-3 ONNX Runtime 기반 로컬 TTS 어댑터."""

    engine_id: str = "supertonic"
    # Supertonic ONNX Duration Predictor에 speed > 1.0 전달 시 끝음절 잠재 프레임이 잘리는 현상 방지용:
    # 1.0x 원음으로 완전 합성 후 피치 보존 WSOLA로 배속 조절(후속 슬롯 보정도 재합성 없이 즉시 처리)
    supports_native_speed: bool = False

    def __init__(
        self,
        *,
        model_name: str = "supertonic-3",
        model_dir: Optional[Path] = None,
        auto_download: bool = True,
        intra_op_num_threads: Optional[int] = None,
    ) -> None:
        self._model_name = model_name
        self._model_dir = model_dir
        self._auto_download = auto_download
        cpu_cnt = os.cpu_count() or 4
        # 다중 코어(8스레드+)에서는 2-슬롯 동시 추론으로 프리페치 처리량을 높이고 단일 문장도 6스레드 수준 속도 유지
        self._max_concurrent = 2 if cpu_cnt >= 8 else 1
        self._intra_threads = (
            max(1, int(intra_op_num_threads))
            if intra_op_num_threads is not None
            else max(2, min(6, cpu_cnt // 2))
        )
        self._lock = threading.Lock()
        self._synth_sem = threading.Semaphore(self._max_concurrent)
        self._tts: Any = None
        self._style_cache: dict[str, Any] = {}
        self._sample_rate = 44100

    @property
    def is_loaded(self) -> bool:
        return self._tts is not None

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    def _ensure_loaded(self) -> Any:
        if self._tts is not None:
            return self._tts
        with self._lock:
            if self._tts is not None:
                return self._tts
            from supertonic import TTS

            if not self._auto_download and self._model_dir is not None and not has_supertonic_weights(self._model_dir):
                raise FileNotFoundError(
                    f"Supertonic-3 ONNX 가중치가 없습니다: {self._model_dir}"
                )
            if self._model_dir is not None and self._auto_download:
                self._model_dir.mkdir(parents=True, exist_ok=True)
            logger.info(
                "Supertonic-3 ONNX 모델 로드 중 (dir=%s, threads=%d)...",
                self._model_dir,
                self._intra_threads,
            )
            tts = TTS(
                model=self._model_name,
                model_dir=self._model_dir,
                auto_download=self._auto_download,
                intra_op_num_threads=self._intra_threads,
            )
            self._sample_rate = int(getattr(tts, "sample_rate", 44100) or 44100)
            self._tts = tts
            self._style_cache.clear()
            logger.info("Supertonic-3 로드 완료 (sample_rate=%dHz)", self._sample_rate)
            return self._tts

    def _get_voice_style(self, voice_id: str) -> Any:
        tts = self._ensure_loaded()
        clean_id = str(voice_id or "F2").strip().upper()
        available = list(getattr(tts, "voice_style_names", []) or [])
        if available and clean_id not in available:
            if "F2" in available:
                clean_id = "F2"
            elif "F1" in available:
                clean_id = "F1"
            else:
                clean_id = available[0]
        cached = self._style_cache.get(clean_id)
        if cached is not None:
            return cached
        style = tts.get_voice_style(clean_id)
        self._style_cache[clean_id] = style
        return style

    def list_voices(self) -> list[dict[str, str]]:
        return [dict(item) for item in _SUPERTONIC_VOICES]

    def warmup(self) -> dict[str, Any]:
        tts = self._ensure_loaded()
        self._get_voice_style("F2")
        return {
            "engine": self.engine_id,
            "loaded": True,
            "sample_rate": int(getattr(tts, "sample_rate", 44100)),
            "voices": self.list_voices(),
        }

    def predict_korean_duration(self, text: str, *, voice_id: str, speed: float) -> float | None:
        """Predict audible length at the requested speed without generating a waveform."""
        from supertonic.config import DEFAULT_MAX_CHUNK_LENGTH_KO
        from supertonic.utils import chunk_text

        clean_len = len("".join(text.split()))
        if clean_len <= 0:
            return None
        tts = self._ensure_loaded()
        with self._lock:
            style = self._get_voice_style(voice_id)
        chunks = chunk_text(text, DEFAULT_MAX_CHUNK_LENGTH_KO)
        if not chunks:
            return None
        duration = 0.0
        with self._synth_sem:
            for chunk in chunks:
                ids, mask = tts.model.text_processor([chunk], "ko")
                values, *_ = tts.model.dp_ort.run(
                    None, {"text_ids": ids, "text_mask": mask, "style_dp": style.dp},
                )
                duration += float(np.asarray(values).reshape(-1)[0])
        # Raw dp_ort output hits a ~1.34s floor on ultra-short Korean lines (<=6 chars) and pads
        # ~0.82s silence on short lines (7-12 chars) up to ~1.14s on full sentences (>=15 chars).
        safe_speed = max(0.75, min(1.55, float(speed)))
        gap = max(0, len(chunks) - 1) * 0.12 * min(1.0, safe_speed)
        if len(chunks) == 1 and clean_len <= 6:
            base_dur = 0.24 + 0.072 * clean_len + 0.30 * max(0.0, duration - 1.38)
        else:
            trim_offset = 0.82 + 0.32 * min(1.0, max(0.0, (duration - 2.3) / 1.0))
            base_dur = duration + gap - trim_offset
        corrected = base_dur / safe_speed
        return max(0.32, corrected) if np.isfinite(corrected) else None

    def synthesize_waveform(
        self,
        text: str,
        *,
        voice_id: str = "F1",
        lang: str = "ko",
        speed: float = 1.05,
        steps: int = 5,
        defer_time_stretch: bool = False,
    ) -> tuple[np.ndarray, int]:
        tts = self._ensure_loaded()
        norm_lang = (lang or "ko").strip().lower()[:2] or "na"
        if norm_lang not in {"ko", "en", "ja", "zh", "es", "fr", "de", "it", "pt", "ru", "vi", "id", "hi", "ar", "na"}:
            norm_lang = "na"
        safe_speed = max(0.7, min(1.6, float(speed)))
        safe_steps = max(2, min(12, int(steps)))
        raw_str = str(text or "")
        clean_len = len("".join(raw_str.split()))
        # 초단문(<=7자 또는 쉼표/느낌표 포함 <=10자, 예: "닥쳐, 포터.")은 ONNX Duration Predictor가 끝단어를 뭉개지 않도록 0.86x·6스텝+로 충분히 생성 후 WSOLA 복원
        is_ultra_short = clean_len <= 7 or (clean_len <= 10 and ("," in raw_str or "!" in raw_str))
        onnx_speed = min(safe_speed, 0.86) if is_ultra_short else (1.0 if (safe_speed > 1.0 or defer_time_stretch) else safe_speed)
        eff_steps = max(safe_steps, 6) if is_ultra_short else safe_steps

        with self._lock:
            style = self._get_voice_style(voice_id)
        with self._synth_sem:
            wav, _ = tts.synthesize(
                text,
                voice_style=style,
                total_steps=eff_steps,
                speed=onnx_speed,
                silence_duration=0.12,
                lang=norm_lang,
            )
        mono = np.asarray(wav, dtype=np.float32).reshape(-1)
        target_rate = 1.0 if defer_time_stretch else safe_speed
        stretch_ratio = target_rate / max(0.5, onnx_speed)
        if abs(stretch_ratio - 1.0) > 0.015:
            mono = wsola_time_stretch(mono, self._sample_rate, stretch_ratio)
        return mono, self._sample_rate

    def unload(self) -> None:
        with self._lock:
            self._style_cache.clear()
            self._tts = None
