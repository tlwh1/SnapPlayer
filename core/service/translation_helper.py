"""문맥 및 SQLite 캐시를 공유하는 번역 청크 헬퍼."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import inspect
import json
import re
import threading
from typing import Any, Callable, Optional, Sequence

from config import AppSettings, resolve_system_output_lang
from core.logger import get_logger
from core.domain.interfaces import TranslationCacheRepositoryInterface, TranslatorInterface
from core.domain.models import AsrSegment, LivePlayerOptions, PipelineOptions, SubtitleSegment
from core.infra.asr.segment_coalescer import splits_english_quantity
from core.infra.asr.vad_segmenter import join_asr_words_text
from core.infra.subtitle.postprocessor import wrap_korean_subtitle
from core.infra.translation.clause_projection import (
    ClauseTranslationItem,
    build_clause_merge_plan,
    can_merge_clause_pair,
    is_split_english_quantity_pair,
    project_merged_text_pair,
)
from core.infra.translation.language_profiles import (
    has_target_script_bleed,
    infer_segment_source_lang,
    normalize_lang_code,
)
from core.infra.translation.quantity_check import has_quantity_mismatch
from core.infra.translation.quality_gate import (
    detect_condense_semantic_risks,
    detect_translation_quality_risks,
    select_best_translation_candidate,
)
from core.infra.translation.register_ja import SpeakerJapaneseStyleTracker
from core.infra.translation.script_bleed_ko import (
    has_foreign_script_bleed,
    sanitize_korean_mixed_script_bleed,
)
from core.infra.translation.short_utterance_bypass import lookup_short_utterance_translation
from core.infra.translation.terminology_ko import (
    correct_korean_translation_calques,
    extract_custom_glossary_keys,
    prefer_contextual_product_glossary,
    repair_contextual_asr_terms,
)
from core.infra.translation.domain_context import format_topic_context_block
from core.infra.translation.glossary_extractor import merge_glossary_text
from core.infra.translation.term_ledger import SessionTermLedger
from core.infra.translation.prompt_utils import (
    build_asr_line_hints,
    build_json_dubbing_condense_messages,
    build_korean_bleed_repair_messages,
    build_subtitle_json_schema,
    repair_asr_subword_splits,
    count_spoken_chars,
    find_dubbing_overbudget_items,
    glossary_digest,
    has_cross_line_translation_overlap,
    normalize_glossary,
    parse_json_translation_output,
    parse_numbered_output,
    resolve_llm_language_name,
    sanitize_translated_subtitle_text,
    clean_translation_response,
    TranslationResponseError,
)
from core.infra.translation.register_consistency import (
    SpeakerRegisterTracker,
    convert_korean_register,
    detect_korean_register,
    normalize_casual_address,
)
from core.infra.translation.scheduling import BACKGROUND, LIVE, WorkCancelled

logger = get_logger("substream.translation.recovery")


def translation_cache_identity(options: LivePlayerOptions | PipelineOptions, settings: AppSettings) -> str:
    remote = options.translator_backend == "openai_compat"
    model = options.translator_model or (settings.llm_model if remote else settings.default_local_llm_model)
    identity = f"{options.translator_backend}:{model}"
    if remote:
        endpoint = (options.llm_base_url or settings.llm_base_url).rstrip("/")
        identity += ":" + hashlib.sha256(endpoint.encode("utf-8")).hexdigest()
    g_digest = glossary_digest(getattr(options, "glossary", ""))
    if g_digest:
        identity += f"|g={g_digest}"
    if getattr(options, "reflection_pass", False):
        identity += "|reflect=1"
    pref_reg = str(getattr(options, "preferred_register", "auto") or "auto").strip().lower()
    if pref_reg in ("polite", "casual"):
        identity += f"|reg={pref_reg}"
    if getattr(options, "concise_dubbing", False):
        identity += "|dub=1"
    if getattr(options, "timing_fit", False):
        identity += "|tfit=1"
    return identity


def _supports_kwarg(fn: object, name: str) -> bool:
    try:
        sig = inspect.signature(fn)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD or p.name == name
        for p in sig.parameters.values()
    )


def translation_storage_key(model_cache_key: str) -> str:
    """번역 캐시 저장소에서 사용하는 정규화 스토리지 키를 생성합니다."""
    return f"{model_cache_key}|validated-response-v9"


def translation_batch_cache_keys(
    model_cache_key: str, segments: list[AsrSegment], *, context_before: list[str],
    line_hints: list[dict[str, Any]], glossary: str = "", max_line_chars: int = 22,
    reflection: bool = False, source_lang: str = "auto", target_lang: str = "ko",
    topic_context: str = "", context_after: Optional[list[str]] = None,
) -> list[str]:
    """Cache exact translation inputs, including neighbouring cues, pacing hints, topic, and matched lexicon entries."""
    payload: dict[str, Any] = {
        "context": context_before,
        "sources": [s.text for s in segments],
        "hints": line_hints,
        "glossary": normalize_glossary(glossary),
        "line_chars": max_line_chars,
        "reflection": reflection,
    }
    if topic_context:
        payload["topic"] = topic_context
    if context_after:
        payload["context_after"] = list(context_after)[:2]
    try:
        from core.service.lexicon_service import get_default_lexicon_service

        lex_svc = get_default_lexicon_service()
        if lex_svc is not None:
            _, lex_digest = lex_svc.extract_prompt_hints(
                [s.text for s in segments],
                source_lang=source_lang,
                target_lang=target_lang,
            )
            if lex_digest:
                payload["lexicon"] = lex_digest
    except Exception:
        pass
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":")).encode("utf-8")).hexdigest()
    return [f"{translation_storage_key(model_cache_key)}|ctx={digest}|cue={i}"
            for i in range(len(segments))]


_PURE_STAGE_CUE_RE = re.compile(r"^\[([A-Za-z가-힣0-9_\-\s]{1,24})\]$")
_HANGUL_CHAR_RE = re.compile(r"[\uac00-\ud7af]")
_KANA_CHAR_RE = re.compile(r"[\u3040-\u30ff]")
_HANZI_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CJK_ANY_CHAR_RE = re.compile(r"[\uac00-\ud7af\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN_CHAR_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]")
_LATIN_WORD_3PLUS_RE = re.compile(r"\b[A-Za-z]{3,}(?:['’][A-Za-z]+)?\b")
_DIGIT_PUNCT_ONLY_RE = re.compile(r"^[\s0-9.,?!'\"“”‘’…·—–~:;()\[\]{}/\\|<>%+-]+$")
_UNFIXED_SOURCE_LANGS: frozenset[str] = frozenset(
    {"", "auto", "mixed", "und", "unknown", "none", "null", "mul", "zxx"}
)
_PURE_STAGE_CUE_KO: dict[str, str] = {
    "music": "[음악]",
    "applause": "[박수]",
    "laughter": "[웃음]",
    "laugh": "[웃음]",
    "cheering": "[환호]",
    "cheer": "[환호]",
    "singing": "[노래]",
    "silence": "[무음]",
    "sound": "[효과음]",
    "sfx": "[효과음]",
    "음악": "[음악]",
    "박수": "[박수]",
    "웃음": "[웃음]",
    "환호": "[환호]",
    "노래": "[노래]",
}
_PURE_STAGE_CUE_EN: dict[str, str] = {
    "음악": "[Music]",
    "박수": "[Applause]",
    "웃음": "[Laughter]",
    "환호": "[Cheering]",
    "노래": "[Singing]",
    "무음": "[Silence]",
    "효과음": "[Sound Effect]",
    "music": "[Music]",
    "applause": "[Applause]",
    "laughter": "[Laughter]",
    "cheering": "[Cheering]",
    "singing": "[Singing]",
    "silence": "[Silence]",
    "sound": "[Sound Effect]",
    "sfx": "[SFX]",
}


def resolve_effective_target_lang(
    source_lang: Optional[str],
    configured_target_lang: Optional[str] = "auto",
    korean_target_lang: Optional[str] = "ko",
) -> str:
    """원어(또는 감지 언어) 및 시스템 자동 설정('auto')을 반영한 최종 목표 언어를 결정합니다."""
    src_base = (source_lang or "").split("-")[0].strip().lower()
    raw_tgt = (configured_target_lang or "auto").strip().lower()
    cfg_tgt = resolve_system_output_lang() if raw_tgt in ("", "auto", "system") else raw_tgt
    ko_tgt = (korean_target_lang or "ko").strip().lower() or "ko"
    if src_base == "ko":
        if cfg_tgt.split("-")[0] != "ko":
            return cfg_tgt
        return ko_tgt
    return cfg_tgt


def _resolve_segment_source_lang(seg: Any, chunk_source_lang: Optional[str]) -> str:
    """세그먼트 메타 언어와 스크립트를 결합해 유효 원어 코드를 반환합니다."""
    raw_chunk = str(chunk_source_lang or "").strip().lower()
    fallback = "mixed" if raw_chunk in _UNFIXED_SOURCE_LANGS else normalize_lang_code(raw_chunk, default="en")
    return infer_segment_source_lang(
        getattr(seg, "text", getattr(seg, "source_text", "")),
        segment_lang=getattr(seg, "language", None),
        chunk_source_lang=chunk_source_lang,
        default=fallback,
    )


def _is_segment_same_language_passthrough(
    seg: Any,
    eff_src_lang: Optional[str],
    target_lang: Optional[str],
) -> bool:
    """단일 세그먼트가 이미 목표 언어여서 LLM 번역을 생략할 수 있는지 안전하게 판정합니다."""
    src_base = normalize_lang_code(eff_src_lang, default="")
    tgt_base = normalize_lang_code(target_lang, default="")
    if not src_base or src_base in _UNFIXED_SOURCE_LANGS or not tgt_base or src_base != tgt_base:
        return False
    text = str(getattr(seg, "text", getattr(seg, "source_text", "")) or "").strip()
    if not text:
        return True
    if _PURE_STAGE_CUE_RE.match(text) or _DIGIT_PUNCT_ONLY_RE.match(text):
        return True
    if tgt_base == "ko":
        if _KANA_CHAR_RE.search(text) or _HANZI_CHAR_RE.search(text):
            return False
        if not _HANGUL_CHAR_RE.search(text):
            return False
        # 한 문장 안에 영어 절(4단어 이상 + 한글보다 라틴 문자 우세)이 길게 섞인 경우 번역 대상 유지
        lat_words = _LATIN_WORD_3PLUS_RE.findall(text)
        if len(lat_words) >= 4:
            lat_chars = sum(len(w) for w in lat_words)
            ko_chars = len(_HANGUL_CHAR_RE.findall(text))
            if lat_chars > ko_chars:
                return False
        return True
    if tgt_base == "ja":
        return bool(_KANA_CHAR_RE.search(text)) and not _HANGUL_CHAR_RE.search(text)
    if tgt_base == "zh":
        return bool(_HANZI_CHAR_RE.search(text)) and not _HANGUL_CHAR_RE.search(text) and not _KANA_CHAR_RE.search(text)
    if tgt_base in ("en", "es", "fr", "de", "it", "pt"):
        if _CJK_ANY_CHAR_RE.search(text):
            return False
        return bool(_LATIN_CHAR_RE.search(text))
    return True


def is_same_language_passthrough(
    source_lang: Optional[str],
    target_lang: Optional[str],
    segments: Optional[list[AsrSegment]] = None,
) -> bool:
    """원본 언어와 목표 언어가 동일해 LLM 번역을 생략할 수 있는지 안전하게 판정합니다."""
    src_base = normalize_lang_code(source_lang, default="")
    tgt_base = normalize_lang_code(target_lang, default="")
    if not tgt_base:
        return False
    if src_base in ("auto", "mixed"):
        if not segments:
            return False
        non_empty_segs = [
            seg for seg in segments
            if str(getattr(seg, "text", getattr(seg, "source_text", "")) or "").strip()
        ]
        if not non_empty_segs:
            return True
        return all(
            _is_segment_same_language_passthrough(seg, _resolve_segment_source_lang(seg, source_lang), tgt_base)
            for seg in non_empty_segs
        )
    if not src_base or src_base != tgt_base:
        return False
    if segments and src_base == "ko":
        texts = [str(getattr(seg, "text", getattr(seg, "source_text", "")) or "").strip() for seg in segments]
        non_empty = [t for t in texts if t]
        if not non_empty:
            return True
        # 일본어 가나가 섞여 있으면 오감지(ko)로 간주해 번역 생략을 막습니다.
        if any(_KANA_CHAR_RE.search(t) for t in non_empty):
            return False
        # 실제 한글 음절이 있거나 무대 지시 태그([music] 등)만 있을 때만 안전 패스스루
        if any(_HANGUL_CHAR_RE.search(t) for t in non_empty):
            return True
        if all(_PURE_STAGE_CUE_RE.match(t) for t in non_empty):
            return True
        return False
    return True


def _translate_pure_stage_cue(text: str, target_lang: str) -> Optional[str]:
    """단독 무대/음향 지시 태그([music], [음악] 등)는 괄호를 유지해 자막 표기·TTS 무음 스킵을 보장합니다."""
    matched = _PURE_STAGE_CUE_RE.match((text or "").strip())
    if not matched:
        return None
    inner = matched.group(1).strip().lower()
    tgt_low = (target_lang or "").strip().lower()
    if tgt_low.startswith("ko") and inner in _PURE_STAGE_CUE_KO:
        return _PURE_STAGE_CUE_KO[inner]
    if tgt_low.startswith("en") and inner in _PURE_STAGE_CUE_EN:
        return _PURE_STAGE_CUE_EN[inner]
    return f"[{matched.group(1).strip()}]"


def _call_translate_batch(
    translator: TranslatorInterface,
    texts: list[str],
    *,
    source_lang: str,
    target_lang: str,
    context_before: list[str],
    glossary: str,
    context_after: Optional[list[str]] = None,
    topic_context: Optional[str] = None,
    line_hints: Optional[list[dict[str, Any]]] = None,
    on_group_translated: Optional[Callable[[list[int], list[str]], None]] = None,
    temperature: Optional[float] = None,
    work_priority: int = LIVE,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> list[str]:
    kwargs: dict[str, object] = {
        "source_lang": source_lang,
        "target_lang": target_lang,
        "context_before": context_before,
    }
    if context_after and _supports_kwarg(translator.translate_batch, "context_after"):
        kwargs["context_after"] = list(context_after)[:2]
    if glossary and _supports_kwarg(translator.translate_batch, "glossary"):
        kwargs["glossary"] = glossary
    if topic_context and _supports_kwarg(translator.translate_batch, "topic_context"):
        kwargs["topic_context"] = topic_context
    if line_hints and _supports_kwarg(translator.translate_batch, "line_hints"):
        kwargs["line_hints"] = line_hints
    if on_group_translated is not None and _supports_kwarg(translator.translate_batch, "on_group_translated"):
        kwargs["on_group_translated"] = on_group_translated
    if temperature is not None and _supports_kwarg(translator.translate_batch, "temperature"):
        kwargs["temperature"] = temperature
    if _supports_kwarg(translator.translate_batch, "work_priority"):
        kwargs["work_priority"] = work_priority
    if _supports_kwarg(translator.translate_batch, "cancel_check"):
        kwargs["cancel_check"] = cancel_check
    return translator.translate_batch(texts, **kwargs)  # type: ignore[arg-type]


def repair_korean_bleed_candidate(
    translator: TranslatorInterface,
    source_text: str,
    corrupted_text: str,
    *,
    target_lang: str = "ko",
    glossary: str = "",
    work_priority: int = LIVE,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Optional[str]:
    """외국 문자 혼입이 남은 한국어 번역문을 원문 기준으로 교정합니다."""
    if cancel_check is not None and cancel_check():
        return None
    sanitized = sanitize_korean_mixed_script_bleed(corrupted_text, target_lang=target_lang)
    if sanitized and not has_foreign_script_bleed(sanitized, target_lang=target_lang):
        return sanitized
    chat_fn = getattr(translator, "complete_chat", None)
    if not callable(chat_fn):
        return None
    sys_msg, user_msg = build_korean_bleed_repair_messages(
        source_text,
        sanitized or corrupted_text,
        glossary=glossary,
    )
    kwargs: dict[str, object] = {
        "max_tokens": max(160, len(corrupted_text) * 2 + 64),
    }
    if _supports_kwarg(chat_fn, "response_format"):
        kwargs["response_format"] = build_subtitle_json_schema(1, target_lang=target_lang)
    if _supports_kwarg(chat_fn, "temperature"):
        kwargs["temperature"] = 0.35
    if _supports_kwarg(chat_fn, "work_priority"):
        kwargs["work_priority"] = work_priority
    if _supports_kwarg(chat_fn, "cancel_check"):
        kwargs["cancel_check"] = cancel_check
    try:
        raw = chat_fn(sys_msg, user_msg, **kwargs)  # type: ignore[arg-type]
    except WorkCancelled:
        raise
    except Exception:
        return None
    raw_str = str(raw or "").strip()
    if not raw_str:
        return None
    parsed = parse_json_translation_output(raw_str, 1)
    candidate = parsed[0] if parsed and len(parsed) == 1 else raw_str
    cleaned = clean_translation_response(candidate)
    if not cleaned:
        return None
    repaired = sanitize_korean_mixed_script_bleed(
        sanitize_translated_subtitle_text(cleaned) or cleaned,
        target_lang=target_lang,
    )
    return repaired or None


def _accept_condensed_translation(draft: str, candidate: str, *, target_lang: str) -> Optional[str]:
    """축약 리라이트 결과가 실제로 발화 음절 수를 줄였고 손상되지 않았는지 검증합니다."""
    cleaned = clean_translation_response(candidate)
    if not cleaned:
        return None
    orig_spoken = count_spoken_chars(draft, target_lang)
    new_spoken = count_spoken_chars(cleaned, target_lang)
    if new_spoken < 2 or new_spoken >= orig_spoken:
        return None
    # 지나친 정보 소실(원래 문장의 30% 미만으로 과도 절단) 방지
    if orig_spoken >= 12 and new_spoken < max(4, int(orig_spoken * 0.30)):
        return None
    return cleaned


def _condense_overbudget_translations(
    segments: list[AsrSegment],
    translated_texts: list[str],
    line_hints: list[dict[str, Any]],
    translator: TranslatorInterface,
    *,
    source_lang: str,
    target_lang: str,
    glossary: str,
    cancel_check: Optional[Callable[[], bool]] = None,
    tolerance_ratio: float = 1.25,
    min_excess_chars: int = 3,
    use_slot_gap: bool = False,
) -> list[str]:
    """발화 시간 예산을 초과한 대사만 선택적으로 압축 리라이트합니다."""
    if not segments or len(segments) != len(translated_texts):
        return list(translated_texts)
    if cancel_check is not None and cancel_check():
        return list(translated_texts)

    over_items = find_dubbing_overbudget_items(
        segments,
        translated_texts,
        line_hints=line_hints,
        target_lang=target_lang,
        tolerance_ratio=tolerance_ratio,
        min_excess_chars=min_excess_chars,
        use_slot_gap=use_slot_gap,
    )
    if not over_items:
        return list(translated_texts)

    rewritten: Optional[list[str]] = None
    condense_fn = getattr(translator, "condense_for_dubbing_batch", None)
    if callable(condense_fn):
        try:
            kwargs: dict[str, object] = {
                "source_lang": source_lang,
                "target_lang": target_lang,
            }
            if glossary and _supports_kwarg(condense_fn, "glossary"):
                kwargs["glossary"] = glossary
            rewritten = condense_fn(over_items, **kwargs)
        except WorkCancelled:
            raise
        except Exception as exc:
            logger.warning("더빙 길이 축약 리라이트 실패(원 번역 유지): %s", exc)
            rewritten = None
    elif callable(getattr(translator, "complete_chat", None)):
        try:
            msgs = build_json_dubbing_condense_messages(
                over_items,
                src_name=resolve_llm_language_name(source_lang, default="Japanese"),
                tgt_name=resolve_llm_language_name(target_lang, default="Korean"),
                glossary=glossary,
            )
            raw = translator.complete_chat(
                msgs[0]["content"],
                msgs[1]["content"],
                max_tokens=min(1024, max(192, len(over_items) * 80 + 96)),
            )
            rewritten = parse_json_translation_output(raw, len(over_items)) or parse_numbered_output(
                raw, len(over_items)
            )
        except WorkCancelled:
            raise
        except Exception as exc:
            logger.warning("범용 LLM 더빙 길이 축약 실패(원 번역 유지): %s", exc)
            rewritten = None

    if not isinstance(rewritten, list) or len(rewritten) != len(over_items):
        return list(translated_texts)

    result = list(translated_texts)
    for item, candidate in zip(over_items, rewritten):
        idx = int(item["index"])
        accepted = _accept_condensed_translation(result[idx], str(candidate or ""), target_lang=target_lang)
        if accepted is not None and not has_quantity_mismatch(str(item["src"]), accepted, source_lang, target_lang):
            result[idx] = accepted
    return result


_CLOSED_LOOP_BLOCKING_RISKS = frozenset(
    {
        "source_copy",
        "untranslated_cjk",
        "untranslated_english",
        "truncated_meaning",
        "overexpanded_text",
        "missing_negation",
        "quantity_mismatch",
        "register_mismatch",
        "qualifier_omission",
        "negation_omission_condense",
        "sentence_type_mismatch",
    }
)

_CLOSED_LOOP_REGISTER_ALIASES = {
    "casual": "casual",
    "banmal": "casual",
    "반말": "casual",
    "polite": "polite",
    "yo": "polite",
    "해요": "polite",
    "해요체": "polite",
    "존댓말": "polite",
}

_KO_DUBBING_SHORT_PHRASES = (
    ("수학적인 부분으로 들어가기", "수학에 들어가기"),
    ("이런 방식으로 하면", "이렇게 하면"),
    ("그런 방식으로 하면", "그렇게 하면"),
    ("같은 방법을 사용해서", "같은 방법으로"),
    ("시험해 보려고", "시험하려고"),
    ("테스트를 해 보려고", "테스트하려고"),
    ("결정을 내리", "결정하"),
    ("작업을 진행하는", "작업하는"),
    ("세계에서 가장 ", "제일 "),
    ("예를 들면 ", "예로 "),
    ("그렇게 해야 해요", "그래야 해요"),
)
_KO_DUBBING_SUFFIX_PHRASES = (
    (re.compile(r"오신\s+걸\s+환영(?:해요|합니다)"), "어서 오세요"),
    (re.compile(r"하기\s+시작하는\s+거예요"), "하기 시작해요"),
    (re.compile(r"되게\s+되는\s+거예요"), "돼요"),
    (re.compile(r"게\s+되는\s+거예요"), "게 돼요"),
    (re.compile(r"하는\s+거예요"), "해요"),
    (re.compile(r"하는\s+셈이에요"), "해요"),
    (re.compile(r"주는\s+셈이에요"), "줘요"),
)
_KO_DUBBING_PRONOUN_CONTRACTIONS = (
    (re.compile(r"(?<![가-힣A-Za-z0-9])저는\s+"), "전 "),
    (re.compile(r"(?<![가-힣A-Za-z0-9])우리는\s+"), "우린 "),
    (re.compile(r"(?<![가-힣A-Za-z0-9])나는\s+"), "난 "),
)
_KO_DUBBING_LIGHT_VERB = re.compile(
    r"(?<![가-힣A-Za-z0-9])(검사|검증|결정|공부|기억|비교|생각|설명|선택|시작|시험|연구|이야기|확인)"
    r"[을를]\s+하(?=는|다|기|고|면|며|려|지|게|니|듯|자|시|세요)"
)


def _shorten_korean_spoken_phrases(text: str, glossary: str) -> str:
    candidate = _KO_DUBBING_LIGHT_VERB.sub(r"\1하", text)
    # Keep user-specified wording, including terminology that overlaps with a phrase.
    for original, shorter in _KO_DUBBING_SHORT_PHRASES:
        pattern = rf"(?<![가-힣A-Za-z0-9]){re.escape(original)}"
        candidate = re.sub(pattern, shorter, candidate)
    for pat, rep in _KO_DUBBING_SUFFIX_PHRASES:
        candidate = pat.sub(rep, candidate)
    for pat, rep in _KO_DUBBING_PRONOUN_CONTRACTIONS:
        candidate = pat.sub(rep, candidate)
    candidate = re.sub(r"\s+", " ", candidate).strip()
    original_folded, candidate_folded = text.casefold(), candidate.casefold()
    for entry in glossary.splitlines():
        _, _, term = entry.partition("=")
        term = term.strip().casefold()
        if term and term in original_folded and term not in candidate_folded:
            return text
    return candidate


def condense_dubbing_candidate(
    *,
    source_text: str,
    current_text: str,
    slot_budget_sec: float,
    raw_duration_sec: float,
    translator: Optional[TranslatorInterface],
    source_lang: str = "en",
    target_lang: str = "ko",
    glossary: str = "",
    expected_register: Optional[str] = None,
    min_required_speed: float = 1.35,
    margin_sec: Optional[float] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    duration_predictor: Optional[Callable[[str], float | None]] = None,
) -> dict[str, Any]:
    """실제 TTS 원시 길이가 배정 슬롯 대비 과도할 때 1회 간결화 대안을 생성하고 수치·의미·어조를 검증합니다."""
    src = str(source_text or "").strip()
    cur = str(current_text or "").strip()
    if not src or not cur or slot_budget_sec <= 0.0 or raw_duration_sec <= 0.0:
        return {"accepted": False, "dub_text": cur, "reason": "invalid_input", "risks": []}
    if cancel_check is not None and cancel_check():
        return {"accepted": False, "dub_text": cur, "reason": "deadline", "risks": []}

    req_speed = float(raw_duration_sec) / float(slot_budget_sec)
    if req_speed < float(min_required_speed):
        return {"accepted": False, "dub_text": cur, "reason": "within_budget", "risks": []}

    cur_spoken = count_spoken_chars(cur, target_lang)
    if cur_spoken < 4:
        return {"accepted": False, "dub_text": cur, "reason": "already_short", "risks": []}

    goal_factor = 1.06 if req_speed >= 1.35 else 1.15
    target_ratio = min(0.82, max(0.45, (float(slot_budget_sec) * goal_factor) / float(raw_duration_sec)))
    target_chars = max(4, min(cur_spoken - 1, int(round(cur_spoken * target_ratio))))
    norm_expected_reg = _CLOSED_LOOP_REGISTER_ALIASES.get(
        str(expected_register or "").strip().lower(),
        expected_register,
    )
    norm_glossary = normalize_glossary(glossary)

    def assess(raw: str, reason: str) -> dict[str, Any]:
        return _assess_dubbing_candidate(
            src, cur, raw,
            source_lang=source_lang, target_lang=target_lang, expected_register=norm_expected_reg,
            glossary=norm_glossary, reason=reason,
        )

    def improves_duration(outcome: dict[str, Any]) -> bool:
        if duration_predictor is None:
            return True
        if cancel_check is not None and cancel_check():
            return False
        estimated = duration_predictor(outcome["dub_text"])
        if estimated is None:
            return False
        gain = raw_duration_sec - estimated
        return gain >= 0.18 and (
            estimated <= slot_budget_sec * min_required_speed or gain >= raw_duration_sec * 0.15
        )

    if duration_predictor is not None and target_lang.lower().split("-")[0] == "ko":
        rewrite = _shorten_korean_spoken_phrases(cur, norm_glossary)
        if rewrite != cur:
            outcome = assess(rewrite, "condensed_spoken_phrases")
            if outcome["accepted"] and improves_duration(outcome):
                return outcome

    # Reserve the uncertainty margin for the more expensive model call.
    eff_margin = 0.15 if margin_sec is None else max(0.0, float(margin_sec))
    if duration_predictor is not None and raw_duration_sec < slot_budget_sec * min_required_speed + eff_margin:
        return {"accepted": False, "dub_text": cur, "reason": "within_budget", "risks": []}
    if translator is None:
        return {"accepted": False, "dub_text": cur, "reason": "translator_unavailable", "risks": []}
    if cancel_check is not None and cancel_check():
        return {"accepted": False, "dub_text": cur, "reason": "deadline", "risks": []}

    item: dict[str, Any] = {
        "index": 0,
        "src": src,
        "draft": cur,
        "budget": target_chars,
        "sec": round(float(slot_budget_sec), 2),
        "spoken_len": cur_spoken,
        "register": norm_expected_reg,
    }
    raw_candidate: Optional[str] = None
    condense_fn = getattr(translator, "condense_for_dubbing_batch", None)
    if callable(condense_fn):
        try:
            kwargs: dict[str, object] = {
                "source_lang": source_lang,
                "target_lang": target_lang,
            }
            if norm_glossary and _supports_kwarg(condense_fn, "glossary"):
                kwargs["glossary"] = norm_glossary
            if cancel_check is not None:
                if _supports_kwarg(condense_fn, "cancel_check"):
                    kwargs["cancel_check"] = cancel_check
                if _supports_kwarg(condense_fn, "work_priority"):
                    kwargs["work_priority"] = BACKGROUND
            out = condense_fn([item], **kwargs)
            if isinstance(out, list) and len(out) == 1:
                raw_candidate = str(out[0] or "")
        except WorkCancelled:
            return {"accepted": False, "dub_text": cur, "reason": "deadline", "risks": []}
        except Exception as exc:
            logger.debug("폐루프 더빙 축약 호출 실패: %s", exc)
            raw_candidate = None
    elif callable(getattr(translator, "complete_chat", None)):
        try:
            msgs = build_json_dubbing_condense_messages(
                [item],
                src_name=resolve_llm_language_name(source_lang, default="English"),
                tgt_name=resolve_llm_language_name(target_lang, default="Korean"),
                glossary=norm_glossary,
            )
            raw = translator.complete_chat(
                msgs[0]["content"],
                msgs[1]["content"],
                max_tokens=192,
            )
            parsed = parse_json_translation_output(raw, 1) or parse_numbered_output(raw, 1)
            if isinstance(parsed, list) and len(parsed) == 1:
                raw_candidate = str(parsed[0] or "")
        except Exception as exc:
            logger.debug("폐루프 범용 LLM 축약 호출 실패: %s", exc)
            raw_candidate = None

    if not raw_candidate:
        return {"accepted": False, "dub_text": cur, "reason": "empty_candidate", "risks": []}
    if target_lang.lower().split("-")[0] == "ko":
        polished_cand = _shorten_korean_spoken_phrases(raw_candidate, norm_glossary)
        if polished_cand and polished_cand != raw_candidate:
            polished_outcome = assess(polished_cand, "condensed")
            if polished_outcome["accepted"] and improves_duration(polished_outcome):
                return polished_outcome
    outcome = assess(raw_candidate, "condensed")
    if outcome["accepted"] and not improves_duration(outcome):
        return {"accepted": False, "dub_text": cur, "reason": "insufficient_predicted_gain", "risks": []}
    return outcome


def _segment_effective_slot_cap(seg: SubtitleSegment, next_seg: Optional[SubtitleSegment]) -> float:
    slot_dur = max(0.25, float(seg.end_sec) - float(seg.start_sec))
    if next_seg is None:
        return round(slot_dur + 0.75, 3)
    gap = max(0.0, float(next_seg.start_sec) - float(seg.end_sec))
    borrow = min(0.80, max(0.0, gap * 0.72 - 0.06))
    return round(max(0.45, slot_dur + borrow), 3)


def enrich_segments_with_dub_text(
    segments: list[SubtitleSegment],
    *,
    translator: Optional[TranslatorInterface],
    duration_predictor: Callable[[str], float | None],
    source_lang: str = "en",
    target_lang: str = "ko",
    glossary: str = "",
    register_tracker: Optional[SpeakerRegisterTracker] = None,
    min_required_speed: float = 1.22,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> tuple[list[SubtitleSegment], list[int]]:
    """화면 자막(`translated_text`)은 보존한 채 슬롯 초과 구간의 더빙 전용 대사(`dub_text`)만 선제 생성합니다."""
    if not segments or not (target_lang or "").strip().lower().startswith("ko"):
        return segments, []

    updated = list(segments)
    changed_positions: list[int] = []
    norm_glossary = normalize_glossary(glossary)
    for pos, seg in enumerate(segments):
        if cancel_check is not None and cancel_check():
            break
        if getattr(seg, "dub_text", "") or not str(seg.translated_text or "").strip():
            continue
        flat_trn = re.sub(r"\s*\n\s*", " ", seg.translated_text).strip()
        if not flat_trn:
            continue
        nxt = segments[pos + 1] if pos + 1 < len(segments) else None
        slot_cap = _segment_effective_slot_cap(seg, nxt)
        if slot_cap < 0.45:
            continue
        pred_raw = duration_predictor(flat_trn)
        if pred_raw is None or pred_raw <= 0.0:
            continue
        if (pred_raw / slot_cap) < float(min_required_speed):
            continue

        expected_reg = None
        if register_tracker is not None:
            expected_reg = register_tracker.get_register_hint(getattr(seg, "speaker", ""))
        if expected_reg is None and (target_lang or "").strip().lower().startswith("ko"):
            expected_reg = detect_korean_register(flat_trn)
        outcome = condense_dubbing_candidate(
            source_text=seg.source_text,
            current_text=flat_trn,
            slot_budget_sec=slot_cap,
            raw_duration_sec=pred_raw,
            translator=translator,
            source_lang=source_lang,
            target_lang=target_lang,
            glossary=norm_glossary,
            expected_register=expected_reg,
            min_required_speed=float(min_required_speed),
            margin_sec=0.0,
            cancel_check=cancel_check,
            duration_predictor=duration_predictor,
        )
        dub_cand = str(outcome.get("dub_text") or "").strip()
        if outcome.get("accepted") and dub_cand and dub_cand != flat_trn:
            updated[pos] = replace(seg, dub_text=dub_cand, dub_text_auto=True)
            changed_positions.append(pos)
    return updated, changed_positions


def _ends_with_hapsyo(text: str) -> bool:
    """한국어 문장이 합쇼체 종결(`-ㅂ니다`/`-습니다`/`-ㅂ니까`/`-습니까`)인지 판별합니다."""
    clean = re.sub(r"[.?!…\"'”’)\]\s]+$", "", str(text or ""))
    if len(clean) < 3 or clean[-2:] not in {"니다", "니까"}:
        return False
    prev_ch = clean[-3]
    if prev_ch == "습":
        return True
    code = ord(prev_ch) - 0xAC00
    return 0 <= code <= 11171 and (code % 28) == 17


def _assess_dubbing_candidate(
    src: str, cur: str, raw_candidate: str, *, source_lang: str, target_lang: str,
    expected_register: Optional[str], glossary: str, reason: str,
) -> dict[str, Any]:
    if expected_register == "casual" and (target_lang or "ko").lower().startswith("ko"):
        raw_candidate = normalize_casual_address(raw_candidate, source_text=src, source_lang=source_lang)
    elif (
        expected_register == "polite"
        and (target_lang or "ko").lower().startswith("ko")
        and not _ends_with_hapsyo(cur)
        and _ends_with_hapsyo(raw_candidate)
    ):
        # 해요체 원 번역을 더빙 축약 시 딱딱한 합쇼체(-ㅂ니다/-습니다)로 어조 이탈시키지 않도록 차단
        return {
            "accepted": False,
            "dub_text": cur,
            "reason": "formal_register_shift",
            "risks": ["register_mismatch"],
        }
    accepted = _accept_condensed_translation(cur, raw_candidate, target_lang=target_lang)
    if accepted is None:
        return {"accepted": False, "dub_text": cur, "reason": "not_shorter_or_overcut", "risks": []}

    if has_quantity_mismatch(src, accepted, source_lang, target_lang):
        return {
            "accepted": False,
            "dub_text": cur,
            "reason": "quantity_mismatch",
            "risks": ["quantity_mismatch"],
        }

    glossary_keys = extract_custom_glossary_keys(glossary)
    # 더빙 압축 시 기존 번역에 이미 반영된 용어집 목표어(후지, GFX 등)가 누락되지 않도록 보호
    cur_folded = cur.casefold()
    accepted_folded = accepted.casefold()
    for gl_line in (glossary or "").splitlines():
        _, sep, gl_target = gl_line.partition("=")
        if not sep:
            continue
        gl_target_clean = re.sub(r"\([^)]*\)", "", gl_target).strip().casefold()
        if len(gl_target_clean) >= 2 and gl_target_clean in cur_folded and gl_target_clean not in accepted_folded:
            return {
                "accepted": False,
                "dub_text": cur,
                "reason": "glossary_term_dropped",
                "risks": ["glossary_omission"],
            }
    base_risks = set(
        detect_translation_quality_risks(
            src,
            cur,
            source_lang=source_lang,
            target_lang=target_lang,
            expected_register=expected_register,
            glossary_terms=glossary_keys,
        )
    )
    risks = detect_translation_quality_risks(
        src,
        accepted,
        source_lang=source_lang,
        target_lang=target_lang,
        expected_register=expected_register,
        glossary_terms=glossary_keys,
    )
    semantic_risks = detect_condense_semantic_risks(
        src,
        cur,
        accepted,
        source_lang=source_lang,
        target_lang=target_lang,
    )
    new_risks = [r for r in risks if r not in base_risks and r not in semantic_risks]
    blocking = [r for r in risks if r in _CLOSED_LOOP_BLOCKING_RISKS]
    all_blocking = list(dict.fromkeys([*blocking, *semantic_risks, *new_risks]))
    if all_blocking:
        return {
            "accepted": False,
            "dub_text": cur,
            "reason": f"quality_rejected:{','.join(all_blocking)}",
            "risks": all_blocking,
        }
    return {"accepted": True, "dub_text": accepted, "reason": reason, "risks": []}


_MANDATORY_SELECTIVE_RISKS = frozenset(
    {
        "source_copy",
        "empty_text",
        "untranslated_cjk",
        "foreign_script_bleed",
        "untranslated_english",
        "truncated_meaning",
        "overexpanded_text",
        "missing_negation",
        "quantity_mismatch",
        "neighbor_duplicate",
        "broken_fragment",
    }
)
_SEVERE_DEGRADE_RISKS = frozenset(
    {
        "source_copy",
        "empty_text",
        "untranslated_cjk",
        "foreign_script_bleed",
        "quantity_mismatch",
        "neighbor_duplicate",
        "broken_fragment",
    }
)
_SAFE_WORD_SPLIT_PUNCT_TAILS = (".", "!", "?", ",", ";", ":", "。", "！", "？", "、")
_SENTENCE_END_SPLIT_PUNCT_TAILS = (".", "!", "?", "。", "！", "？")
_SUBORDINATE_CLAUSE_SPLIT_OPENERS = frozenset(
    {"where", "when", "while", "because", "although", "though", "unless", "since"}
)
_NON_BREAKING_SPLIT_TAIL_WORDS = frozenset(
    {
        "a", "an", "the", "of", "to", "in", "into", "on", "at", "by", "for",
        "with", "from", "as", "and", "or", "but", "my", "your", "our", "its", "their",
    }
)


def _find_safe_long_split_index(
    seg: AsrSegment,
    translated_text: str,
    *,
    source_lang: str,
    target_lang: str,
    max_line_chars: int,
) -> Optional[int]:
    """3줄 초과 긴 번역문에 대해 원문 절 경계를 해치지 않는 안전한 음향·구두점 분할 위치를 찾습니다."""
    wrapped_lines = wrap_korean_subtitle(translated_text, max_line_chars, target_lang=target_lang).splitlines()
    if len(wrapped_lines) <= 2:
        return None
    words = getattr(seg, "words", None) or []
    if len(words) <= 1:
        return None
    is_english = (seg.language or source_lang or "").lower().split("-", 1)[0] == "en"
    candidates = [
        pos for pos in range(max(1, len(words) // 3), min(len(words), len(words) * 2 // 3 + 1))
        if not is_english or not splits_english_quantity(
            " ".join(word.text.strip() for word in words[max(0, pos - 3):pos]),
            " ".join(word.text.strip() for word in words[pos:pos + 3]),
        )
    ]
    if not candidates:
        return None
    # 3줄 자막은 완전한 문장 종결 부호(.!?。！？) 또는 명확한 종속절 전환(where/when/because 등)만 허용해
    # 쉼표나 구 내부 짧은 휴지에서 단일 문장이 다시 반토막 재번역되는 현상을 방지합니다.
    if len(wrapped_lines) < 4:
        sentence_or_subclause_candidates = [
            pos for pos in candidates
            if str(words[pos - 1].text or "").rstrip().endswith(_SENTENCE_END_SPLIT_PUNCT_TAILS)
            or (
                is_english
                and str(words[pos].text or "").strip().lower().lstrip("\"'(") in _SUBORDINATE_CLAUSE_SPLIT_OPENERS
                and str(words[pos - 1].text or "").strip().lower().rstrip(",;:") not in _NON_BREAKING_SPLIT_TAIL_WORDS
            )
        ]
        if not sentence_or_subclause_candidates:
            return None
        pool = sentence_or_subclause_candidates
    else:
        safe_candidates = [
            pos for pos in candidates
            if (float(words[pos].start_sec) - float(words[pos - 1].end_sec)) >= 0.14
            or str(words[pos - 1].text or "").rstrip().endswith(_SAFE_WORD_SPLIT_PUNCT_TAILS)
        ]
        if safe_candidates:
            pool = safe_candidates
        else:
            clean_candidates = [
                pos for pos in candidates
                if str(words[pos - 1].text or "").strip().lower().rstrip(",;:") not in _NON_BREAKING_SPLIT_TAIL_WORDS
            ] if is_english else candidates
            pool = clean_candidates or candidates
    middle = len(words) // 2
    return max(
        pool,
        key=lambda pos: (float(words[pos].start_sec) - float(words[pos - 1].end_sec), -abs(pos - middle)),
    )


def translate_chunk_with_cache(
    asr_chunk: list[AsrSegment],
    translator: TranslatorInterface,
    cache_repo: TranslationCacheRepositoryInterface,
    *,
    source_lang: str,
    target_lang: str,
    model_cache_key: str,
    use_cache: bool,
    context_before: list[str],
    max_line_chars: int = 22,
    glossary: Optional[str] = None,
    explicit_glossary: Optional[str] = None,
    context_after: Optional[list[str]] = None,
    reflection_pass: bool = False,
    selective_reflection: bool = False,
    defer_low_risk_reflection: bool = False,
    on_partial_translated: Optional[Callable[[list[SubtitleSegment]], None]] = None,
    default_tier: str = "final",
    defer_cache_write: bool = False,
    register_tracker: Optional[SpeakerRegisterTracker] = None,
    concise_dubbing: bool = False,
    timing_fit: bool = False,
    video_title: str = "",
    media_context: str = "",
    topic_premise: str = "",
    dynamic_word_senses: Optional[Sequence[str]] = None,
    term_ledger: Optional[SessionTermLedger] = None,
    merge_clause_pairs: bool = False,
    work_priority: int = LIVE,
    cancel_check: Optional[Callable[[], bool]] = None,
    allow_unresolved_fallback: bool = False,
    dub_duration_predictor: Optional[Callable[[str], float | None]] = None,
    dub_min_required_speed: float = 1.22,
    enable_short_utterance_bypass: Optional[bool] = None,
) -> list[SubtitleSegment]:
    """캐시를 우선 조회한 뒤 미스된 대사만 번역기에 전달하고, 서브배치 완료 즉시 부분 스트리밍 콜백을 호출합니다."""
    if cancel_check is not None and cancel_check():
        return []
    if is_same_language_passthrough(source_lang, target_lang, asr_chunk):
        passthrough_out: list[SubtitleSegment] = []
        for seg in asr_chunk:
            stage_cue = _translate_pure_stage_cue(seg.text, target_lang)
            txt = stage_cue if stage_cue is not None else (sanitize_translated_subtitle_text(seg.text) or seg.text.strip())
            seg_eff_src = _resolve_segment_source_lang(seg, source_lang)
            passthrough_out.append(
                SubtitleSegment(
                    index=seg.index,
                    start_sec=seg.start_sec,
                    end_sec=seg.end_sec,
                    source_text=seg.text,
                    translated_text=txt,
                    source_lang=seg_eff_src,
                    target_lang=target_lang,
                    tier="final",
                    speaker=getattr(seg, "speaker", ""),
                    speaker_gender=getattr(seg, "speaker_gender", ""),
                    voice_id=getattr(seg, "voice_id", ""),
                    speech_onset_sec=getattr(seg, "speech_onset_sec", None),
                )
            )
        if on_partial_translated is not None and passthrough_out:
            on_partial_translated(passthrough_out)
        return passthrough_out
    seg_source_langs = [_resolve_segment_source_lang(s, source_lang) for s in asr_chunk]

    def _seg_src_lang(c_idx: int) -> str:
        if 0 <= c_idx < len(seg_source_langs) and seg_source_langs[c_idx] not in _UNFIXED_SOURCE_LANGS:
            return seg_source_langs[c_idx]
        return source_lang

    batch_src_context = " ".join(filter(None, (video_title, media_context, *(seg.text for seg in asr_chunk))))
    repaired_segments = []
    for idx, seg in enumerate(asr_chunk):
        corrected = repair_contextual_asr_terms(seg.text, source_lang=_seg_src_lang(idx), context=batch_src_context)
        repaired_segments.append(replace(seg, text=corrected) if corrected != seg.text else seg)
    asr_chunk = repaired_segments
    norm_glossary = normalize_glossary(glossary)
    if explicit_glossary is None:
        explicit_glossary = norm_glossary
    chunk_src_texts = [
        repair_asr_subword_splits(s.text, source_lang=_seg_src_lang(idx)) if getattr(s, "text", None) else ""
        for idx, s in enumerate(asr_chunk)
    ]
    non_empty_chunk_srcs = [t for t in chunk_src_texts if t]
    norm_glossary = prefer_contextual_product_glossary(
        non_empty_chunk_srcs,
        source_lang=source_lang,
        target_lang=target_lang,
        context=batch_src_context,
        glossary=norm_glossary,
        explicit_glossary=explicit_glossary,
    )
    if term_ledger is not None and non_empty_chunk_srcs:
        ledger_block = term_ledger.format_glossary_for_source(
            non_empty_chunk_srcs,
            existing_glossary=norm_glossary,
            max_entries=10,
        )
        if ledger_block:
            norm_glossary, _ = merge_glossary_text(
                norm_glossary,
                [ln for ln in ledger_block.splitlines() if ln.strip()],
                max_entries=40,
            )
    clean_ctx_after = [str(c or "").strip() for c in (context_after or []) if str(c or "").strip()][:2]
    recent_ctx_sources = [
        str(c or "").split("->", 1)[0].split("=>", 1)[0].strip()
        for c in (context_before or [])[-6:]
        if str(c or "").strip()
    ]
    tgt_lang_label = resolve_llm_language_name(target_lang, default="Korean")
    topic_context = format_topic_context_block(
        video_title=video_title,
        media_context=media_context,
        source_lines=chunk_src_texts,
        window_context_lines=[*recent_ctx_sources, *clean_ctx_after],
        target_lang=tgt_lang_label,
        topic_premise=topic_premise,
        dynamic_word_senses=tuple(dynamic_word_senses or ()),
    )
    spk_regs = register_tracker.snapshot_hints() if register_tracker is not None else None
    # 화면 자막(translated_text)이 TTS 길이 맞춤 프롬프트([Dubbing Conciseness ON])로 왜곡되지 않도록 명시적 concise_dubbing 시에만 활성화
    dub_aware_hints = bool(concise_dubbing)
    all_hints = build_asr_line_hints(
        asr_chunk,
        target_lang=target_lang,
        speaker_registers=spk_regs,
        concise_dubbing=dub_aware_hints,
    )
    storage_keys = translation_batch_cache_keys(
        model_cache_key, asr_chunk, context_before=context_before, line_hints=all_hints,
        glossary=norm_glossary, max_line_chars=max_line_chars,
        reflection=bool(reflection_pass or defer_cache_write),
        source_lang=source_lang, target_lang=target_lang,
        topic_context=topic_context, context_after=clean_ctx_after,
    )
    quantity_pairs = [
        (idx - 1, idx) for idx in range(1, len(asr_chunk))
        if merge_clause_pairs and normalize_lang_code(target_lang, default="ko") == "ko"
        and _seg_src_lang(idx - 1) == _seg_src_lang(idx) == "en"
        and is_split_english_quantity_pair(asr_chunk[idx - 1], asr_chunk[idx])
        and can_merge_clause_pair(asr_chunk[idx - 1], asr_chunk[idx])
    ]
    quantity_indices = {idx for pair in quantity_pairs for idx in pair}
    for idx in quantity_indices:
        storage_keys[idx] += "|paired-quantity"
    translated_map: dict[int, str] = {}
    hit_indices: set[int] = set()
    preset_indices: set[int] = set()
    unresolved_indices: set[int] = set()
    degraded_indices: set[int] = set()
    missing_indices: list[int] = []
    emitted_lock = threading.Lock()
    register_lock = threading.Lock()
    emitted_indices: set[int] = set()
    ja_style_tracker: Optional[SpeakerJapaneseStyleTracker] = None
    if normalize_lang_code(target_lang, default="ko") == "ja":
        if register_tracker is not None:
            ja_style_tracker = getattr(register_tracker, "_ja_style_tracker", None)
            if ja_style_tracker is None:
                init_reg = getattr(register_tracker, "preferred_register", "auto")
                if init_reg == "auto":
                    init_reg = register_tracker.get_register_hint("") or "auto"
                ja_style_tracker = SpeakerJapaneseStyleTracker(
                    preferred_register=init_reg
                )
                setattr(register_tracker, "_ja_style_tracker", ja_style_tracker)
        else:
            ja_style_tracker = SpeakerJapaneseStyleTracker()
    def _apply_calque_fix(indices: list[int], texts: list[str]) -> list[str]:
        return [
            correct_korean_translation_calques(
                chunk_src_texts[c_idx] if c_idx < len(chunk_src_texts) else asr_chunk[c_idx].text,
                txt,
                source_lang=_seg_src_lang(c_idx),
                target_lang=target_lang,
                batch_source_context=batch_src_context,
                custom_glossary=norm_glossary,
                explicit_glossary=explicit_glossary,
            )
            for c_idx, txt in zip(indices, texts)
        ]

    def _harmonize_indices(indices: list[int], texts: list[str]) -> list[str]:
        if register_tracker is None or not indices:
            return texts
        lang_groups: dict[str, list[int]] = {}
        for pos, c_idx in enumerate(indices):
            lang_groups.setdefault(_seg_src_lang(c_idx), []).append(pos)
        if len(lang_groups) == 1:
            grp_lang = next(iter(lang_groups))
            spks = [getattr(asr_chunk[i], "speaker", "") for i in indices]
            srcs = [asr_chunk[i].text for i in indices]
            with register_lock:
                return register_tracker.resolve_batch_targets(
                    spks,
                    srcs,
                    texts,
                    source_lang=grp_lang,
                    target_lang=target_lang,
                    context_before=context_before,
                )
        out_texts = list(texts)
        with register_lock:
            for grp_lang, positions in lang_groups.items():
                spks = [getattr(asr_chunk[indices[p]], "speaker", "") for p in positions]
                srcs = [asr_chunk[indices[p]].text for p in positions]
                tgts = [texts[p] for p in positions]
                resolved = register_tracker.resolve_batch_targets(
                    spks,
                    srcs,
                    tgts,
                    source_lang=grp_lang,
                    target_lang=target_lang,
                    context_before=context_before,
                )
                for p, val in zip(positions, resolved):
                    out_texts[p] = val
        return out_texts

    def _finalize_group_texts(indices: list[int], raw_texts: list[str]) -> list[str]:
        harmonized = _harmonize_indices(indices, raw_texts)
        sanitized = [
            sanitize_korean_mixed_script_bleed(
                sanitize_translated_subtitle_text(t) or t,
                target_lang=target_lang,
            )
            for t in harmonized
        ]
        finalized = _apply_calque_fix(indices, sanitized)
        if concise_dubbing:
            condensed = _condense_overbudget_translations(
                [asr_chunk[i] for i in indices],
                finalized,
                [all_hints[i] for i in indices],
                translator,
                source_lang=source_lang,
                target_lang=target_lang,
                glossary=norm_glossary,
                cancel_check=cancel_check,
                tolerance_ratio=1.25,
                min_excess_chars=3,
                use_slot_gap=False,
            )
            cond_sanitized = [
                sanitize_korean_mixed_script_bleed(
                    sanitize_translated_subtitle_text(t) or t,
                    target_lang=target_lang,
                )
                for t in _harmonize_indices(indices, condensed)
            ]
            finalized = _apply_calque_fix(indices, cond_sanitized)
        if ja_style_tracker is not None and indices:
            spks = [getattr(asr_chunk[i], "speaker", "") for i in indices]
            with register_lock:
                ja_style_tracker.observe_batch(spks, finalized)
                finalized = ja_style_tracker.harmonize_batch(spks, finalized)
        return finalized

    def _seg_tier(idx: int) -> str:
        if idx in unresolved_indices:
            return "fallback"
        if idx in degraded_indices:
            return "draft"
        if idx in preset_indices:
            return "final"
        if defer_cache_write and idx in hit_indices:
            return "refined"
        return default_tier

    def _emit_if_ready(chunk_indices: list[int], *, force_update: bool = False) -> None:
        if on_partial_translated is None:
            return
        ready_subs: list[SubtitleSegment] = []
        with emitted_lock:
            for c_idx in chunk_indices:
                if not force_update and c_idx in emitted_indices:
                    continue
                seg = asr_chunk[c_idx]
                txt = translated_map.get(c_idx, seg.text)
                seg_src_eff = _seg_src_lang(c_idx)
                if _find_safe_long_split_index(
                    seg,
                    txt,
                    source_lang=seg_src_eff,
                    target_lang=target_lang,
                    max_line_chars=max_line_chars,
                ) is not None:
                    # 3줄 이상 분할 대상 세그먼트는 하위 재분할 완료 후 방출
                    continue
                emitted_indices.add(c_idx)
                ready_subs.append(
                    SubtitleSegment(
                        index=seg.index,
                        start_sec=seg.start_sec,
                        end_sec=seg.end_sec,
                        source_text=seg.text,
                        translated_text=txt,
                        source_lang=seg_src_eff,
                        target_lang=target_lang,
                        tier=(
                            "fallback"
                            if c_idx in unresolved_indices
                            else ("refined" if force_update else _seg_tier(c_idx))
                        ),
                        speaker=getattr(seg, "speaker", ""),
                        speaker_gender=getattr(seg, "speaker_gender", ""),
                        voice_id=getattr(seg, "voice_id", ""),
                        speech_onset_sec=getattr(seg, "speech_onset_sec", None),
                        translation_cache_key=storage_keys[c_idx],
                    )
                )
        if ready_subs:
            on_partial_translated(ready_subs)

    _is_unfixed_or_mixed_chunk = str(source_lang or "").strip().lower() in _UNFIXED_SOURCE_LANGS
    use_short_bypass = (
        (bool(allow_unresolved_fallback) and not bool(reflection_pass))
        if enable_short_utterance_bypass is None
        else bool(enable_short_utterance_bypass)
    )
    for idx, seg in enumerate(asr_chunk):
        if not seg.text.strip():
            translated_map[idx] = ""
            continue
        stage_cue = _translate_pure_stage_cue(seg.text, target_lang)
        if stage_cue is not None:
            translated_map[idx] = stage_cue
            preset_indices.add(idx)
            continue
        seg_src = _seg_src_lang(idx)
        # 다국어 혼용/자동 감지 또는 타언어가 감지된 세그먼트에서 이미 목표 언어인 문장은 LLM 번역 생략
        if (_is_unfixed_or_mixed_chunk or seg_src != normalize_lang_code(source_lang, default="")) and _is_segment_same_language_passthrough(
            seg, seg_src, target_lang
        ):
            translated_map[idx] = sanitize_translated_subtitle_text(seg.text) or seg.text.strip()
            preset_indices.add(idx)
            continue
        short_bypass = (
            lookup_short_utterance_translation(
                seg.text,
                source_lang=seg_src,
                target_lang=target_lang,
                register=all_hints[idx].get("register") if idx < len(all_hints) else None,
                glossary=norm_glossary,
            )
            if use_short_bypass
            else None
        )
        if short_bypass is not None:
            translated_map[idx] = short_bypass
            preset_indices.add(idx)
            continue
        if use_cache:
            cached = cache_repo.get(seg.text, seg_src, target_lang, storage_keys[idx])
            if cached is not None:
                sanitized_cached = sanitize_translated_subtitle_text(cached)
                if sanitized_cached:
                    sanitized_cached = sanitize_korean_mixed_script_bleed(
                        sanitized_cached,
                        target_lang=target_lang,
                    )
                    sanitized_cached = correct_korean_translation_calques(
                        seg.text,
                        sanitized_cached,
                        source_lang=seg_src,
                        target_lang=target_lang,
                        batch_source_context=batch_src_context,
                        custom_glossary=norm_glossary,
                        explicit_glossary=explicit_glossary,
                    )
                    needs_number_review = (
                        (selective_reflection or reflection_pass or defer_cache_write)
                        and idx not in quantity_indices
                        and has_quantity_mismatch(seg.text, sanitized_cached, seg_src, target_lang)
                    )
                    if not needs_number_review and not has_target_script_bleed(sanitized_cached, target_lang=target_lang):
                        if sanitized_cached != cached:
                            cache_repo.put(seg.text, sanitized_cached, seg_src, target_lang, storage_keys[idx])
                        translated_map[idx] = sanitized_cached
                        hit_indices.add(idx)
                        continue
        missing_indices.append(idx)

    # A cached half cannot stand in for a translated quantity whose number and unit cross the cue boundary.
    for left, right in quantity_pairs:
        if left in hit_indices and right in hit_indices and not has_quantity_mismatch(
            f"{asr_chunk[left].text} {asr_chunk[right].text}",
            f"{translated_map[left]} {translated_map[right]}",
            "en",
            target_lang,
        ):
            continue
        for idx in (left, right):
            if idx in hit_indices:
                hit_indices.remove(idx)
                translated_map.pop(idx)
                missing_indices.append(idx)
    missing_indices.sort()

    if hit_indices and register_tracker is not None:
        sorted_hits = sorted(hit_indices)
        harm_hits = _harmonize_indices(sorted_hits, [translated_map[i] for i in sorted_hits])
        for i, h_txt in zip(sorted_hits, harm_hits):
            translated_map[i] = h_txt

    if (hit_indices or preset_indices) and on_partial_translated is not None:
        _emit_if_ready(sorted(hit_indices | preset_indices))

    if missing_indices:
        missing_langs = {
            seg_source_langs[i]
            for i in missing_indices
            if i < len(seg_source_langs) and seg_source_langs[i] not in _UNFIXED_SOURCE_LANGS
        }
        call_source_lang = next(iter(missing_langs)) if len(missing_langs) == 1 else source_lang
        missing_hints = [all_hints[i] for i in missing_indices]
        raw_plan: list[ClauseTranslationItem] = (
            build_clause_merge_plan(
                asr_chunk,
                missing_indices,
                all_hints,
                source_lang=call_source_lang,
                target_lang=target_lang,
            )
            if merge_clause_pairs
            else [
                ClauseTranslationItem(
                    indices=(idx,),
                    source_text=asr_chunk[idx].text,
                    hint=dict(all_hints[idx]) if idx < len(all_hints) else {},
                )
                for idx in missing_indices
            ]
        )
        # 서로 다른 원어를 사용하는 인접 세그먼트가 절 병합으로 묶이지 않도록 차단
        plan: list[ClauseTranslationItem] = []
        for p_item in raw_plan:
            if len(p_item.indices) > 1 and len({_seg_src_lang(i) for i in p_item.indices}) > 1:
                for sub_i in p_item.indices:
                    plan.append(
                        ClauseTranslationItem(
                            indices=(sub_i,),
                            source_text=asr_chunk[sub_i].text,
                            hint=dict(all_hints[sub_i]) if sub_i < len(all_hints) else {},
                        )
                    )
            else:
                plan.append(p_item)
        call_texts = [
            repair_asr_subword_splits(item.source_text, source_lang=_seg_src_lang(item.indices[0]))
            for item in plan
        ]
        call_hints = [item.hint for item in plan]

        def _expand_plan_output(plan_pos: int, text_val: str) -> list[tuple[int, str]]:
            item = plan[plan_pos]
            if len(item.indices) == 1:
                return [(item.indices[0], text_val)]
            idx_a, idx_b = item.indices
            part_a, part_b = project_merged_text_pair(
                text_val,
                ratio_a=item.split_ratio,
                target_lang=target_lang,
            )
            if part_a and part_b:
                return [(idx_a, part_a), (idx_b, part_b)]
            return [
                (idx_a, part_a or text_val),
                (idx_b, part_b or sanitize_translated_subtitle_text(asr_chunk[idx_b].text) or asr_chunk[idx_b].text.strip()),
            ]

        _base_tr = getattr(translator, "delegate", translator)
        has_custom_refine = callable(getattr(translator, "refine_batch", None)) and (
            getattr(type(_base_tr), "refine_batch", None) is not TranslatorInterface.refine_batch
        )
        has_custom_chat = callable(getattr(translator, "complete_chat", None)) and (
            getattr(type(_base_tr), "complete_chat", None) is not TranslatorInterface.complete_chat
        )
        has_bleed_repair = has_custom_refine or (normalize_lang_code(target_lang, default="ko") == "ko" and has_custom_chat)

        def _on_group(local_positions: list[int], group_trans: list[str]) -> None:
            if cancel_check is not None and cancel_check():
                return
            # Tier-2(reflection_pass) 인라인 정제 대상이면 검수 후 방출
            if reflection_pass:
                return
            valid_pairs: list[tuple[int, str]] = []
            for loc_pos, trans_txt in zip(local_positions, group_trans):
                if loc_pos < 0 or loc_pos >= len(plan):
                    continue
                cleaned = clean_translation_response(trans_txt)
                if not cleaned:
                    continue
                valid_pairs.extend(_expand_plan_output(loc_pos, cleaned))
            if not valid_pairs:
                return
            grp_c_indices = [p[0] for p in valid_pairs]
            grp_raw_texts = [p[1] for p in valid_pairs]
            grp_harm_texts = _finalize_group_texts(grp_c_indices, grp_raw_texts)
            emit_now: list[int] = []
            for c_idx, cleaned_tgt in zip(grp_c_indices, grp_harm_texts):
                src_text = asr_chunk[c_idx].text
                translated_map[c_idx] = cleaned_tgt
                has_bleed = bool(cleaned_tgt) and has_target_script_bleed(cleaned_tgt, target_lang=target_lang)
                if use_cache and not defer_cache_write and cleaned_tgt and not has_bleed:
                    cache_repo.put(src_text, cleaned_tgt, _seg_src_lang(c_idx), target_lang, storage_keys[c_idx])
                # 한자/가나가 섞인 초벌은 동기 구제 가능 시 선방출을 보류해 오자 노출을 방지 (비동기 Tier-2 초벌 패스는 즉시 방출)
                if not (has_bleed and has_bleed_repair and not defer_cache_write):
                    emit_now.append(c_idx)
            if emit_now:
                _emit_if_ready(emit_now)

        try:
            translated_list = _call_translate_batch(
                translator, call_texts, source_lang=call_source_lang, target_lang=target_lang,
                context_before=context_before, context_after=clean_ctx_after,
                glossary=norm_glossary, topic_context=topic_context, line_hints=call_hints,
                on_group_translated=_on_group if (on_partial_translated is not None and not reflection_pass) else None,
                work_priority=work_priority, cancel_check=cancel_check,
            )
        except TranslationResponseError:
            # Completed subgroups remain usable. Recover only unresolved cues.
            translated_list = []
        except WorkCancelled:
            return []
        if cancel_check is not None and cancel_check():
            return []

        responses = translated_list if isinstance(translated_list, list) else []
        recovered: list[str] = []
        for plan_pos, item in enumerate(plan):
            first_idx = item.indices[0]
            value = clean_translation_response(responses[plan_pos]) if plan_pos < len(responses) else ""
            if not value and all(i in translated_map for i in item.indices):
                value = " ".join(translated_map[i] for i in item.indices).strip()
            for attempt in range(2):
                if value:
                    break
                if cancel_check is not None and cancel_check():
                    return []
                logger.warning("%d번 대사 번역 응답 재시도 (%d/2)", asr_chunk[first_idx].index, attempt + 1)
                try:
                    retry = _call_translate_batch(
                        translator, [call_texts[plan_pos]], source_lang=_seg_src_lang(first_idx),
                        target_lang=target_lang, context_before=context_before if attempt == 0 else [],
                        glossary=norm_glossary,
                        line_hints=[call_hints[plan_pos]] if attempt == 0 else None,
                        work_priority=work_priority, cancel_check=cancel_check,
                    )
                except TranslationResponseError:
                    continue
                except WorkCancelled:
                    return []
                if isinstance(retry, list) and len(retry) == 1:
                    value = clean_translation_response(retry[0])
            if cancel_check is not None and cancel_check():
                return []
            if not value:
                if not allow_unresolved_fallback:
                    raise TranslationResponseError(
                        f"{asr_chunk[first_idx].index}번 대사의 번역 응답을 재시도 후에도 받지 못했습니다. "
                        "번역 모델 상태를 확인한 뒤 다시 시작해 주세요."
                    )
                for sub_idx in item.indices:
                    fallback_val = sanitize_translated_subtitle_text(asr_chunk[sub_idx].text) or asr_chunk[sub_idx].text.strip()
                    logger.warning(
                        "%d번 대사 번역 응답 미수신 — 원문 폴백(%r)으로 유지하고 다음 대사를 계속 진행합니다.",
                        asr_chunk[sub_idx].index,
                        asr_chunk[sub_idx].text[:40],
                    )
                    unresolved_indices.add(sub_idx)
                    translated_map[sub_idx] = fallback_val
                value = sanitize_translated_subtitle_text(item.source_text) or item.source_text.strip()
            recovered.append(value)
        if allow_unresolved_fallback and missing_indices and len(unresolved_indices) >= len(missing_indices):
            first_failed_idx = missing_indices[0]
            raise TranslationResponseError(
                f"{asr_chunk[first_failed_idx].index}번 대사를 포함한 배치 전체의 번역 응답을 재시도 후에도 받지 못했습니다. "
                "번역 모델 상태를 확인한 뒤 다시 시작해 주세요."
            )
        translated_list = recovered
        if reflection_pass and callable(getattr(translator, "refine_batch", None)):
            drafts = list(translated_list)
            refine_kwargs: dict[str, object] = {
                "source_lang": call_source_lang,
                "target_lang": target_lang,
                "context_before": context_before,
            }
            if clean_ctx_after and _supports_kwarg(translator.refine_batch, "context_after"):
                refine_kwargs["context_after"] = clean_ctx_after
            if norm_glossary and _supports_kwarg(translator.refine_batch, "glossary"):
                refine_kwargs["glossary"] = norm_glossary
            if topic_context and _supports_kwarg(translator.refine_batch, "topic_context"):
                refine_kwargs["topic_context"] = topic_context
            if call_hints and _supports_kwarg(translator.refine_batch, "line_hints"):
                refine_kwargs["line_hints"] = call_hints
            if _supports_kwarg(translator.refine_batch, "work_priority"):
                refine_kwargs["work_priority"] = work_priority
            if _supports_kwarg(translator.refine_batch, "cancel_check"):
                refine_kwargs["cancel_check"] = cancel_check
            try:
                refined_list = translator.refine_batch(call_texts, drafts, **refine_kwargs)  # type: ignore[arg-type]
            except WorkCancelled:
                return []
            if cancel_check is not None and cancel_check():
                return []
            if isinstance(refined_list, list) and len(refined_list) == len(call_texts):
                translated_list = [
                    d if any(i in unresolved_indices for i in item.indices) else (clean_translation_response(r) or d)
                    for item, r, d in zip(plan, refined_list, drafts)
                ]

        raw_tail_pairs: list[tuple[int, str]] = []
        for plan_pos, tgt_text in enumerate(translated_list):
            item = plan[plan_pos]
            if any(i in unresolved_indices for i in item.indices):
                for sub_idx in item.indices:
                    if sub_idx in unresolved_indices and sub_idx in translated_map:
                        raw_tail_pairs.append((sub_idx, translated_map[sub_idx]))
                continue
            raw_tail_pairs.extend(_expand_plan_output(plan_pos, tgt_text))
        # _on_group 에서 이미 처리되지 않은 인덱스(또는 reflection_pass 경로)만 어조 일관화 후 기록
        pending_tail = [
            p for p in raw_tail_pairs
            if p[0] not in unresolved_indices and (p[0] not in translated_map or reflection_pass)
        ]
        if pending_tail:
            p_indices = [p[0] for p in pending_tail]
            p_harm = _finalize_group_texts(p_indices, [p[1] for p in pending_tail])
            for idx, cleaned_tgt in zip(p_indices, p_harm):
                translated_map[idx] = cleaned_tgt
                if (
                    use_cache
                    and not defer_cache_write
                    and cleaned_tgt
                    and idx not in unresolved_indices
                    and not has_target_script_bleed(cleaned_tgt, target_lang=target_lang)
                ):
                    cache_repo.put(asr_chunk[idx].text, cleaned_tgt, _seg_src_lang(idx), target_lang, storage_keys[idx])

        # 병렬 서브배치 종료 후 화자별 전체 배치 기준 우세 말투·일본어 1인칭 일관화
        valid_missing = [i for i in missing_indices if i not in unresolved_indices and translated_map.get(i)]
        if valid_missing:
            if ja_style_tracker is not None:
                spks_all = [getattr(asr_chunk[i], "speaker", "") for i in valid_missing]
                txts_all = [translated_map[i] for i in valid_missing]
                with register_lock:
                    ja_style_tracker.observe_batch(spks_all, txts_all)
                    ja_harmonized = ja_style_tracker.harmonize_batch(spks_all, txts_all)
                for c_idx, new_txt in zip(valid_missing, ja_harmonized):
                    if new_txt != translated_map[c_idx]:
                        translated_map[c_idx] = new_txt
            elif register_tracker is None and normalize_lang_code(target_lang, default="ko") == "ko":
                spk_buckets: dict[str, dict[str, int]] = {}
                for c_idx in valid_missing:
                    spk_key = str(getattr(asr_chunk[c_idx], "speaker", "") or "").strip() or "_default"
                    reg = detect_korean_register(translated_map[c_idx])
                    if reg in ("polite", "casual"):
                        b = spk_buckets.setdefault(spk_key, {"polite": 0, "casual": 0})
                        b[reg] += 1
                dominant_map: dict[str, str] = {}
                for spk_key, counts in spk_buckets.items():
                    p_cnt, c_cnt = counts["polite"], counts["casual"]
                    if p_cnt >= 3 and p_cnt > c_cnt * 2:
                        dominant_map[spk_key] = "polite"
                    elif c_cnt >= 3 and c_cnt > p_cnt * 2:
                        dominant_map[spk_key] = "casual"
                if dominant_map:
                    reemit_ko: list[int] = []
                    for c_idx in valid_missing:
                        spk_key = str(getattr(asr_chunk[c_idx], "speaker", "") or "").strip() or "_default"
                        dom_reg = dominant_map.get(spk_key)
                        if not dom_reg:
                            continue
                        cur_reg = detect_korean_register(translated_map[c_idx])
                        if cur_reg is not None and cur_reg != dom_reg:
                            fixed_txt = convert_korean_register(
                                translated_map[c_idx],
                                dom_reg,
                                source_text=asr_chunk[c_idx].text,
                                source_lang=_seg_src_lang(c_idx),
                            )
                            if fixed_txt and fixed_txt != translated_map[c_idx]:
                                translated_map[c_idx] = fixed_txt
                                if c_idx in emitted_indices:
                                    reemit_ko.append(c_idx)
                    if reemit_ko:
                        _emit_if_ready(reemit_ko, force_update=True)

        # Selective Quality Gate: reflection_pass=False일 때도 미번역·타언어혼입·직역·어조이탈 등 위험 문장만 선별 구제·재순위화
        has_any_bleed = any(
            has_target_script_bleed(translated_map.get(i, ""), target_lang=target_lang)
            for i in missing_indices
        )
        if (
            not reflection_pass
            and not defer_cache_write
            and ((selective_reflection and has_custom_refine) or (has_any_bleed and has_bleed_repair))
            and not (cancel_check is not None and cancel_check())
        ):
            glossary_keys = extract_custom_glossary_keys(norm_glossary)
            risky_positions: list[int] = []
            risky_srcs: list[str] = []
            risky_drafts: list[str] = []
            risky_hints: list[dict[str, Any]] = []
            risky_regs: list[Optional[str]] = []
            risky_prons: list[Optional[str]] = []
            risky_tags_list: list[list[str]] = []
            risky_neighbors_list: list[list[tuple[str, str]]] = []

            def _plan_draft_text(pos: int) -> str:
                if pos < 0 or pos >= len(plan):
                    return ""
                p_item = plan[pos]
                if any(i in unresolved_indices for i in p_item.indices):
                    return ""
                if not all(i in translated_map for i in p_item.indices):
                    return ""
                return " ".join(translated_map[i] for i in p_item.indices).strip()

            for plan_pos, item in enumerate(plan):
                combined_draft = _plan_draft_text(plan_pos)
                if not combined_draft:
                    continue
                if not selective_reflection and not has_target_script_bleed(combined_draft, target_lang=target_lang):
                    continue
                base_hint = dict(call_hints[plan_pos] or {})
                exp_reg = str(base_hint.get("register") or "").strip().lower() or None
                exp_pron: Optional[str] = None
                if item.indices:
                    spk = getattr(asr_chunk[item.indices[0]], "speaker", "")
                    if exp_reg is None and register_tracker is not None:
                        with register_lock:
                            exp_reg = register_tracker.get_register_hint(spk)
                        if exp_reg:
                            base_hint["register"] = exp_reg
                    if ja_style_tracker is not None:
                        with register_lock:
                            if exp_reg is None:
                                exp_reg = ja_style_tracker.get_register_hint(spk)
                            exp_pron = ja_style_tracker.get_pronoun_hint(spk)
                        if exp_reg and not base_hint.get("register"):
                            base_hint["register"] = exp_reg
                item_src_lang = _seg_src_lang(item.indices[0]) if item.indices else call_source_lang
                risks = detect_translation_quality_risks(
                    item.source_text,
                    combined_draft,
                    source_lang=item_src_lang,
                    target_lang=target_lang,
                    expected_register=exp_reg,
                    expected_pronoun=exp_pron,
                    glossary_terms=glossary_keys,
                )
                neighbors: list[tuple[str, str]] = []
                for nb_pos in (plan_pos - 1, plan_pos + 1):
                    nb_draft = _plan_draft_text(nb_pos)
                    if nb_draft:
                        neighbors.append((plan[nb_pos].source_text, nb_draft))
                        if selective_reflection and has_cross_line_translation_overlap(
                            item.source_text,
                            combined_draft,
                            plan[nb_pos].source_text,
                            nb_draft,
                        ):
                            if "neighbor_duplicate" not in risks:
                                risks.append("neighbor_duplicate")
                if defer_low_risk_reflection:
                    risks = [r for r in risks if r in _MANDATORY_SELECTIVE_RISKS]
                if risks:
                    risky_positions.append(plan_pos)
                    risky_srcs.append(item.source_text)
                    risky_drafts.append(combined_draft)
                    risky_hints.append(base_hint)
                    risky_regs.append(exp_reg)
                    risky_prons.append(exp_pron)
                    risky_tags_list.append(list(risks))
                    risky_neighbors_list.append(neighbors)

            if risky_positions:
                risky_lang_set = {
                    _seg_src_lang(plan[p].indices[0])
                    for p in risky_positions
                    if plan[p].indices and _seg_src_lang(plan[p].indices[0]) not in _UNFIXED_SOURCE_LANGS
                }
                risky_call_source_lang = next(iter(risky_lang_set)) if len(risky_lang_set) == 1 else call_source_lang
                sel_kwargs: dict[str, object] = {
                    "source_lang": risky_call_source_lang,
                    "target_lang": target_lang,
                    "context_before": context_before,
                }
                if has_custom_refine:
                    if clean_ctx_after and _supports_kwarg(translator.refine_batch, "context_after"):
                        sel_kwargs["context_after"] = clean_ctx_after
                    if norm_glossary and _supports_kwarg(translator.refine_batch, "glossary"):
                        sel_kwargs["glossary"] = norm_glossary
                    if topic_context and _supports_kwarg(translator.refine_batch, "topic_context"):
                        sel_kwargs["topic_context"] = topic_context
                    if risky_hints and _supports_kwarg(translator.refine_batch, "line_hints"):
                        sel_kwargs["line_hints"] = risky_hints
                    if _supports_kwarg(translator.refine_batch, "temperature"):
                        sel_kwargs["temperature"] = 0.38
                    if _supports_kwarg(translator.refine_batch, "work_priority"):
                        sel_kwargs["work_priority"] = work_priority
                    if _supports_kwarg(translator.refine_batch, "cancel_check"):
                        sel_kwargs["cancel_check"] = cancel_check
                    try:
                        sel_refined = translator.refine_batch(risky_srcs, risky_drafts, **sel_kwargs)  # type: ignore[arg-type]
                    except WorkCancelled:
                        return []
                    except Exception:
                        sel_refined = None
                else:
                    sel_refined = None

                if not isinstance(sel_refined, list) or len(sel_refined) != len(risky_positions):
                    sel_refined = list(risky_drafts) if (has_any_bleed or any(risky_tags_list)) else None

                if isinstance(sel_refined, list) and len(sel_refined) == len(risky_positions):
                    refined_clean_map = {
                        r_pos: (clean_translation_response(r_val) or o_dft)
                        for r_pos, o_dft, r_val in zip(risky_positions, risky_drafts, sel_refined)
                    }
                    upgraded_indices: list[int] = []
                    for r_idx, (plan_pos, orig_draft, ref_raw, exp_reg, exp_pron) in enumerate(
                        zip(risky_positions, risky_drafts, sel_refined, risky_regs, risky_prons)
                    ):
                        item = plan[plan_pos]
                        item_src_lang = _seg_src_lang(item.indices[0]) if item.indices else call_source_lang
                        orig_tags = risky_tags_list[r_idx]
                        nb_pairs = [
                            (
                                plan[nb_pos].source_text,
                                refined_clean_map.get(nb_pos) or _plan_draft_text(nb_pos),
                            )
                            for nb_pos in (plan_pos - 1, plan_pos + 1)
                            if (refined_clean_map.get(nb_pos) or _plan_draft_text(nb_pos))
                        ] or risky_neighbors_list[r_idx]
                        ref_clean = refined_clean_map.get(plan_pos) or (clean_translation_response(ref_raw) or orig_draft)
                        candidates = [orig_draft]
                        if ref_clean != orig_draft:
                            candidates.append(ref_clean)

                        # 1차 선별 교정 후에도 위험 신호가 남으면 고온 다양성 후보 1개 추가 후 MBR+QualityGate 재순위화
                        rem_risks = detect_translation_quality_risks(
                            item.source_text,
                            ref_clean,
                            source_lang=item_src_lang,
                            target_lang=target_lang,
                            expected_register=exp_reg,
                            expected_pronoun=exp_pron,
                            glossary_terms=glossary_keys,
                        )
                        if nb_pairs and any(
                            has_cross_line_translation_overlap(item.source_text, ref_clean, n_src, n_tgt)
                            for n_src, n_tgt in nb_pairs
                        ):
                            rem_risks.append("neighbor_duplicate")
                        changed_by_refine = bool(ref_clean and ref_clean != orig_draft)
                        need_isolated_retranslate = (
                            "untranslated_cjk" in rem_risks
                            or "foreign_script_bleed" in rem_risks
                            or "quantity_mismatch" in rem_risks
                            or "missing_negation" in rem_risks
                            or "neighbor_duplicate" in rem_risks
                            or "broken_fragment" in rem_risks
                            or (not changed_by_refine and "missing_negation" in orig_tags)
                        )
                        if rem_risks and not need_isolated_retranslate and has_custom_refine and _supports_kwarg(translator.refine_batch, "temperature"):
                            try:
                                alt_kwargs = dict(sel_kwargs)
                                alt_kwargs["source_lang"] = item_src_lang
                                alt_kwargs["temperature"] = 0.58
                                if "line_hints" in alt_kwargs:
                                    alt_kwargs["line_hints"] = [risky_hints[r_idx]]
                                alt_res = translator.refine_batch([item.source_text], [orig_draft], **alt_kwargs)  # type: ignore[arg-type]
                                if isinstance(alt_res, list) and len(alt_res) == 1:
                                    alt_clean = clean_translation_response(alt_res[0])
                                    if alt_clean:
                                        candidates.append(alt_clean)
                            except WorkCancelled:
                                return []
                            except Exception:
                                pass
                        if (
                            need_isolated_retranslate
                            and item.source_text not in orig_draft
                        ):
                            try:
                                isolated_ctx = (
                                    []
                                    if (
                                        "missing_negation" in orig_tags
                                        or "neighbor_duplicate" in orig_tags
                                        or "missing_negation" in rem_risks
                                        or "neighbor_duplicate" in rem_risks
                                    )
                                    else context_before
                                )
                                fresh_out = _call_translate_batch(
                                    translator,
                                    [item.source_text],
                                    source_lang=item_src_lang,
                                    target_lang=target_lang,
                                    context_before=isolated_ctx,
                                    glossary=norm_glossary,
                                    line_hints=[risky_hints[r_idx]],
                                    temperature=0.55,
                                    work_priority=work_priority,
                                    cancel_check=cancel_check,
                                )
                                if isinstance(fresh_out, list) and len(fresh_out) == 1:
                                    fresh_clean = clean_translation_response(fresh_out[0])
                                    if fresh_clean:
                                        candidates.append(fresh_clean)
                            except WorkCancelled:
                                return []
                            except Exception:
                                pass
                        if has_foreign_script_bleed(orig_draft, target_lang=target_lang) and all(
                            has_foreign_script_bleed(cand, target_lang=target_lang) for cand in candidates
                        ):
                            try:
                                repaired_cand = repair_korean_bleed_candidate(
                                    translator,
                                    item.source_text,
                                    ref_clean,
                                    target_lang=target_lang,
                                    glossary=norm_glossary,
                                    work_priority=work_priority,
                                    cancel_check=cancel_check,
                                )
                            except WorkCancelled:
                                return []
                            if repaired_cand:
                                candidates.append(repaired_cand)

                        best_cand = select_best_translation_candidate(
                            item.source_text,
                            candidates,
                            source_lang=item_src_lang,
                            target_lang=target_lang,
                            expected_register=exp_reg,
                            expected_pronoun=exp_pron,
                            glossary_terms=glossary_keys,
                            neighbor_pairs=nb_pairs,
                        )
                        post_risks = set(
                            detect_translation_quality_risks(
                                item.source_text,
                                best_cand,
                                source_lang=item_src_lang,
                                target_lang=target_lang,
                                expected_register=exp_reg,
                                expected_pronoun=exp_pron,
                                glossary_terms=glossary_keys,
                            )
                        )
                        if nb_pairs and any(
                            has_cross_line_translation_overlap(item.source_text, best_cand, n_src, n_tgt)
                            for n_src, n_tgt in nb_pairs
                        ):
                            post_risks.add("neighbor_duplicate")
                        still_severe = bool(post_risks & _SEVERE_DEGRADE_RISKS)

                        expanded = _expand_plan_output(plan_pos, best_cand)
                        exp_indices = [p[0] for p in expanded]
                        exp_texts = _finalize_group_texts(exp_indices, [p[1] for p in expanded])
                        for c_idx, final_txt in zip(exp_indices, exp_texts):
                            if still_severe:
                                degraded_indices.add(c_idx)
                            if final_txt and final_txt != translated_map.get(c_idx):
                                translated_map[c_idx] = final_txt
                                upgraded_indices.append(c_idx)
                                if (
                                    use_cache
                                    and not defer_cache_write
                                    and not still_severe
                                    and not has_target_script_bleed(final_txt, target_lang=target_lang)
                                ):
                                    cache_repo.put(asr_chunk[c_idx].text, final_txt, _seg_src_lang(c_idx), target_lang, storage_keys[c_idx])
                            elif still_severe and c_idx in emitted_indices:
                                upgraded_indices.append(c_idx)
                    if upgraded_indices:
                        to_reemit = [i for i in upgraded_indices if i in emitted_indices]
                        if to_reemit:
                            _emit_if_ready(to_reemit, force_update=True)

        # timing_fit(비-concise 기본 모드): 서브그룹별 직렬 왕복 대신 배치 전체 초과 대사만 1회 병렬 웨이브로 압축
        if (
            timing_fit
            and not concise_dubbing
            and missing_indices
            and not (cancel_check is not None and cancel_check())
        ):
            fit_indices = [i for i in missing_indices if i not in unresolved_indices and i in translated_map]
            if fit_indices:
                fit_segs = [asr_chunk[i] for i in fit_indices]
                fit_drafts = [translated_map[i] for i in fit_indices]
                fit_hints = [all_hints[i] for i in fit_indices]
                condensed_batch = _condense_overbudget_translations(
                    fit_segs,
                    fit_drafts,
                    fit_hints,
                    translator,
                    source_lang=call_source_lang,
                    target_lang=target_lang,
                    glossary=norm_glossary,
                    cancel_check=cancel_check,
                    tolerance_ratio=1.55,
                    min_excess_chars=8,
                    use_slot_gap=True,
                )
                changed_pos = [pos for pos, (old_t, new_t) in enumerate(zip(fit_drafts, condensed_batch)) if new_t != old_t]
                if changed_pos:
                    chg_indices = [fit_indices[pos] for pos in changed_pos]
                    chg_texts = [
                        sanitize_korean_mixed_script_bleed(
                            sanitize_translated_subtitle_text(t) or t,
                            target_lang=target_lang,
                        )
                        for t in _harmonize_indices(chg_indices, [condensed_batch[pos] for pos in changed_pos])
                    ]
                    chg_texts = _apply_calque_fix(chg_indices, chg_texts)
                    for c_idx, new_txt in zip(chg_indices, chg_texts):
                        if (
                            new_txt
                            and new_txt != translated_map.get(c_idx)
                            and not (
                                has_foreign_script_bleed(new_txt, target_lang=target_lang)
                                and not has_foreign_script_bleed(translated_map.get(c_idx, ""), target_lang=target_lang)
                            )
                        ):
                            translated_map[c_idx] = new_txt
                            if (
                                use_cache
                                and not defer_cache_write
                                and not has_foreign_script_bleed(new_txt, target_lang=target_lang)
                            ):
                                cache_repo.put(asr_chunk[c_idx].text, new_txt, _seg_src_lang(c_idx), target_lang, storage_keys[c_idx])
                    reemit_fit = [i for i in chg_indices if i in emitted_indices]
                    if reemit_fit:
                        _emit_if_ready(reemit_fit, force_update=True)

    out: list[SubtitleSegment] = []
    for idx, seg in enumerate(asr_chunk):
        translated_text = translated_map[idx]
        seg_src_eff = _seg_src_lang(idx)
        split_at = _find_safe_long_split_index(
            seg,
            translated_text,
            source_lang=seg_src_eff,
            target_lang=target_lang,
            max_line_chars=max_line_chars,
        )
        if split_at is not None:
            words = seg.words
            children = [AsrSegment(
                index=seg.index,
                start_sec=part[0].start_sec,
                end_sec=part[-1].end_sec,
                text=join_asr_words_text(part, lang=seg.language or seg_src_eff),
                language=seg.language or seg_src_eff, avg_logprob=seg.avg_logprob,
                no_speech_prob=seg.no_speech_prob, words=part,
                speaker=getattr(seg, "speaker", ""),
                speaker_gender=getattr(seg, "speaker_gender", ""),
                voice_id=getattr(seg, "voice_id", ""),
                speech_onset_sec=round(float(part[0].start_sec), 3),
            ) for part in (words[:split_at], words[split_at:])]
            child_subs = translate_chunk_with_cache(
                children, translator, cache_repo,
                source_lang=seg_src_eff, target_lang=target_lang,
                model_cache_key=model_cache_key, use_cache=use_cache,
                context_before=context_before, max_line_chars=max_line_chars,
                context_after=([s.text for s in asr_chunk[idx + 1 : idx + 3]] + clean_ctx_after)[:2],
                media_context=media_context,
                glossary=norm_glossary, reflection_pass=reflection_pass,
                explicit_glossary=explicit_glossary,
                selective_reflection=selective_reflection,
                on_partial_translated=on_partial_translated,
                default_tier=default_tier,
                defer_cache_write=defer_cache_write,
                register_tracker=register_tracker,
                concise_dubbing=concise_dubbing,
                video_title=video_title,
                topic_premise=topic_premise,
                dynamic_word_senses=dynamic_word_senses,
                work_priority=work_priority, cancel_check=cancel_check,
                allow_unresolved_fallback=allow_unresolved_fallback,
            )
            out.extend(child_subs)
            continue
        sub = SubtitleSegment(
            index=seg.index,
            start_sec=seg.start_sec,
            end_sec=seg.end_sec,
            source_text=seg.text,
            translated_text=translated_text,
            source_lang=seg_src_eff,
            target_lang=target_lang,
            tier=_seg_tier(idx),
            speaker=getattr(seg, "speaker", ""),
            speaker_gender=getattr(seg, "speaker_gender", ""),
            voice_id=getattr(seg, "voice_id", ""),
            speech_onset_sec=getattr(seg, "speech_onset_sec", None),
            translation_cache_key=storage_keys[idx],
        )
        out.append(sub)
        if on_partial_translated is not None:
            with emitted_lock:
                not_sent = idx not in emitted_indices
                if not_sent:
                    emitted_indices.add(idx)
            if not_sent:
                on_partial_translated([sub])
    if dub_duration_predictor is not None and out and not (cancel_check is not None and cancel_check()):
        out, dub_changed = enrich_segments_with_dub_text(
            out,
            translator=translator,
            duration_predictor=dub_duration_predictor,
            source_lang=source_lang,
            target_lang=target_lang,
            glossary=norm_glossary,
            register_tracker=register_tracker,
            min_required_speed=float(dub_min_required_speed or 1.22),
            cancel_check=cancel_check,
        )
        if dub_changed and on_partial_translated is not None:
            on_partial_translated([out[pos] for pos in dub_changed])
    if term_ledger is not None and out:
        ledger_groups: dict[str, list[SubtitleSegment]] = {}
        for s_item in out:
            s_lang = str(s_item.source_lang or source_lang or "en")
            ledger_groups.setdefault(s_lang, []).append(s_item)
        for s_lang, s_items in ledger_groups.items():
            if normalize_lang_code(s_lang, default="") == normalize_lang_code(target_lang, default="ko"):
                continue
            term_ledger.observe_translated_pair_batch(
                [repair_asr_subword_splits(s.source_text, source_lang=s_lang) for s in s_items],
                [s.translated_text for s in s_items],
                source_lang=s_lang,
                target_lang=target_lang,
                existing_glossary=norm_glossary,
            )
    return out
