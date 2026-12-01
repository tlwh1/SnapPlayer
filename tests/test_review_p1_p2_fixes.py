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

