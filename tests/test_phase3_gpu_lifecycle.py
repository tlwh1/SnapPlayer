"""Phase 3 검증: 유휴 GPU VRAM 자동 회수(Idle TTL) · LLM 지연 기동(Lazy Spawn) · 라우터 회귀 테스트."""

from __future__ import annotations

from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from config import AppSettings
from core.domain.interfaces import AsrEngineInterface, AudioExtractorInterface, TranslatorInterface
from core.domain.models import AsrSegment, LivePlayerOptions, MediaInfo
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.registry import TranslatorRegistry
from core.infra.translation.scheduling import ScheduledTranslator, TranslationScheduler
from core.service.gpu_idle_reclaimer import GpuIdleReclaimer
from core.service.live_player_service import LivePlayerSession


class _FakeClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = float(initial)

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> float:
        self.now += float(delta)
        return self.now


class _DummySched:
    def __init__(self, *, active: bool = False, waiting: int = 0, last_activity_at: float = 1000.0) -> None:
        self._active = active
        self._waiting = waiting
        self._last = last_activity_at

    def snapshot(self) -> dict:
        return {
            "active": self._active,
            "waiting": self._waiting,
            "last_activity_at": self._last,
        }


class _DummyTranslator:
    def __init__(self, scheduler, *, model_name: str = "IndexTeam/Index-Translate-9B-GGUF", group_size: int = 4, parallel_groups: int = 6) -> None:
        self.scheduler = scheduler
        self._model_name = model_name
        self._group_size = group_size
        self._parallel_groups = parallel_groups
        self.is_loaded = True
        self.unload_calls = 0

    def unload(self) -> None:
        self.unload_calls += 1
        self.is_loaded = False


def test_gpu_idle_reclaimer_evicts_aux_then_primary_after_ttl() -> None:
    clock = _FakeClock(1000.0)
    main_sched = _DummySched(last_activity_at=1000.0)
    sidecar_sched = _DummySched(last_activity_at=1000.0)
    main_tr = _DummyTranslator(main_sched)
    sidecar_tr = _DummyTranslator(
        sidecar_sched,
        model_name="unsloth/Qwen3-4B-Instruct-2507-GGUF",
        group_size=1,
        parallel_groups=1,
    )
    tr_registry = SimpleNamespace(
        scheduler=main_sched,
        _sidecar_scheduler=sidecar_sched,
        get_loaded_instances=lambda: [main_tr, sidecar_tr],
    )

    class _FakeAsr:
        def __init__(self, engine_id: str, has_model: bool = True) -> None:
            self.engine_id = engine_id
            self._model = object() if has_model else None
            self.unload_calls = 0

        def unload(self) -> None:
            self.unload_calls += 1
            self._model = None

    cuda_asr = _FakeAsr("faster_whisper", has_model=True)
    parakeet_asr = _FakeAsr("parakeet_onnx", has_model=True)
    asr_registry = SimpleNamespace(get_loaded_instances=lambda: [cuda_asr, parakeet_asr])

    class _FakeVocalReg:
        def __init__(self) -> None:
            self.loaded = True
            self.unload_calls = 0

        def has_loaded_models(self) -> bool:
            return self.loaded

        def unload_all(self) -> None:
            self.unload_calls += 1
            self.loaded = False

    vocal_reg = _FakeVocalReg()
    vocal_svc = SimpleNamespace(
        has_active_jobs=lambda: False,
        last_activity_monotonic=lambda: 1000.0,
    )

    class _FakeTtsReg:
        def __init__(self) -> None:
            self.loaded = True
            self.unload_calls = 0

        def has_gpu_loaded(self) -> bool:
            return self.loaded

        def unload_gpu(self) -> None:
            self.unload_calls += 1
            self.loaded = False

    tts_reg = _FakeTtsReg()
    tts_svc = SimpleNamespace(
        has_active_gpu_work=lambda: False,
        last_gpu_activity_monotonic=lambda: 1000.0,
    )
    player_mgr = SimpleNamespace(
        should_keep_gpu_warm=lambda: False,
        last_activity_monotonic=lambda: 1000.0,
    )

    reclaimer = GpuIdleReclaimer(
        translator_registry=tr_registry,
        asr_registry=asr_registry,
        tts_registry=tts_reg,
        tts_service=tts_svc,
        vocal_separator_registry=vocal_reg,
        vocal_separation_service=vocal_svc,
        player_manager=player_mgr,
        busy_check=lambda: False,
        primary_ttl_sec=180.0,
        aux_ttl_sec=60.0,
        clock=clock,
    )

    with patch("core.service.gpu_idle_reclaimer.release_cuda_memory") as rel_mock:
        assert reclaimer.sweep_once() == []
        assert rel_mock.call_count == 0

        clock.advance(65.0)
        reclaimed_aux = reclaimer.sweep_once()
        assert set(reclaimed_aux) == {"vocal_separator", "sidecar"}
        assert vocal_reg.unload_calls == 1
        assert sidecar_tr.unload_calls == 1
        assert main_tr.unload_calls == 0
        assert cuda_asr.unload_calls == 0
        assert tts_reg.unload_calls == 0
        assert rel_mock.call_count == 1

        clock.advance(120.0)
        reclaimed_pri = reclaimer.sweep_once()
        assert set(reclaimed_pri) == {"translator", "asr", "tts_gpu"}
        assert main_tr.unload_calls == 1
        assert cuda_asr.unload_calls == 1
        assert parakeet_asr.unload_calls == 0  # ONNX CPU 모델은 건드리지 않음
        assert tts_reg.unload_calls == 1
        assert rel_mock.call_count == 2

        # 모두 해제된 뒤 추가 sweep은 GPU 해제 호출을 반복하지 않아야 함
        assert reclaimer.sweep_once() == []
        assert rel_mock.call_count == 2


