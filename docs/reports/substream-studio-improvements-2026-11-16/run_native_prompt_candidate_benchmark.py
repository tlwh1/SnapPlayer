"""Benchmark the downloaded subtitle-tuned E2B GGUF with its model-card prompt."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "substream-studio"))

import psutil
import server
from core.domain.models import PipelineOptions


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


def prompt_for(language: str, item: dict, pack: dict) -> list[dict[str, str]]:
    source_language = "Japanese" if language == "ja" else "English"
    rules = f"Terminology: {pack['glossary']}" if pack.get("glossary") else ""
    system = (
        f"TASK: Translate {source_language} subtitles into Korean.\n"
        f"RULES: {rules}\n"
        "STYLE: natural, conversational Korean suitable for video dubbing.\n"
        "Translate only CURRENT_SOURCE. PREVIOUS_SOURCE and PREVIOUS_TRANSLATION are context only. "
        "Preserve meaning, tone, slang, profanity, uncertainty, repetitions and incomplete speech. "
        "Return only the final translation without labels or commentary."
    )
    user = f"[CURRENT_SOURCE]\n{item['source']}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not MODEL_PATH.is_file():
        raise FileNotFoundError(MODEL_PATH)
    # The model family can spend its entire short-translation budget thinking.
    # Test llama.cpp's documented zero-token reasoning budget as a separate condition.
    os.environ["LLAMA_ARG_THINK_BUDGET"] = "0"
    os.environ["LLAMA_ARG_REASONING"] = "off"
    options = PipelineOptions(
        video_path=REPORT_DIR / "native-prompt-experiment.mp4",
        translator_backend="llm_local",
        translator_model=str(MODEL_PATH.resolve()),
        device="cuda",
        source_lang="ja",
        target_lang="ko",
        use_translation_cache=False,
        max_line_chars=22,
    )
    translator = server.shared_translator_registry.get_translator(options)
    adapter = translator.delegate
    sampler = Sampler()
    evidence: dict = {
        "model": "17slever17/translate-gemma-4-sub-e2b-GGUF",
        "prompt_source": "model card, task and subtitle translation format",
        "reasoning_budget": 0,
        "reasoning": "off",
        "file_bytes": MODEL_PATH.stat().st_size,
        "results": {},
    }
    sampler.start()
    try:
        load_start = time.perf_counter()
        client, base_url = adapter._ensure_started()
        evidence["load_sec"] = round(time.perf_counter() - load_start, 3)
        evidence["server_profile"] = {
            "parallel_groups": adapter._active_parallel_groups,
            "ctx_per_slot": adapter._active_ctx_per_slot,
            "fit_target_mb": adapter._active_fit_target_mb,
            "gpu_layers": adapter._active_gpu_layers,
            "hybrid_offload": adapter._active_hybrid_mode,
        }
        runtime = subprocess.run(
            [str((Path("apps/substream-studio/data/runtime/llama_cpp/llama-server.exe")).resolve()), "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        evidence["runtime_version"] = runtime.stdout.strip()

        for language in ("ja", "en"):
            pack = CORPUS[language]
            items = pack["items"]
            rows = []
            for index, item in enumerate(items):
                messages = prompt_for(language, item, pack)
                start = time.perf_counter()
                response = client.post(
                    f"{base_url}/v1/chat/completions",
                    json={
                        "model": adapter._model_name,
                        "messages": messages,
                        "temperature": 0,
                        "max_tokens": 128,
                    },
                    timeout=180,
                )
                elapsed = time.perf_counter() - start
                response.raise_for_status()
                body = response.json()
                choice = body["choices"][0]
                usage = body.get("usage", {})
                rows.append({
                    "index": index + 1,
                    "source": item["source"],
                    "reference": item["reference"],
                    "criteria": item["criteria"],
                    "translation": choice["message"]["content"].strip(),
                    "finish_reason": choice.get("finish_reason"),
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "completion_tokens": usage.get("completion_tokens"),
                    "latency_sec": round(elapsed, 3),
                })
            evidence["results"][language] = rows

        evidence["latency"] = {
            language: {
                "mean_sec": round(sum(x["latency_sec"] for x in rows) / len(rows), 3),
                "p50_sec": round(sorted(x["latency_sec"] for x in rows)[len(rows) // 2], 3),
                "p95_sec": round(sorted(x["latency_sec"] for x in rows)[max(0, int(len(rows) * .95) - 1)], 3),
                "total_sec": round(sum(x["latency_sec"] for x in rows), 3),
            }
            for language, rows in evidence["results"].items()
        }
        evidence["process_tree_peak_rss_mb"] = round(sampler.peak_rss / (1024 * 1024), 1)
        evidence["gpu_memory_peak_mb"] = sampler.peak_gpu_mb
        evidence["scope"] = "24 short bilingual subtitle prompts, one deterministic run; model-card native system/user prompt; no audio generation"
        out = REPORT_DIR / "e2b-native-prompt-reasoning-off-results.json"
        out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(evidence, ensure_ascii=False, indent=2), flush=True)
    finally:
        sampler.close()
        translator.unload()


if __name__ == "__main__":
    main()
