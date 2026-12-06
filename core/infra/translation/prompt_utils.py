"""자막 문맥 번역·용어집 주입·2단계 Reflection 검수용 공용 프롬프트 유틸리티."""

from __future__ import annotations

from difflib import SequenceMatcher
import hashlib
import json
import re
from typing import Any, Optional

from core.infra.financial_identifiers import normalize_retirement_plan_source
from core.infra.translation.terminology_ko import format_terminology_hints_block


_NUMBERED_LINE_RE = re.compile(r"^\s*(?:\*\*(\d+)[.):．、]\*\*|\[(\d+)\]|(\d+)[.):．、])\s*(.+)$")

_DEFAULT_LLM_LANGUAGE_NAMES: dict[str, str] = {
    "ja": "Japanese",
    "en": "English",
    "zh": "Chinese",
    "ko": "Korean",
    "auto": "the source language",
    "mixed": "the source language",
}


def resolve_llm_language_name(
    lang_code: Optional[str],
    language_map: Optional[dict[str, dict[str, str]]] = None,
    *,
    default: str = "Japanese",
) -> str:
    """ISO 언어 코드를 영문 LLM 프롬프트용 언어명(Japanese, Korean 등)으로 변환합니다."""
    code = (lang_code or "").strip().lower()
    if not code:
        return default
    if language_map:
        entry = language_map.get(code) or {}
        if entry.get("llm_name"):
            return entry["llm_name"]
    if code in _DEFAULT_LLM_LANGUAGE_NAMES:
        return _DEFAULT_LLM_LANGUAGE_NAMES[code]
    return lang_code or default


def normalize_glossary(glossary: Optional[str]) -> str:
    """사용자 용어집/인명 사전 텍스트를 프롬프트 및 해시용으로 정규화합니다."""
    if not glossary:
        return ""
    lines = [line.strip() for line in str(glossary).replace("\r\n", "\n").splitlines()]
    cleaned = [line for line in lines if line]
    return "\n".join(cleaned)


def glossary_digest(glossary: Optional[str]) -> str:
    """정규화된 용어집의 짧은 SHA-256 다이제스트를 반환합니다 (비어 있으면 빈 문자열)."""
    norm = normalize_glossary(glossary)
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]


_ASR_BROKEN_FRAGMENTS = (
    "tion",
    "sion",
    "ness",
    "zing",
    "ies",
    "ves",
    "zed",
    "dge",
    "ons",
    "ks",
    "ts",
    "ps",
    "ds",
    "gs",
    "bs",
    "vs",
    "es",
    "ch",
    "sh",
    "th",
    "ng",
    "nk",
    "ck",
)
_ASR_FUNC_LEFT_SKIP = frozenset(
    {
        "a", "an", "as", "at", "be", "by", "do", "go", "he", "if", "in", "is", "it",
        "me", "my", "no", "of", "on", "or", "so", "to", "up", "us", "we",
        "all", "and", "are", "but", "can", "for", "get", "had", "has", "her", "him",
        "his", "how", "new", "not", "now", "one", "our", "out", "see", "she", "the",
        "too", "two", "was", "way", "who", "why", "you",
    }
)
_ASR_SUBWORD_SPLIT_RE = re.compile(
    r"\b([A-Za-z]{2,})\s+(" + "|".join(_ASR_BROKEN_FRAGMENTS) + r")\b"
)


_ASR_STUTTER_WORD_RE = re.compile(
    r"\b(but|and|so|well|we|you|they|i|the)\s+\1\b",
    re.IGNORECASE,
)
_ASR_THREE_JS_RE = re.compile(r"\b(?:three|3)\s*[-.]?\s*js\b", re.IGNORECASE)
_ASR_THREE_D_RE = re.compile(
    r"\bthree[\s\-]+d(?=\s+(?:horse|horses|model|models|scene|render|rendering|game|games|"
    r"print|printing|printed|object|objects|mesh|animation|graphics?|engine|canvas|world|space|effect|video|image)\b|\s*[.,?!])",
    re.IGNORECASE,
)
_ASR_ANTIGRAVITY_IDE_RE = re.compile(
    r"\banti[\s\-]+gravity(?=\s+(?:ide|editor|coding|agents?|app|workspace|extension)\b)",
    re.IGNORECASE,
)
_ASR_SPLIT_NEON_RE = re.compile(
    r"(?:(?<=\bGoogle\s)|(?<=\bGemini\s)|(?<=\bcan\s)|(?<=\bwhat\s)|(?<=\bdoes\s))\bNe\s+on\b|\bNe\s+on(?=\s+(?:is|can|will|was|has|does|model|generates?|beats?|outscores?)\b)",
)
_ASR_JOINED_DOLLAR_RE = re.compile(r"\b([aA])\$(\d)")
_ASR_ATTACHED_UNIT_NUM_RE = re.compile(
    r"\b([Aa])(\d+(?:,\d+)*(?:\.\d+)?)(?=\s+(?:megapixels?|mp|hz|ghz|mhz|gb|tb|mb|mm|inch|inches|nm|fps|k|w)\b)"
)
_ASR_DOT_EXT_SPACING_RE = re.compile(
    r"\b(in|on|as|at|by|for|from|into|is|or|to|with)\.(py|ipynb|js|ts|jsx|tsx|json|ya?ml|css|html|rs|go)\b"
)
_ASR_KNOWN_SPLIT_NAMES_RE = re.compile(r"\bGu\s+ido\b")
_ASR_KNOWN_GLUED_PROPER_RE = re.compile(r"\bMontyPython\b")
_ASR_TESLA_COIL_MISRECOGNITION_RE = re.compile(r"\btesticle(\s+coils?)\b", re.IGNORECASE)
_ASR_ELECTRICAL_CONTEXT_RE = re.compile(
    r"\b(?:electric(?:al|ity)?|electronic|zapping|voltage|sparks?|discharge)\b", re.IGNORECASE
)
_ASR_KNOWN_SPLIT_WORDS_RE = re.compile(
    r"\b(?:(tri)\s+(pod)|(tele)\s+(photo)|(sil)\s+(ent)|(mag)\s+(ma)|(cos)\s+(mos)|"
    r"(dwar)\s+(f)|(lop)\s+(sided)|(complet)\s+(ely)|(une)\s+(ven)|"
    r"(stabil)\s+(ity|ization)|(consider)\s+(ation)|(redu)\s+(ced)|(para)\s+(chute))\b",
    re.IGNORECASE,
)
_ASR_SPLIT_SUPER_SCI_RE = re.compile(
    r"\b(super)\s+(critical(?=(?:\s+(?:state|magma|hydrogen|fluid|point|region|layer)\b|[.,?!]|$))|ionic(?=\s+ice\b))\b",
    re.IGNORECASE,
)
_ASR_COMMA_DIGIT_SPLIT_RE = re.compile(r"\b(\d{1,3},\d{2})\s+(\d)\b")
_ASR_SPOKEN_PLUS_DOLLAR_RE = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)\s+(\$\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)
_SPOKEN_SINGLE_DIGITS: dict[str, str] = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}
_ASR_MODEL_DECIMAL_VER_RE = re.compile(
    r"\b(Opus|Sonnet|Haiku|Claude|Fable|Gemini|GPT|Astra|Sol|Qwen|Llama|DeepSeek|Mistral|Grok|Neon|Carbon|Hydrogen|Argon|Mythos|v|version)\s+"
    r"(zero|one|two|three|four|five|six|seven|eight|nine)\s+point\s+(zero|oh|one|two|three|four|five|six|seven|eight|nine)\b",
    re.IGNORECASE,
)


def repair_asr_subword_splits(text: str, *, source_lang: str = "en") -> str:
    """ASR BPE/자모 분절과 구어체 기술 표기(three JS→Three.js, three D→3D, 말더듬 반복 등)를 복구합니다."""
    clean = str(text or "")
    lang_head = (source_lang or "").strip().lower().split("-", 1)[0]
    if not clean or (lang_head not in ("", "en", "auto")):
        return clean

    def _join_if_fragment(m: re.Match[str]) -> str:
        left = m.group(1)
        right = m.group(2)
        if left.lower() in _ASR_FUNC_LEFT_SKIP:
            return m.group(0)
        return f"{left}{right}"

    repaired = _ASR_SUBWORD_SPLIT_RE.sub(_join_if_fragment, clean)
    repaired = _ASR_STUTTER_WORD_RE.sub(lambda m: m.group(1), repaired)
    repaired = _ASR_THREE_JS_RE.sub("Three.js", repaired)
    repaired = _ASR_THREE_D_RE.sub("3D", repaired)
    repaired = _ASR_ANTIGRAVITY_IDE_RE.sub("Antigravity", repaired)
    repaired = _ASR_SPLIT_NEON_RE.sub("Neon", repaired)
    repaired = _ASR_JOINED_DOLLAR_RE.sub(lambda m: f"{m.group(1)} ${m.group(2)}", repaired)
    repaired = _ASR_ATTACHED_UNIT_NUM_RE.sub(lambda m: f"{m.group(1)} {m.group(2)}", repaired)
    repaired = _ASR_DOT_EXT_SPACING_RE.sub(lambda m: f"{m.group(1)} .{m.group(2)}", repaired)
    repaired = _ASR_KNOWN_SPLIT_NAMES_RE.sub("Guido", repaired)
    repaired = _ASR_KNOWN_GLUED_PROPER_RE.sub("Monty Python", repaired)
    if _ASR_ELECTRICAL_CONTEXT_RE.search(repaired):
        repaired = _ASR_TESLA_COIL_MISRECOGNITION_RE.sub(r"Tesla\1", repaired)
    repaired = _ASR_KNOWN_SPLIT_WORDS_RE.sub(
        lambda m: "".join(g for g in m.groups() if g is not None),
        repaired,
    )
    repaired = _ASR_SPLIT_SUPER_SCI_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}", repaired)
    repaired = _ASR_COMMA_DIGIT_SPLIT_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}", repaired)
    repaired = _ASR_SPOKEN_PLUS_DOLLAR_RE.sub(lambda m: m.group(1), repaired)
    repaired = _ASR_MODEL_DECIMAL_VER_RE.sub(
        lambda m: f"{m.group(1)} {_SPOKEN_SINGLE_DIGITS[m.group(2).lower()]}.{_SPOKEN_SINGLE_DIGITS[m.group(3).lower()]}",
        repaired,
    )
    return normalize_retirement_plan_source(repaired)


def parse_numbered_output(raw_text: str, expected_count: int) -> Optional[list[str]]:
    """`1. ...`, `2. ...` 형식의 번호 매긴 LLM 응답을 줄 수에 맞게 파싱합니다."""
    mapped: dict[int, str] = {}
    for row in (raw_text or "").splitlines():
        m = _NUMBERED_LINE_RE.match(row.strip())
        if not m:
            continue
        idx = int(m.group(1) or m.group(2) or m.group(3))
        val = sanitize_translated_subtitle_text(m.group(4))
        if 1 <= idx <= expected_count and val:
            mapped[idx] = val
    if len(mapped) != expected_count:
        return None
    return [mapped[i] for i in range(1, expected_count + 1)]


_STAGE_CUE_STRIP_RE = re.compile(r"\[[^\]]{1,32}\]")
_NON_SPOKEN_CHARS_RE = re.compile(r"[\s.,?!'\"“”‘’…·—–~:;()\[\]{}/\\|<>]+")


def count_spoken_chars(text: str, target_lang: str = "ko") -> int:
    """무대 지시어([음악])·공백·문장부호를 제외하고 실제 발화 음절/문자 수를 계산합니다."""
    without_cues = _STAGE_CUE_STRIP_RE.sub("", str(text or ""))
    cleaned = _NON_SPOKEN_CHARS_RE.sub("", without_cues)
    return len(cleaned)


def estimate_target_char_budget(duration_sec: Optional[float], target_lang: str = "ko") -> Optional[int]:
    """발화 슬롯 길이를 기준으로 자연스러운 더빙·자막 가독성 목표 글자 수 예산을 계산합니다."""
    if duration_sec is None or float(duration_sec) <= 0.25:
        return None
    dur = float(duration_sec)
    code = (target_lang or "ko").strip().lower()[:2]
    if code == "ko":
        return max(8, min(46, int(round(dur * 6.5))))
    if code in {"ja", "zh"}:
        return max(7, min(42, int(round(dur * 5.8))))
    return max(16, min(92, int(round(dur * 14.0))))


