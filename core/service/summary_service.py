"""번역/자막화 완료 후 체계적인 요약 타임라인을 생성·캐싱하는 서비스.

YouTube AI 요약처럼 타임스탬프 클릭으로 영상 해당 위치에 즉시 이동할 수 있을 뿐 아니라,
영상 전체 개요 · 핵심 키워드 · 단계별 타임라인(구간 제목·요약·세부 포인트) · 핵심 결론까지
체계적으로 구조화하여 제공합니다.
"""

from __future__ import annotations

import concurrent.futures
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
    build_summary_map_json_schema,
    is_lightweight_translation_model,
    is_translation_specialized_model,
    is_translategemma_model,
    resolve_llm_language_name,
)
from core.infra.translation.registry import TranslatorRegistry
from core.infra.translation.scheduling import BACKGROUND, BATCH, LIVE
from core.infra.translation.terminology_ko import correct_korean_translation_calques, is_korean_target_lang
from core.logger import get_logger
from core.runtime_env import wait_for_live_gpu_priority
from core.service.summary_helpers import (
    _MAX_MAP_CHUNKS,
    _REDUCE_NOTES_TOKEN_BUDGET,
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
    extract_enumerated_topic_count,
    format_summary_markdown,
    format_timestamp_clock,
    localize_summary_headings,
    parse_map_chunk_notes,
    parse_timestamp_to_sec,
    segment_transcript_by_topics,
)

logger = get_logger("substream.service.summary")


def _build_summary_source_context(
    media_title: str,
    segments: Sequence[SubtitleSegment],
    result: VideoSummaryResult,
) -> str:
    """요약 용어·오역 보정에 사용할 원문 맥락 문자열을 구성합니다."""
    parts: list[str] = []
    if media_title:
        parts.append(str(media_title).strip())
    for seg in segments[:48]:
        src_t = str(getattr(seg, "source_text", "") or getattr(seg, "text", "") or "").strip()
        if src_t:
            parts.append(src_t)
    for item in result.timeline:
        if item.title:
            parts.append(item.title)
    return " ".join(parts)[:2400]


