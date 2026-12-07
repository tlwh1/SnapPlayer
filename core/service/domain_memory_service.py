"""유사 영상 초고속(~0.5ms·무VRAM) 도메인 기억 조회 및 오염 차단 정제 서비스."""

from __future__ import annotations

import hashlib
import re
import time
from typing import Optional, Sequence

from core.domain.domain_memory import (
    DomainKnowledgeRecord,
    DomainMemoryMatch,
    DomainMemoryRepositoryInterface,
)
from core.infra.translation.domain_context import classify_media_domain
from core.infra.translation.glossary_extractor import sanitize_extracted_glossary_entries

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9\-]{2,}|[\u3040-\u30ff\u3400-\u9fff]{2,}")
_CHANNEL_CTX_RE = re.compile(r"(?:^|\|\s*)Channel:\s*([^|\n]+)", re.IGNORECASE)
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "about", "into", "your", "you",
        "are", "was", "were", "have", "has", "will", "what", "when", "where", "which", "how",
        "why", "can", "could", "should", "would", "all", "one", "two", "everything", "need",
        "know", "made", "simple", "explained", "understand", "video", "videos", "youtube",
        "channel", "watch", "subscribe", "check", "out", "http", "https", "www", "com",
        "intro", "overview", "part", "guide", "tutorial", "course", "lecture", "class",
        "fundamentals", "basics", "english", "science", "education", "technology", "categories",
    }
)
# 다른 영상에 전이되면 오히려 방해가 되는 채널 홍보물/개인명 패턴
_NOISE_ENTRY_RE = re.compile(
    r"(?:review\s*packet|wordle|patreon|etsy|merch|shop|channel|subscribe|webinar|"
    r"packet|voovostudy|acdc\s*econ|psych\s*explained|audio\s*university|everyday\s*astronaut|"
    r"postgres\s*conference|jacob\s*clifford|dan\s*worrall|tim\s*dodd|lindsay|jim\s*walker)",
    re.IGNORECASE,
)

# 표면 제목 어휘가 달라도 핵심 도메인 지식을 연결하기 위한 초경량 O(N) 개념 클러스터 태그
_CONCEPT_CLUSTER_MAP: dict[str, str] = {
    "macroeconomic": "__c_macro", "macroeconomics": "__c_macro", "microeconomic": "__c_macro",
    "inflation": "__c_macro", "deflation": "__c_macro", "monetary": "__c_macro", "fiscal": "__c_macro",
    "gdp": "__c_macro", "fed": "__c_macro", "federal": "__c_macro", "recession": "__c_macro",
    "unemployment": "__c_macro", "bond": "__c_macro", "yield": "__c_macro", "reserve": "__c_macro",
    "supply": "__c_macro", "demand": "__c_macro", "interest": "__c_macro", "currency": "__c_macro",
    "sleep": "__c_neuro", "circadian": "__c_neuro", "melatonin": "__c_neuro", "hypothalamu": "__c_neuro",
    "gaba": "__c_neuro", "neuron": "__c_neuro", "cortex": "__c_neuro", "neurotransmitter": "__c_neuro",
    "rem": "__c_neuro", "spindle": "__c_neuro", "pineal": "__c_neuro", "brainstem": "__c_neuro",
    "database": "__c_distdb", "sql": "__c_distdb", "postgres": "__c_distdb", "postgresql": "__c_distdb",
    "cockroachdb": "__c_distdb", "raft": "__c_distdb", "consensus": "__c_distdb", "replica": "__c_distdb",
    "partition": "__c_distdb", "transaction": "__c_distdb", "acid": "__c_distdb", "distributed": "__c_distdb",
    "rocket": "__c_aero", "propulsion": "__c_aero", "propellant": "__c_aero", "oxidizer": "__c_aero",
    "turbopump": "__c_aero", "preburner": "__c_aero", "combustion": "__c_aero", "nozzle": "__c_aero",
    "injector": "__c_aero", "thrust": "__c_aero", "aerospace": "__c_aero", "expander": "__c_aero",
    "mix": "__c_audio", "mixing": "__c_audio", "mastering": "__c_audio", "compressor": "__c_audio",
    "compression": "__c_audio", "headroom": "__c_audio", "fader": "__c_audio", "threshold": "__c_audio",
    "masking": "__c_audio", "panning": "__c_audio", "lufs": "__c_audio", "equalizer": "__c_audio",
}


def extract_channel_key(*, media_context: str = "", title: str = "") -> str:
    """미디어 컨텍스트 문자열에서 채널 키를 정규화해 추출합니다."""
    m = _CHANNEL_CTX_RE.search(media_context or "")
    raw = m.group(1) if m else ""
    if not raw and "|" in (title or ""):
        raw = ""
    clean = re.sub(r"\s+", " ", raw.strip().lower())[:80]
    return clean


