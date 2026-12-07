"""자막 번역 품질 위험 탐지기(Selective Quality Gate) 및 다중 후보 재순위화(MBR-Lite Reranker).

경량 로컬 LLM(E2B / 9B / 12B)의 단일 패스 번역에서 직역투·미번역·어조 이탈·길이 이상 등
고위험 대사만 O(1) 비용으로 선별한 뒤, 선별된 문장에 한해 2차 검수 및 다중 후보
재순위화를 적용해 실시간 속도 손실을 최소화하면서 치명적 오역을 자동으로 구제합니다.
"""

from __future__ import annotations

from difflib import SequenceMatcher
import re
from typing import Iterable, Optional, Sequence

from core.infra.translation.language_profiles import (
    TargetLanguageProfile,
    get_target_language_profile,
    normalize_lang_code,
)
from core.infra.translation.prompt_utils import (
    has_cross_line_translation_overlap,
    has_korean_lexical_negation,
    has_source_negation_omission,
)
from core.infra.translation.quantity_check import has_quantity_mismatch
from core.infra.translation.register_consistency import detect_korean_register, has_casual_register_leak
from core.infra.translation.script_bleed_ko import has_foreign_script_bleed, has_mixed_hangul_latin_bleed
from core.infra.translation.register_ja import (
    check_japanese_style_risks,
    detect_japanese_first_person,
    detect_japanese_register,
)

