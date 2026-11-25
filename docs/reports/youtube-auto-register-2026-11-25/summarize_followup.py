"""Build compact metrics from follow-up sessions and retain the actual synthesized previews."""
from collections import Counter
import json
from pathlib import Path
import re
import subprocess

from fetch_clips import ROOT, WORK
from server_timings import summarize

HERE = Path(__file__).resolve().parent
CASES = [("ted1","arj7oStGLkU"),("ted2","arj7oStGLkU"),("casual-en","wCiIH_I_rys"),
         ("casual-ja","YNEe6ld_vnk"),("sugar-final","GZRCpEGmhS0")]

def read(path):
    return json.loads(path.read_text(encoding="utf8"))

def main():
    metrics = {}
    for phase, vid in CASES:
        folder = WORK / phase
        profile = read(folder / f"{vid}.profile.json")
        result = read(folder / f"{vid}.json")
        rows = result["segments"]
        plans = result["plans"]
        assert len(rows) == len(plans) and all(p["duration"] > 0 and p["voice"]=="M3" for p in plans)
        info = dict(register=result["decision"]["register"], cues=len(rows), first=round(result["first"],1),
                    subtitles=round(profile["subtitles"],1), tts=round(result["tts_elapsed"],1),
                    over_100ms=sum(p["duration"]-p["cap"]>.1 for p in plans),
                    seconds={k:round(v,1) for k,v in profile["exclusive_seconds"].items()},
                    other=round(profile["other_seconds"],1), retry_messages=len(profile["retry_log"]))
        if phase.startswith("casual"):
            info["background_seconds"] = read(WORK/"dialogue-stems"/f"{vid}.json")["decoded_duration"]
            info["polite_ending_candidates"] = [s["index"] for s in rows if
                re.search(r'(요|죠|니다|니까|십시오)[.!?…,"”’\s]*$', s["translated_text"])]
            info["speakers"] = dict(Counter(s["speaker"] for s in rows))
        if "sample_index" in result:
            idx=result["sample_index"]
            info["preview"] = dict(text=plans[idx]["text"], source_sec=round(60+plans[idx]["start"],2))
            subprocess.run(["ffmpeg","-v","error","-y","-i",str(folder/f"{vid}.sample.wav"),
                            "-c:a","libmp3lame","-q:a","4",str(HERE/"audio"/(phase+".mp3"))],check=True)
        if phase=="sugar-final":
            info["corrected_cues"] = len(profile["corrections"])
        metrics[phase]=info
    metrics["historical_server"]={p:summarize(ROOT/"data/runtime/llama_cpp"/f"llama-server-{port}.log")
                                 for p,port in [("before",1074),("after",6158)]}
    (HERE/"followup-metrics.json").write_text(json.dumps(metrics,ensure_ascii=False,indent=2)+"\n",encoding="utf8")

if __name__ == "__main__":
    main()
