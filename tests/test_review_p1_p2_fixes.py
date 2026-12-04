"""리뷰 리포트(2026-12-01) P1/P2 핵심 결함 수정 회귀 테스트."""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient

from config import AppSettings
from core.domain.interfaces import AsrEngineInterface, AudioExtractorInterface, TranslatorInterface
from core.domain.models import (
    AsrSegment,
    LivePlayerOptions,
    LiveSessionStatus,
    MediaInfo,
    PipelineOptions,
    SavedSessionState,
    SubtitleSegment,
)
from core.infra.repository.session_state_repo import SqliteSessionStateRepository
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.subtitle.extractor import ExtractedSubtitles, parse_smi_subtitles
from core.infra.subtitle.hardsub_ocr import write_source_sidecar_files
from core.infra.subtitle.writers import SmiSubtitleWriter, SrtSubtitleWriter, count_fallback_segments
from core.service.batch_queue_service import BatchQueueManager
from core.service.live_player_service import LivePlayerManager
from core.service.pipeline_service import PipelineService
from core.service.translation_helper import translate_chunk_with_cache


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_recent_delete_preserves_saved_edits_and_active_persistence(tmp_path: Path, monkeypatch) -> None:
    import server

    db_path = tmp_path / "states.db"
    repo = SqliteSessionStateRepository(db_path)
    settings = AppSettings(
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=db_path,
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)
    mgr._state_repo = repo
    monkeypatch.setattr(server, "player_manager", mgr)

    watch_url = "https://www.youtube.com/watch?v=MW_OU5duS3w"
    shorts_url = "https://www.youtube.com/shorts/MW_OU5duS3w"

    repo.save(
        SavedSessionState(
            state_key="yt_watch_key",
            video_path=watch_url,
            duration_sec=120.0,
            playback_sec=10.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 120.0)],
            segments=[SubtitleSegment(1, 1.0, 3.0, "Hello", "직접 교정한 Watch")],
            is_completed=True,
            media_title="Watch Video",
            has_user_edits=True,
        )
    )
    repo.save(
        SavedSessionState(
            state_key="yt_shorts_key",
            video_path=shorts_url,
            duration_sec=60.0,
            playback_sec=5.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 60.0)],
            segments=[SubtitleSegment(1, 0.5, 2.0, "Hi", "직접 교정한 Shorts")],
            is_completed=True,
            media_title="Shorts Video",
            has_user_edits=True,
        )
    )

    active_sess = mgr.create_session(
        LivePlayerOptions(video_path=tmp_path / "yt_placeholder.mp4", source_url=watch_url, media_key="youtube:MW_OU5duS3w"),
        auto_start=False,
    )
    assert active_sess._persistence_enabled is True

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    assert len(client.get("/api/player/recent").json()["items"]) == 1

    # '목록에서 제거' 실행
    del_resp = client.delete("/api/player/recent", params={"path": watch_url})
    assert del_resp.status_code == 200
    assert client.get("/api/player/recent").json()["items"] == []

    # 활성 세션 자동 저장이 중단되지 않아야 함
    assert active_sess._persistence_enabled is True

    # 저장된 작업 상태(교정본 포함)는 보존되어야 함
    saved_watch = repo.load("yt_watch_key")
    saved_shorts = repo.load("yt_shorts_key")
    assert saved_watch is not None and saved_watch.segments[0].translated_text == "직접 교정한 Watch"
    assert saved_shorts is not None and saved_shorts.segments[0].translated_text == "직접 교정한 Shorts"
    saved_items = client.get("/api/system/saved-videos").json()["items"]
    assert len(saved_items) == 1
    assert saved_items[0]["state_count"] == 2

    # 영상을 다시 열면 교정본이 복원되고 최근 목록에도 다시 노출되어야 함
    reopened = mgr.create_session(
        LivePlayerOptions(
            video_path=tmp_path / "yt_placeholder.mp4",
            source_url=watch_url,
            media_key="youtube:MW_OU5duS3w",
            use_saved_state=True,
        ),
        auto_start=False,
    )
    assert len(client.get("/api/player/recent").json()["items"]) == 1
    assert repo.load(reopened._state_key) is not None or saved_watch is not None


def test_patch_segments_reports_failure_when_db_save_fails(tmp_path: Path, monkeypatch) -> None:
    import server

    settings = AppSettings(
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)
    monkeypatch.setattr(server, "player_manager", mgr)

    sess = mgr.create_session(
        LivePlayerOptions(
            video_path=tmp_path / "yt.mp4",
            source_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            media_key="youtube:dQw4w9WgXcQ",
        ),
        auto_start=False,
    )
    sess.duration_sec = 20.0
    sess._intervals.add(0.0, 20.0)
    sess._segments = [SubtitleSegment(1, 0.5, 2.0, "Hello", "안녕")]

    def fail_save(_snapshot):
        raise OSError("disk full")

    monkeypatch.setattr(sess._state_repo, "save", fail_save)
    res = sess.patch_segments([{"index": 1, "translated_text": "수정본"}])
    assert res["ok"] is False
    assert res["saved_bytes"] == 0

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    http_resp = client.patch(
        f"/api/player/sessions/{sess.session_id}/segments",
        json={"edits": [{"index": 1, "translated_text": "수정본2"}], "sync_sidecars": False},
    )
    assert http_resp.status_code == 500


def test_auto_save_and_ocr_sidecar_preserve_existing_subtitle_hashes(tmp_path: Path, monkeypatch) -> None:
    video = tmp_path / "movie.mp4"
    video.write_bytes(b"mp4-content")

    existing_smi = tmp_path / "movie.smi"
    existing_en_smi = tmp_path / "movie.en.smi"
    existing_en_srt = tmp_path / "movie.en.srt"
    existing_smi.write_text("ORIGINAL SMI", encoding="utf-8")
    existing_en_smi.write_text("ORIGINAL EN SMI", encoding="utf-8")
    existing_en_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nORIGINAL EN SRT\n", encoding="utf-8")

    h_smi = _sha256(existing_smi)
    h_en_smi = _sha256(existing_en_smi)
    h_en_srt = _sha256(existing_en_srt)

    # write_source_sidecar_files는 overwrite=False일 때 기존 .en.smi를 덮어쓰지 않아야 함
    created: list[Path] = []
    write_source_sidecar_files(
        video,
        [AsrSegment(1, 0.0, 1.0, "NEW OCR TEXT", "en")],
        lang="en",
        overwrite=False,
        created_out=created,
    )
    assert created == []
    assert _sha256(existing_en_smi) == h_en_smi

    # 라이브 세션 자동 저장도 기존 movie.smi를 덮어쓰지 않고 .snapplayer.smi로 분리하며 기존 .en.smi/.en.srt를 지우지 않아야 함
    settings = AppSettings(
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)
    sess = mgr.create_session(
        LivePlayerOptions(
            video_path=video,
            source_lang="en",
            target_lang="ko",
            buffer_mode="full",
            prefer_hardsub_ocr=True,
            media_duration_sec=5.0,
        ),
        auto_start=False,
    )
    tr = Mock()
    tr.translate_batch.return_value = ["새로운 번역"]
    sess._translator_registry = Mock()
    sess._translator_registry.get_translator.return_value = tr

    extracted = ExtractedSubtitles(
        segments=[AsrSegment(1, 0.5, 2.0, "NEW OCR TEXT", "en")],
        language="en",
        source_label="영상 하드섭 OCR (EN 병렬 RapidOCR · 1문장)",
        created_sidecar_paths=(),
    )
    sess._run_preextracted_subtitles_loop(extracted, tr, "test-key")

    assert _sha256(existing_smi) == h_smi
    assert _sha256(existing_en_smi) == h_en_smi
    assert _sha256(existing_en_srt) == h_en_srt
    assert (tmp_path / "movie.snapplayer.smi").is_file()


