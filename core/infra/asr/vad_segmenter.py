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

CJK_LANG_CODES = frozenset({"ja", "zh", "yue", "ko"})
SPACELESS_CJK_LANG_CODES = frozenset({"ja", "zh", "yue"})
_SPACELESS_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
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

# 영문 구절 끝에서 홀로 끊기면 문맥이 파손되는 관사·전치사·조동사
EN_DANGLING_TAIL_WORDS = frozenset({
    "a", "an", "the", "my", "your", "his", "her", "our", "their", "its",
    "this", "that", "these", "those", "to", "of", "in", "on", "at", "for",
    "with", "by", "from", "as", "is", "are", "was", "were", "be", "been",
    "do", "does", "did", "don't", "doesn't", "didn't", "can't", "won't",
    "wouldn't", "couldn't", "shouldn't", "isn't", "aren't", "wasn't", "weren't",
    "and", "or", "but", "so", "if", "when", "while", "because", "although",
})

NON_SENTENCE_ABBREVS = (
    "mr.", "mrs.", "ms.", "dr.", "prof.", "sr.", "jr.",
    "st.", "vs.", "etc.", "e.g.", "i.e.", "u.s.", "u.k.", "no.",
)


@dataclass
class VadSpeechWindow:
    """Silero VAD가 추출한 연속 발화 오디오 구간."""

    start_sample: int
    end_sample: int
    start_sec: float
    end_sec: float
    audio: np.ndarray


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


def _compute_rms_envelope(
    audio_arr: np.ndarray,
    sample_rate: int,
    *,
    frame_ms: float = 20.0,
    hop_ms: float = 10.0,
) -> tuple[np.ndarray, int]:
    """20ms 윈도우·10ms 홉 기준의 고속 벡터화 RMS 에너지 포락선을 계산합니다."""
    if len(audio_arr) == 0 or sample_rate <= 0:
        return np.zeros(0, dtype=np.float32), 1
    hop = max(1, int(round(sample_rate * hop_ms / 1000.0)))
    win = max(hop, int(round(sample_rate * frame_ms / 1000.0)))
    if len(audio_arr) < win:
        rms = float(np.sqrt(np.mean(np.square(audio_arr, dtype=np.float64)) + 1e-12))
        return np.array([rms], dtype=np.float32), hop

    sq = np.square(audio_arr.astype(np.float64, copy=False))
    csum = np.concatenate(([0.0], np.cumsum(sq)))
    starts = np.arange(0, len(audio_arr) - win + 1, hop)
    ends = starts + win
    means = (csum[ends] - csum[starts]) / float(win)
    return np.sqrt(np.maximum(means, 0.0)).astype(np.float32), hop


def find_energy_valley_split(
    audio_arr: np.ndarray,
    sample_rate: int,
    min_sec: float,
    max_sec: float,
) -> int:
    """긴 발화 내부에서 음절 중간이 잘리지 않도록 가장 조용한 에너지 최저점(숨 고르기/휴지) 샘플을 찾습니다."""
    total_samples = len(audio_arr)
    if total_samples <= 1:
        return total_samples

    min_sample = max(1, min(total_samples - 1, int(round(min_sec * sample_rate))))
    max_sample = max(min_sample, min(total_samples, int(round(max_sec * sample_rate))))
    if max_sample <= min_sample:
        return max_sample

    segment = audio_arr[min_sample:max_sample]
    rms, hop = _compute_rms_envelope(segment, sample_rate)
    if len(rms) == 0:
        return (min_sample + max_sample) // 2

    # 지나치게 앞쪽만 잘리지 않도록 후보 후반부(무음/호흡 구간)에 완만한 선호도 부여
    n_frames = len(rms)
    if n_frames > 1:
        median_rms = float(np.median(rms)) + 1e-6
        pos_ratio = np.linspace(1.0, 0.88, n_frames, dtype=np.float32)
        score = rms * pos_ratio + (median_rms * 0.02 * (1.0 - np.linspace(0.0, 1.0, n_frames, dtype=np.float32)))
        best_frame = int(np.argmin(score))
    else:
        best_frame = 0

    win_half = max(0, int(round(sample_rate * 0.01)))
    split_sample = min_sample + best_frame * hop + win_half
    return max(min_sample, min(max_sample, split_sample))


