"""번역 엔진 팩토리 및 레지스트리."""

from __future__ import annotations

import hashlib
from pathlib import Path
import threading
from typing import Any, Callable, Optional

from config import AppSettings
from core.domain.interfaces import TranslatorInterface
from core.domain.models import PipelineOptions
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
from core.infra.translation.local_llm_adapter import LocalLlmTranslator
from core.infra.translation.openai_compat_adapter import OpenAICompatTranslator
from core.infra.translation.passthrough_adapter import PassThroughTranslator
from core.infra.translation.scheduling import ScheduledTranslator, TranslationScheduler

_RETIRED_LOCAL_MODELS = frozenset({"mradermacher/translategemma-4b-it-gguf"})
_LOCAL_TRANSLATOR_FALLBACK_ORDER = (
    "IndexTeam/Index-Translate-9B-GGUF",
    "17slever17/translate-gemma-4-sub-e2b-GGUF",
    "bullerwins/translategemma-12b-it-GGUF",
    "unsloth/gemma-3-12b-it-GGUF",
)


def _has_cached_hf_model(cache_dir: Path, repo_id: str) -> bool:
    snap_root = cache_dir / ("models--" + repo_id.replace("/", "--")) / "snapshots"
    if not snap_root.is_dir():
        return False
    for p in snap_root.rglob("*"):
        try:
            if p.is_file() and p.stat().st_size >= 1024 * 1024:
                return True
        except OSError:
            continue
    return False


