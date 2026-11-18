#!/usr/bin/env python3
"""하드섭(Hardcoded Subtitle) 30fps RapidOCR 자막 추출 및 타임스탬프 정렬 도구.

주요 기능:
1. FFmpeg rawvideo 파이프와 텍스트 윤곽선(흰색 글자 + 어두운 외곽선) 마스크를 활용한 고속 프레임 변화 감지
2. 1프레임 단위(30fps 기준 ~33ms) 정밀 시작/종료 시점(Onset/Offset) 역추적
3. RapidOCR (PP-OCRv4 Det + PP-OCRv3 En Rec) 다중 프레임 투표를 통한 고신뢰도 영문 자막 인식
4. 한/중/영 혼용 자막(예: '*赤胆忠心咒 Fidelius Charm*')에서 영문 부분만 정밀 분리 및 화면 외곽 배경 노이즈 배제
5. .en.txt (HH:MM:SS.mmm\\tTEXT), .en.srt, .en.smi, .cues.json 일괄 산출
"""

from __future__ import annotations

import argparse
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
from typing import Iterable

import cv2
import numpy as np
from rapidocr_onnxruntime import RapidOCR

DEFAULT_EN_MODEL_URL = (
    "https://huggingface.co/SWHL/RapidOCR/resolve/main/PP-OCRv3/en_PP-OCRv3_rec_infer.onnx"
)
APP_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_MODEL_CACHE = (
    APP_ROOT
    / "data"
    / "runtime"
    / "models"
    / "en_PP-OCRv3_rec_infer.onnx"
)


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
    """정밀 타임스탬프와 영문 텍스트를 담는 자막 큐 도메인 객체."""

    index: int
    start_ms: int
    end_ms: int
    start_ts: str
    end_ts: str
    en: str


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


def ensure_en_ocr_model(model_path: Path = DEFAULT_MODEL_CACHE) -> Path:
    """영문 전용 PP-OCRv3 ONNX 모델이 없으면 자동 다운로드하여 캐싱한다."""
    if model_path.is_file() and model_path.stat().st_size > 1_000_000:
        return model_path
    model_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"[INFO] 영문 OCR 모델 다운로드 중: {DEFAULT_EN_MODEL_URL} -> {model_path}")
    urllib.request.urlretrieve(DEFAULT_EN_MODEL_URL, str(model_path))
    return model_path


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


_ALLOWED_VOWELLESS_TOKENS = {"MR", "MRS", "MS", "DR", "ST", "HM", "HMM", "SHH", "TV"}
_GIBBERISH_BIGRAM_RE = re.compile(
    r"(?:JX|XJ|PJ|XH|HX|FII|JVU|XWP|MCJ|FYL|TPJ|JVL|XUJ|FXJ|ZAV|UFY|PXL)"
)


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
        # 영문자와 숫자가 한 단어에 뒤섞인 경우(예: IJ1PX, PP4N, AE7T, 1XXJ) 배제
        if re.search(r"[A-Z]", clean_tok) and re.search(r"\d", clean_tok):
            return False
        # 모음이 전혀 없는 2글자 이상 자음 뭉치(예: IXT, FYL, XUJ) 배제
        if (
            len(clean_tok) >= 2
            and clean_tok.isalpha()
            and clean_tok not in _ALLOWED_VOWELLESS_TOKENS
            and not re.search(r"[AEIOUY]", clean_tok)
        ):
            return False
    return True


def text_similarity(a: str, b: str) -> float:
    """두 자막 문자열의 정규화 유사도를 반환한다."""
    na = re.sub(r"[^A-Z0-9]", "", a.upper())
    nb = re.sub(r"[^A-Z0-9]", "", b.upper())
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


