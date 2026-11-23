"""2순위(Silero VAD·에너지 최저점 분할·Qwen3 강제 정렬) 및 3순위(병렬 웜업·SSE 부분 스트리밍·비동기 2-Tier 검수) 단위 테스트."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
import sys
from typing import Callable, Optional

import numpy as np

from core.domain.interfaces import (
    AudioExtractorInterface,
    AsrEngineInterface,
    TranslatorInterface,
)
from core.domain.models import (
    AsrSegment,
    AsrWord,
    LivePlayerOptions,
    MediaInfo,
    PipelineOptions,
)
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter
from core.infra.asr.qwen3_aligner import Qwen3ForcedAligner
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.asr.vad_segmenter import (
    align_text_by_punctuation_and_energy,
    build_aligned_segments,
    detect_speech_windows,
    find_energy_valley_split,
)
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
from core.infra.translation.registry import TranslatorRegistry
from core.service.live_player_service import LivePlayerSession
from core.service.translation_helper import translate_chunk_with_cache
from config import AppSettings


def test_find_energy_valley_split_prefers_quiet_gap() -> None:
    sr = 16000
    t = np.linspace(0.0, 5.0, sr * 5, endpoint=False, dtype=np.float32)
    audio = np.sin(2 * np.pi * 440.0 * t).astype(np.float32) * 0.5
    # 3.1~3.35초 구간에 명확한 무음 휴지 생성
    audio[int(3.1 * sr) : int(3.35 * sr)] = 0.0005

    split_idx = find_energy_valley_split(audio, sr, min_sec=2.0, max_sec=4.5)
    split_sec = split_idx / float(sr)
    assert 3.05 <= split_sec <= 3.40


def test_detect_speech_windows_splits_long_speech_without_overlap(monkeypatch) -> None:
    sr = 16000
    audio = np.ones(sr * 10, dtype=np.float32) * 0.25
    # 4.8~5.0초 구간 무음 휴지
    audio[int(4.8 * sr) : int(5.0 * sr)] = 0.0

    import faster_whisper.vad as fw_vad

    monkeypatch.setattr(fw_vad, "get_speech_timestamps", lambda *a, **k: [{"start": 0, "end": sr * 10}])

    windows = detect_speech_windows(audio, sample_rate=sr, max_chunk_sec=6.0, pad_sec=0.05)
    assert len(windows) >= 2
    # 첫 번째 분할 경계가 무음 휴지(4.75~5.10초) 부근인지 확인
    assert 4.65 <= windows[0].end_sec <= 5.15
    for prev, nxt in zip(windows, windows[1:]):
        assert prev.end_sec <= nxt.start_sec + 0.001


def test_align_text_by_punctuation_and_energy_distributes_cues() -> None:
    sr = 16000
    audio = np.zeros(sr * 6, dtype=np.float32)
    # 0.2~2.2초: 첫 문장 발화, 2.2~2.7초: 휴지, 2.7~5.6초: 둘째 문장 발화
    audio[int(0.2 * sr) : int(2.2 * sr)] = 0.4
    audio[int(2.7 * sr) : int(5.6 * sr)] = 0.4

    cues = align_text_by_punctuation_and_energy(
        "おはようございます。今日もよろしくお願いします。",
        audio,
        0.0,
        6.0,
        lang="ja",
    )
    assert len(cues) == 2
    assert cues[0][2] == "おはようございます。"
    assert cues[1][2] == "今日もよろしくお願いします。"
    assert cues[0][0] < cues[0][1] <= cues[1][0] < cues[1][1]
    assert 1.8 <= cues[0][1] <= 2.9
    assert len(cues[0][3]) > 0


def test_build_aligned_segments_uses_forced_words_first() -> None:
    words = [
        AsrWord("今日", 0.1, 0.4),
        AsrWord("は。", 0.4, 0.7),
        AsrWord("行く", 1.2, 1.5),
        AsrWord("よ。", 1.5, 1.8),
    ]
    cues = build_aligned_segments("今日は。行くよ。", None, 0.0, 2.0, lang="ja", forced_words=words)
    assert len(cues) == 2
    assert cues[0][2] == "今日は。"
    assert cues[0][0] == 0.1 and cues[0][1] == 0.7
    assert cues[1][2] == "行くよ。"
    assert cues[1][0] == 1.2 and cues[1][1] == 1.8


def test_qwen3_forced_aligner_mock_and_fallback(monkeypatch) -> None:
    aligner_no_dl = Qwen3ForcedAligner(model_id="nonexistent/model-id-for-test", allow_download=False)
    assert aligner_no_dl.is_available() is False
    assert aligner_no_dl.align_words(np.zeros(1600, dtype=np.float32), "hello") is None

    class FakeTensor:
        def __init__(self, shape=(1, 2)):
            self.shape = shape

        def to(self, *args, **kwargs):
            return self

        def is_floating_point(self):
            return False

    class FakeModel:
        config = SimpleNamespace(timestamp_token_id=151705, timestamp_segment_time=80.0)
        dtype = "float32"

        @classmethod
        def from_pretrained(cls, *a, **k):
            return cls()

        def eval(self):
            return self

        def __call__(self, **kwargs):
            return SimpleNamespace(logits="FAKE_LOGITS")

    class FakeProcessor:
        @classmethod
        def from_pretrained(cls, *a, **k):
            return cls()

        def prepare_forced_aligner_inputs(self, audio, transcript, language=None):
            return {"input_ids": FakeTensor()}, [["hello", "world"]]

        def decode_forced_alignment(self, logits, input_ids, word_lists, timestamp_token_id, timestamp_segment_time=None):
            return [[
                {"text": "hello", "start_time": 0.12, "end_time": 0.48},
                {"text": "world", "start_time": 0.52, "end_time": 0.94},
            ]]

    fake_transformers = SimpleNamespace(
        Qwen3ASRForTokenClassification=FakeModel,
        Qwen3ASRProcessor=FakeProcessor,
    )
    monkeypatch.setitem(sys.modules, "transformers", fake_transformers)
    monkeypatch.setattr("core.infra.asr.qwen3_aligner.select_device", lambda _d: "cpu")

    aligner = Qwen3ForcedAligner(model_id="fake/aligner", allow_download=True)
    words = aligner.align_words(np.zeros(16000, dtype=np.float32), "hello world", language="en", offset_sec=10.0)
    assert words is not None
    assert len(words) == 2
    assert words[0].text == "hello"
    assert words[0].start_sec == 10.12
    assert words[1].end_sec == 10.94


def test_faster_whisper_split_preserves_japanese_conjunctions() -> None:
    # 조사/접속어("けど") 앞에서 무리하게 절단하지 않는지 검증
    words = [
        SimpleNamespace(word="これ", start=0.0, end=0.3, probability=0.9),
        SimpleNamespace(word="かなり", start=0.3, end=0.7, probability=0.9),
        SimpleNamespace(word="面白", start=0.7, end=1.1, probability=0.9),
        SimpleNamespace(word="そう", start=1.1, end=1.4, probability=0.9),
        SimpleNamespace(word="だ", start=1.4, end=1.6, probability=0.9),
        SimpleNamespace(word="けど", start=1.6, end=1.9, probability=0.9),
    ]
    seg = SimpleNamespace(text="これかなり面白そうだけど", words=words, avg_logprob=-0.2)
    chunks = FasterWhisperAsrAdapter._split_segment_by_words(seg, max_chars=9)
    assert chunks is not None
    # "けど"만으로 단독 분리되지 않고 앞 절에 붙어야 함
    assert not any(c[2].startswith("けど") for c in chunks)


def test_llama_cpp_translate_batch_emits_subgroup_callbacks(monkeypatch) -> None:
    tr = LlamaCppTranslator(group_size=2, parallel_groups=2)
    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    monkeypatch.setattr(
        tr,
        "_translate_group",
        lambda lines, **kw: [f"KO:{line}" for line in lines],
    )

    partial_calls: list[tuple[list[int], list[str]]] = []
    res = tr.translate_batch(
        ["A", "B", "C", "D"],
        source_lang="en",
        target_lang="ko",
        on_group_translated=lambda idxs, vals: partial_calls.append((idxs, vals)),
    )
    assert res == ["KO:A", "KO:B", "KO:C", "KO:D"]
    assert len(partial_calls) == 2
    flat_idxs = sorted(i for idxs, _ in partial_calls for i in idxs)
    assert flat_idxs == [0, 1, 2, 3]


def test_translate_chunk_with_cache_streams_partials(tmp_path: Path) -> None:
    class StreamingMockTranslator(TranslatorInterface):
        translator_id = "mock_stream"

        def translate_batch(
            self,
            texts: list[str],
            *,
            source_lang: str,
            target_lang: str,
            context_before: Optional[list[str]] = None,
            glossary: Optional[str] = None,
            on_group_translated: Optional[Callable[[list[int], list[str]], None]] = None,
        ) -> list[str]:
            out = [f"번역:{t}" for t in texts]
            if on_group_translated is not None:
                on_group_translated([0], [out[0]])
                on_group_translated([1], [out[1]])
            return out

    cache = SqliteTranslationCache(tmp_path / "cache.sqlite")
    segs = [
        AsrSegment(index=1, start_sec=0.0, end_sec=1.5, text="Hello", language="en"),
        AsrSegment(index=2, start_sec=1.6, end_sec=3.0, text="World", language="en"),
    ]
    streamed: list[list[str]] = []
    final = translate_chunk_with_cache(
        segs,
        StreamingMockTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="mock:1",
        use_cache=True,
        context_before=[],
        on_partial_translated=lambda subs: streamed.append([s.translated_text for s in subs]),
        default_tier="draft",
        defer_cache_write=True,
    )
    assert len(final) == 2
    assert streamed == [["번역:Hello"], ["번역:World"]]
    assert all(s.tier == "draft" for s in final)
    # defer_cache_write=True 일 때 초벌 번역은 영구 캐시에 바로 박히지 않음
    assert cache.get("Hello", "en", "ko", "mock:1|audio-single-cue-v3") is None


def test_live_session_warmup_and_async_2tier_reflection(tmp_path: Path) -> None:
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"fake")

    class DummyAudio(AudioExtractorInterface):
        def probe(self, media_path):
            return MediaInfo(path=Path(media_path), duration_sec=6.0, has_audio=True)

        def extract_wav(self, media_path, output_wav_path, **kwargs):
            output_wav_path.write_bytes(b"RIFF")
            return output_wav_path

    class DummyAsr(AsrEngineInterface):
        engine_id = "dummy"

        def transcribe_stream(self, audio_path, options, *, on_detected_language=None, cancel_check=None):
            if on_detected_language:
                on_detected_language("ja", 0.99)
            yield AsrSegment(index=1, start_sec=0.2, end_sec=1.5, text="おはよう", language="ja")
            yield AsrSegment(index=2, start_sec=1.8, end_sec=3.5, text="元気ですか", language="ja")

    warmup_called = threading.Event()
    tier2_gate = threading.Event()

    class TwoTierTranslator(TranslatorInterface):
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
            res = [f"초벌:{t}" for t in texts]
            if on_group_translated:
                on_group_translated(list(range(len(texts))), res)
            return res

        def refine_batch(self, texts, drafts, *, source_lang, target_lang, context_before=None, glossary=None):
            tier2_gate.wait(timeout=3.0)
            return [f"검수완료:{t}" for t in texts]

    settings = AppSettings(
        models_cache_dir=tmp_path / "models",
        temp_dir=tmp_path / "temp",
        cache_db_path=tmp_path / "cache.db",
    )
    asr_reg = AsrEngineRegistry(settings.models_cache_dir)
    dummy_asr = DummyAsr()
    asr_reg.get_engine = lambda _backend: dummy_asr  # type: ignore[method-assign]
    tr_reg = TranslatorRegistry(settings)
    tr_instance = TwoTierTranslator()
    tr_reg.get_translator = lambda opts: tr_instance  # type: ignore[method-assign]
    opts = LivePlayerOptions(
        video_path=video,
        asr_backend="dummy",
        translator_backend="llm_local",
        source_lang="ja",
        target_lang="ko",
        chunk_sec=8.0,
        reflection_pass=True,
        device="cpu",
    )
    session = LivePlayerSession(
        "sess_tier2",
        opts,
        settings,
        DummyAudio(),
        asr_reg,
        tr_reg,
        SqliteTranslationCache(tmp_path / "tr_cache.db"),
    )

    events: list[dict] = []
    _, q = session.subscribe_with_snapshot()
    session.start()

    draft_at = None
    refined_at = None
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        item = q.get(timeout=2.0)
        if item is None:
            break
        events.append(item)
        if item.get("type") == "subtitle_segment" and draft_at is None:
            draft_at = time.monotonic()
            # Tier-1 초벌 자막이 Tier-2 검수 게이트 해제 전에 즉시 도착해야 함
            tier2_gate.set()
        if item.get("type") == "subtitle_update":
            refined_at = time.monotonic()

    assert warmup_called.is_set()
    sub_events = [e for e in events if e.get("type") == "subtitle_segment"]
    upd_events = [e for e in events if e.get("type") == "subtitle_update"]
    assert len(sub_events) == 2
    assert all(e["segment"]["tier"] == "draft" for e in sub_events)
    assert len(upd_events) == 2
    assert all(e["segment"]["tier"] == "refined" for e in upd_events)
    assert all(e["segment"]["translated_text"].startswith("검수완료:") for e in upd_events)
    assert draft_at is not None and refined_at is not None and refined_at >= draft_at
    # 최종 정렬된 세션 자막도 검수 완료본으로 반영되어야 함
    final_segs = session.get_segments_sorted()
    assert [s.translated_text for s in final_segs] == ["검수완료:おはよう", "검수완료:元気ですか"]


def test_english_preset_tuning_and_contraction_orphan_guard() -> None:
    from config import ASR_PRESETS
    from core.infra.translation.prompt_utils import build_json_translation_messages

    ja_p = ASR_PRESETS["accurate_v3"]
    en_p = ASR_PRESETS["english_fast"]
    assert ja_p["beam_size"] == 5
    assert ja_p["hallucination_silence_threshold"] == 1.2
    assert en_p["beam_size"] == 5
    assert en_p["vad_parameters"]["threshold"] <= 0.30
    assert en_p["hallucination_silence_threshold"] == 1.2

    # 영어 축약어("didn" + "'t") 분리 금지 및 문장 끝 짧은 꼬리("seconds.") 흡수 검증
    words = [
        SimpleNamespace(word=" We", start=0.0, end=0.2, probability=0.95),
        SimpleNamespace(word=" added", start=0.2, end=0.5, probability=0.95),
        SimpleNamespace(word=" filtering", start=0.5, end=0.9, probability=0.95),
        SimpleNamespace(word=" so", start=0.9, end=1.1, probability=0.95),
        SimpleNamespace(word=" it", start=1.1, end=1.2, probability=0.95),
        SimpleNamespace(word=" didn", start=1.2, end=1.4, probability=0.95),
        SimpleNamespace(word="'t", start=1.4, end=1.5, probability=0.95),
        SimpleNamespace(word=" fail", start=1.5, end=1.8, probability=0.95),
        SimpleNamespace(word=" for", start=1.8, end=2.0, probability=0.95),
        SimpleNamespace(word=" two", start=2.0, end=2.2, probability=0.95),
        SimpleNamespace(word=" seconds.", start=2.25, end=2.8, probability=0.95),
    ]
    seg = SimpleNamespace(
        text="We added filtering so it didn't fail for two seconds.",
        words=words,
        avg_logprob=-0.1,
    )
    chunks = FasterWhisperAsrAdapter._split_segment_by_words(seg, max_chars=40)
    assert chunks is not None
    assert not any(c[2].startswith("'t") for c in chunks)
    assert not any(c[2] == "seconds." for c in chunks)

    msgs = build_json_translation_messages(
        ["Did you finish the subtitle pipeline?"],
        src_name="English",
        tgt_name="Korean",
    )
    assert "untranslated foreign common nouns" in msgs[0]["content"]
    assert "subtitle->자막" in msgs[0]["content"]


def test_split_words_hard_pause_and_dead_air_tightening() -> None:
    import numpy as np

    from core.infra.asr.vad_segmenter import (
        compute_chunk_energy_profile,
        split_words_to_cues,
        tighten_segment_to_active_speech,
    )

    # 1) DTW가 무음 앞쪽에 1글자 늘어진 토큰("足" 1.56s)을 붙이고 긴 침묵(6s) 뒤 나머지 토큰이 나오는 사례
    stretched_words = [
        AsrWord(start_sec=0.04, end_sec=1.60, text="足", probability=0.6),
        AsrWord(start_sec=7.64, end_sec=8.10, text="で", probability=0.9),
        AsrWord(start_sec=8.10, end_sec=8.70, text="支えます", probability=0.95),
    ]
    cues = split_words_to_cues(stretched_words, lang="ja", max_chars=24)
    assert len(cues) == 1
    assert cues[0][2] == "足で支えます"
    # 무음 앞쪽에 고정된 0.04s가 아니라 실제 발화 직전으로 끌어와야 함
    assert cues[0][0] >= 7.0

    # 2) hard_pause_gap(>= 0.95s) 이상 침묵이면 앞 조각이 짧아도 분리해야 함
    hard_gap_words = [
        AsrWord(start_sec=0.10, end_sec=0.35, text="はい", probability=0.9),
        AsrWord(start_sec=2.10, end_sec=2.60, text="よろしく", probability=0.95),
    ]
    cues_gap = split_words_to_cues(hard_gap_words, lang="ja", max_chars=24)
    assert len(cues_gap) == 2
    assert [c[2] for c in cues_gap] == ["はい", "よろしく"]

    # 3) 에너지 프로파일 기반 무음 구간 트리밍: 0~3.2s 및 4.3~5.6s 바닥 잡음, 3.2~4.3s 실제 발화
    sr = 16000
    t = np.arange(sr * 6, dtype=np.float32) / sr
    audio = np.sin(2.0 * np.pi * 180.0 * t).astype(np.float32) * 0.01
    speech_mask = (t >= 3.2) & (t <= 4.3)
    audio[speech_mask] = np.sin(2.0 * np.pi * 240.0 * t[speech_mask]).astype(np.float32) * 0.25

    rms_env, hop_sec, noise_floor = compute_chunk_energy_profile(audio, sample_rate=sr)
    words_span = [
        AsrWord(start_sec=0.10, end_sec=0.25, text="あ", probability=0.7),
        AsrWord(start_sec=3.30, end_sec=4.20, text="すごいね", probability=0.95),
    ]
    t_start, t_end, t_words = tighten_segment_to_active_speech(
        0.10,
        5.60,
        text="あすごいね",
        rms_env=rms_env,
        hop_sec=hop_sec,
        noise_floor=noise_floor,
        words=words_span,
    )
    assert t_start >= 2.95
    assert t_end <= 4.60
    assert all(w.start_sec >= t_start - 1e-6 and w.end_sec <= t_end + 1e-6 for w in t_words)


def test_tighten_with_vad_probs_and_hangover_guard():
    """Silero VAD+RMS 결합 게이트가 1.8초 미만 짧은 세그먼트 및 LSTM 잔향 꼬리를 제거해 실제 발화 시작점을 잡아야 한다."""
    from core.infra.asr.vad_segmenter import (
        SpeechProfile,
        compute_chunk_energy_profile,
        detect_speech_onset_in_profile,
        tighten_segment_to_active_speech,
    )

    sr = 16000
    t = np.arange(sr * 3, dtype=np.float32) / sr
    # 0.0~1.05s: 0.01 저음 바닥 잡음, 1.05~1.75s: 실제 발화 (전체 1.45s 세그먼트 < 1.8s)
    audio = np.sin(2.0 * np.pi * 120.0 * t).astype(np.float32) * 0.01
    # 0.42~0.56s 구간에 작은 숨소리/잡음 스파이크 (LSTM 잔향 시뮬레이션)
    puff_mask = (t >= 0.42) & (t <= 0.56)
    audio[puff_mask] = np.sin(2.0 * np.pi * 150.0 * t[puff_mask]).astype(np.float32) * 0.04
    speech_mask = (t >= 1.05) & (t <= 1.75)
    audio[speech_mask] = np.sin(2.0 * np.pi * 260.0 * t[speech_mask]).astype(np.float32) * 0.30

    rms_env, hop_sec, noise_floor = compute_chunk_energy_profile(audio, sample_rate=sr)
    vad_hop = 0.032
    vad_n = int(round(3.0 / vad_hop))
    vad_probs = np.full(vad_n, 0.05, dtype=np.float32)
    # 0.42~0.56s: 잔향 VAD 꼬리 (0.68 -> 0.45), 그 뒤 0.28s+ 공백, 1.05~1.75s: 주 발화 (0.95)
    for i in range(vad_n):
        vt = (i + 0.5) * vad_hop
        if 0.42 <= vt <= 0.56:
            vad_probs[i] = 0.68 if vt < 0.49 else 0.45
        elif 1.05 <= vt <= 1.75:
            vad_probs[i] = 0.95

    t_start, t_end, _ = tighten_segment_to_active_speech(
        0.35,
        1.80,
        text="すごい",
        rms_env=rms_env,
        hop_sec=hop_sec,
        noise_floor=noise_floor,
        vad_probs=vad_probs,
        vad_hop_sec=vad_hop,
    )
    # 0.42~0.56s 잔향 섬과 0.35~1.05s 침묵이 제거되어 ~1.005s 근처로 스냅되어야 함
    assert 0.95 <= t_start <= 1.10
    assert t_end >= 1.65

    profile = SpeechProfile(
        rms_env=rms_env,
        hop_sec=hop_sec,
        noise_floor=noise_floor,
        vad_probs=vad_probs,
        vad_hop_sec=vad_hop,
    )
    abs_onset = detect_speech_onset_in_profile(
        10.35,
        11.80,
        text="すごい",
        profile=profile,
        profile_start_sec=10.0,
    )
    assert 10.95 <= abs_onset <= 11.10


def test_silero_vad_profile_accepts_1d_audio_and_shapes_32ms_frames():
    """compute_chunk_speech_profile이 1D 16kHz 파형에서 오류 없이 32ms VAD 확률을 산출해야 한다."""
    from core.infra.asr.vad_segmenter import compute_chunk_speech_profile

    sr = 16000
    t = np.arange(sr * 2, dtype=np.float32) / sr
    wave = np.zeros_like(t)
    speech_mask = (t >= 0.8) & (t <= 1.6)
    wave[speech_mask] = (
        0.25 * np.sin(2.0 * np.pi * 220.0 * t[speech_mask])
        + 0.12 * np.sin(2.0 * np.pi * 440.0 * t[speech_mask])
    ).astype(np.float32)

    prof = compute_chunk_speech_profile(wave, sample_rate=sr, use_silero=True)
    assert len(prof.rms_env) >= 190
    assert abs(prof.vad_hop_sec - 0.032) < 1e-6
    assert prof.vad_probs.ndim == 1
    assert len(prof.vad_probs) >= 60


def test_stitch_seam_orphan_reanchor_and_coalesce():
    """VAD 이음매 무음 앞단에 고립된 첫 어절('I'm', 'One' 등)이 단독 분할되지 않고 본 발화 직전으로 통합되어야 한다."""
    from core.infra.asr.segment_coalescer import coalesce_asr_segments
    from core.infra.asr.vad_segmenter import split_words_to_cues

    words = [
        AsrWord(start_sec=298.80, end_sec=299.10, text="snow", probability=0.95),
        AsrWord(start_sec=299.10, end_sec=299.55, text="cave.", probability=0.95),
        AsrWord(start_sec=299.93, end_sec=300.35, text="I'm", probability=0.92),
        AsrWord(start_sec=302.90, end_sec=303.25, text="walking", probability=0.96),
        AsrWord(start_sec=303.25, end_sec=303.65, text="around", probability=0.96),
        AsrWord(start_sec=303.65, end_sec=303.80, text="in", probability=0.96),
        AsrWord(start_sec=303.80, end_sec=303.90, text="a", probability=0.96),
        AsrWord(start_sec=303.90, end_sec=304.14, text="circle.", probability=0.96),
    ]
    cues = split_words_to_cues(words, lang="en")
    assert [c[2] for c in cues] == ["snow cave.", "I'm walking around in a circle."]
    assert cues[1][0] >= 302.3

    segs = [
        AsrSegment(
            index=1,
            start_sec=299.902,
            end_sec=300.342,
            text="I'm",
            language="en",
            speaker="화자 2",
            speaker_gender="female",
            speech_onset_sec=299.902,
        ),
        AsrSegment(
            index=2,
            start_sec=302.882,
            end_sec=304.142,
            text="walking around in a circle",
            language="en",
            speaker="화자 1",
            speaker_gender="male",
            speech_onset_sec=302.882,
        ),
        AsrSegment(
            index=3,
            start_sec=307.650,
            end_sec=307.990,
            text="One",
            language="en",
            speech_onset_sec=307.650,
        ),
        AsrSegment(
            index=4,
            start_sec=312.580,
            end_sec=314.620,
            text="of the biggest risks",
            language="en",
            speech_onset_sec=312.580,
        ),
    ]
    merged = coalesce_asr_segments(segs)
    assert len(merged) == 2
    assert merged[0].text == "I'm walking around in a circle"
    assert merged[0].start_sec >= 302.3
    assert merged[0].speech_onset_sec == merged[0].start_sec
    assert merged[0].speaker == "화자 1"
    assert merged[1].text == "One of the biggest risks"
    assert merged[1].start_sec >= 312.0
    assert merged[1].speech_onset_sec == merged[1].start_sec


def test_korean_word_subword_spaces_preserved_and_ufffd_stripped():
    """한국어 Whisper 서브워드 선행 공백은 어절 경계대로 보존하고 깨진 문자(\\ufffd)는 제거해야 한다."""
    from core.infra.asr.vad_segmenter import split_words_to_cues

    words = [
        AsrWord(start_sec=1.00, end_sec=1.30, text=" 어떤", probability=0.95),
        AsrWord(start_sec=1.30, end_sec=1.50, text=" 심\ufffd", probability=0.90),
        AsrWord(start_sec=1.50, end_sec=1.85, text="박수는", probability=0.92),
        AsrWord(start_sec=1.85, end_sec=2.15, text=" 저절로", probability=0.95),
        AsrWord(start_sec=2.15, end_sec=2.50, text=" 낮아진다", probability=0.96),
    ]
    cues = split_words_to_cues(words, lang="ko")
    assert len(cues) == 1
    assert cues[0][2] == "어떤 심박수는 저절로 낮아진다"
    assert "\ufffd" not in cues[0][2]
    assert all("\ufffd" not in w.text for w in cues[0][4])

    # UTF-8 깨짐 직전 잘못된 선행 공백(" \ufffd박수는")이 어절 분리로 남지 않아야 한다.
    words_leading = [
        AsrWord(start_sec=3.00, end_sec=3.30, text=" 심", probability=0.90),
        AsrWord(start_sec=3.30, end_sec=3.65, text=" \ufffd박수는", probability=0.91),
        AsrWord(start_sec=3.65, end_sec=4.00, text=" 낮아진다", probability=0.95),
    ]
    cues_leading = split_words_to_cues(words_leading, lang="ko")
    assert len(cues_leading) == 1
    assert cues_leading[0][2] == "심박수는 낮아진다"


def test_snap_chunk_wav_to_tail_silence_preserves_midword_pause(tmp_path):
    """청크 끝 2초 이내에 명확한 무음 휴지기가 있으면 그 위치로 WAV를 스냅하고, 끝까지 발화 중이면 원본을 유지한다."""
    import wave
    from core.infra.asr.vad_segmenter import load_wav_mono_16k, snap_chunk_wav_to_tail_silence

    sr = 16000
    t = np.arange(sr * 10, dtype=np.float32) / sr
    # 0.5~7.0s 큰 발화 + 7.2~8.4s 무음 휴지기 + 8.6~10.0s 다음 문장 시작(도중 절단될 위험 구간)
    pcm = np.sin(2.0 * np.pi * 180.0 * t).astype(np.float32) * 0.002
    pcm[(t >= 0.5) & (t <= 7.0)] = np.sin(2.0 * np.pi * 240.0 * t[(t >= 0.5) & (t <= 7.0)]).astype(np.float32) * 0.35
    pcm[t >= 8.6] = np.sin(2.0 * np.pi * 240.0 * t[t >= 8.6]).astype(np.float32) * 0.35

    wav_cut = tmp_path / "tail_pause.wav"
    with wave.open(str(wav_cut), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((np.clip(pcm, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())

    snapped = snap_chunk_wav_to_tail_silence(wav_cut, search_tail_sec=2.5, min_chunk_sec=5.5)
    assert snapped is not None
    assert 7.0 <= snapped <= 8.60
    trimmed = load_wav_mono_16k(wav_cut)
    assert trimmed is not None and abs(len(trimmed) / sr - snapped) < 0.02

    # 끝까지 끊임없이 발화 중인 WAV는 조기 절단하지 않아야 한다.
    continuous = np.sin(2.0 * np.pi * 240.0 * t).astype(np.float32) * 0.35
    wav_cont = tmp_path / "continuous.wav"
    with wave.open(str(wav_cont), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((np.clip(continuous, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())

    assert snap_chunk_wav_to_tail_silence(wav_cont, search_tail_sec=2.2, min_chunk_sec=5.5) is None


def test_comma_clause_split_and_backtrack_prevents_dangling_participle():
    """쉼표 뒤 분사/관계사 절은 쉼표에서 분할·유지하고 짧은 부사구 쉼표는 과분할하지 않아야 한다."""
    from core.infra.asr.segment_coalescer import coalesce_asr_segments
    from core.infra.asr.vad_segmenter import split_words_to_cues

    # 1) "..., using" 뒤에 휴지(0.5s)가 오더라도 앞 쉼표로 역추적해 깔끔한 절로 분할
    tokens_1 = [
        ("But", 0.00, 0.20), ("it", 0.21, 0.35), ("also", 0.36, 0.60), ("works", 0.61, 0.90),
        ("the", 0.91, 1.05), ("other", 1.06, 1.35), ("way,", 1.36, 1.75), ("using", 1.78, 2.15),
        ("a", 2.68, 2.75), ("tighter", 2.76, 3.20), ("composition", 3.21, 3.85),
        ("when", 3.86, 4.05), ("you", 4.06, 4.20), ("need", 4.21, 4.45),
        ("more", 4.46, 4.70), ("breathing", 4.71, 5.10), ("space.", 5.11, 5.55),
    ]
    words_1 = [AsrWord(start_sec=s, end_sec=e, text=w, probability=0.95) for w, s, e in tokens_1]
    cues_1 = split_words_to_cues(words_1, lang="en")
    assert [c[2] for c in cues_1] == [
        "But it also works the other way,",
        "using a tighter composition when you need more breathing space.",
    ]

    # coalescer에서도 완결 쉼표 절 + 독립 분사구문은 억지로 합치지 않아야 함
    segs_1 = [
        AsrSegment(index=1, start_sec=cues_1[0][0], end_sec=cues_1[0][1], text=cues_1[0][2], language="en"),
        AsrSegment(index=2, start_sec=cues_1[1][0], end_sec=cues_1[1][1], text=cues_1[1][2], language="en"),
    ]
    assert len(coalesce_asr_segments(segs_1)) == 2

    # 2) 짧은 부사구 쉼표("Without it,")는 쪼개지 않고 1문장으로 유지
    tokens_2 = [
        ("Without", 0.00, 0.35), ("it,", 0.36, 0.65), ("the", 0.70, 0.85), ("whole", 0.86, 1.15),
        ("image", 1.16, 1.50), ("just", 1.51, 1.75), ("feels", 1.76, 2.05), ("cramped.", 2.06, 2.55),
    ]
    words_2 = [AsrWord(start_sec=s, end_sec=e, text=w, probability=0.95) for w, s, e in tokens_2]
    cues_2 = split_words_to_cues(words_2, lang="en")
    assert [c[2] for c in cues_2] == ["Without it, the whole image just feels cramped."]

    # 3) 긴 다절 문장('is that' 뒤 명사절 주어구)은 뒷 절과 함께 가도록 'that' 뒤에서 분리
    tokens_3 = [
        ("So", 0.00, 0.20), ("the", 0.21, 0.35), ("decision", 0.36, 0.80), ("that", 0.81, 1.00),
        ("you", 1.01, 1.15), ("have", 1.16, 1.35), ("to", 1.36, 1.48), ("make", 1.49, 1.75),
        ("is", 1.76, 1.95), ("that", 1.96, 2.15), ("the", 2.20, 2.32), ("elements", 2.33, 2.75),
        ("you", 2.76, 2.90), ("include", 2.91, 3.25), ("in", 3.26, 3.38), ("the", 3.39, 3.50),
        ("image", 3.51, 3.90), ("should", 3.95, 4.20), ("support", 4.21, 4.65), ("it.", 4.66, 4.90),
    ]
    words_3 = [AsrWord(start_sec=s, end_sec=e, text=w, probability=0.95) for w, s, e in tokens_3]
    cues_3 = split_words_to_cues(words_3, lang="en")
    assert [c[2] for c in cues_3] == [
        "So the decision that you have to make is that",
        "the elements you include in the image should support it.",
    ]


def test_detect_speech_windows_supports_forced_split_safety_overlap(monkeypatch) -> None:
    sr = 16000
    audio = np.ones(sr * 10, dtype=np.float32) * 0.25
    audio[int(4.8 * sr) : int(5.0 * sr)] = 0.0

    import faster_whisper.vad as fw_vad

    monkeypatch.setattr(fw_vad, "get_speech_timestamps", lambda *a, **k: [{"start": 0, "end": sr * 10}])
    windows = detect_speech_windows(
        audio,
        sample_rate=sr,
        max_chunk_sec=6.0,
        pad_sec=0.05,
        split_overlap_sec=0.40,
    )
    assert len(windows) >= 2
    assert windows[0].end_sec > windows[1].start_sec
    overlap = round(windows[0].end_sec - windows[1].start_sec, 3)
    assert 0.35 <= overlap <= 0.85