def estimate_spoken_char_budget(duration_sec: Optional[float], target_lang: str = "ko") -> Optional[int]:
    """TTS 급가속(1.5x+) 없이 1.0~1.15x 속도로 자연스럽게 낭독 가능한 발화 음절 수 예산을 계산합니다."""
    if duration_sec is None or float(duration_sec) <= 0.35:
        return None
    dur = float(duration_sec)
    code = (target_lang or "ko").strip().lower()[:2]
    if code == "ko":
        return max(7, min(38, int(round(dur * 5.4))))
    if code in {"ja", "zh"}:
        return max(6, min(34, int(round(dur * 4.8))))
    return max(12, min(76, int(round(dur * 11.5))))


def find_dubbing_overbudget_items(
    segments: list[Any],
    translated_texts: list[str],
    *,
    line_hints: Optional[list[dict[str, Any]]] = None,
    target_lang: str = "ko",
    tolerance_ratio: float = 1.25,
    min_excess_chars: int = 3,
    use_slot_gap: bool = False,
) -> list[dict[str, Any]]:
    """발화 슬롯 예산을 유의미하게 초과해 더빙 급가속을 유발할 수 있는 대사 목록을 추출합니다."""
    items: list[dict[str, Any]] = []
    for idx, (seg, tr_text) in enumerate(zip(segments, translated_texts)):
        clean_tr = str(tr_text or "").strip()
        if not clean_tr or _PURE_STAGE_ONLY_RE.match(clean_tr):
            continue
        start = float(getattr(seg, "start_sec", 0.0) or 0.0)
        end = float(getattr(seg, "end_sec", 0.0) or 0.0)
        dur = max(0.0, end - start)
        if dur < 0.50:
            continue
        eff_dur = dur
        if use_slot_gap and idx + 1 < len(segments):
            next_start = float(getattr(segments[idx + 1], "start_sec", 0.0) or 0.0)
            if next_start > end:
                # 다음 발화 전까지의 공백 여유가 있으면 최대 1.65배 슬롯까지 호흡 허용
                eff_dur = min(dur * 1.65, max(dur, next_start - start - 0.05))
        budget = estimate_spoken_char_budget(eff_dur, target_lang)
        if not budget:
            continue
        spoken_len = count_spoken_chars(clean_tr, target_lang)
        threshold = max(budget + int(min_excess_chars), int(round(budget * float(tolerance_ratio))))
        if spoken_len <= threshold:
            continue
        hint = (line_hints[idx] if line_hints and idx < len(line_hints) else None) or {}
        src_text = str(getattr(seg, "text", getattr(seg, "source_text", "")) or "").strip()
        if not src_text:
            continue
        items.append(
            {
                "index": idx,
                "src": src_text,
                "draft": clean_tr,
                "sec": round(eff_dur, 2),
                "spoken_len": spoken_len,
                "budget": budget,
                "speaker": str(hint.get("speaker") or getattr(seg, "speaker", "") or "").strip(),
                "register": str(hint.get("register") or "").strip().lower(),
            }
        )
    return items


def build_asr_line_hints(
    segments: list[Any],
    target_lang: str = "ko",
    *,
    speaker_registers: Optional[dict[str, str]] = None,
    concise_dubbing: bool = False,
) -> list[dict[str, Any]]:
    """AsrSegment 목록에서 번역기 전달용 슬롯 길이·글자 수 예산·화자·어조 힌트를 추출합니다."""
    hints: list[dict[str, Any]] = []
    reg_map = speaker_registers or {}
    total = len(segments)
    for idx, seg in enumerate(segments):
        start = float(getattr(seg, "start_sec", 0.0) or 0.0)
        end = float(getattr(seg, "end_sec", 0.0) or 0.0)
        dur = round(max(0.0, end - start), 2) if end > start else 0.0
        spk = str(getattr(seg, "speaker", "") or "").strip()
        gender = str(getattr(seg, "speaker_gender", "") or "").strip().lower()
        spk_label = ""
        if spk:
            g_tag = "F" if gender == "female" else ("M" if gender == "male" else "")
            spk_label = f"{spk}({g_tag})" if g_tag else spk
        reg_key = spk if spk else "_default"
        reg = reg_map.get(reg_key) or reg_map.get("_default") or ""
        budget = estimate_target_char_budget(dur, target_lang) if dur > 0.25 else None
        item: dict[str, Any] = {"sec": dur, "max_chars": budget, "speaker": spk_label, "register": reg}
        if concise_dubbing:
            item["concise"] = True
            eff_dub_dur = dur
            if idx + 1 < total and end > 0.0:
                next_start = float(getattr(segments[idx + 1], "start_sec", 0.0) or 0.0)
                if next_start > end:
                    eff_dub_dur = dur + min(0.65, max(0.0, (next_start - end) * 0.65 - 0.05))
            spoken_budget = estimate_spoken_char_budget(eff_dub_dur, target_lang) if eff_dub_dur > 0.35 else None
            if spoken_budget:
                item["spoken_budget"] = spoken_budget
        hints.append(item)
    return hints


def _is_korean_target(target_name_or_code: Optional[str]) -> bool:
    clean = str(target_name_or_code or "ko").strip().lower()
    return clean in ("ko", "kor", "korean", "한국어") or clean.startswith("ko-")


def format_cue_hints_block(
    line_hints: Optional[list[dict[str, Any]]],
    expected_count: int,
    *,
    header: Optional[str] = None,
    target_lang: str = "Korean",
) -> str:
    """각 줄의 발화 길이·목표 글자 수·화자·어조 정보를 보조 힌트 블록으로 포맷합니다."""
    if not line_hints or len(line_hints) != expected_count:
        return ""
    is_concise = _hinted_concise_mode(line_hints)
    is_ko = _is_korean_target(target_lang)
    tgt_label = "Korean" if is_ko else str(target_lang or "target language").strip()
    resolved_header = header or (
        f"[Cue Timing & Speaker Hints (Dubbing Concise Mode) - keep {tgt_label} spoken phrasing crisp within `<= N chars` / spoken syllable budget so AI dubbing fits naturally without rushing; keep core meaning, NEVER copy tags]"
        if is_concise
        else "[Cue Timing & Speaker Hints - pacing guide only; NEVER cut source meaning/nuance to shrink chars, and NEVER copy tags into output]"
    )
    rows: list[str] = []
    has_speaker = any(str((h or {}).get("speaker") or "").strip() for h in line_hints)
    for idx, h in enumerate(line_hints, start=1):
        if not isinstance(h, dict):
            continue
        parts: list[str] = []
        sec = float(h.get("sec") or 0.0)
        max_chars = h.get("max_chars")
        spoken_budget = h.get("spoken_budget")
        if max_chars:
            spoken_note = (
                f" / target <= {int(spoken_budget)} Korean syllables"
                if (is_ko and spoken_budget)
                else (f" / ~{int(spoken_budget)} spoken" if spoken_budget else "")
            )
            parts.append(f"<= {int(max_chars)} chars{spoken_note}" + (f" ({sec:.1f}s)" if sec > 0 else ""))
        elif sec > 0:
            parts.append(f"{sec:.1f}s")
        spk = str(h.get("speaker") or "").strip()
        if spk and has_speaker:
            parts.append(f"Speaker {spk}")
        reg = str(h.get("register") or "").strip().lower()
        is_ja = str(target_lang or "").strip().lower() in ("ja", "jp", "jpn", "japanese", "일본어")
        if is_ko:
            if reg == "polite":
                parts.append("Register: polite (~해요/~예요체 필수 유지)")
            elif reg == "casual":
                parts.append(
                    "Register: casual (반말 ~어/~야/~지 유지, '나/내·응/아니·보여줄게' 사용, '저/제가/~시-/~요/네(yes)/아니요·보여드릴게'·'당신' 금지)"
                )
        elif is_ja and reg in ("polite", "casual"):
            parts.append(
                "Register: polite (です/ます調を維持)"
                if reg == "polite"
                else "Register: casual (普通体・タメ口を維持)"
            )
        elif reg in ("polite", "casual"):
            parts.append(f"Tone: {reg}")
        if parts:
            rows.append(f"#{idx}: " + ", ".join(parts))
    if not rows:
        return ""
    return f"{resolved_header}\n" + "\n".join(rows) + "\n\n"


def _hinted_register_mode(line_hints: Optional[list[dict[str, Any]]]) -> str:
    regs = {
        str((h or {}).get("register") or "").strip().lower()
        for h in (line_hints or [])
        if isinstance(h, dict) and str((h or {}).get("register") or "").strip()
    }
    if regs == {"polite"}:
        return "polite"
    if regs == {"casual"}:
        return "casual"
    return "auto"


def _hinted_concise_mode(line_hints: Optional[list[dict[str, Any]]]) -> bool:
    return any(isinstance(h, dict) and bool(h.get("concise")) for h in (line_hints or []))


_CASUAL_ADDRESS_GUIDANCE = (
    "Translate 'yes/yeah/yep' as '응/그래/맞아' (NEVER polite '네/예'), 'no' as '아니' (NEVER '아니요'), 'bye' as '잘 가/안녕' (NEVER '안녕히 가'), and 'sorry' as '미안해/미안한데' (NEVER '죄송해'). "
    "NEVER append '-요' to trailing/incomplete clauses (NEVER '~건요…/~걸요/~도록요/~도요') or after numbers/English names (use '~야/이야', NEVER '5예요/JPEG예요'). "
    "Omit generic 'you/your' naturally when context is clear (avoid repetitive '네 <명사>'); only use '네가/네/너/너한테' when directly addressing one listener, and '다들/너희' for an explicit group. "
    "Say '보다시피/알다시피/봤듯이' in casual speech. "
)


def _language_pair_style_rule(
    src_name: str,
    tgt_name: str,
    *,
    register_mode: str = "auto",
    concise_dubbing: bool = False,
) -> str:
    """원본/목표 언어 쌍 특성에 맞춘 고정 시스템 규칙 보조 문구 (Prefix Cache 안전)."""
    src_l = src_name.strip().lower()
    tgt_l = tgt_name.strip().lower()
    is_ko_tgt = _is_korean_target(tgt_name)
    dub_clause = (
        " [Dubbing Conciseness ON]: Trim redundant spoken fillers/hedges ('sort of', 'kind of', 'you know', 'I have found', 'what I thought I'd do is') "
        f"and phrase briskly within [Cue Timing & Speaker Hints] `<= N chars` so {tgt_name} voice dubbing fits the original speech window cleanly without rushing, while keeping core meaning intact."
        if concise_dubbing
        else ""
    )
    if src_l == "english" and is_ko_tgt:
        reg_clause = (
            "use natural polite speech (~해요/~예요체) consistently for EVERY sentence — NEVER use 반말 (~어/~야/~지/~네) or stiff ~습니다, and keep pure exclamations/interjections natural without forcing -요 (e.g., '와!/와우!/오!/아!', NEVER awkward '와요!'); "
            if register_mode == "polite"
            else (
                "use natural casual speech (반말 ~어/~야/~지/~네) in every sentence. "
                "Greet people with '안녕!' or '다들 안녕!', use '나/내가/나랑/내/우리' (avoid '저/제가/제'), and use '보여줄게/안내해 줄게/와줘서/해줘서'. "
                "Omit listener honorific '-시-' ('볼 수 있을 거야', '마음에 든다면'); use casual endings and standard '-ㄹ 거야' spacing. "
                + _CASUAL_ADDRESS_GUIDANCE
            )
            if register_mode == "casual"
            else "choose ONE consistent speech register matching the video's tone and [Previous Context] (use natural polite ~해요/~예요 for tutorials, lectures, reviews, and calm narration, OR natural casual 반말 ~어/~야/~지 with plain '나/내·네가/네·보여줄게' and no '-시-' for fast vlogs, chatter, and peer dialogue) — NEVER alternate between polite (~요/~죠/~습니다) and casual (~어/~야) for the same speaker; "
        )
        pacing_rule = (
            dub_clause
            if concise_dubbing
            else " Treat [Cue Timing & Speaker Hints] char budgets only as soft pacing guidance against clunky wordiness — NEVER omit source details to shorten a line."
        )
        return (
            " Translate English idioms, phrasal verbs, fillers, and spoken nuances into vivid, expressive spoken Korean (구어체), "
            f"{reg_clause}"
            "preserve EVERY nuance, modifier, imagery, and clause detail faithfully — NEVER flatten colorful lines into generic short remarks like '정말 좋아요/멋져요', "
            "For a dependent cue such as 'before they see it', use an open Korean phrase ('보기도 전에') without adding a main verb, action or negation from another cue. "
            "avoid stiff literal pronouns ('당신', '그것', '그들은') or translationese ('~하는 것입니다', '~되어지다'), "
            "translate common English technical/ordinary nouns (e.g., subtitle->자막, pipeline->파이프라인, contraction->축약형) naturally into Korean while preserving idiomatic photo/tech loanwords (e.g., 10-stop filter->10스탑 필터, blue hour->블루아워, leaf shutter->리프 셔터 [NEVER literal '잎 셔터'], open gate->오픈 게이트 [NEVER '열린 문'], burst shooting->연사 촬영 [NEVER '사격']; keep standard acronyms like GPU/AI/API/UI or proper names), "
            "and keep bracketed sound cues wrapped in square brackets (e.g., [음악], [박수]) so TTS skips them."
            f"{pacing_rule}"
        )
    if src_l == "japanese" and tgt_l == "korean":
        return (
            " Translate spoken Japanese dialogue into lively, idiomatic Korean (구어체) matching speaker relationships and casual/polite nuances "
            "(prefer natural casual 반말 ~어/~야 when the Japanese original is plain/monologue, and ~해요/~예요 when the original uses です/ます or polite speech); "
            "preserve every nuance and emotion faithfully and connect incomplete trailing clauses (~けど, ~から, ~って) smoothly across adjacent lines without dropping details."
            f"{dub_clause}"
        )
    if is_ko_tgt:
        reg_clause = (
            "use natural polite speech (~해요/~예요체) consistently for EVERY sentence — NEVER use 반말 (~어/~야/~지/~네) or stiff ~습니다; "
            if register_mode == "polite"
            else (
                "use natural casual speech (반말 ~어/~야/~지/~네) in every sentence; "
                if register_mode == "casual"
                else "choose ONE consistent Korean speech register matching the speaker's formality, polite source markers (e.g. vous/usted/您/Sie -> ~해요/~예요), and [Previous Context] — NEVER switch between 반말 and 존댓말 mid-speaker; "
            )
        )
        return (
            f" Translate spoken {src_name} dialogue into vivid, natural spoken Korean (구어체): "
            f"{reg_clause}"
            "preserve every nuance, modifier, and term faithfully without literal translationese."
            f"{dub_clause}"
        )
    if not _is_korean_target(tgt_name):
        ja_rule = (
            " Keep the speaker's Japanese speech level (polite です/ます vs casual plain form) and first-person pronoun (e.g. 私 or 僕 — NEVER switch between 私 and 僕 for the same speaker) strictly locked across the batch and consistent with [Previous Context]."
            if tgt_l == "japanese"
            else ""
        )
        if src_l == "korean":
            return (
                f" Translate spoken Korean dialogue into crisp, natural, idiomatic spoken {tgt_name}: "
                "smoothly restore implied subjects/pronouns omitted in Korean speech from [Previous Context], "
                "translate Korean idioms, endings, and discourse markers naturally without stiff literalism, "
                f"and keep bracketed sound cues wrapped in square brackets (e.g., [Music], [Applause]).{ja_rule}"
                f"{dub_clause}"
            )
        return (
            f" Prefer vivid, natural spoken {tgt_name} dialogue phrasing over stiff literal prose, without sacrificing original nuance.{ja_rule}"
            f"{dub_clause}"
        )
    return (
        " Prefer natural spoken dialogue phrasing (defaulting to natural casual speech unless polite context is signaled) over stiff literal prose, without sacrificing original nuance."
        f"{dub_clause}"
    )


