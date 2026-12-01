"""V0 계측 재검증(Smoke + Lifecycle) 및 2x2 독립 E2E 실험 러너."""

from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

import psutil

ROOT = Path(__file__).resolve().parents[3]
REPORT_DIR = Path(__file__).resolve().parent
WORK_DIR = ROOT / "output" / "v0-p4a-e2e-20261125"
PYTHON_BIN = ROOT / ".venv" / "Scripts" / "python.exe"
DRIVER_JS = REPORT_DIR / "dubber_driver.cjs"

VIDEOS = {
    "XeSu9fBJ2sI": {
        "id": "XeSu9fBJ2sI",
        "lang": "en",
        "title": "The Most Controversial Problem in Philosophy",
        "url": "https://www.youtube.com/watch?v=XeSu9fBJ2sI",
    },
    "Y681hXWwhQY": {
        "id": "Y681hXWwhQY",
        "lang": "en",
        "title": "The benefits of doing nothing | 6 Minute English",
        "url": "https://www.youtube.com/watch?v=Y681hXWwhQY",
    },
    "3qJXDMMXUpI": {
        "id": "3qJXDMMXUpI",
        "lang": "ja",
        "title": "【派遣前研修から帰国後まで】日本語パートナーズ密着インタビュー",
        "url": "https://www.youtube.com/watch?v=3qJXDMMXUpI",
    },
}

VARIANTS = {
    "A": {"label": "A_OFF_OFF", "adaptive": False, "closed_loop": False},
    "B": {"label": "B_ON_OFF", "adaptive": True, "closed_loop": False},
    "C": {"label": "C_OFF_ON", "adaptive": False, "closed_loop": True},
    "D": {"label": "D_ON_ON", "adaptive": True, "closed_loop": True},
}

TRANSLATOR_MODEL = "IndexTeam/Index-Translate-9B-GGUF"
MAX_PLAY_SEC = 65.0
EFFECTIVE_SPEED_CAP = 1.58  # core/service/tts_dubbing_service.py line 475 max_eff_speed (isochronous=False)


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
            time.sleep(0.4)
    raise RuntimeError(f"Server failed to become ready at {base_url}")


class ResourceSampler:
    """실행 중 서버 트리(uvicorn + llama-server) RAM/CPU와 GPU VRAM/Util을 주기 계측합니다."""

    def __init__(self, root_pid: int, *, include_other_llama_servers: bool = True) -> None:
        self.root_pid = root_pid
        self.include_other_llama_servers = include_other_llama_servers
        self.stop_event = threading.Event()
        self.samples: list[dict[str, float]] = []
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> dict[str, Any]:
        self.stop_event.set()
        self._thread.join(timeout=5.0)
        if not self.samples:
            return {"sampleCount": 0}
        rams = [s["ramMb"] for s in self.samples]
        cpus = [s["cpuPct"] for s in self.samples]
        vrams = [s["vramMb"] for s in self.samples if s.get("vramMb", -1) >= 0]
        gpu_utils = [s["gpuUtilPct"] for s in self.samples if s.get("gpuUtilPct", -1) >= 0]
        return {
            "sampleCount": len(self.samples),
            "peakRamMb": round(max(rams), 1),
            "avgRamMb": round(sum(rams) / len(rams), 1),
            "avgCpuPct": round(sum(cpus) / len(cpus), 1),
            "peakCpuPct": round(max(cpus), 1),
            "peakVramMb": round(max(vrams), 1) if vrams else None,
            "avgVramMb": round(sum(vrams) / len(vrams), 1) if vrams else None,
            "avgGpuUtilPct": round(sum(gpu_utils) / len(gpu_utils), 1) if gpu_utils else None,
        }

    def _run(self) -> None:
        proc_cache: dict[int, psutil.Process] = {}
        try:
            root_proc = psutil.Process(self.root_pid)
            proc_cache[self.root_pid] = root_proc
            root_proc.cpu_percent(interval=None)
        except Exception:
            return
        while not self.stop_event.is_set():
            try:
                cur_procs: list[psutil.Process] = [root_proc]
                for c in root_proc.children(recursive=True):
                    if c.pid not in proc_cache:
                        proc_cache[c.pid] = c
                        c.cpu_percent(interval=None)
                    cur_procs.append(proc_cache[c.pid])
                for p in psutil.process_iter(["name", "pid"]) if self.include_other_llama_servers else ():
                    try:
                        if "llama-server" in (p.info.get("name") or "").lower() and p.pid not in proc_cache:
                            proc_cache[p.pid] = p
                            p.cpu_percent(interval=None)
                        if p.pid in proc_cache and all(x.pid != p.pid for x in cur_procs):
                            cur_procs.append(proc_cache[p.pid])
                    except Exception:
                        pass
                ram_bytes = 0
                cpu_pct = 0.0
                for p in cur_procs:
                    try:
                        ram_bytes += p.memory_info().rss
                        cpu_pct += p.cpu_percent(interval=None)
                    except Exception:
                        pass
                vram_mb = -1.0
                gpu_util = -1.0
                try:
                    out = subprocess.check_output(
                        ["nvidia-smi", "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader,nounits"],
                        text=True,
                        timeout=3,
                    ).strip()
                    parts = [x.strip() for x in out.splitlines()[0].split(",")]
                    vram_mb = float(parts[0])
                    gpu_util = float(parts[1])
                except Exception:
                    pass
                self.samples.append(
                    {
                        "ramMb": ram_bytes / (1024 * 1024),
                        "cpuPct": cpu_pct,
                        "vramMb": vram_mb,
                        "gpuUtilPct": gpu_util,
                    }
                )
            except Exception:
                pass
            self.stop_event.wait(2.0)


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


