"""실시간 AI 더빙 TTS 엔진·음성 목록·VRAM 가드 및 클립 합성 라우터."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from api.schemas import TtsCondenseDubRequest, TtsSynthesizeRequest
from core.logger import get_logger
from core.runtime_env import (
    get_gpu_status,
    gpu_tts_activity,
    mark_gpu_tts_requested,
    release_cuda_memory,
)
from core.service.tts_dubbing_service import normalize_tts_text


logger = get_logger("substream.server")
router = APIRouter()

_GPU_TTS_ASYNC_LOCK = asyncio.Lock()


def _ensure_gpu_headroom_for_tts(engine_id: str) -> None:
    """Qwen3 0.6B(GPU) 적재 전 충분한 VRAM 여유(~3.2GB)를 확보하고 부족 시 하이브리드 RAM 오프로드로 전환합니다."""
    import server as srv

    clean_engine = (engine_id or "").strip().lower()
    if clean_engine in ("supertonic", "edge_tts", "edge"):
        if srv.tts_registry.has_gpu_loaded():
            srv.tts_registry.unload_gpu()
        return
    if clean_engine not in ("qwen3", "qwen3_clone"):
        return

    mark_gpu_tts_requested()

    try:
        adapter = srv.tts_registry.get(clean_engine)
    except ValueError:
        return
    if adapter.is_loaded:
        return

    gpu = srv.get_gpu_status(refresh=True)
    if not gpu.cuda_available:
        return

    # 다른 Qwen3 모드(CustomVoice <-> Base)가 적재된 상태면 워커 내부에서 ~2.4GB를 자동 교체 해제함
    swappable_mb = 2400 if srv.tts_registry.has_gpu_loaded() else 0
    if int(gpu.free_vram_mb) + swappable_mb >= 3200:
        return

    if not srv._is_processing_busy():
        logger.info(
            "Qwen3 TTS(%s) VRAM 확보를 위해 유휴 ASR/LLM 모델을 정리합니다 (현재 여유 %d MB).",
            clean_engine,
            gpu.free_vram_mb,
        )
        srv._unload_non_tts_gpu_models()
        gpu = srv.get_gpu_status(refresh=True)
    elif srv.player_manager.reconfigure_translators_for_vram():
        srv.release_cuda_memory()
        gpu = srv.get_gpu_status(refresh=True)

    if int(gpu.free_vram_mb) + swappable_mb < 2700:
        raise HTTPException(
            status_code=503,
            detail=(
                f"GPU VRAM 여유 부족 ({gpu.free_vram_mb}MB) — 자막 생성/번역 작업 중에는 "
                "Supertonic-3(CPU)를 사용하거나 완료 후 Qwen3 0.6B를 선택해주세요."
            ),
        )


def _warmup_tts_with_guard(clean_engine: str) -> dict[str, Any]:
    import server as srv

    with gpu_tts_activity():
        return srv.tts_dubbing_service.warmup(clean_engine)


def _synth_tts_with_guard(**kwargs: Any):
    import server as srv

    with gpu_tts_activity():
        text = str(kwargs.pop("text"))
        return srv.tts_dubbing_service.synthesize_clip(text, **kwargs)


def _resolve_session_speaker_ref(sess: Any, req: TtsSynthesizeRequest) -> Optional[dict[str, Any]]:
    fn = getattr(sess, "get_tts_speaker_reference", None)
    if fn is None:
        return None
    if req.segment_start_sec is not None:
        try:
            sig = inspect.signature(fn)
            if "segment_start_sec" in sig.parameters:
                return fn(
                    req.speaker or "",
                    segment_start_sec=req.segment_start_sec,
                    segment_end_sec=req.segment_end_sec,
                )
        except (TypeError, ValueError):
            pass
    return fn(req.speaker or "")


@router.get("/api/tts/voices")
def list_tts_voices(engine: Optional[str] = Query(default=None)) -> dict[str, Any]:
    """사용 가능한 실시간 TTS 엔진·화자 목록과 인메모리 캐시 상태를 반환합니다."""
    import server as srv

    settings = srv.settings
    from core.service.tts_dubbing_service import get_engine_speed_profile

    eff_engine = engine if engine is not None else settings.default_tts_engine
    try:
        voices = srv.tts_dubbing_service.list_voices(eff_engine)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "engines": srv.tts_dubbing_service.list_engines(),
        "voices": voices,
        "default_engine": settings.default_tts_engine,
        "default_voice": settings.default_tts_voice,
        "default_speed": settings.default_tts_speed,
        "closed_loop_dubbing": bool(getattr(settings, "enable_closed_loop_dubbing", False)),
        "speed_profile": get_engine_speed_profile(
            eff_engine,
            base_speed=settings.default_tts_speed,
            isochronous_mode=bool(getattr(settings, "enable_isochronous_dubbing", False)),
        ),
        "cache": srv.tts_dubbing_service.get_cache_stats(),
    }


@router.post("/api/tts/warmup")
async def warmup_tts_engine(engine: Optional[str] = Query(default=None)) -> dict[str, Any]:
    """TTS 모델을 백그라운드 워커에서 사전 로드합니다."""
    import server as srv

    settings = srv.settings
    clean_engine = (engine or settings.default_tts_engine).strip().lower()
    try:
        if clean_engine in ("qwen3", "qwen3_clone"):
            mark_gpu_tts_requested()
            async with _GPU_TTS_ASYNC_LOCK:
                await asyncio.to_thread(srv._ensure_gpu_headroom_for_tts, clean_engine)
                info = await asyncio.to_thread(srv._warmup_tts_with_guard, clean_engine)
        else:
            await asyncio.to_thread(srv._ensure_gpu_headroom_for_tts, clean_engine)
            info = await asyncio.to_thread(srv.tts_dubbing_service.warmup, clean_engine)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"TTS 모델 로드 실패: {exc}") from exc
    return {"ok": True, **info}


@router.post("/api/tts/synthesize")
async def synthesize_tts_clip(req: TtsSynthesizeRequest, request: Request) -> Response:
    """단일 자막 문장을 한국어 더빙 WAV(PCM16)로 즉시 합성해 반환합니다."""
    import server as srv

    settings = srv.settings
    clean_engine = (req.engine or settings.default_tts_engine).strip().lower()
    ref_audio_path: Optional[str] = None
    ref_text = ""
    ref_cache_key = ""

    sess = srv.player_manager.get_session(req.session_id) if req.session_id else None
    session_pronunciations = srv.tts_pronunciation_resolver.get_session_map(req.session_id)
    media_id = str(getattr(getattr(sess, "options", None), "video_path", "") or "") if sess is not None else ""
    src_lang = str(getattr(sess, "detected_language", "") or getattr(getattr(sess, "options", None), "source_lang", "auto") or "auto") if sess is not None else "auto"
    lexicon_pronunciations = (
        srv.lexicon_service.build_tts_pronunciation_map(
            target_lang=req.lang,
            source_lang=src_lang,
            media_identity=media_id,
        )
        if hasattr(srv, "lexicon_service") and srv.lexicon_service is not None
        else {}
    )
    # 사용자 통합 사전(Lexicon) 발음이 세션 자동 추론 발음보다 항상 최우선 적용됨
    custom_pronunciations = dict(session_pronunciations or {})
    if lexicon_pronunciations:
        custom_pronunciations.update(lexicon_pronunciations)
    if (req.lang or "ko").strip().lower().startswith("ko") and sess is not None:
        preview_norm = normalize_tts_text(
            req.text,
            lang=req.lang,
            custom_pronunciations=custom_pronunciations,
        )
        srv.tts_pronunciation_resolver.maybe_enqueue_unknown_tokens(
            req.session_id,
            preview_norm,
            session=sess,
        )

    if clean_engine in ("qwen3_clone", "indextts2", "indextts", "indextts25") and sess is not None:
        ref_info = await asyncio.to_thread(srv._resolve_session_speaker_ref, sess, req)
        if ref_info is not None:
            ref_audio_path = str(ref_info.get("path") or "") or None
            ref_text = str(ref_info.get("text") or "")
            ref_cache_key = str(ref_info.get("cache_key") or ref_audio_path or "")

    eff_target_dur = req.target_duration_sec
    if eff_target_dur is None and req.segment_start_sec is not None and req.segment_end_sec is not None:
        span = float(req.segment_end_sec) - float(req.segment_start_sec)
        if span >= 0.45:
            eff_target_dur = round(span, 3)
    if req.isochronous_mode is not None:
        eff_iso = bool(req.isochronous_mode)
    elif sess is not None:
        eff_iso = bool(getattr(sess, "_isochronous_enabled", getattr(settings, "enable_isochronous_dubbing", False)))
    else:
        eff_iso = bool(getattr(settings, "enable_isochronous_dubbing", False))

    try:
        if clean_engine in ("qwen3", "qwen3_clone"):
            mark_gpu_tts_requested()
            async with _GPU_TTS_ASYNC_LOCK:
                if await request.is_disconnected():
                    return Response(status_code=204)
                await asyncio.to_thread(srv._ensure_gpu_headroom_for_tts, clean_engine)
                if await request.is_disconnected():
                    return Response(status_code=204)
                clip = await asyncio.to_thread(
                    srv._synth_tts_with_guard,
                    text=req.text,
                    engine_id=clean_engine,
                    voice_id=req.voice_id,
                    lang=req.lang,
                    speed=req.speed,
                    steps=req.steps,
                    max_duration_sec=req.max_duration_sec,
                    target_duration_sec=eff_target_dur,
                    isochronous_mode=eff_iso,
                    ref_audio_path=ref_audio_path,
                    ref_text=ref_text,
                    ref_cache_key=ref_cache_key,
                    speaker_gender=req.speaker_gender or "",
                    instruct=req.instruct,
                    emotion_prompt=req.emotion_prompt,
                    emotion_alpha=req.emotion_alpha,
                    custom_pronunciations=custom_pronunciations,
                )
        else:
            await asyncio.to_thread(srv._ensure_gpu_headroom_for_tts, clean_engine)
            clip = await asyncio.to_thread(
                srv.tts_dubbing_service.synthesize_clip,
                req.text,
                engine_id=clean_engine,
                voice_id=req.voice_id,
                lang=req.lang,
                speed=req.speed,
                steps=req.steps,
                max_duration_sec=req.max_duration_sec,
                target_duration_sec=eff_target_dur,
                isochronous_mode=eff_iso,
                ref_audio_path=ref_audio_path,
                ref_text=ref_text,
                ref_cache_key=ref_cache_key,
                speaker_gender=req.speaker_gender or "",
                instruct=req.instruct,
                emotion_prompt=req.emotion_prompt,
                emotion_alpha=req.emotion_alpha,
                custom_pronunciations=custom_pronunciations,
            )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"TTS 합성 실패: {exc}") from exc

    if clip is None:
        return Response(status_code=204)

    raw_dur = (
        clip.raw_duration_sec
        if getattr(clip, "raw_duration_sec", 0.0) > 0.0
        else clip.duration_sec
    )
    synth_ms = max(0.0, float(getattr(clip, "synth_elapsed_ms", 0.0) or 0.0))
    return Response(
        content=clip.wav_bytes,
        media_type="audio/wav",
        headers={
            "Cache-Control": "no-store",
            "X-Substream-TTS-Duration": f"{clip.duration_sec:.3f}",
            "X-Substream-TTS-Raw-Duration": f"{raw_dur:.3f}",
            "X-Substream-TTS-Speed": f"{clip.applied_speed:.2f}",
            "X-Substream-TTS-Cache": "hit" if clip.cached else "miss",
            "X-Substream-TTS-Isochronous": "1" if clip.isochronous_applied else "0",
            "X-Substream-TTS-Synth-Ms": f"{synth_ms:.1f}",
            "X-Substream-TTS-Effective-Cap": f"{getattr(clip, 'effective_speed_cap', 1.58):.3f}",
        },
    )


@router.post("/api/tts/condense-dub")
async def condense_dubbing_text_endpoint(req: TtsCondenseDubRequest) -> dict[str, Any]:
    """원시 TTS 길이가 배정 슬롯을 크게 초과(>=1.35x)할 때 검증된 간결 더빙 대사 1회 대안을 생성합니다."""
    import server as srv
    from core.domain.models import PipelineOptions
    from core.service.translation_helper import condense_dubbing_candidate

    sess = srv.player_manager.get_session(req.session_id) if req.session_id else None
    cur_gen = getattr(sess, "generation_id", None) if sess is not None else None
    if sess is not None and req.generation_id is not None and cur_gen != req.generation_id:
        return {
            "ok": True,
            "accepted": False,
            "dub_text": req.current_text,
            "reason": "stale_generation",
            "risks": [],
            "generation_id": cur_gen,
        }

    src_lang = (
        str(getattr(sess, "detected_language", "") or req.source_lang or "en").strip()
        if sess is not None
        else (req.source_lang or "en")
    )
    glossary = sess._effective_glossary() if sess is not None else ""
    expected_reg = req.expected_register
    if expected_reg is None and sess is not None and hasattr(sess, "_register_tracker"):
        expected_reg = getattr(sess._register_tracker, "locked_register", None) or getattr(
            sess._register_tracker, "preferred_register", None
        )
        if expected_reg == "auto":
            expected_reg = None

    if sess is not None:
        p_opts = PipelineOptions(
            video_path=sess.options.video_path,
            source_lang=src_lang,
            target_lang=req.target_lang,
            translator_backend=sess.options.translator_backend,
            translator_model=sess.options.translator_model,
        )
        translator = srv.player_manager._translator_registry.get_translator(p_opts)
    else:
        p_opts = PipelineOptions(
            video_path=srv.settings.output_dir,
            source_lang=src_lang,
            target_lang=req.target_lang,
            translator_backend=srv.settings.default_translator,
            translator_model=srv.settings.default_local_llm_model,
        )
        translator = srv.shared_translator_registry.get_translator(p_opts)

    tr_id = getattr(translator, "translator_id", "")
    if tr_id == "passthrough" or (tr_id == "llm_local" and not getattr(translator, "is_loaded", False)):
        return {
            "ok": True,
            "accepted": False,
            "dub_text": req.current_text,
            "reason": "translator_unavailable",
            "risks": [],
            "generation_id": cur_gen,
        }

    outcome = await asyncio.to_thread(
        condense_dubbing_candidate,
        source_text=req.source_text,
        current_text=req.current_text,
        slot_budget_sec=req.slot_budget_sec,
        raw_duration_sec=req.raw_duration_sec,
        translator=translator,
        source_lang=src_lang,
        target_lang=req.target_lang,
        glossary=glossary,
        expected_register=expected_reg,
    )
    if sess is not None and req.generation_id is not None and getattr(sess, "generation_id", None) != req.generation_id:
        return {
            "ok": True,
            "accepted": False,
            "dub_text": req.current_text,
            "reason": "stale_generation",
            "risks": [],
            "generation_id": getattr(sess, "generation_id", None),
        }
    return {
        "ok": True,
        "generation_id": cur_gen,
        **outcome,
    }


@router.post("/api/tts/cache/clear")
def clear_tts_cache() -> dict[str, Any]:
    """인메모리 TTS 더빙 오디오 캐시를 비웁니다."""
    import server as srv

    cleared = srv.tts_dubbing_service.clear_cache()
    return {"ok": True, **cleared}
