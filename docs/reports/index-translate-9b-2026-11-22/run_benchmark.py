"""Index-Translate-9B (Q4_K_M / Q8_0) vs SnapPlayer 기존 설치 모델(Gemma-3 12B / E2B) 비교 벤치마크."""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT_DIR))

import psutil
from huggingface_hub import hf_hub_download

import core.infra.translation.llama_cpp_adapter as llama_cpp_mod
import server
from core.domain.models import AsrSegment, PipelineOptions
from core.runtime_env import get_gpu_status
from core.service.translation_helper import translate_chunk_with_cache


OUT_DIR = Path(__file__).resolve().parent
CORPUS = json.loads((OUT_DIR / "benchmark-corpus.json").read_text(encoding="utf-8"))
REPEATS = 3
LANGUAGES = ("ja", "en", "zh")


class NoCache:
    def get(self, *args: Any) -> None:
        return None

    def put(self, *args: Any) -> None:
        pass


class ResourceSampler:
    """벤치마크 프로세스 트리 RSS와 시스템 전체 GPU 메모리/사용률을 주기적으로 샘플링합니다."""

    def __init__(self) -> None:
        self.proc = psutil.Process()
        self.lock = threading.Lock()
        self.running = True
        self.phase = "startup"
        self.rows: dict[str, dict[str, Any]] = {}
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def set_phase(self, name: str) -> None:
        with self.lock:
            self.phase = name

    def _loop(self) -> None:
        while self.running:
            try:
                proc_mb = self.proc.memory_info().rss / (1024 * 1024)
                for child in self.proc.children(recursive=True):
                    try:
                        proc_mb += child.memory_info().rss / (1024 * 1024)
                    except (psutil.Error, OSError):
                        pass
                proc_res = subprocess.run(
                    [
                        "nvidia-smi",
                        "--query-gpu=memory.used,utilization.gpu",
                        "--format=csv,noheader,nounits",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if proc_res.returncode == 0 and proc_res.stdout.strip():
                    fields = proc_res.stdout.strip().splitlines()[0].split(",")
                    gpu_mb, gpu_util = int(fields[0].strip()), int(fields[1].strip())
                    with self.lock:
                        entry = self.rows.setdefault(
                            self.phase,
                            {
                                "peak_process_tree_rss_mb": 0.0,
                                "peak_gpu_used_mb": 0,
                                "peak_gpu_util_percent": 0,
                                "samples": 0,
                            },
                        )
                        entry["peak_process_tree_rss_mb"] = round(
                            max(entry["peak_process_tree_rss_mb"], proc_mb), 1
                        )
                        entry["peak_gpu_used_mb"] = max(entry["peak_gpu_used_mb"], gpu_mb)
                        entry["peak_gpu_util_percent"] = max(entry["peak_gpu_util_percent"], gpu_util)
                        entry["samples"] += 1
            except Exception:
                pass
            time.sleep(0.35)

    def close(self) -> None:
        self.running = False
        self.thread.join(timeout=3)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return json.loads(json.dumps(self.rows))


def make_segments(language: str, items: list[dict[str, str]]) -> list[AsrSegment]:
    return [
        AsrSegment(
            index=i + 1,
            start_sec=i * 3.3,
            end_sec=i * 3.3 + max(1.4, min(4.8, len(item["source"]) * 0.17)),
            text=item["source"],
            language=language,
            speaker=("S1" if i % 2 == 0 else "S2"),
            speaker_gender=("female" if i % 2 == 0 else "male"),
        )
        for i, item in enumerate(items)
    ]


def _install_index_translate_popen_hook() -> None:
    """Index-Translate-9B 실행 시 생각(<think>) 토큰 생성을 끄는 llama-server 인자를 자동 주입합니다."""
    orig_popen = llama_cpp_mod.subprocess.Popen

    def patched_popen(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(cmd, list) and cmd and "llama-server" in str(cmd[0]).lower():
            joined = " ".join(str(x) for x in cmd).lower()
            if "index-translate" in joined and "--reasoning" not in cmd:
                cmd = list(cmd) + [
                    "--reasoning",
                    "off",
                    "--reasoning-budget",
                    "0",
                    "--chat-template-kwargs",
                    '{"enable_thinking":false}',
                ]
        return orig_popen(cmd, *args, **kwargs)

    llama_cpp_mod.subprocess.Popen = patched_popen  # type: ignore[assignment]


def _resolve_model_spec(spec: dict[str, str], cache_dir: Path) -> tuple[str, Path]:
    if "local_repo" in spec:
        gguf = Path(
            hf_hub_download(
                repo_id=spec["local_repo"],
                filename=spec["filename"],
                cache_dir=str(cache_dir),
                local_files_only=True,
            )
        )
        return spec["local_repo"], gguf
    gguf = Path(
        hf_hub_download(
            repo_id=spec["hf_repo"],
            filename=spec["filename"],
            cache_dir=str(cache_dir),
            local_files_only=False,
        )
    )
    return str(gguf.resolve()), gguf


def _run_native_prompt_pass(adapter: Any, corpus: dict[str, Any]) -> dict[str, Any]:
    """Index-Translate-9B 공식 README 단일 문장 프롬프트 모드로 추가 참고 측정을 수행합니다."""
    client, base_url = adapter._ensure_started()
    native_results: dict[str, Any] = {}
    for lang in LANGUAGES:
        items = corpus[lang]["items"]
        rows: list[dict[str, Any]] = []
        started = time.perf_counter()
        for idx, item in enumerate(items, start=1):
            prompt = (
                "请将以下文本翻译为Korean，直接输出翻译结果，不要进行任何解释。\n\n"
                f"{item['source']}"
            )
            payload = {
                "model": adapter._model_name,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.0,
                "max_tokens": 256,
                "cache_prompt": False,
            }
            resp = client.post(f"{base_url}/v1/chat/completions", json=payload)
            resp.raise_for_status()
            content = (
                resp.json()
                .get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
                .strip()
            )
            rows.append(
                {
                    "index": idx,
                    "source": item["source"],
                    "translation": content,
                }
            )
        elapsed = time.perf_counter() - started
        native_results[lang] = {
            "elapsed_sec": round(elapsed, 3),
            "cues_per_sec": round(len(items) / elapsed, 3),
            "outputs": rows,
        }
    return native_results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    parser.add_argument("--index-q4-only", action="store_true")
    parser.add_argument("--language", choices=LANGUAGES, action="append")
    parser.add_argument("--repeats", type=int, choices=range(1, 11), default=REPEATS)
    parser.add_argument("--output", type=Path, default=OUT_DIR / "benchmark-results.json")
    args = parser.parse_args()
    languages = tuple(dict.fromkeys(args.language or LANGUAGES))
    _install_index_translate_popen_hook()
    gpu = get_gpu_status(refresh=True)
    if args.device == "cuda" and not gpu.cuda_available:
        raise RuntimeError(f"CUDA unavailable: {gpu}")

    cache_dir = server.settings.resolve_path(server.settings.models_cache_dir)
    model_specs = [
        {
            "label": "Gemma-3 12B (Q4_K_M)",
            "key": "gemma3_12b_q4",
            "local_repo": "unsloth/gemma-3-12b-it-GGUF",
            "filename": "gemma-3-12b-it-Q4_K_M.gguf",
            "is_index": False,
        },
        {
            "label": "TranslateGemma E2B (Q4_K_XL)",
            "key": "translategemma_e2b",
            "local_repo": "17slever17/translate-gemma-4-sub-e2b-GGUF",
            "filename": "translate_gemma4_sub-E2B-Q4_K_XL.gguf",
            "is_index": False,
        },
        {
            "label": "Index-Translate-9B (Q4_K_M)",
            "key": "index_9b_q4_k_m",
            "hf_repo": "IndexTeam/Index-Translate-9B-GGUF",
            "filename": "Index-Translate-9B.Q4_K_M.gguf",
            "is_index": True,
        },
        {
            "label": "Index-Translate-9B (Q8_0)",
            "key": "index_9b_q8_0",
            "hf_repo": "IndexTeam/Index-Translate-9B-GGUF",
            "filename": "Index-Translate-9B.Q8_0.gguf",
            "is_index": True,
        },
    ]

    if args.index_q4_only:
        model_specs = [spec for spec in model_specs if spec["key"] == "index_9b_q4_k_m"]

    results: dict[str, Any] = {
        "date": "2026-11-22",
        "method": (
            "SnapPlayer 번역 파이프라인(translate_chunk_with_cache + shared_translator_registry), "
            "번역 저장 캐시와 전체 Reflection 비활성화. "
            "Index-Translate-9B는 reasoning 비활성화."
        ),
        "requested_device": args.device,
        "repeats_per_language": args.repeats,
        "corpus_counts": {lang: len(CORPUS[lang]["items"]) for lang in languages},
        "hardware": {
            "device_name": gpu.device_name,
            "total_vram_mb": gpu.total_vram_mb,
            "baseline_used_vram_mb": gpu.used_vram_mb,
            "cuda_available": gpu.cuda_available,
        },
        "models": {},
    }

    registry = server.shared_translator_registry
    cache = NoCache()

    for spec in model_specs:
        key = spec["key"]
        label = spec["label"]
        translator_model, gguf_path = _resolve_model_spec(spec, cache_dir)
        print(f"[{key}] preparing translator: {gguf_path.name}", flush=True)

        options = PipelineOptions(
            video_path=OUT_DIR / "synthetic-no-media.mp4",
            translator_backend="llm_local",
            translator_model=translator_model,
            device=args.device,
            source_lang="ja",
            target_lang="ko",
            use_translation_cache=False,
            max_line_chars=22,
        )
        translator = registry.get_translator(options)
        adapter = translator.delegate

        sampler = ResourceSampler()
        sampler.start()
        load_started = time.perf_counter()
        translator.warmup()
        load_sec = time.perf_counter() - load_started
        sampler.set_phase("inference")

        outputs: dict[str, list[dict[str, Any]]] = {}
        timings: dict[str, list[float]] = {lang: [] for lang in languages}
        cue_ready: dict[str, list[float]] = {lang: [] for lang in languages}

        for lang in languages:
            pack = CORPUS[lang]
            segments = make_segments(lang, pack["items"])
            for repeat in range(args.repeats):
                ready: list[tuple[float, int]] = []
                started = time.perf_counter()
                translated = translate_chunk_with_cache(
                    segments,
                    translator,
                    cache,
                    source_lang=lang,
                    target_lang="ko",
                    model_cache_key=f"benchmark:{key}",
                    use_cache=False,
                    context_before=pack["context"],
                    max_line_chars=22,
                    glossary=pack["glossary"],
                    reflection_pass=False,
                    on_partial_translated=lambda subs: ready.extend(
                        (time.perf_counter() - started, s.index) for s in subs
                    ),
                )
                elapsed = time.perf_counter() - started
                timings[lang].append(round(elapsed, 3))
                cue_ready[lang].append(round(min((t for t, _ in ready), default=elapsed), 3))
                if repeat == 0:
                    outputs[lang] = [
                        {
                            "index": i + 1,
                            "source": pack["items"][i]["source"],
                            "reference": pack["items"][i]["reference"],
                            "criteria": pack["items"][i]["criteria"],
                            "translation": s.translated_text,
                        }
                        for i, s in enumerate(translated)
                    ]
                print(
                    f"[{key}] {lang} run {repeat + 1}/{args.repeats}: {elapsed:.2f}s ({len(translated)} cues)",
                    flush=True,
                )

        native_single = _run_native_prompt_pass(adapter, CORPUS) if spec["is_index"] and not args.index_q4_only else None

        adapter_profile = {
            "group_size": adapter._group_size,
            "parallel_groups": adapter._active_parallel_groups,
            "context_per_slot": adapter._active_ctx_per_slot,
            "fit_target_mb": adapter._active_fit_target_mb,
            "gpu_layers": 0 if args.device == "cpu" else adapter._active_gpu_layers,
            "hybrid_offload": adapter._active_hybrid_mode,
        }
        samples = sampler.snapshot()
        sampler.close()

        summary: dict[str, Any] = {}
        total_cues = 0
        total_sec = 0.0
        for lang in languages:
            runs = timings[lang]
            med = statistics.median(sorted(runs))
            total_sec += sum(runs)
            total_cues += len(CORPUS[lang]["items"]) * args.repeats
            summary[lang] = {
                "runs_sec": runs,
                "median_sec": round(med, 3),
                "cues_per_sec": round(len(CORPUS[lang]["items"]) / med, 3),
                "median_first_cue_sec": round(statistics.median(sorted(cue_ready[lang])), 3),
            }

        results["models"][key] = {
            "label": label,
            "model_id": spec.get("local_repo") or spec.get("hf_repo"),
            "filename": gguf_path.name,
            "gguf_bytes": gguf_path.stat().st_size,
            "model_server_startup_sec": round(load_sec, 3),
            "production_runtime_profile": adapter_profile,
            "timings": summary,
            "aggregate_cues_per_sec": round(total_cues / total_sec, 3),
            "sampled_resource_peaks": samples,
            "outputs_first_run": outputs,
            "native_single_prompt": native_single,
        }
        print(
            f"[{key}] startup={load_sec:.2f}s, aggregate={results['models'][key]['aggregate_cues_per_sec']:.2f} cues/s",
            flush=True,
        )
        translator.unload()

    out_path = args.output
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved results to {out_path}", flush=True)


if __name__ == "__main__":
    main()
