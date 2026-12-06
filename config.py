"""SnapPlayer 중앙 설정 관리 모듈.

환경 변수(.env) 및 기본 설정을 중앙에서 로드하고,
오디오/ASR/번역/자막 출력/캐시 경로를 일관되게 제공합니다.
"""

from __future__ import annotations

import json
import os
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Optional
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from core.infra.port_helper import load_app_port_spec


BASE_DIR = Path(__file__).resolve().parent
_DEFAULT_PORT = int(load_app_port_spec("snapplayer", 4900)["port"])

_PROJECT_MANIFEST = BASE_DIR / "pyproject.toml"
IS_SOURCE_CHECKOUT = _PROJECT_MANIFEST.is_file()
if IS_SOURCE_CHECKOUT:
    with _PROJECT_MANIFEST.open("rb") as manifest:
        APP_VERSION = tomllib.load(manifest)["project"]["version"]
else:
    try:
        APP_VERSION = version("snapplayer")
    except PackageNotFoundError:
        APP_VERSION = "0+unknown"


def resolve_app_data_root(base_dir: Optional[Path] = None) -> Path:
    """소스 체크아웃·wheel 설치 여부에 따라 쓰기 가능한 데이터 루트를 결정합니다."""
    override = (os.environ.get("SNAPPLAYER_DATA_DIR") or os.environ.get("SUBSTREAM_DATA_DIR") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    root = BASE_DIR if base_dir is None else Path(base_dir).resolve()
    if (root / "pyproject.toml").is_file():
        return root
    if sys.platform == "win32":
        local_base = (os.environ.get("LOCALAPPDATA") or "").strip()
        base = Path(local_base).expanduser() if local_base else (Path.home() / "AppData" / "Local")
        return (base / "SnapPlayer").resolve()
    xdg_base = (os.environ.get("XDG_DATA_HOME") or "").strip()
    base = Path(xdg_base).expanduser() if xdg_base else (Path.home() / ".local" / "share")
    return (base / "SnapPlayer").resolve()


APP_DATA_ROOT = resolve_app_data_root(BASE_DIR)
DATA_DIR = APP_DATA_ROOT / "data"
OUTPUT_DIR = APP_DATA_ROOT / "output"
_ENV_FILE_PATH = (APP_DATA_ROOT / ".env") if (APP_DATA_ROOT / ".env").is_file() else (BASE_DIR / ".env")

try:
    from core.runtime_env import ensure_runtime_bin_on_path

    ensure_runtime_bin_on_path(DATA_DIR / "runtime" / "bin")
except Exception:
    pass


class AppSettings(BaseSettings):
    """애플리케이션 전역 설정 모델."""

    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE_PATH),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 웹 스튜디오 서버 설정
    substream_host: str = Field(
        default="127.0.0.1",
        validation_alias=AliasChoices("SNAPPLAYER_HOST", "SUBSTREAM_HOST"),
    )
    substream_port: int = Field(
        default=_DEFAULT_PORT,
        validation_alias=AliasChoices("SNAPPLAYER_PORT", "SUBSTREAM_PORT"),
    )

    # 외부 실행 바이너리 경로
    ffmpeg_bin: str = Field(default="ffmpeg")
    ffprobe_bin: str = Field(default="ffprobe")
    whisperjav_bin: str = Field(default="whisperjav")
    yt_dlp_bin: Optional[str] = Field(default=None)
    llama_cpp_dir: Path = Field(default=DATA_DIR / "runtime" / "llama_cpp")

    # ASR 기본 설정 (RTX 4080 실측 검증 완료 기본값: large-v3 + 저잡음 VAD + word_timestamps)
    default_asr_backend: str = Field(default="faster_whisper")
    default_asr_preset: str = Field(default="accurate_v3")
    default_asr_model: str = Field(default="Systran/faster-whisper-large-v3")
    default_source_lang: str = Field(default="auto")
    default_compute_type: str = Field(default="float16")
    default_device: str = Field(default="cuda")
    enable_pre_asr_lid_onnx: bool = Field(default=True)
    pre_asr_lid_model_repo: str = Field(default="christopherthompson81/voxlingua107-lid-onnx")
    vad_backend: str = Field(default="auto")  # auto | firered | silero
    firered_vad_model_repo: str = Field(default="tardigrade-doc/FireRedVAD_onnx")
    firered_vad_smooth_window: int = Field(default=5, ge=1, le=21)
    firered_vad_threshold: float = Field(default=0.40, ge=0.10, le=0.90)
    auto_smart_ja_preset: str = Field(default="accurate_v3")  # accurate_v3 | anime_whisper
    asr_transcription_policy: str = Field(default="intended")  # intended | verbatim (CrisperWhisper 2.0)
    vibevoice_api_url: str = Field(default="")  # 로컬 VibeASR.cpp / vLLM VibeVoice-ASR 엔드포인트
    vibevoice_timeout_sec: float = Field(default=120.0, ge=5.0, le=600.0)
    diarizer_enable_arrival_cache: bool = Field(default=True)  # Sortformer 도착 순서 앵커 캐시
    diarizer_max_speakers: int = Field(default=6, ge=2, le=8)
    diarizer_sortformer_model: str = Field(default="nvidia/diar_streaming_sortformer_4spk-v2")

    # 번역 기본 설정 (RTX 4080 권장: Index-Translate 9B GGUF — 고속·경량 VRAM·정확 일/영/중 자막)
    default_translator: str = Field(default="llm_local")
    default_local_llm_model: str = Field(default="IndexTeam/Index-Translate-9B-GGUF")
    default_summary_local_llm_model: str = Field(default="unsloth/Qwen3-4B-Instruct-2507-GGUF")
    default_target_lang: str = Field(default="auto")

    # OpenAI 호환 LLM 번역 설정 (Ollama / LM Studio / vLLM / DeepSeek 등)
    llm_base_url: str = Field(default="http://localhost:11434/v1")
    llm_api_key: str = Field(default="ollama")
    llm_model: str = Field(default="qwen2.5:14b")
    llm_batch_size: int = Field(default=12)
    llm_context_lines: int = Field(default=3)

    # Phase 2: 실시간 스트리밍 플레이어 선행 버퍼/적응형 배치 설정
    live_default_buffer_mode: str = Field(default="lookahead_3m")  # lookahead_3m | full
    live_default_lookahead_sec: float = Field(default=180.0)  # 기본 3분 선행 버퍼
    live_min_lookahead_sec: float = Field(default=180.0)
    live_max_lookahead_sec: float = Field(default=180.0)
    live_first_chunk_sec: float = Field(default=18.0)  # 초기/스킵 직후 초고속 첫 자막용 짧은 청크
    live_chunk_sec: float = Field(default=30.0)  # 일반/워밍업 청크 길이
    live_full_chunk_sec: float = Field(default=180.0)  # Full 모드 기본 대용량 청크 길이 (3분 단위)
    live_full_long_chunk_sec: float = Field(default=360.0)  # 10분 초과 장편 영상 Full 안정화 청크 (6분 단위)
    live_full_asr_batch_size: int = Field(default=4)  # Full/대용량 청크 BatchedInferencePipeline GPU 배치 크기 (16GB VRAM 공존 안전값)
    live_gguf_group_size: int = Field(default=6)  # GGUF llama.cpp 프롬프트당 묶음 문장 수 (시스템 프롬프트 프리필 절감 + 줄 수 불일치 시 자동 이진 분할)
    live_full_llm_group_size: int = Field(default=10)  # Transformers 폴백 시 서브그룹 문장 수
    live_full_llm_parallel_groups: int = Field(default=6)  # 로컬 LLM 최대 동시 병렬 슬롯 수 (가용 VRAM에 따라 동적 상한 조정)
    live_chunk_overlap_sec: float = Field(default=2.5)
    live_adaptive_batch_schedule: list[int] = Field(default_factory=lambda: [2, 4, 8])
    retained_player_sessions: int = Field(default=8, ge=2, le=100)
    retained_batch_jobs: int = Field(default=8, ge=2, le=100)

    # 유튜브 고화질 Range 스트리밍 프록시 & 선행 캐시 설정
    stream_proxy_cache_mb: int = Field(default=128, ge=16, le=1024)
    stream_proxy_block_kb: int = Field(default=2048, ge=256, le=8192)
    stream_proxy_prefetch_blocks: int = Field(default=3, ge=0, le=8)
    stream_proxy_prefetch_concurrency: int = Field(default=2, ge=1, le=4)
    youtube_cache_max_mb: int = Field(default=1024, ge=0, le=102400)  # 기본 1GB (0=무제한)
    youtube_cookie_mode: str = Field(default="auto")  # auto | file | browser | none
    youtube_cookie_browser: str = Field(default="firefox")  # firefox | chrome | edge | brave | whale | opera
    youtube_cookies_path: Path = Field(default=DATA_DIR / "youtube_cookies.txt")

    # 실시간 AI 더빙(TTS) 및 화자 성별/음색 자동 매칭 설정
    default_tts_engine: str = Field(default="supertonic")
    default_tts_voice: str = Field(default="F1")
    default_tts_speed: float = Field(default=1.08, ge=0.7, le=1.6)
    default_tts_steps: int = Field(default=5, ge=2, le=12)
    edge_tts_default_voice: str = Field(default="ko-KR-SunHiNeural")
    edge_tts_timeout_sec: float = Field(default=6.0, ge=1.5, le=30.0)
    edge_tts_fallback_engine: str = Field(default="supertonic")
    tts_cache_max_bytes: int = Field(default=96 * 1024 * 1024, ge=8 * 1024 * 1024, le=512 * 1024 * 1024)
    qwen_tts_python: Path = Field(
        default=DATA_DIR / "runtime" / "qwen_tts_venv" / "Scripts" / "python.exe"
    )
    qwen_tts_custom_model: str = Field(default="Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice")
    qwen_tts_clone_model: str = Field(default="Qwen/Qwen3-TTS-12Hz-0.6B-Base")
    qwen_tts_device: str = Field(default="cuda:0")
    qwen_tts_dtype: str = Field(default="bfloat16")
    qwen_tts_chunk_size: int = Field(default=6, ge=2, le=24)
    indextts_api_url: str = Field(default="")  # 로컬 IndexTTS 2 / 2.5 HTTP 서버 주소 (예: http://127.0.0.1:7865)
    indextts_model_id: str = Field(default="IndexTeam/IndexTTS-2.5")
    indextts_timeout_sec: float = Field(default=20.0, ge=3.0, le=120.0)
    enable_isochronous_dubbing: bool = Field(default=True)  # True 시 원어 발화 슬롯 길이에 맞춘 등시성 더빙 활성
    enable_adaptive_degradation: bool = Field(default=True)  # True 시 버퍼 고갈 예측 기반 4단계 적응 경량화 활성
    enable_closed_loop_dubbing: bool = Field(default=True)  # True 시 TTS 원시 길이 초과(>=1.35x) 구간 1회 자동 재압축 폐루프 활성
    enable_speaker_gender_onnx: bool = Field(default=True)
    speaker_gender_w2v2_subdir: str = Field(default="w2v2_age_gender_6")
    speaker_gender_w2v2_url: str = Field(
        default="https://zenodo.org/records/7761387/files/w2v2-L-robust-6-age-gender.25c844af-1.1.1.zip"
    )
    speaker_gender_model_repo: str = Field(default="Alice-Sabrina-Ivy/voice-gender-classifier-onnx-q8")
    speaker_gender_model_file: str = Field(default="onnx/model_quantized.onnx")
    enable_speaker_embedding_onnx: bool = Field(default=True)
    speaker_embedding_model_repo: str = Field(default="Wespeaker/wespeaker-voxceleb-campplus-LM")
    speaker_embedding_model_file: str = Field(default="voxceleb_CAM++_LM.onnx")

    # 음원 분리(BGM/SFX 보존 AI 더빙) 및 음성 향상(ClearerVoice) 설정
    vocal_separation_backend: str = Field(default="auto")  # auto | mel_band_roformer | ffmpeg_center_cancel
    vocal_separation_model: str = Field(default="model_bs_roformer_ep_317_sdr_12.9755.ckpt")
    vocal_separation_cache_mb: int = Field(default=512, ge=64, le=8192)
    enable_speech_enhancer: bool = Field(default=False)
    speech_enhancer_model: str = Field(default="MossFormer2_SE_48K")

    # GPU VRAM 유휴 자동 회수(Idle TTL) 설정 (0=비활성화)
    gpu_idle_ttl_sec: float = Field(default=180.0, ge=0.0, le=3600.0)
    gpu_aux_idle_ttl_sec: float = Field(default=60.0, ge=0.0, le=1800.0)
    gpu_idle_check_interval_sec: float = Field(default=15.0, ge=1.0, le=120.0)

    # 키프레임 화면 텍스트 OCR / VLM 멀티모달 맥락 추출 → 자동 용어집·핫워드 주입 설정
    enable_visual_context_extraction: bool = Field(default=True)
    visual_context_backend: str = Field(default="auto")  # auto | rapidocr | vlm
    visual_context_max_frames: int = Field(default=6, ge=1, le=16)
    vlm_base_url: str = Field(default="")  # OpenAI-호환 VLM 서버 (예: http://127.0.0.1:8081/v1)
    vlm_model: str = Field(default="Qwen/Qwen3-VL-4B-Instruct")
    vlm_api_key: str = Field(default="")
    vlm_timeout_sec: float = Field(default=30.0, ge=5.0, le=120.0)

    # 디렉터리 및 데이터 저장소 경로 (wheel 설치 시 쓰기 가능한 사용자 데이터 루트 사용)
    output_dir: Path = Field(default=OUTPUT_DIR)
    cache_db_path: Path = Field(default=DATA_DIR / "translation_cache.db")
    session_state_db_path: Path = Field(default=DATA_DIR / "session_states.db")
    summary_db_path: Path = Field(default=DATA_DIR / "summary_cache.db")
    chapter_db_path: Path = Field(default=DATA_DIR / "chapter_cache.db")
    domain_memory_db_path: Path = Field(default=DATA_DIR / "domain_memory.db")
    runtime_prefs_path: Path = Field(default=DATA_DIR / "runtime_prefs.json")
    jobs_dir: Path = Field(default=DATA_DIR / "jobs")
    temp_dir: Path = Field(default=DATA_DIR / "tmp")
    youtube_cache_dir: Path = Field(default=DATA_DIR / "youtube_cache")
    models_cache_dir: Path = Field(default=DATA_DIR / "models")

    def resolve_path(self, path_value: Path) -> Path:
        """상대 경로를 쓰기 가능한 데이터 루트 기준 절대 경로로 변환합니다."""
        if path_value.is_absolute():
            return path_value
        return (APP_DATA_ROOT / path_value).resolve()

    def ensure_directories(self) -> None:
        """필수 런타임 디렉터리를 사전에 생성합니다."""
        for raw_path in (
            self.output_dir,
            self.cache_db_path.parent,
            self.session_state_db_path.parent,
            self.summary_db_path.parent,
            self.chapter_db_path.parent,
            self.domain_memory_db_path.parent,
            self.runtime_prefs_path.parent,
            self.jobs_dir,
            self.temp_dir,
            self.youtube_cache_dir,
            self.models_cache_dir,
        ):
            self.resolve_path(raw_path).mkdir(parents=True, exist_ok=True)


