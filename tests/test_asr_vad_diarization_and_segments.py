"""VAD·강제 정렬 · 화자 분리 · 구절/단어 경계 병합 · 일본어 분절 · 자막 후처리 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_vad_and_alignment.py]
# ══════════════════════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════════════════════
# [test_speaker_diarization.py]
# ══════════════════════════════════════════════════════════════════════════════

import wave
from pathlib import Path

import numpy as np

from config import AppSettings
from core.domain.models import AsrSegment, LivePlayerOptions, PipelineOptions, SavedSessionState, SubtitleSegment
from core.infra.asr.speaker_diarizer import (
    OnlineSpeakerClusterer,
    assign_speakers_to_segments,
    extract_speaker_embedding,
    has_multiple_speakers,
    read_wav_slice_float32,
)
from core.infra.repository.session_state_repo import (
    SqliteSessionStateRepository,
    build_live_state_key,
)
from core.infra.subtitle.postprocessor import postprocess_subtitle_segments
from core.infra.subtitle.writers import (
    AssSubtitleWriter,
    SmiSubtitleWriter,
    SrtSubtitleWriter,
    VttSubtitleWriter,
)
from server import CreateJobRequest, CreatePlayerSessionRequest


def _synth_voice(
    duration_sec: float,
    *,
    f0_hz: float,
    formant_peaks_hz: tuple[float, float, float],
    sr: int = 16000,
    amp: float = 0.45,
) -> np.ndarray:
    """기본 주파수와 포만트 에너지 분포가 다른 합성 음성을 생성합니다."""
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float32) / float(sr)
    # 미세한 자연 억양(vibrato/prosody) 추가
    inst_f0 = f0_hz * (1.0 + 0.03 * np.sin(2.0 * np.pi * 2.1 * t))
    phase = np.cumsum(2.0 * np.pi * inst_f0 / float(sr))

    sig = np.zeros(n, dtype=np.float32)
    max_harm = min(22, int((sr * 0.45) // max(f0_hz, 60.0)))
    f1, f2, f3 = formant_peaks_hz
    for k in range(1, max_harm + 1):
        freq = f0_hz * k
        # 가우시안 포만트 포락선으로 성도 공명 차이 모사
        env = (
            1.2 * np.exp(-0.5 * ((freq - f1) / 140.0) ** 2)
            + 0.85 * np.exp(-0.5 * ((freq - f2) / 220.0) ** 2)
            + 0.45 * np.exp(-0.5 * ((freq - f3) / 320.0) ** 2)
            + 0.15 / k
        )
        sig += float(env) * np.sin(k * phase)

    # 음절 리듬 포락선
    syllable_env = 0.55 + 0.45 * np.sin(2.0 * np.pi * 3.4 * t)
    sig *= syllable_env.astype(np.float32)
    peak = float(np.max(np.abs(sig))) or 1.0
    return (sig / peak * float(amp)).astype(np.float32)


def _write_pcm16_wav(path: Path, samples: np.ndarray, sr: int = 16000) -> Path:
    pcm = np.clip(samples * 32767.0, -32768.0, 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def test_extract_speaker_embedding_silence_and_gain_invariance() -> None:
    assert extract_speaker_embedding(np.zeros(8000, dtype=np.float32), 16000) is None
    assert extract_speaker_embedding(np.ones(1200, dtype=np.float32) * 0.1, 16000) is None

    male_loud = _synth_voice(1.8, f0_hz=115.0, formant_peaks_hz=(520.0, 1080.0, 2350.0), amp=0.6)
    male_quiet = male_loud * 0.25
    female = _synth_voice(1.8, f0_hz=232.0, formant_peaks_hz=(820.0, 1780.0, 2950.0), amp=0.55)

    emb_m1 = extract_speaker_embedding(male_loud, 16000)
    emb_m2 = extract_speaker_embedding(male_quiet, 16000)
    emb_f = extract_speaker_embedding(female, 16000)

    assert emb_m1 is not None and emb_m2 is not None and emb_f is not None
    assert abs(float(np.linalg.norm(emb_m1)) - 1.0) < 1e-4

    same_sim = float(np.dot(emb_m1, emb_m2))
    diff_sim = float(np.dot(emb_m1, emb_f))
    assert same_sim >= 0.96
    assert diff_sim < 0.85
    assert same_sim > diff_sim + 0.12


def test_online_clusterer_alternating_speakers_without_oversplitting() -> None:
    male_a = _synth_voice(1.6, f0_hz=112.0, formant_peaks_hz=(500.0, 1050.0, 2300.0))
    female_a = _synth_voice(1.6, f0_hz=235.0, formant_peaks_hz=(830.0, 1820.0, 2980.0))
    male_b = _synth_voice(1.5, f0_hz=118.0, formant_peaks_hz=(540.0, 1100.0, 2380.0))
    short_noise = _synth_voice(0.32, f0_hz=175.0, formant_peaks_hz=(700.0, 1450.0, 2600.0))
    female_b = _synth_voice(1.5, f0_hz=228.0, formant_peaks_hz=(810.0, 1760.0, 2920.0))

    clusterer = OnlineSpeakerClusterer()
    s1 = clusterer.assign_from_audio(male_a)
    s2 = clusterer.assign_from_audio(female_a)
    s_short = clusterer.assign_from_audio(short_noise, duration_sec=0.32)
    s3 = clusterer.assign_from_audio(male_b)
    s4 = clusterer.assign_from_audio(female_b)

    assert s1 == "S1"
    assert s2 == "S2"
    assert s_short in {"S1", "S2"}  # 0.65초 미만 추임새는 새 화자 S3 생성 금지
    assert s3 == "S1"
    assert s4 == "S2"
    assert clusterer.speaker_count == 2


def test_wav_slice_and_segment_assignment_with_time_offset(tmp_path: Path) -> None:
    male = _synth_voice(2.0, f0_hz=115.0, formant_peaks_hz=(520.0, 1080.0, 2350.0))
    female = _synth_voice(2.0, f0_hz=232.0, formant_peaks_hz=(820.0, 1780.0, 2950.0))
    wav_path = _write_pcm16_wav(tmp_path / "dialog.wav", np.concatenate([male, female, male]))

    sl, sr = read_wav_slice_float32(wav_path, 2.0, 4.0)
    assert sr == 16000
    assert len(sl) == 32000

    # 청크 오프셋(+100초)이 반영된 ASR 세그먼트 시뮬레이션
    segs = [
        AsrSegment(index=1, start_sec=100.1, end_sec=101.9, text="男の話です"),
        AsrSegment(index=2, start_sec=102.1, end_sec=103.9, text="女の話です"),
        AsrSegment(index=3, start_sec=104.1, end_sec=105.9, text="また男の話です"),
    ]
    assigned = assign_speakers_to_segments(segs, wav_path, time_offset_sec=100.0)
    assert [s.speaker for s in assigned] == ["S1", "S2", "S1"]


def test_optional_default_off_in_options_requests_and_state_key() -> None:
    p_opts = PipelineOptions(video_path=Path("sample.mp4"))
    l_opts = LivePlayerOptions(video_path=Path("sample.mp4"))
    assert p_opts.enable_speaker_diarization is False
    assert l_opts.enable_speaker_diarization is False
    assert p_opts.include_speaker_labels is False
    assert p_opts.speaker_diarization_mode == "gender_fixed"
    assert l_opts.speaker_diarization_mode == "gender_fixed"

    job_req = CreateJobRequest(video_path="sample.mp4")
    player_req = CreatePlayerSessionRequest(video_path="sample.mp4")
    assert job_req.enable_speaker_diarization is False
    assert player_req.enable_speaker_diarization is False
    assert job_req.include_speaker_labels is False
    assert job_req.speaker_diarization_mode == "gender_fixed"
    assert player_req.speaker_diarization_mode == "gender_fixed"

    settings = AppSettings()
    key_off = build_live_state_key(l_opts, settings)
    key_on = build_live_state_key(
        LivePlayerOptions(video_path=Path("sample.mp4"), enable_speaker_diarization=True),
        settings,
    )
    key_multi = build_live_state_key(
        LivePlayerOptions(
            video_path=Path("sample.mp4"),
            enable_speaker_diarization=True,
            speaker_diarization_mode="multi_speaker",
        ),
        settings,
    )
    assert key_off != key_on
    assert key_on != key_multi


def test_writers_and_postprocessor_speaker_visibility(tmp_path: Path) -> None:
    single = [
        SubtitleSegment(index=1, start_sec=0.5, end_sec=2.0, source_text="A", translated_text="가", speaker="S1"),
        SubtitleSegment(index=2, start_sec=2.5, end_sec=4.0, source_text="B", translated_text="나", speaker="S1"),
    ]
    assert has_multiple_speakers(single) is False
    srt_single = SrtSubtitleWriter().write(single, tmp_path / "single.srt")
    assert "[화자" not in srt_single.read_text(encoding="utf-8-sig")

    multi = [
        SubtitleSegment(index=1, start_sec=0.5, end_sec=2.0, source_text="A", translated_text="안녕하세요", speaker="S1"),
        SubtitleSegment(index=2, start_sec=2.5, end_sec=4.0, source_text="B", translated_text="반갑습니다", speaker="S2"),
    ]
    multi_post = postprocess_subtitle_segments(multi)
    assert [s.speaker for s in multi_post] == ["S1", "S2"]
    assert has_multiple_speakers(multi_post) is True

    srt_txt = SrtSubtitleWriter().write(multi_post, tmp_path / "multi.srt").read_text(encoding="utf-8-sig")
    vtt_txt = VttSubtitleWriter().write(multi_post, tmp_path / "multi.vtt").read_text(encoding="utf-8")
    smi_txt = SmiSubtitleWriter().write(multi_post, tmp_path / "multi.smi").read_text(encoding="utf-8-sig")
    ass_txt = AssSubtitleWriter().write(multi_post, tmp_path / "multi.ass").read_text(encoding="utf-8-sig")

    assert "[화자 1] 안녕하세요" in srt_txt
    assert "[화자 2] 반갑습니다" in srt_txt
    assert "[화자 1] 안녕하세요" in vtt_txt
    assert "[화자 2]" in smi_txt and "font color=" in smi_txt
    assert "Style: Speaker1" in ass_txt and ",Speaker2,화자 2," in ass_txt

    # include_speaker=False 지정 시 다중 화자 세그먼트여도 자막 파일에 화자 라벨을 출력하지 않음
    srt_no_spk = SrtSubtitleWriter().write(multi_post, tmp_path / "multi_nospk.srt", include_speaker=False).read_text(encoding="utf-8-sig")
    vtt_no_spk = VttSubtitleWriter().write(multi_post, tmp_path / "multi_nospk.vtt", include_speaker=False).read_text(encoding="utf-8")
    smi_no_spk = SmiSubtitleWriter().write(multi_post, tmp_path / "multi_nospk.smi", include_speaker=False).read_text(encoding="utf-8-sig")
    ass_no_spk = AssSubtitleWriter().write(multi_post, tmp_path / "multi_nospk.ass", include_speaker=False).read_text(encoding="utf-8-sig")

    assert "[화자" not in srt_no_spk and "안녕하세요" in srt_no_spk
    assert "[화자" not in vtt_no_spk and "안녕하세요" in vtt_no_spk
    assert "[화자" not in smi_no_spk and "font color=" not in smi_no_spk
    assert "Style: Speaker1" not in ass_no_spk and "[화자" not in ass_no_spk


def test_export_edited_subtitles_respects_include_speaker_labels_flag(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    import server

    vid = tmp_path / "batch_spk_export.mp4"
    vid.write_bytes(b"video")

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    from api.routers.jobs import _create_registered_job

    job, _ = _create_registered_job(
        CreateJobRequest(video_path=str(vid), output_dir=str(tmp_path), save_next_to_video=False)
    )
    segs_payload = [
        {"index": 1, "start_sec": 0.5, "end_sec": 2.0, "source_text": "Hi", "translated_text": "안녕", "speaker": "S1"},
        {"index": 2, "start_sec": 2.5, "end_sec": 4.0, "source_text": "Hey", "translated_text": "야", "speaker": "S2"},
    ]
    res_off = client.post(
        f"/api/jobs/{job.job_id}/export",
        json={"segments": segs_payload, "formats": ["smi", "srt"], "bilingual": False, "save_next_to_video": False},
    )
    assert res_off.status_code == 200
    smi_off = Path(res_off.json()["saved"]["smi"]).read_text(encoding="utf-8-sig")
    srt_off = Path(res_off.json()["saved"]["srt"]).read_text(encoding="utf-8-sig")
    assert "[화자" not in smi_off
    assert "[화자" not in srt_off

    res_on = client.post(
        f"/api/jobs/{job.job_id}/export",
        json={
            "segments": segs_payload,
            "formats": ["smi", "srt"],
            "bilingual": False,
            "save_next_to_video": False,
            "include_speaker_labels": True,
        },
    )
    assert res_on.status_code == 200
    smi_on = Path(res_on.json()["saved"]["smi"]).read_text(encoding="utf-8-sig")
    srt_on = Path(res_on.json()["saved"]["srt"]).read_text(encoding="utf-8-sig")
    assert "[화자 1]" in smi_on
    assert "[화자 2]" in srt_on


def test_session_state_repo_preserves_speaker_roundtrip(tmp_path: Path) -> None:
    repo = SqliteSessionStateRepository(tmp_path / "state.db")
    state = SavedSessionState(
        state_key="spk-test-key",
        video_path="demo.mp4",
        duration_sec=30.0,
        playback_sec=5.0,
        detected_language="ja",
        source_lang="ja",
        target_lang="ko",
        intervals=[(0.0, 10.0)],
        segments=[
            SubtitleSegment(
                index=1,
                start_sec=0.5,
                end_sec=2.0,
                source_text="A",
                translated_text="가",
                speaker="S1",
                speaker_gender="female",
                voice_id="F1",
                speech_onset_sec=0.82,
            ),
            SubtitleSegment(
                index=2,
                start_sec=2.5,
                end_sec=4.0,
                source_text="B",
                translated_text="나",
                speaker="S2",
                speaker_gender="male",
                voice_id="M4",
            ),
        ],
        is_completed=False,
    )
    repo.save(state)
    loaded = repo.load("spk-test-key")
    assert loaded is not None
    assert [s.speaker for s in loaded.segments] == ["S1", "S2"]
    assert [s.speaker_gender for s in loaded.segments] == ["female", "male"]
    assert [s.voice_id for s in loaded.segments] == ["F1", "M4"]
    assert [s.speech_onset_sec for s in loaded.segments] == [0.82, None]


def test_gender_classification_and_distinct_voice_assignment() -> None:
    from core.infra.asr.speaker_diarizer import select_voice_for_cluster
    from core.infra.asr.speaker_gender_classifier import VoiceGenderClassifier, extract_active_speech_samples

    # 1) 무음 여백 트리밍 후 정규화 확인
    pad = np.zeros(8000, dtype=np.float32)
    female_raw = _synth_voice(1.5, f0_hz=232.0, formant_peaks_hz=(820.0, 1780.0, 2950.0), amp=0.15)
    male_raw = _synth_voice(1.5, f0_hz=110.0, formant_peaks_hz=(510.0, 1060.0, 2320.0), amp=0.15)
    trimmed = extract_active_speech_samples(np.concatenate([pad, female_raw, pad]), 16000)
    assert 0.8 <= trimmed.size / 16000.0 <= 1.8

    # 2) 음향 폴백(오프라인) 성별 구분 검증
    acoustic_clf = VoiceGenderClassifier(enable_onnx=False)
    pred_f = acoustic_clf.predict(female_raw, 16000)
    pred_m = acoustic_clf.predict(male_raw, 16000)
    assert pred_f.gender == "female"
    assert pred_m.gender == "male"

    # 3) 같은 성별 다중 화자 시 미사용 성우 자동 순환 배정 및 첫 화자 기본 F2/M3 검증
    v1 = select_voice_for_cluster("female", 238.0, used_voices=set(), speaker_label="S1")
    v2 = select_voice_for_cluster("female", 235.0, used_voices={v1}, speaker_label="S3")
    assert v1 == "F2"
    assert v1 != v2
    assert v1.startswith("F") and v2.startswith("F")

    m1 = select_voice_for_cluster("male", 104.0, used_voices=set(), speaker_label="S2")
    m2 = select_voice_for_cluster("male", 142.0, used_voices={m1}, speaker_label="S4")
    assert m1 == "M3"
    assert m1 != m2
    assert m1.startswith("M") and m2.startswith("M")


def test_real_speech_onnx_gender_and_multi_speaker_separation() -> None:
    from core.infra.tts.supertonic_adapter import SupertonicTtsAdapter, has_supertonic_weights

    model_dir = Path("data/models/supertonic3")
    if not has_supertonic_weights(model_dir):
        return

    tts = SupertonicTtsAdapter(model_dir=model_dir, auto_download=False)
    clusterer = OnlineSpeakerClusterer(enable_gender=True, enable_neural_embedding=True)

    turns = [
        ("F1", "안녕하세요, 오늘 회의 시작하겠습니다."),
        ("M4", "네, 자료 준비는 다 끝났습니다."),
        ("F2", "잠깐만요, 저도 질문 하나 있습니다!"),
        ("M4", "네 말씀하세요."),
        ("F1", "다음 주에 다시 조율하죠."),
    ]
    # Supertonic-3 ONNX 내부 latent 노이즈가 전역 numpy RNG 를 사용하므로 테스트 순서 간 재현성을 고정
    prev_rng_state = np.random.get_state()
    np.random.seed(0)
    results = []
    try:
        for vid, txt in turns:
            wav, sr = tts.synthesize_waveform(txt, voice_id=vid, lang="ko")
            n16 = int(len(wav) * 16000 / sr)
            wav16 = np.interp(np.linspace(0, len(wav) - 1, n16), np.arange(len(wav)), wav).astype(np.float32)
            results.append(clusterer.assign_profile_from_audio(wav16, sample_rate=16000))
    finally:
        np.random.set_state(prev_rng_state)

    assert results[0].gender == "female"
    assert results[1].gender == "male"
    assert results[2].gender == "female"
    assert results[3].gender == "male"
    assert results[4].gender == "female"
    # 동일 화자는 같은 클러스터 유지, 다른 화자는 구분
    assert results[0].speaker == results[4].speaker
    assert results[1].speaker == results[3].speaker
    assert len({results[0].speaker, results[1].speaker, results[2].speaker}) == 3
    assert results[0].voice_id != results[2].voice_id
    assert results[0].voice_id.startswith("F") and results[1].voice_id.startswith("M")


def test_w2v2_gender_no_f0_octave_contamination_and_short_pad() -> None:
    from core.infra.asr.speaker_gender_classifier import VoiceGenderClassifier

    w2v2_file = Path("data/models/w2v2_age_gender_6/model.onnx")
    if not w2v2_file.is_dir() and not w2v2_file.is_file():
        return

    clf = VoiceGenderClassifier(models_cache_dir=w2v2_file.parents[1], auto_download=False)
    male_raw = _synth_voice(1.4, f0_hz=112.0, formant_peaks_hz=(500.0, 1050.0, 2320.0))
    pred_m = clf.predict(male_raw, 16000)
    assert pred_m.source == "onnx-w2v2"
    assert pred_m.gender == "male"
    assert pred_m.p_female < 0.25

    female_raw = _synth_voice(1.4, f0_hz=230.0, formant_peaks_hz=(820.0, 1780.0, 2950.0))
    pred_f = clf.predict(female_raw, 16000)
    assert pred_f.source == "onnx-w2v2"
    assert pred_f.gender == "female"
    assert pred_f.p_female > 0.70

    # 짧은 0.22s (< 1600? 아니 3520샘플) 및 8kHz 입력 리샘플·패딩 안전성 검증
    short_8k = male_raw[: int(8000 * 0.16)]
    pred_short = clf.predict(short_8k, 8000)
    assert pred_short.source in {"onnx-w2v2", "onnx-ecapa", "acoustic"}


def test_cross_gender_guard_prevents_merge_on_alternating_dialogue() -> None:
    from core.infra.asr.speaker_gender_classifier import GenderPrediction

    rng = np.random.default_rng(7)
    base_vec = rng.normal(size=512).astype(np.float32)
    base_vec /= np.linalg.norm(base_vec)

    clusterer = OnlineSpeakerClusterer(enable_gender=True, enable_neural_embedding=False)
    # 비슷한 임베딩이 입력되더라도 성별 확신도가 반대면 별도 클러스터로 분리되어야 함
    r1 = clusterer._assign_embedding_internal(
        base_vec,
        duration_sec=1.5,
        gender_pred=GenderPrediction("male", 0.04, 0.96, 118.0, 0.92, "onnx-w2v2"),
    )
    r2 = clusterer._assign_embedding_internal(
        base_vec,
        duration_sec=0.45,
        gender_pred=GenderPrediction("female", 0.94, 0.06, 235.0, 0.88, "onnx-w2v2"),
    )
    assert r1.gender == "male" and r1.voice_id.startswith("M")
    assert r2.gender == "female" and r2.voice_id.startswith("F")
    assert r1.speaker != r2.speaker


def test_saturated_male_clusters_ignore_short_noisy_female_blips_without_contaminating_speaker() -> None:
    from core.infra.asr.speaker_gender_classifier import GenderPrediction

    clusterer = OnlineSpeakerClusterer(
        max_speakers=6,
        similarity_threshold=0.72,
        enable_gender=True,
        enable_neural_embedding=False,
    )
    rng = np.random.default_rng(101)
    vecs: list[np.ndarray] = []
    for i in range(6):
        v = rng.normal(size=512).astype(np.float32)
        v /= np.linalg.norm(v)
        vecs.append(v)
        r = clusterer._assign_embedding_internal(
            v,
            duration_sec=2.0,
            gender_pred=GenderPrediction("male", 0.01, 0.99, 112.0, 0.98, "onnx-w2v2"),
        )
        assert r.speaker == f"S{i + 1}"
        assert r.gender == "male"

    # 6화자가 모두 남성으로 확립된 뒤 6번째 화자 벡터와 유사한 짧은/중간 신뢰도 여성 오인식 유입 시
    # S6 라벨에 female/F*가 섞이거나 S6가 여성으로 오염되지 않고 원래 남성 성별·음성을 유지해야 함
    noisy_s6 = (vecs[5] + 0.05 * rng.normal(size=512).astype(np.float32)).astype(np.float32)
    noisy_s6 /= np.linalg.norm(noisy_s6)
    r_blip = clusterer._assign_embedding_internal(
        noisy_s6,
        duration_sec=0.64,
        gender_pred=GenderPrediction("female", 0.88, 0.12, 165.0, 0.76, "onnx-w2v2"),
    )
    assert r_blip.speaker == "S6"
    assert r_blip.gender == "male"
    assert r_blip.voice_id.startswith("M")

    # 1.38s / conf 0.70(pF=0.85) 수준 오인식도 기존 확립된 S6 화자를 여성으로 뒤집으면 안 됨
    r_med = clusterer._assign_embedding_internal(
        noisy_s6,
        duration_sec=1.38,
        gender_pred=GenderPrediction("female", 0.85, 0.15, 130.0, 0.70, "onnx-w2v2"),
    )
    assert r_med.speaker == "S6"
    assert r_med.gender == "male"
    assert r_med.voice_id.startswith("M")

    # 정말 길고(>1.5s) 극고신뢰도(>=0.78) 반대 성별 발화가 max_speakers 포화 상태에서 와도 S6 라벨에 여성을 섞지 않음
    r_guest = clusterer._assign_embedding_internal(
        noisy_s6,
        duration_sec=2.5,
        gender_pred=GenderPrediction("female", 0.97, 0.03, 240.0, 0.94, "onnx-w2v2"),
    )
    assert r_guest.gender == "female"
    assert r_guest.speaker == ""
    profiles = clusterer.get_speaker_profiles()
    assert profiles["S6"]["gender"] == "male"


def test_player_enable_speaker_analysis_endpoint(tmp_path: Path) -> None:
    import time
    from fastapi.testclient import TestClient
    import server

    vid = tmp_path / "dummy.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    male = _synth_voice(1.8, f0_hz=112.0, formant_peaks_hz=(500.0, 1050.0, 2300.0))
    female = _synth_voice(1.8, f0_hz=232.0, formant_peaks_hz=(820.0, 1780.0, 2950.0))
    dialog_wav = _write_pcm16_wav(tmp_path / "backfill.wav", np.concatenate([male, female]))

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50001))

    # 화자 정보 없이 완료된 기존 세션에서 enable-speaker-analysis 호출 시 소급 추론·SSE 발행 검증
    opts = LivePlayerOptions(
        video_path=vid,
        enable_speaker_diarization=False,
        chunk_audio_extractor=lambda dst, _f, _s, _d: (dst.write_bytes(dialog_wav.read_bytes()), dst)[1],
    )
    # 백그라운드 ASR/LLM 실모델 자동 다운로드를 일으키지 않고 소급 화자 분석 엔드포인트만 격리 검증
    sess = server.player_manager.create_session(opts, auto_start=False)
    try:
        sess._segments = [
            SubtitleSegment(index=1, start_sec=0.1, end_sec=1.7, source_text="男1", translated_text="남자1"),
            SubtitleSegment(index=2, start_sec=1.9, end_sec=3.5, source_text="女1", translated_text="여자1"),
        ]
        _snap, sub_q = sess.subscribe_with_snapshot()
        assert sess.options.enable_speaker_diarization is False

        resp = client.post(f"/api/player/sessions/{sess.session_id}/enable-speaker-analysis")
        assert resp.status_code == 200
        body = resp.json()
        assert body["enabled"] is True
        assert body["backfill_scheduled"] is True
        assert body["pending_segments"] == 2
        assert sess.options.enable_speaker_diarization is True
        assert sess._speaker_clusterer is not None

        deadline = time.time() + 10.0
        while time.time() < deadline:
            state_resp = client.get(f"/api/player/sessions/{sess.session_id}/speakers")
            assert state_resp.status_code == 200
            st = state_resp.json()
            if not st["backfill_running"] and st["pending_segments"] == 0:
                break
            time.sleep(0.08)

        assert sess._segments[0].speaker_gender == "male"
        assert sess._segments[1].speaker_gender == "female"
        assert sess._segments[0].voice_id.startswith("M")
        assert sess._segments[1].voice_id.startswith("F")

        emitted = []
        while not sub_q.empty():
            evt = sub_q.get_nowait()
            if evt and evt.get("type") == "subtitle_update":
                emitted.append(evt["segment"]["index"])
        assert set(emitted) >= {1, 2}
    finally:
        sess.stop(persist=False)


def test_gender_fixed_mode_locks_1_male_1_female_and_rescues_short_female() -> None:
    from core.infra.asr.speaker_gender_classifier import GenderPrediction

    clusterer = OnlineSpeakerClusterer(
        speaker_mode="gender_fixed",
        max_speakers=6,
        enable_gender=True,
        enable_neural_embedding=True,
        auto_download_models=False,
    )
    rng = np.random.default_rng(202)
    # 동일 남성의 발음·노이즈 편차로 코사인 유사도가 낮더라도 성별 고정 모드에서는 화자 1(S1) 유지
    male_voices = set()
    for _ in range(6):
        v = rng.normal(size=512).astype(np.float32)
        v /= np.linalg.norm(v)
        r = clusterer._assign_embedding_internal(
            v,
            duration_sec=1.3,
            gender_pred=GenderPrediction("male", 0.04, 0.96, 110.0, 0.92, "onnx-w2v2"),
        )
        assert r.speaker == "S1"
        assert r.gender == "male"
        male_voices.add(r.voice_id)
    assert len(male_voices) == 1
    assert clusterer.speaker_count == 1

    # 0.40s 고신뢰 여성 발화는 즉시 S2 여성 대표 화자로 분리
    vf1 = rng.normal(size=512).astype(np.float32)
    vf1 /= np.linalg.norm(vf1)
    rf1 = clusterer._assign_embedding_internal(
        vf1,
        duration_sec=0.40,
        gender_pred=GenderPrediction("female", 0.86, 0.14, 240.0, 0.72, "onnx-w2v2"),
    )
    assert rf1.speaker == "S2"
    assert rf1.gender == "female"
    assert rf1.voice_id.startswith("F")
    assert clusterer.speaker_count == 2

    # 이후 다른 임베딩의 여성 발화도 동일 여성 성우(S2)로 통합
    vf2 = rng.normal(size=512).astype(np.float32)
    vf2 /= np.linalg.norm(vf2)
    rf2 = clusterer._assign_embedding_internal(
        vf2,
        duration_sec=2.2,
        gender_pred=GenderPrediction("female", 0.94, 0.06, 225.0, 0.88, "onnx-w2v2"),
    )
    assert rf2.speaker == "S2"
    assert rf2.voice_id == rf1.voice_id
    assert clusterer.speaker_count == 2


def test_multi_speaker_mode_suppresses_short_neural_oversplit_and_reserves_opposite_gender() -> None:
    from core.infra.asr.speaker_gender_classifier import GenderPrediction

    clusterer = OnlineSpeakerClusterer(
        speaker_mode="multi_speaker",
        max_speakers=6,
        enable_gender=True,
        enable_neural_embedding=True,
        auto_download_models=False,
    )
    rng = np.random.default_rng(303)

    # < 2.4s 짧은 남성 발화는 CAM++ 임베딩이 달라도 동성 과분할 차단
    for _ in range(4):
        v = rng.normal(size=512).astype(np.float32)
        v /= np.linalg.norm(v)
        r = clusterer._assign_embedding_internal(
            v,
            duration_sec=1.5,
            gender_pred=GenderPrediction("male", 0.02, 0.98, 108.0, 0.96, "onnx-w2v2"),
        )
        assert r.speaker == "S1"
    assert clusterer.speaker_count == 1

    # 충분히 긴(>=2.4s) 명확히 다른 남성 화자는 최대 3명(per_gender_cap=3)까지 허용하고 그 이상은 병합
    for i in range(4):
        v = np.zeros(512, dtype=np.float32)
        v[(i + 1) * 40] = 1.0
        r = clusterer._assign_embedding_internal(
            v,
            duration_sec=3.0,
            gender_pred=GenderPrediction("male", 0.02, 0.98, 108.0, 0.96, "onnx-w2v2"),
        )
        assert r.speaker in ("S1", "S2", "S3")
    assert clusterer.speaker_count == 3

    # 남성 슬롯 상한(3) 이후에도 여성 슬롯이 남아 있어 여성 발화는 즉시 S4로 분리됨
    vf = rng.normal(size=512).astype(np.float32)
    vf /= np.linalg.norm(vf)
    rf = clusterer._assign_embedding_internal(
        vf,
        duration_sec=1.1,
        gender_pred=GenderPrediction("female", 0.95, 0.05, 240.0, 0.90, "onnx-w2v2"),
    )
    assert rf.speaker == "S4"
    assert rf.gender == "female"


def test_yin_f0_prevents_harmonic_octave_doubling_and_grey_zone_ecapa_promotion() -> None:
    from core.infra.asr.speaker_gender_classifier import (
        VoiceGenderClassifier,
        estimate_f0_hz_and_tilt,
    )

    # 강한 2차 배음(216Hz)이 섞인 108Hz 남성음에서 YIN CMNDF가 옥타브 튐(216Hz) 없이 기본주파수를 추적해야 함
    sr = 16000
    t = np.arange(int(sr * 1.5), dtype=np.float32) / sr
    male_harmonic = (
        0.45 * np.sin(2.0 * np.pi * 108.0 * t)
        + 0.70 * np.sin(2.0 * np.pi * 216.0 * t)
        + 0.25 * np.sin(2.0 * np.pi * 324.0 * t)
    ).astype(np.float32)
    f0_hz, _tilt = estimate_f0_hz_and_tilt(male_harmonic, sr)
    assert 95.0 <= f0_hz <= 125.0

    # w2v2 경계 구간(0.25~0.55)에서 ECAPA>=0.85 & YIN F0>=195Hz 합의 시에만 여성 승격
    class _FakeOut:
        def __init__(self, name: str) -> None:
            self.name = name

    class _FakeSess:
        def __init__(self, logits: list[float]) -> None:
            self._logits = np.array([logits], dtype=np.float32)

        def run(self, *_args: object, **_kwargs: object) -> list[np.ndarray]:
            return [self._logits]

    clf = VoiceGenderClassifier(auto_download=False, enable_onnx=True)
    clf._model_kind = "w2v2"
    clf._load_attempted = True
    clf._aux_ecapa_attempted = True

    fem_sig = _synth_voice(1.2, f0_hz=215.0, formant_peaks_hz=(780.0, 1750.0, 2900.0))
    # w2v2 p_fem ~ 0.39, child ~ 0.02
    clf._session = _FakeSess([0.55, 1.00, -2.50])
    # ECAPA p_fem ~ 0.89 (>=0.85) -> 여성 승격
    clf._aux_ecapa_session = _FakeSess([-1.05, 1.05])
    promoted = clf.predict(fem_sig, sample_rate=sr)
    assert promoted.source == "onnx-w2v2"
    assert promoted.gender == "female"
    assert promoted.p_female >= 0.65

    # ECAPA p_fem ~ 0.73 (<0.85) -> 과민 승격 차단, 남성 유지
    clf._aux_ecapa_session = _FakeSess([-0.50, 0.50])
    blocked = clf.predict(fem_sig, sample_rate=sr)
    assert blocked.gender == "male"


def test_micro_unvoiced_or_low_conf_fragments_do_not_flip_active_speaker_gender() -> None:
    from core.infra.asr.speaker_gender_classifier import GenderPrediction

    clusterer = OnlineSpeakerClusterer(
        max_speakers=6,
        speaker_mode="gender_fixed",
        enable_neural_embedding=True,
    )
    rng = np.random.default_rng(7)
    base_fem = rng.normal(size=512).astype(np.float32)
    base_fem /= np.linalg.norm(base_fem)
    base_male = rng.normal(size=512).astype(np.float32)
    base_male /= np.linalg.norm(base_male)

    # S1 여성 모더레이터 -> S2 남성 발표자 전환
    assert clusterer._assign_embedding_internal(
        base_fem,
        duration_sec=3.0,
        gender_pred=GenderPrediction("female", 0.94, 0.06, 225.0, 0.88, "onnx-w2v2"),
    ).gender == "female"
    assert clusterer._assign_embedding_internal(
        base_male,
        duration_sec=3.0,
        gender_pred=GenderPrediction("male", 0.05, 0.95, 112.0, 0.90, "onnx-w2v2"),
    ).gender == "male"

    # 0.52s 저신뢰 파편(conf=0.44)은 과거 S1 여성 클러스터로 섣불리 플립되지 않고 활성 남성 유지
    frag = rng.normal(size=512).astype(np.float32)
    frag /= np.linalg.norm(frag)
    res_low = clusterer._assign_embedding_internal(
        frag,
        duration_sec=0.52,
        gender_pred=GenderPrediction("female", 0.72, 0.28, 260.0, 0.44, "onnx-w2v2"),
    )
    assert res_low.gender == "male"

    # 단일 남성 화자 모드에서 0.40s 무성(f0=0.0) 단어는 유령 S2 여성 생성 금지
    mono_clusterer = OnlineSpeakerClusterer(
        max_speakers=6,
        speaker_mode="gender_fixed",
        enable_neural_embedding=True,
    )
    assert mono_clusterer._assign_embedding_internal(
        base_male,
        duration_sec=3.0,
        gender_pred=GenderPrediction("male", 0.05, 0.95, 112.0, 0.90, "onnx-w2v2"),
    ).gender == "male"
    res_unvoiced = mono_clusterer._assign_embedding_internal(
        frag,
        duration_sec=0.40,
        gender_pred=GenderPrediction("female", 0.96, 0.04, 0.0, 0.92, "onnx-w2v2"),
    )
    assert res_unvoiced.gender == "male"
    assert mono_clusterer.speaker_count == 1


# ══════════════════════════════════════════════════════════════════════════════
# [test_segment_coalescer.py]
# ══════════════════════════════════════════════════════════════════════════════

from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from config import AppSettings
from core.domain.interfaces import TtsEngineInterface
from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.segment_coalescer import coalesce_asr_segments, coalesce_if_fragmented, has_unfinished_english_quantity
from core.infra.tts.registry import TtsEngineRegistry
from core.service.tts_dubbing_service import TtsDubbingService


def test_coalesce_merges_fragmented_japanese_and_english_clauses() -> None:
    # 실제 DPWm5wGvTu0·LULU-144 패턴처럼 조사·전치사에서 끊긴 0.1초 미만 롤링/단편 큐
    ja_segs = [
        AsrSegment(index=1, start_sec=0.0, end_sec=0.9, text="なんかね", language="ja"),
        AsrSegment(index=2, start_sec=0.95, end_sec=2.1, text="って思ったら", language="ja"),
        AsrSegment(index=3, start_sec=2.15, end_sec=3.4, text="奥手になっちゃう。", language="ja"),
    ]
    merged_ja = coalesce_asr_segments(ja_segs)
    assert len(merged_ja) == 1
    assert merged_ja[0].start_sec == 0.0
    assert merged_ja[0].end_sec == 3.4
    assert merged_ja[0].text == "なんかねって思ったら奥手になっちゃう。"

    en_segs = [
        AsrSegment(index=1, start_sec=10.0, end_sec=11.1, text="if you have a", language="en"),
        AsrSegment(index=2, start_sec=11.18, end_sec=13.2, text="contrasting point of view.", language="en"),
    ]
    merged_en = coalesce_asr_segments(en_segs)
    assert len(merged_en) == 1
    assert merged_en[0].text == "if you have a contrasting point of view."


def test_number_scale_remains_in_same_english_cue() -> None:
    first = AsrSegment(1, 0.0, 3.6, "As for the actual proof, the PDF just links to a download of17",
                       language="en", speaker="S1", words=[AsrWord("of17", 3.0, 3.6)])
    second = AsrSegment(
        2, 3.6, 7.92, "million lines of Lean, which you can think of as a programming language that won't compile",
        language="en", speaker="S1",
    )
    assert has_unfinished_english_quantity(first)
    assert not has_unfinished_english_quantity(replace(first, text="And the answer is 17."))
    joined = coalesce_asr_segments([first, second])
    assert len(joined) == 1
    assert "of 17 million lines of Lean" in joined[0].text
    assert joined[0].words[0].text == "of 17"
    assert joined[0].end_sec == 7.92
    assert len(coalesce_asr_segments([first, replace(second, speaker="S2")])) == 2


def test_coalesce_never_merges_across_distinct_speakers_or_clear_pauses() -> None:
    mixed_speakers = [
        AsrSegment(
            index=1,
            start_sec=1.0,
            end_sec=2.0,
            text="これ見て",
            language="ja",
            speaker="S1",
            speaker_gender="female",
            voice_id="F1",
        ),
        AsrSegment(
            index=2,
            start_sec=2.05,
            end_sec=3.1,
            text="本当だね。",
            language="ja",
            speaker="S2",
            speaker_gender="male",
            voice_id="M4",
        ),
    ]
    kept = coalesce_asr_segments(mixed_speakers)
    assert len(kept) == 2
    assert kept[0].voice_id == "F1"
    assert kept[1].voice_id == "M4"

    # 0.30초 이상 명확한 대화 휴지가 있는 일반 두 발화는 합치지 않음
    clear_pause = [
        AsrSegment(index=1, start_sec=0.2, end_sec=1.5, text="おはよう", language="ja"),
        AsrSegment(index=2, start_sec=1.8, end_sec=3.5, text="元気ですか", language="ja"),
    ]
    assert len(coalesce_asr_segments(clear_pause)) == 2


def test_coalesce_if_fragmented_handles_rolling_auto_subtitles() -> None:
    rolling = [
        AsrSegment(index=1, start_sec=0.0, end_sec=1.0, text="今日は本当に", language="ja"),
        AsrSegment(index=2, start_sec=1.02, end_sec=2.2, text="いい天気ですね。", language="ja"),
    ]
    out_auto = coalesce_if_fragmented(rolling, is_auto=True)
    assert len(out_auto) == 1
    assert out_auto[0].text == "今日は本当にいい天気ですね。"


def test_tts_service_scales_native_speed_up_to_1_58_before_hard_trim() -> None:
    class _AdaptiveFakeTts(TtsEngineInterface):
        engine_id = "adaptive_fake"

        def __init__(self) -> None:
            self.speeds: list[float] = []

        @property
        def is_loaded(self) -> bool:
            return True

        @property
        def sample_rate(self) -> int:
            return 24000

        def list_voices(self) -> list[dict[str, str]]:
            return [{"id": "F1", "label": "여성 F1", "gender": "female"}]

        def warmup(self) -> dict[str, Any]:
            return {"engine": self.engine_id, "loaded": True}

        def synthesize_waveform(
            self,
            text: str,
            *,
            voice_id: str = "F1",
            lang: str = "ko",
            speed: float = 1.05,
            steps: int = 5,
        ) -> tuple[np.ndarray, int]:
            self.speeds.append(float(speed))
            dur = 2.6 / max(0.5, float(speed))
            t = np.linspace(0, dur, int(dur * 24000), endpoint=False, dtype=np.float32)
            return (0.3 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32), 24000

    settings = AppSettings()
    reg = TtsEngineRegistry(settings)
    engine = _AdaptiveFakeTts()
    reg.get = lambda engine_id="supertonic": engine  # type: ignore[method-assign]
    svc = TtsDubbingService(reg)

    clip = svc.synthesize_clip(
        text="길고 자연스러운 한국어 대사 테스트입니다",
        voice_id="F1",
        speed=1.08,
        max_duration_sec=1.8,
    )
    assert clip is not None
    assert len(engine.speeds) == 2
    assert engine.speeds[1] > 1.48
    assert engine.speeds[1] <= 1.58
    assert clip.duration_sec <= 1.90


def test_coalesce_carries_forward_sentence_tail_and_isolates_stage_tags() -> None:
    from core.domain.models import AsrWord

    segs = [
        AsrSegment(
            index=1,
            start_sec=0.0,
            end_sec=2.6,
            text="That will blow your wallet. And often",
            language="en",
            words=[
                AsrWord("That", 0.0, 0.2),
                AsrWord("will", 0.2, 0.4),
                AsrWord("blow", 0.4, 0.7),
                AsrWord("your", 0.7, 1.0),
                AsrWord("wallet.", 1.0, 1.6),
                AsrWord("And", 2.0, 2.2),
                AsrWord("often", 2.2, 2.6),
            ],
        ),
        AsrSegment(
            index=2,
            start_sec=2.62,
            end_sec=4.2,
            text="times people compare them carefully.",
            language="en",
            words=[
                AsrWord("times", 2.62, 2.9),
                AsrWord("people", 2.9, 3.2),
                AsrWord("compare", 3.2, 3.6),
                AsrWord("them", 3.6, 3.9),
                AsrWord("carefully.", 3.9, 4.2),
            ],
        ),
        AsrSegment(
            index=3,
            start_sec=4.25,
            end_sec=5.0,
            text="[Music]",
            language="en",
        ),
    ]
    out = coalesce_asr_segments(segs)
    assert len(out) == 3
    assert out[0].text == "That will blow your wallet."
    assert out[1].text.startswith("And often times people")
    assert out[2].text == "[Music]"


def test_coalesce_if_fragmented_preserves_well_formed_word_aligned_cues() -> None:
    well_formed = [
        AsrSegment(
            index=1,
            start_sec=0.0,
            end_sec=2.2,
            text="There are features that blow your mind,",
            language="en",
            words=[AsrWord("There", 0.0, 0.3), AsrWord("mind,", 1.9, 2.2)]
            if hasattr(__import__("core.domain.models"), "AsrWord")
            else [],
        ),
        AsrSegment(
            index=2,
            start_sec=2.22,
            end_sec=4.4,
            text="and then there are features that blow your wallet.",
            language="en",
        ),
    ]
    from core.domain.models import AsrWord

    well_formed[1].words = [AsrWord("and", 2.22, 2.4), AsrWord("wallet.", 4.0, 4.4)]
    out = coalesce_if_fragmented(well_formed, is_auto=True)
    assert len(out) == 2
    assert out[0].text == "There are features that blow your mind,"
    assert out[1].text == "and then there are features that blow your wallet."


def test_consecutive_identical_stage_cues_deduplicated_unless_speech_intervenes() -> None:
    from core.domain.models import AsrWord

    segs = [
        AsrSegment(
            index=1,
            start_sec=160.0,
            end_sec=164.0,
            text="This final photo looks nice.",
            language="en",
            words=[AsrWord("This", 160.0, 160.5), AsrWord("nice.", 163.5, 164.0)],
        ),
        AsrSegment(index=2, start_sec=168.99, end_sec=169.54, text="[music]", language="en"),
        AsrSegment(index=3, start_sec=174.89, end_sec=175.44, text="[music]", language="en"),
        AsrSegment(index=4, start_sec=184.06, end_sec=184.61, text="[Music]", language="en"),
        AsrSegment(
            index=5,
            start_sec=205.39,
            end_sec=206.44,
            text="Just spectacular.",
            language="en",
            words=[AsrWord("Just", 205.39, 205.7), AsrWord("spectacular.", 205.7, 206.44)],
        ),
        AsrSegment(index=6, start_sec=210.0, end_sec=210.6, text="[music]", language="en"),
    ]
    out = coalesce_if_fragmented(segs, is_auto=True)
    assert [s.text for s in out] == [
        "This final photo looks nice.",
        "[music]",
        "Just spectacular.",
        "[music]",
    ]
    assert [s.index for s in out] == [1, 2, 3, 4]


def test_coalesce_merges_english_short_predicate_tail_across_brief_pause() -> None:
    segs = [
        AsrSegment(index=1, start_sec=23.4, end_sec=26.6, text="So hopefully said banana has fixed the issue, time", language="en"),
        AsrSegment(index=2, start_sec=27.6, end_sec=28.1, text="will tell.", language="en"),
        AsrSegment(index=3, start_sec=400.5, end_sec=402.9, text="and sometimes the extra reach", language="en"),
        AsrSegment(index=4, start_sec=403.7, end_sec=404.5, text="is really handy.", language="en"),
    ]
    out = coalesce_asr_segments(segs)
    assert len(out) == 2
    assert out[0].text == "So hopefully said banana has fixed the issue, time will tell."
    assert out[1].text == "and sometimes the extra reach is really handy."


def test_coalesce_preserves_korean_spacing_while_keeping_japanese_spaceless() -> None:
    """한국어 세그먼트 병합 시 어절 사이 공백을 유지하고, 일본어 세그먼트는 공백 없이 이어 붙여야 한다."""
    ko_segs = [
        AsrSegment(index=1, start_sec=0.0, end_sec=1.1, text="그런데 힘든 걸", language="ko"),
        AsrSegment(index=2, start_sec=1.18, end_sec=2.3, text="참고 뛴다고 해서", language="ko"),
    ]
    ko_out = coalesce_asr_segments(ko_segs)
    assert len(ko_out) == 1
    assert ko_out[0].text == "그런데 힘든 걸 참고 뛴다고 해서"

    ja_segs = [
        AsrSegment(index=1, start_sec=0.0, end_sec=1.1, text="今日は本当に", language="ja"),
        AsrSegment(index=2, start_sec=1.18, end_sec=2.3, text="いい天気ですね", language="ja"),
    ]
    ja_out = coalesce_asr_segments(ja_segs)
    assert len(ja_out) == 1
    assert ja_out[0].text == "今日は本当にいい天気ですね"


def test_coalesce_merges_english_incomplete_clauses_and_strips_edge_overlap() -> None:
    """'don't really | understand', 'between A | and B' 같은 미완결 절을 병합하고 경계 중복 구절을 제거해야 한다."""
    segs = [
        AsrSegment(index=1, start_sec=52.4, end_sec=56.7, text="these comments come from people who don't really", language="en"),
        AsrSegment(index=2, start_sec=56.7, end_sec=59.9, text="understand what photography can be.", language="en"),
        AsrSegment(index=3, start_sec=61.0, end_sec=64.0, text="there's also a small subset of comments", language="en"),
        AsrSegment(index=4, start_sec=64.05, end_sec=67.5, text="subset of comments that falls in this category.", language="en"),
    ]
    out = coalesce_asr_segments(segs)
    assert len(out) == 2
    assert out[0].text == "these comments come from people who don't really understand what photography can be."
    assert out[1].text == "there's also a small subset of comments that falls in this category."


