"""자막 번역 품질 위험 탐지기(Selective Quality Gate) 및 다중 후보 재순위화(MBR-Lite Reranker).

경량 로컬 LLM(E2B / 9B / 12B)의 단일 패스 번역에서 직역투·미번역·어조 이탈·길이 이상 등
고위험 대사만 O(1) 비용으로 선별한 뒤, 선별된 문장에 한해 2차 검수 및 다중 후보
재순위화를 적용해 실시간 속도 손실을 최소화하면서 치명적 오역을 자동으로 구제합니다.
"""

from __future__ import annotations

from difflib import SequenceMatcher
import re
from typing import Iterable, Optional, Sequence

from core.infra.translation.prompt_utils import (
    has_cross_line_translation_overlap,
    has_source_negation_omission,
)
from core.infra.translation.quantity_check import has_quantity_mismatch
from core.infra.translation.register_consistency import detect_korean_register, has_casual_register_leak

_STAGE_CUE_RE = re.compile(r"^\[[^\]]{1,24}\]$")
_HANGUL_SYLLABLE_RE = re.compile(r"[\uac00-\ud7af]")
_KANA_RE = re.compile(r"[\u3040-\u30ff\uff65-\uff9f]")
_HANZI_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN_ALPHA_RE = re.compile(r"[A-Za-z]")
_LOWER_ENGLISH_WORD_RE = re.compile(r"\b[a-z]{3,}(?:['’][a-z]+)?\b")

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


def detect_translation_quality_risks(
    source_text: str,
    translated_text: str,
    *,
    source_lang: str = "en",
    target_lang: str = "ko",
    expected_register: Optional[str] = None,
    glossary_terms: Iterable[str] = (),
    glossary_pairs: Sequence[tuple[str, str]] = (),
) -> list[str]:
    """번역문에서 2차 선별 검수가 필요한 품질 위험 신호 목록을 반환합니다(정상일 시 빈 리스트)."""
    src = str(source_text or "").strip()
    tgt = str(translated_text or "").strip()
    if not src or not tgt or _STAGE_CUE_RE.match(src) or _STAGE_CUE_RE.match(tgt):
        return []
    tgt_base = (target_lang or "ko").split("-")[0].strip().lower()
    if tgt_base != "ko":
        return []

    src_base = (source_lang or "").split("-")[0].strip().lower()
    if src_base == "ko":
        return []

    risks: list[str] = []
    # 1) 원문 그대로 복사
    if tgt.lower() == src.lower() and len(src.split()) >= 3 and _LATIN_ALPHA_RE.search(src):
        risks.append("source_copy")

    # 2) 일본어 가나·한자 또는 다수의 소문자 영단어 미번역 잔존
    if _KANA_RE.search(tgt) or _HANZI_RE.search(tgt):
        risks.append("untranslated_cjk")
    else:
        glossary_low = {str(g or "").strip().lower() for g in glossary_terms if str(g or "").strip()}
        stray_en = [
            tok
            for tok in _LOWER_ENGLISH_WORD_RE.findall(tgt)
            if tok not in _ALLOWED_LOWER_TECH_WORDS and tok not in glossary_low
        ]
        if len(stray_en) >= 2:
            risks.append("untranslated_english")

    # 3) 원문 대비 극단적 누락/축약 또는 과대 팽창
    ko_chars = len(_HANGUL_SYLLABLE_RE.findall(tgt))
    compact_len = len(re.sub(r"\s+", "", tgt))
    src_words = src.split()
    if src_base not in {"ja", "zh"} and _LATIN_ALPHA_RE.search(src):
        if len(src) >= 34 and len(src_words) >= 6 and ko_chars <= max(4, int(len(src) * 0.16)):
            risks.append("truncated_meaning")
        elif len(src) <= 18 and len(src_words) <= 4 and compact_len >= 34:
            risks.append("overexpanded_text")
    elif src_base in {"ja", "zh"}:
        src_compact = len(re.sub(r"\s+", "", src))
        if src_compact >= 14 and ko_chars <= max(3, int(src_compact * 0.30)):
            risks.append("truncated_meaning")

    # 4) 대표 직역투/어색한 대명사 잔존
    if _STIFF_CALQUE_RE.search(tgt):
        if expected_register == "casual" or "당신" not in tgt:
            risks.append("stiff_calque")

    # 5) 기대 어조(반말/해요체) 충돌
    exp = (expected_register or "").strip().lower()
    if exp in {"casual", "polite"}:
        actual = detect_korean_register(tgt)
        if actual is not None and actual != exp:
            risks.append("register_mismatch")
        elif exp == "casual" and has_casual_register_leak(tgt, source_text=src, source_lang=src_base):
            risks.append("register_mismatch")

    # 6) 원문 명확한 부정어가 한국어 번역에서 통째로 누락된 경우
    if src_base not in {"ja", "zh"} and has_source_negation_omission(src, tgt):
        risks.append("missing_negation")

    if has_quantity_mismatch(src, tgt, src_base):
        risks.append("quantity_mismatch")

    # 7) 활성 용어 원장·용어집 쌍이 원문에 존재하는데 약정된 한국어 핵심어가 누락/이탈한 경우 탐지
    if glossary_pairs:
        src_low = src.lower()
        tgt_compact = re.sub(r"\s+", "", tgt)
        for g_src, g_ko in glossary_pairs:
            src_k = str(g_src or "").strip().lower()
            ko_v = str(g_ko or "").strip()
            if not src_k or not ko_v:
                continue
            if not re.search(rf"(?<!\w){re.escape(src_k)}(?:s|es)?(?!\w)", src_low):
                continue
            ko_parts = [re.sub(r"\s+", "", p) for p in re.split(r"[\s·/]+", ko_v) if len(p.strip()) >= 2]
            if ko_parts and not all(part in tgt_compact for part in ko_parts) and re.sub(r"\s+", "", ko_v) not in tgt_compact:
                risks.append("glossary_drift")
                break

    return risks


