"""연속 발화 절·문장 병합(Clause Coalescing) 유틸리티.

ASR 단어 분할이나 유튜브 롤링 자막(VTT)에서 0.0~0.35초 간격으로 잘게 쪼개진
미완성 구절을 번역·AI 더빙 전에 자연스러운 문장·절 단위로 재결합해
자막 텀 과소 및 TTS 음절 절단(overflow)을 근본적으로 완화합니다.
"""

from __future__ import annotations

from dataclasses import replace
import re
from typing import Any, Optional, Sequence

from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.vad_segmenter import (
    EN_DANGLING_TAIL_WORDS,
    JA_CONTINUATION_PREFIXES,
    _is_non_speech_tag,
    ends_with_sentence_punct,
    is_cjk_language,
    is_clean_comma_clause_split,
    is_spaceless_cjk,
    is_standalone_short_utterance,
)

_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_INTERNAL_SENT_END_RE = re.compile(r"^(?P<head>.+?(?:[.!?](?=\s+\S)|[。！？]))\s*(?P<tail>.+)$")
_STAGE_CUE_ONLY_RE = re.compile(r"^\s*[\[(]\s*([^\]\)]+?)\s*[\])]\s*$")
_EN_QUANTITY_PREFIX_RE = re.compile(
    r"(?:^|\b(?:of|about|around|over|under|nearly|approximately|roughly|at\s+least|up\s+to)\s*)"
    r"\d+(?:[.,]\d+)*$",
    re.IGNORECASE,
)
_EN_QUANTITY_SCALE_RE = re.compile(r"^(?:thousand|million|billion|trillion)\b", re.IGNORECASE)
_EN_DURATION_NUMBER_TAIL_RE = re.compile(
    r"(?<![\w.])(?:\d+(?:[.,]\d+)*|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred)$",
    re.IGNORECASE,
)
_EN_DURATION_MODIFIER = r"(?:more|extra|whole|full|long|short|hard|grueling|gruelling|consecutive|straight|solid)"
_EN_DURATION_MODIFIER_TAIL_RE = re.compile(rf"(?:\s+{_EN_DURATION_MODIFIER}){{1,2}}$", re.IGNORECASE)
_EN_DURATION_CONTINUATION_RE = re.compile(
    rf"^(?:{_EN_DURATION_MODIFIER}\s+){{0,2}}"
    r"(?:seconds?|minutes?|hours?|days?|weeks?|months?|years?)\b",
    re.IGNORECASE,
)
_EN_QUANTITY_UNIT_TAIL_RE = re.compile(
    r"^(?:degrees?|percent|kilometers?|meters?|seconds?|minutes?|hours?|watts?|dollars?|grams?|kilograms?)[.?!,]?$",
    re.IGNORECASE,
)
_EN_ATTACHED_NUMBER_RE = re.compile(r"(?<=[A-Za-z])(?=\d+(?:[.,]\d+)*\s*$)")
_JA_BENEFACTIVE_AUX_RE = re.compile(r"^(?:くれ(?:て|た|る|ない|ます)|くださ(?:って|った|る|います)|もら(?:って|った|う|え))")

_STAGE_CUE_ALIASES: dict[str, str] = {
    "music": "music",
    "bgm": "music",
    "음악": "music",
    "배경음악": "music",
    "노래": "music",
    "singing": "music",
    "applause": "applause",
    "박수": "applause",
    "laughter": "laughter",
    "laughing": "laughter",
    "laugh": "laughter",
    "웃음": "laughter",
    "cheering": "cheering",
    "cheer": "cheering",
    "환호": "cheering",
    "silence": "silence",
    "무음": "silence",
}


def normalize_stage_cue_key(text: Optional[str]) -> Optional[str]:
    """순수 무대/음향 태그('[music]', '[음악]' 등)이면 정규화된 키를 반환하고, 일반 대사면 None을 반환합니다."""
    matched = _STAGE_CUE_ONLY_RE.match(text or "")
    if matched is None:
        return None
    inner = re.sub(r"\s+", " ", matched.group(1)).strip().lower().strip("♪♫♬ ")
    if not inner:
        return None
    return _STAGE_CUE_ALIASES.get(inner, inner)


def deduplicate_consecutive_stage_cues(segments: Sequence[AsrSegment]) -> list[AsrSegment]:
    """중간 발화 대사 없이 동일한 무대 태그([music], [음악] 등)가 연속 반복되면 첫 1회만 남깁니다."""
    if not segments:
        return []
    deduped: list[AsrSegment] = []
    last_stage_key: Optional[str] = None
    for seg in segments:
        stage_key = normalize_stage_cue_key(getattr(seg, "text", None))
        if stage_key is not None:
            if stage_key == last_stage_key:
                continue
            last_stage_key = stage_key
        else:
            last_stage_key = None
        deduped.append(seg)
    return deduped


def _has_cjk_text(text: str, lang: Optional[str]) -> bool:
    if _CJK_CHAR_RE.search(text or ""):
        return True
    # 텍스트가 비어 있는 경우에 한해 언어 힌트를 보조 지표로 사용
    return bool(not (text or "").strip() and lang and is_cjk_language(lang))


def _weighted_logprob(prev: AsrSegment, cur: AsrSegment) -> Optional[float]:
    p_lp = prev.avg_logprob
    c_lp = cur.avg_logprob
    if p_lp is None and c_lp is None:
        return None
    if p_lp is None:
        return c_lp
    if c_lp is None:
        return p_lp
    p_w = max(0.1, float(prev.end_sec - prev.start_sec))
    c_w = max(0.1, float(cur.end_sec - cur.start_sec))
    return round((p_lp * p_w + c_lp * c_w) / (p_w + c_w), 4)


