"""세션 단위 동적 용어 원장(STRA-MT Terminology Ledger) 유틸리티.

번역 청크가 진행되면서 반복 등장하는 고유명사·복합명사·도메인 핵심어의 한국어 번역 표현을
추가 LLM 추론 없이 결정적으로 추적·잠금하여, 초반 청크('평범한 물질')와 후반 청크('일반 물질') 간
어휘 표류(Terminology Drift)를 방지합니다.

우선순위: 사용자 사전/수동 용어집 > AI 자동 추출 용어집 > 세션 동적 용어 원장
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import threading
from typing import Iterable, Optional, Sequence

from core.infra.translation.prompt_utils import normalize_glossary

# 문두 일반어·대명사·접속부사가 고유명사 후보로 오인되지 않도록 제외
_CAP_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "a", "an", "and", "but", "or", "for", "nor", "so", "yet",
        "in", "on", "at", "to", "from", "with", "by", "of", "as", "into",
        "if", "when", "while", "even", "though", "although", "because", "since",
        "this", "that", "these", "those", "it", "its", "they", "their", "them",
        "we", "our", "you", "your", "he", "his", "she", "her", "i", "my",
        "here", "there", "now", "then", "still", "always", "never", "once",
        "every", "each", "many", "most", "some", "any", "all", "no", "not",
        "what", "which", "who", "how", "why", "where", "wait", "well", "okay",
        "yes", "yeah", "actually", "basically", "literally", "however", "yet",
    }
)

_EN_STOPWORDS: frozenset[str] = _CAP_STOPWORDS | frozenset(
    {
        "is", "are", "was", "were", "be", "been", "being", "am",
        "have", "has", "had", "do", "does", "did", "can", "could",
        "will", "would", "shall", "should", "may", "might", "must",
        "make", "made", "get", "got", "go", "going", "know", "see",
        "look", "looks", "keep", "let", "turn", "put", "take", "very",
        "just", "only", "also", "more", "than", "far", "around", "about",
    }
)

_KO_STOPWORDS: frozenset[str] = frozenset(
    {
        "우리", "모든", "지금", "정말", "진짜", "아주", "항상", "결코", "여전히",
        "아직", "하지만", "그리고", "그런데", "그래서", "만약", "그냥", "조금",
        "살짝", "바로", "먼저", "다음", "같은", "이런", "저런", "그런",
        "있는", "없는", "하는", "되는", "한번", "여기", "거기", "저기",
        "거대한", "엄청난", "수많은", "다양한", "새로운", "중요한", "특별한",
        "완벽한", "작은", "높은", "낮은", "자신의", "이것", "그것", "저것",
    }
)

_KO_TRAIL_PARTICLE_RE = re.compile(
    r"(?:에서는|에서의|에서도|으로는|으로|에서|에게|한테|보다|까지|부터|처럼|마저|조차|"
    r"은|는|이|가|을|를|의|에|로|와|과|도|만|야|이야|죠|요)$"
)

_TITLECASE_MULTI_RE = re.compile(r"\b([A-Z][a-zA-Z0-9\-]+(?:\s+[A-Z][a-zA-Z0-9\-]+){1,2})\b")
_MIDSENT_CAP_RE = re.compile(r"(?<=[,;:\s\"'—-])([A-Z][a-zA-Z0-9]{2,}(?:-[A-Za-z0-9]+)?)\b")
_WORD_SEQ_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9\-]{2,}\b")
_HYPHEN_COMPOUND_RE = re.compile(r"\b[A-Za-z]{2,}-[A-Za-z0-9]{2,}(?:-[A-Za-z0-9]+)?\b")
_KO_TOKEN_RE = re.compile(r"[가-힣A-Za-z0-9]+")


def _strip_ko_particles(token: str) -> str:
    clean = token.strip()
    if len(clean) <= 2:
        return clean
    stripped = _KO_TRAIL_PARTICLE_RE.sub("", clean)
    return stripped if len(stripped) >= 2 else clean


def _normalize_term_key(term: str) -> str:
    return " ".join(str(term or "").split()).strip().lower()


def _extract_source_term_candidates(text: str) -> list[tuple[str, bool]]:
    """원문 한 줄에서 `(후보 원어 용어, 고유명사/복합어 우선 여부)` 목록을 추출합니다."""
    src = str(text or "").strip()
    if not src:
        return []
    out: list[tuple[str, bool]] = []
    seen: set[str] = set()

    def _add(term: str, priority: bool) -> None:
        clean = " ".join(term.split()).strip(".,?!:;\"'()[]{}")
        low = clean.lower()
        if not clean or len(clean) < 4 or low in seen or low in _EN_STOPWORDS:
            return
        words = [w.lower() for w in clean.split()]
        if all(w in _EN_STOPWORDS for w in words):
            return
        seen.add(low)
        out.append((clean, priority))

    # 1) 다단어 TitleCase 고유명사/개념 (예: Dark Halo, Milky Way)
    for m in _TITLECASE_MULTI_RE.finditer(src):
        phrase = m.group(1).strip()
        words = phrase.split()
        # 문두 첫 단어가 일반 불용어("Every ..."? no, second word must also be capitalized)
        if words[0].lower() in _CAP_STOPWORDS and len(words) == 2:
            # 예: "The Milky" 방지 - 두 번째 단어 포함 2어절이 모두 비불용어일 때만 유지
            continue
        _add(phrase, True)

    # 2) 하이픈 결합 기술·개념어 (예: full-frame, context-aware)
    for m in _HYPHEN_COMPOUND_RE.finditer(src):
        _add(m.group(0), True)

    # 3) 문장 중간 대문자 고유어 (예: VRAM, ISO, Rust, Galaxy 등 - 이미 다단어 고유명사에 포함된 서브토큰 제외)
    multi_prio_words = {
        w.lower()
        for term, p in out
        if p and " " in term
        for w in term.split()
    }
    for m in _MIDSENT_CAP_RE.finditer(src):
        tok = m.group(1)
        if tok.lower() not in _CAP_STOPWORDS and tok.lower() not in multi_prio_words:
            _add(tok, True)

    # 4) 의미 있는 영문 명사/형용사 바이그램 (예: normal matter, fast lens, dark matter)
    words_in_order = [m.group(0) for m in _WORD_SEQ_RE.finditer(src)]
    for i in range(len(words_in_order) - 1):
        w1, w2 = words_in_order[i], words_in_order[i + 1]
        if w1.lower() in _EN_STOPWORDS or w2.lower() in _EN_STOPWORDS:
            continue
        if len(w1) < 3 or len(w2) < 4:
            continue
        _add(f"{w1} {w2}", False)

    return out


_KO_STRICT_PARTICLE_RE = re.compile(
    r"(?:에서는|에서의|에서도|으로는|에서|에게|한테|보다|까지|부터|처럼|마저|조차|"
    r"은|는|이|가|을|를|의|와|과|야|이야|죠|요)$"
)


def _token_forms(raw_tok: str) -> list[str]:
    clean = raw_tok.strip()
    if not clean or clean in _KO_STOPWORDS or not re.search(r"[가-힣]", clean):
        return []
    forms: list[str] = []
    # 1) 명백한 조사 제거 우선 ('을/를/은/는/이/가/의/에서/까지...')
    strict = _KO_STRICT_PARTICLE_RE.sub("", clean) if len(clean) >= 3 else clean
    if len(strict) >= 2 and strict not in _KO_STOPWORDS:
        forms.append(strict)
    # 2) 원형 토큰도 병행 보존해 '헤일로'(로 끝나는 외래어/명사)가 '헤일로를'의 strict('헤일로')와 정확히 교차 일치하게 함
    if clean != strict and len(clean) >= 2 and clean not in _KO_STOPWORDS:
        forms.append(clean)
    # 3) 보조적 부사격 '으로/로/에/도/만' 제거 형태도 추가 후보로 허용
    soft = _KO_TRAIL_PARTICLE_RE.sub("", clean) if len(clean) >= 3 else clean
    if len(soft) >= 2 and soft not in _KO_STOPWORDS and soft not in forms:
        forms.append(soft)
    return forms


def _extract_ko_ngrams(ko_text: str) -> list[str]:
    """한국어 문장에서 원형·조사제거 1~2어절 의미 명사/구 후보를 추출합니다."""
    tok_variants: list[list[str]] = []
    for raw_tok in _KO_TOKEN_RE.findall(str(ko_text or "")):
        forms = _token_forms(raw_tok)
        if forms:
            tok_variants.append(forms)
    if not tok_variants:
        return []
    candidates: list[str] = []
    # 2어절 복합명사 우선 (예: "암흑 헤일로")
    for i in range(len(tok_variants) - 1):
        for f1 in tok_variants[i]:
            for f2 in tok_variants[i + 1]:
                bigram = f"{f1} {f2}"
                if 4 <= len(bigram) <= 14:
                    candidates.append(bigram)
    # 단일 핵심 명사어절 (길이 2~8자)
    for forms in tok_variants:
        for f in forms:
            if 2 <= len(f) <= 8:
                candidates.append(f)
    return list(dict.fromkeys(candidates))


@dataclass
class _TermObservation:
    display_term: str
    priority: bool
    samples: list[tuple[str, str]] = field(default_factory=list)


class SessionTermLedger:
    """청크 간 번역 일관성을 위해 세션 내 용어 매핑을 추적·잠금하는 스레드 안전 원장."""

    def __init__(self, *, max_locked: int = 24) -> None:
        self._lock = threading.RLock()
        self._max_locked = max(4, int(max_locked))
        self._observations: dict[str, _TermObservation] = {}
        self._locked: dict[str, tuple[str, str]] = {}  # low_key -> (canonical_src, ko_term)

    def clear(self) -> None:
        with self._lock:
            self._observations.clear()
            self._locked.clear()

    def snapshot_entries(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self._locked.values())

    def observe_translated_pair_batch(
        self,
        source_lines: Sequence[str],
        translated_lines: Sequence[str],
        *,
        source_lang: str = "en",
        target_lang: str = "ko",
        existing_glossary: str = "",
    ) -> list[tuple[str, str]]:
        """완료된 `(원문, 번역문)` 배치에서 반복 용어-한국어 대역을 추출·잠금합니다."""
        tgt_low = (target_lang or "ko").strip().lower()
        if not (tgt_low in {"ko", "kor", "korean", "한국어"} or tgt_low.startswith("ko-")):
            return []
        src_low = (source_lang or "en").strip().lower()
        if src_low.startswith("ko"):
            return []

        existing_keys = {
            line.split("=", 1)[0].strip().lower()
            for line in normalize_glossary(existing_glossary).splitlines()
            if "=" in line
        }
        newly_locked: list[tuple[str, str]] = []

        with self._lock:
            for src_line, ko_line in zip(source_lines, translated_lines):
                src = str(src_line or "").strip()
                ko = str(ko_line or "").strip()
                if not src or not ko or src.lower() == ko.lower():
                    continue
                for term, is_prio in _extract_source_term_candidates(src):
                    key = _normalize_term_key(term)
                    if key in existing_keys or key in self._locked:
                        continue
                    obs = self._observations.get(key)
                    if obs is None:
                        obs = _TermObservation(display_term=term, priority=is_prio)
                        self._observations[key] = obs
                    elif is_prio and not obs.priority:
                        obs.priority = True
                        obs.display_term = term
                    if len(obs.samples) < 8:
                        obs.samples.append((src, ko))

                    # 최소 2회 이상 등장(복수 발화 교차 일치) 시 공통 한국어 핵심 구를 원장에 잠금
                    if len(obs.samples) >= 2 and len(self._locked) < self._max_locked:
                        committed_ko = self._infer_shared_korean_term(obs.samples)
                        if committed_ko:
                            pair = (obs.display_term, committed_ko)
                            self._locked[key] = pair
                            newly_locked.append(pair)
        return newly_locked

    @staticmethod
    def _infer_shared_korean_term(samples: list[tuple[str, str]]) -> str:
        """동일 원어 용어가 포함된 복수 번역문에서 공통 출현한 가장 구체적인 한국어 구를 선택합니다."""
        if len(samples) < 2:
            return ""
        # 최근·초기 발화 전반에서 각 2~14자 n-gram의 출현 문장 수 집계
        counts: dict[str, int] = {}
        for _, ko_line in samples:
            for ng in set(_extract_ko_ngrams(ko_line)):
                counts[ng] = counts.get(ng, 0) + 1
        shared = [(ng, cnt) for ng, cnt in counts.items() if cnt >= 2]
        if not shared:
            return ""
        # 동률일 경우 더 구체적인 복합명사(어절 2개 / 길이 긴 것) 우선 선택
        shared.sort(key=lambda item: (item[1], " " in item[0], len(item[0])), reverse=True)
        best_ng, best_cnt = shared[0]
        if best_cnt < 2 or len(best_ng) < 2:
            return ""
        return best_ng

    def format_glossary_for_source(
        self,
        source_lines: Iterable[str],
        *,
        existing_glossary: str = "",
        max_entries: int = 10,
    ) -> str:
        """현재 배치 원문에 등장하는 잠금 용어만 `원어=한국어` 형식으로 반환합니다."""
        norm_existing = normalize_glossary(existing_glossary)
        existing_keys = {
            line.split("=", 1)[0].strip().lower()
            for line in norm_existing.splitlines()
            if "=" in line
        }
        src_blob = " ".join(str(line or "").strip().lower() for line in source_lines if line)
        matched_lines: list[str] = []
        with self._lock:
            entries = list(self._locked.items())
        for key, (canon_src, ko_term) in entries:
            if key in existing_keys:
                continue
            if not src_blob or re.search(rf"(?<!\w){re.escape(key)}(?:s|es)?(?!\w)", src_blob):
                matched_lines.append(f"{canon_src}={ko_term}")
                if len(matched_lines) >= max_entries:
                    break
        return "\n".join(matched_lines)

    def get_matched_pairs(self, source_lines: Iterable[str]) -> list[tuple[str, str]]:
        """현재 원문에 매칭되는 잠금 용어 `(원어, 한국어)` 쌍 목록을 반환합니다."""
        src_blob = " ".join(str(line or "").strip().lower() for line in source_lines if line)
        matched: list[tuple[str, str]] = []
        with self._lock:
            entries = list(self._locked.items())
        for key, pair in entries:
            if not src_blob or re.search(rf"(?<!\w){re.escape(key)}(?:s|es)?(?!\w)", src_blob):
                matched.append(pair)
        return matched
