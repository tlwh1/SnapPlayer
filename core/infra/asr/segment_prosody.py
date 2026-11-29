"""원음 세그먼트별 프로소디(실발화 길이·F0 피치 대역·음량 다이내믹·감정 톤) 분석 및 화자 기준선 추적기."""

from __future__ import annotations

from dataclasses import dataclass
import math
import threading
from typing import Optional

import numpy as np

from core.infra.asr.speaker_gender_classifier import estimate_f0_hz_and_tilt

MIN_SPEECH_RMS_DB = -34.0
MAX_SAFE_PITCH_SHIFT_ST = 1.8
MIN_GAIN_DB = -2.8
MAX_GAIN_DB = 2.2


@dataclass(frozen=True)
class SegmentProsody:
    """단일 원음 발화 구간에서 추출한 음향 프로소디 및 안전 더빙 보정값."""

    active_sec: float
    internal_pause_sec: float
    f0_med_hz: float
    f0_p10_hz: float
    f0_p90_hz: float
    f0_span_st: float
    rms_db: float
    pitch_shift_st: float = 0.0
    gain_db: float = 0.0
    tone_tag: str = "neutral"  # calm_low | energetic_high | expressive | neutral
    qwen_instruct: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "active_sec": round(self.active_sec, 3),
            "internal_pause_sec": round(self.internal_pause_sec, 3),
            "f0_med_hz": round(self.f0_med_hz, 1),
            "f0_p10_hz": round(self.f0_p10_hz, 1),
            "f0_p90_hz": round(self.f0_p90_hz, 1),
            "f0_span_st": round(self.f0_span_st, 1),
            "rms_db": round(self.rms_db, 1),
            "pitch_shift_st": round(self.pitch_shift_st, 2),
            "gain_db": round(self.gain_db, 2),
            "tone_tag": self.tone_tag,
            "qwen_instruct": self.qwen_instruct,
        }


def _collect_frame_f0(seg: np.ndarray, sample_rate: int) -> list[float]:
    win = max(512, int(round(0.160 * sample_rate)))
    hop = max(160, int(round(0.050 * sample_rate)))
    if seg.size < win + hop:
        f0, _ = estimate_f0_hz_and_tilt(seg, sample_rate=sample_rate)
        return [float(f0)] if 65.0 <= f0 <= 380.0 else []

    vals: list[float] = []
    for start in range(0, seg.size - win + 1, hop):
        sub = seg[start : start + win]
        if float(np.sqrt(np.mean(sub * sub) + 1e-12)) < 0.012:
            continue
        f0, _ = estimate_f0_hz_and_tilt(sub, sample_rate=sample_rate)
        if 65.0 <= f0 <= 380.0:
            vals.append(float(f0))
    if not vals:
        f0, _ = estimate_f0_hz_and_tilt(seg, sample_rate=sample_rate)
        if 65.0 <= f0 <= 380.0:
            vals.append(float(f0))
    return vals


def extract_raw_segment_prosody(pcm: np.ndarray, sample_rate: int = 16000) -> SegmentProsody:
    """모노 PCM 구간에서 실발화 길이·F0 중앙값/변동폭·RMS 음량을 추출합니다(CPU < 2ms)."""
    arr = np.asarray(pcm, dtype=np.float32).reshape(-1)
    sr = max(8000, int(sample_rate or 16000))
    total_sec = arr.size / float(sr)
    if arr.size < int(0.12 * sr):
        return SegmentProsody(
            active_sec=round(max(0.0, total_sec), 3),
            internal_pause_sec=0.0,
            f0_med_hz=0.0,
            f0_p10_hz=0.0,
            f0_p90_hz=0.0,
            f0_span_st=0.0,
            rms_db=-60.0,
        )

    frame = max(64, int(round(0.025 * sr)))
    hop = max(32, int(round(0.010 * sr)))
    active_sec = total_sec
    internal_pause_sec = 0.0
    if arr.size >= frame + hop:
        frames = np.lib.stride_tricks.sliding_window_view(arr, frame)[::hop]
        rms_fr = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
        thr = max(0.010, float(np.percentile(rms_fr, 85)) * 0.16)
        voiced_idx = np.where(rms_fr >= thr)[0]
        if voiced_idx.size > 0:
            first_i = int(voiced_idx[0])
            last_i = int(voiced_idx[-1])
            active_start = first_i * hop
            active_end = min(arr.size, last_i * hop + frame)
            active_sec = max(0.15, (active_end - active_start) / float(sr))
            internal_sil_frames = int(np.sum(rms_fr[first_i : last_i + 1] < thr))
            internal_pause_sec = max(0.0, (internal_sil_frames * hop) / float(sr))

    rms = float(np.sqrt(np.mean(arr * arr) + 1e-12))
    rms_db = 20.0 * math.log10(max(1e-6, rms))

    f0_vals = _collect_frame_f0(arr, sr)
    if f0_vals:
        f0_med = float(np.median(f0_vals))
        f0_p10 = float(np.percentile(f0_vals, 10))
        f0_p90 = float(np.percentile(f0_vals, 90))
        f0_span = 12.0 * math.log2(f0_p90 / f0_p10) if f0_p10 > 0.0 and f0_p90 > f0_p10 else 0.0
    else:
        f0_med = f0_p10 = f0_p90 = f0_span = 0.0

    return SegmentProsody(
        active_sec=round(active_sec, 3),
        internal_pause_sec=round(internal_pause_sec, 3),
        f0_med_hz=round(f0_med, 1),
        f0_p10_hz=round(f0_p10, 1),
        f0_p90_hz=round(f0_p90, 1),
        f0_span_st=round(f0_span, 1),
        rms_db=round(rms_db, 1),
    )


