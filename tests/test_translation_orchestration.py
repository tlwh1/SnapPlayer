"""번역 청크 조율 · 오류 복구 · Selective Quality Gate · 메타데이터/절 투영 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_translation_helper.py]
# ══════════════════════════════════════════════════════════════════════════════

from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.segment_coalescer import coalesce_asr_segments
from core.infra.subtitle.postprocessor import wrap_korean_subtitle
from core.infra.translation.prompt_utils import repair_asr_subword_splits
from core.infra.translation.quality_gate import detect_condense_semantic_risks, detect_translation_quality_risks
from core.infra.translation.terminology_ko import correct_korean_translation_calques, repair_contextual_asr_terms
from core.service.translation_helper import translate_chunk_with_cache


def test_software_homophones_and_product_names_remain_contextual():
    context = "How to give ChatGPT Dots real jobs"
    ambiguous = "Use ChatGPT, Codec, or Dots for work."
    assert repair_contextual_asr_terms(ambiguous, source_lang="en", context=context) == ambiguous.replace("Codec", "Codex")
    assert repair_contextual_asr_terms("Use an audio codec.", source_lang="en", context=context) == "Use an audio codec."
    assert repair_contextual_asr_terms("Use M CP to edit.", source_lang="en", context=context) == "Use MCP to edit."

    class Translator:
        def translate_batch(self, texts, **kwargs):
            assert texts == [ambiguous.replace("Codec", "Codex")]
            assert "Dots=닷" in kwargs["glossary"].splitlines()
            return ["챗지피티나 코덱스, 혹은 Dots를 써요."]
    [cue] = translate_chunk_with_cache(
        [AsrSegment(1, 0, 4, ambiguous, language="en")], Translator(), None,
        source_lang="en", target_lang="ko", model_cache_key="test", use_cache=False,
        context_before=[], video_title=context, glossary="Dot=도트", explicit_glossary="",
    )
    assert cue.source_text == ambiguous.replace("Codec", "Codex")
    assert "닷을 써요" in cue.translated_text
    assert correct_korean_translation_calques(
        "Use the dot product.", "도트 곱을 쓰세요.", batch_source_context=context,
    ) == "도트 곱을 쓰세요."
    assert correct_korean_translation_calques(
        "Use the Dot.", "도트를 써요.", batch_source_context=context,
        explicit_glossary="Dot=도트",
    ) == "도트를 써요."


def test_japanese_auxiliary_attaches_to_preceding_te_form_with_same_speaker():
    from dataclasses import replace

    left = AsrSegment(1, 25.98, 26.40, "助けて", language="ja", speaker="S2", speech_onset_sec=25.98)
    right = AsrSegment(2, 26.725, 27.12, "くれてありがとう", language="ja", speaker="S2")
    [merged] = coalesce_asr_segments([left, right])
    assert (merged.text, merged.start_sec, merged.end_sec, merged.speech_onset_sec) == (
        "助けてくれてありがとう", 25.98, 27.12, 25.98,
    )
    assert len(coalesce_asr_segments([left, replace(right, speaker="S3")])) == 2
    assert len(coalesce_asr_segments([replace(left, text="助けて！"), right])) == 2


def test_asr_repairs_tesla_coil_only_in_electrical_context():
    assert repair_asr_subword_splits("The electronic zapping you hear from the testicle coils") == (
        "The electronic zapping you hear from the Tesla coils"
    )
    assert repair_asr_subword_splits("They said testicle coils as a joke.") == (
        "They said testicle coils as a joke."
    )


def test_asr_preserves_retirement_account_ids_in_savings_context():
    assert repair_asr_subword_splits("They cannot save through the four one cable.") == (
        "They cannot save through the 401(k)."
    )
    assert repair_asr_subword_splits("They can join a403b plan.") == "They can join a 403(b) plan."
    assert repair_asr_subword_splits("We route the four one cable to its port.") == (
        "We route the four one cable to its port."
    )


def test_spoken_korean_preserves_lexical_negation_and_polite_prohibitives():
    source = "I didn't know anything about fish."
    translated = "저는 물고기에 대해 아무것도 몰랐어요."
    assert "missing_negation" not in detect_translation_quality_risks(source, translated, source_lang="en")
    assert "missing_negation" in detect_translation_quality_risks(source, "물고기에 대해 잘 알았어요.", source_lang="en")
    assert "negation_omission_condense" in detect_condense_semantic_risks(source, translated, "물고기를 잘 알았어요.")
    assert "missing_negation" not in detect_translation_quality_risks(
        "Don't get me wrong, I really enjoyed the trip.",
        "오해는 마세요. 여행은 정말 즐거웠어요.",
        source_lang="en",
    )
    assert "missing_negation" not in detect_translation_quality_risks(
        "I recommend that you do not start with thirty different tasks.",
        "처음부터 서른 가지 일을 시작하지 말라는 뜻이에요.",
        source_lang="en",
    )
    assert "missing_negation" not in detect_translation_quality_risks(
        "It looks like the watch I was wearing, doesn't it?",
        "제가 차고 있던 시계랑 비슷해 보이죠?",
        source_lang="en",
    )


def test_long_translation_retranslates_at_word_times_instead_of_character_ratios():
    words = [AsrWord("We", 100.10, 100.25), AsrWord(" arrived.", 100.25, 100.80),
             AsrWord(" Beautiful", 107.20, 107.65), AsrWord(" sunset.", 107.65, 108.10)]
    original = AsrSegment(1, 100.10, 108.10, "We arrived. Beautiful sunset.", language="en", words=words)

    class Translator:
        def translate_batch(self, texts, **kwargs):
            return ["".join(["아주 긴 번역이 필요하다는 설명을 붙이면 자막이 너무 길어져서 나누어야 합니다. "] * 3)
                    if text == original.text else {"We arrived.": "도착했어요.", "Beautiful sunset.": "아름다운 노을이네요."}[text]
                    for text in texts]

    output = translate_chunk_with_cache(
        [original], Translator(), None, source_lang="en", target_lang="ko", model_cache_key="test",
        use_cache=False, context_before=[],
    )
    assert [(s.start_sec, s.end_sec) for s in output] == [(100.10, 100.80), (107.20, 108.10)]
    assert [s.source_text for s in output] == ["We arrived.", "Beautiful sunset."]
    assert all(len(wrap_korean_subtitle(s.translated_text).splitlines()) <= 2 for s in output)


def test_long_translation_keeps_number_with_scale_at_acoustic_split():
    words = [
        AsrWord("There", 0.0, 0.2),
        AsrWord(" are", 0.2, 0.4),
        AsrWord(" 17", 0.4, 0.6),
        AsrWord(" million", 1.0, 1.2),
        AsrWord(" lines", 1.2, 1.45),
        AsrWord(" here.", 1.45, 1.7),
    ]
    original = AsrSegment(1, 0.0, 1.7, "There are 17 million lines here.", language="en", words=words)

    class Translator:
        def translate_batch(self, texts, **kwargs):
            translations = {
                original.text: "실제 길이가 긴 번역문에서는 음성 인식으로 확인한 단어 경계에서 나누어야 합니다. " * 3,
                "There are": "여기에는",
                "17 million lines here.": "1,700만 줄이 있어요.",
            }
            return [translations[text] for text in texts]

    output = translate_chunk_with_cache(
        [original], Translator(), None, source_lang="en", target_lang="ko", model_cache_key="test",
        use_cache=False, context_before=[],
    )
    assert [cue.source_text for cue in output] == ["There are", "17 million lines here."]
    assert output[1].start_sec == 0.4


def test_translate_chunk_forwards_timing_and_speaker_hints(tmp_path) -> None:
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.infra.translation.prompt_utils import build_json_translation_messages

    cache = SqliteTranslationCache(tmp_path / "cache.db")
    captured: list[list[dict]] = []

    class HintAwareTranslator:
        def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, line_hints=None, **kwargs):
            captured.append(list(line_hints or []))
            return ["진짜 멋지죠?", "맞아요."]

    segs = [
        AsrSegment(1, 0.0, 1.5, "That's going to blow your mind!", language="en", speaker="S1", speaker_gender="male"),
        AsrSegment(2, 1.6, 2.8, "Totally agree.", language="en", speaker="S2", speaker_gender="female"),
    ]
    out = translate_chunk_with_cache(
        segs,
        HintAwareTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="hint-test",
        use_cache=True,
        context_before=[],
    )
    assert [s.translated_text for s in out] == ["진짜 멋지죠?", "맞아요."]
    assert len(captured) == 1
    assert captured[0][0]["speaker"] == "S1(M)"
    assert captured[0][1]["speaker"] == "S2(F)"
    assert captured[0][0]["sec"] == 1.5
    assert captured[0][0]["max_chars"] == 10

    msgs = build_json_translation_messages(
        [s.text for s in segs],
        src_name="English",
        tgt_name="Korean",
        line_hints=captured[0],
    )
    assert "[Cue Timing & Speaker Hints" in msgs[1]["content"]
    assert "Speaker S1(M)" in msgs[1]["content"]
    assert "<= 10 chars" in msgs[1]["content"]


def test_pure_stage_cue_preserves_brackets_and_stays_silent_in_tts(tmp_path) -> None:
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.infra.translation.prompt_utils import _language_pair_style_rule
    from core.service.tts_dubbing_service import normalize_tts_text

    cache = SqliteTranslationCache(tmp_path / "cue_cache.db")
    seen_texts: list[str] = []

    class CaptureTranslator:
        def translate_batch(self, texts, **kwargs):
            seen_texts.extend(texts)
            return ["바로 시작할게요." for _ in texts]

    segs = [
        AsrSegment(1, 0.0, 1.5, "Let's get started.", language="en"),
        AsrSegment(2, 1.6, 2.2, "[music]", language="en"),
    ]
    out = translate_chunk_with_cache(
        segs,
        CaptureTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="cue-test",
        use_cache=True,
        context_before=[],
    )
    assert seen_texts == ["Let's get started."]
    assert [s.translated_text for s in out] == ["바로 시작할게요.", "[음악]"]
    assert normalize_tts_text(out[1].translated_text, lang="ko") == ""
    assert "~해요/~예요" in _language_pair_style_rule("English", "Korean")


def test_find_dubbing_overbudget_items_and_spoken_char_counter() -> None:
    from core.infra.translation.prompt_utils import (
        count_spoken_chars,
        estimate_spoken_char_budget,
        find_dubbing_overbudget_items,
    )

    # 공백·문장부호·[음악]은 발화 음절 수에서 제외 ("안녕오늘어때" = 6자)
    assert count_spoken_chars("안녕, 오늘 어때? [음악]") == 6
    assert estimate_spoken_char_budget(2.0, "ko") == 11

    segs = [
        AsrSegment(1, 0.0, 2.0, "It is really amazing out here.", language="en"),
        AsrSegment(2, 2.5, 4.5, "Look at that.", language="en"),
        AsrSegment(3, 5.0, 6.2, "[music]", language="en"),
    ]
    translations = [
        "와 여기는 바깥 풍경이 정말 말도 안 되게 멋지네요.",  # 20 spoken (> threshold 14 for 2.0s)
        "저기 좀 봐봐.",  # 5 spoken (예산 이내)
        "[음악]",  # 무대 지시어 제외
    ]
    items = find_dubbing_overbudget_items(segs, translations, target_lang="ko")
    assert len(items) == 1
    assert items[0]["index"] == 0
    assert items[0]["budget"] == 11
    assert items[0]["spoken_len"] == 20


def test_concise_dubbing_condenses_only_overbudget_lines_and_caches(tmp_path) -> None:
    from core.infra.repository.sqlite_cache import SqliteTranslationCache

    cache = SqliteTranslationCache(tmp_path / "dub_cache.db")
    condensed_requests: list[list[dict]] = []
    partial_emitted: list[str] = []

    class CondenseTranslator:
        def translate_batch(self, texts, *, on_group_translated=None, **kwargs):
            res = [
                "지금 바깥 풍경이 믿을 수 없을 만큼 정말로 끝내주네요." if "amazing" in t else "저기 좀 봐."
                for t in texts
            ]
            if on_group_translated:
                on_group_translated(list(range(len(res))), res)
            return res

        def condense_for_dubbing_batch(self, items, *, source_lang, target_lang, glossary=None):
            condensed_requests.append(list(items))
            return ["여기 풍경 진짜 끝내줘!"]

    segs = [
        AsrSegment(1, 0.0, 2.0, "It is really amazing out here.", language="en"),
        AsrSegment(2, 2.5, 4.5, "Look at that.", language="en"),
    ]
    out = translate_chunk_with_cache(
        segs,
        CondenseTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="dub-test|dub=1",
        use_cache=True,
        context_before=[],
        concise_dubbing=True,
        on_partial_translated=lambda subs: partial_emitted.extend(s.translated_text for s in subs),
    )

    assert len(condensed_requests) == 1
    assert len(condensed_requests[0]) == 1
    assert condensed_requests[0][0]["index"] == 0
    assert [s.translated_text for s in out] == ["여기 풍경 진짜 끝내줘!", "저기 좀 봐."]
    assert partial_emitted == ["여기 풍경 진짜 끝내줘!", "저기 좀 봐."]
    # 2회차 호출 시 축약된 최종 결과가 캐시 히트됨
    out2 = translate_chunk_with_cache(
        segs,
        CondenseTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="dub-test|dub=1",
        use_cache=True,
        context_before=[],
        concise_dubbing=True,
    )
    assert [s.translated_text for s in out2] == ["여기 풍경 진짜 끝내줘!", "저기 좀 봐."]
    assert len(condensed_requests) == 1


def test_concise_dubbing_rejects_bad_condensation_and_falls_back_to_complete_chat(tmp_path) -> None:
    import json
    from core.infra.repository.sqlite_cache import SqliteTranslationCache

    cache = SqliteTranslationCache(tmp_path / "dub_fallback.db")

    class ChatFallbackTranslator:
        def translate_batch(self, texts, **kwargs):
            return ["오늘은 정말로 바깥 날씨가 믿기 어려울 만큼 화창하고 좋네요." for _ in texts]

        def complete_chat(self, system_prompt, user_prompt, *, max_tokens=256):
            return json.dumps({"translations": [{"id": 1, "text": "오늘 날씨 진짜 좋네!"}]}, ensure_ascii=False)

    segs = [AsrSegment(1, 0.0, 2.0, "Weather is unbelievably nice today.", language="en")]
    out = translate_chunk_with_cache(
        segs,
        ChatFallbackTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="chat-dub",
        use_cache=True,
        context_before=[],
        concise_dubbing=True,
    )
    assert out[0].translated_text == "오늘 날씨 진짜 좋네!"

    # 길이가 줄지 않거나 과도 절단된 리라이트는 거부하고 초벌 번역 유지
    class BadCondenseTranslator:
        def translate_batch(self, texts, **kwargs):
            return ["오늘은 정말 바깥 날씨가 너무나도 화창하고 좋네요." for _ in texts]

        def condense_for_dubbing_batch(self, items, **kwargs):
            return ["오늘."]  # 너무 짧음 (과도한 정보 소실)

    out_bad = translate_chunk_with_cache(
        segs,
        BadCondenseTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="bad-dub",
        use_cache=False,
        context_before=[],
        concise_dubbing=True,
    )
    assert out_bad[0].translated_text == "오늘은 정말 바깥 날씨가 너무나도 화창하고 좋네요."


def test_korean_source_video_bypasses_llm_translation_safely(tmp_path) -> None:
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.service.translation_helper import is_same_language_passthrough

    cache = SqliteTranslationCache(tmp_path / "ko_pass.db")

    class MustNotCallTranslator:
        def translate_batch(self, texts, **kwargs):
            raise AssertionError("한국어→한국어 동일 언어 구간에서 LLM 번역을 호출하면 안 됩니다.")

    ko_segs = [
        AsrSegment(1, 0.0, 2.0, "오늘 서울 날씨가 정말 좋네요.", language="ko"),
        AsrSegment(2, 2.2, 3.0, "[music]", language="ko"),
    ]
    assert is_same_language_passthrough("ko", "ko", ko_segs) is True

    emitted: list[str] = []
    out = translate_chunk_with_cache(
        ko_segs,
        MustNotCallTranslator(),
        cache,
        source_lang="ko",
        target_lang="ko",
        model_cache_key="ko-test",
        use_cache=True,
        context_before=[],
        on_partial_translated=lambda subs: emitted.extend(s.translated_text for s in subs),
    )
    assert [s.translated_text for s in out] == ["오늘 서울 날씨가 정말 좋네요.", "[음악]"]
    assert all(s.tier == "final" for s in out)
    assert emitted == ["오늘 서울 날씨가 정말 좋네요.", "[음악]"]

    # 일본어 가나가 포함된 오감지(ko) 청크는 패스스루하지 않음
    false_ko_segs = [AsrSegment(1, 0.0, 2.0, "今日はいい天気ですね。", language="ko")]
    assert is_same_language_passthrough("ko", "ko", false_ko_segs) is False


def test_korean_to_foreign_target_translation_prompts_and_wrapping(tmp_path) -> None:
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.infra.subtitle.postprocessor import wrap_korean_subtitle
    from core.infra.translation.prompt_utils import (
        build_json_translation_messages,
        build_translategemma_translation_messages,
    )
    from core.service.translation_helper import resolve_effective_target_lang

    # 한국어 원어 영상에서 타국어 옵션(기본 영어) 적용 여부 검증
    assert resolve_effective_target_lang("ko", "ko", "ko") == "ko"
    assert resolve_effective_target_lang("ko", "ko", "en") == "en"
    assert resolve_effective_target_lang("ja", "ko", "en") == "ko"

    # 비한국어(en) 목표 프롬프트에는 한국어 전용 반말/해요체 강제 문구가 섞이지 않아야 함
    ko_en_msgs = build_json_translation_messages(
        ["어떤 심장내과 의사분이 이렇게 말씀하시더라구요."],
        src_name="Korean",
        tgt_name="English",
        context_before=["심장 이야기를 해볼게요 => Let's talk about the heart."],
        line_hints=[{"sec": 2.4, "max_chars": 34, "speaker": "S1", "register": "polite"}],
    )
    joined_ko_en = ko_en_msgs[0]["content"] + ko_en_msgs[1]["content"]
    assert "English" in joined_ko_en
    assert "해요체" not in joined_ko_en
    assert "반말" not in joined_ko_en

    tg_msgs = build_translategemma_translation_messages(
        ["조금만 뛰어도 심박수가 올라가요."],
        src_name="Korean",
        src_code="ko",
        tgt_name="English",
        tgt_code="en",
        context_before=["심박수 이야기 => Let's talk about heart rate."],
    )
    assert "Let's talk about heart rate." in tg_msgs[0]["content"]
    assert "해요" not in tg_msgs[0]["content"]

    # 영어 자막 줄바꿈은 한국어 폭(22자)이 아닌 영문 40자 기준을 사용해 불필요하게 찢지 않음
    wrapped_en = wrap_korean_subtitle(
        "Once you keep running steadily, your heart rate drops.",
        max_line_chars=22,
        target_lang="en",
    )
    assert len(wrapped_en.splitlines()) <= 2

    # ko -> en 번역 호출 및 무대 태그 영문 변환 확인
    cache = SqliteTranslationCache(tmp_path / "ko_en.db")
    captured_targets: list[str] = []

    class DummyKoEnTranslator:
        def translate_batch(self, texts, *, source_lang, target_lang, **kwargs):
            captured_targets.append(target_lang)
            return ["My heart rate rises easily even with light jogging."]

    segs = [
        AsrSegment(1, 0.0, 2.5, "조금만 뛰어도 심박수가 올라가요.", language="ko"),
        AsrSegment(2, 2.6, 3.2, "[음악]", language="ko"),
    ]
    out = translate_chunk_with_cache(
        segs,
        DummyKoEnTranslator(),
        cache,
        source_lang="ko",
        target_lang="en",
        model_cache_key="ko-en-test",
        use_cache=True,
        context_before=[],
    )
    assert captured_targets == ["en"]
    assert out[0].translated_text == "My heart rate rises easily even with light jogging."
    assert out[0].target_lang == "en"
    assert out[1].translated_text == "[Music]"


def test_long_translation_split_preserves_spaces_for_parakeet_stripped_words() -> None:
    """선행 공백이 제거된 AsrWord(Parakeet 등)를 2줄 초과 재분할할 때도 영문 띄어쓰기가 붙지 않아야 합니다."""
    from core.infra.asr.vad_segmenter import join_asr_words_text

    parakeet_words = [
        AsrWord("We", 528.30, 528.55, 1.0),
        AsrWord("returned", 528.55, 528.95, 1.0),
        AsrWord("the", 528.95, 529.10, 1.0),
        AsrWord("following", 529.10, 529.55, 1.0),
        AsrWord("day", 529.55, 529.85, 1.0),
        AsrWord("for", 529.85, 530.05, 1.0),
        AsrWord("sunset", 530.05, 530.60, 1.0),
        AsrWord("where", 530.65, 530.90, 1.0),
        AsrWord("the", 530.90, 531.05, 1.0),
        AsrWord("light", 531.05, 531.25, 1.0),
        AsrWord("was", 531.25, 531.40, 1.0),
        AsrWord("different.", 531.40, 531.85, 1.0),
    ]
    assert join_asr_words_text(parakeet_words, lang="en") == (
        "We returned the following day for sunset where the light was different."
    )
    assert join_asr_words_text(
        [AsrWord("今日", 0.0, 0.2), AsrWord("は", 0.2, 0.4), AsrWord("晴れ", 0.4, 0.7)],
        lang="ja",
    ) == "今日は晴れ"

    seg = AsrSegment(
        index=150,
        start_sec=528.30,
        end_sec=531.85,
        text="We returned the following day for sunset where the light was different.",
        language="en",
        words=parakeet_words,
        speech_onset_sec=528.30,
    )

    class LongThenShortTranslator:
        def translate_batch(self, texts, **kwargs):
            out = []
            for t in texts:
                if t == seg.text:
                    out.append("다음 날 해 질 녘에 빛이 아주 조금 다르게 비치는 현장을 확인하려고 우리는 다시 그곳으로 돌아갔었어.")
                else:
                    out.append(f"번역: {t[:18]}")
            return out

    res = translate_chunk_with_cache(
        [seg],
        LongThenShortTranslator(),
        None,
        source_lang="en",
        target_lang="ko",
        model_cache_key="parakeet-split-test",
        use_cache=False,
        context_before=[],
    )
    assert len(res) == 2
    for sub in res:
        assert " " in sub.source_text
        assert "Wereturned" not in sub.source_text
        assert sub.speech_onset_sec is not None


def test_timing_fit_respects_trailing_gap_and_condenses_only_crowded_overbudget_lines(tmp_path) -> None:
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.infra.translation.prompt_utils import find_dubbing_overbudget_items

    # 1) #6(2초, 바로 다음 대사 연결) -> 여유 없음 -> 초과 감지
    # 2) 여유 1.5초가 뒤따르는 2초 대사 -> 실제 발화 호흡 슬롯 여유 반영 -> 불필요한 압축 제외
    segs = [
        AsrSegment(6, 21.0, 23.0, "into this fabric, it doesn't just sit there.", language="en"),
        AsrSegment(7, 23.0, 26.0, "Its mass warps the space around it.", language="en"),
        AsrSegment(8, 29.0, 31.0, "Look at how light bends.", language="en"),
        AsrSegment(9, 34.5, 36.5, "Next step.", language="en"),
    ]
    translations = [
        "이 공간-시간이라는 유연한 천 안으로 들어가면, 그냥 가만히 있지 않거든.",  # 29 spoken (2.0s, gap 없음 -> 초과)
        "그 질량이 주변 공간을 휘게 만들어.",  # 15 spoken (3.0s, budget 16 -> 정상)
        "빛이 어떻게 휘어지는지 한 번 자세히 봐봐.",  # 18 spoken (2.0s이지만 뒤 공백 +3.5s -> use_slot_gap 시 eff_dur=3.3s, budget=18 -> 초과 아님)
        "다음 단계.",  # 4 spoken
    ]

    gap_items = find_dubbing_overbudget_items(
        segs,
        translations,
        target_lang="ko",
        tolerance_ratio=1.38,
        min_excess_chars=4,
        use_slot_gap=True,
    )
    assert [it["index"] for it in gap_items] == [0]

    condensed_calls: list[list[dict]] = []

    class TimingFitTranslator:
        def translate_batch(self, texts, *, on_group_translated=None, **kwargs):
            res = [
                "이 공간-시간이라는 유연한 천 안으로 들어가면, 그냥 가만히 있지 않거든.",
                "그 질량이 주변 공간을 휘게 만들어.",
                "빛이 어떻게 휘어지는지 한 번 자세히 봐봐.",
                "다음 단계.",
            ]
            if on_group_translated:
                on_group_translated(list(range(len(res))), res)
            return res

        def condense_for_dubbing_batch(self, items, *, source_lang, target_lang, glossary=None):
            condensed_calls.append(list(items))
            return ["이 천에 들어가면 가만히 안 있거든."]

    cache = SqliteTranslationCache(tmp_path / "timing_fit.db")
    out = translate_chunk_with_cache(
        segs,
        TimingFitTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="timing-fit-test|tfit=1",
        use_cache=True,
        context_before=[],
        concise_dubbing=False,
        timing_fit=True,
    )
    assert len(condensed_calls) == 1
    assert len(condensed_calls[0]) == 1
    assert condensed_calls[0][0]["index"] == 0
    assert out[0].translated_text == "이 천에 들어가면 가만히 안 있거든."
    assert out[2].translated_text == "빛이 어떻게 휘어지는지 한 번 자세히 봐봐."


def test_three_line_korean_single_clause_not_chopped_mid_phrase(tmp_path) -> None:
    from core.infra.repository.sqlite_cache import SqliteTranslationCache

    # 3줄(<=3줄) 한국어 번역은 문장 종결·명시적 종속절 경계가 없으면 단어 중간('how an / economy')에서 재분할하지 않아야 함
    words = [
        AsrWord("These", 37.24, 37.50),
        AsrWord(" are", 37.50, 37.68),
        AsrWord(" the", 37.68, 37.82),
        AsrWord(" forces", 37.82, 38.20),
        AsrWord(" that", 38.20, 38.40),
        AsrWord(" shape", 38.40, 38.65),
        AsrWord(" how", 38.65, 38.80),
        AsrWord(" an", 38.80, 38.92),
        AsrWord(" economy", 38.92, 39.40),
        AsrWord(" moves", 39.40, 39.80),
        AsrWord(" over", 39.80, 40.05),
        AsrWord(" years", 40.05, 40.45),
        AsrWord(" and", 40.45, 40.65),
        AsrWord(" decades,", 40.65, 41.30),
        AsrWord(" not", 41.45, 41.70),
        AsrWord(" days.", 41.70, 42.16),
    ]
    seg = AsrSegment(
        1,
        37.24,
        42.16,
        "These are the forces that shape how an economy moves over years and decades, not days.",
        language="en",
        words=words,
    )
    calls: list[list[str]] = []

    class ThreeLineTranslator:
        def translate_batch(self, texts, **kwargs):
            calls.append(list(texts))
            return ["이 힘들이 바로 경제가 며칠이 아니라 수십 년에 걸쳐 움직이는 방식을 결정하는 거예요."]

    out = translate_chunk_with_cache(
        [seg],
        ThreeLineTranslator(),
        SqliteTranslationCache(tmp_path / "three_line.db"),
        source_lang="en",
        target_lang="ko",
        model_cache_key="three-line-test",
        use_cache=False,
        context_before=[],
        max_line_chars=22,
    )
    assert len(calls) == 1
    assert len(out) == 1
    assert out[0].source_text == seg.text


# ══════════════════════════════════════════════════════════════════════════════
# [test_translation_recovery.py]
# ══════════════════════════════════════════════════════════════════════════════

from unittest.mock import Mock

import pytest

from core.domain.models import AsrSegment
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
from core.infra.translation.openai_compat_adapter import OpenAICompatTranslator
from core.infra.translation.prompt_utils import TranslationResponseError, parse_json_translation_output
from core.service.translation_helper import translate_chunk_with_cache


def translate(translator, cache, **kwargs):
    return translate_chunk_with_cache(
        [AsrSegment(1, 0, 2, "We leave now.", language="en")], translator, cache,
        source_lang="en", target_lang="ko", model_cache_key="recovery",
        use_cache=True, context_before=["earlier context"], **kwargs,
    )


@pytest.mark.parametrize("bad", ["", "   ", None, {}, "(}), {", "♪♪♪"])
def test_invalid_response_retries_then_caches_actual_translation(tmp_path, bad):
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    tr = Mock()
    tr.translate_batch.side_effect = [[bad], ["지금 출발해요."]]
    assert translate(tr, cache)[0].translated_text == "지금 출발해요."
    assert translate(tr, cache)[0].translated_text == "지금 출발해요."
    assert tr.translate_batch.call_count == 2


def test_failed_response_does_not_publish_or_cache_and_later_run_recovers(tmp_path):
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    tr = Mock()
    tr.translate_batch.return_value = [""]
    emitted = []
    with pytest.raises(TranslationResponseError):
        translate(tr, cache, on_partial_translated=emitted.extend)
    assert cache.get_stats()["count"] == 0
    assert emitted == []
    assert tr.translate_batch.call_count == 3
    # The final retry removes timing/context constraints but retains the glossary.
    assert tr.translate_batch.call_args.kwargs["context_before"] == []
    tr.translate_batch.return_value = ["출발해요."]
    assert translate(tr, cache)[0].translated_text == "출발해요."


def test_partial_empty_callback_and_missing_tail_retry_only_failed_cues(tmp_path):
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    calls = []
    emitted = []

    class Translator:
        def translate_batch(self, texts, *, on_group_translated=None, **kwargs):
            calls.append(list(texts))
            if len(texts) == 3:
                on_group_translated([0, 1], ["첫째", ""])
                return ["첫째", ""]
            return ["다시 번역"]

    out = translate_chunk_with_cache(
        [AsrSegment(i, i, i + 1, f"cue {i}") for i in range(3)], Translator(), cache,
        source_lang="en", target_lang="ko", model_cache_key="partial", use_cache=True,
        context_before=[], on_partial_translated=emitted.extend,
    )
    assert calls == [["cue 0", "cue 1", "cue 2"], ["cue 1"], ["cue 2"]]
    assert [s.translated_text for s in out] == ["첫째", "다시 번역", "다시 번역"]
    assert [s.index for s in emitted] == [0, 1, 2]
    assert cache.get_stats()["count"] == 3


def test_cancel_during_recovery_cannot_emit_or_cache(tmp_path):
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    tr = Mock()
    cancelled = False

    def response(texts, **kwargs):
        nonlocal cancelled
        if tr.translate_batch.call_count == 2:
            cancelled = True
            return ["출발해요."]
        return [""]

    tr.translate_batch.side_effect = response
    assert translate(tr, cache, cancel_check=lambda: cancelled) == []
    assert cache.get_stats()["count"] == 0


def test_empty_refinement_keeps_valid_draft(tmp_path):
    tr = Mock()
    tr.translate_batch.return_value = ["출발해요."]
    tr.refine_batch.return_value = [None]
    assert translate(tr, SqliteTranslationCache(tmp_path / "c.db"), reflection_pass=True)[0].translated_text == "출발해요."


def test_previous_context_cache_with_source_fallback_is_not_reused(tmp_path):
    from core.infra.translation.prompt_utils import build_asr_line_hints
    from core.service.translation_helper import translation_batch_cache_keys
    cache = SqliteTranslationCache(tmp_path / "c.db")
    cue = AsrSegment(1, 0, 2, "We leave now.", language="en")
    key = translation_batch_cache_keys("recovery", [cue], context_before=["earlier context"],
                                       line_hints=build_asr_line_hints([cue]))[0]
    old_key = key.replace("validated-response-v9", "context-spoken-v8")
    cache.put(cue.text, cue.text, "en", "ko", old_key)
    tr = Mock()
    tr.translate_batch.return_value = ["출발해요."]
    assert translate(tr, cache)[0].translated_text == "출발해요."
    assert tr.translate_batch.call_count == 1


def test_valid_unchanged_brand_is_not_misidentified_as_failure(tmp_path):
    tr = Mock()
    tr.translate_batch.return_value = ["GPU"]
    output = translate_chunk_with_cache(
        [AsrSegment(1, 0, 1, "GPU")], tr, SqliteTranslationCache(tmp_path / "c.db"),
        source_lang="en", target_lang="ko", model_cache_key="brand", use_cache=True, context_before=[],
    )
    assert output[0].translated_text == "GPU"
    assert tr.translate_batch.call_count == 1


@pytest.mark.parametrize("model", ["unsloth/gemma-3-12b-it-GGUF", "bullerwins/translategemma-12b-it-GGUF"])
def test_local_adapter_empty_response_recovery_uses_real_single_request_path(tmp_path, monkeypatch, model):
    tr = LlamaCppTranslator(model_name=model)
    def chat(*args, response_format=None, **kwargs):
        if tr._chat_complete.call_count <= 2:
            return ""
        return '{"translations":["지금 출발해요."]}' if response_format else "1. 지금 출발해요."
    monkeypatch.setattr(tr, "_chat_complete", Mock(side_effect=chat))
    result = translate(tr, SqliteTranslationCache(tmp_path / "c.db"))
    assert result[0].translated_text == "지금 출발해요."
    assert tr._chat_complete.call_count == 3


def test_json_null_or_malformed_response_cannot_leak_as_subtitle(tmp_path, monkeypatch):
    tr = LlamaCppTranslator()
    raw = '{"translations":[{"id":1,"text":null}]}'
    assert parse_json_translation_output(raw, 1) is None
    monkeypatch.setattr(tr, "_chat_complete", Mock(return_value=raw))
    cache = SqliteTranslationCache(tmp_path / "c.db")
    with pytest.raises(TranslationResponseError):
        translate(tr, cache)
    assert cache.get_stats()["count"] == 0


def test_remote_json_empty_retries_single_line(tmp_path, monkeypatch):
    tr = OpenAICompatTranslator()
    monkeypatch.setattr(tr, "_call_llm", Mock(side_effect=['{"translations":[""]}', "", '{"translations":["지금 출발해요."]}']))
    assert translate(tr, SqliteTranslationCache(tmp_path / "c.db"))[0].translated_text == "지금 출발해요."


def test_output_truncation_retries_complete_utterance_with_more_tokens(tmp_path, monkeypatch):
    from core.infra.translation.llama_cpp_adapter import _TranslationOutputLimitError
    tr = LlamaCppTranslator()
    chat = Mock(side_effect=[_TranslationOutputLimitError("length"), '{"translations":["지금 출발해요."]}'])
    monkeypatch.setattr(tr, "_chat_complete", chat)
    assert translate(tr, SqliteTranslationCache(tmp_path / "c.db"))[0].translated_text == "지금 출발해요."
    first, second = chat.call_args_list
    assert first.args[0] == second.args[0]
    assert second.kwargs['max_tokens'] > first.kwargs['max_tokens']


@pytest.mark.parametrize("message", [None, {"content": None}, {"content": "   "}])
def test_null_chat_message_is_empty_and_triggers_recovery(monkeypatch, message):
    import httpx
    tr = LlamaCppTranslator()
    def handler(request):
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "prompt"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        return httpx.Response(200, json={"choices": [{"message": message}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        assert tr._chat_complete([], max_tokens=192) == ""


def test_allow_unresolved_fallback_skips_single_bad_cue_without_caching_or_aborting_batch(tmp_path):
    cache = SqliteTranslationCache(tmp_path / "c.db")
    calls = []
    emitted = []

    class Translator:
        def translate_batch(self, texts, *, on_group_translated=None, **kwargs):
            calls.append(list(texts))
            if len(texts) > 1:
                raise TranslationResponseError("batch interrupted at cue 6")
            if texts[0] == "bad cue 6":
                raise TranslationResponseError("empty single response")
            return [f"번역:{texts[0]}"]

    cues = [
        AsrSegment(5, 5.0, 6.0, "cue 5"),
        AsrSegment(6, 6.0, 7.0, "bad cue 6"),
        AsrSegment(7, 7.0, 8.0, "cue 7"),
    ]
    out = translate_chunk_with_cache(
        cues,
        Translator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="live-fallback",
        use_cache=True,
        context_before=["earlier"],
        on_partial_translated=emitted.extend,
        allow_unresolved_fallback=True,
    )
    assert [s.index for s in out] == [5, 6, 7]
    assert out[0].translated_text == "번역:cue 5"
    # 6번 대사는 원문 폴백을 유지하되 이후 7번 대사 번역을 중단하지 않음
    assert out[1].translated_text == "bad cue 6"
    assert out[2].translated_text == "번역:cue 7"
    assert [s.index for s in emitted] == [5, 6, 7]
    # 실패한 6번 폴백 원문은 번역 캐시에 오염 기록되지 않고 5·7번만 캐시됨
    assert cache.get_stats()["count"] == 2
    assert cache.get("bad cue 6", "en", "ko", out[1].translation_cache_key) is None


def test_live_session_translation_circuit_breaker_isolates_transient_chunk_failure(tmp_path):
    """단일 청크 번역 응답 실패는 원문 폴백으로 격리해 세션을 유지하고, 연속 3회 실패 시에만 중단한다."""
    from types import SimpleNamespace
    from core.domain.models import LivePlayerOptions, MediaInfo
    from core.service.live_player_service import LivePlayerSession

    class DummyExtractor:
        def probe_media(self, path):
            return MediaInfo(duration_sec=30.0)
        def extract_pcm_wav(self, *args, **kwargs):
            return None

    class DummyRegistry:
        def create(self, *args, **kwargs):
            return None

    session = LivePlayerSession(
        session_id="cb-test",
        options=LivePlayerOptions(
            video_path=tmp_path / "dummy.mp4",
            source_lang="en",
            target_lang="ko",
            media_duration_sec=30.0,
        ),
        settings=SimpleNamespace(
            resolve_path=lambda p: tmp_path / str(p),
            temp_dir="temp",
            db_path="sub.db",
            live_first_chunk_sec=8.0,
            live_min_chunk_sec=8.0,
            live_max_chunk_sec=16.0,
            live_lookahead_sec=180.0,
            live_backfill_enabled=False,
            live_speaker_diarization=False,
        ),
        audio_extractor=DummyExtractor(),
        asr_registry=DummyRegistry(),
        translator_registry=DummyRegistry(),
        cache_repo=SqliteTranslationCache(tmp_path / "c2.db"),
        state_repo=None,
    )
    segs = [AsrSegment(1, 0.0, 2.0, "Hello world", language="en")]
    # 첫 배치부터 실패하면 정상 에러로 중단되어야 함
    with pytest.raises(TranslationResponseError):
        session._recover_translation_batch_error(
            segs,
            TranslationResponseError("initial failure"),
            source_lang="en",
            target_lang="ko",
        )

    # 최소 1회 정상 번역 성공 이후에는 일시적 청크 오류(연속 2회까지)를 원문 폴백으로 격리함
    session._consecutive_translation_failures = 0
    session._has_successful_translation = True
    fb1 = session._recover_translation_batch_error(
        segs,
        TranslationResponseError("transient fail 1"),
        source_lang="en",
        target_lang="ko",
    )
    assert len(fb1) == 1
    assert fb1[0].tier == "fallback"
    assert fb1[0].translated_text == "Hello world"

    fb2 = session._recover_translation_batch_error(
        segs,
        TranslationResponseError("transient fail 2"),
        source_lang="en",
        target_lang="ko",
    )
    assert len(fb2) == 1 and fb2[0].tier == "fallback"

    with pytest.raises(TranslationResponseError):
        session._recover_translation_batch_error(
            segs,
            TranslationResponseError("persistent outage 3"),
            source_lang="en",
            target_lang="ko",
        )


# ══════════════════════════════════════════════════════════════════════════════
# [test_quality_gate_and_auto_glossary.py]
# ══════════════════════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════════════════════
# [test_metadata_and_clause_projection.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path

from core.domain.models import AsrSegment, PipelineOptions
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter
from core.infra.media.metadata_context import build_media_context_and_hotwords
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.clause_projection import (
    build_clause_merge_plan,
    project_merged_korean_pair,
)
from core.infra.translation.register_consistency import SpeakerRegisterTracker
from core.service.translation_helper import translate_chunk_with_cache


def test_build_media_context_and_hotwords_extracts_clean_domain_terms_and_drops_promo_noise() -> None:
    ctx, hotwords = build_media_context_and_hotwords(
        title="New Course! Complete Workflow: Iceland Highlands",
        description=(
            "Complete Workflow: Iceland Highlands takes you through my complete image processing workflow "
            "using Lightroom and Photoshop and also using the TK9 Photoshop plugin.\n"
            "Get the new course here: https://www.outdoorexposurephoto.com/video-tutorials/\n"
            "Use code iceland25 to get 25% off or subscribe on Patreon @photographer!"
        ),
        tags=["photography", "TKActions", "Photoshop", "luminosity masks", "workflow"],
        chapters=[
            {"start_sec": 0.0, "title": "Intro"},
            {"start_sec": 42.0, "title": "RapidMask Blending"},
        ],
    )
    assert "Lightroom" in ctx
    assert "Photoshop" in ctx
    assert "TK9" in ctx
    assert "https://" not in ctx
    assert "Patreon" not in ctx
    assert "RapidMask Blending" in ctx

    # hotwords 는 구두점/URL/불용어 없이 순수 도메인 키워드만 포함해야 함
    assert "TKActions" in hotwords
    assert "Photoshop" in hotwords
    assert "luminosity masks" in hotwords
    assert "https" not in hotwords
    assert "\"" not in hotwords and "'" not in hotwords

    opts = PipelineOptions(
        video_path=Path("dummy.mp4"),
        glossary="Tony Kuyper=토니 카이퍼\nTK9=TK9",
        asr_hotwords=hotwords,
    )
    built_hw = FasterWhisperAsrAdapter._build_asr_hotwords(opts)
    assert built_hw is not None
    assert "Tony Kuyper" in built_hw
    assert "TK9" in built_hw
    assert "TKActions" in built_hw


def test_clause_merge_plan_and_korean_syntactic_split_projection() -> None:
    segs = [
        AsrSegment(1, 0.0, 3.2, "And in this quick tip, I'm going to show you how the RapidMask 2 module makes it", language="en"),
        AsrSegment(2, 3.3, 6.1, "really easy to do a lot of basic exposure blends.", language="en"),
        AsrSegment(3, 7.2, 9.0, "This already ends here.", language="en"),
        AsrSegment(4, 9.2, 11.4, "Next sentence starts clean.", language="en"),
    ]
    hints = [{"sec": 3.2}, {"sec": 2.8}, {"sec": 1.8}, {"sec": 2.2}]

    plan = build_clause_merge_plan(
        segs,
        [0, 1, 2, 3],
        hints,
        source_lang="en",
        target_lang="ko",
    )
    assert len(plan) == 3
    assert plan[0].indices == (0, 1)
    assert "makes it really easy to do" in plan[0].source_text
    assert plan[1].indices == (2,)
    assert plan[2].indices == (3,)

    # 쉼표·연결어미 통사 경계 분할 검증
    part_a, part_b = project_merged_korean_pair(
        "그리고 이 퀵 팁에서는, 래피드 마스크 2 모듈이 기본 노출 블렌딩을 얼마나 쉽게 해주는지 보여줄게.",
        ratio_a=plan[0].split_ratio,
    )
    assert part_a
    assert part_b
    assert part_a + " " + part_b == (
        "그리고 이 퀵 팁에서는, 래피드 마스크 2 모듈이 기본 노출 블렌딩을 얼마나 쉽게 해주는지 보여줄게."
    )
    assert not part_a.endswith("을")  # 수식어/조사 한가운데 어색한 절단 회피


def test_translate_chunk_with_cache_merges_clauses_reflects_and_applies_media_context(tmp_path: Path) -> None:
    cache = SqliteTranslationCache(tmp_path / "clause_cache.db")
    segs = [
        AsrSegment(1, 0.0, 3.5, "Using a range of techniques, I guide you through my entire", language="en"),
        AsrSegment(2, 3.6, 6.8, "image developing process from start to finish.", language="en"),
    ]
    seen_calls: list[list[str]] = []

    class ClauseMockTranslator:
        def translate_batch(self, texts, **kwargs):
            seen_calls.append(list(texts))
            # 합본된 완전 문장을 받아 자연스러운 한국어로 반환
            return [
                "다양한 기법을 활용해서, 제 전체 이미지 개발 과정을 처음부터 끝까지 안내해 드릴게."
            ]

        def refine_batch(self, sources, drafts, **kwargs):
            assert len(sources) == 1
            return drafts

    ctx, _ = build_media_context_and_hotwords(
        title="New Course! Complete Workflow: Iceland Highlands",
        description="Complete image processing workflow using Lightroom and Photoshop with TK9.",
    )
    partials: list = []
    out = translate_chunk_with_cache(
        segs,
        ClauseMockTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="test-model",
        use_cache=True,
        context_before=[],
        reflection_pass=True,
        on_partial_translated=lambda batch: partials.extend(batch),
        register_tracker=SpeakerRegisterTracker(),
        video_title=ctx,
        merge_clause_pairs=True,
    )
    # 2개 미완결 큐가 1개 합본 문장으로 번역된 뒤 2개 시간 슬롯으로 재투영됨
    assert len(seen_calls) == 1
    assert len(seen_calls[0]) == 1
    assert len(out) == 2
    assert out[0].start_sec == 0.0 and out[1].start_sec == 3.6
    combined_ko = f"{out[0].translated_text} {out[1].translated_text}"
    assert "내 전체" in combined_ko
    assert "이미지 보정 과정" in combined_ko
    assert "안내해 줄게" in combined_ko
    assert len(partials) == 2


def test_clean_comma_clause_pairs_stay_independent_and_comma_connective_split() -> None:
    segs = [
        AsrSegment(1, 0.0, 2.0, "But it also works the other way,", language="en"),
        AsrSegment(2, 2.1, 5.2, "using a tighter composition when you need more breathing space.", language="en"),
    ]
    hints = [{"sec": 2.0}, {"sec": 3.1}]
    plan = build_clause_merge_plan(
        segs,
        [0, 1],
        hints,
        source_lang="en",
        target_lang="ko",
    )
    assert len(plan) == 2
    assert plan[0].indices == (0,)
    assert plan[1].indices == (1,)

    # 만약 합본 투영이 돌더라도 쉼표 직후 연결어미 1어절('사용하면')을 앞줄 끝에 끌고 가지 않아야 함
    part_a, part_b = project_merged_korean_pair(
        "근데 반대 방향으로도 되거든, 사용하면 숨 쉴 공간이 더 필요할 땐 더 타이트하게 구성하면 돼.",
        ratio_a=0.38,
    )
    assert part_a == "근데 반대 방향으로도 되거든,"
    assert part_b.startswith("사용하면")


def test_can_merge_clause_pair_blocks_sov_inverting_subordinate_and_list_pairs() -> None:
    from core.infra.translation.clause_projection import can_merge_clause_pair

    # 1) 뒷 큐가 부사절('when ...')로 시작하면 합본 시 한국어 어순 도치로 시간축이 뒤집히므로 분리 유지
    assert can_merge_clause_pair(
        AsrSegment(1, 1026.40, 1029.15, "So I want to know which of these models have some taste", language="en"),
        AsrSegment(2, 1029.20, 1033.88, "when nobody's telling it what to do or specifically steering the design.", language="en"),
    ) is False

    # 2) 긴 앞 큐가 열거 전치사('... neurotransmitters like')로 끝나고 뒷 큐가 열거구이면 분리 유지
    assert can_merge_clause_pair(
        AsrSegment(7, 17.18, 21.34, "There, it blocks transporter proteins that normally clean up neurotransmitters like", language="en"),
        AsrSegment(8, 21.34, 24.14, "dopamine, serotonin, and norepinephrine.", language="en"),
    ) is False

    # 3) 비종결 대명사/전치사 끝이 아닌 긴 앞 큐 + 긴 뒷 큐('... specialized' + 'clone in a few hours that costs $5') 분리 유지
    assert can_merge_clause_pair(
        AsrSegment(93, 232.09, 233.94, "when Claude could build you a highly specialized", language="en"),
        AsrSegment(94, 233.99, 236.08, "clone in a few hours that costs $5", language="en"),
    ) is False


# ══════════════════════════════════════════════════════════════════════════════
# [test_independent_review.py]
# ══════════════════════════════════════════════════════════════════════════════

import json

from core.infra.translation.independent_review import ReviewLine, review_lines, verified_repair
from core.infra.translation.terminology_ko import correct_korean_translation_calques


def test_review_rejects_invented_evidence_and_duplicate_ids():
    lines = [ReviewLine(str(i), "The client restarts the server.", "서버가 클라이언트를 재시작해요.", "en")
             for i in (1, 2, 3)]

    def complete(_system, prompt, **kwargs):
        assert [item["id"] for item in json.loads(prompt)] == [1, 2, 3]
        assert kwargs["temperature"] == 0.0
        correct = {"status": "suspect", "kind": "role", "source_quote": "The client", "target_quote": "서버가"}
        return json.dumps({"reviews": [dict(correct, id=1), dict(correct, id=2, source_quote="the user"),
                                       dict(correct, id=3), dict(correct, id=3)]})

    verdict = review_lines(lines, complete)
    assert [(row.status, row.kind) for row in verdict.values()] == [
        ("suspect", "role"), ("uncertain", "none"), ("unverified", "none"),
    ]
    assert lines[0].translation == "서버가 클라이언트를 재시작해요."
    assert review_lines(lines, lambda *_args, **_kwargs: "bad output")["1"].status == "unverified"


def test_explicit_clock_repair_does_not_change_other_words_or_guess_a_time():
    def repair(source, translation, lang="en"):
        return verified_repair(ReviewLine("case", source, translation, lang))

    assert repair("The desk closes at 4:30 p.m.", "창구는 오전 네 시 반에 문을 닫아요.") == (
        "창구는 오후 네 시 반에 문을 닫아요."
    )
    assert repair("It starts at 12 a.m.", "오후 12시에 시작해요.") == "오전 12시에 시작해요."
    assert repair("It starts at 9 a.m.", "저녁 9시에 시작해요.") == "오전 9시에 시작해요."
    assert repair("It starts at 9 a.m.", "내일 아침 9시에 시작해요.") is None
    assert repair("It starts at 9 a.m.", "9시에 시작해요.") is None
    assert repair("It starts at 9 a.m.", "저녁 8시에 시작해요.") is None
    assert repair("It starts at 9:30 a.m.", "저녁 9시에 시작해요.") is None
    assert repair("It starts at 9 a.m. and ends at 5 p.m.", "저녁 9시에 시작해요.") is None
    assert repair("It starts at 9.", "저녁 9시에 시작해요.") is None
    assert repair("It starts at 9 a.m. NZST.", "UTC 오후 9시에 시작해요.") is None
    assert repair("It starts at 9 a.m.", "현지 시간으로 오후 9시에 시작해요.") is None
    assert repair("明日は朝九時です。", "저녁 9시예요.", "ja") is None
    assert correct_korean_translation_calques("It starts at 9 a.m.", "저녁 9시에 시작해요.") == "오전 9시에 시작해요."