_EN_CONT_STARTERS = (
    "and ", "or ", "but ", "nor ", "yet ", "so ",
    "because ", "that ", "which ", "who ", "whom ", "whose ",
    "while ", "unless ", "until ",
)


_CONTINUATION_FOLLOW_WORDS = frozenset({
    "is", "are", "was", "were", "be", "been", "has", "have", "had",
    "can", "could", "will", "would", "should", "may", "might", "must",
    "that", "which", "who", "whom", "whose", "where", "when",
    "to", "in", "on", "for", "with", "at", "by", "from", "of",
    "and", "but", "or", "so", "than", "as",
})


def _strip_adjacent_phrase_overlap(p_txt: str, c_txt: str) -> str:
    """두 인접 비CJK 발화 경계에서 2~6단어가 그대로 중복될 때 뒤 조각의 선두 중복 구를 제거합니다."""
    p_words = p_txt.split()
    c_words = c_txt.split()
    if len(p_words) < 2 or len(c_words) < 3:
        return c_txt
    max_k = min(6, len(p_words), len(c_words) - 1)
    for k in range(max_k, 1, -1):
        tail_norm = [w.strip(".,!?;:\"'").lower() for w in p_words[-k:]]
        head_norm = [w.strip(".,!?;:\"'").lower() for w in c_words[:k]]
        if tail_norm == head_norm and all(tail_norm):
            return " ".join(c_words[k:]).strip()
    return c_txt


def trim_adjacent_phrase_overlap_pair(
    prev_text: str,
    prev_end_sec: float,
    cur_seg: AsrSegment,
    *,
    max_gap_sec: float = 0.65,
) -> tuple[Optional[str], AsrSegment]:
    """인접 발화를 합치지 않을 때도 경계 중복 구절(2~6단어)을 뒷 세그먼트 머리에서 제거하고 가짜 마침표를 완화합니다."""
    p_txt = (prev_text or "").strip()
    c_txt = (cur_seg.text or "").strip()
    if not p_txt or not c_txt:
        return None, cur_seg
    gap = float(cur_seg.start_sec) - float(prev_end_sec)
    if gap < -0.45 or gap > max_gap_sec:
        return None, cur_seg

    combined = f"{p_txt} {c_txt}"
    if is_spaceless_cjk(cur_seg.language, combined):
        return None, cur_seg

    p_words = p_txt.split()
    c_words = c_txt.split()
    if len(p_words) < 2 or len(c_words) < 4:
        return None, cur_seg

    prev_ended_period = p_txt.rstrip().endswith(".") and ends_with_sentence_punct(p_txt)
    if (not prev_ended_period) and ends_with_sentence_punct(p_txt):
        return None, cur_seg
    if prev_ended_period and gap > 0.35:
        return None, cur_seg

    min_k = 3 if prev_ended_period else 2
    max_k = min(6, len(p_words), len(c_words) - 2)
    if max_k < min_k:
        return None, cur_seg

    for k in range(max_k, min_k - 1, -1):
        tail_norm = [w.strip(".,!?;:\"'").lower() for w in p_words[-k:]]
        head_norm = [w.strip(".,!?;:\"'").lower() for w in c_words[:k]]
        if tail_norm != head_norm or not all(tail_norm):
            continue
        if len("".join(head_norm)) < (10 if prev_ended_period else 5):
            continue
        rem_words = c_words[k:]
        rem_text = " ".join(rem_words).strip()
        if len(rem_words) < 2 or len(rem_text) < 8:
            continue
        first_rem_norm = rem_words[0].strip(".,!?;:\"'").lower()
        is_cont_follow = rem_words[0][:1].islower() or first_rem_norm in _CONTINUATION_FOLLOW_WORDS
        if prev_ended_period and k == 3 and not is_cont_follow:
            continue

        updated_prev: Optional[str] = None
        if prev_ended_period and is_cont_follow:
            updated_prev = p_txt.rstrip()[:-1] + ","

        new_words = cur_seg.words
        if new_words and len(new_words) >= len(c_words):
            word_head = [str(getattr(w, "text", "") or "").strip(".,!?;:\"' ").lower() for w in new_words[:k]]
            if word_head == head_norm:
                new_words = list(new_words[k:])
        return updated_prev, replace(cur_seg, text=rem_text, words=new_words)

    return None, cur_seg


def trim_batch_leading_overlap_against_prev(
    prev_seg: Optional[Any],
    batch_segs: Sequence[AsrSegment],
    *,
    max_gap_sec: float = 0.65,
) -> list[AsrSegment]:
    """새 청크의 첫 ASR 세그먼트가 직전 확정 세그먼트 꼬리 구절을 중복 포함할 때 선두 중복만 도려냅니다."""
    segs = list(batch_segs or [])
    if not segs or prev_seg is None:
        return segs
    prev_txt = str(getattr(prev_seg, "source_text", None) or getattr(prev_seg, "text", "") or "").strip()
    prev_end = float(getattr(prev_seg, "end_sec", 0.0) or 0.0)
    if not prev_txt:
        return segs
    _updated_prev, trimmed_first = trim_adjacent_phrase_overlap_pair(
        prev_txt,
        prev_end,
        segs[0],
        max_gap_sec=max_gap_sec,
    )
    if trimmed_first is not segs[0]:
        segs[0] = trimmed_first
    return segs


