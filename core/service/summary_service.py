"""번역/자막화 완료 후 체계적인 요약 타임라인을 생성·캐싱하는 서비스.

YouTube AI 요약처럼 타임스탬프 클릭으로 영상 해당 위치에 즉시 이동할 수 있을 뿐 아니라,
영상 전체 개요 · 핵심 키워드 · 단계별 타임라인(구간 제목·요약·세부 포인트) · 핵심 결론까지
체계적으로 구조화하여 제공합니다.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from config import LANGUAGE_MAP, AppSettings
from core.domain.interfaces import SummaryRepositoryInterface, TranslatorInterface
from core.domain.models import (
    PipelineOptions,
    SubtitleSegment,
    TimelineSummaryItem,
    VideoSummaryResult,
)
from core.infra.translation.prompt_utils import resolve_llm_language_name
from core.infra.translation.registry import TranslatorRegistry
from core.logger import get_logger

logger = get_logger("substream.service.summary")

_JSON_OBJECT_RE = re.compile(r"\{[\s\S]*\}")
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_TIMESTAMP_RE = re.compile(r"(?<!\d)(\d{1,2}:[0-5]\d(?::[0-5]\d)?)(?!\d)")
_NUMBERED_TIMELINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*|\d+[.)]\s*)?(?:\*\*)?(.+?)(?:\*\*)?\s*[\(\[]\s*(\d{1,2}:[0-5]\d(?::[0-5]\d)?)\s*[\)\]]\s*[:：\-]?\s*(.*)$"
)
_WORD_TOKEN_RE = re.compile(r"[가-힣]{2,}|[A-Za-z][A-Za-z0-9_-]{2,}")

_STOPWORDS = frozenset(
    {
        "그리고", "그러나", "하지만", "그래서", "그런데", "이것", "저것", "그것", "여기", "거기",
        "이제", "지금", "오늘", "정말", "진짜", "매우", "아주", "약간", "조금", "우리", "여러분",
        "하는", "있는", "없는", "되는", "같은", "이런", "그런", "어떤", "모든", "대해", "통해",
        "위해", "때문", "정도", "부분", "경우", "가지", "하나", "방법", "사용", "영상", "설명",
        "the", "and", "for", "that", "this", "with", "you", "are", "from", "have", "not", "but",
        "what", "when", "where", "how", "why", "can", "will", "just", "like", "very", "more",
    }
)

_SINGLE_PASS_CHAR_LIMIT = 2200
_MAP_CHUNK_CHAR_LIMIT = 1550
_MAX_MAP_CHUNKS = 8


def format_timestamp_clock(seconds: float) -> str:
    """초 단위 시각을 `M:SS` 또는 `H:MM:SS` 문자열로 포맷합니다."""
    total = max(0, int(round(float(seconds or 0.0))))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def parse_timestamp_to_sec(value: Any) -> Optional[float]:
    """숫자 또는 `MM:SS` / `HH:MM:SS` 타임스탬프를 초 단위 float로 파싱합니다."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return max(0.0, num) if num >= 0 else None
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return max(0.0, float(text))
    match = _TIMESTAMP_RE.search(text)
    if not match:
        return None
    parts = [int(p) for p in match.group(1).split(":")]
    if len(parts) == 2:
        return float(parts[0] * 60 + parts[1])
    if len(parts) == 3:
        return float(parts[0] * 3600 + parts[1] * 60 + parts[2])
    return None


def compute_summary_key(
    *,
    media_identity: str,
    target_lang: str,
    segments: Sequence[SubtitleSegment],
    summary_source: str = "translated_subtitles",
) -> str:
    """미디어 식별자·목표 언어·자막 출처·자막 내용 기반 고유 요약 캐시 키를 생성합니다."""
    hasher = hashlib.sha256()
    hasher.update(b"summary-v2|")
    hasher.update(str(summary_source or "translated_subtitles").strip().lower().encode("utf-8"))
    hasher.update(b"|")
    hasher.update(str(media_identity or "").strip().lower().encode("utf-8"))
    hasher.update(b"|")
    hasher.update(str(target_lang or "ko").strip().lower().encode("utf-8"))
    hasher.update(b"|")
    for seg in segments:
        txt = _pick_segment_display_text(seg)
        if not txt:
            continue
        line = f"{round(float(seg.start_sec or 0.0), 1)}:{txt}\n"
        hasher.update(line.encode("utf-8"))
    return hasher.hexdigest()


