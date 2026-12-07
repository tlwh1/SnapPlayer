"""유튜브 URL 파싱 및 yt-dlp 기반 실시간 스트림/오디오 해석기."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from core.infra.media.youtube_formats import (
    _INVALID_FILENAME_CHARS_RE,
    _PLAYLIST_ID_RE,
    _VIDEO_ID_RE,
    _YOUTUBE_HOSTS,
    YouTubeResolveError,
    YouTubeStreamInfo,
    _build_hls_variants,
    _build_video_variants,
    _codec_preference_rank,
    _ensure_valid_or_unlink_audio,
    _extract_chapters,
    _extract_dubbed_audio_tracks,
    _extract_fmt_headers,
    _extract_storyboard_spec,
    _is_valid_cached_audio_file,
    _lang_base,
    _parse_youtube_url,
    _pick_hls_original_audio_url,
    _score_audio_format,
    _score_progressive_format,
    _score_video_only_format,
    extract_youtube_playlist_id,
    extract_youtube_video_id,
    is_remote_media_url,
    is_youtube_playlist_url,
    is_youtube_url,
    normalize_youtube_url,
    sanitize_media_title,
)

logger = logging.getLogger(__name__)


_ALLOWED_AVATAR_HOSTS = frozenset({
    "yt3.googleusercontent.com",
    "yt3.ggpht.com",
    "lh3.googleusercontent.com",
})
_ALLOWED_YOUTUBE_PAGE_HOSTS = frozenset({
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
})
_AVATAR_SIZE_PARAM_RE = re.compile(r"=s(\d{2,4})(-[A-Za-z0-9_-]+)?$")
_OG_IMAGE_META_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_LINK_IMAGE_SRC_RE = re.compile(
    r'<link[^>]+rel=["\']image_src["\'][^>]+href=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_JSON_AVATAR_URL_RE = re.compile(
    r'"(?:videoOwnerRenderer|c4TabbedHeaderRenderer|channelMetadataRenderer|avatar)"[^{]{0,280}?"thumbnails"\s*:\s*\[\s*\{\s*"url"\s*:\s*"([^"]+)"',
    re.IGNORECASE,
)
_GENERIC_YT3_URL_RE = re.compile(
    r'https://yt3\.(?:googleusercontent\.com|ggpht\.com)/[A-Za-z0-9_./=,%-]+',
    re.IGNORECASE,
)


def _is_valid_youtube_avatar_url(raw_url: str) -> bool:
    """허용된 YouTube CDN 도메인의 채널 아바타 URL인지 검증합니다."""
    clean = str(raw_url or "").strip()
    if not clean:
        return False
    try:
        parsed = urlparse(clean)
    except ValueError:
        return False
    if parsed.scheme not in {"https", "http"}:
        return False
    host = (parsed.hostname or "").lower()
    return host in _ALLOWED_AVATAR_HOSTS


def _normalize_youtube_avatar_url(raw_url: str) -> str:
    """대용량 아바타 URL을 176px 이하 정사각 썸네일로 경량화·정규화합니다."""
    clean = str(raw_url or "").replace("\\u0026", "&").replace("\\/", "/").strip()
    if clean.startswith("//"):
        clean = f"https:{clean}"
    elif clean.startswith("http://"):
        clean = f"https://{clean[len('http://'):]}"
    if not _is_valid_youtube_avatar_url(clean):
        return ""

    def _shrink_size(match: re.Match[str]) -> str:
        size_val = int(match.group(1))
        suffix = match.group(2) or ""
        if size_val > 240:
            return f"=s176{suffix}"
        return match.group(0)

    return _AVATAR_SIZE_PARAM_RE.sub(_shrink_size, clean)


def _extract_youtube_channel_avatar(payload: Dict[str, Any]) -> str:
    """yt-dlp JSON 페이로드 내 채널 아바타 필드가 있을 경우 추출합니다."""
    for key in ("channel_avatar", "uploader_avatar"):
        norm = _normalize_youtube_avatar_url(str(payload.get(key) or ""))
        if norm:
            return norm
    for list_key in ("channel_thumbnails", "uploader_thumbnails"):
        thumbs = payload.get(list_key)
        if isinstance(thumbs, list):
            for item in reversed(thumbs):
                if isinstance(item, dict):
                    norm = _normalize_youtube_avatar_url(str(item.get("url") or ""))
                    if norm:
                        return norm
    return ""


def _extract_avatar_from_youtube_html(html_text: str) -> str:
    """유튜브 채널/영상 페이지 HTML에서 채널 프로필 아바타 URL을 추출합니다."""
    if not html_text:
        return ""
    for pattern in (_JSON_AVATAR_URL_RE, _OG_IMAGE_META_RE, _LINK_IMAGE_SRC_RE):
        for match in pattern.finditer(html_text):
            norm = _normalize_youtube_avatar_url(match.group(1))
            if norm:
                return norm
    for match in _GENERIC_YT3_URL_RE.finditer(html_text):
        norm = _normalize_youtube_avatar_url(match.group(0))
        if norm:
            return norm
    return ""


def _sanitize_youtube_channel_page_url(channel_url: str) -> str:
    """채널 아바타 조회용 유튜브 채널 페이지 URL만 허용합니다."""
    clean = str(channel_url or "").strip()
    if not clean:
        return ""
    try:
        parsed = urlparse(clean)
    except ValueError:
        return ""
    if parsed.scheme not in {"https", "http"}:
        return ""
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_YOUTUBE_PAGE_HOSTS:
        return ""
    return f"https://{host}{parsed.path or ''}" + (f"?{parsed.query}" if parsed.query else "")


def _extract_youtube_channel_url(payload: Dict[str, Any]) -> str:
    """yt-dlp JSON 페이로드에서 유튜버 채널 홈 URL을 안전하게 추출합니다."""
    for key in ("channel_url", "uploader_url"):
        raw = str(payload.get(key) or "").strip()
        if raw.startswith(("https://", "http://")):
            return raw
    uploader_id = str(payload.get("uploader_id") or "").strip()
    if uploader_id.startswith("@") and len(uploader_id) > 1:
        return f"https://www.youtube.com/{uploader_id}"
    channel_id = str(payload.get("channel_id") or "").strip()
    if channel_id:
        return f"https://www.youtube.com/channel/{channel_id}"
    return ""


class YouTubeResolver:
    """yt-dlp JSON 메타데이터/스트림 URL 해석 및 TTL 캐시 관리자."""

    def __init__(self, settings: Any, *, cache_ttl_sec: float = 3600.0) -> None:
        self._settings = settings
        self._cache_ttl_sec = max(60.0, float(cache_ttl_sec))
        self._cache: Dict[str, YouTubeStreamInfo] = {}
        self._guard = threading.Lock()
        self._video_locks: Dict[str, threading.Lock] = {}
        self._audio_locks: Dict[str, threading.Lock] = {}
        self._prefetching_ids: set[str] = set()
        self._failed_section_slice_keys: set[tuple[str, str]] = set()
        self._prune_lock = threading.Lock()
        self._access_lock = threading.Lock()
        self._last_access_ts: Dict[str, float] = {}
        self._video_cookie_args: Dict[str, list[str]] = {}
        self._avatar_lock = threading.Lock()
        self._channel_avatar_cache: Dict[str, str] = {}
        self._avatar_disk_loaded = False

    def _touch_cache_file(self, path: Optional[Path]) -> None:
        """FileResponse ETag(st_mtime)를 변경하지 않고 LRU 접근 시각만 갱신합니다."""
        if path is None:
            return
        now = time.time()
        with self._access_lock:
            self._last_access_ts[path.name] = now
        try:
            if path.is_file():
                st = path.stat()
                os.utime(path, (now, st.st_mtime))
        except OSError:
            pass

    @staticmethod
    def _is_active_temp_cache_file(name: str) -> bool:
        low = name.lower()
        return ".part" in low or low.endswith(".tmp")

    @staticmethod
    def _extract_cache_group_key(name: str) -> str:
        """캐시 파일명에서 video_id 묶음 키를 추출해 동일 영상 파일을 함께 관리합니다."""
        if name.startswith(".") and name.endswith(".info.json"):
            vid = name[1:-len(".info.json")]
            if vid:
                return vid
        if "_audio_" in name:
            vid = name.split("_audio_", 1)[0]
            if vid:
                return vid
        if name.endswith("_video.mp4"):
            vid = name[:-len("_video.mp4")]
            if vid:
                return vid
        if "." in name:
            vid = name.split(".", 1)[0]
            if vid:
                return vid
        return f"file:{name}"

    def _effective_disk_cache_limit_bytes(self) -> int:
        raw_mb = getattr(self._settings, "youtube_cache_max_mb", 1024)
        try:
            mb = int(raw_mb)
        except (TypeError, ValueError):
            mb = 1024
        return max(0, mb) * 1024 * 1024

    def _touch_stream_info_files(self, info: YouTubeStreamInfo) -> None:
        self._touch_cache_file(info.local_audio_path)
        self._touch_cache_file(info.local_fallback_path)
        self._touch_cache_file(info.info_json_path)

    def prune_disk_cache(
        self,
        *,
        max_bytes: Optional[int] = None,
        keep_video_ids: Optional[set[str]] = None,
        purge_video_files: bool = False,
    ) -> dict[str, int]:
        """유튜브 디스크 캐시 총량이 상한을 넘으면 오래된 영상 세트(LRU)부터 자동 정리합니다.

        `purge_video_files=True`인 경우 보호 대상(`keep_video_ids`)을 제외한 잔여 영상(.mp4/.webm 등) 파일도
        우선 제거해 스트리밍 영상 자체를 디스크에 장기 누적하지 않습니다.
        """
        limit_bytes = (
            max(0, int(max_bytes))
            if max_bytes is not None
            else self._effective_disk_cache_limit_bytes()
        )
        cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
        if not cache_dir.is_dir():
            return {"pruned_files": 0, "freed_bytes": 0, "remaining_bytes": 0}

        protect = {str(v).strip() for v in (keep_video_ids or set()) if str(v).strip()}
        with self._prune_lock:
            groups: dict[str, dict[str, Any]] = {}
            total_bytes = 0
            try:
                entries = list(cache_dir.iterdir())
            except OSError:
                return {"pruned_files": 0, "freed_bytes": 0, "remaining_bytes": 0}

            pruned_files = 0
            freed_bytes = 0
            evicted_video_ids: set[str] = set()
            video_exts = {".mp4", ".webm", ".mkv", ".mov", ".m4v"}

            with self._access_lock:
                access_snapshot = dict(self._last_access_ts)

            for entry in entries:
                if not entry.is_file() or self._is_active_temp_cache_file(entry.name):
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                size = int(st.st_size)
                mtime = max(float(st.st_mtime), access_snapshot.get(entry.name, 0.0))
                gkey = self._extract_cache_group_key(entry.name)
                if (
                    purge_video_files
                    and gkey not in protect
                    and entry.suffix.lower() in video_exts
                    and "_audio_" not in entry.name
                ):
                    try:
                        entry.unlink()
                        freed_bytes += size
                        pruned_files += 1
                        with self._access_lock:
                            self._last_access_ts.pop(entry.name, None)
                        if not gkey.startswith("file:"):
                            evicted_video_ids.add(gkey)
                        continue
                    except OSError:
                        pass
                total_bytes += size
                grp = groups.get(gkey)
                if grp is None:
                    grp = {"mtime": mtime, "bytes": size, "files": [(size, entry)]}
                    groups[gkey] = grp
                else:
                    if mtime > grp["mtime"]:
                        grp["mtime"] = mtime
                    grp["bytes"] += size
                    grp["files"].append((size, entry))

            if limit_bytes > 0 and total_bytes > limit_bytes:
                ordered_keys = sorted(groups.keys(), key=lambda k: groups[k]["mtime"])
                for gkey in ordered_keys:
                    if total_bytes <= limit_bytes:
                        break
                    if gkey in protect:
                        continue
                    grp = groups[gkey]
                    # 용량 확보 효과와 안전성을 위해 대용량 미디어 파일을 먼저, 메타(.info.json)는 마지막에 제거
                    files_sorted = sorted(
                        grp["files"],
                        key=lambda item: (1 if item[1].name.endswith(".info.json") else 0, -item[0]),
                    )
                    for fsize, fpath in files_sorted:
                        try:
                            fpath.unlink()
                            total_bytes -= fsize
                            freed_bytes += fsize
                            pruned_files += 1
                            with self._access_lock:
                                self._last_access_ts.pop(fpath.name, None)
                        except OSError:
                            continue
                    if not gkey.startswith("file:"):
                        evicted_video_ids.add(gkey)

            if evicted_video_ids:
                with self._guard:
                    for vid in evicted_video_ids:
                        cached = self._cache.get(vid)
                        if cached is None:
                            continue
                        if cached.local_audio_path and not cached.local_audio_path.is_file():
                            cached.local_audio_path = None
                        if cached.local_fallback_path and not cached.local_fallback_path.is_file():
                            cached.local_fallback_path = None
                        if cached.info_json_path and not cached.info_json_path.is_file():
                            cached.info_json_path = None

            return {
                "pruned_files": pruned_files,
                "freed_bytes": freed_bytes,
                "remaining_bytes": max(0, total_bytes),
            }

    def _get_video_lock(self, video_id: str) -> threading.Lock:
        with self._guard:
            lock = self._video_locks.get(video_id)
            if lock is None:
                lock = threading.Lock()
                self._video_locks[video_id] = lock
            return lock

    def _get_audio_lock(self, video_id: str) -> threading.Lock:
        with self._guard:
            lock = self._audio_locks.get(video_id)
            if lock is None:
                lock = threading.Lock()
                self._audio_locks[video_id] = lock
            return lock

    def resolve_yt_dlp_bin(self) -> str:
        """사용 가능한 yt-dlp 실행 파일 경로를 찾습니다."""
        configured = getattr(self._settings, "yt_dlp_bin", None)
        if configured:
            p = self._settings.resolve_path(configured)
            if p.exists():
                return str(p)
            found = shutil.which(str(configured))
            if found:
                return found

        base_dir = Path(getattr(self._settings, "base_dir", Path(__file__).resolve().parents[3]))
        local_candidates = (
            base_dir / "data" / "runtime" / "bin" / "yt-dlp.exe",
            base_dir / "data" / "runtime" / "yt-dlp.exe",
            base_dir / "bin" / "yt-dlp.exe",
            Path(sys.executable).resolve().parent / "yt-dlp.exe",
            base_dir / ".venv" / "Scripts" / "yt-dlp.exe",
        )
        for cand_path in local_candidates:
            if cand_path.is_file():
                return str(cand_path)

        for candidate in ("yt-dlp", "yt-dlp.exe"):
            found = shutil.which(candidate)
            if found:
                return found

        raise YouTubeResolveError(
            "yt-dlp 실행 파일을 찾을 수 없습니다. (data/runtime/bin/yt-dlp.exe 또는 PATH 확인 필요)"
        )

    def resolve(self, raw_url: str, *, force_refresh: bool = False, allow_download_fallback: bool = True) -> YouTubeStreamInfo:
        """유튜브 URL에서 재생용 스트림 URL과 오디오 추출용 URL을 해석합니다."""
        video_id = extract_youtube_video_id(raw_url)
        if not video_id:
            raise YouTubeResolveError(f"유효한 유튜브 영상 주소가 아닙니다: {raw_url}")

        if not force_refresh:
            with self._guard:
                cached = self._cache.get(video_id)
                if cached and (time.monotonic() - cached.resolved_at) < self._cache_ttl_sec:
                    if cached.playback_url or (cached.local_fallback_path and cached.local_fallback_path.exists()):
                        self._touch_stream_info_files(cached)
                        return cached

        video_lock = self._get_video_lock(video_id)
        with video_lock:
            if not force_refresh:
                with self._guard:
                    cached = self._cache.get(video_id)
                    if cached and (time.monotonic() - cached.resolved_at) < self._cache_ttl_sec:
                        if cached.playback_url or (cached.local_fallback_path and cached.local_fallback_path.exists()):
                            self._touch_stream_info_files(cached)
                            return cached

            canonical_url = f"https://www.youtube.com/watch?v={video_id}"
            payload = self._run_yt_dlp_json(canonical_url)
            formats = payload.get("formats") or []
            video_lang = str(payload.get("language") or "")

            best_prog = None
            best_prog_score = (-1, -1, -1, -1, -1.0)
            best_vonly = None
            best_vonly_score = (-1, -1, -1, -1.0)
            best_audio = None
            best_audio_score = (-1, -1, -1, -1, -1.0)

            for fmt in formats:
                ps = _score_progressive_format(fmt, video_lang=video_lang)
                if ps > best_prog_score:
                    best_prog_score = ps
                    best_prog = fmt
                vs = _score_video_only_format(fmt)
                if vs > best_vonly_score:
                    best_vonly_score = vs
                    best_vonly = fmt
                as_ = _score_audio_format(fmt, video_lang=video_lang)
                if as_ > best_audio_score:
                    best_audio_score = as_
                    best_audio = fmt

            prog_lang = _lang_base((best_prog or {}).get("language"))
            vid_lang_base = _lang_base(video_lang)
            dubbed_mismatch = bool(prog_lang and vid_lang_base and prog_lang != vid_lang_base)

            paired_audio = bool(
                (dubbed_mismatch or best_prog is None)
                and (best_prog is not None or best_vonly is not None)
                and best_audio is not None
                and not payload.get("is_live")
            )
            # 브라우저 <video> 기본 컨트롤의 스피커·볼륨 비활성화 방지를 위해 오디오 트랙을 포함한 best_prog를 우선 사용
            playback_fmt = best_prog if best_prog is not None else (best_vonly if paired_audio else None)

            playback_url = str((playback_fmt or {}).get("url") or payload.get("url") or "")
            audio_url = str((best_audio or {}).get("url") or playback_url or "")
            audio_fmt_id = str((best_audio or {}).get("format_id") or "")
            audio_ext = str((best_audio or {}).get("ext") or "m4a").lower()

            playback_headers = _extract_fmt_headers(playback_fmt, payload)
            audio_headers = _extract_fmt_headers(best_audio, payload)
            variants = (
                []
                if payload.get("is_live")
                else _build_video_variants(
                    formats,
                    payload=payload,
                    video_lang=video_lang,
                    prefer_paired_audio=paired_audio,
                )
            )
            default_height = int((playback_fmt or {}).get("height") or 0)
            default_quality = f"{default_height}p" if default_height > 0 else ""
            if default_quality and playback_url and not any(v["id"] == default_quality for v in variants):
                variants.append(
                    {
                        "id": default_quality,
                        "label": default_quality,
                        "height": default_height,
                        "fps": int(round(float((playback_fmt or {}).get("fps") or 30))),
                        "tbr": round(float((playback_fmt or {}).get("tbr") or 0.0), 1),
                        "has_audio": not paired_audio,
                        "vcodec": str((playback_fmt or {}).get("vcodec") or "").lower(),
                        "ext": str((playback_fmt or {}).get("ext") or "mp4").lower(),
                        "format_id": str((playback_fmt or {}).get("format_id") or ""),
                        "url": playback_url,
                        "headers": playback_headers,
                    }
                )
                variants.sort(key=lambda v: int(v.get("height") or 0), reverse=True)

            hls_manifest_url = str(payload.get("manifest_url") or "").strip()
            if not hls_manifest_url:
                hls_manifest_url = next(
                    (
                        str(fmt.get("manifest_url") or "").strip()
                        for fmt in formats
                        if fmt.get("manifest_url")
                    ),
                    "",
                )
            hls_variants = (
                []
                if payload.get("is_live")
                else _build_hls_variants(formats, fallback_headers=playback_headers)
            )
            hls_audio_url = _pick_hls_original_audio_url(formats, video_language=video_lang)
            if not playback_url and hls_variants:
                playback_url = str(hls_variants[-1].get("url") or "")

            hd_candidates = [v for v in variants if 720 <= int(v.get("height") or 0) <= 1080]
            if hd_candidates:
                recommended_hd_quality = max(
                    hd_candidates, key=lambda v: int(v.get("height") or 0)
                )["id"]
            elif variants:
                recommended_hd_quality = variants[0]["id"]
            elif hls_variants:
                hls_hd = [v for v in hls_variants if 720 <= int(v.get("height") or 0) <= 1080]
                recommended_hd_quality = (
                    max(hls_hd, key=lambda v: int(v.get("height") or 0))["id"]
                    if hls_hd
                    else hls_variants[0]["id"]
                )
            else:
                recommended_hd_quality = default_quality

            info = YouTubeStreamInfo(
                video_id=video_id,
                webpage_url=canonical_url,
                title=str(payload.get("title") or f"YouTube ({video_id})").strip(),
                duration_sec=float(payload.get("duration") or 0.0),
                playback_url=playback_url,
                audio_url=audio_url,
                http_headers=playback_headers,
                playback_headers=playback_headers,
                audio_headers=audio_headers,
                audio_format_id=audio_fmt_id,
                audio_ext=audio_ext,
                paired_audio=paired_audio,
                thumbnail=str(payload.get("thumbnail") or ""),
                uploader=str(payload.get("uploader") or payload.get("channel") or ""),
                channel_url=(resolved_channel_url := _extract_youtube_channel_url(payload)),
                channel_avatar=(
                    _extract_youtube_channel_avatar(payload)
                    or self.get_cached_channel_avatar(channel_url=resolved_channel_url, video_id=video_id)
                ),
                upload_date=str(payload.get("upload_date") or "").strip(),
                view_count=max(0, int(payload.get("view_count") or 0)) if str(payload.get("view_count") or "").isdigit() else 0,
                is_live=bool(payload.get("is_live")),
                video_variants=variants,
                default_quality=default_quality,
                recommended_hd_quality=recommended_hd_quality,
                hls_manifest_url=hls_manifest_url,
                hls_variants=hls_variants,
                hls_audio_url=hls_audio_url,
                language=video_lang,
                dubbed_audio_tracks=_extract_dubbed_audio_tracks(
                    formats,
                    payload=payload,
                    video_lang=video_lang,
                ),
                description=str(payload.get("description") or "")[:3000],
                tags=[
                    str(t).strip()
                    for t in (payload.get("tags") or [])[:25]
                    if isinstance(t, (str, int, float)) and str(t).strip()
                ],
                chapters=_extract_chapters(payload),
                storyboard=(
                    None
                    if payload.get("is_live")
                    else _extract_storyboard_spec(
                        formats,
                        duration_sec=float(payload.get("duration") or 0.0),
                    )
                ),
            )
            info.info_json_path = self._save_info_json(video_id, payload)

            # 로컬 캐시된 오디오 파일이 이미 존재하면 무결성 확인 후 연결(손상 스텁은 자동 제거)
            if audio_fmt_id and not info.is_live:
                cached_audio = self._build_cached_audio_path(video_id, audio_fmt_id, audio_ext)
                if _ensure_valid_or_unlink_audio(cached_audio):
                    self._touch_cache_file(cached_audio)
                    info.local_audio_path = cached_audio
                else:
                    info.local_audio_path = None

            if not info.is_live:
                cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
                cached_muxed = cache_dir / f"{video_id}.mp4"
                if (
                    not (cached_muxed.is_file() and cached_muxed.stat().st_size > 0)
                    and info.local_audio_path is not None
                ):
                    legacy_video_only = cache_dir / f"{video_id}_video.mp4"
                    if legacy_video_only.is_file() and legacy_video_only.stat().st_size > 0:
                        remuxed = self._try_remux_cached_video_and_audio(
                            legacy_video_only, info.local_audio_path, cached_muxed
                        )
                        if remuxed is not None:
                            cached_muxed = remuxed
                            self.prune_disk_cache(keep_video_ids={video_id})
                if cached_muxed.is_file() and cached_muxed.stat().st_size > 0:
                    self._touch_cache_file(cached_muxed)
                    info.local_fallback_path = cached_muxed
                    info.paired_audio = False

            # 결합 progressive MP4가 전혀 없는 특수 영상은 소형 캐시 MP4 폴백 제공
            if not info.playback_url and not info.local_fallback_path and allow_download_fallback:
                local_path = self._download_fallback_mp4(
                    video_id, canonical_url, video_only=False, audio_format_id=audio_fmt_id
                )
                info.local_fallback_path = local_path
                info.paired_audio = False
                if not info.audio_url:
                    info.audio_url = str(local_path)

            if not info.playback_url and not info.local_fallback_path:
                raise YouTubeResolveError("브라우저에서 직접 재생 가능한 유튜브 스트림을 찾지 못했습니다.")

            with self._guard:
                self._cache[video_id] = info
            return info

    def _build_cached_audio_path(self, video_id: str, audio_format_id: str, audio_ext: str) -> Path:
        cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
        safe_fid = sanitize_media_title(audio_format_id or "orig", fallback="orig", max_len=24).replace(" ", "_")
        clean_ext = re.sub(r"[^a-z0-9]", "", (audio_ext or "m4a").lower()) or "m4a"
        return cache_dir / f"{video_id}_audio_{safe_fid}.{clean_ext}"

    def _save_info_json(self, video_id: str, payload: Dict[str, Any]) -> Optional[Path]:
        """해석된 yt-dlp JSON에서 불필요한 대용량 필드(다국어 자동자막 100여 종 등)를 경량화해 저장합니다."""
        if not isinstance(payload, dict) or not payload.get("formats"):
            return None
        try:
            slim_payload = dict(payload)
            slim_payload.pop("heatmap", None)
            auto_caps = slim_payload.get("automatic_captions")
            if isinstance(auto_caps, dict) and len(auto_caps) > 8:
                src_lang = str(slim_payload.get("language") or "").strip().lower()[:2]
                keep_base = {"en", "ja", "ko", "zh"}
                if src_lang:
                    keep_base.add(src_lang)
                slim_payload["automatic_captions"] = {
                    k: v
                    for k, v in auto_caps.items()
                    if str(k).endswith("-orig")
                    or str(k).split("-")[0].lower() in keep_base
                }
            cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
            cache_dir.mkdir(parents=True, exist_ok=True)
            info_path = cache_dir / f".{video_id}.info.json"
            tmp_path = cache_dir / f".{video_id}.info.json.tmp"
            tmp_path.write_text(json.dumps(slim_payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, info_path)
            return info_path
        except OSError:
            return None

    @staticmethod
    def _build_yt_dlp_source_args(info: YouTubeStreamInfo, *, prefer_info_json: bool = True) -> tuple[list[str], bool]:
        """캐시된 info.json 우선(--load-info-json) 또는 원본 URL 인자를 생성합니다."""
        info_json = getattr(info, "info_json_path", None)
        if prefer_info_json and info_json is not None and Path(info_json).is_file():
            return ["--load-info-json", str(info_json)], True
        args: list[str] = []
        if shutil.which("node"):
            args.extend(["--js-runtimes", "node"])
        args.append(info.webpage_url)
        return args, False

    def _resolve_cookies_file(self) -> Optional[Path]:
        """설정된 cookies.txt 경로가 실제로 존재하고 비어있지 않으면 반환합니다."""
        raw = getattr(self._settings, "youtube_cookies_path", None)
        if not raw:
            return None
        path = Path(raw)
        resolve_fn = getattr(self._settings, "resolve_path", None)
        resolved = resolve_fn(path) if callable(resolve_fn) else path
        if resolved.is_file() and resolved.stat().st_size > 0:
            return resolved
        return None

    @staticmethod
    def _is_youtube_auth_error(err_text: str) -> bool:
        low = (err_text or "").lower()
        return any(
            tok in low
            for tok in (
                "sign in to confirm your age",
                "confirm your age",
                "sign in to confirm you",
                "use --cookies",
                "cookies-from-browser",
                "login_required",
                "members-only",
                "this video is private",
            )
        )

    def _active_cookie_args(self, video_id: str = "") -> list[str]:
        """현재 설정 및 영상별 성공 이력을 바탕으로 기본 yt-dlp 쿠키 인자를 구성합니다."""
        if video_id:
            with self._guard:
                cached = self._video_cookie_args.get(video_id)
                if cached is not None:
                    return list(cached)

        mode = str(getattr(self._settings, "youtube_cookie_mode", "auto") or "auto").strip().lower()
        browser = str(getattr(self._settings, "youtube_cookie_browser", "firefox") or "firefox").strip().lower()
        cookies_file = self._resolve_cookies_file()

        if mode == "none":
            return []
        if mode == "file":
            return ["--cookies", str(cookies_file)] if cookies_file is not None else []
        if mode == "browser":
            return ["--cookies-from-browser", browser] if browser else []
        # auto: cookies.txt가 이미 등록되어 있으면 우선 사용, 아니면 무인증으로 먼저 빠르게 시도
        if cookies_file is not None:
            return ["--cookies", str(cookies_file)]
        return []

    def _build_cookie_retry_candidates(self, primary_args: list[str]) -> list[list[str]]:
        """연령 제한/인증 오류 발생 시 시도할 쿠키 폴백 후보 목록을 반환합니다."""
        mode = str(getattr(self._settings, "youtube_cookie_mode", "auto") or "auto").strip().lower()
        if mode == "none":
            return []

        candidates: list[list[str]] = []
        cookies_file = self._resolve_cookies_file()
        if cookies_file is not None:
            candidates.append(["--cookies", str(cookies_file)])

        if mode in ("auto", "browser"):
            pref_browser = str(getattr(self._settings, "youtube_cookie_browser", "firefox") or "firefox").strip().lower()
            browsers = [pref_browser] if mode == "browser" else [pref_browser, "firefox", "edge", "chrome", "brave"]
            seen_b: set[str] = set()
            for br in browsers:
                if not br or br in seen_b:
                    continue
                seen_b.add(br)
                candidates.append(["--cookies-from-browser", br])

        return [c for c in candidates if c != primary_args]

    def _run_yt_dlp_audio_download(
        self,
        info: YouTubeStreamInfo,
        base_args: list[str],
        out_path: Path,
        *,
        timeout_sec: float,
        swallow_errors: bool = False,
    ) -> tuple[bool, Optional[subprocess.CompletedProcess[str]]]:
        """캐시된 info.json 우선 실행 후 실패 시 원본 URL로 1회 폴백하여 오디오를 수신합니다."""
        yt_dlp_bin = self.resolve_yt_dlp_bin()
        cookie_args = self._active_cookie_args(info.video_id)
        last_proc: Optional[subprocess.CompletedProcess[str]] = None
        for prefer_json in (True, False):
            source_args, used_json = self._build_yt_dlp_source_args(info, prefer_info_json=prefer_json)
            extra_cookie = [] if used_json else cookie_args
            cmd = [yt_dlp_bin, "--no-warnings", "--no-playlist", *extra_cookie, *base_args, "-o", str(out_path), *source_args]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_sec,
                )
            except Exception:
                out_path.unlink(missing_ok=True)
                if not swallow_errors and not used_json:
                    raise
                if not used_json:
                    break
                continue
            last_proc = proc
            if proc.returncode == 0 and _ensure_valid_or_unlink_audio(out_path):
                return True, proc
            out_path.unlink(missing_ok=True)
            if not used_json:
                break
        return False, last_proc

    @staticmethod
    def _format_section_timestamp(sec: float) -> str:
        val = max(0.0, float(sec))
        hours = int(val // 3600)
        rem = val - hours * 3600
        mins = int(rem // 60)
        secs = rem - mins * 60
        return f"{hours:02d}:{mins:02d}:{secs:06.3f}"

    @staticmethod
    def find_dubbed_audio_track(info: YouTubeStreamInfo, audio_lang: str) -> Optional[Dict[str, Any]]:
        """요청한 언어 코드에 일치하는 유튜브 공식 더빙 오디오 트랙을 반환합니다."""
        target = _lang_base(audio_lang)
        if not target:
            return None
        for track in info.dubbed_audio_tracks or []:
            if not isinstance(track, dict):
                continue
            if _lang_base(track.get("lang_base") or track.get("lang")) == target:
                return track
        return None

    def try_get_cached_audio(self, raw_url: str, *, audio_lang: str = "") -> Optional[Path]:
        """블로킹 없이 로컬 캐시에 완성된 유튜브 오디오 파일이 있는지 반환합니다."""
        info = self.resolve(raw_url)
        if info.is_live:
            return None
        if audio_lang:
            track = self.find_dubbed_audio_track(info, audio_lang)
            if not track:
                return None
            fmt_id = str(track.get("format_id") or "").strip()
            ext = str(track.get("ext") or "m4a").lower()
            if fmt_id:
                candidate = self._build_cached_audio_path(info.video_id, fmt_id, ext)
                if _ensure_valid_or_unlink_audio(candidate):
                    return candidate
            return None
        if _ensure_valid_or_unlink_audio(info.local_audio_path):
            return info.local_audio_path
        info.local_audio_path = None
        if info.audio_format_id:
            candidate = self._build_cached_audio_path(info.video_id, info.audio_format_id, info.audio_ext)
            if _ensure_valid_or_unlink_audio(candidate):
                info.local_audio_path = candidate
                return candidate
        return None

    def extract_audio_section_wav(
        self,
        raw_url: str,
        wav_path: Path,
        *,
        audio_extractor: Any,
        start_sec: float,
        duration_sec: float,
        audio_filter: Optional[str] = None,
        wait_cache_sec: float = 1.2,
    ) -> Path:
        """캐시 적중(0.04초) 또는 yt-dlp 부분 구간 고속 추출을 통해 16kHz WAV 청크를 생성합니다.

        전체 오디오 다운로드 완료를 기다리지 않고 첫 구간이나 임의 시크 구간을 즉시 처리하며,
        유튜브 VOD에서 원격 `ffmpeg -ss` 스로틀(수백 초 정지)을 우회합니다.
        """
        info = self.resolve(raw_url)
        wav_path.parent.mkdir(parents=True, exist_ok=True)
        if info.is_live:
            return audio_extractor.extract_wav(
                info.audio_url or info.playback_url,
                wav_path,
                sample_rate=16000,
                audio_filter=audio_filter,
                start_sec=start_sec,
                duration_sec=duration_sec,
            )

        cached = self.try_get_cached_audio(raw_url)
        if cached is not None:
            return audio_extractor.extract_wav(
                cached,
                wav_path,
                sample_rate=16000,
                audio_filter=audio_filter,
                start_sec=start_sec,
                duration_sec=duration_sec,
            )

        fmt_id = info.audio_format_id or "bestaudio[ext=m4a]/bestaudio"
        slice_key = (info.video_id, fmt_id)
        with self._guard:
            slice_known_failed = slice_key in self._failed_section_slice_keys

        # 백그라운드 전체 캐싱이 이미 진행 중이었던 경우에만 짧은 유예 대기 (방금 시작한 Cold 추출 및 섹션 비호환 포맷은 즉시 다음 경로)
        started_now = bool(self.start_audio_prefetch(info))
        effective_wait = (
            0.0
            if (slice_known_failed or (started_now and (start_sec <= 0.5 or info.duration_sec > 45.0)))
            else max(0.0, float(wait_cache_sec))
        )
        deadline = time.monotonic() + effective_wait
        while time.monotonic() < deadline:
            time.sleep(0.1)
            cached = self.try_get_cached_audio(raw_url)
            if cached is not None:
                return audio_extractor.extract_wav(
                    cached,
                    wav_path,
                    sample_rate=16000,
                    audio_filter=audio_filter,
                    start_sec=start_sec,
                    duration_sec=duration_sec,
                )

        if not slice_known_failed:
            # 전체 파일이 아직 다운로드 중이면 해당 구간만 yt-dlp --download-sections 로 고속 수신
            s_sec = max(0.0, float(start_sec))
            e_sec = max(s_sec + 0.5, s_sec + float(duration_sec))
            section_spec = f"*{self._format_section_timestamp(s_sec)}-{self._format_section_timestamp(e_sec)}"
            clean_ext = re.sub(r"[^a-z0-9]", "", (info.audio_ext or "m4a").lower()) or "m4a"
            slice_path = wav_path.with_suffix(f".slice.{clean_ext}")
            wav_path.parent.mkdir(parents=True, exist_ok=True)
            slice_path.unlink(missing_ok=True)

            try:
                ok, _proc = self._run_yt_dlp_audio_download(
                    info,
                    ["-f", fmt_id, "--download-sections", section_spec],
                    slice_path,
                    timeout_sec=60,
                    swallow_errors=True,
                )
                if ok:
                    return audio_extractor.extract_wav(
                        slice_path,
                        wav_path,
                        sample_rate=16000,
                        audio_filter=audio_filter,
                        start_sec=0.0,
                        duration_sec=duration_sec,
                    )
                with self._guard:
                    self._failed_section_slice_keys.add(slice_key)
            except Exception as exc:
                # 다국어 오디오 트랙 등에서 --download-sections 산출물이 빈 스트림일 경우 전체 오디오 안전 캐시로 폴백
                with self._guard:
                    self._failed_section_slice_keys.add(slice_key)
                logger.debug("유튜브 구간 오디오 슬라이스 추출 실패, 전체 캐시로 폴백 (%s): %s", info.video_id, exc)
            finally:
                slice_path.unlink(missing_ok=True)

        # 부분 추출 실패 시 전체 오디오 캐시 완료를 대기해 로컬 추출 (원격 ffmpeg 스로틀 방지)
        local_audio = self.ensure_local_audio(raw_url)
        return audio_extractor.extract_wav(
            local_audio,
            wav_path,
            sample_rate=16000,
            audio_filter=audio_filter,
            start_sec=start_sec,
            duration_sec=duration_sec,
        )

    def start_audio_prefetch(self, info: YouTubeStreamInfo) -> bool:
        """원어 오디오 트랙을 백그라운드 스레드에서 미리 다운로드합니다 (중복 실행 방지)."""
        if info.is_live or not info.audio_format_id:
            return False
        if _ensure_valid_or_unlink_audio(info.local_audio_path):
            return False
        info.local_audio_path = None
        with self._guard:
            if info.video_id in self._prefetching_ids:
                return False
            self._prefetching_ids.add(info.video_id)
        thread = threading.Thread(
            target=self._prefetch_audio_worker,
            args=(info.video_id, info.webpage_url),
            daemon=True,
        )
        thread.start()
        return True

    def _prefetch_audio_worker(self, video_id: str, canonical_url: str) -> None:
        try:
            self.ensure_local_audio(canonical_url)
        except Exception:
            pass
        finally:
            with self._guard:
                self._prefetching_ids.discard(video_id)

    def _download_cached_audio_format(
        self,
        info: YouTubeStreamInfo,
        *,
        fmt_id: str,
        ext: str,
    ) -> Path:
        """지정한 포맷 ID의 유튜브 오디오 트랙을 로컬 캐시에 수신해 반환합니다."""
        out_path = self._build_cached_audio_path(info.video_id, fmt_id, ext)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if _ensure_valid_or_unlink_audio(out_path):
            self._touch_cache_file(out_path)
            return out_path

        part_path = out_path.with_suffix(f".part{out_path.suffix}")
        if part_path.exists():
            part_path.unlink(missing_ok=True)

        ok, proc = self._run_yt_dlp_audio_download(
            info,
            ["-f", fmt_id],
            part_path,
            timeout_sec=180,
            swallow_errors=False,
        )
        if not ok:
            err_detail = ((proc.stderr or proc.stdout or "") if proc is not None else "").strip()
            raise YouTubeResolveError(f"유튜브 오디오 트랙 다운로드 실패: {err_detail[-300:]}")

        os.replace(part_path, out_path)
        self._touch_cache_file(out_path)
        self.prune_disk_cache(keep_video_ids={info.video_id})
        return out_path

    def ensure_local_audio(self, raw_url: str) -> Path:
        """유튜브 원어 오디오 트랙을 로컬 캐시에 고속 수신해 FFmpeg 0.03초 추출이 가능하도록 보장합니다."""
        info = self.resolve(raw_url)
        if info.is_live:
            raise YouTubeResolveError("실시간 생방송 스트림은 사전 오디오 캐싱을 지원하지 않습니다.")
        if _ensure_valid_or_unlink_audio(info.local_audio_path):
            self._touch_cache_file(info.local_audio_path)
            return info.local_audio_path
        info.local_audio_path = None

        audio_lock = self._get_audio_lock(info.video_id)
        with audio_lock:
            info = self.resolve(raw_url)
            if _ensure_valid_or_unlink_audio(info.local_audio_path):
                self._touch_cache_file(info.local_audio_path)
                return info.local_audio_path
            info.local_audio_path = None

            fmt_id = info.audio_format_id or "bestaudio[ext=m4a]/bestaudio"
            out_path = self._download_cached_audio_format(info, fmt_id=fmt_id, ext=info.audio_ext)
            info.local_audio_path = out_path
            return out_path

    def ensure_local_dubbed_audio(self, raw_url: str, audio_lang: str) -> Path:
        """유튜브 특정 언어 더빙 오디오 트랙을 로컬 캐시에 수신해 반환합니다."""
        info = self.resolve(raw_url)
        if info.is_live:
            raise YouTubeResolveError("실시간 생방송 스트림은 더빙 오디오 캐싱을 지원하지 않습니다.")
        track = self.find_dubbed_audio_track(info, audio_lang)
        if not track:
            raise YouTubeResolveError(f"요청한 언어({audio_lang})의 유튜브 더빙 트랙을 찾지 못했습니다.")

        audio_lock = self._get_audio_lock(info.video_id)
        with audio_lock:
            info = self.resolve(raw_url)
            track = self.find_dubbed_audio_track(info, audio_lang)
            if not track:
                raise YouTubeResolveError(f"요청한 언어({audio_lang})의 유튜브 더빙 트랙을 찾지 못했습니다.")
            fmt_id = str(track.get("format_id") or "").strip() or (info.audio_format_id or "bestaudio")
            ext = str(track.get("ext") or "m4a").lower()
            return self._download_cached_audio_format(info, fmt_id=fmt_id, ext=ext)

    def _exec_yt_dlp_json(self, extra_args: list[str], target_url: str, *, timeout_sec: int = 40) -> Dict[str, Any]:
        yt_dlp_bin = self.resolve_yt_dlp_bin()
        vid = extract_youtube_video_id(target_url) or ""
        primary_cookies = self._active_cookie_args(vid)

        def _invoke(cookie_args: list[str]) -> subprocess.CompletedProcess[str]:
            cmd = [yt_dlp_bin, "--no-warnings", *cookie_args, *extra_args]
            if shutil.which("node"):
                cmd.extend(["--js-runtimes", "node"])
            cmd.append(target_url)
            try:
                return subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_sec,
                )
            except subprocess.TimeoutExpired as exc:
                raise YouTubeResolveError("유튜브 영상 정보 조회 시간이 초과되었습니다.") from exc
            except OSError as exc:
                raise YouTubeResolveError(f"yt-dlp 실행 실패: {exc}") from exc

        proc = _invoke(primary_cookies)
        used_cookies = list(primary_cookies)
        if proc.returncode != 0:
            err_detail = (proc.stderr or proc.stdout or "").strip()
            if self._is_youtube_auth_error(err_detail):
                for retry_cookies in self._build_cookie_retry_candidates(primary_cookies):
                    retry_proc = _invoke(retry_cookies)
                    if retry_proc.returncode == 0:
                        proc = retry_proc
                        used_cookies = list(retry_cookies)
                        break
                    retry_err = (retry_proc.stderr or retry_proc.stdout or "").strip()
                    if retry_err and not any(b in retry_err.lower() for b in ("could not copy", "cookie", "dpapi")):
                        err_detail = retry_err

        if proc.returncode != 0:
            err_detail = (proc.stderr or proc.stdout or "").strip()
            if self._is_youtube_auth_error(err_detail):
                raise YouTubeResolveError(
                    "연령 제한(19금) 또는 로그인이 필요한 유튜브 영상입니다. "
                    "설정(Ctrl+, → 버퍼·저장소 → 유튜브 로그인 쿠키)에서 cookies.txt 파일을 등록하거나 "
                    "Firefox 로그인 쿠키를 선택해 주세요. (실행 중인 Chrome/Edge는 쿠키 DB 잠금으로 직접 읽기가 제한될 수 있습니다)"
                )
            last_line = err_detail.splitlines()[-1] if err_detail else "알 수 없는 오류"
            raise YouTubeResolveError(f"유튜브 스트림 조회 실패: {last_line}")

        if vid and used_cookies:
            with self._guard:
                self._video_cookie_args[vid] = used_cookies

        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise YouTubeResolveError(f"yt-dlp JSON 파싱 실패: {exc}") from exc

    def _run_yt_dlp_json(self, canonical_url: str) -> Dict[str, Any]:
        return self._exec_yt_dlp_json(["--no-playlist", "--dump-single-json"], canonical_url, timeout_sec=40)

    def expand_playlist(self, raw_url: str, *, max_items: int = 50) -> list[dict[str, Any]]:
        """유튜브 재생목록 URL을 개별 영상 목록([{source, title, duration_sec, kind}])으로 확장합니다."""
        plist_id = extract_youtube_playlist_id(raw_url)
        if not plist_id:
            vid = extract_youtube_video_id(raw_url)
            if vid:
                return [{"source": f"https://www.youtube.com/watch?v={vid}", "title": vid, "duration_sec": 0.0, "kind": "youtube"}]
            raise YouTubeResolveError(f"유효한 유튜브 재생목록 주소가 아닙니다: {raw_url}")

        playlist_url = f"https://www.youtube.com/playlist?list={plist_id}"
        payload = self._exec_yt_dlp_json(
            ["--flat-playlist", "--dump-single-json", "--playlist-end", str(max(1, int(max_items)))],
            playlist_url,
            timeout_sec=60,
        )
        raw_entries = payload.get("entries") or []
        items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for entry in raw_entries:
            if not isinstance(entry, dict):
                continue
            raw_id = str(entry.get("id") or "").strip()
            entry_url = str(entry.get("webpage_url") or entry.get("url") or "").strip()
            vid = raw_id if _VIDEO_ID_RE.match(raw_id) else (extract_youtube_video_id(entry_url) or "")
            if not vid or vid in seen_ids:
                continue
            seen_ids.add(vid)
            title = str(entry.get("title") or vid).strip()
            if title in {"[Private video]", "[Deleted video]"}:
                continue
            items.append(
                {
                    "source": f"https://www.youtube.com/watch?v={vid}",
                    "title": title,
                    "duration_sec": float(entry.get("duration") or 0.0),
                    "kind": "youtube",
                    "playlist_title": str(payload.get("title") or "").strip(),
                }
            )
            if len(items) >= max_items:
                break
        if not items:
            fallback_vid = extract_youtube_video_id(raw_url)
            if fallback_vid:
                return [{"source": f"https://www.youtube.com/watch?v={fallback_vid}", "title": fallback_vid, "duration_sec": 0.0, "kind": "youtube"}]
            raise YouTubeResolveError("재생목록에서 처리 가능한 영상을 찾지 못했습니다.")
        return items

    def _download_fallback_mp4(
        self, video_id: str, canonical_url: str, *, video_only: bool = False, audio_format_id: str = "",
    ) -> Path:
        yt_dlp_bin = self.resolve_yt_dlp_bin()
        cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        out_path = cache_dir / (f"{video_id}_video.mp4" if video_only else f"{video_id}.mp4")
        if out_path.exists() and out_path.stat().st_size > 0:
            self._touch_cache_file(out_path)
            return out_path

        hls = "bv[protocol^=m3u8][height<=1080][vcodec^=avc1]"
        direct = "bv[height<=1080][vcodec^=avc1]"
        audio = audio_format_id or "ba[ext=m4a]"
        formats = f"{hls}/{direct}" if video_only else f"{hls}+{audio}/{direct}+{audio}/b[ext=mp4]/b"
        cookie_args = self._active_cookie_args(video_id)
        cmd = [
            yt_dlp_bin,
            "--no-warnings",
            "--no-playlist",
            *cookie_args,
            "--check-formats",
            "--socket-timeout",
            "15",
            "--retries",
            "2",
            "--fragment-retries",
            "2",
            "--concurrent-fragments",
            "8",
            "-f",
            formats,
            "--merge-output-format",
            "mp4",
            "--remux-video",
            "mp4",
            "-o",
            str(out_path),
        ]
        if shutil.which("node"):
            cmd.extend(["--js-runtimes", "node"])
        cmd.append(canonical_url)

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        if proc.returncode != 0 or not out_path.exists():
            err_detail = (proc.stderr or proc.stdout or "").strip()
            raise YouTubeResolveError(f"유튜브 폴백 캐시 다운로드 실패: {err_detail[-300:]}")
        self._touch_cache_file(out_path)
        self.prune_disk_cache(keep_video_ids={video_id})
        return out_path

    def _resolve_ffmpeg_bin(self) -> Optional[str]:
        configured = getattr(self._settings, "ffmpeg_bin", None)
        if configured:
            p = self._settings.resolve_path(configured)
            if p.exists():
                return str(p)
            found = shutil.which(str(configured))
            if found:
                return found
        return shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")

    def _try_remux_cached_video_and_audio(
        self, video_path: Path, audio_path: Path, out_path: Path
    ) -> Optional[Path]:
        """기존 무음 비디오 캐시(_video.mp4)와 원어 오디오 캐시(_audio.*)를 무손실 리먹싱합니다."""
        if out_path.is_file() and out_path.stat().st_size > 0:
            return out_path
        if not (video_path.is_file() and video_path.stat().st_size > 0):
            return None
        if not (audio_path.is_file() and audio_path.stat().st_size > 0):
            return None
        ffmpeg_bin = self._resolve_ffmpeg_bin()
        if not ffmpeg_bin:
            return None

        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = out_path.with_suffix(".remux.mp4")
        tmp_path.unlink(missing_ok=True)
        cmd = [
            ffmpeg_bin,
            "-y",
            "-i",
            str(video_path),
            "-i",
            str(audio_path),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            "-shortest",
            str(tmp_path),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                os.replace(tmp_path, out_path)
                return out_path
        except (OSError, subprocess.TimeoutExpired):
            pass
        tmp_path.unlink(missing_ok=True)
        return None

    def ensure_local_playback(self, raw_url: str) -> Path:
        """Recover rejected CDN URLs using yt-dlp's tested formats (including HLS) muxed with original audio."""
        info = self.resolve(raw_url)
        if info.is_live:
            raise YouTubeResolveError("실시간 생방송은 로컬 영상 캐싱을 지원하지 않습니다.")
        with self._get_video_lock(info.video_id):
            cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
            muxed_path = cache_dir / f"{info.video_id}.mp4"
            legacy_video_only = cache_dir / f"{info.video_id}_video.mp4"
            if (
                not (muxed_path.is_file() and muxed_path.stat().st_size > 0)
                and info.local_audio_path is not None
                and legacy_video_only.is_file()
                and legacy_video_only.stat().st_size > 0
            ):
                remuxed = self._try_remux_cached_video_and_audio(
                    legacy_video_only, info.local_audio_path, muxed_path
                )
                if remuxed is not None:
                    self._touch_cache_file(remuxed)
                    info.local_fallback_path = remuxed
                    info.paired_audio = False
                    self.prune_disk_cache(keep_video_ids={info.video_id})
                    return remuxed
            try:
                path = self._download_fallback_mp4(
                    info.video_id, info.webpage_url,
                    video_only=False, audio_format_id=info.audio_format_id,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise YouTubeResolveError(f"유튜브 재생 캐시 다운로드 실패: {exc}") from exc
            info.local_fallback_path = path
            info.paired_audio = False
            return path

    def extract_existing_subtitles(
        self,
        raw_url: str,
        *,
        source_lang: str = "ja",
        target_lang: str = "ko",
        allow_auto_captions: bool = True,
        prefer_target_lang: bool = False,
    ):
        """캐시된 .info.json을 활용해 유튜브 공식 CC 또는 자동 자막을 내려받습니다."""
        from core.infra.subtitle.extractor import extract_youtube_subtitle_segments

        info = self.resolve(raw_url)
        if info.info_json_path is None or not info.info_json_path.is_file():
            info = self.resolve(raw_url, force_refresh=True)
        if info.info_json_path is None or not info.info_json_path.is_file():
            return None
        return extract_youtube_subtitle_segments(
            info.info_json_path,
            source_lang=source_lang,
            target_lang=target_lang,
            allow_auto_captions=allow_auto_captions,
            prefer_target_lang=prefer_target_lang,
        )

    def inspect_subtitle_tracks(self, info_or_url: Any) -> dict[str, Any]:
        """유튜브 영상의 공식 CC / 자동 생성 자막 보유 현황을 조회합니다."""
        from core.infra.subtitle.extractor import inspect_youtube_subtitle_tracks

        info = info_or_url if hasattr(info_or_url, "info_json_path") else self.resolve(str(info_or_url))
        return inspect_youtube_subtitle_tracks(getattr(info, "info_json_path", None))

    def get_memory_cache_count(self) -> int:
        """메모리에 캐시된 유튜브 스트림 URL 해석 항목 수를 반환합니다."""
        with self._guard:
            return len(self._cache)

    def clear_memory_cache(self) -> int:
        """인메모리 유튜브 스트림 URL 해석 TTL 캐시를 비웁니다."""
        with self._guard:
            count = len(self._cache)
            self._cache.clear()
            self._prefetching_ids.clear()
            self._video_cookie_args.clear()
            return count

    def _avatar_cache_file(self) -> Path:
        cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
        return cache_dir / ".channel_avatars.json"

    def _ensure_avatar_disk_loaded_locked(self) -> None:
        if self._avatar_disk_loaded:
            return
        self._avatar_disk_loaded = True
        cache_file = self._avatar_cache_file()
        if not cache_file.is_file():
            return
        try:
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(k, str) and isinstance(v, str):
                    norm = _normalize_youtube_avatar_url(v)
                    if norm:
                        self._channel_avatar_cache[k] = norm

    def _save_avatar_disk_locked(self) -> None:
        cache_file = self._avatar_cache_file()
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            items = list(self._channel_avatar_cache.items())[-400:]
            cache_file.write_text(
                json.dumps(dict(items), ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass

    @staticmethod
    def _avatar_cache_keys(channel_url: str = "", video_id: str = "") -> list[str]:
        keys: list[str] = []
        safe_ch = _sanitize_youtube_channel_page_url(channel_url)
        if safe_ch:
            keys.append(f"ch:{safe_ch.rstrip('/').lower()}")
        clean_vid = str(video_id or "").strip()
        if clean_vid and _VIDEO_ID_RE.match(clean_vid):
            keys.append(f"vid:{clean_vid}")
        return keys

    def get_cached_channel_avatar(self, *, channel_url: str = "", video_id: str = "") -> str:
        """메모리 또는 디스크 캐시에서 0ms로 채널 아바타 URL을 조회합니다."""
        keys = self._avatar_cache_keys(channel_url=channel_url, video_id=video_id)
        if not keys:
            return ""
        with self._avatar_lock:
            self._ensure_avatar_disk_loaded_locked()
            for key in keys:
                hit = self._channel_avatar_cache.get(key)
                if hit:
                    return hit
        return ""

    @staticmethod
    def _fetch_youtube_html_snippet(page_url: str, *, timeout_sec: float = 4.0) -> str:
        req = urllib.request.Request(
            page_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9,ko;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw_bytes = resp.read(1_500_000)
        return raw_bytes.decode("utf-8", errors="ignore")

    def resolve_channel_avatar(self, *, channel_url: str = "", video_id: str = "") -> str:
        """채널 페이지 또는 영상 페이지에서 유튜브 채널 아바타 URL을 경량 조회해 캐시합니다."""
        cached = self.get_cached_channel_avatar(channel_url=channel_url, video_id=video_id)
        if cached:
            return cached

        safe_ch = _sanitize_youtube_channel_page_url(channel_url)
        clean_vid = str(video_id or "").strip() if _VIDEO_ID_RE.match(str(video_id or "").strip()) else ""
        candidates: list[str] = []
        if safe_ch:
            candidates.append(safe_ch)
        if clean_vid:
            candidates.append(f"https://www.youtube.com/watch?v={clean_vid}")

        avatar_url = ""
        for page_url in candidates:
            try:
                html_text = self._fetch_youtube_html_snippet(page_url)
            except Exception:
                continue
            avatar_url = _extract_avatar_from_youtube_html(html_text)
            if avatar_url:
                break

        if not avatar_url:
            return ""

        keys = self._avatar_cache_keys(channel_url=safe_ch, video_id=clean_vid)
        with self._avatar_lock:
            self._ensure_avatar_disk_loaded_locked()
            for key in keys:
                self._channel_avatar_cache[key] = avatar_url
            self._save_avatar_disk_locked()
        if clean_vid:
            with self._guard:
                cached_info = self._cache.get(clean_vid)
                if cached_info is not None:
                    cached_info.channel_avatar = avatar_url
        return avatar_url