class HardsubOcrEngine:
    """RapidOCR 기반 30fps 하드섭 추출 엔진."""

    def __init__(self, en_model_path: Path | None = None) -> None:
        resolved_model = ensure_en_ocr_model(en_model_path or DEFAULT_MODEL_CACHE)
        self.ocr_en = RapidOCR(rec_model_path=str(resolved_model))
        self.ocr_multi = RapidOCR()

    def recognize_crop(self, bgr: np.ndarray, crop_width: int) -> tuple[str, float]:
        """단일 크롭 프레임에서 중앙 정렬된 영문 자막을 추출한다."""
        padded = cv2.copyMakeBorder(
            bgr, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=(0, 0, 0)
        )
        res, _ = self.ocr_en(padded)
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

            # 자막은 하단 중앙 정렬이므로 화면 좌/우 구석의 배경 노이즈는 제외
            if abs(box_cx - center_x) > max_offset:
                continue
            if score < 0.65:
                continue

            # 한/중/영 병기 라인(예: *赤胆忠心咒 Fidelius Charm*) 여부 확인 (영문 신뢰도가 낮을 때만 지연 호출)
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

    def extract_from_video(
        self,
        video_path: Path,
        crop: CropConfig | None = None,
        coarse_step: int = 5,
        min_stroke_pixels: int = 95,
    ) -> list[SubtitleCue]:
        """비디오 전체에서 하드섭 영문 자막 큐 리스트를 추출한다."""
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            raise RuntimeError(f"비디오를 열 수 없습니다: {video_path}")

        raw_fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        cap.release()

        fps = 30.0 if raw_fps > 31.0 else raw_fps
        crop_cfg = crop or CropConfig.from_bands(width, height)
        ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"
        vf_parts = []
        if raw_fps > 31.0:
            vf_parts.append("fps=30")
        vf_parts.append(
            f"crop={crop_cfg.width}:{crop_cfg.height}:{crop_cfg.x1}:{crop_cfg.y1}"
        )
        vf = ",".join(vf_parts)
        cmd = [
            ffmpeg_bin,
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

        frame_bytes = crop_cfg.width * crop_cfg.height * 3
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=frame_bytes * 64)

        all_frames: list[np.ndarray | None] = []
        stroke_counts: list[int] = []
        keep_threshold = max(30, min_stroke_pixels // 2)
        try:
            while True:
                buf = proc.stdout.read(frame_bytes) if proc.stdout else b""
                if not buf or len(buf) < frame_bytes:
                    break
                frame = np.frombuffer(buf, dtype=np.uint8).reshape(
                    (crop_cfg.height, crop_cfg.width, 3)
                )
                _, cnt = compute_text_stroke_mask(frame)
                all_frames.append(frame.copy() if cnt >= keep_threshold else None)
                stroke_counts.append(cnt)
        finally:
            if proc.stdout:
                proc.stdout.close()
            proc.wait()

        total_frames = len(all_frames)
        if total_frames == 0:
            return []

        # 1단계: Coarse 샘플링 및 마스크 유사도 기반 구간 분할
        raw_segments: list[list[int]] = []
        current_seg: list[int] = []
        prev_mask: np.ndarray | None = None

        for idx in range(0, total_frames, coarse_step):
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

        # 2단계: 1프레임 단위 정밀 시작/종료 시점 역추적 + 다중 프레임 투표 OCR
        extracted: list[dict[str, object]] = []
        for seg in raw_segments:
            coarse_start, coarse_end = seg[0], seg[-1]
            mid_idx = seg[len(seg) // 2]
            ref_mask, _ = compute_text_stroke_mask(all_frames[mid_idx])

            exact_start = coarse_start
            for f in range(coarse_start - 1, max(-1, coarse_start - coarse_step - 1), -1):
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

            # 구간 내 최대 3개 대표 프레임 OCR 수행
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

            start_ms = int(round((exact_start / fps) * 1000.0))
            end_ms = int(round(((exact_end + 1) / fps) * 1000.0))
            if extracted and text_similarity(str(extracted[-1]["en"]), best_text) >= 0.86:
                if start_ms - int(extracted[-1]["end_ms"]) <= 1500:
                    extracted[-1]["end_ms"] = end_ms
                    if len(best_text) > len(str(extracted[-1]["en"])):
                        extracted[-1]["en"] = best_text
                    continue

            extracted.append(
                {
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "en": best_text,
                }
            )

        cues: list[SubtitleCue] = []
        for idx, item in enumerate(extracted, start=1):
            s_ms = int(item["start_ms"])
            e_ms = max(s_ms + 300, int(item["end_ms"]))
            cues.append(
                SubtitleCue(
                    index=idx,
                    start_ms=s_ms,
                    end_ms=e_ms,
                    start_ts=format_timestamp_ms(s_ms),
                    end_ts=format_timestamp_ms(e_ms),
                    en=str(item["en"]),
                )
            )
        return cues


def build_single_lang_smi(cues: Iterable[SubtitleCue], title: str) -> str:
    """영문 단독 SAMI(.en.smi) 문서를 생성한다."""
    lines = [
        "<SAMI>",
        "<HEAD>",
        f"<TITLE>{html.escape(title)}</TITLE>",
        "<STYLE TYPE=\"text/css\">",
        "<!--",
        "P { margin-left:8pt; margin-right:8pt; margin-bottom:2pt; margin-top:2pt;",
        "    text-align:center; font-size:20pt; font-family:Arial, Sans-serif;",
        "    font-weight:bold; color:white; }",
        ".ENCC { Name:English; lang:en-US; SAMIType:CC; }",
        "-->",
        "</STYLE>",
        "</HEAD>",
        "<BODY>",
    ]
    cue_list = list(cues)
    for i, cue in enumerate(cue_list):
        lines.append(f"<SYNC Start={cue.start_ms}><P Class=ENCC>{html.escape(cue.en)}")
        next_start = cue_list[i + 1].start_ms if i + 1 < len(cue_list) else cue.end_ms
        if cue.end_ms < next_start:
            lines.append(f"<SYNC Start={cue.end_ms}><P Class=ENCC>&nbsp;")
    lines.extend(["</BODY>", "</SAMI>", ""])
    return "\n".join(lines)


def write_stage1_outputs(
    video_path: Path, cues: list[SubtitleCue], out_dir: Path | None = None
) -> dict[str, Path]:
    """추출된 영문 자막을 .en.txt, .en.srt, .en.smi, .cues.json으로 저장한다."""
    target_dir = out_dir or video_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = video_path.stem

    txt_path = target_dir / f"{stem}.en.txt"
    srt_path = target_dir / f"{stem}.en.srt"
    smi_path = target_dir / f"{stem}.en.smi"
    json_path = target_dir / f"{stem}.cues.json"

    txt_lines = [f"{c.start_ts}\t{c.en}" for c in cues]
    txt_path.write_text("\n".join(txt_lines) + "\n", encoding="utf-8")

    srt_blocks: list[str] = []
    for c in cues:
        srt_blocks.append(
            f"{c.index}\n{format_srt_timestamp_ms(c.start_ms)} --> {format_srt_timestamp_ms(c.end_ms)}\n{c.en}\n"
        )
    srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")

    smi_path.write_text(build_single_lang_smi(cues, stem), encoding="utf-8")
    json_path.write_text(
        json.dumps([asdict(c) for c in cues], ensure_ascii=False, indent=2) + "\n",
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
        description="영상 내 하드코딩된 영문 자막을 30fps RapidOCR로 정밀 추출합니다."
    )
    parser.add_argument("video", type=Path, help="대상 비디오 파일 경로")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="출력 디렉터리 (기본값: 비디오와 동일한 폴더)",
    )
    parser.add_argument(
        "--y-band",
        type=str,
        default="0.9150:0.9889",
        help="세로 자막 영역 비율 시작:끝 (기본값: 0.9150:0.9889)",
    )
    parser.add_argument(
        "--x-band",
        type=str,
        default="0.0833:0.9167",
        help="가로 자막 영역 비율 시작:끝 (기본값: 0.0833:0.9167)",
    )
    parser.add_argument(
        "--step",
        type=int,
        default=5,
        help="초기 프레임 탐색 간격 (기본값: 5프레임)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    video_path = args.video.resolve()
    if not video_path.is_file():
        print(f"[ERROR] 비디오 파일을 찾을 수 없습니다: {video_path}", file=sys.stderr)
        return 1

    y0, y1 = (float(x) for x in args.y_band.split(":"))
    x0, x1 = (float(x) for x in args.x_band.split(":"))

    cap = cv2.VideoCapture(str(video_path))
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()

    crop_cfg = CropConfig.from_bands(w, h, x_band=(x0, x1), y_band=(y0, y1))
    print(
        f"[INFO] 하드섭 OCR 시작: {video_path.name} ({w}x{h}, crop={crop_cfg.x1}:{crop_cfg.y1}~{crop_cfg.x2}:{crop_cfg.y2})"
    )
    engine = HardsubOcrEngine()
    cues = engine.extract_from_video(
        video_path=video_path, crop=crop_cfg, coarse_step=args.step
    )
    paths = write_stage1_outputs(video_path, cues, out_dir=args.out_dir)
    print(f"[OK] 총 {len(cues)}개 영문 자막 추출 완료:")
    for k, p in paths.items():
        print(f"  - {k}: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
