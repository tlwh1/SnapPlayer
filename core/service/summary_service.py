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
    is_lightweight_translation_model,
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
    compute_summary_key,
    format_summary_markdown,
    format_timestamp_clock,
    parse_timestamp_to_sec,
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
        has_local_model_fn: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self._settings = settings
        self._translator_registry = translator_registry
        self._summary_repo = summary_repo
        self._has_local_model_fn = has_local_model_fn
        self._inflight_guard = threading.Lock()
        self._inflight_locks: dict[str, threading.Lock] = {}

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
            # 원문만 표시/한국어 세션에서도 로컬 LLM이 이미 설치돼 있으면 AI 요약 활용
            default_local = self._settings.default_local_llm_model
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

        # TranslateGemma / 초경량 번역 특화 모델은 자유 JSON 요약 지시 추종이 약하므로
        # 실시간 스트리밍 중이 아닐 때(완료 후 등) 로컬 일반 Instruct 모델(Gemma-3 12B)로 전환해 AI 요약 생성.
        # 반면 실시간 스트리밍 중에는 모델 언로드/재로드 핑퐁(병목)을 막기 위해 active_translator 번역 폴백으로 <1초 응답.
        if (
            backend == "llm_local"
            and (is_translategemma_model(active_label) or is_lightweight_translation_model(active_label))
        ):
            if not allow_model_swap:
                return None, active_label, active_translator
            if self._has_local_model_fn is not None:
                instruct_default = self._settings.default_local_llm_model
                if (
                    instruct_default
                    and instruct_default.strip().lower() != active_label.strip().lower()
                    and not is_translategemma_model(instruct_default)
                    and not is_lightweight_translation_model(instruct_default)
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
    ) -> list[tuple[float, str]]:
        lines: list[tuple[float, str]] = []
        for seg in segments:
            text = _pick_segment_display_text(seg, target_lang=target_lang)
            if not text:
                continue
            compact = re.sub(r"\s+", " ", text).strip()
            if not compact:
                continue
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
    ) -> VideoSummaryResult:
        lines = self._build_timestamped_lines(segments, target_lang=target_lang)
        eff_dur = max(duration_sec, segments[-1].end_sec if segments else 0.0)
        tgt_lang_name = resolve_llm_language_name(target_lang, LANGUAGE_MAP, default="Korean")
        chap_hint = self._format_chapters_hint(chapters)

        chap_trimmed = _fit_lines_to_token_budget(chap_hint.splitlines(), 75) if chap_hint else ""
        header_tokens = 30 + (_estimate_tokens(chap_trimmed) if chap_trimmed else 0)
        content_budget = max(440, 560 - header_tokens)
        fitted_context = self._build_chronological_digest(
            lines,
            token_budget=content_budget,
            target_anchors=26,
        )

        cat_examples = (
            "튜토리얼|강의|리뷰|인터뷰|정보|대화"
            if _normalize_target_lang_base(target_lang) == "ko"
            else f"short label in {tgt_lang_name}"
        )
        reduce_sys = (
            f"Summarize the timestamped transcript directly in natural {tgt_lang_name} as structured JSON. "
            "Output ONLY valid JSON:\n"
            "{\n"
            '  "title": "main topic title",\n'
            f'  "category": "{cat_examples}",\n'
            '  "overview": "concise 2-sentence overview (**bold** key terms)",\n'
            '  "keywords": ["tag1", "tag2", "tag3", "tag4"],\n'
            '  "timeline": [\n'
            '    {"start_time": "M:SS", "title": "subtopic title", "summary": "1 crisp sentence (**bold** key terms)", "key_points": ["short bullet"]}\n'
            "  ],\n"
            '  "takeaways": ["insight 1", "insight 2"]\n'
            "}\n"
            "Create 4-6 chronological subtopics covering start to end evenly using ONLY provided timestamps. "
            "Reflect the speaker's actual stance (distinguish claims the speaker criticizes from what they endorse). Keep each field concise."
        )

        user_parts = [
            f"Title: {(media_title or 'Video')[:80]} | Duration: {format_timestamp_clock(eff_dur)}",
        ]
        if chap_trimmed:
            user_parts.append(f"[Chapters]\n{chap_trimmed}")
        user_parts.append(f"[Transcript]\n{fitted_context}")
        user_prompt = "\n\n".join(user_parts)

        raw_out = self._call_chat_safe(
            translator,
            reduce_sys,
            user_prompt,
            max_tokens=720,
            work_priority=work_priority,
        )
        parsed = _parse_json_object(raw_out)
        if parsed is None:
            parsed = _parse_markdown_timeline_fallback(
                raw_out,
                default_title=media_title or "영상 요약 타임라인",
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
        timeline_items = _normalize_timeline_items(
            raw_timeline,
            segments=segments,
            duration_sec=eff_dur,
        )
        if not timeline_items:
            raise ValueError("유효한 타임라인 구간이 생성되지 않았습니다.")

        keywords = _clean_list_str(parsed.get("keywords"), limit=6)
        if not keywords:
            keywords = _extract_top_keywords(
                [item.title + " " + item.summary for item in timeline_items],
                limit=5,
            )
        takeaways = _clean_list_str(parsed.get("takeaways"), limit=4)
        overview = str(parsed.get("overview") or "").strip()
        if not overview:
            overview = f"{media_title or '이 영상'}의 주요 흐름을 {len(timeline_items)}개 핵심 타임라인으로 정리한 요약입니다."

        return VideoSummaryResult(
            summary_key=summary_key,
            title=str(parsed.get("title") or media_title or "영상 요약 타임라인").strip(),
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
        summary_key = compute_summary_key(
            media_identity=media_identity or media_title or "session",
            target_lang=target_lang or "ko",
            segments=valid_segments,
            summary_source=summary_source,
        )

        if not force_refresh and self._summary_repo is not None:
            cached = self._summary_repo.get(summary_key)
            if cached is not None:
                return {
                    "ok": True,
                    "cached": True,
                    "summary": cached.to_dict(),
                }

        if cache_only:
            return {
                "ok": True,
                "cached": False,
                "summary": None,
            }

        key_lock = self._get_key_lock(summary_key)
        with key_lock:
            if not force_refresh and self._summary_repo is not None:
                cached = self._summary_repo.get(summary_key)
                if cached is not None:
                    return {
                        "ok": True,
                        "cached": True,
                        "summary": cached.to_dict(),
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

            return {
                "ok": True,
                "cached": False,
                "fallback_reason": fallback_reason,
                "summary": result.to_dict(),
            }
