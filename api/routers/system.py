"""시스템 상태·관리 재시작·정적 UI·디스크 캐시·OS 파일 대화상자 라우터."""

from __future__ import annotations

import asyncio
import hmac
import os
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from api.schemas import (
    AutoRoutingConfigUpdateRequest,
    CacheConfigUpdateRequest,
    ClearCacheRequest,
    DeleteSavedVideosRequest,
    SystemClipboardWriteRequest,
    YoutubeAuthConfigUpdateRequest,
)
from config import save_runtime_prefs
from config import APP_VERSION, ASR_PRESETS, BASE_DIR, LANGUAGE_MAP, RECOMMENDED_ASR_PRESET_BY_LANG, resolve_system_output_lang
from core.infra.asr.language_detector import build_auto_routing_summary
from core.infra.code_revision import collect_code_revision, summarize_code_revision
from core.runtime_env import get_gpu_status


router = APIRouter()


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


def _write_clipboard_text(text: str) -> bool:
    """로컬 시스템 클립보드에 텍스트를 기록해 원클릭 링크 복사 폴백을 제공합니다."""
    import tkinter as tk

    clean = str(text or "")
    if not clean:
        return False
    root = tk.Tk()
    root.withdraw()
    try:
        root.clipboard_clear()
        root.clipboard_append(clean)
        root.update()
        return True
    except Exception:
        return False
    finally:
        try:
            root.destroy()
        except Exception:
            pass


@router.get("/api/health")
def health_check() -> dict[str, Any]:
    """포트 충돌 방지 및 중복 실행 감지용 헬스체크 엔드포인트."""
    import server as srv

    boot_rev = getattr(srv, "BOOT_CODE_REVISION", {})
    return {
        "ok": True,
        "app": "snapplayer",
        "port": srv.ACTIVE_PORT,
        "pid": os.getpid(),
        "started_at": getattr(srv, "SERVER_STARTED_AT", ""),
        "ui_rev": boot_rev.get("ui_rev", ""),
        "server_rev": boot_rev.get("server_rev", ""),
    }


def _verify_admin_token(request: Request) -> None:
    expected_token = os.environ.get("SNAPPLAYER_RESTART_TOKEN") or os.environ.get("SUBSTREAM_RESTART_TOKEN", "")
    if not expected_token:
        raise HTTPException(status_code=404, detail="Admin control token is unavailable.")
    provided_token = request.headers.get("X-Substream-Restart-Token", "")
    if not hmac.compare_digest(provided_token, expected_token):
        raise HTTPException(status_code=403, detail="Invalid restart token.")


@router.post("/api/admin/restart", status_code=202)
def request_console_restart(request: Request) -> dict[str, Any]:
    """Request a graceful restart from the console that owns this server."""
    import server as srv

    _verify_admin_token(request)
    if srv.ACTIVE_UVICORN_SERVER is None:
        raise HTTPException(status_code=503, detail="Server is still starting.")
    srv._RESTART_REQUESTED.set()
    srv._notify_all_sse_shutdown()
    srv._schedule_restart_failsafe_exit(timeout_sec=6.0)
    srv.ACTIVE_UVICORN_SERVER.should_exit = True
    return {"ok": True, "restarting": True}


@router.post("/api/admin/shutdown", status_code=202)
def request_graceful_shutdown(request: Request, development: bool = False) -> dict[str, Any]:
    """데스크톱 앱 종료 시 단계별 안전 종료 시퀀스를 시작합니다."""
    import server as srv

    _verify_admin_token(request)
    if development and (srv._active_job_ids() or srv.player_manager.has_active_work()):
        return {"ok": True, "deferred": True}
    status = srv.start_graceful_shutdown()
    return {"ok": True, **status}


@router.get("/api/admin/shutdown/status")
def get_graceful_shutdown_status(request: Request) -> dict[str, Any]:
    """단계별 안전 종료 진행 스냅샷을 조회합니다."""
    import server as srv

    _verify_admin_token(request)
    return {"ok": True, **srv.get_shutdown_status()}


