"""실시간 AI 자막 플레이어 세션(`/api/player/*`) 라우터."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse

from api.schemas import (
    CreatePlayerSessionRequest,
    LiveSegmentPatchRequest,
    PlayerExportRequest,
    PlayerHeartbeatRequest,
    PlayerMuxRequest,
    PlayerSeekRequest,
    SegmentEditItem,
)
from config import resolve_asr_backend
from core.domain.models import LivePlayerOptions, SubtitleSegment
from core.infra.media.youtube_resolver import YouTubeResolveError
from core.infra.subtitle.writers import get_subtitle_writer


router = APIRouter()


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


def _mux_player_session_sync(
    session_id: str,
    *,
    container: str,
    bilingual: bool,
    save_next_to_video: bool,
    edited: Optional[list[SubtitleSegment]],
    offset_sec: float = 0.0,
) -> Path:
    import server as srv

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise KeyError(f"실시간 플레이어 세션을 찾을 수 없습니다: {session_id}")
    src_video_path: Optional[Path] = None
    if session.options.source_url and not session.options.video_path.is_file():
        src_video_path = srv.youtube_resolver.ensure_local_playback(session.options.source_url)
    return srv.player_manager.mux_session_video(
        session_id,
        container=container,
        bilingual=bilingual,
        save_next_to_video=save_next_to_video,
        edited_segments=edited,
        video_source_path=src_video_path,
        offset_sec=offset_sec,
    )


@router.get("/api/player/recent")
def list_recent_player_videos(limit: int = Query(12, ge=1, le=30)) -> dict[str, Any]:
    """최근 재생·자막 생성 기록 목록을 최신순으로 반환합니다."""
    import server as srv

    return {"items": srv.player_manager.list_recent_sessions(limit=limit)}


@router.delete("/api/player/recent")
def delete_recent_player_video(
    path: Optional[str] = Query(default=None),
    clear_all: bool = Query(default=False),
) -> dict[str, Any]:
    """최근 재생 목록 항목을 개별 삭제하거나 전체 초기화합니다."""
    import server as srv

    deleted = srv.player_manager.delete_recent_session(video_path=path, clear_all=clear_all)
    return {"deleted": deleted}


@router.post("/api/player/sessions")
def create_player_session(req: CreatePlayerSessionRequest) -> dict[str, Any]:
    import server as srv

    settings = srv.settings
    yt = srv.youtube_resolver
    pm = srv.player_manager
    resolved = srv._resolve_media_input(req.video_path)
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
        refresher = lambda: yt.resolve(src_url, force_refresh=True).audio_url
        if not resolved.is_live:
            audio_resolver = lambda: yt.ensure_local_audio(src_url)
        chunk_extractor = (
            lambda wav_path, audio_filter, s_sec, d_sec: yt.extract_audio_section_wav(
                src_url,
                wav_path,
                audio_extractor=pm.audio_extractor,
                start_sec=s_sec,
                duration_sec=d_sec,
                audio_filter=audio_filter,
            )
        )
        if req.prefer_existing_subtitles:
            sub_extractor = lambda: yt.extract_existing_subtitles(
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
        hardsub_band=req.hardsub_band,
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
        session = pm.create_session(options)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if req.glossary:
        srv.tts_pronunciation_resolver.seed_session(session.session_id, req.glossary)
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


@router.get("/api/player/sessions/{session_id}/stream")
async def stream_player_session(session_id: str) -> StreamingResponse:
    import server as srv

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")

    snapshot, sub_q = session.subscribe_with_snapshot()

    return StreamingResponse(
        srv._iter_sse_queue(sub_q, lambda: session.unsubscribe(sub_q), initial_item=snapshot),
        media_type="text/event-stream",
    )


@router.post("/api/player/sessions/{session_id}/seek")
def seek_player_session(session_id: str, req: PlayerSeekRequest) -> dict[str, Any]:
    import server as srv

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    return session.seek(req.position_sec)


@router.post("/api/player/sessions/{session_id}/heartbeat")
def heartbeat_player_session(session_id: str, req: PlayerHeartbeatRequest) -> dict[str, Any]:
    import server as srv

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    return session.heartbeat(req.position_sec, paused=req.paused)


@router.post("/api/player/sessions/{session_id}/enable-speaker-analysis")
def enable_player_speaker_analysis(
    session_id: str,
    mode: Optional[str] = None,
) -> dict[str, Any]:
    import server as srv

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    return session.enable_speaker_analysis(speaker_mode=mode)


@router.get("/api/player/sessions/{session_id}/speakers")
def get_player_speaker_analysis(session_id: str) -> dict[str, Any]:
    import server as srv

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    return session.get_speaker_analysis_state()


@router.post("/api/player/sessions/{session_id}/stop")
def stop_player_session(session_id: str) -> dict[str, Any]:
    import server as srv

    ok = srv.player_manager.stop_session(session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    srv.tts_pronunciation_resolver.clear_session(session_id)
    return {"stopped": True, "session_id": session_id}


@router.patch("/api/player/sessions/{session_id}/segments")
def patch_player_segments(session_id: str, req: LiveSegmentPatchRequest) -> dict[str, Any]:
    """실시간 플레이어 세션의 화자·성별·자막(원문/번역문)을 즉시 수정하고 작업 상태를 영구 저장합니다."""
    import server as srv

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    edits = [item.model_dump(exclude_none=True) for item in req.edits]
    return session.patch_segments(edits, sync_sidecars=bool(req.sync_sidecars))


@router.post("/api/player/sessions/{session_id}/export")
def export_player_subtitles(session_id: str, req: PlayerExportRequest) -> dict[str, Any]:
    import server as srv

    session = srv.player_manager.get_session(session_id)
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
    saved = srv.player_manager.export_session_subtitles(
        session_id,
        formats=req.formats,
        bilingual=req.bilingual,
        save_next_to_video=req.save_next_to_video,
        edited_segments=edited,
        offset_sec=req.offset_sec,
    )
    return {"saved": {k: str(v) for k, v in saved.items()}}


@router.get("/api/player/sessions/{session_id}/download/{fmt}")
def download_player_subtitle(
    session_id: str,
    fmt: str,
    bilingual: bool = Query(default=False),
    offset_sec: float = Query(default=0.0),
) -> FileResponse:
    """실시간 플레이어 세션 자막을 파일 다운로드 응답(.smi / .srt 등)으로 제공합니다."""
    import server as srv

    clean_fmt = fmt.lower().strip()
    try:
        get_subtitle_writer(clean_fmt)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        saved = srv.player_manager.export_session_subtitles(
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


@router.post("/api/player/sessions/{session_id}/mux")
async def mux_player_video_endpoint(session_id: str, req: PlayerMuxRequest) -> dict[str, Any]:
    """실시간 플레이어 세션의 자막을 영상 파일과 무손실 병합합니다."""
    import server as srv

    session = srv.player_manager.get_session(session_id)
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


@router.get("/api/player/sessions/{session_id}/download-muxed")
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
