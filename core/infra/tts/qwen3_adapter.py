"""Faster-Qwen3-TTS 0.6B(CustomVoice 성우 + Base 원음 클론) 격리 워커 어댑터."""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import threading
import wave
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

from core.domain.interfaces import TtsEngineInterface
from core.infra.managed_process import assign_to_process_job
from core.infra.tts.time_stretch import wsola_time_stretch
from core.logger import get_logger


logger = get_logger("substream.infra.tts.qwen3")

QWEN3_CUSTOM_VOICES: tuple[dict[str, str], ...] = (
    {"id": "sohee", "label": "여성 소희 (차분·한국어)", "gender": "female"},
    {"id": "serena", "label": "여성 세레나 (부드러움)", "gender": "female"},
    {"id": "vivian", "label": "여성 비비안 (선명함)", "gender": "female"},
    {"id": "ryan", "label": "남성 라이언 (중저음)", "gender": "male"},
    {"id": "dylan", "label": "남성 딜런 (자연스러움)", "gender": "male"},
    {"id": "aiden", "label": "남성 에이든 (또렷함)", "gender": "male"},
)

QWEN3_CLONE_VOICES: tuple[dict[str, str], ...] = (
    {"id": "clone", "label": "원본 화자 음색 자동 복제", "gender": "neutral"},
)

_LANG_MAP: dict[str, str] = {
    "ko": "Korean",
    "kor": "Korean",
    "korean": "Korean",
    "en": "English",
    "eng": "English",
    "english": "English",
    "ja": "Japanese",
    "jpn": "Japanese",
    "japanese": "Japanese",
    "zh": "Chinese",
    "zho": "Chinese",
    "chinese": "Chinese",
    "es": "Spanish",
    "spa": "Spanish",
    "spanish": "Spanish",
    "fr": "French",
    "fra": "French",
    "french": "French",
    "de": "German",
    "deu": "German",
    "german": "German",
    "auto": "Auto",
}


def _map_qwen_language(lang: str) -> str:
    clean = (lang or "ko").strip().lower()
    if clean in _LANG_MAP:
        return _LANG_MAP[clean]
    if clean.startswith("ko"):
        return "Korean"
    if clean.startswith("en"):
        return "English"
    if clean.startswith("ja"):
        return "Japanese"
    if clean.startswith("zh"):
        return "Chinese"
    if clean.startswith("es"):
        return "Spanish"
    if clean.startswith("fr"):
        return "French"
    if clean.startswith("de"):
        return "German"
    return "Korean"


def _decode_wav_b64(wav_b64: str) -> tuple[np.ndarray, int]:
    raw = base64.b64decode(wav_b64.encode("ascii"))
    with wave.open(io.BytesIO(raw), "rb") as wf:
        sr = wf.getframerate()
        nframes = wf.getnframes()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        frames = wf.readframes(nframes)
    if sw == 2:
        arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        arr = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if nch > 1:
        arr = arr.reshape(-1, nch).mean(axis=1)
    return arr.astype(np.float32, copy=False), int(sr)


