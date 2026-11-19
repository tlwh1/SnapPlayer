"""Supertonic-3 (CPU) 및 Qwen3-TTS 0.6B (성우·클론 GPU) 벤치마크 실행 스크립트."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

REPORT_DIR = Path(__file__).resolve().parent
REPO_ROOT = REPORT_DIR.parents[2]
sys.path.insert(0, str(REPO_ROOT))

from config import load_settings
from core.infra.tts.qwen3_adapter import Qwen3TtsAdapter, Qwen3WorkerClient
from core.infra.tts.supertonic_adapter import SupertonicTtsAdapter

AUDIO_DIR = REPORT_DIR / "audio"
CASES_DATA = json.loads((REPORT_DIR / "cases.json").read_text(encoding="utf-8"))


def save_wav(out_path: Path, audio: np.ndarray, sr: int) -> float:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak > 0.98:
        arr = arr * (0.98 / peak)
    sf.write(str(out_path), arr, int(sr), format="WAV", subtype="PCM_16")
    return round(float(arr.size) / max(1, int(sr)), 3)


def bench_supertonic(settings) -> dict:
    adapter = SupertonicTtsAdapter(
        model_dir=settings.resolve_path(settings.models_cache_dir) / "supertonic3",
        auto_download=True,
    )
    t0 = time.perf_counter()
    adapter._ensure_loaded()
    load_sec = round(time.perf_counter() - t0, 3)

    t_warm = time.perf_counter()
    adapter.synthesize_waveform("안녕하세요.", voice_id="F1", lang="ko", speed=1.0, steps=5)
    warmup_sec = round(time.perf_counter() - t_warm, 3)

    results = []
    for case in CASES_DATA["cases"]:
        t_s = time.perf_counter()
        st_lang = "na" if case["lang"] == "zh" else case["lang"]
        audio, sr = adapter.synthesize_waveform(
            case["text"],
            voice_id="F1",
            lang=st_lang,
            speed=1.0,
            steps=5,
        )
        wall_sec = round(time.perf_counter() - t_s, 3)
        fname = f"supertonic3_{case['id']}.wav"
        audio_sec = save_wav(AUDIO_DIR / fname, audio, sr)
        results.append(
            {
                "case_id": case["id"],
                "lang": case["lang"],
                "wall_sec": wall_sec,
                "first_chunk_ms": round(wall_sec * 1000.0, 1),
                "audio_sec": audio_sec,
                "rtf": round(wall_sec / max(0.01, audio_sec), 3),
                "wav": f"audio/{fname}",
            }
        )
        print(f"[supertonic3] {case['id']}: wall={wall_sec:.3f}s audio={audio_sec:.3f}s rtf={results[-1]['rtf']:.3f}", flush=True)

    adapter.unload()
    return {
        "engine": "supertonic3",
        "label": "Supertonic-3 (CPU ONNX · F1)",
        "device": "CPU (ONNX Runtime)",
        "load_sec": load_sec,
        "warmup_sec": warmup_sec,
        "peak_vram_mb": 0.0,
        "cases": results,
    }


def bench_qwen3(settings, *, mode: str) -> dict:
    worker = Qwen3WorkerClient(
        python_exe=settings.resolve_path(settings.qwen_tts_python),
        device=settings.qwen_tts_device,
        dtype=settings.qwen_tts_dtype,
        chunk_size=settings.qwen_tts_chunk_size,
    )
    model_id = settings.qwen_tts_clone_model if mode == "clone" else settings.qwen_tts_custom_model
    adapter = Qwen3TtsAdapter(
        mode=mode,
        worker_client=worker,
        model_id=model_id,
        device=settings.qwen_tts_device,
        dtype=settings.qwen_tts_dtype,
        chunk_size=settings.qwen_tts_chunk_size,
    )
    t0 = time.perf_counter()
    adapter.warmup()
    load_plus_warm = round(time.perf_counter() - t0, 3)

    ref_wav = REPO_ROOT / CASES_DATA["ref_audio"]
    results = []
    try:
        for case in CASES_DATA["cases"]:
            t_s = time.perf_counter()
            if mode == "clone":
                audio, sr = adapter.synthesize_waveform(
                    case["text"],
                    voice_id="clone",
                    lang=case["lang"],
                    speed=1.0,
                    ref_audio_path=str(ref_wav),
                    ref_text="",
                    ref_cache_key="bench_ref_01",
                )
            else:
                speaker = "sohee" if case["lang"] == "ko" else "vivian"
                audio, sr = adapter.synthesize_waveform(
                    case["text"],
                    voice_id=speaker,
                    lang=case["lang"],
                    speed=1.0,
                )
            wall_sec = round(time.perf_counter() - t_s, 3)
            fname = f"qwen3_{mode}_{case['id']}.wav"
            audio_sec = save_wav(AUDIO_DIR / fname, audio, sr)
            results.append(
                {
                    "case_id": case["id"],
                    "lang": case["lang"],
                    "wall_sec": wall_sec,
                    "first_chunk_ms": round(wall_sec * 1000.0, 1),
                    "audio_sec": audio_sec,
                    "rtf": round(wall_sec / max(0.01, audio_sec), 3),
                    "wav": f"audio/{fname}",
                }
            )
            print(f"[qwen3_{mode}] {case['id']}: wall={wall_sec:.3f}s audio={audio_sec:.3f}s rtf={results[-1]['rtf']:.3f}", flush=True)
    finally:
        adapter.unload()
        worker.unload()

    return {
        "engine": f"qwen3_{mode}",
        "label": "Qwen3 0.6B (원음 클론 · GPU)" if mode == "clone" else "Qwen3 0.6B (성우 · GPU)",
        "device": f"CUDA ({settings.qwen_tts_dtype})",
        "load_sec": load_plus_warm,
        "warmup_sec": 0.0,
        "peak_vram_mb": None,
        "cases": results,
    }


def main() -> None:
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    settings = load_settings()
    out = {
        "supertonic3": bench_supertonic(settings),
        "qwen3_custom": bench_qwen3(settings, mode="custom"),
        "qwen3_clone": bench_qwen3(settings, mode="clone"),
    }
    out_path = REPORT_DIR / "results_baseline.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] baseline results saved -> {out_path}", flush=True)


if __name__ == "__main__":
    main()
