"""영상 전체 맥락·참고 자막·발화 밀도 기반 자동 말투(해요체/반말) 결정 정책(SSOT).

기존 초반 3문장 출력 기반의 자기충족적 반말 편향을 제거하고,
번역 시작 전 추가 LLM 추론 없이 10~50ms 내에 다음 4가지 신호를 종합 평가합니다:
1. 원문 문법 표지 (일본어 です/ます·경어 vs だ/じゃん, 중국어 您/各位, 유럽어 vous/usted/Sie)
2. 화행·담화 성격 (청자 안내·강의·설명조 vs 친근한 수다·감탄·독백)
3. 발화 리듬·밀도 (WPM/CPS 발화 속도 및 문장 간 휴지·여백 비율)
4. 메타데이터 장르 단서 (제목·설명·챕터의 강의/리뷰/다큐 vs 브이로그/실황/예능)

모든 임계값과 가중치는 `RegisterPolicyConfig` 한 곳에서 중앙 관리되며,
결정된 말투는 세션 전체 일관성 잠금(`lock_session`)으로 연결되어 독자 대상 혼용을 차단합니다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional, Sequence

# ── 1) 원문 문법 높임법/반말 표지 (SSOT: register_consistency.py와 공유) ──
JA_POLITE_END_RE = re.compile(
    r"(?:です|ます|ません|でした|ましょう|でしょうか|でございます|いたします|おります|いただきます|いらっしゃいます|ください|なさい|ませんか)[かとねよな]?[。．.?!~！？」』\s]*$"
)
JA_CASUAL_END_RE = re.compile(
    r"(?:だ|だろ|だろう|じゃん|ぜ|ぞ|かな|だわ|だよ|だね|ちゃう)[。．.?!！？」』\s]*$"
)
# 일본어 구어 축약('てる/てた')은 완결 종결 부호가 붙거나 단독 문장일 때만 반말로 인정해 절단 오탐 방지
JA_CASUAL_COMPLETE_TERU_RE = re.compile(r"(?:てる|てた)[。．.?!~！？]+$")

_ZH_POLITE_GRAMMAR_RE = re.compile(r"(?:您|各位|请问|谢谢您|感谢您|大家好|欢迎各位)")
_ZH_CASUAL_GRAMMAR_RE = re.compile(r"(?:卧槽|妈呀|真的假的|太牛了|兄弟|哥们|咱们|哈哈|牛逼)")
_EU_POLITE_GRAMMAR_RE = re.compile(r"\b(?:vous|votre|vos|usted|ustedes|Sie|Ihnen|merci beaucoup)\b")
_EU_CASUAL_GRAMMAR_RE = re.compile(r"\b(?:mec|pote|tío|tía|wey|güey|alter|digga|krass)\b", re.IGNORECASE)

# ── 2) 화행·담화 스타일 (안내/강의/설명 vs 빠른 수다/친근 독백) ──
_EN_POLITE_DISCOURSE_RE = re.compile(
    r"(?:"
    r"\bwelcome\s+(?:back|to|everybody|everyone)\b"
    r"|\b(?:hi|hello|good\s+(?:morning|afternoon|evening))\s+(?:everybody|everyone|folks|friends|all)\b"
    r"|\byou(?:'re|\s+are)\s+watching\b"
    r"|\bin\s+(?:this|today(?:'s)?)\s+(?:video|tutorial|guide|lesson|course|episode|session|presentation|post|article|review)\b"
    r"|\bwelcome\s+to\s+(?:the|my|our)\s+channel\b"
    r"|\btoday\s+(?:i'm|i\s+am|we're|we\s+are|i\s+will|we\s+will)\s+(?:going\s+to\s+|gonna\s+)?(?:show|walk|explain|teach|cover|discuss|demonstrate|share|tackle|explore|compare)\b"
    r"|\b(?:i\s+want\s+to\s+(?:tackle|cover|discuss|explain|show|share)|here\s+is\s+my\s+insight|which\s+\w+\s+should\s+you\s+buy)\b"
    r"|\b(?:first\s+of\s+all|step\s+(?:one|two|three|1|2|3)|let's\s+take\s+a\s+look|as\s+you\s+can\s+see|keep\s+in\s+mind|in\s+conclusion|in\s+summary|for\s+example|notice\s+how)\b"
    r"|\b(?:a\s+big\s+thanks\s+goes\s+out\s+to|thanks\s+goes\s+out\s+to|(?:for\s+)?sponsoring\s+(?:this|today's)\s+(?:week's\s+)?(?:video|episode))\b"
    r"|\b(?:thank\s+you|thanks)\s+(?:so\s+much\s+)?for\s+(?:watching|tuning\s+in|joining|supporting)\b"
    r"|\b(?:please\s+subscribe|ladies\s+and\s+gentlemen|always\s+appreciated)\b"
    r")",
    re.IGNORECASE,
)
_EN_CASUAL_DISCOURSE_RE = re.compile(
    r"(?:"
    r"\b(?:hey\s+guys|what's\s+up|yo\s+guys|bro|dude|homie|my\s+bad|no\s+way|holy\s+(?:cow|shit|moly)|oh\s+my\s+god|omg|wtf|lol|lmao)\b"
    r"|\b(?:gonna|wanna|gotta|kinda|sorta|ain't|dunno|ya'll|y'all)\b"
    r"|\b(?:honestly|literally|freaking|super\s+cool|crazy|wild|insane|awesome|hang\s+out|chill|vibe)\b"
    r")",
    re.IGNORECASE,
)
_JA_CASUAL_SLANG_RE = re.compile(r"(?:マジ|ヤバい|やばい|めっちゃ|うわ|おい|お前|あんた|俺|くそ)")

# ── 3) 메타데이터(제목·설명·챕터) 장르 단서 ──
_META_POLITE_RE = re.compile(
    r"(?:"
    r"\b(?:tutorial|course|crash\s+course|deep\s+dive|overview|lecture|lesson|guide|how\s+(?:\([^()]{1,32}\)\s+)?to|"
    r"in\s+\d+\s+seconds?|explained|walkthrough|masterclass|workshop|documentary|news|interview|"
    r"seminar|conference|keynote|presentation|ted\s+talk|ted[-\s]ed|tedx(?:\w+)?|review|breakdown|analysis|"
    r"programming|coding|science|history|photography|lenses?|cameras?|slides?|workflow|tips|benchmarks?|"
    r"best\s+way|what\s+.{1,24}\s+to\s+buy|software|tools?|ai\s+(?:slides?|agents?|tools?))\b"
    r"|(?:강의|강좌|튜토리얼|가이드|설명|해설|리뷰|인터뷰|다큐|뉴스|발표|세미나|입문|기초)"
    r")",
    re.IGNORECASE,
)
_META_CASUAL_RE = re.compile(
    r"(?:"
    r"\b(?:vlog|day\s+in\s+my\s+life|grwm|mukbang|gameplay|playthrough|let's\s+play|reaction|prank|challenge|comedy|skit|anime|drama|movie\s+clip|open\s+movie|short\s+film|trailer|stream\s+highlights|chatting|podcast\s+clips)\b"
    r"|(?:브이로그|일상|먹방|실황|리액션|예능|애니|드라마|몰카|챌린지|수다|잡담)"
    r")",
    re.IGNORECASE,
)

_LATIN_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9]+(?:'[A-Za-z]+)?")
_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7a3]")
_STAGE_CUE_ONLY_RE = re.compile(r"^[\[(].*[\])]$")


@dataclass(frozen=True)
class RegisterPolicyConfig:
    """자동 말투(해요체/반말) 결정을 위한 중앙 집중형 임계값·가중치 설정."""

    max_sample_segments: int = 36
    # 영어/유럽어 발화 속도(WPM) 임계값
    en_fast_wpm: float = 148.0
    en_very_fast_wpm: float = 175.0
    en_slow_wpm: float = 112.0
    en_very_slow_wpm: float = 90.0
    # 한/일/중 발화 속도(초당 음절·문자 CPS) 임계값
    cjk_fast_cps: float = 5.6
    cjk_very_fast_cps: float = 6.8
    cjk_slow_cps: float = 3.8
    cjk_very_slow_cps: float = 2.9
    # 인접 발화 간 여백(묵음) 비율 임계값
    dense_pause_ratio: float = 0.16
    sparse_pause_ratio: float = 0.34
    max_adjacent_gap_sec: float = 8.0
    # 신호별 가중치
    weight_grammar: float = 3.0
    weight_discourse: float = 1.6
    weight_tempo: float = 1.25
    weight_metadata: float = 1.15
    # 빠른 말은 청자의 지위를 알려주지 않는다. 독립된 친근 구어 단서가 없으면 보조 신호로만 쓴다.
    uncorroborated_fast_scale: float = 0.35
    # 의사결정 최소 우세 마진
    decision_margin: float = 0.35


DEFAULT_REGISTER_POLICY_CONFIG = RegisterPolicyConfig()


@dataclass(frozen=True)
class RegisterEvidence:
    """참고 자막·발화 리듬·메타데이터에서 추출한 정량 어조 근거."""

    source_lang: str
    sample_count: int
    sample_source: str
    speech_rate: float
    speech_rate_unit: str
    pause_ratio: Optional[float]
    polite_grammar_hits: int
    casual_grammar_hits: int
    polite_discourse_hits: int
    casual_discourse_hits: int
    polite_meta_hits: int
    casual_meta_hits: int
    multi_speaker_detected: bool


@dataclass(frozen=True)
class RegisterDecision:
    """자동 어조 결정 결과 및 투명한 판단 근거."""

    register: str  # "polite" | "casual"
    confidence: float
    lock_session: bool
    polite_score: float
    casual_score: float
    reason: str
    evidence: RegisterEvidence


def _seg_text(seg: Any) -> str:
    if isinstance(seg, dict):
        raw = seg.get("source_text") or seg.get("text") or ""
    else:
        raw = getattr(seg, "source_text", None)
        if raw is None:
            raw = getattr(seg, "text", "")
    return re.sub(r"\s+", " ", str(raw or "").strip())


def _seg_times(seg: Any) -> tuple[float, float]:
    if isinstance(seg, dict):
        st = float(seg.get("start_sec") or 0.0)
        en = float(seg.get("end_sec") or st)
    else:
        st = float(getattr(seg, "start_sec", 0.0) or 0.0)
        en = float(getattr(seg, "end_sec", st) or st)
    return st, max(st, en)


def _seg_speaker(seg: Any) -> str:
    if isinstance(seg, dict):
        return str(seg.get("speaker") or "").strip()
    return str(getattr(seg, "speaker", "") or "").strip()


def sample_representative_segments(
    segments: Sequence[Any],
    *,
    max_samples: int = 36,
) -> list[Any]:
    """초반 인트로 왜곡을 피하기 위해 영상 전반·중반·후반에서 균등 대표 세그먼트를 추출합니다."""
    valid = [
        seg
        for seg in (segments or ())
        if (txt := _seg_text(seg)) and not _STAGE_CUE_ONLY_RE.fullmatch(txt)
    ]
    if len(valid) <= max_samples:
        return valid
    step = float(len(valid) - 1) / float(max(1, max_samples - 1))
    picked: list[Any] = []
    seen_idx: set[int] = set()
    for i in range(max_samples):
        idx = int(round(i * step))
        if idx not in seen_idx and 0 <= idx < len(valid):
            seen_idx.add(idx)
            picked.append(valid[idx])
    return picked


def detect_explicit_source_register(source_text: str, source_lang: str = "en") -> Optional[str]:
    """원문 문장 자체에 명시적 높임법/반말 문법 표지가 있을 때만 반환합니다."""
    lang = (source_lang or "").split("-")[0].strip().lower()
    src = (source_text or "").strip()
    if not src:
        return None
    if lang == "ja":
        if JA_POLITE_END_RE.search(src):
            return "polite"
        if JA_CASUAL_END_RE.search(src) or JA_CASUAL_COMPLETE_TERU_RE.search(src):
            return "casual"
        return None
    if lang == "zh":
        if _ZH_POLITE_GRAMMAR_RE.search(src):
            return "polite"
        if _ZH_CASUAL_GRAMMAR_RE.search(src):
            return "casual"
        return None
    if lang in ("fr", "es", "de"):
        if _EU_POLITE_GRAMMAR_RE.search(src):
            return "polite"
        if _EU_CASUAL_GRAMMAR_RE.search(src):
            return "casual"
        return None
    return None


def _compute_tempo_and_pause(
    all_segments: Sequence[Any],
    *,
    source_lang: str,
    config: RegisterPolicyConfig,
) -> tuple[float, str, Optional[float]]:
    """원본 연속 세그먼트의 타임스탬프로 발화 속도(WPM/CPS)와 문장 간 여백 비율을 계산합니다."""
    lang = (source_lang or "en").split("-")[0].strip().lower()
    is_cjk = lang in ("ja", "zh", "ko")
    unit = "CPS" if is_cjk else "WPM"

    valid_rows: list[tuple[float, float, str]] = []
    for seg in all_segments or ():
        txt = _seg_text(seg)
        if not txt or _STAGE_CUE_ONLY_RE.fullmatch(txt):
            continue
        st, en = _seg_times(seg)
        dur = en - st
        if 0.2 <= dur <= 30.0:
            valid_rows.append((st, en, txt))

    if len(valid_rows) < 2:
        return 0.0, unit, None

    total_speech_sec = 0.0
    total_units = 0
    for st, en, txt in valid_rows:
        total_speech_sec += (en - st)
        if is_cjk:
            total_units += len(_CJK_CHAR_RE.findall(txt))
        else:
            total_units += len(_LATIN_WORD_RE.findall(txt))

    if total_speech_sec < 1.5 or total_units <= 0:
        return 0.0, unit, None

    if is_cjk:
        speech_rate = round(total_units / total_speech_sec, 2)
    else:
        speech_rate = round((total_units / total_speech_sec) * 60.0, 1)

    valid_rows.sort(key=lambda r: r[0])
    adj_speech = 0.0
    adj_gaps = 0.0
    gap_pairs = 0
    for i in range(len(valid_rows) - 1):
        st_a, en_a, _ = valid_rows[i]
        st_b, _en_b, _ = valid_rows[i + 1]
        gap = st_b - en_a
        if -0.25 <= gap <= config.max_adjacent_gap_sec:
            adj_speech += max(0.2, en_a - st_a)
            adj_gaps += max(0.0, gap)
            gap_pairs += 1

    pause_ratio: Optional[float] = None
    if gap_pairs >= 2 and (adj_speech + adj_gaps) > 0:
        pause_ratio = round(max(0.0, min(0.95, adj_gaps / (adj_speech + adj_gaps))), 3)

    return speech_rate, unit, pause_ratio


def extract_register_evidence(
    segments: Sequence[Any],
    *,
    source_lang: str = "en",
    media_title: str = "",
    media_context: str = "",
    chapters: Sequence[Any] = (),
    sample_source: str = "reference_subtitles",
    config: RegisterPolicyConfig = DEFAULT_REGISTER_POLICY_CONFIG,
) -> RegisterEvidence:
    """참고 자막(또는 첫 ASR 청크)과 메타데이터에서 정량 어조 근거를 추출합니다."""
    lang = (source_lang or "en").split("-")[0].strip().lower() or "en"
    sampled = sample_representative_segments(segments, max_samples=config.max_sample_segments)

    speech_rate, rate_unit, pause_ratio = _compute_tempo_and_pause(
        segments,
        source_lang=lang,
        config=config,
    )

    polite_gram = 0
    casual_gram = 0
    polite_disc = 0
    casual_disc = 0
    speakers: set[str] = set()

    for seg in sampled:
        txt = _seg_text(seg)
        spk = _seg_speaker(seg)
        if spk:
            speakers.add(spk)
        mark = detect_explicit_source_register(txt, lang)
        if mark == "polite":
            polite_gram += 1
        elif mark == "casual":
            casual_gram += 1

        if lang == "en":
            polite_disc += len(_EN_POLITE_DISCOURSE_RE.findall(txt))
            casual_disc += len(_EN_CASUAL_DISCOURSE_RE.findall(txt))
        elif lang == "ja":
            casual_disc += len(_JA_CASUAL_SLANG_RE.findall(txt))

    # A closing address immediately followed by audience applause supplies context
    # even when uniform sampling misses the last spoken line of a long talk.
    if lang == "en":
        tail = [_seg_text(seg).lower() for seg in segments[-5:]]
        if any(re.search(r"\bthank you(?: very much| so much)?[.!]*$", speech)
               and reaction in {"(applause)", "[applause]"}
               for speech, reaction in zip(tail, tail[1:])):
            polite_disc += 2

    chapter_texts = [
        str(ch.get("title") or "") if isinstance(ch, dict) else str(getattr(ch, "title", "") or "")
        for ch in (chapters or ())
    ]
    meta_blob = " ".join(part for part in (media_title, media_context, *chapter_texts) if part)
    polite_meta = len({cue.casefold() for cue in _META_POLITE_RE.findall(meta_blob)})
    casual_meta = len({cue.casefold() for cue in _META_CASUAL_RE.findall(meta_blob)})

    return RegisterEvidence(
        source_lang=lang,
        sample_count=len(sampled),
        sample_source=sample_source,
        speech_rate=speech_rate,
        speech_rate_unit=rate_unit,
        pause_ratio=pause_ratio,
        polite_grammar_hits=polite_gram,
        casual_grammar_hits=casual_gram,
        polite_discourse_hits=polite_disc,
        casual_discourse_hits=casual_disc,
        polite_meta_hits=polite_meta,
        casual_meta_hits=casual_meta,
        multi_speaker_detected=len(speakers) >= 2,
    )


def resolve_auto_register(
    evidence: RegisterEvidence,
    *,
    config: RegisterPolicyConfig = DEFAULT_REGISTER_POLICY_CONFIG,
) -> RegisterDecision:
    """추출된 `RegisterEvidence`를 단일 정책 테이블로 평가해 최종 말투·신뢰도·잠금 여부를 결정합니다."""
    polite_score = 0.0
    casual_score = 0.0
    reasons: list[str] = []

    # 1) 원문 문법 높임법/반말 표지 (일본어·중국어·유럽어)
    gram_total = evidence.polite_grammar_hits + evidence.casual_grammar_hits
    if gram_total >= 2:
        p_ratio = evidence.polite_grammar_hits / float(gram_total)
        c_ratio = evidence.casual_grammar_hits / float(gram_total)
        strength = min(1.0, gram_total / 5.0)
        polite_score += config.weight_grammar * p_ratio * (0.6 + 0.4 * strength)
        casual_score += config.weight_grammar * c_ratio * (0.6 + 0.4 * strength)
        if p_ratio >= 0.65:
            reasons.append(f"원문 정중표지 우세({evidence.polite_grammar_hits}/{gram_total})")
        elif c_ratio >= 0.65:
            reasons.append(f"원문 반말표지 우세({evidence.casual_grammar_hits}/{gram_total})")

    # 2) 화행·담화 성격 (안내·강의·설명 vs 수다·친근 구어)
    disc_total = evidence.polite_discourse_hits + evidence.casual_discourse_hits
    if disc_total >= 1:
        p_share = (
            min(1.6, 0.55 + 0.25 * evidence.polite_discourse_hits)
            if evidence.casual_discourse_hits == 0 and evidence.polite_discourse_hits >= 2
            else min(1.0, evidence.polite_discourse_hits / 3.0)
        )
        c_share = min(1.0, evidence.casual_discourse_hits / 4.0)
        polite_score += config.weight_discourse * p_share
        casual_score += config.weight_discourse * c_share
        if evidence.polite_discourse_hits > evidence.casual_discourse_hits:
            reasons.append(f"안내·설명 화행({evidence.polite_discourse_hits}건)")
        elif evidence.casual_discourse_hits > evidence.polite_discourse_hits:
            reasons.append(f"친근 구어 화행({evidence.casual_discourse_hits}건)")

    # 3) 발화 속도·여백 비율 (말이 많고 빠르면 반말, 느리고 여백이 많으면 존대)
    # 단, 반말 슬랭/메타 단서 없이 시청자 안내 화행(>=2)이 뚜렷한 컷편집 리뷰·강의는 속도 가중치를 감쇠
    cut_edited_polite_host = (
        evidence.polite_discourse_hits >= 1
        and evidence.casual_discourse_hits <= 1
        and evidence.casual_grammar_hits == 0
        and evidence.casual_meta_hits == 0
    )
    # 단발성 완곡/감탄어("vibe" 등 1건)만으로 빠른 컷편집 리뷰가 반말로 기울지 않도록 2건+부터 발화속도 가중치 해제
    casual_context = (
        evidence.casual_discourse_hits >= 2
        or evidence.casual_meta_hits > 0
        or evidence.casual_grammar_hits > 0
    )
    clear_polite_grammar = evidence.polite_grammar_hits >= 3 and evidence.polite_grammar_hits >= 3 * evidence.casual_grammar_hits
    fast_tempo_scale = (
        config.uncorroborated_fast_scale
        if cut_edited_polite_host or clear_polite_grammar or not casual_context
        else 1.0
    )
    if evidence.speech_rate > 0:
        is_cjk = evidence.speech_rate_unit == "CPS"
        fast_th = config.cjk_fast_cps if is_cjk else config.en_fast_wpm
        vfast_th = config.cjk_very_fast_cps if is_cjk else config.en_very_fast_wpm
        slow_th = config.cjk_slow_cps if is_cjk else config.en_slow_wpm
        vslow_th = config.cjk_very_slow_cps if is_cjk else config.en_very_slow_wpm
        pause = evidence.pause_ratio

        if evidence.speech_rate >= vfast_th:
            casual_score += config.weight_tempo * 1.45 * fast_tempo_scale
            reasons.append(f"매우 빠른 고밀도 발화({evidence.speech_rate} {evidence.speech_rate_unit})")
        elif evidence.speech_rate >= fast_th:
            casual_score += (
                config.weight_tempo
                * (1.2 if (pause is not None and pause <= config.dense_pause_ratio) else 0.95)
                * fast_tempo_scale
            )
            reasons.append(f"빠른 발화 템포({evidence.speech_rate} {evidence.speech_rate_unit})")
        elif evidence.speech_rate <= vslow_th:
            polite_score += config.weight_tempo * 1.45
            reasons.append(f"차분하고 느린 발화({evidence.speech_rate} {evidence.speech_rate_unit})")
        elif evidence.speech_rate <= slow_th:
            polite_score += config.weight_tempo * (1.2 if (pause is not None and pause >= config.sparse_pause_ratio) else 0.95)
            reasons.append(f"여유 있는 발화 템포({evidence.speech_rate} {evidence.speech_rate_unit})")

        if pause is not None:
            if pause >= config.sparse_pause_ratio:
                polite_score += config.weight_tempo * 0.65
                reasons.append(f"여백 많음({int(round(pause * 100))}%)")
            elif pause <= config.dense_pause_ratio and evidence.speech_rate >= (slow_th + fast_th) * 0.5:
                casual_score += config.weight_tempo * 0.55 * fast_tempo_scale
                reasons.append(f"연속 밀집 발화(여백 {int(round(pause * 100))}%)")

    # 4) 메타데이터 장르 단서 (제목·설명·챕터)
    if evidence.polite_meta_hits > 0:
        polite_score += config.weight_metadata * min(1.3, 0.75 + 0.25 * evidence.polite_meta_hits)
        reasons.append("강의·리뷰·설명 메타")
    if evidence.casual_meta_hits > 0:
        casual_score += config.weight_metadata * min(1.3, 0.75 + 0.25 * evidence.casual_meta_hits)
        reasons.append("브이로그·일상·극 메타")

    diff = polite_score - casual_score
    total_signal = polite_score + casual_score
    if diff >= config.decision_margin:
        chosen = "polite"
    elif -diff >= config.decision_margin:
        chosen = "casual"
    elif evidence.polite_meta_hits > evidence.casual_meta_hits or evidence.polite_discourse_hits > evidence.casual_discourse_hits:
        chosen = "polite"
    elif evidence.casual_meta_hits > evidence.polite_meta_hits or evidence.casual_grammar_hits > evidence.polite_grammar_hits or (
        evidence.multi_speaker_detected and evidence.casual_discourse_hits > evidence.polite_discourse_hits
    ):
        chosen = "casual"
    else:
        # 신호 부족(초반 1~2문장)·단일 화자 무표지 경합 구간에서는 시청자 대상 기본 예의체(~해요)를 우선
        chosen = "polite"

    confidence = round(min(1.0, abs(diff) / max(1.5, total_signal)) if total_signal > 0 else 0.0, 3)

    # 일관성 불변식: 일본어 다화자 극에서 존대·반말 표지가 둘 다 뚜렷이 혼재한 경우만 화자별 분리 허용,
    # 그 외(단일 진행자·독자 대상 영상·영어/중국어 등)는 세션 전체 단일 말투로 100% 고정 잠금!
    mixed_ja_dialogue = (
        evidence.source_lang == "ja"
        and evidence.multi_speaker_detected
        and evidence.polite_grammar_hits >= 2
        and evidence.casual_grammar_hits >= 2
    )
    lock_session = not mixed_ja_dialogue

    label = "해요체" if chosen == "polite" else "반말"
    detail = " · ".join(reasons[:4]) if reasons else "기본 구어 규칙"
    src_tag = {
        "reference_subtitles": "참고자막 사전분석",
        "first_asr_chunk": "초반 발화 분석",
        "metadata_only": "메타데이터 분석",
    }.get(evidence.sample_source, evidence.sample_source)
    reason_text = f"{label} 자동 확정 ({src_tag}: {detail})"

    return RegisterDecision(
        register=chosen,
        confidence=confidence,
        lock_session=lock_session,
        polite_score=round(polite_score, 3),
        casual_score=round(casual_score, 3),
        reason=reason_text,
        evidence=evidence,
    )


def decide_auto_register_from_media(
    segments: Sequence[Any],
    *,
    source_lang: str = "en",
    media_title: str = "",
    media_context: str = "",
    chapters: Sequence[Any] = (),
    sample_source: str = "reference_subtitles",
    config: RegisterPolicyConfig = DEFAULT_REGISTER_POLICY_CONFIG,
) -> RegisterDecision:
    """참고 자막·메타데이터에서 신호 추출과 자동 어조 결정을 한 번에 수행합니다."""
    ev = extract_register_evidence(
        segments,
        source_lang=source_lang,
        media_title=media_title,
        media_context=media_context,
        chapters=chapters,
        sample_source=sample_source,
        config=config,
    )
    return resolve_auto_register(ev, config=config)