def run_single(
    video: dict[str, str],
    variant_key: str,
    repeat_idx: int,
    order_pos: int,
    *,
    max_play_sec: float,
    lifecycle_probe: bool = False,
) -> Path:
    spec = VARIANTS[variant_key]
    suffix = "lifecycle_smoke" if lifecycle_probe else f"{spec['label']}_r{repeat_idx}"
    run_dir = WORK_DIR / f"{video['id']}_{suffix}"
    out_json = run_dir / "e2e_result.json"
    print(
        f"[RUN #{order_pos}] {video['id']} ({video['lang']}) / {spec['label']} rep={repeat_idx} "
        f"(lifecycle={lifecycle_probe})",
        flush=True,
    )
    proc, base_url = start_isolated_server(run_dir, adaptive=spec["adaptive"], closed_loop=spec["closed_loop"])
    sampler = ResourceSampler(proc.pid)
    sampler.start()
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
        cmd = ["node", str(DRIVER_JS), base_url, sid, str(out_json), str(max_play_sec)]
        if lifecycle_probe:
            cmd.append("--lifecycle-probe")
        subprocess.run(cmd, cwd=str(ROOT), check=True, timeout=int(max_play_sec + 220), text=True)
        try:
            http_json(f"{base_url}/api/player/sessions/{sid}/stop", method="POST", timeout=15)
        except Exception:
            pass
    finally:
        res_stats = sampler.stop()
        stop_server(proc)
        time.sleep(1.5)

    data = json.loads(out_json.read_text(encoding="utf-8"))
    data["video"] = video
    data["variant"] = variant_key
    data["variantLabel"] = spec["label"]
    data["repeatIdx"] = repeat_idx
    data["orderPos"] = order_pos
    data["flags"] = {
        "enable_adaptive_degradation": spec["adaptive"],
        "enable_closed_loop_dubbing": spec["closed_loop"],
        "enable_isochronous_dubbing": False,
        "effective_speed_cap": EFFECTIVE_SPEED_CAP,
    }
    data["resourceUsage"] = res_stats
    out_json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    aq = data.get("audioPlaybackQuality") or {}
    print(
        f"  <- done: ttfs={data.get('ttfsSec')}s dubReady={data.get('firstDubReadySec')}s "
        f"segs={data.get('segmentCount')} underrun={aq.get('underrunCount')} "
        f"condense={len(data.get('condenseLogs', []))} schemaErrs={len(data.get('schemaErrors', []))} "
        f"peakVram={res_stats.get('peakVramMb')}MB",
        flush=True,
    )
    return out_json


