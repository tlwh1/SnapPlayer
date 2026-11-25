"""공용 Silero VAD 사전 발화 구간 분리 및 에너지 기반 강제 정렬 보조 모듈.

Faster-Whisper와 Qwen3-ASR 어댑터가 동일한 발화 구간 감지·무음 구간의
에너지 최저점(Energy Valley) 분할·다중 자막 큐 정렬 로직을 공유하도록 분리한
인프라 유틸리티입니다.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import re
import threading
from typing import Any, Optional, Sequence
import wave

import numpy as np

from core.domain.models import AsrWord
from core.logger import get_logger


logger = get_logger("substream.asr.vad_segmenter")

from core.infra.asr.speech_profile import (
    SpeechProfile,
    VadSpeechWindow,
    _compute_rms_envelope,
    _compute_silero_vad_probs,
    _group_active_islands,
    compute_chunk_energy_profile,
    compute_chunk_speech_profile,
    detect_speech_onset_in_profile,
    detect_speech_windows,
    find_energy_valley_split,
    load_wav_mono_16k,
    snap_chunk_wav_to_tail_silence,
    tighten_segment_to_active_speech,
)

CJK_LANG_CODES = frozenset({"ja", "zh", "yue", "ko"})
SPACELESS_CJK_LANG_CODES = frozenset({"ja", "zh", "yue"})
_SPACELESS_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_JA_KANA_CHAR_RE = re.compile(r"[\u3040-\u30ff]")
_JA_KANJI_TAIL_RE = re.compile(r"[\u4e00-\u9fff]$")
_JA_KANJI_HEAD_RE = re.compile(r"^[\u4e00-\u9fff]")
_JA_KATA_TAIL_RE = re.compile(r"[\u30a1-\u30f6ー]$")
_JA_KATA_HEAD_RE = re.compile(r"^[\u30a1-\u30f6ー]")
_JA_SMALL_OR_LONG_HEAD_RE = re.compile(r"^[ーっゃゅょぁぃぅぇぉゎッャュョァィゥェォヮんン]")
_JA_NUM_TAIL_RE = re.compile(r"[0-9０-９一二三四五六七八九十百千万億]$")
_JA_UNIT_HEAD_RE = re.compile(r"^(?:人|分|時|日|月|年|回|個|本|枚|円|歳|才|番|割|倍|つ|名|社|件|度|％|%|km|cm|mm|m|kg|g)")
_JA_PARTICLE_ENDINGS = (
    "けれども", "けれど", "ながら", "から", "まで", "より", "けど", "ので", "のに", "とか", "など",
    "は", "が", "を", "に", "で", "と", "へ", "も", "し", "て",
)
_JA_AUXILIARY_AFTER_TE = ("いる", "いた", "い", "ある", "しま", "くる", "いく", "みる", "おる", "てる", "おく", "おい")
_JA_NO_ATTACH_PARTICLE_HEADS = ("は", "も", "の", "が", "を", "に", "で", "と", "へ", "や")
_HANGUL_CHAR_RE = re.compile(r"[\uac00-\ud7af]")

# 일본어 후속 문장에 붙어야 자연스러운 조사·어미·접속사 (앞에서 분할 금지)
JA_CONTINUATION_PREFIXES = (
    "て", "で", "に", "を", "が", "は", "も", "の", "と", "へ", "や",
    "か", "ね", "よ", "わ", "さ", "な", "ぞ", "ぜ", "し", "た", "だ",
    "かな", "かも", "って", "から", "けど", "けれど", "ので", "のに",
    "です", "ます", "ない", "たい", "よう", "そう", "らしい", "てる",
    "ている", "ちゃう", "じゃ", "じゃん", "。", "！", "？", "!", "?", "、", ",", ";", ":",
)

# 영문 축약어 접미 토큰 (앞 단어와 분리 금지)
EN_CONTRACTION_PREFIXES = ("'t", "'s", "'re", "'ve", "'ll", "'d", "'m", "n't")

CONTINUATION_PREFIXES = JA_CONTINUATION_PREFIXES + EN_CONTRACTION_PREFIXES

# 영문 쉼표 직후 새 절(분사구문 등)을 여는 타동사·분사 시작어
_EN_CLAUSE_PARTICIPLE_STARTERS = frozenset({
    "using", "making", "taking", "giving", "showing", "including",
    "creating", "keeping", "leaving", "trying", "adding", "removing",
    "getting", "having", "putting", "setting", "letting", "finding",
})

# 영문 구절 끝에서 홀로 끊기면 문맥이 파손되는 관사·전치사·조동사·부사·타동사분사
EN_DANGLING_TAIL_WORDS = frozenset({
    "a", "an", "the", "my", "your", "his", "her", "our", "their", "its",
    "this", "that", "these", "those", "to", "of", "in", "on", "at", "for",
    "with", "by", "from", "as", "into", "onto", "upon", "through", "without",
    "about", "around", "against", "between", "among", "before", "after",
    "is", "are", "was", "were", "be", "been", "being",
    "am", "can", "will", "would", "could", "should", "may", "might", "must",
    "have", "has", "had",
    "do", "does", "did", "don't", "doesn't", "didn't", "can't", "won't",
    "wouldn't", "couldn't", "shouldn't", "isn't", "aren't", "wasn't", "weren't",
    "not", "no", "never", "really", "just", "very", "quite", "still", "already", "almost",
    "both", "either", "neither", "than", "who", "whom", "whose", "which",
    "and", "or", "but", "so", "if", "when", "while", "because", "although", "unless", "until", "since",
}) | _EN_CLAUSE_PARTICIPLE_STARTERS

NON_SENTENCE_ABBREVS = (
    "mr.", "mrs.", "ms.", "dr.", "prof.", "sr.", "jr.",
    "st.", "vs.", "etc.", "e.g.", "i.e.", "u.s.", "u.k.", "no.",
)



def is_cjk_language(lang: Optional[str]) -> bool:
    """언어 코드가 CJK(한·중·일) 계열인지 반환합니다."""
    code = (lang or "").split("-")[0].strip().lower()
    return code in CJK_LANG_CODES


def is_spaceless_cjk(lang: Optional[str], text: str = "") -> bool:
    """일본어·중국어처럼 어절 띄어쓰기 없이 붙여서 분할·결합해야 하는 언어인지 판정합니다 (한국어 제외)."""
    code = (lang or "").split("-")[0].strip().lower()
    if code == "ko":
        return False
    if text:
        if _HANGUL_CHAR_RE.search(text) and not _SPACELESS_CJK_CHAR_RE.search(text):
            return False
        if _SPACELESS_CJK_CHAR_RE.search(text):
            return True
    return code in SPACELESS_CJK_LANG_CODES


def default_max_chars_for_lang(lang: Optional[str]) -> int:
    """언어권(CJK 36자 vs 영어·라틴 84자)에 맞는 단일 자막 큐 최대 글자 수를 반환합니다."""
    return 36 if is_cjk_language(lang) else 84


def ends_with_sentence_punct(text: str) -> bool:
    """약어(Mr., e.g. 등)를 제외한 실제 문장 종결 부호로 끝나는지 검사합니다."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    lower = cleaned.lower()
    if any(lower.endswith(abbr) for abbr in NON_SENTENCE_ABBREVS):
        return False
    return cleaned.endswith(("。", "！", "？", ".", "!", "?", "…"))