def test_gpu_idle_reclaimer_respects_active_locks_and_zero_ttl() -> None:
    clock = _FakeClock(2000.0)
    main_sched = _DummySched(last_activity_at=1000.0)
    sidecar_sched = _DummySched(last_activity_at=1000.0)
    main_tr = _DummyTranslator(main_sched)
    tr_registry = SimpleNamespace(
        scheduler=main_sched,
        _sidecar_scheduler=sidecar_sched,
        get_loaded_instances=lambda: [main_tr],
    )
    tts_reg = SimpleNamespace(has_gpu_loaded=lambda: True, unload_gpu=lambda: None)
    tts_svc = SimpleNamespace(has_active_gpu_work=lambda: True, last_gpu_activity_monotonic=lambda: 1000.0)
    reclaimer_busy = GpuIdleReclaimer(
        translator_registry=tr_registry,
        asr_registry=SimpleNamespace(get_loaded_instances=lambda: []),
        tts_registry=tts_reg,
        tts_service=tts_svc,
        player_manager=SimpleNamespace(should_keep_gpu_warm=lambda: True, last_activity_monotonic=lambda: 1000.0),
        busy_check=lambda: True,
        primary_ttl_sec=60.0,
        aux_ttl_sec=30.0,
        clock=clock,
    )
    assert reclaimer_busy.sweep_once() == []
    assert main_tr.unload_calls == 0

    reclaimer_disabled = GpuIdleReclaimer(
        translator_registry=tr_registry,
        asr_registry=SimpleNamespace(get_loaded_instances=lambda: []),
        busy_check=lambda: False,
        primary_ttl_sec=0.0,
        aux_ttl_sec=0.0,
        clock=clock,
    )
    assert reclaimer_disabled.sweep_once() == []
    assert main_tr.unload_calls == 0


def test_translation_scheduler_records_last_activity_at() -> None:
    sched = TranslationScheduler()
    t0 = sched.snapshot()["last_activity_at"]
    time.sleep(0.01)
    with sched.acquire():
        assert sched.snapshot()["active"] is True
    t1 = sched.snapshot()["last_activity_at"]
    assert t1 >= t0
    assert sched.snapshot()["active"] is False


