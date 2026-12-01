"""자막 구절 자동 병합(Clause Coalescing) 및 Supertonic-3 적응형 배속 상한 검증."""

from __future__ import annotations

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
