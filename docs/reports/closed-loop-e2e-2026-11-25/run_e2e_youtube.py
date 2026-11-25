"""임의의 유튜브 영상 2편(영·일) 대상 Phase 1/2/3 실전 E2E A/B 테스트 러너."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[3]
REPORT_DIR = Path(__file__).resolve().parent
WORK_DIR = ROOT / "output" / "youtube-live-e2e-20261125"
PYTHON_BIN = ROOT / ".venv" / "Scripts" / "python.exe"
DRIVER_JS = REPORT_DIR / "dubber_driver.cjs"

VIDEOS = [
    {
        "id": "XeSu9fBJ2sI",
        "lang": "en",
        "title": "The Most Controversial Problem in Philosophy",
        "url": "https://www.youtube.com/watch?v=XeSu9fBJ2sI",
    },
    {
        "id": "3qJXDMMXUpI",
        "lang": "ja",
        "title": "【派遣前研修から帰国後まで】日本語パートナーズ密着インタビュー「最大の収穫はたくさんの人との出会い」（インドネシア派遣）",
        "url": "https://www.youtube.com/watch?v=3qJXDMMXUpI",
    },
]

MAX_PLAY_SEC = 90.0
TRANSLATOR_MODEL = "IndexTeam/Index-Translate-9B-GGUF"


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def http_json(url: str, method: str = "GET", payload: dict[str, Any] | None = None, timeout: int = 120) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = Request(url, data=body, headers=headers, method=method)
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def wait_server_ready(base_url: str, timeout_sec: float = 45.0) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            res = http_json(f"{base_url}/api/health", timeout=3)
            if res.get("status") == "ok" or res.get("ok") is True:
                return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError(f"Server failed to become ready at {base_url}")


def start_isolated_server(run_dir: Path, *, adaptive: bool, closed_loop: bool) -> tuple[subprocess.Popen[str], str]:
    run_dir.mkdir(parents=True, exist_ok=True)
    port = find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env.update(
        {
            "CACHE_DB_PATH": str(run_dir / "translation.db"),
            "SESSION_STATE_DB_PATH": str(run_dir / "sessions.db"),
            "SUMMARY_DB_PATH": str(run_dir / "summary.db"),
            "CHAPTER_DB_PATH": str(run_dir / "chapters.db"),
            "TEMP_DIR": str(run_dir / "tmp"),
            "OUTPUT_DIR": str(run_dir / "output"),
            "RUNTIME_PREFS_PATH": str(run_dir / "prefs.json"),
            "JOBS_DIR": str(run_dir / "jobs"),
            "HF_HUB_OFFLINE": "1",
            "ENABLE_ADAPTIVE_DEGRADATION": "true" if adaptive else "false",
            "ENABLE_CLOSED_LOOP_DUBBING": "true" if closed_loop else "false",
            "ENABLE_ISOCHRONOUS_DUBBING": "false",
            "PYTHONUNBUFFERED": "1",
        }
    )
    stdout_f = open(run_dir / "server.stdout.log", "w", encoding="utf-8")
    stderr_f = open(run_dir / "server.stderr.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            str(PYTHON_BIN),
            "-m",
            "uvicorn",
            "server:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT),
        env=env,
        stdout=stdout_f,
        stderr=stderr_f,
        text=True,
    )
    proc._log_files = (stdout_f, stderr_f)  # type: ignore[attr-defined]
    wait_server_ready(base_url)
    return proc, base_url


def stop_server(proc: subprocess.Popen[str]) -> None:
    try:
        proc.terminate()
        proc.wait(timeout=15)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    for fh in getattr(proc, "_log_files", ()):
        try:
            fh.close()
        except Exception:
            pass


def run_single(video: dict[str, str], variant: str, *, adaptive: bool, closed_loop: bool) -> Path:
    run_dir = WORK_DIR / f"{video['id']}_{variant}"
    out_json = run_dir / "e2e_result.json"
    print(f"[RUN] {video['id']} ({video['lang']}) / {variant} (adaptive={adaptive}, closed_loop={closed_loop})", flush=True)
    proc, base_url = start_isolated_server(run_dir, adaptive=adaptive, closed_loop=closed_loop)
    try:
        sess = http_json(
            f"{base_url}/api/player/sessions",
            method="POST",
            payload={
                "video_path": video["url"],
                "asr_preset": "accurate_v3",
                "source_lang": "auto",
                "target_lang": "ko",
                "translator_backend": "llm_local",
                "translator_model": TRANSLATOR_MODEL,
                "enable_speaker_diarization": True,
                "speaker_diarization_mode": "gender_fixed",
                "preferred_register": "auto",
                "buffer_mode": "lookahead_3m",
                "lookahead_sec": 180.0,
                "first_chunk_sec": 18.0,
                "chunk_sec": 30.0,
                "use_translation_cache": False,
                "use_saved_state": False,
                "ignore_saved_state": True,
                "ignore_sidecar_subtitles": True,
                "prefer_existing_subtitles": False,
            },
            timeout=180,
        )
        sid = sess["session_id"]
        print(f"  -> session_id={sid}, title={sess.get('media_title')}", flush=True)
        drv = subprocess.run(
            ["node", str(DRIVER_JS), base_url, sid, str(out_json), str(MAX_PLAY_SEC)],
            cwd=str(ROOT),
            check=True,
            timeout=int(MAX_PLAY_SEC + 200),
            text=True,
        )
        _ = drv
        try:
            http_json(f"{base_url}/api/player/sessions/{sid}/stop", method="POST", timeout=15)
        except Exception:
            pass
    finally:
        stop_server(proc)
        time.sleep(2.0)

    data = json.loads(out_json.read_text(encoding="utf-8"))
    data["video"] = video
    data["variant"] = variant
    data["flags"] = {"adaptive": adaptive, "closed_loop": closed_loop}
    out_json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"  <- done: ttfs={data.get('ttfsSec')}s segs={data.get('segmentCount')} "
        f"synth={len(data.get('synthLogs', []))} condense={len(data.get('condenseLogs', []))} "
        f"errors={len(data.get('errors', []))}",
        flush=True,
    )
    return out_json


def summarize_run(path: Path) -> dict[str, Any]:
    d = json.loads(path.read_text(encoding="utf-8"))
    synths = [s for s in d.get("synthLogs", []) if s.get("status") == 200 and s.get("rawDurationSec")]
    over_135_calls = [
        s for s in synths
        if s.get("targetDurationSec") and s["rawDurationSec"] / s["targetDurationSec"] >= 1.35
    ]
    tl = d.get("telemetryTimeline", [])
    stages = [
        row["server"].get("adaptiveState") or row["server"].get("stage")
        for row in tl
        if row.get("server") and (row["server"].get("adaptiveState") or row["server"].get("stage"))
    ]
    stage_counts: dict[str, int] = {}
    for st in stages:
        stage_counts[st] = stage_counts.get(st, 0) + 1
    tts_bufs = [row["ttsBufferSec"] for row in tl if isinstance(row.get("ttsBufferSec"), (int, float))]
    condenses = d.get("condenseLogs", [])
    accepted_condenses = [c for c in condenses if c.get("resp", {}).get("accepted")]
    rejected_condenses = [c for c in condenses if not c.get("resp", {}).get("accepted")]
    last_srv = d.get("lastServerTelemetry") or {}
    dub_tel = d.get("finalDubberTelemetry") or {}
    stderr_path = path.parent / "server.stderr.log"
    adaptive_transitions: list[str] = []
    if stderr_path.exists():
        for line in stderr_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "적응 제어 전이" in line:
                adaptive_transitions.append(line.strip())

    return {
        "videoId": d["video"]["id"],
        "lang": d["video"]["lang"],
        "title": d["video"]["title"],
        "variant": d["variant"],
        "detectedLanguage": d.get("detectedLanguage"),
        "ttfsSec": d.get("ttfsSec"),
        "wallTotalSec": d.get("wallTotalSec"),
        "segmentCount": d.get("segmentCount"),
        "synthCount": len(synths),
        "avgSynthMs": round(sum(s.get("synthMs") or 0 for s in synths) / max(1, len(synths)), 1),
        "over135RawCalls": len(over_135_calls),
        "avgRawSpeedRatio": round(
            sum(s["rawDurationSec"] / s["targetDurationSec"] for s in synths if s.get("targetDurationSec"))
            / max(1, sum(1 for s in synths if s.get("targetDurationSec"))),
            3,
        ),
        "condenseCalls": len(condenses),
        "condenseAcceptedBackend": len(accepted_condenses),
        "condenseRejectedBackend": len(rejected_condenses),
        "dubberCondenseStats": dub_tel.get("condenseStats"),
        "minTtsBufferSec": min(tts_bufs) if tts_bufs else None,
        "avgTtsBufferSec": round(sum(tts_bufs) / len(tts_bufs), 2) if tts_bufs else None,
        "maxTtsBufferSec": max(tts_bufs) if tts_bufs else None,
        "finalAsrBufferSec": last_srv.get("asr_buffer_sec"),
        "finalTranslationBufferSec": last_srv.get("translation_buffer_sec"),
        "finalTtsBufferSec": last_srv.get("tts_buffer_sec"),
        "finalAdaptiveState": last_srv.get("adaptive_state"),
        "finalAdaptiveReason": last_srv.get("adaptive_reason"),
        "adaptiveTransitions": adaptive_transitions,
        "stageCounts": stage_counts,
        "asrP95Ms": (last_srv.get("asr_ms") or {}).get("p95_ms"),
        "llmP95Ms": (last_srv.get("translate_ms") or {}).get("p95_ms"),
        "queueWaitP95Ms": (last_srv.get("queue_wait_ms") or {}).get("p95_ms"),
        "errors": d.get("errors", []),
    }


def main() -> None:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    summarize_only = "--summarize-only" in sys.argv
    results: list[Path] = []
    for video in VIDEOS:
        for variant, adaptive, closed_loop in (("baseline", False, False), ("treatment", True, True)):
            out_path = WORK_DIR / f"{video['id']}_{variant}" / "e2e_result.json"
            if summarize_only:
                if out_path.exists():
                    results.append(out_path)
            else:
                results.append(run_single(video, variant, adaptive=adaptive, closed_loop=closed_loop))

    summary = [summarize_run(p) for p in results]
    (REPORT_DIR / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
