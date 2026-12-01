"""UI·서버·런처 코드 리비전 지문(파일 mtime/size 기반) 수집 공용 헬퍼."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Iterable


_UI_SUFFIXES = {".html", ".css", ".js", ".svg", ".json"}
_PY_SUFFIXES = {".py"}


def _scan_bucket(base_dir: Path, paths: Iterable[Path], suffixes: set[str]) -> tuple[tuple[str, int, int], ...]:
    result: list[tuple[str, int, int]] = []
    for path in paths:
        if path.suffix.lower() not in suffixes:
            continue
        try:
            stat = path.stat()
            result.append((str(path.relative_to(base_dir)), int(stat.st_mtime_ns), int(stat.st_size)))
        except (OSError, ValueError):
            continue
    return tuple(sorted(result))


def _digest_bucket(entries: tuple[tuple[str, int, int], ...]) -> str:
    h = hashlib.sha256()
    for rel_path, mtime_ns, size in entries:
        h.update(f"{rel_path}:{mtime_ns}:{size}\n".encode("utf-8"))
    return h.hexdigest()[:8]


def collect_code_revision(base_dir: Path) -> tuple[tuple, tuple, tuple]:
    """UI, 서버(api/core/config/server), 데스크톱 런처 파일 상태를 각각 수집합니다."""
    ui_dir = base_dir / "ui"
    ui_paths = ui_dir.rglob("*") if ui_dir.is_dir() else ()
    server_paths: list[Path] = [base_dir / name for name in ("server.py", "config.py")]
    for folder in ("api", "core"):
        folder_path = base_dir / folder
        if folder_path.is_dir():
            server_paths.extend(folder_path.rglob("*.py"))
    launcher_paths = [base_dir / name for name in ("desktop_app.py", "console_launcher.py")]

    return (
        _scan_bucket(base_dir, ui_paths, _UI_SUFFIXES),
        _scan_bucket(base_dir, server_paths, _PY_SUFFIXES),
        _scan_bucket(base_dir, launcher_paths, _PY_SUFFIXES),
    )


def summarize_code_revision(rev: tuple[tuple, tuple, tuple]) -> dict[str, str]:
    """수집된 코드 리비전 튜플을 UI·디버그용 짧은 해시 문자열 사전으로 변환합니다."""
    ui_entries, server_entries, launcher_entries = rev
    return {
        "ui_rev": _digest_bucket(ui_entries),
        "server_rev": _digest_bucket(server_entries),
        "launcher_rev": _digest_bucket(launcher_entries),
    }
