"""Acquire the three original-language five-minute test clips with SnapPlayer's yt-dlp."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[3]
WORK = ROOT / "output/youtube-register-benchmark-20261125"
VIDEOS = [("ldxFjLJ3rVY", "en"), ("arj7oStGLkU", "en"), ("GZRCpEGmhS0", "ja")]
DIALOGUE = [("wCiIH_I_rys", "en"), ("YNEe6ld_vnk", "ja")]
START, LENGTH = 60, 300


def fetch(item):
    video_id, language = item
    url = "https://www.youtube.com/watch?v=" + video_id
    executable = ROOT / "data/runtime/bin/yt-dlp.exe"
    base = [str(executable), "--ignore-config", "--no-playlist", "--no-warnings", "--socket-timeout", "20", "--retries", "2", "--js-runtimes", "node"]
    meta = json.loads(subprocess.check_output([*base, "--dump-single-json", "--skip-download", url], timeout=180))
    choices = [f for f in meta["formats"] if f.get("acodec") not in {None, "none"} and f.get("vcodec") == "none"]
    choices = [f for f in choices if (f.get("language") or language).split("-")[0] == language and "descriptive" not in str(f.get("format_note")).lower()]
    if not choices or meta["duration"] < START + LENGTH:
        raise RuntimeError(f"No suitable {language} audio for {video_id}")
    audio = max(choices, key=lambda f: ("original" in str(f.get("format_note")).lower(), f.get("ext") == "m4a", f.get("abr") or 0))
    record = dict(id=video_id, language=language, title=meta["title"], channel=meta.get("channel"), duration=meta["duration"], url=url,
                  start=START, length=LENGTH, format_id=audio["format_id"], track=audio.get("language"), format_note=audio.get("format_note"))
    (WORK / f"{video_id}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    src = WORK / f"{video_id}.source.{audio['ext']}"
    subprocess.run([*base, "--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", language,
                    "--sub-format", "json3", "-o", str(WORK / (video_id + ".%(ext)s")), url], check=True, timeout=180)
    subprocess.run([*base, "--quiet", "--no-progress", "-f", audio["format_id"], "-o", str(src), url], check=True, timeout=300)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(START), "-i", str(src), "-t", str(LENGTH),
                    "-vn", "-ar", "44100", "-ac", "2", str(WORK / f"{video_id}.wav")], check=True)
    print(video_id, language, meta["title"], meta["duration"], audio["format_id"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dialogue", action="store_true")
    options = parser.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(fetch, DIALOGUE if options.dialogue else VIDEOS))

