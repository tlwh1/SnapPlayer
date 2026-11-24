"""오디오 RMS 에너지 포락선 · Silero VAD 발화 구간/프로파일 분석 모듈.

`vad_segmenter`와 ASR 어댑터가 공유하는 파형 로딩, 발화 창 검출,
활성 발화 미세 트리밍, 발화 개시(onset) 검출 로직을 담당합니다.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import re
import threading
from typing import Any, Optional, Sequence
import wave

import numpy as np

from core.domain.models import AsrWord
from core.logger import get_logger

logger = get_logger("substream.asr.speech_profile")


@dataclass
class VadSpeechWindow:
    """Silero VAD가 추출한 연속 발화 오디오 구간."""

    start_sample: int
    end_sample: int
    start_sec: float
    end_sec: float
    audio: np.ndarray



def _compute_rms_envelope(
    audio_arr: np.ndarray,
    sample_rate: int,
    *,
    frame_ms: float = 20.0,
    hop_ms: float = 10.0,
) -> tuple[np.ndarray, int]:
    """20ms 윈도우·10ms 홉 기준의 고속 벡터화 RMS 에너지 포락선을 계산합니다."""
    if len(audio_arr) == 0 or sample_rate <= 0:
        return np.zeros(0, dtype=np.float32), 1
    hop = max(1, int(round(sample_rate * hop_ms / 1000.0)))
    win = max(hop, int(round(sample_rate * frame_ms / 1000.0)))
    if len(audio_arr) < win:
        rms = float(np.sqrt(np.mean(np.square(audio_arr, dtype=np.float64)) + 1e-12))
        return np.array([rms], dtype=np.float32), hop

    sq = np.square(audio_arr.astype(np.float64, copy=False))
    csum = np.concatenate(([0.0], np.cumsum(sq)))
    starts = np.arange(0, len(audio_arr) - win + 1, hop)
    ends = starts + win
    means = (csum[ends] - csum[starts]) / float(win)
    return np.sqrt(np.maximum(means, 0.0)).astype(np.float32), hop


def find_energy_valley_split(
    audio_arr: np.ndarray,
    sample_rate: int,
    min_sec: float,
    max_sec: float,
) -> int:
    """긴 발화 내부에서 음절 중간이 잘리지 않도록 가장 조용한 에너지 최저점(숨 고르기/휴지) 샘플을 찾습니다."""
    total_samples = len(audio_arr)
    if total_samples <= 1:
        return total_samples

    min_sample = max(1, min(total_samples - 1, int(round(min_sec * sample_rate))))
    max_sample = max(min_sample, min(total_samples, int(round(max_sec * sample_rate))))
    if max_sample <= min_sample:
        return max_sample

    segment = audio_arr[min_sample:max_sample]
    rms, hop = _compute_rms_envelope(segment, sample_rate)
    if len(rms) == 0:
        return (min_sample + max_sample) // 2

    # 지나치게 앞쪽만 잘리지 않도록 후보 후반부(무음/호흡 구간)에 완만한 선호도 부여
    n_frames = len(rms)
    if n_frames > 1:
        median_rms = float(np.median(rms)) + 1e-6
        pos_ratio = np.linspace(1.0, 0.88, n_frames, dtype=np.float32)
        score = rms * pos_ratio + (median_rms * 0.02 * (1.0 - np.linspace(0.0, 1.0, n_frames, dtype=np.float32)))
        best_frame = int(np.argmin(score))
    else:
        best_frame = 0

    win_half = max(0, int(round(sample_rate * 0.01)))
    split_sample = min_sample + best_frame * hop + win_half
    return max(min_sample, min(max_sample, split_sample))


def _resolve_default_vad_backend(explicit: Optional[str], params: dict[str, Any]) -> str:
    raw = str(explicit or params.get("vad_backend") or "").strip().lower()
    if not raw:
        try:
            from config import AppSettings

            raw = str(getattr(AppSettings(), "vad_backend", "auto") or "auto").strip().lower()
        except Exception:
            raw = "auto"
    if raw in ("firered", "firered_vad", "firered-vad"):
        return "firered"
    if raw in ("silero", "silero_vad", "silero-vad"):
        return "silero"
    return "auto"


def _is_silero_monkeypatched() -> bool:
    try:
        import faster_whisper.vad as fw_vad

        fn = getattr(fw_vad, "get_speech_timestamps", None)
        return fn is not None and not str(getattr(fn, "__module__", "") or "").startswith("faster_whisper")
    except Exception:
        return False


def _detect_raw_speech_timestamps(
    mono: np.ndarray,
    sample_rate: int,
    params: dict[str, Any],
    *,
    vad_backend: Optional[str] = None,
) -> list[dict[str, int]]:
    """설정에 따라 FireRedVAD ONNX(우선) 또는 Silero VAD로 원시 발화 샘플 구간을 추출합니다."""
    total_samples = len(mono)
    threshold = float(params.get("threshold", 0.38))
    min_silence_ms = int(params.get("min_silence_duration_ms", 280))
    min_speech_ms = int(params.get("min_speech_duration_ms", 120))
    speech_pad_ms = int(params.get("speech_pad_ms", 160))

    mode = _resolve_default_vad_backend(vad_backend, params)
    prefer_firered = mode == "firered" or (mode == "auto" and not _is_silero_monkeypatched())

    if prefer_firered:
        try:
            from core.infra.asr.firered_vad import get_shared_firered_vad_detector

            detector = get_shared_firered_vad_detector()
            if detector is not None:
                fr_thresh = (
                    float(params["firered_threshold"])
                    if "firered_threshold" in params and params["firered_threshold"] is not None
                    else max(detector.default_threshold, threshold)
                )
                spans = detector.get_speech_timestamps(
                    mono,
                    sampling_rate=sample_rate,
                    threshold=fr_thresh,
                    min_speech_duration_ms=min_speech_ms,
                    min_silence_duration_ms=min_silence_ms,
                    speech_pad_ms=speech_pad_ms,
                    smooth_window_size=params.get("smooth_window_size"),
                )
                return spans
        except Exception as exc:
            logger.debug("FireRedVAD 추론 실패 → Silero VAD 폴백: %s", exc)

    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        vad_opts = VadOptions(
            threshold=threshold,
            min_silence_duration_ms=min_silence_ms,
            min_speech_duration_ms=min_speech_ms,
            speech_pad_ms=speech_pad_ms,
        )
        return get_speech_timestamps(mono, vad_opts, sampling_rate=sample_rate) or []
    except Exception as exc:
        logger.debug("Silero VAD 호출 폴백 (에너지 감지로 대체): %s", exc)
        rms, _hop = _compute_rms_envelope(mono, sample_rate)
        if len(rms) > 0 and float(np.max(rms)) > 1e-4:
            return [{"start": 0, "end": total_samples}]
        return []


def detect_speech_windows(
    audio_arr: np.ndarray,
    *,
    sample_rate: int = 16000,
    vad_params: Optional[dict[str, Any]] = None,
    max_chunk_sec: float = 12.0,
    min_chunk_sec: float = 0.08,
    pad_sec: float = 0.04,
    merge_gap_sec: float = 0.18,
    split_overlap_sec: float = 0.0,
    vad_backend: Optional[str] = None,
) -> list[VadSpeechWindow]:
    """FireRedVAD ONNX(우선) 또는 Silero VAD로 발화 구간을 추출하고, 긴 연속 발화는 에너지 최저점 기준으로 안전하게 분할합니다."""
    if audio_arr is None or len(audio_arr) == 0:
        return []
    mono = np.asarray(audio_arr, dtype=np.float32)
    if mono.ndim > 1:
        mono = mono.mean(axis=-1).astype(np.float32)

    total_samples = len(mono)
    params = dict(vad_params or {})
    raw_spans = _detect_raw_speech_timestamps(
        mono,
        sample_rate,
        params,
        vad_backend=vad_backend,
    )

    if not raw_spans:
        return []

    # 1단계: 너무 가까운 발화 구간 병합 (단, max_chunk_sec 이내)
    max_samples = max(int(round(max_chunk_sec * sample_rate)), sample_rate)
    merge_gap_samples = max(0, int(round(merge_gap_sec * sample_rate)))
    merged_spans: list[tuple[int, int]] = []
    for sp in raw_spans:
        st = max(0, int(sp.get("start", 0)))
        ed = min(total_samples, int(sp.get("end", st)))
        if ed <= st:
            continue
        if merged_spans and (st - merged_spans[-1][1]) <= merge_gap_samples:
            prev_st, _ = merged_spans[-1]
            if (ed - prev_st) <= max_samples:
                merged_spans[-1] = (prev_st, ed)
                continue
        merged_spans.append((st, ed))

    # 2단계: max_chunk_sec 초과 긴 구간은 음절 중간이 잘리지 않게 에너지 최저점에서 분할
    split_spans: list[tuple[int, int]] = []
    min_split_ratio = 0.48
    for st, ed in merged_spans:
        cur = st
        while cur < ed:
            if (ed - cur) <= max_samples:
                split_spans.append((cur, ed))
                break
            cur_sec = cur / float(sample_rate)
            min_sec = cur_sec + max_chunk_sec * min_split_ratio
            max_sec = min(ed / float(sample_rate), cur_sec + max_chunk_sec)
            split_at = find_energy_valley_split(mono, sample_rate, min_sec, max_sec)
            if split_at <= cur:
                split_at = min(ed, cur + max_samples)
            split_spans.append((cur, split_at))
            cur = split_at

    # 3단계: 최소 길이 필터 + 인접 윈도우와 겹치지 않는 미세 패딩 적용 (강제 분할 경계는 선택적 안전 오버랩 허용)
    pad_samples = max(0, int(round(pad_sec * sample_rate)))
    split_ov_samples = max(0, int(round(max(0.0, float(split_overlap_sec)) * sample_rate)))
    min_samples = max(1, int(round(min_chunk_sec * sample_rate)))
    windows: list[VadSpeechWindow] = []
    for idx, (st, ed) in enumerate(split_spans):
        forced_left = idx > 0 and st == split_spans[idx - 1][1]
        forced_right = idx + 1 < len(split_spans) and ed == split_spans[idx + 1][0]
        if forced_left and split_ov_samples > 0:
            p_st = max(split_spans[idx - 1][0], st - max(pad_samples, split_ov_samples))
        else:
            prev_bound = split_spans[idx - 1][1] if idx > 0 else 0
            p_st = max(prev_bound, st - pad_samples)
        if forced_right and split_ov_samples > 0:
            p_ed = min(split_spans[idx + 1][1], ed + max(pad_samples, split_ov_samples))
        else:
            next_bound = split_spans[idx + 1][0] if idx + 1 < len(split_spans) else total_samples
            p_ed = min(next_bound, ed + pad_samples)
        if (p_ed - p_st) < min_samples:
            continue
        windows.append(
            VadSpeechWindow(
                start_sample=p_st,
                end_sample=p_ed,
                start_sec=round(p_st / float(sample_rate), 3),
                end_sec=round(p_ed / float(sample_rate), 3),
                audio=mono[p_st:p_ed],
            )
        )
    return windows


def compute_chunk_energy_profile(
    audio_arr: np.ndarray,
    sample_rate: int = 16000,
) -> tuple[np.ndarray, float, float]:
    """오디오 청크의 10ms 단위 RMS 에너지 포락선과 배경 잡음 바닥(noise_floor)을 계산합니다."""
    if audio_arr is None or len(audio_arr) == 0 or sample_rate <= 0:
        return np.zeros(0, dtype=np.float32), 0.01, 1e-4
    mono = np.asarray(audio_arr, dtype=np.float32)
    if mono.ndim > 1:
        mono = mono.mean(axis=-1).astype(np.float32)
    rms_env, hop = _compute_rms_envelope(mono, sample_rate, frame_ms=20.0, hop_ms=10.0)
    if len(rms_env) == 0:
        return rms_env, 0.01, 1e-4
    hop_sec = hop / float(sample_rate)
    noise_floor = max(1e-4, float(np.percentile(rms_env, 20)))
    return rms_env, hop_sec, noise_floor


_SILERO_VAD_LOCK = threading.Lock()


@dataclass
class SpeechProfile:
    """청크 단위 10ms RMS 에너지 + 32ms Silero VAD 발화 확률 프로파일."""

    rms_env: np.ndarray
    hop_sec: float
    noise_floor: float
    vad_probs: np.ndarray
    vad_hop_sec: float


def load_wav_mono_16k(
    wav_path: Path | str,
    *,
    target_rate: int = 16000,
    start_sec: float = 0.0,
    max_sec: Optional[float] = None,
) -> Optional[np.ndarray]:
    """PCM16 WAV 파일(전체 또는 지정 시간 범위)을 16kHz 모노 float32 파형([-1.0, 1.0])으로 로드합니다."""
    path = Path(wav_path)
    if not path.is_file():
        return None
    try:
        with wave.open(str(path), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            n_frames = wf.getnframes()
            if n_frames <= 0 or sampwidth != 2 or framerate <= 0:
                return None
            start_frame = max(0, min(n_frames, int(round(max(0.0, float(start_sec or 0.0)) * framerate))))
            if start_frame >= n_frames:
                return None
            remaining = n_frames - start_frame
            if max_sec is not None:
                req_frames = max(0, int(round(max(0.0, float(max_sec)) * framerate)))
                frames_to_read = min(remaining, req_frames)
            else:
                frames_to_read = remaining
            if frames_to_read <= 0:
                return None
            if start_frame > 0:
                wf.setpos(start_frame)
            raw = wf.readframes(frames_to_read)
    except Exception:
        return None

    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)
    if framerate != target_rate and arr.size > 1:
        dur = arr.size / float(framerate)
        n_target = max(1, int(round(dur * target_rate)))
        x_old = np.linspace(0.0, 1.0, arr.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, n_target, endpoint=False)
        arr = np.interp(x_new, x_old, arr).astype(np.float32)
    return arr.reshape(-1)


def _compute_silero_vad_probs(
    audio_arr: np.ndarray,
    sample_rate: int = 16000,
) -> tuple[np.ndarray, float]:
    """Silero VAD 모델로 512샘플(32ms) 단위 발화 확률 시퀀스를 추론합니다."""
    arr = np.asarray(audio_arr, dtype=np.float32).reshape(-1)
    if arr.size < 512 or sample_rate != 16000:
        return np.zeros(0, dtype=np.float32), 0.032
    try:
        from faster_whisper.vad import get_vad_model

        window = 512
        pad = (window - (arr.size % window)) % window
        padded = np.pad(arr, (0, pad), mode="constant") if pad else arr
        with _SILERO_VAD_LOCK:
            vad_model = get_vad_model()
            probs = vad_model(padded)
        probs_1d = np.asarray(probs, dtype=np.float32).reshape(-1)
        return probs_1d, window / float(sample_rate)
    except Exception as exc:
        logger.debug("Silero VAD 확률 프로파일 추출 생략(RMS 폴백): %s", exc)
        return np.zeros(0, dtype=np.float32), 0.032


def compute_chunk_speech_profile(
    audio_arr: np.ndarray,
    sample_rate: int = 16000,
    *,
    use_silero: bool = True,
) -> SpeechProfile:
    """오디오 청크의 10ms RMS 에너지와 Silero VAD 발화 확률을 결합한 프로파일을 계산합니다."""
    rms_env, hop_sec, noise_floor = compute_chunk_energy_profile(audio_arr, sample_rate)
    if use_silero and len(rms_env) > 0:
        vad_probs, vad_hop_sec = _compute_silero_vad_probs(audio_arr, sample_rate)
    else:
        vad_probs, vad_hop_sec = np.zeros(0, dtype=np.float32), 0.032
    return SpeechProfile(
        rms_env=rms_env,
        hop_sec=hop_sec,
        noise_floor=noise_floor,
        vad_probs=vad_probs,
        vad_hop_sec=vad_hop_sec,
    )


def _group_active_islands(
    active_idx: np.ndarray,
    strength: np.ndarray,
    *,
    hop_sec: float,
    bridge_sec: float,
) -> list[tuple[int, int, float]]:
    """활성 프레임을 브리지 간격 내 하나의 발화 섬(start_idx, end_idx, strength_sum)으로 묶습니다."""
    bridge_frames = max(1, int(round(bridge_sec / hop_sec)))
    islands: list[tuple[int, int, float]] = []
    cur_s = int(active_idx[0])
    cur_e = int(active_idx[0])
    for idx_val in active_idx[1:]:
        idx_int = int(idx_val)
        if idx_int - cur_e <= bridge_frames:
            cur_e = idx_int
        else:
            slice_str = np.maximum(0.0, strength[cur_s : cur_e + 1])
            islands.append((cur_s, cur_e, float(np.sum(slice_str))))
            cur_s = idx_int
            cur_e = idx_int
    slice_str = np.maximum(0.0, strength[cur_s : cur_e + 1])
    islands.append((cur_s, cur_e, float(np.sum(slice_str))))
    return islands


def tighten_segment_to_active_speech(
    start_sec: float,
    end_sec: float,
    *,
    text: str,
    rms_env: np.ndarray,
    hop_sec: float,
    noise_floor: float,
    vad_probs: Optional[np.ndarray] = None,
    vad_hop_sec: float = 0.032,
    words: Optional[Sequence[AsrWord]] = None,
    head_min_trim_sec: float = 0.12,
    tail_min_trim_sec: float = 0.45,
    edge_pad_sec: float = 0.045,
) -> tuple[float, float, list[AsrWord]]:
    """Silero VAD 확률과 RMS 에너지를 결합해 선행 무음/잔향 꼬리를 제거하고 실제 음성 시작점에 스냅합니다."""
    orig_start = max(0.0, float(start_sec))
    orig_end = max(orig_start + 0.02, float(end_sec))
    orig_words = list(words or [])
    has_vad = vad_probs is not None and len(vad_probs) > 0 and vad_hop_sec > 0
    min_seg_dur = 0.40 if has_vad else 0.70
    if len(rms_env) < 12 or hop_sec <= 0 or (orig_end - orig_start) < min_seg_dur:
        return orig_start, orig_end, orig_words

    f0 = max(0, int(math.floor(orig_start / hop_sec)))
    f1 = min(len(rms_env), int(math.ceil(orig_end / hop_sec)))
    if f1 - f0 < 12:
        return orig_start, orig_end, orig_words

    seg_rms = rms_env[f0:f1]
    seg_peak = float(np.percentile(seg_rms, 85))
    if seg_peak <= 0.0:
        seg_peak = float(np.max(seg_rms))

    if has_vad:
        assert vad_probs is not None
        frame_times = (f0 + np.arange(len(seg_rms), dtype=np.float64) + 0.5) * hop_sec
        v_idx = np.clip(np.floor(frame_times / float(vad_hop_sec)).astype(np.int64), 0, len(vad_probs) - 1)
        seg_vad = vad_probs[v_idx]

        energy_gate = max(float(noise_floor) * 1.35, seg_peak * 0.20, 1e-4)
        loud_vad_gate = max(float(noise_floor) * 1.20, seg_peak * 0.12, 1e-4)
        active_mask = ((seg_vad >= 0.32) & (seg_rms >= energy_gate)) | (
            (seg_vad >= 0.60) & (seg_rms >= loud_vad_gate)
        )
        if not np.any(active_mask):
            # 아주 작은 속삭임 발화는 VAD 단독 임계값으로 폴백
            active_mask = seg_vad >= 0.42
        if not np.any(active_mask):
            return orig_start, orig_end, orig_words
        strength = np.maximum(0.0, seg_vad - 0.25) * np.maximum(seg_rms, 1e-4)
        bridge_sec = 0.25
    else:
        active_thresh = max(float(noise_floor) * 1.45, seg_peak * 0.16, 1e-4)
        active_mask = seg_rms >= active_thresh
        if not np.any(active_mask):
            return orig_start, orig_end, orig_words
        excess = np.maximum(0.0, seg_rms - active_thresh)
        strength = excess * excess
        bridge_sec = 0.35

    active_idx = np.flatnonzero(active_mask)
    if len(active_idx) == 0:
        return orig_start, orig_end, orig_words

    islands = _group_active_islands(active_idx, strength, hop_sec=hop_sec, bridge_sec=bridge_sec)
    total_mass = sum(item[2] for item in islands)
    if total_mass <= 0.0:
        return orig_start, orig_end, orig_words

    sig_islands = [
        item
        for item in islands
        if item[2] >= total_mass * 0.15 or ((item[1] - item[0] + 1) * hop_sec) >= 0.35
    ]
    if not sig_islands:
        sig_islands = [max(islands, key=lambda item: item[2])]

    # 스트리밍 Silero LSTM 잔향 꼬리(0.2~0.3s decay)나 짧은 선행 숨소리 섬 제거
    while len(sig_islands) >= 2:
        first_s, first_e, first_mass = sig_islands[0]
        second_s = sig_islands[1][0]
        first_dur = (first_e - first_s + 1) * hop_sec
        gap_after = (second_s - first_e - 1) * hop_sec
        rem_total = sum(item[2] for item in sig_islands)
        if first_dur < 0.30 and gap_after >= 0.22 and first_mass < rem_total * 0.22:
            sig_islands.pop(0)
        else:
            break

    core_start = max(orig_start, (f0 + sig_islands[0][0]) * hop_sec - edge_pad_sec)
    core_end = min(orig_end, (f0 + sig_islands[-1][1] + 1) * hop_sec + edge_pad_sec)

    new_start = round(core_start, 3) if (core_start - orig_start) >= head_min_trim_sec else orig_start
    new_end = round(core_end, 3) if (orig_end - core_end) >= tail_min_trim_sec else orig_end

    clean_txt = re.sub(r"\s+", "", text or "")
    is_cjk = bool(re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", clean_txt))
    min_keep = max(0.28, min(1.5, len(clean_txt) * (0.040 if is_cjk else 0.020)))
    if new_end - new_start < min_keep:
        return orig_start, orig_end, orig_words

    if new_start == orig_start and new_end == orig_end:
        return orig_start, orig_end, orig_words

    clamped_words: list[AsrWord] = []
    for w in orig_words:
        w_st = max(new_start, min(new_end - 0.02, float(w.start_sec)))
        w_ed = max(w_st + 0.02, min(new_end, float(w.end_sec)))
        clamped_words.append(
            AsrWord(
                text=w.text,
                start_sec=round(w_st, 3),
                end_sec=round(w_ed, 3),
                probability=w.probability,
            )
        )
    return new_start, new_end, clamped_words


def detect_speech_onset_in_profile(
    start_sec: float,
    end_sec: float,
    *,
    text: str,
    profile: SpeechProfile,
    profile_start_sec: float = 0.0,
    head_min_trim_sec: float = 0.12,
    edge_pad_sec: float = 0.045,
) -> float:
    """미리 계산된 SpeechProfile 윈도우 안에서 세그먼트의 실제 음성 시작 시각(절대 초)을 반환합니다."""
    orig_start = max(0.0, float(start_sec))
    orig_end = max(orig_start + 0.05, float(end_sec))
    local_start = max(0.0, orig_start - float(profile_start_sec))
    local_end = max(local_start + 0.05, orig_end - float(profile_start_sec))
    t_start, _, _ = tighten_segment_to_active_speech(
        local_start,
        local_end,
        text=text,
        rms_env=profile.rms_env,
        hop_sec=profile.hop_sec,
        noise_floor=profile.noise_floor,
        vad_probs=profile.vad_probs,
        vad_hop_sec=profile.vad_hop_sec,
        head_min_trim_sec=head_min_trim_sec,
        tail_min_trim_sec=9999.0,
        edge_pad_sec=edge_pad_sec,
    )
    abs_onset = max(orig_start, float(profile_start_sec) + t_start)
    max_safe = orig_end - 0.25 if (orig_end - orig_start) >= 0.35 else orig_start
    return round(min(abs_onset, max_safe), 3)


def snap_chunk_wav_to_tail_silence(
    wav_path: Path | str,
    *,
    search_tail_sec: float = 2.2,
    min_chunk_sec: float = 5.5,
    min_savings_sec: float = 0.20,
    target_rate: int = 16000,
) -> Optional[float]:
    """청크 WAV 끝부분의 무음 최저점을 탐색해 발화 도중 절단을 막는 최적 길이(초)로 스냅합니다.

    끝부분 `[dur - search_tail_sec, dur - 0.12]` 범위에서 명백한 발화 휴지기(저에너지 계곡)가
    발견되면 해당 위치까지만 WAV 프레임을 잘라 저장하고, 절단 후 길이(초)를 반환합니다.
    적합한 무음 계곡이 없거나 화자가 끝까지 발화 중이면 `None`을 반환해 원본 청크를 유지합니다.
    """
    path = Path(wav_path)
    mono = load_wav_mono_16k(path, target_rate=target_rate)
    if mono is None or len(mono) <= 0 or target_rate <= 0:
        return None
    total_sec = len(mono) / float(target_rate)
    if total_sec < max(min_chunk_sec + min_savings_sec, 6.0):
        return None

    rms_env, hop_sec, noise_floor = compute_chunk_energy_profile(mono, sample_rate=target_rate)
    if len(rms_env) < 16 or hop_sec <= 0:
        return None
    speech_ref = float(np.percentile(rms_env, 85))
    if speech_ref <= noise_floor * 2.0:
        return None

    search_min_sec = max(float(min_chunk_sec), total_sec - max(0.6, float(search_tail_sec)))
    search_max_sec = total_sec - 0.12
    if search_max_sec - search_min_sec < 0.35:
        return None

    cut_sample = find_energy_valley_split(mono, target_rate, search_min_sec, search_max_sec)
    cut_sec = cut_sample / float(target_rate)
    if (total_sec - cut_sec) < min_savings_sec or cut_sec < min_chunk_sec:
        return None

    center_idx = max(0, min(len(rms_env) - 1, int(round(cut_sec / hop_sec))))
    local_slice = rms_env[max(0, center_idx - 3) : min(len(rms_env), center_idx + 4)]
    valley_rms = float(np.min(local_slice)) if len(local_slice) else float(rms_env[center_idx])
    silence_ceiling = max(noise_floor * 2.4, speech_ref * 0.25)
    if valley_rms > silence_ceiling:
        return None

    try:
        with wave.open(str(path), "rb") as rf:
            n_channels = rf.getnchannels()
            sampwidth = rf.getsampwidth()
            framerate = rf.getframerate()
            orig_frames = rf.getnframes()
            keep_frames = max(1, min(orig_frames, int(round(cut_sec * framerate))))
            if orig_frames - keep_frames <= int(round(0.10 * framerate)):
                return None
            raw_pcm = rf.readframes(keep_frames)
        tmp_out = path.with_suffix(".snap.wav")
        with wave.open(str(tmp_out), "wb") as wf:
            wf.setnchannels(n_channels)
            wf.setsampwidth(sampwidth)
            wf.setframerate(framerate)
            wf.writeframes(raw_pcm)
        tmp_out.replace(path)
        return round(keep_frames / float(framerate), 3)
    except Exception as exc:
        logger.debug("청크 꼬리 무음 스냅 생략(%s): %s", path.name, exc)
        return None
