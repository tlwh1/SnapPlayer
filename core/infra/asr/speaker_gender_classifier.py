"""경량 CPU ONNX 기반 화자 성별 분류(audEERING w2v2-L-robust-6 / ECAPA-TDNN 폴백) 및 화자 임베딩(CAM++) 모듈.

RTX 4080 GPU VRAM(Whisper + LLM 점유)을 전혀 사용하지 않고 CPU ONNX Runtime만으로
1) 대화/소음 강인 성별 판별 (`audEERING w2v2-L-robust-6-age-gender` ONNX 1순위, `ECAPA-Q8` 2순위)
2) 고정밀 화자 구분 임베딩 (`Wespeaker/wespeaker-voxceleb-campplus-LM`, ~28MB ONNX, 512차원)
을 실시간 저지연으로 수행하며, 오프라인/미설치 환경에서는 F0+포만트 음향 추론으로 자동 폴백합니다.
"""

from __future__ import annotations

import logging
import math
import os
import shutil
import tempfile
import threading
import urllib.request
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

import numpy as np

logger = logging.getLogger("substream.speaker_gender")

DEFAULT_W2V2_GENDER_SUBDIR = "w2v2_age_gender_6"
DEFAULT_W2V2_GENDER_URL = (
    "https://zenodo.org/records/7761387/files/w2v2-L-robust-6-age-gender.25c844af-1.1.1.zip"
)
DEFAULT_GENDER_MODEL_REPO = "Alice-Sabrina-Ivy/voice-gender-classifier-onnx-q8"
DEFAULT_GENDER_MODEL_FILE = "onnx/model_quantized.onnx"
DEFAULT_EMBED_MODEL_REPO = "Wespeaker/wespeaker-voxceleb-campplus-LM"
DEFAULT_EMBED_MODEL_FILE = "voxceleb_CAM++_LM.onnx"


def _is_offline_env() -> bool:
    """HF_HUB_OFFLINE/TRANSFORMERS_OFFLINE 설정 시 원격 모델 다운로드를 차단합니다."""
    for env_name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        if os.environ.get(env_name, "").strip().lower() in {"1", "true", "yes", "on"}:
            return True
    return False


@dataclass(frozen=True)
class GenderPrediction:
    """단일 발화 조각의 성별·음높이 추론 결과."""

    gender: str  # "female" | "male" | ""
    p_female: float
    p_male: float
    f0_hz: float
    confidence: float
    source: str  # "onnx+f0" | "onnx" | "acoustic" | "none"


@lru_cache(maxsize=4)
def _kaldi_fbank_tables(sample_rate: int = 16000, n_fft: int = 512, win_len: int = 400, n_mels: int = 80) -> tuple[np.ndarray, np.ndarray]:
    """Kaldi 호환 80-bin 멜 필터뱅크와 Povey 윈도우를 1회 계산해 캐싱합니다."""
    freqs = np.fft.rfftfreq(n_fft, 1.0 / float(sample_rate))

    def hz2mel(f: float) -> float:
        return 1127.0 * math.log(1.0 + f / 700.0)

    def mel2hz(m: float) -> float:
        return 700.0 * (math.exp(m / 1127.0) - 1.0)

    mel_points = np.linspace(hz2mel(20.0), hz2mel(float(sample_rate) * 0.5), n_mels + 2)
    hz_points = np.array([mel2hz(float(m)) for m in mel_points], dtype=np.float32)

    fb = np.zeros((n_mels, freqs.size), dtype=np.float32)
    for idx in range(1, n_mels + 1):
        lo, center, hi = hz_points[idx - 1], hz_points[idx], hz_points[idx + 1]
        up = (freqs - lo) / max(1e-6, float(center - lo))
        down = (hi - freqs) / max(1e-6, float(hi - center))
        fb[idx - 1] = np.maximum(0.0, np.minimum(up, down))

    n = np.arange(win_len, dtype=np.float32)
    povey = np.power(0.5 - 0.5 * np.cos(2.0 * np.pi * n / float(max(1, win_len - 1))), 0.85).astype(np.float32)
    return fb, povey


