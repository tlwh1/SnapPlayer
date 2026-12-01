"""SnapPlayer 배포 환경 필수 외부 바이너리(yt-dlp, ffmpeg/ffprobe) 자동 점검·설치 스크립트."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

YTDLP_RELEASE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
FFMPEG_RELEASE_ZIP_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"


def _download_file(url: str, dest: Path, timeout_sec: float = 180.0) -> None:
    """HTTP 리다이렉트를 따라가며 원자적 임시 파일로 다운로드한 뒤 대상 경로로 교체합니다."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "SnapPlayer-Setup/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp, tmp_path.open("wb") as fp:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                fp.write(chunk)
        tmp_path.replace(dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def ensure_yt_dlp(runtime_bin: Path, *, force: bool = False) -> dict[str, Any]:
    """`data/runtime/bin/yt-dlp.exe` 또는 PATH상의 yt-dlp 존재를 보장합니다."""
    local_bin = runtime_bin / "yt-dlp.exe"
    if not force and local_bin.is_file():
        return {"status": "ready", "path": str(local_bin), "source": "local"}
    system_hit = shutil.which("yt-dlp") or shutil.which("yt-dlp.exe")
    if not force and system_hit:
        return {"status": "ready", "path": str(system_hit), "source": "system_path"}
    if sys.platform != "win32":
        return {"status": "missing", "path": "", "source": "unsupported_os"}
    print(f"[SnapPlayer Setup] yt-dlp.exe 다운로드 중 -> {local_bin}", flush=True)
    _download_file(YTDLP_RELEASE_URL, local_bin)
    return {"status": "installed", "path": str(local_bin), "source": "github_release"}


def ensure_ffmpeg(runtime_bin: Path, *, force: bool = False) -> dict[str, Any]:
    """`data/runtime/bin/ffmpeg.exe` + `ffprobe.exe` 또는 PATH상의 FFmpeg 존재를 보장합니다."""
    local_ffmpeg = runtime_bin / "ffmpeg.exe"
    local_ffprobe = runtime_bin / "ffprobe.exe"
    if not force and local_ffmpeg.is_file() and local_ffprobe.is_file():
        return {"status": "ready", "ffmpeg": str(local_ffmpeg), "ffprobe": str(local_ffprobe), "source": "local"}

    sys_ffmpeg = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    sys_ffprobe = shutil.which("ffprobe") or shutil.which("ffprobe.exe")
    if not force and sys_ffmpeg and sys_ffprobe:
        return {"status": "ready", "ffmpeg": str(sys_ffmpeg), "ffprobe": str(sys_ffprobe), "source": "system_path"}

    if sys.platform != "win32":
        return {"status": "missing", "ffmpeg": "", "ffprobe": "", "source": "unsupported_os"}

    zip_path = runtime_bin / "ffmpeg-release-essentials.zip"
    print(f"[SnapPlayer Setup] FFmpeg/FFprobe 다운로드 중 -> {runtime_bin}", flush=True)
    _download_file(FFMPEG_RELEASE_ZIP_URL, zip_path, timeout_sec=300.0)
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.namelist():
                base = Path(member).name.lower()
                if base in {"ffmpeg.exe", "ffprobe.exe"}:
                    target = runtime_bin / base
                    tmp = target.with_suffix(".exe.part")
                    with zf.open(member) as src, tmp.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    tmp.replace(target)
    finally:
        zip_path.unlink(missing_ok=True)

    if not (local_ffmpeg.is_file() and local_ffprobe.is_file()):
        raise RuntimeError("FFmpeg 압축 해제 후 ffmpeg.exe / ffprobe.exe를 찾지 못했습니다.")
    return {"status": "installed", "ffmpeg": str(local_ffmpeg), "ffprobe": str(local_ffprobe), "source": "gyan_release"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SnapPlayer 필수 외부 런타임 도구 점검/설치")
    parser.add_argument("--data-dir", type=Path, default=None, help="데이터 디렉터리 (기본: config.DATA_DIR)")
    parser.add_argument("--check", action="store_true", help="다운로드 없이 현재 상태만 점검")
    parser.add_argument("--force", action="store_true", help="로컬 runtime/bin에 강제 재설치")
    parser.add_argument("--skip-ffmpeg", action="store_true", help="FFmpeg 설치 건너뛰기")
    parser.add_argument("--skip-ytdlp", action="store_true", help="yt-dlp 설치 건너뛰기")
    args = parser.parse_args(argv)

    if args.data_dir is not None:
        data_dir = args.data_dir.expanduser().resolve()
    else:
        from config import DATA_DIR

        data_dir = DATA_DIR
    runtime_bin = data_dir / "runtime" / "bin"
    runtime_bin.mkdir(parents=True, exist_ok=True)

    if args.check:
        report = {
            "runtime_bin": str(runtime_bin),
            "yt_dlp": str((runtime_bin / "yt-dlp.exe")) if (runtime_bin / "yt-dlp.exe").is_file() else (shutil.which("yt-dlp") or ""),
            "ffmpeg": str((runtime_bin / "ffmpeg.exe")) if (runtime_bin / "ffmpeg.exe").is_file() else (shutil.which("ffmpeg") or ""),
            "ffprobe": str((runtime_bin / "ffprobe.exe")) if (runtime_bin / "ffprobe.exe").is_file() else (shutil.which("ffprobe") or ""),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if all(report.values()) else 1

    result: dict[str, Any] = {"runtime_bin": str(runtime_bin)}
    if not args.skip_ytdlp:
        result["yt_dlp"] = ensure_yt_dlp(runtime_bin, force=args.force)
    if not args.skip_ffmpeg:
        result["ffmpeg"] = ensure_ffmpeg(runtime_bin, force=args.force)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
