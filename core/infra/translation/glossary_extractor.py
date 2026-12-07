"""AI 기반 고유명사·전문용어 자동 용어집 추출 유틸리티.

영상 제목·설명·초기 대사 샘플에서 인물명, 지명, 고유명사, 반복 전문용어를 추출해
번역 프롬프트에 바로 주입할 수 있는 `원어=한국어` 형식의 용어집을 생성합니다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import unicodedata
from typing import Iterable, Optional

from core.domain.interfaces import TranslatorInterface
from core.infra.translation.prompt_utils import normalize_glossary, resolve_llm_language_name

_LINE_PREFIX_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s*")
_CODE_FENCE_RE = re.compile(r"^\s*```")
_CJK_RE = re.compile(r"[\uac00-\ud7af\u3040-\u30ff\u3400-\u9fff]")
_KO_FORBIDDEN_SCRIPT_RE = re.compile(r"[\u3040-\u30ff\uff65-\uff9f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_GLOSSARY_META_PAREN_RE = re.compile(
    r"\s*\((?:[^()]{1,28}(?:명|유형|약칭|정보|부품|시스템|플랫폼|매체|프로그램|프레임워크|도구군|도구|장치|모델|제품|기업|회사|브랜드|서비스|개념|표현|강조|기능|용어))[^()]*\)\s*$"
)
_COMMON_NON_GLOSSARY_KEYS: frozenset[str] = frozenset(
    {"go-to", "three lenses", "wide-angled", "angled lens", "presentation", "document", "website"}
)
_TOPIC_HEADER_RE = re.compile(r"^\s*(?:topic|subject|premise|주제)\s*[:：]\s*(.*)$", re.IGNORECASE)
_WORD_SENSES_HEADER_RE = re.compile(r"^\s*(?:word[_\s-]*senses?|polysemy|domain[_\s-]*words?|다의어)\s*[:：]?\s*$", re.IGNORECASE)
_GLOSSARY_HEADER_RE = re.compile(r"^\s*(?:glossary|terms?|proper[_\s-]*nouns?|용어집)\s*[:：]?\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class TopicGuidance:
    """영상 1회 분석으로 추출한 주제 브리프·동적 다의어·고유명사 용어집 번들."""

    topic_premise: str = ""
    word_senses: list[str] = field(default_factory=list)
    glossary_entries: list[str] = field(default_factory=list)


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


def _is_polluted_entry(left: str, right: str, *, tgt_base: str, allow_long_hint: bool = False) -> bool:
    """목표 문자계 잔존(가나/한자 혼입), 문장 통째 추출, 무의미한 동일 치환 여부를 검사합니다."""
    l_clean = left.strip()
    r_clean = right.strip()
    if not l_clean or not r_clean:
        return True
    if l_clean.lower() == r_clean.lower():
        return True
    if not allow_long_hint:
        if l_clean.lower() in _COMMON_NON_GLOSSARY_KEYS:
            return True
        if r_clean.count("(") != r_clean.count(")"):
            return True
        # 지나치게 긴 문장/구절(예: '一撃４万ダメージ=일격 4만 데미지')이 용어집으로 들어와 과적용되는 것 방지
        if len(l_clean.split()) >= 5:
            return True
        if not re.search(r"[A-Za-z]", l_clean) and len(re.sub(r"\s+", "", l_clean)) > 12:
            return True
    if tgt_base == "ko":
        # 한국어 목표 번역에 일본어 가나(き/ス)나 한자가 섞여 들어오면 즉시 폐기
        if _KO_FORBIDDEN_SCRIPT_RE.search(r_clean):
            return True
        # 한글이 한 글자도 없는 단순 영문 복사는 다의어 설명이 아닌 한 용어집으로 가치가 없음
        if not allow_long_hint and not re.search(r"[\uac00-\ud7af]", r_clean):
            return True
    return False


def _clean_guidance_pair(left: str, right: str, *, allow_long_hint: bool) -> tuple[str, str]:
    """좌변의 한국어/병기 괄호 독음(`出汁(다시)`)을 제거하고 우변 동의어 과다 반복·메타 꼬리표를 압축합니다."""
    l_clean = re.sub(r"\s*\([^)]*[\uac00-\ud7af][^)]*\)\s*$", "", left.strip()).strip()
    if not l_clean:
        l_clean = left.strip()
    r_clean = right.strip()
    if not allow_long_hint:
        # GLOSSARY 우변에 붙은 분류 꼬리표('(카메라 모델명)', '(브랜드명)' 등) 제거
        r_clean = _GLOSSARY_META_PAREN_RE.sub("", r_clean).strip()
        if r_clean.endswith("(") or (r_clean.count("(") > r_clean.count(")")):
            r_clean = r_clean.rsplit("(", 1)[0].strip()
    # 쉼표/슬래시로 같은 뜻이 3개 이상 반복 나열되면 앞의 핵심 2개만 유지
    parts = [p.strip() for p in re.split(r"\s*[,，]\s*", r_clean) if p.strip()]
    if len(parts) > 2:
        deduped: list[str] = []
        for p in parts:
            if p not in deduped:
                deduped.append(p)
            if len(deduped) >= 2:
                break
        r_clean = ", ".join(deduped)
    if allow_long_hint and len(r_clean) > 48:
        r_clean = r_clean[:48].rstrip(" ,;(/")
    return l_clean, r_clean


def sanitize_extracted_glossary_entries(
    entries: Iterable[str],
    *,
    sample_text: str = "",
    title: str = "",
    target_lang: str = "ko",
    allow_long_hint: bool = False,
) -> list[str]:
    """추출된 용어집 후보에서 도메인 문맥 충돌 오역 및 타 문자계 잔존(가나/한자 혼입) 항목을 정제합니다."""
    out = [str(e or "").strip() for e in entries if str(e or "").strip()]
    tgt_base = (target_lang or "ko").strip().lower().split("-")[0].split("_")[0]
    if not out:
        return out
    ctx_blob = f"{title or ''} {sample_text or ''}"
    is_tech_ai = bool(_TECH_AI_CTX_GUARD_RE.search(ctx_blob))
    repaired: list[str] = []
    seen_keys: set[str] = set()
    for entry in out:
        left, sep, right = entry.partition("=")
        if not sep:
            continue
        left_clean, right_clean = _clean_guidance_pair(left, right, allow_long_hint=allow_long_hint)
        if _is_polluted_entry(left_clean, right_clean, tgt_base=tgt_base, allow_long_hint=allow_long_hint):
            continue
        key_low = left_clean.lower()
        if key_low in seen_keys:
            continue
        seen_keys.add(key_low)
        if tgt_base != "ko":
            repaired.append(f"{left_clean}={right_clean}")
            continue
        k = key_low
        v = right_clean
        if k in {"hydrogen", "carbon"} and is_tech_ai:
            repaired.append(f"{left_clean}={v}")
            continue
        if k == "saturn" and re.search(r"\b(?:sega|apollo|rocket)\b", ctx_blob, re.IGNORECASE):
            repaired.append(f"{left_clean}={v}")
            continue
        rule = _SCIENCE_PLANET_REWRITES_KO.get(k)
        if rule is not None and rule[0].match(v):
            repaired.append(f"{left_clean}={rule[1]}")
            continue
        if (
            k in {"cycle", "combustion cycle", "engine cycle"}
            and re.search(r"\b(?:rocket|propulsion|turbopump|preburner|spacecraft|spacex)\b", ctx_blob, re.IGNORECASE)
            and "순환" in v
        ):
            repaired.append(f"{left_clean}={v.replace('연소 순환', '연소 사이클').replace('순환 과정', '작동 사이클').replace('순환', '사이클')}")
            continue
        # 표준 거시경제 약어 교정 (LLM 초기 시드에서 GDP를 GNP로 오표기하는 혼동 차단)
        if k == "gdp" and re.search(r"국내\s*총생산|gnp", v, re.IGNORECASE):
            repaired.append(f"{left_clean}=국내총생산(GDP)")
            continue
        if k == "gnp" and re.search(r"국민\s*총생산|gdp", v, re.IGNORECASE):
            repaired.append(f"{left_clean}=국민총생산(GNP)")
            continue
        repaired.append(f"{left_clean}={v}")
    # 'Fuji GFX system=후지 GFX 시스템' 등 복합 브랜드 추출 시 단독 'Fuji=후지'도 일관 시딩
    if (
        tgt_base == "ko"
        and not allow_long_hint
        and "fuji" not in seen_keys
        and not re.search(r"\b(?:mount|mt\.?|volcano)\s+fuji\b", ctx_blob, re.IGNORECASE)
        and any(k.startswith("fuji ") and v.startswith("후지") for k, v in ((e.split("=", 1)[0].lower(), e.split("=", 1)[1]) for e in repaired if "=" in e))
    ):
        repaired.append("Fuji=후지")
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


def build_topic_guidance_prompts(
    sample_text: str,
    *,
    title: str = "",
    media_context: str = "",
    source_lang: str = "en",
    target_lang: str = "ko",
    max_senses: int = 8,
    max_glossary: int = 12,
) -> tuple[str, str]:
    """영상 1회 호출로 주제 브리프·동적 다의어·고유명사 용어집을 함께 추출하는 프롬프트를 생성합니다."""
    src_name = resolve_llm_language_name(source_lang) if source_lang != "auto" else "the source language"
    tgt_name = resolve_llm_language_name(target_lang)
    trimmed_title = (title or "").strip()[:280]
    trimmed_ctx = (media_context or "").strip()[:600]
    trimmed_text = (sample_text or "").strip()[:2600]

    system_prompt = (
        "You are an expert audiovisual localization architect preparing a translation brief for subtitle translators.\n"
        f"Analyze the {src_name} video metadata and dialogue sample, and produce THREE sections so translation into {tgt_name} "
        "chooses domain-accurate words instead of literal calques.\n\n"
        "Strict Output Format:\n"
        "TOPIC: <1 concise sentence summarizing the exact domain, activity, and speaker setting>\n"
        "WORD_SENSES:\n"
        f"- <polysemous word, verb, or domain jargon>=<accurate {tgt_name} meaning in this domain (max {max_senses} items)>\n"
        "GLOSSARY:\n"
        f"- <proper noun, product, character, place, or specialized noun>=<consistent {tgt_name} translation (max {max_glossary} items)>\n\n"
        "Rules:\n"
        f"1. Every right-hand side after `=` MUST be concise (at most 1-2 short {tgt_name} equivalents; NEVER repeat synonyms or add parenthetical readings inside the left-hand key) and written purely in {tgt_name} (for Korean, NEVER mix Japanese kana or Chinese Hanzi into the Korean side).\n"
        "2. In WORD_SENSES, focus on words whose literal dictionary translation would be WRONG in this video's domain "
        "(e.g. climbing: tip=암벽화 앞코/발끝, smear=스미어링(고무창 마찰 디딤), volume=볼륨(대형 홀드 구조물); "
        "auto repair: penetrating fluid=침투 윤활유/방청 윤활제, break loose=고착된 볼트를 풀다; "
        "courtroom: cross-examination=반대신문, record=공판 조서; "
        "cooking: reduce=졸이다, stock=육수; gaming: 居合=발도술/거합).\n"
        "3. In GLOSSARY, include ONLY genuine proper nouns, brand/product/game/skill/place names, or specialized terms — "
        "NEVER include common basic nouns like oil, egg, wrench, or full sentences.\n"
        "4. If a section has no items, write NONE under it. Output ONLY the three sections above with no commentary."
    )

    parts: list[str] = []
    if trimmed_title:
        parts.append(f"Title: {trimmed_title}")
    if trimmed_ctx:
        parts.append(f"Description/Context: {trimmed_ctx}")
    if trimmed_text:
        parts.append(f"Dialogue Sample:\n{trimmed_text}")
    user_prompt = "\n\n".join(parts) if parts else "NONE"
    return system_prompt, user_prompt


def parse_topic_guidance_output(
    raw_output: str,
    *,
    sample_text: str = "",
    title: str = "",
    target_lang: str = "ko",
    max_senses: int = 8,
    max_glossary: int = 12,
) -> TopicGuidance:
    """구조화된 `TOPIC / WORD_SENSES / GLOSSARY` LLM 응답을 파싱·정제합니다 (구형 라인 포맷 폴백 포함)."""
    raw = (raw_output or "").strip()
    if not raw or raw.upper() == "NONE":
        return TopicGuidance()

    has_sections = bool(
        re.search(r"^\s*(?:topic|word[_\s-]*senses?|glossary)\s*[:：]", raw, re.IGNORECASE | re.MULTILINE)
    )
    if not has_sections:
        fallback_glossary = parse_glossary_candidates(raw, max_entries=max_glossary)
        fallback_glossary = sanitize_extracted_glossary_entries(
            fallback_glossary,
            sample_text=sample_text,
            title=title,
            target_lang=target_lang,
        )
        return TopicGuidance(glossary_entries=fallback_glossary)

    topic_lines: list[str] = []
    sense_lines: list[str] = []
    glossary_lines: list[str] = []
    section = "none"

    for raw_line in raw.splitlines():
        line = _CODE_FENCE_RE.sub("", raw_line).strip()
        if not line:
            continue
        m_topic = _TOPIC_HEADER_RE.match(line)
        if m_topic:
            section = "topic"
            rest = m_topic.group(1).strip()
            if rest and rest.upper() != "NONE":
                topic_lines.append(rest)
            continue
        if _WORD_SENSES_HEADER_RE.match(line):
            section = "senses"
            continue
        if _GLOSSARY_HEADER_RE.match(line):
            section = "glossary"
            continue
        if line.upper() == "NONE":
            continue
        if section == "topic":
            if "=" in line:
                section = "senses"
                sense_lines.append(line)
            else:
                topic_lines.append(line)
        elif section == "senses":
            sense_lines.append(line)
        elif section == "glossary":
            glossary_lines.append(line)

    topic_premise = " ".join(topic_lines).strip()[:220]
    parsed_senses = parse_glossary_candidates("\n".join(sense_lines), max_entries=max_senses)
    parsed_senses = sanitize_extracted_glossary_entries(
        parsed_senses,
        sample_text=sample_text,
        title=title,
        target_lang=target_lang,
        allow_long_hint=True,
    )
    parsed_glossary = parse_glossary_candidates("\n".join(glossary_lines), max_entries=max_glossary)
    parsed_glossary = sanitize_extracted_glossary_entries(
        parsed_glossary,
        sample_text=sample_text,
        title=title,
        target_lang=target_lang,
        allow_long_hint=False,
    )
    return TopicGuidance(
        topic_premise=topic_premise,
        word_senses=parsed_senses,
        glossary_entries=parsed_glossary,
    )


def extract_topic_guidance_with_translator(
    translator: TranslatorInterface,
    *,
    sample_text: str,
    title: str = "",
    media_context: str = "",
    source_lang: str = "en",
    target_lang: str = "ko",
    existing_glossary: str = "",
    max_senses: int = 8,
    max_glossary: int = 12,
) -> tuple[TopicGuidance, str, list[str]]:
    """단일 LLM 호출로 주제 브리프·동적 다의어·정제된 용어집을 추출하고 기존 용어집과 병합합니다."""
    sys_prompt, user_prompt = build_topic_guidance_prompts(
        sample_text,
        title=title,
        media_context=media_context,
        source_lang=source_lang,
        target_lang=target_lang,
        max_senses=max_senses,
        max_glossary=max_glossary,
    )
    raw = translator.complete_chat(sys_prompt, user_prompt, max_tokens=450)
    guidance = parse_topic_guidance_output(
        raw,
        sample_text=sample_text,
        title=title,
        target_lang=target_lang,
        max_senses=max_senses,
        max_glossary=max_glossary,
    )
    merged_text, added = merge_glossary_text(existing_glossary, guidance.glossary_entries)
    return guidance, merged_text, added
