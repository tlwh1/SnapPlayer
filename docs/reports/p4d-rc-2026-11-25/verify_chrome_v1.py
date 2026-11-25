"""V1 실제 Chrome 브라우저 WebAudio 검증 런처."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "docs" / "reports" / "v0-p4a-2026-11-25"))

import run_v0_matrix as rv  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent
WORK_DIR = ROOT / "output" / "v1_chrome_e2e"
CDP_DRIVER = OUT_DIR / "chrome_cdp_driver.mjs"


def build_mp4_fixture(dst_mp4: Path) -> None:
    m4a = ROOT / "data" / "youtube_cache" / "XeSu9fBJ2sI_audio_139.m4a"
    dst_mp4.parent.mkdir(parents=True, exist_ok=True)
    if dst_mp4.exists() and dst_mp4.stat().st_size > 10240:
        return
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x180:r=15:d=18",
            "-i",
            str(m4a),
            "-t",
            "18",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-shortest",
            str(dst_mp4),
        ],
        check=True,
    )


def upload_fixture(base_url: str, mp4_path: Path) -> str:
    boundary = "----SnapPlayerV1Boundary"
    data = mp4_path.read_bytes()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{mp4_path.name}"\r\n'
        f"Content-Type: video/mp4\r\n\r\n"
    ).encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = Request(
        f"{base_url}/api/media/upload",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urlopen(req, timeout=30) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    from urllib.parse import quote
    return f"{base_url}/api/media/preview?path={quote(res['path'], safe='')}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    fixture_mp4 = WORK_DIR / "v1_chrome_fixture.mp4"
    build_mp4_fixture(fixture_mp4)

    proc, base_url = rv.start_isolated_server(WORK_DIR / "srv", adaptive=False, closed_loop=False)
    tmp_profile = WORK_DIR / "chrome_profile"
    out_json = OUT_DIR / "v1_chrome_results.json"
    try:
        preview_url = upload_fixture(base_url, fixture_mp4)
        subprocess.run(
            ["node", str(CDP_DRIVER), base_url, preview_url, str(out_json), str(tmp_profile)],
            cwd=str(ROOT),
            check=True,
            timeout=90,
            text=True,
        )
    finally:
        rv.stop_server(proc)
        shutil.rmtree(tmp_profile, ignore_errors=True)
        shutil.rmtree(WORK_DIR / "srv", ignore_errors=True)


if __name__ == "__main__":
    main()
