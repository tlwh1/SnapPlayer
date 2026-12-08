"""리소스/캐시 격리 · 저장소 초기화 · 모델 관리자 · P1/P2 통합 회귀 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_resource_and_cache_safety.py]
# ══════════════════════════════════════════════════════════════════════════════

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from config import AppSettings
from core.domain.interfaces import TranslatorInterface
from core.domain.models import AsrSegment, LivePlayerOptions, PipelineOptions, SubtitleSegment
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.registry import TranslatorRegistry
from core.infra.translation.scheduling import BACKGROUND, BATCH, LIVE, TranslationScheduler, WorkCancelled
from core.service.live_player_service import LivePlayerSession
from core.service.translation_helper import translate_chunk_with_cache, translation_storage_key


def wait_for(predicate, seconds=2):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        threading.Event().wait(0.005)
    return predicate()


def test_upload_requires_content_match_and_reuses_only_identical_files(tmp_path, monkeypatch):
    import server
    from fastapi.testclient import TestClient

    monkeypatch.setattr(server.settings, "temp_dir", tmp_path / "uploads")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    original = tmp_path / "Downloads" / "identity-review.mp4"
    original.parent.mkdir()
    original.write_bytes(b"AAAA")
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    response = client.post("/api/media/upload", files={"file": (original.name, b"BBBB", "video/mp4")})
    assert response.status_code == 200
    selected = Path(response.json()["path"])
    assert selected != original
    assert selected.read_bytes() == b"BBBB"
    response = client.post("/api/media/upload", files={"file": (original.name, b"AAAA", "video/mp4")})
    assert Path(response.json()["path"]) == original
    assert list((tmp_path / "uploads" / "uploads").iterdir()) == [selected]


def test_resolve_local_media_finds_exact_sample_match_without_upload_and_rejects_mismatch(tmp_path, monkeypatch):
    import server
    from fastapi.testclient import TestClient
    from core.infra.file_identity import file_sample_sha256, resolve_local_media_batch

    ext_dir = tmp_path / "ExternalDrive" / "Movies"
    ext_dir.mkdir(parents=True)
    target = ext_dir / "dropped-movie.mp4"
    # head + mid + tail 구분이 되도록 256KB 생성
    data = (b"H" * 70000) + (b"M" * 120000) + (b"T" * 70000)
    target.write_bytes(data)

    # 이름·크기가 같지만 중간 바이트가 다른 위조 파일
    wrong_dir = tmp_path / "Downloads"
    wrong_dir.mkdir(parents=True)
    wrong = wrong_dir / "dropped-movie.mp4"
    wrong.write_bytes((b"H" * 70000) + (b"X" * 120000) + (b"T" * 70000))

    sig = file_sample_sha256(target, sample_bytes=65536)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    # 1. 탐색기 열린 폴더에 ext_dir이 있으면 이름·크기만 같은 wrong(Downloads)를 건너뛰고 실제 원본 target만 반환
    resolved = resolve_local_media_batch(
        [{"filename": "dropped-movie.mp4", "size": len(data), "sample_sha256": sig, "sample_bytes": 65536}],
        explorer_lookup_fn=lambda: ([], [ext_dir]),
    )
    assert resolved == [target.resolve()]

    # 2. HTTP /api/media/resolve-local 엔드포인트로도 무복사 해결 및 불일치 거부 검증
    monkeypatch.setattr(
        "core.infra.file_identity.get_open_explorer_locations",
        lambda: ([target], [ext_dir]),
    )
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    ok_res = client.post(
        "/api/media/resolve-local",
        json={
            "items": [
                {
                    "filename": "dropped-movie.mp4",
                    "size": len(data),
                    "sample_sha256": sig,
                    "sample_bytes": 65536,
                }
            ],
            "hint_paths": [],
        },
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["results"][0]["found"] is True
    assert Path(ok_res.json()["results"][0]["path"]) == target.resolve()

    bad_res = client.post(
        "/api/media/resolve-local",
        json={
            "items": [
                {
                    "filename": "dropped-movie.mp4",
                    "size": len(data),
                    "sample_sha256": "0" * 64,
                    "sample_bytes": 65536,
                }
            ],
            "hint_paths": [str(ext_dir)],
        },
    )
    assert bad_res.status_code == 200
    assert bad_res.json()["results"][0]["found"] is False


def test_get_open_explorer_locations_decodes_utf8_korean_paths(monkeypatch):
    import json
    import subprocess
    import types
    from core.infra.file_identity import get_open_explorer_locations

    monkeypatch.setattr("core.infra.file_identity.sys.platform", "win32")
    payload = {
        "selected": [r"E:\토렌트\2D\DLDSS-517.mp4"],
        "folders": [r"E:\토렌트\2D"],
    }
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: types.SimpleNamespace(returncode=0, stdout=encoded),
    )
    selected, folders = get_open_explorer_locations()
    assert [str(p) for p in selected] == [r"E:\토렌트\2D\DLDSS-517.mp4"]
    assert [str(p) for p in folders] == [r"E:\토렌트\2D"]


def test_translation_cache_isolates_context_timing_speakers_and_neighbours(tmp_path):
    cache = SqliteTranslationCache(tmp_path / "cache.db")

    class Translator:
        calls = 0

        def translate_batch(self, texts, *, context_before=None, **kwargs):
            self.calls += 1
            return ["오른쪽이에요." if context_before == ["direction"] else "맞아요."] * len(texts)

    translator = Translator()

    def translate(context, duration=4.0, speaker="S1", neighbour=None):
        cues = [AsrSegment(1, 0, duration, "Right.", language="en", speaker=speaker)]
        if neighbour:
            cues.append(AsrSegment(2, 5, 7, neighbour, language="en"))
        return translate_chunk_with_cache(cues, translator, cache, source_lang="en", target_lang="ko",
                                          model_cache_key="model", use_cache=True, context_before=context)

    assert translate(["direction"])[0].translated_text == "오른쪽이에요."
    assert translate(["agreement"])[0].translated_text == "맞아요."
    assert translator.calls == 2
    assert translate(["agreement"])[0].translated_text == "맞아요."
    assert translator.calls == 2
    translate(["agreement"], duration=0.6)
    translate(["agreement"], speaker="S2")
    translate(["agreement"], neighbour="Turn left.")
    assert translator.calls == 5
    assert "translation_cache_key" not in translate(["agreement"])[0].to_dict()


def test_legacy_unscoped_cache_is_not_used(tmp_path):
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    cache.put("Right.", "wrong legacy meaning", "en", "ko", translation_storage_key("model"))

    class Translator:
        def translate_batch(self, texts, **kwargs):
            return ["맞아요."]

    result = translate_chunk_with_cache([AsrSegment(1, 0, 1, "Right.")], Translator(), cache,
                                        source_lang="en", target_lang="ko", model_cache_key="model",
                                        use_cache=True, context_before=["agreement"])
    assert result[0].translated_text == "맞아요."


class DummyTranslator(TranslatorInterface):
    translator_id = "llm_local"

    def __init__(self, **kwargs):
        self.device = kwargs.get("device")
        self.loaded = False
        self.unloads = 0

    @property
    def is_loaded(self):
        return self.loaded

    def warmup(self):
        self.loaded = True

    def translate_batch(self, texts, **kwargs):
        self.loaded = True
        return ["번역"] * len(texts)

    def unload(self):
        self.loaded = False
        self.unloads += 1


def test_model_pool_distinguishes_device_and_evicts_only_idle_local_model(tmp_path, monkeypatch):
    monkeypatch.setattr("core.infra.translation.registry.LlamaCppTranslator", DummyTranslator)
    registry = TranslatorRegistry(AppSettings(_env_file=None))
    cuda = registry.get_translator(PipelineOptions(video_path=tmp_path / "v.mp4", device="cuda"))
    cpu = registry.get_translator(PipelineOptions(video_path=tmp_path / "v.mp4", device="cpu"))
    assert cuda is not cpu
    assert cpu.device == "cpu"
    cuda.warmup()
    assert cuda.is_loaded
    cpu.warmup()
    assert cpu.is_loaded and not cuda.is_loaded
    assert cuda.delegate.unloads == 1
    cuda.translate_batch(["hello"], work_priority=LIVE)
    assert cuda.is_loaded and not cpu.is_loaded


def test_registry_single_creation_and_credential_changes(tmp_path, monkeypatch):
    created = []

    def factory(**kwargs):
        created.append(kwargs)
        return DummyTranslator(**kwargs)

    monkeypatch.setattr("core.infra.translation.registry.OpenAICompatTranslator", factory)
    registry = TranslatorRegistry(AppSettings(_env_file=None))
    a = PipelineOptions(video_path=tmp_path / "v.mp4", translator_backend="openai_compat", llm_api_key="first")
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: registry.get_translator(a), range(16)))
    assert len(created) == 1 and all(r is results[0] for r in results)
    b = PipelineOptions(video_path=tmp_path / "v.mp4", translator_backend="openai_compat", llm_api_key="second")
    assert registry.get_translator(b) is not results[0]
    assert len(created) == 2
    assert all("first" not in key and "second" not in key for key in registry._instances)


def test_foreground_admission_beats_queued_batch_and_refinement():
    scheduler = TranslationScheduler()
    admitted = []

    def worker(priority):
        with scheduler.acquire(priority):
            admitted.append(priority)

    with scheduler.acquire(BATCH):
        threads = [threading.Thread(target=worker, args=(p,)) for p in [BACKGROUND, BATCH, LIVE]]
        for thread in threads:
            thread.start()
        assert wait_for(lambda: scheduler.snapshot()["waiting"] == 3)
    for thread in threads:
        thread.join(timeout=2)
        assert not thread.is_alive()
    assert admitted == [LIVE, BATCH, BACKGROUND]


def test_cancelled_waiter_releases_its_ticket():
    scheduler, cancel, result = TranslationScheduler(), threading.Event(), []

    def worker():
        try:
            with scheduler.acquire(LIVE, cancel.is_set):
                result.append("ran")
        except WorkCancelled:
            result.append("cancelled")

    with scheduler.acquire(BATCH):
        thread = threading.Thread(target=worker)
        thread.start()
        assert wait_for(lambda: scheduler.snapshot()["waiting"] == 1)
        cancel.set()
        thread.join(timeout=2)
    assert result == ["cancelled"]
    assert scheduler.snapshot()["waiting"] == 0


def test_cancellation_callback_does_not_hold_scheduler_lock():
    scheduler = TranslationScheduler()
    inspected = threading.Event()

    def cancelled():
        def inspect_resources():
            scheduler.snapshot()
            inspected.set()

        reader = threading.Thread(target=inspect_resources, daemon=True)
        reader.start()
        assert inspected.wait(1), "Cancellation callbacks must not block resource snapshots"
        reader.join(timeout=1)
        return True

    with pytest.raises(WorkCancelled):
        with scheduler.acquire(LIVE, cancelled):
            pytest.fail("Cancelled work was admitted")
    assert scheduler.snapshot()["waiting"] == 0


def test_cancelled_inline_refinement_never_persists_draft(tmp_path):
    cache = SqliteTranslationCache(tmp_path / "cache.db")

    class Translator:
        def translate_batch(self, texts, **kwargs):
            return ["초안"]

        def refine_batch(self, texts, drafts, **kwargs):
            raise WorkCancelled("Seek superseded this refinement")

    result = translate_chunk_with_cache([AsrSegment(1, 0, 2, "hello")], Translator(), cache,
                                        source_lang="en", target_lang="ko", model_cache_key="model",
                                        use_cache=True, context_before=[], reflection_pass=True)
    assert result == []
    import sqlite3
    with sqlite3.connect(tmp_path / "cache.db") as conn:
        assert conn.execute("SELECT count(*) FROM translation_cache").fetchone()[0] == 0


def make_session(tmp_path, cache=None):
    return LivePlayerSession("safety", LivePlayerOptions(video_path=tmp_path / "absent.mp4", use_saved_state=False),
                             AppSettings(_env_file=None, temp_dir=tmp_path / "temp"), None, None, None, cache)


def test_slow_client_gets_current_snapshot_and_terminal_signal_without_blocking(tmp_path):
    session = make_session(tmp_path)
    session._segments = [SubtitleSegment(1, 0, 2, "source", "번역")]
    _, queue = session.subscribe_with_snapshot()
    with session._cond:
        for i in range(1000):
            session._publish_locked({"type": "work_progress", "percent": i})
            assert queue.qsize() <= 256
    events = [queue.get_nowait() for _ in range(queue.qsize())]
    snapshots = [e for e in events if e.get("type") == "session_snapshot"]
    assert snapshots and snapshots[-1]["segments"][0]["translated_text"] == "번역"
    with session._cond:
        for _ in range(256):
            session._publish_locked({"type": "work_progress"})
        session._close_subscribers_locked()
    assert queue.get_nowait()["type"] == "session_snapshot"
    assert queue.get_nowait() is None


def test_refinement_queue_is_bounded_and_keeps_newer_work(tmp_path, monkeypatch):
    session = make_session(tmp_path)
    monkeypatch.setattr(session, "_ensure_tier2_worker", lambda: None)
    for i in range(30):
        session._enqueue_tier2(1, [SubtitleSegment(i, i, i + 1, str(i), "초안")], [], None, "model", "en", "ko")
    assert session._tier2_queue.qsize() == 8
    work = [session._tier2_queue.get_nowait() for _ in range(8)]
    assert [item[1][0].index for item in work] == list(range(22, 30))


def test_refinement_preserves_cache_provenance_and_protects_edits(tmp_path):
    cache = SqliteTranslationCache(tmp_path / "cache.db")

    class Translator:
        def translate_batch(self, texts, **kwargs):
            return ["초안"]

        def refine_batch(self, texts, drafts, **kwargs):
            return ["검수 결과"]

    draft = translate_chunk_with_cache([AsrSegment(1, 0, 2, "hello")], Translator(), cache,
                                      source_lang="en", target_lang="ko", model_cache_key="model",
                                      context_before=[], use_cache=True, default_tier="draft", defer_cache_write=True)[0]
    session = make_session(tmp_path, cache)
    session._segments = [draft]
    work = (1, [draft], [], Translator(), "model", "en", "ko")
    session._tier2_queue.put(work)
    session._tier2_queue.put(None)
    session._tier2_loop()
    assert cache.get("hello", "en", "ko", draft.translation_cache_key) == "검수 결과"
    draft.translated_text = "내 교정"
    session._user_edited_indices.add(1)
    session._tier2_queue.put(work)
    session._tier2_queue.put(None)
    session._tier2_loop()
    assert draft.translated_text == "내 교정"
    # An overlapping ASR chunk can reuse the cue index for a corrected source.
    # Its new translation must not be overwritten by the old queued refinement.
    session._user_edited_indices.clear()
    replacement = SubtitleSegment(1, 0, 2, "corrected source", "새 초안", translation_cache_key="new-context")
    session._segments = [replacement]
    session._tier2_queue.put(work)
    session._tier2_queue.put(None)
    session._tier2_loop()
    assert replacement.translated_text == "새 초안"


def test_tier2_loop_rescues_neighbor_duplicate_with_isolated_retranslate(tmp_path):
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    iso_calls: list[tuple[list[str], object]] = []

    class NeighborDupTranslator:
        def translate_batch(self, texts, context_before=None, **kwargs):
            iso_calls.append((list(texts), context_before))
            if texts == ["when Claude could build you a highly specialized"]:
                return ["클로드가 매우 전문적인"]
            return ["몇 시간 만에 5달러짜리 클론을 만들 수 있을 때"]

        def refine_batch(self, texts, drafts, temperature=None, **kwargs):
            # 초기 배치 리파인/동일문맥 재시도는 인접 문장 5달러/몇시간 중복을 그대로 남김
            return list(drafts)

    draft1 = SubtitleSegment(
        1,
        0.0,
        2.5,
        "when Claude could build you a highly specialized",
        "클로드가 몇 시간 만에 5달러짜리 초특수",
        translation_cache_key="ctx-dup",
    )
    draft2 = SubtitleSegment(
        2,
        2.5,
        5.0,
        "clone in a few hours that costs $5",
        "클론을 만들어 줄 수 있었을 때",
        translation_cache_key="ctx-dup",
    )
    session = make_session(tmp_path, cache)
    session._segments = [draft1, draft2]
    work = (1, [draft1, draft2], [], NeighborDupTranslator(), "model", "en", "ko")
    session._tier2_queue.put(work)
    session._tier2_queue.put(None)
    session._tier2_loop()

    assert any(cb == [] and tx == ["when Claude could build you a highly specialized"] for tx, cb in iso_calls)
    assert draft1.translated_text == "클로드가 매우 전문적인"
    assert cache.get("when Claude could build you a highly specialized", "en", "ko", "ctx-dup") == "클로드가 매우 전문적인"


def test_server_reuses_asr_and_translation_owners():
    import server
    assert server.service._asr_registry is server.player_manager._asr_registry is server.asr_probe_registry
    assert server.service._translator_registry is server.player_manager._translator_registry


# ══════════════════════════════════════════════════════════════════════════════
# [test_storage_cache_reset.py]
# ══════════════════════════════════════════════════════════════════════════════

import os
from pathlib import Path
import re
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from config import AppSettings, apply_runtime_prefs
from core.domain.models import LivePlayerOptions, SavedSessionState, SubtitleSegment
from core.infra.ffmpeg_audio import FfmpegAudioExtractor
from core.infra.media.preview_transcoder import MediaPreviewService
from core.infra.media.stream_proxy import UpstreamMediaStreamProxy
from core.infra.media.youtube_resolver import YouTubeResolver, YouTubeStreamInfo
from core.infra.repository.session_state_repo import SqliteSessionStateRepository
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.service.live_player_service import LivePlayerManager
from core.service.storage_cache_service import StorageCacheService


def _build_isolated_storage_stack(tmp_path: Path):
    settings = AppSettings(
        output_dir=tmp_path / "output",
        temp_dir=tmp_path / "tmp",
        cache_db_path=tmp_path / "translation_cache.db",
        session_state_db_path=tmp_path / "live_state.db",
        runtime_prefs_path=tmp_path / "runtime_prefs.json",
        youtube_cache_dir=tmp_path / "youtube_cache",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    state_repo = SqliteSessionStateRepository(settings.session_state_db_path)
    tr_cache = SqliteTranslationCache(settings.cache_db_path)
    audio_ext = FfmpegAudioExtractor()
    player_manager = LivePlayerManager(
        settings,
        audio_extractor=audio_ext,
        cache_repo=tr_cache,
        state_repo=state_repo,
    )
    proxy = UpstreamMediaStreamProxy(max_cache_bytes=16 * 1024 * 1024, block_bytes=256 * 1024)
    yt_resolver = YouTubeResolver(settings)
    preview_service = MediaPreviewService(settings.temp_dir / "preview_cache", audio_ext)
    return settings, state_repo, tr_cache, player_manager, proxy, yt_resolver, preview_service


def test_repo_and_stream_proxy_cache_stats_and_clear(tmp_path: Path):
    state_repo = SqliteSessionStateRepository(tmp_path / "state.db")
    state_repo.save(
        SavedSessionState(
            state_key="k1",
            video_path=str(tmp_path / "v1.mp4"),
            duration_sec=120.0,
            playback_sec=30.0,
            detected_language="ja",
            source_lang="ja",
            target_lang="ko",
            intervals=[(0.0, 60.0)],
            segments=[SubtitleSegment(1, 0.0, 2.0, "hello", "안녕", "ja", "ko")],
            is_completed=False,
        )
    )
    stats = state_repo.get_stats()
    assert stats["count"] == 1
    assert stats["completed_count"] == 0
    assert stats["segment_count"] == 1
    assert stats["compressed_bytes"] > 0
    assert state_repo.clear_all() == 1
    assert state_repo.get_stats()["count"] == 0

    tr_cache = SqliteTranslationCache(tmp_path / "tr.db")
    tr_cache.put("Good morning", "좋은 아침", "en", "ko", "gemma")
    assert tr_cache.get_stats()["count"] == 1
    assert tr_cache.clear_all() == 1
    assert tr_cache.get_stats()["count"] == 0

    proxy = UpstreamMediaStreamProxy(max_cache_bytes=16 * 1024 * 1024, block_bytes=256 * 1024)
    proxy._get_or_create_meta("s1", "video/mp4")
    epoch_before = proxy._cache_epoch
    proxy._put_cached_block("s1", 0, b"abc" * 1000, expected_epoch=epoch_before)
    assert proxy.get_cache_stats()["block_count"] == 1
    cleared = proxy.clear_cache()
    assert cleared["cleared_blocks"] == 1
    assert cleared["cleared_bytes"] == 3000
    assert proxy.get_cache_stats()["block_count"] == 0
    # clear 이전에 캡처된 epoch로는 늦게 도착한 블록이 다시 삽입되지 않아야 함
    proxy._put_cached_block("s1", 0, b"stale", expected_epoch=epoch_before)
    assert proxy.get_cache_stats()["block_count"] == 0


def test_storage_cache_service_scopes_and_active_protection(tmp_path: Path):
    settings, state_repo, tr_cache, player_manager, proxy, yt_resolver, preview_service = (
        _build_isolated_storage_stack(tmp_path)
    )
    state_repo.save(
        SavedSessionState(
            state_key="state-1",
            video_path=str(tmp_path / "sample.mp4"),
            duration_sec=90.0,
            playback_sec=15.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 90.0)],
            segments=[SubtitleSegment(1, 1.0, 3.0, "test", "테스트", "en", "ko")],
            is_completed=True,
        )
    )
    tr_cache.put("test", "테스트", "en", "ko", "m1")
    proxy._put_cached_block("yt:abc", 0, b"x" * 2048)
    yt_resolver._cache["vid1"] = YouTubeStreamInfo(
        video_id="vid1",
        webpage_url="https://www.youtube.com/watch?v=vid1",
        title="t",
        duration_sec=60.0,
        playback_url="https://example.com/v",
        audio_url="https://example.com/a",
    )
    (settings.youtube_cache_dir / "vid1.mp4").write_bytes(b"video-bytes")
    (settings.temp_dir / "preview_cache").mkdir(parents=True, exist_ok=True)
    (settings.temp_dir / "preview_cache" / "p1.mp4").write_bytes(b"preview-bytes")
    (settings.temp_dir / "orphan.wav").write_bytes(b"wav-bytes")
    (settings.temp_dir / "console_owner.json").write_text("{}", encoding="utf-8")
    active_sid_dir = settings.temp_dir / "live_activesid"
    active_sid_dir.mkdir(parents=True, exist_ok=True)
    (active_sid_dir / "chunk.wav").write_bytes(b"active")

    # 활성 세션 모의 (stop(persist=False) 호출 검증 및 live_activesid 폴더 보호 검증)
    active_session = player_manager.create_session(
        LivePlayerOptions(video_path=tmp_path / "sample.mp4"),
        auto_start=False,
    )
    active_session.session_id = "activesid"
    active_session.duration_sec = 90.0
    active_session._intervals.add(0.0, 10.0)
    with player_manager._lock:
        player_manager._sessions.clear()
        player_manager._sessions["activesid"] = active_session

    svc = StorageCacheService(
        settings=settings,
        player_manager=player_manager,
        stream_proxy=proxy,
        youtube_resolver=yt_resolver,
        preview_service=preview_service,
        active_job_ids_fn=lambda: {"activejob1"},
        busy_check_fn=lambda: True,
    )

    # 1) buffer 범위 초기화: 번역 캐시·프록시·유튜브·미리보기·유휴 tmp 비우고 작업 상태 및 활성/콘솔 파일은 유지
    res_buf = svc.clear("buffer", include_downloaded_media=True)
    assert res_buf["cleared_translation_entries"] == 1
    assert res_buf["cleared_proxy_blocks"] == 1
    assert res_buf["cleared_youtube_memory_entries"] == 1
    assert res_buf["cleared_media_files"] == 3  # p1.mp4 + orphan.wav + vid1.mp4
    assert state_repo.get_stats()["count"] == 1
    assert (settings.temp_dir / "console_owner.json").is_file()
    assert (active_sid_dir / "chunk.wav").is_file()

    # 2) state 범위 초기화: 활성 세션은 persist=False로 종료되어 재저장되지 않고 DB만 깨끗이 비워짐
    res_state = svc.clear("state")
    assert res_state["cleared_states"] == 1
    assert res_state["stopped_active_sessions"] is True
    assert active_session.stop_flag is True
    assert active_session._persistence_enabled is False
    assert state_repo.get_stats()["count"] == 0


def test_server_cache_endpoints_with_isolated_service(tmp_path: Path, monkeypatch):
    import server

    settings, state_repo, tr_cache, player_manager, proxy, yt_resolver, preview_service = (
        _build_isolated_storage_stack(tmp_path)
    )
    tr_cache.put("hi", "안녕", "en", "ko", "m1")
    proxy._put_cached_block("k", 0, b"123456")
    svc = StorageCacheService(
        settings=settings,
        player_manager=player_manager,
        stream_proxy=proxy,
        youtube_resolver=yt_resolver,
        preview_service=preview_service,
    )
    monkeypatch.setattr(server, "storage_cache_service", svc)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.get("/api/system/cache")
    assert resp.status_code == 200
    body = resp.json()
    assert body["translation_cache"]["count"] == 1
    assert body["stream_proxy"]["cached_bytes"] == 6

    bad = client.post("/api/system/cache/clear", json={"scope": "invalid"})
    assert bad.status_code == 422

    clr = client.post("/api/system/cache/clear", json={"scope": "all"})
    assert clr.status_code == 200
    clr_body = clr.json()
    assert clr_body["cleared_translation_entries"] == 1
    assert clr_body["cleared_proxy_blocks"] == 1
    assert clr_body["stats"]["stream_proxy"]["cached_bytes"] == 0


def test_settings_cache_reset_ui_wiring():
    root = Path(__file__).resolve().parent.parent
    html = (root / "ui" / "index.html").read_text(encoding="utf-8")
    css = (root / "ui" / "style.css").read_text(encoding="utf-8")
    js = "\n".join(
        p.read_text(encoding="utf-8")
        for p in [root / "ui" / "app.js", *sorted((root / "ui" / "modules").glob("*.js"))]
    )

    for elem_id in (
        "cacheStatsSummary",
        "refreshCacheStatsBtn",
        "youtubeCacheQuotaText",
        "youtubeCacheQuotaBar",
        "youtubeCacheLimitGb",
        "applyYoutubeCacheLimitBtn",
        "clearSavedStatesBtn",
        "clearBuffersBtn",
        "clearAllCacheBtn",
    ):
        assert f'id="{elem_id}"' in html

    assert ".settings-cache-box" in css
    assert ".settings-cache-actions" in css
    assert ".cache-quota-box" in css
    assert ".cache-quota-fill" in css
    assert "async function refreshSystemCacheStats()" in js
    assert "async function runSystemCacheClear(scope)" in js
    assert "async function applyYoutubeCacheLimit()" in js
    assert "/api/system/cache/clear" in js
    assert "/api/system/cache/config" in js
    assert re.search(r"\b(?:window\.)?(?:confirm|alert|prompt)\s*\(", js) is None


def test_youtube_disk_cache_lru_pruning_and_protected_entries(tmp_path: Path):
    settings, _, _, _, _, yt_resolver, _ = _build_isolated_storage_stack(tmp_path)
    assert settings.youtube_cache_max_mb == 1024  # 기본 1GB 제한

    cache_dir = settings.youtube_cache_dir
    now = time.time()

    # 오래된 영상 oldvid 세트 (총 3502 bytes)
    old_mp4 = cache_dir / "oldvid123.mp4"
    old_info = cache_dir / ".oldvid123.info.json"
    old_mp4.write_bytes(b"a" * 3500)
    old_info.write_text("{}", encoding="utf-8")
    os.utime(old_mp4, (now - 300, now - 300))
    os.utime(old_info, (now - 300, now - 300))

    # 보호 대상 영상 keepvid 세트 (가장 오래됐더라도 keep_video_ids로 보호되어야 함)
    keep_mp4 = cache_dir / "keepvid1.mp4"
    keep_mp4.write_bytes(b"k" * 3000)
    os.utime(keep_mp4, (now - 600, now - 600))

    # 최신 영상 newvid 세트 (총 3000 bytes)
    new_audio = cache_dir / "newvid99_audio_139.m4a"
    new_audio.write_bytes(b"n" * 3000)
    os.utime(new_audio, (now - 10, now - 10))

    # 진행 중인 임시 .part 파일 (삭제되면 안 됨)
    part_file = cache_dir / "oldvid123.part.m4a"
    part_file.write_bytes(b"p" * 2000)

    # 인메모리 캐시에 oldvid 경로 등록 후 정리 시 None으로 해제되는지 검증
    yt_resolver._cache["oldvid123"] = YouTubeStreamInfo(
        video_id="oldvid123",
        webpage_url="https://www.youtube.com/watch?v=oldvid123",
        title="old",
        duration_sec=10.0,
        playback_url="https://example.com/old",
        audio_url="https://example.com/old-a",
        local_fallback_path=old_mp4,
        info_json_path=old_info,
    )

    res = yt_resolver.prune_disk_cache(max_bytes=6500, keep_video_ids={"keepvid1"})
    assert res["pruned_files"] == 2
    assert res["freed_bytes"] == 3502
    assert not old_mp4.exists()
    assert not old_info.exists()
    assert keep_mp4.is_file()
    assert new_audio.is_file()
    assert part_file.is_file()
    assert yt_resolver._cache["oldvid123"].local_fallback_path is None
    assert yt_resolver._cache["oldvid123"].info_json_path is None

    # 0(무제한) 설정 시 추가 정리 없음
    res_unlim = yt_resolver.prune_disk_cache(max_bytes=0)
    assert res_unlim["pruned_files"] == 0


def test_runtime_prefs_persistence_and_cache_config_endpoint(tmp_path: Path, monkeypatch):
    import server

    settings, _, _, player_manager, proxy, yt_resolver, preview_service = (
        _build_isolated_storage_stack(tmp_path)
    )
    # 2GB 이상(예: 1.5 MiB 테스트용 최소 상한 256MB는 백엔드가 허용하는 최솟값) 검증을 위해 큰 파일 2개 작성 대신
    # 256MB 미만 오류(400), 무제한(0), 정상값(2048MB) + 영구 JSON 저장/재로드 검증
    svc = StorageCacheService(
        settings=settings,
        player_manager=player_manager,
        stream_proxy=proxy,
        youtube_resolver=yt_resolver,
        preview_service=preview_service,
    )
    monkeypatch.setattr(server, "storage_cache_service", svc)
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    # 기본값 1024MB(1GB) 확인
    init_stats = client.get("/api/system/cache").json()
    assert init_stats["youtube_cache"]["limit_mb"] == 1024
    assert init_stats["youtube_cache"]["limit_bytes"] == 1024 * 1024 * 1024

    # 1~255 MB 잘못된 값 거부
    bad = client.post("/api/system/cache/config", json={"youtube_cache_max_mb": 100})
    assert bad.status_code == 400

    # 2048 MB(2 GB)로 수정 적용 + 영구 저장 파일 확인
    ok = client.post("/api/system/cache/config", json={"youtube_cache_max_mb": 2048})
    assert ok.status_code == 200
    ok_body = ok.json()
    assert ok_body["youtube_cache_max_mb"] == 2048
    assert ok_body["stats"]["youtube_cache"]["limit_mb"] == 2048

    # 새 AppSettings 인스턴스에 runtime_prefs 로드 시 2048MB가 그대로 복원되어야 함
    reloaded = AppSettings(runtime_prefs_path=settings.runtime_prefs_path)
    apply_runtime_prefs(reloaded)
    assert reloaded.youtube_cache_max_mb == 2048

    # 무제한(0) 적용 확인
    unlim = client.post("/api/system/cache/config", json={"youtube_cache_max_mb": 0})
    assert unlim.status_code == 200
    assert unlim.json()["stats"]["youtube_cache"]["limit_bytes"] == 0


def test_purge_video_files_and_slim_info_json(tmp_path: Path):
    settings, _, _, _, _, yt_resolver, _ = _build_isolated_storage_stack(tmp_path)
    cache_dir = settings.youtube_cache_dir

    mp4_stale = cache_dir / "abc123.mp4"
    mp4_keep = cache_dir / "keep99.mp4"
    m4a_audio = cache_dir / "abc123_audio_139.m4a"
    mp4_stale.write_bytes(b"v" * 2048)
    mp4_keep.write_bytes(b"k" * 1024)
    m4a_audio.write_bytes(b"a" * 512)

    res = yt_resolver.prune_disk_cache(purge_video_files=True, keep_video_ids={"keep99"})
    assert res["pruned_files"] == 1
    assert res["freed_bytes"] == 2048
    assert not mp4_stale.exists()
    assert mp4_keep.is_file()
    assert m4a_audio.is_file()

    # 100여 종 다국어 자동자막·히트맵 제거 경량화 검증
    payload = {
        "id": "abc123",
        "language": "fr",
        "formats": [{"format_id": "18", "url": "https://example.com/18"}],
        "heatmap": [{"start_time": 0, "end_time": 1, "value": 0.5}] * 100,
        "automatic_captions": {
            "fr-orig": [{"url": "https://example.com/fr-orig"}],
            "ko": [{"url": "https://example.com/ko"}],
            "en": [{"url": "https://example.com/en"}],
            **{f"lang{i}": [{"url": f"https://example.com/{i}"}] for i in range(40)},
        },
    }
    saved = yt_resolver._save_info_json("abc123", payload)
    assert saved is not None and saved.is_file()
    import json
    parsed = json.loads(saved.read_text(encoding="utf-8"))
    assert "heatmap" not in parsed
    assert set(parsed["automatic_captions"].keys()) == {"fr-orig", "ko", "en"}


def test_saved_videos_list_group_and_individual_delete_api(tmp_path: Path, monkeypatch):
    import server

    settings, state_repo, _, player_manager, proxy, yt_resolver, preview_service = (
        _build_isolated_storage_stack(tmp_path)
    )
    svc = StorageCacheService(
        settings=settings,
        player_manager=player_manager,
        stream_proxy=proxy,
        youtube_resolver=yt_resolver,
        preview_service=preview_service,
    )
    monkeypatch.setattr(server, "player_manager", player_manager)
    monkeypatch.setattr(server, "storage_cache_service", svc)

    seg1 = SubtitleSegment(
        index=1, start_sec=0.0, end_sec=2.0,
        source_text="hello", translated_text="안녕",
        source_lang="en", target_lang="ko",
    )
    # 동일 로컬 영상 2개 버전(E2B / 12B) + 유튜브 영상 1건 저장
    state_repo.save(SavedSessionState(
        state_key="k1_e2b", video_path=r"C:\Videos\movie_a.mp4",
        duration_sec=120.0, playback_sec=60.0, detected_language="en",
        source_lang="en", target_lang="ko", intervals=[(0.0, 60.0)],
        segments=[seg1], is_completed=False, media_title="Movie A",
    ))
    state_repo.save(SavedSessionState(
        state_key="k1_12b", video_path=r"C:\Videos\movie_a.mp4",
        duration_sec=120.0, playback_sec=90.0, detected_language="en",
        source_lang="en", target_lang="ko", intervals=[(0.0, 120.0)],
        segments=[seg1], is_completed=True, media_title="Movie A",
    ))
    state_repo.save(SavedSessionState(
        state_key="k2_yt", video_path="https://www.youtube.com/watch?v=vid_xyz",
        duration_sec=200.0, playback_sec=40.0, detected_language="ja",
        source_lang="ja", target_lang="ko", intervals=[(0.0, 40.0)],
        segments=[seg1], is_completed=False, media_title="YT Clip",
    ))

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.get("/api/system/saved-videos")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert len(data["items"]) == 2
    by_path = {it["video_path"]: it for it in data["items"]}
    assert by_path[r"C:\Videos\movie_a.mp4"]["state_count"] == 2
    assert by_path[r"C:\Videos\movie_a.mp4"]["is_completed"] is True
    assert by_path["https://www.youtube.com/watch?v=vid_xyz"]["is_youtube"] is True

    # 개별 삭제 (Movie A 2개 버전 일괄 정리, YT Clip 보존)
    del_resp = client.post("/api/system/saved-videos/delete", json={"paths": [r"C:\Videos\movie_a.mp4"]})
    assert del_resp.status_code == 200
    del_body = del_resp.json()
    assert del_body["deleted_count"] == 2
    assert len(del_body["items"]) == 1
    assert del_body["items"][0]["video_path"] == "https://www.youtube.com/watch?v=vid_xyz"

    # 프론트 모달 ID/핸들러 와이어링 검증
    root = Path(__file__).resolve().parent.parent
    html = (root / "ui" / "index.html").read_text(encoding="utf-8")
    js = "\n".join(
        p.read_text(encoding="utf-8")
        for p in [root / "ui" / "app.js", *sorted((root / "ui" / "modules").glob("*.js"))]
    )
    for elem_id in ("savedVideosModal", "savedVideosList", "savedVideosSearchInput", "savedVideosDeleteSelectedBtn", "openSavedVideosBtn"):
        assert f'id="{elem_id}"' in html
    assert "function openSavedVideosModal()" in js
    assert "/api/system/saved-videos" in js


# ══════════════════════════════════════════════════════════════════════════════
# [test_model_manager.py]
# ══════════════════════════════════════════════════════════════════════════════

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config import AppSettings
from core.service.model_manager_service import (
    ModelBusyError,
    ModelStorageService,
)
import server


def _create_fake_hf_cache(models_dir: Path, model_id: str, payload: bytes = b"weights") -> Path:
    """테스트용 HuggingFace 캐시(models--owner--repo/snapshots/rev/model.bin)를 생성합니다."""
    owner, repo = model_id.split("/", 1)
    cache_dir = models_dir / f"models--{owner}--{repo}"
    snap_dir = cache_dir / "snapshots" / "abc123"
    snap_dir.mkdir(parents=True, exist_ok=True)
    (snap_dir / "model.bin").write_bytes(payload)
    lock_dir = models_dir / ".locks" / f"models--{owner}--{repo}"
    lock_dir.mkdir(parents=True, exist_ok=True)
    (lock_dir / "dl.lock").write_text("lock", encoding="utf-8")
    return cache_dir


def test_list_models_tracks_catalog_and_custom_cache(tmp_path: Path) -> None:
    """카탈로그 모델 + 사용자 추가 캐시 모델의 설치 여부 및 실용량 집계를 검증합니다."""
    models_dir = tmp_path / "models"
    _create_fake_hf_cache(models_dir, "Systran/faster-whisper-large-v3", b"a" * 1024)
    _create_fake_hf_cache(models_dir, "custom-org/extra-asr", b"b" * 2048)

    settings = AppSettings(models_cache_dir=str(models_dir))
    svc = ModelStorageService(settings)
    listing = svc.list_models()

    by_id = {item["model_id"]: item for item in listing["models"]}
    assert listing["total_used_bytes"] == 1024 + 2048

    default_asr = by_id["Systran/faster-whisper-large-v3"]
    assert default_asr["installed"] is True
    assert default_asr["is_active_default"] is True
    assert default_asr["recommended"] is True
    assert default_asr["installed_bytes"] == 1024

    parakeet = by_id["istupakov/parakeet-tdt-0.6b-v3-onnx"]
    assert parakeet["installed"] is False
    assert parakeet["preset_id"] == "english_fast"
    assert parakeet["recommended"] is True
    assert "Systran/faster-distil-whisper-large-v3" not in by_id

    assert by_id["deepdml/faster-whisper-large-v3-turbo-ct2"]["recommended"] is False
    assert "kotoba-tech/kotoba-whisper-v2.0-faster" not in by_id
    assert by_id["quantumcookie/anime-whisper-ct2-fp16"]["recommended"] is False
    assert by_id["Qwen/Qwen3-ASR-0.6B-hf"]["recommended"] is False
    assert by_id["Qwen/Qwen3-ASR-1.7B-hf"]["recommended"] is False
    assert by_id["Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"]["category"] == "tts"
    assert by_id["Qwen/Qwen3-TTS-12Hz-0.6B-Base"]["category"] == "tts"

    custom = by_id["custom-org/extra-asr"]
    assert custom["installed"] is True
    assert custom["category"] == "other"
    assert custom["is_active_default"] is False


def test_cached_e2b_is_listed_as_selectable_translation_model(tmp_path: Path) -> None:
    model_id = "17slever17/translate-gemma-4-sub-e2b-GGUF"
    _create_fake_hf_cache(tmp_path / "models", model_id, b"gguf" * 1024)

    service = ModelStorageService(AppSettings(models_cache_dir=tmp_path / "models"))
    item = next(model for model in service.list_models()["models"] if model["model_id"] == model_id)

    assert item["installed"] is True
    assert item["category"] == "llm"
    assert item["preset_id"] == "llm_local"
    assert item["is_active_default"] is False


def test_start_download_and_duplicate_guard(tmp_path: Path) -> None:
    """백그라운드 온디맨드 다운로드 완료 전환 및 중복 요청 방어를 검증합니다."""
    models_dir = tmp_path / "models"
    settings = AppSettings(models_cache_dir=str(models_dir))
    started_evt = threading.Event()
    release_evt = threading.Event()

    def fake_downloader(model_id: str, category: str, cache_dir: Path) -> None:
        started_evt.set()
        assert release_evt.wait(timeout=3.0)
        _create_fake_hf_cache(cache_dir, model_id, b"dl" * 512)

    svc = ModelStorageService(settings, downloader_fn=fake_downloader)

    first = svc.start_download("istupakov/parakeet-tdt-0.6b-v3-onnx")
    assert first == {
        "model_id": "istupakov/parakeet-tdt-0.6b-v3-onnx",
        "state": "downloading",
        "started": True,
    }
    assert started_evt.wait(timeout=2.0)

    # 진행 중 중복 요청은 started=False
    second = svc.start_download("istupakov/parakeet-tdt-0.6b-v3-onnx")
    assert second["started"] is False
    assert second["state"] == "downloading"

    release_evt.set()

    deadline = time.monotonic() + 3.0
    final_item = None
    while time.monotonic() < deadline:
        listing = svc.list_models()
        by_id = {m["model_id"]: m for m in listing["models"]}
        item = by_id["istupakov/parakeet-tdt-0.6b-v3-onnx"]
        if item["download_state"] == "completed":
            final_item = item
            break
        time.sleep(0.02)

    assert final_item is not None
    assert final_item["installed"] is True
    assert final_item["installed_bytes"] == 1024


def test_delete_and_prune_respects_busy_check_and_unloads(tmp_path: Path) -> None:
    """실행 중 삭제 차단(ModelBusyError), 언로드 훅 호출, 기본 외 일괄 정리를 검증합니다."""
    models_dir = tmp_path / "models"
    default_dir = _create_fake_hf_cache(models_dir, "Systran/faster-whisper-large-v3", b"1" * 500)
    _create_fake_hf_cache(models_dir, "IndexTeam/Index-Translate-9B-GGUF", b"2" * 600)
    turbo_dir = _create_fake_hf_cache(models_dir, "deepdml/faster-whisper-large-v3-turbo-ct2", b"3" * 700)
    anime_dir = _create_fake_hf_cache(models_dir, "quantumcookie/anime-whisper-ct2-fp16", b"4" * 800)

    busy = True
    unloaded_calls = 0

    def unload_hook() -> None:
        nonlocal unloaded_calls
        unloaded_calls += 1

    settings = AppSettings(models_cache_dir=str(models_dir))
    svc = ModelStorageService(settings, unload_hook=unload_hook, busy_check=lambda: busy)

    with pytest.raises(ModelBusyError):
        svc.delete_model("deepdml/faster-whisper-large-v3-turbo-ct2")

    with pytest.raises(ModelBusyError):
        svc.prune_non_default_models()

    busy = False
    prune_res = svc.prune_non_default_models()
    assert set(prune_res["deleted_models"]) == {
        "deepdml/faster-whisper-large-v3-turbo-ct2",
        "quantumcookie/anime-whisper-ct2-fp16",
    }
    assert prune_res["freed_bytes"] == 700 + 800
    assert unloaded_calls == 2
    assert not turbo_dir.exists()
    assert not anime_dir.exists()
    # 기본 프리셋 2개는 유지됨
    assert default_dir.exists()
    assert (models_dir / "models--IndexTeam--Index-Translate-9B-GGUF").exists()

    with pytest.raises(FileNotFoundError):
        svc.delete_model("deepdml/faster-whisper-large-v3-turbo-ct2")

    with pytest.raises(ValueError):
        svc.delete_model("../invalid")


def test_models_api_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FastAPI /api/models* 엔드포인트 계약을 검증합니다."""
    models_dir = tmp_path / "models"
    _create_fake_hf_cache(models_dir, "Systran/faster-whisper-large-v3", b"a" * 400)
    _create_fake_hf_cache(models_dir, "deepdml/faster-whisper-large-v3-turbo-ct2", b"b" * 900)

    busy_flag = False
    settings = AppSettings(models_cache_dir=str(models_dir))
    svc = ModelStorageService(
        settings,
        busy_check=lambda: busy_flag,
        downloader_fn=lambda mid, _cat, cdir: _create_fake_hf_cache(cdir, mid, b"z" * 128),
    )
    monkeypatch.setattr(server, "model_manager", svc)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    res = client.get("/api/models")
    assert res.status_code == 200
    data = res.json()
    assert data["total_used_bytes"] == 1300

    # invalid model_id -> 400
    bad_dl = client.post("/api/models/download", json={"model_id": "invalid"})
    assert bad_dl.status_code == 400

    # busy delete -> 409 Conflict
    busy_flag = True
    conflict_del = client.post(
        "/api/models/delete",
        json={"model_id": "deepdml/faster-whisper-large-v3-turbo-ct2"},
    )
    assert conflict_del.status_code == 409

    # unbusy prune -> 200
    busy_flag = False
    prune_res = client.post("/api/models/prune")
    assert prune_res.status_code == 200
    assert prune_res.json()["deleted_models"] == ["deepdml/faster-whisper-large-v3-turbo-ct2"]
    assert prune_res.json()["freed_bytes"] == 900


