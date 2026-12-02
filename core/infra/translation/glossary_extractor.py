"""AI 기반 고유명사·전문용어 자동 용어집 추출 유틸리티.

영상 제목·설명·초기 대사 샘플에서 인물명, 지명, 고유명사, 반복 전문용어를 추출해
번역 프롬프트에 바로 주입할 수 있는 `원어=한국어` 형식의 용어집을 생성합니다.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Optional

from core.domain.interfaces import TranslatorInterface
from core.infra.translation.prompt_utils import normalize_glossary, resolve_llm_language_name

_LINE_PREFIX_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s*")
_CODE_FENCE_RE = re.compile(r"^\s*```")
_CJK_RE = re.compile(r"[\uac00-\ud7af\u3040-\u30ff\u3400-\u9fff]")


def select_glossary_for_source(entries: Iterable[str], source_texts: Iterable[str]) -> list[str]:
    """자동·OCR 용어 중 현재 원문에 나타난 항목만 후보로 남깁니다."""
    def normalize(text: str) -> str:
        return " ".join(unicodedata.normalize("NFKC", text).casefold().split())

    sources = [normalize(text) for text in source_texts]
    selected = []
    for entry in entries:
        term, separator, _ = entry.partition("=")
        term = normalize(term)
        if not separator or not term:
            continue
        if _CJK_RE.search(term):
            matched = any(term in text for text in sources)
        else:
            suffix = r"(?:s|es)?" if term[-1].isascii() and term[-1].isalpha() else ""
            pattern = re.compile(rf"(?<!\w){re.escape(term)}{suffix}(?!\w)")
            matched = any(pattern.search(text) for text in sources)
        if matched:
            selected.append(entry)
    return selected


def build_glossary_extraction_prompts(
    sample_text: str,
    *,
    title: str = "",
    source_lang: str = "ja",
    target_lang: str = "ko",
    max_entries: int = 15,
) -> tuple[str, str]:
    """고유명사/용어집 추출용 시스템·유저 프롬프트를 생성합니다."""
    src_name = resolve_llm_language_name(source_lang) if source_lang != "auto" else "the source language"
    tgt_name = resolve_llm_language_name(target_lang)
    trimmed_text = (sample_text or "").strip()[:2600]
    trimmed_title = (title or "").strip()[:300]

    system_prompt = (
        "You are a subtitle localization terminology expert. "
        f"Extract key recurring proper nouns, character/speaker names, place names, titles, and domain terms "
        f"from the provided {src_name} media context so subtitle translation into {tgt_name} stays consistent.\n"
        "Output rules:\n"
        "1. Output strictly one entry per line in the exact format: OriginalTerm=Translated{tgt_name}\n"
        "2. Only include genuinely specific names, places, organizations, or specialized terms (exclude common words).\n"
        "3. Keep at most {max_entries} high-value entries. If none exist, output NONE.\n"
        "4. Distinguish domain carefully: for tech/AI topics, transliterate AI/software codenames phonetically into {tgt_name} "
        "(e.g., hydrogen=하이드로젠, carbon=카본, neon=네온, argon=아르곤, antigravity=안티그래비티, opus=오푸스); "
        "HOWEVER, for science, astronomy, physics, or chemistry topics, NEVER transliterate planets or chemical elements phonetically — "
        "always use standard localized names (e.g., Neptune=해왕성, Pluto=명왕성, Uranus=천왕성, Saturn=토성, Jupiter=목성, hydrogen=수소, carbon=탄소).\n"
        "5. Do NOT output commentary, markdown fences, or numbering."
    )
    system_prompt = system_prompt.replace("{max_entries}", str(max_entries)).replace("{tgt_name}", tgt_name)

    parts: list[str] = []
    if trimmed_title:
        parts.append(f"Title: {trimmed_title}")
    if trimmed_text:
        parts.append(f"Context / Dialogue sample:\n{trimmed_text}")
    user_prompt = "\n\n".join(parts) if parts else "NONE"
    return system_prompt, user_prompt


_SCIENCE_PLANET_REWRITES_KO: dict[str, tuple[re.Pattern[str], str]] = {
    "neptune": (re.compile(r"^(?:넵튠|냅튠|네ptune)$", re.IGNORECASE), "해왕성"),
    "pluto": (re.compile(r"^(?:플루토|pluto)$", re.IGNORECASE), "명왕성"),
    "uranus": (re.compile(r"^(?:우라누스|유라너스|uranus)$", re.IGNORECASE), "천왕성"),
    "saturn": (re.compile(r"^(?:새턴|사턴|saturn)$", re.IGNORECASE), "토성"),
    "jupiter": (re.compile(r"^(?:주피터|유피테르|jupiter)$", re.IGNORECASE), "목성"),
    "hydrogen": (re.compile(r"^(?:하이드로젠|hydrogen)$", re.IGNORECASE), "수소"),
    "carbon": (re.compile(r"^(?:카본|carbon)$", re.IGNORECASE), "탄소"),
}
_TECH_AI_CTX_GUARD_RE = re.compile(
    r"\b(?:llm|ai|gpt|claude|opus|sonnet|haiku|gemini|anthropic|openai|agent|agents|subagents?|coding|ide|antigravity|benchmark|model\s+card)\b",
    re.IGNORECASE,
)


def sanitize_extracted_glossary_entries(
    entries: Iterable[str],
    *,
    sample_text: str = "",
    title: str = "",
    target_lang: str = "ko",
) -> list[str]:
    """추출된 용어집 후보에서 도메인 문맥과 충돌하는 오역 음차(예: 천문 영상의 hydrogen=하이드로젠, Neptune=넵튠)를 정제합니다."""
    out = [str(e or "").strip() for e in entries if str(e or "").strip()]
    tgt_base = (target_lang or "ko").strip().lower().split("-")[0].split("_")[0]
    if tgt_base != "ko" or not out:
        return out
    ctx_blob = f"{title or ''} {sample_text or ''}"
    is_tech_ai = bool(_TECH_AI_CTX_GUARD_RE.search(ctx_blob))
    repaired: list[str] = []
    for entry in out:
        left, sep, right = entry.partition("=")
        if not sep:
            repaired.append(entry)
            continue
        k = left.strip().lower()
        v = right.strip()
        if k in {"hydrogen", "carbon"} and is_tech_ai:
            repaired.append(entry)
            continue
        if k == "saturn" and re.search(r"\b(?:sega|apollo|rocket)\b", ctx_blob, re.IGNORECASE):
            repaired.append(entry)
            continue
        rule = _SCIENCE_PLANET_REWRITES_KO.get(k)
        if rule is not None and rule[0].match(v):
            repaired.append(f"{left.strip()}={rule[1]}")
            continue
        repaired.append(entry)
    return repaired


def parse_glossary_candidates(raw_output: str, *, max_entries: int = 15) -> list[str]:
    """LLM 응답 텍스트에서 유효한 `원어=번역` 용어집 라인만 정제해 추출합니다."""
    if not raw_output or raw_output.strip().upper() == "NONE":
        return []

    cleaned_lines: list[str] = []
    for raw_line in raw_output.splitlines():
        line = _CODE_FENCE_RE.sub("", raw_line).strip()
        if not line or line.upper() == "NONE":
            continue
        line = _LINE_PREFIX_RE.sub("", line).strip()
        if "=" not in line and "->" in line:
            left, right = line.split("->", 1)
            line = f"{left.strip()}={right.strip()}"
        elif "=" not in line and ":" in line and "http" not in line.lower():
            left, right = line.split(":", 1)
            if 1 <= len(left.strip()) <= 40 and 1 <= len(right.strip()) <= 60:
                line = f"{left.strip()}={right.strip()}"
        if "=" not in line:
            continue
        cleaned_lines.append(line)

    normalized = normalize_glossary("\n".join(cleaned_lines))
    if not normalized:
        return []
    return [item.strip() for item in normalized.splitlines() if item.strip()][:max_entries]


def merge_glossary_text(existing_glossary: str, new_entries: Iterable[str], *, max_entries: int = 30) -> tuple[str, list[str]]:
    """기존 용어집에 없는 키만 중복 없이 추가하고 병합 결과와 실제 추가 목록을 반환합니다."""
    existing_norm = normalize_glossary(existing_glossary)
    merged_lines = [line.strip() for line in existing_norm.splitlines() if line.strip()]
    seen_keys = {line.split("=", 1)[0].strip().lower() for line in merged_lines if "=" in line}

    added: list[str] = []
    for entry in new_entries:
        if "=" not in entry:
            continue
        src, dst = entry.split("=", 1)
        src_clean = src.strip()
        dst_clean = dst.strip()
        if not src_clean or not dst_clean:
            continue
        key = src_clean.lower()
        if key in seen_keys:
            continue
        if len(merged_lines) >= max_entries:
            break
        pair = f"{src_clean}={dst_clean}"
        seen_keys.add(key)
        merged_lines.append(pair)
        added.append(pair)

    return "\n".join(merged_lines), added


def extract_glossary_with_translator(
    translator: TranslatorInterface,
    *,
    sample_text: str,
    title: str = "",
    source_lang: str = "ja",
    target_lang: str = "ko",
    existing_glossary: str = "",
    max_entries: int = 12,
) -> tuple[list[str], str, list[str]]:
    """활성 번역 어댑터로 용어집 후보를 추출하고 기존 용어집과 병합합니다."""
    sys_prompt, user_prompt = build_glossary_extraction_prompts(
        sample_text,
        title=title,
        source_lang=source_lang,
        target_lang=target_lang,
        max_entries=max_entries,
    )
    raw = translator.complete_chat(sys_prompt, user_prompt, max_tokens=320)
    candidates = parse_glossary_candidates(raw, max_entries=max_entries)
    candidates = sanitize_extracted_glossary_entries(
        candidates,
        sample_text=sample_text,
        title=title,
        target_lang=target_lang,
    )
    merged_text, added = merge_glossary_text(existing_glossary, candidates)
    return candidates, merged_text, added