def build_numbered_translation_messages(
    lines: list[str],
    *,
    src_name: str,
    tgt_name: str,
    context_before: Optional[list[str]] = None,
    context_after: Optional[list[str]] = None,
    glossary: Optional[str] = None,
    topic_context: Optional[str] = None,
    line_hints: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, str]]:
    """1단계(초벌) 번호 매긴 문맥·주제·구어체 번역 메시지를 생성합니다."""
    norm_glossary = normalize_glossary(glossary)
    glossary_rule = (
        "\n7. Strictly follow [Glossary / Proper Nouns] for names, terms, and honorifics."
        if norm_glossary
        else ""
    )
    pair_rule = _language_pair_style_rule(
        src_name,
        tgt_name,
        register_mode=_hinted_register_mode(line_hints),
        concise_dubbing=_hinted_concise_mode(line_hints),
    )
    is_ko_tgt = _is_korean_target(tgt_name)
    register_rule = (
        "preserving strictly consistent speaker speech register (polite 존댓말 vs casual 반말 — NEVER alternate randomly mid-monologue or mid-batch; match any `Register:` hint and Korean endings in [Previous Context])."
        if is_ko_tgt
        else f"preserving consistent conversational tone, point of view, and tense with [Previous Context]."
    )
    script_example = (
        "except widely accepted acronyms (e.g., GPU, AI, CPU) or brand names.\n"
        if is_ko_tgt
        else "leaving NO untranslated source-script characters (e.g. Hangul/kana/hanzi unless target script uses them) except brand names/acronyms.\n"
    )
    unit_rule = (
        "4. Preserve exact numbers, quantities, and time units accurately (e.g., 何分 -> 몇 분, 20分 -> 20분/이십 분).\n"
        if is_ko_tgt
        else f"4. Preserve exact numbers, quantities, dates, and units accurately in {tgt_name}.\n"
    )
    boundary_clause_example = (
        "if line `k` ends mid-clause or before a noun in `k+1`, keep its Korean ending naturally open like `~하는 / ~적인 / ~인데`"
        if is_ko_tgt
        else f"if line `k` ends mid-clause before `k+1`, keep it naturally open in {tgt_name} without adding an artificial period or pulling words from `k+1`"
    )
    system_rules = (
        f"You are an expert {src_name}-to-{tgt_name} video subtitle translator specializing in spoken dialogue.\n"
        "Rules:\n"
        f"1. Translate every line faithfully into brisk, natural spoken {tgt_name} subtitles"
        f"{' (구어체)' if is_ko_tgt else ''}, "
        f"{register_rule}"
        f"{pair_rule}\n"
        f"2. Keep foreign place/ward names and personal names phonetically in {tgt_name}; "
        f"NEVER replace them with {tgt_name}-native cities or districts.\n"
        f"3. Translate interjections, slang, and idioms naturally into pure {tgt_name}; "
        "NEVER leave source-language words/scripts (kana/kanji, Chinese Hanzi, Hangul if non-Korean target, or untranslated foreign common nouns) "
        f"{script_example}"
        f"{unit_rule}"
        f"5. Output ONLY numbered lines matching the input count (`1. ...`, `2. ...`, ...) with plain subtitle text."
        f"\n6. Preserve strict 1:1 cue boundaries: translate ONLY the words inside line `k` without shifting, skipping, merging, or duplicating phrases, nouns, numbers, or clauses from `k+1`, `k-1`, or `[Next Context (Read-Only Lookahead)]` ({boundary_clause_example}); "
        "use [Previous Context] and [Next Context (Read-Only Lookahead)] only as read-only reference, never translate them."
        f"{glossary_rule}"
    )
    ctx_txt = format_readonly_context_block(context_before)
    next_txt = format_lookahead_context_block(context_after)
    topic_block = str(topic_context or "")
    glossary_block = f"[Glossary / Proper Nouns]\n{norm_glossary}\n\n" if norm_glossary else ""
    term_block = format_terminology_hints_block(lines, source_lang=src_name, target_lang=tgt_name, existing_glossary=norm_glossary)
    hints_block = format_cue_hints_block(line_hints, len(lines), target_lang=tgt_name)
    numbered = "\n".join(f"{i + 1}. {line.strip()}" for i, line in enumerate(lines))
    user_content = (
        f"{system_rules}\n\n"
        f"{topic_block}"
        f"{glossary_block}"
        f"[Previous Context]\n{ctx_txt}\n\n"
        f"{term_block}"
        f"{hints_block}"
        f"[Lines to translate ({len(lines)})]\n{numbered}\n\n"
        f"{next_txt}"
        f"Output ONLY lines 1..{len(lines)} in natural spoken {tgt_name}:"
    )
    return [{"role": "user", "content": user_content}]


def build_numbered_reflection_messages(
    source_lines: list[str],
    draft_lines: list[str],
    *,
    src_name: str,
    tgt_name: str,
    context_before: Optional[list[str]] = None,
    context_after: Optional[list[str]] = None,
    glossary: Optional[str] = None,
    topic_context: Optional[str] = None,
    line_hints: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, str]]:
    """VideoLingo 방식 2단계 Reflection 구어체·주제·용어·길이 검수 메시지를 생성합니다."""
    norm_glossary = normalize_glossary(glossary)
    topic_block = str(topic_context or "")
    glossary_block = f"[Glossary / Proper Nouns]\n{norm_glossary}\n\n" if norm_glossary else ""
    ctx_txt = format_readonly_context_block(context_before)
    next_txt = format_lookahead_context_block(context_after)
    term_block = format_terminology_hints_block(source_lines, source_lang=src_name, target_lang=tgt_name, existing_glossary=norm_glossary)
    hints_block = format_cue_hints_block(line_hints, len(source_lines), target_lang=tgt_name)
    pairs = "\n".join(
        f"{i + 1}. SRC: {src.strip()} | DRAFT: {dft.strip()}"
        for i, (src, dft) in enumerate(zip(source_lines, draft_lines))
    )
    is_ko_tgt = _is_korean_target(tgt_name)
    tone_rule = (
        "2. Unify speaker tone strictly (default to natural casual 반말 ~어/~야/~지/~네 unless `Register: polite` or polite context clearly applies) matching Speaker hints, [Previous Context], and neighboring lines.\n"
        if is_ko_tgt
        else f"2. Keep speaker tone, tense, and point of view consistent with Speaker hints, [Previous Context], and neighboring lines in natural {tgt_name}.\n"
    )
    rules = (
        f"You are a senior {src_name}-to-{tgt_name} subtitle editor performing a Reflection review pass for fidelity and naturalness.\n"
        "Compare each SRC and DRAFT pair and output a faithful, vivid, conversational subtitle translation.\n"
        "Rules:\n"
        f"1. Audit DRAFT against SRC for dropped nuances, missing modifiers/clauses, weakened imagery, or domain-inappropriate word choices (align with [Video Topic & Domain Guide] if provided), and RESTORE full original meaning into natural spoken {tgt_name}{' (구어체)' if is_ko_tgt else ''}. "
        "NEVER cut source details or over-summarize to chase a smaller char count.\n"
        f"{tone_rule}"
        f"3. Enforce [Glossary / Proper Nouns] strictly if provided; eliminate ALL stray untranslated source characters so only natural {tgt_name} remains.\n"
        f"4. Output ONLY numbered lines `1. ...`..`{len(source_lines)}. ...` matching the exact input count with plain text (no angle brackets)."
        "\n5. CRITICAL: Judge each line strictly from its own SRC — NEVER borrow numbers, facts, phrases, or clauses from neighboring lines (`id=k+1`, `id=k-1`, or `[Next Context (Read-Only Lookahead)]`), "
        "and if DRAFT pulled meaning from a neighbor or duplicated an adjacent line, rewrite it cleanly from its own SRC only without merging or splitting."
    )
    user_content = (
        f"{rules}\n\n"
        f"{topic_block}"
        f"{glossary_block}"
        f"[Previous Context]\n{ctx_txt}\n\n"
        f"{term_block}"
        f"{hints_block}"
        f"[Pairs to review ({len(source_lines)})]\n{pairs}\n\n"
        f"{next_txt}"
        f"Output ONLY refined lines 1..{len(source_lines)} in natural spoken {tgt_name}:"
    )
    return [{"role": "user", "content": user_content}]


_JSON_OBJ_RE = re.compile(r"\{[\s\S]*\}")


def is_translategemma_model(model_name: Optional[str]) -> bool:
    """모델 식별자가 Google TranslateGemma 계열인지 판별합니다."""
    norm = (model_name or "").strip().lower().replace("-", "").replace("_", "")
    return "translategemma" in norm


def is_lightweight_translation_model(model_name: Optional[str]) -> bool:
    """E2B/1B~4B 등 초경량 로컬 번역 모델인지 판별합니다."""
    low = (model_name or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in ("e2b", "-2b", "-1b", "-3b", "-4b", "4-sub-e2b", "sub-e2b"))


def is_translation_specialized_model(model_name: Optional[str]) -> bool:
    """번역 SFT/DPO 특화 모델(TranslateGemma·Index-Translate·초경량 E2B)인지 판별합니다."""
    norm = (model_name or "").strip().lower().replace("_", "-")
    if not norm:
        return False
    if (
        is_translategemma_model(norm)
        or "index-translate" in norm
        or "indextranslate" in norm.replace("-", "")
    ):
        return True
    # Qwen3-4B-Instruct / Gemma-3-4B-IT 등 범용 Instruct 모델은 4B 크기여도 번역 전용으로 오분류하지 않음
    if "instruct" in norm or "-it-" in norm or norm.endswith("-it"):
        return False
    return is_lightweight_translation_model(norm)


