"""기존 자막 트랙(로컬 MKV/MP4 내장 자막 및 유튜브 CC) 추출·파싱 모듈.

영상 파일 내부의 텍스트 자막 스트림 또는 유튜브 .info.json 메타데이터의
기존 자막(제작자 CC / 자동 생성 CC)을 감지해 ASR 단계를 생략하고
즉시 번역 파이프라인으로 전달할 수 있도록 AsrSegment 리스트로 정규화합니다.
"""

from __future__ import annotations

import html
import json
import logging
import re
import subprocess
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, Union

from core.domain.models import AsrSegment, AsrWord, SubtitleSegment
from core.infra.asr.vad_segmenter import (
    find_en_dangling_tail_count,
    is_cjk_language,
    is_spaceless_cjk,
    split_words_to_cues,
)

logger = logging.getLogger(__name__)

# 비트맵 자막(PGS/VobSub 등)은 텍스트 추출 불가이므로 텍스트 코덱만 허용
_TEXT_SUBTITLE_CODECS: frozenset[str] = frozenset(
    {
        "subrip",
        "srt",
        "ass",
        "ssa",
        "webvtt",
        "mov_text",
        "text",
        "tx3g",
        "microdvd",
        "jacosub",
        "mpl2",
        "sami",
        "realtext",
        "eia_608",
    }
)

SUPPORTED_SUBTITLE_EXTENSIONS: frozenset[str] = frozenset(
    {".smi", ".sami", ".srt", ".vtt", ".ass", ".ssa"}
)

_LANG_ALIASES: dict[str, tuple[str, ...]] = {
    "ja": ("ja", "jpn", "japanese", "jp", "jpcc", "jacc"),
    "en": ("en", "eng", "english", "us", "encc", "uscc"),
    "zh": ("zh", "zho", "chi", "cmn", "yue", "chinese", "cn", "zhcc", "cncc"),
    "ko": ("ko", "kor", "korean", "kr", "krcc", "kocc"),
}

