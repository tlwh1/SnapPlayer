"""SnapPlayer FastAPI + SSE 웹 스튜디오 서버.

로컬 영상 파일 지정/드래그업로드 -> 실시간 음성인식·한국어 번역 스트리밍 ->
자막 인라인 편집 -> .smi / .srt / .ass / .vtt / .json 출력 및 미리보기를 제공합니다.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import quote

import httpx

_PRE_RESOLVED_PORT: Optional[tuple[str, int]] = None
if __name__ == "__main__":
    from core.infra.port_helper import open_dashboard_url as _early_open_url, resolve_server_port as _early_resolve_port

    _env_host = os.environ.get("SNAPPLAYER_HOST") or os.environ.get("SUBSTREAM_HOST", "127.0.0.1")
    _env_port_raw = (os.environ.get("SNAPPLAYER_PORT") or os.environ.get("SUBSTREAM_PORT", "")).strip()
    _env_port = int(_env_port_raw) if _env_port_raw.isdigit() else None
    _mode, _port = _early_resolve_port(
        "snapplayer",
        preferred_port=_env_port,
        host=_env_host,
    )
    if _mode == "already_running":
        _existing_url = f"http://{_env_host}:{_port}"
        print(f"[SnapPlayer] 이미 실행 중입니다: {_existing_url} (기존 대시보드를 엽니다)", flush=True)
        _early_open_url(_existing_url)
        raise SystemExit(0)
    _PRE_RESOLVED_PORT = (_mode, _port)

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config import (
    ASR_PRESETS,
    BASE_DIR,
    LANGUAGE_MAP,
    RECOMMENDED_ASR_PRESET_BY_LANG,
    load_settings,
    resolve_asr_backend,
)
from core.domain.models import (
    JobStage,
    LivePlayerOptions,
    LiveSessionStatus,
    PipelineOptions,
    PipelineResult,
    ProgressEvent,
    SubtitleSegment,
)
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.asr.segment_coalescer import coalesce_if_fragmented
from core.infra.dictionary.lookup_service import DictionaryLookupService
from core.infra.dictionary.vocabulary_repo import SqliteVocabularyRepository
from core.infra.local_access import LocalAccessMiddleware
from core.infra.file_identity import find_identical_file, resolve_local_media_batch
from core.infra.media.hls_proxy import YouTubeHlsProxy
from core.infra.media.preview_transcoder import MediaPreviewService
from core.infra.media.stream_proxy import UpstreamMediaStreamProxy
from core.infra.media.youtube_resolver import (
    YouTubeResolveError,
    YouTubeResolver,
    is_youtube_url,
    sanitize_media_title,
)
from core.infra.subtitle.extractor import extract_embedded_subtitle_segments, extract_local_subtitle_segments
from core.infra.subtitle.muxer import mux_segments_into_video
from core.infra.subtitle.writers import get_subtitle_writer
from core.infra.repository.summary_repo import SqliteSummaryRepository
from core.infra.translation.glossary_extractor import extract_glossary_with_translator
from core.infra.translation.prompt_utils import sanitize_translated_subtitle_text
from core.infra.translation.terminology_ko import correct_korean_translation_calques
from core.infra.tts.pronunciation_ko import SessionPronunciationResolver
from core.infra.tts.registry import TtsEngineRegistry
from core.logger import get_logger
from core.infra.translation.registry import TranslatorRegistry
from core.runtime_env import (
    get_gpu_status,
    get_system_ram_mb,
    gpu_tts_activity,
    is_gpu_tts_preferred,
    mark_gpu_tts_requested,
    release_cuda_memory,
)
from core.service.batch_queue_service import (
    BatchQueueItem,
    BatchQueueManager,
    BatchQueueState,
    expand_batch_sources,
)
from core.service.live_player_service import LivePlayerManager
from core.service.model_manager_service import ModelBusyError, ModelStorageService
from core.service.pipeline_service import JobCancelledError, PipelineService
from core.service.storage_cache_service import StorageCacheService
from core.service.summary_service import VideoSummaryService, format_summary_markdown
from core.service.translation_helper import translation_cache_identity, translation_storage_key
from core.service.tts_dubbing_service import TtsDubbingService, normalize_tts_text


logger = get_logger("substream.server")
settings = load_settings()


def _build_live_translator_profile() -> Optional[dict[str, Any]]:
    """16GB급 GPU에서 시스템 RAM(32GB)을 활용해 Whisper·Gemma-3·Qwen3 동시 공존 예산을 계산합니다."""
    gpu = get_gpu_status(refresh=False)
    total_vram = int(getattr(gpu, "total_vram_mb", 0) or 0)
    if not getattr(gpu, "cuda_available", False) or total_vram <= 0 or total_vram > 18500:
        return None
    _, avail_ram_mb = get_system_ram_mb()
    if avail_ram_mb < 6000:
        return None

    qwen_loaded = bool(tts_registry.has_gpu_loaded())
    asr_loaded = bool(player_manager.has_loaded_asr())
    if qwen_loaded or is_gpu_tts_preferred():
        if qwen_loaded and asr_loaded:
            fit_target = 2048
        elif asr_loaded:
            fit_target = 4600
        elif qwen_loaded:
            fit_target = 4800
        else:
            fit_target = 7400
        return {
            "parallel_groups": 2,
            "ctx_per_slot": 1536,
            "fit_target_mb": fit_target,
            "gpu_layers": 38,
            "hybrid_mode": True,
        }

    # 일반 실시간 모드에서도 중간 Qwen3 전환 여지를 위해 슬롯·컨텍스트를 적정 유지
    if int(getattr(gpu, "free_vram_mb", 0) or 0) < 9000:
        return {
            "parallel_groups": 2,
            "ctx_per_slot": 1536,
            "fit_target_mb": 4600,
            "gpu_layers": 40,
            "hybrid_mode": True,
        }
    return {
        "parallel_groups": min(int(settings.live_full_llm_parallel_groups), 3),
        "ctx_per_slot": 1536,
        "fit_target_mb": 4500,
        "gpu_layers": None,
        "hybrid_mode": False,
    }


shared_asr_registry = AsrEngineRegistry(
    models_cache_dir=settings.resolve_path(settings.models_cache_dir), whisperjav_bin=settings.whisperjav_bin,
)
shared_translator_registry = TranslatorRegistry(settings, runtime_profile_fn=_build_live_translator_profile)
service = PipelineService(settings, asr_registry=shared_asr_registry, translator_registry=shared_translator_registry)
player_manager = LivePlayerManager(
    settings,
    asr_registry=shared_asr_registry,
    translator_registry=shared_translator_registry,
)
batch_queue_manager = BatchQueueManager(max_retained_queues=settings.retained_batch_jobs)
youtube_resolver = YouTubeResolver(settings)
stream_proxy = UpstreamMediaStreamProxy(
    max_cache_bytes=settings.stream_proxy_cache_mb * 1024 * 1024,
    block_bytes=settings.stream_proxy_block_kb * 1024,
    prefetch_blocks=settings.stream_proxy_prefetch_blocks,
    prefetch_concurrency=settings.stream_proxy_prefetch_concurrency,
)
hls_proxy = YouTubeHlsProxy(
    on_bytes_transferred=lambda n: stream_proxy.record_transferred_bytes(n)
    if hasattr(stream_proxy, "record_transferred_bytes")
    else None,
)
preview_service = MediaPreviewService(
    settings.resolve_path(settings.temp_dir) / "preview_cache",
    player_manager.audio_extractor,
    max_cache_bytes=16 * 1024 * 1024 * 1024,
)
dictionary_service = DictionaryLookupService(
    local_dict_dir=settings.resolve_path(Path("data/dictionary")),
)
vocabulary_repo = SqliteVocabularyRepository(
    settings.resolve_path(Path("data/vocabulary.db")),
)
asr_probe_registry = shared_asr_registry
tts_registry = TtsEngineRegistry(settings)
tts_dubbing_service = TtsDubbingService(
    tts_registry,
    max_cache_bytes=settings.tts_cache_max_bytes,
)


def _resolve_pronunciation_translator(live_opts: Any) -> Any:
    p_opts = PipelineOptions(
        video_path=getattr(live_opts, "video_path", Path("pronunciation.mp4")),
        source_lang=getattr(live_opts, "source_lang", "auto"),
        target_lang=getattr(live_opts, "target_lang", "ko"),
        translator_backend=getattr(live_opts, "translator_backend", "llm_local"),
        translator_model=getattr(live_opts, "translator_model", None),
        llm_base_url=getattr(live_opts, "llm_base_url", None),
        llm_api_key=getattr(live_opts, "llm_api_key", None),
    )
    return shared_translator_registry.get_translator(p_opts)


tts_pronunciation_resolver = SessionPronunciationResolver(
    translator_getter=_resolve_pronunciation_translator,
)


def _unload_non_tts_gpu_models() -> None:
    """Qwen3 GPU 더빙 실행 전 유휴 Whisper/LLM 번역 모델의 VRAM을 우선 회수합니다."""
    shared_asr_registry.unload_all()
    shared_translator_registry.unload_all()
    release_cuda_memory()


def _unload_all_cached_models() -> None:
    _unload_non_tts_gpu_models()
    tts_registry.unload_all()


def _is_processing_busy() -> bool:
    if player_manager.has_active_work():
        return True
    if any(q.get("status") in {"queued", "running"} for q in batch_queue_manager.list_queues()):
        return True
    with JOBS_LOCK:
        jobs = list(JOBS.values())
    return any(
        j.stage not in {JobStage.COMPLETED, JobStage.FAILED, JobStage.CANCELLED}
        for j in jobs
    )


def _active_job_ids() -> set[str]:
    with JOBS_LOCK:
        return {
            j.job_id
            for j in JOBS.values()
            if j.stage not in {JobStage.COMPLETED, JobStage.FAILED, JobStage.CANCELLED}
        }


model_manager = ModelStorageService(
    settings,
    unload_hook=_unload_all_cached_models,
    busy_check=_is_processing_busy,
)
summary_repo = SqliteSummaryRepository(settings.resolve_path(settings.summary_db_path))


def _is_local_model_installed(model_id: str) -> bool:
    try:
        items = model_manager.list_models().get("models") or []
        target = str(model_id or "").strip().lower()
        return any(
            str(it.get("model_id") or "").strip().lower() == target and bool(it.get("installed"))
            for it in items
        )
    except Exception:
        return False


summary_service = VideoSummaryService(
    settings=settings,
    translator_registry=shared_translator_registry,
    summary_repo=summary_repo,
    has_local_model_fn=_is_local_model_installed,
)
storage_cache_service = StorageCacheService(
    settings=settings,
    player_manager=player_manager,
    stream_proxy=stream_proxy,
    youtube_resolver=youtube_resolver,
    preview_service=preview_service,
    summary_repo=summary_repo,
    active_job_ids_fn=_active_job_ids,
    busy_check_fn=_is_processing_busy,
)


@dataclass
class JobState:
    """실행 중이거나 완료된 작업의 중앙 상태."""

    job_id: str
    video_path: Path
    options: PipelineOptions
    stage: JobStage = JobStage.QUEUED
    percent: float = 0.0
    message: str = "대기 중"
    detected_language: Optional[str] = None
    cancel_flag: bool = False
    error: Optional[str] = None
    result: Optional[PipelineResult] = None
    segments: list[SubtitleSegment] = field(default_factory=list)
    events_history: list[dict[str, Any]] = field(default_factory=list)
    subscribers: list[queue.Queue[Optional[dict[str, Any]]]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    worker: Optional[threading.Thread] = None

    def publish(self, event_dict: dict[str, Any]) -> None:
        with self.lock:
            self.events_history.append(event_dict)
            for sub in list(self.subscribers):
                sub.put(event_dict)

    def close_subscribers(self) -> None:
        with self.lock:
            summary = next((e for e in reversed(self.events_history) if e.get("stage") == "result_summary"), None)
            if summary is not None:
                self.events_history = [summary]
            for sub in list(self.subscribers):
                sub.put(None)

    def add_subscriber(self) -> queue.Queue[Optional[dict[str, Any]]]:
        q: queue.Queue[Optional[dict[str, Any]]] = queue.Queue()
        with self.lock:
            for past in self.events_history:
                q.put(past)
            if self.stage in {JobStage.COMPLETED, JobStage.FAILED, JobStage.CANCELLED}:
                q.put(None)
            self.subscribers.append(q)
        return q


JOBS: dict[str, JobState] = {}
JOBS_LOCK = threading.Lock()
ACTIVE_UVICORN_SERVER: Any = None
_SERVER_STOP_EVENT = threading.Event()
_RESTART_REQUESTED = threading.Event()
_FORCE_EXIT_LOCK = threading.Lock()
_FORCE_EXIT_TIMER: Optional[threading.Timer] = None


def _notify_all_sse_shutdown() -> None:
    """서버 종료 시 대기 중인 모든 SSE 스트림(작업·일괄 큐·실시간 플레이어)을 즉시 깨웁니다."""
    _SERVER_STOP_EVENT.set()
    with JOBS_LOCK:
        jobs = list(JOBS.values())
    for job in jobs:
        job.close_subscribers()
    batch_queue_manager.close_all_subscribers()
    player_manager.close_all_subscribers()


def _schedule_restart_failsafe_exit(timeout_sec: float = 6.0) -> None:
    """우아한 종료가 장시간 정체될 경우 콘솔 잠금 해제를 위해 프로세스를 안전 종료합니다."""
    global _FORCE_EXIT_TIMER

    def _force_exit() -> None:
        logger.warning("우아한 종료 제한 시간(%.1fs) 초과로 강제 종료합니다.", timeout_sec)
        try:
            _shutdown_resources()
        finally:
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            except Exception:
                pass
            os._exit(0)

    with _FORCE_EXIT_LOCK:
        if _FORCE_EXIT_TIMER is not None:
            return
        timer = threading.Timer(max(1.0, float(timeout_sec)), _force_exit)
        timer.daemon = True
        timer.name = "restart-failsafe-exit"
        timer.start()
        _FORCE_EXIT_TIMER = timer


def _cancel_restart_failsafe_exit() -> None:
    global _FORCE_EXIT_TIMER
    with _FORCE_EXIT_LOCK:
        timer, _FORCE_EXIT_TIMER = _FORCE_EXIT_TIMER, None
    if timer is not None:
        timer.cancel()


async def _iter_sse_queue(
    sub_q: queue.Queue[Optional[dict[str, Any]]],
    cleanup_fn: Any,
    *,
    initial_item: Optional[dict[str, Any]] = None,
):
    """종료 이벤트에 즉시 반응하며 SSE 큐 이벤트를 비동기로 스트리밍합니다."""
    try:
        if initial_item is not None:
            yield f"data: {json.dumps(initial_item, ensure_ascii=False)}\n\n"
        while not _SERVER_STOP_EVENT.is_set():
            try:
                item = await asyncio.to_thread(sub_q.get, True, 0.4)
            except queue.Empty:
                continue
            if item is None or _SERVER_STOP_EVENT.is_set():
                break
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
    finally:
        cleanup_fn()


def _prune_finished_jobs_locked() -> None:
    newest_id = next(reversed(JOBS), None)
    for job_id, job in list(JOBS.items()):
        if len(JOBS) <= settings.retained_batch_jobs:
            break
        if job_id == newest_id:
            continue
        with job.lock:
            releasable = job.stage in {JobStage.COMPLETED, JobStage.FAILED, JobStage.CANCELLED} and not job.subscribers
        if releasable:
            del JOBS[job_id]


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
    max_line_chars: int = 22
    use_translation_cache: bool = True
    unload_asr_before_translate: bool = False
    start_sec: Optional[float] = None
    duration_sec: Optional[float] = None
    glossary: str = ""
    reflection_pass: bool = False
    prefer_existing_subtitles: bool = False
    prefer_hardsub_ocr: bool = False
    mux_video: bool = False
    mux_container: str = "auto"


class MuxJobRequest(BaseModel):
    container: str = "auto"
    bilingual: bool = False
    save_next_to_video: bool = True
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


class SegmentEditItem(BaseModel):
    index: int
    start_sec: float
    end_sec: float
    source_text: str
    translated_text: str
    speaker: str = ""
    speaker_gender: str = ""
    voice_id: str = ""
    speech_onset_sec: Optional[float] = None


class SegmentFieldPatch(BaseModel):
    index: int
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


class ExportEditedRequest(BaseModel):
    segments: list[SegmentEditItem]
    formats: list[str] = ["srt", "smi", "ass", "vtt", "json"]
    bilingual: bool = False
    save_next_to_video: bool = True


class ClearCacheRequest(BaseModel):
    scope: Literal["state", "buffer", "translation", "all"] = "all"
    include_downloaded_media: bool = True


class DeleteSavedVideosRequest(BaseModel):
    paths: list[str] = Field(default_factory=list)


class CacheConfigUpdateRequest(BaseModel):
    youtube_cache_max_mb: int = Field(default=1024, ge=0, le=102400)


class CreatePlayerSessionRequest(BaseModel):
    video_path: str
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
    max_line_chars: int = 22
    use_translation_cache: bool = True
    start_sec: float = 0.0
    buffer_mode: str = "lookahead_3m"
    lookahead_sec: float = 180.0
    first_chunk_sec: float = 18.0
    chunk_sec: float = 30.0
    batch_schedule: list[int] = [2, 4, 8]
    use_saved_state: bool = True
    ignore_saved_state: bool = False
    rerun_mode: str = "none"
    source_session_id: Optional[str] = None
    ignore_sidecar_subtitles: bool = False
    glossary: str = ""
    reflection_pass: bool = False
    preferred_register: str = "auto"
    concise_dubbing: bool = False
    prefer_existing_subtitles: bool = False
    prefer_hardsub_ocr: bool = False
    mux_video: bool = False
    mux_container: str = "auto"


class MuxJobRequest(BaseModel):
    container: str = "auto"
    bilingual: bool = False
    save_next_to_video: bool = True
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


class PlayerSeekRequest(BaseModel):
    position_sec: float


class PlayerHeartbeatRequest(BaseModel):
    position_sec: float
    paused: bool = False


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
    source_lang: str = "auto"
    target_lang: str = "ko"
    korean_target_lang: str = "ko"
    translator_backend: str = "llm_local"
    translator_model: str = ""
    llm_base_url: str = ""
    llm_api_key: str = ""


class PlayerMuxRequest(BaseModel):
    segments: Optional[list[SegmentEditItem]] = None
    container: str = "auto"
    bilingual: bool = False
    save_next_to_video: bool = True
    offset_sec: float = 0.0


class ModelActionRequest(BaseModel):
    model_id: str


class NoCacheStaticFiles(StaticFiles):
    """개발·로컬 앱 UI 변경 시 브라우저 정적 캐시 잔존으로 화면 깨짐을 방지한다."""

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        return response


def _shutdown_resources() -> None:
    batch_queue_manager.cancel_all(active_job_canceller=_cancel_job_by_id)
    with JOBS_LOCK:
        jobs = list(JOBS.values())
        for job in jobs:
            job.cancel_flag = True
    player_stopped = player_manager.stop_all(timeout=3.0)
    deadline = time.monotonic() + 2.0
    for job in jobs:
        if job.worker is not None:
            job.worker.join(timeout=max(0.0, deadline - time.monotonic()))
    if player_stopped and all(j.worker is None or not j.worker.is_alive() for j in jobs):
        _unload_all_cached_models()
    else:
        logger.info("진행 상태 저장 완료. 남은 추론 프로세스는 콘솔 소유자가 정리합니다.")


def _prune_startup_caches() -> None:
    """서버 시작 시 잔여 유튜브 영상(.mp4) 캐시와 유휴 세션 임시 WAV 폴더를 정리합니다."""
    youtube_resolver.prune_disk_cache(purge_video_files=True)
    tmp_root = settings.resolve_path(settings.temp_dir)
    if tmp_root.is_dir():
        active_dirs = {f"live_{sid}" for sid in player_manager.get_active_session_ids()}
        for entry in list(tmp_root.iterdir()):
            if entry.is_dir() and entry.name.startswith("live_") and entry.name not in active_dirs:
                shutil.rmtree(entry, ignore_errors=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _SERVER_STOP_EVENT.clear()
    _RESTART_REQUESTED.clear()
    _cancel_restart_failsafe_exit()
    try:
        try:
            await asyncio.to_thread(_prune_startup_caches)
        except Exception as exc:
            logger.debug("시작 시 캐시 자동 정리 생략: %s", exc)
        yield
    finally:
        _notify_all_sse_shutdown()
        await hls_proxy.aclose()
        await stream_proxy.aclose()
        await asyncio.to_thread(_shutdown_resources)


app = FastAPI(title="SnapPlayer", version="0.2.0", lifespan=lifespan)
app.add_middleware(LocalAccessMiddleware)
ACTIVE_PORT = settings.substream_port
UI_DIR = BASE_DIR / "ui"
if UI_DIR.is_dir():
    app.mount("/static", NoCacheStaticFiles(directory=str(UI_DIR)), name="static")


@app.get("/api/health")
def health_check() -> dict[str, Any]:
    """포트 충돌 방지 및 중복 실행 감지용 헬스체크 엔드포인트."""
    return {
        "ok": True,
        "app": "snapplayer",
        "port": ACTIVE_PORT,
        "pid": os.getpid(),
    }


@app.post("/api/admin/restart", status_code=202)
def request_console_restart(request: Request) -> dict[str, Any]:
    """Request a graceful restart from the console that owns this server."""
    expected_token = os.environ.get("SNAPPLAYER_RESTART_TOKEN") or os.environ.get("SUBSTREAM_RESTART_TOKEN", "")
    if not expected_token:
        raise HTTPException(status_code=404, detail="Console restart is unavailable.")
    provided_token = request.headers.get("X-Substream-Restart-Token", "")
    if not hmac.compare_digest(provided_token, expected_token):
        raise HTTPException(status_code=403, detail="Invalid restart token.")
    if ACTIVE_UVICORN_SERVER is None:
        raise HTTPException(status_code=503, detail="Server is still starting.")
    _RESTART_REQUESTED.set()
    _notify_all_sse_shutdown()
    _schedule_restart_failsafe_exit(timeout_sec=6.0)
    ACTIVE_UVICORN_SERVER.should_exit = True
    return {"ok": True, "restarting": True}


@app.get("/favicon.ico")
def favicon() -> Response:
    """브라우저 기본 favicon 요청 404 로그 방지."""
    return Response(status_code=204)


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    index_file = UI_DIR / "index.html"
    if not index_file.exists():
        return HTMLResponse("<h1>SnapPlayer UI 파일을 찾을 수 없습니다.</h1>", status_code=404)
    return HTMLResponse(
        index_file.read_text(encoding="utf-8"),
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )


@app.get("/api/system/status")
def system_status() -> dict[str, Any]:
    gpu = get_gpu_status()
    sample_file = BASE_DIR / "data" / "samples" / "test_200GANA_3min.mp4"
    return {
        "gpu": {
            "cuda_available": gpu.cuda_available,
            "device_name": gpu.device_name,
            "total_vram_mb": gpu.total_vram_mb,
            "free_vram_mb": gpu.free_vram_mb,
            "used_vram_mb": gpu.used_vram_mb,
            "torch_version": gpu.torch_version,
            "ctranslate2_cuda_count": gpu.ctranslate2_cuda_count,
        },
        "ffmpeg_available": shutil.which(settings.ffmpeg_bin) is not None,
        "whisperjav_cli_available": asr_probe_registry.is_whisperjav_cli_available(),
        "sample_video_path": str(sample_file) if sample_file.is_file() else "",
        "presets": ASR_PRESETS,
        "recommended_preset_by_lang": RECOMMENDED_ASR_PRESET_BY_LANG,
        "languages": LANGUAGE_MAP,
        "translation_resources": shared_translator_registry.scheduler.snapshot(),
        "defaults": {
            "asr_backend": settings.default_asr_backend,
            "asr_preset": settings.default_asr_preset,
            "source_lang": settings.default_source_lang,
            "target_lang": settings.default_target_lang,
            "translator": settings.default_translator,
            "local_llm_model": settings.default_local_llm_model,
            "llm_base_url": settings.llm_base_url,
            "llm_model": settings.llm_model,
            "output_dir": str(settings.resolve_path(settings.output_dir)),
            "lookahead_sec": settings.live_default_lookahead_sec,
            "first_chunk_sec": settings.live_first_chunk_sec,
            "chunk_sec": settings.live_chunk_sec,
            "batch_schedule": settings.live_adaptive_batch_schedule,
        },
    }


@app.get("/api/system/cache")
def get_system_cache_stats() -> dict[str, Any]:
    """저장된 작업 상태·번역 캐시·선행 스트림/미디어 버퍼 점유 현황을 반환합니다."""
    return storage_cache_service.get_stats()


@app.get("/api/system/saved-videos")
def list_saved_videos(limit: int = Query(200, ge=1, le=500)) -> dict[str, Any]:
    """저장된 영상 목록과 현재 디스크 캐시 통계를 함께 반환합니다."""
    return {
        "ok": True,
        "items": player_manager.list_saved_videos(limit=limit),
        "stats": storage_cache_service.get_stats(),
    }


@app.post("/api/system/saved-videos/delete")
def delete_saved_videos(req: DeleteSavedVideosRequest) -> dict[str, Any]:
    """선택한 영상들의 저장된 자막·진행 작업 상태를 개별 또는 일괄 삭제합니다."""
    deleted_count = 0
    deleted_paths: list[str] = []
    seen: set[str] = set()
    for raw_path in req.paths:
        clean = str(raw_path or "").strip()
        low = clean.lower()
        if not clean or low in seen:
            continue
        seen.add(low)
        removed = int(player_manager.delete_recent_session(video_path=clean) or 0)
        deleted_count += removed
        if removed > 0:
            deleted_paths.append(clean)
    return {
        "ok": True,
        "deleted_count": deleted_count,
        "deleted_paths": deleted_paths,
        "items": player_manager.list_saved_videos(limit=200),
        "stats": storage_cache_service.get_stats(),
    }


@app.post("/api/system/cache/clear")
def clear_system_cache(req: ClearCacheRequest) -> dict[str, Any]:
    """요청한 범위(`state` / `buffer` / `translation` / `all`)의 상태와 버퍼를 초기화합니다."""
    try:
        return storage_cache_service.clear(
            req.scope,
            include_downloaded_media=req.include_downloaded_media,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/system/cache/config")
def update_system_cache_config(req: CacheConfigUpdateRequest) -> dict[str, Any]:
    """유튜브 디스크 캐시 자동 상한(MB, 0=무제한)을 수정하고 초과 캐시를 즉시 정리합니다."""
    try:
        return storage_cache_service.update_youtube_cache_limit(req.youtube_cache_max_mb)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _pick_videos_via_dialog(*, multiple: bool = False) -> list[str]:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    filetypes = [
        ("Video Files", "*.mp4 *.mkv *.avi *.mov *.wmv *.ts *.m4v *.webm *.flv *.m4a *.mp3 *.wav"),
        ("All Files", "*.*"),
    ]
    if multiple:
        selected = filedialog.askopenfilenames(
            title="일괄 큐에 추가할 영상 파일들 선택 (다중 선택 가능)",
            filetypes=filetypes,
        )
        paths = [str(p) for p in selected] if selected else []
    else:
        single = filedialog.askopenfilename(
            title="자막을 생성할 일본어/외국어 영상 선택",
            filetypes=filetypes,
        )
        paths = [single] if single else []
    root.destroy()
    return paths


def _pick_folder_via_dialog() -> str:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    selected = filedialog.askdirectory(title="영상 파일이 들어있는 폴더 선택")
    root.destroy()
    return selected or ""


def _read_clipboard_text() -> str:
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    try:
        text = str(root.clipboard_get() or "")
    except Exception:
        text = ""
    finally:
        try:
            root.destroy()
        except Exception:
            pass
    return text


@app.get("/api/system/clipboard")
async def read_system_clipboard() -> dict[str, Any]:
    """로컬 시스템 클립보드의 텍스트를 읽어 원클릭 URL 붙여넣기 폴백을 제공합니다."""
    text = await asyncio.to_thread(_read_clipboard_text)
    return {"ok": True, "text": text.strip()}


@app.post("/api/system/browse-video")
async def browse_video() -> dict[str, Any]:
    """Windows 기본 파일 탐색기 대화상자를 열어 대용량 로컬 영상 경로를 선택합니다."""
    paths = await asyncio.to_thread(_pick_videos_via_dialog, multiple=False)
    if not paths:
        return {"cancelled": True, "path": ""}
    return {"cancelled": False, "path": paths[0]}


@app.post("/api/system/browse-videos")
async def browse_videos() -> dict[str, Any]:
    """Windows 탐색기에서 여러 영상 파일을 한 번에 선택합니다."""
    paths = await asyncio.to_thread(_pick_videos_via_dialog, multiple=True)
    if not paths:
        return {"cancelled": True, "paths": []}
    return {"cancelled": False, "paths": paths}


@app.post("/api/system/browse-folder")
async def browse_folder() -> dict[str, Any]:
    """Windows 탐색기에서 일괄 처리할 로컬 폴더를 선택합니다."""
    selected = await asyncio.to_thread(_pick_folder_via_dialog)
    if not selected:
        return {"cancelled": True, "path": ""}
    return {"cancelled": False, "path": selected}


class ResolveLocalMediaItem(BaseModel):
    filename: str
    size: int = Field(ge=0)
    sample_sha256: str = Field(min_length=64, max_length=64)
    sample_bytes: int = Field(default=65536, ge=4096, le=1048576)
    direct_path: Optional[str] = None


class ResolveLocalMediaRequest(BaseModel):
    items: list[ResolveLocalMediaItem] = Field(default_factory=list, max_length=64)
    hint_paths: list[str] = Field(default_factory=list, max_length=64)


@app.post("/api/media/resolve-local")
async def resolve_local_media(req: ResolveLocalMediaRequest) -> dict[str, Any]:
    """드래그&드롭 파일의 앞·중간·끝 샘플 SHA-256으로 로컬 원본 경로를 복사 없이 즉시 찾아냅니다."""
    if not req.items:
        return {"results": []}
    payload_items = [item.model_dump() for item in req.items]
    hints = list(req.hint_paths)
    try:
        for item in player_manager.list_recent_sessions(limit=24):
            vp = item.get("video_path") if isinstance(item, dict) else getattr(item, "video_path", "")
            if vp:
                hints.append(str(vp))
    except Exception:
        pass

    resolved_paths = await asyncio.to_thread(
        resolve_local_media_batch,
        payload_items,
        hint_paths=hints,
        workspace_dir=Path(__file__).resolve().parent,
    )
    out = []
    for item, found in zip(req.items, resolved_paths):
        safe_name = Path(item.filename or "video.mp4").name
        out.append(
            {
                "found": found is not None,
                "path": str(found) if found is not None else "",
                "filename": found.name if found is not None else safe_name,
            }
        )
    return {"results": out}


@app.post("/api/media/upload")
async def upload_video(file: UploadFile = File(...)) -> dict[str, Any]:
    """드래그&드롭 업로드된 영상을 저장하되, downloads 등 로컬 폴더에 동일 원본이 있으면 원본 경로를 그대로 반환합니다."""
    upload_dir = settings.resolve_path(settings.temp_dir) / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename or "video.mp4").name
    dest = upload_dir / f"{uuid.uuid4().hex[:8]}_{safe_name}"
    digest = hashlib.sha256()
    try:
        with dest.open("wb") as fp:
            while chunk := await file.read(1024 * 1024):
                fp.write(chunk)
                digest.update(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise

    try:
        uploaded_size = dest.stat().st_size
        workspace_downloads = Path(__file__).resolve().parents[2] / "downloads"
        candidate_dirs = [
            workspace_downloads,
            Path.home() / "Downloads",
            Path.home() / "Videos",
            Path.home() / "Desktop",
        ]
        identical = await asyncio.to_thread(
            find_identical_file, candidate_dirs, safe_name, uploaded_size, digest.hexdigest(),
        )
        if identical is not None:
            dest.unlink(missing_ok=True)
            return {"path": str(identical), "filename": safe_name}
    except Exception:
        pass

    return {"path": str(dest), "filename": safe_name}


_PREVIEW_ALLOWED_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".ts", ".m4v", ".webm", ".flv",
    ".mpeg", ".mpg", ".m2ts", ".m4a", ".mp3", ".wav", ".ogg", ".aac", ".flac", ".opus",
}


def _validate_preview_media_path(path: str) -> Path:
    media_path = Path(path).resolve()
    if not media_path.is_file():
        raise HTTPException(status_code=404, detail="미디어 파일을 찾을 수 없습니다.")
    if media_path.suffix.lower() not in _PREVIEW_ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail="지원되는 영상·오디오 파일만 미리 볼 수 있습니다.")
    return media_path


@app.get("/api/media/preview")
def preview_media(
    path: str = Query(...),
    force_h264: bool = Query(default=False),
) -> FileResponse:
    """HTML5 미리보기 플레이어를 위한 로컬 미디어 파일 서빙(미지원 코덱 자동 호환 변환 포함)."""
    media_path = _validate_preview_media_path(path)
    resolved_path, mode = preview_service.resolve_preview_file(media_path, force_h264=force_h264)
    return FileResponse(
        path=str(resolved_path),
        media_type="video/mp4" if mode != "direct" else None,
        headers={"X-Substream-Preview-Mode": mode},
    )


@app.post("/api/media/preview/prepare")
def prepare_preview_media(
    path: str = Query(...),
    force_h264: bool = Query(default=False),
) -> dict[str, Any]:
    """대용량 미지원 코덱 영상의 호환 MP4 사전 변환을 백그라운드로 시작합니다."""
    media_path = _validate_preview_media_path(path)
    return preview_service.start_prepare(media_path, force_h264=force_h264)


@app.get("/api/media/preview/status")
def preview_media_status(
    path: str = Query(...),
    force_h264: bool = Query(default=False),
) -> dict[str, Any]:
    """백그라운드 미리보기 호환 변환 진행 상태를 조회합니다."""
    media_path = _validate_preview_media_path(path)
    return preview_service.get_prepare_status(media_path, force_h264=force_h264)


@dataclass
class _ResolvedMediaInput:
    """로컬 파일 또는 유튜브 URL 해석 결과 공통 모델."""

    video_path: Path
    source_url: Optional[str] = None
    media_key: Optional[str] = None
    media_title: Optional[str] = None
    media_duration_sec: float = 0.0
    audio_source_url: Optional[str] = None
    video_id: Optional[str] = None
    is_live: bool = False


def _resolve_media_input(raw_path: str) -> _ResolvedMediaInput:
    raw = str(raw_path or "").strip().strip('"')
    if is_youtube_url(raw):
        try:
            info = youtube_resolver.resolve(raw)
        except YouTubeResolveError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        youtube_resolver.start_audio_prefetch(info)
        safe_stem = sanitize_media_title(info.title, fallback=f"youtube_{info.video_id}")
        local_audio = getattr(info, "local_audio_path", None)
        resolved_audio_src = (
            str(local_audio)
            if (local_audio and Path(local_audio).exists())
            else (info.audio_url or info.playback_url)
        )
        if info.local_fallback_path and not info.playback_url:
            audio_src = resolved_audio_src if resolved_audio_src != str(info.local_fallback_path) else None
            return _ResolvedMediaInput(
                video_path=info.local_fallback_path,
                source_url=info.webpage_url,
                media_key=f"youtube:{info.video_id}",
                media_title=info.title,
                media_duration_sec=info.duration_sec,
                audio_source_url=audio_src,
                video_id=info.video_id,
                is_live=info.is_live,
            )

        virtual_path = settings.resolve_path(settings.output_dir) / f"{safe_stem}.mp4"
        return _ResolvedMediaInput(
            video_path=virtual_path,
            source_url=info.webpage_url,
            media_key=f"youtube:{info.video_id}",
            media_title=info.title,
            media_duration_sec=info.duration_sec,
            audio_source_url=resolved_audio_src,
            video_id=info.video_id,
            is_live=info.is_live,
        )

    video_path = Path(raw).resolve()
    if not video_path.is_file():
        raise HTTPException(status_code=400, detail=f"영상 파일을 찾을 수 없습니다: {video_path}")
    return _ResolvedMediaInput(video_path=video_path)


@app.get("/api/media/youtube/resolve")
def resolve_youtube_media(
    url: str = Query(...),
    quality: str = Query(default="auto"),
) -> dict[str, Any]:
    """유튜브 영상 URL에서 제목/길이/가용 화질 목록 및 실시간 프록시 재생 URL을 조회합니다."""
    if not is_youtube_url(url):
        raise HTTPException(status_code=400, detail="유효한 유튜브 영상 URL을 입력하세요.")
    try:
        info = youtube_resolver.resolve(url)
    except YouTubeResolveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    youtube_resolver.start_audio_prefetch(info)
    q_norm = str(quality or "auto").strip().lower()
    matched_variant: Optional[dict[str, Any]] = None
    if hasattr(info, "select_video_variant"):
        _, _, matched_variant = info.select_video_variant(quality)

    paired_audio = bool(getattr(info, "paired_audio", False))
    explicit_quality = bool(q_norm not in {"", "auto", "default"} and matched_variant)
    if explicit_quality and matched_variant is not None:
        if not matched_variant.get("has_audio") and getattr(info, "audio_url", ""):
            paired_audio = True
        elif matched_variant.get("has_audio") and not getattr(info, "paired_audio", False):
            paired_audio = False

    stream_base_url = f"/api/media/youtube-stream?url={quote(info.webpage_url, safe='')}"
    if info.local_fallback_path and not info.playback_url:
        preview_url = f"/api/media/preview?path={quote(str(info.local_fallback_path), safe='')}"
    elif explicit_quality and matched_variant is not None:
        qid = str(matched_variant.get("id") or q_norm)
        preview_url = f"{stream_base_url}&quality={quote(qid, safe='')}"
    else:
        preview_url = stream_base_url

    audio_preview_url = (
        f"/api/media/youtube-audio?url={quote(info.webpage_url, safe='')}"
        if (paired_audio or bool(getattr(info, "audio_url", "")))
        else None
    )
    hls_available = bool(hasattr(info, "has_hls") and info.has_hls())
    hls_url = (
        f"/api/media/youtube-hls/master.m3u8?url={quote(info.webpage_url, safe='')}"
        if hls_available
        else None
    )
    hls_qualities = info.public_hls_variants() if (hls_available and hasattr(info, "public_hls_variants")) else []
    qualities = hls_qualities or (info.public_variants() if hasattr(info, "public_variants") else [])
    default_quality = str(getattr(info, "default_quality", "") or "")
    recommended_hd_quality = str(getattr(info, "recommended_hd_quality", "") or "")
    active_quality = (
        str((matched_variant or {}).get("id") or "")
        or default_quality
        or (str(qualities[-1]["id"]) if qualities else "")
    )

    return {
        "video_id": info.video_id,
        "webpage_url": info.webpage_url,
        "title": info.title,
        "duration_sec": info.duration_sec,
        "thumbnail": info.thumbnail,
        "uploader": info.uploader,
        "is_live": info.is_live,
        "preview_url": preview_url,
        "stream_base_url": stream_base_url,
        "hls_available": hls_available,
        "hls_url": hls_url,
        "paired_audio": paired_audio,
        "audio_preview_url": audio_preview_url,
        "qualities": qualities,
        "default_quality": default_quality,
        "recommended_hd_quality": recommended_hd_quality,
        "active_quality": active_quality,
        "chapters": list(getattr(info, "chapters", []) or []),
        "subtitle_info": youtube_resolver.inspect_subtitle_tracks(info),
    }


_CHAPTER_KEEP_ACRONYMS = frozenset(
    {"AI", "3D", "4K", "8K", "HD", "FHD", "UHD", "HDR", "RAW", "FPS", "ISO", "LED", "CPU", "GPU", "USB", "SNS", "UI", "UX"}
)


def _guess_chapter_source_lang(titles: list[str], configured: str) -> str:
    cfg = (configured or "auto").strip().lower()
    if cfg and cfg != "auto":
        return cfg
    joined = " ".join(titles)
    if re.search(r"[\u3040-\u30ff]", joined):
        return "ja"
    if re.search(r"[\u4e00-\u9fff]", joined):
        return "zh"
    if re.search(r"[A-Za-z]", joined):
        return "en"
    return "en"


def _normalize_chapter_title_for_llm(title: str) -> str:
    clean = re.sub(r"\s+", " ", str(title or "")).strip()
    if len(clean) >= 4 and clean.isupper():
        return " ".join(
            tok if tok in _CHAPTER_KEEP_ACRONYMS else (tok.capitalize() if tok.isalpha() and len(tok) >= 2 else tok)
            for tok in clean.split(" ")
        )
    return clean


@app.post("/api/youtube/chapters/translate")
async def translate_youtube_chapters(req: ChapterTranslateRequest) -> dict[str, Any]:
    """유튜브 영상 챕터 제목 목록을 현재 번역 엔진 및 캐시를 이용해 대상 언어로 번역합니다."""
    raw_titles = [str(t or "").strip() for t in (req.titles or [])]
    if not raw_titles:
        return {"ok": True, "translated_titles": [], "translated_count": 0, "cache_hits": 0}

    target_lang = (req.target_lang or "ko").strip().lower() or "ko"
    effective_src = _guess_chapter_source_lang(raw_titles, req.source_lang)
    options = PipelineOptions(
        video_path=Path("youtube_chapters.mp4"),
        source_lang=effective_src,
        target_lang=target_lang,
        translator_backend=req.translator_backend,
        translator_model=req.translator_model or None,
        llm_base_url=req.llm_base_url or None,
        llm_api_key=req.llm_api_key or None,
    )
    cache_id = translation_cache_identity(options, settings)
    storage_key = f"{translation_storage_key(cache_id)}|chapter-v1"
    cache_repo = getattr(player_manager, "_cache", None)

    results: list[str] = list(raw_titles)
    missing_indices: list[int] = []
    missing_inputs: list[str] = []
    cache_hits = 0
    chapter_ctx = " ".join(t for t in raw_titles if t)

    for idx, title in enumerate(raw_titles):
        if not title:
            continue
        if target_lang.startswith("ko") and re.search(r"[가-힣]", title):
            continue
        if cache_repo is not None:
            cached = cache_repo.get(title, effective_src, target_lang, storage_key)
            if cached:
                cleaned_cached = sanitize_translated_subtitle_text(cached) or cached
                cleaned_cached = correct_korean_translation_calques(
                    title,
                    cleaned_cached,
                    source_lang=effective_src,
                    target_lang=target_lang,
                    batch_source_context=chapter_ctx,
                )
                results[idx] = cleaned_cached
                cache_hits += 1
                continue
        missing_indices.append(idx)
        missing_inputs.append(_normalize_chapter_title_for_llm(title))

    translated_count = 0
    if missing_inputs:
        try:
            translator = player_manager._translator_registry.get_translator(options)
            batch_out = await asyncio.to_thread(
                translator.translate_batch,
                missing_inputs,
                source_lang=effective_src,
                target_lang=target_lang,
            )
            for idx, tr_txt in zip(missing_indices, batch_out):
                orig = raw_titles[idx]
                cleaned = sanitize_translated_subtitle_text(tr_txt or "")
                if cleaned:
                    cleaned = correct_korean_translation_calques(
                        orig,
                        cleaned,
                        source_lang=effective_src,
                        target_lang=target_lang,
                        batch_source_context=chapter_ctx,
                    )
                final_txt = cleaned or orig
                results[idx] = final_txt
                if final_txt != orig:
                    translated_count += 1
                if cache_repo is not None and cleaned:
                    cache_repo.put(orig, cleaned, effective_src, target_lang, storage_key)
        except Exception as exc:
            logger.debug("유튜브 챕터 번역 생략(원문 유지): %s", exc)

    return {
        "ok": True,
        "translated_titles": results,
        "translated_count": translated_count,
        "cache_hits": cache_hits,
    }


async def _proxy_upstream_media(
    request: Request,
    *,
    info: Any,
    url_for_refresh: str,
    cache_tag: str = "default",
    select_url: Any,
    select_headers: Any,
    fallback_media_type: str = "video/mp4",
    local_fallback: Any = None,
) -> Response:
    """HTML5 `<video>`/`<audio>` Range 시크, 선행 블록 병렬 프리패치, Keep-Alive 풀, 403/410 URL 갱신 프록시."""
    vid = getattr(info, "video_id", "") or url_for_refresh
    cache_key = f"{vid}:{cache_tag}"
    return await stream_proxy.proxy_media(
        request,
        cache_key=cache_key,
        info=info,
        select_url=select_url,
        select_headers=select_headers,
        refresh_info=lambda: youtube_resolver.resolve(url_for_refresh, force_refresh=True),
        fallback_media_type=fallback_media_type,
        local_fallback=(lambda: local_fallback(url_for_refresh)) if local_fallback is not None else None,
    )


@app.get("/api/media/youtube-stream-stats")
async def get_youtube_stream_stats(
    url: str = Query(...),
    quality: str = Query(default="auto"),
) -> dict[str, Any]:
    """현재 스트리밍 중인 유튜브 화질의 서버 실측 다운로드 속도·선행 캐시 통계를 반환합니다."""
    if not is_youtube_url(url):
        raise HTTPException(status_code=400, detail="유효한 유튜브 영상 URL을 입력하세요.")
    try:
        info = await asyncio.to_thread(youtube_resolver.resolve, url)
    except YouTubeResolveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    q_norm = str(quality or "auto").strip().lower() or "auto"
    cache_tag = q_norm
    if hasattr(info, "select_video_variant"):
        _, _, picked = info.select_video_variant(quality)
        if isinstance(picked, dict) and picked.get("id"):
            cache_tag = str(picked["id"]).lower()
    cache_key = f"{info.video_id}:{cache_tag}"
    stats = stream_proxy.get_stream_stats(cache_key)
    stats["quality"] = cache_tag
    return stats


@app.get("/api/media/youtube-audio")
async def stream_youtube_audio(request: Request, url: str = Query(...)) -> Response:
    """원어 유튜브 오디오 트랙을 로컬 캐시 hit 시 즉시 서빙하고, 수신 중에는 Keep-Alive·Range 캐시 프록시합니다."""
    if not is_youtube_url(url):
        raise HTTPException(status_code=400, detail="유효한 유튜브 영상 URL을 입력하세요.")
    try:
        info = await asyncio.to_thread(youtube_resolver.resolve, url)
    except YouTubeResolveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    cached_path = await asyncio.to_thread(youtube_resolver.try_get_cached_audio, url)
    if cached_path is not None and cached_path.is_file():
        media_type = "audio/mp4" if cached_path.suffix.lower() == ".m4a" else "audio/webm"
        return FileResponse(path=str(cached_path), media_type=media_type)

    youtube_resolver.start_audio_prefetch(info)
    fallback_type = "audio/mp4" if (info.audio_ext or "m4a").lower() == "m4a" else "audio/webm"
    return await _proxy_upstream_media(
        request,
        info=info,
        url_for_refresh=url,
        cache_tag="__audio__",
        select_url=lambda si: si.audio_url or si.playback_url,
        select_headers=lambda si: getattr(si, "audio_headers", None) or si.http_headers,
        fallback_media_type=fallback_type,
        local_fallback=youtube_resolver.ensure_local_audio,
    )


@app.get("/api/media/youtube-stream")
async def stream_youtube_media(
    request: Request,
    url: str = Query(...),
    quality: str = Query(default="auto"),
) -> Response:
    """HTML5 `<video>` Range 시크, 선행 블록 병렬 캐시 및 선택 화질 전환을 지원하는 유튜브 스트림 프록시."""
    if not is_youtube_url(url):
        raise HTTPException(status_code=400, detail="유효한 유튜브 영상 URL을 입력하세요.")
    try:
        info = await asyncio.to_thread(youtube_resolver.resolve, url)
    except YouTubeResolveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    q_norm = str(quality or "auto").strip().lower()
    if info.local_fallback_path and q_norm in {"", "auto", "default"}:
        if not info.local_fallback_path.is_file():
            raise HTTPException(status_code=404, detail="캐시된 유튜브 영상 파일을 찾을 수 없습니다.")
        return FileResponse(path=str(info.local_fallback_path))

    def _select_url(si: Any) -> str:
        if hasattr(si, "select_video_variant"):
            return si.select_video_variant(quality)[0]
        return si.playback_url

    def _select_headers(si: Any) -> dict[str, str]:
        if hasattr(si, "select_video_variant"):
            return si.select_video_variant(quality)[1]
        return getattr(si, "playback_headers", None) or si.http_headers

    fallback_mime = "video/mp4"
    cache_tag = q_norm or "auto"
    if hasattr(info, "select_video_variant"):
        _, _, picked = info.select_video_variant(quality)
        if isinstance(picked, dict):
            if picked.get("id"):
                cache_tag = str(picked["id"]).lower()
            if str(picked.get("ext") or "").lower() == "webm":
                fallback_mime = "video/webm"

    return await _proxy_upstream_media(
        request,
        info=info,
        url_for_refresh=url,
        cache_tag=cache_tag,
        select_url=_select_url,
        select_headers=_select_headers,
        fallback_media_type=fallback_mime,
        local_fallback=youtube_resolver.ensure_local_playback,
    )


@app.get("/api/media/youtube-hls/master.m3u8")
async def proxy_youtube_hls_master(url: str = Query(..., min_length=8)):
    """유튜브 HLS 적응형 마스터 매니페스트(.m3u8)를 원어 오디오 고정 후 서빙합니다."""
    if not is_youtube_url(url):
        raise HTTPException(status_code=400, detail="유효한 유튜브 URL이 아닙니다.")
    try:
        info = await asyncio.to_thread(youtube_resolver.resolve, url)
        return await hls_proxy.serve_master_manifest(info)
    except HTTPException as exc:
        if exc.status_code in {403, 410}:
            refreshed = await asyncio.to_thread(youtube_resolver.resolve, url, force_refresh=True)
            return await hls_proxy.serve_master_manifest(refreshed)
        raise
    except YouTubeResolveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/media/youtube-hls/playlist")
async def proxy_youtube_hls_playlist(
    vid: str = Query(..., min_length=4, max_length=32),
    tid: str = Query(..., min_length=8, max_length=64),
):
    """유튜브 HLS 미디어 플레이리스트의 세그먼트 URL을 로컬 프록시로 치환해 서빙합니다."""
    return await hls_proxy.serve_media_playlist(video_id=vid, token=tid)


@app.get("/api/media/youtube-hls/segment")
async def proxy_youtube_hls_segment(
    request: Request,
    vid: str = Query(..., min_length=4, max_length=32),
    tid: str = Query(..., min_length=8, max_length=64),
):
    """유튜브 HLS 미디어 세그먼트를 Keep-Alive 연결 풀로 스트리밍합니다."""
    return await hls_proxy.serve_segment(request, video_id=vid, token=tid)


def _cancel_job_by_id(job_id: str) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is not None:
        job.cancel_flag = True


def _run_job_worker(
    job: JobState,
    *,
    queue_item: Optional[BatchQueueItem] = None,
    queue_state: Optional[BatchQueueState] = None,
) -> None:
    def _sync_queue(
        *,
        status: Optional[str] = None,
        stage: Optional[str] = None,
        percent: Optional[float] = None,
        message: Optional[str] = None,
        error: Optional[str] = None,
        output_files: Optional[dict[str, str]] = None,
    ) -> None:
        if queue_item is None or queue_state is None:
            return
        with queue_state.lock:
            if status is not None:
                queue_item.status = status
            if stage is not None:
                queue_item.stage = stage
            if percent is not None:
                queue_item.percent = percent
            if message is not None:
                queue_item.message = message
            if error is not None:
                queue_item.error = error
            if output_files is not None:
                queue_item.output_files = output_files
        queue_state.publish()

    def on_event(evt: ProgressEvent) -> None:
        job.stage = evt.stage
        job.percent = evt.percent
        job.message = evt.message
        if evt.detected_language:
            job.detected_language = evt.detected_language
        if evt.segment is not None:
            job.segments.append(evt.segment)
        job.publish(evt.to_dict())
        _sync_queue(stage=evt.stage.value, percent=evt.percent, message=evt.message)

    try:
        result = service.run(
            job.options,
            job_id=job.job_id,
            on_event=on_event,
            cancel_check=lambda: job.cancel_flag,
        )
        job.result = result
        job.segments = list(result.segments)
        output_map = {k: str(v) for k, v in result.output_files.items()}
        summary_msg = f"자막 파일 생성 완료 ({result.elapsed_sec}초)"
        job.publish(
            {
                "job_id": job.job_id,
                "stage": "result_summary",
                "percent": 100.0,
                "message": summary_msg,
                "elapsed_sec": result.elapsed_sec,
                "stats": result.stats,
                "output_files": output_map,
                "segments": [s.to_dict() for s in result.segments],
            }
        )
        _sync_queue(
            status="completed",
            stage="completed",
            percent=100.0,
            message=summary_msg,
            output_files=output_map,
        )
    except JobCancelledError as exc:
        job.stage = JobStage.CANCELLED
        job.message = str(exc)
        job.publish({"job_id": job.job_id, "stage": "cancelled", "percent": job.percent, "message": str(exc)})
        _sync_queue(status="cancelled", stage="cancelled", message=str(exc))
    except Exception as exc:
        logger.exception("작업 실패: %s", exc)
        job.stage = JobStage.FAILED
        job.error = str(exc)
        job.message = f"오류: {exc}"
        job.publish({"job_id": job.job_id, "stage": "failed", "percent": job.percent, "message": str(exc)})
        _sync_queue(status="failed", stage="failed", message=f"오류: {exc}", error=str(exc))
    finally:
        job.close_subscribers()
        with JOBS_LOCK:
            _prune_finished_jobs_locked()


def _create_registered_job(req: CreateJobRequest) -> tuple[JobState, Path]:
    resolved = _resolve_media_input(req.video_path)
    video_path = resolved.video_path

    if req.output_dir:
        out_dir = Path(req.output_dir).resolve()
    elif req.save_next_to_video and not resolved.source_url:
        out_dir = video_path.parent
    else:
        stem = sanitize_media_title(resolved.media_title, fallback=video_path.stem) if resolved.media_title else video_path.stem
        out_dir = settings.resolve_path(settings.output_dir) / stem

    audio_source = resolved.audio_source_url
    if resolved.source_url and not resolved.is_live:
        try:
            audio_source = str(youtube_resolver.ensure_local_audio(resolved.source_url))
        except YouTubeResolveError as exc:
            logger.warning("배치 작업 오디오 프리페치 실패 (직접 스트림 폴백): %s", exc)

    sub_extractor = None
    if req.prefer_existing_subtitles and resolved.source_url:
        src_url_job = resolved.source_url
        sub_extractor = lambda: youtube_resolver.extract_existing_subtitles(
            src_url_job,
            source_lang=req.source_lang,
            target_lang=req.target_lang,
        )

    mux_source_resolver = None
    if resolved.source_url:
        src_url_mux = resolved.source_url
        mux_source_resolver = lambda: youtube_resolver.ensure_local_playback(src_url_mux)

    job_id = uuid.uuid4().hex[:12]
    options = PipelineOptions(
        video_path=video_path,
        output_dir=out_dir,
        output_formats=req.output_formats,
        asr_backend=resolve_asr_backend(req.asr_backend, req.asr_preset),
        asr_preset=req.asr_preset,
        asr_model=req.asr_model or None,
        source_lang=req.source_lang,
        target_lang=req.target_lang,
        korean_target_lang=req.korean_target_lang,
        translator_backend=req.translator_backend,
        translator_model=req.translator_model or None,
        llm_base_url=req.llm_base_url or None,
        llm_api_key=req.llm_api_key or None,
        bilingual=req.bilingual,
        apply_audio_filter=req.apply_audio_filter,
        enable_hallucination_filter=req.enable_hallucination_filter,
        enable_speaker_diarization=req.enable_speaker_diarization,
        speaker_diarization_mode=req.speaker_diarization_mode,
        max_line_chars=req.max_line_chars,
        use_translation_cache=req.use_translation_cache,
        unload_asr_before_translate=req.unload_asr_before_translate,
        start_sec=req.start_sec,
        duration_sec=req.duration_sec,
        glossary=req.glossary,
        reflection_pass=req.reflection_pass,
        prefer_existing_subtitles=req.prefer_existing_subtitles,
        prefer_hardsub_ocr=req.prefer_hardsub_ocr,
        mux_video=req.mux_video,
        mux_container=req.mux_container,
        source_url=resolved.source_url,
        media_key=resolved.media_key,
        media_title=resolved.media_title,
        media_duration_sec=resolved.media_duration_sec,
        audio_source_url=audio_source,
        subtitle_extractor=sub_extractor,
        mux_source_resolver=mux_source_resolver,
    )
    job = JobState(job_id=job_id, video_path=video_path, options=options)
    with JOBS_LOCK:
        JOBS[job_id] = job
        _prune_finished_jobs_locked()
    return job, out_dir


@app.post("/api/jobs")
def create_job(req: CreateJobRequest) -> dict[str, Any]:
    job, out_dir = _create_registered_job(req)
    thread = threading.Thread(target=_run_job_worker, args=(job,), daemon=True)
    job.worker = thread
    thread.start()
    return {"job_id": job.job_id, "output_dir": str(out_dir)}


@app.get("/api/jobs/{job_id}/stream")
async def stream_job(job_id: str) -> StreamingResponse:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")

    sub_q = job.add_subscriber()

    def _cleanup() -> None:
        with job.lock:
            if sub_q in job.subscribers:
                job.subscribers.remove(sub_q)

    return StreamingResponse(_iter_sse_queue(sub_q, _cleanup), media_type="text/event-stream")


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict[str, Any]:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    job.cancel_flag = True
    return {"cancelled": True, "job_id": job_id}


def _resolve_job_output_dir_and_stem(job: JobState, *, save_next_to_video: bool) -> tuple[Path, str]:
    stem = (
        sanitize_media_title(job.options.media_title, fallback=job.video_path.stem)
        if job.options.media_title
        else job.video_path.stem
    )
    out_dir = (
        job.video_path.parent
        if (save_next_to_video and not job.options.source_url)
        else (job.options.output_dir or settings.resolve_path(settings.output_dir) / stem)
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir, stem


@app.post("/api/jobs/{job_id}/export")
def export_edited_subtitles(job_id: str, req: ExportEditedRequest) -> dict[str, Any]:
    """UI에서 인라인 수정된 한국어 자막을 .smi / .srt 등으로 재저장합니다."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")

    edited_segments = [
        SubtitleSegment(
            index=item.index,
            start_sec=item.start_sec,
            end_sec=item.end_sec,
            source_text=item.source_text,
            translated_text=item.translated_text,
            source_lang=job.options.source_lang,
            target_lang=job.options.target_lang,
            speaker=item.speaker,
        )
        for item in req.segments
    ]
    job.segments = edited_segments
    out_dir, stem = _resolve_job_output_dir_and_stem(job, save_next_to_video=req.save_next_to_video)

    saved: dict[str, str] = {}
    for fmt in req.formats:
        clean_fmt = fmt.lower().strip()
        writer = get_subtitle_writer(clean_fmt)
        target = out_dir / f"{stem}.{clean_fmt}"
        writer.write(edited_segments, target, bilingual=req.bilingual, title=stem)
        if job.result is not None:
            job.result.output_files[clean_fmt] = target
        saved[clean_fmt] = str(target)

    return {"saved": saved}


