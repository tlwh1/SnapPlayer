"""영상 메타데이터 자동 문맥·핫워드 추출(1단계) 및 미완결 절 합본 번역·투영(2단계) 검증 테스트."""

from __future__ import annotations

from pathlib import Path

from core.domain.models import AsrSegment, PipelineOptions
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter
from core.infra.media.metadata_context import build_media_context_and_hotwords
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.clause_projection import (
    build_clause_merge_plan,
    project_merged_korean_pair,
)
from core.infra.translation.register_consistency import SpeakerRegisterTracker
from core.service.translation_helper import translate_chunk_with_cache


def test_build_media_context_and_hotwords_extracts_clean_domain_terms_and_drops_promo_noise() -> None:
    ctx, hotwords = build_media_context_and_hotwords(
        title="New Course! Complete Workflow: Iceland Highlands",
        description=(
            "Complete Workflow: Iceland Highlands takes you through my complete image processing workflow "
            "using Lightroom and Photoshop and also using the TK9 Photoshop plugin.\n"
            "Get the new course here: https://www.outdoorexposurephoto.com/video-tutorials/\n"
            "Use code iceland25 to get 25% off or subscribe on Patreon @photographer!"
        ),
        tags=["photography", "TKActions", "Photoshop", "luminosity masks", "workflow"],
        chapters=[
            {"start_sec": 0.0, "title": "Intro"},
            {"start_sec": 42.0, "title": "RapidMask Blending"},
        ],
    )
    assert "Lightroom" in ctx
    assert "Photoshop" in ctx
    assert "TK9" in ctx
    assert "https://" not in ctx
    assert "Patreon" not in ctx
    assert "RapidMask Blending" in ctx

    # hotwords 는 구두점/URL/불용어 없이 순수 도메인 키워드만 포함해야 함
    assert "TKActions" in hotwords
    assert "Photoshop" in hotwords
    assert "luminosity masks" in hotwords
    assert "https" not in hotwords
    assert "\"" not in hotwords and "'" not in hotwords

    opts = PipelineOptions(
        video_path=Path("dummy.mp4"),
        glossary="Tony Kuyper=토니 카이퍼\nTK9=TK9",
        asr_hotwords=hotwords,
    )
    built_hw = FasterWhisperAsrAdapter._build_asr_hotwords(opts)
    assert built_hw is not None
    assert "Tony Kuyper" in built_hw
    assert "TK9" in built_hw
    assert "TKActions" in built_hw


def test_clause_merge_plan_and_korean_syntactic_split_projection() -> None:
    segs = [
        AsrSegment(1, 0.0, 3.2, "And in this quick tip, I'm going to show you how the RapidMask 2 module makes it", language="en"),
        AsrSegment(2, 3.3, 6.1, "really easy to do a lot of basic exposure blends.", language="en"),
        AsrSegment(3, 7.2, 9.0, "This already ends here.", language="en"),
        AsrSegment(4, 9.2, 11.4, "Next sentence starts clean.", language="en"),
    ]
    hints = [{"sec": 3.2}, {"sec": 2.8}, {"sec": 1.8}, {"sec": 2.2}]

    plan = build_clause_merge_plan(
        segs,
        [0, 1, 2, 3],
        hints,
        source_lang="en",
        target_lang="ko",
    )
    assert len(plan) == 3
    assert plan[0].indices == (0, 1)
    assert "makes it really easy to do" in plan[0].source_text
    assert plan[1].indices == (2,)
    assert plan[2].indices == (3,)

    # 쉼표·연결어미 통사 경계 분할 검증
    part_a, part_b = project_merged_korean_pair(
        "그리고 이 퀵 팁에서는, 래피드 마스크 2 모듈이 기본 노출 블렌딩을 얼마나 쉽게 해주는지 보여줄게.",
        ratio_a=plan[0].split_ratio,
    )
    assert part_a
    assert part_b
    assert part_a + " " + part_b == (
        "그리고 이 퀵 팁에서는, 래피드 마스크 2 모듈이 기본 노출 블렌딩을 얼마나 쉽게 해주는지 보여줄게."
    )
    assert not part_a.endswith("을")  # 수식어/조사 한가운데 어색한 절단 회피


