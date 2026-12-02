"""로컬 미디어 해석·업로드·미리보기, 유튜브 스트림/HLS 프록시, 챕터 번역 및 하드섭 OCR 라우터."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import httpx
from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response

from api.schemas import (
    ChapterTranslateRequest,
    HardsubOcrRequest,
    MediaTitleTranslateRequest,
    ResolveLocalMediaRequest,
    VisualContextExtractRequest,
)
from config import BASE_DIR
from core.domain.models import PipelineOptions
from core.infra.file_identity import find_identical_file, resolve_local_media_batch
from core.infra.media.metadata_context import build_media_context_and_hotwords
from core.infra.media.youtube_resolver import (
    YouTubeResolveError,
    extract_youtube_video_id,
    is_youtube_url,
    sanitize_media_title,
)
from core.infra.repository.chapter_repo import (
    canonical_chapter_media_key,
    normalize_chapter_lang,
)
from core.infra.translation.chapter_heading import (
    normalize_chapter_heading,
    translate_chapter_headings_with_llm,
    translate_media_title_with_llm,
)
from core.infra.translation.prompt_utils import sanitize_translated_subtitle_text
from core.infra.translation.terminology_ko import correct_korean_translation_calques
from core.logger import get_logger
from core.service.translation_helper import translation_cache_identity, translation_storage_key


logger = get_logger("substream.server")
router = APIRouter()
_clipboard_prepare_slot = threading.Lock()
_youtube_search_slots = threading.BoundedSemaphore(2)

_PREVIEW_ALLOWED_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".ts", ".m4v", ".webm", ".flv",
    ".mpeg", ".mpg", ".m2ts", ".m4a", ".mp3", ".wav", ".ogg", ".aac", ".flac", ".opus",
}

_CHAPTER_KEEP_ACRONYMS = frozenset(
    {"AI", "3D", "4K", "8K", "HD", "FHD", "UHD", "HDR", "RAW", "FPS", "ISO", "LED", "CPU", "GPU", "USB", "SNS", "UI", "UX"}
)


def _validate_preview_media_path(path: str) -> Path:
    media_path = Path(path).resolve()
    if not media_path.is_file():
        raise HTTPException(status_code=404, detail="미디어 파일을 찾을 수 없습니다.")
    if media_path.suffix.lower() not in _PREVIEW_ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail="지원되는 영상·오디오 파일만 미리 볼 수 있습니다.")
    return media_path


_MAX_RECENT_THUMBNAIL_BYTES = 256 * 1024
_MAX_RECENT_PREVIEW_BYTES = 1536 * 1024


def _fetch_recent_youtube_thumbnail(video_id: str, *, preview: bool = False) -> Optional[bytes]:
    filenames = ("maxresdefault", "sddefault", "hqdefault") if preview else ("mqdefault",)
    max_bytes = _MAX_RECENT_PREVIEW_BYTES if preview else _MAX_RECENT_THUMBNAIL_BYTES
    try:
        with httpx.Client(timeout=3.0, follow_redirects=False) as client:
            for filename in filenames:
                url = f"https://i.ytimg.com/vi/{video_id}/{filename}.jpg"
                with client.stream("GET", url) as upstream:
                    if upstream.status_code != 200 or upstream.headers.get("content-type", "").split(";")[0] != "image/jpeg":
                        continue
                    image = bytearray()
                    for chunk in upstream.iter_bytes():
                        image.extend(chunk)
                        if len(image) > max_bytes:
                            break
                    if len(image) <= max_bytes and image.startswith(b"\xff\xd8"):
                        return bytes(image)
    except httpx.HTTPError:
        return None
    return None


def _capture_recent_local_thumbnail(path: Path, ffmpeg_bin: str, *, preview: bool = False) -> Optional[bytes]:
    video_filter = (
        "scale='min(1280,iw)':'min(720,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1"
        if preview else
        "scale=256:144:force_original_aspect_ratio=decrease,pad=256:144:(ow-iw)/2:(oh-ih)/2,setsar=1"
    )
    max_bytes = _MAX_RECENT_PREVIEW_BYTES if preview else _MAX_RECENT_THUMBNAIL_BYTES
    for timestamp in ("2", "0"):
        try:
            frame = subprocess.run(
                [
                    ffmpeg_bin, "-nostdin", "-v", "error", "-ss", timestamp,
                    "-protocol_whitelist", "file", "-i", str(path),
                    "-map", "0:V:0", "-frames:v", "1",
                    "-vf", video_filter, "-threads", "1", "-c:v", "mjpeg", "-q:v", "3",
                    "-pix_fmt", "yuvj420p", "-f", "image2pipe", "pipe:1",
                ],
                capture_output=True, timeout=5, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if not frame.returncode and frame.stdout.startswith(b"\xff\xd8") and len(frame.stdout) <= max_bytes:
            return frame.stdout
    return None


@router.get("/api/media/recent-thumbnail")
def recent_media_thumbnail(
    path: str = Query(min_length=1, max_length=4096),
    prepare: bool = False,
    uploader: str = Query(default="", max_length=200),
    preview: bool = False,
) -> Response:
    """Serve a saved thumbnail and prepare it in the background of the video UI when requested."""
    import server as srv

    path = path.strip()
    build = None
    video_id = extract_youtube_video_id(path)
    if video_id:
        if prepare:
            build = lambda: _fetch_recent_youtube_thumbnail(video_id, preview=preview)
    elif prepare and path and not path.lower().startswith(("http://", "https://")):
        def build() -> Optional[bytes]:
            try:
                media_path = _validate_preview_media_path(path)
            except (HTTPException, OSError, ValueError):
                return None
            return _capture_recent_local_thumbnail(media_path, srv.settings.ffmpeg_bin, preview=preview)

    image = srv.player_manager.get_recent_thumbnail(
        path, build, uploader.strip() if video_id else "", preview=preview,
    ) if path else None
    return Response(
        image, status_code=200 if image else 404, media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )


@dataclass
class _ResolvedMediaInput:
    """로컬 파일 또는 유튜브 URL 해석 결과 공통 모델."""

    video_path: Path
    source_url: Optional[str] = None
    media_key: Optional[str] = None
    media_title: Optional[str] = None
    media_context: Optional[str] = None
    media_duration_sec: float = 0.0
    audio_source_url: Optional[str] = None
    video_id: Optional[str] = None
    is_live: bool = False
    asr_hotwords: str = ""
    media_language_hint: str = ""
    info_json_path: Optional[Path] = None


def _resolve_media_input(raw_path: str) -> _ResolvedMediaInput:
    import server as srv

    settings = srv.settings
    yt = srv.youtube_resolver
    raw = str(raw_path or "").strip().strip('"')
    if is_youtube_url(raw):
        try:
            info = yt.resolve(raw)
        except YouTubeResolveError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        yt.start_audio_prefetch(info)
        safe_stem = sanitize_media_title(info.title, fallback=f"youtube_{info.video_id}")
        local_audio = getattr(info, "local_audio_path", None)
        resolved_audio_src = (
            str(local_audio)
            if (local_audio and Path(local_audio).exists())
            else (info.audio_url or info.playback_url)
        )
        media_ctx, media_hotwords = build_media_context_and_hotwords(
            title=info.title,
            description=str(getattr(info, "description", "") or ""),
            tags=list(getattr(info, "tags", ()) or ()),
            chapters=list(getattr(info, "chapters", ()) or ()),
        )
        if info.local_fallback_path and not info.playback_url:
            audio_src = resolved_audio_src if resolved_audio_src != str(info.local_fallback_path) else None
            return _ResolvedMediaInput(
                video_path=info.local_fallback_path,
                source_url=info.webpage_url,
                media_key=f"youtube:{info.video_id}",
                media_title=info.title,
                media_context=media_ctx or None,
                media_duration_sec=info.duration_sec,
                audio_source_url=audio_src,
                video_id=info.video_id,
                is_live=info.is_live,
                asr_hotwords=media_hotwords,
                media_language_hint=str(getattr(info, "language", "") or "").strip(),
                info_json_path=getattr(info, "info_json_path", None),
            )

        virtual_path = settings.resolve_path(settings.output_dir) / f"{safe_stem}.mp4"
        return _ResolvedMediaInput(
            video_path=virtual_path,
            source_url=info.webpage_url,
            media_key=f"youtube:{info.video_id}",
            media_title=info.title,
            media_context=media_ctx or None,
            media_duration_sec=info.duration_sec,
            audio_source_url=resolved_audio_src,
            video_id=info.video_id,
            is_live=info.is_live,
            asr_hotwords=media_hotwords,
            media_language_hint=str(getattr(info, "language", "") or "").strip(),
            info_json_path=getattr(info, "info_json_path", None),
        )

    video_path = Path(raw).resolve()
    if not video_path.is_file():
        raise HTTPException(status_code=400, detail=f"영상 파일을 찾을 수 없습니다: {video_path}")
    local_ctx, local_hotwords = build_media_context_and_hotwords(filename=video_path.stem)
    return _ResolvedMediaInput(
        video_path=video_path,
        media_context=local_ctx or None,
        asr_hotwords=local_hotwords,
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
    import server as srv

    vid = getattr(info, "video_id", "") or url_for_refresh
    cache_key = f"{vid}:{cache_tag}"
    return await srv.stream_proxy.proxy_media(
        request,
        cache_key=cache_key,
        info=info,
        select_url=select_url,
        select_headers=select_headers,
        refresh_info=lambda: srv.youtube_resolver.resolve(url_for_refresh, force_refresh=True),
        fallback_media_type=fallback_media_type,
        local_fallback=(lambda: local_fallback(url_for_refresh)) if local_fallback is not None else None,
    )


@router.post("/api/media/resolve-local")
async def resolve_local_media(req: ResolveLocalMediaRequest) -> dict[str, Any]:
    """드래그&드롭 파일의 앞·중간·끝 샘플 SHA-256으로 로컬 원본 경로를 복사 없이 즉시 찾아냅니다."""
    import server as srv

    if not req.items:
        return {"results": []}
    payload_items = [item.model_dump() for item in req.items]
    hints = list(req.hint_paths)
    try:
        for item in srv.player_manager.list_recent_sessions(limit=24):
            vp = item.get("video_path") if isinstance(item, dict) else getattr(item, "video_path", "")
            if vp:
                hints.append(str(vp))
    except Exception:
        pass

    resolved_paths = await asyncio.to_thread(
        resolve_local_media_batch,
        payload_items,
        hint_paths=hints,
        workspace_dir=BASE_DIR,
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


@router.post("/api/media/upload")
async def upload_video(file: UploadFile = File(...)) -> dict[str, Any]:
    """드래그&드롭 업로드된 영상을 저장하되, downloads 등 로컬 폴더에 동일 원본이 있으면 원본 경로를 그대로 반환합니다."""
    import server as srv

    settings = srv.settings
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
        workspace_downloads = BASE_DIR.parent.parent / "downloads"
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


@router.get("/api/media/preview")
def preview_media(
    path: str = Query(...),
    force_h264: bool = Query(default=False),
) -> FileResponse:
    """HTML5 미리보기 플레이어를 위한 로컬 미디어 파일 서빙(미지원 코덱 자동 호환 변환 포함)."""
    import server as srv

    media_path = _validate_preview_media_path(path)
    resolved_path, mode = srv.preview_service.resolve_preview_file(media_path, force_h264=force_h264)
    return FileResponse(
        path=str(resolved_path),
        media_type="video/mp4" if mode != "direct" else None,
        headers={"X-Substream-Preview-Mode": mode},
    )


@router.post("/api/media/preview/prepare")
def prepare_preview_media(
    path: str = Query(...),
    force_h264: bool = Query(default=False),
) -> dict[str, Any]:
    """대용량 미지원 코덱 영상의 호환 MP4 사전 변환을 백그라운드로 시작합니다."""
    import server as srv

    media_path = _validate_preview_media_path(path)
    return srv.preview_service.start_prepare(media_path, force_h264=force_h264)


@router.get("/api/media/preview/status")
def preview_media_status(
    path: str = Query(...),
    force_h264: bool = Query(default=False),
) -> dict[str, Any]:
    """백그라운드 미리보기 호환 변환 진행 상태를 조회합니다."""
    import server as srv

    media_path = _validate_preview_media_path(path)
    return srv.preview_service.get_prepare_status(media_path, force_h264=force_h264)


_METADATA_PREVIEW_CACHE: dict[str, tuple[float, dict[str, str]]] = {}
_METADATA_PREVIEW_TTL_SEC = 600.0
_OEMBED_HTTP_CLIENT: Optional[httpx.AsyncClient] = None


def _get_oembed_http_client() -> httpx.AsyncClient:
    global _OEMBED_HTTP_CLIENT
    if _OEMBED_HTTP_CLIENT is None or _OEMBED_HTTP_CLIENT.is_closed:
        _OEMBED_HTTP_CLIENT = httpx.AsyncClient(
            timeout=httpx.Timeout(2.0, connect=1.0),
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0"},
        )
    return _OEMBED_HTTP_CLIENT


@router.get("/api/media/youtube/metadata-preview")
async def youtube_metadata_preview(
    video_id: str = Query(pattern=r"^[A-Za-z0-9_-]{11}$"),
) -> dict[str, str]:
    """Fetch public preview metadata quickly with keep-alive pooling and short TTL cache."""
    now = time.monotonic()
    cached = _METADATA_PREVIEW_CACHE.get(video_id)
    if cached is not None and (now - cached[0]) < _METADATA_PREVIEW_TTL_SEC:
        return dict(cached[1])
    try:
        client = _get_oembed_http_client()
        response = await client.get(
            "https://www.youtube.com/oembed",
            params={"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"},
        )
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="영상 미리보기 정보를 불러오지 못했습니다.") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="영상 미리보기 정보를 불러오지 못했습니다.")
    result = {"title": str(data.get("title") or ""), "channel": str(data.get("author_name") or "")}
    if len(_METADATA_PREVIEW_CACHE) >= 128:
        _METADATA_PREVIEW_CACHE.pop(next(iter(_METADATA_PREVIEW_CACHE)))
    _METADATA_PREVIEW_CACHE[video_id] = (now, result)
    return dict(result)


@router.post("/api/media/youtube/clipboard-prepare")
def prepare_clipboard_video(video_id: str = Query(pattern=r"^[A-Za-z0-9_-]{11}$")) -> dict[str, str]:
    """Warm the shared playback resolver without downloading media or starting a session."""
    import server as srv

    if not _clipboard_prepare_slot.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="다른 링크 준비가 진행 중입니다.")
    try:
        info = srv.youtube_resolver.resolve(
            f"https://www.youtube.com/watch?v={video_id}", allow_download_fallback=False,
        )
        return {"title": info.title, "channel": info.uploader}
    except YouTubeResolveError as exc:
        raise HTTPException(status_code=502, detail="재생 경로를 미리 준비하지 못했습니다.") from exc
    finally:
        _clipboard_prepare_slot.release()


@lru_cache(maxsize=128)
def _channel_feed_dates(channel_id: str, _time_slot: int) -> dict[str, str]:
    """Use the channel's recent upload feed for exact timestamps when available."""
    try:
        response = httpx.get(
            "https://www.youtube.com/feeds/videos.xml",
            params={"channel_id": channel_id}, timeout=4.0,
        )
        response.raise_for_status()
        root = ET.fromstring(response.content)
    except (httpx.HTTPError, ET.ParseError):
        return {}
    ns = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    return {
        video_id: published
        for entry in root.findall("atom:entry", ns)
        if (video_id := entry.findtext("yt:videoId", namespaces=ns))
        and (published := entry.findtext("atom:published", namespaces=ns))
    }


