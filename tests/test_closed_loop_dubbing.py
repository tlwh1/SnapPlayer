"""Phase 3 번역 ↔ TTS 폐루프 간결화(condense-dub) 단위·API 테스트."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi.testclient import TestClient

import server as srv
from core.service.translation_helper import condense_dubbing_candidate


class _StubTranslator:
    def __init__(self, output: str, translator_id: str = "llm_local", is_loaded: bool = True) -> None:
        self.output = output
        self.translator_id = translator_id
        self.is_loaded = is_loaded
        self.calls = 0
        self.last_items = []

    def condense_for_dubbing_batch(self, items: list[dict[str, Any]], **_: Any) -> list[str]:
        self.calls += 1
        self.last_items = items
        return [self.output for _ in items]


def test_condense_dubbing_candidate_skips_when_within_budget() -> None:
    tr = _StubTranslator("짧아진 대사.")
    out = condense_dubbing_candidate(
        source_text="I went to the store yesterday afternoon.",
        current_text="어제 오후에 저는 가게에 다녀왔습니다.",
        slot_budget_sec=2.0,
        raw_duration_sec=2.4,  # 1.2x < 1.35x
        translator=tr,
    )
    assert out["accepted"] is False
    assert out["reason"] == "within_budget"
    assert tr.calls == 0


def test_spoken_phrase_shortening_requires_measured_gain_and_respects_glossary() -> None:
    original = "같은 방법을 사용해서 검사하면 안 돼요."
    rewritten = "같은 방법으로 검사하면 안 돼요."
    params = dict(
        source_text="You must not check using the same method.",
        current_text=original, slot_budget_sec=1.6, raw_duration_sec=2.8,
        translator=None, expected_register="polite",
    )
    result = condense_dubbing_candidate(**params, duration_predictor=lambda _text: 2.05)
    assert result["accepted"] is True
    assert result["reason"] == "condensed_spoken_phrases"
    assert result["dub_text"] == rewritten
    near_limit = {**params, "raw_duration_sec": 2.2}
    assert condense_dubbing_candidate(**near_limit, duration_predictor=lambda _text: 1.78)["accepted"]
    assert condense_dubbing_candidate(**near_limit, duration_predictor=lambda _text: 2.15)["reason"] == "within_budget"
    assert not condense_dubbing_candidate(**params, duration_predictor=lambda _text: 2.72)["accepted"]
    assert not condense_dubbing_candidate(
        **params, glossary="using the same method=같은 방법을 사용해서", duration_predictor=lambda _text: 2.05,
    )["accepted"]

    from core.service.translation_helper import _shorten_korean_spoken_phrases

    assert _shorten_korean_spoken_phrases("확인을 하고 다음으로 넘어가세요.", "") == "확인하고 다음으로 넘어가세요."
    assert _shorten_korean_spoken_phrases("검사를 하루 미루세요.", "") == "검사를 하루 미루세요."


def test_condense_dubbing_candidate_handles_invalid_budget() -> None:
    tr = _StubTranslator("짧은 문장.")
    out = condense_dubbing_candidate(
        source_text="Hello world",
        current_text="안녕하세요 여러분 반갑습니다.",
        slot_budget_sec=0.0,
        raw_duration_sec=3.0,
        translator=tr,
    )
    assert out["accepted"] is False
    assert out["reason"] == "invalid_input"
    assert tr.calls == 0


def test_condense_dubbing_candidate_rejects_quantity_mismatch() -> None:
    tr = _StubTranslator("매일 2시간마다 3알 드세요.")
    out = condense_dubbing_candidate(
        source_text="Take 2 pills every 6 hours with water.",
        current_text="물과 함께 6시간마다 알약 2알을 복용하세요.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.8,
        translator=tr,
    )
    assert out["accepted"] is False
    assert out["reason"] == "quantity_mismatch"
    assert "quantity_mismatch" in out["risks"]


def test_condense_dubbing_candidate_rejects_missing_negation() -> None:
    tr = _StubTranslator("그건 정말 사실이에요.")
    out = condense_dubbing_candidate(
        source_text="That is definitely not true at all in any way.",
        current_text="그것은 어떤 면에서도 전혀 사실이 아닙니다.",
        slot_budget_sec=1.4,
        raw_duration_sec=2.7,
        translator=tr,
    )
    assert out["accepted"] is False
    assert "missing_negation" in out["risks"]


def test_condense_dubbing_candidate_rejects_register_drift() -> None:
    tr = _StubTranslator("지금 바로 시스템 안내 시작해.")
    out = condense_dubbing_candidate(
        source_text="Let us begin the detailed system walkthrough right now.",
        current_text="지금 바로 상세한 시스템 안내를 모두 함께 시작하도록 하겠습니다.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.9,
        translator=tr,
        expected_register="yo",
    )
    assert out["accepted"] is False
    assert "register_mismatch" in out["risks"]


def test_condense_dubbing_candidate_accepts_verified_shorter_text() -> None:
    tr = _StubTranslator("6시간마다 2알씩 드세요.")
    out = condense_dubbing_candidate(
        source_text="Take 2 pills every 6 hours with water.",
        current_text="물과 함께 6시간마다 알약 2알을 꼭 복용해 주세요.",
        slot_budget_sec=1.6,
        raw_duration_sec=3.2,
        translator=tr,
        expected_register="yo",
    )
    assert out["accepted"] is True
    assert out["dub_text"] == "6시간마다 2알씩 드세요."
    assert out["reason"] == "condensed"
    assert tr.calls == 1
    assert tr.last_items[0]["sec"] == 1.6
    assert 4 <= tr.last_items[0]["budget"] < tr.last_items[0]["spoken_len"]
    assert tr.last_items[0]["register"] == "polite"


def test_casual_condensation_does_not_restore_audience_honorifics() -> None:
    outcome = condense_dubbing_candidate(
        source_text="As you can see, your photo is darker.",
        current_text="보다시피, 지금 화면에서 확인할 수 있듯이 네 사진은 훨씬 더 어두워.",
        slot_budget_sec=2.0,
        raw_duration_sec=4.0,
        translator=_StubTranslator("보시다시피, 여러분의 사진이 어두워."),
        expected_register="casual",
    )
    assert outcome["accepted"] is True
    assert outcome["dub_text"] == "보다시피, 네 사진이 어두워."


@dataclass
class _StubSession:
    generation_id: int
    detected_language: str = "en"

    class _Opts:
        video_path = "https://example.com/watch?v=1"
        translator_backend = "llm_local"
        translator_model = "dummy"

    options = _Opts()

    def _effective_glossary(self) -> str:
        return ""


def test_condense_dub_endpoint_stale_generation_rejected(monkeypatch) -> None:
    sess = _StubSession(generation_id=5)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda sid: sess if sid == "s1" else None)

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/condense-dub",
        json={
            "source_text": "Take 2 pills every 6 hours.",
            "current_text": "6시간마다 알약 2개를 복용하세요.",
            "slot_budget_sec": 1.5,
            "raw_duration_sec": 2.8,
            "session_id": "s1",
            "generation_id": 4,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is False
    assert body["reason"] == "stale_generation"
    assert body["generation_id"] == 5


def test_condense_dub_endpoint_skips_unloaded_local_llm(monkeypatch) -> None:
    unloaded = _StubTranslator("짧음", translator_id="llm_local", is_loaded=False)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda _sid: None)
    monkeypatch.setattr(srv.shared_translator_registry, "get_translator", lambda _opts: unloaded)

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/condense-dub",
        json={
            "source_text": "Take 2 pills every 6 hours.",
            "current_text": "6시간마다 알약 2개를 복용하세요.",
            "slot_budget_sec": 1.5,
            "raw_duration_sec": 2.8,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is False
    assert body["reason"] == "translator_unavailable"
    assert unloaded.calls == 0


def test_condense_dub_endpoint_accepts_verified_candidate(monkeypatch) -> None:
    sess = _StubSession(generation_id=7)
    tr = _StubTranslator("6시간마다 2알씩 드세요.", translator_id="llm_local", is_loaded=True)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda sid: sess if sid == "s1" else None)
    monkeypatch.setattr(srv.player_manager._translator_registry, "get_translator", lambda _opts: tr)

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/condense-dub",
        json={
            "source_text": "Take 2 pills every 6 hours with water.",
            "current_text": "물과 함께 6시간마다 알약 2알을 꼭 복용해 주세요.",
            "slot_budget_sec": 1.6,
            "raw_duration_sec": 3.2,
            "session_id": "s1",
            "generation_id": 7,
            "expected_register": "yo",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is True
    assert body["dub_text"] == "6시간마다 2알씩 드세요."
    assert body["generation_id"] == 7
    assert tr.calls == 1


def test_condense_dub_endpoint_prefers_explicit_cue_language(monkeypatch) -> None:
    import asyncio

    from api.routers.tts import condense_dubbing_text_endpoint
    from api.schemas import TtsCondenseDubRequest
    from core.service import translation_helper

    session = _StubSession(generation_id=7)
    translator = _StubTranslator("20분 남았어요.", translator_id="llm_local", is_loaded=True)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda _sid: session)
    monkeypatch.setattr(srv.player_manager._translator_registry, "get_translator", lambda _opts: translator)
    observed = []

    def collect(**kwargs):
        observed.append(kwargs["source_lang"])
        return {"accepted": True}

    monkeypatch.setattr(translation_helper, "condense_dubbing_candidate", collect)
    payload = {
        "source_text": "Il reste 20 minutes.",
        "current_text": "20분이 남았습니다.",
        "slot_budget_sec": 1.5,
        "raw_duration_sec": 3.0,
        "session_id": "mixed-session",
    }
    for data in ({**payload, "source_lang": "fr"}, payload, {**payload, "source_lang": "mixed"}):
        assert asyncio.run(condense_dubbing_text_endpoint(TtsCondenseDubRequest(**data)))["accepted"]
    assert observed == ["fr", "en", "en"]


def test_predicted_dub_checks_gain_and_avoids_translation_for_fitting_cues(monkeypatch) -> None:
    import asyncio

    from api.routers.tts import condense_dubbing_text_endpoint
    from api.schemas import TtsCondenseDubRequest

    original = "물과 함께 여섯 시간마다 약 두 알을 복용하세요."
    shortened = "물과 함께 6시간마다 2알씩 드세요."
    tr = _StubTranslator(shortened, translator_id="llm_local", is_loaded=True)
    sess = _StubSession(generation_id=7)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda _sid: sess)
    monkeypatch.setattr(srv.player_manager._translator_registry, "get_translator", lambda _opts: tr)
    request = TtsCondenseDubRequest(
        source_text="Take two pills with water every six hours.",
        current_text=original,
        slot_budget_sec=1.8,
        session_id="s1",
        generation_id=7,
        expected_register="yo",
        prediction_voice_id="M1",
    )
    durations = {original: 2.1, shortened: 1.64}
    monkeypatch.setattr(
        srv.tts_dubbing_service, "predict_supertonic_duration", lambda text, **_opts: durations[text],
    )
    assert asyncio.run(condense_dubbing_text_endpoint(request))["reason"] == "within_budget"
    assert tr.calls == 0

    durations[original] = 3.2
    result = asyncio.run(condense_dubbing_text_endpoint(request))
    assert result["accepted"] is True
    assert result["dub_text"] == shortened
    assert tr.calls == 1

    durations[shortened] = 3.0
    result = asyncio.run(condense_dubbing_text_endpoint(request))
    assert result["reason"] == "insufficient_predicted_gain"
    assert result["dub_text"] == original


def test_condense_dubbing_rejects_omitted_specific_and_accepts_preserved_qualifier() -> None:
    src = "I guess it really depends on the specific question you are asking her."
    cur = "그녀에게 어떤 구체적인 질문을 하느냐에 따라 정말 달라지는 것 같네요."

    # P3.1-A: 구체 한정어(specific) 누락 후보는 거부되어야 함
    bad_tr = _StubTranslator("그녀에게 무엇을 물어보느냐에 따라 달라요.")
    bad_out = condense_dubbing_candidate(
        source_text=src,
        current_text=cur,
        slot_budget_sec=2.0,
        raw_duration_sec=3.1,
        translator=bad_tr,
        expected_register="yo",
    )
    assert bad_out["accepted"] is False
    assert "missing_qualifier_specific" in bad_out["risks"]

    # 구체 한정어(정확히)와 의문 의미가 보존된 간결 대사는 채택 가능해야 함
    good_tr = _StubTranslator("그녀에게 정확히 뭘 묻느냐에 따라 달라지는 것 같아요.")
    good_out = condense_dubbing_candidate(
        source_text=src,
        current_text=cur,
        slot_budget_sec=2.0,
        raw_duration_sec=3.1,
        translator=good_tr,
        expected_register="yo",
    )
    assert good_out["accepted"] is True
    assert good_out["dub_text"] == "그녀에게 정확히 뭘 묻느냐에 따라 달라지는 것 같아요."


def test_condense_dubbing_preserves_only_at_least_unless_temporal_and_question() -> None:
    # 1) only 누락 거부
    out_only = condense_dubbing_candidate(
        source_text="Only administrators can change the backup policy.",
        current_text="오직 관리자만 백업 정책을 변경할 수 있습니다.",
        slot_budget_sec=1.6,
        raw_duration_sec=2.8,
        translator=_StubTranslator("관리자가 백업 정책을 바꿉니다."),
    )
    assert out_only["accepted"] is False
    assert "missing_qualifier_only" in out_only["risks"]

    # 2) at least 누락 거부
    out_least = condense_dubbing_candidate(
        source_text="You need at least 3 backups before deploying.",
        current_text="배포 전에 최소 3개의 백업이 필요합니다.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.7,
        translator=_StubTranslator("배포 전에 3개 백업이 필요해요."),
    )
    assert out_least["accepted"] is False
    assert "missing_qualifier_at_least" in out_least["risks"]

    # 3) unless 누락 거부
    out_unless = condense_dubbing_candidate(
        source_text="Do not restart the node unless the queue is empty.",
        current_text="대기열이 비어 있지 않으면 노드를 재시작하지 마세요.",
        slot_budget_sec=1.6,
        raw_duration_sec=2.9,
        translator=_StubTranslator("대기열 확인 후 노드를 재시작하지 마세요."),
    )
    assert out_unless["accepted"] is False
    assert "missing_qualifier_unless_except" in out_unless["risks"]

    # 4) 의문형 -> 평서형 변질 거부
    out_q = condense_dubbing_candidate(
        source_text="Did you really test that module?",
        current_text="그 모듈을 정말 테스트해 보셨나요?",
        slot_budget_sec=1.3,
        raw_duration_sec=2.3,
        translator=_StubTranslator("그 모듈을 테스트했어요."),
    )
    assert out_q["accepted"] is False
    assert "sentence_type_mismatch" in out_q["risks"]

    # 5) 시간 관계(before -> 후) 변질 거부
    out_time = condense_dubbing_candidate(
        source_text="Save the snapshot before you close the session.",
        current_text="세션을 닫기 전에 스냅샷을 저장하세요.",
        slot_budget_sec=1.4,
        raw_duration_sec=2.6,
        translator=_StubTranslator("닫은 후에 저장하세요."),
    )
    assert out_time["accepted"] is False
    assert "temporal_order_mismatch" in out_time["risks"]


def test_engine_speed_profile_caps_and_gpu_exclusion() -> None:
    from core.service.tts_dubbing_service import get_engine_speed_profile

    sup_native = get_engine_speed_profile("supertonic", base_speed=1.08, isochronous_mode=False)
    assert sup_native["closed_loop_eligible"] is True
    assert sup_native["supports_native_speed"] is True
    assert sup_native["native_speed_cap"] == 1.58
    assert sup_native["wsola_stretch_cap"] == 1.42
    assert sup_native["effective_speed_cap"] == 1.58

    qwen = get_engine_speed_profile("qwen3", base_speed=1.08, isochronous_mode=True)
    assert qwen["closed_loop_eligible"] is False
    assert qwen["supports_native_speed"] is False

    clone = get_engine_speed_profile("qwen3_clone", base_speed=1.08, isochronous_mode=False)
    assert clone["closed_loop_eligible"] is False

    edge = get_engine_speed_profile("edge_tts", base_speed=1.08, isochronous_mode=True)
    assert edge["closed_loop_eligible"] is False


def test_condense_dubbing_allows_valid_korean_paraphrases_without_false_rejection() -> None:
    # 1) "at least 3" -> "3개 이상" 정상 의역은 기각하지 않아야 함
    out_ge = condense_dubbing_candidate(
        source_text="You need at least 3 backups before deploying.",
        current_text="배포 전 최소 3개의 백업이 꼭 필요합니다.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.7,
        translator=_StubTranslator("배포 전 백업 3개 이상 필요해요."),
    )
    assert out_ge["accepted"] is True

    # 2) "not only A but also B" 누적 표현 축약 시 배타 한정어(only)로 오인해 기각하지 않아야 함
    out_not_only = condense_dubbing_candidate(
        source_text="This design is not only faster, but also much safer for users.",
        current_text="이 설계는 더 빠를 뿐만 아니라 사용자에게도 훨씬 안전합니다.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.8,
        translator=_StubTranslator("더 빠르고 훨씬 안전한 설계입니다."),
    )
    assert out_not_only["accepted"] is True

    # 3) 띄어쓰기 없는 부정어('안돼요', '못해요') 보존 정상 통과 확인
    out_neg = condense_dubbing_candidate(
        source_text="You cannot skip the backup check here.",
        current_text="여기서는 백업 점검을 절대 건너뛸 수 없습니다.",
        slot_budget_sec=1.3,
        raw_duration_sec=2.5,
        translator=_StubTranslator("백업 점검 생략은 안돼요."),
    )
    assert out_neg["accepted"] is True


def test_tts_predictor_does_not_force_concise_subtitle_distortion_and_preserves_glossary(tmp_path) -> None:
    from core.domain.models import AsrSegment
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.service.translation_helper import translate_chunk_with_cache

    seen_concise_flags: list[bool] = []

    class _HintInspectingTranslator:
        def translate_batch(self, texts, *, line_hints=None, on_group_translated=None, **kwargs):
            seen_concise_flags.extend(bool((h or {}).get("concise")) for h in (line_hints or []))
            out = ["작년에 후지 GFX 시스템으로 바꿨어요." for _ in texts]
            if on_group_translated:
                on_group_translated(list(range(len(out))), out)
            return out

    res = translate_chunk_with_cache(
        [AsrSegment(1, 0.0, 2.0, "I swapped to the Fuji GFX system last year.", language="en")],
        _HintInspectingTranslator(),
        SqliteTranslationCache(tmp_path / "dub_screen_sub.db"),
        source_lang="en",
        target_lang="ko",
        model_cache_key="screen-sub-no-concise",
        use_cache=False,
        context_before=[],
        concise_dubbing=False,
        dub_duration_predictor=lambda _txt: 1.5,
    )
    assert res[0].translated_text == "작년에 후지 GFX 시스템으로 바꿨어요."
    assert seen_concise_flags == [False]

    # 더빙 압축 후보가 용어집 목표어('후지')를 누락하면 즉시 거부되어야 함
    dropped_gl = condense_dubbing_candidate(
        source_text="I swapped from Nikon to Fuji last year.",
        current_text="작년에 니콘에서 후지로 바꿨어요.",
        slot_budget_sec=1.2,
        raw_duration_sec=2.4,
        translator=_StubTranslator("작년에 바꿨어요."),
        glossary="Fuji=후지\nNikon=니콘",
    )
    assert dropped_gl["accepted"] is False
    assert dropped_gl["reason"] == "glossary_term_dropped"