def _merge_two_segments(prev: AsrSegment, cur: AsrSegment, *, spaceless: bool) -> AsrSegment:
    p_txt = (prev.text or "").strip()
    c_txt = (cur.text or "").strip()
    if not spaceless:
        c_txt = _strip_adjacent_phrase_overlap(p_txt, c_txt)
    previous_words = list(prev.words or [])
    if not spaceless and _is_english_segment(prev) and splits_english_quantity(p_txt, c_txt):
        p_txt = _EN_ATTACHED_NUMBER_RE.sub(" ", p_txt, count=1)
        if previous_words:
            last = previous_words[-1]
            previous_words[-1] = replace(last, text=_EN_ATTACHED_NUMBER_RE.sub(" ", last.text, count=1))
    joined_text = f"{p_txt}{c_txt}" if (spaceless and not p_txt.endswith((" ", ",", ".", "!", "?", "…"))) else f"{p_txt} {c_txt}".strip()

    combined_words: list[AsrWord] = previous_words + list(cur.words or [])
    no_speech: Optional[float]
    if prev.no_speech_prob is not None and cur.no_speech_prob is not None:
        no_speech = min(prev.no_speech_prob, cur.no_speech_prob)
    else:
        no_speech = prev.no_speech_prob if prev.no_speech_prob is not None else cur.no_speech_prob

    first_onset = getattr(prev, "speech_onset_sec", None)
    if first_onset is None:
        first_onset = getattr(cur, "speech_onset_sec", None)
    return AsrSegment(
        index=prev.index,
        start_sec=round(min(float(prev.start_sec), float(cur.start_sec)), 3),
        end_sec=round(max(float(prev.end_sec), float(cur.end_sec)), 3),
        text=joined_text,
        language=prev.language or cur.language,
        avg_logprob=_weighted_logprob(prev, cur),
        no_speech_prob=no_speech,
        words=combined_words,
        speaker=prev.speaker or cur.speaker,
        speaker_gender=prev.speaker_gender or cur.speaker_gender,
        voice_id=prev.voice_id or cur.voice_id,
        speech_onset_sec=first_onset,
    )


def _is_english_segment(segment: AsrSegment) -> bool:
    return str(segment.language or "").split("-", 1)[0].lower() == "en"


def has_unfinished_english_quantity(segment: AsrSegment) -> bool:
    return _is_english_segment(segment) and bool(_EN_QUANTITY_PREFIX_RE.search((segment.text or "").strip()))


def splits_english_quantity(left: str, right: str) -> bool:
    left, right = left.strip(), right.lstrip()
    duration_prefix = _EN_DURATION_MODIFIER_TAIL_RE.sub("", left)
    return bool(
        (_EN_QUANTITY_SCALE_RE.match(right)
         and (_EN_QUANTITY_PREFIX_RE.search(left) or _EN_DURATION_NUMBER_TAIL_RE.search(left)))
        or (_EN_DURATION_NUMBER_TAIL_RE.search(duration_prefix) and _EN_DURATION_CONTINUATION_RE.match(right))
    )


