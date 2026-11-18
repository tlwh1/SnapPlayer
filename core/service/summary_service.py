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
from core.infra.translation.prompt_utils import (
    is_lightweight_translation_model,
    is_translategemma_model,
    resolve_llm_language_name,
)
from core.infra.translation.registry import TranslatorRegistry
from core.infra.translation.scheduling import BACKGROUND, LIVE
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

_SINGLE_PASS_TOKEN_BUDGET = 500
_MAP_CHUNK_TOKEN_BUDGET = 430
_REDUCE_NOTES_TOKEN_BUDGET = 470
_MAX_MAP_CHUNKS = 6


def _estimate_tokens(text: str) -> int:
    """한글/일본어/중국어 및 영문 혼합 텍스트의 LLM 토큰 수를 보수적으로 추정합니다."""
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return int(ascii_chars * 0.38 + non_ascii * 1.05) + 8


def _fit_lines_to_token_budget(lines: Sequence[str], token_budget: int) -> str:
    """줄 단위 경계를 유지하면서 지정된 토큰 예산 이내로 텍스트를 균형 있게 축약합니다."""
    clean_lines = [ln.strip() for ln in lines if ln and ln.strip()]
    if not clean_lines:
        return ""
    joined = "\n".join(clean_lines)
    if _estimate_tokens(joined) <= token_budget:
        return joined

    # 전체 흐름(앞·중간·뒤)을 고르게 보존하기 위해 간격 샘플링 후 예산 내 채우기
    picked: list[str] = []
    used_tokens = 0
    step = 1
    while step <= 4:
        picked = []
        used_tokens = 0
        for ln in clean_lines[::step]:
            est = _estimate_tokens(ln) + 2
            if picked and used_tokens + est > token_budget:
                continue
            if not picked and est > token_budget:
                # 단일 줄이 너무 길면 문자 단위로 절단
                max_chars = max(80, int(token_budget * 0.8))
                picked.append(ln[:max_chars].rstrip() + "...")
                used_tokens = token_budget
                break
            picked.append(ln)
            used_tokens += est
        if len(picked) >= min(4, len(clean_lines)) or step == 4:
            break
        step += 1
    return "\n".join(picked)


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
        txt = _pick_segment_display_text(seg, target_lang=target_lang)
        if not txt:
            continue
        line = f"{round(float(seg.start_sec or 0.0), 1)}:{txt}\n"
        hasher.update(line.encode("utf-8"))
    return hasher.hexdigest()


def _pick_segment_display_text(seg: SubtitleSegment, target_lang: Optional[str] = None) -> str:
    """요약 목표 언어와 원어/번역어 일치 여부를 고려해 가장 직접적인 자막 텍스트를 선택합니다."""
    src = str(getattr(seg, "source_text", "") or "").strip()
    tr = str(getattr(seg, "translated_text", "") or "").strip()
    valid_tr = tr if tr and tr != "(번역 대기 중...)" else ""

    if target_lang:
        tgt_base = str(target_lang or "").split("-")[0].strip().lower()
        seg_src_base = str(getattr(seg, "source_lang", "") or "").split("-")[0].strip().lower()
        seg_tgt_base = str(getattr(seg, "target_lang", "") or "").split("-")[0].strip().lower()
        # 요약 목표 언어가 원어와 같고 번역문이 다른 언어일 때는 원문을 직접 요약 (예: 한→영 시청 중 한국어 고정 요약)
        if tgt_base and seg_src_base and seg_src_base != "auto" and tgt_base == seg_src_base and src:
            if not seg_tgt_base or seg_tgt_base != tgt_base or not valid_tr:
                return src

    if valid_tr:
        return valid_tr
    return src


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