def _run_lazy_warmup_probe(
    tmp_path: Path,
    *,
    source_lang: str,
    target_lang: str,
    detected_lang: str,
    asr_segments: list[AsrSegment],
) -> tuple[bool, int]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    video = tmp_path / "probe.mp4"
    video.write_bytes(b"fake")

    class _DummyAudio(AudioExtractorInterface):
        def probe(self, media_path):
            return MediaInfo(path=Path(media_path), duration_sec=6.0, has_audio=True)

        def extract_wav(self, media_path, output_wav_path, **kwargs):
            output_wav_path.write_bytes(b"RIFF")
            return output_wav_path

    class _DummyAsr(AsrEngineInterface):
        engine_id = "dummy"

        def transcribe_stream(self, audio_path, options, *, on_detected_language=None, cancel_check=None):
            if on_detected_language and detected_lang:
                on_detected_language(detected_lang, 0.99)
            for seg in asr_segments:
                yield seg

    warmup_called = threading.Event()
    translate_calls = 0

    class _ProbeTranslator(TranslatorInterface):
        translator_id = "llm_local"

        @property
        def is_loaded(self) -> bool:
            return warmup_called.is_set()

        def warmup(self) -> None:
            warmup_called.set()

        def translate_batch(
            self,
            texts,
            *,
            source_lang,
            target_lang,
            context_before=None,
            glossary=None,
            on_group_translated=None,
        ):
            nonlocal translate_calls
            translate_calls += 1
            return [f"번역:{t}" for t in texts]

    settings = AppSettings(
        models_cache_dir=tmp_path / "models",
        temp_dir=tmp_path / "temp",
        cache_db_path=tmp_path / "cache.db",
    )
    asr_reg = AsrEngineRegistry(settings.models_cache_dir)
    dummy_asr = _DummyAsr()
    asr_reg.get_engine = lambda _backend: dummy_asr  # type: ignore[method-assign]
    tr_reg = TranslatorRegistry(settings)
    tr_inst = _ProbeTranslator()
    tr_reg.get_translator = lambda _opts: tr_inst  # type: ignore[method-assign]

    opts = LivePlayerOptions(
        video_path=video,
        asr_backend="dummy",
        translator_backend="llm_local",
        source_lang=source_lang,
        target_lang=target_lang,
        chunk_sec=8.0,
        reflection_pass=False,
        device="cpu",
    )
    session = LivePlayerSession(
        f"sess_lazy_{tmp_path.name}",
        opts,
        settings,
        _DummyAudio(),
        asr_reg,
        tr_reg,
        SqliteTranslationCache(tmp_path / "tr_cache.db"),
    )
    _, q = session.subscribe_with_snapshot()
    session.start()
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        item = q.get(timeout=2.0)
        if item is None:
            break
    return warmup_called.is_set(), translate_calls


