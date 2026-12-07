"""SnapPlayer FastAPI + SSE 웹 스튜디오 서버.

로컬 영상 파일 지정/드래그업로드 -> 실시간 음성인식·한국어 번역 스트리밍 ->
자막 인라인 편집 -> .smi / .srt / .ass / .vtt / .json 출력 및 미리보기를 제공합니다.
도메인별 라우터와 Pydantic 스키마는 `api/` 패키지로 분리되어 있습니다.
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import shutil
import sys
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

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
    # `python server.py`(__main__) 실행 시에도 `import server`가 동일 모듈(ACTIVE_UVICORN_SERVER/전역상태 공유)을 참조하도록 고정
    sys.modules.setdefault("server", sys.modules[__name__])

from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from api.routers import ALL_ROUTERS
from api.routers.jobs import (
    _cancel_job_by_id,
    _collect_queue_items_and_errors,
    _create_registered_job,
    _resolve_job_output_dir_and_stem,
    _run_job_worker,
    _run_queued_job_item,
)
from api.routers.media import (
    _ResolvedMediaInput,
    _guess_chapter_source_lang,
    _normalize_chapter_title_for_llm,
    _proxy_upstream_media,
    _resolve_media_input,
    _validate_preview_media_path,
)
from api.routers.player import _edit_items_to_segments, _mux_player_session_sync
from api.routers.summary_vocab import (
    _build_summary_response,
    _extracted_subtitles_to_summary_segments,
    _resolve_summary_segments_with_source,
    _resolve_summary_target_lang,
)
from api.routers.system import (
    _pick_folder_via_dialog,
    _pick_videos_via_dialog,
    _read_clipboard_text,
    _write_clipboard_text,
)
from api.routers.tts import (
    _ensure_gpu_headroom_for_tts,
    _resolve_session_speaker_ref,
    _synth_tts_with_guard,
    _warmup_tts_with_guard,
)
from api.schemas import (
    AppendBatchQueueRequest,
    BatchQueueItemInput,
    CacheConfigUpdateRequest,
    ChapterTranslateRequest,
    ClearCacheRequest,
    CreateBatchQueueRequest,
    CreateJobRequest,
    CreatePlayerSessionRequest,
    DeleteSavedVideosRequest,
    DictionaryUserEntryRequest,
    ExpandBatchSourcesRequest,
    ExportEditedRequest,
    GlossaryExtractRequest,
    HardsubOcrRequest,
    LiveSegmentPatchRequest,
    ModelActionRequest,
    MuxJobRequest,
    PlayerExportRequest,
    PlayerHeartbeatRequest,
    PlayerMuxRequest,
    PlayerSeekRequest,
    ResolveLocalMediaItem,
    ResolveLocalMediaRequest,
    SegmentEditItem,
    SegmentFieldPatch,
    SummaryChapterHint,
    TtsSynthesizeRequest,
    VideoSummaryRequest,
    VocabularySaveRequest,
    VocabularyUpdateRequest,
)
from config import APP_VERSION, BASE_DIR, load_settings
from core.domain.models import (
    JobStage,
    PipelineOptions,
    PipelineResult,
    SubtitleSegment,
)
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.asyncio_win_guard import install_proactor_connection_reset_filter
from core.infra.code_revision import collect_code_revision, summarize_code_revision
from core.infra.dictionary.lookup_service import DictionaryLookupService
from core.infra.dictionary.vocabulary_repo import SqliteVocabularyRepository
from core.infra.local_access import LocalAccessMiddleware
from core.infra.media.hls_proxy import YouTubeHlsProxy
from core.infra.media.preview_transcoder import MediaPreviewService
from core.infra.media.storyboard_extractor import LocalStoryboardService
from core.infra.media.stream_proxy import UpstreamMediaStreamProxy
from core.infra.media.vocal_separator import VocalSeparatorRegistry
from core.infra.media.youtube_resolver import YouTubeResolver
from core.infra.repository.chapter_repo import SqliteChapterRepository
from core.infra.repository.lexicon_repo import SqliteLexiconRepository
from core.infra.repository.summary_repo import SqliteSummaryRepository
from core.infra.subtitle.export_artifacts import prune_player_artifacts
from core.infra.translation.registry import TranslatorRegistry
from core.infra.tts.pronunciation_ko import SessionPronunciationResolver
from core.infra.tts.registry import TtsEngineRegistry
from core.logger import get_logger
from core.runtime_env import (
    get_gpu_status,
    get_system_ram_mb,
    is_gpu_tts_preferred,
    release_cuda_memory,
)
from core.service.batch_queue_service import BatchQueueManager
from core.service.gpu_idle_reclaimer import GpuIdleReclaimer
from core.service.lexicon_service import LexiconService, set_default_lexicon_service
from core.service.live_player_service import LivePlayerManager
from core.service.model_manager_service import ModelStorageService
from core.service.pipeline_service import PipelineService
from core.service.storage_cache_service import StorageCacheService
from core.service.summary_service import VideoSummaryService
from core.service.tts_dubbing_service import TtsDubbingService
from core.service.visual_context_service import VisualContextService
from core.service.vocal_separation_service import VocalSeparationService


logger = get_logger("substream.server")
settings = load_settings()


def _build_live_translator_profile() -> Optional[dict[str, Any]]:
    """ASR·번역·더빙이 공유하는 VRAM과 시스템 RAM의 실행 예산을 계산합니다."""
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
            "gpu_layers": None,
            "hybrid_mode": True,
        }

    # CPU 더빙(Supertonic/Edge) 사용 중에는 Qwen3용 4.5GB 유보를 해제해 9B/12B 병렬 슬롯과 풀 GPU 상주를 극대화
    fresh_gpu = get_gpu_status(refresh=True)
    free_vram = int(getattr(fresh_gpu, "free_vram_mb", 0) or getattr(gpu, "free_vram_mb", 0) or 0)
    max_par = max(1, int(settings.live_full_llm_parallel_groups))
    fit_target = 1280 if asr_loaded else 1920
    # Preserve space for the four-line prompt and output. Reduce slots to save VRAM first.
    if free_vram < 5600:
        return {
            "parallel_groups": min(max_par, 2),
            "ctx_per_slot": 2048,
            "fit_target_mb": fit_target,
            # A fixed layer count prevents llama.cpp from fitting the model to available VRAM.
            "gpu_layers": None,
            "hybrid_mode": True,
        }
    if free_vram >= 9200:
        target_par = min(max_par, 6)
    elif free_vram >= 7200:
        target_par = min(max_par, 5)
    elif free_vram >= 6000:
        target_par = min(max_par, 4)
    else:
        target_par = min(max_par, 3)
    return {
        "parallel_groups": target_par,
        "ctx_per_slot": 2048,
        "fit_target_mb": fit_target,
        "gpu_layers": None,
        "hybrid_mode": False,
    }


shared_asr_registry = AsrEngineRegistry(
    models_cache_dir=settings.resolve_path(settings.models_cache_dir),
    whisperjav_bin=settings.whisperjav_bin,
    asr_transcription_policy=settings.asr_transcription_policy,
    vibevoice_api_url=settings.vibevoice_api_url,
    vibevoice_timeout_sec=settings.vibevoice_timeout_sec,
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
storyboard_service = LocalStoryboardService(
    settings.resolve_path(settings.temp_dir) / "storyboard_cache",
    ffmpeg_bin=settings.ffmpeg_bin,
    ffprobe_bin=settings.ffprobe_bin,
)
dictionary_service = DictionaryLookupService(
    local_dict_dir=settings.resolve_path(Path("data/dictionary")),
)
vocabulary_repo = SqliteVocabularyRepository(
    settings.resolve_path(Path("data/vocabulary.db")),
)
lexicon_repo = SqliteLexiconRepository(
    settings.resolve_path(Path("data/lexicon.db")),
)
lexicon_service = LexiconService(lexicon_repo)
set_default_lexicon_service(lexicon_service)
asr_probe_registry = shared_asr_registry
tts_registry = TtsEngineRegistry(settings)
tts_dubbing_service = TtsDubbingService(
    tts_registry,
    max_cache_bytes=settings.tts_cache_max_bytes,
)
player_manager.set_dub_duration_predictor(
    lambda text: tts_dubbing_service.predict_supertonic_duration(
        text,
        voice_id=settings.default_tts_voice,
        speed=1.0,
    )
)
vocal_separator_registry = VocalSeparatorRegistry(
    model_dir=settings.resolve_path(settings.models_cache_dir) / "vocal_separation",
    roformer_model=settings.vocal_separation_model,
    enhancer_model=settings.speech_enhancer_model,
    ffmpeg_bin=settings.ffmpeg_bin,
    ffprobe_bin=settings.ffprobe_bin,
)
vocal_separation_service = VocalSeparationService(
    registry=vocal_separator_registry,
    cache_dir=settings.resolve_path(settings.temp_dir) / "vocal_stems",
    ffmpeg_bin=settings.ffmpeg_bin,
    ffprobe_bin=settings.ffprobe_bin,
    max_cache_bytes=int(settings.vocal_separation_cache_mb) * 1024 * 1024,
)
visual_context_service = VisualContextService(
    default_backend=settings.visual_context_backend,
    max_frames=settings.visual_context_max_frames,
    vlm_base_url=settings.vlm_base_url,
    vlm_model=settings.vlm_model,
    vlm_api_key=settings.vlm_api_key,
    vlm_timeout_sec=settings.vlm_timeout_sec,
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
    vocal_separator_registry.unload_all()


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
gpu_idle_reclaimer = GpuIdleReclaimer(
    translator_registry=shared_translator_registry,
    asr_registry=shared_asr_registry,
    tts_registry=tts_registry,
    tts_service=tts_dubbing_service,
    vocal_separator_registry=vocal_separator_registry,
    vocal_separation_service=vocal_separation_service,
    player_manager=player_manager,
    busy_check=_is_processing_busy,
    primary_ttl_sec=settings.gpu_idle_ttl_sec,
    aux_ttl_sec=settings.gpu_aux_idle_ttl_sec,
    check_interval_sec=settings.gpu_idle_check_interval_sec,
)
summary_repo = SqliteSummaryRepository(settings.resolve_path(settings.summary_db_path))
chapter_repo = SqliteChapterRepository(settings.resolve_path(settings.chapter_db_path))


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
    chapter_repo=chapter_repo,
    has_local_model_fn=_is_local_model_installed,
)
storage_cache_service = StorageCacheService(
    settings=settings,
    player_manager=player_manager,
    stream_proxy=stream_proxy,
    youtube_resolver=youtube_resolver,
    preview_service=preview_service,
    summary_repo=summary_repo,
    chapter_repo=chapter_repo,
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
_SHUTDOWN_LOCK = threading.Lock()
_SHUTDOWN_STARTED = False
_RESOURCES_ALREADY_SHUTDOWN = False
_SHUTDOWN_STATE: dict[str, Any] = {
    "active": False,
    "done": False,
    "phase": "idle",
    "pid": os.getpid(),
    "port": 0,
    "steps": [
        {"id": "saving", "label": "재생 세션 · 작업 상태 저장", "status": "pending", "detail": ""},
        {"id": "stopping_workers", "label": "실행 중인 AI · FFmpeg 작업 정리", "status": "pending", "detail": ""},
        {"id": "releasing_models", "label": "AI 모델 메모리 · 스트림 해제", "status": "pending", "detail": ""},
        {"id": "closing_server", "label": "로컬 서버 안전 종료", "status": "pending", "detail": ""},
    ],
}


def get_shutdown_status() -> dict[str, Any]:
    """현재 서버의 단계별 종료 진행 스냅샷을 반환합니다."""
    with _SHUTDOWN_LOCK:
        return {
            "active": bool(_SHUTDOWN_STATE["active"]),
            "done": bool(_SHUTDOWN_STATE["done"]),
            "phase": str(_SHUTDOWN_STATE["phase"]),
            "pid": int(os.getpid()),
            "port": int(ACTIVE_PORT),
            "steps": [dict(step) for step in _SHUTDOWN_STATE["steps"]],
        }


def _update_shutdown_step(step_id: str, status: str, detail: str = "") -> None:
    with _SHUTDOWN_LOCK:
        _SHUTDOWN_STATE["active"] = True
        _SHUTDOWN_STATE["phase"] = step_id
        for step in _SHUTDOWN_STATE["steps"]:
            if step["id"] == step_id:
                step["status"] = status
                if detail:
                    step["detail"] = detail
                break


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


class NoCacheStaticFiles(StaticFiles):
    """개발·로컬 앱 UI 변경 시 브라우저 정적 캐시 잔존으로 화면 깨짐을 방지한다."""

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        return response


def _shutdown_resources() -> None:
    global _RESOURCES_ALREADY_SHUTDOWN
    with _SHUTDOWN_LOCK:
        if _RESOURCES_ALREADY_SHUTDOWN:
            return
        _RESOURCES_ALREADY_SHUTDOWN = True
    gpu_idle_reclaimer.stop(timeout=1.5)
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
    storyboard_service.shutdown()


def _run_graceful_shutdown_sequence() -> None:
    """데스크톱 앱 종료 시 UI가 단계를 추적할 수 있도록 서버 리소스를 순서대로 정리합니다."""
    global _RESOURCES_ALREADY_SHUTDOWN
    try:
        # 1단계: 유휴 GPU 감시 중단·활성 재생 세션·자막 상태 저장 및 SSE 스트림 종료 통지
        _update_shutdown_step("saving", "running", "재생 위치 및 자막 작업 저장 중…")
        gpu_idle_reclaimer.stop(timeout=1.5)
        active_sessions = len(player_manager.get_active_session_ids())
        _notify_all_sse_shutdown()
        player_stopped = player_manager.stop_all(timeout=3.0)
        _update_shutdown_step(
            "saving",
            "done",
            f"재생 세션 {active_sessions}건 저장 완료" if active_sessions else "저장할 활성 세션 없음",
        )

        # 2단계: 배치 큐·백그라운드 워커 및 FFmpeg 작업 중지
        _update_shutdown_step("stopping_workers", "running", "AI · FFmpeg 하위 작업 중지 중…")
        batch_queue_manager.cancel_all(active_job_canceller=_cancel_job_by_id)
        with JOBS_LOCK:
            jobs = list(JOBS.values())
            for job in jobs:
                job.cancel_flag = True
        deadline = time.monotonic() + 2.0
        for job in jobs:
            if job.worker is not None:
                job.worker.join(timeout=max(0.0, deadline - time.monotonic()))
        _update_shutdown_step(
            "stopping_workers",
            "done",
            f"백그라운드 작업 {len(jobs)}건 정리 완료" if jobs else "실행 중인 AI 작업 없음",
        )

        # 3단계: AI 모델 메모리·캐시 해제
        _update_shutdown_step("releasing_models", "running", "GPU / RAM 모델 캐시 해제 중…")
        all_workers_done = player_stopped and all(j.worker is None or not j.worker.is_alive() for j in jobs)
        if all_workers_done:
            _unload_all_cached_models()
        with _SHUTDOWN_LOCK:
            _RESOURCES_ALREADY_SHUTDOWN = True
        _update_shutdown_step(
            "releasing_models",
            "done",
            "모델 · 메모리 해제 완료" if all_workers_done else "진행 중 워커는 소유자가 일괄 정리",
        )

        # 4단계: 로컬 HTTP/Uvicorn 서버 종료 신호 전달
        _update_shutdown_step("closing_server", "running", f"로컬 서버(PID {os.getpid()}) 종료 중…")
        _RESTART_REQUESTED.set()
        _schedule_restart_failsafe_exit(timeout_sec=5.0)
        with _SHUTDOWN_LOCK:
            _SHUTDOWN_STATE["done"] = True
            _SHUTDOWN_STATE["phase"] = "done"
            for step in _SHUTDOWN_STATE["steps"]:
                if step["id"] == "closing_server":
                    step["status"] = "done"
                    step["detail"] = f"서버(PID {os.getpid()}) 안전 종료 시작"
        # UI/런처가 완료 상태를 읽을 수 있도록 짧은 여유 후 Uvicorn 루프 탈출
        time.sleep(0.18)
        if ACTIVE_UVICORN_SERVER is not None:
            ACTIVE_UVICORN_SERVER.should_exit = True
    except Exception as exc:
        logger.warning("단계별 서버 종료 중 예외 발생: %s", exc)
        _RESTART_REQUESTED.set()
        if ACTIVE_UVICORN_SERVER is not None:
            ACTIVE_UVICORN_SERVER.should_exit = True


def start_graceful_shutdown() -> dict[str, Any]:
    """단계별 안전 종료 스레드를 1회만 시작하고 초기 상태 스냅샷을 반환합니다."""
    global _SHUTDOWN_STARTED
    with _SHUTDOWN_LOCK:
        already = _SHUTDOWN_STARTED
        if not already:
            _SHUTDOWN_STARTED = True
            _SHUTDOWN_STATE["active"] = True
            _SHUTDOWN_STATE["phase"] = "saving"
    if not already:
        worker = threading.Thread(
            target=_run_graceful_shutdown_sequence,
            daemon=True,
            name="snapplayer-graceful-shutdown",
        )
        worker.start()
    return get_shutdown_status()


def _prune_startup_caches() -> None:
    """서버 시작 시 잔여 유튜브 영상(.mp4) 캐시와 유휴 세션 임시 WAV 폴더를 정리합니다."""
    youtube_resolver.prune_disk_cache(purge_video_files=True)
    tmp_root = settings.resolve_path(settings.temp_dir)
    prune_player_artifacts(tmp_root)
    if tmp_root.is_dir():
        active_dirs = {f"live_{sid}" for sid in player_manager.get_active_session_ids()}
        for entry in list(tmp_root.iterdir()):
            if entry.is_dir() and entry.name.startswith("live_") and entry.name not in active_dirs:
                shutil.rmtree(entry, ignore_errors=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _SHUTDOWN_STARTED, _RESOURCES_ALREADY_SHUTDOWN
    install_proactor_connection_reset_filter()
    _SERVER_STOP_EVENT.clear()
    _RESTART_REQUESTED.clear()
    _cancel_restart_failsafe_exit()
    with _SHUTDOWN_LOCK:
        _SHUTDOWN_STARTED = False
        _RESOURCES_ALREADY_SHUTDOWN = False
        _SHUTDOWN_STATE["active"] = False
        _SHUTDOWN_STATE["done"] = False
        _SHUTDOWN_STATE["phase"] = "idle"
        for step in _SHUTDOWN_STATE["steps"]:
            step["status"] = "pending"
            step["detail"] = ""
    try:
        try:
            await asyncio.to_thread(_prune_startup_caches)
        except Exception as exc:
            logger.debug("시작 시 캐시 자동 정리 생략: %s", exc)
        gpu_idle_reclaimer.start()
        yield
    finally:
        _notify_all_sse_shutdown()
        await hls_proxy.aclose()
        await stream_proxy.aclose()
        await asyncio.to_thread(_shutdown_resources)


app = FastAPI(title="SnapPlayer", version=APP_VERSION, lifespan=lifespan)
app.add_middleware(LocalAccessMiddleware)
ACTIVE_PORT = settings.substream_port
SERVER_STARTED_AT = datetime.now(timezone.utc).isoformat(timespec="seconds")
BOOT_CODE_REVISION = summarize_code_revision(collect_code_revision(BASE_DIR))
UI_DIR = BASE_DIR / "ui"
if UI_DIR.is_dir():
    app.mount("/static", NoCacheStaticFiles(directory=str(UI_DIR)), name="static")

for _router in ALL_ROUTERS:
    app.include_router(_router)


if __name__ == "__main__":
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
