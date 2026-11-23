"""3순위: 키프레임 화면 텍스트 OCR/VLM 맥락 추출 및 Auto Glossary·ASR 핫워드 주입 테스트."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from config import load_settings
from core.domain.models import VisualContextSnapshot
from core.infra.subtitle.visual_context import (
    RapidOcrVisualContextExtractor,
    VlmVisualContextExtractor,
    extract_proper_terms_from_ocr_lines,
    sample_video_keyframes,
)
from core.service.visual_context_service import VisualContextService


def _create_synthetic_slide_video(video_path: Path, lines: list[str], *, frames: int = 12) -> Path:
    """슬라이드 문구가 크게 그려진 합성 MP4/AVI 영상을 생성합니다."""
    video_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 960, 540
    img = np.full((h, w, 3), 245, dtype=np.uint8)
    y = 140
    for text in lines:
        cv2.putText(img, text, (60, y), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (15, 15, 15), 3, cv2.LINE_AA)
        y += 105

    fourcc = cv2.VideoWriter_fourcc(*"MJPG")
    writer = cv2.VideoWriter(str(video_path), fourcc, 6.0, (w, h))
    assert writer.isOpened(), "OpenCV VideoWriter 초기화 실패"
    try:
        for _ in range(frames):
            writer.write(img)
    finally:
        writer.release()
    return video_path


def test_extract_proper_terms_filters_ui_noise() -> None:
    lines = [
        "File Edit View Help 00:14 / 12:30",
        "Using Context7 and Claude Code with MCP Server",
        "Powered by Qwen3-VL and FastAPI",
        "https://example.com/docs Subscribe",
    ]
    terms = extract_proper_terms_from_ocr_lines(lines, max_terms=10)
    joined_low = " ".join(t.lower() for t in terms)
    assert "context7" in joined_low
    assert "qwen3-vl" in joined_low
    assert "fastapi" in joined_low
    assert "mcp" in joined_low
    assert "subscribe" not in joined_low
    assert "file" not in [t.lower() for t in terms]


def test_rapidocr_visual_context_real_synthetic_slide_video(tmp_path: Path) -> None:
    video_path = _create_synthetic_slide_video(
        tmp_path / "slide_demo.avi",
        ["Context7 MCP Server", "FastAPI Pipeline"],
    )
    sampled = sample_video_keyframes(video_path, max_frames=3)
    assert len(sampled) >= 1

    extractor = RapidOcrVisualContextExtractor()
    assert extractor.is_available() is True

    snap = extractor.extract(video_path, max_frames=2, source_lang="en", target_lang="ko")
    assert snap.backend_id == "rapidocr"
    assert snap.frames_sampled >= 1
    combined = " ".join([*snap.terms, *snap.raw_lines]).lower()
    assert "context7" in combined or "fastapi" in combined


def test_vlm_visual_context_success_and_rapidocr_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video_path = _create_synthetic_slide_video(tmp_path / "vlm_demo.avi", ["Qwen3-VL Demo"])

    # 1) VLM 정상 응답 파싱
    vlm = VlmVisualContextExtractor(base_url="http://127.0.0.1:8081/v1", model="Qwen/Qwen3-VL-4B-Instruct")
    monkeypatch.setattr(
        vlm,
        "_call_vlm_chat",
        lambda *_a, **_kw: {
            "terms": ["Qwen3-VL", "SnapPlayer"],
            "glossary_hints": ["Qwen3-VL=큐웬3-VL", "SnapPlayer=스냅플레이어"],
            "scene_summary": "AI 모델 아키텍처 발표 슬라이드",
        },
    )
    snap = vlm.extract(video_path, max_frames=2)
    assert snap.backend_id == "vlm"
    assert "Qwen3-VL" in snap.terms
    assert "Qwen3-VL=큐웬3-VL" in snap.glossary_hints
    assert "발표 슬라이드" in snap.scene_summary

    # 2) VLM 통신 실패 시 RapidOCR 자동 폴백
    def _boom(*_a, **_kw):
        raise RuntimeError("VLM server offline")

    monkeypatch.setattr(vlm, "_call_vlm_chat", _boom)
    fallback_snap = vlm.extract(video_path, max_frames=2)
    assert fallback_snap.backend_id == "rapidocr"
    assert fallback_snap.frames_sampled >= 1


def test_live_session_inject_visual_context_merges_hotwords_and_glossary(tmp_path: Path) -> None:
    from core.domain.models import LivePlayerOptions
    from core.infra.asr.registry import AsrEngineRegistry
    from core.infra.ffmpeg_audio import FfmpegAudioExtractor
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.infra.translation.registry import TranslatorRegistry
    from core.service.live_player_service import LivePlayerSession

    settings = load_settings()
    opts = LivePlayerOptions(
        video_path=tmp_path / "missing_video.mp4",
        source_lang="en",
        target_lang="ko",
        glossary="ExistingTerm=기존용어",
        asr_hotwords="BaseWord",
    )
    sess = LivePlayerSession(
        session_id="vis_test_01",
        options=opts,
        settings=settings,
        asr_registry=AsrEngineRegistry(models_cache_dir=tmp_path / "m"),
        translator_registry=TranslatorRegistry(settings),
        audio_extractor=FfmpegAudioExtractor(),
        cache_repo=SqliteTranslationCache(tmp_path / "cache.db"),
    )
    snap = VisualContextSnapshot(
        terms=("Context7", "FastAPI"),
        glossary_hints=("Context7=컨텍스트7",),
        scene_summary="MCP 개발 강의 화면",
        frames_sampled=4,
        backend_id="rapidocr",
    )
    sess.inject_visual_context(snap)

    hotwords = sess._effective_asr_hotwords()
    glossary = sess._effective_glossary()
    assert "Context7" in hotwords
    assert "FastAPI" in hotwords
    assert "BaseWord" in hotwords
    assert "Context7=컨텍스트7" in glossary
    assert "ExistingTerm=기존용어" in glossary
    state = sess.get_auto_glossary_state()
    assert state["visual_context_terms"] == ["Context7", "FastAPI"]
    assert state["visual_context_summary"] == "MCP 개발 강의 화면"


def test_visual_context_api_endpoint_and_service_cache(tmp_path: Path) -> None:
    import server as srv

    video_path = _create_synthetic_slide_video(
        tmp_path / "api_slide.avi",
        ["Context7", "SnapPlayer"],
    )
    svc = VisualContextService(default_backend="rapidocr", max_frames=2)
    snap1 = svc.extract_for_media(video_path)
    snap2 = svc.extract_for_media(video_path)
    assert snap1 is snap2  # 캐시 히트 동일 객체 반환

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/media/visual-context",
        json={"video_path": str(video_path), "backend": "rapidocr", "max_frames": 2},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["backend_id"] == "rapidocr"
    assert body["frames_sampled"] >= 1
    assert any(b["id"] == "rapidocr" and b["available"] for b in body["backends"])
