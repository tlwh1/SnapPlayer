"""번역 생략(원문 유지) 어댑터."""

from __future__ import annotations

from typing import Optional

from core.domain.interfaces import TranslatorInterface


class PassThroughTranslator(TranslatorInterface):
    """번역 없이 원문 자막을 그대로 반환하는 어댑터 (원문 추출/테스트용)."""

    translator_id = "passthrough"

    def translate_batch(
        self,
        texts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
    ) -> list[str]:
        return [t.strip() for t in texts]
