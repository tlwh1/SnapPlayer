"""번역/자막화 완료 후 체계적인 요약 타임라인을 생성·캐싱하는 서비스.

YouTube AI 요약처럼 타임스탬프 클릭으로 영상 해당 위치에 즉시 이동할 수 있을 뿐 아니라,
영상 전체 개요 · 핵심 키워드 · 단계별 타임라인(구간 제목·요약·세부 포인트) · 핵심 결론까지
체계적으로 구조화하여 제공합니다.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import threading
from typing import Any, Callable, Optional, Sequence

from config import LANGUAGE_MAP, AppSettings
from core.domain.interfaces import SummaryRepositoryInterface, TranslatorInterface
from core.domain.models import (
    PipelineOptions,
    SubtitleSegment,
    TimelineSummaryItem,
    VideoSummaryResult,
)
from core.infra.translation.prompt_utils import (
    build_summary_json_schema,
    is_lightweight_translation_model,
    is_translation_specialized_model,
    is_translategemma_model,
    resolve_llm_language_name,
)
from core.infra.translation.registry import TranslatorRegistry
from core.infra.translation.scheduling import BACKGROUND, LIVE
from core.logger import get_logger
from core.service.summary_helpers import (
    _MAP_CHUNK_TOKEN_BUDGET,
    _MAX_MAP_CHUNKS,
    _REDUCE_NOTES_TOKEN_BUDGET,
    _SINGLE_PASS_TOKEN_BUDGET,
    _build_extractive_summary,
    _clean_list_str,
    _estimate_tokens,
    _extract_top_keywords,
    _fit_lines_to_token_budget,
    _infer_segments_lang_base,
    _localize_extractive_templates,
    _norm_dedup_key,
    _normalize_target_lang_base,
    _normalize_timeline_items,
    _parse_json_object,
    _parse_markdown_timeline_fallback,
    _pick_informative_line,
    _pick_segment_display_text,
    _recover_truncated_json,
    _snap_timestamp,
    _strip_json_fences,
    _translate_strings_for_summary,
    clean_summary_media_title,
    compute_summary_key,
    compute_target_section_bounds,
    format_summary_markdown,
    format_timestamp_clock,
    localize_summary_headings,
    parse_timestamp_to_sec,
    segment_transcript_by_topics,
)

logger = get_logger("substream.service.summary")


class VideoSummaryService:
    """자막/번역 결과를 바탕으로 체계적 요약 타임라인을 생성하고 SQLite에 캐싱합니다."""

    def __init__(
        self,
        *,
        settings: AppSettings,
        translator_registry: TranslatorRegistry,
        summary_repo: Optional[SummaryRepositoryInterface] = None,
        chapter_repo: Any = None,
        has_local_model_fn: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self._settings = settings
        self._translator_registry = translator_registry
        self._summary_repo = summary_repo
        self._chapter_repo = chapter_repo
        self._has_local_model_fn = has_local_model_fn
        self._inflight_guard = threading.Lock()
        self._inflight_locks: dict[str, threading.Lock] = {}

    def _persist_chapters_from_summary(
        self,
        result: VideoSummaryResult,
        *,
        media_identity: str,
        media_title: str = "",
        only_if_missing: bool = False,
    ) -> None:
        """생성 또는 캐시 히트된 요약 타임라인의 챕터 트랙을 전용 다국어 챕터 저장소에 동기화합니다."""
        if self._chapter_repo is None or not result.timeline:
            return
        source_kind = "ai_summary" if result.generator_mode == "ai" else "extractive_summary"
        lang = result.target_lang or "ko"
        try:
            if only_if_missing and self._chapter_repo.get(media_identity, source_kind=source_kind, lang=lang) is not None:
                return
            chapters_payload = [
                {
                    "start_sec": item.start_sec,
                    "end_sec": item.end_sec,
                    "title": item.title,
                    "translated_title": "",
                    "summary": item.summary,
                }
                for item in result.timeline
            ]
            self._chapter_repo.put(
                media_identity,
                source_kind=source_kind,
                lang=lang,
                chapters=chapters_payload,
                media_title=media_title or result.title,
                model_name=result.model_name,
            )
        except Exception as exc:
            logger.debug("요약 챕터 영구 저장 생략: %s", exc)

    def _list_chapter_variants(self, media_identity: str) -> list[dict[str, Any]]:
        if self._chapter_repo is None:
            return []
        try:
            return list(self._chapter_repo.list_variants(media_identity) or [])
        except Exception:
            return []

    def _get_key_lock(self, key: str) -> threading.Lock:
        with self._inflight_guard:
            lock = self._inflight_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._inflight_locks[key] = lock
            return lock

    def _resolve_summary_translator(
        self,
        *,
        translator_backend: str,
        translator_model: Optional[str],
        llm_base_url: Optional[str],
        llm_api_key: Optional[str],
        source_lang: str,
        target_lang: str,
        allow_model_swap: bool = True,
    ) -> tuple[Optional[TranslatorInterface], str, Optional[TranslatorInterface]]:
        backend = (translator_backend or "llm_local").strip().lower()
        effective_model = translator_model

        if backend == "passthrough":
            # 원문만 표시/한국어 세션에서도 요약 전용 사이드카 또는 로컬 LLM이 설치돼 있으면 AI 요약 활용
            summary_sidecar = getattr(self._settings, "default_summary_local_llm_model", "")
            default_local = self._settings.default_local_llm_model
            if (
                summary_sidecar
                and self._has_local_model_fn is not None
                and self._has_local_model_fn(summary_sidecar)
                and callable(getattr(self._translator_registry, "get_summary_sidecar", None))
            ):
                sidecar_tr = self._translator_registry.get_summary_sidecar(summary_sidecar)
                return sidecar_tr, summary_sidecar, None
            if self._has_local_model_fn is not None and self._has_local_model_fn(default_local):
                backend = "llm_local"
                effective_model = default_local
            elif (llm_base_url or "").strip():
                backend = "openai_compat"
            else:
                return None, "", None

        def _make_translator(be: str, mdl: Optional[str]) -> tuple[Optional[TranslatorInterface], str]:
            options = PipelineOptions(
                video_path=Path("summary_context.mp4"),
                source_lang=source_lang or "auto",
                target_lang=target_lang or "ko",
                translator_backend=be,
                translator_model=mdl or None,
                llm_base_url=llm_base_url or None,
                llm_api_key=llm_api_key or None,
            )
            try:
                inst = self._translator_registry.get_translator(options)
            except Exception as exc:
                logger.warning("요약용 번역/LLM 어댑터 로드 생략: %s", exc)
                return None, ""
            lbl = mdl or (
                self._settings.llm_model
                if be == "openai_compat"
                else self._settings.default_local_llm_model
            )
            return inst, str(lbl or be)

        active_translator, active_label = _make_translator(backend, effective_model)
        if active_translator is None:
            return None, "", None

        # TranslateGemma / Index-Translate / E2B 등 번역 특화 모델 사용 시:
        # 1) B안 요약 전용 사이드카(Qwen3-4B Instruct)가 설치돼 있으면 9B/번역 모델을 내리지 않고 무스왑 공존 추론
        # 2) 사이드카 미설치 + 완료 후(allow_model_swap=True)에는 범용 Instruct(Gemma-3 12B)로 스왑
        # 3) 실시간 번역 중 + 경량/Gemma 번역 모델이면 스왑 병목 대신 <1초 추출+번역 폴백
        if backend == "llm_local" and is_translation_specialized_model(active_label):
            summary_sidecar = getattr(self._settings, "default_summary_local_llm_model", "")
            if (
                summary_sidecar
                and self._has_local_model_fn is not None
                and self._has_local_model_fn(summary_sidecar)
                and callable(getattr(self._translator_registry, "get_summary_sidecar", None))
            ):
                try:
                    sidecar_tr = self._translator_registry.get_summary_sidecar(summary_sidecar)
                    if sidecar_tr is not None and sidecar_tr is not active_translator:
                        return sidecar_tr, summary_sidecar, active_translator
                except Exception as exc:
                    logger.warning("요약 전용 사이드카(%s) 준비 실패, 기존 경로로 폴백: %s", summary_sidecar, exc)

            if not allow_model_swap:
                return None, active_label, active_translator
            if self._has_local_model_fn is not None:
                instruct_default = self._settings.default_local_llm_model
                if (
                    instruct_default
                    and instruct_default.strip().lower() != active_label.strip().lower()
                    and not is_translation_specialized_model(instruct_default)
                    and self._has_local_model_fn(instruct_default)
                ):
                    instruct_tr, instruct_lbl = _make_translator("llm_local", instruct_default)
                    if instruct_tr is not None:
                        return instruct_tr, instruct_lbl, active_translator

        return active_translator, active_label, active_translator

    @staticmethod
    def _build_timestamped_lines(
        segments: Sequence[SubtitleSegment],
        *,
        target_lang: Optional[str] = None,
        include_dual_source: bool = False,
    ) -> list[tuple[float, str]]:
        lines: list[tuple[float, str]] = []
        for seg in segments:
            text = _pick_segment_display_text(seg, target_lang=target_lang)
            if not text:
                continue
            compact = re.sub(r"\s+", " ", text).strip()
            if not compact:
                continue
            if include_dual_source:
                src = re.sub(r"\s+", " ", str(getattr(seg, "source_text", "") or "")).strip()
                if src and _norm_dedup_key(src) != _norm_dedup_key(compact) and len(src) <= 95:
                    compact = f"{src} => {compact}"
            ts = format_timestamp_clock(seg.start_sec)
            lines.append((float(seg.start_sec), f"[{ts}] {compact}"))
        return lines

    @staticmethod
    def _format_chapters_hint(chapters: Sequence[dict[str, Any]]) -> str:
        items: list[str] = []
        for ch in chapters or []:
            if not isinstance(ch, dict):
                continue
            title = str(ch.get("translated_title") or ch.get("title") or "").strip()
            if not title:
                continue
            ts = format_timestamp_clock(float(ch.get("start_sec") or 0.0))
            items.append(f"[{ts}] {title}")
            if len(items) >= 24:
                break
        return "\n".join(items)

    @staticmethod
    def _build_chronological_digest(
        lines: list[tuple[float, str]],
        *,
        token_budget: int = _REDUCE_NOTES_TOKEN_BUDGET,
        target_anchors: int = 20,
    ) -> str:
        """장편 대본도 1회 추론(~2~4초)으로 전체 흐름을 파악할 수 있도록 균등 시간 구간별 핵심 발화를 압축 선별합니다."""
        if not lines:
            return ""
        joined = "\n".join(text for _, text in lines)
        if _estimate_tokens(joined) <= token_budget:
            return joined

        n_buckets = min(target_anchors, len(lines))
        bucket_size = max(1, len(lines) // n_buckets)
        anchors: list[str] = []
        for i in range(0, len(lines), bucket_size):
            bucket = lines[i : i + bucket_size]
            if not bucket:
                continue
            # 추임새 대신 정보가 가장 많은 문장을 고르되 너무 길면 간결하게 절단
            best_ts, best_line = max(
                bucket,
                key=lambda item: min(115, len(item[1])) if len(item[1]) >= 18 else len(item[1]) * 0.4,
            )
            ts = format_timestamp_clock(best_ts)
            body = re.sub(r"^\[\d{1,2}:[0-5]\d(?::[0-5]\d)?\]\s*", "", best_line).strip()
            if len(body) > 105:
                body = body[:102].rstrip() + "..."
            anchors.append(f"[{ts}] {body}")
        return _fit_lines_to_token_budget(anchors, token_budget)

    def _call_chat_safe(
        self,
        translator: TranslatorInterface,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int,
        work_priority: int = BACKGROUND,
        response_format: Optional[dict[str, Any]] = None,
    ) -> str:
        """컨텍스트 예산 초과 에러 시 입력을 토큰 예산에 맞춰 단계적으로 축약 재시도합니다."""
        prompt_lines = user_prompt.splitlines()
        attempts = [
            (user_prompt, max_tokens),
            (_fit_lines_to_token_budget(prompt_lines, 340), min(max_tokens, 560)),
            (_fit_lines_to_token_budget(prompt_lines, 240), min(max_tokens, 460)),
        ]
        last_exc: Optional[Exception] = None
        for idx, (prompt_body, tok_budget) in enumerate(attempts):
            try:
                if response_format is not None:
                    try:
                        return translator.complete_chat(
                            system_prompt,
                            prompt_body,
                            max_tokens=tok_budget,
                            work_priority=work_priority,  # type: ignore[call-arg]
                            response_format=response_format,  # type: ignore[call-arg]
                        )
                    except TypeError:
                        pass
                try:
                    return translator.complete_chat(
                        system_prompt,
                        prompt_body,
                        max_tokens=tok_budget,
                        work_priority=work_priority,  # type: ignore[call-arg]
                    )
                except TypeError:
                    return translator.complete_chat(system_prompt, prompt_body, max_tokens=tok_budget)
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                if idx + 1 < len(attempts) and any(tok in msg for tok in ("분할", "context", "token", "length", "exceed")):
                    logger.info("요약 입력 예산 초과 감지로 축약 재시도(%d/%d): %s", idx + 1, len(attempts) - 1, exc)
                    continue
                raise
        if last_exc is not None:
            raise last_exc
        return ""

    def _summarize_with_llm(
        self,
        translator: TranslatorInterface,
        *,
        segments: Sequence[SubtitleSegment],
        media_title: str,
        duration_sec: float,
        target_lang: str,
        chapters: Sequence[dict[str, Any]],
        model_name: str,
        summary_key: str,
        summary_source: str = "translated_subtitles",
        summary_source_label: str = "",
        work_priority: int = BACKGROUND,
        fallback_translator: Optional[TranslatorInterface] = None,
    ) -> VideoSummaryResult:
        eff_dur = max(duration_sec, segments[-1].end_sec if segments else 0.0)
        tgt_base = _normalize_target_lang_base(target_lang)
        tgt_lang_name = resolve_llm_language_name(target_lang, LANGUAGE_MAP, default="Korean")
        clean_title, hashtag_hints = clean_summary_media_title(media_title, fallback="영상 요약 타임라인")
        min_sections, max_sections = compute_target_section_bounds(eff_dur, len(segments), chapters)

        raw_slot_limit = getattr(translator, "max_prompt_token_budget", 1536)
        try:
            slot_limit = int(raw_slot_limit) if raw_slot_limit is not None else 1536
        except (TypeError, ValueError):
            slot_limit = 1536

        use_dual_source = slot_limit >= 2048 and len(segments) <= 120
        lines = self._build_timestamped_lines(
            segments,
            target_lang=target_lang,
            include_dual_source=use_dual_source,
        )
        chap_hint = self._format_chapters_hint(chapters)
        if not chap_hint and slot_limit >= 2048 and len(segments) >= 6:
            topic_buckets = segment_transcript_by_topics(
                segments,
                duration_sec=eff_dur,
                target_lang=target_lang,
                chapters=(),
            )
            if len(topic_buckets) >= 2:
                window_prefix = "구간" if tgt_base == "ko" else "Window"
                chap_hint = "\n".join(
                    f"[{format_timestamp_clock(b_start)}] {window_prefix} {i}"
                    for i, (b_start, _be, _bt, _grp) in enumerate(topic_buckets, start=1)
                )

        chap_trimmed = _fit_lines_to_token_budget(chap_hint.splitlines(), 100) if chap_hint else ""
        header_tokens = 35 + (_estimate_tokens(chap_trimmed) if chap_trimmed else 0)
        if slot_limit >= 3072:
            content_budget = max(1400, 2200 - header_tokens)
            max_out_tokens = 1100
            target_anchors = 60
        elif slot_limit >= 2048:
            content_budget = max(760, 920 - header_tokens)
            max_out_tokens = 800
            target_anchors = 36
        else:
            content_budget = max(410, 520 - header_tokens)
            max_out_tokens = 720
            target_anchors = 26

        fitted_context = self._build_chronological_digest(
            lines,
            token_budget=content_budget,
            target_anchors=target_anchors,
        )
        if use_dual_source and _estimate_tokens(fitted_context) > content_budget:
            lines_compact = self._build_timestamped_lines(segments, target_lang=target_lang, include_dual_source=False)
            fitted_context = self._build_chronological_digest(
                lines_compact,
                token_budget=content_budget,
                target_anchors=target_anchors,
            )

        if tgt_base == "ko":
            reduce_sys = (
                "타임스탬프가 포함된 영상 대본을 자연스러운 한국어 JSON 객체로만 요약하십시오.\n"
                "JSON 스키마:\n"
                "{\n"
                '  "title": "#해시태그 없는 깔끔한 한국어 주제 제목 (입력 제목이 영어여도 한국어로 작성)",\n'
                '  "category": "튜토리얼|강의|리뷰|인터뷰|정보|대화",\n'
                '  "overview": "핵심 용어를 **굵게** 강조한 간결한 2문장 한국어 전체 요약",\n'
                '  "keywords": ["한국어_키워드1", "한국어_키워드2", "한국어_키워드3", "한국어_키워드4"],\n'
                '  "timeline": [\n'
                '    {"start_time": "M:SS", "title": "짧은 한국어 명사구 소제목 (문장 금지)", "summary": "핵심 원리·주장을 **굵게** 강조한 1문장 한국어 요약", "key_points": ["추가 구체 수치·사실 (없으면 [])"]}\n'
                "  ],\n"
                '  "takeaways": ["한국어 핵심 결론 1", "한국어 핵심 결론 2"]\n'
                "}\n"
                f"규칙: 시작부터 끝까지 제공된 타임스탬프만 사용하여 {min_sections}~{max_sections}개의 시간순 주제 구간을 생성하십시오. "
                "짧은 클립을 대사 한 줄씩 쪼개지 마십시오. "
                "구간 말머리(timeline[].title)는 '~요/~다/~네/~하는 경우' 같은 문장 어미 없이 목차형 핵심 명사구 조합으로 작성하십시오. "
                "제목(title)·구간 말머리(timeline[].title)를 포함한 모든 JSON 텍스트 값은 영어 소제목으로 남기지 말고 반드시 자연스러운 한국어로 작성하십시오(고유명사·모델 코드명 제외). "
                "summary는 title 단어를 반복하지 말고, key_points는 summary를 되풀이하지 마십시오(추가 수치·스펙·사례가 없으면 []). "
                "실제 인물/도구명, 수치, 인과관계, 화자의 핵심 관점을 정확히 담으십시오."
            )
            user_parts = [
                f"제목: {clean_title[:80]} | 길이: {format_timestamp_clock(eff_dur)}",
            ]
            if chap_trimmed:
                label = "챕터" if chapters else "주제 구간"
                user_parts.append(f"[{label}]\n{chap_trimmed}")
            user_parts.append(f"[대본]\n{fitted_context}")
        else:
            cat_examples = f"short label in {tgt_lang_name}"
            reduce_sys = (
                f"Summarize the timestamped transcript in natural {tgt_lang_name} as structured JSON ONLY.\n"
                "Schema:\n"
                "{\n"
                f'  "title": "clean main topic title in {tgt_lang_name} without #hashtags",\n'
                f'  "category": "{cat_examples}",\n'
                f'  "overview": "concise 2-sentence dense overview in {tgt_lang_name} (**bold** key terms)",\n'
                '  "keywords": ["tag1", "tag2", "tag3", "tag4"],\n'
                '  "timeline": [\n'
                f'    {{"start_time": "M:SS", "title": "concise noun-phrase heading in {tgt_lang_name} (no full sentence)", "summary": "1 crisp mechanism/claim sentence in {tgt_lang_name} (**bold** key terms)", "key_points": ["distinct fact or [] if none"]}}\n'
                "  ],\n"
                f'  "takeaways": ["insight 1 in {tgt_lang_name}", "insight 2 in {tgt_lang_name}"]\n'
                "}\n"
                f"Rules: Create {min_sections}-{max_sections} chronological topic sections covering start to end using ONLY provided timestamps. "
                "Format every timeline[].title as a compact noun-phrase TOC label (2-6 words), NEVER a conversational or full sentence. "
                f"Write EVERY field value (including title, timeline[].title, overview, keywords, summary, key_points, takeaways) in natural {tgt_lang_name}; do NOT leave English titles or headings when {tgt_lang_name} is not English. "
                "NEVER split short clips line-by-line. Never repeat title words in summary or restate summary in key_points (use [] when no extra concrete spec/number/fact). "
                "Pack real named entities, numbers, causal links, and speaker stance."
            )
            user_parts = [
                f"Title: {clean_title[:80]} | Duration: {format_timestamp_clock(eff_dur)}",
            ]
            if chap_trimmed:
                label = "Chapters" if chapters else "Topic Windows"
                user_parts.append(f"[{label}]\n{chap_trimmed}")
            user_parts.append(f"[Transcript]\n{fitted_context}")
        user_prompt = "\n\n".join(user_parts)

        schema_obj = build_summary_json_schema(min_sections=min_sections, max_sections=max_sections)
        raw_out = self._call_chat_safe(
            translator,
            reduce_sys,
            user_prompt,
            max_tokens=max_out_tokens,
            work_priority=work_priority,
            response_format=schema_obj,
        )
        parsed = _parse_json_object(raw_out)
        if parsed is None:
            parsed = _parse_markdown_timeline_fallback(
                raw_out,
                default_title=clean_title,
                segments=segments,
                duration_sec=eff_dur,
            )
        if parsed is None:
            raise ValueError("LLM 응답에서 요약 타임라인 JSON을 파싱하지 못했습니다.")

        raw_timeline = (
            parsed.get("timeline")
            or parsed.get("sections")
            or parsed.get("chapters")
            or parsed.get("items")
            or []
        )
        min_spacing = 0.0 if (eff_dur <= 15.0 or max_sections <= 1) else max(6.0, eff_dur / float(max_sections + 1.5))
        if chapters and len(chapters) >= 2:
            min_spacing = 0.0
        timeline_items = _normalize_timeline_items(
            raw_timeline,
            segments=segments,
            duration_sec=eff_dur,
            max_sections=max_sections,
            min_spacing_sec=min_spacing if not chapters else None,
        )
        if not timeline_items:
            raise ValueError("유효한 타임라인 구간이 생성되지 않았습니다.")

        keywords = _clean_list_str(parsed.get("keywords"), limit=6)
        if len(keywords) < 3 and hashtag_hints:
            keywords = _clean_list_str(keywords + hashtag_hints, limit=6)
        if not keywords:
            keywords = _extract_top_keywords(
                [item.title + " " + item.summary for item in timeline_items],
                limit=5,
            )
        takeaways = _clean_list_str(parsed.get("takeaways"), limit=4)
        overview = str(parsed.get("overview") or "").strip()
        if not overview:
            overview = f"{clean_title}의 주요 흐름을 {len(timeline_items)}개 핵심 타임라인으로 정리한 요약입니다."
        parsed_title, _ = clean_summary_media_title(str(parsed.get("title") or ""), fallback=clean_title)
        parsed_title = localize_summary_headings(
            translator,
            title=parsed_title,
            items=timeline_items,
            target_lang=target_lang,
            fallback_translator=fallback_translator,
        )
        parsed_title, _ = clean_summary_media_title(parsed_title, fallback=clean_title)

        return VideoSummaryResult(
            summary_key=summary_key,
            title=parsed_title,
            category=str(parsed.get("category") or "AI 요약").strip(),
            overview=overview,
            timeline=timeline_items,
            takeaways=takeaways,
            keywords=keywords,
            target_lang=target_lang,
            generator_mode="ai",
            model_name=model_name,
            segment_count=len(segments),
            duration_sec=eff_dur,
            summary_source=summary_source,
            summary_source_label=summary_source_label,
        )

    def get_cached_summary(
        self,
        *,
        media_identity: str,
        target_lang: str,
        segments: Sequence[SubtitleSegment],
    ) -> Optional[VideoSummaryResult]:
        """캐시에 이미 저장된 요약이 있으면 LLM 호출 없이 즉시 반환합니다."""
        if self._summary_repo is None or not segments:
            return None
        key = compute_summary_key(
            media_identity=media_identity,
            target_lang=target_lang,
            segments=segments,
        )
        return self._summary_repo.get(key)

    def generate_summary(
        self,
        *,
        segments: Sequence[SubtitleSegment],
        media_identity: str,
        media_title: str = "",
        duration_sec: float = 0.0,
        source_lang: str = "auto",
        target_lang: str = "ko",
        translator_backend: str = "llm_local",
        translator_model: Optional[str] = None,
        llm_base_url: Optional[str] = None,
        llm_api_key: Optional[str] = None,
        chapters: Sequence[dict[str, Any]] = (),
        summary_source: str = "translated_subtitles",
        summary_source_label: str = "",
        interactive: bool = False,
        allow_model_swap: bool = True,
        force_refresh: bool = False,
        cache_only: bool = False,
    ) -> dict[str, Any]:
        """완료된 자막 세그먼트(또는 유튜브 원문/자동 CC)에서 체계적 요약 타임라인을 생성하거나 캐시에서 반환합니다."""
        valid_segments = [s for s in segments if _pick_segment_display_text(s, target_lang=target_lang)]
        if not valid_segments:
            raise ValueError("요약할 자막 또는 번역 결과가 아직 없습니다.")

        eff_dur = max(float(duration_sec or 0.0), float(valid_segments[-1].end_sec or 0.0))
        eff_identity = media_identity or media_title or "session"
        summary_key = compute_summary_key(
            media_identity=eff_identity,
            target_lang=target_lang or "ko",
            segments=valid_segments,
            summary_source=summary_source,
        )

        if not force_refresh and self._summary_repo is not None:
            cached = self._summary_repo.get(summary_key)
            if cached is not None:
                self._persist_chapters_from_summary(
                    cached,
                    media_identity=eff_identity,
                    media_title=media_title,
                    only_if_missing=True,
                )
                return {
                    "ok": True,
                    "cached": True,
                    "summary": cached.to_dict(),
                    "chapter_variants": self._list_chapter_variants(eff_identity),
                }

        if cache_only:
            return {
                "ok": True,
                "cached": False,
                "summary": None,
                "chapter_variants": self._list_chapter_variants(eff_identity),
            }

        key_lock = self._get_key_lock(summary_key)
        with key_lock:
            if not force_refresh and self._summary_repo is not None:
                cached = self._summary_repo.get(summary_key)
                if cached is not None:
                    self._persist_chapters_from_summary(
                        cached,
                        media_identity=eff_identity,
                        media_title=media_title,
                        only_if_missing=True,
                    )
                    return {
                        "ok": True,
                        "cached": True,
                        "summary": cached.to_dict(),
                        "chapter_variants": self._list_chapter_variants(eff_identity),
                    }

            translator, model_label, fallback_translator = self._resolve_summary_translator(
                translator_backend=translator_backend,
                translator_model=translator_model,
                llm_base_url=llm_base_url,
                llm_api_key=llm_api_key,
                source_lang=source_lang,
                target_lang=target_lang,
                allow_model_swap=allow_model_swap,
            )

            result: Optional[VideoSummaryResult] = None
            fallback_reason = ""
            if translator is not None:
                try:
                    result = self._summarize_with_llm(
                        translator,
                        segments=valid_segments,
                        media_title=media_title,
                        duration_sec=eff_dur,
                        target_lang=target_lang,
                        chapters=chapters,
                        model_name=model_label,
                        summary_key=summary_key,
                        summary_source=summary_source,
                        summary_source_label=summary_source_label,
                        work_priority=LIVE if interactive else BACKGROUND,
                        fallback_translator=fallback_translator,
                    )
                except Exception as exc:
                    fallback_reason = str(exc)
                    logger.warning("AI 요약 생성 실패로 구간 구조 요약 폴백 적용: %s", exc)
            elif not allow_model_swap and fallback_translator is not None:
                fallback_reason = "실시간 번역 중 모델 교체 병목 방지를 위해 완료 후 AI 정밀 요약으로 업그레이드됩니다."

            if result is None:
                result = _build_extractive_summary(
                    valid_segments,
                    summary_key=summary_key,
                    media_title=media_title,
                    duration_sec=eff_dur,
                    target_lang=target_lang,
                    chapters=chapters,
                    summary_source=summary_source,
                    summary_source_label=summary_source_label,
                    translator=fallback_translator,
                )

            if self._summary_repo is not None:
                # AI 요약은 항상 영구 캐시, extractive 폴백은 AI 재시도 여지를 남기되 일단 캐시 저장 가능
                if result.generator_mode == "ai":
                    self._summary_repo.put(result)
            self._persist_chapters_from_summary(
                result,
                media_identity=eff_identity,
                media_title=media_title,
                only_if_missing=False,
            )

            return {
                "ok": True,
                "cached": False,
                "fallback_reason": fallback_reason,
                "summary": result.to_dict(),
                "chapter_variants": self._list_chapter_variants(eff_identity),
            }
