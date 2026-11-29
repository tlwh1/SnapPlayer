"""언어쌍별 통합 자막(Subtitle)·음성 발음(TTS) 사전 매칭·교정·핫워드·팩 관리 서비스."""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import hashlib
import json
import re
import threading
from typing import Any, Iterable, Mapping, Optional, Sequence

from core.domain.lexicon import (
    LexiconEntry,
    LexiconRepositoryInterface,
    normalize_lexicon_lang,
    parse_avoid_variants,
)
from core.infra.korean_josa import sub_with_korean_josa
from core.infra.term_pattern import build_flexible_term_regex_str

_LATIN_ALNUM_RE = re.compile(r"[A-Za-z0-9]")
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_HANGUL_RE = re.compile(r"[가-힣]")
_TERM_SPAN_TOKEN_RE = re.compile(r"[가-힣A-Za-z0-9]+")
_PROPER_PHRASE_RE = re.compile(
    r"\b(?:[A-Z][A-Za-z0-9+\-']*(?:\s+(?:[A-Z0-9][A-Za-z0-9+\-.']*|v?\d+(?:\.\d+)*)){0,2}|[A-Z]{2,}[0-9]*)\b"
)
_KO_TRAILING_JOSA_RE = re.compile(
    r"(에서|에게|으로|이야|이랑|부터|까지|처럼|보다|은|는|이|가|을|를|의|에|로|와|과|도|만|야|랑)$"
)
_KO_CHOSUNG = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_KO_JUNGSUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
_KO_JONGSUNG = ("",) + tuple("ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ")
_KO_PHONETIC_NORM: dict[str, str] = {
    "ㄲ": "ㄱ",
    "ㅋ": "ㄱ",
    "ㄸ": "ㄷ",
    "ㅌ": "ㄷ",
    "ㅃ": "ㅂ",
    "ㅍ": "ㅂ",
    "ㅆ": "ㅅ",
    "ㅉ": "ㅈ",
    "ㅊ": "ㅈ",
    "ㅐ": "ㅔ",
    "ㅒ": "ㅖ",
    "ㅘ": "ㅗㅏ",
    "ㅙ": "ㅗㅔ",
    "ㅚ": "ㅗㅣ",
    "ㅝ": "ㅜㅓ",
    "ㅞ": "ㅜㅔ",
    "ㅟ": "ㅜㅣ",
    "ㅢ": "ㅡㅣ",
}


