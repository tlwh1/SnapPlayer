"""기존 자막 우선 고속 경로(유튜브 CC · MKV/MP4 내장 자막 ASR 스킵) 단위 테스트."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import load_settings
from core.domain.models import (
    AsrSegment,
    LivePlayerOptions,
    LiveSessionStatus,
    MediaInfo,
    PipelineOptions,
)
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.subtitle.extractor import (
    ExtractedSubtitles,
    extract_embedded_subtitle_segments,
    extract_youtube_subtitle_segments,
    parse_subtitle_text_to_asr_segments,
    parse_youtube_json3_to_asr_segments,
    slice_asr_segments,
)
from core.service.live_player_service import LivePlayerSession
from core.service.pipeline_service import PipelineService


def test_json3_untimed_spans_follow_caption_interval_and_keep_real_gaps() -> None:
    events = [
        dict(tStartMs=1000, dDurationMs=4000, segs=[{"utf8": "On"}, {"utf8": "e two\nthree four."}]),
        dict(tStartMs=7000, dDurationMs=2000, segs=[{"utf8": "Five"}, {"utf8": " six.", "tOffsetMs": 1000}]),
    ]
    cues = parse_youtube_json3_to_asr_segments(json.dumps({"events": events}), language="en")
    words = [word for cue in cues for word in cue.words]
    assert [word.text.strip() for word in words] == ["One", "two", "three", "four.", "Five", "six."]
    assert [word.start_sec for word in words] == [1, 2, 3, 4, 7, 8]
    assert words[3].end_sec == 5
    assert words[4].end_sec < 8

    events[0]["dDurationMs"] = 10000
    cues = parse_youtube_json3_to_asr_segments(json.dumps({"events": events}), language="en")
    words = [word for cue in cues for word in cue.words]
    assert words[3].text.strip() == "four." and words[3].end_sec == words[4].start_sec == 7


def test_parse_webvtt_rolling_captions_and_tags() -> None:
    vtt = """WEBVTT
Kind: captions
Language: en

00:01.000 --> 00:03.200 align:start position:0%
Hello <00:01.400><c>world</c> <i>today</i>.

00:03.200 --> 00:03.240
Hello world today.

00:03.250 --> 00:05.800
Hello world today.
How are you doing?