def _recover_truncated_json(raw: str) -> Optional[dict[str, Any]]:
    """출력 한도 등으로 닫히지 못한 JSON에서 완료된 타임라인 객체까지 안전하게 복구합니다."""
    start = raw.find("{")
    if start < 0:
        return None
    frag = raw[start:]
    # 마지막으로 온전하게 닫힌 타임라인 항목(`}`) 위치까지 잘라 배열/루트 닫기 시도
    tl_idx = frag.find('"timeline"')
    if tl_idx >= 0:
        arr_start = frag.find("[", tl_idx)
        if arr_start >= 0:
            last_obj_end = frag.rfind("}")
            while last_obj_end > arr_start:
                candidate = frag[: last_obj_end + 1].rstrip(", \r\n\t") + "]}"
                candidate = re.sub(r",(\s*[}\]])", r"\1", candidate)
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict) and parsed.get("timeline"):
                        return parsed
                except json.JSONDecodeError:
                    pass
                last_obj_end = frag.rfind("}", 0, last_obj_end)
    return None


def _parse_json_object(raw: str) -> Optional[dict[str, Any]]:
    cleaned = _strip_json_fences(raw)
    if not cleaned:
        return None
    candidates = [cleaned]
    match = _JSON_OBJECT_RE.search(cleaned)
    if match:
        candidates.append(match.group(0))
    for cand in candidates:
        for attempt in (cand, re.sub(r",(\s*[}\]])", r"\1", cand)):
            try:
                parsed = json.loads(attempt)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
    return _recover_truncated_json(cleaned)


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


def _normalize_target_lang_base(target_lang: str) -> str:
    base = str(target_lang or "ko").split("-")[0].strip().lower()
    return base or "ko"


def _infer_segments_lang_base(segments: Sequence[SubtitleSegment], target_lang: Optional[str] = None) -> str:
    """세그먼트 텍스트 분포를 바탕으로 주요 언어를 추정합니다."""
    sample = " ".join(_pick_segment_display_text(s, target_lang=target_lang) for s in list(segments)[:15])
    if not sample.strip():
        return "auto"
    hangul = len(re.findall(r"[가-힣]", sample))
    kana = len(re.findall(r"[\u3040-\u30ff]", sample))
    cjk = len(re.findall(r"[\u4e00-\u9fff]", sample))
    latin = len(re.findall(r"[A-Za-z]", sample))
    if hangul >= 6:
        return "ko"
    if kana >= 4:
        return "ja"
    if cjk >= 6 and kana == 0:
        return "zh"
    if latin >= 12:
        return "en"
    for s in segments:
        sl = str(getattr(s, "source_lang", "") or "").split("-")[0].strip().lower()
        if sl and sl != "auto":
            return sl
    return "auto"


def _localize_extractive_templates(target_lang: str) -> dict[str, str]:
    base = _normalize_target_lang_base(target_lang)
    if base == "en":
        return {
            "default_title": "Video Timeline Summary",
            "category": "Section Outline",
            "empty": "No subtitle segments available to summarize.",
            "overview": "Structured timeline across {count} subtitles ({duration}) divided into {sections} sections. Opens with: \"{first}\"",
            "takeaway_jump": "Click any of the {sections} timeline markers to jump straight to that moment.",
            "takeaway_tail": "Closing note: {last}",
        }
    if base == "ja":
        return {
            "default_title": "動画タイムライン要約",
            "category": "区間構成要約",
            "empty": "要約する字幕セグメントがありません。",
            "overview": "全{count}件の字幕({duration})を{sections}区間に整理したタイムライン要約です。冒頭: 「{first}」",
            "takeaway_jump": "{sections}個のタイムライン区間をクリックすると該当シーンへすぐ移動できます。",
            "takeaway_tail": "終盤のまとめ: {last}",
        }
    if base == "zh":
        return {
            "default_title": "视频时间线摘要",
            "category": "分段结构摘要",
            "empty": "暂无可用于生成摘要的字幕片段。",
            "overview": "共 {count} 条字幕({duration})，已整理为 {sections} 个时间段。开场内容：「{first}」",
            "takeaway_jump": "点击任意 {sections} 个时间线节点即可立即跳转至对应片段。",
            "takeaway_tail": "结尾要点：{last}",
        }
    return {
        "default_title": "영상 요약 타임라인",
        "category": "구간 구조 요약",
        "empty": "요약할 자막 세그먼트가 없습니다.",
        "overview": "총 {count}개 자막({duration})을 {sections}개 구간으로 정리한 타임라인 요약입니다. 초반에는 \"{first}\" 내용으로 시작합니다.",
        "takeaway_jump": "총 {sections}개 타임라인 구간 클릭으로 해당 장면으로 즉시 이동할 수 있습니다.",
        "takeaway_tail": "후반 마무리: {last}",
    }


