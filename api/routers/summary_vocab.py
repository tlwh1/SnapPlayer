"""용어집 추출·AI 요약 타임라인·모델 저장소·오프라인 사전·단어장 라우터."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from api.routers.player import _edit_items_to_segments
from api.schemas import (
    ChapterGenerateRequest,
    ChapterTranslateRequest,
    DictionaryUserEntryRequest,
    GlossaryExtractRequest,
    ModelActionRequest,
    ModelBundleActionRequest,
    SegmentEditItem,
    VideoSummaryRequest,
    VocabularySaveRequest,
    VocabularyUpdateRequest,
)
from core.infra.repository.chapter_repo import (
    canonical_chapter_media_key,
    normalize_chapter_lang,
    normalize_chapter_source_kind,
)
from core.domain.models import (
    JobStage,
    LiveSessionStatus,
    PipelineOptions,
    SubtitleSegment,
)
from core.infra.asr.segment_coalescer import coalesce_if_fragmented
from core.infra.media.youtube_resolver import is_youtube_url
from core.infra.subtitle.extractor import extract_local_subtitle_segments
from core.infra.translation.glossary_extractor import extract_glossary_with_translator
from core.logger import get_logger
from core.service.model_manager_service import ModelBusyError
from core.service.summary_service import format_summary_markdown


logger = get_logger("substream.server")
router = APIRouter()


def _extracted_subtitles_to_summary_segments(
    extracted: Any,
    *,
    target_lang: str,
) -> tuple[list[SubtitleSegment], str, str]:
    """추출된 유튜브/로컬 자막을 중간 번역 없이 직접 요약 가능한 SubtitleSegment 목록으로 변환합니다."""
    if getattr(extracted, "already_translated", False) and getattr(extracted, "pretranslated_segments", None):
        segs = list(extracted.pretranslated_segments)
    else:
        coalesced = coalesce_if_fragmented(
            list(getattr(extracted, "segments", []) or []),
            is_auto=bool(getattr(extracted, "is_auto", False)),
        )
        src_lang = str(getattr(extracted, "language", "") or "auto")
        segs = [
            SubtitleSegment(
                index=idx,
                start_sec=float(s.start_sec),
                end_sec=float(s.end_sec),
                source_text=str(s.text or ""),
                translated_text="",
                source_lang=src_lang,
                target_lang=target_lang,
            )
            for idx, s in enumerate(coalesced, start=1)
            if str(s.text or "").strip()
        ]
    label = str(getattr(extracted, "source_label", "") or "기존 자막")
    is_auto = bool(getattr(extracted, "is_auto", False))
    if "유튜브" in label:
        src_kind = "youtube_auto_cc" if is_auto else "youtube_official_cc"
    else:
        src_kind = "local_subtitles"
    return segs, src_kind, f"{label} 직접 요약"


def _resolve_summary_segments_with_source(
    *,
    explicit_segments: Optional[list[SegmentEditItem]],
    session_segments: list[SubtitleSegment],
    is_completed: bool,
    source_url: Optional[str],
    video_path: Optional[Path],
    source_lang: str,
    target_lang: str,
    allow_cc_fallback: bool,
) -> tuple[list[SubtitleSegment], str, str]:
    """완료 자막 우선 사용, 미완료 시 옵션 OFF 상태여도 유튜브 공식/자동 CC·내장 자막을 직접 요약 소스로 확보합니다."""
    import server as srv

    if explicit_segments:
        return (
            _edit_items_to_segments(explicit_segments, source_lang=source_lang, target_lang=target_lang),
            "translated_subtitles",
            "번역 자막 정밀 요약",
        )
    if is_completed and session_segments:
        return session_segments, "translated_subtitles", "번역 자막 정밀 요약"

    if allow_cc_fallback:
        yt_target = (source_url or "").strip()
        if not yt_target and video_path is not None and is_youtube_url(str(video_path)):
            yt_target = str(video_path)
        if yt_target:
            try:
                extracted_yt = srv.youtube_resolver.extract_existing_subtitles(
                    yt_target,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    allow_auto_captions=True,
                    prefer_target_lang=True,
                )
                if extracted_yt is not None and extracted_yt.segments:
                    segs, kind, label = _extracted_subtitles_to_summary_segments(
                        extracted_yt, target_lang=target_lang
                    )
                    if segs:
                        return segs, kind, label
            except Exception as exc:
                logger.debug("유튜브 빠른 요약용 CC 조회 생략: %s", exc)

        if video_path is not None and video_path.is_file():
            try:
                extracted_local = extract_local_subtitle_segments(
                    video_path,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    prefer_existing_subtitles=True,
                )
                if extracted_local is not None and extracted_local.segments:
                    segs, kind, label = _extracted_subtitles_to_summary_segments(
                        extracted_local, target_lang=target_lang
                    )
                    if segs:
                        return segs, kind, label
            except Exception as exc:
                logger.debug("로컬 빠른 요약용 내장/외부 자막 조회 생략: %s", exc)

    if session_segments:
        return (
            session_segments,
            "partial_subtitles",
            f"실시간 확보 구간({len(session_segments)}문장) 요약",
        )
    raise ValueError("요약할 자막 또는 유튜브 자막(CC)이 아직 없습니다. 첫 자막이 생성된 후 다시 시도해 주세요.")


def _resolve_summary_target_lang(req: VideoSummaryRequest, *, output_target_lang: str) -> str:
    """요약 목표 언어를 결정합니다 (기본값: 한국어 고정 'ko', 'output' 모드 시 자막 출력 언어 사용)."""
    mode = str(req.summary_lang_mode or "").strip().lower()
    if mode == "output":
        explicit = str(req.target_lang or "").strip().lower()
        return explicit or str(output_target_lang or "ko").strip().lower() or "ko"
    if mode == "fixed":
        fixed = str(req.summary_fixed_lang or "").strip().lower()
        explicit = str(req.target_lang or "").strip().lower()
        return fixed or explicit or "ko"
    explicit = str(req.target_lang or "").strip().lower()
    if explicit:
        return explicit
    return str(req.summary_fixed_lang or "ko").strip().lower() or "ko"


def _build_summary_response(
    *,
    segments: list[SubtitleSegment],
    media_identity: str,
    media_title: str,
    duration_sec: float,
    source_lang: str,
    target_lang: str,
    translator_backend: str,
    translator_model: Optional[str],
    llm_base_url: Optional[str],
    llm_api_key: Optional[str],
    chapters: list[dict[str, Any]],
    summary_source: str,
    summary_source_label: str,
    interactive: bool,
    allow_model_swap: bool,
    force_refresh: bool,
    cache_only: bool,
) -> dict[str, Any]:
    import server as srv

    res = srv.summary_service.generate_summary(
        segments=segments,
        media_identity=media_identity,
        media_title=media_title,
        duration_sec=duration_sec,
        source_lang=source_lang,
        target_lang=target_lang,
        translator_backend=translator_backend,
        translator_model=translator_model,
        llm_base_url=llm_base_url,
        llm_api_key=llm_api_key,
        chapters=chapters,
        summary_source=summary_source,
        summary_source_label=summary_source_label,
        interactive=interactive,
        allow_model_swap=allow_model_swap,
        force_refresh=force_refresh,
        cache_only=cache_only,
    )
    if res.get("summary"):
        from core.domain.models import VideoSummaryResult

        res["markdown"] = format_summary_markdown(VideoSummaryResult.from_dict(res["summary"]))
    return res


@router.post("/api/glossary/extract")
def extract_glossary_endpoint(req: GlossaryExtractRequest) -> dict[str, Any]:
    """영상 제목·기존 자막·초기 대사 샘플에서 고유명사·인명 용어집(`원어=한국어`)을 AI로 자동 추출합니다."""
    import server as srv

    if req.translator_backend == "passthrough":
        raise HTTPException(status_code=400, detail="원문만 표시 모드에서는 AI 용어집 자동 추출을 사용할 수 없습니다.")

    title = (req.title or "").strip()
    sample_parts: list[str] = []
    source_hint = "입력 텍스트"

    if req.sample_text and req.sample_text.strip():
        sample_parts.append(req.sample_text.strip())

    if req.session_id and not sample_parts:
        session = srv.player_manager.get_session(req.session_id)
        if session is not None:
            snap, _ = session.subscribe_with_snapshot()
            segs = snap.get("segments") or []
            if not title:
                title = str(session.options.media_title or session.options.video_path.stem or "").strip()
            lines = [str(s.get("source_text") or "").strip() for s in segs[:30] if str(s.get("source_text") or "").strip()]
            if lines:
                sample_parts.append("\n".join(lines))
                source_hint = f"실시간 대사 {len(lines)}문장"

    raw_video = (req.video_path or "").strip()
    if raw_video and not sample_parts:
        if is_youtube_url(raw_video):
            try:
                info = srv.youtube_resolver.resolve(raw_video)
                if not title:
                    title = info.title
                if info.info_json_path and info.info_json_path.is_file():
                    payload = json.loads(info.info_json_path.read_text(encoding="utf-8", errors="replace"))
                    desc = str(payload.get("description") or "").strip()
                    if desc:
                        sample_parts.append(desc[:1200])
                extracted_yt = srv.youtube_resolver.extract_existing_subtitles(
                    info.webpage_url,
                    source_lang=req.source_lang,
                    target_lang=req.target_lang,
                )
                if extracted_yt and extracted_yt.segments:
                    cc_lines = [s.text for s in extracted_yt.segments[:25]]
                    sample_parts.append("\n".join(cc_lines))
                    source_hint = extracted_yt.source_label
                elif title:
                    source_hint = "유튜브 제목/설명"
            except Exception as exc:
                logger.warning("유튜브 용어집 컨텍스트 수집 실패: %s", exc)
        else:
            local_path = Path(raw_video).expanduser()
            if local_path.is_file():
                if not title:
                    title = local_path.stem
                extracted_local = extract_local_subtitle_segments(
                    local_path,
                    source_lang=req.source_lang,
                    target_lang=req.target_lang,
                    prefer_existing_subtitles=True,
                )
                if extracted_local and extracted_local.segments:
                    sub_lines = [s.text for s in extracted_local.segments[:25]]
                    sample_parts.append("\n".join(sub_lines))
                    source_hint = extracted_local.source_label
                else:
                    source_hint = "파일명"

    combined_sample = "\n\n".join(p for p in sample_parts if p).strip()
    if not title and not combined_sample:
        raise HTTPException(
            status_code=400,
            detail="용어집을 추출할 제목, 대사 또는 자막이 없습니다. 영상을 먼저 열거나 참고 텍스트를 입력해 주세요.",
        )

    options = PipelineOptions(
        video_path=Path(raw_video) if raw_video else Path("sample.mp4"),
        source_lang=req.source_lang,
        target_lang=req.target_lang,
        korean_target_lang=req.korean_target_lang,
        translator_backend=req.translator_backend,
        translator_model=req.translator_model or None,
        llm_base_url=req.llm_base_url or None,
        llm_api_key=req.llm_api_key or None,
    )
    translator = srv.player_manager._translator_registry.get_translator(options)
    try:
        candidates, merged_text, added = extract_glossary_with_translator(
            translator,
            sample_text=combined_sample,
            title=title,
            source_lang=req.source_lang,
            target_lang=req.target_lang,
            existing_glossary=req.existing_glossary,
        )
    except NotImplementedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI 용어집 추출 실패: {exc}") from exc

    return {
        "ok": True,
        "entries": added,
        "all_candidates": candidates,
        "glossary_text": merged_text,
        "added_count": len(added),
        "source_hint": source_hint,
    }


@router.post("/api/player/sessions/{session_id}/summary")
async def summarize_player_session(
    session_id: str,
    req: VideoSummaryRequest,
) -> dict[str, Any]:
    """실시간 플레이어 세션의 완료 자막 또는 유튜브 원문/자동 CC를 직접 요약해 타임라인을 생성합니다."""
    import server as srv

    session = srv.player_manager.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="실시간 플레이어 세션을 찾을 수 없습니다.")

    opts = session.options
    session_output_lang = (
        opts.korean_target_lang
        if str(getattr(session, "detected_language", "") or opts.source_lang).lower().startswith("ko")
        and getattr(opts, "korean_target_lang", "ko")
        else opts.target_lang
    ) or "ko"
    eff_target_lang = _resolve_summary_target_lang(req, output_target_lang=session_output_lang)
    is_completed = getattr(session, "status", None) == LiveSessionStatus.COMPLETED
    is_live_streaming = getattr(session, "status", None) in (
        LiveSessionStatus.LOADING,
        LiveSessionStatus.STREAMING,
        LiveSessionStatus.SEEKING,
    )
    try:
        segments, summary_source, summary_source_label = await asyncio.to_thread(
            _resolve_summary_segments_with_source,
            explicit_segments=req.segments,
            session_segments=session.get_segments_sorted(),
            is_completed=is_completed,
            source_url=opts.source_url,
            video_path=opts.video_path,
            source_lang=req.source_lang or opts.source_lang,
            target_lang=eff_target_lang,
            allow_cc_fallback=bool(req.allow_cc_fallback),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    media_title = (
        (req.media_title or "").strip()
        or str(opts.media_title or "").strip()
        or opts.video_path.stem
    )
    media_identity = (
        (req.media_identity or "").strip()
        or str(opts.media_key or opts.source_url or opts.video_path).strip()
    )
    chapters = [ch.model_dump() for ch in req.chapters]

    try:
        return await asyncio.to_thread(
            _build_summary_response,
            segments=segments,
            media_identity=media_identity,
            media_title=media_title,
            duration_sec=float(req.duration_sec or session.duration_sec or 0.0),
            source_lang=req.source_lang or opts.source_lang,
            target_lang=eff_target_lang,
            translator_backend=req.translator_backend or opts.translator_backend,
            translator_model=req.translator_model if req.translator_model is not None else opts.translator_model,
            llm_base_url=req.llm_base_url if req.llm_base_url is not None else opts.llm_base_url,
            llm_api_key=req.llm_api_key if req.llm_api_key is not None else opts.llm_api_key,
            chapters=chapters,
            summary_source=summary_source,
            summary_source_label=summary_source_label,
            interactive=bool(req.interactive),
            allow_model_swap=not is_live_streaming,
            force_refresh=bool(req.force_refresh),
            cache_only=bool(req.cache_only),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"요약 타임라인 생성 실패: {exc}") from exc


@router.post("/api/jobs/{job_id}/summary")
async def summarize_batch_job(
    job_id: str,
    req: VideoSummaryRequest,
) -> dict[str, Any]:
    """일괄 자막 생성 작업의 완료 자막 또는 유튜브 원문/자동 CC를 직접 요약해 타임라인을 생성합니다."""
    import server as srv

    with srv.JOBS_LOCK:
        job = srv.JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")

    opts = job.options
    job_output_lang = (
        opts.korean_target_lang
        if str(opts.source_lang or "").lower().startswith("ko") and getattr(opts, "korean_target_lang", "ko")
        else opts.target_lang
    ) or "ko"
    eff_target_lang = _resolve_summary_target_lang(req, output_target_lang=job_output_lang)
    is_completed = job.stage == JobStage.COMPLETED
    try:
        segments, summary_source, summary_source_label = await asyncio.to_thread(
            _resolve_summary_segments_with_source,
            explicit_segments=req.segments,
            session_segments=list(job.segments),
            is_completed=is_completed,
            source_url=opts.source_url,
            video_path=job.video_path,
            source_lang=req.source_lang or opts.source_lang,
            target_lang=eff_target_lang,
            allow_cc_fallback=bool(req.allow_cc_fallback),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    media_title = (
        (req.media_title or "").strip()
        or str(opts.media_title or "").strip()
        or job.video_path.stem
    )
    media_identity = (
        (req.media_identity or "").strip()
        or str(opts.media_key or opts.source_url or job.video_path).strip()
    )
    dur_sec = float(
        req.duration_sec
        or (job.result.media_info.duration_sec if job.result is not None else 0.0)
        or opts.media_duration_sec
        or 0.0
    )
    chapters = [ch.model_dump() for ch in req.chapters]

    try:
        return await asyncio.to_thread(
            _build_summary_response,
            segments=segments,
            media_identity=media_identity,
            media_title=media_title,
            duration_sec=dur_sec,
            source_lang=req.source_lang or opts.source_lang,
            target_lang=eff_target_lang,
            translator_backend=req.translator_backend or opts.translator_backend,
            translator_model=req.translator_model if req.translator_model is not None else opts.translator_model,
            llm_base_url=req.llm_base_url if req.llm_base_url is not None else opts.llm_base_url,
            llm_api_key=req.llm_api_key if req.llm_api_key is not None else opts.llm_api_key,
            chapters=chapters,
            summary_source=summary_source,
            summary_source_label=summary_source_label,
            interactive=bool(req.interactive),
            allow_model_swap=True,
            force_refresh=bool(req.force_refresh),
            cache_only=bool(req.cache_only),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"요약 타임라인 생성 실패: {exc}") from exc


@router.post("/api/summary/generate")
async def generate_summary_from_segments(req: VideoSummaryRequest) -> dict[str, Any]:
    """전달된 자막 세그먼트 또는 유튜브/로컬 영상 CC를 직접 요약해 타임라인을 생성합니다."""
    src_lang = req.source_lang or "auto"
    tgt_lang = _resolve_summary_target_lang(req, output_target_lang="ko")
    raw_path_str = (req.video_path or req.media_identity or "").strip()
    source_url = raw_path_str if is_youtube_url(raw_path_str) else None
    local_path = Path(raw_path_str).expanduser() if raw_path_str and not source_url else None

    try:
        segments, summary_source, summary_source_label = await asyncio.to_thread(
            _resolve_summary_segments_with_source,
            explicit_segments=req.segments,
            session_segments=[],
            is_completed=bool(req.segments),
            source_url=source_url,
            video_path=local_path,
            source_lang=src_lang,
            target_lang=tgt_lang,
            allow_cc_fallback=bool(req.allow_cc_fallback),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    chapters = [ch.model_dump() for ch in req.chapters]

    try:
        return await asyncio.to_thread(
            _build_summary_response,
            segments=segments,
            media_identity=req.media_identity or req.video_path or req.media_title or "custom-segments",
            media_title=req.media_title or "영상 요약 타임라인",
            duration_sec=float(req.duration_sec or 0.0),
            source_lang=src_lang,
            target_lang=tgt_lang,
            translator_backend=req.translator_backend or "llm_local",
            translator_model=req.translator_model,
            llm_base_url=req.llm_base_url,
            llm_api_key=req.llm_api_key,
            chapters=chapters,
            summary_source=summary_source,
            summary_source_label=summary_source_label,
            interactive=bool(req.interactive),
            allow_model_swap=True,
            force_refresh=bool(req.force_refresh),
            cache_only=bool(req.cache_only),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"요약 타임라인 생성 실패: {exc}") from exc


@router.get("/api/chapters")
def get_saved_chapters(
    media_identity: str = Query(..., min_length=1),
    video_id: str = Query(""),
    lang: str = Query("ko"),
    source_kind: str = Query(""),
    prefer_official: bool = Query(False),
) -> dict[str, Any]:
    """영상에 저장된 다국어·다소스 챕터 목록과 조건에 맞는 즉시 로드용 트랙을 반환합니다."""
    import server as srv

    variants = srv.chapter_repo.list_variants(media_identity, video_id=video_id)
    active_track = srv.chapter_repo.get_best_track(
        media_identity,
        target_lang=lang,
        source_kind=source_kind,
        prefer_official=prefer_official,
        video_id=video_id,
    )
    return {
        "ok": True,
        "media_key": canonical_chapter_media_key(media_identity, video_id=video_id),
        "variants": variants,
        "active_track": active_track,
    }


@router.post("/api/chapters/generate")
async def generate_or_retry_chapters(req: ChapterGenerateRequest) -> dict[str, Any]:
    """특정 (영상, 출처, 언어) 챕터를 생성하거나 기존 저장본을 재사용·개별 재시도합니다."""
    import server as srv
    from api.routers.media import translate_youtube_chapters

    source_kind = normalize_chapter_source_kind(req.source_kind, default="ai_summary")
    tgt_lang = normalize_chapter_lang(req.target_lang or "ko", default="ko")
    media_id = str(req.media_identity or "").strip()
    video_id = str(req.video_id or "").strip()

    if not req.force_refresh:
        existing = srv.chapter_repo.get(media_id, source_kind=source_kind, lang=tgt_lang, video_id=video_id)
        if existing is not None:
            return {
                "ok": True,
                "cached": True,
                "track": existing,
                "variants": srv.chapter_repo.list_variants(media_id, video_id=video_id),
            }

    if source_kind == "official":
        raw_chaps = [ch.model_dump() for ch in (req.chapters or []) if str(ch.title or "").strip()]
        if not raw_chaps:
            saved_official = srv.chapter_repo.get_best_track(
                media_id,
                target_lang=tgt_lang,
                source_kind="official",
                video_id=video_id,
            )
            if saved_official and saved_official.get("chapters"):
                raw_chaps = list(saved_official["chapters"])
        if not raw_chaps and is_youtube_url(media_id):
            try:
                info = await asyncio.to_thread(srv.youtube_resolver.resolve, media_id)
                raw_chaps = list(getattr(info, "chapters", []) or [])
            except Exception:
                raw_chaps = []
        if not raw_chaps:
            raise HTTPException(status_code=400, detail="번역할 유튜브 공식 챕터가 없습니다.")

        tr_res = await translate_youtube_chapters(
            ChapterTranslateRequest(
                titles=[str(ch.get("title") or "") for ch in raw_chaps],
                chapter_starts=[float(ch.get("start_sec") or 0.0) for ch in raw_chaps],
                media_identity=media_id,
                video_id=video_id,
                media_title=req.media_title,
                source_lang=req.source_lang or "auto",
                target_lang=tgt_lang,
                translator_backend=req.translator_backend or "llm_local",
                translator_model=req.translator_model or "",
                llm_base_url=req.llm_base_url or "",
                llm_api_key=req.llm_api_key or "",
                force_refresh=bool(req.force_refresh),
            )
        )
        track = tr_res.get("track") or srv.chapter_repo.get(
            media_id, source_kind="official", lang=tgt_lang, video_id=video_id
        )
        return {
            "ok": True,
            "cached": bool(tr_res.get("saved_hit")),
            "track": track,
            "variants": tr_res.get("variants") or srv.chapter_repo.list_variants(media_id, video_id=video_id),
        }

    session = srv.player_manager.get_session(req.session_id) if req.session_id else None
    opts = session.options if session is not None else None
    session_segs = session.get_segments_sorted() if session is not None else []
    is_completed = getattr(session, "status", None) == LiveSessionStatus.COMPLETED if session is not None else bool(req.segments)
    is_streaming = (
        getattr(session, "status", None) in (LiveSessionStatus.LOADING, LiveSessionStatus.STREAMING, LiveSessionStatus.SEEKING)
        if session is not None
        else False
    )
    source_url = (opts.source_url if opts is not None else None) or (media_id if is_youtube_url(media_id) else None)
    local_path = (opts.video_path if opts is not None else None) or (
        Path(media_id).expanduser() if media_id and not is_youtube_url(media_id) else None
    )

    try:
        segments, summary_source, summary_source_label = await asyncio.to_thread(
            _resolve_summary_segments_with_source,
            explicit_segments=req.segments,
            session_segments=session_segs,
            is_completed=is_completed,
            source_url=source_url,
            video_path=local_path,
            source_lang=req.source_lang or (opts.source_lang if opts else "auto"),
            target_lang=tgt_lang,
            allow_cc_fallback=bool(req.allow_cc_fallback),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        sum_res = await asyncio.to_thread(
            srv.summary_service.generate_summary,
            segments=segments,
            media_identity=media_id or (str(opts.media_key or opts.source_url or opts.video_path) if opts else "chapter-gen"),
            media_title=req.media_title or (opts.media_title if opts else "") or "영상 챕터",
            duration_sec=float(req.duration_sec or (session.duration_sec if session else 0.0) or 0.0),
            source_lang=req.source_lang or (opts.source_lang if opts else "auto"),
            target_lang=tgt_lang,
            translator_backend=req.translator_backend or (opts.translator_backend if opts else "llm_local"),
            translator_model=req.translator_model if req.translator_model is not None else (opts.translator_model if opts else None),
            llm_base_url=req.llm_base_url if req.llm_base_url is not None else (opts.llm_base_url if opts else None),
            llm_api_key=req.llm_api_key if req.llm_api_key is not None else (opts.llm_api_key if opts else None),
            chapters=[ch.model_dump() for ch in (req.chapters or [])],
            summary_source=summary_source,
            summary_source_label=summary_source_label,
            interactive=True,
            allow_model_swap=not is_streaming,
            force_refresh=bool(req.force_refresh),
            cache_only=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI 챕터 생성 실패: {exc}") from exc

    summary_dict = sum_res.get("summary") or {}
    gen_mode = summary_dict.get("generator_mode")
    saved_kind = "ai_summary" if gen_mode == "ai" else "extractive_summary"
    track = srv.chapter_repo.get(media_id, source_kind=saved_kind, lang=tgt_lang, video_id=video_id)
    if track is None and summary_dict.get("timeline"):
        track = srv.chapter_repo.put(
            media_id,
            source_kind=saved_kind,
            lang=tgt_lang,
            chapters=summary_dict["timeline"],
            media_title=req.media_title or summary_dict.get("title") or "",
            model_name=str(summary_dict.get("model_name") or ""),
            video_id=video_id,
        )
    return {
        "ok": True,
        "cached": bool(sum_res.get("cached")),
        "track": track,
        "summary": summary_dict,
        "fallback_reason": sum_res.get("fallback_reason", ""),
        "variants": srv.chapter_repo.list_variants(media_id, video_id=video_id),
    }


@router.delete("/api/chapters")
def delete_saved_chapters(
    media_identity: str = Query(..., min_length=1),
    video_id: str = Query(""),
    source_kind: str = Query(""),
    lang: str = Query(""),
) -> dict[str, Any]:
    """특정 언어·출처의 챕터 트랙 또는 해당 영상의 전체 챕터를 개별 삭제합니다."""
    import server as srv

    deleted = srv.chapter_repo.delete(
        media_identity,
        source_kind=source_kind,
        lang=lang,
        video_id=video_id,
    )
    return {
        "ok": True,
        "deleted_count": deleted,
        "variants": srv.chapter_repo.list_variants(media_identity, video_id=video_id),
    }


@router.get("/api/models")
def list_models() -> dict[str, Any]:
    import server as srv

    return srv.model_manager.list_models()


@router.post("/api/models/download")
def download_model_endpoint(req: ModelActionRequest) -> dict[str, Any]:
    import server as srv

    try:
        return srv.model_manager.start_download(req.model_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/models/download-bundle")
def download_model_bundle_endpoint(req: ModelBundleActionRequest) -> dict[str, Any]:
    import server as srv

    try:
        return srv.model_manager.start_bundle_download(req.bundle_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/models/delete")
def delete_model_endpoint(req: ModelActionRequest) -> dict[str, Any]:
    import server as srv

    try:
        return srv.model_manager.delete_model(req.model_id)
    except ModelBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/models/prune")
def prune_models_endpoint() -> dict[str, Any]:
    import server as srv

    try:
        return srv.model_manager.prune_non_default_models()
    except ModelBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/api/dictionary/lookup")
def lookup_dictionary_endpoint(
    q: str = Query(..., min_length=1, max_length=120),
    lang: str = Query("auto"),
) -> dict[str, Any]:
    import server as srv

    try:
        return srv.dictionary_service.lookup(q, lang=lang)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/dictionary/user-entry")
def save_dictionary_user_entry_endpoint(req: DictionaryUserEntryRequest) -> dict[str, Any]:
    import server as srv

    saved = srv.dictionary_service.save_user_entry(
        req.word,
        req.meaning_ko,
        reading=req.reading,
    )
    return {"ok": saved, "word": req.word}


@router.get("/api/vocabulary")
def list_vocabulary_endpoint(
    q: str = Query(""),
    lang: str = Query(""),
    kind: str = Query(""),
    limit: int = Query(300, ge=1, le=1000),
) -> dict[str, Any]:
    import server as srv

    items = srv.vocabulary_repo.list_items(
        query=q,
        source_lang=lang,
        entry_kind=kind,
        limit=limit,
    )
    return {"items": items, "total": srv.vocabulary_repo.count_items()}


@router.post("/api/vocabulary")
def save_vocabulary_endpoint(req: VocabularySaveRequest) -> dict[str, Any]:
    import server as srv

    try:
        item = srv.vocabulary_repo.save_item(
            word=req.word,
            reading=req.reading,
            meaning_ko=req.meaning_ko,
            part_of_speech=req.part_of_speech,
            source_lang=req.source_lang,
            example_source=req.example_source,
            example_translated=req.example_translated,
            media_path=req.media_path,
            media_title=req.media_title,
            timestamp_sec=req.timestamp_sec,
            note=req.note,
            entry_kind=req.entry_kind,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": item, "total": srv.vocabulary_repo.count_items()}


@router.get("/api/vocabulary/export")
def export_vocabulary_endpoint(
    fmt: str = Query("anki"),
    q: str = Query(""),
    lang: str = Query(""),
    kind: str = Query(""),
) -> Response:
    import server as srv

    payload, filename, media_type = srv.vocabulary_repo.export_text(
        fmt=fmt,
        query=q,
        source_lang=lang,
        entry_kind=kind,
    )
    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.patch("/api/vocabulary/{item_id}")
def update_vocabulary_endpoint(item_id: int, req: VocabularyUpdateRequest) -> dict[str, Any]:
    import server as srv

    updated = srv.vocabulary_repo.update_item(
        item_id,
        meaning_ko=req.meaning_ko,
        reading=req.reading,
        note=req.note,
        increment_review=req.increment_review,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="단어장 항목을 찾을 수 없습니다.")
    return {"ok": True, "item": updated}


@router.delete("/api/vocabulary/{item_id}")
def delete_vocabulary_endpoint(item_id: int) -> dict[str, Any]:
    import server as srv

    deleted = srv.vocabulary_repo.delete_item(item_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="단어장 항목을 찾을 수 없습니다.")
    return {"ok": True, "total": srv.vocabulary_repo.count_items()}