def extract_informative_tokens(*texts: str, max_tokens: int = 40) -> tuple[str, ...]:
    """제목·설명·도메인 대사에서 비불용어 중심 어휘 시그니처를 추출합니다."""
    counts: dict[str, int] = {}
    for idx, blob in enumerate(texts):
        if not blob:
            continue
        weight = 3 if idx == 0 else (2 if idx == 1 else 1)
        for m in _TOKEN_RE.finditer(blob):
            tok = m.group(0).lower().strip("-_")
            if len(tok) < 3 or tok in _STOPWORDS or tok.isdigit():
                continue
            # 복수형 s 가볍게 정규화해 macroeconomics/economics 간 변별성 유지
            if len(tok) > 5 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
                tok = tok[:-1]
            counts[tok] = counts.get(tok, 0) + weight
            cluster_tag = _CONCEPT_CLUSTER_MAP.get(tok)
            if cluster_tag:
                counts[cluster_tag] = counts.get(cluster_tag, 0) + weight
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))
    return tuple(tok for tok, _ in ordered[:max_tokens])


def _token_overlap_score(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    # 짧은 시그니처와 긴 시그니처 간 오버랩-자카드 조화 지표 (0.0 ~ 1.0)
    jaccard = inter / float(len(a | b))
    containment = inter / float(min(len(a), len(b)))
    return 0.45 * jaccard + 0.55 * containment


class DomainMemoryService:
    """실시간 자막 세션이 유사 영상의 도메인 어휘를 Chunk 0 전에 즉시 재활용하도록 돕습니다."""

    def __init__(self, repo: Optional[DomainMemoryRepositoryInterface] = None) -> None:
        self._repo = repo

    @property
    def repository(self) -> Optional[DomainMemoryRepositoryInterface]:
        return self._repo

    def lookup_similar(
        self,
        *,
        title: str = "",
        media_context: str = "",
        sample_lines: Sequence[str] = (),
        source_lang: str = "en",
        target_lang: str = "ko",
        min_similarity: float = 0.24,
    ) -> Optional[DomainMemoryMatch]:
        """과거 영상 중 주제/도메인/채널이 유사한 지식을 <1ms 비용으로 조회·병합합니다."""
        if self._repo is None:
            return None
        src = (source_lang or "").strip().lower().split("-")[0]
        tgt = (target_lang or "ko").strip().lower().split("-")[0]
        if not src or src in ("auto", "mixed") or not tgt or src == tgt:
            return None

        candidates = self._repo.load_candidates(source_lang=src, target_lang=tgt, limit=150)
        if not candidates:
            return None

        sample_blob = " ".join(str(x or "").strip() for x in sample_lines[:16] if x)
        profile = classify_media_domain(title=title, media_context=media_context, sample_lines=sample_lines)
        cur_domain = profile.domain_id if profile is not None else ""
        cur_channel = extract_channel_key(media_context=media_context, title=title)
        cur_tokens = set(extract_informative_tokens(title, media_context, sample_blob))
        if not cur_tokens and not cur_domain and not cur_channel:
            return None

        scored: list[tuple[float, DomainKnowledgeRecord]] = []
        for rec in candidates:
            rec_tokens = set(rec.topic_tokens)
            lex_sim = _token_overlap_score(cur_tokens, rec_tokens)
            domain_match = bool(cur_domain and rec.domain_id and cur_domain == rec.domain_id)
            channel_match = bool(cur_channel and rec.channel_key and cur_channel == rec.channel_key)

            # 서로 다른 명시적 도메인(예: finance vs medical)이 충돌하면 강한 어휘 중첩 없이는 배제
            if cur_domain and rec.domain_id and cur_domain != rec.domain_id and lex_sim < 0.45:
                continue
            # 동일 광역 도메인이라도 어휘 중첩이 약하면 타 주제 다의어 전이 차단 (예: AI 슬라이드 툴 vs LLM 벤치마크)
            if cur_tokens and rec_tokens and lex_sim < 0.18 and not channel_match:
                continue

            score = lex_sim
            if domain_match:
                score += 0.22
            if channel_match:
                score += 0.25
            # 최소 의미 토큰 교집합 2개 이상(샘플만 있으면 3개) 또는 동일 채널+동일 도메인이어야 매칭 인정
            inter_cnt = len(cur_tokens & rec_tokens)
            min_inter = 2 if (channel_match or title.strip()) else 3
            if inter_cnt < min_inter and not (channel_match and (domain_match or lex_sim >= 0.12)):
                if not (domain_match and lex_sim >= 0.28):
                    continue
            if score >= min_similarity:
                scored.append((min(1.0, score), rec))

        if not scored:
            return None

        scored.sort(key=lambda pair: (-pair[0], -pair[1].hit_count, -pair[1].updated_at))
        top_matches = scored[:3]
        best_score, best_rec = top_matches[0]

        merged_senses: dict[str, str] = {}
        sense_order: list[str] = []
        merged_glossary: dict[str, str] = {}
        gl_order: list[str] = []
        merged_hotwords: list[str] = []
        titles: list[str] = []
        chosen_premise = ""

        for sim, rec in top_matches:
            if sim < max(min_similarity, best_score * 0.65):
                continue
            if rec.title_sample:
                titles.append(rec.title_sample[:80])
            if not chosen_premise and rec.topic_premise and (sim >= 0.40 or (cur_domain and rec.domain_id == cur_domain)):
                chosen_premise = rec.topic_premise
            allow_senses = bool(sim >= 0.42 or channel_match or len(cur_tokens & set(rec.topic_tokens)) >= 3)
            if allow_senses:
                for s in rec.word_senses:
                    k, _, v = s.partition("=")
                    k_low = k.strip().lower()
                    if k_low and v.strip() and k_low not in merged_senses:
                        sense_order.append(k_low)
                        merged_senses[k_low] = f"{k.strip()}={v.strip()}"
            for g in rec.glossary_entries:
                k, _, v = g.partition("=")
                k_low = k.strip().lower()
                if k_low and v.strip() and k_low not in merged_glossary:
                    gl_order.append(k_low)
                    merged_glossary[k_low] = f"{k.strip()}={v.strip()}"
            for hw in rec.hotwords:
                clean_hw = hw.strip()
                if clean_hw and clean_hw not in merged_hotwords:
                    merged_hotwords.append(clean_hw)

        return DomainMemoryMatch(
            matched_count=len(titles) or 1,
            similarity=round(best_score, 3),
            domain_id=cur_domain or best_rec.domain_id,
            topic_premise=chosen_premise,
            word_senses=tuple(merged_senses[k] for k in sense_order[:12]),
            glossary_entries=tuple(merged_glossary[k] for k in gl_order[:14]),
            hotwords=tuple(merged_hotwords[:10]),
            matched_titles=tuple(titles),
        )

    def record_session_knowledge(
        self,
        *,
        title: str = "",
        media_context: str = "",
        sample_lines: Sequence[str] = (),
        source_lang: str = "en",
        target_lang: str = "ko",
        topic_premise: str = "",
        word_senses: Sequence[str] = (),
        glossary_entries: Sequence[str] = (),
        hotwords: Sequence[str] = (),
    ) -> Optional[DomainKnowledgeRecord]:
        """오염·홍보성 단어를 제거한 뒤 범용 재사용 가능한 도메인 지식을 저장소에 축적합니다."""
        if self._repo is None:
            return None
        src = (source_lang or "").strip().lower().split("-")[0]
        tgt = (target_lang or "ko").strip().lower().split("-")[0]
        if not src or src in ("auto", "mixed") or not tgt or src == tgt:
            return None

        sample_blob = " ".join(str(x or "").strip() for x in sample_lines[:24] if x)
        profile = classify_media_domain(
            title=title,
            media_context=f"{topic_premise} {media_context}".strip(),
            sample_lines=sample_lines,
        )
        domain_id = profile.domain_id if profile is not None else ""
        channel_key = extract_channel_key(media_context=media_context, title=title)
        tokens = extract_informative_tokens(title, topic_premise, media_context, sample_blob)

        clean_senses = sanitize_extracted_glossary_entries(
            word_senses,
            sample_text=f"{topic_premise} {sample_blob}",
            title=title,
            target_lang=tgt,
            allow_long_hint=True,
        )
        clean_senses = [s for s in clean_senses if not _NOISE_ENTRY_RE.search(s.split("=", 1)[0])]

        clean_glossary = sanitize_extracted_glossary_entries(
            glossary_entries,
            sample_text=f"{topic_premise} {sample_blob}",
            title=title,
            target_lang=tgt,
            allow_long_hint=False,
        )
        clean_glossary = [g for g in clean_glossary if not _NOISE_ENTRY_RE.search(g.split("=", 1)[0])]

        clean_hotwords = [
            hw.strip()
            for hw in hotwords
            if hw and len(hw.strip()) >= 2 and not _NOISE_ENTRY_RE.search(hw)
        ]

        if not (clean_senses or clean_glossary or topic_premise.strip()):
            return None
        if not tokens and not domain_id:
            return None

        # 동일 영상 제목이 있는 경우 세션 중반 재추출로 중복 레코드가 증식하지 않도록 제목 어휘 기준으로 안정 키 고정
        title_tokens = extract_informative_tokens(title, max_tokens=8)
        sig_tokens = title_tokens[:6] if len(title_tokens) >= 2 else tokens[:6]
        sig_basis = f"{src}|{tgt}|{domain_id}|{channel_key}|{' '.join(sig_tokens)}"
        sig_key = hashlib.sha1(sig_basis.encode("utf-8")).hexdigest()[:24]

        record = DomainKnowledgeRecord(
            signature_key=sig_key,
            source_lang=src,
            target_lang=tgt,
            domain_id=domain_id,
            channel_key=channel_key,
            title_sample=re.sub(r"\s+", " ", str(title or "").strip())[:120],
            topic_premise=re.sub(r"\s+", " ", str(topic_premise or "").strip())[:220],
            topic_tokens=tokens,
            word_senses=tuple(clean_senses[:16]),
            glossary_entries=tuple(clean_glossary[:20]),
            hotwords=tuple(clean_hotwords[:16]),
            hit_count=1,
            updated_at=time.time(),
        )
        self._repo.upsert(record)
        return record
