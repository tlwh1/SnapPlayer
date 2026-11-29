"""원음 프로소디 추출·피치/강약 보정·이원화 더빙(dub_text)·도메인 확장·ASR 오분절 복구 테스트."""

from __future__ import annotations

import numpy as np

from core.domain.interfaces import TranslationCacheRepositoryInterface
from core.domain.models import AsrSegment, SubtitleSegment
from core.infra.asr.segment_prosody import (
    SpeakerProsodyBaseline,
    extract_raw_segment_prosody,
)
from core.infra.translation.domain_context import classify_media_domain, format_topic_context_block
from core.infra.translation.prompt_utils import repair_asr_subword_splits
from core.infra.tts.time_stretch import (
    apply_prosody_contour,
    apply_rms_gain_db,
    pitch_shift_preserving_duration,
)
from core.service.translation_helper import enrich_segments_with_dub_text, translate_chunk_with_cache


class _MemCache(TranslationCacheRepositoryInterface):
    def __init__(self) -> None:
        self._m: dict[tuple[str, str, str, str], str] = {}

    def get(self, source_text: str, source_lang: str, target_lang: str, context_hash: str) -> str | None:
        return self._m.get((source_text, source_lang, target_lang, context_hash))

    def put(self, source_text: str, translated_text: str, source_lang: str, target_lang: str, context_hash: str) -> None:
        self._m[(source_text, source_lang, target_lang, context_hash)] = translated_text


class _StubDubTranslator:
    translator_id = "llm_local"
    is_loaded = True

    def __init__(self) -> None:
        self.translated_inputs: list[str] = []
        self.condense_calls: int = 0

    def translate_batch(self, texts: list[str], **_kwargs: object) -> list[str]:
        self.translated_inputs.extend(texts)
        return ["살짝 경련하다가 반응이 사라집니다." for _ in texts]

    def condense_for_dubbing_batch(self, items: list[dict[str, object]], **_kwargs: object) -> list[str]:
        self.condense_calls += 1
        return ["증거와 전문가 조언이 중요합니다." for _ in items]


def _make_tone(freq_hz: float, amp: float, dur_sec: float = 0.8, sr: int = 16000) -> np.ndarray:
    t = np.arange(int(round(dur_sec * sr)), dtype=np.float32) / float(sr)
    return (amp * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)


def _peak_freq_hz(samples: np.ndarray, sr: int = 16000) -> float:
    win = np.hanning(samples.size).astype(np.float32)
    mag = np.abs(np.fft.rfft(samples * win))
    freqs = np.fft.rfftfreq(samples.size, 1.0 / float(sr))
    return float(freqs[int(np.argmax(mag))])


def test_pitch_shift_preserving_duration_tracks_direction_and_sample_count() -> None:
    sr = 16000
    tone = _make_tone(180.0, 0.35, dur_sec=0.8, sr=sr)

    up = pitch_shift_preserving_duration(tone, sr, +2.0)
    down = pitch_shift_preserving_duration(tone, sr, -2.0)

    assert up.size == tone.size
    assert down.size == tone.size
    assert _peak_freq_hz(up, sr) > 195.0
    assert _peak_freq_hz(down, sr) < 168.0
    assert float(np.max(np.abs(up))) <= 0.985


def test_apply_rms_gain_db_and_prosody_contour_clamps_without_clipping() -> None:
    sr = 16000
    loud = _make_tone(200.0, 0.85, dur_sec=0.4, sr=sr)
    boosted = apply_rms_gain_db(loud, +6.0, max_peak=0.96)
    assert boosted.size == loud.size
    assert float(np.max(np.abs(boosted))) <= 0.961

    quiet = _make_tone(150.0, 0.15, dur_sec=0.5, sr=sr)
    contoured = apply_prosody_contour(quiet, sr, pitch_shift_st=+1.5, gain_db=+2.0)
    assert contoured.size == quiet.size
    assert float(np.sqrt(np.mean(contoured ** 2))) > float(np.sqrt(np.mean(quiet ** 2)))