def _should_coalesce_pair(
    prev: AsrSegment,
    cur: AsrSegment,
    *,
    max_gap_sec: float,
    max_duration_sec: float,
    max_cjk_chars: int,
    max_latin_chars: int,
) -> bool:
    """두 인접 ASR 세그먼트를 하나의 자연스러운 절·문장으로 결합할지 판정합니다."""
    gap = float(cur.start_sec) - float(prev.end_sec)
    prev_dur = max(0.0, float(prev.end_sec) - float(prev.start_sec))
    cur_dur = max(0.0, float(cur.end_sec) - float(cur.start_sec))
    p_txt = (prev.text or "").strip()
    c_txt = (cur.text or "").strip()
    if not p_txt or not c_txt:
        return False
    prev_done = ends_with_sentence_punct(p_txt)
    # VAD 분할 오버랩(split_overlap_sec=0.40)으로 인해 미완결 연속 절이 -0.60초까지 겹친 경우는
    # 앞뒤 중복만 제거한 뒤 하나의 자연스러운 절로 합본한다.
    min_gap_limit = -0.60 if (not prev_done and prev_dur <= 1.25) else -0.25
    if gap < min_gap_limit:
        return False
    if gap < -0.25 and p_txt.lower().strip(".,!? ") == c_txt.lower().strip(".,!? "):
        return False

    new_span = float(cur.end_sec) - float(prev.start_sec)
    # 명시적 화자가 서로 다르면 절대 합치지 않음
    if prev.speaker and cur.speaker and prev.speaker != cur.speaker:
        return False

    if _is_non_speech_tag(p_txt) or _is_non_speech_tag(c_txt):
        return False

    combined_text = f"{p_txt}{c_txt}"
    lang_hint = prev.language or cur.language
    is_cjk = _has_cjk_text(combined_text, lang_hint)
    spaceless = is_spaceless_cjk(lang_hint, combined_text)
    max_chars = max_cjk_chars if is_cjk else max_latin_chars
    sep_len = 0 if spaceless else 1
    c_dedup_txt = _strip_adjacent_phrase_overlap(p_txt, c_txt) if (not spaceless and not prev_done) else c_txt
    c_dedup_len = len(c_dedup_txt)
    has_edge_overlap = (not spaceless) and (not prev_done) and (c_dedup_txt != c_txt)
    combined_len = len(p_txt) + sep_len + c_dedup_len

    # 성별 불일치 시 원칙적으로 분리하되, 동일 화자(또는 미지정)에서 0.16s 이하 간격으로 붙은
    # 초단편 미완결 파편(<1.05s, e.g. "and now let's")의 단독 성별 오분류는 병합 허용
    is_micro_unclosed_frag = (
        not prev_done
        and not ends_with_sentence_punct(c_txt)
        and -0.08 <= gap <= 0.16
        and cur_dur < 1.05
        and (len(c_txt) <= 5 if spaceless else len(c_txt.split()) <= 3)
    )
    if prev.speaker_gender and cur.speaker_gender and prev.speaker_gender != cur.speaker_gender:
        if not is_micro_unclosed_frag:
            return False
    if (
        not is_cjk and -0.08 <= gap <= 0.25
        and new_span <= max_duration_sec + 3.0 and combined_len <= 2 * max_latin_chars
        and (not cur.language or _is_english_segment(cur))
        and _is_english_segment(prev) and splits_english_quantity(p_txt, c_txt)
    ):
        return True
    if (
        not is_cjk and not prev_done and -0.08 <= gap <= 0.15
        and new_span <= max_duration_sec + 1.5 and combined_len <= max_latin_chars + 16
        and (not cur.language or _is_english_segment(cur))
        and _is_english_segment(prev)
        and has_unfinished_english_quantity(prev)
        and len(c_txt) <= 18
        and _EN_QUANTITY_UNIT_TAIL_RE.match(c_txt)
    ):
        return True

    p_tokens = p_txt.rstrip(".,!?;:\"' ").split()
    last_token = p_tokens[-1].lower() if p_tokens else ""
    comma_tail = p_txt.endswith((",", ";", ":"))
    c_low = c_txt.lower()
    is_short_unclosed_after_comma = (
        cur_dur < 1.1
        and len(c_txt.split()) <= 4
        and not ends_with_sentence_punct(c_txt)
    )
    if (
        (not is_cjk)
        and (not prev_done)
        and is_clean_comma_clause_split(p_txt, c_txt)
        and not is_short_unclosed_after_comma
        and (combined_len > 95 or new_span > 4.6)
    ):
        return False
    dangling_en = (not is_cjk) and (last_token in EN_DANGLING_TAIL_WORDS or comma_tail)
    starts_conj_or_rel = (
        not is_cjk
        and not prev_done
        and (c_low.startswith(_EN_CONT_STARTERS) or comma_tail)
    )
    # 짧은 미완결 절("I'm going to target") 뒤 목적어/보어 소문자 명사구("the darker parts...")가 0.72s 내로 이어질 때 결합
    is_short_pred_to_obj = (
        not is_cjk
        and not prev_done
        and prev_dur <= 1.35
        and len(p_tokens) <= 5
        and gap <= 0.72
        and c_txt[0].islower()
        and c_low.startswith(("the ", "a ", "an ", "this ", "that ", "my ", "your ", "our ", "its ", "some ", "of ", "to ", "in ", "on ", "for ", "with "))
    )
    grammatical_cont = (not prev_done) and (dangling_en or starts_conj_or_rel or has_edge_overlap or is_short_pred_to_obj)
    # 비CJK 미완결 절 직후 소문자 꼬리 파편(<=3단어, <=1.25s: 'will tell.', 'any energy.', 'about it.')은 짧은 호흡 간격(<=1.1s)까지 결합
    is_en_tail_fragment = (
        not is_cjk
        and not prev_done
        and gap <= 1.1
        and cur_dur <= 1.25
        and len(c_txt.split()) <= 3
        and c_txt[0].islower()
    )
    eff_max_chars = (
        max(max_chars, 124)
        if (not is_cjk and (grammatical_cont or is_en_tail_fragment or (not prev_done and gap <= 0.08)))
        else max_chars
    )
    eff_max_dur = max(max_duration_sec, 8.2) if (not is_cjk and (grammatical_cont or is_en_tail_fragment)) else max_duration_sec
    if new_span > eff_max_dur or combined_len > eff_max_chars:
        return False

    if (
        str(lang_hint or "").lower().split("-")[0] == "ja"
        and (not cur.language or cur.language.lower().split("-")[0] == "ja")
        and p_txt.endswith(("て", "で"))
        and -0.08 <= gap <= 0.40
        and _JA_BENEFACTIVE_AUX_RE.match(c_txt)
    ):
        return True

    # 일본어 단어/어절 중간 절단(예: 買 / ったお菓子, 美味 / しい)은 짧은 간격 내 적극 결합
    if (
        spaceless
        and not prev_done
        and -0.08 <= gap <= 0.18
        and (len(p_txt) <= 4 or len(c_txt) <= 4)
        and combined_len <= max_chars
    ):
        return True

    eff_gap_limit = max(max_gap_sec, 0.72) if (starts_conj_or_rel or is_short_pred_to_obj) else max_gap_sec
    if gap > eff_gap_limit and not is_en_tail_fragment:
        return False

    # 일본어 조사·접속어미로 시작하거나 영문 미완결 단어(관사·전치사·접속사·조동사·관계사)로 끝난 경우
    if spaceless and c_txt.startswith(JA_CONTINUATION_PREFIXES):
        return True
    if dangling_en or starts_conj_or_rel or has_edge_overlap or is_short_pred_to_obj:
        return True

    if is_en_tail_fragment:
        return True

    if not prev_done:
        # 구두점이 끝나지 않았더라도 0.25초 이상 명확한 휴지(breath pause)가 있고
        # 양쪽 모두 짧은 파편(<1.15s)이 아니면 별도 발화로 유지
        if gap <= 0.18 or (gap <= 0.25 and min(prev_dur, cur_dur) < 1.15):
            return True

    # 문장 부호가 찍혔더라도 0.12초 미만 밀착 + 0.7초 미만 극단 파편(비정렬)만 통합
    if (
        not prev.words
        and gap <= 0.12
        and min(prev_dur, cur_dur) < 0.70
        and combined_len <= int(max_chars * 0.85)
    ):
        return True

    return False


