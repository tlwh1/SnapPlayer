"""Time the live ASR iterator and 9B calls, preserving overlapping intervals in the output."""
import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
import json
import logging
import sys
import time
from unittest.mock import patch

import run_benchmark as bench
from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator

VIDEOS = {"arj7oStGLkU": "en", "wCiIH_I_rys": "en", "YNEe6ld_vnk": "ja", "GZRCpEGmhS0": "ja"}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("video", choices=VIDEOS)
    parser.add_argument("run")
    args = parser.parse_args()
    events = []
    corrections = []
    @contextmanager
    def span(label):
        start = time.perf_counter()
        try:
            yield
        finally:
            events.append((label, start, time.perf_counter()))

    retries = []
    class RetryLog(logging.Handler):
        def emit(self, record):
            msg = record.getMessage()
            if "재시도" in msg or "재번역" in msg or "분할 검수" in msg:
                retries.append(msg)

    def timed(original, label):
        def call(*args, **kwargs):
            with span(label):
                return original(*args, **kwargs)
        return call

    def generator(original):
        def call(*args, **kwargs):
            it = original(*args, **kwargs)
            while True:
                try:
                    with span("asr"):
                        item = next(it)
                except StopIteration:
                    return
                yield item
        return call

    sys.argv = [sys.argv[0], "after", args.video, "--run-name", args.run]
    if args.video != "arj7oStGLkU":
        sys.argv.extend(["--sample-second", "204" if args.video == "GZRCpEGmhS0" else "75"])
    path = bench.WORK / args.run
    if (path / (args.video + ".json")).exists():
        raise SystemExit("Use a fresh run name")
    log = logging.getLogger("substream.translator.llama_cpp")
    handler = RetryLog()
    with ExitStack() as stack:
        from core.service import live_player_service
        resolve_sugar = live_player_service.resolve_sugar
        def record_correction(segment, references):
            result = resolve_sugar(segment, references)
            if result.text != segment.text:
                corrections.append(dict(start=segment.start_sec, before=segment.text, after=result.text))
            return result
        stack.enter_context(patch.object(live_player_service, "resolve_sugar", record_correction))
        log.addHandler(handler)
        stack.callback(log.removeHandler, handler)
        for cls in (ParakeetOnnxAsrAdapter, FasterWhisperAsrAdapter):
            stack.enter_context(patch.object(cls, "transcribe_stream", generator(cls.transcribe_stream)))
        for name in ("_start_server", "translate_batch", "refine_batch", "_chat_complete"):
            stack.enter_context(patch.object(LlamaCppTranslator, name, timed(getattr(LlamaCppTranslator, name), name)))
        bench.main()
    data = json.loads((path / (args.video+".json")).read_text(encoding="utf8"))
    buckets = Counter()
    labels = [key for key, _, _ in events]
    points = sorted({t for _, a, b in events for t in (a, b)})
    for a,b in zip(points,points[1:]):
        active = {k for k,start,end in events if start < b and end > a}
        for k in ("_start_server","refine_batch","translate_batch","_chat_complete","asr"):
            if k in active:
                buckets[k] += b-a
                break
    total = data["subtitles_elapsed"]
    bench.write_json(path / (args.video+".profile.json"), dict(subtitles=total, first=data["first"],
        exclusive_seconds=dict(buckets), other_seconds=total-sum(buckets.values()), calls=dict(Counter(labels)),
        retry_log=retries, corrections=corrections, events=events))
if __name__ == "__main__":
    main()
