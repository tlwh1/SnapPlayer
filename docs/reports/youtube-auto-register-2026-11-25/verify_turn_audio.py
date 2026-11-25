"""Replay the changed Japanese TTS inputs with identical source timings and M3 settings."""
import json
from pathlib import Path
import subprocess
import sys

import numpy as np

from run_benchmark import ROOT, WORK, configure_run, write_json

def main():
    configure_run(WORK/"turn-audio")
    sys.path.insert(0,str(ROOT))
    import server
    here = Path(__file__).resolve().parent
    data = json.loads((WORK/"casual-ja/YNEe6ld_vnk.json").read_text(encoding="utf8"))
    js = """const m=require('./ui/tts-dubber.js'),p=m.planDubbingTimeline(JSON.parse(require('fs').readFileSync(0,'utf8')),1.08);
    console.log(JSON.stringify(p.map((s,i)=>m.resolveSegmentTtsText(p,i))));"""
    texts=json.loads(subprocess.check_output(["node","-e",js],input=json.dumps(data["segments"]).encode(),cwd=ROOT))
    changes=[]
    for i,(text,plan) in enumerate(zip(texts,data["plans"],strict=True)):
        if plan["text"]==text:
            continue
        for phase,prompt in [("before",plan["text"]),("after",text)]:
            if phase=="before" and i!=1:
                continue
            np.random.seed(57000+i)
            clip=server.tts_dubbing_service.synthesize_clip(prompt,engine_id="supertonic",voice_id="M3",lang="ko",
                speed=1.08,max_duration_sec=plan["cap"],target_duration_sec=plan["target"] if plan["target"]>=.45 else None,
                isochronous_mode=server.settings.enable_isochronous_dubbing)
            assert clip.duration_sec>0
            if i==1:
                subprocess.run(["ffmpeg","-v","error","-y","-i","pipe:0","-q:a","4",
                                str(here/"audio"/f"turn-{phase}.mp3")],input=clip.wav_bytes,check=True)
        changes.append(dict(index=i+1,before_seconds=plan["duration"],after_seconds=clip.duration_sec,
                            max_seconds=plan["cap"]))
    write_json(here/"turn-audio.json",changes)

if __name__=="__main__":
    main()