def compute_kaldi_fbank_numpy(samples: np.ndarray, sample_rate: int = 16000) -> Optional[np.ndarray]:
    """순수 numpy로 WeSpeaker CAM++ 입력 규격 `(T, 80)` CMN 멜 필터뱅크를 추출합니다."""
    sig = np.asarray(samples, dtype=np.float32).reshape(-1)
    win_len = int(round(sample_rate * 0.025))
    hop_len = int(round(sample_rate * 0.010))
    n_fft = 512 if win_len <= 512 else 1024
    if sig.size < win_len + hop_len * 2:
        return None

    scaled = sig * 32768.0
    frames = np.lib.stride_tricks.sliding_window_view(scaled, win_len)[::hop_len].copy()
    if frames.shape[0] < 4:
        return None

    frames -= np.mean(frames, axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1]
    frames[:, 0] *= 0.03

    fb, povey = _kaldi_fbank_tables(sample_rate=sample_rate, n_fft=n_fft, win_len=win_len, n_mels=80)
    frames *= povey[None, :]
    spec = np.fft.rfft(frames, n=n_fft, axis=1)
    power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)
    log_mel = np.log(np.maximum(power @ fb.T, 1e-10))
    cmn = log_mel - np.mean(log_mel, axis=0, keepdims=True)
    return cmn.astype(np.float32)


