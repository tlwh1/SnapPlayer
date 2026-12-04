"""OpenAI 호환 LLM 번역 어댑터 (Ollama / LM Studio / vLLM / DeepSeek / OpenAI 등).

구어체·감정·화자 존댓말·문맥 연결이 중요한 일본어/영어 영상 자막을
슬라이딩 컨텍스트(이전 대사 문맥)와 함께 자연스러운 한국어 자막으로 번역합니다.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

import httpx

from config import LANGUAGE_MAP
from core.domain.interfaces import TranslatorInterface
from core.infra.translation.prompt_utils import (
    format_cue_hints_block,
    format_lookahead_context_block,
    normalize_glossary,
    sanitize_translated_subtitle_text,
    clean_translation_response,
)
from core.infra.translation.terminology_ko import format_terminology_hints_block
from core.logger import get_logger


logger = get_logger("substream.translator.openai_compat")

_JSON_BLOCK_RE = re.compile(r"\{[\s\S]*\}")


class OpenAICompatTranslator(TranslatorInterface):
    """OpenAI Chat Completions API 호환 문맥 기반 자막 번역 어댑터."""

    translator_id = "openai_compat"

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434/v1",
        api_key: str = "ollama",
        model: str = "qwen2.5:14b",
        timeout_sec: float = 90.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key or "ollama"
        self._model = model
        self._timeout = timeout_sec

    def _call_llm(self, system_prompt: str, user_prompt: str) -> str:
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        with httpx.Client(timeout=self._timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return ""
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        return content.strip() if isinstance(content, str) else ""

    @staticmethod
    def _parse_json_translations(raw_text: str, expected_count: int) -> Optional[list[str]]:
        match = _JSON_BLOCK_RE.search(raw_text)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None

        if not isinstance(parsed, dict):
            return None
        items = parsed.get("translations")
        if not isinstance(items, list) or len(items) != expected_count:
            return None
        results = [clean_translation_response(item) for item in items]
        return results if all(results) else None

    def complete_chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 384,
    ) -> str:
        """용어집 추출 등 보조 작업을 위해 OpenAI 호환 엔드포인트로 단일 추론을 실행합니다."""
        return self._call_llm(system_prompt, user_prompt)

    def translate_batch(
        self,
        texts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
        context_after: Optional[list[str]] = None,
        glossary: Optional[str] = None,
        line_hints: Optional[list[dict[str, Any]]] = None,
    ) -> list[str]:
        if not texts:
            return []

        src_name = LANGUAGE_MAP.get(source_lang, {}).get("name", source_lang)
        tgt_name = LANGUAGE_MAP.get(target_lang, {}).get("name", target_lang)
        norm_glossary = normalize_glossary(glossary)

        glossary_rule = " 용어집(Glossary)의 고유명사·인명·호칭 표기를 반드시 따르세요." if norm_glossary else ""
        system_prompt = (
            f"당신은 전문 영상 자막·더빙 구어체 번역가입니다. {src_name} 대사를 딱딱한 번역투나 직역 대명사('당신', '그것') 없이 "
            f"실제 말하듯 자연스럽고 간결한 {tgt_name} 구어체 자막으로 번역하세요. "
            "[Cue Timing & Speaker Hints]가 주어지면 해당 발화 시간(목표 글자 수)과 화자 톤(존댓말/반말)에 맞춰 압축하세요."
            f"{glossary_rule} 불필요한 설명, 태그, 주석 없이 반드시 JSON 형식 "
            '{"translations": ["번역1", "번역2", ...]} 만 출력하세요. 입력 배열 길이와 정확히 일치해야 합니다.'
        )

        glossary_block = f"[용어집 / 인명 사전]\n{norm_glossary}\n\n" if norm_glossary else ""
        context_block = ""
        if context_before:
            ctx_lines = "\n".join(f"- {c}" for c in context_before[-3:] if c.strip())
            if ctx_lines:
                context_block = f"[직전 대사 문맥 (번역 출력에 포함하지 말 것)]\n{ctx_lines}\n\n"
        hints_block = format_cue_hints_block(line_hints, len(texts), target_lang=tgt_name)
        term_block = format_terminology_hints_block(
            texts,
            source_lang=source_lang,
            target_lang=target_lang,
            existing_glossary=norm_glossary,
        )

        user_prompt = (
            f"{glossary_block}"
            f"{context_block}"
            f"{format_lookahead_context_block(context_after)}"
            f"{term_block}"
            f"{hints_block}"
            f"[번역할 대사 목록 ({len(texts)}개)]\n"
            f"{json.dumps(texts, ensure_ascii=False)}"
        )

        try:
            raw = self._call_llm(system_prompt, user_prompt)
            parsed = self._parse_json_translations(raw, len(texts))
            if parsed is not None:
                return parsed
            logger.warning("LLM JSON 배열 개수 불일치, 단건 번역 폴백 실행")
        except Exception as exc:
            raise RuntimeError(
                f"LLM 번역 서버({self._base_url}, 모델={self._model}) 호출 실패: {exc}"
            ) from exc

        # 단건 폴백
        results: list[str] = []
        single_sys = (
            f"당신은 전문 영상 자막 번역가입니다. 다음 {src_name} 대사 한 줄을 자연스러운 {tgt_name} 자막 한 줄로만 출력하세요."
        )
        if norm_glossary:
            single_sys += f"\n용어집:\n{norm_glossary}"
        for index, line in enumerate(texts):
            if not line.strip():
                results.append("")
                continue
            after = (texts[index + 1 : index + 3] + (context_after or []))[:2]
            out = self._call_llm(single_sys, f"{format_lookahead_context_block(after)}{line}")
            cleaned_out = sanitize_translated_subtitle_text(out)
            results.append(cleaned_out)
        return results

    def refine_batch(
        self,
        texts: list[str],
        drafts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
        context_after: Optional[list[str]] = None,
        glossary: Optional[str] = None,
        line_hints: Optional[list[dict[str, Any]]] = None,
    ) -> list[str]:
        if not texts or len(texts) != len(drafts):
            return list(drafts)

        src_name = LANGUAGE_MAP.get(source_lang, {}).get("name", source_lang)
        tgt_name = LANGUAGE_MAP.get(target_lang, {}).get("name", target_lang)
        norm_glossary = normalize_glossary(glossary)

        system_prompt = (
            f"당신은 {src_name}→{tgt_name} 전문 구어체 자막·더빙 감수자입니다. 원문과 1차 초벌 번역을 비교하여 "
            "직역투·문어체 어미('~것입니다')·오역·불필요한 대명사를 자연스럽고 짧은 구어체로 다듬고, "
            "[Cue Timing & Speaker Hints]의 목표 글자 수·화자 말투(존댓말/반말) 및 용어집 표기를 통일하세요. "
            '설명·태그 없이 반드시 JSON 형식 {"translations": ["검수1", "검수2", ...]} 만 출력하세요. 입력 개수와 정확히 일치해야 합니다.'
        )
        glossary_block = f"[용어집 / 인명 사전]\n{norm_glossary}\n\n" if norm_glossary else ""
        context_block = ""
        if context_before:
            ctx_lines = "\n".join(f"- {c}" for c in context_before[-3:] if c.strip())
            if ctx_lines:
                context_block = f"[직전 대사 문맥 (참고용)]\n{ctx_lines}\n\n"
        hints_block = format_cue_hints_block(line_hints, len(texts), target_lang=tgt_name)

        pairs = [
            {"source": src, "draft": dft}
            for src, dft in zip(texts, drafts)
        ]
        user_prompt = (
            f"{glossary_block}"
            f"{context_block}"
            f"{format_lookahead_context_block(context_after)}"
            f"{hints_block}"
            f"[검수할 원문/초벌 목록 ({len(pairs)}개)]\n"
            f"{json.dumps(pairs, ensure_ascii=False)}"
        )

        try:
            raw = self._call_llm(system_prompt, user_prompt)
            parsed = self._parse_json_translations(raw, len(texts))
            if parsed is not None:
                return [item or dft for item, dft in zip(parsed, drafts)]
            logger.warning("OpenAI 호환 Reflection JSON 개수 불일치, 초벌 결과 유지")
        except Exception as exc:
            logger.warning("OpenAI 호환 Reflection 검수 실패(초벌 유지): %s", exc)
        return list(drafts)
