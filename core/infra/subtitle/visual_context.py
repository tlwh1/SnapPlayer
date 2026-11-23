"""영상 키프레임 화면 텍스트 OCR / VLM 멀티모달 맥락 추출 어댑터.

슬라이드·코드 에디터·발표 자료·인물 명패 등에 등장하는 고유명사와 전문용어를
키프레임에서 추출해 ASR 핫워드(initial_prompt)와 자동 용어집(Auto Glossary)에 주입합니다.

참고 기술:
- RapidOCR (PP-OCR ONNX, 무VRAM CPU 고속 실행, 기본 내장)
- Qwen3-VL / Qwen2.5-VL / InternVL 3.5 (OpenAI-호환 멀티모달 VLM 엔드포인트 선택 확장, 실패 시 RapidOCR 자동 폴백)
"""

from __future__ import annotations

import base64
import importlib.util
import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, Union

import numpy as np

from core.domain.interfaces import VisualContextExtractorInterface
from core.domain.models import VisualContextSnapshot
from core.logger import get_logger

logger = get_logger("substream.infra.visual_context")

DEFAULT_VLM_MODEL = "Qwen/Qwen3-VL-4B-Instruct"

# 화면 Chrome / 플레이어 UI / 일반 불용어 필터
_STOPWORDS_LOWER = {
    "file", "edit", "view", "help", "window", "tools", "search", "settings", "home",
    "back", "next", "play", "pause", "mute", "share", "like", "subscribe", "comment",
    "video", "audio", "chapter", "chapters", "menu", "close", "open", "save", "cancel",
    "true", "false", "null", "none", "return", "import", "from", "class", "const",
    "function", "async", "await", "public", "private", "static", "void", "string",
    "number", "boolean", "this", "that", "with", "into", "over", "under", "about",
    "more", "less", "show", "hide", "click", "here", "live", "auto", "default",
    "the", "and", "for", "are", "but", "not", "you", "all", "can", "had", "her",
    "was", "one", "our", "out", "has", "his", "how", "its", "may", "new", "now",
    "old", "see", "two", "way", "who", "did", "get", "let", "put", "say", "she",
    "too", "use", "your", "from", "have", "been", "will", "what", "when", "where",
    "which", "their", "there", "these", "those", "would", "could", "should",
}

# 기술 용어·고유명사 후보 패턴:
# 1) PascalCase / camelCase / 알파벳+숫자 결합 (Context7, FastAPI, Qwen3, PyTorch, GPT-5, Claude 3.7)
# 2) 대문자 약어 (MCP, LLM, RAG, VRAM, CUDA, ONNX, API)
# 3) 대문자 시작 복합 고유명사 (Claude Code, Google DeepMind, OpenAI Codex)
_TERM_PATTERNS = (
    re.compile(r"\b[A-Z][a-z]+[A-Z][A-Za-z0-9._-]*\b"),
    re.compile(r"\b[A-Za-z]{2,}[0-9]+(?:\.[0-9]+)?(?:[-_][A-Za-z0-9]+)?\b"),
    re.compile(r"\b[A-Z]{2,6}(?:[-_][A-Z0-9]{1,4})?\b"),
    re.compile(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z0-9]{1,}){1,2}\b"),
    re.compile(r"\b[A-Z][a-z]{3,18}\b"),
)
_TIMESTAMP_OR_NUM_RE = re.compile(r"^[\d:.,/%+\-\s]+$")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)