@router.get("/api/media/youtube/channel-uploads")
def youtube_channel_uploads(
    channel: str = Query(min_length=2, max_length=150),
    tab: str = Query(default="videos", pattern=r"^(videos|shorts)$"),
) -> dict[str, Any]:
    """Read a bounded public channel listing without resolving individual videos."""
    import server as srv

    if not re.fullmatch(r"(?:channel/UC[A-Za-z0-9_-]{22}|@[\w.-]{1,100}|(?:user|c)/[\w.-]{1,100})", channel):
        raise HTTPException(status_code=400, detail="유효한 YouTube 채널 주소가 필요합니다.")
    url = f"https://www.youtube.com/{quote(channel, safe='/@')}/{tab}"
    try:
        result = subprocess.run(
            [srv.youtube_resolver.resolve_yt_dlp_bin(), "--ignore-config", "--flat-playlist",
             "--extractor-args", "youtubetab:approximate_date",
             "--playlist-end", "12", "--dump-single-json", "--no-warnings", "--", url],
            capture_output=True, encoding="utf-8", errors="replace", timeout=35, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(result.stdout)
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            raise ValueError("Invalid channel listing")
    except (YouTubeResolveError, OSError, subprocess.SubprocessError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="채널 목록을 가져오지 못했습니다.") from exc
    channel_id = str(data.get("channel_id") or (channel.removeprefix("channel/") if channel.startswith("channel/") else ""))
    published = (
        _channel_feed_dates(channel_id, int(time.time() // 600))
        if re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel_id) and data["entries"] else {}
    )
    entries = []
    for entry in data["entries"]:
        if not isinstance(entry, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", str(entry.get("id") or "")):
            continue
        item = {key: entry.get(key) for key in ("id", "title", "duration", "view_count", "timestamp", "upload_date")}
        item["published_at"] = published.get(entry["id"])
        entries.append(item)
    return {"entries": entries}


@router.get("/api/media/youtube/search")
def search_youtube_videos(
    q: str = Query(min_length=1, max_length=150),
    page: int = Query(default=1, ge=1, le=3),
) -> dict[str, Any]:
    """Return one bounded page of public results without fetching individual videos."""
    import server as srv

    query = q.strip()
    if not query:
        raise HTTPException(status_code=400, detail="검색어를 입력하세요.")
    if not _youtube_search_slots.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="다른 검색을 처리 중입니다. 잠시 후 다시 시도하세요.")
    start, end = (page - 1) * 20 + 1, page * 20
    try:
        result = subprocess.run(
            [srv.youtube_resolver.resolve_yt_dlp_bin(), "--ignore-config", "--flat-playlist",
             "--extractor-args", "youtubetab:approximate_date",
             "--socket-timeout", "8", "--retries", "1", "--extractor-retries", "1",
             "--playlist-start", str(start), "--playlist-end", str(end),
             "--dump-single-json", "--no-warnings", "--", f"ytsearch{end}:{query}"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=35, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(result.stdout)
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            raise ValueError("Invalid search results")
    except (YouTubeResolveError, OSError, subprocess.SubprocessError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="YouTube 검색 결과를 가져오지 못했습니다.") from exc
    finally:
        _youtube_search_slots.release()
    entries = [
        {key: entry.get(key) for key in ("id", "title", "channel", "uploader", "duration", "view_count", "timestamp", "upload_date")}
        for entry in data["entries"][:20]
        if isinstance(entry, dict) and re.fullmatch(r"[A-Za-z0-9_-]{11}", str(entry.get("id") or ""))
    ]
    return {"entries": entries, "has_more": page < 3 and len(data["entries"]) >= 20}


@router.get("/api/media/youtube/resolve")
def resolve_youtube_media(
    url: str = Query(...),
    quality: str = Query(default="auto"),
) -> dict[str, Any]:
    """유튜브 영상 URL에서 제목/길이/가용 화질 목록 및 실시간 프록시 재생 URL을 조회합니다."""
    import server as srv

    if not is_youtube_url(url):
        raise HTTPException(status_code=400, detail="유효한 유튜브 영상 URL을 입력하세요.")
    try:
        info = srv.youtube_resolver.resolve(url)
    except YouTubeResolveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    srv.youtube_resolver.start_audio_prefetch(info)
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
    saved_state_meta: dict[str, Any] = {
        "has_saved": False,
        "state_key": "",
        "segment_count": 0,
        "playback_sec": 0.0,
        "has_user_edits": False,
        "subtitle_source_label": "",
        "subtitle_source_kind": "",
    }
    try:
        state_repo = getattr(getattr(srv, "player_manager", None), "_state_repo", None)
        load_latest = getattr(state_repo, "load_latest_by_video", None)
        if callable(load_latest):
            saved_latest = load_latest(info.webpage_url)
            if saved_latest is None and url != info.webpage_url:
                saved_latest = load_latest(url)
            if saved_latest is not None and getattr(saved_latest, "segments", None):
                saved_state_meta = {
                    "has_saved": True,
                    "state_key": str(getattr(saved_latest, "state_key", "") or ""),
                    "segment_count": len(saved_latest.segments),
                    "playback_sec": round(float(getattr(saved_latest, "playback_sec", 0.0) or 0.0), 1),
                    "has_user_edits": bool(getattr(saved_latest, "has_user_edits", False)),
                    "subtitle_source_label": str(getattr(saved_latest, "subtitle_source_label", "") or ""),
                    "subtitle_source_kind": str(getattr(saved_latest, "subtitle_source_kind", "") or ""),
                }
    except Exception:
        pass

    return {
        "video_id": info.video_id,
        "webpage_url": info.webpage_url,
        "title": info.title,
        "duration_sec": info.duration_sec,
        "thumbnail": info.thumbnail,
        "uploader": info.uploader,
        "channel_url": getattr(info, "channel_url", ""),
        "channel_avatar": str(getattr(info, "channel_avatar", "") or ""),
        "upload_date": str(getattr(info, "upload_date", "") or ""),
        "view_count": int(getattr(info, "view_count", 0) or 0),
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
        "original_language": str(getattr(info, "language", "") or ""),
        "dubbed_audio_tracks": (
            info.public_dubbed_audio_tracks()
            if callable(getattr(info, "public_dubbed_audio_tracks", None))
            else []
        ),
        "subtitle_info": srv.youtube_resolver.inspect_subtitle_tracks(info),
        "saved_state": saved_state_meta,
    }


@router.get("/api/media/youtube/channel-avatar")
async def resolve_youtube_channel_avatar(
    channel_url: str = Query(default=""),
    video_id: str = Query(default=""),
    url: str = Query(default=""),
) -> dict[str, Any]:
    """유튜버 채널 프로필 아바타 URL을 비동기로 조회·캐시합니다."""
    import server as srv

    resolved_vid = str(video_id or "").strip() or (extract_youtube_video_id(url) or "")
    resolved_ch = str(channel_url or "").strip()
    if not resolved_ch and not resolved_vid:
        raise HTTPException(status_code=400, detail="유효한 유튜브 채널 URL 또는 영상 ID가 필요합니다.")

    cached = srv.youtube_resolver.get_cached_channel_avatar(
        channel_url=resolved_ch,
        video_id=resolved_vid,
    )
    if cached:
        return {"channel_avatar": cached, "cached": True}

    avatar = await asyncio.to_thread(
        srv.youtube_resolver.resolve_channel_avatar,
        channel_url=resolved_ch,
        video_id=resolved_vid,
    )
    return {"channel_avatar": avatar, "cached": False}


def _resolve_instruct_translator_no_swap(
    srv: Any,
    options: PipelineOptions,
    *,
    source_lang: str,
    target_lang: str,
) -> Any:
    """활성 모델 스왑 없이 동거 사이드카·지시형 LLM을 조회합니다."""
    summary_svc = getattr(srv, "summary_service", None)
    if summary_svc is None or not callable(getattr(summary_svc, "_resolve_summary_translator", None)):
        return None
    try:
        instruct_tr, _lbl, _fb = summary_svc._resolve_summary_translator(
            translator_backend=options.translator_backend,
            translator_model=options.translator_model,
            llm_base_url=options.llm_base_url,
            llm_api_key=options.llm_api_key,
            source_lang=source_lang,
            target_lang=target_lang,
            allow_model_swap=False,
        )
        return instruct_tr
    except Exception:
        return None


def _title_needs_translation(title: str, target_lang: str) -> bool:
    """영상 제목이 출력 언어와 다른 문자권이면 번역 대상으로 판별합니다."""
    clean = str(title or "").strip()
    if not clean:
        return False
    tgt_base = normalize_chapter_lang(target_lang or "ko", default="ko")
    if tgt_base == "ko":
        return not re.search(r"[가-힣]", clean) and bool(re.search(r"[A-Za-z\u3040-\u30ff\u4e00-\u9fff]{2,}", clean))
    if tgt_base == "ja":
        return not re.search(r"[\u3040-\u30ff]", clean) and bool(re.search(r"[A-Za-z가-힣]{2,}", clean))
    if tgt_base == "zh":
        return not re.search(r"[\u4e00-\u9fff]", clean) and bool(re.search(r"[A-Za-z가-힣\u3040-\u30ff]{2,}", clean))
    return bool(re.search(r"[가-힣\u3040-\u30ff\u4e00-\u9fff]", clean))


@router.post("/api/youtube/chapters/translate")
async def translate_youtube_chapters(req: ChapterTranslateRequest) -> dict[str, Any]:
    """유튜브 영상 챕터 제목 목록을 현재 번역 엔진 및 영구 챕터 저장소를 이용해 대상 언어로 번역합니다."""
    import server as srv

    raw_titles = [str(t or "").strip() for t in (req.titles or [])]
    if not raw_titles:
        return {"ok": True, "translated_titles": [], "translated_count": 0, "cache_hits": 0, "saved_hit": False, "variants": []}

    target_lang = normalize_chapter_lang(req.target_lang or "ko", default="ko")
    media_id = str(req.media_identity or "").strip()
    video_id = str(req.video_id or "").strip()
    media_key = canonical_chapter_media_key(media_id, video_id=video_id)
    origin_sig = "heading-v2:" + hashlib.sha256("\n".join(raw_titles).encode("utf-8")).hexdigest()[:16]
    chapter_repo = getattr(srv, "chapter_repo", None)

    if not req.force_refresh and media_key and chapter_repo is not None:
        saved_track = chapter_repo.get(media_id, source_kind="official", lang=target_lang, video_id=video_id)
        if (
            saved_track is not None
            and len(saved_track.get("chapters") or []) == len(raw_titles)
            and (not saved_track.get("origin_sig") or saved_track.get("origin_sig") == origin_sig)
        ):
            saved_titles: list[str] = []
            repaired_saved = False
            chap_ctx_all = " ".join(t for t in raw_titles if t)
            for ch, orig in zip(saved_track["chapters"], raw_titles):
                cur_t = str(ch.get("translated_title") or ch.get("title") or orig).strip() or orig
                fixed_t = correct_korean_translation_calques(
                    orig,
                    cur_t,
                    source_lang=req.source_lang or "en",
                    target_lang=target_lang,
                    batch_source_context=chap_ctx_all,
                )
                fixed_t = normalize_chapter_heading(fixed_t, target_lang) or fixed_t
                if fixed_t and fixed_t != cur_t:
                    repaired_saved = True
                    if isinstance(ch, dict):
                        ch["translated_title"] = fixed_t if fixed_t != orig else ""
                    saved_titles.append(fixed_t)
                else:
                    saved_titles.append(cur_t)
            if repaired_saved and media_key and chapter_repo is not None:
                chapter_repo.put(
                    media_id,
                    source_kind="official",
                    lang=target_lang,
                    chapters=saved_track["chapters"],
                    media_title=req.media_title,
                    model_name=str(saved_track.get("model_name") or req.translator_model or req.translator_backend or ""),
                    origin_sig=origin_sig,
                    video_id=video_id,
                )
            return {
                "ok": True,
                "translated_titles": saved_titles,
                "translated_count": sum(1 for a, b in zip(raw_titles, saved_titles) if b != a),
                "cache_hits": len(raw_titles),
                "saved_hit": True,
                "track": saved_track,
                "variants": chapter_repo.list_variants(media_id, video_id=video_id),
            }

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
    cache_id = translation_cache_identity(options, srv.settings)
    storage_key = f"{translation_storage_key(cache_id)}|chapter-v2"
    cache_repo = getattr(srv.player_manager, "_cache", None)

    results: list[str] = list(raw_titles)
    missing_indices: list[int] = []
    missing_inputs: list[str] = []
    cache_hits = 0
    chapter_ctx = " ".join(t for t in raw_titles if t)

    for idx, title in enumerate(raw_titles):
        if not title:
            continue
        if target_lang == "ko" and re.search(r"[가-힣]", title):
            continue
        if not req.force_refresh and cache_repo is not None:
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
                cleaned_cached = normalize_chapter_heading(cleaned_cached, target_lang) or cleaned_cached
                if cleaned_cached and cleaned_cached != cached:
                    cache_repo.put(title, cleaned_cached, effective_src, target_lang, storage_key)
                results[idx] = cleaned_cached
                cache_hits += 1
                continue
        missing_indices.append(idx)
        missing_inputs.append(_normalize_chapter_title_for_llm(title))

    translated_count = 0
    if missing_inputs:
        try:
            instruct_tr = _resolve_instruct_translator_no_swap(
                srv,
                options,
                source_lang=effective_src,
                target_lang=target_lang,
            )

            llm_headings: Optional[list[str]] = None
            if instruct_tr is not None:
                llm_headings = await asyncio.to_thread(
                    translate_chapter_headings_with_llm,
                    instruct_tr,
                    missing_inputs,
                    source_lang=effective_src,
                    target_lang=target_lang,
                    media_title=req.media_title,
                )

            if isinstance(llm_headings, list) and len(llm_headings) == len(missing_inputs):
                batch_out = llm_headings
            else:
                translator = srv.player_manager._translator_registry.get_translator(options)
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
                    cleaned = normalize_chapter_heading(cleaned, target_lang) or cleaned
                final_txt = cleaned or orig
                results[idx] = final_txt
                if final_txt != orig:
                    translated_count += 1
                if cache_repo is not None and cleaned:
                    cache_repo.put(orig, cleaned, effective_src, target_lang, storage_key)
        except Exception as exc:
            logger.debug("유튜브 챕터 번역 생략(원문 유지): %s", exc)

    saved_track_out = None
    variants_out: list[dict[str, Any]] = []
    if media_key and chapter_repo is not None:
        starts = list(req.chapter_starts or [])
        chapter_rows = []
        for idx, (orig, tr_title) in enumerate(zip(raw_titles, results)):
            st_sec = float(starts[idx]) if idx < len(starts) else float(idx)
            chapter_rows.append(
                {
                    "start_sec": st_sec,
                    "end_sec": float(starts[idx + 1]) if idx + 1 < len(starts) else st_sec,
                    "title": orig,
                    "translated_title": tr_title if tr_title != orig else "",
                }
            )
        saved_track_out = chapter_repo.put(
            media_id,
            source_kind="official",
            lang=target_lang,
            chapters=chapter_rows,
            media_title=req.media_title,
            model_name=req.translator_model or req.translator_backend,
            origin_sig=origin_sig,
            video_id=video_id,
        )
        variants_out = chapter_repo.list_variants(media_id, video_id=video_id)

    return {
        "ok": True,
        "translated_titles": results,
        "translated_count": translated_count,
        "cache_hits": cache_hits,
        "saved_hit": False,
        "track": saved_track_out,
        "variants": variants_out,
    }


@router.post("/api/media/title/translate")
async def translate_media_title(req: MediaTitleTranslateRequest) -> dict[str, Any]:
    """영상 원제를 현재 출력 언어로 1줄 번역하고 번역 캐시에 영구 보관합니다."""
    import server as srv

    raw_title = re.sub(r"\s+", " ", str(req.title or "")).strip()
    if not raw_title:
        return {"ok": True, "original_title": "", "translated_title": "", "translated": False, "cache_hit": False}

    target_lang = normalize_chapter_lang(req.target_lang or "ko", default="ko")
    if not _title_needs_translation(raw_title, target_lang):
        return {
            "ok": True,
            "original_title": raw_title,
            "translated_title": raw_title,
            "translated": False,
            "cache_hit": False,
        }

    effective_src = _guess_chapter_source_lang([raw_title], req.source_lang)
    options = PipelineOptions(
        video_path=Path("media_title.mp4"),
        source_lang=effective_src,
        target_lang=target_lang,
        translator_backend=req.translator_backend,
        translator_model=req.translator_model or None,
        llm_base_url=req.llm_base_url or None,
        llm_api_key=req.llm_api_key or None,
    )
    cache_id = translation_cache_identity(options, srv.settings)
    storage_key = f"{translation_storage_key(cache_id)}|title-v1"
    cache_repo = getattr(srv.player_manager, "_cache", None)

    if not req.force_refresh and cache_repo is not None:
        cached = cache_repo.get(raw_title, effective_src, target_lang, storage_key)
        if cached:
            cleaned_cached = sanitize_translated_subtitle_text(cached) or cached
            cleaned_cached = correct_korean_translation_calques(
                raw_title,
                cleaned_cached,
                source_lang=effective_src,
                target_lang=target_lang,
                batch_source_context=raw_title,
            )
            if cleaned_cached and cleaned_cached != cached:
                cache_repo.put(raw_title, cleaned_cached, effective_src, target_lang, storage_key)
            return {
                "ok": True,
                "original_title": raw_title,
                "translated_title": cleaned_cached or raw_title,
                "translated": bool(cleaned_cached and cleaned_cached != raw_title),
                "cache_hit": True,
            }

    final_title = raw_title
    try:
        instruct_tr = _resolve_instruct_translator_no_swap(
            srv,
            options,
            source_lang=effective_src,
            target_lang=target_lang,
        )
        llm_title: Optional[str] = None
        if instruct_tr is not None:
            llm_title = await asyncio.to_thread(
                translate_media_title_with_llm,
                instruct_tr,
                raw_title,
                source_lang=effective_src,
                target_lang=target_lang,
            )
        tr_out = llm_title
        if not tr_out:
            translator = srv.player_manager._translator_registry.get_translator(options)
            batch = await asyncio.to_thread(
                translator.translate_batch,
                [raw_title],
                source_lang=effective_src,
                target_lang=target_lang,
            )
            tr_out = batch[0] if isinstance(batch, list) and batch else ""
        cleaned = sanitize_translated_subtitle_text(tr_out or "")
        if cleaned:
            cleaned = correct_korean_translation_calques(
                raw_title,
                cleaned,
                source_lang=effective_src,
                target_lang=target_lang,
                batch_source_context=raw_title,
            )
            cleaned = re.sub(r"[.。]+$", "", cleaned).strip().strip("\"'`")
        if cleaned:
            final_title = cleaned
            if cache_repo is not None:
                cache_repo.put(raw_title, cleaned, effective_src, target_lang, storage_key)
    except Exception as exc:
        logger.debug("영상 제목 번역 생략(원제 유지): %s", exc)

    return {
        "ok": True,
        "original_title": raw_title,
        "translated_title": final_title,
        "translated": final_title != raw_title,
        "cache_hit": False,
    }


@router.get("/api/media/youtube-stream-stats")
async def get_youtube_stream_stats(
    url: str = Query(...),
    quality: str = Query(default="auto"),
) -> dict[str, Any]:
    """현재 스트리밍 중인 유튜브 화질의 서버 실측 다운로드 속도·선행 캐시 통계를 반환합니다."""
    import server as srv

    if not is_youtube_url(url):
        raise HTTPException(status_code=400, detail="유효한 유튜브 영상 URL을 입력하세요.")
    try:
        info = await asyncio.to_thread(srv.youtube_resolver.resolve, url)
    except YouTubeResolveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    q_norm = str(quality or "auto").strip().lower() or "auto"
    cache_tag = q_norm
    if hasattr(info, "select_video_variant"):
        _, _, picked = info.select_video_variant(quality)
        if isinstance(picked, dict) and picked.get("id"):
            cache_tag = str(picked["id"]).lower()
    cache_key = f"{info.video_id}:{cache_tag}"
    stats = srv.stream_proxy.get_stream_stats(cache_key)
    stats["quality"] = cache_tag
    return stats


@router.get("/api/media/youtube-audio")
async def stream_youtube_audio(
    request: Request,
    url: str = Query(...),
    audio_lang: str = Query(default=""),
) -> Response:
    """유튜브 원어 또는 지정 더빙 언어 오디오 트랙을 로컬 캐시·Keep-Alive·Range 프록시로 스트리밍합니다."""
    import server as srv

    if not is_youtube_url(url):
        raise HTTPException(status_code=400, detail="유효한 유튜브 영상 URL을 입력하세요.")
    try:
        info = await asyncio.to_thread(srv.youtube_resolver.resolve, url)
    except YouTubeResolveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    norm_lang = str(audio_lang or "").strip().lower().split("-")[0]
    if norm_lang:
        dubbed_track = srv.youtube_resolver.find_dubbed_audio_track(info, norm_lang)
        if dubbed_track is None:
            raise HTTPException(status_code=404, detail=f"요청한 언어({audio_lang})의 유튜브 더빙 트랙이 없습니다.")
        cached_path = await asyncio.to_thread(
            srv.youtube_resolver.try_get_cached_audio,
            url,
            audio_lang=norm_lang,
        )
        if cached_path is not None and cached_path.is_file():
            media_type = "audio/mp4" if cached_path.suffix.lower() == ".m4a" else "audio/webm"
            return FileResponse(path=str(cached_path), media_type=media_type)
        dub_ext = str(dubbed_track.get("ext") or "m4a").lower()
        dub_type = "audio/mp4" if dub_ext == "m4a" else "audio/webm"
        return await _proxy_upstream_media(
            request,
            info=info,
            url_for_refresh=url,
            cache_tag=f"__audio_{norm_lang}__",
            select_url=lambda si: str((srv.youtube_resolver.find_dubbed_audio_track(si, norm_lang) or {}).get("url") or ""),
            select_headers=lambda si: (srv.youtube_resolver.find_dubbed_audio_track(si, norm_lang) or {}).get("headers") or si.http_headers,
            fallback_media_type=dub_type,
            local_fallback=lambda raw: srv.youtube_resolver.ensure_local_dubbed_audio(raw, norm_lang),
        )

    cached_path = await asyncio.to_thread(srv.youtube_resolver.try_get_cached_audio, url)
    if cached_path is not None and cached_path.is_file():
        media_type = "audio/mp4" if cached_path.suffix.lower() == ".m4a" else "audio/webm"
        return FileResponse(path=str(cached_path), media_type=media_type)

    srv.youtube_resolver.start_audio_prefetch(info)
    fallback_type = "audio/mp4" if (info.audio_ext or "m4a").lower() == "m4a" else "audio/webm"
    return await _proxy_upstream_media(
        request,
        info=info,
        url_for_refresh=url,
        cache_tag="__audio__",
        select_url=lambda si: si.audio_url or si.playback_url,
        select_headers=lambda si: getattr(si, "audio_headers", None) or si.http_headers,
        fallback_media_type=fallback_type,
        local_fallback=srv.youtube_resolver.ensure_local_audio,
    )


@router.get("/api/media/youtube-stream")
async def stream_youtube_media(
    request: Request,
    url: str = Query(...),
    quality: str = Query(default="auto"),
) -> Response:
    """HTML5 `<video>` Range 시크, 선행 블록 병렬 캐시 및 선택 화질 전환을 지원하는 유튜브 스트림 프록시."""
    import server as srv

    if not is_youtube_url(url):
        raise HTTPException(status_code=400, detail="유효한 유튜브 영상 URL을 입력하세요.")
    try:
        info = await asyncio.to_thread(srv.youtube_resolver.resolve, url)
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
        local_fallback=srv.youtube_resolver.ensure_local_playback,
    )


@router.get("/api/media/youtube-hls/master.m3u8")
async def proxy_youtube_hls_master(url: str = Query(..., min_length=8)):
    """유튜브 HLS 적응형 마스터 매니페스트(.m3u8)를 원어 오디오 고정 후 서빙합니다."""
    import server as srv

    if not is_youtube_url(url):
        raise HTTPException(status_code=400, detail="유효한 유튜브 URL이 아닙니다.")
    try:
        info = await asyncio.to_thread(srv.youtube_resolver.resolve, url)
        return await srv.hls_proxy.serve_master_manifest(info)
    except HTTPException as exc:
        if exc.status_code in {403, 410}:
            refreshed = await asyncio.to_thread(srv.youtube_resolver.resolve, url, force_refresh=True)
            return await srv.hls_proxy.serve_master_manifest(refreshed)
        raise
    except YouTubeResolveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/media/youtube-hls/playlist")
async def proxy_youtube_hls_playlist(
    vid: str = Query(..., min_length=4, max_length=32),
    tid: str = Query(..., min_length=8, max_length=64),
):
    """유튜브 HLS 미디어 플레이리스트의 세그먼트 URL을 로컬 프록시로 치환해 서빙합니다."""
    import server as srv

    return await srv.hls_proxy.serve_media_playlist(video_id=vid, token=tid)


@router.get("/api/media/youtube-hls/segment")
async def proxy_youtube_hls_segment(
    request: Request,
    vid: str = Query(..., min_length=4, max_length=32),
    tid: str = Query(..., min_length=8, max_length=64),
):
    """유튜브 HLS 미디어 세그먼트를 Keep-Alive 연결 풀로 스트리밍합니다."""
    import server as srv

    return await srv.hls_proxy.serve_segment(request, video_id=vid, token=tid)


@router.post("/api/subtitles/hardsub-ocr")
def extract_video_hardsub_ocr(req: HardsubOcrRequest) -> dict[str, Any]:
    """영상 화면에 박힌 자체 하드섭(영자막 등)을 30fps RapidOCR로 추출해 원어 .smi 사이드카로 저장합니다."""
    import server as srv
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
        hardsub_band=req.hardsub_band,
        coarse_step=max(1, int(req.coarse_step or 5)),
        ffmpeg_bin=srv.settings.ffmpeg_bin,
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


@router.post("/api/media/visual-context")
def extract_media_visual_context(req: VisualContextExtractRequest) -> dict[str, Any]:
    """영상 키프레임 화면 텍스트(슬라이드·코드·명패)를 OCR/VLM으로 추출해 핫워드·용어집을 반환합니다."""
    import server as srv

    session = None
    raw_path = (req.video_path or "").strip()
    if req.session_id:
        session = srv.player_manager.get_session(req.session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")
        if not raw_path:
            raw_path = str(getattr(session.options, "video_path", "") or "").strip()

    if not raw_path:
        raise HTTPException(status_code=400, detail="video_path 또는 유효한 session_id가 필요합니다.")

    vpath = Path(raw_path).expanduser().resolve()
    if not vpath.is_file():
        raise HTTPException(status_code=404, detail=f"영상 파일을 찾을 수 없습니다: {vpath}")

    snapshot = srv.visual_context_service.extract_for_media(
        vpath,
        backend=req.backend,
        max_frames=req.max_frames,
        source_lang=req.source_lang,
        target_lang=req.target_lang,
        force_refresh=req.force_refresh,
    )
    injected = False
    if session is not None and req.inject_to_session and (snapshot.terms or snapshot.glossary_hints or snapshot.scene_summary):
        session.inject_visual_context(snapshot)
        injected = True

    return {
        "ok": True,
        "injected": injected,
        "backends": srv.visual_context_service.available_backends(),
        **snapshot.to_dict(),
    }


@router.get("/api/media/demo-sample")
def prepare_demo_sample_media() -> dict[str, Any]:
    """AI 모델 다운로드(0 GB) 전 즉시 체험할 수 있는 내장 데모 MP4·이중 SMI 샘플 경로를 준비합니다."""
    import server as srv

    ui_dir = getattr(srv, "_UI_DIR", None)
    candidates = [
        Path(ui_dir) / "samples" if ui_dir else None,
        BASE_DIR / "ui" / "samples",
        Path(__file__).resolve().parents[2] / "ui" / "samples",
    ]
    sample_dir = next((p for p in candidates if p is not None and (p / "snapplayer-demo.mp4").is_file()), None)
    if sample_dir is None:
        raise HTTPException(status_code=404, detail="내장 데모 샘플 파일을 찾을 수 없습니다.")

    src_mp4 = sample_dir / "snapplayer-demo.mp4"
    src_smi = sample_dir / "snapplayer-demo.smi"
    demo_out_dir = srv.settings.resolve_path(srv.settings.output_dir) / "demo_sample"
    demo_out_dir.mkdir(parents=True, exist_ok=True)
    dest_mp4 = demo_out_dir / "snapplayer-demo.mp4"
    dest_smi = demo_out_dir / "snapplayer-demo.smi"
    if not dest_mp4.is_file() or dest_mp4.stat().st_size != src_mp4.stat().st_size:
        shutil.copy2(src_mp4, dest_mp4)
    if src_smi.is_file() and (not dest_smi.is_file() or dest_smi.stat().st_size != src_smi.stat().st_size):
        shutil.copy2(src_smi, dest_smi)

    return {
        "ok": True,
        "path": str(dest_mp4.resolve()),
        "subtitle_path": str(dest_smi.resolve()) if dest_smi.is_file() else "",
        "title": "SnapPlayer 0 GB Interactive Demo",
    }
