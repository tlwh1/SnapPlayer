"""Benchmark the E2B GGUF through the app helper with an in-memory model-ID alias."""

from __future__ import annotations

import json
import os
import argparse
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["LLAMA_ARG_REASONING"] = "off"
os.environ["LLAMA_ARG_THINK_BUDGET"] = "0"

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "substream-studio"))

import server
import psutil
import core.infra.translation.llama_cpp_adapter as adapter_module
from core.domain.models import AsrSegment, PipelineOptions
from core.infra.translation.prompt_utils import build_asr_line_hints
from core.service.translation_helper import translate_chunk_with_cache


REPORT_DIR = Path(__file__).resolve().parent
CORPUS = json.loads((REPORT_DIR / "benchmark-corpus.json").read_text(encoding="utf-8"))
MODEL_PATH = (
    Path(__file__).resolve().parents[2]
    / "apps"
    / "substream-studio"
    / "data"
    / "models"
    / "models--17slever17--translate-gemma-4-sub-e2b-GGUF"
    / "snapshots"
    / "dc7285667d34af7679d4d6b824d6565e7b69ec84"
    / "translate_gemma4_sub-E2B-Q4_K_XL.gguf"
)


class NoCache:
    def get(self, *args):
        return None

    def put(self, *args):
        pass


class Sampler:
    def __init__(self) -> None:
        self.proc = psutil.Process()
        self.peak_rss = 0
        self.peak_gpu_mb = 0
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _loop(self) -> None:
        while self.running:
            try:
                rss = self.proc.memory_info().rss
                for child in self.proc.children(recursive=True):
                    try:
                        rss += child.memory_info().rss
                    except (psutil.Error, OSError):
                        pass
                self.peak_rss = max(self.peak_rss, rss)
                p = subprocess.run(
                    ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if p.returncode == 0 and p.stdout.strip():
                    self.peak_gpu_mb = max(self.peak_gpu_mb, int(p.stdout.strip().splitlines()[0]))
            except Exception:
                pass
            time.sleep(0.25)

    def close(self) -> None:
        self.running = False
        self.thread.join(timeout=3)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--stock-id-detection", action="store_true")
    args = parser.parse_args()
    if not MODEL_PATH.is_file():
        raise FileNotFoundError(MODEL_PATH)

    # Optionally emulate a model-aware prompt path without editing app sources.
    if not args.stock_id_detection:
        adapter_module.is_translategemma_model = lambda _: True

    options = PipelineOptions(
        video_path=REPORT_DIR / "app-prompt-smoke.mp4",
        translator_backend="llm_local",
        translator_model=str(MODEL_PATH.resolve()),
        device=args.device,
        source_lang="ja",
        target_lang="ko",
        use_translation_cache=False,
        max_line_chars=22,
    )
    translator = server.shared_translator_registry.get_translator(options)
    sampler = Sampler()
    sampler.start()
    started = time.perf_counter()
    try:
        translator.warmup()
        load_sec = time.perf_counter() - started
        results = {}
        run_outputs = {}
        lang_timing = {}
        for lang in ("ja", "en"):
            pack = CORPUS[lang]
            items = pack["items"]
            segments = [
                AsrSegment(
                    index=i + 1,
                    start_sec=i * 3.3,
                    end_sec=i * 3.3 + 3.0,
                    text=item["source"],
                    language=lang,
                    speaker="S1" if i % 2 == 0 else "S2",
                    speaker_gender="female" if i % 2 == 0 else "male",
                )
                for i, item in enumerate(items)
            ]
            run_outputs[lang] = []
            lang_timing[lang] = []
            for repeat in range(args.repeats):
                inference_started = time.perf_counter()
                translated = translate_chunk_with_cache(
                    segments,
                    translator,
                    NoCache(),
                    source_lang=lang,
                    target_lang="ko",
                    model_cache_key=f"experiment:translate-gemma-4-sub-e2b-app-prompt-alias:{lang}:{repeat}",
                    use_cache=False,
                    context_before=pack["context"],
                    max_line_chars=22,
                    glossary=pack["glossary"],
                    reflection_pass=False,
                )
                lang_timing[lang].append(round(time.perf_counter() - inference_started, 3))
                run_outputs[lang].append([
                    {
                        "index": i + 1,
                        "source": items[i]["source"],
                        "reference": items[i]["reference"],
                        "criteria": items[i]["criteria"],
                        "translation": translated[i].translated_text,
                    }
                    for i in range(len(translated))
                ])
            results[lang] = run_outputs[lang][0]
        inference_sec = sum(sorted(values)[len(values) // 2] for values in lang_timing.values())
        adapter = translator.delegate
        detected_tg = adapter_module.is_translategemma_model(adapter._model_name)
        per_lang_median = {lang: sorted(values)[len(values) // 2] for lang, values in lang_timing.items()}
        cues_per_second = sum(len(rows) for rows in results.values()) / max(inference_sec, 1e-9)
        out = {
            "model": "17slever17/translate-gemma-4-sub-e2b-GGUF",
            "device": args.device,
            "host": {
                "cpu": platform.processor(),
                "logical_cpus": psutil.cpu_count(logical=True),
                "physical_memory_mb": round(psutil.virtual_memory().total / (1024 * 1024)),
            },
            "path": "actual app translate_chunk_with_cache -> adapter; " + ("stock model-ID detection" if args.stock_id_detection else "in-memory model-ID override only"),
            "adapter_model_name": adapter._model_name,
            "translategemma_id_detected": detected_tg,
            "prompt_mode": "app TranslateGemma prompt builder + JSON schema" if detected_tg else "app generic JSON/schema prompt",
            "reasoning": "off; budget 0 via inherited llama.cpp environment",
            "load_sec": round(load_sec, 3),
            "inference_sec_median_sum": round(inference_sec, 3),
            "cues": sum(len(rows) for rows in results.values()),
            "cues_per_sec_median": round(cues_per_second, 3),
            "repeats": args.repeats,
            "language_seconds_runs": lang_timing,
            "language_median_seconds": per_lang_median,
            "server_profile": {
                "parallel_groups": adapter._active_parallel_groups,
                "ctx_per_slot": adapter._active_ctx_per_slot,
                "fit_target_mb": adapter._active_fit_target_mb,
                "gpu_layers": adapter._active_gpu_layers,
            },
            "process_tree_peak_rss_mb": round(sampler.peak_rss / (1024 * 1024), 1),
            "gpu_memory_peak_mb": sampler.peak_gpu_mb,
            "run_outputs": run_outputs,
            "results": results,
        }
        detector = "stock" if args.stock_id_detection else "alias"
        path = REPORT_DIR / f"e2b-app-prompt-{args.device}-{detector}-results.json"
        path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
    finally:
        sampler.close()
        translator.unload()


if __name__ == "__main__":
    main()