def _pick_segment_display_text(seg: SubtitleSegment) -> str:
    """번역문이 있으면 우선 사용하고, 미완료 플레이스홀더나 공백이면 원문을 반환합니다."""
    tr = str(getattr(seg, "translated_text", "") or "").strip()
    if tr and tr != "(번역 대기 중...)":
        return tr
    return str(getattr(seg, "source_text", "") or "").strip()


def format_summary_markdown(summary: VideoSummaryResult) -> str:
    """요약 타임라인 결과를 복사·다운로드 가능한 마크다운 문서로 직렬화합니다."""
    lines: list[str] = []
    heading = summary.title or "영상 요약 타임라인"
    lines.append(f"# {heading}")
    if summary.category:
        src_note = f" | 출처: {summary.summary_source_label}" if summary.summary_source_label else ""
        lines.append(f"- 분류: {summary.category} | 길이: {format_timestamp_clock(summary.duration_sec)}{src_note}")
    if summary.overview:
        lines.append("")
        lines.append("## 전체 개요")
        lines.append(summary.overview)
    if summary.keywords:
        lines.append("")
        lines.append("핵심 키워드: " + " ".join(f"`#{kw}`" for kw in summary.keywords))
    if summary.timeline:
        lines.append("")
        lines.append("## 타임라인 요약")
        for item in summary.timeline:
            ts = format_timestamp_clock(item.start_sec)
            end_ts = format_timestamp_clock(item.end_sec)
            range_str = f"{ts} ~ {end_ts}" if item.end_sec > item.start_sec + 1.0 else ts
            lines.append(f"{item.index}. **{item.title}** ({range_str}): {item.summary}")
            for pt in item.key_points:
                lines.append(f"   - {pt}")
    if summary.takeaways:
        lines.append("")
        lines.append("## 핵심 결론 및 인사이트")
        for tk in summary.takeaways:
            lines.append(f"- {tk}")
    return "\n".join(lines).strip() + "\n"


def _strip_json_fences(raw: str) -> str:
    cleaned = _CODE_FENCE_RE.sub("", (raw or "").strip()).strip()
    return cleaned


def _parse_json_object(raw: str) -> Optional[dict[str, Any]]:
    cleaned = _strip_json_fences(raw)
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    match = _JSON_OBJECT_RE.search(cleaned)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _clean_list_str(raw: Any, *, limit: int = 8) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        txt = str(item or "").strip().lstrip("-•* ").strip()
        if not txt:
            continue
        low = txt.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(txt)
        if len(out) >= limit:
            break
    return out


def _snap_timestamp(
    sec: float,
    segments: Sequence[SubtitleSegment],
    duration_sec: float,
) -> float:
    """LLM이 생성한 타임스탬프를 실제 자막 구간 범위 및 최근접 자막 시작 시각으로 보정합니다."""
    clamped = max(0.0, float(sec))
    if duration_sec > 0:
        clamped = min(clamped, max(0.0, duration_sec - 0.5))
    if not segments:
        return round(clamped, 2)
    nearest = min(segments, key=lambda s: abs(float(s.start_sec) - clamped))
    if abs(float(nearest.start_sec) - clamped) <= 12.0:
        return round(max(0.0, float(nearest.start_sec)), 2)
    return round(clamped, 2)


