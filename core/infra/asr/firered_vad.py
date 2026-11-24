"""FireRedVAD ONNX (~2.2MB CPU · 무VRAM) + 4-State 히스테리시스 음성 구간 검출(VAD) 모듈.

`FireRedTeam/FireRedVAD` DFSMN ONNX 모델과 Kaldi 80-bin Log-Mel Filterbank +
CMVN 정규화, 그리고 4-State 상태머신(`Silence → Possible Speech → Speech → Possible Silence`)
후처리를 결합해 BGM·노래·효과음이 섞인 영상에서도 발화 경계 절단과 비음성 오탐을 최소화합니다.
"""
from __future__ import annotations

from enum import IntEnum
import json
import os
from pathlib import Path
import threading
from typing import Any, Optional

import numpy as np

from core.logger import get_logger

logger = get_logger("substream.asr.firered_vad")

_DEFAULT_SAMPLE_RATE = 16000
_FRAME_LENGTH_MS = 25.0
_FRAME_SHIFT_MS = 10.0
_FRAME_SHIFT_SAMPLES = int(_DEFAULT_SAMPLE_RATE * (_FRAME_SHIFT_MS / 1000.0))  # 160 samples (10ms)
_DEFAULT_FIRERED_REPO = "tardigrade-doc/FireRedVAD_onnx"
_LONG_AUDIO_BLOCK_SEC = 120.0
_LONG_AUDIO_CONTEXT_SEC = 2.0


class _VadState(IntEnum):
    SILENCE = 0
    POSSIBLE_SPEECH = 1
    SPEECH = 2
    POSSIBLE_SILENCE = 3


