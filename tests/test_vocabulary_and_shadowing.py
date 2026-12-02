"""단어장·문장 스크랩 저장소, API 및 쉐도잉·전체화면 회귀 방지 테스트."""

from __future__ import annotations

from pathlib import Path
import re
from fastapi.testclient import TestClient
import pytest

from core.infra.dictionary.vocabulary_repo import SqliteVocabularyRepository
import server


APP_ROOT = Path(__file__).resolve().parent.parent


def test_vocabulary_repo_crud_dedupe_filter_and_export(tmp_path: Path) -> None:
    repo = SqliteVocabularyRepository(tmp_path / "vocab.db")
    assert repo.count_items() == 0

    with pytest.raises(ValueError):
        repo.save_item(word="   ")

    created = repo.save_item(
        word="約束",
        reading="やくそく",
        meaning_ko="약속",
        part_of_speech="명사",
        source_lang="ja",
        example_source="これは大切な約束だ。",
        example_translated="이것은 소중한 약속이다.",
        media_path="/tmp/ep01.mp4",
        media_title="EP01",
        timestamp_sec=42.5,
        entry_kind="word",
    )
    assert created["id"] > 0
    assert created["word"] == "約束"
    assert created["review_count"] == 0
    assert repo.count_items() == 1

    # 동일 (word, source_lang, entry_kind) 저장 시 중복 행 대신 기존 항목을 보강한다.
    updated_dup = repo.save_item(
        word="約束",
        reading="やくそく",
        meaning_ko="약속, 맹세",
        source_lang="ja",
        note="중요 어휘",
        entry_kind="word",
    )
    assert updated_dup["id"] == created["id"]
    assert updated_dup["meaning_ko"] == "약속, 맹세"
    assert updated_dup["note"] == "중요 어휘"
    assert repo.count_items() == 1

    sentence = repo.save_item(
        word="Hold your horses.",
        meaning_ko="잠깐 진정해.",
        source_lang="en",
        example_source="Hold your horses.",
        example_translated="잠깐 진정해.",
        media_title="Interview",
        timestamp_sec=120.0,
        entry_kind="sentence",
    )
    assert sentence["entry_kind"] == "sentence"
    assert repo.count_items() == 2

    # 검색/필터 검증
    assert len(repo.list_items(source_lang="ja")) == 1
    assert len(repo.list_items(entry_kind="sentence")) == 1
    assert len(repo.list_items(query="진정")) == 1

    # 수정 및 복습 카운트 증가
    edited = repo.update_item(
        created["id"],
        meaning_ko="약속 (수정)",
        note="메모",
        increment_review=True,
    )
    assert edited is not None
    assert edited["meaning_ko"] == "약속 (수정)"
    assert edited["review_count"] == 1

    assert repo.update_item(999999, note="none") is None

    # 내보내기 검증 (Anki / CSV / TSV)
    anki_bytes, anki_name, anki_mime = repo.export_text("anki")
    anki_text = anki_bytes.decode("utf-8")
    assert anki_name.endswith(".txt")
    assert "text/plain" in anki_mime
    assert "#separator:tab" in anki_text
    assert "#html:true" in anki_text
    assert "#tags column:3" in anki_text
    assert "約束" in anki_text

    csv_bytes, csv_name, csv_mime = repo.export_text("csv")
    assert csv_name.endswith(".csv")
    assert "text/csv" in csv_mime
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    assert "Hold your horses." in csv_bytes.decode("utf-8-sig")

    tsv_bytes, tsv_name, tsv_mime = repo.export_text("tsv")
    assert tsv_name.endswith(".tsv")
    assert "tab-separated-values" in tsv_mime
    assert "\t" in tsv_bytes.decode("utf-8-sig")

    _, fallback_name, fallback_mime = repo.export_text("xml")
    assert fallback_name.endswith(".csv")
    assert "text/csv" in fallback_mime

    # 삭제 검증
    assert repo.delete_item(created["id"]) is True
    assert repo.delete_item(created["id"]) is False
    assert repo.count_items() == 1


