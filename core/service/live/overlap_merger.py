"""실시간 자막 청크 경계 중복 판정·타임라인 클리핑·세그먼트 오프셋 유틸리티."""

from __future__ import annotations

import re
from collections.abc import Set
from dataclasses import replace
from difflib import SequenceMatcher
from typing import Any, Optional, Sequence

from core.domain.models import SubtitleSegment
from core.infra.asr.segment_coalescer import normalize_stage_cue_key


def _has_corrupted_spaceless_korean(
    segments: Sequence[Any],
    detected_lang: Optional[str] = None,
) -> bool:
    """이전 버전 버그로 한국어 띄어쓰기가 전면 소실되거나 \\ufffd가 남은 저장 자막인지 판별합니다."""
    if not segments:
        return False
    lang_base = str(detected_lang or "").split("-")[0].strip().lower()
    ko_texts: list[str] = []
    for seg in segments:
        raw = str(getattr(seg, "source_text", getattr(seg, "text", "")) or "").strip()
        if not raw:
            continue
        if "\ufffd" in raw:
            return True
        if len(re.findall(r"[\uac00-\ud7af]", raw)) >= 8:
            ko_texts.append(raw)
    if lang_base and lang_base not in ("", "auto", "ko"):
        return False
    if len(ko_texts) < 3:
        return False
    no_space_cnt = sum(1 for t in ko_texts if " " not in t)
    return (no_space_cnt / len(ko_texts)) >= 0.8


_DUP_STRIP_RE = re.compile(r"[^\w\s']+", re.UNICODE)
_DUP_STOPWORDS: frozenset[str] = frozenset(
    {
        "i", "me", "my", "you", "your", "he", "she", "it", "we", "they",
        "this", "that", "it's", "that's", "i'm", "you're", "we're", "they're",
        "is", "are", "was", "were", "be", "been", "am",
        "a", "an", "the", "and", "or", "but", "so", "if",
        "in", "on", "at", "to", "for", "of", "with", "as", "not", "no",
        "don't", "didn't", "can't", "won't",
    }
)


def _dup_tokens_and_compact(text: str) -> tuple[str, list[str]]:
    """중복·겹침 비교를 위해 구두점을 제거한 소문자 문자열과 단어 토큰 리스트를 반환합니다."""
    cleaned = _DUP_STRIP_RE.sub(" ", (text or "").strip().lower())
    words = [tok for tok in (w.strip("'") for w in cleaned.split()) if tok]
    return " ".join(words), words


