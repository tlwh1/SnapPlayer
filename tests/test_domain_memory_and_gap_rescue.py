"""유사 영상 스마트 도메인 메모리·ASR 미누락 복구·구두점 없는 run-on 이월·도메인 오염 차단 단위 테스트."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.domain.models import AsrSegment, AsrWord, SubtitleSegment
from core.infra.asr.segment_coalescer import coalesce_asr_segments
from core.infra.repository.domain_memory_repo import SqliteDomainMemoryRepository
from core.infra.translation.domain_context import classify_media_domain
from core.infra.translation.glossary_extractor import sanitize_extracted_glossary_entries
from core.infra.translation.prompt_utils import build_asr_line_hints, format_cue_hints_block
from core.infra.translation.terminology_ko import (
    correct_korean_translation_calques,
    repair_contextual_asr_terms,
)
from core.service.domain_memory_service import DomainMemoryService
from core.service.live.chunk_word_boundary import ChunkWordBoundaryCoordinator
from core.service.live.overlap_merger import merge_candidate_segments


def test_domain_memory_transfers_clean_knowledge_to_similar_video(tmp_path: Path) -> None:
    repo = SqliteDomainMemoryRepository(tmp_path / "domain_memory.db")
    svc = DomainMemoryService(repo)

    rec = svc.record_session_knowledge(
        title="Macroeconomics- Everything You Need to Know",
        media_context="Channel: Jacob Clifford | GDP, inflation, aggregate supply and demand, monetary policy.",
        sample_lines=[
            "Today we cover aggregate demand and aggregate supply.",
            "When bonds and interest rates shift, inflation follows.",
        ],
        source_lang="en",
        target_lang="ko",
        topic_premise="거시경제학 핵심 개념과 총수요·총공급 그래프 해설 강의",
        word_senses=[
            "supply=공급(경제 개념)",
            "demand=수요(경제 개념)",
            "bond=채권",
            "yield=수익률",
        ],
        glossary_entries=[
            "Jacob Clifford=제이콥 클리퍼드",
            "ultimate review packet=최종 복습 자료",
            "Federal Reserve=연방준비제도(연준)",
            "GDP=국내총생산(GDP)",
        ],
        hotwords=["Federal Reserve", "GDP", "macroeconomics"],
    )
    assert rec is not None and rec.domain_id == "finance_business"

    # 유사한 다른 거시경제 영상 진입 시 Chunk 0 전에 O(1) 예열 (채널 홍보/인명 노이즈 제외)
    matched = svc.lookup_similar(
        title="Macroeconomics Made Simple (Understand the Economy in One Video)",
        media_context="Channel: Martik Finance | inflation, interest rates, GDP, central bank reserves",
        source_lang="en",
        target_lang="ko",
    )
    assert matched is not None
    assert matched.domain_id == "finance_business"
    assert any(s.startswith("bond=채권") for s in matched.word_senses)
    assert any(g.startswith("Federal Reserve=") for g in matched.glossary_entries)
    assert all("clifford" not in g.lower() and "packet" not in g.lower() for g in matched.glossary_entries)

    # 전혀 다른 도메인(수면 뇌과학)에는 잘못 전이되지 않아야 함
    unrelated = svc.lookup_similar(
        title="What Happens to Your Brain While You Sleep?",
        media_context="Channel: Psych Explained | melatonin, hypothalamus, circadian rhythm, GABA",
        source_lang="en",
        target_lang="ko",
    )
    assert unrelated is None


def test_coalescer_carries_forward_unpunctuated_dangling_tail_and_short_comma_pair() -> None:
    words_a = [
        AsrWord("clifford", 1.63, 1.85, 0.9),
        AsrWord("welcome", 1.85, 2.05, 0.9),
        AsrWord("to", 2.05, 2.15, 0.9),
        AsrWord("acdc", 2.15, 2.35, 0.9),
        AsrWord("econ", 2.35, 2.55, 0.9),
        AsrWord("with", 2.55, 2.70, 0.9),
        AsrWord("all", 2.70, 2.85, 0.9),
        AsrWord("basic", 2.85, 3.00, 0.9),
        AsrWord("graphs", 3.00, 3.15, 0.9),
        AsrWord("so", 3.18, 3.30, 0.9),
        AsrWord("in", 3.30, 3.42, 0.9),
        AsrWord("this", 3.42, 3.58, 0.9),
        AsrWord("quick", 3.58, 3.82, 0.9),
    ]
    words_b = [
        AsrWord("video", 3.83, 4.10, 0.9),
        AsrWord("i'm", 4.10, 4.30, 0.9),
        AsrWord("going", 4.30, 4.55, 0.9),
        AsrWord("to", 4.55, 4.65, 0.9),
        AsrWord("cover", 4.65, 4.95, 0.9),
        AsrWord("everything", 4.95, 5.40, 0.9),
        AsrWord("you", 5.40, 5.55, 0.9),
        AsrWord("need.", 5.55, 5.95, 0.9),
    ]
    # 전체 길이가 max_latin_chars를 넘어도 run-on 끝의 'so in this quick'을 뒷문장으로 이월해 완결
    segs = [
        AsrSegment(1, 1.63, 3.82, "clifford welcome to acdc econ with all basic graphs so in this quick", language="en", words=words_a),
        AsrSegment(2, 3.83, 5.95, "video i'm going to cover everything you need for an introductory macroeconomics test.", language="en", words=words_b),
    ]
    coalesced = coalesce_asr_segments(segs)
    assert len(coalesced) == 2
    assert not coalesced[0].text.lower().endswith("in this quick")
    assert coalesced[1].text.lower().startswith("so in this quick video")

    # 95자 이하 짧은 쉼표 독립절 쌍은 억지 분리 없이 1개 문장으로 결합
    short_pair = [
        AsrSegment(1, 9.58, 11.40, "If you like Audio University's videos,", language="en"),
        AsrSegment(2, 11.52, 13.80, "you'll definitely want to check out Dan's channel.", language="en"),
    ]
    merged_short = coalesce_asr_segments(short_pair)
    assert len(merged_short) == 1
    assert "Dan's channel." in merged_short[0].text


def test_word_boundary_preserves_recovered_pre_holdback_words() -> None:
    wb = ChunkWordBoundaryCoordinator()
    wb.last_chunk_end_sec = 498.0
    wb.committed_tail_words = [
        AsrWord("to", 491.50, 491.70, 0.9),
        AsrWord("each", 491.70, 492.00, 0.9),
        AsrWord("other", 492.00, 492.50, 0.9),
    ]
    # 직전 청크 끝에서 497.77 단어만 보류되고 493~497 구간이 누락됐더라도 새 청크 오버랩 복구 단어는 보존해야 함
    wb.holdback_words = [AsrWord("take", 497.77, 497.89, 0.9)]
    wb.holdback_lang = "en"

    next_words = [
        AsrWord("stop", 495.50, 495.90, 0.9),
        AsrWord("sign", 495.90, 496.30, 0.9),
        AsrWord("right", 496.30, 496.70, 0.9),
        AsrWord("here", 496.70, 497.10, 0.9),
        AsrWord("take", 497.78, 497.92, 0.9),
        AsrWord("place.", 497.92, 498.40, 0.9),
    ]
    next_segs = [AsrSegment(1, 495.50, 498.40, "stop sign right here take place.", language="en", words=next_words)]
    reconciled = wb.reconcile_leading_segments(next_segs, chunk_start=498.0, language="en")
    joined = " ".join(s.text for s in reconciled).lower()
    assert "stop" in joined and "sign" in joined and "place" in joined


def test_aerospace_domain_asr_repair_and_cycle_sanitization() -> None:
    prof = classify_media_domain(
        title="Rocket engine cycles: How do you power a rocket engine?",
        sample_lines=["Full flow staged combustion cycle with a turbopump and preburner"],
    )
    assert prof is not None and prof.domain_id == "aerospace_engineering"

    cleaned = sanitize_extracted_glossary_entries(
        ["combustion cycle=연소 순환", "turbopump=터보펌프"],
        title="Rocket engine cycles",
        sample_text="rocket engine preburner turbopump",
        target_lang="ko",
    )
    assert "combustion cycle=연소 사이클" in cleaned

    assert repair_contextual_asr_terms(
        "you got to be asset compliant for transactions",
        source_lang="en",
        context="distributed SQL database CockroachDB Raft",
    ) == "you got to be ACID compliant for transactions"
    assert repair_contextual_asr_terms(
        "you have all this gabba all over the brain",
        source_lang="en",
        context="sleep stages hypothalamus neurons",
    ) == "you have all this GABA all over the brain"
    assert "연소 사이클" in correct_korean_translation_calques(
        "Full flow staged combustion cycle",
        "전유량 다단 연소 순환 방식",
        source_lang="en",
        target_lang="ko",
        batch_source_context="rocket engine turbopump preburner",
    )


def test_overlap_merger_preserves_dub_text_auto_on_duplicate_update() -> None:
    existing = SubtitleSegment(
        index=1,
        start_sec=24.0,
        end_sec=26.2,
        source_text="But notice what happens when the Fed lowers interest rates quickly.",
        translated_text="하지만 연준이 금리를 빠르게 인하할 때 무슨 일이 일어나는지 주목하세요.",
        dub_text=None,
        dub_text_auto=False,
    )
    existing_list = [existing]
    cand_with_dub = SubtitleSegment(
        index=1,
        start_sec=24.0,
        end_sec=26.2,
        source_text="But notice what happens when the Fed lowers interest rates quickly.",
        translated_text="하지만 연준이 금리를 빠르게 인하할 때 무슨 일이 일어나는지 주목하세요.",
        dub_text="연준이 금리를 급히 내릴 때 주목하세요.",
        dub_text_auto=True,
    )
    updated: list[SubtitleSegment] = []
    added, _ = merge_candidate_segments(existing_list, 2, [cand_with_dub], updated_out=updated)
    assert not added
    assert len(updated) == 1
    assert existing.dub_text == "연준이 금리를 급히 내릴 때 주목하세요."
    assert existing.dub_text_auto is True

    cand_without_dub = SubtitleSegment(
        index=1,
        start_sec=24.0,
        end_sec=26.5,
        source_text="But notice what happens when the Fed lowers interest rates quickly right now.",
        translated_text="금리 인하가 빠르게 진행될 때 나타나는 효과를 지금 확인해 보세요.",
        dub_text="",
        dub_text_auto=False,
    )
    updated2: list[SubtitleSegment] = []
    merge_candidate_segments(existing_list, 2, [cand_without_dub], updated_out=updated2)
    assert len(updated2) == 1
    assert existing.dub_text == ""
    assert existing.dub_text_auto is False


def test_domain_memory_bridges_zero_lexical_overlap_via_concept_cluster(tmp_path: Path) -> None:
    repo = SqliteDomainMemoryRepository(tmp_path / "dm_cluster.db")
    svc = DomainMemoryService(repo)
    rec = svc.record_session_knowledge(
        title="How Economic Machines Work",
        media_context="Inflation, bond yields, central bank liquidity and GDP cycles",
        sample_lines=[
            "Aggregate demand expands when interest rates stay low.",
            "Monetary policy tools target price stability.",
        ],
        source_lang="en",
        target_lang="ko",
        topic_premise="거시경제 유동성과 통화정책 메커니즘",
        word_senses=["yield=수익률", "bond=채권"],
        glossary_entries=["monetary policy=통화 정책", "Federal Reserve=연방준비제도"],
        hotwords=["Federal Reserve"],
    )
    assert rec is not None

    # 제목·컨텍스트 단어가 달라도 동일 개념 클러스터(__c_macro: central bank / interest rate / inflation 등)로 브리징
    matched = svc.lookup_similar(
        title="Federal Reserve Policy Explained",
        media_context="Why borrowing costs shift across cycles",
        source_lang="en",
        target_lang="ko",
    )
    assert matched is not None
    assert any(s.startswith("bond=채권") for s in matched.word_senses)


def test_prompt_utils_includes_korean_syllable_budget_in_line_hints() -> None:
    segs = [
        AsrSegment(1, 0.0, 2.0, "Central banks adjust short term rates to cool inflation pressures rapidly."),
    ]
    hints = build_asr_line_hints(segs, target_lang="ko", concise_dubbing=True)
    block = format_cue_hints_block(hints, len(segs), target_lang="ko")
    assert "Korean syllables" in block
    assert "Dubbing Concise Mode" in block


def test_overlap_merger_preserves_parallel_clause_and_glossary_fixes_gdp_gnp() -> None:
    # sleep_neuro 405~410s 실사례: 직전 문장 끝 3단어('it shuts off')를 공유해도 신규 내용어('consciousness')가 있는 순차 문장은 삭제 금지
    s1 = SubtitleSegment(
        index=1,
        start_sec=405.12,
        end_sec=407.39,
        source_text="So we're not thinking it shuts off that arousal.",
        translated_text="그래서 그 각성을 차단한다고 생각하지 않죠.",
    )
    s2 = SubtitleSegment(
        index=2,
        start_sec=407.72,
        end_sec=409.80,
        source_text="It shuts off consciousness, right?",
        translated_text="의식을 차단하는 거 맞죠?",
    )
    s3 = SubtitleSegment(
        index=3,
        start_sec=410.13,
        end_sec=412.75,
        source_text="So there's a first part that is our reticular formation.",
        translated_text="그 첫 부분이 바로 망상체입니다.",
    )
    added, _ = merge_candidate_segments([], 1, [s1, s2, s3])
    assert len(added) == 3
    assert any("consciousness" in x.source_text for x in added)

    # 진짜 청크 이음매 꼬리 반복(novel content 없음, seam_gap<=0.12)은 여전히 중복 차단
    tail_echo = SubtitleSegment(
        index=4,
        start_sec=407.42,
        end_sec=407.90,
        source_text="shuts off that arousal.",
        translated_text="각성을 차단하죠.",
    )
    added_echo, _ = merge_candidate_segments(list(added), 4, [tail_echo])
    assert not added_echo

    cleaned = sanitize_extracted_glossary_entries(
        ["GDP=국내총생산(GNP)", "GNP=국민총생산(GDP)"],
        title="Macroeconomics Made Simple",
        sample_text="GDP inflation monetary policy",
    )
    assert "GDP=국내총생산(GDP)" in cleaned
    assert "GNP=국민총생산(GNP)" in cleaned


def test_glossary_sanitization_strips_meta_parens_seeds_fuji_and_isolates_unrelated_senses(tmp_path) -> None:
    from core.infra.repository.domain_memory_repo import SqliteDomainMemoryRepository

    cleaned = sanitize_extracted_glossary_entries(
        [
            "Kase Filters=카세 필터(브랜드명)",
            "Fuji GFX system=후지 GFX 시스템(카메라 모델명)",
            "go-to=주로 쓰던",
            "three lenses=렌즈",
            "Lightroom=라이트룸(소프트웨어명)",
        ],
        title="What lenses to buy for landscape photography?",
        sample_text="Nikon Fuji GFX Lightroom",
        target_lang="ko",
        allow_long_hint=False,
    )
    assert cleaned == [
        "Kase Filters=카세 필터",
        "Fuji GFX system=후지 GFX 시스템",
        "Lightroom=라이트룸",
        "Fuji=후지",
    ]

    repo = SqliteDomainMemoryRepository(tmp_path / "dm_isolation.db")
    svc = DomainMemoryService(repo)
    # 동일 제목 반복 기록 시 중복 행 대신 단일 키로 업서트되어야 함
    r1 = svc.record_session_knowledge(
        title="What lenses to buy for landscape photography?",
        sample_lines=["Nikon lens camera tripod"],
        glossary_entries=["Fuji=후지"],
    )
    r2 = svc.record_session_knowledge(
        title="What lenses to buy for landscape photography?",
        sample_lines=["completely different chunk words aperture bokeh"],
        glossary_entries=["Fuji=후지", "Kase Filters=카세 필터(브랜드명)"],
    )
    assert r1 is not None and r2 is not None
    assert r1.signature_key == r2.signature_key
    assert "Kase Filters=카세 필터" in r2.glossary_entries

    # 광역 도메인(software_ai)만 같고 어휘가 다른 LLM 벤치마크 영상의 word_senses는 슬라이드 툴 영상으로 전이되지 않음
    svc.record_session_knowledge(
        title="Benchmarking Open-Weight LLM Models",
        sample_lines=["open-weight model benchmaxing context window opus bedrock"],
        word_senses=["benchmaxing=벤치마크 경쟁"],
        glossary_entries=["Bedrock=베드락"],
    )
    unrelated = svc.lookup_similar(
        title="Gamma 5 Makes AI Slides That Don't Look Like AI",
        sample_lines=["slide deck outline typography presentation design system"],
    )
    assert unrelated is None or not any("benchmaxing" in s for s in unrelated.word_senses)
