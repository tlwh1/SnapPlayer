"""영상 메타데이터(제목·설명·태그·챕터) 기반 도메인 문맥 및 Whisper 핫워드 자동 추출기.

외부 LLM 추가 호출 없이 결정론적으로 0ms 수준에서 실행되며:
1) 구두점/URL/홍보 문구로 오염되지 않은 순수 도메인 키워드(`asr_hotwords`)를 생성해
   faster-whisper 디코딩 시 고유명사·전문용어 오인식(`mask→mass`)을 억제하고,
2) 영상 전체 주제를 요약한 `media_context`를 번역기 도메인 문맥 가드에 공급해
   새 영상 첫 배치부터 장르에 맞는 자연스러운 한국어 용어를 선택하도록 돕습니다.
"""

from __future__ import annotations

import re
from typing import Any, Sequence

_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_HANDLE_OR_TAG_RE = re.compile(r"[@#][A-Za-z0-9_.-]+")
_TIMECODE_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_SPACES_RE = re.compile(r"\s+")
_PROMO_LINE_RE = re.compile(
    r"(?:subscribe|patreon|sponsor|affiliate|coupon|promo\s*code|use\s+(?:the\s+)?code|"
    r"discount|instagram|facebook|twitter|tiktok|discord|merch|check\s+out\s+my\s+link|"
    r"구독|좋아요|후원|할인\s*코드|링크|협찬|문의|비즈니스)",
    re.IGNORECASE,
)
_CAMEL_OR_CODE_RE = re.compile(
    r"\b(?:[A-Z]{2,}[A-Za-z0-9-]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Za-z]+\d+[A-Za-z0-9]*)\b"
)
_PROPER_PHRASE_RE = re.compile(r"\b([A-Z][a-zA-Z0-9]{1,}(?:\s+[A-Z][a-zA-Z0-9]{1,}){0,2})\b")

_STOP_HOTWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "from", "that", "this", "how", "what", "why", "when",
        "new", "course", "tutorial", "video", "guide", "complete", "workflow", "review",
        "part", "chapter", "chapters", "intro", "introduction", "conclusion", "recap",
        "first", "second", "third", "best", "top", "tips", "tricks", "fast", "easy",
        "making", "using", "about", "into", "over", "after", "before", "youtube", "shorts",
        "get", "here", "through", "process", "final", "creative", "example", "examples",
    }
)


def _sanitize_hotword(raw: str) -> str:
    """Whisper hotwords 디코더 바이어싱에 안전한 순수 단어·구문으로 정제합니다."""
    cleaned = re.sub(r"[\"'`“”‘’()\[\]{}<>!?.,:;~|\\/]+", " ", str(raw or ""))
    cleaned = re.sub(r"[_-]+", " ", cleaned)
    cleaned = _SPACES_RE.sub(" ", cleaned).strip()
    if len(cleaned) < 2 or len(cleaned) > 36:
        return ""
    if cleaned.isdigit():
        return ""
    low = cleaned.lower()
    if low in _STOP_HOTWORDS:
        return ""
    # 모든 단어가 불용어뿐인 일반 구문 제외
    words = [w for w in low.split() if w]
    if words and all(w in _STOP_HOTWORDS for w in words):
        return ""
    return cleaned


def _extract_clean_description_lines(description: str, *, max_lines: int = 3) -> list[str]:
    lines: list[str] = []
    for raw_line in str(description or "").replace("\r\n", "\n").splitlines():
        line = _URL_RE.sub(" ", raw_line)
        line = _HANDLE_OR_TAG_RE.sub(" ", line)
        line = _TIMECODE_RE.sub(" ", line)
        line = _SPACES_RE.sub(" ", line).strip(" -|*•·")
        if len(line) < 12:
            continue
        if _PROMO_LINE_RE.search(line):
            continue
        lines.append(line)
        if len(lines) >= max_lines:
            break
    return lines


def _extract_chapter_titles(chapters: Sequence[Any], *, max_items: int = 6) -> list[str]:
    titles: list[str] = []
    for ch in chapters or ():
        if isinstance(ch, dict):
            raw = str(ch.get("title") or "").strip()
        else:
            raw = str(getattr(ch, "title", "") or "").strip()
        if not raw or raw.lower() in {"intro", "outro", "conclusion", "recap"}:
            continue
        titles.append(raw[:60])
        if len(titles) >= max_items:
            break
    return titles


def build_media_context_and_hotwords(
    *,
    title: str = "",
    description: str = "",
    tags: Sequence[str] = (),
    chapters: Sequence[Any] = (),
    filename: str = "",
) -> tuple[str, str]:
    """영상 제목·설명·태그·챕터에서 `(media_context, asr_hotwords)` 쌍을 추출합니다."""
    clean_title = _SPACES_RE.sub(" ", str(title or "").strip())
    if not clean_title and filename:
        clean_title = _SPACES_RE.sub(" ", re.sub(r"[._-]+", " ", str(filename))).strip()

    desc_lines = _extract_clean_description_lines(description, max_lines=3)
    chap_titles = _extract_chapter_titles(chapters, max_items=6)
    clean_tags = [_SPACES_RE.sub(" ", str(t or "").strip()) for t in (tags or ()) if str(t or "").strip()]

    ctx_parts: list[str] = []
    if clean_title:
        ctx_parts.append(clean_title[:140])
    if desc_lines:
        ctx_parts.append(" ".join(desc_lines)[:240])
    if chap_titles:
        ctx_parts.append(" | ".join(chap_titles)[:140])
    if clean_tags:
        ctx_parts.append(", ".join(clean_tags[:10])[:120])
    media_context = " | ".join(p for p in ctx_parts if p)[:520]

    # 핫워드 우선순위: 1) 유튜브 태그 → 2) 기술코드/CamelCase(TK9, TKActions, RapidMask) → 3) 고유명사구
    hotwords: list[str] = []
    seen_low: set[str] = set()

    def _push(candidate: str) -> None:
        hw = _sanitize_hotword(candidate)
        if not hw:
            return
        low = hw.lower()
        if low in seen_low:
            return
        # 이미 더 구체적인 구문에 포함된 단일 중복어 방지
        if " " not in hw and any(low in existing.split() for existing in seen_low):
            return
        seen_low.add(low)
        hotwords.append(hw)

    for tag in clean_tags[:12]:
        _push(tag)
        if len(hotwords) >= 12:
            break

    probe_text = " ".join([clean_title, *desc_lines, *chap_titles])
    if len(hotwords) < 12 and probe_text:
        for m in _CAMEL_OR_CODE_RE.finditer(probe_text):
            _push(m.group(0))
            if len(hotwords) >= 12:
                break

    if len(hotwords) < 12 and probe_text:
        for m in _PROPER_PHRASE_RE.finditer(probe_text):
            _push(m.group(1))
            if len(hotwords) >= 12:
                break

    joined_hw = ""
    picked: list[str] = []
    for hw in hotwords:
        cand = ", ".join([*picked, hw]) if picked else hw
        if len(cand) > 160:
            break
        picked.append(hw)
        joined_hw = cand
    return media_context, joined_hw