def estimate_f0_hz_and_tilt(samples: np.ndarray, sample_rate: int = 16000) -> tuple[float, float]:
    """모노 파형에서 유성음 기본 주파수 중앙값(F0 Hz)과 스펙트럼 밝기 기울기를 추정합니다."""
    sig = np.asarray(samples, dtype=np.float32).reshape(-1)
    win_len = 512 if sample_rate >= 12000 else 256
    hop_len = max(80, int(round(sample_rate * 0.010)))
    if sig.size < win_len + hop_len * 3:
        return 0.0, 0.0

    stride_view = np.lib.stride_tricks.sliding_window_view(sig, win_len)[::hop_len]
    frame_rms = np.sqrt(np.mean(stride_view * stride_view, axis=1) + 1e-12)
    peak_rms = float(np.max(frame_rms))
    if peak_rms < 1e-4:
        return 0.0, 0.0

    med_rms = float(np.median(frame_rms))
    thr = max(peak_rms * 0.14, med_rms * 0.35, 1e-4)
    active = stride_view[frame_rms >= thr]
    if active.shape[0] < 3:
        return 0.0, 0.0
    if active.shape[0] > 320:
        active = active[np.linspace(0, active.shape[0] - 1, 320, dtype=np.int32)]

    min_lag = max(16, int(sample_rate // 380))
    max_lag = min(active.shape[1] // 2, int(sample_rate // 65))
    f0_hz = 0.0
    if max_lag > min_lag + 2:
        half = active.shape[1] - max_lag
        if half >= 64:
            # YIN CMNDF: 단순 ACF 피크의 2배수 배음 옥타브 점프(남성 저음이 290~310Hz로 튀는 현상) 억제
            diffs = np.empty((active.shape[0], max_lag + 1), dtype=np.float32)
            diffs[:, 0] = 0.0
            base = active[:, :half]
            for tau in range(1, max_lag + 1):
                d = base - active[:, tau : tau + half]
                diffs[:, tau] = np.sum(d * d, axis=1)
            cum = np.cumsum(diffs[:, 1:], axis=1)
            taus = np.arange(1, max_lag + 1, dtype=np.float32)[None, :]
            cmndf = diffs[:, 1:] * taus / np.maximum(cum, 1e-9)
            sub = cmndf[:, min_lag - 1 : max_lag]
            f0_vals: list[float] = []
            for r in range(sub.shape[0]):
                row = sub[r]
                best_i = -1
                for idx in range(1, row.size - 1):
                    if row[idx] < 0.18 and row[idx] <= row[idx - 1] and row[idx] <= row[idx + 1]:
                        best_i = idx
                        break
                if best_i < 0:
                    m_idx = int(np.argmin(row))
                    if row[m_idx] < 0.30:
                        best_i = m_idx
                if best_i >= 0:
                    tau_val = float(best_i + min_lag)
                    f0_vals.append(float(np.clip(float(sample_rate) / max(tau_val, 1.0), 65.0, 380.0)))
            if len(f0_vals) >= 2:
                f0_hz = float(np.median(f0_vals))

    # 저대역(100~900Hz) vs 중고대역(1000~4500Hz) 스펙트럼 기울기
    win = np.hanning(win_len).astype(np.float32)
    fft_mag = np.abs(np.fft.rfft(active * win[None, :], n=win_len, axis=1))
    freqs = np.fft.rfftfreq(win_len, 1.0 / float(sample_rate))
    low_bins = (freqs >= 100.0) & (freqs <= 900.0)
    high_bins = (freqs >= 1000.0) & (freqs <= 4500.0)
    tilt = 0.0
    if np.any(low_bins) and np.any(high_bins):
        low_e = float(np.mean(np.log(np.mean(fft_mag[:, low_bins] ** 2, axis=1) + 1e-9)))
        high_e = float(np.mean(np.log(np.mean(fft_mag[:, high_bins] ** 2, axis=1) + 1e-9)))
        tilt = float(np.clip(high_e - low_e, -6.0, 6.0))
    return f0_hz, tilt


def extract_active_speech_samples(
    samples: np.ndarray,
    sample_rate: int = 16000,
    *,
    max_sec: float = 6.0,
) -> np.ndarray:
    """앞뒤 무음/배경 잡음 구간을 제거하고 유효 발화 구간만 정규화해 반환합니다."""
    sig = np.asarray(samples, dtype=np.float32).reshape(-1)
    if sig.size < int(sample_rate * 0.14):
        return np.empty(0, dtype=np.float32)

    win_len = max(160, int(round(sample_rate * 0.025)))
    hop_len = max(80, int(round(sample_rate * 0.010)))
    if sig.size <= win_len:
        return sig

    frames = np.lib.stride_tricks.sliding_window_view(sig, win_len)[::hop_len]
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    peak_rms = float(np.max(rms))
    if peak_rms < 1e-4:
        return np.empty(0, dtype=np.float32)

    med_rms = float(np.median(rms))
    thr = max(peak_rms * 0.14, med_rms * 0.35, 1e-4)
    active_idx = np.flatnonzero(rms >= thr)
    if active_idx.size >= 8:
        # 0.12초 이하 짧은 쉼표는 유지하되 앞뒤 긴 무음·잡음 여백은 잘라냄
        start_sample = max(0, int(active_idx[0]) * hop_len - hop_len)
        end_sample = min(sig.size, int(active_idx[-1]) * hop_len + win_len + hop_len)
        sliced = sig[start_sample:end_sample]
    else:
        sliced = sig

    max_samples = int(max(0.5, float(max_sec)) * sample_rate)
    if sliced.size > max_samples:
        # 가장 에너지가 집중된 연속 중앙 윈도우 선택
        hop_step = max(1, (sliced.size - max_samples) // max_samples)
        offset = (sliced.size - max_samples) // 2
        if hop_step >= 1:
            sliced = sliced[offset : offset + max_samples]

    out = sliced.astype(np.float32, copy=True)
    out -= float(np.mean(out))
    peak = float(np.max(np.abs(out)))
    if peak > 1e-4:
        out *= 0.45 / peak
    return out


def estimate_acoustic_gender(samples: np.ndarray, sample_rate: int = 16000) -> GenderPrediction:
    """ONNX 모델이 없을 때 F0(기본 주파수)와 스펙트럼 기울기로 성별 확률을 추정합니다."""
    f0_hz, tilt = estimate_f0_hz_and_tilt(samples, sample_rate=sample_rate)
    if f0_hz <= 0.0:
        return GenderPrediction(
            gender="",
            p_female=0.5,
            p_male=0.5,
            f0_hz=0.0,
            confidence=0.0,
            source="none",
        )

    # 성인 평균 F0 경계 (~164Hz) + 성도 밝기 보조 (-0.5 ~ +0.5 범위)
    z = (f0_hz - 164.0) / 16.0 + max(-0.8, min(0.8, (tilt + 2.2) * 0.18))
    p_fem = float(1.0 / (1.0 + math.exp(-max(-10.0, min(10.0, z)))))
    p_male = 1.0 - p_fem
    gender = "female" if p_fem >= 0.5 else "male"
    conf = abs(p_fem - 0.5) * 2.0
    return GenderPrediction(
        gender=gender,
        p_female=p_fem,
        p_male=p_male,
        f0_hz=f0_hz,
        confidence=conf,
        source="acoustic",
    )


def _softmax2(logits: np.ndarray) -> tuple[float, float]:
    a0 = float(logits[0])
    a1 = float(logits[1])
    m = max(a0, a1)
    e0 = math.exp(a0 - m)
    e1 = math.exp(a1 - m)
    denom = e0 + e1
    if denom <= 0.0:
        return 0.5, 0.5
    return e0 / denom, e1 / denom


def _softmax3(logits: np.ndarray) -> tuple[float, float, float]:
    vals = [float(logits[0]), float(logits[1]), float(logits[2])]
    m = max(vals)
    exps = [math.exp(v - m) for v in vals]
    denom = sum(exps)
    if denom <= 0.0:
        return 1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0
    return exps[0] / denom, exps[1] / denom, exps[2] / denom


def _resolve_w2v2_gender_model_file(
    *,
    models_cache_dir: Optional[Path],
    subdir_name: str = DEFAULT_W2V2_GENDER_SUBDIR,
    download_url: str = DEFAULT_W2V2_GENDER_URL,
    auto_download: bool,
) -> Optional[Path]:
    """대화·배경음 강인 audEERING w2v2-L-robust-6 성별 ONNX 파일을 찾거나 다운로드합니다."""
    candidate_roots: list[Path] = []
    if models_cache_dir is not None:
        candidate_roots.append(Path(models_cache_dir) / subdir_name)
    default_root = Path(__file__).resolve().parents[3] / "data" / "models" / subdir_name
    if default_root not in candidate_roots:
        candidate_roots.append(default_root)

    for root in candidate_roots:
        local_model = root / "model.onnx"
        if local_model.is_file() and local_model.stat().st_size > 1_000_000:
            return local_model

    if not auto_download or _is_offline_env() or not candidate_roots:
        return None

    target_root = candidate_roots[0]
    target_root.mkdir(parents=True, exist_ok=True)
    tmp_zip_path: Optional[Path] = None
    try:
        logger.info("대화/소음 강인 w2v2-L 성별 분류 ONNX 모델 다운로드 중 (%s)...", subdir_name)
        with tempfile.NamedTemporaryFile(
            dir=str(target_root), prefix="w2v2_", suffix=".zip", delete=False
        ) as tmp_f:
            tmp_zip_path = Path(tmp_f.name)
        req = urllib.request.Request(download_url, headers={"User-Agent": "SubStreamStudio/1.0"})
        with urllib.request.urlopen(req, timeout=180) as resp, tmp_zip_path.open("wb") as out_f:
            shutil.copyfileobj(resp, out_f, length=1024 * 1024)
        with zipfile.ZipFile(tmp_zip_path, "r") as zf:
            for member in zf.namelist():
                base = Path(member).name
                if base in {"model.onnx", "model.yaml"}:
                    with zf.open(member) as src_f, (target_root / base).open("wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f, length=1024 * 1024)
        final_model = target_root / "model.onnx"
        if final_model.is_file() and final_model.stat().st_size > 1_000_000:
            logger.info("w2v2-L 성별 분류 ONNX 설치 완료: %s", final_model)
            return final_model
        return None
    except Exception as exc:
        logger.warning("w2v2-L 성별 모델 다운로드 실패 (ECAPA 폴백 사용): %s", exc)
        return None
    finally:
        if tmp_zip_path is not None and tmp_zip_path.exists():
            try:
                tmp_zip_path.unlink(missing_ok=True)
            except OSError:
                pass


def _resolve_onnx_model_file(
    repo_id: str,
    filename: str,
    *,
    models_cache_dir: Optional[Path],
    subdir_name: str,
    auto_download: bool,
) -> Optional[Path]:
    """로컬 모델 캐시에서 ONNX 파일을 찾고 필요 시 Hugging Face Hub에서 안전하게 다운로드합니다."""
    effective_auto_download = bool(auto_download) and not _is_offline_env()
    if models_cache_dir is not None:
        local_root = Path(models_cache_dir) / subdir_name
        local_candidate = local_root / filename
        if local_candidate.is_file() and local_candidate.stat().st_size > 1024:
            return local_candidate
        if not effective_auto_download:
            return None
        try:
            from huggingface_hub import hf_hub_download

            local_root.mkdir(parents=True, exist_ok=True)
            downloaded = hf_hub_download(
                repo_id=repo_id,
                filename=filename,
                local_dir=str(local_root),
            )
            p = Path(downloaded)
            return p if p.is_file() else None
        except Exception as exc:
            logger.warning("ONNX 모델 다운로드 실패 (%s/%s): %s", repo_id, filename, exc)
            return None

    try:
        from huggingface_hub import hf_hub_download

        downloaded = hf_hub_download(
            repo_id=repo_id,
            filename=filename,
            local_files_only=not effective_auto_download,
        )
        p = Path(downloaded)
        return p if p.is_file() else None
    except Exception as exc:
        if effective_auto_download:
            logger.warning("ONNX 모델 로드/다운로드 실패 (%s/%s): %s", repo_id, filename, exc)
        return None


class VoiceGenderClassifier:
    """audEERING w2v2-L-robust-6 ONNX(1순위) / ECAPA-TDNN Q8 ONNX(2순위) / 음향 F0 폴백 화자 성별 판별기."""

    def __init__(
        self,
        *,
        models_cache_dir: Optional[Path] = None,
        repo_id: str = DEFAULT_GENDER_MODEL_REPO,
        filename: str = DEFAULT_GENDER_MODEL_FILE,
        w2v2_subdir: str = DEFAULT_W2V2_GENDER_SUBDIR,
        w2v2_url: str = DEFAULT_W2V2_GENDER_URL,
        auto_download: bool = True,
        intra_threads: int = 2,
        enable_onnx: bool = True,
    ) -> None:
        self._models_cache_dir = models_cache_dir
        self._repo_id = repo_id
        self._filename = filename
        self._w2v2_subdir = w2v2_subdir
        self._w2v2_url = w2v2_url
        self._auto_download = auto_download
        self._intra_threads = max(1, int(intra_threads))
        self._enable_onnx = bool(enable_onnx)
        self._lock = threading.Lock()
        self._session: Any = None
        self._load_attempted: bool = False
        self._model_kind: str = "ecapa"  # "w2v2" | "ecapa"
        self._input_name: str = "input_values"
        self._output_name: str = "logits"
        self._aux_ecapa_lock = threading.Lock()
        self._aux_ecapa_session: Any = None
        self._aux_ecapa_attempted: bool = False
        self._aux_ecapa_input_name: str = "input_values"
        self._aux_ecapa_output_name: str = "logits"

    def _ensure_aux_ecapa_session(self) -> Any:
        """w2v2 경계 구간(0.25~0.55) 보강용 ECAPA-TDNN Q8 보조 ONNX를 지연 로드합니다."""
        if not self._enable_onnx:
            return None
        if self._aux_ecapa_session is not None:
            return self._aux_ecapa_session
        if self._aux_ecapa_attempted:
            return None
        with self._aux_ecapa_lock:
            if self._aux_ecapa_session is not None or self._aux_ecapa_attempted:
                return self._aux_ecapa_session
            self._aux_ecapa_attempted = True
            try:
                import onnxruntime as ort
            except Exception:
                return None
            model_path = _resolve_onnx_model_file(
                self._repo_id,
                self._filename,
                models_cache_dir=self._models_cache_dir,
                subdir_name="voice_gender_onnx_q8",
                auto_download=self._auto_download,
            )
            if model_path is None:
                return None
            try:
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = self._intra_threads
                opts.inter_op_num_threads = 1
                opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                sess = ort.InferenceSession(
                    str(model_path),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                inputs = sess.get_inputs()
                outputs = sess.get_outputs()
                if inputs:
                    self._aux_ecapa_input_name = inputs[0].name
                if outputs:
                    self._aux_ecapa_output_name = outputs[0].name
                self._aux_ecapa_session = sess
                logger.info("성별 경계 보강용 보조 ECAPA-TDNN ONNX 로드 완료 (%s)", model_path.name)
            except Exception as exc:
                logger.debug("보조 ECAPA-TDNN ONNX 로드 생략: %s", exc)
            return self._aux_ecapa_session

    def _infer_aux_ecapa_female_prob(self, infer_sig: np.ndarray) -> Optional[float]:
        sess = self._ensure_aux_ecapa_session()
        if sess is None:
            return None
        try:
            logits = sess.run(
                [self._aux_ecapa_output_name],
                {self._aux_ecapa_input_name: infer_sig[None, :]},
            )[0][0]
            _p_male_onnx, p_fem_onnx = _softmax2(logits)
            return float(p_fem_onnx)
        except Exception as exc:
            logger.debug("보조 ECAPA-TDNN 추론 실패: %s", exc)
            return None

    @property
    def is_onnx_ready(self) -> bool:
        return self._session is not None

    def _ensure_session(self) -> Any:
        if not self._enable_onnx:
            return None
        if self._session is not None:
            return self._session
        if self._load_attempted:
            return None
        with self._lock:
            if self._session is not None or self._load_attempted:
                return self._session
            self._load_attempted = True
            try:
                import onnxruntime as ort
            except Exception as exc:
                logger.warning("onnxruntime 로드 실패 (음향 폴백 사용): %s", exc)
                return None

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = self._intra_threads
            opts.inter_op_num_threads = 1
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

            w2v2_path = _resolve_w2v2_gender_model_file(
                models_cache_dir=self._models_cache_dir,
                subdir_name=self._w2v2_subdir,
                download_url=self._w2v2_url,
                auto_download=self._auto_download,
            )
            if w2v2_path is not None:
                try:
                    sess = ort.InferenceSession(
                        str(w2v2_path),
                        sess_options=opts,
                        providers=["CPUExecutionProvider"],
                    )
                    inputs = sess.get_inputs()
                    outputs = sess.get_outputs()
                    self._input_name = inputs[0].name if inputs else "signal"
                    out_names = [o.name for o in outputs]
                    self._output_name = "logits_gender" if "logits_gender" in out_names else out_names[-1]
                    self._model_kind = "w2v2"
                    self._session = sess
                    logger.info("w2v2-L-robust-6 성별 분류 ONNX 로드 완료 (%s)", w2v2_path)
                    return self._session
                except Exception as exc:
                    logger.warning("w2v2-L 성별 ONNX 로드 실패 (ECAPA 폴백 시도): %s", exc)

            model_path = _resolve_onnx_model_file(
                self._repo_id,
                self._filename,
                models_cache_dir=self._models_cache_dir,
                subdir_name="voice_gender_onnx_q8",
                auto_download=self._auto_download,
            )
            if model_path is None:
                return None
            try:
                sess = ort.InferenceSession(
                    str(model_path),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                inputs = sess.get_inputs()
                outputs = sess.get_outputs()
                if inputs:
                    self._input_name = inputs[0].name
                if outputs:
                    self._output_name = outputs[0].name
                self._model_kind = "ecapa"
                self._session = sess
                logger.info("ECAPA-TDNN 성별 분류 ONNX 로드 완료 (%s)", model_path.name)
            except Exception as exc:
                logger.warning("성별 분류 ONNX 세션 초기화 실패 (음향 폴백 사용): %s", exc)
                self._session = None
            return self._session

    def predict(self, samples: np.ndarray, sample_rate: int = 16000) -> GenderPrediction:
        """16kHz 모노 파형에서 활성 발화 구간만 정제한 뒤 성별과 F0를 예측합니다."""
        raw_sig = np.asarray(samples, dtype=np.float32).reshape(-1)
        # w2v2 Transformer 셀프어텐션은 O(T^2)이므로 3.0초 활성 구간으로 제한해 정확도 유지 + ~2.5배 고속화
        max_window_sec = 3.0 if self._model_kind in ("w2v2", "") else 4.5
        active_sig = extract_active_speech_samples(raw_sig, sample_rate=sample_rate, max_sec=max_window_sec)
        if active_sig.size < int(sample_rate * 0.14):
            # 과도한 게이팅으로 짧은 유성음 구간이 누락된 경우 원본 정규화 파형 재사용
            if raw_sig.size >= int(sample_rate * 0.20) and float(np.max(np.abs(raw_sig))) >= 1e-3:
                clipped = raw_sig[: int(sample_rate * max_window_sec)].astype(np.float32, copy=True)
                clipped -= float(np.mean(clipped))
                pk = float(np.max(np.abs(clipped)))
                if pk > 1e-4:
                    clipped *= 0.45 / pk
                active_sig = clipped
            else:
                return GenderPrediction("", 0.5, 0.5, 0.0, 0.0, "none")

        acoustic = estimate_acoustic_gender(active_sig, sample_rate=sample_rate)
        sess = self._ensure_session()
        if sess is None:
            return acoustic

        # 16kHz 외 샘플레이트 입력 방어적 리샘플링
        infer_sig = active_sig
        if int(sample_rate) != 16000 and int(sample_rate) > 0:
            n16 = max(1600, int(round(active_sig.size * 16000.0 / float(sample_rate))))
            infer_sig = np.interp(
                np.linspace(0, active_sig.size - 1, n16),
                np.arange(active_sig.size),
                active_sig,
            ).astype(np.float32)

        if self._model_kind == "w2v2" and infer_sig.size < 1600:
            infer_sig = np.pad(infer_sig, (0, 1600 - infer_sig.size)).astype(np.float32)

        try:
            logits = sess.run([self._output_name], {self._input_name: infer_sig[None, :]})[0][0]
            if self._model_kind == "w2v2":
                # labels: [female, male, child]
                p_fem_raw, p_male_raw, p_child = _softmax3(logits)
                denom = p_fem_raw + p_male_raw
                p_fem = (p_fem_raw / denom) if denom > 1e-6 else 0.5
                # 아동/고음 로짓으로 분산된 여성·하이톤 화자 보정 (YIN F0 >= 190Hz 동반 시)
                if p_child >= 0.15 and acoustic.f0_hz >= 190.0:
                    p_fem = min(1.0, p_fem + 0.70 * p_child)
                # w2v2 경계 구간(0.25~0.55)에서만 YIN F0 >= 195Hz + ECAPA-Q8 >= 0.85 합의 시 여성 승격
                if 0.25 <= p_fem < 0.55 and acoustic.f0_hz >= 195.0:
                    epf = self._infer_aux_ecapa_female_prob(infer_sig)
                    if epf is not None and epf >= 0.85:
                        p_fem = max(p_fem, 0.25 * p_fem + 0.52 * epf + 0.23 * acoustic.p_female)
                source = "onnx-w2v2"
            else:
                # config.json id2label: {"0": "male", "1": "female"}
                _p_male_onnx, p_fem_onnx = _softmax2(logits)
                p_fem = p_fem_onnx
                source = "onnx-ecapa"
        except Exception as exc:
            logger.debug("성별 ONNX 추론 실패 (음향 폴백): %s", exc)
            return acoustic

        p_fem = max(0.0, min(1.0, float(p_fem)))
        p_male = 1.0 - p_fem
        gender = "female" if p_fem >= 0.5 else "male"
        conf = abs(p_fem - 0.5) * 2.0
        return GenderPrediction(
            gender=gender,
            p_female=p_fem,
            p_male=p_male,
            f0_hz=acoustic.f0_hz,
            confidence=conf,
            source=source,
        )


class CampPlusSpeakerEmbedder:
    """WeSpeaker CAM++ LM ONNX(~28MB, CPU) 512차원 신경망 화자 임베딩 추출기."""

    def __init__(
        self,
        *,
        models_cache_dir: Optional[Path] = None,
        repo_id: str = DEFAULT_EMBED_MODEL_REPO,
        filename: str = DEFAULT_EMBED_MODEL_FILE,
        auto_download: bool = True,
        intra_threads: int = 2,
        enable_onnx: bool = True,
    ) -> None:
        self._models_cache_dir = models_cache_dir
        self._repo_id = repo_id
        self._filename = filename
        self._auto_download = auto_download
        self._intra_threads = max(1, int(intra_threads))
        self._enable_onnx = bool(enable_onnx)
        self._lock = threading.Lock()
        self._session: Any = None
        self._load_attempted: bool = False
        self._input_name: str = "feats"
        self._output_name: str = "embs"

    @property
    def is_onnx_ready(self) -> bool:
        return self._session is not None

    def _ensure_session(self) -> Any:
        if not self._enable_onnx:
            return None
        if self._session is not None:
            return self._session
        if self._load_attempted:
            return None
        with self._lock:
            if self._session is not None or self._load_attempted:
                return self._session
            self._load_attempted = True
            model_path = _resolve_onnx_model_file(
                self._repo_id,
                self._filename,
                models_cache_dir=self._models_cache_dir,
                subdir_name="wespeaker_campplus_onnx",
                auto_download=self._auto_download,
            )
            if model_path is None:
                return None
            try:
                import onnxruntime as ort

                opts = ort.SessionOptions()
                opts.intra_op_num_threads = self._intra_threads
                opts.inter_op_num_threads = 1
                opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                sess = ort.InferenceSession(
                    str(model_path),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                inputs = sess.get_inputs()
                outputs = sess.get_outputs()
                if inputs:
                    self._input_name = inputs[0].name
                if outputs:
                    self._output_name = outputs[0].name
                self._session = sess
                logger.info("WeSpeaker CAM++ 화자 임베딩 ONNX 로드 완료 (%s)", model_path.name)
            except Exception as exc:
                logger.warning("CAM++ ONNX 로드 실패 (MFCC+F0 폴백 사용): %s", exc)
                self._session = None
            return self._session

    def extract_embedding(self, samples: np.ndarray, sample_rate: int = 16000) -> Optional[np.ndarray]:
        """16kHz 모노 파형에서 L2 정규화된 512차원 CAM++ 화자 임베딩을 추출합니다."""
        sess = self._ensure_session()
        if sess is None:
            return None

        active_sig = extract_active_speech_samples(samples, sample_rate=sample_rate, max_sec=6.0)
        if active_sig.size < int(sample_rate * 0.16):
            return None

        if int(sample_rate) != 16000 and int(sample_rate) > 0:
            n16 = max(1600, int(round(active_sig.size * 16000.0 / float(sample_rate))))
            active_sig = np.interp(
                np.linspace(0, active_sig.size - 1, n16),
                np.arange(active_sig.size),
                active_sig,
            ).astype(np.float32)

        feats = compute_kaldi_fbank_numpy(active_sig, sample_rate=16000)
        if feats is None or feats.shape[0] < 8:
            return None

        try:
            raw_emb = sess.run([self._output_name], {self._input_name: feats[None, :, :]})[0][0]
            emb = np.asarray(raw_emb, dtype=np.float32).reshape(-1)
            norm = float(np.linalg.norm(emb))
            if not np.isfinite(norm) or norm < 1e-6:
                return None
            return emb / norm
        except Exception as exc:
            logger.debug("CAM++ 추론 실패: %s", exc)
            return None


_SHARED_LOCK = threading.Lock()
_SHARED_GENDER_CLASSIFIERS: dict[tuple[str, bool, bool], VoiceGenderClassifier] = {}
_SHARED_SPEAKER_EMBEDDERS: dict[tuple[str, bool, bool], CampPlusSpeakerEmbedder] = {}


def get_shared_gender_classifier(
    *,
    models_cache_dir: Optional[Path] = None,
    auto_download: bool = True,
    enable_onnx: bool = True,
) -> VoiceGenderClassifier:
    """동일 설정의 ONNX 성별 분류기를 프로세스 내에서 재사용합니다."""
    key = (str(models_cache_dir.resolve()) if models_cache_dir else "", bool(auto_download), bool(enable_onnx))
    with _SHARED_LOCK:
        inst = _SHARED_GENDER_CLASSIFIERS.get(key)
        if inst is None:
            inst = VoiceGenderClassifier(
                models_cache_dir=models_cache_dir,
                auto_download=auto_download,
                enable_onnx=enable_onnx,
            )
            _SHARED_GENDER_CLASSIFIERS[key] = inst
        return inst


def get_shared_speaker_embedder(
    *,
    models_cache_dir: Optional[Path] = None,
    auto_download: bool = True,
    enable_onnx: bool = True,
) -> CampPlusSpeakerEmbedder:
    """동일 설정의 CAM++ ONNX 임베딩 추출기를 프로세스 내에서 재사용합니다."""
    key = (str(models_cache_dir.resolve()) if models_cache_dir else "", bool(auto_download), bool(enable_onnx))
    with _SHARED_LOCK:
        inst = _SHARED_SPEAKER_EMBEDDERS.get(key)
        if inst is None:
            inst = CampPlusSpeakerEmbedder(
                models_cache_dir=models_cache_dir,
                auto_download=auto_download,
                enable_onnx=enable_onnx,
            )
            _SHARED_SPEAKER_EMBEDDERS[key] = inst
        return inst
