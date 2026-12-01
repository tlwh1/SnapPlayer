"""로컬 AI 모델 저장소(다운로드·삭제·용량 관리) 서비스."""

from __future__ import annotations

import gc
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from config import ASR_PRESETS, AppSettings
from core.logger import get_logger
from core.runtime_env import release_cuda_memory


logger = get_logger("substream.service.model_manager")

_REPO_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_RETIRED_MODEL_IDS = frozenset({
    "mradermacher/translategemma-4b-it-GGUF",
    "Systran/faster-distil-whisper-large-v3",
})

MODEL_BUNDLES: dict[str, dict[str, Any]] = {
    "standard": {
        "title": "표준 AI 패키지 (작성자 권장 기본 세팅)",
        "description": "다국어 음성인식(Whisper v3), 영어 초고속(Parakeet), 문맥 번역(Index-Translate 9B), 영상 요약(Qwen3-4B), 언어 판별(VoxLingua107)을 한 번에 설치합니다.",
        "min_vram_gb": 10,
        "models": [
            "christopherthompson81/voxlingua107-lid-onnx",
            "istupakov/parakeet-tdt-0.6b-v3-onnx",
            "Systran/faster-whisper-large-v3",
            "unsloth/Qwen3-4B-Instruct-2507-GGUF",
            "IndexTeam/Index-Translate-9B-GGUF",
        ],
    },
    "lite": {
        "title": "경량 AI 패키지 (8GB 이하 GPU 권장)",
        "description": "8GB 이하 GPU 환경에 맞춰 경량 번역 모델(TranslateGemma E2B)과 핵심 음성인식 모델만 설치합니다.",
        "min_vram_gb": 4,
        "models": [
            "christopherthompson81/voxlingua107-lid-onnx",
            "istupakov/parakeet-tdt-0.6b-v3-onnx",
            "Systran/faster-whisper-large-v3",
            "17slever17/translate-gemma-4-sub-e2b-GGUF",
        ],
    },
}


class ModelBusyError(RuntimeError):
    """활성 작업/세션이 실행 중이라 모델을 삭제할 수 없을 때 발생하는 예외."""


@dataclass(frozen=True)
class ModelCatalogSpec:
    """관리 대상 모델 메타데이터."""

    model_id: str
    category: str  # asr | llm | tts | other
    title: str
    languages: str
    description: str
    approx_gb: float
    preset_id: Optional[str] = None
    is_active_default: bool = False
    recommended: bool = True


