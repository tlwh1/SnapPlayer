"""배치 큐/무손실 병합 · 파이프라인/FFmpeg E2E · 하드섭 OCR · 시각 맥락 · 자막 출력기 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_batch_queue_and_muxing.py]
# ══════════════════════════════════════════════════════════════════════════════

import json
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

import server
from config import load_settings
from core.domain.models import (
    AsrSegment,
    JobStage,
    LivePlayerOptions,
    PipelineOptions,
    PipelineResult,
    MediaInfo,
    SubtitleSegment,
)
from core.infra.media.youtube_resolver import (
    YouTubeResolver,
    extract_youtube_playlist_id,
    is_youtube_playlist_url,
)
from core.infra.subtitle.muxer import (
    build_default_mux_output_path,
    mux_segments_into_video,
    resolve_iso639_2_language,
    resolve_mux_target_spec,
)
from core.service.batch_queue_service import (
    BatchQueueManager,
    expand_batch_sources,
)
from core.service.live.manager import LivePlayerManager


def _create_sample_mp4(target: Path) -> None:
    ffmpeg_bin = shutil.which("ffmpeg")
    assert ffmpeg_bin, "FFmpeg가 시스템 PATH에 필요합니다."
    cmd = [
        ffmpeg_bin,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=320x180:d=1.5:r=24",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=1.5",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        str(target),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"샘플 MP4 생성 실패: {proc.stderr}"


def _probe_streams(media_path: Path) -> list[dict[str, Any]]:
    ffprobe_bin = shutil.which("ffprobe")
    assert ffprobe_bin, "FFprobe가 시스템 PATH에 필요합니다."
    proc = subprocess.run(
        [ffprobe_bin, "-v", "quiet", "-print_format", "json", "-show_streams", str(media_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(proc.stdout or "{}").get("streams", [])


def test_mux_spec_resolution_and_iso_lang():
    assert resolve_mux_target_spec(Path("ep01.mp4")) == (".mp4", "mov_text")
    assert resolve_mux_target_spec(Path("ep01.mkv")) == (".mkv", "srt")
    assert resolve_mux_target_spec(Path("ep01.avi")) == (".mkv", "srt")
    assert resolve_mux_target_spec(Path("ep01.mp4"), requested_container="mkv") == (".mkv", "srt")
    assert resolve_mux_target_spec(Path("ep01.mkv"), requested_container="mp4") == (".mp4", "mov_text")
    assert resolve_iso639_2_language("ko") == "kor"
    assert resolve_iso639_2_language("ja") == "jpn"
    out, codec = build_default_mux_output_path(Path("D:/v/test.avi"), Path("D:/v/out"))
    assert out == Path("D:/v/out/test_sub.mkv")
    assert codec == "srt"


def test_mux_segments_into_mp4_and_mkv_real_ffmpeg(tmp_path: Path):
    src_mp4 = tmp_path / "demo.mp4"
    _create_sample_mp4(src_mp4)
    segments = [
        SubtitleSegment(index=1, start_sec=0.1, end_sec=1.2, source_text="Hello", translated_text="안녕하세요"),
    ]

    mp4_res = mux_segments_into_video(
        src_mp4,
        segments,
        tmp_path,
        container="mp4",
        subtitle_lang="ko",
    )
    assert mp4_res.output_path.name == "demo_sub.mp4"
    assert mp4_res.output_path.is_file()
    assert mp4_res.subtitle_codec == "mov_text"
    mp4_streams = _probe_streams(mp4_res.output_path)
    sub_mp4 = [s for s in mp4_streams if s.get("codec_type") == "subtitle"]
    assert len(sub_mp4) == 1
    assert sub_mp4[0].get("codec_name") == "mov_text"
    assert sub_mp4[0].get("tags", {}).get("language") == "kor"
    assert sub_mp4[0].get("disposition", {}).get("default") == 1

    mkv_res = mux_segments_into_video(
        src_mp4,
        segments,
        tmp_path,
        container="mkv",
        subtitle_lang="ko",
    )
    assert mkv_res.output_path.name == "demo_sub.mkv"
    assert mkv_res.output_path.is_file()
    mkv_streams = _probe_streams(mkv_res.output_path)
    sub_mkv = [s for s in mkv_streams if s.get("codec_type") == "subtitle"]
    assert len(sub_mkv) == 1
    assert sub_mkv[0].get("codec_name") == "subrip"


def test_player_mux_keeps_same_title_and_parallel_outputs_separate(tmp_path: Path):
    src = tmp_path / "sample.mp4"
    _create_sample_mp4(src)
    settings = load_settings().model_copy(update={
        "output_dir": tmp_path / "output",
        "cache_db_path": tmp_path / "translation.db",
        "session_state_db_path": tmp_path / "session.db",
    })
    manager = LivePlayerManager(settings)

    def create_session(video_id: str) -> str:
        return manager.create_session(LivePlayerOptions(
            video_path=src, media_title="Shared title", target_lang="ko",
            source_url=f"https://www.youtube.com/watch?v={video_id}",
        ), auto_start=False).session_id

    def mux(session_id: str, text: str) -> Path:
        return manager.mux_session_video(session_id, container="mp4", edited_segments=[
            SubtitleSegment(index=1, start_sec=0.1, end_sec=1.2, source_text="Hello", translated_text=text),
        ])

    def subtitles(result: Path) -> str:
        proc = subprocess.run([settings.ffmpeg_bin, "-v", "error", "-i", str(result), "-map", "0:s:0", "-f", "srt", "-"],
                              capture_output=True, text=True, encoding="utf-8", check=True)
        return proc.stdout

    first_id = create_session("aaaaaaaaaaa")
    second_id = create_session("bbbbbbbbbbb")
    first = mux(first_id, "First output")
    original = first.read_bytes()
    second = mux(second_id, "Second output")
    assert first.parent != second.parent
    assert first.read_bytes() == original
    assert "Second output" in subtitles(second)

    with ThreadPoolExecutor(max_workers=2) as pool:
        submitted = [(text, pool.submit(mux, first_id, text)) for text in ("Concurrent A", "Concurrent B")]
        results = {text: result.result(timeout=20) for text, result in submitted}
    assert len({first, *results.values()}) == 3
    assert first.read_bytes() == original
    for text, output in results.items():
        content = subtitles(output)
        assert text in content
        assert all(other not in content for other in results if other != text)
    assert not list(first.parent.glob(".snapplayer-*"))


def test_youtube_playlist_detection_and_expansion(monkeypatch):
    assert is_youtube_playlist_url("https://www.youtube.com/playlist?list=PL1234567890")
    assert extract_youtube_playlist_id("https://www.youtube.com/watch?v=abc123&list=PLabcdef1234") == "PLabcdef1234"
    assert extract_youtube_playlist_id("https://www.youtube.com/watch?v=abc123&list=RDabc123") is None

    resolver = YouTubeResolver(load_settings())
    monkeypatch.setattr(
        resolver,
        "_exec_yt_dlp_json",
        lambda *_args, **_kw: {
            "title": "JP Study Series",
            "entries": [
                {"id": "vid_aaa111", "title": "Lesson 1", "duration": 120},
                {"id": "vid_priv", "title": "[Private video]", "duration": 0},
                {"id": "vid_bbb222", "title": "Lesson 2", "duration": 180},
                {"id": "vid_aaa111", "title": "Duplicate", "duration": 120},
            ],
        },
    )
    items = resolver.expand_playlist("https://www.youtube.com/playlist?list=PLstudy12345")
    assert [it["source"] for it in items] == [
        "https://www.youtube.com/watch?v=vid_aaa111",
        "https://www.youtube.com/watch?v=vid_bbb222",
    ]
    assert items[0]["playlist_title"] == "JP Study Series"


def test_expand_batch_sources_natural_sort_and_dedupe(tmp_path: Path):
    folder = tmp_path / "series"
    folder.mkdir()
    for name in ("ep10.mp4", "ep2.mkv", "ep1.mp4", "ep1_sub.mp4", "notes.txt"):
        (folder / name).write_bytes(b"00")

    res = expand_batch_sources(
        [
            str(folder),
            str(folder / "ep2.mkv"),
            "https://youtu.be/dQw4w9WgXcQ?t=10",
            str(tmp_path / "missing.mp4"),
        ]
    )
    titles = [it["title"] for it in res["items"]]
    assert titles == ["ep1", "ep2", "ep10", "YouTube (dQw4w9WgXcQ)"]
    assert len(res["errors"]) == 1


def test_batch_queue_manager_sequential_retry_and_cancel():
    manager = BatchQueueManager(max_retained_queues=4)
    attempts: dict[str, int] = {}
    started_order: list[str] = []
    block_second = threading.Event()

    def runner(qstate, item, _tpl):
        started_order.append(item.source)
        attempts[item.source] = attempts.get(item.source, 0) + 1
        if item.source == "v2.mp4" and attempts[item.source] == 1:
            raise RuntimeError("일시 오류")
        if item.source == "v2.mp4":
            block_second.wait(timeout=0.05)
        with qstate.lock:
            item.status = "completed"
            item.percent = 100.0
            item.stage = "completed"
            item.message = "완료"
        qstate.publish()

    q = manager.create_queue(
        [{"source": "v1.mp4"}, {"source": "v2.mp4"}, {"source": "v3.mp4"}],
        payload_template={},
        runner_fn=runner,
    )
    assert q.worker is not None
    q.worker.join(timeout=5.0)
    snap = q.snapshot()
    assert started_order == ["v1.mp4", "v2.mp4", "v3.mp4"]
    assert snap["status"] == "partial_failed"
    assert snap["completed"] == 2
    assert snap["failed"] == 1

    q_retry = manager.retry_failed(q.queue_id, runner_fn=runner)
    assert q_retry.worker is not None
    q_retry.worker.join(timeout=5.0)
    snap2 = q_retry.snapshot()
    assert snap2["status"] == "completed"
    assert snap2["completed"] == 3


def test_api_mux_job_and_batch_queue_endpoints(tmp_path: Path, monkeypatch):
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    src_mp4 = tmp_path / "api_demo.mp4"
    _create_sample_mp4(src_mp4)

    # 1. /api/batch-queues/expand 테스트
    exp_resp = client.post(
        "/api/batch-queues/expand",
        json={"sources": [str(src_mp4)], "expand_playlists": True},
    )
    assert exp_resp.status_code == 200
    assert len(exp_resp.json()["items"]) == 1

    # 2. /api/jobs/{job_id}/mux 및 /download/muxed 테스트
    seg = SubtitleSegment(index=1, start_sec=0.1, end_sec=1.1, source_text="Hi", translated_text="안녕")
    opts = PipelineOptions(video_path=src_mp4, output_dir=tmp_path, target_lang="ko")
    job = server.JobState(
        job_id="muxtest01",
        video_path=src_mp4,
        options=opts,
        stage=JobStage.COMPLETED,
        segments=[seg],
        result=PipelineResult(
            job_id="muxtest01",
            media_info=MediaInfo(path=src_mp4, duration_sec=1.5, has_audio=True),
            detected_language="en",
            segments=[seg],
            output_files={},
            elapsed_sec=0.5,
        ),
    )
    with server.JOBS_LOCK:
        server.JOBS["muxtest01"] = job

    try:
        mux_resp = client.post("/api/jobs/muxtest01/mux", json={"container": "mkv"})
        assert mux_resp.status_code == 200
        mux_data = mux_resp.json()
        assert mux_data["filename"] == "api_demo_sub.mkv"
        assert Path(mux_data["output_path"]).is_file()

        dl_resp = client.get("/api/jobs/muxtest01/download/muxed")
        assert dl_resp.status_code == 200
        assert len(dl_resp.content) > 1000
    finally:
        with server.JOBS_LOCK:
            server.JOBS.pop("muxtest01", None)

    # 3. /api/player/sessions/{id}/mux 엔드포인트 테스트
    dummy_session = type(
        "DummyPlayerSession",
        (),
        {
            "options": LivePlayerOptions(video_path=src_mp4, target_lang="ko"),
            "segments": [seg],
        },
    )()
    monkeypatch.setattr(server.player_manager, "get_session", lambda sid: dummy_session if sid == "ps01" else None)
    monkeypatch.setattr(
        server.player_manager,
        "mux_session_video",
        lambda sid, **_kw: tmp_path / "api_demo_sub.mkv",
    )
    pmux_resp = client.post("/api/player/sessions/ps01/mux", json={"container": "mkv"})
    assert pmux_resp.status_code == 200
    assert pmux_resp.json()["filename"] == "api_demo_sub.mkv"
    pdl_resp = client.get("/api/player/sessions/ps01/download-muxed?container=mkv")
    assert pdl_resp.status_code == 200
    assert len(pdl_resp.content) > 1000
    download_url = pmux_resp.json()["download_url"]
    monkeypatch.setattr(server.player_manager, "get_session", lambda _sid: None)
    assert client.head(download_url).status_code == 200
    assert client.get(download_url).content == pdl_resp.content
    assert client.head(download_url.replace("/ps01/", "/different-session/")).status_code == 410

    # 4. /api/batch-queues 생성 + 조회 + 취소 테스트
    monkeypatch.setattr(server, "_run_queued_job_item", lambda qs, it, _tpl: (
        qs.lock.__enter__(),
        setattr(it, "status", "completed"),
        setattr(it, "percent", 100.0),
        qs.lock.__exit__(None, None, None),
    ))
    q_resp = client.post(
        "/api/batch-queues",
        json={"items": [{"source": str(src_mp4), "title": "api_demo", "kind": "file"}]},
    )
    assert q_resp.status_code == 200
    qid = q_resp.json()["queue_id"]
    time.sleep(0.1)
    q_get = client.get(f"/api/batch-queues/{qid}")
    assert q_get.status_code == 200
    assert q_get.json()["total"] == 1


def test_shift_segments_by_offset_and_player_export_offset(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import server
    from core.domain.models import LivePlayerOptions, SubtitleSegment
    from core.service.live_player_service import shift_segments_by_offset

    segs = [
        SubtitleSegment(index=1, start_sec=0.5, end_sec=2.0, source_text="a", translated_text="가"),
        SubtitleSegment(index=2, start_sec=5.0, end_sec=7.5, source_text="b", translated_text="나"),
    ]
    plus = shift_segments_by_offset(segs, 1.5)
    assert plus[0].start_sec == 2.0
    assert plus[0].end_sec == 3.5
    assert segs[0].start_sec == 0.5  # 원본 불변 보장

    minus = shift_segments_by_offset(segs, -1.0)
    assert minus[0].start_sec == 0.0
    assert minus[0].end_sec == 1.0

    # /api/player/sessions/{sid}/export 및 /download/srt?offset_sec=... 검증
    captured: dict[str, object] = {}
    out_srt = tmp_path / "offset_test.srt"
    out_srt.write_text("1\n00:00:02,000 --> 00:00:03,500\n가\n", encoding="utf-8")

    def fake_export(session_id: str, **kwargs):
        captured.update(kwargs)
        return {"srt": out_srt}

    monkeypatch.setattr(
        server.player_manager,
        "get_session",
        lambda sid: type("S", (), {"options": LivePlayerOptions(video_path=tmp_path / "v.mp4", target_lang="ko")})()
        if sid == "sync01"
        else None,
    )
    monkeypatch.setattr(server.player_manager, "export_session_subtitles", fake_export)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    exp_resp = client.post(
        "/api/player/sessions/sync01/export",
        json={"formats": ["srt"], "offset_sec": 1.5},
    )
    assert exp_resp.status_code == 200
    assert captured["offset_sec"] == 1.5

    dl_resp = client.get("/api/player/sessions/sync01/download/srt", params={"offset_sec": -0.5})
    assert dl_resp.status_code == 200
    assert captured["offset_sec"] == -0.5


def test_batch_queue_yields_item_start_during_urgent_live_gpu() -> None:
    """일괄 배치 큐 다음 항목 시작 전 긴급 실시간 보컬 분리/GPU TTS 중이면 짧게 양보해야 합니다."""
    import threading

    from core.runtime_env import reset_urgent_vocal_sep_activity_for_tests, urgent_vocal_sep_activity
    from core.service.batch_queue_service import BatchQueueManager

    mgr = BatchQueueManager()
    started_at: list[float] = []
    done = threading.Event()

    def _runner(qstate, item, _tpl) -> None:
        started_at.append(time.monotonic())
        with qstate.lock:
            item.status = "completed"
            item.percent = 100.0
        done.set()

    reset_urgent_vocal_sep_activity_for_tests()
    try:
        released_at: list[float] = []

        def _hold_urgent() -> None:
            with urgent_vocal_sep_activity():
                time.sleep(0.16)
            released_at.append(time.monotonic())

        th = threading.Thread(target=_hold_urgent, daemon=True)
        th.start()
        time.sleep(0.02)

        t0 = time.monotonic()
        mgr.create_queue(
            [{"source": "demo.mp4", "title": "demo", "kind": "file"}],
            payload_template={},
            runner_fn=_runner,
        )
        assert done.wait(timeout=3.0)
        th.join(timeout=2.0)
        assert started_at and released_at
        assert (started_at[0] - t0) >= 0.09
    finally:
        reset_urgent_vocal_sep_activity_for_tests()


# ══════════════════════════════════════════════════════════════════════════════
# [test_pipeline_mock.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path
from typing import Callable, Iterator, Optional

from config import AppSettings
from core.domain.interfaces import AsrEngineInterface, AudioExtractorInterface, TranslatorInterface
from core.domain.models import AsrSegment, JobStage, MediaInfo, PipelineOptions, ProgressEvent
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.service.pipeline_service import PipelineService


class FakeAudioExtractor(AudioExtractorInterface):
    def probe(self, media_path: Path) -> MediaInfo:
        return MediaInfo(
            path=media_path,
            duration_sec=10.0,
            has_audio=True,
            audio_codec="aac",
            video_codec="h264",
        )

    def extract_wav(
        self,
        media_path: Path,
        output_wav_path: Path,
        *,
        sample_rate: int = 16000,
        audio_filter: Optional[str] = None,
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
    ) -> Path:
        output_wav_path.parent.mkdir(parents=True, exist_ok=True)
        output_wav_path.write_bytes(b"RIFFfakewav")
        return output_wav_path


class FakeAsrEngine(AsrEngineInterface):
    engine_id = "fake_asr"

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        if on_detected_language:
            on_detected_language("ja", 0.99)
        yield AsrSegment(index=1, start_sec=0.5, end_sec=2.0, text="はじめまして。", language="ja")
        yield AsrSegment(index=2, start_sec=2.1, end_sec=3.0, text="ご視聴ありがとうございました。", language="ja")
        yield AsrSegment(index=3, start_sec=3.2, end_sec=5.5, text="よろしくお願いします。", language="ja")


class FakeAsrRegistry:
    def __init__(self) -> None:
        self.engine = FakeAsrEngine()

    def get_engine(self, backend_id: str) -> AsrEngineInterface:
        return self.engine


class CountingTranslator(TranslatorInterface):
    translator_id = "counting"

    def __init__(self) -> None:
        self.call_count = 0
        self.following_lines: list[list[str]] = []

    def translate_batch(
        self,
        texts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
        context_after: Optional[list[str]] = None,
    ) -> list[str]:
        self.call_count += len(texts)
        self.following_lines.append(list(context_after or []))
        mapping = {
            "はじめまして。": "처음 뵙겠습니다.",
            "よろしくお願いします。": "잘 부탁드립니다.",
        }
        return [mapping.get(t, f"[KO]{t}") for t in texts]


class FakeTranslatorRegistry:
    def __init__(self, translator: TranslatorInterface) -> None:
        self.translator = translator

    def get_translator(self, options: PipelineOptions) -> TranslatorInterface:
        return self.translator


def test_pipeline_filters_hallucinations_generates_srt_smi_and_uses_cache(tmp_path: Path) -> None:
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    video_file = tmp_path / "demo_ja.mp4"
    video_file.write_bytes(b"fake_video")

    translator = CountingTranslator()
    cache = SqliteTranslationCache(settings.cache_db_path)
    service = PipelineService(
        settings,
        audio_extractor=FakeAudioExtractor(),
        asr_registry=FakeAsrRegistry(),  # type: ignore[arg-type]
        translator_registry=FakeTranslatorRegistry(translator),  # type: ignore[arg-type]
        cache_repo=cache,
    )

    events: list[ProgressEvent] = []
    options = PipelineOptions(
        video_path=video_file,
        output_dir=tmp_path / "sub_out",
        output_formats=["srt", "smi"],
        translate_batch_size=2,
    )

    result1 = service.run(options, on_event=events.append)
    assert result1.detected_language == "ja"
    assert len(result1.segments) == 2  # 환각 1개 제거됨
    assert result1.stats["hallucination_dropped"] == 1
    assert translator.call_count == 2
    assert (tmp_path / "sub_out" / "demo_ja.srt").is_file()
    assert (tmp_path / "sub_out" / "demo_ja.smi").is_file()
    assert any(e.stage == JobStage.COMPLETED for e in events)

    # 동일 영상 재실행 시 SQLite 캐시 히트로 번역기 추가 호출 0회
    result2 = service.run(options)
    assert len(result2.segments) == 2
    assert translator.call_count == 2

    # 전체 전사가 준비된 경로에서는 다음 배치의 원문을 참고용으로만 제공한다.
    options.unload_asr_before_translate = True
    options.translate_batch_size = 1
    options.use_translation_cache = False
    translator.following_lines.clear()
    result = service.run(options)
    assert translator.following_lines == [["よろしくお願いします。"], []]
    assert [sub.source_text for sub in result.segments] == ["はじめまして。", "よろしくお願いします。"]


# ══════════════════════════════════════════════════════════════════════════════
# [test_ffmpeg_e2e.py]
# ══════════════════════════════════════════════════════════════════════════════

import shutil
import subprocess
from pathlib import Path

import pytest

from config import AppSettings
from core.domain.models import PipelineOptions
from core.infra.ffmpeg_audio import FfmpegAudioExtractor
from core.service.pipeline_service import PipelineService


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg 미설치 환경")
def test_real_ffmpeg_probe_and_wav_extraction_e2e(tmp_path: Path) -> None:
    sample_mp4 = tmp_path / "synth_test.mp4"
    # 2초짜리 검은 화면 + 440Hz 사인파 오디오 MP4 생성
    gen_cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=320x240:d=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=2",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-shortest",
        str(sample_mp4),
    ]
    proc = subprocess.run(gen_cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0 and sample_mp4.is_file()

    extractor = FfmpegAudioExtractor()
    info = extractor.probe(sample_mp4)
    assert info.has_audio is True
    assert info.duration_sec >= 1.8
    assert info.width == 320

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    service = PipelineService(
        settings,
        audio_extractor=extractor,
        asr_registry=FakeAsrRegistry(),  # type: ignore[arg-type]
        translator_registry=FakeTranslatorRegistry(CountingTranslator()),  # type: ignore[arg-type]
    )
    res = service.run(
        PipelineOptions(
            video_path=sample_mp4,
            output_dir=sample_mp4.parent,
            output_formats=["srt", "smi"],
        )
    )
    assert res.output_files["srt"].is_file()
    assert res.output_files["smi"].is_file()
    assert "처음 뵙겠습니다." in res.output_files["smi"].read_text(encoding="utf-8-sig")


# ══════════════════════════════════════════════════════════════════════════════
# [test_hardsub_ocr.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path
from types import SimpleNamespace

import numpy as np

from api.schemas import CreateJobRequest, CreatePlayerSessionRequest, HardsubOcrRequest
from core.domain.models import AsrSegment, SubtitleSegment
import core.infra.subtitle.hardsub_ocr as hardsub_mod
from core.infra.subtitle.hardsub_ocr import (
    HardsubCropConfig,
    HardsubOcrEngine,
    build_multilang_smi_text,
    is_valid_english_caption,
    is_valid_japanese_caption,
    normalize_english_caption,
    normalize_japanese_caption,
    resolve_hardsub_layout,
)


def test_japanese_and_english_caption_normalization_and_validation() -> None:
    assert normalize_japanese_caption("とか、  いろいろ もう ") == "とか、いろいろもう"
    assert is_valid_japanese_caption("呼びやすい感じで呼びます。") is True
    assert is_valid_japanese_caption("ー！") is False
    assert is_valid_japanese_caption("ı") is False

    assert normalize_english_caption("0F C0URSE T0 0N") == "OF C0URSE TO ON"
    assert is_valid_english_caption("WELCOME TO HOGWARTS") is True
    assert is_valid_english_caption("IJ1PX") is False


def test_hardsub_engine_japanese_recognize_crop_and_multilang_smi() -> None:
    class _FakeJaOcr:
        def __call__(self, img, use_cls=False):
            # 좌/우 분할된 일본어 박스 + 저신뢰 노이즈
            return [
                ([[120, 10], [320, 10], [320, 40], [120, 40]], "とか、いろいろ", 0.99),
                ([[330, 10], [580, 10], [580, 40], [330, 40]], "もう見たし。", 0.97),
                ([[10, 10], [30, 10], [30, 40], [10, 40]], "ノイズ", 0.40),
            ], [0.01]

    eng = HardsubOcrEngine.__new__(HardsubOcrEngine)
    eng.lang = "ja"
    eng.ocr_primary = _FakeJaOcr()
    eng.ocr_en = eng.ocr_primary
    eng.ocr_multi = None

    dummy_crop = np.zeros((60, 800, 3), dtype=np.uint8)
    txt, score = eng.recognize_crop(dummy_crop, 800)
    assert txt == "とか、いろいろもう見たし。"
    assert score > 0.95

    smi = build_multilang_smi_text(
        [
            SubtitleSegment(
                index=1,
                start_sec=1.0,
                end_sec=3.0,
                source_text=txt,
                translated_text="뭐랄까, 여러모로 벌써 봤고.",
                source_lang="ja",
                target_lang="ko",
            )
        ],
        title="JaTest",
    )
    assert ".JPCC { Name:日本語; lang:ja-JP; SAMIType:CC; }" in smi
    assert "<P Class=KRCC>뭐랄까, 여러모로 벌써 봤고." in smi
    assert f"<P Class=JPCC>{txt}" in smi


def test_resolve_hardsub_layout_detects_dual_cjk_bottom_japanese(tmp_path: Path, monkeypatch) -> None:
    video = tmp_path / "dual_sub.mp4"
    video.write_bytes(b"mp4")

    class _FakeCap:
        def __init__(self, *_a):
            self._pos = 0

        def isOpened(self):
            return True

        def get(self, prop):
            # FPS=30, FRAME_COUNT=9000
            return 30.0 if prop == 5 else 9000.0

        def set(self, *_a):
            return True

        def read(self):
            return True, np.zeros((1080, 1920, 3), dtype=np.uint8)

        def release(self):
            return None

    class _FakeProbeOcr:
        def __call__(self, crop, use_cls=False):
            h = crop.shape[0]
            # y_base=0.78 이므로 crop 내 0.35 -> 전체 0.857 (상단 중국어), 0.72 -> 전체 0.938 (하단 일본어)
            return [
                ([[500, h * 0.30], [900, h * 0.30], [900, h * 0.45], [500, h * 0.45]], "各种各样的作品", 0.95),
                ([[480, h * 0.68], [940, h * 0.68], [940, h * 0.82], [480, h * 0.82]], "とか、いろいろもう", 0.99),
            ], None

    import cv2

    monkeypatch.setattr(cv2, "VideoCapture", _FakeCap)
    monkeypatch.setattr(hardsub_mod, "_create_rapidocr", lambda *_a, **_kw: _FakeProbeOcr())

    lang, x_band, y_band = resolve_hardsub_layout(
        video, requested_lang="auto", hardsub_band="auto"
    )
    assert lang == "ja"
    assert x_band == (0.0500, 0.9500)
    # 이중 자막 중 하단 일본어 줄만 정확히 분리 선택해야 함
    assert y_band[0] >= 0.915


def test_parallel_chunk_merge_and_deduplication(tmp_path: Path, monkeypatch) -> None:
    video = tmp_path / "long_video.mp4"
    video.write_bytes(b"mp4")

    class _FakeExecutor:
        def __init__(self, max_workers=8):
            self.max_workers = max_workers

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def submit(self, fn, task):
            idx = task["chunk_idx"]
            if idx == 0:
                res = {
                    "chunk_idx": 0,
                    "cues": [
                        {"start_sec": 10.0, "end_sec": 12.0, "text": "はじめまして"},
                        {"start_sec": 238.5, "end_sec": 240.0, "text": "よろしくお願いします"},
                    ],
                }
            else:
                res = {
                    "chunk_idx": 1,
                    "cues": [
                        # 청크 경계 중복 자막 병합 검증
                        {"start_sec": 240.0, "end_sec": 241.5, "text": "よろしくお願いします。"},
                    ],
                }
            return SimpleNamespace(result=lambda r=res: r, cancel=lambda: True)

    monkeypatch.setattr(hardsub_mod, "ProcessPoolExecutor", _FakeExecutor)
    monkeypatch.setattr(hardsub_mod, "as_completed", lambda futs: futs)

    eng = HardsubOcrEngine.__new__(HardsubOcrEngine)
    eng.lang = "ja"

    progress_msgs: list[str] = []
    segs = eng._extract_parallel_chunks(
        video_path=video,
        duration_sec=300.0,
        crop_cfg=HardsubCropConfig(96, 994, 1824, 1056),
        scan_fps=2.0,
        min_stroke=180,
        workers=8,
        chunk_sec=240.0,
        ffmpeg_bin="ffmpeg",
        progress_callback=lambda _p, m: progress_msgs.append(m),
        cancel_check=None,
    )
    assert len(segs) == 2
    assert segs[0] == AsrSegment(
        index=1, start_sec=10.0, end_sec=12.0, text="はじめまして", language="ja"
    )
    assert segs[1].start_sec == 238.5
    assert segs[1].end_sec == 241.5
    assert segs[1].text == "よろしくお願いします。"
    assert any("8-워커" in m for m in progress_msgs)


def test_request_schemas_accept_hardsub_band() -> None:
    job_req = CreateJobRequest(
        video_path="demo.mp4",
        prefer_hardsub_ocr=True,
        hardsub_band="bottom_line",
    )
    live_req = CreatePlayerSessionRequest(
        video_path="demo.mp4",
        prefer_hardsub_ocr=True,
        hardsub_band="upper_line",
    )
    ocr_req = HardsubOcrRequest(
        video_path="demo.mp4",
        source_lang="ja",
        hardsub_band="bottom_line",
    )
    assert job_req.hardsub_band == "bottom_line"
    assert live_req.hardsub_band == "upper_line"
    assert ocr_req.hardsub_band == "bottom_line"


# ══════════════════════════════════════════════════════════════════════════════
# [test_hardsub_worker.py]
# ══════════════════════════════════════════════════════════════════════════════

from io import BytesIO
import shutil
import subprocess

import numpy as np
import pytest

from core.infra.subtitle import hardsub_ocr as ocr


def test_parallel_rapidocr_recovers_short_captions_at_varied_frame_phases(tmp_path):
    cv2 = pytest.importorskip("cv2")
    pytest.importorskip("rapidocr_onnxruntime")
    if not shutil.which("ffmpeg") or not ocr.DEFAULT_EN_MODEL_CACHE.is_file():
        pytest.skip("requires FFmpeg and the locally installed English recognizer")

    fps, width, height = 24, 640, 192
    labels = ["WAIT HERE", "COME BACK", "LOOK UP", "HOLD ON", "STAY SAFE",
              "STEP BACK", "KEEP GOING", "TURN LEFT", "RIGHT NOW", "WELCOME HOME"]
    spans = []
    for i, label in enumerate(labels):
        start = (6 + i * 11) * fps + (i * 5) % 12
        duration = 2 * fps if i == 9 else 3 + i % 5
        spans.append((start, start + duration, label))
    path = tmp_path / "captions.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    if not writer.isOpened():
        pytest.skip("OpenCV MPEG-4 encoder unavailable")
    blank = np.zeros((height, width, 3), np.uint8)
    try:
        for frame in range(125 * fps):
            image = blank
            for first, stop, label in spans:
                if first <= frame < stop:
                    image = blank.copy()
                    size = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 1.1, 2)[0]
                    cv2.putText(image, label, ((width - size[0]) // 2, 157), cv2.FONT_HERSHEY_SIMPLEX,
                                1.1, (245, 245, 245), 2, cv2.LINE_AA)
                    break
            writer.write(image)
    finally:
        writer.release()
    engine = ocr.HardsubOcrEngine("en")
    options = dict(crop=ocr.HardsubCropConfig(30, 116, 610, 181), chunk_sec=60, parallel_workers=2)
    sparse = engine.extract_segments(path, scan_fps=2, **options)
    dense = engine.extract_segments(path, **options)
    assert len(sparse) < len(dense)
    assert [cue.text for cue in dense] == labels
    for cue, (first, stop, _) in zip(dense, spans):
        assert abs(cue.start_sec - first / fps) <= 1 / 12
        assert abs(cue.end_sec - stop / fps) <= 1 / 12



def test_dense_scan_preserves_short_cues_and_retries_uncertain_frames(monkeypatch):
    # Odd dimensions also exercise the raw-pipe frame stride.
    width, height, fps = 15, 9, 12
    frames = [np.full((height, width, 3), v, np.uint8) for v in (0, 1, 2, 0, 0, 3, 3, 3, 0)]
    class Decoder:
        def __init__(self, command, **kwargs):
            assert any("crop=15:9:0:0:exact=1" in arg for arg in command)
            self.stdout = BytesIO(b"".join(f.tobytes() for f in frames))
            self.returncode = 0
        def __enter__(self): return self
        def __exit__(self, *args): return None
        def wait(self): return self.returncode
        def poll(self): return self.returncode

    monkeypatch.setattr(subprocess, "Popen", Decoder)
    monkeypatch.setattr(ocr, "_get_worker_ocr", lambda lang: (None, None))
    monkeypatch.setattr(ocr, "compute_text_stroke_mask", lambda f: (f[:, :, 0] > 0, int(f[0, 0, 0] > 0)))
    calls = []
    def recognize(primary, multi, frame, w, lang):
        value = int(frame[0, 0, 0])
        calls.append(value)
        return ("", 0) if value == 2 else ("HELLO", .99)
    monkeypatch.setattr(ocr, "_recognize_crop_with_engine", recognize)
    task = dict(video_path="test", ffmpeg_bin="ffmpeg", crop_x=0, crop_y=0, crop_w=width, crop_h=height,
                t_start=10, t_dur=len(frames)/fps, scan_fps=fps, min_stroke=1, lang="en", chunk_idx=1)
    cues = ocr._process_hardsub_chunk_worker(task)["cues"]
    assert [(c["start_sec"], c["end_sec"], c["text"]) for c in cues] == [
        (10.083, 10.25, "HELLO"), (10.417, 10.667, "HELLO")]
    assert calls == [2, 1, 3]


def test_worker_rejects_incomplete_frame(monkeypatch):
    class Decoder:
        stdout = BytesIO(b"abc")
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return None
        def poll(self): return 1
    monkeypatch.setattr(subprocess, "Popen", Decoder)
    monkeypatch.setattr(ocr, "_get_worker_ocr", lambda lang: (None, None))
    with pytest.raises(RuntimeError, match="Incomplete"):
        ocr._process_hardsub_chunk_worker(dict(video_path="test", ffmpeg_bin="ffmpeg",
            crop_x=0, crop_y=0, crop_w=4, crop_h=2, t_start=0, t_dur=1,
            scan_fps=12, min_stroke=1, lang="en", chunk_idx=0))


# ══════════════════════════════════════════════════════════════════════════════
# [test_visual_context.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from config import load_settings
from core.domain.models import VisualContextSnapshot
from core.infra.subtitle.visual_context import (
    RapidOcrVisualContextExtractor,
    VlmVisualContextExtractor,
    extract_proper_terms_from_ocr_lines,
    sample_video_keyframes,
)
from core.service.visual_context_service import VisualContextService


def _create_synthetic_slide_video(video_path: Path, lines: list[str], *, frames: int = 12) -> Path:
    """슬라이드 문구가 크게 그려진 합성 MP4/AVI 영상을 생성합니다."""
    video_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 960, 540
    img = np.full((h, w, 3), 245, dtype=np.uint8)
    y = 140
    for text in lines:
        cv2.putText(img, text, (60, y), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (15, 15, 15), 3, cv2.LINE_AA)
        y += 105

    fourcc = cv2.VideoWriter_fourcc(*"MJPG")
    writer = cv2.VideoWriter(str(video_path), fourcc, 6.0, (w, h))
    assert writer.isOpened(), "OpenCV VideoWriter 초기화 실패"
    try:
        for _ in range(frames):
            writer.write(img)
    finally:
        writer.release()
    return video_path


def test_extract_proper_terms_filters_ui_noise() -> None:
    lines = [
        "File Edit View Help 00:14 / 12:30",
        "Using Context7 and Claude Code with MCP Server",
        "Powered by Qwen3-VL and FastAPI",
        "https://example.com/docs Subscribe",
    ]
    terms = extract_proper_terms_from_ocr_lines(lines, max_terms=10)
    joined_low = " ".join(t.lower() for t in terms)
    assert "context7" in joined_low
    assert "qwen3-vl" in joined_low
    assert "fastapi" in joined_low
    assert "mcp" in joined_low
    assert "subscribe" not in joined_low
    assert "file" not in [t.lower() for t in terms]


def test_rapidocr_visual_context_real_synthetic_slide_video(tmp_path: Path) -> None:
    video_path = _create_synthetic_slide_video(
        tmp_path / "slide_demo.avi",
        ["Context7 MCP Server", "FastAPI Pipeline"],
    )
    sampled = sample_video_keyframes(video_path, max_frames=3)
    assert len(sampled) >= 1

    extractor = RapidOcrVisualContextExtractor()
    assert extractor.is_available() is True

    snap = extractor.extract(video_path, max_frames=2, source_lang="en", target_lang="ko")
    assert snap.backend_id == "rapidocr"
    assert snap.frames_sampled >= 1
    combined = " ".join([*snap.terms, *snap.raw_lines]).lower()
    assert "context7" in combined or "fastapi" in combined


def test_vlm_visual_context_success_and_rapidocr_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video_path = _create_synthetic_slide_video(tmp_path / "vlm_demo.avi", ["Qwen3-VL Demo"])

    # 1) VLM 정상 응답 파싱
    vlm = VlmVisualContextExtractor(base_url="http://127.0.0.1:8081/v1", model="Qwen/Qwen3-VL-4B-Instruct")
    monkeypatch.setattr(
        vlm,
        "_call_vlm_chat",
        lambda *_a, **_kw: {
            "terms": ["Qwen3-VL", "SnapPlayer"],
            "glossary_hints": ["Qwen3-VL=큐웬3-VL", "SnapPlayer=스냅플레이어"],
            "scene_summary": "AI 모델 아키텍처 발표 슬라이드",
        },
    )
    snap = vlm.extract(video_path, max_frames=2)
    assert snap.backend_id == "vlm"
    assert "Qwen3-VL" in snap.terms
    assert "Qwen3-VL=큐웬3-VL" in snap.glossary_hints
    assert "발표 슬라이드" in snap.scene_summary

    # 2) VLM 통신 실패 시 RapidOCR 자동 폴백
    def _boom(*_a, **_kw):
        raise RuntimeError("VLM server offline")

    monkeypatch.setattr(vlm, "_call_vlm_chat", _boom)
    fallback_snap = vlm.extract(video_path, max_frames=2)
    assert fallback_snap.backend_id == "rapidocr"
    assert fallback_snap.frames_sampled >= 1


def test_live_session_inject_visual_context_merges_hotwords_and_glossary(tmp_path: Path) -> None:
    from core.domain.models import LivePlayerOptions
    from core.infra.asr.registry import AsrEngineRegistry
    from core.infra.ffmpeg_audio import FfmpegAudioExtractor
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.infra.translation.registry import TranslatorRegistry
    from core.service.live_player_service import LivePlayerSession

    settings = load_settings()
    opts = LivePlayerOptions(
        video_path=tmp_path / "missing_video.mp4",
        source_lang="en",
        target_lang="ko",
        glossary="ExistingTerm=기존용어",
        asr_hotwords="BaseWord",
    )
    sess = LivePlayerSession(
        session_id="vis_test_01",
        options=opts,
        settings=settings,
        asr_registry=AsrEngineRegistry(models_cache_dir=tmp_path / "m"),
        translator_registry=TranslatorRegistry(settings),
        audio_extractor=FfmpegAudioExtractor(),
        cache_repo=SqliteTranslationCache(tmp_path / "cache.db"),
    )
    snap = VisualContextSnapshot(
        terms=("Context7", "FastAPI"),
        glossary_hints=("Context7=컨텍스트7",),
        scene_summary="MCP 개발 강의 화면",
        frames_sampled=4,
        backend_id="rapidocr",
    )
    sess.inject_visual_context(snap)

    hotwords = sess._effective_asr_hotwords()
    glossary = sess._effective_glossary()
    assert "Context7" in hotwords
    assert "FastAPI" in hotwords
    assert "BaseWord" in hotwords
    assert "Context7=컨텍스트7" in glossary
    assert "ExistingTerm=기존용어" in glossary
    state = sess.get_auto_glossary_state()
    assert state["visual_context_terms"] == ["Context7", "FastAPI"]
    assert state["visual_context_summary"] == "MCP 개발 강의 화면"


def test_visual_context_api_endpoint_and_service_cache(tmp_path: Path) -> None:
    import server as srv

    video_path = _create_synthetic_slide_video(
        tmp_path / "api_slide.avi",
        ["Context7", "SnapPlayer"],
    )
    svc = VisualContextService(default_backend="rapidocr", max_frames=2)
    snap1 = svc.extract_for_media(video_path)
    snap2 = svc.extract_for_media(video_path)
    assert snap1 is snap2  # 캐시 히트 동일 객체 반환

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/media/visual-context",
        json={"video_path": str(video_path), "backend": "rapidocr", "max_frames": 2},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["backend_id"] == "rapidocr"
    assert body["frames_sampled"] >= 1
    assert any(b["id"] == "rapidocr" and b["available"] for b in body["backends"])


# ══════════════════════════════════════════════════════════════════════════════
# [test_writers.py]
# ══════════════════════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════════════════════
# [test_player_export_artifacts.py]
# ══════════════════════════════════════════════════════════════════════════════

import os
import time

from fastapi.testclient import TestClient

import server
from core.infra.subtitle import export_artifacts


def test_subtitle_download_does_not_depend_on_live_session_and_expires(tmp_path, monkeypatch):
    monkeypatch.setattr(server.settings, "temp_dir", tmp_path)
    monkeypatch.setattr(server.player_manager, "get_session", lambda _sid: None)
    src = tmp_path / "subtitles.srt"
    src.write_bytes(b"first copy")
    first_id = "111111111111"
    snapshot = export_artifacts.store_player_artifacts(
        tmp_path, "export_artifacts", "session-one", first_id, {"srt": src},
    )["srt"]
    src.write_bytes(b"second copy")
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    url = f"/api/player/sessions/session-one/download/srt?artifact_id={first_id}"
    assert client.head(url).status_code == 200
    assert client.get(url).content == b"first copy"
    assert client.head(url.replace("session-one", "session-two")).status_code == 410

    directory = snapshot.parents[2]
    old = time.time() - 8 * 24 * 60 * 60
    os.utime(directory, (old, old))
    assert client.head(url).status_code == 410
    export_artifacts.prune_player_artifacts(tmp_path)
    assert not directory.exists()
    assert src.read_bytes() == b"second copy"


def test_mux_snapshot_copies_if_hardlinks_are_unavailable_and_bounds_retention(tmp_path, monkeypatch):
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"video bytes")

    def unavailable(_source, _target):
        raise OSError("hardlink unavailable on this volume")

    monkeypatch.setattr(export_artifacts.os, "link", unavailable)
    monkeypatch.setattr(export_artifacts, "_MAX_SNAPSHOTS_PER_BUCKET", 1)
    first = export_artifacts.store_player_artifacts(tmp_path, "mux_artifacts", "sid", "222222222222", {"video": src},
                                                   prefer_hardlink=True)["video"]
    latest = export_artifacts.store_player_artifacts(tmp_path, "mux_artifacts", "sid", "333333333333", {"video": src},
                                                    prefer_hardlink=True)["video"]
    assert not first.exists()
    assert latest.read_bytes() == b"video bytes"
    assert src.read_bytes() == b"video bytes"