def _try_carry_forward_sentence_tail(
    prev: AsrSegment,
    cur: AsrSegment,
    *,
    max_gap_sec: float,
    max_duration_sec: float,
    max_cjk_chars: int,
    max_latin_chars: int,
) -> Optional[tuple[AsrSegment, AsrSegment]]:
    """앞 세그먼트가 문장 종결 뒤에 새 문장 조각을 달고 끝나면(`wallet. And often`) 뒤 큐로 넘깁니다."""
    p_txt = (prev.text or "").strip()
    c_txt = (cur.text or "").strip()
    if not p_txt or not c_txt or ends_with_sentence_punct(p_txt):
        return None
    if _is_non_speech_tag(p_txt) or _is_non_speech_tag(c_txt):
        return None
    if prev.speaker_gender and cur.speaker_gender and prev.speaker_gender != cur.speaker_gender:
        return None
    if prev.speaker and cur.speaker and prev.speaker != cur.speaker:
        return None

    gap = float(cur.start_sec) - float(prev.end_sec)
    if gap > max_gap_sec or gap < -0.25:
        return None

    m = _INTERNAL_SENT_END_RE.match(p_txt)
    if not m:
        return None
    head = m.group("head").strip()
    tail = m.group("tail").strip()
    if len(head) < 4 or not tail:
        return None

    combined_text = f"{tail}{c_txt}"
    lang_hint = prev.language or cur.language
    is_cjk = _has_cjk_text(combined_text, lang_hint)
    spaceless = is_spaceless_cjk(lang_hint, combined_text)
    max_chars = max_cjk_chars if is_cjk else max_latin_chars
    sep = "" if (spaceless and not tail.endswith((" ", ",", "、"))) else " "
    new_cur_text = f"{tail}{sep}{c_txt}".strip()
    if len(new_cur_text) > max_chars + 12:
        return None
    if (float(cur.end_sec) - float(prev.start_sec)) > max_duration_sec + 3.0 and (float(cur.end_sec) - float(prev.end_sec)) > max_duration_sec:
        return None

    p_span = max(0.25, float(prev.end_sec) - float(prev.start_sec))
    ratio = max(0.15, min(0.88, len(head) / float(len(head) + len(tail))))
    split_t = round(float(prev.start_sec) + p_span * ratio, 3)

    head_words: list[AsrWord] = []
    tail_prev_words: list[AsrWord] = []
    if prev.words:
        if not spaceless:
            head_tok_cnt = len(head.split())
            if 0 < head_tok_cnt < len(prev.words):
                head_words = list(prev.words[:head_tok_cnt])
                tail_prev_words = list(prev.words[head_tok_cnt:])
            else:
                head_words = [
                    w for w in prev.words
                    if 0.5 * (float(w.start_sec) + float(w.end_sec)) <= split_t
                ]
                tail_prev_words = [
                    w for w in prev.words
                    if 0.5 * (float(w.start_sec) + float(w.end_sec)) > split_t
                ]
        else:
            head_words = [
                w for w in prev.words
                if 0.5 * (float(w.start_sec) + float(w.end_sec)) <= split_t
            ]
            tail_prev_words = [
                w for w in prev.words
                if 0.5 * (float(w.start_sec) + float(w.end_sec)) > split_t
            ]
        if tail_prev_words:
            split_t = round(float(tail_prev_words[0].start_sec), 3)
        elif head_words:
            split_t = round(float(head_words[-1].end_sec), 3)
    new_prev_words = head_words
    new_cur_words = tail_prev_words + list(cur.words or [])

    new_prev = AsrSegment(
        index=prev.index,
        start_sec=prev.start_sec,
        end_sec=max(round(prev.start_sec + 0.15, 3), min(split_t, round(float(cur.start_sec) - 0.02, 3))),
        text=head,
        language=prev.language,
        avg_logprob=prev.avg_logprob,
        no_speech_prob=prev.no_speech_prob,
        words=new_prev_words,
        speaker=prev.speaker,
        speaker_gender=prev.speaker_gender,
        voice_id=prev.voice_id,
        speech_onset_sec=getattr(prev, "speech_onset_sec", None),
    )
    new_cur = AsrSegment(
        index=cur.index,
        start_sec=split_t,
        end_sec=cur.end_sec,
        text=new_cur_text,
        language=cur.language or prev.language,
        avg_logprob=cur.avg_logprob,
        no_speech_prob=cur.no_speech_prob,
        words=new_cur_words,
        speaker=cur.speaker or prev.speaker,
        speaker_gender=cur.speaker_gender or prev.speaker_gender,
        voice_id=cur.voice_id or prev.voice_id,
        speech_onset_sec=split_t,
    )
    return new_prev, new_cur


_EN_UNPUNCTUATED_TAIL_BREAK_RE = re.compile(
    r"^(?P<head>.{24,})\s+"
    r"(?P<tail>(?:,|;\s*|\b(?:and|or|but|so)\b)\s+"
    r"(?:(?:in\s+this|in\s+that|for\s+an?|for\s+the|on\s+the|to\s+the|every|all\s+the|this|that)\s+)?"
    r"[A-Za-z'’]+(?:\s+[A-Za-z'’]+){0,2}"
    r"|(?:this\s+(?:is|video|part|method|system|point|way)|that\s+(?:video|part|system)|here\s+is|in\s+this\s+\w+|for\s+(?:an|a|the)\s+\w+|every\s+\w+|will\s+\w+|going\s+to\s+\w+|all\s+(?:the|your)|(?:and|or|but|so|because|that|which|where|when|while|if)\s+\w+(?:\s+\w+)?))$",
    re.IGNORECASE,
)


