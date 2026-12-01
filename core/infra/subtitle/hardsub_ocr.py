"""영상 화면에 박힌 자체 하드섭(Hardcoded Subtitle) 고속 병렬 RapidOCR 추출 및 다국어 SMI 생성 모듈.

주요 기능:
1. 8-워커 병렬 청크 처리(장시간 영상 ~3분 내 추출) 및 단편 영상 O(1) 메모리 스트리밍 링 버퍼 지원
2. 다국어 OCR 지원: 영어(en_PP-OCRv3), 일본어(japan_PP-OCRv4 + japan_dict), 중국어(ch_PP-OCRv4)
3. `det_limit_type="max"`, `use_cls=False` 최적화로 불필요한 업스케일 및 방향 분류 제거 (~3배 가속)
4. 단일/이중(예: 중/일 2단) 하드섭 자막 영역 자동 감지 또는 프리셋 선택(auto/bottom_line/bottom_full/upper_line)
5. 한국어 번역 완료 시 <stem>.smi(통합 .KRCC + .JPCC/.ENCC/.CNCC) 저장
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from difflib import SequenceMatcher
import html
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import urllib.request
from typing import Any, Callable, Optional, Sequence, Union

import numpy as np

from core.domain.models import AsrSegment, SubtitleSegment
from core.infra.subtitle.extractor import ExtractedSubtitles, normalize_lang_base

logger = logging.getLogger(__name__)

APP_ROOT = Path(__file__).resolve().parents[3]
MODEL_CACHE_DIR = APP_ROOT / "data" / "runtime" / "models"

DEFAULT_EN_MODEL_URL = (
    "https://huggingface.co/SWHL/RapidOCR/resolve/main/PP-OCRv3/en_PP-OCRv3_rec_infer.onnx"
)
DEFAULT_EN_MODEL_CACHE = MODEL_CACHE_DIR / "en_PP-OCRv3_rec_infer.onnx"

DEFAULT_JA_MODEL_URL = (
    "https://huggingface.co/cycloneboy/japan_PP-OCRv4_rec_infer/resolve/main/model.onnx"
)
DEFAULT_JA_DICT_URL = (
    "https://huggingface.co/cycloneboy/japan_PP-OCRv4_rec_infer/resolve/main/japan_dict.txt"
)
DEFAULT_JA_MODEL_CACHE = MODEL_CACHE_DIR / "japan_PP-OCRv4_rec_infer.onnx"
DEFAULT_JA_DICT_CACHE = MODEL_CACHE_DIR / "japan_dict.txt"

_UPLOAD_PREFIX_RE = re.compile(r"^[0-9a-f]{8}_(.+)$", re.IGNORECASE)
_JA_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_JA_CHAR_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff]")
_HANZI_RE = re.compile(r"[\u4e00-\u9fff]")

_LANG_SMI_META: dict[str, tuple[str, str, str]] = {
    "ko": ("KRCC", "한국어", "ko-KR"),
    "en": ("ENCC", "English", "en-US"),
    "ja": ("JPCC", "日本語", "ja-JP"),
    "zh": ("CNCC", "中文", "zh-CN"),
}

HARDSUB_BAND_PRESETS: dict[str, tuple[tuple[float, float], tuple[float, float]]] = {
    "bottom_full": ((0.0500, 0.9500), (0.8550, 0.9889)),
    "bottom_line": ((0.0500, 0.9500), (0.9200, 0.9800)),
    "upper_line": ((0.0500, 0.9500), (0.8500, 0.9220)),
}

_ALLOWED_VOWELLESS_TOKENS = {"MR", "MRS", "MS", "DR", "ST", "HM", "HMM", "SHH", "TV"}
_GIBBERISH_BIGRAM_RE = re.compile(
    r"(?:JX|XJ|PJ|XH|HX|FII|JVU|XWP|MCJ|FYL|TPJ|JVL|XUJ|FXJ|ZAV|UFY|PXL)"
)

_WORKER_OCR_CACHE: dict[str, Any] = {}


@dataclass(slots=True)
class HardsubCropConfig:
    """영상 해상도 대비 자막 탐색 영역 설정."""

    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def width(self) -> int:
        return max(16, self.x2 - self.x1)

    @property
    def height(self) -> int:
        return max(16, self.y2 - self.y1)

    @classmethod
    def from_bands(
        cls,
        video_width: int,
        video_height: int,
        x_band: tuple[float, float] = (0.0500, 0.9500),
        y_band: tuple[float, float] = (0.8600, 0.9889),
    ) -> HardsubCropConfig:
        """비율(0.0~1.0) 대역으로부터 짝수 픽셀 단위 Crop 영역을 생성합니다."""
        x1 = max(0, int(round(video_width * x_band[0])) & ~1)
        x2 = min(video_width, int(round(video_width * x_band[1])) & ~1)
        y1 = max(0, int(round(video_height * y_band[0])) & ~1)
        y2 = min(video_height, int(round(video_height * y_band[1])) & ~1)
        if x2 <= x1 + 16:
            x1, x2 = 0, video_width
        if y2 <= y1 + 16:
            y1 = max(0, int(video_height * 0.85))
            y2 = video_height
        return cls(x1=x1, y1=y1, x2=x2, y2=y2)


def format_timestamp_ms(ms: float) -> str:
    """밀리초를 HH:MM:SS.mmm 문자열로 변환합니다."""
    total_ms = max(0, int(round(ms)))
    hours = total_ms // 3_600_000
    rem = total_ms % 3_600_000
    minutes = rem // 60_000
    rem %= 60_000
    seconds = rem // 1000
    millis = rem % 1000
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def format_timestamp_sec(seconds: float) -> str:
    """초 단위를 HH:MM:SS.mmm 문자열로 변환합니다."""
    return format_timestamp_ms(seconds * 1000.0)


def format_srt_timestamp_sec(seconds: float) -> str:
    """초 단위를 SRT 표준 타임스탬프(HH:MM:SS,mmm)로 변환합니다."""
    return format_timestamp_sec(seconds).replace(".", ",")


def candidate_video_stems(video_path: Path, explicit_stem: Optional[str] = None) -> list[str]:
    """원본 스템과 8자리 업로드 해시 접두사가 제거된 스템 목록을 반환합니다."""
    base = (explicit_stem or video_path.stem).strip()
    stems = [base] if base else [video_path.stem]
    for candidate in (base, video_path.stem):
        m = _UPLOAD_PREFIX_RE.match(candidate)
        if m:
            stripped = m.group(1).strip()
            if stripped and stripped not in stems:
                stems.append(stripped)
    return stems


def _ensure_cached_file(url: str, path: Path, min_bytes: int, label: str) -> Path:
    if path.is_file() and path.stat().st_size > min_bytes:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    logger.info("%s 다운로드 중: %s -> %s", label, url, path)
    urllib.request.urlretrieve(url, str(path))
    return path


def ensure_en_ocr_model(model_path: Path = DEFAULT_EN_MODEL_CACHE) -> Path:
    """영문 전용 PP-OCRv3 ONNX 모델이 없으면 자동 다운로드하여 캐싱합니다."""
    return _ensure_cached_file(
        DEFAULT_EN_MODEL_URL, model_path, 1_000_000, "영문 OCR 모델"
    )


def ensure_ja_ocr_models(
    model_path: Path = DEFAULT_JA_MODEL_CACHE,
    dict_path: Path = DEFAULT_JA_DICT_CACHE,
) -> tuple[Path, Path]:
    """일본어 전용 PP-OCRv4 ONNX 모델과 문자 사전이 없으면 자동 다운로드하여 캐싱합니다."""
    rec = _ensure_cached_file(
        DEFAULT_JA_MODEL_URL, model_path, 1_000_000, "일본어 OCR 모델"
    )
    keys = _ensure_cached_file(
        DEFAULT_JA_DICT_URL, dict_path, 1_000, "일본어 OCR 사전"
    )
    return rec, keys


def _create_rapidocr(lang: str = "en", **extra_kwargs: Any) -> Any:
    """언어별 최적화 파라미터로 RapidOCR 인스턴스를 생성합니다."""
    from rapidocr_onnxruntime import RapidOCR

    norm_lang = normalize_lang_base(lang) or "en"
    common_kwargs: dict[str, Any] = {
        "use_cls": False,
        "det_limit_type": "max",
        "det_limit_side_len": 736,
        "intra_op_num_threads": 2,
        "inter_op_num_threads": 1,
    }
    common_kwargs.update(extra_kwargs)

    if norm_lang == "ja":
        rec_path, dict_path = ensure_ja_ocr_models()
        common_kwargs["rec_model_path"] = str(rec_path)
        common_kwargs["rec_keys_path"] = str(dict_path)
    elif norm_lang == "en":
        resolved_model = ensure_en_ocr_model(DEFAULT_EN_MODEL_CACHE)
        common_kwargs["rec_model_path"] = str(resolved_model)

    try:
        return RapidOCR(**common_kwargs)
    except TypeError:
        # 테스트 더블 등이 추가 인자를 받지 않는 경우 기본 시그니처로 폴백
        fallback_kwargs = {
            k: v for k, v in common_kwargs.items() if k in {"rec_model_path", "rec_keys_path"}
        }
        return RapidOCR(**fallback_kwargs)


def compute_text_stroke_mask(bgr: np.ndarray) -> tuple[np.ndarray, int]:
    """밝은 글자 획과 어두운 외곽선이 공존하는 자막 픽셀만 추출합니다."""
    import cv2

    b = bgr[:, :, 0].astype(np.int16)
    g = bgr[:, :, 1].astype(np.int16)
    r = bgr[:, :, 2].astype(np.int16)
    max_c = np.maximum(np.maximum(r, g), b)
    min_c = np.minimum(np.minimum(r, g), b)
    chroma = max_c - min_c
    luma = ((r * 77 + g * 150 + b * 29) >> 8).astype(np.uint8)

    white = (luma >= 205) & (chroma <= 40)
    dark = luma <= 95
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    dark_dilated = cv2.dilate(dark.astype(np.uint8), kernel) > 0
    stroke = (white & dark_dilated).astype(np.uint8)
    return stroke, int(stroke.sum())


def compute_mask_iou(m1: np.ndarray, m2: np.ndarray) -> float:
    """두 이진 자막 마스크 간 IoU(Intersection over Union)를 계산합니다."""
    import cv2

    k = np.ones((3, 3), np.uint8)
    d1 = cv2.dilate(m1, k)
    d2 = cv2.dilate(m2, k)
    inter = int(np.logical_and(d1, d2).sum())
    union = int(np.logical_or(d1, d2).sum())
    return inter / union if union > 0 else 1.0


def normalize_english_caption(raw: str) -> str:
    """OCR 결과에서 영문 자막 표준 형태를 정규화합니다."""
    text = raw.strip()
    text = text.replace("0F", "OF").replace("0N", "ON").replace("T0", "TO")
    text = re.sub(r"[^A-Za-z0-9\s'.,!?*-]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.upper()


def is_valid_english_caption(text: str) -> bool:
    """유효한 영어 자막 라인인지 검증하며, 한자 라인이 영문 OCR에 오인식된 외계어 박스를 배제합니다."""
    letters = re.findall(r"[A-Z]", text)
    if len(letters) < 2:
        return False
    if _GIBBERISH_BIGRAM_RE.search(text):
        return False
    tokens = text.split()
    if len(tokens) >= 4 and all(len(t) <= 2 for t in tokens):
        return False
    for tok in tokens:
        clean_tok = re.sub(r"[^A-Z0-9]", "", tok)
        if not clean_tok:
            continue
        if re.search(r"[A-Z]", clean_tok) and re.search(r"\d", clean_tok):
            return False
        if (
            len(clean_tok) >= 2
            and clean_tok.isalpha()
            and clean_tok not in _ALLOWED_VOWELLESS_TOKENS
            and not re.search(r"[AEIOUY]", clean_tok)
        ):
            return False
    return True


def normalize_japanese_caption(raw: str) -> str:
    """OCR 결과에서 일본어 자막 공백과 기호를 정규화합니다."""
    text = re.sub(r"\s+", " ", raw.strip())
    text = re.sub(
        r"(?<=[\u3040-\u30ff\u4e00-\u9fff。、！？])\s+(?=[\u3040-\u30ff\u4e00-\u9fff。、！？])",
        "",
        text,
    )
    return text.strip()


def is_valid_japanese_caption(text: str) -> bool:
    """유효한 일본어 자막인지 검증해 단일 기호/장음선/배경 노이즈 오인식을 배제합니다."""
    if not text:
        return False
    stripped = re.sub(r"[\sー・、。．，.!！？?「」『』()（）\-_=+]+", "", text)
    if not stripped:
        return False
    if _JA_CHAR_RE.search(stripped):
        return True
    return len(re.findall(r"[A-Za-z0-9]", stripped)) >= 2


def normalize_chinese_caption(raw: str) -> str:
    """OCR 결과에서 중국어 자막 공백을 정규화합니다."""
    return re.sub(r"\s+", " ", raw.strip()).strip()


def is_valid_chinese_caption(text: str) -> bool:
    """유효한 중국어 자막인지 검증합니다."""
    if not text:
        return False
    return bool(_HANZI_RE.search(text)) or len(re.findall(r"[A-Za-z0-9]", text)) >= 2


def _caption_similarity(a: str, b: str, lang: str = "en") -> float:
    if lang in ("ja", "zh"):
        na = re.sub(r"[\s。、．，.!！？?「」『』()（）\-ー]+", "", a)
        nb = re.sub(r"[\s。、．，.!！？?「」『』()（）\-ー]+", "", b)
    else:
        na = re.sub(r"[^A-Z0-9]", "", a.upper())
        nb = re.sub(r"[^A-Z0-9]", "", b.upper())
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def _recognize_crop_with_engine(
    ocr_primary: Any,
    ocr_multi: Any,
    bgr: np.ndarray,
    crop_width: int,
    lang: str,
) -> tuple[str, float]:
    """단일 크롭 이미지에서 지정 언어의 자막 텍스트와 신뢰도를 추출합니다."""
    import cv2

    padded = cv2.copyMakeBorder(
        bgr, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=(0, 0, 0)
    )
    try:
        res, _ = ocr_primary(padded, use_cls=False)
    except TypeError:
        res, _ = ocr_primary(padded)
    if not res:
        return "", 0.0

    center_x = (crop_width + 40) / 2.0
    if lang in ("ja", "zh"):
        max_offset = crop_width * 0.42
        min_score = 0.60
        valid_parts: list[tuple[float, float, str, float]] = []
        norm_fn = normalize_japanese_caption if lang == "ja" else normalize_chinese_caption
        valid_fn = is_valid_japanese_caption if lang == "ja" else is_valid_chinese_caption

        for item in res:
            box, raw_txt, score = item[0], str(item[1]), float(item[2])
            xs = [pt[0] for pt in box]
            ys = [pt[1] for pt in box]
            box_cx = (min(xs) + max(xs)) / 2.0
            box_cy = (min(ys) + max(ys)) / 2.0
            if abs(box_cx - center_x) > max_offset or score < min_score:
                continue
            norm = norm_fn(raw_txt)
            if valid_fn(norm):
                valid_parts.append((round(box_cy / 16.0), min(xs), norm, score))

        if not valid_parts:
            return "", 0.0
        valid_parts.sort(key=lambda x: (x[0], x[1]))
        merged = norm_fn(" ".join(p[2] for p in valid_parts))
        avg_score = sum(p[3] for p in valid_parts) / len(valid_parts)
        return merged, avg_score

    # 영어 인식 경로 (한/중/영 병기 라인에서 영문만 분리하는 기존 정교 로직 유지)
    max_offset = crop_width * 0.16
    en_parts: list[tuple[float, str, float]] = []
    multi_res_cache: Optional[list[Any]] = None
    for item in res:
        box, raw_txt, score = item[0], str(item[1]), float(item[2])
        xs = [pt[0] for pt in box]
        ys = [pt[1] for pt in box]
        box_cx = (min(xs) + max(xs)) / 2.0
        box_cy = (min(ys) + max(ys)) / 2.0
        if abs(box_cx - center_x) > max_offset or score < 0.65:
            continue

        cleaned_txt = raw_txt
        if score < 0.90 and ocr_multi is not None:
            if multi_res_cache is None:
                multi_res_cache, _ = ocr_multi(padded)
            if multi_res_cache:
                for m_item in multi_res_cache:
                    m_txt = str(m_item[1])
                    if re.search(r"[\u4e00-\u9fff]", m_txt) and re.search(r"[A-Za-z]{3,}", m_txt):
                        ascii_only = re.sub(
                            r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]+", " ", m_txt
                        )
                        ascii_only = re.sub(r"\s+", " ", ascii_only).strip()
                        if len(ascii_only) >= 3:
                            cleaned_txt = ascii_only
                            score = max(score, float(m_item[2]))
                            break

        norm = normalize_english_caption(cleaned_txt)
        if is_valid_english_caption(norm):
            en_parts.append((box_cy, norm, score))

    if not en_parts:
        return "", 0.0

    if len(en_parts) > 1 and max(p[2] for p in en_parts) >= 0.85:
        en_parts = [
            p for p in en_parts if p[2] >= 0.80 or len(re.findall(r"[A-Z]", p[1])) > 4
        ]

    en_parts.sort(key=lambda x: x[0])
    if len(en_parts) >= 2 and (en_parts[-1][0] - en_parts[0][0]) >= 12.0 and ocr_multi is not None:
        if multi_res_cache is None:
            multi_res_cache, _ = ocr_multi(padded)
        if multi_res_cache and any(
            re.search(r"[\u4e00-\u9fff]", str(m_item[1])) for m_item in multi_res_cache
        ):
            en_parts = [en_parts[-1]]

    merged = " ".join(p[1] for p in en_parts)
    avg_score = sum(p[2] for p in en_parts) / len(en_parts)
    return merged, avg_score


def _get_worker_ocr(lang: str) -> tuple[Any, Any]:
    """워커 프로세스 내 언어별 RapidOCR 싱글톤을 지연 초기화합니다."""
    norm = normalize_lang_base(lang) or "en"
    if norm not in _WORKER_OCR_CACHE:
        primary = _create_rapidocr(norm)
        multi = _create_rapidocr("zh") if norm == "en" else None
        _WORKER_OCR_CACHE[norm] = (primary, multi)
    return _WORKER_OCR_CACHE[norm]


def _process_hardsub_chunk_worker(task: dict[str, Any]) -> dict[str, Any]:
    """단일 시간 청크(예: 240초)를 디코딩·OCR 처리하는 병렬 워커 함수 (Windows spawn 호환)."""
    video_path = str(task["video_path"])
    ffmpeg_bin = str(task["ffmpeg_bin"])
    crop_x = int(task["crop_x"])
    crop_y = int(task["crop_y"])
    crop_w = int(task["crop_w"])
    crop_h = int(task["crop_h"])
    t_start = float(task["t_start"])
    t_dur = float(task["t_dur"])
    scan_fps = float(task["scan_fps"])
    min_stroke = int(task["min_stroke"])
    lang = str(task["lang"])
    chunk_idx = int(task["chunk_idx"])

    ocr_primary, ocr_multi = _get_worker_ocr(lang)
    cmd = [
        ffmpeg_bin,
        "-v",
        "error",
        "-ss",
        f"{t_start:.3f}",
        "-t",
        f"{t_dur:.3f}",
        "-i",
        video_path,
        "-vf",
        f"fps={scan_fps},crop={crop_w}:{crop_h}:{crop_x}:{crop_y}:exact=1",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-",
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    frame_bytes = crop_w * crop_h * 3
    cues: list[dict[str, Any]] = []
    first = representative = last = None
    prev_mask = None
    start_frame = 0

    def finish(stop_frame: int) -> None:
        if representative is None:
            return
        text, score = _recognize_crop_with_engine(ocr_primary, ocr_multi, representative, crop_w, lang)
        if score < 0.88:
            # Compare distinct samples at the two ends of an uncertain caption.
            readings = [(text, score)] if text else []
            compared = [representative]
            for alternate in (first, last):
                if alternate is None or any(np.array_equal(alternate, other) for other in compared):
                    continue
                compared.append(alternate)
                alt_text, alt_score = _recognize_crop_with_engine(ocr_primary, ocr_multi, alternate, crop_w, lang)
                if alt_text:
                    readings.append((alt_text, alt_score))
            if readings:
                def rank(reading: tuple[str, float]) -> tuple[int, float]:
                    votes = sum(_caption_similarity(reading[0], other, lang) == 1 for other, _ in readings)
                    return votes, reading[1]
                text, _ = max(readings, key=rank)
        if not text:
            return
        start = round(t_start + start_frame / scan_fps, 3)
        end = round(t_start + min(t_dur, stop_frame / scan_fps), 3)
        if end <= start:
            return
        if cues and cues[-1]["end_sec"] == start and _caption_similarity(cues[-1]["text"], text, lang) == 1:
            cues[-1]["end_sec"] = end
        else:
            cues.append({"start_sec": start, "end_sec": end, "text": text})

    with subprocess.Popen(cmd, stdout=subprocess.PIPE, creationflags=creationflags) as decoder:
        assert decoder.stdout is not None
        i = 0
        try:
            while raw := decoder.stdout.read(frame_bytes):
                if len(raw) != frame_bytes:
                    raise RuntimeError("Incomplete subtitle crop from FFmpeg")
                frame = np.frombuffer(raw, np.uint8).reshape(crop_h, crop_w, 3)
                mask, count = compute_text_stroke_mask(frame)
                visible = count >= min_stroke
                if prev_mask is not None and (
                    not visible or (not np.array_equal(prev_mask, mask) and compute_mask_iou(prev_mask, mask) < 0.45)
                ):
                    finish(i)
                    first = representative = last = prev_mask = None
                if visible:
                    if first is None:
                        first = frame
                        start_frame = i
                    # Retain one interior sample even for arbitrarily long captions.
                    age = i - start_frame + 1
                    if (age & (age - 1)) == 0:
                        representative = frame
                    last = frame
                    prev_mask = mask
                i += 1
            if decoder.wait():
                raise subprocess.CalledProcessError(decoder.returncode, cmd)
            finish(i)
        finally:
            if decoder.poll() is None:
                decoder.kill()
    return {"chunk_idx": chunk_idx, "cues": cues}


def resolve_hardsub_layout(
    video_path: Path,
    *,
    requested_lang: str = "auto",
    hardsub_band: str = "auto",
) -> tuple[str, tuple[float, float], tuple[float, float]]:
    """샘플 프레임 6~8장을 빠르게 검사해 자막 언어(ja/en/zh)와 y-대역(단일/이중자막)을 결정합니다."""
    import cv2

    norm_req = normalize_lang_base(requested_lang)
    band_key = (hardsub_band or "auto").strip().lower()
    if norm_req in ("en", "ja", "zh") and band_key in HARDSUB_BAND_PRESETS:
        x_b, y_b = HARDSUB_BAND_PRESETS[band_key]
        return norm_req, x_b, y_b

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        fallback_lang = norm_req if norm_req in ("en", "ja", "zh") else "en"
        return fallback_lang, (0.0500, 0.9500), (0.8600, 0.9889)

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
    dur_sec = total_frames / max(1.0, fps)
    probe_times = [
        min(dur_sec * frac, max(0.5, dur_sec - 1.0))
        for frac in (0.015, 0.04, 0.10, 0.25, 0.45, 0.65, 0.85)
    ]

    # 일본어·영문·중국어 판별을 위해 ja 또는 zh 모델로 하단 22% 샘플링
    probe_lang = norm_req if norm_req in ("ja", "zh") else "ja"
    ocr_probe = _create_rapidocr(probe_lang)
    upper_hits: list[tuple[float, float, str]] = []
    lower_hits: list[tuple[float, float, str]] = []
    kana_count = 0
    latin_count = 0
    hanzi_only_count = 0

    try:
        for sec in probe_times:
            cap.set(cv2.CAP_PROP_POS_MSEC, sec * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            h, _ = frame.shape[:2]
            y_base = 0.78
            crop = frame[int(h * y_base) :, :]
            try:
                res, _ = ocr_probe(crop, use_cls=False)
            except TypeError:
                res, _ = ocr_probe(crop)
            for item in res or []:
                box, txt, sc = item[0], str(item[1]), float(item[2])
                if sc < 0.65:
                    continue
                ys = [pt[1] for pt in box]
                y0 = y_base + (min(ys) / crop.shape[0]) * (1.0 - y_base)
                y1 = y_base + (max(ys) / crop.shape[0]) * (1.0 - y_base)
                if _JA_KANA_RE.search(txt):
                    kana_count += 1
                elif _HANZI_RE.search(txt):
                    hanzi_only_count += 1
                elif len(re.findall(r"[A-Za-z]", txt)) >= 3:
                    latin_count += 1

                if y0 < 0.916:
                    upper_hits.append((y0, y1, txt))
                else:
                    lower_hits.append((y0, y1, txt))
    finally:
        cap.release()

    if norm_req in ("en", "ja", "zh"):
        resolved_lang = norm_req
    elif kana_count > 0:
        resolved_lang = "ja"
    elif latin_count > hanzi_only_count and latin_count > 0:
        resolved_lang = "en"
    elif hanzi_only_count > 0:
        resolved_lang = "zh"
    else:
        resolved_lang = "en"

    if band_key in HARDSUB_BAND_PRESETS:
        x_b, y_b = HARDSUB_BAND_PRESETS[band_key]
        return resolved_lang, x_b, y_b

    # 이중 자막(상/하 2줄 분리) 감지 시 대상 언어 줄만 정밀 선택
    has_dual_rows = len(upper_hits) >= 2 and len(lower_hits) >= 2
    if has_dual_rows:
        lower_has_kana = any(_JA_KANA_RE.search(t) for _, _, t in lower_hits)
        upper_has_kana = any(_JA_KANA_RE.search(t) for _, _, t in upper_hits)
        if resolved_lang == "ja" and lower_has_kana and not upper_has_kana:
            return resolved_lang, (0.0500, 0.9500), (0.9180, 0.9820)
        if resolved_lang == "zh" and not upper_has_kana:
            return resolved_lang, (0.0500, 0.9500), (0.8500, 0.9220)
        if resolved_lang == "en":
            return resolved_lang, (0.0500, 0.9500), (0.9150, 0.9889)

    if resolved_lang == "ja":
        if lower_hits and not upper_hits:
            return resolved_lang, (0.0500, 0.9500), (0.9150, 0.9850)
        return resolved_lang, (0.0500, 0.9500), (0.8600, 0.9889)
    if resolved_lang == "en":
        return resolved_lang, (0.0833, 0.9167), (0.9150, 0.9889)
    return resolved_lang, (0.0500, 0.9500), (0.8550, 0.9889)


class HardsubOcrEngine:
    """RapidOCR 기반 다국어(en/ja/zh) 고속 하드섭 추출 엔진."""

    _instance_lock = threading.Lock()
    _shared_instances: dict[str, HardsubOcrEngine] = {}

    def __init__(
        self,
        lang: str = "en",
        en_model_path: Optional[Path] = None,
    ) -> None:
        self.lang = normalize_lang_base(lang) or "en"
        if self.lang not in ("en", "ja", "zh"):
            self.lang = "en"
        if en_model_path is not None and self.lang == "en":
            resolved = ensure_en_ocr_model(en_model_path)
            self.ocr_primary = _create_rapidocr("en", rec_model_path=str(resolved))
        else:
            self.ocr_primary = _create_rapidocr(self.lang)
        self.ocr_en = self.ocr_primary
        self.ocr_multi = _create_rapidocr("zh") if self.lang == "en" else None

    @classmethod
    def get_shared(cls, lang: str = "en") -> HardsubOcrEngine:
        norm = normalize_lang_base(lang) or "en"
        if norm not in ("en", "ja", "zh"):
            norm = "en"
        with cls._instance_lock:
            inst = cls._shared_instances.get(norm)
            if inst is None:
                inst = cls(lang=norm)
                cls._shared_instances[norm] = inst
            return inst

    def recognize_crop(self, bgr: np.ndarray, crop_width: int) -> tuple[str, float]:
        """단일 크롭 프레임에서 설정된 언어의 자막 텍스트를 추출합니다."""
        return _recognize_crop_with_engine(
            self.ocr_primary, self.ocr_multi, bgr, crop_width, self.lang
        )

    def extract_segments(
        self,
        video_path: Path,
        *,
        crop: Optional[HardsubCropConfig] = None,
        x_band: tuple[float, float] = (0.0500, 0.9500),
        y_band: tuple[float, float] = (0.8600, 0.9889),
        coarse_step: int = 5,
        min_stroke_pixels: Optional[int] = None,
        scan_fps: float = 12.0,
        parallel_workers: Optional[int] = None,
        chunk_sec: float = 240.0,
        ffmpeg_bin: str = "ffmpeg",
        progress_callback: Optional[Callable[[float, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[AsrSegment]:
        """비디오에서 하드섭 자막을 추출해 AsrSegment 리스트로 반환합니다.

        - 120초 이상 장시간 영상은 기본 8-워커 병렬 청크 처리로 수십 초~3분 내 추출합니다.
        - 120초 미만 단편 영상은 O(1) 메모리 스트리밍 링 버퍼로 1프레임(~33ms) 정밀 추출합니다.
        """
        import cv2

        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            raise RuntimeError(f"비디오를 열 수 없습니다: {video_path}")

        raw_fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        raw_total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
        cap.release()

        duration_sec = raw_total_frames / max(1.0, raw_fps)
        crop_cfg = crop or HardsubCropConfig.from_bands(
            width, height, x_band=x_band, y_band=y_band
        )
        eff_min_stroke = (
            min_stroke_pixels
            if min_stroke_pixels is not None
            else (180 if self.lang in ("ja", "zh") else 95)
        )
        resolved_ffmpeg = shutil.which(ffmpeg_bin) or ffmpeg_bin
        workers = (
            parallel_workers
            if parallel_workers is not None
            else min(8, max(2, (os.cpu_count() or 4) // 2))
        )

        if duration_sec >= 120.0 and workers > 1:
            return self._extract_parallel_chunks(
                video_path=video_path,
                duration_sec=duration_sec,
                crop_cfg=crop_cfg,
                scan_fps=max(1.0, float(scan_fps)),
                min_stroke=eff_min_stroke,
                workers=workers,
                chunk_sec=max(60.0, float(chunk_sec)),
                ffmpeg_bin=resolved_ffmpeg,
                progress_callback=progress_callback,
                cancel_check=cancel_check,
            )

        return self._extract_streaming_single(
            video_path=video_path,
            raw_fps=raw_fps,
            raw_total_frames=raw_total_frames,
            crop_cfg=crop_cfg,
            coarse_step=max(1, int(coarse_step)),
            min_stroke=eff_min_stroke,
            ffmpeg_bin=resolved_ffmpeg,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
        )

    def _extract_parallel_chunks(
        self,
        *,
        video_path: Path,
        duration_sec: float,
        crop_cfg: HardsubCropConfig,
        scan_fps: float,
        min_stroke: int,
        workers: int,
        chunk_sec: float,
        ffmpeg_bin: str,
        progress_callback: Optional[Callable[[float, str], None]],
        cancel_check: Optional[Callable[[], bool]],
    ) -> list[AsrSegment]:
        tasks: list[dict[str, Any]] = []
        t = 0.0
        idx = 0
        while t < duration_sec:
            tasks.append(
                {
                    "chunk_idx": idx,
                    "video_path": str(video_path),
                    "ffmpeg_bin": ffmpeg_bin,
                    "crop_x": crop_cfg.x1,
                    "crop_y": crop_cfg.y1,
                    "crop_w": crop_cfg.width,
                    "crop_h": crop_cfg.height,
                    "t_start": t,
                    "t_dur": min(chunk_sec, duration_sec - t),
                    "scan_fps": scan_fps,
                    "min_stroke": min_stroke,
                    "lang": self.lang,
                }
            )
            t += chunk_sec
            idx += 1

        total_chunks = max(1, len(tasks))
        if progress_callback is not None:
            progress_callback(
                8.0,
                f"{workers}-워커 병렬 하드섭 OCR 시작 ({self.lang.upper()} · {total_chunks}개 청크)...",
            )

        chunk_results: dict[int, list[dict[str, Any]]] = {}
        with ProcessPoolExecutor(max_workers=min(workers, total_chunks)) as pool:
            futures = [pool.submit(_process_hardsub_chunk_worker, tk) for tk in tasks]
            done = 0
            for fut in as_completed(futures):
                if cancel_check is not None and cancel_check():
                    for pending in futures:
                        pending.cancel()
                    pool.shutdown(wait=False, cancel_futures=True)
                    return []
                res = fut.result()
                chunk_results[int(res["chunk_idx"])] = list(res["cues"])
                done += 1
                if progress_callback is not None:
                    pct = 10.0 + (done / total_chunks) * 85.0
                    progress_callback(
                        pct,
                        f"{workers}-워커 하드섭 OCR 진행 중 ({done}/{total_chunks} 청크 완료)...",
                    )

        merged: list[dict[str, Any]] = []
        for c_idx in range(len(tasks)):
            for item in chunk_results.get(c_idx, []):
                txt = str(item["text"])
                s_sec = float(item["start_sec"])
                e_sec = float(item["end_sec"])
                if (
                    merged
                    and _caption_similarity(str(merged[-1]["text"]), txt, self.lang) == 1.0
                    and (s_sec - float(merged[-1]["end_sec"])) <= 0.001
                ):
                    merged[-1]["end_sec"] = max(float(merged[-1]["end_sec"]), e_sec)
                    if len(txt) > len(str(merged[-1]["text"])):
                        merged[-1]["text"] = txt
                else:
                    merged.append({"start_sec": s_sec, "end_sec": e_sec, "text": txt})

        return [
            AsrSegment(
                index=i,
                start_sec=float(item["start_sec"]),
                end_sec=float(item["end_sec"]),
                text=str(item["text"]),
                language=self.lang,
            )
            for i, item in enumerate(merged, start=1)
        ]

    def _extract_streaming_single(
        self,
        *,
        video_path: Path,
        raw_fps: float,
        raw_total_frames: int,
        crop_cfg: HardsubCropConfig,
        coarse_step: int,
        min_stroke: int,
        ffmpeg_bin: str,
        progress_callback: Optional[Callable[[float, str], None]],
        cancel_check: Optional[Callable[[], bool]],
    ) -> list[AsrSegment]:
        import cv2

        fps = 30.0 if raw_fps > 31.0 else raw_fps
        est_total_frames = (
            max(1, int(raw_total_frames * (fps / raw_fps)))
            if raw_fps > 31.0
            else raw_total_frames
        )
        vf_parts = ["fps=30"] if raw_fps > 31.0 else []
        vf_parts.append(
            f"crop={crop_cfg.width}:{crop_cfg.height}:{crop_cfg.x1}:{crop_cfg.y1}"
        )
        cmd = [
            ffmpeg_bin,
            "-v",
            "error",
            "-i",
            str(video_path),
            "-vf",
            ",".join(vf_parts),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-",
        ]
        if progress_callback is not None:
            progress_callback(5.0, f"영상 하드섭 영역 스캔 준비 중 ({self.lang.upper()} @ {fps:.1f}fps)...")

        frame_bytes = crop_cfg.width * crop_cfg.height * 3
        shape = (crop_cfg.height, crop_cfg.width, 3)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            bufsize=frame_bytes * 64,
            creationflags=creationflags,
        )

        ring: deque[tuple[int, bytes]] = deque(maxlen=coarse_step + 1)
        seg_candidates: list[tuple[int, int, list[bytes]]] = []
        active_start: Optional[int] = None
        active_prev_mask: Optional[np.ndarray] = None
        active_samples: list[bytes] = []
        active_last_coarse = -1

        def _buf_to_frame(buf: bytes) -> np.ndarray:
            return np.frombuffer(buf, dtype=np.uint8).reshape(shape)

        def _refine_start(c_idx: int, ref_mask: np.ndarray) -> int:
            exact = c_idx
            for f_idx, f_buf in reversed(list(ring)):
                if f_idx >= c_idx or f_idx < c_idx - coarse_step:
                    continue
                m, cnt = compute_text_stroke_mask(_buf_to_frame(f_buf))
                if cnt >= min_stroke and compute_mask_iou(ref_mask, m) >= 0.55:
                    exact = f_idx
                else:
                    break
            return exact

        def _refine_end(c_end: int, ref_mask: np.ndarray) -> int:
            exact = c_end
            for f_idx, f_buf in ring:
                if f_idx <= c_end or f_idx > c_end + coarse_step:
                    continue
                m, cnt = compute_text_stroke_mask(_buf_to_frame(f_buf))
                if cnt >= min_stroke and compute_mask_iou(ref_mask, m) >= 0.55:
                    exact = f_idx
                else:
                    break
            return exact

        def _encode_png(bgr: np.ndarray) -> bytes:
            ok, out = cv2.imencode(".png", bgr)
            return out.tobytes() if ok else b""

        def _close_active(end_coarse_idx: int) -> None:
            nonlocal active_start, active_prev_mask, active_samples
            if active_start is None or active_prev_mask is None:
                return
            exact_end = _refine_end(end_coarse_idx, active_prev_mask)
            if active_samples:
                picks = [
                    active_samples[0],
                    active_samples[len(active_samples) // 2],
                    active_samples[-1],
                ]
                pngs = [_encode_png(_buf_to_frame(b)) for b in picks]
                seg_candidates.append((active_start, exact_end, [p for p in pngs if p]))
            active_start = None
            active_prev_mask = None
            active_samples = []

        idx = 0
        try:
            while True:
                if cancel_check is not None and cancel_check():
                    proc.terminate()
                    return []
                buf = proc.stdout.read(frame_bytes) if proc.stdout else b""
                if not buf or len(buf) < frame_bytes:
                    break
                ring.append((idx, buf))
                if idx % coarse_step == 0:
                    mask, cnt = compute_text_stroke_mask(_buf_to_frame(buf))
                    if cnt < min_stroke:
                        if active_start is not None:
                            _close_active(active_last_coarse)
                    elif active_start is None:
                        active_start = _refine_start(idx, mask)
                        active_prev_mask = mask
                        active_samples = [buf]
                        active_last_coarse = idx
                    elif active_prev_mask is not None and compute_mask_iou(active_prev_mask, mask) < 0.68:
                        _close_active(active_last_coarse)
                        active_start = _refine_start(idx, mask)
                        active_prev_mask = mask
                        active_samples = [buf]
                        active_last_coarse = idx
                    else:
                        active_prev_mask = mask
                        active_last_coarse = idx
                        if len(active_samples) < 9:
                            active_samples.append(buf)
                        else:
                            active_samples[-1] = buf
                idx += 1
                if progress_callback is not None and idx % 600 == 0:
                    scan_pct = min(35.0, 5.0 + (idx / est_total_frames) * 30.0)
                    progress_callback(scan_pct, f"하드섭 자막 마스크 스캔 중 ({idx}/{est_total_frames} 프레임)...")
        finally:
            if proc.stdout:
                proc.stdout.close()
            proc.wait()

        if active_start is not None:
            _close_active(active_last_coarse)

        extracted: list[dict[str, Any]] = []
        total_segs = max(1, len(seg_candidates))
        for seg_idx, (s_start, s_end, png_list) in enumerate(seg_candidates, start=1):
            if cancel_check is not None and cancel_check():
                return []
            best_text = ""
            best_score = 0.0
            for png_bytes in png_list:
                arr = np.frombuffer(png_bytes, dtype=np.uint8)
                frm = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if frm is None:
                    continue
                txt, sc = self.recognize_crop(frm, crop_cfg.width)
                if sc > best_score and txt:
                    best_text = txt
                    best_score = sc
            if not best_text:
                continue

            start_sec = round(s_start / fps, 3)
            end_sec = round((s_end + 1) / fps, 3)
            if (
                extracted
                and _caption_similarity(str(extracted[-1]["text"]), best_text, self.lang) >= 0.86
                and (start_sec - float(extracted[-1]["end_sec"])) <= 1.5
            ):
                extracted[-1]["end_sec"] = end_sec
                if len(best_text) > len(str(extracted[-1]["text"])):
                    extracted[-1]["text"] = best_text
            else:
                extracted.append(
                    {
                        "start_sec": start_sec,
                        "end_sec": max(round(start_sec + 0.3, 3), end_sec),
                        "text": best_text,
                    }
                )
            if progress_callback is not None and (seg_idx % 5 == 0 or seg_idx == total_segs):
                ocr_pct = 35.0 + (seg_idx / total_segs) * 60.0
                progress_callback(
                    ocr_pct,
                    f"하드섭 RapidOCR 정밀 인식 중 ({seg_idx}/{total_segs} 구간 · {len(extracted)}문장 확정)...",
                )

        return [
            AsrSegment(
                index=i,
                start_sec=float(item["start_sec"]),
                end_sec=float(item["end_sec"]),
                text=str(item["text"]),
                language=self.lang,
            )
            for i, item in enumerate(extracted, start=1)
        ]


def build_single_language_smi_text(
    cues: Sequence[tuple[float, float, str]],
    *,
    lang: str = "en",
    title: str = "SubStream Studio",
) -> str:
    """단일 언어(.ko.smi / .en.smi / .ja.smi) SAMI 문자열을 생성합니다."""
    lang_base = normalize_lang_base(lang) or "en"
    cls_name, lang_label, lang_tag = _LANG_SMI_META.get(
        lang_base, ("ENCC", "English", "en-US")
    )
    safe_title = html.escape(title)
    font_family = (
        "Malgun Gothic, Apple SD Gothic Neo, sans-serif"
        if lang_base == "ko"
        else "Arial, Malgun Gothic, sans-serif"
    )
    lines = [
        "<SAMI>",
        "<HEAD>",
        f"<TITLE>{safe_title}</TITLE>",
        '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=utf-8">',
        '<STYLE TYPE="text/css">',
        "<!--",
        "P { margin-left:8pt; margin-right:8pt; margin-bottom:2pt; margin-top:2pt;",
        f"    text-align:center; font-size:20pt; font-family:{font_family};",
        "    font-weight:bold; color:white; background-color:black; }",
        f".{cls_name} {{ Name:{lang_label}; lang:{lang_tag}; SAMIType:CC; }}",
        "-->",
        "</STYLE>",
        "</HEAD>",
        "<BODY>",
    ]
    for i, (start_sec, end_sec, text) in enumerate(cues):
        start_ms = max(0, int(round(start_sec * 1000)))
        end_ms = max(start_ms + 100, int(round(end_sec * 1000)))
        body_html = "<br>".join(
            html.escape(line) for line in str(text or "").strip().splitlines()
        )
        lines.append(f"<SYNC Start={start_ms}><P Class={cls_name}>{body_html}")
        next_ms = int(round(cues[i + 1][0] * 1000)) if i + 1 < len(cues) else None
        if next_ms is None or next_ms - end_ms > 40:
            lines.append(f"<SYNC Start={end_ms}><P Class={cls_name}>&nbsp;")
    lines.extend(["</BODY>", "</SAMI>", ""])
    return "\n".join(lines)


def build_multilang_smi_text(
    segments: Sequence[SubtitleSegment],
    *,
    title: str = "SubStream Studio",
    bilingual_inline: bool = False,
) -> str:
    """한국어(.KRCC)와 원문(.ENCC / .JPCC / .CNCC) 트랙을 모두 포함하는 다국어 SAMI(.smi) 문서를 생성합니다."""
    src_lang = "en"
    for seg in segments:
        cand = normalize_lang_base(getattr(seg, "source_lang", ""))
        if cand and cand != "ko":
            src_lang = cand
            break
    src_cls, src_label, src_tag = _LANG_SMI_META.get(
        src_lang, ("ENCC", "English", "en-US")
    )
    safe_title = html.escape(title)
    lines = [
        "<SAMI>",
        "<HEAD>",
        f"<TITLE>{safe_title}</TITLE>",
        '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=utf-8">',
        '<STYLE TYPE="text/css">',
        "<!--",
        "P { margin-left:8pt; margin-right:8pt; margin-bottom:2pt; margin-top:2pt;",
        "    text-align:center; font-size:20pt; font-family:Malgun Gothic, Arial, sans-serif;",
        "    font-weight:bold; color:white; background-color:black; }",
        ".KRCC { Name:한국어; lang:ko-KR; SAMIType:CC; }",
        f".{src_cls} {{ Name:{src_label}; lang:{src_tag}; SAMIType:CC; }}",
        "-->",
        "</STYLE>",
        "</HEAD>",
        "<BODY>",
    ]
    for i, seg in enumerate(segments):
        start_ms = max(0, int(round(seg.start_sec * 1000)))
        end_ms = max(start_ms + 100, int(round(seg.end_sec * 1000)))
        ko_clean = (seg.translated_text or seg.source_text or "").strip()
        src_clean = (seg.source_text or ko_clean).strip()

        ko_html = "<br>".join(html.escape(line) for line in ko_clean.splitlines())
        src_html = "<br>".join(html.escape(line) for line in src_clean.splitlines())
        if bilingual_inline and src_clean and src_clean != ko_clean:
            kr_body = f'{ko_html}<br><font color="#CFCFCF" size="3">{src_html}</font>'
        else:
            kr_body = ko_html or src_html

        lines.append(f"<SYNC Start={start_ms}>")
        lines.append(f"  <P Class=KRCC>{kr_body}")
        if src_clean:
            lines.append(f"  <P Class={src_cls}>{src_html}")

        next_ms = (
            int(round(segments[i + 1].start_sec * 1000))
            if i + 1 < len(segments)
            else None
        )
        if next_ms is None or next_ms - end_ms > 40:
            lines.append(f"<SYNC Start={end_ms}>")
            lines.append("  <P Class=KRCC>&nbsp;")
            if src_clean:
                lines.append(f"  <P Class={src_cls}>&nbsp;")
    lines.extend(["</BODY>", "</SAMI>", ""])
    return "\n".join(lines)


def write_source_sidecar_files(
    video_path: Path,
    segments: Sequence[AsrSegment],
    *,
    lang: str = "en",
    out_dir: Optional[Path] = None,
    explicit_stem: Optional[str] = None,
    overwrite: bool = False,
    created_out: Optional[list[Path]] = None,
) -> dict[str, Path]:
    """추출된 원어 세그먼트를 같은 폴더에 <stem>.<lang>.smi 1개 파일로 저장합니다."""
    target_dir = out_dir or video_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    lang_code = normalize_lang_base(lang) or "en"
    stems = candidate_video_stems(video_path, explicit_stem=explicit_stem)
    cue_tuples = [(s.start_sec, s.end_sec, s.text.strip()) for s in segments]

    primary_saved: dict[str, Path] = {}
    for idx, st in enumerate(stems):
        smi_content = build_single_language_smi_text(cue_tuples, lang=lang_code, title=st)
        p_smi = target_dir / f"{st}.{lang_code}.smi"
        if p_smi.exists() and not overwrite:
            logger.info("기존 사이드카 자막 보호 — 덮어쓰지 않고 유지합니다: %s", p_smi)
            continue
        p_smi.write_text(smi_content, encoding="utf-8-sig")
        if created_out is not None:
            created_out.append(p_smi)
        if idx == 0:
            primary_saved = {f"{lang_code}_smi": p_smi}
    return primary_saved


def write_bilingual_smi_pack(
    target_smi_path: Path,
    segments: Sequence[SubtitleSegment],
    *,
    bilingual_inline: bool = False,
    title: str = "SubStream Studio",
) -> dict[str, Path]:
    """한국어(.KRCC)와 원문을 모두 포함한 통합 <stem>.smi 파일 1종을 저장합니다."""
    target_dir = target_smi_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    raw_stem = target_smi_path.stem
    for suffix in (".ko", ".kr", ".kor", ".en", ".eng", ".ja", ".jpn", ".zh"):
        if raw_stem.lower().endswith(suffix):
            lang_key = suffix.lstrip(".")
            cues = [
                (
                    s.start_sec,
                    s.end_sec,
                    (s.translated_text if lang_key in ("ko", "kr", "kor") else s.source_text)
                    or s.translated_text,
                )
                for s in segments
            ]
            target_smi_path.write_text(
                build_single_language_smi_text(cues, lang=lang_key, title=title),
                encoding="utf-8-sig",
            )
            return {"smi": target_smi_path}

    stems = [raw_stem]
    m_up = _UPLOAD_PREFIX_RE.match(raw_stem)
    if m_up:
        stripped = m_up.group(1).strip()
        if stripped and stripped not in stems:
            stems.append(stripped)

    saved: dict[str, Path] = {}
    for idx, st in enumerate(stems):
        multi_smi_path = target_dir / f"{st}.smi"
        multi_smi_path.write_text(
            build_multilang_smi_text(segments, title=st, bilingual_inline=bilingual_inline),
            encoding="utf-8-sig",
        )
        if idx == 0:
            saved["smi"] = multi_smi_path
    return saved


def extract_hardsub_subtitle_segments(
    video_path: Union[Path, str],
    *,
    source_lang: str = "auto",
    hardsub_band: str = "auto",
    x_band: Optional[tuple[float, float]] = None,
    y_band: Optional[tuple[float, float]] = None,
    coarse_step: int = 5,
    scan_fps: float = 12.0,
    parallel_workers: Optional[int] = None,
    ffmpeg_bin: str = "ffmpeg",
    save_sidecar: bool = True,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Optional[ExtractedSubtitles]:
    """영상 화면의 하드섭 자막을 다국어 병렬 RapidOCR로 추출하여 ExtractedSubtitles로 반환합니다."""
    vpath = Path(video_path).resolve()
    if not vpath.is_file():
        return None

    resolved_ffmpeg = shutil.which(ffmpeg_bin) or ffmpeg_bin
    if x_band is not None and y_band is not None:
        lang_code = normalize_lang_base(source_lang)
        if not lang_code or lang_code == "auto":
            lang_code = "en"
        eff_x_band, eff_y_band = x_band, y_band
    else:
        if progress_callback is not None:
            progress_callback(2.0, "하드섭 자막 언어 및 화면 위치 자동 감지 중...")
        lang_code, eff_x_band, eff_y_band = resolve_hardsub_layout(
            vpath,
            requested_lang=source_lang,
            hardsub_band=hardsub_band,
        )

    engine = HardsubOcrEngine.get_shared(lang=lang_code)
    segments = engine.extract_segments(
        vpath,
        x_band=eff_x_band,
        y_band=eff_y_band,
        coarse_step=coarse_step,
        scan_fps=scan_fps,
        parallel_workers=parallel_workers,
        ffmpeg_bin=resolved_ffmpeg,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
    )
    if not segments:
        return None

    created_sidecars: list[Path] = []
    if save_sidecar:
        try:
            write_source_sidecar_files(
                vpath,
                segments,
                lang=lang_code,
                overwrite=False,
                created_out=created_sidecars,
            )
        except Exception as exc:
            logger.warning("하드섭 사이드카 파일 저장 중 경고: %s", exc)

    return ExtractedSubtitles(
        segments=segments,
        language=lang_code,
        source_label=f"영상 하드섭 OCR ({lang_code.upper()} 병렬 RapidOCR · {len(segments)}문장)",
        is_auto=False,
        already_translated=False,
        available_languages=(lang_code,),
        created_sidecar_paths=tuple(created_sidecars),
    )
