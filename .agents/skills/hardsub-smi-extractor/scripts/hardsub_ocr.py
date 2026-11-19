#!/usr/bin/env python3
"""하드섭(Hardcoded Subtitle) 30fps RapidOCR 자막 추출 및 타임스탬프 정렬 도구.

주요 기능:
1. FFmpeg rawvideo 파이프와 텍스트 윤곽선(흰색 글자 + 어두운 외곽선) 마스크를 활용한 고속 프레임 변화 감지
2. 스트리밍 링 버퍼 기반 1프레임 단위(30fps 기준 ~33ms) 정밀 시작/종료 시점(Onset/Offset) 역추적 (장시간 영상 OOM 방지)
3. RapidOCR 다중 프레임 투표를 통한 고신뢰도 자막 인식 (영어 PP-OCRv3 En / 일본어 PP-OCRv4 Ja 지원)
4. 한/중/영 혼용 자막 분리 및 화면 외곽 배경 노이즈 배제
5. .<lang>.txt (HH:MM:SS.mmm\\tTEXT), .<lang>.srt, .<lang>.smi, .cues.json 일괄 산출
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
import html
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.request
from typing import Callable, Iterable

import cv2
import numpy as np
from rapidocr_onnxruntime import RapidOCR

APP_ROOT = Path(__file__).resolve().parents[4]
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

_LANG_SMI_META: dict[str, tuple[str, str, str]] = {
    "en": ("ENCC", "English", "en-US"),
    "ja": ("JPCC", "日本語", "ja-JP"),
    "zh": ("CNCC", "中文", "zh-CN"),
}

_ALLOWED_VOWELLESS_TOKENS = {"MR", "MRS", "MS", "DR", "ST", "HM", "HMM", "SHH", "TV"}
_GIBBERISH_BIGRAM_RE = re.compile(
    r"(?:JX|XJ|PJ|XH|HX|FII|JVU|XWP|MCJ|FYL|TPJ|JVL|XUJ|FXJ|ZAV|UFY|PXL)"
)
_JA_CHAR_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff]")


@dataclass(slots=True)
class CropConfig:
    """영상 해상도 대비 자막 탐색 영역 설정."""

    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def width(self) -> int:
        return self.x2 - self.x1

    @property
    def height(self) -> int:
        return self.y2 - self.y1

    @classmethod
    def from_bands(
        cls,
        video_width: int,
        video_height: int,
        x_band: tuple[float, float] = (0.0833, 0.9167),
        y_band: tuple[float, float] = (0.9150, 0.9889),
    ) -> CropConfig:
        """비율(0.0~1.0) 대역으로부터 픽셀 단위 Crop 영역을 생성한다."""
        x1 = max(0, int(round(video_width * x_band[0])))
        x2 = min(video_width, int(round(video_width * x_band[1])))
        y1 = max(0, int(round(video_height * y_band[0])))
        y2 = min(video_height, int(round(video_height * y_band[1])))
        return cls(x1=x1, y1=y1, x2=x2, y2=y2)


@dataclass(slots=True)
class SubtitleCue:
    """정밀 타임스탬프와 원문 텍스트를 담는 자막 큐 도메인 객체."""

    index: int
    start_ms: int
    end_ms: int
    start_ts: str
    end_ts: str
    text: str
    lang: str = "en"


def format_timestamp_ms(ms: float) -> str:
    """밀리초를 HH:MM:SS.mmm 문자열로 변환한다."""
    total_ms = max(0, int(round(ms)))
    hours = total_ms // 3_600_000
    rem = total_ms % 3_600_000
    minutes = rem // 60_000
    rem %= 60_000
    seconds = rem // 1000
    millis = rem % 1000
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def format_srt_timestamp_ms(ms: float) -> str:
    """밀리초를 SRT 표준 타임스탬프(HH:MM:SS,mmm)로 변환한다."""
    return format_timestamp_ms(ms).replace(".", ",")


def _ensure_cached_file(url: str, path: Path, min_bytes: int, label: str) -> Path:
    """지정 경로에 캐시된 모델/사전 파일이 없으면 다운로드한다."""
    if path.is_file() and path.stat().st_size > min_bytes:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"[INFO] {label} 다운로드 중: {url} -> {path}")
    urllib.request.urlretrieve(url, str(path))
    return path


def ensure_en_ocr_model(model_path: Path = DEFAULT_EN_MODEL_CACHE) -> Path:
    """영문 전용 PP-OCRv3 ONNX 모델이 없으면 자동 다운로드하여 캐싱한다."""
    return _ensure_cached_file(
        DEFAULT_EN_MODEL_URL, model_path, 1_000_000, "영문 OCR 모델"
    )


def ensure_ja_ocr_models(
    model_path: Path = DEFAULT_JA_MODEL_CACHE,
    dict_path: Path = DEFAULT_JA_DICT_CACHE,
) -> tuple[Path, Path]:
    """일본어 전용 PP-OCRv4 ONNX 모델과 문자 사전이 없으면 자동 다운로드하여 캐싱한다."""
    rec = _ensure_cached_file(
        DEFAULT_JA_MODEL_URL, model_path, 1_000_000, "일본어 OCR 모델"
    )
    keys = _ensure_cached_file(
        DEFAULT_JA_DICT_URL, dict_path, 1_000, "일본어 OCR 사전"
    )
    return rec, keys


def compute_text_stroke_mask(bgr: np.ndarray) -> tuple[np.ndarray, int]:
    """밝은 글자 획과 어두운 외곽선이 공존하는 자막 픽셀만 추출한다."""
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
    """두 이진 자막 마스크 간 IoU(Intersection over Union)를 계산한다."""
    k = np.ones((3, 3), np.uint8)
    d1 = cv2.dilate(m1, k)
    d2 = cv2.dilate(m2, k)
    inter = int(np.logical_and(d1, d2).sum())
    union = int(np.logical_or(d1, d2).sum())
    return inter / union if union > 0 else 1.0


def normalize_english_text(raw: str) -> str:
    """OCR 결과에서 영문 자막 표준 형태를 정규화한다."""
    text = raw.strip()
    text = text.replace("0F", "OF").replace("0N", "ON").replace("T0", "TO")
    text = re.sub(r"[^A-Za-z0-9\s'.,!?*-]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.upper()


def is_valid_english_caption(text: str) -> bool:
    """유효한 영어 자막 라인인지 검증하며, 한자 라인이 영문 OCR에 오인식된 외계어 박스를 배제한다."""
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


def normalize_japanese_text(raw: str) -> str:
    """OCR 결과에서 일본어 자막 공백과 기호를 정규화한다."""
    text = re.sub(r"\s+", " ", raw.strip())
    # 일본어 문자 사이의 불필요한 단일 반각 공백은 축약
    text = re.sub(
        r"(?<=[\u3040-\u30ff\u4e00-\u9fff。、！？])\s+(?=[\u3040-\u30ff\u4e00-\u9fff。、！？])",
        "",
        text,
    )
    return text.strip()


def is_valid_japanese_caption(text: str) -> bool:
    """유효한 일본어 자막인지 검증해 단일 기호/배경 선분 오인식을 배제한다."""
    if not text:
        return False
    if _JA_CHAR_RE.search(text):
        return True
    return len(re.findall(r"[A-Za-z0-9]", text)) >= 2


def text_similarity(a: str, b: str, lang: str = "en") -> float:
    """두 자막 문자열의 정규화 유사도를 반환한다."""
    if lang == "ja":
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


def _encode_png(bgr: np.ndarray) -> bytes:
    """프레임 크롭 이미지를 메모리 절약형 PNG 바이트로 압축한다."""
    ok, buf = cv2.imencode(".png", bgr)
    return buf.tobytes() if ok else b""


def _decode_png(data: bytes) -> np.ndarray | None:
    """압축된 PNG 바이트를 BGR numpy 배열로 복원한다."""
    if not data:
        return None
    arr = np.frombuffer(data, dtype=np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR)


class HardsubOcrEngine:
    """RapidOCR 기반 30fps 다국어(en/ja) 하드섭 추출 엔진."""

    def __init__(
        self,
        lang: str = "en",
        en_model_path: Path | None = None,
        ja_model_path: Path | None = None,
        ja_dict_path: Path | None = None,
    ) -> None:
        self.lang = (lang or "en").lower()
        if self.lang == "ja":
            rec_path, dict_path = ensure_ja_ocr_models(
                ja_model_path or DEFAULT_JA_MODEL_CACHE,
                ja_dict_path or DEFAULT_JA_DICT_CACHE,
            )
            self.ocr_primary = RapidOCR(
                rec_model_path=str(rec_path), rec_keys_path=str(dict_path)
            )
            self.ocr_multi = None
        else:
            self.lang = "en"
            resolved_model = ensure_en_ocr_model(en_model_path or DEFAULT_EN_MODEL_CACHE)
            self.ocr_primary = RapidOCR(rec_model_path=str(resolved_model))
            self.ocr_multi = RapidOCR()

    def recognize_crop(self, bgr: np.ndarray, crop_width: int) -> tuple[str, float]:
        """단일 크롭 프레임에서 언어별 자막을 추출한다."""
        if self.lang == "ja":
            return self._recognize_crop_ja(bgr, crop_width)
        return self._recognize_crop_en(bgr, crop_width)

    def _recognize_crop_ja(self, bgr: np.ndarray, crop_width: int) -> tuple[str, float]:
        padded = cv2.copyMakeBorder(
            bgr, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=(0, 0, 0)
        )
        res, _ = self.ocr_primary(padded)
        if not res:
            return "", 0.0

        center_x = (crop_width + 48) / 2.0
        max_offset = crop_width * 0.42

        valid_parts: list[tuple[float, float, str, float]] = []
        for item in res:
            box, raw_txt, score = item[0], str(item[1]), float(item[2])
            xs = [pt[0] for pt in box]
            ys = [pt[1] for pt in box]
            box_cx = (min(xs) + max(xs)) / 2.0
            box_cy = (min(ys) + max(ys)) / 2.0

            if abs(box_cx - center_x) > max_offset:
                continue
            if score < 0.60:
                continue

            norm = normalize_japanese_text(raw_txt)
            if is_valid_japanese_caption(norm):
                valid_parts.append((round(box_cy / 16.0), min(xs), norm, score))

        if not valid_parts:
            return "", 0.0

        valid_parts.sort(key=lambda x: (x[0], x[1]))
        merged = " ".join(p[2] for p in valid_parts)
        merged = normalize_japanese_text(merged)
        avg_score = sum(p[3] for p in valid_parts) / len(valid_parts)
        return merged, avg_score

    def _recognize_crop_en(self, bgr: np.ndarray, crop_width: int) -> tuple[str, float]:
        padded = cv2.copyMakeBorder(
            bgr, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=(0, 0, 0)
        )
        res, _ = self.ocr_primary(padded)
        if not res:
            return "", 0.0

        center_x = (crop_width + 48) / 2.0
        max_offset = crop_width * 0.16

        valid_parts: list[tuple[float, str, float]] = []
        multi_res_cache: list[object] | None = None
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
            if score < 0.90 and self.ocr_multi is not None:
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

            norm = normalize_english_text(cleaned_txt)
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
        if (
            len(valid_parts) >= 2
            and (valid_parts[-1][0] - valid_parts[0][0]) >= 12.0
            and self.ocr_multi is not None
        ):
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

    def extract_from_video(
        self,
        video_path: Path,
        crop: CropConfig | None = None,
        coarse_step: int = 5,
        min_stroke_pixels: int = 95,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> list[SubtitleCue]:
        """스트리밍 링 버퍼를 사용해 장시간 비디오에서도 저메모리로 자막 큐를 추출한다."""
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            raise RuntimeError(f"비디오를 열 수 없습니다: {video_path}")

        raw_fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        raw_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
        cap.release()

        fps = 30.0 if raw_fps > 31.0 else raw_fps
        est_total = (
            max(1, int(raw_frames * (fps / raw_fps))) if raw_fps > 31.0 else raw_frames
        )
        crop_cfg = crop or CropConfig.from_bands(width, height)
        ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"
        vf_parts = []
        if raw_fps > 31.0:
            vf_parts.append("fps=30")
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

        step = max(1, coarse_step)
        frame_bytes = crop_cfg.width * crop_cfg.height * 3
        shape = (crop_cfg.height, crop_cfg.width, 3)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=frame_bytes * 64)

        ring: deque[tuple[int, bytes]] = deque(maxlen=step + 1)
        seg_candidates: list[tuple[int, int, list[bytes]]] = []

        active_start: int | None = None
        active_prev_mask: np.ndarray | None = None
        active_samples: list[bytes] = []
        active_last_coarse: int = -1

        def _buf_to_frame(buf: bytes) -> np.ndarray:
            return np.frombuffer(buf, dtype=np.uint8).reshape(shape)

        def _refine_start(coarse_idx: int, ref_mask: np.ndarray) -> int:
            exact = coarse_idx
            for f_idx, f_buf in reversed(list(ring)):
                if f_idx >= coarse_idx or f_idx < coarse_idx - step:
                    continue
                m, cnt = compute_text_stroke_mask(_buf_to_frame(f_buf))
                if cnt >= min_stroke_pixels and compute_mask_iou(ref_mask, m) >= 0.55:
                    exact = f_idx
                else:
                    break
            return exact

        def _refine_end(coarse_end_idx: int, ref_mask: np.ndarray) -> int:
            exact = coarse_end_idx
            for f_idx, f_buf in ring:
                if f_idx <= coarse_end_idx or f_idx > coarse_end_idx + step:
                    continue
                m, cnt = compute_text_stroke_mask(_buf_to_frame(f_buf))
                if cnt >= min_stroke_pixels and compute_mask_iou(ref_mask, m) >= 0.55:
                    exact = f_idx
                else:
                    break
            return exact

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
                pngs = [
                    _encode_png(_buf_to_frame(b)) for b in picks
                ]
                seg_candidates.append(
                    (active_start, exact_end, [p for p in pngs if p])
                )
            active_start = None
            active_prev_mask = None
            active_samples = []

        idx = 0
        try:
            while True:
                buf = proc.stdout.read(frame_bytes) if proc.stdout else b""
                if not buf or len(buf) < frame_bytes:
                    break
                ring.append((idx, buf))

                if idx % step == 0:
                    frame = _buf_to_frame(buf)
                    mask, cnt = compute_text_stroke_mask(frame)
                    if cnt < min_stroke_pixels:
                        if active_start is not None:
                            _close_active(active_last_coarse)
                    else:
                        if active_start is None:
                            active_start = _refine_start(idx, mask)
                            active_prev_mask = mask
                            active_samples = [buf]
                            active_last_coarse = idx
                        elif (
                            active_prev_mask is not None
                            and compute_mask_iou(active_prev_mask, mask) < 0.68
                        ):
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
                if progress_cb is not None and idx % 15000 == 0:
                    progress_cb(idx, est_total)
        finally:
            if proc.stdout:
                proc.stdout.close()
            proc.wait()

        if active_start is not None:
            _close_active(active_last_coarse)

        print(f"[INFO] 스캔 완료 ({idx} 프레임) -> {len(seg_candidates)}개 후보 구간 OCR 시작...")

        extracted: list[dict[str, object]] = []
        for s_start, s_end, png_list in seg_candidates:
            best_text = ""
            best_score = 0.0
            for png_bytes in png_list:
                frm = _decode_png(png_bytes)
                if frm is None:
                    continue
                txt, sc = self.recognize_crop(frm, crop_cfg.width)
                if sc > best_score and txt:
                    best_text = txt
                    best_score = sc

            if not best_text:
                continue

            start_ms = int(round((s_start / fps) * 1000.0))
            end_ms = int(round(((s_end + 1) / fps) * 1000.0))
            if (
                extracted
                and text_similarity(str(extracted[-1]["text"]), best_text, self.lang)
                >= 0.86
                and start_ms - int(extracted[-1]["end_ms"]) <= 1500
            ):
                extracted[-1]["end_ms"] = end_ms
                if len(best_text) > len(str(extracted[-1]["text"])):
                    extracted[-1]["text"] = best_text
                continue

            extracted.append(
                {
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "text": best_text,
                }
            )

        cues: list[SubtitleCue] = []
        for c_idx, item in enumerate(extracted, start=1):
            s_ms = int(item["start_ms"])
            e_ms = max(s_ms + 300, int(item["end_ms"]))
            cues.append(
                SubtitleCue(
                    index=c_idx,
                    start_ms=s_ms,
                    end_ms=e_ms,
                    start_ts=format_timestamp_ms(s_ms),
                    end_ts=format_timestamp_ms(e_ms),
                    text=str(item["text"]),
                    lang=self.lang,
                )
            )
        return cues


def build_single_lang_smi(
    cues: Iterable[SubtitleCue], title: str, lang: str = "en"
) -> str:
    """단일 언어 SAMI(.<lang>.smi) 문서를 생성한다."""
    cls_name, lang_name, lang_code = _LANG_SMI_META.get(
        lang, ("ENCC", "English", "en-US")
    )
    lines = [
        "<SAMI>",
        "<HEAD>",
        f"<TITLE>{html.escape(title)}</TITLE>",
        '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=utf-8">',
        '<STYLE TYPE="text/css">',
        "<!--",
        "P { margin-left:8pt; margin-right:8pt; margin-bottom:2pt; margin-top:2pt;",
        "    text-align:center; font-size:20pt; font-family:Malgun Gothic, Arial, Sans-serif;",
        "    font-weight:bold; color:white; }",
        f".{cls_name} {{ Name:{lang_name}; lang:{lang_code}; SAMIType:CC; }}",
        "-->",
        "</STYLE>",
        "</HEAD>",
        "<BODY>",
    ]
    cue_list = list(cues)
    for i, cue in enumerate(cue_list):
        lines.append(
            f"<SYNC Start={cue.start_ms}><P Class={cls_name}>{html.escape(cue.text)}"
        )
        next_start = cue_list[i + 1].start_ms if i + 1 < len(cue_list) else cue.end_ms
        if cue.end_ms < next_start:
            lines.append(f"<SYNC Start={cue.end_ms}><P Class={cls_name}>&nbsp;")
    lines.extend(["</BODY>", "</SAMI>", ""])
    return "\n".join(lines)


def write_stage1_outputs(
    video_path: Path,
    cues: list[SubtitleCue],
    *,
    lang: str = "en",
    out_dir: Path | None = None,
) -> dict[str, Path]:
    """추출된 자막을 .<lang>.txt, .<lang>.srt, .<lang>.smi, .cues.json으로 저장한다."""
    target_dir = out_dir or video_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = video_path.stem

    txt_path = target_dir / f"{stem}.{lang}.txt"
    srt_path = target_dir / f"{stem}.{lang}.srt"
    smi_path = target_dir / f"{stem}.{lang}.smi"
    json_path = target_dir / f"{stem}.cues.json"

    txt_lines = [f"{c.start_ts}\t{c.text}" for c in cues]
    txt_path.write_text("\n".join(txt_lines) + "\n", encoding="utf-8")

    srt_blocks: list[str] = []
    for c in cues:
        srt_blocks.append(
            f"{c.index}\n{format_srt_timestamp_ms(c.start_ms)} --> {format_srt_timestamp_ms(c.end_ms)}\n{c.text}\n"
        )
    srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")

    smi_path.write_text(build_single_lang_smi(cues, stem, lang=lang), encoding="utf-8-sig")

    serialized = []
    for c in cues:
        d = asdict(c)
        if lang == "en":
            d["en"] = c.text
        elif lang == "ja":
            d["ja"] = c.text
        serialized.append(d)
    json_path.write_text(
        json.dumps(serialized, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {
        "txt": txt_path,
        "srt": srt_path,
        "smi": smi_path,
        "json": json_path,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="영상 내 하드코딩된 자막을 30fps RapidOCR로 정밀 추출합니다."
    )
    parser.add_argument("video", type=Path, help="대상 비디오 파일 경로")
    parser.add_argument(
        "--lang",
        type=str,
        default="en",
        choices=("en", "ja"),
        help="추출 대상 하드섭 언어 (en 또는 ja, 기본값: en)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="출력 디렉터리 (기본값: 비디오와 동일한 폴더)",
    )
    parser.add_argument(
        "--y-band",
        type=str,
        default=None,
        help="세로 자막 영역 비율 시작:끝 (기본값: en=0.9150:0.9889, ja=0.9200:0.9780)",
    )
    parser.add_argument(
        "--x-band",
        type=str,
        default=None,
        help="가로 자막 영역 비율 시작:끝 (기본값: en=0.0833:0.9167, ja=0.0500:0.9500)",
    )
    parser.add_argument(
        "--step",
        type=int,
        default=5,
        help="초기 프레임 탐색 간격 (기본값: 5프레임)",
    )
    parser.add_argument(
        "--min-stroke-pixels",
        type=int,
        default=None,
        help="자막 활성 판정 최소 윤곽선 픽셀 수 (기본값: en=95, ja=150)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    video_path = args.video.resolve()
    if not video_path.is_file():
        print(f"[ERROR] 비디오 파일을 찾을 수 없습니다: {video_path}", file=sys.stderr)
        return 1

    lang = args.lang.lower()
    y_band_str = args.y_band or ("0.9200:0.9780" if lang == "ja" else "0.9150:0.9889")
    x_band_str = args.x_band or ("0.0500:0.9500" if lang == "ja" else "0.0833:0.9167")
    min_stroke = (
        args.min_stroke_pixels
        if args.min_stroke_pixels is not None
        else (150 if lang == "ja" else 95)
    )

    y0, y1 = (float(x) for x in y_band_str.split(":"))
    x0, x1 = (float(x) for x in x_band_str.split(":"))

    cap = cv2.VideoCapture(str(video_path))
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()

    crop_cfg = CropConfig.from_bands(w, h, x_band=(x0, x1), y_band=(y0, y1))
    print(
        f"[INFO] 하드섭 OCR 시작 ({lang}): {video_path.name} ({w}x{h}, crop={crop_cfg.x1}:{crop_cfg.y1}~{crop_cfg.x2}:{crop_cfg.y2})"
    )
    engine = HardsubOcrEngine(lang=lang)
    cues = engine.extract_from_video(
        video_path=video_path,
        crop=crop_cfg,
        coarse_step=args.step,
        min_stroke_pixels=min_stroke,
        progress_cb=lambda cur, tot: print(
            f"[PROGRESS] {cur}/{tot} 프레임 ({cur * 100 // max(1, tot)}%)"
        ),
    )
    paths = write_stage1_outputs(
        video_path, cues, lang=lang, out_dir=args.out_dir
    )
    print(f"[OK] 총 {len(cues)}개 {lang} 자막 추출 완료:")
    for k, p in paths.items():
        print(f"  - {k}: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
