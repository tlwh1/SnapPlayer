"""유휴 GPU 모델 VRAM 자동 회수(Idle TTL) 백그라운드 감시 서비스."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

from core.logger import get_logger
from core.runtime_env import release_cuda_memory

logger = get_logger("substream.gpu_idle")


def _is_translator_instance_loaded(inst: Any) -> bool:
    """번역기 어댑터(또는 ScheduledTranslator 래퍼)가 현재 메모리/VRAM에 적재됐는지 확인합니다."""
    if getattr(inst, "is_loaded", False):
        return True
    delegate = getattr(inst, "delegate", None)
    if delegate is not None:
        if getattr(delegate, "is_loaded", False):
            return True
        if getattr(delegate, "_model", None) is not None:
            return True
    return getattr(inst, "_model", None) is not None


def _is_asr_instance_loaded(inst: Any) -> bool:
    """ASR 엔진(CUDA 백엔드 중심)이 현재 메모리/VRAM에 적재됐는지 확인합니다."""
    if getattr(inst, "engine_id", "") == "parakeet_onnx":
        # Parakeet ONNX는 0MB VRAM(CPU ExecutionProvider)이므로 유휴 GPU 회수 대상에서 제외 가능
        return False
    return (
        getattr(inst, "_model", None) is not None
        or getattr(inst, "_batched_pipeline", None) is not None
        or getattr(inst, "_aligner", None) is not None
        or bool(getattr(inst, "is_loaded", False))
    )


class GpuIdleReclaimer:
    """일정 시간 유휴 상태인 GPU 모델(번역 LLM·요약 사이드카·ASR·보컬분리·TTS)을 안전하게 언로드합니다."""

    def __init__(
        self,
        *,
        translator_registry: Any,
        asr_registry: Any,
        tts_registry: Any = None,
        tts_service: Any = None,
        vocal_separator_registry: Any = None,
        vocal_separation_service: Any = None,
        player_manager: Any = None,
        busy_check: Optional[Callable[[], bool]] = None,
        primary_ttl_sec: float = 180.0,
        aux_ttl_sec: float = 60.0,
        check_interval_sec: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._translator_registry = translator_registry
        self._asr_registry = asr_registry
        self._tts_registry = tts_registry
        self._tts_service = tts_service
        self._vocal_separator_registry = vocal_separator_registry
        self._vocal_separation_service = vocal_separation_service
        self._player_manager = player_manager
        self._busy_check = busy_check
        self._primary_ttl_sec = max(0.0, float(primary_ttl_sec))
        self._aux_ttl_sec = max(0.0, float(aux_ttl_sec))
        self._check_interval_sec = max(1.0, float(check_interval_sec))
        self._clock = clock

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._reclaim_counts: dict[str, int] = {
            "translator": 0,
            "sidecar": 0,
            "asr": 0,
            "vocal_separator": 0,
            "tts_gpu": 0,
        }
        self._last_reclaim_at: Optional[float] = None
        self._last_reclaimed_groups: list[str] = []

    def start(self) -> None:
        """백그라운드 감시 스레드를 시작합니다 (TTL <= 0이면 시작하지 않음)."""
        if self._primary_ttl_sec <= 0 and self._aux_ttl_sec <= 0:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            t = threading.Thread(
                target=self._run_loop,
                name="snapplayer-gpu-idle-reclaimer",
                daemon=True,
            )
            self._thread = t
            t.start()

    def stop(self, timeout: float = 2.0) -> None:
        """백그라운드 감시 스레드를 중지합니다."""
        self._stop_event.set()
        with self._lock:
            t = self._thread
            self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=max(0.1, float(timeout)))

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self._check_interval_sec):
            try:
                self.sweep_once()
            except Exception as exc:
                logger.debug("유휴 GPU 회수 감시 루프 예외(무시): %s", exc)

    def _is_primary_pipeline_busy(self) -> bool:
        if callable(self._busy_check):
            try:
                if self._busy_check():
                    return True
            except Exception:
                return True
        if self._player_manager is not None:
            keep_warm_fn = getattr(self._player_manager, "should_keep_gpu_warm", None)
            if callable(keep_warm_fn):
                try:
                    if keep_warm_fn():
                        return True
                except Exception:
                    return True
        return False

    def _reclaim_vocal_separator(self, now: float) -> bool:
        if self._aux_ttl_sec <= 0 or self._vocal_separator_registry is None:
            return False
        has_loaded_fn = getattr(self._vocal_separator_registry, "has_loaded_models", None)
        if callable(has_loaded_fn) and not has_loaded_fn():
            return False
        if self._vocal_separation_service is not None:
            active_fn = getattr(self._vocal_separation_service, "has_active_jobs", None)
            if callable(active_fn) and active_fn():
                return False
            last_fn = getattr(self._vocal_separation_service, "last_activity_monotonic", None)
            last_at = float(last_fn()) if callable(last_fn) else now
        else:
            last_at = 0.0
        if (now - last_at) < self._aux_ttl_sec:
            return False
        self._vocal_separator_registry.unload_all()
        return True

    def _reclaim_summary_sidecar(self, now: float) -> bool:
        if self._aux_ttl_sec <= 0 or self._translator_registry is None:
            return False
        sidecar_sched = getattr(self._translator_registry, "_sidecar_scheduler", None)
        if sidecar_sched is not None:
            snap = sidecar_sched.snapshot()
            if snap.get("active") or snap.get("waiting", 0) > 0:
                return False
            last_at = float(snap.get("last_activity_at") or now)
            if (now - last_at) < self._aux_ttl_sec:
                return False
        instances = self._translator_registry.get_loaded_instances()
        reclaimed = False
        for inst in instances:
            model_id = str(getattr(inst, "_model_name", "") or "").lower()
            delegate = getattr(inst, "delegate", None)
            group_size = getattr(delegate or inst, "_group_size", None)
            parallel_groups = getattr(delegate or inst, "_parallel_groups", None)
            # get_summary_sidecar() creates single-slot ctx=4096 sidecars wrapped with _sidecar_scheduler
            is_sidecar = (
                getattr(inst, "scheduler", None) is sidecar_sched
                or ("4b" in model_id and group_size == 1 and parallel_groups == 1)
            )
            if is_sidecar and _is_translator_instance_loaded(inst):
                inst.unload()
                reclaimed = True
        return reclaimed

    def _reclaim_primary_translator(self, now: float, primary_busy: bool) -> bool:
        if self._primary_ttl_sec <= 0 or self._translator_registry is None or primary_busy:
            return False
        main_sched = getattr(self._translator_registry, "scheduler", None)
        sidecar_sched = getattr(self._translator_registry, "_sidecar_scheduler", None)
        if main_sched is not None:
            snap = main_sched.snapshot()
            if snap.get("active") or snap.get("waiting", 0) > 0:
                return False
            last_tr_at = float(snap.get("last_activity_at") or now)
        else:
            last_tr_at = 0.0
        mgr_last = 0.0
        if self._player_manager is not None:
            last_fn = getattr(self._player_manager, "last_activity_monotonic", None)
            if callable(last_fn):
                mgr_last = float(last_fn())
        last_at = max(last_tr_at, mgr_last)
        if (now - last_at) < self._primary_ttl_sec:
            return False

        reclaimed = False
        for inst in self._translator_registry.get_loaded_instances():
            if sidecar_sched is not None and getattr(inst, "scheduler", None) is sidecar_sched:
                continue
            if _is_translator_instance_loaded(inst):
                inst.unload()
                reclaimed = True
        return reclaimed

    def _reclaim_primary_asr(self, now: float, primary_busy: bool) -> bool:
        if self._primary_ttl_sec <= 0 or self._asr_registry is None or primary_busy:
            return False
        last_at = 0.0
        if self._player_manager is not None:
            last_fn = getattr(self._player_manager, "last_activity_monotonic", None)
            if callable(last_fn):
                last_at = float(last_fn())
        main_sched = getattr(self._translator_registry, "scheduler", None)
        if main_sched is not None:
            snap = main_sched.snapshot()
            last_at = max(last_at, float(snap.get("last_activity_at") or 0.0))
        if last_at > 0 and (now - last_at) < self._primary_ttl_sec:
            return False

        reclaimed = False
        get_loaded = getattr(self._asr_registry, "get_loaded_instances", None)
        instances = get_loaded() if callable(get_loaded) else []
        for eng in instances:
            if _is_asr_instance_loaded(eng):
                eng.unload()
                reclaimed = True
        return reclaimed

    def _reclaim_gpu_tts(self, now: float) -> bool:
        if self._primary_ttl_sec <= 0 or self._tts_registry is None:
            return False
        has_gpu_fn = getattr(self._tts_registry, "has_gpu_loaded", None)
        if not (callable(has_gpu_fn) and has_gpu_fn()):
            return False
        if self._tts_service is not None:
            active_fn = getattr(self._tts_service, "has_active_gpu_work", None)
            if callable(active_fn) and active_fn():
                return False
            last_fn = getattr(self._tts_service, "last_gpu_activity_monotonic", None)
            last_at = float(last_fn()) if callable(last_fn) else now
        else:
            last_at = 0.0
        if (now - last_at) < self._primary_ttl_sec:
            return False
        self._tts_registry.unload_gpu()
        return True

    def sweep_once(self) -> list[str]:
        """유휴 GPU 모델 점검을 1회 수행하고, 실제로 언로드된 모델 그룹 목록을 반환합니다."""
        now = float(self._clock())
        primary_busy = self._is_primary_pipeline_busy()
        reclaimed: list[str] = []

        if self._reclaim_vocal_separator(now):
            reclaimed.append("vocal_separator")
        if self._reclaim_summary_sidecar(now):
            reclaimed.append("sidecar")
        if self._reclaim_primary_translator(now, primary_busy):
            reclaimed.append("translator")
        if self._reclaim_primary_asr(now, primary_busy):
            reclaimed.append("asr")
        if self._reclaim_gpu_tts(now):
            reclaimed.append("tts_gpu")

        if reclaimed:
            release_cuda_memory()
            with self._lock:
                for key in reclaimed:
                    self._reclaim_counts[key] = self._reclaim_counts.get(key, 0) + 1
                self._last_reclaim_at = now
                self._last_reclaimed_groups = list(reclaimed)
            logger.info("유휴 GPU VRAM 자동 회수 완료: %s", ", ".join(reclaimed))
        return reclaimed

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._primary_ttl_sec > 0 or self._aux_ttl_sec > 0,
                "primary_ttl_sec": self._primary_ttl_sec,
                "aux_ttl_sec": self._aux_ttl_sec,
                "check_interval_sec": self._check_interval_sec,
                "reclaim_counts": dict(self._reclaim_counts),
                "last_reclaimed_groups": list(self._last_reclaimed_groups),
            }