def _split_transcript_into_cues(text: str, *, lang: str, max_chars: int) -> list[str]:
    """원문 텍스트를 문장/구절 부호와 언어별 최대 길이 기준으로 자연스럽게 분할합니다."""
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return []

    # 1단계: 종결 부호 뒤 분할 (일본어/중국어 무공백 종결 + 영어 공백 종결)
    raw_sentences = [
        part.strip()
        for part in re.split(r"(?<=[。！？…])|(?<=[.!?])\s+", cleaned)
        if part and part.strip()
    ]
    if not raw_sentences:
        raw_sentences = [cleaned]

    cues: list[str] = []
    cjk = is_cjk_language(lang)
    spaceless = is_spaceless_cjk(lang, cleaned)
    for sent in raw_sentences:
        if len(sent) <= max_chars:
            cues.append(sent)
            continue

        # 2단계: 긴 문장은 쉼표/휴지 구두점 단위로 1차 세분화
        sub_parts = [
            p.strip()
            for p in (re.split(r"(?<=[、,;:])", sent) if spaceless else re.split(r"(?<=[、,;:])\s+", sent))
            if p and p.strip()
        ]
        if len(sub_parts) > 1:
            buf = ""
            for p in sub_parts:
                sep = "" if (not buf or spaceless) else " "
                if len(buf) + len(sep) + len(p) <= max_chars or len(buf) < 5:
                    buf = f"{buf}{sep}{p}"
                else:
                    cues.append(buf)
                    buf = p
            if buf:
                if cues and spaceless and buf.startswith(JA_CONTINUATION_PREFIXES) and len(buf) <= 4:
                    cues[-1] = f"{cues[-1]}{buf}"
                else:
                    cues.append(buf)
            continue

        # 3단계: 공백/글자 기준 균등 분할 (한국어·영문은 어절 공백 기준, 일본어·중국어는 조사 앞 절단 회피)
        if not spaceless and " " in sent:
            words = sent.split(" ")
            buf = ""
            for w in words:
                cand = f"{buf} {w}".strip() if buf else w
                if len(cand) <= max_chars or len(buf) < (5 if cjk else 8):
                    buf = cand
                else:
                    cues.append(buf)
                    buf = w
            if buf:
                cues.append(buf)
        else:
            pos = 0
            while pos < len(sent):
                end = min(len(sent), pos + max_chars)
                if end < len(sent) and spaceless:
                    # 바로 다음 글자가 조사/어미면 뒤까지 포함해 자연스럽게 끊기
                    while end < len(sent) and end - pos < max_chars + 4 and sent[end:].startswith(JA_CONTINUATION_PREFIXES):
                        end += 1
                piece = sent[pos:end].strip()
                if piece:
                    cues.append(piece)
                pos = end

    return [c for c in cues if c]


def _build_pseudo_words(cue_text: str, start_sec: float, end_sec: float, *, cjk: bool) -> list[AsrWord]:
    """큐 내부 텍스트에 비례 타임스탬프 AsrWord 목록을 생성합니다."""
    spaceless = cjk and not (" " in cue_text or bool(_HANGUL_CHAR_RE.search(cue_text)))
    tokens = list(cue_text) if spaceless else [tok for tok in cue_text.split(" ") if tok]
    if not tokens:
        return []
    span = max(0.05, end_sec - start_sec)
    weights = [max(1, len(tok)) for tok in tokens]
    total_w = float(sum(weights))
    words: list[AsrWord] = []
    cur = start_sec
    for idx, (tok, w) in enumerate(zip(tokens, weights)):
        word_text = tok if (spaceless or idx == 0) else f" {tok}"
        dur = span * (w / total_w)
        nxt = end_sec if idx == len(tokens) - 1 else min(end_sec, cur + dur)
        words.append(AsrWord(text=word_text, start_sec=round(cur, 3), end_sec=round(max(cur + 0.01, nxt), 3)))
        cur = nxt
    return words