def summarize_run(path: Path) -> dict[str, Any]:
    d = json.loads(path.read_text(encoding="utf-8"))
    synths = [s for s in d.get("synthLogs", []) if s.get("status") == 200 and s.get("rawDurationSec")]
    slotted = [s for s in synths if s.get("targetDurationSec")]
    over_135 = [s for s in slotted if (s["rawDurationSec"] / s["targetDurationSec"]) >= 1.35]
    over_cap = [s for s in slotted if (s["rawDurationSec"] / s["targetDurationSec"]) > EFFECTIVE_SPEED_CAP]
    adj_over_slot = [s for s in slotted if (s.get("adjustedDurationSec") or 0) > s["targetDurationSec"] * 1.03]

    tl = d.get("telemetryTimeline", [])
    tts_bufs = [r["ttsBufferSec"] for r in tl if isinstance(r.get("ttsBufferSec"), (int, float))]
    lifecycles = sorted({r.get("lifecycle") for r in tl if r.get("lifecycle")})
    idle_states = sorted({r["server"].get("idleState") for r in tl if r.get("server") and r["server"].get("idleState")})
    last_srv = d.get("lastServerTelemetry") or {}
    dub_tel = d.get("finalDubberTelemetry") or {}
    llm_samples = [
        r["server"]["llmLastMs"]
        for r in tl
        if r.get("server") and isinstance(r["server"].get("llmLastMs"), (int, float))
    ]
    llm_sorted = sorted(llm_samples)
    llm_p50 = round(statistics.median(llm_sorted), 1) if llm_sorted else None

    condenses = d.get("condenseLogs", [])
    stderr_path = path.parent / "server.stderr.log"
    transitions = []
    if stderr_path.exists():
        for line in stderr_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "적응 제어 전이" in line:
                transitions.append(line.strip())

    # stderr 기준 정확 전이 횟수 / timeline 체류시간
    aq = d.get("audioPlaybackQuality") or {}
    tts_m = d.get("ttsMetrics") or {}
    return {
        "file": str(path),
        "videoId": d["video"]["id"],
        "lang": d["video"]["lang"],
        "variant": d["variant"],
        "variantLabel": d["variantLabel"],
        "repeatIdx": d["repeatIdx"],
        "orderPos": d["orderPos"],
        "lifecycleProbe": d.get("lifecycleProbe", False),
        "ttfsSec": d.get("ttfsSec"),
        "firstDubReadySec": d.get("firstDubReadySec"),
        "playbackStartWallSec": d.get("playbackStartWallSec"),
        "firstAudioPlayWallSec": d.get("firstAudioPlayWallSec"),
        "wallTotalSec": d.get("wallTotalSec"),
        "segmentCount": d.get("segmentCount"),
        "synthOkCount": len(synths),
        "ttsP50Ms": tts_m.get("p50Ms"),
        "ttsP95Ms": tts_m.get("p95Ms"),
        "llmP50Ms": llm_p50,
        "llmP95Ms": (last_srv.get("translate_ms") or {}).get("p95_ms"),
        "asrP95Ms": (last_srv.get("asr_ms") or {}).get("p95_ms"),
        "minTtsBufferSec": min(tts_bufs) if tts_bufs else None,
        "avgTtsBufferSec": round(sum(tts_bufs) / len(tts_bufs), 2) if tts_bufs else None,
        "maxTtsBufferSec": max(tts_bufs) if tts_bufs else None,
        "underrunCount": aq.get("underrunCount"),
        "underrunTotalSec": aq.get("underrunTotalSec"),
        "earlyCutCount": aq.get("earlyCutCount"),
        "concurrentOverlapCount": aq.get("concurrentOverlapCount"),
        "over135Ratio": round(len(over_135) / max(1, len(slotted)), 4),
        "overCapRatio": round(len(over_cap) / max(1, len(slotted)), 4),
        "adjustedOverSlotCount": len(adj_over_slot),
        "condenseAttempts": (dub_tel.get("condenseStats") or {}).get("attempts", 0),
        "condenseAccepted": (dub_tel.get("condenseStats") or {}).get("accepted", 0),
        "condenseRejected": (dub_tel.get("condenseStats") or {}).get("rejected", 0),
        "condenseCallsHttp": len(condenses),
        "adaptiveDurationsSec": (d.get("adaptiveSummary") or {}).get("durationsSec"),
        "adaptiveTransitionsLog": transitions,
        "lifecyclesObserved": lifecycles,
        "serverIdleStatesObserved": idle_states,
        "resourceUsage": d.get("resourceUsage"),
        "schemaErrors": d.get("schemaErrors", []),
        "errors": d.get("errors", []),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["smoke", "matrix", "summarize"], default="smoke")
    args = parser.parse_args()
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    if args.mode == "smoke":
        p = run_single(
            VIDEOS["XeSu9fBJ2sI"],
            "D",
            repeat_idx=0,
            order_pos=0,
            max_play_sec=MAX_PLAY_SEC,
            lifecycle_probe=True,
        )
        s = summarize_run(p)
        (REPORT_DIR / "smoke_summary.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n=== SMOKE SUMMARY ===")
        print(json.dumps(s, ensure_ascii=False, indent=2))
        if s["schemaErrors"] or len(s["lifecyclesObserved"]) < 4:
            raise SystemExit(f"Smoke validation failed: schemaErrors={s['schemaErrors']}, lifecycles={s['lifecyclesObserved']}")
        return

    if args.mode == "matrix":
        schedule: list[tuple[str, str, int]] = []
        # XeSu9fBJ2sI: 3회 교차 반복
        for rep, seq in enumerate([("A", "B", "C", "D"), ("D", "C", "B", "A"), ("B", "D", "A", "C")], start=1):
            for v in seq:
                schedule.append(("XeSu9fBJ2sI", v, rep))
        # 다화자 영어 Y681hXWwhQY: 1회 교차
        for v in ("C", "A", "D", "B"):
            schedule.append(("Y681hXWwhQY", v, 1))
        # 일본어 3qJXDMMXUpI: 1회 교차
        for v in ("D", "B", "C", "A"):
            schedule.append(("3qJXDMMXUpI", v, 1))

        paths: list[Path] = []
        for idx, (vid, vkey, rep) in enumerate(schedule, start=1):
            paths.append(run_single(VIDEOS[vid], vkey, repeat_idx=rep, order_pos=idx, max_play_sec=MAX_PLAY_SEC))
        summaries = [summarize_run(p) for p in paths]
        (REPORT_DIR / "matrix_summary.json").write_text(
            json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nCompleted {len(summaries)} matrix runs -> {REPORT_DIR / 'matrix_summary.json'}")
        return

    # summarize existing matrix outputs
    paths = sorted(WORK_DIR.glob("*_*_r*/e2e_result.json"))
    summaries = [summarize_run(p) for p in paths]
    (REPORT_DIR / "matrix_summary.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Summarized {len(summaries)} runs -> {REPORT_DIR / 'matrix_summary.json'}")


if __name__ == "__main__":
    main()
