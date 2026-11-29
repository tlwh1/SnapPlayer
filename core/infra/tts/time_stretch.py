"""순수 NumPy 기반 WSOLA 음성 속도 조절(피치 보존 타임 스트레칭) 및 내부 휴지(Pause) 압축 유틸리티."""

from __future__ import annotations

import numpy as np


def compact_internal_pauses(
    samples: np.ndarray,
    sample_rate: int,
    *,
    max_reduction_sec: float = 0.0,
    min_silence_sec: float = 0.085,
    keep_silence_sec: float = 0.038,
    frame_ms: float = 10.0,
    rms_thresh: float = 0.005,
    peak_thresh: float = 0.016,
) -> np.ndarray:
    """음절 발화 속도와 음정을 건드리지 않고 문장 내부의 긴 휴지(무음)만 자연 최소치로 축소합니다."""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0 or sample_rate <= 0 or float(max_reduction_sec) <= 0.015:
        return arr

    frame_len = max(32, int(round((float(frame_ms) / 1000.0) * sample_rate)))
    n_frames = arr.size // frame_len
    if n_frames < 8:
        return arr

    min_sil_samples = max(frame_len * 3, int(round(float(min_silence_sec) * sample_rate)))
    keep_sil_samples = max(frame_len, min(min_sil_samples - frame_len, int(round(float(keep_silence_sec) * sample_rate))))
    fade = max(0, min(int(round(0.006 * sample_rate)), keep_sil_samples // 3))
    max_cut = int(round(float(max_reduction_sec) * sample_rate))
    if max_cut < frame_len:
        return arr

    blocks = arr[: n_frames * frame_len].reshape(n_frames, frame_len)
    frame_rms = np.sqrt(np.mean(blocks * blocks, axis=1))
    frame_peak = np.max(np.abs(blocks), axis=1)
    silent = (frame_rms < float(rms_thresh)) & (frame_peak < float(peak_thresh))

    cuts: list[tuple[int, int]] = []
    cut_so_far = 0
    idx = 0
    while idx < n_frames and cut_so_far < max_cut:
        if not silent[idx]:
            idx += 1
            continue
        start_f = idx
        while idx < n_frames and silent[idx]:
            idx += 1
        end_f = idx
        # 앞·뒤 외곽이 아닌 문장 내부 휴지 구간만 압축
        if start_f == 0 or end_f >= n_frames:
            continue
        s_samp = start_f * frame_len
        e_samp = end_f * frame_len
        run_len = e_samp - s_samp
        if run_len < min_sil_samples:
            continue
        can_cut = min(run_len - keep_sil_samples, max_cut - cut_so_far)
        if can_cut < frame_len:
            continue
        keep_left = (run_len - can_cut) // 2
        keep_right = (run_len - can_cut) - keep_left
        c_start = s_samp + keep_left
        c_end = e_samp - keep_right
        if c_end - c_start >= frame_len:
            cuts.append((c_start, c_end))
            cut_so_far += c_end - c_start

    if not cuts:
        return arr

    parts: list[np.ndarray] = []
    cursor = 0
    for c_start, c_end in cuts:
        if fade > 1 and c_start - cursor >= fade and arr.size - c_end >= fade:
            parts.append(arr[cursor:c_start])
            ramp_out = np.linspace(1.0, 0.0, fade, dtype=np.float32)
            ramp_in = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            xfade = arr[c_start : c_start + fade] * ramp_out + arr[c_end - fade : c_end] * ramp_in
            parts.append(xfade)
            cursor = c_end
        else:
            parts.append(arr[cursor:c_start])
            cursor = c_end
    parts.append(arr[cursor:])
    return np.concatenate(parts).astype(np.float32, copy=False)


def wsola_time_stretch(
    samples: np.ndarray,
    sample_rate: int,
    speed: float,
    *,
    win_ms: float = 28.0,
    overlap_ratio: float = 0.75,
    search_ms: float = 9.0,
) -> np.ndarray:
    """음성의 음높이(피치)를 유지하면서 재생 속도(speed > 1.0 이면 빠르게)를 조절합니다.

    외부 네이티브 라이브러리(librosa/sox) 없이 순수 NumPy로 5~15ms 내 동작합니다.
    """
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    rate = float(speed)
    if arr.size < 64 or sample_rate <= 0 or abs(rate - 1.0) <= 0.015:
        return arr

    # 안전한 음성 변환 대역으로 클램핑
    rate = max(0.65, min(1.65, rate))

    win = max(64, int(round((win_ms / 1000.0) * sample_rate)))
    if win % 2 == 1:
        win += 1
    if arr.size <= win + 16:
        return arr

    syn_hop = max(16, int(round(win * (1.0 - overlap_ratio))))
    ana_hop = max(1, int(round(syn_hop * rate)))
    search_rad = max(8, int(round((search_ms / 1000.0) * sample_rate)))

    window = np.hanning(win).astype(np.float32)

    est_out_len = int(round(arr.size / rate)) + win + syn_hop
    out = np.zeros(est_out_len, dtype=np.float32)
    norm = np.zeros(est_out_len, dtype=np.float32)

    # 첫 프레임 복사
    out[:win] += arr[:win] * window
    norm[:win] += window

    prev_best_pos = 0
    step_idx = 1
    out_pos = syn_hop
    match_len = min(win // 2, max(64, syn_hop * 2))

    # 전체 파형의 제곱 누적합을 1회 선계산해 후보 구간 에너지(norm)를 O(1) 벡터 연산으로 산출
    sq_prefix = np.empty(arr.size + 1, dtype=np.float64)
    sq_prefix[0] = 0.0
    np.cumsum(arr.astype(np.float64) * arr.astype(np.float64), out=sq_prefix[1:])

    while out_pos + win <= out.size:
        nominal_in = int(round(step_idx * ana_hop))
        if nominal_in + win > arr.size:
            break

        # Verhelst & Roelands WSOLA: 직전 프레임의 자연스러운 후속 파형과 위상이 가장 맞는 위치를 C/SIMD 상호상관으로 탐색
        nat_pos = min(arr.size - match_len, prev_best_pos + syn_hop)
        ref = arr[nat_pos : nat_pos + match_len]
        ref_norm = float(np.sqrt(np.dot(ref, ref)))

        best_pos = nominal_in
        if ref_norm > 1e-6:
            lo = max(0, nominal_in - search_rad)
            hi = min(arr.size - win, nominal_in + search_rad)
            if hi > lo:
                search_slice = arr[lo : hi + match_len]
                dots = np.correlate(search_slice, ref, mode="valid")
                # 각 후보 시작점 c in [lo..hi]의 구간 제곱합: sq_prefix[c + match_len] - sq_prefix[c]
                seg_sq = sq_prefix[lo + match_len : hi + match_len + 1] - sq_prefix[lo : hi + 1]
                denom_vec = np.maximum(1e-8, ref_norm * np.sqrt(np.maximum(0.0, seg_sq)))
                scores = dots / denom_vec
                best_offset = int(np.argmax(scores))
                if float(scores[best_offset]) > 0.0:
                    best_pos = lo + best_offset

        frame = arr[best_pos : best_pos + win]
        out[out_pos : out_pos + win] += frame * window
        norm[out_pos : out_pos + win] += window

        prev_best_pos = best_pos
        step_idx += 1
        out_pos += syn_hop

    valid_end = min(out.size, max(win, out_pos + syn_hop))
    result = out[:valid_end]
    denom = norm[:valid_end]
    # 볼록 가중 평균(sum(w * x) / sum(w)): 엣지에서도 게인이 1.0을 절대 넘지 않음
    nz = denom > 1e-4
    result[nz] /= denom[nz]

    peak = float(np.max(np.abs(result))) if result.size else 0.0
    if peak > 0.98:
        result *= 0.98 / peak
    return result.astype(np.float32, copy=False)


def pitch_shift_preserving_duration(
    samples: np.ndarray,
    sample_rate: int,
    semitones: float,
) -> np.ndarray:
    """음성 길이(duration)를 유지한 채 안전 대역(±2.2 semitones) 내에서 피치를 이동합니다."""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size < 256 or sample_rate <= 0:
        return arr
    safe_st = max(-2.2, min(2.2, float(semitones or 0.0)))
    if abs(safe_st) < 0.15:
        return arr

    pitch_factor = float(2.0 ** (safe_st / 12.0))
    # 길이를 먼저 1/pitch_factor 배속 WSOLA로 늘리거나 줄인 뒤 원샘플 수로 선형 리샘플링하면 길이 불변+피치 이동
    stretched = wsola_time_stretch(arr, sample_rate, 1.0 / pitch_factor)
    if stretched.size < 32:
        return arr

    src_x = np.linspace(0.0, float(stretched.size - 1), num=arr.size, dtype=np.float64)
    shifted = np.interp(src_x, np.arange(stretched.size, dtype=np.float64), stretched).astype(np.float32)
    peak = float(np.max(np.abs(shifted))) if shifted.size else 0.0
    if peak > 0.98:
        shifted *= 0.98 / peak
    return shifted


def apply_rms_gain_db(
    samples: np.ndarray,
    gain_db: float,
    *,
    max_peak: float = 0.96,
) -> np.ndarray:
    """안전 범위(-3.0~+2.5 dB) 내 음량 강약을 조절하고 소프트 리미터로 클리핑을 방지합니다."""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return arr
    safe_db = max(-3.0, min(2.5, float(gain_db or 0.0)))
    if abs(safe_db) < 0.25:
        return arr

    scaled = arr * float(10.0 ** (safe_db / 20.0))
    ceiling = max(0.5, min(0.99, float(max_peak)))
    peak = float(np.max(np.abs(scaled)))
    if peak > ceiling:
        knee = ceiling * 0.85
        headroom = max(1e-4, ceiling - knee)
        abs_s = np.abs(scaled)
        over = abs_s > knee
        if np.any(over):
            sign = np.sign(scaled[over])
            compressed = knee + headroom * np.tanh((abs_s[over] - knee) / headroom)
            scaled = scaled.copy()
            scaled[over] = sign * compressed
    return scaled.astype(np.float32, copy=False)


def apply_prosody_contour(
    samples: np.ndarray,
    sample_rate: int,
    *,
    pitch_shift_st: float = 0.0,
    gain_db: float = 0.0,
) -> np.ndarray:
    """음성 클립 길이를 유지하면서 상대 피치와 강약 다이내믹을 순차 반영합니다."""
    out = pitch_shift_preserving_duration(samples, sample_rate, pitch_shift_st)
    return apply_rms_gain_db(out, gain_db)