# 사전 정의된 ASR 프리셋 테이블 (WhisperJAV 연구 및 RTX 4080 실영상 벤치마크 반영)
RECOMMENDED_ASR_PRESET_BY_LANG: dict[str, str] = {
    "ja": "accurate_v3",
    "en": "english_fast",
    "es": "english_fast",
    "fr": "english_fast",
    "de": "english_fast",
    "zh": "accurate_v3",
    "ko": "accurate_v3",
    "auto": "accurate_v3",
}


ASR_PRESETS: dict[str, dict] = {
    "accurate_v3": {
        "label": "자동·통합 초정밀 · Large-v3 공통 추천 (일·영·다국어)",
        "short_label": "Large-v3 통합 추천",
        "description": "원본 언어 '자동 감지' 시 유튜브 원어 트랙·초경량 무VRAM 음성 LID로 초반 언어를 먼저 판별해 영·유럽어는 Parakeet v3(무VRAM), 그 외 언어(일·중·다국어)는 Large-v3로 스왑 없이 바로 실행합니다.",
        "recommended": True,
        "recommended_langs": ["auto", "ja", "en", "zh"],
        "model": "Systran/faster-whisper-large-v3",
        "vad_filter": True,
        "vad_parameters": {
            "threshold": 0.28,
            "min_speech_duration_ms": 140,
            "max_speech_duration_s": 15.0,
            "min_silence_duration_ms": 250,
            "speech_pad_ms": 150,
        },
        "beam_size": 5,
        "condition_on_previous_text": False,
        "repetition_penalty": 1.1,
        "no_repeat_ngram_size": 3,
        "no_speech_threshold": 0.70,
        "compression_ratio_threshold": 2.0,
        "log_prob_threshold": -1.0,
        "hallucination_silence_threshold": 1.2,
        "word_timestamps": True,
        "audio_filter": "highpass=f=80,lowpass=f=7800",
    },
    "english_fast": {
        "label": "영어·유럽어 · Parakeet v3 초고속 (추천 · 무VRAM)",
        "short_label": "Parakeet v3 · 무VRAM",
        "description": "NVIDIA Parakeet-TDT-0.6B-v3 INT8 ONNX 엔진으로 GPU VRAM 점유 없이(0MB) 영어·유럽 25개국어를 초고속·고정확도 구두점으로 인식합니다.",
        "recommended": True,
        "recommended_langs": ["en"],
        "backend": "parakeet_onnx",
        "model": "istupakov/parakeet-tdt-0.6b-v3-onnx",
        "vad_filter": True,
        "vad_parameters": {
            "threshold": 0.28,
            "min_speech_duration_ms": 140,
            "max_speech_duration_s": 26.0,
            "min_silence_duration_ms": 250,
            "speech_pad_ms": 150,
        },
        "beam_size": 5,
        "condition_on_previous_text": False,
        "repetition_penalty": 1.1,
        "no_repeat_ngram_size": 3,
        "no_speech_threshold": 0.65,
        "compression_ratio_threshold": 2.0,
        "log_prob_threshold": -1.0,
        "hallucination_silence_threshold": 1.2,
        "word_timestamps": True,
        "audio_filter": "highpass=f=80,lowpass=f=7800",
    },
    "realtime_turbo": {
        "label": "고속 Large-v3-Turbo (초고속 · 저지연)",
        "description": "large-v3-turbo + 단어별 타임스탬프 + 저음량 VAD(0.25) 조합의 초고속 프리셋",
        "recommended": False,
        "model": "deepdml/faster-whisper-large-v3-turbo-ct2",
        "vad_filter": True,
        "vad_parameters": {
            "threshold": 0.25,
            "min_speech_duration_ms": 150,
            "max_speech_duration_s": 8.0,
            "min_silence_duration_ms": 250,
            "speech_pad_ms": 150,
        },
        "beam_size": 3,
        "condition_on_previous_text": False,
        "repetition_penalty": 1.1,
        "no_repeat_ngram_size": 3,
        "no_speech_threshold": 0.70,
        "compression_ratio_threshold": 2.2,
        "log_prob_threshold": -1.0,
        "hallucination_silence_threshold": 1.5,
        "word_timestamps": True,
        "audio_filter": "highpass=f=80,lowpass=f=7800",
    },
    "high_accuracy_v3": {
        "label": "초정밀 Large-v3 (다국어 최고 정확도)",
        "description": "긴 문맥과 다국어/혼합 발화에 가장 높은 정확도를 제공하는 Large-v3 프리셋",
        "recommended": False,
        "model": "Systran/faster-whisper-large-v3",
        "vad_filter": True,
        "vad_parameters": {
            "threshold": 0.48,
            "min_speech_duration_ms": 200,
            "max_speech_duration_s": 10.0,
            "min_silence_duration_ms": 400,
            "speech_pad_ms": 250,
        },
        "beam_size": 5,
        "condition_on_previous_text": False,
        "repetition_penalty": 1.12,
        "no_repeat_ngram_size": 3,
        "no_speech_threshold": 0.6,
        "compression_ratio_threshold": 2.2,
        "log_prob_threshold": -1.0,
        "hallucination_silence_threshold": 1.5,
        "word_timestamps": True,
        "audio_filter": "highpass=f=80,lowpass=f=7800",
    },
    "anime_whisper": {
        "label": "Anime-Whisper (일본 애니메이션·감정 연기 특화)",
        "description": "일본 애니메이션·성우 발성·배경음(BGM) 환경에 미세조정된 CTranslate2 모델입니다. 단어 타임스탬프와 Silero VAD로 정밀 싱크를 맞춥니다.",
        "recommended": False,
        "backend": "faster_whisper",
        "model": "quantumcookie/anime-whisper-ct2-fp16",
        "vad_filter": True,
        "vad_parameters": {
            "threshold": 0.35,
            "min_speech_duration_ms": 140,
            "max_speech_duration_s": 10.0,
            "min_silence_duration_ms": 260,
            "speech_pad_ms": 180,
        },
        "beam_size": 5,
        "condition_on_previous_text": False,
        "repetition_penalty": 1.1,
        "no_repeat_ngram_size": 3,
        "no_speech_threshold": 0.68,
        "compression_ratio_threshold": 2.0,
        "log_prob_threshold": -1.0,
        "hallucination_silence_threshold": None,
        "word_timestamps": True,
        "audio_filter": "highpass=f=80,lowpass=f=7800",
    },
    "qwen3_asr_fast": {
        "label": "Qwen3-ASR 0.6B (고속 다국어·일본어 차세대 엔진)",
        "description": "Alibaba Qwen3-ASR 0.6B 네이티브 엔진 + Silero VAD 구간 분할. 고속 처리와 높은 다국어(일·영·중·한) 인식 정확도를 제공합니다.",
        "recommended": False,
        "backend": "qwen3_asr",
        "model": "Qwen/Qwen3-ASR-0.6B-hf",
        "vad_filter": True,
        "vad_parameters": {
            "threshold": 0.36,
            "min_speech_duration_ms": 160,
            "max_speech_duration_s": 12.0,
            "min_silence_duration_ms": 280,
            "speech_pad_ms": 180,
        },
        "word_timestamps": False,
        "audio_filter": "highpass=f=80,lowpass=f=7800",
    },
    "qwen3_asr_pro": {
        "label": "Qwen3-ASR 1.7B (초고정밀 다국어·일본어 차세대 엔진)",
        "description": "Alibaba Qwen3-ASR 1.7B 고정밀 네이티브 엔진 + Silero VAD 구간 분할. 난이도 높은 일본어·다국어 발화의 오인식을 크게 줄입니다.",
        "recommended": False,
        "backend": "qwen3_asr",
        "model": "Qwen/Qwen3-ASR-1.7B-hf",
        "vad_filter": True,
        "vad_parameters": {
            "threshold": 0.36,
            "min_speech_duration_ms": 160,
            "max_speech_duration_s": 12.0,
            "min_silence_duration_ms": 280,
            "speech_pad_ms": 180,
        },
        "word_timestamps": False,
        "audio_filter": "highpass=f=80,lowpass=f=7800",
    },
    "crisper_verbatim": {
        "label": "CrisperWhisper 2.0 (정밀 단어 타임스탬프 · 축어/의도 전환)",
        "short_label": "CrisperWhisper 2.0",
        "description": "arXiv:2607.18934 기반 CTranslate2 정밀 전사 엔진입니다. 단어 경계 정렬이 뛰어나며 추임새 제거(intended)와 축어 보존(verbatim) 정책을 전환할 수 있습니다.",
        "recommended": False,
        "backend": "crisper_whisper",
        "model": "nyralabs/CrisperWhisper2.0_large",
        "vad_filter": True,
        "vad_parameters": {
            "threshold": 0.30,
            "min_speech_duration_ms": 140,
            "max_speech_duration_s": 8.0,
            "min_silence_duration_ms": 240,
            "speech_pad_ms": 140,
        },
        "beam_size": 5,
        "condition_on_previous_text": False,
        "repetition_penalty": 1.1,
        "no_repeat_ngram_size": 3,
        "no_speech_threshold": 0.68,
        "compression_ratio_threshold": 2.0,
        "log_prob_threshold": -1.0,
        "hallucination_silence_threshold": 1.2,
        "word_timestamps": True,
        "audio_filter": "highpass=f=80,lowpass=f=7800",
    },
    "vibevoice_asr": {
        "label": "VibeVoice-ASR (장문 ASR + 화자분리 + 핫워드 통합)",
        "short_label": "VibeVoice-ASR",
        "description": "Microsoft VibeVoice-ASR (arXiv:2601.18184) 통합 어댑터. 로컬 VibeASR.cpp/vLLM 서버와 연동해 단일 패스로 타임스탬프·화자·용어집 핫워드 인식을 수행합니다.",
        "recommended": False,
        "backend": "vibevoice_asr",
        "model": "microsoft/VibeVoice-ASR",
        "vad_filter": False,
        "word_timestamps": False,
        "audio_filter": "highpass=f=80,lowpass=f=7800",
    },
    "moonshine_v2": {
        "label": "Moonshine v2 Streaming (초저지연 가변 윈도우 ONNX)",
        "short_label": "Moonshine v2",
        "description": "arXiv:2602.12241 에르고딕 슬라이딩 윈도우 스트리밍 인코더 어댑터. 30초 패딩 없이 가변 길이 음성을 초저지연으로 전사합니다.",
        "recommended": False,
        "backend": "moonshine_v2",
        "model": "UsefulSensors/moonshine-streaming-medium",
        "vad_filter": False,
        "word_timestamps": False,
        "audio_filter": "highpass=f=80,lowpass=f=7800",
    },
}


