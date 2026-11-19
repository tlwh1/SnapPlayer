"""AI 자동 용어집 추출 API·추출기 및 UI A-B 쉐도잉/기존 자막 컨트롤 테스트."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.infra.translation.glossary_extractor import (
    extract_glossary_with_translator,
    merge_glossary_text,
    parse_glossary_candidates,
)
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
from core.infra.translation.openai_compat_adapter import OpenAICompatTranslator
import server


def test_parse_and_merge_glossary_candidates() -> None:
    raw = """
```text
- ケンジ -> 켄지 (반말)
2. 美咲: 미사키
新宿区=신주쿠구
```
"""
    candidates = parse_glossary_candidates(raw)
    assert candidates == [
        "ケンジ=켄지 (반말)",
        "美咲=미사키",
        "新宿区=신주쿠구",
    ]
    assert parse_glossary_candidates("NONE") == []

    merged, added = merge_glossary_text("ケンジ=켄지\n渋谷=시부야", candidates)
    assert added == ["美咲=미사키", "新宿区=신주쿠구"]
    assert merged.splitlines() == [
        "ケンジ=켄지",
        "渋谷=시부야",
        "美咲=미사키",
        "新宿区=신주쿠구",
    ]


def test_translation_adapters_complete_chat_delegation() -> None:
    llama = LlamaCppTranslator(model_name="dummy/repo", gguf_filename="dummy.gguf")
    with patch.object(llama, "_chat_complete", return_value="Kenji=켄지") as mocked_chat:
        out = llama.complete_chat("SYS", "USR", max_tokens=200)
    assert out == "Kenji=켄지"
    assert mocked_chat.call_args.kwargs["max_tokens"] == 200

    oai = OpenAICompatTranslator(base_url="http://localhost:11434/v1", model="dummy")
    with patch.object(oai, "_call_llm", return_value="Misaki=미사키") as mocked_call:
        out2 = oai.complete_chat("SYS", "USR")
    assert out2 == "Misaki=미사키"
    mocked_call.assert_called_once_with("SYS", "USR")


def test_api_glossary_extract_from_sample_and_session() -> None:
    class _StubTranslator:
        def complete_chat(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 384) -> str:
            assert "Akihabara" in user_prompt or "Kuro" in user_prompt
            return "Kuro=쿠로\nAkihabara=아키하바라"

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    # 1) passthrough 모드 차단
    r_pass = client.post(
        "/api/glossary/extract",
        json={"sample_text": "Hello Kuro", "translator_backend": "passthrough"},
    )
    assert r_pass.status_code == 400

    # 2) 빈 입력 차단
    r_empty = client.post(
        "/api/glossary/extract",
        json={"translator_backend": "llm_local"},
    )
    assert r_empty.status_code == 400

    # 3) sample_text 기반 추출 + 기존 용어 병합
    with patch.object(server.player_manager._translator_registry, "get_translator", return_value=_StubTranslator()):
        r_ok = client.post(
            "/api/glossary/extract",
            json={
                "title": "Akihabara vlog",
                "sample_text": "Kuro visited Akihabara today.",
                "existing_glossary": "Kuro=쿠로 (반말)",
                "translator_backend": "llm_local",
            },
        )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["ok"] is True
    assert body["entries"] == ["Akihabara=아키하바라"]
    assert body["added_count"] == 1
    assert "Kuro=쿠로 (반말)" in body["glossary_text"]
    assert "Akihabara=아키하바라" in body["glossary_text"]

    # 4) 활성 세션 ID 기반 자동 대사 수집
    fake_session = SimpleNamespace(
        options=SimpleNamespace(media_title="Akihabara Night", video_path=Path("akiba.mp4")),
        subscribe_with_snapshot=lambda: (
            {"segments": [{"source_text": "Kuro met friends in Akihabara."}]},
            None,
        ),
    )
    with (
        patch.object(server.player_manager, "get_session", return_value=fake_session),
        patch.object(server.player_manager._translator_registry, "get_translator", return_value=_StubTranslator()),
    ):
        r_sess = client.post(
            "/api/glossary/extract",
            json={"session_id": "sess123", "translator_backend": "llm_local"},
        )
    assert r_sess.status_code == 200
    assert r_sess.json()["added_count"] == 2
    assert "실시간 대사" in r_sess.json()["source_hint"]


def test_ui_exposes_ab_loop_auto_glossary_and_prefer_subtitles() -> None:
    html = (ROOT_DIR / "ui" / "index.html").read_text(encoding="utf-8")
    js = (ROOT_DIR / "ui" / "app.js").read_text(encoding="utf-8")

    for elem_id in (
        "batchPreferSubtitles",
        "playerPreferSubtitles",
        "batchExtractGlossaryBtn",
        "playerExtractGlossaryBtn",
        "liveLoopABtn",
        "liveLoopBBtn",
        "liveLoopClearBtn",
        "liveLoopBadge",
    ):
        assert elem_id in html, f"UI HTML에 {elem_id} 누락"

    assert "runAutoGlossaryExtract" in js
    assert "setAbPointA" in js
    assert "setAbPointB" in js
    assert "BracketLeft" in js
    assert "prefer_existing_subtitles" in js


def test_subtitle_size_slider_fullscreen_split_and_sync_ui_removed() -> None:
    html = (ROOT_DIR / "ui" / "index.html").read_text(encoding="utf-8")
    js = (ROOT_DIR / "ui" / "app.js").read_text(encoding="utf-8")

    # 싱크 조절 UI 및 3단계 크기 셀렉트 제거 확인
    assert "liveSyncGroup" not in html
    assert "liveSyncResetBtn" not in html
    assert "liveOverlaySize" not in html
    assert 'id="overlaySize"' not in html

    # 세밀 슬라이더 + A-/100%/A+ UI 및 일반/전체화면 분리 저장 검증
    for elem_id in (
        "liveSubSizeCtrl",
        "liveSubSizeDownBtn",
        "liveSubSizeSlider",
        "liveSubSizePctBtn",
        "liveSubSizeUpBtn",
        "batchSubSizeCtrl",
        "batchSubSizeSlider",
    ):
        assert elem_id in html, f"UI HTML에 {elem_id} 누락"

    assert "function syncSizeUi()" in js
    assert "function setScale(" in js
    assert "OVERLAY_FULLSCREEN_LAYOUT_STORAGE_KEY" in js
    assert 'code === "BracketLeft"' in js
    assert 'code === "BracketRight"' in js
    assert 'code === "Comma"' in js
    assert 'code === "Period"' in js
    assert 'code === "PageUp"' in js
    assert 'code === "PageDown"' in js
    assert 'code === "Equal"' in js
    assert 'code === "Minus"' in js
    assert "clearAbLoop({ silent: true })" in js