00:05.900 --> 00:07.500
{\\an8}Fine, &amp; thanks!
"""
    segs = parse_subtitle_text_to_asr_segments(vtt, language="en")
    assert [s.text for s in segs] == [
        "Hello world today.",
        "How are you doing?",
        "Fine, & thanks!",
    ]
    assert segs[0].start_sec == 1.0
    assert segs[0].end_sec == 3.24
    assert segs[1].start_sec == 3.25
    assert segs[2].language == "en"


def test_extract_embedded_subtitle_skips_bitmap_and_target_lang(tmp_path: Path) -> None:
    mkv = tmp_path / "movie.mkv"
    mkv.write_bytes(b"fake-mkv")

    ffprobe_json = {
        "streams": [
            {"index": 2, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "jpn"}},
            {"index": 3, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "kor"}, "disposition": {"default": 1}},
            {"index": 4, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "jpn"}, "disposition": {"forced": 1}},
            {"index": 5, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "jpn", "title": "Dialogue"}, "disposition": {"default": 0}},
        ]
    }
    srt_payload = "1\n00:00:01,000 --> 00:00:03,000\nおはよう\n\n2\n00:00:04,000 --> 00:00:06,000\n元気ですか？\n"

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == "ffprobe":
            return SimpleNamespace(returncode=0, stdout=json.dumps(ffprobe_json), stderr="")
        if cmd[0] == "ffmpeg":
            return SimpleNamespace(returncode=0, stdout=srt_payload, stderr="")
        raise AssertionError(f"unexpected cmd: {cmd}")

    with patch("core.infra.subtitle.extractor.subprocess.run", side_effect=fake_run):
        res = extract_embedded_subtitle_segments(mkv, source_lang="ja", target_lang="ko")

    assert res is not None
    assert res.language == "ja"
    assert [s.text for s in res.segments] == ["おはよう", "元気ですか？"]
    # forced=1(#4)와 kor(#3)과 bitmap(#2)을 모두 피해 Dialogue(#5) 선택 확인
    ffmpeg_cmd = next(c for c in calls if c[0] == "ffmpeg")
    assert "0:5" in ffmpeg_cmd

    # 비트맵 자막만 있을 때는 None 반환(ASR 폴백용)
    pgs_only = {"streams": [{"index": 2, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "jpn"}}]}
    with patch(
        "core.infra.subtitle.extractor.subprocess.run",
        return_value=SimpleNamespace(returncode=0, stdout=json.dumps(pgs_only), stderr=""),
    ):
        assert extract_embedded_subtitle_segments(mkv, source_lang="ja", target_lang="ko") is None


def test_extract_youtube_subtitle_segments_prefers_creator_cc_over_auto(tmp_path: Path) -> None:
    info_json = tmp_path / "abc123.info.json"
    info_json.write_text(
        json.dumps(
            {
                "id": "abc123",
                "language": "en",
                "subtitles": {
                    "ko": [{"ext": "vtt", "url": "https://example.com/ko.vtt"}],
                    "en": [{"ext": "vtt", "url": "https://example.com/en-creator.vtt"}],
                },
                "automatic_captions": {
                    "en-orig": [{"ext": "vtt", "url": "https://example.com/en-auto.vtt"}],
                },
            }
        ),
        encoding="utf-8",
    )

    fetched_urls: list[str] = []

    def fake_download(url: str, headers=None, timeout: float = 15.0) -> str:
        fetched_urls.append(url)
        return "WEBVTT\n\n00:00.500 --> 00:02.000\nWelcome everyone\n"

    with patch("core.infra.subtitle.extractor._download_subtitle_text", side_effect=fake_download):
        res = extract_youtube_subtitle_segments(info_json, source_lang="en", target_lang="ko")

    assert res is not None
    assert res.is_auto is False
    assert res.language == "en"
    assert [s.text for s in res.segments] == ["Welcome everyone"]
    assert fetched_urls == ["https://example.com/en-creator.vtt"]


class _FailIfCalledAudio:
    def __init__(self, duration_sec: float = 20.0) -> None:
        self.duration_sec = duration_sec
        self.extract_calls = 0

    def probe(self, media_path) -> MediaInfo:
        return MediaInfo(path=Path(media_path), duration_sec=self.duration_sec, has_audio=True)

    def extract_wav(self, *args, **kwargs):
        self.extract_calls += 1
        raise AssertionError("ASR 스킵 고속 경로에서는 오디오 추출을 호출하면 안 됩니다.")


class _FailIfCalledAsrRegistry:
    def get_engine(self, backend: str):
        raise AssertionError("ASR 스킵 고속 경로에서는 ASR 엔진을 로드하면 안 됩니다.")


class _DummyTranslator:
    @property
    def is_loaded(self) -> bool:
        return True

    def translate_batch(self, texts, *, source_lang: str, target_lang: str, **kwargs):
        return [f"[KO:{source_lang}] {t}" for t in texts]


class _DummyTranslatorRegistry:
    def __init__(self) -> None:
        self.translator = _DummyTranslator()

    def get_translator(self, options):
        return self.translator


def test_pipeline_service_skips_asr_when_existing_subtitles_present(tmp_path: Path) -> None:
    settings = load_settings()
    settings.temp_dir = tmp_path / "tmp"
    settings.cache_db_path = tmp_path / "cache.sqlite3"

    video = tmp_path / "sample.mp4"
    video.write_bytes(b"mp4")
    audio = _FailIfCalledAudio(duration_sec=30.0)
    asr_reg = _FailIfCalledAsrRegistry()
    tr_reg = _DummyTranslatorRegistry()

    cues = ExtractedSubtitles(
        segments=[
            AsrSegment(index=1, start_sec=1.0, end_sec=3.0, text="First line", language="en"),
            AsrSegment(index=2, start_sec=5.0, end_sec=8.0, text="Second line", language="en"),
            AsrSegment(index=3, start_sec=12.0, end_sec=15.0, text="Third line", language="en"),
        ],
        language="en",
        source_label="유튜브 공식 CC (en/vtt)",
        is_auto=False,
    )

    service = PipelineService(
        settings,
        audio_extractor=audio,
        asr_registry=asr_reg,
        translator_registry=tr_reg,
    )
    out_dir = tmp_path / "out"
    res = service.run(
        PipelineOptions(
            video_path=video,
            output_dir=out_dir,
            output_formats=["srt"],
            source_lang="en",
            target_lang="ko",
            use_translation_cache=False,
            prefer_existing_subtitles=True,
            start_sec=0.0,
            duration_sec=10.0,
            subtitle_extractor=lambda: cues,
        )
    )

    assert audio.extract_calls == 0
    assert res.stats["asr_skipped"] is True
    assert res.stats["subtitle_source"] == "유튜브 공식 CC (en/vtt)"
    assert res.detected_language == "en"
    assert [s.translated_text for s in res.segments] == ["[KO:en] First line", "[KO:en] Second line"]
    assert res.output_files["srt"].is_file()


def test_live_player_session_skips_asr_with_existing_subtitles_and_supports_seek(tmp_path: Path) -> None:
    settings = load_settings()
    settings.temp_dir = tmp_path / "tmp"
    settings.cache_db_path = tmp_path / "cache.sqlite3"

    video = tmp_path / "talk.mkv"
    video.write_bytes(b"mkv")

    cues = ExtractedSubtitles(
        segments=[
            AsrSegment(index=1, start_sec=2.0, end_sec=4.0, text="Intro cue", language="en"),
            AsrSegment(index=2, start_sec=6.0, end_sec=9.0, text="Second cue", language="en"),
            AsrSegment(index=3, start_sec=400.0, end_sec=403.0, text="Later jump cue", language="en"),
        ],
        language="en",
        source_label="내장 자막 (en/subrip)",
        is_auto=False,
    )

    audio = _FailIfCalledAudio(duration_sec=500.0)
    session = LivePlayerSession(
        "fastpath-test",
        LivePlayerOptions(
            video_path=video,
            source_lang="en",
            target_lang="ko",
            buffer_mode="lookahead_3m",
            lookahead_sec=60.0,
            batch_schedule=[2, 4, 8],
            use_translation_cache=False,
            use_saved_state=False,
            prefer_existing_subtitles=True,
            media_duration_sec=500.0,
            subtitle_extractor=lambda: cues,
        ),
        settings,
        audio_extractor=audio,
        asr_registry=_FailIfCalledAsrRegistry(),
        translator_registry=_DummyTranslatorRegistry(),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    session.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            snap, _ = session.subscribe_with_snapshot()
            if snap["status"] == LiveSessionStatus.PAUSED_LOOKAHEAD.value and len(snap["segments"]) >= 2:
                break
            time.sleep(0.05)

        snap1, _ = session.subscribe_with_snapshot()
        assert snap1["status"] == LiveSessionStatus.PAUSED_LOOKAHEAD.value
        assert [s["translated_text"] for s in snap1["segments"]] == [
            "[KO:en] Intro cue",
            "[KO:en] Second cue",
        ]

        # 395초로 시크하면 lookahead 구간(400초) 자막을 즉시 번역
        session.seek(395.0)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            snap2, _ = session.subscribe_with_snapshot()
            if len(snap2["segments"]) >= 3:
                break
            time.sleep(0.05)

        snap2, _ = session.subscribe_with_snapshot()
        assert len(snap2["segments"]) == 3
        assert snap2["segments"][-1]["translated_text"] == "[KO:en] Later jump cue"
    finally:
        session.stop()


def test_slice_asr_segments_clips_window() -> None:
    segs = [
        AsrSegment(index=1, start_sec=1.0, end_sec=4.0, text="a", language="ja"),
        AsrSegment(index=2, start_sec=8.0, end_sec=12.0, text="b", language="ja"),
        AsrSegment(index=3, start_sec=15.0, end_sec=18.0, text="c", language="ja"),
    ]
    sliced = slice_asr_segments(segs, start_sec=2.0, duration_sec=8.0)
    assert [(s.start_sec, s.end_sec, s.text) for s in sliced] == [
        (2.0, 4.0, "a"),
        (8.0, 10.0, "b"),
    ]


def test_youtube_extractor_prefers_json3_with_word_timestamps_and_clause_split(tmp_path: Path) -> None:
    from core.infra.subtitle.extractor import parse_youtube_json3_to_asr_segments

    info_json = tmp_path / ".2t8_sample.info.json"
    info_json.write_text(
        json.dumps(
            {
                "id": "2t8_sample",
                "language": "en",
                "automatic_captions": {
                    "en-orig": [
                        {"ext": "vtt", "url": "https://example.com/en-auto.vtt"},
                        {"ext": "srt", "url": "https://example.com/en-auto.srt"},
                        {"ext": "json3", "url": "https://example.com/en-auto.json3"},
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    sample_json3 = json.dumps(
        {
            "events": [
                {
                    "tStartMs": 200,
                    "dDurationMs": 4200,
                    "segs": [
                        {"utf8": "There", "tOffsetMs": 0},
                        {"utf8": " are", "tOffsetMs": 200},
                        {"utf8": " features", "tOffsetMs": 450},
                        {"utf8": " that", "tOffsetMs": 800},
                        {"utf8": " blow", "tOffsetMs": 1050},
                        {"utf8": " your", "tOffsetMs": 1300},
                        {"utf8": " mind.", "tOffsetMs": 1550},
                        {"utf8": " And", "tOffsetMs": 2000},
                        {"utf8": " then", "tOffsetMs": 2250},
                        {"utf8": " features", "tOffsetMs": 2550},
                        {"utf8": " that", "tOffsetMs": 2950},
                        {"utf8": " blow", "tOffsetMs": 3250},
                        {"utf8": " your", "tOffsetMs": 3500},
                        {"utf8": " wallet.", "tOffsetMs": 3750},
                    ],
                },
                {
                    "tStartMs": 4600,
                    "dDurationMs": 900,
                    "segs": [{"utf8": "[Music]", "tOffsetMs": 0}],
                },
            ]
        }
    )

    direct = parse_youtube_json3_to_asr_segments(sample_json3, language="en")
    assert len(direct) >= 2
    assert any("blow your mind." in s.text for s in direct)
    assert any("blow your wallet." in s.text for s in direct)
    assert all("[Music]" not in s.text or s.text.strip() == "[Music]" for s in direct)
    assert len(direct[0].words) > 0

    fetched_urls: list[str] = []

    def fake_download(url: str, headers=None, timeout: float = 15.0) -> str:
        fetched_urls.append(url)
        return sample_json3

    with patch("core.infra.subtitle.extractor._download_subtitle_text", side_effect=fake_download):
        res = extract_youtube_subtitle_segments(info_json, source_lang="en", target_lang="ko")

    assert res is not None
    assert fetched_urls == ["https://example.com/en-auto.json3"]
    assert "json3" in res.source_label
    assert len(res.segments[0].words) >= 2
    assert len(res.segments) >= 2


def test_parse_youtube_json3_punctuationless_pulls_back_dangling_clause_tail() -> None:
    """구두점 없는 유튜브 자동 CC(json3)에서 `as it` 같은 2단어 불완전 꼬리가 앞 세그먼트 끝에 매달리지 않고 다음 절로 넘어간다."""
    from core.infra.subtitle.extractor import parse_youtube_json3_to_asr_segments

    words = [
        ("and", 0), ("warm", 220), ("colors", 480), ("gravitate", 780),
        ("towards", 1120), ("orange", 1420),
        ("this", 2050), ("is", 2280), ("very", 2480), ("important", 2750),
        ("to", 3120), ("understand", 3320), ("in", 3740), ("photography", 3940),
        ("as", 4400), ("it", 4600), ("affects", 4820), ("the", 5120),
        ("mood", 5300), ("of", 5580), ("your", 5760), ("shot", 6020),
    ]
    payload = json.dumps(
        {
            "events": [
                {
                    "tStartMs": 10000,
                    "dDurationMs": 6800,
                    "segs": [{"utf8": w if i == 0 else f" {w}", "tOffsetMs": off} for i, (w, off) in enumerate(words)],
                }
            ]
        }
    )

    segs = parse_youtube_json3_to_asr_segments(payload, language="en")
    assert len(segs) >= 2
    for seg in segs[:-1]:
        low = seg.text.lower().strip()
        assert not low.endswith(" as it"), f"앞 세그먼트 끝에 불완전 꼬리 잔존: {seg.text!r}"
        assert not low.endswith(" as"), f"앞 세그먼트 끝에 전치사/접속사 잔존: {seg.text!r}"
    joined = " ".join(s.text for s in segs)
    assert "affects the mood of your shot" in joined
    assert all(s.end_sec > s.start_sec for s in segs)
    for prev, cur in zip(segs, segs[1:]):
        assert cur.start_sec >= prev.end_sec - 0.05


def test_preextracted_subtitles_loop_assigns_speaker_gender_when_diarization_enabled(tmp_path: Path) -> None:
    import wave
    import numpy as np

    settings = load_settings()
    settings.temp_dir = tmp_path / "tmp"
    settings.cache_db_path = tmp_path / "cache.sqlite3"

    sr = 16000
    t = np.linspace(0.0, 4.0, int(sr * 4.0), endpoint=False)
    # 저주파 F0=110Hz 남성 성도 공명 합성 파형
    sig = (0.55 * np.sin(2.0 * np.pi * 110.0 * t) + 0.35 * np.sin(2.0 * np.pi * 220.0 * t) + 0.15 * np.sin(2.0 * np.pi * 330.0 * t))
    pcm = (np.clip(sig, -1.0, 1.0) * 32767.0).astype("<i2")
    wav_src = tmp_path / "male.wav"
    with wave.open(str(wav_src), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())

    video = tmp_path / "male_talk.mp4"
    video.write_bytes(b"mp4")
    cues = ExtractedSubtitles(
        segments=[
            AsrSegment(index=1, start_sec=0.2, end_sec=2.0, text="Hey guys look at this.", language="en"),
        ],
        language="en",
        source_label="유튜브 자동 CC (en/json3)",
        is_auto=True,
    )

    session = LivePlayerSession(
        "cc-spk-test",
        LivePlayerOptions(
            video_path=video,
            source_lang="en",
            target_lang="ko",
            buffer_mode="lookahead_3m",
            lookahead_sec=60.0,
            batch_schedule=[2, 4, 8],
            use_translation_cache=False,
            use_saved_state=False,
            prefer_existing_subtitles=True,
            enable_speaker_diarization=True,
            media_duration_sec=10.0,
            subtitle_extractor=lambda: cues,
            chunk_audio_extractor=lambda dst, _f, _s, _d: (dst.write_bytes(wav_src.read_bytes()), dst)[1],
        ),
        settings,
        audio_extractor=_FailIfCalledAudio(duration_sec=10.0),
        asr_registry=_FailIfCalledAsrRegistry(),
        translator_registry=_DummyTranslatorRegistry(),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    session.start()
    try:
        deadline = time.monotonic() + 10.0
        snap: dict = {}
        while time.monotonic() < deadline:
            snap, _ = session.subscribe_with_snapshot()
            if snap.get("segments"):
                break
            time.sleep(0.05)

        assert snap["segments"], "CC 패스트패스 세그먼트가 생성되어야 합니다"
        seg0 = snap["segments"][0]
        assert seg0["speaker"] != ""
        assert seg0["speaker_gender"] == "male"
        assert seg0["voice_id"].startswith("M")
    finally:
        session.stop()


class _FailIfCalledTranslatorRegistry:
    def get_translator(self, options):
        raise AssertionError("한국어 기존 자막 직출 경로에서는 번역기(LLM)를 로드하면 안 됩니다.")


def test_parse_multilang_smi_and_sidecar_korean_passthrough(tmp_path: Path) -> None:
    from core.infra.subtitle.extractor import extract_sidecar_subtitle_segments, parse_smi_subtitles

    smi_content = """<SAMI>