def test_translate_chunk_with_cache_merges_clauses_reflects_and_applies_media_context(tmp_path: Path) -> None:
    cache = SqliteTranslationCache(tmp_path / "clause_cache.db")
    segs = [
        AsrSegment(1, 0.0, 3.5, "Using a range of techniques, I guide you through my entire", language="en"),
        AsrSegment(2, 3.6, 6.8, "image developing process from start to finish.", language="en"),
    ]
    seen_calls: list[list[str]] = []

    class ClauseMockTranslator:
        def translate_batch(self, texts, **kwargs):
            seen_calls.append(list(texts))
            # 합본된 완전 문장을 받아 자연스러운 한국어로 반환
            return [
                "다양한 기법을 활용해서, 제 전체 이미지 개발 과정을 처음부터 끝까지 안내해 드릴게."
            ]

        def refine_batch(self, sources, drafts, **kwargs):
            assert len(sources) == 1
            return drafts

    ctx, _ = build_media_context_and_hotwords(
        title="New Course! Complete Workflow: Iceland Highlands",
        description="Complete image processing workflow using Lightroom and Photoshop with TK9.",
    )
    partials: list = []
    out = translate_chunk_with_cache(
        segs,
        ClauseMockTranslator(),
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="test-model",
        use_cache=True,
        context_before=[],
        reflection_pass=True,
        on_partial_translated=lambda batch: partials.extend(batch),
        register_tracker=SpeakerRegisterTracker(),
        video_title=ctx,
        merge_clause_pairs=True,
    )
    # 2개 미완결 큐가 1개 합본 문장으로 번역된 뒤 2개 시간 슬롯으로 재투영됨
    assert len(seen_calls) == 1
    assert len(seen_calls[0]) == 1
    assert len(out) == 2
    assert out[0].start_sec == 0.0 and out[1].start_sec == 3.6
    combined_ko = f"{out[0].translated_text} {out[1].translated_text}"
    assert "내 전체" in combined_ko
    assert "이미지 보정 과정" in combined_ko
    assert "안내해 줄게" in combined_ko
    assert len(partials) == 2


def test_clean_comma_clause_pairs_stay_independent_and_comma_connective_split() -> None:
    segs = [
        AsrSegment(1, 0.0, 2.0, "But it also works the other way,", language="en"),
        AsrSegment(2, 2.1, 5.2, "using a tighter composition when you need more breathing space.", language="en"),
    ]
    hints = [{"sec": 2.0}, {"sec": 3.1}]
    plan = build_clause_merge_plan(
        segs,
        [0, 1],
        hints,
        source_lang="en",
        target_lang="ko",
    )
    assert len(plan) == 2
    assert plan[0].indices == (0,)
    assert plan[1].indices == (1,)

    # 만약 합본 투영이 돌더라도 쉼표 직후 연결어미 1어절('사용하면')을 앞줄 끝에 끌고 가지 않아야 함
    part_a, part_b = project_merged_korean_pair(
        "근데 반대 방향으로도 되거든, 사용하면 숨 쉴 공간이 더 필요할 땐 더 타이트하게 구성하면 돼.",
        ratio_a=0.38,
    )
    assert part_a == "근데 반대 방향으로도 되거든,"
    assert part_b.startswith("사용하면")


def test_can_merge_clause_pair_blocks_sov_inverting_subordinate_and_list_pairs() -> None:
    from core.infra.translation.clause_projection import can_merge_clause_pair

    # 1) 뒷 큐가 부사절('when ...')로 시작하면 합본 시 한국어 어순 도치로 시간축이 뒤집히므로 분리 유지
    assert can_merge_clause_pair(
        AsrSegment(1, 1026.40, 1029.15, "So I want to know which of these models have some taste", language="en"),
        AsrSegment(2, 1029.20, 1033.88, "when nobody's telling it what to do or specifically steering the design.", language="en"),
    ) is False

    # 2) 긴 앞 큐가 열거 전치사('... neurotransmitters like')로 끝나고 뒷 큐가 열거구이면 분리 유지
    assert can_merge_clause_pair(
        AsrSegment(7, 17.18, 21.34, "There, it blocks transporter proteins that normally clean up neurotransmitters like", language="en"),
        AsrSegment(8, 21.34, 24.14, "dopamine, serotonin, and norepinephrine.", language="en"),
    ) is False

    # 3) 비종결 대명사/전치사 끝이 아닌 긴 앞 큐 + 긴 뒷 큐('... specialized' + 'clone in a few hours that costs $5') 분리 유지
    assert can_merge_clause_pair(
        AsrSegment(93, 232.09, 233.94, "when Claude could build you a highly specialized", language="en"),
        AsrSegment(94, 233.99, 236.08, "clone in a few hours that costs $5", language="en"),
    ) is False
