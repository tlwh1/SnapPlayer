"""LocalLlmTranslator(Gemma-3 12B) 문맥 프롬프트·번호 파싱·분할 재시도 단위 테스트."""

from __future__ import annotations

from typing import Any

from core.infra.translation.local_llm_adapter import LocalLlmTranslator


def test_parse_numbered_output_handles_exact_and_mismatch() -> None:
    parsed = LocalLlmTranslator._parse_numbered_output("1. 안녕하세요\n2. 반갑습니다", 2)
    assert parsed == ["안녕하세요", "반갑습니다"]

    assert LocalLlmTranslator._parse_numbered_output("1. 하나만 있음", 2) is None


def test_translate_batch_passes_context_and_preserves_empty_slots(monkeypatch: Any) -> None:
    translator = LocalLlmTranslator()
    captured_messages: list[list[dict[str, str]]] = []

    def fake_generate(messages: list[dict[str, str]], max_new_tokens: int) -> str:
        captured_messages.append(messages)
        return "1. 미나토구 말고는 잘 몰라요\n2. 연상이 아니면 안 돼요"

    monkeypatch.setattr(translator, "_generate_raw", fake_generate)

    result = translator.translate_batch(
        ["港区以外知らないかな", "   ", "年上じゃないと無理"],
        source_lang="ja",
        target_lang="ko",
        context_before=["直前の質問", "何歳が好き？"],
    )

    assert result == ["미나토구 말고는 잘 몰라요", "", "연상이 아니면 안 돼요"]
    assert len(captured_messages) == 1
    prompt_body = captured_messages[0][0]["content"]
    assert "直前の質問" in prompt_body
    assert "何歳が好き？" in prompt_body
    assert "1. 港区以外知らないかな" in prompt_body
    assert "2. 年上じゃないと無理" in prompt_body


def test_translate_batch_splits_and_retries_on_count_mismatch(monkeypatch: Any) -> None:
    translator = LocalLlmTranslator()
    calls: list[str] = []

    def fake_generate(messages: list[dict[str, str]], max_new_tokens: int) -> str:
        content = messages[0]["content"]
        calls.append(content)
        # 최초 2줄 요청은 의도적으로 1줄만 반환해 분할 재시도를 유도
        if "[Lines to translate (2)]" in content:
            return "1. 누락된 응답"
        if "1. LINE_A" in content:
            return "1. 첫째 줄"
        if "1. LINE_B" in content:
            return "1. 둘째 줄"
        return ""

    monkeypatch.setattr(translator, "_generate_raw", fake_generate)

    out = translator.translate_batch(
        ["LINE_A", "LINE_B"],
        source_lang="ja",
        target_lang="ko",
    )

    assert out == ["첫째 줄", "둘째 줄"]
    assert len(calls) == 3
    # 오른쪽 절반 재시도 시 왼쪽 문장("LINE_A")이 context_before로 전달되는지 확인
    assert "LINE_A" in calls[2]


def test_translate_many_parallel_batches_subgroups_preserves_context_and_retries_mismatch(
    monkeypatch: Any,
) -> None:
    translator = LocalLlmTranslator(group_size=12, parallel_groups=4)
    batch_waves: list[list[str]] = []
    seq_calls: list[str] = []

    def fake_batch(messages_list: list[list[dict[str, str]]], max_new_tokens: int = 400) -> list[str]:
        prompts = [msgs[0]["content"] for msgs in messages_list]
        batch_waves.append(prompts)
        out: list[str] = []
        for idx, p in enumerate(prompts):
            if idx == 1:
                # 두 번째 서브그룹만 의도적으로 줄 수 불일치 -> _translate_group 재시도 폴백 검증
                out.append("1. 불일치응답")
            else:
                lines = [ln for ln in p.splitlines() if ". J_" in ln]
                out.append("\n".join(f"{i}. 번역_{i}" for i in range(1, len(lines) + 1)))
        return out

    def fake_seq(messages: list[dict[str, str]], max_new_tokens: int = 400) -> str:
        prompt = messages[0]["content"]
        seq_calls.append(prompt)
        m_items = [ln for ln in prompt.splitlines() if ". J_" in ln]
        return "\n".join(f"{i}. 단건_{i}" for i in range(1, len(m_items) + 1))

    monkeypatch.setattr(translator, "_generate_raw_batch", fake_batch)
    monkeypatch.setattr(translator, "_generate_raw", fake_seq)

    sources = [f"J_{i}" for i in range(1, 26)]  # 12 + 12 + 1 = 25문장 -> 1개 웨이브(3그룹)
    out = translator.translate_batch(
        sources,
        source_lang="ja",
        target_lang="ko",
        context_before=["PREV_0"],
        context_after=["AFTER_BATCH"],
    )

    assert len(out) == 25
    assert len(batch_waves) == 1
    assert len(batch_waves[0]) == 3
    # 첫 번째 서브그룹 마지막 줄(J_12)이 두 번째 서브그룹 문맥으로 전달되어야 함
    assert "J_12" in batch_waves[0][1]
    assert "J_13" in batch_waves[0][0]
    assert "AFTER_BATCH" not in batch_waves[0][0]
    assert "AFTER_BATCH" in batch_waves[0][-1]
    assert out[0] == "번역_1"
    assert out[12] == "단건_1"
    assert out[24] == "번역_1"
    assert len(seq_calls) == 1


def test_translate_many_parallel_batch_exception_falls_back_sequential(monkeypatch: Any) -> None:
    translator = LocalLlmTranslator(group_size=12, parallel_groups=4)
    seq_calls: list[int] = []

    def fail_batch(messages_list: list[list[dict[str, str]]], max_new_tokens: int = 400) -> list[str]:
        raise RuntimeError("CUDA OOM simulated")

    def fake_seq(messages: list[dict[str, str]], max_new_tokens: int = 400) -> str:
        prompt = messages[0]["content"]
        m_items = [ln for ln in prompt.splitlines() if ". SRC_" in ln]
        seq_calls.append(len(m_items))
        return "\n".join(f"{i}. OK_{i}" for i in range(1, len(m_items) + 1))

    monkeypatch.setattr(translator, "_generate_raw_batch", fail_batch)
    monkeypatch.setattr(translator, "_generate_raw", fake_seq)

    out = translator.translate_batch(
        [f"SRC_{i}" for i in range(25)],
        source_lang="ja",
        target_lang="ko",
    )
    assert len(out) == 25
    assert all(item.startswith("OK_") for item in out)
    assert seq_calls == [12, 12, 1]
