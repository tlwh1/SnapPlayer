"""Exercise cached GGUFs and recovery through the production translation helper."""
from __future__ import annotations

import json
import gc
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps/substream-studio"
sys.path.insert(0, str(APP))
os.environ["HF_HUB_OFFLINE"] = "1"

from core.domain.models import AsrSegment
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator, _TranslationOutputLimitError, infer_gguf_filename
from core.service.translation_helper import translate_chunk_with_cache


def main():
    corpus = json.loads((ROOT / "reports/substream-studio-improvements-2026-11-16/benchmark-corpus.json").read_text(encoding="utf-8"))
    results = {"scope": "Cached GPU models, production helper, 24 baseline cues plus injected empty/malformed responses. One run per case.", "models": {}}
    with tempfile.TemporaryDirectory() as tmp:
        temp = Path(tmp)
        runtime = temp / "runtime"
        runtime.mkdir()
        for binary in (APP / "data/runtime/llama_cpp").iterdir():
            if binary.suffix == ".dll" or binary.name == "llama-server.exe":
                try:
                    os.link(binary, runtime / binary.name)
                except OSError:
                    shutil.copy2(binary, runtime / binary.name)
        for model in ("unsloth/gemma-3-12b-it-GGUF", "17slever17/translate-gemma-4-sub-e2b-GGUF"):
            folder = APP / "data/models" / ("models--" + model.replace("/", "--"))
            checkpoints = list((folder / "snapshots").glob("*/" + infer_gguf_filename(model)))
            if not checkpoints:
                results["models"][model] = {"skipped": "Checkpoint is no longer installed locally."}
                continue
            translator = LlamaCppTranslator(model_name=model, device="cuda", cache_dir=APP / "data/models",
                                            runtime_dir=runtime, group_size=4, parallel_groups=3,
                                            ctx_per_slot=1536, fit_target_mb=4500)
            translator._resolve_gguf_path = lambda: checkpoints[0]
            cache = SqliteTranslationCache(temp / "cache.db")
            outcome = {"baseline": {}, "recovery": {}}
            try:
                translator.warmup()
                for language in ("ja", "en"):
                    pack = corpus[language]
                    cues = [AsrSegment(i + 1, i * 3.3, i * 3.3 + 3, item["source"], language=language)
                            for i, item in enumerate(pack["items"])]
                    began = time.perf_counter()
                    output = translate_chunk_with_cache(cues, translator, cache, source_lang=language,
                        target_lang="ko", model_cache_key=model, use_cache=False,
                        context_before=pack["context"], glossary=pack["glossary"])
                    assert len(output) == len(cues)
                    assert all(s.translated_text.strip() for s in output)
                    outcome["baseline"][language] = {"sec": round(time.perf_counter() - began, 3),
                        "rows": [{"source": s.source_text, "translation": s.translated_text} for s in output]}
                original = translator._chat_complete
                for name, invalid in {
                    "two_empty": ["", ""],
                    "null_json": ['{"translations":[{"id":1,"text":null}]}'],
                    "wrong_count": ['{"translations":[]}'],
                    "length_limit": [_TranslationOutputLimitError("injected output limit")],
                }.items():
                    injected = list(invalid)
                    calls = []
                    def chat(*args, **kwargs):
                        calls.append(bool(kwargs.get("response_format")))
                        response = injected.pop(0) if injected else original(*args, **kwargs)
                        if isinstance(response, Exception):
                            raise response
                        return response
                    translator._chat_complete = chat
                    cue = AsrSegment(1, 0, 2, "We leave now.", language="en")
                    out = translate_chunk_with_cache([cue], translator, cache, source_lang="en", target_lang="ko",
                        model_cache_key=f"{model}:{name}", use_cache=True, context_before=[])
                    assert len(out) == 1 and out[0].translated_text.strip()
                    assert out[0].translated_text != cue.text
                    second = translate_chunk_with_cache([cue], translator, cache, source_lang="en", target_lang="ko",
                        model_cache_key=f"{model}:{name}", use_cache=True, context_before=[])
                    assert second[0].translated_text == out[0].translated_text
                    outcome["recovery"][name] = {"translation": out[0].translated_text, "chat_calls": len(calls),
                                                "invalid_responses": len(invalid), "cache_hit": True}
                    translator._chat_complete = original
            finally:
                translator.unload()
            results["models"][model] = outcome
        gc.collect()
    destination = Path(__file__).with_name("real-model-results.json")
    destination.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value if "skipped" in value else {
        "baseline_rows": sum(len(v["rows"]) for v in value["baseline"].values()),
        "recovery": value["recovery"]} for key, value in results["models"].items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
