"""단어 타임스탬프 기반 단일 경계 봉합기(SSOT) 및 Uncommitted Tail Holdback 정책.

VAD 강제 분할 경계와 실시간 스트리밍 청크 경계에서 반복되던 문장 단위 휴리스틱
(중복 제거 vs 누락 딜레마)을 제거하고, 단어 타임라인 레벨에서 시간 제약
Smith-Waterman 국소 시퀀스 정렬과 Center-Crop 원리로 단일 봉합을 수행합니다.
"""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re
from typing import Optional, Sequence

from core.domain.models import AsrWord
from core.infra.asr.vad_segmenter import (
    ends_with_sentence_punct,
    is_spaceless_cjk,
    score_ja_word_boundary,
)

_EDGE_PUNCT_RE = re.compile(r"^[\s.,!?;:\"'`()\[\]{}<>…—–\-~·、。！？「」『』【】]+|[\s.,!?;:\"'`()\[\]{}<>…—–\-~·、。！？「」『』【】]+$")
_NON_ALNUM_RE = re.compile(r"[^\w\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+")
_SHORT_FUNCTION_WORDS = frozenset({
    "a", "i", "an", "to", "of", "in", "on", "at", "is", "it", "be", "we", "he",
    "so", "or", "as", "by", "do", "go", "if", "my", "no", "up", "us", "the", "and",
})


def normalize_word_token(text: str) -> str:
    """단어 비교용 정규화 토큰(소문자·양끝 구두점/특수문자 제거)을 반환합니다."""
    cleaned = _EDGE_PUNCT_RE.sub("", (text or "").strip()).lower()
    if not cleaned:
        return ""
    compact = _NON_ALNUM_RE.sub("", cleaned)
    return compact or cleaned


def _word_mid_sec(word: AsrWord) -> float:
    return 0.5 * (float(word.start_sec) + float(word.end_sec))


def _token_match_score(
    prev_word: AsrWord,
    next_word: AsrWord,
    *,
    max_time_delta: float,
    spaceless: bool,
) -> tuple[float, bool]:
    """두 단어의 텍스트 유사도와 타임스탬프 근접성을 결합한 Smith-Waterman 매칭 점수를 계산합니다.

    Returns:
        `(score, is_strong_match)`
    """
    dt = abs(_word_mid_sec(prev_word) - _word_mid_sec(next_word))
    if dt > max_time_delta:
        return -4.0, False

    p_norm = normalize_word_token(prev_word.text)
    n_norm = normalize_word_token(next_word.text)
    if not p_norm or not n_norm:
        return -2.0, False

    time_penalty = 0.55 * (dt / max(0.1, max_time_delta))
    if p_norm == n_norm:
        # 1~2글자 기능어는 우연한 단독 일치를 방지하기 위해 약간 낮춘 점수 부여
        base = 2.4 if (not spaceless and p_norm in _SHORT_FUNCTION_WORDS and len(p_norm) <= 2) else 3.2
        return base - time_penalty, True

    # 음운/철자 변형 및 복합어 접미/접두 분리(예: kinda↔kind, ChatGPT↔Chat+GPT, workflow↔flow) 허용
    min_len = min(len(p_norm), len(n_norm))
    if not spaceless and min_len >= 3:
        if p_norm.startswith(n_norm) or n_norm.startswith(p_norm):
            ratio = min_len / float(max(len(p_norm), len(n_norm)))
            if ratio >= 0.58 or (min_len >= 4 and ratio >= 0.50):
                return 2.35 * ratio + 0.55 - time_penalty, True
        if p_norm.endswith(n_norm) or n_norm.endswith(p_norm):
            ratio = min_len / float(max(len(p_norm), len(n_norm)))
            if ratio >= 0.42 and dt <= 0.75:
                return 2.20 * ratio + 0.50 - time_penalty, True
        sim = SequenceMatcher(None, p_norm, n_norm).ratio()
        if sim >= 0.72:
            return 2.6 * sim - time_penalty, True
    return -1.85, False


@dataclass(frozen=True)
class StitchResult:
    """단어 시퀀스 경계 봉합 결과."""

    kept_prev: list[AsrWord]
    kept_next: list[AsrWord]
    matched_count: int = 0
    best_score: float = 0.0
    used_anchor: bool = False

    @property
    def merged(self) -> list[AsrWord]:
        return [*self.kept_prev, *self.kept_next]


