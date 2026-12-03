"""실시간 AI 자막 플레이어 세션(`/api/player/*`) 라우터."""

from __future__ import annotations

import asyncio
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

from api.schemas import (
    CreatePlayerSessionRequest,
    LiveSegmentPatchRequest,
    PlayerExportRequest,
    PlayerHeartbeatRequest,
    PlayerMuxRequest,
    PlayerSeekRequest,
    RetranslateSegmentsRequest,
    SegmentEditItem,
    UpdatePlayerDubbingOptionsRequest,
)
from config import resolve_asr_backend
from core.domain.models import LivePlayerOptions, SubtitleSegment
from core.infra.media.youtube_resolver import YouTubeResolveError
from core.infra.subtitle.extractor import (
    SUPPORTED_SUBTITLE_EXTENSIONS,
    probe_available_subtitle_sources,
)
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
            source_lang=(item.source_lang or source_lang),
            target_lang=(item.target_lang or target_lang),
            tier=item.tier or "final",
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
    """최근 재생 목록 노출만 개별 제거하거나 전체 비웁니다(저장된 자막·교정본은 유지)."""
    import server as srv

    deleted = srv.player_manager.hide_recent_session(video_path=path, clear_all=clear_all)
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
    ref_sub_extractor = None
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
        eff_cc_target = (
            req.korean_target_lang
            if (str(req.source_lang or "").strip().lower().split("-")[0] == "ko" and str(req.target_lang or "").strip().lower() in {"", "auto"})
            else ("ko" if str(req.target_lang or "").strip().lower() in {"", "auto"} else req.target_lang)
        )
        ref_sub_extractor = lambda: yt.extract_existing_subtitles(
            src_url,
            source_lang=req.source_lang,
            target_lang=eff_cc_target,
            allow_auto_captions=req.allow_auto_captions,
            prefer_target_lang=req.prefer_target_subtitle,
        )
        if req.prefer_existing_subtitles:
            sub_extractor = ref_sub_extractor

    custom_sub_path: Optional[Path] = None
    if req.custom_subtitle_path:
        cand_sub = Path(req.custom_subtitle_path)
        if not cand_sub.is_file() or cand_sub.suffix.lower() not in SUPPORTED_SUBTITLE_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail="선택한 자막 파일을 찾을 수 없거나 지원하지 않는 형식(.smi/.srt/.vtt/.ass)입니다.",
            )
        custom_sub_path = cand_sub.resolve()

    options = LivePlayerOptions(
        video_path=video_path,
        device=req.device,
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
        skip_saved_restore=req.skip_saved_restore,
        resume_state_key=str(req.resume_state_key or "").strip() or None,
        rerun_mode=(req.rerun_mode or "none").strip().lower(),
        source_session_id=req.source_session_id or None,
        ignore_sidecar_subtitles=req.ignore_sidecar_subtitles,
        glossary=req.glossary,
        auto_glossary=req.auto_glossary,
        reflection_pass=req.reflection_pass,
        selective_reflection=req.selective_reflection,
        preferred_register=(req.preferred_register or "auto").strip().lower(),
        concise_dubbing=req.concise_dubbing,
        enable_adaptive_degradation=req.enable_adaptive_degradation,
        enable_closed_loop_dubbing=req.enable_closed_loop_dubbing,
        enable_isochronous_dubbing=req.enable_isochronous_dubbing,
        prefer_existing_subtitles=req.prefer_existing_subtitles,
        prefer_target_subtitle=req.prefer_target_subtitle,
        prefer_hardsub_ocr=req.prefer_hardsub_ocr,
        hardsub_band=req.hardsub_band,
        custom_subtitle_path=custom_sub_path,
        custom_subtitle_name=str(req.custom_subtitle_name or "").strip(),
        embedded_stream_index=req.embedded_stream_index,
        restore_previous_source=bool(req.restore_previous_source),
        source_url=resolved.source_url,
        media_key=resolved.media_key,
        media_title=resolved.media_title,
        media_context=getattr(resolved, "media_context", None),
        media_duration_sec=resolved.media_duration_sec,
        audio_source_url=resolved.audio_source_url,
        media_language_hint=str(getattr(resolved, "media_language_hint", "") or ""),
        info_json_path=getattr(resolved, "info_json_path", None),
        asr_hotwords=str(getattr(resolved, "asr_hotwords", "") or ""),
        audio_url_refresher=refresher,
        audio_source_resolver=audio_resolver,
        chunk_audio_extractor=chunk_extractor,
        subtitle_extractor=sub_extractor,
        reference_subtitle_extractor=ref_sub_extractor,
    )
    try:
        session = pm.create_session(options)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if req.glossary:
        srv.tts_pronunciation_resolver.seed_session(session.session_id, req.glossary)
    auto_glossary_state = session.get_auto_glossary_state()
    return {
        "session_id": session.session_id,
        "buffer_mode": options.buffer_mode,
        "lookahead_sec": options.lookahead_sec,
        "first_chunk_sec": options.first_chunk_sec,
        "chunk_sec": options.chunk_sec,
        "batch_schedule": options.batch_schedule,
        "restored_from_save": session.restored_from_save,
        "subtitle_source_kind": session.subtitle_source_kind,
        "subtitle_source_label": session.subtitle_source_label,
        "position_sec": round(float(getattr(session, "playback_sec", 0.0) or 0.0), 2),
        "status": session.status.value,
        "saved_bytes": session.saved_compressed_bytes,
        "media_title": options.media_title,
        "media_key": options.media_key,
        "duration_sec": session.duration_sec,
        "auto_glossary": options.auto_glossary,
        "selective_reflection": options.selective_reflection,
        **auto_glossary_state,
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
    return session.heartbeat(
        req.position_sec,
        paused=req.paused,
        playback_rate=req.playback_rate,
        tts_ready_until_sec=req.tts_ready_until_sec,
        tts_buffer_sec=req.tts_buffer_sec,
        tts_production_rate=req.tts_production_rate,
        tts_active=req.tts_active,
    )


@router.post("/api/player/sessions/{session_id}/dubbing-options")
def update_player_dubbing_options(
    session_id: str,
    req: UpdatePlayerDubbingOptionsRequest,
) -> dict[str, Any]:
    """실시간 세션의 3종 더빙·안정화 최적화 플래그를 독립 전환하고 텔레메트리를 반환합니다."""
    import server as srv

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    return session.update_dubbing_options(
        enable_adaptive_degradation=req.enable_adaptive_degradation,
        enable_closed_loop_dubbing=req.enable_closed_loop_dubbing,
        enable_isochronous_dubbing=req.enable_isochronous_dubbing,
    )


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
    result = session.patch_segments(edits, sync_sidecars=bool(req.sync_sidecars))
    if result.get("ok") is False:
        raise HTTPException(
            status_code=500,
            detail=result.get("error") or "자막 교정 저장에 실패했습니다.",
        )
    return result


@router.post("/api/player/sessions/{session_id}/retranslate")
def retranslate_player_segments(session_id: str, req: RetranslateSegmentsRequest) -> dict[str, Any]:
    """미번역(원문 폴백) 또는 지정된 문장만 선택적으로 재번역합니다."""
    import server as srv

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
    result = session.retranslate_segments(list(req.indices or []))
    if result.get("ok") is False:
        raise HTTPException(
            status_code=500,
            detail=result.get("error") or "선택 문장 재번역에 실패했습니다.",
        )
    return result


def _store_immutable_artifact(
    session: Any,
    attr_name: str,
    key: Any,
    src_path: Path,
    *,
    temp_dir: Path,
    bucket: str,
    artifact_id: str,
    prefer_hardlink: bool = False,
) -> Path:
    """요청 당시의 자막·병합 산출물을 불변 스냅샷으로 보존해 후속 요청 덮어쓰기를 방지합니다."""
    dest_dir = temp_dir / bucket / artifact_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / src_path.name
    if prefer_hardlink:
        try:
            os.link(src_path, dest_path)
        except OSError:
            shutil.copy2(src_path, dest_path)
    else:
        shutil.copy2(src_path, dest_path)
    store = getattr(session, attr_name, None)
    if not isinstance(store, dict):
        store = {}
        setattr(session, attr_name, store)
    if len(store) >= 32:
        oldest_key = next(iter(store))
        old_entry = store.pop(oldest_key, None)
        if isinstance(old_entry, tuple) and old_entry:
            try:
                Path(old_entry[0]).unlink(missing_ok=True)
            except OSError:
                pass
    store[key] = (dest_path, src_path.name)
    return dest_path


@router.post("/api/player/sessions/{session_id}/export")
def export_player_subtitles(session_id: str, req: PlayerExportRequest) -> dict[str, Any]:
    import server as srv
    from core.infra.subtitle.writers import count_fallback_segments

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")

    eff_source = getattr(session, "detected_language", None) or session.options.source_lang
    eff_target_fn = getattr(session, "_effective_target_lang", None)
    eff_target = eff_target_fn(eff_source) if callable(eff_target_fn) else session.options.target_lang
    edited = (
        _edit_items_to_segments(
            req.segments,
            source_lang=eff_source,
            target_lang=eff_target,
        )
        if req.segments is not None
        else None
    )
    artifact_id = uuid.uuid4().hex[:12]
    temp_root = srv.settings.resolve_path(srv.settings.temp_dir)
    snapshot_dir = temp_root / "export_artifacts" / f"{artifact_id}_stage"
    snapshot_files: dict[str, Path] = {}
    export_kwargs: dict[str, Any] = {
        "formats": req.formats,
        "bilingual": req.bilingual,
        "save_next_to_video": req.save_next_to_video,
        "edited_segments": edited,
        "offset_sec": req.offset_sec,
    }
    import inspect as _inspect

    try:
        sig = _inspect.signature(srv.player_manager.export_session_subtitles)
        has_var_kw = any(p.kind == _inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if has_var_kw or "snapshot_dir" in sig.parameters:
            export_kwargs["snapshot_dir"] = snapshot_dir
        if has_var_kw or "snapshot_out" in sig.parameters:
            export_kwargs["snapshot_out"] = snapshot_files
    except (TypeError, ValueError):
        pass
    saved = srv.player_manager.export_session_subtitles(
        session_id,
        **export_kwargs,
    )
    download_urls: dict[str, str] = {}
    for fmt_key, saved_path in saved.items():
        clean_fmt = str(fmt_key or "").strip().lower()
        snap_src = snapshot_files.get(clean_fmt)
        p_obj = snap_src if (snap_src is not None and snap_src.is_file()) else Path(saved_path)
        if p_obj.is_file():
            _store_immutable_artifact(
                session,
                "_exported_artifacts",
                (artifact_id, clean_fmt),
                p_obj,
                temp_dir=temp_root,
                bucket="export_artifacts",
                artifact_id=f"{artifact_id}_{clean_fmt}",
            )
            download_urls[clean_fmt] = (
                f"/api/player/sessions/{session_id}/download/{quote(clean_fmt)}"
                f"?bilingual={'true' if req.bilingual else 'false'}"
                f"&offset_sec={req.offset_sec}&artifact_id={artifact_id}"
            )
    shutil.rmtree(snapshot_dir, ignore_errors=True)
    if edited is not None:
        export_segs = edited
    elif callable(getattr(session, "get_segments_sorted", None)):
        export_segs = session.get_segments_sorted()
    else:
        export_segs = getattr(session, "segments", []) or []
    return {
        "saved": {k: str(v) for k, v in saved.items()},
        "artifact_id": artifact_id,
        "download_urls": download_urls,
        "fallback_count": count_fallback_segments(export_segs),
    }


@router.get("/api/player/sessions/{session_id}/download/{fmt}")
def download_player_subtitle(
    session_id: str,
    fmt: str,
    bilingual: bool = Query(default=False),
    offset_sec: float = Query(default=0.0),
    artifact_id: Optional[str] = Query(default=None),
) -> FileResponse:
    """실시간 플레이어 세션 자막을 파일 다운로드 응답(.smi / .srt 등)으로 제공합니다."""
    import server as srv

    clean_fmt = fmt.lower().strip()
    try:
        get_subtitle_writer(clean_fmt)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        cache_key = (clean_fmt, bool(bilingual), round(float(offset_sec), 3))
        session = srv.player_manager.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"플레이어 세션을 찾을 수 없습니다: {session_id}")
        artifacts = getattr(session, "_exported_artifacts", None)
        clean_aid = str(artifact_id or "").strip()
        if clean_aid:
            entry = artifacts.get((clean_aid, clean_fmt)) if isinstance(artifacts, dict) else None
            if isinstance(entry, tuple) and len(entry) >= 2 and Path(entry[0]).is_file():
                return FileResponse(
                    path=str(entry[0]),
                    filename=str(entry[1]),
                    media_type="application/octet-stream",
                )
            raise HTTPException(
                status_code=410,
                detail=f"만료되었거나 존재하지 않는 자막 다운로드 ID입니다: {clean_aid}",
            )
        cached_exports = getattr(session, "_last_exported_files", None)
        target = cached_exports.get(cache_key) if isinstance(cached_exports, dict) else None
        if target is None or not Path(target).is_file():
            saved = srv.player_manager.export_session_subtitles(
                session_id,
                formats=[clean_fmt],
                bilingual=bilingual,
                save_next_to_video=True,
                offset_sec=offset_sec,
            )
            target = saved.get(clean_fmt)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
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

    eff_source = getattr(session, "detected_language", None) or session.options.source_lang
    eff_target_fn = getattr(session, "_effective_target_lang", None)
    eff_target = eff_target_fn(eff_source) if callable(eff_target_fn) else session.options.target_lang
    edited = (
        _edit_items_to_segments(
            req.segments,
            source_lang=eff_source,
            target_lang=eff_target,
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

    artifact_id = uuid.uuid4().hex[:12]
    temp_root = srv.settings.resolve_path(srv.settings.temp_dir)
    artifact_path = _store_immutable_artifact(
        session,
        "_muxed_artifacts",
        artifact_id,
        Path(muxed_path),
        temp_dir=temp_root,
        bucket="mux_artifacts",
        artifact_id=artifact_id,
        prefer_hardlink=True,
    )
    last_muxed = getattr(session, "_last_muxed_files", None)
    if not isinstance(last_muxed, dict):
        last_muxed = {}
        session._last_muxed_files = last_muxed
    mux_cache_key = (
        str(req.container or "auto").strip().lower(),
        bool(req.bilingual),
        round(float(req.offset_sec), 3),
    )
    last_muxed[mux_cache_key] = (artifact_path, Path(muxed_path).name)

    return {
        "output_path": str(muxed_path),
        "filename": muxed_path.name,
        "artifact_id": artifact_id,
        "download_url": (
            f"/api/player/sessions/{session_id}/download-muxed"
            f"?container={quote(req.container)}&bilingual={'true' if req.bilingual else 'false'}"
            f"&offset_sec={req.offset_sec}&artifact_id={artifact_id}"
        ),
    }


@router.get("/api/player/sessions/{session_id}/download-muxed")
async def download_player_muxed_video(
    session_id: str,
    container: str = Query(default="auto"),
    bilingual: bool = Query(default=False),
    offset_sec: float = Query(default=0.0),
    artifact_id: Optional[str] = Query(default=None),
) -> FileResponse:
    """무손실 자막 병합이 완료된 영상을 브라우저 파일 다운로드로 제공합니다."""
    import server as srv

    session = srv.player_manager.get_session(session_id)
    clean_aid = str(artifact_id or "").strip()
    if session is not None:
        artifacts = getattr(session, "_muxed_artifacts", None)
        if clean_aid:
            entry = artifacts.get(clean_aid) if isinstance(artifacts, dict) else None
            if isinstance(entry, tuple) and len(entry) >= 2 and Path(entry[0]).is_file():
                return FileResponse(
                    path=str(entry[0]),
                    filename=str(entry[1]),
                    media_type="application/octet-stream",
                )
            raise HTTPException(
                status_code=410,
                detail=f"만료되었거나 존재하지 않는 영상 병합 다운로드 ID입니다: {clean_aid}",
            )
        last_muxed = getattr(session, "_last_muxed_files", None)
        mux_cache_key = (
            str(container or "auto").strip().lower(),
            bool(bilingual),
            round(float(offset_sec), 3),
        )
        if isinstance(last_muxed, dict):
            last_entry = last_muxed.get(mux_cache_key)
            if isinstance(last_entry, tuple) and len(last_entry) >= 2 and Path(last_entry[0]).is_file():
                return FileResponse(
                    path=str(last_entry[0]),
                    filename=str(last_entry[1]),
                    media_type="application/octet-stream",
                )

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


@router.get("/api/player/subtitle-sources")
async def list_player_subtitle_sources(
    video_path: str = Query(default=""),
    session_id: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    """현재 영상에서 교체·선택 가능한 자막 소스 후보(폴더 파일·내장 트랙·직전 작업본)를 조회합니다."""
    import server as srv

    pm = srv.player_manager
    active_sess = pm.get_session(session_id) if session_id else None
    raw_path = str(video_path or "").strip()
    source_url: Optional[str] = None
    target_path: Optional[Path] = None
    if active_sess is not None:
        source_url = active_sess.options.source_url
        target_path = active_sess.options.video_path
    elif raw_path:
        try:
            resolved = srv._resolve_media_input(raw_path)
            source_url = resolved.source_url
            target_path = resolved.video_path
        except Exception:
            target_path = Path(raw_path)

    if target_path is None:
        return {
            "is_local_file": False,
            "sidecars": [],
            "embedded_streams": [],
            "previous_source": None,
            "active_source": None,
        }

    probed = (
        await asyncio.to_thread(
            probe_available_subtitle_sources,
            target_path,
            ffprobe_bin=srv.settings.ffprobe_bin,
        )
        if (not source_url and target_path.is_file())
        else {"is_local_file": False, "sidecars": [], "embedded_streams": []}
    )
    prev_info = pm.get_previous_source_info(source_url=source_url, video_path=target_path)
    active_source = (
        {
            "kind": getattr(active_sess, "subtitle_source_kind", "") or "",
            "label": getattr(active_sess, "subtitle_source_label", "") or "",
            "restored_from_save": bool(getattr(active_sess, "restored_from_save", False)),
            "segment_count": len(getattr(active_sess, "_segments", []) or []),
        }
        if active_sess is not None
        else None
    )
    return {
        **probed,
        "previous_source": prev_info,
        "active_source": active_source,
    }


@router.post("/api/player/upload-subtitle")
async def upload_player_subtitle_file(file: UploadFile = File(...)) -> dict[str, Any]:
    """브라우저에서 선택/드롭한 외부 자막 파일(.smi/.srt/.vtt/.ass)을 세션 대체용으로 임시 저장합니다."""
    import server as srv

    orig_name = Path(file.filename or "subtitle.srt").name
    ext = Path(orig_name).suffix.lower()
    if ext not in SUPPORTED_SUBTITLE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="지원하지 않는 자막 형식입니다 (.smi, .sami, .srt, .vtt, .ass, .ssa 만 가능).",
        )

    max_bytes = 10 * 1024 * 1024
    raw = await file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail="자막 파일 크기가 너무 큽니다 (최대 10MB).")
    if not raw.strip():
        raise HTTPException(status_code=400, detail="빈 자막 파일입니다.")

    upload_dir = srv.settings.resolve_path(srv.settings.temp_dir) / "uploaded_subs"
    upload_dir.mkdir(parents=True, exist_ok=True)
    saved_path = upload_dir / f"{uuid.uuid4().hex[:12]}{ext}"
    saved_path.write_bytes(raw)
    return {
        "ok": True,
        "path": str(saved_path.resolve()),
        "filename": orig_name,
        "size_bytes": len(raw),
    }