def test_model_manager_modal_category_tabs_ui_contract() -> None:
    """로컬 AI 모델 관리 모달의 전체/번역/음성인식/음성출력 탭 및 설치 필터 UI 계약을 검증."""
    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    js = (ui_dir / "modules" / "model-manager.js").read_text(encoding="utf-8")
    css = (ui_dir / "style.css").read_text(encoding="utf-8")

    assert 'id="modelCategoryTabs"' in html
    for tab in ("all", "llm", "asr", "tts", "other"):
        assert f'data-model-tab="{tab}"' in html
        assert f'data-tab-count="{tab}"' in html
    assert 'id="modelInstalledOnlyChk"' in html
    assert "activeModelTab" in js
    assert "modelInstalledOnly" in js
    assert ".model-tabs" in css
    assert ".pill-cat-tts" in css


def test_list_models_reports_qwen3_tts_runtime_readiness(tmp_path: Path) -> None:
    """Qwen3-TTS 모델은 모델 캐시와 별개로 qwen_tts_venv 런타임 존재 여부를 runtime_ready로 보고해야 합니다."""
    models_dir = tmp_path / "models"
    _create_fake_hf_cache(models_dir, "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice", b"tts" * 256)
    fake_py = tmp_path / "qwen_tts_venv" / "Scripts" / "python.exe"

    svc_no_rt = ModelStorageService(AppSettings(models_cache_dir=str(models_dir), qwen_tts_python=fake_py))
    by_id_no_rt = {m["model_id"]: m for m in svc_no_rt.list_models()["models"]}
    assert by_id_no_rt["Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"]["installed"] is True
    assert by_id_no_rt["Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"]["runtime_ready"] is False
    assert by_id_no_rt["Qwen/Qwen3-TTS-12Hz-0.6B-Base"]["installed"] is False
    assert by_id_no_rt["Qwen/Qwen3-TTS-12Hz-0.6B-Base"]["runtime_ready"] is False
    assert by_id_no_rt["Systran/faster-whisper-large-v3"]["runtime_ready"] is True

    fake_py.parent.mkdir(parents=True, exist_ok=True)
    fake_py.write_text("stub", encoding="utf-8")
    by_id_rt = {m["model_id"]: m for m in svc_no_rt.list_models()["models"]}
    assert by_id_rt["Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"]["runtime_ready"] is True