def _try_carry_forward_dangling_tail(
    prev: AsrSegment,
    cur: AsrSegment,
    *,
    max_gap_sec: float,
    max_duration_sec: float,
    max_latin_chars: int,
) -> Optional[tuple[AsrSegment, AsrSegment]]:
    """구두점 없는 긴 영문 run-on 끝의 미완결 수식·접속 꼬리(1~4단어)를 후속 세그먼트로 이월합니다."""
    p_txt = (prev.text or "").strip()
    c_txt = (cur.text or "").strip()
    if not p_txt or not c_txt or ends_with_sentence_punct(p_txt):
        return None
    if not _is_english_segment(prev) or (cur.language and not _is_english_segment(cur)):
        return None
    if _has_cjk_text(p_txt, prev.language) or _has_cjk_text(c_txt, cur.language):
        return None
    if prev.speaker and cur.speaker and prev.speaker != cur.speaker:
        return None
    if prev.speaker_gender and cur.speaker_gender and prev.speaker_gender != cur.speaker_gender:
        return None
    gap = float(cur.start_sec) - float(prev.end_sec)
    if gap < -0.25 or gap > max(max_gap_sec, 0.35):
        return None
    # 합쳐도 허용 길이 안이면 이월 대신 일반 병합으로 처리
    if len(p_txt) + 1 + len(c_txt) <= max(max_latin_chars, 124):
        return None
    if not c_txt[0].islower():
        # 단 고유명사/인명 결합(this is jacob / clifford)은 첫 글자 무관 허용하지 않고 소문자이거나 trailing dangling일 때만
        last_tok = p_txt.rstrip(".,!?;:\"' ").split()[-1].lower()
        if last_tok not in EN_DANGLING_TAIL_WORDS and not p_txt.lower().endswith(("this is", "in this quick", "every great")):
            return None

    m = _EN_UNPUNCTUATED_TAIL_BREAK_RE.match(p_txt)
    if not m:
        return None
    head = m.group("head").strip(" ,;:")
    tail = m.group("tail").strip(" ,;:")
    head_parts = head.split()
    while len(head_parts) >= 5 and head_parts[-1].lower().strip(",;:") in {"and", "or", "but", "so", "because"} and len(tail.split()) < 5:
        tail = f"{head_parts.pop()} {tail}"
        head = " ".join(head_parts).strip(" ,;:")
    if len(head.split()) < 4 or not tail or len(tail.split()) > 5:
        return None
    new_cur_text = f"{tail} {c_txt}".strip()
    if len(new_cur_text) > max_latin_chars + 28:
        return None

    head_tok_cnt = len(head.split())
    p_words = list(prev.words or [])
    p_span = max(0.25, float(prev.end_sec) - float(prev.start_sec))
    ratio = max(0.35, min(0.92, len(head) / float(len(head) + len(tail))))
    split_t = round(float(prev.start_sec) + p_span * ratio, 3)
    head_words: list[AsrWord] = []
    tail_words: list[AsrWord] = []
    if p_words and 0 < head_tok_cnt < len(p_words):
        head_words = p_words[:head_tok_cnt]
        tail_words = p_words[head_tok_cnt:]
        split_t = round(float(tail_words[0].start_sec), 3)
    elif p_words:
        head_words = [w for w in p_words if 0.5 * (float(w.start_sec) + float(w.end_sec)) <= split_t]
        tail_words = [w for w in p_words if 0.5 * (float(w.start_sec) + float(w.end_sec)) > split_t]
        if tail_words:
            split_t = round(float(tail_words[0].start_sec), 3)

    if split_t <= float(prev.start_sec) + 0.15 or split_t >= float(cur.end_sec) - 0.15:
        return None
    new_prev = AsrSegment(
        index=prev.index,
        start_sec=prev.start_sec,
        end_sec=max(round(prev.start_sec + 0.15, 3), min(split_t, round(float(cur.start_sec) - 0.02, 3))),
        text=head,
        language=prev.language,
        avg_logprob=prev.avg_logprob,
        no_speech_prob=prev.no_speech_prob,
        words=head_words,
        speaker=prev.speaker,
        speaker_gender=prev.speaker_gender,
        voice_id=prev.voice_id,
        speech_onset_sec=getattr(prev, "speech_onset_sec", None),
    )
    new_cur = AsrSegment(
        index=cur.index,
        start_sec=split_t,
        end_sec=cur.end_sec,
        text=new_cur_text,
        language=cur.language or prev.language,
        avg_logprob=cur.avg_logprob,
        no_speech_prob=cur.no_speech_prob,
        words=tail_words + list(cur.words or []),
        speaker=cur.speaker or prev.speaker,
        speaker_gender=cur.speaker_gender or prev.speaker_gender,
        voice_id=cur.voice_id or prev.voice_id,
        speech_onset_sec=split_t,
    )
    return new_prev, new_cur
    return new_prev, new_cur