def detect_speech_windows(
    audio_arr: np.ndarray,
    *,
    sample_rate: int = 16000,
    vad_params: Optional[dict[str, Any]] = None,
    max_chunk_sec: float = 12.0,
    min_chunk_sec: float = 0.08,
    pad_sec: float = 0.04,
    merge_gap_sec: float = 0.18,
) -> list[VadSpeechWindow]:
    """Silero VAD로 발화 구간을 추출하고, 긴 연속 발화는 에너지 최저점(Energy Valley) 기준으로 안전하게 분할합니다."""
    if audio_arr is None or len(audio_arr) == 0:
        return []
    mono = np.asarray(audio_arr, dtype=np.float32)
    if mono.ndim > 1:
        mono = mono.mean(axis=-1).astype(np.float32)

    total_samples = len(mono)
    params = dict(vad_params or {})
    threshold = float(params.get("threshold", 0.38))
    min_silence_ms = int(params.get("min_silence_duration_ms", 280))
    min_speech_ms = int(params.get("min_speech_duration_ms", 120))
    speech_pad_ms = int(params.get("speech_pad_ms", 160))

    raw_spans: list[dict[str, int]] = []
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        vad_opts = VadOptions(
            threshold=threshold,
            min_silence_duration_ms=min_silence_ms,
            min_speech_duration_ms=min_speech_ms,
            speech_pad_ms=speech_pad_ms,
        )
        raw_spans = get_speech_timestamps(mono, vad_opts, sampling_rate=sample_rate) or []
    except Exception as exc:
        logger.debug("Silero VAD 호출 폴백 (에너지 감지로 대체): %s", exc)
        # Silero ONNX가 없는 최소 환경에서도 단위 동작 보장
        rms, hop = _compute_rms_envelope(mono, sample_rate)
        if len(rms) > 0 and float(np.max(rms)) > 1e-4:
            raw_spans = [{"start": 0, "end": total_samples}]

    if not raw_spans:
        return []

    # 1단계: 너무 가까운 발화 구간 병합 (단, max_chunk_sec 이내)
    max_samples = max(int(round(max_chunk_sec * sample_rate)), sample_rate)
    merge_gap_samples = max(0, int(round(merge_gap_sec * sample_rate)))
    merged_spans: list[tuple[int, int]] = []
    for sp in raw_spans:
        st = max(0, int(sp.get("start", 0)))
        ed = min(total_samples, int(sp.get("end", st)))
        if ed <= st:
            continue
        if merged_spans and (st - merged_spans[-1][1]) <= merge_gap_samples:
            prev_st, _ = merged_spans[-1]
            if (ed - prev_st) <= max_samples:
                merged_spans[-1] = (prev_st, ed)
                continue
        merged_spans.append((st, ed))

    # 2단계: max_chunk_sec 초과 긴 구간은 음절 중간이 잘리지 않게 에너지 최저점에서 분할
    split_spans: list[tuple[int, int]] = []
    min_split_ratio = 0.48
    for st, ed in merged_spans:
        cur = st
        while cur < ed:
            if (ed - cur) <= max_samples:
                split_spans.append((cur, ed))
                break
            cur_sec = cur / float(sample_rate)
            min_sec = cur_sec + max_chunk_sec * min_split_ratio
            max_sec = min(ed / float(sample_rate), cur_sec + max_chunk_sec)
            split_at = find_energy_valley_split(mono, sample_rate, min_sec, max_sec)
            if split_at <= cur:
                split_at = min(ed, cur + max_samples)
            split_spans.append((cur, split_at))
            cur = split_at

    # 3단계: 최소 길이 필터 + 인접 윈도우와 겹치지 않는 미세 패딩 적용
    pad_samples = max(0, int(round(pad_sec * sample_rate)))
    min_samples = max(1, int(round(min_chunk_sec * sample_rate)))
    windows: list[VadSpeechWindow] = []
    for idx, (st, ed) in enumerate(split_spans):
        prev_bound = split_spans[idx - 1][1] if idx > 0 else 0
        next_bound = split_spans[idx + 1][0] if idx + 1 < len(split_spans) else total_samples
        p_st = max(prev_bound, st - pad_samples)
        p_ed = min(next_bound, ed + pad_samples)
        if (p_ed - p_st) < min_samples:
            continue
        windows.append(
            VadSpeechWindow(
                start_sample=p_st,
                end_sample=p_ed,
                start_sec=round(p_st / float(sample_rate), 3),
                end_sec=round(p_ed / float(sample_rate), 3),
                audio=mono[p_st:p_ed],
            )
        )
    return windows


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

    for idx, item in enumerate(raw_items):
        w_str, w_start, w_end, _ = item
        w_clean = w_str.strip()

        # [music] 같은 비언어 태그는 앞/뒤 대사와 섞이지 않도록 항상 단독 큐로 분리
        if _is_non_speech_tag(w_clean):
            if cur:
                groups.append(cur)
                cur = []
            groups.append([item])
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

            dangling_en_tail = (not is_cjk) and prev_low.rstrip(",;:") in EN_DANGLING_TAIL_WORDS
            next_cont = w_clean.startswith(CONTINUATION_PREFIXES)

            # 긴 문장은 쉼표/접속사에서 균형 있게 분할 (남은 문장이 너무 짧지 않을 때만)
            comma_thresh = 34 if not is_cjk else 18
            conj_thresh = 44 if not is_cjk else 24
            w_low = w_clean.lower().rstrip(".,!?;:")
            prev_comma = prev_clean.endswith((",", "、", ";", ":"))
            clause_split = False
            if not near_sent_end and not next_cont and not dangling_en_tail:
                if (prev_comma and cur_len >= comma_thresh) or (w_low in _CLAUSE_SPLIT_CONJUNCTIONS and cur_len >= conj_thresh):
                    rem_chars = 0
                    min_rem = 16 if not is_cjk else 6
                    for j in range(idx, min(len(raw_items), idx + 6)):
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
                and not next_cont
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
                    groups.append(cur)
                    cur = []

        cur.append(item)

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


