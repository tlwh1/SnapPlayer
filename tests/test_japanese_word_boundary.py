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
