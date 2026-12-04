"""Disk-backed snapshots for the player’s existing session-scoped download URLs."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock


PLAYER_ARTIFACT_BUCKETS = ("export_artifacts", "mux_artifacts")
_ARTIFACT_ID = re.compile(r"[a-f0-9]{12}")
_LIFETIME_SECONDS = 7 * 24 * 60 * 60
_MAX_SNAPSHOTS_PER_BUCKET = 128
_publish_lock = Lock()


def _session_key(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]


def _prune_bucket(bucket: Path, *, protected: Path | None = None) -> None:
    if not bucket.is_dir():
        return
    cutoff = time.time() - _LIFETIME_SECONDS
    recent: list[tuple[float, Path]] = []
    for directory in bucket.iterdir():
        if directory == protected or directory.is_symlink() or not directory.is_dir():
            continue
        try:
            modified = directory.stat().st_mtime
        except FileNotFoundError:
            continue
        if modified < cutoff:
            shutil.rmtree(directory, ignore_errors=True)
        elif _ARTIFACT_ID.fullmatch(directory.name):
            recent.append((modified, directory))
    remaining = _MAX_SNAPSHOTS_PER_BUCKET - int(protected is not None)
    for _, directory in sorted(recent, reverse=True)[remaining:]:
        shutil.rmtree(directory, ignore_errors=True)


def prune_player_artifacts(temp_dir: Path) -> None:
    with _publish_lock:
        for bucket in PLAYER_ARTIFACT_BUCKETS:
            _prune_bucket(temp_dir / bucket)


def store_player_artifacts(
    temp_dir: Path,
    bucket: str,
    session_id: str,
    artifact_id: str,
    files: dict[str, Path],
    *,
    prefer_hardlink: bool = False,
) -> dict[str, Path]:
    if not files:
        return {}
    root = temp_dir / bucket
    root.mkdir(parents=True, exist_ok=True)
    key = _session_key(session_id)
    final_dir = root / artifact_id
    with TemporaryDirectory(prefix=".pending-", dir=root) as work_dir:
        stage = Path(work_dir) / "snapshot"
        for kind, source in files.items():
            target = stage / key / kind / source.name
            target.parent.mkdir(parents=True, exist_ok=True)
            if prefer_hardlink:
                try:
                    os.link(source, target)
                    continue
                except OSError:
                    pass
            shutil.copy2(source, target)
        with _publish_lock:
            os.utime(stage, None)
            stage.rename(final_dir)
            _prune_bucket(root, protected=final_dir)
    return {kind: final_dir / key / kind / source.name for kind, source in files.items()}


def locate_player_artifact(temp_dir: Path, bucket: str, session_id: str, artifact_id: str, kind: str) -> Path | None:
    if not _ARTIFACT_ID.fullmatch(artifact_id):
        return None
    root = temp_dir / bucket
    directory = root / artifact_id
    try:
        if directory.stat().st_mtime < time.time() - _LIFETIME_SECONDS:
            return None
        contents = directory / _session_key(session_id) / kind
        if not contents.resolve().is_relative_to(root.resolve()):
            return None
        return next((file for file in contents.iterdir() if not file.is_symlink() and file.is_file()), None)
    except (FileNotFoundError, NotADirectoryError):
        return None