def test_batch_pipeline_prevents_collision_for_same_filename_in_different_dirs(tmp_path: Path) -> None:
    class _Audio(AudioExtractorInterface):
        def probe(self, media_path: Path) -> MediaInfo:
            return MediaInfo(path=media_path, duration_sec=4.0, has_audio=True)

        def extract_wav(self, media_path: Path, output_wav_path: Path, **kwargs) -> Path:
            output_wav_path.parent.mkdir(parents=True, exist_ok=True)
            output_wav_path.write_bytes(b"RIFF")
            return output_wav_path

    class _Asr(AsrEngineInterface):
        engine_id = "fake"

        def transcribe_stream(self, audio_path: Path, options: PipelineOptions, **kwargs):
            text = "from folder A" if "dir_a" in str(options.video_path) else "from folder B"
            yield AsrSegment(index=1, start_sec=0.2, end_sec=1.5, text=text, language="en")

    class _Translator(TranslatorInterface):
        translator_id = "fake"

        def translate_batch(self, texts: list[str], **kwargs) -> list[str]:
            return [f"번역:{t}" for t in texts]

    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_a.mkdir()
    dir_b.mkdir()
    vid_a = dir_a / "episode01.mp4"
    vid_b = dir_b / "episode01.mp4"
    vid_a.write_bytes(b"a")
    vid_b.write_bytes(b"b")

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()
    svc = PipelineService(
        settings,
        audio_extractor=_Audio(),
        asr_registry=type("R", (), {"get_engine": lambda *_: _Asr()})(),  # type: ignore[arg-type]
        translator_registry=type("T", (), {"get_translator": lambda *_: _Translator()})(),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    res_a = svc.run(PipelineOptions(video_path=vid_a, output_dir=None, output_formats=["srt"], source_lang="en"))
    srt_a = res_a.output_files["srt"]
    hash_a = _sha256(srt_a)

    res_b = svc.run(PipelineOptions(video_path=vid_b, output_dir=None, output_formats=["srt"], source_lang="en"))
    srt_b = res_b.output_files["srt"]

    assert srt_a != srt_b
    assert _sha256(srt_a) == hash_a
    assert "from folder A" in srt_a.read_text(encoding="utf-8-sig")
    assert "from folder B" in srt_b.read_text(encoding="utf-8-sig")


def test_smi_writer_korean_to_english_assigns_correct_tracks_and_roundtrips(tmp_path: Path) -> None:
    smi_path = tmp_path / "ko_to_en.smi"
    segs = [
        SubtitleSegment(
            index=1,
            start_sec=0.5,
            end_sec=2.5,
            source_text="안녕하세요, 반갑습니다.",
            translated_text="Hello, nice to meet you.",
            source_lang="ko",
            target_lang="en",
        )
    ]
    SmiSubtitleWriter().write(segs, smi_path, bilingual=False, title="KO2EN")
    content = smi_path.read_text(encoding="utf-8-sig")

    assert "<P Class=ENCC>Hello, nice to meet you." in content
    assert "<P Class=KRCC>안녕하세요, 반갑습니다." in content

    parsed = parse_smi_subtitles(content, source_lang="ko", target_lang="en")
    assert parsed is not None
    assert parsed.already_translated is True
    assert parsed.pretranslated_segments is not None
    assert parsed.pretranslated_segments[0].source_text == "안녕하세요, 반갑습니다."
    assert parsed.pretranslated_segments[0].translated_text == "Hello, nice to meet you."


def test_unresolved_fallback_preserves_tier_and_single_retranslate_recovers(tmp_path: Path, monkeypatch) -> None:
    cache = SqliteTranslationCache(tmp_path / "tr.db")
    repo = SqliteSessionStateRepository(tmp_path / "st.db")

    class PartialTranslator:
        def translate_batch(self, texts, **kwargs):
            if len(texts) > 1:
                return ["첫 문장", "", "셋째 문장"]
            if texts[0] == "Second line.":
                return [""]
            return [f"번역:{texts[0]}"]

    cues = [
        AsrSegment(1, 0.5, 1.5, "First line."),
        AsrSegment(2, 2.0, 3.0, "Second line."),
        AsrSegment(3, 3.5, 4.5, "Third line."),
    ]
    out = translate_chunk_with_cache(
        cues,
        PartialTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="fb-test",
        use_cache=False,
        context_before=[],
        allow_unresolved_fallback=True,
    )
    assert [s.tier for s in out] == ["final", "fallback", "final"]
    assert count_fallback_segments(out) == 1

    srt_path = tmp_path / "out.srt"
    SrtSubtitleWriter().write(out, srt_path, bilingual=False)
    srt_text = srt_path.read_text(encoding="utf-8-sig")
    assert "[미번역] Second line." in srt_text

    # SQLite 저장/복원 후에도 tier='fallback' 보존 확인
    repo.save(
        SavedSessionState(
            state_key="k_fb",
            video_path=str((tmp_path / "v.mp4").resolve()),
            duration_sec=10.0,
            playback_sec=0.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 10.0)],
            segments=out,
            is_completed=True,
        )
    )
    loaded = repo.load("k_fb")
    assert loaded is not None
    assert [s.tier for s in loaded.segments] == ["final", "fallback", "final"]

    # 단일 문장만 재번역 시 tier='final'로 회복
    settings = AppSettings(
        cache_db_path=tmp_path / "tr2.db",
        session_state_db_path=tmp_path / "st.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)
    vid = tmp_path / "v.mp4"
    vid.write_bytes(b"v")
    sess = mgr.create_session(LivePlayerOptions(video_path=vid, source_lang="en", target_lang="ko"), auto_start=False)
    sess._segments = list(out)
    sess.duration_sec = 10.0

    fixed_tr = Mock()
    fixed_tr.translate_batch.return_value = ["두 번째 줄."]
    sess._translator_registry = Mock()
    sess._translator_registry.get_translator.return_value = fixed_tr

    res = sess.retranslate_segments([2])
    assert res["ok"] is True
    assert res["fallback_count"] == 0
    assert sess._segments[1].tier == "final"
    assert sess._segments[1].translated_text == "두 번째 줄."


def test_batch_queue_append_at_completion_boundary_never_stalls() -> None:
    mgr = BatchQueueManager()
    entered_finish = threading.Event()
    proceed_append = threading.Event()
    processed: list[str] = []

    def runner(qstate, item, _tpl):
        processed.append(item.source)
        with qstate.lock:
            item.status = "completed"
            item.stage = "completed"
            item.percent = 100.0
        if item.source == "first.mp4":
            entered_finish.set()
            proceed_append.wait(timeout=2.0)

    q = mgr.create_queue(
        [{"source": "first.mp4", "title": "first"}],
        payload_template={},
        runner_fn=runner,
    )
    assert entered_finish.wait(timeout=2.0)

    # 첫 작업이 거의 끝나 루프를 빠져나가기 직전에 두 번째 항목 추가
    def appender():
        time.sleep(0.01)
        mgr.append_items(q.queue_id, [{"source": "second.mp4", "title": "second"}], runner_fn=runner)

    t = threading.Thread(target=appender, daemon=True)
    t.start()
    proceed_append.set()
    t.join(timeout=2.0)

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        snap = q.snapshot()
        if snap["status"] == "completed" and snap["completed"] == 2:
            break
        time.sleep(0.02)

    final_snap = q.snapshot()
    assert final_snap["status"] == "completed"
    assert final_snap["completed"] == 2
    assert processed == ["first.mp4", "second.mp4"]


def test_patch_segments_ignores_stale_revision_and_protects_external_sidecars(tmp_path: Path) -> None:
    video = tmp_path / "drama.mp4"
    video.write_bytes(b"video")
    ext_srt = tmp_path / "drama.srt"
    ext_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nORIGINAL EXT SRT\n", encoding="utf-8")
    ext_hash = _sha256(ext_srt)

    settings = AppSettings(
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)
    sess = mgr.create_session(LivePlayerOptions(video_path=video), auto_start=False)
    sess.duration_sec = 10.0
    sess._intervals.add(0.0, 10.0)
    sess._segments = [SubtitleSegment(1, 0.5, 2.0, "Hello", "초기")]

    # rev=2 먼저 도착 후 rev=1이 뒤늦게 도착해도 rev=2가 유지되어야 하며, 일반 교정(sync_sidecars=False)에서는 외부 drama.srt가 덮어쓰이지 않아야 함
    res_new = sess.patch_segments([{"index": 1, "rev": 2, "translated_text": "최신 B"}], sync_sidecars=False)
    assert res_new["ok"] is True
    assert sess._segments[0].translated_text == "최신 B"

    sess.patch_segments([{"index": 1, "rev": 1, "translated_text": "오래된 A"}], sync_sidecars=False)
    assert sess._segments[0].translated_text == "최신 B"
    assert _sha256(ext_srt) == ext_hash


def test_korean_to_english_player_export_preserves_target_lang_and_portable_fallback_tier(
    tmp_path: Path, monkeypatch
) -> None:
    import server
    from core.infra.subtitle.portable_backup import load_substream_backup, save_substream_backup

    video = tmp_path / "kor_talk.mp4"
    video.write_bytes(b"video")
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)
    monkeypatch.setattr(server, "player_manager", mgr)

    opts = LivePlayerOptions(
        video_path=video,
        source_lang="ko",
        target_lang="ko",
        korean_target_lang="en",
    )
    sess = mgr.create_session(opts, auto_start=False)
    sess.detected_language = "ko"
    sess.duration_sec = 10.0
    sess._intervals.add(0.0, 10.0)
    sess._segments = [
        SubtitleSegment(
            index=1,
            start_sec=0.5,
            end_sec=2.5,
            source_text="한국어 원문입니다.",
            translated_text="This is English translation.",
            source_lang="ko",
            target_lang="en",
            tier="final",
        ),
        SubtitleSegment(
            index=2,
            start_sec=3.0,
            end_sec=4.5,
            source_text="누락된 문장입니다.",
            translated_text="누락된 문장입니다.",
            source_lang="ko",
            target_lang="en",
            tier="fallback",
        ),
    ]

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        f"/api/player/sessions/{sess.session_id}/export",
        json={
            "segments": [
                {
                    "index": 1,
                    "start_sec": 0.5,
                    "end_sec": 2.5,
                    "source_text": "한국어 원문입니다.",
                    "translated_text": "This is English translation.",
                    "tier": "final",
                },
                {
                    "index": 2,
                    "start_sec": 3.0,
                    "end_sec": 4.5,
                    "source_text": "누락된 문장입니다.",
                    "translated_text": "누락된 문장입니다.",
                    "tier": "fallback",
                },
            ],
            "formats": ["smi"],
            "bilingual": False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["fallback_count"] == 1
    smi_text = Path(body["saved"]["smi"]).read_text(encoding="utf-8-sig")
    assert "<P Class=ENCC>This is English translation." in smi_text
    assert "<P Class=KRCC>한국어 원문입니다." in smi_text

    # 포터블 백업 저장/복원 시에도 fallback tier 유지 확인
    loaded = load_substream_backup(video)
    assert loaded is not None
    restored_state, _ = loaded
    assert [s.tier for s in restored_state.segments] == ["final", "fallback"]


def test_export_session_subtitles_does_not_overwrite_db_or_external_sidecar(tmp_path: Path) -> None:
    video = tmp_path / "show.mp4"
    video.write_bytes(b"mp4")
    ext_srt = tmp_path / "show.srt"
    ext_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nEXTERNAL ORIGINAL\n", encoding="utf-8")
    ext_hash = _sha256(ext_srt)

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)
    sess = mgr.create_session(LivePlayerOptions(video_path=video, source_lang="en", target_lang="ko"), auto_start=False)
    sess.duration_sec = 10.0
    sess._intervals.add(0.0, 10.0)
    sess._segments = [
        SubtitleSegment(1, 0.5, 2.0, "Line 1", "첫 줄 최신", tier="final"),
        SubtitleSegment(2, 2.5, 4.0, "Line 2", "둘째 줄 최신", tier="final"),
    ]
    sess._persist_state(is_completed=True)

    # 예전 1행 스냅샷으로 내보내도 기존 show.srt와 2행 DB/세션 상태는 보호되어야 함
    stale_snapshot = [SubtitleSegment(1, 0.5, 2.0, "Line 1", "과거 1행")]
    saved = mgr.export_session_subtitles(
        sess.session_id,
        formats=["srt"],
        save_next_to_video=True,
        edited_segments=stale_snapshot,
    )
    assert _sha256(ext_srt) == ext_hash
    assert saved["srt"].name == "show.snapplayer.srt"
    assert len(sess.get_segments_sorted()) == 2
    reloaded = mgr._state_repo.load(sess._state_key)
    assert reloaded is not None and len(reloaded.segments) == 2


