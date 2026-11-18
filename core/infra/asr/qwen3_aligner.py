"""Qwen3-ForcedAligner 선택적 단어 타임스탬프 정렬기 어댑터.

`transformers 5.22+`에 내장된 `Qwen3ASRForTokenClassification` 및
`Qwen3ASRProcessor.prepare_forced_aligner_inputs` / `decode_forced_alignment`를
사용하여 Qwen3-ASR 추론 결과에 정밀한 단어별 타임스탬프를 부여합니다.
모델 가중치가 로컬에 설치되어 있지 않으면 자동 다운로드를 강제하지 않고 `None`을
반환해 상위 모듈이 에너지·구두점 기반 정렬(`vad_segmenter`)로 폴백하게 합니다.
"""

from __future__ import annotations

import os
from typing import Any, Optional

import numpy as np

from core.domain.models import AsrWord
from core.logger import get_logger
from core.runtime_env import release_cuda_memory, select_device


logger = get_logger("substream.asr.qwen3_aligner")

DEFAULT_QWEN_ALIGNER_REPO = "Qwen/Qwen3-ForcedAligner-0.6B"

_LANGUAGE_NAME_HINTS: dict[str, str] = {
    "ja": "Japanese",
    "en": "English",
    "ko": "Korean",
    "zh": "Chinese",
    "yue": "Cantonese",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
}


class Qwen3ForcedAligner:
    """`Qwen3ASRForTokenClassification` 기반 선택적 강제 정렬기 래퍼."""

    def __init__(
        self,
        model_id: Optional[str] = None,
        *,
        device: str = "auto",
        allow_download: Optional[bool] = None,
    ) -> None:
        self._model_id = model_id or os.environ.get("SUBSTREAM_QWEN_ALIGNER_MODEL", DEFAULT_QWEN_ALIGNER_REPO)
        self._device_pref = device
        self._allow_download = (
            os.environ.get("SUBSTREAM_ENABLE_QWEN_ALIGNER", "").strip() in {"1", "true", "yes"}
            if allow_download is None
            else bool(allow_download)
        )
        self._model: Any = None
        self._processor: Any = None
        self._loaded_device: str = "cpu"
        self._unavailable_reason: Optional[str] = None
        self._warned_once: bool = False

    def is_available(self) -> bool:
        """강제 정렬 모델 클래스와 가중치를 사용할 수 있는지 확인합니다."""
        if self._model is not None and self._processor is not None:
            return True
        if self._unavailable_reason is not None:
            return False
        return self._ensure_loaded()

    def _ensure_loaded(self) -> bool:
        if self._model is not None and self._processor is not None:
            return True
        if self._unavailable_reason is not None:
            return False

        try:
            import torch
            from transformers import Qwen3ASRForTokenClassification, Qwen3ASRProcessor
        except Exception as exc:
            self._unavailable_reason = f"transformers Qwen3ForcedAligner 클래스 미지원: {exc}"
            return False

        resolved_source = self._model_id
        if not self._allow_download:
            # 실시간 스트리밍 중 예상치 못한 1.2GB 모델 다운로드로 지연되지 않도록 캐시만 우선 확인
            try:
                from huggingface_hub import snapshot_download

                resolved_source = snapshot_download(self._model_id, local_files_only=True)
            except Exception as exc:
                self._unavailable_reason = f"로컬 캐시에 {self._model_id} 없음: {exc}"
                if not self._warned_once:
                    self._warned_once = True
                    logger.info(
                        "Qwen3-ForcedAligner(%s)가 로컬에 없어 에너지·구두점 정렬 모드로 동작합니다.",
                        self._model_id,
                    )
                return False

        try:
            dev = select_device(self._device_pref)
            dtype = torch.float16 if dev == "cuda" else torch.float32
            processor = Qwen3ASRProcessor.from_pretrained(resolved_source)
            model = Qwen3ASRForTokenClassification.from_pretrained(
                resolved_source,
                dtype=dtype,
                low_cpu_mem_usage=True,
            )
            if dev == "cuda":
                model = model.to("cuda")
            model.eval()
            self._processor = processor
            self._model = model
            self._loaded_device = dev
            logger.info("Qwen3-ForcedAligner 로드 완료: %s (device=%s)", self._model_id, dev)
            return True
        except Exception as exc:
            self._unavailable_reason = f"Qwen3-ForcedAligner 로드 실패: {exc}"
            logger.warning("Qwen3-ForcedAligner 초기화 실패(에너지 정렬 폴백): %s", exc)
            return False

    def align_words(
        self,
        audio_arr: np.ndarray,
        transcript: str,
        *,
        language: Optional[str] = "ja",
        offset_sec: float = 0.0,
    ) -> Optional[list[AsrWord]]:
        """단일 발화 오디오와 텍스트를 강제 정렬하여 전역 시간축(`offset_sec` 포함) 기준 `AsrWord` 목록을 반환합니다."""
        clean_text = (transcript or "").strip()
        if not clean_text or audio_arr is None or len(audio_arr) == 0:
            return None
        if not self._ensure_loaded():
            return None

        import torch

        lang_code = (language or "ja").split("-")[0].strip().lower()
        lang_hint = _LANGUAGE_NAME_HINTS.get(lang_code)
        try:
            inputs, word_lists = self._processor.prepare_forced_aligner_inputs(
                audio=np.asarray(audio_arr, dtype=np.float32),
                transcript=clean_text,
                language=lang_hint,
            )
            if not word_lists or not word_lists[0]:
                return None

            model_inputs: dict[str, Any] = {}
            model_dtype = getattr(self._model, "dtype", torch.float32)
            for key, val in dict(inputs).items():
                if hasattr(val, "to"):
                    if getattr(val, "is_floating_point", lambda: False)():
                        model_inputs[key] = val.to(device=self._loaded_device, dtype=model_dtype)
                    else:
                        model_inputs[key] = val.to(device=self._loaded_device)
                else:
                    model_inputs[key] = val

            with torch.inference_mode():
                outputs = self._model(**model_inputs)

            ts_token_id = int(getattr(self._model.config, "timestamp_token_id", 151705))
            ts_seg_ms = getattr(self._model.config, "timestamp_segment_time", None)
            decoded = self._processor.decode_forced_alignment(
                logits=outputs.logits,
                input_ids=model_inputs["input_ids"],
                word_lists=word_lists,
                timestamp_token_id=ts_token_id,
                timestamp_segment_time=ts_seg_ms,
            )
            if not decoded or not decoded[0]:
                return None

            words: list[AsrWord] = []
            for item in decoded[0]:
                w_text = str(item.get("text", "")).strip()
                if not w_text:
                    continue
                st = float(offset_sec) + max(0.0, float(item.get("start_time", 0.0)))
                ed = float(offset_sec) + max(0.0, float(item.get("end_time", 0.0)))
                if ed <= st:
                    ed = st + 0.05
                words.append(AsrWord(text=w_text, start_sec=round(st, 3), end_sec=round(ed, 3)))
            return words or None
        except Exception as exc:
            logger.warning("Qwen3-ForcedAligner 추론 실패(폴백): %s", exc)
            return None

    def unload(self) -> None:
        """로드된 강제 정렬 모델과 VRAM을 안전 해제합니다."""
        if self._model is not None or self._processor is not None:
            self._model = None
            self._processor = None
            release_cuda_memory()
