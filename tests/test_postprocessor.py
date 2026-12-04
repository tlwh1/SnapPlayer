"""자막 후처리(환각 필터, 중복 제거, 타임스탬프 보정, 한국어 줄바꿈) 단위 테스트."""

from core.domain.models import AsrSegment, SubtitleSegment
from core.infra.subtitle.postprocessor import (
    filter_asr_segments,
    is_hallucinated_text,
    is_low_confidence_filler,
    postprocess_subtitle_segments,
    wrap_korean_subtitle,
)


def test_postprocess_preserves_audio_timing_for_long_translation() -> None:
    original = SubtitleSegment(
        index=1, start_sec=12.34, end_sec=20.89,
        source_text="source without word alignment",
        translated_text="아주 긴 번역이라도 음성 정렬 정보 없이 글자 수로 시간을 나누면 싱크가 어긋납니다. 원래 음성 구간은 그대로 유지해야 합니다.",
    )
    parts = postprocess_subtitle_segments([original])
    assert len(parts) == 1
    assert parts[0].start_sec == original.start_sec
    assert parts[0].end_sec == original.end_sec
    assert "".join(parts[0].translated_text.split()) == "".join(original.translated_text.split())


def test_hallucination_detection_blocks_common_whisper_loops() -> None:
    assert is_hallucinated_text("ご視聴ありがとうございました。") is True
    assert is_hallucinated_text("ご視聴ありがとうございました") is True
    assert is_hallucinated_text("ん視聴ありがとうございました") is True
    assert is_hallucinated_text("ああああああああ") is True
    assert is_hallucinated_text("はいはいはいはい") is True
    assert is_hallucinated_text("...") is True
    assert is_hallucinated_text("今日はいい天気ですね。") is False


def test_low_confidence_filler_drops_moans_but_keeps_confident_replies() -> None:
    # 신음/저신뢰 단음절은 제거
    assert is_low_confidence_filler("うん", avg_logprob=-0.65, no_speech_prob=0.1) is True
    assert is_low_confidence_filler("あっ...", avg_logprob=-0.20, no_speech_prob=0.60) is True
    # 고신뢰 맞장구나 일반 발화는 유지
    assert is_low_confidence_filler("はい", avg_logprob=-0.10, no_speech_prob=0.05) is False
    assert is_low_confidence_filler("港区以外知らないかな", avg_logprob=-0.80, no_speech_prob=0.50) is False

    filtered = filter_asr_segments(
        [
            AsrSegment(index=1, start_sec=1.0, end_sec=1.5, text="うん", avg_logprob=-0.65, no_speech_prob=0.2),
            AsrSegment(index=2, start_sec=2.0, end_sec=2.5, text="はい", avg_logprob=-0.10, no_speech_prob=0.05),
        ],
        enable_hallucination_filter=True,
    )
    assert [s.text for s in filtered] == ["はい"]


def test_filter_asr_segments_drops_consecutive_duplicates_and_reindexes() -> None:
    raw = [
        AsrSegment(index=1, start_sec=0.0, end_sec=1.5, text="こんにちは"),
        AsrSegment(index=2, start_sec=1.6, end_sec=3.0, text="ご視聴ありがとうございました"),
        AsrSegment(index=3, start_sec=3.1, end_sec=4.0, text="元気ですか"),
        AsrSegment(index=4, start_sec=4.1, end_sec=5.0, text="元気ですか"),
        AsrSegment(index=5, start_sec=5.1, end_sec=6.0, text="元気ですか"),
        AsrSegment(index=6, start_sec=5.12, end_sec=6.0, text="元気ですか"),
    ]
    filtered = filter_asr_segments(raw, enable_hallucination_filter=True)
    assert [s.text for s in filtered] == ["こんにちは", "元気ですか", "元気ですか", "元気ですか"]
    assert [s.start_sec for s in filtered] == [0.0, 3.1, 4.1, 5.1]
    assert [s.index for s in filtered] == [1, 2, 3, 4]


def test_wrap_korean_subtitle_balances_two_lines() -> None:
    long_line = "오늘 날씨가 정말 맑아서 공원에 산책하러 가고 싶네요"
    wrapped = wrap_korean_subtitle(long_line, max_line_chars=18)
    lines = wrapped.splitlines()
    assert len(lines) == 2
    assert all(len(line) <= 21 for line in lines)


def test_postprocess_fixes_overlapping_timestamps_and_min_duration() -> None:
    segments = [
        SubtitleSegment(index=1, start_sec=1.0, end_sec=4.0, source_text="a", translated_text="첫 번째 자막"),
        SubtitleSegment(index=2, start_sec=2.5, end_sec=2.7, source_text="b", translated_text="두 번째 자막"),
    ]
    out = postprocess_subtitle_segments(segments, min_duration_sec=0.7)
    assert out[0].end_sec <= out[1].start_sec
    assert out[1].end_sec - out[1].start_sec >= 0.69