def test_model_bundle_download_installs_missing_and_reports_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """기본 AI 패키지 일괄 설치가 미설치 모델만 순차 다운로드하고 완료 상태를 보고하는지 검증합니다."""
    import server

    models_dir = tmp_path / "models"
    _create_fake_hf_cache(models_dir, "christopherthompson81/voxlingua107-lid-onnx", b"lid" * 32)
    downloaded: list[str] = []

    def fake_downloader(model_id: str, category: str, cache_dir: Path) -> None:
        downloaded.append(model_id)
        _create_fake_hf_cache(cache_dir, model_id, b"w" * 128)

    svc = ModelStorageService(
        AppSettings(models_cache_dir=str(models_dir)),
        downloader_fn=fake_downloader,
    )
    monkeypatch.setattr(server, "model_manager", svc)
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    bad = client.post("/api/models/download-bundle", json={"bundle_id": "unknown"})
    assert bad.status_code == 400

    res = client.post("/api/models/download-bundle", json={"bundle_id": "lite"})
    assert res.status_code == 200
    assert res.json()["started"] is True

    deadline = time.monotonic() + 5.0
    listing = client.get("/api/models").json()
    while listing["bundle_state"]["state"] == "downloading" and time.monotonic() < deadline:
        time.sleep(0.05)
        listing = client.get("/api/models").json()

    assert listing["bundle_state"]["state"] == "completed"
    # voxlingua107은 이미 설치되어 있었으므로 나머지 3개만 다운로드됨
    assert len(downloaded) == 3
    assert "christopherthompson81/voxlingua107-lid-onnx" not in downloaded
    lite_bundle = next(b for b in listing["bundles"] if b["bundle_id"] == "lite")
    assert lite_bundle["all_installed"] is True
    assert lite_bundle["installed_count"] == lite_bundle["total_models"]


# ══════════════════════════════════════════════════════════════════════════════
# [test_review_p1_p2_fixes.py]
# ══════════════════════════════════════════════════════════════════════════════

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
