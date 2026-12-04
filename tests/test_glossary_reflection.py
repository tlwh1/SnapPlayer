"""VideoLingo 방식 용어집 주입 및 2단계 Reflection 문맥 검수 기능 테스트."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from config import AppSettings
from core.domain.models import AsrSegment, LivePlayerOptions, PipelineOptions
from core.infra.repository.session_state_repo import build_live_state_key
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
from core.infra.translation.local_llm_adapter import LocalLlmTranslator
from core.infra.translation.openai_compat_adapter import OpenAICompatTranslator
from core.infra.translation.prompt_utils import (
    build_numbered_reflection_messages,
    build_numbered_translation_messages,
    glossary_digest,
    normalize_glossary,
)
from core.service.translation_helper import translate_chunk_with_cache, translation_cache_identity


def test_glossary_normalization_and_prompt_injection() -> None:
    raw = "  ケンジ=켄지  \r\n\r\n  新宿区=신주쿠구 \n"
    assert normalize_glossary(raw) == "ケンジ=켄지\n新宿区=신주쿠구"
    assert glossary_digest("") == ""
    assert len(glossary_digest(raw)) == 12

    msgs = build_numbered_translation_messages(
        ["ケンジ、新宿区に行こう"],
        src_name="Japanese",
        tgt_name="Korean",
        glossary=raw,
    )
    body = msgs[0]["content"]
    assert "[Glossary / Proper Nouns]" in body
    assert "ケンジ=켄지" in body
    assert "Strictly follow [Glossary / Proper Nouns]" in body

    ref_msgs = build_numbered_reflection_messages(
        ["ケンジ、新宿区に行こう"],
        ["겐지, 신주쿠구에 가자"],
        src_name="Japanese",
        tgt_name="Korean",
        context_before=["昨日の話だけど"],
        glossary=raw,
    )
    ref_body = ref_msgs[0]["content"]
    assert "Reflection review pass" in ref_body
    assert "SRC: ケンジ、新宿区に行こう | DRAFT: 겐지, 신주쿠구에 가자" in ref_body
    assert "ケンジ=켄지" in ref_body


def test_local_llm_refine_batch_and_fallback(monkeypatch: Any) -> None:
    translator = LocalLlmTranslator(group_size=2)
    prompts: list[str] = []

    def fake_raw(messages: list[dict[str, str]], max_new_tokens: int) -> str:
        prompts.append(messages[0]["content"])
        return "1. 켄지, 신주쿠구로 가자\n2. 응, 알겠어"

    monkeypatch.setattr(translator, "_generate_raw", fake_raw)
    out = translator.refine_batch(
        ["ケンジ、新宿区に行こう", "うん、分かった"],
        ["겐지, 신주쿠구에 가자", "응, 알았어"],
        source_lang="ja",
        target_lang="ko",
        glossary="ケンジ=켄지",
    )
    assert out == ["켄지, 신주쿠구로 가자", "응, 알겠어"]
    assert "ケンジ=켄지" in prompts[0]

    # 실패 시 초벌 결과 유지 검증
    def fail_raw(messages: list[dict[str, str]], max_new_tokens: int) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(translator, "_generate_raw", fail_raw)
    fallback = translator.refine_batch(
        ["A"],
        ["초벌 A"],
        source_lang="ja",
        target_lang="ko",
    )
    assert fallback == ["초벌 A"]


def test_llama_cpp_refine_batch_parallel_and_fallback(tmp_path: Path, monkeypatch: Any) -> None:
    tr = LlamaCppTranslator(runtime_dir=tmp_path, group_size=1, parallel_groups=2)
    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    seen_prompts: list[str] = []

    def fake_chat(
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        response_format: Any = None,
        cache_prompt: bool = True,
    ) -> str:
        content = "\n".join(m["content"] for m in messages)
        seen_prompts.append(content)
        if "SRC: B" in content:
            raise RuntimeError("temporary slot error")
        return '{"translations": ["다듬어진 A"]}'

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    out = tr.refine_batch(
        ["A", "B"],
        ["초벌 A", "초벌 B"],
        source_lang="ja",
        target_lang="ko",
        glossary="A=에이",
    )
    assert out == ["다듬어진 A", "초벌 B"]
    assert any("A=에이" in p for p in seen_prompts)


def test_openai_compat_glossary_and_reflection(monkeypatch: Any) -> None:
    tr = OpenAICompatTranslator(base_url="http://localhost:11434/v1", model="qwen2.5:14b")
    calls: list[tuple[str, str]] = []

    def fake_call(system_prompt: str, user_prompt: str) -> str:
        calls.append((system_prompt, user_prompt))
        if "감수자" in system_prompt:
            return '{"translations": ["켄지, 잘 지냈어?"]}'
        return '{"translations": ["겐지, 건강했어?"]}'

    monkeypatch.setattr(tr, "_call_llm", fake_call)
    draft = tr.translate_batch(
        ["ケンジ、元気だった？"],
        source_lang="ja",
        target_lang="ko",
        glossary="ケンジ=켄지",
        context_after=["また会えてよかった。"],
    )
    assert draft == ["겐지, 건강했어?"]
    assert "また会えてよかった。" in calls[0][1]
    assert "ケンジ=켄지" in calls[0][1]

    refined = tr.refine_batch(
        ["ケンジ、元気だった？"],
        draft,
        source_lang="ja",
        target_lang="ko",
        glossary="ケンジ=켄지",
        context_after=["また会えてよかった。"],
    )
    assert refined == ["켄지, 잘 지냈어?"]
    assert "また会えてよかった。" in calls[1][1]
    assert "ケンジ=켄지" in calls[1][1]

    # 불일치 응답 시 초벌 유지
    monkeypatch.setattr(tr, "_call_llm", lambda s, u: "invalid json")
    assert tr.refine_batch(["X"], ["초벌 X"], source_lang="ja", target_lang="ko") == ["초벌 X"]


def test_cache_and_state_keys_preserve_defaults_and_isolate_options(tmp_path: Path) -> None:
    settings = AppSettings()
    base_opts = PipelineOptions(video_path=tmp_path / "v.mp4")
    base_key = translation_cache_identity(base_opts, settings)
    assert "|g=" not in base_key
    assert "|reflect=" not in base_key

    gloss_opts = PipelineOptions(video_path=tmp_path / "v.mp4", glossary="ケンジ=켄지")
    refl_opts = PipelineOptions(video_path=tmp_path / "v.mp4", glossary="ケンジ=켄지", reflection_pass=True)
    assert translation_cache_identity(gloss_opts, settings) != base_key
    assert translation_cache_identity(refl_opts, settings) != translation_cache_identity(gloss_opts, settings)

    lp_base = LivePlayerOptions(video_path=tmp_path / "v.mp4")
    lp_gloss = LivePlayerOptions(video_path=tmp_path / "v.mp4", glossary="ケンジ=켄지")
    lp_refl = LivePlayerOptions(video_path=tmp_path / "v.mp4", glossary="ケンジ=켄지", reflection_pass=True)
    k0 = build_live_state_key(lp_base, settings)
    k1 = build_live_state_key(lp_gloss, settings)
    k2 = build_live_state_key(lp_refl, settings)
    assert len({k0, k1, k2}) == 3


def test_translate_chunk_with_cache_runs_reflection_and_caches_result(tmp_path: Path) -> None:
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    segs = [AsrSegment(1, 0.0, 2.0, "ケンジ、おはよう")]

    class TwoPassTranslator:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def translate_batch(self, texts: list[str], *, source_lang: str, target_lang: str, context_before=None, glossary=None) -> list[str]:
            self.calls.append(f"translate:{glossary}")
            return ["겐지, 좋은 아침"]

        def refine_batch(self, texts: list[str], drafts: list[str], *, source_lang: str, target_lang: str, context_before=None, glossary=None) -> list[str]:
            self.calls.append(f"refine:{drafts[0]}:{glossary}")
            return ["켄지, 안녕"]

    tr = TwoPassTranslator()
    out1 = translate_chunk_with_cache(
        segs,
        tr,  # type: ignore[arg-type]
        cache,
        source_lang="ja",
        target_lang="ko",
        model_cache_key="test|g=abc|reflect=1",
        use_cache=True,
        context_before=[],
        glossary="ケンジ=켄지",
        reflection_pass=True,
    )
    assert out1[0].translated_text == "켄지, 안녕"
    assert tr.calls == ["translate:ケンジ=켄지", "refine:겐지, 좋은 아침:ケンジ=켄지"]

    # 캐시 적중 시 번역기 재호출 없이 Reflection 결과 반환
    out2 = translate_chunk_with_cache(
        segs,
        tr,  # type: ignore[arg-type]
        cache,
        source_lang="ja",
        target_lang="ko",
        model_cache_key="test|g=abc|reflect=1",
        use_cache=True,
        context_before=[],
        glossary="ケンジ=켄지",
        reflection_pass=True,
    )
    assert out2[0].translated_text == "켄지, 안녕"
    assert len(tr.calls) == 2


def test_server_and_cli_accept_glossary_and_reflection(tmp_path: Path) -> None:
    from cli import build_parser
    from server import CreateJobRequest, CreatePlayerSessionRequest

    job_req = CreateJobRequest(video_path="a.mp4", glossary="A=에이", reflection_pass=True)
    assert job_req.glossary == "A=에이"
    assert job_req.reflection_pass is True

    player_req = CreatePlayerSessionRequest(video_path="a.mp4", glossary="B=비", reflection_pass=True)
    assert player_req.glossary == "B=비"
    assert player_req.reflection_pass is True

    args = build_parser().parse_args(["video.mp4", "--glossary", "C=씨", "--reflection"])
    assert args.glossary == "C=씨"
    assert args.reflection is True


def test_llm_language_name_resolution_uses_english_names_in_prompts() -> None:
    from config import LANGUAGE_MAP
    from core.infra.translation.prompt_utils import (
        build_numbered_translation_messages,
        resolve_llm_language_name,
    )

    assert resolve_llm_language_name("ja", LANGUAGE_MAP) == "Japanese"
    assert resolve_llm_language_name("en", LANGUAGE_MAP) == "English"
    assert resolve_llm_language_name("ko", LANGUAGE_MAP) == "Korean"

    msgs = build_numbered_translation_messages(
        ["すごい！"],
        src_name=resolve_llm_language_name("ja", LANGUAGE_MAP),
        tgt_name=resolve_llm_language_name("ko", LANGUAGE_MAP),
    )
    prompt = msgs[0]["content"]
    assert "Japanese-to-Korean" in prompt
    assert "Hanzi" in prompt

    from core.infra.translation.prompt_utils import parse_numbered_output

    assert parse_numbered_output("1. <자연스러운 번역문>", 1) == ["자연스러운 번역문"]


def test_llama_cpp_slices_line_hints_across_subgroups_and_refine(tmp_path: Path, monkeypatch: Any) -> None:
    tr = LlamaCppTranslator(runtime_dir=tmp_path, group_size=1, parallel_groups=2)
    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    seen_user_prompts: list[str] = []

    def fake_chat(
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        response_format: Any = None,
        cache_prompt: bool = True,
    ) -> str:
        user_txt = messages[-1]["content"]
        seen_user_prompts.append(user_txt)
        if "1. First line" in user_txt:
            return '{"translations": ["첫 대사"]}'
        return '{"translations": ["둘째 대사"]}'

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    hints = [
        {"sec": 1.4, "max_chars": 9, "speaker": "S1(M)"},
        {"sec": 2.6, "max_chars": 17, "speaker": "S2(F)"},
    ]
    out = tr.translate_batch(
        ["First line", "Second line"],
        source_lang="en",
        target_lang="ko",
        line_hints=hints,
    )
    assert out == ["첫 대사", "둘째 대사"]
    assert len(seen_user_prompts) == 2
    assert any("<= 9 chars (1.4s), Speaker S1(M)" in p for p in seen_user_prompts)
    assert any("<= 17 chars (2.6s), Speaker S2(F)" in p for p in seen_user_prompts)
