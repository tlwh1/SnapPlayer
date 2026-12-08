"""한국어 전문용어 교정 · 도메인 메모리 · 용어집/사전 · 수치·철자·문맥 검수 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_terminology_ko.py]
# ══════════════════════════════════════════════════════════════════════════════

from core.domain.models import AsrSegment
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.prompt_utils import (
    build_json_translation_messages,
    build_translategemma_translation_messages,
)
from core.infra.translation.terminology_ko import (
    correct_korean_translation_calques,
    extract_matching_terminology_hints,
    format_terminology_hints_block,
)
from core.service.translation_helper import translate_chunk_with_cache


def test_print_gallery_uses_art_context_without_changing_print_shop_translation() -> None:
    source = "The print gallery offers a perfect example."
    draft = "이 프린트 갤러리가 좋은 예시죠."
    assert correct_korean_translation_calques(
        source, draft, source_lang="en", target_lang="ko", batch_source_context="Esher's art"
    ) == "이 판화 갤러리가 좋은 예시죠."
    assert correct_korean_translation_calques(
        source, draft, source_lang="en", target_lang="ko", batch_source_context="a print shop"
    ) == draft


def test_calendar_decade_fix_requires_matching_english_source() -> None:
    draft = "지금 20대 20분대에 있으니까요."
    assert correct_korean_translation_calques(
        "Since we're in the twenty twenties,", draft, source_lang="en", target_lang="ko",
    ) == "지금 2020년대에 있으니까요."
    assert correct_korean_translation_calques(
        "When I was in my twenties", draft, source_lang="en", target_lang="ko",
    ) == draft


def test_monolingual_person_distinguishes_language_from_word() -> None:
    draft = "단어만 쓰는 친구들과는 달라요."
    assert correct_korean_translation_calques(
        "It's different from your monolingual friends.", draft, source_lang="en", target_lang="ko",
    ) == "한 언어만 쓰는 친구들과는 달라요."
    assert correct_korean_translation_calques(
        "It's different from your friends who only use words.", draft, source_lang="en", target_lang="ko",
    ) == draft


def test_leetcode_alias_requires_programming_context() -> None:
    draft = "그건 리크 코드 문제였어요."
    assert correct_korean_translation_calques(
        "The same Leak Code problem counts primes.", draft, source_lang="en", target_lang="ko",
    ) == "그건 리트코드 문제였어요."
    assert correct_korean_translation_calques(
        "The same leak code problem was in the plumbing report.", draft, source_lang="en", target_lang="ko",
    ) == draft


def test_named_metaphor_survives_asr_word_joining() -> None:
    draft = "인스타만족 원숭이는 운전석에 앉히고 싶지 않아요."
    source = "The Instagratification Monkey shouldn't be behind the wheel."
    assert correct_korean_translation_calques(
        source, draft, source_lang="en", target_lang="ko",
    ) == "즉각 만족 원숭이는 운전석에 앉히고 싶지 않아요."
    assert correct_korean_translation_calques(
        "This monkey likes Instagram.", draft, source_lang="en", target_lang="ko",
    ) == draft


def test_terminology_hints_preserve_kv_prefix_cache_and_inject_user_hints() -> None:
    plain_msgs = build_json_translation_messages(
        ["Hello everyone, welcome back to the channel."],
        src_name="English",
        tgt_name="Korean",
    )
    term_msgs = build_json_translation_messages(
        ["with specialized camera systems and leaf shutter technology."],
        src_name="English",
        tgt_name="Korean",
    )
    # 시스템 프롬프트는 KV Prefix Cache 유지를 위해 동일해야 함
    assert plain_msgs[0]["content"] == term_msgs[0]["content"]
    assert "leaf shutter=리프 셔터" in term_msgs[1]["content"]
    assert "leaf shutter=" not in plain_msgs[1]["content"]

    tg_msgs = build_translategemma_translation_messages(
        ["You can shoot open gate video with rolling shutter reduction."],
        src_name="English",
        src_code="en",
        tgt_name="Korean",
        tgt_code="ko",
    )
    assert "open gate=오픈 게이트" in tg_msgs[0]["content"]
    assert "rolling shutter=롤링 셔터" in tg_msgs[0]["content"]


def test_custom_glossary_overrides_builtin_terminology() -> None:
    lines = ["with specialized camera systems and leaf shutter technology."]
    custom = "leaf shutter=리프식 셔터"
    hints = extract_matching_terminology_hints(lines, source_lang="en", target_lang="ko", existing_glossary=custom)
    assert hints == []
    block = format_terminology_hints_block(lines, source_lang="en", target_lang="ko", existing_glossary=custom)
    assert block == ""

    kept = correct_korean_translation_calques(
        lines[0],
        "특수 카메라 시스템과 잎 셔터 기술이 적용되어 있어요.",
        source_lang="en",
        target_lang="ko",
        custom_glossary=custom,
    )
    assert kept == "특수 카메라 시스템과 잎 셔터 기술이 적용되어 있어요."


def test_bilingual_calque_correction_with_korean_josa_adjustment() -> None:
    # 1) 기본 직역 교정 (leaf shutter -> 리프 셔터)
    assert (
        correct_korean_translation_calques(
            "with specialized camera systems and leaf shutter technology.",
            "특수 카메라 시스템과 잎 셔터 기술이 적용되어 있어요.",
        )
        == "특수 카메라 시스템과 리프 셔터 기술이 적용되어 있어요."
    )

    # 2) 받침 변화에 따른 조사 자동 보정 (신발이 -> 핫슈가, 열린 문으로 -> 오픈 게이트로)
    assert (
        correct_korean_translation_calques(
            "The hot shoe makes mounting easy.",
            "뜨거운 신발이 장착을 쉽게 해줘요.",
        )
        == "핫슈가 장착을 쉽게 해줘요."
    )
    assert (
        correct_korean_translation_calques(
            "You can record in open gate mode.",
            "열린 문으로 녹화할 수 있어요.",
        )
        == "오픈 게이트로 녹화할 수 있어요."
    )
    assert (
        correct_korean_translation_calques(
            "Weather sealing protects the camera.",
            "날씨 밀봉이 카메라를 보호해요.",
        )
        == "방진방적이 카메라를 보호해요."
    )

    # 3) 카메라 문맥 vs 총기/자연 문맥 오탐 방지
    assert (
        correct_korean_translation_calques(
            "On paper, fast shooting looks impressive.",
            "종이 위에서는 빠른 사격이 인상적이지만",
            batch_source_context="Nikon Z9 camera shutter sensor test",
        )
        == "종이 위에서는 연사 촬영이 인상적이지만"
    )
    assert (
        correct_korean_translation_calques(
            "Target shooting with a rifle at the range.",
            "사격장에서 소총으로 사격하는 연습",
        )
        == "사격장에서 소총으로 사격하는 연습"
    )
    assert (
        correct_korean_translation_calques(
            "A green leaf fell from the tree.",
            "나뭇잎 셔터가 아닌 그냥 잎이 떨어졌어요.",
        )
        == "나뭇잎 셔터가 아닌 그냥 잎이 떨어졌어요."
    )


def test_translate_chunk_with_cache_fixes_calques_on_live_and_cached_hits(tmp_path) -> None:
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    segs = [
        AsrSegment(1, 0.0, 2.5, "with specialized camera systems and leaf shutter technology.", language="en"),
        AsrSegment(2, 2.5, 5.0, "Open gate recording eliminates rolling shutter.", language="en"),
    ]

    class CalqueTranslator:
        def __init__(self) -> None:
            self.calls = 0

        def translate_batch(self, texts, **kwargs):
            self.calls += 1
            return [
                "특수 카메라 시스템과 잎 셔터 기술이 적용되어 있어요.",
                "열린 문 녹화가 구르는 셔터를 없애줘요.",
            ]

    translator = CalqueTranslator()
    out = translate_chunk_with_cache(
        segs,
        translator,
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="test-model",
        use_cache=True,
        context_before=[],
    )
    assert [s.translated_text for s in out] == [
        "특수 카메라 시스템과 리프 셔터 기술이 적용되어 있어요.",
        "오픈 게이트 녹화가 롤링 셔터를 없애줘요.",
    ]

    # 기존 캐시에 잘못된 직역("잎 셔터")이 남아있더라도 캐시 히트 시 즉시 교정 + 캐시 갱신
    cache.put(segs[0].text, "특수 카메라 시스템과 잎 셔터 기술이 적용되어 있어요.", "en", "ko", out[0].translation_cache_key)
    out_hit = translate_chunk_with_cache(
        segs,
        translator,
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="test-model",
        use_cache=True,
        context_before=[],
    )
    assert translator.calls == 1
    assert out_hit[0].translated_text == "특수 카메라 시스템과 리프 셔터 기술이 적용되어 있어요."
    assert cache.get(segs[0].text, "en", "ko", out[0].translation_cache_key) == "특수 카메라 시스템과 리프 셔터 기술이 적용되어 있어요."


def test_color_theory_terms_fix_complimentary_and_saturation_calques() -> None:
    assert (
        correct_korean_translation_calques(
            "even though a complimentary color harmony is used",
            "보완색인데도 하모니가 잘 맞지.",
        )
        == "보색인데도 하모니가 잘 맞지."
    )
    assert (
        correct_korean_translation_calques(
            "we lose saturation in the color",
            "색의 포화도가 떨어지는 것도 보이지?",
            batch_source_context="hue saturation luminosity in Lightroom color photo",
        )
        == "색의 채도가 떨어지는 것도 보이지?"
    )


def test_photo_editing_developing_and_luminosity_mask_asr_homophones() -> None:
    # 1) 사진 보정 문맥: developing -> 개발(오역) 대신 보정, Whisper 동음이의어 mass -> 마스크 교정
    photo_ctx = "Lightroom Photoshop TK9 workflow exposure blending luminosity dodge and burn"
    assert (
        correct_korean_translation_calques(
            "I guide you through my entire image developing process,",
            "내 전체 이미지 개발 과정을 안내해 줄게.",
            batch_source_context=photo_ctx,
        )
        == "내 전체 이미지 보정 과정을 안내해 줄게."
    )
    assert (
        correct_korean_translation_calques(
            "masks that I think I'll need for the developing portion.",
            "내가 개발 단계에서 필요할 것 같은 마스크들.",
            batch_source_context=photo_ctx,
        )
        == "내가 보정 단계에서 필요할 것 같은 마스크들."
    )
    assert (
        correct_korean_translation_calques(
            "modifying luminosity mass, dodging and burning,",
            "광도 질량 수정, 도징·버닝 같은 거야.",
            batch_source_context=photo_ctx,
        )
        == "휘도 마스크 수정, 도징·버닝 같은 거야."
    )
    assert (
        correct_korean_translation_calques(
            "the rapid mass 2 module in the v6 panel",
            "v6 패널에 있는 '래피드 매스 2' 모듈을 쓰면 돼.",
            batch_source_context=photo_ctx,
        )
        == "v6 패널에 있는 '래피드 마스크 2' 모듈을 쓰면 돼."
    )
    assert (
        correct_korean_translation_calques(
            "includes methods such as refining mass,",
            "질량을 정교하게 조정하는 방법도 포함돼.",
            batch_source_context=photo_ctx,
        )
        == "마스크를 정교하게 조정하는 방법도 포함돼."
    )

    # 2) 오탐 방지: 소프트웨어 개발 / 물리 질량 문맥에서는 원래 '개발' / '질량' 보존
    assert (
        correct_korean_translation_calques(
            "Our app image developing team builds the React frontend API.",
            "우리 앱 이미지 개발 팀이 React 프론트엔드 API를 구축해.",
        )
        == "우리 앱 이미지 개발 팀이 React 프론트엔드 API를 구축해."
    )
    assert (
        correct_korean_translation_calques(
            "Calculating mass under Earth gravity in physics.",
            "물리학에서 지구 중력 아래 질량을 계산하는 방법이야.",
        )
        == "물리학에서 지구 중력 아래 질량을 계산하는 방법이야."
    )


def test_video_title_provides_automatic_domain_context_for_first_chunk(tmp_path) -> None:
    cache = SqliteTranslationCache(tmp_path / "title_ctx_cache.db")
    segs = [
        AsrSegment(1, 0.0, 3.0, "I guide you through my entire image developing process.", language="en"),
    ]

    class TitleAwareTranslator:
        def translate_batch(self, texts, **kwargs):
            return ["내 전체 이미지 개발 과정을 안내해 줄게."]

    out = translate_chunk_with_cache(
        segs,
        TitleAwareTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="test-model",
        use_cache=True,
        context_before=[],
        video_title="Iceland Highlands Lightroom & Photoshop Workflow",
    )
    assert out[0].translated_text == "내 전체 이미지 보정 과정을 안내해 줄게."


def test_katakana_bleed_sanitization_and_barrel_terminology(tmp_path) -> None:
    from core.infra.translation.script_bleed_ko import (
        has_foreign_script_bleed,
        katakana_to_hangul,
        sanitize_korean_mixed_script_bleed,
    )

    # 1) 가타카나 음차 및 한글 문장 내 가타카나 혼입 정화 (순수 일본어 원문은 무손상 보존)
    assert katakana_to_hangul("カメラ") == "카메라"
    assert katakana_to_hangul("バランス") == "바란스"
    assert katakana_to_hangul("シャッター") == "샷타"
    assert sanitize_korean_mixed_script_bleed("카메라와 レンズ의 バランス가 좋아.") == "카메라와 렌즈의 바란스가 좋아."
    assert sanitize_korean_mixed_script_bleed("これはカメラのテストです") == "これはカメラのテストです"
    assert has_foreign_script_bleed("어, 렌즈 바レル이 전혀") is True
    assert has_foreign_script_bleed("어, 렌즈 배럴이 전혀") is False

    # 2) 카메라 문맥에서 '바レル이' -> '배럴이'로 도메인 외래어 및 조사 자동 교정
    fixed = correct_korean_translation_calques(
        "the uh the barrel doesn't extend at all and neither does it rotate.",
        "어, 렌즈 바レル이 전혀 길어지지도 않고, 회전하지도 않아.",
        batch_source_context="Fujifilm lens barrel review",
    )
    assert fixed == "어, 렌즈 배럴이 전혀 길어지지도 않고, 회전하지도 않아."

    # 3) 번역 및 기존 불량 캐시 히트 경로 모두에서 자동 치유됨
    cache = SqliteTranslationCache(tmp_path / "bleed_cache.db")
    segs = [
        AsrSegment(
            154,
            492.0,
            495.0,
            "the uh the barrel doesn't extend at all and neither does it rotate.",
            language="en",
        )
    ]

    class BleedTranslator:
        def translate_batch(self, texts, **kwargs):
            return ["어, 렌즈 바レル이 전혀 길어지지도 않고, 회전하지도 않아."]

    out = translate_chunk_with_cache(
        segs,
        BleedTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="bleed-model",
        use_cache=True,
        context_before=[],
        video_title="Fujifilm Lens Review",
    )
    assert out[0].translated_text == "어, 렌즈 배럴이 전혀 길어지지도 않고, 회전하지도 않아."
    assert not has_foreign_script_bleed(out[0].translated_text)


def test_simplified_hanzi_cognate_bleed_sanitization() -> None:
    from core.infra.translation.script_bleed_ko import (
        has_foreign_script_bleed,
        sanitize_korean_mixed_script_bleed,
    )

    fixed = sanitize_korean_mixed_script_bleed("동义词지만, 빛을 스탑 단위로 측정하니까 F 스탑이라고 부르는 사람도 있어.")
    assert fixed == "동의어지만, 빛을 스탑 단위로 측정하니까 F 스탑이라고 부르는 사람도 있어."
    assert not has_foreign_script_bleed(fixed)
    assert sanitize_korean_mixed_script_bleed("동의어(同义词)지만") == "동의어지만"
def test_japanese_skill_idiom_requires_skill_context():
    source = "腕を上げましたので我々もうまくなったから"
    wrong = "팔을 들었으니 저희도 이제 좀 늘었잖아요."
    assert correct_korean_translation_calques(source, wrong, source_lang="ja") == (
        "실력이 늘었으니 저희도 이제 좀 늘었잖아요."
    )
    assert correct_korean_translation_calques(
        "合図に腕を上げましたので", "신호에 팔을 들었으니", source_lang="ja"
    ) == "신호에 팔을 들었으니"


def test_sleeping_beauty_probability_name_is_consistent():
    assert correct_korean_translation_calques(
        "Sleeping Beaut volunteers to be the subject of an experiment",
        "슬리핑 뷰티가 피험자가 되기로 했어요.",
    ) == "잠자는 미녀가 피험자가 되기로 했어요."
    assert correct_korean_translation_calques(
        "I watched Sleeping Beauty", "슬리핑 뷰티를 봤어요."
    ) == "슬리핑 뷰티를 봤어요."


def test_astronomy_planets_science_hydrogen_and_hum_interjection() -> None:
    from core.infra.translation.domain_context import format_topic_context_block
    from core.infra.translation.glossary_extractor import sanitize_extracted_glossary_entries
    from core.infra.translation.short_utterance_bypass import lookup_short_utterance_translation
    from core.service.summary_service import _build_summary_source_context, _repair_summary_terminology
    from core.domain.models import SubtitleSegment, TimelineSummaryItem, VideoSummaryResult
    from core.service.tts_dubbing_service import normalize_tts_text

    astro_ctx = "Something Is Very Wrong Inside Neptune planet ice giant solar system hydrogen atoms"

    # 1) 행성 표준명(해왕성/명왕성/천왕성/토성/목성/화성/금성/수성) + 조사 보정 + 오탐 가드
    assert (
        correct_korean_translation_calques(
            "Something Is Very Wrong Inside Neptune",
            "네ptune 안에 뭔가 매우 이상한 것이 존재한다",
        )
        == "해왕성 안에 뭔가 매우 이상한 것이 존재한다"
    )
    assert (
        correct_korean_translation_calques(
            "Exploring Neptune's atmosphere and Neptune's storms.",
            "넵튠의 대기와 냅튠을 살펴보자.",
            batch_source_context=astro_ctx,
        )
        == "해왕성의 대기와 해왕성을 살펴보자."
    )
    assert correct_korean_translation_calques("Beyond Pluto", "플루토 너머") == "명왕성 너머"
    assert (
        correct_korean_translation_calques("Uranus and Saturn rings", "우라누스와 새턴 고리", batch_source_context=astro_ctx)
        == "천왕성과 토성 고리"
    )
    assert (
        correct_korean_translation_calques("King Neptune lives in SpongeBob ocean.", "스폰지밥에서 넵튠 왕이 등장해.")
        == "스폰지밥에서 넵튠 왕이 등장해."
    )
    assert (
        correct_korean_translation_calques("Playing Sega Saturn games and listening to Bruno Mars.", "새턴 게임이랑 브루노 마르스 노래")
        == "새턴 게임이랑 브루노 마르스 노래"
    )

    # 2) 과학·천문 문맥의 hydrogen->수소 역가드 + 초임계/암석 핵/근거 있는 추측
    assert (
        correct_korean_translation_calques(
            "The hydrogen down here is super critical.",
            "여기 있는 하이드로젠은 완전 임계 상태야.",
            batch_source_context=astro_ctx,
        )
        == "여기 있는 수소는 초임계 상태야."
    )
    assert (
        correct_korean_translation_calques(
            "Red hydrogen flows above a rocky core with educated speculation.",
            "붉은 하이드로젠이 바위 핵심 위를 흐른다는 교육된 추측이야.",
            batch_source_context=astro_ctx,
        )
        == "붉은 수소가 암석 핵 위를 흐른다는 근거 있는 추측이야."
    )

    # 3) Mm-hmm / 음음 -> 음... 및 TTS 장음 정규화('으음.')
    assert lookup_short_utterance_translation("Mm-hmm.", source_lang="en", target_lang="ko", register="casual") is None
    assert correct_korean_translation_calques("Mm-hmm.", "음음.") == "음..."
    assert normalize_tts_text("음...", lang="ko") == "으음."
    assert normalize_tts_text("음음.", lang="ko") == "으음."

    # 4) 도메인 블록·자동 용어집·AI 요약 정제 연동
    topic_block = format_topic_context_block(
        video_title="Something Is Very Wrong Inside Neptune",
        source_lines=["Deep inside the ice giant Neptune, supercritical hydrogen surrounds a rocky core."],
        target_lang="Korean",
    )
    assert "해왕성" in topic_block
    assert "수소" in topic_block

    cleaned_astro_gloss = sanitize_extracted_glossary_entries(
        ["Neptune=넵튠", "hydrogen=하이드로젠", "Pluto=플루토"],
        sample_text=astro_ctx,
        title="Something Is Very Wrong Inside Neptune",
        target_lang="ko",
    )
    assert cleaned_astro_gloss == ["Neptune=해왕성", "hydrogen=수소", "Pluto=명왕성"]

    cleaned_ai_gloss = sanitize_extracted_glossary_entries(
        ["Hydrogen=하이드로젠", "Carbon=카본"],
        sample_text="Google Gemini Hydrogen Carbon Opus LLM benchmark",
        title="Hydrogen AI Agent Benchmark",
        target_lang="ko",
    )
    assert cleaned_ai_gloss == ["Hydrogen=하이드로젠", "Carbon=카본"]

    summary_res = VideoSummaryResult(
        summary_key="sum-nep",
        title="네ptune의 내부 신비",
        category="정보",
        overview="네ptune 내부의 하이드로젠 초임계 상태",
        timeline=[TimelineSummaryItem(1, 0.0, 60.0, "넵튠 대기", "하이드로젠 층 분석")],
        target_lang="ko",
    )
    ctx_str = _build_summary_source_context(
        "Something Is Very Wrong Inside Neptune",
        [SubtitleSegment(1, 0.0, 5.0, "Inside Neptune hydrogen turns supercritical.", "해왕성 내부 수소가 초임계 상태가 돼.")],
        summary_res,
    )
    assert _repair_summary_terminology(summary_res, src_context=ctx_str, source_lang="en", target_lang="ko") is True
    assert summary_res.title == "해왕성의 내부 신비"
    assert summary_res.overview == "해왕성 내부의 수소 초임계 상태"
    assert summary_res.timeline[0].title == "해왕성 대기"
    assert summary_res.timeline[0].summary == "수소 층 분석"


def test_photography_tripod_chapters_asr_splits_and_mixed_bleed() -> None:
    from core.infra.translation.prompt_utils import repair_asr_subword_splits
    from core.infra.translation.quality_gate import detect_translation_quality_risks
    from core.infra.translation.script_bleed_ko import has_mixed_hangul_latin_bleed

    # 1) Whisper 분절 복구
    assert (
        repair_asr_subword_splits("Using a tri pod with a Tele photo lens in sil ent mode and mag ma cos mos 12,02 6 year.")
        == "Using a tripod with a Telephoto lens in silent mode and magma cosmos 12,026 year."
    )
    assert (
        repair_asr_subword_splits("The hydrogen down here is super critical. With super ionic ice.")
        == "The hydrogen down here is supercritical. With superionic ice."
    )

    # 2) 삼각대·사진 촬영 용어 교정
    tripod_ctx = "Neewer LT39 tripod ball head center column lens hood lens collar foot knobs hook"
    assert correct_korean_translation_calques("Tripod, Neewer LT39", "네우어 LT39 트립odal", batch_source_context=tripod_ctx) == "네우어 LT39 삼각대"
    assert correct_korean_translation_calques("The hook", "호크 메커니즘", batch_source_context=tripod_ctx) == "고리"
    assert correct_korean_translation_calques("Knobs!", "조절 줄기", batch_source_context=tripod_ctx) == "조절 노브"
    assert correct_korean_translation_calques("Wet environment", "wet 환경", batch_source_context=tripod_ctx) == "습한 환경"
    assert correct_korean_translation_calques("Lens hood? Wind, rain", "렌즈 헤드·바람·비", batch_source_context=tripod_ctx) == "렌즈 후드·바람·비"
    assert correct_korean_translation_calques("Use the silent mode.", "실런트 모드를 써 봐.", batch_source_context=tripod_ctx) == "무음 모드를 써 봐."
    assert (
        correct_korean_translation_calques("if your lens comes with a foot", "렌즈에 발이 달려 있다면", batch_source_context=tripod_ctx)
        == "렌즈 풋이 달려 있다면"
    )
    assert (
        correct_korean_translation_calques("simply retract your tripod and I would retract.", "그냥 삼각대를 거두는 거고 나는 거두어들일 거야.", batch_source_context=tripod_ctx)
        == "그냥 삼각대를 접는 거고 나는 접을 거야."
    )
    assert (
        correct_korean_translation_calques("a Tele photo lens setup", "텔레포토 렌즈 세트", batch_source_context=tripod_ctx)
        == "망원 렌즈 세트"
    )

    # 3) 한글+영문소문자 BPE 혼입 탐지(정상 iPhone/Three.js 표기는 오탐 금지)
    assert has_mixed_hangul_latin_bleed("네ptune 안에 뭔가 있어") is True
    assert has_mixed_hangul_latin_bleed("네우어 LT39 트립odal") is True
    assert has_mixed_hangul_latin_bleed("iPhone이랑 Three.js로 만든 USB가 연결됐어") is False
    risks = detect_translation_quality_risks("Inside Neptune", "네ptune 안에 있어", source_lang="en", target_lang="ko")
    assert "mixed_script_bleed" in risks


def test_photography_fuji_focal_mil_walkaround_and_effort_mode_repairs() -> None:
    photo_ctx = "What lenses to buy for landscape photography? Fuji GFX system Nikon Sony Canon"
    assert (
        correct_korean_translation_calques(
            "Now I swapped the Fuji GFX system last year.",
            "물론 작년에 Fuji GFX 시스템으로 바꿨고,",
            batch_source_context=photo_ctx,
        )
        == "물론 작년에 후지 GFX 시스템으로 바꿨고,"
    )
    assert (
        correct_korean_translation_calques(
            "and moved from Nikon to Fuji.",
            "니콘에서 후지미로 옮겼어요.",
            batch_source_context=photo_ctx,
        )
        == "니콘에서 후지로 옮겼어요."
    )
    assert (
        correct_korean_translation_calques(
            "before I switched out to Fuji.",
            "내가 후지기로 바꾸기 전에.",
            batch_source_context=photo_ctx,
        )
        == "내가 후지로 바꾸기 전에."
    )
    assert (
        correct_korean_translation_calques(
            "Viewing Mount Fuji at sunrise.",
            "일출 때 후지산을 바라보는 중이에요.",
            batch_source_context=photo_ctx,
        )
        == "일출 때 후지산을 바라보는 중이에요."
    )
    assert (
        correct_korean_translation_calques(
            "this twenty mil to thirty-five mil F four.",
            "이거 2000만에서 3500만 화소 정도고.",
            batch_source_context=photo_ctx,
        )
        == "이거 20mm에서 35mm고."
    )
    assert (
        correct_korean_translation_calques(
            "a great walkaround lens for the GFX system",
            "GFX 시스템에 맞는 보행용 렌즈예요.",
            batch_source_context=photo_ctx,
        )
        == "GFX 시스템에 맞는 휴대용 렌즈예요."
    )
    assert (
        correct_korean_translation_calques(
            "of foot of digital photography, at least.",
            "디지털 사진의 발 정도는 알아야 해요.",
            batch_source_context=photo_ctx,
        )
        == "디지털 사진의 발 정도는 알아야 해요."
    )
    assert (
        correct_korean_translation_calques(
            "effort mode on Mac with Claude",
            "맥에서 클로드 노력 모드예요.",
            batch_source_context="Gamma 5 Claude AI slide agent",
        )
        == "맥에서 클로드 작업 강도 모드예요."
    )


# ══════════════════════════════════════════════════════════════════════════════
# [test_domain_memory_and_gap_rescue.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.domain.models import AsrSegment, AsrWord, SubtitleSegment
from core.infra.asr.segment_coalescer import coalesce_asr_segments
from core.infra.repository.domain_memory_repo import SqliteDomainMemoryRepository
from core.infra.translation.domain_context import classify_media_domain
from core.infra.translation.glossary_extractor import sanitize_extracted_glossary_entries
from core.infra.translation.prompt_utils import build_asr_line_hints, format_cue_hints_block
from core.infra.translation.terminology_ko import (
    correct_korean_translation_calques,
    repair_contextual_asr_terms,
)
from core.service.domain_memory_service import DomainMemoryService
from core.service.live.chunk_word_boundary import ChunkWordBoundaryCoordinator
from core.service.live.overlap_merger import merge_candidate_segments


def test_domain_memory_transfers_clean_knowledge_to_similar_video(tmp_path: Path) -> None:
    repo = SqliteDomainMemoryRepository(tmp_path / "domain_memory.db")
    svc = DomainMemoryService(repo)

    rec = svc.record_session_knowledge(
        title="Macroeconomics- Everything You Need to Know",
        media_context="Channel: Jacob Clifford | GDP, inflation, aggregate supply and demand, monetary policy.",
        sample_lines=[
            "Today we cover aggregate demand and aggregate supply.",
            "When bonds and interest rates shift, inflation follows.",
        ],
        source_lang="en",
        target_lang="ko",
        topic_premise="거시경제학 핵심 개념과 총수요·총공급 그래프 해설 강의",
        word_senses=[
            "supply=공급(경제 개념)",
            "demand=수요(경제 개념)",
            "bond=채권",
            "yield=수익률",
        ],
        glossary_entries=[
            "Jacob Clifford=제이콥 클리퍼드",
            "ultimate review packet=최종 복습 자료",
            "Federal Reserve=연방준비제도(연준)",
            "GDP=국내총생산(GDP)",
        ],
        hotwords=["Federal Reserve", "GDP", "macroeconomics"],
    )
    assert rec is not None and rec.domain_id == "finance_business"

    # 유사한 다른 거시경제 영상 진입 시 Chunk 0 전에 O(1) 예열 (채널 홍보/인명 노이즈 제외)
    matched = svc.lookup_similar(
        title="Macroeconomics Made Simple (Understand the Economy in One Video)",
        media_context="Channel: Martik Finance | inflation, interest rates, GDP, central bank reserves",
        source_lang="en",
        target_lang="ko",
    )
    assert matched is not None
    assert matched.domain_id == "finance_business"
    assert any(s.startswith("bond=채권") for s in matched.word_senses)
    assert any(g.startswith("Federal Reserve=") for g in matched.glossary_entries)
    assert all("clifford" not in g.lower() and "packet" not in g.lower() for g in matched.glossary_entries)

    # 전혀 다른 도메인(수면 뇌과학)에는 잘못 전이되지 않아야 함
    unrelated = svc.lookup_similar(
        title="What Happens to Your Brain While You Sleep?",
        media_context="Channel: Psych Explained | melatonin, hypothalamus, circadian rhythm, GABA",
        source_lang="en",
        target_lang="ko",
    )
    assert unrelated is None


def test_coalescer_carries_forward_unpunctuated_dangling_tail_and_short_comma_pair() -> None:
    words_a = [
        AsrWord("clifford", 1.63, 1.85, 0.9),
        AsrWord("welcome", 1.85, 2.05, 0.9),
        AsrWord("to", 2.05, 2.15, 0.9),
        AsrWord("acdc", 2.15, 2.35, 0.9),
        AsrWord("econ", 2.35, 2.55, 0.9),
        AsrWord("with", 2.55, 2.70, 0.9),
        AsrWord("all", 2.70, 2.85, 0.9),
        AsrWord("basic", 2.85, 3.00, 0.9),
        AsrWord("graphs", 3.00, 3.15, 0.9),
        AsrWord("so", 3.18, 3.30, 0.9),
        AsrWord("in", 3.30, 3.42, 0.9),
        AsrWord("this", 3.42, 3.58, 0.9),
        AsrWord("quick", 3.58, 3.82, 0.9),
    ]
    words_b = [
        AsrWord("video", 3.83, 4.10, 0.9),
        AsrWord("i'm", 4.10, 4.30, 0.9),
        AsrWord("going", 4.30, 4.55, 0.9),
        AsrWord("to", 4.55, 4.65, 0.9),
        AsrWord("cover", 4.65, 4.95, 0.9),
        AsrWord("everything", 4.95, 5.40, 0.9),
        AsrWord("you", 5.40, 5.55, 0.9),
        AsrWord("need.", 5.55, 5.95, 0.9),
    ]
    # 전체 길이가 max_latin_chars를 넘어도 run-on 끝의 'so in this quick'을 뒷문장으로 이월해 완결
    segs = [
        AsrSegment(1, 1.63, 3.82, "clifford welcome to acdc econ with all basic graphs so in this quick", language="en", words=words_a),
        AsrSegment(2, 3.83, 5.95, "video i'm going to cover everything you need for an introductory macroeconomics test.", language="en", words=words_b),
    ]
    coalesced = coalesce_asr_segments(segs)
    assert len(coalesced) == 2
    assert not coalesced[0].text.lower().endswith("in this quick")
    assert coalesced[1].text.lower().startswith("so in this quick video")

    # 95자 이하 짧은 쉼표 독립절 쌍은 억지 분리 없이 1개 문장으로 결합
    short_pair = [
        AsrSegment(1, 9.58, 11.40, "If you like Audio University's videos,", language="en"),
        AsrSegment(2, 11.52, 13.80, "you'll definitely want to check out Dan's channel.", language="en"),
    ]
    merged_short = coalesce_asr_segments(short_pair)
    assert len(merged_short) == 1
    assert "Dan's channel." in merged_short[0].text


def test_word_boundary_preserves_recovered_pre_holdback_words() -> None:
    wb = ChunkWordBoundaryCoordinator()
    wb.last_chunk_end_sec = 498.0
    wb.committed_tail_words = [
        AsrWord("to", 491.50, 491.70, 0.9),
        AsrWord("each", 491.70, 492.00, 0.9),
        AsrWord("other", 492.00, 492.50, 0.9),
    ]
    # 직전 청크 끝에서 497.77 단어만 보류되고 493~497 구간이 누락됐더라도 새 청크 오버랩 복구 단어는 보존해야 함
    wb.holdback_words = [AsrWord("take", 497.77, 497.89, 0.9)]
    wb.holdback_lang = "en"

    next_words = [
        AsrWord("stop", 495.50, 495.90, 0.9),
        AsrWord("sign", 495.90, 496.30, 0.9),
        AsrWord("right", 496.30, 496.70, 0.9),
        AsrWord("here", 496.70, 497.10, 0.9),
        AsrWord("take", 497.78, 497.92, 0.9),
        AsrWord("place.", 497.92, 498.40, 0.9),
    ]
    next_segs = [AsrSegment(1, 495.50, 498.40, "stop sign right here take place.", language="en", words=next_words)]
    reconciled = wb.reconcile_leading_segments(next_segs, chunk_start=498.0, language="en")
    joined = " ".join(s.text for s in reconciled).lower()
    assert "stop" in joined and "sign" in joined and "place" in joined


def test_aerospace_domain_asr_repair_and_cycle_sanitization() -> None:
    prof = classify_media_domain(
        title="Rocket engine cycles: How do you power a rocket engine?",
        sample_lines=["Full flow staged combustion cycle with a turbopump and preburner"],
    )
    assert prof is not None and prof.domain_id == "aerospace_engineering"

    cleaned = sanitize_extracted_glossary_entries(
        ["combustion cycle=연소 순환", "turbopump=터보펌프"],
        title="Rocket engine cycles",
        sample_text="rocket engine preburner turbopump",
        target_lang="ko",
    )
    assert "combustion cycle=연소 사이클" in cleaned

    assert repair_contextual_asr_terms(
        "you got to be asset compliant for transactions",
        source_lang="en",
        context="distributed SQL database CockroachDB Raft",
    ) == "you got to be ACID compliant for transactions"
    assert repair_contextual_asr_terms(
        "you have all this gabba all over the brain",
        source_lang="en",
        context="sleep stages hypothalamus neurons",
    ) == "you have all this GABA all over the brain"
    assert "연소 사이클" in correct_korean_translation_calques(
        "Full flow staged combustion cycle",
        "전유량 다단 연소 순환 방식",
        source_lang="en",
        target_lang="ko",
        batch_source_context="rocket engine turbopump preburner",
    )


def test_overlap_merger_preserves_dub_text_auto_on_duplicate_update() -> None:
    existing = SubtitleSegment(
        index=1,
        start_sec=24.0,
        end_sec=26.2,
        source_text="But notice what happens when the Fed lowers interest rates quickly.",
        translated_text="하지만 연준이 금리를 빠르게 인하할 때 무슨 일이 일어나는지 주목하세요.",
        dub_text=None,
        dub_text_auto=False,
    )
    existing_list = [existing]
    cand_with_dub = SubtitleSegment(
        index=1,
        start_sec=24.0,
        end_sec=26.2,
        source_text="But notice what happens when the Fed lowers interest rates quickly.",
        translated_text="하지만 연준이 금리를 빠르게 인하할 때 무슨 일이 일어나는지 주목하세요.",
        dub_text="연준이 금리를 급히 내릴 때 주목하세요.",
        dub_text_auto=True,
    )
    updated: list[SubtitleSegment] = []
    added, _ = merge_candidate_segments(existing_list, 2, [cand_with_dub], updated_out=updated)
    assert not added
    assert len(updated) == 1
    assert existing.dub_text == "연준이 금리를 급히 내릴 때 주목하세요."
    assert existing.dub_text_auto is True

    cand_without_dub = SubtitleSegment(
        index=1,
        start_sec=24.0,
        end_sec=26.5,
        source_text="But notice what happens when the Fed lowers interest rates quickly right now.",
        translated_text="금리 인하가 빠르게 진행될 때 나타나는 효과를 지금 확인해 보세요.",
        dub_text="",
        dub_text_auto=False,
    )
    updated2: list[SubtitleSegment] = []
    merge_candidate_segments(existing_list, 2, [cand_without_dub], updated_out=updated2)
    assert len(updated2) == 1
    assert existing.dub_text == ""
    assert existing.dub_text_auto is False


def test_domain_memory_bridges_zero_lexical_overlap_via_concept_cluster(tmp_path: Path) -> None:
    repo = SqliteDomainMemoryRepository(tmp_path / "dm_cluster.db")
    svc = DomainMemoryService(repo)
    rec = svc.record_session_knowledge(
        title="How Economic Machines Work",
        media_context="Inflation, bond yields, central bank liquidity and GDP cycles",
        sample_lines=[
            "Aggregate demand expands when interest rates stay low.",
            "Monetary policy tools target price stability.",
        ],
        source_lang="en",
        target_lang="ko",
        topic_premise="거시경제 유동성과 통화정책 메커니즘",
        word_senses=["yield=수익률", "bond=채권"],
        glossary_entries=["monetary policy=통화 정책", "Federal Reserve=연방준비제도"],
        hotwords=["Federal Reserve"],
    )
    assert rec is not None

    # 제목·컨텍스트 단어가 달라도 동일 개념 클러스터(__c_macro: central bank / interest rate / inflation 등)로 브리징
    matched = svc.lookup_similar(
        title="Federal Reserve Policy Explained",
        media_context="Why borrowing costs shift across cycles",
        source_lang="en",
        target_lang="ko",
    )
    assert matched is not None
    assert any(s.startswith("bond=채권") for s in matched.word_senses)


def test_prompt_utils_includes_korean_syllable_budget_in_line_hints() -> None:
    segs = [
        AsrSegment(1, 0.0, 2.0, "Central banks adjust short term rates to cool inflation pressures rapidly."),
    ]
    hints = build_asr_line_hints(segs, target_lang="ko", concise_dubbing=True)
    block = format_cue_hints_block(hints, len(segs), target_lang="ko")
    assert "Korean syllables" in block
    assert "Dubbing Concise Mode" in block


def test_overlap_merger_preserves_parallel_clause_and_glossary_fixes_gdp_gnp() -> None:
    # sleep_neuro 405~410s 실사례: 직전 문장 끝 3단어('it shuts off')를 공유해도 신규 내용어('consciousness')가 있는 순차 문장은 삭제 금지
    s1 = SubtitleSegment(
        index=1,
        start_sec=405.12,
        end_sec=407.39,
        source_text="So we're not thinking it shuts off that arousal.",
        translated_text="그래서 그 각성을 차단한다고 생각하지 않죠.",
    )
    s2 = SubtitleSegment(
        index=2,
        start_sec=407.72,
        end_sec=409.80,
        source_text="It shuts off consciousness, right?",
        translated_text="의식을 차단하는 거 맞죠?",
    )
    s3 = SubtitleSegment(
        index=3,
        start_sec=410.13,
        end_sec=412.75,
        source_text="So there's a first part that is our reticular formation.",
        translated_text="그 첫 부분이 바로 망상체입니다.",
    )
    added, _ = merge_candidate_segments([], 1, [s1, s2, s3])
    assert len(added) == 3
    assert any("consciousness" in x.source_text for x in added)

    # 진짜 청크 이음매 꼬리 반복(novel content 없음, seam_gap<=0.12)은 여전히 중복 차단
    tail_echo = SubtitleSegment(
        index=4,
        start_sec=407.42,
        end_sec=407.90,
        source_text="shuts off that arousal.",
        translated_text="각성을 차단하죠.",
    )
    added_echo, _ = merge_candidate_segments(list(added), 4, [tail_echo])
    assert not added_echo

    cleaned = sanitize_extracted_glossary_entries(
        ["GDP=국내총생산(GNP)", "GNP=국민총생산(GDP)"],
        title="Macroeconomics Made Simple",
        sample_text="GDP inflation monetary policy",
    )
    assert "GDP=국내총생산(GDP)" in cleaned
    assert "GNP=국민총생산(GNP)" in cleaned


def test_glossary_sanitization_strips_meta_parens_seeds_fuji_and_isolates_unrelated_senses(tmp_path) -> None:
    from core.infra.repository.domain_memory_repo import SqliteDomainMemoryRepository

    cleaned = sanitize_extracted_glossary_entries(
        [
            "Kase Filters=카세 필터(브랜드명)",
            "Fuji GFX system=후지 GFX 시스템(카메라 모델명)",
            "go-to=주로 쓰던",
            "three lenses=렌즈",
            "Lightroom=라이트룸(소프트웨어명)",
        ],
        title="What lenses to buy for landscape photography?",
        sample_text="Nikon Fuji GFX Lightroom",
        target_lang="ko",
        allow_long_hint=False,
    )
    assert cleaned == [
        "Kase Filters=카세 필터",
        "Fuji GFX system=후지 GFX 시스템",
        "Lightroom=라이트룸",
        "Fuji=후지",
    ]

    repo = SqliteDomainMemoryRepository(tmp_path / "dm_isolation.db")
    svc = DomainMemoryService(repo)
    # 동일 제목 반복 기록 시 중복 행 대신 단일 키로 업서트되어야 함
    r1 = svc.record_session_knowledge(
        title="What lenses to buy for landscape photography?",
        sample_lines=["Nikon lens camera tripod"],
        glossary_entries=["Fuji=후지"],
    )
    r2 = svc.record_session_knowledge(
        title="What lenses to buy for landscape photography?",
        sample_lines=["completely different chunk words aperture bokeh"],
        glossary_entries=["Fuji=후지", "Kase Filters=카세 필터(브랜드명)"],
    )
    assert r1 is not None and r2 is not None
    assert r1.signature_key == r2.signature_key
    assert "Kase Filters=카세 필터" in r2.glossary_entries

    # 광역 도메인(software_ai)만 같고 어휘가 다른 LLM 벤치마크 영상의 word_senses는 슬라이드 툴 영상으로 전이되지 않음
    svc.record_session_knowledge(
        title="Benchmarking Open-Weight LLM Models",
        sample_lines=["open-weight model benchmaxing context window opus bedrock"],
        word_senses=["benchmaxing=벤치마크 경쟁"],
        glossary_entries=["Bedrock=베드락"],
    )
    unrelated = svc.lookup_similar(
        title="Gamma 5 Makes AI Slides That Don't Look Like AI",
        sample_lines=["slide deck outline typography presentation design system"],
    )
    assert unrelated is None or not any("benchmaxing" in s for s in unrelated.word_senses)


# ══════════════════════════════════════════════════════════════════════════════
# [test_topic_word_choice_enhancements.py]
# ══════════════════════════════════════════════════════════════════════════════

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.domain.interfaces import TranslationCacheRepositoryInterface
from core.domain.models import AsrSegment
from core.infra.translation.domain_context import classify_media_domain, format_topic_context_block
from core.infra.translation.glossary_extractor import (
    extract_topic_guidance_with_translator,
    parse_topic_guidance_output,
    sanitize_extracted_glossary_entries,
)
from core.infra.translation.term_ledger import SessionTermLedger
from core.infra.translation.terminology_ko import correct_korean_translation_calques
from core.service.translation_helper import translate_chunk_with_cache


def test_sanitize_blocks_foreign_script_bleed_and_sentence_glossary() -> None:
    dirty = [
        "だし巻き玉子=다시말き달걀",
        "グレソエクスカリバー=그레소 엑スカリバー",
        "一撃４万ダメージ必殺居合ビルド=일격 4만 데미지 필살 거합 빌드",
        "this sentence has way too many words here=문장 통째 추출",
        "出汁(다시)=다시(국물), 국물, 육수, 양념, 국물 베이스",
        "Strut=스트럿",
        "Pinch Bolt=핀치 볼트",
    ]
    cleaned = sanitize_extracted_glossary_entries(dirty, target_lang="ko", allow_long_hint=False)
    assert cleaned == ["出汁=다시(국물), 국물", "Strut=스트럿", "Pinch Bolt=핀치 볼트"]


def test_terminology_calque_repairs_automotive_and_climbing_word_choice() -> None:
    fixed_fluid = correct_korean_translation_calques(
        "spray everything down with penetrating fluid",
        "전부 침투성 유액으로 뿌리는 거 잊지 마.",
        source_lang="en",
        target_lang="ko",
        batch_source_context="suspension hub bearing bolt wrench",
    )
    assert "침투 윤활유" in fixed_fluid

    fixed_sock = correct_korean_translation_calques(
        "get a sock that fits right on the hub",
        "허브에 딱 맞는 양말 하나 가져와",
        source_lang="en",
        target_lang="ko",
        batch_source_context="hub bearing hammer wrench",
    )
    assert "소켓" in fixed_sock and "양말" not in fixed_sock


def test_parse_topic_guidance_structured_and_legacy_fallback() -> None:
    structured = """
