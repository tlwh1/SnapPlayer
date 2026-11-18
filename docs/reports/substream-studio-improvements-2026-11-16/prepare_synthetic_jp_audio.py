"""Create reproducible Japanese ASR probes from the app's CPU TTS voice."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = Path(__file__).resolve().parent
OUT_DIR = REPORT_DIR / "asr-probes"
OUT_DIR.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT / "apps" / "substream-studio"))

from core.infra.tts.supertonic_adapter import SupertonicTtsAdapter  # noqa: E402


corpus = json.loads((REPORT_DIR / "benchmark-corpus.json").read_text(encoding="utf-8"))
tts = SupertonicTtsAdapter(
    model_dir=ROOT / "apps" / "substream-studio" / "data" / "models" / "supertonic3",
    auto_download=False,
    intra_op_num_threads=4,
)
tts.warmup()
items = []
for index, row in enumerate(corpus["ja"]["items"], start=1):
    started = time.perf_counter()
    audio, sample_rate = tts.synthesize_waveform(
        row["source"], voice_id="F1", lang="ja", speed=1.0, steps=5
    )
    synthesis_sec = time.perf_counter() - started
    raw_path = OUT_DIR / f"ja-{index:02d}-44100.wav"
    pcm = np.clip(audio, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype("<i2")
    with wave.open(str(raw_path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(pcm.tobytes())
    wav_path = OUT_DIR / f"ja-{index:02d}-16000.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(raw_path),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(wav_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    raw_path.unlink(missing_ok=True)
    with wave.open(str(wav_path), "rb") as reader:
        duration_sec = reader.getnframes() / reader.getframerate()
    items.append(
        {
            "index": index,
            "wav": str(wav_path.resolve()),
            "reference": row["source"],
            "duration_sec": round(duration_sec, 3),
            "tts_synthesis_sec": round(synthesis_sec, 3),
        }
    )
    print(f"generated {index}/{len(corpus['ja']['items'])} · {duration_sec:.2f}s", flush=True)

result = {
    "voice": "Supertonic-3 F1, Japanese, CPU, 5 steps, speed=1.0",
    "sample_rate": 16000,
    "samples": items,
    "total_audio_sec": round(sum(item["duration_sec"] for item in items), 3),
    "total_tts_sec": round(sum(item["tts_synthesis_sec"] for item in items), 3),
}
(REPORT_DIR / "asr-probe-manifest.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(json.dumps({key: value for key, value in result.items() if key != "samples"}, ensure_ascii=False), flush=True)