def _normalize_timeline_items(
    raw_items: list[dict[str, Any]],
    *,
    segments: Sequence[SubtitleSegment],
    duration_sec: float,
) -> list[TimelineSummaryItem]:
    parsed_items: list[TimelineSummaryItem] = []
    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            continue
        raw_start = (
            item.get("start_sec")
            if item.get("start_sec") is not None
            else item.get("start_time") or item.get("timestamp") or item.get("time")
        )
        start_sec = parse_timestamp_to_sec(raw_start)
        if start_sec is None:
            continue
        snapped_start = _snap_timestamp(start_sec, segments, duration_sec)
        title = str(item.get("title") or item.get("heading") or f"구간 {idx}").strip()
        summary = str(item.get("summary") or item.get("description") or "").strip()
        if not title and not summary:
            continue
        points = _clean_list_str(item.get("key_points") or item.get("points") or [], limit=4)
        parsed_items.append(
            TimelineSummaryItem(
                index=idx,
                start_sec=snapped_start,
                end_sec=snapped_start,
                title=title,
                summary=summary,
                key_points=points,
            )
        )

    parsed_items.sort(key=lambda x: x.start_sec)
    deduped: list[TimelineSummaryItem] = []
    for item in parsed_items:
        if deduped and abs(item.start_sec - deduped[-1].start_sec) < 3.0 and item.title == deduped[-1].title:
            continue
        deduped.append(item)

    max_end = max(duration_sec, segments[-1].end_sec if segments else 0.0)
    for i, item in enumerate(deduped):
        item.index = i + 1
        if i + 1 < len(deduped):
            item.end_sec = round(max(item.start_sec, deduped[i + 1].start_sec), 2)
        else:
            item.end_sec = round(max(item.start_sec, max_end), 2)
    return deduped


