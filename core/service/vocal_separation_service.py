"""실시간 플레이어 배경음(BGM/SFX) 보존 더빙용 비동기 음원 분리 및 디스크 LRU 캐시 서비스."""

from __future__ import annotations

import hashlib
import inspect
import shutil
import subprocess
import threading
import time
import wave
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, Union

import numpy as np

from core.domain.models import VocalSeparationResult
from core.infra.media.vocal_separator import VocalSeparationCancelled, VocalSeparatorRegistry
from core.logger import get_logger
from core.runtime_env import urgent_vocal_sep_activity

logger = get_logger("substream.service.vocal_separation")


def merge_active_speech_intervals(
    intervals: Sequence[tuple[float, float]],
    *,
    total_dur: float,
    pad_sec: float = 0.35,
    merge_gap_sec: float = 1.20,
    min_island_sec: float = 0.70,
) -> list[tuple[float, float]]:
    """발화 구간에 앞뒤 여유를 붙이고 인접 구간을 병합해 희소 보컬 분리용 구간 목록을 만듭니다."""
    if total_dur <= 0.0 or not intervals:
        return []
    padded: list[tuple[float, float]] = []
    for raw_s, raw_e in intervals:
        s = max(0.0, float(raw_s) - pad_sec)
        e = min(float(total_dur), float(raw_e) + pad_sec)
        if e - s < 0.05:
            continue
        if e - s < min_island_sec:
            extra = (min_island_sec - (e - s)) * 0.5
            s = max(0.0, s - extra)
            e = min(float(total_dur), e + extra)
        padded.append((s, e))
    if not padded:
        return []
    padded.sort(key=lambda iv: iv[0])
    merged: list[tuple[float, float]] = [padded[0]]
    for s, e in padded[1:]:
        prev_s, prev_e = merged[-1]
        if s - prev_e <= merge_gap_sec:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))
    return merged


@dataclass
class _SeparationJobState:
    stem_id: str
    status: str = "queued"  # queued | running | partial | completed | cancelled | failed
    backend_id: str = "auto"
    model_name: str = ""
    duration_sec: float = 0.0
    error: str = ""
    result: Optional[VocalSeparationResult] = None
    is_partial: bool = False
    revision: int = 0
    ready_start_sec: float = 0.0
    ready_end_sec: float = 0.0
    progress_pct: float = 0.0
    eta_sec: Optional[float] = None
    stage_label: str = ""
    partial_path: Optional[Path] = None
    live_playback_sec: Optional[float] = None
    live_playback_updated_at: float = 0.0
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False, compare=False)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        if self.status == "completed" and self.result and self.result.instrumental_path.is_file():
            inst_url: Optional[str] = f"/api/audio/separation/{self.stem_id}/instrumental"
            is_partial = False
            ready_start = 0.0
            ready_end = float(self.result.duration_sec or self.ready_end_sec or 0.0)
            pct = 100.0
            eta_val: Optional[float] = 0.0
        elif self.status == "partial" and self.partial_path and self.partial_path.is_file():
            inst_url = f"/api/audio/separation/{self.stem_id}/instrumental?stage=partial&rev={max(1, self.revision)}"
            is_partial = True
            ready_start = float(self.ready_start_sec or 0.0)
            ready_end = float(self.ready_end_sec or 0.0)
            pct = max(1.0, min(99.5, float(self.progress_pct or 0.0)))
            eta_val = round(float(self.eta_sec), 1) if self.eta_sec is not None else None
        else:
            inst_url = None
            is_partial = False
            ready_start = 0.0
            ready_end = 0.0
            pct = max(0.0, min(99.5, float(self.progress_pct or 0.0))) if self.status in ("queued", "running") else 0.0
            eta_val = round(float(self.eta_sec), 1) if (self.eta_sec is not None and self.status == "running") else None

        voc_url = (
            f"/api/audio/separation/{self.stem_id}/vocals"
            if self.status == "completed" and self.result and self.result.vocals_path and self.result.vocals_path.is_file()
            else None
        )
        return {
            "stem_id": self.stem_id,
            "status": self.status,
            "backend_id": self.result.backend_id if self.result else self.backend_id,
            "model_name": self.result.model_name if self.result else self.model_name,
            "duration_sec": round(self.result.duration_sec if self.result else self.duration_sec, 3),
            "cached": bool(self.result.cached) if self.result else False,
            "is_partial": is_partial,
            "revision": self.revision,
            "ready_start_sec": round(ready_start, 3),
            "ready_end_sec": round(ready_end, 3),
            "progress_pct": round(pct, 1),
            "eta_sec": eta_val,
            "stage_label": self.stage_label,
            "instrumental_url": inst_url,
            "vocals_url": voc_url,
            "error": self.error,
        }