def resolve_asr_backend(asr_backend: str | None, asr_preset: str | None) -> str:
    """프리셋 메타데이터를 우선 반영해 실행할 ASR 백엔드 ID를 결정합니다."""
    requested = (asr_backend or "faster_whisper").strip().lower()
    if requested == "whisperjav_cli":
        return "whisperjav_cli"
    preset = ASR_PRESETS.get(asr_preset or "")
    if preset and preset.get("backend"):
        return str(preset["backend"]).strip().lower()
    return requested or "faster_whisper"


# 지원 언어 코드 및 표시명·지원 범위 매핑 테이블 (SSOT)
LANGUAGE_MAP: dict[str, dict[str, Any]] = {
    "ja": {"name": "일본어", "llm_name": "Japanese", "source_supported": True, "target_supported": True, "support_tier": "core"},
    "en": {"name": "영어", "llm_name": "English", "source_supported": True, "target_supported": True, "support_tier": "core"},
    "zh": {"name": "중국어", "llm_name": "Chinese", "source_supported": True, "target_supported": True, "support_tier": "core"},
    "ko": {"name": "한국어", "llm_name": "Korean", "source_supported": True, "target_supported": True, "support_tier": "core"},
    "es": {"name": "스페인어", "llm_name": "Spanish", "source_supported": True, "target_supported": False, "support_tier": "experimental"},
    "fr": {"name": "프랑스어", "llm_name": "French", "source_supported": True, "target_supported": False, "support_tier": "experimental"},
    "de": {"name": "독일어", "llm_name": "German", "source_supported": True, "target_supported": False, "support_tier": "experimental"},
    "auto": {"name": "자동 감지", "llm_name": "the source language", "source_supported": True, "target_supported": False, "support_tier": "core"},
    "mixed": {"name": "다국어 혼용", "llm_name": "the source language", "source_supported": True, "target_supported": False, "support_tier": "core"},
}


