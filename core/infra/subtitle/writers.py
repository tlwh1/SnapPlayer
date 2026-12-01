"""자막 파일 포맷 출력(SRT, VTT, ASS, JSON) 및 SRT 파싱 유틸리티."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

from core.domain.interfaces import SubtitleWriterInterface
from core.domain.models import AsrSegment, SubtitleSegment
from core.infra.asr.speaker_diarizer import (
    SPEAKER_ASS_PRIMARY_COLORS,
    SPEAKER_SMI_HEX_COLORS,
    has_multiple_speakers,
    speaker_color_index,
    speaker_display_label,
)


def format_srt_timestamp(seconds: float) -> str:
    """초 단위를 SRT 타임스탬프(HH:MM:SS,mmm)로 변환합니다."""
    total_ms = max(0, int(round(seconds * 1000)))
    hours = total_ms // 3_600_000
    minutes = (total_ms % 3_600_000) // 60_000
    secs = (total_ms % 60_000) // 1000
    ms = total_ms % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_vtt_timestamp(seconds: float) -> str:
    """초 단위를 WebVTT 타임스탬프(HH:MM:SS.mmm)로 변환합니다."""
    return format_srt_timestamp(seconds).replace(",", ".")


def format_ass_timestamp(seconds: float) -> str:
    """초 단위를 ASS 타임스탬프(H:MM:SS.cc)로 변환합니다."""
    total_cs = max(0, int(round(seconds * 100)))
    hours = total_cs // 360_000
    minutes = (total_cs % 360_000) // 6000
    secs = (total_cs % 6000) // 100
    cs = total_cs % 100
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


_SMI_LANG_META: dict[str, tuple[str, str, str]] = {
    "ko": ("KRCC", "한국어", "ko-KR"),
    "en": ("ENCC", "English", "en-US"),
    "ja": ("JPCC", "日本語", "ja-JP"),
    "zh": ("CNCC", "中文", "zh-CN"),
    "es": ("ESCC", "Español", "es-ES"),
    "fr": ("FRCC", "Français", "fr-FR"),
    "de": ("DECC", "Deutsch", "de-DE"),
}


def _normalize_smi_lang(code: Optional[str], default: str) -> str:
    raw = str(code or "").strip().lower().replace("_", "-")
    if not raw or raw in {"auto", "und", "unknown"}:
        return default
    base = raw.split("-", 1)[0]
    aliases = {"kor": "ko", "kr": "ko", "eng": "en", "jpn": "ja", "jp": "ja", "zho": "zh", "chi": "zh", "cn": "zh"}
    return aliases.get(base, base)


def _smi_track_meta(lang_code: str) -> tuple[str, str, str]:
    if lang_code in _SMI_LANG_META:
        return _SMI_LANG_META[lang_code]
    safe_code = re.sub(r"[^a-z]", "", lang_code)[:4] or "un"
    return (f"{safe_code.upper()}CC", safe_code.upper(), safe_code)


def count_fallback_segments(segments: Sequence[SubtitleSegment]) -> int:
    """번역 응답 누락 등으로 원문 폴백(`tier='fallback'`) 상태로 남은 세그먼트 수를 반환합니다."""
    return sum(
        1
        for seg in segments
        if str(getattr(seg, "tier", "") or "").strip().lower() == "fallback"
    )


def _build_display_text(seg: SubtitleSegment, bilingual: bool, *, show_speaker: bool = False) -> str:
    """이중 자막 및 다중 화자 옵션에 따라 출력 텍스트를 조합합니다."""
    ko = seg.translated_text.strip()
    src = seg.source_text.strip()
    is_fallback = str(getattr(seg, "tier", "") or "").strip().lower() == "fallback"
    prefix = ""
    if show_speaker:
        label = speaker_display_label(getattr(seg, "speaker", ""))
        if label:
            prefix = f"[{label}] "
    if is_fallback:
        fallback_src = src or ko
        return f"{prefix}[미번역] {fallback_src}" if fallback_src else f"{prefix}[미번역]"
    if bilingual and src and src != ko:
        main = f"{prefix}{ko}" if prefix and ko else (ko or "")
        return f"{main}\n{src}" if main else f"{prefix}{src}"
    base = ko or src
    return f"{prefix}{base}" if prefix and base else base


class SrtSubtitleWriter(SubtitleWriterInterface):
    """표준 SubRip(.srt) 자막 출력기."""

    format_name = "srt"

    def write(
        self,
        segments: list[SubtitleSegment],
        output_path: Path,
        *,
        bilingual: bool = False,
        title: str = "SubStream Studio",
        include_speaker: bool = True,
    ) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        show_speaker = bool(include_speaker) and has_multiple_speakers(segments)
        blocks: list[str] = []
        for idx, seg in enumerate(segments, start=1):
            start_str = format_srt_timestamp(seg.start_sec)
            end_str = format_srt_timestamp(seg.end_sec)
            body = _build_display_text(seg, bilingual, show_speaker=show_speaker)
            blocks.append(f"{idx}\n{start_str} --> {end_str}\n{body}\n")
        output_path.write_text("\n".join(blocks), encoding="utf-8-sig")
        return output_path


class SmiSubtitleWriter(SubtitleWriterInterface):
    """한국어/원어 다국어 및 개별 분리(.ko.smi / .en.smi) SAMI(.smi) 자막 출력기."""

    format_name = "smi"

    def write(
        self,
        segments: list[SubtitleSegment],
        output_path: Path,
        *,
        bilingual: bool = False,
        title: str = "SubStream Studio",
        include_speaker: bool = True,
    ) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        safe_title = html.escape(title)
        src_lang = "en"
        tgt_lang = "ko"
        has_distinct_src = False
        for seg in segments:
            cand_sl = _normalize_smi_lang(getattr(seg, "source_lang", ""), "")
            if cand_sl:
                src_lang = cand_sl
                break
        for seg in segments:
            cand_tl = _normalize_smi_lang(getattr(seg, "target_lang", ""), "")
            if cand_tl:
                tgt_lang = cand_tl
                break
        for seg in segments:
            if seg.source_text.strip() and (
                seg.source_text.strip() != seg.translated_text.strip() or src_lang != tgt_lang
            ):
                has_distinct_src = True
                break

        tgt_cls, tgt_label, tgt_tag = _smi_track_meta(tgt_lang)
        src_cls, src_label, src_tag = _smi_track_meta(src_lang)
        emit_dual_tracks = has_distinct_src and src_cls != tgt_cls

        style_lines = [
            f".{tgt_cls} {{ Name:{tgt_label}; lang:{tgt_tag}; SAMIType:CC; }}",
        ]
        if emit_dual_tracks:
            style_lines.append(f".{src_cls} {{ Name:{src_label}; lang:{src_tag}; SAMIType:CC; }}")

        lines: list[str] = [
            "<SAMI>",
            "<HEAD>",
            f"<TITLE>{safe_title}</TITLE>",
            '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=utf-8">',
            '<STYLE TYPE="text/css">',
            "<!--",
            "P { margin-left:8pt; margin-right:8pt; margin-bottom:2pt; margin-top:2pt;",
            "    text-align:center; font-size:20pt; font-family:Malgun Gothic, sans-serif;",
            "    font-weight:bold; color:white; background-color:black; }",
            *style_lines,
            "-->",
            "</STYLE>",
            "</HEAD>",
            "<BODY>",
        ]

        show_speaker = bool(include_speaker) and has_multiple_speakers(segments)
        for idx, seg in enumerate(segments):
            start_ms = max(0, int(round(seg.start_sec * 1000)))
            end_ms = max(start_ms + 100, int(round(seg.end_sec * 1000)))

            is_fallback = str(getattr(seg, "tier", "") or "").strip().lower() == "fallback"
            ko_clean = seg.translated_text.strip()
            src_clean = seg.source_text.strip()
            ko_html = "<br>".join(html.escape(line) for line in ko_clean.splitlines())
            src_only_html = "<br>".join(html.escape(line) for line in src_clean.splitlines())
            spk_prefix = ""
            if show_speaker:
                spk_id = str(getattr(seg, "speaker", "") or "").strip()
                spk_label = speaker_display_label(spk_id)
                if spk_label:
                    spk_color = SPEAKER_SMI_HEX_COLORS.get(spk_id, "#7DD3FC")
                    spk_prefix = f'<font color="{spk_color}">[{html.escape(spk_label)}]</font> '

            if is_fallback:
                fb_text = src_only_html or ko_html
                body_html = (
                    f"{spk_prefix}[미번역] {fb_text}" if fb_text else f"{spk_prefix}[미번역]"
                )
            elif bilingual and not emit_dual_tracks and src_clean and src_clean != ko_clean:
                main_html = f"{spk_prefix}{ko_html}" if ko_html else ""
                body_html = f'{main_html}<br><font color="#CFCFCF" size="3">{src_only_html}</font>' if main_html else f'<font color="#CFCFCF" size="3">{spk_prefix}{src_only_html}</font>'
            else:
                base_html = ko_html or src_only_html
                body_html = f"{spk_prefix}{base_html}" if (spk_prefix and base_html) else base_html

            lines.append(f"<SYNC Start={start_ms}><P Class={tgt_cls}>{body_html}")
            if emit_dual_tracks and src_only_html:
                lines.append(f"<P Class={src_cls}>{src_only_html}")

            # 다음 자막 시작 전 공백 구간이 존재하면 빈 SYNC(&nbsp;)로 화면 자막을 지워줌
            next_start_ms = (
                int(round(segments[idx + 1].start_sec * 1000))
                if idx + 1 < len(segments)
                else None
            )
            if next_start_ms is None or next_start_ms - end_ms > 40:
                lines.append(f"<SYNC Start={end_ms}><P Class={tgt_cls}>&nbsp;")
                if emit_dual_tracks and src_only_html:
                    lines.append(f"<P Class={src_cls}>&nbsp;")

        lines.extend(["</BODY>", "</SAMI>", ""])
        smi_doc = "\n".join(lines)
        output_path.write_text(smi_doc, encoding="utf-8-sig")

        # 8자리 업로드 해시 접두사(^[0-9a-f]{8}_)가 있는 경우 원본 파일명 통합 .smi 도 함께 동기화
        try:
            raw_stem = output_path.stem
            if not raw_stem.lower().endswith((".ko", ".kr", ".kor", ".en", ".eng", ".ja", ".jpn", ".zh")):
                m_up = re.match(r"^[0-9a-f]{8}_(.+)$", raw_stem, re.IGNORECASE)
                if m_up:
                    orig_stem = m_up.group(1).strip()
                    if orig_stem and orig_stem != raw_stem:
                        orig_path = output_path.parent / f"{orig_stem}.smi"
                        if not orig_path.exists():
                            orig_path.write_text(smi_doc, encoding="utf-8-sig")
        except Exception:
            pass

        return output_path


class VttSubtitleWriter(SubtitleWriterInterface):
    """웹 플레이어 호환 WebVTT(.vtt) 자막 출력기."""

    format_name = "vtt"

    def write(
        self,
        segments: list[SubtitleSegment],
        output_path: Path,
        *,
        bilingual: bool = False,
        title: str = "SubStream Studio",
        include_speaker: bool = True,
    ) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        show_speaker = bool(include_speaker) and has_multiple_speakers(segments)
        lines = ["WEBVTT", f"NOTE Generated by {title}", ""]
        for idx, seg in enumerate(segments, start=1):
            start_str = format_vtt_timestamp(seg.start_sec)
            end_str = format_vtt_timestamp(seg.end_sec)
            body = _build_display_text(seg, bilingual, show_speaker=show_speaker)
            lines.append(f"{idx}\n{start_str} --> {end_str}\n{body}\n")
        output_path.write_text("\n".join(lines), encoding="utf-8")
        return output_path


class AssSubtitleWriter(SubtitleWriterInterface):
    """한글 가독성 스타일이 적용된 Advanced SubStation Alpha(.ass) 출력기."""

    format_name = "ass"

    def write(
        self,
        segments: list[SubtitleSegment],
        output_path: Path,
        *,
        bilingual: bool = False,
        title: str = "SubStream Studio",
        include_speaker: bool = True,
    ) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        show_speaker = bool(include_speaker) and has_multiple_speakers(segments)
        speaker_styles = ""
        if show_speaker:
            speaker_styles = "\n".join(
                f"Style: Speaker{idx},Malgun Gothic,56,{SPEAKER_ASS_PRIMARY_COLORS.get(f'S{idx}', '&H00FFFFFF')},"
                "&H000088EF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,2.6,1.2,2,60,60,54,1"
                for idx in range(1, 7)
            ) + "\n"
        header = (
            "[Script Info]\n"
            f"Title: {title}\n"
            "ScriptType: v4.00+\n"
            "WrapStyle: 0\n"
            "ScaledBorderAndShadow: yes\n"
            "PlayResX: 1920\n"
            "PlayResY: 1080\n\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Default,Malgun Gothic,56,&H00FFFFFF,&H000088EF,&H00101010,&H80000000,"
            "-1,0,0,0,100,100,0,0,1,2.6,1.2,2,60,60,54,1\n"
            f"{speaker_styles}"
            "Style: SourceSub,Malgun Gothic,38,&H00D4D4D8,&H000088EF,&H00101010,&H80000000,"
            "0,0,0,0,100,100,0,0,1,2.0,1.0,2,60,60,54,1\n\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        )

        events: list[str] = []
        for seg in segments:
            start_str = format_ass_timestamp(seg.start_sec)
            end_str = format_ass_timestamp(seg.end_sec)
            ko_text = seg.translated_text.strip().replace("\n", "\\N")
            style_name = "Default"
            actor_name = ""
            if show_speaker:
                spk_id = str(getattr(seg, "speaker", "") or "").strip()
                spk_label = speaker_display_label(spk_id)
                if spk_label:
                    style_name = f"Speaker{speaker_color_index(spk_id)}"
                    actor_name = spk_label
                    ko_text = f"[{spk_label}] {ko_text}" if ko_text else f"[{spk_label}]"
            if bilingual and seg.source_text.strip() and seg.source_text.strip() != seg.translated_text.strip():
                src_text = seg.source_text.strip().replace("\n", "\\N")
                text = f"{ko_text}\\N{{\\rSourceSub}}{src_text}"
            else:
                text = ko_text
            events.append(f"Dialogue: 0,{start_str},{end_str},{style_name},{actor_name},0,0,0,,{text}")

        output_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8-sig")
        return output_path


class JsonSubtitleWriter(SubtitleWriterInterface):
    """향후 실시간 영상 플레이어/재편집용 구조화 JSON 출력기."""

    format_name = "json"

    def write(
        self,
        segments: list[SubtitleSegment],
        output_path: Path,
        *,
        bilingual: bool = False,
        title: str = "SubStream Studio",
        include_speaker: bool = True,
    ) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "title": title,
            "bilingual": bilingual,
            "count": len(segments),
            "segments": [seg.to_dict() for seg in segments],
        }
        output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return output_path


WRITER_REGISTRY: dict[str, type[SubtitleWriterInterface]] = {
    "srt": SrtSubtitleWriter,
    "smi": SmiSubtitleWriter,
    "vtt": VttSubtitleWriter,
    "ass": AssSubtitleWriter,
    "json": JsonSubtitleWriter,
}


def get_subtitle_writer(fmt: str) -> SubtitleWriterInterface:
    """요청된 포맷 이름에 맞는 자막 출력기 인스턴스를 반환합니다."""
    cls = WRITER_REGISTRY.get(fmt.lower())
    if cls is None:
        raise ValueError(f"지원하지 않는 자막 포맷입니다: {fmt}")
    return cls()


_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
)


def _hms_to_sec(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_srt_to_asr_segments(srt_path: Path, language: str = "ja") -> list[AsrSegment]:
    """기존 SRT 파일(예: WhisperJAV CLI 결과)을 AsrSegment 리스트로 파싱합니다."""
    content = srt_path.read_text(encoding="utf-8-sig", errors="replace")
    blocks = re.split(r"\r?\n\s*\r?\n", content.strip())
    results: list[AsrSegment] = []

    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        match = None
        time_line_idx = -1
        for idx, line in enumerate(lines[:2]):
            m = _SRT_TIME_RE.search(line)
            if m:
                match = m
                time_line_idx = idx
                break
        if match is None:
            continue

        start_sec = _hms_to_sec(*match.groups()[:4])
        end_sec = _hms_to_sec(*match.groups()[4:])
        text = " ".join(lines[time_line_idx + 1 :]).strip()
        if not text:
            continue

        results.append(
            AsrSegment(
                index=len(results) + 1,
                start_sec=start_sec,
                end_sec=end_sec,
                text=text,
                language=language,
            )
        )
    return results
