"""P4-D 동일 조건(동일 16kHz 음원·18+30s 청크·동일 평가 구간) 일본어 청크 경계 Before/After 검증 스크립트."""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import psutil

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "docs" / "reports" / "p4b-p31-p4c-2026-11-25"))

import eval_p4c_offline as p4c  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent
P4C_JSON = ROOT / "docs" / "reports" / "p4b-p31-p4c-2026-11-25" / "p4c_offline_results.json"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    p4c_prev = json.loads(P4C_JSON.read_text(encoding="utf-8")) if P4C_JSON.exists() else {}
    prev_by_vid = {x["videoId"]: x for x in p4c_prev.get("p4bBeforeAfter", [])}

    datasets = [
        {"videoId": "3qJXDMMXUpI", "wav": p4c.P4A_DIAG_DIR / "3qJXDMMXUpI_full16k.wav", "maxEndSec": 108.0},
        {"videoId": "GZRCpEGmhS0", "wav": p4c.P4A_DIAG_DIR / "GZRCpEGmhS0_180s_16k.wav", "maxEndSec": 180.0},
        {"videoId": "YNEe6ld_vnk", "wav": p4c.P4A_DIAG_DIR / "YNEe6ld_vnk_180s_16k.wav", "maxEndSec": 180.0},
    ]

    psutil.cpu_percent(interval=None)
    t_start = time.perf_counter()
    results = []
    for ds in datasets:
        vid = ds["videoId"]
        wav = ds["wav"]
        if not wav.exists():
            continue
        t0 = time.perf_counter()
        live_res = p4c.run_live_chunked_trace_with_probs(wav, vid, max_end_sec=ds["maxEndSec"])
        elapsed_sec = round(time.perf_counter() - t0, 2)
        segs = live_res["segments"]
        post_boundary = p4c.check_boundary_issues(segs)
        prev_row = prev_by_vid.get(vid, {})
        results.append(
            {
                "videoId": vid,
                "durationAnalyzedSec": live_res["durationAnalyzedSec"],
                "elapsedSec": elapsed_sec,
                "preP4BBoundary": prev_row.get("preP4BCounts"),
                "postP4BOnlyBoundary": prev_row.get("postP4BBoundary"),
                "postP4DBoundary": post_boundary,
                "spotChecks": [
                    {"start": s["start"], "end": s["end"], "text": s["text"]}
                    for s in segs
                    if any(k in s["text"] for k in ("一人", "データベース", "意味か", "血液", "堀本さん"))
                ],
                "concatCharCount": sum(len((s["text"] or "").strip()) for s in segs),
            }
        )

    shutil.rmtree(p4c.TMP_DIR, ignore_errors=True)
    proc = psutil.Process(os.getpid())
    payload = {
        "totalElapsedSec": round(time.perf_counter() - t_start, 2),
        "rssMb": round(proc.memory_info().rss / (1024 * 1024), 1),
        "videos": results,
    }
    out_path = OUT_DIR / "p4d_boundary_comparison.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {out_path}")
    for row in results:
        print(
            f"[P4-D] {row['videoId']} ({row['durationAnalyzedSec']}s): "
            f"anomalies={row['postP4DBoundary']['totalBoundaryAnomalies']} "
            f"kanji={len(row['postP4DBoundary']['kanjiAdjacentLowGapSplits'])} "
            f"smallKana={len(row['postP4DBoundary']['smallKanaLeadingSplits'])} "
            f"kata={len(row['postP4DBoundary']['katakanaInternalSplits'])}"
        )


if __name__ == "__main__":
    main()