def test_coalesce_and_chunk_seam_strip_leading_phrase_overlap_without_merging_long_lines() -> None:
    """긴 두 세그먼트를 억지로 7초+ 장문으로 합치지 않고도 경계 중복 구절과 가짜 마침표를 정제해야 한다."""
    from core.domain.models import SubtitleSegment
    from core.infra.asr.segment_coalescer import trim_batch_leading_overlap_against_prev

    segs = [
        AsrSegment(
            index=1,
            start_sec=12.0,
            end_sec=14.0,
            text="Composition in landscape photography are its basic and most fundamental.",
            language="en",
        ),
        AsrSegment(
            index=2,
            start_sec=14.0,
            end_sec=19.0,
            text="Basic and most fundamental is placing four lines in a frame around a scene that we see",
            language="en",
        ),
    ]
    out = coalesce_asr_segments(segs)
    assert len(out) == 2
    assert out[0].text == "Composition in landscape photography are its basic and most fundamental,"
    assert out[1].text == "is placing four lines in a frame around a scene that we see"

    # 실시간 스트리밍 청크가 갈라진 경우에도(직전 청크 SubtitleSegment 기준) 뒷 청크 선두 중복 구절을 제거해야 함
    prev_sub = SubtitleSegment(
        index=1,
        start_sec=12.0,
        end_sec=14.0,
        source_text="Composition in landscape photography are its basic and most fundamental.",
        translated_text="랜드스케이프 사진에서 구도는 가장 기본적이고 핵심적인 요소야.",
    )
    chunk_2 = [
        AsrSegment(
            index=1,
            start_sec=14.0,
            end_sec=19.0,
            text="Basic and most fundamental is placing four lines in a frame around a scene that we see",
            language="en",
        )
    ]
    trimmed_chunk = trim_batch_leading_overlap_against_prev(prev_sub, chunk_2)
    assert trimmed_chunk[0].text == "is placing four lines in a frame around a scene that we see"

    # 정당한 짧은 2단어 재시작('You know. / You know I love this.')은 훼손하지 않아야 함
    safe_segs = [
        AsrSegment(index=1, start_sec=1.0, end_sec=2.0, text="So you know.", language="en"),
        AsrSegment(index=2, start_sec=2.2, end_sec=4.0, text="You know I love photography.", language="en"),
    ]
    safe_out = coalesce_asr_segments(safe_segs)
    assert [s.text for s in safe_out] == ["So you know.", "You know I love photography."]


