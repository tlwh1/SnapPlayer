"""체계적 요약 타임라인 저장소·서비스·API 엔드포인트 테스트."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from config import AppSettings
from core.domain.interfaces import TranslatorInterface
from core.domain.models import PipelineOptions, SubtitleSegment
from core.infra.repository.summary_repo import SqliteSummaryRepository
from core.service.summary_service import (
    VideoSummaryService,
    format_summary_markdown,
    parse_timestamp_to_sec,
)


class _StubTranslator(TranslatorInterface):
    translator_id = "stub_llm"

    def __init__(self, responses: list[str] | None = None, *, error: Exception | None = None) -> None:
        self.responses = list(responses or [])
        self.error = error
        self.calls: list[tuple[str, str, int]] = []

    def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, glossary=None):
        return list(texts)

    def complete_chat(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 384) -> str:
        self.calls.append((system_prompt, user_prompt, max_tokens))
        if self.error is not None:
            raise self.error
        if self.responses:
            return self.responses.pop(0)
        return ""


class _StubRegistry:
    def __init__(self, translator: TranslatorInterface) -> None:
        self._translator = translator

    def get_translator(self, options: PipelineOptions) -> TranslatorInterface:
        return self._translator


def _sample_segments(count: int = 6) -> list[SubtitleSegment]:
    texts = [
        ("Welcome to landscape photo editing.", "풍경 사진 보정 7가지 실수 강의를 시작합니다."),
        ("First mistake is heavy vignetting.", "첫 번째 실수는 **인위적인 비네팅**을 과하게 넣는 것입니다."),
        ("Use radial gradient mask instead.", "대신 방사형 마스크로 자연스럽게 명암을 조절하세요."),
        ("Next is superglow effect.", "다음은 광원과 무관한 과도한 글로우(Superglow) 문제입니다."),
        ("Try HDR bracketing for sunsets.", "노출 차이가 큰 일몰은 **HDR 브라케팅 병합**이 좋습니다."),
        ("Take a short break to check colors.", "보정 후 잠시 휴식을 취하며 객관적으로 색감을 점검하세요."),
    ]
    segs: list[SubtitleSegment] = []
    for i in range(count):
        src, tr = texts[i % len(texts)]
        start = i * 45.0
        segs.append(
            SubtitleSegment(
                index=i + 1,
                start_sec=start,
                end_sec=start + 20.0,
                source_text=src,
                translated_text=tr,
                source_lang="en",
                target_lang="ko",
            )
        )
    return segs


def test_parse_timestamp_to_sec_variants() -> None:
    assert parse_timestamp_to_sec("1:08") == 68.0
    assert parse_timestamp_to_sec("01:02:03") == 3723.0
    assert parse_timestamp_to_sec(125.5) == 125.5
    assert parse_timestamp_to_sec("invalid") is None


def test_sqlite_summary_repo_roundtrip_and_clear(tmp_path: Path) -> None:
    repo = SqliteSummaryRepository(tmp_path / "summary.db")
    stub = _StubTranslator(
        [
            json.dumps(
                {
                    "title": "풍경 사진 보정 7가지 실수",
                    "category": "튜토리얼",
                    "overview": "초보자가 흔히 범하는 **사진 보정 실수**와 해결법을 정리합니다.",
                    "keywords": ["비네팅", "방사형 마스크", "HDR"],
                    "timeline": [
                        {
                            "start_time": "0:46",
                            "title": "눈에 띄는 비네팅",
                            "summary": "**방사형 마스크**로 자연스러운 명암을 만듭니다.",
                            "key_points": ["원형 비네팅 도구 지양"],
                        },
                        {
                            "start_time": "3:00",
                            "title": "일몰 HDR 병합",
                            "summary": "**브라케팅 촬영**으로 암부·명부 디테일을 확보합니다.",
                            "key_points": ["노출 3단계 촬영"],
                        },
                    ],
                    "takeaways": ["작업 후 휴식으로 객관적 색감 점검"],
                },
                ensure_ascii=False,
            )
        ]
    )
    svc = VideoSummaryService(
        settings=AppSettings(),
        translator_registry=_StubRegistry(stub),  # type: ignore[arg-type]
        summary_repo=repo,
    )
    segs = _sample_segments()

    res1 = svc.generate_summary(
        segments=segs,
        media_identity="sample_photo.mp4",
        media_title="Landscape Editing",
        duration_sec=280.0,
    )
    assert res1["ok"] is True
    assert res1["cached"] is False
    assert len(stub.calls) == 1
    summary = res1["summary"]
    assert summary["generator_mode"] == "ai"
    assert summary["category"] == "튜토리얼"
    assert len(summary["timeline"]) == 2
    # 0:46 (46s) -> 최근접 세그먼트 45.0s로 스냅
    assert summary["timeline"][0]["start_sec"] == 45.0
    assert summary["timeline"][0]["end_sec"] == 180.0

    # 캐시 히트 시 LLM 재호출 없음
    res2 = svc.generate_summary(
        segments=segs,
        media_identity="sample_photo.mp4",
        media_title="Landscape Editing",
        duration_sec=280.0,
    )
    assert res2["cached"] is True
    assert len(stub.calls) == 1

    # 마크다운 직렬화 검증
    from core.domain.models import VideoSummaryResult

    md = format_summary_markdown(VideoSummaryResult.from_dict(summary))
    assert "# 풍경 사진 보정 7가지 실수" in md
    assert "0:45" in md
    assert "방사형 마스크" in md

    stats = repo.get_stats()
    assert stats["count"] == 1
    assert repo.clear_all() == 1
    assert repo.get_stats()["count"] == 0


def test_long_transcript_uses_hierarchical_map_reduce(tmp_path: Path) -> None:
    repo = SqliteSummaryRepository(tmp_path / "summary_long.db")
    long_segs: list[SubtitleSegment] = []
    for i in range(60):
        long_segs.append(
            SubtitleSegment(
                index=i + 1,
                start_sec=i * 20.0,
                end_sec=i * 20.0 + 15.0,
                source_text=f"Source line {i}",
                translated_text=f"세그먼트 {i + 1}번에서는 풍경 사진의 색감과 노출 밸런스를 세밀하게 다루는 방법을 설명합니다.",
                source_lang="en",
                target_lang="ko",
            )
        )

    map_json = json.dumps(
        {
            "chunk_gist": "풍경 사진 노출 및 색감 보정 단계를 설명합니다.",
            "topics": [
                {"start_time": "0:00", "title": "도입 및 노출 설정", "detail": "기본 노출 균형을 맞춥니다.", "facts": []},
                {"start_time": "10:00", "title": "후반 색감 보정", "detail": "HSL 균형을 조정합니다.", "facts": []},
            ],
        },
        ensure_ascii=False,
    )
    reduce_json = json.dumps(
        {
            "title": "장편 풍경 보정 마스터 클래스",
            "category": "강의",
            "overview": "전체 보정 파이프라인을 단계별로 다룹니다.",
            "keywords": ["노출", "색감"],
            "takeaways": ["일관된 톤 유지"],
            "timeline": [
                {"start_time": "0:00", "title": "도입 및 노출 설정", "summary": "기본 노출 정리", "key_points": []},
                {"start_time": "10:00", "title": "후반 색감 보정", "summary": "HSL 균형 조정", "key_points": []},
            ],
        },
        ensure_ascii=False,
    )

    class _HierarchicalMapReduceStub(_StubTranslator):
        def complete_chat(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 384) -> str:
            self.calls.append((system_prompt, user_prompt, max_tokens))
            if "chunk_gist" in system_prompt:
                return map_json
            return reduce_json

    stub = _HierarchicalMapReduceStub()
    svc = VideoSummaryService(
        settings=AppSettings(),
        translator_registry=_StubRegistry(stub),  # type: ignore[arg-type]
        summary_repo=repo,
    )
    res = svc.generate_summary(
        segments=long_segs,
        media_identity="long_video.mp4",
        media_title="Masterclass",
        duration_sec=1200.0,
    )
    assert len(stub.calls) >= 2  # 장편 대본은 Map(전 구간 청크 분석) -> Reduce(전역 종합) 순으로 실행
    assert any("chunk_gist" in call[0] for call in stub.calls[:-1])
    assert "chunk_gist" not in stub.calls[-1][0]
    assert res["summary"]["generator_mode"] == "ai"
    assert len(res["summary"]["timeline"]) == 2


def test_passthrough_and_llm_error_fallback_to_extractive_chapters(tmp_path: Path) -> None:
    repo = SqliteSummaryRepository(tmp_path / "summary_fb.db")
    failing_stub = _StubTranslator(error=RuntimeError("LLM offline"))
    svc = VideoSummaryService(
        settings=AppSettings(),
        translator_registry=_StubRegistry(failing_stub),  # type: ignore[arg-type]
        summary_repo=repo,
    )
    segs = _sample_segments()
    res = svc.generate_summary(
        segments=segs,
        media_identity="fallback.mp4",
        media_title="Photo Guide",
        duration_sec=280.0,
        translator_backend="passthrough",
        chapters=[
            {"start_sec": 0.0, "title": "비네팅 피하기"},
            {"start_sec": 135.0, "title": "글로우와 일몰 보정"},
        ],
    )
    summary = res["summary"]
    assert summary["generator_mode"] == "extractive"
    assert [t["title"] for t in summary["timeline"]] == ["비네팅 피하기", "글로우와 일몰 보정"]

    # LLM 실패 시에도 안전 폴백
    res_err = svc.generate_summary(
        segments=segs,
        media_identity="fallback_err.mp4",
        media_title="Photo Guide",
        duration_sec=280.0,
        translator_backend="llm_local",
    )
    assert res_err["summary"]["generator_mode"] == "extractive"
    assert "LLM offline" in res_err["fallback_reason"]


def test_summary_api_endpoints_and_ui_elements(tmp_path: Path, monkeypatch) -> None:
    import server

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert 'id="liveTabSummaryBtn"' in index_resp.text
    assert 'id="liveSummaryWrap"' in index_resp.text
    assert 'id="tabBatchBtn"' not in index_resp.text

    # 범용 /api/summary/generate 엔드포인트 검증 (passthrough + 구조화 폴백)
    gen_resp = client.post(
        "/api/summary/generate",
        json={
            "media_title": "테스트 영상",
            "media_identity": str(tmp_path / "demo.mp4"),
            "duration_sec": 120.0,
            "translator_backend": "passthrough",
            "segments": [
                {
                    "index": 1,
                    "start_sec": 0.0,
                    "end_sec": 10.0,
                    "source_text": "hello",
                    "translated_text": "안녕하세요 첫 번째 주제입니다.",
                },
                {
                    "index": 2,
                    "start_sec": 55.0,
                    "end_sec": 70.0,
                    "source_text": "second",
                    "translated_text": "두 번째 핵심 내용과 결론입니다.",
                },
            ],
        },
    )
    assert gen_resp.status_code == 200
    body = gen_resp.json()
    assert body["ok"] is True
    assert len(body["summary"]["timeline"]) >= 1
    assert "타임라인 요약" in body["markdown"]

    # 존재하지 않는 세션/작업 404 처리
    assert client.post("/api/player/sessions/nonexistent/summary", json={}).status_code == 404
    assert client.post("/api/jobs/nonexistent/summary", json={}).status_code == 404

    from core.domain.models import LiveSessionStatus

    # 모의 Live Session 엔드포인트 검증
    fake_session = SimpleNamespace(
        options=PipelineOptions(video_path=tmp_path / "live.mp4", translator_backend="passthrough"),
        duration_sec=90.0,
        detected_language="en",
        status=LiveSessionStatus.COMPLETED,
        get_segments_sorted=lambda: _sample_segments(3),
    )
    monkeypatch.setattr(server.player_manager, "get_session", lambda sid: fake_session if sid == "s-1" else None)
    sess_resp = client.post("/api/player/sessions/s-1/summary", json={})
    assert sess_resp.status_code == 200
    assert sess_resp.json()["summary"]["segment_count"] == 3


def test_fast_cc_summary_when_session_incomplete_and_option_off(tmp_path: Path, monkeypatch) -> None:
    import server
    from core.domain.models import AsrSegment, LiveSessionStatus
    from core.infra.subtitle.extractor import ExtractedSubtitles, inspect_youtube_subtitle_tracks

    info_json = tmp_path / "sample.info.json"
    info_json.write_text(
        json.dumps(
            {
                "language": "en",
                "subtitles": {
                    "en": [{"ext": "vtt", "url": "https://example.com/en.vtt"}],
                    "en-ko": [{"ext": "vtt", "url": "https://example.com/en-ko.vtt"}],
                },
                "automatic_captions": {
                    "en-orig": [{"ext": "json3", "url": "https://example.com/en.json3"}],
                },
            }
        ),
        encoding="utf-8",
    )
    meta = inspect_youtube_subtitle_tracks(info_json)
    assert meta["has_official"] is True
    assert meta["has_auto"] is True
    assert meta["summary_ready"] is True
    assert "en" in meta["official_langs"]

    # prefer_existing_subtitles=False이고 ASR 세그먼트가 0개(진행 초반)여도 유튜브 자동/공식 CC로 즉시 전체 요약
    incomplete_session = SimpleNamespace(
        options=PipelineOptions(
            video_path=tmp_path / "yt_live.mp4",
            translator_backend="passthrough",
            prefer_existing_subtitles=False,
            source_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        ),
        duration_sec=180.0,
        detected_language="en",
        status=LiveSessionStatus.STREAMING,
        get_segments_sorted=lambda: [],
    )
    monkeypatch.setattr(
        server.player_manager,
        "get_session",
        lambda sid: incomplete_session if sid == "s-cc" else None,
    )
    monkeypatch.setattr(
        server.youtube_resolver,
        "extract_existing_subtitles",
        lambda url, **kw: ExtractedSubtitles(
            segments=[
                AsrSegment(index=1, start_sec=5.0, end_sec=15.0, text="First section about radial masks.", language="en"),
                AsrSegment(index=2, start_sec=75.0, end_sec=90.0, text="Second section about HDR sunset.", language="en"),
            ],
            language="en",
            source_label="유튜브 자동 CC (en/json3)",
            is_auto=True,
        ),
    )

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post("/api/player/sessions/s-cc/summary", json={})
    assert resp.status_code == 200
    summary = resp.json()["summary"]
    assert summary["summary_source"] == "youtube_auto_cc"
    assert "유튜브 자동 CC" in summary["summary_source_label"]
    assert len(summary["timeline"]) >= 1


def test_map_reduce_stays_within_1536_token_slot_budget_and_translates_fallback(tmp_path: Path) -> None:
    from core.service.summary_service import _estimate_tokens

    class _CtxEnforcingTranslator(_StubTranslator):
        def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, glossary=None):
            return [f"[KO:{target_lang}] {t}" for t in texts]

        def complete_chat(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 384) -> str:
            est_prompt = _estimate_tokens(system_prompt) + _estimate_tokens(user_prompt) + 32
            assert est_prompt + max_tokens <= 1536, f"Token budget exceeded: {est_prompt} + {max_tokens} > 1536"
            self.calls.append((system_prompt, user_prompt, max_tokens))
            if "chunk_gist" in system_prompt:
                return json.dumps(
                    {
                        "chunk_gist": "35mm 필름 사진 비용과 노출 관리를 다룹니다.",
                        "topics": [
                            {
                                "start_time": "0:00",
                                "title": "필름 사진 비용",
                                "detail": "35mm 필름 촬영 비용 증가와 노출 관리의 중요성을 설명합니다.",
                                "facts": ["35mm 필름"],
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
            if self.responses:
                return self.responses.pop(0)
            return ""

    # 300개 장문 한국어/영어 혼합 세그먼트 -> 1536 토큰 슬롯 초과 없이 Map-Reduce 성공 검증
    segs: list[SubtitleSegment] = []
    for i in range(300):
        segs.append(
            SubtitleSegment(
                index=i + 1,
                start_sec=i * 2.8,
                end_sec=i * 2.8 + 2.5,
                source_text=f"Segment {i + 1}: shooting 35mm film photography costs a lot today and requires careful exposure.",
                translated_text="",
                source_lang="en",
                target_lang="ko",
            )
        )

    map_korean = "[0:00] 필름 사진 비용: 35mm 필름 촬영 비용 증가와 노출 관리의 중요성을 설명합니다."
    reduce_json = json.dumps(
        {
            "title": "필름 사진의 현실과 비용",
            "category": "리뷰",
            "overview": "필름 사진 촬영에 드는 **실제 비용**과 작업 과정을 분석합니다.",
            "keywords": ["필름 사진", "35mm", "노출"],
            "timeline": [
                {"start_time": "0:00", "title": "스폰서 및 도입", "summary": "영상 주제를 소개합니다.", "key_points": ["도입 요약"]},
                {"start_time": "4:40", "title": "필름 비용 분석", "summary": "롤당 비용을 계산합니다.", "key_points": ["현상 비용"]},
            ],
            "takeaways": ["예산 계획이 중요합니다."],
        },
        ensure_ascii=False,
    )
    stub = _CtxEnforcingTranslator([reduce_json])
    svc = VideoSummaryService(
        settings=AppSettings(),
        translator_registry=_StubRegistry(stub),  # type: ignore[arg-type]
        summary_repo=SqliteSummaryRepository(tmp_path / "budget.db"),
    )
    res = svc.generate_summary(
        segments=segs,
        media_identity="film_budget.mp4",
        media_title="Film Photography is Brutal.",
        duration_sec=850.0,
        target_lang="ko",
    )
    assert res["summary"]["generator_mode"] == "ai"
    assert res["summary"]["title"] == "필름 사진의 현실과 비용"
    assert len(stub.calls) >= 2  # Map 청크 분석 + Reduce 종합 모두 1536 슬롯 내에서 완료

    # 스트리밍 중 번역 특화(E2B) 모델 사용 시 12B 모델 스왑(핑퐁 병목) 없이 즉시 translate_batch 폴백 검증
    e2b_stub = _CtxEnforcingTranslator()
    svc_noswap = VideoSummaryService(
        settings=AppSettings(),
        translator_registry=_StubRegistry(e2b_stub),  # type: ignore[arg-type]
        summary_repo=SqliteSummaryRepository(tmp_path / "noswap.db"),
        has_local_model_fn=lambda mid: True,
    )
    noswap_res = svc_noswap.generate_summary(
        segments=segs[:20],
        media_identity="live_e2b.mp4",
        media_title="Live Video",
        duration_sec=100.0,
        translator_backend="llm_local",
        translator_model="17slever17/translate-gemma-4-sub-e2b-GGUF",
        target_lang="ko",
        allow_model_swap=False,
    )
    assert len(e2b_stub.calls) == 0  # complete_chat(모델 교체) 호출 없음
    assert noswap_res["summary"]["generator_mode"] == "extractive"
    assert noswap_res["summary"]["timeline"][0]["title"].startswith("[KO:ko]")

    # 잘린 JSON 복구 검증
    from core.service.summary_service import _parse_json_object

    truncated = (
        '{"title":"Nikon Z9 II 루머","category":"리뷰","overview":"주요 **업그레이드** 정리",'
        '"keywords":["니콘","Z9 II"],"timeline":[{"start_time":"0:01","title":"자동 초점 개선",'
        '"summary":"차세대 AF 탑재","key_points":["피사체 인식"]},{"start_time":"1:30","title":"절단된 항목"'
    )
    recovered = _parse_json_object(truncated)
    assert recovered is not None
    assert recovered["title"] == "Nikon Z9 II 루머"
    assert len(recovered["timeline"]) == 1

    # AI JSON 실패 시에도 폴백 요약이 목표 언어(target_lang)로 번역되는지 검증
    broken_stub = _CtxEnforcingTranslator(error=RuntimeError("model busy"))
    svc_fb = VideoSummaryService(
        settings=AppSettings(),
        translator_registry=_StubRegistry(broken_stub),  # type: ignore[arg-type]
        summary_repo=SqliteSummaryRepository(tmp_path / "budget_fb.db"),
    )
    fb_res = svc_fb.generate_summary(
        segments=segs[:20],
        media_identity="film_fb.mp4",
        media_title="Film Photography",
        duration_sec=100.0,
        target_lang="ja",
    )
    fb_summary = fb_res["summary"]
    assert fb_summary["generator_mode"] == "extractive"
    assert fb_summary["target_lang"] == "ja"
    assert fb_summary["timeline"][0]["title"].startswith("[KO:ja]")
    assert "区間構成要約" in fb_summary["category"]

    # 중복 문장 제거 검증: 동일/유사 문장이 여러 번 들어 있어도 불릿·본문에 중복 노출되지 않아야 함
    dup_segs = [
        SubtitleSegment(index=1, start_sec=0.0, end_sec=5.0, source_text="A new autofocus system is coming soon.", translated_text="새로운 자동 초점 시스템이 곧 탑재됩니다."),
        SubtitleSegment(index=2, start_sec=6.0, end_sec=11.0, source_text="A new autofocus system is coming soon!", translated_text="새로운 자동 초점 시스템이 곧 탑재됩니다!"),
        SubtitleSegment(index=3, start_sec=12.0, end_sec=18.0, source_text="It supports 120 frames per second burst shooting.", translated_text="초당 120프레임 고속 연사를 지원합니다."),
        SubtitleSegment(index=4, start_sec=19.0, end_sec=25.0, source_text="Dual card slots use CFexpress Type B.", translated_text="듀얼 슬롯은 CFexpress Type B를 사용합니다."),
    ]
    dedup_res = svc_fb.generate_summary(
        segments=dup_segs,
        media_identity="dedup.mp4",
        media_title="Dedup Test",
        duration_sec=30.0,
        target_lang="ko",
    )
    first_item = dedup_res["summary"]["timeline"][0]
    assert first_item["summary"].count("새로운 자동 초점 시스템") <= 1


def test_summary_language_mode_fixed_default_ko_and_output_follow(tmp_path: Path, monkeypatch) -> None:
    import server
    from core.domain.models import LiveSessionStatus
    from core.service.summary_service import _pick_segment_display_text

    # 1) 한국어→영어 출력 세그먼트라도 요약 목표가 한국어('ko')면 원문(한국어)을 직접 사용해야 함
    ko_en_seg = SubtitleSegment(
        index=1,
        start_sec=0.0,
        end_sec=4.0,
        source_text="안녕하세요, 오늘 카메라 리뷰를 시작합니다.",
        translated_text="Hello, let's start the camera review today.",
        source_lang="ko",
        target_lang="en",
    )
    assert _pick_segment_display_text(ko_en_seg, target_lang="ko") == "안녕하세요, 오늘 카메라 리뷰를 시작합니다."
    assert _pick_segment_display_text(ko_en_seg, target_lang="en") == "Hello, let's start the camera review today."

    # 2) 세션의 출력 언어가 영어(korean_target_lang='en')여도 기본 요약 언어는 한국어 고정('ko'),
    #    summary_lang_mode='output' 지정 시에만 출력 언어('en')를 따름
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert 'id="playerSummaryLangMode"' in index_resp.text
    assert 'id="playerSummaryFixedLang"' in index_resp.text

    fake_session = SimpleNamespace(
        options=PipelineOptions(
            video_path=tmp_path / "ko_vid.mp4",
            translator_backend="passthrough",
            source_lang="ko",
            target_lang="en",
            korean_target_lang="en",
        ),
        duration_sec=40.0,
        detected_language="ko",
        status=LiveSessionStatus.COMPLETED,
        get_segments_sorted=lambda: [ko_en_seg],
    )
    monkeypatch.setattr(server.player_manager, "get_session", lambda sid: fake_session if sid == "s-lang" else None)

    resp_default = client.post("/api/player/sessions/s-lang/summary", json={})
    assert resp_default.status_code == 200
    assert resp_default.json()["summary"]["target_lang"] == "ko"

    resp_output = client.post(
        "/api/player/sessions/s-lang/summary",
        json={"summary_lang_mode": "output"},
    )
    assert resp_output.status_code == 200
    assert resp_output.json()["summary"]["target_lang"] == "en"

    resp_fixed_ja = client.post(
        "/api/player/sessions/s-lang/summary",
        json={"summary_lang_mode": "fixed", "summary_fixed_lang": "ja"},
    )
    assert resp_fixed_ja.status_code == 200
    assert resp_fixed_ja.json()["summary"]["target_lang"] == "ja"


def test_shorts_adaptive_segmentation_and_redundant_point_pruning(tmp_path: Path) -> None:
    """26초 쇼츠 같은 초단편은 최대 3구간으로 압축되고 해시태그·동어반복 불릿이 정리되어야 합니다."""
    from core.service.summary_helpers import (
        clean_summary_media_title,
        compute_target_section_bounds,
        segment_transcript_by_topics,
    )

    clean_title, tags = clean_summary_media_title("이 비행기는 연료 없이도 비행한다 — 그 원리 #shorts #항공 #글라이더")
    assert clean_title == "이 비행기는 연료 없이도 비행한다 — 그 원리"
    assert tags == ["항공", "글라이더"]

    glider_lines = [
        ("This plane flies without fuel.", "이 비행기는 연료 없이도 비행합니다."),
        ("No runway is required to take off.", "활주로 없이도 이륙이 가능합니다."),
        ("This glider is called Archaeopteryx.", "이 글라이더는 아르케오프테릭스라고 부릅니다."),
        ("With a light airframe you run off a slope.", "가벼운 기체로 비탈길을 달려 발로 이륙합니다."),
        ("Pilots hang beneath the wing instead of sitting.", "일반 조종석에 앉지 않고 날개 아래에 매달립니다."),
        ("Gravity and ridge updrafts keep it aloft.", "중력과 상승 기류만으로 계속 비행합니다."),
        ("Zero fuel cost makes soaring effortless.", "연료 없이 장시간 활공할 수 있습니다."),
        ("Even tight landing spots work safely.", "좁은 초원에도 안전하게 착륙할 수 있습니다."),
        ("Let's see how the foldable rig packs away.", "접이식 동체가 어떻게 수납되는지 살펴봅시다."),
    ]
    segs = [
        SubtitleSegment(
            index=i + 1,
            start_sec=i * 2.8,
            end_sec=i * 2.8 + 2.5,
            source_text=src,
            translated_text=tr,
            source_lang="en",
            target_lang="ko",
        )
        for i, (src, tr) in enumerate(glider_lines)
    ]

    min_s, max_s = compute_target_section_bounds(26.0, len(segs))
    assert (min_s, max_s) == (1, 3)

    topics = segment_transcript_by_topics(segs, duration_sec=26.0, target_lang="ko")
    assert 1 <= len(topics) <= 3

    # AI가 과분할·중복 불릿·해시태그 제목을 반환해도 적응형 병합 + 동어반복 제거가 동작하는지 검증
    over_split_json = json.dumps(
        {
            "title": "이 비행기는 연료 없이도 비행한다 — 그 원리 #shorts #글라이더",
            "category": "튜토리얼",
            "overview": "**아르케오프테릭스 글라이더**의 무동력 발 이륙과 활공 원리를 다룹니다.",
            "keywords": ["글라이더", "상승 기류"],
            "timeline": [
                {"start_time": "0:00", "title": "연료 없이 이륙", "summary": "활주로와 연료 없이 이륙하는 특징입니다.", "key_points": ["활주로와 연료 없이 이륙", "54kg 초경량 탄소섬유 기체"]},
                {"start_time": "0:03", "title": "아르케오프테릭스 기체", "summary": "발로 달려 이륙하는 구조입니다.", "key_points": []},
                {"start_time": "0:06", "title": "조종석 하부 현수 구조", "summary": "날개 아래 매달려 조종합니다.", "key_points": []},
                {"start_time": "0:14", "title": "상승 기류 활공", "summary": "사면 상승풍으로 고도를 유지합니다.", "key_points": ["장시간 무동력 비행"]},
                {"start_time": "0:20", "title": "착륙 및 수납", "summary": "좁은 지형에 착륙하고 접어 보관합니다.", "key_points": []},
            ],
            "takeaways": ["초경량 구조와 상승 기류를 결합한 무동력 비행 원리"],
        },
        ensure_ascii=False,
    )
    stub = _StubTranslator([over_split_json])
    svc = VideoSummaryService(
        settings=AppSettings(),
        translator_registry=_StubRegistry(stub),  # type: ignore[arg-type]
        summary_repo=SqliteSummaryRepository(tmp_path / "shorts.db"),
    )
    res = svc.generate_summary(
        segments=segs,
        media_identity="glider_shorts.mp4",
        media_title="이 비행기는 연료 없이도 비행한다 — 그 원리 #shorts #항공 #글라이더",
        duration_sec=26.0,
    )
    sm = res["summary"]
    assert 1 <= len(sm["timeline"]) <= 3
    assert "#shorts" not in sm["title"].lower()
    assert "항공" in sm["keywords"]
    assert "활주로와 연료 없이 이륙" not in sm["timeline"][0]["key_points"]
    assert "54kg 초경량 탄소섬유 기체" in sm["timeline"][0]["key_points"]


def test_index_translate_9b_uses_coresident_sidecar_without_swap(tmp_path: Path, monkeypatch) -> None:
    """Index-Translate 9B 사용 시 사이드카 모델이 설치되어 있으면 allow_model_swap=False여도 9B를 내리지 않고 사이드카로 요약해야 합니다."""
    from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
    from core.infra.translation.prompt_utils import is_translation_specialized_model
    from core.infra.translation.registry import TranslatorRegistry
    from core.infra.translation.scheduling import ScheduledTranslator

    assert is_translation_specialized_model("IndexTeam/Index-Translate-9B-GGUF") is True
    assert is_translation_specialized_model("unsloth/Qwen3-4B-Instruct-2507-GGUF") is False

    settings = AppSettings(models_cache_dir=str(tmp_path))
    reg = TranslatorRegistry(settings)
    monkeypatch.setattr("core.runtime_env.get_gpu_status", lambda refresh=True: SimpleNamespace(cuda_available=True, free_vram_mb=8500))

    sidecar = reg.get_summary_sidecar("unsloth/Qwen3-4B-Instruct-2507-GGUF")
    assert isinstance(sidecar, ScheduledTranslator)
    assert isinstance(sidecar.delegate, LlamaCppTranslator)
    assert sidecar.delegate.max_prompt_token_budget == 4096
    assert sidecar.delegate._parallel_groups == 1

    schema_captured: list[dict | None] = []
    prompt_captured: list[str] = []

    class _FakeSidecarTranslator(TranslatorInterface):
        translator_id = "sidecar_4b"
        max_prompt_token_budget = 4096

        def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, glossary=None):
            return list(texts)

        def complete_chat(self, system_prompt, user_prompt, *, max_tokens=384, work_priority=20, response_format=None):
            schema_captured.append(response_format)
            prompt_captured.append(user_prompt)
            return json.dumps(
                {
                    "title": "아르케오프테릭스 무동력 글라이더",
                    "category": "정보",
                    "overview": "**초경량 글라이더**의 발 이륙과 상승 기류 활공 원리를 정리합니다.",
                    "keywords": ["글라이더", "상승 기류"],
                    "timeline": [
                        {"start_time": "0:00", "title": "기체 특징", "summary": "무동력 발 이륙 방식입니다.", "key_points": []},
                        {"start_time": "0:45", "title": "활공 원리", "summary": "사면 상승풍을 활용합니다.", "key_points": []},
                    ],
                    "takeaways": ["동력 장치 없이도 활공 가능"],
                },
                ensure_ascii=False,
            )

    class _Fake9BRegistry:
        def __init__(self) -> None:
            self.tr_9b = _StubTranslator(error=AssertionError("9B should not summarize when sidecar exists"))
            self.sidecar = _FakeSidecarTranslator()
            self.sidecar_requested: list[str] = []

        def get_translator(self, options: PipelineOptions) -> TranslatorInterface:
            return self.tr_9b

        def get_summary_sidecar(self, model_name: str | None = None) -> TranslatorInterface:
            self.sidecar_requested.append(str(model_name or ""))
            return self.sidecar

    fake_reg = _Fake9BRegistry()
    svc = VideoSummaryService(
        settings=settings,
        translator_registry=fake_reg,  # type: ignore[arg-type]
        summary_repo=SqliteSummaryRepository(tmp_path / "sidecar.db"),
        has_local_model_fn=lambda mid: mid == "unsloth/Qwen3-4B-Instruct-2507-GGUF",
    )
    res = svc.generate_summary(
        segments=_sample_segments(3),
        media_identity="sidecar_test.mp4",
        media_title="Glider Test",
        duration_sec=110.0,
        translator_backend="llm_local",
        translator_model="IndexTeam/Index-Translate-9B-GGUF",
        allow_model_swap=False,
    )
    assert res["summary"]["generator_mode"] == "ai"
    assert res["summary"]["model_name"] == "unsloth/Qwen3-4B-Instruct-2507-GGUF"
    assert fake_reg.sidecar_requested == ["unsloth/Qwen3-4B-Instruct-2507-GGUF"]
    assert schema_captured and schema_captured[0] is not None
    assert schema_captured[0]["type"] == "json_schema"
    # 4096 슬롯에서는 원문+번역 이중 컨텍스트가 포함됨
    assert "=>" in prompt_captured[0]


def test_ko_summary_prompt_and_heading_localization(tmp_path: Path) -> None:
    captured_sys: list[str] = []
    captured_user: list[str] = []
    batch_calls: list[list[str]] = []

    class _MixedHeadingLLM(TranslatorInterface):
        translator_id = "qwen3_4b_stub"
        max_prompt_token_budget = 4096

        def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, glossary=None):
            batch_calls.append(list(texts))
            mapping = {
                "Cinematic Prompt Techniques Using Foyege Malfo's Method": "포이제 말포 기법을 활용한 시네마틱 프롬프트 기술",
                "Visual Layering Structure": "시각적 레이어링 구조",
                "Loop Lighting Technique": "루프 라이팅 기법",
            }
            return [mapping.get(t, f"번역:{t}") for t in texts]

        def complete_chat(self, system_prompt, user_prompt, *, max_tokens=384, work_priority=20, response_format=None):
            captured_sys.append(system_prompt)
            captured_user.append(user_prompt)
            return json.dumps(
                {
                    "title": "Cinematic Prompt Techniques Using Foyege Malfo's Method",
                    "category": "튜토리얼",
                    "overview": "**레이어링**과 **루프 라이팅**으로 시네마틱 프롬프트를 구성합니다.",
                    "keywords": ["시네마틱 프롬프트", "레이어링", "루프 라이팅"],
                    "timeline": [
                        {
                            "start_time": "0:00",
                            "title": "Visual Layering Structure",
                            "summary": "전경·중경·배경을 분리해 깊이감을 만듭니다.",
                            "key_points": ["A1/A2/A3 코드로 카메라 위치 지정"],
                        },
                        {
                            "start_time": "2:15",
                            "title": "Loop Lighting Technique",
                            "summary": "30~45도 눈높이 조명으로 입체감을 형성합니다.",
                            "key_points": [],
                        },
                    ],
                    "takeaways": ["층위와 조명을 구조화하면 일관된 장면을 얻습니다."],
                },
                ensure_ascii=False,
            )

    svc = VideoSummaryService(
        settings=AppSettings(models_cache_dir=str(tmp_path)),
        translator_registry=_StubRegistry(_MixedHeadingLLM()),  # type: ignore[arg-type]
        summary_repo=SqliteSummaryRepository(tmp_path / "ko_heading.db"),
    )
    res = svc.generate_summary(
        segments=_sample_segments(6),
        media_identity="ko_heading_test.mp4",
        media_title="Cinematic Prompt Techniques",
        duration_sec=245.0,
        target_lang="ko",
        translator_backend="llm_local",
        translator_model="unsloth/Qwen3-4B-Instruct-2507-GGUF",
    )

    assert captured_sys and "짧은 한국어 명사구 소제목" in captured_sys[0]
    assert "short noun topic" not in captured_sys[0]
    assert captured_user and "제목:" in captured_user[0] and "Window " not in captured_user[0]

    assert len(batch_calls) == 1
    assert len(batch_calls[0]) == 3
    summary = res["summary"]
    assert summary["title"] == "포이제 말포 기법을 활용한 시네마틱 프롬프트 기술"
    assert [sec["title"] for sec in summary["timeline"]] == ["시각적 레이어링 구조", "루프 라이팅 기법"]


def test_extractive_summary_localizes_english_title_when_subtitles_are_korean(tmp_path: Path) -> None:
    from core.service.summary_helpers import _build_extractive_summary, compute_summary_key

    class _TitleOnlyTranslator(TranslatorInterface):
        translator_id = "title_tr"

        def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, glossary=None):
            return [f"[KO]{t}" for t in texts]

    segs = [
        SubtitleSegment(index=1, start_sec=0.0, end_sec=12.0, source_text="Intro", translated_text="레이어링의 기본 개념을 설명합니다."),
        SubtitleSegment(index=2, start_sec=12.0, end_sec=30.0, source_text="Loop", translated_text="루프 라이팅 각도와 효과를 다룹니다."),
    ]
    key = compute_summary_key(media_identity="ext.mp4", target_lang="ko", segments=segs)
    res = _build_extractive_summary(
        segs,
        summary_key=key,
        media_title="Lighting Tutorial",
        duration_sec=30.0,
        target_lang="ko",
        translator=_TitleOnlyTranslator(),
    )
    # 번역기 반환에 한글이 포함되지 않은 더미([KO]...)가 아니라 실제 한글 제목일 때 반영되므로 한글 반환을 검증
    class _KoTitleTranslator(TranslatorInterface):
        translator_id = "ko_title_tr"

        def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, glossary=None):
            return ["조명 튜토리얼" if t == "Lighting Tutorial" else t for t in texts]

    res2 = _build_extractive_summary(
        segs,
        summary_key=key,
        media_title="Lighting Tutorial",
        duration_sec=30.0,
        target_lang="ko",
        translator=_KoTitleTranslator(),
    )
    assert res.title == "Lighting Tutorial"
    assert res2.title == "조명 튜토리얼"


def test_chapter_repo_multilang_and_persistence_endpoints(tmp_path: Path, monkeypatch) -> None:
    import server
    from core.infra.repository.chapter_repo import (
        SqliteChapterRepository,
        canonical_chapter_media_key,
    )

    assert canonical_chapter_media_key("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s") == "yt:dQw4w9WgXcQ".lower()
    assert canonical_chapter_media_key("https://youtu.be/dQw4w9WgXcQ") == "yt:dqw4w9wgxcq"

    chap_repo = SqliteChapterRepository(tmp_path / "chapter_cache.db")
    sum_repo = SqliteSummaryRepository(tmp_path / "summary_cache.db")
    from core.infra.repository.sqlite_cache import SqliteTranslationCache

    tr_cache = SqliteTranslationCache(tmp_path / "trans_cache.db")
    monkeypatch.setattr(server, "chapter_repo", chap_repo)
    monkeypatch.setattr(server, "summary_repo", sum_repo)
    monkeypatch.setattr(server.player_manager, "_cache", tr_cache)
    monkeypatch.setattr(server.summary_service, "_chapter_repo", chap_repo)
    monkeypatch.setattr(server.summary_service, "_summary_repo", sum_repo)
    monkeypatch.setattr(server.storage_cache_service, "_chapter_repo", chap_repo)
    monkeypatch.setattr(server.storage_cache_service, "_summary_repo", sum_repo)

    translate_calls: list[list[str]] = []

    class _FakeChapterTranslator(TranslatorInterface):
        translator_id = "fake_ch_tr"
        max_prompt_token_budget = 4096

        def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, glossary=None):
            translate_calls.append(list(texts))
            if target_lang == "ja":
                return [f"JA:{t}" for t in texts]
            return [f"한글:{t}" for t in texts]

        def complete_chat(self, system_prompt, user_prompt, *, max_tokens=384, work_priority=20, response_format=None):
            lang_marker = "日本語" if "Japanese" in system_prompt else "한국어"
            return json.dumps(
                {
                    "title": f"{lang_marker} 챕터 요약",
                    "category": "정보",
                    "overview": f"{lang_marker} 전체 개요입니다.",
                    "keywords": ["챕터", "다국어"],
                    "timeline": [
                        {"start_time": "0:00", "title": f"{lang_marker} 도입", "summary": "도입 요약", "key_points": []},
                        {"start_time": "1:30", "title": f"{lang_marker} 본론", "summary": "본론 요약", "key_points": []},
                    ],
                    "takeaways": ["결론"],
                },
                ensure_ascii=False,
            )

    monkeypatch.setattr(
        server.player_manager._translator_registry,
        "get_translator",
        lambda opts: _FakeChapterTranslator(),
    )
    monkeypatch.setattr(
        server.summary_service,
        "_resolve_summary_translator",
        lambda **kwargs: (_FakeChapterTranslator(), "fake-llm", None),
    )

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    # 1) 첫 유튜브 공식 챕터 번역 -> 저장소에 영구 저장
    tr1 = client.post(
        "/api/youtube/chapters/translate",
        json={
            "titles": ["Intro Scene", "Core Lighting"],
            "chapter_starts": [0.0, 95.0],
            "media_identity": "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=15s",
            "target_lang": "ko",
            "translator_backend": "llm_local",
        },
    )
    assert tr1.status_code == 200
    body1 = tr1.json()
    assert body1["saved_hit"] is False
    assert body1["translated_titles"] == ["한글:Intro Scene", "한글:Core Lighting"]
    assert len(translate_calls) == 1

    # 2) 버퍼·번역 캐시 비우기를 실행한 뒤 단축 URL로 다시 불러와도 챕터 저장본 즉시 히트 (LLM 미호출!)
    server.storage_cache_service.clear("buffer", include_downloaded_media=False)
    tr2 = client.post(
        "/api/youtube/chapters/translate",
        json={
            "titles": ["Intro Scene", "Core Lighting"],
            "chapter_starts": [0.0, 95.0],
            "media_identity": "https://youtu.be/dQw4w9WgXcQ",
            "target_lang": "ko",
            "translator_backend": "llm_local",
        },
    )
    assert tr2.status_code == 200
    assert tr2.json()["saved_hit"] is True
    assert tr2.json()["translated_titles"] == ["한글:Intro Scene", "한글:Core Lighting"]
    assert len(translate_calls) == 1

    # 3) 개별 언어(일본어) AI 챕터 추가 생성 -> 한국어 공식 + 일본어 AI 함께 보관됨
    gen_ja = client.post(
        "/api/chapters/generate",
        json={
            "media_identity": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "media_title": "Test Video",
            "duration_sec": 180.0,
            "source_kind": "ai_summary",
            "target_lang": "ja",
            "segments": [
                {"index": 1, "start_sec": 0.0, "end_sec": 30.0, "source_text": "Hello", "translated_text": "안녕하세요"},
                {"index": 2, "start_sec": 90.0, "end_sec": 140.0, "source_text": "Lighting", "translated_text": "조명 설명"},
            ],
        },
    )
    assert gen_ja.status_code == 200
    ja_body = gen_ja.json()
    assert len(ja_body["variants"]) == 2
    assert {(v["source_kind"], v["lang"]) for v in ja_body["variants"]} == {
        ("official", "ko"),
        ("ai_summary", "ja"),
    }

    # 4) 개별 재시도(force_refresh=True) 시 번역 호출 수행
    tr_retry = client.post(
        "/api/youtube/chapters/translate",
        json={
            "titles": ["Intro Scene", "Core Lighting"],
            "chapter_starts": [0.0, 95.0],
            "media_identity": "https://youtu.be/dQw4w9WgXcQ",
            "target_lang": "ko",
            "force_refresh": True,
        },
    )
    assert tr_retry.status_code == 200
    assert tr_retry.json()["saved_hit"] is False
    assert len(translate_calls) == 2

    # 5) 개별 트랙(official + ko) 삭제 시 ai_summary + ja 트랙은 유지
    del_resp = client.delete(
        "/api/chapters",
        params={"media_identity": "https://youtu.be/dQw4w9WgXcQ", "source_kind": "official", "lang": "ko"},
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted_count"] == 1
    assert [(v["source_kind"], v["lang"]) for v in del_resp.json()["variants"]] == [("ai_summary", "ja")]

    # 6) state 전체 초기화 시 함께 정리
    stats_before = server.storage_cache_service.get_stats()
    assert stats_before["chapter_cache"]["count"] == 1
    clr_state = server.storage_cache_service.clear("state", include_downloaded_media=False)
    assert clr_state["cleared_chapters"] == 1
    assert server.storage_cache_service.get_stats()["chapter_cache"]["count"] == 0


def test_chapter_heading_normalization_and_llm_toc_endpoint(tmp_path: Path, monkeypatch) -> None:
    import server
    from core.infra.repository.chapter_repo import SqliteChapterRepository
    from core.infra.translation.chapter_heading import normalize_chapter_heading

    # 1) 서술·구어체 어미 -> 간결한 명사구/키워드 조합 말머리 정규화
    assert normalize_chapter_heading("잘못된 렌즈나 초점 거리를 사용하는 경우", "ko") == "잘못된 렌즈·초점 거리 사용"
    assert normalize_chapter_heading("하늘 때문에 주의를 빼앗기지 마세요", "ko") == "하늘 시선 분산 주의"
    assert normalize_chapter_heading("강력한 피사체가 없는 경우", "ko") == "강력한 피사체 부재"
    assert normalize_chapter_heading("깊이가 부족하네", "ko") == "깊이감 부족"
    assert normalize_chapter_heading("넣으면 안 될 요소까지 들어가 있잖아", "ko") == "불필요한 요소 포함"
    assert normalize_chapter_heading("1. 선명도가 떨어지네요.", "ko") == "선명도 저하"
    assert normalize_chapter_heading("한글:Intro Scene", "ko") == "한글:Intro Scene"

    chap_repo = SqliteChapterRepository(tmp_path / "chap_toc.db")
    from core.infra.repository.sqlite_cache import SqliteTranslationCache

    monkeypatch.setattr(server, "chapter_repo", chap_repo)
    monkeypatch.setattr(server.player_manager, "_cache", SqliteTranslationCache(tmp_path / "toc_trans_cache.db"))
    monkeypatch.setattr(server.summary_service, "_chapter_repo", chap_repo)
    monkeypatch.setattr(server.storage_cache_service, "_chapter_repo", chap_repo)

    batch_calls: list[list[str]] = []
    chat_calls: list[str] = []

    class _TocInstructLLM(TranslatorInterface):
        translator_id = "qwen3_toc_stub"
        max_prompt_token_budget = 4096

        def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, glossary=None):
            batch_calls.append(list(texts))
            return [f"폴백:{t}" for t in texts]

        def complete_chat(self, system_prompt, user_prompt, *, max_tokens=384, work_priority=20, response_format=None):
            chat_calls.append(system_prompt)
            return json.dumps(
                {
                    "headings": [
                        "서론",
                        "잘못된 렌즈·초점 거리 사용",
                        "하늘 때문에 주의를 빼앗기지 마세요",
                        "깊이가 부족하네",
                    ]
                },
                ensure_ascii=False,
            )

    monkeypatch.setattr(
        server.summary_service,
        "_resolve_summary_translator",
        lambda **kwargs: (_TocInstructLLM(), "Qwen3-4B-TOC", None),
    )

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/youtube/chapters/translate",
        json={
            "titles": [
                "Introduction",
                "Using the wrong lens or focal length",
                "Don't let the sky distract you",
                "Lacking depth",
            ],
            "chapter_starts": [0.0, 56.0, 161.0, 330.0],
            "media_identity": "https://www.youtube.com/watch?v=jCd5FbeBO18",
            "target_lang": "ko",
            "translator_backend": "llm_local",
            "force_refresh": True,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(chat_calls) == 1
    assert len(batch_calls) == 0
    assert data["translated_titles"] == [
        "서론",
        "잘못된 렌즈·초점 거리 사용",
        "하늘 시선 분산 주의",
        "깊이감 부족",
    ]
    assert str((data.get("track") or {}).get("origin_sig") or "").startswith("heading-v2:")


def test_media_title_translate_endpoint_and_cache(tmp_path: Path, monkeypatch) -> None:
    import server
    from core.infra.repository.sqlite_cache import SqliteTranslationCache

    monkeypatch.setattr(server.player_manager, "_cache", SqliteTranslationCache(tmp_path / "title_cache.db"))
    chat_calls: list[str] = []

    class _TitleLLM(TranslatorInterface):
        translator_id = "title_llm_stub"
        max_prompt_token_budget = 4096

        def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, glossary=None):
            return [f"폴백:{t}" for t in texts]

        def complete_chat(self, system_prompt, user_prompt, *, max_tokens=160, work_priority=20, response_format=None):
            chat_calls.append(user_prompt)
            return json.dumps({"title": "악천후 속 풍경 사진 촬영기"}, ensure_ascii=False)

    monkeypatch.setattr(
        server.summary_service,
        "_resolve_summary_translator",
        lambda **kwargs: (_TitleLLM(), "Qwen3-4B-Title", None),
    )

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    payload = {
        "title": "Photographing Landscapes in Challenging Weather",
        "source_lang": "en",
        "target_lang": "ko",
        "translator_backend": "llm_local",
    }
    r1 = client.post("/api/media/title/translate", json=payload)
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["translated_title"] == "악천후 속 풍경 사진 촬영기"
    assert b1["translated"] is True
    assert b1["cache_hit"] is False
    assert len(chat_calls) == 1

    # 동일 제목·언어 재요청 시 캐시 히트 (LLM 미호출)
    r2 = client.post("/api/media/title/translate", json=payload)
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["translated_title"] == "악천후 속 풍경 사진 촬영기"
    assert b2["cache_hit"] is True
    assert len(chat_calls) == 1

    # 이미 한국어 제목은 번역기 호출 없이 그대로 반환
    r3 = client.post("/api/media/title/translate", json={"title": "니콘 Z8 실사용 리뷰", "target_lang": "ko"})
    assert r3.status_code == 200
    assert r3.json()["translated_title"] == "니콘 Z8 실사용 리뷰"
    assert r3.json()["translated"] is False
    assert len(chat_calls) == 1


def test_fit_lines_to_token_budget_preserves_full_span_without_tail_drop() -> None:
    """토큰 예산을 초과해도 초반만 남기고 후반부를 절단하지 않고 0%~100% 구간을 균등 보존해야 합니다."""
    from core.service.summary_helpers import _estimate_tokens, _fit_lines_to_token_budget

    lines = [
        f"[{i // 6}:{i % 6}0] 구간 {i}번에서는 새로운 기술 트렌드와 구체적인 사례를 설명하고 있습니다."
        for i in range(80)
    ]
    fitted = _fit_lines_to_token_budget(lines, 520)
    assert _estimate_tokens(fitted) <= 520
    assert "구간 0번" in fitted
    assert "구간 79번" in fitted
    assert any(f"구간 {k}번" in fitted for k in range(30, 50))


def test_dense_10_trend_video_map_reduce_captures_all_subtopics_to_end(tmp_path: Path) -> None:
    """11분대 271문장·10개 트렌드 장편 영상에서 후반부 누락·구간 병합 없이 10개 소주제를 모두 보존하는지 검증합니다."""
    from core.service.summary_helpers import compute_target_section_bounds

    # 11:38(698초), 271세그먼트 기준: 일반 서사형은 4~9구간, 10가지 항목 감지 시 9~11구간 허용 확인
    assert compute_target_section_bounds(698.3, 271) == (4, 9)
    assert compute_target_section_bounds(698.3, 271, enumerated_count=10) == (9, 11)

    trend_anchors = [
        (73.0, "1번 트렌드 슬롭 유지보수자(The Slop Maintainer) 역할이 부상합니다."),
        (136.0, "2번 트렌드 오픈소스의 위기(Open-source Slop)와 저품질 PR 문제입니다."),
        (200.0, "3번 트렌드 일회용 소프트웨어(Disposable Software)로 SaaS가 대체됩니다."),
        (245.0, "4번 트렌드 제로 의존성 미니멀리즘(Zero-dependency Minimalism) 확산입니다."),
        (315.0, "5번 트렌드 AI 에이전트와 하네스(AI Agents & Harnesses) 제어가 중요해집니다."),
        (427.0, "6번 트렌드 RAMageddon으로 고대역폭 메모리 수요와 RAM 가격이 폭등합니다."),
        (468.0, "7번 트렌드 자체 호스팅(Self-hosting)으로 클라우드 비용을 절감합니다."),
        (527.0, "8번 트렌드 우주 데이터 센터(Data Centers in Space) 배치가 시도됩니다."),
        (570.0, "9번 트렌드 취약점 헝거 게임(Vulnerability Hunger Games)으로 보안이 험난해집니다."),
        (612.0, "10번 트렌드 로봇(Robots)과 VR 원격 조종 가사 로봇 시대가 열립니다."),
    ]
    segs: list[SubtitleSegment] = []
    for i in range(271):
        start = round(i * (695.0 / 271.0), 2)
        end = round(start + 2.3, 2)
        text = f"일반 해설 문장 {i + 1}번에서는 소프트웨어 생태계의 변화와 개발자 환경을 계속 설명합니다."
        for anchor_sec, anchor_txt in trend_anchors:
            if abs(start - anchor_sec) < 1.4:
                text = anchor_txt
                break
        segs.append(
            SubtitleSegment(
                index=i + 1,
                start_sec=start,
                end_sec=end,
                source_text=f"English line {i + 1}",
                translated_text=text,
                source_lang="en",
                target_lang="ko",
            )
        )

    map_prompts: list[str] = []
    reduce_prompts: list[str] = []

    class _Trend4kLLM(TranslatorInterface):
        translator_id = "qwen3_4b_4k"
        max_prompt_token_budget = 4096

        def translate_batch(self, texts, *, source_lang, target_lang, context_before=None, glossary=None):
            return list(texts)

        def complete_chat(self, system_prompt, user_prompt, *, max_tokens=512, work_priority=20, response_format=None):
            if "chunk_gist" in system_prompt:
                map_prompts.append(user_prompt)
                topics = []
                for anchor_sec, anchor_txt in trend_anchors:
                    mm = int(anchor_sec // 60)
                    ss = int(anchor_sec % 60)
                    ts_tag = f"[{mm}:{ss:02d}]"
                    if ts_tag in user_prompt or anchor_txt[:12] in user_prompt:
                        topics.append(
                            {
                                "start_time": f"{mm}:{ss:02d}",
                                "title": anchor_txt.split("(", 1)[0].replace("번 트렌드 ", "").strip()
                                + "("
                                + anchor_txt.split("(", 1)[1].split(")", 1)[0]
                                + ")",
                                "detail": anchor_txt,
                                "facts": [],
                            }
                        )
                if not topics:
                    topics = [{"start_time": "0:00", "title": "2027년 소프트웨어 변화", "detail": "도입 설명", "facts": []}]
                return json.dumps({"chunk_gist": f"구간 {len(map_prompts)} 흐름", "topics": topics}, ensure_ascii=False)

            reduce_prompts.append(user_prompt)
            return json.dumps(
                {
                    "title": "2027년 소프트웨어 업계 10대 기술 트렌드",
                    "category": "정보",
                    "overview": "이 영상은 2027년을 앞두고 소프트웨어 업계가 겪는 변화와 **10가지 기술 트렌드**를 다룹니다. **슬롭 유지보수자**부터 **로봇**까지 개발 환경의 전환점을 짚습니다.",
                    "keywords": ["슬롭 유지보수자", "일회용 소프트웨어", "RAMageddon", "자체 호스팅"],
                    "takeaways": ["AI 코드 관리와 도메인 하네스 설계 역량이 핵심 경쟁력이 됩니다."],
                    "timeline": [
                        {
                            "start_time": f"{int(sec // 60)}:{int(sec % 60):02d}",
                            "title": txt.split("트렌드 ", 1)[1].split(")", 1)[0] + ")",
                            "summary": txt,
                            "key_points": [],
                        }
                        for sec, txt in trend_anchors
                    ],
                },
                ensure_ascii=False,
            )

    svc = VideoSummaryService(
        settings=AppSettings(models_cache_dir=str(tmp_path)),
        translator_registry=_StubRegistry(_Trend4kLLM()),  # type: ignore[arg-type]
        summary_repo=SqliteSummaryRepository(tmp_path / "trend10.db"),
    )
    res = svc.generate_summary(
        segments=segs,
        media_identity="fireship_2027.mp4",
        media_title="The wild world of tech in 2027",
        duration_sec=698.3,
        target_lang="ko",
    )

    assert len(map_prompts) >= 3
    joined_map = "\n".join(map_prompts)
    assert "우주 데이터 센터" in joined_map
    assert "취약점 헝거 게임" in joined_map
    assert "로봇(Robots)" in joined_map
    assert len(reduce_prompts) == 1
    assert "우주 데이터 센터" in reduce_prompts[0]
    assert "로봇(Robots)" in reduce_prompts[0]
    # 기계적 window 분할 힌트가 주입되지 않아야 함
    assert "[주제 구간]" not in reduce_prompts[0]

    summary = res["summary"]
    assert summary["generator_mode"] == "ai"
    # 41~45초 간격의 10개 트렌드가 min_spacing에 의해 병합되지 않고 모두 보존되어야 함
    assert len(summary["timeline"]) == 10
    assert len(summary["takeaways"]) >= 1
    assert "로봇" in summary["timeline"][-1]["title"]


def test_korean_inflected_redundant_key_point_pruning() -> None:
    """조사·어미 활용이 달라져도 요약 문장과 어근이 겹치는 동어반복 key_points를 제거해야 합니다."""
    from core.service.summary_helpers import _is_redundant_summary_point

    assert (
        _is_redundant_summary_point(
            "지퍼 추가로 물리적 수리 가능",
            "화면 제어와 물리적 수리 구조",
            "와이파이로 제어되며 지퍼를 추가해 청소와 운송 시 수리 용이성을 확보한다.",
        )
        is True
    )
    assert (
        _is_redundant_summary_point(
            "DDR5 32G 2025년 100달러 → 2027년 400달러 초과",
            "램 기근(RAM Shortage)",
            "AI GPU의 메모리 수요 증가로 RAM 가격이 급등한다.",
        )
        is False
    )


def test_enumerated_topic_count_and_adaptive_bounds() -> None:
    """제목·도입의 명시적 항목 수(7가지/20가지 등)를 정확히 인식하되 퍼센트·연도는 오탐하지 않아야 합니다."""
    from core.service.summary_helpers import compute_target_section_bounds, extract_enumerated_topic_count

    assert extract_enumerated_topic_count("7 Mistakes Every Photographer Makes") == 7
    assert extract_enumerated_topic_count("The Best 20 Gifts for Wildlife Photographers") == 20
    assert extract_enumerated_topic_count("Top 15 VS Code Extensions") == 15
    assert extract_enumerated_topic_count("개발자가 꼭 봐야 할 10가지 기술 트렌드") == 10
    assert extract_enumerated_topic_count("초보자가 흔히 겪는 다섯 가지 실수") == 5
    # 도입부에서 숫자가 언급되는 경우도 감지
    assert extract_enumerated_topic_count(
        "The wild world of tech in 2027",
        ["Here are 10 trends every dev needs to watch in 2027."],
    ) == 10
    # 90%, 연도, 달러 등은 오탐하지 않음
    assert extract_enumerated_topic_count("Why 90% of Photographers Miss the Best Shots") is None
    assert extract_enumerated_topic_count("2027년 기술 전망과 $20 로봇") is None

    assert compute_target_section_bounds(1100.0, 320, enumerated_count=20) == (19, 21)
    assert compute_target_section_bounds(720.0, 220, enumerated_count=7) == (6, 8)
    assert compute_target_section_bounds(1066.0, 294, enumerated_count=None) == (5, 10)


def test_summary_call_chat_safe_yields_for_urgent_live_gpu(tmp_path: Path) -> None:
    """배경 요약 LLM 호출(BACKGROUND)은 긴급 실시간 보컬 분리 중 짧게 양보하고, LIVE 호출은 즉시 진입해야 합니다."""
    import threading
    import time

    from config import AppSettings
    from core.infra.translation.scheduling import BACKGROUND, LIVE
    from core.runtime_env import reset_urgent_vocal_sep_activity_for_tests, urgent_vocal_sep_activity
    from core.service.summary_service import VideoSummaryService

    class _DummyTranslator:
        def __init__(self) -> None:
            self.call_times: list[float] = []

        def complete_chat(self, _sys: str, _user: str, **_kw) -> str:
            self.call_times.append(time.monotonic())
            return '{"ok": true}'

    svc = VideoSummaryService.__new__(VideoSummaryService)
    svc._settings = AppSettings(data_dir=tmp_path)

    tr = _DummyTranslator()
    reset_urgent_vocal_sep_activity_for_tests()
    try:
        released = threading.Event()

        def _hold() -> None:
            with urgent_vocal_sep_activity():
                time.sleep(0.14)
            released.set()

        th = threading.Thread(target=_hold, daemon=True)
        th.start()
        time.sleep(0.02)

        # LIVE 우선순위는 양보 없이 즉시 실행
        t_live0 = time.monotonic()
        svc._call_chat_safe(tr, "sys", "usr", max_tokens=64, work_priority=LIVE)
        assert (tr.call_times[-1] - t_live0) < 0.06

        # BACKGROUND 요약 호출은 긴급 보컬 분리 해제 후 실행
        t_bg0 = time.monotonic()
        svc._call_chat_safe(tr, "sys", "usr", max_tokens=64, work_priority=BACKGROUND)
        th.join(timeout=2.0)
        assert released.is_set()
        assert (tr.call_times[-1] - t_bg0) >= 0.08
    finally:
        reset_urgent_vocal_sep_activity_for_tests()




