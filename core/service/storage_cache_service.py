"""작업 상태 저장소·번역 캐시·미디어/스트림 버퍼 통합 조회 및 초기화 서비스."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Callable, Optional

from config import save_runtime_prefs
from core.infra.media.youtube_resolver import extract_youtube_video_id
from core.infra.subtitle.export_artifacts import PLAYER_ARTIFACT_BUCKETS


VALID_CACHE_SCOPES = frozenset({"state", "buffer", "translation", "all"})


def _scan_dir_stats(
    directory: Path,
    *,
    skip_dirs: Optional[set[str]] = None,
    skip_prefixes: Optional[tuple[str, ...]] = None,
) -> dict[str, int]:
    """지정 디렉토리 내 파일 수와 총 바이트 수를 예외 없이 안전 집계합니다."""
    if not directory.is_dir():
        return {"files": 0, "bytes": 0}
    files = 0
    total_bytes = 0
    skip_dir_names = skip_dirs or set()
    skip_pref = skip_prefixes or ()

    try:
        entries = list(directory.iterdir())
    except OSError:
        return {"files": 0, "bytes": 0}

    for entry in entries:
        name = entry.name
        if entry.is_dir():
            if name in skip_dir_names:
                continue
            sub = _scan_dir_stats(entry)
            files += sub["files"]
            total_bytes += sub["bytes"]
            continue
        if skip_pref and name.startswith(skip_pref):
            continue
        try:
            total_bytes += int(entry.stat().st_size)
            files += 1
        except OSError:
            continue
    return {"files": files, "bytes": total_bytes}


def _clear_directory_contents(
    directory: Path,
    *,
    skip_dir_names: Optional[set[str]] = None,
    skip_file_prefixes: Optional[tuple[str, ...]] = None,
) -> dict[str, int]:
    """활성 파일·락 파일을 보호하면서 디렉토리 내 유휴 캐시/임시 파일을 비웁니다."""
    if not directory.is_dir():
        return {"cleared_files": 0, "freed_bytes": 0}

    skip_dirs = skip_dir_names or set()
    skip_prefixes = skip_file_prefixes or ()
    cleared_files = 0
    freed_bytes = 0

    try:
        entries = list(directory.iterdir())
    except OSError:
        return {"cleared_files": 0, "freed_bytes": 0}

    for entry in entries:
        name = entry.name
        if entry.is_dir():
            if name in skip_dirs:
                continue
            sub_stats = _scan_dir_stats(entry)
            try:
                shutil.rmtree(entry, ignore_errors=False)
                cleared_files += sub_stats["files"]
                freed_bytes += sub_stats["bytes"]
            except OSError:
                # 일부 파일이 열려 있는 경우 삭제 가능한 하위 파일만 정리
                sub_res = _clear_directory_contents(entry)
                cleared_files += sub_res["cleared_files"]
                freed_bytes += sub_res["freed_bytes"]
            continue

        if skip_prefixes and name.startswith(skip_prefixes):
            continue
        try:
            size = int(entry.stat().st_size)
            entry.unlink()
            cleared_files += 1
            freed_bytes += size
        except OSError:
            continue

    return {"cleared_files": cleared_files, "freed_bytes": freed_bytes}


class StorageCacheService:
    """저장된 작업 상태, 번역 캐시, 스트림·유튜브·미리보기 버퍼를 통합 관리합니다."""

    def __init__(
        self,
        *,
        settings: Any,
        player_manager: Any,
        stream_proxy: Any = None,
        youtube_resolver: Any = None,
        preview_service: Any = None,
        summary_repo: Any = None,
        chapter_repo: Any = None,
        active_job_ids_fn: Optional[Callable[[], set[str]]] = None,
        busy_check_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._settings = settings
        self._player_manager = player_manager
        self._stream_proxy = stream_proxy
        self._youtube_resolver = youtube_resolver
        self._preview_service = preview_service
        self._summary_repo = summary_repo
        self._chapter_repo = chapter_repo
        self._active_job_ids_fn = active_job_ids_fn
        self._busy_check_fn = busy_check_fn

    def _preview_dir(self) -> Path:
        return self._settings.resolve_path(self._settings.temp_dir) / "preview_cache"

    def _temp_dir(self) -> Path:
        return self._settings.resolve_path(self._settings.temp_dir)

    def _youtube_cache_dir(self) -> Path:
        return self._settings.resolve_path(self._settings.youtube_cache_dir)

    def _collect_protected_temp_names(self) -> tuple[set[str], tuple[str, ...]]:
        """실행 중인 세션·배치 작업 및 콘솔 소유권 파일은 정리 대상에서 제외합니다."""
        skip_dirs = {self._preview_dir().name, *PLAYER_ARTIFACT_BUCKETS}
        get_active_sids = getattr(self._player_manager, "get_active_session_ids", None)
        if callable(get_active_sids):
            for sid in get_active_sids():
                skip_dirs.add(f"live_{sid}")

        skip_prefixes: list[str] = ["console_owner."]
        if callable(self._active_job_ids_fn):
            for job_id in self._active_job_ids_fn():
                if job_id:
                    skip_prefixes.append(str(job_id))
        return skip_dirs, tuple(skip_prefixes)

    def get_stats(self) -> dict[str, Any]:
        """현재 저장된 작업 상태, 번역 캐시, 스트림·미디어 버퍼 용량을 조회합니다."""
        storage_fn = getattr(self._player_manager, "get_storage_stats", None)
        pm_stats = dict(storage_fn()) if callable(storage_fn) else {}
        session_state = dict(
            pm_stats.get("session_state")
            or {"count": 0, "completed_count": 0, "segment_count": 0, "compressed_bytes": 0, "db_bytes": 0}
        )
        translation_cache = dict(
            pm_stats.get("translation_cache")
            or {"count": 0, "db_bytes": 0}
        )

        proxy_stats_fn = getattr(self._stream_proxy, "get_cache_stats", None)
        stream_proxy_stats = (
            dict(proxy_stats_fn())
            if callable(proxy_stats_fn)
            else {"block_count": 0, "cached_bytes": 0, "max_cache_bytes": 0, "stream_count": 0}
        )

        yt_mem_fn = getattr(self._youtube_resolver, "get_memory_cache_count", None)
        yt_disk = _scan_dir_stats(self._youtube_cache_dir())
        limit_mb = int(getattr(self._settings, "youtube_cache_max_mb", 1024) or 0)
        limit_bytes = max(0, limit_mb) * 1024 * 1024
        usage_percent = (
            round(min(100.0, (yt_disk["bytes"] / limit_bytes) * 100.0), 1)
            if limit_bytes > 0
            else 0.0
        )
        youtube_stats = {
            "memory_entries": int(yt_mem_fn()) if callable(yt_mem_fn) else 0,
            "disk_files": yt_disk["files"],
            "disk_bytes": yt_disk["bytes"],
            "limit_mb": max(0, limit_mb),
            "limit_bytes": limit_bytes,
            "usage_percent": usage_percent,
        }

        preview_fn = getattr(self._preview_service, "get_cache_stats", None)
        preview_stats = (
            dict(preview_fn())
            if callable(preview_fn)
            else _scan_dir_stats(self._preview_dir())
        )

        temp_stats = _scan_dir_stats(
            self._temp_dir(),
            skip_dirs={self._preview_dir().name},
            skip_prefixes=("console_owner.",),
        )

        total_buffer_bytes = (
            int(stream_proxy_stats.get("cached_bytes", 0))
            + int(youtube_stats["disk_bytes"])
            + int(preview_stats.get("bytes", 0))
            + int(temp_stats["bytes"])
        )
        busy = bool(self._busy_check_fn()) if callable(self._busy_check_fn) else False
        chapter_stats_fn = getattr(self._chapter_repo, "get_stats", None)
        chapter_stats = (
            dict(chapter_stats_fn())
            if callable(chapter_stats_fn)
            else {"count": 0, "media_count": 0, "compressed_bytes": 0, "db_bytes": 0}
        )

        return {
            "ok": True,
            "busy": busy,
            "session_state": session_state,
            "translation_cache": translation_cache,
            "chapter_cache": chapter_stats,
            "stream_proxy": stream_proxy_stats,
            "youtube_cache": youtube_stats,
            "preview_cache": preview_stats,
            "temp_files": temp_stats,
            "total_buffer_bytes": total_buffer_bytes,
        }

    def clear(
        self,
        scope: str = "all",
        *,
        include_downloaded_media: bool = True,
    ) -> dict[str, Any]:
        """지정된 범위(`state`, `buffer`, `translation`, `all`)의 상태·캐시·버퍼를 비웁니다."""
        normalized = (scope or "all").strip().lower()
        if normalized not in VALID_CACHE_SCOPES:
            raise ValueError(f"지원하지 않는 초기화 범위입니다: {scope}")

        cleared_states = 0
        cleared_chapters = 0
        stopped_active_sessions = False
        cleared_translation_entries = 0
        cleared_proxy_blocks = 0
        cleared_proxy_bytes = 0
        cleared_youtube_mem = 0
        cleared_media_files = 0
        freed_disk_bytes = 0

        if normalized in {"state", "all"}:
            clear_states_fn = getattr(self._player_manager, "clear_saved_states", None)
            if callable(clear_states_fn):
                res = clear_states_fn(stop_active=True)
                cleared_states = int(res.get("cleared_count", 0))
                stopped_active_sessions = bool(res.get("stopped_active_sessions", False))
            clear_summary_fn = getattr(self._summary_repo, "clear_all", None)
            if callable(clear_summary_fn):
                clear_summary_fn()
            clear_chapters_fn = getattr(self._chapter_repo, "clear_all", None)
            if callable(clear_chapters_fn):
                cleared_chapters = int(clear_chapters_fn() or 0)

        if normalized in {"translation", "buffer", "all"}:
            clear_tr_fn = getattr(self._player_manager, "clear_translation_cache", None)
            if callable(clear_tr_fn):
                cleared_translation_entries = int(clear_tr_fn())

        if normalized in {"buffer", "all"}:
            clear_proxy_fn = getattr(self._stream_proxy, "clear_cache", None)
            if callable(clear_proxy_fn):
                proxy_res = clear_proxy_fn()
                cleared_proxy_blocks = int(proxy_res.get("cleared_blocks", 0))
                cleared_proxy_bytes = int(proxy_res.get("cleared_bytes", 0))

            clear_yt_mem_fn = getattr(self._youtube_resolver, "clear_memory_cache", None)
            if callable(clear_yt_mem_fn):
                cleared_youtube_mem = int(clear_yt_mem_fn())

            clear_prev_fn = getattr(self._preview_service, "clear_cache", None)
            if callable(clear_prev_fn):
                prev_res = clear_prev_fn()
                cleared_media_files += int(prev_res.get("cleared_files", 0))
                freed_disk_bytes += int(prev_res.get("freed_bytes", 0))

            skip_dirs, skip_prefixes = self._collect_protected_temp_names()
            tmp_res = _clear_directory_contents(
                self._temp_dir(),
                skip_dir_names=skip_dirs,
                skip_file_prefixes=skip_prefixes,
            )
            cleared_media_files += tmp_res["cleared_files"]
            freed_disk_bytes += tmp_res["freed_bytes"]

            if include_downloaded_media:
                yt_res = _clear_directory_contents(self._youtube_cache_dir())
                cleared_media_files += yt_res["cleared_files"]
                freed_disk_bytes += yt_res["freed_bytes"]

        return {
            "ok": True,
            "scope": normalized,
            "include_downloaded_media": bool(include_downloaded_media),
            "cleared_states": cleared_states,
            "cleared_chapters": cleared_chapters,
            "stopped_active_sessions": stopped_active_sessions,
            "cleared_translation_entries": cleared_translation_entries,
            "cleared_proxy_blocks": cleared_proxy_blocks,
            "cleared_proxy_bytes": cleared_proxy_bytes,
            "cleared_youtube_memory_entries": cleared_youtube_mem,
            "cleared_media_files": cleared_media_files,
            "freed_disk_bytes": freed_disk_bytes,
            "stats": self.get_stats(),
        }

    def _collect_active_youtube_ids(self) -> set[str]:
        get_urls = getattr(self._player_manager, "get_active_source_urls", None)
        if not callable(get_urls):
            return set()
        ids: set[str] = set()
        for url in get_urls():
            vid = extract_youtube_video_id(str(url))
            if vid:
                ids.add(vid)
        return ids

    def update_youtube_cache_limit(self, limit_mb: int) -> dict[str, Any]:
        """유튜브 디스크 캐시 상한(MB, 0=무제한)을 변경·영구 저장하고 초과분을 즉시 정리합니다."""
        try:
            mb = int(limit_mb)
        except (TypeError, ValueError) as exc:
            raise ValueError("캐시 상한 용량은 정수(MB)여야 합니다.") from exc

        if mb != 0 and not (256 <= mb <= 102400):
            raise ValueError("캐시 상한은 0(무제한) 또는 256 MB ~ 102,400 MB(100 GB) 범위여야 합니다.")

        self._settings.youtube_cache_max_mb = mb
        save_runtime_prefs(self._settings, {"youtube_cache_max_mb": mb})

        pruned_files = 0
        freed_bytes = 0
        prune_fn = getattr(self._youtube_resolver, "prune_disk_cache", None)
        if callable(prune_fn) and mb > 0:
            res = prune_fn(
                max_bytes=mb * 1024 * 1024,
                keep_video_ids=self._collect_active_youtube_ids(),
            )
            pruned_files = int(res.get("pruned_files", 0))
            freed_bytes = int(res.get("freed_bytes", 0))

        return {
            "ok": True,
            "youtube_cache_max_mb": mb,
            "pruned_files": pruned_files,
            "freed_bytes": freed_bytes,
            "stats": self.get_stats(),
        }