def _translate_strings_for_summary(
    translator: Optional[TranslatorInterface],
    texts: list[str],
    *,
    source_lang: str,
    target_lang: str,
) -> list[str]:
    if translator is None or not texts:
        return texts
    tgt_base = _normalize_target_lang_base(target_lang)
    src_base = _normalize_target_lang_base(source_lang) if source_lang != "auto" else "auto"
    if src_base == tgt_base:
        return texts
    try:
        translated = translator.translate_batch(
            texts,
            source_lang=src_base if src_base != "auto" else "en",
            target_lang=tgt_base,
        )
        if isinstance(translated, list) and len(translated) == len(texts):
            return [str(t or "").strip() or orig for t, orig in zip(translated, texts)]
    except Exception as exc:
        logger.debug("구조화 폴백 요약 번역 생략: %s", exc)
    return texts


def _pick_informative_line(texts: Sequence[str], *, fallback_idx: int = 0) -> str:
    """짧은 추임새('그렇긴 하지만', 'Yeah' 등)를 피하고 가장 정보가 풍부한 대표 문장을 고릅니다."""
    if not texts:
        return ""
    best = texts[min(fallback_idx, len(texts) - 1)]
    best_score = -1.0
    for idx, raw in enumerate(texts):
        clean = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not clean:
            continue
        length = len(clean)
        # 너무 짧은 감탄사/추임새 감점, 28~130자 사이의 실질적 문장 가점
        if length < 14:
            score = float(length) * 0.4
        elif length <= 130:
            score = 40.0 + float(length)
        else:
            score = 170.0 - float(length - 130) * 0.25
        # 초반/대표 문장 소폭 우대
        if idx == fallback_idx:
            score += 4.0
        if score > best_score:
            best_score = score
            best = clean
    return best


