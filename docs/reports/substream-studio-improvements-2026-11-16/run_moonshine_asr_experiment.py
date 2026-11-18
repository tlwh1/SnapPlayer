"""Measure Moonshine Japanese streaming checkpoints on app-generated speech."""

from __future__ import annotations

import argparse
import json
import re
import statistics
import threading
import time
import unicodedata
import wave
from pathlib import Path

import numpy as np
import psutil
from moonshine_voice import ModelArch, Transcriber


def normalize(text: str) -> str:
    value = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(ch for ch in value if unicodedata.category(ch)[0] in {"L", "N"})


def edit_distance(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def transcript_text(transcript) -> str:
    lines = getattr(transcript, "lines", None)
    if lines is None:
        return str(getattr(transcript, "text", ""))
    return "".join(str(getattr(line, "text", "")) for line in lines)


class MemorySampler:
    def __init__(self) -> None:
        self.proc = psutil.Process()
        self.peak = 0
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        while self.running:
            try:
                self.peak = max(self.peak, self.proc.memory_info().rss)
            except (psutil.Error, OSError):
                pass
            time.sleep(0.05)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.running = False
        self.thread.join(timeout=2)


def read_audio(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as reader:
        if reader.getnchannels() != 1 or reader.getsampwidth() != 2:
            raise ValueError(f"Expected mono PCM16 WAV: {path}")
        rate = reader.getframerate()
        data = np.frombuffer(reader.readframes(reader.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    return data, rate


def run_model(label: str, arch: ModelArch, root: Path, samples: list[dict]) -> dict:
    process = psutil.Process()
    base_rss = process.memory_info().rss
    started = time.perf_counter()
    transcriber = Transcriber(model_path=root, model_arch=arch, update_interval=0.5)
    load_sec = time.perf_counter() - started
    model_loaded_rss = process.memory_info().rss
    rows = []
    total_audio = 0.0
    total_wall = 0.0
    with MemorySampler() as sampler:
        for item in samples:
            audio, rate = read_audio(Path(item["wav"]))
            started = time.perf_counter()
            transcript = transcriber.transcribe_without_streaming(audio.tolist(), sample_rate=rate)
            elapsed = time.perf_counter() - started
            text = transcript_text(transcript)
            ref = normalize(item["reference"])
            hyp = normalize(text)
            distance = edit_distance(ref, hyp)
            rows.append(
                {
                    "index": item["index"],
                    "reference_chars": len(ref),
                    "hypothesis_chars": len(hyp),
                    "edit_distance": distance,
                    "cer": round(distance / max(1, len(ref)), 4),
                    "audio_sec": item["duration_sec"],
                    "wall_sec": round(elapsed, 4),
                    "hypothesis": text,
                }
            )
            total_audio += item["duration_sec"]
            total_wall += elapsed
            print(f"{label}: {item['index']}/{len(samples)} {elapsed:.2f}s CER={rows[-1]['cer']:.3f}", flush=True)
    transcriber.close()
    ref_chars = sum(row["reference_chars"] for row in rows)
    edits = sum(row["edit_distance"] for row in rows)
    return {
        "label": label,
        "architecture": arch.name,
        "load_sec": round(load_sec, 3),
        "process_rss_before_mb": round(base_rss / (1024 * 1024), 1),
        "process_rss_after_load_mb": round(model_loaded_rss / (1024 * 1024), 1),
        "process_rss_peak_mb": round(max(sampler.peak, model_loaded_rss) / (1024 * 1024), 1),
        "samples": len(rows),
        "total_audio_sec": round(total_audio, 3),
        "total_inference_sec": round(total_wall, 3),
        "real_time_factor": round(total_wall / max(total_audio, 1e-9), 4),
        "audio_seconds_per_wall_second": round(total_audio / max(total_wall, 1e-9), 3),
        "aggregate_cer": round(edits / max(1, ref_chars), 4),
        "median_cer": round(statistics.median(row["cer"] for row in rows), 4),
        "per_sample": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--small-root", type=Path, required=True)
    parser.add_argument("--tiny-root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    samples = manifest["samples"]
    results = {
        "task": "Japanese ASR on clean synthetic Supertonic-3 speech; scores are a screening probe, not an anime-domain evaluation.",
        "hardware": "CPU execution; report host CPU separately",
        "results": {},
    }
    for label, arch, model_root in (
        ("small_streaming", ModelArch.SMALL_STREAMING, args.small_root),
        ("tiny_streaming", ModelArch.TINY_STREAMING, args.tiny_root),
    ):
        result = run_model(label, arch, model_root, samples)
        result["model_root"] = str(model_root.resolve())
        results["results"][label] = result
        args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: {k: v for k, v in value.items() if k != "per_sample"} for key, value in results["results"].items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
