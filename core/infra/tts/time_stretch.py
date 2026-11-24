"""순수 NumPy 기반 WSOLA 음성 속도 조절(피치 보존 타임 스트레칭) 유틸리티."""

from __future__ import annotations

import numpy as np


def wsola_time_stretch(
    samples: np.ndarray,
    sample_rate: int,
    speed: float,
    *,
    win_ms: float = 28.0,
    overlap_ratio: float = 0.75,
    search_ms: float = 6.0,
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