class FireRedVadPostprocessor:
    """이동평균 확률 평활화와 4-State 히스테리시스 상태머신으로 프레임 확률을 구간으로 변환합니다."""

    def __init__(
        self,
        *,
        smooth_window_size: int = 5,
        speech_threshold: float = 0.40,
        min_speech_frames: int = 14,
        min_silence_frames: int = 25,
        speech_pad_frames: int = 15,
    ) -> None:
        self.smooth_window_size = max(1, int(smooth_window_size))
        self.speech_threshold = float(speech_threshold)
        self.min_speech_frames = max(1, int(min_speech_frames))
        self.min_silence_frames = max(1, int(min_silence_frames))
        self.speech_pad_frames = max(0, int(speech_pad_frames))

    def smooth_probabilities(self, probs: np.ndarray) -> np.ndarray:
        """이동평균 슬라이딩 윈도우로 프레임 확률 지터(순간 클릭음 스파이크)를 완화합니다."""
        arr = np.asarray(probs, dtype=np.float32).reshape(-1)
        w = self.smooth_window_size
        if w <= 1 or len(arr) == 0:
            return arr
        # 10ms 프레임 단위 캐주얼/대칭 이동평균 (선두 구간은 누적 평균)
        csum = np.concatenate(([0.0], np.cumsum(arr, dtype=np.float64)))
        idx = np.arange(len(arr))
        starts = np.maximum(0, idx - w + 1)
        counts = (idx - starts + 1).astype(np.float64)
        smoothed = (csum[idx + 1] - csum[starts]) / counts
        return smoothed.astype(np.float32)

    def probs_to_speech_timestamps(
        self,
        probs: np.ndarray,
        *,
        total_samples: int,
        sample_rate: int = _DEFAULT_SAMPLE_RATE,
    ) -> list[dict[str, int]]:
        """프레임별 음성 확률 시퀀스를 16kHz 샘플 오프셋 `[{'start': int, 'end': int}]` 목록으로 변환합니다."""
        if probs is None or len(probs) == 0 or total_samples <= 0 or sample_rate <= 0:
            return []

        hop_samples = max(1, int(round(sample_rate * (_FRAME_SHIFT_MS / 1000.0))))
        smoothed = self.smooth_probabilities(probs)
        thresh = self.speech_threshold
        min_sp = self.min_speech_frames
        min_sil = self.min_silence_frames

        state = _VadState.SILENCE
        speech_start_frame = 0
        pending_start_frame = 0
        speech_run = 0
        silence_run = 0
        last_speech_frame = 0

        raw_frame_spans: list[tuple[int, int]] = []
        n_frames = len(smoothed)

        for frame_idx in range(n_frames):
            is_speech = float(smoothed[frame_idx]) >= thresh
            if state == _VadState.SILENCE:
                if is_speech:
                    pending_start_frame = frame_idx
                    speech_run = 1
                    if speech_run >= min_sp:
                        speech_start_frame = pending_start_frame
                        last_speech_frame = frame_idx
                        state = _VadState.SPEECH
                    else:
                        state = _VadState.POSSIBLE_SPEECH
            elif state == _VadState.POSSIBLE_SPEECH:
                if is_speech:
                    speech_run += 1
                    if speech_run >= min_sp:
                        speech_start_frame = pending_start_frame
                        last_speech_frame = frame_idx
                        state = _VadState.SPEECH
                else:
                    speech_run = 0
                    state = _VadState.SILENCE
            elif state == _VadState.SPEECH:
                if is_speech:
                    last_speech_frame = frame_idx
                else:
                    silence_run = 1
                    if silence_run >= min_sil:
                        raw_frame_spans.append((speech_start_frame, last_speech_frame + 1))
                        state = _VadState.SILENCE
                    else:
                        state = _VadState.POSSIBLE_SILENCE
            elif state == _VadState.POSSIBLE_SILENCE:
                if is_speech:
                    last_speech_frame = frame_idx
                    silence_run = 0
                    state = _VadState.SPEECH
                else:
                    silence_run += 1
                    if silence_run >= min_sil:
                        raw_frame_spans.append((speech_start_frame, last_speech_frame + 1))
                        silence_run = 0
                        state = _VadState.SILENCE

        if state in (_VadState.SPEECH, _VadState.POSSIBLE_SILENCE):
            raw_frame_spans.append((speech_start_frame, last_speech_frame + 1))
        elif state == _VadState.POSSIBLE_SPEECH and speech_run >= max(1, min_sp // 2):
            # 청크 끝부분에 걸쳐 잘린 짧은 개시 발화 유실 방지
            raw_frame_spans.append((pending_start_frame, n_frames))

        if not raw_frame_spans:
            return []

        pad_samples = self.speech_pad_frames * hop_samples
        sample_spans: list[dict[str, int]] = []
        for f_st, f_ed in raw_frame_spans:
            st = max(0, f_st * hop_samples - pad_samples)
            ed = min(total_samples, f_ed * hop_samples + pad_samples)
            if ed <= st:
                continue
            if sample_spans and st <= sample_spans[-1]["end"]:
                sample_spans[-1]["end"] = max(sample_spans[-1]["end"], ed)
            else:
                sample_spans.append({"start": int(st), "end": int(ed)})
        return sample_spans


def _resample_if_needed(audio_arr: np.ndarray, orig_sr: int, target_sr: int = _DEFAULT_SAMPLE_RATE) -> np.ndarray:
    if orig_sr == target_sr or len(audio_arr) == 0:
        return audio_arr
    new_len = max(1, int(round(len(audio_arr) * float(target_sr) / float(orig_sr))))
    xp = np.linspace(0.0, 1.0, num=len(audio_arr), endpoint=False)
    x = np.linspace(0.0, 1.0, num=new_len, endpoint=False)
    return np.interp(x, xp, audio_arr).astype(np.float32)


class FireRedVadOnnxDetector:
    """FireRedVAD DFSMN ONNX 모델 싱글톤 로더 및 추론기."""

    def __init__(
        self,
        *,
        model_repo: str = _DEFAULT_FIRERED_REPO,
        models_cache_dir: Optional[Path] = None,
        default_threshold: float = 0.40,
        smooth_window_size: int = 5,
    ) -> None:
        self.model_repo = (model_repo or _DEFAULT_FIRERED_REPO).strip()
        self.models_cache_dir = models_cache_dir
        self.default_threshold = float(default_threshold)
        self.smooth_window_size = max(1, int(smooth_window_size))
        self._lock = threading.RLock()
        self._sess: Any = None
        self._input_name: str = "input"
        self._output_name: str = "output"
        self._means: Optional[np.ndarray] = None
        self._inv_std: Optional[np.ndarray] = None
        self._load_failed: bool = False

    def _download_asset(self, filename: str) -> Path:
        from huggingface_hub import hf_hub_download

        # 이미 기본 HF 허브 캐시나 models_cache_dir에 있으면 재다운로드 없이 즉시 재사용
        for cache_arg in (
            str(self.models_cache_dir) if self.models_cache_dir is not None else None,
            None,
        ):
            try:
                kw: dict[str, Any] = {
                    "repo_id": self.model_repo,
                    "filename": filename,
                    "local_files_only": True,
                }
                if cache_arg is not None:
                    kw["cache_dir"] = cache_arg
                hit = Path(hf_hub_download(**kw))
                if hit.exists():
                    return hit
            except Exception:
                pass

        kwargs: dict[str, Any] = {
            "repo_id": self.model_repo,
            "filename": filename,
        }
        if self.models_cache_dir is not None:
            kwargs["cache_dir"] = str(self.models_cache_dir)
        return Path(hf_hub_download(**kwargs))

    def _ensure_loaded(self) -> bool:
        with self._lock:
            if self._sess is not None and self._means is not None and self._inv_std is not None:
                return True
            if self._load_failed:
                return False

            try:
                import onnxruntime as rt

                onnx_path = self._download_asset("model.onnx")
                cmvn_path = self._download_asset("cmvn.json")
                cmvn_data = json.loads(cmvn_path.read_text(encoding="utf-8"))
                means_raw = cmvn_data.get("means")
                inv_raw = cmvn_data.get("inverse_std_variances") or cmvn_data.get("inv_stddevs")
                if not means_raw or not inv_raw:
                    raise ValueError(f"FireRedVAD CMVN 통계 누락: {cmvn_path}")
                self._means = np.asarray(means_raw, dtype=np.float32)
                self._inv_std = np.asarray(inv_raw, dtype=np.float32)

                sess_opts = rt.SessionOptions()
                cpu_cnt = max(1, min(4, (os.cpu_count() or 4) // 2))
                sess_opts.intra_op_num_threads = cpu_cnt
                sess_opts.inter_op_num_threads = 1
                self._sess = rt.InferenceSession(
                    str(onnx_path),
                    sess_options=sess_opts,
                    providers=["CPUExecutionProvider"],
                )
                self._input_name = self._sess.get_inputs()[0].name
                self._output_name = self._sess.get_outputs()[0].name
                logger.info(
                    "FireRedVAD ONNX 로드 완료(무VRAM CPU): repo=%s, cmvn_dim=%d",
                    self.model_repo,
                    len(self._means),
                )
                return True
            except Exception as exc:
                self._load_failed = True
                logger.warning("FireRedVAD ONNX 초기화 실패 (Silero VAD 폴백 사용): %s", exc)
                return False

    def extract_fbank(self, mono_16k: np.ndarray) -> np.ndarray:
        """16kHz 모노 float32 파형에서 Kaldi 호환 80-bin Log-Mel Filterbank 특징을 추출합니다."""
        import torch
        import torchaudio.compliance.kaldi as kaldi

        # FireRedVAD CMVN 통계는 int16 PCM 스케일(±32768) 기준 fbank로 산출됨
        scaled = np.asarray(mono_16k, dtype=np.float32) * 32768.0
        sig_tensor = torch.from_numpy(scaled).unsqueeze(0)
        fb = kaldi.fbank(
            sig_tensor,
            num_mel_bins=80,
            frame_length=_FRAME_LENGTH_MS,
            frame_shift=_FRAME_SHIFT_MS,
            dither=0.0,
            window_type="hamming",
            snip_edges=True,
            sample_frequency=float(_DEFAULT_SAMPLE_RATE),
        )
        return fb.numpy().astype(np.float32, copy=False)

    def predict_frame_probs(self, mono_16k: np.ndarray) -> np.ndarray:
        """16kHz 모노 파형에 대한 10ms 프레임별 발화 확률 `[0, 1]` 벡터를 계산합니다."""
        if not self._ensure_loaded():
            raise RuntimeError("FireRedVAD ONNX 모델을 로드할 수 없습니다.")
        if mono_16k is None or len(mono_16k) < int(0.03 * _DEFAULT_SAMPLE_RATE):
            return np.zeros(0, dtype=np.float32)

        feat = self.extract_fbank(mono_16k)
        if len(feat) == 0 or self._means is None or self._inv_std is None:
            return np.zeros(0, dtype=np.float32)

        norm = (feat - self._means) * self._inv_std
        total_frames = len(norm)
        block_frames = int(_LONG_AUDIO_BLOCK_SEC * 100)
        ctx_frames = int(_LONG_AUDIO_CONTEXT_SEC * 100)

        # 장시간 오디오(>120s)는 2초 좌측 컨텍스트를 유지한 블록 단위로 추론해 메모리·캐시 드리프트 방지
        if total_frames <= block_frames:
            out = self._sess.run([self._output_name], {self._input_name: norm[None, :, :]})[0]
            return np.asarray(out[0, :, 0], dtype=np.float32)

        probs_chunks: list[np.ndarray] = []
        pos = 0
        while pos < total_frames:
            ctx_start = max(0, pos - ctx_frames)
            end = min(total_frames, pos + block_frames)
            sub_in = norm[ctx_start:end][None, :, :]
            sub_out = self._sess.run([self._output_name], {self._input_name: sub_in})[0][0, :, 0]
            trim_left = pos - ctx_start
            probs_chunks.append(np.asarray(sub_out[trim_left:], dtype=np.float32))
            pos = end
        return np.concatenate(probs_chunks) if probs_chunks else np.zeros(0, dtype=np.float32)

    def get_speech_timestamps(
        self,
        audio_arr: np.ndarray,
        *,
        sampling_rate: int = _DEFAULT_SAMPLE_RATE,
        threshold: Optional[float] = None,
        min_speech_duration_ms: int = 140,
        min_silence_duration_ms: int = 250,
        speech_pad_ms: int = 150,
        smooth_window_size: Optional[int] = None,
    ) -> list[dict[str, int]]:
        """Silero VAD와 동일한 형식의 `[{'start': int, 'end': int}]` 발화 샘플 구간을 반환합니다."""
        mono = np.asarray(audio_arr, dtype=np.float32)
        if mono.ndim > 1:
            mono = mono.mean(axis=-1).astype(np.float32)
        orig_len = len(mono)
        if orig_len == 0 or sampling_rate <= 0:
            return []

        mono_16k = _resample_if_needed(mono, sampling_rate, _DEFAULT_SAMPLE_RATE)
        probs = self.predict_frame_probs(mono_16k)
        if len(probs) == 0:
            return []

        eff_thresh = float(self.default_threshold if threshold is None else threshold)
        min_speech_frames = max(1, int(round(max(10, int(min_speech_duration_ms)) / _FRAME_SHIFT_MS)))
        min_silence_frames = max(1, int(round(max(10, int(min_silence_duration_ms)) / _FRAME_SHIFT_MS)))
        speech_pad_frames = max(0, int(round(max(0, int(speech_pad_ms)) / _FRAME_SHIFT_MS)))
        eff_smooth = self.smooth_window_size if smooth_window_size is None else max(1, int(smooth_window_size))

        post = FireRedVadPostprocessor(
            smooth_window_size=eff_smooth,
            speech_threshold=eff_thresh,
            min_speech_frames=min_speech_frames,
            min_silence_frames=min_silence_frames,
            speech_pad_frames=speech_pad_frames,
        )
        spans_16k = post.probs_to_speech_timestamps(
            probs,
            total_samples=len(mono_16k),
            sample_rate=_DEFAULT_SAMPLE_RATE,
        )
        if sampling_rate == _DEFAULT_SAMPLE_RATE:
            return spans_16k

        scale = float(sampling_rate) / float(_DEFAULT_SAMPLE_RATE)
        return [
            {
                "start": max(0, int(round(sp["start"] * scale))),
                "end": min(orig_len, int(round(sp["end"] * scale))),
            }
            for sp in spans_16k
        ]

    def unload(self) -> None:
        with self._lock:
            self._sess = None
            self._means = None
            self._inv_std = None
            self._load_failed = False


_SHARED_LOCK = threading.Lock()
_SHARED_DETECTOR: Optional[FireRedVadOnnxDetector] = None


def get_shared_firered_vad_detector() -> Optional[FireRedVadOnnxDetector]:
    """앱 공용 `FireRedVadOnnxDetector` 싱글톤을 반환합니다."""
    global _SHARED_DETECTOR
    with _SHARED_LOCK:
        if _SHARED_DETECTOR is not None:
            return _SHARED_DETECTOR
        try:
            from config import AppSettings

            settings = AppSettings()
            repo = str(getattr(settings, "firered_vad_model_repo", _DEFAULT_FIRERED_REPO) or _DEFAULT_FIRERED_REPO)
            thresh = float(getattr(settings, "firered_vad_threshold", 0.40) or 0.40)
            smooth = int(getattr(settings, "firered_vad_smooth_window", 5) or 5)
            cache_dir = settings.resolve_path(settings.models_cache_dir)
        except Exception:
            repo = _DEFAULT_FIRERED_REPO
            thresh = 0.40
            smooth = 5
            cache_dir = None

        _SHARED_DETECTOR = FireRedVadOnnxDetector(
            model_repo=repo,
            models_cache_dir=cache_dir,
            default_threshold=thresh,
            smooth_window_size=smooth,
        )
        return _SHARED_DETECTOR
