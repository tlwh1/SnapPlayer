"""Read llama.cpp slot intervals and throughput without counting parallel requests twice."""
import json
from pathlib import Path
import re
import sys

def summarize(path):
    intervals = []
    starts = {}
    total = {k: [0, 0] for k in ("prompt", "decode")}
    for line in path.read_text(encoding="utf8", errors="replace").splitlines():
        tm = re.match(r"(\d+)\.(\d+)\.(\d+)\.(\d+)", line)
        task = re.search(r"task (\d+) \|", line)
        if not tm or not task:
            continue
        m,s,ms,us = map(int,tm.groups())
        t = m*60+s+ms/1000+us/1e6
        key = task[1]
        if "processing task, is_child" in line:
            starts[key] = t
        if "stop processing:" in line and key in starts:
            intervals.append((starts.pop(key),t))
        timing = re.search(r"(prompt eval time| eval time) =\s*([\d.]+) ms /\s*(\d+) tokens",line)
        if timing:
            stat = total["prompt" if timing[1].startswith("prompt") else "decode"]
            stat[0] += float(timing[2])/1000
            stat[1] += int(timing[3])
    busy = right = 0.
    for start,end in sorted(intervals):
        busy += max(0., end-max(start,right))
        right = max(right,end)
    return dict(requests=len(intervals), server_busy_sec=round(busy,1),
                **{k: dict(tokens=n, tokens_per_sec=round(n/sec,1)) for k,(sec,n) in total.items() if sec})

if __name__ == "__main__":
    for name in sys.argv[1:]:
        print(name, json.dumps(summarize(Path(name))))

