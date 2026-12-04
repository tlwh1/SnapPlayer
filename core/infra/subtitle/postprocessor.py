"""WhisperJAV 스타일 자막 후처리 모듈.

비언어적 발성/침묵 구간에서 발생하는 Whisper 환각 루프(반복 문자열, 상용 크레딧 환각 등)를 제거하고,
타임스탬프 겹침을 보정하며, 한국어 자막 가독성을 위해 균형 잡힌 2줄 줄바꿈을 적용합니다.
"""

from __future__ import annotations

import re
from typing import Iterable

from core.domain.models import AsrSegment, SubtitleSegment
from core.infra.translation.prompt_utils import sanitize_translated_subtitle_text


# Whisper 계열 모델이 무음/잡음 구간에서 자주 생성하는 대표적 환각 패턴
_COMMON_HALLUCINATION_PATTERNS = [
    re.compile(r"^ご視聴ありがとうございました[。！!]*$"),
    re.compile(r"^[ぁ-んーっ]*視聴ありがとうございました[。！!]*$"),
    re.compile(r"^チャンネル登録.*お願いします[。！!]*$"),
    re.compile(r"^字幕.*お願いします[。！!]*$"),
    re.compile(r"^お疲れ様でした[。！!]*$"),
    re.compile(r"^Thanks for watching[.!]*$", re.IGNORECASE),
    re.compile(r"^Thank you for watching[.!]*$", re.IGNORECASE),
    re.compile(r"^Please subscribe[.!]*$", re.IGNORECASE),
    re.compile(r"^MBC\s*뉴스.*$"),
    re.compile(r"^시청해\s*주셔서\s*감사합니다[.!]*$"),
    re.compile(r"^[ぁ-んァ-ヶーa-zA-Z0-9\s、。,.!?！？…~～\-]{1}$"),
]

# 동일 문자 또는 짧은 어구가 4회 이상 반복되는 루프 탐지
_CHAR_REPEAT_RE = re.compile(r"(.)\1{5,}")
_PHRASE_REPEAT_RE = re.compile(r"(.{2,12}?)\s*\1{3,}")
_PUNCT_ONLY_RE = re.compile(r"^[\s\W_…・〜～\-ーㅡ─—><▶▷。、！？!?.,]+$")
_SHORT_KANA_FILLER_RE = re.compile(r"^[ぁ-んァ-ヶーっ]{1,3}[…、。！？!?~.\s]*$")
_SHORT_EN_FILLER_RE = re.compile(r"^(?:um+|uh+|er+|ah+|hmm+|mhm+|huh)[.,!?…\s]*$", re.IGNORECASE)
_LEADING_FILLER_RE = re.compile(
    r"^(?:(?:um+|uh+|er+)[,\s.]+)+(?=[A-Za-z0-9\"'])",
    re.IGNORECASE,
)
_STUTTER_WORD_RE = re.compile(r"\b([A-Za-z']{1,12})(?:\s+\1){2,}\b", re.IGNORECASE)


def is_low_confidence_filler(
    text: str,
    avg_logprob: float | None = None,
    no_speech_prob: float | None = None,
    *,
    duration_sec: float | None = None,
) -> bool:
    """저신뢰 비언어적 발성·무의미 구어 필러('うん', 'あっ', 'um', 'uh' 등) 여부를 판별합니다."""
    cleaned = text.strip()
    if not cleaned:
        return False
    is_en_filler = bool(_SHORT_EN_FILLER_RE.match(cleaned))
    is_filler = bool(_SHORT_KANA_FILLER_RE.match(cleaned) or is_en_filler)
    if not is_filler:
        return False
    # Parakeet TDT/Qwen 등 logprob 미제공 백엔드에서 0.75초 이하 초단독 비언어 추임새('Uh', 'Um')는 자막 제외
    if is_en_filler and duration_sec is not None and duration_sec <= 0.75:
        return True
    if no_speech_prob is not None and no_speech_prob > 0.45:
        return True
    if avg_logprob is not None and avg_logprob < -0.52:
        return True
    return False