class TimeAwareWordStitcher:
    """시간 제약 Smith-Waterman 국소 정렬 + Center-Crop 단어 경계 봉합기.

    VAD 분할 경계와 청크 경계 모두 동일한 단일 알고리즘으로 처리하여
    문자열 휴리스틱 분산으로 인한 중복·누락 악순환을 제거합니다.
    """

    def __init__(
        self,
        *,
        max_time_delta: float = 1.45,
        tail_window_sec: float = 6.5,
        head_window_sec: float = 6.5,
        gap_penalty: float = -1.25,
    ) -> None:
        self.max_time_delta = max(0.3, float(max_time_delta))
        self.tail_window_sec = max(1.0, float(tail_window_sec))
        self.head_window_sec = max(1.0, float(head_window_sec))
        self.gap_penalty = float(gap_penalty)

    def stitch(
        self,
        prev_words: Sequence[AsrWord],
        next_words: Sequence[AsrWord],
        *,
        allow_trim_prev: bool = True,
        boundary_sec: Optional[float] = None,
        language: str = "",
    ) -> StitchResult:
        """이전 단어열과 새 단어열을 중복·누락 없이 봉합합니다.

        Args:
            prev_words: 이전 윈도우/청크의 단어열.
            next_words: 새 윈도우/청크의 단어열.
            allow_trim_prev: True면 이전 단어열 끝 edge도 앵커 기준으로 Center-Crop 절단 허용
                (미발행 윈도우·Holdback 버퍼용). False면 이미 확정된 이전 단어열을 보존하고
                새 단어열의 중복 머리만 절단.
            boundary_sec: 두 윈도우의 물리적 분할 경계 시각(초). Center-Crop 앵커 선정 및
                앵커 부재 시 시간 중점 절단 기준으로 사용.
            language: 언어 코드(CJK 무공백 언어 판별용).
        """
        prev_list = list(prev_words or [])
        next_list = list(next_words or [])
        if not prev_list:
            return StitchResult(kept_prev=[], kept_next=next_list)
        if not next_list:
            return StitchResult(kept_prev=prev_list, kept_next=[])

        prev_end = float(prev_list[-1].end_sec)
        next_start = float(next_list[0].start_sec)

        # 시간적으로 완전히 분리된 순차 발화는 정렬 없이 즉시 연결
        if next_start > prev_end + self.max_time_delta:
            return StitchResult(kept_prev=prev_list, kept_next=next_list)

        # 이전 단어열 꼬리 후보 추출
        tail_cutoff = prev_end - self.tail_window_sec
        p_off = 0
        for idx in range(len(prev_list) - 1, -1, -1):
            if float(prev_list[idx].end_sec) < tail_cutoff:
                p_off = idx + 1
                break
        prev_tail = prev_list[p_off:]
        if not prev_tail:
            prev_tail = prev_list[-1:]
            p_off = len(prev_list) - 1

        # 새 단어열 머리 후보 추출
        head_cutoff = prev_end + self.head_window_sec
        n_lim = len(next_list)
        for idx, w in enumerate(next_list):
            if float(w.start_sec) > head_cutoff:
                n_lim = idx
                break
        next_head = next_list[: max(1, n_lim)]

        sample_text = " ".join(w.text for w in prev_tail[-6:] + next_head[:6])
        spaceless = is_spaceless_cjk(language, sample_text)

        matched_pairs, best_score = self._local_align(prev_tail, next_head, spaceless=spaceless)
        if self._is_valid_anchor(prev_tail, next_head, matched_pairs, best_score, spaceless=spaceless):
            if allow_trim_prev:
                pi_cut, ni_cut = self._select_center_anchor(
                    prev_tail, next_head, matched_pairs, boundary_sec=boundary_sec
                )
                ni_cut = self._consume_split_compound_tail(prev_tail[pi_cut], next_list, ni_cut)
                kept_prev = prev_list[: p_off + pi_cut + 1]
                kept_next = next_list[ni_cut + 1 :]
                prev_after = prev_tail[pi_cut + 1 :]
                if prev_after:
                    next_first = kept_next[0] if kept_next else None
                    next_first_start = float(next_first.start_sec) if next_first is not None else float("inf")
                    next_first_norm = normalize_word_token(next_first.text) if next_first is not None else ""
                    anchor_next_norm = normalize_word_token(next_list[ni_cut].text)
                    preserved_tail: list[AsrWord] = []
                    for pw in prev_after:
                        pw_norm = normalize_word_token(pw.text)
                        if float(pw.end_sec) > next_first_start + 0.12:
                            break
                        if next_first_norm and pw_norm == next_first_norm:
                            break
                        if pw_norm and pw_norm == anchor_next_norm:
                            continue
                        preserved_tail.append(pw)
                    if preserved_tail:
                        kept_prev = [*kept_prev, *preserved_tail]
            else:
                pi_last, ni_last = matched_pairs[-1]
                ni_last = self._consume_split_compound_tail(prev_tail[pi_last], next_list, ni_last)
                kept_prev = prev_list
                kept_next = next_list[ni_last + 1 :]
            return StitchResult(
                kept_prev=kept_prev,
                kept_next=kept_next,
                matched_count=len(matched_pairs),
                best_score=best_score,
                used_anchor=True,
            )

        # 앵커 미발견 시: 실제로 시간대가 겹치는 경우에만 [next_start, prev_end] 내부로 클램핑된 중점에서 무누락 분할
        if next_start < prev_end - 0.05:
            raw_cut = (
                float(boundary_sec)
                if boundary_sec is not None
                else 0.5 * (prev_end + next_start)
            )
            cut_t = min(prev_end, max(next_start, raw_cut))
            if allow_trim_prev:
                kept_prev = [w for w in prev_list if _word_mid_sec(w) <= cut_t]
                kept_next = [w for w in next_list if _word_mid_sec(w) > cut_t]
                # 양쪽 중 한쪽이 통째 비는 극단 경계 방지
                if not kept_prev and prev_list:
                    kept_prev = prev_list[:p_off]
            else:
                kept_prev = prev_list
                kept_next = [
                    w
                    for w in next_list
                    if _word_mid_sec(w) > prev_end - 0.04
                    and (
                        float(w.start_sec) >= prev_end - 0.12
                        or (prev_end - float(w.start_sec)) <= 0.50 * max(0.05, float(w.end_sec) - float(w.start_sec))
                    )
                ]
            return StitchResult(kept_prev=kept_prev, kept_next=kept_next, used_anchor=False)

        return StitchResult(kept_prev=prev_list, kept_next=next_list, used_anchor=False)

    def _local_align(
        self,
        prev_tail: Sequence[AsrWord],
        next_head: Sequence[AsrWord],
        *,
        spaceless: bool,
    ) -> tuple[list[tuple[int, int]], float]:
        """Smith-Waterman 국소 시퀀스 정렬로 최고 점수 매칭 쌍 목록을 반환합니다."""
        m = len(prev_tail)
        n = len(next_head)
        if m == 0 or n == 0:
            return [], 0.0

        # DP 테이블: score[i][j], trace[i][j] (0=stop, 1=diag, 2=up, 3=left)
        scores = [[0.0] * (n + 1) for _ in range(m + 1)]
        trace = [[0] * (n + 1) for _ in range(m + 1)]
        strong = [[False] * (n + 1) for _ in range(m + 1)]

        best_val = 0.0
        best_pos = (0, 0)

        for i in range(1, m + 1):
            pw = prev_tail[i - 1]
            s_row = scores[i]
            s_prev = scores[i - 1]
            t_row = trace[i]
            st_row = strong[i]
            for j in range(1, n + 1):
                m_score, is_strong = _token_match_score(
                    pw,
                    next_head[j - 1],
                    max_time_delta=self.max_time_delta,
                    spaceless=spaceless,
                )
                diag = s_prev[j - 1] + m_score
                up = s_prev[j] + self.gap_penalty
                left = s_row[j - 1] + self.gap_penalty

                val = 0.0
                direction = 0
                if diag >= up and diag >= left and diag > 0.0:
                    val = diag
                    direction = 1
                elif up >= left and up > 0.0:
                    val = up
                    direction = 2
                elif left > 0.0:
                    val = left
                    direction = 3

                s_row[j] = val
                t_row[j] = direction
                st_row[j] = is_strong and direction == 1

                if val > best_val:
                    best_val = val
                    best_pos = (i, j)

        if best_val <= 0.0:
            return [], 0.0

        pairs: list[tuple[int, int]] = []
        ci, cj = best_pos
        while ci > 0 and cj > 0 and trace[ci][cj] != 0:
            d = trace[ci][cj]
            if d == 1:
                if strong[ci][cj]:
                    pairs.append((ci - 1, cj - 1))
                ci -= 1
                cj -= 1
            elif d == 2:
                ci -= 1
            else:
                cj -= 1
        pairs.reverse()
        return pairs, best_val

    def _is_valid_anchor(
        self,
        prev_tail: Sequence[AsrWord],
        next_head: Sequence[AsrWord],
        pairs: list[tuple[int, int]],
        best_score: float,
        *,
        spaceless: bool,
    ) -> bool:
        """국소 정렬 결과가 실제 경계 겹침 앵커인지 검증합니다."""
        if not pairs:
            return False

        # 다중 단어 매칭 (2단어 이상): 경계 근처에서 연속 정렬된 경우 강하게 신뢰
        if len(pairs) >= 2 and best_score >= 3.2:
            # 매칭 영역이 prev_tail 끝쪽 또는 next_head 앞쪽과 맞물려 있어야 함
            first_pi, first_ni = pairs[0]
            last_pi, last_ni = pairs[-1]
            tail_remain = (len(prev_tail) - 1) - last_pi
            if tail_remain <= 5 and first_ni <= 6:
                return True
            if best_score >= 6.0 and tail_remain <= 8 and first_ni <= 8:
                return True

        # 단일 단어 매칭 (예: 'Adam' / 'Adam had been', 'ChatGPT' / 'Chat GPT'):
        # 엄격한 경계 근접성 + 시간 근접성 조건을 만족할 때만 1단어 중복 제거 허용
        if len(pairs) == 1:
            pi, ni = pairs[0]
            pw = prev_tail[pi]
            nw = next_head[ni]
            p_norm = normalize_word_token(pw.text)
            n_norm = normalize_word_token(nw.text)
            if not p_norm or not n_norm:
                return False
            dt = abs(_word_mid_sec(pw) - _word_mid_sec(nw))
            tail_remain = (len(prev_tail) - 1) - pi
            if tail_remain > 2 or ni > 2:
                return False
            if p_norm != n_norm:
                # 경계 바로 맞닿은 복합어/접미어 분할('chatgpt' ↔ 'gpt') 허용
                min_l = min(len(p_norm), len(n_norm))
                is_compound = (
                    (not spaceless)
                    and min_l >= 3
                    and tail_remain == 0
                    and ni <= 1
                    and dt <= 0.60
                    and (
                        p_norm.endswith(n_norm)
                        or n_norm.endswith(p_norm)
                        or p_norm.startswith(n_norm)
                        or n_norm.startswith(p_norm)
                    )
                )
                return is_compound
            if spaceless:
                return len(p_norm) >= 2 and dt <= 0.45
            if p_norm in _SHORT_FUNCTION_WORDS and len(p_norm) <= 2:
                return dt <= 0.25 and tail_remain == 0 and ni == 0
            return len(p_norm) >= 2 and dt <= 0.55

        return False

    @staticmethod
    def _consume_split_compound_tail(
        anchor_prev: AsrWord,
        next_list: Sequence[AsrWord],
        ni_idx: int,
    ) -> int:
        """이전 1단어 복합어('ChatGPT')가 다음 청크에서 2토큰('chat'+'GPT')으로 쪼개진 경우 뒷토큰까지 소비합니다."""
        if ni_idx + 1 >= len(next_list):
            return ni_idx
        p_norm = normalize_word_token(anchor_prev.text)
        n1 = normalize_word_token(next_list[ni_idx].text)
        n2 = normalize_word_token(next_list[ni_idx + 1].text)
        if not p_norm or not n1 or not n2:
            return ni_idx
        if len(p_norm) > len(n1) and p_norm == f"{n1}{n2}":
            if abs(_word_mid_sec(anchor_prev) - _word_mid_sec(next_list[ni_idx + 1])) <= 0.85:
                return ni_idx + 1
        return ni_idx

    @staticmethod
    def _select_center_anchor(
        prev_tail: Sequence[AsrWord],
        next_head: Sequence[AsrWord],
        pairs: list[tuple[int, int]],
        *,
        boundary_sec: Optional[float],
    ) -> tuple[int, int]:
        """Center-Crop 원리에 따라 두 윈도우의 중심부에 가장 공정한 봉합 앵커 쌍을 선택합니다."""
        if len(pairs) == 1:
            return pairs[0]
        if boundary_sec is not None:
            return min(
                pairs,
                key=lambda pair: abs(
                    0.5 * (_word_mid_sec(prev_tail[pair[0]]) + _word_mid_sec(next_head[pair[1]]))
                    - float(boundary_sec)
                ),
            )
        return pairs[len(pairs) // 2]


def _choose_ja_holdback_cut(
    word_list: Sequence[AsrWord],
    *,
    base_cut: int,
    earliest_hold_sec: float,
    chunk_end_sec: float,
    speaker_breaks: Optional[frozenset[int]] = None,
) -> int:
    """일본어 청크 말미 Holdback 경계에서 복합어·가타카나·조사 직전 절단을 회피하는 분할 인덱스를 찾습니다."""
    n = len(word_list)
    if base_cut <= 0 or base_cut >= n:
        return base_cut

    max_hold_span = max(0.8, float(chunk_end_sec) - float(earliest_hold_sec))
    lo = max(1, base_cut - 6)
    hi = min(n - 1, base_cut + 2)
    best_k = base_cut
    best_score = float("inf")

    for k in range(lo, hi + 1):
        left_w = word_list[k - 1]
        right_w = word_list[k]
        # max_holdback_sec 상한 및 최소 꼬리 유예 보호
        if float(left_w.end_sec) < earliest_hold_sec:
            continue
        if float(right_w.start_sec) > float(chunk_end_sec) - 0.35:
            continue

        prev2_tok = (word_list[k - 2].text or "").strip() if k >= 2 else ""
        left_tok = (left_w.text or "").strip()
        right_tok = (right_w.text or "").strip()
        b_gap = float(right_w.start_sec) - float(left_w.end_sec)
        score, _reason = score_ja_word_boundary(prev2_tok, left_tok, right_tok, b_gap)
        if speaker_breaks and k in speaker_breaks:
            score -= 12.0
        score += abs(k - base_cut) * 0.35

        if score < best_score - 1e-6:
            best_score = score
            best_k = k

    # 짧은 보류 가능 꼬리 구간 전체에 안전한 경계가 없으면(예: `料理|って`) max_holdback_sec 내에서 통째 이월
    if (
        best_score >= 4.0
        and base_cut <= 5
        and float(word_list[0].start_sec) >= earliest_hold_sec
        and (float(word_list[-1].end_sec) - float(word_list[0].start_sec)) <= max_hold_span * 0.90
    ):
        return 0
    return best_k


def split_committed_and_holdback_words(
    words: Sequence[AsrWord],
    *,
    chunk_end_sec: float,
    is_final_chunk: bool = False,
    holdback_sec: float = 1.6,
    max_holdback_sec: float = 4.2,
    silence_flush_margin_sec: float = 0.65,
    pause_cut_gap_sec: float = 0.38,
    language: str = "",
    speaker_breaks: Optional[frozenset[int]] = None,
) -> tuple[list[AsrWord], list[AsrWord]]:
    """청크 끝 미완결 꼬리를 다음 청크로 이월(Uncommitted Tail Holdback)해 경계 충돌을 원천 방지합니다.

    - 영상 끝/마지막 구간(`is_final_chunk=True`)이거나 청크 끝에 충분한 무음 휴지기가 있으면
      전량 즉시 확정(committed)합니다.
    - 발화가 청크 끝에 걸려 있으면 `chunk_end_sec - holdback_sec` 이전의 가장 가까운
      문장 종결 부호 또는 호흡 휴지 지점에서 잘라 앞부분만 확정하고 미완결 꼬리는 보류합니다.
    """
    word_list = list(words or [])
    if not word_list or is_final_chunk:
        return word_list, []

    last_end = float(word_list[-1].end_sec)
    # 청크 끝이 이미 명확한 무음 휴지기이거나 청크 말미 0.20s 이상 앞에서 문장이 완전 종결(.!?。！？)되었으면
    # 절 내부를 반으로 자르지 않고 즉시 전량 확정
    if last_end <= float(chunk_end_sec) - float(silence_flush_margin_sec) or (
        last_end <= float(chunk_end_sec) - 0.20
        and ends_with_sentence_punct((word_list[-1].text or "").strip())
    ):
        return word_list, []

    safe_cut_sec = float(chunk_end_sec) - max(0.4, float(holdback_sec))
    earliest_hold_sec = float(chunk_end_sec) - max(float(holdback_sec) + 0.5, float(max_holdback_sec))
    is_ja = (language or "").split("-")[0].strip().lower() == "ja"

    # 1순위: safe_cut_sec 이전의 가장 최근 문장 종결 부호(.?!。！？) 뒤에서 분할
    for idx in range(len(word_list) - 1, -1, -1):
        w = word_list[idx]
        if float(w.end_sec) > safe_cut_sec:
            continue
        if float(w.end_sec) < earliest_hold_sec:
            break
        if ends_with_sentence_punct((w.text or "").strip()):
            return word_list[: idx + 1], word_list[idx + 1 :]

    # 2순위: 청크 말미 보류 범위 내 화자 전환 경계 우선 분할
    if speaker_breaks:
        for idx in sorted(speaker_breaks, reverse=True):
            if 0 < idx < len(word_list):
                prev_end = float(word_list[idx - 1].end_sec)
                if earliest_hold_sec <= prev_end <= safe_cut_sec + 0.35:
                    return word_list[:idx], word_list[idx:]

    # 3순위: safe_cut_sec 이전의 명확한 호흡 휴지(pause_cut_gap_sec 이상)에서 분할
    for idx in range(len(word_list) - 2, -1, -1):
        w = word_list[idx]
        nxt = word_list[idx + 1]
        if float(w.end_sec) > safe_cut_sec:
            continue
        if float(w.end_sec) < earliest_hold_sec:
            break
        gap = float(nxt.start_sec) - float(w.end_sec)
        if gap >= pause_cut_gap_sec:
            if is_ja and gap < 0.48:
                prev2_tok = (word_list[idx - 1].text or "").strip() if idx >= 1 else ""
                b_sc, _ = score_ja_word_boundary(prev2_tok, (w.text or "").strip(), (nxt.text or "").strip(), gap)
                if b_sc >= 6.0:
                    continue
            return word_list[: idx + 1], word_list[idx + 1 :]

    # 4순위: 보류 한도 직전(extended_hold_sec, 최대 ~6.2s)에 최근 문장·휴지 경계가 있고
    # 남은 미완결 절 전체가 5.5초 이하이면 절 중간 절단 대신 통째로 이월해 다음 청크에서 병합
    extended_hold_sec = float(chunk_end_sec) - min(
        max(float(holdback_sec) + 1.5, float(max_holdback_sec)) + 1.8,
        6.2,
    )
    if extended_hold_sec < earliest_hold_sec:
        for idx in range(len(word_list) - 1, -1, -1):
            w = word_list[idx]
            w_end = float(w.end_sec)
            if w_end > safe_cut_sec:
                continue
            if w_end < extended_hold_sec:
                break
            if ends_with_sentence_punct((w.text or "").strip()):
                if idx + 1 < len(word_list) and (last_end - float(word_list[idx + 1].start_sec)) <= 5.5:
                    return word_list[: idx + 1], word_list[idx + 1 :]
                break
            if idx + 1 < len(word_list):
                gap = float(word_list[idx + 1].start_sec) - w_end
                if gap >= pause_cut_gap_sec and (last_end - float(word_list[idx + 1].start_sec)) <= 5.5:
                    return word_list[: idx + 1], word_list[idx + 1 :]

    # 문장이 길게 이어진 경우 safe_cut_sec 경계에서 보류 (일본어는 P4-B 비용 탐색으로 단어 내부 절단 회피)
    # (단, 전체가 max_holdback_sec 이내이고 앞쪽 확정부가 1~3단어 미완결 고아 조각이면 통째 보류)
    cut_idx = len(word_list)
    for idx, w in enumerate(word_list):
        if float(w.start_sec) >= safe_cut_sec:
            cut_idx = idx
            break
    if 0 < cut_idx < len(word_list):
        if is_ja:
            cut_idx = _choose_ja_holdback_cut(
                word_list,
                base_cut=cut_idx,
                earliest_hold_sec=earliest_hold_sec,
                chunk_end_sec=float(chunk_end_sec),
                speaker_breaks=speaker_breaks,
            )
            if cut_idx == 0:
                return [], word_list
        elif cut_idx > 3:
            # 영문·라틴어에서 쉼표가 없는 관사·전치사·접속사 직후 절단을 피하기 위해 최대 2단어 후퇴
            for shift in range(0, min(3, cut_idx - 2)):
                cand_idx = cut_idx - shift
                prev_tok = (word_list[cand_idx - 1].text or "").strip().lower()
                if prev_tok.endswith(",") or prev_tok not in {
                    "a", "an", "the", "of", "to", "in", "into", "on", "at",
                    "for", "with", "and", "or", "but", "my", "your", "our", "its",
                }:
                    cut_idx = cand_idx
                    break
        if cut_idx > 3 or float(word_list[0].start_sec) < earliest_hold_sec or (is_ja and cut_idx >= 2):
            return word_list[:cut_idx], word_list[cut_idx:]

    # 전체 청크가 holdback 구간보다 짧으면 다음 청크 문맥과 합칠 수 있도록 보류
    if float(word_list[0].start_sec) >= earliest_hold_sec:
        return [], word_list
    return word_list, []