@app.post("/api/jobs/{job_id}/mux")
async def mux_job_video_endpoint(job_id: str, req: MuxJobRequest) -> dict[str, Any]:
    """완료(또는 편집)된 작업의 자막을 원본 영상과 재인코딩 없이 무손실 병합합니다."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")

    if req.segments is not None:
        segments = [
            SubtitleSegment(
                index=item.index,
                start_sec=item.start_sec,
                end_sec=item.end_sec,
                source_text=item.source_text,
                translated_text=item.translated_text,
                source_lang=job.options.source_lang,
                target_lang=job.options.target_lang,
                speaker=item.speaker,
            )
            for item in req.segments
        ]
        job.segments = segments
    else:
        segments = list(job.segments or (job.result.segments if job.result else []))

    if not segments:
        raise HTTPException(status_code=400, detail="병합할 자막 세그먼트가 없습니다.")

    src_video = job.video_path
    if (not src_video.is_file()) and job.options.source_url:
        try:
            src_video = await asyncio.to_thread(youtube_resolver.ensure_local_playback, job.options.source_url)
        except YouTubeResolveError as exc:
            raise HTTPException(status_code=400, detail=f"유튜브 원본 영상 확보 실패: {exc}") from exc

    out_dir, stem = _resolve_job_output_dir_and_stem(job, save_next_to_video=req.save_next_to_video)
    existing_srt = job.result.output_files.get("srt") if (job.result and req.segments is None and req.bilingual == job.options.bilingual) else None
    try:
        mux_res = await asyncio.to_thread(
            mux_segments_into_video,
            src_video,
            segments,
            out_dir,
            stem=stem,
            existing_srt_path=existing_srt,
            ffmpeg_bin=settings.ffmpeg_bin,
            container=req.container,
            subtitle_lang=job.options.target_lang,
            bilingual=req.bilingual,
            subtitle_title=f"SubStream AI ({job.options.target_lang})",
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if job.result is not None:
        job.result.output_files["muxed"] = mux_res.output_path
    return {
        "output_path": str(mux_res.output_path),
        "filename": mux_res.output_path.name,
        "container": mux_res.container,
        "subtitle_codec": mux_res.subtitle_codec,
        "download_url": f"/api/jobs/{job_id}/download/muxed",
    }


@app.get("/api/jobs/{job_id}/download/{fmt}")
def download_subtitle(job_id: str, fmt: str) -> FileResponse:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None or job.result is None:
        raise HTTPException(status_code=404, detail="완료된 자막 결과를 찾을 수 없습니다.")

    target = job.result.output_files.get(fmt.lower())
    if target is None or not target.exists():
        raise HTTPException(status_code=404, detail=f"{fmt} 파일이 존재하지 않습니다.")

    return FileResponse(
        path=str(target),
        filename=target.name,
        media_type="application/octet-stream",
    )


def _run_queued_job_item(
    qstate: BatchQueueState,
    item: BatchQueueItem,
    payload_template: dict[str, Any],
) -> None:
    item_payload = dict(payload_template)
    item_payload["video_path"] = item.source
    item_req = CreateJobRequest(**item_payload)
    job, _ = _create_registered_job(item_req)
    with qstate.lock:
        item.job_id = job.job_id
        item.title = (
            sanitize_media_title(job.options.media_title, fallback=item.title)
            if job.options.media_title
            else item.title
        )
        if qstate.cancel_requested:
            job.cancel_flag = True
    qstate.publish()
    _run_job_worker(job, queue_item=item, queue_state=qstate)


@app.post("/api/batch-queues/expand")
async def expand_batch_queue_sources(req: ExpandBatchSourcesRequest) -> dict[str, Any]:
    """여러 경로·로컬 폴더·유튜브 재생목록 입력을 큐 개별 항목으로 확장합니다."""
    return await asyncio.to_thread(
        expand_batch_sources,
        req.sources,
        youtube_resolver=youtube_resolver,
        recursive=req.recursive,
        expand_playlists=req.expand_playlists,
        max_items=max(1, min(200, int(req.max_items or 100))),
    )


async def _collect_queue_items_and_errors(
    items: list[BatchQueueItemInput],
    sources: list[str],
    *,
    recursive: bool,
    expand_playlists: bool,
) -> tuple[list[dict[str, Any]], list[str]]:
    raw_items: list[dict[str, Any]] = [
        {
            "source": item.source,
            "title": item.title,
            "kind": item.kind,
            "duration_sec": item.duration_sec,
        }
        for item in items
        if item.source.strip()
    ]
    errors: list[str] = []
    if sources:
        expanded = await asyncio.to_thread(
            expand_batch_sources,
            sources,
            youtube_resolver=youtube_resolver,
            recursive=recursive,
            expand_playlists=expand_playlists,
        )
        raw_items.extend(expanded["items"])
        errors.extend(expanded["errors"])
    return raw_items, errors


@app.post("/api/batch-queues")
async def create_batch_queue(req: CreateBatchQueueRequest) -> dict[str, Any]:
    """다중 영상·폴더·유튜브 재생목록을 순차 실행하는 일괄 큐를 생성합니다."""
    raw_sources = list(req.sources)
    if req.video_path and req.video_path.strip():
        raw_sources.append(req.video_path.strip())

    raw_items, errors = await _collect_queue_items_and_errors(
        req.items,
        raw_sources,
        recursive=req.recursive,
        expand_playlists=req.expand_playlists,
    )
    if not raw_items:
        detail = errors[0] if errors else "일괄 큐에 추가할 영상 파일이나 URL이 없습니다."
        raise HTTPException(status_code=400, detail=detail)

    template = req.model_dump(exclude={"items", "sources", "recursive", "expand_playlists"})
    qstate = batch_queue_manager.create_queue(
        raw_items,
        payload_template=template,
        runner_fn=_run_queued_job_item,
    )
    snap = qstate.snapshot()
    snap["expand_errors"] = errors
    return snap


@app.get("/api/batch-queues")
def list_batch_queues() -> dict[str, Any]:
    return {"queues": batch_queue_manager.list_queues()}


@app.get("/api/batch-queues/{queue_id}")
def get_batch_queue(queue_id: str) -> dict[str, Any]:
    qstate = batch_queue_manager.get_queue(queue_id)
    if qstate is None:
        raise HTTPException(status_code=404, detail="일괄 큐를 찾을 수 없습니다.")
    return qstate.snapshot()


@app.get("/api/batch-queues/{queue_id}/stream")
async def stream_batch_queue(queue_id: str) -> StreamingResponse:
    qstate = batch_queue_manager.get_queue(queue_id)
    if qstate is None:
        raise HTTPException(status_code=404, detail="일괄 큐를 찾을 수 없습니다.")

    sub_q = qstate.add_subscriber()

    def _cleanup() -> None:
        with qstate.lock:
            if sub_q in qstate.subscribers:
                qstate.subscribers.remove(sub_q)

    return StreamingResponse(_iter_sse_queue(sub_q, _cleanup), media_type="text/event-stream")


@app.post("/api/batch-queues/{queue_id}/append")
async def append_batch_queue(queue_id: str, req: AppendBatchQueueRequest) -> dict[str, Any]:
    raw_items, errors = await _collect_queue_items_and_errors(
        req.items,
        req.sources,
        recursive=req.recursive,
        expand_playlists=req.expand_playlists,
    )
    if not raw_items:
        raise HTTPException(status_code=400, detail=errors[0] if errors else "추가할 유효한 영상 항목이 없습니다.")
    try:
        qstate = batch_queue_manager.append_items(queue_id, raw_items, runner_fn=_run_queued_job_item)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    snap = qstate.snapshot()
    snap["expand_errors"] = errors
    return snap


@app.post("/api/batch-queues/{queue_id}/cancel")
def cancel_batch_queue(queue_id: str) -> dict[str, Any]:
    try:
        qstate = batch_queue_manager.cancel_queue(queue_id, active_job_canceller=_cancel_job_by_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return qstate.snapshot()


@app.post("/api/batch-queues/{queue_id}/retry-failed")
def retry_failed_batch_queue(queue_id: str) -> dict[str, Any]:
    try:
        qstate = batch_queue_manager.retry_failed(queue_id, runner_fn=_run_queued_job_item)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return qstate.snapshot()


# ---------------------------------------------------------------------------
# Phase 2: 실시간 AI 자막 영상 플레이어 세션 API
# ---------------------------------------------------------------------------


@app.get("/api/player/recent")
def list_recent_player_videos(limit: int = Query(12, ge=1, le=30)) -> dict[str, Any]:
    """최근 재생·자막 생성 기록 목록을 최신순으로 반환합니다."""
    return {"items": player_manager.list_recent_sessions(limit=limit)}


@app.delete("/api/player/recent")
def delete_recent_player_video(
    path: Optional[str] = Query(default=None),
    clear_all: bool = Query(default=False),
) -> dict[str, Any]:
    """최근 재생 목록 항목을 개별 삭제하거나 전체 초기화합니다."""
    deleted = player_manager.delete_recent_session(video_path=path, clear_all=clear_all)
    return {"deleted": deleted}


@app.post("/api/player/sessions")
def create_player_session(req: CreatePlayerSessionRequest) -> dict[str, Any]:
    resolved = _resolve_media_input(req.video_path)
    video_path = resolved.video_path

    raw_mode = (req.buffer_mode or "").strip().lower()
    is_full = raw_mode == "full" or float(req.lookahead_sec) <= 0
    buffer_mode = "full" if is_full else "lookahead_3m"
    lookahead = 0.0 if is_full else max(30.0, min(600.0, float(req.lookahead_sec or 180.0)))

    refresher = None
    audio_resolver = None
    chunk_extractor = None
    sub_extractor = None
    if resolved.source_url:
        src_url = resolved.source_url
        refresher = lambda: youtube_resolver.resolve(src_url, force_refresh=True).audio_url
        if not resolved.is_live:
            audio_resolver = lambda: youtube_resolver.ensure_local_audio(src_url)
        chunk_extractor = (
            lambda wav_path, audio_filter, s_sec, d_sec: youtube_resolver.extract_audio_section_wav(
                src_url,
                wav_path,
                audio_extractor=player_manager.audio_extractor,
                start_sec=s_sec,
                duration_sec=d_sec,
                audio_filter=audio_filter,
            )
        )
        if req.prefer_existing_subtitles:
            sub_extractor = lambda: youtube_resolver.extract_existing_subtitles(
                src_url,
                source_lang=req.source_lang,
                target_lang=req.target_lang,
            )

    options = LivePlayerOptions(
        video_path=video_path,
        asr_backend=resolve_asr_backend(req.asr_backend, req.asr_preset),
        asr_preset=req.asr_preset,
        asr_model=req.asr_model or None,
        source_lang=req.source_lang,
        target_lang=req.target_lang,
        korean_target_lang=req.korean_target_lang,
        translator_backend=req.translator_backend,
        translator_model=req.translator_model or None,
        llm_base_url=req.llm_base_url or None,
        llm_api_key=req.llm_api_key or None,
        bilingual=req.bilingual,
        apply_audio_filter=req.apply_audio_filter,
        enable_hallucination_filter=req.enable_hallucination_filter,
        enable_speaker_diarization=req.enable_speaker_diarization,
        speaker_diarization_mode=req.speaker_diarization_mode,
        max_line_chars=req.max_line_chars,
        use_translation_cache=req.use_translation_cache,
        start_sec=max(0.0, float(req.start_sec)),
        buffer_mode=buffer_mode,
        lookahead_sec=lookahead,
        first_chunk_sec=max(8.0, float(req.first_chunk_sec)),
        chunk_sec=max(10.0, float(req.chunk_sec)),
        chunk_overlap_sec=settings.live_chunk_overlap_sec,
        batch_schedule=req.batch_schedule or settings.live_adaptive_batch_schedule,
        use_saved_state=req.use_saved_state,
        ignore_saved_state=req.ignore_saved_state,
        rerun_mode=(req.rerun_mode or "none").strip().lower(),
        source_session_id=req.source_session_id or None,
        ignore_sidecar_subtitles=req.ignore_sidecar_subtitles,
        glossary=req.glossary,
        reflection_pass=req.reflection_pass,
        preferred_register=(req.preferred_register or "auto").strip().lower(),
        concise_dubbing=req.concise_dubbing,
        prefer_existing_subtitles=req.prefer_existing_subtitles,
        prefer_hardsub_ocr=req.prefer_hardsub_ocr,
        source_url=resolved.source_url,
        media_key=resolved.media_key,
        media_title=resolved.media_title,
        media_duration_sec=resolved.media_duration_sec,
        audio_source_url=resolved.audio_source_url,
        audio_url_refresher=refresher,
        audio_source_resolver=audio_resolver,
        chunk_audio_extractor=chunk_extractor,
        subtitle_extractor=sub_extractor,
    )
    try:
        session = player_manager.create_session(options)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if req.glossary:
        tts_pronunciation_resolver.seed_session(session.session_id, req.glossary)
    return {
        "session_id": session.session_id,
        "buffer_mode": options.buffer_mode,
        "lookahead_sec": options.lookahead_sec,
        "first_chunk_sec": options.first_chunk_sec,
        "chunk_sec": options.chunk_sec,
        "batch_schedule": options.batch_schedule,
        "restored_from_save": session.restored_from_save,
        "position_sec": round(float(getattr(session, "playback_sec", 0.0) or 0.0), 2),
        "status": session.status.value,
        "saved_bytes": session.saved_compressed_bytes,
        "media_title": options.media_title,
        "media_key": options.media_key,
        "duration_sec": session.duration_sec,
    }


@app.get("/api/player/sessions/{session_id}/stream")
async def stream_player_session(session_id: str) -> StreamingResponse:
    session = player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")

    snapshot, sub_q = session.subscribe_with_snapshot()

    return StreamingResponse(
        _iter_sse_queue(sub_q, lambda: session.unsubscribe(sub_q), initial_item=snapshot),
        media_type="text/event-stream",
    )


@app.post("/api/player/sessions/{session_id}/seek")
def seek_player_session(session_id: str, req: PlayerSeekRequest) -> dict[str, Any]:
    session = player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    return session.seek(req.position_sec)


@app.post("/api/player/sessions/{session_id}/heartbeat")
def heartbeat_player_session(session_id: str, req: PlayerHeartbeatRequest) -> dict[str, Any]:
    session = player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    return session.heartbeat(req.position_sec, paused=req.paused)


@app.post("/api/player/sessions/{session_id}/enable-speaker-analysis")
def enable_player_speaker_analysis(
    session_id: str,
    mode: Optional[str] = None,
) -> dict[str, Any]:
    session = player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    return session.enable_speaker_analysis(speaker_mode=mode)


@app.get("/api/player/sessions/{session_id}/speakers")
def get_player_speaker_analysis(session_id: str) -> dict[str, Any]:
    session = player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    return session.get_speaker_analysis_state()


@app.post("/api/player/sessions/{session_id}/stop")
def stop_player_session(session_id: str) -> dict[str, Any]:
    ok = player_manager.stop_session(session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    tts_pronunciation_resolver.clear_session(session_id)
    return {"stopped": True, "session_id": session_id}


def _edit_items_to_segments(
    items: list[SegmentEditItem],
    *,
    source_lang: str,
    target_lang: str,
) -> list[SubtitleSegment]:
    return [
        SubtitleSegment(
            index=item.index,
            start_sec=item.start_sec,
            end_sec=item.end_sec,
            source_text=item.source_text,
            translated_text=item.translated_text,
            source_lang=source_lang,
            target_lang=target_lang,
            speaker=item.speaker,
            speaker_gender=item.speaker_gender,
            voice_id=item.voice_id,
            speech_onset_sec=item.speech_onset_sec,
        )
        for item in items
    ]


@app.patch("/api/player/sessions/{session_id}/segments")
def patch_player_segments(session_id: str, req: LiveSegmentPatchRequest) -> dict[str, Any]:
    """실시간 플레이어 세션의 화자·성별·자막(원문/번역문)을 즉시 수정하고 작업 상태를 영구 저장합니다."""
    session = player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    edits = [item.model_dump(exclude_none=True) for item in req.edits]
    return session.patch_segments(edits, sync_sidecars=bool(req.sync_sidecars))


@app.post("/api/player/sessions/{session_id}/export")
def export_player_subtitles(session_id: str, req: PlayerExportRequest) -> dict[str, Any]:
    session = player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")

    edited = (
        _edit_items_to_segments(
            req.segments,
            source_lang=session.options.source_lang,
            target_lang=session.options.target_lang,
        )
        if req.segments is not None
        else None
    )
    saved = player_manager.export_session_subtitles(
        session_id,
        formats=req.formats,
        bilingual=req.bilingual,
        save_next_to_video=req.save_next_to_video,
        edited_segments=edited,
        offset_sec=req.offset_sec,
    )
    return {"saved": {k: str(v) for k, v in saved.items()}}


@app.get("/api/player/sessions/{session_id}/download/{fmt}")
def download_player_subtitle(
    session_id: str,
    fmt: str,
    bilingual: bool = Query(default=False),
    offset_sec: float = Query(default=0.0),
) -> FileResponse:
    """실시간 플레이어 세션 자막을 파일 다운로드 응답(.smi / .srt 등)으로 제공합니다."""
    clean_fmt = fmt.lower().strip()
    try:
        get_subtitle_writer(clean_fmt)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        saved = player_manager.export_session_subtitles(
            session_id,
            formats=[clean_fmt],
            bilingual=bilingual,
            save_next_to_video=True,
            offset_sec=offset_sec,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    target = saved.get(clean_fmt)
    if target is None or not target.exists():
        raise HTTPException(status_code=404, detail=f"{clean_fmt} 파일을 생성할 수 없습니다.")

    return FileResponse(
        path=str(target),
        filename=target.name,
        media_type="application/octet-stream",
    )


class HardsubOcrRequest(BaseModel):
    video_path: str
    source_lang: str = "en"
    coarse_step: int = 5
    save_sidecar: bool = True


@app.post("/api/subtitles/hardsub-ocr")
def extract_video_hardsub_ocr(req: HardsubOcrRequest) -> dict[str, Any]:
    """영상 화면에 박힌 자체 하드섭(영자막 등)을 30fps RapidOCR로 추출해 원어 .smi 사이드카로 저장합니다."""
    from core.infra.subtitle.hardsub_ocr import (
        extract_hardsub_subtitle_segments,
        format_timestamp_sec,
        write_source_sidecar_files,
    )

    vpath = Path(req.video_path).expanduser().resolve()
    if not vpath.is_file():
        raise HTTPException(status_code=404, detail=f"영상 파일을 찾을 수 없습니다: {vpath}")

    extracted = extract_hardsub_subtitle_segments(
        vpath,
        source_lang=req.source_lang,
        coarse_step=max(1, int(req.coarse_step or 5)),
        ffmpeg_bin=settings.ffmpeg_bin,
        save_sidecar=req.save_sidecar,
    )
    if extracted is None or not extracted.segments:
        raise HTTPException(status_code=422, detail="영상에서 하드섭 자막을 감지하지 못했습니다.")

    saved_files = (
        write_source_sidecar_files(vpath, extracted.segments, lang=extracted.language)
        if req.save_sidecar
        else {}
    )
    return {
        "ok": True,
        "video_path": str(vpath),
        "language": extracted.language,
        "source_label": extracted.source_label,
        "count": len(extracted.segments),
        "saved_files": {k: str(v) for k, v in saved_files.items()},
        "lines": [
            f"{format_timestamp_sec(seg.start_sec)}\t{seg.text}"
            for seg in extracted.segments
        ],
    }


def _mux_player_session_sync(
    session_id: str,
    *,
    container: str,
    bilingual: bool,
    save_next_to_video: bool,
    edited: Optional[list[SubtitleSegment]],
    offset_sec: float = 0.0,
) -> Path:
    session = player_manager.get_session(session_id)
    if session is None:
        raise KeyError(f"실시간 플레이어 세션을 찾을 수 없습니다: {session_id}")
    src_video_path: Optional[Path] = None
    if session.options.source_url and not session.options.video_path.is_file():
        src_video_path = youtube_resolver.ensure_local_playback(session.options.source_url)
    return player_manager.mux_session_video(
        session_id,
        container=container,
        bilingual=bilingual,
        save_next_to_video=save_next_to_video,
        edited_segments=edited,
        video_source_path=src_video_path,
        offset_sec=offset_sec,
    )


@app.post("/api/player/sessions/{session_id}/mux")
async def mux_player_video_endpoint(session_id: str, req: PlayerMuxRequest) -> dict[str, Any]:
    """실시간 플레이어 세션의 자막을 영상 파일과 무손실 병합합니다."""
    session = player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")

    edited = (
        _edit_items_to_segments(
            req.segments,
            source_lang=session.options.source_lang,
            target_lang=session.options.target_lang,
        )
        if req.segments is not None
        else None
    )
    try:
        muxed_path = await asyncio.to_thread(
            _mux_player_session_sync,
            session_id,
            container=req.container,
            bilingual=req.bilingual,
            save_next_to_video=req.save_next_to_video,
            edited=edited,
            offset_sec=req.offset_sec,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (FileNotFoundError, ValueError, RuntimeError, YouTubeResolveError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "output_path": str(muxed_path),
        "filename": muxed_path.name,
        "download_url": (
            f"/api/player/sessions/{session_id}/download-muxed"
            f"?container={quote(req.container)}&bilingual={'true' if req.bilingual else 'false'}"
            f"&offset_sec={req.offset_sec}"
        ),
    }


@app.get("/api/player/sessions/{session_id}/download-muxed")
async def download_player_muxed_video(
    session_id: str,
    container: str = Query(default="auto"),
    bilingual: bool = Query(default=False),
    offset_sec: float = Query(default=0.0),
) -> FileResponse:
    """무손실 자막 병합이 완료된 영상을 브라우저 파일 다운로드로 제공합니다."""
    try:
        muxed_path = await asyncio.to_thread(
            _mux_player_session_sync,
            session_id,
            container=container,
            bilingual=bilingual,
            save_next_to_video=True,
            edited=None,
            offset_sec=offset_sec,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (FileNotFoundError, ValueError, RuntimeError, YouTubeResolveError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return FileResponse(
        path=str(muxed_path),
        filename=muxed_path.name,
        media_type="application/octet-stream",
    )


@app.post("/api/glossary/extract")
def extract_glossary_endpoint(req: GlossaryExtractRequest) -> dict[str, Any]:
    """영상 제목·기존 자막·초기 대사 샘플에서 고유명사·인명 용어집(`원어=한국어`)을 AI로 자동 추출합니다."""
    if req.translator_backend == "passthrough":
        raise HTTPException(status_code=400, detail="원문만 표시 모드에서는 AI 용어집 자동 추출을 사용할 수 없습니다.")

    title = (req.title or "").strip()
    sample_parts: list[str] = []
    source_hint = "입력 텍스트"

    if req.sample_text and req.sample_text.strip():
        sample_parts.append(req.sample_text.strip())

    if req.session_id and not sample_parts:
        session = player_manager.get_session(req.session_id)
        if session is not None:
            snap, _ = session.subscribe_with_snapshot()
            segs = snap.get("segments") or []
            if not title:
                title = str(session.options.media_title or session.options.video_path.stem or "").strip()
            lines = [str(s.get("source_text") or "").strip() for s in segs[:30] if str(s.get("source_text") or "").strip()]
            if lines:
                sample_parts.append("\n".join(lines))
                source_hint = f"실시간 대사 {len(lines)}문장"

    raw_video = (req.video_path or "").strip()
    if raw_video and not sample_parts:
        if is_youtube_url(raw_video):
            try:
                info = youtube_resolver.resolve(raw_video)
                if not title:
                    title = info.title
                if info.info_json_path and info.info_json_path.is_file():
                    payload = json.loads(info.info_json_path.read_text(encoding="utf-8", errors="replace"))
                    desc = str(payload.get("description") or "").strip()
                    if desc:
                        sample_parts.append(desc[:1200])
                extracted_yt = youtube_resolver.extract_existing_subtitles(
                    info.webpage_url,
                    source_lang=req.source_lang,
                    target_lang=req.target_lang,
                )
                if extracted_yt and extracted_yt.segments:
                    cc_lines = [s.text for s in extracted_yt.segments[:25]]
                    sample_parts.append("\n".join(cc_lines))
                    source_hint = extracted_yt.source_label
                elif title:
                    source_hint = "유튜브 제목/설명"
            except Exception as exc:
                logger.warning("유튜브 용어집 컨텍스트 수집 실패: %s", exc)
        else:
            local_path = Path(raw_video).expanduser()
            if local_path.is_file():
                if not title:
                    title = local_path.stem
                extracted_local = extract_local_subtitle_segments(
                    local_path,
                    source_lang=req.source_lang,
                    target_lang=req.target_lang,
                    prefer_existing_subtitles=True,
                )
                if extracted_local and extracted_local.segments:
                    sub_lines = [s.text for s in extracted_local.segments[:25]]
                    sample_parts.append("\n".join(sub_lines))
                    source_hint = extracted_local.source_label
                else:
                    source_hint = "파일명"

    combined_sample = "\n\n".join(p for p in sample_parts if p).strip()
    if not title and not combined_sample:
        raise HTTPException(
            status_code=400,
            detail="용어집을 추출할 제목, 대사 또는 자막이 없습니다. 영상을 먼저 열거나 참고 텍스트를 입력해 주세요.",
        )

    options = PipelineOptions(
        video_path=Path(raw_video) if raw_video else Path("sample.mp4"),
        source_lang=req.source_lang,
        target_lang=req.target_lang,
        korean_target_lang=req.korean_target_lang,
        translator_backend=req.translator_backend,
        translator_model=req.translator_model or None,
        llm_base_url=req.llm_base_url or None,
        llm_api_key=req.llm_api_key or None,
    )
    translator = player_manager._translator_registry.get_translator(options)
    try:
        candidates, merged_text, added = extract_glossary_with_translator(
            translator,
            sample_text=combined_sample,
            title=title,
            source_lang=req.source_lang,
            target_lang=req.target_lang,
            existing_glossary=req.existing_glossary,
        )
    except NotImplementedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI 용어집 추출 실패: {exc}") from exc

    return {
        "ok": True,
        "entries": added,
        "all_candidates": candidates,
        "glossary_text": merged_text,
        "added_count": len(added),
        "source_hint": source_hint,
    }


def _extracted_subtitles_to_summary_segments(
    extracted: Any,
    *,
    target_lang: str,
) -> tuple[list[SubtitleSegment], str, str]:
    """추출된 유튜브/로컬 자막을 중간 번역 없이 직접 요약 가능한 SubtitleSegment 목록으로 변환합니다."""
    if getattr(extracted, "already_translated", False) and getattr(extracted, "pretranslated_segments", None):
        segs = list(extracted.pretranslated_segments)
    else:
        coalesced = coalesce_if_fragmented(
            list(getattr(extracted, "segments", []) or []),
            is_auto=bool(getattr(extracted, "is_auto", False)),
        )
        src_lang = str(getattr(extracted, "language", "") or "auto")
        segs = [
            SubtitleSegment(
                index=idx,
                start_sec=float(s.start_sec),
                end_sec=float(s.end_sec),
                source_text=str(s.text or ""),
                translated_text="",
                source_lang=src_lang,
                target_lang=target_lang,
            )
            for idx, s in enumerate(coalesced, start=1)
            if str(s.text or "").strip()
        ]
    label = str(getattr(extracted, "source_label", "") or "기존 자막")
    is_auto = bool(getattr(extracted, "is_auto", False))
    if "유튜브" in label:
        src_kind = "youtube_auto_cc" if is_auto else "youtube_official_cc"
    else:
        src_kind = "local_subtitles"
    return segs, src_kind, f"{label} 직접 요약"


def _resolve_summary_segments_with_source(
    *,
    explicit_segments: Optional[list[SegmentEditItem]],
    session_segments: list[SubtitleSegment],
    is_completed: bool,
    source_url: Optional[str],
    video_path: Optional[Path],
    source_lang: str,
    target_lang: str,
    allow_cc_fallback: bool,
) -> tuple[list[SubtitleSegment], str, str]:
    """완료 자막 우선 사용, 미완료 시 옵션 OFF 상태여도 유튜브 공식/자동 CC·내장 자막을 직접 요약 소스로 확보합니다."""
    if explicit_segments:
        return (
            _edit_items_to_segments(explicit_segments, source_lang=source_lang, target_lang=target_lang),
            "translated_subtitles",
            "번역 자막 정밀 요약",
        )
    if is_completed and session_segments:
        return session_segments, "translated_subtitles", "번역 자막 정밀 요약"

    if allow_cc_fallback:
        yt_target = (source_url or "").strip()
        if not yt_target and video_path is not None and is_youtube_url(str(video_path)):
            yt_target = str(video_path)
        if yt_target:
            try:
                extracted_yt = youtube_resolver.extract_existing_subtitles(
                    yt_target,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    allow_auto_captions=True,
                    prefer_target_lang=True,
                )
                if extracted_yt is not None and extracted_yt.segments:
                    segs, kind, label = _extracted_subtitles_to_summary_segments(
                        extracted_yt, target_lang=target_lang
                    )
                    if segs:
                        return segs, kind, label
            except Exception as exc:
                logger.debug("유튜브 빠른 요약용 CC 조회 생략: %s", exc)

        if video_path is not None and video_path.is_file():
            try:
                extracted_local = extract_local_subtitle_segments(
                    video_path,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    prefer_existing_subtitles=True,
                )
                if extracted_local is not None and extracted_local.segments:
                    segs, kind, label = _extracted_subtitles_to_summary_segments(
                        extracted_local, target_lang=target_lang
                    )
                    if segs:
                        return segs, kind, label
            except Exception as exc:
                logger.debug("로컬 빠른 요약용 내장/외부 자막 조회 생략: %s", exc)

    if session_segments:
        return (
            session_segments,
            "partial_subtitles",
            f"실시간 확보 구간({len(session_segments)}문장) 요약",
        )
    raise ValueError("요약할 자막 또는 유튜브 자막(CC)이 아직 없습니다. 첫 자막이 생성된 후 다시 시도해 주세요.")


def _resolve_summary_target_lang(req: VideoSummaryRequest, *, output_target_lang: str) -> str:
    """요약 목표 언어를 결정합니다 (기본값: 한국어 고정 'ko', 'output' 모드 시 자막 출력 언어 사용)."""
    mode = str(req.summary_lang_mode or "").strip().lower()
    if mode == "output":
        explicit = str(req.target_lang or "").strip().lower()
        return explicit or str(output_target_lang or "ko").strip().lower() or "ko"
    if mode == "fixed":
        fixed = str(req.summary_fixed_lang or "").strip().lower()
        explicit = str(req.target_lang or "").strip().lower()
        return fixed or explicit or "ko"
    explicit = str(req.target_lang or "").strip().lower()
    if explicit:
        return explicit
    return str(req.summary_fixed_lang or "ko").strip().lower() or "ko"


def _build_summary_response(
    *,
    segments: list[SubtitleSegment],
    media_identity: str,
    media_title: str,
    duration_sec: float,
    source_lang: str,
    target_lang: str,
    translator_backend: str,
    translator_model: Optional[str],
    llm_base_url: Optional[str],
    llm_api_key: Optional[str],
    chapters: list[dict[str, Any]],
    summary_source: str,
    summary_source_label: str,
    interactive: bool,
    allow_model_swap: bool,
    force_refresh: bool,
    cache_only: bool,
) -> dict[str, Any]:
    res = summary_service.generate_summary(
        segments=segments,
        media_identity=media_identity,
        media_title=media_title,
        duration_sec=duration_sec,
        source_lang=source_lang,
        target_lang=target_lang,
        translator_backend=translator_backend,
        translator_model=translator_model,
        llm_base_url=llm_base_url,
        llm_api_key=llm_api_key,
        chapters=chapters,
        summary_source=summary_source,
        summary_source_label=summary_source_label,
        interactive=interactive,
        allow_model_swap=allow_model_swap,
        force_refresh=force_refresh,
        cache_only=cache_only,
    )
    if res.get("summary"):
        from core.domain.models import VideoSummaryResult

        res["markdown"] = format_summary_markdown(VideoSummaryResult.from_dict(res["summary"]))
    return res


@app.post("/api/player/sessions/{session_id}/summary")
async def summarize_player_session(
    session_id: str,
    req: VideoSummaryRequest,
) -> dict[str, Any]:
    """실시간 플레이어 세션의 완료 자막 또는 유튜브 원문/자동 CC를 직접 요약해 타임라인을 생성합니다."""
    session = player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")

    opts = session.options
    session_output_lang = (
        opts.korean_target_lang
        if str(getattr(session, "detected_language", "") or opts.source_lang).lower().startswith("ko")
        and getattr(opts, "korean_target_lang", "ko")
        else opts.target_lang
    ) or "ko"
    eff_target_lang = _resolve_summary_target_lang(req, output_target_lang=session_output_lang)
    is_completed = getattr(session, "status", None) == LiveSessionStatus.COMPLETED
    is_live_streaming = getattr(session, "status", None) in (
        LiveSessionStatus.LOADING,
        LiveSessionStatus.STREAMING,
        LiveSessionStatus.SEEKING,
    )
    try:
        segments, summary_source, summary_source_label = await asyncio.to_thread(
            _resolve_summary_segments_with_source,
            explicit_segments=req.segments,
            session_segments=session.get_segments_sorted(),
            is_completed=is_completed,
            source_url=opts.source_url,
            video_path=opts.video_path,
            source_lang=req.source_lang or opts.source_lang,
            target_lang=eff_target_lang,
            allow_cc_fallback=bool(req.allow_cc_fallback),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    media_title = (
        (req.media_title or "").strip()
        or str(opts.media_title or "").strip()
        or opts.video_path.stem
    )
    media_identity = (
        (req.media_identity or "").strip()
        or str(opts.media_key or opts.source_url or opts.video_path).strip()
    )
    chapters = [ch.model_dump() for ch in req.chapters]

    try:
        return await asyncio.to_thread(
            _build_summary_response,
            segments=segments,
            media_identity=media_identity,
            media_title=media_title,
            duration_sec=float(req.duration_sec or session.duration_sec or 0.0),
            source_lang=req.source_lang or opts.source_lang,
            target_lang=eff_target_lang,
            translator_backend=req.translator_backend or opts.translator_backend,
            translator_model=req.translator_model if req.translator_model is not None else opts.translator_model,
            llm_base_url=req.llm_base_url if req.llm_base_url is not None else opts.llm_base_url,
            llm_api_key=req.llm_api_key if req.llm_api_key is not None else opts.llm_api_key,
            chapters=chapters,
            summary_source=summary_source,
            summary_source_label=summary_source_label,
            interactive=bool(req.interactive),
            allow_model_swap=not is_live_streaming,
            force_refresh=bool(req.force_refresh),
            cache_only=bool(req.cache_only),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"요약 타임라인 생성 실패: {exc}") from exc


@app.post("/api/jobs/{job_id}/summary")
async def summarize_batch_job(
    job_id: str,
    req: VideoSummaryRequest,
) -> dict[str, Any]:
    """일괄 자막 생성 작업의 완료 자막 또는 유튜브 원문/자동 CC를 직접 요약해 타임라인을 생성합니다."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")

    opts = job.options
    job_output_lang = (
        opts.korean_target_lang
        if str(opts.source_lang or "").lower().startswith("ko") and getattr(opts, "korean_target_lang", "ko")
        else opts.target_lang
    ) or "ko"
    eff_target_lang = _resolve_summary_target_lang(req, output_target_lang=job_output_lang)
    is_completed = job.stage == JobStage.COMPLETED
    try:
        segments, summary_source, summary_source_label = await asyncio.to_thread(
            _resolve_summary_segments_with_source,
            explicit_segments=req.segments,
            session_segments=list(job.segments),
            is_completed=is_completed,
            source_url=opts.source_url,
            video_path=job.video_path,
            source_lang=req.source_lang or opts.source_lang,
            target_lang=eff_target_lang,
            allow_cc_fallback=bool(req.allow_cc_fallback),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    media_title = (
        (req.media_title or "").strip()
        or str(opts.media_title or "").strip()
        or job.video_path.stem
    )
    media_identity = (
        (req.media_identity or "").strip()
        or str(opts.media_key or opts.source_url or job.video_path).strip()
    )
    dur_sec = float(
        req.duration_sec
        or (job.result.media_info.duration_sec if job.result is not None else 0.0)
        or opts.media_duration_sec
        or 0.0
    )
    chapters = [ch.model_dump() for ch in req.chapters]

    try:
        return await asyncio.to_thread(
            _build_summary_response,
            segments=segments,
            media_identity=media_identity,
            media_title=media_title,
            duration_sec=dur_sec,
            source_lang=req.source_lang or opts.source_lang,
            target_lang=eff_target_lang,
            translator_backend=req.translator_backend or opts.translator_backend,
            translator_model=req.translator_model if req.translator_model is not None else opts.translator_model,
            llm_base_url=req.llm_base_url if req.llm_base_url is not None else opts.llm_base_url,
            llm_api_key=req.llm_api_key if req.llm_api_key is not None else opts.llm_api_key,
            chapters=chapters,
            summary_source=summary_source,
            summary_source_label=summary_source_label,
            interactive=bool(req.interactive),
            allow_model_swap=True,
            force_refresh=bool(req.force_refresh),
            cache_only=bool(req.cache_only),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"요약 타임라인 생성 실패: {exc}") from exc


@app.post("/api/summary/generate")
async def generate_summary_from_segments(req: VideoSummaryRequest) -> dict[str, Any]:
    """전달된 자막 세그먼트 또는 유튜브/로컬 영상 CC를 직접 요약해 타임라인을 생성합니다."""
    src_lang = req.source_lang or "auto"
    tgt_lang = _resolve_summary_target_lang(req, output_target_lang="ko")
    raw_path_str = (req.video_path or req.media_identity or "").strip()
    source_url = raw_path_str if is_youtube_url(raw_path_str) else None
    local_path = Path(raw_path_str).expanduser() if raw_path_str and not source_url else None

    try:
        segments, summary_source, summary_source_label = await asyncio.to_thread(
            _resolve_summary_segments_with_source,
            explicit_segments=req.segments,
            session_segments=[],
            is_completed=bool(req.segments),
            source_url=source_url,
            video_path=local_path,
            source_lang=src_lang,
            target_lang=tgt_lang,
            allow_cc_fallback=bool(req.allow_cc_fallback),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    chapters = [ch.model_dump() for ch in req.chapters]

    try:
        return await asyncio.to_thread(
            _build_summary_response,
            segments=segments,
            media_identity=req.media_identity or req.video_path or req.media_title or "custom-segments",
            media_title=req.media_title or "영상 요약 타임라인",
            duration_sec=float(req.duration_sec or 0.0),
            source_lang=src_lang,
            target_lang=tgt_lang,
            translator_backend=req.translator_backend or "llm_local",
            translator_model=req.translator_model,
            llm_base_url=req.llm_base_url,
            llm_api_key=req.llm_api_key,
            chapters=chapters,
            summary_source=summary_source,
            summary_source_label=summary_source_label,
            interactive=bool(req.interactive),
            allow_model_swap=True,
            force_refresh=bool(req.force_refresh),
            cache_only=bool(req.cache_only),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"요약 타임라인 생성 실패: {exc}") from exc


# ---------------------------------------------------------------------------
# 모델 저장소 / 용량 관리 API (조회 · 온디맨드 다운로드 · 삭제 · 일괄 정리)
# ---------------------------------------------------------------------------


@app.get("/api/models")
def list_models() -> dict[str, Any]:
    return model_manager.list_models()


@app.post("/api/models/download")
def download_model_endpoint(req: ModelActionRequest) -> dict[str, Any]:
    try:
        return model_manager.start_download(req.model_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/models/delete")
def delete_model_endpoint(req: ModelActionRequest) -> dict[str, Any]:
    try:
        return model_manager.delete_model(req.model_id)
    except ModelBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/models/prune")
def prune_models_endpoint() -> dict[str, Any]:
    try:
        return model_manager.prune_non_default_models()
    except ModelBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class DictionaryUserEntryRequest(BaseModel):
    word: str
    meaning_ko: str
    reading: str = ""


@app.get("/api/dictionary/lookup")
def lookup_dictionary_endpoint(
    q: str = Query(..., min_length=1, max_length=120),
    lang: str = Query("auto"),
) -> dict[str, Any]:
    try:
        return dictionary_service.lookup(q, lang=lang)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/dictionary/user-entry")
def save_dictionary_user_entry_endpoint(req: DictionaryUserEntryRequest) -> dict[str, Any]:
    saved = dictionary_service.save_user_entry(
        req.word,
        req.meaning_ko,
        reading=req.reading,
    )
    return {"ok": saved, "word": req.word}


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


@app.get("/api/vocabulary")
def list_vocabulary_endpoint(
    q: str = Query(""),
    lang: str = Query(""),
    kind: str = Query(""),
    limit: int = Query(300, ge=1, le=1000),
) -> dict[str, Any]:
    items = vocabulary_repo.list_items(
        query=q,
        source_lang=lang,
        entry_kind=kind,
        limit=limit,
    )
    return {"items": items, "total": vocabulary_repo.count_items()}


@app.post("/api/vocabulary")
def save_vocabulary_endpoint(req: VocabularySaveRequest) -> dict[str, Any]:
    try:
        item = vocabulary_repo.save_item(
            word=req.word,
            reading=req.reading,
            meaning_ko=req.meaning_ko,
            part_of_speech=req.part_of_speech,
            source_lang=req.source_lang,
            example_source=req.example_source,
            example_translated=req.example_translated,
            media_path=req.media_path,
            media_title=req.media_title,
            timestamp_sec=req.timestamp_sec,
            note=req.note,
            entry_kind=req.entry_kind,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": item, "total": vocabulary_repo.count_items()}


@app.get("/api/vocabulary/export")
def export_vocabulary_endpoint(
    fmt: str = Query("anki"),
    q: str = Query(""),
    lang: str = Query(""),
    kind: str = Query(""),
) -> Response:
    payload, filename, media_type = vocabulary_repo.export_text(
        fmt=fmt,
        query=q,
        source_lang=lang,
        entry_kind=kind,
    )
    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.patch("/api/vocabulary/{item_id}")
def update_vocabulary_endpoint(item_id: int, req: VocabularyUpdateRequest) -> dict[str, Any]:
    updated = vocabulary_repo.update_item(
        item_id,
        meaning_ko=req.meaning_ko,
        reading=req.reading,
        note=req.note,
        increment_review=req.increment_review,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="단어장 항목을 찾을 수 없습니다.")
    return {"ok": True, "item": updated}


@app.delete("/api/vocabulary/{item_id}")
def delete_vocabulary_endpoint(item_id: int) -> dict[str, Any]:
    deleted = vocabulary_repo.delete_item(item_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="단어장 항목을 찾을 수 없습니다.")
    return {"ok": True, "total": vocabulary_repo.count_items()}


class TtsSynthesizeRequest(BaseModel):
    """실시간 자막 더빙 음성 합성 요청 모델."""

    text: str = Field(..., min_length=1, max_length=1000)
    engine: str = Field(default=settings.default_tts_engine)
    voice_id: str = Field(default=settings.default_tts_voice)
    lang: str = Field(default="ko")
    speed: float = Field(default=settings.default_tts_speed, ge=0.7, le=1.6)
    steps: int = Field(default=settings.default_tts_steps, ge=2, le=12)
    max_duration_sec: Optional[float] = Field(default=None, ge=0.0, le=60.0)
    session_id: Optional[str] = Field(default=None, max_length=128)
    speaker: Optional[str] = Field(default=None, max_length=32)
    speaker_gender: Optional[str] = Field(default=None, max_length=16)
    segment_start_sec: Optional[float] = Field(default=None, ge=0.0)
    segment_end_sec: Optional[float] = Field(default=None, ge=0.0)
    instruct: Optional[str] = Field(default=None, max_length=160)


@app.get("/api/tts/voices")
def list_tts_voices(engine: str = Query(default=settings.default_tts_engine)) -> dict[str, Any]:
    """사용 가능한 실시간 TTS 엔진·화자 목록과 인메모리 캐시 상태를 반환합니다."""
    try:
        voices = tts_dubbing_service.list_voices(engine)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "engines": tts_dubbing_service.list_engines(),
        "voices": voices,
        "default_engine": settings.default_tts_engine,
        "default_voice": settings.default_tts_voice,
        "default_speed": settings.default_tts_speed,
        "cache": tts_dubbing_service.get_cache_stats(),
    }


def _ensure_gpu_headroom_for_tts(engine_id: str) -> None:
    """Qwen3 0.6B(GPU) 적재 전 충분한 VRAM 여유(~3.2GB)를 확보하고 부족 시 하이브리드 RAM 오프로드로 전환합니다."""
    clean_engine = (engine_id or "").strip().lower()
    if clean_engine == "supertonic":
        if tts_registry.has_gpu_loaded():
            tts_registry.unload_gpu()
        return
    if clean_engine not in ("qwen3", "qwen3_clone"):
        return

    mark_gpu_tts_requested()

    try:
        adapter = tts_registry.get(clean_engine)
    except ValueError:
        return
    if adapter.is_loaded:
        return

    gpu = get_gpu_status(refresh=True)
    if not gpu.cuda_available:
        return

    # 다른 Qwen3 모드(CustomVoice <-> Base)가 적재된 상태면 워커 내부에서 ~2.4GB를 자동 교체 해제함
    swappable_mb = 2400 if tts_registry.has_gpu_loaded() else 0
    if int(gpu.free_vram_mb) + swappable_mb >= 3200:
        return

    if not _is_processing_busy():
        logger.info(
            "Qwen3 TTS(%s) VRAM 확보를 위해 유휴 ASR/LLM 모델을 정리합니다 (현재 여유 %d MB).",
            clean_engine,
            gpu.free_vram_mb,
        )
        _unload_non_tts_gpu_models()
        gpu = get_gpu_status(refresh=True)
    elif player_manager.reconfigure_translators_for_vram():
        release_cuda_memory()
        gpu = get_gpu_status(refresh=True)

    if int(gpu.free_vram_mb) + swappable_mb < 2700:
        raise HTTPException(
            status_code=503,
            detail=(
                f"GPU VRAM 여유 부족 ({gpu.free_vram_mb}MB) — 자막 생성/번역 작업 중에는 "
                "Supertonic-3(CPU)를 사용하거나 완료 후 Qwen3 0.6B를 선택해주세요."
            ),
        )


_GPU_TTS_ASYNC_LOCK = asyncio.Lock()


def _warmup_tts_with_guard(clean_engine: str) -> dict[str, Any]:
    with gpu_tts_activity():
        return tts_dubbing_service.warmup(clean_engine)


def _synth_tts_with_guard(**kwargs: Any):
    with gpu_tts_activity():
        text = str(kwargs.pop("text"))
        return tts_dubbing_service.synthesize_clip(text, **kwargs)


@app.post("/api/tts/warmup")
async def warmup_tts_engine(engine: str = Query(default=settings.default_tts_engine)) -> dict[str, Any]:
    """TTS 모델을 백그라운드 워커에서 사전 로드합니다."""
    clean_engine = (engine or settings.default_tts_engine).strip().lower()
    try:
        if clean_engine in ("qwen3", "qwen3_clone"):
            mark_gpu_tts_requested()
            async with _GPU_TTS_ASYNC_LOCK:
                await asyncio.to_thread(_ensure_gpu_headroom_for_tts, clean_engine)
                info = await asyncio.to_thread(_warmup_tts_with_guard, clean_engine)
        else:
            await asyncio.to_thread(_ensure_gpu_headroom_for_tts, clean_engine)
            info = await asyncio.to_thread(tts_dubbing_service.warmup, clean_engine)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"TTS 모델 로드 실패: {exc}") from exc
    return {"ok": True, **info}


def _resolve_session_speaker_ref(sess: Any, req: TtsSynthesizeRequest) -> Optional[dict[str, Any]]:
    fn = getattr(sess, "get_tts_speaker_reference", None)
    if fn is None:
        return None
    if req.segment_start_sec is not None:
        try:
            sig = inspect.signature(fn)
            if "segment_start_sec" in sig.parameters:
                return fn(
                    req.speaker or "",
                    segment_start_sec=req.segment_start_sec,
                    segment_end_sec=req.segment_end_sec,
                )
        except (TypeError, ValueError):
            pass
    return fn(req.speaker or "")


@app.post("/api/tts/synthesize")
async def synthesize_tts_clip(req: TtsSynthesizeRequest, request: Request) -> Response:
    """단일 자막 문장을 한국어 더빙 WAV(PCM16)로 즉시 합성해 반환합니다."""
    clean_engine = (req.engine or settings.default_tts_engine).strip().lower()
    ref_audio_path: Optional[str] = None
    ref_text = ""
    ref_cache_key = ""

    sess = player_manager.get_session(req.session_id) if req.session_id else None
    custom_pronunciations = tts_pronunciation_resolver.get_session_map(req.session_id)
    if (req.lang or "ko").strip().lower().startswith("ko") and sess is not None:
        preview_norm = normalize_tts_text(
            req.text,
            lang=req.lang,
            custom_pronunciations=custom_pronunciations,
        )
        tts_pronunciation_resolver.maybe_enqueue_unknown_tokens(
            req.session_id,
            preview_norm,
            session=sess,
        )

    if clean_engine == "qwen3_clone" and sess is not None:
        ref_info = await asyncio.to_thread(_resolve_session_speaker_ref, sess, req)
        if ref_info is not None:
            ref_audio_path = str(ref_info.get("path") or "") or None
            ref_text = str(ref_info.get("text") or "")
            ref_cache_key = str(ref_info.get("cache_key") or ref_audio_path or "")

    try:
        if clean_engine in ("qwen3", "qwen3_clone"):
            mark_gpu_tts_requested()
            async with _GPU_TTS_ASYNC_LOCK:
                if await request.is_disconnected():
                    return Response(status_code=204)
                await asyncio.to_thread(_ensure_gpu_headroom_for_tts, clean_engine)
                if await request.is_disconnected():
                    return Response(status_code=204)
                clip = await asyncio.to_thread(
                    _synth_tts_with_guard,
                    text=req.text,
                    engine_id=clean_engine,
                    voice_id=req.voice_id,
                    lang=req.lang,
                    speed=req.speed,
                    steps=req.steps,
                    max_duration_sec=req.max_duration_sec,
                    ref_audio_path=ref_audio_path,
                    ref_text=ref_text,
                    ref_cache_key=ref_cache_key,
                    speaker_gender=req.speaker_gender or "",
                    instruct=req.instruct,
                    custom_pronunciations=custom_pronunciations,
                )
        else:
            await asyncio.to_thread(_ensure_gpu_headroom_for_tts, clean_engine)
            clip = await asyncio.to_thread(
                tts_dubbing_service.synthesize_clip,
                req.text,
                engine_id=clean_engine,
                voice_id=req.voice_id,
                lang=req.lang,
                speed=req.speed,
                steps=req.steps,
                max_duration_sec=req.max_duration_sec,
                ref_audio_path=ref_audio_path,
                ref_text=ref_text,
                ref_cache_key=ref_cache_key,
                speaker_gender=req.speaker_gender or "",
                instruct=req.instruct,
                custom_pronunciations=custom_pronunciations,
            )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"TTS 합성 실패: {exc}") from exc

    if clip is None:
        return Response(status_code=204)

    return Response(
        content=clip.wav_bytes,
        media_type="audio/wav",
        headers={
            "Cache-Control": "no-store",
            "X-Substream-TTS-Duration": f"{clip.duration_sec:.3f}",
            "X-Substream-TTS-Speed": f"{clip.applied_speed:.2f}",
            "X-Substream-TTS-Cache": "hit" if clip.cached else "miss",
        },
    )


@app.post("/api/tts/cache/clear")
def clear_tts_cache() -> dict[str, Any]:
    """인메모리 TTS 더빙 오디오 캐시를 비웁니다."""
    cleared = tts_dubbing_service.clear_cache()
    return {"ok": True, **cleared}


if __name__ == "__main__":
    import time
    import uvicorn
    from core.infra.port_helper import open_dashboard_url, probe_app_health, resolve_server_port

    if _PRE_RESOLVED_PORT is not None and settings.substream_host == (os.environ.get("SNAPPLAYER_HOST") or os.environ.get("SUBSTREAM_HOST", "127.0.0.1")):
        mode, resolved_port = _PRE_RESOLVED_PORT
    else:
        mode, resolved_port = resolve_server_port(
            "snapplayer",
            preferred_port=settings.substream_port,
            host=settings.substream_host,
        )

    ACTIVE_PORT = resolved_port
    app_url = f"http://{settings.substream_host}:{resolved_port}"

    if mode == "already_running":
        print(f"[SnapPlayer] 이미 실행 중입니다: {app_url} (기존 대시보드를 엽니다)", flush=True)
        open_dashboard_url(app_url)
        raise SystemExit(0)

    def _open_when_ready() -> None:
        deadline = time.perf_counter() + 4.0
        while time.perf_counter() < deadline:
            if probe_app_health(resolved_port, host=settings.substream_host, timeout=0.15):
                break
            time.sleep(0.04)
        open_dashboard_url(app_url)

    print(f"[SnapPlayer] 고유 포트 확정: {app_url}", flush=True)
    launcher_state = os.environ.get("SNAPPLAYER_LAUNCHER_STATE") or os.environ.get("SUBSTREAM_LAUNCHER_STATE")
    if launcher_state:
        state_file = Path(launcher_state)
        pending_file = state_file.with_suffix(".tmp")
        pending_file.write_text(json.dumps({
            "port": resolved_port, "pid": os.getpid(), "url": app_url,
        }), encoding="utf-8")
        pending_file.replace(state_file)
    else:
        threading.Thread(target=_open_when_ready, daemon=True).start()
    uvicorn_server = uvicorn.Server(uvicorn.Config(
        app,
        host=settings.substream_host,
        port=resolved_port,
        reload=False,
        timeout_graceful_shutdown=1,
    ))
    ACTIVE_UVICORN_SERVER = uvicorn_server
    try:
        uvicorn_server.run()
    finally:
        ACTIVE_UVICORN_SERVER = None
        if _RESTART_REQUESTED.is_set() or _SERVER_STOP_EVENT.is_set():
            # lifespan에서 상태 저장 완료 후 백그라운드 추론/스레드풀 종료 대기로 콘솔이 닫히지 않는 현상 방지
            _cancel_restart_failsafe_exit()
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            except Exception:
                pass
            os._exit(0)
