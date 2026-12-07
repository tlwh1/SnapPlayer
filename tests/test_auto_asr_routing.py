"""초반 언어 자동 인지(유튜브 원어 트랙 + 무VRAM CPU ONNX LID) 및 무스왑 ASR 자동 라우팅 테스트."""

from __future__ import annotations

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