def compute_chunk_energy_profile(
    audio_arr: np.ndarray,
    sample_rate: int = 16000,
) -> tuple[np.ndarray, float, float]:
    """오디오 청크의 10ms 단위 RMS 에너지 포락선과 배경 잡음 바닥(noise_floor)을 계산합니다."""
    if audio_arr is None or len(audio_arr) == 0 or sample_rate <= 0:
        return np.zeros(0, dtype=np.float32), 0.01, 1e-4
    mono = np.asarray(audio_arr, dtype=np.float32)
    if mono.ndim > 1:
        mono = mono.mean(axis=-1).astype(np.float32)
    rms_env, hop = _compute_rms_envelope(mono, sample_rate, frame_ms=20.0, hop_ms=10.0)
    if len(rms_env) == 0:
        return rms_env, 0.01, 1e-4
    hop_sec = hop / float(sample_rate)
    noise_floor = max(1e-4, float(np.percentile(rms_env, 20)))
    return rms_env, hop_sec, noise_floor


_SILERO_VAD_LOCK = threading.Lock()


@dataclass
class SpeechProfile:
    """청크 단위 10ms RMS 에너지 + 32ms Silero VAD 발화 확률 프로파일."""

    rms_env: np.ndarray
    hop_sec: float
    noise_floor: float
    vad_probs: np.ndarray
    vad_hop_sec: float


def load_wav_mono_16k(wav_path: Path | str, *, target_rate: int = 16000) -> Optional[np.ndarray]:
    """PCM16 WAV 파일을 16kHz 모노 float32 파형([-1.0, 1.0])으로 로드합니다."""
    path = Path(wav_path)
    if not path.is_file():
        return None
    try:
        with wave.open(str(path), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            n_frames = wf.getnframes()
            if n_frames <= 0 or sampwidth != 2:
                return None
            raw = wf.readframes(n_frames)
    except Exception:
        return None

    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)
    if framerate != target_rate and arr.size > 1:
        dur = arr.size / float(framerate)
        n_target = max(1, int(round(dur * target_rate)))
        x_old = np.linspace(0.0, 1.0, arr.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, n_target, endpoint=False)
        arr = np.interp(x_new, x_old, arr).astype(np.float32)
    return arr.reshape(-1)


def _compute_silero_vad_probs(
    audio_arr: np.ndarray,
    sample_rate: int = 16000,
) -> tuple[np.ndarray, float]:
    """Silero VAD 모델로 512샘플(32ms) 단위 발화 확률 시퀀스를 추론합니다."""
    arr = np.asarray(audio_arr, dtype=np.float32).reshape(-1)
    if arr.size < 512 or sample_rate != 16000:
        return np.zeros(0, dtype=np.float32), 0.032
    try:
        from faster_whisper.vad import get_vad_model

        window = 512
        pad = (window - (arr.size % window)) % window
        padded = np.pad(arr, (0, pad), mode="constant") if pad else arr
        with _SILERO_VAD_LOCK:
            vad_model = get_vad_model()
            probs = vad_model(padded)
        probs_1d = np.asarray(probs, dtype=np.float32).reshape(-1)
        return probs_1d, window / float(sample_rate)
    except Exception as exc:
        logger.debug("Silero VAD 확률 프로파일 추출 생략(RMS 폴백): %s", exc)
        return np.zeros(0, dtype=np.float32), 0.032