<HEAD>
<STYLE TYPE="text/css">
<!--
.KRCC { Name:한국어; lang:ko-KR; SAMIType:CC; }
.ENCC { Name:English; lang:en-US; SAMIType:CC; }
-->
</STYLE>
</HEAD>
<BODY>
<SYNC Start=7100>
  <P Class=KRCC>주인님
  <P Class=ENCC>MY LORD
<SYNC Start=8666>
  <P Class=KRCC>덤블도어에게 한 가지 예언이 전해졌습니다
  <P Class=ENCC>A PROPHECY HAS BEEN MADE TO DUMBLEDORE
<SYNC Start=11000>
  <P Class=KRCC>&nbsp;
  <P Class=ENCC>&nbsp;
</BODY>
</SAMI>
"""
    parsed = parse_smi_subtitles(smi_content, source_lang="en", target_lang="ko")
    assert parsed is not None
    assert parsed.already_translated is True
    assert parsed.pretranslated_segments is not None
    assert len(parsed.pretranslated_segments) == 2
    assert parsed.pretranslated_segments[0].source_text == "MY LORD"
    assert parsed.pretranslated_segments[0].translated_text == "주인님"
    assert parsed.pretranslated_segments[1].source_text == "A PROPHECY HAS BEEN MADE TO DUMBLEDORE"
    assert parsed.pretranslated_segments[1].translated_text == "덤블도어에게 한 가지 예언이 전해졌습니다"

    # 업로드 접두어(8자리 hex_)가 붙은 영상도 원본 이름의 .ko.smi + .en.smi 쌍을 자동 감지하고
    # prefer_existing_subtitles=False 상태에서도 번역기 호출 없이 즉시 출력되는지 검증
    video = tmp_path / "67050b0a_harry_potter.mp4"
    video.write_bytes(b"mp4")
    (tmp_path / "harry_potter.smi").write_text(smi_content, encoding="utf-8-sig")

    sidecar = extract_sidecar_subtitle_segments(video, source_lang="en", target_lang="ko")
    assert sidecar is not None
    assert sidecar.already_translated is True

    settings = load_settings()
    settings.temp_dir = tmp_path / "tmp"
    settings.cache_db_path = tmp_path / "cache.sqlite3"

    # 1) 배치 파이프라인: ASR 및 번역기 모두 호출하지 않고 즉시 출력
    service = PipelineService(
        settings,
        audio_extractor=_FailIfCalledAudio(duration_sec=15.0),
        asr_registry=_FailIfCalledAsrRegistry(),
        translator_registry=_FailIfCalledTranslatorRegistry(),
    )
    out_dir = tmp_path / "out"
    res = service.run(
        PipelineOptions(
            video_path=video,
            output_dir=out_dir,
            output_formats=["smi", "srt"],
            source_lang="en",
            target_lang="ko",
            prefer_existing_subtitles=False,
        )
    )
    assert res.stats["asr_skipped"] is True
    assert [s.translated_text for s in res.segments] == [
        "주인님",
        "덤블도어에게 한 가지 예언이 전해졌습니다",
    ]
    assert [s.source_text for s in res.segments] == [
        "MY LORD",
        "A PROPHECY HAS BEEN MADE TO DUMBLEDORE",
    ]

    # 2) 실시간 플레이어 세션: ASR 및 번역기 로드 없이 즉시 COMPLETED 및 한/영 세그먼트 제공
    session = LivePlayerSession(
        "smi-ko-passthrough",
        LivePlayerOptions(
            video_path=video,
            source_lang="en",
            target_lang="ko",
            use_saved_state=False,
            prefer_existing_subtitles=False,
            media_duration_sec=15.0,
        ),
        settings,
        audio_extractor=_FailIfCalledAudio(duration_sec=15.0),
        asr_registry=_FailIfCalledAsrRegistry(),
        translator_registry=_FailIfCalledTranslatorRegistry(),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )
    session.start()
    try:
        deadline = time.monotonic() + 5.0
        snap: dict = {}
        while time.monotonic() < deadline:
            snap, _ = session.subscribe_with_snapshot()
            if snap.get("status") == LiveSessionStatus.COMPLETED.value:
                break
            time.sleep(0.03)
        assert snap.get("status") == LiveSessionStatus.COMPLETED.value
        assert [s["translated_text"] for s in snap["segments"]] == [
            "주인님",
            "덤블도어에게 한 가지 예언이 전해졌습니다",
        ]
        assert [s["source_text"] for s in snap["segments"]] == [
            "MY LORD",
            "A PROPHECY HAS BEEN MADE TO DUMBLEDORE",
        ]
    finally:
        session.stop()


def test_prefer_hardsub_ocr_and_smi_writer_split_files(tmp_path: Path, monkeypatch) -> None:
    """prefer_hardsub_ocr 활성화 시 하드섭 OCR이 호출되고, SMI 저장 시 .ko.smi/.en.smi/.txt가 자동 분리 생성되는지 검증."""
    from core.domain.models import SubtitleSegment
    from core.infra.subtitle.extractor import extract_local_subtitle_segments
    from core.infra.subtitle.hardsub_ocr import write_source_sidecar_files
    from core.infra.subtitle.writers import get_subtitle_writer
    import core.infra.subtitle.hardsub_ocr as hardsub_mod

    video = tmp_path / "67050b0a_episode01.mp4"
    video.write_bytes(b"mp4")

    ocr_asr_segs = [
        AsrSegment(index=1, start_sec=7.099, end_sec=8.400, text="MY LORD", language="en"),
        AsrSegment(
            index=2,
            start_sec=8.665,
            end_sec=10.800,
            text="A PROPHECY HAS BEEN MADE TO DUMBLEDORE",
            language="en",
        ),
    ]

    def _fake_hardsub(vpath, **kwargs):
        write_source_sidecar_files(Path(vpath), ocr_asr_segs, lang="en")
        return ExtractedSubtitles(
            segments=ocr_asr_segs,
            language="en",
            source_label="영상 하드섭 OCR (RapidOCR 30fps · 2문장)",
            is_auto=False,
            already_translated=False,
            available_languages=("en",),
        )

    monkeypatch.setattr(hardsub_mod, "extract_hardsub_subtitle_segments", _fake_hardsub)

    extracted = extract_local_subtitle_segments(
        video,
        source_lang="en",
        target_lang="ko",
        prefer_existing_subtitles=False,
        prefer_hardsub_ocr=True,
    )
    assert extracted is not None
    assert "하드섭 OCR" in extracted.source_label
    assert len(extracted.segments) == 2
    assert (tmp_path / "67050b0a_episode01.en.smi").is_file()
    assert (tmp_path / "episode01.en.smi").is_file()
    assert not (tmp_path / "episode01.en.txt").is_file()

    # SMI Writer 호출 시 다국어 통합 .smi 1종만 생성되고 .ko.smi/.en.smi/.txt는 불필요하게 중복 생성되지 않는지 확인
    sub_segs = [
        SubtitleSegment(
            index=1,
            start_sec=7.099,
            end_sec=8.400,
            source_text="MY LORD",
            translated_text="주인님",
            source_lang="en",
            target_lang="ko",
        ),
        SubtitleSegment(
            index=2,
            start_sec=8.665,
            end_sec=10.800,
            source_text="A PROPHECY HAS BEEN MADE TO DUMBLEDORE",
            translated_text="덤블도어에게 한 가지 예언이 전해졌습니다",
            source_lang="en",
            target_lang="ko",
        ),
    ]
    smi_out_dir = tmp_path / "smi_only_out"
    smi_out_dir.mkdir(parents=True, exist_ok=True)
    smi_writer = get_subtitle_writer("smi")
    smi_writer.write(sub_segs, smi_out_dir / "67050b0a_episode01.smi", title="episode01")

    for stem in ("67050b0a_episode01", "episode01"):
        assert (smi_out_dir / f"{stem}.smi").is_file()
        assert not (smi_out_dir / f"{stem}.ko.smi").is_file()
        assert not (smi_out_dir / f"{stem}.en.smi").is_file()
        assert not (smi_out_dir / f"{stem}.ko.txt").is_file()
        assert not (smi_out_dir / f"{stem}.en.txt").is_file()


def test_foreign_sidecar_smi_without_ko_auto_detected_and_translated_then_cached_as_ko_smi(
    tmp_path: Path,
) -> None:
    """외국어 사이드카(.en.smi 또는 .ja.smi)만 있고 .ko.smi가 없을 때:
    1) 옵션 체크 없이도 자동 감지하여 ASR을 건너뛰고 한국어 번역을 수행하고
    2) 번역 완료 시 같은 폴더에 .ko.smi / .smi를 자동 저장해 다음 실행부터는 무번역 즉시 출력하는지 검증합니다.
    """
    from core.infra.subtitle.extractor import extract_local_subtitle_segments

    video = tmp_path / "other_video.mp4"
    video.write_bytes(b"fake-video")
    en_smi = tmp_path / "other_video.en.smi"
    en_smi.write_text(
        "<SAMI>\n<HEAD><STYLE TYPE=\"text/css\"><!--\n"
        ".ENUSCC { Name:English; lang:en-US; }\n"
        "--></STYLE></HEAD>\n<BODY>\n"
        "<SYNC Start=1000><P Class=ENUSCC>Hello Hogwarts\n"
        "<SYNC Start=3000><P Class=ENUSCC>&nbsp;\n"
        "<SYNC Start=3500><P Class=ENUSCC>Welcome back\n"
        "<SYNC Start=5500><P Class=ENUSCC>&nbsp;\n"
        "</BODY>\n</SAMI>\n",
        encoding="utf-8",
    )

    # 1단계: .en.smi만 존재할 때 prefer_existing_subtitles=False 상태에서도 자동 인식 (already_translated=False)
    extracted_first = extract_local_subtitle_segments(
        video,
        source_lang="auto",
        target_lang="ko",
        prefer_existing_subtitles=False,
    )
    assert extracted_first is not None
    assert extracted_first.already_translated is False
    assert extracted_first.language == "en"
    assert [s.text for s in extracted_first.segments] == ["Hello Hogwarts", "Welcome back"]

    # LivePlayerSession에서 ASR 없이 번역기가 호출되고 완료 후 .ko.smi가 같은 폴더에 자동 생성되는지 확인
    settings = load_settings()
    settings.temp_dir = tmp_path / "tmp"
    settings.cache_db_path = tmp_path / "cache.sqlite3"
    session = LivePlayerSession(
        "foreign-sidecar-translate-test",
        LivePlayerOptions(
            video_path=video,
            source_lang="auto",
            target_lang="ko",
            buffer_mode="full",
            lookahead_sec=60.0,
            batch_schedule=[4],
            use_translation_cache=False,
            use_saved_state=False,
            prefer_existing_subtitles=False,
            media_duration_sec=10.0,
        ),
        settings,
        audio_extractor=_FailIfCalledAudio(duration_sec=10.0),
        asr_registry=_FailIfCalledAsrRegistry(),
        translator_registry=_DummyTranslatorRegistry(),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    session.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            snap, _ = session.subscribe_with_snapshot()
            if snap["status"] == LiveSessionStatus.COMPLETED.value:
                break
            time.sleep(0.05)

        snap, _ = session.subscribe_with_snapshot()
        assert snap["status"] == LiveSessionStatus.COMPLETED.value
        assert [s["translated_text"] for s in snap["segments"]] == [
            "[KO:en] Hello Hogwarts",
            "[KO:en] Welcome back",
        ]
    finally:
        session.stop()

    # 번역 완료 후 같은 폴더에 한/영 통합 .smi 가 자동 생성되었는지 확인
    assert (tmp_path / "other_video.smi").is_file()
    assert not (tmp_path / "other_video.ko.smi").is_file()

    # 2단계: 이제 통합 .smi(KRCC+ENCC)가 존재하므로 다시 열면 번역 없이 즉시 출력(already_translated=True)
    extracted_second = extract_local_subtitle_segments(
        video,
        source_lang="auto",
        target_lang="ko",
        prefer_existing_subtitles=False,
    )
    assert extracted_second is not None
    assert extracted_second.already_translated is True
    assert [s.translated_text for s in extracted_second.pretranslated_segments] == [
        "[KO:en] Hello Hogwarts",
        "[KO:en] Welcome back",
    ]
    assert [s.source_text for s in extracted_second.pretranslated_segments] == [
        "Hello Hogwarts",
        "Welcome back",
    ]


def test_youtube_track_selector_rejects_tlang_autotranslated_and_uses_orig_hint(tmp_path: Path) -> None:
    """URL에 tlang= 이 포함된 유튜브 자동번역 트랙(en/ja 등)을 원어로 오인하지 않고, 미기재 언어도 자동자막 힌트로 정합합니다."""
    from core.infra.subtitle.extractor import extract_youtube_subtitle_segments, inspect_youtube_subtitle_tracks

    # 1) 한국어 영상에서 자동번역 tlang=en / tlang=ja 만 있고 원어는 ko-orig 일 때:
    #    inspect_youtube_subtitle_tracks 는 auto_langs=['ko'] 만 반환해야 하며, auto 추출 시 tlang=en 을 고르지 않아야 함
    ko_info = tmp_path / "ko_video.info.json"
    ko_info.write_text(
        json.dumps(
            {
                "id": "ko123",
                "language": "ko",
                "subtitles": {},
                "automatic_captions": {
                    "zh-Hans": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ko&tlang=zh-Hans"}],
                    "en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ko&tlang=en"}],
                    "ja": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ko&tlang=ja"}],
                    "ko-orig": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?v=ko123&lang=ko&caps=asr"}],
                    "ko": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?v=ko123&lang=ko&caps=asr"}],
                },
            }
        ),
        encoding="utf-8",
    )
    meta = inspect_youtube_subtitle_tracks(ko_info)
    assert meta["auto_langs"] == ["ko"]

    with patch("core.infra.subtitle.extractor._download_subtitle_text") as dl_mock:
        picked_ko_vid = extract_youtube_subtitle_segments(ko_info, source_lang="auto", target_lang="ko")
    assert picked_ko_vid is None
    assert dl_mock.call_count == 0

    # 2) payload["language"] 가 비어 있고 공식 CC가 en/ja 두 개일 때, automatic_captions 의 ja-orig 를 힌트로 ja CC 선택
    multi_cc_info = tmp_path / "multi_cc.info.json"
    multi_cc_info.write_text(
        json.dumps(
            {
                "id": "mc123",
                "language": "",
                "subtitles": {
                    "en": [{"ext": "vtt", "url": "https://example.com/en.vtt"}],
                    "ja": [{"ext": "vtt", "url": "https://example.com/ja.vtt"}],
                },
                "automatic_captions": {
                    "ja-orig": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=ja"}],
                    "en": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=ja&tlang=en"}],
                },
            }
        ),
        encoding="utf-8",
    )
    fetched: list[str] = []

    def _fake_dl(url: str, headers=None, timeout: float = 15.0) -> str:
        fetched.append(url)
        return "WEBVTT\n\n00:00.500 --> 00:02.000\nこんにちは\n"

    with patch("core.infra.subtitle.extractor._download_subtitle_text", side_effect=_fake_dl):
        res_multi = extract_youtube_subtitle_segments(multi_cc_info, source_lang="auto", target_lang="ko")
    assert res_multi is not None
    assert res_multi.language == "ja"
    assert fetched == ["https://example.com/ja.vtt"]


def test_extract_youtube_subtitle_prefers_official_target_then_auto_target_fallback(tmp_path: Path) -> None:
    """유튜브 공식 더빙 시 목표 언어 일반 자막을 최우선으로 고르고, 없으면 생성/자동번역 자막으로 폴백합니다."""
    from core.infra.subtitle.extractor import extract_youtube_subtitle_segments, inspect_youtube_subtitle_tracks

    both_info = tmp_path / "dub_both_subs.info.json"
    both_info.write_text(
        json.dumps(
            {
                "id": "dub1",
                "language": "en",
                "subtitles": {
                    "en": [{"ext": "vtt", "url": "https://example.com/en.vtt"}],
                    "ko": [{"ext": "vtt", "url": "https://example.com/ko_official.vtt"}],
                },
                "automatic_captions": {
                    "en-orig": [{"ext": "vtt", "url": "https://example.com/en_auto.vtt"}],
                    "ko": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=en&tlang=ko"}],
                },
            }
        ),
        encoding="utf-8",
    )

    def _dl_both(url: str, headers=None, timeout: float = 15.0) -> str:
        if "ko_official" in url:
            return "WEBVTT\n\n00:00.500 --> 00:02.000\n유튜버 일반 한국어 자막\n"
        return "WEBVTT\n\n00:00.500 --> 00:02.000\nCreator English caption\n"

    with patch("core.infra.subtitle.extractor._download_subtitle_text", side_effect=_dl_both):
        res_official = extract_youtube_subtitle_segments(
            both_info,
            source_lang="en",
            target_lang="ko",
            allow_auto_captions=True,
            prefer_target_lang=True,
        )
    assert res_official is not None
    assert res_official.already_translated is True
    assert res_official.is_auto is False
    assert "유튜버 일반 한국어 자막" in res_official.pretranslated_segments[0].translated_text

    # 일반 한국어 자막 없이 영어 일반 자막 + 한국어 자동 생성·번역 자막만 있는 경우 -> 한국어 생성 자막 우선 폴백 + 영어 원문 페어링
    auto_only_info = tmp_path / "dub_auto_sub.info.json"
    auto_only_info.write_text(
        json.dumps(
            {
                "id": "dub2",
                "language": "en",
                "subtitles": {
                    "en": [{"ext": "vtt", "url": "https://example.com/en.vtt"}],
                },
                "automatic_captions": {
                    "en-orig": [{"ext": "vtt", "url": "https://example.com/en_auto.vtt"}],
                    "ko": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=en&tlang=ko"}],
                },
            }
        ),
        encoding="utf-8",
    )
    insp = inspect_youtube_subtitle_tracks(auto_only_info)
    assert insp["auto_langs"] == ["en"]
    assert "ko" in insp["auto_target_langs"]

    def _dl_auto(url: str, headers=None, timeout: float = 15.0) -> str:
        if "tlang=ko" in url:
            return "WEBVTT\n\n00:00.500 --> 00:02.000\n자동 생성 한국어 자막\n"
        return "WEBVTT\n\n00:00.500 --> 00:02.000\nOriginal English line\n"

    with patch("core.infra.subtitle.extractor._download_subtitle_text", side_effect=_dl_auto):
        res_auto = extract_youtube_subtitle_segments(
            auto_only_info,
            source_lang="en",
            target_lang="ko",
            allow_auto_captions=True,
            prefer_target_lang=True,
        )
    assert res_auto is not None
    assert res_auto.already_translated is True
    assert res_auto.is_auto is True
    assert res_auto.language == "en"
    assert res_auto.pretranslated_segments[0].source_text == "Original English line"
    assert res_auto.pretranslated_segments[0].translated_text == "자동 생성 한국어 자막"




