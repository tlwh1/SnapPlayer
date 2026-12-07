"""영→한 도메인 전문용어 자동 힌트 주입 및 직역 오역 교정 테스트."""

from __future__ import annotations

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