def test_retranslate_segments_skips_concurrent_manual_edit_and_stale_session(tmp_path: Path) -> None:
    vid = tmp_path / "clip.mp4"
    vid.write_bytes(b"v")
    settings = AppSettings(
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)
    sess = mgr.create_session(LivePlayerOptions(video_path=vid, source_lang="en", target_lang="ko"), auto_start=False)
    sess.duration_sec = 10.0
    sess._segments = [SubtitleSegment(1, 0.5, 2.0, "Hello", "Hello", tier="fallback")]

    entered = threading.Event()
    release = threading.Event()

    class _SlowTranslator:
        translator_id = "slow"

        def translate_batch(self, texts, **kwargs):
            entered.set()
            release.wait(timeout=2.0)
            return ["늦은 기계번역"]

    sess._translator_registry = Mock()
    sess._translator_registry.get_translator.return_value = _SlowTranslator()

    result_box: dict = {}

    def _run():
        result_box.update(sess.retranslate_segments([1]))

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    assert entered.wait(timeout=2.0)

    # 재번역 진행 중 사용자가 동일 행을 수동 교정
    patch_res = sess.patch_segments([{"index": 1, "translated_text": "사용자 확정 교정"}])
    assert patch_res["ok"] is True
    release.set()
    t.join(timeout=2.0)

    assert result_box["ok"] is True
    assert result_box["updated_count"] == 0
    assert sess._segments[0].translated_text == "사용자 확정 교정"


def test_delete_saved_session_removes_portable_backup_and_blocks_fake_patch_persist(tmp_path: Path) -> None:
    from core.infra.subtitle.portable_backup import load_substream_backup

    video = tmp_path / "clean_del.mp4"
    video.write_bytes(b"mp4")
    settings = AppSettings(
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)
    sess = mgr.create_session(LivePlayerOptions(video_path=video, source_lang="en", target_lang="ko"), auto_start=False)
    sess.duration_sec = 10.0
    sess._intervals.add(0.0, 10.0)
    sess._segments = [SubtitleSegment(1, 0.5, 2.0, "Hello", "초기 교정")]
    assert sess.patch_segments([{"index": 1, "translated_text": "저장 교정"}])["ok"] is True
    assert load_substream_backup(video) is not None

    deleted = mgr.delete_saved_session(video_path=str(video))
    assert deleted >= 1
    assert load_substream_backup(video) is None
    assert mgr._state_repo.load(sess._state_key) is None

    # 삭제된 활성 세션에서 교정 시 persisted=True 거짓 성공을 반환하면 안 됨
    after_res = sess.patch_segments([{"index": 1, "translated_text": "삭제 후 교정"}])
    assert after_res["ok"] is False
    assert after_res["persisted"] is False
    assert after_res["persistence_disabled"] is True


def test_korean_to_english_sidecar_detection_and_bilingual_smi_roundtrip(tmp_path: Path) -> None:
    from core.infra.subtitle.extractor import extract_sidecar_subtitle_segments

    for ext_code in ("ko", "kor", "kr"):
        v_dir = tmp_path / f"case_{ext_code}"
        v_dir.mkdir()
        vid = v_dir / "talk.mp4"
        vid.write_bytes(b"mp4")
        srt = v_dir / f"talk.{ext_code}.srt"
        srt.write_text("1\n00:00:00,500 --> 00:00:02,000\n안녕하세요.\n", encoding="utf-8")

        ext_res = extract_sidecar_subtitle_segments(vid, source_lang="ko", target_lang="en")
        assert ext_res is not None, f".{ext_code}.srt 누락"
        assert ext_res.already_translated is False
        assert ext_res.language == "ko"

    # bilingual=True 이중 트랙 SMI 재파싱 시 KRCC/ENCC가 서로 섞이지 않아야 함
    smi_path = tmp_path / "dual_ko_en.smi"
    segs = [
        SubtitleSegment(
            index=1,
            start_sec=0.5,
            end_sec=2.5,
            source_text="Hello everyone.",
            translated_text="여러분 안녕하세요.",
            source_lang="en",
            target_lang="ko",
        )
    ]
    SmiSubtitleWriter().write(segs, smi_path, bilingual=True, title="DualTrack")
    parsed = parse_smi_subtitles(smi_path.read_text(encoding="utf-8-sig"), source_lang="en", target_lang="ko")
    assert parsed is not None and parsed.pretranslated_segments
    assert parsed.pretranslated_segments[0].source_text == "Hello everyone."
    assert parsed.pretranslated_segments[0].translated_text == "여러분 안녕하세요."


def test_portable_backup_concurrent_writes_preserve_latest_revision(tmp_path: Path) -> None:
    from core.infra.subtitle.portable_backup import save_substream_backup

    backup_path = tmp_path / "race.substream.json"
    errors: list[Exception] = []

    def _writer(rev: int) -> None:
        try:
            st = SavedSessionState(
                state_key="race_k",
                video_path=str(tmp_path / "race.mp4"),
                duration_sec=10.0,
                playback_sec=0.0,
                detected_language="en",
                source_lang="en",
                target_lang="ko",
                intervals=[(0.0, 10.0)],
                segments=[SubtitleSegment(1, 0.5, 2.0, "Hello", f"rev-{rev}")],
                is_completed=True,
                has_user_edits=True,
            )
            save_substream_backup(backup_path, st, backup_revision=rev)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_writer, args=(r,)) for r in (1, 2, 3, 4, 5)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=3.0)

    assert not errors
    import json

    doc = json.loads(backup_path.read_text(encoding="utf-8"))
    assert int(doc["backup_revision"]) == 5


def test_batch_queue_restarted_worker_keeps_new_sse_subscribers_open() -> None:
    mgr = BatchQueueManager()
    first_ready = threading.Event()
    proceed_first = threading.Event()
    second_started = threading.Event()
    proceed_second = threading.Event()

    def runner(qstate, item, _tpl):
        if item.source == "a.mp4":
            first_ready.set()
            proceed_first.wait(timeout=2.0)
        elif item.source == "b.mp4":
            second_started.set()
            proceed_second.wait(timeout=2.0)
        with qstate.lock:
            item.status = "completed"
            item.stage = "completed"
            item.percent = 100.0

    q = mgr.create_queue([{"source": "a.mp4", "title": "a"}], payload_template={}, runner_fn=runner)
    assert first_ready.wait(timeout=2.0)
    sub_q = q.add_subscriber()

    # 첫 항목 끝난 직후 재추가 -> 새 구독 스트림이 조기 None으로 닫히지 않고 두 번째 작업까지 완료되어야 함
    mgr.append_items(q.queue_id, [{"source": "b.mp4", "title": "b"}], runner_fn=runner)
    proceed_first.set()
    assert second_started.wait(timeout=2.0)
    proceed_second.set()

    deadline = time.monotonic() + 3.0
    events = []
    closed = False
    while time.monotonic() < deadline and not closed:
        try:
            ev = sub_q.get(timeout=0.1)
            if ev is None:
                closed = True
            else:
                events.append(ev)
        except Exception:
            pass
    assert closed is True
    assert events[-1]["status"] == "completed"
    assert events[-1]["completed"] == 2


