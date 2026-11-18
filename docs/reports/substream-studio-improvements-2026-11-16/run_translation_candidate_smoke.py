"""Smoke the subtitle-specific GGUF through the app's real translation path."""

from __future__ import annotations

import json
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "substream-studio"))

import psutil
import server
from config import AppSettings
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


class NoReflectionCache(NoCache):
    pass


def segments_for(language: str, items: list[dict]) -> list[AsrSegment]:
    return [
        AsrSegment(
            index=i + 1,
            start_sec=i * 3.3,
            end_sec=i * 3.3 + max(1.4, min(4.8, len(item["source"]) * 0.17)),
            text=item["source"],
            language=language,
            speaker="S1" if i % 2 == 0 else "S2",
            speaker_gender="female" if i % 2 == 0 else "male",
        )
        for i, item in enumerate(items)
    ]


def main() -> None:
    if not MODEL_PATH.is_file():
        raise FileNotFoundError(MODEL_PATH)
    pack = CORPUS["ja"]
    items = pack["items"][:3]
    asr_segments = segments_for("ja", items)
    hints = build_asr_line_hints(asr_segments, target_lang="ko")
    options = PipelineOptions(
        video_path=REPORT_DIR / "synthetic-no-media.mp4",
        translator_backend="llm_local",
        translator_model=str(MODEL_PATH.resolve()),
        device="cuda",
        source_lang="ja",
        target_lang="ko",
        use_translation_cache=False,
        max_line_chars=22,
    )
    translator = server.shared_translator_registry.get_translator(options)
    sampler = Sampler()
    sampler.start()
    start = time.perf_counter()
    try:
        translator.warmup()
        load_sec = time.perf_counter() - start
        inference_start = time.perf_counter()
        result = translate_chunk_with_cache(
            asr_segments,
            translator,
            NoReflectionCache(),
            source_lang="ja",
            target_lang="ko",
            model_cache_key="experiment:translate-gemma-4-sub-e2b",
            use_cache=False,
            context_before=pack["context"],
            max_line_chars=22,
            glossary=pack["glossary"],
            reflection_pass=False,
        )
        inference_sec = time.perf_counter() - inference_start
        adapter = translator.delegate
        evidence = {
            "model": "17slever17/translate-gemma-4-sub-e2b-GGUF",
            "file_bytes": MODEL_PATH.stat().st_size,
            "runtime_version": subprocess.run(
                [str((Path("apps/substream-studio/data/runtime/llama_cpp/llama-server.exe")).resolve()), "--version"],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout.strip(),
            "profile": {
                "parallel_groups": adapter._active_parallel_groups,
                "ctx_per_slot": adapter._active_ctx_per_slot,
                "fit_target_mb": adapter._active_fit_target_mb,
                "gpu_layers": adapter._active_gpu_layers,
                "hybrid_offload": adapter._active_hybrid_mode,
            },
            "load_sec": round(load_sec, 3),
            "inference_sec": round(inference_sec, 3),
            "cues": len(result),
            "cue_per_sec": round(len(result) / max(inference_sec, 1e-9), 3),
            "process_tree_peak_rss_mb": round(sampler.peak_rss / (1024 * 1024), 1),
            "gpu_memory_peak_mb": sampler.peak_gpu_mb,
            "outputs": [
                {
                    "index": i + 1,
                    "source": items[i]["source"],
                    "reference": items[i]["reference"],
                    "criteria": items[i]["criteria"],
                    "translation": result[i].translated_text,
                }
                for i in range(len(result))
            ],
            "scope": "3 Japanese lines · production app translation helper/prompt · one run · not a quality score",
        }
        print(json.dumps(evidence, ensure_ascii=False, indent=2), flush=True)
        (REPORT_DIR / "e2b-smoke-results.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    finally:
        sampler.close()
        translator.unload()


if __name__ == "__main__":
    main()