_CUE_TIME_RE = re.compile(
    r"(?:(?P<h1>\d{1,2}):)?(?P<m1>\d{2}):(?P<s1>\d{2})[,.](?P<ms1>\d{3})"
    r"\s*-->\s*"
    r"(?:(?P<h2>\d{1,2}):)?(?P<m2>\d{2}):(?P<s2>\d{2})[,.](?P<ms2>\d{3})"
)
_VTT_INLINE_TAG_RE = re.compile(
    r"<\d{2}:\d{2}(?::\d{2})?\.\d{3}>|</?c(?:\.[^>]*)?>|</?[biu]>|</?font[^>]*>|align:[^>]+",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_ASS_OVERRIDE_RE = re.compile(r"\{\\[^}]*\}")
_WHITESPACE_RE = re.compile(r"\s+")
_SMI_STYLE_CLASS_RE = re.compile(
    r"\.(?P<cls>[A-Za-z0-9_-]+)\s*\{(?P<body>[^}]*)\}",
    re.IGNORECASE | re.DOTALL,
)
_SMI_LANG_ATTR_RE = re.compile(r"lang\s*:\s*([A-Za-z0-9_-]+)", re.IGNORECASE)
_SMI_SYNC_SPLIT_RE = re.compile(r"<SYNC\b[^>]*?\bStart\s*=\s*['\"]?(\d+)['\"]?[^>]*>", re.IGNORECASE)
_SMI_P_SPLIT_RE = re.compile(
    r"<P(?:\s+[^>]*?\bClass\s*=\s*['\"]?([^'\"\s>]+)['\"]?[^>]*)?>",
    re.IGNORECASE,
)
_SMI_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_SMI_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_UPLOAD_PREFIX_RE = re.compile(r"^[0-9a-f]{8}_(.+)$", re.IGNORECASE)
_CUE_ARROW_PREFIX_RE = re.compile(r"(?:^|\s)(?:>{2,}|<{2,}|[▶▷]+)\s*")
_CUE_DECORATIVE_DASH_RE = re.compile(r"(?:ㅡ{2,}|─{2,}|—{2,}|--+)")
_CUE_EMPTY_SYMBOL_RE = re.compile(r"^[\s\W_ㅡ─—\-><▶▷♪♫★☆※•·]+$")


def _strip_cue_noise_symbols(text: str) -> str:
    """유튜브 CC의 화자 화살표(`>>`, `<<`)·장식선(`ㅡㅡ`, `--`) 등 비언어 기호를 정리합니다."""
    cleaned = _CUE_ARROW_PREFIX_RE.sub(" ", text or "")
    cleaned = _CUE_DECORATIVE_DASH_RE.sub(" ", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if not cleaned or _CUE_EMPTY_SYMBOL_RE.match(cleaned):
        return ""
    return cleaned


@dataclass
class ExtractedSubtitles:
    """추출된 기존 자막 세그먼트 묶음 및 출처 메타데이터."""

    segments: list[AsrSegment]
    language: str
    source_label: str
    is_auto: bool = False
    already_translated: bool = False
    pretranslated_segments: Optional[list[SubtitleSegment]] = None
    available_languages: tuple[str, ...] = ()
    created_sidecar_paths: tuple[Path, ...] = ()
    target_language: str = ""


def normalize_lang_base(code: Optional[str]) -> str:
    """언어 코드를 표준 ISO 639-1 소문자 기본 코드(예: 'ja-JP' -> 'ja', 'jpn' -> 'ja')로 정규화합니다."""
    raw = (code or "").strip().lower().replace("_", "-")
    if not raw or raw in {"und", "unknown"}:
        return ""
    base = raw.split("-", 1)[0]
    for canon, aliases in _LANG_ALIASES.items():
        if raw in aliases or base in aliases:
            return canon
    return base


def _matches_lang(candidate: Optional[str], expected: Optional[str]) -> bool:
    c_base = normalize_lang_base(candidate)
    e_base = normalize_lang_base(expected)
    if not e_base or e_base == "auto":
        return bool(c_base)
    return bool(c_base and c_base == e_base)


def _time_groups_to_sec(h: Optional[str], m: str, s: str, ms: str) -> float:
    return (int(h) if h else 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def _clean_cue_lines(lines: Sequence[str]) -> list[str]:
    """VTT/SRT/ASS 제어 태그를 제거한 줄 목록을 반환합니다."""
    cleaned: list[str] = []
    for raw in lines:
        text = html.unescape(raw)
        text = _ASS_OVERRIDE_RE.sub("", text)
        text = text.replace("\\N", " ").replace("\\n", " ").replace("\\h", " ")
        text = _VTT_INLINE_TAG_RE.sub("", text)
        text = _HTML_TAG_RE.sub("", text)
        text = _strip_cue_noise_symbols(text)
        if text:
            cleaned.append(text)
    return cleaned


def parse_subtitle_text_to_asr_segments(content: str, *, language: str = "ja") -> list[AsrSegment]:
    """SRT 또는 WebVTT 문자열을 AsrSegment 리스트로 파싱합니다.

    유튜브 자동 자막(VTT)에 흔한 롤링 2줄 중복 및 극단적 브리지 큐를 정제합니다.
    """
    if not content or not content.strip():
        return []

    norm = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", norm.strip())
    parsed: list[AsrSegment] = []

    for block in blocks:
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue

        head_upper = lines[0].upper()
        if head_upper.startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue

        match = None
        time_line_idx = -1
        for idx, line in enumerate(lines[:2]):
            m = _CUE_TIME_RE.search(line)
            if m is not None:
                match = m
                time_line_idx = idx
                break
        if match is None:
            continue

        start_sec = _time_groups_to_sec(match.group("h1"), match.group("m1"), match.group("s1"), match.group("ms1"))
        end_sec = _time_groups_to_sec(match.group("h2"), match.group("m2"), match.group("s2"), match.group("ms2"))
        if end_sec <= start_sec:
            continue

        body_lines = _clean_cue_lines(lines[time_line_idx + 1 :])
        if not body_lines:
            continue

        # 유튜브 롤링 VTT 자막은 직전 큐의 마지막 줄을 첫 줄로 반복하는 경우가 많아 중복 접두 줄 제거
        if parsed and len(body_lines) >= 2:
            prev_text = parsed[-1].text
            if body_lines[0] == prev_text or prev_text.endswith(body_lines[0]):
                body_lines = body_lines[1:]

        text = _WHITESPACE_RE.sub(" ", " ".join(body_lines)).strip()
        if not text:
            continue

        # 직전 큐와 완전히 동일한 텍스트가 연속되면 별도 문장으로 쪼개지 않고 종료 시각만 확장
        if parsed and text == parsed[-1].text:
            parsed[-1].end_sec = max(parsed[-1].end_sec, end_sec)
            continue

        # 유튜브 롤링 자막 전환 중 0.08초 미만으로 다음 줄 접두만 스쳐가는 잔상 큐 무시
        if (end_sec - start_sec) < 0.08 and parsed and abs(start_sec - parsed[-1].end_sec) < 0.05:
            continue

        # 유튜브 2줄 롤링 SRT/VTT처럼 이전 큐 종료 시각이 다음 서로 다른 대사와 크게 겹치면 앞 큐를 정리
        if parsed and parsed[-1].end_sec > start_sec + 0.15:
            parsed[-1].end_sec = round(max(parsed[-1].start_sec + 0.25, start_sec - 0.02), 3)

        parsed.append(
            AsrSegment(
                index=len(parsed) + 1,
                start_sec=round(start_sec, 3),
                end_sec=round(end_sec, 3),
                text=text,
                language=language or "ja",
            )
        )
    return parsed


def parse_youtube_json3_to_asr_segments(content: str, *, language: str = "ja") -> list[AsrSegment]:
    """유튜브 json3 포맷의 단어별 밀리초 오프셋(`tOffsetMs`)을 복원해 문장·구절 단위로 정렬합니다."""
    if not content or not content.strip():
        return []
    try:
        payload = json.loads(content)
    except Exception:
        return []

    events = payload.get("events") or []
    if not isinstance(events, list):
        return []

    raw_tokens: list[tuple[str, float, float, bool]] = []
    cjk = is_cjk_language(language)
    spaceless = is_spaceless_cjk(language)
    text_events = [
        ev for ev in events if isinstance(ev, dict) and isinstance(ev.get("segs"), list)
        and any(isinstance(s, dict) and str(s.get("utf8") or "").strip() for s in ev["segs"])
    ]
    text_events.sort(key=lambda ev: float(ev.get("tStartMs") or 0))
    for ev_idx, ev in enumerate(text_events):
        segs = ev["segs"]
        t0 = max(0.0, float(ev.get("tStartMs", 0) or 0) / 1000.0)
        ev_dur = max(0.0, float(ev.get("dDurationMs", 0) or 0) / 1000.0)
        ev_end = t0 + ev_dur

        # A caption without word offsets describes the entire display interval.
        # Preserve styling spans and spread its words across the known interval.
        if ev_dur > 0 and not any(isinstance(s, dict) and "tOffsetMs" in s for s in segs):
            if ev_idx + 1 < len(text_events):
                next_start = float(text_events[ev_idx + 1].get("tStartMs") or 0) / 1000.0
                if next_start > t0:
                    ev_dur = min(ev_dur, next_start - t0)
            joined = "".join(str(s.get("utf8") or "") for s in segs if isinstance(s, dict))
            clean = _strip_cue_noise_symbols(_ASS_OVERRIDE_RE.sub("", html.unescape(joined)))
            parts = clean.split()
            for idx, tok in enumerate(parts):
                ws = t0 + ev_dur * idx / len(parts)
                we = t0 + ev_dur * (idx + 1) / len(parts)
                raw_tokens.append((tok, ws, we, True))
            continue

        for seg in segs:
            if not isinstance(seg, dict):
                continue
            raw_piece = html.unescape(str(seg.get("utf8", "") or ""))
            raw_piece = _ASS_OVERRIDE_RE.sub("", raw_piece).replace("\n", " ")
            raw_piece = _strip_cue_noise_symbols(raw_piece)
            if not raw_piece:
                continue
            offset_sec = max(0.0, float(seg.get("tOffsetMs", 0) or 0) / 1000.0)
            w_start = t0 + offset_sec
            parts = [raw_piece] if (spaceless and " " not in raw_piece) else [p for p in raw_piece.split() if p]
            step = 0.14 if not cjk else 0.12
            for p_idx, tok in enumerate(parts):
                raw_tokens.append((tok, w_start + p_idx * step, ev_end, False))

    if not raw_tokens:
        return []

    raw_tokens.sort(key=lambda item: item[1])
    words: list[AsrWord] = []
    word_dur_cap = 0.38 if not cjk else 0.34
    for i, (tok, ws, ev_end, interpolated) in enumerate(raw_tokens):
        if interpolated:
            we = ev_end
        elif i + 1 < len(raw_tokens):
            nxt_s = raw_tokens[i + 1][1]
            # 어절 사이 간격이 0.65초 이상이면 실제 호흡/문장 휴지가 보존되도록 단어 길이를 자연스럽게 제한
            eff_cap = word_dur_cap if (nxt_s - ws) >= 0.65 else 0.55
            we = min(ws + eff_cap, max(ws + 0.05, nxt_s - 0.01))
        else:
            we = min(ws + 0.55, max(ws + 0.12, ev_end))
        words.append(
            AsrWord(
                text=tok if (spaceless or i == 0) else f" {tok}",
                start_sec=round(ws, 3),
                end_sec=round(we if interpolated else max(ws + 0.04, we), 3),
                probability=0.95,
            )
        )

    lang_code = language or "ja"
    cues = split_words_to_cues(
        words,
        lang=lang_code,
        max_dur=5.8,
        pause_gap=0.45,
        max_chars=38 if cjk else 96,
    )
    segments = [
        AsrSegment(
            index=idx,
            start_sec=st,
            end_sec=ed,
            text=txt,
            language=lang_code,
            words=w_list,
        )
        for idx, (st, ed, txt, _prob, w_list) in enumerate(cues, start=1)
    ]
    if not cjk and len(segments) >= 2:
        segments = _rebalance_punctuationless_cc_segments(segments)
    return segments


def _rebalance_punctuationless_cc_segments(segments: list[AsrSegment]) -> list[AsrSegment]:
    """구두점 없는 영문 유튜브 자동 CC에서 세그먼트 끝 불완전 꼬리(`as it`, `that we`, `and` 등)를
    다음 세그먼트 첫머리로 타임스탬프와 함께 이관해 자연스러운 절 단위를 유지합니다."""
    if len(segments) < 2:
        return segments
    punct_ended = sum(1 for seg in segments if (seg.text or "").rstrip().endswith((".", "!", "?")))
    if punct_ended / len(segments) >= 0.25:
        return segments

    work = [
        AsrSegment(
            index=seg.index,
            start_sec=seg.start_sec,
            end_sec=seg.end_sec,
            text=seg.text,
            language=seg.language,
            words=list(seg.words or []),
        )
        for seg in segments
    ]

    for i in range(len(work) - 1):
        cur = work[i]
        nxt = work[i + 1]
        if not cur.words or not nxt.words:
            continue
        if len(cur.words) < 4:
            continue
        if (nxt.start_sec - cur.end_sec) > 0.85:
            continue
        toks = [w.text.strip() for w in cur.words if (w.text or "").strip()]
        tail_cnt = find_en_dangling_tail_count(toks)
        if tail_cnt <= 0 or len(cur.words) - tail_cnt < 2:
            continue
        moved = cur.words[-tail_cnt:]
        rem = cur.words[:-tail_cnt]
        cur.words = rem
        cur.text = " ".join(w.text.strip() for w in rem if (w.text or "").strip()).strip()
        cur.end_sec = round(max(cur.start_sec + 0.05, rem[-1].end_sec), 3)

        # 이관된 첫 토큰 앞 공백 정리 후 다음 세그먼트 앞에 결합
        new_nxt_words = [
            AsrWord(
                text=w.text.strip() if idx == 0 else f" {w.text.strip()}",
                start_sec=w.start_sec,
                end_sec=w.end_sec,
                probability=w.probability,
            )
            for idx, w in enumerate(moved + nxt.words)
            if (w.text or "").strip()
        ]
        nxt.words = new_nxt_words
        nxt.text = " ".join(w.text.strip() for w in new_nxt_words).strip()
        nxt.start_sec = round(new_nxt_words[0].start_sec, 3)

    return [seg for seg in work if seg.text]


def slice_asr_segments(
    segments: Sequence[AsrSegment],
    *,
    start_sec: Optional[float] = None,
    duration_sec: Optional[float] = None,
) -> list[AsrSegment]:
    """배치 작업의 구간 테스트(start_sec / duration_sec) 범위에 해당하는 세그먼트만 선별합니다."""
    start = max(0.0, float(start_sec or 0.0))
    end = (start + float(duration_sec)) if (duration_sec is not None and duration_sec > 0) else None
    sliced: list[AsrSegment] = []
    for seg in segments:
        if seg.end_sec <= start:
            continue
        if end is not None and seg.start_sec >= end:
            continue
        clipped_start = max(seg.start_sec, start)
        clipped_end = min(seg.end_sec, end) if end is not None else seg.end_sec
        if clipped_end <= clipped_start:
            continue
        sliced.append(
            AsrSegment(
                index=len(sliced) + 1,
                start_sec=round(clipped_start, 3),
                end_sec=round(clipped_end, 3),
                text=seg.text,
                language=seg.language,
            )
        )
    return sliced


def slice_subtitle_segments(
    segments: Sequence[SubtitleSegment],
    *,
    start_sec: Optional[float] = None,
    duration_sec: Optional[float] = None,
) -> list[SubtitleSegment]:
    """미리 번역된 SubtitleSegment 리스트를 구간 테스트(start_sec / duration_sec) 범위에 맞게 슬라이스합니다."""
    start = max(0.0, float(start_sec or 0.0))
    end = (start + float(duration_sec)) if (duration_sec is not None and duration_sec > 0) else None
    sliced: list[SubtitleSegment] = []
    for seg in segments:
        if seg.end_sec <= start:
            continue
        if end is not None and seg.start_sec >= end:
            continue
        clipped_start = max(seg.start_sec, start)
        clipped_end = min(seg.end_sec, end) if end is not None else seg.end_sec
        if clipped_end <= clipped_start:
            continue
        sliced.append(
            SubtitleSegment(
                index=len(sliced) + 1,
                start_sec=round(clipped_start, 3),
                end_sec=round(clipped_end, 3),
                source_text=seg.source_text,
                translated_text=seg.translated_text,
                speaker=getattr(seg, "speaker", ""),
                speaker_gender=getattr(seg, "speaker_gender", ""),
                voice_id=getattr(seg, "voice_id", ""),
            )
        )
    return sliced


def _detect_text_language(text: str, default: str = "en") -> str:
    """자막 문자열의 문자 집합(한글/가나/한자/영문)을 분석해 ISO 639-1 언어 코드를 추론합니다."""
    if not text:
        return default
    hangul = 0
    kana = 0
    cjk = 0
    latin = 0
    for ch in text:
        cp = ord(ch)
        if 0xAC00 <= cp <= 0xD7A3 or 0x3131 <= cp <= 0x318E:
            hangul += 1
        elif 0x3040 <= cp <= 0x30FF or 0x31F0 <= cp <= 0x31FF:
            kana += 1
        elif 0x4E00 <= cp <= 0x9FFF:
            cjk += 1
        elif ("A" <= ch <= "Z") or ("a" <= ch <= "z"):
            latin += 1
    if hangul >= 2 and hangul * 3 >= (kana + cjk + 1):
        return "ko"
    if kana >= 2:
        return "ja"
    if cjk >= 2 and cjk >= latin:
        return "zh"
    if latin >= 2:
        return "en"
    return default


def _infer_smi_class_lang(cls_name: str, style_map: dict[str, str], sample_text: str, fallback: str = "ko") -> str:
    cls_key = (cls_name or "").strip().upper()
    if cls_key in style_map and style_map[cls_key]:
        return style_map[cls_key]
    norm = normalize_lang_base(cls_key)
    if norm in {"ko", "en", "ja", "zh"}:
        return norm
    if cls_key.startswith(("KR", "KO")):
        return "ko"
    if cls_key.startswith(("EN", "US")):
        return "en"
    if cls_key.startswith(("JP", "JA")):
        return "ja"
    if cls_key.startswith(("ZH", "CN", "CH")):
        return "zh"
    return _detect_text_language(sample_text, default=fallback)


def _pair_source_and_target_segments(
    target_segs: Sequence[AsrSegment],
    source_segs: Optional[Sequence[AsrSegment]] = None,
    *,
    source_lang: str = "",
    target_lang: str = "",
) -> tuple[list[AsrSegment], list[SubtitleSegment]]:
    """목표 언어(예: 한국어) 세그먼트와 원문(예: 영어) 세그먼트를 시간축으로 정렬·결합합니다."""
    src_list = list(source_segs or [])
    asr_out: list[AsrSegment] = []
    sub_out: list[SubtitleSegment] = []
    inferred_src_lang = (
        normalize_lang_base(source_lang)
        or (normalize_lang_base(src_list[0].language) if src_list and getattr(src_list[0], "language", "") else "")
        or normalize_lang_base(target_lang)
        or "ja"
    )
    inferred_tgt_lang = (
        normalize_lang_base(target_lang)
        or (normalize_lang_base(target_segs[0].language) if target_segs and getattr(target_segs[0], "language", "") else "")
        or "ko"
    )

    for idx, t_seg in enumerate(target_segs, start=1):
        ko_text = t_seg.text.strip()
        matched_src = ""
        if src_list:
            # 동일 인덱스이면서 시작 시각 차이가 0.35초 이내이면 즉시 매칭
            if idx - 1 < len(src_list) and abs(src_list[idx - 1].start_sec - t_seg.start_sec) <= 0.35:
                matched_src = src_list[idx - 1].text.strip()
            else:
                t_mid = (t_seg.start_sec + t_seg.end_sec) * 0.5
                best_s: Optional[AsrSegment] = None
                best_dist = 1.5
                for s_cand in src_list:
                    if s_cand.start_sec - 0.35 <= t_mid <= s_cand.end_sec + 0.35:
                        dist = abs(s_cand.start_sec - t_seg.start_sec)
                        if dist < best_dist:
                            best_dist = dist
                            best_s = s_cand
                if best_s is not None:
                    matched_src = best_s.text.strip()

        src_text = matched_src or ko_text
        asr_out.append(
            AsrSegment(
                index=idx,
                start_sec=t_seg.start_sec,
                end_sec=t_seg.end_sec,
                text=src_text,
                language=inferred_src_lang,
            )
        )
        sub_out.append(
            SubtitleSegment(
                index=idx,
                start_sec=t_seg.start_sec,
                end_sec=t_seg.end_sec,
                source_text=src_text,
                translated_text=ko_text,
                source_lang=inferred_src_lang,
                target_lang=inferred_tgt_lang,
            )
        )
    return asr_out, sub_out


def parse_smi_subtitles(
    content: str,
    *,
    source_lang: str = "auto",
    target_lang: str = "ko",
    source_label: str = "SMI 자막",
) -> Optional[ExtractedSubtitles]:
    """SAMI(.smi) 문자열을 파싱하여 언어별 트랙을 분리하고, 목표 언어(한국어) 존재 시 번역 생략 세그먼트를 구성합니다."""
    if not content or not content.strip():
        return None

    cleaned_doc = _SMI_COMMENT_RE.sub("", content.lstrip("\ufeff"))
    style_lang_map: dict[str, str] = {}
    for m in _SMI_STYLE_CLASS_RE.finditer(content):
        cls_name = m.group("cls").strip().upper()
        body = m.group("body") or ""
        lang_m = _SMI_LANG_ATTR_RE.search(body)
        if lang_m:
            style_lang_map[cls_name] = normalize_lang_base(lang_m.group(1))

    parts = _SMI_SYNC_SPLIT_RE.split(cleaned_doc)
    if len(parts) < 3:
        return None

    # class_name -> list[(start_ms, text_or_empty)]
    raw_events: dict[str, list[tuple[int, str]]] = {}
    for i in range(1, len(parts) - 1, 2):
        try:
            start_ms = int(parts[i])
        except ValueError:
            continue
        chunk = parts[i + 1]
        p_parts = _SMI_P_SPLIT_RE.split(chunk)
        if len(p_parts) >= 3:
            for j in range(1, len(p_parts) - 1, 2):
                cls_raw = (p_parts[j] or "DEFAULT").strip().upper()
                body_raw = p_parts[j + 1]
                body_raw = re.split(r"</(?:P|SYNC|BODY|SAMI)\b", body_raw, flags=re.IGNORECASE)[0]
                txt = _SMI_BR_RE.sub("\n", body_raw)
                txt = _ASS_OVERRIDE_RE.sub("", txt)
                txt = _HTML_TAG_RE.sub("", txt)
                txt = html.unescape(txt).replace("\xa0", " ")
                lines = [_WHITESPACE_RE.sub(" ", ln).strip() for ln in txt.splitlines()]
                lines = [ln for ln in lines if ln]
                norm_txt = "\n".join(lines).strip()
                raw_events.setdefault(cls_raw, []).append((start_ms, norm_txt))
        else:
            body_raw = re.split(r"</(?:P|SYNC|BODY|SAMI)\b", chunk, flags=re.IGNORECASE)[0]
            txt = _SMI_BR_RE.sub("\n", body_raw)
            txt = _HTML_TAG_RE.sub("", txt)
            txt = html.unescape(txt).replace("\xa0", " ")
            lines = [_WHITESPACE_RE.sub(" ", ln).strip() for ln in txt.splitlines() if ln.strip()]
            norm_txt = "\n".join(lines).strip()
            raw_events.setdefault("DEFAULT", []).append((start_ms, norm_txt))

    if not raw_events:
        return None

    tracks_by_lang: dict[str, list[AsrSegment]] = {}
    default_lang = normalize_lang_base(source_lang) if source_lang not in {"", "auto"} else "ko"

    for cls_name, ev_list in raw_events.items():
        if not ev_list:
            continue
        sample_concat = " ".join(t for _, t in ev_list[:20] if t)
        if not sample_concat.strip():
            continue
        lang_code = _infer_smi_class_lang(cls_name, style_lang_map, sample_concat, fallback=default_lang)
        cues: list[AsrSegment] = []
        for idx, (st_ms, txt) in enumerate(ev_list):
            if not txt:
                continue
            st_sec = round(max(0.0, st_ms / 1000.0), 3)
            if idx + 1 < len(ev_list):
                ed_ms = ev_list[idx + 1][0]
                ed_sec = round(max(st_sec + 0.2, ed_ms / 1000.0), 3)
            else:
                ed_sec = round(st_sec + 3.0, 3)
            if cues and cues[-1].text == txt and abs(st_sec - cues[-1].end_sec) <= 0.08:
                cues[-1].end_sec = max(cues[-1].end_sec, ed_sec)
                continue
            cues.append(
                AsrSegment(
                    index=len(cues) + 1,
                    start_sec=st_sec,
                    end_sec=ed_sec,
                    text=txt.replace("\n", " "),
                    language=lang_code,
                )
            )
        if cues:
            existing = tracks_by_lang.get(lang_code)
            if existing is None or len(cues) > len(existing):
                tracks_by_lang[lang_code] = cues

    if not tracks_by_lang:
        return None

    target_base = normalize_lang_base(target_lang) or "ko"
    expected_src = normalize_lang_base(source_lang) if source_lang not in {"", "auto"} else ""
    avail_langs = tuple(tracks_by_lang.keys())

    # 목표 언어(예: 한국어) 트랙이 존재하면 번역 없이 즉시 출력 가능하도록 구성
    if target_base in tracks_by_lang:
        target_cues = tracks_by_lang[target_base]
        companion_src_cues: Optional[list[AsrSegment]] = None
        companion_lang = target_base
        if expected_src and expected_src != target_base and expected_src in tracks_by_lang:
            companion_src_cues = tracks_by_lang[expected_src]
            companion_lang = expected_src
        else:
            for lk, lcues in tracks_by_lang.items():
                if lk != target_base:
                    companion_src_cues = lcues
                    companion_lang = lk
                    break
        asr_segs, pre_subs = _pair_source_and_target_segments(
            target_cues,
            companion_src_cues,
            source_lang=companion_lang,
            target_lang=target_base,
        )
        lang_desc = "+".join(avail_langs)
        return ExtractedSubtitles(
            segments=asr_segs,
            language=companion_lang,
            target_language=target_base,
            source_label=f"{source_label} ({lang_desc})",
            is_auto=False,
            already_translated=True,
            pretranslated_segments=pre_subs,
            available_languages=avail_langs,
        )

    # 원문 트랙만 존재하는 경우: ASR만 생략하고 번역 파이프라인에 전달
    chosen_lang = expected_src if (expected_src and expected_src in tracks_by_lang) else next(iter(tracks_by_lang))
    chosen_cues = tracks_by_lang[chosen_lang]
    return ExtractedSubtitles(
        segments=chosen_cues,
        language=chosen_lang,
        source_label=f"{source_label} ({chosen_lang})",
        is_auto=False,
        already_translated=False,
        available_languages=avail_langs,
    )


def _select_embedded_subtitle_stream(
    streams: Sequence[dict[str, Any]],
    *,
    source_lang: str,
    target_lang: str = "ko",
    allow_target_lang: bool = False,
) -> Optional[dict[str, Any]]:
    """ffprobe 스트림 목록에서 적합한 텍스트 자막 스트림을 고릅니다.

    allow_target_lang=True 이면 이미 목표 언어(예: 한국어)로 된 내장 자막을 최우선 선택해
    불필요한 재번역을 건너뛸 수 있게 합니다.
    """
    candidates: list[tuple[tuple[int, int, int, int], dict[str, Any]]] = []
    target_base = normalize_lang_base(target_lang)
    expected_base = normalize_lang_base(source_lang) if source_lang != "auto" else ""

    for pos, st in enumerate(streams):
        if st.get("codec_type") != "subtitle":
            continue
        codec = str(st.get("codec_name") or "").strip().lower()
        if codec not in _TEXT_SUBTITLE_CODECS:
            continue

        tags = st.get("tags") or {}
        disposition = st.get("disposition") or {}
        lang_raw = tags.get("language") or tags.get("LANGUAGE") or ""
        lang_base = normalize_lang_base(lang_raw)
        is_forced = int(bool(disposition.get("forced")))
        is_default = int(bool(disposition.get("default")))

        if target_base and lang_base == target_base and expected_base != target_base:
            if not allow_target_lang:
                continue
            lang_score = 4  # 목표 언어(한국어) 완제품 트랙 최우선
        elif expected_base:
            if lang_base == expected_base:
                lang_score = 3
            elif not lang_base:
                lang_score = 1  # 언어 미지정 트랙은 차순위 후보
            else:
                continue  # 다른 명시적 언어 트랙은 오번역 방지를 위해 제외
        else:
            lang_score = 2 if lang_base else 1

        # forced(간판/주석 전용) 트랙은 전체 대사 트랙보다 후순위
        score = (lang_score, 1 - is_forced, is_default, -pos)
        candidates.append((score, st))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def extract_embedded_subtitle_segments(
    media_path: Union[Path, str],
    *,
    source_lang: str = "ja",
    target_lang: str = "ko",
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
    allow_target_lang: bool = False,
    stream_index: Optional[int] = None,
) -> Optional[ExtractedSubtitles]:
    """로컬 영상 파일(MKV/MP4 등)에 내장된 텍스트 자막 트랙을 추출합니다."""
    media_str = str(media_path)
    if not Path(media_str).is_file():
        return None

    probe_cmd = [
        ffprobe_bin,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_streams",
        "-select_streams",
        "s",
        media_str,
    ]
    probe_proc = subprocess.run(
        probe_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if probe_proc.returncode != 0:
        return None

    try:
        data = json.loads(probe_proc.stdout or "{}")
    except json.JSONDecodeError:
        return None

    streams = data.get("streams") or []
    if stream_index is not None:
        chosen = next(
            (
                st
                for st in streams
                if st.get("index") == int(stream_index)
                and str(st.get("codec_name") or "").strip().lower() in _TEXT_SUBTITLE_CODECS
            ),
            None,
        )
    else:
        chosen = _select_embedded_subtitle_stream(
            streams,
            source_lang=source_lang,
            target_lang=target_lang,
            allow_target_lang=allow_target_lang,
        )
    if chosen is None:
        return None

    stream_index = chosen.get("index")
    if stream_index is None:
        return None

    extract_cmd = [
        ffmpeg_bin,
        "-y",
        "-v",
        "error",
        "-i",
        media_str,
        "-map",
        f"0:{int(stream_index)}",
        "-f",
        "srt",
        "-",
    ]
    extract_proc = subprocess.run(
        extract_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if extract_proc.returncode != 0 or not (extract_proc.stdout or "").strip():
        return None

    tags = chosen.get("tags") or {}
    raw_lang = tags.get("language") or tags.get("LANGUAGE") or ""
    target_base = normalize_lang_base(target_lang) or "ko"
    detected_lang = normalize_lang_base(raw_lang) or (
        normalize_lang_base(source_lang) if source_lang != "auto" else "ja"
    )
    segments = parse_subtitle_text_to_asr_segments(extract_proc.stdout, language=detected_lang)
    if not segments:
        return None

    codec = str(chosen.get("codec_name") or "text")
    title = str(tags.get("title") or "").strip()
    label = f"내장 자막 ({detected_lang}/{codec}" + (f" · {title})" if title else ")")

    if allow_target_lang and detected_lang == target_base:
        asr_segs, pre_subs = _pair_source_and_target_segments(
            segments,
            None,
            source_lang=target_base,
            target_lang=target_base,
        )
        return ExtractedSubtitles(
            segments=asr_segs,
            language=detected_lang,
            target_language=target_base,
            source_label=label,
            is_auto=False,
            already_translated=True,
            pretranslated_segments=pre_subs,
            available_languages=(detected_lang,),
        )

    return ExtractedSubtitles(
        segments=segments,
        language=detected_lang,
        source_label=label,
        is_auto=False,
        available_languages=(detected_lang,),
    )


def _read_subtitle_file_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp949", "euc-kr", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


_LANG_EXT_ALIASES: dict[str, tuple[str, ...]] = {
    "ko": ("ko", "kor", "kr"),
    "en": ("en", "eng"),
    "ja": ("ja", "jpn", "jp"),
    "zh": ("zh", "chs", "cht", "zho"),
}


def _lang_ext_aliases(lang_base: str) -> tuple[str, ...]:
    norm = normalize_lang_base(lang_base) or str(lang_base or "").strip().lower()
    if not norm:
        return ()
    return _LANG_EXT_ALIASES.get(norm, (norm,))


def _find_foreign_sidecars(parent: Path, stem: str, ext: str, target_base: str, expected_src: str) -> list[tuple[Path, str]]:
    """같은 폴더에서 <stem>.<lang>.<ext> 형식의 모든 원어 자막 후보를 우선순위 순으로 반환합니다."""
    results: list[tuple[Path, str]] = []
    seen: set[Path] = set()
    target_aliases = set(_lang_ext_aliases(target_base))

    priority_codes: list[str] = []
    if expected_src and expected_src not in target_aliases:
        for alias in _lang_ext_aliases(expected_src):
            if alias not in target_aliases and alias not in priority_codes:
                priority_codes.append(alias)
    for code in ("en", "eng", "ja", "jpn", "ko", "kor", "kr", "zh", "chs", "cht", "fr", "es", "de", "ru", "it", "pt", "vi", "th", "id"):
        if code not in priority_codes and code not in target_aliases:
            priority_codes.append(code)

    for code in priority_codes:
        cand = parent / f"{stem}.{code}.{ext}"
        if cand.is_file() and cand not in seen:
            seen.add(cand)
            results.append((cand, normalize_lang_base(code) or code))

    prefix = f"{stem}."
    suffix = f".{ext}".lower()
    try:
        for entry in parent.iterdir():
            if not entry.is_file() or entry in seen:
                continue
            name = entry.name
            if not (name.startswith(prefix) and name.lower().endswith(suffix)):
                continue
            mid = name[len(prefix) : len(name) - len(suffix)].strip().lower()
            if not mid or "." in mid or mid in target_aliases:
                continue
            norm_mid = normalize_lang_base(mid) or mid
            if norm_mid in target_aliases:
                continue
            seen.add(entry)
            results.append((entry, norm_mid))
    except OSError:
        pass

    return results


def extract_sidecar_subtitle_segments(
    media_path: Union[Path, str],
    *,
    source_lang: str = "auto",
    target_lang: str = "ko",
) -> Optional[ExtractedSubtitles]:
    """영상과 같은 폴더(또는 업로드 원본 downloads 폴더)에 위치한 외부 자막(.smi, .srt, .vtt)을 탐색·파싱합니다.

    - 다국어 .smi(KRCC+ENCC) 또는 같은 폴더의 .ko.smi + .<외국어>.smi 쌍이 있으면
      원문(source_text)과 한국어(translated_text)를 모두 채워 번역 없이 즉시 반환합니다.
    - 한국어(.ko.smi / .smi / .ko.srt) 자막이 있으면 번역 없이(already_translated=True) 그대로 출력합니다.
    - 외국어(.en.smi / .ja.smi / .fr.smi / .en.srt 등) 자막만 있고 한국어(ko)가 없으면
      ASR을 생략하고 즉시 한국어 번역 파이프라인으로 전달합니다.
    """
    vpath = Path(media_path)
    parent = vpath.parent
    if not parent.is_dir():
        return None

    stem = vpath.stem
    stems = [stem]
    m_up = _UPLOAD_PREFIX_RE.match(stem)
    if m_up:
        orig_stem = m_up.group(1)
        if orig_stem and orig_stem not in stems:
            stems.append(orig_stem)

    search_dirs: list[Path] = [parent]
    if m_up or parent.name.lower() == "uploads":
        ws_downloads = Path(__file__).resolve().parents[5] / "downloads"
        user_downloads = Path.home() / "Downloads"
        for cand_dir in (ws_downloads, user_downloads):
            if cand_dir.is_dir() and cand_dir not in search_dirs:
                search_dirs.append(cand_dir)

    target_base = normalize_lang_base(target_lang) or "ko"
    expected_src = normalize_lang_base(source_lang) if source_lang not in {"", "auto"} else ""

    for sdir in search_dirs:
        # 1) SMI 파일 탐색 (<stem>.smi, <stem>.<lang>.smi)
        for st in stems:
            base_smi = sdir / f"{st}.smi"
            ko_smi_candidates = [
                sdir / f"{st}.{alias}.smi" for alias in _lang_ext_aliases(target_base)
            ]
            ko_smi = next((p for p in ko_smi_candidates if p.is_file()), None)
            foreign_smis = _find_foreign_sidecars(sdir, st, "smi", target_base, expected_src)
            src_smi, src_smi_lang = foreign_smis[0] if foreign_smis else (None, expected_src or "en")

            # (a) 기본 <stem>.smi 가 있는 경우
            if base_smi.is_file():
                parsed_base = parse_smi_subtitles(
                    _read_subtitle_file_text(base_smi),
                    source_lang=source_lang,
                    target_lang=target_lang,
                    source_label=f"외부 SMI ({base_smi.name})",
                )
                if parsed_base is not None:
                    # 만약 base_smi에는 한국어만 있고 별도 .<외국어>.smi 가 존재한다면 원문 결합
                    if (
                        parsed_base.already_translated
                        and len(parsed_base.available_languages) <= 1
                        and src_smi is not None
                    ):
                        parsed_src = parse_smi_subtitles(
                            _read_subtitle_file_text(src_smi),
                            source_lang=src_smi_lang if source_lang in {"", "auto"} else source_lang,
                            target_lang=target_lang,
                            source_label=f"외부 SMI ({src_smi.name})",
                        )
                        if parsed_src is not None and parsed_src.segments:
                            target_asr = [
                                AsrSegment(
                                    index=s.index,
                                    start_sec=s.start_sec,
                                    end_sec=s.end_sec,
                                    text=s.translated_text,
                                    language=target_base,
                                )
                                for s in (parsed_base.pretranslated_segments or [])
                            ]
                            asr_segs, pre_subs = _pair_source_and_target_segments(
                                target_asr,
                                parsed_src.segments,
                                source_lang=parsed_src.language,
                                target_lang=target_base,
                            )
                            return ExtractedSubtitles(
                                segments=asr_segs,
                                language=parsed_src.language,
                                target_language=target_base,
                                source_label=f"외부 SMI ({base_smi.name} + {src_smi.name})",
                                is_auto=False,
                                already_translated=True,
                                pretranslated_segments=pre_subs,
                                available_languages=(target_base, parsed_src.language),
                            )
                    # 만약 base_smi에는 외국어만 있고 별도 .ko.smi 가 존재한다면 한국어 결합
                    if not parsed_base.already_translated and ko_smi is not None:
                        parsed_ko = parse_smi_subtitles(
                            _read_subtitle_file_text(ko_smi),
                            source_lang=target_base,
                            target_lang=target_base,
                            source_label=f"외부 SMI ({ko_smi.name})",
                        )
                        if parsed_ko is not None and parsed_ko.pretranslated_segments:
                            target_asr = [
                                AsrSegment(
                                    index=s.index,
                                    start_sec=s.start_sec,
                                    end_sec=s.end_sec,
                                    text=s.translated_text,
                                    language=target_base,
                                )
                                for s in parsed_ko.pretranslated_segments
                            ]
                            asr_segs, pre_subs = _pair_source_and_target_segments(
                                target_asr,
                                parsed_base.segments,
                                source_lang=parsed_base.language,
                                target_lang=target_base,
                            )
                            return ExtractedSubtitles(
                                segments=asr_segs,
                                language=parsed_base.language,
                                target_language=target_base,
                                source_label=f"외부 SMI ({ko_smi.name} + {base_smi.name})",
                                is_auto=False,
                                already_translated=True,
                                pretranslated_segments=pre_subs,
                                available_languages=(target_base, parsed_base.language),
                            )
                    return parsed_base

            # (b) <stem>.ko.smi (및 선택적 <stem>.<외국어>.smi) 가 있는 경우
            if ko_smi is not None:
                parsed_ko = parse_smi_subtitles(
                    _read_subtitle_file_text(ko_smi),
                    source_lang=target_base,
                    target_lang=target_base,
                    source_label=f"외부 SMI ({ko_smi.name})",
                )
                if parsed_ko is not None and parsed_ko.pretranslated_segments:
                    if src_smi is not None:
                        parsed_src = parse_smi_subtitles(
                            _read_subtitle_file_text(src_smi),
                            source_lang=src_smi_lang if source_lang in {"", "auto"} else source_lang,
                            target_lang=target_lang,
                            source_label=f"외부 SMI ({src_smi.name})",
                        )
                        if parsed_src is not None and parsed_src.segments:
                            target_asr = [
                                AsrSegment(
                                    index=s.index,
                                    start_sec=s.start_sec,
                                    end_sec=s.end_sec,
                                    text=s.translated_text,
                                    language=target_base,
                                )
                                for s in parsed_ko.pretranslated_segments
                            ]
                            asr_segs, pre_subs = _pair_source_and_target_segments(
                                target_asr,
                                parsed_src.segments,
                                source_lang=parsed_src.language,
                                target_lang=target_base,
                            )
                            return ExtractedSubtitles(
                                segments=asr_segs,
                                language=parsed_src.language,
                                target_language=target_base,
                                source_label=f"외부 SMI ({ko_smi.name} + {src_smi.name})",
                                is_auto=False,
                                already_translated=True,
                                pretranslated_segments=pre_subs,
                                available_languages=(target_base, parsed_src.language),
                            )
                    return parsed_ko

            # (c) 외국어 .en.smi / .ja.smi / .fr.smi 등만 있고 ko가 없는 경우 -> 번역 파이프라인으로 전달
            if src_smi is not None:
                parsed_src = parse_smi_subtitles(
                    _read_subtitle_file_text(src_smi),
                    source_lang=src_smi_lang if source_lang in {"", "auto"} else source_lang,
                    target_lang=target_lang,
                    source_label=f"외부 SMI ({src_smi.name})",
                )
                if parsed_src is not None:
                    return parsed_src

        # 2) 외부 SRT / VTT 파일 탐색
        for st in stems:
            for ext in ("srt", "vtt"):
                ko_file = next(
                    (
                        sdir / f"{st}.{alias}.{ext}"
                        for alias in _lang_ext_aliases(target_base)
                        if (sdir / f"{st}.{alias}.{ext}").is_file()
                    ),
                    None,
                )
                foreign_files = _find_foreign_sidecars(sdir, st, ext, target_base, expected_src)
                src_file, src_file_lang = foreign_files[0] if foreign_files else (None, expected_src or "en")
                base_file = sdir / f"{st}.{ext}"

                if ko_file is not None:
                    ko_segs = parse_subtitle_text_to_asr_segments(_read_subtitle_file_text(ko_file), language=target_base)
                    if ko_segs:
                        src_segs = (
                            parse_subtitle_text_to_asr_segments(
                                _read_subtitle_file_text(src_file),
                                language=src_file_lang,
                            )
                            if src_file is not None
                            else None
                        )
                        src_lang_out = src_segs[0].language if src_segs else target_base
                        asr_segs, pre_subs = _pair_source_and_target_segments(
                            ko_segs,
                            src_segs,
                            source_lang=src_lang_out,
                            target_lang=target_base,
                        )
                        return ExtractedSubtitles(
                            segments=asr_segs,
                            language=src_lang_out,
                            target_language=target_base,
                            source_label=f"외부 {ext.upper()} ({ko_file.name})",
                            is_auto=False,
                            already_translated=True,
                            pretranslated_segments=pre_subs,
                            available_languages=(target_base,) if not src_segs else (target_base, src_segs[0].language),
                        )

                if base_file.is_file():
                    txt = _read_subtitle_file_text(base_file)
                    detected = _detect_text_language(txt[:2000], default=expected_src or "ja")
                    segs = parse_subtitle_text_to_asr_segments(txt, language=detected)
                    if segs:
                        if detected == target_base:
                            asr_segs, pre_subs = _pair_source_and_target_segments(
                                segs,
                                None,
                                source_lang=target_base,
                                target_lang=target_base,
                            )
                            return ExtractedSubtitles(
                                segments=asr_segs,
                                language=target_base,
                                target_language=target_base,
                                source_label=f"외부 {ext.upper()} ({base_file.name})",
                                is_auto=False,
                                already_translated=True,
                                pretranslated_segments=pre_subs,
                                available_languages=(target_base,),
                            )
                        return ExtractedSubtitles(
                            segments=segs,
                            language=detected,
                            source_label=f"외부 {ext.upper()} ({base_file.name})",
                            is_auto=False,
                            already_translated=False,
                            available_languages=(detected,),
                        )

                if src_file is not None:
                    txt = _read_subtitle_file_text(src_file)
                    detected = _detect_text_language(txt[:2000], default=src_file_lang)
                    segs = parse_subtitle_text_to_asr_segments(txt, language=detected)
                    if segs:
                        return ExtractedSubtitles(
                            segments=segs,
                            language=detected,
                            source_label=f"외부 {ext.upper()} ({src_file.name})",
                            is_auto=False,
                            already_translated=False,
                            available_languages=(detected,),
                        )

    return None


def extract_local_subtitle_segments(
    media_path: Union[Path, str],
    *,
    source_lang: str = "auto",
    target_lang: str = "ko",
    prefer_existing_subtitles: bool = True,
    prefer_hardsub_ocr: bool = False,
    hardsub_band: str = "auto",
    ignore_sidecar: bool = False,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
    ocr_progress_callback: Optional[Callable[[float, str], None]] = None,
    embedded_stream_index: Optional[int] = None,
) -> Optional[ExtractedSubtitles]:
    """로컬 영상의 외부 자막(.smi/.srt/.vtt), 내장 자막, 또는 화면 하드섭(OCR) 자막을 통합 조회합니다.

    - OCR을 명시적으로 선택한 경우 먼저 화면 자막을 추출합니다.
    - 그 외에는 같은 폴더의 외부 자막(.ko.smi / .en.smi / .smi / .srt 등)을 자동 인식합니다:
      * 한국어(.ko.smi 등)가 있으면 번역 없이(already_translated=True) 즉시 출력합니다.
      * 외국어(.en.smi 등)만 있고 한국어가 없으면 ASR만 생략하고 즉시 한국어 번역 처리를 수행합니다.
    - prefer_existing_subtitles=True 이면 컨테이너 내장 자막(한국어 포함)까지 탐색합니다.
    - prefer_hardsub_ocr=True 이면 영상 화면에 박힌 자체 하드섭(일·영·중)을 병렬 RapidOCR로 추출합니다.
    """
    if embedded_stream_index is not None:
        return extract_embedded_subtitle_segments(
            media_path,
            source_lang=source_lang,
            target_lang=target_lang,
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
            allow_target_lang=True,
            stream_index=embedded_stream_index,
        )

    if prefer_hardsub_ocr:
        from core.infra.subtitle.hardsub_ocr import extract_hardsub_subtitle_segments

        return extract_hardsub_subtitle_segments(
            media_path,
            source_lang=source_lang,
            hardsub_band=hardsub_band,
            ffmpeg_bin=ffmpeg_bin,
            save_sidecar=True,
            progress_callback=ocr_progress_callback,
        )

    if not ignore_sidecar:
        sidecar = extract_sidecar_subtitle_segments(
            media_path,
            source_lang=source_lang,
            target_lang=target_lang,
        )
        if sidecar is not None:
            return sidecar

    if prefer_existing_subtitles:
        embedded = extract_embedded_subtitle_segments(
            media_path,
            source_lang=source_lang,
            target_lang=target_lang,
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
            allow_target_lang=True,
        )
        if embedded is not None:
            return embedded

    return None


def _pick_youtube_track_entry(
    track_map: dict[str, Any],
    *,
    source_lang: str,
    target_lang: str,
    video_language: str = "",
    prefer_target_lang: bool = False,
    target_only: bool = False,
    allow_tlang_target: bool = False,
) -> Optional[tuple[str, dict[str, Any]]]:
    """유튜브 subtitles / automatic_captions 딕셔너리에서 원어 또는 목표 언어 최적 자막 트랙을 선택합니다."""
    if not isinstance(track_map, dict) or not track_map:
        return None

    from core.infra.asr.language_detector import is_youtube_auto_translated_track

    expected_base = normalize_lang_base(source_lang) if source_lang not in {"", "auto"} else ""
    video_base = normalize_lang_base(video_language)
    target_base = "ko" if str(target_lang or "").strip().lower() in {"", "auto"} else normalize_lang_base(target_lang)

    candidates: list[tuple[tuple[int, int, int, int, int, int], str, dict[str, Any]]] = []
    for lang_key, fmt_list in track_map.items():
        if not isinstance(fmt_list, list) or not fmt_list:
            continue
        key_lower = str(lang_key).strip().lower()
        key_base = normalize_lang_base(key_lower)
        # "en-ko" 또는 URL에 tlang= 이 포함된 유튜브 자동번역 트랙 제외 ("*-orig" 포함 원어 트랙은 최우선)
        # 단, 목표 언어 생성자막 폴백(target_only & allow_tlang_target) 시에는 네이티브 우선 후 차선으로 허용
        is_orig = 1 if ("orig" in key_lower) else 0
        is_target_match = 1 if (prefer_target_lang and target_base and key_base == target_base) else 0
        if target_only and not is_target_match:
            continue
        is_tlang = is_youtube_auto_translated_track(key_lower, fmt_list)
        if is_tlang and not (allow_tlang_target and is_target_match):
            continue
        if target_base and key_base == target_base and expected_base != target_base:
            if not prefer_target_lang:
                continue

        if is_target_match:
            lang_score = 4
        elif expected_base:
            if not _matches_lang(key_lower, expected_base):
                continue
            lang_score = 3 if key_lower == expected_base else 2
        else:
            if video_base and key_base == video_base:
                lang_score = 3
            elif key_base in {"ja", "en", "zh"}:
                lang_score = 2
            else:
                lang_score = 1

        native_score = 0 if is_tlang else 1
        for item in fmt_list:
            if not isinstance(item, dict) or not item.get("url"):
                continue
            ext = str(item.get("ext") or "").strip().lower()
            if ext not in {"json3", "srt", "vtt"}:
                continue
            ext_score = 3 if ext == "json3" else (2 if ext == "srt" else 1)
            score = (
                is_target_match,
                native_score,
                is_orig,
                lang_score,
                ext_score,
                1 if key_lower == expected_base else 0,
            )
            candidates.append((score, key_base or expected_base or "ja", item))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, detected_lang, best_item = candidates[0]
    return detected_lang, best_item


def _download_subtitle_text(url: str, headers: Optional[dict[str, str]] = None, timeout: float = 15.0) -> str:
    req_headers = {"User-Agent": "Mozilla/5.0"}
    if isinstance(headers, dict):
        req_headers.update({str(k): str(v) for k, v in headers.items() if k and v})
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return raw.decode("utf-8", errors="replace")


def inspect_youtube_subtitle_tracks(info_json_path: Optional[Path]) -> dict[str, Any]:
    """캐시된 유튜브 `.info.json`에서 공식 CC / 자동 생성 자막 트랙 보유 여부를 즉시 조회합니다."""
    empty = {
        "has_official": False,
        "has_auto": False,
        "official_langs": [],
        "auto_langs": [],
        "auto_target_langs": [],
        "summary_ready": False,
    }
    if info_json_path is None or not info_json_path.is_file():
        return empty
    try:
        payload = json.loads(info_json_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return empty

    def _collect_langs(track_map: Any, *, include_tlang: bool = False, limit: Optional[int] = None) -> list[str]:
        if not isinstance(track_map, dict):
            return []
        from core.infra.asr.language_detector import is_youtube_auto_translated_track

        langs: list[str] = []
        seen: set[str] = set()
        for k, fmts in track_map.items():
            if not isinstance(fmts, list) or not fmts:
                continue
            key_low = str(k or "").strip().lower()
            if not key_low or key_low == "live_chat":
                continue
            # 자동 번역 트랙("en-ko" 또는 tlang= URL) 제외 (auto_target_langs 조회 시에만 선택 허용)
            if not include_tlang and is_youtube_auto_translated_track(key_low, fmts):
                continue
            base = normalize_lang_base(key_low) or key_low
            if base not in seen:
                seen.add(base)
                langs.append(base)
        return langs[:limit] if limit is not None else langs

    official = _collect_langs(payload.get("subtitles"))
    auto = _collect_langs(payload.get("automatic_captions"))
    auto_all = _collect_langs(payload.get("automatic_captions"), include_tlang=True)
    # 네이티브 자동 자막 언어를 앞에 두고, 자동번역 트랙 언어를 뒤에 합쳐 누락 없이 노출
    auto_target_langs: list[str] = list(auto)
    for lang_code in auto_all:
        if lang_code not in auto_target_langs:
            auto_target_langs.append(lang_code)
    return {
        "has_official": bool(official),
        "has_auto": bool(auto),
        "official_langs": official[:24],
        "auto_langs": auto[:24],
        "auto_target_langs": auto_target_langs,
        "summary_ready": bool(official or auto),
    }


def extract_youtube_subtitle_segments(
    info_json_path: Path,
    *,
    source_lang: str = "ja",
    target_lang: str = "ko",
    allow_auto_captions: bool = True,
    prefer_target_lang: bool = False,
) -> Optional[ExtractedSubtitles]:
    """캐시된 유튜브 .info.json 메타데이터에서 원어 CC 자막을 내려받아 파싱합니다."""
    if not info_json_path.is_file():
        return None
    try:
        payload = json.loads(info_json_path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        logger.debug("유튜브 info.json 자막 파싱 실패 (%s): %s", info_json_path, exc)
        return None

    video_lang = str(payload.get("language") or "")
    if not normalize_lang_base(video_lang):
        from core.infra.asr.language_detector import probe_language_from_youtube_info

        inferred = probe_language_from_youtube_info(info_json_path)
        if inferred is not None and inferred.language:
            video_lang = inferred.language
    subtitles = payload.get("subtitles") or {}
    auto_captions = payload.get("automatic_captions") or {}

    candidates: list[tuple[str, dict[str, Any], bool]] = []
    seen_urls: set[str] = set()

    def _enqueue_candidate(pick_result: Any, *, is_auto_flag: bool) -> None:
        if pick_result is None:
            return
        d_lang, tr_item = pick_result
        s_url = str(tr_item.get("url") or "").strip()
        if not s_url or s_url in seen_urls:
            return
        seen_urls.add(s_url)
        candidates.append((d_lang, tr_item, is_auto_flag))

    if prefer_target_lang:
        _enqueue_candidate(
            _pick_youtube_track_entry(
                subtitles,
                source_lang=source_lang,
                target_lang=target_lang,
                video_language=video_lang,
                prefer_target_lang=True,
                target_only=True,
            ),
            is_auto_flag=False,
        )
        if allow_auto_captions:
            _enqueue_candidate(
                _pick_youtube_track_entry(
                    auto_captions,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    video_language=video_lang,
                    prefer_target_lang=True,
                    target_only=True,
                    allow_tlang_target=True,
                ),
                is_auto_flag=True,
            )

    _enqueue_candidate(
        _pick_youtube_track_entry(
            subtitles,
            source_lang=source_lang,
            target_lang=target_lang,
            video_language=video_lang,
            prefer_target_lang=False,
        ),
        is_auto_flag=False,
    )
    if allow_auto_captions:
        _enqueue_candidate(
            _pick_youtube_track_entry(
                auto_captions,
                source_lang=source_lang,
                target_lang=target_lang,
                video_language=video_lang,
                prefer_target_lang=False,
            ),
            is_auto_flag=True,
        )

    if not candidates:
        return None

    detected_lang = ""
    ext = "vtt"
    is_auto = False
    segments: list[AsrSegment] = []
    for cand_lang, item, cand_is_auto in candidates:
        sub_url = str(item.get("url") or "").strip()
        if not sub_url:
            continue
        try:
            raw_text = _download_subtitle_text(sub_url, headers=item.get("http_headers"))
        except Exception as exc:
            logger.warning("유튜브 자막 다운로드 실패 (%s): %s", sub_url[:80], exc)
            continue
        cand_ext = str(item.get("ext") or "vtt").strip().lower()
        parsed = (
            parse_youtube_json3_to_asr_segments(raw_text, language=cand_lang)
            if cand_ext == "json3"
            else parse_subtitle_text_to_asr_segments(raw_text, language=cand_lang)
        )
        if parsed:
            detected_lang = cand_lang
            ext = cand_ext
            is_auto = cand_is_auto
            segments = parsed
            break

    if not segments:
        return None

    kind_label = "유튜브 자동 CC" if is_auto else "유튜브 공식 CC"
    target_base = "ko" if str(target_lang or "").strip().lower() in {"", "auto"} else (normalize_lang_base(target_lang) or "ko")
    detected_base = normalize_lang_base(detected_lang) or detected_lang
    if prefer_target_lang and target_base and detected_base == target_base:
        companion_segs: Optional[list[AsrSegment]] = None
        companion_lang = target_base
        companion_chosen = _pick_youtube_track_entry(
            subtitles,
            source_lang=source_lang,
            target_lang=target_base,
            video_language=video_lang,
            prefer_target_lang=False,
        )
        if companion_chosen is None and allow_auto_captions:
            companion_chosen = _pick_youtube_track_entry(
                auto_captions,
                source_lang=source_lang,
                target_lang=target_base,
                video_language=video_lang,
                prefer_target_lang=False,
            )
        if companion_chosen is not None and companion_chosen[0] != detected_base:
            comp_url = str(companion_chosen[1].get("url") or "").strip()
            comp_ext = str(companion_chosen[1].get("ext") or "vtt").strip().lower()
            if comp_url:
                try:
                    comp_raw = _download_subtitle_text(comp_url, headers=companion_chosen[1].get("http_headers"))
                    parsed_comp = (
                        parse_youtube_json3_to_asr_segments(comp_raw, language=companion_chosen[0])
                        if comp_ext == "json3"
                        else parse_subtitle_text_to_asr_segments(comp_raw, language=companion_chosen[0])
                    )
                    if parsed_comp:
                        companion_segs = parsed_comp
                        companion_lang = companion_chosen[0]
                except Exception:
                    companion_segs = None
        asr_segs, pre_subs = _pair_source_and_target_segments(
            segments,
            companion_segs,
            source_lang=companion_lang,
            target_lang=target_base,
        )
        return ExtractedSubtitles(
            segments=asr_segs,
            language=companion_lang,
            target_language=target_base,
            source_label=f"{kind_label} ({detected_lang}/{ext})",
            is_auto=is_auto,
            already_translated=True,
            pretranslated_segments=pre_subs,
            available_languages=tuple(dict.fromkeys(l for l in (companion_lang, detected_base) if l)),
        )
    return ExtractedSubtitles(
        segments=segments,
        language=detected_lang,
        source_label=f"{kind_label} ({detected_lang}/{ext})",
        is_auto=is_auto,
    )


def parse_subtitle_file_to_extracted(
    subtitle_path: Union[Path, str],
    *,
    display_name: str = "",
    source_lang: str = "auto",
    target_lang: str = "ko",
) -> Optional[ExtractedSubtitles]:
    """사용자가 직접 지정하거나 업로드한 단일 자막 파일(.smi/.srt/.vtt/.ass)을 파싱합니다."""
    spath = Path(subtitle_path)
    if not spath.is_file():
        return None
    ext = spath.suffix.lower()
    if ext not in SUPPORTED_SUBTITLE_EXTENSIONS:
        return None

    name_label = str(display_name or spath.name).strip() or spath.name
    raw_text = _read_subtitle_file_text(spath)
    if not raw_text.strip():
        return None

    target_base = normalize_lang_base(target_lang) or "ko"
    expected_src = normalize_lang_base(source_lang) if source_lang not in {"", "auto"} else ""

    if ext in {".smi", ".sami"}:
        return parse_smi_subtitles(
            raw_text,
            source_lang=source_lang,
            target_lang=target_lang,
            source_label=f"자막 파일 ({name_label})",
        )

    detected = _detect_text_language(raw_text[:2500], default=expected_src or "ja")
    segs = parse_subtitle_text_to_asr_segments(raw_text, language=detected)
    if not segs:
        return None
    if detected == target_base:
        asr_segs, pre_subs = _pair_source_and_target_segments(
            segs,
            None,
            source_lang=target_base,
            target_lang=target_base,
        )
        return ExtractedSubtitles(
            segments=asr_segs,
            language=target_base,
            target_language=target_base,
            source_label=f"자막 파일 ({name_label})",
            is_auto=False,
            already_translated=True,
            pretranslated_segments=pre_subs,
            available_languages=(target_base,),
        )
    return ExtractedSubtitles(
        segments=segs,
        language=detected,
        source_label=f"자막 파일 ({name_label})",
        is_auto=False,
        already_translated=False,
        available_languages=(detected,),
    )


def probe_available_subtitle_sources(
    media_path: Union[Path, str],
    *,
    ffprobe_bin: str = "ffprobe",
    max_sidecars: int = 12,
) -> dict[str, Any]:
    """로컬 영상에 대해 같은 폴더 내 자막 파일(.smi/.srt 등)과 내장 자막 트랙 후보를 조회합니다."""
    vpath = Path(media_path)
    if not vpath.is_file():
        return {"is_local_file": False, "sidecars": [], "embedded_streams": []}

    stem_lower = vpath.stem.lower()
    m_up = _UPLOAD_PREFIX_RE.match(vpath.stem)
    alt_stem_lower = m_up.group(1).lower() if m_up and m_up.group(1) else ""

    sidecar_rows: list[tuple[int, str, dict[str, Any]]] = []
    try:
        for entry in vpath.parent.iterdir():
            if not entry.is_file():
                continue
            ext = entry.suffix.lower()
            if ext not in SUPPORTED_SUBTITLE_EXTENSIONS:
                continue
            name_low = entry.name.lower()
            stem_match = name_low.startswith(stem_lower + ".") or (
                bool(alt_stem_lower) and name_low.startswith(alt_stem_lower + ".")
            )
            try:
                size_b = int(entry.stat().st_size)
            except OSError:
                size_b = 0
            sidecar_rows.append(
                (
                    0 if stem_match else 1,
                    name_low,
                    {
                        "path": str(entry.resolve()),
                        "filename": entry.name,
                        "ext": ext.lstrip(".").upper(),
                        "stem_match": stem_match,
                        "size_bytes": size_b,
                    },
                )
            )
    except OSError:
        pass

    sidecar_rows.sort(key=lambda item: (item[0], item[1]))
    sidecars = [row[2] for row in sidecar_rows[: max(1, int(max_sidecars))]]

    embedded_streams: list[dict[str, Any]] = []
    try:
        probe_proc = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_streams",
                "-select_streams",
                "s",
                str(vpath),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3.0,
            check=False,
        )
        if probe_proc.returncode == 0:
            streams = json.loads(probe_proc.stdout or "{}").get("streams") or []
            for st in streams:
                codec = str(st.get("codec_name") or "").strip().lower()
                if codec not in _TEXT_SUBTITLE_CODECS:
                    continue
                idx = st.get("index")
                if idx is None:
                    continue
                tags = st.get("tags") or {}
                raw_lang = tags.get("language") or tags.get("LANGUAGE") or ""
                title = str(tags.get("title") or "").strip()
                embedded_streams.append(
                    {
                        "stream_index": int(idx),
                        "language": normalize_lang_base(raw_lang) or raw_lang or "und",
                        "codec": codec,
                        "title": title,
                    }
                )
    except Exception:
        pass

    return {
        "is_local_file": True,
        "sidecars": sidecars,
        "embedded_streams": embedded_streams,
    }
