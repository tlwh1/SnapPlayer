"""도메인 데이터 모델 정의.

비즈니스 계층과 인프라 계층 사이에서 주고받는 불변/표준 데이터 구조를 정의합니다.
향후 실시간 영상 플레이어의 스트리밍 자막 오버레이와 중간단계 파일 생성기가
동일한 모델을 공유할 수 있도록 설계했습니다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional, Union


class JobStage(str, Enum):
    """파이프라인 실행 단계."""

    QUEUED = "queued"
    PROBING = "probing"
    EXTRACTING_AUDIO = "extracting_audio"
    LOADING_ASR = "loading_asr"
    TRANSCRIBING = "transcribing"
    LOADING_TRANSLATOR = "loading_translator"
    TRANSLATING = "translating"
    POSTPROCESSING = "postprocessing"
    WRITING_SUBTITLES = "writing_subtitles"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class LiveSessionStatus(str, Enum):
    """실시간 스트리밍 플레이어 세션 상태."""

    IDLE = "idle"
    LOADING = "loading"
    STREAMING = "streaming"
    SEEKING = "seeking"
    PAUSED_LOOKAHEAD = "paused_lookahead"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass
class MediaInfo:
    """ffprobe로 추출한 영상/오디오 메타데이터."""

    path: Path
    duration_sec: float
    has_audio: bool
    audio_codec: str = ""
    video_codec: str = ""
    width: int = 0
    height: int = 0
    sample_rate: int = 0
    file_size_bytes: int = 0


@dataclass
class AsrWord:
    """음성 세그먼트와 동일한 시간축을 기준으로 정렬된 원문 단어 타임스탬프."""

    text: str
    start_sec: float
    end_sec: float
    probability: Optional[float] = None


@dataclass
class AsrSegment:
    """음성 인식기(ASR)가 산출한 원문 세그먼트."""

    index: int
    start_sec: float
    end_sec: float
    text: str
    language: str = "ja"
    avg_logprob: Optional[float] = None
    no_speech_prob: Optional[float] = None
    words: list[AsrWord] = field(default_factory=list)
    speaker: str = ""
    speaker_gender: str = ""  # "female" | "male" | ""
    voice_id: str = ""  # 자동 매칭된 추천 성우 ID (예: "F1", "M4")
    speech_onset_sec: Optional[float] = None


@dataclass
class SubtitleSegment:
    """번역 및 후처리가 완료된 최종 자막 세그먼트."""

    index: int
    start_sec: float
    end_sec: float
    source_text: str
    translated_text: str
    source_lang: str = "ja"
    target_lang: str = "ko"
    tier: str = "final"  # draft | refined | final
    speaker: str = ""
    speaker_gender: str = ""
    voice_id: str = ""
    speech_onset_sec: Optional[float] = None
    dub_text: str = ""
    dub_text_auto: bool = False
    # Internal provenance for deferred refinement; never exported in JSON/SRT.
    translation_cache_key: str = field(default="", repr=False, compare=False)
    corrections: list[dict[str, Any]] = field(default_factory=list, repr=False, compare=False)

    @property
    def duration_sec(self) -> float:
        """자막 노출 길이(초)를 반환합니다."""
        return max(0.0, self.end_sec - self.start_sec)

    def to_dict(self) -> dict[str, Any]:
        """JSON/SSE 직렬화용 딕셔너리로 변환합니다."""
        payload: dict[str, Any] = {
            "index": self.index,
            "start_sec": round(self.start_sec, 3),
            "end_sec": round(self.end_sec, 3),
            "source_text": self.source_text,
            "translated_text": self.translated_text,
            "source_lang": self.source_lang,
            "target_lang": self.target_lang,
            "tier": self.tier,
            "speaker": self.speaker,
            "speaker_gender": self.speaker_gender,
            "voice_id": self.voice_id,
        }
        if self.speech_onset_sec is not None:
            payload["speech_onset_sec"] = round(float(self.speech_onset_sec), 3)
        if self.dub_text:
            payload["dub_text"] = self.dub_text
            if self.dub_text_auto:
                payload["dub_text_auto"] = True
        if self.corrections:
            payload["corrections"] = [dict(c) for c in self.corrections[-6:]]
        return payload


@dataclass
class PipelineOptions:
    """단일 자막 생성 작업에 적용할 실행 옵션."""

    video_path: Path
    output_dir: Optional[Path] = None
    output_formats: list[str] = field(default_factory=lambda: ["srt", "smi", "ass", "vtt", "json"])
    asr_backend: str = "faster_whisper"  # faster_whisper | parakeet_onnx | qwen3_asr | crisper_whisper | vibevoice_asr | moonshine_v2 | whisperjav_cli
    asr_preset: str = "accurate_v3"
    asr_model: Optional[str] = None
    asr_transcription_policy: str = "intended"  # intended | verbatim (CrisperWhisper 2.0 이중 정책)
    source_lang: str = "ja"
    target_lang: str = "ko"
    korean_target_lang: str = "ko"  # 원어가 한국어(ko)일 때 사용할 출력 언어 (ko=그대로 보기, en=영어 등)
    translator_backend: str = "llm_local"  # llm_local | openai_compat | passthrough
    translator_model: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    device: str = "cuda"
    compute_type: str = "float16"
    bilingual: bool = False
    apply_audio_filter: bool = True
    enable_hallucination_filter: bool = True
    enable_speaker_diarization: bool = False
    speaker_diarization_mode: str = "gender_fixed"
    include_speaker_labels: bool = False
    max_line_chars: int = 22
    use_translation_cache: bool = True
    unload_asr_before_translate: bool = False  # RTX 4080(16GB)에서는 동시 상주 가능, 저VRAM 시 True
    start_sec: Optional[float] = None
    duration_sec: Optional[float] = None
    translate_batch_size: int = 8
    asr_batch_size: int = 1  # >1 시 CUDA 환경에서 faster-whisper BatchedInferencePipeline 가속 사용
    glossary: str = ""  # 용어집/인명 사전 텍스트 (예: "원어=번역")
    auto_glossary: bool = True  # True 시 영상 시작·메타데이터에서 고유명사/전문용어를 자동 추출해 시딩
    reflection_pass: bool = False  # True 시 초벌 번역 후 2단계 Reflection 문맥 검수 수행
    selective_reflection: bool = True  # True 시 미번역·직역·어조이탈 등 위험 문장만 선별해 2차 구제·재순위화
    preferred_register: str = "auto"  # auto | polite | casual
    concise_dubbing: bool = False  # True 시 TTS/더빙 슬롯에 맞춰 추임새를 정리한 간결 구어체로 번역
    timing_fit: bool = True  # True 시 원어 발화 슬롯 대비 과도하게 긴 번역·문맥중복 대사만 선택적으로 호흡 맞춤 압축
    prefer_existing_subtitles: bool = False  # True 시 유튜브 CC/로컬 내장 텍스트 자막 우선 사용(ASR 생략)
    prefer_hardsub_ocr: bool = False  # True 시 영상 화면에 박힌 자체 하드섭(일·영·중 자막)을 병렬 OCR로 추출 후 번역
    hardsub_band: str = "auto"  # auto | bottom_line | bottom_full | upper_line
    mux_video: bool = False  # True 시 생성된 자막을 원본 영상과 무손실(-c:v copy -c:a copy) 병합
    mux_container: str = "auto"  # auto | mp4 | mkv
    source_url: Optional[str] = None
    media_key: Optional[str] = None
    media_title: Optional[str] = None
    media_context: Optional[str] = None
    media_duration_sec: float = 0.0
    audio_source_url: Optional[str] = None
    media_language_hint: str = ""
    info_json_path: Optional[Path] = None
    asr_initial_prompt: str = ""
    asr_hotwords: str = ""
    subtitle_extractor: Optional[Callable[[], Any]] = field(
        default=None,
        repr=False,
        compare=False,
    )
    reference_subtitle_extractor: Optional[Callable[[], Any]] = field(
        default=None,
        repr=False,
        compare=False,
    )
    mux_source_resolver: Optional[Callable[[], Path]] = field(
        default=None,
        repr=False,
        compare=False,
    )


@dataclass
class ProgressEvent:
    """실시간 진행 상황 및 스트리밍 세그먼트 이벤트."""

    job_id: str
    stage: JobStage
    percent: float
    message: str
    detected_language: Optional[str] = None
    segment: Optional[SubtitleSegment] = None
    asr_segment: Optional[AsrSegment] = None
    gpu_used_vram_mb: int = 0
    gpu_total_vram_mb: int = 0
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        """SSE 전송용 딕셔너리로 변환합니다."""
        payload: dict[str, Any] = {
            "job_id": self.job_id,
            "stage": self.stage.value,
            "percent": round(self.percent, 2),
            "message": self.message,
            "detected_language": self.detected_language,
            "gpu_used_vram_mb": self.gpu_used_vram_mb,
            "gpu_total_vram_mb": self.gpu_total_vram_mb,
            "timestamp": self.timestamp,
        }
        if self.segment is not None:
            payload["segment"] = self.segment.to_dict()
        elif self.asr_segment is not None:
            payload["asr_segment"] = {
                "index": self.asr_segment.index,
                "start_sec": round(self.asr_segment.start_sec, 3),
                "end_sec": round(self.asr_segment.end_sec, 3),
                "text": self.asr_segment.text,
                "language": self.asr_segment.language,
            }
        return payload


@dataclass
class PipelineResult:
    """파이프라인 실행 최종 결과."""

    job_id: str
    media_info: MediaInfo
    detected_language: str
    segments: list[SubtitleSegment]
    output_files: dict[str, Path]
    elapsed_sec: float
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass
class LivePlayerOptions:
    """실시간 스트리밍 자막 영상 플레이어 실행 옵션."""

    video_path: Path
    asr_backend: str = "faster_whisper"
    asr_preset: str = "accurate_v3"
    asr_model: Optional[str] = None
    source_lang: str = "ja"
    target_lang: str = "ko"
    korean_target_lang: str = "ko"  # 원어가 한국어(ko)일 때 사용할 출력 언어 (ko=그대로 보기, en=영어 등)
    translator_backend: str = "llm_local"
    translator_model: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    device: str = "cuda"
    compute_type: str = "float16"
    bilingual: bool = False
    apply_audio_filter: bool = True
    enable_hallucination_filter: bool = True
    enable_speaker_diarization: bool = False
    speaker_diarization_mode: str = "gender_fixed"
    include_speaker_labels: bool = False
    max_line_chars: int = 22
    use_translation_cache: bool = True
    start_sec: float = 0.0
    playback_handoff: bool = False
    buffer_mode: Optional[str] = None
    lookahead_sec: float = 0.0
    first_chunk_sec: float = 18.0
    chunk_sec: float = 30.0
    chunk_overlap_sec: float = 2.5
    batch_schedule: list[int] = field(default_factory=lambda: [2, 4, 8])
    use_saved_state: bool = True
    ignore_saved_state: bool = False
    skip_saved_restore: bool = False
    resume_state_key: Optional[str] = None
    rerun_mode: str = "none"  # none | retranslate_only | full_asr
    source_session_id: Optional[str] = None
    ignore_sidecar_subtitles: bool = False
    glossary: str = ""
    auto_glossary: bool = True
    reflection_pass: bool = False
    selective_reflection: bool = True
    preferred_register: str = "auto"  # auto | polite | casual
    concise_dubbing: bool = False
    timing_fit: bool = True  # True 시 원어 발화 슬롯 대비 과도하게 긴 번역·문맥중복 대사만 선택적으로 호흡 맞춤 압축
    enable_adaptive_degradation: Optional[bool] = None
    enable_closed_loop_dubbing: Optional[bool] = None
    enable_isochronous_dubbing: Optional[bool] = None
    prefer_existing_subtitles: bool = False
    prefer_target_subtitle: bool = False
    prefer_hardsub_ocr: bool = False
    hardsub_band: str = "auto"
    custom_subtitle_path: Optional[Path] = None
    custom_subtitle_name: str = ""
    embedded_stream_index: Optional[int] = None
    restore_previous_source: bool = False
    source_url: Optional[str] = None
    media_key: Optional[str] = None
    media_title: Optional[str] = None
    media_context: Optional[str] = None
    media_duration_sec: float = 0.0
    audio_source_url: Optional[str] = None
    media_language_hint: str = ""
    info_json_path: Optional[Path] = None
    asr_initial_prompt: str = ""
    asr_hotwords: str = ""
    subtitle_extractor: Optional[Callable[[], Any]] = field(
        default=None,
        repr=False,
        compare=False,
    )
    reference_subtitle_extractor: Optional[Callable[[], Any]] = field(
        default=None,
        repr=False,
        compare=False,
    )
    audio_url_refresher: Optional[Callable[[], Optional[str]]] = field(default=None, repr=False, compare=False)
    audio_source_resolver: Optional[Callable[[], Union[Path, str]]] = field(default=None, repr=False, compare=False)
    chunk_audio_extractor: Optional[Callable[[Path, Optional[str], float, float], Optional[Path]]] = field(
        default=None,
        repr=False,
        compare=False,
    )
    audio_mode: str = ""

    def __post_init__(self) -> None:
        if self.buffer_mode is None:
            self.buffer_mode = "lookahead_3m" if float(self.lookahead_sec or 0.0) > 0.0 else "full"


@dataclass
class SavedSessionState:
    """압축 저장된 실시간 플레이어 작업 상태 스냅샷."""

    state_key: str
    video_path: str
    duration_sec: float
    playback_sec: float
    detected_language: str
    source_lang: str
    target_lang: str
    intervals: list[tuple[float, float]]
    segments: list[SubtitleSegment]
    is_completed: bool
    compressed_bytes: int = 0
    updated_at: str = ""
    media_title: Optional[str] = None
    has_user_edits: bool = False
    subtitle_source_kind: str = ""
    subtitle_source_label: str = ""
    audio_mode: str = ""
    user_edited_indices: Optional[frozenset[int]] = None


@dataclass
class TimelineSummaryItem:
    """영상 요약 타임라인의 개별 구간(챕터/주제) 항목."""

    index: int
    start_sec: float
    end_sec: float
    title: str
    summary: str
    key_points: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """JSON 직렬화용 딕셔너리로 변환합니다."""
        return {
            "index": int(self.index),
            "start_sec": round(max(0.0, float(self.start_sec)), 3),
            "end_sec": round(max(0.0, float(self.end_sec)), 3),
            "title": str(self.title or "").strip(),
            "summary": str(self.summary or "").strip(),
            "key_points": [str(p).strip() for p in self.key_points if str(p).strip()],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, default_index: int = 1) -> "TimelineSummaryItem":
        """딕셔너리에서 TimelineSummaryItem을 복원합니다."""
        return cls(
            index=int(data.get("index") or default_index),
            start_sec=max(0.0, float(data.get("start_sec") or 0.0)),
            end_sec=max(0.0, float(data.get("end_sec") or 0.0)),
            title=str(data.get("title") or "").strip(),
            summary=str(data.get("summary") or "").strip(),
            key_points=[str(p).strip() for p in (data.get("key_points") or []) if str(p).strip()],
        )


@dataclass
class VideoSummaryResult:
    """영상 전체 개요, 체계적 타임라인 항목, 핵심 결론을 담는 요약 결과."""

    summary_key: str
    title: str
    category: str
    overview: str
    timeline: list[TimelineSummaryItem]
    takeaways: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    target_lang: str = "ko"
    generator_mode: str = "ai"  # ai | extractive
    model_name: str = ""
    segment_count: int = 0
    duration_sec: float = 0.0
    summary_source: str = "translated_subtitles"  # translated_subtitles | youtube_official_cc | youtube_auto_cc | local_subtitles | partial_subtitles
    summary_source_label: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        """API 응답 및 캐시 직렬화용 딕셔너리로 변환합니다."""
        return {
            "summary_key": self.summary_key,
            "title": self.title,
            "category": self.category,
            "overview": self.overview,
            "timeline": [item.to_dict() for item in self.timeline],
            "takeaways": [str(t).strip() for t in self.takeaways if str(t).strip()],
            "keywords": [str(k).strip() for k in self.keywords if str(k).strip()],
            "target_lang": self.target_lang,
            "generator_mode": self.generator_mode,
            "model_name": self.model_name,
            "segment_count": int(self.segment_count),
            "duration_sec": round(max(0.0, float(self.duration_sec)), 3),
            "summary_source": self.summary_source,
            "summary_source_label": self.summary_source_label,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VideoSummaryResult":
        """딕셔너리에서 VideoSummaryResult를 복원합니다."""
        raw_timeline = data.get("timeline") or []
        items = [
            TimelineSummaryItem.from_dict(item, default_index=i)
            for i, item in enumerate(raw_timeline, start=1)
            if isinstance(item, dict)
        ]
        return cls(
            summary_key=str(data.get("summary_key") or ""),
            title=str(data.get("title") or "").strip(),
            category=str(data.get("category") or "영상 요약").strip(),
            overview=str(data.get("overview") or "").strip(),
            timeline=items,
            takeaways=[str(t).strip() for t in (data.get("takeaways") or []) if str(t).strip()],
            keywords=[str(k).strip() for k in (data.get("keywords") or []) if str(k).strip()],
            target_lang=str(data.get("target_lang") or "ko"),
            generator_mode=str(data.get("generator_mode") or "ai"),
            model_name=str(data.get("model_name") or ""),
            segment_count=int(data.get("segment_count") or 0),
            duration_sec=max(0.0, float(data.get("duration_sec") or 0.0)),
            summary_source=str(data.get("summary_source") or "translated_subtitles"),
            summary_source_label=str(data.get("summary_source_label") or "").strip(),
            created_at=str(data.get("created_at") or datetime.now(timezone.utc).isoformat()),
        )


@dataclass(frozen=True)
class VocalSeparationResult:
    """음원 분리(보컬 제거 · BGM/SFX 보존) 결과 메타데이터."""

    stem_id: str
    vocals_path: Optional[Path]
    instrumental_path: Path
    backend_id: str
    model_name: str = ""
    duration_sec: float = 0.0
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "stem_id": self.stem_id,
            "vocals_ready": bool(self.vocals_path and self.vocals_path.is_file()),
            "instrumental_ready": bool(self.instrumental_path and self.instrumental_path.is_file()),
            "backend_id": self.backend_id,
            "model_name": self.model_name,
            "duration_sec": round(max(0.0, float(self.duration_sec)), 3),
            "cached": bool(self.cached),
        }


@dataclass(frozen=True)
class VisualContextSnapshot:
    """영상 키프레임(OCR/VLM)에서 추출한 화면 고유명사·장면 맥락 스냅샷."""

    terms: tuple[str, ...] = field(default_factory=tuple)
    glossary_hints: tuple[str, ...] = field(default_factory=tuple)
    scene_summary: str = ""
    backend_id: str = "rapidocr"
    frames_sampled: int = 0
    raw_lines: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "terms": list(self.terms),
            "glossary_hints": list(self.glossary_hints),
            "scene_summary": self.scene_summary,
            "backend_id": self.backend_id,
            "frames_sampled": int(self.frames_sampled),
            "raw_lines_count": len(self.raw_lines),
        }