def is_stitch_orphan_segment(seg: AsrSegment) -> bool:
    """다음 절의 첫 어절이 VAD 이음매 무음 앞단에 고립된 고아 세그먼트인지 판별합니다."""
    txt = (seg.text or "").strip()
    if not txt or _is_non_speech_tag(txt) or ends_with_sentence_punct(txt):
        return False
    if is_standalone_short_utterance(txt):
        return False
    dur = max(0.0, float(seg.end_sec) - float(seg.start_sec))
    if dur > 1.25:
        return False
    if _has_cjk_text(txt, seg.language):
        return len(txt) <= 4
    tokens = [t for t in txt.split() if t]
    if not (1 <= len(tokens) <= 2) or len(txt) > 12:
        return False
    last_tok = tokens[-1].lower().rstrip(",;:")
    return (
        len(txt) <= 3
        or "'" in txt
        or "’" in txt
        or last_tok in EN_DANGLING_TAIL_WORDS
        or (len(tokens) == 1 and tokens[0].isalpha())
    )


def _try_merge_stitch_orphan_pair(
    prev: AsrSegment,
    cur: AsrSegment,
    *,
    max_duration_sec: float,
    max_cjk_chars: int,
    max_latin_chars: int,
) -> Optional[AsrSegment]:
    """무음 경계 앞쪽에 고립된 1~2어절 고아 세그먼트를 후속 발화 직전으로 끌어와 병합합니다."""
    if not is_stitch_orphan_segment(prev):
        return None
    p_txt = (prev.text or "").strip()
    c_txt = (cur.text or "").strip()
    if not c_txt or _is_non_speech_tag(c_txt):
        return None
    gap = float(cur.start_sec) - float(prev.end_sec)
    # 0.45s 미만 연속 발화는 일반 절 병합(_should_coalesce_pair)으로 처리해 시작 시각(0.0s 등)을 보존
    if gap < 0.45 or gap > 5.5:
        return None

    prev_dur = max(0.0, float(prev.end_sec) - float(prev.start_sec))
    if prev.speaker and cur.speaker and prev.speaker != cur.speaker and prev_dur > 0.75:
        return None

    combined_text = f"{p_txt}{c_txt}"
    lang_hint = prev.language or cur.language
    is_cjk = _has_cjk_text(combined_text, lang_hint)
    spaceless = is_spaceless_cjk(lang_hint, combined_text)
    last_tok = p_txt.lower().split()[-1].rstrip(",;:") if p_txt.split() else ""
    has_continuation_cue = (
        (not spaceless and c_txt[:1].islower())
        or (spaceless and c_txt.startswith(JA_CONTINUATION_PREFIXES))
        or "'" in p_txt
        or "’" in p_txt
        or last_tok in EN_DANGLING_TAIL_WORDS
        or len(p_txt) <= 3
    )
    if gap > 0.35 and not has_continuation_cue:
        return None

    joined_text = (
        f"{p_txt}{c_txt}"
        if (spaceless and not p_txt.endswith((" ", ",", ".", "!", "?", "…")))
        else f"{p_txt} {c_txt}".strip()
    )
    char_limit = (max_cjk_chars if is_cjk else max_latin_chars) + 12
    if len(joined_text) > char_limit:
        return None

    per_char = 0.14 if is_cjk else 0.09
    est_dur = min(0.55, max(0.18, len(p_txt) * per_char))
    cur_start = float(cur.start_sec)
    new_start = round(max(float(prev.start_sec), cur_start - est_dur), 3)
    if float(cur.end_sec) - new_start > max_duration_sec + 1.5:
        return None

    shifted_prev_words: list[AsrWord] = []
    if prev.words:
        n_w = len(prev.words)
        step = max(0.05, max(0.05 * n_w, cur_start - new_start) / n_w)
        for i, w in enumerate(prev.words):
            ws = round(new_start + i * step, 3)
            we = round(min(cur_start, new_start + (i + 1) * step), 3)
            shifted_prev_words.append(
                AsrWord(
                    start_sec=ws,
                    end_sec=max(ws + 0.03, we),
                    text=w.text,
                    probability=w.probability,
                )
            )
    combined_words = shifted_prev_words + list(cur.words or [])

    if prev.no_speech_prob is not None and cur.no_speech_prob is not None:
        no_speech: Optional[float] = min(prev.no_speech_prob, cur.no_speech_prob)
    else:
        no_speech = cur.no_speech_prob if cur.no_speech_prob is not None else prev.no_speech_prob

    return AsrSegment(
        index=prev.index,
        start_sec=new_start,
        end_sec=round(max(float(cur.end_sec), new_start + 0.1), 3),
        text=joined_text,
        language=cur.language or prev.language,
        avg_logprob=_weighted_logprob(prev, cur),
        no_speech_prob=no_speech,
        words=combined_words,
        speaker=cur.speaker or prev.speaker,
        speaker_gender=cur.speaker_gender or prev.speaker_gender,
        voice_id=cur.voice_id or prev.voice_id,
        speech_onset_sec=new_start,
    )


