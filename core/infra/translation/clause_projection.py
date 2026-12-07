"""미완결 연속 자막 큐(Clause) 합본 번역 및 한국어 구절 경계 기반 시간축 재투영 유틸리티.

영어(SVO) 등 공백 기반 언어가 2~3초 단위로 쪼개져 번역될 때
어순 역전과 반말/존댓말 종결 흔들림으로 직역투가 발생하는 현상을 완화하기 위해:
1) 미완결 연속 2개 큐를 문맥상 하나의 문장/절로 묶어 번역하고,
2) 완성된 자연스러운 한국어 문장을 발화 시간/어절 비율과 한국어 통사 경계(쉼표·연결어미)에
   맞춰 원래 2개 시간 슬롯으로 재분배합니다.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Optional, Sequence

from core.domain.models import AsrSegment
from core.infra.asr.segment_coalescer import splits_english_quantity
from core.infra.asr.vad_segmenter import (
    ends_with_sentence_punct,
    is_cjk_language,
    is_clean_comma_clause_split,
)

_STAGE_CUE_ONLY_RE = re.compile(r"^\[[^\]]{1,24}\]$")
_LATIN_LETTER_RE = re.compile(r"[A-Za-z]")
_KO_PUNCT_SPLIT_TAIL_RE = re.compile(r"[,.;:!?]$")
_KO_CONNECTIVE_TAIL_RE = re.compile(
    r"(?:는데|은데|ㄴ데|거든|지만|니까|면서|으면|면|다면|라면|도록|려고|하고|해서|돼서|라서|이고|거나|는지|인지|잖아|네요|구요|고요|으며|며|기에|길래)$"
)
_KO_ADNOMINAL_TAIL_RE = re.compile(
    r"(?:[가-힣]+(?:하는|되는|했던|하던|해낼|하려는|하려던|있던|없던|할|될|된)|"
    r"[가-힣]{2,}한|있는|없는|고된|좋은|나쁜|어려운|새로운|많은|적은|큰|작은)$"
)
_DANGLING_LEFT_MODIFIERS: frozenset[str] = frozenset(
    {
        "이", "그", "저", "내", "네", "우리", "더", "가장", "제일", "매우", "아주",
        "너무", "정말", "진짜", "완전", "엄청", "약간", "조금", "좀", "잘", "못", "안",
        "꼭", "막", "다", "모든", "어떤", "한", "두", "세", "새",
    }
)


_CLAUSE_OPENER_STARTERS: frozenset[str] = frozenset(
    {
        "when", "while", "because", "since", "although", "though",
        "unless", "until", "before", "after", "if", "where", "whereas",
        "and", "but", "or", "so", "yet", "nor",
    }
)
_LIST_TAIL_PREPOSITIONS: frozenset[str] = frozenset(
    {"like", "including", "especially", "namely", "with"}
)
_ATTRIBUTIVE_DANGLING_TAILS: frozenset[str] = frozenset(
    {"entire", "whole", "own", "same", "main", "first", "next", "only"}
)
_EN_MERGE_DANGLING_WORDS: frozenset[str] = frozenset(
    {
        "a", "an", "the", "my", "your", "his", "her", "our", "their", "its",
        "this", "that", "these", "those", "to", "of", "in", "on", "at", "for",
        "with", "by", "from", "as", "into", "onto", "upon", "through", "without",
        "is", "are", "was", "were", "be", "been", "being", "am",
        "can", "will", "would", "could", "should", "may", "might", "must",
        "have", "has", "had", "do", "does", "did", "it", "them", "him", "her", "us",
        "and", "or", "but", "so", "if", "when", "while", "because", "although", "unless", "until", "since",
    }
) | _ATTRIBUTIVE_DANGLING_TAILS


@dataclass(frozen=True)
class ClauseTranslationItem:
    """번역기 호출 단위(단독 큐 1개 또는 합본 큐 2개 쌍)."""

    indices: tuple[int, ...]
    source_text: str
    hint: dict[str, Any]
    split_ratio: float = 0.5  # 합본(len==2)일 때 앞 큐가 차지하는 이상적 글자 비율


def _is_non_cjk_clause_merge_eligible(source_lang: str, target_lang: str) -> bool:
    tgt_base = (target_lang or "ko").split("-")[0].strip().lower()
    # 한국어 및 비CJK(영어·유럽어) 출력에서 비CJK 미완결 절 합본→구절 재투영을 허용 (공백 없는 ja/zh 출력은 제외)
    if tgt_base != "ko" and is_cjk_language(tgt_base):
        return False
    src_base = (source_lang or "").split("-")[0].strip().lower()
    if src_base and src_base != "auto" and is_cjk_language(src_base):
        return False
    return True


def _looks_like_dangling_en_clause(text: str, *, allow_short: bool = False) -> bool:
    clean = (text or "").strip()
    if not clean or _STAGE_CUE_ONLY_RE.match(clean):
        return False
    if ends_with_sentence_punct(clean):
        return False
    words = clean.split()
    min_words = 2 if allow_short else 4
    if len(words) < min_words:
        return False
    if not _LATIN_LETTER_RE.search(clean):
        return False
    return True


def can_merge_clause_pair(prev: AsrSegment, cur: AsrSegment) -> bool:
    """두 인접 미번역 큐를 1개의 완전한 절로 합본 번역할 수 있는지 안전 판정합니다."""
    cur_txt = (cur.text or "").strip()
    if not cur_txt or _STAGE_CUE_ONLY_RE.match(cur_txt):
        return False
    quantity_pair = is_split_english_quantity_pair(prev, cur)
    if not quantity_pair:
        starts_lowercase = cur_txt[0].islower()
        if not _looks_like_dangling_en_clause(prev.text, allow_short=starts_lowercase):
            return False
        if len(cur_txt.split()) < 3 or not _LATIN_LETTER_RE.search(cur_txt):
            return False

    # 다른 화자/성별 경계는 절대 합치지 않음
    if prev.speaker and cur.speaker and prev.speaker != cur.speaker:
        return False
    if prev.speaker_gender and cur.speaker_gender and prev.speaker_gender != cur.speaker_gender:
        return False

    prev_dur = max(0.0, float(prev.end_sec or 0.0) - float(prev.start_sec or 0.0))
    gap = float(cur.start_sec or 0.0) - float(prev.end_sec or 0.0)
    min_gap = -0.60 if (prev_dur <= 1.25 or len((prev.text or "").strip()) <= 36) else -0.25
    if gap < min_gap or gap > 0.65:
        return False

    prev_clean = (prev.text or "").strip()
    prev_words = prev_clean.split()
    cur_words = cur_txt.split()

    total_dur = max(0.0, float(cur.end_sec or 0.0) - float(prev.start_sec or 0.0))
    if total_dur > 7.5:
        return False

    combined_len = len(prev_clean) + 1 + len(cur_txt)
    if combined_len > 135:
        return False
    if quantity_pair:
        return True

    # 앞 큐가 쉼표로 완결된 독립 절(4단어·24자 이상)이고 뒷 큐도 충분한 길이의 절(4단어·22자 이상)이면
    # 합본 번역 후 한국어 어순 역전·구절 오배분('..., 사용하면')을 피하기 위해 각자 독립 번역 유지
    if is_clean_comma_clause_split(prev_clean, cur_txt):
        return False

    # 뒷 큐가 부사절/등위접속사(when/while/because/and/but 등)로 열리면 합본 시 한국어 어순 도치로 시간축이 뒤집힘
    cur_first_tok = cur_words[0].lower().lstrip("\"'([") if cur_words else ""
    if cur_first_tok in _CLAUSE_OPENER_STARTERS and len(prev_words) >= 5:
        return False

    # 앞 큐가 이미 충분한 절을 갖추고 열거 전치사('... neurotransmitters like')로 끝나면 열거구 도치를 막기 위해 분리 유지
    prev_last_tok = prev_words[-1].lower().rstrip(".,!?;:\"'") if prev_words else ""
    if len(prev_words) >= 6 and len(prev_clean) >= 36 and prev_last_tok in _LIST_TAIL_PREPOSITIONS and len(cur_words) >= 3:
        return False

    # 긴 앞 큐(>=7단어, >=42자)가 명백한 미완결 대명사/전치사/관형사로 끝나지 않으면 1:1 번역을 유지해 앞당김·도치 방지
    if (
        len(prev_words) >= 7
        and len(prev_clean) >= 42
        and prev_last_tok not in _EN_MERGE_DANGLING_WORDS
        and len(cur_words) >= 5
    ):
        return False

    # 뒤 큐가 소문자로 이어지거나 앞 큐가 문장 부호 없이 절이 열려 있으면 합본 대상
    return True


def is_split_english_quantity_pair(prev: AsrSegment, cur: AsrSegment) -> bool:
    return (
        all(str(seg.language or "en").split("-", 1)[0].lower() == "en" for seg in (prev, cur))
        and -0.08 <= cur.start_sec - prev.end_sec <= 0.25
        and splits_english_quantity(prev.text, cur.text)
    )


def _merge_line_hints(h_a: dict[str, Any], h_b: dict[str, Any]) -> dict[str, Any]:
    sec = round(float(h_a.get("sec") or 0.0) + float(h_b.get("sec") or 0.0), 2)
    merged: dict[str, Any] = {
        "sec": sec,
        "speaker": h_a.get("speaker") or h_b.get("speaker") or "",
        "register": h_a.get("register") or h_b.get("register") or "",
    }
    mc_a = h_a.get("max_chars")
    mc_b = h_b.get("max_chars")
    if mc_a or mc_b:
        merged["max_chars"] = min(46, int(mc_a or 14) + int(mc_b or 14))
    if h_a.get("concise") or h_b.get("concise"):
        merged["concise"] = True
        sb_a = h_a.get("spoken_budget")
        sb_b = h_b.get("spoken_budget")
        if sb_a or sb_b:
            merged["spoken_budget"] = min(38, int(sb_a or 10) + int(sb_b or 10))
    return merged


def build_clause_merge_plan(
    segments: Sequence[AsrSegment],
    missing_indices: Sequence[int],
    all_hints: Sequence[dict[str, Any]],
    *,
    source_lang: str,
    target_lang: str,
) -> list[ClauseTranslationItem]:
    """미캐시 인덱스 목록에서 인접한 미완결 영어 절 쌍만 선별해 1:1/2:1 번역 계획을 만듭니다."""
    if not _is_non_cjk_clause_merge_eligible(source_lang, target_lang) or len(missing_indices) < 2:
        return [
            ClauseTranslationItem(
                indices=(idx,),
                source_text=segments[idx].text,
                hint=dict(all_hints[idx]) if idx < len(all_hints) else {},
            )
            for idx in missing_indices
        ]

    plan: list[ClauseTranslationItem] = []
    pos = 0
    n = len(missing_indices)
    while pos < n:
        idx_a = missing_indices[pos]
        if pos + 1 < n:
            idx_b = missing_indices[pos + 1]
            next_has_quantity = (
                pos + 2 < n and missing_indices[pos + 2] == idx_b + 1
                and is_split_english_quantity_pair(segments[idx_b], segments[idx_b + 1])
                and can_merge_clause_pair(segments[idx_b], segments[idx_b + 1])
            )
            if (
                idx_b == idx_a + 1 and can_merge_clause_pair(segments[idx_a], segments[idx_b])
                and (not next_has_quantity or is_split_english_quantity_pair(segments[idx_a], segments[idx_b]))
            ):
                seg_a = segments[idx_a]
                seg_b = segments[idx_b]
                t_a = (seg_a.text or "").strip()
                t_b = (seg_b.text or "").strip()
                # 단어 수(60%) + 발화 시간(40%) 가중치로 앞/뒤 큐 분배 기준 비율 계산
                w_a = max(0.1, 0.6 * len(t_a) + 0.4 * max(0.3, float(seg_a.end_sec - seg_a.start_sec)) * 12.0)
                w_b = max(0.1, 0.6 * len(t_b) + 0.4 * max(0.3, float(seg_b.end_sec - seg_b.start_sec)) * 12.0)
                ratio = max(0.28, min(0.72, w_a / (w_a + w_b)))
                h_a = dict(all_hints[idx_a]) if idx_a < len(all_hints) else {}
                h_b = dict(all_hints[idx_b]) if idx_b < len(all_hints) else {}
                plan.append(
                    ClauseTranslationItem(
                        indices=(idx_a, idx_b),
                        source_text=f"{t_a} {t_b}",
                        hint=_merge_line_hints(h_a, h_b),
                        split_ratio=ratio,
                    )
                )
                pos += 2
                continue
        plan.append(
            ClauseTranslationItem(
                indices=(idx_a,),
                source_text=segments[idx_a].text,
                hint=dict(all_hints[idx_a]) if idx_a < len(all_hints) else {},
            )
        )
        pos += 1
    return plan


def project_merged_korean_pair(
    ko_text: str,
    ratio_a: float = 0.5,
) -> tuple[str, str]:
    """합본 번역된 한국어 문장을 통사 경계(쉼표·문장부호·연결어미) 기준으로 2개 큐에 자연 배분합니다."""
    clean = re.sub(r"\s+", " ", str(ko_text or "").strip())
    if not clean:
        return "", ""

    tokens = clean.split(" ")
    if len(tokens) < 4:
        # 4어절 미만 짧은 문장은 절반 어절 경계(최소 1어절씩)로 안전 분할
        if len(tokens) >= 2:
            mid = max(1, min(len(tokens) - 1, int(round(len(tokens) * ratio_a))))
            return " ".join(tokens[:mid]), " ".join(tokens[mid:])
        return clean, ""

    target_ratio = max(0.28, min(0.72, float(ratio_a)))
    best_split = 2
    best_cost = float("inf")

    for split_idx in range(2, len(tokens) - 1):
        left = " ".join(tokens[:split_idx])
        right = " ".join(tokens[split_idx:])
        left_chars = len(left.replace(" ", ""))
        right_chars = len(right.replace(" ", ""))
        tot_chars = left_chars + right_chars
        if left_chars < 4 or right_chars < 4 or tot_chars <= 0:
            continue

        cur_ratio = left_chars / float(tot_chars)
        cost = abs(cur_ratio - target_ratio)

        last_left = tokens[split_idx - 1]
        stripped_left = last_left.rstrip(",.;:!?\"”’)]")
        if _KO_PUNCT_SPLIT_TAIL_RE.search(last_left):
            if last_left.endswith((".", "?", "!")):
                cost -= 0.30
            elif last_left.endswith(","):
                cost -= 0.25
        elif _KO_CONNECTIVE_TAIL_RE.search(stripped_left):
            # 직전 어절이 쉼표로 끝났다면('...되거든, 사용하면') 쉼표 뒤 1어절을 끌어오지 않고 쉼표에서 끊도록 유도
            if split_idx >= 2 and tokens[split_idx - 2].endswith(","):
                cost += 0.14
            else:
                cost -= 0.18

        if stripped_left in _DANGLING_LEFT_MODIFIERS or (
            not _KO_PUNCT_SPLIT_TAIL_RE.search(last_left) and _KO_ADNOMINAL_TAIL_RE.fullmatch(stripped_left)
        ):
            cost += 0.30
        if cur_ratio < 0.20 or cur_ratio > 0.80:
            cost += 0.35

        if cost < best_cost:
            best_cost = cost
            best_split = split_idx

    part_a = " ".join(tokens[:best_split]).strip()
    part_b = " ".join(tokens[best_split:]).strip()
    return part_a, part_b


_NON_CJK_CLAUSE_BREAK_NEXT_WORDS: frozenset[str] = frozenset(
    {
        "and", "but", "or", "so", "yet", "because", "when", "while", "where",
        "that", "which", "who", "if", "although", "though", "until", "before", "after",
        "y", "pero", "o", "porque", "cuando", "mientras", "donde", "que", "si", "aunque",
        "et", "mais", "ou", "donc", "parce", "quand", "pendant", "où", "que", "si",
        "und", "aber", "oder", "weil", "wenn", "während", "dass", "obwohl",
    }
)
_NON_CJK_DANGLING_LEFT_WORDS: frozenset[str] = frozenset(
    {
        "a", "an", "the", "my", "your", "his", "her", "our", "their", "its",
        "this", "that", "these", "those", "to", "of", "in", "on", "at", "for",
        "with", "by", "from", "as", "into", "is", "are", "was", "were",
        "el", "la", "los", "las", "un", "una", "de", "en", "con", "por", "para",
        "le", "la", "les", "un", "une", "des", "du", "de", "à", "en", "avec", "pour",
    }
)


def project_merged_non_cjk_pair(
    text: str,
    ratio_a: float = 0.5,
) -> tuple[str, str]:
    """합본 번역된 비CJK(영어·스페인어·프랑스어 등) 문장을 구두점·접속사 경계 기준으로 2개 큐에 배분합니다."""
    clean = re.sub(r"\s+", " ", str(text or "").strip())
    if not clean:
        return "", ""
    tokens = clean.split(" ")
    if len(tokens) < 4:
        if len(tokens) >= 2:
            mid = max(1, min(len(tokens) - 1, int(round(len(tokens) * ratio_a))))
            return " ".join(tokens[:mid]), " ".join(tokens[mid:])
        return clean, ""

    target_ratio = max(0.28, min(0.72, float(ratio_a)))
    best_split = 2
    best_cost = float("inf")
    for split_idx in range(2, len(tokens) - 1):
        left = " ".join(tokens[:split_idx])
        right = " ".join(tokens[split_idx:])
        tot_chars = len(left) + len(right)
        if len(left) < 6 or len(right) < 6 or tot_chars <= 0:
            continue
        cur_ratio = len(left) / float(tot_chars)
        cost = abs(cur_ratio - target_ratio)

        last_left = tokens[split_idx - 1]
        next_right = tokens[split_idx].lower().lstrip("\"'([")
        stripped_left = last_left.lower().rstrip(",.;:!?\"”’)]")
        if last_left.endswith((".", "?", "!")):
            cost -= 0.30
        elif last_left.endswith((",", ";")):
            cost -= 0.25
        elif next_right in _NON_CJK_CLAUSE_BREAK_NEXT_WORDS:
            cost -= 0.16
        if stripped_left in _NON_CJK_DANGLING_LEFT_WORDS:
            cost += 0.26
        if cur_ratio < 0.20 or cur_ratio > 0.80:
            cost += 0.35
        if cost < best_cost:
            best_cost = cost
            best_split = split_idx

    return " ".join(tokens[:best_split]).strip(), " ".join(tokens[best_split:]).strip()


def project_merged_text_pair(
    text: str,
    *,
    ratio_a: float = 0.5,
    target_lang: str = "ko",
) -> tuple[str, str]:
    """목표 언어 문법에 맞는 경계 기준으로 합본 번역문을 2개 시간 슬롯으로 재투영합니다."""
    tgt_base = (target_lang or "ko").split("-")[0].strip().lower()
    if tgt_base == "ko":
        return project_merged_korean_pair(text, ratio_a=ratio_a)
    return project_merged_non_cjk_pair(text, ratio_a=ratio_a)
