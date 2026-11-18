"""Read-only review probes. Uses temporary files and mock engines; never loads AI models."""
from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.metadata
import io
import json
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "substream-studio"
sys.path.insert(0, str(APP))

from config import AppSettings
from core.domain.models import AsrSegment, LivePlayerOptions, PipelineOptions
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.registry import TranslatorRegistry
from core.service.live_player_service import LivePlayerSession
from core.service.translation_helper import translate_chunk_with_cache


def run():
    result = {"scope": "Synthetic probes; no ASR/LLM/TTS model inference; no live app mutation", "probes": {}}
    with tempfile.TemporaryDirectory(prefix="substream_review_") as td:
        temp = Path(td)
        settings = AppSettings(_env_file=None, temp_dir=temp / "tmp", cache_db_path=temp / "cache.db")

        class ContextTranslator:
            translator_id = "review_mock"
            calls = 0

            def translate_batch(self, texts, *, context_before=None, **kwargs):
                self.calls += 1
                return ["오른쪽이에요." if context_before == ["direction"] else "맞아요."] * len(texts)

        translator = ContextTranslator()
        cache = SqliteTranslationCache(temp / "cache.db")
        outputs = []
        for context, end in [(["direction"], 4.0), (["agreement"], 0.6)]:
            subs = translate_chunk_with_cache(
                [AsrSegment(1, 0, end, "Right.", language="en")], translator, cache,
                source_lang="en", target_lang="ko", model_cache_key="review:model",
                use_cache=True, context_before=context,
            )
            outputs.append(subs[0].translated_text)
        result["probes"]["context_and_duration_cache"] = {
            "contexts": ["direction", "agreement"], "durations_sec": [4.0, 0.6],
            "outputs": outputs, "translator_calls": translator.calls,
            "finding_reproduced": outputs[0] == outputs[1] and translator.calls == 1,
        }

        with patch("core.infra.translation.registry.LlamaCppTranslator", side_effect=lambda **kw: SimpleNamespace(**kw)):
            registry = TranslatorRegistry(settings)
            cuda = registry.get_translator(PipelineOptions(video_path=temp / "none.mp4", device="cuda"))
            cpu = registry.get_translator(PipelineOptions(video_path=temp / "none.mp4", device="cpu"))
            result["probes"]["translator_device_identity"] = {
                "same_instance": cuda is cpu, "second_requested_device": "cpu", "actual_adapter_device": cpu.device,
            }

        session = LivePlayerSession("review", LivePlayerOptions(video_path=temp / "none.mp4", use_saved_state=False), settings, None, None, None, None)
        _, queue = session.subscribe_with_snapshot()
        with session._cond:
            for i in range(5000):
                session._publish_locked({"type": "progress", "i": i})
        result["probes"]["slow_subscriber_queue"] = {
            "published_events": 5000, "queued_events": queue.qsize(), "maxsize": queue.maxsize,
            "tier2_maxsize": session._tier2_queue.maxsize,
        }
        session.unsubscribe(queue)

        # Execute the exact upload endpoint body in isolation, without importing server globals.
        tree = ast.parse((APP / "server.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "upload_video")
        fn.decorator_list = []
        module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), fn], type_ignores=[])
        namespace = {"Path": Path, "settings": settings, "uuid": uuid, "__file__": str(temp / "apps" / "substream-studio" / "server.py"), "File": lambda *a, **k: None}
        exec(compile(ast.fix_missing_locations(module), "server.upload_video", "exec"), namespace)
        original = temp / "Downloads" / "review_collision.mp4"
        original.parent.mkdir()
        original.write_bytes(b"AAAA")

        class Upload:
            filename = "review_collision.mp4"
            stream = io.BytesIO(b"BBBB")

            async def read(self, amount):
                return self.stream.read(amount)

        with patch.object(Path, "home", return_value=temp):
            upload_result = asyncio.run(namespace["upload_video"](Upload()))
        chosen = Path(upload_result["path"]).read_bytes()
        result["probes"]["upload_same_name_size"] = {
            "uploaded_bytes": "BBBB", "selected_bytes": chosen.decode("ascii"),
            "wrong_file_selected": chosen != b"BBBB",
        }

    sources = []
    for folder in (APP, APP / "core", APP / "ui", APP / "tests"):
        if folder == APP:
            sources.extend(folder.glob("*.py"))
        elif folder.name == "ui":
            sources.extend(p for p in folder.iterdir() if p.suffix in {".js", ".html", ".css"})
        else:
            sources.extend(p for p in folder.rglob("*") if p.is_file() and p.suffix in {".py", ".cjs"})
    result["source_files"] = [
        {"file": str(p.relative_to(ROOT)).replace("\\", "/"), "lines": len(p.read_text(encoding="utf-8").splitlines()), "bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
        for p in sorted(sources)
    ]
    result["versions"] = {}
    for package in ["faster-whisper", "ctranslate2", "transformers", "torch", "fastapi", "uvicorn", "pydantic", "httpx", "supertonic", "onnxruntime", "yt-dlp", "pytest"]:
        try:
            result["versions"][package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            result["versions"][package] = "not installed in main venv"
    output = Path(__file__).with_name("audit-evidence.json")
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"probes": result["probes"], "versions": result["versions"], "source_count": len(result["source_files"])}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