@router.get("/favicon.ico")
def favicon() -> Response:
    """브라우저 기본 favicon 요청 404 로그 방지."""
    return Response(status_code=204)


@router.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    import server as srv

    index_file = srv.UI_DIR / "index.html"
    if not index_file.exists():
        return HTMLResponse("<h1>SnapPlayer UI 파일을 찾을 수 없습니다.</h1>", status_code=404)
    return HTMLResponse(
        index_file.read_text(encoding="utf-8"),
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )


@router.get("/api/system/status")
def system_status() -> dict[str, Any]:
    import server as srv

    settings = srv.settings
    gpu = get_gpu_status()
    sample_file = BASE_DIR / "data" / "samples" / "test_200GANA_3min.mp4"
    boot_rev = getattr(srv, "BOOT_CODE_REVISION", {})
    disk_rev = summarize_code_revision(collect_code_revision(BASE_DIR))
    return {
        "app_version": APP_VERSION,
        "runtime": {
            "pid": os.getpid(),
            "started_at": getattr(srv, "SERVER_STARTED_AT", ""),
            "ui_rev": boot_rev.get("ui_rev", ""),
            "disk_ui_rev": disk_rev["ui_rev"],
            "server_rev": boot_rev.get("server_rev", ""),
            "disk_server_rev": disk_rev["server_rev"],
            "launcher_rev": boot_rev.get("launcher_rev", ""),
            "disk_launcher_rev": disk_rev["launcher_rev"],
            "ui_reload_needed": bool(boot_rev) and disk_rev["ui_rev"] != boot_rev.get("ui_rev", ""),
            "server_restart_needed": bool(boot_rev) and disk_rev["server_rev"] != boot_rev.get("server_rev", ""),
            "launcher_restart_needed": bool(boot_rev) and disk_rev["launcher_rev"] != boot_rev.get("launcher_rev", ""),
        },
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
        "whisperjav_cli_available": srv.asr_probe_registry.is_whisperjav_cli_available(),
        "sample_video_path": str(sample_file) if sample_file.is_file() else "",
        "presets": ASR_PRESETS,
        "recommended_preset_by_lang": RECOMMENDED_ASR_PRESET_BY_LANG,
        "languages": LANGUAGE_MAP,
        "auto_routing": build_auto_routing_summary(settings),
        "translation_resources": srv.shared_translator_registry.scheduler.snapshot(),
        "gpu_idle_reclaimer": srv.gpu_idle_reclaimer.snapshot(),
        "defaults": {
            "asr_backend": settings.default_asr_backend,
            "asr_preset": settings.default_asr_preset,
            "auto_smart_ja_preset": settings.auto_smart_ja_preset,
            "source_lang": settings.default_source_lang,
            "target_lang": settings.default_target_lang,
            "system_target_lang": resolve_system_output_lang(),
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


@router.get("/api/system/cache")
def get_system_cache_stats() -> dict[str, Any]:
    """저장된 작업 상태·번역 캐시·선행 스트림/미디어 버퍼 점유 현황을 반환합니다."""
    import server as srv

    return srv.storage_cache_service.get_stats()


@router.get("/api/system/saved-videos")
def list_saved_videos(limit: int = Query(200, ge=1, le=500)) -> dict[str, Any]:
    """저장된 영상 목록과 현재 디스크 캐시·저장된 챕터 통계를 함께 반환합니다."""
    import server as srv

    items = srv.player_manager.list_saved_videos(limit=limit)
    variants_map = srv.chapter_repo.list_media_variants_map(
        [str(it.get("video_path") or "") for it in items]
    )
    for item in items:
        item["chapter_variants"] = variants_map.get(str(item.get("video_path") or ""), [])
    return {
        "ok": True,
        "items": items,
        "stats": srv.storage_cache_service.get_stats(),
    }


@router.post("/api/system/saved-videos/delete")
def delete_saved_videos(req: DeleteSavedVideosRequest) -> dict[str, Any]:
    """선택한 영상들의 저장된 자막·진행 작업 상태·챕터 캐시를 개별 또는 일괄 삭제합니다."""
    import server as srv

    deleted_count = 0
    deleted_paths: list[str] = []
    failed_files: list[str] = []
    seen: set[str] = set()
    for raw_path in req.paths:
        clean = str(raw_path or "").strip()
        low = clean.lower()
        if not clean or low in seen:
            continue
        seen.add(low)
        removed = int(
            srv.player_manager.delete_saved_session(
                video_path=clean,
                failed_paths=failed_files,
            )
            or 0
        )
        removed_ch = int(srv.chapter_repo.delete(clean) or 0)
        deleted_count += removed
        if removed > 0 or removed_ch > 0:
            deleted_paths.append(clean)
    items = srv.player_manager.list_saved_videos(limit=200)
    variants_map = srv.chapter_repo.list_media_variants_map(
        [str(it.get("video_path") or "") for it in items]
    )
    for item in items:
        item["chapter_variants"] = variants_map.get(str(item.get("video_path") or ""), [])
    return {
        "ok": len(failed_files) == 0,
        "deleted_count": deleted_count,
        "deleted_paths": deleted_paths,
        "failed_files": failed_files,
        "items": items,
        "stats": srv.storage_cache_service.get_stats(),
    }


@router.post("/api/system/cache/clear")
def clear_system_cache(req: ClearCacheRequest) -> dict[str, Any]:
    """요청한 범위(`state` / `buffer` / `translation` / `all`)의 상태와 버퍼를 초기화합니다."""
    import server as srv

    try:
        return srv.storage_cache_service.clear(
            req.scope,
            include_downloaded_media=req.include_downloaded_media,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/system/cache/config")
def update_system_cache_config(req: CacheConfigUpdateRequest) -> dict[str, Any]:
    """유튜브 디스크 캐시 자동 상한(MB, 0=무제한)을 수정하고 초과 캐시를 즉시 정리합니다."""
    import server as srv

    try:
        return srv.storage_cache_service.update_youtube_cache_limit(req.youtube_cache_max_mb)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


_SUPPORTED_COOKIE_BROWSERS = ("firefox", "chrome", "edge", "brave", "whale", "opera")


def _build_youtube_auth_snapshot(settings: Any) -> dict[str, Any]:
    raw_path = getattr(settings, "youtube_cookies_path", Path("data/youtube_cookies.txt"))
    resolved = settings.resolve_path(raw_path)
    has_file = resolved.is_file() and resolved.stat().st_size > 0
    return {
        "ok": True,
        "mode": getattr(settings, "youtube_cookie_mode", "auto"),
        "browser": getattr(settings, "youtube_cookie_browser", "firefox"),
        "cookies_path": str(resolved),
        "has_cookies_file": has_file,
        "cookies_file_bytes": resolved.stat().st_size if has_file else 0,
        "supported_browsers": list(_SUPPORTED_COOKIE_BROWSERS),
    }


@router.get("/api/system/youtube-auth")
def get_youtube_auth_config() -> dict[str, Any]:
    """현재 유튜브 연령 제한(19금)·로그인 쿠키 설정 상태를 조회합니다(쿠키 원문 미노출)."""
    import server as srv

    return _build_youtube_auth_snapshot(srv.settings)


@router.post("/api/system/youtube-auth")
def update_youtube_auth_config(req: YoutubeAuthConfigUpdateRequest) -> dict[str, Any]:
    """유튜브 로그인 쿠키 방식/브라우저/cookies.txt를 저장하고 해석기 캐시를 갱신합니다."""
    import server as srv

    browser = (req.browser or "firefox").strip().lower()
    if browser not in _SUPPORTED_COOKIE_BROWSERS:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 브라우저입니다: {browser}")

    raw_path = (req.cookies_path or "").strip()
    target_path = (
        Path(raw_path).expanduser()
        if raw_path
        else getattr(srv.settings, "youtube_cookies_path", Path("data/youtube_cookies.txt"))
    )
    resolved_path = srv.settings.resolve_path(target_path)

    if req.clear_cookies_file:
        resolved_path.unlink(missing_ok=True)
    elif req.cookies_content is not None and req.cookies_content.strip():
        content = req.cookies_content.strip()
        if ".youtube.com" not in content and "google.com" not in content and "# Netscape HTTP Cookie File" not in content:
            raise HTTPException(
                status_code=400,
                detail="유효한 Netscape cookies.txt 형식이 아닙니다. 유튜브 도메인 쿠키가 포함되어야 합니다.",
            )
        resolved_path.parent.mkdir(parents=True, exist_ok=True)
        resolved_path.write_text(content + "\n", encoding="utf-8")

    srv.settings.youtube_cookie_mode = req.mode
    srv.settings.youtube_cookie_browser = browser
    srv.settings.youtube_cookies_path = resolved_path
    save_runtime_prefs(
        srv.settings,
        {
            "youtube_cookie_mode": req.mode,
            "youtube_cookie_browser": browser,
            "youtube_cookies_path": str(resolved_path),
        },
    )
    srv.youtube_resolver.clear_memory_cache()
    return _build_youtube_auth_snapshot(srv.settings)


@router.post("/api/system/auto-routing")
def update_auto_routing_config(req: AutoRoutingConfigUpdateRequest) -> dict[str, Any]:
    """자동 스마트 언어 감지 시 일본어 우선 ASR 프리셋을 영구 저장합니다."""
    import server as srv

    srv.settings.auto_smart_ja_preset = req.ja_preset
    save_runtime_prefs(srv.settings, {"auto_smart_ja_preset": req.ja_preset})
    return {"ok": True, "auto_routing": build_auto_routing_summary(srv.settings)}


@router.get("/api/system/clipboard")
async def read_system_clipboard() -> dict[str, Any]:
    """로컬 시스템 클립보드의 텍스트를 읽어 원클릭 URL 붙여넣기 폴백을 제공합니다."""
    import server as srv

    text = await asyncio.to_thread(srv._read_clipboard_text)
    return {"ok": True, "text": text.strip()}


@router.post("/api/system/clipboard")
async def write_system_clipboard(req: SystemClipboardWriteRequest) -> dict[str, Any]:
    """로컬 시스템 클립보드에 텍스트를 기록해 원클릭 링크 복사 폴백을 제공합니다."""
    import server as srv

    ok = await asyncio.to_thread(srv._write_clipboard_text, req.text)
    return {"ok": bool(ok)}


@router.post("/api/system/browse-video")
async def browse_video() -> dict[str, Any]:
    """Windows 기본 파일 탐색기 대화상자를 열어 대용량 로컬 영상 경로를 선택합니다."""
    import server as srv

    paths = await asyncio.to_thread(srv._pick_videos_via_dialog, multiple=False)
    if not paths:
        return {"cancelled": True, "path": ""}
    return {"cancelled": False, "path": paths[0]}


@router.post("/api/system/browse-videos")
async def browse_videos() -> dict[str, Any]:
    """Windows 탐색기에서 여러 영상 파일을 한 번에 선택합니다."""
    import server as srv

    paths = await asyncio.to_thread(srv._pick_videos_via_dialog, multiple=True)
    if not paths:
        return {"cancelled": True, "paths": []}
    return {"cancelled": False, "paths": paths}


@router.post("/api/system/browse-folder")
async def browse_folder() -> dict[str, Any]:
    """Windows 탐색기에서 일괄 처리할 로컬 폴더를 선택합니다."""
    import server as srv

    selected = await asyncio.to_thread(srv._pick_folder_via_dialog)
    if not selected:
        return {"cancelled": True, "path": ""}
    return {"cancelled": False, "path": selected}
