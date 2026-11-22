"""ASR 엔진 팩토리 및 레지스트리."""

from __future__ import annotations

from pathlib import Path
import threading

from core.domain.interfaces import AsrEngineInterface
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter
from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter
from core.infra.asr.qwen3_asr_adapter import Qwen3AsrAdapter
from core.infra.asr.whisperjav_cli_adapter import WhisperJavCliAsrAdapter


class AsrEngineRegistry:
    """설정 ID에 맞는 ASR 어댑터를 생성하고 인스턴스를 재사용합니다."""

    def __init__(self, models_cache_dir: Path, whisperjav_bin: str = "whisperjav") -> None:
        self._models_cache_dir = models_cache_dir
        self._whisperjav_bin = whisperjav_bin
        self._instances: dict[str, AsrEngineInterface] = {}
        self._lock = threading.RLock()

    def get_engine(self, backend_id: str) -> AsrEngineInterface:
        with self._lock:
            return self._get_engine_locked(backend_id)

    def _get_engine_locked(self, backend_id: str) -> AsrEngineInterface:
        key = backend_id.lower().strip()
        if key in self._instances:
            return self._instances[key]

        if key == "faster_whisper":
            engine: AsrEngineInterface = FasterWhisperAsrAdapter(models_cache_dir=self._models_cache_dir)
        elif key == "parakeet_onnx":
            engine = ParakeetOnnxAsrAdapter(models_cache_dir=self._models_cache_dir)
        elif key == "qwen3_asr":
            engine = Qwen3AsrAdapter(models_cache_dir=self._models_cache_dir)
        elif key == "whisperjav_cli":
            engine = WhisperJavCliAsrAdapter(whisperjav_bin=self._whisperjav_bin)
        else:
            raise ValueError(f"지원하지 않는 ASR 백엔드입니다: {backend_id}")

        self._instances[key] = engine
        return engine

    def is_whisperjav_cli_available(self) -> bool:
        """WhisperJAV CLI 설치 여부를 확인합니다."""
        adapter = WhisperJavCliAsrAdapter(whisperjav_bin=self._whisperjav_bin)
        return adapter.is_available()

    def unload_all(self) -> None:
        """로드된 모든 ASR 모델의 VRAM을 해제합니다."""
        for engine in self.get_loaded_instances():
            engine.unload()

    def get_loaded_instances(self) -> list[AsrEngineInterface]:
        with self._lock:
            return list(self._instances.values())
