"""주제 브리프·동적 다의어 가이드·오염 용어집 정제·일본어 세션 용어 원장 단위 테스트."""

from __future__ import annotations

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
