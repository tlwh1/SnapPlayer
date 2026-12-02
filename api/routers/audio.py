"""음원 분리(BGM/SFX 보존 · 보컬 제거) 및 음성 향상 API 라우터."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from api.schemas import VocalSeparationStartRequest
from core.infra.media.youtube_resolver import is_youtube_url

router = APIRouter()

_AUDIO_MIME_MAP = {
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
}


@router.get("/api/audio/separation/backends")
def list_vocal_separation_backends() -> dict[str, Any]:
    """사용 가능한 음원 분리(Mel-Band RoFormer / FFmpeg) 및 음성 향상(ClearerVoice) 백엔드 목록을 반환합니다."""
    import server as srv

    return {
        "default_backend": srv.settings.vocal_separation_backend,
        "backends": srv.vocal_separator_registry.list_backends(),
    }


@router.post("/api/audio/separation/start")
def start_vocal_separation(req: VocalSeparationStartRequest) -> dict[str, Any]:
    """현재 재생 중인 영상(또는 지정 경로)에서 보컬을 제거한 BGM 스템을 비동기 생성합니다."""
    import server as srv

    raw_source: Optional[str] = (req.video_path or "").strip() or None
    media_identity = raw_source or ""
    source_resolver = None
    sess = srv.player_manager.get_session(req.session_id) if req.session_id else None

    if sess is not None:
        media_identity = str(getattr(sess.options, "source_url", "") or getattr(sess.options, "video_path", "") or media_identity)
        active_src_fn = getattr(sess, "_active_audio_source", None)
        if callable(active_src_fn):
            try:
                resolved = active_src_fn()
                if resolved:
                    raw_source = str(resolved)
            except Exception:
                pass
        if not raw_source:
            raw_source = str(getattr(sess.options, "audio_source_url", "") or getattr(sess.options, "video_path", "") or "")

    if not raw_source:
        raise HTTPException(status_code=400, detail="음원 분리를 실행할 영상 경로 또는 활성 session_id가 필요합니다.")

    if is_youtube_url(raw_source):
        yt_url = raw_source
        media_identity = media_identity or yt_url

        def _resolve_yt_audio() -> str:
            info = srv.youtube_resolver.resolve_stream(yt_url)
            if info.audio_local_path and Path(info.audio_local_path).is_file():
                return str(info.audio_local_path)
            if info.audio_stream_url:
                return str(info.audio_stream_url)
            return str(info.stream_url)

        source_resolver = _resolve_yt_audio
    elif not raw_source.startswith(("http://", "https://")):
        local_path = Path(raw_source)
        if not local_path.is_file():
            raise HTTPException(status_code=404, detail=f"영상/오디오 파일을 찾을 수 없습니다: {raw_source}")

    speech_intervals: Optional[list[tuple[float, float]]] = None
    if sess is not None:
        try:
            snap = sess.get_status()
            if str(snap.get("status") or "").lower() == "completed":
                segs = getattr(sess, "_segments", None) or []
                if segs:
                    speech_intervals = [
                        (float(s.start_sec), float(s.end_sec))
                        for s in segs
                        if float(getattr(s, "end_sec", 0.0)) > float(getattr(s, "start_sec", 0.0))
                    ]
        except Exception:
            speech_intervals = None

    def _live_status_fn() -> tuple[float, float]:
        target_sess = srv.player_manager.get_session(req.session_id) if req.session_id else None
        if target_sess is None:
            active_fn = getattr(srv.player_manager, "get_active_session", None)
            if callable(active_fn):
                target_sess = active_fn()
        if target_sess is None:
            return 0.0, 999.0
        snap = target_sess.get_status()
        pb_val = float(snap.get("playback_sec") or snap.get("position_sec") or 0.0)
        sub_ahead_val = float(snap.get("buffered_ahead_sec") or 0.0)
        if str(snap.get("status") or "").lower() == "completed":
            sub_ahead_val = 999.0
        return pb_val, sub_ahead_val

    try:
        state = srv.vocal_separation_service.start_separation(
            raw_source,
            media_identity=media_identity or raw_source,
            backend=req.backend or srv.settings.vocal_separation_backend,
            start_sec=req.start_sec,
            duration_sec=req.duration_sec,
            initial_seek_sec=req.initial_seek_sec,
            run_async=True,
            source_resolver=source_resolver,
            speech_intervals=speech_intervals,
            preempt_other_active=True,
            live_status_fn=_live_status_fn,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"음원 분리 시작 실패: {exc}") from exc
    return {"ok": True, **state}


@router.get("/api/audio/separation/{stem_id}")
def get_vocal_separation_status(stem_id: str, playback_sec: Optional[float] = None) -> dict[str, Any]:
    """음원 분리 작업의 진행 상태 및 BGM/보컬 스템 URL을 조회합니다."""
    import server as srv

    if playback_sec is not None:
        report_fn = getattr(srv.vocal_separation_service, "report_playback_position", None)
        if callable(report_fn):
            report_fn(stem_id, playback_sec)
    info = srv.vocal_separation_service.get_status(stem_id)
    if info is None:
        raise HTTPException(status_code=404, detail="음원 분리 작업을 찾을 수 없습니다.")
    return info


@router.post("/api/audio/separation/{stem_id}/cancel")
def cancel_vocal_separation(stem_id: str) -> dict[str, Any]:
    """사용자가 보컬 제거를 끄거나 영상을 전환했을 때 진행 중인 음원 분리를 즉시 취소합니다."""
    import server as srv

    info = srv.vocal_separation_service.cancel_separation(stem_id)
    if info is None:
        return {"ok": True, "stem_id": stem_id, "status": "not_found"}
    return {"ok": True, **info}


@router.get("/api/audio/separation/{stem_id}/{kind}")
def stream_vocal_separation_stem(stem_id: str, kind: str) -> FileResponse:
    """분리 완료된 배경음(instrumental) 또는 보컬(vocals) 스템 오디오를 Range 스트리밍으로 제공합니다."""
    import server as srv

    stem_path = srv.vocal_separation_service.get_stem_path(stem_id, kind=kind)
    if stem_path is None or not stem_path.is_file():
        raise HTTPException(status_code=404, detail="분리된 오디오 스템이 아직 준비되지 않았습니다.")
    mime = _AUDIO_MIME_MAP.get(stem_path.suffix.lower(), "application/octet-stream")
    return FileResponse(
        path=str(stem_path),
        media_type=mime,
        filename=f"{stem_id}_{kind}{stem_path.suffix}",
        headers={"Cache-Control": "private, max-age=3600"},
    )