def test_clean_colloquial_asr_text_and_english_filler_filtering() -> None:
    from core.infra.subtitle.postprocessor import clean_colloquial_asr_text

    assert clean_colloquial_asr_text("um, uh, We actually need this.") == "We actually need this."
    assert clean_colloquial_asr_text("I I I think it works") == "I think it works"
    assert clean_colloquial_asr_text("Um.") == "Um."

    assert is_low_confidence_filler("Um.", avg_logprob=-0.62, no_speech_prob=0.1) is True
    assert is_low_confidence_filler("Uh,", avg_logprob=-0.20, no_speech_prob=0.55) is True
    # Parakeet TDT 등 확률 미제공 모델에서도 0.75초 이하 단독 필러('Uh')는 자막 제외
    assert is_low_confidence_filler("Uh", duration_sec=0.0) is True
    assert is_low_confidence_filler("Um.", duration_sec=0.4) is True
    assert is_low_confidence_filler("Hello.", duration_sec=0.4) is False

    filtered = filter_asr_segments(
        [
            AsrSegment(index=1, start_sec=0.0, end_sec=0.4, text="Um...", avg_logprob=-0.62, no_speech_prob=0.3),
            AsrSegment(index=2, start_sec=0.5, end_sec=2.1, text="uh, Here is the the the main feature."),
        ],
        enable_hallucination_filter=True,
    )
    assert [s.text for s in filtered] == ["Here is the main feature."]


def test_sanitize_json_artifacts_arrows_and_youtube_cc_markers(tmp_path) -> None:
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.infra.subtitle.extractor import (
        parse_subtitle_text_to_asr_segments,
        parse_youtube_json3_to_asr_segments,
    )
    from core.infra.translation.prompt_utils import (
        parse_json_translation_output,
        sanitize_translated_subtitle_text,
    )
    from core.service.translation_helper import translate_chunk_with_cache, translation_batch_cache_keys
    from core.infra.translation.prompt_utils import build_asr_line_hints

    assert (
        sanitize_translated_subtitle_text(")), 전혀 신경 쓰던 곳은 아니었어. (}), {")
        == "전혀 신경 쓰던 곳은 아니었어."
    )
    assert sanitize_translated_subtitle_text("솔직히 페로 제도처럼이었지. (}), {") == "솔직히 페로 제도처럼이었지."
    assert sanitize_translated_subtitle_text(">> 근데 진짜 멋진 해안 절벽이 있네.") == "근데 진짜 멋진 해안 절벽이 있네."
    assert sanitize_translated_subtitle_text("아 ㅡㅡ 진짜 -- 그렇구나?.") == "아 진짜 그렇구나?"
    assert sanitize_translated_subtitle_text(">>") == ""

    raw_json = (
        '{"translations": ['
        '{"id": 1, "text": ")), 전혀 신경 쓰던 곳은 아니었어. (}), {"}, '
        '{"id": 2, "text": ">> 근데 진짜 멋져. ㅡㅡ"}'
        "]}"
    )
    assert parse_json_translation_output(raw_json, 2) == [
        "전혀 신경 쓰던 곳은 아니었어.",
        "근데 진짜 멋져.",
    ]

    vtt = (
        "WEBVTT\n\n"
        "00:01:05.000 --> 00:01:06.000\n"
        ">>\n\n"
        "00:01:07.840 --> 00:01:11.070\n"
        ">> But nevertheless, there is a really nice sea stack here,\n"
    )
    vtt_segs = parse_subtitle_text_to_asr_segments(vtt, language="en")
    assert [s.text for s in vtt_segs] == ["But nevertheless, there is a really nice sea stack here,"]

    json3_payload = (
        '{"events": ['
        '{"tStartMs": 1000, "dDurationMs": 500, "segs": [{"utf8": ">>"}]},'
        '{"tStartMs": 2000, "dDurationMs": 2000, "segs": [{"utf8": ">> Hello there!"}]}'
        "]}"
    )
    j3_segs = parse_youtube_json3_to_asr_segments(json3_payload, language="en")
    assert [s.text for s in j3_segs] == ["Hello there!"]

    # 이미 오염된 캐시 항목도 조회 즉시 정화되어 반환·재저장되어야 함
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    cues = [AsrSegment(index=1, start_sec=1.0, end_sec=2.0, text="for sure, but", language="en")]
    s_key = translation_batch_cache_keys("llm_local:demo", cues, context_before=[],
                                         line_hints=build_asr_line_hints(cues, target_lang="ko"))[0]
    cache.put("for sure, but", "그럼, 그런데. (}), {", "en", "ko", s_key)

    class _NeverCalledTranslator:
        def translate_batch(self, *args, **kwargs):
            raise AssertionError("should hit healed cache")

    out = translate_chunk_with_cache(
        cues,
        _NeverCalledTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="llm_local:demo",
        use_cache=True,
        context_before=[],
    )
    assert out[0].translated_text == "그럼, 그런데."
    assert cache.get("for sure, but", "en", "ko", s_key) == "그럼, 그런데."
