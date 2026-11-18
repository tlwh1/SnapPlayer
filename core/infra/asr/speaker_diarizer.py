"""경량 CPU 실시간 온라인 화자 분리(Speaker Diarization) 모듈.

외부 무거운 딥러닝 화자 모델(pyannote/speechbrain 등) 없이 표준 라이브러리(wave)와
numpy만으로 발화 구간의 성도 스펙트럼 포락선(MFCC 1..16), 유성음 기본 주파수(F0),
스펙트럼 기울기 기반 임베딩을 추출하고 온라인 코사인 클러스터링으로 `S1`, `S2`, ... 라벨을 부여합니다.
"""

from __future__ import annotations

import logging
import threading
import wave
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

from core.domain.models import AsrSegment
from core.infra.asr.speaker_gender_classifier import (
    GenderPrediction,
    VoiceGenderClassifier,
    CampPlusSpeakerEmbedder,
    estimate_f0_hz_and_tilt,
    get_shared_gender_classifier,
    get_shared_speaker_embedder,
)

logger = logging.getLogger("substream.speaker_diarizer")

SPEAKER_HEX_COLORS: dict[str, str] = {
    "S1": "#60A5FA",  # Sky blue
    "S2": "#F472B6",  # Rose pink
    "S3": "#34D399",  # Emerald
    "S4": "#FBBF24",  # Amber
    "S5": "#A78BFA",  # Violet
    "S6": "#FB7185",  # Coral
}

# ASS 색상은 BGR 순서 (&HAABBGGRR)
SPEAKER_ASS_PRIMARY_COLORS: dict[str, str] = {
    "S1": "&H00FAFA96",  # 밝은 하늘 (#96FAFA / #60A5FA 계열 가독성)
    "S2": "&H00B672F4",  # 핑크
    "S3": "&H0099D334",  # 민트/에메랄드
    "S4": "&H0024BFFB",  # 앰버/옐로
    "S5": "&H00FA8BA7",  # 라벤더
    "S6": "&H008571FB",  # 코랄
}

SPEAKER_SMI_HEX_COLORS: dict[str, str] = {
    "S1": "#7DD3FC",
    "S2": "#F9A8D4",
    "S3": "#6EE7B7",
    "S4": "#FCD34D",
    "S5": "#C4B5FD",
    "S6": "#FDA4AF",
}


def speaker_display_label(speaker: str) -> str:
    """내부 화자 ID(`S1`)를 사용자 표시용 라벨(`화자 1`)로 변환합니다."""
    clean = str(speaker or "").strip().upper()
    if not clean:
        return ""
    if clean.startswith("S") and clean[1:].isdigit():
        return f"화자 {int(clean[1:])}"
    return clean


def speaker_color_index(speaker: str) -> int:
    """화자 ID에 대응하는 색상 인덱스(1~6)를 반환합니다."""
    clean = str(speaker or "").strip().upper()
    if clean.startswith("S") and clean[1:].isdigit():
        idx = int(clean[1:])
        return ((idx - 1) % 6) + 1
    return 1


def has_multiple_speakers(segments: Sequence[Any]) -> bool:
    """세그먼트 목록에 서로 다른 비어있지 않은 화자가 2명 이상 존재하는지 검사합니다."""
    seen: set[str] = set()
    for seg in segments:
        spk = str(getattr(seg, "speaker", "") or "").strip()
        if spk:
            seen.add(spk)
            if len(seen) >= 2:
                return True
    return False


