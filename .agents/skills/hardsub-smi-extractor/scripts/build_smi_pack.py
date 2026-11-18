#!/usr/bin/env python3
"""추출된 영문 자막(.cues.json / .en.txt)과 한국어 번역을 결합해 .smi / .ko.smi / .en.smi / .ko.txt를 생성하는 도구."""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
import re
import sys

_UPLOAD_PREFIX_RE = re.compile(r"^[0-9a-f]{8}_(.+)$", re.IGNORECASE)


def parse_timestamp_to_ms(ts: str) -> int:
    """HH:MM:SS.mmm 문자열을 밀리초 정수로 변환한다."""
    clean = ts.strip().replace(",", ".")
    m = re.match(r"^(?:(\d{1,2}):)?(\d{2}):(\d{2})\.(\d{1,3})$", clean)
    if not m:
        raise ValueError(f"잘못된 타임스탬프 형식: {ts}")
    h = int(m.group(1) or 0)
    mi = int(m.group(2))
    s = int(m.group(3))
    ms = int(m.group(4).ljust(3, "0"))
    return ((h * 3600 + mi * 60 + s) * 1000) + ms


def format_timestamp_ms(ms: int) -> str:
    """밀리초를 HH:MM:SS.mmm 문자열로 변환한다."""
    total_ms = max(0, int(ms))
    hours = total_ms // 3_600_000
    rem = total_ms % 3_600_000
    minutes = rem // 60_000
    rem %= 60_000
    seconds = rem // 1000
    millis = rem % 1000
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def build_single_smi(
    cues: list[dict[str, object]],
    *,
    lang_key: str,
    cls_name: str,
    lang_name: str,
    lang_code: str,
    title: str,
) -> str:
    lines = [
        "<SAMI>",
        "<HEAD>",
        f"<TITLE>{html.escape(title)}</TITLE>",
        "<STYLE TYPE=\"text/css\">",
        "<!--",
        "P { margin-left:8pt; margin-right:8pt; margin-bottom:2pt; margin-top:2pt;",
        "    text-align:center; font-size:20pt; font-family:Malgun Gothic, Arial, Sans-serif;",
        "    font-weight:bold; color:white; background-color:black; }",
        f".{cls_name} {{ Name:{lang_name}; lang:{lang_code}; SAMIType:CC; }}",
        "-->",
        "</STYLE>",
        "</HEAD>",
        "<BODY>",
    ]
    for i, c in enumerate(cues):
        start_ms = int(c["start_ms"])
        end_ms = int(c["end_ms"])
        txt = html.escape(str(c[lang_key])).replace("\n", "<br>")
        lines.append(f"<SYNC Start={start_ms}><P Class={cls_name}>{txt}")
        next_start = int(cues[i + 1]["start_ms"]) if i + 1 < len(cues) else end_ms
        if end_ms < next_start:
            lines.append(f"<SYNC Start={end_ms}><P Class={cls_name}>&nbsp;")
    lines.extend(["</BODY>", "</SAMI>", ""])
    return "\n".join(lines)


def build_multi_smi(cues: list[dict[str, object]], *, title: str) -> str:
    lines = [
        "<SAMI>",
        "<HEAD>",
        f"<TITLE>{html.escape(title)}</TITLE>",
        "<STYLE TYPE=\"text/css\">",
        "<!--",
        "P { margin-left:8pt; margin-right:8pt; margin-bottom:2pt; margin-top:2pt;",
        "    text-align:center; font-size:20pt; font-family:Malgun Gothic, Arial, Sans-serif;",
        "    font-weight:bold; color:white; background-color:black; }",
        ".KRCC { Name:한국어; lang:ko-KR; SAMIType:CC; }",
        ".ENCC { Name:English; lang:en-US; SAMIType:CC; }",
        "-->",
        "</STYLE>",
        "</HEAD>",
        "<BODY>",
    ]
    for i, c in enumerate(cues):
        start_ms = int(c["start_ms"])
        end_ms = int(c["end_ms"])
        ko_txt = html.escape(str(c["ko"])).replace("\n", "<br>")
        en_txt = html.escape(str(c["en"])).replace("\n", "<br>")
        lines.append(f"<SYNC Start={start_ms}><P Class=KRCC>{ko_txt}")
        lines.append(f"<P Class=ENCC>{en_txt}")
        next_start = int(cues[i + 1]["start_ms"]) if i + 1 < len(cues) else end_ms
        if end_ms < next_start:
            lines.append(f"<SYNC Start={end_ms}><P Class=KRCC>&nbsp;")
            lines.append("<P Class=ENCC>&nbsp;")
    lines.extend(["</BODY>", "</SAMI>", ""])
    return "\n".join(lines)


def load_ko_lines(ko_file: Path) -> list[str]:
    raw_lines = [
        line.strip()
        for line in ko_file.read_text(encoding="utf-8-sig").splitlines()
        if line.strip()
    ]
    parsed: list[str] = []
    for line in raw_lines:
        if "\t" in line:
            _, txt = line.split("\t", 1)
            parsed.append(txt.strip())
        else:
            parsed.append(line)
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="영문 하드섭 큐 JSON과 한국어 번역 파일을 결합해 다국어 통합 .smi 1종을 생성합니다."
    )
    parser.add_argument("--video", type=Path, required=True, help="대상 비디오 파일 경로")
    parser.add_argument(
        "--cues-json",
        type=Path,
        default=None,
        help="hardsub_ocr.py가 생성한 .cues.json 경로 (기본값: <video_stem>.cues.json)",
    )
    parser.add_argument(
        "--ko-file",
        type=Path,
        required=True,
        help="한국어 번역 텍스트 파일 (줄 단위 또는 HH:MM:SS.mmm\\t한국어 형식)",
    )
    parser.add_argument(
        "--keep-intermediates",
        action="store_true",
        help="Step 1에서 생성된 중간 파일(.cues.json/.en.txt/.en.srt/.en.smi)을 삭제하지 않고 유지합니다.",
    )
    args = parser.parse_args(argv)

    video_path = args.video.resolve()
    cues_path = (args.cues_json or video_path.with_suffix(".cues.json")).resolve()
    if not cues_path.is_file():
        print(f"[ERROR] .cues.json 파일을 찾을 수 없습니다: {cues_path}", file=sys.stderr)
        return 1

    cues = json.loads(cues_path.read_text(encoding="utf-8"))
    ko_lines = load_ko_lines(args.ko_file.resolve())
    if len(cues) != len(ko_lines):
        print(
            f"[ERROR] 자막 개수 불일치: cues={len(cues)}, ko_lines={len(ko_lines)}",
            file=sys.stderr,
        )
        return 1

    for cue, ko_txt in zip(cues, ko_lines):
        cue["ko"] = ko_txt

    parent = video_path.parent
    stems = [video_path.stem]
    m_up = _UPLOAD_PREFIX_RE.match(video_path.stem)
    if m_up and m_up.group(1).strip() not in stems:
        stems.append(m_up.group(1).strip())

    for st in stems:
        (parent / f"{st}.smi").write_text(
            build_multi_smi(cues, title=st), encoding="utf-8-sig"
        )
        if not args.keep_intermediates:
            for ext in (".ko.smi", ".en.smi", ".en.srt", ".en.txt", ".ko.txt", ".cues.json"):
                (parent / f"{st}{ext}").unlink(missing_ok=True)

    print(f"[OK] {len(cues)}개 자막 통합 .smi 1종 생성 완료 ({parent})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
