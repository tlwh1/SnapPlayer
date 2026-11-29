"""일괄 자막 생성 작업(`/api/jobs`) 및 다중 파일·재생목록 일괄 큐(`/api/batch-queues`) 라우터."""

from __future__ import annotations

import asyncio
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from api.schemas import (
    AppendBatchQueueRequest,
    BatchQueueItemInput,
    CreateBatchQueueRequest,
    CreateJobRequest,
    ExpandBatchSourcesRequest,
    ExportEditedRequest,
    MuxJobRequest,
)
from config import resolve_asr_backend
from core.domain.models import (
    JobStage,
    PipelineOptions,
    ProgressEvent,
    SubtitleSegment,
)
from core.infra.media.youtube_resolver import YouTubeResolveError, sanitize_media_title
from core.infra.subtitle.muxer import mux_segments_into_video
from core.infra.subtitle.writers import get_subtitle_writer
from core.logger import get_logger
from core.service.batch_queue_service import (
    BatchQueueItem,
    BatchQueueState,
    expand_batch_sources,
)
from core.service.pipeline_service import JobCancelledError


logger = get_logger("substream.server")
router = APIRouter()


def _cancel_job_by_id(job_id: str) -> None:
    import server as srv

    with srv.JOBS_LOCK:
        job = srv.JOBS.get(job_id)
    if job is not None:
        job.cancel_flag = True


def _run_job_worker(
    job: Any,
    *,
    queue_item: Optional[BatchQueueItem] = None,
    queue_state: Optional[BatchQueueState] = None,
) -> None:
    import server as srv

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
        result = srv.service.run(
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
        with srv.JOBS_LOCK:
            srv._prune_finished_jobs_locked()


def _create_registered_job(req: CreateJobRequest) -> tuple[Any, Path]:
    import server as srv

    settings = srv.settings
    yt = srv.youtube_resolver
    resolved = srv._resolve_media_input(req.video_path)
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
            audio_source = str(yt.ensure_local_audio(resolved.source_url))
        except YouTubeResolveError as exc:
            logger.warning("배치 작업 오디오 프리페치 실패 (직접 스트림 폴백): %s", exc)

    sub_extractor = None
    ref_sub_extractor = None
    if resolved.source_url:
        src_url_job = resolved.source_url
        ref_sub_extractor = lambda: yt.extract_existing_subtitles(
            src_url_job,
            source_lang=req.source_lang,
            target_lang=req.target_lang,
        )
        if req.prefer_existing_subtitles:
            sub_extractor = ref_sub_extractor

    mux_source_resolver = None
    if resolved.source_url:
        src_url_mux = resolved.source_url
        mux_source_resolver = lambda: yt.ensure_local_playback(src_url_mux)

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
        include_speaker_labels=req.include_speaker_labels,
        max_line_chars=req.max_line_chars,
        use_translation_cache=req.use_translation_cache,
        unload_asr_before_translate=req.unload_asr_before_translate,
        start_sec=req.start_sec,
        duration_sec=req.duration_sec,
        glossary=req.glossary,
        auto_glossary=req.auto_glossary,
        reflection_pass=req.reflection_pass,
        selective_reflection=req.selective_reflection,
        preferred_register=(req.preferred_register or "auto").strip().lower(),
        prefer_existing_subtitles=req.prefer_existing_subtitles,
        prefer_hardsub_ocr=req.prefer_hardsub_ocr,
        hardsub_band=req.hardsub_band,
        mux_video=req.mux_video,
        mux_container=req.mux_container,
        source_url=resolved.source_url,
        media_key=resolved.media_key,
        media_title=resolved.media_title,
        media_context=getattr(resolved, "media_context", None),
        media_duration_sec=resolved.media_duration_sec,
        audio_source_url=audio_source,
        media_language_hint=str(getattr(resolved, "media_language_hint", "") or ""),
        info_json_path=getattr(resolved, "info_json_path", None),
        asr_hotwords=str(getattr(resolved, "asr_hotwords", "") or ""),
        subtitle_extractor=sub_extractor,
        reference_subtitle_extractor=ref_sub_extractor,
        mux_source_resolver=mux_source_resolver,
    )
    job = srv.JobState(job_id=job_id, video_path=video_path, options=options)
    with srv.JOBS_LOCK:
        srv.JOBS[job_id] = job
        srv._prune_finished_jobs_locked()
    return job, out_dir


