"""Word-Timeline SSOT (TimeAwareWordStitcher · Tail Holdback · CoverageGuard) 회귀 테스트."""
from __future__ import annotations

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

