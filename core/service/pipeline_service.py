"""자막 추출 및 한국어 번역 파이프라인 오케스트레이터 서비스.

음성 추출(FFmpeg) -> 음성 인식 스트리밍(faster-whisper/WhisperJAV) -> 환각 필터링 ->
문맥 기반/오프라인 배치 번역(캐시 적용) -> 자막 후처리 -> 다중 포맷(.srt/.smi/.ass/.vtt/.json)
출력을 하나의 일관된 서비스로 조율합니다.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from dataclasses import replace

from config import ASR_PRESETS, AppSettings
from core.domain.interfaces import (
    AudioExtractorInterface,
    TranslationCacheRepositoryInterface,
    TranslatorInterface,
)
from core.domain.models import (
    AsrSegment,
    AsrWord,
    JobStage,
    PipelineOptions,
    PipelineResult,
    ProgressEvent,
    SavedSessionState,
    SubtitleSegment,
)
from core.infra.asr.language_detector import (
    ChunkLanguageLockTracker,
    get_shared_language_detector,
    is_auto_asr_routing_eligible,
    probe_initial_asr_route,
)
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.asr.segment_coalescer import coalesce_asr_segments, coalesce_if_fragmented
from core.infra.asr.speaker_diarizer import OnlineSpeakerClusterer
from core.infra.ffmpeg_audio import FfmpegAudioExtractor
from core.infra.media.youtube_resolver import sanitize_media_title
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.subtitle.extractor import (
    ExtractedSubtitles,
    extract_embedded_subtitle_segments,
    extract_local_subtitle_segments,
    slice_asr_segments,
    slice_subtitle_segments,
)
from core.infra.subtitle.postprocessor import (
    is_hallucinated_text,
    is_low_confidence_filler,
    RepeatedSpeechFilter,
    normalize_repetitions,
    postprocess_subtitle_segments,
)
from core.infra.subtitle.muxer import mux_segments_into_video
from core.infra.subtitle.portable_backup import save_substream_backup, build_portable_quality_signature
from core.infra.subtitle.source_profile import build_subtitle_input_profile
from core.infra.subtitle.writers import get_subtitle_writer
from core.infra.translation.glossary_extractor import extract_topic_guidance_with_translator
from core.infra.translation.register_consistency import (
    SpeakerRegisterTracker,
    format_bilingual_context_entry,
)
from core.infra.translation.register_policy import decide_auto_register_from_media
from core.infra.translation.registry import TranslatorRegistry
from core.service.translation_helper import (
    resolve_effective_target_lang,
    translate_chunk_with_cache,
    translation_cache_identity,
)
from core.infra.translation.scheduling import BATCH
from core.logger import get_logger
from core.runtime_env import get_gpu_status


logger = get_logger("substream.service.pipeline")


class JobCancelledError(RuntimeError):
    """사용자 취소 요청 시 발생하는 예외."""


class PipelineService:
    """영상에서 한국어 자막(.smi, .srt 등)을 생성하는 핵심 애플리케이션 서비스."""

    def __init__(
        self,
        settings: AppSettings,
        *,
        audio_extractor: Optional[AudioExtractorInterface] = None,
        asr_registry: Optional[AsrEngineRegistry] = None,
        translator_registry: Optional[TranslatorRegistry] = None,
        cache_repo: Optional[TranslationCacheRepositoryInterface] = None,
    ) -> None:
        self._settings = settings
        self._audio = audio_extractor or FfmpegAudioExtractor(
            ffmpeg_bin=settings.ffmpeg_bin,
            ffprobe_bin=settings.ffprobe_bin,
        )
        self._asr_registry = asr_registry or AsrEngineRegistry(
            models_cache_dir=settings.resolve_path(settings.models_cache_dir),
            whisperjav_bin=settings.whisperjav_bin,
        )
        self._translator_registry = translator_registry or TranslatorRegistry(settings)
        self._cache = cache_repo or SqliteTranslationCache(
            settings.resolve_path(settings.cache_db_path)
        )

    def _emit(
        self,
        callback: Optional[Callable[[ProgressEvent], None]],
        *,
        job_id: str,
        stage: JobStage,
        percent: float,
        message: str,
        detected_language: Optional[str] = None,
        segment: Optional[SubtitleSegment] = None,
        asr_segment: Optional[AsrSegment] = None,
    ) -> None:
        if callback is None:
            return
        gpu = get_gpu_status()
        event = ProgressEvent(
            job_id=job_id,
            stage=stage,
            percent=percent,
            message=message,
            detected_language=detected_language,
            segment=segment,
            asr_segment=asr_segment,
            gpu_used_vram_mb=gpu.used_vram_mb,
            gpu_total_vram_mb=gpu.total_vram_mb,
        )
        callback(event)

    def _translate_chunk_with_cache(
        self,
        asr_chunk: list[AsrSegment],
        translator: TranslatorInterface,
        *,
        source_lang: str,
        target_lang: str,
        model_cache_key: str,
        use_cache: bool,
        context_before: list[str],
        context_after: Optional[list[str]] = None,
        max_line_chars: int = 22,
        glossary: str = "",
        explicit_glossary: Optional[str] = None,
        reflection_pass: bool = False,
        selective_reflection: bool = False,
        register_tracker: Optional[SpeakerRegisterTracker] = None,
        video_title: str = "",
        topic_premise: str = "",
        dynamic_word_senses: Sequence[str] = (),
    ) -> list[SubtitleSegment]:
        """캐시를 우선 조회한 뒤 미스된 대사만 번역기에 전달합니다."""
        return translate_chunk_with_cache(
            asr_chunk,
            translator,
            self._cache,
            source_lang=source_lang,
            target_lang=target_lang,
            model_cache_key=model_cache_key,
            use_cache=use_cache,
            context_before=context_before,
            context_after=context_after,
            max_line_chars=max_line_chars,
            glossary=glossary,
            explicit_glossary=explicit_glossary,
            reflection_pass=reflection_pass,
            selective_reflection=selective_reflection,
            register_tracker=register_tracker,
            video_title=video_title,
            topic_premise=topic_premise,
            dynamic_word_senses=dynamic_word_senses,
            merge_clause_pairs=True,
            work_priority=BATCH,
            allow_unresolved_fallback=True,
        )

    def _try_extract_existing_subtitles(
        self,
        options: PipelineOptions,
        *,
        job_id: str = "",
        on_event: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> Optional[ExtractedSubtitles]:
        """기존 자막 우선 옵션, 외부 SMI/한국어 자막, 또는 하드섭 OCR 옵션 시 추출합니다."""
        try:
            if options.subtitle_extractor is not None:
                if not options.prefer_existing_subtitles:
                    return None
                extracted = options.subtitle_extractor()
            else:
                def _ocr_cb(pct: float, msg: str) -> None:
                    if on_event is not None and job_id:
                        self._emit(
                            on_event,
                            job_id=job_id,
                            stage=JobStage.TRANSCRIBING,
                            percent=min(20.0, 2.0 + (pct / 100.0) * 18.0),
                            message=msg,
                        )

                extracted = extract_local_subtitle_segments(
                    options.video_path.resolve(),
                    source_lang=options.source_lang,
                    target_lang=options.target_lang,
                    prefer_existing_subtitles=options.prefer_existing_subtitles,
                    prefer_hardsub_ocr=bool(getattr(options, "prefer_hardsub_ocr", False)),
                    hardsub_band=str(getattr(options, "hardsub_band", "auto") or "auto"),
                    ffmpeg_bin=self._settings.ffmpeg_bin,
                    ffprobe_bin=self._settings.ffprobe_bin,
                    ocr_progress_callback=_ocr_cb,
                )
        except Exception as exc:
            logger.warning("기존 자막 추출 중 오류 발생(ASR 폴백): %s", exc)
            return None

        if extracted is None or not extracted.segments:
            return None

        if extracted.already_translated and extracted.pretranslated_segments:
            pre_segs = list(extracted.pretranslated_segments)
            if options.start_sec or (options.duration_sec and options.duration_sec > 0):
                pre_segs = slice_subtitle_segments(
                    pre_segs,
                    start_sec=options.start_sec,
                    duration_sec=options.duration_sec,
                )
            if not pre_segs:
                return None
            asr_segs = [
                AsrSegment(
                    index=s.index,
                    start_sec=s.start_sec,
                    end_sec=s.end_sec,
                    text=s.source_text,
                    language=extracted.language,
                )
                for s in pre_segs
            ]
            return ExtractedSubtitles(
                segments=asr_segs,
                language=extracted.language,
                source_label=extracted.source_label,
                is_auto=extracted.is_auto,
                already_translated=True,
                pretranslated_segments=pre_segs,
                available_languages=extracted.available_languages,
                created_sidecar_paths=getattr(extracted, "created_sidecar_paths", ()),
            )

        segs = extracted.segments
        if options.start_sec or (options.duration_sec and options.duration_sec > 0):
            segs = slice_asr_segments(
                segs,
                start_sec=options.start_sec,
                duration_sec=options.duration_sec,
            )
        if not segs:
            return None
        segs = coalesce_if_fragmented(segs, is_auto=bool(extracted.is_auto))
        return ExtractedSubtitles(
            segments=segs,
            language=extracted.language,
            source_label=extracted.source_label,
            is_auto=extracted.is_auto,
            available_languages=extracted.available_languages,
            created_sidecar_paths=getattr(extracted, "created_sidecar_paths", ()),
        )

    def _translate_asr_segments_in_batches(
        self,
        segments: list[AsrSegment],
        *,
        options: PipelineOptions,
        active_job_id: str,
        detected_language: str,
        translator: TranslatorInterface,
        translator_model_key: str,
        context_history: list[str],
        translated_segments: list[SubtitleSegment],
        on_event: Optional[Callable[[ProgressEvent], None]],
        check_cancelled: Callable[[], None],
        pct_start: float = 72.0,
        pct_span: float = 18.0,
    ) -> None:
        """ASR 또는 기존 자막 세그먼트를 배치 단위로 번역해 진행 이벤트를 발행합니다."""
        batch_size = max(1, options.translate_batch_size)
        total = max(1, len(segments))
        reg_tracker = SpeakerRegisterTracker(
            preferred_register=getattr(options, "preferred_register", "auto") or "auto"
        )
        video_title = str(getattr(options, "media_context", None) or getattr(options, "media_title", "") or "")
        eff_target_lang = resolve_effective_target_lang(
            detected_language,
            options.target_lang,
            getattr(options, "korean_target_lang", "ko"),
        )
        if (
            (getattr(options, "preferred_register", "auto") or "auto").strip().lower() == "auto"
            and (eff_target_lang or "ko").strip().lower().startswith(("ko", "ja"))
            and segments
        ):
            reg_decision = decide_auto_register_from_media(
                segments,
                source_lang=detected_language or options.source_lang or "en",
                media_title=str(getattr(options, "media_title", "") or options.video_path.stem or ""),
                media_context=str(getattr(options, "media_context", "") or ""),
                sample_source="reference_subtitles",
            )
            reg_tracker.apply_auto_decision(reg_decision)
            logger.info(
                "일괄 작업 자동 말투 확정: %s (polite=%.2f, casual=%.2f, lock=%s)",
                reg_decision.reason,
                reg_decision.polite_score,
                reg_decision.casual_score,
                reg_decision.lock_session,
            )
        eff_glossary = options.glossary
        topic_premise = ""
        dynamic_word_senses: list[str] = []
        if (
            bool(getattr(options, "auto_glossary", True))
            and getattr(translator, "translator_id", "") != "passthrough"
            and callable(getattr(translator, "complete_chat", None))
            and len(segments) >= 5
            and (detected_language or "").split("-")[0].strip().lower()
            != (eff_target_lang or "").split("-")[0].strip().lower()
        ):
            sample_txt = "\n".join(s.text.strip() for s in segments[:20] if s.text.strip())
            if len(sample_txt) >= 120:
                try:
                    guidance, merged_glossary, added_terms = extract_topic_guidance_with_translator(
                        translator,
                        sample_text=sample_txt,
                        title=video_title,
                        media_context=str(getattr(options, "media_context", "") or ""),
                        source_lang=detected_language or "en",
                        target_lang=eff_target_lang or "ko",
                        existing_glossary=eff_glossary or "",
                        max_glossary=10,
                    )
                    topic_premise = guidance.topic_premise
                    dynamic_word_senses = list(guidance.word_senses)
                    if added_terms:
                        eff_glossary = merged_glossary
                except Exception as exc:
                    logger.debug("일괄 작업 자동 용어집·주제 가이드 추출 생략: %s", exc)

        use_selective = (
            not bool(options.reflection_pass)
            and bool(getattr(options, "selective_reflection", True))
        )
        for start_idx in range(0, len(segments), batch_size):
            check_cancelled()
            end_idx = start_idx + batch_size
            chunk = segments[start_idx:end_idx]
            batch_sub = self._translate_chunk_with_cache(
                chunk,
                translator,
                source_lang=detected_language,
                target_lang=eff_target_lang,
                model_cache_key=translator_model_key,
                use_cache=options.use_translation_cache,
                context_before=context_history,
                context_after=[seg.text for seg in segments[end_idx : end_idx + 2]],
                max_line_chars=options.max_line_chars,
                glossary=eff_glossary,
                explicit_glossary=options.glossary,
                reflection_pass=options.reflection_pass,
                selective_reflection=use_selective,
                register_tracker=reg_tracker,
                video_title=video_title,
                topic_premise=topic_premise,
                dynamic_word_senses=dynamic_word_senses,
            )
            pct = pct_start + ((start_idx + len(chunk)) / total) * pct_span
            for sub in batch_sub:
                translated_segments.append(sub)
                ctx_entry = format_bilingual_context_entry(
                    sub.source_text, sub.translated_text, getattr(sub, "speaker", "")
                )
                if ctx_entry:
                    context_history.append(ctx_entry)
                self._emit(
                    on_event,
                    job_id=active_job_id,
                    stage=JobStage.TRANSLATING,
                    percent=pct,
                    message=f"번역 진행 중 ({len(translated_segments)}/{len(segments)})",
                    detected_language=detected_language,
                    segment=sub,
                )

    def run(
        self,
        options: PipelineOptions,
        *,
        job_id: Optional[str] = None,
        on_event: Optional[Callable[[ProgressEvent], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> PipelineResult:
        """전체 자막 생성 및 번역 파이프라인을 실행합니다."""
        started_at = time.perf_counter()
        active_job_id = job_id or uuid.uuid4().hex[:12]

        def check_cancelled() -> None:
            if cancel_check is not None and cancel_check():
                raise JobCancelledError("사용자가 작업을 중단했습니다.")

        media_source: str | Path = (
            options.audio_source_url if options.audio_source_url else options.video_path.resolve()
        )
        display_name = options.media_title or options.video_path.name
        self._emit(
            on_event,
            job_id=active_job_id,
            stage=JobStage.PROBING,
            percent=2.0,
            message=f"미디어 메타데이터 분석 중: {display_name}",
        )
        media_info = self._audio.probe(media_source)
        if (
            not media_info.has_audio
            and not options.prefer_existing_subtitles
            and not getattr(options, "prefer_hardsub_ocr", False)
        ):
            raise RuntimeError(f"영상에 오디오 트랙이 없습니다: {display_name}")

        check_cancelled()

        translated_segments: list[SubtitleSegment] = []
        hallucination_dropped = 0
        _src_opt = str(options.source_lang or "auto").strip().lower()
        detected_lang_holder = ["ja" if _src_opt in ("", "auto") else _src_opt]
        translator_model_key = translation_cache_identity(options, self._settings)
        context_history: list[str] = []
        asr_skipped = False
        subtitle_source_label = ""

        extracted_subs = self._try_extract_existing_subtitles(
            options,
            job_id=active_job_id,
            on_event=on_event,
        )
        if extracted_subs is not None:
            asr_skipped = True
            subtitle_source_label = extracted_subs.source_label
            detected_lang_holder[0] = extracted_subs.language
            if extracted_subs.already_translated and extracted_subs.pretranslated_segments:
                self._emit(
                    on_event,
                    job_id=active_job_id,
                    stage=JobStage.TRANSLATING,
                    percent=90.0,
                    message=(
                        f"한국어 기존 자막 감지({subtitle_source_label}) · "
                        f"ASR 및 번역 없이 {len(extracted_subs.pretranslated_segments)}문장 즉시 출력"
                    ),
                    detected_language=detected_lang_holder[0],
                )
                for sub in extracted_subs.pretranslated_segments:
                    translated_segments.append(sub)
                    self._emit(
                        on_event,
                        job_id=active_job_id,
                        stage=JobStage.TRANSLATING,
                        percent=90.0,
                        message=f"기존 한국어 자막 로드 ({sub.index}/{len(extracted_subs.pretranslated_segments)})",
                        segment=sub,
                        detected_language=detected_lang_holder[0],
                    )
            else:
                self._emit(
                    on_event,
                    job_id=active_job_id,
                    stage=JobStage.LOADING_TRANSLATOR,
                    percent=20.0,
                    message=(
                        f"기존 자막 감지({subtitle_source_label}) · "
                        f"ASR 스킵 후 {len(extracted_subs.segments)}문장 즉시 번역 시작"
                    ),
                    detected_language=detected_lang_holder[0],
                )
                translator = self._translator_registry.get_translator(options)
                self._translate_asr_segments_in_batches(
                    extracted_subs.segments,
                    options=options,
                    active_job_id=active_job_id,
                    detected_language=detected_lang_holder[0],
                    translator=translator,
                    translator_model_key=translator_model_key,
                    context_history=context_history,
                    translated_segments=translated_segments,
                    on_event=on_event,
                    check_cancelled=check_cancelled,
                    pct_start=25.0,
                    pct_span=65.0,
                )
        else:
            if not media_info.has_audio:
                raise RuntimeError(f"영상에 오디오 트랙이 없습니다: {display_name}")
            if options.prefer_existing_subtitles:
                self._emit(
                    on_event,
                    job_id=active_job_id,
                    stage=JobStage.EXTRACTING_AUDIO,
                    percent=4.0,
                    message="사용 가능한 기존 자막 트랙이 없어 GPU 음성인식(ASR)으로 진행합니다.",
                )

            # 오디오 추출 단계
            preset = ASR_PRESETS.get(options.asr_preset, ASR_PRESETS["accurate_v3"])
            audio_filter = preset.get("audio_filter") if options.apply_audio_filter else None
            temp_wav = self._settings.resolve_path(self._settings.temp_dir) / f"{active_job_id}.wav"

            if options.asr_backend == "whisperjav_cli" and not options.audio_source_url:
                audio_input = options.video_path.resolve()
                self._emit(
                    on_event,
                    job_id=active_job_id,
                    stage=JobStage.EXTRACTING_AUDIO,
                    percent=8.0,
                    message="WhisperJAV CLI 모드: 원본 미디어 직접 전달",
                )
            else:
                self._emit(
                    on_event,
                    job_id=active_job_id,
                    stage=JobStage.EXTRACTING_AUDIO,
                    percent=6.0,
                    message="FFmpeg 16kHz 모노 오디오 추출 및 노이즈 필터링 중...",
                )
                audio_input = self._audio.extract_wav(
                    media_source,
                    temp_wav,
                    sample_rate=16000,
                    audio_filter=audio_filter,
                    start_sec=options.start_sec,
                    duration_sec=options.duration_sec,
                )

            check_cancelled()

            # 자동 스마트 모드(source_lang=auto + accurate_v3) 시 ASR 적재 전 무스왑 초반 언어 판별
            asr_run_options = options
            if is_auto_asr_routing_eligible(options):
                decision = probe_initial_asr_route(
                    options,
                    wav_path=audio_input if isinstance(audio_input, Path) else None,
                    settings=self._settings,
                    lid_detector_getter=get_shared_language_detector,
                )
                if decision is not None:
                    detected_lang_holder[0] = decision.detected_language
                    asr_run_options = replace(
                        options,
                        asr_backend=decision.asr_backend,
                        asr_preset=decision.asr_preset,
                        source_lang=decision.detected_language,
                    )
                    logger.info(
                        "PipelineService %s: 초반 언어 인지(%s · %s) → %s (%s) 자동 선택",
                        active_job_id,
                        decision.detected_language,
                        decision.detail,
                        decision.asr_preset,
                        decision.asr_backend,
                    )
                    self._emit(
                        on_event,
                        job_id=active_job_id,
                        stage=JobStage.LOADING_ASR,
                        percent=11.0,
                        message=(
                            f"언어 자동 인지 ({decision.detected_language} · {decision.detail}) "
                            f"→ {decision.preset_label} 자동 선택"
                        ),
                        detected_language=decision.detected_language,
                    )

            # ASR 엔진 로드 및 스트리밍 인식
            asr_engine = self._asr_registry.get_engine(asr_run_options.asr_backend)
            self._emit(
                on_event,
                job_id=active_job_id,
                stage=JobStage.LOADING_ASR,
                percent=12.0,
                message=f"ASR 엔진 준비 중 ({asr_run_options.asr_backend} / {asr_run_options.asr_preset})...",
            )

            batch_lang_tracker = ChunkLanguageLockTracker(
                locked_language=detected_lang_holder[0] if detected_lang_holder[0] not in ("", "auto", "mixed") else None
            )
            pending_asr_lang: Optional[tuple[str, float]] = None
            batch_lang_committed = (_src_opt == "mixed") or batch_lang_tracker.is_locked
            emitted_seg_count = 0
            emitted_speech_chars = 0

            def handle_lang(lang: str, prob: float) -> None:
                nonlocal pending_asr_lang
                if _src_opt == "mixed":
                    return
                clean = (lang or "").strip().lower()
                if not clean or clean in ("auto", "mixed"):
                    return
                pending_asr_lang = (clean, float(prob or 0.0))

            def _commit_batch_detected_lang() -> None:
                nonlocal batch_lang_committed
                if batch_lang_committed or pending_asr_lang is None:
                    return
                raw_l, raw_p = pending_asr_lang
                outcome = batch_lang_tracker.record_chunk_result(
                    raw_l,
                    raw_p,
                    emitted_segments=emitted_seg_count,
                    speech_chars=emitted_speech_chars,
                )
                if not outcome.accepted:
                    return
                batch_lang_committed = True
                detected_lang_holder[0] = outcome.language
                self._emit(
                    on_event,
                    job_id=active_job_id,
                    stage=JobStage.TRANSCRIBING,
                    percent=15.0,
                    message=f"언어 감지 완료: {outcome.language} (신뢰도 {outcome.probability * 100:.1f}%)",
                    detected_language=outcome.language,
                )

            # VRAM 동시 상주가 가능한 경우 번역기를 미리 준비해 실시간 마이크로 배치 번역 수행
            streaming_translate = not options.unload_asr_before_translate
            translator: Optional[TranslatorInterface] = None
            if streaming_translate:
                translator = self._translator_registry.get_translator(options)

            raw_asr_segments: list[AsrSegment] = []
            pending_batch: list[AsrSegment] = []

            total_target_sec = (
                options.duration_sec
                if options.duration_sec and options.duration_sec > 0
                else max(media_info.duration_sec, 1.0)
            )
            time_offset = float(options.start_sec or 0.0)
            stream_reg_tracker = SpeakerRegisterTracker(
                preferred_register=getattr(options, "preferred_register", "auto") or "auto"
            )
            stream_video_title = str(
                getattr(options, "media_context", None)
                or getattr(options, "media_title", "")
                or getattr(media_info, "title", "")
                or ""
            )

            repeat_filter = RepeatedSpeechFilter()
            speaker_clusterer: Optional[OnlineSpeakerClusterer] = (
                OnlineSpeakerClusterer(
                    models_cache_dir=self._settings.resolve_path(self._settings.models_cache_dir),
                    enable_neural_embedding=getattr(self._settings, "enable_speaker_embedding_onnx", True),
                    enable_gender=True,
                    speaker_mode=getattr(options, "speaker_diarization_mode", "gender_fixed"),
                )
                if options.enable_speaker_diarization
                else None
            )

            try:
                for seg in asr_engine.transcribe_stream(
                    audio_input,
                    asr_run_options,
                    on_detected_language=handle_lang,
                    cancel_check=cancel_check,
                ):
                    check_cancelled()

                    # 환각/반복 필터링
                    text = seg.text.strip()
                    if options.enable_hallucination_filter:
                        seg_dur = max(0.0, float(seg.end_sec) - float(seg.start_sec))
                        if is_hallucinated_text(text) or is_low_confidence_filler(
                            text, seg.avg_logprob, seg.no_speech_prob, duration_sec=seg_dur
                        ):
                            hallucination_dropped += 1
                            continue
                        text = normalize_repetitions(text)
                        if repeat_filter.is_duplicate(text, seg):
                            hallucination_dropped += 1
                            continue

                    emitted_seg_count += 1
                    emitted_speech_chars += len(text)
                    _commit_batch_detected_lang()

                    speaker_label = ""
                    speaker_gender = ""
                    speaker_voice_id = ""
                    if speaker_clusterer is not None:
                        spk_prof = speaker_clusterer.assign_profile_from_wav_slice(
                            audio_input,
                            local_start_sec=float(seg.start_sec),
                            local_end_sec=float(seg.end_sec),
                        )
                        speaker_label = spk_prof.speaker
                        speaker_gender = spk_prof.gender
                        speaker_voice_id = spk_prof.voice_id

                    adjusted_seg = AsrSegment(
                        index=len(raw_asr_segments) + 1,
                        start_sec=seg.start_sec + time_offset,
                        end_sec=seg.end_sec + time_offset,
                        text=text,
                        language=seg.language or detected_lang_holder[0],
                        avg_logprob=seg.avg_logprob,
                        no_speech_prob=seg.no_speech_prob,
                        words=[
                            AsrWord(
                                word.text,
                                word.start_sec + time_offset,
                                word.end_sec + time_offset,
                                word.probability,
                            )
                            for word in seg.words
                        ],
                        speaker=speaker_label,
                        speaker_gender=speaker_gender,
                        voice_id=speaker_voice_id,
                        speech_onset_sec=(
                            seg.speech_onset_sec + time_offset if seg.speech_onset_sec is not None else None
                        ),
                    )
                    raw_asr_segments.append(adjusted_seg)

                    asr_ratio = min(1.0, max(0.0, seg.end_sec / total_target_sec))
                    pct = 15.0 + asr_ratio * (65.0 if streaming_translate else 55.0)
                    self._emit(
                        on_event,
                        job_id=active_job_id,
                        stage=JobStage.TRANSCRIBING,
                        percent=pct,
                        message=f"음성 인식 중 ({len(raw_asr_segments)}개 대사 추출)",
                        detected_language=detected_lang_holder[0],
                        asr_segment=adjusted_seg,
                    )

                    if streaming_translate and translator is not None:
                        pending_batch.append(adjusted_seg)
                        if len(pending_batch) >= max(1, options.translate_batch_size):
                            coalesced_batch = coalesce_asr_segments(pending_batch)
                            stream_tgt_lang = resolve_effective_target_lang(
                                detected_lang_holder[0],
                                options.target_lang,
                                getattr(options, "korean_target_lang", "ko"),
                            )
                            if (
                                stream_reg_tracker.auto_decision is None
                                and (getattr(options, "preferred_register", "auto") or "auto").strip().lower() == "auto"
                                and (stream_tgt_lang or "ko").strip().lower().startswith("ko")
                            ):
                                ref_segs: Sequence[Any] = coalesced_batch
                                ref_src = "first_asr_chunk"
                                ref_fn = getattr(options, "reference_subtitle_extractor", None)
                                if callable(ref_fn):
                                    try:
                                        ext_ref = ref_fn()
                                        if ext_ref is not None and len(getattr(ext_ref, "segments", ()) or ()) >= 4:
                                            ref_segs = ext_ref.segments
                                            ref_src = "reference_subtitles"
                                    except Exception:
                                        pass
                                s_dec = decide_auto_register_from_media(
                                    ref_segs,
                                    source_lang=detected_lang_holder[0] or options.source_lang or "en",
                                    media_title=str(getattr(options, "media_title", "") or options.video_path.stem or ""),
                                    media_context=str(getattr(options, "media_context", "") or ""),
                                    sample_source=ref_src,
                                )
                                stream_reg_tracker.apply_auto_decision(s_dec)
                            batch_sub = self._translate_chunk_with_cache(
                                coalesced_batch,
                                translator,
                                source_lang=detected_lang_holder[0],
                                target_lang=stream_tgt_lang,
                                model_cache_key=translator_model_key,
                                use_cache=options.use_translation_cache,
                                context_before=context_history,
                                max_line_chars=options.max_line_chars,
                                glossary=options.glossary,
                                reflection_pass=options.reflection_pass,
                                selective_reflection=(
                                    not bool(options.reflection_pass)
                                    and bool(getattr(options, "selective_reflection", True))
                                ),
                                register_tracker=stream_reg_tracker,
                                video_title=stream_video_title,
                            )
                            for sub in batch_sub:
                                translated_segments.append(sub)
                                ctx_entry = format_bilingual_context_entry(
                                    sub.source_text, sub.translated_text, getattr(sub, "speaker", "")
                                )
                                if ctx_entry:
                                    context_history.append(ctx_entry)
                                self._emit(
                                    on_event,
                                    job_id=active_job_id,
                                    stage=JobStage.TRANSLATING,
                                    percent=pct,
                                    message=f"실시간 번역 중 ({len(translated_segments)}개 완료)",
                                    detected_language=detected_lang_holder[0],
                                    segment=sub,
                                )
                            pending_batch.clear()

                # 남은 배치 처리 또는 저VRAM 순차 번역 처리
                if streaming_translate and translator is not None and pending_batch:
                    coalesced_tail = coalesce_asr_segments(pending_batch)
                    batch_sub = self._translate_chunk_with_cache(
                        coalesced_tail,
                        translator,
                        source_lang=detected_lang_holder[0],
                        target_lang=resolve_effective_target_lang(
                            detected_lang_holder[0],
                            options.target_lang,
                            getattr(options, "korean_target_lang", "ko"),
                        ),
                        model_cache_key=translator_model_key,
                        use_cache=options.use_translation_cache,
                        context_before=context_history,
                        max_line_chars=options.max_line_chars,
                        glossary=options.glossary,
                        reflection_pass=options.reflection_pass,
                        selective_reflection=(
                            not bool(options.reflection_pass)
                            and bool(getattr(options, "selective_reflection", True))
                        ),
                        register_tracker=stream_reg_tracker,
                        video_title=stream_video_title,
                    )
                    for sub in batch_sub:
                        translated_segments.append(sub)
                        self._emit(
                            on_event,
                            job_id=active_job_id,
                            stage=JobStage.TRANSLATING,
                            percent=85.0,
                            message=f"잔여 번역 마무리 중 ({len(translated_segments)}개 완료)",
                            detected_language=detected_lang_holder[0],
                            segment=sub,
                        )
                    pending_batch.clear()

                elif not streaming_translate and raw_asr_segments:
                    asr_engine.unload()
                    self._emit(
                        on_event,
                        job_id=active_job_id,
                        stage=JobStage.LOADING_TRANSLATOR,
                        percent=72.0,
                        message="번역 모델 로드 및 한국어 번역 시작...",
                        detected_language=detected_lang_holder[0],
                    )
                    translator = self._translator_registry.get_translator(options)
                    coalesced_all = coalesce_asr_segments(raw_asr_segments)
                    self._translate_asr_segments_in_batches(
                        coalesced_all,
                        options=options,
                        active_job_id=active_job_id,
                        detected_language=detected_lang_holder[0],
                        translator=translator,
                        translator_model_key=translator_model_key,
                        context_history=context_history,
                        translated_segments=translated_segments,
                        on_event=on_event,
                        check_cancelled=check_cancelled,
                        pct_start=72.0,
                        pct_span=18.0,
                    )
            finally:
                if temp_wav.exists():
                    try:
                        temp_wav.unlink()
                    except OSError:
                        pass

        check_cancelled()

        # 후처리 (겹침 보정, 줄바꿈 정돈)
        self._emit(
            on_event,
            job_id=active_job_id,
            stage=JobStage.POSTPROCESSING,
            percent=93.0,
            message="자막 타임스탬프 정렬 및 한국어 줄바꿈 최적화 중...",
            detected_language=detected_lang_holder[0],
        )
        final_segments = postprocess_subtitle_segments(
            translated_segments,
            max_line_chars=options.max_line_chars,
        )

        # 파일 출력 (.srt, .smi, .ass, .vtt, .json)
        self._emit(
            on_event,
            job_id=active_job_id,
            stage=JobStage.WRITING_SUBTITLES,
            percent=97.0,
            message="자막 파일(.srt, .smi 등) 저장 중...",
            detected_language=detected_lang_holder[0],
        )

        stem = (
            sanitize_media_title(options.media_title, fallback=options.video_path.stem)
            if options.media_title
            else options.video_path.stem
        )
        source_identity = options.source_url or str(options.video_path.resolve())
        source_hash_16 = hashlib.sha256(source_identity.strip().lower().encode("utf-8")).hexdigest()[:16]
        source_hash = source_hash_16[:8]

        def _dir_conflicts_with_other_source(candidate_dir: Path) -> bool:
            if not candidate_dir.is_dir():
                return False
            backup_candidate = candidate_dir / f"{stem}.substream.json"
            if backup_candidate.is_file():
                try:
                    raw_meta = json.loads(backup_candidate.read_text(encoding="utf-8"))
                    media_meta = raw_meta.get("media") or {}
                    prev_hash = str(media_meta.get("source_hash") or "").strip()
                    if not prev_hash or prev_hash != source_hash_16:
                        return True
                except Exception:
                    return True
            for fmt in options.output_formats:
                clean_fmt = fmt.lower().strip()
                if (candidate_dir / f"{stem}.{clean_fmt}").exists() and not backup_candidate.is_file():
                    return True
            return False

        if options.output_dir is not None:
            requested_out_dir = options.output_dir.resolve()
            is_same_as_video_dir = (not options.source_url) and requested_out_dir == options.video_path.resolve().parent
            if not is_same_as_video_dir and _dir_conflicts_with_other_source(requested_out_dir):
                out_dir = requested_out_dir / f"{stem}_{source_hash}"
            else:
                out_dir = requested_out_dir
        else:
            base_out_dir = self._settings.resolve_path(self._settings.output_dir)
            candidate_dir = base_out_dir / stem
            if _dir_conflicts_with_other_source(candidate_dir):
                out_dir = base_out_dir / f"{stem}_{source_hash}"
            else:
                out_dir = candidate_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        output_files: dict[str, Path] = {}

        include_speaker = bool(getattr(options, "include_speaker_labels", False))
        for fmt in options.output_formats:
            clean_fmt = fmt.lower().strip()
            writer = get_subtitle_writer(clean_fmt)
            target_path = out_dir / f"{stem}.{clean_fmt}"
            writer.write(
                final_segments,
                target_path,
                bilingual=options.bilingual,
                title=stem,
                include_speaker=include_speaker,
            )
            output_files[clean_fmt] = target_path

        if extracted_subs is not None and "smi" in output_files:
            for tmp_sidecar in getattr(extracted_subs, "created_sidecar_paths", ()) or ():
                try:
                    Path(tmp_sidecar).unlink(missing_ok=True)
                except OSError:
                    pass

        if final_segments:
            try:
                backup_name = (
                    f"{options.video_path.stem}.substream.json"
                    if not options.source_url and options.output_dir is not None and options.output_dir.resolve() == options.video_path.resolve().parent
                    else f"{stem}.substream.json"
                )
                save_substream_backup(
                    out_dir / backup_name,
                    SavedSessionState(
                        state_key="",
                        video_path=options.source_url or str(options.video_path.resolve()),
                        duration_sec=float(media_info.duration_sec or 0.0),
                        playback_sec=0.0,
                        detected_language=detected_lang_holder[0],
                        source_lang=options.source_lang,
                        target_lang=resolve_effective_target_lang(
                            detected_lang_holder[0],
                            options.target_lang,
                            getattr(options, "korean_target_lang", "ko"),
                        ),
                        intervals=[(0.0, float(media_info.duration_sec or 0.0))],
                        segments=final_segments,
                        is_completed=True,
                        media_title=stem,
                    ),
                    glossary=options.glossary,
                    speaker_diarization_mode=options.speaker_diarization_mode,
                    quality_signature=build_portable_quality_signature(options, self._settings),
                    subtitle_input_profile=build_subtitle_input_profile(options),
                    video_filename=options.video_path.name if not options.source_url else None,
                )
            except Exception:
                pass

        if options.mux_video and final_segments:
            self._emit(
                on_event,
                job_id=active_job_id,
                stage=JobStage.WRITING_SUBTITLES,
                percent=99.0,
                message="영상+자막 무손실 병합(.mp4/.mkv) 진행 중...",
                detected_language=detected_lang_holder[0],
            )
            mux_src = (
                Path(options.mux_source_resolver()).resolve()
                if options.mux_source_resolver is not None
                else options.video_path.resolve()
            )
            mux_res = mux_segments_into_video(
                mux_src,
                final_segments,
                out_dir,
                stem=stem,
                existing_srt_path=output_files.get("srt"),
                ffmpeg_bin=self._settings.ffmpeg_bin,
                container=options.mux_container,
                subtitle_lang=options.target_lang,
                bilingual=options.bilingual,
                subtitle_title=f"SubStream AI ({options.target_lang})",
                include_speaker=include_speaker,
            )
            output_files["muxed"] = mux_res.output_path

        elapsed = round(time.perf_counter() - started_at, 2)
        self._emit(
            on_event,
            job_id=active_job_id,
            stage=JobStage.COMPLETED,
            percent=100.0,
            message=f"완료! 총 {len(final_segments)}개 자막 생성 ({elapsed:.1f}초 소요)",
            detected_language=detected_lang_holder[0],
        )

        return PipelineResult(
            job_id=active_job_id,
            media_info=media_info,
            detected_language=detected_lang_holder[0],
            segments=final_segments,
            output_files=output_files,
            elapsed_sec=elapsed,
            stats={
                "segment_count": len(final_segments),
                "hallucination_dropped": hallucination_dropped,
                "asr_skipped": asr_skipped,
                "subtitle_source": subtitle_source_label,
                "speed_ratio": round(media_info.duration_sec / max(elapsed, 0.1), 2),
            },
        )