def _resolve_job_output_dir_and_stem(job: Any, *, save_next_to_video: bool) -> tuple[Path, str]:
    import server as srv

    stem = (
        sanitize_media_title(job.options.media_title, fallback=job.video_path.stem)
        if job.options.media_title
        else job.video_path.stem
    )
    out_dir = (
        job.video_path.parent
        if (save_next_to_video and not job.options.source_url)
        else (job.options.output_dir or srv.settings.resolve_path(srv.settings.output_dir) / stem)
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir, stem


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


async def _collect_queue_items_and_errors(
    items: list[BatchQueueItemInput],
    sources: list[str],
    *,
    recursive: bool,
    expand_playlists: bool,
) -> tuple[list[dict[str, Any]], list[str]]:
    import server as srv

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
            youtube_resolver=srv.youtube_resolver,
            recursive=recursive,
            expand_playlists=expand_playlists,
        )
        raw_items.extend(expanded["items"])
        errors.extend(expanded["errors"])
    return raw_items, errors


@router.post("/api/jobs")
def create_job(req: CreateJobRequest) -> dict[str, Any]:
    job, out_dir = _create_registered_job(req)
    thread = threading.Thread(target=_run_job_worker, args=(job,), daemon=True)
    job.worker = thread
    thread.start()
    return {"job_id": job.job_id, "output_dir": str(out_dir)}


@router.get("/api/jobs/{job_id}/stream")
async def stream_job(job_id: str) -> StreamingResponse:
    import server as srv

    with srv.JOBS_LOCK:
        job = srv.JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")

    sub_q = job.add_subscriber()

    def _cleanup() -> None:
        with job.lock:
            if sub_q in job.subscribers:
                job.subscribers.remove(sub_q)

    return StreamingResponse(srv._iter_sse_queue(sub_q, _cleanup), media_type="text/event-stream")


@router.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict[str, Any]:
    import server as srv

    with srv.JOBS_LOCK:
        job = srv.JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    job.cancel_flag = True
    return {"cancelled": True, "job_id": job_id}


@router.post("/api/jobs/{job_id}/export")
def export_edited_subtitles(job_id: str, req: ExportEditedRequest) -> dict[str, Any]:
    """UI에서 인라인 수정된 한국어 자막을 .smi / .srt 등으로 재저장합니다."""
    import server as srv

    with srv.JOBS_LOCK:
        job = srv.JOBS.get(job_id)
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
        writer.write(
            edited_segments,
            target,
            bilingual=req.bilingual,
            title=stem,
            include_speaker=req.include_speaker_labels,
        )
        if job.result is not None:
            job.result.output_files[clean_fmt] = target
        saved[clean_fmt] = str(target)

    return {"saved": saved}


