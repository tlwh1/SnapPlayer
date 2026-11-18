"""Download the single GGUF used by the SubStream Studio model experiment."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import requests


ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = Path(__file__).resolve().parent
REPO_ID = "17slever17/translate-gemma-4-sub-e2b-GGUF"
FILENAME = "translate_gemma4_sub-E2B-Q4_K_XL.gguf"
EXPECTED_BYTES = 3_184_494_816
EXPECTED_SHA256 = None  # Calculated from the downloaded bytes.
MODEL_CACHE = ROOT / "apps" / "substream-studio" / "data" / "models" / "models--17slever17--translate-gemma-4-sub-e2b-GGUF"
snapshots = sorted((MODEL_CACHE / "snapshots").glob("*"))
if not snapshots:
    raise RuntimeError(f"Hugging Face snapshot directory is missing: {MODEL_CACHE}")
target = snapshots[-1] / FILENAME
partial = target.with_suffix(target.suffix + ".part")
target.parent.mkdir(parents=True, exist_ok=True)

offset = partial.stat().st_size if partial.exists() else 0
headers = {"Range": f"bytes={offset}-"} if offset else {}
url = f"https://huggingface.co/{REPO_ID}/resolve/main/{FILENAME}"
response = requests.get(url, headers=headers, stream=True, timeout=(30, 300))
response.raise_for_status()
if offset and response.status_code != 206:
    response.close()
    partial.unlink(missing_ok=True)
    offset = 0
    response = requests.get(url, stream=True, timeout=(30, 300))
    response.raise_for_status()

total = EXPECTED_BYTES
digest = hashlib.sha256()
if offset:
    with partial.open("rb") as existing:
        for block in iter(lambda: existing.read(8 * 1024 * 1024), b""):
            digest.update(block)

mode = "ab" if offset else "wb"
last_report = 0
last_time = time.monotonic()
with response, partial.open(mode) as destination:
    for block in response.iter_content(chunk_size=8 * 1024 * 1024):
        if not block:
            continue
        destination.write(block)
        digest.update(block)
        offset += len(block)
        percent = int(offset * 100 / total)
        now = time.monotonic()
        if percent >= last_report + 5 or now - last_time >= 10:
            print(f"downloaded={offset:,}/{total:,} bytes ({percent}%)", flush=True)
            last_report = percent
            last_time = now

actual_bytes = partial.stat().st_size
if actual_bytes != EXPECTED_BYTES:
    raise RuntimeError(f"Size mismatch: expected {EXPECTED_BYTES}, got {actual_bytes}")
sha256 = digest.hexdigest()
os.replace(partial, target)
evidence = {
    "repo_id": REPO_ID,
    "filename": FILENAME,
    "bytes": actual_bytes,
    "sha256": sha256,
    "path": str(target.resolve()),
    "model_card": f"https://huggingface.co/{REPO_ID}",
}
(REPORT_DIR / "e2b-download-evidence.json").write_text(
    json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(json.dumps(evidence, ensure_ascii=False), flush=True)
