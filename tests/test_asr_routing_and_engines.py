"""ASR 자동 라우팅 · 언어 감지 · FasterWhisper/NextGen ASR · FireRedVAD 단위·통합 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_auto_asr_routing.py]
# ══════════════════════════════════════════════════════════════════════════════

import json
import time
import types
from pathlib import Path
from typing import Callable, Iterator, Optional

from fastapi.testclient import TestClient

import server
from config import AppSettings
from core.domain.interfaces import AsrEngineInterface, AudioExtractorInterface, TranslatorInterface
from core.domain.models import AsrSegment, LivePlayerOptions, MediaInfo, PipelineOptions
from core.infra.asr.language_detector import (
    LanguageProbeResult,
    is_auto_asr_routing_eligible,
    normalize_detected_lang_code,
    probe_initial_asr_route,
    probe_language_from_youtube_info,
    resolve_auto_asr_route,
)
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.service.live_player_service import LivePlayerSession
from core.service.pipeline_service import PipelineService


def test_normalize_and_youtube_info_probe_prefers_orig_auto_caption(tmp_path: Path) -> None:
    assert normalize_detected_lang_code("en-orig") == "en"
    assert normalize_detected_lang_code("zh-Hans-orig") == "zh"
    assert normalize_detected_lang_code("jpn") == "ja"
    assert normalize_detected_lang_code("und") == ""

    info_path = tmp_path / ".vid123.info.json"
    info_path.write_text(
        json.dumps(
            {
                "language": "ko",  # 업로더 오기입 시뮬레이션
                "automatic_captions": {
                    "en-orig": [{"ext": "json3", "url": "https://example.com/en.json3"}],
                    "ko": [{"ext": "json3", "url": "https://example.com/ko.json3"}],
                },
                "subtitles": {},
            }
        ),
        encoding="utf-8",
    )
    res = probe_language_from_youtube_info(info_path, video_language_hint="ko")
    assert res is not None
    assert res.language == "en"
    assert res.source == "youtube_auto_caption"
    assert res.confidence >= 0.9

    # -orig 없고 language 메타데이터 + 자동자막 일치 시 youtube_metadata로 판별
    info_meta = tmp_path / ".vid456.info.json"
    info_meta.write_text(
        json.dumps(
            {
                "language": "ja",
                "automatic_captions": {"ja": [{"ext": "vtt", "url": "https://example.com/ja.vtt"}]},
            }
        ),
        encoding="utf-8",
    )
    res_meta = probe_language_from_youtube_info(info_meta)
    assert res_meta is not None
    assert res_meta.language == "ja"
    assert res_meta.source == "youtube_metadata"
    assert res_meta.confidence >= 0.85

    # -orig/language 없고 공식 자막이 단일 언어(fr)일 때
    info_sub = tmp_path / ".vid789.info.json"
    info_sub.write_text(
        json.dumps(
            {
                "language": "und",
                "subtitles": {"fr": [{"ext": "vtt", "url": "https://example.com/fr.vtt"}]},
            }
        ),
        encoding="utf-8",
    )
    res_sub = probe_language_from_youtube_info(info_sub)
    assert res_sub is not None
    assert res_sub.language == "fr"
    assert res_sub.source == "youtube_subtitle_track"


def test_confident_selected_audio_overrides_incorrect_video_language(tmp_path: Path) -> None:
    info = tmp_path / "video.info.json"
    info.write_text(json.dumps({
        "language": "en", "automatic_captions": {"en-orig": [{"ext": "vtt"}]},
    }), encoding="utf-8")
    opts = types.SimpleNamespace(source_lang="auto", asr_preset="accurate_v3",
                                 asr_backend="faster_whisper", info_json_path=info)
    wav = tmp_path / "selected.wav"
    settings = AppSettings(models_cache_dir=tmp_path)
    detected = []

    def probe(confidence, language="ja"):
        class Detector:
            def probe_from_wav(self, path):
                detected.append(path)
                return LanguageProbeResult(language, confidence, "audio_lid_onnx", "selected audio")
        return probe_initial_asr_route(opts, wav_path=wav, settings=settings, lid_detector_getter=lambda _: Detector())

    metadata = probe(.73)
    assert metadata.detected_language == "en" and metadata.selected_audio_confidence == 0.0
    selected = probe(.97)
    assert selected.detected_language == "ja" and selected.selected_audio_confidence == .97
    confirmed = probe(.98, "en")
    assert confirmed.source == "youtube_auto_caption" and confirmed.selected_audio_confidence == .98
    assert detected == [wav, wav, wav]
    opts.source_lang = "en"
    assert probe(.97) is None
    assert detected == [wav, wav, wav]


def test_resolve_auto_asr_route_handles_en_eu_ja_other_and_uninstalled_fallback(tmp_path: Path) -> None:
    settings = AppSettings(models_cache_dir=tmp_path)

    # 영어 + 유럽어 -> Parakeet 설치 시 english_fast (무VRAM)
    en_route = resolve_auto_asr_route(
        "en",
        confidence=0.95,
        source="youtube_auto_caption",
        settings=settings,
        installed_checker=lambda pid: pid == "english_fast",
    )
    assert en_route.routed is True
    assert en_route.asr_backend == "parakeet_onnx"
    assert en_route.asr_preset == "english_fast"

    de_route = resolve_auto_asr_route(
        "de",
        confidence=0.91,
        source="audio_lid_onnx",
        settings=settings,
        installed_checker=lambda pid: pid == "english_fast",
    )
    assert de_route.asr_backend == "parakeet_onnx"
    assert de_route.asr_preset == "english_fast"

    # Parakeet 미설치 시 accurate_v3로 안전 폴백
    en_fallback = resolve_auto_asr_route(
        "en",
        confidence=0.95,
        source="youtube_auto_caption",
        settings=settings,
        installed_checker=lambda _pid: False,
    )
    assert en_fallback.asr_backend == "faster_whisper"
    assert en_fallback.asr_preset == "accurate_v3"

    # 일본어 -> 기본 accurate_v3, Anime-Whisper 선호 설정 + 설치 시 anime_whisper
    ja_default = resolve_auto_asr_route(
        "ja",
        confidence=0.92,
        source="audio_lid_onnx",
        settings=settings,
        installed_checker=lambda _pid: True,
    )
    assert ja_default.asr_preset == "accurate_v3"

    settings_anime = AppSettings(models_cache_dir=tmp_path, auto_smart_ja_preset="anime_whisper")
    ja_anime = resolve_auto_asr_route(
        "ja",
        confidence=0.92,
        source="audio_lid_onnx",
        settings=settings_anime,
        installed_checker=lambda pid: pid == "anime_whisper",
    )
    assert ja_anime.asr_backend == "faster_whisper"
    assert ja_anime.asr_preset == "anime_whisper"

    # 중국어 등 기타 다국어 및 저신뢰도 -> accurate_v3
    zh_route = resolve_auto_asr_route(
        "zh",
        confidence=0.96,
        source="audio_lid_onnx",
        settings=settings,
        installed_checker=lambda _pid: True,
    )
    assert zh_route.asr_preset == "accurate_v3"
    assert zh_route.routed is True

    low_conf = resolve_auto_asr_route(
        "en",
        confidence=0.45,
        source="audio_lid_onnx",
        settings=settings,
        installed_checker=lambda _pid: True,
    )
    assert low_conf.routed is False
    assert low_conf.asr_preset == "accurate_v3"

    assert is_auto_asr_routing_eligible(LivePlayerOptions(video_path=tmp_path / "a.mp4", source_lang="auto", asr_preset="accurate_v3")) is True
    assert is_auto_asr_routing_eligible(LivePlayerOptions(video_path=tmp_path / "a.mp4", source_lang="ja", asr_preset="accurate_v3")) is False
    assert is_auto_asr_routing_eligible(LivePlayerOptions(video_path=tmp_path / "a.mp4", source_lang="auto", asr_preset="anime_whisper")) is False


class _StubExtractor(AudioExtractorInterface):
    def __init__(self, duration_sec: float = 25.0) -> None:
        self.duration_sec = duration_sec

    def probe(self, media_path: Path) -> MediaInfo:
        return MediaInfo(path=media_path, duration_sec=self.duration_sec, has_audio=True, audio_codec="aac", video_codec="h264")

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
        output_wav_path.write_bytes(b"RIFFstub")
        return output_wav_path


class _RecordingAsrEngine(AsrEngineInterface):
    def __init__(self, engine_id: str) -> None:
        self.engine_id = engine_id
        self.calls: list[tuple[str, str, str]] = []

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        self.calls.append((options.asr_backend, options.asr_preset, options.source_lang))
        if on_detected_language:
            on_detected_language(options.source_lang or "en", 1.0)
        yield AsrSegment(index=1, start_sec=0.5, end_sec=2.0, text="Hello world.", language=options.source_lang or "en")


class _StubTranslator(TranslatorInterface):
    translator_id = "stub_tr"

    def translate_batch(
        self,
        texts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
    ) -> list[str]:
        return [f"ko:{t}" for t in texts]


def _wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_live_player_session_zero_swap_youtube_auto_caption_routes_to_parakeet(monkeypatch, tmp_path: Path) -> None:
    """유튜브 en-orig 원어 트랙이 있으면 faster_whisper를 단 한 번도 적재하지 않고 Parakeet v3로 직행합니다."""
    import core.infra.asr.language_detector as ld

    monkeypatch.setattr(ld, "is_preset_ready_locally", lambda pid, _cfg=None: pid in ("english_fast", "accurate_v3"))

    info_path = tmp_path / ".yt_en.info.json"
    info_path.write_text(
        json.dumps(
            {
                "language": "en",
                "automatic_captions": {"en-orig": [{"ext": "json3", "url": "https://example.com/en.json3"}]},
            }
        ),
        encoding="utf-8",
    )
    vid = tmp_path / "yt_en.mp4"
    vid.write_bytes(b"video")

    requested_backends: list[str] = []
    parakeet_eng = _RecordingAsrEngine("parakeet_onnx")
    whisper_eng = _RecordingAsrEngine("faster_whisper")

    def _get_engine(backend: str) -> AsrEngineInterface:
        requested_backends.append(backend)
        return parakeet_eng if backend == "parakeet_onnx" else whisper_eng

    settings = AppSettings(
        cache_db_path=tmp_path / "cache.db",
        temp_dir=tmp_path / "tmp",
        player_state_dir=tmp_path / "state",
    )
    sess = LivePlayerSession(
        "sess_yt_zero_swap",
        LivePlayerOptions(
            video_path=vid,
            source_lang="auto",
            asr_backend="faster_whisper",
            asr_preset="accurate_v3",
            target_lang="ko",
            use_saved_state=False,
            info_json_path=info_path,
            media_language_hint="en",
        ),
        settings,
        audio_extractor=_StubExtractor(duration_sec=20.0),
        asr_registry=types.SimpleNamespace(get_engine=_get_engine),
        translator_registry=types.SimpleNamespace(get_translator=lambda _o: _StubTranslator()),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )
    _snap, sub_q = sess.subscribe_with_snapshot()
    sess.start()
    try:
        assert _wait_until(lambda: len(parakeet_eng.calls) >= 1, timeout=5.0)
        assert "faster_whisper" not in requested_backends
        assert requested_backends == ["parakeet_onnx"]
        assert parakeet_eng.calls[0] == ("parakeet_onnx", "english_fast", "en")

        events = []
        while not sub_q.empty():
            ev = sub_q.get_nowait()
            if ev:
                events.append(ev)
        assert any(
            e.get("type") == "language_detected"
            and e.get("detected_language") == "en"
            and e.get("resolved_asr_preset") == "english_fast"
            and e.get("detection_source") == "youtube_auto_caption"
            for e in events
        )
    finally:
        sess.stop(persist=False)


def test_live_player_session_zero_swap_audio_lid_routes_local_file(monkeypatch, tmp_path: Path) -> None:
    """로컬 파일은 첫 WAV 추출 직후 무VRAM CPU LID로 판별해 Whisper 적재 없이 Parakeet v3로 직행합니다."""
    import core.infra.asr.language_detector as ld
    import core.service.live_player_service as lps

    monkeypatch.setattr(ld, "is_preset_ready_locally", lambda pid, _cfg=None: pid in ("english_fast", "accurate_v3"))

    class _FakeLid:
        def probe_from_wav(self, _wav: Path) -> Optional[LanguageProbeResult]:
            return LanguageProbeResult(
                language="en",
                confidence=0.94,
                source="audio_lid_onnx",
                detail="초경량 음성 LID(en · 94%)",
            )

    monkeypatch.setattr(lps, "get_shared_language_detector", lambda _cfg=None: _FakeLid())

    vid = tmp_path / "local_en.mp4"
    vid.write_bytes(b"video")

    requested_backends: list[str] = []
    parakeet_eng = _RecordingAsrEngine("parakeet_onnx")
    whisper_eng = _RecordingAsrEngine("faster_whisper")

    def _get_engine(backend: str) -> AsrEngineInterface:
        requested_backends.append(backend)
        return parakeet_eng if backend == "parakeet_onnx" else whisper_eng

    settings = AppSettings(
        cache_db_path=tmp_path / "cache_local.db",
        temp_dir=tmp_path / "tmp_local",
        player_state_dir=tmp_path / "state_local",
    )
    sess = LivePlayerSession(
        "sess_local_zero_swap",
        LivePlayerOptions(
            video_path=vid,
            source_lang="auto",
            asr_backend="faster_whisper",
            asr_preset="accurate_v3",
            target_lang="ko",
            use_saved_state=False,
        ),
        settings,
        audio_extractor=_StubExtractor(duration_sec=20.0),
        asr_registry=types.SimpleNamespace(get_engine=_get_engine),
        translator_registry=types.SimpleNamespace(get_translator=lambda _o: _StubTranslator()),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )
    sess.start()
    try:
        assert _wait_until(lambda: len(parakeet_eng.calls) >= 1, timeout=5.0)
        assert "faster_whisper" not in requested_backends
        assert parakeet_eng.calls[0] == ("parakeet_onnx", "english_fast", "en")
    finally:
        sess.stop(persist=False)


def test_pipeline_service_zero_swap_routes_batch_job_to_parakeet(monkeypatch, tmp_path: Path) -> None:
    """일괄 자막 생성(PipelineService)에서도 auto+accurate_v3 영어 영상은 스왑 없이 Parakeet v3로 실행됩니다."""
    import core.infra.asr.language_detector as ld
    import core.service.pipeline_service as ps

    monkeypatch.setattr(ld, "is_preset_ready_locally", lambda pid, _cfg=None: pid in ("english_fast", "accurate_v3"))

    class _FakeLid:
        def probe_from_wav(self, _wav: Path) -> Optional[LanguageProbeResult]:
            return LanguageProbeResult(
                language="en",
                confidence=0.93,
                source="audio_lid_onnx",
                detail="초경량 음성 LID(en · 93%)",
            )

    monkeypatch.setattr(ps, "get_shared_language_detector", lambda _cfg=None: _FakeLid())

    vid = tmp_path / "batch_en.mp4"
    vid.write_bytes(b"video")

    requested_backends: list[str] = []
    parakeet_eng = _RecordingAsrEngine("parakeet_onnx")
    whisper_eng = _RecordingAsrEngine("faster_whisper")

    def _get_engine(backend: str) -> AsrEngineInterface:
        requested_backends.append(backend)
        return parakeet_eng if backend == "parakeet_onnx" else whisper_eng

    settings = AppSettings(
        cache_db_path=tmp_path / "cache_batch.db",
        temp_dir=tmp_path / "tmp_batch",
        output_dir=tmp_path / "out_batch",
    )
    svc = PipelineService(
        settings=settings,
        audio_extractor=_StubExtractor(duration_sec=15.0),
        asr_registry=types.SimpleNamespace(get_engine=_get_engine),
        translator_registry=types.SimpleNamespace(get_translator=lambda _o: _StubTranslator()),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )
    res = svc.run(
        PipelineOptions(
            video_path=vid,
            output_dir=tmp_path / "out_batch",
            output_formats=["srt"],
            source_lang="auto",
            asr_backend="faster_whisper",
            asr_preset="accurate_v3",
            target_lang="ko",
            auto_glossary=False,
            selective_reflection=False,
        )
    )
    assert res.detected_language == "en"
    assert requested_backends == ["parakeet_onnx"]
    assert parakeet_eng.calls[0] == ("parakeet_onnx", "english_fast", "en")


def test_system_status_and_auto_routing_endpoint(monkeypatch, tmp_path: Path) -> None:
    """/api/system/status 및 POST /api/system/auto-routing이 일본어 자동 라우팅 선호 설정을 반영하는지 검증합니다."""
    prev_ja = server.settings.auto_smart_ja_preset
    prev_prefs = server.settings.runtime_prefs_path
    server.settings.runtime_prefs_path = tmp_path / "runtime_prefs.json"
    try:
        client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50002))
        st = client.get("/api/system/status")
        assert st.status_code == 200
        body = st.json()
        assert "auto_routing" in body
        assert body["auto_routing"]["enabled_for_auto"] is True

        assert "jav_noise_robust" not in body["presets"]

        upd = client.post("/api/system/auto-routing", json={"ja_preset": "anime_whisper"})
        assert upd.status_code == 200
        upd_body = upd.json()
        assert upd_body["ok"] is True
        assert upd_body["auto_routing"]["ja_preset"] == "anime_whisper"
        assert server.settings.auto_smart_ja_preset == "anime_whisper"
    finally:
        server.settings.auto_smart_ja_preset = prev_ja
        server.settings.runtime_prefs_path = prev_prefs


def test_silent_bgm_chunks_never_lock_hallucinated_language_and_vad_skips_nonspeech(monkeypatch, tmp_path: Path) -> None:
    """무음/BGM 인트로 청크(0문장)에서 cy/nn 같은 환각 언어로 세션을 잠그지 않고 실제 발화 청크(ja)에서 정확히 고정합니다."""
    import numpy as np
    import core.infra.asr.language_detector as ld
    from core.infra.asr.language_detector import VoxLinguaOnnxLanguageDetector

    # 1) Silero VAD가 0개 발화 구간을 반환하면 BGM/무음으로 간주해 LID 입력 클립을 만들지 않음
    monkeypatch.setattr(ld, "detect_speech_windows", lambda *a, **kw: [])
    det = VoxLinguaOnnxLanguageDetector(models_cache_dir=tmp_path, auto_download=False)
    assert det._extract_speech_clip(np.full(16000 * 5, 0.02, dtype=np.float32)) is None

    # 2) LivePlayerSession: 앞 2개 청크가 BGM(cy, 0문장)이어도 잠그지 않고 3번째 발화 청크(ja, 실대사)에서 ja 고정
    class _IntroBgmThenJaAsr(AsrEngineInterface):
        engine_id = "faster_whisper"

        def __init__(self) -> None:
            self.calls: list[str] = []

        def transcribe_stream(
            self,
            audio_path: Path,
            options: PipelineOptions,
            *,
            on_detected_language: Optional[Callable[[str, float], None]] = None,
            cancel_check: Optional[Callable[[], bool]] = None,
        ) -> Iterator[AsrSegment]:
            idx = len(self.calls)
            self.calls.append(options.source_lang)
            if idx < 2:
                if on_detected_language:
                    on_detected_language("cy", 0.82)
                return
                yield  # empty generator
            if on_detected_language:
                on_detected_language("ja", 0.96)
            yield AsrSegment(index=1, start_sec=2.4, end_sec=4.1, text="7周年を迎えました。", language="ja")

    vid = tmp_path / "bgm_intro_ja.mp4"
    vid.write_bytes(b"video")
    asr = _IntroBgmThenJaAsr()
    settings = AppSettings(
        cache_db_path=tmp_path / "cache_bgm.db",
        temp_dir=tmp_path / "tmp_bgm",
        player_state_dir=tmp_path / "state_bgm",
        enable_pre_asr_lid_onnx=False,
    )
    sess = LivePlayerSession(
        "sess_bgm_guard",
        LivePlayerOptions(
            video_path=vid,
            source_lang="auto",
            asr_backend="faster_whisper",
            asr_preset="accurate_v3",
            target_lang="ko",
            lookahead_sec=90.0,
            first_chunk_sec=20.0,
            chunk_sec=25.0,
            use_saved_state=False,
        ),
        settings,
        audio_extractor=_StubExtractor(duration_sec=80.0),
        asr_registry=types.SimpleNamespace(get_engine=lambda _b: asr),
        translator_registry=types.SimpleNamespace(get_translator=lambda _o: _StubTranslator()),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )
    sess.start()
    try:
        assert _wait_until(lambda: len(asr.calls) >= 4 and sess.detected_language == "ja", timeout=6.0)
        assert asr.calls[:4] == ["auto", "auto", "auto", "ja"]
    finally:
        sess.stop(persist=False)


def test_youtube_non_orig_single_track_and_chunk_language_lock_tracker_and_progressive_lid(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """tlang= 없는 단일 자동자막 판별, 중앙 언어잠금 상태기, 부분 디코딩 점진 LID 스캔을 검증합니다."""
    import wave
    import numpy as np
    import core.infra.asr.language_detector as ld
    from core.infra.asr.language_detector import ChunkLanguageLockTracker, VoxLinguaOnnxLanguageDetector
    from core.infra.asr.speech_profile import load_wav_mono_16k

    # 1) -orig 접미사 및 payload["language"]가 없어도 tlang= 없는 단일 원본 자동자막(ja)을 즉시 판별
    info_path = tmp_path / ".no_orig.info.json"
    info_path.write_text(
        json.dumps(
            {
                "language": "und",
                "automatic_captions": {
                    "ja": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=ja"}],
                    "en": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=ja&tlang=en"}],
                    "ko": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=ja&tlang=ko"}],
                },
            }
        ),
        encoding="utf-8",
    )
    probed = probe_language_from_youtube_info(info_path)
    assert probed is not None
    assert probed.language == "ja"
    assert probed.source == "youtube_auto_caption"

    # 2) ChunkLanguageLockTracker (SSOT) — 빈 세그먼트 및 희귀 환각 코드 차단 + 실발화 잠금
    tracker = ChunkLanguageLockTracker()
    assert tracker.record_chunk_result("cy", 0.92, emitted_segments=0, speech_chars=0).accepted is False
    assert tracker.record_chunk_result("cy", 0.80, emitted_segments=1, speech_chars=20).accepted is False
    assert tracker.record_chunk_result("cy", 0.90, emitted_segments=1, speech_chars=6).accepted is False
    assert tracker.is_locked is False

    low_1 = tracker.record_chunk_result("ja", 0.52, emitted_segments=1, speech_chars=5)
    assert low_1.accepted is True and low_1.locked is False
    low_2 = tracker.record_chunk_result("ja", 0.56, emitted_segments=1, speech_chars=6)
    assert low_2.accepted is True and low_2.newly_locked is True and tracker.locked_language == "ja"

    # 3) load_wav_mono_16k 부분 디코딩 + VoxLinguaOnnxLanguageDetector.probe_from_wav 점진 스캔(95s 무음 이후 ja 발견)
    wav_path = tmp_path / "long_intro.wav"
    sr = 16000
    total_sec = 105
    samples = np.zeros(sr * total_sec, dtype=np.int16)
    samples[sr * 95 : sr * 102] = 5000  # 95~102초 구간만 유효 에너지 부여
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())

    sliced = load_wav_mono_16k(wav_path, target_rate=16000, start_sec=95.0, max_sec=5.0)
    assert sliced is not None and sliced.size == sr * 5

    det = VoxLinguaOnnxLanguageDetector(models_cache_dir=tmp_path, auto_download=False)
    scanned_windows: list[float] = []

    def fake_predict(pcm: np.ndarray, *, sample_rate: int = 16000):
        rms = float(np.sqrt(np.mean(np.square(pcm))))
        scanned_windows.append(rms)
        if rms < 0.01:
            return None
        return LanguageProbeResult(language="ja", confidence=0.97, source="audio_lid_onnx", detail="ja")

    monkeypatch.setattr(det, "predict_pcm", fake_predict)
    res_wav = det.probe_from_wav(wav_path, max_total_scan_sec=180.0, window_sec=60.0)
    assert res_wav is not None
    assert res_wav.language == "ja"
    assert len(scanned_windows) == 2  # 0~60s 스킵 후 60~120s 창에서 포착


def test_pipeline_service_defers_language_detection_until_real_segments(tmp_path: Path) -> None:
    """PipelineService(배치)에서 무음/환각 언어 콜백만 있고 실대사가 없으면 cy 같은 환각 언어가 확정되지 않습니다."""
    wav = tmp_path / "silent_batch.mp4"
    wav.write_bytes(b"video")
    audio_file = tmp_path / "silent.wav"
    audio_file.write_bytes(b"wav")

    class _SilentExtractor(AudioExtractorInterface):
        def probe(self, media_path: Path) -> MediaInfo:
            return MediaInfo(path=media_path, duration_sec=30.0, has_audio=True)

        def extract_wav(self, media_path: Path, wav_path: Path, **kwargs) -> Path:
            wav_path.parent.mkdir(parents=True, exist_ok=True)
            wav_path.write_bytes(audio_file.read_bytes())
            return wav_path

    class _HallucEmptyAsr(AsrEngineInterface):
        engine_id = "faster_whisper"

        def transcribe_stream(
            self,
            audio_path: Path,
            options: PipelineOptions,
            *,
            on_detected_language: Optional[Callable[[str, float], None]] = None,
            cancel_check: Optional[Callable[[], bool]] = None,
        ) -> Iterator[AsrSegment]:
            if on_detected_language:
                on_detected_language("cy", 0.78)
            return
            yield

    settings = AppSettings(
        cache_db_path=tmp_path / "pipe_cache.db",
        temp_dir=tmp_path / "pipe_tmp",
        output_dir=tmp_path / "pipe_out",
        enable_pre_asr_lid_onnx=False,
    )
    svc = PipelineService(
        settings,
        asr_registry=types.SimpleNamespace(get_engine=lambda _b: _HallucEmptyAsr()),
        translator_registry=types.SimpleNamespace(get_translator=lambda _o: _StubTranslator()),
        audio_extractor=_SilentExtractor(),
    )
    res = svc.run(
        PipelineOptions(
            video_path=wav,
            output_dir=tmp_path / "pipe_out",
            source_lang="auto",
            target_lang="ko",
            asr_backend="faster_whisper",
            asr_preset="accurate_v3",
            prefer_existing_subtitles=False,
            use_translation_cache=False,
        )
    )
    assert res.detected_language != "cy"
    assert res.segments == []


# ══════════════════════════════════════════════════════════════════════════════
# [test_auto_language_detection.py]
# ══════════════════════════════════════════════════════════════════════════════

import threading
import time
import types
from pathlib import Path
from typing import Callable, Iterator, Optional

import numpy as np
from fastapi.testclient import TestClient

import server
from config import ASR_PRESETS, RECOMMENDED_ASR_PRESET_BY_LANG, AppSettings
from core.domain.interfaces import AsrEngineInterface, AudioExtractorInterface, TranslatorInterface
from core.domain.models import AsrSegment, LivePlayerOptions, MediaInfo, PipelineOptions
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.service.live_player_service import LivePlayerSession


class _SilentThenSpeechAudioFake:
    """앞 25초 무음 + 뒤 5초 발화 에너지를 가진 모의 16kHz 배열과 VAD 프로브 동작을 검증합니다."""

    @staticmethod
    def build_wave(sample_rate: int = 16000) -> np.ndarray:
        silence = np.zeros(sample_rate * 25, dtype=np.float32)
        speech = np.full(sample_rate * 5, 0.25, dtype=np.float32)
        return np.concatenate([silence, speech])


def test_default_config_and_ui_use_auto_smart_preset(tmp_path: Path) -> None:
    """기본 언어가 auto로 설정되고 통합 프리셋 accurate_v3가 일·영·중 모두를 커버하는지 검증합니다."""
    settings = AppSettings(cache_db_path=tmp_path / "cache.db")
    assert settings.default_source_lang == "auto"
    assert settings.default_asr_preset == "accurate_v3"
    assert RECOMMENDED_ASR_PRESET_BY_LANG["auto"] == "accurate_v3"
    assert RECOMMENDED_ASR_PRESET_BY_LANG["fr"] == "english_fast"
    assert RECOMMENDED_ASR_PRESET_BY_LANG["ja"] == "accurate_v3"
    assert "auto" in ASR_PRESETS["accurate_v3"]["recommended_langs"]
    assert "en" in ASR_PRESETS["accurate_v3"]["recommended_langs"]

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    res = client.get("/api/system/status")
    assert res.status_code == 200
    data = res.json()
    assert data["defaults"]["source_lang"] == "auto"
    assert data["defaults"]["asr_preset"] == "accurate_v3"

    import re

    index_html = (Path(__file__).resolve().parent.parent / "ui" / "index.html").read_text(encoding="utf-8")
    assert 'data-lang-profile="en"' not in index_html
    assert 'data-batch-lang-profile="en"' not in index_html
    assert re.search(r'<option\s+value="auto"\s+selected(?:\s+data-i18n="[^"]+")?\s*>', index_html)


def test_vad_probe_skips_leading_silence_and_locks_detected_lang(monkeypatch, tmp_path: Path) -> None:
    """무음 인트로가 긴 오디오에서도 VAD로 발화 구간만 추출해 높은 신뢰도로 언어를 확정하는지 검증합니다."""
    import sys

    wave = _SilentThenSpeechAudioFake.build_wave()
    captured_kwargs: dict[str, object] = {}

    fake_vad_mod = types.ModuleType("faster_whisper.vad")

    class _FakeVadOptions:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

    def _fake_get_speech_timestamps(audio: np.ndarray, vad_options, sampling_rate: int = 16000):
        # 25s 무음 이후 25s~30s 발화 구간만 반환
        return [{"start": sampling_rate * 25, "end": min(len(audio), sampling_rate * 30)}]

    def _fake_collect_chunks(audio: np.ndarray, timestamps: list[dict[str, int]], sampling_rate: int = 16000):
        chunks = [audio[ts["start"] : ts["end"]] for ts in timestamps]
        return chunks, timestamps

    fake_vad_mod.VadOptions = _FakeVadOptions  # type: ignore[attr-defined]
    fake_vad_mod.get_speech_timestamps = _fake_get_speech_timestamps  # type: ignore[attr-defined]
    fake_vad_mod.collect_chunks = _fake_collect_chunks  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", types.ModuleType("faster_whisper"))
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", fake_vad_mod)

    class _FakeWhisperModel:
        def detect_language(self, clip: np.ndarray):
            # VAD가 무음을 잘라냈으면 100% 발화 클립 (mean abs > 0.1) -> en (0.98)
            if float(np.mean(np.abs(clip))) > 0.1:
                return "en", 0.98, [("en", 0.98), ("es", 0.01)]
            # 무음 포함 원본이면 붕괴 시뮬레이션 -> es (0.25)
            return "es", 0.25, [("es", 0.25), ("en", 0.20)]

        def transcribe(self, audio_input, **kwargs):
            captured_kwargs.update(kwargs)
            seg = types.SimpleNamespace(
                start=25.0,
                end=28.0,
                text="Truth be told, I never graduated from college.",
                avg_logprob=-0.12,
                no_speech_prob=0.01,
                words=[],
            )
            info = types.SimpleNamespace(language=kwargs.get("language") or "en", language_probability=1.0)
            return iter([seg]), info

    adapter = FasterWhisperAsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda *a, **kw: _FakeWhisperModel())
    monkeypatch.setattr(adapter, "_load_audio_input", lambda *a, **kw: wave)

    detected: list[tuple[str, float]] = []
    opts = PipelineOptions(
        video_path=tmp_path / "dummy.mp4",
        asr_preset="accurate_v3",
        source_lang="auto",
        asr_batch_size=1,
    )
    segs = list(
        adapter.transcribe_stream(
            tmp_path / "dummy.wav",
            opts,
            on_detected_language=lambda lang, prob: detected.append((lang, prob)),
        )
    )

    assert captured_kwargs["language"] == "en"
    assert detected == [("en", 0.98)]
    assert len(segs) == 1
    assert segs[0].language == "en"


def test_vad_probe_falls_back_when_detect_language_missing(monkeypatch, tmp_path: Path) -> None:
    """detect_language 메서드가 없는 모델/목에서도 예외 없이 transcribe(..., language=None)로 폴백하는지 검증합니다."""
    wave = _SilentThenSpeechAudioFake.build_wave()
    captured_kwargs: dict[str, object] = {}

    class _NoDetectModel:
        def transcribe(self, audio_input, **kwargs):
            captured_kwargs.update(kwargs)
            info = types.SimpleNamespace(language="ja", language_probability=0.91)
            return iter([]), info

    adapter = FasterWhisperAsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda *a, **kw: _NoDetectModel())
    monkeypatch.setattr(adapter, "_load_audio_input", lambda *a, **kw: wave)

    detected: list[tuple[str, float]] = []
    opts = PipelineOptions(video_path=tmp_path / "v.mp4", asr_preset="accurate_v3", source_lang="auto")
    list(adapter.transcribe_stream(tmp_path / "a.wav", opts, on_detected_language=lambda l, p: detected.append((l, p))))
    assert captured_kwargs["language"] is None
    assert detected == [("ja", 0.91)]


def test_distil_model_with_auto_lang_forces_english(monkeypatch, tmp_path: Path) -> None:
    """영어 전용 Distil 모델 사용 시 auto 언어여도 language='en'을 직접 전달하는지 검증합니다."""
    wave = np.zeros(16000 * 3, dtype=np.float32)
    captured_kwargs: dict[str, object] = {}

    class _MockDistilModel:
        def transcribe(self, audio_input, **kwargs):
            captured_kwargs.update(kwargs)
            info = types.SimpleNamespace(language="en", language_probability=1.0)
            return iter([]), info

    adapter = FasterWhisperAsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda *a, **kw: _MockDistilModel())
    monkeypatch.setattr(adapter, "_load_audio_input", lambda *a, **kw: wave)

    opts = PipelineOptions(
        video_path=tmp_path / "v.mp4",
        asr_preset="english_fast",
        asr_model="Systran/faster-distil-whisper-large-v3",
        source_lang="auto",
    )
    list(adapter.transcribe_stream(tmp_path / "a.wav", opts))
    assert captured_kwargs["language"] == "en"


class _TimedMockExtractor(AudioExtractorInterface):
    def __init__(self, duration_sec: float = 90.0) -> None:
        self.duration_sec = duration_sec

    def probe(self, media_path: Path) -> MediaInfo:
        return MediaInfo(path=media_path, duration_sec=self.duration_sec, has_audio=True, audio_codec="aac", video_codec="h264")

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
        output_wav_path.write_text(f"{float(start_sec or 0):.1f},{float(duration_sec or 10):.1f}", encoding="utf-8")
        return output_wav_path


class _SequenceLangAsrEngine(AsrEngineInterface):
    engine_id = "seq_lang_asr"

    def __init__(self, responses: list[tuple[str, float]]) -> None:
        self.responses = list(responses)
        self.seen_source_langs: list[str] = []
        self._lock = threading.Lock()

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        with self._lock:
            self.seen_source_langs.append(options.source_lang)
            call_idx = len(self.seen_source_langs) - 1
            lang, prob = self.responses[min(call_idx, len(self.responses) - 1)]
        if on_detected_language:
            on_detected_language(lang if options.source_lang == "auto" else options.source_lang, 1.0 if options.source_lang != "auto" else prob)
        effective = lang if options.source_lang == "auto" else options.source_lang
        yield AsrSegment(index=1, start_sec=2.5, end_sec=4.2, text=f"chunk_{call_idx}", language=effective)


class _RecordingTranslator(TranslatorInterface):
    translator_id = "rec_tr"

    def __init__(self) -> None:
        self.seen_source_langs: list[str] = []

    def translate_batch(
        self,
        texts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
    ) -> list[str]:
        self.seen_source_langs.append(source_lang)
        return [f"ko:{t}" for t in texts]


def _wait_until_lang_probe(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_live_player_session_locks_language_after_high_confidence_and_consensus(tmp_path: Path) -> None:
    """실시간 세션에서 auto 모드가 고신뢰도(>=0.65) 및 2연속 합의 시 세션을 해당 언어로 고정하는지 검증합니다."""
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"video")

    # 시나리오 A: 첫 청크에서 en(0.97) 고신뢰도 감지 -> 이후 청크는 모두 'en'으로 고정 전달 + language_detected SSE 발행
    asr_a = _SequenceLangAsrEngine([("en", 0.97), ("ja", 0.40), ("ja", 0.40)])
    tr_a = _RecordingTranslator()
    reg_asr_a = types.SimpleNamespace(get_engine=lambda _b: asr_a)
    reg_tr_a = types.SimpleNamespace(get_translator=lambda _o: tr_a)
    settings = AppSettings(
        cache_db_path=tmp_path / "cache_a.db",
        temp_dir=tmp_path / "tmp_a",
        player_state_dir=tmp_path / "state_a",
    )
    sess_a = LivePlayerSession(
        "sess_a",
        LivePlayerOptions(
            video_path=video,
            source_lang="auto",
            target_lang="ko",
            lookahead_sec=90.0,
            first_chunk_sec=20.0,
            chunk_sec=35.0,
            use_saved_state=False,
        ),
        settings,
        audio_extractor=_TimedMockExtractor(duration_sec=80.0),
        asr_registry=reg_asr_a,
        translator_registry=reg_tr_a,
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )
    _snap, sub_q = sess_a.subscribe_with_snapshot()
    sess_a.start()
    try:
        assert _wait_until_lang_probe(lambda: len(asr_a.seen_source_langs) >= 2 and sess_a.detected_language == "en", timeout=6.0)
        assert asr_a.seen_source_langs[0] == "auto"
        assert asr_a.seen_source_langs[1] == "en"
        assert all(lang == "en" for lang in tr_a.seen_source_langs)
        events = []
        while not sub_q.empty():
            ev = sub_q.get_nowait()
            if ev is not None:
                events.append(ev)
        assert any(
            e.get("type") == "language_detected" and e.get("detected_language") == "en" and e.get("locked") is True
            for e in events
        )
    finally:
        sess_a.stop()

    # 시나리오 B: 저신뢰도 0.52 -> 0.55 연속 'ja' 합의로 2번째 청크 이후 'ja' 고정
    asr_b = _SequenceLangAsrEngine([("ja", 0.52), ("ja", 0.55), ("en", 0.90)])
    tr_b = _RecordingTranslator()
    reg_asr_b = types.SimpleNamespace(get_engine=lambda _b: asr_b)
    reg_tr_b = types.SimpleNamespace(get_translator=lambda _o: tr_b)
    settings_b = AppSettings(
        cache_db_path=tmp_path / "cache_b.db",
        temp_dir=tmp_path / "tmp_b",
        player_state_dir=tmp_path / "state_b",
    )
    sess_b = LivePlayerSession(
        "sess_b",
        LivePlayerOptions(
            video_path=video,
            source_lang="auto",
            target_lang="ko",
            lookahead_sec=90.0,
            first_chunk_sec=20.0,
            chunk_sec=25.0,
            use_saved_state=False,
        ),
        settings_b,
        audio_extractor=_TimedMockExtractor(duration_sec=80.0),
        asr_registry=reg_asr_b,
        translator_registry=reg_tr_b,
        cache_repo=SqliteTranslationCache(settings_b.cache_db_path),
    )
    sess_b.start()
    try:
        assert _wait_until_lang_probe(lambda: len(asr_b.seen_source_langs) >= 3, timeout=6.0)
        assert asr_b.seen_source_langs[:3] == ["auto", "auto", "ja"]
        assert sess_b.detected_language == "ja"
    finally:
        sess_b.stop()


def test_resolve_whisper_language_code_maps_jv_and_fallbacks_unsupported() -> None:
    """Whisper 토크나이저 규격('jv'→'jw' 등) 변환과 미지원 코드의 auto 폴백을 검증합니다."""
    from faster_whisper.tokenizer import _LANGUAGE_CODES
    from core.infra.asr.faster_whisper_adapter import resolve_whisper_language_code

    assert resolve_whisper_language_code("jv") == "jw"
    assert resolve_whisper_language_code("jv-ID") == "jw"
    assert resolve_whisper_language_code("jw") == "jw"
    assert resolve_whisper_language_code("jv") in _LANGUAGE_CODES

    assert resolve_whisper_language_code("iw") == "he"
    assert resolve_whisper_language_code("in") == "id"
    assert resolve_whisper_language_code("fil") == "tl"
    assert resolve_whisper_language_code("nb") == "no"
    assert resolve_whisper_language_code("jpn") == "ja"
    assert resolve_whisper_language_code("yue") == "yue"

    assert resolve_whisper_language_code("auto") is None
    assert resolve_whisper_language_code("") is None
    assert resolve_whisper_language_code(None) is None
    assert resolve_whisper_language_code("und") is None

    # VoxLingua107 전용 코드 등 Whisper 미지원 언어는 ValueError 대신 None(auto)으로 폴백
    for unsupported in ("ab", "ceb", "eo", "gn", "gv", "ia", "sco", "war"):
        assert resolve_whisper_language_code(unsupported) is None


def test_faster_whisper_adapter_translates_jv_to_jw_and_falls_back_unsupported(monkeypatch, tmp_path: Path) -> None:
    """source_lang='jv' 또는 VAD 감지가 'jw'→'jv'로 정규화되어도 Whisper에는 'jw'를 전달해 오류 없이 동작합니다."""
    from faster_whisper.tokenizer import _LANGUAGE_CODES

    wave = np.zeros(16000 * 3, dtype=np.float32)
    seen_whisper_langs: list[Optional[str]] = []

    class _StrictWhisperModel:
        def transcribe(self, audio_input, **kwargs):
            lang = kwargs.get("language")
            if lang is not None and lang not in _LANGUAGE_CODES:
                raise ValueError(f"'{lang}' is not a valid language code")
            seen_whisper_langs.append(lang)
            seg = types.SimpleNamespace(
                start=0.2,
                end=1.8,
                text="Test dialogue",
                avg_logprob=-0.1,
                no_speech_prob=0.01,
                words=[],
            )
            info = types.SimpleNamespace(language=lang or "zh", language_probability=0.95)
            return iter([seg]), info

    adapter = FasterWhisperAsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda *a, **kw: _StrictWhisperModel())
    monkeypatch.setattr(adapter, "_load_audio_input", lambda *a, **kw: wave)

    # 케이스 1: LID/상위 계층에서 source_lang='jv'로 고정 전달된 경우 -> Whisper에는 'jw' 전달
    cb_1: list[tuple[str, float]] = []
    segs_1 = list(
        adapter.transcribe_stream(
            tmp_path / "a.wav",
            PipelineOptions(video_path=tmp_path / "v.mp4", asr_preset="accurate_v3", source_lang="jv"),
            on_detected_language=lambda l, p: cb_1.append((l, p)),
        )
    )
    assert seen_whisper_langs[-1] == "jw"
    assert segs_1[0].language == "jv"
    assert cb_1[-1][0] == "jv"

    # 케이스 2: source_lang='auto' + VAD 프로브가 ('jw', 0.92) 반환 -> normalize('jw')='jv' 후 Whisper에는 'jw' 전달
    monkeypatch.setattr(adapter, "_detect_language_with_vad", lambda *a, **kw: ("jw", 0.92))
    cb_2: list[tuple[str, float]] = []
    segs_2 = list(
        adapter.transcribe_stream(
            tmp_path / "b.wav",
            PipelineOptions(video_path=tmp_path / "v.mp4", asr_preset="accurate_v3", source_lang="auto"),
            on_detected_language=lambda l, p: cb_2.append((l, p)),
        )
    )
    assert seen_whisper_langs[-1] == "jw"
    assert segs_2[0].language == "jv"
    assert cb_2[-1] == ("jv", 0.92)

    # 케이스 3: Whisper 미지원 코드('ceb') 전달 시 크래시 없이 language=None(auto)로 폴백
    monkeypatch.setattr(adapter, "_detect_language_with_vad", lambda *a, **kw: (None, 0.0))
    segs_3 = list(
        adapter.transcribe_stream(
            tmp_path / "c.wav",
            PipelineOptions(video_path=tmp_path / "v.mp4", asr_preset="accurate_v3", source_lang="ceb"),
        )
    )
    assert seen_whisper_langs[-1] is None
    assert segs_3[0].language == "zh"


# ══════════════════════════════════════════════════════════════════════════════
# [test_faster_whisper_adapter.py]
# ══════════════════════════════════════════════════════════════════════════════

import math
import struct
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from config import ASR_PRESETS
from core.domain.models import PipelineOptions
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter


def test_distil_uses_actual_word_times_across_long_pauses(tmp_path: Path, monkeypatch: Any) -> None:
    from types import SimpleNamespace as NS

    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)
    words = [NS(word=" We", start=0.10, end=0.35, probability=0.9),
             NS(word=" arrived.", start=0.35, end=0.80, probability=0.9),
             NS(word=" Beautiful", start=7.20, end=7.65, probability=0.9),
             NS(word=" sunset.", start=7.65, end=8.10, probability=0.9)]

    class Model:
        feature_extractor = object()

    class Batched:
        def transcribe(self, audio, **kwargs):
            assert kwargs["word_timestamps"] is True
            assert kwargs["without_timestamps"] is True
            return [NS(start=0, end=9.0, text=" We arrived. Beautiful sunset.", words=words)], NS(language="en")

    adapter = FasterWhisperAsrAdapter()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda *args: Model())
    monkeypatch.setattr(adapter, "_get_batched_pipeline", lambda model: Batched())
    opts = PipelineOptions(video_path=wav_path, asr_preset="english_fast", source_lang="en", asr_batch_size=2)
    segments = list(adapter.transcribe_stream(wav_path, opts))
    assert [(s.start_sec, s.end_sec) for s in segments] == [(0.10, 0.80), (7.20, 8.10)]
    assert [s.text for s in segments] == ["We arrived.", "Beautiful sunset."]
    assert segments[1].words[0].start_sec == 7.20


def test_unaligned_model_never_invents_subsegment_timestamps(tmp_path: Path, monkeypatch: Any) -> None:
    from types import SimpleNamespace as NS

    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)
    paragraph = "長い文章の単語時刻がない場合も文字数から発話位置を作り出してはいけません。" * 3

    class Model:
        def transcribe(self, audio, **kwargs):
            return [NS(start=0.75, end=29.6, text=paragraph)], NS(language="ja")

    adapter = FasterWhisperAsrAdapter()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda *args: Model())
    monkeypatch.setitem(
        ASR_PRESETS,
        "test_unaligned",
        {**ASR_PRESETS["accurate_v3"], "word_timestamps": False},
    )
    segments = list(adapter.transcribe_stream(wav_path, PipelineOptions(video_path=wav_path, asr_preset="test_unaligned")))
    assert len(segments) == 1
    assert (segments[0].start_sec, segments[0].end_sec) == (0.75, 29.6)


def _create_sine_wav(path: Path, sample_rate: int = 16000, duration_sec: float = 0.25) -> None:
    """테스트용 16kHz Mono 16-bit PCM WAV 파일을 생성합니다."""
    total_frames = int(sample_rate * duration_sec)
    frames = bytearray()
    for i in range(total_frames):
        val = int(16000 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
        frames.extend(struct.pack("<h", val))

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))


def test_load_audio_input_returns_float32_ndarray_without_pyav(tmp_path: Path) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    adapter = FasterWhisperAsrAdapter()
    audio = adapter._load_audio_input(wav_path)

    assert isinstance(audio, np.ndarray)
    assert audio.dtype == np.float32
    assert audio.ndim == 1
    assert len(audio) == 4000
    assert -1.0 <= float(audio.min()) <= float(audio.max()) <= 1.0


def test_distilled_kotoba_model_disables_word_timestamps_and_passes_ndarray(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    captured: dict[str, Any] = {}

    class DummyInfo:
        language = "ja"
        language_probability = 0.99

    class DummySeg:
        def __init__(self) -> None:
            self.start = 0.0
            self.end = 0.25
            self.text = "テストです"
            self.avg_logprob = -0.1
            self.no_speech_prob = 0.05

    class DummyModel:
        def transcribe(self, audio_input: Any, **kwargs: Any) -> tuple[list[DummySeg], DummyInfo]:
            captured["audio_input"] = audio_input
            captured["kwargs"] = kwargs
            return [DummySeg()], DummyInfo()

    adapter = FasterWhisperAsrAdapter()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda m, d, c: DummyModel())
    monkeypatch.setitem(
        ASR_PRESETS,
        "test_word_ts",
        {
            **ASR_PRESETS["accurate_v3"],
            "word_timestamps": True,
            "hallucination_silence_threshold": 1.5,
        },
    )

    options = PipelineOptions(
        video_path=wav_path,
        asr_model="kotoba-tech/kotoba-whisper-v2.0-faster",
        asr_preset="test_word_ts",
    )
    segments = list(adapter.transcribe_stream(wav_path, options))

    assert len(segments) == 1
    assert isinstance(captured["audio_input"], np.ndarray)
    assert captured["kwargs"]["word_timestamps"] is False
    assert captured["kwargs"]["hallucination_silence_threshold"] is None


def test_word_splitter_breaks_long_multisentence_and_preserves_continuations(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    class DummyWord:
        def __init__(self, word: str, start: float, end: float, prob: float = 0.9) -> None:
            self.word = word
            self.start = start
            self.end = end
            self.probability = prob

    class DummyInfo:
        language = "ja"
        language_probability = 0.99

    class DummySeg:
        def __init__(self, start: float, end: float, text: str, words: list[DummyWord]) -> None:
            self.start = start
            self.end = end
            self.text = text
            self.words = words
            self.avg_logprob = -0.2
            self.no_speech_prob = 0.05

    # 첫 세그먼트: 문장 부호/휴지(0.5s)로 두 구절로 자연 분리, 조사 'て'로 시작하는 단어는 길이 한도에서 쪼개지 않음
    words_long = [
        DummyWord("今日", 1.0, 1.4, 0.92),
        DummyWord("ちょっと", 1.4, 1.8, 0.90),
        DummyWord("Vlog", 1.8, 2.3, 0.88),
        DummyWord("撮って。", 2.3, 2.8, 0.95),
        DummyWord("港区", 3.4, 3.9, 0.94),
        DummyWord("以外", 3.9, 4.4, 0.91),
        DummyWord("知ら", 4.4, 4.8, 0.90),
        DummyWord("ないかな。", 4.8, 5.4, 0.93),
    ]
    # 두 번째 세그먼트: 환각 문구는 단어 분할 전 단계에서 통째로 차단되어야 함
    seg_halluc = DummySeg(
        6.0,
        9.0,
        "ご視聴ありがとうございました",
        [DummyWord("ご視聴", 6.0, 7.0), DummyWord("ありがとうございました", 7.0, 9.0)],
    )
    seg_long = DummySeg(1.0, 5.4, "今日ちょっとVlog撮って。港区以外知らないかな。", words_long)

    class DummyModel:
        def transcribe(self, audio_input: Any, **kwargs: Any) -> tuple[list[DummySeg], DummyInfo]:
            return [seg_long, seg_halluc], DummyInfo()

    adapter = FasterWhisperAsrAdapter()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda m, d, c: DummyModel())

    options = PipelineOptions(
        video_path=wav_path,
        asr_model="Systran/faster-whisper-large-v3",
        asr_preset="accurate_v3",
    )
    segments = list(adapter.transcribe_stream(wav_path, options))

    assert [s.text for s in segments] == ["今日ちょっとVlog撮って。", "港区以外知らないかな。"]
    assert segments[0].start_sec == 1.0
    assert segments[0].end_sec == 2.8
    assert segments[1].start_sec == 3.4
    assert segments[1].end_sec == 5.4
    assert segments[0].avg_logprob is not None and segments[0].avg_logprob < 0.0


def test_asr_batch_size_uses_batched_pipeline_and_falls_back_on_error(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    class DummyInfo:
        language = "ja"
        language_probability = 0.99

    class DummySeg:
        def __init__(self, start: float, end: float, text: str) -> None:
            self.start = start
            self.end = end
            self.text = text
            self.words = []
            self.avg_logprob = -0.2
            self.no_speech_prob = 0.05

    fallback_calls: list[dict[str, Any]] = []
    batched_calls: list[dict[str, Any]] = []
    should_fail = {"batched": False}

    class DummyModel:
        feature_extractor = object()

        def transcribe(self, audio_input: Any, **kwargs: Any) -> tuple[list[DummySeg], DummyInfo]:
            fallback_calls.append(kwargs)
            return [DummySeg(0.1, 0.8, "단일폴백문장")], DummyInfo()

    class DummyBatchedPipeline:
        def transcribe(self, audio_input: Any, **kwargs: Any) -> tuple[list[DummySeg], DummyInfo]:
            batched_calls.append(kwargs)
            if should_fail["batched"]:
                raise RuntimeError("CUDA out of memory")
            return [DummySeg(0.1, 0.9, "일괄파이프라인문장")], DummyInfo()

    adapter = FasterWhisperAsrAdapter()
    dummy_model = DummyModel()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda m, d, c: dummy_model)
    monkeypatch.setattr(adapter, "_get_batched_pipeline", lambda m: DummyBatchedPipeline())

    opts = PipelineOptions(
        video_path=wav_path,
        asr_model="Systran/faster-whisper-large-v3",
        asr_preset="accurate_v3",
        asr_batch_size=4,
    )
    segs_ok = list(adapter.transcribe_stream(wav_path, opts))
    assert [s.text for s in segs_ok] == ["일괄파이프라인문장"]
    assert len(batched_calls) == 1
    assert batched_calls[0]["batch_size"] == 4
    assert batched_calls[0]["chunk_length"] == 15
    assert len(fallback_calls) == 0

    should_fail["batched"] = True
    segs_fb = list(adapter.transcribe_stream(wav_path, opts))
    assert [s.text for s in segs_fb] == ["단일폴백문장"]
    assert len(batched_calls) == 2
    assert len(fallback_calls) == 1


def test_batched_generator_cuda_oom_unloads_and_recovers_single_stream(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    class DummyInfo:
        language = "ja"
        language_probability = 0.99

    class DummySeg:
        def __init__(self, start: float, end: float, text: str) -> None:
            self.start = start
            self.end = end
            self.text = text
            self.words = []
            self.avg_logprob = -0.2
            self.no_speech_prob = 0.05

    unload_calls = 0
    single_calls = 0

    class PoisonedModel:
        feature_extractor = object()

        def transcribe(self, audio_input: Any, **kwargs: Any):
            nonlocal single_calls
            single_calls += 1
            return [DummySeg(0.1, 0.9, "복구된단일스트림문장")], DummyInfo()

    class PoisonedBatchedPipeline:
        def transcribe(self, audio_input: Any, **kwargs: Any):
            def _lazy_oom_gen():
                if False:
                    yield None
                raise RuntimeError("CUDA failed with error out of memory")

            return _lazy_oom_gen(), DummyInfo()

    adapter = FasterWhisperAsrAdapter()
    adapter._model = PoisonedModel()
    adapter._loaded_key = ("Systran/faster-whisper-large-v3", "cuda", "float16")

    orig_unload = adapter.unload

    def tracked_unload() -> None:
        nonlocal unload_calls
        unload_calls += 1
        orig_unload()

    monkeypatch.setattr(adapter, "unload", tracked_unload)
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda m, d, c: PoisonedModel())
    monkeypatch.setattr(adapter, "_get_batched_pipeline", lambda m: PoisonedBatchedPipeline())

    opts = PipelineOptions(
        video_path=wav_path,
        asr_model="Systran/faster-whisper-large-v3",
        asr_preset="accurate_v3",
        asr_batch_size=4,
    )
    segs = list(adapter.transcribe_stream(wav_path, opts))
    assert [s.text for s in segs] == ["복구된단일스트림문장"]
    assert unload_calls >= 1
    assert single_calls == 1


def test_word_splitter_preserves_abbreviations_and_absorbs_short_orphan_tail() -> None:
    from types import SimpleNamespace

    def _w(text: str, start: float, end: float):
        return SimpleNamespace(word=text, start=start, end=end, probability=0.95)

    # 1) "Mr." 약어에서 문장을 끊지 않아야 함
    seg_abbrev = SimpleNamespace(
        text="Are you lost, Mr. Potter?",
        words=[
            _w(" Are", 3.1, 3.3),
            _w(" you", 3.3, 3.5),
            _w(" lost,", 3.5, 4.0),
            _w(" Mr.", 4.0, 5.5),
            _w(" Potter?", 5.6, 6.0),
        ],
        avg_logprob=-0.2,
    )
    chunks_abbrev = FasterWhisperAsrAdapter._split_segment_by_words(seg_abbrev)
    assert chunks_abbrev is not None
    assert len(chunks_abbrev) == 1
    assert chunks_abbrev[0][2] == "Are you lost, Mr. Potter?"

    # 2) 문장 끝에 1어절 짧은 꼬리 단어("night")가 남으면 직전 그룹으로 흡수해야 함
    seg_tail = SimpleNamespace(
        text="So I'mma love you every night like it's the last night",
        words=[
            _w(" So", 17.8, 18.0),
            _w(" I'mma", 18.0, 18.4),
            _w(" love", 18.4, 18.7),
            _w(" you", 18.7, 18.9),
            _w(" every", 18.9, 19.3),
            _w(" night", 19.3, 19.8),
            _w(" like", 19.8, 20.1),
            _w(" it's", 20.1, 20.4),
            _w(" the", 20.4, 20.6),
            _w(" last", 20.6, 20.9),
            _w(" night", 20.92, 21.5),
        ],
        avg_logprob=-0.2,
    )
    chunks_tail = FasterWhisperAsrAdapter._split_segment_by_words(seg_tail)
    assert chunks_tail is not None
    assert len(chunks_tail) == 1
    assert chunks_tail[0][2].endswith("last night")


def test_build_asr_initial_prompt_excludes_noisy_title_and_uses_glossary(tmp_path) -> None:
    # 임의 영상 제목만 있는 경우 initial_prompt를 주입하지 않아야 Whisper 타임스탬프·청크 앞단 누락을 방지한다.
    opts_title_only = PipelineOptions(
        video_path=tmp_path / "sample.mp4",
        media_title='The Real Problem With "Purist" Photography.',
    )
    assert FasterWhisperAsrAdapter._build_asr_initial_prompt(opts_title_only) is None

    opts_glossary = PipelineOptions(
        video_path=tmp_path / "sample.mp4",
        media_title="[건강] 심박수 낮추는 러닝 핵심 가이드",
        glossary="심박수=심박수\nVO2Max=최대산소섭취량",
    )
    prompt = FasterWhisperAsrAdapter._build_asr_initial_prompt(opts_glossary)
    assert prompt is not None
    assert "VO2Max" in prompt
    assert "러닝 핵심 가이드" not in prompt
    assert len(prompt) <= 160

    opts_explicit = PipelineOptions(
        video_path=tmp_path / "sample.mp4",
        media_title="Ignored Title",
        glossary="VO2Max=최대산소섭취량",
        asr_initial_prompt="Custom domain hint.",
    )
    assert FasterWhisperAsrAdapter._build_asr_initial_prompt(opts_explicit) == "Custom domain hint."


def test_batched_uses_without_timestamps_true_while_single_fallback_uses_false(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    wav_path = tmp_path / "sample.wav"
    _create_sine_wav(wav_path)

    batched_wt: list[bool] = []
    single_wt: list[bool] = []

    class DummyInfo:
        language = "en"
        language_probability = 0.99

    class DummySeg:
        def __init__(self, start: float, end: float, text: str) -> None:
            self.start = start
            self.end = end
            self.text = text
            self.words = []
            self.avg_logprob = -0.1
            self.no_speech_prob = 0.05

    class DummyModel:
        feature_extractor = object()

        def transcribe(self, audio_input: Any, **kwargs: Any):
            single_wt.append(bool(kwargs.get("without_timestamps")))
            return [DummySeg(0.1, 0.9, "Single stream segment.")], DummyInfo()

    class DummyBatched:
        def transcribe(self, audio_input: Any, **kwargs: Any):
            batched_wt.append(bool(kwargs.get("without_timestamps")))
            return [DummySeg(0.1, 0.9, "Batched stream segment.")], DummyInfo()

    adapter = FasterWhisperAsrAdapter()
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda *args: DummyModel())
    monkeypatch.setattr(adapter, "_get_batched_pipeline", lambda m: DummyBatched())

    segs_batched = list(
        adapter.transcribe_stream(
            wav_path,
            PipelineOptions(video_path=wav_path, asr_preset="accurate_v3", asr_batch_size=4),
        )
    )
    assert [s.text for s in segs_batched] == ["Batched stream segment."]
    assert batched_wt == [True]

    segs_single = list(
        adapter.transcribe_stream(
            wav_path,
            PipelineOptions(video_path=wav_path, asr_preset="accurate_v3", asr_batch_size=1),
        )
    )
    assert [s.text for s in segs_single] == ["Single stream segment."]
    assert single_wt == [False]


# ══════════════════════════════════════════════════════════════════════════════
# [test_nextgen_asr.py]
# ══════════════════════════════════════════════════════════════════════════════

import builtins
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from cli import build_parser
from config import ASR_PRESETS, AppSettings, resolve_asr_backend
from core.domain.models import PipelineOptions
from core.infra.asr.qwen3_asr_adapter import Qwen3AsrAdapter, normalize_language_code
from core.infra.asr.registry import AsrEngineRegistry
from core.service.model_manager_service import ModelStorageService, build_default_catalog


def _write_pcm16_wav(path: Path, samples: np.ndarray, sr: int = 16000) -> None:
    pcm = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class _FakeTensor:
    def __init__(self, shape=(1, 4), floating: bool = False) -> None:
        self.shape = shape
        self._floating = floating
        self.moved_to: list[str] = []
        self.casted_to: list[object] = []

    def to(self, *args, **kwargs):
        if args and isinstance(args[0], str):
            self.moved_to.append(args[0])
        if "dtype" in kwargs and kwargs["dtype"] is not None:
            self.casted_to.append(kwargs["dtype"])
        return self

    def is_floating_point(self) -> bool:
        return self._floating


class _FakeBatch(dict):
    def to(self, device: str):
        for v in self.values():
            if hasattr(v, "to"):
                v.to(device)
        return self


class _FakeOutputIds:
    def __init__(self, prompt_len: int, gen_token: int) -> None:
        self._prompt_len = prompt_len
        self._gen_token = gen_token

    def __getitem__(self, item):
        return [self._gen_token]


class _FakeProcessor:
    def __init__(self, responses: list[dict[str, object]]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []
        self.decode_idx = 0

    def apply_transcription_request(self, *, audio, language=None, prompt=None):
        self.calls.append({"audio_len": len(audio), "language": language, "prompt": prompt})
        return _FakeBatch(
            {
                "input_ids": _FakeTensor(shape=(1, 5), floating=False),
                "input_features": _FakeTensor(shape=(1, 80, 100), floating=True),
            }
        )

    def decode(self, token_ids, return_format="parsed"):
        assert return_format == "parsed"
        item = self.responses[self.decode_idx]
        self.decode_idx += 1
        return item


class _FakeModel:
    def __init__(self) -> None:
        self.generate_calls = 0

    def generate(self, **kwargs):
        self.generate_calls += 1
        prompt_len = kwargs["input_ids"].shape[1]
        return _FakeOutputIds(prompt_len=prompt_len, gen_token=self.generate_calls)


def test_nextgen_asr_presets_and_backend_resolution() -> None:
    anime = ASR_PRESETS["anime_whisper"]
    assert anime["model"] == "quantumcookie/anime-whisper-ct2-fp16"
    assert anime["backend"] == "faster_whisper"
    assert anime["word_timestamps"] is True

    qwen_fast = ASR_PRESETS["qwen3_asr_fast"]
    qwen_pro = ASR_PRESETS["qwen3_asr_pro"]
    assert qwen_fast["model"] == "Qwen/Qwen3-ASR-0.6B-hf"
    assert qwen_fast["backend"] == "qwen3_asr"
    assert qwen_pro["model"] == "Qwen/Qwen3-ASR-1.7B-hf"
    assert qwen_pro["backend"] == "qwen3_asr"

    assert resolve_asr_backend("faster_whisper", "qwen3_asr_fast") == "qwen3_asr"
    assert resolve_asr_backend("qwen3_asr", "anime_whisper") == "faster_whisper"
    assert resolve_asr_backend("whisperjav_cli", "qwen3_asr_fast") == "whisperjav_cli"


def test_catalog_and_download_routing_for_nextgen_models(tmp_path: Path, monkeypatch) -> None:
    settings = AppSettings(models_cache_dir=tmp_path)
    specs = {spec.model_id: spec for spec in build_default_catalog(settings)}

    assert specs["quantumcookie/anime-whisper-ct2-fp16"].preset_id == "anime_whisper"
    assert specs["Qwen/Qwen3-ASR-0.6B-hf"].preset_id == "qwen3_asr_fast"
    assert specs["Qwen/Qwen3-ASR-1.7B-hf"].preset_id == "qwen3_asr_pro"
    assert specs["bullerwins/translategemma-12b-it-GGUF"].preset_id == "llm_local"
    idx9b = specs["IndexTeam/Index-Translate-9B-GGUF"]
    assert idx9b.category == "llm"
    assert idx9b.preset_id == "llm_local"
    assert idx9b.is_active_default is True
    assert idx9b.approx_gb == 5.8
    assert idx9b.recommended is True
    e2b = specs["17slever17/translate-gemma-4-sub-e2b-GGUF"]
    assert e2b.category == "llm"
    assert e2b.preset_id == "llm_local"
    assert e2b.is_active_default is False
    assert e2b.approx_gb == 3.2
    assert "mradermacher/translategemma-4b-it-GGUF" not in specs

    ct2_calls: list[tuple[str, str]] = []
    hf_calls: list[tuple[str, str]] = []
    gguf_calls: list[tuple[str, str, str]] = []

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper.utils",
        SimpleNamespace(download_model=lambda mid, cache_dir: ct2_calls.append((mid, cache_dir))),
    )
    monkeypatch.setitem(
        sys.modules,
        "huggingface_hub",
        SimpleNamespace(
            snapshot_download=lambda mid, cache_dir: hf_calls.append((mid, cache_dir)),
            hf_hub_download=lambda **kwargs: gguf_calls.append(
                (kwargs["repo_id"], kwargs["filename"], kwargs["cache_dir"])
            ),
        ),
    )

    ModelStorageService._default_download("quantumcookie/anime-whisper-ct2-fp16", "asr", tmp_path)
    ModelStorageService._default_download("Qwen/Qwen3-ASR-0.6B-hf", "asr", tmp_path)
    ModelStorageService._default_download("bullerwins/translategemma-12b-it-GGUF", "llm", tmp_path)
    ModelStorageService._default_download("IndexTeam/Index-Translate-9B-GGUF", "llm", tmp_path)
    ModelStorageService._default_download("17slever17/translate-gemma-4-sub-e2b-GGUF", "llm", tmp_path)

    assert ct2_calls == [("quantumcookie/anime-whisper-ct2-fp16", str(tmp_path))]
    assert hf_calls == [("Qwen/Qwen3-ASR-0.6B-hf", str(tmp_path))]
    assert gguf_calls == [
        ("bullerwins/translategemma-12b-it-GGUF", "translategemma-12b-it-Q4_K_M.gguf", str(tmp_path)),
        ("IndexTeam/Index-Translate-9B-GGUF", "Index-Translate-9B.Q4_K_M.gguf", str(tmp_path)),
        ("17slever17/translate-gemma-4-sub-e2b-GGUF", "translate_gemma4_sub-E2B-Q4_K_XL.gguf", str(tmp_path)),
    ]

    retired = ModelStorageService(settings, downloader_fn=lambda *args: pytest.fail("Retired model must not download"))
    with pytest.raises(ValueError, match="지원 목록에서 제외"):
        retired.start_download("mradermacher/translategemma-4b-it-GGUF")


def test_asr_registry_returns_qwen3_asr_adapter(tmp_path: Path) -> None:
    registry = AsrEngineRegistry(models_cache_dir=tmp_path)
    eng1 = registry.get_engine("qwen3_asr")
    eng2 = registry.get_engine("qwen3_asr")
    assert isinstance(eng1, Qwen3AsrAdapter)
    assert eng1 is eng2


def test_qwen3_asr_adapter_transcribe_stream_vad_and_unload(tmp_path: Path, monkeypatch) -> None:
    wav_path = tmp_path / "sample.wav"
    _write_pcm16_wav(wav_path, np.zeros(16000 * 6, dtype=np.float32), sr=16000)

    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda audio, vad_options=None, sampling_rate=16000: [
            {"start": 0, "end": 32000},
            {"start": 40000, "end": 64000},
            {"start": 72000, "end": 96000},
        ],
    )

    fake_model = _FakeModel()
    fake_proc = _FakeProcessor(
        responses=[
            {"language": "Japanese", "transcription": "おはようございます。"},
            {"language": "Japanese", "transcription": "ご視聴ありがとうございました。"},  # 환각 필터 대상
            {"language": "Japanese", "transcription": "今日も始めましょう。"},
        ]
    )
    adapter = Qwen3AsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(
        adapter,
        "_get_or_load_model",
        lambda model_name, device, compute_type: (fake_model, fake_proc, "cpu", "float32"),
    )
    adapter._model = fake_model
    adapter._processor = fake_proc

    detected: list[tuple[str, float]] = []
    options = PipelineOptions(
        video_path=wav_path,
        asr_backend="qwen3_asr",
        asr_preset="qwen3_asr_fast",
        source_lang="auto",
        enable_hallucination_filter=True,
    )
    segments = list(
        adapter.transcribe_stream(
            wav_path,
            options,
            on_detected_language=lambda lang, prob: detected.append((lang, prob)),
        )
    )

    assert len(segments) == 2
    assert segments[0].index == 1
    assert segments[0].start_sec == pytest.approx(0.0)
    assert segments[0].end_sec == pytest.approx(2.0)
    assert segments[0].text == "おはようございます。"
    assert segments[0].language == "ja"
    assert segments[1].index == 2
    assert segments[1].start_sec == pytest.approx(4.5)
    assert segments[1].end_sec == pytest.approx(6.0)
    assert segments[1].text == "今日も始めましょう。"
    assert detected == [("ja", 1.0)]
    assert fake_proc.calls[0]["language"] is None

    released: list[bool] = []
    monkeypatch.setattr("core.infra.asr.qwen3_asr_adapter.release_cuda_memory", lambda: released.append(True))
    adapter.unload()
    assert released == [True]
    assert adapter._model is None
    assert adapter._processor is None


def test_qwen3_asr_adapter_cancel_and_language_norm(tmp_path: Path, monkeypatch) -> None:
    wav_path = tmp_path / "cancel.wav"
    _write_pcm16_wav(wav_path, np.zeros(16000 * 3, dtype=np.float32), sr=16000)

    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda audio, vad_options=None, sampling_rate=16000: [{"start": 0, "end": 32000}],
    )
    adapter = Qwen3AsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(
        adapter,
        "_get_or_load_model",
        lambda model_name, device, compute_type: (_FakeModel(), _FakeProcessor([]), "cpu", "float32"),
    )

    options = PipelineOptions(
        video_path=wav_path,
        asr_backend="qwen3_asr",
        asr_preset="qwen3_asr_pro",
        source_lang="ja",
    )
    segments = list(adapter.transcribe_stream(wav_path, options, cancel_check=lambda: True))
    assert segments == []
    assert normalize_language_code("English") == "en"
    assert normalize_language_code(None, fallback="ko") == "ko"


def test_cli_accepts_nextgen_asr_backend_and_presets() -> None:
    parser = build_parser()
    args = parser.parse_args(["movie.mp4", "--asr-backend", "qwen3_asr", "--preset", "qwen3_asr_pro"])
    assert args.asr_backend == "qwen3_asr"
    assert args.preset == "qwen3_asr_pro"
    assert resolve_asr_backend(args.asr_backend, args.preset) == "qwen3_asr"

    args2 = parser.parse_args(["anime.mkv", "--preset", "anime_whisper"])
    assert resolve_asr_backend(args2.asr_backend, args2.preset) == "faster_whisper"


def test_qwen3_asr_load_audio_decodes_non_16k_stereo_via_ffmpeg(tmp_path: Path) -> None:
    import shutil
    import subprocess

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        pytest.skip("ffmpeg 바이너리가 없어 비표준 WAV 디코딩 테스트를 건너뜁니다.")

    stereo48 = tmp_path / "stereo48.wav"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.0:sample_rate=48000",
            "-ac",
            "2",
            str(stereo48),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    arr = Qwen3AsrAdapter._load_audio_array(stereo48)
    assert arr.dtype == np.float32
    assert arr.ndim == 1
    assert 15500 <= len(arr) <= 16500


def test_parakeet_preset_backend_and_int8_download_filter(tmp_path: Path, monkeypatch) -> None:
    english = ASR_PRESETS["english_fast"]
    assert english["model"] == "istupakov/parakeet-tdt-0.6b-v3-onnx"
    assert english["backend"] == "parakeet_onnx"
    assert resolve_asr_backend("faster_whisper", "english_fast") == "parakeet_onnx"
    assert resolve_asr_backend("whisperjav_cli", "english_fast") == "whisperjav_cli"

    from core.infra.asr.parakeet_adapter import PARAKEET_INT8_ALLOW_PATTERNS, ParakeetOnnxAsrAdapter
    from core.infra.asr.registry import AsrEngineRegistry

    registry = AsrEngineRegistry(models_cache_dir=tmp_path)
    engine = registry.get_engine("parakeet_onnx")
    assert isinstance(engine, ParakeetOnnxAsrAdapter)

    snapshot_calls: list[tuple[str, str, list[str] | None]] = []
    monkeypatch.setitem(
        sys.modules,
        "faster_whisper.utils",
        SimpleNamespace(download_model=lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not call ct2"))),
    )
    monkeypatch.setitem(
        sys.modules,
        "huggingface_hub",
        SimpleNamespace(
            snapshot_download=lambda repo_id, cache_dir=None, allow_patterns=None: (
                snapshot_calls.append((repo_id, str(cache_dir), allow_patterns)) or str(tmp_path)
            ),
            hf_hub_download=lambda **_kw: None,
        ),
    )

    ModelStorageService._default_download("istupakov/parakeet-tdt-0.6b-v3-onnx", "asr", tmp_path)
    assert len(snapshot_calls) == 1
    assert snapshot_calls[0][0] == "istupakov/parakeet-tdt-0.6b-v3-onnx"
    assert snapshot_calls[0][2] == list(PARAKEET_INT8_ALLOW_PATTERNS)


def test_parakeet_tokens_to_words_and_transcribe_stream(tmp_path: Path, monkeypatch) -> None:
    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter, tokens_to_words

    words = tokens_to_words(
        ["\u2581Hello", ",", "\u2581world", "!"],
        [0.10, 0.35, 0.42, 0.78],
        offset_sec=1.0,
        max_end_sec=2.0,
    )
    assert [w.text for w in words] == ["Hello,", "world!"]
    assert words[0].start_sec == 1.1
    assert words[1].end_sec <= 2.0

    wav_path = tmp_path / "en_sample.wav"
    _write_pcm16_wav(wav_path, np.zeros(16000 * 3, dtype=np.float32), sr=16000)
    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda audio, vad_options=None, sampling_rate=16000: [{"start": 0, "end": 32000}],
    )

    class _FakeParakeetModel:
        def recognize(self, audio, sample_rate=16000):
            return SimpleNamespace(
                text="Hello, world! Testing Parakeet.",
                tokens=["\u2581Hello", ",", "\u2581world", "!", "\u2581Test", "ing", "\u2581Parakeet", "."],
                timestamps=[0.1, 0.3, 0.4, 0.7, 0.9, 1.0, 1.2, 1.6],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda model_name: _FakeParakeetModel())

    detected: list[tuple[str, float]] = []
    options = PipelineOptions(
        video_path=wav_path,
        asr_backend="parakeet_onnx",
        asr_preset="english_fast",
        source_lang="en",
    )
    segments = list(
        adapter.transcribe_stream(
            wav_path,
            options,
            on_detected_language=lambda lang, prob: detected.append((lang, prob)),
        )
    )
    assert detected == [("en", 1.0)]
    assert len(segments) >= 1
    joined = " ".join(seg.text for seg in segments)
    assert "Hello, world!" in joined
    assert "Testing Parakeet." in joined
    assert all(seg.language == "en" for seg in segments)
    adapter.unload()


def test_parakeet_load_audio_decodes_non_16k_stereo_via_ffmpeg(tmp_path: Path) -> None:
    import shutil
    import subprocess

    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        pytest.skip("ffmpeg 바이너리가 없어 비표준 WAV 디코딩 테스트를 건너뜁니다.")

    stereo48 = tmp_path / "stereo48.wav"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.0:sample_rate=48000",
            "-ac",
            "2",
            str(stereo48),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    arr = ParakeetOnnxAsrAdapter._load_audio_array(stereo48)
    assert arr.dtype == np.float32
    assert arr.ndim == 1
    assert 15500 <= len(arr) <= 16500


def test_parakeet_recovers_undecoded_speech_tail_when_decoder_stops_early(tmp_path: Path, monkeypatch) -> None:
    import wave
    from types import SimpleNamespace

    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter

    sr = 16000
    wav_path = tmp_path / "early_stop.wav"
    audio = np.ones(sr * 6, dtype=np.float32) * 0.25
    pcm = (audio * 32767.0).astype(np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())

    import faster_whisper.vad as fw_vad

    monkeypatch.setattr(fw_vad, "get_speech_timestamps", lambda *a, **k: [{"start": 0, "end": sr * 6}])

    calls: list[int] = []

    class _EarlyStopParakeetModel:
        def recognize(self, arr: np.ndarray, sample_rate: int = 16000):
            calls.append(len(arr))
            if len(calls) == 1:
                return SimpleNamespace(
                    text="First half sentence.",
                    tokens=["\u2581First", "\u2581half", "\u2581sentence", "."],
                    timestamps=[0.1, 0.5, 0.9, 1.4],
                )
            return SimpleNamespace(
                text="Second recovered sentence.",
                tokens=["\u2581Second", "\u2581recovered", "\u2581sentence", "."],
                timestamps=[0.3, 0.9, 1.8, 2.5],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    monkeypatch.setattr(adapter, "_get_or_load_model", lambda model_name: _EarlyStopParakeetModel())
    opts = PipelineOptions(
        video_path=wav_path,
        asr_backend="parakeet_onnx",
        asr_preset="english_fast",
        source_lang="en",
    )
    segs = list(adapter.transcribe_stream(wav_path, opts))
    joined = " ".join(s.text for s in segs)
    assert len(calls) >= 2
    assert "First half sentence." in joined
    assert "Second recovered sentence." in joined


def test_parakeet_strips_tdt_silence_burst_hallucination_while_preserving_voiced_tail(tmp_path: Path, monkeypatch) -> None:
    import numpy as np
    from types import SimpleNamespace
    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter

    sr = 16000
    # 0.0~0.50초: "I think" 유성음, 0.55~1.05초: 완전 무음
    audio = np.zeros(int(1.05 * sr), dtype=np.float32)
    t_speech = np.arange(int(0.45 * sr), dtype=np.float32) / float(sr)
    audio[int(0.05 * sr) : int(0.50 * sr)] = (0.18 * np.sin(2.0 * np.pi * 210.0 * t_speech)).astype(np.float32)

    class _FakeWin:
        start_sec = 487.530
        end_sec = 488.580
        def __init__(self, arr: np.ndarray) -> None:
            self.audio = arr

    class _BurstParakeetModel:
        def recognize(self, arr, sample_rate=16000):
            return SimpleNamespace(
                text="I think it's a very good thing.",
                tokens=["\u2581I", "\u2581think", "\u2581it's", "\u2581a", "\u2581very", "\u2581good", "\u2581thing."],
                timestamps=[0.24, 0.40, 0.88, 0.88, 0.88, 0.88, 0.89],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    raw_text, words = adapter._recognize_window_with_recovery(_BurstParakeetModel(), _FakeWin(audio))
    assert raw_text == "I think"
    assert [w.text for w in words] == ["I", "think"]

    # 반대로 뒤쪽 꼬리에 실제 음성 에너지가 존재하면 빠른 발화여도 보존해야 함
    voiced_audio = audio.copy()
    t_tail = np.arange(int(0.30 * sr), dtype=np.float32) / float(sr)
    voiced_audio[int(0.70 * sr) : int(1.00 * sr)] = (0.15 * np.sin(2.0 * np.pi * 190.0 * t_tail)).astype(np.float32)
    raw_voiced, words_voiced = adapter._recognize_window_with_recovery(_BurstParakeetModel(), _FakeWin(voiced_audio))
    assert "good" in raw_voiced
    assert len(words_voiced) == 7


def test_parakeet_recovers_empty_active_speech_window_with_symmetric_padding(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter

    sr = 16000
    dur_sec = 4.0
    t_arr = np.arange(int(dur_sec * sr), dtype=np.float32) / float(sr)
    # 시작 직후(0.0초)부터 발화가 계속 이어져 선두 무음이 0.18초 미만인 활성 윈도우
    active_audio = (0.20 * np.sin(2.0 * np.pi * 220.0 * t_arr)).astype(np.float32)

    class _FakeWin:
        start_sec = 0.0
        end_sec = dur_sec

        def __init__(self, arr: np.ndarray) -> None:
            self.audio = arr

    calls: list[int] = []

    class _PadSensitiveParakeetModel:
        def recognize(self, arr: np.ndarray, sample_rate: int = 16000):
            calls.append(len(arr))
            # 비패딩 원본(len == 64000)은 TDT INT8 빈 출력('') 붕괴 재현, 양측 패딩 시 정상 복구
            if len(arr) <= int(dur_sec * sr):
                return SimpleNamespace(text="", tokens=[], timestamps=[])
            # 패딩 오프셋(0.10s)이 반영되어 0.04s 위치에 시작 토큰 배치
            return SimpleNamespace(
                text="As opposed to running workshops in places.",
                tokens=["\u2581As", "\u2581opposed", "\u2581to", "\u2581running", "\u2581workshops."],
                timestamps=[0.04, 0.25, 0.80, 1.15, 2.20],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    raw_text, words = adapter._recognize_window_with_recovery(_PadSensitiveParakeetModel(), _FakeWin(active_audio))

    assert len(calls) >= 2
    assert "workshops" in raw_text
    assert [w.text for w in words] == ["As", "opposed", "to", "running", "workshops."]
    assert words[0].start_sec >= 0.0
    assert words[-1].end_sec <= dur_sec


def test_parakeet_recovers_empty_active_speech_window_via_split_fallback(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter

    sr = 16000
    dur_sec = 6.0
    t_arr = np.arange(int(dur_sec * sr), dtype=np.float32) / float(sr)
    active_audio = (0.18 * np.sin(2.0 * np.pi * 210.0 * t_arr)).astype(np.float32)

    class _FakeWin:
        start_sec = 10.0
        end_sec = 16.0

        def __init__(self, arr: np.ndarray) -> None:
            self.audio = arr

    split_calls: list[int] = []

    class _SplitFallbackParakeetModel:
        def recognize(self, arr: np.ndarray, sample_rate: int = 16000):
            split_calls.append(len(arr))
            # 전체 길이(>= 5.8s)는 원본/패딩 모두 빈 문자열을 반환하는 극단 케이스
            if len(arr) >= int(5.8 * sr):
                return SimpleNamespace(text="", tokens=[], timestamps=[])
            # 절반 분할(~3.3s + 패딩) 호출에 순서대로 앞/뒤 구간 반환
            half_idx = sum(1 for n in split_calls if n < int(5.8 * sr))
            if half_idx == 1:
                return SimpleNamespace(
                    text="First half clause many",
                    tokens=["\u2581First", "\u2581half", "\u2581clause", "\u2581many"],
                    timestamps=[0.20, 0.80, 1.50, 2.85],
                )
            return SimpleNamespace(
                text="many times before.",
                tokens=["\u2581many", "\u2581times", "\u2581before."],
                timestamps=[0.20, 0.90, 1.80],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    raw_text, words = adapter._recognize_window_with_recovery(_SplitFallbackParakeetModel(), _FakeWin(active_audio))

    assert "First half clause many times before." == raw_text
    assert [w.text for w in words] == ["First", "half", "clause", "many", "times", "before."]


def test_parakeet_tokens_to_words_caps_span_splits_numbers_and_recovers_skip_gap(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from core.domain.models import AsrWord
    from core.infra.asr.coverage_guard import find_uncovered_speech_gaps
    from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter, tokens_to_words

    # 1) 5초 이상 발화가 건너뛰어진 경우 직전 단어('together.')가 5.5s로 부풀어 CoverageGuard를 가리지 않아야 함
    sr = 16000
    dur_sec = 7.0
    t_arr = np.arange(int(dur_sec * sr), dtype=np.float32) / float(sr)
    audio = (0.18 * np.sin(2.0 * np.pi * 210.0 * t_arr)).astype(np.float32)
    words_gap = tokens_to_words(
        ["\u2581together", ".", "\u2581I"],
        [0.20, 0.35, 5.80],
        offset_sec=20.0,
        max_end_sec=27.0,
    )
    assert words_gap[0].end_sec < 21.0
    gaps = find_uncovered_speech_gaps(
        audio,
        sr,
        [SimpleNamespace(start_sec=0.0, end_sec=7.0)],
        [AsrWord(w.text, w.start_sec - 20.0, w.end_sec - 20.0, 1.0) for w in words_gap],
        min_gap_sec=1.25,
    )
    assert len(gaps) == 1 and gaps[0].duration_sec >= 4.0

    # 2) SentencePiece 숫자·화폐 앞 공백 누락 분리 + 기술 약어/모델명(CO2, MP3, Qwen3) 보존
    words_num = tokens_to_words(
        ["\u2581around", "$", "27", "\u2581by", "1600", "\u2581over", "90%", "\u2581CO", "2", "\u2581Qwen", "3"],
        [0.1, 0.3, 0.4, 0.7, 0.9, 1.2, 1.4, 1.7, 1.8, 2.1, 2.2],
        offset_sec=0.0,
    )
    assert [w.text for w in words_num] == ["around", "$27", "by", "1600", "over", "90%", "CO2", "Qwen3"]

    # 3) TDT 서브워드 스킵 갭('bloc' 0.56s -> 'porter') 감지 시 무음 패딩 재인식으로 온전한 단어 복원
    win3_dur = 3.8
    win3_audio = audio[: int(win3_dur * sr)].copy()

    class _FakeWin:
        start_sec = 15.5
        end_sec = 15.5 + win3_dur
        def __init__(self, arr: np.ndarray) -> None:
            self.audio = arr

    class _SkipGapParakeetModel:
        def recognize(self, arr: np.ndarray, sample_rate: int = 16000):
            if len(arr) <= int(win3_dur * sr):
                return SimpleNamespace(
                    text="it blocporter proteins",
                    tokens=["\u2581it", "\u2581blo", "c", "por", "ter", "\u2581proteins"],
                    timestamps=[1.8, 2.0, 2.24, 2.80, 2.96, 3.20],
                )
            return SimpleNamespace(
                text="it blocks transporter proteins",
                tokens=["\u2581it", "\u2581blo", "cks", "\u2581transp", "orter", "\u2581proteins"],
                timestamps=[1.95, 2.15, 2.40, 2.55, 2.90, 3.30],
            )

    adapter = ParakeetOnnxAsrAdapter(models_cache_dir=tmp_path)
    rec_txt, rec_words = adapter._recognize_window_with_recovery(_SkipGapParakeetModel(), _FakeWin(win3_audio))
    assert "blocks transporter" in rec_txt
    assert [w.text for w in rec_words] == ["it", "blocks", "transporter", "proteins"]


# ══════════════════════════════════════════════════════════════════════════════
# [test_nextgen_asr_and_sortformer.py]
# ══════════════════════════════════════════════════════════════════════════════

import math
import struct
import wave
from pathlib import Path

import numpy as np
import pytest

from config import ASR_PRESETS, resolve_asr_backend
from core.domain.models import AsrSegment, PipelineOptions
from core.infra.asr.crisper_whisper_adapter import (
    CrisperWhisperAsrAdapter,
    apply_transcription_policy,
)
from core.infra.asr.nextgen_streaming_adapters import (
    MoonshineV2AsrAdapter,
    VibeVoiceAsrAdapter,
    parse_vibevoice_output,
    slice_wav_streaming_windows,
)
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.asr.speaker_diarizer import (
    ArrivalOrderSpeakerCache,
    OnlineSpeakerClusterer,
    SortformerNeMoDiarizer,
)


def _unit_vec(dim: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(dim).astype(np.float32)
    return v / float(np.linalg.norm(v))


def _noisy_variant(base: np.ndarray, noise_scale: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(base.shape).astype(np.float32)
    noise = noise / max(1e-6, float(np.linalg.norm(noise)))
    v = base + noise_scale * noise
    return v / float(np.linalg.norm(v))


def _write_mono_wav(path: Path, duration_sec: float = 3.2, sample_rate: int = 16000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(duration_sec * sample_rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        buf = bytearray()
        for i in range(n):
            sample = 0.25 * math.sin(2.0 * math.pi * 300.0 * (i / sample_rate))
            buf.extend(struct.pack("<h", int(sample * 32767)))
        wf.writeframes(bytes(buf))
    return path


def test_arrival_order_speaker_cache_prevents_permutation_flip_and_roundtrips() -> None:
    cache = ArrivalOrderSpeakerCache(max_slots=4, anchors_per_speaker=4)
    v_s1 = _unit_vec(192, seed=11)
    v_s2 = _unit_vec(192, seed=29)

    assert cache.register_or_update("S1", v_s1, quality_weight=2.0) == 0
    assert cache.register_or_update("S2", v_s2, quality_weight=1.8) == 1
    assert cache.arrival_order == ["S1", "S2"]

    # 변형 발화에서도 최초 도착 화자 슬롯과의 앵커 유사도가 높게 유지됨
    s1_sim = cache.max_anchor_similarity("S1", _noisy_variant(v_s1, 0.08, seed=101))
    s2_sim = cache.max_anchor_similarity("S2", _noisy_variant(v_s1, 0.08, seed=101))
    assert s1_sim is not None and s2_sim is not None
    assert s1_sim > 0.75 and s1_sim > s2_sim + 0.5

    # 스냅샷 직렬화·복원 검증
    snap = cache.export_state()
    restored = ArrivalOrderSpeakerCache()
    restored.import_state(snap)
    assert restored.arrival_order == ["S1", "S2"]
    assert restored.max_anchor_similarity("S1", v_s1) == pytest.approx(1.0, abs=1e-4)


def test_online_speaker_clusterer_with_arrival_cache_stability() -> None:
    clusterer = OnlineSpeakerClusterer(
        enable_gender=False,
        enable_neural_embedding=True,
        enable_arrival_cache=True,
        max_speakers=4,
    )
    v1 = _unit_vec(192, seed=7)
    v2 = _unit_vec(192, seed=42)

    assert clusterer.assign_embedding(v1, duration_sec=3.0) == "S1"
    assert clusterer.assign_embedding(v2, duration_sec=3.0) == "S2"
    # 여러 청크 건너뛴 뒤 약간 변형된 S1 발화가 들어와도 S1으로 안정 귀속
    assert clusterer.assign_embedding(_noisy_variant(v1, 0.12, seed=99), duration_sec=2.0) == "S1"
    assert clusterer.assign_embedding(_noisy_variant(v2, 0.12, seed=100), duration_sec=2.0) == "S2"

    snap = clusterer.export_arrival_cache()
    assert snap["order"] == ["S1", "S2"]


def test_sortformer_nemo_diarizer_graceful_unavailable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    diarizer = SortformerNeMoDiarizer()
    monkeypatch.setattr(SortformerNeMoDiarizer, "is_available", staticmethod(lambda: False))
    with pytest.raises(RuntimeError, match="nemo_toolkit"):
        diarizer.diarize_file(tmp_path / "dummy.wav")


def test_crisper_whisper_policy_intended_vs_verbatim(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw = "Um, [UH] I think, uh, Context7 works great."
    assert apply_transcription_policy(raw, policy="verbatim", lang="en") == raw
    intended = apply_transcription_policy(raw, policy="intended", lang="en")
    assert "[UH]" not in intended
    assert "Um" not in intended
    assert "Context7 works great." in intended

    adapter = CrisperWhisperAsrAdapter(models_cache_dir=tmp_path)
    fake_segments = [
        AsrSegment(index=1, start_sec=0.0, end_sec=2.0, text=raw, language="en"),
    ]
    from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter

    monkeypatch.setattr(FasterWhisperAsrAdapter, "transcribe_stream", lambda self, *a, **kw: iter(fake_segments))

    opts_intended = PipelineOptions(
        video_path=tmp_path / "v.mp4",
        asr_backend="crisper_whisper",
        asr_preset="crisper_verbatim",
        asr_transcription_policy="intended",
    )
    out_intended = list(adapter.transcribe_stream(tmp_path / "a.wav", opts_intended))
    assert len(out_intended) == 1
    assert "[UH]" not in out_intended[0].text

    opts_verbatim = PipelineOptions(
        video_path=tmp_path / "v.mp4",
        asr_backend="crisper_whisper",
        asr_preset="crisper_verbatim",
        asr_transcription_policy="verbatim",
    )
    out_verbatim = list(adapter.transcribe_stream(tmp_path / "a.wav", opts_verbatim))
    assert out_verbatim[0].text == raw


def test_vibevoice_asr_parsing_and_stream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 1) JSON 포맷 파싱
    segs_json = parse_vibevoice_output(
        {
            "language": "en",
            "segments": [
                {"start": 0.5, "end": 3.2, "speaker": "Speaker 1", "text": "Welcome to SnapPlayer."},
                {"start": 3.5, "end": 6.0, "speaker": "Speaker 2", "text": "Thanks for having me."},
            ],
        }
    )
    assert len(segs_json) == 2
    assert segs_json[0].speaker == "S1"
    assert segs_json[1].speaker == "S2"

    # 2) 타임스탬프 텍스트 포맷 파싱
    segs_txt = parse_vibevoice_output("[00:01.00 - 00:04.50] Speaker 1: Context7 MCP demo")
    assert len(segs_txt) == 1
    assert segs_txt[0].start_sec == 1.0 and segs_txt[0].end_sec == 4.5
    assert segs_txt[0].speaker == "S1"

    # 3) 어댑터 스트림 호출
    adapter = VibeVoiceAsrAdapter(api_url="http://127.0.0.1:8090")
    monkeypatch.setattr(
        adapter,
        "_call_endpoint",
        lambda _p, _o: {
            "language": "en",
            "segments": [{"start": 0.0, "end": 1.8, "speaker": "S1", "text": "Hello VibeVoice"}],
        },
    )
    detected: list[tuple[str, float]] = []
    out = list(
        adapter.transcribe_stream(
            tmp_path / "dummy.wav",
            PipelineOptions(video_path=tmp_path / "v.mp4", source_lang="auto", glossary="VibeVoice=바이브보이스"),
            on_detected_language=lambda l, p: detected.append((l, p)),
        )
    )
    assert len(out) == 1 and out[0].text == "Hello VibeVoice"
    assert detected and detected[0][0] == "en"


def test_moonshine_v2_windowing_and_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    wav_path = _write_mono_wav(tmp_path / "stream.wav", duration_sec=3.2)
    windows = slice_wav_streaming_windows(wav_path, window_sec=2.0, stride_sec=1.5)
    assert len(windows) == 2
    assert windows[0][0] == pytest.approx(0.0, abs=0.01)
    assert windows[0][1] == pytest.approx(2.0, abs=0.01)

    adapter = MoonshineV2AsrAdapter(window_sec=2.0, stride_sec=1.5)
    monkeypatch.setattr(adapter, "_transcribe_window", lambda _chunk, _model: "streaming hello")
    segs = list(adapter.transcribe_stream(wav_path, PipelineOptions(video_path=tmp_path / "v.mp4", source_lang="en")))
    assert len(segs) == 2
    assert segs[0].text == "streaming hello"

    # 레지스트리 및 프리셋 라우팅 검증
    reg = AsrEngineRegistry(models_cache_dir=tmp_path, vibevoice_api_url="http://127.0.0.1:8090")
    assert reg.get_engine("crisper_whisper").engine_id == "crisper_whisper"
    assert reg.get_engine("vibevoice_asr").engine_id == "vibevoice_asr"
    assert reg.get_engine("moonshine_v2").engine_id == "moonshine_v2"
    assert resolve_asr_backend("faster_whisper", "crisper_verbatim") == "crisper_whisper"
    assert resolve_asr_backend("faster_whisper", "vibevoice_asr") == "vibevoice_asr"
    assert resolve_asr_backend("faster_whisper", "moonshine_v2") == "moonshine_v2"
    assert "crisper_verbatim" in ASR_PRESETS
    assert "vibevoice_asr" in ASR_PRESETS
    assert "moonshine_v2" in ASR_PRESETS


# ══════════════════════════════════════════════════════════════════════════════
# [test_firered_vad.py]
# ══════════════════════════════════════════════════════════════════════════════

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from core.infra.asr import speech_profile
from core.infra.asr.firered_vad import (
    FireRedVadOnnxDetector,
    FireRedVadPostprocessor,
)


def test_firered_postprocessor_4state_hysteresis_filters_spikes_and_bridges_short_pauses() -> None:
    sr = 16000
    # 총 400프레임 (4.0초, 1프레임=10ms=160샘플)
    probs = np.zeros(400, dtype=np.float32)
    # 0.30~0.34s (4프레임): 순간 클릭 스파이크 -> min_speech_frames=12 미만이라 무시되어야 함
    probs[30:34] = 0.92
    # 1.00~1.80s (80프레임): 실제 발화 + 중간 1.40~1.48s (8프레임) 짧은 숨 고르기
    probs[100:140] = 0.90
    probs[140:148] = 0.05  # min_silence_frames=20 미만이라 하나의 발화로 유지되어야 함
    probs[148:180] = 0.88
    # 2.80~3.40s (60프레임): 두 번째 실제 발화
    probs[280:340] = 0.85

    post = FireRedVadPostprocessor(
        smooth_window_size=3,
        speech_threshold=0.40,
        min_speech_frames=12,
        min_silence_frames=20,
        speech_pad_frames=10,
    )
    spans = post.probs_to_speech_timestamps(probs, total_samples=4 * sr, sample_rate=sr)
    assert len(spans) == 2

    s0_sec = (spans[0]["start"] / sr, spans[0]["end"] / sr)
    s1_sec = (spans[1]["start"] / sr, spans[1]["end"] / sr)
    # 스파이크(0.30s)는 무시되고 1.00~1.80s 구간이 패딩 포함 단일 구간으로 병합되어야 함
    assert 0.85 <= s0_sec[0] <= 1.05
    assert 1.85 <= s0_sec[1] <= 1.98
    assert 2.65 <= s1_sec[0] <= 2.85
    assert 3.45 <= s1_sec[1] <= 3.60


def test_firered_onnx_detector_fbank_cmvn_and_long_audio_block_chunking(tmp_path: Path, monkeypatch) -> None:
    sr = 16000
    cmvn_file = tmp_path / "cmvn.json"
    cmvn_file.write_text(
        json.dumps({"dim": 80, "means": [12.0] * 80, "inverse_std_variances": [0.25] * 80}),
        encoding="utf-8",
    )
    onnx_file = tmp_path / "model.onnx"
    onnx_file.write_bytes(b"fake-onnx")

    seen_shapes: list[tuple[int, int, int]] = []

    class _FakeSess:
        def get_inputs(self):
            return [SimpleNamespace(name="input")]

        def get_outputs(self):
            return [SimpleNamespace(name="output")]

        def run(self, out_names, feed):
            arr = feed["input"]
            seen_shapes.append(tuple(arr.shape))
            t_len = arr.shape[1]
            probs = np.zeros((1, t_len, 1), dtype=np.float32)
            # 특징 평균이 큰(발화 에너지 구간) 프레임만 높은 확률 반환
            active = arr.mean(axis=-1) > -2.0
            probs[0, active[0], 0] = 0.92
            return [probs]

    import onnxruntime as rt

    monkeypatch.setattr(rt, "InferenceSession", lambda *a, **k: _FakeSess())

    det = FireRedVadOnnxDetector(models_cache_dir=tmp_path)
    monkeypatch.setattr(det, "_download_asset", lambda fn: onnx_file if fn == "model.onnx" else cmvn_file)

    # 130초 장시간 오디오(>120s 블록 분할 테스트): 10~15초와 122~126초에만 유성음
    dur_sec = 130
    audio = np.zeros(dur_sec * sr, dtype=np.float32)
    t_sp1 = np.arange(5 * sr, dtype=np.float32) / float(sr)
    audio[10 * sr : 15 * sr] = (0.30 * np.sin(2.0 * np.pi * 220.0 * t_sp1)).astype(np.float32)
    t_sp2 = np.arange(4 * sr, dtype=np.float32) / float(sr)
    audio[122 * sr : 126 * sr] = (0.30 * np.sin(2.0 * np.pi * 240.0 * t_sp2)).astype(np.float32)

    spans = det.get_speech_timestamps(
        audio,
        sampling_rate=sr,
        threshold=0.40,
        min_speech_duration_ms=140,
        min_silence_duration_ms=250,
        speech_pad_ms=150,
    )
    assert len(seen_shapes) == 2  # 120s 블록 + 잔여 10s(좌측 2s 컨텍스트 포함) 2회 추론
    assert len(spans) == 2
    assert 9.5 <= spans[0]["start"] / sr <= 10.2
    assert 14.8 <= spans[0]["end"] / sr <= 15.5
    assert 121.5 <= spans[1]["start"] / sr <= 122.2
    assert 125.8 <= spans[1]["end"] / sr <= 126.5


def test_detect_speech_windows_routes_firered_and_falls_back_to_silero(monkeypatch) -> None:
    sr = 16000
    audio = np.ones(sr * 4, dtype=np.float32) * 0.2

    class _FakeFireRed:
        default_threshold = 0.40

        def get_speech_timestamps(self, arr, **kw):
            return [{"start": int(0.5 * sr), "end": int(3.2 * sr)}]

    monkeypatch.setattr(
        "core.infra.asr.firered_vad.get_shared_firered_vad_detector",
        lambda: _FakeFireRed(),
    )
    monkeypatch.setattr(speech_profile, "_is_silero_monkeypatched", lambda: False)

    wins_fr = speech_profile.detect_speech_windows(audio, sample_rate=sr, vad_backend="firered")
    assert len(wins_fr) == 1
    assert 0.40 <= wins_fr[0].start_sec <= 0.55
    assert 3.15 <= wins_fr[0].end_sec <= 3.30

    # FireRedVAD가 예외를 내면 Silero VAD로 투명하게 폴백해야 함
    class _BrokenFireRed:
        default_threshold = 0.40

        def get_speech_timestamps(self, arr, **kw):
            raise RuntimeError("offline")

    monkeypatch.setattr(
        "core.infra.asr.firered_vad.get_shared_firered_vad_detector",
        lambda: _BrokenFireRed(),
    )
    import faster_whisper.vad as fw_vad

    monkeypatch.setattr(
        fw_vad,
        "get_speech_timestamps",
        lambda *a, **k: [{"start": int(1.0 * sr), "end": int(2.5 * sr)}],
    )
    wins_fb = speech_profile.detect_speech_windows(audio, sample_rate=sr, vad_backend="firered")
    assert len(wins_fb) == 1
    assert 0.90 <= wins_fb[0].start_sec <= 1.05
    assert 2.45 <= wins_fb[0].end_sec <= 2.60
