"""자동 언어 통합 프리셋(auto + Large-v3), VAD 발화 구간 언어 프로브, 세션 언어 고정 테스트."""

from __future__ import annotations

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


def _wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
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
        assert _wait_until(lambda: len(asr_a.seen_source_langs) >= 2 and sess_a.detected_language == "en", timeout=6.0)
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
        assert _wait_until(lambda: len(asr_b.seen_source_langs) >= 3, timeout=6.0)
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
