"""Run the app's Japanese preset and the archived Moonshine probe on the same 12 WAVs."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

REPORT = Path(__file__).resolve().parent
ARCHIVE = REPORT.parent / "substream-studio-improvements-2026-11-16"
APP = REPORT.parents[1] / "apps" / "substream-studio"
sys.path.insert(0, str(APP))

from config import AppSettings
from core.domain.models import PipelineOptions
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter


def normalize(text):
    text = unicodedata.normalize("NFKC", text).lower()
    return "".join(c for c in text if unicodedata.category(c)[0] in {"L", "N"})


def edit_distance(a, b):
    previous = list(range(len(b) + 1))
    for i, char in enumerate(a, 1):
        row = [i]
        for j, other in enumerate(b, 1):
            row.append(min(previous[j] + 1, row[-1] + 1, previous[j - 1] + (char != other)))
        previous = row
    return previous[-1]


def main():
    os.environ["HF_HUB_OFFLINE"] = "1"
    manifest = ARCHIVE / "asr-probe-manifest.json"
    samples = json.loads(manifest.read_text(encoding="utf-8"))["samples"]
    settings = AppSettings(_env_file=None)
    repo = settings.models_cache_dir / "models--Systran--faster-whisper-large-v3"
    revision = (repo / "refs/main").read_text().strip()
    snapshot = repo / "snapshots" / revision
    if not (snapshot / "model.bin").is_file():
        raise FileNotFoundError(snapshot / "model.bin")
    adapter = FasterWhisperAsrAdapter(settings.models_cache_dir)
    started = time.perf_counter()
    adapter._get_or_load_model(str(snapshot), "cuda", "float16")
    load_s = time.perf_counter() - started
    device = adapter._loaded_key[1:]
    rows = []
    try:
        for sample in samples:
            wav = ARCHIVE / "asr-probes" / Path(sample["wav"]).name
            options = PipelineOptions(video_path=wav, asr_model=str(snapshot),
                                      asr_preset="accurate_v3", source_lang="ja",
                                      device="cuda", compute_type="float16")
            started = time.perf_counter()
            hypothesis = "".join(s.text for s in adapter.transcribe_stream(wav, options))
            elapsed = time.perf_counter() - started
            reference = normalize(sample["reference"])
            rows.append({"index": sample["index"], "hypothesis": hypothesis, "reference_chars": len(reference),
                         "edit_distance": edit_distance(reference, normalize(hypothesis)), "wall_sec": elapsed})
    finally:
        adapter.unload()
    duration = sum(s["duration_sec"] for s in samples)
    elapsed = sum(r["wall_sec"] for r in rows)
    result = {"audio_sec": duration, "samples": len(samples), "normalization": "NFKC lower; keep Unicode L/N",
              "accurate_v3": {"snapshot": revision, "device_precision": list(device), "load_sec": load_s,
                              "inference_sec": elapsed, "rtf": elapsed / duration,
                              "cer": sum(r["edit_distance"] for r in rows) / sum(r["reference_chars"] for r in rows),
                              "per_sample": rows}}
    saved = json.loads((ARCHIVE / "moonshine-asr-results.json").read_text(encoding="utf-8"))["results"]
    with tempfile.TemporaryDirectory() as temp:
        temp_path = Path(temp)
        copy = temp_path / "manifest.json"
        for sample in samples:
            sample["wav"] = str(ARCHIVE / "asr-probes" / Path(sample["wav"]).name)
        copy.write_text(json.dumps({"samples": samples}), encoding="utf-8")
        output = temp_path / "moonshine.json"
        model_folder = ARCHIVE / "moonshine-models"
        def local_checkpoint(label):
            old = Path(saved[label]["model_root"])
            relative = old.parts[old.parts.index("moonshine-models") + 1:]
            return model_folder.joinpath(*relative)
        subprocess.run([
            str(ARCHIVE / "moonshine-venv/Scripts/python.exe"),
            str(ARCHIVE / "run_moonshine_asr_experiment.py"),
            "--small-root", str(local_checkpoint("small_streaming")),
            "--tiny-root", str(local_checkpoint("tiny_streaming")),
            "--manifest", str(copy), "--output", str(output),
        ], check=True, stdout=subprocess.DEVNULL)
        for name, record in json.loads(output.read_text(encoding="utf-8"))["results"].items():
            result[name] = {"load_sec": record["load_sec"], "inference_sec": record["total_inference_sec"],
                            "rtf": record["real_time_factor"], "cer": record["aggregate_cer"],
                            "per_sample": record["per_sample"]}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