def coalesce_asr_segments(
    segments: Sequence[AsrSegment],
    *,
    max_gap_sec: float = 0.35,
    max_duration_sec: float = 5.8,
    max_cjk_chars: int = 38,
    max_latin_chars: int = 92,
) -> list[AsrSegment]:
    """미완성 구절·짧은 파편 세그먼트를 번역/TTS 친화적 절·문장 단위로 병합합니다."""
    if not segments:
        return []

    ordered = sorted(segments, key=lambda s: (float(s.start_sec), float(s.end_sec)))
    # 동일 화자(S1) 미완결 발화 사이에 0.12s 이내로 끼인 초단편(<0.9s, <=3단어)의 화자·성별 오분류 스무딩
    if len(ordered) >= 3:
        smoothed = list(ordered)
        for idx in range(1, len(smoothed) - 1):
            p_seg, m_seg, n_seg = smoothed[idx - 1], smoothed[idx], smoothed[idx + 1]
            if not (p_seg.speaker and n_seg.speaker and p_seg.speaker == n_seg.speaker):
                continue
            if m_seg.speaker == p_seg.speaker:
                continue
            m_txt = (m_seg.text or "").strip()
            p_txt = (p_seg.text or "").strip()
            m_dur = max(0.0, float(m_seg.end_sec) - float(m_seg.start_sec))
            gap_l = float(m_seg.start_sec) - float(p_seg.end_sec)
            gap_r = float(n_seg.start_sec) - float(m_seg.end_sec)
            if (
                m_txt
                and m_dur < 0.90
                and -0.15 <= gap_l <= 0.12
                and -0.15 <= gap_r <= 0.12
                and not ends_with_sentence_punct(p_txt)
                and not ends_with_sentence_punct(m_txt)
                and (len(m_txt) <= 5 if _has_cjk_text(m_txt, m_seg.language) else len(m_txt.split()) <= 3)
            ):
                smoothed[idx] = replace(
                    m_seg,
                    speaker=p_seg.speaker,
                    speaker_gender=p_seg.speaker_gender,
                    voice_id=p_seg.voice_id,
                )
        ordered = smoothed
    coalesced: list[AsrSegment] = []

    for item in ordered:
        txt = (item.text or "").strip()
        if not txt:
            continue
        if not coalesced:
            coalesced.append(item)
            continue
        prev = coalesced[-1]
        carried = _try_carry_forward_sentence_tail(
            prev,
            item,
            max_gap_sec=max_gap_sec,
            max_duration_sec=max_duration_sec,
            max_cjk_chars=max_cjk_chars,
            max_latin_chars=max_latin_chars,
        )
        if carried is not None:
            coalesced[-1], next_seg = carried
            coalesced.append(next_seg)
            continue

        carried_dangling = _try_carry_forward_dangling_tail(
            prev,
            item,
            max_gap_sec=max_gap_sec,
            max_duration_sec=max_duration_sec,
            max_latin_chars=max_latin_chars,
        )
        if carried_dangling is not None:
            coalesced[-1], next_seg = carried_dangling
            coalesced.append(next_seg)
            continue

        stitch_merged = _try_merge_stitch_orphan_pair(
            prev,
            item,
            max_duration_sec=max_duration_sec,
            max_cjk_chars=max_cjk_chars,
            max_latin_chars=max_latin_chars,
        )
        if stitch_merged is not None:
            coalesced[-1] = stitch_merged
        elif _should_coalesce_pair(
            prev,
            item,
            max_gap_sec=max_gap_sec,
            max_duration_sec=max_duration_sec,
            max_cjk_chars=max_cjk_chars,
            max_latin_chars=max_latin_chars,
        ):
            spaceless = is_spaceless_cjk(prev.language or item.language, f"{prev.text}{item.text}")
            coalesced[-1] = _merge_two_segments(prev, item, spaceless=spaceless)
        else:
            updated_prev_txt, trimmed_item = trim_adjacent_phrase_overlap_pair(
                prev.text,
                float(prev.end_sec),
                item,
                max_gap_sec=max(max_gap_sec, 0.55),
            )
            if updated_prev_txt is not None:
                coalesced[-1] = replace(prev, text=updated_prev_txt)
            coalesced.append(trimmed_item)

    deduped = deduplicate_consecutive_stage_cues(coalesced)
    reindexed: list[AsrSegment] = []
    for idx, seg in enumerate(deduped, start=1):
        reindexed.append(
            AsrSegment(
                index=idx,
                start_sec=seg.start_sec,
                end_sec=seg.end_sec,
                text=seg.text,
                language=seg.language,
                avg_logprob=seg.avg_logprob,
                no_speech_prob=seg.no_speech_prob,
                words=seg.words,
                speaker=seg.speaker,
                speaker_gender=seg.speaker_gender,
                voice_id=seg.voice_id,
                speech_onset_sec=getattr(seg, "speech_onset_sec", None),
            )
        )
    return reindexed


def coalesce_if_fragmented(
    segments: Sequence[AsrSegment],
    *,
    is_auto: bool = False,
) -> list[AsrSegment]:
    """롤링 자동 자막(is_auto)이거나 짧은 큐(평균<2.2초)가 연속되면 절 단위로 정돈합니다."""
    if not segments:
        return []
    segs_list = list(segments)
    avg_dur = sum(max(0.0, s.end_sec - s.start_sec) for s in segs_list) / len(segs_list)
    word_aligned_cnt = sum(1 for s in segs_list if len(s.words or ()) >= 2)
    already_word_aligned = word_aligned_cnt >= max(1, int(len(segs_list) * 0.6)) and avg_dur >= 1.85
    if already_word_aligned:
        cleaned = deduplicate_consecutive_stage_cues(segs_list)
        if len(cleaned) == len(segs_list):
            return segs_list
        return [
            AsrSegment(
                index=idx,
                start_sec=s.start_sec,
                end_sec=s.end_sec,
                text=s.text,
                language=s.language,
                avg_logprob=s.avg_logprob,
                no_speech_prob=s.no_speech_prob,
                words=s.words,
                speaker=s.speaker,
                speaker_gender=s.speaker_gender,
                voice_id=s.voice_id,
                speech_onset_sec=getattr(s, "speech_onset_sec", None),
            )
            for idx, s in enumerate(cleaned, start=1)
        ]
    if is_auto:
        return coalesce_asr_segments(segs_list)
    if len(segs_list) >= 6 and avg_dur < 2.2:
        return coalesce_asr_segments(segs_list)
    return deduplicate_consecutive_stage_cues(segs_list)

