"""확장 가능한 인터페이스(추상 기반 클래스) 정의.

모든 외부 의존성(FFmpeg, faster-whisper, WhisperJAV, NLLB, Ollama/LLM, 파일 저장소)은
아래 추상 인터페이스에 의존하여 OCP(개방-폐쇄 원칙) 및 교체가 용이한 구조를 보장합니다.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Union

from core.domain.models import (
    AsrSegment,
    MediaInfo,
    PipelineOptions,
    SavedSessionState,
    SubtitleSegment,
    VideoSummaryResult,
    VisualContextSnapshot,
    VocalSeparationResult,
)


class AudioExtractorInterface(ABC):
    """미디어 메타데이터 분석 및 오디오 추출 인터페이스."""

    @abstractmethod
    def probe(self, media_path: Union[Path, str]) -> MediaInfo:
        """미디어 파일(또는 원격 스트림 URL)의 길이/코덱/해상도 정보를 조회합니다."""

    @abstractmethod
    def extract_wav(
        self,
        media_path: Union[Path, str],
        output_wav_path: Path,
        *,
        sample_rate: int = 16000,
        audio_filter: Optional[str] = None,
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
    ) -> Path:
        """지정된 구간 또는 전체 미디어에서 16kHz 모노 WAV 오디오를 추출합니다."""


class AsrEngineInterface(ABC):
    """음성 인식(ASR) 백엔드 어댑터 인터페이스."""

    engine_id: str = "base"

    @abstractmethod
    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        """오디오를 인식하여 세그먼트를 실시간 스트림으로 방출합니다."""

    def unload(self) -> None:
        """모델 VRAM을 해제합니다 (필요 시 구현)."""
        return None


class TranslatorInterface(ABC):
    """텍스트/자막 번역기 어댑터 인터페이스."""

    translator_id: str = "base"

    @property
    def is_loaded(self) -> bool:
        """번역 모델 또는 외부 엔드포인트가 즉시 번역 가능한 상태인지 반환합니다."""
        return True

    @abstractmethod
    def translate_batch(
        self,
        texts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
        glossary: Optional[str] = None,
    ) -> list[str]:
        """여러 문장을 문맥·용어집을 유지하며 일괄 번역합니다."""

    def refine_batch(
        self,
        texts: list[str],
        drafts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
        glossary: Optional[str] = None,
    ) -> list[str]:
        """초벌 번역 결과를 원문·문맥·용어집 기준으로 2단계 검수(Reflection)합니다."""
        return list(drafts)

    def complete_chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 384,
    ) -> str:
        """단일 시스템/유저 프롬프트로 보조 추론(용어집 추출 등)을 수행합니다."""
        raise NotImplementedError("이 번역 어댑터는 일반 채팅 추론을 지원하지 않습니다.")

    def warmup(self) -> None:
        """필요한 경우 번역 백엔드 프로세스/모델을 백그라운드에서 미리 기동합니다."""
        return None

    def unload(self) -> None:
        """번역 모델 VRAM을 해제합니다 (필요 시 구현)."""
        return None


class SubtitleWriterInterface(ABC):
    """자막 파일 포맷 출력 인터페이스."""

    format_name: str = ""

    @abstractmethod
    def write(
        self,
        segments: list[SubtitleSegment],
        output_path: Path,
        *,
        bilingual: bool = False,
        title: str = "SubStream Studio",
        include_speaker: bool = True,
    ) -> Path:
        """자막 세그먼트 목록을 지정 포맷 파일로 저장합니다."""


class TranslationCacheRepositoryInterface(ABC):
    """번역 결과 캐시 저장소 인터페이스."""

    @abstractmethod
    def get(
        self,
        source_text: str,
        source_lang: str,
        target_lang: str,
        model_key: str,
    ) -> Optional[str]:
        """캐시된 번역 문장을 조회합니다."""

    @abstractmethod
    def put(
        self,
        source_text: str,
        translated_text: str,
        source_lang: str,
        target_lang: str,
        model_key: str,
    ) -> None:
        """번역 결과를 캐시에 저장합니다."""


class SessionStateRepositoryInterface(ABC):
    """실시간 플레이어 작업 상태(구간·세그먼트·완료여부) 영구 저장소 인터페이스."""

    @abstractmethod
    def load(self, state_key: str) -> Optional[SavedSessionState]:
        """저장된 작업 상태를 로드합니다. 없으면 None을 반환합니다."""

    @abstractmethod
    def save(self, state: SavedSessionState) -> int:
        """작업 상태를 압축 저장하고 실제 저장 바이트 수를 반환합니다."""

    @abstractmethod
    def delete(self, state_key: str) -> bool:
        """특정 작업 상태 기록을 삭제합니다."""


class TtsEngineInterface(ABC):
    """실시간 AI 더빙(TTS) 백엔드 어댑터 인터페이스."""

    engine_id: str = "base"

    @property
    def is_loaded(self) -> bool:
        """모델이 메모리에 로드되어 즉시 합성 가능한지 반환합니다."""
        return False

    @property
    def sample_rate(self) -> int:
        """생성 오디오의 샘플레이트(Hz)를 반환합니다."""
        return 44100

    @abstractmethod
    def list_voices(self) -> list[dict[str, str]]:
        """사용 가능한 화자 프리셋 목록을 반환합니다."""

    @abstractmethod
    def synthesize_waveform(
        self,
        text: str,
        *,
        voice_id: str = "F1",
        lang: str = "ko",
        speed: float = 1.05,
        steps: int = 5,
    ) -> tuple[Any, int]:
        """텍스트를 모노 float32 오디오 파형(1D ndarray)과 샘플레이트로 합성합니다."""

    def warmup(self) -> dict[str, Any]:
        """모델과 기본 화자 스타일을 사전에 로드합니다."""
        return {"engine": self.engine_id, "loaded": self.is_loaded, "sample_rate": self.sample_rate}

    def unload(self) -> None:
        """메모리 또는 VRAM에서 TTS 모델을 해제합니다."""
        return None


class SummaryRepositoryInterface(ABC):
    """영상 요약 타임라인 영구 캐시 저장소 인터페이스."""

    @abstractmethod
    def get(self, summary_key: str) -> Optional[VideoSummaryResult]:
        """캐시된 요약 결과를 조회합니다."""

    @abstractmethod
    def put(self, summary: VideoSummaryResult) -> int:
        """요약 결과를 저장하고 저장 바이트 수를 반환합니다."""

    @abstractmethod
    def delete(self, summary_key: str) -> bool:
        """특정 요약 캐시를 삭제합니다."""

    @abstractmethod
    def clear_all(self) -> int:
        """모든 요약 캐시를 삭제하고 삭제 건수를 반환합니다."""


class VocalSeparatorInterface(ABC):
    """음원 분리(보컬 vs 배경음/효과음 BGM 스템 분리) 백엔드 어댑터 인터페이스."""

    backend_id: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """현재 런타임 환경에서 해당 음원 분리 백엔드가 즉시 실행 가능한지 반환합니다."""

    @abstractmethod
    def separate(
        self,
        input_audio_path: Path,
        output_dir: Path,
        *,
        stem_id: str,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> VocalSeparationResult:
        """입력 오디오를 보컬/배경음(instrumental) 스템으로 분리합니다."""

    def unload(self) -> None:
        """GPU/메모리에 적재된 분리 모델을 해제합니다."""
        return None


class SpeechEnhancerInterface(ABC):
    """음성 향상/잡음 제거(ClearerVoice-Studio MossFormer2/FRCRN 등) 전처리 인터페이스."""

    backend_id: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """해당 음성 향상 엔진이 현재 환경에서 사용 가능한지 반환합니다."""

    @abstractmethod
    def enhance(self, input_wav_path: Path, output_wav_path: Path) -> Path:
        """음성 WAV에서 배경 잡음·잔향을 제거해 정제된 WAV를 생성합니다."""


class VisualContextExtractorInterface(ABC):
    """영상 키프레임에서 화면 텍스트·제품명·장면 맥락을 추출하는 멀티모달 인터페이스."""

    backend_id: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """해당 시각 맥락 추출 백엔드가 사용 가능한지 반환합니다."""

    @abstractmethod
    def extract_context(
        self,
        video_path: Union[Path, str],
        *,
        max_frames: int = 8,
        source_lang: str = "auto",
        media_title: str = "",
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> VisualContextSnapshot:
        """영상 키프레임을 샘플링해 화면 고유명사·용어 힌트·장면 요약을 반환합니다."""