def clean_colloquial_asr_text(text: str) -> str:
    """구어 전사의 선두 단독 필러('um, ', 'uh, ')와 3회 이상 말더듬 반복을 보수적으로 정제합니다."""
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return ""
    # 'um, actually ...' 같은 선두 비언어 추임새만 제거 (단독 추임새-only 문장은 유지)
    stripped = _LEADING_FILLER_RE.sub("", cleaned).strip()
    if stripped:
        cleaned = stripped
    # 'I I I think' -> 'I think' (3회 이상 연달아 같은 단어를 더듬은 경우만 1회로 축약)
    cleaned = _STUTTER_WORD_RE.sub(r"\1", cleaned)
    return cleaned


def is_hallucinated_text(text: str) -> bool:
    """ASR 원문 텍스트가 환각 루프 또는 무의미한 기호인지 판별합니다."""
    cleaned = text.strip()
    if not cleaned:
        return True
    if _PUNCT_ONLY_RE.match(cleaned):
        return True
    for pattern in _COMMON_HALLUCINATION_PATTERNS:
        if pattern.match(cleaned):
            return True
    if _CHAR_REPEAT_RE.search(cleaned):
        return True
    if _PHRASE_REPEAT_RE.search(cleaned):
        return True
    return False


def normalize_repetitions(text: str) -> str:
    """부분 반복 구문을 자연스럽게 1~2회로 축약합니다."""
    cleaned = re.sub(r"\s+", " ", text).strip()
    cleaned = re.sub(r"([ぁ-んァ-ヶ가-힣a-zA-Z]{2,8})\1{2,}", r"\1\1", cleaned)
    return cleaned


class RepeatedSpeechFilter:
    """인접한 동일 전사가 같은 오디오 구간을 대부분 공유할 때만 중복으로 처리합니다."""

    def __init__(self) -> None:
        self.previous: tuple[str, float, float, str] | None = None

    def is_duplicate(self, text: str, segment: AsrSegment) -> bool:
        start, end = segment.start_sec, segment.end_sec
        if self.previous is not None:
            prior_text, prior_start, prior_end, speaker = self.previous
            overlap = min(end, prior_end) - max(start, prior_start)
            span = max(end, prior_end) - min(start, prior_start)
            if (
                text == prior_text and span > 0 and overlap >= 0.8 * span
                and not (speaker and segment.speaker and speaker != segment.speaker)
            ):
                return True
        self.previous = (text, start, end, segment.speaker)
        return False


def filter_asr_segments(
    segments: Iterable[AsrSegment],
    *,
    enable_hallucination_filter: bool = True,
) -> list[AsrSegment]:
    """ASR 세그먼트 목록에서 환각/중복/비정상 구간을 제거하고 인덱스를 재정렬합니다."""
    filtered: list[AsrSegment] = []
    repeat_filter = RepeatedSpeechFilter()

    for seg in segments:
        raw_text = seg.text.strip()
        if not raw_text:
            continue
        if seg.end_sec <= seg.start_sec:
            continue

        if enable_hallucination_filter:
            if is_hallucinated_text(raw_text) or is_low_confidence_filler(
                raw_text, seg.avg_logprob, seg.no_speech_prob
            ):
                continue
            raw_text = normalize_repetitions(clean_colloquial_asr_text(raw_text))
            if repeat_filter.is_duplicate(raw_text, seg):
                continue

        filtered.append(
            AsrSegment(
                index=len(filtered) + 1,
                start_sec=seg.start_sec,
                end_sec=seg.end_sec,
                text=raw_text,
                language=seg.language,
                avg_logprob=seg.avg_logprob,
                no_speech_prob=seg.no_speech_prob,
                words=seg.words,
                speaker=getattr(seg, "speaker", ""),
                speaker_gender=getattr(seg, "speaker_gender", ""),
                voice_id=getattr(seg, "voice_id", ""),
                speech_onset_sec=getattr(seg, "speech_onset_sec", None),
            )
        )
    return filtered