def align_text_by_punctuation_and_energy(
    text: str,
    audio_arr: Optional[np.ndarray],
    start_sec: float,
    end_sec: float,
    *,
    lang: str = "ja",
    sample_rate: int = 16000,
    max_chars: Optional[int] = None,
) -> list[tuple[float, float, str, list[AsrWord]]]:
    """문장/구절 부호와 오디오 RMS 에너지 분포를 결합해 다중 자막 큐의 시작·종료 시각을 정밀 배분합니다."""
    eff_max = max_chars if max_chars is not None else default_max_chars_for_lang(lang)
    cues = _split_transcript_into_cues(text, lang=lang, max_chars=eff_max)
    if not cues:
        return []

    eff_start = float(start_sec)
    eff_end = max(eff_start + 0.05, float(end_sec))
    cjk = is_cjk_language(lang)

    # 오디오 앞뒤 실제 무음 패딩을 살짝 조여 발화 시작·종료 싱크 개선
    rms_env: Optional[np.ndarray] = None
    hop_sec = 0.01
    if audio_arr is not None and len(audio_arr) > 0:
        rms_env, hop = _compute_rms_envelope(np.asarray(audio_arr, dtype=np.float32), sample_rate)
        if len(rms_env) >= 4:
            hop_sec = hop / float(sample_rate)
            peak = float(np.max(rms_env))
            if peak > 1e-4:
                active = np.where(rms_env >= peak * 0.12)[0]
                if len(active) > 0:
                    lead_trim = min(0.35, float(active[0]) * hop_sec)
                    tail_trim = min(0.35, float(max(0, len(rms_env) - 1 - active[-1])) * hop_sec)
                    trimmed_start = eff_start + lead_trim
                    trimmed_end = eff_end - tail_trim
                    if trimmed_end - trimmed_start >= max(0.35, 0.25 * len(cues)):
                        eff_start, eff_end = trimmed_start, trimmed_end

    if len(cues) == 1:
        words = _build_pseudo_words(cues[0], eff_start, eff_end, cjk=cjk)
        return [(round(eff_start, 3), round(eff_end, 3), cues[0], words)]

    # 글자 길이 가중치와 활성 음성 에너지 분포를 결합해 큐 경계 시각 계산
    char_weights = np.array([max(2, len(c)) for c in cues], dtype=np.float64)
    cum_ratios = np.cumsum(char_weights) / float(np.sum(char_weights))

    boundary_times = [eff_start]
    total_dur = eff_end - eff_start
    if rms_env is not None and len(rms_env) >= len(cues) * 4:
        # 음성이 실제로 존재하는 누적 에너지(1차 완만한floor 포함) 기준으로 매핑 + 최저점 미세 스냅
        energy = np.maximum(rms_env.astype(np.float64), float(np.max(rms_env)) * 0.08 + 1e-6)
        cum_e = np.cumsum(energy)
        cum_e = cum_e / float(cum_e[-1])
        win_dur = max(0.05, float(end_sec) - float(start_sec))
        for ratio in cum_ratios[:-1]:
            # 글자 비례(40%) + 누적 에너지 비례(60%) 혼합
            raw_t = eff_start + total_dur * float(ratio)
            e_idx = int(np.searchsorted(cum_e, float(ratio)))
            e_t = float(start_sec) + win_dur * (e_idx / float(max(1, len(cum_e) - 1)))
            cand_t = max(eff_start + 0.08, min(eff_end - 0.08, 0.4 * raw_t + 0.6 * e_t))
            # 후보 주변 +-0.22초 내에서 에너지 최저점(휴지) 스냅
            center_frame = int(round(((cand_t - float(start_sec)) / max(0.05, win_dur)) * (len(rms_env) - 1)))
            radius = max(1, int(round(0.22 / hop_sec)))
            lo = max(1, center_frame - radius)
            hi = min(len(rms_env) - 1, center_frame + radius)
            if hi > lo:
                valley_f = lo + int(np.argmin(rms_env[lo : hi + 1]))
                valley_t = float(start_sec) + valley_f * hop_sec
                if abs(valley_t - cand_t) <= 0.25:
                    cand_t = valley_t
            prev_t = boundary_times[-1]
            cand_t = max(prev_t + 0.22, min(eff_end - 0.20, cand_t))
            boundary_times.append(cand_t)
    else:
        for ratio in cum_ratios[:-1]:
            cand_t = max(boundary_times[-1] + 0.15, eff_start + total_dur * float(ratio))
            boundary_times.append(min(eff_end - 0.10, cand_t))
    boundary_times.append(eff_end)

    aligned: list[tuple[float, float, str, list[AsrWord]]] = []
    for i, cue in enumerate(cues):
        cs = round(boundary_times[i], 3)
        ce = round(max(boundary_times[i] + 0.05, boundary_times[i + 1]), 3)
        words = _build_pseudo_words(cue, cs, ce, cjk=cjk)
        aligned.append((cs, ce, cue, words))
    return aligned


_NON_SENTENCE_ABBREVS = frozenset({
    "mr.", "mrs.", "ms.", "dr.", "prof.", "sr.", "jr.", "st.",
    "no.", "vol.", "fig.", "e.g.", "i.e.", "etc.", "vs.", "u.s.", "u.k.", "a.m.", "p.m.",
})
_CLAUSE_SPLIT_CONJUNCTIONS = frozenset({
    "and", "but", "or", "so", "because", "although", "while", "since",
    "if", "when", "where", "which", "instead", "unless", "whereas",
})
# 구두점 없는 자동 자막에서 절 끝(tail)에 2단어로 매달리기 쉬운 접속사+주어/관사 쌍
_EN_DANGLING_PAIR_HEADS = frozenset({
    "as", "because", "when", "while", "if", "unless", "until", "since",
    "although", "though", "whereas", "that", "so", "and", "but", "or", "which",
})
_EN_DANGLING_PAIR_TAILS = frozenset({
    "it", "he", "she", "we", "they", "you", "i",
    "this", "that", "these", "those", "there",
    "is", "are", "was", "were", "can", "will", "would", "could", "should",
    "a", "an", "the", "my", "your", "his", "her", "our", "their",
})
_EN_BACKTRACK_CLAUSE_STARTERS = _CLAUSE_SPLIT_CONJUNCTIONS | _EN_CLAUSE_PARTICIPLE_STARTERS | frozenset({
    "as", "also", "however", "therefore", "then", "now", "actually", "basically",
    "otherwise", "meanwhile", "furthermore", "moreover",
})
_EN_COMMA_CLAUSE_OPENERS = _CLAUSE_SPLIT_CONJUNCTIONS | _EN_CLAUSE_PARTICIPLE_STARTERS | frozenset({
    "who", "whom", "whose", "that", "as", "then", "now",
})


def find_en_dangling_tail_count(tokens: Sequence[str]) -> int:
    """영문 토큰 열 끝에 매달려 다음 절로 넘겨야 할 불완전 꼬리 토큰 수(0~2)를 반환합니다."""
    if len(tokens) < 2:
        return 0
    last = tokens[-1].strip().lower().rstrip(",;:")
    prev = tokens[-2].strip().lower().rstrip(",;:")
    if not last or ends_with_sentence_punct(tokens[-1].rstrip()):
        return 0
    if prev in _EN_DANGLING_PAIR_HEADS and last in _EN_DANGLING_PAIR_TAILS:
        return 2
    if last in EN_DANGLING_TAIL_WORDS:
        return 1
    return 0


