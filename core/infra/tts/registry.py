"""TTS 엔진 팩토리 및 레지스트리 (향후 Qwen3-TTS 등 다중 엔진 확장용)."""

from __future__ import annotations

import threading
from typing import Any, Optional, Sequence

from config import AppSettings
from core.domain.interfaces import TtsEngineInterface
from core.infra.tts.edge_adapter import EdgeTtsAdapter, is_edge_tts_available
from core.infra.tts.indextts_adapter import IndexTts2Adapter
from core.infra.tts.qwen3_adapter import Qwen3TtsAdapter, Qwen3WorkerClient
from core.infra.tts.supertonic_adapter import SupertonicTtsAdapter


class TtsEngineRegistry:
    """엔진 식별자별로 TTS 어댑터 인스턴스를 생성·캐싱합니다."""

    def __init__(
        self,
        settings: AppSettings,
        *,
        qwen_worker_command: Optional[Sequence[str]] = None,
    ) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._instances: dict[str, TtsEngineInterface] = {}
        self._qwen_worker_command = qwen_worker_command
        self._qwen_worker: Optional[Qwen3WorkerClient] = None

    def _get_qwen_worker_locked(self) -> Qwen3WorkerClient:
        if self._qwen_worker is None:
            self._qwen_worker = Qwen3WorkerClient(
                python_exe=self._settings.resolve_path(self._settings.qwen_tts_python),
                worker_command=self._qwen_worker_command,
                device=self._settings.qwen_tts_device,
                dtype=self._settings.qwen_tts_dtype,
                chunk_size=self._settings.qwen_tts_chunk_size,
            )
        return self._qwen_worker

    def get(self, engine_id: str = "supertonic") -> TtsEngineInterface:
        key = (engine_id or self._settings.default_tts_engine or "supertonic").strip().lower()
        if key == "edge":
            key = "edge_tts"
        elif key in ("indextts", "indextts25", "indextts_2", "index_tts2"):
            key = "indextts2"
        with self._lock:
            existing = self._instances.get(key)
            if existing is not None:
                return existing
            if key == "edge_tts":
                fb_key = (self._settings.edge_tts_fallback_engine or "supertonic").strip().lower()
                if fb_key in ("edge", "edge_tts"):
                    fb_key = "supertonic"
                adapter: TtsEngineInterface = EdgeTtsAdapter(
                    default_voice=self._settings.edge_tts_default_voice,
                    timeout_sec=self._settings.edge_tts_timeout_sec,
                    fallback_engine_factory=lambda fk=fb_key: self.get(fk),
                    fallback_engine_name=fb_key,
                )
            elif key == "supertonic":
                adapter = SupertonicTtsAdapter(
                    model_dir=self._settings.resolve_path(self._settings.models_cache_dir) / "supertonic3",
                    auto_download=True,
                )
            elif key == "qwen3":
                adapter = Qwen3TtsAdapter(
                    mode="custom",
                    worker_client=self._get_qwen_worker_locked(),
                    model_id=self._settings.qwen_tts_custom_model,
                    device=self._settings.qwen_tts_device,
                    dtype=self._settings.qwen_tts_dtype,
                    chunk_size=self._settings.qwen_tts_chunk_size,
                )
            elif key == "qwen3_clone":
                adapter = Qwen3TtsAdapter(
                    mode="clone",
                    worker_client=self._get_qwen_worker_locked(),
                    model_id=self._settings.qwen_tts_clone_model,
                    device=self._settings.qwen_tts_device,
                    dtype=self._settings.qwen_tts_dtype,
                    chunk_size=self._settings.qwen_tts_chunk_size,
                )
            elif key == "indextts2":
                adapter = IndexTts2Adapter(
                    api_url=getattr(self._settings, "indextts_api_url", ""),
                    model_id=getattr(self._settings, "indextts_model_id", "IndexTeam/IndexTTS-2.5"),
                    timeout_sec=float(getattr(self._settings, "indextts_timeout_sec", 20.0)),
                    fallback_engine_factory=lambda: self.get("supertonic"),
                    fallback_engine_name="supertonic",
                )
            else:
                raise ValueError(f"지원하지 않는 TTS 엔진입니다: {key}")
            self._instances[key] = adapter
            return adapter

    def list_engines(self) -> list[dict[str, Any]]:
        edge_ready = is_edge_tts_available()
        qwen_ready = (
            self._qwen_worker_command is not None
            or self._settings.resolve_path(self._settings.qwen_tts_python).is_file()
        )
        indextts_ready = bool(str(getattr(self._settings, "indextts_api_url", "") or "").strip())
        with self._lock:
            edge_loaded = bool(
                "edge_tts" in self._instances and self._instances["edge_tts"].is_loaded
            )
            st_loaded = bool(
                "supertonic" in self._instances and self._instances["supertonic"].is_loaded
            )
            q_loaded = bool(
                "qwen3" in self._instances and self._instances["qwen3"].is_loaded
            )
            qc_loaded = bool(
                "qwen3_clone" in self._instances and self._instances["qwen3_clone"].is_loaded
            )
            idx_loaded = bool(
                "indextts2" in self._instances and self._instances["indextts2"].is_loaded
            )
        # 로컬 컴퓨트·VRAM 부담이 적은 순서대로 정렬 (클라우드 -> CPU -> GPU 성우 -> GPU 클론 -> 등시성 IndexTTS 2)
        return [
            {
                "id": "edge_tts",
                "label": "Edge-TTS (클라우드 · 고음질)",
                "loaded": edge_loaded,
                "available": edge_ready,
                "voice_cloning": False,
                "duration_control": False,
            },
            {
                "id": "supertonic",
                "label": "Supertonic-3 (CPU · 초고속)",
                "loaded": st_loaded,
                "available": True,
                "voice_cloning": False,
                "duration_control": False,
            },
            {
                "id": "qwen3",
                "label": "Qwen3 0.6B (GPU · 남·여 성우)",
                "loaded": q_loaded,
                "available": qwen_ready,
                "voice_cloning": False,
                "duration_control": False,
            },
            {
                "id": "qwen3_clone",
                "label": "Qwen3 0.6B (GPU · 원음 클론)",
                "loaded": qc_loaded,
                "available": qwen_ready,
                "voice_cloning": True,
                "duration_control": False,
            },
            {
                "id": "indextts2",
                "label": "IndexTTS 2.5 (등시성 길이·감정 제어)",
                "loaded": idx_loaded,
                "available": indextts_ready,
                "voice_cloning": True,
                "duration_control": True,
            },
        ]

    def unload_gpu(self) -> None:
        """GPU 기반 Qwen3 워커만 언로드하여 Whisper/LLM 번역 모델용 VRAM을 즉시 반환합니다."""
        with self._lock:
            for key in ("qwen3", "qwen3_clone"):
                self._instances.pop(key, None)
            if self._qwen_worker is not None:
                self._qwen_worker.unload()

    def has_gpu_loaded(self) -> bool:
        """Qwen3 GPU 워커가 현재 VRAM에 적재되어 있는지 반환합니다."""
        with self._lock:
            return bool(self._qwen_worker is not None and self._qwen_worker.active_mode)

    def unload_all(self) -> None:
        with self._lock:
            for inst in self._instances.values():
                inst.unload()
            self._instances.clear()
            if self._qwen_worker is not None:
                self._qwen_worker.unload()