def test_lazy_llm_spawn_skips_same_language_silent_and_short_bypass_clips(tmp_path: Path) -> None:
    # 1) auto 감지가 한국어 원어(ko -> ko)로 확정되면 LLM 기동·번역 모두 건너뜀
    warm_ko, tr_ko = _run_lazy_warmup_probe(
        tmp_path / "ko",
        source_lang="auto",
        target_lang="ko",
        detected_lang="ko",
        asr_segments=[
            AsrSegment(index=1, start_sec=0.2, end_sec=2.0, text="안녕하세요 여러분", language="ko"),
        ],
    )
    assert warm_ko is False
    assert tr_ko == 0

    # 2) 무발화(음악 전용) 클립은 LLM을 기동하지 않음
    warm_silent, tr_silent = _run_lazy_warmup_probe(
        tmp_path / "silent",
        source_lang="en",
        target_lang="ko",
        detected_lang="en",
        asr_segments=[],
    )
    assert warm_silent is False
    assert tr_silent == 0

    # 3) O(1) 단문 바이패스만 있는 클립("Yes.", "Thank you.")은 9B LLM을 기동하지 않음
    warm_bypass, tr_bypass = _run_lazy_warmup_probe(
        tmp_path / "bypass",
        source_lang="en",
        target_lang="ko",
        detected_lang="en",
        asr_segments=[
            AsrSegment(index=1, start_sec=0.2, end_sec=0.7, text="Yes.", language="en"),
            AsrSegment(index=2, start_sec=1.1, end_sec=1.7, text="Thank you.", language="en"),
        ],
    )
    assert warm_bypass is False
    assert tr_bypass == 0

    # 4) 실제 외국어 문장에는 지연 기동 + 번역 정상 수행
    warm_en, tr_en = _run_lazy_warmup_probe(
        tmp_path / "en",
        source_lang="en",
        target_lang="ko",
        detected_lang="en",
        asr_segments=[
            AsrSegment(index=1, start_sec=0.2, end_sec=2.4, text="Welcome back to another benchmark video.", language="en"),
        ],
    )
    assert warm_en is True
    assert tr_en >= 1


def test_low_vram_warmup_after_asr_requires_headroom_and_never_spawns_cpu(monkeypatch):
    from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
    from core.service import live_player_service

    session = LivePlayerSession.__new__(LivePlayerSession)
    session.session_id = "low-vram-warmup"
    session.stop_flag = False
    session.options = SimpleNamespace(source_lang="en", device="cuda")
    session._effective_target_lang = lambda _source: "ko"
    session._warmup_lock = threading.Lock()
    session._warmup_thread = None
    gpu = SimpleNamespace(cuda_available=True, total_vram_mb=6144, free_vram_mb=3500)
    monkeypatch.setattr(live_player_service, "get_gpu_status", lambda **_kwargs: gpu)
    monkeypatch.setattr(live_player_service, "get_system_ram_mb", lambda: (16000, 8000))
    monkeypatch.setattr(live_player_service, "is_gpu_tts_preferred", lambda: False)
    delegate = LlamaCppTranslator()
    calls = []
    monkeypatch.setattr(delegate, "warmup", lambda *, allow_cpu_fallback=True: calls.append(allow_cpu_fallback))
    translator = ScheduledTranslator(delegate, TranslationScheduler(), lambda: None)

    assert not session._maybe_start_lazy_warmup(translator, source_lang_hint="en", after_asr_ready=True)
    gpu.free_vram_mb = 4500
    assert not session._maybe_start_lazy_warmup(translator, source_lang_hint="en")
    assert not session._maybe_start_lazy_warmup(translator, source_lang_hint="ko", after_asr_ready=True)
    assert session._maybe_start_lazy_warmup(translator, source_lang_hint="en", after_asr_ready=True)
    session._warmup_thread.join(2)
    assert calls == [False]


def test_audio_separation_router_passes_completed_speech_intervals(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    import server as srv

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"mp4")
    captured: dict = {}

    class _FakeSess:
        options = SimpleNamespace(source_url="", video_path=video, audio_source_url="")
        _segments = [
            SimpleNamespace(start_sec=1.0, end_sec=2.5),
            SimpleNamespace(start_sec=4.0, end_sec=6.0),
        ]

        @staticmethod
        def _active_audio_source():
            return str(video)

        @staticmethod
        def get_status():
            return {"status": "completed"}

    def _fake_start_separation(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return {"stem_id": "test_stem", "status": "queued"}

    with (
        patch.object(srv.player_manager, "get_session", return_value=_FakeSess()),
        patch.object(srv.vocal_separation_service, "start_separation", side_effect=_fake_start_separation),
    ):
        client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        resp = client.post(
            "/api/audio/separation/start",
            json={"session_id": "done_sess", "backend": "htdemucs"},
        )
        assert resp.status_code == 200
        assert captured["kwargs"]["speech_intervals"] == [(1.0, 2.5), (4.0, 6.0)]