def build_default_catalog(settings: AppSettings) -> list[ModelCatalogSpec]:
    """현재 프리셋 및 확장 선택 모델을 중앙 카탈로그로 구성합니다."""
    default_asr_model = ASR_PRESETS.get(settings.default_asr_preset, {}).get(
        "model", settings.default_asr_model
    )
    default_llm_model = settings.default_local_llm_model

    specs = [
        ModelCatalogSpec(
            model_id="Systran/faster-whisper-large-v3",
            category="asr",
            title="Whisper Large-v3 (초정밀 · 다국어)",
            languages="일본어 · 영어 · 중국어 · 한국어 등 다국어",
            description="현재 기본 음성인식 프리셋(accurate_v3) 모델. 일본어뿐 아니라 영어·중국어 영상에도 그대로 사용 가능합니다.",
            approx_gb=2.9,
            preset_id="accurate_v3",
            is_active_default=("Systran/faster-whisper-large-v3" == default_asr_model),
        ),
        ModelCatalogSpec(
            model_id="unsloth/gemma-3-12b-it-GGUF",
            category="llm",
            title="Gemma-3 12B GGUF (대용량 범용 · 선택)",
            languages="다국어 → 한국어 문맥 번역",
            description="llama.cpp CUDA + FlashAttention(q8_0 KV)로 동작하는 대용량 범용 오프라인 번역 모델입니다.",
            approx_gb=7.3,
            preset_id="llm_local",
            is_active_default=("unsloth/gemma-3-12b-it-GGUF" == default_llm_model),
        ),
        ModelCatalogSpec(
            model_id="unsloth/Qwen3-4B-Instruct-2507-GGUF",
            category="llm",
            title="Qwen3-4B Instruct 2507 GGUF (요약 전용 사이드카)",
            languages="다국어 · 한국어 고밀도 요약 타임라인",
            description="Index-Translate 9B 등 번역 모델과 동시에 상주해 스왑 지연 없이 초고속·고품질 요약 타임라인을 생성하는 전용 4B 모델입니다.",
            approx_gb=2.33,
            preset_id="summary_sidecar",
            is_active_default=False,
            recommended=True,
        ),
        ModelCatalogSpec(
            model_id="IndexTeam/Index-Translate-9B-GGUF",
            category="llm",
            title="Index-Translate 9B GGUF (고속 · 기본 · 일/영/중 균형)",
            languages="일본어 · 영어 · 중국어 등 150개 언어 → 한국어 번역",
            description="Q4_K_M 약 5.8GB의 번역 특화 9B 모델입니다. Gemma-3 12B 대비 ~1.5배 빠르고 VRAM(~7.2GB) 부담이 적으며 일·영·중 자막 정확도가 뛰어납니다.",
            approx_gb=5.8,
            preset_id="llm_local",
            is_active_default=("IndexTeam/Index-Translate-9B-GGUF" == default_llm_model),
            recommended=True,
        ),
        ModelCatalogSpec(
            model_id="bullerwins/translategemma-12b-it-GGUF",
            category="llm",
            title="TranslateGemma 12B GGUF (번역 특화 · 고정밀)",
            languages="55개 언어 ↔ 한국어 번역 특화",
            description="Google 번역 특화 Gemma-3 12B Q4_K_M 모델로 일본어·영어·중국어 구어체 번역 정확도가 뛰어납니다.",
            approx_gb=7.4,
            preset_id="llm_local",
            is_active_default=("bullerwins/translategemma-12b-it-GGUF" == default_llm_model),
        ),
        ModelCatalogSpec(
            model_id="17slever17/translate-gemma-4-sub-e2b-GGUF",
            category="llm",
            title="TranslateGemma 4 Sub E2B GGUF (경량 · 실험용)",
            languages="일본어 · 영어 · 중국어 등 → 한국어 자막 번역",
            description="Q4_K_XL 약 3.2GB의 소형 번역 모델입니다. 12B보다 가볍게 실행해 비교할 수 있으며, 품질은 영상과 문맥에 따라 직접 확인해 주세요.",
            approx_gb=3.2,
            preset_id="llm_local",
            is_active_default=("17slever17/translate-gemma-4-sub-e2b-GGUF" == default_llm_model),
            recommended=True,
        ),
        ModelCatalogSpec(
            model_id="istupakov/parakeet-tdt-0.6b-v3-onnx",
            category="asr",
            title="Parakeet-TDT 0.6B v3 (영어·유럽어 초고속 · ONNX)",
            languages="영어 · 유럽 25개국어 (일·중·한 미지원)",
            description="NVIDIA FastConformer-TDT INT8 ONNX 엔진(english_fast 프리셋). GPU VRAM 0MB로 동작해 번역 LLM과 경합이 없으며 정확도·구두점이 우수합니다.",
            approx_gb=0.64,
            preset_id="english_fast",
            is_active_default=("istupakov/parakeet-tdt-0.6b-v3-onnx" == default_asr_model),
            recommended=True,
        ),
        ModelCatalogSpec(
            model_id="Systran/faster-whisper-medium",
            category="asr",
            title="Whisper Medium (경량 다국어)",
            languages="영어 · 일본어 · 다국어",
            description="VRAM/디스크 부담이 적은 중형 다국어 ASR 모델입니다.",
            approx_gb=1.5,
            preset_id=None,
            is_active_default=False,
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="deepdml/faster-whisper-large-v3-turbo-ct2",
            category="asr",
            title="Whisper Large-v3 Turbo (고속 다국어)",
            languages="일본어 · 영어 · 중국어 등 다국어",
            description="realtime_turbo 프리셋용 고속 CTranslate2 모델입니다. 속도 우선 작업이 필요할 때 받으세요.",
            approx_gb=1.5,
            preset_id="realtime_turbo",
            is_active_default=("deepdml/faster-whisper-large-v3-turbo-ct2" == default_asr_model),
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="quantumcookie/anime-whisper-ct2-fp16",
            category="asr",
            title="Anime-Whisper CT2 FP16 (애니메이션·성우 발성 특화)",
            languages="일본어 특화 (애니메이션/BGM 환경)",
            description="anime_whisper 프리셋용 모델입니다. 성우 감정 연기, 속삭임, 배경음악 혼합 구간의 일본어 인식을 개선합니다.",
            approx_gb=1.6,
            preset_id="anime_whisper",
            is_active_default=("quantumcookie/anime-whisper-ct2-fp16" == default_asr_model),
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="Qwen/Qwen3-ASR-0.6B-hf",
            category="asr",
            title="Qwen3-ASR 0.6B (차세대 고속 다국어 엔진)",
            languages="일본어 · 영어 · 중국어 · 한국어 등 다국어",
            description="qwen3_asr_fast 프리셋용 Transformers 네이티브 모델입니다. 가볍고 빠른 차세대 ASR 추론을 제공합니다.",
            approx_gb=1.5,
            preset_id="qwen3_asr_fast",
            is_active_default=("Qwen/Qwen3-ASR-0.6B-hf" == default_asr_model),
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="Qwen/Qwen3-ASR-1.7B-hf",
            category="asr",
            title="Qwen3-ASR 1.7B (차세대 고정밀 다국어 엔진)",
            languages="일본어 · 영어 · 중국어 · 한국어 등 다국어",
            description="qwen3_asr_pro 프리셋용 Transformers 네이티브 고정밀 모델입니다. 어려운 일본어/다국어 대사의 오인식을 줄입니다.",
            approx_gb=3.8,
            preset_id="qwen3_asr_pro",
            is_active_default=("Qwen/Qwen3-ASR-1.7B-hf" == default_asr_model),
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="nyralabs/CrisperWhisper2.0_large",
            category="asr",
            title="CrisperWhisper 2.0 Large (정밀 타임스탬프 · 축어/의도 전환)",
            languages="영어 · 다국어 정밀 전사",
            description="arXiv:2607.18934 기반 정밀 축어/의도 이중 정책 ASR 모델(crisper_verbatim 프리셋). 단어 경계 싱크와 말더듬 제어를 지원합니다.",
            approx_gb=3.1,
            preset_id="crisper_verbatim",
            is_active_default=("nyralabs/CrisperWhisper2.0_large" == default_asr_model),
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="microsoft/VibeVoice-ASR",
            category="asr",
            title="VibeVoice-ASR (장문 통합 ASR + 화자분리 + 핫워드)",
            languages="영어 · 중국어 · 다국어 장문",
            description="arXiv:2601.18184 통합 음성 모델(vibevoice_asr 프리셋). VibeASR.cpp/vLLM 서버와 연동해 단일 패스로 자막·화자·용어집 핫워드를 인식합니다.",
            approx_gb=5.4,
            preset_id="vibevoice_asr",
            is_active_default=("microsoft/VibeVoice-ASR" == default_asr_model),
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="UsefulSensors/moonshine-streaming-medium",
            category="asr",
            title="Moonshine v2 Streaming Medium (초저지연 스트리밍)",
            languages="영어 · 한국어 · 일본어 · 다국어",
            description="arXiv:2602.12241 에르고딕 슬라이딩 윈도우 ONNX 스트리밍 엔진(moonshine_v2 프리셋). 30초 패딩 없이 초저지연 전사를 제공합니다.",
            approx_gb=0.5,
            preset_id="moonshine_v2",
            is_active_default=("UsefulSensors/moonshine-streaming-medium" == default_asr_model),
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="nvidia/diar_streaming_sortformer_4spk-v2",
            category="other",
            title="Streaming Sortformer v2 (4화자 도착순서 실시간 화자분리)",
            languages="언어 무관 (최대 4화자 스트리밍)",
            description="arXiv:2507.18446 NVIDIA NeMo 스트리밍 화자분리 모델. 선택 패키지(nemo_toolkit) 설치 시 청크 경계 없는 고정밀 화자 추적을 제공합니다.",
            approx_gb=0.45,
            preset_id=None,
            is_active_default=False,
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="Qwen/Qwen3-VL-4B-Instruct",
            category="other",
            title="Qwen3-VL 4B Instruct (화면 슬라이드·장면 VLM 맥락 추출)",
            languages="다국어 멀티모달 비전-언어",
            description="영상 키프레임의 슬라이드·코드·인물 명패를 이해해 ASR 핫워드와 자동 용어집 힌트를 추출하는 경량 VLM(VLM_BASE_URL 연동).",
            approx_gb=2.8,
            preset_id=None,
            is_active_default=False,
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice",
            category="tts",
            title="Qwen3-TTS 0.6B CustomVoice (AI 더빙 성우)",
            languages="한국어 · 영어 · 일본어 · 중국어 등 다국어 TTS",
            description="AI 더빙(qwen3 성우 모드)용 신경망 음성 합성 모델입니다. 자연스러운 억양과 감정 톤으로 자막을 더빙합니다.",
            approx_gb=2.3,
            preset_id="qwen3",
            is_active_default=(getattr(settings, "default_tts_engine", "") == "qwen3"),
            recommended=True,
        ),
        ModelCatalogSpec(
            model_id="Qwen/Qwen3-TTS-12Hz-0.6B-Base",
            category="tts",
            title="Qwen3-TTS 0.6B Base (원음 보이스 클론)",
            languages="화자 음색 복제 · 다국어 TTS",
            description="영상 속 화자의 목소리 음색을 추출해 한국어로 그대로 복제 더빙(qwen3_clone)할 때 사용합니다.",
            approx_gb=2.3,
            preset_id="qwen3_clone",
            is_active_default=(getattr(settings, "default_tts_engine", "") == "qwen3_clone"),
            recommended=True,
        ),
        ModelCatalogSpec(
            model_id="IndexTeam/IndexTTS-2.5",
            category="tts",
            title="IndexTTS 2.5 (등시성 발화 길이 · 감정 분리 제어 더빙)",
            languages="한국어 · 영어 · 중국어 · 일본어 제로샷 더빙",
            description="arXiv:2506.21619 / 2601.03888 기반 등시성 길이·감정 분리 제어 TTS 엔진(INDEXTTS_API_URL 연동). 원어 발화 슬롯 길이에 맞춘 자연스러운 더빙을 생성합니다.",
            approx_gb=3.4,
            preset_id="indextts2",
            is_active_default=(getattr(settings, "default_tts_engine", "") == "indextts2"),
            recommended=False,
        ),
        ModelCatalogSpec(
            model_id="christopherthompson81/voxlingua107-lid-onnx",
            category="other",
            title="VoxLingua107 ECAPA-TDNN ONNX (초경량 언어 판별 · 무VRAM)",
            languages="107개 언어 초반 자동 판별 (CPU ONNX)",
            description="자동 스마트 모드에서 GPU ASR 모델을 적재·스왑하기 전에 초반 발화 언어를 0.1초 만에 판별하는 경량 CPU ONNX 모델입니다.",
            approx_gb=0.08,
            preset_id=None,
            is_active_default=bool(getattr(settings, "enable_pre_asr_lid_onnx", True)),
            recommended=True,
        ),
        ModelCatalogSpec(
            model_id="KimberleyJensen/Mel-Band-RoFormer-Vocal-Separation",
            category="other",
            title="Mel-Band RoFormer (배경음·효과음 보존 보컬 분리 SOTA)",
            languages="모든 언어 · BGM/SFX 보존 AI 더빙",
            description="arXiv:2310.01809 기반 SOTA 음원 분리 모델입니다. AI 더빙 시 원어 화자 목소리만 제거하고 배경음악·효과음을 유지합니다(audio-separator 연동).",
            approx_gb=0.87,
            preset_id="vocal_separation",
            is_active_default=False,
            recommended=True,
        ),
    ]
    return specs