def test_segment_prosody_and_speaker_baseline_detect_relative_tone() -> None:
    sr = 16000
    base = SpeakerProsodyBaseline()
    calm_pcm = _make_tone(100.0, 0.12, dur_sec=1.0, sr=sr)
    mid_pcm = _make_tone(115.0, 0.18, dur_sec=1.0, sr=sr)
    high_pcm = _make_tone(148.0, 0.28, dur_sec=1.0, sr=sr)

    base.observe_and_resolve("S1", extract_raw_segment_prosody(calm_pcm, sr))
    base.observe_and_resolve("S1", extract_raw_segment_prosody(mid_pcm, sr))
    high_res = base.observe_and_resolve("S1", extract_raw_segment_prosody(high_pcm, sr))

    assert high_res.f0_med_hz > 140.0
    # 포먼트 이동으로 같은 화자 음색이 굵어지거나 얇아지지 않도록 피치 시프트는 항상 0.0 고정
    assert high_res.pitch_shift_st == 0.0
    assert high_res.gain_db > 0.4
    assert high_res.tone_tag == "energetic_high"
    assert high_res.qwen_instruct


def test_medical_bio_domain_detects_organ_and_dna_translation_context() -> None:
    lines = [
        "Your blood stops moving while heart and lungs begin to shut down.",
        "Lactic acid builds up as enzymes break cell membranes apart.",
        "Many cells are still translating your DNA into proteins.",
    ]
    prof = classify_media_domain(title="Dying Is Complicated", sample_lines=lines)
    assert prof is not None
    assert prof.domain_id == "medical_bio"

    block = format_topic_context_block(
        video_title="Dying Is Complicated",
        source_lines=["Many cells are still translating your DNA into proteins."],
        target_lang="Korean",
    )
    assert "단백질 합성/유전자 발현" in block


def test_repair_asr_subword_splits_fixes_fragments_without_false_joins() -> None:
    assert repair_asr_subword_splits("Jer ks a bit.") == "Jerks a bit."
    assert repair_asr_subword_splits("Our newest Mer ch drop") == "Our newest Merch drop"
    assert repair_asr_subword_splits("activate stress respons es") == "activate stress responses"
    # 정상 영어 표현은 절대 합치지 않아야 함
    assert repair_asr_subword_splits("In less than 20 minutes, way less efficient") == "In less than 20 minutes, way less efficient"
    assert repair_asr_subword_splits("walk in to check") == "walk in to check"


def test_enrich_segments_with_dub_text_keeps_screen_subtitle_and_sets_concise_dub_text() -> None:
    segs = [
        SubtitleSegment(
            index=1,
            start_sec=0.0,
            end_sec=2.0,
            source_text="Like us, they make sure work relies on evidence and consultation with experts.",
            translated_text="우리처럼 그들도 증거에 기반하고 전문가들과 상의하는지 정말 중요하게 신경 씁니다.",
            source_lang="en",
            target_lang="ko",
        ),
    ]
    tr = _StubDubTranslator()
    # raw_1x = 3.2s vs slot 2.0 (+0.75 tail = 2.75 -> wait 1 seg has tail +0.75 => add seg 2 immediately after)
    segs.append(
        SubtitleSegment(
            index=2,
            start_sec=2.0,
            end_sec=4.0,
            source_text="And it is free.",
            translated_text="그리고 무료입니다.",
            source_lang="en",
            target_lang="ko",
        )
    )
    updated, changed = enrich_segments_with_dub_text(
        segs,
        translator=tr,
        duration_predictor=lambda txt: 3.1 if "중요하게" in txt else (1.8 if "조언" in txt else 0.9),
        source_lang="en",
        target_lang="ko",
    )
    assert changed == [0]
    assert updated[0].translated_text == segs[0].translated_text
    assert updated[0].dub_text == "증거와 전문가 조언이 중요합니다."
    assert updated[0].to_dict()["dub_text"] == "증거와 전문가 조언이 중요합니다."
    assert "dub_text" not in updated[1].to_dict()


def test_translate_chunk_repairs_asr_split_before_sending_to_translator() -> None:
    from core.infra.translation.register_consistency import SpeakerRegisterTracker

    tr = _StubDubTranslator()
    tracker = SpeakerRegisterTracker(preferred_register="casual")
    subs = translate_chunk_with_cache(
        [
            AsrSegment(index=1, start_sec=0.0, end_sec=1.4, text="Jer ks a bit.", language="en", speaker="S1"),
            AsrSegment(index=2, start_sec=1.4, end_sec=3.0, text="Another short bit.", language="en", speaker="S1"),
        ],
        tr,
        _MemCache(),
        source_lang="en",
        target_lang="ko",
        model_cache_key="test-repair",
        use_cache=False,
        context_before=[],
        register_tracker=tracker,
        dub_duration_predictor=lambda txt: 2.5 if len(txt) > 14 else 1.2,
    )
    assert subs[0].source_text == "Jer ks a bit."
    assert tr.translated_inputs[0] == "Jerks a bit."