class Qwen3WorkerClient:
    """상주 GPU 워커 서브프로세스를 공유·관리하는 스레드 안전 IPC 클라이언트.

    `CustomVoice`(성우)와 `Base`(원음 클론) 두 어댑터가 하나의 워커 프로세스를 공유하여
    모드 전환 시 이전 체크포인트 VRAM을 즉시 비우고 단일 모델(~2.4~2.7GB)만 유지합니다.
    """

    def __init__(
        self,
        *,
        python_exe: Path,
        worker_script: Optional[Path] = None,
        worker_command: Optional[Sequence[str]] = None,
        device: str = "cuda:0",
        dtype: str = "bfloat16",
        chunk_size: int = 6,
        models_cache_dir: Optional[Path] = None,
    ) -> None:
        self._python_exe = Path(python_exe)
        self._worker_script = worker_script or (Path(__file__).resolve().parent / "qwen3_worker.py")
        self._models_cache_dir = Path(models_cache_dir) if models_cache_dir is not None else (
            Path(__file__).resolve().parents[3] / "data" / "models"
        )
        self._custom_command = list(worker_command) if worker_command is not None else None
        self._device = device
        self._dtype = dtype
        self._chunk_size = max(2, int(chunk_size or 6))

        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._req_seq: int = 0
        self._active_mode: str = ""
        self._stderr_tail: list[str] = []

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def active_mode(self) -> str:
        return self._active_mode if self.is_running else ""

    def _build_command(self) -> list[str]:
        if self._custom_command is not None:
            return list(self._custom_command)
        if not self._python_exe.is_file():
            raise RuntimeError(
                f"Qwen3-TTS 전용 파이썬 환경이 없습니다: {self._python_exe}. "
                "data/runtime/qwen_tts_venv 를 먼저 구성해주세요."
            )
        if not self._worker_script.is_file():
            raise RuntimeError(f"Qwen3-TTS 워커 스크립트를 찾을 수 없습니다: {self._worker_script}")
        return [str(self._python_exe), "-u", str(self._worker_script)]

    def _drain_stderr(self, proc: subprocess.Popen[str]) -> None:
        pipe = proc.stderr
        if pipe is None:
            return
        in_traceback = False
        try:
            for line in pipe:
                clean = line.rstrip()
                if not clean:
                    in_traceback = False
                    continue
                self._stderr_tail.append(clean)
                if len(self._stderr_tail) > 60:
                    self._stderr_tail = self._stderr_tail[-60:]
                low = clean.lower()
                if "traceback (most recent call last)" in low or "[qwen3_worker] error:" in low:
                    in_traceback = True
                    logger.warning("[qwen3_worker] %s", clean)
                elif in_traceback:
                    logger.warning("[qwen3_worker] %s", clean)
                    if not clean.startswith((" ", "\t", "File ")):
                        in_traceback = False
                elif "error" in low or "out of memory" in low:
                    logger.warning("[qwen3_worker] %s", clean)
                elif "[qwen3_worker]" in clean or "cuda graph" in low or "warning" in low:
                    logger.info("[qwen3_worker] %s", clean)
        except Exception:
            pass

    def _ensure_started_locked(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._stderr_tail.clear()
        cmd = self._build_command()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
        worker_env = dict(os.environ)
        worker_env.setdefault("PYTHONIOENCODING", "utf-8")
        worker_env.setdefault("PYTHONUTF8", "1")
        if self._models_cache_dir.is_dir():
            worker_env.setdefault("SNAPPLAYER_MODELS_DIR", str(self._models_cache_dir))
            worker_env.setdefault("HF_HUB_CACHE", str(self._models_cache_dir))
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=worker_env,
            creationflags=creationflags,
        )
        assign_to_process_job(proc)
        self._proc = proc
        self._active_mode = ""
        threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True).start()
        return proc

    def request(self, cmd: str, **params: Any) -> dict[str, Any]:
        with self._lock:
            proc = self._ensure_started_locked()
            self._req_seq += 1
            req_id = self._req_seq
            payload = {"id": req_id, "cmd": cmd, **params}
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                raw_resp = proc.stdout.readline()
            except Exception as exc:
                self._kill_locked()
                raise RuntimeError(f"Qwen3-TTS 워커 통신 오류({cmd}): {exc}") from exc

            if not raw_resp:
                code = proc.poll()
                tail = " | ".join(self._stderr_tail[-6:])
                self._kill_locked()
                raise RuntimeError(
                    f"Qwen3-TTS 워커가 예기치 않게 종료되었습니다 (code={code}): {tail or 'no stderr'}"
                )

            try:
                resp = json.loads(raw_resp)
            except json.JSONDecodeError as exc:
                self._kill_locked()
                raise RuntimeError(f"Qwen3-TTS 워커 응답 파싱 실패: {raw_resp[:200]}") from exc

            if not resp.get("ok"):
                err = str(resp.get("error") or "알 수 없는 워커 오류")
                raise RuntimeError(f"Qwen3-TTS 워커 오류({cmd}): {err}")

            if cmd == "warmup":
                self._active_mode = str(resp.get("mode") or params.get("mode") or "")
            elif cmd == "synth_custom":
                self._active_mode = "custom"
            elif cmd == "synth_clone":
                self._active_mode = "clone"
            elif cmd in ("unload", "shutdown"):
                self._active_mode = ""
            return resp

    def _kill_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._active_mode = ""
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass

    def unload(self) -> None:
        with self._lock:
            if self._proc is None:
                self._active_mode = ""
                return
            try:
                if self._proc.poll() is None and self._proc.stdin is not None and self._proc.stdout is not None:
                    self._req_seq += 1
                    self._proc.stdin.write(json.dumps({"id": self._req_seq, "cmd": "shutdown"}) + "\n")
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=4.0)
            except Exception:
                pass
            self._kill_locked()