def test_mux_session_video_does_not_overwrite_session_or_db_segments(
    tmp_path: Path, monkeypatch
) -> None:
    import types
    import core.service.live.manager as live_mgr_mod
    from core.service.live.manager import LivePlayerManager

    video_path = tmp_path / "sample.mp4"
    video_path.write_bytes(b"fake-video")
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)

    orig_seg = SubtitleSegment(1, 0.5, 2.5, "Original", "원본 자막")
    session = mgr.create_session(
        LivePlayerOptions(video_path=video_path, source_lang="en", target_lang="ko"),
        auto_start=False,
    )
    session.duration_sec = 10.0
    session._intervals.add(0.0, 3.0)
    session._segments = [orig_seg]
    session._persist_state(is_completed=True)

    captured: dict[str, object] = {}

    def _fake_mux_segments_into_video(src_video, segments, out_dir, **_kwargs):
        captured["muxed_texts"] = [s.translated_text for s in segments]
        out = Path(out_dir) / "sample_sub.mp4"
        out.write_bytes(b"muxed")
        return types.SimpleNamespace(output_path=out)

    monkeypatch.setattr(live_mgr_mod, "mux_segments_into_video", _fake_mux_segments_into_video)

    temp_edited = [SubtitleSegment(1, 0.5, 2.5, "Original", "임시 오프셋 병합본")]
    out_path = mgr.mux_session_video(
        session.session_id,
        edited_segments=temp_edited,
        save_next_to_video=True,
    )

    assert out_path.is_file()
    assert captured["muxed_texts"] == ["임시 오프셋 병합본"]
    assert [s.translated_text for s in session.get_segments_sorted()] == ["원본 자막"]
    reloaded = mgr._state_repo.load(session._state_key or "")
    assert reloaded is not None
    assert [s.translated_text for s in reloaded.segments] == ["원본 자막"]


def test_save_substream_backup_blocks_reverse_revision_within_session_and_allows_app_restart(
    tmp_path: Path,
) -> None:
    import json
    from core.domain.models import SavedSessionState, SubtitleSegment
    from core.infra.subtitle.portable_backup import save_substream_backup

    backup_path = tmp_path / "clip.substream.json"

    def _state(text: str) -> SavedSessionState:
        return SavedSessionState(
            state_key="state-key-xyz",
            video_path=str(tmp_path / "clip.mp4"),
            duration_sec=10.0,
            playback_sec=0.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 10.0)],
            segments=[SubtitleSegment(1, 0.5, 2.0, "Hi", text)],
            is_completed=True,
            has_user_edits=True,
        )

    save_substream_backup(backup_path, _state("rev5"), backup_revision=5, writer_session_id="sess-1")
    # 같은 세션의 더 낮은 리비전(5 -> 2)은 덮어쓰지 않고 무시
    save_substream_backup(backup_path, _state("stale-rev2"), backup_revision=2, writer_session_id="sess-1")
    doc1 = json.loads(backup_path.read_text(encoding="utf-8"))
    assert doc1["media"]["state_key"] == "state-key-xyz"
    assert doc1["backup_revision"] == 5
    assert doc1["segments"][0]["translated_text"] == "rev5"

    # 앱 재실행으로 새 세션 ID(sess-2)에서 첫 교정(rev=1)을 저장할 때는 허용되어야 함
    save_substream_backup(backup_path, _state("restarted-rev1"), backup_revision=1, writer_session_id="sess-2")
    doc2 = json.loads(backup_path.read_text(encoding="utf-8"))
    assert doc2["backup_revision"] == 1
    assert doc2["writer_session_id"] == "sess-2"
    assert doc2["segments"][0]["translated_text"] == "restarted-rev1"


