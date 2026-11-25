"""Render a short M3 listening sample at the same source position in each A/B run."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

import numpy as np

from fetch_clips import ROOT, START, VIDEOS, WORK
from run_benchmark import configure_run

HERE = Path(__file__).resolve().parent
ANCHORS = {"ldxFjLJ3rVY": 72, "arj7oStGLkU": 39, "GZRCpEGmhS0": 206}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--after-dir", default="after")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    configure_run(WORK / "sample-runtime")
    import server

    dest = HERE / "audio"
    dest.mkdir(exist_ok=True)
    details = {}
    for vid, _ in VIDEOS:
        details[vid] = {}
        for phase, folder in [("before", "before"), ("after", args.after_dir)]:
            data = json.loads((WORK / folder / f"{vid}.json").read_text(encoding="utf-8"))
            # Select the cue covering the anchor, or the nearest onset in a silent gap.
            index, plan = min(enumerate(data["plans"]), key=lambda it: (
                not (it[1]["start"] <= ANCHORS[vid] < it[1]["start"] + it[1]["target"]),
                abs(it[1]["start"] - ANCHORS[vid])))
            np.random.seed(57000 + index)
            clip = server.tts_dubbing_service.synthesize_clip(plan["text"], engine_id="supertonic", voice_id="M3",
                lang="ko", speed=1.08, max_duration_sec=plan["cap"], target_duration_sec=plan["target"] if plan["target"] >= .45 else None,
                isochronous_mode=server.settings.enable_isochronous_dubbing)
            out = dest / f"{vid}-{phase}.mp3"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", "pipe:0", "-c:a", "libmp3lame", "-q:a", "4", str(out)],
                           input=clip.wav_bytes, check=True)
            details[vid][phase] = dict(index=index+1, source_sec=round(START+plan["start"],2),
                                       duration_sec=clip.duration_sec, text=plan["text"])
    (dest / "index.json").write_text(json.dumps(details, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