def _analyze_overlap_duplicate(
    existing: SubtitleSegment,
    cand: SubtitleSegment,
    cand_start: float,
    cand_end: float,
) -> tuple[bool, bool]:
    """기존 세그먼트와 후보 세그먼트가 청크 경계 중복/동일 발화인지 판정합니다.

    Returns:
        `(is_duplicate, should_replace_existing)`
    """
    ex_s = float(existing.start_sec)
    ex_e = float(existing.end_sec)
    start_diff = abs(ex_s - cand_start)
    overlap_sec = min(ex_e, cand_end) - max(ex_s, cand_start)
    seam_gap = cand_start - ex_e
    sequentially_disjoint = cand_start >= ex_e - 0.04 or ex_s >= cand_end - 0.04
    timing_matches = overlap_sec > 0.04 or start_diff <= 0.55 or (not sequentially_disjoint and overlap_sec > -0.15)
    # Distant cues cannot match any of the duplicate or seam rules below.
    if start_diff > 1.5 and not timing_matches and not -0.10 <= seam_gap <= 0.45:
        return False, False

    ex_clean, ex_words = _dup_tokens_and_compact(existing.source_text)
    cand_clean, cand_words = _dup_tokens_and_compact(cand.source_text)
    ex_compact = ex_clean.replace(" ", "")
    cand_compact = cand_clean.replace(" ", "")

    # 1) 완전 동일/정확 일치 문장 중복 (단, Quality Gate/timing_fit/Tier-2 번역 개선 업데이트는 교체 허용)
    if cand_clean and ex_clean == cand_clean and start_diff <= 1.5:
        cand_tier = str(getattr(cand, "tier", "") or "")
        ex_tier = str(getattr(existing, "tier", "") or "")
        cand_tr = str(getattr(cand, "translated_text", "") or "").strip()
        ex_tr = str(getattr(existing, "translated_text", "") or "").strip()
        cand_dub = str(getattr(cand, "dub_text", "") or "").strip()
        ex_dub = str(getattr(existing, "dub_text", "") or "").strip()
        is_dub_upgrade = bool(cand_dub and cand_dub != ex_dub)
        is_translation_upgrade = is_dub_upgrade or bool(
            cand_tr
            and cand_tr != ex_tr
            and (
                cand_tier == "refined"
                or (ex_tier == "draft" and cand_tier in ("final", "refined"))
            )
        )
        return True, is_translation_upgrade

    ex_dur = max(0.05, ex_e - ex_s)
    cand_dur = max(0.05, cand_end - cand_start)
    # 후보가 기존 세그먼트보다 0.85초 넘게 뒤에서 시작한 경우(청크 경계 후속 발화) 기존 앞부분 대사를 덮어쓰지 않음
    same_origin_for_replace = cand_start <= ex_s + 0.85
    cand_is_fuller = same_origin_for_replace and (
        (len(cand_compact) >= max(len(ex_compact) + 4, int(len(ex_compact) * 1.15)) and cand_end >= ex_e + 0.15)
        or (ex_dur <= 0.45 and cand_dur > ex_dur * 1.5 and cand_end > ex_e + 0.3)
    )

    # 2) 시간대가 실제로 겹치거나(>=0.04초) 시작 시점이 거의 동일한 유사 발화
    # (비겹침 순차 문장이 기능어 'It's'/'I' 공유만으로 오인 삭제되는 현상 방지)
    if timing_matches:
        ex_content = {w for w in ex_words if w not in _DUP_STOPWORDS and len(w) >= 2}
        cand_content = {w for w in cand_words if w not in _DUP_STOPWORDS and len(w) >= 2}
        if ex_content and cand_content:
            inter = len(ex_content & cand_content)
            token_ov = inter / max(1, min(len(ex_content), len(cand_content)))
            ov_threshold = 0.52
        elif ex_words and cand_words:
            ex_set = set(ex_words)
            cand_set = set(cand_words)
            inter = len(ex_set & cand_set)
            token_ov = inter / max(1, min(len(ex_set), len(cand_set)))
            ov_threshold = 0.75
        else:
            token_ov = 0.0
            ov_threshold = 1.0

        seq_ratio = (
            SequenceMatcher(None, ex_compact, cand_compact).ratio()
            if ex_compact and cand_compact
            else 0.0
        )
        shorter, longer = (
            (ex_compact, cand_compact) if len(ex_compact) <= len(cand_compact) else (cand_compact, ex_compact)
        )
        substring_hit = len(shorter) >= 8 and shorter in longer

        # 시작·종료 시점이 모두 어긋난 연속 문장 이음매는 기능어 우연 중복으로 병합하지 않음
        # (예: 앞 문장 '81.81->85.65'가 뒤쪽 짧은 문장 '#27 85.41->86.85'보다 늦게 병합될 때 끝부분 2단어 겹침만으로 통째 삭제 방지)
        disjoint_continuation = (
            sequentially_disjoint
            or (cand_start >= ex_s + 1.00 and cand_end >= ex_e + 0.25)
            or (ex_s >= cand_start + 1.00 and ex_e >= cand_end + 0.25)
        )
        # 시점이 >=1.0초 떨어져 있고 후보가 4개 이상(50%+) 새로운 내용어를 담고 있으면 꼬리 겹침으로 삭제하지 않음
        novel_cand_cnt = len(cand_content - ex_content) if cand_content else 0
        has_rich_novel_content = (
            abs(cand_start - ex_s) >= 1.00
            and not substring_hit
            and novel_cand_cnt >= 4
            and (novel_cand_cnt / max(1, len(cand_content))) >= 0.50
        )
        is_short_tail_continuation = False
        if disjoint_continuation and len(ex_words) >= 4 and len(cand_words) <= 8:
            tail_window = set(ex_words[-6:]) if cand_start >= ex_s else set(cand_words[-6:])
            probe_words = cand_words if cand_start >= ex_s else ex_words
            novel_tail_words = [w for w in probe_words if w not in tail_window]
            is_short_tail_continuation = len(novel_tail_words) <= 3
        token_hit = (
            not disjoint_continuation or is_short_tail_continuation
        ) and (not has_rich_novel_content) and token_ov >= ov_threshold

        if (
            token_hit
            or (not has_rich_novel_content and seq_ratio >= (0.78 if sequentially_disjoint else 0.64))
            or substring_hit
        ):
            return True, cand_is_fuller

    # 3) 발화 시작 시점이 0.38초 미만으로 사실상 동일한 두 세그먼트(0.35초 겹침 플래시 방지)
    if start_diff < 0.38:
        return True, cand_is_fuller

    # 4) 청크 이음매에서 직전 문장 꼬리(3+단어)를 그대로 반복한 짧은 꼬리 파편 차단
    #    (새로운 핵심 내용어 'consciousness' 등이나 공백이 넓은 병렬 대사 "'...arousal.' / 'It shuts off consciousness, right?'" 오인 삭제 방지)
    if -0.10 <= seam_gap <= 0.45 and len(ex_words) >= 4 and 2 <= len(cand_words) <= 8:
        tail_set = set(ex_words[-6:])
        head_words = cand_words[: min(5, len(cand_words))]
        head_overlap = sum(1 for w in head_words if w in tail_set)
        head_content_overlap = sum(1 for w in head_words if w in tail_set and w not in _DUP_STOPWORDS)
        novel_words = [w for w in cand_words if w not in tail_set]
        novel_content = [w for w in novel_words if w not in _DUP_STOPWORDS]
        if head_overlap >= 3 and (
            len(novel_content) == 0
            or (
                seam_gap <= 0.12
                and head_content_overlap >= 2
                and len(novel_words) <= 3
                and len(novel_content) <= 1
            )
        ):
            return True, False

    return False, False