def test_repair_asr_spoken_tech_and_ai_vs_science_context_disambiguation() -> None:
    from core.infra.translation.terminology_ko import correct_korean_translation_calques

    # 1) ASR 구어체 분절·기술 표기·말더듬 복구
    assert repair_asr_subword_splits("draw three D horse with three JS.") == "draw 3D horse with Three.js."
    assert repair_asr_subword_splits("But but you might be wondering") == "But you might be wondering"
    assert repair_asr_subword_splits("use it in their anti-gravity IDE") == "use it in their Antigravity IDE"
    assert repair_asr_subword_splits("only includes Opus five point five") == "only includes Opus 5.5"
    assert repair_asr_subword_splits("can Ne on generate a 3JS scene?") == "can Neon generate a Three.js scene?"
    assert repair_asr_subword_splits("at a$1.5 trillion and fifteen $15") == "at a $1.5 trillion and $15"

    # 2) 도메인 앵커: AI 영상에서는 Hydrogen/Carbon/Neon/Argon을 모델 고유명사 음차로 안내
    ai_block = format_topic_context_block(
        video_title="Google Neon vs Carbon & Hydrogen",
        media_context="Google dropped Gemini 4 Neon mid-tier model.",
        source_lines=["how it fits next to hydrogen and carbon", "use Antigravity IDE"],
        target_lang="Korean",
    )
    assert "하이드로젠 / 카본 / 네온 / 아르곤" in ai_block
    assert "안티그래비티" in ai_block

    # 3) AI 문맥에서는 원소명 직역('수소', '탄소')과 제품명 직역('무중력 IDE', '인공 분석', 'D자 모양 말 세 마리') 교정
    ai_ctx = "Google released Gemini 4 Neon, Hydrogen, Carbon, Argon, Antigravity IDE, and Artificial Analysis benchmarks."
    assert (
        correct_korean_translation_calques(
            "how it fits next to hydrogen and carbon,",
            "수소랑 탄소 옆에 어떻게 들어맞는지 알아볼 거야.",
            source_lang="en",
            target_lang="ko",
            batch_source_context=ai_ctx,
        )
        == "하이드로젠이랑 카본 옆에 어떻게 들어맞는지 알아볼 거야."
    )
    assert (
        correct_korean_translation_calques(
            "use it in their Antigravity IDE,",
            "걔네의 무중력 IDE에서 쓰는 걸 추천해.",
            source_lang="en",
            target_lang="ko",
            batch_source_context=ai_ctx,
        )
        == "걔네의 안티그래비티 IDE에서 쓰는 걸 추천해."
    )
    assert (
        correct_korean_translation_calques(
            "On the artificial analysis intelligence index,",
            "인공 분석 지능 지수에서는,",
            source_lang="en",
            target_lang="ko",
            batch_source_context=ai_ctx,
        )
        == "아티피셜 어낼리시스 지능 지수에서는,"
    )
    assert (
        correct_korean_translation_calques(
            "draw 3D horse with Three.js.",
            "D자 모양 말 세 마리를 JS 세 개로 그리는 거 말이야.",
            source_lang="en",
            target_lang="ko",
            batch_source_context=ai_ctx,
        )
        == "3D 말을 Three.js로 그리는 거 말이야."
    )

    # 4) 반대로 실제 과학/화학/탄소배출/네온사인/우주 무중력 문맥에서는 원어 직역을 건드리지 않아야 함
    assert (
        correct_korean_translation_calques(
            "Water is made of hydrogen and oxygen atoms in chemistry.",
            "물은 화학에서 수소와 산소 원자로 이루어져 있어.",
            source_lang="en",
            target_lang="ko",
            batch_source_context="chemistry hydrogen atom molecule",
        )
        == "물은 화학에서 수소와 산소 원자로 이루어져 있어."
    )
    assert (
        correct_korean_translation_calques(
            "Reducing carbon emissions helps stop climate change.",
            "탄소 배출을 줄이면 기후 변화를 막는 데 도움이 돼.",
            source_lang="en",
            target_lang="ko",
            batch_source_context="carbon emissions climate change",
        )
        == "탄소 배출을 줄이면 기후 변화를 막는 데 도움이 돼."
    )
    assert (
        correct_korean_translation_calques(
            "In zero gravity, astronauts float in the space station.",
            "무중력 상태에서 우주비행사들이 우주정거장에 떠다녀.",
            source_lang="en",
            target_lang="ko",
            batch_source_context="space astronauts zero gravity",
        )
        == "무중력 상태에서 우주비행사들이 우주정거장에 떠다녀."
    )