def extract_proper_terms_from_ocr_lines(lines: Sequence[str], *, max_terms: int = 16) -> list[str]:
    """OCR 원시 텍스트 라인들에서 ASR 핫워드·용어집으로 유용한 고유명사/기술 용어를 정제 추출합니다."""
    scores: dict[str, tuple[int, str]] = {}

    for raw_line in lines:
        cleaned = _URL_RE.sub(" ", str(raw_line or "")).strip()
        if not cleaned or len(cleaned) < 2 or _TIMESTAMP_OR_NUM_RE.match(cleaned):
            continue
        for pat_idx, pat in enumerate(_TERM_PATTERNS):
            weight = 4 if pat_idx <= 1 else (3 if pat_idx == 2 else (2 if pat_idx == 3 else 1))
            for m in pat.finditer(cleaned):
                tok = m.group(0).strip(" .,:;!?()[]{}\"'`")
                if len(tok) < 2 or len(tok) > 36:
                    continue
                low = tok.lower()
                if low in _STOPWORDS_LOWER:
                    continue
                if all(part.lower() in _STOPWORDS_LOWER for part in tok.split()):
                    continue
                if _TIMESTAMP_OR_NUM_RE.match(tok):
                    continue
                prev_score, prev_surface = scores.get(low, (0, tok))
                # 대문자/숫자가 더 잘 보존된 표기 우선
                best_surface = tok if (len(tok) >= len(prev_surface) and any(c.isupper() for c in tok)) else prev_surface
                scores[low] = (prev_score + weight, best_surface)

    ranked = sorted(scores.values(), key=lambda item: (-item[0], -len(item[1]), item[1].lower()))
    # 짧은 부분 문자열이 더 긴 상위 복합어에 이미 포함되면 중복 제거 (예: "Claude" when "Claude Code" exists)
    picked: list[str] = []
    for _score, term in ranked:
        low = term.lower()
        if any(low in p.lower() and low != p.lower() for p in picked):
            continue
        picked.append(term)
        if len(picked) >= max(1, int(max_terms)):
            break
    return picked


def sample_video_keyframes(
    video_path: Path,
    *,
    max_frames: int = 6,
    max_side: int = 1280,
) -> list[tuple[float, np.ndarray]]:
    """OpenCV VideoCapture로 영상 전반에서 균등+초반 가중 키프레임을 추출합니다."""
    if importlib.util.find_spec("cv2") is None:
        return []
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return []
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if fps <= 0.0 or frame_count <= 0:
            ok, frame = cap.read()
            if not ok or frame is None:
                return []
            return [(0.0, _resize_if_needed(frame, max_side=max_side))]

        duration_sec = frame_count / fps
        count = max(1, min(int(max_frames), 16))
        if count == 1 or duration_sec <= 2.0:
            ratios = [0.15]
        else:
            # 초반 타이틀/목차 슬라이드(3%, 10%) + 본문 균등 샘플링
            ratios = [0.03, 0.12]
            if count > 2:
                step = (0.90 - 0.22) / max(1, count - 2)
                for i in range(count - 2):
                    ratios.append(min(0.92, 0.22 + step * i))
            ratios = ratios[:count]

        frames: list[tuple[float, np.ndarray]] = []
        seen_indices: set[int] = set()
        for r in ratios:
            f_idx = max(0, min(frame_count - 1, int(frame_count * r)))
            if f_idx in seen_indices:
                continue
            seen_indices.add(f_idx)
            cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            frames.append((f_idx / fps, _resize_if_needed(frame, max_side=max_side)))
        return frames
    finally:
        cap.release()


def _resize_if_needed(frame: np.ndarray, *, max_side: int = 1280) -> np.ndarray:
    h, w = frame.shape[:2]
    longest = max(h, w)
    if longest <= max_side or longest <= 0:
        return frame
    import cv2

    scale = max_side / float(longest)
    return cv2.resize(frame, (max(16, int(w * scale)), max(16, int(h * scale))), interpolation=cv2.INTER_AREA)