_STAGE_CUE_RE = re.compile(r"^\[[^\]]{1,24}\]$")
_HANGUL_SYLLABLE_RE = re.compile(r"[\uac00-\ud7af]")
_KANA_RE = re.compile(r"[\u3040-\u30ff\uff65-\uff9f]")
_HANZI_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CJK_ANY_RE = re.compile(r"[\uac00-\ud7af\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN_ALPHA_RE = re.compile(r"[A-Za-z]")
_LOWER_ENGLISH_WORD_RE = re.compile(r"\b[a-z]{3,}(?:['’][a-z]+)?\b")
_PUNCT_ONLY_RE = re.compile(r"^[\s.,?!'\"“”‘’…·—–~:;()\[\]{}/\\|<>]+$")
_BROKEN_LEADING_PERIOD_RE = re.compile(r"^\.[A-Za-zÀ-ÖØ-öø-ÿ]{2,}")
_DANGLING_EN_FRAGMENT_RE = re.compile(
    r"^(?:is|are|was|were|be|been|being|am|the|a|an|to|of|in|on|at|for|with|and|or|but)[.!?]?$",
    re.IGNORECASE,
)
_REPEATED_PHRASE_RE = re.compile(r"(.{4,24}?)(?:\s*\1){2,}", re.IGNORECASE)
_EN_SRC_NEG_IDIOM_RE = re.compile(
    r"\b(?:not\s+(?:only|just|bad|to\s+mention)|never\s+mind|no\s+matter|don['’]t\s+worry|can['’]t\s+wait)\b",
    re.IGNORECASE,
)
_EN_SRC_NEG_RE = re.compile(
    r"\b(?:not|never|don['’]t|doesn['’]t|didn['’]t|can['’]t|couldn['’]t|won['’]t|"
    r"wouldn['’]t|isn['’]t|aren['’]t|wasn['’]t|weren['’]t|haven['’]t|hasn['’]t|"
    r"hadn['’]t|ain['’]t)\b",
    re.IGNORECASE,
)
_KO_NON_NEG_IDIOM_RE = re.compile(r"(?:뿐만\s*아니라|뿐\s*아니라|어쩔\s*수\s*없이|할\s*수\s*없이|다름\s*아니라|아니나\s*다를까)")
_KO_SOURCE_NEG_CUE_RE = re.compile(
    r"(?:(?:^|\s)(?:안\s+|못\s+|아니[라뇨]?))|(?:지\s*않|지\s*못|없(?:다|어|어요|습니다|는|지|고|는데|지만)|아니다|아니야|아니에요|아닙니다|말(?:아|고|라)|절대|전혀|불가능|금지)"
)

_ALLOWED_LOWER_TECH_WORDS: frozenset[str] = frozenset(
    {
        "fps", "raw", "hdr", "sdr", "rgb", "lut", "iso", "usb", "led", "lcd", "oled",
        "ssd", "hdd", "ram", "cpu", "gpu", "npu", "api", "sdk", "app", "web", "url",
        "mac", "ios", "pro", "max", "min", "mini", "nano", "plus", "air", "beta", "alpha",
        "ver", "log", "nits", "kbps", "mbps", "gbps", "llm", "ide", "cli", "json", "yaml",
        "sql", "git", "html", "css", "saas", "cloud", "agent", "token", "chat", "slack",
        "wav", "mp3", "mp4", "mkv", "srt", "smi", "vtt", "ass", "gguf", "vad", "tts", "asr",
        "stop", "stops", "mm", "cm", "km", "kg", "ml", "hz", "khz", "mhz", "ghz",
    }
)

_STIFF_CALQUE_RE = re.compile(
    r"(?:하는\s*것입니다|되어지|할\s*수\s*있을\s*것입니다|^그것은\s+|당신들이|당신의|당신이)"
)


def _detect_universal_quality_risks(
    src: str,
    tgt: str,
    *,
    src_base: str,
    tgt_profile: TargetLanguageProfile,
    glossary_low: set[str],
    glossary_pairs: Sequence[tuple[str, str]],
) -> list[str]:
    """모든 출력 언어에 공통으로 적용되는 언어 독립적 번역 위험 신호를 탐지합니다."""
    risks: list[str] = []
    tgt_base = tgt_profile.code

    if _PUNCT_ONLY_RE.match(tgt):
        risks.append("empty_text")
        return risks

    # 1) 원문 그대로 복사 (라틴 다어절 또는 4자 이상 CJK)
    if src_base != tgt_base:
        is_latin_copy = tgt.lower() == src.lower() and len(src.split()) >= 3 and bool(_LATIN_ALPHA_RE.search(src))
        is_cjk_copy = tgt == src and len(re.sub(r"\s+", "", src)) >= 4 and bool(_CJK_ANY_RE.search(src))
        if (is_latin_copy or is_cjk_copy) and src.lower() not in glossary_low:
            risks.append("source_copy")

    # 2) 동일 구절 3회 이상 반복 폭주
    compact_tgt = re.sub(r"\s+", " ", tgt).strip()
    if len(compact_tgt) >= 12 and _REPEATED_PHRASE_RE.search(compact_tgt):
        risks.append("repetitive_text")

    # 3) 목표 언어에서 허용되지 않는 타 문자계 잔존
    if tgt_base == "ko":
        if _KANA_RE.search(tgt) or _HANZI_RE.search(tgt):
            risks.append("untranslated_cjk")
        elif has_foreign_script_bleed(tgt):
            risks.append("foreign_script_bleed")
    elif tgt_profile.forbidden_script_re is not None and tgt_profile.forbidden_script_re.search(tgt):
        risks.append("foreign_script_bleed")

    # 4) 원문 대비 극단적 누락/축약 또는 과대 팽창
    compact_len = len(re.sub(r"\s+", "", tgt))
    src_compact = len(re.sub(r"\s+", "", src))
    src_words = src.split()
    src_is_cjk = src_base in {"ja", "zh", "ko"} or (src_base == "auto" and bool(_CJK_ANY_RE.search(src)))
    if tgt_base == "ko":
        ko_chars = len(_HANGUL_SYLLABLE_RE.findall(tgt))
        if not src_is_cjk and _LATIN_ALPHA_RE.search(src):
            if len(src) >= 34 and len(src_words) >= 6 and ko_chars <= max(4, int(len(src) * 0.16)):
                risks.append("truncated_meaning")
            elif len(src) <= 18 and len(src_words) <= 4 and compact_len >= 34:
                risks.append("overexpanded_text")
        elif src_is_cjk and src_compact >= 14 and ko_chars <= max(3, int(src_compact * 0.30)):
            risks.append("truncated_meaning")
    else:
        if not src_is_cjk and _LATIN_ALPHA_RE.search(src):
            min_len = max(4, int(len(src) * (0.14 if tgt_profile.is_cjk else 0.24)))
            if len(src) >= 34 and len(src_words) >= 6 and compact_len <= min_len:
                risks.append("truncated_meaning")
            elif len(src) <= 18 and len(src_words) <= 4 and compact_len >= (34 if tgt_profile.is_cjk else 76):
                risks.append("overexpanded_text")
        elif src_is_cjk:
            min_len = max(3, int(src_compact * (0.28 if tgt_profile.is_cjk else 0.42)))
            if src_compact >= 14 and compact_len <= min_len:
                risks.append("truncated_meaning")
            elif src_compact <= 8 and compact_len >= (32 if tgt_profile.is_cjk else 68):
                risks.append("overexpanded_text")

    # 5) 원문 명확한 부정어 누락 (전 언어 쌍 공통)
    if src_base == "en" and tgt_base == "ko":
        if has_source_negation_omission(src, tgt):
            risks.append("missing_negation")
    elif src_base != tgt_base and tgt_profile.negation_cue_re is not None:
        src_profile = get_target_language_profile(src_base)
        has_src_neg = False
        if src_base == "ko":
            cleaned_ko = _KO_NON_NEG_IDIOM_RE.sub(" ", src)
            has_src_neg = bool(_KO_SOURCE_NEG_CUE_RE.search(cleaned_ko))
        elif src_base == "en":
            if len(src_words) >= 6:
                has_src_neg = bool(_EN_SRC_NEG_RE.search(_EN_SRC_NEG_IDIOM_RE.sub(" ", src)))
        elif src_profile.negation_cue_re is not None and src_compact >= 8:
            has_src_neg = bool(src_profile.negation_cue_re.search(src))
        if has_src_neg and not tgt_profile.negation_cue_re.search(tgt):
            risks.append("missing_negation")

    # 6) 수량/시간 단위 불일치
    if has_quantity_mismatch(src, tgt, src_base, tgt_base):
        risks.append("quantity_mismatch")

    # 7) 활성 용어 원장·용어집 쌍 이탈 탐지
    if glossary_pairs:
        src_low = src.lower()
        tgt_compact = re.sub(r"\s+", "", tgt).lower()
        for g_src, g_tgt in glossary_pairs:
            src_k = str(g_src or "").strip().lower()
            tgt_v = str(g_tgt or "").strip()
            if not src_k or not tgt_v:
                continue
            if re.search(r"[a-z]", src_k):
                if not re.search(rf"(?<!\w){re.escape(src_k)}(?:s|es)?(?!\w)", src_low):
                    continue
            elif src_k not in src_low:
                continue
            parts = [re.sub(r"\s+", "", p).lower() for p in re.split(r"[\s·/]+", tgt_v) if len(p.strip()) >= 2]
            full_compact = re.sub(r"\s+", "", tgt_v).lower()
            if parts and not all(part in tgt_compact for part in parts) and full_compact not in tgt_compact:
                risks.append("glossary_drift")
                break

    return risks


def _detect_korean_specific_risks(
    src: str,
    tgt: str,
    *,
    src_base: str,
    expected_register: Optional[str],
    glossary_low: set[str],
) -> list[str]:
    """한국어 출력에 특화된 미번역 영단어·혼합문자·직역투·말투(존댓말/반말) 위험 신호를 탐지합니다."""
    risks: list[str] = []
    if has_mixed_hangul_latin_bleed(tgt, target_lang="ko"):
        risks.append("mixed_script_bleed")
    if not _KANA_RE.search(tgt) and not _HANZI_RE.search(tgt):
        stray_en = [
            tok
            for tok in _LOWER_ENGLISH_WORD_RE.findall(tgt)
            if tok not in _ALLOWED_LOWER_TECH_WORDS and tok not in glossary_low
        ]
        if len(stray_en) >= 2:
            risks.append("untranslated_english")

    if _STIFF_CALQUE_RE.search(tgt):
        if expected_register == "casual" or "당신" not in tgt:
            risks.append("stiff_calque")

    exp = (expected_register or "").strip().lower()
    if exp in {"casual", "polite"}:
        actual = detect_korean_register(tgt)
        if actual is not None and actual != exp:
            risks.append("register_mismatch")
        elif exp == "casual" and has_casual_register_leak(tgt, source_text=src, source_lang=src_base):
            risks.append("register_mismatch")
    return risks


def _detect_latin_specific_risks(src: str, tgt: str) -> list[str]:
    """영어·유럽어 출력에서 절단된 선두 마침표(`.post`)나 고립 기능어 단편(`is.`)을 탐지합니다."""
    risks: list[str] = []
    if _BROKEN_LEADING_PERIOD_RE.match(tgt):
        risks.append("broken_fragment")
    elif _DANGLING_EN_FRAGMENT_RE.match(tgt) and len(re.sub(r"\s+", "", src)) >= 8:
        risks.append("broken_fragment")
    return risks


def detect_translation_quality_risks(
    source_text: str,
    translated_text: str,
    *,
    source_lang: str = "en",
    target_lang: str = "ko",
    expected_register: Optional[str] = None,
    expected_pronoun: Optional[str] = None,
    glossary_terms: Iterable[str] = (),
    glossary_pairs: Sequence[tuple[str, str]] = (),
) -> list[str]:
    """번역문에서 2차 선별 검수가 필요한 품질 위험 신호 목록을 반환합니다(공통 + 언어별 특화)."""
    src = str(source_text or "").strip()
    tgt = str(translated_text or "").strip()
    if not src or not tgt or _STAGE_CUE_RE.match(src) or _STAGE_CUE_RE.match(tgt):
        return []

    tgt_profile = get_target_language_profile(target_lang)
    src_base = normalize_lang_code(source_lang, default="en")
    if src_base == tgt_profile.code:
        return []

    glossary_low = {str(g or "").strip().lower() for g in glossary_terms if str(g or "").strip()}
    risks = _detect_universal_quality_risks(
        src,
        tgt,
        src_base=src_base,
        tgt_profile=tgt_profile,
        glossary_low=glossary_low,
        glossary_pairs=glossary_pairs,
    )

    if tgt_profile.register_strategy == "korean_speech_level":
        risks.extend(
            _detect_korean_specific_risks(
                src,
                tgt,
                src_base=src_base,
                expected_register=expected_register,
                glossary_low=glossary_low,
            )
        )
    elif tgt_profile.register_strategy == "japanese_honorific_pronoun":
        risks.extend(
            check_japanese_style_risks(
                tgt,
                expected_register=expected_register,
                expected_pronoun=expected_pronoun,
            )
        )
    elif not tgt_profile.is_cjk:
        risks.extend(_detect_latin_specific_risks(src, tgt))

    return list(dict.fromkeys(risks))


def score_translation_candidate(
    source_text: str,
    candidate: str,
    *,
    all_candidates: Sequence[str] = (),
    source_lang: str = "en",
    target_lang: str = "ko",
    expected_register: Optional[str] = None,
    expected_pronoun: Optional[str] = None,
    glossary_terms: Iterable[str] = (),
    glossary_pairs: Sequence[tuple[str, str]] = (),
    neighbor_pairs: Sequence[tuple[str, str]] = (),
) -> tuple[float, list[str]]:
    """단일 번역 후보의 Reference-Free 종합 품질 점수와 잔여 위험 목록을 계산합니다."""
    risks = detect_translation_quality_risks(
        source_text,
        candidate,
        source_lang=source_lang,
        target_lang=target_lang,
        expected_register=expected_register,
        expected_pronoun=expected_pronoun,
        glossary_terms=glossary_terms,
        glossary_pairs=glossary_pairs,
    )
    score = -3.0 * len(risks)
    if "quantity_mismatch" in risks:
        score -= 8.0
    if "untranslated_cjk" in risks or "foreign_script_bleed" in risks or "mixed_script_bleed" in risks:
        score -= 8.0
    if "broken_fragment" in risks or "empty_text" in risks:
        score -= 7.0
    if "pronoun_drift" in risks:
        score -= 3.5
    if neighbor_pairs and any(
        has_cross_line_translation_overlap(source_text, candidate, n_src, n_tgt)
        for n_src, n_tgt in neighbor_pairs
        if n_src and n_tgt
    ):
        risks = [*risks, "neighbor_duplicate"]
        score -= 6.5

    tgt_profile = get_target_language_profile(target_lang)
    exp = (expected_register or "").strip().lower()
    if tgt_profile.register_strategy == "korean_speech_level" and exp in {"casual", "polite"}:
        actual = detect_korean_register(candidate)
        if actual == exp:
            score += 1.2
        elif actual is None:
            score += 0.2
    elif tgt_profile.register_strategy == "japanese_honorific_pronoun":
        if exp in {"casual", "polite"}:
            actual_ja = detect_japanese_register(candidate)
            if actual_ja == exp:
                score += 1.2
            elif actual_ja is None:
                score += 0.2
        exp_pron = (expected_pronoun or "").strip().lower()
        if exp_pron and detect_japanese_first_person(candidate) == exp_pron:
            score += 0.8

    src_clean = str(source_text or "").strip()
    cand_compact = re.sub(r"\s+", "", str(candidate or "").strip())
    if src_clean and cand_compact:
        ratio = len(cand_compact) / float(max(1, len(src_clean)))
        src_base = normalize_lang_code(source_lang, default="en")
        src_is_cjk = src_base in {"ja", "zh", "ko"}
        lo, hi = tgt_profile.cjk_ratio_bounds if src_is_cjk else tgt_profile.latin_ratio_bounds
        if lo <= ratio <= hi:
            score += 0.6

    # 경량 MBR 유사도 보너스: 다른 후보들과 의미/어휘 합의도가 높을수록 가점
    peers = [re.sub(r"\s+", " ", str(c or "").strip()) for c in all_candidates if str(c or "").strip()]
    cand_norm = re.sub(r"\s+", " ", str(candidate or "").strip())
    if len(peers) >= 2 and cand_norm:
        sims = [
            SequenceMatcher(None, cand_norm, peer).ratio()
            for peer in peers
            if peer != cand_norm
        ]
        exact_dups = sum(1 for peer in peers if peer == cand_norm) - 1
        if exact_dups > 0:
            sims.extend([1.0] * exact_dups)
        if sims:
            score += 0.5 * (sum(sims) / float(len(sims)))

    return round(score, 4), risks


def select_best_translation_candidate(
    source_text: str,
    candidates: Sequence[str],
    *,
    source_lang: str = "en",
    target_lang: str = "ko",
    expected_register: Optional[str] = None,
    expected_pronoun: Optional[str] = None,
    glossary_terms: Iterable[str] = (),
    glossary_pairs: Sequence[tuple[str, str]] = (),
    neighbor_pairs: Sequence[tuple[str, str]] = (),
) -> str:
    """여러 번역 후보 중 MBR+QualityGate 종합 점수가 가장 높은 최적 번역문을 선택합니다."""
    valid = [str(c or "").strip() for c in candidates if str(c or "").strip()]
    if not valid:
        return ""
    if len(valid) == 1:
        return valid[0]

    best_text = valid[0]
    best_score = float("-inf")
    seen: set[str] = set()
    for cand in valid:
        if cand in seen:
            continue
        seen.add(cand)
        sc, _ = score_translation_candidate(
            source_text,
            cand,
            all_candidates=valid,
            source_lang=source_lang,
            target_lang=target_lang,
            expected_register=expected_register,
            expected_pronoun=expected_pronoun,
            glossary_terms=glossary_terms,
            glossary_pairs=glossary_pairs,
            neighbor_pairs=neighbor_pairs,
        )
        if sc > best_score:
            best_score = sc
            best_text = cand
    return best_text


_CONDENSE_QUALIFIER_SPECS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "specific",
        re.compile(r"\bspecific(?:ally)?\b", re.IGNORECASE),
        re.compile(r"(?:구체|특정|정확|콕\s*집|세부|딱\s*정|별도)"),
    ),
    (
        "only",
        re.compile(r"\b(?:only|solely|merely)\b", re.IGNORECASE),
        re.compile(r"(?:만(?:\b|[^들])|뿐|오직|단지|딱\b|유일|한정|전용|단\s)"),
    ),
    (
        "at_least",
        re.compile(r"\bat\s+least\b", re.IGNORECASE),
        re.compile(r"(?:적어도|최소|아무리|그나마|이상|넘게|일단)"),
    ),
    (
        "unless_except",
        re.compile(r"\b(?:unless|except(?:\s+for)?)\b", re.IGNORECASE),
        re.compile(r"(?:않으면|않는\s*한|제외|말고|아니면|빼고|외에|않고서|없이는)"),
    ),
    (
        "temporal_order",
        re.compile(r"\b(?:until|before|after)\b", re.IGNORECASE),
        re.compile(r"(?:까지|전|후|뒤|다음|이후|먼저|나중|아직)"),
    ),
)
_CUMULATIVE_NOT_ONLY_RE = re.compile(r"\b(?:not|never)\s+only\b", re.IGNORECASE)
_STANDALONE_ONLY_RE = re.compile(r"\b(?:solely|merely)\b|(?<!not\s)(?<!never\s)\bonly\b", re.IGNORECASE)
_KO_NEGATION_RE = re.compile(
    r"(?:안(?:\s|돼|되|될|됐|한|할|해|겠|나|니)|못(?:\s|해|하|할|했|한|될|돼)|않|말[라아]|없|아닌|아니|절대|불가|금지)"
)
_KO_QUESTION_RE = re.compile(r"(?:\?$|까[.?!]?$|나요[.?!]?$|가요[.?!]?$|는지[.?!]?$)")
_BEFORE_EN_RE = re.compile(r"\b(?:before|prior\s+to)\b", re.IGNORECASE)
_AFTER_EN_RE = re.compile(r"\b(?:after|following)\b", re.IGNORECASE)
_KO_BEFORE_RE = re.compile(r"(?:전에|이전|먼저|앞서|앞선)")
_KO_AFTER_RE = re.compile(r"(?:후에|이후|뒤에|다음|나중)")


