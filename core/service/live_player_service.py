"""Phase 2: 스킵 우선 선점(Preemption) + 상황 적응형 스마트 배치 실시간 자막 플레이어 서비스."""

from __future__ import annotations

import re
import shutil
import tempfile
import threading
import time
import uuid
import wave
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Any, Callable, Optional, Sequence, Union

from config import ASR_PRESETS, AppSettings
from core.domain.interfaces import (
    AudioExtractorInterface,
    SessionStateRepositoryInterface,
    TranslationCacheRepositoryInterface,
)
from core.domain.adaptive_policy import (
    LIFECYCLE_PAUSED,
    LIFECYCLE_PLAYING,
    LIFECYCLE_SEEKING,
    LIFECYCLE_STARTUP,
    STATE_NORMAL,
    AdaptiveDegradationController,
    AdaptivePolicyDecision,
)
from core.domain.models import (
    AsrSegment,
    AsrWord,
    LivePlayerOptions,
    LiveSessionStatus,
    MediaInfo,
    PipelineOptions,
    SavedSessionState,
    SubtitleSegment,
)
from core.domain.runtime_metrics import (
    LatencyWindowStats,
    ProductionRateTracker,
    StageTelemetryInput,
    build_runtime_telemetry_snapshot,
    compute_buffer_seconds,
    contiguous_ready_until,
    estimate_depletion_seconds,
)
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter
from core.infra.asr.language_detector import (
    AsrRouteDecision,
    ChunkLanguageLockTracker,
    get_shared_language_detector,
    is_auto_asr_routing_eligible,
    probe_initial_asr_route,
    resolve_auto_asr_route,
)
from core.infra.asr.parakeet_adapter import ParakeetOnnxAsrAdapter
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.asr.japanese_reference import (
    resolve_application,
    resolve_sugar,
    select_application_references,
    select_sato_references,
)
from core.infra.asr.segment_coalescer import (
    coalesce_asr_segments,
    has_unfinished_english_quantity,
    coalesce_if_fragmented,
    is_stitch_orphan_segment,
    normalize_stage_cue_key,
    trim_batch_leading_overlap_against_prev,
)
from core.infra.asr.speaker_diarizer import OnlineSpeakerClusterer
from core.infra.asr.speaker_gender_classifier import get_shared_speaker_embedder
from core.infra.asr.vad_segmenter import (
    EN_DANGLING_TAIL_WORDS,
    compute_chunk_speech_profile,
    detect_speech_onset_in_profile,
    ends_with_sentence_punct,
    is_standalone_short_utterance,
    load_wav_mono_16k,
    snap_chunk_wav_to_tail_silence,
)
from core.infra.ffmpeg_audio import FfmpegAudioExtractor
from core.infra.media.youtube_resolver import sanitize_media_title
from core.infra.repository.session_state_repo import (
    SqliteSessionStateRepository,
    build_live_state_key,
)
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.subtitle.extractor import (
    ExtractedSubtitles,
    extract_embedded_subtitle_segments,
    extract_local_subtitle_segments,
    extract_sidecar_subtitle_segments,
    parse_subtitle_file_to_extracted,
)
from core.infra.subtitle.postprocessor import (
    is_hallucinated_text,
    is_low_confidence_filler,
    RepeatedSpeechFilter,
    normalize_repetitions,
    wrap_korean_subtitle,
)
from core.infra.subtitle.muxer import mux_segments_into_video
from core.infra.subtitle.portable_backup import (
    build_portable_quality_signature,
    find_backup_json_path,
    load_substream_backup,
    save_substream_backup,
    target_backup_json_path,
)
from core.infra.subtitle.writers import get_subtitle_writer
from core.infra.translation.glossary_extractor import (
    extract_glossary_with_translator,
    extract_topic_guidance_with_translator,
    merge_glossary_text,
    select_glossary_for_source,
)
from core.infra.translation.domain_context import format_topic_context_block
from core.infra.translation.term_ledger import SessionTermLedger
from core.infra.translation.prompt_utils import (
    TranslationResponseError,
    build_asr_line_hints,
    clean_translation_response,
    has_cross_line_translation_overlap,
    normalize_glossary,
    sanitize_translated_subtitle_text,
)
from core.infra.translation.quality_gate import (
    detect_translation_quality_risks,
    select_best_translation_candidate,
)
from core.infra.translation.register_consistency import (
    SpeakerRegisterTracker,
    format_bilingual_context_entry,
)
from core.infra.translation.register_policy import decide_auto_register_from_media
from core.infra.translation.short_utterance_bypass import lookup_short_utterance_translation
from core.infra.translation.terminology_ko import (
    correct_korean_translation_calques,
    extract_custom_glossary_keys,
)
from core.infra.translation.script_bleed_ko import (
    has_foreign_script_bleed,
    sanitize_korean_mixed_script_bleed,
)
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
from core.infra.translation.registry import TranslatorRegistry
from core.infra.translation.scheduling import BACKGROUND, WorkCancelled
from core.logger import get_logger
from core.runtime_env import (
    get_gpu_status,
    get_system_ram_mb,
    is_gpu_tts_busy,
    is_gpu_tts_preferred,
    is_urgent_vocal_sep_busy,
    release_cuda_memory,
    wait_while_gpu_tts_busy,
    wait_while_urgent_vocal_sep_busy,
)
from core.service.live.chunk_word_boundary import ChunkWordBoundaryCoordinator
from core.service.live.manager import LivePlayerManager
from core.service.live.overlap_merger import (
    _analyze_overlap_duplicate,
    _dup_tokens_and_compact,
    _has_corrupted_spaceless_korean,
    merge_candidate_segments,
    shift_segments_by_offset,
)
from core.service.live.scheduler import (
    AdaptiveBatchScheduler,
    IntervalTracker,
    _AudioPrefetcher,
    _BatchPolicy,
    _ChunkPlan,
)
from core.service.live.speaker_manager import (
    LiveSpeakerCoordinator,
    analyze_wav_dialogue_quality,
    is_dialogue_ref_text,
    is_non_dialogue_sound_cue,
    read_wav_pcm_float32,
    score_tts_ref_candidate,
    segment_is_non_dialogue_cue,
)
from core.service.live.state_persistence import LiveStatePersistence
from core.service.translation_helper import (
    _condense_overbudget_translations,
    _supports_kwarg,
    is_same_language_passthrough,
    repair_korean_bleed_candidate,
    resolve_effective_target_lang,
    translate_chunk_with_cache,
    translation_cache_identity,
)


logger = get_logger("substream.service.live_player")


def _infer_subtitle_source_kind(source_label: str, *, explicit_custom: bool = False) -> str:
    lbl = str(source_label or "")
    if explicit_custom or "자막 파일" in lbl:
        return "uploaded_subtitle"
    if "하드섭" in lbl or "OCR" in lbl:
        return "hardsub_ocr"
    if "유튜브" in lbl:
        return "youtube"
    if "내장 자막" in lbl:
        return "embedded"
    if "외부" in lbl or "사이드카" in lbl:
        return "sidecar"
    if "음성인식" in lbl:
        return "asr"
    return "existing"


