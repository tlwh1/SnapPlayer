"""언어쌍별 통합 자막·TTS 발음 사전(Lexicon) CRUD, 실시간 시뮬레이션, 인라인 제안 및 JSON 팩 라우터."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from api.schemas import (
    LexiconImportRequest,
    LexiconPreviewRequest,
    LexiconScanRequest,
    LexiconSuggestFromEditRequest,
    LexiconUpdateRequest,
    LexiconUpsertRequest,
)
from core.domain.lexicon import parse_avoid_variants

router = APIRouter()


def _apply_lexicon_side_effects(srv: Any, session_id: Optional[str]) -> dict[str, Any]:
    """사전 변경 직후 TTS 인메모리 캐시를 비우고 열려 있는 세션 자막에도 즉시 반영합니다."""
    try:
        srv.tts_dubbing_service.clear_cache()
    except Exception:
        pass
    applied: dict[str, Any] = {"updated_indices": [], "updated_segments": [], "tts_invalidate_indices": []}
    if session_id:
        sess = srv.player_manager.get_session(session_id)
        if sess is not None and hasattr(sess, "apply_lexicon_to_segments"):
            try:
                applied = sess.apply_lexicon_to_segments(srv.lexicon_service)
            except Exception:
                pass
    return applied


@router.get("/api/lexicon")
def list_lexicon_endpoint(
    source_lang: Optional[str] = Query(default=None),
    target_lang: Optional[str] = Query(default=None),
    q: str = Query(default=""),
    scope: Optional[str] = Query(default=None),
    media_identity: Optional[str] = Query(default=None),
    enabled_only: bool = Query(default=False),
    include_analytics: bool = Query(default=True),
    limit: int = Query(default=500, ge=1, le=2000),
) -> dict[str, Any]:
    """등록된 언어쌍별 통합 사전 항목과 선택적 통계를 조회합니다."""
    import server as srv

    entries = srv.lexicon_repo.list_entries(
        source_lang=source_lang,
        target_lang=target_lang,
        q=q,
        scope=scope,
        media_identity=media_identity,
        enabled_only=enabled_only,
        limit=limit,
    )
    payload: dict[str, Any] = {
        "items": [e.to_dict() for e in entries],
        "total": srv.lexicon_repo.count_entries(enabled_only=False),
        "enabled_total": srv.lexicon_repo.count_entries(enabled_only=True),
    }
    if include_analytics:
        payload["analytics"] = srv.lexicon_repo.get_analytics_summary()
    return payload


@router.post("/api/lexicon")
def upsert_lexicon_endpoint(req: LexiconUpsertRequest) -> dict[str, Any]:
    """통합 사전 항목을 추가/갱신하고, 필요 시 피드백 로그 기록 및 현재 세션 자막·TTS 즉시 반영을 수행합니다."""
    import server as srv

    try:
        entry = srv.lexicon_repo.upsert_entry(
            source_lang=req.source_lang,
            target_lang=req.target_lang,
            source_term=req.source_term,
            subtitle_target=req.subtitle_target,
            tts_target=req.tts_target,
            avoid_variants=parse_avoid_variants(req.avoid_variants),
            scope=req.scope,
            domain_tag=req.domain_tag,
            media_identity=req.media_identity,
            priority=req.priority,
            enabled=req.enabled,
            note=req.note,
            created_from=req.created_from,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if (
        req.feedback_source_sentence
        or req.feedback_before_subtitle
        or req.feedback_after_subtitle
        or req.feedback_before_tts
    ):
        srv.lexicon_repo.record_feedback(
            source_lang=entry.source_lang,
            target_lang=entry.target_lang,
            source_term=entry.source_term,
            source_sentence=req.feedback_source_sentence,
            before_subtitle=req.feedback_before_subtitle,
            after_subtitle=req.feedback_after_subtitle or entry.subtitle_target,
            before_tts=req.feedback_before_tts,
            after_tts=entry.effective_tts_target,
            translator_model=req.feedback_translator_model,
            tts_engine=req.feedback_tts_engine,
        )

    applied = _apply_lexicon_side_effects(srv, req.apply_to_session_id)
    return {
        "ok": True,
        "item": entry.to_dict(),
        "total": srv.lexicon_repo.count_entries(enabled_only=False),
        "enabled_total": srv.lexicon_repo.count_entries(enabled_only=True),
        "applied": applied,
    }


@router.patch("/api/lexicon/{entry_id}")
def update_lexicon_endpoint(entry_id: int, req: LexiconUpdateRequest) -> dict[str, Any]:
    """기존 통합 사전 항목을 수정(활성/비활성 토글 포함)합니다."""
    import server as srv

    try:
        updated = srv.lexicon_repo.update_entry(
            entry_id,
            source_lang=req.source_lang,
            target_lang=req.target_lang,
            source_term=req.source_term,
            subtitle_target=req.subtitle_target,
            tts_target=req.tts_target,
            avoid_variants=parse_avoid_variants(req.avoid_variants) if req.avoid_variants is not None else None,
            scope=req.scope,
            domain_tag=req.domain_tag,
            media_identity=req.media_identity,
            priority=req.priority,
            enabled=req.enabled,
            note=req.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="사전 항목을 찾을 수 없습니다.")

    applied = _apply_lexicon_side_effects(srv, req.apply_to_session_id)
    return {
        "ok": True,
        "item": updated.to_dict(),
        "total": srv.lexicon_repo.count_entries(enabled_only=False),
        "enabled_total": srv.lexicon_repo.count_entries(enabled_only=True),
        "applied": applied,
    }


@router.delete("/api/lexicon/{entry_id}")
def delete_lexicon_endpoint(
    entry_id: int,
    apply_to_session_id: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    """통합 사전 항목을 삭제합니다."""
    import server as srv

    deleted = srv.lexicon_repo.delete_entry(entry_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="삭제할 사전 항목을 찾을 수 없습니다.")
    _apply_lexicon_side_effects(srv, apply_to_session_id)
    return {
        "ok": True,
        "total": srv.lexicon_repo.count_entries(enabled_only=False),
        "enabled_total": srv.lexicon_repo.count_entries(enabled_only=True),
    }


def _resolve_session_segments(
    srv: Any,
    session_id: Optional[str],
    fallback_segments: Optional[list[dict[str, Any]]] = None,
) -> Optional[list[Any]]:
    if session_id:
        sess = srv.player_manager.get_session(session_id)
        if sess is not None and hasattr(sess, "_segments"):
            try:
                with sess._cond:
                    return list(sess._segments)
            except Exception:
                return list(getattr(sess, "_segments", []) or [])
    if fallback_segments:
        return list(fallback_segments)
    return None


@router.post("/api/lexicon/preview")
def preview_lexicon_endpoint(req: LexiconPreviewRequest) -> dict[str, Any]:
    """현재 사전(및 입력 중인 초안)을 문장에 적용한 자막 표기·TTS 발음 변환 결과와 세션 영향도를 반환합니다."""
    import server as srv

    session_segments = _resolve_session_segments(srv, req.session_id, req.segments)
    return srv.lexicon_service.preview_transform(
        source_text=req.source_text,
        translated_text=req.translated_text,
        source_lang=req.source_lang,
        target_lang=req.target_lang,
        media_identity=req.media_identity,
        draft_entry=req.draft_entry,
        session_segments=session_segments,
    )


@router.post("/api/lexicon/scan-unhandled")
def scan_unhandled_lexicon_endpoint(req: LexiconScanRequest) -> dict[str, Any]:
    """현재 영상 자막에서 사전에 미등록이고 내장 발음 규칙으로도 처리되지 않은 외래어·고유명사를 스캔합니다."""
    import server as srv

    segs = _resolve_session_segments(srv, req.session_id, req.segments) or []
    items = srv.lexicon_service.scan_unhandled_terms(
        segs,
        source_lang=req.source_lang,
        target_lang=req.target_lang,
        media_identity=req.media_identity,
        max_items=req.limit,
    )
    return {
        "ok": True,
        "items": items,
        "scanned_segments": len(segs),
    }


@router.post("/api/lexicon/suggest-from-edit")
def suggest_lexicon_from_edit_endpoint(req: LexiconSuggestFromEditRequest) -> dict[str, Any]:
    """자막 카드 수정 전/후 diff와 원문을 대조해 원클릭 사전 등록 제안을 생성합니다."""
    import server as srv

    suggestion = srv.lexicon_service.suggest_from_inline_edit(
        source_text=req.source_text,
        before_translated=req.before_translated,
        after_translated=req.after_translated,
        source_lang=req.source_lang,
        target_lang=req.target_lang,
    )
    return {"ok": True, "suggestion": suggestion}


@router.get("/api/lexicon/export")
def export_lexicon_endpoint(include_feedback: bool = Query(default=True)) -> Response:
    """통합 사전 전체와 피드백·통계를 JSON 팩 파일로 내보냅니다."""
    import server as srv

    pack = srv.lexicon_service.export_pack(include_feedback=include_feedback)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    body = json.dumps(pack, ensure_ascii=False, indent=2)
    return Response(
        content=body.encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="snapplayer_lexicon_{stamp}.json"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/api/lexicon/import")
def import_lexicon_endpoint(req: LexiconImportRequest) -> dict[str, Any]:
    """JSON 팩의 사전 항목을 일괄 가져와 병합(upsert)합니다."""
    import server as srv

    try:
        res = srv.lexicon_service.import_pack(req.pack)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    applied = _apply_lexicon_side_effects(srv, req.apply_to_session_id)
    return {
        "ok": True,
        **res,
        "total": srv.lexicon_repo.count_entries(enabled_only=False),
        "enabled_total": srv.lexicon_repo.count_entries(enabled_only=True),
        "applied": applied,
    }
