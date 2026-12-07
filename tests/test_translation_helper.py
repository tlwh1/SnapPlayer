"""Subtitle length recovery must preserve acoustic word boundaries."""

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