def build_summary_json_schema(min_sections: int = 1, max_sections: int = 28) -> dict[str, Any]:
    """요약 타임라인 JSON 출력 구조를 GBNF 문법 수준으로 강제하는 스키마를 생성합니다."""
    lo = max(1, int(min_sections))
    hi = max(lo, min(28, int(max_sections)))
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "video_timeline_summary",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "minLength": 2},
                    "category": {"type": "string", "minLength": 1},
                    "overview": {"type": "string", "minLength": 6},
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "minItems": 2,
                        "maxItems": 6,
                    },
                    "takeaways": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 4},
                        "minItems": 1,
                        "maxItems": 2,
                    },
                    "timeline": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "start_time": {"type": "string", "minLength": 3},
                                "title": {"type": "string", "minLength": 2},
                                "summary": {"type": "string", "minLength": 4},
                                "key_points": {
                                    "type": "array",
                                    "items": {"type": "string", "minLength": 2},
                                    "maxItems": 1,
                                },
                            },
                            "required": ["start_time", "title", "summary", "key_points"],
                            "additionalProperties": False,
                        },
                        "minItems": lo,
                        "maxItems": hi,
                    },
                },
                "required": ["title", "category", "overview", "keywords", "takeaways", "timeline"],
                "additionalProperties": False,
            },
        },
    }


def build_summary_map_json_schema(max_topics: int = 4) -> dict[str, Any]:
    """장편 대본 Map 단계(청크별 소주제·핵심 근거 추출) JSON 출력 스키마를 생성합니다."""
    hi = max(2, int(max_topics))
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "video_chunk_topic_notes",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "chunk_gist": {"type": "string", "minLength": 4},
                    "topics": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "start_time": {"type": "string", "minLength": 3},
                                "title": {"type": "string", "minLength": 2},
                                "detail": {"type": "string", "minLength": 4},
                                "facts": {
                                    "type": "array",
                                    "items": {"type": "string", "minLength": 2},
                                    "maxItems": 1,
                                },
                            },
                            "required": ["start_time", "title", "detail", "facts"],
                            "additionalProperties": False,
                        },
                        "minItems": 1,
                        "maxItems": hi,
                    },
                },
                "required": ["chunk_gist", "topics"],
                "additionalProperties": False,
            },
        },
    }


_KO_NO_FOREIGN_CJK_PATTERN = "^[^\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff65-\uff9f]+$"


def build_subtitle_json_schema(
    expected_count: int,
    *,
    target_lang: Optional[str] = None,
    exclude_foreign_cjk: bool = True,
) -> dict[str, Any]:
    """llama-server GBNF/JSON Schema 문법 강제용 ID-매핑 응답 스키마를 생성합니다."""
    n = max(1, int(expected_count))
    text_schema: dict[str, Any] = {"type": "string", "minLength": 1}
    if exclude_foreign_cjk and _is_korean_target(target_lang or ""):
        # 한국어 자막 출력에서 한자(간체/번체)·일본어 가나 토큰 생성을 GBNF 레벨에서 원천 차단
        text_schema["pattern"] = _KO_NO_FOREIGN_CJK_PATTERN
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "subtitle_translations",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "translations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "integer", "minimum": 1, "maximum": n},
                                "text": text_schema,
                            },
                            "required": ["id", "text"],
                            "additionalProperties": False,
                        },
                        "minItems": n,
                        "maxItems": n,
                    }
                },
                "required": ["translations"],
                "additionalProperties": False,
            },
        },
    }


_ALT_NOTE_TAIL_RE = re.compile(r"\s*\(\s*(?:or|또는|혹은|alternatively|즉|참고)\b[^)]{1,80}\)\s*$", re.IGNORECASE)
_TRAILING_MULTI_PUNCT_RE = re.compile(r"([?!])\s*\.+$")
_JSON_LEAK_CLUSTER_RE = re.compile(r"\(\s*\}\s*\)\s*,?\s*\{?|\}\s*,?\s*\{|\{\s*\}")
_ARROW_MARKER_RE = re.compile(r"(?:>{2,}|<{2,}|[▶▷]+)")
_DECORATIVE_DASH_RE = re.compile(r"(?:ㅡ{2,}|─{2,}|—{2,}|--+|={2,})")
_NOISE_GLYPH_RE = re.compile(r"[♪♫★☆※]+")
_PURE_STAGE_ONLY_RE = re.compile(r"^\[[^\]]{1,24}\]$")


_FUTURE_KKOYA_RE = re.compile(r"([가-힣])꺼(야|예요|에요|지|거든|잖아|고|서|다|니|네|요|면)")


def normalize_korean_future_spelling(text: str) -> str:
    """로컬 LLM이 관형사형 '-ㄹ 것'을 '-ㄹ꺼야/-을꺼야'로 잘못 붙여 쓴 비문을 표준 '-ㄹ 거야/-을 거야'로 교정합니다."""
    if not text or "꺼" not in text:
        return text

    def _repl(match: re.Match[str]) -> str:
        stem_ch = match.group(1)
        code = ord(stem_ch) - 0xAC00
        # 받침이 'ㄹ'(종성 인덱스 8)인 한글 음절 뒤의 '꺼야/꺼예요...'만 치환 ('내 꺼야' 등은 보존)
        if 0 <= code <= 11171 and (code % 28) == 8:
            suffix = match.group(2)
            if suffix == "에요":
                suffix = "예요"
            return f"{stem_ch} 거{suffix}"
        return match.group(0)

    return _FUTURE_KKOYA_RE.sub(_repl, text)


def normalize_korean_direction_particle(text: str) -> str:
    # ㄹ 받침 뒤의 방향·도구 조사: 한 달으로 → 한 달로, 서울으로부터 → 서울로부터
    if "으로" not in text:
        return text
    def correct(match: re.Match[str]) -> str:
        syllable = match[1]
        return syllable + "로" if (ord(syllable) - 0xAC00) % 28 == 8 else match[0]
    return re.sub(r"([가-힣])으로(?=(?:부터|까지|써|서)?(?:는|도|만)?(?:[^가-힣]|$))", correct, text)


def sanitize_translated_subtitle_text(text: str) -> str:
    """번역 자막에 섞여 든 JSON 파편(`(}), {`, `)), `), 화살표(`>>`), 장식선(`ㅡㅡ`), 깨진 문자(\ufffd) 등을 제거합니다."""
    cleaned = str(text or "").replace("\ufffd", "").strip()
    if not cleaned:
        return ""
    if _PURE_STAGE_ONLY_RE.match(cleaned):
        return cleaned

    if len(cleaned) >= 2 and cleaned.startswith("<") and cleaned.endswith(">") and "<" not in cleaned[1:-1]:
        cleaned = cleaned[1:-1].strip()
    # Reflection/LLM이 대안 번역('(or ...)')을 남기는 경우 정제
    stripped_note = _ALT_NOTE_TAIL_RE.sub("", cleaned).strip()
    if stripped_note:
        cleaned = stripped_note

    # JSON Schema / 구분자 파편 제거 (예: ")), ...", "... (}), {", "... }, {")
    cleaned = _JSON_LEAK_CLUSTER_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("{", " ").replace("}", " ")
    # 짝 없는 선두 닫힘 괄호/쉼표 제거: ")), 전혀..." -> "전혀..."
    cleaned = re.sub(r"^\s*(?:[)\]]+\s*,?\s*)+", "", cleaned)
    # 짝 없는 후미 괄호 파편 제거 (정상 "(괄호)"는 보존)
    cleaned = re.sub(r"(?:\s*,?\s*\(\s*\)\s*|\s*[,;]*\s*[\(\[]+\s*)$", "", cleaned)
    if cleaned.count(")") > cleaned.count("("):
        while cleaned.count(")") > cleaned.count("(") and re.search(r"[)\s,]+$", cleaned):
            nxt = re.sub(r"[\s,]*\)[\s,]*$", "", cleaned)
            if nxt == cleaned:
                break
            cleaned = nxt

    # 화자 전환 화살표(>> / <<), 장식 대시(ㅡㅡ / --), 음표 기호 제거
    cleaned = _ARROW_MARKER_RE.sub(" ", cleaned)
    cleaned = _DECORATIVE_DASH_RE.sub(" ", cleaned)
    cleaned = _NOISE_GLYPH_RE.sub(" ", cleaned)
    # 단독 자음/모음 'ㅡ' 고립 토큰 제거
    cleaned = re.sub(r"(?:^|\s)ㅡ+(?=\s|$|[.,?!])", " ", cleaned)

    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"\s+([.,?!])", r"\1", cleaned)
    cleaned = _TRAILING_MULTI_PUNCT_RE.sub(r"\1", cleaned)
    cleaned = re.sub(r"([?!])[,]+", r"\1", cleaned)
    cleaned = re.sub(r"\.{2}(?!\.)", ".", cleaned)
    cleaned = normalize_korean_direction_particle(normalize_korean_future_spelling(cleaned))
    return cleaned.strip()


class TranslationResponseError(RuntimeError):
    """A translation request completed without a usable subtitle response."""


def clean_translation_response(value: Any) -> str:
    """Reject missing/non-text responses before subtitle sanitization."""
    if not isinstance(value, str):
        return ""
    return sanitize_translated_subtitle_text(value)


def _strip_outer_angle_brackets(text: str) -> str:
    return sanitize_translated_subtitle_text(text)


def parse_json_translation_output(raw_text: str, expected_count: int) -> Optional[list[str]]:
    """JSON Schema 응답(`{"translations": [{"id": 1, "text": "..."}, ...]}` 또는 레거시 배열)을 검증해 N개 번역문을 반환합니다."""
    if not raw_text or expected_count <= 0:
        return None
    match = _JSON_OBJ_RE.search(raw_text)
    candidate = match.group(0) if match is not None else raw_text.strip()
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    items = parsed.get("translations")
    if not isinstance(items, list) or len(items) != expected_count:
        return None

    # ID-매핑 객체 형식 우선 검증: LLM의 1칸 시프트/줄 합침을 원천 차단합니다.
    if all(isinstance(item, dict) for item in items):
        by_id: dict[int, str] = {}
        for item in items:
            raw_id = item.get("id")
            if not isinstance(raw_id, int) or isinstance(raw_id, bool):
                return None
            if raw_id < 1 or raw_id > expected_count or raw_id in by_id:
                return None
            cleaned = clean_translation_response(item.get("text"))
            if not cleaned:
                return None
            by_id[raw_id] = cleaned
        if len(by_id) != expected_count:
            return None
        return [by_id[i] for i in range(1, expected_count + 1)]

    # 레거시 문자열 배열 호환 경로
    if all(isinstance(item, str) for item in items):
        results = [_strip_outer_angle_brackets(item) for item in items]
        if any(not item for item in results):
            return None
        return results

    return None


