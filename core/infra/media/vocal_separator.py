"""음원 분리(보컬 제거 · BGM/SFX 보존) 및 음성 향상(ClearerVoice) 어댑터 모듈.

참고 논문 및 오픈소스:
- Mel-Band RoFormer / BS-RoFormer (arXiv:2310.01809, arXiv:2409.04702, audio-separator)
- ClearerVoice-Studio MossFormer2 / FRCRN (arXiv:2506.19398, modelscope/ClearerVoice-Studio)
- 추가 딥러닝 패키지가 미설치된 환경에서도 즉시 동작하는 FFmpeg 센터-채널 보컬 감쇠 내장 폴백 제공.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import threading
import wave
from pathlib import Path
from typing import Any, Callable, Optional

from core.domain.interfaces import SpeechEnhancerInterface, VocalSeparatorInterface
from core.domain.models import VocalSeparationResult
from core.logger import get_logger
from core.runtime_env import release_cuda_memory

logger = get_logger("substream.infra.vocal_separator")

DEFAULT_HTDEMUCS_MODEL = "htdemucs"
DEFAULT_ROFORMER_MODEL = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
DEFAULT_CLEARERVOICE_MODEL = "MossFormer2_SE_48K"


class VocalSeparationCancelled(RuntimeError):
    """사용자 중지 또는 세션 전환으로 음원 분리가 취소되었을 때 발생합니다."""


def _probe_audio_duration_and_channels(audio_path: Path, ffprobe_bin: str = "ffprobe") -> tuple[float, int]:
    """WAV 또는 미디어 파일의 길이(초)와 채널 수를 조회합니다."""
    if audio_path.suffix.lower() == ".wav":
        try:
            with wave.open(str(audio_path), "rb") as wf:
                sr = max(1, wf.getframerate())
                return float(wf.getnframes()) / float(sr), int(wf.getnchannels())
        except Exception:
            pass
    probe_exec = shutil.which(ffprobe_bin) or ffprobe_bin
    try:
        proc = subprocess.run(
            [
                probe_exec,
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=channels,duration:format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            vals = [v.strip() for v in proc.stdout.splitlines() if v.strip() and v.strip() != "N/A"]
            channels = 2
            duration = 0.0
            for v in vals:
                try:
                    num = float(v)
                except ValueError:
                    continue
                if num in (1.0, 2.0, 4.0, 6.0, 8.0) and channels == 2 and duration == 0.0 and "." not in v:
                    channels = int(num)
                elif num > duration:
                    duration = num
            return duration, channels
    except Exception:
        pass
    return 0.0, 2


class MelBandRoFormerAdapter(VocalSeparatorInterface):
    """audio-separator 기반 Mel-Band RoFormer / BS-RoFormer 음원 분리 어댑터."""

    backend_id = "mel_band_roformer"

    def __init__(
        self,
        *,
        model_dir: Path,
        model_filename: str = DEFAULT_ROFORMER_MODEL,
        output_format: str = "M4A",
    ) -> None:
        self._model_dir = Path(model_dir)
        self._model_filename = (model_filename or DEFAULT_ROFORMER_MODEL).strip()
        self._output_format = (output_format or "M4A").strip().upper()
        self._lock = threading.Lock()
        self._separator: Any = None
        self._separator_key: Optional[tuple[str, str]] = None

    @staticmethod
    def _has_cuda_device() -> bool:
        try:
            import torch

            return bool(torch.cuda.is_available())
        except Exception:
            return False

    def is_available(self) -> bool:
        return importlib.util.find_spec("audio_separator") is not None

    def _get_or_init_separator(self, output_dir: Path) -> Any:
        key = (self._model_filename, self._output_format)
        if self._separator is not None and self._separator_key == key:
            self._separator.output_dir = str(output_dir)
            model_inst = getattr(self._separator, "model_instance", None)
            if model_inst is not None and hasattr(model_inst, "output_dir"):
                model_inst.output_dir = str(output_dir)
            return self._separator

        from audio_separator.separator import Separator  # type: ignore[import-not-found]

        self._model_dir.mkdir(parents=True, exist_ok=True)
        use_cuda = self._has_cuda_device()
        sep_kwargs: dict[str, Any] = {
            "model_file_dir": str(self._model_dir),
            "output_dir": str(output_dir),
            "output_format": self._output_format,
            "output_single_stem": "Instrumental",
            "sample_rate": 44100,
            "use_autocast": use_cuda,
            "mdxc_params": {
                "segment_size": 256,
                "override_model_segment_size": False,
                "batch_size": 4 if use_cuda else 1,
                "overlap": 2,
                "pitch_shift": 0,
            },
        }
        if self._output_format != "WAV":
            sep_kwargs["output_bitrate"] = "192k"

        sep = Separator(**sep_kwargs)
        sep.load_model(model_filename=self._model_filename)
        self._separator = sep
        self._separator_key = key
        return sep

    def separate(
        self,
        input_audio_path: Path,
        output_dir: Path,
        *,
        stem_id: str,
        cancel_check: Optional[Callable[[], bool]] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> VocalSeparationResult:
        if not self.is_available():
            raise RuntimeError(
                "audio-separator 패키지가 설치되지 않았습니다 (`pip install audio-separator[gpu]`)."
            )
        if cancel_check and cancel_check():
            raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")

        output_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            sep = self._get_or_init_separator(output_dir)
            model_inst = getattr(sep, "model_instance", None)
            orig_roformer_run = getattr(model_inst, "_run_roformer_model", None) if model_inst is not None else None
            orig_chunk_starts = getattr(model_inst, "_roformer_chunk_starts", None) if model_inst is not None else None
            orig_mdxc_run = getattr(model_inst, "model_run", None) if model_inst is not None else None
            step_state = {"done": 0, "total": 0}

            if model_inst is not None and (cancel_check or progress_callback):
                if callable(orig_chunk_starts) and progress_callback is not None:
                    def _tracked_chunk_starts(*args: Any, **kwargs: Any) -> Any:
                        starts = orig_chunk_starts(*args, **kwargs)
                        try:
                            step_state["total"] = max(1, len(starts))
                            step_state["done"] = 0
                            progress_callback(0, step_state["total"])
                        except Exception:
                            pass
                        return starts

                    model_inst._roformer_chunk_starts = _tracked_chunk_starts

                if callable(orig_roformer_run):
                    def _cancellable_roformer(*args: Any, **kwargs: Any) -> Any:
                        if cancel_check and cancel_check():
                            raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                        res = orig_roformer_run(*args, **kwargs)
                        if cancel_check and cancel_check():
                            raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                        if progress_callback is not None:
                            step_state["done"] += 1
                            try:
                                progress_callback(step_state["done"], step_state["total"])
                            except Exception:
                                pass
                        return res

                    model_inst._run_roformer_model = _cancellable_roformer
                elif callable(orig_mdxc_run) and cancel_check is not None:
                    class _CancellableModuleProxy:
                        """nn.Module 속성(.parameters 등)을 유지하면서 호출 경계마다 취소를 검사하는 프록시."""

                        def __init__(self, target: Any) -> None:
                            self._target = target

                        def __call__(self, *args: Any, **kwargs: Any) -> Any:
                            if cancel_check():
                                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                            res = self._target(*args, **kwargs)
                            if cancel_check():
                                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                            return res

                        def __getattr__(self, name: str) -> Any:
                            return getattr(self._target, name)

                    model_inst.model_run = _CancellableModuleProxy(orig_mdxc_run)
            try:
                generated = sep.separate(str(input_audio_path)) or []
            finally:
                if model_inst is not None:
                    if callable(orig_chunk_starts):
                        model_inst._roformer_chunk_starts = orig_chunk_starts
                    if callable(orig_roformer_run):
                        model_inst._run_roformer_model = orig_roformer_run
                    if callable(orig_mdxc_run) and model_inst.model_run is not orig_mdxc_run:
                        model_inst.model_run = orig_mdxc_run

        if cancel_check and cancel_check():
            raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")

        vocals_path: Optional[Path] = None
        instrumental_path: Optional[Path] = None
        for raw_item in generated:
            cand = Path(raw_item)
            if not cand.is_absolute():
                cand = output_dir / cand
            if not cand.is_file():
                continue
            low = cand.name.lower()
            if "vocal" in low and "no_vocal" not in low and "instrumental" not in low:
                vocals_path = cand
            elif any(tok in low for tok in ("instrumental", "no_vocal", "accompaniment", "bgm")):
                instrumental_path = cand

        if instrumental_path is None:
            raise RuntimeError("Mel-Band RoFormer 분리 결과에서 배경음(Instrumental) 스템을 찾지 못했습니다.")

        ext = instrumental_path.suffix or ".m4a"
        final_inst = output_dir / f"instrumental{ext}"
        if instrumental_path.resolve() != final_inst.resolve():
            instrumental_path.replace(final_inst)
        final_voc: Optional[Path] = None
        if vocals_path is not None:
            v_ext = vocals_path.suffix or ext
            final_voc = output_dir / f"vocals{v_ext}"
            if vocals_path.resolve() != final_voc.resolve():
                vocals_path.replace(final_voc)

        dur, _ = _probe_audio_duration_and_channels(final_inst)
        return VocalSeparationResult(
            stem_id=stem_id,
            vocals_path=final_voc,
            instrumental_path=final_inst,
            backend_id=self.backend_id,
            model_name=self._model_filename,
            duration_sec=dur,
            cached=False,
        )

    def unload(self) -> None:
        with self._lock:
            self._separator = None
        release_cuda_memory()


class HtDemucsAdapter(VocalSeparatorInterface):
    """실시간 감상 최적화 초고속·저VRAM HTDemucs v4 음원 분리 어댑터 (RTX 4080 기준 ~20x 실시간, ~760MB VRAM)."""

    backend_id = "htdemucs"

    def __init__(
        self,
        *,
        model_dir: Path,
        model_name: str = DEFAULT_HTDEMUCS_MODEL,
        output_format: str = "M4A",
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
    ) -> None:
        self._model_dir = Path(model_dir)
        self._model_name = (model_name or DEFAULT_HTDEMUCS_MODEL).strip()
        self._output_format = (output_format or "M4A").strip().upper()
        self._ffmpeg_bin = ffmpeg_bin
        self._ffprobe_bin = ffprobe_bin
        self._lock = threading.Lock()
        self._model: Any = None
        self._device: Any = None

    @staticmethod
    def _has_cuda_device() -> bool:
        try:
            import torch

            return bool(torch.cuda.is_available())
        except Exception:
            return False

    def is_available(self) -> bool:
        if importlib.util.find_spec("audio_separator") is None:
            return False
        yaml_path = self._model_dir / f"{self._model_name}.yaml"
        if not yaml_path.is_file():
            return False
        try:
            return any(self._model_dir.glob("*.th"))
        except OSError:
            return False

    def _get_or_init_model(self) -> tuple[Any, Any]:
        if self._model is not None and self._device is not None:
            return self._model, self._device

        import torch
        import audio_separator.separator.uvr_lib_v5 as uvr5  # type: ignore[import-not-found]

        uvr_dir = str(Path(uvr5.__file__).parent)
        if uvr_dir not in sys.path:
            sys.path.insert(0, uvr_dir)

        from audio_separator.separator.architectures.demucs_separator import (  # type: ignore[import-not-found]
            get_demucs_model,
        )

        device = torch.device("cuda" if self._has_cuda_device() else "cpu")
        model = get_demucs_model(name=self._model_name, repo=self._model_dir)
        model.to(device)
        model.eval()
        self._model = model
        self._device = device
        return model, device

    def _read_stereo_float32(self, input_audio_path: Path) -> Any:
        import numpy as np

        if input_audio_path.suffix.lower() == ".wav":
            try:
                with wave.open(str(input_audio_path), "rb") as wf:
                    ch = wf.getnchannels()
                    sw = wf.getsampwidth()
                    sr = wf.getframerate()
                    if sr == 44100 and ch in (1, 2) and sw == 2 and wf.getnframes() > 0:
                        raw = wf.readframes(wf.getnframes())
                        pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                        if ch == 1:
                            return np.ascontiguousarray(np.stack([pcm, pcm], axis=0))
                        return np.ascontiguousarray(pcm.reshape(-1, 2).T)
            except Exception:
                pass

        try:
            import soundfile as sf

            audio, sr = sf.read(str(input_audio_path), dtype="float32", always_2d=True)
            if sr == 44100 and audio.shape[1] == 2:
                return np.ascontiguousarray(audio.T)
        except Exception:
            pass

        ffmpeg_exec = shutil.which(self._ffmpeg_bin) or self._ffmpeg_bin
        proc = subprocess.run(
            [
                ffmpeg_exec,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(input_audio_path),
                "-vn",
                "-ac",
                "2",
                "-ar",
                "44100",
                "-f",
                "f32le",
                "pipe:1",
            ],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            err = proc.stderr.decode("utf-8", errors="ignore").strip()
            raise RuntimeError(f"HTDemucs 입력 오디오 디코딩 실패: {err or proc.returncode}")
        pcm = np.frombuffer(proc.stdout, dtype=np.float32)
        frames = len(pcm) // 2
        return np.ascontiguousarray(pcm[: frames * 2].reshape(frames, 2).T)

    def _write_instrumental(
        self,
        inst_stereo_ct: Any,
        output_dir: Path,
        *,
        output_format: Optional[str] = None,
    ) -> Path:
        import numpy as np

        fmt = (output_format or self._output_format or "M4A").strip().upper()
        ext = ".wav" if fmt == "WAV" else ".m4a"
        output_dir.mkdir(parents=True, exist_ok=True)
        final_inst = output_dir / f"instrumental{ext}"
        pcm_arr = (np.clip(inst_stereo_ct, -1.0, 1.0).T * 32767.0).astype(np.int16)
        if ext == ".wav":
            with wave.open(str(final_inst), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(44100)
                wf.writeframes(pcm_arr.tobytes())
            return final_inst

        pcm_bytes = pcm_arr.tobytes()
        ffmpeg_exec = shutil.which(self._ffmpeg_bin) or self._ffmpeg_bin
        cmd = [
            ffmpeg_exec,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "s16le",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-i",
            "pipe:0",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(final_inst),
        ]
        proc = subprocess.run(cmd, input=pcm_bytes, capture_output=True, check=False)
        if proc.returncode != 0 or not final_inst.is_file():
            err = proc.stderr.decode("utf-8", errors="ignore").strip()
            raise RuntimeError(f"HTDemucs 배경음 인코딩 실패: {err or proc.returncode}")
        return final_inst

    def separate(
        self,
        input_audio_path: Path,
        output_dir: Path,
        *,
        stem_id: str,
        cancel_check: Optional[Callable[[], bool]] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        output_format: Optional[str] = None,
    ) -> VocalSeparationResult:
        if not self.is_available():
            raise RuntimeError("HTDemucs 모델 파일(htdemucs.yaml / .th)이 준비되지 않았습니다.")
        if cancel_check and cancel_check():
            raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")

        output_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            import torch
            from audio_separator.separator.architectures.demucs_separator import (  # type: ignore[import-not-found]
                apply_model,
            )

            model, device = self._get_or_init_model()
            audio_ct = self._read_stereo_float32(input_audio_path)
            if cancel_check and cancel_check():
                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")

            total_samples = int(audio_ct.shape[-1])
            seg_sec = float(getattr(model, "segment", 7.8) or 7.8)
            sr = int(getattr(model, "samplerate", 44100) or 44100)
            overlap = 0.1
            stride = max(1, int((1.0 - overlap) * int(sr * seg_sec)))
            est_steps = max(1, len(range(0, max(1, total_samples), stride)))
            step_state = {"done": 0, "total": est_steps}

            if progress_callback is not None:
                try:
                    progress_callback(0, est_steps)
                except Exception:
                    pass

            def _on_demucs_progress(_base: float, _frac: float) -> None:
                if cancel_check and cancel_check():
                    raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")
                step_state["done"] += 1
                if progress_callback is not None:
                    try:
                        total_s = max(step_state["total"], step_state["done"])
                        progress_callback(step_state["done"], total_s)
                    except Exception:
                        pass

            mix = torch.tensor(audio_ct, dtype=torch.float32, device=device)
            ref = mix.mean(0)
            ref_mean = ref.mean()
            ref_std = ref.std().clamp_min(1e-7)
            mix_norm = (mix - ref_mean) / ref_std

            with torch.no_grad(), torch.amp.autocast("cuda", enabled=(device.type == "cuda")):
                sources = apply_model(
                    model=model,
                    mix=mix_norm[None],
                    shifts=0,
                    split=True,
                    overlap=overlap,
                    static_shifts=1,
                    set_progress_bar=_on_demucs_progress,
                    device=device,
                    progress=False,
                )[0]

            if cancel_check and cancel_check():
                raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")

            sources = sources.float() * ref_std + ref_mean
            model_sources = list(getattr(model, "sources", ["drums", "bass", "other", "vocals"]))
            non_vocal_idx = [i for i, name in enumerate(model_sources) if str(name).lower() != "vocals"]
            if not non_vocal_idx:
                non_vocal_idx = [0]
            inst_np = sources[non_vocal_idx].sum(dim=0).clamp(-1.0, 1.0).cpu().numpy()
            del sources, mix, mix_norm

        if cancel_check and cancel_check():
            raise VocalSeparationCancelled("음원 분리 작업이 취소되었습니다.")

        final_inst = self._write_instrumental(inst_np, output_dir, output_format=output_format)
        dur = float(total_samples) / 44100.0
        if dur <= 0:
            dur, _ = _probe_audio_duration_and_channels(final_inst, self._ffprobe_bin)
        return VocalSeparationResult(
            stem_id=stem_id,
            vocals_path=None,
            instrumental_path=final_inst,
            backend_id=self.backend_id,
            model_name=self._model_name,
            duration_sec=dur,
            cached=False,
        )

    def unload(self) -> None:
        with self._lock:
            self._model = None
            self._device = None
        release_cuda_memory()


class FfmpegCenterCancelSeparator(VocalSeparatorInterface):
    """추가 딥러닝 패키지 없이 FFmpeg 스테레오 센터-채널 보컬 감쇠로 BGM/SFX를 보존하는 내장 폴백 어댑터."""

    backend_id = "ffmpeg_center_cancel"

    def __init__(self, *, ffmpeg_bin: str = "ffmpeg", ffprobe_bin: str = "ffprobe") -> None:
        self._ffmpeg_bin = ffmpeg_bin or "ffmpeg"
        self._ffprobe_bin = ffprobe_bin or "ffprobe"

    def is_available(self) -> bool:
        return bool(shutil.which(self._ffmpeg_bin) or Path(self._ffmpeg_bin).is_file())

    def separate(
        self,
        input_audio_path: Path,
        output_dir: Path,
        *,
        stem_id: str,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> VocalSeparationResult:
        if cancel_check and cancel_check():
            raise RuntimeError("음원 분리 작업이 취소되었습니다.")

        output_dir.mkdir(parents=True, exist_ok=True)
        dur, channels = _probe_audio_duration_and_channels(input_audio_path, self._ffprobe_bin)
        inst_path = output_dir / "instrumental.m4a"
        tmp_path = output_dir / "instrumental.tmp.m4a"

        # 스테레오 소스: 3밴드 크로스오버로 서브베이스(<200Hz)와 고역 공기감(>5.2kHz)을 원음 보존하고,
        #               중역대(200Hz~5.2kHz) 중앙 보컬만 부드럽게 감쇠해 먹먹함(muffled) 현상 최소화
        # 모노 소스: 전체 음량을 깎지 않고 음성 포먼트 대역만 선별 감쇠해 저·고역 BGM 명료도 유지
        if channels >= 2:
            af_filter = (
                "asplit=3[low][mid][high];"
                "[low]lowpass=f=200:p=2[l];"
                "[mid]highpass=f=200:p=2,lowpass=f=5200:p=2,stereotools=mlev=0.18:slev=1.08[m];"
                "[high]highpass=f=5200:p=2,stereotools=mlev=0.72:slev=1.05[h];"
                "[l][m][h]amix=inputs=3:normalize=0,alimiter=limit=0.95"
            )
        else:
            af_filter = "equalizer=f=900:t=q:w=1.0:g=-8,equalizer=f=2400:t=q:w=1.2:g=-9,volume=0.88"

        ffmpeg_exec = shutil.which(self._ffmpeg_bin) or self._ffmpeg_bin
        cmd = [
            ffmpeg_exec,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_audio_path),
            "-vn",
            "-af",
            af_filter,
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            str(tmp_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not tmp_path.is_file():
            err = (proc.stderr or "").strip()
            raise RuntimeError(f"FFmpeg 배경음(BGM) 분리 실패: {err or proc.returncode}")

        tmp_path.replace(inst_path)
        out_dur, _ = _probe_audio_duration_and_channels(inst_path, self._ffprobe_bin)
        return VocalSeparationResult(
            stem_id=stem_id,
            vocals_path=None,
            instrumental_path=inst_path,
            backend_id=self.backend_id,
            model_name="ffmpeg-stereotools-bgm-preserve",
            duration_sec=out_dur or dur,
            cached=False,
        )


class ClearerVoiceSpeechEnhancer(SpeechEnhancerInterface):
    """ClearerVoice-Studio(MossFormer2/FRCRN) 기반 음성 향상 + FFmpeg FFT 디노이저 폴백 어댑터."""

    backend_id = "clearervoice"

    def __init__(
        self,
        *,
        model_name: str = DEFAULT_CLEARERVOICE_MODEL,
        ffmpeg_bin: str = "ffmpeg",
    ) -> None:
        self._model_name = (model_name or DEFAULT_CLEARERVOICE_MODEL).strip()
        self._ffmpeg_bin = ffmpeg_bin or "ffmpeg"
        self._lock = threading.Lock()
        self._engine: Any = None

    def is_clearervoice_installed(self) -> bool:
        return importlib.util.find_spec("clearvoice") is not None

    def is_available(self) -> bool:
        return self.is_clearervoice_installed() or bool(shutil.which(self._ffmpeg_bin))

    def enhance(self, input_wav_path: Path, output_wav_path: Path) -> Path:
        output_wav_path.parent.mkdir(parents=True, exist_ok=True)
        if self.is_clearervoice_installed():
            try:
                from clearvoice import ClearVoice  # type: ignore[import-not-found]

                with self._lock:
                    if self._engine is None:
                        self._engine = ClearVoice(task="speech_enhancement", model_names=[self._model_name])
                    enhanced = self._engine(input_path=str(input_wav_path), online_write=False)
                    self._engine.write(enhanced, output_path=str(output_wav_path))
                if output_wav_path.is_file() and output_wav_path.stat().st_size > 44:
                    return output_wav_path
            except Exception as exc:
                logger.warning("ClearerVoice 향상 실행 실패 — FFmpeg 디노이저로 폴백합니다: %s", exc)

        ffmpeg_exec = shutil.which(self._ffmpeg_bin) or self._ffmpeg_bin
        proc = subprocess.run(
            [
                ffmpeg_exec,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(input_wav_path),
                "-vn",
                "-af",
                "highpass=f=75,lowpass=f=7800,afftdn=nf=-25",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(output_wav_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not output_wav_path.is_file():
            shutil.copy2(input_wav_path, output_wav_path)
        return output_wav_path


class VocalSeparatorRegistry:
    """음원 분리 어댑터를 중앙 관리하며 auto 모드 시 실시간 초고속(HTDemucs) → SOTA(Mel-Band RoFormer) → FFmpeg 폴백을 제공합니다."""

    def __init__(
        self,
        *,
        model_dir: Path,
        roformer_model: str = DEFAULT_ROFORMER_MODEL,
        htdemucs_model: str = DEFAULT_HTDEMUCS_MODEL,
        enhancer_model: str = DEFAULT_CLEARERVOICE_MODEL,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
    ) -> None:
        self._lock = threading.Lock()
        self._htdemucs = HtDemucsAdapter(
            model_dir=model_dir,
            model_name=htdemucs_model,
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
        )
        self._roformer = MelBandRoFormerAdapter(model_dir=model_dir, model_filename=roformer_model)
        self._ffmpeg = FfmpegCenterCancelSeparator(ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
        self._enhancer = ClearerVoiceSpeechEnhancer(model_name=enhancer_model, ffmpeg_bin=ffmpeg_bin)

    def get(self, backend_id: str = "auto") -> VocalSeparatorInterface:
        key = (backend_id or "auto").strip().lower()
        if key == "auto":
            if self._htdemucs.is_available():
                return self._htdemucs
            if self._roformer.is_available():
                return self._roformer
            return self._ffmpeg
        if key in ("htdemucs", "demucs", "fast"):
            if not self._htdemucs.is_available():
                raise ValueError("HTDemucs 모델 파일(htdemucs.yaml / .th)이 설치되지 않았습니다.")
            return self._htdemucs
        if key in ("mel_band_roformer", "bs_roformer", "roformer"):
            if not self._roformer.is_available():
                raise ValueError(
                    "Mel-Band RoFormer 백엔드를 사용하려면 `pip install audio-separator` 패키지가 필요합니다."
                )
            return self._roformer
        if key in ("ffmpeg_center_cancel", "ffmpeg", "center_cancel"):
            return self._ffmpeg
        raise ValueError(f"지원하지 않는 음원 분리 백엔드입니다: {backend_id}")

    @property
    def enhancer(self) -> ClearerVoiceSpeechEnhancer:
        return self._enhancer

    def list_backends(self) -> list[dict[str, Any]]:
        htdemucs_ok = self._htdemucs.is_available()
        roformer_ok = self._roformer.is_available()
        ffmpeg_ok = self._ffmpeg.is_available()
        cv_ok = self._enhancer.is_clearervoice_installed()
        return [
            {
                "id": "htdemucs",
                "label": "HTDemucs v4 (실시간 초고속 · 저VRAM 20× 보컬 분리)",
                "available": htdemucs_ok,
                "active_in_auto": htdemucs_ok,
                "paper": "Hybrid Transformers for Music Source Separation (Meta)",
                "install_hint": "data/models/vocal_separation/htdemucs.yaml",
            },
            {
                "id": "mel_band_roformer",
                "label": "Mel-Band RoFormer (정밀 스튜디오 보컬 분리)",
                "available": roformer_ok,
                "active_in_auto": (not htdemucs_ok) and roformer_ok,
                "paper": "arXiv:2310.01809 / arXiv:2409.04702",
                "install_hint": "pip install audio-separator[gpu]",
            },
            {
                "id": "ffmpeg_center_cancel",
                "label": "FFmpeg 센터 보컬 감쇠 (초고속 내장 폴백)",
                "available": ffmpeg_ok,
                "active_in_auto": (not htdemucs_ok) and (not roformer_ok) and ffmpeg_ok,
                "paper": "Built-in Stereo Mid/Side Cancellation",
                "install_hint": "",
            },
            {
                "id": "clearervoice",
                "label": "ClearerVoice-Studio 음성 향상 (MossFormer2/FRCRN)",
                "available": cv_ok,
                "fallback_available": ffmpeg_ok,
                "paper": "arXiv:2506.19398",
                "install_hint": "pip install clearvoice",
            },
        ]

    def has_loaded_models(self) -> bool:
        """현재 GPU/메모리에 적재된 음원 분리 모델(HTDemucs/RoFormer)이 있는지 반환합니다."""
        return (
            getattr(self._htdemucs, "_model", None) is not None
            or getattr(self._roformer, "_separator", None) is not None
        )

    def unload_all(self) -> None:
        if getattr(self._htdemucs, "_model", None) is not None:
            self._htdemucs.unload()
        if getattr(self._roformer, "_separator", None) is not None:
            self._roformer.unload()
