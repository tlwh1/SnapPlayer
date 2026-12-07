"""Compare observed speech timing and pronunciation in rendered dubbing clips."""

from __future__ import annotations

import argparse
from functools import lru_cache
import json
from pathlib import Path
import re
import subprocess
import unicodedata

import numpy as np
from faster_whisper.vad import VadOptions, get_speech_timestamps


RATE = 16000
VAD = VadOptions(threshold=.42, min_speech_duration_ms=90, min_silence_duration_ms=160, speech_pad_ms=0)


@lru_cache(maxsize=16)
def read_audio(path: Path) -> np.ndarray:
    raw = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
                                   "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"])
    return np.frombuffer(raw, dtype="<f4")


def render_timeline(clips: list[dict], root: Path) -> np.ndarray:
    parts = [(round(float(clip.get("offset", 0)) * RATE), read_audio(root / clip["path"])) for clip in clips]
    if not parts or min(start for start, _ in parts) < 0:
        raise ValueError("Audio timelines must contain clips with nonnegative offsets")
    output = np.zeros(max(start + size.size for start, size in parts), dtype=np.float32)
    for start, part in parts:
        output[start:start+part.size] += part
    return np.clip(output, -1, 1, out=output)


def speech_mask(audio: np.ndarray) -> np.ndarray:
    mask = np.zeros(audio.size, dtype=bool)
    for region in get_speech_timestamps(audio, VAD):
        mask[region["start"]:region["end"]] = True
    return mask


def compare_timing(reference: np.ndarray, dubbing: np.ndarray, next_onset: float | None) -> dict:
    end = max(reference.size, dubbing.size)
    ref = np.pad(reference, (0, end-reference.size))
    dub = np.pad(dubbing, (0, end-dubbing.size))
    ref_positions = np.flatnonzero(ref)
    dub_positions = np.flatnonzero(dub)
    onset = (dub_positions[0] - ref_positions[0]) / RATE if ref_positions.size and dub_positions.size else None
    ending = (dub_positions[-1] - ref_positions[-1]) / RATE if ref_positions.size and dub_positions.size else None
    union = np.count_nonzero(ref | dub)
    return {"source_speech_sec": round(ref_positions.size / RATE, 4), "dub_speech_sec": round(dub_positions.size / RATE, 4),
            "speech_iou": round(np.count_nonzero(ref & dub) / union, 4) if union else None,
            "start_delta_sec": round(onset, 4) if onset is not None else None,
            "end_delta_sec": round(ending, 4) if ending is not None else None,
            "speech_past_next_onset_sec": round(np.count_nonzero(dub[max(0, round(next_onset*RATE)):]) / RATE, 4)
            if next_onset is not None else None}


def _compact(text: str) -> str:
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", text).casefold())


def audit(records: list[dict], root: Path, model_path: Path | None) -> list[dict]:
    model = None
    if model_path is not None:
        from faster_whisper import WhisperModel

        model = WhisperModel(str(model_path.resolve()), device="cpu", compute_type="int8", cpu_threads=6,
                             local_files_only=True)
    results = []
    for case in records:
        source = speech_mask(render_timeline(case["source"], root))
        outcome = {"id": case["id"], "label": case.get("label", case["id"])}
        for stage in ("before", "after"):
            audio = render_timeline(case[stage], root)
            timing = compare_timing(source, speech_mask(audio), case.get("next_onset"))
            if model is not None and case.get("expected_phrases"):
                parts, _ = model.transcribe(audio, language="ko", beam_size=3, condition_on_previous_text=False)
                heard = " ".join(part.text.strip() for part in parts)
                compact = _compact(heard)
                timing["heard"] = heard
                timing["expected_phrase_heard"] = any(_compact(phrase) in compact for phrase in case["expected_phrases"])
            outcome[stage] = timing
        results.append(outcome)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--asr-model", type=Path, help="Optional local faster-whisper model directory")
    args = parser.parse_args()
    if args.output.resolve() == args.manifest.resolve():
        parser.error("--output must differ from --manifest")
    records = json.loads(args.manifest.read_text(encoding="utf-8"))
    result = audit(records, args.manifest.parent, args.asr_model)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Measured {len(result)} paired audio examples")


if __name__ == "__main__":
    main()