_CONTEXT_PREFIX_STRIP_RE = re.compile(
    r"^\s*(?:-\s*)?(?:\[(?:ALREADY TRANSLATED|PREVIOUS LINE)\s*-\s*DO NOT TRANSLATE\]\s*)?(?:\[[^\]]{1,24}\]\s*)?",
    re.IGNORECASE,
)
_COMPARE_NORM_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_EN_WORD_FOR_SIM_RE = re.compile(r"\b[a-z]{3,}(?:['’][a-z]+)?\b")
_EN_STOPWORDS_FOR_SIM: frozenset[str] = frozenset(
    {
        "the", "and", "for", "that", "this", "with", "are", "was", "were", "have", "has", "had",
        "not", "but", "you", "your", "just", "very", "more", "most", "like", "can", "will",
        "would", "could", "should", "from", "into", "about", "here", "there", "what", "when",
        "where", "which", "they", "them", "then", "than", "been", "being", "some", "only",
        "also", "even", "much", "many", "make", "get", "got", "all", "one", "two", "way",
        "out", "use", "try", "trying", "find", "look", "thing", "things", "kind", "sort",
        "really", "actually", "little", "going",
    }
)
_KO_STOPWORDS_FOR_OVERLAP: frozenset[str] = frozenset(
    {
        "내가", "나는", "제가", "저는", "우리는", "우리가", "그거", "이거", "그냥", "그래서",
        "그런데", "그리고", "하지만", "정말", "진짜", "약간", "조금", "있는", "하는", "되는",
        "같은", "거야", "있어", "해요", "예요", "있어요", "할게", "같아",
        "우리", "저거", "이런", "그런", "저런", "수도", "있거든", "있다는", "될", "때문",
        "어떤", "모든", "가장", "제일", "너무", "아주",
    }
)
_KO_PARTICLE_TAIL_RE = re.compile(
    r"(?:에서|에게|한테|처럼|만큼|보다|부터|까지|마저|조차|이라도|라고|다고|다는|라는|거든|"
    r"면서|지만|니까|인데|은데|는데|이고|이며|이자|이야|이나|나|일|은|는|이|가|을|를|의|에|로|으로|와|과|도|만|께|야)$"
)
_KO_VERB_ENDING_TAIL_RE = re.compile(
    r"(?:해서|해야|하는|하고|하면|했다|했고|할게|해야지|되는|되고|되면|됐다|되어)$"
)
_LATIN_PROPER_IN_TR_RE = re.compile(r"[A-Za-z][A-Za-z0-9.+-]{1,}")
_EN_NEGATION_RE = re.compile(
    r"\b(?:not|never|don['’]t|doesn['’]t|didn['’]t|can['’]t|couldn['’]t|won['’]t|"
    r"wouldn['’]t|isn['’]t|aren['’]t|wasn['’]t|weren['’]t|haven['’]t|hasn['’]t|"
    r"hadn['’]t|ain['’]t)\b",
    re.IGNORECASE,
)
_EN_NEGATION_IDIOM_RE = re.compile(
    r"\b(?:not\s+(?:only|just|bad|to\s+mention)|never\s+mind|no\s+matter|don['’]t\s+worry|can['’]t\s+wait)\b",
    re.IGNORECASE,
)
_EN_NEGATION_TAG_RE = re.compile(
    r",\s*(?:don|doesn|didn|isn|aren|wasn|weren|haven|hasn|hadn|can|couldn|won|wouldn|shouldn)['’]t"
    r"\s+(?:i|you|he|she|it|we|they|there)\s*\?[\x22'”’]*$",
    re.IGNORECASE,
)
_KO_NEGATION_CUE_RE = re.compile(
    r"(?:(?:^|\s)(?:안\s*|못\s*|아니))|않|없|말아|말고|마[.\s!?]|절대|별로|전혀|그만|피하|불가|금지|"
    r"글쎄|모르|몰라|실패|부족|제외|빼고|대신|덜\s*|멈추|어렵|어려|힘들|아니라|아닌|아냐|아니야|아닙니다|아니에요|아닐|말지"
)
_KO_LEXICAL_NEGATION_RE = re.compile(
    r"모르|몰라|몰랐|모른|모릅|(?<![가-힣])마(?:세요|십시오|시오|라|요)(?![가-힣])|"
    r"(?<=[가-힣]지)\s*말라(?=고|는|며|서|던|[^가-힣]|$)"
)
_ANCHOR_CODE_RE = re.compile(r"\b(?:f\d+|\d{2,}(?:\.\d+)?)\b", re.IGNORECASE)
_EN_NUM_WORD_MAP: dict[str, str] = {
    "sixteen": "16",
    "twenty": "20",
    "thirty": "30",
    "forty": "40",
    "fifty": "50",
    "sixty": "60",
    "seventy": "70",
    "eighty": "80",
    "ninety": "90",
    "hundred": "100",
}
_KO_NUM_WORD_MAP: dict[str, str] = {
    "열여섯": "16",
    "십육": "16",
    "스물": "20",
    "이십": "20",
    "서른": "30",
    "삼십": "30",
    "마흔": "40",
    "사십": "40",
    "쉰": "50",
    "오십": "50",
    "예순": "60",
    "육십": "60",
    "백": "100",
}


def format_readonly_context_block(context_before: Optional[list[str]], max_items: int = 3) -> str:
    """이전 문맥 줄이 번역 대상 번호 줄(1..N)로 오인되어 재번역·밀림이 발생하지 않도록 읽기 전용 표식을 부여합니다."""
    ctx_lines = [c.strip() for c in (context_before or [])[-max_items:] if c and c.strip()]
    if not ctx_lines:
        return "(none)"
    formatted: list[str] = []
    for raw in ctx_lines:
        if raw.startswith("- ["):
            formatted.append(raw)
        elif "=>" in raw:
            formatted.append(f"- [ALREADY TRANSLATED - DO NOT TRANSLATE] {raw}")
        else:
            formatted.append(f"- [PREVIOUS LINE - DO NOT TRANSLATE] {raw}")
    return "\n".join(formatted)


def format_lookahead_context_block(context_after: Optional[list[str]], max_items: int = 2) -> str:
    """다음 자막(후속 문맥)이 현재 줄의 어휘·연결어미 파악에만 쓰이고 출력에 섞이지 않도록 읽기 전용 블록을 만듭니다."""
    next_lines = [re.sub(r"\s+", " ", str(c or "").strip()) for c in (context_after or [])[:max_items] if str(c or "").strip()]
    if not next_lines:
        return ""
    rows = "\n".join(f"- [NEXT LINE - DO NOT TRANSLATE OR BORROW] {ln}" for ln in next_lines)
    return (
        "[Next Context (Read-Only Lookahead) - use ONLY to resolve meaning, conversational intent, and unfinished clauses; NEVER translate or pull nouns from here]\n"
        f"{rows}\n\n"
    )


def _norm_compare_text(text: str) -> str:
    return _COMPARE_NORM_RE.sub("", str(text or "").lower())


def _meaningful_en_tokens(text: str) -> set[str]:
    lower = str(text or "").lower()
    return {
        tok
        for tok in _EN_WORD_FOR_SIM_RE.findall(lower)
        if tok not in _EN_STOPWORDS_FOR_SIM
    }


def _meaningful_ko_tokens(text: str) -> set[str]:
    cleaned = re.sub(r"[.,?!'\"“”‘’…·—–~:;()\[\]{}/\\|<>]+", " ", str(text or ""))
    return {
        tok
        for tok in cleaned.split()
        if len(tok) >= 2 and tok not in _KO_STOPWORDS_FOR_OVERLAP
    }


def _meaningful_ko_stems(text: str) -> set[str]:
    """한국어 어절·영한 혼합 토큰에서 조사·보조어미·일반 용언 활용어미를 떼어낸 2음절 이상 핵심 어근 집합을 추출합니다."""
    cleaned = re.sub(r"[.,?!'\"“”‘’…·—–~:;()\[\]{}/\\|<>]+", " ", str(text or ""))
    stems: set[str] = set()
    for tok in cleaned.split():
        low_tok = tok.lower()
        if len(low_tok) < 2 or low_tok in _KO_STOPWORDS_FOR_OVERLAP:
            continue
        stem = low_tok
        if len(stem) >= 4:
            v_stripped = _KO_VERB_ENDING_TAIL_RE.sub("", stem)
            if len(v_stripped) >= 2:
                stem = v_stripped
        if len(stem) >= 3:
            stripped = _KO_PARTICLE_TAIL_RE.sub("", stem)
            if len(stripped) >= 2:
                stem = stripped
        if len(stem) >= 2 and stem not in _KO_STOPWORDS_FOR_OVERLAP:
            stems.add(stem)
    return stems


def _has_cross_line_borrowed_anchor(src_a: str, tgt_a: str, src_b: str, tgt_b: str) -> bool:
    """한 줄 번역에 자기 원문에는 없고 이웃 줄 원문에만 존재하는 시간·화폐 단서가 앞당겨 유출됐는지 검사합니다."""
    pairs = (
        (
            re.compile(r"시간"),
            re.compile(r"\b(?:hours?|time|long)\b", re.IGNORECASE),
            re.compile(r"\bhours?\b", re.IGNORECASE),
        ),
        (
            re.compile(r"(?:\$|달러)"),
            re.compile(r"(?:\$|\bdollars?\b|\bbucks?\b|\bmoney\b)", re.IGNORECASE),
            re.compile(r"(?:\$|\bdollars?\b)", re.IGNORECASE),
        ),
    )
    for ko_pat, en_allow_pat, en_src_pat in pairs:
        if ko_pat.search(tgt_a) and not en_allow_pat.search(src_a) and en_src_pat.search(src_b):
            return True
        if ko_pat.search(tgt_b) and not en_allow_pat.search(src_b) and en_src_pat.search(src_a):
            return True
    return False


def _extract_foreign_proper_leak_overlap(src_a: str, tgt_a: str, src_b: str, tgt_b: str) -> bool:
    """한 줄의 번역(tgt_a)에 자기 원문(src_a)에는 없고 이웃 줄(src_b/tgt_b)에만 있는 2개 이상의 영문 고유명사가 통째 앞당겨 유출됐는지 검사합니다."""
    compact_sa = re.sub(r"\s+", "", src_a.lower())
    compact_sb = re.sub(r"\s+", "", src_b.lower())
    toks_ta = {m.group(0).lower() for m in _LATIN_PROPER_IN_TR_RE.finditer(tgt_a)}
    toks_tb = {m.group(0).lower() for m in _LATIN_PROPER_IN_TR_RE.finditer(tgt_b)}
    # 최소 3자 이상 영문 토큰만 대상으로 하며, 대명사 주어 보충 등 단일 1토큰 일치는 오탐 방지를 위해 제외
    toks_ta = {t for t in toks_ta if len(t) >= 3}
    toks_tb = {t for t in toks_tb if len(t) >= 3}
    if len(toks_ta) >= 2 and compact_sb:
        leaked_to_a = {t for t in toks_ta if t not in compact_sa and (t in compact_sb or t in toks_tb)}
        if len(leaked_to_a) >= 2:
            return True
    if len(toks_tb) >= 2 and compact_sa:
        leaked_to_b = {t for t in toks_tb if t not in compact_sb and (t in compact_sa or t in toks_ta)}
        if len(leaked_to_b) >= 2:
            return True
    return False


def _shared_hangul_bigrams_count(norm_a: str, norm_b: str) -> int:
    ko_a = re.sub(r"[^\uac00-\ud7af]", "", norm_a)
    ko_b = re.sub(r"[^\uac00-\ud7af]", "", norm_b)
    bg_a = {ko_a[i : i + 2] for i in range(max(0, len(ko_a) - 1))}
    bg_b = {ko_b[i : i + 2] for i in range(max(0, len(ko_b) - 1))}
    return len(bg_a & bg_b)


