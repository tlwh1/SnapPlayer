"""llama.cpp CUDA(llama-server) + GGUF Q4_K_M 기반 초고속 로컬 GPU 문맥 번역 어댑터.

RTX 4080 등 로컬 GPU에서 FlashAttention(-fa) + q8_0 KV 캐시 + Continuous Batching(-np 4)으로
기존 Transformers + bitsandbytes 대비 10배 수준으로 병렬 한국어 자막 번역을 가속하며,
직전 대사 문맥(context_before)과 Gemma-3 12B 특유의 자연스러운 구어체·반말/존댓말 톤을 그대로 유지합니다.
"""

from __future__ import annotations

import atexit
import concurrent.futures
import inspect
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

from config import LANGUAGE_MAP
from core.domain.interfaces import TranslatorInterface
from core.infra.translation.local_llm_adapter import LocalLlmTranslator
from core.infra.translation.prompt_utils import (
    build_json_dubbing_condense_messages,
    build_json_reflection_messages,
    build_json_translation_messages,
    build_numbered_dubbing_condense_messages,
    build_numbered_reflection_messages,
    build_subtitle_json_schema,
    build_translategemma_translation_messages,
    detect_context_echo_or_shift,
    is_lightweight_translation_model,
    is_translategemma_model,
    parse_json_translation_output,
    parse_numbered_output,
    resolve_llm_language_name,
    sanitize_translated_subtitle_text,
    clean_translation_response,
    TranslationResponseError,
)
from core.infra.managed_process import assign_to_process_job
from core.logger import get_logger
from core.runtime_env import release_cuda_memory, select_device


logger = get_logger("substream.translator.llama_cpp")

DEFAULT_GGUF_REPO = "IndexTeam/Index-Translate-9B-GGUF"
DEFAULT_GGUF_FILENAME = "Index-Translate-9B.Q4_K_M.gguf"

_LLAMA_CPP_RELEASE_TAG = "b12340"
_LLAMA_CPP_WIN_CUDA_ASSETS = (
    (
        "cudart",
        f"https://github.com/ggml-org/llama.cpp/releases/download/{_LLAMA_CPP_RELEASE_TAG}/cudart-llama-bin-win-cuda-12.4-x64.zip",
    ),
    (
        "llama",
        f"https://github.com/ggml-org/llama.cpp/releases/download/{_LLAMA_CPP_RELEASE_TAG}/llama-{_LLAMA_CPP_RELEASE_TAG}-bin-win-cuda-12.4-x64.zip",
    ),
)

_ACTIVE_PROCS: list["LlamaCppTranslator"] = []
_ACTIVE_PROCS_LOCK = threading.Lock()


def _cleanup_all_servers() -> None:
    with _ACTIVE_PROCS_LOCK:
        instances = list(_ACTIVE_PROCS)
    for inst in instances:
        try:
            inst.unload()
        except Exception:
            pass


atexit.register(_cleanup_all_servers)


class _TranslationCapacityError(TranslationResponseError):
    """The prompt or its translation needs a smaller group to fit a slot."""


class _TranslationOutputLimitError(_TranslationCapacityError):
    """Generation stopped before the translation was complete."""


class _JsonSchemaUnsupportedError(RuntimeError):
    """llama-server가 response_format JSON Schema를 지원하지 않거나 거부했습니다."""


class _SchemaPatternUnsupportedError(_JsonSchemaUnsupportedError):
    """llama-server가 JSON Schema string pattern 제약을 지원하지 않아 무제약 스키마로 폴백해야 합니다."""


class _ResponseFormatRetryError(TranslationResponseError):
    """단일 요청에서 llama-server 구조화 출력 파서(peg-native 등)가 실패해 일반 모드로 재시도해야 합니다."""


_GGUF_FILENAME_BY_REPO: dict[str, str] = {
    "unsloth/gemma-3-12b-it-GGUF": "gemma-3-12b-it-Q4_K_M.gguf",
    "unsloth/Qwen3-4B-Instruct-2507-GGUF": "Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
    "bullerwins/translategemma-12b-it-GGUF": "translategemma-12b-it-Q4_K_M.gguf",
    "17slever17/translate-gemma-4-sub-e2b-GGUF": "translate_gemma4_sub-E2B-Q4_K_XL.gguf",
    "IndexTeam/Index-Translate-9B-GGUF": "Index-Translate-9B.Q4_K_M.gguf",
    "mradermacher/translategemma-4b-it-GGUF": "translategemma-4b-it.Q4_K_M.gguf",
}


def _find_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def infer_gguf_filename(model_name: str, explicit_filename: Optional[str] = None) -> str:
    """저장소 ID에 대응하는 GGUF 파일명을 결정합니다."""
    if explicit_filename:
        return explicit_filename
    cleaned = (model_name or "").strip()
    mapped = _GGUF_FILENAME_BY_REPO.get(cleaned)
    if mapped:
        return mapped
    low = cleaned.lower()
    if "index-translate-9b" in low:
        return "Index-Translate-9B.Q4_K_M.gguf"
    if "translategemma-12b" in low:
        return "translategemma-12b-it-Q4_K_M.gguf"
    if "translategemma-4b" in low:
        return "translategemma-4b-it.Q4_K_M.gguf"
    if low.endswith(".gguf"):
        return Path(cleaned).name
    return DEFAULT_GGUF_FILENAME