class RapidOcrVisualContextExtractor(VisualContextExtractorInterface):
    """RapidOCR ONNX 기반 무VRAM 키프레임 화면 텍스트·용어 추출기."""

    backend_id = "rapidocr"

    def __init__(self, *, min_score: float = 0.55) -> None:
        self._min_score = float(min_score)
        self._ocr: Any = None
        self._lock = threading.Lock()

    def is_available(self) -> bool:
        return (
            importlib.util.find_spec("cv2") is not None
            and importlib.util.find_spec("rapidocr_onnxruntime") is not None
        )

    def _get_ocr(self) -> Any:
        with self._lock:
            if self._ocr is None:
                from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]

                self._ocr = RapidOCR(det_limit_type="max", use_cls=False)
            return self._ocr

    def extract_from_frames(
        self,
        frames: Sequence[tuple[float, np.ndarray]],
        *,
        source_lang: str = "en",
        target_lang: str = "ko",
        max_terms: int = 16,
    ) -> VisualContextSnapshot:
        """미리 디코딩된 프레임 목록에서 화면 텍스트와 용어를 추출합니다(테스트 및 재사용 용이)."""
        if not frames:
            return VisualContextSnapshot(backend_id=self.backend_id)
        ocr = self._get_ocr()
        raw_lines: list[str] = []
        seen_lines: set[str] = set()
        for _ts, img in frames:
            try:
                result, _ = ocr(img)
            except Exception as exc:
                logger.debug("키프레임 RapidOCR 프레임 처리 경고: %s", exc)
                continue
            if not result:
                continue
            for item in result:
                if not isinstance(item, (list, tuple)) or len(item) < 3:
                    continue
                text = str(item[1] or "").strip()
                try:
                    score = float(item[2])
                except (TypeError, ValueError):
                    score = 0.0
                if not text or score < self._min_score:
                    continue
                low = text.lower()
                if low not in seen_lines:
                    seen_lines.add(low)
                    raw_lines.append(text)

        terms = extract_proper_terms_from_ocr_lines(raw_lines, max_terms=max_terms)
        summary = " | ".join(raw_lines[:4])[:220] if raw_lines else ""
        return VisualContextSnapshot(
            terms=tuple(terms),
            glossary_hints=(),
            scene_summary=summary,
            frames_sampled=len(frames),
            backend_id=self.backend_id,
            raw_lines=tuple(raw_lines[:24]),
        )

    def extract_context(
        self,
        video_path: Union[Path, str],
        *,
        max_frames: int = 8,
        source_lang: str = "auto",
        target_lang: str = "ko",
        media_title: str = "",
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> VisualContextSnapshot:
        vpath = Path(video_path)
        if (cancel_check and cancel_check()) or not self.is_available() or not vpath.is_file():
            return VisualContextSnapshot(backend_id=self.backend_id)
        frames = sample_video_keyframes(vpath, max_frames=max_frames)
        if cancel_check and cancel_check():
            return VisualContextSnapshot(backend_id=self.backend_id)
        return self.extract_from_frames(
            frames,
            source_lang=source_lang,
            target_lang=target_lang,
        )

    def extract(
        self,
        video_path: Union[Path, str],
        *,
        max_frames: int = 6,
        source_lang: str = "en",
        target_lang: str = "ko",
    ) -> VisualContextSnapshot:
        return self.extract_context(
            video_path,
            max_frames=max_frames,
            source_lang=source_lang,
            target_lang=target_lang,
        )


class VlmVisualContextExtractor(VisualContextExtractorInterface):
    """Qwen3-VL / Qwen2.5-VL / InternVL 3.5 등 OpenAI-호환 VLM 기반 키프레임 맥락 추출기.

    VLM 엔드포인트가 미설정이거나 호출이 실패하면 내장 RapidOcrVisualContextExtractor로 자동 폴백합니다.
    """

    backend_id = "vlm"

    def __init__(
        self,
        *,
        base_url: str = "",
        model: str = DEFAULT_VLM_MODEL,
        api_key: str = "",
        timeout_sec: float = 30.0,
        fallback_ocr: Optional[RapidOcrVisualContextExtractor] = None,
    ) -> None:
        self._base_url = (base_url or "").strip().rstrip("/")
        self._model = (model or DEFAULT_VLM_MODEL).strip()
        self._api_key = (api_key or "").strip()
        self._timeout_sec = max(5.0, float(timeout_sec))
        self._fallback_ocr = fallback_ocr or RapidOcrVisualContextExtractor()

    def is_vlm_configured(self) -> bool:
        return bool(self._base_url)

    def is_available(self) -> bool:
        return self.is_vlm_configured() or self._fallback_ocr.is_available()

    @staticmethod
    def _encode_frame_jpeg_b64(frame: np.ndarray, quality: int = 75) -> str:
        import cv2

        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
        if not ok:
            return ""
        return base64.b64encode(buf.tobytes()).decode("ascii")

    def _call_vlm_chat(
        self,
        encoded_images: Sequence[str],
        *,
        source_lang: str,
        target_lang: str,
    ) -> dict[str, Any]:
        endpoint = (
            self._base_url
            if self._base_url.endswith("/chat/completions")
            else f"{self._base_url}/chat/completions"
        )
        prompt = (
            "You are extracting technical proper nouns, software/product names, speaker names, "
            "and slide terminology from video keyframes to improve speech recognition and subtitle translation.\n"
            f"Source language: {source_lang}, Target subtitle language: {target_lang}.\n"
            "Return ONLY a JSON object with keys:\n"
            '  "terms": array of up to 12 exact proper nouns/technical terms visible on screen,\n'
            '  "glossary_hints": array of up to 8 "SourceTerm=TargetTranslation" strings,\n'
            '  "scene_summary": one concise sentence summarizing the visual context.'
        )
        content_parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for b64 in encoded_images[:4]:
            content_parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                }
            )
        body = {
            "model": self._model,
            "temperature": 0.1,
            "max_tokens": 420,
            "messages": [{"role": "user", "content": content_parts}],
        }
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        req = urllib.request.Request(
            endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self._timeout_sec) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
        text = str(raw["choices"][0]["message"]["content"] or "").strip()
        # ```json ... ``` 코드펜스 제거
        fence = re.search(r"\{[\s\S]*\}", text)
        if not fence:
            raise ValueError("VLM 응답에서 JSON 객체를 찾지 못했습니다.")
        return json.loads(fence.group(0))

    def extract_context(
        self,
        video_path: Union[Path, str],
        *,
        max_frames: int = 8,
        source_lang: str = "auto",
        target_lang: str = "ko",
        media_title: str = "",
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> VisualContextSnapshot:
        vpath = Path(video_path)
        if (cancel_check and cancel_check()) or not vpath.is_file():
            return VisualContextSnapshot(backend_id=self.backend_id)

        frames = sample_video_keyframes(vpath, max_frames=max_frames)
        if not frames or (cancel_check and cancel_check()):
            return VisualContextSnapshot(backend_id=self.backend_id)

        if self.is_vlm_configured():
            try:
                encoded = [self._encode_frame_jpeg_b64(img) for _ts, img in frames[:4]]
                encoded = [e for e in encoded if e]
                if encoded:
                    parsed = self._call_vlm_chat(
                        encoded,
                        source_lang=source_lang,
                        target_lang=target_lang,
                    )
                    terms = [str(t).strip() for t in (parsed.get("terms") or []) if str(t).strip()][:16]
                    hints = [
                        str(h).strip()
                        for h in (parsed.get("glossary_hints") or [])
                        if "=" in str(h)
                    ][:12]
                    summary = str(parsed.get("scene_summary") or "").strip()[:240]
                    if terms or hints or summary:
                        return VisualContextSnapshot(
                            terms=tuple(terms),
                            glossary_hints=tuple(hints),
                            scene_summary=summary,
                            frames_sampled=len(encoded),
                            backend_id="vlm",
                        )
            except Exception as exc:
                logger.warning("VLM 키프레임 맥락 추출 실패 — RapidOCR로 폴백합니다: %s", exc)

        if self._fallback_ocr.is_available():
            return self._fallback_ocr.extract_from_frames(
                frames,
                source_lang=source_lang,
                target_lang=target_lang,
            )
        return VisualContextSnapshot(backend_id=self.backend_id, frames_sampled=len(frames))

    def extract(
        self,
        video_path: Union[Path, str],
        *,
        max_frames: int = 6,
        source_lang: str = "en",
        target_lang: str = "ko",
    ) -> VisualContextSnapshot:
        return self.extract_context(
            video_path,
            max_frames=max_frames,
            source_lang=source_lang,
            target_lang=target_lang,
        )