def wrap_korean_subtitle(text: str, max_line_chars: int = 22, *, target_lang: str = "ko") -> str:
    """목표 언어 문자 폭에 맞춰 자막을 균형 잡힌 2줄(필요 시 다중 줄)로 분할합니다."""
    cleaned = sanitize_translated_subtitle_text(re.sub(r"\s+", " ", text or "").strip())
    tgt_base = (target_lang or "ko").split("-")[0].strip().lower()
    eff_max = max_line_chars if tgt_base in ("ko", "ja", "zh", "yue") else max(int(max_line_chars), 44)
    if max_line_chars <= 0 or len(cleaned) <= eff_max:
        return cleaned

    words = cleaned.split(" ")
    if len(words) == 1:
        # 띄어쓰기가 없는 긴 문자열은 중앙 부근에서 분할
        mid = len(cleaned) // 2
        return f"{cleaned[:mid]}\n{cleaned[mid:]}"

    # 2줄로 균형 있게 분할할 수 있는 경우 최적 공백 위치 선택
    if len(cleaned) <= eff_max * 2 + 4:
        best_split = -1
        best_score = float("inf")
        running = ""
        for idx, word in enumerate(words[:-1]):
            running = f"{running} {word}".strip()
            left = running
            right = " ".join(words[idx + 1 :])
            if len(left) <= eff_max + 3 and len(right) <= eff_max + 3:
                score = abs(len(left) - len(right))
                if score < best_score:
                    best_score = score
                    best_split = idx
        if best_split != -1:
            left = " ".join(words[: best_split + 1])
            right = " ".join(words[best_split + 1 :])
            return f"{left}\n{right}"

    # 2줄 초과 시 greedy line wrap
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= eff_max or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return "\n".join(lines)


def postprocess_subtitle_segments(
    segments: list[SubtitleSegment],
    *,
    max_line_chars: int = 22,
    min_duration_sec: float = 0.0,
    max_duration_sec: float | None = None,
) -> list[SubtitleSegment]:
    """번역된 자막 세그먼트의 타임스탬프 겹침을 해소하고 줄바꿈을 정돈합니다."""
    if not segments:
        return []

    ordered = sorted(segments, key=lambda s: (s.start_sec, s.end_sec))
    result: list[SubtitleSegment] = []

    for idx, seg in enumerate(ordered):
        start = max(0.0, seg.start_sec)
        end = seg.end_sec if seg.end_sec > start else start + 0.2
        if end - start < min_duration_sec:
            end = start + min_duration_sec
        if max_duration_sec is not None and end - start > max_duration_sec:
            end = start + max_duration_sec

        # 다음 자막 시작 시간과 겹치지 않도록 클리핑
        if idx + 1 < len(ordered):
            next_start = max(0.0, ordered[idx + 1].start_sec)
            if end > next_start and next_start > start + 0.25:
                end = next_start - 0.02

        wrapped_ko = wrap_korean_subtitle(
            seg.translated_text,
            max_line_chars=max_line_chars,
            target_lang=seg.target_lang,
        )
        result.append(
            SubtitleSegment(
                index=len(result) + 1,
                start_sec=round(start, 3),
                end_sec=round(end, 3),
                source_text=seg.source_text.strip(),
                translated_text=wrapped_ko,
                source_lang=seg.source_lang,
                target_lang=seg.target_lang,
                tier=getattr(seg, "tier", "final"),
                speaker=getattr(seg, "speaker", ""),
                speaker_gender=getattr(seg, "speaker_gender", ""),
                voice_id=getattr(seg, "voice_id", ""),
                speech_onset_sec=getattr(seg, "speech_onset_sec", None),
            )
        )
    return result