def test_coalesce_merges_vad_overlap_fragment_and_can_merge_clause_pair() -> None:
    """VAD split_overlap_sec 경계로 -0.40초가량 겹친 짧은 미완결 절('At first, it looks like')을 뒤 절과 합본해야 한다."""
    from core.infra.translation.clause_projection import can_merge_clause_pair

    s4 = AsrSegment(index=4, start_sec=8.16, end_sec=8.93, text="At first, it looks like", language="en", speaker="S1")
    s5 = AsrSegment(index=5, start_sec=8.55, end_sec=11.59, text="the entire structure could collapse at any moment,", language="en", speaker="S1")

    assert can_merge_clause_pair(s4, s5) is True
    merged = coalesce_asr_segments([s4, s5])
    assert len(merged) == 1
    assert merged[0].start_sec == 8.16
    assert merged[0].end_sec == 11.59
    assert merged[0].text == "At first, it looks like the entire structure could collapse at any moment,"

    # 완전 동일 반복 구절이 겹친 경우는 억지 병합하지 않음
    dup_a = AsrSegment(index=1, start_sec=1.0, end_sec=1.8, text="At first it looks like", language="en")
    dup_b = AsrSegment(index=2, start_sec=1.45, end_sec=2.2, text="At first it looks like", language="en")
    assert len(coalesce_asr_segments([dup_a, dup_b])) == 2


