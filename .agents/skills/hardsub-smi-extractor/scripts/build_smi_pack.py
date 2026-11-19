#!/usr/bin/env python3
"""추출된 원어 자막(.cues.json)과 한국어 번역을 결합해 다국어 통합 .smi 1종을 생성하는 도구."""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
import re
import sys

_UPLOAD_PREFIX_RE = re.compile(r"^[0-9a-f]{8}_(.+)$", re.IGNORECASE)

_LANG_SMI_META: dict[str, tuple[str, str, str]] = {
    "en": ("ENCC", "English", "en-US"),
    "ja": ("JPCC", "日本語", "ja-JP"),
    "zh": ("CNCC", "中文", "zh-CN"),
}


def build_multi_smi(
    cues: list[dict[str, object]], *, title: str, src_lang: str = "en"
) -> str:
    """한국어(.KRCC)와 원문(.ENCC / .JPCC 등) 트랙을 모두 포함하는 다국어 SMI를 생성한다."""
    src_cls, src_label, src_tag = _LANG_SMI_META.get(
        src_lang, ("ENCC", "English", "en-US")
    )
    lines = [
        "<SAMI>",
        "<HEAD>",
        f"<TITLE>{html.escape(title)}</TITLE>",
        '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=utf-8">',
        '<STYLE TYPE="text/css">',
        "<!--",
        "P { margin-left:8pt; margin-right:8pt; margin-bottom:2pt; margin-top:2pt;",
        "    text-align:center; font-size:20pt; font-family:Malgun Gothic, Arial, Sans-serif;",
        "    font-weight:bold; color:white; background-color:black; }",
        ".KRCC { Name:한국어; lang:ko-KR; SAMIType:CC; }",
        f".{src_cls} {{ Name:{src_label}; lang:{src_tag}; SAMIType:CC; }}",
        "-->",
        "</STYLE>",
        "</HEAD>",
        "<BODY>",
    ]
    for i, c in enumerate(cues):
        start_ms = int(c["start_ms"])
        end_ms = int(c["end_ms"])
        ko_txt = html.escape(str(c["ko"])).replace("\n", "<br>")
        src_raw = str(c.get("src") or c.get("text") or c.get(src_lang) or c.get("en") or "")
        src_txt = html.escape(src_raw).replace("\n", "<br>")
        lines.append(f"<SYNC Start={start_ms}><P Class=KRCC>{ko_txt}")
        lines.append(f"<P Class={src_cls}>{src_txt}")
        next_start = int(cues[i + 1]["start_ms"]) if i + 1 < len(cues) else end_ms
        if end_ms < next_start:
            lines.append(f"<SYNC Start={end_ms}><P Class=KRCC>&nbsp;")
            lines.append(f"<P Class={src_cls}>&nbsp;")
    lines.extend(["</BODY>", "</SAMI>", ""])
    return "\n".join(lines)


def load_ko_lines(ko_file: Path) -> list[str]:
    """줄 단위 또는 HH:MM:SS.mmm\\t텍스트 형식의 한국어 번역 파일을 로드한다."""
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
        description="하드섭 큐 JSON과 한국어 번역 파일을 결합해 다국어 통합 .smi 1종을 생성합니다."
    )
    parser.add_argument("--video", type=Path, required=True, help="대상 비디오 파일 경로")
    parser.add_argument(
        "--lang",
        type=str,
        default=None,
        choices=("en", "ja", "zh"),
        help="원문 자막 언어 코드 (미지정 시 cues.json에서 자동 감지)",
    )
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
        help="Step 1에서 생성된 중간 파일(.cues.json/.<lang>.txt/.<lang>.srt/.<lang>.smi)을 삭제하지 않고 유지합니다.",
    )
    args = parser.parse_args(argv)

    video_path = args.video.resolve()
    cues_path = (args.cues_json or video_path.with_suffix(".cues.json")).resolve()
    if not cues_path.is_file():
        print(f"[ERROR] .cues.json 파일을 찾을 수 없습니다: {cues_path}", file=sys.stderr)
        return 1

    cues = json.loads(cues_path.read_text(encoding="utf-8"))
    if not cues:
        print("[ERROR] 큐 데이터가 비어 있습니다.", file=sys.stderr)
        return 1

    src_lang = args.lang or str(cues[0].get("lang") or ("ja" if "ja" in cues[0] else "en"))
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
            build_multi_smi(cues, title=st, src_lang=src_lang), encoding="utf-8-sig"
        )
        if not args.keep_intermediates:
            for ext in (
                ".ko.smi",
                f".{src_lang}.smi",
                f".{src_lang}.srt",
                f".{src_lang}.txt",
                ".en.smi",
                ".en.srt",
                ".en.txt",
                ".ja.smi",
                ".ja.srt",
                ".ja.txt",
                ".ko.txt",
                ".cues.json",
            ):
                (parent / f"{st}{ext}").unlink(missing_ok=True)

    print(f"[OK] {len(cues)}개 자막 통합 .smi 1종(KRCC+{_LANG_SMI_META.get(src_lang, ('ENCC',))[0]}) 생성 완료 ({parent})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