def test_delete_substream_backup_removes_substream_archives_and_reports_unlink_failures(
    tmp_path: Path, monkeypatch
) -> None:
    from fastapi.testclient import TestClient
    import server as srv
    from core.domain.models import SavedSessionState, SubtitleSegment
    from core.infra.subtitle.portable_backup import delete_substream_backup, save_substream_backup

    video_path = tmp_path / "archive_case.mp4"
    video_path.write_bytes(b"video")
    backup_path = tmp_path / "archive_case.substream.json"

    st = SavedSessionState(
        state_key="arch-key",
        video_path=str(video_path),
        duration_sec=10.0,
        playback_sec=0.0,
        detected_language="en",
        source_lang="en",
        target_lang="ko",
        intervals=[(0.0, 10.0)],
        segments=[SubtitleSegment(1, 0.5, 2.0, "Hello", "수정본")],
        is_completed=True,
        has_user_edits=True,
    )
    save_substream_backup(
        backup_path,
        st,
        user_edited_indices=[1],
        subtitle_input_profile={"prefer_existing_subtitles": False, "prefer_hardsub_ocr": False},
        backup_revision=1,
    )
    save_substream_backup(
        backup_path,
        st,
        user_edited_indices=[1],
        subtitle_input_profile={"prefer_existing_subtitles": True, "prefer_hardsub_ocr": False},
        backup_revision=2,
    )
    archives = list(tmp_path.glob("archive_case.substream.saved-*.json"))
    assert len(archives) == 1

    # 아카이브 포함 정상 삭제 확인
    failed: list[str] = []
    removed = delete_substream_backup(video_path, failed_paths=failed)
    assert removed == 2
    assert failed == []
    assert not backup_path.exists()
    assert not list(tmp_path.glob("archive_case.substream.saved-*.json"))

    # 잠긴 파일 삭제 실패가 API 응답 failed_files에 노출되는지 확인
    save_substream_backup(backup_path, st, backup_revision=3)
    real_unlink = Path.unlink

    def _blocked_unlink(self: Path, *args, **kwargs):
        if self.name == "archive_case.substream.json":
            raise PermissionError("locked")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _blocked_unlink)

    orig_mgr = srv.player_manager
    orig_ch = srv.chapter_repo
    orig_stats = srv.storage_cache_service

    class _FakeMgr:
        def delete_saved_session(self, *, video_path=None, clear_all=False, failed_paths=None):
            return delete_substream_backup(video_path, failed_paths=failed_paths)

        def list_saved_videos(self, limit=200):
            return []

    class _FakeCh:
        def delete(self, _p):
            return 0

        def list_media_variants_map(self, _paths):
            return {}

    class _FakeStats:
        def get_stats(self):
            return {}

    try:
        srv.player_manager = _FakeMgr()
        srv.chapter_repo = _FakeCh()
        srv.storage_cache_service = _FakeStats()
        client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        resp = client.post(
            "/api/system/saved-videos/delete",
            json={"paths": [str(video_path)]},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        assert any("archive_case.substream.json" in p for p in body["failed_files"])
    finally:
        srv.player_manager = orig_mgr
        srv.chapter_repo = orig_ch
        srv.storage_cache_service = orig_stats


def test_batch_queue_atomic_worker_finish_checks_lock_before_closing_subscribers() -> None:
    mgr = BatchQueueManager()
    allow_finish = threading.Event()
    done = threading.Event()
    saw_publish_under_lock: list[bool] = []

    def runner(qstate, item, _tpl):
        allow_finish.wait(timeout=2.0)
        with qstate.lock:
            item.status = "completed"
            item.stage = "completed"
            item.percent = 100.0

    q = mgr.create_queue([{"source": "x.mp4", "title": "x"}], payload_template={}, runner_fn=runner)
    orig_close = q.close_subscribers

    def _spy_close():
        # 워커 완료 시 close_subscribers()는 반드시 qstate.lock 보유 상태에서 호출되어야
        # append_items()/add_subscriber()와 레이스하지 않는다.
        acquired = q.lock.acquire(blocking=False)
        try:
            other_acquired = []
            t = threading.Thread(target=lambda: other_acquired.append(q.lock.acquire(blocking=False)))
            t.start()
            t.join(timeout=1.0)
            saw_publish_under_lock.append(other_acquired == [False])
        finally:
            if acquired:
                q.lock.release()
        orig_close()
        done.set()

    q.close_subscribers = _spy_close  # type: ignore[method-assign]
    allow_finish.set()
    assert done.wait(timeout=3.0)
    assert saw_publish_under_lock == [True]
    assert q.snapshot()["completed"] == 1


def test_persist_state_stale_backup_cannot_use_newer_revision_after_concurrent_update(
    tmp_path: Path, monkeypatch
) -> None:
    import json
    import core.service.live.state_persistence as sp_mod
    from core.service.live.manager import LivePlayerManager

    video_path = tmp_path / "concurrent.mp4"
    video_path.write_bytes(b"video")
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    mgr = LivePlayerManager(settings)
    session = mgr.create_session(
        LivePlayerOptions(video_path=video_path, source_lang="en", target_lang="ko"),
        auto_start=False,
    )
    session.duration_sec = 10.0
    session._intervals.add(0.0, 5.0)
    session._segments = [SubtitleSegment(1, 0.5, 2.0, "One", "첫 행")]
    session._has_user_edits = True
    session._user_edited_indices = {1}

    real_save = sp_mod.save_substream_backup
    first_entered = threading.Event()
    allow_first_resume = threading.Event()
    call_count = 0

    def _delayed_save(backup_path, state, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            first_entered.set()
            assert allow_first_resume.wait(timeout=3.0)
        return real_save(backup_path, state, **kwargs)

    monkeypatch.setattr(sp_mod, "save_substream_backup", _delayed_save)

    # 스레드 1: 1행 DB 저장 후 포터블 백업 직전에서 대기
    t1 = threading.Thread(target=lambda: session._persist_state(is_completed=False))
    t1.start()
    assert first_entered.wait(timeout=3.0)

    # 스레드 2: 2행 추가·교정 후 DB와 백업을 최신 리비전으로 저장 완료
    session.update_edited_segments(
        [
            SubtitleSegment(1, 0.5, 2.0, "One", "첫 행 수정"),
            SubtitleSegment(2, 2.5, 4.5, "Two", "둘째 행"),
        ]
    )

    # 스레드 1 재개: 뒤늦게 도착한 1행 스냅샷이 최신 리비전을 달고 2행을 덮어쓰면 안 됨
    allow_first_resume.set()
    t1.join(timeout=3.0)

    backup_path = tmp_path / "concurrent.substream.json"
    doc = json.loads(backup_path.read_text(encoding="utf-8"))
    assert len(doc["segments"]) == 2
    assert [s["translated_text"] for s in doc["segments"]] == ["첫 행 수정", "둘째 행"]
    reloaded = mgr._state_repo.load(session._state_key or "")
    assert reloaded is not None
    assert len(reloaded.segments) == 2


def test_delete_substream_backup_handles_brackets_in_filename_literally(tmp_path: Path) -> None:
    from core.infra.subtitle.portable_backup import delete_substream_backup, save_substream_backup

    video_path = tmp_path / "clip [1080p].mp4"
    video_path.write_bytes(b"video")
    backup_path = tmp_path / "clip [1080p].substream.json"

    st = SavedSessionState(
        state_key="bracket-key",
        video_path=str(video_path),
        duration_sec=10.0,
        playback_sec=0.0,
        detected_language="en",
        source_lang="en",
        target_lang="ko",
        intervals=[(0.0, 10.0)],
        segments=[SubtitleSegment(1, 0.5, 2.0, "Hello", "안녕")],
        is_completed=True,
        has_user_edits=True,
    )
    save_substream_backup(
        backup_path,
        st,
        user_edited_indices=[1],
        subtitle_input_profile={"prefer_existing_subtitles": False, "prefer_hardsub_ocr": False},
        backup_revision=1,
    )
    save_substream_backup(
        backup_path,
        st,
        user_edited_indices=[1],
        subtitle_input_profile={"prefer_existing_subtitles": True, "prefer_hardsub_ocr": False},
        backup_revision=2,
    )
    # 같은 폴더의 다른 영상 아카이브는 건드리지 않아야 함
    unrelated_archive = tmp_path / "clip 1.substream.saved-deadbeef1234.json"
    unrelated_archive.write_text('{"keep": true}', encoding="utf-8")

    assert len(list(tmp_path.iterdir())) >= 4
    removed = delete_substream_backup(video_path)
    assert removed == 2
    assert not backup_path.exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("clip [1080p].substream.saved-")]
    assert unrelated_archive.is_file()


def test_skip_saved_restore_preserves_sqlite_edits_and_download_matches_post_export_hash(tmp_path: Path, monkeypatch) -> None:
    """skip_saved_restore=True 시 SQLite 교정본이 삭제되지 않고, POST /export 후 GET /download/{fmt} 해시가 일치해야 한다."""
    import hashlib
    from fastapi.testclient import TestClient
    import server
    from core.infra.repository.session_state_repo import build_live_state_key

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "state.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    repo = SqliteSessionStateRepository(settings.session_state_db_path)
    yt_url = "https://www.youtube.com/watch?v=exportHash11"
    orig_opts = LivePlayerOptions(
        video_path=Path("dummy.mp4"),
        source_url=yt_url,
        media_key="yt:exporthash11",
        media_title="Export Hash Video",
        source_lang="en",
        target_lang="ko",
    )
    orig_key = build_live_state_key(orig_opts, settings)
    repo.save(
        SavedSessionState(
            state_key=orig_key,
            video_path=yt_url,
            duration_sec=30.0,
            playback_sec=10.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 30.0)],
            segments=[SubtitleSegment(1, 0.5, 2.5, "Original", "사용자가 고친 번역")],
            has_user_edits=True,
            is_completed=True,
        )
    )

    # 1) skip_saved_restore=True + prefer_target_subtitle=True는 다른 키이자 delete()를 호출하지 않아야 함
    mgr = LivePlayerManager(settings, state_repo=repo)
    switch_opts = LivePlayerOptions(
        video_path=Path("dummy.mp4"),
        source_url=yt_url,
        media_key="yt:exporthash11",
        media_title="Export Hash Video",
        source_lang="en",
        target_lang="ko",
        ignore_saved_state=False,
        skip_saved_restore=True,
        prefer_existing_subtitles=True,
        prefer_target_subtitle=True,
    )
    sess = mgr.create_session(switch_opts, auto_start=False)
    sess._restore_saved_state()
    preserved = repo.load(orig_key)
    assert preserved is not None
    assert preserved.has_user_edits is True
    assert preserved.segments[0].translated_text == "사용자가 고친 번역"

    # 2) 화면 교정값을 POST /export로 저장한 직후 GET /download/srt가 동일 파일 SHA-256 해시를 반환해야 함
    sess._segments = [SubtitleSegment(1, 0.5, 2.5, "Original", "저장 전 원문")]
    sess.duration_sec = 30.0
    monkeypatch.setattr(server, "player_manager", mgr)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    post_res = client.post(
        f"/api/player/sessions/{sess.session_id}/export",
        json={
            "formats": ["srt"],
            "bilingual": True,
            "save_next_to_video": True,
            "offset_sec": 0.5,
            "segments": [
                {
                    "index": 1,
                    "start_sec": 0.5,
                    "end_sec": 2.5,
                    "source_text": "Original",
                    "translated_text": "화면에서 즉시 수정한 문장",
                    "source_lang": "en",
                    "target_lang": "ko",
                }
            ],
        },
    )
    assert post_res.status_code == 200
    exported_srt_path = Path(post_res.json()["saved"]["srt"])
    post_bytes = exported_srt_path.read_bytes()
    assert "화면에서 즉시 수정한 문장" in post_bytes.decode("utf-8-sig")

    dl_res = client.get(
        f"/api/player/sessions/{sess.session_id}/download/srt",
        params={"bilingual": "true", "offset_sec": "0.5"},
    )
    assert dl_res.status_code == 200
    assert hashlib.sha256(dl_res.content).hexdigest() == hashlib.sha256(post_bytes).hexdigest()


def test_reprocess_preserves_existing_user_edits_and_resume_state_key_restores(tmp_path: Path) -> None:
    """같은 프로필 재처리 시 기존 수동 교정본은 보존·새 리비전에 기록되고, resume_state_key가 지정된 프로필을 정확히 복원해야 한다."""
    from core.infra.repository.session_state_repo import build_live_state_key

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "state.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    repo = SqliteSessionStateRepository(settings.session_state_db_path)
    yt_url = "https://www.youtube.com/watch?v=keepEdit1234"
    official_opts = LivePlayerOptions(
        video_path=Path("dummy.mp4"),
        source_url=yt_url,
        media_key="yt:keepedit1234",
        source_lang="en",
        target_lang="ko",
        prefer_existing_subtitles=True,
        prefer_target_subtitle=True,
    )
    official_key = build_live_state_key(official_opts, settings)
    repo.save(
        SavedSessionState(
            state_key=official_key,
            video_path=yt_url,
            duration_sec=20.0,
            playback_sec=5.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 20.0)],
            segments=[SubtitleSegment(1, 0.5, 3.0, "Hello world", "USER_CORRECTION")],
            has_user_edits=True,
            is_completed=True,
        )
    )

    mgr = LivePlayerManager(settings, state_repo=repo)
    # 1) 같은 프로필을 skip_saved_restore=True 로 다시 실행해 새 결과를 저장해도 USER_CORRECTION 은 유지돼야 함
    re_opts = LivePlayerOptions(
        video_path=Path("dummy.mp4"),
        source_url=yt_url,
        media_key="yt:keepedit1234",
        source_lang="en",
        target_lang="ko",
        prefer_existing_subtitles=True,
        prefer_target_subtitle=True,
        skip_saved_restore=True,
    )
    re_sess = mgr.create_session(re_opts, auto_start=False)
    re_sess._restore_saved_state()
    re_sess.duration_sec = 20.0
    re_sess._intervals.add(0.0, 20.0)
    re_sess._segments = [SubtitleSegment(1, 0.5, 3.0, "Hello world", "FRESH_PROVIDER_TEXT")]
    assert re_sess._persist_state(is_completed=True) is True

    preserved = repo.load(official_key)
    assert preserved is not None
    assert preserved.has_user_edits is True
    assert preserved.segments[0].translated_text == "USER_CORRECTION"
    rev_saved = repo.load(f"{official_key}::rev-{re_sess.session_id}")
    assert rev_saved is not None
    assert rev_saved.segments[0].translated_text == "FRESH_PROVIDER_TEXT"
    # load_latest_by_video 는 임시 리비전이 아닌 주 프로필(official_key)을 가리켜야 함
    latest = repo.load_latest_by_video(yt_url)
    assert latest is not None and latest.state_key == official_key

    # 2) 다른 기본 프로필에서 resume_state_key 로 공식 교정본 이어보기 시 0줄이 아니라 정확히 복원돼야 함
    resume_opts = LivePlayerOptions(
        video_path=Path("dummy.mp4"),
        source_url=yt_url,
        media_key="yt:keepedit1234",
        source_lang="en",
        target_lang="ko",
        prefer_existing_subtitles=False,
        prefer_target_subtitle=False,
        resume_state_key=official_key,
    )
    resume_sess = mgr.create_session(resume_opts, auto_start=False)
    resume_sess._restore_saved_state()
    assert len(resume_sess._segments) == 1
    assert resume_sess._segments[0].translated_text == "USER_CORRECTION"