# ══════════════════════════════════════════════════════════════════════════════
# [test_word_stitcher_and_coverage.py]
# ══════════════════════════════════════════════════════════════════════════════

from types import SimpleNamespace

import numpy as np

from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.coverage_guard import (
    find_uncovered_speech_gaps,
    heal_uncovered_speech_gaps,
)
from core.infra.asr.word_stitcher import (
    TimeAwareWordStitcher,
    split_committed_and_holdback_words,
)
from core.service.live.chunk_word_boundary import ChunkWordBoundaryCoordinator


def _mk_words(items: list[tuple[str, float, float]]) -> list[AsrWord]:
    return [AsrWord(text=t, start_sec=s, end_sec=e, probability=1.0) for t, s, e in items]


def test_word_stitcher_removes_single_word_and_fuzzy_boundary_duplicates() -> None:
    stitcher = TimeAwareWordStitcher()

    # 1) 1단어 경계 중복 ('Adam' / 'Adam had been before') 제거
    prev = _mk_words([
        ("before", 61.5, 61.9),
        ("we", 61.9, 62.05),
        ("went.", 62.05, 62.25),
        ("Adam", 62.25, 62.57),
    ])
    nxt = _mk_words([
        ("Adam", 62.48, 62.75),
        ("had", 62.75, 62.95),
        ("been", 62.95, 63.20),
        ("before.", 63.20, 63.60),
    ])
    res = stitcher.stitch(prev, nxt, allow_trim_prev=True, boundary_sec=62.5, language="en")
    assert res.used_anchor is True
    assert [w.text for w in res.merged] == ["before", "we", "went.", "Adam", "had", "been", "before."]

    # 2) 구어체/철자 변형 ('kinda know' vs 'kind of know') Smith-Waterman 정렬 봉합
    prev_fuzzy = _mk_words([
        ("and", 49.5, 49.7),
        ("kinda", 49.7, 50.1),
        ("know", 50.1, 50.4),
        ("like", 50.4, 50.7),
    ])
    nxt_fuzzy = _mk_words([
        ("kind", 49.72, 49.95),
        ("of", 49.95, 50.10),
        ("know", 50.12, 50.42),
        ("like", 50.42, 50.72),
        ("the", 50.72, 50.90),
        ("back", 50.90, 51.20),
    ])
    res_fuzzy = stitcher.stitch(prev_fuzzy, nxt_fuzzy, allow_trim_prev=True, boundary_sec=50.25, language="en")
    assert res_fuzzy.used_anchor is True
    merged_tokens = [w.text.lower() for w in res_fuzzy.merged]
    assert merged_tokens.count("know") == 1
    assert merged_tokens.count("like") == 1
    assert merged_tokens[-2:] == ["the", "back"]


