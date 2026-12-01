"""V0.1 + P3.1-A/B + P4-B 통합 최소 실 E2E 및 Parakeet 영어 호환성 검증 스크립트."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "docs" / "reports" / "v0-p4a-2026-11-25"))

import run_v0_matrix as rv  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent
WORK_DIR = ROOT / "output" / "p4b-p31-minimal-e2e-20261125"
DRIVER_JS = ROOT / "docs" / "reports" / "v0-p4a-2026-11-25" / "dubber_driver.cjs"


def start_server_with_flags(
    run_dir: Path,
    *,
    adaptive: bool,
    closed_loop: bool,
    isochronous: bool,
    device: str = "cuda",
    parallel_groups: int | None = None,
) -> tuple[subprocess.Popen[str], str]:
    run_dir.mkdir(parents=True, exist_ok=True)
    port = rv.find_free_port()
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
            "ENABLE_ISOCHRONOUS_DUBBING": "true" if isochronous else "false",
            "PYTHONUNBUFFERED": "1",
        }
    )
    if device == "cpu":
        env["CUDA_VISIBLE_DEVICES"] = "-1"
    if parallel_groups is not None:
        env["LIVE_FULL_LLM_PARALLEL_GROUPS"] = str(parallel_groups)
    stdout_f = open(run_dir / "server.stdout.log", "w", encoding="utf-8")
    stderr_f = open(run_dir / "server.stderr.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            str(rv.PYTHON_BIN),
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
    try:
        rv.wait_server_ready(base_url, timeout_sec=60.0)
    except BaseException:
        rv.stop_server(proc)
        raise
    return proc, base_url


def run_e2e_case(
    name: str,
    video_id: str,
    *,
    adaptive: bool,
    closed_loop: bool,
    isochronous: bool,
    max_play_sec: float,
    local_media: Path | None = None,
    device: str = "cuda",
    parallel_groups: int | None = None,
) -> dict[str, Any]:
    video = {"path": str(local_media)} if local_media else rv.VIDEOS[video_id]
    run_dir = WORK_DIR / name
    out_json = run_dir / "e2e_result.json"
    print(f"[MIN-E2E] start {name}: vid={video_id} max_play={max_play_sec}s adaptive={adaptive} closed_loop={closed_loop} iso={isochronous}", flush=True)
    proc, base_url = start_server_with_flags(
        run_dir,
        adaptive=adaptive,
        closed_loop=closed_loop,
        isochronous=isochronous,
        device=device,
        parallel_groups=parallel_groups,
    )
    sampler = rv.ResourceSampler(proc.pid, include_other_llama_servers=local_media is None)
    sampler.start()
    try:
        sess = rv.http_json(
            f"{base_url}/api/player/sessions",
            method="POST",
            payload={
                "video_path": str(local_media) if local_media else video["url"],
                "device": device,
                "asr_backend": "parakeet_onnx" if local_media else "faster_whisper",
                "asr_preset": "english_fast" if local_media else "accurate_v3",
                "source_lang": "en" if local_media else "auto",
                "target_lang": "ko",
                "translator_backend": "llm_local",
                "translator_model": rv.TRANSLATOR_MODEL,
                "enable_speaker_diarization": local_media is None,
                "speaker_diarization_mode": "gender_fixed",
                "preferred_register": "auto",
                "buffer_mode": "lookahead_3m",
                "lookahead_sec": 45.0 if local_media else 180.0,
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
        cmd = [
            "node",
            str(DRIVER_JS),
            base_url,
            sid,
            str(out_json),
            str(max_play_sec),
            "--gate-first-dub",
        ]
        subprocess.run(cmd, cwd=str(ROOT), check=True, timeout=int(max_play_sec + 260), text=True)
        try:
            rv.http_json(f"{base_url}/api/player/sessions/{sid}/stop", method="POST", timeout=15)
        except Exception:
            pass
    finally:
        res_stats = sampler.stop()
        rv.stop_server(proc)
        time.sleep(1.5)

    data = json.loads(out_json.read_text(encoding="utf-8"))
    data["caseName"] = name
    data["device"] = device
    data["requestedParallelGroups"] = parallel_groups
    data["video"] = video
    data["flags"] = {
        "enable_adaptive_degradation": adaptive,
        "enable_closed_loop_dubbing": closed_loop,
        "enable_isochronous_dubbing": isochronous,
    }
    data["resourceUsage"] = res_stats
    out_json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    tl = data.get("telemetryTimeline", [])
    startup_rows = [
        r for r in tl
        if (r.get("server") or {}).get("serverLifecycle") == "STARTUP"
        or ((r.get("server") or {}).get("serverLifecycle") is None and r.get("lifecycle") == "STARTUP")
    ]
    startup_states = sorted({(r.get("server") or {}).get("adaptiveState") for r in startup_rows})
    all_states = sorted({(r.get("server") or {}).get("adaptiveState") for r in tl})
    all_lifecycles = sorted({(r.get("server") or {}).get("serverLifecycle") or r.get("lifecycle") for r in tl})
    synths = [s for s in data.get("synthLogs", []) if s.get("status") == 200]
    aq = data.get("audioPlaybackQuality") or {}
    dub_tel = data.get("finalDubberTelemetry") or {}
    summary = {
        "caseName": name,
        "videoId": video_id,
        "flags": data["flags"],
        "ttfsSec": data.get("ttfsSec"),
        "firstDubReadySec": data.get("firstDubReadySec"),
        "firstDubGateReason": data.get("firstDubGateReason"),
        "playbackStartWallSec": data.get("playbackStartWallSec"),
        "firstAudioPlayWallSec": data.get("firstAudioPlayWallSec"),
        "lastVideoSec": max((r["videoSec"] for r in tl), default=0.0),
        "playbackProgressSamples": [
            {key: row.get(key) for key in ("wallSec", "videoSec", "ttsBufferSec", "ttsReadyUntilSec", "server")}
            for row in tl[::5]
        ] if local_media else [],
        "segmentCount": data.get("segmentCount"),
        "lifecyclesObserved": all_lifecycles,
        "startupAdaptiveStates": startup_states,
        "allAdaptiveStates": all_states,
        "adaptiveTransitions": data.get("adaptiveSummary"),
        "condenseStats": dub_tel.get("condenseStats"),
        "condenseLogs": data.get("condenseLogs"),
        "synthOkCount": len(synths),
        "ttsMetrics": data.get("ttsMetrics"),
        "audioPlaybackQuality": aq,
        "schemaErrors": data.get("schemaErrors"),
        "resourceUsage": res_stats,
        "jaWordBoundaryChecks": [
            {"index": s.get("index"), "start_sec": s.get("start_sec"), "end_sec": s.get("end_sec"), "source_text": s.get("source_text"), "translated_text": s.get("translated_text")}
            for s in data.get("segments", [])
            if video_id == "3qJXDMMXUpI" and 60.0 <= float(s.get("start_sec") or 0) <= 95.0
        ],
        "en80to95Window": [
            {"index": s.get("index"), "start_sec": s.get("start_sec"), "end_sec": s.get("end_sec"), "source_text": s.get("source_text"), "translated_text": s.get("translated_text")}
            for s in data.get("segments", [])
            if video_id == "XeSu9fBJ2sI" and 78.0 <= float(s.get("start_sec") or 0) <= 95.0
        ],
    }
    print(
        f"[MIN-E2E] done {name}: ttfs={summary['ttfsSec']}s dubReady={summary['firstDubReadySec']}s "
        f"playWall={summary['playbackStartWallSec']}s startupStates={startup_states} "
        f"underrun={aq.get('underrunCount')} normalSilenceTicks={aq.get('normalPostSpeechSilenceTicks')} "
        f"condenseStats={dub_tel.get('condenseStats')} peakVram={res_stats.get('peakVramMb')}MB",
        flush=True,
    )
    return summary


def summarize_existing_e2e(out_json: Path, case_name: str, video_id: str) -> dict[str, Any]:
    data = json.loads(out_json.read_text(encoding="utf-8"))
    tl = data.get("telemetryTimeline", [])
    startup_rows = [
        r for r in tl
        if (r.get("server") or {}).get("serverLifecycle") == "STARTUP"
        or ((r.get("server") or {}).get("serverLifecycle") is None and r.get("lifecycle") == "STARTUP")
    ]
    startup_states = sorted({(r.get("server") or {}).get("adaptiveState") for r in startup_rows})
    startup_fast_paths = [bool((r.get("server") or {}).get("startupFastPath")) for r in startup_rows]
    all_states = sorted({(r.get("server") or {}).get("adaptiveState") for r in tl})
    all_lifecycles = sorted({(r.get("server") or {}).get("serverLifecycle") or r.get("lifecycle") for r in tl})
    synths = [s for s in data.get("synthLogs", []) if s.get("status") == 200]
    aq = data.get("audioPlaybackQuality") or {}
    dub_tel = data.get("finalDubberTelemetry") or {}
    res_stats = data.get("resourceUsage") or {}
    return {
        "caseName": case_name,
        "videoId": video_id,
        "flags": data.get("flags"),
        "ttfsSec": data.get("ttfsSec"),
        "firstDubReadySec": data.get("firstDubReadySec"),
        "firstDubGateReason": data.get("firstDubGateReason"),
        "playbackStartWallSec": data.get("playbackStartWallSec"),
        "firstAudioPlayWallSec": data.get("firstAudioPlayWallSec"),
        "segmentCount": data.get("segmentCount"),
        "lifecyclesObserved": all_lifecycles,
        "startupSampleCount": len(startup_rows),
        "startupAdaptiveStates": startup_states,
        "startupFastPathAllTrue": all(startup_fast_paths) if startup_fast_paths else None,
        "allAdaptiveStates": all_states,
        "adaptiveTransitions": data.get("adaptiveSummary"),
        "condenseStats": dub_tel.get("condenseStats"),
        "condenseLogs": data.get("condenseLogs"),
        "synthOkCount": len(synths),
        "ttsMetrics": data.get("ttsMetrics"),
        "audioPlaybackQuality": aq,
        "schemaErrors": data.get("schemaErrors"),
        "resourceUsage": res_stats,
        "jaWordBoundaryChecks": [
            {"index": s.get("index"), "start_sec": s.get("start_sec"), "end_sec": s.get("end_sec"), "source_text": s.get("source_text"), "translated_text": s.get("translated_text")}
            for s in data.get("segments", [])
            if video_id == "3qJXDMMXUpI" and 60.0 <= float(s.get("start_sec") or 0) <= 95.0
        ],
        "en78to95Window": [
            {"index": s.get("index"), "start_sec": s.get("start_sec"), "end_sec": s.get("end_sec"), "source_text": s.get("source_text"), "translated_text": s.get("translated_text")}
            for s in data.get("segments", [])
            if video_id == "XeSu9fBJ2sI" and 78.0 <= float(s.get("start_sec") or 0) <= 95.0
        ],
    }


def run_parakeet_en_compat_check() -> dict[str, Any]:
    """캐시된 XeSu9fBJ2sI 앞 25초 오디오로 Parakeet 영어 ASR 호환성 및 무회귀를 확인합니다."""
    m4a = ROOT / "data" / "youtube_cache" / "XeSu9fBJ2sI_audio_139.m4a"
    if not m4a.exists():
        return {"status": "skipped_missing_cached_audio"}
    wav_25s = WORK_DIR / "parakeet_en_25s.wav"
    wav_25s.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(m4a), "-t", "25", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_25s)],
        check=True,
    )
    import server as srv
    from core.domain.models import PipelineOptions

    t0 = time.perf_counter()
    adapter = srv.shared_asr_registry.get_engine("parakeet_onnx")
    opts = PipelineOptions(
        video_path=wav_25s,
        asr_backend="parakeet_onnx",
        asr_preset="english_fast",
        asr_model="istupakov/parakeet-tdt-0.6b-v3-onnx",
        source_lang="en",
        target_lang="ko",
    )
    segs = list(adapter.transcribe_stream(wav_25s, opts))
    elapsed = round(time.perf_counter() - t0, 2)
    return {
        "status": "ok",
        "elapsedSec": elapsed,
        "segmentCount": len(segs),
        "segments": [
            {"start_sec": round(s.start_sec, 2), "end_sec": round(s.end_sec, 2), "text": s.text, "language": s.language}
            for s in segs
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summarize-existing", action="store_true")
    parser.add_argument("--local-english-media", type=Path)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--seconds", type=float, default=180.0)
    parser.add_argument("--parallel-groups", type=int, choices=range(1, 7))
    args = parser.parse_args()
    if args.local_english_media:
        media = args.local_english_media.resolve(strict=True)
        slots = f"_{args.parallel_groups}slots" if args.parallel_groups else ""
        summary = run_e2e_case(
            f"local_english_{args.device}{slots}_{media.stem}",
            media.stem,
            adaptive=False,
            closed_loop=False,
            isochronous=False,
            max_play_sec=args.seconds,
            local_media=media,
            device=args.device,
            parallel_groups=args.parallel_groups,
        )
        summary_path = WORK_DIR / summary["caseName"] / "summary.json"
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    xe_json = WORK_DIR / "XeSu9fBJ2sI_D_ON_ON_ISO_105s" / "e2e_result.json"
    ja_json = WORK_DIR / "3qJXDMMXUpI_DEFAULT_OFF_95s" / "e2e_result.json"
    results: dict[str, Any] = {}
    if args.summarize_existing and xe_json.exists() and ja_json.exists():
        results["xe_d_on_on_iso_105s"] = summarize_existing_e2e(xe_json, "XeSu9fBJ2sI_D_ON_ON_ISO_105s", "XeSu9fBJ2sI")
        results["ja_3q_default_off_95s"] = summarize_existing_e2e(ja_json, "3qJXDMMXUpI_DEFAULT_OFF_95s", "3qJXDMMXUpI")
    else:
        results["xe_d_on_on_iso_105s"] = run_e2e_case(
            "XeSu9fBJ2sI_D_ON_ON_ISO_105s",
            "XeSu9fBJ2sI",
            adaptive=True,
            closed_loop=True,
            isochronous=True,
            max_play_sec=105.0,
        )
        results["ja_3q_default_off_95s"] = run_e2e_case(
            "3qJXDMMXUpI_DEFAULT_OFF_95s",
            "3qJXDMMXUpI",
            adaptive=False,
            closed_loop=False,
            isochronous=False,
            max_play_sec=95.0,
        )
    results["parakeet_en_compat"] = run_parakeet_en_compat_check()
    summary_path = OUT_DIR / "minimal_e2e_summary.json"
    summary_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {summary_path}", flush=True)


if __name__ == "__main__":
    main()
