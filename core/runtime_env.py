"""Windows CUDA/cuDNN DLL 경로 자동 등록 및 GPU 하드웨어 진단 유틸리티.

Windows 환경에서 ctranslate2 / faster-whisper가 PyTorch 및 nvidia-*-cu12 패키지에
동봉된 cuBLAS / cuDNN DLL을 정상 탐색할 수 있도록 프로세스 초기화 시 DLL 경로를 등록합니다.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Optional


_DLL_HANDLES: list[object] = []
_INITIALIZED = False
_REGISTERED_RUNTIME_BINS: set[str] = set()
_GPU_STATUS_LOCK = threading.Lock()
_GPU_STATUS_CACHE: Optional[tuple[float, "GpuStatus"]] = None

_GPU_TTS_STATE_LOCK = threading.Lock()
_GPU_TTS_ACTIVE_COUNT = 0
_GPU_TTS_LAST_USED_AT = 0.0
_GPU_TTS_IDLE_EVENT = threading.Event()
_GPU_TTS_IDLE_EVENT.set()

_URGENT_VOCAL_SEP_LOCK = threading.Lock()
_URGENT_VOCAL_SEP_COUNT = 0
_URGENT_VOCAL_SEP_IDLE_EVENT = threading.Event()
_URGENT_VOCAL_SEP_IDLE_EVENT.set()


@dataclass(frozen=True)
class GpuStatus:
    """GPU 및 CUDA 가용 상태 스냅샷."""

    cuda_available: bool
    device_name: str
    total_vram_mb: int
    free_vram_mb: int
    used_vram_mb: int
    torch_version: str
    ctranslate2_cuda_count: int


def ensure_runtime_bin_on_path(bin_dir: Optional[Path] = None) -> list[str]:
    """로컬 `data/runtime/bin` 경로를 PATH 및 Windows DLL 검색 경로에 선행 등록합니다."""
    added: list[str] = []
    candidates: list[Path] = []
    if bin_dir is not None:
        candidates.append(Path(bin_dir))
    env_data = (os.environ.get("SNAPPLAYER_DATA_DIR") or os.environ.get("SUBSTREAM_DATA_DIR") or "").strip()
    if env_data:
        candidates.append(Path(env_data).expanduser() / "data" / "runtime" / "bin")
    candidates.append(Path(__file__).resolve().parent.parent / "data" / "runtime" / "bin")

    current_path = os.environ.get("PATH", "")
    path_parts = [p for p in current_path.split(os.pathsep) if p]
    changed = False
    for cand in candidates:
        if not cand.is_dir():
            continue
        resolved = str(cand.resolve())
        if resolved in _REGISTERED_RUNTIME_BINS:
            continue
        _REGISTERED_RUNTIME_BINS.add(resolved)
        if sys.platform == "win32":
            try:
                handle = os.add_dll_directory(resolved)
                _DLL_HANDLES.append(handle)
            except OSError:
                pass
        if resolved not in path_parts:
            path_parts.insert(0, resolved)
            changed = True
        added.append(resolved)
    if changed:
        os.environ["PATH"] = os.pathsep.join(path_parts)
    return added


def bootstrap_cuda_dlls() -> list[str]:
    """site-packages 내부의 torch/lib 및 nvidia/*/bin 경로를 DLL 탐색 경로에 등록합니다."""
    global _INITIALIZED
    ensure_runtime_bin_on_path()
    registered: list[str] = []
    if _INITIALIZED or sys.platform != "win32":
        _INITIALIZED = True
        return registered

    candidate_dirs: list[Path] = []
    for site_dir in sys.path:
        base = Path(site_dir)
        if not base.exists():
            continue
        torch_lib = base / "torch" / "lib"
        if torch_lib.is_dir():
            candidate_dirs.append(torch_lib)
        nvidia_root = base / "nvidia"
        if nvidia_root.is_dir():
            for bin_dir in nvidia_root.glob("*/bin"):
                if bin_dir.is_dir():
                    candidate_dirs.append(bin_dir)
            for lib_dir in nvidia_root.glob("*/lib"):
                if lib_dir.is_dir():
                    candidate_dirs.append(lib_dir)

    seen: set[str] = set()
    current_path = os.environ.get("PATH", "")
    path_parts = [p for p in current_path.split(os.pathsep) if p]

    for directory in candidate_dirs:
        resolved = str(directory.resolve())
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            handle = os.add_dll_directory(resolved)
            _DLL_HANDLES.append(handle)
        except OSError:
            pass
        if resolved not in path_parts:
            path_parts.insert(0, resolved)
        registered.append(resolved)

    os.environ["PATH"] = os.pathsep.join(path_parts)
    _INITIALIZED = True
    return registered


