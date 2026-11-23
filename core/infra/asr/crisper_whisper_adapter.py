"""CrisperWhisper 2.0 (arXiv:2607.18934) CTranslate2 정밀 축어/의도 전사 어댑터.

기존 FasterWhisperAsrAdapter의 CUDA/CTranslate2 스트리밍 인프라를 상속하면서
CrisperWhisper 2.0 논문의 핵심인 이중 전사 정책(`intended` vs `verbatim`)과
단어 경계 정밀 정렬을 지원합니다.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterator, Optional

from core.domain.models import AsrSegment, PipelineOptions
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter
from core.logger import get_logger

logger = get_logger("substream.asr.crisper_whisper")

DEFAULT_CRISPER_WHISPER_MODEL = "nyralabs/CrisperWhisper2.0_large"

# CrisperWhisper 축어(verbatim) 출력의 명시적 추임새 토큰 및 자연 발화 필러 정규식
_EXPLICIT_FILLER_TAG_RE = re.compile(r"\s*\[(?:UH|UM|ER|AH|HM|MHM|PAUSE|BREATH)\]\s*", re.IGNORECASE)
_EN_FILLER_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s,.;:!?]))(?:uh+|um+|erm+|hmm+|mhm+)(?=(?:[\s,.;:!?]|$))",
    re.IGNORECASE,
)
_KO_FILLER_RE = re.compile(r"(?:(?<=^)|(?<=[\s,]))(?:어+|음+|그+)(?=(?:[,\s]|$))")
_MULTI_SPACE_RE = re.compile(r"\s{2,}")
_ORPHAN_COMMA_RE = re.compile(r"\s*,\s*,+")
_LEADING_PUNCT_RE = re.compile(r"^[\s,;]+")


def apply_transcription_policy(text: str, policy: str = "intended", lang: str = "en") -> str:
    """CrisperWhisper 2.0 전사 정책(`intended` | `verbatim`)에 따라 텍스트를 정규화합니다.

    - `verbatim`: `[UH]`, `[UM]`, 말더듬·추임새를 원형 그대로 유지(어학·검수·정밀 분석용).
    - `intended`: 추임새 토큰을 깔끔하게 제거해 자막 가독성 및 번역 품질을 극대화.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    mode = (policy or "intended").strip().lower()
    if mode == "verbatim":
        return _MULTI_SPACE_RE.sub(" ", cleaned).strip()

    out = _EXPLICIT_FILLER_TAG_RE.sub(" ", cleaned)
    lang_code = (lang or "").strip().lower()[:2]
    if lang_code in ("", "en", "au"):
        out = _EN_FILLER_RE.sub(" ", out)
    elif lang_code == "ko":
        out = _KO_FILLER_RE.sub(" ", out)
    out = _ORPHAN_COMMA_RE.sub(", ", out)
    out = _MULTI_SPACE_RE.sub(" ", out).strip()
    out = _LEADING_PUNCT_RE.sub("", out).strip()
    return out


class CrisperWhisperAsrAdapter(FasterWhisperAsrAdapter):
    """CrisperWhisper 2.0 (`nyralabs/CrisperWhisper2.0_large`) CTranslate2 어댑터."""

    engine_id = "crisper_whisper"

    def __init__(
        self,
        models_cache_dir: Optional[Path] = None,
        *,
        default_policy: str = "intended",
    ) -> None:
        super().__init__(models_cache_dir=models_cache_dir)
        self._default_policy = (default_policy or "intended").strip().lower()

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        policy = str(getattr(options, "asr_transcription_policy", "") or self._default_policy).strip().lower()
        if policy not in ("intended", "verbatim"):
            policy = "intended"

        effective_options = options
        if not options.asr_model:
            effective_options = replace(options, asr_model=DEFAULT_CRISPER_WHISPER_MODEL)

        for seg in super().transcribe_stream(
            audio_path,
            effective_options,
            on_detected_language=on_detected_language,
            cancel_check=cancel_check,
        ):
            new_text = apply_transcription_policy(seg.text, policy=policy, lang=seg.language or options.source_lang)
            if not new_text:
                continue
            yield replace(seg, text=new_text) if new_text != seg.text else seg
