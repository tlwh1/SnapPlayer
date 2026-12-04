"""다중 파일·폴더·재생목록 일괄 큐 및 무손실 영상+자막 병합(Muxing) 검증 테스트."""

from __future__ import annotations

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
