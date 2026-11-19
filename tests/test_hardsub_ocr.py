"""다국어(일·영·중) 고속 병렬 하드섭 OCR 엔진 및 API 스키마 테스트."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np

from api.schemas import CreateJobRequest, CreatePlayerSessionRequest, HardsubOcrRequest
from core.domain.models import AsrSegment, SubtitleSegment
import core.infra.subtitle.hardsub_ocr as hardsub_mod
from core.infra.subtitle.hardsub_ocr import (
    HardsubCropConfig,
    HardsubOcrEngine,
    build_multilang_smi_text,
    is_valid_english_caption,
    is_valid_japanese_caption,
    normalize_english_caption,
    normalize_japanese_caption,
    resolve_hardsub_layout,
)


def test_japanese_and_english_caption_normalization_and_validation() -> None:
    assert normalize_japanese_caption("とか、  いろいろ もう ") == "とか、いろいろもう"
    assert is_valid_japanese_caption("呼びやすい感じで呼びます。") is True
    assert is_valid_japanese_caption("ー！") is False
    assert is_valid_japanese_caption("ı") is False

    assert normalize_english_caption("0F C0URSE T0 0N") == "OF C0URSE TO ON"
    assert is_valid_english_caption("WELCOME TO HOGWARTS") is True
    assert is_valid_english_caption("IJ1PX") is False


def test_hardsub_engine_japanese_recognize_crop_and_multilang_smi() -> None:
    class _FakeJaOcr:
        def __call__(self, img, use_cls=False):
            # 좌/우 분할된 일본어 박스 + 저신뢰 노이즈
            return [
                ([[120, 10], [320, 10], [320, 40], [120, 40]], "とか、いろいろ", 0.99),
                ([[330, 10], [580, 10], [580, 40], [330, 40]], "もう見たし。", 0.97),
                ([[10, 10], [30, 10], [30, 40], [10, 40]], "ノイズ", 0.40),
            ], [0.01]

    eng = HardsubOcrEngine.__new__(HardsubOcrEngine)
    eng.lang = "ja"
    eng.ocr_primary = _FakeJaOcr()
    eng.ocr_en = eng.ocr_primary
    eng.ocr_multi = None

    dummy_crop = np.zeros((60, 800, 3), dtype=np.uint8)
    txt, score = eng.recognize_crop(dummy_crop, 800)
    assert txt == "とか、いろいろもう見たし。"
    assert score > 0.95

    smi = build_multilang_smi_text(
        [
            SubtitleSegment(
                index=1,
                start_sec=1.0,
                end_sec=3.0,
                source_text=txt,
                translated_text="뭐랄까, 여러모로 벌써 봤고.",
                source_lang="ja",
                target_lang="ko",
            )
        ],
        title="JaTest",
    )
    assert ".JPCC { Name:日本語; lang:ja-JP; SAMIType:CC; }" in smi
    assert "<P Class=KRCC>뭐랄까, 여러모로 벌써 봤고." in smi
    assert f"<P Class=JPCC>{txt}" in smi


def test_resolve_hardsub_layout_detects_dual_cjk_bottom_japanese(tmp_path: Path, monkeypatch) -> None:
    video = tmp_path / "dual_sub.mp4"
    video.write_bytes(b"mp4")

    class _FakeCap:
        def __init__(self, *_a):
            self._pos = 0

        def isOpened(self):
            return True

        def get(self, prop):
            # FPS=30, FRAME_COUNT=9000
            return 30.0 if prop == 5 else 9000.0

        def set(self, *_a):
            return True

        def read(self):
            return True, np.zeros((1080, 1920, 3), dtype=np.uint8)

        def release(self):
            return None

    class _FakeProbeOcr:
        def __call__(self, crop, use_cls=False):
            h = crop.shape[0]
            # y_base=0.78 이므로 crop 내 0.35 -> 전체 0.857 (상단 중국어), 0.72 -> 전체 0.938 (하단 일본어)
            return [
                ([[500, h * 0.30], [900, h * 0.30], [900, h * 0.45], [500, h * 0.45]], "各种各样的作品", 0.95),
                ([[480, h * 0.68], [940, h * 0.68], [940, h * 0.82], [480, h * 0.82]], "とか、いろいろもう", 0.99),
            ], None

    import cv2

    monkeypatch.setattr(cv2, "VideoCapture", _FakeCap)
    monkeypatch.setattr(hardsub_mod, "_create_rapidocr", lambda *_a, **_kw: _FakeProbeOcr())

    lang, x_band, y_band = resolve_hardsub_layout(
        video, requested_lang="auto", hardsub_band="auto"
    )
    assert lang == "ja"
    assert x_band == (0.0500, 0.9500)
    # 이중 자막 중 하단 일본어 줄만 정확히 분리 선택해야 함
    assert y_band[0] >= 0.915


def test_parallel_chunk_merge_and_deduplication(tmp_path: Path, monkeypatch) -> None:
    video = tmp_path / "long_video.mp4"
    video.write_bytes(b"mp4")

    class _FakeExecutor:
        def __init__(self, max_workers=8):
            self.max_workers = max_workers

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def submit(self, fn, task):
            idx = task["chunk_idx"]
            if idx == 0:
                res = {
                    "chunk_idx": 0,
                    "cues": [
                        {"start_sec": 10.0, "end_sec": 12.0, "text": "はじめまして"},
                        {"start_sec": 238.5, "end_sec": 240.0, "text": "よろしくお願いします"},
                    ],
                }
            else:
                res = {
                    "chunk_idx": 1,
                    "cues": [
                        # 청크 경계 중복 자막 병합 검증
                        {"start_sec": 240.0, "end_sec": 241.5, "text": "よろしくお願いします。"},
                    ],
                }
            return SimpleNamespace(result=lambda r=res: r, cancel=lambda: True)

    monkeypatch.setattr(hardsub_mod, "ProcessPoolExecutor", _FakeExecutor)
    monkeypatch.setattr(hardsub_mod, "as_completed", lambda futs: futs)

    eng = HardsubOcrEngine.__new__(HardsubOcrEngine)
    eng.lang = "ja"

    progress_msgs: list[str] = []
    segs = eng._extract_parallel_chunks(
        video_path=video,
        duration_sec=300.0,
        crop_cfg=HardsubCropConfig(96, 994, 1824, 1056),
        scan_fps=2.0,
        min_stroke=180,
        workers=8,
        chunk_sec=240.0,
        ffmpeg_bin="ffmpeg",
        progress_callback=lambda _p, m: progress_msgs.append(m),
        cancel_check=None,
    )
    assert len(segs) == 2
    assert segs[0] == AsrSegment(
        index=1, start_sec=10.0, end_sec=12.0, text="はじめまして", language="ja"
    )
    assert segs[1].start_sec == 238.5
    assert segs[1].end_sec == 241.5
    assert segs[1].text == "よろしくお願いします。"
    assert any("8-워커" in m for m in progress_msgs)


def test_request_schemas_accept_hardsub_band() -> None:
    job_req = CreateJobRequest(
        video_path="demo.mp4",
        prefer_hardsub_ocr=True,
        hardsub_band="bottom_line",
    )
    live_req = CreatePlayerSessionRequest(
        video_path="demo.mp4",
        prefer_hardsub_ocr=True,
        hardsub_band="upper_line",
    )
    ocr_req = HardsubOcrRequest(
        video_path="demo.mp4",
        source_lang="ja",
        hardsub_band="bottom_line",
    )
    assert job_req.hardsub_band == "bottom_line"
    assert live_req.hardsub_band == "upper_line"
    assert ocr_req.hardsub_band == "bottom_line"