def test_word_stitcher_preserves_disjoint_repeated_speech_and_handles_no_anchor_overlap() -> None:
    stitcher = TimeAwareWordStitcher()

    # 시간적으로 3초 이상 떨어진 동일 문장은 실제 반복 발화이므로 보존해야 함
    prev = _mk_words([("Thank", 10.0, 10.3), ("you", 10.3, 10.6)])
    nxt = _mk_words([("Thank", 14.0, 14.3), ("you", 14.3, 14.6)])
    res = stitcher.stitch(prev, nxt, allow_trim_prev=True, language="en")
    assert len(res.merged) == 4

    # 앵커 매칭이 전혀 없는 순수 시간 겹침은 boundary_sec 중점에서 누락·중복 없이 분할
    prev_ov = _mk_words([("alpha", 10.0, 10.5), ("beta", 10.6, 11.2)])
    nxt_ov = _mk_words([("gamma", 10.7, 11.1), ("delta", 11.1, 11.6)])
    res_ov = stitcher.stitch(prev_ov, nxt_ov, allow_trim_prev=True, boundary_sec=10.85, language="en")
    assert res_ov.used_anchor is False
    assert [w.text for w in res_ov.merged] == ["alpha", "gamma", "delta"]


def test_split_committed_and_holdback_words_respects_silence_and_sentence_boundary() -> None:
    # 1) 청크 끝 0.65s 이상 무음이 있으면 보류 없이 전량 확정
    quiet_tail = _mk_words([("Hello", 10.0, 10.5), ("world.", 10.5, 11.0)])
    committed, hold = split_committed_and_holdback_words(
        quiet_tail, chunk_end_sec=12.0, is_final_chunk=False
    )
    assert len(committed) == 2
    assert hold == []

    # 2) 청크 끝에 미완결 절이 걸쳐 있으면 직전 문장 마침표에서 잘라 꼬리만 보류
    dangling = _mk_words([
        ("about", 14.5, 15.0),
        ("18", 15.0, 15.5),
        ("months", 15.5, 16.0),
        ("ago.", 16.0, 16.58),
        ("So", 16.58, 16.75),
        ("if", 16.75, 17.05),
    ])
    committed2, hold2 = split_committed_and_holdback_words(
        dangling, chunk_end_sec=17.17, is_final_chunk=False, holdback_sec=0.55
    )
    assert [w.text for w in committed2] == ["about", "18", "months", "ago."]
    assert [w.text for w in hold2] == ["So", "if"]

    # 3) 영상 마지막 청크(is_final_chunk=True)는 보류 없이 전량 확정
    committed3, hold3 = split_committed_and_holdback_words(
        dangling, chunk_end_sec=17.17, is_final_chunk=True
    )
    assert len(committed3) == 6
    assert hold3 == []


def test_chunk_word_boundary_coordinator_stitches_across_chunks_and_drains_on_silence() -> None:
    coord = ChunkWordBoundaryCoordinator(holdback_sec=0.8, max_holdback_sec=3.5)

    # Chunk 0 (0 -> 17.17): 끝에 미완결 'So'가 걸림 -> 'So'는 보류되고 이전 문장만 확정
    c0_words = _mk_words([
        ("which", 14.58, 14.90),
        ("is", 14.90, 15.10),
        ("18", 15.10, 15.50),
        ("months", 15.50, 16.05),
        ("ago.", 16.05, 16.58),
        ("So", 16.58, 16.80),
    ])
    c0_seg = AsrSegment(index=1, start_sec=14.58, end_sec=16.80, text="which is 18 months ago. So", language="en", words=c0_words, speaker="S1")
    out0 = coord.apply_trailing_holdback([c0_seg], chunk_end=17.17, is_final_chunk=False, language="en")
    assert " ".join(s.text for s in out0) == "which is 18 months ago."
    assert [w.text for w in coord.holdback_words] == ["So"]

    # Chunk 1 (17.17 -> 45.82, overlap 2.5s): 'ago.'와 'So if you're still watching.'이 함께 들어옴
    c1_words = _mk_words([
        ("months", 15.52, 16.06),
        ("ago.", 16.06, 16.60),
        ("So", 16.67, 16.88),
        ("if", 16.88, 17.10),
        ("you're", 17.10, 17.40),
        ("watching.", 17.40, 18.10),
    ])
    c1_seg = AsrSegment(index=1, start_sec=15.52, end_sec=18.10, text="months ago. So if you're watching.", language="en", words=c1_words, speaker="S1")
    reconciled1 = coord.reconcile_leading_segments([c1_seg], chunk_start=17.17, language="en")
    assert " ".join(s.text for s in reconciled1) == "So if you're watching."

    # 다음 청크가 무음일 때 보류 단어가 유실되지 않고 drain되어야 함
    c1_tail = AsrSegment(
        index=2,
        start_sec=44.5,
        end_sec=45.7,
        text="somewhere fresh",
        language="en",
        words=_mk_words([("somewhere", 44.5, 45.1), ("fresh", 45.1, 45.7)]),
        speaker="S1",
    )
    out1 = coord.apply_trailing_holdback([c1_tail], chunk_end=45.82, is_final_chunk=False, language="en")
    assert out1 == []
    assert [w.text for w in coord.holdback_words] == ["somewhere", "fresh"]

    drained = coord.drain_holdback_as_segments(language="en")
    assert len(drained) == 1
    assert drained[0].text == "somewhere fresh"
    assert coord.holdback_words == []