def _repo_id_to_cache_dirname(model_id: str) -> str:
    owner, repo = model_id.split("/", 1)
    return f"models--{owner}--{repo}"


def _cache_dirname_to_repo_id(dirname: str) -> Optional[str]:
    if not dirname.startswith("models--"):
        return None
    parts = dirname[len("models--") :].split("--", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    return f"{parts[0]}/{parts[1]}"


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def _has_snapshot_files(model_dir: Path) -> bool:
    snap_dir = model_dir / "snapshots"
    if not snap_dir.is_dir():
        return False
    for f in snap_dir.rglob("*"):
        if f.is_file() and f.stat().st_size > 0:
            return True
    return False


class ModelStorageService:
    """로컬 HuggingFace 모델 캐시 조회·온디맨드 다운로드·삭제 관리자."""

    def __init__(
        self,
        settings: AppSettings,
        *,
        unload_hook: Optional[Callable[[], None]] = None,
        busy_check: Optional[Callable[[], bool]] = None,
        downloader_fn: Optional[Callable[[str, str, Path], None]] = None,
    ) -> None:
        self._settings = settings
        self._models_dir = settings.resolve_path(settings.models_cache_dir)
        self._models_dir.mkdir(parents=True, exist_ok=True)
        self._unload_hook = unload_hook
        self._busy_check = busy_check
        self._downloader_fn = downloader_fn or self._default_download
        self._lock = threading.Lock()
        self._download_states: dict[str, dict[str, str]] = {}
        self._bundle_state: dict[str, Any] = {
            "state": "idle",
            "bundle_id": "",
            "current_model": "",
            "completed": 0,
            "total": 0,
            "failed_models": [],
            "message": "",
        }

    @staticmethod
    def _validate_model_id(model_id: str) -> str:
        clean = (model_id or "").strip()
        if (
            not _REPO_ID_RE.match(clean)
            or ".." in clean
            or clean.startswith(".")
            or clean.endswith(".")
        ):
            raise ValueError(f"올바르지 않은 모델 ID 형식입니다: {model_id}")
        return clean

    @staticmethod
    def _default_download(model_id: str, category: str, cache_dir: Path) -> None:
        low_id = model_id.lower()
        if "parakeet" in low_id:
            from core.infra.asr.parakeet_adapter import download_parakeet_int8_snapshot

            download_parakeet_int8_snapshot(model_id, cache_dir=cache_dir)
        elif category == "asr" and "qwen3-asr" not in low_id:
            from faster_whisper.utils import download_model

            download_model(model_id, cache_dir=str(cache_dir))
        elif "gguf" in low_id:
            from huggingface_hub import hf_hub_download
            from core.infra.translation.llama_cpp_adapter import infer_gguf_filename

            hf_hub_download(
                repo_id=model_id,
                filename=infer_gguf_filename(model_id),
                cache_dir=str(cache_dir),
            )
        else:
            from huggingface_hub import snapshot_download

            snapshot_download(model_id, cache_dir=str(cache_dir))

    def _spec_map(self) -> dict[str, ModelCatalogSpec]:
        return {spec.model_id: spec for spec in build_default_catalog(self._settings)}

    def list_models(self) -> dict[str, Any]:
        """설치 여부, 실 디스크 점유 용량, 다운로드 상태를 포함한 모델 목록을 반환합니다."""
        self._models_dir.mkdir(parents=True, exist_ok=True)
        spec_map = self._spec_map()
        seen_ids: set[str] = set()
        items: list[dict[str, Any]] = []

        # 1) 카탈로그 우선 정렬
        ordered_specs: list[ModelCatalogSpec] = list(spec_map.values())

        # 2) 캐시 디렉터리 내 미등록 추가 모델도 누락 없이 스캔
        for entry in sorted(self._models_dir.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir():
                continue
            repo_id = _cache_dirname_to_repo_id(entry.name)
            if repo_id and repo_id not in spec_map and repo_id not in _RETIRED_MODEL_IDS:
                ordered_specs.append(
                    ModelCatalogSpec(
                        model_id=repo_id,
                        category="other",
                        title=repo_id,
                        languages="사용자 추가 캐시 모델",
                        description="로컬 캐시에 존재하는 사용자/기타 모델입니다.",
                        approx_gb=0.0,
                        preset_id=None,
                        is_active_default=False,
                    )
                )

        with self._lock:
            dl_snapshot = {k: dict(v) for k, v in self._download_states.items()}
            bundle_snapshot = dict(self._bundle_state)
            bundle_snapshot["failed_models"] = list(bundle_snapshot.get("failed_models") or [])

        total_used_bytes = 0
        installed_map: dict[str, bool] = {}
        for spec in ordered_specs:
            if spec.model_id in seen_ids:
                continue
            seen_ids.add(spec.model_id)
            cache_dir = self._models_dir / _repo_id_to_cache_dirname(spec.model_id)
            used_bytes = _dir_size_bytes(cache_dir) if cache_dir.is_dir() else 0
            total_used_bytes += used_bytes
            installed = cache_dir.is_dir() and _has_snapshot_files(cache_dir)
            installed_map[spec.model_id] = installed
            runtime_ready = True
            if spec.category == "tts" and spec.preset_id in ("qwen3", "qwen3_clone"):
                runtime_ready = self._settings.resolve_path(self._settings.qwen_tts_python).is_file()
            dl_info = dl_snapshot.get(spec.model_id, {"state": "idle", "message": ""})
            items.append(
                {
                    "model_id": spec.model_id,
                    "category": spec.category,
                    "title": spec.title,
                    "languages": spec.languages,
                    "description": spec.description,
                    "approx_gb": spec.approx_gb,
                    "preset_id": spec.preset_id,
                    "is_active_default": spec.is_active_default,
                    "recommended": spec.recommended,
                    "installed": installed,
                    "runtime_ready": runtime_ready,
                    "installed_bytes": used_bytes,
                    "installed_mb": round(used_bytes / (1024 * 1024), 1),
                    "installed_gb": round(used_bytes / (1024**3), 2),
                    "download_state": dl_info.get("state", "idle"),
                    "download_message": dl_info.get("message", ""),
                }
            )

        bundles: list[dict[str, Any]] = []
        for bundle_id, bundle_spec in MODEL_BUNDLES.items():
            model_ids = list(bundle_spec["models"])
            installed_count = sum(1 for mid in model_ids if installed_map.get(mid))
            missing_gb = round(
                sum(
                    spec_map[mid].approx_gb
                    for mid in model_ids
                    if not installed_map.get(mid) and mid in spec_map
                ),
                2,
            )
            bundles.append(
                {
                    "bundle_id": bundle_id,
                    "title": bundle_spec["title"],
                    "description": bundle_spec["description"],
                    "min_vram_gb": bundle_spec["min_vram_gb"],
                    "models": model_ids,
                    "total_models": len(model_ids),
                    "installed_count": installed_count,
                    "approx_missing_gb": missing_gb,
                    "all_installed": installed_count == len(model_ids),
                }
            )

        usage = shutil.disk_usage(self._models_dir)
        return {
            "models_dir": str(self._models_dir),
            "total_used_bytes": total_used_bytes,
            "total_used_gb": round(total_used_bytes / (1024**3), 2),
            "disk_free_bytes": usage.free,
            "disk_free_gb": round(usage.free / (1024**3), 1),
            "models": items,
            "bundles": bundles,
            "bundle_state": bundle_snapshot,
        }

    def start_download(self, model_id: str) -> dict[str, Any]:
        """백그라운드 스레드로 지정 모델을 다운로드합니다."""
        clean_id = self._validate_model_id(model_id)
        if clean_id in _RETIRED_MODEL_IDS:
            raise ValueError(f"평가 후 지원 목록에서 제외한 모델입니다: {clean_id}")
        spec = self._spec_map().get(clean_id)
        category = spec.category if spec else "asr"

        with self._lock:
            cur = self._download_states.get(clean_id, {})
            if cur.get("state") == "downloading":
                return {"model_id": clean_id, "state": "downloading", "started": False}
            self._download_states[clean_id] = {
                "state": "downloading",
                "message": "모델 파일 다운로드 중...",
            }

        def _worker() -> None:
            try:
                logger.info("모델 온디맨드 다운로드 시작: %s (%s)", clean_id, category)
                self._downloader_fn(clean_id, category, self._models_dir)
                with self._lock:
                    self._download_states[clean_id] = {
                        "state": "completed",
                        "message": "다운로드 완료",
                    }
                logger.info("모델 온디맨드 다운로드 완료: %s", clean_id)
            except Exception as exc:
                logger.exception("모델 다운로드 실패 (%s): %s", clean_id, exc)
                with self._lock:
                    self._download_states[clean_id] = {
                        "state": "failed",
                        "message": f"다운로드 실패: {exc}",
                    }

        threading.Thread(
            target=_worker,
            name=f"model-dl-{clean_id.replace('/', '_')}",
            daemon=True,
        ).start()
        return {"model_id": clean_id, "state": "downloading", "started": True}

    def start_bundle_download(self, bundle_id: str = "standard") -> dict[str, Any]:
        """선택한 AI 모델 번들의 미설치 모델들을 순차 백그라운드 작업으로 일괄 다운로드합니다."""
        clean_bundle = str(bundle_id or "standard").strip().lower()
        bundle_spec = MODEL_BUNDLES.get(clean_bundle)
        if bundle_spec is None:
            raise ValueError(f"알 수 없는 모델 번들입니다: {bundle_id}")

        with self._lock:
            if self._bundle_state.get("state") == "downloading":
                return dict(self._bundle_state, started=False)

        missing: list[str] = []
        for mid in bundle_spec["models"]:
            cache_dir = self._models_dir / _repo_id_to_cache_dirname(mid)
            if not (cache_dir.is_dir() and _has_snapshot_files(cache_dir)):
                missing.append(mid)

        if not missing:
            with self._lock:
                self._bundle_state = {
                    "state": "completed",
                    "bundle_id": clean_bundle,
                    "current_model": "",
                    "completed": len(bundle_spec["models"]),
                    "total": len(bundle_spec["models"]),
                    "failed_models": [],
                    "message": "모든 기본 모델이 이미 설치되어 있습니다.",
                }
                return dict(self._bundle_state, started=False)

        spec_map = self._spec_map()
        total = len(missing)
        with self._lock:
            self._bundle_state = {
                "state": "downloading",
                "bundle_id": clean_bundle,
                "current_model": missing[0],
                "completed": 0,
                "total": total,
                "failed_models": [],
                "message": f"일괄 설치 준비 중 (0/{total})",
            }

        def _bundle_worker() -> None:
            failed: list[str] = []
            completed = 0
            for idx, mid in enumerate(missing, start=1):
                spec = spec_map.get(mid)
                category = spec.category if spec else "asr"
                with self._lock:
                    self._bundle_state.update(
                        {
                            "current_model": mid,
                            "completed": completed,
                            "message": f"({idx}/{total}) {mid} 다운로드 중...",
                        }
                    )
                    self._download_states[mid] = {
                        "state": "downloading",
                        "message": f"패키지 일괄 설치 중 ({idx}/{total})",
                    }
                try:
                    self._downloader_fn(mid, category, self._models_dir)
                    completed += 1
                    with self._lock:
                        self._download_states[mid] = {
                            "state": "completed",
                            "message": "다운로드 완료",
                        }
                except Exception as exc:
                    logger.exception("번들 모델 다운로드 실패 (%s): %s", mid, exc)
                    failed.append(mid)
                    with self._lock:
                        self._download_states[mid] = {
                            "state": "failed",
                            "message": f"다운로드 실패: {exc}",
                        }

            with self._lock:
                self._bundle_state = {
                    "state": "failed" if failed else "completed",
                    "bundle_id": clean_bundle,
                    "current_model": "",
                    "completed": completed,
                    "total": total,
                    "failed_models": failed,
                    "message": (
                        f"일부 모델({len(failed)}개) 다운로드에 실패했습니다."
                        if failed
                        else f"기본 AI 패키지 {total}종 설치를 완료했습니다."
                    ),
                }

        threading.Thread(
            target=_bundle_worker,
            name=f"model-bundle-{clean_bundle}",
            daemon=True,
        ).start()
        return {**self._bundle_state, "started": True}

    def delete_model(self, model_id: str) -> dict[str, Any]:
        """지정 모델 캐시 디렉터리를 안전하게 삭제해 디스크 공간을 확보합니다."""
        clean_id = self._validate_model_id(model_id)
        if self._busy_check and self._busy_check():
            raise ModelBusyError("실행 중인 작업 또는 실시간 플레이어 세션을 먼저 중단해 주세요.")

        with self._lock:
            if self._download_states.get(clean_id, {}).get("state") == "downloading":
                raise ModelBusyError("다운로드가 진행 중인 모델은 삭제할 수 없습니다.")

        dirname = _repo_id_to_cache_dirname(clean_id)
        target_dir = (self._models_dir / dirname).resolve()
        if target_dir.parent != self._models_dir.resolve():
            raise ValueError("잘못된 모델 저장소 경로입니다.")
        if not target_dir.exists():
            raise FileNotFoundError(f"삭제할 모델 캐시가 존재하지 않습니다: {clean_id}")

        # Windows mmap 파일 잠금 방지를 위해 로드된 GPU 엔진을 먼저 언로드
        if self._unload_hook:
            try:
                self._unload_hook()
            except Exception as exc:
                logger.warning("모델 삭제 전 언로드 중 경고: %s", exc)
        gc.collect()
        release_cuda_memory()

        freed_bytes = _dir_size_bytes(target_dir)
        shutil.rmtree(target_dir)

        lock_dir = (self._models_dir / ".locks" / dirname).resolve()
        if lock_dir.exists() and str(lock_dir).startswith(str(self._models_dir.resolve())):
            shutil.rmtree(lock_dir, ignore_errors=True)

        with self._lock:
            self._download_states.pop(clean_id, None)

        logger.info("모델 캐시 삭제 완료: %s (%.1f MB 확보)", clean_id, freed_bytes / (1024**2))
        return {
            "model_id": clean_id,
            "freed_bytes": freed_bytes,
            "freed_mb": round(freed_bytes / (1024**2), 1),
        }

    def prune_non_default_models(self) -> dict[str, Any]:
        """현재 기본 프리셋에 속하지 않는 미사용 캐시 모델을 일괄 삭제합니다."""
        if self._busy_check and self._busy_check():
            raise ModelBusyError("실행 중인 작업 또는 실시간 플레이어 세션을 먼저 중단해 주세요.")

        listing = self.list_models()
        deleted: list[str] = []
        total_freed = 0
        for item in listing["models"]:
            if item["installed"] and not item["is_active_default"]:
                res = self.delete_model(item["model_id"])
                deleted.append(item["model_id"])
                total_freed += int(res["freed_bytes"])

        return {
            "deleted_models": deleted,
            "freed_bytes": total_freed,
            "freed_gb": round(total_freed / (1024**3), 2),
        }