def score_translation_candidate(
    source_text: str,
    candidate: str,
    *,
    all_candidates: Sequence[str] = (),
    source_lang: str = "en",
    target_lang: str = "ko",
    expected_register: Optional[str] = None,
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
        glossary_terms=glossary_terms,
        glossary_pairs=glossary_pairs,
    )
    score = -3.0 * len(risks)
    if "quantity_mismatch" in risks:
        score -= 8.0
    if "untranslated_cjk" in risks:
        # 일본어 가나·한자 혼입('바レル' 등)은 어떤 경미한 문체 감점보다도 최우선 배제
        score -= 8.0
    if neighbor_pairs and any(
        has_cross_line_translation_overlap(source_text, candidate, n_src, n_tgt)
        for n_src, n_tgt in neighbor_pairs
        if n_src and n_tgt
    ):
        risks = [*risks, "neighbor_duplicate"]
        score -= 6.5

    exp = (expected_register or "").strip().lower()
    if exp in {"casual", "polite"}:
        actual = detect_korean_register(candidate)
        if actual == exp:
            score += 1.2
        elif actual is None:
            score += 0.2

    src_clean = str(source_text or "").strip()
    cand_compact = re.sub(r"\s+", "", str(candidate or "").strip())
    if src_clean and cand_compact:
        ratio = len(cand_compact) / float(max(1, len(src_clean)))
        src_base = (source_lang or "").split("-")[0].strip().lower()
        if src_base not in {"ja", "zh"}:
            if 0.30 <= ratio <= 1.25:
                score += 0.6
        else:
            if 0.55 <= ratio <= 1.65:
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
        # 동일 후보가 여러 번 등장한 경우 자체 일치도(1.0) 반영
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
    if _KO_NEGATION_RE.search(cur_neg_check) and not _KO_NEGATION_RE.search(cand):
        risks.append("negation_omission_condense")

    # 원문·기존 번역이 모두 질문형인데 축약본이 평서형으로 바뀐 경우 차단
    if src.rstrip().endswith("?") and _KO_QUESTION_RE.search(cur) and not _KO_QUESTION_RE.search(cand):
        risks.append("sentence_type_mismatch")

    return risks