def test_coverage_guard_detects_and_heals_active_speech_gap_while_ignoring_silence() -> None:
    sr = 16000
    dur_sec = 8.0
    audio = np.zeros(int(dur_sec * sr), dtype=np.float32)
    t_all = np.arange(int(dur_sec * sr), dtype=np.float32) / float(sr)
    # 0.2~6.0s는 실제 활성 발화, 6.0~8.0s는 진짜 무음
    audio[int(0.2 * sr) : int(6.0 * sr)] = (0.20 * np.sin(2.0 * np.pi * 220.0 * t_all[int(0.2 * sr) : int(6.0 * sr)])).astype(np.float32)

    vad_wins = [SimpleNamespace(start_sec=0.0, end_sec=8.0)]
    # 0.3~1.2s만 인식되고 1.2~6.0s 활성 발화가 통째 누락된 상황
    initial_words = _mk_words([("Hello", 0.3, 0.7), ("there.", 0.7, 1.2)])

    gaps = find_uncovered_speech_gaps(audio, sr, vad_wins, initial_words, min_gap_sec=1.6)
    assert len(gaps) == 1
    assert 1.3 <= gaps[0].start_sec <= 1.6
    assert gaps[0].end_sec >= 5.5

    def _recover(sl_start: float, sl_end: float, sl_audio: np.ndarray) -> list[AsrWord]:
        assert len(sl_audio) > 0
        return _mk_words([
            ("there.", 0.72, 1.22),
            ("Recovered", 1.80, 2.50),
            ("missing", 2.50, 3.20),
            ("speech.", 3.20, 4.10),
        ])

    healed_words, healed_cnt = heal_uncovered_speech_gaps(
        audio,
        sr,
        vad_wins,
        initial_words,
        recover_fn=_recover,
        language="en",
        min_gap_sec=1.6,
    )
    assert healed_cnt == 1
    assert [w.text for w in healed_words] == ["Hello", "there.", "Recovered", "missing", "speech."]


def test_word_stitcher_matches_compound_suffix_split_and_blocks_backward_word_leak() -> None:
    stitcher = TimeAwareWordStitcher()

    # 복합어 분리 ('ChatGPT.' vs 'Chat' 'GPT'): suffix 일치 앵커로 'GPT' 중복 제거
    prev = _mk_words([
        ("understand,", 43.84, 44.49),
        ("like", 44.49, 44.80),
        ("ChatGPT.", 44.80, 45.69),
    ])
    nxt = _mk_words([
        ("like", 44.56, 44.80),
        ("chat", 44.80, 45.16),
        ("GPT", 45.16, 46.20),
        ("and", 46.20, 46.40),
        ("then", 46.40, 46.65),
    ])
    res = stitcher.stitch(prev, nxt, allow_trim_prev=False, boundary_sec=45.82, language="en")
    assert res.used_anchor is True
    assert [w.text for w in res.kept_next] == ["and", "then"]


def test_coalesce_carry_forward_preserves_word_timestamps() -> None:
    from core.infra.asr.segment_coalescer import coalesce_asr_segments

    seg1 = AsrSegment(
        index=1,
        start_sec=10.0,
        end_sec=12.0,
        text="First sentence. And then",
        language="en",
        words=_mk_words([
            ("First", 10.0, 10.5),
            ("sentence.", 10.5, 11.2),
            ("And", 11.2, 11.6),
            ("then", 11.6, 12.0),
        ]),
    )
    seg2 = AsrSegment(
        index=2,
        start_sec=12.05,
        end_sec=13.5,
        text="we continue.",
        language="en",
        words=_mk_words([
            ("we", 12.05, 12.6),
            ("continue.", 12.6, 13.5),
        ]),
    )
    out = coalesce_asr_segments([seg1, seg2])
    assert len(out) == 2
    assert out[0].text == "First sentence."
    assert [w.text for w in out[0].words] == ["First", "sentence."]
    assert out[1].text == "And then we continue."
    assert [w.text for w in out[1].words] == ["And", "then", "we", "continue."]


def test_word_stitcher_preserves_unmatched_holdback_tail_before_next_chunk() -> None:
    stitcher = TimeAwareWordStitcher()
    # Y1vEGsnNYek 실측: holdback에 'fortify foods.'가 있었으나 다음 청크가 'foods.'를 빠뜨리고 'fortify.' + 'Putting'으로 나온 경우
    prev = _mk_words([
        ("is", 44.25, 44.49),
        ("to", 44.49, 44.65),
        ("fortify", 44.65, 45.45),
        ("foods.", 45.45, 46.01),
    ])
    nxt = _mk_words([
        ("is", 44.25, 44.49),
        ("to", 44.49, 44.65),
        ("fortify.", 44.65, 46.05),
        ("Putting", 46.05, 46.40),
        ("iron", 46.40, 46.70),
    ])
    res = stitcher.stitch(prev, nxt, allow_trim_prev=True, boundary_sec=46.15, language="en")
    assert [w.text for w in res.merged] == ["is", "to", "fortify", "foods.", "Putting", "iron"]


def test_split_committed_and_holdback_words_commits_completed_sentence_and_avoids_mid_clause_cut() -> None:
    # 1) 청크 끝 0.20s 이상 앞에서 마침표로 완결된 문장은 silence_flush_margin(0.65s) 이내여도 절 내부를 자르지 않고 전량 확정
    completed_words = _mk_words([
        ("Macroeconomics might", 11.0, 12.2),
        ("sound", 12.2, 12.7),
        ("complex,", 12.7, 13.29),
        ("but", 13.91, 14.15),
        ("in", 14.15, 14.30),
        ("reality", 14.30, 14.80),
        ("it's", 14.80, 15.10),
        ("the", 15.10, 15.30),
        ("study", 15.30, 15.80),
        ("of", 15.80, 16.00),
        ("economy", 16.00, 16.75),
        ("as", 16.75, 16.95),
        ("a", 16.95, 17.05),
        ("whole.", 17.05, 17.51),
    ])
    committed, hold = split_committed_and_holdback_words(
        completed_words, chunk_end_sec=18.0, is_final_chunk=False
    )
    assert len(committed) == len(completed_words)
    assert hold == []

    # 2) 청크 끝에 미완결 절이 걸렸을 때 max_holdback_sec(4.2s) 직전의 휴지/마침표(extended_hold_sec)를 찾아
    #    짧은 절(<=5.5s) 전체를 통째 이월해 'walk into | the big ap' 같은 절 중간 절단을 방지
    unclosed_tail = _mk_words([
        ("Before.", 12.50, 13.20),
        ("Master", 13.70, 14.20),
        ("this", 14.20, 14.60),
        ("topic", 14.60, 15.10),
        ("and", 15.10, 15.40),
        ("you'll", 15.40, 15.80),
        ("have", 15.80, 16.05),
        ("a", 16.05, 16.20),
        ("really", 16.20, 16.55),
        ("good", 16.55, 17.10),
        ("grasp", 17.10, 17.70),
    ])
    committed2, hold2 = split_committed_and_holdback_words(
        unclosed_tail, chunk_end_sec=18.0, is_final_chunk=False
    )
    assert [w.text for w in committed2] == ["Before."]
    assert [w.text for w in hold2][0] == "Master"


# ══════════════════════════════════════════════════════════════════════════════
# [test_japanese_word_boundary.py]
# ══════════════════════════════════════════════════════════════════════════════

from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.vad_segmenter import choose_ja_split_index, split_words_to_cues
from core.service.live.chunk_word_boundary import ChunkWordBoundaryCoordinator


def _mk_words_ja(tokens: list[tuple[str, float, float]]) -> list[AsrWord]:
    return [AsrWord(text=t, start_sec=s, end_sec=e, probability=0.95) for t, s, e in tokens]


def _assert_invariants(words: list[AsrWord], cues: list[tuple[float, float, str, float | None, list[AsrWord]]]) -> None:
    expected_text = "".join((w.text or "").strip() for w in words)
    actual_text = "".join(c[2] for c in cues)
    assert actual_text == expected_text
    flat_words = [w for c in cues for w in c[4]]
    assert len(flat_words) == len(words)
    for orig, got in zip(words, flat_words):
        assert got.text == orig.text
        assert abs(got.start_sec - orig.start_sec) <= 0.002
        assert abs(got.end_sec - orig.end_sec) <= 0.002
    for i in range(1, len(cues)):
        assert cues[i][0] >= cues[i - 1][0]


def test_ja_split_avoids_ichi_jin_compound_split_from_real_snapshot() -> None:
    # P4-A 실측 스냅샷: 64.96s~73.72s (max_dur=5.5 도달 시 '一' | '人' 사이가 끊기던 사례)
    words = _mk_words_ja([
        ("それ", 64.96, 65.36),
        ("ま", 65.36, 65.52),
        ("では", 65.52, 65.72),
        ("研", 65.72, 65.98),
        ("修", 65.98, 66.14),
        ("前", 66.14, 66.32),
        ("は", 66.32, 66.56),
        ("全部", 66.56, 66.98),
        ("い", 66.98, 67.20),
        ("ろ", 67.20, 67.28),
        ("い", 67.28, 67.44),
        ("ろ", 67.44, 67.48),
        ("どう", 67.48, 67.74),
        ("いう", 67.74, 68.36),
        ("紹", 68.36, 68.54),
        ("介", 68.54, 68.76),
        ("を", 68.76, 68.86),
        ("する", 68.86, 69.04),
        ("か", 69.04, 69.24),
        ("とか", 69.24, 69.48),
        ("全部", 69.84, 70.20),
        ("一", 70.20, 70.34),
        ("人", 70.34, 70.56),
        ("で", 70.56, 70.68),
        ("準備", 70.68, 70.94),
        ("する", 70.94, 71.76),
        ("つもり", 71.76, 72.72),
    ])
    cues = split_words_to_cues(words, lang="ja", max_dur=5.5, max_chars=36)
    _assert_invariants(words, cues)
    assert len(cues) >= 2
    assert all("一人で" in c[2] for c in cues if "人" in c[2] or c[2].endswith("一"))


