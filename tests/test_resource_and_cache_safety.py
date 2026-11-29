"""Regressions for wrong media, context reuse, competing models and slow clients."""
from __future__ import annotations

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
