"""격리된 venv(qwen_tts_venv)에서 실행되는 Faster-Qwen3-TTS 0.6B 상주 GPU 워커."""

from __future__ import annotations

import base64
import gc
import io
import json
import os
import sys
import tempfile
import traceback
import zlib
from collections import OrderedDict
from typing import Any

# HuggingFace / PyTorch 로그가 stdout JSON IPC 채널을 오염시키지 않도록 리다이렉트
_IPC_OUT = sys.stdout
sys.stdout = sys.stderr
for _stream in (sys.stdin, _IPC_OUT, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
import torch  # noqa: E402
from faster_qwen3_tts import FasterQwen3TTS  # noqa: E402


class _WorkerState:
    def __init__(self) -> None:
        self.model: Any = None
        self.loaded_mode: str = ""
        self.loaded_model_id: str = ""
        self.loaded_device: str = ""
        self.loaded_dtype: str = ""
        self.chunk_size: int = 6
        self.prompt_cache: OrderedDict[tuple[Any, ...], Any] = OrderedDict()

    def unload(self) -> None:
        self.prompt_cache.clear()
        if self.model is not None:
            try:
                del self.model
            except Exception:
                pass
            self.model = None
        self.loaded_mode = ""
        self.loaded_model_id = ""
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    def ensure_loaded(
        self,
        *,
        mode: str,
        model_id: str,
        device: str,
        dtype: str,
        chunk_size: int = 6,
    ) -> bool:
        """요청된 모드(custom/clone) 모델을 로드합니다. 새로 로드했으면 True를 반환합니다."""
        clean_mode = "clone" if mode == "clone" else "custom"
        if (
            self.model is not None
            and self.loaded_mode == clean_mode
            and self.loaded_model_id == model_id
            and self.loaded_device == device
            and self.loaded_dtype == dtype
        ):
            self.chunk_size = max(2, int(chunk_size or 6))
            return False

        # 다른 체크포인트(CustomVoice <-> Base)가 VRAM을 점유 중이면 먼저 완전 해제
        if self.model is not None:
            self.unload()

        torch_dtype = torch.bfloat16 if str(dtype).lower() in ("bf16", "bfloat16") else torch.float16
        if str(device).startswith("cpu"):
            torch_dtype = torch.float32

        resolved_model_path = _resolve_local_model_path(model_id)
        self.model = FasterQwen3TTS.from_pretrained(
            resolved_model_path,
            device=device,
            dtype=torch_dtype,
        )
        self.loaded_mode = clean_mode
        self.loaded_model_id = model_id
        self.loaded_device = device
        self.loaded_dtype = dtype
        self.chunk_size = max(2, int(chunk_size or 6))

        # 첫 추론 지연 방지용 CUDA Graph 웜업
        self._warmup_model(clean_mode)
        return True

    def _warmup_model(self, mode: str) -> None:
        if mode == "custom":
            try:
                self.model.generate_custom_voice(
                    text="안녕하세요.",
                    speaker="sohee",
                    language="Korean",
                    non_streaming_mode=True,
                )
            except Exception as exc:
                print(f"[qwen3_worker] custom warmup warning: {exc}", file=sys.stderr, flush=True)
            return

        # Base(원음 클론) 모델도 1.2초 무음+미약한 톤 더미 참조음으로 CUDA Graph를 사전 캡처
        try:
            sr = 16000
            t = np.linspace(0.0, 1.2, int(1.2 * sr), endpoint=False, dtype=np.float32)
            dummy = (0.04 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tmp_wav = tf.name
            try:
                sf.write(tmp_wav, dummy, sr)
                self.model.generate_voice_clone(
                    text="안녕하세요.",
                    language="Korean",
                    ref_audio=tmp_wav,
                    ref_text="Hello there.",
                    xvec_only=True,
                    non_streaming_mode=True,
                )
            finally:
                try:
                    os.unlink(tmp_wav)
                except OSError:
                    pass
        except Exception as exc:
            print(f"[qwen3_worker] clone warmup warning: {exc}", file=sys.stderr, flush=True)

    def get_or_create_prompt(
        self,
        *,
        ref_audio: str,
        ref_text: str,
        xvec_only: bool,
        ref_cache_key: str,
    ) -> Any:
        key = (str(ref_cache_key or ref_audio), str(ref_audio), str(ref_text or ""), bool(xvec_only))
        cached = self.prompt_cache.get(key)
        if cached is not None:
            self.prompt_cache.move_to_end(key)
            return cached

        prompt_items = self.model.model.create_voice_clone_prompt(
            ref_audio=str(ref_audio),
            ref_text=str(ref_text or ""),
            x_vector_only_mode=bool(xvec_only),
        )
        self.prompt_cache[key] = prompt_items
        while len(self.prompt_cache) > 32:
            self.prompt_cache.popitem(last=False)
        return prompt_items


def _find_cached_snapshot_dir(cache_root: str | None, repo_id: str) -> str | None:
    """HF hub cache 디렉터리에서 실제 스냅샷(config.json 보유)을 직접 탐색합니다."""
    if not cache_root or "/" not in repo_id:
        return None
    repo_dir = os.path.join(cache_root, "models--" + repo_id.replace("/", "--"))
    snapshots_dir = os.path.join(repo_dir, "snapshots")
    if not os.path.isdir(snapshots_dir):
        return None
    ref_main = os.path.join(repo_dir, "refs", "main")
    candidates: list[str] = []
    if os.path.isfile(ref_main):
        try:
            with open(ref_main, "r", encoding="utf-8") as fh:
                commit = fh.read().strip()
            if commit:
                candidates.append(os.path.join(snapshots_dir, commit))
        except OSError:
            pass
    try:
        for name in sorted(os.listdir(snapshots_dir)):
            full = os.path.join(snapshots_dir, name)
            if full not in candidates:
                candidates.append(full)
    except OSError:
        return None
    for cand in candidates:
        if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "config.json")):
            return cand
    return None