def _split_group_at_clean_boundary(
    cur: list[tuple[str, float, float, float]],
    *,
    is_cjk: bool,
    spaceless: bool,
    preserve_subword_spaces: bool,
    min_left_chars: int,
    prefer_backtrack: bool,
) -> tuple[list[tuple[str, float, float, float]], list[tuple[str, float, float, float]]]:
    """구두점 없는 긴 큐 분할 시 불완전 꼬리(예: `as it`)를 뒤로 넘기고 자연스러운 절 경계로 역추적합니다."""
    if is_cjk or len(cur) < 4:
        return cur, []

    def _left_len(split_idx: int) -> int:
        return len(
            _join_word_group_text(
                cur[:split_idx],
                spaceless=spaceless,
                preserve_subword_spaces=preserve_subword_spaces,
            )
        )

    # 1) 앞/중간에 가까운 쉼표(',', ';', ':')가 있고 직후 1~3단어만 꼬리로 매달린 경우 쉼표 경계로 우선 역추적
    #    (예: "But it also works the other way, using" -> "But it also works the other way," / "using")
    tok_strs = [x[0].strip() for x in cur]
    for k in range(len(cur) - 1, max(1, len(cur) - 4), -1):
        if tok_strs[k - 1].endswith((",", ";", ":")) and k >= 3 and _left_len(k) >= min_left_chars:
            return cur[:k], cur[k:]

    # 2) 끝 1~2토큰이 `as it`, `that we`, `and`, `the`, `using` 등 불완전 꼬리면 즉시 다음 큐로 넘김
    tail_cnt = find_en_dangling_tail_count(tok_strs)
    if tail_cnt > 0 and len(cur) - tail_cnt >= 2:
        cand_idx = len(cur) - tail_cnt
        if _left_len(cand_idx) >= min_left_chars:
            return cur[:cand_idx], cur[cand_idx:]

    if not prefer_backtrack or len(cur) < 6:
        return cur, []

    # 3) 길이 초과 분할 시 뒤쪽 절반 안에서 쉼표, 내부 휴지(>=0.24s) 또는 절 접속사 경계 탐색
    best_comma_idx = -1
    best_pause_idx = -1
    best_pause_gap = 0.0
    best_clause_idx = -1
    start_scan = max(2, len(cur) // 2 - 1)
    for k in range(len(cur) - 1, start_scan - 1, -1):
        prev_tok = tok_strs[k - 1].lower().rstrip(",;:")
        prev_raw = tok_strs[k - 1]
        if prev_tok in EN_DANGLING_TAIL_WORDS and not prev_raw.endswith((",", ";", ":")):
            continue
        if k >= 2 and not prev_raw.endswith((",", ";", ":")) and find_en_dangling_tail_count(tok_strs[:k]) > 0:
            continue
        if _left_len(k) < min_left_chars:
            continue
        if prev_raw.endswith((",", ";", ":")) and k >= 3:
            if best_comma_idx < 0:
                best_comma_idx = k
        if k >= len(cur) - 1:
            continue
        internal_gap = cur[k][1] - cur[k - 1][2]
        if internal_gap >= 0.24 and internal_gap > best_pause_gap:
            best_pause_gap = internal_gap
            best_pause_idx = k
        w_low = tok_strs[k].lower().rstrip(".,!?;:")
        nxt_low = tok_strs[k + 1].lower().rstrip(".,!?;:") if k + 1 < len(tok_strs) else ""
        is_two_word_starter = (w_low in {"this", "that", "it", "here", "there"} and nxt_low in {"is", "was", "means"}) or (
            w_low in {"we", "you"} and nxt_low in {"also", "can", "need", "have", "should"}
        )
        # 명사절 'is that / means that' 뒤에서 새 주어구가 시작되면 앞 절까지만 남기고 뒤로 이월
        is_post_complementizer = (
            k >= 2
            and prev_tok == "that"
            and tok_strs[k - 2].lower() in {"is", "was", "means", "mean", "think", "believe", "know"}
        )
        if best_clause_idx < 0 and (
            w_low in _EN_BACKTRACK_CLAUSE_STARTERS or is_two_word_starter or is_post_complementizer
        ):
            best_clause_idx = k

    if best_comma_idx > 0:
        return cur[:best_comma_idx], cur[best_comma_idx:]
    if best_pause_idx > 0:
        return cur[:best_pause_idx], cur[best_pause_idx:]
    if best_clause_idx > 0:
        return cur[:best_clause_idx], cur[best_clause_idx:]
    return cur, []


def _is_natural_ja_particle_boundary(prev2_tok: str, left_tok: str, right_tok: str) -> bool:
    """문자열 끝 단독 판정을 피하고 앞뒤 토큰 문맥을 고려해 자연스러운 일본어 조사·접속 경계인지 판별합니다."""
    if not left_tok or not right_tok:
        return False
    if _JA_SMALL_OR_LONG_HEAD_RE.search(right_tok):
        return False
    if right_tok.startswith(_JA_NO_ATTACH_PARTICLE_HEADS):
        return False
    matched_ending = ""
    for ending in _JA_PARTICLE_ENDINGS:
        if left_tok.endswith(ending):
            matched_ending = ending
            break
    if not matched_ending:
        return False
    # 1글자 토큰이 한자/가타카나 등 독립 어간 일부일 수 있고 직전 토큰 문맥도 비어있으면 신중히 배제
    if len(left_tok) == 1 and left_tok in {"し", "て", "で", "と", "に"}:
        if not prev2_tok:
            return False
    # 'て/で + いる/ある/しまう/くる/いく/みる' 보조용언 결합 내부는 떼지 않음
    if matched_ending in {"て", "で"} and right_tok.startswith(_JA_AUXILIARY_AFTER_TE):
        return False
    # 'と' 뒤가 'いう/思/言/か' 인용 동사/조사 연결이면 가급적 붙여서 유지
    if matched_ending == "と" and right_tok.startswith(("いう", "思", "言", "か", "し")):
        return False
    return True


def score_ja_word_boundary(
    prev2_tok: str,
    left_tok: str,
    right_tok: str,
    b_gap: float,
    *,
    pause_gap: float = 0.42,
) -> tuple[float, str]:
    """일본어 인접 토큰 경계(left_tok | right_tok)의 분할 비용과 판별 사유를 계산합니다."""
    score = 0.0
    reason = "shifted_clean"

    if left_tok.endswith(("。", "！", "？", ".", "!", "?")):
        score -= 8.0
        reason = "punct"
    elif left_tok.endswith(("、", ",", "：", ":")):
        score -= 5.5
        reason = "comma"
    elif b_gap >= pause_gap:
        score -= 4.5 + min(2.0, b_gap)
        reason = "pause"
    elif b_gap >= 0.18:
        score -= 2.2
        reason = "short_pause"

    if _is_natural_ja_particle_boundary(prev2_tok, left_tok, right_tok):
        score -= 2.6
        if reason == "shifted_clean":
            reason = "particle"

    if _JA_SMALL_OR_LONG_HEAD_RE.search(right_tok) and b_gap < 0.36:
        score += 11.0
    if _JA_NUM_TAIL_RE.search(left_tok) and _JA_UNIT_HEAD_RE.search(right_tok) and b_gap < 0.28:
        score += 10.5
    if _JA_KANJI_TAIL_RE.search(left_tok) and _JA_KANJI_HEAD_RE.search(right_tok) and b_gap < 0.25:
        short_kanji_pair = len(left_tok) <= 2 and len(right_tok) <= 2
        score += 9.5 if short_kanji_pair else 6.0
    if _JA_KATA_TAIL_RE.search(left_tok) and _JA_KATA_HEAD_RE.search(right_tok) and b_gap < 0.25:
        score += 8.5

    return score, reason


def choose_ja_split_index(
    raw_items: Sequence[tuple[str, float, float, float]],
    *,
    group_start: int,
    base_idx: int,
    eff_max_chars: int,
    eff_max_dur: float,
    pause_gap: float = 0.42,
    search_radius: int = 4,
    soft_char_slack: int = 4,
    soft_dur_slack: float = 0.6,
) -> tuple[int, str]:
    """일본어 자막 큐 분할 시 ±search_radius 토큰 범위에서 단어 내부 절단을 피하는 최적 분할점을 선택합니다.

    안전한 대안이 없으면 기존 `base_idx`로 폴백하고 사유를 함께 반환합니다.
    """
    n = len(raw_items)
    if base_idx <= group_start + 1 or base_idx >= n:
        return base_idx, "fallback_boundary_edge"

    lo = max(group_start + 2, base_idx - search_radius)
    hi = min(n - 1, base_idx + search_radius)
    base_chars = sum(len(x[0].strip()) for x in raw_items[group_start:base_idx])
    base_dur = raw_items[base_idx - 1][2] - raw_items[group_start][1]

    best_k = base_idx
    best_score = float("inf")
    best_reason = "fallback_no_clean_alternative"

    for k in range(lo, hi + 1):
        left_slice = raw_items[group_start:k]
        l_chars = sum(len(x[0].strip()) for x in left_slice)
        l_dur = left_slice[-1][2] - left_slice[0][1]
        if l_chars < 6:
            continue
        # 기본 분할점(k == base_idx)은 기존 한도 초과 상태여도 폴백 비교 대상으로 허용
        if k != base_idx:
            if l_chars > max(eff_max_chars + soft_char_slack, base_chars):
                continue
            if l_dur > max(eff_max_dur + soft_dur_slack, base_dur):
                continue

        left_tok = raw_items[k - 1][0].strip()
        right_tok = raw_items[k][0].strip()
        prev2_tok = raw_items[k - 2][0].strip() if (k - group_start) >= 2 else ""
        b_gap = raw_items[k][1] - raw_items[k - 1][2]

        score, reason = score_ja_word_boundary(
            prev2_tok,
            left_tok,
            right_tok,
            b_gap,
            pause_gap=pause_gap,
        )

        # 거리 및 소프트 상한 초과 페널티
        score += abs(k - base_idx) * 0.45
        if l_chars > eff_max_chars:
            score += (l_chars - eff_max_chars) * 0.9
        if l_dur > eff_max_dur:
            score += (l_dur - eff_max_dur) * 3.5

        if score < best_score - 1e-6:
            best_score = score
            best_k = k
            best_reason = reason

    if best_k == base_idx and best_score >= 4.0:
        best_reason = "fallback_no_clean_alternative"
        logger.debug(
            "일본어 경계 폴백 유지: base=%d (%s|%s) score=%.2f reason=%s",
            base_idx,
            raw_items[base_idx - 1][0].strip(),
            raw_items[base_idx][0].strip(),
            best_score,
            best_reason,
        )
    elif best_k != base_idx:
        logger.debug(
            "일본어 경계 이동: %d->%d (%s|%s -> %s|%s) score=%.2f reason=%s",
            base_idx,
            best_k,
            raw_items[base_idx - 1][0].strip(),
            raw_items[base_idx][0].strip(),
            raw_items[best_k - 1][0].strip(),
            raw_items[best_k][0].strip(),
            best_score,
            best_reason,
        )
    return best_k, best_reason
_STANDALONE_SHORT_UTTERANCES = frozenset({
    "yes", "no", "yeah", "yep", "nope", "nah", "ok", "okay", "alright",
    "right", "sure", "wait", "stop", "hey", "hi", "hello", "bye",
    "thanks", "sorry", "please", "wow", "oh", "ah", "uh", "um", "hmm",
    "well", "cool", "nice", "good", "great", "fine", "really", "actually",
    "はい", "いいえ", "うん", "ううん", "えっ", "あっ", "おお", "いや", "そう",
    "よし", "すごい", "ありがとう", "ごめん", "すみません", "ちょっと", "待って",
    "是", "好", "对", "不", "谢谢", "嗯", "啊",
    "네", "예", "아니요", "응", "어", "아", "오", "와", "잠깐", "고마워",
})
_NON_SPEECH_STAGE_RE = re.compile(r"^(?:\[[^\]]+\]|\([^)]+\)|♪+)$")


def is_clean_comma_clause_split(prev_text: str, next_text: str) -> bool:
    """쉼표로 완결된 영문 독립 절과 후속 독립 절/분사구문 사이는 억지 재합본하지 않고 분리 유지할지 판별합니다."""
    p_clean = (prev_text or "").strip()
    n_clean = (next_text or "").strip()
    if not p_clean or not n_clean or not p_clean.endswith((",", ";", ":")):
        return False
    combined_text = f"{p_clean} {n_clean}"
    if _HANGUL_CHAR_RE.search(combined_text) or _SPACELESS_CJK_CHAR_RE.search(combined_text):
        return False
    p_tokens = p_clean.rstrip(".,!?;:\"' ").split()
    n_tokens = n_clean.split()
    if len(p_tokens) < 4 or len(p_clean) < 24 or len(n_tokens) < 4 or len(n_clean) < 22:
        return False
    if len(combined_text) <= 62:
        return False
    last_tok = p_tokens[-1].lower()
    return last_tok not in EN_DANGLING_TAIL_WORDS


def is_standalone_short_utterance(text: str) -> bool:
    """짧더라도 단독 추임새·응답어로서 독립 자막으로 분리하는 편이 자연스러운지 확인합니다."""
    clean = (text or "").strip().lower().strip(".,!?;:\"'“”‘’()[]")
    if not clean:
        return False
    return clean in _STANDALONE_SHORT_UTTERANCES


def _reanchor_items_before(
    items: list[tuple[str, float, float, float]],
    next_start: float,
    *,
    is_cjk: bool,
) -> list[tuple[str, float, float, float]]:
    """침묵 이음매 앞단에 고립된 고아 토큰(들)을 후속 발화 직전으로 끌어옵니다."""
    joined_len = sum(len(t[0].strip()) for t in items) + (0 if is_cjk else max(0, len(items) - 1))
    per_char = 0.14 if is_cjk else 0.09
    est_dur = min(0.55, max(0.16, joined_len * per_char))
    base_start = max(items[0][1], next_start - est_dur)
    step = max(0.05, (max(base_start + 0.05 * len(items), next_start) - base_start) / max(1, len(items)))
    shifted: list[tuple[str, float, float, float]] = []
    for k, tok in enumerate(items):
        a_s = base_start + k * step
        a_e = base_start + (k + 1) * step
        shifted.append((tok[0], a_s, a_e, tok[3]))
    return shifted


def _is_non_speech_tag(token: str) -> bool:
    """`[music]`, `[박수]`, `♪` 같은 단독 무대·음향 태그 토큰인지 확인합니다."""
    clean = (token or "").strip()
    return bool(clean and _NON_SPEECH_STAGE_RE.fullmatch(clean))


def _clean_asr_word_text(raw: Any) -> str:
    """ASR 단어 토큰에서 UTF-8 깨짐 대체 문자(\\ufffd)와 그 직전의 잘못된 선행 공백을 정화합니다."""
    text = str(raw or "")
    # UTF-8 다중바이트 분리 직전 공백(예: " \ufffd박수는")은 어절 경계가 아니므로 함께 제거
    text = re.sub(r"^\s+\ufffd+", "", text)
    return text.replace("\ufffd", "")


def _extract_word_fields(w: Any) -> tuple[str, float, float, float]:
    """`AsrWord` 및 `faster-whisper` Word 객체를 `(raw_text, start, end, prob)`로 정규화합니다."""
    if hasattr(w, "text"):
        txt = _clean_asr_word_text(getattr(w, "text", ""))
        st = float(getattr(w, "start_sec", 0.0) or 0.0)
        ed = float(getattr(w, "end_sec", st) or st)
    else:
        txt = _clean_asr_word_text(getattr(w, "word", ""))
        st = float(getattr(w, "start", 0.0) or 0.0)
        ed = float(getattr(w, "end", st) or st)
    prob = float(getattr(w, "probability", 1.0) or 1.0)
    return txt, st, max(st, ed), prob


def _join_word_group_text(
    grp: Sequence[tuple[str, float, float, float]],
    *,
    spaceless: bool,
    preserve_subword_spaces: bool,
) -> str:
    """언어·토크나이저 특성에 맞게 단어/서브워드 그룹의 띄어쓰기를 복원·결합합니다."""
    if spaceless:
        return "".join(x[0].strip() for x in grp).strip()
    if preserve_subword_spaces:
        buf_s = ""
        for x in grp:
            raw_piece = x[0]
            piece_clean = raw_piece.strip()
            if not piece_clean:
                continue
            if not buf_s or piece_clean.startswith((",", ".", "!", "?", ";", ":", "'")):
                buf_s += piece_clean
            elif raw_piece[:1].isspace():
                buf_s += f" {piece_clean}"
            else:
                buf_s += piece_clean
        return re.sub(r"\s+", " ", buf_s).strip()
    buf_s = ""
    for x in grp:
        piece = x[0].strip()
        if not piece:
            continue
        if not buf_s or piece.startswith((",", ".", "!", "?", ";", ":", "'")):
            buf_s += piece
        else:
            buf_s += f" {piece}"
    return buf_s.strip()


def join_asr_words_text(words: Sequence[Any], *, lang: Optional[str] = None) -> str:
    """단어 타임스탬프 배열을 언어·토크나이저 특성에 맞게 공백을 보존해 원문 문자열로 결합합니다."""
    items = [_extract_word_fields(w) for w in (words or ())]
    items = [it for it in items if it[0].strip()]
    if not items:
        return ""
    sample_text = "".join(it[0] for it in items[:60])
    spaceless = is_spaceless_cjk(lang, sample_text)
    preserve_subword_spaces = (not spaceless) and any(it[0][:1].isspace() for it in items)
    return _join_word_group_text(
        items,
        spaceless=spaceless,
        preserve_subword_spaces=preserve_subword_spaces,
    )


def split_words_to_cues(
    words: Sequence[Any],
    *,
    lang: str = "ja",
    max_dur: float = 5.5,
    pause_gap: float = 0.42,
    max_chars: Optional[int] = None,
) -> list[tuple[float, float, str, Optional[float], list[AsrWord]]]:
    """단어 타임스탬프 시퀀스를 문장 부호·호흡 휴지·절 경계 기준의 자연스러운 자막 큐로 분할합니다.

    VideoLingo / WhisperX / stable-ts 방식의 Lookahead 종결 유예와 균형 쉼표 분할을 적용해
    `"out."`, `"you."` 같은 0.4초 고립 꼬리나 문장 중간 단절을 최소화합니다.
    """
    raw_items = [_extract_word_fields(w) for w in words]
    raw_items = [item for item in raw_items if item[0].strip()]
    if not raw_items:
        return []

    sample_text = "".join(item[0] for item in raw_items[:60])
    is_cjk = is_cjk_language(lang) or bool(re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", sample_text))
    spaceless = is_spaceless_cjk(lang, sample_text)
    lang_base = (lang or "").split("-")[0].strip().lower()
    has_ja_kana = bool(_JA_KANA_CHAR_RE.search(sample_text))
    is_ja = (lang_base not in {"zh", "yue", "ko", "en"}) and (has_ja_kana or lang_base == "ja")
    preserve_subword_spaces = (not spaceless) and any(it[0][:1].isspace() for it in raw_items)
    if max_chars is None:
        eff_max_chars = default_max_chars_for_lang(lang) if is_cjk else 88
    else:
        eff_max_chars = int(max_chars) if is_cjk else max(int(max_chars), 84)
    eff_max_dur = max_dur if is_cjk else max(max_dur, 5.8)

    groups: list[list[tuple[str, float, float, float]]] = []
    cur: list[tuple[str, float, float, float]] = []

    def _cur_joined_len(buf: list[tuple[str, float, float, float]]) -> int:
        if spaceless:
            return sum(len(x[0].strip()) for x in buf)
        if preserve_subword_spaces:
            return len(_join_word_group_text(buf, spaceless=False, preserve_subword_spaces=True))
        return len(" ".join(x[0].strip() for x in buf))

    def _is_sentence_end_token(tok: str) -> bool:
        s = tok.rstrip()
        if not ends_with_sentence_punct(s):
            return False
        low = s.strip().lower()
        if low in _NON_SENTENCE_ABBREVS or re.fullmatch(r"[A-Za-z]\.", s.strip()):
            return False
        return True

    idx = 0
    while idx < len(raw_items):
        item = raw_items[idx]
        w_str, w_start, w_end, _ = item
        w_clean = w_str.strip()

        # [music] 같은 비언어 태그는 앞/뒤 대사와 섞이지 않도록 항상 단독 큐로 분리
        if _is_non_speech_tag(w_clean):
            if cur:
                groups.append(cur)
                cur = []
            groups.append([item])
            idx += 1
            continue
        if cur and len(cur) == 1 and _is_non_speech_tag(cur[0][0].strip()):
            groups.append(cur)
            cur = []

        if cur:
            prev = cur[-1]
            prev_text = prev[0].rstrip()
            prev_clean = prev_text.strip()
            prev_low = prev_clean.lower()
            gap = w_start - prev[2]
            cur_dur = w_end - cur[0][1]
            cur_len = _cur_joined_len(cur)

            prev_punct = _is_sentence_end_token(prev_text) and cur_len >= 2
            min_pause_len = 12 if not is_cjk else 6
            hard_pause_gap = max(0.95, pause_gap * 2.2)
            hard_acoustic_pause = gap >= hard_pause_gap
            acoustic_pause = hard_acoustic_pause or (
                gap >= pause_gap
                and (cur_len >= min_pause_len or prev_clean.endswith((",", "、", ";", ":")))
            )

            # 앞쪽 짧은 거리(+28 Latin / +10 CJK) 안에 문장이 곧 끝나면 중간 절단 유예
            lookahead_cap = 28 if not is_cjk else 10
            near_sent_end = False
            ahead_chars = 0
            for j in range(idx, min(len(raw_items), idx + 8)):
                t_j = raw_items[j][0].strip()
                ahead_chars += len(t_j) + (0 if is_cjk else 1)
                if _is_sentence_end_token(t_j) and ahead_chars <= lookahead_cap and (raw_items[j][2] - cur[0][1]) <= eff_max_dur + 1.4:
                    near_sent_end = True
                    break

            dangling_en_tail = (not is_cjk) and (
                prev_low.rstrip(",;:") in EN_DANGLING_TAIL_WORDS
                or (
                    len(cur) >= 2
                    and find_en_dangling_tail_count([x[0].strip() for x in cur[-2:]]) > 0
                )
            )
            next_cont = w_clean.startswith(CONTINUATION_PREFIXES)

            # 긴 문장은 쉼표/접속사에서 균형 있게 분할 (남은 문장이 너무 짧지 않을 때만)
            # 단, 쉼표 뒤가 분사구문('using ...')이나 관계·접속절('which/because/when ...')이면
            # 왼쪽 절이 24자(4단어) 이상일 때부터 쉼표에서 분할해 꼬리 매달림 방지
            w_low = w_clean.lower().rstrip(".,!?;:")
            if is_cjk:
                comma_thresh = 18
                min_comma_words = 2
            elif w_low in _EN_COMMA_CLAUSE_OPENERS:
                comma_thresh = 24
                min_comma_words = 4
            else:
                comma_thresh = 34
                min_comma_words = 4
            conj_thresh = 44 if not is_cjk else 24
            prev_comma = prev_clean.endswith((",", "、", ";", ":"))
            clause_split = False
            if not near_sent_end and not next_cont:
                comma_ok = prev_comma and cur_len >= comma_thresh and len(cur) >= min_comma_words
                conj_ok = (
                    (not prev_comma)
                    and (not dangling_en_tail)
                    and (w_low in _CLAUSE_SPLIT_CONJUNCTIONS and cur_len >= conj_thresh)
                )
                # 'is that / means that' 뒤에서 이미 긴 절(>=42자)이 열리고 뒷절도 38자 이상이면 새 절을 뒤 큐로 이월
                complement_that_split = (
                    (not is_cjk)
                    and cur_len >= 42
                    and len(cur) >= 7
                    and prev_low.rstrip(",;:") == "that"
                    and len(cur) >= 2
                    and cur[-2][0].strip().lower() in {"is", "was", "means", "mean", "think", "believe", "know"}
                )
                if comma_ok or conj_ok or complement_that_split:
                    rem_chars = 0
                    min_rem = 38 if (complement_that_split and not comma_ok and not conj_ok) else (16 if not is_cjk else 6)
                    scan_limit = 10 if complement_that_split else 6
                    for j in range(idx, min(len(raw_items), idx + scan_limit)):
                        rem_chars += len(raw_items[j][0].strip()) + (0 if is_cjk else 1)
                        if _is_sentence_end_token(raw_items[j][0]):
                            break
                    if rem_chars >= min_rem:
                        clause_split = True

            min_hard_len = 22 if not is_cjk else 10
            length_limit = (
                (cur_dur > eff_max_dur or cur_len + len(w_clean) + (0 if is_cjk else 1) > eff_max_chars)
                and cur_len >= min_hard_len
                and not near_sent_end
                and (is_ja or not next_cont)
                and not dangling_en_tail
            )

            if prev_punct or acoustic_pause or clause_split or length_limit:
                cur_text_joined = _join_word_group_text(
                    cur,
                    spaceless=spaceless,
                    preserve_subword_spaces=preserve_subword_spaces,
                )
                cur_span = cur[-1][2] - cur[0][1]
                is_stitch_orphan = (
                    not prev_punct
                    and acoustic_pause
                    and gap >= 0.70
                    and 1 <= len(cur) <= 2
                    and cur_span <= 1.25
                    and cur_len <= (12 if not is_cjk else 4)
                    and not is_standalone_short_utterance(cur_text_joined)
                    and (
                        cur_len <= 2
                        or (not is_cjk and w_clean[:1].islower())
                        or next_cont
                        or dangling_en_tail
                        or "'" in cur_text_joined
                        or "’" in cur_text_joined
                    )
                )
                # DTW가 1~2글자 또는 축약형/첫 어절 토큰('I'm', 'One' 등)을 침묵 이음매 앞단에
                # 잘못 배치한 경우, 단독 자막으로 쪼개지 않고 뒤 그룹 발화 직전으로 끌어와 합칩니다.
                if (
                    hard_acoustic_pause and len(cur) == 1 and cur_len <= 2 and (cur[0][2] - cur[0][1]) >= 0.85
                ) or is_stitch_orphan:
                    cur = _reanchor_items_before(cur, w_start, is_cjk=is_cjk)
                elif (
                    hard_acoustic_pause
                    and len(cur) >= 2
                    and len(cur[-1][0].strip()) <= 2
                    and (cur[-1][2] - cur[-1][1]) >= 0.85
                    and not _is_sentence_end_token(cur[-1][0])
                ):
                    orphan = cur.pop()
                    reanchored = _reanchor_items_before([orphan], w_start, is_cjk=is_cjk)
                    groups.append(cur)
                    cur = reanchored
                else:
                    if not prev_punct and (length_limit or (acoustic_pause and not hard_acoustic_pause)):
                        if is_ja:
                            group_start = idx - len(cur)
                            best_k, _reason = choose_ja_split_index(
                                raw_items,
                                group_start=group_start,
                                base_idx=idx,
                                eff_max_chars=eff_max_chars,
                                eff_max_dur=eff_max_dur,
                                pause_gap=pause_gap,
                            )
                            if best_k < idx:
                                back = idx - best_k
                                groups.append(cur[:-back])
                                cur = cur[-back:]
                            elif best_k > idx:
                                cur.extend(raw_items[idx:best_k])
                                groups.append(cur)
                                cur = []
                                idx = best_k
                                continue
                            else:
                                groups.append(cur)
                                cur = []
                        else:
                            left_grp, carry_grp = _split_group_at_clean_boundary(
                                cur,
                                is_cjk=is_cjk,
                                spaceless=spaceless,
                                preserve_subword_spaces=preserve_subword_spaces,
                                min_left_chars=min_hard_len,
                                prefer_backtrack=bool(length_limit),
                            )
                            groups.append(left_grp)
                            cur = carry_grp
                    else:
                        groups.append(cur)
                        cur = []

        cur.append(item)
        idx += 1

    if cur:
        # 고립 꼬리 토큰(1~2어절, 예: "seconds.")은 간격이 짧으면 직전 그룹에 흡수
        tail_len = _cur_joined_len(cur)
        max_tail = 11 if not is_cjk else 7
        max_group_dur = 7.2 if not is_cjk else 6.6
        if (
            groups
            and not _is_non_speech_tag(groups[-1][0][0].strip())
            and not _is_non_speech_tag(cur[0][0].strip())
            and not _is_sentence_end_token(groups[-1][-1][0])
            and (tail_len <= 2 or (len(cur) <= (2 if not is_cjk else 1) and tail_len <= max_tail))
        ):
            prev_end = groups[-1][-1][2]
            prev_start = groups[-1][0][1]
            if (cur[0][1] - prev_end) < 0.65 and (cur[-1][2] - prev_start) <= max_group_dur:
                groups[-1].extend(cur)
            else:
                groups.append(cur)
        else:
            groups.append(cur)

    chunks: list[tuple[float, float, str, Optional[float], list[AsrWord]]] = []
    for grp in groups:
        if not grp:
            continue
        txt = _join_word_group_text(
            grp,
            spaceless=spaceless,
            preserve_subword_spaces=preserve_subword_spaces,
        )
        if not txt:
            continue
        probs = [x[3] for x in grp if x[3] > 0]
        avg_prob = round(sum(probs) / len(probs), 4) if probs else None
        asr_words = [
            AsrWord(
                text=x[0],
                start_sec=round(x[1], 3),
                end_sec=round(max(x[1] + 0.02, x[2]), 3),
                probability=x[3],
            )
            for x in grp
        ]
        chunks.append((round(grp[0][1], 3), round(max(grp[0][1] + 0.05, grp[-1][2]), 3), txt, avg_prob, asr_words))
    return chunks


def build_aligned_segments(
    text: str,
    audio_arr: Optional[np.ndarray],
    start_sec: float,
    end_sec: float,
    *,
    lang: str = "ja",
    forced_words: Optional[Sequence[AsrWord]] = None,
    sample_rate: int = 16000,
    max_chars: Optional[int] = None,
    max_dur: float = 5.5,
    pause_gap: float = 0.42,
) -> list[tuple[float, float, str, list[AsrWord]]]:
    """강제 정렬 단어 타임스탬프가 있으면 이를 우선 사용하고, 없으면 구두점·에너지 정렬로 분할합니다."""
    eff_max = max_chars if max_chars is not None else default_max_chars_for_lang(lang)
    words = [w for w in (forced_words or []) if (w.text or "").strip()]
    if len(words) < 2:
        return align_text_by_punctuation_and_energy(
            text,
            audio_arr,
            start_sec,
            end_sec,
            lang=lang,
            sample_rate=sample_rate,
            max_chars=eff_max,
        )

    chunks = split_words_to_cues(
        words,
        lang=lang,
        max_dur=max_dur,
        pause_gap=pause_gap,
        max_chars=eff_max,
    )
    cues = [(st, ed, txt, w_list) for st, ed, txt, _prob, w_list in chunks]
    if not cues:
        return align_text_by_punctuation_and_energy(
            text,
            audio_arr,
            start_sec,
            end_sec,
            lang=lang,
            sample_rate=sample_rate,
            max_chars=eff_max,
        )
    return cues


