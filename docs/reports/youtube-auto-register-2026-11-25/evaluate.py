"""Compare the measured clips against independent YouTube captions and the saved cue review."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys
import time
import types
import unicodedata
from collections import Counter

from fetch_clips import LENGTH, ROOT, START, VIDEOS, WORK

HERE = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def reference(path):
    lines = []
    for event in read(path)["events"]:
        if START <= event.get("tStartMs", 0) / 1000 < START + LENGTH:
            lines.append("".join(piece.get("utf8", "") for piece in event.get("segs", [])))
    return " ".join(lines)


def units(text, lang):
    text = unicodedata.normalize("NFKC", text).lower()
    # Captioned audience reactions are not spoken words.
    text = re.sub(r"\[(?:music|applause|laughter|音楽|拍手)\]|\((?:music|applause|laughter|音楽|拍手)\)", "", text)
    if lang == "ja":
        return [c for c in text if c.isalnum()]
    return re.findall(r"[a-z]+(?:'[a-z]+)?|[0-9]+", text.replace("’", "'"))


def distance(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            row.append(min(prev[j] + 1, row[-1] + 1, prev[j - 1] + (x != y)))
        prev = row
    return prev[-1]


def evaluate(data, ref, annotations):
    rows = data["segments"]
    observed = units(" ".join(r["source_text"] for r in rows), data["language"])
    error = distance(ref, observed)
    plans = data["plans"]
    assert len(rows) == len(plans) and all(p["voice"] == "M3" for p in plans)
    assert all(p["duration"] > 0 for p in plans), "Empty TTS clip"
    excess = [max(0, p["duration"] - p["cap"]) for p in plans]
    ev = data["decision"]["evidence"]
    result = dict(cues=len(rows), asr=data["asr"], register=data["decision"]["register"],
                  speech_rate=ev["speech_rate"], pause_ratio=ev["pause_ratio"],
                  polite_score=data["decision"]["polite_score"], casual_score=data["decision"]["casual_score"],
                  reference_units=len(ref), asr_units=len(observed), edit_distance=error,
                  error_percent=round(100*error/len(ref), 1), voiced_clips=len(plans),
                  overflow_100ms=sum(d > 0.1 for d in excess), overflow_sec=round(sum(excess), 2),
                  subtitles_sec=round(data["subtitles_elapsed"], 1), tts_sec=round(data["tts_elapsed"], 1))
    signature = hashlib.sha256("\n".join(r["translated_text"] for r in rows).encode()).hexdigest()
    if annotations and annotations["sha256"] == signature:
        labels = annotations["labels"]
        assert len(labels) == len(rows) and set(labels) <= set("CHFN")
        result["endings"] = dict(Counter(labels))
        # Only adjacent marked cues by the same assigned speaker. An unmarked cue breaks the pair.
        marked = set("CHF")
        pairs = [(a, b) for a, b, left, right in zip(labels, labels[1:], rows, rows[1:])
                 if a in marked and b in marked and left.get("speaker") == right.get("speaker")]
        result["same_speaker_pairs"] = len(pairs)
        result["casual_polite_switches"] = sum((a == "C") != (b == "C") for a, b in pairs)
    return result


def replay_casual(data):
    sys.path.insert(0, str(ROOT))
    from core.infra.translation.register_consistency import SpeakerRegisterTracker
    from core.infra.translation.register_policy import decide_auto_register_from_media

    decision = decide_auto_register_from_media(data["segments"], source_lang="en", sample_source="asr_only_replay")
    tracker = SpeakerRegisterTracker()
    tracker.apply_auto_decision(decision)
    passes = data["passes"]
    output = tracker.resolve_batch_targets([p["speaker"] for p in passes], [p["source"] for p in passes],
                                           [p["draft"] for p in passes], source_lang="en")
    return dict(register=decision.register, pass_lines=len(output),
                changes=[dict(before=p["final"], after=out) for p, out in zip(passes, output) if p["final"] != out])


def mean_db(path):
    scan = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "volumedetect",
                           "-f", "null", "-"], capture_output=True, check=True)
    return float(re.search(rb"mean_volume: ([-.\d]+) dB", scan.stderr)[1])


def benchmark_policy(revision):
    from core.infra.subtitle import extractor
    from core.infra.translation import register_policy

    def previous(module):
        file = Path(module.__file__).relative_to(ROOT).as_posix()
        code = subprocess.check_output(["git", "show", revision + ":" + file], cwd=ROOT)
        baseline = types.ModuleType("_benchmark_" + module.__name__)
        sys.modules[baseline.__name__] = baseline
        exec(compile(code, file, "exec"), baseline.__dict__)
        return baseline

    variants = [(previous(extractor), previous(register_policy)), (extractor, register_policy)]
    result = {}
    for vid, lang in VIDEOS:
        content = (WORK / f"{vid}.{lang}.json3").read_text(encoding="utf-8")
        meta = read(WORK / f"{vid}.json")
        timings = [[], []]
        for trial in range(8):
            for slot in ([0, 1] if trial % 2 == 0 else [1, 0]):
                parser, policy = variants[slot]
                start = time.perf_counter()
                refs = parser.parse_youtube_json3_to_asr_segments(content, language=lang)
                policy.decide_auto_register_from_media(refs, source_lang=lang, media_title=meta["title"],
                                                       media_context=meta["channel"]+" | "+meta["title"])
                if trial:
                    timings[slot].append((time.perf_counter()-start)*1000)
        result[vid] = [round(statistics.median(t), 1) for t in timings]
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--after-dir", default="after")
    parser.add_argument("--register-only-dir", help="Optional register-only run for the Japanese ASR comparison")
    parser.add_argument("--baseline-rev", help="Measure CPU time for caption parsing and register selection against Git")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    timings = benchmark_policy(args.baseline_rev) if args.baseline_rev else {}
    annotations = read(HERE / "cue-review.json") if (HERE / "cue-review.json").exists() else {}
    results = {}
    for vid, lang in VIDEOS:
        ref = units(reference(WORK / f"{vid}.{lang}.json3"), lang)
        pair = {}
        if vid in timings:
            pair["parse_and_policy_ms"] = timings[vid]
        for phase in ("before", "after"):
            path = WORK / (args.after_dir if phase == "after" else phase) / f"{vid}.json"
            pair[phase] = evaluate(read(path), ref, annotations.get(vid, {}).get(phase))
        if args.register_only_dir and lang == "ja":
            pair["register_only"] = evaluate(read(WORK / args.register_only_dir / f"{vid}.json"), ref, None)
        if vid == "arj7oStGLkU":
            pair["asr_only_replay"] = replay_casual(read(WORK / "before" / f"{vid}.json"))
        stem_path = WORK / "stems" / f"{vid}.json"
        if stem_path.exists():
            stem = read(stem_path)
            pair["background"] = {k: stem[k] for k in ("backend_id", "model_name", "decoded_duration", "instrumental_ready")}
            bed = next((stem_path.parent / vid).glob("instrumental.*"))
            pair["background"].update(original_dbfs=mean_db(WORK / f"{vid}.wav"), stem_dbfs=mean_db(bed))
        results[vid] = pair
    (HERE / "metrics.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
