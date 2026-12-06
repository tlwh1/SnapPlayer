"""유사 영상 스마트 도메인 메모리·ASR 미누락 복구·구두점 없는 run-on 이월·도메인 오염 차단 단위 테스트."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.segment_coalescer import coalesce_asr_segments
from core.infra.repository.domain_memory_repo import SqliteDomainMemoryRepository
from core.infra.translation.domain_context import classify_media_domain
from core.infra.translation.glossary_extractor import sanitize_extracted_glossary_entries
from core.infra.translation.terminology_ko import (
    correct_korean_translation_calques,
    repair_contextual_asr_terms,
)
from core.service.domain_memory_service import DomainMemoryService
from core.service.live.chunk_word_boundary import ChunkWordBoundaryCoordinator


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