class TranslatorRegistry:
    """요청된 번역 백엔드에 맞는 어댑터를 생성·캐싱합니다."""

    def __init__(
        self,
        settings: AppSettings,
        *,
        runtime_profile_fn: Optional[Callable[[], Optional[dict[str, Any]]]] = None,
    ) -> None:
        self._settings = settings
        self._runtime_profile_fn = runtime_profile_fn
        self._instances: dict[tuple[str, ...], TranslatorInterface] = {}
        self._lock = threading.RLock()
        self.scheduler = TranslationScheduler()
        self._sidecar_scheduler = TranslationScheduler()

    def get_loaded_instances(self) -> list[TranslatorInterface]:
        """현재 생성된 번역기 어댑터 인스턴스 목록을 반환합니다."""
        with self._lock:
            return list(self._instances.values())

    def get_translator(self, options: PipelineOptions) -> TranslatorInterface:
        with self._lock:
            return self._get_translator_locked(options)

    def _get_translator_locked(self, options: PipelineOptions) -> TranslatorInterface:
        backend = options.translator_backend.lower().strip()
        model_name = options.translator_model or self._default_model_for(backend)
        if backend == "llm_local" and model_name.strip().lower() in _RETIRED_LOCAL_MODELS:
            raise ValueError(f"평가 후 지원 목록에서 제외한 모델입니다: {model_name}")
        base_url = options.llm_base_url or self._settings.llm_base_url
        api_key = options.llm_api_key or self._settings.llm_api_key
        credential_id = hashlib.sha256(api_key.encode("utf-8")).hexdigest() if backend == "openai_compat" else ""
        cache_key = (backend, model_name, base_url.rstrip("/") if backend == "openai_compat" else "",
                     options.device if backend == "llm_local" else "", credential_id)

        if cache_key in self._instances:
            return self._instances[cache_key]

        if backend == "llm_local":
            is_gguf = "gguf" in model_name.lower() or model_name.lower().endswith(".gguf")
            if is_gguf:
                low_model = model_name.lower()
                is_ultra_light = any(tok in low_model for tok in ("e2b", "-2b", "-1b"))
                is_index_translate = "index-translate" in low_model
                cfg_group_size = max(1, int(getattr(self._settings, "live_gguf_group_size", 4)))
                # Index-Translate(Qwen3.5)는 4문장 그룹×6병렬 슬롯으로 2048 슬롯 컨텍스트 분할을 방지하고
                # llama-server peg-native 구조화 파서 500 재시도를 생략해 고속 번호 모드로 직행
                effective_group_size = (
                    1 if is_ultra_light else (min(cfg_group_size, 4) if is_index_translate else cfg_group_size)
                )
                translator: TranslatorInterface = LlamaCppTranslator(
                    model_name=model_name,
                    device=options.device,
                    cache_dir=self._settings.resolve_path(self._settings.models_cache_dir),
                    runtime_dir=self._settings.resolve_path(self._settings.llama_cpp_dir),
                    # 초경량(E2B) 모델은 1줄 병렬(-np 4)로 줄 밀림 차단, 9B/12B급은 4문장 문맥 일괄 번역
                    group_size=effective_group_size,
                    parallel_groups=int(getattr(self._settings, "live_full_llm_parallel_groups", 4)),
                    runtime_profile_fn=self._runtime_profile_fn,
                    prefer_plain_numbered=is_index_translate,
                )
            else:
                translator = LocalLlmTranslator(
                    model_name=model_name,
                    device=options.device,
                    cache_dir=self._settings.resolve_path(self._settings.models_cache_dir),
                    group_size=int(getattr(self._settings, "live_full_llm_group_size", 12)),
                    parallel_groups=int(getattr(self._settings, "live_full_llm_parallel_groups", 4)),
                )
        elif backend == "openai_compat":
            translator = OpenAICompatTranslator(
                base_url=base_url,
                api_key=options.llm_api_key or self._settings.llm_api_key,
                model=model_name,
            )
        elif backend == "passthrough":
            translator = PassThroughTranslator()
        else:
            raise ValueError(f"지원하지 않는 번역 백엔드입니다: {backend}")

        if backend != "passthrough":
            delegate = translator

            def before_work() -> None:
                if backend != "llm_local":
                    return
                # Called only while holding the scheduler: no active request is evicted.
                with self._lock:
                    others = [inst for key, inst in self._instances.items()
                              if key != cache_key and key[0] == "llm_local"]
                    sidecars = [inst for key, inst in self._instances.items() if key[0] == "llm_sidecar"]
                for other in others:
                    raw = other.delegate if isinstance(other, ScheduledTranslator) else other
                    if getattr(raw, "is_loaded", False):
                        raw.unload()
                # 요약 사이드카가 유휴 상태이고 여유 VRAM이 부족(<10.5GB)하면 내려 주력 번역기 GPU 병렬 슬롯을 확보
                if sidecars and not self._sidecar_scheduler.snapshot().get("active", False):
                    try:
                        from core.runtime_env import get_gpu_status
                        free_mb = int(getattr(get_gpu_status(refresh=True), "free_vram_mb", 0) or 0)
                    except Exception:
                        free_mb = 0
                    if 0 < free_mb < 10500:
                        for sc in sidecars:
                            raw_sc = sc.delegate if isinstance(sc, ScheduledTranslator) else sc
                            if getattr(raw_sc, "is_loaded", False):
                                raw_sc.unload()

            translator = ScheduledTranslator(delegate, self.scheduler, before_work)
        self._instances[cache_key] = translator
        return translator

    def _default_model_for(self, backend: str) -> str:
        if backend == "llm_local":
            preferred = str(self._settings.default_local_llm_model or "IndexTeam/Index-Translate-9B-GGUF").strip()
            try:
                cache_dir = self._settings.resolve_path(self._settings.models_cache_dir)
                if not _has_cached_hf_model(cache_dir, preferred):
                    for cand in _LOCAL_TRANSLATOR_FALLBACK_ORDER:
                        if cand.lower() != preferred.lower() and _has_cached_hf_model(cache_dir, cand):
                            return cand
            except Exception:
                pass
            return preferred
        if backend == "openai_compat":
            return self._settings.llm_model
        return backend

    def get_summary_sidecar(
        self,
        model_name: Optional[str] = None,
        *,
        device: str = "cuda",
        min_vram_free_mb: int = 1800,
    ) -> TranslatorInterface:
        """번역 주력 LLM을 언로드하지 않고 공존하는 요약 전용 단일 슬롯 어댑터를 반환합니다."""
        resolved_model = (
            model_name
            or getattr(self._settings, "default_summary_local_llm_model", "unsloth/Qwen3-4B-Instruct-2507-GGUF")
        ).strip()
        with self._lock:
            for existing_key, inst in self._instances.items():
                if existing_key[:2] == ("llm_sidecar", resolved_model) and getattr(inst, "is_loaded", False):
                    return inst

            eff_device = (device or "cuda").strip().lower()
            if eff_device == "cuda":
                try:
                    from core.runtime_env import get_gpu_status

                    gpu = get_gpu_status(refresh=True)
                    if not gpu.cuda_available or int(gpu.free_vram_mb or 0) < int(min_vram_free_mb):
                        eff_device = "cpu"
                except Exception:
                    eff_device = "cpu"

            cache_key = ("llm_sidecar", resolved_model, eff_device)
            if cache_key in self._instances:
                return self._instances[cache_key]

            delegate = LlamaCppTranslator(
                model_name=resolved_model,
                device=eff_device,
                cache_dir=self._settings.resolve_path(self._settings.models_cache_dir),
                runtime_dir=self._settings.resolve_path(self._settings.llama_cpp_dir),
                group_size=1,
                parallel_groups=1,
                ctx_per_slot=4096,
                timeout_sec=120.0,
                fit_target_mb=768,
            )
            scheduled = ScheduledTranslator(delegate, self._sidecar_scheduler, lambda: None)
            self._instances[cache_key] = scheduled
            return scheduled

    def unload_all(self) -> None:
        """로드된 로컬 번역 모델의 VRAM을 해제합니다."""
        for translator in self.get_loaded_instances():
            translator.unload()