@router.post("/api/jobs/{job_id}/mux")
async def mux_job_video_endpoint(job_id: str, req: MuxJobRequest) -> dict[str, Any]:
    """완료(또는 편집)된 작업의 자막을 원본 영상과 재인코딩 없이 무손실 병합합니다."""
    import server as srv

    with srv.JOBS_LOCK:
        job = srv.JOBS.get(job_id)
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
            src_video = await asyncio.to_thread(srv.youtube_resolver.ensure_local_playback, job.options.source_url)
        except YouTubeResolveError as exc:
            raise HTTPException(status_code=400, detail=f"유튜브 원본 영상 확보 실패: {exc}") from exc

    out_dir, stem = _resolve_job_output_dir_and_stem(job, save_next_to_video=req.save_next_to_video)
    existing_srt = (
        job.result.output_files.get("srt")
        if (
            job.result
            and req.segments is None
            and req.bilingual == job.options.bilingual
            and req.include_speaker_labels == job.options.include_speaker_labels
        )
        else None
    )
    try:
        mux_res = await asyncio.to_thread(
            mux_segments_into_video,
            src_video,
            segments,
            out_dir,
            stem=stem,
            existing_srt_path=existing_srt,
            ffmpeg_bin=srv.settings.ffmpeg_bin,
            container=req.container,
            subtitle_lang=job.options.target_lang,
            bilingual=req.bilingual,
            subtitle_title=f"SubStream AI ({job.options.target_lang})",
            include_speaker=req.include_speaker_labels,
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


@router.get("/api/jobs/{job_id}/download/{fmt}")
def download_subtitle(job_id: str, fmt: str) -> FileResponse:
    import server as srv

    with srv.JOBS_LOCK:
        job = srv.JOBS.get(job_id)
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


@router.post("/api/batch-queues/expand")
async def expand_batch_queue_sources(req: ExpandBatchSourcesRequest) -> dict[str, Any]:
    """여러 경로·로컬 폴더·유튜브 재생목록 입력을 큐 개별 항목으로 확장합니다."""
    import server as srv

    return await asyncio.to_thread(
        expand_batch_sources,
        req.sources,
        youtube_resolver=srv.youtube_resolver,
        recursive=req.recursive,
        expand_playlists=req.expand_playlists,
        max_items=max(1, min(200, int(req.max_items or 100))),
    )


@router.post("/api/batch-queues")
async def create_batch_queue(req: CreateBatchQueueRequest) -> dict[str, Any]:
    """다중 영상·폴더·유튜브 재생목록을 순차 실행하는 일괄 큐를 생성합니다."""
    import server as srv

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
    qstate = srv.batch_queue_manager.create_queue(
        raw_items,
        payload_template=template,
        runner_fn=srv._run_queued_job_item,
    )
    snap = qstate.snapshot()
    snap["expand_errors"] = errors
    return snap


@router.get("/api/batch-queues")
def list_batch_queues() -> dict[str, Any]:
    import server as srv

    return {"queues": srv.batch_queue_manager.list_queues()}


@router.get("/api/batch-queues/{queue_id}")
def get_batch_queue(queue_id: str) -> dict[str, Any]:
    import server as srv

    qstate = srv.batch_queue_manager.get_queue(queue_id)
    if qstate is None:
        raise HTTPException(status_code=404, detail="일괄 큐를 찾을 수 없습니다.")
    return qstate.snapshot()


@router.get("/api/batch-queues/{queue_id}/stream")
async def stream_batch_queue(queue_id: str) -> StreamingResponse:
    import server as srv

    qstate = srv.batch_queue_manager.get_queue(queue_id)
    if qstate is None:
        raise HTTPException(status_code=404, detail="일괄 큐를 찾을 수 없습니다.")

    sub_q = qstate.add_subscriber()

    def _cleanup() -> None:
        with qstate.lock:
            if sub_q in qstate.subscribers:
                qstate.subscribers.remove(sub_q)

    return StreamingResponse(srv._iter_sse_queue(sub_q, _cleanup), media_type="text/event-stream")


@router.post("/api/batch-queues/{queue_id}/append")
async def append_batch_queue(queue_id: str, req: AppendBatchQueueRequest) -> dict[str, Any]:
    import server as srv

    raw_items, errors = await _collect_queue_items_and_errors(
        req.items,
        req.sources,
        recursive=req.recursive,
        expand_playlists=req.expand_playlists,
    )
    if not raw_items:
        raise HTTPException(status_code=400, detail=errors[0] if errors else "추가할 유효한 영상 항목이 없습니다.")
    try:
        qstate = srv.batch_queue_manager.append_items(queue_id, raw_items, runner_fn=srv._run_queued_job_item)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    snap = qstate.snapshot()
    snap["expand_errors"] = errors
    return snap


@router.post("/api/batch-queues/{queue_id}/cancel")
def cancel_batch_queue(queue_id: str) -> dict[str, Any]:
    import server as srv

    try:
        qstate = srv.batch_queue_manager.cancel_queue(queue_id, active_job_canceller=_cancel_job_by_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return qstate.snapshot()


@router.post("/api/batch-queues/{queue_id}/retry-failed")
def retry_failed_batch_queue(queue_id: str) -> dict[str, Any]:
    import server as srv

    try:
        qstate = srv.batch_queue_manager.retry_failed(queue_id, runner_fn=srv._run_queued_job_item)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return qstate.snapshot()