def test_ja_split_avoids_database_katakana_split() -> None:
    # GZRCpEGmhS0 실측: max_chars=36 도달 시 'データベ' | 'ース' 분절 방지
    tokens = [
        ("という", 0.0, 0.3), ("こと", 0.3, 0.6), ("で", 0.6, 0.7), ("今回", 0.7, 1.0), ("も", 1.0, 1.1),
        ("この", 1.1, 1.3), ("辞典", 1.3, 1.6), ("を", 1.6, 1.7), ("読んで", 1.7, 2.0),
        ("面白", 2.0, 2.3), ("かった", 2.3, 2.6), ("内容", 2.6, 2.9), ("すべて", 2.9, 3.2),
        ("僕", 3.2, 3.4), ("実は", 3.4, 3.6), ("もう", 3.6, 3.8),
        ("データベ", 3.8, 4.1), ("ース", 4.1, 4.4), ("化して", 4.4, 4.8), ("あります", 4.8, 5.1), ("ので", 5.1, 5.4),
    ]
    words = _mk_words_ja(tokens)
    cues = split_words_to_cues(words, lang="ja", max_dur=5.5, max_chars=36)
    _assert_invariants(words, cues)
    assert any("データベース" in c[2] for c in cues)


def test_ja_split_avoids_ketsueki_kanji_compound_split() -> None:
    # YNEe6ld_vnk 실측: 36자 도달 시 '血' | '液' 분절 방지
    tokens = [
        ("逆に", 0.0, 0.4), ("皮膚", 0.4, 0.8), ("なくした", 0.8, 1.2), ("方が", 1.2, 1.5),
        ("綺麗に", 1.5, 1.9), ("なって", 1.9, 2.2), ("くる", 2.2, 2.4), ("って", 2.4, 2.6), ("わけ", 2.6, 2.9),
        ("一回", 2.9, 3.3), ("そぎ落", 3.3, 3.7), ("としたら", 3.7, 4.1), ("ちょっと", 4.1, 4.4),
        ("血", 4.4, 4.6), ("液", 4.6, 4.8), ("チェック", 4.8, 5.2), ("と", 5.2, 5.3), ("検査", 5.3, 5.7), ("戻したい", 5.7, 6.2),
    ]
    words = _mk_words_ja(tokens)
    cues = split_words_to_cues(words, lang="ja", max_dur=5.5, max_chars=36)
    _assert_invariants(words, cues)
    assert any("血液" in c[2] for c in cues)


def test_ja_split_avoids_sokuon_tte_head_split() -> None:
    # GZRCpEGmhS0 실측: '意味か' | 'ってこと' 절단 방지
    tokens = [
        ("そっか", 0.0, 0.4), ("そっか", 0.4, 0.8), ("だから", 0.8, 1.1), ("断りに", 1.1, 1.6),
        ("合う", 1.6, 1.9), ("ように", 1.9, 2.3), ("する", 2.3, 2.6), ("みたいな", 2.6, 3.0),
        ("意味か", 3.0, 3.4), ("って", 3.4, 3.6), ("こと", 3.6, 3.9), ("なんじゃないかって", 3.9, 4.5), ("思いますけどね", 4.5, 5.1),
    ]
    words = _mk_words_ja(tokens)
    cues = split_words_to_cues(words, lang="ja", max_dur=5.5, max_chars=24)
    _assert_invariants(words, cues)
    assert not any(c[2].startswith("って") for c in cues)


def test_ja_split_avoids_number_and_counter_unit_split() -> None:
    tokens = [
        ("昨日", 0.0, 0.4), ("は", 0.4, 0.6), ("会議室", 0.6, 1.1), ("に", 1.1, 1.3),
        ("新しい", 1.3, 1.7), ("プロジェクト", 1.7, 2.2), ("の", 2.2, 2.3), ("メンバー", 2.3, 2.8), ("が", 2.8, 3.0),
        ("全部で", 3.0, 3.4), ("35", 3.4, 3.8), ("人", 3.8, 4.1), ("集まって", 4.1, 4.7), ("議論しました。", 4.7, 5.4),
    ]
    words = _mk_words_ja(tokens)
    cues = split_words_to_cues(words, lang="ja", max_dur=5.5, max_chars=26)
    _assert_invariants(words, cues)
    assert any("35人" in c[2] for c in cues)


def test_ja_split_handles_all_kanji_and_long_katakana_fallback() -> None:
    # 대안 없는 연속 한자/장문 가타카나에서도 에러/손실 없이 폴백 사유를 반환해야 함
    raw = [
        ("国際", 0.0, 0.5, 0.9), ("連合", 0.5, 1.0, 0.9), ("教育", 1.0, 1.5, 0.9),
        ("科学", 1.5, 2.0, 0.9), ("文化", 2.0, 2.5, 0.9), ("機関", 2.5, 3.0, 0.9),
        ("事務", 3.0, 3.5, 0.9), ("局長", 3.5, 4.0, 0.9), ("代理", 4.0, 4.5, 0.9),
    ]
    best_k, reason = choose_ja_split_index(raw, group_start=0, base_idx=5, eff_max_chars=10, eff_max_dur=3.0)
    assert 2 <= best_k <= len(raw) - 1
    assert isinstance(reason, str) and len(reason) > 0

    kata_words = _mk_words_ja([
        ("パーソナル", 0.0, 0.6), ("コンピュータ", 0.6, 1.3), ("ネットワーク", 1.3, 2.0),
        ("セキュリティ", 2.0, 2.7), ("プロトコル", 2.7, 3.4), ("アップグレード", 3.4, 4.2),
    ])
    cues = split_words_to_cues(kata_words, lang="ja", max_dur=5.5, max_chars=20)
    _assert_invariants(kata_words, cues)


def test_ja_split_unpunctuated_long_speech_and_ssot_speaker_preserved() -> None:
    # 구두점 없는 긴 일본어 + 화자 전환 경계 + SSOT Holdback 호환성 확인
    coord = ChunkWordBoundaryCoordinator()
    w_s1 = _mk_words_ja([
        ("ええと", 0.0, 0.4), ("私", 0.4, 0.7), ("が", 0.7, 0.8), ("担当", 0.8, 1.2), ("している", 1.2, 1.6),
        ("資料", 1.6, 2.0), ("は", 2.0, 2.2), ("明日", 2.2, 2.6), ("の", 2.6, 2.8), ("午前", 2.8, 3.2),
        ("10", 3.2, 3.5), ("時", 3.5, 3.7), ("までに", 3.7, 4.1), ("提出", 4.1, 4.5), ("します", 4.5, 4.9),
    ])
    w_s2 = _mk_words_ja([
        ("わかり", 5.8, 6.2), ("ました", 6.2, 6.6), ("では", 6.6, 6.9), ("確認", 6.9, 7.3), ("します", 7.3, 7.7),
    ])
    seg1 = AsrSegment(index=1, start_sec=0.0, end_sec=4.9, text="".join(w.text for w in w_s1), language="ja", speaker="S1", words=w_s1)
    seg2 = AsrSegment(index=2, start_sec=5.8, end_sec=7.7, text="".join(w.text for w in w_s2), language="ja", speaker="S2", words=w_s2)
    committed = coord.apply_trailing_holdback([seg1, seg2], chunk_end=8.0, is_final_chunk=True, language="ja")
    assert len(committed) == 2
    assert committed[0].speaker == "S1" and committed[1].speaker == "S2"
    assert "10時" in committed[0].text


def test_zh_and_ko_paths_remain_unchanged() -> None:
    zh_words = _mk_words_ja([
        ("我们", 0.0, 0.4), ("今天", 0.4, 0.8), ("讨论", 0.8, 1.2), ("这个", 1.2, 1.6),
        ("非常", 1.6, 2.0), ("重要", 2.0, 2.4), ("的", 2.4, 2.6), ("技术", 2.6, 3.0), ("方案", 3.0, 3.5),
    ])
    cues_zh = split_words_to_cues(zh_words, lang="zh", max_dur=5.5, max_chars=12)
    _assert_invariants(zh_words, cues_zh)

    ko_words = _mk_words_ja([
        (" 우리는", 0.0, 0.5), (" 오늘", 0.5, 1.0), (" 아주", 1.0, 1.4), (" 중요한", 1.4, 1.9), (" 문제를", 1.9, 2.4), (" 논의합니다.", 2.4, 3.0),
    ])
    cues_ko = split_words_to_cues(ko_words, lang="ko", max_dur=5.5, max_chars=22)
    assert "".join(c[2] for c in cues_ko).replace(" ", "") == "".join(w.text for w in ko_words).replace(" ", "")


def test_p4d_chunk_holdback_prevents_ketsueki_and_ryouri_tte_splits() -> None:
    # 1) YNEe6ld_vnk 16.82s 실사례 재현: `血` (15.36..16.82) | `液` (16.82..17.14)가 safe_cut=16.40에 걸쳐도 내부 절단 금지
    coord = ChunkWordBoundaryCoordinator()
    w0 = _mk_words_ja([
        ("一回", 13.94, 14.54), ("そぎ", 14.54, 14.76), ("落", 14.76, 14.84), ("とした", 14.84, 14.96), ("ら", 14.96, 14.98),
        ("ちょっと", 14.98, 15.36), ("血", 15.36, 16.82), ("液", 16.82, 17.14), ("チ", 17.14, 17.24), ("ーム", 17.24, 17.42), ("さん", 17.42, 17.56),
    ])
    seg0 = AsrSegment(index=1, start_sec=13.94, end_sec=17.56, text="".join(w.text for w in w0), language="ja", words=w0)
    com0 = coord.apply_trailing_holdback([seg0], chunk_end=18.0, is_final_chunk=False, language="ja")
    hold_txt = "".join(w.text for w in coord.holdback_words)
    com_txt = "".join(s.text for s in com0)
    assert "血液" in hold_txt
    assert not com_txt.endswith("血")

    # 다음 청크(15.5~20.8s)가 겹쳐 도착하면 `血液チェック...`가 손실·중복 없이 이어져야 함
    w1 = _mk_words_ja([
        ("あ、", 16.14, 16.56), ("ちょっと", 16.56, 16.68), ("血", 16.68, 16.84), ("液", 16.84, 17.16),
        ("チェック", 17.16, 17.6), ("と", 17.6, 17.75), ("検査", 17.75, 18.2), ("戻したい", 18.2, 19.0),
    ])
    seg1 = AsrSegment(index=1, start_sec=16.14, end_sec=19.0, text="".join(w.text for w in w1), language="ja", words=w1)
    rec1 = coord.reconcile_leading_segments([seg1], chunk_start=15.5, language="ja")
    assert any("血液チェック" in s.text for s in rec1)

    # 2) GZRCpEGmhS0 16.70s 실사례 재현: `堀本さん料理 | ってどういう...` -> 소문자 'っ' 조사 직전 분리 회피
    coord2 = ChunkWordBoundaryCoordinator()
    gw0 = _mk_words_ja([
        ("堀本", 15.26, 15.65), ("さん", 15.65, 15.95), ("料", 15.95, 16.21), ("理", 16.21, 16.70),
        ("って", 16.70, 16.80), ("どう", 16.80, 16.96), ("いう", 16.96, 17.04), ("意味", 17.04, 17.10),
        ("ですか", 17.10, 17.26), ("待って", 17.26, 17.62), ("俺", 17.62, 17.88),
    ])
    gseg0 = AsrSegment(index=1, start_sec=15.26, end_sec=17.88, text="".join(w.text for w in gw0), language="ja", words=gw0)
    gcom0 = coord2.apply_trailing_holdback([gseg0], chunk_end=18.0, is_final_chunk=False, language="ja")
    ghold_txt = "".join(w.text for w in coord2.holdback_words)
    gcom_txt = "".join(s.text for s in gcom0)
    assert not ghold_txt.startswith("って")
    assert ("料理って" in gcom_txt) or ("料理って" in ghold_txt)


