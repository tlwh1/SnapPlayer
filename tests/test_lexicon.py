"""언어쌍별 통합 자막·TTS 발음 사전(Lexicon) 단위 및 API 통합 테스트."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from core.domain.models import AsrSegment
from core.infra.repository.lexicon_repo import SqliteLexiconRepository
from core.infra.translation.terminology_ko import (
    correct_korean_translation_calques,
    extract_matching_terminology_hints,
)
from core.service.lexicon_service import (
    LexiconService,
    get_default_lexicon_service,
    set_default_lexicon_service,
)
from core.service.translation_helper import translation_batch_cache_keys
from core.service.tts_dubbing_service import normalize_tts_text


def test_lexicon_repo_crud_scope_and_feedback_analytics(tmp_path: Path) -> None:
    repo = SqliteLexiconRepository(tmp_path / "lexicon.db")
    initial_version = repo.version
    assert initial_version >= 1
    assert repo.count_entries() == 0

    e1 = repo.upsert_entry(
        source_lang="en",
        target_lang="ko",
        source_term="Gemini",
        subtitle_target="제미나이",
        tts_target="제미나이",
        avoid_variants=["제미니"],
        domain_tag="AI",
    )
    assert e1.id > 0
    assert repo.version == initial_version + 1
    assert e1.avoid_variants == ("제미니",)

    # 동일 언어쌍+원문+스코프 재등록 시 중복 생성 없이 갱신(upsert)
    e1_dup = repo.upsert_entry(
        source_lang="en",
        target_lang="ko",
        source_term="gemini",
        subtitle_target="제미나이",
        tts_target="제미나이",
        avoid_variants=["제미니", "게미니"],
    )
    assert e1_dup.id == e1.id
    assert repo.count_entries() == 1
    assert e1_dup.avoid_variants == ("제미니", "게미니")

    # 특정 영상 전용(media) 스코프는 전역(global)과 공존하며 해당 media 조회 시 함께 반환
    e_media = repo.upsert_entry(
        source_lang="en",
        target_lang="ko",
        source_term="Gemini",
        subtitle_target="제미나이 스튜디오",
        tts_target="제미나이 스튜디오",
        scope="media",
        media_identity="yt:abc123",
    )
    assert e_media.id != e1.id
    only_global = repo.list_entries(source_lang="en", target_lang="ko", media_identity="")
    assert [e.id for e in only_global] == [e1.id]
    with_media = repo.list_entries(source_lang="en", target_lang="ko", media_identity="yt:abc123")
    assert {e.id for e in with_media} == {e1.id, e_media.id}

    # hit_count 증가 및 피드백 로그/분석 요약
    repo.increment_hits([e1.id])
    ev = repo.record_feedback(
        source_lang="en",
        target_lang="ko",
        source_term="Gemini 4",
        source_sentence="We launched Gemini 4.",
        before_subtitle="제미니4를 출시했습니다.",
        after_subtitle="제미나이 4를 출시했습니다.",
        after_tts="제미나이 포",
        translator_model="gemma3-12b",
    )
    assert ev.id > 0
    summary = repo.get_analytics_summary()
    assert summary["total_entries"] == 2
    assert summary["enabled_entries"] == 2
    assert summary["feedback_events_count"] == 1
    assert summary["top_hit_entries"][0]["source_term"] == "gemini"
    assert summary["top_hit_entries"][0]["hit_count"] == 1

    # 비활성화 및 삭제
    updated = repo.update_entry(e1.id, enabled=False)
    assert updated is not None and updated.enabled is False
    assert repo.count_entries(enabled_only=True) == 1
    assert repo.delete_entry(e1.id) is True
    assert repo.delete_entry(e1.id) is False


def test_lexicon_service_longest_match_josa_and_tts_pronunciation(tmp_path: Path) -> None:
    repo = SqliteLexiconRepository(tmp_path / "lexicon.db")
    svc = LexiconService(repo)

    repo.upsert_entry(
        source_lang="en",
        target_lang="ko",
        source_term="Gemini",
        subtitle_target="제미나이",
        tts_target="제미나이",
        avoid_variants=["제미니"],
    )
    repo.upsert_entry(
        source_lang="en",
        target_lang="ko",
        source_term="Gemini 4",
        subtitle_target="제미나이 4",
        tts_target="제미나이 포",
        avoid_variants=["제미니4", "제미니 4"],
    )

    # 1) 최장 일치('Gemini 4' > 'Gemini') + 오역 금지어('제미니4') + 조사 보존('를')
    fixed, hits = svc.apply_subtitle_corrections(
        "Today we tested Gemini 4 in production.",
        "오늘 프로덕션에서 제미니4를 테스트했습니다.",
        source_lang="en",
        target_lang="ko",
    )
    assert fixed == "오늘 프로덕션에서 제미나이 4를 테스트했습니다."
    assert len(hits) == 1

    # 2) 번역문에 원어('Gemini 4')가 그대로 남은 경우도 자막 표기로 치환 + 조사 보정
    fixed_raw, _ = svc.apply_subtitle_corrections(
        "Gemini 4 is super fast.",
        "Gemini 4은 정말 빠릅니다.",
        source_lang="en",
        target_lang="ko",
    )
    assert fixed_raw == "제미나이 4는 정말 빠릅니다."

    # 3) TTS 발음 변환: '제미나이 4를' -> '제미나이 포를'
    tts_map = svc.build_tts_pronunciation_map(source_lang="en", target_lang="ko")
    assert tts_map["제미나이 4"] == "제미나이 포"
    tts_out = normalize_tts_text(fixed, lang="ko", custom_pronunciations=tts_map)
    assert "제미나이 포를" in tts_out
    assert "4" not in tts_out

    # 4) 저장 전 초안(draft_entry) 포함 실시간 preview 시뮬레이션
    preview = svc.preview_transform(
        source_text="Claude 4 works well with Gemini 4.",
        translated_text="클로드4가 제미니4와 잘 동작합니다.",
        source_lang="en",
        target_lang="ko",
        draft_entry={
            "source_term": "Claude 4",
            "subtitle_target": "클로드 4",
            "tts_target": "클로드 포",
            "avoid_variants": ["클로드4"],
        },
    )
    assert preview["subtitle_after"] == "클로드 4가 제미나이 4와 잘 동작합니다."
    assert "클로드 포가" in preview["tts_text"]
    assert "제미나이 포와" in preview["tts_text"]


def test_lexicon_multilingual_pairs_and_non_korean_tts(tmp_path: Path) -> None:
    repo = SqliteLexiconRepository(tmp_path / "lexicon.db")
    svc = LexiconService(repo)

    repo.upsert_entry(
        source_lang="en",
        target_lang="ja",
        source_term="Gemini 4",
        subtitle_target="Gemini 4",
        tts_target="ジェミニフォー",
        avoid_variants=["ジェミニ4"],
    )

    fixed, _ = svc.apply_subtitle_corrections(
        "Gemini 4 is here.",
        "ジェミニ4が登場しました。",
        source_lang="en",
        target_lang="ja",
    )
    assert fixed == "Gemini 4が登場しました。"

    tts_map = svc.build_tts_pronunciation_map(source_lang="en", target_lang="ja")
    tts_ja = normalize_tts_text(fixed, lang="ja", custom_pronunciations=tts_map)
    assert tts_ja == "ジェミニフォーが登場しました。"


def test_lexicon_partial_cache_key_isolation_and_terminology_override(tmp_path: Path) -> None:
    prev = get_default_lexicon_service()
    repo = SqliteLexiconRepository(tmp_path / "lexicon.db")
    svc = LexiconService(repo)
    set_default_lexicon_service(svc)
    try:
        unrelated_segs = [AsrSegment(index=1, start_sec=0.0, end_sec=2.0, text="The weather is sunny today.", language="en")]
        gemini_segs = [AsrSegment(index=2, start_sec=2.0, end_sec=4.0, text="Let's benchmark Gemini 4 right now.", language="en")]

        keys_unrelated_before = translation_batch_cache_keys(
            "gemma3-12b",
            unrelated_segs,
            context_before=[],
            line_hints=[],
            source_lang="en",
            target_lang="ko",
        )
        keys_gemini_before = translation_batch_cache_keys(
            "gemma3-12b",
            gemini_segs,
            context_before=[],
            line_hints=[],
            source_lang="en",
            target_lang="ko",
        )

        # 사전에 Gemini 4 추가
        repo.upsert_entry(
            source_lang="en",
            target_lang="ko",
            source_term="Gemini 4",
            subtitle_target="제미나이 4",
            tts_target="제미나이 포",
            avoid_variants=["제미니4"],
        )

        keys_unrelated_after = translation_batch_cache_keys(
            "gemma3-12b",
            unrelated_segs,
            context_before=[],
            line_hints=[],
            source_lang="en",
            target_lang="ko",
        )
        keys_gemini_after = translation_batch_cache_keys(
            "gemma3-12b",
            gemini_segs,
            context_before=[],
            line_hints=[],
            source_lang="en",
            target_lang="ko",
        )

        # 무관한 문장의 캐시 키는 유지되고, 매칭 문장의 캐시 키만 부분 무효화되어야 함
        assert keys_unrelated_after == keys_unrelated_before
        assert keys_gemini_after != keys_gemini_before

        # terminology_ko 힌트 추출 및 결정적 교정에도 즉시 연동
        hints = extract_matching_terminology_hints(
            [s.text for s in gemini_segs],
            source_lang="en",
            target_lang="ko",
        )
        assert any("Gemini 4=제미나이 4" in h for h in hints)
        fixed = correct_korean_translation_calques(
            "Let's benchmark Gemini 4 right now.",
            "지금 바로 제미니4를 벤치마크해 봅시다.",
            source_lang="en",
            target_lang="ko",
        )
        assert fixed == "지금 바로 제미나이 4를 벤치마크해 봅시다."
    finally:
        set_default_lexicon_service(prev)


def test_lexicon_suggest_from_inline_edit_and_pack_roundtrip(tmp_path: Path) -> None:
    repo = SqliteLexiconRepository(tmp_path / "lexicon.db")
    svc = LexiconService(repo)

    # 1) 조사 '를'이 공통으로 붙은 편집에서 정확히 용어만 분리
    s1 = svc.suggest_from_inline_edit(
        source_text="I tried Gemini 4 today.",
        before_translated="오늘 제미니4를 써봤어.",
        after_translated="오늘 제미나이 4를 써봤어.",
        source_lang="en",
        target_lang="ko",
    )
    assert s1 is not None
    assert s1["source_term"] == "Gemini 4"
    assert s1["subtitle_target"] == "제미나이 4"
    assert s1["avoid_variants"] == ["제미니4"]

    # 2) '제미니' -> '제미나이' 편집 시 '제미나이' 끝 글자 '이'가 조사로 오인 삭제되지 않아야 함
    s2 = svc.suggest_from_inline_edit(
        source_text="Google announced Gemini today.",
        before_translated="구글이 오늘 제미니 발표했어.",
        after_translated="구글이 오늘 제미나이 발표했어.",
        source_lang="en",
        target_lang="ko",
    )
    assert s2 is not None
    assert s2["subtitle_target"] == "제미나이"
    assert s2["avoid_variants"] == ["제미니"]

    # 3) ASR 핫워드 추출 및 JSON 팩 Export / Import 라운드트립
    repo.upsert_entry(
        source_lang="en",
        target_lang="ko",
        source_term="Gemini 4",
        subtitle_target="제미나이 4",
        tts_target="제미나이 포",
        avoid_variants=["제미니4"],
        domain_tag="AI",
    )
    assert "Gemini 4" in svc.get_asr_hotwords(source_lang="en")

    pack = svc.export_pack(include_feedback=True)
    assert pack["schema_version"] == 1
    assert len(pack["entries"]) == 1

    repo2 = SqliteLexiconRepository(tmp_path / "lexicon2.db")
    svc2 = LexiconService(repo2)
    imported = svc2.import_pack(pack)
    assert imported == {"imported": 1, "skipped": 0}
    items2 = repo2.list_entries()
    assert len(items2) == 1
    assert items2[0].source_term == "Gemini 4"
    assert items2[0].tts_target == "제미나이 포"


def test_lexicon_api_endpoints_and_live_session_side_effect(tmp_path: Path, monkeypatch) -> None:
    import server as srv

    prev_default = get_default_lexicon_service()
    test_repo = SqliteLexiconRepository(tmp_path / "api_lexicon.db")
    test_svc = LexiconService(test_repo)
    monkeypatch.setattr(srv, "lexicon_repo", test_repo)
    monkeypatch.setattr(srv, "lexicon_service", test_svc)
    set_default_lexicon_service(test_svc)

    class _DummySession:
        def __init__(self) -> None:
            self.called_with: Any = None

        def apply_lexicon_to_segments(self, lexicon_service: Any) -> dict[str, Any]:
            self.called_with = lexicon_service
            return {
                "updated_indices": [2],
                "updated_segments": [{"index": 2, "translated_text": "제미나이 4가 나왔습니다."}],
                "tts_invalidate_indices": [2],
            }

    dummy_session = _DummySession()
    monkeypatch.setattr(srv.player_manager, "get_session", lambda sid: dummy_session if sid == "sess-1" else None)

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    try:
        # POST /api/lexicon
        res = client.post(
            "/api/lexicon",
            json={
                "source_lang": "en",
                "target_lang": "ko",
                "source_term": "Gemini 4",
                "subtitle_target": "제미나이 4",
                "tts_target": "제미나이 포",
                "avoid_variants": ["제미니4"],
                "domain_tag": "AI",
                "apply_to_session_id": "sess-1",
                "feedback_source_sentence": "Gemini 4 is out.",
                "feedback_before_subtitle": "제미니4가 나왔습니다.",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        entry_id = body["item"]["id"]
        assert body["enabled_total"] == 1
        assert body["applied"]["updated_indices"] == [2]
        assert dummy_session.called_with is test_svc

        # GET /api/lexicon
        res_list = client.get("/api/lexicon", params={"source_lang": "en", "target_lang": "ko"})
        assert res_list.status_code == 200
        list_data = res_list.json()
        assert len(list_data["items"]) == 1
        assert list_data["analytics"]["feedback_events_count"] == 1

        # POST /api/lexicon/preview
        res_prev = client.post(
            "/api/lexicon/preview",
            json={
                "source_lang": "en",
                "target_lang": "ko",
                "source_text": "Gemini 4 is amazing.",
                "translated_text": "제미니4는 놀랍습니다.",
            },
        )
        assert res_prev.status_code == 200
        prev_data = res_prev.json()
        assert prev_data["subtitle_after"] == "제미나이 4는 놀랍습니다."
        assert "제미나이 포는" in prev_data["tts_text"]

        # POST /api/lexicon/suggest-from-edit
        res_sug = client.post(
            "/api/lexicon/suggest-from-edit",
            json={
                "source_lang": "en",
                "target_lang": "ko",
                "source_text": "Try Gemini 4 now.",
                "before_translated": "지금 제미니4를 써보세요.",
                "after_translated": "지금 제미나이 4를 써보세요.",
            },
        )
        assert res_sug.status_code == 200
        assert res_sug.json()["suggestion"]["source_term"] == "Gemini 4"

        # PATCH /api/lexicon/{id}
        res_patch = client.patch(f"/api/lexicon/{entry_id}", json={"enabled": False})
        assert res_patch.status_code == 200
        assert res_patch.json()["item"]["enabled"] is False
        assert res_patch.json()["enabled_total"] == 0

        # GET /api/lexicon/export & POST /api/lexicon/import
        res_exp = client.get("/api/lexicon/export")
        assert res_exp.status_code == 200
        pack = res_exp.json()
        assert len(pack["entries"]) == 1

        res_imp = client.post("/api/lexicon/import", json={"pack": pack})
        assert res_imp.status_code == 200
        assert res_imp.json()["imported"] == 1

        # DELETE /api/lexicon/{id}
        res_del = client.delete(f"/api/lexicon/{entry_id}")
        assert res_del.status_code == 200
        assert res_del.json()["total"] == 0
    finally:
        set_default_lexicon_service(prev_default)


def test_lexicon_auto_hangul_translit_and_session_apply_hits(tmp_path: Path) -> None:
    from core.domain.models import LivePlayerOptions, SubtitleSegment
    from core.service.live_player_service import LivePlayerSession

    repo = SqliteLexiconRepository(tmp_path / "lex_auto.db")
    svc = LexiconService(repo)

    # 오역 금지어(avoid_variants)를 비워둔 채 등록한 영->한 용어
    gemini_entry = repo.upsert_entry(
        source_lang="en",
        target_lang="ko",
        source_term="Gemini",
        subtitle_target="제미나이",
        tts_target="제미나이",
        avoid_variants=[],
    )
    claude_entry = repo.upsert_entry(
        source_lang="en",
        target_lang="ko",
        source_term="Claude",
        subtitle_target="클로드",
        tts_target="클로드",
        avoid_variants=[],
    )
    g4_entry = repo.upsert_entry(
        source_lang="en",
        target_lang="ko",
        source_term="Gemini 4",
        subtitle_target="제미나이 4",
        tts_target="제미나이 포",
        avoid_variants=[],
    )

    # 1) 실제 사례(#8): 'Gemini -> 제미나이'만으로 이미 번역된 '제미니의' -> '제미나이의' 즉시 교정
    changed_ids: list[int] = []
    fixed, _ = svc.apply_subtitle_corrections(
        "Generative AI ecosystems. He is steering the development of Gemini",
        "생성형 AI 생태계요. 그는 지금 제미니의 네 번째 버전을 개발하고 있으며,",
        source_lang="en",
        target_lang="ko",
        changed_ids_out=changed_ids,
    )
    assert fixed == "생성형 AI 생태계요. 그는 지금 제미나이의 네 번째 버전을 개발하고 있으며,"
    assert gemini_entry.id in changed_ids

    # 2) '클러드'는 '클로드'로 교정하되, 유사하지만 별개 단어인 '클라우드'나 일반 한국어 어휘는 오탐하지 않아야 함
    fixed_claude, _ = svc.apply_subtitle_corrections(
        "Claude runs well in cloud storage.",
        "클러드는 클라우드 스토리지에서 잘 동작합니다.",
        source_lang="en",
        target_lang="ko",
    )
    assert fixed_claude == "클로드는 클라우드 스토리지에서 잘 동작합니다."

    # 3) 숫자 포함 용어('Gemini 4 -> 제미나이 4'): 다른 숫자('제미나이 3')를 덮어쓰지 않고, '제미니4'만 교정해야 함
    fixed_num, _ = svc.apply_subtitle_corrections(
        "Gemini 4 beats Gemini 3 in benchmarks.",
        "벤치마크에서 제미니4가 제미나이 3을 앞섭니다.",
        source_lang="en",
        target_lang="ko",
    )
    assert fixed_num == "벤치마크에서 제미나이 4가 제미나이 3을 앞섭니다."

    # 4) LivePlayerSession.apply_lexicon_to_segments 호출 시 기존 자막 즉시 교정 + hit_count 누적 검증
    from config import AppSettings

    sess = LivePlayerSession(
        "lex-sess-1",
        LivePlayerOptions(
            video_path=tmp_path / "sample.mp4",
            source_lang="en",
            target_lang="ko",
            use_saved_state=False,
        ),
        AppSettings(data_dir=tmp_path / "data"),
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
    )
    sess.detected_language = "en"
    sess._segments = [
        SubtitleSegment(
            index=8,
            start_sec=39.0,
            end_sec=43.0,
            source_text="Generative AI ecosystems. He is steering the development of Gemini",
            translated_text="생성형 AI 생태계요. 그는 지금\n제미니의 네 번째 버전을 개발하고 있으며,",
            source_lang="en",
            target_lang="ko",
        ),
        SubtitleSegment(
            index=9,
            start_sec=43.0,
            end_sec=46.0,
            source_text="Using Claude for coding.",
            translated_text="코딩에 클러드를 쓰고 있습니다.",
            source_lang="en",
            target_lang="ko",
        ),
    ]
    applied = sess.apply_lexicon_to_segments(svc)
    assert applied["updated_indices"] == [8, 9]
    assert "제미나이의" in sess._segments[0].translated_text
    assert "클로드" in sess._segments[1].translated_text
    assert applied["tts_invalidate_indices"] == [8, 9]

    items_by_id = {it.id: it for it in repo.list_entries()}
    assert items_by_id[gemini_entry.id].hit_count >= 1
    assert items_by_id[claude_entry.id].hit_count >= 1
    assert g4_entry.id in items_by_id


def test_lexicon_flexible_spacing_and_builtin_auto_correction(tmp_path: Path) -> None:
    """사용자 사전 없이도 핵심 AI/카메라 패턴을 자동 교정하고, 사용자 사전은 띄어쓰기/하이픈 변형을 자동 포괄해야 합니다."""
    repo = SqliteLexiconRepository(tmp_path / "lex_flex.db")
    svc = LexiconService(repo)
    repo.upsert_entry(
        source_term="Super Widget 2",
        subtitle_target="슈퍼 위젯 2",
        tts_target="슈퍼 위젯 투",
        avoid_variants=["슈퍼위젯2"],
        source_lang="en",
        target_lang="ko",
    )

    fixed_no_space, matched1 = svc.apply_subtitle_corrections(
        "Testing Super Widget2 performance.",
        "Super Widget2를 테스트합니다.",
        source_lang="en",
        target_lang="ko",
    )
    assert len(matched1) == 1
    assert fixed_no_space == "슈퍼 위젯 2를 테스트합니다."

    fixed_ko_calque, matched2 = svc.apply_subtitle_corrections(
        "Testing Super-Widget-2 performance.",
        "슈퍼위젯2를 테스트합니다.",
        source_lang="en",
        target_lang="ko",
    )
    assert len(matched2) == 1
    assert fixed_ko_calque == "슈퍼 위젯 2를 테스트합니다."

    # 빈 사용자 사전(Lexicon=0건) 환경에서도 내장 번역/표기 자동 교정 (Gemini, Gemini 4, wide angle lens)
    empty_svc = LexiconService(SqliteLexiconRepository(tmp_path / "empty_lex.db"))
    prev_svc = get_default_lexicon_service()
    set_default_lexicon_service(empty_svc)
    try:
        assert (
            correct_korean_translation_calques("Gemini 4 is fast", "제미니 4를 써봤어")
            == "제미나이 4를 써봤어"
        )
        assert (
            correct_korean_translation_calques("Google Gemini model", "구글 Gemini 모델 출시")
            == "구글 제미나이 모델 출시"
        )
        assert (
            correct_korean_translation_calques("Shot on wide angle lens", "wide angle lens로 찍었다")
            == "광각 렌즈로 찍었다"
        )
        assert (
            correct_korean_translation_calques("Try a wide-angle lens", "와이드 앵글 렌즈로 찍었다")
            == "광각 렌즈로 찍었다"
        )
        # 점성술 문맥에서는 Gemini를 AI 고유명사 규칙으로 덮어쓰지 않아야 함
        assert (
            correct_korean_translation_calques("Gemini horoscope prediction", "쌍둥이자리 제미니 별자리 운세")
            == "쌍둥이자리 제미니 별자리 운세"
        )
    finally:
        set_default_lexicon_service(prev_svc)


def test_lexicon_scan_unhandled_session_impact_and_correction_history(tmp_path: Path) -> None:
    """세션 영향 자막 수 미리보기, 미등록 용어 스캔, 세그먼트 교정 이력(corrections) 기록을 검증합니다."""
    import server as srv
    from core.domain.models import SubtitleSegment
    from core.service.live_player_service import LivePlayerOptions, LivePlayerSession
    from config import AppSettings

    repo = SqliteLexiconRepository(tmp_path / "lex_scan.db")
    svc = LexiconService(repo)
    repo.upsert_entry(
        source_lang="en",
        target_lang="ko",
        source_term="AlreadyMapped",
        subtitle_target="이미등록",
        tts_target="이미등록",
    )

    sample_segs = [
        {"index": 1, "source_text": "Use LangGraph with Qdrant and Anthropic.", "translated_text": "LangGraph와 Qdrant 그리고 Anthropic을 사용하세요."},
        {"index": 2, "source_text": "LangGraph makes workflows easy.", "translated_text": "LangGraph가 워크플로를 쉽게 만듭니다."},
        {"index": 3, "source_text": "AlreadyMapped is fine.", "translated_text": "이미등록은 괜찮아요."},
    ]

    # 1) 세션 영향 미리보기(session_impact)
    prev = svc.preview_transform(
        source_text="Use LangGraph with Qdrant.",
        translated_text="LangGraph와 Qdrant를 사용하세요.",
        source_lang="en",
        target_lang="ko",
        draft_entry={
            "source_term": "LangGraph",
            "subtitle_target": "랭그래프",
            "tts_target": "랭그래프",
        },
        session_segments=sample_segs,
    )
    assert prev["subtitle_after"] == "랭그래프와 Qdrant를 사용하세요."
    assert prev["session_impact"]["total_segments"] == 3
    assert prev["session_impact"]["matched_count"] == 2
    assert prev["session_impact"]["subtitle_change_count"] == 2
    assert prev["session_impact"]["tts_change_count"] == 2

    # 2) 미등록 용어 스캔: LangGraph(2회), Qdrant(1회)은 잡히고 Anthropic(내장사전)/AlreadyMapped(사용자사전)은 제외되어야 함
    scanned = svc.scan_unhandled_terms(sample_segs, source_lang="en", target_lang="ko")
    scanned_terms = {it["term"].lower(): it for it in scanned}
    assert "langgraph" in scanned_terms
    assert scanned_terms["langgraph"]["count"] == 2
    assert scanned_terms["langgraph"]["in_translated"] is True
    assert "qdrant" in scanned_terms
    assert "anthropic" not in scanned_terms
    assert "alreadymapped" not in scanned_terms

    # 3) LivePlayerSession.apply_lexicon_to_segments 교정 이력(corrections) 기록 및 API /scan-unhandled 검증
    orig_repo, orig_svc = srv.lexicon_repo, srv.lexicon_service
    srv.lexicon_repo = repo
    srv.lexicon_service = svc
    try:
        client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        scan_res = client.post(
            "/api/lexicon/scan-unhandled",
            json={"segments": sample_segs, "source_lang": "en", "target_lang": "ko"},
        )
        assert scan_res.status_code == 200
        scan_body = scan_res.json()
        assert scan_body["scanned_segments"] == 3
        assert any(it["term"] == "LangGraph" for it in scan_body["items"])

        repo.upsert_entry(
            source_lang="en",
            target_lang="ko",
            source_term="LangGraph",
            subtitle_target="랭그래프",
            tts_target="랭그래프",
        )
        sess = LivePlayerSession(
            "lex-corr-sess",
            LivePlayerOptions(video_path=tmp_path / "v.mp4", source_lang="en", target_lang="ko", use_saved_state=False),
            AppSettings(data_dir=tmp_path / "d2"),
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
        )
        sess.detected_language = "en"
        sess._segments = [
            SubtitleSegment(
                index=1,
                start_sec=0.0,
                end_sec=3.0,
                source_text="Use LangGraph right now.",
                translated_text="지금 LangGraph를 쓰세요.",
                source_lang="en",
                target_lang="ko",
            )
        ]
        applied = sess.apply_lexicon_to_segments(svc)
        assert applied["updated_indices"] == [1]
        corrs = applied["updated_segments"][0]["corrections"]
        assert len(corrs) == 1
        assert corrs[0]["kind"] == "lexicon"
        assert corrs[0]["before"] == "지금 LangGraph를 쓰세요."
        assert "랭그래프" in corrs[0]["after"]
        assert any("LangGraph → 랭그래프" in r for r in corrs[0]["rules"])
    finally:
        srv.lexicon_repo = orig_repo
        srv.lexicon_service = orig_svc

