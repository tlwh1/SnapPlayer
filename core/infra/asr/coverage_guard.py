"""VAD 발화 구간 대비 ASR 출력 공백을 감시·치유하는 Coverage Invariant Gate.

VAD가 명확한 활성 발화로 판정한 시간 구간에 최종 단어 타임라인이 일정 시간(기본 1.6초)
이상 비어 있으면 모델의 조용한 누락(예: TDT 전프레임 blank, 중간 건너뜀)으로 간주하고
자동으로 국소 재인식·봉합을 수행하는 불변식 가드레일입니다.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any, Callable, Optional, Sequence

import numpy as np

from core.domain.models import AsrWord
from core.infra.asr.word_stitcher import TimeAwareWordStitcher

logger = logging.getLogger("substream.asr.coverage_guard")


@dataclass(frozen=True)
class SpeechGap:
    """VAD 활성 발화 대비 ASR 단어가 누락된 시간 공백."""

    start_sec: float
    end_sec: float
    duration_sec: float
    rms: float
    active_ratio: float


def measure_active_speech_energy(
    audio_slice: Optional[np.ndarray],
    sample_rate: int = 16000,
    *,
    min_active_sec: float = 0.25,
    min_peak: float = 0.018,
    min_rms_floor: float = 0.008,
) -> tuple[bool, float, float]:
    """20ms 프레임 기준 활성 발화 에너지 존재 여부, 평균 RMS, 활성 프레임 비율을 반환합니다."""
    if audio_slice is None or sample_rate <= 0:
        return False, 0.0, 0.0
    n = len(audio_slice)
    if n < int(0.30 * sample_rate):
        return False, 0.0, 0.0

    hop = max(1, int(0.01 * sample_rate))
    win = max(1, int(0.02 * sample_rate))
    if n < win:
        return False, 0.0, 0.0

    peak = float(np.max(np.abs(audio_slice)))
    if peak < min_peak:
        return False, 0.0, 0.0

    rms_vals: list[float] = []
    for pos in range(0, n - win + 1, hop):
        frame = audio_slice[pos : pos + win]
        rms_vals.append(float(np.sqrt(np.mean(np.square(frame)))))
    if not rms_vals:
        return False, 0.0, 0.0

    mean_rms = float(np.mean(rms_vals))
    thresh = max(min_rms_floor, peak * 0.09)
    active_frames = sum(1 for r in rms_vals if r >= thresh)
    active_sec = active_frames * (hop / float(sample_rate))
    active_ratio = active_frames / float(len(rms_vals))
    is_active = active_sec >= min_active_sec and mean_rms >= (min_rms_floor * 0.85)
    return is_active, mean_rms, active_ratio


def has_active_speech_energy(
    audio_slice: Optional[np.ndarray],
    sample_rate: int = 16000,
    *,
    min_active_sec: float = 0.25,
) -> bool:
    """오디오 조각에 유효 발화 에너지가 충분히 존재하는지 판별합니다."""
    ok, _rms, _ratio = measure_active_speech_energy(
        audio_slice,
        sample_rate=sample_rate,
        min_active_sec=min_active_sec,
    )
    return ok


def _merge_intervals(intervals: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted((float(s), float(e)) for s, e in intervals if float(e) > float(s))
    if not ordered:
        return []
    merged: list[tuple[float, float]] = [ordered[0]]
    for st, ed in ordered[1:]:
        p_st, p_ed = merged[-1]
        if st <= p_ed + 1e-4:
            merged[-1] = (p_st, max(p_ed, ed))
        else:
            merged.append((st, ed))
    return merged


def find_uncovered_speech_gaps(
    audio: np.ndarray,
    sample_rate: int,
    vad_windows: Sequence[Any],
    words: Sequence[AsrWord],
    *,
    min_gap_sec: float = 1.6,
    pad_margin_sec: float = 0.25,
    min_active_sec: float = 0.45,
) -> list[SpeechGap]:
    """VAD 활성 윈도우 중 ASR 단어 타임라인으로 커버되지 않은 발화 공백을 탐지합니다."""
    if audio is None or len(audio) == 0 or sample_rate <= 0 or not vad_windows:
        return []

    total_sec = len(audio) / float(sample_rate)
    covered_raw = [
        (
            max(0.0, float(w.start_sec) - pad_margin_sec),
            min(total_sec, float(w.end_sec) + pad_margin_sec),
        )
        for w in (words or [])
    ]
    covered = _merge_intervals(covered_raw)

    vad_spans = _merge_intervals([
        (
            max(0.0, float(getattr(win, "start_sec", 0.0))),
            min(total_sec, float(getattr(win, "end_sec", 0.0))),
        )
        for win in vad_windows
    ])

    gaps: list[SpeechGap] = []
    for v_st, v_ed in vad_spans:
        cursor = v_st
        for c_st, c_ed in covered:
            if c_ed <= cursor:
                continue
            if c_st >= v_ed:
                break
            if c_st > cursor:
                _maybe_append_gap(
                    gaps,
                    audio,
                    sample_rate,
                    cursor,
                    min(v_ed, c_st),
                    min_gap_sec=min_gap_sec,
                    min_active_sec=min_active_sec,
                )
            cursor = max(cursor, min(v_ed, c_ed))
        if v_ed > cursor:
            _maybe_append_gap(
                gaps,
                audio,
                sample_rate,
                cursor,
                v_ed,
                min_gap_sec=min_gap_sec,
                min_active_sec=min_active_sec,
            )
    return gaps


def _maybe_append_gap(
    out: list[SpeechGap],
    audio: np.ndarray,
    sample_rate: int,
    start_sec: float,
    end_sec: float,
    *,
    min_gap_sec: float,
    min_active_sec: float,
) -> None:
    dur = end_sec - start_sec
    if dur < min_gap_sec:
        return
    s_idx = max(0, int(round(start_sec * sample_rate)))
    e_idx = min(len(audio), int(round(end_sec * sample_rate)))
    if e_idx <= s_idx:
        return
    sl = audio[s_idx:e_idx]
    is_active, mean_rms, active_ratio = measure_active_speech_energy(
        sl,
        sample_rate=sample_rate,
        min_active_sec=min(min_active_sec, dur * 0.35),
    )
    if is_active and active_ratio >= 0.22:
        out.append(
            SpeechGap(
                start_sec=round(start_sec, 3),
                end_sec=round(end_sec, 3),
                duration_sec=round(dur, 3),
                rms=round(mean_rms, 4),
                active_ratio=round(active_ratio, 3),
            )
        )


def merge_recovered_gap_words(
    base_words: Sequence[AsrWord],
    gap_words: Sequence[AsrWord],
    *,
    gap_start: float,
    gap_end: float,
    stitcher: Optional[TimeAwareWordStitcher] = None,
    language: str = "",
) -> list[AsrWord]:
    """공백 구간에서 복구된 단어들을 기존 단어 타임라인 사이에 중복 없이 봉합·삽입합니다."""
    recovered = list(gap_words or [])
    if not recovered:
        return list(base_words or [])
    existing = list(base_words or [])
    if not existing:
        return recovered

    st = stitcher or TimeAwareWordStitcher()
    # gap 이전 단어와 이후 단어로 분리
    left_words = [w for w in existing if 0.5 * (float(w.start_sec) + float(w.end_sec)) <= gap_start + 0.15]
    right_words = [w for w in existing if 0.5 * (float(w.start_sec) + float(w.end_sec)) > gap_start + 0.15]

    if left_words:
        left_res = st.stitch(
            left_words,
            recovered,
            allow_trim_prev=False,
            boundary_sec=gap_start,
            language=language,
        )
        mid_words = left_res.kept_next
    else:
        mid_words = recovered

    if right_words and mid_words:
        right_res = st.stitch(
            mid_words,
            right_words,
            allow_trim_prev=True,
            boundary_sec=gap_end,
            language=language,
        )
        return [*left_words, *right_res.merged]
    return [*left_words, *mid_words, *right_words]


def heal_uncovered_speech_gaps(
    audio: np.ndarray,
    sample_rate: int,
    vad_windows: Sequence[Any],
    words: Sequence[AsrWord],
    *,
    recover_fn: Callable[[float, float, np.ndarray], Sequence[AsrWord]],
    stitcher: Optional[TimeAwareWordStitcher] = None,
    language: str = "",
    min_gap_sec: float = 1.6,
    context_pad_sec: float = 0.18,
    max_heals: int = 4,
) -> tuple[list[AsrWord], int]:
    """미커버 활성 발화 공백을 감지하고 `recover_fn`으로 국소 복구해 단어열에 삽입합니다.

    Returns:
        `(healed_words, healed_gap_count)`
    """
    current_words = list(words or [])
    gaps = find_uncovered_speech_gaps(
        audio,
        sample_rate,
        vad_windows,
        current_words,
        min_gap_sec=min_gap_sec,
    )
    if not gaps:
        return current_words, 0

    total_sec = len(audio) / float(sample_rate)
    st = stitcher or TimeAwareWordStitcher()
    healed_count = 0

    for gap in gaps[: max(1, int(max_heals))]:
        sl_start = max(0.0, gap.start_sec - context_pad_sec)
        sl_end = min(total_sec, gap.end_sec + context_pad_sec)
        s_idx = max(0, int(round(sl_start * sample_rate)))
        e_idx = min(len(audio), int(round(sl_end * sample_rate)))
        if e_idx <= s_idx:
            continue
        recovered = list(recover_fn(sl_start, sl_end, audio[s_idx:e_idx]) or [])
        if not recovered:
            continue
        before_len = len(current_words)
        current_words = merge_recovered_gap_words(
            current_words,
            recovered,
            gap_start=gap.start_sec,
            gap_end=gap.end_sec,
            stitcher=st,
            language=language,
        )
        if len(current_words) > before_len:
            healed_count += 1
            logger.info(
                "CoverageGuard 공백 복구 완료(%.2f~%.2fs, dur=%.2fs, rms=%.4f, +%d단어)",
                gap.start_sec,
                gap.end_sec,
                gap.duration_sec,
                gap.rms,
                len(current_words) - before_len,
            )

    return current_words, healed_count