def read_wav_slice_float32(
    wav_path: Path,
    start_sec: float,
    end_sec: float,
) -> tuple[np.ndarray, int]:
    """WAV 파일에서 `[start_sec, end_sec]` 구간만 O(segment)로 직접 seek해 모노 float32를 읽습니다."""
    if end_sec <= start_sec:
        return np.empty(0, dtype=np.float32), 16000
    try:
        with wave.open(str(wav_path), "rb") as wf:
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sr = wf.getframerate() or 16000
            total_frames = wf.getnframes()
            if total_frames <= 0 or n_channels <= 0:
                return np.empty(0, dtype=np.float32), sr

            start_frame = max(0, min(total_frames, int(round(max(0.0, start_sec) * sr))))
            end_frame = max(start_frame, min(total_frames, int(round(end_sec * sr))))
            frame_count = end_frame - start_frame
            if frame_count <= 0:
                return np.empty(0, dtype=np.float32), sr

            wf.setpos(start_frame)
            raw = wf.readframes(frame_count)
    except Exception as exc:
        logger.debug("WAV 구간 슬라이스 읽기 실패 (%s, %.2f~%.2f): %s", wav_path, start_sec, end_sec, exc)
        return np.empty(0, dtype=np.float32), 16000

    if not raw:
        return np.empty(0, dtype=np.float32), sr

    if sampwidth == 2:
        pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sampwidth == 4:
        pcm = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        return np.empty(0, dtype=np.float32), sr

    if n_channels > 1:
        usable = (pcm.size // n_channels) * n_channels
        if usable <= 0:
            return np.empty(0, dtype=np.float32), sr
        pcm = pcm[:usable].reshape(-1, n_channels).mean(axis=1)

    return pcm.astype(np.float32, copy=False), int(sr)


@lru_cache(maxsize=8)
def _mel_and_dct_matrices(
    sample_rate: int,
    n_fft: int = 512,
    n_mels: int = 40,
    n_mfcc: int = 16,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """캐시된 Mel 필터뱅크, DCT-II 기저 행렬 및 윈도우를 반환합니다."""
    f_min = 80.0
    f_max = min(7600.0, sample_rate * 0.48)
    mel_min = 2595.0 * np.log10(1.0 + f_min / 700.0)
    mel_max = 2595.0 * np.log10(1.0 + f_max / 700.0)
    mel_pts = np.linspace(mel_min, mel_max, n_mels + 2)
    hz_pts = 700.0 * (10.0 ** (mel_pts / 2595.0) - 1.0)
    bins = np.floor((n_fft + 1) * hz_pts / sample_rate).astype(np.int32)

    n_freqs = n_fft // 2 + 1
    fb = np.zeros((n_mels, n_freqs), dtype=np.float32)
    for m in range(1, n_mels + 1):
        left, center, right = int(bins[m - 1]), int(bins[m]), int(bins[m + 1])
        if center > left:
            fb[m - 1, left:center] = (np.arange(left, center) - left) / float(center - left)
        if right > center:
            fb[m - 1, center:right] = (right - np.arange(center, right)) / float(right - center)
        row_sum = float(fb[m - 1].sum())
        if row_sum > 0:
            fb[m - 1] /= row_sum

    # MFCC 1..n_mfcc (C0 에너지 차원은 음량 독립성을 위해 제외)
    k = np.arange(1, n_mfcc + 1, dtype=np.float32)[:, None]
    n = np.arange(n_mels, dtype=np.float32)[None, :]
    dct = np.cos(np.pi * k * (2.0 * n + 1.0) / (2.0 * n_mels)).astype(np.float32)
    dct *= np.sqrt(2.0 / n_mels)

    win = np.hanning(n_fft).astype(np.float32)
    return fb, dct, win


def _estimate_voiced_f0_features(frames: np.ndarray, sample_rate: int) -> tuple[float, float]:
    """유성음 프레임의 자기상관 기반 기본 주파수(F0)의 log2 중앙값과 변동을 추정합니다."""
    if frames.shape[0] == 0:
        return 0.0, 0.0

    # 65Hz ~ 380Hz 대역 탐색
    min_lag = max(16, int(sample_rate // 380))
    max_lag = min(frames.shape[1] - 2, int(sample_rate // 65))
    if max_lag <= min_lag + 2:
        return 0.0, 0.0

    centered = frames - np.mean(frames, axis=1, keepdims=True)
    frame_energy = np.sum(centered * centered, axis=1)
    valid = frame_energy > 1e-6
    if not np.any(valid):
        return 0.0, 0.0

    centered = centered[valid]
    frame_energy = frame_energy[valid]
    n_acf = 1 << int(np.ceil(np.log2(frames.shape[1] * 2)))
    spec = np.fft.rfft(centered, n=n_acf, axis=1)
    acf = np.fft.irfft(spec.real * spec.real + spec.imag * spec.imag, n=n_acf, axis=1)
    acf_slice = acf[:, min_lag:max_lag]
    norm_acf = acf_slice / (frame_energy[:, None] + 1e-9)

    peak_idx = np.argmax(norm_acf, axis=1)
    peak_val = norm_acf[np.arange(norm_acf.shape[0]), peak_idx]

    voiced_mask = peak_val >= 0.42
    if int(np.sum(voiced_mask)) < 2:
        return 0.0, 0.0

    lags = (peak_idx[voiced_mask] + min_lag).astype(np.float32)
    f0_hz = sample_rate / np.maximum(lags, 1.0)
    log_f0 = np.log2(np.clip(f0_hz, 65.0, 380.0) / 150.0)
    med_f0 = float(np.median(log_f0))
    iqr_f0 = float(np.percentile(log_f0, 75) - np.percentile(log_f0, 25))
    return med_f0, iqr_f0


def extract_speaker_embedding(
    samples: np.ndarray,
    sample_rate: int = 16000,
) -> Optional[np.ndarray]:
    """모노 float32 오디오에서 화자 음색·피치 임베딩 벡터(35차원 L2 정규화)를 추출합니다.

    짧은 무음/잡음 구간(<0.14s)이나 유효 발화 프레임이 부족한 경우 None을 반환합니다.
    """
    if samples.size < int(sample_rate * 0.14):
        return None

    sig = np.asarray(samples, dtype=np.float32).reshape(-1)
    win_len = 512 if sample_rate >= 12000 else 256
    hop_len = max(80, int(round(sample_rate * 0.010)))  # 10ms hop
    if sig.size < win_len:
        return None

    n_frames = 1 + (sig.size - win_len) // hop_len
    if n_frames < 4:
        return None

    stride_view = np.lib.stride_tricks.sliding_window_view(sig, win_len)[::hop_len]
    # 0.97 pre-emphasis 없이 에너지 및 F0 계산용 원본 프레임과 음색 추출 분리
    frame_rms = np.sqrt(np.mean(stride_view * stride_view, axis=1) + 1e-12)
    peak_rms = float(np.max(frame_rms))
    if peak_rms < 1e-4:
        return None

    med_rms = float(np.median(frame_rms))
    thr = max(peak_rms * 0.12, med_rms * 0.35, 1e-4)
    active_mask = frame_rms >= thr
    if int(np.sum(active_mask)) < 4:
        # 최소 상위 4개 에너지 프레임 선택
        top_k = np.argsort(frame_rms)[-4:]
        active_frames = stride_view[top_k]
    else:
        active_frames = stride_view[active_mask]

    # 과도한 장문 발화(>8s)는 균등 샘플링해 CPU 비용 상한 고정
    if active_frames.shape[0] > 400:
        idx = np.linspace(0, active_frames.shape[0] - 1, 400, dtype=np.int32)
        active_frames = active_frames[idx]

    fb, dct, win = _mel_and_dct_matrices(int(sample_rate), n_fft=win_len, n_mels=40, n_mfcc=16)
    windowed = active_frames * win[None, :]
    mag = np.abs(np.fft.rfft(windowed, n=win_len, axis=1))
    power = (mag * mag).astype(np.float32)

    mel_spec = np.maximum(power @ fb.T, 1e-8)
    log_mel = np.log(mel_spec)
    mfcc = log_mel @ dct.T  # (T, 16) — CMN 미적용으로 성도 포락선 음색 보존

    mfcc_mean = np.mean(mfcc, axis=0)
    mfcc_std = np.std(mfcc, axis=0) * 0.45

    # 저주파 vs 중고주파 스펙트럼 기울기 (성대 밝기/기울기 보조 단서)
    low_e = float(np.mean(np.mean(log_mel[:, :12], axis=1)))
    high_e = float(np.mean(np.mean(log_mel[:, 16:], axis=1)))
    spec_tilt = np.clip((high_e - low_e) * 0.35, -3.0, 3.0)

    med_f0, iqr_f0 = _estimate_voiced_f0_features(active_frames, int(sample_rate))

    feat = np.concatenate(
        [
            mfcc_mean,
            mfcc_std,
            np.array([med_f0 * 3.8, iqr_f0 * 1.4, spec_tilt], dtype=np.float32),
        ]
    ).astype(np.float32)

    norm = float(np.linalg.norm(feat))
    if not np.isfinite(norm) or norm < 1e-6:
        return None
    return feat / norm


_FEMALE_VOICE_HIGH_PREF = ("F2", "F4", "F1", "F3", "F5")
_FEMALE_VOICE_MID_PREF = ("F1", "F4", "F2", "F3", "F5")
_FEMALE_VOICE_LOW_PREF = ("F3", "F5", "F1", "F4", "F2")

_MALE_VOICE_HIGH_PREF = ("M1", "M3", "M2", "M4", "M5")
_MALE_VOICE_MID_PREF = ("M3", "M1", "M4", "M2", "M5")
_MALE_VOICE_LOW_PREF = ("M4", "M5", "M2", "M3", "M1")


@dataclass(frozen=True)
class SpeakerAssignment:
    """단일 발화 구간에 배정된 화자·성별·추천 성우 정보."""

    speaker: str = ""
    gender: str = ""
    voice_id: str = ""
    f0_hz: float = 0.0
    female_prob: float = 0.5


def select_voice_for_cluster(
    gender: str,
    f0_hz: float = 0.0,
    *,
    used_voices: Optional[set[str]] = None,
    speaker_label: str = "",
) -> str:
    """추정된 성별과 평균 음높이(F0 Hz)에 맞춰 중복되지 않는 최적의 Supertonic-3 성우를 배정합니다."""
    clean_gender = (gender or "").strip().lower()
    adj_f0 = float(f0_hz or 0.0)
    # 자기상관 배음(octave doubling/halving) 보정
    if clean_gender == "male" and adj_f0 > 175.0:
        adj_f0 *= 0.5
    elif clean_gender == "female" and 65.0 <= adj_f0 < 120.0:
        adj_f0 *= 2.0

    if clean_gender == "female":
        if adj_f0 >= 225.0:
            prefs = _FEMALE_VOICE_HIGH_PREF
        elif 0.0 < adj_f0 < 192.0:
            prefs = _FEMALE_VOICE_LOW_PREF
        else:
            prefs = _FEMALE_VOICE_MID_PREF
    elif clean_gender == "male":
        if adj_f0 >= 132.0:
            prefs = _MALE_VOICE_HIGH_PREF
        elif 0.0 < adj_f0 < 112.0:
            prefs = _MALE_VOICE_LOW_PREF
        else:
            prefs = _MALE_VOICE_MID_PREF
    else:
        return ""

    taken = used_voices or set()
    for candidate in prefs:
        if candidate not in taken:
            return candidate

    # 같은 성별 화자가 5명 이상일 때는 화자 번호 기준 결정적 순환
    if speaker_label.upper().startswith("S") and speaker_label[1:].isdigit():
        idx = (int(speaker_label[1:]) - 1) % len(prefs)
        return prefs[idx]
    return prefs[0]


@dataclass
class _SpeakerCentroid:
    label: str
    vector: np.ndarray
    count: int = 1
    total_sec: float = 0.0
    female_prob_ema: float = 0.5
    female_weight_sum: float = 0.0
    f0_hz_ema: float = 0.0
    gender: str = ""
    voice_id: str = ""


def _normalize_speaker_mode(mode: Optional[str]) -> str:
    val = str(mode or "").strip().lower()
    if val in ("gender_fixed", "fixed", "1m1f", "binary"):
        return "gender_fixed"
    return "multi_speaker"


@dataclass
class OnlineSpeakerClusterer:
    """실시간 청크 스트리밍과 일괄 파이프라인 모두에서 재사용 가능한 온라인 화자·성별 클러스터."""

    similarity_threshold: float = 0.85
    neural_similarity_threshold: float = 0.46
    min_new_speaker_sec: float = 0.65
    same_gender_min_new_sec: float = 2.40
    min_update_sec: float = 0.70
    max_speakers: int = 6
    max_speakers_per_gender: Optional[int] = None
    speaker_mode: str = "multi_speaker"  # "gender_fixed" | "multi_speaker"
    ema_alpha: float = 0.22
    hysteresis_bonus: float = 0.025
    enable_gender: bool = True
    enable_neural_embedding: bool = True
    auto_download_models: bool = True
    models_cache_dir: Optional[Path] = None
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _centroids: list[_SpeakerCentroid] = field(default_factory=list, repr=False)
    _last_speaker: str = ""
    _gender_clf: Optional[VoiceGenderClassifier] = field(default=None, repr=False)
    _neural_embedder: Optional[CampPlusSpeakerEmbedder] = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.speaker_mode = _normalize_speaker_mode(self.speaker_mode)

    def _resolve_per_gender_cap(self) -> int:
        if self.max_speakers_per_gender is not None:
            return max(1, int(self.max_speakers_per_gender))
        if self.speaker_mode == "gender_fixed":
            return 1
        if self.enable_gender and self.enable_neural_embedding:
            if self.max_speakers >= 2:
                return min(3, max(1, self.max_speakers - 1))
            return 1
        return max(1, int(self.max_speakers))

    def set_speaker_mode(self, mode: Optional[str]) -> str:
        """화자 분리 모드를 동적으로 전환하고, 성별 고정 모드 시 성별당 1인으로 클러스터를 통합합니다."""
        with self._lock:
            normalized = _normalize_speaker_mode(mode)
            self.speaker_mode = normalized
            if normalized == "gender_fixed":
                self.consolidate_clusters()
            return normalized

    def consolidate_clusters(self, min_sim: float = 0.56) -> int:
        """과분할된 동성 화자 클러스터를 병합합니다(gender_fixed 모드는 성별당 최대 1명만 유지)."""
        with self._lock:
            if len(self._centroids) <= 1:
                return 0
            merged_count = 0
            kept: list[_SpeakerCentroid] = []
            for item in self._centroids:
                target: Optional[_SpeakerCentroid] = None
                for existing in kept:
                    if self.enable_gender and item.gender and existing.gender and item.gender != existing.gender:
                        continue
                    if self.speaker_mode == "gender_fixed":
                        if not self.enable_gender or (item.gender and item.gender == existing.gender) or (not item.gender and not existing.gender):
                            target = existing
                            break
                        continue
                    if existing.vector.shape == item.vector.shape and float(np.dot(existing.vector, item.vector)) >= min_sim:
                        target = existing
                        break
                if target is None:
                    kept.append(item)
                    continue
                total_sec = target.total_sec + item.total_sec
                if target.vector.shape == item.vector.shape:
                    w1 = max(0.2, target.total_sec)
                    w2 = max(0.2, item.total_sec)
                    blended = (w1 * target.vector + w2 * item.vector) / max(1e-6, w1 + w2)
                    norm = float(np.linalg.norm(blended))
                    if norm > 1e-6:
                        target.vector = (blended / norm).astype(np.float32)
                target.count += item.count
                target.total_sec = total_sec
                merged_count += 1
            self._centroids = kept
            if self._last_speaker and not any(c.label == self._last_speaker for c in kept):
                self._last_speaker = kept[0].label if kept else ""
            return merged_count

    def _get_gender_classifier(self) -> Optional[VoiceGenderClassifier]:
        if not self.enable_gender:
            return None
        if self._gender_clf is None:
            self._gender_clf = get_shared_gender_classifier(
                models_cache_dir=self.models_cache_dir,
                auto_download=self.auto_download_models,
                enable_onnx=True,
            )
        return self._gender_clf

    def _get_neural_embedder(self) -> Optional[CampPlusSpeakerEmbedder]:
        if not self.enable_neural_embedding:
            return None
        if self._neural_embedder is None:
            self._neural_embedder = get_shared_speaker_embedder(
                models_cache_dir=self.models_cache_dir,
                auto_download=self.auto_download_models,
                enable_onnx=True,
            )
        return self._neural_embedder

    def reset(self) -> None:
        """누적된 화자 클러스터 상태를 초기화합니다."""
        with self._lock:
            self._centroids.clear()
            self._last_speaker = ""

    @property
    def speaker_count(self) -> int:
        """현재까지 탐지된 고유 화자 수."""
        with self._lock:
            return len(self._centroids)

    def get_speaker_profiles(self) -> dict[str, dict[str, Any]]:
        """현재까지 탐지된 화자별 성별·음높이·할당 성우 요약을 반환합니다."""
        with self._lock:
            return {
                c.label: {
                    "speaker": c.label,
                    "gender": c.gender,
                    "voice_id": c.voice_id,
                    "f0_hz": round(c.f0_hz_ema, 1),
                    "female_prob": round(c.female_prob_ema, 3),
                    "count": c.count,
                    "total_sec": round(c.total_sec, 2),
                }
                for c in self._centroids
            }

    def _centroid_assignment(self, item: Optional[_SpeakerCentroid]) -> SpeakerAssignment:
        if item is None:
            return SpeakerAssignment()
        return SpeakerAssignment(
            speaker=item.label,
            gender=item.gender,
            voice_id=item.voice_id,
            f0_hz=round(item.f0_hz_ema, 1),
            female_prob=round(item.female_prob_ema, 3),
        )

    def _update_centroid_gender(
        self,
        item: _SpeakerCentroid,
        pred: Optional[GenderPrediction],
        *,
        duration_sec: float,
    ) -> None:
        if not self.enable_gender or pred is None or not pred.gender:
            return

        # F0 평균 갱신 (유효 유성음 프레임이 있는 경우만)
        if pred.f0_hz > 0.0:
            if item.f0_hz_ema <= 0.0:
                item.f0_hz_ema = float(pred.f0_hz)
            else:
                item.f0_hz_ema = 0.78 * item.f0_hz_ema + 0.22 * float(pred.f0_hz)

        # 짧은 추임새(<0.4s)나 낮은 확신도는 가중치를 낮춰 성별 오인 튐 방지
        obs_weight = min(2.0, max(0.2, float(duration_sec))) * max(0.25, float(pred.confidence))
        if duration_sec < 0.40:
            obs_weight *= 0.35

        prev_w = float(item.female_weight_sum)
        new_w = min(12.0, prev_w + obs_weight)
        if prev_w <= 0.0:
            item.female_prob_ema = float(pred.p_female)
        else:
            blend = min(0.65, obs_weight / max(1e-6, prev_w + obs_weight))
            item.female_prob_ema = (1.0 - blend) * item.female_prob_ema + blend * float(pred.p_female)
        item.female_weight_sum = new_w

        # 성별 히스테리시스 판정 (여 <-> 남 잦은 왕복 방지)
        prev_gender = item.gender
        if not prev_gender:
            item.gender = "female" if item.female_prob_ema >= 0.50 else "male"
        elif prev_gender == "female" and item.female_prob_ema <= 0.42:
            item.gender = "male"
        elif prev_gender == "male" and item.female_prob_ema >= 0.58:
            item.gender = "female"

        if not item.voice_id or item.gender != prev_gender:
            used_other = {
                c.voice_id
                for c in self._centroids
                if c is not item and c.voice_id and c.gender == item.gender
            }
            item.voice_id = select_voice_for_cluster(
                item.gender,
                item.f0_hz_ema or pred.f0_hz,
                used_voices=used_other,
                speaker_label=item.label,
            )

    def assign_embedding(
        self,
        embedding: Optional[np.ndarray],
        *,
        duration_sec: float,
        gender_pred: Optional[GenderPrediction] = None,
        threshold_override: Optional[float] = None,
    ) -> str:
        """추출된 임베딩을 기존 화자 중 하나에 배정하거나 새 화자(`S1`, `S2`...)를 생성합니다."""
        res = self._assign_embedding_internal(
            embedding,
            duration_sec=duration_sec,
            gender_pred=gender_pred,
            threshold_override=threshold_override,
        )
        return res.speaker

    def _assign_embedding_internal(
        self,
        embedding: Optional[np.ndarray],
        *,
        duration_sec: float,
        gender_pred: Optional[GenderPrediction] = None,
        threshold_override: Optional[float] = None,
    ) -> SpeakerAssignment:
        dur = max(0.0, float(duration_sec))
        with self._lock:
            if embedding is None:
                fallback = next((c for c in self._centroids if c.label == self._last_speaker), None)
                if fallback is None and self._centroids:
                    fallback = self._centroids[0]
                return self._centroid_assignment(fallback)

            if not self._centroids:
                if dur < 0.20:
                    return SpeakerAssignment()
                label = "S1"
                created = _SpeakerCentroid(label=label, vector=embedding.copy(), count=1, total_sec=dur)
                self._centroids.append(created)
                self._update_centroid_gender(created, gender_pred, duration_sec=dur)
                self._last_speaker = label
                return self._centroid_assignment(created)

            active_threshold = (
                float(threshold_override)
                if threshold_override is not None
                else (self.neural_similarity_threshold if embedding.size >= 128 else self.similarity_threshold)
            )

            compatible: list[_SpeakerCentroid] = [
                c for c in self._centroids if c.vector.shape == embedding.shape
            ]
            if not compatible:
                compatible = self._centroids

            confident_gender = bool(
                gender_pred is not None
                and gender_pred.gender in ("male", "female")
                and gender_pred.confidence >= 0.40
            )
            sims: list[tuple[float, float, _SpeakerCentroid]] = []
            for item in compatible:
                if item.vector.shape != embedding.shape:
                    continue
                raw_sim = float(np.dot(embedding, item.vector))
                eff_sim = raw_sim + (self.hysteresis_bonus if item.label == self._last_speaker else 0.0)
                # 확립된 성별과 반대되는 발화는 성별 교차 병합 방지 (대화 턴 즉시 분리)
                if (
                    item.female_weight_sum >= 0.45
                    and gender_pred is not None
                    and item.gender in ("male", "female")
                    and gender_pred.gender in ("male", "female")
                    and gender_pred.gender != item.gender
                ):
                    if confident_gender:
                        eff_sim -= 0.45
                        raw_sim -= 0.40
                    elif gender_pred.confidence >= 0.12:
                        eff_sim -= 0.15
                        raw_sim -= 0.15
                if (
                    not confident_gender
                    and gender_pred is not None
                    and gender_pred.f0_hz > 0.0
                    and item.f0_hz_ema > 0.0
                ):
                    if (
                        (gender_pred.f0_hz < 160.0 and item.gender == "female" and item.f0_hz_ema >= 190.0)
                        or (gender_pred.f0_hz >= 200.0 and item.gender == "male" and item.f0_hz_ema <= 145.0)
                    ):
                        eff_sim -= 0.20
                        raw_sim -= 0.20
                sims.append((eff_sim, raw_sim, item))

            if not sims:
                return SpeakerAssignment()

            mode_fixed = self.speaker_mode == "gender_fixed"
            is_neural = self.enable_neural_embedding and embedding.size >= 128
            per_gender_cap = self._resolve_per_gender_cap()

            best_eff, best_raw, best_item = max(sims, key=lambda pair: pair[0])
            if confident_gender and gender_pred is not None:
                same_gender_sims = [p for p in sims if p[2].gender == gender_pred.gender]
                if same_gender_sims:
                    best_eff, best_raw, best_item = max(same_gender_sims, key=lambda pair: pair[0])

            gender_mismatch_with_best = bool(
                confident_gender
                and gender_pred is not None
                and best_item.gender in ("male", "female")
                and best_item.gender != gender_pred.gender
            )

            same_gender_count = (
                sum(1 for c in self._centroids if c.gender == gender_pred.gender)
                if (confident_gender and gender_pred is not None)
                else len(self._centroids)
            )
            opposite_gender_spawn = bool(
                gender_mismatch_with_best
                and same_gender_count == 0
                and gender_pred is not None
                and (
                    (dur >= 0.40 and gender_pred.confidence >= 0.70)
                    or (dur >= 0.85 and gender_pred.confidence >= 0.50)
                    or (dur >= 1.20 and gender_pred.confidence >= 0.40)
                )
            )

            if mode_fixed and self.enable_gender:
                # 남1·여1 성별 고정 모드: 동성 화자 과분할 차단, 미등록 반대 성별 1인만 신뢰도 기반으로 분리
                can_spawn_new = opposite_gender_spawn and len(self._centroids) < max(2, self.max_speakers)
            else:
                spawn_threshold = active_threshold - (0.04 if is_neural else 0.0) - (0.06 if dur < 1.80 else 0.0)
                min_same_dur = (
                    max(self.min_new_speaker_sec, self.same_gender_min_new_sec)
                    if is_neural
                    else self.min_new_speaker_sec
                )
                # 성별 활성화 시 동성 상한(per_gender_cap)까지만 추가해 반대 성별 슬롯 고갈 방지
                same_gender_cap_ok = same_gender_count < per_gender_cap
                uncertain_slot_ok = (not self.enable_gender) or (len(self._centroids) < max(1, self.max_speakers - 1))
                same_gender_spawn = bool(
                    not gender_mismatch_with_best
                    and dur >= min_same_dur
                    and best_raw < spawn_threshold
                    and (same_gender_cap_ok if confident_gender else uncertain_slot_ok)
                )
                can_spawn_new = len(self._centroids) < self.max_speakers and (
                    opposite_gender_spawn or same_gender_spawn
                )

            if can_spawn_new:
                label = f"S{len(self._centroids) + 1}"
                created = _SpeakerCentroid(label=label, vector=embedding.copy(), count=1, total_sec=dur)
                self._centroids.append(created)
                self._update_centroid_gender(created, gender_pred, duration_sec=dur)
                self._last_speaker = label
                return self._centroid_assignment(created)

            # 성별이 반대인 발화가 기존 클러스터로 매칭된 경우:
            # 1) 동성 기존 클러스터가 이미 있고 발화가 충분히 신뢰할 만하면 그 클러스터로 재배치
            # 2) 동성 클러스터가 없고 기존 화자 클러스터가 이미 확립된 경우(>=1.5s 또는 >=2회),
            #    짧거나(<1.5s) 중간 신뢰도(<0.78) 노이즈 튐이 기존 화자(best_item.label)를 여성/반대성별로
            #    오염·역덮어쓰기하지 않도록 best_item 원래 성별·음성을 유지한다.
            # 3) max_speakers 포화 상태에서 확실히 긴 반대 성별 발화가 들어온 경우에도 best_item.label과
            #    반대 성별을 한 객체에 섞어 반환하지 않고 비클러스터("") 라벨로 분리한다.
            if gender_mismatch_with_best and gender_pred is not None:
                best_established = best_item.total_sec >= 1.5 or best_item.count >= 2
                existing_same = next(
                    (c for c in self._centroids if c.gender == gender_pred.gender and c.voice_id),
                    None,
                )
                if existing_same is not None:
                    if (dur >= 0.55 and gender_pred.confidence >= 0.65) or not best_established:
                        self._last_speaker = existing_same.label
                        return SpeakerAssignment(
                            speaker=existing_same.label,
                            gender=existing_same.gender,
                            voice_id=existing_same.voice_id,
                            f0_hz=round(gender_pred.f0_hz, 1),
                            female_prob=round(gender_pred.p_female, 3),
                        )
                    best_item.count += 1
                    best_item.total_sec += dur
                    self._last_speaker = best_item.label
                    return self._centroid_assignment(best_item)

                if mode_fixed or len(self._centroids) < self.max_speakers or dur < 1.5 or gender_pred.confidence < 0.78:
                    best_item.count += 1
                    best_item.total_sec += dur
                    self._last_speaker = best_item.label
                    return self._centroid_assignment(best_item)

                voice_id = select_voice_for_cluster(
                    gender_pred.gender,
                    gender_pred.f0_hz,
                    used_voices={c.voice_id for c in self._centroids if c.voice_id},
                )
                self._last_speaker = best_item.label
                return SpeakerAssignment(
                    speaker="",
                    gender=gender_pred.gender,
                    voice_id=voice_id,
                    f0_hz=round(gender_pred.f0_hz, 1),
                    female_prob=round(gender_pred.p_female, 3),
                )

            # 기존 화자로 병합 — 충분히 긴 발화일 때만 센트로이드 EMA 갱신(짧은 추임새 드리프트 방지)
            if dur >= self.min_update_sec and best_raw >= active_threshold - 0.12 and best_item.vector.shape == embedding.shape:
                alpha = self.ema_alpha if best_item.count >= 2 else max(self.ema_alpha, 0.35)
                updated = (1.0 - alpha) * best_item.vector + alpha * embedding
                u_norm = float(np.linalg.norm(updated))
                if u_norm > 1e-6:
                    best_item.vector = (updated / u_norm).astype(np.float32)
            best_item.count += 1
            best_item.total_sec += dur
            self._update_centroid_gender(best_item, gender_pred, duration_sec=dur)
            self._last_speaker = best_item.label
            return self._centroid_assignment(best_item)

    def assign_profile_from_audio(
        self,
        samples: np.ndarray,
        *,
        sample_rate: int = 16000,
        duration_sec: Optional[float] = None,
    ) -> SpeakerAssignment:
        """오디오 파형 배열에서 화자 ID·성별·추천 성우를 함께 추출합니다."""
        dur = float(duration_sec) if duration_sec is not None else (samples.size / max(1, sample_rate))

        gender_pred: Optional[GenderPrediction] = None
        gender_clf = self._get_gender_classifier()
        if gender_clf is not None:
            gender_pred = gender_clf.predict(samples, sample_rate=sample_rate)

        emb: Optional[np.ndarray] = None
        thr_override: Optional[float] = None
        embedder = self._get_neural_embedder()
        if embedder is not None:
            emb = embedder.extract_embedding(samples, sample_rate=sample_rate)
            if emb is not None:
                thr_override = self.neural_similarity_threshold

        if emb is None:
            emb = extract_speaker_embedding(samples, sample_rate=sample_rate)
            thr_override = self.similarity_threshold

        return self._assign_embedding_internal(
            emb,
            duration_sec=dur,
            gender_pred=gender_pred,
            threshold_override=thr_override,
        )

    def assign_from_audio(
        self,
        samples: np.ndarray,
        *,
        sample_rate: int = 16000,
        duration_sec: Optional[float] = None,
    ) -> str:
        """오디오 파형 배열에서 임베딩을 추출해 즉시 화자 라벨을 배정합니다."""
        return self.assign_profile_from_audio(
            samples,
            sample_rate=sample_rate,
            duration_sec=duration_sec,
        ).speaker

    def assign_profile_from_wav_slice(
        self,
        wav_path: Optional[Path],
        *,
        local_start_sec: float,
        local_end_sec: float,
    ) -> SpeakerAssignment:
        """WAV 파일의 특정 로컬 시간 구간을 읽어 화자·성별·추천 성우를 함께 배정합니다."""
        dur = max(0.0, float(local_end_sec) - float(local_start_sec))
        if wav_path is None or not wav_path.is_file() or dur < 0.14:
            with self._lock:
                fallback = next((c for c in self._centroids if c.label == self._last_speaker), None)
                if fallback is None and self._centroids:
                    fallback = self._centroids[0]
                return self._centroid_assignment(fallback)
        samples, sr = read_wav_slice_float32(wav_path, local_start_sec, local_end_sec)
        if samples.size == 0:
            with self._lock:
                fallback = next((c for c in self._centroids if c.label == self._last_speaker), None)
                if fallback is None and self._centroids:
                    fallback = self._centroids[0]
                return self._centroid_assignment(fallback)
        return self.assign_profile_from_audio(samples, sample_rate=sr, duration_sec=dur)

    def assign_from_wav_slice(
        self,
        wav_path: Optional[Path],
        *,
        local_start_sec: float,
        local_end_sec: float,
    ) -> str:
        """WAV 파일의 특정 로컬 시간 구간을 읽어 화자 라벨을 배정합니다."""
        return self.assign_profile_from_wav_slice(
            wav_path,
            local_start_sec=local_start_sec,
            local_end_sec=local_end_sec,
        ).speaker


def assign_speakers_to_segments(
    segments: Sequence[AsrSegment],
    audio_path: Optional[Path],
    *,
    clusterer: Optional[OnlineSpeakerClusterer] = None,
    time_offset_sec: float = 0.0,
) -> list[AsrSegment]:
    """AsrSegment 목록에 `speaker`, `speaker_gender`, `voice_id`를 부여한 새 리스트를 반환합니다."""
    if not segments:
        return []
    active_clusterer = clusterer or OnlineSpeakerClusterer()
    results: list[AsrSegment] = []
    for seg in segments:
        local_start = max(0.0, float(seg.start_sec) - float(time_offset_sec))
        local_end = max(local_start, float(seg.end_sec) - float(time_offset_sec))
        prof = active_clusterer.assign_profile_from_wav_slice(
            audio_path,
            local_start_sec=local_start,
            local_end_sec=local_end,
        )
        changed = (
            prof.speaker != seg.speaker
            or prof.gender != getattr(seg, "speaker_gender", "")
            or prof.voice_id != getattr(seg, "voice_id", "")
        )
        results.append(
            replace(
                seg,
                speaker=prof.speaker,
                speaker_gender=prof.gender,
                voice_id=prof.voice_id,
            )
            if changed
            else seg
        )
    return results