_SUPPORTED_OUTPUT_LANGS: frozenset[str] = frozenset({"ko", "en", "ja", "zh"})


def _map_locale_to_output_lang(raw_locale: Optional[str]) -> Optional[str]:
    low = str(raw_locale or "").strip().lower().replace("_", "-")
    if not low or low in ("c", "posix", "auto", "system"):
        return None
    base = low.split("-")[0].split(".")[0].strip()
    if base in _SUPPORTED_OUTPUT_LANGS:
        return base
    return "en"


def resolve_system_output_lang(default: str = "ko") -> str:
    """Windows/OS 표시 언어를 읽어 지원 출력 언어(ko/en/ja/zh)로 자동 매핑합니다."""
    env_override = (os.environ.get("SNAPPLAYER_DEFAULT_TARGET_LANG") or "").strip().lower()
    if env_override in _SUPPORTED_OUTPUT_LANGS:
        return env_override

    if sys.platform == "win32":
        try:
            import ctypes

            lcid = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            primary_lang_id = lcid & 0x3FF
            win_map = {
                0x12: "ko",  # LANG_KOREAN
                0x11: "ja",  # LANG_JAPANESE
                0x04: "zh",  # LANG_CHINESE
                0x09: "en",  # LANG_ENGLISH
            }
            if primary_lang_id in win_map:
                return win_map[primary_lang_id]
            if primary_lang_id:
                return "en"
        except Exception:
            pass

    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        mapped = _map_locale_to_output_lang(os.environ.get(env_key))
        if mapped:
            return mapped

    try:
        import locale

        loc = locale.getlocale()[0]
        mapped = _map_locale_to_output_lang(loc)
        if mapped:
            return mapped
    except Exception:
        pass

    return default if default in _SUPPORTED_OUTPUT_LANGS else "ko"