class VocalSeparationService:
    """영상 오디오에서 보컬을 제거한 BGM 스템을 비동기 생성·캐싱·서빙하는 서비스."""

    def __init__(
        self,
        registry: VocalSeparatorRegistry,
        cache_dir: Path,
        *,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
        max_cache_bytes: int = 512 * 1024 * 1024,
        progressive_min_duration_sec: float = 24.0,
        progressive_preview_sec: float = 14.0,
    ) -> None:
        self._registry = registry
        self._cache_dir = Path(cache_dir)
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._ffmpeg_bin = ffmpeg_bin or "ffmpeg"
        self._ffprobe_bin = ffprobe_bin or "ffprobe"
        self._max_cache_bytes = max(32 * 1024 * 1024, int(max_cache_bytes))
        self._progressive_min_duration_sec = max(0.0, float(progressive_min_duration_sec))
        self._progressive_preview_sec = max(1.0, float(progressive_preview_sec))
        self._lock = threading.RLock()
        self._jobs: dict[str, _SeparationJobState] = {}
        self._last_activity_at: float = time.monotonic()

    @property
    def registry(self) -> VocalSeparatorRegistry:
        return self._registry

    def has_active_jobs(self) -> bool:
        """현재 실행 또는 대기 중인 보컬 분리 작업이 있는지 반환합니다."""
        with self._lock:
            return any(j.status in ("queued", "running", "partial") for j in self._jobs.values())

    def last_activity_monotonic(self) -> float:
        """마지막으로 보컬 분리 작업이 수행·완료된 단조 시각(monotonic)을 반환합니다."""
        with self._lock:
            return float(self._last_activity_at)

    def report_playback_position(self, stem_id: str, playback_sec: Optional[float]) -> None:
        """프론트엔드 폴링에서 전달된 실시간 재생 위치(초)를 반영해 우선순위 청크 조율을 돕습니다."""
        if playback_sec is None:
            return
        try:
            pos = max(0.0, float(playback_sec))
        except (TypeError, ValueError):
            return
        clean_id = (stem_id or "").strip()
        if not clean_id:
            return
        with self._lock:
            job = self._jobs.get(clean_id)
            if job is not None:
                job.live_playback_sec = pos
                job.live_playback_updated_at = time.monotonic()

    @staticmethod
    def _run_cancellable_ffmpeg(
        cmd: list[str],
        *,
        cancel_check: Optional[Callable[[], bool]] = None,
        error_msg: str = "FFmpeg 오디오 처리 실패",
    ) -> None:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        while True:
            rc = proc.poll()
            if rc is not None:
                stderr_txt = (proc.stderr.read() if proc.stderr is not None else "").strip()
                if proc.stderr is not None:
                    try:
                        proc.stderr.close()
                    except OSError:
                        pass
                if rc != 0:
                    raise RuntimeError(f"{error_msg}: {stderr_txt or rc}")
                return
            if cancel_check is not None and cancel_check():
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.0)
                    except Exception:
                        pass
                if proc.stderr is not None:
                    try:
                        proc.stderr.close()
                    except OSError:
                        pass
                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
            time.sleep(0.06)

    @staticmethod
    def build_stem_id(
        media_identity: str,
        *,
        backend: str = "auto",
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
    ) -> str:
        raw = f"v3|{media_identity.strip()}|{backend.strip().lower()}|{start_sec or 0:.2f}|{duration_sec or 0:.2f}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _find_cached_result(self, stem_id: str, backend_hint: str) -> Optional[VocalSeparationResult]:
        stem_dir = self._cache_dir / stem_id
        if not stem_dir.is_dir():
            return None
        inst_path = None
        voc_path = None
        for ext in (".m4a", ".wav", ".mp3", ".ogg"):
            cand_i = stem_dir / f"instrumental{ext}"
            if cand_i.is_file() and cand_i.stat().st_size > 128:
                inst_path = cand_i
                break
        for ext in (".m4a", ".wav", ".mp3", ".ogg"):
            cand_v = stem_dir / f"vocals{ext}"
            if cand_v.is_file() and cand_v.stat().st_size > 128:
                voc_path = cand_v
                break
        if inst_path is None:
            return None
        try:
            inst_path.touch()
        except OSError:
            pass
        return VocalSeparationResult(
            stem_id=stem_id,
            vocals_path=voc_path,
            instrumental_path=inst_path,
            backend_id=backend_hint,
            model_name="cached",
            duration_sec=0.0,
            cached=True,
        )

    def _probe_duration(self, media_source: Union[Path, str]) -> float:
        """WAV 헤더 또는 ffprobe로 전체 재생 길이(초)를 빠르게 조회합니다."""
        src_str = str(media_source)
        if not src_str.startswith(("http://", "https://")):
            src_path = Path(src_str)
            if src_path.suffix.lower() == ".wav" and src_path.is_file():
                try:
                    import wave

                    with wave.open(str(src_path), "rb") as wf:
                        rate = wf.getframerate()
                        frames = wf.getnframes()
                        if rate > 0 and frames > 0:
                            return float(frames) / float(rate)
                except Exception:
                    pass
        ffprobe_exec = shutil.which(self._ffprobe_bin) or self._ffprobe_bin
        try:
            proc = subprocess.run(
                [
                    ffprobe_exec,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    src_str,
                ],
                capture_output=True,
                text=True,
                timeout=6.0,
                check=False,
            )
            if proc.returncode == 0:
                val = float((proc.stdout or "").strip() or 0.0)
                if val > 0:
                    return val
        except Exception:
            pass
        return 0.0

    def _extract_stereo_source(
        self,
        media_source: Union[Path, str],
        out_wav: Path,
        *,
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Path:
        ffmpeg_exec = shutil.which(self._ffmpeg_bin) or self._ffmpeg_bin
        cmd = [ffmpeg_exec, "-y", "-hide_banner", "-loglevel", "error"]
        if start_sec is not None and float(start_sec) > 0:
            cmd.extend(["-ss", f"{float(start_sec):.3f}"])
        cmd.extend(["-i", str(media_source)])
        if duration_sec is not None and float(duration_sec) > 0:
            cmd.extend(["-t", f"{float(duration_sec):.3f}"])
        cmd.extend(["-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(out_wav)])
        self._run_cancellable_ffmpeg(
            cmd,
            cancel_check=cancel_check,
            error_msg="분리용 스테레오 오디오 추출 실패",
        )
        if not out_wav.is_file():
            raise RuntimeError("분리용 스테레오 오디오 추출 실패: 출력 파일 없음")
        return out_wav

    def _decode_audio_stereo_f32(
        self,
        audio_path: Path,
        *,
        target_sr: int = 44100,
    ) -> tuple[np.ndarray, int]:
        """오디오 파일(.wav 직접 또는 ffmpeg 디코딩)을 float32 스테레오 배열(N, 2)로 읽습니다."""
        if audio_path.suffix.lower() == ".wav":
            try:
                with wave.open(str(audio_path), "rb") as wf:
                    ch = wf.getnchannels()
                    sw = wf.getsampwidth()
                    sr = wf.getframerate()
                    if sw == 2 and sr > 0 and wf.getnframes() > 0:
                        raw = wf.readframes(wf.getnframes())
                        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                        if ch == 1:
                            stereo = np.stack([arr, arr], axis=1)
                        else:
                            stereo = arr.reshape(-1, ch)[:, :2]
                        if sr == target_sr or ch >= 1:
                            return stereo, sr
            except Exception:
                pass
        ffmpeg_exec = shutil.which(self._ffmpeg_bin) or self._ffmpeg_bin
        cmd = [
            ffmpeg_exec, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(audio_path), "-f", "s16le", "-ac", "2", "-ar", str(target_sr), "-",
        ]
        proc = subprocess.run(cmd, capture_output=True, check=False)
        if proc.returncode != 0 or not proc.stdout:
            raise RuntimeError(f"분리 오디오 디코딩 실패: {audio_path}")
        arr = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
        return arr.reshape(-1, 2), target_sr

    @staticmethod
    def _write_stereo_wav_s16(out_wav: Path, stereo_f32: np.ndarray, sample_rate: int) -> Path:
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        pcm = (np.clip(stereo_f32, -1.0, 1.0) * 32767.0).astype(np.int16)
        with wave.open(str(out_wav), "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(int(sample_rate))
            wf.writeframes(pcm.tobytes())
        return out_wav

    @staticmethod
    def _peek_wav_duration_sec(audio_path: Path) -> Optional[float]:
        if audio_path.suffix.lower() != ".wav":
            return None
        try:
            with wave.open(str(audio_path), "rb") as wf:
                sr = int(wf.getframerate() or 0)
                frames = int(wf.getnframes() or 0)
                if sr > 0 and frames > 0:
                    return float(frames) / float(sr)
        except Exception:
            pass
        return None

    @staticmethod
    def _downsample_stereo_to_16k_mono(stereo_f32: np.ndarray, sr: int) -> np.ndarray:
        if stereo_f32.size == 0 or sr <= 0:
            return np.zeros(0, dtype=np.float32)
        mono = stereo_f32.mean(axis=1, dtype=np.float32)
        if sr == 16000:
            return mono
        out_len = max(1, int(round(len(mono) * 16000.0 / float(sr))))
        idx = np.linspace(0, len(mono) - 1, out_len, dtype=np.int64)
        return mono[idx]

    def _detect_chunk_sparse_intervals(
        self,
        stereo_f32: np.ndarray,
        sr: int,
        *,
        chunk_dur: float,
        seg_offset_sec: float,
        explicit_intervals: Optional[Sequence[tuple[float, float]]] = None,
        max_coverage_ratio: float = 0.78,
    ) -> tuple[str, list[tuple[float, float]]]:
        if explicit_intervals is not None:
            local_raw = [
                (max(0.0, float(s) - seg_offset_sec), min(chunk_dur, float(e) - seg_offset_sec))
                for s, e in explicit_intervals
                if float(e) > seg_offset_sec and float(s) < seg_offset_sec + chunk_dur
            ]
            merged = merge_active_speech_intervals(local_raw, total_dur=chunk_dur)
            if not merged:
                return ("no_speech", [])
            if chunk_dur < 8.0:
                return ("full_required", [])
        else:
            if chunk_dur < 8.0:
                return ("full_required", [])
            from core.infra.asr.speech_profile import detect_speech_windows

            mono_16k = self._downsample_stereo_to_16k_mono(stereo_f32, sr)
            wins = detect_speech_windows(
                mono_16k,
                sample_rate=16000,
                max_chunk_sec=30.0,
                pad_sec=0.05,
                merge_gap_sec=0.25,
            )
            local_raw = [(float(w.start_sec), float(w.end_sec)) for w in wins]
            merged = merge_active_speech_intervals(local_raw, total_dur=chunk_dur)
            if not merged:
                return ("full_required", [])
        covered = sum(e - s for s, e in merged)
        if covered <= 0.0:
            return ("no_speech", [])
        if (covered / max(0.1, chunk_dur)) > float(max_coverage_ratio):
            return ("full_required", [])
        return ("sparse", merged)

    def _separate_with_sparse_gating(
        self,
        inp_path: Path,
        out_dir: Path,
        *,
        sub_stem_id: str,
        seg_offset_sec: float,
        explicit_intervals: Optional[Sequence[tuple[float, float]]],
        invoke_adapter: Callable[..., VocalSeparationResult],
        backend_id: str,
    ) -> VocalSeparationResult:
        """활성 발화 구간만 묶어 AI 보컬 분리를 수행하고 비발화 구간은 원본 반주를 무손실 유지합니다."""
        if backend_id == "ffmpeg_center_cancel":
            return invoke_adapter(inp_path, out_dir, sub_stem_id)
        try:
            sparse_mode: Optional[str] = None
            sparse_ivs: list[tuple[float, float]] = []
            stereo: Optional[np.ndarray] = None
            sr = 44100
            chunk_dur = 0.0
            if explicit_intervals is not None:
                peek_dur = self._peek_wav_duration_sec(inp_path)
                if peek_dur is not None and peek_dur > 0:
                    chunk_dur = float(peek_dur)
                    sparse_mode, sparse_ivs = self._detect_chunk_sparse_intervals(
                        np.empty((0, 2), dtype=np.float32),
                        44100,
                        chunk_dur=chunk_dur,
                        seg_offset_sec=seg_offset_sec,
                        explicit_intervals=explicit_intervals,
                    )
                    if sparse_mode == "full_required":
                        return invoke_adapter(inp_path, out_dir, sub_stem_id)
            if sparse_mode is None or sparse_mode in {"no_speech", "sparse"}:
                stereo, sr = self._decode_audio_stereo_f32(inp_path, target_sr=44100)
                total_frames = len(stereo)
                chunk_dur = float(total_frames) / float(max(1, sr))
                if sparse_mode is None:
                    sparse_mode, sparse_ivs = self._detect_chunk_sparse_intervals(
                        stereo,
                        sr,
                        chunk_dur=chunk_dur,
                        seg_offset_sec=seg_offset_sec,
                        explicit_intervals=explicit_intervals,
                    )
        except Exception as pre_exc:
            logger.debug("희소 보컬 분리 사전 감지 생략(전체 분리 진행): %s", pre_exc)
            return invoke_adapter(inp_path, out_dir, sub_stem_id)
        if sparse_mode == "no_speech" and stereo is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            final_wav = out_dir / "instrumental.wav"
            self._write_stereo_wav_s16(final_wav, stereo, sr)
            logger.info("무발화 구간(%s): 발화 없음으로 AI 보컬 분리 생략 · 원음 무손실 통과", sub_stem_id)
            return VocalSeparationResult(
                stem_id=sub_stem_id,
                instrumental_path=final_wav,
                vocals_path=None,
                backend_id=backend_id,
                model_name="passthrough_no_speech",
                duration_sec=round(chunk_dur, 3),
                cached=False,
            )
        if sparse_mode != "sparse" or not sparse_ivs or stereo is None:
            return invoke_adapter(inp_path, out_dir, sub_stem_id)
        total_frames = len(stereo)

        cushion_frames = int(round(0.25 * sr))
        fade_frames = max(1, int(round(0.045 * sr)))
        packed_parts: list[np.ndarray] = []
        placements: list[tuple[int, int, int]] = []  # (orig_start, orig_end, packed_start)
        packed_cursor = 0
        cushion = np.zeros((cushion_frames, 2), dtype=np.float32)

        for iv_s, iv_e in sparse_ivs:
            s_idx = max(0, int(round(iv_s * sr)))
            e_idx = min(total_frames, int(round(iv_e * sr)))
            if e_idx - s_idx < fade_frames * 2 + 16:
                continue
            seg_arr = stereo[s_idx:e_idx]
            placements.append((s_idx, e_idx, packed_cursor))
            packed_parts.append(seg_arr)
            packed_parts.append(cushion)
            packed_cursor += len(seg_arr) + cushion_frames

        if not placements:
            return invoke_adapter(inp_path, out_dir, sub_stem_id)

        sparse_ratio = sum(e - s for s, e, _ in placements) / float(max(1, total_frames))
        packed_wav = out_dir / "_sparse_packed.wav"
        packed_out_dir = out_dir / "_sparse_sep"
        try:
            self._write_stereo_wav_s16(packed_wav, np.concatenate(packed_parts, axis=0), sr)
            sep_res = invoke_adapter(packed_wav, packed_out_dir, f"{sub_stem_id}_sp", prefer_wav=True)
            sep_stereo, _ = self._decode_audio_stereo_f32(sep_res.instrumental_path, target_sr=sr)
            reconstructed = np.array(stereo, dtype=np.float32, copy=True)
            sep_len = len(sep_stereo)

            for s_idx, e_idx, p_start in placements:
                span = e_idx - s_idx
                p_end = p_start + span
                if p_end > sep_len:
                    avail = max(0, sep_len - p_start)
                    if avail <= fade_frames * 2:
                        continue
                    span = avail
                    e_idx = s_idx + avail
                sep_slice = sep_stereo[p_start : p_start + span]
                orig_slice = reconstructed[s_idx:e_idx]
                f_len = min(fade_frames, span // 3)
                if f_len > 1:
                    t_ramp = np.linspace(0.0, np.pi, f_len, dtype=np.float32)
                    w_in = (0.5 * (1.0 - np.cos(t_ramp)))[:, None]
                    w_out = (0.5 * (1.0 + np.cos(t_ramp)))[:, None]
                    reconstructed[s_idx : s_idx + f_len] = orig_slice[:f_len] * (1.0 - w_in) + sep_slice[:f_len] * w_in
                    reconstructed[s_idx + f_len : e_idx - f_len] = sep_slice[f_len : span - f_len]
                    reconstructed[e_idx - f_len : e_idx] = sep_slice[span - f_len :] * w_out + orig_slice[span - f_len :] * (1.0 - w_out)
                else:
                    reconstructed[s_idx:e_idx] = sep_slice

            final_wav = out_dir / "instrumental.wav"
            self._write_stereo_wav_s16(final_wav, reconstructed, sr)
            logger.info(
                "희소 보컬 분리 완료(%s): 발화 비중 %.1f%% (%d개 섬 · GPU 추론 %.1f%% 절감)",
                sub_stem_id,
                sparse_ratio * 100.0,
                len(placements),
                (1.0 - sparse_ratio) * 100.0,
            )
            return VocalSeparationResult(
                stem_id=sub_stem_id,
                instrumental_path=final_wav,
                vocals_path=None,
                backend_id=sep_res.backend_id,
                model_name=sep_res.model_name,
                duration_sec=round(chunk_dur, 3),
                cached=False,
            )
        finally:
            shutil.rmtree(packed_out_dir, ignore_errors=True)
            try:
                packed_wav.unlink(missing_ok=True)
            except OSError:
                pass

    def _crossfade_wav_files(
        self,
        prev_wav: Path,
        next_wav: Path,
        out_wav: Path,
        *,
        overlap_sec: float = 0.35,
    ) -> Path:
        """인접 WAV 청크를 FFmpeg 서브프로세스 없이 NumPy PCM으로 즉시 크로스페이드 병합합니다."""
        prev_arr, sr1 = self._decode_audio_stereo_f32(prev_wav, target_sr=44100)
        next_arr, _ = self._decode_audio_stereo_f32(next_wav, target_sr=44100)
        ov_frames = min(
            len(prev_arr) // 2,
            len(next_arr) // 2,
            max(1, int(round(max(0.05, float(overlap_sec)) * max(1, sr1)))),
        )
        if ov_frames <= 1:
            merged = np.concatenate([prev_arr, next_arr], axis=0)
        else:
            fade_out = np.linspace(1.0, 0.0, ov_frames, dtype=np.float32)[:, None]
            fade_in = 1.0 - fade_out
            blended = prev_arr[-ov_frames:] * fade_out + next_arr[:ov_frames] * fade_in
            merged = np.concatenate([prev_arr[:-ov_frames], blended, next_arr[ov_frames:]], axis=0)
        return self._write_stereo_wav_s16(out_wav, merged, sr1)

    def _crossfade_audio_files(
        self,
        prev_audio: Path,
        next_audio: Path,
        out_audio: Path,
        *,
        overlap_sec: float = 0.5,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """인접 분리 청크를 오버랩 크로스페이드로 이음매 없이 이어 붙입니다."""
        ov = max(0.05, float(overlap_sec))
        out_audio.parent.mkdir(parents=True, exist_ok=True)
        if (
            prev_audio.suffix.lower() == ".wav"
            and next_audio.suffix.lower() == ".wav"
            and out_audio.suffix.lower() == ".wav"
        ):
            return self._crossfade_wav_files(prev_audio, next_audio, out_audio, overlap_sec=ov)
        ffmpeg_exec = shutil.which(self._ffmpeg_bin) or self._ffmpeg_bin
        cmd = [
            ffmpeg_exec,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(prev_audio),
            "-i",
            str(next_audio),
            "-filter_complex",
            f"[0:a][1:a]acrossfade=d={ov:.3f}:c1=tri:c2=tri",
            "-ac",
            "2",
            "-ar",
            "44100",
        ]
        if out_audio.suffix.lower() == ".wav":
            cmd.extend(["-c:a", "pcm_s16le", str(out_audio)])
        else:
            cmd.extend(["-c:a", "aac", "-b:a", "192k", str(out_audio)])
        self._run_cancellable_ffmpeg(
            cmd,
            cancel_check=cancel_check,
            error_msg="점진적 오디오 청크 병합 실패",
        )
        if not out_audio.is_file():
            raise RuntimeError("점진적 오디오 청크 병합 실패: 출력 파일 없음")
        return out_audio

    def _prune_cache_if_needed(self, keep_stem_id: str = "") -> None:
        try:
            entries: list[tuple[float, int, Path]] = []
            total = 0
            for child in self._cache_dir.iterdir():
                if not child.is_dir():
                    continue
                size = sum(f.stat().st_size for f in child.rglob("*") if f.is_file())
                mtime = child.stat().st_mtime
                entries.append((mtime, size, child))
                total += size
            if total <= self._max_cache_bytes:
                return
            entries.sort(key=lambda item: item[0])
            for _mtime, size, folder in entries:
                if total <= self._max_cache_bytes:
                    break
                if keep_stem_id and folder.name == keep_stem_id:
                    continue
                shutil.rmtree(folder, ignore_errors=True)
                total -= size
        except Exception as exc:
            logger.debug("음원 분리 캐시 정리 중 경고: %s", exc)

    def start_separation(
        self,
        media_source: Union[Path, str],
        *,
        media_identity: str = "",
        backend: str = "auto",
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
        initial_seek_sec: Optional[float] = None,
        run_async: bool = True,
        source_resolver: Optional[Callable[[], Union[Path, str]]] = None,
        speech_intervals: Optional[Sequence[tuple[float, float]]] = None,
        sparse_speech_only: bool = True,
        preempt_other_active: bool = False,
        live_status_fn: Optional[Callable[[], tuple[float, float]]] = None,
    ) -> dict[str, Any]:
        adapter = self._registry.get(backend)
        resolved_backend = adapter.backend_id
        identity = (media_identity or str(media_source)).strip()
        stem_id = self.build_stem_id(
            identity,
            backend=resolved_backend,
            start_sec=start_sec,
            duration_sec=duration_sec,
        )

        stale_partials_to_unlink: list[Path] = []
        with self._lock:
            if preempt_other_active:
                for other_id, other_job in list(self._jobs.items()):
                    if other_id == stem_id:
                        continue
                    if other_job.status in ("queued", "running", "partial"):
                        other_job.cancel_event.set()
                        other_job.status = "cancelled"
                        other_job.is_partial = False
                        if other_job.partial_path is not None:
                            stale_partials_to_unlink.append(other_job.partial_path)
                            other_job.partial_path = None
                        other_job.error = ""
                        other_job.updated_at = time.time()

            existing = self._jobs.get(stem_id)
            if existing is not None and existing.status in ("queued", "running", "partial", "completed"):
                if existing.status == "completed" and existing.result and existing.result.instrumental_path.is_file():
                    return existing.to_dict()
                if existing.status == "partial" and existing.partial_path and existing.partial_path.is_file():
                    return existing.to_dict()
                if existing.status in ("queued", "running"):
                    return existing.to_dict()

            cached = self._find_cached_result(stem_id, resolved_backend)
            if cached is not None:
                job = _SeparationJobState(
                    stem_id=stem_id,
                    status="completed",
                    backend_id=resolved_backend,
                    model_name=cached.model_name,
                    duration_sec=cached.duration_sec,
                    result=cached,
                    revision=1,
                    ready_start_sec=0.0,
                    ready_end_sec=cached.duration_sec,
                )
                self._jobs[stem_id] = job
                return job.to_dict()

            job = _SeparationJobState(
                stem_id=stem_id,
                status="queued",
                backend_id=resolved_backend,
                live_playback_sec=(max(0.0, float(initial_seek_sec)) if initial_seek_sec is not None else None),
            )
            self._jobs[stem_id] = job
        for stale_p in stale_partials_to_unlink:
            try:
                stale_p.unlink(missing_ok=True)
            except OSError:
                pass

        def _promote_final_result(raw_res: VocalSeparationResult, stem_dir: Path) -> VocalSeparationResult:
            src_inst = Path(raw_res.instrumental_path)
            dst_inst = stem_dir / f"instrumental{src_inst.suffix or '.m4a'}"
            if src_inst.resolve() != dst_inst.resolve():
                shutil.copyfile(src_inst, dst_inst)
            dst_voc = raw_res.vocals_path
            if raw_res.vocals_path is not None and Path(raw_res.vocals_path).is_file():
                src_voc = Path(raw_res.vocals_path)
                cand_voc = stem_dir / f"vocals{src_voc.suffix or '.m4a'}"
                if src_voc.resolve() != cand_voc.resolve():
                    shutil.copyfile(src_voc, cand_voc)
                dst_voc = cand_voc
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=dst_inst,
                vocals_path=dst_voc,
                backend_id=raw_res.backend_id,
                model_name=raw_res.model_name,
                duration_sec=raw_res.duration_sec,
                cached=False,
            )

        def _is_cancelled() -> bool:
            return job.cancel_event.is_set()

        supports_progress_cb = False
        supports_output_fmt = False
        try:
            sep_params = inspect.signature(adapter.separate).parameters
            supports_progress_cb = "progress_callback" in sep_params
            supports_output_fmt = "output_format" in sep_params
        except (TypeError, ValueError):
            supports_progress_cb = False
            supports_output_fmt = False

        def _worker() -> None:
            worker_t0 = time.monotonic()
            with self._lock:
                self._last_activity_at = worker_t0
                if _is_cancelled():
                    job.status = "cancelled"
                    job.is_partial = False
                    job.updated_at = time.time()
                    return
                job.status = "running"
                job.stage_label = "초기 준비 중"
                job.updated_at = time.time()

            def _run_adapter_with_progress(
                inp_path: Path,
                out_dir: Path,
                *,
                sub_stem_id: str,
                pct_start: float,
                pct_end: float,
                label: str,
                seg_offset_sec: float = 0.0,
                prefer_wav: bool = False,
            ) -> VocalSeparationResult:
                with self._lock:
                    job.stage_label = label
                    job.progress_pct = max(job.progress_pct, float(pct_start))
                    job.updated_at = time.time()

                def _on_prog(done_steps: int, total_steps: int) -> None:
                    frac = min(1.0, max(0.0, float(done_steps) / float(max(1, total_steps))))
                    g_pct = min(99.5, pct_start + max(0.0, pct_end - pct_start) * frac)
                    elapsed = max(0.1, time.monotonic() - worker_t0)
                    eta_val: Optional[float] = None
                    if done_steps >= 1 and g_pct >= 1.5:
                        eta_val = max(0.0, elapsed * (100.0 - g_pct) / max(1.0, g_pct))
                    with self._lock:
                        job.progress_pct = max(job.progress_pct, g_pct)
                        job.eta_sec = eta_val
                        job.stage_label = label
                        job.updated_at = time.time()

                def _invoke_one(
                    target_wav: Path,
                    target_dir: Path,
                    sid: str,
                    *,
                    prefer_wav: bool = prefer_wav,
                ) -> VocalSeparationResult:
                    extra_kw: dict[str, Any] = {}
                    if supports_progress_cb:
                        extra_kw["progress_callback"] = _on_prog
                    if prefer_wav and supports_output_fmt:
                        extra_kw["output_format"] = "WAV"
                    return adapter.separate(
                        target_wav,
                        target_dir,
                        stem_id=sid,
                        cancel_check=_is_cancelled,
                        **extra_kw,
                    )

                if sparse_speech_only and resolved_backend != "ffmpeg_center_cancel":
                    return self._separate_with_sparse_gating(
                        inp_path,
                        out_dir,
                        sub_stem_id=sub_stem_id,
                        seg_offset_sec=seg_offset_sec,
                        explicit_intervals=speech_intervals,
                        invoke_adapter=_invoke_one,
                        backend_id=resolved_backend,
                    )
                return _invoke_one(inp_path, out_dir, sub_stem_id, prefer_wav=prefer_wav)

            def _read_live_playback_and_sub_ahead(fallback_pos: float) -> tuple[float, Optional[float]]:
                pb_val = fallback_pos
                sub_ahead_val: Optional[float] = None
                with self._lock:
                    if job.live_playback_sec is not None:
                        pb_val = float(job.live_playback_sec)
                if live_status_fn is not None:
                    try:
                        live_pb, live_sub_ahead = live_status_fn()
                        if live_pb is not None and float(live_pb) >= 0.0:
                            pb_val = max(pb_val, float(live_pb)) if job.live_playback_sec is None else float(live_pb)
                        if live_sub_ahead is not None:
                            sub_ahead_val = float(live_sub_ahead)
                    except Exception:
                        pass
                return pb_val, sub_ahead_val

            stem_dir = self._cache_dir / stem_id
            stem_dir.mkdir(parents=True, exist_ok=True)
            src_wav = stem_dir / "_input_stereo.wav"
            preview_wav = stem_dir / "_input_preview.wav"
            preview_dir = stem_dir / "_preview"
            full_dir = stem_dir / "_full"
            partial_file: Optional[Path] = None
            old_partials: list[Path] = []
            preview_start = 0.0
            try:
                actual_src = source_resolver() if source_resolver is not None else media_source
                if _is_cancelled():
                    raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                src_str = str(actual_src)
                src_path = Path(actual_src) if not src_str.startswith(("http://", "https://")) else None
                total_dur = self._probe_duration(actual_src)
                with self._lock:
                    if total_dur > 0:
                        job.duration_sec = total_dur
                        job.updated_at = time.time()

                def _refresh_src_if_remote(force: bool = False) -> None:
                    nonlocal actual_src
                    if source_resolver is None:
                        return
                    if force or str(actual_src).startswith(("http://", "https://")):
                        try:
                            cand = source_resolver()
                            if cand:
                                actual_src = cand
                        except Exception:
                            pass

                def _extract_stereo_resilient(
                    out_wav: Path,
                    *,
                    start_sec: Optional[float] = None,
                    duration_sec: Optional[float] = None,
                ) -> Path:
                    _refresh_src_if_remote(force=False)
                    try:
                        return self._extract_stereo_source(
                            actual_src,
                            out_wav,
                            start_sec=start_sec,
                            duration_sec=duration_sec,
                            cancel_check=_is_cancelled,
                        )
                    except VocalSeparationCancelled:
                        raise
                    except Exception:
                        if source_resolver is None:
                            raise
                        _refresh_src_if_remote(force=True)
                        return self._extract_stereo_source(
                            actual_src,
                            out_wav,
                            start_sec=start_sec,
                            duration_sec=duration_sec,
                            cancel_check=_is_cancelled,
                        )

                def _yield_bgm_if_subtitles_need_gpu(
                    anchor_start: float,
                    *,
                    min_bgm_ahead: float,
                    target_sub_ahead: float,
                    max_wait_sec: float,
                    abort_if_relocate: bool = True,
                    wake_bgm_below: Optional[float] = None,
                ) -> tuple[float, Optional[float], float]:
                    cur_pb_val, sub_val = _read_live_playback_and_sub_ahead(anchor_start)
                    bgm_val = max(0.0, rolling_end - cur_pb_val) if rolling_end > anchor_start else 0.0
                    if not run_async or live_status_fn is None or sub_val is None or sub_val >= 900.0:
                        return cur_pb_val, sub_val, bgm_val
                    if bgm_val < min_bgm_ahead or sub_val >= target_sub_ahead:
                        return cur_pb_val, sub_val, bgm_val
                    floor_bgm = float(wake_bgm_below) if wake_bgm_below is not None else max(4.0, min_bgm_ahead - 4.0)
                    deadline_t = time.monotonic() + max(0.1, float(max_wait_sec))
                    while time.monotonic() < deadline_t:
                        if _is_cancelled():
                            raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                        cur_pb_val, sub_val = _read_live_playback_and_sub_ahead(anchor_start)
                        bgm_val = max(0.0, rolling_end - cur_pb_val) if rolling_end > anchor_start else 0.0
                        if sub_val is None or sub_val >= target_sub_ahead:
                            break
                        if min_bgm_ahead > 0.0 and bgm_val < floor_bgm:
                            break
                        if abort_if_relocate and total_dur > 0 and cur_pb_val < total_dur - 2.0 and (
                            cur_pb_val > rolling_end + 8.0 or cur_pb_val < anchor_start - 2.0
                        ):
                            break
                        time.sleep(0.12)
                    return cur_pb_val, sub_val, bgm_val

                rolling_anchor_start = 0.0
                rolling_end = 0.0

                # 장시간 영상 + 신경망 분리 백엔드(mel_band_roformer 등)는 1단계 선행 프리뷰(~18초)를 먼저 완료해 즉시 BGM 활성화
                should_progressive = (
                    start_sec is None
                    and duration_sec is None
                    and resolved_backend != "ffmpeg_center_cancel"
                    and self._progressive_min_duration_sec > 0
                    and total_dur > max(self._progressive_min_duration_sec, self._progressive_preview_sec * 1.25)
                )
                pct_cursor = 0.0
                if should_progressive:
                    try:
                        preview_start = max(0.0, float(initial_seek_sec or 0.0) - 2.0)
                        if preview_start + 8.0 > total_dur:
                            preview_start = max(0.0, total_dur - self._progressive_preview_sec)
                        preview_dur = min(self._progressive_preview_sec, max(1.0, total_dur - preview_start))
                        preview_span_pct = min(22.0, max(6.0, (preview_dur / max(1.0, total_dur)) * 100.0))
                        # 실시간 우선순위(음성인식->자막->더빙->보이스제거): 초기 자막 10초 안전 버퍼가 확보될 때까지 짧게 양보
                        _yield_bgm_if_subtitles_need_gpu(
                            preview_start,
                            min_bgm_ahead=0.0,
                            target_sub_ahead=10.0,
                            max_wait_sec=3.2,
                            abort_if_relocate=False,
                        )
                        _, p1_sub_ahead = _read_live_playback_and_sub_ahead(preview_start)
                        p1_urgent = bool(run_async and (p1_sub_ahead is None or p1_sub_ahead >= 10.0))
                        with (urgent_vocal_sep_activity() if p1_urgent else nullcontext()):
                            preview_in = _extract_stereo_resilient(
                                preview_wav,
                                start_sec=preview_start,
                                duration_sec=preview_dur,
                            )
                            if _is_cancelled():
                                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                            preview_res = _run_adapter_with_progress(
                                preview_in,
                                preview_dir,
                                sub_stem_id=f"{stem_id}_p1",
                                pct_start=0.0,
                                pct_end=preview_span_pct,
                                label="선행 구간 AI 분리 중",
                                seg_offset_sec=preview_start,
                                prefer_wav=True,
                            )
                        if _is_cancelled():
                            raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                        p_ext = preview_res.instrumental_path.suffix or ".m4a"
                        next_rev = max(1, job.revision + 1)
                        partial_file = stem_dir / f"instrumental_partial_r{next_rev}{p_ext}"
                        shutil.copyfile(preview_res.instrumental_path, partial_file)
                        pct_cursor = preview_span_pct
                        with self._lock:
                            if _is_cancelled():
                                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                            job.status = "partial"
                            job.is_partial = True
                            job.revision = next_rev
                            job.backend_id = preview_res.backend_id
                            job.model_name = preview_res.model_name
                            job.duration_sec = total_dur
                            job.ready_start_sec = preview_start
                            job.ready_end_sec = preview_start + float(preview_res.duration_sec or preview_dur)
                            job.progress_pct = max(job.progress_pct, pct_cursor)
                            job.stage_label = "선행 AI 반주 재생 중 · 후속 구간 확장"
                            job.partial_path = partial_file
                            job.updated_at = time.time()
                    except VocalSeparationCancelled:
                        raise
                    except Exception as p_exc:
                        logger.warning("1단계 선행 프리뷰 분리 생략(전체 분리 진행): %s", p_exc)
                    finally:
                        shutil.rmtree(preview_dir, ignore_errors=True)
                        try:
                            preview_wav.unlink(missing_ok=True)
                        except OSError:
                            pass

                # 장시간 영상에서는 선행 구간 이후도 40s -> 60s -> 90s... 연속 롤링 청크로 끝까지 끊김 없이 확장
                # 매 리비전마다 고유 파일명(instrumental_partial_r{rev})을 사용해 Windows 스트리밍 파일 잠금(WinError 32)을 원천 방지
                rolling_anchor_start = preview_start if partial_file is not None else 0.0
                rolling_end = float(job.ready_end_sec or 0.0) if partial_file is not None else 0.0
                rolling_enabled = (
                    partial_file is not None
                    and partial_file.is_file()
                    and total_dur > max(32.0, self._progressive_preview_sec * 1.6)
                )
                rolling_completed_full = False
                if rolling_enabled and rolling_end > rolling_anchor_start:
                    span_schedule = (40.0, 60.0, 90.0)
                    step_idx = 2
                    relocate_count = 0
                    rolling_failed = False
                    while rolling_end < total_dur - 0.5:
                        if _is_cancelled():
                            raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                        cur_pb, cur_sub_ahead = _read_live_playback_and_sub_ahead(rolling_anchor_start)
                        # 사용자가 처리 범위 밖(뒤쪽 2초 이상 또는 앞쪽 8초 이상)으로 크게 스킵하면 현재 위치부터 즉시 선행 분리
                        cursor_out_of_span = (
                            run_async
                            and relocate_count < 8
                            and cur_pb < total_dur - 2.0
                            and (cur_pb > rolling_end + 8.0 or cur_pb < rolling_anchor_start - 2.0)
                        )
                        if cursor_out_of_span:
                            relocate_count += 1
                            jump_start = max(0.0, cur_pb - 1.5)
                            jump_span = max(18.0, self._progressive_preview_sec * 1.4)
                            jump_end = min(total_dur, jump_start + jump_span)
                            if total_dur - jump_end < 10.0:
                                jump_end = total_dur
                            jump_dur = max(1.0, jump_end - jump_start)
                            jump_wav = stem_dir / f"_jump_{relocate_count}.wav"
                            jump_dir = stem_dir / f"_jump_{relocate_count}"
                            next_rev = job.revision + 1
                            jump_partial = stem_dir / f"instrumental_partial_r{next_rev}{partial_file.suffix or '.m4a'}"
                            try:
                                with urgent_vocal_sep_activity():
                                    jump_in = _extract_stereo_resilient(
                                        jump_wav,
                                        start_sec=jump_start,
                                        duration_sec=jump_dur,
                                    )
                                    if _is_cancelled():
                                        raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                                    jump_res = _run_adapter_with_progress(
                                        jump_in,
                                        jump_dir,
                                        sub_stem_id=f"{stem_id}_j{relocate_count}",
                                        pct_start=pct_cursor,
                                        pct_end=min(92.0, pct_cursor + 8.0),
                                        label=f"스킵 위치 {int(round(jump_start))}초 AI 반주 우선 분리 중",
                                        seg_offset_sec=jump_start,
                                        prefer_wav=True,
                                    )
                                if _is_cancelled():
                                    raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                                shutil.copyfile(jump_res.instrumental_path, jump_partial)
                                old_partials.append(partial_file)
                                partial_file = jump_partial
                                rolling_anchor_start = jump_start
                                rolling_end = jump_start + float(jump_res.duration_sec or jump_dur)
                                pct_cursor = min(92.0, pct_cursor + 8.0)
                                step_idx = 2
                                with self._lock:
                                    if _is_cancelled():
                                        raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                                    job.status = "partial"
                                    job.is_partial = True
                                    job.revision = next_rev
                                    job.ready_start_sec = rolling_anchor_start
                                    job.ready_end_sec = rolling_end
                                    job.progress_pct = max(job.progress_pct, pct_cursor)
                                    job.stage_label = f"스킵 위치 AI 반주 재생 중 · 후속 확장"
                                    job.partial_path = partial_file
                                    job.updated_at = time.time()
                                continue
                            except VocalSeparationCancelled:
                                raise
                            except Exception as j_exc:
                                logger.warning("스킵 위치 우선 BGM 분리 생략(순차 확장 유지): %s", j_exc)
                            finally:
                                shutil.rmtree(jump_dir, ignore_errors=True)
                                try:
                                    jump_wav.unlink(missing_ok=True)
                                except OSError:
                                    pass
                        # 1) 자막·번역 여유가 위험 구간(<10s)이고 BGM 안전 버퍼(>=14s)가 이미 있으면 GPU 양보 (보컬 제거는 끊기지 않음)
                        cur_pb, cur_sub_ahead, bgm_ahead = _yield_bgm_if_subtitles_need_gpu(
                            rolling_anchor_start,
                            min_bgm_ahead=14.0,
                            target_sub_ahead=10.0,
                            max_wait_sec=8.0,
                            abort_if_relocate=True,
                            wake_bgm_below=12.0,
                        )
                        if (
                            run_async
                            and cur_sub_ahead is not None
                            and cur_sub_ahead < 900.0
                            and cur_sub_ahead < 10.0
                            and bgm_ahead >= 14.0
                        ):
                            continue
                        # 2) 자막 여유가 충분치 않은데(<28s) BGM이 48s+ 앞서갔으면 폭주 방지(최대 버퍼 유지한 채 양보)
                        cur_pb, cur_sub_ahead, bgm_ahead = _yield_bgm_if_subtitles_need_gpu(
                            rolling_anchor_start,
                            min_bgm_ahead=48.0,
                            target_sub_ahead=28.0,
                            max_wait_sec=8.0,
                            abort_if_relocate=True,
                            wake_bgm_below=32.0,
                        )
                        if (
                            run_async
                            and cur_sub_ahead is not None
                            and cur_sub_ahead < 900.0
                            and cur_sub_ahead < 28.0
                            and bgm_ahead >= 48.0
                        ):
                            continue

                        chunk_span = span_schedule[min(step_idx - 2, len(span_schedule) - 1)]
                        is_urgent_bgm = bool(
                            run_async
                            and bgm_ahead < 28.0
                            and (cur_sub_ahead is None or cur_sub_ahead >= 10.0)
                        )
                        remaining_after = total_dur - rolling_end
                        if is_urgent_bgm and step_idx == 2 and remaining_after > 32.0:
                            # 직전 18초 프리뷰 소진 전 2차 청크를 빠르게 이어 붙이기 위해 초기 롤링 폭을 20초로 민첩하게 분할
                            chunk_span = min(chunk_span, 20.0)
                        elif (
                            run_async
                            and cur_sub_ahead is not None
                            and cur_sub_ahead < 18.0
                            and bgm_ahead >= 18.0
                        ):
                            # 자막·번역 여유가 아직 18초 미만이면 GPU 점유 시간을 줄이기 위해 보컬 청크를 24초 이하로 절제
                            chunk_span = min(chunk_span, 24.0)
                        # 남은 길이가 이번 청크 스팬 이하(또는 15초 이하)이면 마지막 꼬리 병합 단계로 넘겨 불필요한 2중 병합 방지
                        if remaining_after <= chunk_span + 12.0:
                            break
                        next_target_end = min(total_dur, rolling_end + chunk_span)
                        ov = 0.35
                        seg_start = max(0.0, rolling_end - ov)
                        seg_dur = max(1.0, next_target_end - seg_start)
                        chunk_pct_end = min(
                            94.0,
                            pct_cursor + max(3.0, ((next_target_end - rolling_end) / max(1.0, total_dur)) * 100.0),
                        )
                        chunk_wav = stem_dir / f"_chunk_{step_idx}.wav"
                        chunk_dir = stem_dir / f"_chunk_{step_idx}"
                        next_rev = job.revision + 1
                        merged_partial = stem_dir / f"instrumental_partial_r{next_rev}{partial_file.suffix or '.m4a'}"
                        try:
                            # 실시간 ASR/LLM과 GPU 스케줄링 경합을 줄이기 위한 짧은 양보 (긴급 BGM 구간 제외)
                            if not is_urgent_bgm:
                                time.sleep(0.08 if (cur_sub_ahead is not None and cur_sub_ahead < 18.0) else 0.04)
                            with (urgent_vocal_sep_activity() if is_urgent_bgm else nullcontext()):
                                chunk_in = _extract_stereo_resilient(
                                    chunk_wav,
                                    start_sec=seg_start,
                                    duration_sec=seg_dur,
                                )
                                if _is_cancelled():
                                    raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                                chunk_res = _run_adapter_with_progress(
                                    chunk_in,
                                    chunk_dir,
                                    sub_stem_id=f"{stem_id}_r{step_idx}",
                                    pct_start=pct_cursor,
                                    pct_end=chunk_pct_end,
                                    label=f"AI 반주 {int(round(next_target_end))}초 구간 확장 중",
                                    seg_offset_sec=seg_start,
                                    prefer_wav=True,
                                )
                            if _is_cancelled():
                                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                            self._crossfade_audio_files(
                                partial_file,
                                chunk_res.instrumental_path,
                                merged_partial,
                                overlap_sec=ov,
                                cancel_check=_is_cancelled,
                            )
                            prev_partial = partial_file
                            partial_file = merged_partial
                            old_partials.append(prev_partial)
                            rolling_end = next_target_end
                            pct_cursor = chunk_pct_end
                            with self._lock:
                                if _is_cancelled():
                                    raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                                job.status = "partial"
                                job.is_partial = True
                                job.revision = next_rev
                                job.ready_start_sec = rolling_anchor_start
                                job.ready_end_sec = rolling_end
                                job.progress_pct = max(job.progress_pct, pct_cursor)
                                job.partial_path = partial_file
                                job.updated_at = time.time()
                            # 직전 1개만 남기고 더 오래된 리비전 파일은 안전 정리(열려 있으면 무시)
                            while len(old_partials) > 1:
                                stale_f = old_partials.pop(0)
                                try:
                                    stale_f.unlink(missing_ok=True)
                                except OSError:
                                    pass
                        except VocalSeparationCancelled:
                            raise
                        except Exception as r_exc:
                            logger.warning("롤링 확장 청크(%s) 실패로 중단: %s", step_idx, r_exc)
                            rolling_failed = True
                            break
                        finally:
                            shutil.rmtree(chunk_dir, ignore_errors=True)
                            try:
                                chunk_wav.unlink(missing_ok=True)
                            except OSError:
                                pass
                        step_idx += 1

                    # 남은 꼬리 구간([rolling_end .. total_dur]) 분리·병합 (중복 연산 0)
                    if not rolling_failed and total_dur - rolling_end > 0.5:
                        ov = 0.35
                        seg_start = max(0.0, rolling_end - ov)
                        seg_dur = max(1.0, total_dur - seg_start)
                        tail_wav = stem_dir / "_chunk_tail.wav"
                        tail_dir = stem_dir / "_chunk_tail"
                        tail_target = (
                            stem_dir / "instrumental.m4a"
                            if rolling_anchor_start <= 0.1
                            else stem_dir / f"instrumental_partial_r{job.revision + 1}{partial_file.suffix or '.m4a'}"
                        )
                        try:
                            tail_in = _extract_stereo_resilient(
                                tail_wav,
                                start_sec=seg_start,
                                duration_sec=seg_dur,
                            )
                            if _is_cancelled():
                                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                            tail_pct_end = 99.5 if rolling_anchor_start <= 0.1 else min(92.0, pct_cursor + 15.0)
                            tail_res = _run_adapter_with_progress(
                                tail_in,
                                tail_dir,
                                sub_stem_id=f"{stem_id}_tail",
                                pct_start=pct_cursor,
                                pct_end=tail_pct_end,
                                label="나머지 전체 AI 반주 분리 중",
                                seg_offset_sec=seg_start,
                                prefer_wav=True,
                            )
                            if _is_cancelled():
                                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                            self._crossfade_audio_files(
                                partial_file,
                                tail_res.instrumental_path,
                                tail_target,
                                overlap_sec=ov,
                                cancel_check=_is_cancelled,
                            )
                            if rolling_anchor_start <= 0.1:
                                old_partials.append(partial_file)
                                res = VocalSeparationResult(
                                    stem_id=stem_id,
                                    instrumental_path=tail_target,
                                    vocals_path=None,
                                    backend_id=tail_res.backend_id,
                                    model_name=tail_res.model_name,
                                    duration_sec=total_dur,
                                    cached=False,
                                )
                                rolling_completed_full = True
                            else:
                                # 중간 시점부터 시작한 경우: 뒤쪽 끝까지 먼저 확장 노출한 뒤 앞쪽([0..rolling_anchor_start])만 마저 합침
                                old_partials.append(partial_file)
                                partial_file = tail_target
                                rolling_end = total_dur
                                pct_cursor = tail_pct_end
                                next_rev = job.revision + 1
                                with self._lock:
                                    if _is_cancelled():
                                        raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                                    job.status = "partial"
                                    job.is_partial = True
                                    job.revision = next_rev
                                    job.ready_start_sec = rolling_anchor_start
                                    job.ready_end_sec = total_dur
                                    job.progress_pct = max(job.progress_pct, pct_cursor)
                                    job.partial_path = partial_file
                                    job.updated_at = time.time()
                        except VocalSeparationCancelled:
                            raise
                        except Exception as tail_exc:
                            logger.warning("꼬리 청크 병합 생략(전체 분리 진행): %s", tail_exc)
                            rolling_failed = True
                        finally:
                            shutil.rmtree(tail_dir, ignore_errors=True)
                            try:
                                tail_wav.unlink(missing_ok=True)
                            except OSError:
                                pass

                    # 중간 탐색 시점(rolling_anchor_start > 0.1)에서 시작해 끝까지 완료된 경우, 앞 구간([0..anchor])만 1회 보완해 전체 캐시 완성
                    if not rolling_failed and not rolling_completed_full and rolling_anchor_start > 0.1 and rolling_end >= total_dur - 0.5:
                        ov = 0.35
                        head_dur = min(total_dur, rolling_anchor_start + ov)
                        head_wav = stem_dir / "_chunk_head.wav"
                        head_dir = stem_dir / "_chunk_head"
                        final_merged = stem_dir / "instrumental.m4a"
                        try:
                            head_in = _extract_stereo_resilient(
                                head_wav,
                                start_sec=0.0,
                                duration_sec=head_dur,
                            )
                            if _is_cancelled():
                                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                            head_res = _run_adapter_with_progress(
                                head_in,
                                head_dir,
                                sub_stem_id=f"{stem_id}_head",
                                pct_start=pct_cursor,
                                pct_end=99.5,
                                label="초반 미처리 구간 AI 반주 보완 중",
                                prefer_wav=True,
                            )
                            if _is_cancelled():
                                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                            self._crossfade_audio_files(
                                head_res.instrumental_path,
                                partial_file,
                                final_merged,
                                overlap_sec=ov,
                                cancel_check=_is_cancelled,
                            )
                            old_partials.append(partial_file)
                            res = VocalSeparationResult(
                                stem_id=stem_id,
                                instrumental_path=final_merged,
                                vocals_path=None,
                                backend_id=head_res.backend_id,
                                model_name=head_res.model_name,
                                duration_sec=total_dur,
                                cached=False,
                            )
                            rolling_completed_full = True
                        except VocalSeparationCancelled:
                            raise
                        except Exception as head_exc:
                            logger.warning("앞 구간 보완 병합 생략(전체 분리 진행): %s", head_exc)
                        finally:
                            shutil.rmtree(head_dir, ignore_errors=True)
                            try:
                                head_wav.unlink(missing_ok=True)
                            except OSError:
                                pass

                if not rolling_completed_full:
                    if _is_cancelled():
                        raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                    if src_path is not None and src_path.suffix.lower() == ".wav" and not start_sec and not duration_sec:
                        input_for_sep = src_path
                    else:
                        input_for_sep = _extract_stereo_resilient(
                            src_wav,
                            start_sec=start_sec,
                            duration_sec=duration_sec,
                        )
                    if _is_cancelled():
                        raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                    raw_res = _run_adapter_with_progress(
                        input_for_sep,
                        full_dir,
                        sub_stem_id=stem_id,
                        pct_start=pct_cursor,
                        pct_end=99.5,
                        label="전체 영상 AI 반주 생성 중",
                        seg_offset_sec=float(start_sec or 0.0),
                    )
                    if _is_cancelled():
                        raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                    res = _promote_final_result(raw_res, stem_dir)
                with self._lock:
                    if _is_cancelled():
                        raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                    job.result = res
                    job.backend_id = res.backend_id
                    job.model_name = res.model_name
                    job.duration_sec = res.duration_sec or total_dur
                    job.is_partial = False
                    job.revision += 1
                    job.ready_start_sec = 0.0
                    job.ready_end_sec = float(res.duration_sec or total_dur)
                    job.progress_pct = 100.0
                    job.eta_sec = 0.0
                    job.stage_label = "AI 보컬 제거 완료"
                    job.status = "completed"
                    job.partial_path = None
                    job.updated_at = time.time()
                for stale_p in list(old_partials) + ([partial_file] if partial_file is not None else []):
                    try:
                        if stale_p is not None and stale_p.resolve() != res.instrumental_path.resolve():
                            stale_p.unlink(missing_ok=True)
                    except OSError:
                        pass
                self._prune_cache_if_needed(keep_stem_id=stem_id)
            except VocalSeparationCancelled:
                logger.info("음원 분리 작업 취소됨(stem=%s, backend=%s)", stem_id, resolved_backend)
                with self._lock:
                    job.status = "cancelled"
                    job.is_partial = False
                    job.partial_path = None
                    job.error = ""
                    job.updated_at = time.time()
                for stale_p in list(old_partials) + ([partial_file] if partial_file is not None else []):
                    try:
                        if stale_p is not None:
                            stale_p.unlink(missing_ok=True)
                    except OSError:
                        pass
            except Exception as exc:
                logger.warning("음원 분리 실패(stem=%s, backend=%s): %s", stem_id, resolved_backend, exc)
                with self._lock:
                    job.status = "failed"
                    job.is_partial = False
                    job.error = str(exc)
                    job.updated_at = time.time()
            finally:
                with self._lock:
                    self._last_activity_at = time.monotonic()
                shutil.rmtree(full_dir, ignore_errors=True)
                shutil.rmtree(preview_dir, ignore_errors=True)
                for tmp_f in (src_wav, preview_wav):
                    try:
                        tmp_f.unlink(missing_ok=True)
                    except OSError:
                        pass

        if run_async:
            t = threading.Thread(target=_worker, name=f"vocal-sep-{stem_id[:8]}", daemon=True)
            t.start()
        else:
            _worker()
        return job.to_dict()

    def cancel_separation(self, stem_id: str) -> Optional[dict[str, Any]]:
        """진행 중(queued/running/partial)인 음원 분리 작업을 즉시 중단하고 미완료 프리뷰를 정리합니다."""
        clean_id = (stem_id or "").strip()
        if not clean_id:
            return None
        partial_to_remove: Optional[Path] = None
        with self._lock:
            job = self._jobs.get(clean_id)
            if job is None:
                return None
            if job.status in ("queued", "running", "partial"):
                job.cancel_event.set()
                job.status = "cancelled"
                job.is_partial = False
                partial_to_remove = job.partial_path
                job.partial_path = None
                job.error = ""
                job.updated_at = time.time()
            result = job.to_dict()
        if partial_to_remove is not None:
            try:
                partial_to_remove.unlink(missing_ok=True)
            except OSError:
                pass
        return result

    def get_status(self, stem_id: str) -> Optional[dict[str, Any]]:
        clean_id = (stem_id or "").strip()
        if not clean_id:
            return None
        with self._lock:
            job = self._jobs.get(clean_id)
            if job is not None:
                return job.to_dict()
        cached = self._find_cached_result(clean_id, "cached")
        if cached is not None:
            return _SeparationJobState(
                stem_id=clean_id,
                status="completed",
                backend_id=cached.backend_id,
                result=cached,
            ).to_dict()
        return None

    def get_stem_path(self, stem_id: str, kind: str = "instrumental") -> Optional[Path]:
        clean_id = (stem_id or "").strip()
        clean_kind = (kind or "instrumental").strip().lower()
        if clean_kind not in ("instrumental", "vocals"):
            return None
        with self._lock:
            job = self._jobs.get(clean_id)
            if job is not None:
                if job.result is not None:
                    target = job.result.instrumental_path if clean_kind == "instrumental" else job.result.vocals_path
                    if target is not None and target.is_file():
                        return target
                if (
                    clean_kind == "instrumental"
                    and job.status == "partial"
                    and job.partial_path is not None
                    and job.partial_path.is_file()
                ):
                    return job.partial_path
        stem_dir = self._cache_dir / clean_id
        if not stem_dir.is_dir():
            return None
        for ext in (".m4a", ".wav", ".mp3", ".ogg"):
            cand = stem_dir / f"{clean_kind}{ext}"
            if cand.is_file() and cand.stat().st_size > 128:
                return cand
        return None