def _derive_tone_and_instruct(
    *,
    rel_st: float,
    rel_db: float,
    f0_span_st: float,
) -> tuple[str, str]:
    if rel_db <= -1.2 or rel_st <= -0.9:
        return "calm_low", "Calm, soft, measured and slightly lower tone."
    if rel_st >= 0.9 or (rel_db >= 1.0 and f0_span_st >= 10.0):
        return "energetic_high", "Expressive, emphasized and slightly brighter lively delivery."
    if f0_span_st >= 11.5:
        return "expressive", "Natural conversational cadence with expressive pitch variation."
    return "neutral", ""


class SpeakerProsodyBaseline:
    """화자별 기준 F0·RMS 음량을 온라인 추적하여 안전한 상대 피치·강약 보정값을 산출합니다."""

    def __init__(self, max_history: int = 48) -> None:
        self._lock = threading.Lock()
        self._max_history = max(8, int(max_history))
        self._f0_hist: dict[str, list[float]] = {}
        self._rms_hist: dict[str, list[float]] = {}

    def observe_and_resolve(
        self,
        speaker: str,
        raw: SegmentProsody,
        *,
        record: bool = True,
    ) -> SegmentProsody:
        """현재 화자 기준선 대비 과하지 않은 상대 피치/게인 및 감정 톤 태그를 계산합니다."""
        if raw.rms_db < MIN_SPEECH_RMS_DB:
            return SegmentProsody(
                active_sec=raw.active_sec,
                internal_pause_sec=raw.internal_pause_sec,
                f0_med_hz=raw.f0_med_hz,
                f0_p10_hz=raw.f0_p10_hz,
                f0_p90_hz=raw.f0_p90_hz,
                f0_span_st=raw.f0_span_st,
                rms_db=raw.rms_db,
                pitch_shift_st=0.0,
                gain_db=0.0,
                tone_tag="neutral",
                qwen_instruct="",
            )

        spk = (speaker or "S1").strip().upper() or "S1"
        with self._lock:
            f0_list = self._f0_hist.setdefault(spk, [])
            rms_list = self._rms_hist.setdefault(spk, [])

            if record:
                if raw.f0_med_hz >= 65.0:
                    f0_list.append(raw.f0_med_hz)
                    if len(f0_list) > self._max_history:
                        del f0_list[0]
                rms_list.append(raw.rms_db)
                if len(rms_list) > self._max_history:
                    del rms_list[0]

            f0_ref = float(np.median(f0_list)) if len(f0_list) >= 2 else 0.0
            rms_ref = float(np.median(rms_list)) if len(rms_list) >= 2 else -15.5

        pitch_shift_st = 0.0
        if f0_ref >= 65.0 and raw.f0_med_hz >= 65.0:
            diff_st = 12.0 * math.log2(raw.f0_med_hz / f0_ref)
            # 성우 고유 음색을 해치지 않고 원화자 억양 방향만 따라가도록 0.60x 감쇠 + ±1.8st 클램핑
            pitch_shift_st = max(-MAX_SAFE_PITCH_SHIFT_ST, min(MAX_SAFE_PITCH_SHIFT_ST, diff_st * 0.60))
            if abs(pitch_shift_st) < 0.22:
                pitch_shift_st = 0.0

        gain_db = 0.0
        diff_db = raw.rms_db - rms_ref
        gain_db = max(MIN_GAIN_DB, min(MAX_GAIN_DB, diff_db * 0.55))
        if abs(gain_db) < 0.30:
            gain_db = 0.0

        tone_tag, instruct = _derive_tone_and_instruct(
            rel_st=pitch_shift_st,
            rel_db=gain_db,
            f0_span_st=raw.f0_span_st,
        )
        return SegmentProsody(
            active_sec=raw.active_sec,
            internal_pause_sec=raw.internal_pause_sec,
            f0_med_hz=raw.f0_med_hz,
            f0_p10_hz=raw.f0_p10_hz,
            f0_p90_hz=raw.f0_p90_hz,
            f0_span_st=raw.f0_span_st,
            rms_db=raw.rms_db,
            pitch_shift_st=round(pitch_shift_st, 2),
            gain_db=round(gain_db, 2),
            tone_tag=tone_tag,
            qwen_instruct=instruct,
        )