def _norm_dedup_key(text: str) -> str:
    return re.sub(r"[\s.,?!'\"“”‘’…·—–~:;()\[\]]+", "", str(text or "")).strip().lower()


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
    translator: Optional[TranslatorInterface] = None,
) -> VideoSummaryResult:
    """LLM 추론 불가 또는 폴백 시에도 목표 언어(target_lang)로 번역된 구간 요약을 생성합니다."""
    tpl = _localize_extractive_templates(target_lang)
    valid_segs = [s for s in segments if _pick_segment_display_text(s, target_lang=target_lang)]
    eff_dur = max(duration_sec, valid_segs[-1].end_sec if valid_segs else 0.0)
    clean_title = (media_title or "").strip() or tpl["default_title"]

    if not valid_segs:
        return VideoSummaryResult(
            summary_key=summary_key,
            title=clean_title,
            category=tpl["category"],
            overview=tpl["empty"],
            timeline=[],
            takeaways=[],
            keywords=[],
            target_lang=target_lang,
            generator_mode="extractive",
            model_name="structural-fallback",
            segment_count=0,
            duration_sec=eff_dur,
            summary_source=summary_source,
            summary_source_label=summary_source_label,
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
    all_texts = [_pick_segment_display_text(s, target_lang=target_lang) for s in valid_segs]
    keywords = _extract_top_keywords(all_texts, limit=6)

    for idx, (b_start, b_end, preset_title, grp) in enumerate(buckets, start=1):
        # 구간 내 중복/유사 문장 제거
        deduped_texts: list[str] = []
        seen_keys: set[str] = set()
        for seg_item in grp:
            txt = _pick_segment_display_text(seg_item, target_lang=target_lang)
            dk = _norm_dedup_key(txt)
            if not dk or dk in seen_keys:
                continue
            seen_keys.add(dk)
            deduped_texts.append(txt)
        if not deduped_texts:
            deduped_texts = [_pick_segment_display_text(s, target_lang=target_lang) for s in grp]

        lead = _pick_informative_line(deduped_texts, fallback_idx=0)
        lead_key = _norm_dedup_key(lead)
        sec_title = preset_title or (lead[:42] + ("..." if len(lead) > 42 else ""))

        other_texts = [t for t in deduped_texts if _norm_dedup_key(t) != lead_key]
        summary_body = lead
        used_keys = {lead_key}
        if other_texts and len(summary_body) < 95:
            second = _pick_informative_line(other_texts, fallback_idx=0)
            sec_key = _norm_dedup_key(second)
            if second and sec_key not in used_keys:
                summary_body = f"{lead} {second}"
                used_keys.add(sec_key)
        if len(summary_body) > 165:
            summary_body = summary_body[:162].rstrip() + "..."

        points: list[str] = []
        remaining = [t for t in deduped_texts if _norm_dedup_key(t) not in used_keys and len(t.strip()) >= 14]
        if remaining:
            pt1 = _pick_informative_line(remaining, fallback_idx=len(remaining) // 2)
            pt1_key = _norm_dedup_key(pt1)
            if pt1 and pt1_key not in used_keys:
                points.append(pt1[:110] + ("..." if len(pt1) > 110 else ""))
                used_keys.add(pt1_key)
        if len(remaining) >= 2:
            rem2 = [t for t in remaining if _norm_dedup_key(t) not in used_keys]
            if rem2:
                pt2 = _pick_informative_line(rem2, fallback_idx=len(rem2) - 1)
                if pt2 and _norm_dedup_key(pt2) not in used_keys:
                    points.append(pt2[:110] + ("..." if len(pt2) > 110 else ""))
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

    first_line = all_texts[0][:65] + ("..." if len(all_texts[0]) > 65 else "")
    last_line = all_texts[-1][:90] + ("..." if len(all_texts[-1]) > 90 else "")

    inferred_src = _infer_segments_lang_base(valid_segs, target_lang=target_lang)
    tgt_base = _normalize_target_lang_base(target_lang)
    if translator is not None and inferred_src != tgt_base:
        batch_texts: list[str] = [first_line]
        has_tail = bool(last_line and last_line != first_line)
        if has_tail:
            batch_texts.append(last_line)
        item_slices: list[tuple[int, int, int]] = []
        for item in timeline:
            t_idx = len(batch_texts)
            batch_texts.append(item.title)
            s_idx = len(batch_texts)
            batch_texts.append(item.summary)
            p_start = len(batch_texts)
            batch_texts.extend(item.key_points)
            item_slices.append((t_idx, s_idx, p_start))
        kw_start = len(batch_texts)
        batch_texts.extend(keywords)

        translated = _translate_strings_for_summary(
            translator,
            batch_texts,
            source_lang=inferred_src,
            target_lang=tgt_base,
        )
        first_line = translated[0]
        if has_tail:
            last_line = translated[1]
        for item, (t_idx, s_idx, p_start) in zip(timeline, item_slices):
            item.title = translated[t_idx]
            item.summary = translated[s_idx]
            for p_offset in range(len(item.key_points)):
                item.key_points[p_offset] = translated[p_start + p_offset]
        if keywords:
            keywords = [
                re.sub(r"^[#\s]+", "", translated[kw_start + k_idx]).strip() or orig_kw
                for k_idx, orig_kw in enumerate(keywords)
            ]

    overview = tpl["overview"].format(
        count=len(valid_segs),
        duration=format_timestamp_clock(eff_dur),
        sections=len(timeline),
        first=first_line,
    )
    takeaways = [tpl["takeaway_jump"].format(sections=len(timeline))]
    if last_line and last_line != first_line:
        takeaways.append(tpl["takeaway_tail"].format(last=last_line))

    return VideoSummaryResult(
        summary_key=summary_key,
        title=clean_title,
        category=tpl["category"],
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
        content_budget = max(240, 410 - header_tokens)
        fitted_context = self._build_chronological_digest(
            lines,
            token_budget=content_budget,
            target_anchors=14,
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
            "Create 4-6 chronological subtopics covering start to end evenly using ONLY provided timestamps. Keep each field concise."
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
            max_tokens=860,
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