class Qwen3TtsAdapter(TtsEngineInterface):
    """Faster-Qwen3-TTS 0.6B(`qwen3` 성우 모드 / `qwen3_clone` 원음 클론 모드) 어댑터."""

    supports_native_speed = False

    def __init__(
        self,
        *,
        mode: str = "custom",
        worker_client: Qwen3WorkerClient,
        model_id: str,
        device: str = "cuda:0",
        dtype: str = "bfloat16",
        chunk_size: int = 6,
    ) -> None:
        self._mode = "clone" if mode == "clone" else "custom"
        self.engine_id = "qwen3_clone" if self._mode == "clone" else "qwen3"
        self._worker = worker_client
        self._model_id = model_id
        self._device = device
        self._dtype = dtype
        self._chunk_size = max(2, int(chunk_size or 6))
        self._sample_rate = 24000

    @property
    def is_loaded(self) -> bool:
        return self._worker.active_mode == self._mode

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    def list_voices(self) -> list[dict[str, str]]:
        source = QWEN3_CLONE_VOICES if self._mode == "clone" else QWEN3_CUSTOM_VOICES
        return [dict(item) for item in source]

    def warmup(self) -> dict[str, Any]:
        resp = self._worker.request(
            "warmup",
            mode=self._mode,
            model_id=self._model_id,
            device=self._device,
            dtype=self._dtype,
            chunk_size=self._chunk_size,
        )
        self._sample_rate = int(resp.get("sample_rate") or 24000)
        return {
            "engine": self.engine_id,
            "loaded": True,
            "sample_rate": self._sample_rate,
            "model_id": self._model_id,
            "mode": self._mode,
        }

    def synthesize_waveform(
        self,
        text: str,
        *,
        voice_id: str = "sohee",
        lang: str = "ko",
        speed: float = 1.05,
        steps: int = 5,
        ref_audio_path: Optional[str] = None,
        ref_text: str = "",
        ref_cache_key: str = "",
        speaker_gender: str = "",
        instruct: Optional[str] = None,
        defer_time_stretch: bool = False,
    ) -> tuple[np.ndarray, int]:
        q_lang = _map_qwen_language(lang)
        del steps  # Faster-Qwen3-TTS는 diffusion steps 미사용

        if self._mode == "clone":
            if ref_audio_path and Path(ref_audio_path).is_file():
                resp = self._worker.request(
                    "synth_clone",
                    model_id=self._model_id,
                    device=self._device,
                    dtype=self._dtype,
                    chunk_size=self._chunk_size,
                    text=text,
                    language=q_lang,
                    ref_audio=str(ref_audio_path),
                    ref_text=str(ref_text or ""),
                    ref_cache_key=str(ref_cache_key or ref_audio_path),
                    xvec_only=True,
                    instruct=instruct or "",
                )
            else:
                # 참조 클립이 아직 준비되지 않은 미리듣기/초기 구간은 성별 맞춤 CustomVoice로 안전 폴백
                fallback_spk = "ryan" if str(speaker_gender).strip().lower() == "male" else "sohee"
                resp = self._worker.request(
                    "synth_custom",
                    device=self._device,
                    dtype=self._dtype,
                    chunk_size=self._chunk_size,
                    text=text,
                    speaker=fallback_spk,
                    language=q_lang,
                    instruct=instruct or "",
                )
        else:
            valid_ids = {v["id"] for v in QWEN3_CUSTOM_VOICES}
            clean_voice = str(voice_id or "").strip().lower()
            if clean_voice not in valid_ids:
                clean_voice = "ryan" if str(speaker_gender).strip().lower() == "male" else "sohee"
            resp = self._worker.request(
                "synth_custom",
                model_id=self._model_id,
                device=self._device,
                dtype=self._dtype,
                chunk_size=self._chunk_size,
                text=text,
                speaker=clean_voice,
                language=q_lang,
                instruct=instruct or "",
            )

        wav_b64 = resp.get("wav_b64")
        if not wav_b64:
            raise RuntimeError("Qwen3-TTS 워커가 오디오 데이터를 반환하지 않았습니다.")
        wav, sr = _decode_wav_b64(str(wav_b64))
        self._sample_rate = sr

        spd = 1.0 if defer_time_stretch else float(speed or 1.0)
        if abs(spd - 1.0) > 0.02 and wav.size > 0:
            wav = wsola_time_stretch(wav, sr, spd)
        return wav, sr

    def unload(self) -> None:
        # 반대 모드(custom/clone)가 활성 중일 수 있으므로 현재 모드가 활성 중이거나 종료 요청 시 해제
        self._worker.unload()