def test_vocabulary_api_endpoints(tmp_path: Path, monkeypatch) -> None:
    repo = SqliteVocabularyRepository(tmp_path / "api_vocab.db")
    monkeypatch.setattr(server, "vocabulary_repo", repo)

    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        empty_res = client.get("/api/vocabulary")
        assert empty_res.status_code == 200
        assert empty_res.json()["total"] == 0
        assert empty_res.json()["items"] == []

        bad_res = client.post("/api/vocabulary", json={"word": "   "})
        assert bad_res.status_code == 400

        save_res = client.post(
            "/api/vocabulary",
            json={
                "word": "木漏れ日",
                "reading": "こもれび",
                "meaning_ko": "나뭇잎 사이로 비치는 햇살",
                "source_lang": "ja",
                "example_source": "木漏れ日が心地いい。",
                "example_translated": "나뭇잎 사이 햇살이 기분 좋다.",
                "entry_kind": "word",
            },
        )
        assert save_res.status_code == 200
        saved_item = save_res.json()["item"]
        item_id = saved_item["id"]
        assert save_res.json()["total"] == 1

        patch_res = client.patch(
            f"/api/vocabulary/{item_id}",
            json={"note": "자주 나오는 표현", "increment_review": True},
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["item"]["note"] == "자주 나오는 표현"
        assert patch_res.json()["item"]["review_count"] == 1

        export_res = client.get("/api/vocabulary/export", params={"fmt": "anki"})
        assert export_res.status_code == 200
        assert "attachment" in export_res.headers.get("content-disposition", "")
        assert "木漏れ日" in export_res.text

        del_res = client.delete(f"/api/vocabulary/{item_id}")
        assert del_res.status_code == 200
        assert del_res.json()["total"] == 0

        missing_del = client.delete(f"/api/vocabulary/{item_id}")
        assert missing_del.status_code == 404


def test_fullscreen_shadowing_and_vocab_ui_wiring() -> None:
    html = (APP_ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    css = (APP_ROOT / "ui" / "style.css").read_text(encoding="utf-8")
    js = "\n".join(
        p.read_text(encoding="utf-8")
        for p in [APP_ROOT / "ui" / "app.js", *sorted((APP_ROOT / "ui" / "modules").glob("*.js"))]
    )

    # 전체화면 버그 수정 및 스테이지 인라인 사운드 컨트롤 회귀 방지
    assert 'controlsList="nofullscreen"' not in html
    assert 'id="liveStageMuteBtn"' in html
    assert 'id="liveStageVolume"' in html
    assert "_markFsTransitionGuard" in js
    assert "_restorePlaybackAfterFs" in js
    assert "lastStablePlaying" in js
    assert "__substreamFsGuardUntil" in js
    assert "() => toggleFullscreen()" in js

    # 쉐도잉 컨트롤 UI & JS 바인딩
    for dom_id in (
        "livePrevSegBtn",
        "liveReplaySegBtn",
        "liveNextSegBtn",
        "liveSegRepeatSelect",
        "liveSegAutoPauseChk",
        "liveShadowBadge",
        "vocabModalBtn",
        "vocabularyModal",
        "dictPopSaveVocabBtn",
    ):
        assert f'id="{dom_id}"' in html
        assert dom_id in js

    assert "function tickShadowing(" in js
    assert "function initShadowingControls(" in js

    # CSS 오버레이 합성 부하 제거 및 인앱 미니 다이얼로그 통일 확인
    assert ".vocab-card" in css
    assert ".shadowing-ctrl-group" in css
    assert ".modal-dialog-compact" in css
    assert 'id="appDialogModal"' in html
    assert "function showAppDialog(" in js
    assert "function showAppConfirm(" in js
    assert "function showAppAlert(" in js
    assert re.search(r"\b(?:window\.)?(?:confirm|alert|prompt)\s*\(", js) is None

    # 좌상단 브랜드 초기화 및 2단 슬림 통합 데크(시크/버퍼 레일 + 1행 컨트롤 + 2행 메타·AI 챕터·쉐도잉·단일 사이드 토글 슬롯) 구조 검증
    assert 'id="brandResetBtn"' in html
    assert "async function resetWorkspaceToInitial()" in js
    assert "preview-row-single" in html
    assert html.index("liveStageViewport") < html.index("liveHudCaptionPopover") < html.index("liveHudTtsPopover") < html.index("livePlayerHud")
    assert html.index("livePlayerHud") < html.index("liveHudSeekBar") < html.index("bufferTimeline") < html.index("liveStageActions")
    assert html.index("liveStageActions") < html.index("liveWorkProgressWrap") < html.index("liveStatusMessage") < html.index("liveBgmStatusChip")
    assert html.index("liveBgmStatusChip") < html.index("playerBottomToolbar") < html.index("preview-row-view-start") < html.index("liveMediaMetaBar")
    assert html.index("liveMediaMetaBar") < html.index("preview-row-chapter") < html.index("liveChapterWrap") < html.index("preview-row-view-end") < html.index("study-ctrl-bar")
    assert html.index("study-ctrl-bar") < html.index("shadowing-ctrl-group") < html.index("ab-loop-group") < html.index("cp-deck-panel-slot")
    assert "margin-left: auto;\n  justify-content: flex-end;" in css
    assert ".preview-toolbar-live.cp-deck-subrow" in css
    chapter_css_block = css.split(".preview-row-chapter #liveChapterLabel {", 1)[1].split("}", 1)[0]
    assert "white-space: nowrap;" in chapter_css_block
    hud_css_block = css.split(".cp-hud {", 1)[1].split("}", 1)[0]
    assert "width: 100%;" in hud_css_block

    # AI 더빙 서브컨트롤 비활성화(dim) 유지 계약: 언체크 시 숨김이 아닌 is-disabled 스타일 적용
    assert 'id="liveTtsSubControls"' in html
    assert "tts-sub-controls is-disabled" in html
    assert "function syncLiveTtsControlsEnabled(" in js
    assert ".tts-sub-controls.is-disabled" in css
