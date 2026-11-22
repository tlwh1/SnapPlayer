"""Content identity for uploaded/dropped media; filenames and sizes only select candidates."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from typing import Iterable, Optional, Sequence


_DEFAULT_SAMPLE_BYTES = 65536
_SKIP_SCAN_DIR_NAMES = {
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "$recycle.bin",
    "system volume information",
    "recovery",
    "appdata",
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
}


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


def file_sample_sha256(path: Path, sample_bytes: int = _DEFAULT_SAMPLE_BYTES) -> str:
    """대용량 미디어 파일의 앞·중간·끝 샘플 바이트만으로 고속 SHA-256 지문을 계산합니다."""
    chunk_len = max(4096, int(sample_bytes or _DEFAULT_SAMPLE_BYTES))
    before = path.stat()
    size = int(before.st_size)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        if size <= chunk_len * 3:
            while buf := stream.read(chunk_len):
                digest.update(buf)
        else:
            digest.update(stream.read(chunk_len))
            mid_offset = max(0, (size - chunk_len) // 2)
            stream.seek(mid_offset)
            digest.update(stream.read(chunk_len))
            tail_offset = max(0, size - chunk_len)
            stream.seek(tail_offset)
            digest.update(stream.read(chunk_len))
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise OSError("File changed while sampling its contents")
    return digest.hexdigest()


def _matches_sample(candidate: Path, expected_size: int, sample_sha256: str, sample_bytes: int) -> bool:
    try:
        if not candidate.is_file():
            return False
        if candidate.stat().st_size != expected_size:
            return False
        return file_sample_sha256(candidate, sample_bytes=sample_bytes) == sample_sha256
    except OSError:
        return False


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


def get_open_explorer_locations(timeout_sec: float = 1.8) -> tuple[list[Path], list[Path]]:
    """현재 열려 있는 Windows 파일 탐색기 창의 선택 파일과 폴더 경로를 UTF-8로 조회합니다."""
    if sys.platform != "win32":
        return ([], [])
    ps_script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "$OutputEncoding=[System.Text.Encoding]::UTF8;"
        "$s=@();$f=@();"
        "foreach($w in (New-Object -ComObject Shell.Application).Windows()){"
        "$doc=$w.Document;if(-not $doc){continue};"
        "foreach($it in $doc.SelectedItems()){if($it.Path){$s+=$it.Path}};"
        "$fp=$doc.Folder.Self.Path;if($fp){$f+=$fp}"
        "}"
        "@{selected=$s;folders=$f}|ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            timeout=timeout_sec,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 or not proc.stdout:
            return ([], [])
        raw_text = ""
        for enc in ("utf-8-sig", "utf-8", "cp949", "mbcs"):
            try:
                raw_text = proc.stdout.decode(enc).strip()
                break
            except UnicodeDecodeError:
                continue
        if not raw_text:
            raw_text = proc.stdout.decode("utf-8", errors="replace").strip()
        if not raw_text:
            return ([], [])
        import json

        payload = json.loads(raw_text)
        raw_sel = payload.get("selected") or []
        raw_dirs = payload.get("folders") or []
        if isinstance(raw_sel, str):
            raw_sel = [raw_sel]
        if isinstance(raw_dirs, str):
            raw_dirs = [raw_dirs]
        return (
            [Path(p) for p in raw_sel if isinstance(p, str) and p.strip()],
            [Path(p) for p in raw_dirs if isinstance(p, str) and p.strip()],
        )
    except Exception:
        return ([], [])


def _iter_default_media_roots(workspace_dir: Optional[Path] = None) -> list[Path]:
    home = Path.home()
    roots: list[Path] = []
    if workspace_dir is not None:
        roots.append(workspace_dir / "downloads")
    for sub in ("Downloads", "Videos", "Desktop", "Documents"):
        roots.append(home / sub)
    for env_key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        val = os.environ.get(env_key, "").strip()
        if val:
            od = Path(val)
            for sub in ("Downloads", "Desktop", "Videos", "Documents"):
                roots.append(od / sub)
    return roots


def _dedupe_existing_dirs(candidates: Iterable[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for d in candidates:
        try:
            key = os.path.normcase(str(d))
            if key in seen or not d.is_dir():
                continue
            seen.add(key)
            out.append(d)
        except OSError:
            continue
    return out


def _list_drive_roots() -> list[Path]:
    if sys.platform != "win32":
        return []
    out: list[Path] = []
    for letter in "DEFGHIJKLMNOPQRSTUVWXYZC":
        root = Path(f"{letter}:\\")
        try:
            if root.is_dir():
                out.append(root)
        except OSError:
            continue
    return out


def _search_folders_bfs(
    start_dirs: Sequence[Path],
    safe_name: str,
    size: int,
    sample_sha256: str,
    *,
    sample_bytes: int,
    max_depth: int,
    deadline: float,
    visited: set[str],
) -> Optional[Path]:
    name_low = safe_name.lower()
    queue: deque[tuple[Path, int]] = deque((d, 0) for d in start_dirs)
    while queue and time.monotonic() < deadline:
        cur_dir, depth = queue.popleft()
        dir_key = os.path.normcase(str(cur_dir))
        if dir_key in visited:
            continue
        visited.add(dir_key)
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    if time.monotonic() >= deadline:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if depth < max_depth and entry.name.lower() not in _SKIP_SCAN_DIR_NAMES:
                                queue.append((Path(entry.path), depth + 1))
                        elif entry.name.lower() == name_low and entry.is_file(follow_symlinks=False):
                            cand = Path(entry.path)
                            if _matches_sample(cand, size, sample_sha256, sample_bytes):
                                return cand.resolve()
                    except OSError:
                        continue
        except OSError:
            continue
    return None


def resolve_local_media_batch(
    items: Sequence[dict],
    *,
    hint_paths: Sequence[str] = (),
    workspace_dir: Optional[Path] = None,
    explorer_lookup_fn=None,
    time_budget_sec: float = 2.5,
) -> list[Optional[Path]]:
    """드래그&드롭된 로컬 미디어의 실제 원본 경로를 파일 복사 없이 고속 샘플 SHA-256으로 검증·탐색합니다."""
    if not items:
        return []

    lookup_fn = explorer_lookup_fn or get_open_explorer_locations
    selected_paths, explorer_dirs = lookup_fn()

    hint_dirs: list[Path] = []
    direct_hints: list[Path] = []
    for raw in hint_paths:
        s = str(raw or "").strip()
        if not s or s.startswith(("http://", "https://")):
            continue
        p = Path(s)
        try:
            if p.is_file():
                direct_hints.append(p)
                hint_dirs.append(p.parent)
            elif p.is_dir():
                hint_dirs.append(p)
        except OSError:
            continue

    prioritized_dirs = _dedupe_existing_dirs(
        [
            *explorer_dirs,
            *hint_dirs,
            *_iter_default_media_roots(workspace_dir),
        ]
    )

    results: list[Optional[Path]] = []
    for item in items:
        safe_name = Path(str(item.get("filename") or "")).name
        size = int(item.get("size") or -1)
        sample_sha256 = str(item.get("sample_sha256") or "").strip().lower()
        sample_bytes = int(item.get("sample_bytes") or _DEFAULT_SAMPLE_BYTES)
        direct_raw = str(item.get("direct_path") or "").strip()
        if not safe_name or size < 0 or len(sample_sha256) != 64:
            results.append(None)
            continue

        found: Optional[Path] = None
        # 1. 직접 전달된 로컬 경로(file:/// URI 등) 즉시 검증
        if direct_raw:
            cand = Path(direct_raw)
            if _matches_sample(cand, size, sample_sha256, sample_bytes):
                found = cand.resolve()

        # 2. 열려있는 탐색기 선택 항목 + 힌트 파일 즉시 검증
        if found is None:
            for cand in (*selected_paths, *direct_hints):
                if cand.name.lower() == safe_name.lower() and _matches_sample(cand, size, sample_sha256, sample_bytes):
                    found = cand.resolve()
                    break

        # 3. 열려있는 탐색기 폴더 · 최근 영상 폴더 · 사용자 미디어 폴더 직계 확인
        if found is None:
            for folder in prioritized_dirs:
                cand = folder / safe_name
                if _matches_sample(cand, size, sample_sha256, sample_bytes):
                    found = cand.resolve()
                    break

        # 4. 하위 폴더(깊이 2) 및 로컬 드라이브 루트(시간 제한 내) 제한 탐색
        if found is None:
            deadline = time.monotonic() + max(0.2, float(time_budget_sec))
            visited: set[str] = set()
            found = _search_folders_bfs(
                prioritized_dirs,
                safe_name,
                size,
                sample_sha256,
                sample_bytes=sample_bytes,
                max_depth=2,
                deadline=deadline,
                visited=visited,
            )
            if found is None and time.monotonic() < deadline:
                drive_roots = _dedupe_existing_dirs(_list_drive_roots())
                found = _search_folders_bfs(
                    drive_roots,
                    safe_name,
                    size,
                    sample_sha256,
                    sample_bytes=sample_bytes,
                    max_depth=3,
                    deadline=deadline,
                    visited=visited,
                )

        results.append(found)

    return results

