"""SnapPlayer FastAPI 요청/응답 Pydantic 스키마 정의."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from config import load_settings


_DEFAULT_SETTINGS = load_settings()


class SegmentEditItem(BaseModel):
    index: int
    start_sec: float
    end_sec: float
    source_text: str
    translated_text: str
    source_lang: Optional[str] = None
    target_lang: Optional[str] = None
    tier: str = "final"
    speaker: str = ""
    speaker_gender: str = ""
    voice_id: str = ""
    speech_onset_sec: Optional[float] = None


class RetranslateSegmentsRequest(BaseModel):
    indices: list[int] = Field(default_factory=list)


class SegmentFieldPatch(BaseModel):
    index: int
    rev: Optional[int] = Field(default=None, ge=0)
    speaker: Optional[str] = Field(default=None, max_length=24)
    speaker_gender: Optional[str] = Field(default=None, max_length=16)
    voice_id: Optional[str] = Field(default=None, max_length=24)
    source_text: Optional[str] = None
    translated_text: Optional[str] = None
    start_sec: Optional[float] = Field(default=None, ge=0.0)
    end_sec: Optional[float] = Field(default=None, ge=0.0)


class LiveSegmentPatchRequest(BaseModel):
    edits: list[SegmentFieldPatch] = Field(default_factory=list)
    sync_sidecars: bool = False


class CreateJobRequest(BaseModel):
    video_path: str
    save_next_to_video: bool = True
    output_dir: Optional[str] = None
    output_formats: list[str] = ["srt", "smi", "ass", "vtt", "json"]
    asr_backend: str = "faster_whisper"
    asr_preset: str = "accurate_v3"
    asr_model: Optional[str] = None
    source_lang: str = "auto"
    target_lang: str = "ko"
    korean_target_lang: str = "ko"
    translator_backend: str = "llm_local"
    translator_model: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    bilingual: bool = False
    apply_audio_filter: bool = True
    enable_hallucination_filter: bool = True
    enable_speaker_diarization: bool = False
    speaker_diarization_mode: str = "gender_fixed"
    include_speaker_labels: bool = False
    max_line_chars: int = 22
    use_translation_cache: bool = True
    unload_asr_before_translate: bool = False
    start_sec: Optional[float] = None
    duration_sec: Optional[float] = None
    glossary: str = ""
    auto_glossary: bool = True
    reflection_pass: bool = False
    selective_reflection: bool = True
    preferred_register: str = "auto"
    prefer_existing_subtitles: bool = False
    prefer_target_subtitle: bool = False
    allow_auto_captions: bool = True
    prefer_hardsub_ocr: bool = False
    hardsub_band: str = "auto"
    mux_video: bool = False
    mux_container: str = "auto"


class MuxJobRequest(BaseModel):
    container: str = "auto"
    bilingual: bool = False
    save_next_to_video: bool = True
    include_speaker_labels: bool = False
    segments: Optional[list[SegmentEditItem]] = None


class ExpandBatchSourcesRequest(BaseModel):
    sources: list[str] = []
    recursive: bool = False
    expand_playlists: bool = True
    max_items: int = 100


class BatchQueueItemInput(BaseModel):
    source: str
    title: str = ""
    kind: str = ""
    duration_sec: float = 0.0


class CreateBatchQueueRequest(CreateJobRequest):
    video_path: str = ""
    items: list[BatchQueueItemInput] = []
    sources: list[str] = []
    recursive: bool = False
    expand_playlists: bool = True


class AppendBatchQueueRequest(BaseModel):
    items: list[BatchQueueItemInput] = []
    sources: list[str] = []
    recursive: bool = False
    expand_playlists: bool = True


class ExportEditedRequest(BaseModel):
    segments: list[SegmentEditItem]
    formats: list[str] = ["srt", "smi", "ass", "vtt", "json"]
    bilingual: bool = False
    save_next_to_video: bool = True
    include_speaker_labels: bool = False


class ClearCacheRequest(BaseModel):
    scope: Literal["state", "buffer", "translation", "all"] = "all"
    include_downloaded_media: bool = True


class DeleteSavedVideosRequest(BaseModel):
    paths: list[str] = Field(default_factory=list)


class CacheConfigUpdateRequest(BaseModel):
    youtube_cache_max_mb: int = Field(default=1024, ge=0, le=102400)


class CreatePlayerSessionRequest(BaseModel):
    video_path: str
    device: Literal["cpu", "cuda"] = "cuda"
    asr_backend: str = "faster_whisper"
    asr_preset: str = "accurate_v3"
    asr_model: Optional[str] = None
    source_lang: str = "auto"
    target_lang: str = "ko"
    korean_target_lang: str = "ko"
    translator_backend: str = "llm_local"
    translator_model: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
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
    buffer_mode: str = "full"
    lookahead_sec: float = 0.0
    first_chunk_sec: float = 18.0
    chunk_sec: float = 30.0
    batch_schedule: list[int] = [2, 4, 8]
    use_saved_state: bool = True
    ignore_saved_state: bool = False
    skip_saved_restore: bool = False
    resume_state_key: Optional[str] = None
    rerun_mode: str = "none"
    source_session_id: Optional[str] = None
    ignore_sidecar_subtitles: bool = False
    glossary: str = ""
    auto_glossary: bool = True
    reflection_pass: bool = False
    selective_reflection: bool = True
    preferred_register: str = "auto"
    concise_dubbing: bool = False
    enable_adaptive_degradation: Optional[bool] = None
    enable_closed_loop_dubbing: Optional[bool] = None
    enable_isochronous_dubbing: Optional[bool] = None
    prefer_existing_subtitles: bool = False
    prefer_target_subtitle: bool = False
    allow_auto_captions: bool = True
    prefer_hardsub_ocr: bool = False
    hardsub_band: str = "auto"
    custom_subtitle_path: Optional[str] = None
    custom_subtitle_name: str = ""
    embedded_stream_index: Optional[int] = None
    restore_previous_source: bool = False
    audio_mode: str = ""
    mux_video: bool = False
    mux_container: str = "auto"


class PlayerSeekRequest(BaseModel):
    position_sec: float


class UpdatePlayerDubbingOptionsRequest(BaseModel):
    enable_adaptive_degradation: Optional[bool] = None
    enable_closed_loop_dubbing: Optional[bool] = None
    enable_isochronous_dubbing: Optional[bool] = None


class UpdatePlayerAudioModeRequest(BaseModel):
    audio_mode: str = ""


class PlayerHeartbeatRequest(BaseModel):
    position_sec: float
    paused: bool = False
    playback_rate: float = 1.0
    tts_ready_until_sec: Optional[float] = None
    tts_buffer_sec: Optional[float] = None
    tts_production_rate: Optional[float] = None
    tts_active: bool = False


class GlossaryExtractRequest(BaseModel):
    video_path: str = ""
    session_id: str = ""
    sample_text: str = ""
    title: str = ""
    source_lang: str = "auto"
    target_lang: str = "ko"
    korean_target_lang: str = "ko"
    translator_backend: str = "llm_local"
    translator_model: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    existing_glossary: str = ""


class SummaryChapterHint(BaseModel):
    start_sec: float = 0.0
    title: str = ""
    translated_title: str = ""


class VideoSummaryRequest(BaseModel):
    segments: Optional[list[SegmentEditItem]] = None
    chapters: list[SummaryChapterHint] = Field(default_factory=list)
    video_path: str = ""
    media_title: str = ""
    media_identity: str = ""
    duration_sec: float = 0.0
    source_lang: Optional[str] = None
    target_lang: Optional[str] = None
    summary_lang_mode: Optional[str] = None  # fixed | output (미지정 시 기본 한국어 고정)
    summary_fixed_lang: Optional[str] = None
    translator_backend: Optional[str] = None
    translator_model: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    allow_cc_fallback: bool = True
    interactive: bool = False
    force_refresh: bool = False
    cache_only: bool = False


class PlayerExportRequest(BaseModel):
    segments: Optional[list[SegmentEditItem]] = None
    formats: list[str] = ["smi", "srt"]
    bilingual: bool = False
    save_next_to_video: bool = True
    offset_sec: float = 0.0


class ChapterTranslateRequest(BaseModel):
    titles: list[str] = Field(default_factory=list, max_length=250)
    chapter_starts: list[float] = Field(default_factory=list, max_length=250)
    media_identity: str = ""
    video_id: str = ""
    media_title: str = ""
    source_lang: str = "auto"
    target_lang: str = "ko"
    korean_target_lang: str = "ko"
    translator_backend: str = "llm_local"
    translator_model: str = ""
    llm_base_url: str = ""
    llm_api_key: str = ""
    force_refresh: bool = False


class MediaTitleTranslateRequest(BaseModel):
    title: str = ""
    source_lang: str = "auto"
    target_lang: str = "ko"
    korean_target_lang: str = "ko"
    translator_backend: str = "llm_local"
    translator_model: str = ""
    llm_base_url: str = ""
    llm_api_key: str = ""
    force_refresh: bool = False


class ChapterGenerateRequest(BaseModel):
    media_identity: str
    video_id: str = ""
    media_title: str = ""
    duration_sec: float = 0.0
    source_kind: str = "ai_summary"  # official | ai_summary
    source_lang: str = "auto"
    target_lang: str = "ko"
    chapters: list[SummaryChapterHint] = Field(default_factory=list)
    segments: Optional[list[SegmentEditItem]] = None
    session_id: str = ""
    translator_backend: str = "llm_local"
    translator_model: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    allow_cc_fallback: bool = True
    force_refresh: bool = False


class PlayerMuxRequest(BaseModel):
    segments: Optional[list[SegmentEditItem]] = None
    container: str = "auto"
    bilingual: bool = False
    save_next_to_video: bool = True
    offset_sec: float = 0.0


class ModelActionRequest(BaseModel):
    model_id: str


class ModelBundleActionRequest(BaseModel):
    bundle_id: str = "standard"


class ResolveLocalMediaItem(BaseModel):
    filename: str
    size: int = Field(ge=0)
    sample_sha256: str = Field(min_length=64, max_length=64)
    sample_bytes: int = Field(default=65536, ge=4096, le=1048576)
    direct_path: Optional[str] = None


class ResolveLocalMediaRequest(BaseModel):
    items: list[ResolveLocalMediaItem] = Field(default_factory=list, max_length=64)
    hint_paths: list[str] = Field(default_factory=list, max_length=64)


class HardsubOcrRequest(BaseModel):
    video_path: str
    source_lang: str = "auto"
    hardsub_band: str = "auto"
    coarse_step: int = 5
    save_sidecar: bool = True


class VisualContextExtractRequest(BaseModel):
    video_path: Optional[str] = None
    session_id: Optional[str] = None
    backend: str = "auto"  # auto | rapidocr | vlm
    max_frames: int = Field(default=6, ge=1, le=16)
    source_lang: str = "en"
    target_lang: str = "ko"
    inject_to_session: bool = True
    force_refresh: bool = False


class DictionaryUserEntryRequest(BaseModel):
    word: str
    meaning_ko: str
    reading: str = ""


class VocabularySaveRequest(BaseModel):
    word: str
    reading: str = ""
    meaning_ko: str = ""
    part_of_speech: str = ""
    source_lang: str = "ja"
    example_source: str = ""
    example_translated: str = ""
    media_path: str = ""
    media_title: str = ""
    timestamp_sec: float = 0.0
    note: str = ""
    entry_kind: str = "word"


class VocabularyUpdateRequest(BaseModel):
    meaning_ko: Optional[str] = None
    reading: Optional[str] = None
    note: Optional[str] = None
    increment_review: bool = False


class TtsSynthesizeRequest(BaseModel):
    """실시간 자막 더빙 음성 합성 요청 모델."""

    text: str = Field(..., min_length=1, max_length=1000)
    engine: str = Field(default=_DEFAULT_SETTINGS.default_tts_engine)
    voice_id: str = Field(default=_DEFAULT_SETTINGS.default_tts_voice)
    lang: str = Field(default="ko")
    speed: float = Field(default=_DEFAULT_SETTINGS.default_tts_speed, ge=0.7, le=1.6)
    steps: int = Field(default=_DEFAULT_SETTINGS.default_tts_steps, ge=2, le=12)
    max_duration_sec: Optional[float] = Field(default=None, ge=0.0, le=60.0)
    target_duration_sec: Optional[float] = Field(default=None, ge=0.0, le=60.0)
    isochronous_mode: Optional[bool] = Field(default=None)
    session_id: Optional[str] = Field(default=None, max_length=128)
    speaker: Optional[str] = Field(default=None, max_length=32)
    speaker_gender: Optional[str] = Field(default=None, max_length=16)
    segment_start_sec: Optional[float] = Field(default=None, ge=0.0)
    segment_end_sec: Optional[float] = Field(default=None, ge=0.0)
    instruct: Optional[str] = Field(default=None, max_length=160)
    emotion_prompt: Optional[str] = Field(default=None, max_length=160)
    emotion_alpha: float = Field(default=0.6, ge=0.0, le=1.0)


class TtsCondenseDubRequest(BaseModel):
    """원시 TTS 길이가 슬롯 예산을 크게 초과할 때 간결 더빙 대사 1회 압축 요청 모델."""

    source_text: str = Field(..., min_length=1, max_length=1000)
    current_text: str = Field(..., min_length=1, max_length=1000)
    slot_budget_sec: float = Field(..., gt=0.0, le=60.0)
    raw_duration_sec: Optional[float] = Field(default=None, gt=0.0, le=120.0)
    prediction_voice_id: Optional[str] = Field(default=None, min_length=1, max_length=32)
    prediction_speed: float = Field(default=_DEFAULT_SETTINGS.default_tts_speed, ge=0.75, le=1.55)
    source_lang: str = Field(default="en", max_length=16)
    target_lang: str = Field(default="ko", max_length=16)
    session_id: Optional[str] = Field(default=None, max_length=128)
    generation_id: Optional[int] = Field(default=None, ge=0)
    expected_register: Optional[str] = Field(default=None, max_length=32)


class SystemClipboardWriteRequest(BaseModel):
    """로컬 시스템 클립보드 텍스트 쓰기 요청 모델."""

    text: str = Field(..., min_length=1, max_length=200000)


class YoutubeAuthConfigUpdateRequest(BaseModel):
    """유튜브 19금(연령 제한)·로그인 쿠키 인증 설정 요청 모델."""

    mode: Literal["auto", "file", "browser", "none"] = "auto"
    browser: str = "firefox"
    cookies_path: str = ""
    cookies_content: Optional[str] = None
    clear_cookies_file: bool = False


class AutoRoutingConfigUpdateRequest(BaseModel):
    """자동 스마트 ASR 언어별 라우팅 선호 모델 설정 요청."""

    ja_preset: Literal["accurate_v3", "anime_whisper"] = "accurate_v3"


class LexiconUpsertRequest(BaseModel):
    """언어쌍별 통합 자막 표기·TTS 발음 사전 등록/갱신 요청."""

    source_lang: str = "en"
    target_lang: str = "ko"
    source_term: str = Field(..., min_length=1, max_length=120)
    subtitle_target: str = Field(default="", max_length=160)
    tts_target: str = Field(default="", max_length=160)
    avoid_variants: list[str] | str = Field(default_factory=list)
    scope: Literal["global", "media"] = "global"
    domain_tag: str = Field(default="", max_length=48)
    media_identity: str = Field(default="", max_length=320)
    priority: int = Field(default=100, ge=1, le=999)
    enabled: bool = True
    note: str = Field(default="", max_length=240)
    created_from: str = Field(default="manual", max_length=24)
    apply_to_session_id: Optional[str] = Field(default=None, max_length=128)
    feedback_source_sentence: str = Field(default="", max_length=400)
    feedback_before_subtitle: str = Field(default="", max_length=400)
    feedback_after_subtitle: str = Field(default="", max_length=400)
    feedback_before_tts: str = Field(default="", max_length=400)
    feedback_translator_model: str = Field(default="", max_length=120)
    feedback_tts_engine: str = Field(default="", max_length=48)


class LexiconUpdateRequest(BaseModel):
    """통합 사전 엔트리 부분 수정 요청."""

    source_lang: Optional[str] = None
    target_lang: Optional[str] = None
    source_term: Optional[str] = Field(default=None, max_length=120)
    subtitle_target: Optional[str] = Field(default=None, max_length=160)
    tts_target: Optional[str] = Field(default=None, max_length=160)
    avoid_variants: Optional[list[str] | str] = None
    scope: Optional[Literal["global", "media"]] = None
    domain_tag: Optional[str] = Field(default=None, max_length=48)
    media_identity: Optional[str] = Field(default=None, max_length=320)
    priority: Optional[int] = Field(default=None, ge=1, le=999)
    enabled: Optional[bool] = None
    note: Optional[str] = Field(default=None, max_length=240)
    apply_to_session_id: Optional[str] = Field(default=None, max_length=128)


class LexiconPreviewRequest(BaseModel):
    """통합 사전 자막 표기 및 TTS 발음 변환 실시간 시뮬레이션 요청."""

    source_text: str = Field(default="", max_length=500)
    translated_text: str = Field(default="", max_length=500)
    source_lang: str = "en"
    target_lang: str = "ko"
    media_identity: str = ""
    session_id: Optional[str] = Field(default=None, max_length=128)
    segments: Optional[list[dict[str, Any]]] = None
    draft_entry: Optional[dict[str, Any]] = None


class LexiconScanRequest(BaseModel):
    """현재 영상 자막에서 사전에 미등록된 외래어·고유명사 후보 스캔 요청."""

    session_id: Optional[str] = Field(default=None, max_length=128)
    segments: list[dict[str, Any]] = Field(default_factory=list)
    source_lang: str = "en"
    target_lang: str = "ko"
    media_identity: str = ""
    limit: int = Field(default=24, ge=1, le=60)


class LexiconSuggestFromEditRequest(BaseModel):
    """자막 인라인 교정 diff 기반 원클릭 사전 제안 요청."""

    source_text: str = Field(..., min_length=1, max_length=500)
    before_translated: str = Field(..., min_length=1, max_length=500)
    after_translated: str = Field(..., min_length=1, max_length=500)
    source_lang: str = "en"
    target_lang: str = "ko"


class LexiconImportRequest(BaseModel):
    """통합 사전 JSON 팩 일괄 가져오기 요청."""

    pack: dict[str, Any]
    apply_to_session_id: Optional[str] = Field(default=None, max_length=128)


class VocalSeparationStartRequest(BaseModel):
    """배경음(BGM/SFX) 보존 AI 더빙용 음원 분리 시작 요청."""

    session_id: Optional[str] = Field(default=None, max_length=128)
    video_path: Optional[str] = Field(default=None, max_length=2048)
    backend: str = Field(default="auto", max_length=48)
    start_sec: Optional[float] = Field(default=None, ge=0.0)
    duration_sec: Optional[float] = Field(default=None, gt=0.0, le=14400.0)
    initial_seek_sec: Optional[float] = Field(default=None, ge=0.0)