def merge_candidate_segments(
    segments: list[SubtitleSegment],
    next_seg_id: int,
    candidates: list[SubtitleSegment],
    *,
    updated_out: Optional[list[SubtitleSegment]] = None,
    protected_indices: Set[int] = frozenset(),
) -> tuple[list[SubtitleSegment], int]:
    """후보 세그먼트 목록을 기존 `segments`에 병합하고 `(신규 추가 목록, 갱신된 next_seg_id)`를 반환합니다."""
    added: list[SubtitleSegment] = []
    updated_seen: set[int] = set()
    cur_next_id = int(next_seg_id)

    for cand in candidates:
        start = max(0.0, float(cand.start_sec))
        raw_end = float(cand.end_sec)
        if raw_end <= start + 0.02:
            continue

        # 단어 정렬 기반 자막은 이미 음향 경계를 갖추고 있으므로 글자수 휴리스틱으로 늘리거나 자르지 않음
        end = raw_end

        duplicate = False
        replace_target: Optional[SubtitleSegment] = None
        for existing in segments:
            is_dup, should_replace = _analyze_overlap_duplicate(existing, cand, start, end)
            if is_dup:
                duplicate = True
                if should_replace and existing.index not in protected_indices:
                    replace_target = existing
                break

        if duplicate:
            if replace_target is not None:
                merged_end = round(max(float(replace_target.end_sec), end), 3)
                for other in segments:
                    if other is replace_target:
                        continue
                    if float(replace_target.start_sec) < float(other.start_sec) < merged_end:
                        merged_end = round(
                            max(float(replace_target.start_sec) + 0.20, float(other.start_sec) - 0.02),
                            3,
                        )
                replace_target.end_sec = merged_end
                replace_target.source_text = cand.source_text
                replace_target.translated_text = cand.translated_text
                replace_target.source_lang = cand.source_lang
                replace_target.target_lang = cand.target_lang
                replace_target.translation_cache_key = cand.translation_cache_key
                if getattr(cand, "dub_text", ""):
                    replace_target.dub_text = cand.dub_text
                    replace_target.dub_text_auto = bool(getattr(cand, "dub_text_auto", False))
                elif getattr(replace_target, "dub_text_auto", False):
                    replace_target.dub_text = ""
                    replace_target.dub_text_auto = False
                if cand.tier:
                    replace_target.tier = cand.tier
                if getattr(cand, "speaker", ""):
                    replace_target.speaker = cand.speaker
                    replace_target.speaker_gender = getattr(cand, "speaker_gender", "")
                    replace_target.voice_id = getattr(cand, "voice_id", "")
                if updated_out is not None and replace_target.index not in updated_seen:
                    updated_out.append(replace_target)
                    updated_seen.add(replace_target.index)
            continue

        # 중간 대사 없이 동일한 무대 태그([music]/[음악] 등)가 직전 큐와 연속되면 중복 추가를 생략
        cand_stage_key = normalize_stage_cue_key(cand.source_text) or normalize_stage_cue_key(cand.translated_text)
        if cand_stage_key is not None and segments:
            preceding = [s for s in segments if float(s.start_sec) <= start]
            if preceding:
                last_prev = max(preceding, key=lambda s: float(s.start_sec))
                prev_stage_key = normalize_stage_cue_key(last_prev.source_text) or normalize_stage_cue_key(
                    last_prev.translated_text
                )
                if prev_stage_key == cand_stage_key:
                    continue

        # 인접 세그먼트와 타임라인이 겹치지 않도록 클리핑(0.02초 안전 간격 확보)
        for existing in segments:
            if existing.start_sec <= start < existing.end_sec:
                if existing.index in protected_indices:
                    start = round(existing.end_sec + 0.02, 3)
                    if end <= start + 0.05:
                        break
                    continue
                clipped_end = round(
                    max(existing.start_sec + 0.20, min(existing.end_sec, start - 0.02)),
                    3,
                )
                if abs(clipped_end - existing.end_sec) >= 0.01:
                    existing.end_sec = clipped_end
                    if updated_out is not None and existing.index not in updated_seen:
                        updated_out.append(existing)
                        updated_seen.add(existing.index)
                if start <= existing.end_sec:
                    start = round(existing.end_sec + 0.02, 3)
            elif start < existing.start_sec < end:
                latest_end = existing.start_sec - 0.02
                end = round(latest_end if existing.index in protected_indices else max(start + 0.20, latest_end), 3)
                if end <= start + 0.05:
                    break

        if end <= start + 0.05:
            continue

        new_seg = SubtitleSegment(
            index=cur_next_id,
            start_sec=round(start, 3),
            end_sec=round(end, 3),
            source_text=cand.source_text,
            translated_text=cand.translated_text,
            source_lang=cand.source_lang,
            target_lang=cand.target_lang,
            tier=cand.tier,
            speaker=getattr(cand, "speaker", ""),
            speaker_gender=getattr(cand, "speaker_gender", ""),
            voice_id=getattr(cand, "voice_id", ""),
            speech_onset_sec=getattr(cand, "speech_onset_sec", None),
            translation_cache_key=cand.translation_cache_key,
        )
        cur_next_id += 1
        segments.append(new_seg)
        added.append(new_seg)

    if added or updated_seen:
        segments.sort(key=lambda s: (s.start_sec, s.end_sec))
    return added, cur_next_id


def shift_segments_by_offset(
    segments: list[SubtitleSegment], offset_sec: float = 0.0
) -> list[SubtitleSegment]:
    """자막 세그먼트 타임스탬프를 전역 싱크 오프셋(`offset_sec`)만큼 비파괴적으로 이동합니다."""
    shift = float(offset_sec or 0.0)
    if abs(shift) < 1e-4:
        return segments
    shifted: list[SubtitleSegment] = []
    for seg in segments:
        new_start = max(0.0, round(float(seg.start_sec) + shift, 3))
        new_end = max(new_start + 0.2, round(float(seg.end_sec) + shift, 3))
        shifted.append(replace(seg, start_sec=new_start, end_sec=new_end))
    return shifted
