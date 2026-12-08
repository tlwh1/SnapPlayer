"""로컬 영상용 키프레임 스킵(-skip_frame nokey) 타일 스프라이트 스토리보드 생성 및 캐시 관리."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from core.logger import get_logger


logger = get_logger("substream.storyboard")

_KEY_RE = re.compile(r"^[a-f0-9]{16,32}$")
_AUDIO_ONLY_EXTS = frozenset({".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac", ".opus"})
_DEFAULT_COLS = 5
_DEFAULT_ROWS = 5
_DEFAULT_CELL_WIDTH = 176
_DEFAULT_CELL_HEIGHT = 132


def _read_jpeg_dimensions(data: bytes) -> tuple[int, int]:
    """JPEG 바이트 헤더(SOF)에서 이미지 너비·높이를 stdlib만으로 안전하게 읽습니다."""
    if not data.startswith(b"\xff\xd8"):
        return 0, 0
    idx = 2
    size = len(data)
    sof_markers = {
        0xC0, 0xC1, 0xC2, 0xC3,
        0xC5, 0xC6, 0xC7,
        0xC9, 0xCA, 0xCB,
        0xCD, 0xCE, 0xCF,
    }
    while idx + 4 <= size:
        if data[idx] != 0xFF:
            idx += 1
            continue
        while idx < size and data[idx] == 0xFF:
            idx += 1
        if idx >= size:
            break
        marker = data[idx]
        idx += 1
        if marker in {0xD8, 0xD9, 0x01} or (0xD0 <= marker <= 0xD7):
            continue
        if marker == 0xDA:
            break
        if idx + 2 > size:
            break
        seg_len = struct.unpack(">H", data[idx:idx + 2])[0]
        if seg_len < 2 or idx + seg_len > size:
            break
        if marker in sof_markers and seg_len >= 7:
            height, width = struct.unpack(">HH", data[idx + 3:idx + 7])
            return int(width), int(height)
        idx += seg_len
    return 0, 0


def compute_storyboard_sampling(duration_sec: float) -> tuple[int, float]:
    """영상 길이에 맞춰 과도한 I/O 없이 부드러운 탐색이 가능한 목표 프레임 수·FPS를 계산합니다."""
    dur = max(0.0, float(duration_sec or 0.0))
    if dur <= 0.0:
        return 0, 0.0
    if dur <= 25.0:
        target_frames = max(4, min(25, int(round(dur))))
    elif dur <= 150.0:
        target_frames = max(15, int(round(dur / 2.0)))
    elif dur <= 900.0:
        target_frames = max(50, min(125, int(round(dur / 5.0))))
    else:
        target_frames = 150
    return target_frames, target_frames / dur


class LocalStoryboardService:
    """로컬 영상의 탐색바 미니썸네일 시트 생성·디스크 캐시·중복 작업 억제 서비스."""

    def __init__(
        self,
        cache_dir: Path,
        *,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
        max_cache_bytes: int = 256 * 1024 * 1024,
        timeout_sec: float = 45.0,
    ) -> None:
        self._cache_dir = Path(cache_dir)
        self._ffmpeg_bin = str(ffmpeg_bin or "ffmpeg")
        self._ffprobe_bin = str(ffprobe_bin or "ffprobe")
        self._max_cache_bytes = max(32 * 1024 * 1024, int(max_cache_bytes))
        self._timeout_sec = max(10.0, float(timeout_sec))
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="snap-storyboard")
        self._closed = False

    def shutdown(self) -> None:
        """종료 시 신규 생성을 막고 백그라운드 풀을 안전하게 해제합니다."""
        with self._lock:
            self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def build_cache_key(path: Path) -> Optional[str]:
        try:
            st = path.stat()
        except OSError:
            return None
        raw = f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}|sb-v1"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _entry_dir(self, key: str) -> Path:
        return self._cache_dir / key

    def _load_ready_manifest(self, key: str) -> Optional[dict[str, Any]]:
        edir = self._entry_dir(key)
        manifest_path = edir / "manifest.json"
        if not manifest_path.is_file():
            return None
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        sheets = manifest.get("sheets") or []
        if not sheets:
            return None
        for idx, _sheet in enumerate(sheets):
            if not (edir / f"sheet_{idx:03d}.jpg").is_file():
                return None
        try:
            now = time.time()
            os.utime(manifest_path, (now, now))
        except OSError:
            pass
        return manifest

    def _public_response(self, key: str, manifest: dict[str, Any]) -> dict[str, Any]:
        public_sheets: list[dict[str, Any]] = []
        for idx, sheet in enumerate(manifest.get("sheets") or []):
            public_sheets.append(
                {
                    "url": f"/api/media/local-storyboard-sheet?key={key}&sheet={idx}",
                    "cols": int(sheet.get("cols") or _DEFAULT_COLS),
                    "rows": int(sheet.get("rows") or _DEFAULT_ROWS),
                    "count": int(sheet.get("count") or 1),
                    "start_sec": float(sheet.get("start_sec") or 0.0),
                    "end_sec": float(sheet.get("end_sec") or 0.0),
                }
            )
        return {
            "kind": "local",
            "status": "ready",
            "frame_width": int(manifest.get("frame_width") or _DEFAULT_CELL_WIDTH),
            "frame_height": int(manifest.get("frame_height") or 99),
            "sheets": public_sheets,
        }

    def get_or_start(self, path: Path, *, duration_sec: float = 0.0) -> dict[str, Any]:
        """캐시된 로컬 스토리보드를 즉시 반환하거나 백그라운드 1패스 생성을 스케줄링합니다."""
        resolved = path.resolve()
        if not resolved.is_file() or resolved.suffix.lower() in _AUDIO_ONLY_EXTS:
            return {"kind": "local", "status": "unavailable", "sheets": []}

        key = self.build_cache_key(resolved)
        if not key:
            return {"kind": "local", "status": "unavailable", "sheets": []}

        cached = self._load_ready_manifest(key)
        if cached is not None:
            return self._public_response(key, cached)

        with self._lock:
            cached = self._load_ready_manifest(key)
            if cached is not None:
                return self._public_response(key, cached)
            job = self._jobs.get(key)
            if job is not None:
                status = job.get("status", "generating")
                if status == "error":
                    return {"kind": "local", "status": "unavailable", "sheets": []}
                return {"kind": "local", "status": "generating", "sheets": []}
            if self._closed:
                return {"kind": "local", "status": "unavailable", "sheets": []}
            self._jobs[key] = {"status": "generating"}
            self._executor.submit(self._generate_job, key, resolved, float(duration_sec or 0.0))

        return {"kind": "local", "status": "generating", "sheets": []}

    def get_sheet_path(self, key: str, sheet_idx: int) -> Optional[Path]:
        """키·인덱스를 검증한 뒤 로컬 스토리보드 JPEG 시트 경로를 반환합니다."""
        if not _KEY_RE.match(str(key or "")) or sheet_idx < 0 or sheet_idx > 200:
            return None
        p = self._entry_dir(key) / f"sheet_{sheet_idx:03d}.jpg"
        return p if p.is_file() else None

    def _probe_duration(self, path: Path) -> float:
        try:
            proc = subprocess.run(
                [
                    self._ffprobe_bin,
                    "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                val = float((proc.stdout or "").strip() or 0.0)
                if val > 0.0:
                    return val
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        return 0.0

    def _run_ffmpeg_tiles(self, path: Path, out_pattern: Path, target_fps: float, *, skip_non_key: bool) -> bool:
        vf = (
            f"fps={target_fps:.6f},"
            f"scale={_DEFAULT_CELL_WIDTH}:{_DEFAULT_CELL_HEIGHT}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"setsar=1,tile={_DEFAULT_COLS}x{_DEFAULT_ROWS}:padding=0:margin=0"
        )

        def _build_cmd(sync_flag: str) -> list[str]:
            cmd = [self._ffmpeg_bin, "-y", "-nostdin", "-v", "error"]
            if skip_non_key:
                cmd.extend(["-skip_frame", "nokey"])
            cmd.extend([
                "-protocol_whitelist", "file",
                "-i", str(path),
                "-map", "0:V:0",
                "-an", "-sn", "-dn",
                "-threads", "2",
                "-vf", vf,
                "-start_number", "0",
                sync_flag, "vfr",
                "-q:v", "5",
                str(out_pattern),
            ])
            return cmd

        try:
            proc = subprocess.run(
                _build_cmd("-fps_mode"),
                capture_output=True,
                timeout=self._timeout_sec,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0:
                err_txt = (proc.stderr or b"").decode("utf-8", errors="replace")
                if "fps_mode" in err_txt and "unrecognized" in err_txt.lower():
                    proc = subprocess.run(
                        _build_cmd("-vsync"),
                        capture_output=True,
                        timeout=self._timeout_sec,
                        check=False,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    err_txt = (proc.stderr or b"").decode("utf-8", errors="replace")
                if proc.returncode != 0:
                    logger.debug("로컬 스토리보드 ffmpeg 실패(%s, rc=%s): %s", path.name, proc.returncode, err_txt.strip())
            return proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _generate_job(self, key: str, path: Path, duration_sec: float) -> None:
        final_dir = self._entry_dir(key)
        tmp_dir = self._cache_dir / f".tmp_{key}_{threading.get_ident()}"
        try:
            dur = duration_sec if duration_sec > 0.0 else self._probe_duration(path)
            _target_frames, target_fps = compute_storyboard_sampling(dur)
            if dur <= 0.0 or target_fps <= 0.0:
                with self._lock:
                    self._jobs[key] = {"status": "error"}
                return

            self._cache_dir.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(tmp_dir, ignore_errors=True)
            tmp_dir.mkdir(parents=True, exist_ok=True)
            out_pattern = tmp_dir / "sheet_%03d.jpg"

            ok = self._run_ffmpeg_tiles(path, out_pattern, target_fps, skip_non_key=True)
            generated = sorted(tmp_dir.glob("sheet_*.jpg"))
            if (not ok or not generated) and not self._closed:
                for p in generated:
                    p.unlink(missing_ok=True)
                ok = self._run_ffmpeg_tiles(path, out_pattern, target_fps, skip_non_key=False)
                generated = sorted(tmp_dir.glob("sheet_*.jpg"))

            if not ok or not generated:
                with self._lock:
                    self._jobs[key] = {"status": "error"}
                return

            sheet_w, sheet_h = _read_jpeg_dimensions(generated[0].read_bytes())
            if sheet_w <= 0 or sheet_h <= 0:
                with self._lock:
                    self._jobs[key] = {"status": "error"}
                return
            frame_w = max(2, sheet_w // _DEFAULT_COLS)
            frame_h = max(2, sheet_h // _DEFAULT_ROWS)

            capacity = _DEFAULT_COLS * _DEFAULT_ROWS
            sheet_span = capacity / target_fps
            sheets: list[dict[str, Any]] = []
            for idx in range(len(generated)):
                start_sec = round(idx * sheet_span, 4)
                if idx == len(generated) - 1:
                    end_sec = round(max(start_sec + (1.0 / target_fps), dur), 4)
                    remaining = max(0.0, end_sec - start_sec)
                    count = max(1, min(capacity, int(round(remaining * target_fps))))
                else:
                    end_sec = round(min(dur, (idx + 1) * sheet_span), 4)
                    count = capacity
                sheets.append(
                    {
                        "cols": _DEFAULT_COLS,
                        "rows": _DEFAULT_ROWS,
                        "count": count,
                        "start_sec": start_sec,
                        "end_sec": end_sec,
                    }
                )

            manifest = {
                "frame_width": frame_w,
                "frame_height": frame_h,
                "sheets": sheets,
            }
            (tmp_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            shutil.rmtree(final_dir, ignore_errors=True)
            tmp_dir.replace(final_dir)
            self._prune_cache_if_needed(keep_key=key)
            with self._lock:
                self._jobs.pop(key, None)
        except Exception as exc:
            logger.debug("로컬 스토리보드 생성 생략(%s): %s", path.name, exc)
            with self._lock:
                self._jobs[key] = {"status": "error"}
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def _prune_cache_if_needed(self, *, keep_key: str) -> None:
        if not self._cache_dir.is_dir():
            return
        entries: list[tuple[float, int, Path]] = []
        total = 0
        for child in self._cache_dir.iterdir():
            if not child.is_dir() or child.name.startswith(".tmp_"):
                continue
            try:
                files = [f for f in child.iterdir() if f.is_file()]
                size = sum(f.stat().st_size for f in files)
                manifest = child / "manifest.json"
                mtime = manifest.stat().st_mtime if manifest.is_file() else child.stat().st_mtime
                total += size
                if child.name != keep_key:
                    entries.append((mtime, size, child))
            except OSError:
                continue
        if total <= self._max_cache_bytes:
            return
        entries.sort(key=lambda item: item[0])
        for _mtime, size, child in entries:
            shutil.rmtree(child, ignore_errors=True)
            total -= size
            if total <= self._max_cache_bytes:
                break