def detect_condense_semantic_risks(
    source_text: str,
    current_text: str,
    candidate_text: str,
    *,
    source_lang: str = "en",
    target_lang: str = "ko",
) -> list[str]:
    """더빙 축약 후보가 기존 번역 대비 핵심 한정·조건·부정·시간·문장 기능을 손실했는지 보수적으로 점검합니다."""
    src = str(source_text or "").strip()
    cur = str(current_text or "").strip()
    cand = str(candidate_text or "").strip()
    if not src or not cur or not cand:
        return []

    tgt_base = (target_lang or "ko").split("-")[0].strip().lower()
    if tgt_base != "ko":
        return []

    risks: list[str] = []
    src_base = (source_lang or "").split("-")[0].strip().lower()
    if src_base not in {"ja", "zh"}:
        for key, src_pat, ko_pat in _CONDENSE_QUALIFIER_SPECS:
            if key == "only" and _CUMULATIVE_NOT_ONLY_RE.search(src) and not _STANDALONE_ONLY_RE.search(src):
                continue
            if src_pat.search(src) and ko_pat.search(cur) and not ko_pat.search(cand):
                risks.append(f"missing_qualifier_{key}")
        if (
            (_BEFORE_EN_RE.search(src) and _KO_BEFORE_RE.search(cur) and not _KO_BEFORE_RE.search(cand) and _KO_AFTER_RE.search(cand))
            or (_AFTER_EN_RE.search(src) and _KO_AFTER_RE.search(cur) and not _KO_AFTER_RE.search(cand) and _KO_BEFORE_RE.search(cand))
        ):
            risks.append("temporal_order_mismatch")

    # 기존 번역의 부정 의미가 축약본에서 사라진 경우 차단 ("뿐만 아니라" 관용 접속은 부정어에서 제외)
    cur_neg_check = re.sub(r"뿐(?:만)?\s*아니라", " ", cur)
    cand_neg_check = re.sub(r"뿐(?:만)?\s*아니라", " ", cand)
    cur_has_negation = bool(_KO_NEGATION_RE.search(cur_neg_check)) or has_korean_lexical_negation(cur_neg_check)
    cand_has_negation = bool(_KO_NEGATION_RE.search(cand_neg_check)) or has_korean_lexical_negation(cand_neg_check)
    if cur_has_negation and not cand_has_negation:
        risks.append("negation_omission_condense")

    # 원문·기존 번역이 모두 질문형인데 축약본이 평서형으로 바뀐 경우 차단
    if src.rstrip().endswith("?") and _KO_QUESTION_RE.search(cur) and not _KO_QUESTION_RE.search(cand):
        risks.append("sentence_type_mismatch")

    return risks