def compute_chunk_speech_profile(
    audio_arr: np.ndarray,
    sample_rate: int = 16000,
    *,
    use_silero: bool = True,
) -> SpeechProfile:
    """오디오 청크의 10ms RMS 에너지와 Silero VAD 발화 확률을 결합한 프로파일을 계산합니다."""
    rms_env, hop_sec, noise_floor = compute_chunk_energy_profile(audio_arr, sample_rate)
    if use_silero and len(rms_env) > 0:
        vad_probs, vad_hop_sec = _compute_silero_vad_probs(audio_arr, sample_rate)
    else:
        vad_probs, vad_hop_sec = np.zeros(0, dtype=np.float32), 0.032
    return SpeechProfile(
        rms_env=rms_env,
        hop_sec=hop_sec,
        noise_floor=noise_floor,
        vad_probs=vad_probs,
        vad_hop_sec=vad_hop_sec,
    )


def _group_active_islands(
    active_idx: np.ndarray,
    strength: np.ndarray,
    *,
    hop_sec: float,
    bridge_sec: float,
) -> list[tuple[int, int, float]]:
    """활성 프레임을 브리지 간격 내 하나의 발화 섬(start_idx, end_idx, strength_sum)으로 묶습니다."""
    bridge_frames = max(1, int(round(bridge_sec / hop_sec)))
    islands: list[tuple[int, int, float]] = []
    cur_s = int(active_idx[0])
    cur_e = int(active_idx[0])
    for idx_val in active_idx[1:]:
        idx_int = int(idx_val)
        if idx_int - cur_e <= bridge_frames:
            cur_e = idx_int
        else:
            slice_str = np.maximum(0.0, strength[cur_s : cur_e + 1])
            islands.append((cur_s, cur_e, float(np.sum(slice_str))))
            cur_s = idx_int
            cur_e = idx_int
    slice_str = np.maximum(0.0, strength[cur_s : cur_e + 1])
    islands.append((cur_s, cur_e, float(np.sum(slice_str))))
    return islands