def _repair_summary_terminology(
    result: VideoSummaryResult,
    *,
    src_context: str,
    source_lang: str,
    target_lang: str,
) -> bool:
    """한국어 AI 요약의 제목·개요·타임라인·결론에 남은 도메인 오역·혼합 문자를 결정적으로 정제합니다."""
    if not is_korean_target_lang(target_lang) or not src_context.strip():
        return False
    changed = False

    def _fix(text: str) -> str:
        nonlocal changed
        clean = str(text or "").strip()
        if not clean:
            return clean
        fixed = correct_korean_translation_calques(
            src_context,
            clean,
            source_lang=source_lang or "en",
            target_lang=target_lang,
            batch_source_context=src_context,
        )
        if fixed and fixed != clean:
            changed = True
            return fixed
        return clean

    result.title = _fix(result.title)
    result.overview = _fix(result.overview)
    for item in result.timeline:
        item.title = _fix(item.title)
        item.summary = _fix(item.summary)
        if item.key_points:
            item.key_points = [_fix(pt) for pt in item.key_points]
    if result.takeaways:
        result.takeaways = [_fix(tk) for tk in result.takeaways]
    if result.keywords:
        result.keywords = [_fix(kw) for kw in result.keywords]
    return changed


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
        slot_limit: int = 1536,
        work_priority: int = BACKGROUND,
        response_format: Optional[dict[str, Any]] = None,
    ) -> str:
        """컨텍스트 예산 초과 에러 시 전 구간 분포를 보존한 채 단계적으로 축약 재시도합니다."""
        prompt_lines = user_prompt.splitlines()
        cur_tokens = _estimate_tokens(user_prompt)
        shrink_1 = max(240, min(int(cur_tokens * 0.72), max(340, slot_limit - _estimate_tokens(system_prompt) - max_tokens - 96)))
        shrink_2 = max(180, int(shrink_1 * 0.72))
        attempts = [
            (user_prompt, max_tokens),
            (_fit_lines_to_token_budget(prompt_lines, shrink_1), min(max_tokens, max(280, int(max_tokens * 0.85)))),
            (_fit_lines_to_token_budget(prompt_lines, shrink_2), min(max_tokens, max(240, int(max_tokens * 0.7)))),
        ]
        last_exc: Optional[Exception] = None
        for idx, (prompt_body, tok_budget) in enumerate(attempts):
            if int(work_priority) >= BATCH:
                # 실시간 재생(긴급 보컬 분리·GPU TTS)이 우선 확보되도록 배경 요약 LLM 호출 직전 짧게 양보
                wait_for_live_gpu_priority(max_wait_sec=1.5)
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

    @staticmethod
    def _clamp_prompt_to_slot(
        system_prompt: str,
        header_blocks: Sequence[str],
        body_lines: Sequence[str],
        *,
        slot_limit: int,
        desired_max_out: int,
    ) -> tuple[str, int]:
        """시스템 프롬프트+사용자 프롬프트+출력 토큰 합이 슬롯 컨텍스트 한도를 넘지 않도록 안전하게 맞춥니다."""
        sys_tokens = _estimate_tokens(system_prompt)
        header_text = "\n\n".join(b for b in header_blocks if b)
        header_tokens = _estimate_tokens(header_text) if header_text else 0
        # 48토큰 여유로 특수 토큰 및 템플릿 오버헤드(+32 등)를 흡수
        body_budget = max(140, int(slot_limit) - sys_tokens - header_tokens - int(desired_max_out) - 48)
        fitted_body = _fit_lines_to_token_budget(body_lines, body_budget)
        user_prompt = "\n\n".join(p for p in (*header_blocks, fitted_body) if p)
        used_prompt = sys_tokens + _estimate_tokens(user_prompt) + 36
        eff_max_out = min(int(desired_max_out), max(220, int(slot_limit) - used_prompt))
        return user_prompt, eff_max_out

    def _map_chunk_topics(
        self,
        translator: TranslatorInterface,
        *,
        chunk_idx: int,
        total_chunks: int,
        chunk_lines: Sequence[str],
        clean_title: str,
        tgt_base: str,
        tgt_lang_name: str,
        slot_limit: int,
        map_max_out: int,
        work_priority: int,
        enumerated_count: Optional[int] = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """장편 대본의 단일 시간순 청크 전체를 읽고 소주제 전환과 핵심 근거를 추출합니다."""
        max_topics = 6 if (enumerated_count and enumerated_count >= 12) else 4
        count_hint_ko = (
            f"\n- 이 영상은 전체 {enumerated_count}가지 항목을 다루므로 구간 내 번호·항목 전환을 하나도 빠뜨리지 마십시오."
            if enumerated_count
            else ""
        )
        count_hint_en = (
            f"\n- This video covers {enumerated_count} listed items; capture every numbered item transition in this chunk."
            if enumerated_count
            else ""
        )
        if tgt_base == "ko":
            map_sys = (
                "당신은 영상 대본 분석가입니다. 주어진 시간순 대본 구간의 모든 내용을 빠짐없이 읽고, "
                "화자가 다루는 **핵심 소주제(트렌드·단계·아이템·논점)**만 시간순 JSON으로 추출하십시오.\n"
                "규칙:\n"
                "- 구간의 요지(chunk_gist)를 1문장(50자 내외)으로 간결히 정리하십시오(전체 주제 수·개요 선언이 있으면 포함).\n"
                f"- 대본의 핵심 소주제 전환(번호 매긴 항목, 새 제품·사례·개념 도입)을 1~{max_topics}개의 topics로 추출하십시오.{count_hint_ko}\n"
                "- 도입부 예고(티저 나열)는 1개 항목으로만 묶고, 스폰서/후원 멘트·구독 요청·끝인사는 제외하십시오.\n"
                "- start_time은 해당 소주제가 본격 시작되는 [M:SS] 타임스탬프를 사용하십시오.\n"
                "- title은 간결한 한국어 명사구로 쓰되 핵심 영문·고유명사는 괄호 병기 가능(예: '한글 주제명(English Term)').\n"
                "- detail은 핵심 요지 1문장(40자 내외)으로 간결히 쓰고 지엽적 숫자·사소한 소품 묘사(예: 차량 연비 등)는 생략하며, facts는 빈 배열 [] 위주로 꼭 필요할 때만 1개 넣으십시오."
            )
            header = [f"영상 제목: {clean_title[:70]} | 구간 {chunk_idx}/{total_chunks}"]
            body_header = "[대본 구간]"
        else:
            map_sys = (
                f"You are a transcript analyst. Read the entire chronological transcript chunk carefully and extract "
                f"substantive subtopics or listed item transitions in natural {tgt_lang_name} as JSON.\n"
                "Rules:\n"
                f"- Summarize chunk_gist in 1 crisp short sentence.{count_hint_en}\n"
                f"- Capture 1-{max_topics} distinct chronological topics without skipping late-chunk transitions.\n"
                "- Group opening teaser previews into 1 intro note; skip sponsor reads, ads, and outro sign-offs.\n"
                "- Use exact [M:SS] start_time, concise noun-phrase title, 1 crisp short detail sentence (skip trivial anecdotes/numbers), and keep facts empty [] unless essential."
            )
            header = [f"Video Title: {clean_title[:70]} | Chunk {chunk_idx}/{total_chunks}"]
            body_header = "[Transcript Chunk]"

        body_lines = [body_header, *chunk_lines]
        user_prompt, eff_out = self._clamp_prompt_to_slot(
            map_sys,
            header,
            body_lines,
            slot_limit=slot_limit,
            desired_max_out=map_max_out,
        )
        map_schema = build_summary_map_json_schema(max_topics=max_topics)
        try:
            raw = self._call_chat_safe(
                translator,
                map_sys,
                user_prompt,
                max_tokens=eff_out,
                slot_limit=slot_limit,
                work_priority=work_priority,
                response_format=map_schema,
            )
            return parse_map_chunk_notes(raw, fallback_lines=chunk_lines)
        except Exception as exc:
            logger.warning("요약 Map 청크(%d/%d) 추출 실패로 원문 대표선 폴백: %s", chunk_idx, total_chunks, exc)
            return parse_map_chunk_notes("", fallback_lines=chunk_lines)

    def _run_map_reduce_notes(
        self,
        translator: TranslatorInterface,
        *,
        lines: Sequence[tuple[float, str]],
        clean_title: str,
        tgt_base: str,
        tgt_lang_name: str,
        slot_limit: int,
        work_priority: int,
        enumerated_count: Optional[int] = None,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """장편 대본 전체를 누락 없이 청크로 분할해 Map 분석을 수행하고 시간순 토픽 노트를 모읍니다."""
        from core.service.summary_helpers import partition_lines_for_map

        raw_lines = [text for _, text in lines]
        if slot_limit >= 3072:
            map_max_out = 1000
            chunk_budget = 1050
        elif slot_limit >= 2048:
            map_max_out = 540
            chunk_budget = 720
        else:
            map_max_out = 360
            chunk_budget = 540

        chunks = partition_lines_for_map(
            raw_lines,
            chunk_token_budget=chunk_budget,
            max_chunks=_MAX_MAP_CHUNKS,
            overlap_lines=1,
        )
        if not chunks:
            return [], []

        parallel_slots = int(getattr(translator, "_active_parallel_groups", getattr(translator, "_parallel_groups", 1)) or 1)
        is_multi_slot = (
            getattr(translator, "translator_id", "") == "openai_compat"
            or (parallel_slots > 1 and len(chunks) > 1)
        )

        results: dict[int, tuple[str, list[dict[str, Any]]]] = {}
        if is_multi_slot:
            max_workers = min(4, len(chunks))
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                fut_map = {
                    pool.submit(
                        self._map_chunk_topics,
                        translator,
                        chunk_idx=idx + 1,
                        total_chunks=len(chunks),
                        chunk_lines=chunk,
                        clean_title=clean_title,
                        tgt_base=tgt_base,
                        tgt_lang_name=tgt_lang_name,
                        slot_limit=slot_limit,
                        map_max_out=map_max_out,
                        work_priority=work_priority,
                        enumerated_count=enumerated_count,
                    ): idx
                    for idx, chunk in enumerate(chunks)
                }
                for fut in concurrent.futures.as_completed(fut_map):
                    idx = fut_map[fut]
                    results[idx] = fut.result()
        else:
            for idx, chunk in enumerate(chunks):
                results[idx] = self._map_chunk_topics(
                    translator,
                    chunk_idx=idx + 1,
                    total_chunks=len(chunks),
                    chunk_lines=chunk,
                    clean_title=clean_title,
                    tgt_base=tgt_base,
                    tgt_lang_name=tgt_lang_name,
                    slot_limit=slot_limit,
                    map_max_out=map_max_out,
                    work_priority=work_priority,
                    enumerated_count=enumerated_count,
                )

        gists: list[str] = []
        all_beats: list[dict[str, Any]] = []
        seen_beat_keys: set[tuple[int, str]] = set()
        for idx in range(len(chunks)):
            gist, beats = results.get(idx, ("", []))
            if gist:
                gists.append(f"- 구간 {idx + 1}: {gist}" if tgt_base == "ko" else f"- Part {idx + 1}: {gist}")
            for b in beats:
                ts_bucket = int(round(float(b.get("start_sec") or 0.0) / 8.0))
                title_key = _norm_dedup_key(str(b.get("title") or ""))[:20]
                dedup_sig = (ts_bucket, title_key)
                if dedup_sig in seen_beat_keys and title_key:
                    continue
                seen_beat_keys.add(dedup_sig)
                all_beats.append(b)
        all_beats.sort(key=lambda b: float(b.get("start_sec") or 0.0))
        return gists, all_beats

    @staticmethod
    def _build_reduce_prompts(
        *,
        tgt_base: str,
        tgt_lang_name: str,
        clean_title: str,
        eff_dur: float,
        min_sections: int,
        max_sections: int,
        chap_trimmed: str,
        gists: Sequence[str],
        beats: Sequence[dict[str, Any]],
        transcript_lines: Sequence[str],
        is_map_reduced: bool,
        enumerated_count: Optional[int] = None,
    ) -> tuple[str, list[str], list[str]]:
        """전역 종합(Reduce) 또는 단일 패스용 시스템 프롬프트, 헤더, 본문 줄 목록을 구성합니다."""
        count_rule_ko = (
            f" 특히 이 영상은 {enumerated_count}가지 항목을 소개하므로 본문의 {enumerated_count}개 항목을 누락 없이 각각 독립 timeline 항목으로 분리하십시오."
            if enumerated_count
            else ""
        )
        count_rule_en = (
            f" Since this video presents {enumerated_count} listed items, separate each of the {enumerated_count} items into its own timeline entry without omitting late items."
            if enumerated_count
            else ""
        )
        if tgt_base == "ko":
            sys_prompt = (
                "타임스탬프가 포함된 영상 대본(또는 구간별 분석 노트)을 읽고, 한눈에 전체 맥락과 핵심 소주제가 파악되도록 "
                "군더더기 없이 간결한 한국어 JSON 객체로 요약하십시오.\n"
                "JSON 스키마:\n"
                "{\n"
                '  "title": "#해시태그 없는 깔끔한 한국어 주제 제목 (입력 제목이 영어여도 한국어로 작성)",\n'
                '  "category": "튜토리얼|강의|리뷰|인터뷰|정보|대화",\n'
                '  "overview": "영상 전체 핵심 주제·결론을 **굵게** 강조한 매우 간결한 1~2문장(공백 포함 95자 이내, UI 2~3줄 분량)",\n'
                '  "keywords": ["한국어_키워드1", "한국어_키워드2", "한국어_키워드3", "한국어_키워드4"],\n'
                '  "takeaways": ["핵심 결론 1 (1문장)", "핵심 결론 2 (1문장)"],\n'
                '  "timeline": [\n'
                '    {"start_time": "M:SS", "title": "짧은 한국어 명사구 소제목 (핵심 영문·원어는 괄호 병기 가능)", "summary": "해당 소주제 핵심 요지만 담은 짧은 1문장(35~45자 내외)", "key_points": []}\n'
                "  ]\n"
                "}\n"
                f"필수 규칙:\n"
                f"1. 시작부터 끝({format_timestamp_clock(eff_dur)})까지 전 구간을 균형 있게 다루며 {min_sections}~{max_sections}개의 실질 소주제 구간을 생성하십시오.{count_rule_ko}\n"
                "2. 초반 목차 예고(예: 'N가지 소개')는 overview에 녹이고 별도 구간으로 빼지 마십시오. 스폰서·후원 감사·구독 유도·끝인사는 timeline에서 제외하십시오.\n"
                "3. timeline[].title은 '~요/~다/~네/~하는 경우' 같은 문장 어미 없이 목차형 명사구로 작성하십시오. "
                "핵심 원어·트렌드명이 중요할 때는 '한글 주제명(English Term)' 형식으로 괄호 병기할 수 있습니다.\n"
                "4. summary는 한 줄에 읽히도록 35~45자 내외의 핵심 1문장으로만 쓰고, 지엽적인 숫자·소품 묘사(예: 차량 연비, 사소한 잡담)는 넣지 마십시오.\n"
                "5. key_points는 원칙적으로 빈 배열 []로 두십시오(상세 모드용 핵심 수치·비교 1개가 꼭 필요할 때만 최대 1개).\n"
                "6. overview는 반드시 공백 포함 95자 이내의 1~2문장으로 압축하고, takeaways는 1~2개의 핵심 결론을 작성하십시오."
            )
            headers = [f"제목: {clean_title[:80]} | 길이: {format_timestamp_clock(eff_dur)}"]
            if chap_trimmed:
                headers.append(f"[공식 챕터]\n{chap_trimmed}")
            if is_map_reduced:
                body_lines: list[str] = []
                if gists:
                    body_lines.append("[구간별 전체 흐름]")
                    body_lines.extend(gists)
                body_lines.append("[시간순 세부 소주제·근거 노트]")
                for b in beats:
                    ts = b.get("start_time") or format_timestamp_clock(float(b.get("start_sec") or 0.0))
                    facts_str = f" | 근거: {', '.join(b['facts'])}" if b.get("facts") else ""
                    body_lines.append(f"[{ts}] {b.get('title', '')}: {b.get('detail', '')}{facts_str}")
            else:
                body_lines = ["[전체 대본]", *transcript_lines]
        else:
            sys_prompt = (
                f"Synthesize the timestamped transcript (or chronological topic notes) into a crisp, scannable {tgt_lang_name} JSON summary.\n"
                "Schema:\n"
                "{\n"
                f'  "title": "clean main topic title in {tgt_lang_name} without #hashtags",\n'
                f'  "category": "short category label in {tgt_lang_name}",\n'
                f'  "overview": "ultra-concise 1-2 sentence overview in {tgt_lang_name} (<= 22 words, **bold** key terms)",\n'
                '  "keywords": ["tag1", "tag2", "tag3", "tag4"],\n'
                f'  "takeaways": ["overarching conclusion 1 in {tgt_lang_name}", "conclusion 2 in {tgt_lang_name}"],\n'
                '  "timeline": [\n'
                f'    {{"start_time": "M:SS", "title": "concise noun-phrase TOC heading in {tgt_lang_name}", "summary": "1 crisp short takeaway sentence in {tgt_lang_name} (<= 14 words)", "key_points": []}}\n'
                "  ]\n"
                "}\n"
                f"Rules:\n"
                f"1. Cover the ENTIRE video evenly from start to {format_timestamp_clock(eff_dur)} with {min_sections}-{max_sections} substantive subtopic sections.{count_rule_en}\n"
                "2. Roll opening teaser lists into overview instead of extra timeline cards, and skip sponsor reads, subscribe calls, and outro sign-offs.\n"
                f"3. Format timeline[].title as a compact noun-phrase TOC label (2-6 words), NEVER a full sentence, in natural {tgt_lang_name}.\n"
                "4. Keep each summary to 1 short scannable sentence without trivial anecdotes/numbers, and keep key_points as [] unless 1 essential concrete stat is needed."
            )
            headers = [f"Title: {clean_title[:80]} | Duration: {format_timestamp_clock(eff_dur)}"]
            if chap_trimmed:
                headers.append(f"[Official Chapters]\n{chap_trimmed}")
            if is_map_reduced:
                body_lines = []
                if gists:
                    body_lines.append("[Section Flow]")
                    body_lines.extend(gists)
                body_lines.append("[Chronological Subtopic Notes]")
                for b in beats:
                    ts = b.get("start_time") or format_timestamp_clock(float(b.get("start_sec") or 0.0))
                    facts_str = f" | Facts: {', '.join(b['facts'])}" if b.get("facts") else ""
                    body_lines.append(f"[{ts}] {b.get('title', '')}: {b.get('detail', '')}{facts_str}")
            else:
                body_lines = ["[Full Transcript]", *transcript_lines]
        return sys_prompt, headers, body_lines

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

        raw_slot_limit = getattr(translator, "max_prompt_token_budget", 1536)
        try:
            slot_limit = max(512, int(raw_slot_limit) if raw_slot_limit is not None else 1536)
        except (TypeError, ValueError):
            slot_limit = 1536

        compact_lines = self._build_timestamped_lines(
            segments,
            target_lang=target_lang,
            include_dual_source=False,
        )
        enumerated_count = extract_enumerated_topic_count(
            clean_title,
            [t for _, t in compact_lines[:18]],
        )
        min_sections, max_sections = compute_target_section_bounds(
            eff_dur,
            len(segments),
            chapters,
            enumerated_count=enumerated_count,
        )

        use_dual_source = slot_limit >= 2048 and len(segments) <= 120
        lines = (
            self._build_timestamped_lines(segments, target_lang=target_lang, include_dual_source=True)
            if use_dual_source
            else compact_lines
        )

        # 실제 유튜브 공식 챕터가 있을 때만 [공식 챕터] 힌트를 제공 (기계적 window 분할 주입으로 인한 토픽 왜곡 방지)
        chap_hint = self._format_chapters_hint(chapters)
        chap_trimmed = _fit_lines_to_token_budget(chap_hint.splitlines(), 140) if chap_hint else ""

        if slot_limit >= 3072:
            reduce_max_out = 1500
        elif slot_limit >= 2048:
            reduce_max_out = 920
        else:
            reduce_max_out = 580

        # 전체 대본이 단일 패스 예산(슬롯 - 출력예산 - 시스템/헤더 오버헤드)에 온전히 들어가면 1회 추론,
        # 초과 시 전 구간을 청크로 누락 없이 읽는 계층적 Map-Reduce 실행
        single_pass_input_budget = max(320, slot_limit - reduce_max_out - 460)
        full_tokens = _estimate_tokens("\n".join(t for _, t in lines))
        if use_dual_source and full_tokens > single_pass_input_budget:
            lines = compact_lines
            full_tokens = _estimate_tokens("\n".join(t for _, t in lines))

        gists: list[str] = []
        beats: list[dict[str, Any]] = []
        is_map_reduced = False
        if full_tokens > single_pass_input_budget and len(lines) >= 8:
            gists, beats = self._run_map_reduce_notes(
                translator,
                lines=lines,
                clean_title=clean_title,
                tgt_base=tgt_base,
                tgt_lang_name=tgt_lang_name,
                slot_limit=slot_limit,
                work_priority=work_priority,
                enumerated_count=enumerated_count,
            )
            if beats:
                is_map_reduced = True
                if slot_limit >= 3072:
                    reduce_max_out = 1750
                if not chapters and eff_dur > 60.0:
                    if enumerated_count is not None:
                        # 제목·도입에서 감지된 명시적 항목 수(예: 7가지, 20가지)와 Map 발견 노트를 반영해 유연하게 상·하한 보정
                        max_sections = min(28, max(max_sections, min(28, len(beats))))
                        min_sections = min(max_sections, max(min_sections, min(len(beats), enumerated_count)))
                    else:
                        # 일반 서사형 영상은 지나친 세분화 대신 핵심 소주제(최대 10구간)로 군더더기 없이 정리
                        max_sections = min(10, max(max_sections, min(10, len(beats))))
                        min_sections = min(max_sections, max(min_sections, min(len(beats), 6 if eff_dur >= 360.0 else 4)))

        reduce_sys, headers, body_lines = self._build_reduce_prompts(
            tgt_base=tgt_base,
            tgt_lang_name=tgt_lang_name,
            clean_title=clean_title,
            eff_dur=eff_dur,
            min_sections=min_sections,
            max_sections=max_sections,
            chap_trimmed=chap_trimmed,
            gists=gists,
            beats=beats,
            transcript_lines=[t for _, t in lines],
            is_map_reduced=is_map_reduced,
            enumerated_count=enumerated_count,
        )
        user_prompt, eff_reduce_out = self._clamp_prompt_to_slot(
            reduce_sys,
            headers,
            body_lines,
            slot_limit=slot_limit,
            desired_max_out=reduce_max_out,
        )

        schema_obj = build_summary_json_schema(min_sections=min_sections, max_sections=max_sections)
        raw_out = self._call_chat_safe(
            translator,
            reduce_sys,
            user_prompt,
            max_tokens=eff_reduce_out,
            slot_limit=slot_limit,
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
        # 40초 내외 소주제(예: 10가지 트렌드)가 과도하게 병합되지 않도록 최소 간격을 18초 이내로 제한
        if eff_dur <= 15.0 or max_sections <= 1:
            min_spacing = 0.0
        elif chapters and len(chapters) >= 2:
            min_spacing = 0.0
        elif enumerated_count is not None and enumerated_count >= 10:
            min_spacing = min(10.0, max(4.0, eff_dur / float(max_sections * 2.5)))
        elif eff_dur <= 60.0:
            min_spacing = min(12.0, max(5.0, eff_dur / float(max_sections + 1.5)))
        else:
            min_spacing = min(18.0, max(6.0, eff_dur / float(max_sections * 3.0)))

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
        overview = str(parsed.get("overview") or "").strip()
        if not overview:
            overview = f"{clean_title}의 주요 흐름을 {len(timeline_items)}개 핵심 타임라인으로 정리한 요약입니다."
        takeaways = _clean_list_str(parsed.get("takeaways"), limit=4)
        if not takeaways:
            # JSON 잘림 등으로 takeaways가 비었을 때 마지막 구간·개요 기반으로 보강
            if len(timeline_items) >= 2 and timeline_items[-1].summary:
                takeaways = [timeline_items[-1].summary]
            elif overview:
                takeaways = [overview]
        parsed_title, _ = clean_summary_media_title(str(parsed.get("title") or ""), fallback=clean_title)
        parsed_title = localize_summary_headings(
            translator,
            title=parsed_title,
            items=timeline_items,
            target_lang=target_lang,
            fallback_translator=fallback_translator,
        )
        parsed_title, _ = clean_summary_media_title(parsed_title, fallback=clean_title)

        res = VideoSummaryResult(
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
        return res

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
        cached = self._summary_repo.get(key)
        if cached is not None:
            src_ctx = _build_summary_source_context("", segments, cached)
            if _repair_summary_terminology(cached, src_context=src_ctx, source_lang="en", target_lang=target_lang):
                self._summary_repo.put(cached)
        return cached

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
                src_ctx = _build_summary_source_context(media_title, valid_segments, cached)
                repaired = _repair_summary_terminology(
                    cached,
                    src_context=src_ctx,
                    source_lang=source_lang,
                    target_lang=target_lang,
                )
                if repaired:
                    self._summary_repo.put(cached)
                self._persist_chapters_from_summary(
                    cached,
                    media_identity=eff_identity,
                    media_title=media_title,
                    only_if_missing=not repaired,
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

            _repair_summary_terminology(
                result,
                src_context=_build_summary_source_context(media_title, valid_segments, result),
                source_lang=source_lang,
                target_lang=target_lang,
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