def _resolve_local_model_path(model_id: str) -> str:
    """로컬 모델 저장소(data/models) 또는 HF 캐시에 존재하는 모델이면 로컬 스냅샷 경로를 즉시 반환합니다."""
    clean = str(model_id or "").strip()
    if not clean or os.path.isdir(clean):
        return clean
    cache_roots: list[str] = []
    for cand in (
        os.environ.get("SNAPPLAYER_MODELS_DIR"),
        os.environ.get("HF_HUB_CACHE"),
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "data", "models"),
        os.path.expanduser("~/.cache/huggingface/hub"),
    ):
        if cand:
            norm = os.path.abspath(cand)
            if os.path.isdir(norm) and norm not in cache_roots:
                cache_roots.append(norm)

    for root in cache_roots:
        hit = _find_cached_snapshot_dir(root, clean)
        if hit:
            return hit

    try:
        from huggingface_hub import snapshot_download

        for root in cache_roots or [None]:
            try:
                local_dir = snapshot_download(repo_id=clean, cache_dir=root, local_files_only=True)
                if local_dir and os.path.isdir(local_dir):
                    return str(local_dir)
            except Exception:
                pass
    except Exception:
        pass
    return clean


def _coerce_text(val: Any) -> str:
    if isinstance(val, (list, tuple)):
        return " ".join(str(x).strip() for x in val if x is not None and str(x).strip()).strip()
    if val is None:
        return ""
    return str(val).strip()


def _safe_max_new_tokens(text: str) -> int:
    # 12Hz 코덱(초당 12프레임) 기준 한국어 자막 1문장(최대 280자) 폭주 방지 상한선
    return max(96, min(420, int(len(text or "") * 5) + 64))


def _audio_to_b64(audio: Any, sample_rate: int) -> str:
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak > 0.98:
        arr = arr * (0.98 / peak)
    buf = io.BytesIO()
    sf.write(buf, arr, int(sample_rate), format="WAV", subtype="PCM_16")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _send(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False)
    _IPC_OUT.write(line + "\n")
    _IPC_OUT.flush()


