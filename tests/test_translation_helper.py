"""Subtitle length recovery must preserve acoustic word boundaries."""

from core.domain.models import AsrSegment, AsrWord
from core.infra.subtitle.postprocessor import wrap_korean_subtitle
from core.service.translation_helper import translate_chunk_with_cache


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
