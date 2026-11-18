"""Content identity for uploaded media; filenames and sizes only select candidates."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Iterable, Optional


def file_sha256(path: Path) -> str:
    before = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise OSError("File changed while checking its contents")
    return digest.hexdigest()


def find_identical_file(
    folders: Iterable[Path], filename: str, size: int, sha256: str,
) -> Optional[Path]:
    for folder in folders:
        candidate = folder / filename
        try:
            if candidate.is_file() and candidate.stat().st_size == size and file_sha256(candidate) == sha256:
                return candidate.resolve()
        except OSError:
            continue
    return None