def _decompose_korean_phonetic(text: str) -> tuple[str, str, str]:
    """한글·영숫자 어절을 (음운 자모 시퀀스, 자음·영숫자 뼈대, 숫자 시퀀스)로 정규화합니다."""
    jamo_parts: list[str] = []
    skel_parts: list[str] = []
    digit_parts: list[str] = []
    for ch in text:
        if ch.isspace():
            continue
        code = ord(ch)
        if 0xAC00 <= code <= 0xD7A3:
            idx = code - 0xAC00
            c = _KO_CHOSUNG[idx // 588]
            j = _KO_JUNGSUNG[(idx % 588) // 28]
            g = _KO_JONGSUNG[idx % 28]
            if c != "ㅇ":
                nc = _KO_PHONETIC_NORM.get(c, c)
                jamo_parts.append(nc)
                skel_parts.append(nc)
            jamo_parts.append(_KO_PHONETIC_NORM.get(j, j))
            if g:
                ng = _KO_PHONETIC_NORM.get(g, g)
                jamo_parts.append(ng)
                skel_parts.append(ng)
        else:
            low = ch.lower()
            jamo_parts.append(low)
            skel_parts.append(low)
            if ch.isdigit():
                digit_parts.append(ch)
    return "".join(jamo_parts), "".join(skel_parts), "".join(digit_parts)


def _extract_hangul_translit_variants(text: str, target_rep: str) -> list[str]:
    """원문에 사전 용어가 있으나 번역문에 오역 금지어가 비어 있을 때, 한글 음차·띄어쓰기 변형 어간을 안전하게 추출합니다."""
    target_clean = str(target_rep or "").strip()
    target_compact = re.sub(r"\s+", "", target_clean)
    target_hangul_cnt = len(_HANGUL_RE.findall(target_compact))
    if len(target_compact) < 3 or target_hangul_cnt < 2:
        return []

    t_jamo, t_skel, t_digits = _decompose_korean_phonetic(target_compact)
    if len(t_skel) < 3 and not (target_hangul_cnt >= 3 and len(t_skel) >= 2):
        return []

    tokens = list(_TERM_SPAN_TOKEN_RE.finditer(text))
    if not tokens:
        return []

    max_words = min(len(tokens), max(1, len(target_clean.split())) + 1, 4)
    matched_variants: dict[str, str] = {}
    len_tol = max(1, len(target_compact) // 5)

    for k in range(max_words, 0, -1):
        for i in range(0, len(tokens) - k + 1):
            span_toks = tokens[i : i + k]
            contiguous = True
            for idx_t in range(len(span_toks) - 1):
                gap = text[span_toks[idx_t].end() : span_toks[idx_t + 1].start()]
                if not re.fullmatch(r"\s+", gap):
                    contiguous = False
                    break
            if not contiguous:
                continue

            raw_span = text[span_toks[0].start() : span_toks[-1].end()]
            if not _HANGUL_RE.search(raw_span):
                continue
            if raw_span.strip().lower() == target_clean.lower():
                continue

            cand_compact = re.sub(r"\s+", "", raw_span)
            # 조사 제거 전 원표기 자체가 이미 목표 표기와 동일하면 교체 불필요
            if cand_compact.lower() == target_compact.lower():
                matched_variants.setdefault(raw_span.lower(), raw_span)
                continue

            m_josa = _KO_TRAILING_JOSA_RE.search(raw_span)
            raw_stem = raw_span[: m_josa.start()] if m_josa else raw_span
            stem_compact = re.sub(r"\s+", "", raw_stem) if raw_stem else ""

            candidates: list[tuple[str, str]] = []
            if m_josa and stem_compact and len(stem_compact) >= 2 and _HANGUL_RE.search(stem_compact):
                if stem_compact.lower() == target_compact.lower():
                    if raw_stem.strip().lower() != target_clean.lower():
                        matched_variants.setdefault(raw_stem.lower(), raw_stem)
                    continue
                candidates.append((raw_stem, stem_compact))
            candidates.append((raw_span, cand_compact))

            for variant_raw, variant_compact in candidates:
                if abs(len(target_compact) - len(variant_compact)) > len_tol:
                    continue
                c_jamo, c_skel, c_digits = _decompose_korean_phonetic(variant_compact)
                if t_digits != c_digits or len(c_skel) < 2:
                    continue
                first_compat = (
                    (bool(c_jamo and t_jamo) and c_jamo[0] == t_jamo[0])
                    or (bool(c_skel and t_skel) and c_skel[0] == t_skel[0])
                )
                jamo_sim = SequenceMatcher(None, t_jamo, c_jamo).ratio()
                if not first_compat and jamo_sim < 0.90:
                    continue
                skel_sim = SequenceMatcher(None, t_skel, c_skel).ratio()
                if jamo_sim >= 0.83 and skel_sim >= 0.80:
                    matched_variants.setdefault(variant_raw.lower(), variant_raw)
                    break

    return sorted(matched_variants.values(), key=len, reverse=True)
_EN_SENTENCE_STARTERS = frozenset(
    {
        "i", "we", "you", "they", "he", "she", "it",
        "the", "a", "an", "this", "that", "these", "those",
        "there", "here", "here's", "there's", "let's", "it's",
        "and", "but", "so", "or", "if", "when", "while", "where", "what", "why", "how",
        "in", "on", "at", "for", "from", "with", "about", "into", "over", "after", "before",
        "today", "now", "just", "also", "then", "first", "next", "finally",
        "try", "use", "using", "open", "check", "watch", "see", "meet", "get", "make", "take", "run",
    }
)
_KO_JOSA_PAIR_GROUPS = (
    {"은", "는"},
    {"이", "가"},
    {"을", "를"},
    {"와", "과"},
    {"로", "으로"},
    {"야", "이야"},
)


def _josa_compatible(j1: str, j2: str) -> bool:
    if not j1 or not j2:
        return False
    if j1 == j2:
        return True
    return any(j1 in grp and j2 in grp for grp in _KO_JOSA_PAIR_GROUPS)


def _build_term_pattern(term: str, *, allow_korean_josa_tail: bool = False) -> re.Pattern[str]:
    """영문/숫자 및 CJK 용어의 띄어쓰기·하이픈 변형을 포용하는 경계 안전 정규식을 컴파일합니다."""
    clean = str(term or "").strip()
    escaped = build_flexible_term_regex_str(clean)
    starts_alnum = bool(clean and _LATIN_ALNUM_RE.match(clean[0]))
    ends_alnum = bool(clean and _LATIN_ALNUM_RE.match(clean[-1]))
    starts_hangul = bool(clean and re.match(r"[가-힣]", clean[0]))

    prefix = r"(?<![A-Za-z0-9])" if starts_alnum else (r"(?<![가-힣])" if starts_hangul else "")
    if allow_korean_josa_tail:
        if ends_alnum:
            suffix = r"(?=$|[\s.,?!~·:;/()\[\]\"'“”‘’가-힣])"
        else:
            suffix = r"(?=$|[\s.,?!~·:;/()\[\]\"'“”‘’]|(?:은|는|이|가|을|를|의|에|에서|에게|로|으로|와|과|도|만|께|야|이야|랑|이랑|부터|까지|처럼|보다|마다|조차|마저|밖에))"
    else:
        suffix = r"(?![A-Za-z0-9])" if ends_alnum else ""
    flags = re.IGNORECASE if _LATIN_ALNUM_RE.search(clean) else 0
    return re.compile(f"{prefix}{escaped}{suffix}", flags)


@dataclass(frozen=True)
class _CompiledLexiconRule:
    entry: LexiconEntry
    src_pattern: re.Pattern[str]
    src_in_tgt_pattern: re.Pattern[str]
    avoid_patterns: tuple[re.Pattern[str], ...]


class LexiconService:
    """통합 자막·TTS 사전 매칭, 번역 Tier 1/2 교정, TTS 발음 맵, ASR 핫워드 및 JSON 팩 관리 서비스."""

    def __init__(self, repo: LexiconRepositoryInterface) -> None:
        self._repo = repo
        self._cache_lock = threading.RLock()
        self._compiled_cache: dict[tuple[int, str, str, str], tuple[_CompiledLexiconRule, ...]] = {}

    @property
    def repo(self) -> LexiconRepositoryInterface:
        return self._repo

    def _get_compiled_rules(
        self,
        source_lang: Optional[str],
        target_lang: Optional[str],
        *,
        media_identity: str = "",
    ) -> tuple[_CompiledLexiconRule, ...]:
        norm_src = normalize_lexicon_lang(source_lang, default="auto")
        norm_tgt = normalize_lexicon_lang(target_lang, default="ko")
        clean_media = str(media_identity or "").strip()
        ver = self._repo.version
        cache_key = (ver, norm_src, norm_tgt, clean_media)
        with self._cache_lock:
            cached = self._compiled_cache.get(cache_key)
            if cached is not None:
                return cached

        entries = self._repo.list_entries(
            source_lang=None if norm_src == "auto" else norm_src,
            target_lang=norm_tgt,
            media_identity=clean_media,
            enabled_only=True,
            limit=2000,
        )
        # 최장 일치 우선(예: 'Gemini 4' > 'Gemini'), 동일 길이는 media 스코프 > priority 우선
        entries.sort(
            key=lambda e: (
                0 if e.scope == "media" else 1,
                -len(e.source_term),
                -int(e.priority),
                int(e.id),
            )
        )
        is_ko_tgt = norm_tgt == "ko"
        compiled: list[_CompiledLexiconRule] = []
        for entry in entries:
            if not entry.source_term.strip():
                continue
            src_pat = _build_term_pattern(entry.source_term, allow_korean_josa_tail=False)
            src_in_tgt = _build_term_pattern(entry.source_term, allow_korean_josa_tail=is_ko_tgt)
            av_pats = tuple(
                _build_term_pattern(av, allow_korean_josa_tail=is_ko_tgt)
                for av in sorted(entry.avoid_variants, key=len, reverse=True)
                if av.strip() and av.strip().lower() != entry.subtitle_target.strip().lower()
            )
            compiled.append(
                _CompiledLexiconRule(
                    entry=entry,
                    src_pattern=src_pat,
                    src_in_tgt_pattern=src_in_tgt,
                    avoid_patterns=av_pats,
                )
            )
        result = tuple(compiled)
        with self._cache_lock:
            if len(self._compiled_cache) > 64:
                self._compiled_cache.clear()
            self._compiled_cache[cache_key] = result
        return result

    def extract_prompt_hints(
        self,
        lines: Iterable[str],
        *,
        source_lang: Optional[str] = "en",
        target_lang: Optional[str] = "ko",
        media_identity: str = "",
        max_entries: int = 16,
    ) -> tuple[list[str], str]:
        """현재 번역 배치 원문에 실제 등장한 사전 항목만 추출해 (힌트 목록, 부분 캐시 다이제스트)를 반환합니다."""
        line_list = [str(x or "").strip() for x in lines if str(x or "").strip()]
        if not line_list:
            return [], ""
        combined_source = " ".join(line_list)
        rules = self._get_compiled_rules(source_lang, target_lang, media_identity=media_identity)
        if not rules:
            return [], ""

        hints: list[str] = []
        sig_items: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for rule in rules:
            e = rule.entry
            term_key = e.source_term.strip().lower()
            if term_key in seen_keys:
                continue
            if not rule.src_pattern.search(combined_source):
                continue
            seen_keys.add(term_key)
            avoid_note = ""
            if e.avoid_variants:
                avoid_note = f" (NOT {', '.join(e.avoid_variants[:3])})"
            hints.append(f"{e.source_term}={e.subtitle_target}{avoid_note}")
            sig_items.append(
                {
                    "s": term_key,
                    "t": e.subtitle_target,
                    "a": list(e.avoid_variants),
                }
            )
            if len(hints) >= max_entries:
                break

        if not sig_items:
            return [], ""
        raw_sig = json.dumps(sig_items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(raw_sig.encode("utf-8")).hexdigest()[:10]
        return hints, digest

    def record_entry_hits(self, entry_ids: Sequence[int]) -> None:
        """지정한 사전 항목 ID들의 실제 적용 횟수(hit_count)를 누적 기록합니다."""
        clean_ids = [int(eid) for eid in entry_ids if int(eid) > 0]
        if not clean_ids:
            return
        try:
            self._repo.increment_hits(clean_ids)
        except Exception:
            pass

    def apply_subtitle_corrections(
        self,
        source_text: str,
        translated_text: str,
        *,
        source_lang: Optional[str] = "en",
        target_lang: Optional[str] = "ko",
        media_identity: str = "",
        record_hits: bool = True,
        changed_ids_out: Optional[list[int]] = None,
    ) -> tuple[str, list[int]]:
        """원문에 매칭된 사전 항목 기준으로 오역 금지어·미번역 원문·한글 음차 변형을 자막 표기(subtitle_target)로 교정합니다."""
        src = str(source_text or "").strip()
        tgt = str(translated_text or "").strip()
        if not src or not tgt:
            return tgt, []

        norm_tgt = normalize_lexicon_lang(target_lang, default="ko")
        is_ko_tgt = norm_tgt == "ko"
        rules = self._get_compiled_rules(source_lang, target_lang, media_identity=media_identity)
        if not rules:
            return tgt, []

        fixed = tgt
        hit_ids: list[int] = []
        matched_src_spans: list[tuple[int, int]] = []

        for rule in rules:
            src_matches = list(rule.src_pattern.finditer(src))
            if not src_matches:
                continue
            # 이미 더 긴 사전 용어(예: 'Gemini 4')가 점유한 원문 구간만 존재하는 하위 용어('Gemini')는
            # 하위 치환으로 상위 표기를 덮어쓰지 않도록 건너뜀
            has_uncovered = any(
                not any(s <= m.start() and m.end() <= e for s, e in matched_src_spans)
                for m in src_matches
            )
            if not has_uncovered:
                continue
            for m in src_matches:
                matched_src_spans.append((m.start(), m.end()))

            entry = rule.entry
            target_rep = entry.subtitle_target.strip()
            if not target_rep:
                continue
            changed = False

            # 1) 명시된 오역/금지 변형('제미니4' 등) 결정적 교정
            for av_pat in rule.avoid_patterns:
                if av_pat.search(fixed):
                    if is_ko_tgt:
                        fixed = sub_with_korean_josa(av_pat, lambda _m, rep=target_rep: rep, fixed)
                    else:
                        fixed = av_pat.sub(target_rep, fixed)
                    changed = True

            # 2) 번역문에 원어 표기('Gemini 4')가 그대로 남은 경우 지정 자막 표기('제미나이 4')로 치환
            if entry.source_term.strip().lower() != target_rep.lower() and rule.src_in_tgt_pattern.search(fixed):
                if is_ko_tgt:
                    fixed = sub_with_korean_josa(
                        rule.src_in_tgt_pattern,
                        lambda _m, rep=target_rep: rep,
                        fixed,
                    )
                else:
                    fixed = rule.src_in_tgt_pattern.sub(target_rep, fixed)
                changed = True

            # 3) 오역 금지어가 비어 있어도 한국어 번역문 속 한글 음차·띄어쓰기 변형('제미니' -> '제미나이')을 자동 보정
            if is_ko_tgt and entry.source_term.strip().lower() != target_rep.lower():
                for auto_var in _extract_hangul_translit_variants(fixed, target_rep):
                    var_pat = _build_term_pattern(auto_var, allow_korean_josa_tail=True)
                    if var_pat.search(fixed):
                        fixed = sub_with_korean_josa(
                            var_pat,
                            lambda _m, rep=target_rep: rep,
                            fixed,
                        )
                        changed = True

            if changed and changed_ids_out is not None:
                changed_ids_out.append(entry.id)

            if changed or (target_rep.lower() in fixed.lower()):
                hit_ids.append(entry.id)

        if record_hits and hit_ids:
            self.record_entry_hits(hit_ids)
        return fixed, hit_ids

    def describe_entry_ids(
        self,
        entry_ids: Sequence[int],
        *,
        source_lang: Optional[str] = "auto",
        target_lang: Optional[str] = "ko",
        media_identity: str = "",
    ) -> list[str]:
        """주어진 사전 ID 목록에 대한 사람 친화적 변경 규칙 라벨(`원문 → 자막`)을 반환합니다."""
        wanted = {int(eid) for eid in entry_ids if int(eid) > 0}
        if not wanted:
            return []
        rules = self._get_compiled_rules(source_lang, target_lang, media_identity=media_identity)
        labels: list[str] = []
        for rule in rules:
            if int(rule.entry.id) in wanted:
                src = rule.entry.source_term.strip()
                sub = rule.entry.subtitle_target.strip()
                tts = rule.entry.effective_tts_target.strip()
                if tts and tts != sub:
                    labels.append(f"{src} → {sub} (🔊 {tts})")
                else:
                    labels.append(f"{src} → {sub}")
        return labels

    def build_tts_pronunciation_map(
        self,
        *,
        target_lang: Optional[str] = "ko",
        source_lang: Optional[str] = "auto",
        media_identity: str = "",
    ) -> dict[str, str]:
        """TTS 음성 합성에 적용할 커스텀 발음 치환 사전(`원문/자막표기/오역어 -> TTS발음`)을 생성합니다."""
        rules = self._get_compiled_rules(source_lang, target_lang, media_identity=media_identity)
        if not rules:
            return {}
        out: dict[str, str] = {}
        for rule in rules:
            e = rule.entry
            spoken = e.effective_tts_target
            if not spoken:
                continue
            # 1) 자막 표기('제미나이 4') -> TTS 발음('제미나이 포') (다를 때만)
            if e.subtitle_target and e.subtitle_target.strip().lower() != spoken.lower():
                out.setdefault(e.subtitle_target.strip(), spoken)
            # 2) 원문('Gemini 4') -> TTS 발음('제미나이 포') (다를 때만)
            if e.source_term and e.source_term.strip().lower() != spoken.lower():
                out.setdefault(e.source_term.strip(), spoken)
            # 3) 오역 금지어('제미니4') -> TTS 발음('제미나이 포')
            for av in e.avoid_variants:
                if av.strip() and av.strip().lower() != spoken.lower():
                    out.setdefault(av.strip(), spoken)
        return out

    def _compile_draft_entry(
        self,
        draft_entry: Optional[Mapping[str, Any]],
        target_lang: Optional[str],
    ) -> Optional[dict[str, Any]]:
        if not isinstance(draft_entry, Mapping):
            return None
        d_src = str(draft_entry.get("source_term") or "").strip()
        d_sub = str(draft_entry.get("subtitle_target") or "").strip() or d_src
        d_tts = str(draft_entry.get("tts_target") or "").strip() or d_sub
        d_av = parse_avoid_variants(draft_entry.get("avoid_variants"))
        is_ko_tgt = normalize_lexicon_lang(target_lang, default="ko") == "ko"
        if not d_src and not d_sub and not d_tts:
            return None
        av_pats = [
            _build_term_pattern(av, allow_korean_josa_tail=is_ko_tgt)
            for av in sorted(d_av, key=len, reverse=True)
            if av.strip()
        ]
        src_pat = _build_term_pattern(d_src) if d_src else None
        src_in_tgt_pat = _build_term_pattern(d_src, allow_korean_josa_tail=is_ko_tgt) if d_src else None
        sub_in_tgt_pat = _build_term_pattern(d_sub, allow_korean_josa_tail=is_ko_tgt) if d_sub else None
        tts_extra: dict[str, str] = {}
        if d_sub and d_tts and d_sub.lower() != d_tts.lower():
            tts_extra[d_sub] = d_tts
        if d_src and d_tts and d_src.lower() != d_tts.lower():
            tts_extra[d_src] = d_tts
        for av in d_av:
            if av.lower() != d_tts.lower():
                tts_extra[av] = d_tts
        return {
            "d_src": d_src,
            "d_sub": d_sub,
            "d_tts": d_tts,
            "d_av": d_av,
            "is_ko_tgt": is_ko_tgt,
            "src_pat": src_pat,
            "src_in_tgt_pat": src_in_tgt_pat,
            "sub_in_tgt_pat": sub_in_tgt_pat,
            "av_pats": av_pats,
            "tts_extra": tts_extra,
        }

    def _apply_draft_to_text(
        self,
        src: str,
        sub_out: str,
        compiled_draft: Optional[dict[str, Any]],
    ) -> tuple[str, bool]:
        if not compiled_draft:
            return sub_out, False
        d_src = compiled_draft["d_src"]
        d_sub = compiled_draft["d_sub"]
        is_ko_tgt = compiled_draft["is_ko_tgt"]
        src_pat = compiled_draft["src_pat"]
        src_in_tgt_pat = compiled_draft["src_in_tgt_pat"]
        sub_in_tgt_pat = compiled_draft["sub_in_tgt_pat"]
        matched = False
        if src_pat is not None and src and src_pat.search(src):
            matched = True
            for av_pat in compiled_draft["av_pats"]:
                if av_pat.search(sub_out):
                    sub_out = (
                        sub_with_korean_josa(av_pat, lambda _m, rep=d_sub: rep, sub_out)
                        if is_ko_tgt
                        else av_pat.sub(d_sub, sub_out)
                    )
            if d_src.lower() != d_sub.lower() and src_in_tgt_pat is not None and src_in_tgt_pat.search(sub_out):
                sub_out = (
                    sub_with_korean_josa(src_in_tgt_pat, lambda _m, rep=d_sub: rep, sub_out)
                    if is_ko_tgt
                    else src_in_tgt_pat.sub(d_sub, sub_out)
                )
        if not matched:
            if any(av_pat.search(sub_out) for av_pat in compiled_draft["av_pats"]):
                matched = True
            elif src_in_tgt_pat is not None and src_in_tgt_pat.search(sub_out):
                matched = True
            elif sub_in_tgt_pat is not None and sub_in_tgt_pat.search(sub_out):
                matched = True
        return sub_out, matched

    def preview_transform(
        self,
        *,
        source_text: str,
        translated_text: str = "",
        source_lang: Optional[str] = "en",
        target_lang: Optional[str] = "ko",
        media_identity: str = "",
        draft_entry: Optional[dict[str, Any]] = None,
        session_segments: Optional[Sequence[Any]] = None,
    ) -> dict[str, Any]:
        """현재 사전(+ 선택적 미저장 초안)을 적용한 최종 자막 표기, TTS 발음 텍스트, 세션 영향도를 시뮬레이션합니다."""
        from core.service.tts_dubbing_service import normalize_tts_text

        norm_tgt = normalize_lexicon_lang(target_lang, default="ko")
        src = str(source_text or "").strip()
        sub_in = str(translated_text or src).strip()
        sub_out, hit_ids = self.apply_subtitle_corrections(
            src,
            sub_in,
            source_lang=source_lang,
            target_lang=norm_tgt,
            media_identity=media_identity,
            record_hits=False,
        )
        tts_map = self.build_tts_pronunciation_map(
            target_lang=norm_tgt,
            source_lang=source_lang,
            media_identity=media_identity,
        )

        # 모달/퀵 등록 바에서 입력 중인 초안(draft_entry)을 즉시 시뮬레이션 반영
        compiled_draft = self._compile_draft_entry(draft_entry, norm_tgt)
        if compiled_draft:
            sub_out, _ = self._apply_draft_to_text(src, sub_out, compiled_draft)
            tts_map.update(compiled_draft["tts_extra"])

        tts_out = normalize_tts_text(
            sub_out,
            lang=norm_tgt,
            custom_pronunciations=tts_map,
        )
        result: dict[str, Any] = {
            "source_text": src,
            "subtitle_before": sub_in,
            "subtitle_after": sub_out,
            "tts_text": tts_out,
            "matched_entry_ids": hit_ids,
        }

        if session_segments is not None and compiled_draft:
            base_tts_map = self.build_tts_pronunciation_map(
                target_lang=norm_tgt,
                source_lang=source_lang,
                media_identity=media_identity,
            )
            matched_cnt = 0
            sub_chg_cnt = 0
            tts_chg_cnt = 0
            total_segs = 0
            for seg in session_segments:
                total_segs += 1
                s_src = str(seg.get("source_text", "") if isinstance(seg, Mapping) else getattr(seg, "source_text", "") or "").strip()
                s_tgt = str(seg.get("translated_text", "") if isinstance(seg, Mapping) else getattr(seg, "translated_text", "") or "").strip()
                if not s_src and not s_tgt:
                    continue
                after_sub, matched = self._apply_draft_to_text(s_src, s_tgt or s_src, compiled_draft)
                if not matched:
                    continue
                matched_cnt += 1
                if s_tgt and after_sub != s_tgt:
                    sub_chg_cnt += 1
                if compiled_draft["tts_extra"]:
                    before_tts = normalize_tts_text(s_tgt or s_src, lang=norm_tgt, custom_pronunciations=base_tts_map)
                    after_tts = normalize_tts_text(after_sub, lang=norm_tgt, custom_pronunciations=tts_map)
                    if after_tts != before_tts:
                        tts_chg_cnt += 1
            result["session_impact"] = {
                "total_segments": total_segs,
                "matched_count": matched_cnt,
                "subtitle_change_count": sub_chg_cnt,
                "tts_change_count": tts_chg_cnt,
            }
        return result

    def scan_unhandled_terms(
        self,
        segments: Sequence[Any],
        *,
        source_lang: Optional[str] = "en",
        target_lang: Optional[str] = "ko",
        media_identity: str = "",
        max_items: int = 24,
    ) -> list[dict[str, Any]]:
        """현재 영상 자막에서 사전에 미등록이고 내장 발음 정규화 후에도 남는 외래어·고유명사 후보를 스캔합니다."""
        from core.infra.tts.pronunciation_ko import (
            extract_unhandled_latin_tokens,
            normalize_ko_tts_pronunciation,
        )

        norm_src = normalize_lexicon_lang(source_lang, default="en")
        norm_tgt = normalize_lexicon_lang(target_lang, default="ko")
        tts_map = self.build_tts_pronunciation_map(
            target_lang=norm_tgt,
            source_lang=norm_src,
            media_identity=media_identity,
        )
        rules = self._get_compiled_rules(norm_src, norm_tgt, media_identity=media_identity)
        registered_lows = {r.entry.source_term.strip().lower() for r in rules if r.entry.source_term.strip()}
        stop_lows = {
            "the", "and", "but", "for", "with", "from", "that", "this", "these", "those",
            "you", "your", "are", "was", "were", "have", "has", "had", "not", "can",
            "will", "just", "now", "here", "there", "when", "what", "why", "how",
        }

        buckets: dict[str, dict[str, Any]] = {}
        for seg in segments:
            idx = int(seg.get("index", 0) if isinstance(seg, Mapping) else getattr(seg, "index", 0) or 0)
            s_src = str(seg.get("source_text", "") if isinstance(seg, Mapping) else getattr(seg, "source_text", "") or "").strip()
            s_tgt = str(seg.get("translated_text", "") if isinstance(seg, Mapping) else getattr(seg, "translated_text", "") or "").strip()
            if not s_src and not s_tgt:
                continue

            found_in_seg: dict[str, bool] = {}
            if norm_tgt == "ko" and s_tgt:
                normed = normalize_ko_tts_pronunciation(
                    s_tgt,
                    custom_pronunciations=tts_map,
                    convert_numbers=False,
                )
                for tok in extract_unhandled_latin_tokens(normed):
                    low = tok.lower()
                    if low in registered_lows or low in stop_lows:
                        continue
                    found_in_seg[low] = True
                    bucket = buckets.get(low)
                    if bucket is None:
                        buckets[low] = {
                            "term": tok,
                            "count": 0,
                            "in_translated": True,
                            "sample_index": idx,
                            "sample_source": s_src,
                            "sample_translated": s_tgt,
                        }
                    else:
                        bucket["in_translated"] = True
                        if tok[:1].isupper() and not bucket["term"][:1].isupper():
                            bucket["term"] = tok

            # 원문에 등장한 고유명사 구절 중 번역문에 한글/영문 규칙 없이 미등록된 후보 보강
            if s_src:
                for m in _PROPER_PHRASE_RE.finditer(s_src):
                    phrase = m.group(0).strip(".,?!'\" ")
                    parts = phrase.split()
                    while len(parts) >= 2 and parts[0].lower() in _EN_SENTENCE_STARTERS:
                        parts.pop(0)
                    phrase = " ".join(parts).strip(".,?!'\" ")
                    low = phrase.lower()
                    if len(phrase) < 3 or low in registered_lows or low in stop_lows or low in _EN_SENTENCE_STARTERS:
                        continue
                    if " " not in phrase and norm_tgt == "ko":
                        norm_phrase = normalize_ko_tts_pronunciation(
                            f"{phrase} 테스트",
                            custom_pronunciations=tts_map,
                            convert_numbers=False,
                        )
                        if not extract_unhandled_latin_tokens(norm_phrase):
                            continue
                    if low not in found_in_seg:
                        found_in_seg[low] = low in (s_tgt or "").lower()
                        bucket = buckets.get(low)
                        if bucket is None:
                            buckets[low] = {
                                "term": phrase,
                                "count": 0,
                                "in_translated": found_in_seg[low],
                                "sample_index": idx,
                                "sample_source": s_src,
                                "sample_translated": s_tgt,
                            }

            for low in found_in_seg:
                if low in buckets:
                    buckets[low]["count"] += 1

        items = sorted(
            buckets.values(),
            key=lambda b: (
                0 if b["in_translated"] else 1,
                -int(b["count"]),
                -len(b["term"]),
                b["term"].lower(),
            ),
        )
        return items[: max(1, min(int(max_items), 60))]

    def get_asr_hotwords(
        self,
        *,
        source_lang: Optional[str] = "auto",
        media_identity: str = "",
        max_terms: int = 10,
    ) -> list[str]:
        """사전에 등록된 원문 고유명사·전문용어를 ASR 핫워드 힌트로 공급합니다."""
        norm_src = normalize_lexicon_lang(source_lang, default="auto")
        entries = self._repo.list_entries(
            source_lang=None if norm_src == "auto" else norm_src,
            media_identity=str(media_identity or "").strip(),
            enabled_only=True,
            limit=200,
        )
        entries.sort(
            key=lambda e: (
                0 if e.scope == "media" else 1,
                -int(e.hit_count),
                -int(e.priority),
                -len(e.source_term),
            )
        )
        out: list[str] = []
        seen: set[str] = set()
        for e in entries:
            term = e.source_term.strip()
            if not term or len(term) < 2 or len(term) > 36:
                continue
            low = term.lower()
            if low in seen:
                continue
            seen.add(low)
            out.append(term)
            if len(out) >= max_terms:
                break
        return out

    def suggest_from_inline_edit(
        self,
        *,
        source_text: str,
        before_translated: str,
        after_translated: str,
        source_lang: Optional[str] = "en",
        target_lang: Optional[str] = "ko",
    ) -> Optional[dict[str, Any]]:
        """사용자가 자막 카드에서 번역문을 수동 수정했을 때 사전 등록 초안을 자동 추론합니다."""
        src = str(source_text or "").strip()
        before = re.sub(r"\s+", " ", str(before_translated or "").strip())
        after = re.sub(r"\s+", " ", str(after_translated or "").strip())
        if not src or not before or not after or before == after:
            return None

        # 1) 수정 전/후 문자열의 변경 구간 추출 (어절 단위 우선, 실패 시 문자 단위)
        b_words = before.split(" ")
        a_words = after.split(" ")
        sm = SequenceMatcher(None, b_words, a_words)
        before_span = ""
        after_span = ""
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "replace":
                cand_b = " ".join(b_words[i1:i2]).strip(".,?!'\"“”‘’()[] ")
                cand_a = " ".join(a_words[j1:j2]).strip(".,?!'\"“”‘’()[] ")
                if cand_b and cand_a and len(cand_a) <= 32 and len(cand_b) <= 32:
                    before_span, after_span = cand_b, cand_a
                    break
        if not before_span or not after_span:
            return None

        # 공통 또는 이형태(을/를, 이/가 등) 끝 조사(예: '제미니4를' -> '제미나이 4를'의 '를')를 양쪽에서 제거
        m_jb = _KO_TRAILING_JOSA_RE.search(before_span)
        m_ja = _KO_TRAILING_JOSA_RE.search(after_span)
        if m_jb and m_ja and _josa_compatible(m_jb.group(1), m_ja.group(1)):
            cand_sb = before_span[: m_jb.start()].strip()
            cand_sa = after_span[: m_ja.start()].strip()
            if len(cand_sb) >= 2 and len(cand_sa) >= 2 and cand_sb != cand_sa:
                before_span, after_span = cand_sb, cand_sa
        if not before_span or not after_span or before_span == after_span:
            return None

        # 2) 원문에서 가장 관련도 높은 고유명사/복합 표현(예: 'Gemini 4') 추정
        candidates: list[str] = []
        seen_c: set[str] = set()
        for m in _PROPER_PHRASE_RE.finditer(src):
            val = m.group(0).strip(".,?!'\" ")
            # 문장 첫 대문자 일반 단어(예: "Try Gemini 4" -> "Gemini 4") 제거
            parts = val.split()
            while len(parts) >= 2 and parts[0].lower() in _EN_SENTENCE_STARTERS:
                parts.pop(0)
            val = " ".join(parts).strip(".,?!'\" ")
            if val and val.lower() not in seen_c:
                seen_c.add(val.lower())
                candidates.append(val)
        # 숫자가 변경 span에 포함되어 있으면 해당 숫자를 포함한 원문 구절을 최우선 선택
        nums_in_after = set(re.findall(r"\d+(?:\.\d+)?", after_span))
        chosen_src = ""
        if nums_in_after and candidates:
            for c in sorted(candidates, key=len, reverse=True):
                if nums_in_after & set(re.findall(r"\d+(?:\.\d+)?", c)):
                    chosen_src = c
                    break
        if not chosen_src and candidates:
            # 문장 첫 단어 관사/대명사보다 2번째 이후 고유명사 또는 다어절 표현 우선
            filtered = [c for c in candidates if c.lower() not in _EN_SENTENCE_STARTERS]
            chosen_src = max(filtered or candidates, key=len)
        if not chosen_src:
            # CJK 원문 등 대문자 고유명사가 없으면 전체 원문이 짧을 때 원문을 후보로 제시
            if len(src) <= 24:
                chosen_src = src
            else:
                return None

        return {
            "source_lang": normalize_lexicon_lang(source_lang, default="en"),
            "target_lang": normalize_lexicon_lang(target_lang, default="ko"),
            "source_term": chosen_src,
            "subtitle_target": after_span,
            "tts_target": after_span,
            "avoid_variants": [before_span] if before_span.lower() != after_span.lower() else [],
        }

    def export_pack(self, *, include_feedback: bool = True) -> dict[str, Any]:
        """사전 엔트리와 선택적 피드백 로그/분석 통계를 JSON 팩으로 직렬화합니다."""
        entries = self._repo.list_entries(limit=5000)
        payload: dict[str, Any] = {
            "schema_version": 1,
            "entries": [
                {
                    "source_lang": e.source_lang,
                    "target_lang": e.target_lang,
                    "source_term": e.source_term,
                    "subtitle_target": e.subtitle_target,
                    "tts_target": e.tts_target,
                    "avoid_variants": list(e.avoid_variants),
                    "scope": e.scope,
                    "domain_tag": e.domain_tag,
                    "media_identity": e.media_identity,
                    "priority": e.priority,
                    "enabled": e.enabled,
                    "note": e.note,
                }
                for e in entries
            ],
            "analytics": self._repo.get_analytics_summary(),
        }
        if include_feedback:
            payload["feedback_events"] = [ev.to_dict() for ev in self._repo.list_feedback(limit=500)]
        return payload

    def import_pack(self, pack: dict[str, Any]) -> dict[str, int]:
        """JSON 팩의 엔트리 목록을 일괄 upsert합니다."""
        raw_entries = pack.get("entries") if isinstance(pack, dict) else None
        if not isinstance(raw_entries, list):
            raise ValueError("유효한 사전 JSON 팩 형식이 아닙니다 (`entries` 배열 필요).")
        imported = 0
        skipped = 0
        for item in raw_entries:
            if not isinstance(item, dict):
                skipped += 1
                continue
            src_term = str(item.get("source_term") or "").strip()
            sub_tgt = str(item.get("subtitle_target") or "").strip()
            tts_tgt = str(item.get("tts_target") or "").strip()
            if not src_term or (not sub_tgt and not tts_tgt):
                skipped += 1
                continue
            self._repo.upsert_entry(
                source_lang=str(item.get("source_lang") or "en"),
                target_lang=str(item.get("target_lang") or "ko"),
                source_term=src_term,
                subtitle_target=sub_tgt or src_term,
                tts_target=tts_tgt,
                avoid_variants=parse_avoid_variants(item.get("avoid_variants")),
                scope=str(item.get("scope") or "global"),
                domain_tag=str(item.get("domain_tag") or ""),
                media_identity=str(item.get("media_identity") or ""),
                priority=int(item.get("priority") or 100),
                enabled=bool(item.get("enabled", True)),
                note=str(item.get("note") or ""),
                created_from="import",
            )
            imported += 1
        return {"imported": imported, "skipped": skipped}


_DEFAULT_LEXICON_LOCK = threading.RLock()
_DEFAULT_LEXICON_SERVICE: Optional[LexiconService] = None


def set_default_lexicon_service(service: Optional[LexiconService]) -> None:
    """프로세스 전역에서 번역·TTS·ASR 계층이 공유할 기본 LexiconService를 등록합니다."""
    global _DEFAULT_LEXICON_SERVICE
    with _DEFAULT_LEXICON_LOCK:
        _DEFAULT_LEXICON_SERVICE = service


def get_default_lexicon_service() -> Optional[LexiconService]:
    """등록된 기본 LexiconService를 반환합니다 (미등록 시 None)."""
    with _DEFAULT_LEXICON_LOCK:
        return _DEFAULT_LEXICON_SERVICE
