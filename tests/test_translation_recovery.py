"""Unusable model responses must recover without contaminating subtitle caches."""
from __future__ import annotations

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
