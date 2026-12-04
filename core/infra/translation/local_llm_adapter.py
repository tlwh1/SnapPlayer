"""로컬 GPU 양자화 LLM(Gemma-3 / Qwen3 등) 문맥 기반 한국어 번역 어댑터.

RTX 4080(16GB VRAM) 등 로컬 GPU에서 외부 API 한도·요금 없이 완전히 오프라인으로
직전 대사 문맥(context_before)과 말투를 유지해 자연스러운 한국어 자막을 생성합니다.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, Optional

from config import LANGUAGE_MAP
from core.domain.interfaces import TranslatorInterface
from core.infra.translation.prompt_utils import (
    build_numbered_reflection_messages,
    build_numbered_translation_messages,
    parse_numbered_output,
    resolve_llm_language_name,
    TranslationResponseError,
)
from core.logger import get_logger
from core.runtime_env import release_cuda_memory, select_device


logger = get_logger("substream.translator.llm_local")


class LocalLlmTranslator(TranslatorInterface):
    """Transformers + bitsandbytes 4-bit 기반 로컬 GPU 문맥 번역 어댑터."""

    translator_id = "llm_local"

    @property
    def is_loaded(self) -> bool:
        """Transformers 모델이 메모리에 적재되었는지 반환합니다."""
        return self._model is not None

    def __init__(
        self,
        model_name: str = "unsloth/gemma-3-12b-it-bnb-4bit",
        *,
        device: str = "cuda",
        cache_dir: Optional[Path] = None,
        group_size: int = 12,
        parallel_groups: int = 4,
    ) -> None:
        self._model_name = model_name
        self._device_req = device
        self._cache_dir = cache_dir
        self._group_size = max(1, int(group_size))
        self._parallel_groups = max(1, int(parallel_groups))
        self._model = None
        self._tokenizer = None
        self._loaded_key: Optional[tuple[str, str]] = None
        self._lock = threading.RLock()

    def _ensure_loaded(self) -> tuple[object, object, str]:
        resolved_device = select_device(self._device_req)
        key = (self._model_name, resolved_device)

        if self._model is not None and self._tokenizer is not None and self._loaded_key == key:
            return self._model, self._tokenizer, resolved_device

        self.unload()
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        cache_str = str(self._cache_dir) if self._cache_dir else None
        logger.info("로컬 GPU LLM 번역 모델 로드 중: model=%s, device=%s", self._model_name, resolved_device)

        tokenizer = AutoTokenizer.from_pretrained(self._model_name, cache_dir=cache_str)
        load_kwargs: dict[str, object] = {"cache_dir": cache_str}
        if resolved_device == "cuda":
            load_kwargs["device_map"] = "cuda"
            load_kwargs["dtype"] = torch.bfloat16
        else:
            load_kwargs["dtype"] = torch.float32

        model = AutoModelForCausalLM.from_pretrained(self._model_name, **load_kwargs)
        if resolved_device != "cuda":
            model = model.to("cpu")
        model.eval()

        if hasattr(model, "generation_config") and model.generation_config is not None:
            model.generation_config.max_length = None

        self._model = model
        self._tokenizer = tokenizer
        self._loaded_key = key
        return model, tokenizer, resolved_device

    @staticmethod
    def _build_prompt(
        lines: list[str],
        *,
        src_name: str,
        tgt_name: str,
        context_before: Optional[list[str]],
        context_after: Optional[list[str]] = None,
        glossary: Optional[str] = None,
        topic_context: Optional[str] = None,
        line_hints: Optional[list[dict[str, Any]]] = None,
    ) -> list[dict[str, str]]:
        return build_numbered_translation_messages(
            lines,
            src_name=src_name,
            tgt_name=tgt_name,
            context_before=context_before,
            context_after=context_after,
            glossary=glossary,
            topic_context=topic_context,
            line_hints=line_hints,
        )

    @staticmethod
    def _parse_numbered_output(raw_text: str, expected_count: int) -> Optional[list[str]]:
        return parse_numbered_output(raw_text, expected_count)

    def _format_prompt_text(self, tokenizer: object, messages: list[dict[str, str]]) -> str:
        template_kwargs: dict[str, object] = {
            "tokenize": False,
            "add_generation_prompt": True,
        }
        if "qwen3" in self._model_name.lower():
            template_kwargs["enable_thinking"] = False

        try:
            return tokenizer.apply_chat_template(messages, **template_kwargs)  # type: ignore[attr-defined]
        except TypeError:
            template_kwargs.pop("enable_thinking", None)
            return tokenizer.apply_chat_template(messages, **template_kwargs)  # type: ignore[attr-defined]

    def _generate_raw(self, messages: list[dict[str, str]], max_new_tokens: int) -> str:
        import torch

        model, tokenizer, device = self._ensure_loaded()
        prompt_text = self._format_prompt_text(tokenizer, messages)
        inputs = tokenizer([prompt_text], return_tensors="pt").to(device)
        with torch.inference_mode():
            generated = model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                do_sample=False,
                temperature=None,
                top_p=None,
                top_k=None,
            )
        out_tokens = generated[0][inputs.input_ids.shape[1] :]
        return tokenizer.decode(out_tokens, skip_special_tokens=True).strip()

    def _generate_raw_batch(
        self,
        messages_list: list[list[dict[str, str]]],
        max_new_tokens: int,
    ) -> list[str]:
        """여러 번역 프롬프트를 좌측 패딩 배치로 묶어 단일 GPU generate()로 병렬 추론합니다."""
        if not messages_list:
            return []
        if len(messages_list) == 1:
            return [self._generate_raw(messages_list[0], max_new_tokens)]

        import torch

        model, tokenizer, device = self._ensure_loaded()
        tokenizer.padding_side = "left"
        if getattr(tokenizer, "pad_token", None) is None and getattr(tokenizer, "eos_token", None) is not None:
            tokenizer.pad_token = tokenizer.eos_token

        prompt_texts = [self._format_prompt_text(tokenizer, msgs) for msgs in messages_list]
        inputs = tokenizer(prompt_texts, return_tensors="pt", padding=True).to(device)
        prompt_width = int(inputs.input_ids.shape[1])
        with torch.inference_mode():
            generated = model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                do_sample=False,
                temperature=None,
                top_p=None,
                top_k=None,
            )
        return [
            tokenizer.decode(generated[idx][prompt_width:], skip_special_tokens=True).strip()
            for idx in range(len(messages_list))
        ]

    def _translate_group(
        self,
        lines: list[str],
        *,
        src_name: str,
        tgt_name: str,
        context_before: Optional[list[str]],
        context_after: Optional[list[str]] = None,
        glossary: Optional[str] = None,
        line_hints: Optional[list[dict[str, Any]]] = None,
    ) -> list[str]:
        if not lines:
            return []

        messages = self._build_prompt(
            lines,
            src_name=src_name,
            tgt_name=tgt_name,
            context_before=context_before,
            context_after=context_after,
            glossary=glossary,
            line_hints=line_hints,
        )
        max_tokens = min(640, max(128, len(lines) * 64))
        raw = self._generate_raw(messages, max_new_tokens=max_tokens)
        parsed = self._parse_numbered_output(raw, len(lines))
        if parsed is not None:
            return parsed

        # 다중 문장 출력 형식이 어긋나면 절반 분할 후 최종 단건 폴백으로 원문 유실 방지
        if len(lines) > 1:
            logger.warning("로컬 LLM 번호 출력 불일치(%d줄), 분할 재시도합니다.", len(lines))
            mid = len(lines) // 2
            left_hints = line_hints[:mid] if line_hints and len(line_hints) == len(lines) else None
            right_hints = line_hints[mid:] if line_hints and len(line_hints) == len(lines) else None
            left = self._translate_group(
                lines[:mid],
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=context_before,
                context_after=(lines[mid : mid + 2] + (context_after or []))[:2],
                glossary=glossary,
                line_hints=left_hints,
            )
            right_ctx = (
                (context_before or [])
                + [f"{s} => {t}" if (t and t != s) else s for s, t in zip(lines[:mid], left)]
            )[-3:]
            right = self._translate_group(
                lines[mid:],
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=right_ctx,
                context_after=context_after,
                glossary=glossary,
                line_hints=right_hints,
            )
            return left + right

        # 단건 폴백 정제
        cleaned = re.sub(r"^\s*1[.):]\s*", "", raw.splitlines()[0] if raw else "").strip()
        if not cleaned:
            raise TranslationResponseError("로컬 번역 응답이 비어 있습니다.")
        return [cleaned]

    def _refine_group(
        self,
        source_lines: list[str],
        draft_lines: list[str],
        *,
        src_name: str,
        tgt_name: str,
        context_before: Optional[list[str]],
        context_after: Optional[list[str]] = None,
        glossary: Optional[str] = None,
        line_hints: Optional[list[dict[str, Any]]] = None,
    ) -> list[str]:
        if not source_lines:
            return []
        messages = build_numbered_reflection_messages(
            source_lines,
            draft_lines,
            src_name=src_name,
            tgt_name=tgt_name,
            context_before=context_before,
            context_after=context_after,
            glossary=glossary,
            line_hints=line_hints,
        )
        max_tokens = min(640, max(128, len(source_lines) * 64))
        try:
            raw = self._generate_raw(messages, max_new_tokens=max_tokens)
            parsed = self._parse_numbered_output(raw, len(source_lines))
            if parsed is not None:
                return parsed
        except Exception as exc:
            logger.warning("로컬 LLM Reflection 검수 실패(초벌 유지): %s", exc)
            return list(draft_lines)

        if len(source_lines) > 1:
            mid = len(source_lines) // 2
            left_hints = line_hints[:mid] if line_hints and len(line_hints) == len(source_lines) else None
            right_hints = line_hints[mid:] if line_hints and len(line_hints) == len(source_lines) else None
            left = self._refine_group(
                source_lines[:mid],
                draft_lines[:mid],
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=context_before,
                context_after=(source_lines[mid : mid + 2] + (context_after or []))[:2],
                glossary=glossary,
                line_hints=left_hints,
            )
            right_ctx = (
                (context_before or [])
                + [f"{s} => {t}" if (t and t != s) else s for s, t in zip(source_lines[:mid], left)]
            )[-3:]
            right = self._refine_group(
                source_lines[mid:],
                draft_lines[mid:],
                src_name=src_name,
                tgt_name=tgt_name,
                context_before=right_ctx,
                context_after=context_after,
                glossary=glossary,
                line_hints=right_hints,
            )
            return left + right
        return list(draft_lines)

    def complete_chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 384,
    ) -> str:
        """용어집 추출 등 보조 작업을 위해 단일 채팅 추론을 실행합니다."""
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        return self._generate_raw(messages, max_new_tokens=max_tokens)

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

        src_name = resolve_llm_language_name(source_lang, LANGUAGE_MAP, default="Japanese")
        tgt_name = resolve_llm_language_name(target_lang, LANGUAGE_MAP, default="Korean")

        non_empty_indices = [i for i, t in enumerate(texts) if t.strip()]
        if not non_empty_indices:
            return ["" for _ in texts]

        batch_inputs = [texts[i].strip() for i in non_empty_indices]
        has_hints = bool(line_hints and len(line_hints) == len(texts))
        batch_hints = [line_hints[i] for i in non_empty_indices] if has_hints and line_hints else None
        with self._lock:
            if len(batch_inputs) <= self._group_size:
                translated_inputs = self._translate_group(
                    batch_inputs,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=context_before,
                    context_after=context_after,
                    glossary=glossary,
                    line_hints=batch_hints,
                )
            else:
                translated_inputs = self._translate_many_parallel(
                    batch_inputs,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=context_before,
                    context_after=context_after,
                    glossary=glossary,
                    line_hints=batch_hints,
                )

        output = ["" for _ in texts]
        for orig_idx, trans_text in zip(non_empty_indices, translated_inputs):
            output[orig_idx] = trans_text
        return output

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

        src_name = resolve_llm_language_name(source_lang, LANGUAGE_MAP, default="Japanese")
        tgt_name = resolve_llm_language_name(target_lang, LANGUAGE_MAP, default="Korean")

        non_empty_indices = [i for i, t in enumerate(texts) if t.strip()]
        if not non_empty_indices:
            return list(drafts)

        src_inputs = [texts[i].strip() for i in non_empty_indices]
        dft_inputs = [(drafts[i] or texts[i]).strip() for i in non_empty_indices]
        has_hints = bool(line_hints and len(line_hints) == len(texts))
        ref_hints = [line_hints[i] for i in non_empty_indices] if has_hints and line_hints else []
        base_ctx = list(context_before or [])
        refined_inputs: list[str] = []
        with self._lock:
            for start in range(0, len(src_inputs), self._group_size):
                s_grp = src_inputs[start : start + self._group_size]
                d_grp = dft_inputs[start : start + self._group_size]
                h_grp = ref_hints[start : start + self._group_size] if has_hints else None
                ctx = (base_ctx + src_inputs[:start])[-3:]
                refined_inputs.extend(
                    self._refine_group(
                        s_grp,
                        d_grp,
                        src_name=src_name,
                        tgt_name=tgt_name,
                        context_before=ctx,
                        context_after=(src_inputs[start + len(s_grp) : start + len(s_grp) + 2] + (context_after or []))[:2],
                        glossary=glossary,
                        line_hints=h_grp,
                    )
                )

        output = list(drafts)
        for orig_idx, refined_text in zip(non_empty_indices, refined_inputs):
            output[orig_idx] = refined_text or drafts[orig_idx]
        return output

    def _translate_many_parallel(
        self,
        lines: list[str],
        *,
        src_name: str,
        tgt_name: str,
        context_before: Optional[list[str]],
        context_after: Optional[list[str]] = None,
        glossary: Optional[str] = None,
        line_hints: Optional[list[dict[str, Any]]] = None,
    ) -> list[str]:
        """다수의 자막 문장을 서브그룹으로 분할한 뒤 최대 N개씩 병렬 추론해 메모리 대역폭 병목을 해소합니다."""
        base_ctx = list(context_before or [])
        has_hints = bool(line_hints and len(line_hints) == len(lines))
        subgroups: list[tuple[list[str], list[str], list[str], Optional[list[dict[str, Any]]]]] = []
        for start in range(0, len(lines), self._group_size):
            grp = lines[start : start + self._group_size]
            h_grp = line_hints[start : start + self._group_size] if has_hints and line_hints else None
            ctx = (base_ctx + lines[:start])[-3:]
            end = start + len(grp)
            after = (lines[end : end + 2] + (context_after or []))[:2]
            subgroups.append((grp, ctx, after, h_grp))

        results: list[str] = []
        for w_start in range(0, len(subgroups), self._parallel_groups):
            wave = subgroups[w_start : w_start + self._parallel_groups]
            if len(wave) == 1:
                grp, ctx, after, h_grp = wave[0]
                results.extend(
                    self._translate_group(
                        grp,
                        src_name=src_name,
                        tgt_name=tgt_name,
                        context_before=ctx,
                        context_after=after,
                        glossary=glossary,
                        line_hints=h_grp,
                    )
                )
                continue

            wave_msgs = [
                self._build_prompt(
                    grp,
                    src_name=src_name,
                    tgt_name=tgt_name,
                    context_before=ctx,
                    context_after=after,
                    glossary=glossary,
                    line_hints=h_grp,
                )
                for grp, ctx, after, h_grp in wave
            ]
            max_grp_len = max(len(grp) for grp, _, _, _ in wave)
            max_tokens = min(600, max(128, max_grp_len * 48))

            raw_outputs: Optional[list[str]] = None
            try:
                raw_outputs = self._generate_raw_batch(wave_msgs, max_new_tokens=max_tokens)
            except Exception as exc:
                logger.warning("병렬 LLM 배치 생성 실패(%d그룹), 순차 폴백 전환: %s", len(wave), exc)
                release_cuda_memory()

            if raw_outputs is None or len(raw_outputs) != len(wave):
                for grp, ctx, after, h_grp in wave:
                    results.extend(
                        self._translate_group(
                            grp,
                            src_name=src_name,
                            tgt_name=tgt_name,
                            context_before=ctx,
                            context_after=after,
                            glossary=glossary,
                            line_hints=h_grp,
                        )
                    )
                continue

            for (grp, ctx, after, h_grp), raw in zip(wave, raw_outputs):
                parsed = self._parse_numbered_output(raw, len(grp))
                if parsed is not None:
                    results.extend(parsed)
                else:
                    results.extend(
                        self._translate_group(
                            grp,
                            src_name=src_name,
                            tgt_name=tgt_name,
                            context_before=ctx,
                            context_after=after,
                            glossary=glossary,
                            line_hints=h_grp,
                        )
                    )
        return results

    def unload(self) -> None:
        with self._lock:
            if self._model is not None or self._tokenizer is not None:
                self._model = None
                self._tokenizer = None
                self._loaded_key = None
                release_cuda_memory()