def get_gpu_status(*, refresh: bool = False, cache_ttl_sec: float = 1.5) -> GpuStatus:
    """현재 PyTorch CUDA 및 CTranslate2 GPU 가용 상태를 조회합니다 (짧은 TTL 캐싱)."""
    global _GPU_STATUS_CACHE
    bootstrap_cuda_dlls()
    now = time.monotonic()
    if not refresh and cache_ttl_sec > 0:
        with _GPU_STATUS_LOCK:
            if _GPU_STATUS_CACHE is not None and (now - _GPU_STATUS_CACHE[0]) < cache_ttl_sec:
                return _GPU_STATUS_CACHE[1]

    cuda_available = False
    device_name = "CPU Only"
    total_mb = 0
    free_mb = 0
    used_mb = 0
    torch_ver = "unknown"
    ct2_count = 0

    try:
        import torch

        torch_ver = f"{torch.__version__} (CUDA {torch.version.cuda or 'None'})"
        cuda_available = bool(torch.cuda.is_available())
        if cuda_available:
            device_name = torch.cuda.get_device_name(0)
            free_bytes, total_bytes = torch.cuda.mem_get_info(0)
            total_mb = int(total_bytes // (1024 * 1024))
            free_mb = int(free_bytes // (1024 * 1024))
            used_mb = total_mb - free_mb
    except Exception:
        pass

    try:
        import ctranslate2

        ct2_count = int(ctranslate2.get_cuda_device_count())
    except Exception:
        ct2_count = 0

    status = GpuStatus(
        cuda_available=cuda_available,
        device_name=device_name,
        total_vram_mb=total_mb,
        free_vram_mb=free_mb,
        used_vram_mb=used_mb,
        torch_version=torch_ver,
        ctranslate2_cuda_count=ct2_count,
    )
    with _GPU_STATUS_LOCK:
        _GPU_STATUS_CACHE = (time.monotonic(), status)
    return status


def release_cuda_memory() -> None:
    """사용 완료된 GPU 캐시 메모리를 정리합니다."""
    global _GPU_STATUS_CACHE
    with _GPU_STATUS_LOCK:
        _GPU_STATUS_CACHE = None
    try:
        import gc
        import torch

        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def select_device(requested_device: Optional[str] = "cuda") -> str:
    """요청된 장치와 실제 CUDA 가용성을 확인해 최종 디바이스를 결정합니다."""
    if requested_device == "cpu":
        return "cpu"
    status = get_gpu_status()
    if status.cuda_available or status.ctranslate2_cuda_count > 0:
        return "cuda"
    return "cpu"


def get_system_ram_mb() -> tuple[int, int]:
    """현재 OS의 (총 시스템 RAM MB, 사용 가능 RAM MB)를 반환합니다."""
    if sys.platform == "win32":
        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        try:
            mem = _MemoryStatusEx()
            mem.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):  # type: ignore[attr-defined]
                return (
                    int(mem.ullTotalPhys // (1024 * 1024)),
                    int(mem.ullAvailPhys // (1024 * 1024)),
                )
        except Exception:
            pass
    try:
        import psutil  # type: ignore[import-untyped]

        vm = psutil.virtual_memory()
        return int(vm.total // (1024 * 1024)), int(vm.available // (1024 * 1024))
    except Exception:
        return 0, 0


def mark_gpu_tts_requested() -> None:
    """최근 Qwen3 GPU TTS 사용 요청 시각을 기록합니다."""
    global _GPU_TTS_LAST_USED_AT
    with _GPU_TTS_STATE_LOCK:
        _GPU_TTS_LAST_USED_AT = time.monotonic()


def is_gpu_tts_preferred(window_sec: float = 180.0) -> bool:
    """현재 GPU TTS가 활성 중이거나 최근 요청 이력이 있는지 반환합니다."""
    with _GPU_TTS_STATE_LOCK:
        if _GPU_TTS_ACTIVE_COUNT > 0:
            return True
        if _GPU_TTS_LAST_USED_AT <= 0.0:
            return False
        return (time.monotonic() - _GPU_TTS_LAST_USED_AT) <= max(1.0, float(window_sec))


def is_gpu_tts_busy() -> bool:
    """현재 Qwen3 GPU TTS가 워밍업 또는 합성 연산을 실행 중인지 반환합니다."""
    return not _GPU_TTS_IDLE_EVENT.is_set()


def wait_while_gpu_tts_busy(timeout_sec: float = 2.0) -> bool:
    """GPU TTS 작업이 끝날 때까지 최대 timeout_sec 동안 대기합니다 (유휴 복귀 시 True)."""
    return _GPU_TTS_IDLE_EVENT.wait(timeout=max(0.0, float(timeout_sec)))


@contextmanager
def gpu_tts_activity() -> Iterator[None]:
    """GPU TTS 실행 구간을 표시해 번역·ASR 백그라운드 배치가 GPU를 양보할 수 있게 합니다."""
    global _GPU_TTS_ACTIVE_COUNT, _GPU_TTS_LAST_USED_AT
    with _GPU_TTS_STATE_LOCK:
        _GPU_TTS_ACTIVE_COUNT += 1
        _GPU_TTS_LAST_USED_AT = time.monotonic()
        _GPU_TTS_IDLE_EVENT.clear()
    try:
        yield
    finally:
        with _GPU_TTS_STATE_LOCK:
            _GPU_TTS_ACTIVE_COUNT = max(0, _GPU_TTS_ACTIVE_COUNT - 1)
            _GPU_TTS_LAST_USED_AT = time.monotonic()
            if _GPU_TTS_ACTIVE_COUNT == 0:
                _GPU_TTS_IDLE_EVENT.set()


def reset_gpu_tts_activity_for_tests() -> None:
    """단위 테스트 간 GPU TTS 상태 누수를 방지하기 위해 전역 상태를 초기화합니다."""
    global _GPU_TTS_ACTIVE_COUNT, _GPU_TTS_LAST_USED_AT
    with _GPU_TTS_STATE_LOCK:
        _GPU_TTS_ACTIVE_COUNT = 0
        _GPU_TTS_LAST_USED_AT = 0.0
        _GPU_TTS_IDLE_EVENT.set()


def is_urgent_vocal_sep_busy() -> bool:
    """현재 재생 지점 직전(<26초)의 긴급 실시간 보컬 분리가 GPU를 사용 중인지 반환합니다."""
    return not _URGENT_VOCAL_SEP_IDLE_EVENT.is_set()


def wait_while_urgent_vocal_sep_busy(timeout_sec: float = 1.5) -> bool:
    """긴급 실시간 보컬 분리가 선행 여유를 확보할 때까지 최대 timeout_sec 대기합니다."""
    return _URGENT_VOCAL_SEP_IDLE_EVENT.wait(timeout=max(0.0, float(timeout_sec)))


@contextmanager
def urgent_vocal_sep_activity() -> Iterator[None]:
    """재생 임박 구간(p1/초반 롤링)의 보컬 분리 실행 동안 배경 자막·번역 대량 배치가 GPU를 양보하도록 표시합니다."""
    global _URGENT_VOCAL_SEP_COUNT
    with _URGENT_VOCAL_SEP_LOCK:
        _URGENT_VOCAL_SEP_COUNT += 1
        _URGENT_VOCAL_SEP_IDLE_EVENT.clear()
    try:
        yield
    finally:
        with _URGENT_VOCAL_SEP_LOCK:
            _URGENT_VOCAL_SEP_COUNT = max(0, _URGENT_VOCAL_SEP_COUNT - 1)
            if _URGENT_VOCAL_SEP_COUNT == 0:
                _URGENT_VOCAL_SEP_IDLE_EVENT.set()


def reset_urgent_vocal_sep_activity_for_tests() -> None:
    """단위 테스트용 긴급 보컬 분리 상태 초기화 헬퍼입니다."""
    global _URGENT_VOCAL_SEP_COUNT
    with _URGENT_VOCAL_SEP_LOCK:
        _URGENT_VOCAL_SEP_COUNT = 0
        _URGENT_VOCAL_SEP_IDLE_EVENT.set()


def wait_for_live_gpu_priority(
    max_wait_sec: float = 1.5,
    *,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> None:
    """배경 작업(요약·일괄 큐)이 실행 중 긴급 실시간 GPU TTS·보컬 분리 완료까지 짧게 양보합니다."""
    if not (is_gpu_tts_busy() or is_urgent_vocal_sep_busy()):
        return
    deadline = time.monotonic() + max(0.05, float(max_wait_sec))
    while True:
        if cancel_check is not None and cancel_check():
            return
        rem = deadline - time.monotonic()
        if rem <= 0:
            return
        if is_gpu_tts_busy():
            wait_while_gpu_tts_busy(min(0.25, rem))
            continue
        if is_urgent_vocal_sep_busy():
            wait_while_urgent_vocal_sep_busy(min(0.25, rem))
            continue
        return
