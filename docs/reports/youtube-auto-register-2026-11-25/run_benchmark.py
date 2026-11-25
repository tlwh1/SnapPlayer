"""Run SnapPlayer's live pipeline, frontend slot planner, and real local models on fixed clips."""
import argparse
import json
import os
from dataclasses import asdict, replace
from pathlib import Path
import subprocess
import sys
import time

import numpy as np

from fetch_clips import DIALOGUE, LENGTH, ROOT, START, VIDEOS, WORK

sys.path.insert(0, str(ROOT))
MODEL = "IndexTeam/Index-Translate-9B-GGUF"


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def configure_run(run):
    run.mkdir(parents=True, exist_ok=True)
    for setting, name in {"CACHE_DB_PATH":"translation.db", "SESSION_STATE_DB_PATH":"sessions.db",
                          "SUMMARY_DB_PATH":"summary.db", "CHAPTER_DB_PATH":"chapters.db", "TEMP_DIR":"tmp",
                          "OUTPUT_DIR":"output", "RUNTIME_PREFS_PATH":"prefs.json", "JOBS_DIR":"jobs"}.items():
        os.environ[setting] = str(run / name)
    os.environ["HF_HUB_OFFLINE"] = "1"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["before", "after", "stems"])
    parser.add_argument("ids", nargs="*")
    parser.add_argument("--run-name", help="Separate output directory for a controlled variant")
    parser.add_argument("--sample-second", type=float, help="Keep a synthesized cue near this clip time")
    args = parser.parse_args()
    run = WORK / (args.run_name or args.phase)
    configure_run(run)
    import server
    from core.domain.models import LivePlayerOptions
    from core.infra.subtitle.extractor import ExtractedSubtitles, parse_youtube_json3_to_asr_segments

    videos = [*VIDEOS, *(item for item in DIALOGUE if item not in VIDEOS)] if args.ids else VIDEOS
    for vid, language in videos:
        if args.ids and vid not in args.ids:
            continue
        audio = WORK / f"{vid}.wav"
        result_path = run / f"{vid}.json"
        if result_path.exists():
            continue
        meta = json.loads((WORK / f"{vid}.json").read_text(encoding="utf-8"))
        started = time.perf_counter()
        if args.phase == "stems":
            sep = server.vocal_separator_registry.get("auto")
            stem = sep.separate(audio, run / vid, stem_id=vid)
            duration = float(subprocess.check_output(["ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",str(stem.instrumental_path)]))
            assert abs(duration - LENGTH) < 0.2
            write_json(result_path, dict(**stem.to_dict(), decoded_duration=duration, elapsed=time.perf_counter()-started))
            continue

        ref_path = WORK / f"{vid}.{language}.json3"
        refs = parse_youtube_json3_to_asr_segments(ref_path.read_text(encoding="utf-8"), language=language)
        if not refs:
            raise ValueError(f"Empty reference subtitles for {vid}")
        # The five-minute audio starts at 01:00 of the original video.
        refs = [replace(s, start_sec=s.start_sec-START, end_sec=s.end_sec-START,
                        words=[replace(w, start_sec=w.start_sec-START, end_sec=w.end_sec-START)
                               for w in s.words]) for s in refs]
        opts = LivePlayerOptions(video_path=audio, asr_preset="accurate_v3", source_lang="auto",
            target_lang="ko", translator_model=MODEL, use_translation_cache=False, use_saved_state=False,
            ignore_saved_state=True, ignore_sidecar_subtitles=True, enable_speaker_diarization=True,
            speaker_diarization_mode="gender_fixed", preferred_register="auto", media_language_hint=language,
            media_duration_sec=LENGTH, media_title=meta["title"], media_context=meta["channel"]+" | "+meta["title"],
            reference_subtitle_extractor=lambda: ExtractedSubtitles(refs, language, "YouTube reference") if refs else None,
            buffer_mode="full", lookahead_sec=0)
        session = server.player_manager.create_session(opts, auto_start=False)
        tracker = session._register_tracker
        observed = []
        original = tracker.resolve_batch_targets
        def record(speakers, source_texts, translated_texts, **kw):
            final = original(speakers, source_texts, translated_texts, **kw)
            observed.extend(dict(speaker=sp, source=src, draft=raw, final=out)
                            for sp,src,raw,out in zip(speakers, source_texts, translated_texts, final))
            return final
        tracker.resolve_batch_targets = record
        first = None
        session.start()
        try:
            while session.status.value not in {"completed","failed","cancelled"}:
                if first is None and session.get_segments_sorted():
                    first = time.perf_counter()-started
                if time.perf_counter()-started > 1200:
                    raise TimeoutError(vid)
                time.sleep(.15)
            if session.status.value != "completed":
                raise RuntimeError(f"{vid}: {session.error}")
            rows = [s.to_dict() for s in session.get_segments_sorted()]
            if not rows or session.detected_language != language:
                raise RuntimeError(f"unexpected media routing: {vid} {session.detected_language} {len(rows)}")
            record_data = dict(id=vid, language=session.detected_language, asr=session._active_asr_label, title=meta["title"],
                decision=asdict(tracker.auto_decision) if tracker.auto_decision else None, refs=len(refs),
                first=first, subtitles_elapsed=time.perf_counter()-started, segments=rows, passes=observed)
            write_json(run / f"{vid}.subtitles.json", record_data)
        finally:
            session.stop(persist=False)
        js = """const m=require('./ui/tts-dubber.js'),a=JSON.parse(require('fs').readFileSync(0,'utf8')),p=m.planDubbingTimeline(a,1.08);
console.log(JSON.stringify(p.map((s,i)=>({text:m.resolveSegmentTtsText(p,i),voice:m.resolveSegmentVoiceId(s,'M3'),start:m.getSegmentSyncStart(s),cap:m.computeSlotMaxDuration(p,i),target:s.dubbingTargetSec??(s.end_sec-s.start_sec)}))));"""
        plans=json.loads(subprocess.check_output(["node","-e",js],input=json.dumps(rows).encode(),cwd=ROOT))
        sample_index = None
        if args.sample_second is not None:
            sample_index = min(range(len(plans)), key=lambda i: abs(plans[i]["start"] - args.sample_second))
        t0=time.perf_counter()
        for i,p in enumerate(plans):
            np.random.seed(57000+i)
            clip=server.tts_dubbing_service.synthesize_clip(p["text"],engine_id="supertonic",voice_id=p["voice"],lang="ko",speed=1.08,
                max_duration_sec=p["cap"],target_duration_sec=p["target"] if p["target"]>=.45 else None,
                isochronous_mode=server.settings.enable_isochronous_dubbing)
            p["duration"]=clip.duration_sec if clip else 0
            p["rate"]=clip.applied_speed if clip else None
            if i == sample_index and clip:
                (run / f"{vid}.sample.wav").write_bytes(clip.wav_bytes)
                record_data["sample_index"] = i
        record_data.update(plans=plans,tts_elapsed=time.perf_counter()-t0)
        write_json(result_path,record_data)
        print(args.phase,vid,len(rows),round(record_data["subtitles_elapsed"],1),round(record_data["tts_elapsed"],1),flush=True)
        server._unload_all_cached_models()

if __name__ == "__main__":
    main()