def tighten_segment_to_active_speech(
    start_sec: float,
    end_sec: float,
    *,
    text: str,
    rms_env: np.ndarray,
    hop_sec: float,
    noise_floor: float,
    vad_probs: Optional[np.ndarray] = None,
    vad_hop_sec: float = 0.032,
    words: Optional[Sequence[AsrWord]] = None,
    head_min_trim_sec: float = 0.12,
    tail_min_trim_sec: float = 0.45,
    edge_pad_sec: float = 0.045,
) -> tuple[float, float, list[AsrWord]]:
    """Silero VAD 확률과 RMS 에너지를 결합해 선행 무음/잔향 꼬리를 제거하고 실제 음성 시작점에 스냅합니다."""
    orig_start = max(0.0, float(start_sec))
    orig_end = max(orig_start + 0.02, float(end_sec))
    orig_words = list(words or [])
    has_vad = vad_probs is not None and len(vad_probs) > 0 and vad_hop_sec > 0
    min_seg_dur = 0.40 if has_vad else 0.70
    if len(rms_env) < 12 or hop_sec <= 0 or (orig_end - orig_start) < min_seg_dur:
        return orig_start, orig_end, orig_words

    f0 = max(0, int(math.floor(orig_start / hop_sec)))
    f1 = min(len(rms_env), int(math.ceil(orig_end / hop_sec)))
    if f1 - f0 < 12:
        return orig_start, orig_end, orig_words

    seg_rms = rms_env[f0:f1]
    seg_peak = float(np.percentile(seg_rms, 85))
    if seg_peak <= 0.0:
        seg_peak = float(np.max(seg_rms))

    if has_vad:
        assert vad_probs is not None
        frame_times = (f0 + np.arange(len(seg_rms), dtype=np.float64) + 0.5) * hop_sec
        v_idx = np.clip(np.floor(frame_times / float(vad_hop_sec)).astype(np.int64), 0, len(vad_probs) - 1)
        seg_vad = vad_probs[v_idx]

        energy_gate = max(float(noise_floor) * 1.35, seg_peak * 0.20, 1e-4)
        loud_vad_gate = max(float(noise_floor) * 1.20, seg_peak * 0.12, 1e-4)
        active_mask = ((seg_vad >= 0.32) & (seg_rms >= energy_gate)) | (
            (seg_vad >= 0.60) & (seg_rms >= loud_vad_gate)
        )
        if not np.any(active_mask):
            # 아주 작은 속삭임 발화는 VAD 단독 임계값으로 폴백
            active_mask = seg_vad >= 0.42
        if not np.any(active_mask):
            return orig_start, orig_end, orig_words
        strength = np.maximum(0.0, seg_vad - 0.25) * np.maximum(seg_rms, 1e-4)
        bridge_sec = 0.25
    else:
        active_thresh = max(float(noise_floor) * 1.45, seg_peak * 0.16, 1e-4)
        active_mask = seg_rms >= active_thresh
        if not np.any(active_mask):
            return orig_start, orig_end, orig_words
        excess = np.maximum(0.0, seg_rms - active_thresh)
        strength = excess * excess
        bridge_sec = 0.35

    active_idx = np.flatnonzero(active_mask)
    if len(active_idx) == 0:
        return orig_start, orig_end, orig_words

    islands = _group_active_islands(active_idx, strength, hop_sec=hop_sec, bridge_sec=bridge_sec)
    total_mass = sum(item[2] for item in islands)
    if total_mass <= 0.0:
        return orig_start, orig_end, orig_words

    sig_islands = [
        item
        for item in islands
        if item[2] >= total_mass * 0.15 or ((item[1] - item[0] + 1) * hop_sec) >= 0.35
    ]
    if not sig_islands:
        sig_islands = [max(islands, key=lambda item: item[2])]

    # 스트리밍 Silero LSTM 잔향 꼬리(0.2~0.3s decay)나 짧은 선행 숨소리 섬 제거
    while len(sig_islands) >= 2:
        first_s, first_e, first_mass = sig_islands[0]
        second_s = sig_islands[1][0]
        first_dur = (first_e - first_s + 1) * hop_sec
        gap_after = (second_s - first_e - 1) * hop_sec
        rem_total = sum(item[2] for item in sig_islands)
        if first_dur < 0.30 and gap_after >= 0.22 and first_mass < rem_total * 0.22:
            sig_islands.pop(0)
        else:
            break

    core_start = max(orig_start, (f0 + sig_islands[0][0]) * hop_sec - edge_pad_sec)
    core_end = min(orig_end, (f0 + sig_islands[-1][1] + 1) * hop_sec + edge_pad_sec)

    new_start = round(core_start, 3) if (core_start - orig_start) >= head_min_trim_sec else orig_start
    new_end = round(core_end, 3) if (orig_end - core_end) >= tail_min_trim_sec else orig_end

    clean_txt = re.sub(r"\s+", "", text or "")
    is_cjk = bool(re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", clean_txt))
    min_keep = max(0.28, min(1.5, len(clean_txt) * (0.040 if is_cjk else 0.020)))
    if new_end - new_start < min_keep:
        return orig_start, orig_end, orig_words

    if new_start == orig_start and new_end == orig_end:
        return orig_start, orig_end, orig_words

    clamped_words: list[AsrWord] = []
    for w in orig_words:
        w_st = max(new_start, min(new_end - 0.02, float(w.start_sec)))
        w_ed = max(w_st + 0.02, min(new_end, float(w.end_sec)))
        clamped_words.append(
            AsrWord(
                text=w.text,
                start_sec=round(w_st, 3),
                end_sec=round(w_ed, 3),
                probability=w.probability,
            )
        )
    return new_start, new_end, clamped_words


def detect_speech_onset_in_profile(
    start_sec: float,
    end_sec: float,
    *,
    text: str,
    profile: SpeechProfile,
    profile_start_sec: float = 0.0,
    head_min_trim_sec: float = 0.12,
    edge_pad_sec: float = 0.045,
) -> float:
    """미리 계산된 SpeechProfile 윈도우 안에서 세그먼트의 실제 음성 시작 시각(절대 초)을 반환합니다."""
    orig_start = max(0.0, float(start_sec))
    orig_end = max(orig_start + 0.05, float(end_sec))
    local_start = max(0.0, orig_start - float(profile_start_sec))
    local_end = max(local_start + 0.05, orig_end - float(profile_start_sec))
    t_start, _, _ = tighten_segment_to_active_speech(
        local_start,
        local_end,
        text=text,
        rms_env=profile.rms_env,
        hop_sec=profile.hop_sec,
        noise_floor=profile.noise_floor,
        vad_probs=profile.vad_probs,
        vad_hop_sec=profile.vad_hop_sec,
        head_min_trim_sec=head_min_trim_sec,
        tail_min_trim_sec=9999.0,
        edge_pad_sec=edge_pad_sec,
    )
    abs_onset = max(orig_start, float(profile_start_sec) + t_start)
    max_safe = orig_end - 0.25 if (orig_end - orig_start) >= 0.35 else orig_start
    return round(min(abs_onset, max_safe), 3)
