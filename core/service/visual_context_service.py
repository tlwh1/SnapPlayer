"""영상 키프레임 화면 텍스트(OCR/VLM) 맥락 추출 및 세션 핫워드·용어집 연동 서비스."""

from __future__ import annotations

from collections import OrderedDict
import threading
from pathlib import Path
from typing import Optional

from core.domain.models import VisualContextSnapshot
from core.infra.subtitle.visual_context import (
    DEFAULT_VLM_MODEL,
    RapidOcrVisualContextExtractor,
    VlmVisualContextExtractor,
)
from core.logger import get_logger

logger = get_logger("substream.service.visual_context")


class VisualContextService:
    """키프레임 OCR/VLM 맥락 추출 결과를 미디어별로 캐싱·관리하는 중앙 서비스."""

    def __init__(
        self,
        *,
        default_backend: str = "auto",
        max_frames: int = 6,
        vlm_base_url: str = "",
        vlm_model: str = DEFAULT_VLM_MODEL,
        vlm_api_key: str = "",
        vlm_timeout_sec: float = 30.0,
        cache_capacity: int = 64,
    ) -> None:
        self._default_backend = (default_backend or "auto").strip().lower()
        self._default_max_frames = max(1, min(16, int(max_frames)))
        self._ocr_extractor = RapidOcrVisualContextExtractor()
        self._vlm_extractor = VlmVisualContextExtractor(
            base_url=vlm_base_url,
            model=vlm_model,
            api_key=vlm_api_key,
            timeout_sec=vlm_timeout_sec,
            fallback_ocr=self._ocr_extractor,
        )
        self._cache_capacity = max(8, int(cache_capacity))
        self._cache: OrderedDict[str, VisualContextSnapshot] = OrderedDict()
        self._lock = threading.RLock()

    def available_backends(self) -> list[dict[str, object]]:
        return [
            {
                "id": "vlm",
                "available": self._vlm_extractor.is_vlm_configured(),
                "description": "Qwen3-VL / Qwen2.5-VL / InternVL OpenAI-호환 멀티모달 VLM",
            },
            {
                "id": "rapidocr",
                "available": self._ocr_extractor.is_available(),
                "description": "RapidOCR ONNX 무VRAM CPU 슬라이드/코드 화면 텍스트 추출",
            },
        ]

    def _resolve_extractor(self, backend: Optional[str]):
        mode = (backend or self._default_backend or "auto").strip().lower()
        if mode == "rapidocr":
            return self._ocr_extractor
        if mode == "vlm":
            return self._vlm_extractor
        # auto: VLM 엔드포인트가 명시적으로 설정돼 있으면 VLM(실패 시 RapidOCR 폴백), 아니면 무VRAM RapidOCR
        if self._vlm_extractor.is_vlm_configured():
            return self._vlm_extractor
        return self._ocr_extractor

    def extract_for_media(
        self,
        video_path: Path,
        *,
        backend: Optional[str] = None,
        max_frames: Optional[int] = None,
        source_lang: str = "en",
        target_lang: str = "ko",
        force_refresh: bool = False,
    ) -> VisualContextSnapshot:
        resolved = Path(video_path).expanduser().resolve()
        if not resolved.is_file():
            return VisualContextSnapshot(backend_id=(backend or self._default_backend))

        try:
            st = resolved.stat()
            sig = f"{resolved}|{st.st_size}|{int(st.st_mtime)}|{(backend or self._default_backend).lower()}|{source_lang}|{target_lang}"
        except OSError:
            sig = f"{resolved}|{(backend or self._default_backend).lower()}|{source_lang}|{target_lang}"

        if not force_refresh:
            with self._lock:
                cached = self._cache.get(sig)
                if cached is not None:
                    self._cache.move_to_end(sig)
                    return cached

        extractor = self._resolve_extractor(backend)
        frames_limit = max(1, min(16, int(max_frames or self._default_max_frames)))
        snap = extractor.extract(
            resolved,
            max_frames=frames_limit,
            source_lang=source_lang,
            target_lang=target_lang,
        )

        with self._lock:
            self._cache[sig] = snap
            self._cache.move_to_end(sig)
            while len(self._cache) > self._cache_capacity:
                self._cache.popitem(last=False)
        return snap