TOPIC: Rock climbing footwork coaching focused on toe placement, edging, and smearing.
WORD_SENSES:
- tip=암벽화 앞코/발가락 끝(NEVER 조언/팁)
- smear=스미어링(암벽화 고무 마찰 디딤)
- volume=볼륨(대형 입체 홀드)
- polluted=오염き항목
GLOSSARY:
- Power Point=파워 포인트(발끝 힘점)
- だし巻き玉子=다시말き달걀
"""
    g = parse_topic_guidance_output(structured, target_lang="ko")
    assert "Rock climbing footwork" in g.topic_premise
    assert len(g.word_senses) == 3
    assert any("암벽화 앞코" in s for s in g.word_senses)
    assert g.glossary_entries == ["Power Point=파워 포인트(발끝 힘점)"]

    legacy = "TK9=티케이9\nRapidMask=래피드 마스크"
    g_legacy = parse_topic_guidance_output(legacy, target_lang="ko")
    assert g_legacy.topic_premise == ""
    assert g_legacy.glossary_entries == ["TK9=티케이9", "RapidMask=래피드 마스크"]


def test_domain_context_covers_new_domains_japanese_and_dynamic_senses() -> None:
    auto_prof = classify_media_domain(
        title="How to Rebuild Front Suspension",
        sample_lines=["Remove the strut pinch bolt and spray penetrating fluid"],
    )
    assert auto_prof is not None and auto_prof.domain_id == "automotive_mechanical"

    legal_prof = classify_media_domain(
        title="Best Cross-Examination Breakdown",
        sample_lines=["The defense attorney asked the witness about the courtroom record"],
    )
    assert legal_prof is not None and legal_prof.domain_id == "legal_courtroom"

    climb_prof = classify_media_domain(
        title="Rock Climbing Footwork Techniques",
        sample_lines=["Place your toe on the hold and smear across the flat volume"],
    )
    assert climb_prof is not None and climb_prof.domain_id == "sports_climbing"

    ja_cook_prof = classify_media_domain(
        title="だし巻き玉子の作り方 プロの料理教室",
        sample_lines=["出汁と卵を混ぜて中火で油をひいて巻く"],
    )
    assert ja_cook_prof is not None and ja_cook_prof.domain_id == "cooking_food"

    # 고정 8개(신규 포함) 외 주제라도 topic_premise + dynamic_word_senses로 안내 블록 생성
    custom_blk = format_topic_context_block(
        video_title="Traditional Pottery Wheel Throwing",
        source_lines=["Make sure to wedge the clay and center it before pulling the walls"],
        topic_premise="Ceramic pottery wheel throwing demonstration.",
        dynamic_word_senses=["wedge=점토 반죽하기(공기 빼기)", "throw=물레 성형하다"],
        target_lang="Korean",
    )
    assert "Topic Brief: Ceramic pottery wheel throwing demonstration." in custom_blk
    assert "wedge=점토 반죽하기(공기 빼기)" in custom_blk


def test_term_ledger_filters_noise_and_tracks_japanese_terms() -> None:
    ledger = SessionTermLedger()
    # 1) 비명사 쓰레기 바이그램 및 용언 어미는 잠기지 않아야 함
    noisy_locked = ledger.observe_translated_pair_batch(
        [
            "The thing we need to remove is this.",
            "The next thing we need to remove is that bolt.",
            "It feels really comfortable when stopped.",
            "I feel really comfortable and super happy.",
        ],
        [
            "우리가 빼내야 할 것은 이거야.",
            "다음으로 빼내야 할 것은 저 볼트야.",
            "멈추면 정말 편안하게 느껴져.",
            "정말 편안하게 느끼고 엄청 기뻤다고 해.",
        ],
        source_lang="en",
        target_lang="ko",
    )
    assert all("need" not in src.lower() and "really" not in src.lower() for src, _ in noisy_locked)
    assert all(not ko.endswith(("해야", "하게", "다고")) for _, ko in noisy_locked)

    # 2) 일본어 가타카나·한자 복합명사 추적 및 조사 포함 문장 매칭
    ja_locked = ledger.observe_translated_pair_batch(
        [
            "ここから開拓予定地の北東へ進みます。",
            "この開拓予定地でエクスカリバーを強化しよう。",
            "伝説の武器エクスカリバーを入手しました。",
        ],
        [
            "여기서 개척 예정지의 북동쪽으로 이동합니다.",
            "이 개척 예정지에서 엑스칼리버를 강화해 보자.",
            "전설의 무기 엑스칼리버를 획득했습니다.",
        ],
        source_lang="ja",
        target_lang="ko",
    )
    assert any(src == "開拓予定地" and "개척" in ko for src, ko in ja_locked)
    assert any(src == "エクスカリバー" and ko == "엑스칼리버" for src, ko in ja_locked)

    matched = ledger.format_glossary_for_source(["開拓予定地の近くでエクスカリバーを使う"])
    assert "開拓予定地=" in matched
    assert "エクスカリバー=엑스칼리버" in matched


def test_translate_chunk_passes_topic_premise_and_dynamic_senses() -> None:
    class _MemCache(TranslationCacheRepositoryInterface):
        def get(self, *args, **kwargs):
            return None

        def put(self, *args, **kwargs):
            return None

    captured_topics: list[str] = []

    class _SpyTranslator:
        translator_id = "spy"

        def complete_chat(self, sys_p: str, user_p: str, *, max_tokens: int = 450) -> str:
            return (
                "TOPIC: Woodturning lathe chisel techniques.\n"
                "WORD_SENSES:\n"
                "- gouge=둥근 끌(목선반용 조각도)\n"
                "GLOSSARY:\n"
                "- Spindle=스핀들"
            )

        def translate_batch(self, texts, *, topic_context: str = "", **kwargs):
            captured_topics.append(topic_context)
            return ["둥근 끌로 깎으세요." for _ in texts]

    spy = _SpyTranslator()
    guidance, _, _ = extract_topic_guidance_with_translator(
        spy,
        sample_text="Use the spindle gouge carefully.",
        title="Woodturning Basics",
        source_lang="en",
        target_lang="ko",
    )
    segs = [AsrSegment(1, 0.0, 2.0, "Use the gouge gently.", language="en")]
    translate_chunk_with_cache(
        segs,
        spy,
        _MemCache(),
        source_lang="en",
        target_lang="ko",
        model_cache_key="spy",
        use_cache=False,
        context_before=[],
        video_title="Woodturning Basics",
        topic_premise=guidance.topic_premise,
        dynamic_word_senses=guidance.word_senses,
    )
    assert captured_topics
    assert "Woodturning lathe chisel techniques." in captured_topics[0]
    assert "gouge=둥근 끌(목선반용 조각도)" in captured_topics[0]


def test_coalescer_merges_micro_fragment_and_lightroom_asr_repairs() -> None:
    from core.infra.asr.segment_coalescer import coalesce_asr_segments
    from core.infra.translation.terminology_ko import repair_contextual_asr_terms

    # 1) 0.72초 단독 화자·성별 오분류(S2/F2) 미완결 파편 + 직후 동사구 결합, 타동사 미완결 단편 결합
    segs = [
        AsrSegment(4, 11.92, 15.20, "make sure to grab the raw file from the link,", language="en", speaker="S1", speaker_gender="male", voice_id="M3"),
        AsrSegment(5, 15.20, 15.92, "and now let's", language="en", speaker="S2", speaker_gender="female", voice_id="F2"),
        AsrSegment(6, 15.92, 16.80, "jump into it.", language="en", speaker="S1", speaker_gender="male", voice_id="M3"),
        AsrSegment(60, 190.57, 191.53, "I'm going to target", language="en", speaker="S1", speaker_gender="male", voice_id="M3"),
        AsrSegment(61, 192.14, 195.02, "the darker parts of the foreground.", language="en", speaker="S1", speaker_gender="male", voice_id="M3"),
    ]
    merged = coalesce_asr_segments(segs)
    assert len(merged) == 2
    assert "and now let's jump into it." in merged[0].text
    assert merged[0].speaker == "S1" and merged[0].speaker_gender == "male"
    assert merged[1].text == "I'm going to target the darker parts of the foreground."

    # 2) Lightroom ASR 오인식 복원 및 용어 통일
    ctx = "Lightroom highlights shadows exposure sharpness clarity"
    assert repair_contextual_asr_terms("bring up the text here", source_lang="en", context=ctx) == "bring up the texture here"
    assert repair_contextual_asr_terms("draw up the D Haze", source_lang="en", context=ctx) == "draw up the Dehaze"
    assert repair_contextual_asr_terms("Aduby Landscape", source_lang="en", context=ctx) == "Adobe Landscape"
    assert "디헤이즈" in correct_korean_translation_calques(
        "draw up the D Haze", "D 헤이즈까지 그려줄 거야.", source_lang="en", target_lang="ko", batch_source_context=ctx
    )
    assert "선형 그라데이션" in correct_korean_translation_calques(
        "use a linear gradient", "선형 그라디언트를 써서", source_lang="en", target_lang="ko", batch_source_context=ctx
    )


# ══════════════════════════════════════════════════════════════════════════════
# [test_lexicon.py]
# ══════════════════════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════════════════════
# [test_dictionary_lookup.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path
from fastapi.testclient import TestClient
import pytest

from core.infra.dictionary.lookup_service import DictionaryLookupService, detect_script_lang, localize_pos_tag
import server


def test_detect_script_lang() -> None:
    assert detect_script_lang("食べる") == "ja"
    assert detect_script_lang("アニメーション") == "ja"
    assert detect_script_lang("学校", hint="ja") == "ja"
    assert detect_script_lang("学校", hint="zh") == "zh"
    assert detect_script_lang("serendipity") == "en"
    assert detect_script_lang("자막") == "ko"


def test_jisho_lookup_parses_and_caches() -> None:
    calls = 0

    def fake_get(url: str, timeout: float):
        nonlocal calls
        calls += 1
        assert "jisho.org" in url
        return 200, {
            "data": [
                {
                    "is_common": True,
                    "jlpt": ["jlpt-n5"],
                    "japanese": [{"word": "食べる", "reading": "たべる"}],
                    "senses": [
                        {
                            "parts_of_speech": ["Ichidan verb", "Transitive verb"],
                            "english_definitions": ["to eat"],
                        }
                    ],
                }
            ]
        }

    svc = DictionaryLookupService(http_get=fake_get)
    first = svc.lookup("食べる", lang="auto")
    second = svc.lookup("食べる", lang="ja")

    assert calls == 1
    assert first["cached"] is False
    assert second["cached"] is True
    assert first["source"] == "jisho"
    assert first["entries"][0]["word"] == "食べる"
    assert first["entries"][0]["reading"] == "たべる"
    assert first["entries"][0]["is_common"] is True
    assert first["entries"][0]["jlpt"] == ["jlpt-n5"]
    assert first["entries"][0]["senses"][0]["definitions"] == ["to eat"]
    assert any("ja.dict.naver.com" in lnk["url"] for lnk in first["external_links"])


def test_english_lookup_parses_phonetics_and_meanings() -> None:
    def fake_get(url: str, timeout: float):
        assert "dictionaryapi.dev" in url
        return 200, [
            {
                "word": "ephemeral",
                "phonetic": "/ɪˈfɛmərəl/",
                "meanings": [
                    {
                        "partOfSpeech": "adjective",
                        "definitions": [{"definition": "lasting for a very short time."}],
                    }
                ],
            }
        ]

    svc = DictionaryLookupService(http_get=fake_get)
    res = svc.lookup("ephemeral", lang="en")
    assert res["source"] == "freedict"
    assert res["entries"][0]["reading"] == "/ɪˈfɛmərəl/"
    assert res["entries"][0]["senses"][0]["parts_of_speech"] == ["형용사"]
    assert res["entries"][0]["senses"][0]["definitions"] == ["lasting for a very short time."]


def test_offline_fallback_not_cached_and_input_validation() -> None:
    calls = 0

    def flaky_get(url: str, timeout: float):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("offline")
        return 200, {"data": [{"japanese": [{"word": "猫", "reading": "ねこ"}], "senses": [{"parts_of_speech": ["Noun"], "english_definitions": ["cat"]}]}]}

    svc = DictionaryLookupService(http_get=flaky_get)
    offline_res = svc.lookup("猫", lang="ja")
    assert offline_res["offline"] is True
    assert offline_res["entries"] == []
    assert offline_res["external_links"]

    recovered = svc.lookup("猫", lang="ja")
    assert recovered["offline"] is False
    assert recovered["entries"][0]["word"] == "猫"
    assert calls == 2

    with pytest.raises(ValueError):
        svc.lookup("   ")
    with pytest.raises(ValueError):
        svc.lookup("a" * 121)


def test_dictionary_api_endpoint_and_ui_popover(monkeypatch) -> None:
    fake_svc = DictionaryLookupService(
        http_get=lambda url, timeout: (
            200,
            {
                "data": [
                    {
                        "japanese": [{"word": "約束", "reading": "やくそく"}],
                        "senses": [{"parts_of_speech": ["Noun"], "english_definitions": ["promise"]}],
                    }
                ]
            },
        )
    )
    monkeypatch.setattr(server, "dictionary_service", fake_svc)

    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        res = client.get("/api/dictionary/lookup", params={"q": "約束", "lang": "ja"})
        assert res.status_code == 200
        body = res.json()
        assert body["entries"][0]["word"] == "約束"
        assert body["entries"][0]["reading"] == "やくそく"

        bad = client.get("/api/dictionary/lookup", params={"q": "   "})
        assert bad.status_code == 400

        index_res = client.get("/")
        assert index_res.status_code == 200
        assert 'id="dictPopover"' in index_res.text
        assert 'id="dictPopGlossaryKo"' in index_res.text


def test_local_tsv_dictionary_pos_localization_and_user_entry(tmp_path: Path, monkeypatch) -> None:
    assert localize_pos_tag("Ichidan verb") == "1단 동사"
    assert localize_pos_tag("Godan verb with 'u' ending") == "5단 동사"
    assert localize_pos_tag("Noun") == "명사"

    dict_dir = tmp_path / "dictionary"
    svc = DictionaryLookupService(
        local_dict_dir=dict_dir,
        http_get=lambda url, timeout: (_ for _ in ()).throw(ConnectionError("offline")),
    )
    monkeypatch.setattr(server, "dictionary_service", svc)

    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        save_res = client.post(
            "/api/dictionary/user-entry",
            json={"word": "約束", "meaning_ko": "약속", "reading": "やくそく"},
        )
        assert save_res.status_code == 200
        assert save_res.json()["ok"] is True

        lookup_res = client.get("/api/dictionary/lookup", params={"q": "約束", "lang": "ja"})
        assert lookup_res.status_code == 200
        body = lookup_res.json()
        assert body["offline"] is False
        assert body["entries"][0]["word"] == "約束"
        assert body["entries"][0]["reading"] == "やくそく"
        assert body["entries"][0]["senses"][0]["definitions"] == ["약속"]


def test_korean_dict_wikipedia_fallback_and_tab_ui(tmp_path: Path, monkeypatch) -> None:
    def _fake_primary(url: str, timeout: float):
        # Free Dictionary에서 고유명사 404 반환 시뮬레이션
        return 404, None

    def _fake_aux(url: str, timeout: float):
        if "translate.googleapis.com" in url:
            return 200, [
                [["마터호른", "Matterhorn", None, None]],
                [["noun", ["마터호른"]]],
            ]
        if "ko.wikipedia.org" in url:
            return 200, {
                "type": "standard",
                "title": "마터호른",
                "description": "알프스산맥의 봉우리",
                "extract": "마터호른은 스위스 발레주와 이탈리아 발레다오스타주 국경에 위치한 알프스산맥의 대표적인 산이다.",
            }
        if "en.wikipedia.org" in url:
            return 200, {
                "type": "standard",
                "title": "Matterhorn",
                "description": "Mountain of the Alps",
                "extract": "The Matterhorn is a mountain of the Alps, straddling the main watershed and border between Switzerland and Italy.",
            }
        return 404, None

    svc = DictionaryLookupService(
        local_dict_dir=tmp_path / "empty_dict",
        http_get=_fake_primary,
        aux_http_get=_fake_aux,
    )
    res = svc.lookup("Matterhorn", lang="en")
    assert res["offline"] is False
    assert res["primary_ko"] == "마터호른"
    assert len(res["korean_entries"]) >= 2
    assert any("알프스산맥" in d for ke in res["korean_entries"] for s in ke["senses"] for d in s["definitions"])
    assert len(res["entries"]) == 1
    assert res["entries"][0]["word"] == "Matterhorn"

    monkeypatch.setattr(server, "dictionary_service", svc)
    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        index_res = client.get("/")
        assert index_res.status_code == 200
        assert 'id="dictLangTabs"' in index_res.text
        assert 'data-dict-tab="ko"' in index_res.text
        assert 'data-dict-tab="native"' in index_res.text
        assert 'id="dictPopEditKoBtn"' in index_res.text

        ui_dir = Path(__file__).resolve().parents[1] / "ui"
        js = "\n".join(
            p.read_text(encoding="utf-8")
            for p in [ui_dir / "app.js", *sorted((ui_dir / "modules").glob("*.js"))]
        )
        assert "renderDictActiveTab" in js
        assert "glossaryInput.value = koreanHint;" in js
        assert "DICT_TAB_STORAGE_KEY" in js


def test_naver_dict_autocomplete_parsing_and_tab_preference(tmp_path: Path) -> None:
    def _naver_aux(url: str, timeout: float):
        if "ac-dict.naver.com/enko" in url:
            return 200, {
                "query": ["making"],
                "items": [
                    [
                        [["making"], [""], ["만들기, 제작, 생산"]],
                        [["Making"], [""], ["M"]],
                        [["makings"], [""], ["재료, 원료"]],
                    ]
                ],
            }
        return 404, None

    svc = DictionaryLookupService(
        local_dict_dir=tmp_path / "empty_dict2",
        http_get=lambda url, timeout: (404, None),
        aux_http_get=_naver_aux,
    )
    res = svc.lookup("making", lang="en")
    assert res["primary_ko"] == "만들기, 제작, 생산"
    assert len(res["korean_entries"]) == 2
    assert res["korean_entries"][0]["word"] == "making"
    assert res["korean_entries"][1]["word"] == "makings"
    # 약어 단일 영문자("M") 잡음은 제외되어야 함
    assert all(ke["senses"][0]["definitions"] != ["M"] for ke in res["korean_entries"])


# ══════════════════════════════════════════════════════════════════════════════
# [test_translation_quantities.py]
# ══════════════════════════════════════════════════════════════════════════════

import pytest

from core.domain.models import AsrSegment
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.clause_projection import project_merged_korean_pair
from core.infra.translation.quality_gate import detect_translation_quality_risks, select_best_translation_candidate
from core.service.translation_helper import translate_chunk_with_cache


@pytest.mark.parametrize(("lang", "source", "translated", "wrong"), [
    ("en", "I'll be here by eight tomorrow.", "내일 아홉 시에 올게.", True),
    ("en", "I'll be here by eight tomorrow.", "내일 여덟 시에 올게.", False),
    ("en", "Come at 8:30 pm.", "오후 8시 반에 와.", False),
    ("en", "Come at 8:30 pm.", "오전 8시 반에 와.", True),
    ("en", "Come at 8:30 pm.", "20시 40분에 와.", True),
    ("en", "Come at 8:30 pm.", "20시 30분에 와.", False),
    ("en", "We'll run it daily,9 a.m.", "매일 아침 9시에 실행해요.", False),
    ("en", "And 7 p.m., twice daily.", "그리고 저녁 일곱 시에, 하루 두 번이요.", False),
    ("en", "And 7 p.m., twice daily.", "그리고 아침 일곱 시에, 하루 두 번이요.", True),
    ("en", "It starts at 12 a.m.", "밤 12시에 시작해요.", False),
    ("en", "Wait thirty minutes.", "반 시간 기다려.", False),
    ("en", "Wait half an hour.", "20분 기다려.", True),
    ("en", "Wait 1.5 hours.", "한 시간 반 기다려.", False),
    ("en", "It took over three grueling years to accomplish.", "3분 넘게 걸렸어.", True),
    ("en", "It took over three grueling years to accomplish.", "꼬박 3년 넘게 걸렸어.", False),
    ("en", "It lasted one year.", "12개월 동안 이어졌어.", False),
    ("en", "My daughter is three years old.", "우리 딸은 세 살이야.", False),
    ("en", "It covers 3 km.", "3,000미터야.", False),
    ("en", "Add 1.5 kilograms.", "150그램 넣어.", True),
    ("en", "Add 1.5 kilograms.", "1.5킬로미터야.", True),
    ("en", "Drop by 3.5 percent.", "3.5퍼센트 줄여.", False),
    ("en", "Drop by 3.5 percent.", "35퍼센트 줄여.", True),
    ("en", "We need twenty-eight people.", "스물여덟 명이 필요해.", False),
    ("en", "We need 2 people.", "세 명이 필요해.", True),
    ("en", "We had one person, less than one percent.", "한 분으로, 1퍼센트도 안 됐어요.", False),
    ("en", "We had one person, less than one percent.", "두 분으로, 1퍼센트도 안 됐어요.", True),
    ("en", "Two people waited five minutes.", "두 분이 오 분 기다렸어요.", False),
    ("en", "It takes seventeen clicks to join the 401(k) plan.", "401(k)에 가입하려면 열일곱 번 클릭해야 해요.", False),
    ("en", "It takes seventeen clicks to join the 401(k) plan.", "도저히 할 엄두도 못 내는 거예요.", True),
    ("en", "Join the 403(b) plan after two clicks.", "두 번 누르면 457(b)에 가입할 수 있어요.", True),
    ("en", "Add 5 grams and 10 grams.", "10그램과 5그램을 넣어.", False),
    ("en", "Give me a second.", "잠깐만.", False),
    ("en", "We walked one hundred twenty meters.", "120미터를 걸었어.", False),
    ("ja", "八時半に出発。", "여덟 시 반에 출발해.", False),
    ("ja", "八時半に出発。", "여덟 시에 출발해.", True),
    ("zh", "再等十分钟。", "20분 더 기다려.", True),
    ("zh", "重八点五公斤。", "8.5킬로그램이야.", False),
    ("zh", "有两个人。", "두 개가 있어.", False),  # ambiguous classifier
])
def test_quantity_risk(lang, source, translated, wrong):
    assert ("quantity_mismatch" in detect_translation_quality_risks(source, translated, source_lang=lang)) == wrong


def test_dangling_duration_takes_priority_over_generic_clause_pairing(tmp_path):
    cues = [
        AsrSegment(1, 0, 2.6, "I knew from the beginning this would be an ambitious plan.", speaker="S1", language="en"),
        AsrSegment(2, 2.6, 5.3, "What I didn't know is this would take over three", speaker="S1", language="en"),
        AsrSegment(3, 5.32, 7.28, "grueling years to accomplish,", speaker="S1", language="en"),
    ]
    quantity = f"{cues[1].text} {cues[2].text}"
    calls = []

    class Translator:
        def translate_batch(self, texts, **kwargs):
            calls.append(list(texts))
            return ["처음부터 쉽지 않을 줄은 알았어." if text == cues[0].text
                    else "몰랐던 건, 꼬박 3년 넘게 걸린다는 거였어." for text in texts]

    cache = SqliteTranslationCache(tmp_path / "cache.db")
    for _ in range(2):
        output = translate_chunk_with_cache(
            cues, Translator(), cache, source_lang="en", target_lang="ko", model_cache_key="quantity_pair",
            use_cache=True, context_before=[], merge_clause_pairs=True,
        )
        assert "3년" in " ".join(cue.translated_text for cue in output[1:])
    assert calls == [[cues[0].text, quantity]]


@pytest.mark.parametrize("modifier_and_noun", ["고된 노력을", "지긋지긋한 고생을"])
def test_korean_split_keeps_an_adnominal_with_its_noun(modifier_and_noun):
    phrase = f"내가 몰랐던 건, 이걸 해내려면 3년 넘게 {modifier_and_noun} 해야 한다는 거였어."
    left, right = project_merged_korean_pair(phrase, ratio_a=0.65)
    assert f"{left} {right}" == phrase
    assert modifier_and_noun in left or modifier_and_noun in right


def test_number_contradiction_enters_selective_review(tmp_path):
    source = "Please wait thirty minutes."
    correct = "삼십 분 기다려 줘."
    wrong = "이십 분 기다려 줘."
    assert select_best_translation_candidate(source, [wrong, correct]) == correct
    calls = []
    class Translator:
        def translate_batch(self, texts, **kwargs):
            return [wrong for _ in texts]
        def refine_batch(self, texts, drafts, **kwargs):
            calls.extend(texts)
            return [correct for _ in texts]
    result = translate_chunk_with_cache(
        [AsrSegment(1, 0.0, 3.0, source, language="en")], Translator(),
        SqliteTranslationCache(tmp_path / "translations.db"), source_lang="en", target_lang="ko",
        model_cache_key="quantities-test", use_cache=False, reflection_pass=False, selective_reflection=True,
        context_before=[],
    )
    assert calls == [source]
    assert result[0].translated_text == correct


def test_cached_numerical_error_rechecked_only_when_review_enabled(tmp_path):
    source = "Meet me by eight tomorrow."
    cache = SqliteTranslationCache(tmp_path / "cached.db")
    rows = [AsrSegment(1, 0, 2, source, language="en")]
    options = dict(source_lang="en", target_lang="ko", model_cache_key="old", use_cache=True, context_before=[])
    class Translator:
        calls = 0
        def translate_batch(self, texts, **kwargs):
            self.calls += 1
            return ["내일 아홉 시에 만나." if self.calls == 1 else "내일 여덟 시에 만나."]
    translator = Translator()
    translate_chunk_with_cache(rows, translator, cache, **options)
    translate_chunk_with_cache(rows, translator, cache, **options)
    assert translator.calls == 1
    result = translate_chunk_with_cache(rows, translator, cache, selective_reflection=True, **options)
    assert translator.calls == 2
    assert "여덟" in result[0].translated_text


def test_shortening_a_dub_must_not_change_its_number(tmp_path):
    source = "Please meet me by eight tomorrow."
    original = "내일 아침에는 늦지 말고 꼭 여덟 시까지 이쪽으로 와 줘."
    class Translator:
        calls = 0
        def translate_batch(self, texts, **kwargs):
            return [original]
        def condense_for_dubbing_batch(self, items, **kwargs):
            self.calls += 1
            return ["내일 아홉 시까지 와 줘."]
    translator = Translator()
    result = translate_chunk_with_cache(
        [AsrSegment(1, 0, 1, source, language="en")], translator, SqliteTranslationCache(tmp_path / "fit.db"),
        source_lang="en", target_lang="ko", model_cache_key="fit", use_cache=False, context_before=[],
        concise_dubbing=True,
    )
    assert translator.calls > 0
    assert result[0].translated_text == original


# ══════════════════════════════════════════════════════════════════════════════
# [test_context_spelling.py]
# ══════════════════════════════════════════════════════════════════════════════

from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.japanese_reference import (
    resolve_application,
    resolve_sugar,
    select_application_references,
    select_sato_references,
)
from core.infra.translation.prompt_utils import sanitize_translated_subtitle_text


def test_rieul_particle_keeps_other_consonants_and_quotes():
    assert sanitize_translated_subtitle_text("한 달으로 변했어요. 서울으로부터 집으로.") == "한 달로 변했어요. 서울로부터 집으로."
    assert sanitize_translated_subtitle_text("밖으로, 빛으로도, 책으로만.") == "밖으로, 빛으로도, 책으로만."


def test_sugar_requires_time_context_and_unambiguous_reference():
    text = "なんで佐藤より先に買った"
    seg = AsrSegment(1, 1, 3, text, words=[AsrWord("なんで佐", 1, 2), AsrWord("藤より先に買った", 2, 3)])
    ref = AsrSegment(1, .9, 2.8, text.replace("佐藤", "砂糖"))
    assert resolve_sugar(seg, select_sato_references([ref])) is seg
    ingredient = AsrSegment(0, 0, .8, "みりんと醤油")
    corrected = resolve_sugar(seg, select_sato_references([ingredient, ref]))
    assert corrected.text == ref.text == "".join(w.text for w in corrected.words)
    for refs in ((), (ref, seg), (AsrSegment(2, 4, 5, ref.text),), (AsrSegment(2, 1, 3, "砂糖です"),)):
        assert resolve_sugar(seg, refs) is seg
    name = AsrSegment(1, 1, 3, "なんで佐藤さんより先に買った")
    assert resolve_sugar(name, (ref,)) is name


def test_malformed_sugar_needs_matching_context_even_with_particle_error():
    ref = AsrSegment(1, 1, 4, "砂糖が最後の方です")
    for spelling in ("砂头", "砂頭", "砂東"):
        seg = AsrSegment(1, 1, 4, spelling + "だ最後の方です")
        assert resolve_sugar(seg, (ref,)).text.startswith("砂糖")
        assert resolve_sugar(seg, (AsrSegment(1, 1, 4, "砂糖が最後かな"),)) is seg


def test_japanese_application_requires_an_overlapping_reference_with_matching_words():
    prefix = "面白そうだなと思って"
    segment = AsrSegment(1, 37.6, 41.0, prefix + "オープンしました", language="ja", words=[
        AsrWord(prefix, 37.6, 39.2),
        AsrWord("オー", 39.2, 39.6),
        AsrWord("プンしました", 39.6, 41.0),
    ])
    reference = AsrSegment(2, 36.2, 41.709, "あの" + prefix + "はい応募しましたここで", language="ja")
    corrected = resolve_application(segment, select_application_references([reference]))
    assert corrected.text == prefix + "応募しました"
    assert "".join(w.text for w in corrected.words) == corrected.text
    assert (corrected.words[-1].start_sec, corrected.words[-1].end_sec) == (39.2, 41.0)
    unrelated = AsrSegment(3, 37.7, 41.0, "明日応募しました", language="ja")
    late = AsrSegment(4, 50.0, 55.0, reference.text, language="ja")
    for refs in ((), (reference, segment), (unrelated,), (late,)):
        assert resolve_application(segment, refs) is segment


# ══════════════════════════════════════════════════════════════════════════════
# [test_glossary_extract_and_ab_loop.py]
# ══════════════════════════════════════════════════════════════════════════════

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
        "playerPreferSubtitles",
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


# ══════════════════════════════════════════════════════════════════════════════
# [test_glossary_reflection.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path
from typing import Any

from config import AppSettings
from core.domain.models import AsrSegment, LivePlayerOptions, PipelineOptions
from core.infra.repository.session_state_repo import build_live_state_key
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
from core.infra.translation.local_llm_adapter import LocalLlmTranslator
from core.infra.translation.openai_compat_adapter import OpenAICompatTranslator
from core.infra.translation.prompt_utils import (
    build_numbered_reflection_messages,
    build_numbered_translation_messages,
    glossary_digest,
    normalize_glossary,
)
from core.service.translation_helper import translate_chunk_with_cache, translation_cache_identity


def test_glossary_normalization_and_prompt_injection() -> None:
    raw = "  ケンジ=켄지  \r\n\r\n  新宿区=신주쿠구 \n"
    assert normalize_glossary(raw) == "ケンジ=켄지\n新宿区=신주쿠구"
    assert glossary_digest("") == ""
    assert len(glossary_digest(raw)) == 12

    msgs = build_numbered_translation_messages(
        ["ケンジ、新宿区に行こう"],
        src_name="Japanese",
        tgt_name="Korean",
        glossary=raw,
    )
    body = msgs[0]["content"]
    assert "[Glossary / Proper Nouns]" in body
    assert "ケンジ=켄지" in body
    assert "Strictly follow [Glossary / Proper Nouns]" in body

    ref_msgs = build_numbered_reflection_messages(
        ["ケンジ、新宿区に行こう"],
        ["겐지, 신주쿠구에 가자"],
        src_name="Japanese",
        tgt_name="Korean",
        context_before=["昨日の話だけど"],
        glossary=raw,
    )
    ref_body = ref_msgs[0]["content"]
    assert "Reflection review pass" in ref_body
    assert "SRC: ケンジ、新宿区に行こう | DRAFT: 겐지, 신주쿠구에 가자" in ref_body
    assert "ケンジ=켄지" in ref_body


def test_local_llm_refine_batch_and_fallback(monkeypatch: Any) -> None:
    translator = LocalLlmTranslator(group_size=2)
    prompts: list[str] = []

    def fake_raw(messages: list[dict[str, str]], max_new_tokens: int) -> str:
        prompts.append(messages[0]["content"])
        return "1. 켄지, 신주쿠구로 가자\n2. 응, 알겠어"

    monkeypatch.setattr(translator, "_generate_raw", fake_raw)
    out = translator.refine_batch(
        ["ケンジ、新宿区に行こう", "うん、分かった"],
        ["겐지, 신주쿠구에 가자", "응, 알았어"],
        source_lang="ja",
        target_lang="ko",
        glossary="ケンジ=켄지",
    )
    assert out == ["켄지, 신주쿠구로 가자", "응, 알겠어"]
    assert "ケンジ=켄지" in prompts[0]

    # 실패 시 초벌 결과 유지 검증
    def fail_raw(messages: list[dict[str, str]], max_new_tokens: int) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(translator, "_generate_raw", fail_raw)
    fallback = translator.refine_batch(
        ["A"],
        ["초벌 A"],
        source_lang="ja",
        target_lang="ko",
    )
    assert fallback == ["초벌 A"]


def test_llama_cpp_refine_batch_parallel_and_fallback(tmp_path: Path, monkeypatch: Any) -> None:
    tr = LlamaCppTranslator(runtime_dir=tmp_path, group_size=1, parallel_groups=2)
    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    seen_prompts: list[str] = []

    def fake_chat(
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        response_format: Any = None,
        cache_prompt: bool = True,
    ) -> str:
        content = "\n".join(m["content"] for m in messages)
        seen_prompts.append(content)
        if "SRC: B" in content:
            raise RuntimeError("temporary slot error")
        return '{"translations": ["다듬어진 A"]}'

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    out = tr.refine_batch(
        ["A", "B"],
        ["초벌 A", "초벌 B"],
        source_lang="ja",
        target_lang="ko",
        glossary="A=에이",
    )
    assert out == ["다듬어진 A", "초벌 B"]
    assert any("A=에이" in p for p in seen_prompts)


def test_openai_compat_glossary_and_reflection(monkeypatch: Any) -> None:
    tr = OpenAICompatTranslator(base_url="http://localhost:11434/v1", model="qwen2.5:14b")
    calls: list[tuple[str, str]] = []

    def fake_call(system_prompt: str, user_prompt: str) -> str:
        calls.append((system_prompt, user_prompt))
        if "감수자" in system_prompt:
            return '{"translations": ["켄지, 잘 지냈어?"]}'
        return '{"translations": ["겐지, 건강했어?"]}'

    monkeypatch.setattr(tr, "_call_llm", fake_call)
    draft = tr.translate_batch(
        ["ケンジ、元気だった？"],
        source_lang="ja",
        target_lang="ko",
        glossary="ケンジ=켄지",
        context_after=["また会えてよかった。"],
    )
    assert draft == ["겐지, 건강했어?"]
    assert "また会えてよかった。" in calls[0][1]
    assert "ケンジ=켄지" in calls[0][1]

    refined = tr.refine_batch(
        ["ケンジ、元気だった？"],
        draft,
        source_lang="ja",
        target_lang="ko",
        glossary="ケンジ=켄지",
        context_after=["また会えてよかった。"],
    )
    assert refined == ["켄지, 잘 지냈어?"]
    assert "また会えてよかった。" in calls[1][1]
    assert "ケンジ=켄지" in calls[1][1]

    # 불일치 응답 시 초벌 유지
    monkeypatch.setattr(tr, "_call_llm", lambda s, u: "invalid json")
    assert tr.refine_batch(["X"], ["초벌 X"], source_lang="ja", target_lang="ko") == ["초벌 X"]


def test_cache_and_state_keys_preserve_defaults_and_isolate_options(tmp_path: Path) -> None:
    settings = AppSettings()
    base_opts = PipelineOptions(video_path=tmp_path / "v.mp4")
    base_key = translation_cache_identity(base_opts, settings)
    assert "|g=" not in base_key
    assert "|reflect=" not in base_key

    gloss_opts = PipelineOptions(video_path=tmp_path / "v.mp4", glossary="ケンジ=켄지")
    refl_opts = PipelineOptions(video_path=tmp_path / "v.mp4", glossary="ケンジ=켄지", reflection_pass=True)
    assert translation_cache_identity(gloss_opts, settings) != base_key
    assert translation_cache_identity(refl_opts, settings) != translation_cache_identity(gloss_opts, settings)

    lp_base = LivePlayerOptions(video_path=tmp_path / "v.mp4")
    lp_gloss = LivePlayerOptions(video_path=tmp_path / "v.mp4", glossary="ケンジ=켄지")
    lp_refl = LivePlayerOptions(video_path=tmp_path / "v.mp4", glossary="ケンジ=켄지", reflection_pass=True)
    k0 = build_live_state_key(lp_base, settings)
    k1 = build_live_state_key(lp_gloss, settings)
    k2 = build_live_state_key(lp_refl, settings)
    assert len({k0, k1, k2}) == 3


def test_translate_chunk_with_cache_runs_reflection_and_caches_result(tmp_path: Path) -> None:
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    segs = [AsrSegment(1, 0.0, 2.0, "ケンジ、おはよう")]

    class TwoPassTranslator:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def translate_batch(self, texts: list[str], *, source_lang: str, target_lang: str, context_before=None, glossary=None) -> list[str]:
            self.calls.append(f"translate:{glossary}")
            return ["겐지, 좋은 아침"]

        def refine_batch(self, texts: list[str], drafts: list[str], *, source_lang: str, target_lang: str, context_before=None, glossary=None) -> list[str]:
            self.calls.append(f"refine:{drafts[0]}:{glossary}")
            return ["켄지, 안녕"]

    tr = TwoPassTranslator()
    out1 = translate_chunk_with_cache(
        segs,
        tr,  # type: ignore[arg-type]
        cache,
        source_lang="ja",
        target_lang="ko",
        model_cache_key="test|g=abc|reflect=1",
        use_cache=True,
        context_before=[],
        glossary="ケンジ=켄지",
        reflection_pass=True,
    )
    assert out1[0].translated_text == "켄지, 안녕"
    assert tr.calls == ["translate:ケンジ=켄지", "refine:겐지, 좋은 아침:ケンジ=켄지"]

    # 캐시 적중 시 번역기 재호출 없이 Reflection 결과 반환
    out2 = translate_chunk_with_cache(
        segs,
        tr,  # type: ignore[arg-type]
        cache,
        source_lang="ja",
        target_lang="ko",
        model_cache_key="test|g=abc|reflect=1",
        use_cache=True,
        context_before=[],
        glossary="ケンジ=켄지",
        reflection_pass=True,
    )
    assert out2[0].translated_text == "켄지, 안녕"
    assert len(tr.calls) == 2


def test_server_and_cli_accept_glossary_and_reflection(tmp_path: Path) -> None:
    from cli import build_parser
    from server import CreateJobRequest, CreatePlayerSessionRequest

    job_req = CreateJobRequest(video_path="a.mp4", glossary="A=에이", reflection_pass=True)
    assert job_req.glossary == "A=에이"
    assert job_req.reflection_pass is True

    player_req = CreatePlayerSessionRequest(video_path="a.mp4", glossary="B=비", reflection_pass=True)
    assert player_req.glossary == "B=비"
    assert player_req.reflection_pass is True

    args = build_parser().parse_args(["video.mp4", "--glossary", "C=씨", "--reflection"])
    assert args.glossary == "C=씨"
    assert args.reflection is True


def test_llm_language_name_resolution_uses_english_names_in_prompts() -> None:
    from config import LANGUAGE_MAP
    from core.infra.translation.prompt_utils import (
        build_numbered_translation_messages,
        resolve_llm_language_name,
    )

    assert resolve_llm_language_name("ja", LANGUAGE_MAP) == "Japanese"
    assert resolve_llm_language_name("en", LANGUAGE_MAP) == "English"
    assert resolve_llm_language_name("ko", LANGUAGE_MAP) == "Korean"

    msgs = build_numbered_translation_messages(
        ["すごい！"],
        src_name=resolve_llm_language_name("ja", LANGUAGE_MAP),
        tgt_name=resolve_llm_language_name("ko", LANGUAGE_MAP),
    )
    prompt = msgs[0]["content"]
    assert "Japanese-to-Korean" in prompt
    assert "Hanzi" in prompt

    from core.infra.translation.prompt_utils import parse_numbered_output

    assert parse_numbered_output("1. <자연스러운 번역문>", 1) == ["자연스러운 번역문"]


def test_llama_cpp_slices_line_hints_across_subgroups_and_refine(tmp_path: Path, monkeypatch: Any) -> None:
    tr = LlamaCppTranslator(runtime_dir=tmp_path, group_size=1, parallel_groups=2)
    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    seen_user_prompts: list[str] = []

    def fake_chat(
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        response_format: Any = None,
        cache_prompt: bool = True,
    ) -> str:
        user_txt = messages[-1]["content"]
        seen_user_prompts.append(user_txt)
        if "1. First line" in user_txt:
            return '{"translations": ["첫 대사"]}'
        return '{"translations": ["둘째 대사"]}'

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    hints = [
        {"sec": 1.4, "max_chars": 9, "speaker": "S1(M)"},
        {"sec": 2.6, "max_chars": 17, "speaker": "S2(F)"},
    ]
    out = tr.translate_batch(
        ["First line", "Second line"],
        source_lang="en",
        target_lang="ko",
        line_hints=hints,
    )
    assert out == ["첫 대사", "둘째 대사"]
    assert len(seen_user_prompts) == 2
    assert any("<= 9 chars (1.4s), Speaker S1(M)" in p for p in seen_user_prompts)
    assert any("<= 17 chars (2.6s), Speaker S2(F)" in p for p in seen_user_prompts)