def main() -> int:
    state = _WorkerState()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req_id: Any = None
        try:
            req = json.loads(line)
            req_id = req.get("id")
            cmd = str(req.get("cmd") or "").strip().lower()

            if cmd == "ping":
                _send({"id": req_id, "ok": True, "pid": os.getpid()})

            elif cmd == "warmup":
                newly_loaded = state.ensure_loaded(
                    mode=str(req.get("mode") or "custom"),
                    model_id=str(req.get("model_id") or "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"),
                    device=str(req.get("device") or "cuda:0"),
                    dtype=str(req.get("dtype") or "bfloat16"),
                    chunk_size=int(req.get("chunk_size") or 6),
                )
                _send(
                    {
                        "id": req_id,
                        "ok": True,
                        "mode": state.loaded_mode,
                        "newly_loaded": newly_loaded,
                        "sample_rate": 24000,
                    }
                )

            elif cmd == "synth_custom":
                state.ensure_loaded(
                    mode="custom",
                    model_id=str(req.get("model_id") or "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"),
                    device=str(req.get("device") or "cuda:0"),
                    dtype=str(req.get("dtype") or "bfloat16"),
                    chunk_size=int(req.get("chunk_size") or 6),
                )
                text_arg = _coerce_text(req.get("text"))
                if not text_arg:
                    raise ValueError("합성할 텍스트가 비어 있습니다.")
                speaker = _coerce_text(req.get("speaker") or "sohee").lower() or "sohee"
                language = _coerce_text(req.get("language") or "Korean") or "Korean"
                raw_instruct = _coerce_text(req.get("instruct"))
                instruct = raw_instruct or None
                max_tokens = _safe_max_new_tokens(text_arg)
                audio_list, sr = state.model.generate_custom_voice(
                    text=text_arg,
                    speaker=speaker,
                    language=language,
                    instruct=instruct,
                    max_new_tokens=max_tokens,
                    non_streaming_mode=True,
                )
                wav_b64 = _audio_to_b64(audio_list[0], sr)
                _send({"id": req_id, "ok": True, "sample_rate": int(sr), "wav_b64": wav_b64})

            elif cmd == "synth_clone":
                state.ensure_loaded(
                    mode="clone",
                    model_id=str(req.get("model_id") or "Qwen/Qwen3-TTS-12Hz-0.6B-Base"),
                    device=str(req.get("device") or "cuda:0"),
                    dtype=str(req.get("dtype") or "bfloat16"),
                    chunk_size=int(req.get("chunk_size") or 6),
                )
                ref_audio = str(req.get("ref_audio") or "").strip()
                ref_text = str(req.get("ref_text") or "").strip()
                # 실시간 이종언어(영/일->한) 더빙은 음소 간섭/정렬 불일치 폭주를 막기 위해 xvec_only 기본 권장
                xvec_only = bool(req.get("xvec_only", True)) or not ref_text
                ref_cache_key = str(req.get("ref_cache_key") or ref_audio)
                if not ref_audio or not os.path.isfile(ref_audio):
                    raise FileNotFoundError(f"음색 참조 오디오 파일을 찾을 수 없습니다: {ref_audio}")

                prompt_items = state.get_or_create_prompt(
                    ref_audio=ref_audio,
                    ref_text="" if xvec_only else ref_text,
                    xvec_only=xvec_only,
                    ref_cache_key=ref_cache_key,
                )
                text_arg = _coerce_text(req.get("text"))
                if not text_arg:
                    raise ValueError("합성할 텍스트가 비어 있습니다.")
                max_tokens = _safe_max_new_tokens(text_arg)
                # 동일 화자 클러스터 내 문장별 미세 음색 튐(drift) 방지를 위해 참조 키 고정 시드 + 결정적(greedy) 디코딩 기본 적용
                clone_seed = (zlib.crc32(ref_cache_key.encode("utf-8")) & 0x7FFFFFFF) or 202604
                torch.manual_seed(clone_seed)
                if torch.cuda.is_available():
                    torch.cuda.manual_seed_all(clone_seed)
                do_sample = bool(req.get("do_sample", False))
                clone_instruct = _coerce_text(req.get("instruct")) or None
                gen_kwargs: dict[str, Any] = {
                    "do_sample": do_sample,
                    "repetition_penalty": float(req.get("repetition_penalty", 1.08)),
                    "non_streaming_mode": True,
                }
                if clone_instruct:
                    gen_kwargs["instruct"] = clone_instruct
                if do_sample:
                    gen_kwargs["temperature"] = float(req.get("temperature", 0.45))
                    gen_kwargs["top_k"] = int(req.get("top_k", 16))
                    gen_kwargs["top_p"] = float(req.get("top_p", 0.9))
                audio_list, sr = state.model.generate_voice_clone(
                    text=text_arg,
                    language=_coerce_text(req.get("language") or "Korean") or "Korean",
                    ref_audio=None,
                    ref_text="" if xvec_only else ref_text,
                    xvec_only=xvec_only,
                    voice_clone_prompt=prompt_items,
                    max_new_tokens=max_tokens,
                    **gen_kwargs,
                )
                wav_b64 = _audio_to_b64(audio_list[0], sr)
                _send({"id": req_id, "ok": True, "sample_rate": int(sr), "wav_b64": wav_b64})

            elif cmd == "unload":
                state.unload()
                _send({"id": req_id, "ok": True})

            elif cmd == "shutdown":
                state.unload()
                _send({"id": req_id, "ok": True})
                return 0

            else:
                _send({"id": req_id, "ok": False, "error": f"지원하지 않는 명령입니다: {cmd}"})
        except Exception as exc:
            tb = traceback.format_exc()
            print(f"[qwen3_worker] error (cmd={req.get('cmd') if isinstance(locals().get('req'), dict) else '?'}): {tb}", file=sys.stderr, flush=True)
            _send({"id": req_id, "ok": False, "error": str(exc)})
    state.unload()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
