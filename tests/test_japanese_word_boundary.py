"""P4-B 일본어 단어 경계 최적화 회귀 및 불변 조건 테스트."""

from __future__ import annotations

from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.vad_segmenter import choose_ja_split_index, split_words_to_cues
from core.service.live.chunk_word_boundary import ChunkWordBoundaryCoordinator


def _mk_words(tokens: list[tuple[str, float, float]]) -> list[AsrWord]:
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
    words = _mk_words([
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
    words = _mk_words(tokens)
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
    words = _mk_words(tokens)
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
    words = _mk_words(tokens)
    cues = split_words_to_cues(words, lang="ja", max_dur=5.5, max_chars=24)
    _assert_invariants(words, cues)
    assert not any(c[2].startswith("って") for c in cues)


def test_ja_split_avoids_number_and_counter_unit_split() -> None:
    tokens = [
        ("昨日", 0.0, 0.4), ("は", 0.4, 0.6), ("会議室", 0.6, 1.1), ("に", 1.1, 1.3),
        ("新しい", 1.3, 1.7), ("プロジェクト", 1.7, 2.2), ("の", 2.2, 2.3), ("メンバー", 2.3, 2.8), ("が", 2.8, 3.0),
        ("全部で", 3.0, 3.4), ("35", 3.4, 3.8), ("人", 3.8, 4.1), ("集まって", 4.1, 4.7), ("議論しました。", 4.7, 5.4),
    ]
    words = _mk_words(tokens)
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

    kata_words = _mk_words([
        ("パーソナル", 0.0, 0.6), ("コンピュータ", 0.6, 1.3), ("ネットワーク", 1.3, 2.0),
        ("セキュリティ", 2.0, 2.7), ("プロトコル", 2.7, 3.4), ("アップグレード", 3.4, 4.2),
    ])
    cues = split_words_to_cues(kata_words, lang="ja", max_dur=5.5, max_chars=20)
    _assert_invariants(kata_words, cues)


def test_ja_split_unpunctuated_long_speech_and_ssot_speaker_preserved() -> None:
    # 구두점 없는 긴 일본어 + 화자 전환 경계 + SSOT Holdback 호환성 확인
    coord = ChunkWordBoundaryCoordinator()
    w_s1 = _mk_words([
        ("ええと", 0.0, 0.4), ("私", 0.4, 0.7), ("が", 0.7, 0.8), ("担当", 0.8, 1.2), ("している", 1.2, 1.6),
        ("資料", 1.6, 2.0), ("は", 2.0, 2.2), ("明日", 2.2, 2.6), ("の", 2.6, 2.8), ("午前", 2.8, 3.2),
        ("10", 3.2, 3.5), ("時", 3.5, 3.7), ("までに", 3.7, 4.1), ("提出", 4.1, 4.5), ("します", 4.5, 4.9),
    ])
    w_s2 = _mk_words([
        ("わかり", 5.8, 6.2), ("ました", 6.2, 6.6), ("では", 6.6, 6.9), ("確認", 6.9, 7.3), ("します", 7.3, 7.7),
    ])
    seg1 = AsrSegment(index=1, start_sec=0.0, end_sec=4.9, text="".join(w.text for w in w_s1), language="ja", speaker="S1", words=w_s1)
    seg2 = AsrSegment(index=2, start_sec=5.8, end_sec=7.7, text="".join(w.text for w in w_s2), language="ja", speaker="S2", words=w_s2)
    committed = coord.apply_trailing_holdback([seg1, seg2], chunk_end=8.0, is_final_chunk=True, language="ja")
    assert len(committed) == 2
    assert committed[0].speaker == "S1" and committed[1].speaker == "S2"
    assert "10時" in committed[0].text


def test_zh_and_ko_paths_remain_unchanged() -> None:
    zh_words = _mk_words([
        ("我们", 0.0, 0.4), ("今天", 0.4, 0.8), ("讨论", 0.8, 1.2), ("这个", 1.2, 1.6),
        ("非常", 1.6, 2.0), ("重要", 2.0, 2.4), ("的", 2.4, 2.6), ("技术", 2.6, 3.0), ("方案", 3.0, 3.5),
    ])
    cues_zh = split_words_to_cues(zh_words, lang="zh", max_dur=5.5, max_chars=12)
    _assert_invariants(zh_words, cues_zh)

    ko_words = _mk_words([
        (" 우리는", 0.0, 0.5), (" 오늘", 0.5, 1.0), (" 아주", 1.0, 1.4), (" 중요한", 1.4, 1.9), (" 문제를", 1.9, 2.4), (" 논의합니다.", 2.4, 3.0),
    ])
    cues_ko = split_words_to_cues(ko_words, lang="ko", max_dur=5.5, max_chars=22)
    assert "".join(c[2] for c in cues_ko).replace(" ", "") == "".join(w.text for w in ko_words).replace(" ", "")


def test_p4d_chunk_holdback_prevents_ketsueki_and_ryouri_tte_splits() -> None:
    # 1) YNEe6ld_vnk 16.82s 실사례 재현: `血` (15.36..16.82) | `液` (16.82..17.14)가 safe_cut=16.40에 걸쳐도 내부 절단 금지
    coord = ChunkWordBoundaryCoordinator()
    w0 = _mk_words([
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
    w1 = _mk_words([
        ("あ、", 16.14, 16.56), ("ちょっと", 16.56, 16.68), ("血", 16.68, 16.84), ("液", 16.84, 17.16),
        ("チェック", 17.16, 17.6), ("と", 17.6, 17.75), ("検査", 17.75, 18.2), ("戻したい", 18.2, 19.0),
    ])
    seg1 = AsrSegment(index=1, start_sec=16.14, end_sec=19.0, text="".join(w.text for w in w1), language="ja", words=w1)
    rec1 = coord.reconcile_leading_segments([seg1], chunk_start=15.5, language="ja")
    assert any("血液チェック" in s.text for s in rec1)

    # 2) GZRCpEGmhS0 16.70s 실사례 재현: `堀本さん料理 | ってどういう...` -> 소문자 'っ' 조사 직전 분리 회피
    coord2 = ChunkWordBoundaryCoordinator()
    gw0 = _mk_words([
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
    w_s1 = _mk_words([("今日", 15.0, 15.5), ("の", 15.5, 15.7), ("会議", 15.7, 16.3), ("は", 16.3, 16.5), ("終わりです", 16.5, 16.8)])
    w_s2 = _mk_words([("ありがとう", 16.9, 17.4), ("ございます", 17.4, 17.85)])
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

    w_after = _mk_words([("新しい", 60.2, 60.7), ("シーン", 60.7, 61.2), ("です。", 61.2, 61.6)])
    seg_after = AsrSegment(index=1, start_sec=60.2, end_sec=61.6, text="新しいシーンです。", language="ja", speaker="S1", words=w_after)
    rec_after = coord.reconcile_leading_segments([seg_after], chunk_start=60.0, language="ja")
    assert len(rec_after) == 1 and rec_after[0].text == "新しいシーンです。"

    # 3) 料理 중복 재인식 및 긴 무음 뒤 정상 flush
    w_dup = _mk_words([("料", 15.9, 16.2), ("理", 16.2, 16.6), ("の", 16.6, 16.75), ("量", 16.75, 17.1), ("です。", 17.1, 17.5)])
    seg_dup = AsrSegment(index=1, start_sec=15.9, end_sec=17.5, text="料理の量です。", language="ja", words=w_dup)
    # 17.5 -> 20.0 (끝 무음 2.5s >= silence_flush_margin_sec) => holdback 없이 전량 확정
    com_silent = coord.apply_trailing_holdback([seg_dup], chunk_end=20.0, is_final_chunk=False, language="ja")
    assert len(com_silent) == 1 and coord.holdback_words == []

