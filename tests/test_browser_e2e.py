"""실제 Chromium(Edge/Chrome) CDP + 합성 FFmpeg MP4 기반 Core Player E2E 스모크 테스트."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest


ROOT_DIR = Path(__file__).resolve().parent.parent
SMOKE_SCRIPT = ROOT_DIR / "scripts" / "browser_e2e_smoke.mjs"


def _find_browser() -> str | None:
    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        ]
    else:
        candidates = [
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
            Path("/usr/bin/microsoft-edge"),
        ]
    for path in candidates:
        if path and path.is_file():
            return str(path)
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_real_browser_core_player_e2e_and_3000_row_feed(tmp_path: Path) -> None:
    """실제 Chromium 헤드리스에서 로컬 MP4·SRT 열기, 오버레이·키보드 탐색, Explore ESC 및 3,000행 피드 렌더를 검증한다."""
    browser = _find_browser()
    ffmpeg = shutil.which("ffmpeg")
    node = shutil.which("node")
    if not browser or not ffmpeg or not node:
        pytest.skip(f"필수 바이너리 부재: browser={browser}, ffmpeg={ffmpeg}, node={node}")

    media_path = tmp_path / "synthetic_e2e.mp4"
    srt_path = tmp_path / "synthetic_e2e.ko.srt"
    srt_path.write_text(
        "1\n00:00:00,500 --> 00:00:04,000\n안녕하세요 E2E 자막 첫 줄\n\n"
        "2\n00:00:05,000 --> 00:00:09,500\n두 번째 구간 자막 표시\n",
        encoding="utf-8",
    )

    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x161820:s=640x360:d=10:r=10",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=16000:cl=mono",
            "-t",
            "10",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(media_path),
        ],
        check=True,
        timeout=30,
    )

    port = _free_port()
    data_root = tmp_path / "e2e_data_root"
    env = os.environ.copy()
    env["HF_HUB_OFFLINE"] = "1"
    env["SNAPPLAYER_NO_BROWSER"] = "1"
    env["SNAPPLAYER_HOST"] = "127.0.0.1"
    env["SNAPPLAYER_PORT"] = str(port)
    env["SNAPPLAYER_DATA_DIR"] = str(data_root)

    server_cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "server:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    srv_proc = subprocess.Popen(
        server_cmd,
        cwd=str(ROOT_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        base_url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 20.0
        ready = False
        while time.monotonic() < deadline:
            if srv_proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"{base_url}/api/health", timeout=0.5) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except OSError:
                time.sleep(0.1)
        assert ready, f"테스트 서버 기동 실패 (returncode={srv_proc.poll()})"

        proc = subprocess.run(
            [
                node,
                str(SMOKE_SCRIPT),
                "--url",
                base_url,
                "--media",
                str(media_path),
                "--srt",
                str(srt_path),
                "--browser",
                browser,
                "--profile",
                str(tmp_path / "browser_profile"),
            ],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        summary = json.loads(proc.stdout.strip().splitlines()[-1])
        assert summary["ok"] is True
        assert summary["subtitleSegmentsLoaded"] >= 2
        assert summary["seekedTimeSec"] >= 5.0
        assert summary["exploreKeyboardVerified"] is True
        assert summary["transcript3000Rows"]["count"] == 3000
        print("CHROMIUM_E2E_SUMMARY:", json.dumps(summary, ensure_ascii=False))
        assert summary["transcript3000Rows"]["elapsedMs"] < 3000.0
    finally:
        srv_proc.terminate()
        try:
            srv_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv_proc.kill()