def get_supported_language_matrix() -> dict[str, list[dict[str, Any]]]:
    """UI·문서·API에서 공용으로 참조하는 입력/출력 언어 지원 범위 목록을 반환합니다."""
    sources = [
        {"code": code, **meta}
        for code, meta in LANGUAGE_MAP.items()
        if meta.get("source_supported")
    ]
    targets = [
        {"code": code, **meta}
        for code, meta in LANGUAGE_MAP.items()
        if meta.get("target_supported")
    ]
    return {"sources": sources, "targets": targets}


def apply_runtime_prefs(settings: AppSettings) -> None:
    """UI에서 변경한 영구 런타임 설정(예: 유튜브 캐시 상한)을 로드해 반영합니다."""
    prefs_path = settings.resolve_path(settings.runtime_prefs_path)
    if not prefs_path.is_file():
        return
    try:
        raw = json.loads(prefs_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(raw, dict):
        return
    if "youtube_cache_max_mb" in raw:
        try:
            val = int(raw["youtube_cache_max_mb"])
            if val == 0 or (256 <= val <= 102400):
                settings.youtube_cache_max_mb = val
        except (TypeError, ValueError):
            pass
    if isinstance(raw.get("youtube_cookie_mode"), str):
        cmode = raw["youtube_cookie_mode"].strip().lower()
        if cmode in {"auto", "file", "browser", "none"}:
            settings.youtube_cookie_mode = cmode
    if isinstance(raw.get("youtube_cookie_browser"), str):
        cbrowser = raw["youtube_cookie_browser"].strip().lower()
        if cbrowser in {"firefox", "chrome", "edge", "brave", "whale", "opera"}:
            settings.youtube_cookie_browser = cbrowser
    if isinstance(raw.get("youtube_cookies_path"), str) and raw["youtube_cookies_path"].strip():
        settings.youtube_cookies_path = Path(raw["youtube_cookies_path"].strip())
    if isinstance(raw.get("auto_smart_ja_preset"), str):
        ja_pref = raw["auto_smart_ja_preset"].strip().lower()
        if ja_pref in {"accurate_v3", "anime_whisper"}:
            settings.auto_smart_ja_preset = ja_pref


def save_runtime_prefs(settings: AppSettings, updates: dict[str, Any]) -> Path:
    """런타임 설정 변경분을 기존 JSON과 병합해 원자적으로 저장합니다."""
    prefs_path = settings.resolve_path(settings.runtime_prefs_path)
    prefs_path.parent.mkdir(parents=True, exist_ok=True)
    current: dict[str, Any] = {}
    if prefs_path.is_file():
        try:
            loaded = json.loads(prefs_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                current.update(loaded)
        except (OSError, ValueError):
            pass
    current.update(updates)
    tmp_path = prefs_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(current, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp_path, prefs_path)
    return prefs_path


def load_settings() -> AppSettings:
    """설정을 로드하고 필수 디렉터리 및 영구 사용자 설정을 초기화합니다."""
    settings = AppSettings()
    settings.ensure_directories()
    apply_runtime_prefs(settings)
    return settings