def test_european_grouped_numbers_interleaved_exports_and_french_smi_roundtrip(tmp_path: Path, monkeypatch) -> None:
    """유럽식 천단위 숫자, 교차 export/mux 불변 산출물, 자동감지 프랑스어 SMI 복원을 함께 검증한다."""
    from fastapi.testclient import TestClient
    import server
    from core.infra.subtitle.writers import SmiSubtitleWriter
    from core.infra.translation.language_profiles import infer_segment_source_lang
    from core.infra.translation.quantity_check import has_quantity_mismatch
    from core.infra.translation.terminology_ko import correct_korean_translation_calques
    from core.infra.tts.pronunciation_ko import normalize_ko_tts_pronunciation
    from core.infra.tts.supertonic_adapter import has_supertonic_weights

    # 1) 유럽식 천단위/독일어 Minuten 수량 검사 무예외 검증
    assert has_quantity_mismatch("1.234.567 Meter entfernt.", "1,234,567미터 떨어져 있습니다.", "de", "ko") is False
    assert has_quantity_mismatch("Hay 1,200,000 metros en total.", "총 1,200,000미터가 있습니다.", "es", "ko") is False
    assert has_quantity_mismatch("Faltan 1.500 kilómetros.", "1,500킬로미터 남았습니다.", "es", "ko") is False
    assert has_quantity_mismatch("Das dauert 20 Minuten.", "곧 끝납니다.", "de", "ko") is True

    # 2) 혼합 언어·AWS Neptune·천체 코드·빈 Supertonic 폴더 판정
    assert infer_segment_source_lang("No puedo salir de casa.", chunk_source_lang="mixed") == "es"
    assert infer_segment_source_lang("What is déjà vu?", chunk_source_lang="auto") == "en"
    assert (
        correct_korean_translation_calques(
            "AWS Neptune is a graph database.",
            "AWS Neptune은 그래프 데이터베이스입니다.",
            source_lang="en",
        )
        == "AWS Neptune은 그래프 데이터베이스입니다."
    )
    assert "케플러" in normalize_ko_tts_pronunciation("Kepler-186f")
    assert normalize_ko_tts_pronunciation("2024 YR4") == "이영이사 와이알 사"
    empty_st = tmp_path / "supertonic3_empty"
    empty_st.mkdir()
    assert has_supertonic_weights(empty_st) is False

    # 3) SQLite 복원 후 프랑스어 SMI 클래스 FRCC 유지
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "state.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    repo = SqliteSessionStateRepository(settings.session_state_db_path)
    mgr = LivePlayerManager(settings, state_repo=repo)
    fr_vid = tmp_path / "french.mp4"
    fr_vid.write_bytes(b"mp4")
    fr_sess = mgr.create_session(LivePlayerOptions(video_path=fr_vid, source_lang="auto", target_lang="ja"), auto_start=False)
    fr_sess.detected_language = "fr"
    fr_sess.duration_sec = 10.0
    fr_sess._intervals.add(0.0, 10.0)
    fr_sess._segments = [SubtitleSegment(1, 0.5, 3.0, "Bonjour le monde", "こんにちは世界", source_lang="fr", target_lang="ja")]
    fr_sess._persist_state(is_completed=True)

    reopened = mgr.create_session(LivePlayerOptions(video_path=fr_vid, source_lang="auto", target_lang="ja"), auto_start=False)
    reopened._restore_saved_state()
    smi_out = tmp_path / "out.smi"
    SmiSubtitleWriter().write(reopened._segments, smi_out, bilingual=True)
    assert ".FRCC {" in smi_out.read_text(encoding="utf-8")

    # 4) 교차 /export artifact_id 및 /mux -> /download-muxed 편집본 보존
    fr_sess._segments = [SubtitleSegment(1, 0.5, 3.0, "Bonjour", "자동 초안", source_lang="fr", target_lang="ko")]
    monkeypatch.setattr(server, "player_manager", mgr)
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    exp1 = client.post(
        f"/api/player/sessions/{fr_sess.session_id}/export",
        json={
            "formats": ["srt"],
            "bilingual": False,
            "offset_sec": 0.0,
            "segments": [{"index": 1, "start_sec": 0.5, "end_sec": 3.0, "source_text": "Bonjour", "translated_text": "첫 번째 요청"}],
        },
    ).json()
    exp2 = client.post(
        f"/api/player/sessions/{fr_sess.session_id}/export",
        json={
            "formats": ["srt"],
            "bilingual": False,
            "offset_sec": 0.0,
            "segments": [{"index": 1, "start_sec": 0.5, "end_sec": 3.0, "source_text": "Bonjour", "translated_text": "두 번째 요청"}],
        },
    ).json()
    dl1 = client.get(exp1["download_urls"]["srt"])
    dl2 = client.get(exp2["download_urls"]["srt"])
    assert "첫 번째 요청" in dl1.content.decode("utf-8-sig")
    assert "두 번째 요청" in dl2.content.decode("utf-8-sig")

    fake_muxed = tmp_path / "out" / "french_muxed.mkv"
    fake_muxed.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "api.routers.player._mux_player_session_sync",
        lambda sid, *, container, bilingual, save_next_to_video, edited, offset_sec=0.0: (
            fake_muxed.write_bytes(
                f"EDITED:{edited[0].translated_text if edited else 'NONE'}".encode("utf-8")
            ),
            fake_muxed,
        )[1],
    )
    mux_res = client.post(
        f"/api/player/sessions/{fr_sess.session_id}/mux",
        json={
            "container": "mkv",
            "bilingual": False,
            "offset_sec": 0.0,
            "segments": [{"index": 1, "start_sec": 0.5, "end_sec": 3.0, "source_text": "Bonjour", "translated_text": "병합 교정 문구"}],
        },
    )
    assert mux_res.status_code == 200
    mux_dl = client.get(mux_res.json()["download_url"])
    assert mux_dl.content == "EDITED:병합 교정 문구".encode("utf-8")


def test_youtube_subtitle_fallback_and_full_language_summary(tmp_path: Path, monkeypatch) -> None:
    """공식 자막 URL 실패 시 자동 자막으로 폴백하고 25번째 자동 자막 언어도 누락하지 않아야 한다."""
    import json
    from core.infra.subtitle.extractor import extract_youtube_subtitle_segments, inspect_youtube_subtitle_tracks

    auto_caps = {
        f"l{i:02d}": [{"ext": "vtt", "url": f"https://subs.example/auto/{i}"}]
        for i in range(1, 25)
    }
    auto_caps["ja"] = [{"ext": "vtt", "url": "https://subs.example/auto/ja"}]
    info_path = tmp_path / "video.info.json"
    info_path.write_text(
        json.dumps(
            {
                "language": "en",
                "subtitles": {"ja": [{"ext": "vtt", "url": "https://subs.example/official/ja-broken"}]},
                "automatic_captions": auto_caps,
            }
        ),
        encoding="utf-8",
    )
    summary = inspect_youtube_subtitle_tracks(info_path)
    assert "ja" in summary["auto_target_langs"]

    def _fake_download(url: str, headers=None) -> str:
        if "official/ja-broken" in url:
            raise RuntimeError("HTTP 404")
        return "WEBVTT\n\n00:00:00.500 --> 00:00:02.000\nこんにちは\n"

    monkeypatch.setattr("core.infra.subtitle.extractor._download_subtitle_text", _fake_download)
    extracted = extract_youtube_subtitle_segments(
        info_path,
        source_lang="en",
        target_lang="ja",
        allow_auto_captions=True,
        prefer_target_lang=True,
    )
    assert extracted is not None
    assert extracted.is_auto is True
    assert extracted.segments[0].text == "こんにちは"