def test_p4d_preserves_speaker_boundary_silence_and_seek_reset() -> None:
    # 1) 청크 경계 직전 화자 전환(S1 -> S2) 시 화자 경계에서 holdback 분리 및 병합 금지
    coord = ChunkWordBoundaryCoordinator()
    w_s1 = _mk_words_ja([("今日", 15.0, 15.5), ("の", 15.5, 15.7), ("会議", 15.7, 16.3), ("は", 16.3, 16.5), ("終わりです", 16.5, 16.8)])
    w_s2 = _mk_words_ja([("ありがとう", 16.9, 17.4), ("ございます", 17.4, 17.85)])
    seg1 = AsrSegment(index=1, start_sec=15.0, end_sec=16.8, text="今日の会議は終わりです", language="ja", speaker="S1", words=w_s1)
    seg2 = AsrSegment(index=2, start_sec=16.9, end_sec=17.85, text="ありがとうございます", language="ja", speaker="S2", words=w_s2)
    com0 = coord.apply_trailing_holdback([seg1, seg2], chunk_end=18.0, is_final_chunk=False, language="ja")
    assert com0 and all(s.speaker == "S1" for s in com0)
    assert [w.text for w in coord.holdback_words] == ["ありがとう", "ございます"]

    # 2) Seek / generation 변경 시 reset()으로 이전 holdback 완전 초기화 + 긴 무음 뒤 새 발화 오염 없음
    coord.reset()
    assert coord.holdback_words == []
    assert coord.committed_tail_words == []
    assert coord.has_continuous_anchor(60.0) is False

    w_after = _mk_words_ja([("新しい", 60.2, 60.7), ("シーン", 60.7, 61.2), ("です。", 61.2, 61.6)])
    seg_after = AsrSegment(index=1, start_sec=60.2, end_sec=61.6, text="新しいシーンです。", language="ja", speaker="S1", words=w_after)
    rec_after = coord.reconcile_leading_segments([seg_after], chunk_start=60.0, language="ja")
    assert len(rec_after) == 1 and rec_after[0].text == "新しいシーンです。"

    # 3) 料理 중복 재인식 및 긴 무음 뒤 정상 flush
    w_dup = _mk_words_ja([("料", 15.9, 16.2), ("理", 16.2, 16.6), ("の", 16.6, 16.75), ("量", 16.75, 17.1), ("です。", 17.1, 17.5)])
    seg_dup = AsrSegment(index=1, start_sec=15.9, end_sec=17.5, text="料理の量です。", language="ja", words=w_dup)
    # 17.5 -> 20.0 (끝 무음 2.5s >= silence_flush_margin_sec) => holdback 없이 전량 확정
    com_silent = coord.apply_trailing_holdback([seg_dup], chunk_end=20.0, is_final_chunk=False, language="ja")
    assert len(com_silent) == 1 and coord.holdback_words == []


# ══════════════════════════════════════════════════════════════════════════════
# [test_postprocessor.py]
# ══════════════════════════════════════════════════════════════════════════════

from core.domain.models import AsrSegment, SubtitleSegment
from core.infra.subtitle.postprocessor import (
    filter_asr_segments,
    is_hallucinated_text,
    is_low_confidence_filler,
    postprocess_subtitle_segments,
    wrap_korean_subtitle,
)


def test_postprocess_preserves_audio_timing_for_long_translation() -> None:
    original = SubtitleSegment(
        index=1, start_sec=12.34, end_sec=20.89,
        source_text="source without word alignment",
        translated_text="아주 긴 번역이라도 음성 정렬 정보 없이 글자 수로 시간을 나누면 싱크가 어긋납니다. 원래 음성 구간은 그대로 유지해야 합니다.",
    )
    parts = postprocess_subtitle_segments([original])
    assert len(parts) == 1
    assert parts[0].start_sec == original.start_sec
    assert parts[0].end_sec == original.end_sec
    assert "".join(parts[0].translated_text.split()) == "".join(original.translated_text.split())


def test_hallucination_detection_blocks_common_whisper_loops() -> None:
    assert is_hallucinated_text("ご視聴ありがとうございました。") is True
    assert is_hallucinated_text("ご視聴ありがとうございました") is True
    assert is_hallucinated_text("ん視聴ありがとうございました") is True
    assert is_hallucinated_text("ああああああああ") is True
    assert is_hallucinated_text("はいはいはいはい") is True
    assert is_hallucinated_text("...") is True
    assert is_hallucinated_text("今日はいい天気ですね。") is False


def test_low_confidence_filler_drops_moans_but_keeps_confident_replies() -> None:
    # 신음/저신뢰 단음절은 제거
    assert is_low_confidence_filler("うん", avg_logprob=-0.65, no_speech_prob=0.1) is True
    assert is_low_confidence_filler("あっ...", avg_logprob=-0.20, no_speech_prob=0.60) is True
    # 고신뢰 맞장구나 일반 발화는 유지
    assert is_low_confidence_filler("はい", avg_logprob=-0.10, no_speech_prob=0.05) is False
    assert is_low_confidence_filler("港区以外知らないかな", avg_logprob=-0.80, no_speech_prob=0.50) is False

    filtered = filter_asr_segments(
        [
            AsrSegment(index=1, start_sec=1.0, end_sec=1.5, text="うん", avg_logprob=-0.65, no_speech_prob=0.2),
            AsrSegment(index=2, start_sec=2.0, end_sec=2.5, text="はい", avg_logprob=-0.10, no_speech_prob=0.05),
        ],
        enable_hallucination_filter=True,
    )
    assert [s.text for s in filtered] == ["はい"]


def test_filter_asr_segments_drops_consecutive_duplicates_and_reindexes() -> None:
    raw = [
        AsrSegment(index=1, start_sec=0.0, end_sec=1.5, text="こんにちは"),
        AsrSegment(index=2, start_sec=1.6, end_sec=3.0, text="ご視聴ありがとうございました"),
        AsrSegment(index=3, start_sec=3.1, end_sec=4.0, text="元気ですか"),
        AsrSegment(index=4, start_sec=4.1, end_sec=5.0, text="元気ですか"),
        AsrSegment(index=5, start_sec=5.1, end_sec=6.0, text="元気ですか"),
        AsrSegment(index=6, start_sec=5.12, end_sec=6.0, text="元気ですか"),
    ]
    filtered = filter_asr_segments(raw, enable_hallucination_filter=True)
    assert [s.text for s in filtered] == ["こんにちは", "元気ですか", "元気ですか", "元気ですか"]
    assert [s.start_sec for s in filtered] == [0.0, 3.1, 4.1, 5.1]
    assert [s.index for s in filtered] == [1, 2, 3, 4]


def test_wrap_korean_subtitle_balances_two_lines() -> None:
    long_line = "오늘 날씨가 정말 맑아서 공원에 산책하러 가고 싶네요"
    wrapped = wrap_korean_subtitle(long_line, max_line_chars=18)
    lines = wrapped.splitlines()
    assert len(lines) == 2
    assert all(len(line) <= 21 for line in lines)


def test_postprocess_fixes_overlapping_timestamps_and_min_duration() -> None:
    segments = [
        SubtitleSegment(index=1, start_sec=1.0, end_sec=4.0, source_text="a", translated_text="첫 번째 자막"),
        SubtitleSegment(index=2, start_sec=2.5, end_sec=2.7, source_text="b", translated_text="두 번째 자막"),
    ]
    out = postprocess_subtitle_segments(segments, min_duration_sec=0.7)
    assert out[0].end_sec <= out[1].start_sec
    assert out[1].end_sec - out[1].start_sec >= 0.69


def test_clean_colloquial_asr_text_and_english_filler_filtering() -> None:
    from core.infra.subtitle.postprocessor import clean_colloquial_asr_text

    assert clean_colloquial_asr_text("um, uh, We actually need this.") == "We actually need this."
    assert clean_colloquial_asr_text("I I I think it works") == "I think it works"
    assert clean_colloquial_asr_text("Um.") == "Um."

    assert is_low_confidence_filler("Um.", avg_logprob=-0.62, no_speech_prob=0.1) is True
    assert is_low_confidence_filler("Uh,", avg_logprob=-0.20, no_speech_prob=0.55) is True
    # Parakeet TDT 등 확률 미제공 모델에서도 0.75초 이하 단독 필러('Uh')는 자막 제외
    assert is_low_confidence_filler("Uh", duration_sec=0.0) is True
    assert is_low_confidence_filler("Um.", duration_sec=0.4) is True
    assert is_low_confidence_filler("Hello.", duration_sec=0.4) is False

    filtered = filter_asr_segments(
        [
            AsrSegment(index=1, start_sec=0.0, end_sec=0.4, text="Um...", avg_logprob=-0.62, no_speech_prob=0.3),
            AsrSegment(index=2, start_sec=0.5, end_sec=2.1, text="uh, Here is the the the main feature."),
        ],
        enable_hallucination_filter=True,
    )
    assert [s.text for s in filtered] == ["Here is the main feature."]


def test_sanitize_json_artifacts_arrows_and_youtube_cc_markers(tmp_path) -> None:
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.infra.subtitle.extractor import (
        parse_subtitle_text_to_asr_segments,
        parse_youtube_json3_to_asr_segments,
    )
    from core.infra.translation.prompt_utils import (
        parse_json_translation_output,
        sanitize_translated_subtitle_text,
    )
    from core.service.translation_helper import translate_chunk_with_cache, translation_batch_cache_keys
    from core.infra.translation.prompt_utils import build_asr_line_hints

    assert (
        sanitize_translated_subtitle_text(")), 전혀 신경 쓰던 곳은 아니었어. (}), {")
        == "전혀 신경 쓰던 곳은 아니었어."
    )
    assert sanitize_translated_subtitle_text("솔직히 페로 제도처럼이었지. (}), {") == "솔직히 페로 제도처럼이었지."
    assert sanitize_translated_subtitle_text(">> 근데 진짜 멋진 해안 절벽이 있네.") == "근데 진짜 멋진 해안 절벽이 있네."
    assert sanitize_translated_subtitle_text("아 ㅡㅡ 진짜 -- 그렇구나?.") == "아 진짜 그렇구나?"
    assert sanitize_translated_subtitle_text(">>") == ""

    raw_json = (
        '{"translations": ['
        '{"id": 1, "text": ")), 전혀 신경 쓰던 곳은 아니었어. (}), {"}, '
        '{"id": 2, "text": ">> 근데 진짜 멋져. ㅡㅡ"}'
        "]}"
    )
    assert parse_json_translation_output(raw_json, 2) == [
        "전혀 신경 쓰던 곳은 아니었어.",
        "근데 진짜 멋져.",
    ]

    vtt = (
        "WEBVTT\n\n"
        "00:01:05.000 --> 00:01:06.000\n"
        ">>\n\n"
        "00:01:07.840 --> 00:01:11.070\n"
        ">> But nevertheless, there is a really nice sea stack here,\n"
    )
    vtt_segs = parse_subtitle_text_to_asr_segments(vtt, language="en")
    assert [s.text for s in vtt_segs] == ["But nevertheless, there is a really nice sea stack here,"]

    json3_payload = (
        '{"events": ['
        '{"tStartMs": 1000, "dDurationMs": 500, "segs": [{"utf8": ">>"}]},'
        '{"tStartMs": 2000, "dDurationMs": 2000, "segs": [{"utf8": ">> Hello there!"}]}'
        "]}"
    )
    j3_segs = parse_youtube_json3_to_asr_segments(json3_payload, language="en")
    assert [s.text for s in j3_segs] == ["Hello there!"]

    # 이미 오염된 캐시 항목도 조회 즉시 정화되어 반환·재저장되어야 함
    cache = SqliteTranslationCache(tmp_path / "cache.db")
    cues = [AsrSegment(index=1, start_sec=1.0, end_sec=2.0, text="for sure, but", language="en")]
    s_key = translation_batch_cache_keys("llm_local:demo", cues, context_before=[],
                                         line_hints=build_asr_line_hints(cues, target_lang="ko"))[0]
    cache.put("for sure, but", "그럼, 그런데. (}), {", "en", "ko", s_key)

    class _NeverCalledTranslator:
        def translate_batch(self, *args, **kwargs):
            raise AssertionError("should hit healed cache")

    out = translate_chunk_with_cache(
        cues,
        _NeverCalledTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="llm_local:demo",
        use_cache=True,
        context_before=[],
    )
    assert out[0].translated_text == "그럼, 그런데."
    assert cache.get("for sure, but", "en", "ko", s_key) == "그럼, 그런데."