class LivePlayerSession:
    """단일 영상의 실시간 스트리밍·선행 버퍼링·스킵 선점 워커 세션."""

    def __init__(
        self,
        session_id: str,
        options: LivePlayerOptions,
        settings: AppSettings,
        audio_extractor: AudioExtractorInterface,
        asr_registry: AsrEngineRegistry,
        translator_registry: TranslatorRegistry,
        cache_repo: TranslationCacheRepositoryInterface,
        state_repo: Optional[SessionStateRepositoryInterface] = None,
        preloaded_retranslate_subtitles: Optional[ExtractedSubtitles] = None,
        preloaded_source_kind: str = "",
        preloaded_source_label: str = "",
        preloaded_restore_state: Optional[SavedSessionState] = None,
        domain_memory_service: Optional[Any] = None,
    ) -> None:
        self.session_id = session_id
        self.options = options
        self._settings = settings
        self._audio = audio_extractor
        self._asr_registry = asr_registry
        self._translator_registry = translator_registry
        self._cache = cache_repo
        self._state_repo = state_repo
        self._domain_memory = domain_memory_service
        self._domain_memory_matched: bool = False
        self._domain_memory_prewarmed_key: str = ""
        self._state_key = build_live_state_key(options, settings) if state_repo is not None else ""

        self._cond = threading.Condition()
        self.status: LiveSessionStatus = LiveSessionStatus.IDLE
        self.duration_sec: float = max(0.0, float(options.media_duration_sec or 0.0))
        self.playback_sec: float = max(0.0, float(options.start_sec))
        self.playback_rate: float = 1.0
        self.is_paused: bool = False
        self.generation_id: int = 1
        self.stop_flag: bool = False
        _init_src_norm = str(options.source_lang or "auto").strip().lower()
        self.detected_language: str = "auto" if _init_src_norm in ("", "auto") else _init_src_norm
        self._locked_source_lang: Optional[str] = (
            None if _init_src_norm in ("", "auto", "mixed") else options.source_lang
        )
        self._lang_lock_tracker = ChunkLanguageLockTracker(locked_language=self._locked_source_lang)
        self._active_asr_backend: str = options.asr_backend
        self._active_asr_engine: Optional[tuple[str, Any]] = None
        self._active_asr_preset: str = options.asr_preset
        _init_preset_meta = ASR_PRESETS.get(options.asr_preset, {})
        self._active_asr_label: str = str(
            _init_preset_meta.get("short_label")
            or _init_preset_meta.get("label")
            or options.asr_preset
            or "ASR"
        ).strip()
        self._lang_detect_source: str = ""
        self._lang_detect_detail: str = ""
        self._auto_route_resolved: bool = not is_auto_asr_routing_eligible(options)
        self.error: Optional[str] = None
        self.current_chunk: Optional[tuple[float, float]] = None
        self.restored_from_save: bool = False
        self.saved_compressed_bytes: int = 0
        self._preloaded_completed: bool = False
        self.subtitle_source_kind: str = str(preloaded_source_kind or "").strip()
        self.subtitle_source_label: str = str(preloaded_source_label or "").strip()
        self.audio_mode: str = str(getattr(options, "audio_mode", "") or "").strip()

        self._intervals = IntervalTracker()
        self._asr_intervals = IntervalTracker()
        self._asr_rate_tracker = ProductionRateTracker()
        self._translation_rate_tracker = ProductionRateTracker()
        self._asr_latency = LatencyWindowStats()
        self._translate_latency = LatencyWindowStats()
        self._queue_wait_latency = LatencyWindowStats()
        self._tts_ready_until_sec: Optional[float] = None
        self._tts_buffer_sec: Optional[float] = None
        self._tts_production_rate: Optional[float] = None
        self._tts_active: bool = False
        opt_adaptive = getattr(options, "enable_adaptive_degradation", None)
        self._adaptive_enabled: bool = (
            bool(opt_adaptive)
            if opt_adaptive is not None
            else bool(getattr(settings, "enable_adaptive_degradation", True))
        )
        opt_closed_loop = getattr(options, "enable_closed_loop_dubbing", None)
        self._closed_loop_enabled: bool = (
            bool(opt_closed_loop)
            if opt_closed_loop is not None
            else bool(getattr(settings, "enable_closed_loop_dubbing", True))
        )
        opt_iso = getattr(options, "enable_isochronous_dubbing", None)
        self._isochronous_enabled: bool = (
            bool(opt_iso)
            if opt_iso is not None
            else bool(getattr(settings, "enable_isochronous_dubbing", True))
        )
        self._adaptive_controller = AdaptiveDegradationController()
        self._startup_entered_mono: Optional[float] = None
        self._deferred_low_risk_reflection_count: int = 0
        self._batch_scheduler = AdaptiveBatchScheduler(options.batch_schedule)
        self._segments: list[SubtitleSegment] = []
        self._next_seg_id: int = 1
        self._context_history: list[str] = []
        self._subscribers: list[Queue[Optional[dict[str, Any]]]] = []
        self._worker: Optional[threading.Thread] = None
        self._epoch_first_chunk: bool = True
        self._epoch_chunk_index: int = 0
        self._last_planned_end: Optional[float] = None
        self._word_boundary = ChunkWordBoundaryCoordinator()
        self._force_single_stream_asr: bool = False
        self._consecutive_translation_failures: int = 0
        self._has_successful_translation: bool = False
        self._speaker_coord = LiveSpeakerCoordinator(
            self,
            embedder_getter=lambda: get_shared_speaker_embedder(),
        )
        self._persistence = LiveStatePersistence(self)
        self._speaker_clusterer: Optional[OnlineSpeakerClusterer] = (
            self._build_speaker_clusterer() if options.enable_speaker_diarization else None
        )
        self._prefetcher = _AudioPrefetcher(audio_extractor)
        self._tier2_queue: Queue[
            Optional[tuple[int, list[SubtitleSegment], list[str], Any, str, str, str]]
        ] = Queue(maxsize=8)
        self._tier2_worker: Optional[threading.Thread] = None
        self._warmup_thread: Optional[threading.Thread] = None
        self._warmup_lock = threading.Lock()
        self._speaker_backfill_thread: Optional[threading.Thread] = None
        self._auto_glossary_thread: Optional[threading.Thread] = None
        self._auto_glossary_text: str = ""
        self._auto_glossary_hotwords: str = ""
        self._topic_premise: str = ""
        self._dynamic_word_senses: list[str] = []
        self._auto_glossary_epoch: int = -1
        self._auto_glossary_mid_epoch: int = -1
        self._term_ledger = SessionTermLedger()
        self._auto_glossary_lock = threading.Lock()
        self._visual_context_thread: Optional[threading.Thread] = None
        self._visual_context_terms: list[str] = []
        self._visual_context_glossary: list[str] = []
        self._visual_context_summary: str = ""
        self._visual_context_started: bool = False
        self._persistence_enabled: bool = True
        self._persistence_disabled_reason: str = ""
        self._user_edited_indices: set[int] = set()
        self._segment_edit_seq: dict[int, int] = {}
        self._has_user_edits: bool = False
        self._register_tracker = SpeakerRegisterTracker(
            preferred_register=getattr(options, "preferred_register", "auto") or "auto"
        )
        self._auto_register_probed: bool = False
        self._sato_references: tuple[AsrSegment, ...] = ()
        self._application_references: tuple[AsrSegment, ...] = ()
        self._retranslate_subtitles: Optional[ExtractedSubtitles] = preloaded_retranslate_subtitles
        self._speaker_refs: dict[str, dict[str, Any]] = {}
        self._speaker_cluster_refs: dict[str, list[dict[str, Any]]] = {}
        self._speaker_cluster_seq: int = 0
        self._speaker_ref_lock = threading.Lock()
        self._backup_revision: int = 0
        self._last_saved_backup_sig: Optional[tuple[Any, ...]] = None
        self._last_persist_monotonic: float = 0.0
        self.backup_file_path: Optional[Path] = None
        self._auto_saved_sidecar_paths: set[Path] = set()
        self._last_edit_revs: dict[int, int] = {}
        if preloaded_restore_state is not None:
            self._apply_restored_snapshot_in_memory(preloaded_restore_state)
        else:
            self._restore_saved_state()
        if self._locked_source_lang:
            self._lang_lock_tracker.force_lock(self._locked_source_lang)
        self.prewarm_from_domain_memory()

    def prewarm_from_domain_memory(self, sample_lines: Sequence[str] = ()) -> bool:
        """유사 과거 영상에서 검증된 주제·다의어·핵심 용어를 Chunk 0 전에 즉시(~0.5ms) 예열합니다."""
        dm = getattr(self, "_domain_memory", None)
        if dm is None:
            return False
        src_lang = self.detected_language
        if not src_lang or src_lang in ("auto", "mixed"):
            src_lang = str(getattr(self.options, "media_language_hint", "") or "").strip().lower()
        tgt_lang = self._effective_target_lang(src_lang)
        if not src_lang or src_lang in ("auto", "mixed") or not tgt_lang:
            return False
        key = f"{src_lang}|{tgt_lang}|{bool(sample_lines)}"
        if self._domain_memory_prewarmed_key == key and self._domain_memory_matched:
            return True
        self._domain_memory_prewarmed_key = key
        try:
            match = dm.lookup_similar(
                title=str(getattr(self.options, "media_title", "") or ""),
                media_context=str(getattr(self.options, "media_context", "") or ""),
                sample_lines=sample_lines,
                source_lang=src_lang,
                target_lang=tgt_lang,
            )
        except Exception as exc:
            logger.debug("유사 영상 도메인 메모리 조회 생략: %s", exc)
            return False
        if match is None:
            return False

        with self._auto_glossary_lock:
            if not self._topic_premise and match.topic_premise:
                self._topic_premise = match.topic_premise
            if match.word_senses:
                self._dynamic_word_senses = list(
                    dict.fromkeys([*self._dynamic_word_senses, *match.word_senses])
                )[:14]
            if match.glossary_entries:
                merged_gl, _ = merge_glossary_text(
                    self._auto_glossary_text,
                    list(match.glossary_entries),
                    max_entries=24,
                )
                self._auto_glossary_text = merged_gl
            if match.hotwords:
                ex_hw = [h.strip() for h in self._auto_glossary_hotwords.split(",") if h.strip()]
                self._auto_glossary_hotwords = ", ".join(list(dict.fromkeys([*ex_hw, *match.hotwords]))[:10])
            self._domain_memory_matched = True
        logger.info(
            "유사 영상 스마트 지식 예열 적용 (%s · 유사도 %.2f · %s): 다의어 %d개, 용어 %d개",
            self.session_id,
            match.similarity,
            ", ".join(match.matched_titles[:2]) or match.domain_id or "domain",
            len(match.word_senses),
            len(match.glossary_entries),
        )
        return True

    def _ensure_auto_register_resolved(
        self,
        *,
        reference_segments: Optional[Sequence[Any]] = None,
        fallback_segments: Optional[Sequence[Any]] = None,
        source_lang: Optional[str] = None,
        sample_source: str = "reference_subtitles",
    ) -> None:
        """자동 말투(`auto`) 모드일 때 참고 자막·발화 밀도·메타데이터로 세션 말투를 1회 사전 확정합니다."""
        pref = str(getattr(self.options, "preferred_register", "auto") or "auto").strip().lower()
        if pref in ("polite", "casual"):
            return
        with self._cond:
            if self._register_tracker.auto_decision is not None:
                return
            already_probed = self._auto_register_probed
            eff_src = str(source_lang or self.detected_language or self.options.source_lang or "en")
            eff_tgt = self._effective_target_lang(eff_src)
        if not (eff_tgt or "ko").strip().lower().startswith(("ko", "ja")):
            return

        chosen_segs: list[Any] = list(reference_segments or ())
        chosen_source = sample_source

        if not chosen_segs and not already_probed:
            with self._cond:
                self._auto_register_probed = True
            ref_fn = getattr(self.options, "reference_subtitle_extractor", None)
            if callable(ref_fn):
                try:
                    extracted_ref = ref_fn()
                    if extracted_ref is not None and getattr(extracted_ref, "segments", None):
                        if eff_src.startswith("ja") and not getattr(extracted_ref, "already_translated", False):
                            self._sato_references = select_sato_references(extracted_ref.segments)
                            self._application_references = select_application_references(extracted_ref.segments)
                        if len(extracted_ref.segments) >= 4:
                            chosen_segs = list(extracted_ref.segments)
                            chosen_source = "reference_subtitles"
                except Exception as exc:
                    logger.debug("자동 말투 참고 유튜브 자막 조회 생략: %s", exc)
            elif self.options.video_path.is_file():
                has_sidecar = any(
                    self.options.video_path.with_suffix(ext).is_file()
                    for ext in (".srt", ".vtt", ".smi", ".ass", ".ssa")
                )
                if has_sidecar:
                    try:
                        extracted_local = extract_local_subtitle_segments(
                            self.options.video_path,
                            source_lang=self.options.source_lang,
                            target_lang=eff_tgt,
                            prefer_existing_subtitles=True,
                            prefer_hardsub_ocr=False,
                            ignore_sidecar=False,
                            ffmpeg_bin=self._settings.ffmpeg_bin,
                            ffprobe_bin=self._settings.ffprobe_bin,
                        )
                        if extracted_local is not None and getattr(extracted_local, "segments", None):
                            if len(extracted_local.segments) >= 4:
                                chosen_segs = list(extracted_local.segments)
                                chosen_source = "reference_subtitles"
                    except Exception as exc:
                        logger.debug("자동 말투 참고 로컬 자막 조회 생략: %s", exc)

        if not chosen_segs and fallback_segments:
            chosen_segs = list(fallback_segments)
            chosen_source = "first_asr_chunk"
        elif not chosen_segs:
            chosen_source = "metadata_only"

        decision = decide_auto_register_from_media(
            chosen_segs,
            source_lang=eff_src,
            media_title=str(getattr(self.options, "media_title", "") or self.options.video_path.stem or ""),
            media_context=str(getattr(self.options, "media_context", "") or ""),
            sample_source=chosen_source,
        )
        with self._cond:
            if self._register_tracker.auto_decision is None:
                self._register_tracker.apply_auto_decision(decision)
                logger.info(
                    "실시간 세션 %s 자동 말투 확정: %s (polite=%.2f, casual=%.2f, lock=%s)",
                    self.session_id,
                    decision.reason,
                    decision.polite_score,
                    decision.casual_score,
                    decision.lock_session,
                )

    def _apply_restored_snapshot_in_memory(self, snap: SavedSessionState) -> None:
        """소스 전환 전 보관해 둔 직전 작업본을 재추론 없이 즉시 복원합니다."""
        with self._cond:
            self.duration_sec = max(0.1, float(snap.duration_sec or self.duration_sec or 0.1))
            _opt_src_norm = str(self.options.source_lang or "").strip().lower()
            if snap.detected_language:
                if _opt_src_norm == "mixed":
                    self.detected_language = "mixed"
                else:
                    self.detected_language = snap.detected_language
                    if self._locked_source_lang is None and snap.detected_language not in ("", "auto", "mixed"):
                        self._locked_source_lang = snap.detected_language
                        self._lang_lock_tracker.force_lock(snap.detected_language)
            for iv_s, iv_e in snap.intervals or []:
                self._intervals.add(iv_s, iv_e)
                self._asr_intervals.add(iv_s, iv_e)
            if not snap.intervals and self.duration_sec > 0 and snap.segments:
                self._intervals.add(0.0, self.duration_sec)
                self._asr_intervals.add(0.0, self.duration_sec)
            self._persistence.restore_segments_locked(snap)
            self.subtitle_source_kind = str(getattr(snap, "subtitle_source_kind", "") or "").strip() or "saved"
            self.subtitle_source_label = (
                str(getattr(snap, "subtitle_source_label", "") or "").strip()
                or "직전 자막 복원"
            )
            if not self.audio_mode:
                self.audio_mode = str(getattr(snap, "audio_mode", "") or "").strip()
            self.restored_from_save = True
            self._preloaded_completed = True
            self.status = LiveSessionStatus.COMPLETED
        self._persist_state(is_completed=True)

    def _recover_translation_batch_error(
        self,
        batch_segs: Sequence[AsrSegment],
        exc: TranslationResponseError,
        *,
        source_lang: str,
        target_lang: str,
        chunk_start: float = 0.0,
        chunk_end: float = 0.0,
    ) -> list[SubtitleSegment]:
        """단일 청크/배치 번역 실패가 전체 실시간 세션을 중단시키지 않도록 원문 폴백으로 격리합니다."""
        with self._cond:
            self._consecutive_translation_failures += 1
            failure_streak = self._consecutive_translation_failures
            has_prior_ok = self._has_successful_translation
            pct = self._compute_lookahead_percent_locked()
        if not has_prior_ok or failure_streak >= 3:
            logger.error(
                "실시간 세션 %s 번역 응답 실패로 중단(선행 성공=%s, 연속 %d회): %s",
                self.session_id,
                has_prior_ok,
                failure_streak,
                exc,
            )
            raise exc
        logger.warning(
            "실시간 세션 %s 배치 번역 응답 오류(연속 %d/3회) — 원문 자막 폴백으로 세션을 유지합니다: %s",
            self.session_id,
            failure_streak,
            exc,
        )
        self._emit_work_progress(
            "translate",
            pct,
            "일부 구간 번역 응답 지연 — 원문 자막으로 우선 표시하고 다음 구간을 계속 진행합니다.",
            chunk_start=chunk_start,
            chunk_end=chunk_end,
        )
        return self._build_source_fallback_segments(
            batch_segs,
            source_lang=source_lang,
            target_lang=target_lang,
            max_line_chars=self.options.max_line_chars,
        )

    @staticmethod
    def _build_source_fallback_segments(
        batch_segs: Sequence[AsrSegment],
        *,
        source_lang: str,
        target_lang: str,
        max_line_chars: int,
    ) -> list[SubtitleSegment]:
        """번역 응답 연속 실패 시 재생 중단을 막기 위해 원문 폴백 자막 세그먼트를 생성합니다."""
        fallback_subs: list[SubtitleSegment] = []
        for seg in batch_segs:
            src_txt = str(getattr(seg, "text", "") or "").strip()
            fallback_txt = wrap_korean_subtitle(
                sanitize_translated_subtitle_text(src_txt) or src_txt,
                max_line_chars=max_line_chars,
                target_lang=target_lang,
            )
            fallback_subs.append(
                SubtitleSegment(
                    index=int(getattr(seg, "index", 0) or 0),
                    start_sec=float(getattr(seg, "start_sec", 0.0) or 0.0),
                    end_sec=float(getattr(seg, "end_sec", 0.0) or 0.0),
                    source_text=src_txt,
                    translated_text=fallback_txt,
                    source_lang=str(getattr(seg, "language", "") or source_lang or ""),
                    target_lang=target_lang,
                    tier="fallback",
                    speaker=str(getattr(seg, "speaker", "") or ""),
                    speaker_gender=str(getattr(seg, "speaker_gender", "") or ""),
                    voice_id=str(getattr(seg, "voice_id", "") or ""),
                    speech_onset_sec=getattr(seg, "speech_onset_sec", None),
                )
            )
        return fallback_subs

    def _effective_target_lang(self, source_lang_hint: Optional[str] = None) -> str:
        """원어(또는 감지 언어)가 한국어일 때 korean_target_lang을 반영한 최종 목표 언어를 반환합니다."""
        src = source_lang_hint or self.detected_language or self.options.source_lang
        return resolve_effective_target_lang(
            src,
            self.options.target_lang,
            getattr(self.options, "korean_target_lang", "ko"),
        )

    def _restore_saved_state(self) -> None:
        """저장된 DB 작업 상태 또는 영상 폴더의 `.substream.json` 백업을 자동 복원합니다."""
        self._persistence.restore_saved_state()

    def disable_persistence(self, *, reason: str = "") -> None:
        """작업 상태 초기화 후 세션 종료 시 이전 상태가 다시 저장되지 않도록 잠급니다."""
        with self._cond:
            self._persistence_enabled = False
            if reason:
                self._persistence_disabled_reason = str(reason)

    def _tts_ref_dir(self) -> Path:
        return self._speaker_coord.tts_ref_dir()

    @staticmethod
    def _score_tts_ref_candidate(dur_sec: float, text: str) -> float:
        return score_tts_ref_candidate(dur_sec, text)

    @staticmethod
    def _is_dialogue_ref_text(source_text: str, translated_text: str = "") -> bool:
        """음성 참조용 대사 문장인지 검사합니다(효과음·화면 자막 *...* 등 제외)."""
        return is_dialogue_ref_text(source_text, translated_text)

    @staticmethod
    def _analyze_wav_dialogue_quality(pcm: Any, sr: int) -> tuple[bool, float, float]:
        """오디오 슬라이스가 BGM 단독이 아닌 실제 발화 대역/변조를 갖는지 평가합니다."""
        return analyze_wav_dialogue_quality(pcm, sr)

    @staticmethod
    def _read_wav_pcm_float32(wav_path: Path) -> tuple[Any, int]:
        return read_wav_pcm_float32(wav_path)

    def _extract_tts_ref_clip(
        self,
        out_wav: Path,
        *,
        start_sec: float,
        duration_sec: float,
    ) -> Optional[Path]:
        return self._speaker_coord.extract_tts_ref_clip(
            out_wav, start_sec=start_sec, duration_sec=duration_sec
        )

    def _extract_ref_audio_profile(self, start_sec: float, end_sec: float) -> tuple[Any, bool, float]:
        return self._speaker_coord.extract_ref_audio_profile(start_sec, end_sec)

    def _extract_ref_embedding(self, start_sec: float, end_sec: float) -> tuple[Any, bool]:
        return self._speaker_coord.extract_ref_embedding(start_sec, end_sec)

    def _maybe_capture_tts_ref_from_wav(
        self,
        *,
        speaker: str,
        wav_path: Path,
        local_start_sec: float,
        local_end_sec: float,
        source_text: str,
    ) -> None:
        self._speaker_coord.maybe_capture_tts_ref_from_wav(
            speaker=speaker,
            wav_path=wav_path,
            local_start_sec=local_start_sec,
            local_end_sec=local_end_sec,
            source_text=source_text,
        )

    @classmethod
    def _is_non_dialogue_sound_cue(cls, source_text: str, translated_text: str = "") -> bool:
        return is_non_dialogue_sound_cue(source_text, translated_text)

    @classmethod
    def _segment_is_non_dialogue_cue(
        cls,
        segs: list[SubtitleSegment],
        req_start: float,
        req_end: float,
    ) -> bool:
        return segment_is_non_dialogue_cue(segs, req_start, req_end)

    def _build_local_cluster_span(
        self,
        *,
        segs: list[SubtitleSegment],
        speaker_key: str,
        raw_spk: str,
        req_start: float,
        req_end: float,
        query_emb: Any,
        req_voice_sub: float = 1.0,
    ) -> Optional[tuple[float, float, str, float, Any]]:
        return self._speaker_coord.build_local_cluster_span(
            segs=segs,
            speaker_key=speaker_key,
            raw_spk=raw_spk,
            req_start=req_start,
            req_end=req_end,
            query_emb=query_emb,
            req_voice_sub=req_voice_sub,
        )

    @staticmethod
    def _touch_cluster_scene(entry: dict[str, Any], req_start: float, req_end: float) -> None:
        LiveSpeakerCoordinator.touch_cluster_scene(entry, req_start, req_end)

    def get_tts_speaker_reference(
        self,
        speaker: str = "",
        *,
        segment_start_sec: Optional[float] = None,
        segment_end_sec: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """Qwen3-TTS 원음 클론용 화자(성문 클러스터) 대표 WAV와 원문 전사를 반환합니다."""
        return self._speaker_coord.get_tts_speaker_reference(
            speaker,
            segment_start_sec=segment_start_sec,
            segment_end_sec=segment_end_sec,
        )

    def get_tts_segment_prosody(
        self,
        speaker: str = "",
        *,
        segment_start_sec: float,
        segment_end_sec: float,
    ) -> Optional[dict[str, Any]]:
        """더빙 구간 원음의 상대 피치·강약 다이내믹·감정 톤 정보를 반환합니다."""
        return self._speaker_coord.get_tts_segment_prosody(
            speaker,
            segment_start_sec=segment_start_sec,
            segment_end_sec=segment_end_sec,
        )

    def _resolve_dub_duration_predictor(self):
        """등시성/폐루프 더빙 활성화 시 Supertonic 1.0x 길이 예측기를 반환합니다."""
        pred = getattr(self, "_dub_duration_predictor", None)
        if pred is not None and (self._closed_loop_enabled or self._isochronous_enabled):
            return pred
        return None

    def _build_saved_state_locked(self, *, is_completed: Optional[bool] = None) -> SavedSessionState:
        return self._persistence.build_saved_state_locked(is_completed=is_completed)

    def _export_portable_backup(
        self,
        *,
        snapshot: Optional[SavedSessionState] = None,
        force: bool = False,
        target_path: Optional[Path] = None,
    ) -> Optional[Path]:
        """로컬 영상 폴더에 `.substream.json` 포터블 백업 파일을 자동 동기화합니다."""
        return self._persistence.export_portable_backup(
            snapshot=snapshot, force=force, target_path=target_path
        )

    def _persist_state(self, *, is_completed: Optional[bool] = None, raise_on_error: bool = False) -> bool:
        """현재까지 확보된 구간·자막을 압축 저장소에 영구 저장하고 포터블 백업을 동기화합니다."""
        return bool(self._persistence.persist_state(is_completed=is_completed, raise_on_error=raise_on_error))

    def _maybe_persist_incremental(self, *, min_interval_sec: float = 4.0) -> None:
        """장편 청크/기존자막 처리 중 중간 진행률(구간·세그먼트)을 주기적으로 체크포인트 저장합니다."""
        self._persistence.maybe_persist_incremental(min_interval_sec=min_interval_sec)

    def _build_speaker_clusterer(self) -> OnlineSpeakerClusterer:
        return self._speaker_coord.build_speaker_clusterer()

    def _enrich_segments_with_speaker_donor(
        self,
        segments: list[SubtitleSegment],
        *,
        extra_donor: Optional[SavedSessionState] = None,
    ) -> int:
        return self._speaker_coord.enrich_segments_with_speaker_donor(
            segments, extra_donor=extra_donor
        )

    def enable_speaker_analysis(self, speaker_mode: Optional[str] = None) -> dict[str, Any]:
        """재생 도중 AI 더빙 자동 성별 매칭을 켠 경우 이후 청크는 물론 기존 자막에도 소급 적용합니다."""
        return self._speaker_coord.enable_speaker_analysis(speaker_mode=speaker_mode)

    def _reconcile_segments_with_clusterer_locked(self) -> bool:
        return self._speaker_coord.reconcile_segments_with_clusterer_locked()

    def _run_speaker_backfill(self) -> None:
        self._speaker_coord.run_speaker_backfill()

    def get_speaker_profiles(self) -> dict[str, dict[str, Any]]:
        """현재까지 감지된 화자·성별·추천 성우 매핑 테이블을 반환합니다."""
        return self._speaker_coord.get_speaker_profiles()

    def get_speaker_analysis_state(self) -> dict[str, Any]:
        """소급 화자·성별 분석 진행 상태와 세그먼트별 최신 화자/성우 매핑을 반환합니다."""
        return self._speaker_coord.get_speaker_analysis_state()

    @property
    def _is_full_mode(self) -> bool:
        """전체 영상 스마트 자막화(Full) 모드 여부."""
        return (
            str(self.options.buffer_mode or "").strip().lower() == "full"
            or float(self.options.lookahead_sec) <= 0
        )

    def start(self) -> None:
        """백그라운드 스트리밍 자막 워커 스레드를 시작합니다."""
        with self._cond:
            if self._worker is not None or self._preloaded_completed:
                return
            self.status = LiveSessionStatus.LOADING
            self._worker = threading.Thread(
                target=self._worker_loop,
                name=f"live-player-{self.session_id}",
                daemon=True,
            )
            self._worker.start()
        self._maybe_start_visual_context_extraction()

    def stop(self, *, persist: bool = True) -> None:
        """세션을 안전 종료하고 현재 진행 상태를 저장(선택)한 뒤 워커와 구독자를 깨웁니다."""
        with self._cond:
            if not persist:
                self._persistence_enabled = False
            if self.stop_flag:
                return
            self.stop_flag = True
            self.generation_id += 1
            if self.status not in (LiveSessionStatus.FAILED, LiveSessionStatus.COMPLETED):
                self.status = LiveSessionStatus.CANCELLED
            self._cond.notify_all()
            self._publish_locked(
                {
                    "type": "status",
                    "session_id": self.session_id,
                    "status": self.status.value,
                    "message": "실시간 자막 세션이 종료되었습니다.",
                }
            )
            self._close_subscribers_locked()
        self._prefetcher.clear()
        if persist and self._persistence_enabled:
            self._persist_state()

    def seek(self, position_sec: float) -> dict[str, Any]:
        """사용자가 타임라인을 건너뛰었을 때 즉시 선행 워커를 새 위치로 선점 이동합니다."""
        target = max(0.0, float(position_sec))
        with self._cond:
            if self.duration_sec > 0:
                target = min(target, max(0.0, self.duration_sec - 0.1))
            self.playback_sec = target

            full_covered = (
                self.status == LiveSessionStatus.COMPLETED
                or (
                    self.duration_sec > 0
                    and self._intervals.covered_span_in_range(0.0, self.duration_sec)
                    >= self.duration_sec - 0.5
                )
            )
            if full_covered:
                self.status = LiveSessionStatus.COMPLETED
                cur_policy = self._current_policy_locked()
                payload = {
                    "type": "seek_ack",
                    "session_id": self.session_id,
                    "position_sec": round(target, 2),
                    "already_covered": True,
                    "preempted": False,
                    "generation_id": self.generation_id,
                    "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
                    "buffered_ahead_sec": round(self._intervals.buffered_ahead(target), 2),
                    "buffer_percent": 100,
                    "covered_intervals": self._intervals.to_list(),
                    "batch_target": cur_policy.target_count,
                    "batch_label": "전체 완료",
                    "saved_bytes": self.saved_compressed_bytes,
                    "status": self.status.value,
                    "telemetry": self._build_telemetry_locked(),
                }
                self._publish_locked(payload)
                return payload

            already_covered = self._intervals.is_covered(target)
            eff_lookahead = (
                max(60.0, float(self.options.lookahead_sec))
                if self._is_full_mode
                else max(15.0, float(self.options.lookahead_sec))
            )
            horizon = (
                self.duration_sec
                if (self._is_full_mode and self.duration_sec > 0)
                else (
                    min(self.duration_sec, target + eff_lookahead)
                    if self.duration_sec > 0
                    else target + eff_lookahead
                )
            )
            next_uncovered = self._intervals.next_uncovered_from(target, horizon)
            chunk_matches_need = (
                self.current_chunk is not None
                and next_uncovered is not None
                and self.current_chunk[0] - 0.5 <= next_uncovered[0] <= self.current_chunk[1]
            )

            low_buffer_thresh = min(25.0, eff_lookahead * 0.4)
            should_preempt = (
                next_uncovered is not None
                and not chunk_matches_need
                and (
                    not already_covered
                    or (
                        self.current_chunk is not None
                        and self._intervals.buffered_ahead(target) < low_buffer_thresh
                    )
                )
            )

            preempted = False
            if should_preempt:
                self.generation_id += 1
                now_m = time.monotonic()
                self._tts_ready_until_sec = None
                self._tts_buffer_sec = None
                self._tts_production_rate = None
                self._asr_rate_tracker.reset(generation_id=self.generation_id, now_mono=now_m)
                self._translation_rate_tracker.reset(generation_id=self.generation_id, now_mono=now_m)
                self._adaptive_controller.reset(
                    generation_id=self.generation_id,
                    now_mono=now_m,
                    reason="seek_reset",
                )
                self._startup_entered_mono = None
                if not already_covered:
                    self._batch_scheduler.reset()
                    self._epoch_first_chunk = True
                    self._epoch_chunk_index = 0
                    self._context_history.clear()
                    self._last_planned_end = None
                    self._word_boundary.reset()
                self.status = LiveSessionStatus.SEEKING
                preempted = True

            self._cond.notify_all()
            cur_policy = self._current_policy_locked()
            payload = {
                "type": "seek_ack",
                "session_id": self.session_id,
                "position_sec": round(target, 2),
                "already_covered": already_covered,
                "preempted": preempted,
                "generation_id": self.generation_id,
                "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
                "buffered_ahead_sec": round(self._intervals.buffered_ahead(target), 2),
                "buffer_percent": self._compute_lookahead_percent_locked(),
                "covered_intervals": self._intervals.to_list(),
                "batch_target": cur_policy.target_count,
                "batch_label": cur_policy.label,
                "status": self.status.value,
                "telemetry": self._build_telemetry_locked(),
            }
            self._publish_locked(payload)
        if preempted:
            self._prefetcher.clear()
        return payload

    def heartbeat(
        self,
        position_sec: float,
        paused: bool = False,
        *,
        playback_rate: float = 1.0,
        tts_ready_until_sec: Optional[float] = None,
        tts_buffer_sec: Optional[float] = None,
        tts_production_rate: Optional[float] = None,
        tts_active: bool = False,
    ) -> dict[str, Any]:
        """플레이어 현재 재생 위치·일시정지 상태 및 프론트엔드 TTS 버퍼 계측을 갱신합니다."""
        pos = max(0.0, float(position_sec))
        rate = max(0.25, min(4.0, float(playback_rate or 1.0)))
        with self._cond:
            if self.duration_sec > 0:
                pos = min(pos, self.duration_sec)
            self.playback_sec = pos
            self.playback_rate = rate
            self.is_paused = bool(paused)
            self._tts_active = bool(tts_active)
            if tts_ready_until_sec is not None:
                self._tts_ready_until_sec = max(0.0, float(tts_ready_until_sec))
            elif not self._tts_active:
                self._tts_ready_until_sec = None
            if tts_buffer_sec is not None:
                self._tts_buffer_sec = max(0.0, float(tts_buffer_sec))
            elif not self._tts_active:
                self._tts_buffer_sec = None
            if tts_production_rate is not None:
                self._tts_production_rate = max(0.0, float(tts_production_rate))
            elif not self._tts_active:
                self._tts_production_rate = None

            # Full 모드에서 앞부분 백필 중인데 사용자가 전방 미처리 구간에 근접하면 즉시 전방 우선 전환
            if (
                self._is_full_mode
                and self.duration_sec > 0
                and self.current_chunk is not None
                and self.current_chunk[1] <= pos - 1.0
            ):
                fwd_gap = self._intervals.next_uncovered_from(
                    pos, min(self.duration_sec, pos + 25.0)
                )
                if fwd_gap is not None:
                    self.generation_id += 1
                    self._batch_scheduler.reset()
                    self._epoch_first_chunk = True
                    self._context_history.clear()
                    self._last_planned_end = None
                    self._word_boundary.reset()
                    self._cond.notify_all()

            if self.status == LiveSessionStatus.PAUSED_LOOKAHEAD and self._has_pending_work_locked():
                self._cond.notify_all()

            cur_policy = self._current_policy_locked()
            telemetry = self._build_telemetry_locked()
            return {
                "session_id": self.session_id,
                "status": self.status.value,
                "position_sec": round(pos, 2),
                "paused": self.is_paused,
                "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
                "lookahead_sec": self.options.lookahead_sec,
                "buffered_ahead_sec": round(self._intervals.buffered_ahead(pos), 2),
                "buffer_percent": self._compute_lookahead_percent_locked(),
                "covered_intervals": self._intervals.to_list(),
                "batch_target": cur_policy.target_count,
                "batch_label": cur_policy.label,
                "segment_count": len(self._segments),
                "fallback_count": sum(
                    1 for s in self._segments if getattr(s, "tier", "") == "fallback"
                ),
                "telemetry": telemetry,
            }

    def subscribe_with_snapshot(self) -> tuple[dict[str, Any], Queue[Optional[dict[str, Any]]]]:
        """현재 세션 스냅샷과 신규 이벤트 큐를 원자적으로 반환합니다."""
        q: Queue[Optional[dict[str, Any]]] = Queue(maxsize=256)
        with self._cond:
            snapshot = self._build_snapshot_locked()
            if not self.stop_flag and self.status not in (
                LiveSessionStatus.CANCELLED,
                LiveSessionStatus.FAILED,
                LiveSessionStatus.COMPLETED,
            ):
                self._subscribers.append(q)
            else:
                q.put(None)
            return snapshot, q

    def unsubscribe(self, q: Queue[Optional[dict[str, Any]]]) -> None:
        with self._cond:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def get_segments_sorted(self) -> list[SubtitleSegment]:
        with self._cond:
            return [
                SubtitleSegment(
                    index=i,
                    start_sec=seg.start_sec,
                    end_sec=seg.end_sec,
                    source_text=seg.source_text,
                    translated_text=seg.translated_text,
                    source_lang=seg.source_lang,
                    target_lang=seg.target_lang,
                    tier=getattr(seg, "tier", "final") or "final",
                    speaker=getattr(seg, "speaker", "") or "",
                    speaker_gender=getattr(seg, "speaker_gender", "") or "",
                    voice_id=getattr(seg, "voice_id", "") or "",
                    speech_onset_sec=getattr(seg, "speech_onset_sec", None),
                )
                for i, seg in enumerate(self._segments, start=1)
            ]

    def update_edited_segments(self, segments: list[SubtitleSegment]) -> None:
        with self._cond:
            self._segments = sorted(segments, key=lambda s: (s.start_sec, s.end_sec))
            self._next_seg_id = max((seg.index for seg in self._segments), default=0) + 1
            self._has_user_edits = True
            for s in self._segments:
                idx = int(s.index)
                self._user_edited_indices.add(idx)
                self._segment_edit_seq[idx] = self._segment_edit_seq.get(idx, 0) + 1
            self._backup_revision += 1
        self._persist_state()

    def _invalidate_speaker_cluster_ranges(self, ranges: list[tuple[str, float, float]]) -> None:
        self._speaker_coord.invalidate_speaker_cluster_ranges(ranges)

    def _sync_existing_video_sidecars(self, segments: list[SubtitleSegment]) -> list[str]:
        return self._persistence.sync_existing_video_sidecars(segments)

    def patch_segments(
        self,
        edits: list[dict[str, Any]],
        *,
        sync_sidecars: bool = False,
    ) -> dict[str, Any]:
        """사용자가 실시간 수정한 화자/성별/자막 내용을 세션과 영구 저장소에 즉시 반영합니다."""
        updated_segments: list[SubtitleSegment] = []
        inval_ranges: list[tuple[str, float, float]] = []

        with self._cond:
            known_meta: dict[str, tuple[str, str]] = {}
            for seg in self._segments:
                spk_u = str(getattr(seg, "speaker", "") or "").strip().upper()
                if not spk_u:
                    continue
                g = str(getattr(seg, "speaker_gender", "") or "").strip().lower()
                v = str(getattr(seg, "voice_id", "") or "").strip()
                if spk_u not in known_meta or (g and not known_meta[spk_u][0]):
                    known_meta[spk_u] = (g, v)

            seen_indices: set[int] = set()
            for item in edits or []:
                if not isinstance(item, dict):
                    continue
                idx_val = int(item.get("index") or 0)
                target = next((s for s in self._segments if s.index == idx_val), None)
                if target is None and item.get("start_sec") is not None:
                    req_s = float(item["start_sec"])
                    target = min(
                        self._segments,
                        key=lambda s: abs(float(s.start_sec) - req_s),
                        default=None,
                    )
                    if target is not None and abs(float(target.start_sec) - req_s) > 0.35:
                        target = None
                if target is None:
                    continue

                raw_rev = item.get("rev")
                if raw_rev is not None:
                    try:
                        req_rev = int(raw_rev)
                    except (TypeError, ValueError):
                        req_rev = None
                    if req_rev is not None:
                        prev_rev = self._last_edit_revs.get(int(target.index), -1)
                        if req_rev < prev_rev:
                            continue
                        self._last_edit_revs[int(target.index)] = req_rev

                old_spk = str(getattr(target, "speaker", "") or "").strip().upper()
                old_gender = str(getattr(target, "speaker_gender", "") or "").strip().lower()
                seg_changed = False

                if item.get("source_text") is not None:
                    new_src = str(item["source_text"])
                    if new_src != target.source_text:
                        target.source_text = new_src
                        seg_changed = True
                if item.get("translated_text") is not None:
                    new_trn = str(item["translated_text"])
                    if new_trn != target.translated_text:
                        target.translated_text = new_trn
                        seg_changed = True
                if item.get("start_sec") is not None:
                    new_s = max(0.0, float(item["start_sec"]))
                    if abs(new_s - float(target.start_sec)) > 1e-4:
                        target.start_sec = round(new_s, 3)
                        seg_changed = True
                if item.get("end_sec") is not None:
                    new_e = max(float(target.start_sec) + 0.1, float(item["end_sec"]))
                    if abs(new_e - float(target.end_sec)) > 1e-4:
                        target.end_sec = round(new_e, 3)
                        seg_changed = True

                raw_spk = item.get("speaker")
                raw_gender = item.get("speaker_gender")
                raw_voice = item.get("voice_id")
                if raw_spk is not None or raw_gender is not None or raw_voice is not None:
                    next_spk = (
                        str(raw_spk).strip().upper()
                        if raw_spk is not None
                        else (old_spk or "S1")
                    )
                    if raw_gender is not None:
                        next_gender = str(raw_gender).strip().lower()
                        if next_gender not in ("male", "female"):
                            next_gender = ""
                    elif next_spk != old_spk and next_spk in known_meta:
                        next_gender = known_meta[next_spk][0] or old_gender
                    else:
                        next_gender = old_gender

                    if raw_voice is not None:
                        next_voice = str(raw_voice).strip()
                    elif next_gender != old_gender and next_gender in ("male", "female"):
                        next_voice = "M3" if next_gender == "male" else "F2"
                    elif next_spk != old_spk and next_spk in known_meta and known_meta[next_spk][1]:
                        next_voice = known_meta[next_spk][1]
                    elif not getattr(target, "voice_id", "") and next_gender in ("male", "female"):
                        next_voice = "M3" if next_gender == "male" else "F2"
                    else:
                        next_voice = str(getattr(target, "voice_id", "") or "")

                    if next_spk != old_spk or next_gender != old_gender or next_voice != getattr(target, "voice_id", ""):
                        target.speaker = next_spk
                        target.speaker_gender = next_gender
                        target.voice_id = next_voice
                        if next_spk:
                            known_meta[next_spk] = (next_gender, next_voice)
                        if old_spk:
                            inval_ranges.append((old_spk, float(target.start_sec), float(target.end_sec)))
                        if next_spk and next_spk != old_spk:
                            inval_ranges.append((next_spk, float(target.start_sec), float(target.end_sec)))
                        seg_changed = True

                target.tier = "final"
                t_idx = int(target.index)
                self._user_edited_indices.add(t_idx)
                self._segment_edit_seq[t_idx] = self._segment_edit_seq.get(t_idx, 0) + 1
                self._has_user_edits = True
                if seg_changed or int(target.index) not in seen_indices:
                    seen_indices.add(int(target.index))
                    updated_segments.append(target)

            if self._speaker_clusterer is not None and any(u.speaker for u in updated_segments):
                for u in updated_segments:
                    if u.speaker:
                        self._register_tracker.resolve_batch_targets(
                            [u.speaker],
                            [u.source_text],
                            [u.translated_text],
                            source_lang=self.detected_language,
                            target_lang=self._effective_target_lang(self.detected_language),
                        )

            for u in updated_segments:
                self._publish_locked(
                    {
                        "type": "subtitle_update",
                        "session_id": self.session_id,
                        "segment": u.to_dict(),
                    }
                )
            sorted_snapshot = (
                [
                    SubtitleSegment(
                        index=i,
                        start_sec=s.start_sec,
                        end_sec=s.end_sec,
                        source_text=s.source_text,
                        translated_text=s.translated_text,
                        source_lang=s.source_lang,
                        target_lang=s.target_lang,
                        tier=getattr(s, "tier", "final") or "final",
                        speaker=getattr(s, "speaker", "") or "",
                        speaker_gender=getattr(s, "speaker_gender", "") or "",
                        voice_id=getattr(s, "voice_id", "") or "",
                        speech_onset_sec=getattr(s, "speech_onset_sec", None),
                    )
                    for i, s in enumerate(sorted(self._segments, key=lambda x: (x.start_sec, x.end_sec)), start=1)
                ]
                if sync_sidecars
                else []
            )

            self._backup_revision += 1

        self._invalidate_speaker_cluster_ranges(inval_ranges)
        if not self._persistence_enabled:
            return {
                "ok": False,
                "persisted": False,
                "persistence_disabled": True,
                "error": "저장 기록이 삭제되어 현재 세션에 교정을 저장할 수 없습니다. 영상을 다시 열어 새 세션을 시작해 주세요.",
                "updated_count": len(updated_segments),
                "segments": [s.to_dict() for s in updated_segments],
                "saved_bytes": 0,
                "synced_files": [],
                "backup_file": None,
            }
        persisted = self._persist_state()
        backup_path = self.backup_file_path
        if backup_path is None and sync_sidecars:
            backup_path = self._export_portable_backup(force=True)
        synced_files = self._sync_existing_video_sidecars(sorted_snapshot) if sync_sidecars else []
        persist_required = bool(
            self._persistence_enabled
            and self._state_repo is not None
            and self._state_key
            and self._segments
        )
        persist_ok = (not persist_required) or (persisted and int(self.saved_compressed_bytes or 0) > 0)
        return {
            "ok": bool(persist_ok),
            "persisted": bool(persist_ok),
            "error": "" if persist_ok else "작업 상태 저장소(DB)에 자막 교정을 저장하지 못했습니다.",
            "updated_count": len(updated_segments),
            "segments": [s.to_dict() for s in updated_segments],
            "saved_bytes": int(self.saved_compressed_bytes),
            "synced_files": synced_files,
            "backup_file": str(backup_path) if backup_path else None,
        }

    def retranslate_segments(self, indices: list[int]) -> dict[str, Any]:
        """원문 폴백 등으로 남은 특정 문장만 선택적으로 다시 번역합니다."""
        clean_indices = [int(i) for i in indices if int(i) > 0]
        if not clean_indices:
            with self._cond:
                clean_indices = [
                    int(s.index)
                    for s in self._segments
                    if getattr(s, "tier", "") == "fallback"
                ]
        if not clean_indices:
            return {"ok": True, "updated_count": 0, "segments": [], "fallback_count": 0}

        if self._translator_registry is None:
            return {"ok": False, "error": "번역 엔진 레지스트리를 사용할 수 없습니다."}

        with self._cond:
            req_gen = self.generation_id
            sorted_segs = sorted(self._segments, key=lambda x: (x.start_sec, x.end_sec))
            target_set = set(clean_indices)
            targets = [s for s in sorted_segs if int(s.index) in target_set]
            if not targets:
                return {"ok": True, "updated_count": 0, "segments": [], "fallback_count": 0}
            edit_seq_before = {
                int(s.index): self._segment_edit_seq.get(int(s.index), 0)
                for s in targets
            }
            first_pos = sorted_segs.index(targets[0])
            ctx_before = [
                s.translated_text
                for s in sorted_segs[max(0, first_pos - 4) : first_pos]
                if getattr(s, "tier", "") != "fallback" and s.translated_text
            ]
            src_lang = self.detected_language or targets[0].source_lang or self.options.source_lang or "en"
            tgt_lang = self._effective_target_lang(src_lang)

        translator = self._translator_registry.get_translator(self.options)
        asr_inputs = [
            AsrSegment(
                index=s.index,
                start_sec=s.start_sec,
                end_sec=s.end_sec,
                text=s.source_text,
                language=src_lang,
                speaker=getattr(s, "speaker", ""),
                speaker_gender=getattr(s, "speaker_gender", ""),
                voice_id=getattr(s, "voice_id", ""),
                speech_onset_sec=getattr(s, "speech_onset_sec", None),
            )
            for s in targets
        ]
        try:
            translated = translate_chunk_with_cache(
                asr_inputs,
                translator,
                self._cache,
                source_lang=src_lang,
                target_lang=tgt_lang,
                model_cache_key=translation_cache_identity(self.options, self._settings),
                use_cache=False,
                context_before=ctx_before,
                max_line_chars=self.options.max_line_chars,
                glossary=self.options.glossary,
                reflection_pass=False,
                selective_reflection=False,
                register_tracker=self._register_tracker,
                concise_dubbing=bool(getattr(self.options, "concise_dubbing", False)),
                video_title=str(getattr(self.options, "media_title", "") or ""),
                topic_premise=self._topic_premise,
                dynamic_word_senses=tuple(self._dynamic_word_senses),
                allow_unresolved_fallback=False,
            )
        except Exception as exc:
            logger.warning("선택 문장 재번역 실패 (%s): %s", self.session_id, exc)
            return {"ok": False, "error": str(exc)}

        by_idx = {int(s.index): s for s in translated}
        updated_segments: list[SubtitleSegment] = []
        with self._cond:
            if self.stop_flag or self.generation_id != req_gen:
                return {"ok": False, "stale": True, "error": "세션이 종료되거나 교체되어 재번역 결과를 반영하지 않았습니다."}
            for seg in self._segments:
                s_idx = int(seg.index)
                new_seg = by_idx.get(s_idx)
                if new_seg is None:
                    continue
                # 번역 대기 중 사용자가 해당 행을 수동 교정했다면 기계 번역으로 덮어쓰지 않음
                if self._segment_edit_seq.get(s_idx, 0) != edit_seq_before.get(s_idx, 0):
                    continue
                seg.translated_text = new_seg.translated_text
                seg.tier = "final"
                updated_segments.append(seg)
                self._publish_locked(
                    {
                        "type": "subtitle_update",
                        "session_id": self.session_id,
                        "segment": seg.to_dict(),
                    }
                )
            if updated_segments:
                self._backup_revision += 1
            fallback_count = sum(1 for s in self._segments if getattr(s, "tier", "") == "fallback")
        if updated_segments:
            self._persist_state()
        return {
            "ok": True,
            "updated_count": len(updated_segments),
            "segments": [s.to_dict() for s in updated_segments],
            "fallback_count": fallback_count,
        }

    def _current_policy_locked(self, *, is_backfill: bool = False) -> _BatchPolicy:
        """현재 재생·버퍼·일시정지 상태에 대응하는 동적 배치 정책을 반환합니다."""
        ahead = self._intervals.buffered_ahead(self.playback_sec)
        return self._batch_scheduler.select_policy(
            effective_ahead_sec=ahead,
            is_paused=self.is_paused,
            is_backfill=is_backfill,
        )

    def _observe_stage_rates_locked(self, now_mono: Optional[float] = None) -> tuple[float, float, str]:
        now = time.monotonic() if now_mono is None else float(now_mono)
        asr_until = contiguous_ready_until(self._asr_intervals.as_tuples(), self.playback_sec)
        tr_until = contiguous_ready_until(self._intervals.as_tuples(), self.playback_sec)
        if self.status == LiveSessionStatus.COMPLETED:
            idle_state = "completed"
        elif self.status == LiveSessionStatus.PAUSED_LOOKAHEAD:
            idle_state = "buffer_full"
        elif self.is_paused:
            idle_state = "paused"
        elif self.current_chunk is not None or self.status in (
            LiveSessionStatus.LOADING,
            LiveSessionStatus.STREAMING,
            LiveSessionStatus.SEEKING,
        ):
            idle_state = "active"
        else:
            idle_state = "idle"
        is_working = idle_state == "active"
        buffer_full = idle_state in ("completed", "buffer_full")
        self._asr_rate_tracker.observe(
            asr_until,
            now,
            generation_id=self.generation_id,
            is_working=is_working,
            buffer_full=buffer_full,
        )
        self._translation_rate_tracker.observe(
            tr_until,
            now,
            generation_id=self.generation_id,
            is_working=is_working,
            buffer_full=buffer_full,
        )
        return asr_until, tr_until, idle_state

    def _resolve_lifecycle_locked(
        self,
        idle_state: str,
        tr_buf: float,
        now_mono: Optional[float] = None,
    ) -> str:
        """현재 세션의 실제 재생 라이프사이클(STARTUP/PLAYING/SEEKING/PAUSED)을 판정합니다."""
        if self.status == LiveSessionStatus.SEEKING:
            self._startup_entered_mono = None
            return LIFECYCLE_SEEKING
        if self.is_paused or idle_state in ("paused", "completed", "buffer_full"):
            return LIFECYCLE_PAUSED
        t_now = float(now_mono) if now_mono is not None else time.monotonic()
        waiting_for_start = (
            (self._epoch_chunk_index < 2 and tr_buf < 3.0) if self.options.playback_handoff
            else self.playback_sec <= 0.5 and (
                len(self._segments) == 0
                or tr_buf < 3.0
                or (self._tts_active and (self._tts_buffer_sec or 0.0) <= 0.05)
            )
        )
        if waiting_for_start:
            entered = getattr(self, "_startup_entered_mono", None)
            if entered is None:
                self._startup_entered_mono = entered = t_now
            if (t_now - entered) <= 25.0:
                return LIFECYCLE_STARTUP
        self._startup_entered_mono = None
        return LIFECYCLE_PLAYING

    def _evaluate_adaptive_policy_locked(
        self,
        *,
        tr_until: Optional[float] = None,
        idle_state: Optional[str] = None,
        now_mono: Optional[float] = None,
    ) -> AdaptivePolicyDecision:
        if tr_until is None or idle_state is None:
            _, tr_until, idle_state = self._observe_stage_rates_locked(now_mono)
        tr_buf = compute_buffer_seconds(tr_until, self.playback_sec)
        tr_t_empty = estimate_depletion_seconds(
            tr_buf,
            self.playback_rate,
            self._translation_rate_tracker.rate,
            paused=self.is_paused,
        )
        eff_buf = tr_buf
        eff_t_empty = tr_t_empty
        if self._tts_active and self._tts_buffer_sec is not None:
            tts_buf = max(0.0, float(self._tts_buffer_sec))
            tts_t_empty = estimate_depletion_seconds(
                tts_buf,
                self.playback_rate,
                self._tts_production_rate,
                paused=self.is_paused,
            )
            eff_buf = min(tr_buf, tts_buf)
            if tts_t_empty is not None and (eff_t_empty is None or tts_t_empty < eff_t_empty):
                eff_t_empty = tts_t_empty

        lifecycle = self._resolve_lifecycle_locked(idle_state, tr_buf, now_mono=now_mono)

        if not self._adaptive_enabled:
            return AdaptivePolicyDecision(
                state=STATE_NORMAL,
                reason="disabled",
                effective_buffer_sec=eff_buf,
                effective_t_empty_sec=eff_t_empty,
                defer_low_risk_reflection=False,
                defer_background_enrichment=False,
                prioritize_near_playback=False,
                emergency_essential_only=False,
                lifecycle=lifecycle,
                startup_fast_path=False,
            )

        prev_state = self._adaptive_controller.state
        has_sample = (
            self.status != LiveSessionStatus.SEEKING
            and (
                self._translation_rate_tracker.rate is not None
                or tr_buf > 0.0
                or self._epoch_chunk_index > 0
                or (self._tts_active and self._tts_buffer_sec is not None)
            )
        )
        decision = self._adaptive_controller.evaluate(
            eff_buf,
            eff_t_empty,
            time.monotonic() if now_mono is None else float(now_mono),
            generation_id=self.generation_id,
            paused=self.is_paused,
            buffer_full=idle_state in ("completed", "buffer_full"),
            has_valid_sample=has_sample,
            lifecycle=lifecycle,
        )
        if decision.state != prev_state:
            logger.info(
                "LivePlayerSession %s: 적응 제어 전이 %s -> %s (lifecycle=%s, reason=%s, B=%.2fs, T_empty=%s)",
                self.session_id,
                prev_state,
                decision.state,
                decision.lifecycle,
                decision.reason,
                decision.effective_buffer_sec,
                decision.effective_t_empty_sec,
            )
        return decision

    def _build_telemetry_locked(self) -> dict[str, Any]:
        asr_until, tr_until, idle_state = self._observe_stage_rates_locked()
        adaptive = self._evaluate_adaptive_policy_locked(
            tr_until=tr_until,
            idle_state=idle_state,
        )
        snap = build_runtime_telemetry_snapshot(
            StageTelemetryInput(
                generation_id=self.generation_id,
                playhead_sec=self.playback_sec,
                playback_rate=self.playback_rate,
                paused=self.is_paused,
                idle_state=idle_state,
                contiguous_asr_ready_until=asr_until,
                contiguous_translation_ready_until=tr_until,
                asr_production_rate=self._asr_rate_tracker.rate,
                translation_production_rate=self._translation_rate_tracker.rate,
                contiguous_tts_ready_until=self._tts_ready_until_sec,
                tts_buffer_sec=self._tts_buffer_sec,
                tts_production_rate=self._tts_production_rate,
                tts_active=self._tts_active,
                asr_stats=self._asr_latency.snapshot(),
                translate_stats=self._translate_latency.snapshot(),
                queue_wait_stats=self._queue_wait_latency.snapshot(),
            )
        )
        snap["adaptive_enabled"] = self._adaptive_enabled
        snap["adaptive_state"] = adaptive.state
        snap["adaptive_reason"] = adaptive.reason
        snap["lifecycle"] = adaptive.lifecycle
        snap["startup_fast_path"] = adaptive.startup_fast_path
        snap["deferred_low_risk_reflection_count"] = self._deferred_low_risk_reflection_count
        snap["closed_loop_dubbing"] = self._closed_loop_enabled
        snap["isochronous_dubbing"] = self._isochronous_enabled
        return snap

    def update_dubbing_options(
        self,
        *,
        enable_adaptive_degradation: Optional[bool] = None,
        enable_closed_loop_dubbing: Optional[bool] = None,
        enable_isochronous_dubbing: Optional[bool] = None,
    ) -> dict[str, Any]:
        """세션 중 3종 최적화 플래그를 독립 전환하고 적응 상태/generation_id를 안전하게 동기화합니다."""
        with self._cond:
            changed = False
            if enable_adaptive_degradation is not None and bool(enable_adaptive_degradation) != self._adaptive_enabled:
                self._adaptive_enabled = bool(enable_adaptive_degradation)
                self._adaptive_controller.reset(
                    generation_id=self.generation_id,
                    now_mono=time.monotonic(),
                    reason="option_toggle",
                )
                self._startup_entered_mono = None
                changed = True
            if enable_closed_loop_dubbing is not None and bool(enable_closed_loop_dubbing) != self._closed_loop_enabled:
                self._closed_loop_enabled = bool(enable_closed_loop_dubbing)
                changed = True
            if enable_isochronous_dubbing is not None and bool(enable_isochronous_dubbing) != self._isochronous_enabled:
                self._isochronous_enabled = bool(enable_isochronous_dubbing)
                changed = True
            if changed:
                self.generation_id += 1
            tel = self._build_telemetry_locked()
            return {"ok": True, "changed": changed, "telemetry": tel}

    def set_audio_mode(self, audio_mode: str) -> dict[str, Any]:
        """세션의 재생 오디오 트랙 모드(예: 원어 / yt_dub:<lang>)를 갱신하고 저장합니다."""
        normalized = str(audio_mode or "").strip()
        with self._cond:
            changed = normalized != self.audio_mode
            self.audio_mode = normalized
        if changed:
            self._persist_state()
        return {"ok": True, "audio_mode": normalized, "changed": changed}

    def _build_snapshot_locked(self) -> dict[str, Any]:
        gpu = get_gpu_status()
        cur_policy = self._current_policy_locked()
        is_completed = self.status == LiveSessionStatus.COMPLETED
        return {
            "type": "session_snapshot",
            "session_id": self.session_id,
            "status": self.status.value,
            "duration_sec": round(self.duration_sec, 2),
            "position_sec": round(self.playback_sec, 2),
            "paused": self.is_paused,
            "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
            "lookahead_sec": self.options.lookahead_sec,
            "batch_target": cur_policy.target_count,
            "batch_label": "전체 완료" if is_completed else cur_policy.label,
            "buffered_ahead_sec": round(self._intervals.buffered_ahead(self.playback_sec), 2),
            "buffer_percent": 100 if is_completed else self._compute_lookahead_percent_locked(),
            "covered_intervals": self._intervals.to_list(),
            "active_chunk": (
                [round(self.current_chunk[0], 2), round(self.current_chunk[1], 2)]
                if self.current_chunk is not None
                else None
            ),
            "segments": [s.to_dict() for s in self._segments],
            "detected_language": self.detected_language,
            "effective_target_lang": self._effective_target_lang(),
            "resolved_asr_backend": self._active_asr_backend,
            "resolved_asr_preset": self._active_asr_preset,
            "resolved_asr_label": self._active_asr_label,
            "detection_source": self._lang_detect_source,
            "detection_detail": self._lang_detect_detail,
            "restored_from_save": self.restored_from_save,
            "subtitle_source_kind": self.subtitle_source_kind,
            "subtitle_source_label": self.subtitle_source_label,
            "audio_mode": self.audio_mode,
            "saved_bytes": self.saved_compressed_bytes,
            "gpu_used_vram_mb": gpu.used_vram_mb,
            "gpu_total_vram_mb": gpu.total_vram_mb,
            "telemetry": self._build_telemetry_locked(),
            **self.get_auto_glossary_state(),
            "error": self.error,
        }

    def _publish_locked(self, payload: dict[str, Any]) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait(payload)
            except Full:
                # Replace obsolete incremental events with a recoverable current snapshot.
                self._drain_queue(q)
                q.put_nowait(self._build_snapshot_locked())

    @staticmethod
    def _drain_queue(q: Queue) -> None:
        while True:
            try:
                q.get_nowait()
                q.task_done()
            except Empty:
                return

    def _close_subscribers_locked(self) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait(None)
            except Full:
                self._drain_queue(q)
                q.put_nowait(self._build_snapshot_locked())
                q.put_nowait(None)

    def _horizon_locked(self) -> float:
        if self._is_full_mode:
            if self.duration_sec > 0:
                return self.duration_sec
            return self.playback_sec + 180.0
        limit = self.playback_sec + max(15.0, float(self.options.lookahead_sec))
        if self.duration_sec > 0:
            limit = min(self.duration_sec, limit)
        return limit

    def _wake_threshold_locked(self) -> float:
        """선행 대기(PAUSED_LOOKAHEAD) 중 1초 단위 마이크로 청크 재실행을 막기 위한 최소 재보충 임계값(초)."""
        lookahead = max(15.0, float(self.options.lookahead_sec))
        chunk = max(5.0, float(self.options.chunk_sec))
        return min(15.0, max(5.0, chunk * 0.5), max(5.0, lookahead * 0.25))

    def _next_priority_uncovered_locked(
        self,
        *,
        extra_covered: Optional[tuple[float, float]] = None,
    ) -> tuple[Optional[tuple[float, float]], bool]:
        """모드별 최우선 미처리 구간 `(start, limit_end)` 와 백필 여부를 반환합니다.

        - lookahead_3m 모드: [playback_sec, horizon] 내 첫 미처리 구간만 처리
        - full 모드: 1순위 [playback_sec, duration_sec] 완료 후, 2순위 [0, playback_sec] 자동 백필
        """
        if self.duration_sec <= 0:
            return None, False
        if not self._is_full_mode:
            return (
                self._intervals.next_uncovered_from(
                    self.playback_sec,
                    self._horizon_locked(),
                    extra_covered=extra_covered,
                    min_gap_sec=0.25,
                ),
                False,
            )

        fwd = self._intervals.next_uncovered_from(
            self.playback_sec,
            max(self.playback_sec, self.duration_sec),
            extra_covered=extra_covered,
            min_gap_sec=0.25,
        )
        if fwd is not None:
            return fwd, False

        back = self._intervals.next_uncovered_from(
            0.0,
            self.playback_sec,
            extra_covered=extra_covered,
            min_gap_sec=0.25,
        )
        if back is not None:
            return back, True

        return None, False

    def _compute_lookahead_percent_locked(
        self,
        *,
        chunk_start: Optional[float] = None,
        chunk_end: Optional[float] = None,
        local_ratio: float = 0.0,
    ) -> int:
        """버퍼 모드에 맞는 목표 범위 달성률(0~100%)을 계산합니다.

        - lookahead_3m: 현재 위치~선행 목표([playback, horizon]) 달성률
        - full: 전체 영상([0, duration_sec]) 스마트 완료율
        """
        if self.duration_sec <= 0:
            return 0
        if self._is_full_mode:
            window_start = 0.0
            horizon = self.duration_sec
        else:
            horizon = self._horizon_locked()
            window_start = min(self.playback_sec, horizon)
        target_span = horizon - window_start
        if target_span <= 0.1:
            return 100
        covered = self._intervals.covered_span_in_range(window_start, horizon)
        in_flight = 0.0
        if chunk_start is not None and chunk_end is not None and chunk_end > chunk_start:
            ov_s = max(window_start, float(chunk_start))
            ov_e = min(horizon, float(chunk_end))
            if ov_e > ov_s:
                already_in_chunk = self._intervals.covered_span_in_range(ov_s, ov_e)
                uncovered_in_chunk = max(0.0, (ov_e - ov_s) - already_in_chunk)
                in_flight = uncovered_in_chunk * max(0.0, min(1.0, float(local_ratio)))
        pct = int(round(100.0 * min(1.0, (covered + in_flight) / target_span)))
        return max(0, min(100, pct))

    def _has_pending_work_locked(self) -> bool:
        if self.duration_sec <= 0:
            return False
        uncovered, _is_backfill = self._next_priority_uncovered_locked()
        if uncovered is None:
            return False
        if self._is_full_mode:
            return True
        if self.status != LiveSessionStatus.PAUSED_LOOKAHEAD:
            return True
        if not self._intervals.is_covered(self.playback_sec):
            return True
        gap = uncovered[1] - uncovered[0]
        if uncovered[1] >= self.duration_sec - 0.1 and gap >= 0.5:
            return True
        return gap >= self._wake_threshold_locked()

    def _apply_auto_asr_route(self, decision: AsrRouteDecision, *, publish_event: bool = True) -> bool:
        """확정된 초반 언어 기반 ASR 라우팅 결과를 세션 상태에 반영하고 필요 시 미사용 GPU ASR을 해제합니다."""
        if not decision.routed or not decision.detected_language:
            return False
        prev_backend = ""
        with self._cond:
            prev_backend = self._active_asr_backend
            self.detected_language = decision.detected_language
            self._locked_source_lang = decision.detected_language
            self._lang_lock_tracker.force_lock(decision.detected_language)
            self._active_asr_backend = decision.asr_backend
            self._active_asr_preset = decision.asr_preset
            self._active_asr_label = decision.preset_label or decision.asr_preset
            self._lang_detect_source = decision.source
            self._lang_detect_detail = decision.detail
            self._auto_route_resolved = True
            self.subtitle_source_kind = "asr"
            self.subtitle_source_label = f"음성인식 (자동 · {self._active_asr_label})"
            if publish_event:
                self._publish_locked(
                    {
                        "type": "language_detected",
                        "detected_language": decision.detected_language,
                        "effective_target_lang": self._effective_target_lang(decision.detected_language),
                        "probability": round(float(decision.confidence or 0.0), 3),
                        "locked": True,
                        "detection_source": decision.source,
                        "detection_detail": decision.detail,
                        "resolved_asr_backend": decision.asr_backend,
                        "resolved_asr_preset": decision.asr_preset,
                        "resolved_asr_label": self._active_asr_label,
                        "subtitle_source_kind": self.subtitle_source_kind,
                        "subtitle_source_label": self.subtitle_source_label,
                    }
                )

        if prev_backend == "faster_whisper" and decision.asr_backend == "parakeet_onnx":
            try:
                get_loaded = getattr(self._asr_registry, "get_loaded_instances", None)
                if callable(get_loaded):
                    for old_eng in get_loaded():
                        if getattr(old_eng, "engine_id", "") == "faster_whisper" and getattr(old_eng, "_model", None) is not None:
                            old_eng.unload()
                            release_cuda_memory()
            except Exception:
                pass
        return True

    def _supports_bulk_ramp(self) -> bool:
        """초반 저지연 버퍼 확보 이후 대용량 병렬 일괄 청크 확장을 적용할 영상 여부를 반환합니다."""
        if self._is_full_mode and self.duration_sec > 210.0:
            return True
        # 3분 선행 모드(lookahead_3m)에서도 초반 48초(2청크) 확보 뒤 잔여 구간을 6슬롯 GPU 병렬 웨이브로 일괄 가속
        return self.duration_sec > 90.0 and float(self.options.lookahead_sec or 0.0) >= 120.0

    def _resolve_chunk_plan_params_locked(
        self,
        *,
        is_backfill: bool,
        is_first: bool,
        chunk_index: int,
    ) -> tuple[float, bool]:
        """현재 에포크/백필/모드에 따른 목표 청크 길이(초)와 고속 일괄 파이프라인 사용 여부를 계산합니다."""
        base_sec = max(5.0, float(self.options.chunk_sec))
        first_sec = max(5.0, float(self.options.first_chunk_sec))
        if not self._supports_bulk_ramp():
            span = first_sec if (is_first and not is_backfill) else base_sec
            return span, False

        bulk_sec = max(60.0, float(getattr(self._settings, "live_full_chunk_sec", 180.0)))
        long_sec = max(bulk_sec, float(getattr(self._settings, "live_full_long_chunk_sec", 360.0)))
        target_bulk = long_sec if (self._is_full_mode and self.duration_sec > 600.0) else bulk_sec
        if is_backfill:
            return target_bulk, True
        if is_first or chunk_index <= 0:
            return first_sec, False
        if chunk_index == 1:
            return base_sec, False

        # 재생 중 전방 선행 버퍼가 40초 미만이면 대용량 일괄 청크로 넘어가지 않고 저지연 스트리밍을 유지(자막 공백 방지)
        ahead_sec = self._intervals.buffered_ahead(self.playback_sec)
        if not self.is_paused and ahead_sec < 40.0:
            return base_sec, False

        if not self._is_full_mode:
            # lookahead_3m: 초반 48초 확보 뒤 남은 선행 구간(~132초)을 1회 병렬 웨이브로 처리
            return min(bulk_sec, max(base_sec * 3.0, float(self.options.lookahead_sec or 180.0))), True
        if chunk_index == 2 or ahead_sec < 90.0:
            return min(bulk_sec, max(base_sec * 3.0, 90.0)), True
        if chunk_index == 3 or self.duration_sec <= 600.0:
            return bulk_sec, True
        return target_bulk, True

    def _plan_next_chunk_locked(self) -> Optional[_ChunkPlan]:
        uncovered, is_backfill = self._next_priority_uncovered_locked()
        if uncovered is None:
            return None

        start_sec, limit_end = uncovered
        if self._last_planned_end is not None and abs(start_sec - self._last_planned_end) > 2.5:
            # 비연속 구간(백필 점프 등) 진입 시 이전 문맥 및 단어 경계 보류 상태 초기화
            self._context_history.clear()
            self._word_boundary.reset()

        span, use_bulk = self._resolve_chunk_plan_params_locked(
            is_backfill=is_backfill,
            is_first=self._epoch_first_chunk,
            chunk_index=self._epoch_chunk_index,
        )
        chunk_end = min(limit_end, start_sec + max(5.0, span))
        if chunk_end - start_sec < 0.25:
            return None

        self._last_planned_end = chunk_end
        return _ChunkPlan(
            chunk_start=start_sec,
            chunk_end=chunk_end,
            epoch_gen=self.generation_id,
            is_epoch_first=self._epoch_first_chunk,
            is_backfill=is_backfill,
            use_bulk_pipeline=use_bulk,
        )

    def _predict_next_chunk_locked(self, current_plan: _ChunkPlan) -> Optional[_ChunkPlan]:
        """현재 청크 완료 후 이어질 다음 청크 계획을 상태 변경 없이 예측합니다."""
        if not self._supports_bulk_ramp():
            return None
        uncovered, is_backfill = self._next_priority_uncovered_locked(
            extra_covered=(current_plan.chunk_start, current_plan.chunk_end)
        )
        if uncovered is None:
            return None
        start_sec, limit_end = uncovered
        span, use_bulk = self._resolve_chunk_plan_params_locked(
            is_backfill=is_backfill,
            is_first=False,
            chunk_index=self._epoch_chunk_index + 1,
        )
        chunk_end = min(limit_end, start_sec + max(5.0, span))
        if chunk_end - start_sec < 0.25:
            return None
        return _ChunkPlan(
            chunk_start=start_sec,
            chunk_end=chunk_end,
            epoch_gen=current_plan.epoch_gen,
            is_epoch_first=False,
            is_backfill=is_backfill,
            use_bulk_pipeline=use_bulk,
        )

    def _is_stale(self, epoch_gen: int) -> bool:
        with self._cond:
            return self.stop_flag or self.generation_id != epoch_gen

    def _is_chunk_tail_final_locked(self, plan: _ChunkPlan) -> bool:
        """현재 청크 직후에 이어지는 미처리 연속 구간이 없는지(Tail Holdback 금지 여부) 판정합니다."""
        if self.duration_sec > 0.0 and float(plan.chunk_end) >= float(self.duration_sec) - 0.5:
            return True
        probe_limit = (
            min(float(self.duration_sec), float(plan.chunk_end) + 1.0)
            if self.duration_sec > 0.0
            else float(plan.chunk_end) + 1.0
        )
        next_gap = self._intervals.next_uncovered_from(float(plan.chunk_end), probe_limit)
        if next_gap is None:
            return True
        return float(next_gap[0]) > float(plan.chunk_end) + 0.5

    def _merge_and_collect_new_locked(
        self,
        candidates: list[SubtitleSegment],
        *,
        updated_out: Optional[list[SubtitleSegment]] = None,
    ) -> list[SubtitleSegment]:
        added, self._next_seg_id = merge_candidate_segments(
            self._segments,
            self._next_seg_id,
            candidates,
            updated_out=updated_out,
            protected_indices=self._user_edited_indices,
        )
        return added

    def _ensure_tier2_worker(self) -> None:
        """2단계 비동기 Reflection 검수 스레드가 없으면 기동합니다."""
        with self._cond:
            if self._tier2_worker is not None and self._tier2_worker.is_alive():
                return
            worker = threading.Thread(
                target=self._tier2_loop,
                name=f"live-tier2-{self.session_id}",
                daemon=True,
            )
            self._tier2_worker = worker
            worker.start()

    def _maybe_start_lazy_warmup(
        self,
        translator: Any,
        *,
        source_lang_hint: Optional[str] = None,
        sample_segments: Optional[list[AsrSegment]] = None,
        after_asr_ready: bool = False,
    ) -> bool:
        """원음 언어 또는 번역할 발화가 확인되면 로컬 번역 서버를 병렬로 준비합니다."""
        if self.stop_flag or translator is None:
            return False
        warmup_fn = getattr(translator, "warmup", None)
        if not callable(warmup_fn):
            return False
        if getattr(translator, "translator_id", "") != "llm_local":
            return False
        if bool(getattr(translator, "is_loaded", True)):
            return False

        raw_src = (source_lang_hint or self.detected_language or self.options.source_lang or "").strip().lower()
        eff_tgt = self._effective_target_lang(raw_src or self.detected_language)
        if is_same_language_passthrough(raw_src, eff_tgt, sample_segments):
            return False

        if sample_segments:
            allow_short_bypass = not bool(self.options.reflection_pass)
            eff_glossary = self._effective_glossary(source_texts=[s.text for s in sample_segments])
            reg_hint = getattr(self._register_tracker, "preferred_register", "auto")
            needs_llm = False
            for seg in sample_segments:
                seg_src = (getattr(seg, "language", "") or raw_src or "").strip().lower()
                seg_tgt = self._effective_target_lang(seg_src or self.detected_language)
                if is_same_language_passthrough(seg_src, seg_tgt, [seg]):
                    continue
                if allow_short_bypass and lookup_short_utterance_translation(
                    seg.text,
                    source_lang=seg_src,
                    target_lang=seg_tgt,
                    register=reg_hint,
                    glossary=eff_glossary,
                ) is not None:
                    continue
                needs_llm = True
                break
            if not needs_llm:
                return False

        gpu_info = get_gpu_status(refresh=after_asr_ready)
        if after_asr_ready:
            _, available_ram_mb = get_system_ram_mb()
            if not (
                self.options.device != "cpu"
                and gpu_info.cuda_available
                and 0 < gpu_info.total_vram_mb < 12000
                and gpu_info.free_vram_mb >= 4096
                and available_ram_mb >= 6000
                and isinstance(getattr(translator, "delegate", translator), LlamaCppTranslator)
                and not is_gpu_tts_preferred()
            ):
                return False
        elif not (
            gpu_info.total_vram_mb >= 12000
            or self.options.device == "cpu"
            or not gpu_info.cuda_available
        ):
            return False

        with self._warmup_lock:
            if self.stop_flag or bool(getattr(translator, "is_loaded", True)):
                return False
            if self._warmup_thread is not None and self._warmup_thread.is_alive():
                return False

            def _safe_warmup() -> None:
                try:
                    if not self.stop_flag:
                        if after_asr_ready:
                            warmup_fn(allow_cpu_fallback=False)
                        else:
                            warmup_fn()
                except Exception as w_exc:
                    logger.debug("번역기 백그라운드 지연 기동 보류(청크 번역 시 재시도): %s", w_exc)

            t_warm = threading.Thread(
                target=_safe_warmup,
                name=f"live-warmup-{self.session_id}",
                daemon=True,
            )
            self._warmup_thread = t_warm
            t_warm.start()
            if after_asr_ready:
                logger.info("ASR 모델 준비 직후 저VRAM 번역 서버를 병렬 기동합니다.")
            return True

    def _enqueue_tier2(
        self,
        epoch_gen: int,
        draft_subs: list[SubtitleSegment],
        context_copy: list[str],
        translator: Any,
        model_cache_key: str,
        src_lang: str,
        tgt_lang: str,
    ) -> None:
        """초벌 자막(Tier-1)을 비동기 검수(Tier-2) 큐에 적재합니다."""
        if not draft_subs or self._is_stale(epoch_gen):
            return
        with self._cond:
            if self._adaptive_enabled and self._evaluate_adaptive_policy_locked().emergency_essential_only:
                return
        self._ensure_tier2_worker()
        # Bound each admission so a long refinement cannot monopolize the translator.
        for start in range(0, len(draft_subs), 4):
            work = (epoch_gen, [replace(s) for s in draft_subs[start:start + 4]],
                    list(context_copy), translator, model_cache_key, src_lang, tgt_lang)
            with self._cond:
                if self._is_stale(epoch_gen):
                    return
                try:
                    self._tier2_queue.put_nowait(work)
                except Full:
                    try:
                        self._tier2_queue.get_nowait()
                        self._tier2_queue.task_done()
                    except Empty:
                        pass
                    self._tier2_queue.put_nowait(work)

    def _stop_tier2_worker(self, *, wait: bool = False) -> None:
        """Tier-2 검수 워커에 종료 신호를 보내고 필요 시 종료를 대기합니다."""
        with self._cond:
            worker = self._tier2_worker
            if worker is None:
                return
            try:
                self._tier2_queue.put_nowait(None)
            except Full:
                self._drain_queue(self._tier2_queue)
                self._tier2_queue.put_nowait(None)
        if wait and worker.is_alive():
            worker.join(timeout=2.0)

    def get_auto_glossary_state(self) -> dict[str, Any]:
        """백그라운드에서 자동 추출된 용어집·시각 맥락 및 ASR 핫워드 스냅샷을 반환합니다."""
        with self._auto_glossary_lock:
            auto_text = self._auto_glossary_text
            hotwords = self._auto_glossary_hotwords
            vis_terms = list(self._visual_context_terms)
            vis_summary = self._visual_context_summary
        entries = [line.strip() for line in auto_text.splitlines() if line.strip()]
        return {
            "auto_glossary_text": auto_text,
            "auto_glossary_hotwords": hotwords,
            "auto_glossary_count": len(entries),
            "visual_context_terms": vis_terms,
            "visual_context_summary": vis_summary,
        }

    def inject_visual_context(self, snapshot: Any) -> None:
        """키프레임 OCR/VLM에서 추출된 화면 고유명사·용어집 힌트를 세션에 안전하게 병합합니다."""
        if snapshot is None:
            return
        terms = [str(t).strip() for t in (getattr(snapshot, "terms", ()) or ()) if str(t).strip()]
        hints = [str(h).strip() for h in (getattr(snapshot, "glossary_hints", ()) or ()) if "=" in str(h)]
        summary = str(getattr(snapshot, "scene_summary", "") or "").strip()
        if not terms and not hints and not summary:
            return
        with self._auto_glossary_lock:
            seen_t = {t.lower() for t in self._visual_context_terms}
            for t in terms:
                if t.lower() not in seen_t:
                    seen_t.add(t.lower())
                    self._visual_context_terms.append(t)
            self._visual_context_terms = self._visual_context_terms[:16]
            seen_h = {h.lower() for h in self._visual_context_glossary}
            for h in hints:
                if h.lower() not in seen_h:
                    seen_h.add(h.lower())
                    self._visual_context_glossary.append(h)
            self._visual_context_glossary = self._visual_context_glossary[:12]
            if summary:
                self._visual_context_summary = summary
        with self._cond:
            if not self.stop_flag:
                self._publish_locked(
                    {
                        "type": "visual_context_ready",
                        "session_id": self.session_id,
                        "terms": list(self._visual_context_terms),
                        "glossary_hints": list(self._visual_context_glossary),
                        "scene_summary": self._visual_context_summary,
                        "backend_id": str(getattr(snapshot, "backend_id", "rapidocr")),
                    }
                )

    def _maybe_start_visual_context_extraction(self) -> None:
        """로컬 영상 파일 재생 시 비차단 데몬 스레드로 키프레임 OCR/VLM 맥락을 1회 추출합니다."""
        if not bool(getattr(self._settings, "enable_visual_context_extraction", True)):
            return
        if not bool(getattr(self.options, "auto_glossary", True)):
            return
        raw_path = getattr(self.options, "video_path", None)
        if not raw_path:
            return
        vpath = Path(raw_path)
        if not vpath.is_file():
            return
        with self._cond:
            if self._adaptive_enabled:
                adaptive_decision = self._evaluate_adaptive_policy_locked()
                # 초반 1회 용어집 시딩은 STARTUP에서도 즉시 실행하고, 실제 재생 중 버퍼 부족(CAUTION+) 시에만 유예
                if adaptive_decision.defer_background_enrichment and not adaptive_decision.startup_fast_path:
                    return
        with self._auto_glossary_lock:
            if self._visual_context_started:
                return
            self._visual_context_started = True

        def _worker() -> None:
            if self.stop_flag:
                return
            try:
                from core.service.visual_context_service import VisualContextService

                svc = VisualContextService(
                    default_backend=str(getattr(self._settings, "visual_context_backend", "auto") or "auto"),
                    max_frames=int(getattr(self._settings, "visual_context_max_frames", 6) or 6),
                    vlm_base_url=str(getattr(self._settings, "vlm_base_url", "") or ""),
                    vlm_model=str(getattr(self._settings, "vlm_model", "Qwen/Qwen3-VL-4B-Instruct") or ""),
                    vlm_api_key=str(getattr(self._settings, "vlm_api_key", "") or ""),
                    vlm_timeout_sec=float(getattr(self._settings, "vlm_timeout_sec", 30.0) or 30.0),
                )
                snap = svc.extract_for_media(
                    vpath,
                    source_lang=self.detected_language or self.options.source_lang or "en",
                    target_lang=self.options.target_lang or "ko",
                )
                if not self.stop_flag and (snap.terms or snap.glossary_hints or snap.scene_summary):
                    self.inject_visual_context(snap)
                    logger.info(
                        "키프레임 시각 맥락 추출 완료 (%s · %s · %d용어): %s",
                        self.session_id,
                        snap.backend_id,
                        len(snap.terms),
                        ", ".join(snap.terms[:6]),
                    )
            except Exception as exc:
                logger.debug("백그라운드 키프레임 시각 맥락 추출 생략: %s", exc)

        t = threading.Thread(
            target=_worker,
            name=f"live-visctx-{self.session_id}",
            daemon=True,
        )
        self._visual_context_thread = t
        t.start()

    def _effective_glossary(
        self, *, include_auto: bool = True, source_texts: Sequence[str] | None = None
    ) -> str:
        """사용자 용어집, 자동·시각 추출 용어집, 세션 동적 용어 원장을 우선순위에 따라 병합합니다."""
        base = normalize_glossary(self.options.glossary)
        with self._auto_glossary_lock:
            auto_txt = self._auto_glossary_text if include_auto else ""
            vis_hints = list(self._visual_context_glossary)
        extra_lines = [*([l for l in auto_txt.splitlines() if l.strip()] if auto_txt else []), *vis_hints]
        if source_texts is not None:
            extra_lines = select_glossary_for_source(extra_lines, source_texts)
            ledger_txt = self._term_ledger.format_glossary_for_source(
                source_texts,
                existing_glossary="\n".join([base, *extra_lines]),
                max_entries=10,
            )
            if ledger_txt:
                extra_lines.extend([ln for ln in ledger_txt.splitlines() if ln.strip()])
        elif include_auto:
            ledger_txt = self._term_ledger.format_glossary_for_source(
                (),
                existing_glossary="\n".join([base, *extra_lines]),
                max_entries=10,
            )
            if ledger_txt:
                extra_lines.extend([ln for ln in ledger_txt.splitlines() if ln.strip()])
        if not extra_lines:
            return base
        merged, _ = merge_glossary_text(base, extra_lines, max_entries=42)
        return merged

    def _effective_asr_hotwords(self, *, include_auto: bool = True) -> str:
        """메타데이터 기본 핫워드·사용자 통합 사전(Lexicon)·키프레임 시각 용어·자동 용어집 원어 키워드를 중복 없이 결합합니다."""
        parts: list[str] = []
        seen: set[str] = set()
        raw_base = str(getattr(self.options, "asr_hotwords", "") or "").strip()
        with self._auto_glossary_lock:
            raw_auto = self._auto_glossary_hotwords if include_auto else ""
            vis_terms = list(self._visual_context_terms)
        lex_terms: list[str] = []
        try:
            from core.service.lexicon_service import get_default_lexicon_service

            lex_svc = get_default_lexicon_service()
            if lex_svc is not None:
                lex_terms = lex_svc.get_asr_hotwords(
                    source_lang=self.detected_language or self.options.source_lang,
                    media_identity=str(self.options.video_path or ""),
                    max_terms=8,
                )
        except Exception:
            lex_terms = []
        for chunk in (raw_base, ", ".join(lex_terms), ", ".join(vis_terms[:8]), raw_auto):
            if not chunk:
                continue
            for tok in chunk.split(","):
                clean = tok.strip()
                low = clean.lower()
                if clean and low not in seen:
                    seen.add(low)
                    parts.append(clean)
        joined = ""
        picked: list[str] = []
        for item in parts[:16]:
            cand = ", ".join([*picked, item]) if picked else item
            if len(cand) > 180:
                break
            picked.append(item)
            joined = cand
        return joined

    def apply_lexicon_to_segments(self, lexicon_service: Any) -> dict[str, Any]:
        """현재 세션의 이미 생성된 자막에 최신 통합 사전(Lexicon)을 즉시 반영하고 SSE로 전파합니다."""
        if lexicon_service is None:
            return {"updated_indices": [], "tts_invalidate_indices": []}
        media_id = str(self.options.video_path or "")
        src_lang = self.detected_language or self.options.source_lang or "auto"
        tgt_lang = self._effective_target_lang(src_lang)
        tts_map = lexicon_service.build_tts_pronunciation_map(
            target_lang=tgt_lang,
            source_lang=src_lang,
            media_identity=media_id,
        )
        tts_keys_low = [k.lower() for k in tts_map.keys() if k]

        updated_subs: list[SubtitleSegment] = []
        tts_invalidate: list[int] = []
        changed_hit_ids: list[int] = []
        with self._cond:
            for seg in self._segments:
                orig_ko = str(seg.translated_text or "")
                flat_ko = re.sub(r"\s*\n\s*", " ", orig_ko).strip()
                seg_changed_ids: list[int] = []
                fixed_flat, hit_ids = lexicon_service.apply_subtitle_corrections(
                    seg.source_text,
                    flat_ko,
                    source_lang=seg.source_lang or src_lang,
                    target_lang=seg.target_lang or tgt_lang,
                    media_identity=media_id,
                    record_hits=False,
                    changed_ids_out=seg_changed_ids,
                )
                wrapped = wrap_korean_subtitle(
                    fixed_flat,
                    max_line_chars=self.options.max_line_chars,
                    target_lang=seg.target_lang or tgt_lang,
                )
                if wrapped and wrapped != orig_ko:
                    seg.translated_text = wrapped
                    rule_labels: list[str] = []
                    if seg_changed_ids and hasattr(lexicon_service, "describe_entry_ids"):
                        rule_labels = lexicon_service.describe_entry_ids(
                            seg_changed_ids,
                            source_lang=seg.source_lang or src_lang,
                            target_lang=seg.target_lang or tgt_lang,
                            media_identity=media_id,
                        )
                    seg.corrections.append(
                        {
                            "kind": "lexicon",
                            "label": "사전 교정",
                            "before": orig_ko,
                            "after": wrapped,
                            "rules": rule_labels,
                        }
                    )
                    if len(seg.corrections) > 8:
                        seg.corrections = seg.corrections[-8:]
                    updated_subs.append(seg)
                    tts_invalidate.append(int(seg.index))
                    changed_hit_ids.extend(seg_changed_ids)
                elif hit_ids or any(k in flat_ko.lower() or k in str(seg.source_text or "").lower() for k in tts_keys_low):
                    tts_invalidate.append(int(seg.index))

            for upd in updated_subs:
                self._publish_locked(
                    {
                        "type": "subtitle_update",
                        "session_id": self.session_id,
                        "segment": upd.to_dict(),
                    }
                )
        if changed_hit_ids and hasattr(lexicon_service, "record_entry_hits"):
            lexicon_service.record_entry_hits(changed_hit_ids)
        if updated_subs:
            self._maybe_persist_incremental(min_interval_sec=0.0)
        return {
            "updated_indices": [int(s.index) for s in updated_subs],
            "updated_segments": [s.to_dict() for s in updated_subs],
            "tts_invalidate_indices": sorted(set(tts_invalidate)),
        }

    def _maybe_start_auto_glossary(self, translator: Any, epoch_gen: int) -> None:
        """초반 대사 및 중반 챕터 구간에서 백그라운드 고유명사·전문용어 용어집을 자동 추출합니다."""
        if not bool(getattr(self.options, "auto_glossary", True)):
            return
        if getattr(translator, "translator_id", "") == "passthrough":
            return
        if not callable(getattr(translator, "complete_chat", None)):
            return
        is_mid_refresh = False
        with self._cond:
            if self._is_stale(epoch_gen) or len(self._segments) < 3:
                return
            is_first_seed = self._auto_glossary_epoch != epoch_gen
            if self._adaptive_enabled:
                adaptive_decision = self._evaluate_adaptive_policy_locked()
                # 유사 영상 메모리가 아직 예열되지 않은 첫 시딩은 단편 영상에서도 누락되지 않게 1회 허용
                if adaptive_decision.defer_background_enrichment and not (
                    adaptive_decision.startup_fast_path or (is_first_seed and not self._domain_memory_matched and len(self._segments) >= 6)
                ):
                    return
            seg_count = len(self._segments)
            with self._auto_glossary_lock:
                if self._auto_glossary_epoch != epoch_gen:
                    is_mid_refresh = False
                elif seg_count >= 55 and self._auto_glossary_mid_epoch != epoch_gen:
                    is_mid_refresh = True
                else:
                    return
            src_lang = self.detected_language
            tgt_lang = self._effective_target_lang(src_lang)
            if (src_lang or "").split("-")[0].strip().lower() == (tgt_lang or "").split("-")[0].strip().lower():
                return
            seg_slice = self._segments[36:72] if is_mid_refresh else self._segments[:18]
            sample_lines = [s.source_text.strip() for s in seg_slice if s.source_text.strip()]
            base_glossary = normalize_glossary(self.options.glossary)
            with self._auto_glossary_lock:
                if is_mid_refresh and self._auto_glossary_text:
                    base_glossary, _ = merge_glossary_text(
                        base_glossary,
                        [ln for ln in self._auto_glossary_text.splitlines() if ln.strip()],
                        max_entries=30,
                    )
        sample_text = "\n".join(sample_lines)
        title_ctx = str(
            getattr(self.options, "media_context", None)
            or getattr(self.options, "media_title", "")
            or ""
        ).strip()
        if len(sample_text) < 120:
            return
        with self._auto_glossary_lock:
            if is_mid_refresh:
                if self._auto_glossary_mid_epoch == epoch_gen:
                    return
                self._auto_glossary_mid_epoch = epoch_gen
            else:
                if self._auto_glossary_epoch == epoch_gen:
                    return
                self._auto_glossary_epoch = epoch_gen

        def _worker() -> None:
            if self._is_stale(epoch_gen):
                return
            try:
                guidance, merged_text, _ = extract_topic_guidance_with_translator(
                    translator,
                    sample_text=sample_text,
                    title=title_ctx,
                    media_context=str(getattr(self.options, "media_context", "") or ""),
                    source_lang=src_lang or "en",
                    target_lang=tgt_lang or "ko",
                    existing_glossary=base_glossary,
                    max_glossary=10,
                )
                candidates = guidance.glossary_entries
            except Exception as exc:
                logger.debug("백그라운드 자동 용어집 추출 생략: %s", exc)
                return
            if (not candidates and not guidance.topic_premise and not guidance.word_senses) or self._is_stale(epoch_gen):
                return
            hw_terms = [
                re.sub(r"[\"'`()\[\]{}<>!?.,:;]+", " ", entry.split("=", 1)[0]).strip()
                for entry in candidates
                if "=" in entry
            ]
            hw_terms = [t for t in hw_terms if len(t) >= 2]
            with self._auto_glossary_lock:
                if is_mid_refresh:
                    if self._auto_glossary_mid_epoch != epoch_gen:
                        return
                    merged_auto, _ = merge_glossary_text(self._auto_glossary_text, candidates, max_entries=24)
                    self._auto_glossary_text = merged_auto
                else:
                    if self._auto_glossary_epoch != epoch_gen:
                        return
                    self._auto_glossary_text = "\n".join(candidates)
                if guidance.topic_premise:
                    self._topic_premise = guidance.topic_premise
                if guidance.word_senses:
                    merged_senses = list(dict.fromkeys([*self._dynamic_word_senses, *guidance.word_senses]))[:12]
                    self._dynamic_word_senses = merged_senses
                auto_text = self._auto_glossary_text
                existing_hw = [h.strip() for h in self._auto_glossary_hotwords.split(",") if h.strip()]
                merged_hw = list(dict.fromkeys([*existing_hw, *hw_terms]))[:10]
                self._auto_glossary_hotwords = ", ".join(merged_hw)
                auto_hotwords = self._auto_glossary_hotwords
            with self._cond:
                if not self._is_stale(epoch_gen):
                    self._publish_locked(
                        {
                            "type": "auto_glossary_ready",
                            "session_id": self.session_id,
                            "auto_glossary_text": auto_text,
                            "auto_glossary_hotwords": auto_hotwords,
                            "auto_glossary_count": len(candidates),
                        }
                    )
            logger.info(
                "영상 자동 용어집 시딩 완료 (%s · %d항목): %s",
                self.session_id,
                len(candidates),
                ", ".join(candidates[:5]),
            )
            if not self._is_stale(epoch_gen):
                self._record_domain_memory_snapshot(
                    sample_lines=sample_lines,
                    src_lang=src_lang,
                    tgt_lang=tgt_lang,
                    topic_premise=guidance.topic_premise or self._topic_premise,
                    word_senses=guidance.word_senses or self._dynamic_word_senses,
                    glossary_entries=candidates,
                    hotwords=hw_terms,
                )

        t = threading.Thread(
            target=_worker,
            name=f"live-autoglossary-{self.session_id}",
            daemon=True,
        )
        self._auto_glossary_thread = t
        t.start()

    def _record_domain_memory_snapshot(
        self,
        *,
        sample_lines: Sequence[str],
        src_lang: str,
        tgt_lang: str,
        topic_premise: str,
        word_senses: Sequence[str],
        glossary_entries: Sequence[str],
        hotwords: Sequence[str],
    ) -> None:
        """도메인 메모리에 세션 지식(용어집·단어 의미·요약)을 안전하게 기록합니다."""
        dm = getattr(self, "_domain_memory", None)
        if dm is None:
            return
        try:
            dm.record_session_knowledge(
                title=str(getattr(self.options, "media_title", "") or ""),
                media_context=str(getattr(self.options, "media_context", "") or ""),
                sample_lines=sample_lines,
                source_lang=src_lang or "en",
                target_lang=tgt_lang or "ko",
                topic_premise=topic_premise,
                word_senses=word_senses,
                glossary_entries=glossary_entries,
                hotwords=hotwords,
            )
        except Exception as exc:
            logger.debug("유사 영상 도메인 메모리 축적 생략: %s", exc)

    def _promote_domain_memory_on_completion(self) -> None:
        """세션 완료 시 검증된 TermLedger 반복 용어쌍과 세션 지식을 도메인 메모리에 승격합니다."""
        dm = getattr(self, "_domain_memory", None)
        if dm is None:
            return
        ledger_entries = [f"{src}={ko}" for src, ko in self._term_ledger.snapshot_entries() if src and ko]
        with self._cond:
            segs = list(self._segments)
            topic_premise = self._topic_premise
            word_senses = list(self._dynamic_word_senses)
            auto_entries = [ln.strip() for ln in self._auto_glossary_text.splitlines() if ln.strip()]
            hotwords = [h.strip() for h in (self._auto_glossary_hotwords or "").split(",") if h.strip()]
            src_lang = self.detected_language
            tgt_lang = self._effective_target_lang(src_lang)
        merged_glossary = list(dict.fromkeys([*auto_entries, *ledger_entries]))[:24]
        if not merged_glossary and not word_senses and not topic_premise:
            return
        step = max(1, len(segs) // 24) if len(segs) > 24 else 1
        sample_lines = [
            (getattr(s, "source_text", "") or "").strip()
            for s in segs[::step]
            if (getattr(s, "source_text", "") or "").strip()
        ][:24]
        if not sample_lines:
            return
        self._record_domain_memory_snapshot(
            sample_lines=sample_lines,
            src_lang=src_lang,
            tgt_lang=tgt_lang,
            topic_premise=topic_premise,
            word_senses=word_senses,
            glossary_entries=merged_glossary,
            hotwords=hotwords,
        )

    def _tier2_loop(self) -> None:
        """Tier-1 초벌 자막을 백그라운드에서 문맥·용어집 검수(Tier-2)해 SSE `subtitle_update`로 반영합니다."""
        while True:
            item = self._tier2_queue.get()
            try:
                if item is None:
                    return
                epoch_gen, draft_subs, context_copy, translator, model_cache_key, src_lang, tgt_lang = item
                if not draft_subs or self._is_stale(epoch_gen):
                    continue

                refine_fn = getattr(translator, "refine_batch", None)
                if not callable(refine_fn):
                    continue

                src_texts = [s.source_text for s in draft_subs]
                storage_prefix = self._effective_glossary(source_texts=src_texts)
                dft_texts = [s.translated_text for s in draft_subs]
                with self._cond:
                    spk_regs = self._register_tracker.snapshot_hints()
                tier2_hints = build_asr_line_hints(
                    draft_subs,
                    target_lang=tgt_lang,
                    speaker_registers=spk_regs,
                    concise_dubbing=bool(getattr(self.options, "concise_dubbing", False)),
                )
                refine_kwargs: dict[str, Any] = {
                    "source_lang": src_lang,
                    "target_lang": tgt_lang,
                    "context_before": context_copy,
                }
                with self._auto_glossary_lock:
                    cur_premise = self._topic_premise
                    cur_senses = tuple(self._dynamic_word_senses)
                tier2_topic = format_topic_context_block(
                    video_title=str(getattr(self.options, "media_title", "") or ""),
                    media_context=str(getattr(self.options, "media_context", "") or ""),
                    source_lines=src_texts,
                    target_lang=tgt_lang,
                    topic_premise=cur_premise,
                    dynamic_word_senses=cur_senses,
                )
                if storage_prefix and _supports_kwarg(refine_fn, "glossary"):
                    refine_kwargs["glossary"] = storage_prefix
                if tier2_topic and _supports_kwarg(refine_fn, "topic_context"):
                    refine_kwargs["topic_context"] = tier2_topic
                if tier2_hints and _supports_kwarg(refine_fn, "line_hints"):
                    refine_kwargs["line_hints"] = tier2_hints
                if _supports_kwarg(refine_fn, "work_priority"):
                    refine_kwargs["work_priority"] = BACKGROUND
                if _supports_kwarg(refine_fn, "cancel_check"):
                    refine_kwargs["cancel_check"] = lambda: self._is_stale(epoch_gen)

                try:
                    refined_list = refine_fn(src_texts, dft_texts, **refine_kwargs)
                except WorkCancelled:
                    continue
                except Exception as exc:
                    logger.warning("비동기 Tier-2 Reflection 검수 실패(초벌 유지): %s", exc)
                    continue

                if self._is_stale(epoch_gen) or not isinstance(refined_list, list):
                    continue
                if len(refined_list) != len(draft_subs):
                    continue

                glossary_keys = extract_custom_glossary_keys(storage_prefix)
                if _supports_kwarg(refine_fn, "temperature"):
                    reranked: list[str] = []
                    tier2_cancelled = False
                    translate_fn = getattr(translator, "translate_batch", None)
                    for i, (orig_sub, ref_txt) in enumerate(zip(draft_subs, refined_list)):
                        cand_ref = (ref_txt or orig_sub.translated_text or orig_sub.source_text).strip()
                        exp_reg = str((tier2_hints[i] if i < len(tier2_hints) else {}).get("register") or "").strip().lower() or None
                        risks = detect_translation_quality_risks(
                            orig_sub.source_text,
                            cand_ref,
                            source_lang=src_lang,
                            target_lang=tgt_lang,
                            expected_register=exp_reg,
                            glossary_terms=glossary_keys,
                        )
                        nb_pairs: list[tuple[str, str]] = []
                        if i > 0:
                            nb_pairs.append((draft_subs[i - 1].source_text, reranked[i - 1]))
                        if i + 1 < len(draft_subs):
                            nb_tgt_next = (refined_list[i + 1] or draft_subs[i + 1].translated_text or "").strip()
                            if nb_tgt_next:
                                nb_pairs.append((draft_subs[i + 1].source_text, nb_tgt_next))
                        if nb_pairs and any(
                            has_cross_line_translation_overlap(orig_sub.source_text, cand_ref, n_src, n_tgt)
                            for n_src, n_tgt in nb_pairs
                            if n_src and n_tgt
                        ):
                            if "neighbor_duplicate" not in risks:
                                risks.append("neighbor_duplicate")
                        if risks and not self._is_stale(epoch_gen):
                            alt_kwargs = dict(refine_kwargs)
                            alt_kwargs["temperature"] = 0.52
                            if "line_hints" in alt_kwargs:
                                alt_kwargs["line_hints"] = [tier2_hints[i]]
                            alt_cands = [orig_sub.translated_text, cand_ref]
                            try:
                                alt_out = refine_fn([orig_sub.source_text], [orig_sub.translated_text], **alt_kwargs)
                                if isinstance(alt_out, list) and len(alt_out) == 1 and alt_out[0]:
                                    alt_cands.append(str(alt_out[0]).strip())
                            except Exception:
                                pass
                            if (
                                callable(translate_fn)
                                and (
                                    "neighbor_duplicate" in risks
                                    or "missing_negation" in risks
                                    or "quantity_mismatch" in risks
                                )
                                and not self._is_stale(epoch_gen)
                            ):
                                iso_kwargs: dict[str, Any] = {
                                    "source_lang": src_lang,
                                    "target_lang": tgt_lang,
                                    "context_before": [],
                                }
                                if storage_prefix and _supports_kwarg(translate_fn, "glossary"):
                                    iso_kwargs["glossary"] = storage_prefix
                                if tier2_hints and _supports_kwarg(translate_fn, "line_hints"):
                                    iso_kwargs["line_hints"] = [tier2_hints[i]]
                                if _supports_kwarg(translate_fn, "temperature"):
                                    iso_kwargs["temperature"] = 0.50
                                if _supports_kwarg(translate_fn, "work_priority"):
                                    iso_kwargs["work_priority"] = BACKGROUND
                                if _supports_kwarg(translate_fn, "cancel_check"):
                                    iso_kwargs["cancel_check"] = lambda: self._is_stale(epoch_gen)
                                try:
                                    iso_out = translate_fn([orig_sub.source_text], **iso_kwargs)
                                    if isinstance(iso_out, list) and len(iso_out) == 1 and iso_out[0]:
                                        iso_clean = clean_translation_response(iso_out[0])
                                        if iso_clean:
                                            alt_cands.append(iso_clean)
                                except WorkCancelled:
                                    tier2_cancelled = True
                                    break
                                except Exception:
                                    pass
                            if tier2_cancelled:
                                break
                            if "untranslated_cjk" in risks and all(
                                has_foreign_script_bleed(c, target_lang=tgt_lang) for c in alt_cands
                            ):
                                try:
                                    repaired_cand = repair_korean_bleed_candidate(
                                        translator,
                                        orig_sub.source_text,
                                        cand_ref,
                                        target_lang=tgt_lang,
                                        glossary=storage_prefix,
                                        work_priority=BACKGROUND,
                                        cancel_check=lambda: self._is_stale(epoch_gen),
                                    )
                                    if repaired_cand:
                                        alt_cands.append(repaired_cand)
                                except WorkCancelled:
                                    tier2_cancelled = True
                                    break
                            cand_ref = select_best_translation_candidate(
                                orig_sub.source_text,
                                alt_cands,
                                source_lang=src_lang,
                                target_lang=tgt_lang,
                                expected_register=exp_reg,
                                glossary_terms=glossary_keys,
                                neighbor_pairs=nb_pairs,
                            ) or cand_ref
                        reranked.append(cand_ref)
                    if tier2_cancelled or len(reranked) != len(draft_subs):
                        continue
                    refined_list = reranked
                use_concise = bool(getattr(self.options, "concise_dubbing", False))
                use_tfit = bool(getattr(self.options, "timing_fit", True))
                if (use_concise or use_tfit) and refined_list and not self._is_stale(epoch_gen):
                    try:
                        refined_list = _condense_overbudget_translations(
                            draft_subs,  # type: ignore[arg-type]
                            refined_list,
                            tier2_hints,
                            translator,
                            source_lang=src_lang,
                            target_lang=tgt_lang,
                            glossary=storage_prefix,
                            cancel_check=lambda: self._is_stale(epoch_gen),
                            tolerance_ratio=1.25 if use_concise else 1.38,
                            min_excess_chars=3 if use_concise else 4,
                            use_slot_gap=not use_concise,
                        )
                    except WorkCancelled:
                        continue
                    except Exception:
                        pass

                cache_writes: list[tuple[str, str, str]] = []
                updated_events: list[dict[str, Any]] = []
                with self._cond:
                    if self.stop_flag or self.generation_id != epoch_gen:
                        continue
                    tier2_batch_ctx = " ".join(
                        part
                        for part in (
                            str(getattr(self.options, "media_title", "") or "").strip(),
                            str(getattr(self.options, "media_context", "") or "").strip(),
                            *src_texts,
                        )
                        if part
                    )
                    harmonized_refs = self._register_tracker.resolve_batch_targets(
                        [getattr(s, "speaker", "") for s in draft_subs],
                        src_texts,
                        [(r or o.translated_text or o.source_text).strip() for o, r in zip(draft_subs, refined_list)],
                        source_lang=src_lang,
                        target_lang=tgt_lang,
                        context_before=context_copy,
                    )
                    for orig_sub, raw_ref in zip(draft_subs, harmonized_refs):
                        sanitized_ref = sanitize_korean_mixed_script_bleed(
                            sanitize_translated_subtitle_text(raw_ref) or (raw_ref or "").strip(),
                            target_lang=tgt_lang,
                        )
                        calque_fixed_ref = correct_korean_translation_calques(
                            orig_sub.source_text,
                            sanitized_ref or orig_sub.translated_text or orig_sub.source_text,
                            source_lang=src_lang,
                            target_lang=tgt_lang,
                            batch_source_context=tier2_batch_ctx,
                            custom_glossary=storage_prefix,
                            explicit_glossary=self.options.glossary,
                        )
                        cleaned = wrap_korean_subtitle(
                            (calque_fixed_ref or orig_sub.translated_text or orig_sub.source_text).strip(),
                            max_line_chars=self.options.max_line_chars,
                            target_lang=tgt_lang,
                        )
                        if not cleaned:
                            continue
                        target = next(
                            (
                                seg
                                for seg in self._segments
                                if seg.source_text == orig_sub.source_text
                                and seg.translation_cache_key == orig_sub.translation_cache_key
                                and (seg.index == orig_sub.index
                                     or abs(seg.start_sec - orig_sub.start_sec) <= 0.05)
                            ),
                            None,
                        )
                        if target is None or target.index in self._user_edited_indices:
                            continue
                        if (
                            self.options.use_translation_cache
                            and orig_sub.translation_cache_key
                            and not has_foreign_script_bleed(cleaned, target_lang=tgt_lang)
                        ):
                            cache_writes.append((orig_sub.source_text, cleaned, orig_sub.translation_cache_key))
                        prev_draft_text = str(target.translated_text or "")
                        target.translated_text = cleaned
                        target.tier = "refined"
                        if prev_draft_text and prev_draft_text != cleaned:
                            target.corrections.append(
                                {
                                    "kind": "refined",
                                    "label": "AI 문맥 검수",
                                    "before": prev_draft_text,
                                    "after": cleaned,
                                }
                            )
                            if len(target.corrections) > 8:
                                target.corrections = target.corrections[-8:]
                        updated_events.append(
                            {
                                "type": "subtitle_update",
                                "session_id": self.session_id,
                                "segment": target.to_dict(),
                            }
                        )
                    for evt in updated_events:
                        self._publish_locked(evt)
                self._term_ledger.observe_translated_pair_batch(
                    src_texts,
                    refined_list,
                    source_lang=src_lang,
                    target_lang=tgt_lang,
                    existing_glossary=storage_prefix,
                )
                for source, cleaned, cache_key in cache_writes:
                    try:
                        self._cache.put(source, cleaned, src_lang, tgt_lang, cache_key)
                    except Exception as exc:
                        logger.debug("검수 캐시 저장 생략: %s", exc)
            finally:
                self._tier2_queue.task_done()

    @staticmethod
    def _fmt_mmss(sec: float) -> str:
        s = max(0, int(sec))
        m, r = divmod(s, 60)
        h, m = divmod(m, 60)
        return f"{h}:{m:02d}:{r:02d}" if h > 0 else f"{m:02d}:{r:02d}"

    def _emit_work_progress(
        self,
        phase: str,
        percent: int,
        message: str,
        *,
        chunk_percent: Optional[int] = None,
        chunk_start: Optional[float] = None,
        chunk_end: Optional[float] = None,
        asr_detected: Optional[int] = None,
        batch_target: Optional[int] = None,
        batch_label: Optional[str] = None,
    ) -> None:
        gpu = get_gpu_status()
        with self._cond:
            if self.stop_flag:
                return
            pct_val = max(0, min(100, int(percent)))
            chunk_pct_val = (
                max(0, min(100, int(chunk_percent)))
                if chunk_percent is not None
                else pct_val
            )
            cur_policy = self._current_policy_locked()
            self._publish_locked(
                {
                    "type": "work_progress",
                    "session_id": self.session_id,
                    "status": self.status.value,
                    "phase": phase,
                    "percent": pct_val,
                    "chunk_percent": chunk_pct_val,
                    "message": message,
                    "chunk_start": round(chunk_start, 2) if chunk_start is not None else None,
                    "chunk_end": round(chunk_end, 2) if chunk_end is not None else None,
                    "asr_detected": asr_detected,
                    "batch_target": batch_target if batch_target is not None else cur_policy.target_count,
                    "batch_label": batch_label or cur_policy.label,
                    "subtitle_source_kind": self.subtitle_source_kind,
                    "subtitle_source_label": self.subtitle_source_label,
                    "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
                    "buffered_ahead_sec": round(self._intervals.buffered_ahead(self.playback_sec), 2),
                    "lookahead_sec": self.options.lookahead_sec,
                    "duration_sec": round(self.duration_sec, 2),
                    "gpu_used_vram_mb": gpu.used_vram_mb,
                    "gpu_total_vram_mb": gpu.total_vram_mb,
                }
            )

    def _emit_status(self, status: LiveSessionStatus, message: str) -> None:
        gpu = get_gpu_status()
        with self._cond:
            if self.stop_flag and status != LiveSessionStatus.CANCELLED:
                return
            self.status = status
            self._publish_locked(
                {
                    "type": "status",
                    "session_id": self.session_id,
                    "status": status.value,
                    "message": message,
                    "position_sec": round(self.playback_sec, 2),
                    "duration_sec": round(self.duration_sec, 2),
                    "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
                    "lookahead_sec": self.options.lookahead_sec,
                    "buffered_ahead_sec": round(self._intervals.buffered_ahead(self.playback_sec), 2),
                    "buffer_percent": self._compute_lookahead_percent_locked(),
                    "covered_intervals": self._intervals.to_list(),
                    "active_chunk": (
                        [round(self.current_chunk[0], 2), round(self.current_chunk[1], 2)]
                        if self.current_chunk is not None
                        else None
                    ),
                    "batch_target": self._batch_scheduler.current_target(),
                    "segment_count": len(self._segments),
                    "subtitle_source_kind": self.subtitle_source_kind,
                    "subtitle_source_label": self.subtitle_source_label,
                    "gpu_used_vram_mb": gpu.used_vram_mb,
                    "gpu_total_vram_mb": gpu.total_vram_mb,
                }
            )

    def _active_audio_source(self) -> Union[Path, str]:
        if self.options.audio_source_url:
            return self.options.audio_source_url
        return self.options.video_path.resolve()

    def _extract_wav_with_refresh(
        self,
        wav_path: Path,
        *,
        audio_filter: Optional[str],
        start_sec: float,
        duration_sec: float,
    ) -> Path:
        if self.options.chunk_audio_extractor is not None:
            extracted = self.options.chunk_audio_extractor(
                wav_path,
                audio_filter,
                start_sec,
                duration_sec,
            )
            if extracted is not None and Path(extracted).exists():
                return Path(extracted)

        source = self._active_audio_source()
        try:
            return self._audio.extract_wav(
                source,
                wav_path,
                sample_rate=16000,
                audio_filter=audio_filter,
                start_sec=start_sec,
                duration_sec=duration_sec,
            )
        except Exception:
            refresher = self.options.audio_url_refresher
            if refresher is None or not self.options.audio_source_url:
                raise
            refreshed = refresher()
            if not refreshed:
                raise
            self.options.audio_source_url = refreshed
            return self._audio.extract_wav(
                refreshed,
                wav_path,
                sample_rate=16000,
                audio_filter=audio_filter,
                start_sec=start_sec,
                duration_sec=duration_sec,
            )

    def _can_use_pretranslated_immediately(self, extracted: ExtractedSubtitles) -> bool:
        """이미 목표 언어(또는 공식 트랙 우선 지정)로 번역된 자막을 번역기 없이 즉시 출력할지 판정합니다."""
        eff_tgt = self._effective_target_lang(extracted.language).split("-")[0]
        pre_tgt = (getattr(extracted, "target_language", "") or "ko").split("-")[0]
        return bool(
            extracted.already_translated
            and extracted.pretranslated_segments
            and (eff_tgt == pre_tgt or bool(getattr(self.options, "prefer_target_subtitle", False)))
        )

    def _try_extract_existing_subtitles(self, video_path: Path) -> Optional[ExtractedSubtitles]:
        """기존 자막 우선 옵션, 외부 SMI/한국어 자막, 또는 하드섭 OCR 옵션 시 추출합니다."""
        if self._retranslate_subtitles is not None:
            if not self.subtitle_source_label:
                self.subtitle_source_label = self._retranslate_subtitles.source_label
            if not self.subtitle_source_kind:
                self.subtitle_source_kind = _infer_subtitle_source_kind(self.subtitle_source_label)
            return self._retranslate_subtitles

        custom_path = getattr(self.options, "custom_subtitle_path", None)
        if custom_path is not None:
            cpath = Path(custom_path)
            cname = str(getattr(self.options, "custom_subtitle_name", "") or cpath.name).strip()
            extracted_custom = parse_subtitle_file_to_extracted(
                cpath,
                display_name=cname,
                source_lang=self.options.source_lang,
                target_lang=self._effective_target_lang(self.detected_language),
            )
            if (
                extracted_custom is not None
                and not extracted_custom.already_translated
                and bool(getattr(self.options, "prefer_target_subtitle", False))
                and cpath.suffix.lower() in {".smi", ".sami"}
                and len(getattr(extracted_custom, "available_languages", ()) or ()) >= 2
            ):
                avail = tuple(extracted_custom.available_languages)
                fallback_tgt = "ko" if "ko" in avail else avail[-1]
                re_extracted = parse_subtitle_file_to_extracted(
                    cpath,
                    display_name=cname,
                    source_lang=self.options.source_lang,
                    target_lang=fallback_tgt,
                )
                if re_extracted is not None and re_extracted.already_translated:
                    extracted_custom = re_extracted
            if extracted_custom is None or not extracted_custom.segments:
                raise RuntimeError(f"선택한 자막 파일({cname})에서 유효한 자막 문장을 읽지 못했습니다.")
            with self._cond:
                self.subtitle_source_kind = (
                    "uploaded_subtitle" if getattr(self.options, "custom_subtitle_name", "") else "sidecar"
                )
                self.subtitle_source_label = extracted_custom.source_label
            return extracted_custom

        ignore_sidecar = bool(
            getattr(self.options, "ignore_sidecar_subtitles", False)
            or (
                getattr(self.options, "ignore_saved_state", False)
                and str(getattr(self.options, "rerun_mode", "none") or "none").strip().lower() == "full_asr"
            )
        )
        try:
            if self.options.subtitle_extractor is not None:
                if not self.options.prefer_existing_subtitles:
                    return None
                extracted = self.options.subtitle_extractor()
            else:
                def _ocr_progress(pct: float, msg: str) -> None:
                    self._emit_work_progress(
                        "asr",
                        int(round(pct)),
                        msg,
                        chunk_percent=int(round(pct)),
                    )

                extracted = extract_local_subtitle_segments(
                    video_path,
                    source_lang=self.options.source_lang,
                    target_lang=self._effective_target_lang(self.detected_language),
                    prefer_existing_subtitles=self.options.prefer_existing_subtitles,
                    prefer_hardsub_ocr=bool(getattr(self.options, "prefer_hardsub_ocr", False)),
                    hardsub_band=str(getattr(self.options, "hardsub_band", "auto") or "auto"),
                    ignore_sidecar=ignore_sidecar,
                    ffmpeg_bin=self._settings.ffmpeg_bin,
                    ffprobe_bin=self._settings.ffprobe_bin,
                    ocr_progress_callback=_ocr_progress,
                    embedded_stream_index=getattr(self.options, "embedded_stream_index", None),
                )
        except Exception as exc:
            logger.warning("실시간 플레이어 기존 자막 추출 실패(ASR 폴백): %s", exc)
            return None
        if extracted is None or not extracted.segments:
            return None
        with self._cond:
            self.subtitle_source_kind = _infer_subtitle_source_kind(extracted.source_label)
            self.subtitle_source_label = extracted.source_label
        if self._can_use_pretranslated_immediately(extracted):
            return extracted
        coalesced = coalesce_if_fragmented(extracted.segments, is_auto=bool(extracted.is_auto))
        if len(coalesced) != len(extracted.segments):
            logger.info(
                "기존 자막 구절 병합 적용 (%s): %d개 → %d개 큐",
                extracted.source_label,
                len(extracted.segments),
                len(coalesced),
            )
            return ExtractedSubtitles(
                segments=coalesced,
                language=extracted.language,
                target_language=getattr(extracted, "target_language", "ko"),
                source_label=extracted.source_label,
                is_auto=extracted.is_auto,
                available_languages=extracted.available_languages,
                created_sidecar_paths=getattr(extracted, "created_sidecar_paths", ()),
            )
        return extracted

    def _run_preextracted_subtitles_loop(
        self,
        extracted: ExtractedSubtitles,
        translator: Any,
        model_cache_key: str,
    ) -> None:
        """기존 자막 세그먼트를 ASR 없이 재생 헤드/선행 버퍼 기준으로 즉시 번역·스트리밍합니다.
        이미 목표 언어 번역이 포함된 자막(already_translated=True)이면 번역기 호출 없이 즉시 전체 출력합니다.
        """
        segs = extracted.segments
        total_cues = len(segs)
        last_cue_end = max(float(s.end_sec) for s in segs) if segs else 0.1
        with self._cond:
            self.detected_language = extracted.language
            if extracted.language and extracted.language != "auto":
                self._locked_source_lang = extracted.language
                self._lang_lock_tracker.force_lock(extracted.language)
                self._publish_locked(
                    {
                        "type": "language_detected",
                        "detected_language": extracted.language,
                        "effective_target_lang": self._effective_target_lang(extracted.language),
                        "probability": 1.0,
                        "locked": True,
                        "detection_source": "existing_subtitle",
                        "detection_detail": extracted.source_label or "",
                        "resolved_asr_backend": self._active_asr_backend,
                        "resolved_asr_preset": self._active_asr_preset,
                        "resolved_asr_label": self._active_asr_label,
                        "subtitle_source_kind": self.subtitle_source_kind,
                        "subtitle_source_label": self.subtitle_source_label,
                    }
                )
            if self.duration_sec <= 0.1:
                self.duration_sec = max(0.1, float(self.options.media_duration_sec or 0.0), last_cue_end)

        if self._can_use_pretranslated_immediately(extracted):
            pre_list = list(extracted.pretranslated_segments or [])
            total_pre = len(pre_list)
            self._emit_work_progress(
                "extract",
                100,
                f"기존 목표 언어 자막 감지({extracted.source_label}) · 오디오 추출 생략",
                chunk_percent=100,
            )
            self._emit_work_progress(
                "asr",
                100,
                f"ASR 스킵 완료 · {total_pre}문장 로드",
                chunk_percent=100,
                asr_detected=total_pre,
            )
            self._emit_work_progress(
                "translate",
                100,
                f"기존 목표 자막 포함({extracted.source_label}) · 번역 처리 없이 그대로 즉시 출력",
                chunk_percent=100,
                asr_detected=total_pre,
            )
            gpu = get_gpu_status()
            self._enrich_segments_with_speaker_donor(pre_list)
            with self._cond:
                self.status = LiveSessionStatus.STREAMING
                self._intervals.add(0.0, max(self.duration_sec, last_cue_end))
                self._asr_intervals.add(0.0, max(self.duration_sec, last_cue_end))
                covered_snapshot = self._intervals.to_list()
                added = self._merge_and_collect_new_locked(pre_list)
                for sub in added:
                    self._publish_locked(
                        {
                            "type": "subtitle_segment",
                            "session_id": self.session_id,
                            "segment": sub.to_dict(),
                            "batch_used": len(added),
                            "batch_target": len(added),
                            "next_batch_target": 0,
                            "batch_label": "즉시 출력",
                            "flush_reason": "existing_korean_passthrough",
                            "percent": 100,
                            "chunk_percent": 100,
                            "covered_intervals": covered_snapshot,
                            "segment_count": len(self._segments),
                            "gpu_used_vram_mb": gpu.used_vram_mb,
                            "gpu_total_vram_mb": gpu.total_vram_mb,
                        }
                    )
            self._persist_state(is_completed=True)
            if self.options.enable_speaker_diarization:
                with self._cond:
                    needs_spk = any(
                        not (getattr(s, "speaker_gender", "") or getattr(s, "voice_id", ""))
                        or getattr(s, "speech_onset_sec", None) is None
                        for s in self._segments
                        if s.index not in self._user_edited_indices
                    )
                    if needs_spk and self._speaker_clusterer is None:
                        self._speaker_clusterer = self._build_speaker_clusterer()
                if needs_spk:
                    self._run_speaker_backfill()
                    self._persist_state(is_completed=True)
            with self._cond:
                self.status = LiveSessionStatus.COMPLETED
                ahead = round(self._intervals.buffered_ahead(self.playback_sec), 1)
                self._publish_locked(
                    {
                        "type": "status",
                        "session_id": self.session_id,
                        "status": self.status.value,
                        "message": (
                            f"기존 자막({extracted.source_label}) 번역 없이 즉시 출력 완료 (100% · {len(self._segments)}문장)"
                        ),
                        "position_sec": round(self.playback_sec, 2),
                        "duration_sec": round(self.duration_sec, 2),
                        "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
                        "lookahead_sec": self.options.lookahead_sec,
                        "buffered_ahead_sec": ahead,
                        "buffer_percent": 100,
                        "covered_intervals": self._intervals.to_list(),
                        "batch_target": 0,
                        "batch_label": "전체 완료",
                        "subtitle_source_kind": self.subtitle_source_kind,
                        "subtitle_source_label": self.subtitle_source_label,
                        "saved_bytes": self.saved_compressed_bytes,
                        "segment_count": len(self._segments),
                        "gpu_used_vram_mb": gpu.used_vram_mb,
                        "gpu_total_vram_mb": gpu.total_vram_mb,
                    }
                )
                self._close_subscribers_locked()
            return

        self._emit_work_progress(
            "extract",
            100,
            f"기존 자막 트랙 감지({extracted.source_label}) · 오디오 추출 생략",
            chunk_percent=100,
        )
        self._emit_work_progress(
            "asr",
            100,
            f"ASR 스킵 완료 · {total_cues}문장 즉시 번역 준비",
            chunk_percent=100,
            asr_detected=total_cues,
        )
        self._emit_status(
            LiveSessionStatus.STREAMING,
            f"기존 자막({extracted.source_label}) 감지 · ASR 없이 즉시 번역 시작",
        )

        done_indices: set[int] = set()
        with self._cond:
            for idx, cue in enumerate(segs):
                mid = (cue.start_sec + cue.end_sec) * 0.5
                if self._intervals.is_covered(mid):
                    done_indices.add(idx)

        def sync_contiguous_intervals_locked() -> None:
            sorted_done = sorted(done_indices)
            prev_idx: Optional[int] = None
            for idx in sorted_done:
                cue = segs[idx]
                self._intervals.add(cue.start_sec, cue.end_sec)
                if prev_idx is not None and idx == prev_idx + 1:
                    self._intervals.add(segs[prev_idx].end_sec, cue.start_sec)
                elif prev_idx is None and idx == 0 and cue.start_sec > 0.0:
                    self._intervals.add(0.0, cue.start_sec)
                prev_idx = idx
            if prev_idx == total_cues - 1 and self.duration_sec > segs[-1].end_sec:
                self._intervals.add(segs[-1].end_sec, self.duration_sec)
            if segs:
                self._asr_intervals.add(0.0, max(self.duration_sec, segs[-1].end_sec))
            self._observe_stage_rates_locked()

        while True:
            with self._cond:
                if self.stop_flag:
                    return
                sync_contiguous_intervals_locked()
                play_pos = self.playback_sec
                horizon = self._horizon_locked()
                lookahead_limit = self.duration_sec if self._is_full_mode else min(self.duration_sec, horizon)

                ahead_indices = [
                    idx
                    for idx, cue in enumerate(segs)
                    if idx not in done_indices
                    and cue.end_sec >= max(0.0, play_pos - 2.0)
                    and cue.start_sec <= lookahead_limit
                ]
                is_backfill = False
                if ahead_indices:
                    candidate_indices = ahead_indices
                elif self._is_full_mode:
                    candidate_indices = [idx for idx in range(total_cues) if idx not in done_indices]
                    is_backfill = True
                else:
                    candidate_indices = []

                all_done = len(done_indices) >= total_cues
                ahead_sec = self._intervals.buffered_ahead(play_pos)
                policy = self._batch_scheduler.select_policy(
                    effective_ahead_sec=ahead_sec,
                    is_paused=self.is_paused,
                    is_backfill=is_backfill,
                )
                batch_indices = candidate_indices[: max(1, policy.target_count)]
                epoch_gen = self.generation_id
                context_copy = list(self._context_history[-6:])

            if all_done:
                with self._cond:
                    self._intervals.add(0.0, self.duration_sec)
                self._persist_state(is_completed=True)
                auto_saved_note = ""
                if not self.options.source_url and not extracted.already_translated:
                    try:
                        vpath = self.options.video_path.resolve()
                        sorted_segs = self.get_segments_sorted()
                        if vpath.parent.is_dir() and sorted_segs:
                            target_smi = vpath.parent / f"{vpath.stem}.smi"
                            if target_smi.exists() and target_smi.resolve() not in self._auto_saved_sidecar_paths:
                                candidate = vpath.parent / f"{vpath.stem}.snapplayer.smi"
                                suffix_idx = 2
                                while candidate.exists() and candidate.resolve() not in self._auto_saved_sidecar_paths:
                                    candidate = vpath.parent / f"{vpath.stem}.snapplayer-{suffix_idx}.smi"
                                    suffix_idx += 1
                                target_smi = candidate
                            get_subtitle_writer("smi").write(
                                sorted_segs,
                                target_smi,
                                bilingual=self.options.bilingual,
                                title=vpath.stem,
                            )
                            self._auto_saved_sidecar_paths.add(target_smi.resolve())
                            # 이번 하드섭 OCR 작업에서 새로 생성한 임시 원어 사이드카만 정리
                            for tmp_sidecar in getattr(extracted, "created_sidecar_paths", ()) or ():
                                try:
                                    Path(tmp_sidecar).unlink(missing_ok=True)
                                except OSError:
                                    pass
                            auto_saved_note = f" · {target_smi.name} 자동 저장 완료"
                    except Exception as exc:
                        logger.warning("자막 번역 완료 후 SMI 자동 저장 실패: %s", exc)
                gpu = get_gpu_status()
                with self._cond:
                    self.status = LiveSessionStatus.COMPLETED
                    ahead = round(self._intervals.buffered_ahead(self.playback_sec), 1)
                    fb_count = sum(1 for s in self._segments if getattr(s, "tier", "") == "fallback")
                    fb_note = f" · 미번역 {fb_count}문장" if fb_count > 0 else ""
                    self._publish_locked(
                        {
                            "type": "status",
                            "session_id": self.session_id,
                            "status": self.status.value,
                            "message": (
                                f"기존 자막 전체 번역 완료 (100% · {len(self._segments)}문장{fb_note})"
                                f"{auto_saved_note or ' · .SMI/.SRT 저장 가능'}"
                            ),
                            "fallback_count": fb_count,
                            "position_sec": round(self.playback_sec, 2),
                            "duration_sec": round(self.duration_sec, 2),
                            "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
                            "lookahead_sec": self.options.lookahead_sec,
                            "buffered_ahead_sec": ahead,
                            "buffer_percent": 100,
                            "covered_intervals": self._intervals.to_list(),
                            "batch_target": policy.target_count,
                            "batch_label": "전체 완료",
                            "saved_bytes": self.saved_compressed_bytes,
                            "segment_count": len(self._segments),
                            "gpu_used_vram_mb": gpu.used_vram_mb,
                            "gpu_total_vram_mb": gpu.total_vram_mb,
                        }
                    )
                    self._close_subscribers_locked()
                return

            if not batch_indices:
                need_pause_persist = False
                with self._cond:
                    if self.stop_flag:
                        return
                    self._intervals.add(max(0.0, play_pos - 2.0), lookahead_limit)
                    if self.status != LiveSessionStatus.PAUSED_LOOKAHEAD:
                        self.status = LiveSessionStatus.PAUSED_LOOKAHEAD
                        need_pause_persist = True
                        ahead = round(self._intervals.buffered_ahead(self.playback_sec), 1)
                        gpu = get_gpu_status()
                        self._publish_locked(
                            {
                                "type": "status",
                                "session_id": self.session_id,
                                "status": self.status.value,
                                "message": f"기존 자막 선행 번역 확보 (+{ahead}초) · 재생/스킵 대기 중",
                                "position_sec": round(self.playback_sec, 2),
                                "duration_sec": round(self.duration_sec, 2),
                                "buffer_mode": "lookahead_3m",
                                "lookahead_sec": self.options.lookahead_sec,
                                "buffered_ahead_sec": ahead,
                                "buffer_percent": self._compute_lookahead_percent_locked(),
                                "covered_intervals": self._intervals.to_list(),
                                "batch_target": policy.target_count,
                                "batch_label": policy.label,
                                "saved_bytes": self.saved_compressed_bytes,
                                "segment_count": len(self._segments),
                                "gpu_used_vram_mb": gpu.used_vram_mb,
                                "gpu_total_vram_mb": gpu.total_vram_mb,
                            }
                        )
                if need_pause_persist:
                    self._persist_state(is_completed=False)
                with self._cond:
                    self._cond.wait(timeout=1.0)
                continue

            batch_segs = [segs[idx] for idx in batch_indices]
            with self._cond:
                self.current_chunk = (batch_segs[0].start_sec, batch_segs[-1].end_sec)
            done_pct = int(round((len(done_indices) / max(1, total_cues)) * 100))
            self._emit_work_progress(
                "translate",
                done_pct,
                f"기존 자막 문맥 번역 중 ({len(done_indices)}/{total_cues} · {len(batch_segs)}문장 배치)",
                chunk_percent=done_pct,
                chunk_start=batch_segs[0].start_sec,
                chunk_end=batch_segs[-1].end_sec,
                asr_detected=len(batch_segs),
                batch_target=policy.target_count,
                batch_label=policy.label,
            )

            with self._cond:
                diarization_on = bool(self.options.enable_speaker_diarization)
                if diarization_on and self._speaker_clusterer is None:
                    self._speaker_clusterer = self._build_speaker_clusterer()
                active_clusterer = self._speaker_clusterer if diarization_on else None
            if (
                active_clusterer is not None
                and batch_segs
                and not all(
                    bool(getattr(s, "speaker_gender", "") or getattr(s, "voice_id", ""))
                    for s in batch_segs
                )
            ):
                win_start = max(0.0, float(batch_segs[0].start_sec) - 0.15)
                win_end = max(win_start + 0.5, float(batch_segs[-1].end_sec) + 0.15)
                try:
                    with tempfile.TemporaryDirectory(prefix=f"substream_ccspk_{self.session_id}_") as tmp_dir:
                        wav_path = Path(tmp_dir) / "batch.wav"
                        extracted_wav = self._extract_wav_with_refresh(
                            wav_path,
                            audio_filter=None,
                            start_sec=win_start,
                            duration_sec=win_end - win_start,
                        )
                        cc_audio = load_wav_mono_16k(extracted_wav)
                        cc_profile = (
                            compute_chunk_speech_profile(cc_audio, 16000)
                            if cc_audio is not None and cc_audio.size > 0
                            else None
                        )
                        profiled_batch: list[AsrSegment] = []
                        for s in batch_segs:
                            onset_abs = (
                                detect_speech_onset_in_profile(
                                    float(s.start_sec),
                                    float(s.end_sec),
                                    text=s.text,
                                    profile=cc_profile,
                                    profile_start_sec=win_start,
                                )
                                if cc_profile is not None
                                else float(s.start_sec)
                            )
                            new_start = (
                                round(onset_abs, 3)
                                if (onset_abs - float(s.start_sec)) >= 0.14
                                and onset_abs <= float(s.end_sec) - 0.30
                                else float(s.start_sec)
                            )
                            if getattr(s, "speaker_gender", "") or getattr(s, "voice_id", ""):
                                profiled_batch.append(
                                    replace(
                                        s,
                                        start_sec=new_start,
                                        speech_onset_sec=round(onset_abs, 3) if cc_profile is not None else getattr(s, "speech_onset_sec", None),
                                    )
                                )
                                continue
                            local_start = max(0.0, new_start - win_start)
                            local_end = max(local_start + 0.15, float(s.end_sec) - win_start)
                            prof = active_clusterer.assign_profile_from_wav_slice(
                                extracted_wav,
                                local_start_sec=local_start,
                                local_end_sec=local_end,
                            )
                            profiled_batch.append(
                                replace(
                                    s,
                                    start_sec=new_start,
                                    speaker=prof.speaker,
                                    speaker_gender=prof.gender,
                                    voice_id=prof.voice_id,
                                    speech_onset_sec=round(onset_abs, 3) if cc_profile is not None else None,
                                )
                            )
                        batch_segs = profiled_batch
                except Exception as exc:
                    logger.debug(
                        "기존 자막 배치 화자 추론 생략 (%s %.1f~%.1fs): %s",
                        self.session_id,
                        win_start,
                        win_end,
                        exc,
                    )

            if not is_backfill:
                with self._cond:
                    cc_ahead = self._intervals.buffered_ahead(self.playback_sec)
                self._yield_for_gpu_tts(None, cc_ahead, check_epoch=epoch_gen)
                if self.stop_flag or self.generation_id != epoch_gen:
                    continue

            if batch_segs:
                with self._cond:
                    cc_first_st = float(batch_segs[0].start_sec)
                    cc_prev_cands = [s for s in self._segments if float(s.end_sec) <= cc_first_st + 0.45]
                    cc_prev_seg = max(cc_prev_cands, key=lambda s: float(s.end_sec)) if cc_prev_cands else None
                batch_segs = trim_batch_leading_overlap_against_prev(cc_prev_seg, batch_segs)

            eff_tgt_ext = self._effective_target_lang(self.detected_language)
            self._ensure_auto_register_resolved(
                reference_segments=segs,
                source_lang=self.detected_language,
                sample_source="reference_subtitles",
            )
            with self._cond:
                adaptive_ext = self._evaluate_adaptive_policy_locked()
                if adaptive_ext.defer_low_risk_reflection:
                    self._deferred_low_risk_reflection_count += 1
            t_tr_ext = time.perf_counter()
            try:
                translated = translate_chunk_with_cache(
                    batch_segs,
                    translator,
                    self._cache,
                    source_lang=self.detected_language,
                    target_lang=eff_tgt_ext,
                    model_cache_key=model_cache_key,
                    use_cache=self.options.use_translation_cache,
                    context_before=context_copy,
                    max_line_chars=self.options.max_line_chars,
                    glossary=self._effective_glossary(source_texts=[seg.text for seg in batch_segs]),
                    explicit_glossary=self.options.glossary,
                    reflection_pass=self.options.reflection_pass,
                    selective_reflection=(
                        not bool(self.options.reflection_pass)
                        and bool(getattr(self.options, "selective_reflection", True))
                    ),
                    defer_low_risk_reflection=adaptive_ext.defer_low_risk_reflection,
                    register_tracker=self._register_tracker,
                    concise_dubbing=bool(getattr(self.options, "concise_dubbing", False)),
                    timing_fit=bool(getattr(self.options, "timing_fit", True)),
                    video_title=str(getattr(self.options, "media_title", "") or ""),
                    media_context=str(getattr(self.options, "media_context", "") or ""),
                    topic_premise=self._topic_premise,
                    dynamic_word_senses=tuple(self._dynamic_word_senses),
                    term_ledger=self._term_ledger,
                    merge_clause_pairs=True,
                    cancel_check=lambda: self._is_stale(epoch_gen),
                    allow_unresolved_fallback=True,
                    dub_duration_predictor=self._resolve_dub_duration_predictor(),
                )
                with self._cond:
                    self._consecutive_translation_failures = 0
                    self._has_successful_translation = True
                    self._translate_latency.record((time.perf_counter() - t_tr_ext) * 1000.0)
            except TranslationResponseError as tr_exc:
                if self._is_stale(epoch_gen):
                    continue
                b_start = min(float(getattr(s, "start_sec", 0.0) or 0.0) for s in batch_segs)
                b_end = max(float(getattr(s, "end_sec", 0.0) or 0.0) for s in batch_segs)
                translated = self._recover_translation_batch_error(
                    batch_segs,
                    tr_exc,
                    source_lang=self.detected_language,
                    target_lang=eff_tgt_ext,
                    chunk_start=b_start,
                    chunk_end=b_end,
                )
            for sub in translated:
                sub.translated_text = wrap_korean_subtitle(
                    sub.translated_text,
                    max_line_chars=self.options.max_line_chars,
                    target_lang=eff_tgt_ext,
                )

            gpu = get_gpu_status()
            with self._cond:
                if self.stop_flag:
                    return
                if self.generation_id != epoch_gen:
                    continue
                if self.status != LiveSessionStatus.STREAMING:
                    self.status = LiveSessionStatus.STREAMING
                for idx in batch_indices:
                    done_indices.add(idx)
                sync_contiguous_intervals_locked()
                self.current_chunk = None
                covered_snapshot = self._intervals.to_list()
                added = self._merge_and_collect_new_locked(translated)
                for sub in added:
                    if getattr(sub, "tier", "") == "fallback":
                        continue
                    ctx_entry = format_bilingual_context_entry(
                        sub.source_text, sub.translated_text, getattr(sub, "speaker", "")
                    )
                    if ctx_entry:
                        self._context_history.append(ctx_entry)
                    if len(self._context_history) > 8:
                        self._context_history = self._context_history[-8:]
                if self.generation_id == epoch_gen and not is_backfill:
                    self._batch_scheduler.advance()
                new_pct = int(round((len(done_indices) / max(1, total_cues)) * 100))
                next_policy = self._batch_scheduler.select_policy(
                    effective_ahead_sec=self._intervals.buffered_ahead(self.playback_sec),
                    is_paused=self.is_paused,
                    is_backfill=is_backfill,
                )
                for sub in added:
                    self._publish_locked(
                        {
                            "type": "subtitle_segment",
                            "session_id": self.session_id,
                            "segment": sub.to_dict(),
                            "batch_used": len(batch_segs),
                            "batch_target": next_policy.target_count,
                            "next_batch_target": next_policy.target_count,
                            "batch_label": next_policy.label,
                            "flush_reason": "existing_subtitle_fastpath",
                            "percent": new_pct,
                            "chunk_percent": new_pct,
                            "covered_intervals": covered_snapshot,
                            "segment_count": len(self._segments),
                            "gpu_used_vram_mb": gpu.used_vram_mb,
                            "gpu_total_vram_mb": gpu.total_vram_mb,
                        }
                    )
            self._maybe_persist_incremental(min_interval_sec=4.0)

    def _resolve_live_compute_type(self) -> str:
        """16GB급 GPU에서 Qwen3 GPU 더빙 공존 시 Faster-Whisper int8_float16으로 VRAM을 절약합니다."""
        base_ct = str(self.options.compute_type or "float16")
        if base_ct != "float16" or self.options.device == "cpu":
            return base_ct
        gpu = get_gpu_status(refresh=False)
        if gpu.cuda_available and 0 < gpu.total_vram_mb <= 18500:
            if is_gpu_tts_preferred() or (gpu.free_vram_mb > 0 and gpu.free_vram_mb < 7500):
                return "int8_float16"
        return base_ct

    def _yield_for_gpu_tts(
        self,
        plan: Optional[ChunkPlan],
        ahead_sec: float,
        *,
        check_epoch: Optional[int] = None,
        max_wait_sec: float = 2.4,
    ) -> None:
        """선행 자막이 충분히 확보된 상태에서 Qwen3 GPU 합성 또는 긴급 보컬 분리 중이면 SM 경합 방지를 위해 잠시 양보합니다."""
        if plan is not None and plan.is_backfill:
            return
        safe_ahead = float(ahead_sec or 0.0)
        tts_wait = safe_ahead >= 12.0 and is_gpu_tts_busy()
        bgm_wait = safe_ahead >= 16.0 and is_urgent_vocal_sep_busy()
        if not tts_wait and not bgm_wait:
            return
        target_epoch = plan.epoch_gen if plan is not None else check_epoch
        deadline = time.monotonic() + max(0.2, float(max_wait_sec))
        while True:
            if self.stop_flag:
                return
            if target_epoch is not None and self._is_stale(target_epoch):
                return
            rem = deadline - time.monotonic()
            if rem <= 0:
                return
            if safe_ahead >= 12.0 and is_gpu_tts_busy():
                wait_while_gpu_tts_busy(min(0.25, rem))
                continue
            if safe_ahead >= 16.0 and is_urgent_vocal_sep_busy():
                wait_while_urgent_vocal_sep_busy(min(0.25, rem))
                continue
            return

    def _worker_loop(self) -> None:
        try:
            video_path = self.options.video_path.resolve()
            display_name = self.options.media_title or video_path.name
            self._emit_status(LiveSessionStatus.LOADING, f"영상 분석 및 GPU 모델 준비 중: {display_name}")

            model_cache_key = translation_cache_identity(self.options, self._settings)

            extracted_subs = self._try_extract_existing_subtitles(video_path)
            if extracted_subs is not None:
                translator = None
                if not self._can_use_pretranslated_immediately(extracted_subs):
                    translator = self._translator_registry.get_translator(
                        PipelineOptions(
                            video_path=video_path,
                            asr_backend=self.options.asr_backend,
                            asr_preset=self.options.asr_preset,
                            asr_model=self.options.asr_model,
                            source_lang=self.options.source_lang,
                            target_lang=self._effective_target_lang(self.detected_language),
                            translator_backend=self.options.translator_backend,
                            translator_model=self.options.translator_model,
                            llm_base_url=self.options.llm_base_url,
                            llm_api_key=self.options.llm_api_key,
                            device=self.options.device,
                            compute_type=self.options.compute_type,
                        )
                    )
                if self.options.media_duration_sec > 0:
                    with self._cond:
                        self.duration_sec = max(0.1, float(self.options.media_duration_sec))
                elif video_path.is_file():
                    try:
                        probed = self._audio.probe(video_path)
                        with self._cond:
                            self.duration_sec = max(0.1, float(probed.duration_sec or 0.1))
                    except Exception:
                        pass
                self._run_preextracted_subtitles_loop(extracted_subs, translator, model_cache_key)
                return
            if self.options.prefer_existing_subtitles:
                self._emit_work_progress(
                    "probe",
                    1,
                    "사용 가능한 기존 자막 트랙이 없어 GPU 음성인식(ASR)으로 전환합니다.",
                    chunk_percent=5,
                )

            audio_prepare_err: list[Optional[Exception]] = [None]
            audio_prepare_thread: Optional[threading.Thread] = None
            if self.options.audio_source_resolver is not None:
                resolver_fn = self.options.audio_source_resolver

                def _prepare_audio() -> None:
                    try:
                        resolved_local = resolver_fn()
                        if resolved_local:
                            self.options.audio_source_url = str(resolved_local)
                    except Exception as exc:
                        audio_prepare_err[0] = exc

                audio_prepare_thread = threading.Thread(target=_prepare_audio, daemon=True)
                audio_prepare_thread.start()

            nonblocking_yt_stream = bool(
                self.options.media_duration_sec > 0 and self.options.chunk_audio_extractor is not None
            )

            if self.options.media_duration_sec > 0 and (audio_prepare_thread is not None or nonblocking_yt_stream):
                with self._cond:
                    self.duration_sec = max(0.1, float(self.options.media_duration_sec))
                self._emit_work_progress(
                    "probe",
                    1,
                    f"유튜브 원어 오디오 스트림 및 GPU 파이프라인 준비 중 ({self._fmt_mmss(self.duration_sec)})",
                    chunk_percent=6,
                )

            if self._auto_route_resolved:
                self._get_active_asr_engine()
            translator = self._translator_registry.get_translator(
                PipelineOptions(
                    video_path=video_path,
                    asr_backend=self._active_asr_backend,
                    asr_preset=self._active_asr_preset,
                    asr_model=self.options.asr_model,
                    source_lang=self.options.source_lang,
                    target_lang=self._effective_target_lang(self.detected_language),
                    translator_backend=self.options.translator_backend,
                    translator_model=self.options.translator_model,
                    llm_base_url=self.options.llm_base_url,
                    llm_api_key=self.options.llm_api_key,
                    device=self.options.device,
                    compute_type=self.options.compute_type,
                )
            )

            # 로컬 LLM(llama-server)은 오디오 추출·언어 감지 전 무조건 기동하지 않고,
            # 실제 비동일언어·비바이패스 발화 세그먼트가 처음 관측될 때 지연 기동(Lazy Spawn)한다.

            if nonblocking_yt_stream:
                media_info = MediaInfo(
                    path=video_path,
                    duration_sec=float(self.options.media_duration_sec),
                    has_audio=True,
                )
            else:
                if audio_prepare_thread is not None and audio_prepare_thread.is_alive():
                    self._emit_work_progress(
                        "extract",
                        1,
                        "유튜브 원어 오디오 트랙 고속 수신 마무리 중...",
                        chunk_percent=8,
                    )
                    audio_prepare_thread.join()

                if audio_prepare_err[0] is not None:
                    logger.warning("유튜브 오디오 로컬 프리페치 실패 (스트림 직접 추출 폴백): %s", audio_prepare_err[0])

                audio_source = self._active_audio_source()
                try:
                    media_info = self._audio.probe(audio_source)
                except Exception:
                    if self.options.audio_url_refresher and self.options.audio_source_url:
                        refreshed = self.options.audio_url_refresher()
                        if refreshed:
                            self.options.audio_source_url = refreshed
                            audio_source = refreshed
                            media_info = self._audio.probe(audio_source)
                        else:
                            raise
                    else:
                        raise
            if not media_info.has_audio:
                raise RuntimeError(f"영상에 오디오 트랙이 없습니다: {display_name}")

            with self._cond:
                resolved_dur = float(media_info.duration_sec or self.options.media_duration_sec or 0.1)
                self.duration_sec = max(0.1, resolved_dur)

            self._emit_work_progress(
                "probe",
                1,
                f"영상 분석 완료 (길이 {self._fmt_mmss(self.duration_sec)}) · 실시간 자막 시작",
                chunk_percent=8,
            )

            preset = ASR_PRESETS.get(self._active_asr_preset, ASR_PRESETS["accurate_v3"])
            preset_label = str(preset.get("label") or self._active_asr_preset or "ASR").strip()
            with self._cond:
                self.subtitle_source_kind = "asr"
                if self._auto_route_resolved and is_auto_asr_routing_eligible(self.options):
                    self.subtitle_source_label = f"음성인식 (자동 · {self._active_asr_label})"
                else:
                    self.subtitle_source_label = f"음성인식 ({preset_label})"
            audio_filter = preset.get("audio_filter") if self.options.apply_audio_filter else None
            model_cache_key = translation_cache_identity(self.options, self._settings)
            temp_dir = self._settings.resolve_path(self._settings.temp_dir) / f"live_{self.session_id}"
            temp_dir.mkdir(parents=True, exist_ok=True)

            self._emit_status(
                LiveSessionStatus.STREAMING,
                f"초기 {self._batch_scheduler.current_target()}문장 우선 실시간 자막 생성 시작",
            )

            while True:
                with self._cond:
                    if self.stop_flag:
                        break
                    has_work = self._has_pending_work_locked()
                    plan = self._plan_next_chunk_locked() if has_work else None
                    if plan is None:
                        self.current_chunk = None
                        all_covered = (
                            self.duration_sec > 0
                            and self._intervals.covered_span_in_range(0.0, self.duration_sec)
                            >= self.duration_sec - 0.5
                        )
                        if not has_work and (self._is_full_mode or all_covered):
                            break_completed = True
                        else:
                            break_completed = False
                    else:
                        break_completed = False
                if plan is None and break_completed:
                    if self._tier2_worker is not None:
                        self._tier2_queue.join()
                    self._prefetcher.clear()
                    self._promote_domain_memory_on_completion()
                    self._persist_state(is_completed=True)
                    gpu = get_gpu_status()
                    with self._cond:
                        self.status = LiveSessionStatus.COMPLETED
                        ahead = round(self._intervals.buffered_ahead(self.playback_sec), 1)
                        cur_policy = self._current_policy_locked()
                        fb_count = sum(1 for s in self._segments if getattr(s, "tier", "") == "fallback")
                        fb_note = f" · 미번역 {fb_count}문장" if fb_count > 0 else ""
                        self._publish_locked(
                            {
                                "type": "status",
                                "session_id": self.session_id,
                                "status": self.status.value,
                                "message": (
                                    f"전체 영상 자막 생성 완료 (100% · {len(self._segments)}문장{fb_note}) · "
                                    ".SMI/.SRT 저장 가능"
                                ),
                                "fallback_count": fb_count,
                                "position_sec": round(self.playback_sec, 2),
                                "duration_sec": round(self.duration_sec, 2),
                                "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
                                "lookahead_sec": self.options.lookahead_sec,
                                "buffered_ahead_sec": ahead,
                                "buffer_percent": 100,
                                "covered_intervals": self._intervals.to_list(),
                                "batch_target": cur_policy.target_count,
                                "batch_label": "전체 완료",
                                "subtitle_source_kind": self.subtitle_source_kind,
                                "subtitle_source_label": self.subtitle_source_label,
                                "saved_bytes": self.saved_compressed_bytes,
                                "segment_count": len(self._segments),
                                "gpu_used_vram_mb": gpu.used_vram_mb,
                                "gpu_total_vram_mb": gpu.total_vram_mb,
                            }
                        )
                        self._close_subscribers_locked()
                    break

                need_pause_persist = False
                with self._cond:
                    if self.stop_flag:
                        break
                    if plan is None:
                        if not has_work and self.status != LiveSessionStatus.PAUSED_LOOKAHEAD:
                            self.status = LiveSessionStatus.PAUSED_LOOKAHEAD
                            need_pause_persist = True
                            ahead = round(self._intervals.buffered_ahead(self.playback_sec), 1)
                            cur_policy = self._current_policy_locked()
                            msg = (
                                f"선행 자막 버퍼 확보 완료 (+{ahead}초) · 재생/스킵 대기 중"
                                if self._horizon_locked() < self.duration_sec - 0.1
                                else "현재 위치부터 영상 끝까지 자막 준비 완료 · 스킵 대기 중"
                            )
                            gpu = get_gpu_status()
                            self._publish_locked(
                                {
                                    "type": "status",
                                    "session_id": self.session_id,
                                    "status": self.status.value,
                                    "message": msg,
                                    "position_sec": round(self.playback_sec, 2),
                                    "duration_sec": round(self.duration_sec, 2),
                                    "buffer_mode": "lookahead_3m",
                                    "lookahead_sec": self.options.lookahead_sec,
                                    "buffered_ahead_sec": ahead,
                                    "buffer_percent": self._compute_lookahead_percent_locked(),
                                    "covered_intervals": self._intervals.to_list(),
                                    "batch_target": cur_policy.target_count,
                                    "batch_label": cur_policy.label,
                                    "saved_bytes": self.saved_compressed_bytes,
                                    "segment_count": len(self._segments),
                                    "gpu_used_vram_mb": gpu.used_vram_mb,
                                    "gpu_total_vram_mb": gpu.total_vram_mb,
                                }
                            )
                if plan is None:
                    if need_pause_persist:
                        self._persist_state()
                    with self._cond:
                        self._cond.wait(timeout=1.0)
                    continue

                with self._cond:
                    if self.stop_flag:
                        break
                    self.current_chunk = (plan.chunk_start, plan.chunk_end)
                    self.status = LiveSessionStatus.STREAMING
                    covered_now = self._intervals.buffered_ahead(self.playback_sec)

                self._yield_for_gpu_tts(plan, covered_now)
                if self._is_stale(plan.epoch_gen):
                    continue

                for _attempt in range(2):
                    try:
                        self._process_chunk(
                            plan=plan,
                            video_path=video_path,
                            temp_dir=temp_dir,
                            audio_filter=audio_filter,
                            translator=translator,
                            model_cache_key=model_cache_key,
                        )
                        break
                    except Exception as chunk_exc:
                        err_lower = str(chunk_exc).lower()
                        is_cuda_err = any(
                            tok in err_lower
                            for tok in ("cuda", "out of memory", "cublas", "cudnn", "invalid device", "parallel_for")
                        )
                        if _attempt == 0 and is_cuda_err and not self._is_stale(plan.epoch_gen):
                            logger.warning(
                                "GPU CUDA 오류 감지 (%s) -> 번역·ASR 모델 VRAM 해제 후 단일 스트림 안전 재시도: %s",
                                self.session_id,
                                chunk_exc,
                            )
                            self._force_single_stream_asr = True
                            active_asr_for_unload = self._active_asr_engine[1] if self._active_asr_engine else None
                            for eng in (translator, active_asr_for_unload):
                                if eng is None:
                                    continue
                                try:
                                    eng.unload()
                                except Exception:
                                    pass
                            release_cuda_memory()
                            with self._cond:
                                retry_pct = self._compute_lookahead_percent_locked()
                            self._emit_work_progress(
                                "asr",
                                retry_pct,
                                "GPU 메모리 부족 감지 — 모델 메모리 정리 후 안전 재시도 중...",
                                chunk_start=plan.chunk_start,
                                chunk_end=plan.chunk_end,
                            )
                            continue
                        raise

                with self._cond:
                    self.current_chunk = None

        except Exception as exc:
            logger.exception("실시간 플레이어 세션 오류 (%s): %s", self.session_id, exc)
            with self._cond:
                self.status = LiveSessionStatus.FAILED
                self.error = str(exc)
                self._publish_locked(
                    {
                        "type": "error",
                        "session_id": self.session_id,
                        "status": LiveSessionStatus.FAILED.value,
                        "message": f"오류: {exc}",
                    }
                )
        finally:
            self._stop_tier2_worker(wait=True)
            self._prefetcher.clear()
            if self.stop_flag and self._persistence_enabled:
                self._persist_state()
            with self._cond:
                self._close_subscribers_locked()
            shutil.rmtree(
                self._settings.resolve_path(self._settings.temp_dir) / f"live_{self.session_id}",
                ignore_errors=True,
            )

    def _get_active_asr_engine(self) -> Any:
        backend = self._active_asr_backend
        if self._active_asr_engine is None or self._active_asr_engine[0] != backend:
            self._active_asr_engine = (backend, self._asr_registry.get_engine(backend))
        return self._active_asr_engine[1]

    def _process_chunk(
        self,
        *,
        plan: _ChunkPlan,
        video_path: Path,
        temp_dir: Path,
        audio_filter: Optional[str],
        translator: Any,
        model_cache_key: str,
    ) -> None:
        overlap = float(self.options.chunk_overlap_sec) if plan.chunk_start > 0 else 0.0
        extract_start = max(0.0, plan.chunk_start - overlap)
        extract_dur = max(0.5, plan.chunk_end - extract_start)
        wav_path = temp_dir / f"chunk_{plan.epoch_gen}_{int(plan.chunk_start * 100)}.wav"

        if self._is_stale(plan.epoch_gen):
            return

        raw_range = f"{self._fmt_mmss(plan.chunk_start)}~{self._fmt_mmss(plan.chunk_end)}"
        range_txt = f"이전 구간 백필 {raw_range}" if plan.is_backfill else raw_range
        chunk_span = max(0.5, float(plan.chunk_end) - float(plan.chunk_start))
        extract_done = False
        asr_done_sec = float(plan.chunk_start)
        trans_done_sec = float(plan.chunk_start)
        last_local_ratio = 0.04

        def current_progress(trans_inflight_end: Optional[float] = None) -> tuple[int, int]:
            nonlocal last_local_ratio
            ex_w = 0.10 if extract_done else 0.04
            asr_pos = max(float(plan.chunk_start), min(float(plan.chunk_end), asr_done_sec))
            eff_trans = max(float(plan.chunk_start), min(float(plan.chunk_end), trans_done_sec))
            if trans_inflight_end is not None:
                clamped_end = min(float(plan.chunk_end), float(trans_inflight_end))
                if clamped_end > eff_trans:
                    eff_trans = eff_trans + 0.5 * (clamped_end - eff_trans)
            asr_w = 0.45 * ((asr_pos - float(plan.chunk_start)) / chunk_span)
            trans_w = 0.45 * ((eff_trans - float(plan.chunk_start)) / chunk_span)
            ratio = max(last_local_ratio, max(0.0, min(1.0, ex_w + asr_w + trans_w)))
            last_local_ratio = ratio
            with self._cond:
                overall = self._compute_lookahead_percent_locked(
                    chunk_start=plan.chunk_start,
                    chunk_end=plan.chunk_end,
                    local_ratio=ratio,
                )
            chunk_pct = max(8, min(98, int(round(8 + 90 * ratio))))
            return max(1, overall), chunk_pct

        prefetched_wav = self._prefetcher.take(plan.epoch_gen, plan.chunk_start, plan.chunk_end)
        if prefetched_wav is not None and prefetched_wav.exists():
            wav_path = prefetched_wav
        else:
            init_pct, init_chunk_pct = current_progress()
            self._emit_work_progress(
                "extract",
                init_pct,
                f"[1/3] 오디오 추출 중 ({range_txt})",
                chunk_percent=init_chunk_pct,
                chunk_start=plan.chunk_start,
                chunk_end=plan.chunk_end,
            )

            self._extract_wav_with_refresh(
                wav_path,
                audio_filter=audio_filter,
                start_sec=extract_start,
                duration_sec=extract_dur,
            )
        extract_done = True

        try:
            if self._is_stale(plan.epoch_gen):
                return

            if (
                (plan.chunk_end - plan.chunk_start) >= 6.5
                and (self.duration_sec <= 0.0 or plan.chunk_end < self.duration_sec - 0.5)
            ):
                snapped_local_dur = snap_chunk_wav_to_tail_silence(
                    wav_path,
                    min_chunk_sec=overlap + 5.0,
                )
                if snapped_local_dur is not None:
                    snapped_global_end = round(extract_start + snapped_local_dur, 3)
                    if plan.chunk_start + 5.0 <= snapped_global_end < plan.chunk_end - 0.15:
                        plan.chunk_end = snapped_global_end
                        chunk_span = max(0.5, float(plan.chunk_end) - float(plan.chunk_start))
                        raw_range = f"{self._fmt_mmss(plan.chunk_start)}~{self._fmt_mmss(plan.chunk_end)}"
                        range_txt = f"이전 구간 백필 {raw_range}" if plan.is_backfill else raw_range
                        with self._cond:
                            if self.generation_id == plan.epoch_gen:
                                self.current_chunk = (plan.chunk_start, plan.chunk_end)
                                self._last_planned_end = plan.chunk_end

            next_plan: Optional[_ChunkPlan] = None
            if self._supports_bulk_ramp():
                with self._cond:
                    if not self.stop_flag and self.generation_id == plan.epoch_gen:
                        next_plan = self._predict_next_chunk_locked(plan)
            if next_plan is not None:
                next_ov = float(self.options.chunk_overlap_sec) if next_plan.chunk_start > 0 else 0.0
                next_ex_start = max(0.0, next_plan.chunk_start - next_ov)
                next_ex_dur = max(0.5, next_plan.chunk_end - next_ex_start)
                next_wav = temp_dir / f"prefetch_{next_plan.epoch_gen}_{int(next_plan.chunk_start * 100)}.wav"
                self._prefetcher.start_prefetch(
                    epoch_gen=next_plan.epoch_gen,
                    chunk_start=next_plan.chunk_start,
                    chunk_end=next_plan.chunk_end,
                    video_path=self._active_audio_source(),
                    wav_path=next_wav,
                    audio_filter=audio_filter,
                    extract_start=next_ex_start,
                    extract_dur=next_ex_dur,
                    chunk_extractor=self.options.chunk_audio_extractor,
                )

            bulk_asr_batch = (
                1
                if self._force_single_stream_asr
                else (
                    max(1, int(getattr(self._settings, "live_full_asr_batch_size", 4)))
                    if plan.use_bulk_pipeline
                    else 1
                )
            )
            # Confirm the selected audio before choosing an ASR engine, with video metadata as a fallback.
            initial_route = None
            if is_auto_asr_routing_eligible(self.options) and not self._auto_route_resolved:
                decision = probe_initial_asr_route(
                    self.options,
                    wav_path=wav_path,
                    settings=self._settings,
                    use_youtube_info=True,
                    use_audio_lid=True,
                    lid_detector_getter=get_shared_language_detector,
                )
                if decision is not None and self._apply_auto_asr_route(decision):
                    initial_route = decision
                    logger.info(
                        "LivePlayerSession %s: 초반 음성 LID(%s · %s) → %s (%s) 무스왑 자동 선택",
                        self.session_id,
                        decision.detected_language,
                        decision.detail,
                        decision.asr_preset,
                        decision.asr_backend,
                    )

            with self._cond:
                effective_source_lang = self._locked_source_lang or self.options.source_lang
                active_asr_backend = self._active_asr_backend
                active_asr_preset = self._active_asr_preset

            asr_engine = self._get_active_asr_engine()

            # Whisper consumes hotwords as decoder text. Feeding its own inferred
            # glossary back into later chunks can replace dialogue with that list.
            include_auto_terms = active_asr_backend != "faster_whisper"
            asr_opts = PipelineOptions(
                video_path=video_path,
                asr_backend=active_asr_backend,
                asr_preset=active_asr_preset,
                asr_model=self.options.asr_model,
                source_lang=effective_source_lang,
                target_lang=self._effective_target_lang(self.detected_language),
                translator_backend=self.options.translator_backend,
                translator_model=self.options.translator_model,
                device=self.options.device,
                compute_type=self._resolve_live_compute_type(),
                bilingual=self.options.bilingual,
                apply_audio_filter=self.options.apply_audio_filter,
                enable_hallucination_filter=self.options.enable_hallucination_filter,
                max_line_chars=self.options.max_line_chars,
                use_translation_cache=self.options.use_translation_cache,
                asr_batch_size=bulk_asr_batch,
                glossary=self._effective_glossary(include_auto=include_auto_terms),
                media_title=self.options.media_title,
                media_context=getattr(self.options, "media_context", None),
                asr_initial_prompt=getattr(self.options, "asr_initial_prompt", ""),
                asr_hotwords=self._effective_asr_hotwords(include_auto=include_auto_terms),
            )

            pending_chunk_lang: Optional[tuple[str, float]] = None
            chunk_lang_committed = False
            chunk_emitted_count = 0
            chunk_speech_chars = 0
            is_mixed_mode = str(self.options.source_lang or "").strip().lower() == "mixed"

            def on_lang(lang: str, prob: float) -> None:
                nonlocal pending_chunk_lang
                if is_mixed_mode:
                    return
                clean_lang = (lang or "").strip().lower()
                if not clean_lang or clean_lang in ("auto", "mixed"):
                    return
                pending_chunk_lang = (clean_lang, float(prob or 0.0))

            def _commit_chunk_detected_language() -> None:
                nonlocal chunk_lang_committed
                if is_mixed_mode or chunk_lang_committed or pending_chunk_lang is None:
                    return
                raw_lang, raw_prob = pending_chunk_lang
                outcome = self._lang_lock_tracker.record_chunk_result(
                    raw_lang,
                    raw_prob,
                    emitted_segments=chunk_emitted_count,
                    speech_chars=chunk_speech_chars,
                )
                if not outcome.accepted:
                    return
                chunk_lang_committed = True
                should_route_after_lock = False
                with self._cond:
                    self.detected_language = outcome.language
                    if outcome.newly_locked:
                        self._locked_source_lang = outcome.language
                        if is_auto_asr_routing_eligible(self.options) and not self._auto_route_resolved:
                            should_route_after_lock = True
                        else:
                            self._publish_locked(
                                {
                                    "type": "language_detected",
                                    "detected_language": outcome.language,
                                    "effective_target_lang": self._effective_target_lang(outcome.language),
                                    "probability": round(outcome.probability, 3),
                                    "locked": True,
                                    "resolved_asr_backend": self._active_asr_backend,
                                    "resolved_asr_preset": self._active_asr_preset,
                                    "resolved_asr_label": self._active_asr_label,
                                    "subtitle_source_kind": self.subtitle_source_kind,
                                    "subtitle_source_label": self.subtitle_source_label,
                                }
                            )
                if should_route_after_lock:
                    decision = resolve_auto_asr_route(
                        outcome.language,
                        confidence=max(outcome.probability, 0.70),
                        source="asr_detect",
                        detail=f"음성인식 자동 감지({outcome.language})",
                        settings=self._settings,
                    )
                    self._apply_auto_asr_route(decision, publish_event=True)
                if outcome.newly_locked:
                    logger.info(
                        "LivePlayerSession %s: 원어 자동 감지 확정 → %s (신뢰도 %.1f%% · 활성 ASR=%s)",
                        self.session_id,
                        outcome.language,
                        outcome.probability * 100.0,
                        self._active_asr_preset,
                    )

            pending_batch: list[AsrSegment] = []
            pending_started_at: Optional[float] = None
            pending_chars: int = 0
            repeat_filter = RepeatedSpeechFilter()
            with self._cond:
                has_word_anchor = self._word_boundary.has_continuous_anchor(plan.chunk_start)
                is_final_chunk = self._is_chunk_tail_final_locked(plan)
            leading_reconciled = False

            def current_batch_context() -> tuple[float, bool, float]:
                with self._cond:
                    pb = self.playback_sec
                    paused = self.is_paused
                    covered_ahead = self._intervals.buffered_ahead(pb)
                inflight_ahead = (
                    max(0.0, max(asr_done_sec, trans_done_sec) - pb)
                    if not plan.is_backfill
                    else 0.0
                )
                return max(covered_ahead, inflight_ahead), paused, pb

            def normalize_segment(seg: AsrSegment, seq_index: int) -> Optional[AsrSegment]:
                g_start = extract_start + float(seg.start_sec)
                g_end = extract_start + float(seg.end_sec)
                use_word_ssot = bool(getattr(seg, "words", None)) and has_word_anchor
                if overlap > 0 and not use_word_ssot and (
                    g_end <= plan.chunk_start + 0.10
                    or (
                        g_start < plan.chunk_start - 0.15
                        and g_end <= plan.chunk_start + 0.45
                        and (plan.chunk_start - g_start) >= 0.72 * max(0.1, g_end - g_start)
                    )
                ):
                    return None
                text = seg.text.strip()
                if self.options.enable_hallucination_filter:
                    seg_dur = max(0.0, float(seg.end_sec) - float(seg.start_sec))
                    if is_hallucinated_text(text) or is_low_confidence_filler(
                        text, seg.avg_logprob, seg.no_speech_prob, duration_sec=seg_dur
                    ):
                        return None
                    text = normalize_repetitions(text)
                    if repeat_filter.is_duplicate(text, seg):
                        return None
                speaker_label = ""
                speaker_gender = ""
                speaker_voice_id = ""
                if self._speaker_clusterer is not None:
                    spk_prof = self._speaker_clusterer.assign_profile_from_wav_slice(
                        wav_path,
                        local_start_sec=float(seg.start_sec),
                        local_end_sec=float(seg.end_sec),
                    )
                    speaker_label = spk_prof.speaker
                    speaker_gender = spk_prof.gender
                    speaker_voice_id = spk_prof.voice_id
                self._maybe_capture_tts_ref_from_wav(
                    speaker=speaker_label or "S1",
                    wav_path=wav_path,
                    local_start_sec=float(seg.start_sec),
                    local_end_sec=float(seg.end_sec),
                    source_text=text,
                )
                seg_onset = getattr(seg, "speech_onset_sec", None)
                g_onset = (
                    round(extract_start + float(seg_onset), 3)
                    if seg_onset is not None
                    else round(g_start, 3)
                )
                return AsrSegment(
                    index=seq_index,
                    start_sec=g_start,
                    end_sec=g_end,
                    text=text,
                    language=seg.language or self.detected_language,
                    avg_logprob=seg.avg_logprob,
                    no_speech_prob=seg.no_speech_prob,
                    words=[AsrWord(word.text, word.start_sec + extract_start, word.end_sec + extract_start,
                                   word.probability) for word in seg.words],
                    speaker=speaker_label,
                    speaker_gender=speaker_gender,
                    voice_id=speaker_voice_id,
                    speech_onset_sec=g_onset,
                )

            def translate_and_publish_batch(
                batch_segs: list[AsrSegment],
                *,
                batch_target: int,
                batch_label: str,
                trans_msg: str,
                flush_reason: str,
                advance_scheduler: bool,
                queue_wait_ms: Optional[float] = None,
            ) -> None:
                nonlocal asr_done_sec, trans_done_sec
                if not batch_segs or self._is_stale(plan.epoch_gen):
                    return
                if queue_wait_ms is not None:
                    with self._cond:
                        self._queue_wait_latency.record(queue_wait_ms)
                batch_segs = coalesce_asr_segments(batch_segs, max_latin_chars=128)
                if not batch_segs:
                    return
                with self._cond:
                    first_st = float(batch_segs[0].start_sec)
                    prev_cands = [s for s in self._segments if float(s.end_sec) <= first_st + 0.45]
                    prev_pub_seg = max(prev_cands, key=lambda s: float(s.end_sec)) if prev_cands else None
                    context_copy = list(self._context_history[-6:])
                batch_segs = trim_batch_leading_overlap_against_prev(prev_pub_seg, batch_segs)
                batch_used = len(batch_segs)
                batch_end = max(
                    trans_done_sec,
                    min(float(plan.chunk_end), max(float(s.end_sec) for s in batch_segs)),
                )
                asr_done_sec = max(asr_done_sec, batch_end)

                tr_pct, tr_chunk_pct = current_progress(trans_inflight_end=batch_end)
                self._emit_work_progress(
                    "translate",
                    tr_pct,
                    trans_msg,
                    chunk_percent=tr_chunk_pct,
                    chunk_start=plan.chunk_start,
                    chunk_end=plan.chunk_end,
                    asr_detected=batch_used,
                    batch_target=batch_target,
                    batch_label=batch_label,
                )

                eff_tgt = self._effective_target_lang(self.detected_language)
                tier2_async = (
                    bool(self.options.reflection_pass)
                    and getattr(translator, "translator_id", "") != "passthrough"
                    and not is_same_language_passthrough(self.detected_language, eff_tgt, batch_segs)
                    and callable(getattr(translator, "refine_batch", None))
                )
                draft_subs_for_tier2: list[SubtitleSegment] = []
                context_subs: list[SubtitleSegment] = []
                batch_advanced = False

                def _emit_batch_subs(partial_subs: list[SubtitleSegment], *, is_final_tail: bool = False) -> None:
                    nonlocal trans_done_sec, batch_advanced
                    if not partial_subs or self._is_stale(plan.epoch_gen):
                        return
                    for sub in partial_subs:
                        sub.translated_text = wrap_korean_subtitle(
                            sub.translated_text,
                            max_line_chars=self.options.max_line_chars,
                            target_lang=eff_tgt,
                        )
                    seg_max_end = min(float(plan.chunk_end), max(float(s.end_sec) for s in partial_subs))
                    if is_final_tail:
                        seg_max_end = max(seg_max_end, batch_end)
                    trans_done_sec = max(trans_done_sec, seg_max_end)
                    done_pct, done_chunk_pct = current_progress()
                    gpu = get_gpu_status(refresh=False)

                    with self._cond:
                        if self.stop_flag or self.generation_id != plan.epoch_gen:
                            return
                        # A later parallel group may finish before an earlier one.
                        # Publish its cue now, but commit coverage only once the batch finishes.
                        covered_snapshot = self._intervals.to_list()
                        updated_existing: list[SubtitleSegment] = []
                        added = self._merge_and_collect_new_locked(
                            partial_subs,
                            updated_out=updated_existing,
                        )
                        for upd in updated_existing:
                            self._publish_locked(
                                {
                                    "type": "subtitle_update",
                                    "session_id": self.session_id,
                                    "segment": upd.to_dict(),
                                }
                            )
                        context_subs.extend(added)
                        if advance_scheduler and not batch_advanced:
                            self._batch_scheduler.advance()
                            batch_advanced = True
                        next_ahead = max(
                            self._intervals.buffered_ahead(self.playback_sec),
                            max(0.0, trans_done_sec - self.playback_sec) if not plan.is_backfill else 0.0,
                        )
                        next_policy = self._batch_scheduler.select_policy(
                            effective_ahead_sec=next_ahead,
                            is_paused=self.is_paused,
                            is_backfill=plan.is_backfill,
                        )
                        pub_target = next_policy.target_count if advance_scheduler else batch_target
                        pub_label = next_policy.label if advance_scheduler else batch_label
                        for sub in added:
                            if tier2_async and sub.tier == "draft":
                                draft_subs_for_tier2.append(sub)
                            self._publish_locked(
                                {
                                    "type": "subtitle_segment",
                                    "session_id": self.session_id,
                                    "segment": sub.to_dict(),
                                    "batch_used": batch_used,
                                    "batch_target": pub_target,
                                    "next_batch_target": pub_target,
                                    "batch_label": pub_label,
                                    "flush_reason": flush_reason,
                                    "percent": done_pct,
                                    "chunk_percent": done_chunk_pct,
                                    "covered_intervals": covered_snapshot,
                                    "segment_count": len(self._segments),
                                    "gpu_used_vram_mb": gpu.used_vram_mb,
                                    "gpu_total_vram_mb": gpu.total_vram_mb,
                                }
                            )

                self._ensure_auto_register_resolved(
                    fallback_segments=batch_segs,
                    source_lang=self.detected_language,
                    sample_source="first_asr_chunk",
                )
                if self.detected_language == "ja" or any(
                    str(getattr(seg, "language", "") or "").lower().split("-")[0] == "ja"
                    for seg in batch_segs
                ):
                    if self._sato_references:
                        batch_segs = [resolve_sugar(seg, self._sato_references) for seg in batch_segs]
                    if self._application_references:
                        batch_segs = [resolve_application(seg, self._application_references) for seg in batch_segs]
                with self._cond:
                    adaptive_chunk = self._evaluate_adaptive_policy_locked()
                    if adaptive_chunk.defer_low_risk_reflection:
                        self._deferred_low_risk_reflection_count += 1
                t_tr_start = time.perf_counter()
                try:
                    translate_chunk_with_cache(
                        batch_segs,
                        translator,
                        self._cache,
                        source_lang=self.detected_language,
                        target_lang=eff_tgt,
                        model_cache_key=model_cache_key,
                        use_cache=self.options.use_translation_cache,
                        context_before=context_copy,
                        max_line_chars=self.options.max_line_chars,
                        glossary=self._effective_glossary(source_texts=[seg.text for seg in batch_segs]),
                        explicit_glossary=self.options.glossary,
                        reflection_pass=False if tier2_async else self.options.reflection_pass,
                        selective_reflection=(
                            not tier2_async
                            and not bool(self.options.reflection_pass)
                            and bool(getattr(self.options, "selective_reflection", True))
                        ),
                        defer_low_risk_reflection=adaptive_chunk.defer_low_risk_reflection,
                        on_partial_translated=lambda subs: _emit_batch_subs(subs, is_final_tail=False),
                        default_tier="draft" if tier2_async else "final",
                        defer_cache_write=tier2_async,
                        register_tracker=self._register_tracker,
                        concise_dubbing=bool(getattr(self.options, "concise_dubbing", False)),
                        timing_fit=bool(getattr(self.options, "timing_fit", True)),
                        video_title=str(getattr(self.options, "media_title", "") or ""),
                        media_context=str(getattr(self.options, "media_context", "") or ""),
                        topic_premise=self._topic_premise,
                        dynamic_word_senses=tuple(self._dynamic_word_senses),
                        term_ledger=self._term_ledger,
                        merge_clause_pairs=True,
                        cancel_check=lambda: self._is_stale(plan.epoch_gen),
                        allow_unresolved_fallback=True,
                        dub_duration_predictor=self._resolve_dub_duration_predictor(),
                    )
                    with self._cond:
                        self._consecutive_translation_failures = 0
                        self._has_successful_translation = True
                        self._translate_latency.record((time.perf_counter() - t_tr_start) * 1000.0)
                except TranslationResponseError as tr_exc:
                    if self._is_stale(plan.epoch_gen):
                        return
                    fallback_subs = self._recover_translation_batch_error(
                        batch_segs,
                        tr_exc,
                        source_lang=self.detected_language,
                        target_lang=eff_tgt,
                        chunk_start=plan.chunk_start,
                        chunk_end=plan.chunk_end,
                    )
                    _emit_batch_subs(fallback_subs, is_final_tail=True)

                if self._is_stale(plan.epoch_gen):
                    return
                with self._cond:
                    self._asr_latency.record((time.perf_counter() - t_asr_chunk_start) * 1000.0)
                    self._asr_intervals.add(plan.chunk_start, plan.chunk_end)
                    self._observe_stage_rates_locked()

                with self._cond:
                    if self.stop_flag or self.generation_id != plan.epoch_gen:
                        return
                    trans_done_sec = max(trans_done_sec, batch_end)
                    self._asr_intervals.add(plan.chunk_start, max(asr_done_sec, batch_end))
                    self._intervals.add(plan.chunk_start, trans_done_sec)
                    self._observe_stage_rates_locked()
                    for sub in sorted(context_subs, key=lambda s: (s.start_sec, s.index)):
                        if getattr(sub, "tier", "") == "fallback":
                            continue
                        entry = format_bilingual_context_entry(
                            sub.source_text, sub.translated_text, getattr(sub, "speaker", "")
                        )
                        if entry:
                            self._context_history.append(entry)
                    self._context_history = self._context_history[-8:]
                    if advance_scheduler and not batch_advanced:
                        self._batch_scheduler.advance()
                        batch_advanced = True

                self._maybe_persist_incremental(min_interval_sec=4.0)
                self._maybe_start_auto_glossary(translator, plan.epoch_gen)

                if tier2_async and draft_subs_for_tier2:
                    self._enqueue_tier2(
                        plan.epoch_gen,
                        draft_subs_for_tier2,
                        context_copy,
                        translator,
                        model_cache_key,
                        self.detected_language,
                        eff_tgt,
                    )

            def flush_batch(flush_reason: str = "end_of_chunk") -> None:
                nonlocal pending_started_at, pending_chars, leading_reconciled
                if not pending_batch or self._is_stale(plan.epoch_gen):
                    return
                eff_ahead, paused, _pb = current_batch_context()
                with self._cond:
                    used_policy = self._batch_scheduler.select_policy(
                        effective_ahead_sec=eff_ahead,
                        is_paused=paused,
                        is_backfill=plan.is_backfill,
                    )
                carry_orphan = None
                tail_seg = pending_batch[-1]
                tail_txt = (getattr(tail_seg, "text", "") or "").strip()
                tail_tokens = tail_txt.rstrip(".,!?;:\"' ").split() if tail_txt else []
                tail_dur = max(
                    0.0,
                    float(getattr(tail_seg, "end_sec", 0.0) or 0.0)
                    - float(getattr(tail_seg, "start_sec", 0.0) or 0.0),
                )
                tail_dangling = bool(
                    flush_reason != "end_of_chunk"
                    and tail_tokens
                    and not ends_with_sentence_punct(tail_txt)
                    and (
                        (
                            len(tail_txt) <= 65
                            and (
                                tail_tokens[-1].lower() in EN_DANGLING_TAIL_WORDS
                                or has_unfinished_english_quantity(tail_seg)
                            )
                        )
                        or (
                            len(tail_tokens) >= 2
                            and not is_standalone_short_utterance(tail_txt)
                            and (
                                (len(tail_txt) <= 85 and tail_dur <= 3.6)
                                or (
                                    not tail_txt.endswith((",", ";", ":"))
                                    and len(tail_txt) <= 95
                                    and tail_dur <= 4.6
                                )
                            )
                        )
                    )
                )
                if (
                    flush_reason != "end_of_chunk"
                    and len(pending_batch) >= 2
                    and (is_stitch_orphan_segment(tail_seg) or tail_dangling)
                ):
                    carry_orphan = pending_batch.pop()

                batch_to_send = list(pending_batch)
                if has_word_anchor and not leading_reconciled:
                    batch_to_send = self._word_boundary.reconcile_leading_segments(
                        batch_to_send,
                        chunk_start=plan.chunk_start,
                        language=self.detected_language,
                    )
                    leading_reconciled = True
                if flush_reason == "end_of_chunk":
                    batch_to_send = self._word_boundary.apply_trailing_holdback(
                        batch_to_send,
                        chunk_end=plan.chunk_end,
                        is_final_chunk=is_final_chunk,
                        language=self.detected_language,
                    )
                else:
                    self._word_boundary.record_committed_segments(batch_to_send)

                batch_used = len(batch_to_send)
                if batch_used > 0:
                    is_local_llm = getattr(translator, "translator_id", "") == "llm_local"
                    llm_loaded = bool(getattr(translator, "is_loaded", False))
                    if is_local_llm and not llm_loaded:
                        trans_msg = f"[3/3] 선택한 로컬 번역 모델 로드 및 {batch_used}문장 번역 중..."
                    else:
                        trans_msg = f"[3/3] {batch_used}문장 한국어 문맥 번역 중 ({range_txt})..."
                    self._yield_for_gpu_tts(plan, eff_ahead)
                    q_wait_ms = (
                        (time.monotonic() - pending_started_at) * 1000.0
                        if pending_started_at is not None
                        else None
                    )
                    translate_and_publish_batch(
                        batch_to_send,
                        batch_target=used_policy.target_count,
                        batch_label=used_policy.label,
                        trans_msg=trans_msg,
                        flush_reason=flush_reason,
                        advance_scheduler=True,
                        queue_wait_ms=q_wait_ms,
                    )
                pending_batch.clear()
                if carry_orphan is not None:
                    pending_batch.append(carry_orphan)
                    pending_started_at = time.monotonic()
                    pending_chars = len(carry_orphan.text)
                else:
                    pending_started_at = None
                    pending_chars = 0

            asr_loaded = getattr(asr_engine, "_model", None) is not None
            if plan.use_bulk_pipeline:
                asr_msg = f"[2/3] 고속 일괄 GPU 음성 인식 중 ({range_txt})..."
            elif asr_loaded:
                asr_msg = f"[2/3] GPU 음성 인식 분석 중 ({range_txt})..."
            else:
                asr_msg = f"[2/3] GPU 음성인식 모델 로드 및 첫 음성 탐색 중 ({range_txt})..."
            asr_start_pct, asr_start_chunk_pct = current_progress()
            self._emit_work_progress(
                "asr",
                asr_start_pct,
                asr_msg,
                chunk_percent=asr_start_chunk_pct,
                chunk_start=plan.chunk_start,
                chunk_end=plan.chunk_end,
                asr_detected=0,
                batch_label="일괄 고속" if plan.use_bulk_pipeline else None,
            )

            asr_callbacks = {
                "on_detected_language": on_lang,
                "cancel_check": lambda: self._is_stale(plan.epoch_gen),
            }
            if (
                plan.is_epoch_first and not plan.is_backfill
                and initial_route is not None and initial_route.selected_audio_confidence >= 0.90
                and isinstance(asr_engine, (FasterWhisperAsrAdapter, ParakeetOnnxAsrAdapter))
            ):
                def on_model_ready() -> None:
                    if not self._is_stale(plan.epoch_gen):
                        self._maybe_start_lazy_warmup(
                            translator, source_lang_hint=effective_source_lang, after_asr_ready=True,
                        )

                asr_callbacks["on_model_ready"] = on_model_ready

            t_asr_chunk_start = time.perf_counter()
            if plan.use_bulk_pipeline:
                bulk_segments: list[AsrSegment] = []
                last_asr_emit_at = time.monotonic()
                for seg in asr_engine.transcribe_stream(
                    wav_path,
                    asr_opts,
                    **asr_callbacks,
                ):
                    if self._is_stale(plan.epoch_gen):
                        return
                    norm = normalize_segment(seg, len(bulk_segments) + 1)
                    if norm is None:
                        continue
                    bulk_segments.append(norm)
                    chunk_emitted_count += 1
                    chunk_speech_chars += len(norm.text.strip())
                    _commit_chunk_detected_language()
                    self._maybe_start_lazy_warmup(
                        translator,
                        source_lang_hint=norm.language or self.detected_language or effective_source_lang,
                        sample_segments=[norm],
                    )
                    asr_done_sec = max(asr_done_sec, min(float(plan.chunk_end), float(norm.end_sec)))

                    now_m = time.monotonic()
                    if now_m - last_asr_emit_at >= 0.35:
                        last_asr_emit_at = now_m
                        seg_pct, seg_chunk_pct = current_progress()
                        self._emit_work_progress(
                            "asr",
                            seg_pct,
                            f"[2/3] 고속 일괄 GPU 음성 인식 중 ({range_txt} · {len(bulk_segments)}문장)",
                            chunk_percent=seg_chunk_pct,
                            chunk_start=plan.chunk_start,
                            chunk_end=plan.chunk_end,
                            asr_detected=len(bulk_segments),
                            batch_target=max(1, len(bulk_segments)),
                            batch_label="일괄 고속",
                        )

                if self._is_stale(plan.epoch_gen):
                    return
                with self._cond:
                    self._asr_latency.record((time.perf_counter() - t_asr_chunk_start) * 1000.0)
                    self._asr_intervals.add(plan.chunk_start, plan.chunk_end)
                    self._observe_stage_rates_locked()

                if not bulk_segments and has_word_anchor and self._word_boundary.holdback_words:
                    bulk_segments = self._word_boundary.drain_holdback_as_segments(
                        language=self.detected_language
                    )
                    self._word_boundary.last_chunk_end_sec = float(plan.chunk_end)
                elif bulk_segments:
                    if has_word_anchor:
                        bulk_segments = self._word_boundary.reconcile_leading_segments(
                            bulk_segments,
                            chunk_start=plan.chunk_start,
                            language=self.detected_language,
                        )
                    bulk_segments = self._word_boundary.apply_trailing_holdback(
                        bulk_segments,
                        chunk_end=plan.chunk_end,
                        is_final_chunk=is_final_chunk,
                        language=self.detected_language,
                    )
                else:
                    self._word_boundary.last_chunk_end_sec = float(plan.chunk_end)

                bulk_segments = coalesce_asr_segments(bulk_segments, max_latin_chars=128)
                is_local_llm = getattr(translator, "translator_id", "") == "llm_local"
                if is_local_llm:
                    base_tr = getattr(translator, "delegate", translator)
                    tr_group = getattr(base_tr, "_group_size", None)
                    tr_par = (
                        getattr(base_tr, "_active_parallel_groups", None)
                        or getattr(base_tr, "_parallel_groups", None)
                    )
                    g_size = max(1, int(tr_group if tr_group else getattr(self._settings, "live_gguf_group_size", 6)))
                    p_groups = max(1, int(tr_par if tr_par else getattr(self._settings, "live_full_llm_parallel_groups", 6)))
                    # 실제 어댑터 group_size(GGUF=6) × parallel_groups(6) = 36문장 1웨이브로 정렬해 슬롯 유휴·블로킹 제거
                    wave_size = g_size * p_groups
                else:
                    wave_size = 16

                with self._cond:
                    curr_ahead = self._intervals.buffered_ahead(self.playback_sec)
                    is_playing_tight = (not plan.is_backfill) and (not self.is_paused) and curr_ahead < 35.0
                if is_playing_tight:
                    if curr_ahead < 16.0 and (
                        is_gpu_tts_busy() or is_urgent_vocal_sep_busy() or self.options.playback_handoff
                    ):
                        wave_size = min(wave_size, max(8, wave_size // 3))
                    else:
                        wave_size = min(wave_size, max(12, (wave_size + 1) // 2))

                for w_start in range(0, len(bulk_segments), wave_size):
                    if self._is_stale(plan.epoch_gen):
                        return
                    with self._cond:
                        wave_ahead = self._intervals.buffered_ahead(self.playback_sec)
                    self._yield_for_gpu_tts(plan, wave_ahead)
                    if self._is_stale(plan.epoch_gen):
                        return
                    wave = bulk_segments[w_start : w_start + wave_size]
                    llm_loaded = bool(getattr(translator, "is_loaded", False))
                    if is_local_llm and not llm_loaded:
                        w_msg = f"[3/3] 선택한 로컬 번역 모델 로드 및 {len(wave)}문장 일괄 번역 중..."
                    else:
                        w_msg = (
                            f"[3/3] 일괄 GPU 한국어 번역 중 · {w_start + len(wave)}/{len(bulk_segments)}문장 ({range_txt})"
                        )
                    translate_and_publish_batch(
                        wave,
                        batch_target=wave_size,
                        batch_label="일괄 고속",
                        trans_msg=w_msg,
                        flush_reason="bulk_wave",
                        advance_scheduler=False,
                    )
            else:
                for seg in asr_engine.transcribe_stream(
                    wav_path,
                    asr_opts,
                    **asr_callbacks,
                ):
                    if self._is_stale(plan.epoch_gen):
                        return
                    norm = normalize_segment(seg, len(pending_batch) + 1)
                    if norm is None:
                        continue
                    if pending_started_at is None:
                        pending_started_at = time.monotonic()
                    pending_batch.append(norm)
                    pending_chars += len(norm.text)
                    chunk_emitted_count += 1
                    chunk_speech_chars += len(norm.text.strip())
                    _commit_chunk_detected_language()
                    self._maybe_start_lazy_warmup(
                        translator,
                        source_lang_hint=norm.language or self.detected_language or effective_source_lang,
                        sample_segments=[norm],
                    )
                    asr_done_sec = max(asr_done_sec, min(float(plan.chunk_end), float(norm.end_sec)))

                    eff_ahead, paused, pb_pos = current_batch_context()
                    wait_elapsed = (
                        time.monotonic() - pending_started_at
                        if pending_started_at is not None
                        else 0.0
                    )
                    with self._cond:
                        do_flush, policy, flush_reason = self._batch_scheduler.should_flush(
                            pending_count=len(pending_batch),
                            total_chars=pending_chars,
                            wait_elapsed_sec=wait_elapsed,
                            first_start_sec=pending_batch[0].start_sec,
                            playback_sec=pb_pos,
                            effective_ahead_sec=eff_ahead,
                            is_paused=paused,
                            is_backfill=plan.is_backfill,
                        )

                    seg_pct, seg_chunk_pct = current_progress()
                    self._emit_work_progress(
                        "asr",
                        seg_pct,
                        f"[2/3] 음성 감지 · {len(pending_batch)}/{policy.target_count}문장 ({pending_chars}자, {range_txt})",
                        chunk_percent=seg_chunk_pct,
                        chunk_start=plan.chunk_start,
                        chunk_end=plan.chunk_end,
                        asr_detected=len(pending_batch),
                        batch_target=policy.target_count,
                        batch_label=policy.label,
                    )

                    if do_flush:
                        flush_batch(flush_reason)

                flush_batch("end_of_chunk")
                if (
                    chunk_emitted_count == 0
                    and has_word_anchor
                    and self._word_boundary.holdback_words
                    and not self._is_stale(plan.epoch_gen)
                ):
                    drained = self._word_boundary.drain_holdback_as_segments(
                        language=self.detected_language
                    )
                    if drained:
                        translate_and_publish_batch(
                            drained,
                            batch_target=len(drained),
                            batch_label="경계 마무리",
                            trans_msg=f"[3/3] 경계 보류 {len(drained)}문장 한국어 번역 중 ({range_txt})...",
                            flush_reason="holdback_drain",
                            advance_scheduler=False,
                        )
                self._word_boundary.last_chunk_end_sec = float(plan.chunk_end)
                with self._cond:
                    self._asr_latency.record((time.perf_counter() - t_asr_chunk_start) * 1000.0)
                    self._asr_intervals.add(plan.chunk_start, plan.chunk_end)
                    self._observe_stage_rates_locked()

            if self._is_stale(plan.epoch_gen):
                return

            with self._cond:
                self._asr_intervals.add(plan.chunk_start, plan.chunk_end)
                self._intervals.add(plan.chunk_start, plan.chunk_end)
                telemetry_snapshot = self._build_telemetry_locked()
                self._epoch_first_chunk = False
                self._epoch_chunk_index += 1
                done_buf_pct = self._compute_lookahead_percent_locked()
                cur_policy = self._current_policy_locked(is_backfill=plan.is_backfill)
                cur_label = "일괄 고속" if plan.use_bulk_pipeline else cur_policy.label
                done_msg = (
                    f"구간 완료 ({range_txt} · 대사 없음, 다음 구간 탐색)"
                    if chunk_emitted_count == 0
                    else f"자막 처리 완료 ({range_txt} · {cur_label})"
                )
                gpu = get_gpu_status()
                self._publish_locked(
                    {
                        "type": "buffer_progress",
                        "session_id": self.session_id,
                        "chunk_start": round(plan.chunk_start, 2),
                        "chunk_end": round(plan.chunk_end, 2),
                        "position_sec": round(self.playback_sec, 2),
                        "duration_sec": round(self.duration_sec, 2),
                        "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
                        "lookahead_sec": self.options.lookahead_sec,
                        "buffered_ahead_sec": round(self._intervals.buffered_ahead(self.playback_sec), 2),
                        "percent": done_buf_pct,
                        "buffer_percent": done_buf_pct,
                        "covered_intervals": self._intervals.to_list(),
                        "batch_target": cur_policy.target_count,
                        "batch_label": cur_label,
                        "segment_count": len(self._segments),
                        "gpu_used_vram_mb": gpu.used_vram_mb,
                        "gpu_total_vram_mb": gpu.total_vram_mb,
                        "telemetry": telemetry_snapshot,
                        "message": done_msg,
                    }
                )
            self._persist_state()
        finally:
            try:
                wav_path.unlink(missing_ok=True)
            except OSError:
                pass


# `shift_segments_by_offset` 및 `LivePlayerManager`는 `core.service.live` 패키지에서 재노출됩니다.