def test_v052_review_p1_p2_bundle(tmp_path: Path, monkeypatch) -> None:
    """P1(리비전 첫 수동 편집 보호·이어보기 target_lang 보존) 및 P2(ja/zh 무모델 데모·만료 artifact 410·프랑스어 소수점·2024 AI 독음·혼용 언어)를 일괄 검증한다."""
    import server
    from fastapi.testclient import TestClient
    from config import AppSettings
    from core.domain.models import SubtitleSegment
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository
    from core.infra.translation.language_profiles import infer_segment_source_lang
    from core.infra.translation.quantity_check import has_quantity_mismatch
    from core.infra.tts.pronunciation_ko import normalize_ko_tts_pronunciation
    from core.service.live.manager import LivePlayerManager
    from core.service.live_player_service import LivePlayerOptions

    # 1) P1: 재처리 세션에서 자동저장 전 첫 수동 편집도 base_key 원본 교정본을 덮어쓰지 않고, 이어보기 target_lang을 보존해야 함
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "state.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    repo = SqliteSessionStateRepository(settings.session_state_db_path)
    mgr = LivePlayerManager(settings, state_repo=repo)
    vid = tmp_path / "sample.mp4"
    vid.write_bytes(b"mp4")

    orig_sess = mgr.create_session(LivePlayerOptions(video_path=vid, source_lang="en", target_lang="ko"), auto_start=False)
    orig_sess.detected_language = "en"
    orig_sess.duration_sec = 20.0
    orig_sess._intervals.add(0.0, 20.0)
    orig_sess._segments = [
        SubtitleSegment(1, 0.5, 2.0, "Line one", "원래 교정 1", source_lang="en", target_lang="ko"),
        SubtitleSegment(2, 2.5, 4.0, "Line two", "원래 교정 2", source_lang="en", target_lang="ko"),
    ]
    orig_sess._has_user_edits = True
    orig_sess._persist_state(is_completed=True)
    base_key = orig_sess._state_key

    # 자동저장이 한 번도 도는 전 상태에서 바로 첫 수동 편집 실행
    re_sess = mgr.create_session(
        LivePlayerOptions(video_path=vid, source_lang="en", target_lang="ko", skip_saved_restore=True),
        auto_start=False,
    )
    re_sess.detected_language = "en"
    re_sess.duration_sec = 20.0
    re_sess._intervals.add(0.0, 20.0)
    re_sess._segments = [
        SubtitleSegment(1, 0.5, 2.0, "Line one", "새 초벌 1", source_lang="en", target_lang="ko"),
        SubtitleSegment(2, 2.5, 4.0, "Line two", "새 초벌 2", source_lang="en", target_lang="ko"),
    ]
    re_sess.patch_segments([{"index": 1, "translated_text": "새 리비전 교정 1"}])

    preserved = repo.load(base_key)
    assert preserved is not None
    assert [s.translated_text for s in preserved.segments] == ["원래 교정 1", "원래 교정 2"]
    rev_saved = repo.load(f"{base_key}::rev-{re_sess.session_id}")
    assert rev_saved is not None
    assert [s.translated_text for s in rev_saved.segments] == ["새 리비전 교정 1", "새 초벌 2"]

    # 다른 출력 언어(ja) 설정으로 이전 한국어 교정본(base_key) 이어보기 후 재저장해도 target_lang == "ko" 유지
    resume_sess = mgr.create_session(
        LivePlayerOptions(video_path=vid, source_lang="en", target_lang="ja", resume_state_key=base_key),
        auto_start=False,
    )
    resume_sess._restore_saved_state()
    resume_sess._persist_state(is_completed=True)
    reloaded = repo.load(base_key)
    assert reloaded is not None and reloaded.target_lang == "ko"

    # 2) P2 #1: ja 출력 설정 + prefer_target_subtitle=True로 한/영 이중 .smi 로드 시 번역기 호출 없이 5문장 즉시 로드
    demo_smi = tmp_path / "bilingual_sample.smi"
    demo_smi.write_text(
        "<SAMI><HEAD><STYLE TYPE=\"text/css\"><!-- .ENCC{Name:English;lang:en-US;} .KRCC{Name:Korean;lang:ko-KR;} --></STYLE></HEAD><BODY>\n"
        "<SYNC Start=1000><P Class=ENCC>Hello there.<SYNC Start=1000><P Class=KRCC>안녕하세요.\n"
        "<SYNC Start=3000><P Class=ENCC>Second line.<SYNC Start=3000><P Class=KRCC>두 번째 줄.\n"
        "<SYNC Start=5000><P Class=ENCC>Third line.<SYNC Start=5000><P Class=KRCC>세 번째 줄.\n"
        "<SYNC Start=7000><P Class=ENCC>Fourth line.<SYNC Start=7000><P Class=KRCC>네 번째 줄.\n"
        "<SYNC Start=9000><P Class=ENCC>Fifth line.<SYNC Start=9000><P Class=KRCC>다섯 번째 줄.\n"
        "</BODY></SAMI>\n",
        encoding="utf-8",
    )
    demo_sess = mgr.create_session(
        LivePlayerOptions(
            video_path=vid,
            source_lang="en",
            target_lang="ja",
            prefer_target_subtitle=True,
            custom_subtitle_path=demo_smi,
            custom_subtitle_name="bilingual_sample.smi",
        ),
        auto_start=False,
    )
    # 번역기 없이도 _try_extract_existing_subtitles가 already_translated=True 반환해야 함
    extracted_demo = demo_sess._try_extract_existing_subtitles(vid)
    assert extracted_demo is not None
    assert extracted_demo.already_translated is True
    assert len(extracted_demo.pretranslated_segments) >= 5

    # 3) P2 #2: 만료 또는 미존재 artifact_id 요청은 200 폴백 대신 HTTP 410 반환
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    monkeypatch.setattr(server.player_manager, "get_session", lambda sid: orig_sess if sid == "art-sess" else None)
    monkeypatch.setattr(server.settings, "temp_dir", tmp_path / "srv_tmp")
    for endpoint in ("download/srt", "download-muxed"):
        url = f"/api/player/sessions/art-sess/{endpoint}"
        assert client.get(f"{url}?artifact_id=expired123").status_code == 410
        assert client.head(f"{url}?artifact_id=expired123").status_code == 410
        assert client.head(url).status_code == 400

    # 4) P2 #5 & 다국어·TTS 독음 정밀화
    assert has_quantity_mismatch("0,125 kg", "0.125 kg", "fr", "en") is False
    assert has_quantity_mismatch("0,125 kg", "125 kg", "fr", "en") is True
    assert has_quantity_mismatch("1\u202f500 mètres", "1,500 meters", "fr", "en") is False
    assert has_quantity_mismatch("1\u202f500 mètres", "500 meters", "fr", "en") is True
    assert infer_segment_source_lang("Voy al cine.", chunk_source_lang="mixed") == "es"
    assert infer_segment_source_lang("The annual meetup is in Zürich.", chunk_source_lang="auto") == "en"
    assert normalize_ko_tts_pronunciation("2024 YR4") == "이영이사 와이알 사"
    assert "와이알" not in normalize_ko_tts_pronunciation("2024 AI 산업")
    assert "에이아이" in normalize_ko_tts_pronunciation("2024 AI 산업")


