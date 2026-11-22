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