_CJK_ANY_CHAR_RE = re.compile(r"[^\uac00-\ud7af\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CJK_HANZI_KANA_RE = re.compile(r"[^\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_HAS_HANZI_KANA_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _cjk_char_bigram_dice(norm_a: str, norm_b: str, *, include_hangul: bool = True) -> float:
    """공백 없는 CJK(한/일/중) 문자열의 2-gram Dice 유사도를 계산합니다."""
    pat = _CJK_ANY_CHAR_RE if include_hangul else _CJK_HANZI_KANA_RE
    ca = pat.sub("", norm_a)
    cb = pat.sub("", norm_b)
    if len(ca) < 4 or len(cb) < 4:
        return 0.0
    bg_a = {ca[i : i + 2] for i in range(len(ca) - 1)}
    bg_b = {cb[i : i + 2] for i in range(len(cb) - 1)}
    denom = len(bg_a) + len(bg_b)
    return (2.0 * len(bg_a & bg_b) / float(denom)) if denom > 0 else 0.0


def _hangul_bigram_dice(norm_a: str, norm_b: str) -> float:
    ko_a = re.sub(r"[^\uac00-\ud7af]", "", norm_a)
    ko_b = re.sub(r"[^\uac00-\ud7af]", "", norm_b)
    if len(ko_a) < 8 or len(ko_b) < 8:
        return 0.0
    bg_a = {ko_a[i : i + 2] for i in range(len(ko_a) - 1)}
    bg_b = {ko_b[i : i + 2] for i in range(len(ko_b) - 1)}
    denom = len(bg_a) + len(bg_b)
    return (2.0 * len(bg_a & bg_b) / float(denom)) if denom > 0 else 0.0


def has_source_negation_omission(
    source_text: str,
    translated_text: str,
    *,
    min_words: int = 6,
) -> bool:
    """영어 원문에 명확한 부정 표현이 있으나 한국어 번역문에 부정·반대 표지가 전혀 없는지 검사합니다."""
    src = str(source_text or "").strip()
    tgt = str(translated_text or "").strip()
    if not src or not tgt:
        return False
    if re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", src):
        return False
    if len(src.split()) < min_words:
        return False
    cleaned_idioms = _EN_NEGATION_IDIOM_RE.sub(" ", _EN_NEGATION_TAG_RE.sub("", src))
    if not _EN_NEGATION_RE.search(cleaned_idioms):
        return False
    return not (bool(_KO_NEGATION_CUE_RE.search(tgt)) or has_korean_lexical_negation(tgt))


def has_korean_lexical_negation(text: str) -> bool:
    """Recognize Korean words and polite prohibitives that carry a negative meaning."""
    return bool(_KO_LEXICAL_NEGATION_RE.search(text))


def has_cross_line_translation_overlap(
    src_a: str,
    tgt_a: str,
    src_b: str,
    tgt_b: str,
    *,
    check_proper_leak: bool = True,
) -> bool:
    """서로 다른 원문을 가진 인접·문맥 두 대사 사이에 번역 핵심 구절 중복 또는 앞당겨진 shift가 있는지 탐지합니다."""
    s_a = str(src_a or "").strip()
    s_b = str(src_b or "").strip()
    t_a = str(tgt_a or "").strip()
    t_b = str(tgt_b or "").strip()
    if not s_a or not s_b or not t_a or not t_b:
        return False
    norm_s_a = _norm_compare_text(s_a)
    norm_s_b = _norm_compare_text(s_b)
    if not norm_s_a or not norm_s_b or norm_s_a == norm_s_b:
        return False

    en_a = _meaningful_en_tokens(s_a)
    en_b = _meaningful_en_tokens(s_b)
    if en_a and en_b:
        en_overlap = len(en_a & en_b) / float(max(1, min(len(en_a), len(en_b))))
        if en_overlap >= 0.35:
            return False
    if SequenceMatcher(None, norm_s_a, norm_s_b).ratio() >= 0.55:
        return False
    src_cjk_dice = _cjk_char_bigram_dice(norm_s_a, norm_s_b, include_hangul=True)
    if src_cjk_dice >= 0.45:
        return False

    norm_t_a = _norm_compare_text(t_a)
    norm_t_b = _norm_compare_text(t_b)
    has_hanzi_kana = bool(_HAS_HANZI_KANA_RE.search(t_a) and _HAS_HANZI_KANA_RE.search(t_b))
    if has_hanzi_kana and len(norm_t_a) >= 4 and len(norm_t_b) >= 4:
        if norm_t_a == norm_t_b:
            return True
        cjk_t_dice = _cjk_char_bigram_dice(norm_t_a, norm_t_b, include_hangul=False)
        cjk_longest = SequenceMatcher(None, norm_t_a, norm_t_b).find_longest_match(
            0, len(norm_t_a), 0, len(norm_t_b)
        ).size
        if src_cjk_dice < 0.25 and (
            (cjk_t_dice >= 0.55 and cjk_longest >= 4)
            or (cjk_longest >= 5 and cjk_t_dice >= 0.42)
        ):
            return True

    if len(norm_t_a) < 8 or len(norm_t_b) < 8:
        return False

    longest = SequenceMatcher(None, norm_t_a, norm_t_b).find_longest_match(
        0, len(norm_t_a), 0, len(norm_t_b)
    ).size

    # 비CJK 목표 언어(영어·스페인어·프랑스어 등)의 내용어·문장 중복 탐지
    has_ko_tgt = bool(re.search(r"[\uac00-\ud7af]", t_a) or re.search(r"[\uac00-\ud7af]", t_b))
    if not has_ko_tgt and not has_hanzi_kana:
        if norm_t_a == norm_t_b:
            return True
        tgt_en_a = _meaningful_en_tokens(t_a)
        tgt_en_b = _meaningful_en_tokens(t_b)
        shared_lat = tgt_en_a & tgt_en_b
        lat_ratio = len(shared_lat) / float(max(1, min(len(tgt_en_a), len(tgt_en_b)))) if (tgt_en_a and tgt_en_b) else 0.0
        if src_cjk_dice < 0.20 and len(shared_lat) >= 3 and lat_ratio >= 0.55 and longest >= 8:
            return True
        return False

    ko_a = _meaningful_ko_tokens(t_a)
    ko_b = _meaningful_ko_tokens(t_b)
    shared = ko_a & ko_b
    shared_ratio = len(shared) / float(max(1, min(len(ko_a), len(ko_b)))) if (ko_a and ko_b) else 0.0

    if len(shared) >= 2 and shared_ratio >= 0.45 and longest >= 5:
        return True
    if len(shared) >= 3 and longest >= 4:
        return True

    # 한국어 조사/어미 변화('사실은/시작일' vs '사실/시작이', '보급해서' vs '보급해야')가 껴도
    # 원문 주제가 완전히 다른 두 줄 사이에 핵심 어근 또는 연속 2음절 청크가 중복되면 앞당겨짐/동어반복으로 탐지
    stems_a = _meaningful_ko_stems(t_a)
    stems_b = _meaningful_ko_stems(t_b)
    shared_stems = stems_a & stems_b
    stem_min = min(len(stems_a), len(stems_b))
    stem_ratio = len(shared_stems) / float(max(1, stem_min)) if (stems_a and stems_b) else 0.0
    no_en_overlap = not (en_a and en_b and (en_a & en_b))
    shared_bigrams = _shared_hangul_bigrams_count(norm_t_a, norm_t_b)
    bigram_dice = _hangul_bigram_dice(norm_t_a, norm_t_b)
    shared_ko_stems = {s for s in shared_stems if re.search(r"[\uac00-\ud7af]", s)}

    if no_en_overlap and len(shared) >= 2 and longest >= 4 and shared_ratio >= 0.35:
        return True
    if (
        no_en_overlap
        and shared_bigrams >= 4
        and (len(shared_stems) >= 3 or (len(shared_stems) >= 2 and stem_ratio >= 0.62))
    ):
        return True
    if (
        no_en_overlap
        and (bigram_dice >= 0.44 or (bigram_dice >= 0.36 and len(shared_ko_stems) >= 2))
    ):
        return True
    if no_en_overlap and _has_cross_line_borrowed_anchor(s_a, t_a, s_b, t_b):
        return True

    if check_proper_leak and _extract_foreign_proper_leak_overlap(s_a, t_a, s_b, t_b):
        return True

    if (
        has_source_negation_omission(s_a, t_a, min_words=5)
        or has_source_negation_omission(s_b, t_b, min_words=5)
    ) and (len(shared) >= 2 or longest >= 5 or len(shared_stems) >= 2):
        return True
    return False


def _extract_anchor_tokens(text: str) -> set[str]:
    """문맥 원문 재번역/밀림 여부를 판별하기 위한 고유 수치·조리개·필터 스탑 앵커 토큰을 추출합니다."""
    lower = str(text or "").lower()
    anchors = {m.group(0).lower() for m in _ANCHOR_CODE_RE.finditer(lower)}
    for word, num in _EN_NUM_WORD_MAP.items():
        if re.search(rf"\b{word}\b", lower):
            anchors.add(num)
    for word, num in _KO_NUM_WORD_MAP.items():
        if word in lower:
            anchors.add(num)
    if re.search(r"\b(?:six|6)\s*[-\s]?stop\b", lower) or (
        ("식스" in lower or "여섯" in lower or "6" in lower) and "스탑" in lower
    ):
        anchors.add("6stop")
    return anchors


def detect_context_echo_or_shift(
    source_lines: list[str],
    translated_lines: list[str],
    context_before: Optional[list[str]] = None,
) -> bool:
    """번역 출력이 [Previous Context]를 복사했거나 배치 내 줄 밀림·중복·심각한 누락이 발생했는지 감지합니다."""
    if not source_lines or not translated_lines:
        return False
    if len(source_lines) != len(translated_lines):
        return False

    ctx_pairs: list[tuple[str, str]] = []
    for raw_ctx in (context_before or [])[-3:]:
        cleaned_ctx = _CONTEXT_PREFIX_STRIP_RE.sub("", str(raw_ctx or "").strip()).strip()
        if not cleaned_ctx:
            continue
        if "=>" in cleaned_ctx:
            c_src, c_tgt = cleaned_ctx.split("=>", 1)
            ctx_pairs.append((c_src.strip(), c_tgt.strip()))
        else:
            ctx_pairs.append((cleaned_ctx, ""))

    if ctx_pairs:
        ctx_anchors: set[str] = set()
        for c_src, c_tgt in ctx_pairs:
            ctx_anchors |= _extract_anchor_tokens(c_src)
            ctx_anchors |= _extract_anchor_tokens(c_tgt)

        for src_line, tr_line in zip(source_lines, translated_lines):
            norm_src = _norm_compare_text(src_line)
            norm_tr = _norm_compare_text(tr_line)
            if not norm_tr:
                continue

            same_as_any_ctx_src = False
            for c_src, c_tgt in ctx_pairs:
                norm_c_src = _norm_compare_text(c_src)
                if norm_src and norm_c_src and norm_src == norm_c_src:
                    same_as_any_ctx_src = True
                    break
                if not c_tgt:
                    continue
                norm_c_tgt = _norm_compare_text(c_tgt)
                src_words = {w.lower() for w in re.findall(r"[A-Za-z0-9']{3,}", src_line)}
                ctx_src_words = {w.lower() for w in re.findall(r"[A-Za-z0-9']{3,}", c_src)}
                word_overlap = (
                    len(src_words & ctx_src_words) / float(max(1, min(len(src_words), len(ctx_src_words))))
                    if (src_words and ctx_src_words)
                    else 0.0
                )
                src_sim = SequenceMatcher(None, norm_src, norm_c_src).ratio() if (norm_src and norm_c_src) else 0.0
                src_cjk_sim = _cjk_char_bigram_dice(norm_src, norm_c_src, include_hangul=True)
                if word_overlap >= 0.65 or src_sim >= 0.70 or src_cjk_sim >= 0.55:
                    continue
                min_ctx_exact = 4 if (_HAS_HANZI_KANA_RE.search(tr_line) and _HAS_HANZI_KANA_RE.search(c_tgt)) else 5
                if len(norm_tr) >= min_ctx_exact and len(norm_c_tgt) >= min_ctx_exact:
                    if norm_tr == norm_c_tgt:
                        return True
                    if (
                        len(norm_tr) >= 7
                        and len(norm_c_tgt) >= 7
                        and SequenceMatcher(None, norm_tr, norm_c_tgt).ratio() >= 0.75
                    ):
                        return True
                    # 직전 문맥의 절(clause)이 현재 번역문 안으로 섞여 길이가 부풀려진 경우 감지
                    if word_overlap < 0.45 and src_sim < 0.45 and src_cjk_sim < 0.35:
                        if len(norm_c_tgt) >= 7 and norm_c_tgt in norm_tr and len(norm_tr) > len(norm_c_tgt):
                            return True
                        for raw_cl in re.split(r"[,.;!?。！？]+", c_tgt):
                            norm_cl = _norm_compare_text(raw_cl)
                            if len(norm_cl) >= 8 and norm_cl in norm_tr and len(norm_tr) >= len(norm_cl) + 6:
                                return True
                    if has_cross_line_translation_overlap(c_src, c_tgt, src_line, tr_line, check_proper_leak=False):
                        return True

            if not same_as_any_ctx_src and ctx_anchors:
                src_anchors = _extract_anchor_tokens(src_line)
                tr_anchors = _extract_anchor_tokens(tr_line)
                leaked = (tr_anchors - src_anchors) & ctx_anchors
                if leaked:
                    return True

    if len(source_lines) >= 2:
        for i in range(len(source_lines)):
            src_i = str(source_lines[i] or "").strip()
            tr_i = str(translated_lines[i] or "").strip()
            norm_tr_i = _norm_compare_text(tr_i)
            norm_src_i = _norm_compare_text(src_i)

            # 비CJK 짧은 단편 원문(<=4단어, <=22자)이 과도하게 긴 문장으로 밀려 번역된 경우 + CJK 원문 극단적 축약/폭증
            has_cjk_src = bool(re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", src_i))
            compact_tr_len = len(re.sub(r"\s+", "", tr_i))
            if not has_cjk_src and src_i:
                words_i = src_i.split()
                if (
                    len(words_i) <= 4
                    and len(src_i) <= 22
                    and compact_tr_len >= 22
                    and len(tr_i) >= int(len(src_i) * 1.45)
                ):
                    return True
                if (
                    len(words_i) >= 11
                    and len(src_i) >= 55
                    and 0 < compact_tr_len <= 11
                ):
                    return True
            elif has_cjk_src and src_i:
                compact_src_len = len(re.sub(r"\s+", "", src_i))
                tr_is_cjk = bool(re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", tr_i))
                if compact_src_len >= 18 and 0 < compact_tr_len <= 2:
                    return True
                if compact_src_len <= 4 and compact_tr_len >= (28 if tr_is_cjk else 44):
                    return True

            has_hanzi_kana_i = bool(_HAS_HANZI_KANA_RE.search(tr_i))
            min_exact_len = 4 if has_hanzi_kana_i else 6
            min_fuzzy_len = 6 if has_hanzi_kana_i else 10
            if len(norm_tr_i) < min_exact_len:
                continue
            for j in range(i + 1, len(source_lines)):
                norm_src_j = _norm_compare_text(source_lines[j])
                if norm_src_i == norm_src_j:
                    continue
                # 아주 짧은 원문 감탄사/응답(<=3자)끼리는 우연한 동일 번역 허용
                if len(norm_src_i) <= 3 and len(norm_src_j) <= 3:
                    continue
                norm_tr_j = _norm_compare_text(translated_lines[j])
                if len(norm_tr_j) < min_exact_len:
                    continue
                if norm_tr_i == norm_tr_j:
                    return True
                if (
                    len(norm_tr_i) >= min_fuzzy_len
                    and len(norm_tr_j) >= min_fuzzy_len
                    and SequenceMatcher(None, norm_tr_i, norm_tr_j).ratio() >= 0.80
                ):
                    return True
                if has_cross_line_translation_overlap(src_i, tr_i, source_lines[j], translated_lines[j]):
                    return True

    return False


def _build_static_translation_system_prefix(
    *,
    src_name: str,
    tgt_name: str,
    glossary: Optional[str] = None,
    topic_context: Optional[str] = None,
    register_mode: str = "auto",
    concise_dubbing: bool = False,
) -> str:
    """llama-server KV Prefix Cache 적중률 극대화를 위한 고정 시스템 규칙 + 주제·용어집 접두부."""
    norm_glossary = normalize_glossary(glossary)
    topic_block = f"\n\n{topic_context.strip()}" if topic_context and topic_context.strip() else ""
    glossary_block = f"\n\n[Glossary / Proper Nouns - MUST FOLLOW]\n{norm_glossary}" if norm_glossary else ""
    pair_rule = _language_pair_style_rule(
        src_name,
        tgt_name,
        register_mode=register_mode,
        concise_dubbing=concise_dubbing,
    )
    is_ko_tgt = _is_korean_target(tgt_name)
    rule2 = (
        "2. Keep each speaker's speech register (polite 존댓말 vs casual 반말) strictly locked across the entire batch: match any `Register:` hint in [Cue Timing & Speaker Hints] and any Korean endings in [Previous Context], and NEVER mix 반말 and 해요체 for the same speaker.\n"
        if is_ko_tgt
        else f"2. Keep each speaker's tone, tense, and pronouns consistent with [Cue Timing & Speaker Hints] and [Previous Context] in {tgt_name}.\n"
    )
    rule3 = (
        f"3. Write ALL output strictly in natural {tgt_name}; convert numbers/dates cleanly (use Arabic digits + Korean units when clear) and NEVER leave source kanji, kana, Chinese Hanzi, or untranslated foreign common nouns (only keep standard acronyms like GPU/AI/API or brand names); NEVER add parenthetical original-language glosses like '퀸지(quinzee)' or '단어(word)'.\n"
        if is_ko_tgt
        else f"3. Write ALL output strictly in natural {tgt_name}; translate numbers/dates cleanly into {tgt_name} and NEVER leave untranslated source-language words/scripts (only keep standard acronyms like GPU/AI/API or proper brand names); NEVER add parenthetical original-language glosses.\n"
    )
    return (
        f"You are a professional subtitle translator converting spoken {src_name} dialogue into natural, colloquial {tgt_name}.\n"
        "Translation Rules:\n"
        f"1. Translate ONLY the target lines smoothly into natural conversational {tgt_name} subtitles.{pair_rule}\n"
        f"{rule2}"
        f"{rule3}"
        "4. Preserve exact 1:1 cue boundaries: NEVER translate, repeat, or shift any line from [Previous Context - do NOT translate] or [Next Context (Read-Only Lookahead)]; output `id=1` MUST translate line `1.` under [Lines to translate], `id=2` MUST translate line `2.`, and if source line `id=k` is an incomplete clause or ends before a noun in `id=k+1`, translate ONLY the words/negations inside line `id=k` cleanly without pulling, duplicating, or borrowing nouns/phrases from `id=k+1`, `id=k-1`, or `[Next Context]`.\n"
        '5. Return a JSON object matching `{"translations": [{"id": 1, "text": "..."}, ...]}` with one object per input `id` and no notes or angle brackets.'
        f"{topic_block}"
        f"{glossary_block}"
    )


def build_json_translation_messages(
    lines: list[str],
    *,
    src_name: str,
    tgt_name: str,
    context_before: Optional[list[str]] = None,
    context_after: Optional[list[str]] = None,
    glossary: Optional[str] = None,
    topic_context: Optional[str] = None,
    line_hints: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, str]]:
    """Prefix Caching + JSON Schema 강제 구어체 번역용 채팅 메시지를 생성합니다."""
    sys_msg = _build_static_translation_system_prefix(
        src_name=src_name,
        tgt_name=tgt_name,
        glossary=glossary,
        topic_context=topic_context,
        register_mode=_hinted_register_mode(line_hints),
        concise_dubbing=_hinted_concise_mode(line_hints),
    )
    ctx_txt = format_readonly_context_block(context_before)
    next_txt = format_lookahead_context_block(context_after)
    term_block = format_terminology_hints_block(lines, source_lang=src_name, target_lang=tgt_name, existing_glossary=glossary)
    hints_block = format_cue_hints_block(line_hints, len(lines), target_lang=tgt_name)
    numbered_in = "\n".join(f"{i}. {line}" for i, line in enumerate(lines, start=1))
    user_msg = (
        f"[Previous Context - do NOT translate]\n{ctx_txt}\n\n"
        f"{term_block}"
        f"{hints_block}"
        f"[Lines to translate ({len(lines)})]\n{numbered_in}\n\n"
        f"{next_txt}"
        f'Return valid JSON `{{"translations": [{{"id": 1, "text": "..."}}, ...]}}` mapping ids 1..{len(lines)} strictly 1:1 in brisk spoken {tgt_name} without merging lines.'
    )
    return [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": user_msg},
    ]


def _reflection_register_rule(
    line_hints: Optional[list[dict[str, Any]]],
    *,
    tgt_name: str = "Korean",
) -> str:
    if not _is_korean_target(tgt_name):
        return (
            f"2. Keep speaker tone, tense, and point of view consistent across lines in natural {tgt_name}, "
            "matching [Previous Context] and any Tone hints.\n"
        )
    reg_mode = _hinted_register_mode(line_hints)
    if reg_mode == "polite":
        return (
            "2. Unify EVERY line's Korean endings strictly to natural polite speech (~해요/~예요체) — "
            "NEVER slip into 반말 (~어/~야/~지) or stiff 합쇼체 (~습니다/입니다) on monologue lines.\n"
        )
    if reg_mode == "casual":
        return (
            "2. Unify EVERY line's Korean endings (including every sentence inside multi-sentence lines) strictly to natural casual speech (반말 ~어/~야/~지/~네): "
            "use plain 1st-person pronouns ('나/내가/나랑/우리', '내 이름은/내 새로운', NEVER '저/제가/저랑/제 이름은/제 새로운'), replace humble '-드리-' with '-주-' ('보여줄게/안내해 줄게', NEVER '보여드릴게/안내해 드릴게'), "
            "remove listener honorific '-시-' ('볼 수 있을 거야', '마음에 든다면', NEVER '보실 수 있을꺼야', '마음에 드신다면'), "
            "and NEVER slip into ~요/~죠/~세요/~습니다. "
            + _CASUAL_ADDRESS_GUIDANCE + "\n"
        )
    return (
        "2. Unify each speaker's Korean endings strictly: default to natural casual speech (반말 ~어/~야/~지/~네, '나/내·네가/네·보여줄게' 사용·'저/제가/당신/보여드릴게/-시-' 금지) "
        "unless `Register: polite` or ~해요/~예요 speaker context is explicitly established — "
        "NEVER flip between 반말 and 해요체 on consecutive monologue lines; follow `Register:` hints and Korean endings in [Previous Context].\n"
    )


def build_json_reflection_messages(
    source_lines: list[str],
    draft_lines: list[str],
    *,
    src_name: str,
    tgt_name: str,
    context_before: Optional[list[str]] = None,
    context_after: Optional[list[str]] = None,
    glossary: Optional[str] = None,
    topic_context: Optional[str] = None,
    line_hints: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, str]]:
    """Prefix Caching + JSON Schema 강제 2단계 Reflection 구어체·주제·용어·길이 검수 메시지를 생성합니다."""
    norm_glossary = normalize_glossary(glossary)
    topic_block = f"\n\n{topic_context.strip()}" if topic_context and topic_context.strip() else ""
    glossary_block = f"\n\n[Glossary / Proper Nouns]\n{norm_glossary}" if norm_glossary else ""
    is_ko_tgt = _is_korean_target(tgt_name)
    reg_rule = _reflection_register_rule(line_hints, tgt_name=tgt_name)
    is_concise = _hinted_concise_mode(line_hints)
    stiff_note = " Replace stiff translationese ('~것입니다', '~되어지다')." if is_ko_tgt else ""
    fidelity_rule = (
        f"1. Audit DRAFT against SRC carefully: preserve core meaning, facts, and domain-accurate phrasing (matching [Video Topic & Domain Guide] if provided) into brisk, natural spoken {tgt_name}{' (구어체)' if is_ko_tgt else ''}, while trimming redundant fillers and keeping lines within the [Cue Timing & Speaker Hints] dubbing char/spoken budget so voice dubbing never rushes.{stiff_note}\n"
        if is_concise
        else f"1. Audit DRAFT against SRC carefully: if DRAFT omitted any nuance, modifier, imagery, contrast, or key detail from SRC, flattened vivid expression into a generic summary, or chose a literal/out-of-domain word (verify against [Video Topic & Domain Guide] if provided), RESTORE the full original meaning cleanly into vivid natural spoken {tgt_name}{' (구어체)' if is_ko_tgt else ''}.{stiff_note} NEVER sacrifice source meaning or nuance to force a shorter line.\n"
    )
    sys_msg = (
        f"You are a senior {src_name}-to-{tgt_name} subtitle editor performing a second-pass spoken-dialogue fidelity review.\n"
        f"{fidelity_rule}"
        f"{reg_rule}"
        f"3. Enforce [Glossary] if provided; eliminate ALL stray untranslated source characters (keep only standard acronyms like GPU/AI or proper names); remove any parenthetical original-language glosses.\n"
        "4. Judge each line strictly from its own SRC — NEVER repeat [Previous Context] and NEVER pull, duplicate, or borrow phrases from neighboring lines (`id=k+1`, `id=k-1`, or `[Next Context (Read-Only Lookahead)]`); if DRAFT dropped its own SRC clause/negation or duplicated/pulled meaning from the next/previous line, rewrite it cleanly so every id matches its own SRC 1:1 without cross-line duplication.\n"
        "5. Output ONLY ONE final choice per id (NEVER write alternatives like '(or ...)' and NEVER emit double punctuation like '?.').\n"
        '6. Return valid JSON `{"translations": [{"id": 1, "text": "..."}, ...]}` covering every input id strictly 1:1.'
        f"{topic_block}"
        f"{glossary_block}"
    )
    ctx_txt = format_readonly_context_block(context_before)
    next_txt = format_lookahead_context_block(context_after)
    term_block = format_terminology_hints_block(source_lines, source_lang=src_name, target_lang=tgt_name, existing_glossary=norm_glossary)
    hints_block = format_cue_hints_block(line_hints, len(source_lines), target_lang=tgt_name)
    pairs = "\n".join(
        f"{i}. SRC: {src} | DRAFT: {draft}"
        for i, (src, draft) in enumerate(zip(source_lines, draft_lines), start=1)
    )
    user_msg = (
        f"[Previous Context]\n{ctx_txt}\n\n"
        f"{term_block}"
        f"{hints_block}"
        f"[Pairs to review ({len(source_lines)})]\n{pairs}\n\n"
        f"{next_txt}"
        f'Return valid JSON `{{"translations": [{{"id": 1, "text": "..."}}, ...]}}` mapping ids 1..{len(source_lines)} strictly 1:1 in refined spoken {tgt_name}.'
    )
    return [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": user_msg},
    ]


def build_korean_bleed_repair_messages(
    source_text: str,
    corrupted_text: str,
    *,
    glossary: Optional[str] = None,
) -> tuple[str, str]:
    """외국 문자가 섞인 한국어 자막을 원문에 맞는 구어체로 교정하는 프롬프트를 생성합니다."""
    norm_glossary = normalize_glossary(glossary)
    glossary_note = f"\n[Glossary]\n{norm_glossary}" if norm_glossary else ""
    sys_msg = (
        "You are a Korean subtitle proofreader fixing mixed-script corruption.\n"
        "Rewrite CORRUPTED Korean. Recover the full spoken Korean word from SOURCE when Hanzi, Kana, or another script such as Devanagari replaces part of a Korean word.\n"
        "Preserve meaning, spoken tone, punctuation, and standard English acronyms (e.g. GPU, AI, F, A7R 5).\n"
        "Use Hangul for the repaired words.\n"
        'Return valid JSON `{"translations": [{"id": 1, "text": "..."}]}` with the corrected Korean sentence only.'
        f"{glossary_note}"
    )
    user_msg = (
        f"SOURCE: {str(source_text or '').strip()}\n"
        f"CORRUPTED: {str(corrupted_text or '').strip()}\n"
        'Return JSON `{"translations": [{"id": 1, "text": "..."}]}` in 100% pure Korean.'
    )
    return sys_msg, user_msg


def build_translategemma_translation_messages(
    lines: list[str],
    *,
    src_name: str,
    src_code: str,
    tgt_name: str,
    tgt_code: str,
    context_before: Optional[list[str]] = None,
    glossary: Optional[str] = None,
    use_json: bool = False,
    line_hints: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, str]]:
    """Google TranslateGemma 공식 템플릿 규격 + 구어체 자막 압축·문맥·어조 가이드를 따르는 번역 메시지를 생성합니다."""
    norm_glossary = normalize_glossary(glossary)
    glossary_note = f" Glossary terms: {norm_glossary}." if norm_glossary else ""
    term_block = format_terminology_hints_block(
        lines,
        source_lang=src_code or src_name,
        target_lang=tgt_code or tgt_name,
        existing_glossary=norm_glossary,
    )
    hints_block = format_cue_hints_block(line_hints, len(lines), target_lang=tgt_name)
    is_ko_tgt = _is_korean_target(tgt_code) or _is_korean_target(tgt_name)
    reg_mode = _hinted_register_mode(line_hints)
    if is_ko_tgt:
        reg_note = (
            " Keep EVERY sentence in natural polite spoken Korean (~해요/~예요체 consistently; NEVER use 반말 or stiff narrative ~다), and keep pure exclamations natural without forcing -요 (e.g., '와!/와우!', NEVER '와요!')."
            if reg_mode == "polite"
            else (
                " Keep EVERY sentence in natural conversational casual Korean (구어체 반말 ~어/~야/~지; use '나/내가' and '응/아니' instead of '저/제가', '네/예/아니요', or '당신/당신의', omit '-시-', NEVER append '-요' like '~건요/~예요', NEVER use stiff written narrative ~다 endings like ~했다/~았다)."
                if reg_mode == "casual"
                else " Keep tense, pronouns, and spoken Korean register (~해요 or conversational ~어/~야, avoiding stiff written narrative ~다 and stiff '당신' inside 반말) consistent with [Previous Context]."
            )
        )
    else:
        reg_note = f" Keep tense, pronouns, and conversational tone in {tgt_name} consistent with [Previous Context]."
    dub_note = (
        " Trim redundant spoken fillers and keep the output concise within the `<= N chars` hint so voice dubbing fits comfortably."
        if _hinted_concise_mode(line_hints)
        else ""
    )
    domain_note = (
        " Use established Korean domain/tech loanwords rather than literal word-for-word calques "
        "(e.g., leaf shutter->리프 셔터 NOT 잎 셔터, open gate->오픈 게이트 NOT 열린 문; "
        "in photography context 'film'->필름 NOT 영화, 'exposure'->노출). "
        "NEVER insert placeholder '~' characters inside sentences (such as '결코 ~는 아니에요')."
        if is_ko_tgt
        else ""
    )
    spoken_note = (
        f" Use brisk, natural spoken {tgt_name} suitable for short video subtitles and voice dubbing "
        f"(avoid stiff translationese or literal pronouns).{reg_note}{dub_note}{domain_note}"
    )
    ctx_items: list[str] = []
    for raw_c in (context_before or [])[-3:]:
        c = str(raw_c or "").strip()
        if not c:
            continue
        # TranslateGemma(2B)에 이전 원문을 그대로 넣으면 재번역/줄밀림이 생길 수 있으므로 확정된 목표어 문맥만 전달
        if "=>" in c:
            tgt_part = c.split("=>", 1)[-1].strip()
            if tgt_part:
                ctx_items.append(tgt_part)
        elif is_ko_tgt and re.search(r"[\uac00-\ud7af]", c):
            ctx_items.append(c)
        elif (not is_ko_tgt) and (not re.search(r"[\uac00-\ud7af\u3040-\u30ff]", c)):
            ctx_items.append(c)
    ctx_label = "Korean" if is_ko_tgt else tgt_name
    ctx_block = (
        f"[Previous {ctx_label} Context - READ-ONLY for tense/register continuity; NEVER translate or repeat]\n"
        + "\n".join(f"- {c}" for c in ctx_items)
        + "\n\n"
        if ctx_items
        else ""
    )
    header = (
        f"You are a professional {src_name} ({src_code}) to {tgt_name} ({tgt_code}) translator. "
        f"Your goal is to accurately convey the meaning and nuances of the original {src_name} text "
        f"while adhering to {tgt_name} grammar, vocabulary, and cultural sensitivities.{spoken_note}{glossary_note} "
    )
    if use_json and len(lines) > 1:
        numbered_in = "\n".join(f"{i}. {line}" for i, line in enumerate(lines, start=1))
        body = (
            f'Produce ONLY a valid JSON object `{{"translations": [{{"id": 1, "text": "..."}}, ...]}}` '
            f"mapping ids 1..{len(lines)} strictly 1:1 in natural spoken {tgt_name} (never merge adjacent lines) "
            f"without additional commentary.\n{ctx_block}{term_block}{hints_block}Please translate the following {src_name} lines into {tgt_name}:\n\n\n{numbered_in}"
        )
    elif len(lines) == 1:
        single_hint = f"\n{hints_block.strip()}" if hints_block else ""
        single_term = f"\n{term_block.strip()}" if term_block else ""
        single_ctx = f"\n{ctx_block.strip()}" if ctx_block else ""
        body = (
            f"Produce only the {tgt_name} translation, without any additional explanations or commentary.{single_ctx}{single_term}{single_hint} "
            f"Please translate the following {src_name} text into {tgt_name}:\n\n\n{lines[0]}"
        )
    else:
        numbered_in = "\n".join(f"{i}. {line}" for i, line in enumerate(lines, start=1))
        body = (
            f"Produce ONLY numbered {tgt_name} lines `1. ...`..`{len(lines)}. ...` with no commentary.\n{ctx_block}{term_block}{hints_block}"
            f"Please translate the following {src_name} lines into {tgt_name}:\n\n\n{numbered_in}"
        )
    return [{"role": "user", "content": header + body}]


def _format_dubbing_condense_rows(items: list[dict[str, Any]]) -> str:
    rows: list[str] = []
    for i, item in enumerate(items, start=1):
        sec = float(item.get("sec") or 0.0)
        budget = int(item.get("budget") or 12)
        spoken_len = int(item.get("spoken_len") or 0)
        reg = str(item.get("register") or "").strip().lower()
        reg_tag = " | Register: polite (~해요/~예요체)" if reg == "polite" else (" | Register: casual (반말 ~어/~야)" if reg == "casual" else "")
        spk = str(item.get("speaker") or "").strip()
        spk_tag = f" | Speaker {spk}" if spk else ""
        src = str(item.get("src") or "").strip()
        draft = str(item.get("draft") or "").strip()
        rows.append(
            f"{i}. [Slot {sec:.1f}s | Target <= {budget} spoken syllables (now {spoken_len}){spk_tag}{reg_tag}]\n"
            f"   SRC: {src}\n"
            f"   DRAFT: {draft}"
        )
    return "\n".join(rows)


def build_json_dubbing_condense_messages(
    items: list[dict[str, Any]],
    *,
    src_name: str,
    tgt_name: str,
    glossary: Optional[str] = None,
) -> list[dict[str, str]]:
    """발화 시간 예산을 초과한 더빙 번역문을 음절 예산 이내의 간결한 구어체로 압축하는 JSON 메시지를 생성합니다."""
    norm_glossary = normalize_glossary(glossary)
    glossary_block = f"\n\n[Glossary / Proper Nouns]\n{norm_glossary}" if norm_glossary else ""
    is_ko_tgt = _is_korean_target(tgt_name)
    reg_rule = (
        "3. Strictly preserve the speaker's register (`Register: polite` -> ~해요/~예요, `Register: casual` -> 자연스러운 반말 ~어/~야, or match DRAFT's register if unspecified).\n"
        if is_ko_tgt
        else f"3. Strictly preserve the speaker's conversational tone and tense in {tgt_name}.\n"
    )
    sys_msg = (
        f"You are an expert {src_name}-to-{tgt_name} voice-dubbing script adapter.\n"
        "The DRAFT translations below are too long to be spoken naturally within each video slot (`Slot Xs`), which would force fast-forward audio.\n"
        f"Rewrite EACH DRAFT into crisp, idiomatic spoken {tgt_name}{' (구어체)' if is_ko_tgt else ''} that fits comfortably within its `Target <= N spoken syllables` budget:\n"
        "1. Keep the core meaning, key facts, exact numbers, units, negations, conditions/exceptions (e.g. if/unless/only/at least), time/order, subject/object roles, and core qualifiers (e.g. specific/exact/never) intact.\n"
        "2. Actively compress verbose phrasing instead of echoing DRAFT verbatim when `spoken_len > Target`: cut filler words (e.g. 그냥/그저/우선/사실/당연히), shorten verbose endings (~하는 거예요->~해요, ~게 돼요->~돼요, ~입니다->~예요), contract pronouns (저는->전, 우리는->우린), and favor punchy spoken verbs.\n"
        "3. Preserve the sentence type (question/command/statement). Never cut a sentence off mid-thought or lose required facts; only echo DRAFT if every word is essential.\n"
        "4. If DRAFT leaked extra clauses or context words NOT present in SRC (e.g. from a previous sentence), drop those leaked parts immediately so the output translates ONLY SRC.\n"
        f"{reg_rule.replace('3.', '5.')}"
        "6. Never leave untranslated source common words, and strictly preserve [Glossary] terms.\n"
        '7. Return valid JSON `{"translations": [{"id": 1, "text": "..."}, ...]}` covering ids 1..'
        f"{len(items)} strictly 1:1."
        f"{glossary_block}"
    )
    rows_txt = _format_dubbing_condense_rows(items)
    user_msg = (
        f"[Over-budget lines ({len(items)})]\n{rows_txt}\n\n"
        f'Return valid JSON `{{"translations": [{{"id": 1, "text": "..."}}, ...]}}` with concise spoken {tgt_name} strictly within each syllable budget:'
    )
    return [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": user_msg},
    ]


def build_numbered_dubbing_condense_messages(
    items: list[dict[str, Any]],
    *,
    src_name: str,
    tgt_name: str,
    glossary: Optional[str] = None,
) -> list[dict[str, str]]:
    """JSON Schema 미지원 모델용 번호 형식 더빙 길이 축약 리라이트 메시지를 생성합니다."""
    norm_glossary = normalize_glossary(glossary)
    glossary_block = f"[Glossary / Proper Nouns]\n{norm_glossary}\n\n" if norm_glossary else ""
    rows_txt = _format_dubbing_condense_rows(items)
    is_ko_tgt = _is_korean_target(tgt_name)
    reg_clause = " and speaker register (~해요 vs 반말)" if is_ko_tgt else ""
    user_msg = (
        f"You are an expert {src_name}-to-{tgt_name} voice-dubbing script adapter.\n"
        f"Rewrite each DRAFT into crisp, shorter spoken {tgt_name}{' (구어체)' if is_ko_tgt else ''} strictly within `Target <= N spoken syllables` (NEVER echo DRAFT unchanged unless it is already short).\n"
        f"Trim fillers (그냥/그저/사실/당연히/우선), contract verbose endings (~하는 거예요->~해요, ~게 돼요->~돼요, ~입니다->~예요), contract pronouns (저는->전, 우리는->우린), while keeping core meaning, numbers, units, negations, conditions (only/unless/at least), core qualifiers (specific/exact), sentence type, [Glossary] terms{reg_clause}.\n"
        f"Output ONLY numbered lines `1. ...`..`{len(items)}. ...` with plain text.\n\n"
        f"{glossary_block}"
        f"[Over-budget lines ({len(items)})]\n{rows_txt}\n\n"
        f"Output ONLY condensed lines 1..{len(items)}:"
    )
    return [{"role": "user", "content": user_msg}]