def _parse_markdown_timeline_fallback(
    raw_text: str,
    *,
    default_title: str,
    segments: Sequence[SubtitleSegment],
    duration_sec: float,
) -> Optional[dict[str, Any]]:
    """JSON 출력에 실패한 소형 모델의 마크다운/번호형 타임라인 응답을 구조화 파싱합니다."""
    raw_items: list[dict[str, Any]] = []
    overview_lines: list[str] = []
    for line in (raw_text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        m = _NUMBERED_TIMELINE_RE.match(s)
        if m:
            title_part, ts_str, desc_part = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
            ts_sec = parse_timestamp_to_sec(ts_str)
            if ts_sec is not None:
                raw_items.append(
                    {
                        "start_sec": ts_sec,
                        "title": title_part.strip(":- "),
                        "summary": desc_part,
                        "key_points": [],
                    }
                )
                continue
        if not raw_items and not s.startswith("#"):
            overview_lines.append(s)

    if not raw_items:
        return None
    return {
        "title": default_title,
        "category": "영상 요약",
        "overview": " ".join(overview_lines[:3]).strip(),
        "keywords": [],
        "timeline": raw_items,
        "takeaways": [],
    }


def _extract_top_keywords(texts: Sequence[str], *, limit: int = 6) -> list[str]:
    counts: Counter[str] = Counter()
    for text in texts:
        for tok in _WORD_TOKEN_RE.findall(text or ""):
            norm = tok.strip()
            low = norm.lower()
            if low in _STOPWORDS or len(norm) < 2:
                continue
            counts[norm] += 1
    return [word for word, _ in counts.most_common(limit)]


def _build_extractive_summary(
    segments: Sequence[SubtitleSegment],
    *,
    summary_key: str,
    media_title: str,
    duration_sec: float,
    target_lang: str,
    chapters: Sequence[dict[str, Any]] = (),
    summary_source: str = "translated_subtitles",
    summary_source_label: str = "",
) -> VideoSummaryResult:
    """LLM 미사용(passthrough) 또는 추론 불가 환경에서 구간 기반 구조화 요약을 생성합니다."""
    valid_segs = [s for s in segments if _pick_segment_display_text(s)]
    eff_dur = max(duration_sec, valid_segs[-1].end_sec if valid_segs else 0.0)
    clean_title = (media_title or "").strip() or "영상 요약 타임라인"

    if not valid_segs:
        return VideoSummaryResult(
            summary_key=summary_key,
            title=clean_title,
            category="구간 요약",
            overview="요약할 자막 세그먼트가 없습니다.",
            timeline=[],
            takeaways=[],
            keywords=[],
            target_lang=target_lang,
            generator_mode="extractive",
            model_name="structural-fallback",
            segment_count=0,
            duration_sec=eff_dur,
        )

    buckets: list[tuple[float, float, str, list[SubtitleSegment]]] = []
    clean_chapters = [
        {
            "start_sec": max(0.0, float(ch.get("start_sec") or 0.0)),
            "title": str(ch.get("translated_title") or ch.get("title") or "").strip(),
        }
        for ch in (chapters or [])
        if isinstance(ch, dict) and str(ch.get("translated_title") or ch.get("title") or "").strip()
    ]
    clean_chapters.sort(key=lambda c: c["start_sec"])

    if len(clean_chapters) >= 2:
        for i, ch in enumerate(clean_chapters):
            start_s = ch["start_sec"]
            end_s = clean_chapters[i + 1]["start_sec"] if i + 1 < len(clean_chapters) else eff_dur + 1.0
            grp = [s for s in valid_segs if start_s - 0.5 <= s.start_sec < end_s]
            if grp:
                buckets.append((start_s, min(eff_dur, end_s), ch["title"], grp))
    else:
        target_buckets = min(6, max(2, (len(valid_segs) + 7) // 8))
        if len(valid_segs) <= 4:
            target_buckets = len(valid_segs)
        chunk_len = max(1, (len(valid_segs) + target_buckets - 1) // target_buckets)
        for idx in range(0, len(valid_segs), chunk_len):
            grp = valid_segs[idx : idx + chunk_len]
            if not grp:
                continue
            start_s = float(grp[0].start_sec)
            end_s = float(grp[-1].end_sec)
            buckets.append((start_s, end_s, "", grp))

    timeline: list[TimelineSummaryItem] = []
    all_texts = [_pick_segment_display_text(s) for s in valid_segs]
    keywords = _extract_top_keywords(all_texts, limit=6)

    for idx, (b_start, b_end, preset_title, grp) in enumerate(buckets, start=1):
        grp_texts = [_pick_segment_display_text(s) for s in grp]
        lead = grp_texts[0]
        sec_title = preset_title or (lead[:34] + ("..." if len(lead) > 34 else ""))
        summary_body = " ".join(grp_texts[:2])
        if len(summary_body) > 150:
            summary_body = summary_body[:147].rstrip() + "..."
        points: list[str] = []
        if len(grp_texts) >= 3:
            mid = grp_texts[len(grp_texts) // 2]
            if mid not in summary_body:
                points.append(mid[:110] + ("..." if len(mid) > 110 else ""))
        if len(grp_texts) >= 4:
            tail = grp_texts[-1]
            if tail not in summary_body and tail not in points:
                points.append(tail[:110] + ("..." if len(tail) > 110 else ""))
        timeline.append(
            TimelineSummaryItem(
                index=idx,
                start_sec=round(b_start, 2),
                end_sec=round(max(b_start, b_end), 2),
                title=sec_title,
                summary=summary_body,
                key_points=points,
            )
        )

    first_line = all_texts[0]
    last_line = all_texts[-1]
    overview = (
        f"총 {len(valid_segs)}개 자막({format_timestamp_clock(eff_dur)})을 "
        f"{len(timeline)}개 구간으로 정리한 타임라인 요약입니다. "
        f"초반에는 \"{first_line[:60]}{'...' if len(first_line) > 60 else ''}\" 내용으로 시작합니다."
    )
    takeaways = [
        f"총 {len(timeline)}개 타임라인 구간 클릭으로 해당 장면으로 즉시 이동할 수 있습니다.",
    ]
    if last_line and last_line != first_line:
        takeaways.append(f"후반 마무리: {last_line[:90]}{'...' if len(last_line) > 90 else ''}")

    return VideoSummaryResult(
        summary_key=summary_key,
        title=clean_title,
        category="구간 구조 요약",
        overview=overview,
        timeline=timeline,
        takeaways=takeaways,
        keywords=keywords,
        target_lang=target_lang,
        generator_mode="extractive",
        model_name="structural-fallback",
        segment_count=len(valid_segs),
        duration_sec=eff_dur,
        summary_source=summary_source,
        summary_source_label=summary_source_label,
    )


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
    ) -> tuple[Optional[TranslatorInterface], str]:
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
                return None, ""

        options = PipelineOptions(
            video_path=Path("summary_context.mp4"),
            source_lang=source_lang or "auto",
            target_lang=target_lang or "ko",
            translator_backend=backend,
            translator_model=effective_model or None,
            llm_base_url=llm_base_url or None,
            llm_api_key=llm_api_key or None,
        )
        try:
            translator = self._translator_registry.get_translator(options)
        except Exception as exc:
            logger.warning("요약용 번역/LLM 어댑터 로드 생략: %s", exc)
            return None, ""

        model_label = effective_model or (
            self._settings.llm_model
            if backend == "openai_compat"
            else self._settings.default_local_llm_model
        )
        return translator, str(model_label or backend)

    @staticmethod
    def _build_timestamped_lines(segments: Sequence[SubtitleSegment]) -> list[tuple[float, str]]:
        lines: list[tuple[float, str]] = []
        for seg in segments:
            text = _pick_segment_display_text(seg)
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
    def _split_lines_into_chunks(
        lines: list[tuple[float, str]],
        *,
        max_chars: int = _MAP_CHUNK_CHAR_LIMIT,
        max_chunks: int = _MAX_MAP_CHUNKS,
    ) -> list[list[tuple[float, str]]]:
        if not lines:
            return []
        chunks: list[list[tuple[float, str]]] = []
        current: list[tuple[float, str]] = []
        cur_chars = 0
        for item in lines:
            line_len = len(item[1]) + 1
            if current and cur_chars + line_len > max_chars:
                chunks.append(current)
                current = [item]
                cur_chars = line_len
            else:
                current.append(item)
                cur_chars += line_len
        if current:
            chunks.append(current)

        if len(chunks) <= max_chunks:
            return chunks

        # 장편 영상(수 시간)은 균등 병합 후 각 청크 내부를 균일 샘플링해 전체 타임라인 커버리지 유지
        merged: list[list[tuple[float, str]]] = []
        group_size = (len(chunks) + max_chunks - 1) // max_chunks
        for i in range(0, len(chunks), group_size):
            combined = [line for sub in chunks[i : i + group_size] for line in sub]
            # 청크당 예산을 넘지 않도록 균등 간격 샘플링
            budget = max_chars
            sampled: list[tuple[float, str]] = []
            step = max(1, len(combined) // 18)
            acc = 0
            for j in range(0, len(combined), step):
                cand = combined[j]
                if acc + len(cand[1]) + 1 > budget:
                    break
                sampled.append(cand)
                acc += len(cand[1]) + 1
            if sampled:
                merged.append(sampled)
        return merged

    def _call_chat_safe(
        self,
        translator: TranslatorInterface,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int,
    ) -> str:
        """컨텍스트 예산 초과 에러 시 입력을 안전하게 줄여 재시도합니다."""
        attempts = [
            (user_prompt, max_tokens),
            (user_prompt[: max(800, int(len(user_prompt) * 0.72))], min(max_tokens, 560)),
        ]
        last_exc: Optional[Exception] = None
        for idx, (prompt_body, tok_budget) in enumerate(attempts):
            try:
                return translator.complete_chat(system_prompt, prompt_body, max_tokens=tok_budget)
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                if idx == 0 and any(tok in msg for tok in ("분할", "context", "token", "length", "exceed")):
                    logger.info("요약 입력 예산 초과 감지로 축약 재시도합니다: %s", exc)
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
    ) -> VideoSummaryResult:
        lines = self._build_timestamped_lines(segments)
        eff_dur = max(duration_sec, segments[-1].end_sec if segments else 0.0)
        tgt_lang_name = resolve_llm_language_name(target_lang, LANGUAGE_MAP, default="Korean")
        chap_hint = self._format_chapters_hint(chapters)
        joined = "\n".join(text for _, text in lines)

        if len(joined) <= _SINGLE_PASS_CHAR_LIMIT:
            context_block = joined
        else:
            chunks = self._split_lines_into_chunks(lines)
            map_notes: list[str] = []
            map_sys = (
                f"You directly read a video transcript segment (which may be in any original source language such as English, Japanese, Chinese, or already translated) "
                f"and extract 1 to 3 key topic milestones directly in natural {tgt_lang_name} without needing line-by-line translation. "
                "For each milestone, output strictly one concise line in the format:\n"
                "[MM:SS] Topic Title | 1-sentence summary with **key terms** bolded | bullet detail\n"
                "Do not invent timestamps outside the provided lines. No markdown fences or extra commentary."
            )
            for idx, chunk in enumerate(chunks, start=1):
                chunk_text = "\n".join(text for _, text in chunk)
                chunk_user = (
                    f"Video title: {media_title or 'Untitled'}\n"
                    f"Chunk {idx}/{len(chunks)}:\n{chunk_text}"
                )
                raw_map = self._call_chat_safe(translator, map_sys, chunk_user, max_tokens=340)
                cleaned_lines = [ln.strip() for ln in raw_map.splitlines() if ln.strip()]
                if cleaned_lines:
                    map_notes.extend(cleaned_lines[:3])
                elif chunk:
                    map_notes.append(chunk[0][1])
            context_block = "\n".join(map_notes)[:_SINGLE_PASS_CHAR_LIMIT]

        reduce_sys = (
            f"You are an expert video content analyst writing in natural {tgt_lang_name}. "
            "The provided transcript may be in its original source language (e.g., English, Japanese, Chinese) or already translated. "
            f"Directly understand the source transcript and synthesize it into a systematic, structured timeline summary in {tgt_lang_name} "
            "(no intermediate line-by-line translation needed), clearer and better organized than YouTube's AI summary.\n"
            "Output ONLY a valid JSON object with this exact schema:\n"
            "{\n"
            '  "title": "concise main video topic title",\n'
            '  "category": "one short label such as 튜토리얼, 강의, 리뷰, 인터뷰, 다큐/정보, 뉴스, 대화",\n'
            '  "overview": "2-3 sentence executive summary introducing the core theme and purpose (use **bold** for key concepts)",\n'
            '  "keywords": ["3 to 6 short topic tags without #"],\n'
            '  "timeline": [\n'
            "    {\n"
            '      "start_time": "M:SS or H:MM:SS from the transcript",\n'
            '      "title": "short section title",\n'
            '      "summary": "1-2 clear sentences explaining this section (use **bold** for important terms)",\n'
            '      "key_points": ["optional 1-2 crisp actionable bullets"]\n'
            "    }\n"
            "  ],\n"
            '  "takeaways": ["2-3 concluding insights or practical tips"]\n'
            "}\n"
            "Rules:\n"
            "- Create 3 to 9 chronological timeline items covering the whole video evenly.\n"
            "- Every start_time MUST come from the provided timestamps.\n"
            f"- Write all text values in natural {tgt_lang_name}, never fabricate facts.\n"
            "- Return ONLY valid JSON (no markdown fences)."
        )

        user_parts = [f"Video title: {media_title or 'Untitled'}", f"Duration: {format_timestamp_clock(eff_dur)}"]
        if chap_hint:
            user_parts.append(f"[Video Chapters Reference]\n{chap_hint}")
        user_parts.append(f"[Timestamped Content]\n{context_block}")
        user_prompt = "\n\n".join(user_parts)

        raw_out = self._call_chat_safe(translator, reduce_sys, user_prompt, max_tokens=720)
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

        timeline_items = _normalize_timeline_items(
            parsed.get("timeline") or [],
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
        force_refresh: bool = False,
        cache_only: bool = False,
    ) -> dict[str, Any]:
        """완료된 자막 세그먼트(또는 유튜브 원문/자동 CC)에서 체계적 요약 타임라인을 생성하거나 캐시에서 반환합니다."""
        valid_segments = [s for s in segments if _pick_segment_display_text(s)]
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

            translator, model_label = self._resolve_summary_translator(
                translator_backend=translator_backend,
                translator_model=translator_model,
                llm_base_url=llm_base_url,
                llm_api_key=llm_api_key,
                source_lang=source_lang,
                target_lang=target_lang,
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
                    )
                except Exception as exc:
                    fallback_reason = str(exc)
                    logger.warning("AI 요약 생성 실패로 구간 구조 요약 폴백 적용: %s", exc)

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
