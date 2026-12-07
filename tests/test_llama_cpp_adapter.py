"""llama.cpp GGUF 병렬 번역 어댑터 및 레지스트리 라우팅 단위 테스트."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from config import AppSettings
from core.domain.models import PipelineOptions
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator, _TranslationCapacityError, infer_gguf_filename
from core.infra.translation.local_llm_adapter import LocalLlmTranslator
from core.infra.translation.registry import TranslatorRegistry


@pytest.mark.parametrize(
    "model_name,reasoning_disabled",
    [
        ("unsloth/gemma-3-12b-it-GGUF", False),
        ("17slever17/translate-gemma-4-sub-e2b-GGUF", True),
    ],
)
def test_llama_cpp_fits_gpu_memory_and_reuses_server(
    tmp_path: Path, monkeypatch: Any, model_name: str, reasoning_disabled: bool,
) -> None:
    from types import SimpleNamespace

    tr = LlamaCppTranslator(model_name=model_name, runtime_dir=tmp_path)
    commands = []

    class Process:
        returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0

        def wait(self, **kwargs):
            return self.returncode

    class Client:
        def __init__(self, **kwargs):
            pass

        def get(self, url):
            return SimpleNamespace(status_code=200)

        def close(self):
            pass

    def spawn(cmd, **kwargs):
        commands.append(cmd)
        return Process()

    module = "core.infra.translation.llama_cpp_adapter"
    monkeypatch.setattr(f"{module}.select_device", lambda device: "cuda")
    monkeypatch.setattr(f"{module}.assign_to_process_job", lambda proc: None)
    monkeypatch.setattr(f"{module}.subprocess.Popen", spawn)
    monkeypatch.setattr(f"{module}.httpx.Client", Client)
    monkeypatch.setattr(f"{module}.release_cuda_memory", lambda: None)
    monkeypatch.setattr(tr, "_ensure_runtime_binary", lambda: tmp_path / "llama-server.exe")
    monkeypatch.setattr(tr, "_resolve_gguf_path", lambda: tmp_path / "model.gguf")
    try:
        first = tr._ensure_started()
        assert tr._ensure_started() == first
        assert len(commands) == 1
        cmd = commands[0]
        assert cmd[cmd.index("-ngl") + 1] == "auto"
        assert cmd[cmd.index("--fit-target") + 1] == "2048"
        assert ("--reasoning" in cmd) is reasoning_disabled
        if reasoning_disabled:
            assert cmd[cmd.index("--reasoning") + 1] == "off"
            assert cmd[cmd.index("--reasoning-budget") + 1] == "0"
    finally:
        tr.unload()


@pytest.mark.parametrize("message,devices,allow_cpu_fallback", [
    ("cudaMalloc failed: out of memory", ["cuda", "cpu"], True),
    ("unable to allocate CUDA0 buffer", ["cuda", "cpu"], True),
    ("invalid GGUF file", ["cuda"], True),
    ("cudaMalloc failed: out of memory", ["cuda"], False),
])
def test_llama_cpp_startup_only_retries_memory_errors_on_cpu(
    tmp_path: Path, monkeypatch: Any, message: str, devices: list[str], allow_cpu_fallback: bool,
) -> None:
    tr = LlamaCppTranslator(runtime_dir=tmp_path)
    seen = []
    monkeypatch.setattr("core.infra.translation.llama_cpp_adapter.select_device", lambda device: "cuda")
    monkeypatch.setattr(tr, "_ensure_runtime_binary", lambda: tmp_path / "llama-server.exe")
    monkeypatch.setattr(tr, "_resolve_gguf_path", lambda: tmp_path / "model.gguf")

    def start(exe, model, device):
        seen.append(device)
        if device == "cuda":
            raise RuntimeError(message)
        return "cpu-client", "cpu-url"

    monkeypatch.setattr(tr, "_start_server", start)
    if len(devices) == 2:
        assert tr._ensure_started(allow_cpu_fallback=allow_cpu_fallback) == ("cpu-client", "cpu-url")
    else:
        with pytest.raises(RuntimeError, match=message):
            tr._ensure_started(allow_cpu_fallback=allow_cpu_fallback)
    assert seen == devices


def test_registry_routes_gguf_to_llama_cpp_and_bnb_to_transformers(tmp_path: Path) -> None:
    settings = AppSettings(models_cache_dir=tmp_path / "models", llama_cpp_dir=tmp_path / "rt")
    registry = TranslatorRegistry(settings)

    gguf_tr = registry.get_translator(
        PipelineOptions(
            video_path=tmp_path / "v.mp4",
            translator_backend="llm_local",
            translator_model="unsloth/gemma-3-12b-it-GGUF",
        )
    )
    bnb_tr = registry.get_translator(
        PipelineOptions(
            video_path=tmp_path / "v.mp4",
            translator_backend="llm_local",
            translator_model="unsloth/gemma-3-12b-it-bnb-4bit",
        )
    )

    assert isinstance(gguf_tr.delegate, LlamaCppTranslator)
    assert gguf_tr._group_size == settings.live_gguf_group_size
    assert gguf_tr.is_loaded is False
    assert isinstance(bnb_tr.delegate, LocalLlmTranslator)
    assert gguf_tr.scheduler is bnb_tr.scheduler
    assert infer_gguf_filename("unsloth/gemma-3-12b-it-GGUF") == "gemma-3-12b-it-Q4_K_M.gguf"


def test_default_parallel_translation_keeps_each_cue_in_its_own_request(monkeypatch: Any) -> None:
    import json

    tr = LlamaCppTranslator()
    prompts = []
    lock = threading.Lock()

    def chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        assert cache_prompt is True
        assert response_format and response_format["type"] == "json_schema"
        prompt = messages[-1]["content"]
        with lock:
            prompts.append(prompt)
        assert "[Lines to translate (1)]" in prompt
        current = prompt.split("[Lines to translate (1)]\n1. ", 1)[1].split("\n", 1)[0]
        return json.dumps({"translations": [f"KO({current})"]}, ensure_ascii=False)

    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://test"))
    monkeypatch.setattr(tr, "_chat_complete", chat)
    cues = [f"CUE_{i}" for i in range(12)]
    assert tr.translate_batch(cues, source_lang="en", target_lang="ko") == [f"KO({cue})" for cue in cues]
    assert len(prompts) == len(cues)


@pytest.mark.parametrize("failure", ["input_limit", "server_limit", "output_limit", "bad_request"])
def test_request_capacity_errors_do_not_restart_parallel_server(monkeypatch: Any, failure: str) -> None:
    import httpx

    tr = LlamaCppTranslator(ctx_per_slot=1024)
    chats = []
    unloads = []

    def handler(request):
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "chat template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * (1160 if failure == "input_limit" else 100)})
        chats.append(request)
        if failure == "server_limit":
            return httpx.Response(400, json={"error": {"message": "request exceeds the available context size"}})
        if failure == "bad_request":
            return httpx.Response(400, json={"error": {"message": "invalid sampler"}})
        return httpx.Response(200, json={"choices": [{
            "message": {"content": "1. truncated"}, "finish_reason": "length",
        }]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        monkeypatch.setattr(tr, "unload", lambda: unloads.append(True))
        expected = httpx.HTTPStatusError if failure == "bad_request" else _TranslationCapacityError
        with pytest.raises(expected):
            tr._chat_complete([{"role": "user", "content": "long request"}], max_tokens=192)
    assert not unloads
    assert len(chats) == (0 if failure == "input_limit" else 1)


def test_transport_disconnect_restarts_once(monkeypatch: Any) -> None:
    import httpx

    tr = LlamaCppTranslator()
    starts = []
    unloads = []
    failed = False

    def handler(request):
        nonlocal failed
        if not failed:
            failed = True
            raise httpx.ConnectError("disconnected", request=request)
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "1. 안녕"}, "finish_reason": "stop"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        def ensure():
            starts.append(True)
            tr._client = client
            return client, "http://test"

        monkeypatch.setattr(tr, "_ensure_started", ensure)
        monkeypatch.setattr(tr, "unload", lambda: unloads.append(True))
        try:
            assert tr._chat_complete([{"role": "user", "content": "hello"}], max_tokens=192) == "1. 안녕"
        finally:
            tr._client = None
    assert len(starts) == 2
    assert len(unloads) == 1


def test_long_groups_and_single_paragraphs_keep_order_and_row_count(monkeypatch: Any) -> None:
    import json
    import re

    tr = LlamaCppTranslator(group_size=10)
    accepted = []

    def chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        prompt = messages[-1]["content"]
        lines_section = prompt.split("[Lines to translate", 1)[1]
        rows = re.findall(r"^\d+\. (.*)$", lines_section, flags=re.M)
        # Simulate the model's actual capacity, including a very long prior row.
        context = prompt.split("[Previous Context - do NOT translate]\n", 1)[1].split("[Lines to translate", 1)[0]
        if sum(len(row) for row in rows) + len(context) > 75:
            raise _TranslationCapacityError("request exceeds available context size")
        accepted.extend(rows)
        return json.dumps({"translations": [f"KO({row})" for row in rows]}, ensure_ascii=False)

    monkeypatch.setattr(tr, "_chat_complete", chat)
    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://test"))
    rows = [f"WORD_{i} " * 14 for i in range(10)]
    out = tr.translate_batch(["", *rows, " "], source_lang="en", target_lang="ko", context_before=["prior " * 100])
    assert len(out) == 12
    assert out[0] == out[-1] == ""
    for index, translated in enumerate(out[1:-1]):
        assert translated.count(f"WORD_{index}") == 14
        assert not any(f"WORD_{other}" in translated for other in range(10) if other != index)
    assert len(accepted) > len(rows)  # Individual long rows were also split.


def test_llama_cpp_first_wave_uses_negotiated_slot_count(monkeypatch: Any) -> None:
    from core.infra.translation import llama_cpp_adapter

    translator = LlamaCppTranslator(parallel_groups=6)
    executor_type = llama_cpp_adapter.concurrent.futures.ThreadPoolExecutor
    worker_counts = []

    def start():
        translator._active_parallel_groups = 2

    def create_pool(*, max_workers: int):
        worker_counts.append(max_workers)
        return executor_type(max_workers=max_workers)

    monkeypatch.setattr(translator, "_ensure_started", start)
    monkeypatch.setattr(llama_cpp_adapter.concurrent.futures, "ThreadPoolExecutor", create_pool)
    assert translator._run_wave_parallel([0, 1, 2, 3], lambda item: [str(item)]) == ["0", "1", "2", "3"]
    assert worker_counts == [2]


def test_llama_cpp_translator_parallel_wave_context_empty_slots_and_split_retry(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    import json

    tr = LlamaCppTranslator(
        model_name="unsloth/gemma-3-12b-it-GGUF",
        cache_dir=tmp_path / "models",
        runtime_dir=tmp_path / "rt",
        group_size=10,
        parallel_groups=4,
    )

    seen_prompts: list[str] = []
    lock = threading.Lock()
    monkeypatch.setattr(tr, "_ensure_started", lambda: (object(), "http://127.0.0.1:1"))

    def fake_chat(
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        response_format: Any = None,
        cache_prompt: bool = False,
    ) -> str:
        assert cache_prompt is True
        assert response_format and response_format["type"] == "json_schema"
        prompt = messages[-1]["content"]
        with lock:
            seen_prompts.append(prompt)
        lines = [ln for ln in prompt.splitlines() if ". LINE_" in ln]
        # 두 번째 10문장 그룹("[Lines to translate (10)]" + LINE_11 포함)은 일부러 개수 불일치 유도 -> 5+5 분할 재시도 검증
        if "[Lines to translate (10)]" in prompt and "1. LINE_11" in prompt:
            return json.dumps({"translations": ["불일치"]}, ensure_ascii=False)
        out_rows = [f"K_{row.split('.', 1)[1].strip()}" for row in lines]
        return json.dumps({"translations": out_rows}, ensure_ascii=False)

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)

    inputs = ["   "] + [f"LINE_{i}" for i in range(1, 26)] + [""]
    out = tr.translate_batch(
        inputs,
        source_lang="ja",
        target_lang="ko",
        context_before=["PREV_A"],
    )

    assert len(out) == len(inputs)
    assert out[0] == ""
    assert out[-1] == ""
    assert out[1] == "K_LINE_1"
    assert out[11] == "K_LINE_11"
    assert out[25] == "K_LINE_25"

    # LINE_11 그룹에는 직전 그룹 마지막 문맥(LINE_10)이 포함되어 있어야 함
    group2_prompts = [p for p in seen_prompts if "1. LINE_11" in p]
    assert group2_prompts
    assert any("LINE_10" in p for p in group2_prompts)
    # 불일치로 인한 분할 재시도(5줄씩 2회)가 발생해야 함
    assert any("[Lines to translate (5)]" in p and "1. LINE_16" in p for p in seen_prompts)


def test_infer_gguf_filename_and_translategemma_prompt_routing(monkeypatch: Any) -> None:
    import json

    assert infer_gguf_filename("unsloth/gemma-3-12b-it-GGUF") == "gemma-3-12b-it-Q4_K_M.gguf"
    assert infer_gguf_filename("bullerwins/translategemma-12b-it-GGUF") == "translategemma-12b-it-Q4_K_M.gguf"
    assert infer_gguf_filename("17slever17/translate-gemma-4-sub-e2b-GGUF") == "translate_gemma4_sub-E2B-Q4_K_XL.gguf"
    assert infer_gguf_filename("mradermacher/translategemma-4b-it-GGUF") == "translategemma-4b-it.Q4_K_M.gguf"

    tr_single = LlamaCppTranslator(model_name="bullerwins/translategemma-12b-it-GGUF", group_size=1)
    calls: list[tuple[list[dict[str, str]], Any, bool]] = []
    monkeypatch.setattr(tr_single, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    monkeypatch.setattr(
        tr_single,
        "_chat_complete",
        lambda messages, *, max_tokens, response_format=None, cache_prompt=False: (
            calls.append((messages, response_format, cache_prompt)) or "안녕하세요"
        ),
    )
    assert tr_single.translate_batch(["こんにちは"], source_lang="ja", target_lang="ko", glossary="東京=도쿄") == ["안녕하세요"]
    assert calls[0][1] is None
    assert calls[0][2] is True
    assert "Japanese (ja) to Korean (ko) translator" in calls[0][0][0]["content"]
    assert "東京=도쿄" in calls[0][0][0]["content"]

    tr_multi = LlamaCppTranslator(model_name="mradermacher/translategemma-4b-it-GGUF", group_size=2)
    multi_calls: list[Any] = []
    monkeypatch.setattr(tr_multi, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    monkeypatch.setattr(
        tr_multi,
        "_chat_complete",
        lambda messages, *, max_tokens, response_format=None, cache_prompt=False: (
            multi_calls.append(response_format) or json.dumps({"translations": ["가", "나"]}, ensure_ascii=False)
        ),
    )
    assert tr_multi.translate_batch(["A", "B"], source_lang="en", target_lang="ko") == ["가", "나"]
    assert multi_calls[0]["json_schema"]["schema"]["properties"]["translations"]["minItems"] == 2


def test_json_schema_unsupported_falls_back_to_numbered_mode_over_http(monkeypatch: Any) -> None:
    import json
    import httpx

    tr = LlamaCppTranslator(group_size=2)
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 24})
        body = json.loads(request.content.decode("utf-8"))
        payloads.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": {"message": "unsupported parameter: response_format json_schema"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "1. 첫째\n2. 둘째"}, "finish_reason": "stop"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        out = tr.translate_batch(["one", "two"], source_lang="en", target_lang="ko")
        refined = tr.refine_batch(["one", "two"], out, source_lang="en", target_lang="ko")

    assert out == ["첫째", "둘째"]
    assert refined == ["첫째", "둘째"]
    assert tr._json_schema_supported is False
    assert payloads[0]["cache_prompt"] is True
    assert "response_format" in payloads[0]
    assert "response_format" not in payloads[1]
    assert "response_format" not in payloads[2]


def test_parse_json_translation_output_and_schema_builder() -> None:
    from core.infra.translation.prompt_utils import build_subtitle_json_schema, parse_json_translation_output

    schema = build_subtitle_json_schema(3)
    arr_spec = schema["json_schema"]["schema"]["properties"]["translations"]
    assert arr_spec["minItems"] == 3
    assert arr_spec["maxItems"] == 3
    assert arr_spec["items"]["type"] == "object"
    assert arr_spec["items"]["required"] == ["id", "text"]

    # ID-매핑 응답: 순서가 뒤바뀌어도 id 기준 1:1 정렬 복원 + 대안 주석('(or ...)')/중복 구두점('?.') 제거
    keyed_ok = '{"translations": [{"id": 2, "text": "<잘 가>"}, {"id": 1, "text": "뭐 했어? (or 뭐 했니?)"}, {"id": 3, "text": "고마워?."}]}'
    assert parse_json_translation_output(keyed_ok, 3) == ["뭐 했어?", "잘 가", "고마워?"]
    # 중복/누락/범위초과/bool id/빈 텍스트 거부
    assert parse_json_translation_output('{"translations": [{"id": 1, "text": "a"}, {"id": 1, "text": "b"}]}', 2) is None
    assert parse_json_translation_output('{"translations": [{"id": 1, "text": "a"}, {"id": 3, "text": "b"}]}', 2) is None
    assert parse_json_translation_output('{"translations": [{"id": true, "text": "a"}]}', 1) is None
    assert parse_json_translation_output('{"translations": [{"id": 1, "text": "   "}]}', 1) is None

    # 레거시 문자열 배열 호환성 유지
    assert parse_json_translation_output('{"translations": ["<안녕>", "잘 가", "고마워"]}', 3) == ["안녕", "잘 가", "고마워"]
    assert parse_json_translation_output('{"translations": ["둘뿐"]}', 2) is None
    assert parse_json_translation_output('{"translations": ["안녕", "   "]}', 2) is None
    assert parse_json_translation_output("not json", 1) is None


def test_llama_cpp_runtime_profile_and_vram_reconfigure(tmp_path: Path, monkeypatch: Any) -> None:
    import sys
    import httpx
    from core.infra.translation import llama_cpp_adapter

    rt_dir = tmp_path / "rt"
    rt_dir.mkdir(parents=True, exist_ok=True)
    exe_name = "llama-server.exe" if sys.platform.startswith("win") else "llama-server"
    (rt_dir / exe_name).write_bytes(b"")
    gguf_file = tmp_path / "dummy.gguf"
    gguf_file.write_bytes(b"GGUF")

    profile_state = {
        "hybrid": False,
        "cmds": [],
    }

    class _DummyProc:
        def __init__(self) -> None:
            self.returncode = None

        def poll(self):
            return self.returncode

        def terminate(self) -> None:
            self.returncode = 0

        def wait(self, timeout: Any = None) -> int:
            self.returncode = 0
            return 0

    def fake_popen(cmd: list[str], **kwargs: Any) -> _DummyProc:
        profile_state["cmds"].append(list(cmd))
        return _DummyProc()

    class _DummyClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def get(self, url: str) -> Any:
            return httpx.Response(200, json={"status": "ok"})

        def close(self) -> None:
            pass

    monkeypatch.setattr(llama_cpp_adapter.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(llama_cpp_adapter.httpx, "Client", _DummyClient)
    monkeypatch.setattr(llama_cpp_adapter, "assign_to_process_job", lambda proc: True)

    def _dynamic_profile() -> dict[str, Any]:
        if profile_state["hybrid"]:
            return {
                "parallel_groups": 2,
                "ctx_per_slot": 1536,
                "fit_target_mb": 4600,
                "gpu_layers": None,
                "hybrid_mode": True,
            }
        return {
            "parallel_groups": 3,
            "ctx_per_slot": 1536,
            "fit_target_mb": 4500,
            "gpu_layers": None,
            "hybrid_mode": False,
        }

    tr = LlamaCppTranslator(
        model_name=str(gguf_file),
        device="cuda",
        runtime_dir=rt_dir,
        parallel_groups=4,
        ctx_per_slot=2048,
        runtime_profile_fn=_dynamic_profile,
    )
    try:
        tr._start_server(rt_dir / exe_name, gguf_file, "cuda")
        cmd1 = profile_state["cmds"][-1]
        assert cmd1[cmd1.index("-ngl") + 1] == "auto"
        assert cmd1[cmd1.index("--fit-target") + 1] == "4500"
        assert cmd1[cmd1.index("-np") + 1] == "3"
        assert tr.is_hybrid_offload_active is False

        # Qwen3 공존 전환 요청 시 기존 서버를 해제하고 다음 기동 시 RAM 하이브리드 프로파일 적용
        profile_state["hybrid"] = True
        assert tr.reconfigure_for_vram_headroom() is True
        assert tr.is_loaded is False

        tr._start_server(rt_dir / exe_name, gguf_file, "cuda")
        cmd2 = profile_state["cmds"][-1]
        assert cmd2[cmd2.index("-ngl") + 1] == "auto"
        assert cmd2[cmd2.index("--fit-target") + 1] == "4600"
        assert cmd2[cmd2.index("-np") + 1] == "2"
        assert cmd2[cmd2.index("-c") + 1] == "3072"
        assert tr.is_hybrid_offload_active is True
    finally:
        tr.unload()


def test_translategemma_hyphen_match_and_shift_split_guard(monkeypatch: Any) -> None:
    import json
    from core.infra.translation.prompt_utils import detect_context_echo_or_shift, is_translategemma_model

    assert is_translategemma_model("17slever17/translate-gemma-4-sub-e2b-GGUF") is True
    assert detect_context_echo_or_shift(
        ["is really handy.", "So I wanted a 35mm lens."],
        ["그래서 저는 35mm F2까지 찍을 수 있는 렌즈를 오랫동안 찾고 있었어요.", "이런 렌즈가 필요했어요."],
        None,
    ) is True

    tr = LlamaCppTranslator(model_name="17slever17/translate-gemma-4-sub-e2b-GGUF", group_size=2)
    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))

    def fake_chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        content = messages[-1]["content"]
        if response_format is not None:
            # 2줄 일괄 응답에서 1번 슬롯이 2번 내용으로 밀린 비정상 출력 모사
            return json.dumps(
                {"translations": ["그래서 저는 35mm F2까지 찍을 수 있는 렌즈를 오랫동안 찾고 있었어요.", "이런 렌즈가 필요했어요."]},
                ensure_ascii=False,
            )
        if "is really handy." in content:
            return "정말 유용해요."
        return "그래서 35mm 렌즈를 오래 찾았어요."

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    res = tr.translate_batch(
        ["is really handy.", "So I wanted a 35mm lens."],
        source_lang="en",
        target_lang="ko",
    )
    assert res == ["정말 유용해요.", "그래서 35mm 렌즈를 오래 찾았어요."]

    # 경량 E2B 모델의 Reflection 검수는 다중 줄 슬롯 밀림 방지를 위해 1줄씩 수행
    ref_calls: list[int] = []

    def fake_refine_chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        ref_calls.append(response_format["json_schema"]["schema"]["properties"]["translations"]["minItems"])
        user_txt = messages[-1]["content"]
        pairs_part = user_txt.split("[Pairs to review", 1)[-1]
        if "is really handy." in pairs_part:
            return json.dumps({"translations": ["정말 편리해요."]}, ensure_ascii=False)
        return json.dumps({"translations": ["그래서 35mm 렌즈를 오래 찾고 있었어요."]}, ensure_ascii=False)

    monkeypatch.setattr(tr, "_chat_complete", fake_refine_chat)
    refined = tr.refine_batch(
        ["is really handy.", "So I wanted a 35mm lens."],
        res,
        source_lang="en",
        target_lang="ko",
    )
    assert ref_calls == [1, 1]
    assert refined == ["정말 편리해요.", "그래서 35mm 렌즈를 오래 찾고 있었어요."]


def test_registry_caps_e2b_group_size_to_one_and_concise_dubbing_prompt(tmp_path: Path) -> None:
    from core.domain.models import AsrSegment
    from core.infra.translation.prompt_utils import build_asr_line_hints, build_json_translation_messages

    settings = AppSettings(models_cache_dir=tmp_path / "models", llama_cpp_dir=tmp_path / "rt")
    registry = TranslatorRegistry(settings)
    e2b_tr = registry.get_translator(
        PipelineOptions(
            video_path=tmp_path / "v.mp4",
            translator_backend="llm_local",
            translator_model="17slever17/translate-gemma-4-sub-e2b-GGUF",
        )
    )
    assert e2b_tr.delegate._group_size == 1

    hints = build_asr_line_hints(
        [AsrSegment(1, 0.0, 2.0, "So what I thought I'd do is talk a bit about it.", language="en")],
        target_lang="ko",
        concise_dubbing=True,
    )
    msgs = build_json_translation_messages(
        ["So what I thought I'd do is talk a bit about it."],
        src_name="English",
        tgt_name="Korean",
        line_hints=hints,
    )
    assert "[Dubbing Conciseness ON]" in msgs[0]["content"]
    assert "spoken" in msgs[1]["content"]


def test_llama_cpp_condense_for_dubbing_batch_json_and_fallback(monkeypatch: Any) -> None:
    import json

    tr = LlamaCppTranslator(group_size=4)
    seen_prompts: list[str] = []

    def fake_chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        seen_prompts.append(messages[-1]["content"])
        return json.dumps(
            {"translations": [{"id": 1, "text": "여기 풍경 끝내주네!"}]},
            ensure_ascii=False,
        )

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    out = tr.condense_for_dubbing_batch(
        [
            {
                "index": 0,
                "src": "It really looks awesome out here.",
                "draft": "바깥 풍경이 정말로 말도 안 되게 멋져 보이네요.",
                "sec": 2.0,
                "spoken_len": 19,
                "budget": 11,
                "register": "casual",
            }
        ],
        source_lang="en",
        target_lang="ko",
    )
    assert out == ["여기 풍경 끝내주네!"]
    assert "Target <= 11 spoken syllables" in seen_prompts[0]


def test_scheduled_e2b_concise_dubbing_does_not_deadlock_on_group_callback(tmp_path: Path, monkeypatch: Any) -> None:
    import json
    from core.domain.models import AsrSegment
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.infra.translation.scheduling import ScheduledTranslator, TranslationScheduler
    from core.service.translation_helper import translate_chunk_with_cache

    delegate = LlamaCppTranslator(group_size=1, parallel_groups=3)
    scheduler = TranslationScheduler()
    scheduled = ScheduledTranslator(delegate, scheduler, lambda: None)
    cache = SqliteTranslationCache(tmp_path / "e2b_deadlock_guard.db")

    monkeypatch.setattr(delegate, "_ensure_started", lambda: (None, "http://test"))

    def fake_chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        sys_txt = messages[0]["content"]
        if "voice-dubbing script adapter" in sys_txt:
            return json.dumps({"translations": [{"id": 1, "text": "여기 진짜 끝내줘!"}]}, ensure_ascii=False)
        return json.dumps(
            {"translations": [{"id": 1, "text": "여기는 바깥 풍경이 정말 말도 안 되게 멋지네요."}]},
            ensure_ascii=False,
        )

    monkeypatch.setattr(delegate, "_chat_complete", fake_chat)

    segs = [
        AsrSegment(1, 0.0, 2.0, "Hello everyone welcome to TED.", language="en"),
        AsrSegment(2, 2.2, 4.2, "Let us talk about AI today.", language="en"),
    ]
    emitted: list[str] = []
    out = translate_chunk_with_cache(
        segs,
        scheduled,
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="e2b-reentrant",
        use_cache=True,
        context_before=[],
        concise_dubbing=True,
        on_partial_translated=lambda subs: emitted.extend(s.translated_text for s in subs),
    )
    assert [s.translated_text for s in out] == ["여기 진짜 끝내줘!", "여기 진짜 끝내줘!"]
    assert emitted == ["여기 진짜 끝내줘!", "여기 진짜 끝내줘!"]
    assert scheduler.snapshot()["active"] is False


def test_translategemma_prompt_includes_readonly_context_and_register_rule() -> None:
    from core.infra.translation.prompt_utils import build_translategemma_translation_messages

    msgs = build_translategemma_translation_messages(
        ["and other pieces of plastic inside of it."],
        src_name="English",
        src_code="en",
        tgt_name="Korean",
        tgt_code="ko",
        context_before=["I lost all awareness of a purse with a wallet => 지갑이 들어있는 가방을 의식조차 못 했어."],
        line_hints=[{"sec": 1.9, "max_chars": 12, "speaker": "", "register": "casual", "concise": True}],
    )
    prompt_txt = msgs[0]["content"]
    assert "[Previous Korean Context - READ-ONLY" in prompt_txt
    assert "지갑이 들어있는 가방을 의식조차 못 했어." in prompt_txt
    assert "NEVER use stiff written narrative ~다" in prompt_txt


def test_index_translate_9b_filename_and_thinking_disabled_launch(tmp_path: Path, monkeypatch: Any) -> None:
    import core.infra.translation.llama_cpp_adapter as lc_mod

    assert infer_gguf_filename("IndexTeam/Index-Translate-9B-GGUF") == "Index-Translate-9B.Q4_K_M.gguf"

    captured_cmds: list[list[str]] = []

    class FakeProc:
        returncode = None

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    class FakeResp:
        status_code = 200

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def get(self, url):
            return FakeResp()

        def close(self):
            pass

    def fake_popen(cmd, **kwargs):
        captured_cmds.append(list(cmd))
        return FakeProc()

    monkeypatch.setattr(lc_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(lc_mod.httpx, "Client", FakeClient)
    monkeypatch.setattr(lc_mod, "assign_to_process_job", lambda proc: None)
    monkeypatch.setattr(lc_mod, "release_cuda_memory", lambda: None)

    exe_path = tmp_path / "llama-server.exe"
    gguf_path = tmp_path / "Index-Translate-9B.Q4_K_M.gguf"
    exe_path.write_bytes(b"")
    gguf_path.write_bytes(b"")

    tr = LlamaCppTranslator(model_name="IndexTeam/Index-Translate-9B-GGUF", device="cuda")
    try:
        tr._start_server(exe_path, gguf_path, "cuda")
    finally:
        tr.unload()

    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert "--reasoning" in cmd and cmd[cmd.index("--reasoning") + 1] == "off"
    assert "--reasoning-budget" in cmd and cmd[cmd.index("--reasoning-budget") + 1] == "0"
    assert "--chat-template-kwargs" in cmd and cmd[cmd.index("--chat-template-kwargs") + 1] == '{"enable_thinking":false}'
    assert "-b" in cmd and cmd[cmd.index("-b") + 1] == "2048"
    assert "-ub" in cmd and cmd[cmd.index("-ub") + 1] == "1024"


def test_detect_context_echo_catches_partial_clause_leak_without_false_positive() -> None:
    from core.infra.translation.prompt_utils import detect_context_echo_or_shift

    ctx = ["If you place a massive object like the sun => 태양처럼 거대한 물체를 놓으면"]
    # 앞 문맥의 절('태양처럼 거대한 물체를 놓으면')이 관련 없는 다음 문장 앞머리에 섞여 팽창된 경우 감지
    assert (
        detect_context_echo_or_shift(
            ["Its mass warps the space around it,"],
            ["태양처럼 거대한 물체를 놓으면, 그 질량이 주변 공간을 휘게 만들지."],
            ctx,
        )
        is True
    )
    # 반대로 원문 자체가 앞 문장과 단어를 겹치며 유사하게 반복된 경우는 오탐하지 않음
    assert (
        detect_context_echo_or_shift(
            ["If you place a massive object like the sun nearby,"],
            ["태양처럼 거대한 물체를 가까이 놓으면."],
            ctx,
        )
        is False
    )


def test_registry_before_work_evicts_idle_summary_sidecar_under_tight_vram(tmp_path: Path, monkeypatch: Any) -> None:
    from types import SimpleNamespace
    from config import AppSettings
    from core.domain.models import PipelineOptions
    from core.infra.translation.registry import TranslatorRegistry

    settings = AppSettings(models_cache_dir=str(tmp_path))
    reg = TranslatorRegistry(settings)
    monkeypatch.setattr("core.runtime_env.get_gpu_status", lambda refresh=True: SimpleNamespace(cuda_available=True, free_vram_mb=6100))

    sidecar = reg.get_summary_sidecar("unsloth/Qwen3-4B-Instruct-2507-GGUF")
    evict_calls: list[str] = []
    monkeypatch.setattr(type(sidecar.delegate), "is_loaded", property(lambda self: True))
    monkeypatch.setattr(sidecar.delegate, "unload", lambda: evict_calls.append("sidecar"))

    main_tr = reg.get_translator(
        PipelineOptions(
            video_path=tmp_path / "v.mp4",
            translator_backend="llm_local",
            translator_model="IndexTeam/Index-Translate-9B-GGUF",
        )
    )
    monkeypatch.setattr(main_tr.delegate, "translate_batch", lambda texts, **kw: ["번역됨" for _ in texts])

    res = main_tr.translate_batch(["Hello."], source_lang="en", target_lang="ko")
    assert res == ["번역됨"]
    assert evict_calls == ["sidecar"]


def test_korean_subtitle_schema_attaches_cjk_exclusion_pattern_and_falls_back_cleanly(monkeypatch: Any) -> None:
    import json
    import httpx
    from core.infra.translation.prompt_utils import build_subtitle_json_schema

    ko_schema = build_subtitle_json_schema(1, target_lang="ko")
    ja_schema = build_subtitle_json_schema(1, target_lang="ja")
    assert "pattern" in ko_schema["json_schema"]["schema"]["properties"]["translations"]["items"]["properties"]["text"]
    assert "pattern" not in ja_schema["json_schema"]["schema"]["properties"]["translations"]["items"]["properties"]["text"]

    tr = LlamaCppTranslator(group_size=1)
    seen_patterns: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 24})
        body = json.loads(request.content.decode("utf-8"))
        text_prop = body["response_format"]["json_schema"]["schema"]["properties"]["translations"]["items"]["properties"]["text"]
        has_pat = "pattern" in text_prop
        seen_patterns.append(has_pat)
        if has_pat:
            return httpx.Response(400, json={"error": {"message": "schema pattern keyword unsupported"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"translations":[{"id":1,"text":"동의어야."}]}'}, "finish_reason": "stop"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        out = tr.translate_batch(["They are synonyms."], source_lang="en", target_lang="ko")

    assert out == ["동의어야."]
    assert seen_patterns == [True, False]
    assert tr._schema_pattern_supported is False
    assert tr._json_schema_supported is True


def test_http_500_peg_native_error_retries_plain_without_disabling_schema(monkeypatch: Any) -> None:
    import json
    import httpx
    from core.infra.translation.prompt_utils import TranslationResponseError

    tr = LlamaCppTranslator(model_name="IndexTeam/Index-Translate-9B-GGUF", group_size=2)
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 24})
        body = json.loads(request.content.decode("utf-8"))
        payloads.append(body)
        if "response_format" in body:
            return httpx.Response(
                500,
                json={"error": {"code": 500, "message": "The model produced output that does not match the expected peg-native format"}},
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": "1. 첫째 줄\n2. 둘째 줄"}, "finish_reason": "stop"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        out = tr.translate_batch(["one", "two"], source_lang="en", target_lang="ko")

    assert out == ["첫째 줄", "둘째 줄"]
    assert payloads[0].get("stop") == ["</think>", "</thought>"]
    assert "response_format" in payloads[0]
    assert "response_format" not in payloads[1]
    assert tr._json_schema_supported is True

    # 일반 모드에서도 500이 반복되면 원시 HTTPStatusError 대신 TranslationResponseError로 안전 래핑
    def always_500(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 24})
        return httpx.Response(500, text="internal server failure")

    with httpx.Client(transport=httpx.MockTransport(always_500)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        with pytest.raises(TranslationResponseError):
            tr._chat_complete([{"role": "user", "content": "hi"}], max_tokens=64)


def test_http_500_peg_native_auto_disables_schema_after_repeated_failures(monkeypatch: Any) -> None:
    import json
    import httpx

    tr = LlamaCppTranslator(model_name="IndexTeam/Index-Translate-9B-GGUF", group_size=2)
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 24})
        body = json.loads(request.content.decode("utf-8"))
        payloads.append(body)
        if "response_format" in body:
            return httpx.Response(
                500,
                json={"error": {"code": 500, "message": "The model produced output that does not match the expected peg-native format"}},
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": "1. 첫째 줄\n2. 둘째 줄"}, "finish_reason": "stop"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        for _ in range(2):
            out = tr.translate_batch(["one", "two"], source_lang="en", target_lang="ko")
            assert out == ["첫째 줄", "둘째 줄"]
        assert tr._json_schema_supported is False
        before_third = len(payloads)
        out3 = tr.translate_batch(["three", "four"], source_lang="en", target_lang="ko")
        assert out3 == ["첫째 줄", "둘째 줄"]
        # 3번째 호출부터는 500 실패 없이 단 1회 요청으로 즉시 성공해야 함
        assert len(payloads) - before_third == 1
        assert "response_format" not in payloads[-1]


def test_multigroup_output_limit_splits_immediately_and_preflight_fastpath(monkeypatch: Any) -> None:
    import json
    import httpx
    from core.infra.translation.llama_cpp_adapter import _TranslationOutputLimitError

    # 1) 다중 줄(_translate_group)에서 OutputLimit 발생 시 max_tokens*2 재시도 없이 즉시 2분할
    tr = LlamaCppTranslator(model_name="IndexTeam/Index-Translate-9B-GGUF", group_size=2)
    calls: list[list[str]] = []

    def fake_chat(messages: list[dict[str, str]], **kwargs: Any) -> str:
        prompt = messages[-1]["content"]
        if "[Lines to translate (2)]" in prompt:
            calls.append(["group2"])
            raise _TranslationOutputLimitError("length")
        calls.append(["single"])
        target_part = prompt.split("[Lines to translate", 1)[-1]
        idx = "첫째" if "alpha" in target_part else "둘째"
        return json.dumps({"translations": [{"id": 1, "text": idx}]}, ensure_ascii=False)

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    out = tr.translate_batch(["alpha", "beta"], source_lang="en", target_lang="ko")
    assert out == ["첫째", "둘째"]
    assert calls == [["group2"], ["single"], ["single"]]

    # 2) 실전 프로세스(_proc is not None)에서는 짧은 요청의 /apply-template·/tokenize HTTP 선행 호출을 생략
    tr2 = LlamaCppTranslator(model_name="IndexTeam/Index-Translate-9B-GGUF", group_size=2)
    seen_paths: list[str] = []

    def fast_handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return httpx.Response(200, json={"choices": [{"message": {"content": "1. 안녕"}, "finish_reason": "stop"}]})

    tr2._proc = object()  # type: ignore[assignment]
    try:
        with httpx.Client(transport=httpx.MockTransport(fast_handler)) as client:
            monkeypatch.setattr(tr2, "_ensure_started", lambda: (client, "http://test"))
            res = tr2._chat_complete([{"role": "user", "content": "hello world"}], max_tokens=192)
            assert res == "1. 안녕"
            assert seen_paths == ["/v1/chat/completions"]
    finally:
        tr2._proc = None


def test_registry_prefers_installed_9b_over_uninstalled_default(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    snap = models_dir / "models--IndexTeam--Index-Translate-9B-GGUF" / "snapshots" / "rev1"
    snap.mkdir(parents=True, exist_ok=True)
    gguf_file = snap / "Index-Translate-9B.Q4_K_M.gguf"
    gguf_file.write_bytes(b"0" * (2 * 1024 * 1024))

    settings = AppSettings(
        models_cache_dir=models_dir,
        llama_cpp_dir=tmp_path / "rt",
        default_local_llm_model="unsloth/gemma-3-12b-it-GGUF",
    )
    registry = TranslatorRegistry(settings)
    tr = registry.get_translator(
        PipelineOptions(
            video_path=tmp_path / "v.mp4",
            translator_backend="llm_local",
            translator_model=None,
        )
    )
    assert tr.delegate._model_name == "IndexTeam/Index-Translate-9B-GGUF"