class LlamaCppTranslator(TranslatorInterface):
    """내부 llama-server.exe(CUDA GGUF) 프로세스를 관리하는 고속 병렬 번역 어댑터."""

    translator_id = "llm_local"

    @property
    def is_loaded(self) -> bool:
        """내부 llama-server 프로세스가 기동되어 실행 중인지 반환합니다."""
        return self._proc is not None and self._proc.poll() is None

    def __init__(
        self,
        model_name: str = DEFAULT_GGUF_REPO,
        *,
        gguf_filename: Optional[str] = None,
        device: str = "cuda",
        cache_dir: Optional[Path] = None,
        runtime_dir: Optional[Path] = None,
        group_size: int = 1,
        parallel_groups: int = 4,
        ctx_per_slot: int = 2048,
        timeout_sec: float = 90.0,
        fit_target_mb: int = 2048,
        gpu_layers: Optional[int] = None,
        runtime_profile_fn: Optional[Callable[[], Optional[dict[str, Any]]]] = None,
        prefer_plain_numbered: bool = False,
    ) -> None:
        self._model_name = model_name
        self._gguf_filename = infer_gguf_filename(model_name, gguf_filename)
        self._device_req = device
        self._cache_dir = cache_dir
        self._runtime_dir = runtime_dir
        self._group_size = max(1, int(group_size))
        self._parallel_groups = max(1, int(parallel_groups))
        self._ctx_per_slot = max(512, int(ctx_per_slot))
        self._timeout_sec = max(15.0, float(timeout_sec))
        self._fit_target_mb = max(512, int(fit_target_mb))
        self._gpu_layers = int(gpu_layers) if gpu_layers is not None else None
        self._runtime_profile_fn = runtime_profile_fn

        self._active_parallel_groups: int = self._parallel_groups
        self._active_ctx_per_slot: int = self._ctx_per_slot
        self._active_fit_target_mb: int = self._fit_target_mb
        self._active_gpu_layers: Optional[int] = self._gpu_layers
        self._active_hybrid_mode: bool = False

        self._proc: Optional[subprocess.Popen[str]] = None
        self._port: Optional[int] = None
        self._base_url: Optional[str] = None
        self._client: Optional[httpx.Client] = None
        self._loaded_key: Optional[tuple[str, str]] = None
        self._json_schema_supported: bool = not bool(prefer_plain_numbered)
        self._schema_pattern_supported: bool = True
        self._peg_retry_failures: int = 0
        self._state_lock = threading.RLock()
        self._translate_lock = threading.RLock()

        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS.append(self)

    @property
    def is_hybrid_offload_active(self) -> bool:
        """현재 기동 중인 서버가 VRAM 절약용 하이브리드 RAM 오프로드 모드인지 반환합니다."""
        return self.is_loaded and bool(self._active_hybrid_mode)

    def _resolve_launch_profile(self, device: str) -> tuple[int, int, int, Optional[int], bool]:
        """실행 시점의 GPU/RAM 가용성 프로파일(슬롯, 컨텍스트, fit-target, gpu-layers)을 산출합니다."""
        eff_parallel = self._parallel_groups
        eff_ctx = self._ctx_per_slot
        eff_fit = self._fit_target_mb
        eff_ngl = self._gpu_layers
        is_hybrid = bool(eff_ngl is not None)

        if device == "cuda" and self._runtime_profile_fn is not None:
            try:
                prof = self._runtime_profile_fn() or {}
            except Exception as exc:
                logger.debug("동적 번역 프로파일 조회 실패(기본값 유지): %s", exc)
                prof = {}
            if isinstance(prof, dict) and prof:
                if prof.get("parallel_groups") is not None:
                    eff_parallel = max(1, min(eff_parallel, int(prof["parallel_groups"])))
                if prof.get("ctx_per_slot") is not None:
                    eff_ctx = max(512, min(eff_ctx, int(prof["ctx_per_slot"])))
                if prof.get("fit_target_mb") is not None:
                    eff_fit = max(512, int(prof["fit_target_mb"]))
                if "gpu_layers" in prof and prof["gpu_layers"] is not None:
                    eff_ngl = max(0, int(prof["gpu_layers"]))
                if prof.get("hybrid_mode"):
                    is_hybrid = True
        return eff_parallel, eff_ctx, eff_fit, eff_ngl, is_hybrid

    def reconfigure_for_vram_headroom(self) -> bool:
        """Qwen3 GPU 더빙 공존을 위해 풀 VRAM 모드 서버를 안전하게 내려 하이브리드 재기동을 준비합니다."""
        if not self.is_loaded or self._active_hybrid_mode:
            return False
        if self._runtime_profile_fn is None:
            return False
        with self._translate_lock:
            if not self.is_loaded or self._active_hybrid_mode:
                return False
            logger.info(
                "Qwen3 GPU 더빙 공존 VRAM 확보를 위해 Gemma-3 번역 서버를 하이브리드 RAM 오프로드 대기 상태로 전환합니다."
            )
            self.unload()
            return True

    @property
    def _model(self) -> Optional[object]:
        """라이브 서비스의 로드 여부 UI 표시 호환을 위해 실행 중인 서버 핸들을 노출합니다."""
        proc = self._proc
        if proc is not None and proc.poll() is None:
            return proc
        return None

    def _ensure_runtime_binary(self) -> Path:
        exe_name = "llama-server.exe" if sys.platform.startswith("win") else "llama-server"
        if self._runtime_dir is not None:
            candidate = self._runtime_dir / exe_name
            if candidate.is_file():
                return candidate

        which_hit = shutil.which(exe_name)
        if which_hit:
            return Path(which_hit)

        if self._runtime_dir is None or not sys.platform.startswith("win"):
            raise FileNotFoundError(
                f"llama.cpp 실행 바이너리({exe_name})를 찾을 수 없습니다."
            )

        self._runtime_dir.mkdir(parents=True, exist_ok=True)
        logger.info("llama.cpp Windows CUDA(%s) 바이너리 자동 설치 중: %s", _LLAMA_CPP_RELEASE_TAG, self._runtime_dir)
        with httpx.Client(follow_redirects=True, timeout=180.0) as dl_client:
            for tag, url in _LLAMA_CPP_WIN_CUDA_ASSETS:
                zpath = self._runtime_dir / f"{tag}.zip"
                with dl_client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    with zpath.open("wb") as fp:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                            fp.write(chunk)
                with zipfile.ZipFile(zpath, "r") as zf:
                    for member in zf.namelist():
                        base = Path(member).name
                        if not base:
                            continue
                        target = self._runtime_dir / base
                        with zf.open(member) as src, target.open("wb") as dst:
                            shutil.copyfileobj(src, dst)
                zpath.unlink(missing_ok=True)

        exe_path = self._runtime_dir / exe_name
        if not exe_path.is_file():
            raise FileNotFoundError(f"llama-server 설치 후 바이너리가 존재하지 않습니다: {exe_path}")
        return exe_path

    def _resolve_gguf_path(self) -> Path:
        direct = Path(self._model_name)
        if direct.is_file():
            return direct

        from huggingface_hub import hf_hub_download

        cache_str = str(self._cache_dir) if self._cache_dir else None
        try:
            local_hit = hf_hub_download(
                repo_id=self._model_name,
                filename=self._gguf_filename,
                cache_dir=cache_str,
                local_files_only=True,
            )
            return Path(local_hit)
        except Exception:
            logger.info(
                "GGUF 모델 다운로드 중: repo=%s, file=%s",
                self._model_name,
                self._gguf_filename,
            )
            downloaded = hf_hub_download(
                repo_id=self._model_name,
                filename=self._gguf_filename,
                cache_dir=cache_str,
                local_files_only=False,
            )
            return Path(downloaded)

    def _ensure_started(self, *, allow_cpu_fallback: bool = True) -> tuple[httpx.Client, str]:
        with self._state_lock:
            resolved_device = select_device(self._device_req)
            key = (self._model_name, resolved_device)

            if (
                self._proc is not None
                and self._proc.poll() is None
                and self._client is not None
                and self._base_url is not None
                and self._loaded_key == key
            ):
                return self._client, self._base_url

            self.unload()

            exe_path = self._ensure_runtime_binary()
            gguf_path = self._resolve_gguf_path()
            try:
                result = self._start_server(exe_path, gguf_path, resolved_device)
            except RuntimeError as exc:
                # VRAM can change after llama.cpp's fit pass (ASR/other apps share it).
                # Retrying the same full-GPU allocation cannot recover from this.
                message = str(exc).lower()
                if not allow_cpu_fallback or resolved_device != "cuda" or not any(
                    token in message
                    for token in ("out of memory", "cudamalloc", "unable to allocate cuda", "failed to allocate cuda")
                ):
                    raise
                logger.warning("번역 모델 GPU 메모리 부족 -> CPU로 안전 재시도합니다.")
                result = self._start_server(exe_path, gguf_path, "cpu")
            self._loaded_key = key
            return result

    def _start_server(self, exe_path: Path, gguf_path: Path, device: str) -> tuple[httpx.Client, str]:
        if (
            os.environ.get("PYTEST_CURRENT_TEST")
            and os.environ.get("SNAPPLAYER_ALLOW_LIVE_LLAMA_TEST") != "1"
            and getattr(subprocess.Popen, "__module__", "") == "subprocess"
        ):
            raise RuntimeError(
                "pytest 환경에서는 모킹 없이 실제 llama-server 프로세스를 기동할 수 없습니다 "
                "(실측 시 SNAPPLAYER_ALLOW_LIVE_LLAMA_TEST=1 설정)."
            )
        port = _find_free_loopback_port()
        eff_parallel, eff_ctx, eff_fit, eff_ngl, is_hybrid = self._resolve_launch_profile(device)
        total_ctx = eff_ctx * eff_parallel
        if device != "cuda":
            ngl = "0"
        elif eff_ngl is not None:
            ngl = str(eff_ngl)
        else:
            ngl = "auto"

        self._active_parallel_groups = eff_parallel
        self._active_ctx_per_slot = eff_ctx
        self._active_fit_target_mb = eff_fit
        self._active_gpu_layers = eff_ngl
        self._active_hybrid_mode = bool(device == "cuda" and is_hybrid)
        self._peg_retry_failures = 0

        cmd = [
            str(exe_path),
            "-m",
            str(gguf_path),
            "-ngl",
            ngl,
            "--fit",
            "on",
            "--fit-target",
            str(eff_fit),
            "-fa",
            "on",
            "-ctk",
            "q8_0",
            "-ctv",
            "q8_0",
            "-np",
            str(eff_parallel),
            "-c",
            str(total_ctx),
            "-b",
            "2048" if (device == "cuda" and not is_hybrid) else "1024",
            "-ub",
            "1024" if (device == "cuda" and not is_hybrid) else "512",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-webui",
        ]
        low_model_ref = f"{self._model_name} {gguf_path.name}".lower()
        if "translate-gemma-4-sub-e2b" in low_model_ref:
            # E2B can spend its short output budget on a reasoning preamble unless disabled.
            cmd.extend(["--reasoning", "off", "--reasoning-budget", "0"])
        elif "index-translate" in low_model_ref:
            # Index-Translate(Qwen3.5) 템플릿은 enable_thinking=false가 없으면 <think> 토큰을 생성함
            cmd.extend([
                "--reasoning",
                "off",
                "--reasoning-budget",
                "0",
                "--chat-template-kwargs",
                '{"enable_thinking":false}',
            ])
        if device == "cpu":
            cmd.extend(["--device", "none", "--no-op-offload"])

        env = os.environ.copy()
        env["PATH"] = str(exe_path.parent) + os.pathsep + env.get("PATH", "")

        log_path = exe_path.parent / f"llama-server-{port}.log"
        log_fp = log_path.open("w", encoding="utf-8", errors="replace")
        popen_kwargs: dict[str, object] = {
            "stdout": log_fp,
            "stderr": subprocess.STDOUT,
            "env": env,
        }
        if sys.platform.startswith("win"):
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        logger.info(
            "llama.cpp 번역 서버 시작: model=%s, device=%s, gpu_layers=%s, fit_target=%d, np=%d, c=%d%s",
            gguf_path.name,
            device,
            ngl,
            eff_fit,
            eff_parallel,
            total_ctx,
            " [RAM 하이브리드 공존]" if self._active_hybrid_mode else "",
        )
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)  # type: ignore[arg-type]
        finally:
            log_fp.close()

        base_url = f"http://127.0.0.1:{port}"
        client = httpx.Client(
            timeout=max(self._timeout_sec, 180.0) if device == "cpu" else self._timeout_sec,
            limits=httpx.Limits(
                max_connections=max(8, eff_parallel * 2),
                max_keepalive_connections=max(8, eff_parallel * 2),
            ),
        )

        deadline = time.monotonic() + 90.0
        ready = False
        try:
            assign_to_process_job(proc)
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    tail = ""
                    try:
                        tail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
                    except OSError:
                        pass
                    raise RuntimeError(
                        f"llama-server 조기 종료(code={proc.returncode}): {tail}"
                    )
                try:
                    resp = client.get(f"{base_url}/health")
                    if resp.status_code == 200:
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.2)
            if not ready:
                raise TimeoutError("llama-server 초기화 시간(90초) 초과")
        except Exception:
            client.close()
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            raise

        self._proc = proc
        self._port = port
        self._base_url = base_url
        self._client = client
        return client, base_url

    def _chat_complete(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        response_format: Optional[dict[str, Any]] = None,
        cache_prompt: bool = True,
        allow_length_finish: bool = False,
        temperature: Optional[float] = None,
    ) -> str:
        eff_temp = 0.05 if temperature is None else max(0.0, min(1.0, float(temperature)))
        payload: dict[str, Any] = {
            "model": self._model_name,
            "messages": messages,
            "temperature": eff_temp,
            "top_k": 20 if eff_temp <= 0.1 else 40,
            "top_p": 0.9,
            "max_tokens": max_tokens,
            "cache_prompt": bool(cache_prompt),
        }
        low_model = (self._model_name or "").lower()
        if "index-translate" in low_model or "translate-gemma-4-sub-e2b" in low_model:
            # reasoning off 모델이 완성 JSON 뒤에 </think>를 토출해 반복 루프에 빠지는 현상 차단
            payload["stop"] = ["</think>", "</thought>"]
        if response_format is not None:
            payload["response_format"] = response_format
        for attempt in range(2):
            client, base_url = self._ensure_started()
            try:
                ctx_limit = max(512, int(self._active_ctx_per_slot or self._ctx_per_slot))
                # 실전 llama-server 기동 시 전체 메시지가 컨텍스트 여유 한도 이내로 명백히 짧으면
                # /apply-template + /tokenize 2회 선행 HTTP 왕복을 생략해 슬롯 지연을 줄입니다.
                approx_chars = sum(len(str(m.get("content") or "")) for m in messages)
                skip_preflight = bool(
                    self._proc is not None
                    and messages
                    and not allow_length_finish
                    and (approx_chars * 1.15 + 160 + max_tokens + 64) <= ctx_limit
                )
                if not skip_preflight:
                    # Count the actual Gemma chat template, including special tokens.
                    # Reserve output space as well: accepting only the input can
                    # silently truncate the last numbered subtitle during generation.
                    template = client.post(f"{base_url}/apply-template", json={
                        "messages": messages, "add_generation_prompt": True,
                    })
                    template.raise_for_status()
                    tokens = client.post(f"{base_url}/tokenize", json={
                        "content": template.json()["prompt"], "add_special": True, "parse_special": True,
                    })
                    tokens.raise_for_status()
                    prompt_tokens = len(tokens.json()["tokens"])
                    available_out = ctx_limit - prompt_tokens - 32
                    if allow_length_finish and available_out >= 320:
                        payload["max_tokens"] = min(max_tokens, available_out)
                    elif available_out >= max(160, int(max_tokens * 0.7)):
                        # 출력 여유 공간이 70%(최소 160토큰) 이상이면 불필요한 이진 분할 대신 max_tokens를 슬롯 여유에 맞춰 클램프
                        payload["max_tokens"] = min(max_tokens, available_out)
                    else:
                        raise _TranslationCapacityError(
                            f"번역 문맥 분할 필요: 입력 {prompt_tokens} + 출력 {max_tokens} > {ctx_limit} 토큰"
                        )

                resp = client.post(f"{base_url}/v1/chat/completions", json=payload)
                if resp.status_code in {400, 413, 422}:
                    detail = resp.text.lower()
                    if "context" in detail and any(word in detail for word in ("exceed", "too long", "too large")):
                        raise _TranslationCapacityError(resp.text)
                    if response_format is not None and any(token in detail for token in ("pattern", "regex")):
                        raise _SchemaPatternUnsupportedError(resp.text)
                    if response_format is not None and any(
                        token in detail for token in ("response_format", "json_schema", "schema", "grammar")
                    ):
                        raise _JsonSchemaUnsupportedError(resp.text)
                if resp.status_code >= 500:
                    detail = resp.text.lower()
                    if response_format is not None and any(
                        token in detail for token in ("peg-native", "peg", "parse", "format", "grammar", "json_schema", "schema")
                    ):
                        raise _ResponseFormatRetryError(resp.text)
                    if attempt == 0:
                        logger.warning("llama-server HTTP %s 일시 오류로 재시도합니다: %s", resp.status_code, resp.text[:200])
                        continue
                    raise TranslationResponseError(f"번역 서버 오류(HTTP {resp.status_code}): {resp.text[:200]}")
                resp.raise_for_status()
                choices = resp.json().get("choices")
                if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                    raise TranslationResponseError("번역 서버가 유효한 응답을 반환하지 않았습니다.")
                choice = choices[0]
                if choice.get("finish_reason") == "length" and not allow_length_finish:
                    raise _TranslationOutputLimitError("번역 출력 토큰 한도에 도달했습니다.")
                message = choice.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                return content.strip() if isinstance(content, str) else ""
            except (httpx.TransportError, RuntimeError) as exc:
                # Request errors (notably context overflow) are not server
                # crashes. Restarting for a 400 also kills other parallel slots.
                replaced_client = self._client is not client
                closed_client = isinstance(exc, RuntimeError) and replaced_client and "client has been closed" in str(exc).lower()
                if attempt or not (isinstance(exc, httpx.TransportError) or closed_client):
                    raise
                with self._state_lock:
                    if self._client is client:
                        logger.warning("llama-server 연결 실패로 서버 재기동 후 재시도합니다: %s", exc)
                        self.unload()

        raise RuntimeError("llama-server 번역 연결 재시도 실패")

    def _build_subtitle_schema(self, expected_count: int, target_lang: str) -> dict[str, Any]:
        return build_subtitle_json_schema(
            expected_count,
            target_lang=target_lang,
            exclude_foreign_cjk=self._schema_pattern_supported,
        )

    def _translate_group(
        self,
        lines: list[str],
        *,
        src_name: str,
        tgt_name: str,
        context_before: Optional[list[str]],
        context_after: Optional[list[str]] = None,
        glossary: Optional[str] = None,
        topic_context: Optional[str] = None,
        src_code: str = "ja",
        tgt_code: str = "ko",
        force_plain: bool = False,
        line_hints: Optional[list[dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        _allow_echo_retry: bool = True,
    ) -> list[str]:
        if not lines:
            return []

        is_tg = is_translategemma_model(self._model_name)
        use_json = (not force_plain) and self._json_schema_supported and (not is_tg or len(lines) > 1)
        if is_tg:
            messages = build_translategemma_translation_messages(
                lines,
                src_name=src_name,
                src_code=src_code,
                tgt_name=tgt_name,
                tgt_code=tgt_code,
                context_before=context_before,
                glossary=glossary,
                use_json=use_json,
                line_hints=line_hints,
            )
        elif use_json:
            messages = build_json_translation_messages(
                lines,
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=context_before,
                context_after=context_after,
                glossary=glossary,
                topic_context=topic_context,
                line_hints=line_hints,
            )
        else:
            messages = LocalLlmTranslator._build_prompt(
                lines,
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=context_before,
                context_after=context_after,
                glossary=glossary,
                topic_context=topic_context,
                line_hints=line_hints,
            )

        schema = self._build_subtitle_schema(len(lines), tgt_code or tgt_name) if use_json else None
        extra_json_tokens = 96 if use_json else 0
        src_char_sum = sum(len(line) for line in lines)
        per_line_tokens = 56 if use_json else 48
        max_tokens = min(
            1024 if use_json else 768,
            max(
                160 + extra_json_tokens,
                len(lines) * per_line_tokens + extra_json_tokens,
                int(src_char_sum * 0.9) + extra_json_tokens,
            ),
        )
        try:
            chat_kwargs: dict[str, Any] = {
                "max_tokens": max_tokens,
                "response_format": schema,
                "cache_prompt": True,
            }
            if temperature is not None:
                chat_kwargs["temperature"] = temperature
            try:
                raw = self._chat_complete(messages, **chat_kwargs)
            except _TranslationOutputLimitError:
                if len(lines) > 1:
                    # 다중 줄 그룹의 출력 한도 초과는 반복/폭주 가능성이 높으므로 토큰 2배 재대기 대신 즉시 이진 분할
                    raise
                # Preserve the complete single utterance before falling back to splitting it.
                retry_kwargs = dict(chat_kwargs)
                retry_kwargs["max_tokens"] = min(2048, max_tokens * 2)
                raw = self._chat_complete(messages, **retry_kwargs)
        except _SchemaPatternUnsupportedError as exc:
            logger.info("llama-server JSON Schema pattern 미지원 감지로 무제약 스키마로 폴백합니다: %s", exc)
            self._schema_pattern_supported = False
            return self._translate_group(
                lines,
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=context_before,
                glossary=glossary,
                src_code=src_code,
                tgt_code=tgt_code,
                force_plain=force_plain,
                line_hints=line_hints,
                temperature=temperature,
                _allow_echo_retry=_allow_echo_retry,
            )
        except _ResponseFormatRetryError as exc:
            with self._state_lock:
                self._peg_retry_failures += 1
                peg_fails = self._peg_retry_failures
                if peg_fails >= 2 and self._json_schema_supported:
                    logger.warning(
                        "llama-server 구조화 출력 파서 오류가 반복(%d회)되어 이후 그룹을 고속 번호 모드로 자동 전환합니다.",
                        peg_fails,
                    )
                    self._json_schema_supported = False
                else:
                    logger.info("llama-server 구조화 출력 파서 오류로 해당 그룹만 일반 모드로 재시도합니다: %s", exc)
            return self._translate_group(
                lines,
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=context_before,
                glossary=glossary,
                src_code=src_code,
                tgt_code=tgt_code,
                force_plain=True,
                line_hints=line_hints,
                temperature=temperature,
                _allow_echo_retry=_allow_echo_retry,
            )
        except _JsonSchemaUnsupportedError as exc:
            logger.info("llama-server JSON Schema 미지원 감지로 번호 모드로 폴백합니다: %s", exc)
            self._json_schema_supported = False
            return self._translate_group(
                lines,
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=context_before,
                glossary=glossary,
                src_code=src_code,
                tgt_code=tgt_code,
                force_plain=True,
                line_hints=line_hints,
                temperature=temperature,
            )
        except _TranslationCapacityError:
            if context_before:
                return self._translate_group(
                    lines,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=None,
                    glossary=glossary,
                    src_code=src_code,
                    tgt_code=tgt_code,
                    force_plain=force_plain,
                    line_hints=line_hints,
                    temperature=temperature,
                )
            if len(lines) == 1:
                # Distil Whisper may return a whole speech paragraph as one
                # segment. Split its text without losing the original row/timing.
                text = lines[0]
                if len(text) < 2:
                    raise
                middle = len(text) // 2
                boundaries = [m.end() for m in re.finditer(r"\s+|[.!?。！？]", text)
                              if len(text) // 4 < m.end() < len(text) * 3 // 4]
                split_at = min(boundaries, key=lambda pos: abs(pos - middle)) if boundaries else middle
                parts = [text[:split_at].strip(), text[split_at:].strip()]
                translated = [self._translate_group(
                    [part],
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=None,
                    glossary=glossary,
                    src_code=src_code,
                    tgt_code=tgt_code,
                    force_plain=force_plain,
                    temperature=temperature,
                )[0] for part in parts if part]
                return [" ".join(translated)]
            logger.info("번역 문맥 한도에 맞춰 %d문장을 분할합니다.", len(lines))
            raw = None  # Use the same ordered split path as malformed output.

        parsed: Optional[list[str]] = None
        if raw is not None:
            if use_json:
                parsed = parse_json_translation_output(raw, len(lines))
            elif is_tg and len(lines) == 1:
                single = sanitize_translated_subtitle_text(re.sub(r"^\s*1[.):]\s*", "", raw.strip()))
                parsed = [single] if single else None
            else:
                parsed = LocalLlmTranslator._parse_numbered_output(raw, len(lines))
        shift_detected = False
        if parsed is not None:
            cleaned_parsed = [clean_translation_response(value) for value in parsed]
            if all(cleaned_parsed):
                if detect_context_echo_or_shift(lines, cleaned_parsed, context_before):
                    if len(lines) > 1:
                        logger.warning("llama.cpp 줄 밀림/문맥 복사 감지(%d줄), 단문 격리 재번역합니다.", len(lines))
                        parsed = None
                        shift_detected = True
                    elif _allow_echo_retry and context_before:
                        logger.warning("llama.cpp 단문 문맥 복사 감지로 직전 문맥 없이 재번역합니다.")
                        return self._translate_group(
                            lines,
                            src_name=src_name,
                            tgt_name=tgt_name,
                            context_before=None,
                            glossary=glossary,
                            src_code=src_code,
                            tgt_code=tgt_code,
                            force_plain=force_plain,
                            line_hints=line_hints,
                            temperature=temperature,
                            _allow_echo_retry=False,
                        )
                    else:
                        return cleaned_parsed
                else:
                    return cleaned_parsed

        if use_json and raw is not None and len(lines) == 1:
            logger.warning("llama.cpp 단문 JSON 파싱 실패로 일반 모드로 재시도합니다.")
            return self._translate_group(
                lines,
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=context_before,
                glossary=glossary,
                src_code=src_code,
                tgt_code=tgt_code,
                force_plain=True,
                line_hints=line_hints,
                temperature=temperature,
            )

        if shift_detected and len(lines) > 2:
            # 줄 밀림이 감지된 3줄 이상 배치는 2줄 중간 분할에서 재밀림/왕복 지연이 생기기 쉬우므로 즉시 1줄 단위로 격리 재번역
            par_groups = max(1, int(self._active_parallel_groups or self._parallel_groups))
            single_items: list[tuple[list[str], list[str], Optional[list[str]], Optional[list[dict[str, Any]]]]] = []
            for idx, ln in enumerate(lines):
                s_ctx = ((context_before or []) + lines[:idx])[-2:]
                s_after = lines[idx + 1 : idx + 2] or (context_after[:1] if context_after else None)
                s_hint = [line_hints[idx]] if (line_hints and len(line_hints) == len(lines)) else None
                single_items.append(([ln], s_ctx, s_after, s_hint))
            if self._proc is not None and par_groups > 1:
                recovered_rows: list[str] = []
                for w_start in range(0, len(single_items), par_groups):
                    recovered_rows.extend(
                        self._translate_wave_parallel(
                            single_items[w_start : w_start + par_groups],
                            src_name=src_name,
                            tgt_name=tgt_name,
                            glossary=glossary,
                            topic_context=topic_context,
                            src_code=src_code,
                            tgt_code=tgt_code,
                            temperature=temperature,
                        )
                    )
                return recovered_rows
            seq_rows: list[str] = []
            for s_lines, s_ctx, s_after, s_hint in single_items:
                seq_rows.extend(
                    self._translate_group(
                        s_lines,
                        src_name=src_name,
                        tgt_name=tgt_name,
                        context_before=s_ctx,
                        context_after=s_after,
                        glossary=glossary,
                        topic_context=topic_context,
                        src_code=src_code,
                        tgt_code=tgt_code,
                        force_plain=force_plain,
                        line_hints=s_hint,
                        temperature=temperature,
                    )
                )
            return seq_rows

        if len(lines) > 1:
            if raw is not None:
                logger.warning("llama.cpp 출력 불일치(%d줄), 분할 재시도합니다.", len(lines))
            mid = len(lines) // 2
            left_hints = line_hints[:mid] if line_hints and len(line_hints) == len(lines) else None
            right_hints = line_hints[mid:] if line_hints and len(line_hints) == len(lines) else None
            left = self._translate_group(
                lines[:mid],
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=context_before,
                context_after=lines[mid : mid + 2],
                glossary=glossary,
                topic_context=topic_context,
                src_code=src_code,
                tgt_code=tgt_code,
                force_plain=force_plain,
                line_hints=left_hints,
                temperature=temperature,
            )
            right_ctx = (
                (context_before or [])
                + [f"{s} => {t}" if (t and t != s) else s for s, t in zip(lines[:mid], left)]
            )[-3:]
            right = self._translate_group(
                lines[mid:],
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=right_ctx,
                context_after=context_after,
                glossary=glossary,
                topic_context=topic_context,
                src_code=src_code,
                tgt_code=tgt_code,
                force_plain=force_plain,
                line_hints=right_hints,
                temperature=temperature,
            )
            return left + right

        # A malformed JSON object must not become subtitle text after stripping braces.
        if raw and raw.lstrip().startswith(("{", "```")):
            raise TranslationResponseError("번역 응답 형식이 올바르지 않습니다.")
        cleaned = clean_translation_response(re.sub(r"^\s*1[.):]\s*", "", raw or ""))
        if cleaned:
            return [cleaned]
        raise TranslationResponseError("번역 응답이 비어 있습니다. 해당 대사를 다시 번역합니다.")

    def _refine_group(
        self,
        source_lines: list[str],
        draft_lines: list[str],
        *,
        src_name: str,
        tgt_name: str,
        context_before: Optional[list[str]],
        context_after: Optional[list[str]] = None,
        glossary: Optional[str] = None,
        topic_context: Optional[str] = None,
        force_plain: bool = False,
        line_hints: Optional[list[dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        _allow_echo_retry: bool = True,
    ) -> list[str]:
        if not source_lines:
            return []
        # 경량(E2B/<=4B) 모델은 다중 줄 SRC+DRAFT+Context 동시 비교 시 줄 밀림이 잦으므로 1줄 단위로 검수합니다.
        if len(source_lines) > 1 and is_lightweight_translation_model(self._model_name):
            raw = None
            parsed = None
            use_json = (not force_plain) and self._json_schema_supported
        else:
            use_json = (not force_plain) and self._json_schema_supported
            if use_json:
                messages = build_json_reflection_messages(
                    source_lines,
                    draft_lines,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=context_before,
                    context_after=context_after,
                    glossary=glossary,
                    topic_context=topic_context,
                    line_hints=line_hints,
                )
                schema = self._build_subtitle_schema(len(source_lines), tgt_name)
                max_tokens = min(1280, max(256, len(source_lines) * 96 + 96, sum(len(line) for line in draft_lines) // 2 + 96))
            else:
                messages = build_numbered_reflection_messages(
                    source_lines,
                    draft_lines,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=context_before,
                    context_after=context_after,
                    glossary=glossary,
                    topic_context=topic_context,
                    line_hints=line_hints,
                )
                schema = None
                max_tokens = min(1024, max(192, len(source_lines) * 96, sum(len(line) for line in draft_lines) // 2))
            try:
                chat_kwargs: dict[str, Any] = {
                    "max_tokens": max_tokens,
                    "response_format": schema,
                    "cache_prompt": True,
                }
                if temperature is not None:
                    chat_kwargs["temperature"] = temperature
                raw = self._chat_complete(messages, **chat_kwargs)
            except _SchemaPatternUnsupportedError as exc:
                logger.info("llama-server Reflection JSON Schema pattern 미지원 감지로 무제약 스키마로 폴백합니다: %s", exc)
                self._schema_pattern_supported = False
                return self._refine_group(
                    source_lines,
                    draft_lines,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=context_before,
                    glossary=glossary,
                    force_plain=force_plain,
                    line_hints=line_hints,
                    temperature=temperature,
                    _allow_echo_retry=_allow_echo_retry,
                )
            except _ResponseFormatRetryError as exc:
                with self._state_lock:
                    self._peg_retry_failures += 1
                    peg_fails = self._peg_retry_failures
                    if peg_fails >= 2 and self._json_schema_supported:
                        logger.warning(
                            "llama-server Reflection 구조화 출력 파서 오류가 반복(%d회)되어 이후 그룹을 고속 번호 모드로 자동 전환합니다.",
                            peg_fails,
                        )
                        self._json_schema_supported = False
                    else:
                        logger.info("llama-server Reflection 구조화 출력 파서 오류로 해당 그룹만 일반 모드로 재시도합니다: %s", exc)
                return self._refine_group(
                    source_lines,
                    draft_lines,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=context_before,
                    glossary=glossary,
                    force_plain=True,
                    line_hints=line_hints,
                    temperature=temperature,
                    _allow_echo_retry=_allow_echo_retry,
                )
            except _JsonSchemaUnsupportedError as exc:
                logger.info("llama-server Reflection JSON Schema 미지원 감지로 번호 모드로 폴백합니다: %s", exc)
                self._json_schema_supported = False
                return self._refine_group(
                    source_lines,
                    draft_lines,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=context_before,
                    glossary=glossary,
                    force_plain=True,
                    line_hints=line_hints,
                    temperature=temperature,
                    _allow_echo_retry=_allow_echo_retry,
                )
            except _TranslationCapacityError:
                if context_before:
                    return self._refine_group(
                        source_lines,
                        draft_lines,
                        src_name=src_name,
                        tgt_name=tgt_name,
                        context_before=None,
                        glossary=glossary,
                        force_plain=force_plain,
                        line_hints=line_hints,
                        temperature=temperature,
                        _allow_echo_retry=_allow_echo_retry,
                    )
                raw = None
            except Exception as exc:
                logger.warning("llama.cpp Reflection 검수 실패(초벌 유지): %s", exc)
                return list(draft_lines)

            parsed = (
                parse_json_translation_output(raw, len(source_lines))
                if (raw is not None and use_json)
                else (parse_numbered_output(raw, len(source_lines)) if raw is not None else None)
            )
            if parsed is not None:
                cleaned_parsed = [clean_translation_response(value) for value in parsed]
                if all(cleaned_parsed):
                    if detect_context_echo_or_shift(source_lines, cleaned_parsed, context_before):
                        if len(source_lines) > 1:
                            logger.warning("llama.cpp Reflection 줄 밀림/중복 감지(%d줄), 분할 검수합니다.", len(source_lines))
                            parsed = None
                        else:
                            logger.warning("llama.cpp Reflection 단문 문맥 복사 감지, 초벌 번역 유지합니다.")
                            return list(draft_lines)
                    elif (
                        len(source_lines) == 1
                        and len(source_lines[0].split()) <= 4
                        and len(source_lines[0]) <= 22
                        and len(cleaned_parsed[0]) >= max(24, int(len(draft_lines[0]) * 2.0))
                    ):
                        logger.warning("llama.cpp Reflection 단문 과대 팽창 감지, 초벌 번역 유지합니다.")
                        return list(draft_lines)
                    else:
                        return cleaned_parsed
                else:
                    parsed = None

        if len(source_lines) > 1:
            mid = len(source_lines) // 2
            left_hints = line_hints[:mid] if line_hints and len(line_hints) == len(source_lines) else None
            right_hints = line_hints[mid:] if line_hints and len(line_hints) == len(source_lines) else None
            left = self._refine_group(
                source_lines[:mid],
                draft_lines[:mid],
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=context_before,
                context_after=source_lines[mid : mid + 2],
                glossary=glossary,
                topic_context=topic_context,
                force_plain=force_plain,
                line_hints=left_hints,
                temperature=temperature,
            )
            right_ctx = (
                (context_before or [])
                + [f"{s} => {t}" if (t and t != s) else s for s, t in zip(source_lines[:mid], left)]
            )[-3:]
            right = self._refine_group(
                source_lines[mid:],
                draft_lines[mid:],
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=right_ctx,
                context_after=context_after,
                glossary=glossary,
                topic_context=topic_context,
                force_plain=force_plain,
                line_hints=right_hints,
                temperature=temperature,
            )
            return left + right

        if raw and not use_json:
            cleaned = re.sub(r"^\s*1[.):]\s*", "", raw.splitlines()[0]).strip()
            if cleaned:
                return [cleaned]
        return list(draft_lines)

    def _run_wave_parallel(
        self,
        wave: list[object],
        worker_fn,
        *,
        on_item_done: Optional[Callable[[int, list[str]], None]] = None,
    ) -> list[str]:
        """병렬 슬롯(-np) 워커들이 동시에 접근하기 전에 서버 기동을 보장하고 웨이브를 실행합니다."""
        self._ensure_started()
        out_map: dict[int, list[str]] = {}
        # The launch profile can reduce slots on the first request, after the wave was built.
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(wave), self._active_parallel_groups)) as pool:
            future_to_idx = {pool.submit(worker_fn, item): idx for idx, item in enumerate(wave)}
            for fut in concurrent.futures.as_completed(future_to_idx):
                idx = future_to_idx[fut]
                res = fut.result()
                out_map[idx] = res
                if on_item_done is not None:
                    on_item_done(idx, res)

        merged: list[str] = []
        for idx in range(len(wave)):
            merged.extend(out_map[idx])
        return merged

    def _translate_wave_parallel(
        self,
        wave: list[tuple[list[str], list[str], Optional[list[str]], Optional[list[dict[str, Any]]]]],
        *,
        src_name: str,
        tgt_name: str,
        glossary: Optional[str] = None,
        topic_context: Optional[str] = None,
        src_code: str = "ja",
        tgt_code: str = "ko",
        temperature: Optional[float] = None,
        on_item_done: Optional[Callable[[int, list[str]], None]] = None,
    ) -> list[str]:
        return self._run_wave_parallel(
            wave,
            lambda item: self._translate_group(
                item[0],
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=item[1],
                context_after=item[2],
                glossary=glossary,
                topic_context=topic_context,
                src_code=src_code,
                tgt_code=tgt_code,
                line_hints=item[3],
                temperature=temperature,
            ),
            on_item_done=on_item_done,
        )

    def warmup(self, *, allow_cpu_fallback: bool = True) -> None:
        """첫 청크 오디오 추출/ASR과 병렬로 llama-server를 사전 기동합니다."""
        with self._state_lock:
            self._ensure_started(allow_cpu_fallback=allow_cpu_fallback)

    @property
    def max_prompt_token_budget(self) -> int:
        """현재 슬롯 컨텍스트 한도를 반환합니다."""
        return max(512, int(self._active_ctx_per_slot or self._ctx_per_slot))

    def complete_chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 384,
        allow_length_finish: bool = True,
        response_format: Optional[dict[str, Any]] = None,
        temperature: Optional[float] = None,
    ) -> str:
        """용어집 추출·요약 등 보조 작업을 위해 단일 채팅 추론을 실행합니다."""
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        eff_format = response_format if (response_format is not None and self._json_schema_supported) else None
        base_kwargs: dict[str, Any] = {
            "max_tokens": max_tokens,
            "allow_length_finish": allow_length_finish,
            "response_format": eff_format,
        }
        if temperature is not None:
            base_kwargs["temperature"] = temperature
        try:
            return self._chat_complete(messages, **base_kwargs)
        except _SchemaPatternUnsupportedError:
            self._schema_pattern_supported = False
            # pattern 제약만 제거하고 JSON Schema 구조 강제는 최대한 유지
            stripped_format = None
            if isinstance(eff_format, dict):
                import copy
                stripped_format = copy.deepcopy(eff_format)
                props = (
                    stripped_format.get("json_schema", {})
                    .get("schema", {})
                    .get("properties", {})
                    .get("translations", {})
                    .get("items", {})
                    .get("properties", {})
                    .get("text")
                )
                if isinstance(props, dict):
                    props.pop("pattern", None)
            try:
                return self._chat_complete(messages, **{**base_kwargs, "response_format": stripped_format})
            except _ResponseFormatRetryError:
                return self._chat_complete(messages, **{**base_kwargs, "response_format": None})
            except _JsonSchemaUnsupportedError:
                self._json_schema_supported = False
                return self._chat_complete(messages, **{**base_kwargs, "response_format": None})
        except _ResponseFormatRetryError:
            return self._chat_complete(messages, **{**base_kwargs, "response_format": None})
        except _JsonSchemaUnsupportedError:
            self._json_schema_supported = False
            return self._chat_complete(messages, **{**base_kwargs, "response_format": None})

    def translate_batch(
        self,
        texts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
        context_after: Optional[list[str]] = None,
        glossary: Optional[str] = None,
        topic_context: Optional[str] = None,
        line_hints: Optional[list[dict[str, Any]]] = None,
        on_group_translated: Optional[Callable[[list[int], list[str]], None]] = None,
        temperature: Optional[float] = None,
    ) -> list[str]:
        if not texts:
            return []

        src_name = resolve_llm_language_name(source_lang, LANGUAGE_MAP, default="Japanese")
        tgt_name = resolve_llm_language_name(target_lang, LANGUAGE_MAP, default="Korean")
        src_code = (source_lang or "ja").split("-")[0].strip().lower() or "ja"
        tgt_code = (target_lang or "ko").split("-")[0].strip().lower() or "ko"

        non_empty_indices = [i for i, t in enumerate(texts) if t.strip()]
        if not non_empty_indices:
            return ["" for _ in texts]

        batch_inputs = [texts[i].strip() for i in non_empty_indices]
        has_hints = bool(line_hints and len(line_hints) == len(texts))
        batch_hints = [line_hints[i] for i in non_empty_indices] if has_hints and line_hints else []
        base_ctx = list(context_before or [])
        base_after = [str(x).strip() for x in (context_after or []) if str(x).strip()][:2]

        eff_group_size = self._group_size
        if (
            "index-translate" in (self._model_name or "").lower()
            and src_code == "ko"
            and tgt_code == "zh"
        ):
            # 한국어(SOV)→중국어(SVO) 다중 줄 묶음은 미완결 어절이 앞줄로 당겨지는 줄 밀림이 잦아 1줄 병렬로 1:1 정렬 고정
            eff_group_size = 1

        with self._translate_lock:
            subgroups: list[tuple[list[str], list[str], list[str], list[int], Optional[list[dict[str, Any]]]]] = []
            for start in range(0, len(batch_inputs), eff_group_size):
                end = start + eff_group_size
                grp = batch_inputs[start:end]
                orig_slice = non_empty_indices[start:end]
                h_slice = batch_hints[start:end] if has_hints else None
                ctx = (base_ctx + batch_inputs[:start])[-3:]
                after = batch_inputs[end : end + 2] if end < len(batch_inputs) else base_after
                subgroups.append((grp, ctx, after, orig_slice, h_slice))

            if len(subgroups) == 1:
                grp, ctx, after, orig_slice, h_slice = subgroups[0]
                translated_inputs = self._translate_group(
                    grp,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=ctx,
                    context_after=after,
                    glossary=glossary,
                    topic_context=topic_context,
                    src_code=src_code,
                    tgt_code=tgt_code,
                    line_hints=h_slice,
                    temperature=temperature,
                )
                if on_group_translated is not None:
                    on_group_translated(list(orig_slice), list(translated_inputs))
            else:
                translated_inputs = []
                par_groups = max(1, int(self._active_parallel_groups or self._parallel_groups))
                for w_start in range(0, len(subgroups), par_groups):
                    wave_full = subgroups[w_start : w_start + par_groups]
                    wave_pairs = [(g, c, a, h) for g, c, a, _, h in wave_full]

                    def _emit_subgroup(local_idx: int, grp_res: list[str], *, wf=wave_full) -> None:
                        if on_group_translated is not None:
                            on_group_translated(list(wf[local_idx][3]), list(grp_res))

                    translated_inputs.extend(
                        self._translate_wave_parallel(
                            wave_pairs,
                            src_name=src_name,
                            tgt_name=tgt_name,
                            glossary=glossary,
                            topic_context=topic_context,
                            src_code=src_code,
                            tgt_code=tgt_code,
                            temperature=temperature,
                            on_item_done=_emit_subgroup if on_group_translated is not None else None,
                        )
                    )

        output = ["" for _ in texts]
        for orig_idx, trans_text in zip(non_empty_indices, translated_inputs):
            output[orig_idx] = trans_text
        return output

    def refine_batch(
        self,
        texts: list[str],
        drafts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
        context_after: Optional[list[str]] = None,
        glossary: Optional[str] = None,
        topic_context: Optional[str] = None,
        line_hints: Optional[list[dict[str, Any]]] = None,
        temperature: Optional[float] = None,
    ) -> list[str]:
        if not texts or len(texts) != len(drafts):
            return list(drafts)

        src_name = resolve_llm_language_name(source_lang, LANGUAGE_MAP, default="Japanese")
        tgt_name = resolve_llm_language_name(target_lang, LANGUAGE_MAP, default="Korean")

        non_empty_indices = [i for i, t in enumerate(texts) if t.strip()]
        if not non_empty_indices:
            return list(drafts)

        src_inputs = [texts[i].strip() for i in non_empty_indices]
        dft_inputs = [(drafts[i] or texts[i]).strip() for i in non_empty_indices]
        has_hints = bool(line_hints and len(line_hints) == len(texts))
        ref_hints = [line_hints[i] for i in non_empty_indices] if has_hints and line_hints else []
        base_ctx = list(context_before or [])
        base_after = [str(x).strip() for x in (context_after or []) if str(x).strip()][:2]

        with self._translate_lock:
            subgroups: list[tuple[list[str], list[str], list[str], list[str], Optional[list[dict[str, Any]]]]] = []
            for start in range(0, len(src_inputs), self._group_size):
                end = start + self._group_size
                s_grp = src_inputs[start:end]
                d_grp = dft_inputs[start:end]
                h_grp = ref_hints[start:end] if has_hints else None
                ctx = (base_ctx + src_inputs[:start])[-3:]
                after = src_inputs[end : end + 2] if end < len(src_inputs) else base_after
                subgroups.append((s_grp, d_grp, ctx, after, h_grp))

            if len(subgroups) == 1:
                s_grp, d_grp, ctx, after, h_grp = subgroups[0]
                refined_inputs = self._refine_group(
                    s_grp,
                    d_grp,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=ctx,
                    context_after=after,
                    glossary=glossary,
                    topic_context=topic_context,
                    line_hints=h_grp,
                    temperature=temperature,
                )
            else:
                refined_inputs = []
                par_groups = max(1, int(self._active_parallel_groups or self._parallel_groups))
                for w_start in range(0, len(subgroups), par_groups):
                    wave = subgroups[w_start : w_start + par_groups]
                    refined_inputs.extend(
                        self._run_wave_parallel(
                            wave,
                            lambda item: self._refine_group(
                                item[0],
                                item[1],
                                src_name=src_name,
                                tgt_name=tgt_name,
                                context_before=item[2],
                                context_after=item[3],
                                glossary=glossary,
                                topic_context=topic_context,
                                line_hints=item[4],
                                temperature=temperature,
                            ),
                        )
                    )

        output = list(drafts)
        for orig_idx, refined_text in zip(non_empty_indices, refined_inputs):
            output[orig_idx] = refined_text or drafts[orig_idx]
        return output

    def _condense_group(
        self,
        items: list[dict[str, Any]],
        *,
        src_name: str,
        tgt_name: str,
        glossary: Optional[str] = None,
        force_plain: bool = False,
        temperature: float = 0.28,
    ) -> list[str]:
        if not items:
            return []
        use_json = (not force_plain) and self._json_schema_supported
        if use_json:
            messages = build_json_dubbing_condense_messages(
                items,
                src_name=src_name,
                tgt_name=tgt_name,
                glossary=glossary,
            )
            schema = self._build_subtitle_schema(len(items), tgt_name)
        else:
            messages = build_numbered_dubbing_condense_messages(
                items,
                src_name=src_name,
                tgt_name=tgt_name,
                glossary=glossary,
            )
            schema = None
        max_tokens = min(1024, max(192, len(items) * 80 + 96))
        chat_kwargs: dict[str, Any] = {
            "max_tokens": max_tokens,
            "response_format": schema,
            "cache_prompt": True,
        }
        try:
            sig = inspect.signature(self._chat_complete)
            if "temperature" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                chat_kwargs["temperature"] = temperature
        except (TypeError, ValueError):
            pass
        try:
            raw = self._chat_complete(
                messages,
                **chat_kwargs,
            )
        except _SchemaPatternUnsupportedError as exc:
            logger.info("llama-server 더빙 길이 축약 JSON Schema pattern 미지원 감지로 무제약 스키마로 폴백합니다: %s", exc)
            self._schema_pattern_supported = False
            return self._condense_group(
                items,
                src_name=src_name,
                tgt_name=tgt_name,
                glossary=glossary,
                force_plain=force_plain,
            )
        except _ResponseFormatRetryError as exc:
            logger.info("llama-server 더빙 길이 축약 구조화 출력 파서 오류로 일반 모드로 재시도합니다: %s", exc)
            return self._condense_group(
                items,
                src_name=src_name,
                tgt_name=tgt_name,
                glossary=glossary,
                force_plain=True,
            )
        except _JsonSchemaUnsupportedError as exc:
            logger.info("llama-server 더빙 길이 축약 JSON Schema 미지원 감지로 번호 모드로 폴백합니다: %s", exc)
            self._json_schema_supported = False
            return self._condense_group(
                items,
                src_name=src_name,
                tgt_name=tgt_name,
                glossary=glossary,
                force_plain=True,
            )
        except Exception as exc:
            logger.warning("llama.cpp 더빙 길이 축약 실패(초벌 유지): %s", exc)
            return [str(it.get("draft") or "") for it in items]

        parsed = (
            parse_json_translation_output(raw, len(items))
            if use_json
            else parse_numbered_output(raw, len(items))
        )
        if parsed is not None:
            cleaned = [clean_translation_response(v) for v in parsed]
            if all(cleaned):
                if (
                    len(items) == 1
                    and not force_plain
                    and cleaned[0].strip() == str(items[0].get("draft") or "").strip()
                    and int(items[0].get("spoken_len") or 0) > int(items[0].get("budget") or 999)
                ):
                    retry_plain = self._condense_group(
                        items,
                        src_name=src_name,
                        tgt_name=tgt_name,
                        glossary=glossary,
                        force_plain=True,
                        temperature=0.42,
                    )
                    if retry_plain and retry_plain[0].strip() and retry_plain[0].strip() != cleaned[0].strip():
                        return retry_plain
                return cleaned
        if len(items) > 1:
            mid = len(items) // 2
            return self._condense_group(
                items[:mid],
                src_name=src_name,
                tgt_name=tgt_name,
                glossary=glossary,
                force_plain=force_plain,
            ) + self._condense_group(
                items[mid:],
                src_name=src_name,
                tgt_name=tgt_name,
                glossary=glossary,
                force_plain=force_plain,
            )
        return [str(it.get("draft") or "") for it in items]

    def condense_for_dubbing_batch(
        self,
        items: list[dict[str, Any]],
        *,
        source_lang: str,
        target_lang: str,
        glossary: Optional[str] = None,
    ) -> list[str]:
        """발화 시간 예산을 초과한 더빙 대사만 선택적으로 간결 구어체로 리라이트합니다."""
        if not items:
            return []
        src_name = resolve_llm_language_name(source_lang, LANGUAGE_MAP, default="Japanese")
        tgt_name = resolve_llm_language_name(target_lang, LANGUAGE_MAP, default="Korean")
        with self._translate_lock:
            groups = [
                items[start : start + self._group_size]
                for start in range(0, len(items), self._group_size)
            ]
            if len(groups) == 1:
                return self._condense_group(
                    groups[0],
                    src_name=src_name,
                    tgt_name=tgt_name,
                    glossary=glossary,
                )
            condensed: list[str] = []
            par_groups = max(1, int(self._active_parallel_groups or self._parallel_groups))
            for w_start in range(0, len(groups), par_groups):
                wave = groups[w_start : w_start + par_groups]
                condensed.extend(
                    self._run_wave_parallel(
                        wave,
                        lambda grp: self._condense_group(
                            grp,
                            src_name=src_name,
                            tgt_name=tgt_name,
                            glossary=glossary,
                        ),
                    )
                )
            return condensed

    def unload(self) -> None:
        with self._state_lock:
            client = self._client
            proc = self._proc
            self._client = None
            self._proc = None
            self._port = None
            self._base_url = None
            self._loaded_key = None

        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=3.0)
                except Exception:
                    pass
        if proc is not None:
            release_cuda_memory()
