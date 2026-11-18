"""자막 포맷 출력기(.srt, .smi, .ass, .vtt, .json) 및 SRT 파서 테스트."""

import json
from pathlib import Path

from core.domain.models import SubtitleSegment
from core.infra.subtitle.writers import get_subtitle_writer, parse_srt_to_asr_segments


def _sample_segments() -> list[SubtitleSegment]:
    return [
        SubtitleSegment(
            index=1,
            start_sec=1.25,
            end_sec=3.5,
            source_text="おはようございます。",
            translated_text="좋은 아침입니다.",
        ),
        SubtitleSegment(
            index=2,
            start_sec=5.0,
            end_sec=7.2,
            source_text="今日も頑張りましょう！",
            translated_text="오늘도 힘냅시다!",
        ),
    ]


def test_srt_writer_and_parser_roundtrip(tmp_path: Path) -> None:
    srt_path = tmp_path / "sample.srt"
    writer = get_subtitle_writer("srt")
    writer.write(_sample_segments(), srt_path, bilingual=False)

    content = srt_path.read_text(encoding="utf-8-sig")
    assert "00:00:01,250 --> 00:00:03,500" in content
    assert "좋은 아침입니다." in content

    parsed = parse_srt_to_asr_segments(srt_path, language="ko")
    assert len(parsed) == 2
    assert parsed[0].text == "좋은 아침입니다."
    assert abs(parsed[1].start_sec - 5.0) < 0.01


def test_smi_writer_outputs_valid_korean_sami_structure(tmp_path: Path) -> None:
    smi_path = tmp_path / "sample.smi"
    writer = get_subtitle_writer("smi")
    writer.write(_sample_segments(), smi_path, bilingual=True, title="TestVideo")

    content = smi_path.read_text(encoding="utf-8-sig")
    assert "<SAMI>" in content
    assert ".KRCC" in content
    assert "<SYNC Start=1250><P Class=KRCC>좋은 아침입니다." in content
    # 세그먼트 사이 공백(3500~5000ms)에는 화면 지움 SYNC가 삽입되어야 함
    assert "<SYNC Start=3500><P Class=KRCC>&nbsp;" in content
    assert "おはようございます。" in content


def test_vtt_ass_json_writers(tmp_path: Path) -> None:
    segs = _sample_segments()
    vtt_path = get_subtitle_writer("vtt").write(segs, tmp_path / "sample.vtt")
    ass_path = get_subtitle_writer("ass").write(segs, tmp_path / "sample.ass")
    json_path = get_subtitle_writer("json").write(segs, tmp_path / "sample.json")

    assert "WEBVTT" in vtt_path.read_text(encoding="utf-8")
    assert "Dialogue: 0,0:00:01.25,0:00:03.50" in ass_path.read_text(encoding="utf-8-sig")
    parsed_json = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed_json["count"] == 2
    assert parsed_json["segments"][1]["translated_text"] == "오늘도 힘냅시다!"
