"""영상 화면에 박힌 자체 하드섭(Hardcoded Subtitle) 30fps RapidOCR 추출 및 다국어 SMI/TXT 생성 모듈.

주요 기능:
1. FFmpeg rawvideo 파이프와 텍스트 윤곽선(흰색 글자 + 어두운 외곽선) 마스크 기반 고속 프레임 변화 감지
2. 1프레임 단위(30fps 기준 ~33ms) 정밀 시작/종료 시점(Onset/Offset) 역추적
3. RapidOCR (PP-OCRv4 Det + PP-OCRv3 En Rec) 다중 프레임 투표를 통한 고신뢰도 영문 자막 인식
4. 한/중/영 혼용 자막(예: '*赤胆忠心咒 Fidelius Charm*')에서 영문 부분만 정밀 분리 및 화면 외곽 배경 노이즈 배제
5. 추출 즉시 같은 폴더에 <stem>.en.txt (HH:MM:SS.mmm\\tTEXT), <stem>.en.smi, <stem>.en.srt 자동 저장
6. 한국어 번역 완료 시 같은 폴더에 <stem>.smi(통합), <stem>.ko.smi(한국어 전용), <stem>.en.smi(영어 전용), <stem>.ko.txt 일괄 저장
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import html
import logging
from pathlib import Path
import re
import shutil
import subprocess
import threading
import urllib.request
from typing import Any, Callable, Iterable, Optional, Sequence, Union

import numpy as np

from core.domain.models import AsrSegment, SubtitleSegment
from core.infra.subtitle.extractor import ExtractedSubtitles, normalize_lang_base

logger = logging.getLogger(__name__)

DEFAULT_EN_MODEL_URL = (
    "https://huggingface.co/SWHL/RapidOCR/resolve/main/PP-OCRv3/en_PP-OCRv3_rec_infer.onnx"
)
APP_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_EN_MODEL_CACHE = (
    APP_ROOT / "data" / "runtime" / "models" / "en_PP-OCRv3_rec_infer.onnx"
)
_UPLOAD_PREFIX_RE = re.compile(r"^[0-9a-f]{8}_(.+)$", re.IGNORECASE)

_LANG_SMI_META: dict[str, tuple[str, str, str]] = {
    "ko": ("KRCC", "한국어", "ko-KR"),
    "en": ("ENCC", "English", "en-US"),
    "ja": ("JPCC", "日本語", "ja-JP"),
    "zh": ("CNCC", "中文", "zh-CN"),
}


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
        x_band: tuple[float, float] = (0.0833, 0.9167),
        y_band: tuple[float, float] = (0.9150, 0.9889),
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


def ensure_en_ocr_model(model_path: Path = DEFAULT_EN_MODEL_CACHE) -> Path:
    """영문 전용 PP-OCRv3 ONNX 모델이 없으면 자동 다운로드하여 캐싱합니다."""
    if model_path.is_file() and model_path.stat().st_size > 1_000_000:
        return model_path
    model_path.parent.mkdir(parents=True, exist_ok=True)
    logger.info("영문 OCR 모델 다운로드 중: %s -> %s", DEFAULT_EN_MODEL_URL, model_path)
    urllib.request.urlretrieve(DEFAULT_EN_MODEL_URL, str(model_path))
    return model_path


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


_ALLOWED_VOWELLESS_TOKENS = {"MR", "MRS", "MS", "DR", "ST", "HM", "HMM", "SHH", "TV"}
_GIBBERISH_BIGRAM_RE = re.compile(
    r"(?:JX|XJ|PJ|XH|HX|FII|JVU|XWP|MCJ|FYL|TPJ|JVL|XUJ|FXJ|ZAV|UFY|PXL)"
)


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


def _caption_similarity(a: str, b: str) -> float:
    na = re.sub(r"[^A-Z0-9]", "", a.upper())
    nb = re.sub(r"[^A-Z0-9]", "", b.upper())
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


class HardsubOcrEngine:
    """RapidOCR 기반 30fps 하드섭 추출 엔진 (싱글톤 재사용 지원)."""

    _instance_lock = threading.Lock()
    _shared_instance: Optional[HardsubOcrEngine] = None

    def __init__(self, en_model_path: Optional[Path] = None) -> None:
        from rapidocr_onnxruntime import RapidOCR

        resolved_model = ensure_en_ocr_model(en_model_path or DEFAULT_EN_MODEL_CACHE)
        self.ocr_en = RapidOCR(rec_model_path=str(resolved_model))
        self.ocr_multi = RapidOCR()

    @classmethod
    def get_shared(cls) -> HardsubOcrEngine:
        with cls._instance_lock:
            if cls._shared_instance is None:
                cls._shared_instance = cls()
            return cls._shared_instance

    def recognize_crop(self, bgr: np.ndarray, crop_width: int) -> tuple[str, float]:
        """단일 크롭 프레임에서 중앙 정렬된 영문 자막을 추출합니다."""
        import cv2

        padded = cv2.copyMakeBorder(
            bgr, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=(0, 0, 0)
        )
        res, _ = self.ocr_en(padded)
        if not res:
            return "", 0.0

        center_x = (crop_width + 48) / 2.0
        max_offset = crop_width * 0.16

        valid_parts: list[tuple[float, str, float]] = []
        multi_res_cache: Optional[list[Any]] = None
        for item in res:
            box, raw_txt, score = item[0], str(item[1]), float(item[2])
            xs = [pt[0] for pt in box]
            ys = [pt[1] for pt in box]
            box_cx = (min(xs) + max(xs)) / 2.0
            box_cy = (min(ys) + max(ys)) / 2.0

            if abs(box_cx - center_x) > max_offset:
                continue
            if score < 0.65:
                continue

            cleaned_txt = raw_txt
            if score < 0.90:
                if multi_res_cache is None:
                    multi_res_cache, _ = self.ocr_multi(padded)
                if multi_res_cache:
                    for m_item in multi_res_cache:
                        m_txt = str(m_item[1])
                        if re.search(r"[\u4e00-\u9fff]", m_txt) and re.search(
                            r"[A-Za-z]{3,}", m_txt
                        ):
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
                valid_parts.append((box_cy, norm, score))

        if not valid_parts:
            return "", 0.0

        if len(valid_parts) > 1 and max(p[2] for p in valid_parts) >= 0.85:
            valid_parts = [
                p
                for p in valid_parts
                if p[2] >= 0.80 or len(re.findall(r"[A-Z]", p[1])) > 4
            ]

        valid_parts.sort(key=lambda x: x[0])
        if len(valid_parts) >= 2 and (valid_parts[-1][0] - valid_parts[0][0]) >= 12.0:
            if multi_res_cache is None:
                multi_res_cache, _ = self.ocr_multi(padded)
            if multi_res_cache and any(
                re.search(r"[\u4e00-\u9fff]", str(m_item[1]))
                for m_item in multi_res_cache
            ):
                valid_parts = [valid_parts[-1]]

        merged = " ".join(p[1] for p in valid_parts)
        avg_score = sum(p[2] for p in valid_parts) / len(valid_parts)
        return merged, avg_score

    def extract_segments(
        self,
        video_path: Path,
        *,
        crop: Optional[HardsubCropConfig] = None,
        x_band: tuple[float, float] = (0.0833, 0.9167),
        y_band: tuple[float, float] = (0.9150, 0.9889),
        coarse_step: int = 5,
        min_stroke_pixels: int = 95,
        ffmpeg_bin: str = "ffmpeg",
        progress_callback: Optional[Callable[[float, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[AsrSegment]:
        """비디오에서 30fps 하드섭 영문 자막을 추출해 AsrSegment 리스트로 반환합니다."""
        import cv2

        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            raise RuntimeError(f"비디오를 열 수 없습니다: {video_path}")

        raw_fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        raw_total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
        cap.release()

        fps = 30.0 if raw_fps > 31.0 else raw_fps
        est_total_frames = (
            max(1, int(raw_total_frames * (fps / raw_fps)))
            if raw_fps > 31.0
            else raw_total_frames
        )
        crop_cfg = crop or HardsubCropConfig.from_bands(
            width, height, x_band=x_band, y_band=y_band
        )
        resolved_ffmpeg = shutil.which(ffmpeg_bin) or ffmpeg_bin
        vf_parts = []
        if raw_fps > 31.0:
            vf_parts.append("fps=30")
        vf_parts.append(
            f"crop={crop_cfg.width}:{crop_cfg.height}:{crop_cfg.x1}:{crop_cfg.y1}"
        )
        vf = ",".join(vf_parts)
        cmd = [
            resolved_ffmpeg,
            "-v",
            "error",
            "-i",
            str(video_path),
            "-vf",
            vf,
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-",
        ]

        if progress_callback is not None:
            progress_callback(5.0, f"영상 하드섭 영역 스캔 준비 중 ({width}x{height} @ {fps:.1f}fps)...")

        frame_bytes = crop_cfg.width * crop_cfg.height * 3
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if hasattr(subprocess, "CREATE_NO_WINDOW")
            else 0
        )
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            bufsize=frame_bytes * 64,
            creationflags=creationflags,
        )

        all_frames: list[Optional[np.ndarray]] = []
        stroke_counts: list[int] = []
        keep_threshold = max(30, min_stroke_pixels // 2)
        try:
            while True:
                if cancel_check is not None and cancel_check():
                    proc.terminate()
                    return []
                buf = proc.stdout.read(frame_bytes) if proc.stdout else b""
                if not buf or len(buf) < frame_bytes:
                    break
                frame = np.frombuffer(buf, dtype=np.uint8).reshape(
                    (crop_cfg.height, crop_cfg.width, 3)
                )
                _, cnt = compute_text_stroke_mask(frame)
                all_frames.append(frame.copy() if cnt >= keep_threshold else None)
                stroke_counts.append(cnt)
                if (
                    progress_callback is not None
                    and len(all_frames) % 600 == 0
                ):
                    scan_pct = min(35.0, 5.0 + (len(all_frames) / est_total_frames) * 30.0)
                    progress_callback(
                        scan_pct,
                        f"하드섭 자막 마스크 스캔 중 ({len(all_frames)}/{est_total_frames} 프레임)...",
                    )
        finally:
            if proc.stdout:
                proc.stdout.close()
            proc.wait()

        total_frames = len(all_frames)
        if total_frames == 0:
            return []

        raw_segments: list[list[int]] = []
        current_seg: list[int] = []
        prev_mask: Optional[np.ndarray] = None

        for idx in range(0, total_frames, max(1, coarse_step)):
            if stroke_counts[idx] < min_stroke_pixels:
                if current_seg:
                    raw_segments.append(current_seg)
                    current_seg = []
                prev_mask = None
                continue

            mask, _ = compute_text_stroke_mask(all_frames[idx])
            if prev_mask is not None and compute_mask_iou(prev_mask, mask) < 0.68:
                if current_seg:
                    raw_segments.append(current_seg)
                current_seg = [idx]
            else:
                current_seg.append(idx)
            prev_mask = mask

        if current_seg:
            raw_segments.append(current_seg)

        extracted: list[dict[str, Any]] = []
        total_segs = max(1, len(raw_segments))
        for seg_idx, seg in enumerate(raw_segments, start=1):
            if cancel_check is not None and cancel_check():
                return []
            coarse_start, coarse_end = seg[0], seg[-1]
            mid_idx = seg[len(seg) // 2]
            ref_mask, _ = compute_text_stroke_mask(all_frames[mid_idx])

            exact_start = coarse_start
            for f in range(
                coarse_start - 1, max(-1, coarse_start - coarse_step - 1), -1
            ):
                if stroke_counts[f] >= min_stroke_pixels:
                    m, _ = compute_text_stroke_mask(all_frames[f])
                    if compute_mask_iou(ref_mask, m) >= 0.55:
                        exact_start = f
                    else:
                        break
                else:
                    break

            exact_end = coarse_end
            for f in range(
                coarse_end + 1, min(total_frames, coarse_end + coarse_step + 1)
            ):
                if stroke_counts[f] >= min_stroke_pixels:
                    m, _ = compute_text_stroke_mask(all_frames[f])
                    if compute_mask_iou(ref_mask, m) >= 0.55:
                        exact_end = f
                    else:
                        break
                else:
                    break

            sample_indices = sorted(
                {
                    exact_start + max(0, (exact_end - exact_start) // 4),
                    (exact_start + exact_end) // 2,
                    exact_end - max(0, (exact_end - exact_start) // 4),
                }
            )
            best_text = ""
            best_score = 0.0
            for s_idx in sample_indices:
                frm = all_frames[s_idx]
                if frm is None:
                    continue
                txt, sc = self.recognize_crop(frm, crop_cfg.width)
                if sc > best_score and txt:
                    best_text = txt
                    best_score = sc

            if not best_text:
                continue

            start_sec = round(exact_start / fps, 3)
            end_sec = round((exact_end + 1) / fps, 3)
            if (
                extracted
                and _caption_similarity(str(extracted[-1]["text"]), best_text) >= 0.86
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

            if progress_callback is not None and (
                seg_idx % 5 == 0 or seg_idx == total_segs
            ):
                ocr_pct = 35.0 + (seg_idx / total_segs) * 60.0
                progress_callback(
                    ocr_pct,
                    f"하드섭 RapidOCR 정밀 인식 중 ({seg_idx}/{total_segs} 구간 · {len(extracted)}문장 확정)...",
                )

        return [
            AsrSegment(
                index=idx,
                start_sec=float(item["start_sec"]),
                end_sec=float(item["end_sec"]),
                text=str(item["text"]),
                language="en",
            )
            for idx, item in enumerate(extracted, start=1)
        ]


def build_single_language_smi_text(
    cues: Sequence[tuple[float, float, str]],
    *,
    lang: str = "en",
    title: str = "SubStream Studio",
) -> str:
    """단일 언어(.ko.smi 또는 .en.smi) SAMI 문자열을 생성합니다."""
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
        next_ms = (
            int(round(cues[i + 1][0] * 1000)) if i + 1 < len(cues) else None
        )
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
    """한국어(.KRCC)와 원문(.ENCC 등) 트랙을 모두 포함하는 다국어 SAMI(.smi) 문서를 생성합니다."""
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
) -> dict[str, Path]:
    """추출된 원어(영문 등) 세그먼트를 같은 폴더에 <stem>.<lang>.smi 1개 파일로 저장합니다."""
    target_dir = out_dir or video_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    lang_code = normalize_lang_base(lang) or "en"
    stems = candidate_video_stems(video_path, explicit_stem=explicit_stem)
    cue_tuples = [(s.start_sec, s.end_sec, s.text.strip()) for s in segments]

    primary_saved: dict[str, Path] = {}
    for idx, st in enumerate(stems):
        smi_content = build_single_language_smi_text(cue_tuples, lang=lang_code, title=st)
        p_smi = target_dir / f"{st}.{lang_code}.smi"
        p_smi.write_text(smi_content, encoding="utf-8-sig")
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
    """한국어(.KRCC)와 원문(.ENCC 등)을 모두 포함한 통합 <stem>.smi 파일 1종을 저장합니다."""
    target_dir = target_smi_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    raw_stem = target_smi_path.stem
    # 이미 .ko.smi 나 .en.smi 같은 언어별 파일 경로로 호출된 경우에는 단일 파일만 기록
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
    source_lang: str = "en",
    x_band: tuple[float, float] = (0.0833, 0.9167),
    y_band: tuple[float, float] = (0.9388, 0.9889),
    coarse_step: int = 5,
    ffmpeg_bin: str = "ffmpeg",
    save_sidecar: bool = True,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Optional[ExtractedSubtitles]:
    """영상 화면의 하드섭 자막을 30fps RapidOCR로 추출하여 ExtractedSubtitles로 반환합니다."""
    vpath = Path(video_path).resolve()
    if not vpath.is_file():
        return None

    engine = HardsubOcrEngine.get_shared()
    segments = engine.extract_segments(
        vpath,
        x_band=x_band,
        y_band=y_band,
        coarse_step=coarse_step,
        ffmpeg_bin=ffmpeg_bin,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
    )
    if not segments:
        return None

    lang_code = normalize_lang_base(source_lang)
    if not lang_code or lang_code == "auto":
        lang_code = "en"

    if save_sidecar:
        try:
            write_source_sidecar_files(vpath, segments, lang=lang_code)
        except Exception as exc:
            logger.warning("하드섭 사이드카 파일 저장 중 경고: %s", exc)

    return ExtractedSubtitles(
        segments=segments,
        language=lang_code,
        source_label=f"영상 하드섭 OCR (RapidOCR 30fps · {len(segments)}문장)",
        is_auto=False,
        already_translated=False,
        available_languages=(lang_code,),
    )