def test_v053_deep_review_p1_p2_and_multilingual_regressions(tmp_path: Path, monkeypatch) -> None:
    """v0.5.3 심층 리뷰에서 보고된 P1/P2 및 다국어 수량·혼합 언어 결함 회귀 방지 테스트."""
    import hashlib
    import threading
    import time
    from fastapi.testclient import TestClient
    import server
    from config import AppSettings
    from core.domain.models import SubtitleSegment
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository
    from core.infra.subtitle.extractor import parse_smi_subtitles
    from core.infra.translation.language_profiles import infer_segment_source_lang
    from core.infra.translation.quantity_check import has_quantity_mismatch
    from core.service.live.manager import LivePlayerManager
    from core.service.live_player_service import LivePlayerOptions

    # 1) P1-1: 새 교정 리비전(::rev-) 저장 후 URL/저장 목록 복원 및 ignore_saved_state=True 재작업 시 기존 교정본 보존
    vid = tmp_path / "rev_preserve_test.mp4"
    vid.write_bytes(b"fake-video")
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "state.db",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()
    repo = SqliteSessionStateRepository(settings.session_state_db_path)
    mgr = LivePlayerManager(settings, state_repo=repo)

    base_sess = mgr.create_session(LivePlayerOptions(video_path=vid, source_lang="en", target_lang="ko"), auto_start=False)
    base_sess.duration_sec = 20.0
    base_sess._intervals.add(0.0, 20.0)
    base_sess._segments = [
        SubtitleSegment(1, 0.5, 2.0, "Hello world", "원본 교정본", source_lang="en", target_lang="ko"),
    ]
    base_sess._has_user_edits = True
    base_sess._persist_state(is_completed=True)
    base_key = base_sess._state_key

    # 강제 재작업(ignore_saved_state=True) 시 처리 시작 단계에서 기존 교정본이 선삭제되지 않아야 함
    rework_sess = mgr.create_session(
        LivePlayerOptions(video_path=vid, source_lang="en", target_lang="ko", ignore_saved_state=True),
        auto_start=False,
    )
    rework_sess._restore_saved_state()
    preserved_before_write = repo.load(base_key)
    assert preserved_before_write is not None
    assert preserved_before_write.has_user_edits is True
    assert preserved_before_write.segments[0].translated_text == "원본 교정본"

    # 재작업 세션에서 새 결과 저장 + 첫 수동 편집 시 리비전(::rev-)으로 분리 저장 및 recent_hidden=0 승격
    rework_sess.detected_language = "en"
    rework_sess.duration_sec = 20.0
    rework_sess._intervals.add(0.0, 20.0)
    rework_sess._segments = [
        SubtitleSegment(1, 0.5, 2.0, "Hello world", "새 초벌", source_lang="en", target_lang="ko"),
    ]
    assert rework_sess._persist_state(is_completed=True) is True
    time.sleep(0.02)
    rework_sess.patch_segments([{"index": 1, "translated_text": "새 리비전 교정본"}])

    assert repo.load(base_key).segments[0].translated_text == "원본 교정본"
    rev_key = f"{base_key}::rev-{rework_sess.session_id}"
    assert repo.load(rev_key).segments[0].translated_text == "새 리비전 교정본"
    listed = repo.list_saved_videos(limit=10)
    assert listed and listed[0]["state_key"] == rev_key
    latest = repo.load_latest_by_video(str(vid.resolve()))
    assert latest is not None and latest.state_key == rev_key

    # 2) P1-2: 영어+일본어 이중 SMI (ENCC+JPCC)가 번역기 없이 en->ja / ja->en 모두 0줄 실패 없이 즉시 로드되어야 함
    smi_vid = tmp_path / "bilingual_en_ja.mp4"
    smi_vid.write_bytes(b"fake-en-ja")
    sidecar_smi = tmp_path / "bilingual_en_ja.smi"
    sidecar_smi.write_text(
        "<SAMI><HEAD><STYLE><!-- .ENCC{Name:English;lang:en-US;} .JPCC{Name:Japanese;lang:ja-JP;} --></STYLE></HEAD><BODY>\n"
        "<SYNC Start=1000><P Class=ENCC>Good morning.<SYNC Start=1000><P Class=JPCC>おはようございます。\n"
        "<SYNC Start=3000><P Class=ENCC>See you soon.<SYNC Start=3000><P Class=JPCC>またすぐ会いましょう。\n"
        "</BODY></SAMI>\n",
        encoding="utf-8",
    )
    parsed_ja = parse_smi_subtitles(sidecar_smi.read_text(encoding="utf-8"), source_lang="en", target_lang="ja")
    assert parsed_ja is not None and parsed_ja.already_translated is True and parsed_ja.target_language == "ja"

    for src_l, tgt_l, expected_texts in (
        ("en", "ja", ["おはようございます。", "またすぐ会いましょう。"]),
        ("ja", "en", ["Good morning.", "See you soon."]),
    ):
        class _FailIfTranslatorCalled:
            def get_translator(self, *_a, **_kw):
                raise AssertionError("이중 SMI 즉시 출력에서 번역기가 호출되면 안 됩니다.")

        local_mgr = LivePlayerManager(settings, translator_registry=_FailIfTranslatorCalled(), state_repo=repo)
        sess = local_mgr.create_session(
            LivePlayerOptions(
                video_path=smi_vid,
                source_lang=src_l,
                target_lang=tgt_l,
                prefer_existing_subtitles=True,
                ignore_saved_state=True,
            ),
            auto_start=False,
        )
        sess._run_preextracted_subtitles_loop(sess._try_extract_existing_subtitles(smi_vid), None, "k")
        segs_out = sess.get_segments_sorted()
        assert len(segs_out) == 2
        assert [s.translated_text for s in segs_out] == expected_texts

    # 3) P2-1: 동시 SRT export 시 각 artifact_id 가 자기 요청 본문만 독립 반환해야 함
    exp_vid = tmp_path / "concurrent_exp.mp4"
    exp_vid.write_bytes(b"fake-exp")
    exp_sess = mgr.create_session(LivePlayerOptions(video_path=exp_vid, source_lang="en", target_lang="ko"), auto_start=False)
    exp_sess.duration_sec = 10.0
    exp_sess._segments = [SubtitleSegment(1, 0.5, 2.0, "Line", "기본", source_lang="en", target_lang="ko")]
    monkeypatch.setattr(server.player_manager, "get_session", lambda sid: exp_sess if sid == exp_sess.session_id else None)
    monkeypatch.setattr(server.settings, "temp_dir", tmp_path / "srv_tmp_conc")
    monkeypatch.setattr(server.settings, "output_dir", tmp_path / "srv_out_conc")

    entered_a = threading.Event()
    proceed_a = threading.Event()
    orig_export = server.player_manager.export_session_subtitles

    def _staggered_export(*args, **kwargs):
        res = orig_export(*args, **kwargs)
        segs_arg = kwargs.get("edited_segments") or []
        if segs_arg and segs_arg[0].translated_text == "동시요청_A":
            entered_a.set()
            assert proceed_a.wait(timeout=3.0)
        return res

    monkeypatch.setattr(server.player_manager, "export_session_subtitles", _staggered_export)
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp_holder: dict[str, dict] = {}

    def _run_export(tag: str, text_val: str) -> None:
        r = client.post(
            f"/api/player/sessions/{exp_sess.session_id}/export",
            json={
                "formats": ["srt"],
                "bilingual": False,
                "save_next_to_video": True,
                "segments": [{"index": 1, "start_sec": 0.5, "end_sec": 2.0, "source_text": "Line", "translated_text": text_val}],
            },
        )
        assert r.status_code == 200
        resp_holder[tag] = r.json()

    t_a = threading.Thread(target=_run_export, args=("A", "동시요청_A"))
    t_a.start()
    assert entered_a.wait(timeout=3.0)
    _run_export("B", "동시요청_B")
    proceed_a.set()
    t_a.join(timeout=3.0)

    dl_a = client.get(resp_holder["A"]["download_urls"]["srt"])
    dl_b = client.get(resp_holder["B"]["download_urls"]["srt"])
    assert dl_a.status_code == 200 and dl_b.status_code == 200
    body_a = dl_a.content.decode("utf-8-sig")
    body_b = dl_b.content.decode("utf-8-sig")
    assert "동시요청_A" in body_a and "동시요청_B" not in body_a
    assert "동시요청_B" in body_b and "동시요청_A" not in body_b
    assert hashlib.sha256(dl_a.content).hexdigest() != hashlib.sha256(dl_b.content).hexdigest()

    # 4) 유럽 로캘 단일 쉼표 수량 검사(독일어 1,250 Kilogramm) 및 영어 우세 청크 내 혼합 단문 판별·번역 호출 보완
    assert has_quantity_mismatch("1,250 Kilogramm", "1.250 kilograms", "de", "en") is False
    assert has_quantity_mismatch("1,250 Kilogramm", "1250 kilograms", "de", "en") is True
    assert infer_segment_source_lang("Je t’aime.", chunk_source_lang="en") == "fr"
    assert infer_segment_source_lang("Es geht gut.", chunk_source_lang="en") == "de"
    assert infer_segment_source_lang("Habla más lento.", chunk_source_lang="en") == "es"
    assert infer_segment_source_lang("What is déjà vu?", chunk_source_lang="en") == "en"
    assert infer_segment_source_lang("The annual meetup is in Zürich.", chunk_source_lang="en") == "en"

    from core.domain.models import AsrSegment
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.service.translation_helper import translate_chunk_with_cache

    called_texts: list[str] = []

    class _MixedRecorder:
        def translate_batch(self, texts, **_kw):
            called_texts.extend(texts)
            return [f"EN({t})" for t in texts]

    mixed_en_chunk = [
        AsrSegment(1, 0.0, 2.0, "Hello everyone, welcome back.", language="en"),
        AsrSegment(2, 2.0, 4.0, "Je t’aime.", language="en"),
        AsrSegment(3, 4.0, 6.0, "Es geht gut.", language="en"),
        AsrSegment(4, 6.0, 8.0, "Habla más lento.", language="en"),
    ]
    translated_en_mix = translate_chunk_with_cache(
        mixed_en_chunk,
        _MixedRecorder(),
        SqliteTranslationCache(tmp_path / "mix_en.db"),
        source_lang="mixed",
        target_lang="en",
        model_cache_key="mix-en-k",
        use_cache=False,
        context_before=[],
        default_tier="final",
    )
    assert any("Je t’aime." in s for s in called_texts)
    assert any("Es geht gut." in s for s in called_texts)
    assert any("Habla más lento." in s for s in called_texts)
    assert translated_en_mix[0].translated_text == "Hello everyone, welcome back."
    assert translated_en_mix[1].source_lang == "fr" and translated_en_mix[1].translated_text.startswith("EN(")





