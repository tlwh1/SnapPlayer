"""Selective Quality Gate · 다중 후보 MBR 재순위화 · 자동 용어집 백그라운드 시딩 테스트."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import pytest

from config import AppSettings
from core.domain.models import AsrSegment, LivePlayerOptions, SubtitleSegment
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.quality_gate import (
    detect_translation_quality_risks,
    select_best_translation_candidate,
)
from core.infra.translation.register_consistency import SpeakerRegisterTracker
from core.service.live_player_service import LivePlayerSession
from core.service.translation_helper import translate_chunk_with_cache


def test_quality_gate_flags_risky_lines_and_ignores_clean_subtitles() -> None:
    # 1) 깔끔한 한국어 + 허용 약어/용어집 단어는 위험 신호 없음
    assert (
        detect_translation_quality_risks(
            "Now we open Lightroom and check the HDR exposure.",
            "이제 Lightroom을 켜고 HDR 노출을 확인해 봐.",
            source_lang="en",
            target_lang="ko",
            expected_register="casual",
            glossary_terms={"lightroom"},
        )
        == []
    )

    # 2) 미번역 영문 잔존, 가나 누수, 어조 불일치, 원문 그대로 복사 탐지
    assert "untranslated_english" in detect_translation_quality_risks(
        "You should check the brightness slider before exporting.",
        "내보내기 전에 check the brightness 조절해.",
        expected_register="casual",
    )
    assert "untranslated_cjk" in detect_translation_quality_risks(
        "おはようございます",
        "좋은 아침です",
        source_lang="ja",
    )
    assert "register_mismatch" in detect_translation_quality_risks(
        "It looks super natural.",
        "엄청 자연스러워요.",
        expected_register="casual",
    )
    assert "source_copy" in detect_translation_quality_risks(
        "This camera handles shadows effortlessly.",
        "This camera handles shadows effortlessly.",
    )
    assert "truncated_meaning" in detect_translation_quality_risks(
        "We walked across the entire glacier before sunrise to catch that warm blue hour glow.",
        "해 뜨기 전.",
    )


def test_select_best_translation_candidate_prefers_risk_free_and_consistent_candidate() -> None:
    best = select_best_translation_candidate(
        "You can adjust the mask opacity right here.",
        [
            "여기에서 mask opacity를 조절할 수 있습니다.",
            "여기서 마스크 투명도를 바로 조절할 수 있어.",
            "여기서 바로 마스크 투명도를 조절할 수 있어.",
        ],
        source_lang="en",
        target_lang="ko",
        expected_register="casual",
    )
    assert "마스크 투명도" in best
    assert "mask" not in best


def test_selective_reflection_fixes_only_risky_lines_and_reranks_stubborn_cases(tmp_path: Path) -> None:
    cache = SqliteTranslationCache(tmp_path / "sel_cache.db")
    segs = [
        AsrSegment(1, 0.0, 2.5, "Today we are checking color harmony.", language="en", speaker="S1"),
        AsrSegment(2, 2.7, 5.5, "Adjust the contrast curve carefully before saving.", language="en", speaker="S1"),
    ]
    refine_calls: list[tuple[list[str], Optional[float]]] = []
    partial_updates: list[list[SubtitleSegment]] = []

    class SelectiveMockTranslator:
        def translate_batch(self, texts, *, on_group_translated=None, **kwargs):
            # 1번 줄은 완벽한 반말, 2번 줄은 미번역 영단어+존댓말 위험 문장 반환
            res = [
                "오늘은 색 조화를 살펴볼 거야.",
                "저장하기 전에 contrast curve 조심해서 조절하세요.",
            ]
            if on_group_translated is not None:
                on_group_translated([0, 1], res)
            return res

        def refine_batch(self, texts, drafts, *, temperature=None, **kwargs):
            refine_calls.append((list(texts), temperature))
            # 1차 선별 교정에서는 여전히 미번역 2단어(contrast curve)를 남겼다고 가정 -> 2차 diversity sample 유도
            if temperature is not None and temperature <= 0.45:
                return ["저장 전에 contrast curve 조심해서 조절해 봐."]
            return ["저장하기 전에 대비 곡선을 조심해서 조절해 봐."]

    tracker = SpeakerRegisterTracker(preferred_register="casual")
    out = translate_chunk_with_cache(
        segs,
        SelectiveMockTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="test-model",
        use_cache=True,
        context_before=[],
        reflection_pass=False,
        selective_reflection=True,
        on_partial_translated=lambda batch: partial_updates.append(list(batch)),
        register_tracker=tracker,
    )
    # 정상인 1번 줄은 건너뛰고 위험한 2번 줄만 선별 검수 + 재순위화됨
    assert len(refine_calls) == 2
    assert all(len(c[0]) == 1 and "contrast curve" in c[0][0] for c in refine_calls)
    assert refine_calls[0][1] == 0.38
    assert refine_calls[1][1] == 0.58
    assert out[0].translated_text == "오늘은 색 조화를 살펴볼 거야."
    assert out[1].translated_text == "저장하기 전에 대비 곡선을 조심해서 조절해 봐."
    # 스트리밍 partial UI에도 개선된 2번 대사가 후속 업데이트(tier="refined")로 전파됨
    assert any(
        sub.index == 2 and sub.translated_text == "저장하기 전에 대비 곡선을 조심해서 조절해 봐."
        for batch in partial_updates
        for sub in batch
    )


def test_live_session_auto_glossary_background_seeding_preserves_user_priority(tmp_path: Path) -> None:
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"fake")
    opts = LivePlayerOptions(
        video_path=video,
        glossary="TK9=티케이나인",
        asr_hotwords="Lightroom",
        auto_glossary=True,
    )
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()
    session = LivePlayerSession(
        "sess_ag",
        opts,
        settings,
        audio_extractor=None,  # type: ignore[arg-type]
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )
    session._segments = [
        SubtitleSegment(1, 0.0, 4.0, "Using TK9 and RapidMask makes exposure blending simple and clean.", "번역 1"),
        SubtitleSegment(2, 4.0, 8.0, "Sean Bagshaw demonstrates luminosity masks in Photoshop.", "번역 2"),
        SubtitleSegment(3, 8.0, 12.0, "Check out the Iceland Highlands complete workflow.", "번역 3"),
    ]
    session.detected_language = "en"
    snapshot_init, sub_q = session.subscribe_with_snapshot()
    assert snapshot_init["auto_glossary_count"] == 0

    class GlossaryMockTranslator:
        def complete_chat(self, sys_p, user_p, **kwargs):
            return "TK9=티케이9\nRapidMask=래피드 마스크\nSean Bagshaw=션 백쇼"

    session._maybe_start_auto_glossary(GlossaryMockTranslator(), session.generation_id)
    assert session._auto_glossary_thread is not None
    session._auto_glossary_thread.join(timeout=3.0)

    merged = session._effective_glossary()
    # 사용자 용어집(TK9=티케이나인)은 우선 유지되고, 새 용어만 병합되어야 함
    assert "TK9=티케이나인" in merged
    assert "TK9=티케이9" not in merged
    assert "RapidMask=래피드 마스크" in merged
    assert "Sean Bagshaw=션 백쇼" in merged
    scoped = session._effective_glossary(source_texts=["RapidMasks are useful.", "RapidMasking is different."])
    assert scoped.splitlines() == ["TK9=티케이나인", "RapidMask=래피드 마스크"]
    assert session._effective_glossary(source_texts=["RapidMasking"]) == "TK9=티케이나인"

    hotwords = session._effective_asr_hotwords()
    assert "Lightroom" in hotwords
    assert "RapidMask" in hotwords
    assert "RapidMask" not in session._effective_asr_hotwords(include_auto=False)
    assert "Lightroom" in session._effective_asr_hotwords(include_auto=False)
    assert session._effective_glossary(include_auto=False) == "TK9=티케이나인"

    ag_state = session.get_auto_glossary_state()
    assert ag_state["auto_glossary_count"] == 3
    assert "RapidMask=래피드 마스크" in ag_state["auto_glossary_text"]

    events = []
    while not sub_q.empty():
        events.append(sub_q.get_nowait())
    session.unsubscribe(sub_q)
    assert any(ev.get("type") == "auto_glossary_ready" and ev.get("auto_glossary_count") == 3 for ev in events)


def test_selective_reflection_fixes_auto_mode_first_line_register_drift(tmp_path):
    segs = [
        AsrSegment(1, 0.0, 3.0, "Hey folks, I am glad to announce my new course today.", language="en", speaker="S1"),
        AsrSegment(2, 3.0, 6.0, "Today we are going to edit this landscape shot together.", language="en", speaker="S1"),
        AsrSegment(3, 6.0, 9.0, "Watch how quickly you can blend these two exposures cleanly.", language="en", speaker="S1"),
    ]
    tracker = SpeakerRegisterTracker(preferred_register="auto")
    partial_updates: list[list[SubtitleSegment]] = []

    class AutoDriftTranslator:
        translator_id = "mock_auto_drift"
        refine_calls = []

        def translate_batch(self, texts, *, on_group_translated=None, **kwargs):
            res = [
                "여러분, 오늘 제 새로운 강좌를 발표하게 돼서 기뻐요.",
                "오늘 우리가 같이 이 풍경 사진을 보정해 볼 거야.",
                "두 노출을 얼마나 깔끔하게 합성할 수 있는지 봐 봐.",
            ]
            if on_group_translated is not None:
                # 1차 그룹에서 첫 줄만 먼저 도착해 polite로 방출되고, 후속 그룹에서 casual 우세로 전환되는 라이브 흐름 재현
                on_group_translated([0], [res[0]])
                on_group_translated([1, 2], [res[1], res[2]])
            return res

        def refine_batch(self, sources, drafts, **kwargs):
            self.refine_calls.append((list(sources), list(drafts), kwargs.get("line_hints")))
            return ["얘들아, 오늘 내 새로운 강좌를 발표해서 정말 기뻐."]

    tr = AutoDriftTranslator()
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    out = translate_chunk_with_cache(
        segs,
        tr,
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="auto-drift-model",
        use_cache=False,
        context_before=[],
        reflection_pass=False,
        selective_reflection=True,
        on_partial_translated=lambda batch: partial_updates.append(list(batch)),
        register_tracker=tracker,
    )
    assert len(tr.refine_calls) == 1
    assert tr.refine_calls[0][2][0].get("register") == "casual"
    assert "기뻐" in out[0].translated_text
    assert not out[0].translated_text.endswith("요.")
    assert any(
        sub.index == 1 and "기뻐" in sub.translated_text and not sub.translated_text.endswith("요.")
        for batch in partial_updates
        for sub in batch
    )


@pytest.mark.parametrize("corrupted", ["이 렌즈는 정말 すごい네요.", "이 렌즈는 정말 शानदार네요."])
def test_foreign_script_bleed_triggers_rescue_even_without_selective_reflection(tmp_path: Path, corrupted: str) -> None:
    cache = SqliteTranslationCache(tmp_path / "bleed_rescue.db")
    segs = [AsrSegment(1, 0.0, 2.5, "This lens is really amazing.", language="en")]

    class BleedWithRescueTranslator:
        def __init__(self) -> None:
            self.refine_calls = 0

        def translate_batch(self, texts, *, on_group_translated=None, **kwargs):
            out = [corrupted]
            if on_group_translated is not None:
                on_group_translated([0], out)
            return out

        def refine_batch(self, sources, drafts, **kwargs):
            self.refine_calls += 1
            return ["이 렌즈는 정말 대단하네요."]

    tr = BleedWithRescueTranslator()
    out = translate_chunk_with_cache(
        segs,
        tr,
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="bleed-rescue-model",
        use_cache=True,
        context_before=[],
        reflection_pass=False,
        selective_reflection=False,
    )
    assert tr.refine_calls >= 1
    assert out[0].translated_text == "이 렌즈는 정말 대단하네요."


def test_hanzi_bleed_holds_premature_emit_repairs_via_complete_chat_and_heals_stale_cache(tmp_path: Path) -> None:
    from core.infra.translation.prompt_utils import build_asr_line_hints
    from core.service.translation_helper import translation_batch_cache_keys

    cache = SqliteTranslationCache(tmp_path / "hanzi_rescue.db")
    model_key = "hanzi-rescue-model"
    # 1) 기존 DB에 오염된 한자 번역이 캐시되어 있어도 재번역으로 치유되는지 검증
    stale_src = "That is a conceptual difference."
    segs = [AsrSegment(1, 0.0, 2.5, stale_src, language="en")]
    cache_key = translation_batch_cache_keys(
        model_key,
        segs,
        context_before=[],
        line_hints=build_asr_line_hints(segs, target_lang="ko"),
    )[0]
    cache.put(stale_src, "그건 概念적인 차이야.", "en", "ko", cache_key)

    class StubbornBleedThenRepairTranslator:
        def __init__(self) -> None:
            self.translate_temps: list[object] = []
            self.repair_calls = 0

        def translate_batch(self, texts, *, on_group_translated=None, temperature=None, **kwargs):
            self.translate_temps.append(temperature)
            out = ["그건 概念적인 차이야." for _ in texts]
            if on_group_translated is not None:
                on_group_translated([0], out)
            return out

        def refine_batch(self, sources, drafts, **kwargs):
            return list(drafts)

        def complete_chat(self, system_prompt, user_prompt, **kwargs):
            self.repair_calls += 1
            assert "response_format" in kwargs
            return '{"translations": [{"id": 1, "text": "그건 개념적인 차이야."}]}'

    partial_emits: list[str] = []
    tr = StubbornBleedThenRepairTranslator()
    out = translate_chunk_with_cache(
        segs,
        tr,
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key=model_key,
        use_cache=True,
        context_before=[],
        reflection_pass=False,
        selective_reflection=False,
        on_partial_translated=lambda subs: partial_emits.extend(s.translated_text for s in subs),
    )
    assert tr.repair_calls == 1
    assert 0.55 in tr.translate_temps
    assert out[0].translated_text == "그건 개념적인 차이야."
    assert partial_emits == ["그건 개념적인 차이야."]
    assert cache.get(stale_src, "en", "ko", cache_key) == "그건 개념적인 차이야."


def test_cross_line_shift_and_missing_negation_detected_and_rescued(tmp_path: Path) -> None:
    from core.infra.translation.prompt_utils import (
        detect_context_echo_or_shift,
        has_cross_line_translation_overlap,
    )

    src_lines = [
        "I'm not really trying to focus on the whole waterfall,",
        "Just the little sections that I find to be the most interesting.",
    ]
    shifted_translations = [
        "내가 제일 마음에 드는 작은 부분들만,",
        "내가 제일 재밌다고 생각하는 작은 부분들만 골랐어.",
    ]

    # 1) 1차 그룹 검사 & 교차 중복 검사에서 앞당겨진 중복 + 부정 누락을 정확히 포착
    assert detect_context_echo_or_shift(src_lines, shifted_translations) is True
    assert has_cross_line_translation_overlap(
        src_lines[0], shifted_translations[0], src_lines[1], shifted_translations[1]
    ) is True
    assert "missing_negation" in detect_translation_quality_risks(
        src_lines[0], shifted_translations[0], source_lang="en", target_lang="ko"
    )

    # 정상 번역 & 정상 의역(부정 포함·관용구)에는 오탐이 없어야 함
    normal_translations = [
        "폭포 전체에 집중하려는 건 아니고,",
        "내가 제일 재밌다고 생각하는 작은 부분들만 골랐어.",
    ]
    assert detect_context_echo_or_shift(src_lines, normal_translations) is False
    assert has_cross_line_translation_overlap(
        src_lines[0], normal_translations[0], src_lines[1], normal_translations[1]
    ) is False
    assert detect_translation_quality_risks(
        src_lines[0], normal_translations[0], source_lang="en", target_lang="ko", expected_register="casual"
    ) == []
    assert detect_translation_quality_risks(
        "It's not only fast, it also captures great light in the mountains.",
        "빠를 뿐만 아니라 산속 멋진 빛도 잘 담아내.",
        source_lang="en",
        target_lang="ko",
        expected_register="casual",
    ) == []

    # 2) Selective Quality Gate가 이웃 줄 의미를 차용·중복한 줄을 문맥 격리 단독 재번역으로 자동 구제
    cache = SqliteTranslationCache(tmp_path / "dup_cache.db")
    segs = [
        AsrSegment(20, 70.0, 73.0, src_lines[0], language="en", speaker="S1"),
        AsrSegment(21, 73.1, 76.0, src_lines[1], language="en", speaker="S1"),
    ]

    class ShiftedBatchTranslator:
        def __init__(self) -> None:
            self.isolated_calls: list[tuple[list[str], object]] = []

        def translate_batch(self, texts, *, on_group_translated=None, context_before=None, **kwargs):
            if len(texts) == 2:
                out = list(shifted_translations)
                if on_group_translated is not None:
                    on_group_translated([0, 1], out)
                return out
            self.isolated_calls.append((list(texts), context_before))
            if "waterfall" in texts[0]:
                return ["폭포 전체에 집중하려는 건 아니고,"]
            return ["내가 제일 재밌다고 생각하는 작은 부분들만 골랐어."]

        def refine_batch(self, sources, drafts, **kwargs):
            return list(drafts)

    tr = ShiftedBatchTranslator()
    out = translate_chunk_with_cache(
        segs,
        tr,
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="test-dup-rescue",
        use_cache=True,
        context_before=["Previous line => 이전 대사"],
        reflection_pass=False,
        selective_reflection=True,
        register_tracker=SpeakerRegisterTracker(preferred_register="casual"),
    )
    assert any("waterfall" in call_texts[0] and ctx == [] for call_texts, ctx in tr.isolated_calls)
    assert out[0].translated_text == "폭포 전체에 집중하려는 건 아니고,"
    assert out[1].translated_text == "내가 제일 재밌다고 생각하는 작은 부분들만 골랐어."

    # 3) 한국어 조사·어미 변형('사실은/시작일' vs '사실/시작이')이 껴 있는 인접 줄 앞당김 중복도 탐지·구제
    s9 = "showing us that sometimes what looks like the end"
    s10 = "can actually be the beginning of something new."
    t9_dup = "가끔은 끝처럼 보이는 게 사실은 시작일 수도 있다는 걸 보여주지."
    t10_dup = "사실 새로운 시작이 될 수도 있거든."
    assert detect_context_echo_or_shift([s9, s10], [t9_dup, t10_dup]) is True
    assert has_cross_line_translation_overlap(s9, t9_dup, s10, t10_dup) is True

    # 정상 분할 번역에는 오탐이 없어야 함
    t9_clean = "가끔은 끝처럼 보이는 게 어떤 건지 보여주는데,"
    t10_clean = "사실은 새로운 시작이 될 수도 있거든."
    assert has_cross_line_translation_overlap(s9, t9_clean, s10, t10_clean) is False
    assert has_cross_line_translation_overlap(
        "We shoot landscapes every weekend.",
        "우리는 주말마다 풍경 사진을 찍어.",
        "My friend enjoys street portraits.",
        "내 친구는 거리 인물 사진을 좋아해.",
    ) is False

    class StemOverlapRescueTranslator:
        def translate_batch(self, texts, *, on_group_translated=None, context_before=None, **kwargs):
            if len(texts) == 2:
                out = [t9_dup, t10_dup]
                if on_group_translated is not None:
                    on_group_translated([0, 1], out)
                return out
            if "looks like the end" in texts[0]:
                return [t9_clean]
            return [t10_clean]

        def refine_batch(self, sources, drafts, **kwargs):
            return list(drafts)

    segs_end = [
        AsrSegment(9, 18.6, 20.95, s9, language="en", speaker="S1"),
        AsrSegment(10, 20.96, 23.55, s10, language="en", speaker="S1"),
    ]
    rescued = translate_chunk_with_cache(
        segs_end,
        StemOverlapRescueTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="test-stem-dup-rescue",
        use_cache=True,
        context_before=[],
        reflection_pass=False,
        selective_reflection=True,
        register_tracker=SpeakerRegisterTracker(preferred_register="casual"),
    )
    assert rescued[0].translated_text == t9_clean
    assert rescued[1].translated_text in (t10_dup, t10_clean)
    assert has_cross_line_translation_overlap(
        s9, rescued[0].translated_text, s10, rescued[1].translated_text
    ) is False


def test_selective_gate_skips_redundant_isolated_retranslate_when_refine_already_fixed(tmp_path: Path) -> None:
    cache = SqliteTranslationCache(tmp_path / "no_redundant_3rd_pass.db")
    segs = [
        AsrSegment(1, 0.0, 2.5, "I'm not really trying to focus on the whole waterfall,", language="en", speaker="S1"),
        AsrSegment(2, 2.7, 5.5, "Just the little sections that I find to be the most interesting.", language="en", speaker="S1"),
    ]
    translate_calls: list[list[str]] = []

    class FastRefineFixesAllTranslator:
        def translate_batch(self, texts, *, on_group_translated=None, **kwargs):
            translate_calls.append(list(texts))
            res = [
                "내가 제일 마음에 드는 작은 부분들만,",
                "내가 제일 재밌다고 생각하는 작은 부분들만 골랐어.",
            ]
            if on_group_translated is not None:
                on_group_translated([0, 1], res)
            return res

        def refine_batch(self, sources, drafts, **kwargs):
            # 1차 선별 교정에서 부정어 누락 + 중복을 즉시 깨끗이 고친 경우
            return [
                "폭포 전체에 집중하려는 건 아니고," if "waterfall" in src else dft
                for src, dft in zip(sources, drafts)
            ]

    out = translate_chunk_with_cache(
        segs,
        FastRefineFixesAllTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="fast-refine-model",
        use_cache=False,
        context_before=[],
        reflection_pass=False,
        selective_reflection=True,
        register_tracker=SpeakerRegisterTracker(preferred_register="casual"),
    )
    # 1차 refine_batch가 이미 해결했으므로 불필요한 3차 단문 재번역 호출 없이 1회 배치 번역으로 종료되어야 함
    assert len(translate_calls) == 1
    assert out[0].translated_text == "폭포 전체에 집중하려는 건 아니고,"


def test_cross_line_proper_noun_leak_detection_and_rescue(tmp_path: Path) -> None:
    from core.infra.translation.prompt_utils import (
        detect_context_echo_or_shift,
        has_cross_line_translation_overlap,
    )

    # 실제 사례(#260/#283): 앞 줄 뒷절("They have to stay premium...")을 누락하고 다음 줄 영문 고유명사('OpenAI', 'DeepSeek')를 앞당긴 경우
    s260 = "So they have to eat that cost. They have to stay premium for some amount of time"
    t260_leak = "그러니까 그 비용을 감당해야 하는 거지. OpenAI나 DeepSeek,"
    s283 = "until OpenAI or or Deep Seek or"
    t283 = "OpenAI나 DeepSeek나,"
    assert has_cross_line_translation_overlap(s260, t260_leak, s283, t283) is True
    assert detect_context_echo_or_shift([s260, s283], [t260_leak, t283]) is True

    # 실제 사례(#650/#651): 다음 줄 'Deep Seek V44.1'을 앞줄에 끌어온 경우도 탐지
    s650 = "There was almost no difference between GPT Astra and"
    t650_leak = "GPT Astra랑 Deep Seek V44.1 플래시 버전이 거의 똑같았어."
    s651 = "Deep Seek V44.1 flash, like it was the same,"
    t651 = "완전 같을 정도였지,"
    assert has_cross_line_translation_overlap(s650, t650_leak, s651, t651) is True

    # 정상 분할 번역에는 오탐이 없어야 함 (자기 원문에 포함된 DeepSeek/OpenAI는 정상)
    t260_clean = "그래서 그 비용을 감당하면서 당분간 프리미엄을 유지해야 하지."
    assert has_cross_line_translation_overlap(s260, t260_clean, s283, t283) is False
    assert detect_context_echo_or_shift([s260, s283], [t260_clean, t283]) is False
    assert has_cross_line_translation_overlap(
        "I use OpenAI API every day.",
        "나는 매일 OpenAI API를 사용해.",
        "Sometimes I also compare DeepSeek models.",
        "가끔은 DeepSeek 모델도 비교해 봐.",
    ) is False

    # 기술 영상에서 문맥상 대명사(it/that)를 단일 기술 용어(Context7/API/MCP)로 풀어서 번역해도 오탐으로 6->3->2 분할하지 않아야 함
    assert has_cross_line_translation_overlap(
        "It drastically simplifies things for you.",
        "이게 API 과정을 정말 단순화해 줘.",
        "Using Context7 API saves a lot of time.",
        "Context 7 API를 쓰면 시간이 많이 절약돼.",
    ) is False
    # context_before(이전 문맥 3줄)에 나온 고유명사를 현재 문단에서 대명사 해소로 재언급하는 것도 정상
    assert detect_context_echo_or_shift(
        ["It really speeds up the whole coding workflow."],
        ["이게 Context 7 API 코딩 워크플로우를 정말 빠르게 해줘."],
        context_before=["Context 7 API is an MCP server for docs. => Context 7 API는 문서용 MCP 서버야."],
    ) is False


def test_quality_gate_flags_casual_internal_yo_ne_and_honorific_leaks() -> None:
    assert "register_mismatch" in detect_translation_quality_risks(
        "What I started to think about was",
        "내가 생각하기 시작한 건요…",
        expected_register="casual",
    )
    assert "register_mismatch" in detect_translation_quality_risks(
        "Is it the tree where yes it was the light",
        "배경 나무 때문일까? 네, 사실 빛 때문이었어.",
        expected_register="casual",
    )
    assert "register_mismatch" in detect_translation_quality_risks(
        "This is JPEG.",
        "이건 JPEG예요.",
        expected_register="casual",
    )
    assert (
        detect_translation_quality_risks(
            "Please be sure to give me a thumbs up.",
            "꼭 좋아요 눌러줘!",
            expected_register="casual",
        )
        == []
    )


def test_cross_line_overlap_catches_borrowed_time_currency_and_paraphrased_duplicates() -> None:
    from core.infra.translation.prompt_utils import has_cross_line_translation_overlap

    # 1) sPGzM3ktJVE #93/#94: 원문에 없는 '몇 시간 만에'를 다음 줄에서 미리 끌어와 양쪽에 중복
    assert has_cross_line_translation_overlap(
        "when Claude could build you a highly specialized",
        "클로드가 몇 시간 만에 엄청 전문적인",
        "clone in a few hours that costs $5",
        "몇 시간 만에 복제해서 5달러 들게 하는 거?",
    ) is True

    # 2) 3X0UcSRQOY4 [18]/[19]: 활용 어미가 달라도('보급해서' vs '보급해야') 이전 줄 내용을 복제
    assert has_cross_line_translation_overlap(
        "start rolling out technology like Rapid Test Kits that makes checking",
        "Rapid Test Kit 같은 기술을 보급해서 확인하는 걸 쉽게 만들어야 해.",
        "micronutrient levels cheaper and easier.",
        "키트 같은 기술도 보급해야 할 거야.",
    ) is True

    # 3) wqNIzUmNt9M #346/#347: 토씨는 달라도 같은 내용 중복(의미적 동어반복)
    assert has_cross_line_translation_overlap(
        "So I want to know which of these models have some taste",
        "그래서 이 모델들 중에 취향이 있는 게 뭔지 알고 싶어.",
        "when nobody's telling it what to do or specifically steering the design.",
        "이 모델들 중에 어떤 모델이 좀 센스가 있는지 알고 싶어서 그래.",
    ) is True

    # 4) 정상 번역에는 오탐이 없어야 함
    assert has_cross_line_translation_overlap(
        "when Claude could build you a highly specialized",
        "클로드가 엄청 전문화된",
        "clone in a few hours that costs $5",
        "복제본을 몇 시간 만에 5달러로 만들어 줄 수 있을 때",
    ) is False
    assert has_cross_line_translation_overlap(
        "start rolling out technology like Rapid Test Kits that makes checking",
        "검사 과정을 확인하는 신속 테스트 키트 같은 기술 보급을 시작해야 해,",
        "micronutrient levels cheaper and easier.",
        "미량 영양소 수치 확인이 더 싸고 쉬워지도록 말이야.",
    ) is False


def test_domain_context_and_term_ledger_preserve_topic_word_sense_and_consistency() -> None:
    from core.domain.interfaces import TranslationCacheRepositoryInterface, TranslatorInterface
    from core.domain.models import AsrSegment
    from core.infra.translation.domain_context import classify_media_domain, format_topic_context_block
    from core.infra.translation.prompt_utils import build_json_translation_messages, build_numbered_translation_messages
    from core.infra.translation.term_ledger import SessionTermLedger
    from core.service.translation_helper import translate_chunk_with_cache

    # 1) 도메인 분류 및 다의어 힌트(사진·요리·물리)
    photo_prof = classify_media_domain(
        title="Mastering Fast Prime Lenses and Natural Light Photography",
        sample_lines=["When you shoot wide open on a fast lens with full-frame body and cheap glass"],
    )
    assert photo_prof is not None and photo_prof.domain_id == "photography_video"
    topic_blk = format_topic_context_block(
        video_title="Mastering Fast Prime Lenses and Natural Light Photography",
        source_lines=["When you shoot wide open on a fast lens and glass"],
        target_lang="Korean",
    )
    assert "[Video Topic & Domain Guide" in topic_blk
    assert "밝은 렌즈" in topic_blk

    cook_prof = classify_media_domain(
        title="Restaurant-Grade Steak Pan Sauce: Reduce Stock and Rest Properly",
        sample_lines=["Season the steak generously and reduce the beef stock by half"],
    )
    assert cook_prof is not None and cook_prof.domain_id == "cooking_food"

    # 일반 잡담/비특화 짧은 문장은 오탐으로 도메인 강제하지 않음
    assert classify_media_domain(title="My Weekend", sample_lines=["Hello everyone how are you doing"]) is None

    # 2) SessionTermLedger 교차 청크 용어 일관성 + 사용자 용어집 우선순위
    ledger = SessionTermLedger()
    locked1 = ledger.observe_translated_pair_batch(
        [
            "Every galaxy sits inside a huge Dark Halo.",
            "Even dwarf galaxies carry a massive Dark Halo.",
        ],
        [
            "모든 은하는 거대한 암흑 헤일로 안에 있어요.",
            "왜소은하조차 거대한 암흑 헤일로를 가지고 있죠.",
        ],
        existing_glossary="Milky Way=우리 은하",
    )
    assert any(src.lower() == "dark halo" and ko == "암흑 헤일로" for src, ko in locked1)
    assert "Dark Halo=암흑 헤일로" in ledger.format_glossary_for_source(["What forms the Dark Halo here?"])
    # 사용자 수동/자동 용어집에 이미 존재하면 원장이 덮어쓰지 않음
    assert "Dark Halo" not in ledger.format_glossary_for_source(
        ["What forms the Dark Halo here?"], existing_glossary="Dark Halo=다크 헤일로"
    )

    # 3) context_after(후속 문맥 lookahead) + topic_context 프롬프트 생성 검증
    json_msgs = build_json_translation_messages(
        ["Around us, everything is made of normal"],
        src_name="English",
        tgt_name="Korean",
        context_after=["matter consisting of normal protons, electrons and neutrons."],
        topic_context=topic_blk,
    )
    assert "Video Topic & Domain Guide" in json_msgs[0]["content"]
    assert "Next Context (Read-Only Lookahead)" in json_msgs[1]["content"]
    assert "matter consisting of normal protons" in json_msgs[1]["content"]

    num_msgs = build_numbered_translation_messages(
        ["Around us, everything is made of normal"],
        src_name="English",
        tgt_name="Korean",
        context_after=["matter consisting of normal protons."],
        topic_context=topic_blk,
    )
    assert "Video Topic & Domain Guide" in num_msgs[0]["content"]
    assert "Next Context (Read-Only Lookahead)" in num_msgs[0]["content"]

    # 4) quality_gate glossary_drift 탐지
    risks = detect_translation_quality_risks(
        "The Dark Halo surrounds every galaxy.",
        "어두운 후광이 모든 은하를 감싸요.",
        glossary_pairs=[("Dark Halo", "암흑 헤일로")],
    )
    assert "glossary_drift" in risks

    # 5) translate_chunk_with_cache에서 topic_context·context_after·term_ledger 연동 검증
    captured_calls: list[dict[str, object]] = []

    class _StubTranslator(TranslatorInterface):
        translator_id = "stub"

        def translate_batch(
            self,
            texts: list[str],
            *,
            source_lang: str,
            target_lang: str,
            context_before: list[str] | None = None,
            context_after: list[str] | None = None,
            glossary: str | None = None,
            topic_context: str | None = None,
        ) -> list[str]:
            captured_calls.append(
                {
                    "texts": list(texts),
                    "context_after": list(context_after or []),
                    "glossary": glossary or "",
                    "topic_context": topic_context or "",
                }
            )
            return ["그 암흑 헤일로는 아주 거대해요." for _ in texts]

    class _MemCache(TranslationCacheRepositoryInterface):
        def get(self, source_text: str, source_lang: str, target_lang: str, context_hash: str) -> str | None:
            return None

        def put(self, source_text: str, translated_text: str, source_lang: str, target_lang: str, context_hash: str) -> None:
            return None

    subs = translate_chunk_with_cache(
        [AsrSegment(index=1, start_sec=0.0, end_sec=2.0, text="The Dark Halo is huge.", language="en")],
        _StubTranslator(),
        _MemCache(),
        source_lang="en",
        target_lang="ko",
        model_cache_key="stub-k",
        use_cache=False,
        context_before=[],
        context_after=["Extending beyond the core."],
        video_title="Why Dark Matter Halos Shape Galaxies",
        term_ledger=ledger,
    )
    assert len(subs) == 1
    assert captured_calls[0]["context_after"] == ["Extending beyond the core."]
    assert "Dark Halo=암흑 헤일로" in str(captured_calls[0]["glossary"])
    assert "Physics, Astronomy & Science" in str(captured_calls[0]["topic_context"])
