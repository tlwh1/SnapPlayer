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
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.asr.segment_coalescer import (
    coalesce_asr_segments,
    coalesce_if_fragmented,
    is_stitch_orphan_segment,
    normalize_stage_cue_key,
)
from core.infra.asr.speaker_diarizer import OnlineSpeakerClusterer
from core.infra.asr.speaker_gender_classifier import get_shared_speaker_embedder
from core.infra.asr.vad_segmenter import (
    compute_chunk_speech_profile,
    detect_speech_onset_in_profile,
    load_wav_mono_16k,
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
)
from core.infra.subtitle.postprocessor import (
    is_hallucinated_text,
    is_low_confidence_filler,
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
from core.infra.translation.prompt_utils import (
    build_asr_line_hints,
    normalize_glossary,
    sanitize_translated_subtitle_text,
)
from core.infra.translation.register_consistency import (
    SpeakerRegisterTracker,
    format_bilingual_context_entry,
)
from core.infra.translation.registry import TranslatorRegistry
from core.infra.translation.scheduling import BACKGROUND, WorkCancelled
from core.infra.subtitle.source_profile import build_subtitle_input_profile
from core.logger import get_logger
from core.runtime_env import (
    get_gpu_status,
    is_gpu_tts_busy,
    is_gpu_tts_preferred,
    release_cuda_memory,
    wait_while_gpu_tts_busy,
)
from core.service.translation_helper import (
    _supports_kwarg,
    is_same_language_passthrough,
    resolve_effective_target_lang,
    translate_chunk_with_cache,
    translation_cache_identity,
)


logger = get_logger("substream.service.live_player")


def _has_corrupted_spaceless_korean(
    segments: Sequence[Any],
    detected_lang: Optional[str] = None,
) -> bool:
    """이전 버전 버그로 한국어 띄어쓰기가 전면 소실되거나 \\ufffd가 남은 저장 자막인지 판별합니다."""
    if not segments:
        return False
    lang_base = str(detected_lang or "").split("-")[0].strip().lower()
    ko_texts: list[str] = []
    for seg in segments:
        raw = str(getattr(seg, "source_text", getattr(seg, "text", "")) or "").strip()
        if not raw:
            continue
        if "\ufffd" in raw:
            return True
        if len(re.findall(r"[\uac00-\ud7af]", raw)) >= 8:
            ko_texts.append(raw)
    if lang_base and lang_base not in ("", "auto", "ko"):
        return False
    if len(ko_texts) < 3:
        return False
    no_space_cnt = sum(1 for t in ko_texts if " " not in t)
    return (no_space_cnt / len(ko_texts)) >= 0.8


@dataclass(frozen=True)
class _BatchPolicy:
    """재생·버퍼·일시정지·백필 상태에 따라 선택되는 스마트 배치 정책."""

    target_count: int
    max_chars: int
    deadline_sec: float
    label: str


class AdaptiveBatchScheduler:
    """초저지연·긴급추격·균형·고속(일시정지/백필) 상태를 넘나드는 상황 적응형 배치 스케줄러."""

    def __init__(self, schedule: Optional[list[int] | tuple[int, ...]] = None) -> None:
        raw = [int(x) for x in (schedule or [2, 4, 8]) if int(x) > 0]
        self._schedule: tuple[int, ...] = tuple(raw) if raw else (2, 4, 8)
        self._stage_idx: int = 0

    def current_target(self) -> int:
        """현재 단계의 기본 목표 배치 문장 수를 반환합니다."""
        idx = min(self._stage_idx, len(self._schedule) - 1)
        return self._schedule[idx]

    def advance(self) -> int:
        """배치 완료 후 다음 단계로 승격하고 새 배치 크기를 반환합니다."""
        if self._stage_idx < len(self._schedule) - 1:
            self._stage_idx += 1
        return self.current_target()

    def reset(self) -> None:
        """탐색(스킵) 직후 초고속 첫 자막 출력을 위해 배치 크기를 초기 단계(2문장)로 리셋합니다."""
        self._stage_idx = 0

    def select_policy(
        self,
        *,
        effective_ahead_sec: float,
        is_paused: bool = False,
        is_backfill: bool = False,
    ) -> _BatchPolicy:
        """버퍼 여유·재생/일시정지·백필 여부에 맞춰 최적의 문장/문자/대기 한도 정책을 선택합니다."""
        if self._stage_idx == 0 and not is_backfill:
            first_target = min(2, self._schedule[0])
            return _BatchPolicy(
                target_count=first_target,
                max_chars=160,
                deadline_sec=1.2,
                label=f"초저지연 {first_target}문장",
            )

        if is_paused or is_backfill:
            return _BatchPolicy(
                target_count=12,
                max_chars=480,
                deadline_sec=8.0,
                label="고속 12문장",
            )

        if self._stage_idx == 1:
            mid_target = self._schedule[1] if len(self._schedule) > 1 else self.current_target()
            return _BatchPolicy(
                target_count=mid_target,
                max_chars=240,
                deadline_sec=4.0,
                label=f"균형 {mid_target}문장",
            )

        if effective_ahead_sec < 8.0:
            return _BatchPolicy(
                target_count=2,
                max_chars=160,
                deadline_sec=2.0,
                label="긴급 추격 2문장",
            )

        if effective_ahead_sec < 20.0:
            return _BatchPolicy(
                target_count=4,
                max_chars=240,
                deadline_sec=4.0,
                label="균형 4문장",
            )

        if effective_ahead_sec >= 60.0:
            return _BatchPolicy(
                target_count=12,
                max_chars=480,
                deadline_sec=8.0,
                label="고속 12문장",
            )

        std_target = self.current_target()
        return _BatchPolicy(
            target_count=std_target,
            max_chars=340,
            deadline_sec=6.0,
            label=f"표준 {std_target}문장",
        )

    def should_flush(
        self,
        *,
        pending_count: int,
        total_chars: int,
        wait_elapsed_sec: float,
        first_start_sec: Optional[float],
        playback_sec: float,
        effective_ahead_sec: float,
        is_paused: bool = False,
        is_backfill: bool = False,
    ) -> tuple[bool, _BatchPolicy, str]:
        """문장 수·누적 글자수·재생 임박·대기 상한을 평가해 즉시 번역 플러시 여부를 반환합니다."""
        policy = self.select_policy(
            effective_ahead_sec=effective_ahead_sec,
            is_paused=is_paused,
            is_backfill=is_backfill,
        )
        if pending_count <= 0:
            return False, policy, ""
        if pending_count >= policy.target_count:
            return True, policy, "count"
        if total_chars >= policy.max_chars:
            return True, policy, "chars"
        if (
            not is_paused
            and not is_backfill
            and self._stage_idx >= 1
            and first_start_sec is not None
            and (first_start_sec - playback_sec) <= 3.5
        ):
            return True, policy, "proximity"
        if not is_paused and not is_backfill and wait_elapsed_sec >= policy.deadline_sec:
            return True, policy, "deadline"
        return False, policy, ""


class IntervalTracker:
    """처리 완료된 영상 타임라인 구간을 병합·조회하는 순수 도메인 유틸리티."""

    def __init__(self, merge_tolerance_sec: float = 0.05) -> None:
        self._tol = merge_tolerance_sec
        self._intervals: list[list[float]] = []

    def add(self, start_sec: float, end_sec: float) -> list[tuple[float, float]]:
        """구간을 추가하고 겹치거나 인접한 구간을 병합합니다."""
        s = max(0.0, float(start_sec))
        e = float(end_sec)
        if e <= s:
            return self.as_tuples()

        self._intervals.append([s, e])
        self._intervals.sort(key=lambda iv: (iv[0], iv[1]))

        merged: list[list[float]] = []
        for iv in self._intervals:
            if not merged or iv[0] > merged[-1][1] + self._tol:
                merged.append([iv[0], iv[1]])
            else:
                merged[-1][1] = max(merged[-1][1], iv[1])
        self._intervals = merged
        return self.as_tuples()

    def is_covered(self, position_sec: float, left_tol_sec: float = 0.25) -> bool:
        """지정 시각이 이미 자막 처리된 구간 내부에 있는지 확인합니다."""
        pos = max(0.0, float(position_sec))
        for s, e in self._intervals:
            if s - left_tol_sec <= pos < e - 0.05:
                return True
        return False

    def next_uncovered_from(
        self,
        start_pos_sec: float,
        horizon_sec: float,
        extra_covered: Optional[tuple[float, float]] = None,
    ) -> Optional[tuple[float, float]]:
        """start_pos_sec 이후 [start_pos_sec, horizon_sec) 내에서 가장 먼저 처리할 미처리 구간 경계를 반환합니다.

        반환값 `(uncovered_start, limit_end)` 에서 `limit_end`는 `horizon_sec` 또는 다음 이미 처리된 구간의 시작입니다.
        전체가 이미 커버되었으면 `None`을 반환합니다.
        `extra_covered` 가 주어지면 상태를 변경하지 않고 해당 진행 중 구간까지 합산해 다음 미처리 구간을 시뮬레이션합니다.
        """
        cursor = max(0.0, float(start_pos_sec))
        limit = max(cursor, float(horizon_sec))
        if limit <= cursor + 0.05:
            return None

        intervals = self._intervals
        if extra_covered is not None and extra_covered[1] > extra_covered[0]:
            temp = [[float(s), float(e)] for s, e in self._intervals]
            temp.append([max(0.0, float(extra_covered[0])), float(extra_covered[1])])
            temp.sort(key=lambda iv: (iv[0], iv[1]))
            merged: list[list[float]] = []
            for iv in temp:
                if not merged or iv[0] > merged[-1][1] + self._tol:
                    merged.append(iv)
                else:
                    merged[-1][1] = max(merged[-1][1], iv[1])
            intervals = merged

        for s, e in intervals:
            if e <= cursor + 0.05:
                continue
            if s <= cursor + 0.05:
                cursor = e
                if cursor >= limit - 0.05:
                    return None
            else:
                return (cursor, min(limit, s))

        return (cursor, limit) if cursor < limit - 0.05 else None

    def buffered_ahead(self, position_sec: float) -> float:
        """현재 재생 위치부터 끊김 없이 확보된 전방 자막 길이(초)를 반환합니다."""
        pos = max(0.0, float(position_sec))
        for s, e in self._intervals:
            if s - 0.25 <= pos < e:
                return max(0.0, e - pos)
        return 0.0

    def covered_span_in_range(self, start_sec: float, end_sec: float) -> float:
        """[start_sec, end_sec] 범위 안에서 이미 커버된 총 시간(초)을 반환합니다."""
        lo = max(0.0, float(start_sec))
        hi = max(lo, float(end_sec))
        if hi <= lo:
            return 0.0
        total = 0.0
        for s, e in self._intervals:
            ov_s = max(lo, s)
            ov_e = min(hi, e)
            if ov_e > ov_s:
                total += ov_e - ov_s
        return min(hi - lo, total)

    def as_tuples(self) -> list[tuple[float, float]]:
        return [(s, e) for s, e in self._intervals]

    def to_list(self) -> list[dict[str, float]]:
        return [{"start_sec": round(s, 2), "end_sec": round(e, 2)} for s, e in self._intervals]


@dataclass
class _ChunkPlan:
    chunk_start: float
    chunk_end: float
    epoch_gen: int
    is_epoch_first: bool
    is_backfill: bool = False
    use_bulk_pipeline: bool = False


class _AudioPrefetcher:
    """다음 청크 WAV 추출을 CPU 백그라운드 스레드에서 선행 수행하는 프리페처."""

    def __init__(self, audio_extractor: AudioExtractorInterface) -> None:
        self._audio = audio_extractor
        self._lock = threading.Lock()
        self._key: Optional[tuple[int, float, float]] = None
        self._wav_path: Optional[Path] = None
        self._thread: Optional[threading.Thread] = None
        self._ok: bool = False

    @staticmethod
    def _make_key(epoch_gen: int, chunk_start: float, chunk_end: float) -> tuple[int, float, float]:
        return (int(epoch_gen), round(float(chunk_start), 2), round(float(chunk_end), 2))

    def start_prefetch(
        self,
        *,
        epoch_gen: int,
        chunk_start: float,
        chunk_end: float,
        video_path: Union[Path, str],
        wav_path: Path,
        audio_filter: Optional[str],
        extract_start: float,
        extract_dur: float,
        chunk_extractor: Optional[Callable[[Path, Optional[str], float, float], Optional[Path]]] = None,
    ) -> None:
        key = self._make_key(epoch_gen, chunk_start, chunk_end)
        with self._lock:
            if self._key == key and self._thread is not None:
                return
            old_path = self._wav_path if self._key != key else None
            self._key = key
            self._wav_path = wav_path
            self._ok = False

            def _run() -> None:
                ok = False
                try:
                    if chunk_extractor is not None:
                        extracted = chunk_extractor(
                            wav_path,
                            audio_filter,
                            extract_start,
                            extract_dur,
                        )
                        ok = bool(extracted and Path(extracted).exists())
                    else:
                        self._audio.extract_wav(
                            video_path,
                            wav_path,
                            sample_rate=16000,
                            audio_filter=audio_filter,
                            start_sec=extract_start,
                            duration_sec=extract_dur,
                        )
                        ok = wav_path.exists()
                except Exception as exc:
                    logger.debug("백그라운드 오디오 프리페치 생략 (%s): %s", wav_path.name, exc)
                    ok = False
                with self._lock:
                    if self._key == key:
                        self._ok = ok
                    elif wav_path.exists():
                        try:
                            wav_path.unlink(missing_ok=True)
                        except OSError:
                            pass

            t = threading.Thread(
                target=_run,
                name=f"live-prefetch-{epoch_gen}-{int(chunk_start)}",
                daemon=True,
            )
            self._thread = t
            t.start()

    def take(self, epoch_gen: int, chunk_start: float, chunk_end: float) -> Optional[Path]:
        key = self._make_key(epoch_gen, chunk_start, chunk_end)
        with self._lock:
            if self._key != key:
                return None
            t = self._thread
            wav = self._wav_path
        if t is not None and t.is_alive():
            t.join(timeout=8.0)
        with self._lock:
            if self._key == key and self._ok and wav is not None and wav.exists():
                self._key = None
                self._wav_path = None
                self._thread = None
                self._ok = False
                return wav
            return None

    def clear(self) -> None:
        with self._lock:
            t = self._thread
            wav = self._wav_path
            self._key = None
            self._wav_path = None
            self._thread = None
            self._ok = False
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        if wav is not None:
            try:
                wav.unlink(missing_ok=True)
            except OSError:
                pass


_DUP_STRIP_RE = re.compile(r"[^\w\s]+", re.UNICODE)


def _dup_tokens_and_compact(text: str) -> tuple[str, list[str]]:
    """중복·겹침 비교를 위해 구두점을 제거한 소문자 문자열과 단어 토큰 리스트를 반환합니다."""
    cleaned = _DUP_STRIP_RE.sub(" ", (text or "").strip().lower())
    words = [w for w in cleaned.split() if w]
    return " ".join(words), words


def _analyze_overlap_duplicate(
    existing: SubtitleSegment,
    cand: SubtitleSegment,
    cand_start: float,
    cand_end: float,
) -> tuple[bool, bool]:
    """기존 세그먼트와 후보 세그먼트가 청크 경계 중복/동일 발화인지 판정합니다.

    Returns:
        `(is_duplicate, should_replace_existing)`
    """
    ex_s = float(existing.start_sec)
    ex_e = float(existing.end_sec)
    start_diff = abs(ex_s - cand_start)
    overlap_sec = min(ex_e, cand_end) - max(ex_s, cand_start)

    ex_clean, ex_words = _dup_tokens_and_compact(existing.source_text)
    cand_clean, cand_words = _dup_tokens_and_compact(cand.source_text)
    ex_compact = ex_clean.replace(" ", "")
    cand_compact = cand_clean.replace(" ", "")

    # 1) 완전 동일/정확 일치 문장 중복
    if cand_clean and ex_clean == cand_clean and start_diff <= 1.5:
        return True, False

    ex_dur = max(0.05, ex_e - ex_s)
    cand_dur = max(0.05, cand_end - cand_start)
    # 후보가 기존 세그먼트보다 0.85초 넘게 뒤에서 시작한 경우(청크 경계 후속 발화) 기존 앞부분 대사를 덮어쓰지 않음
    same_origin_for_replace = cand_start <= ex_s + 0.85
    cand_is_fuller = same_origin_for_replace and (
        (len(cand_compact) >= max(len(ex_compact) + 4, int(len(ex_compact) * 1.15)) and cand_end >= ex_e + 0.15)
        or (ex_dur <= 0.45 and cand_dur > ex_dur * 1.5 and cand_end > ex_e + 0.3)
    )

    # 2) 시간대가 겹치거나 0.9초 이내로 거의 동시에 시작하는 유사 발화
    if overlap_sec > -0.15 or start_diff <= 0.90:
        if ex_words and cand_words:
            ex_set = set(ex_words)
            cand_set = set(cand_words)
            inter = len(ex_set & cand_set)
            token_ov = inter / max(1, min(len(ex_set), len(cand_set)))
        else:
            token_ov = 0.0

        seq_ratio = (
            SequenceMatcher(None, ex_compact, cand_compact).ratio()
            if ex_compact and cand_compact
            else 0.0
        )
        shorter, longer = (
            (ex_compact, cand_compact) if len(ex_compact) <= len(cand_compact) else (cand_compact, ex_compact)
        )
        substring_hit = len(shorter) >= 8 and shorter in longer

        # 시작·종료 시점이 모두 1.2초 넘게 어긋난 연속 문장 이음매는 기능어('and', 'my' 등) 우연 중복으로 병합하지 않음
        # 단, 직전 문장 꼬리를 3개 이하 새 단어와 함께 짧게(<=8어절) 되풀이한 이음매 에코는 중복으로 간주
        disjoint_continuation = (
            (cand_start > ex_s + 1.20 and cand_end > ex_e + 1.20)
            or (ex_s > cand_start + 1.20 and ex_e > cand_end + 1.20)
        )
        is_short_tail_continuation = False
        if disjoint_continuation and len(ex_words) >= 4 and len(cand_words) <= 8:
            tail_window = set(ex_words[-6:]) if cand_start >= ex_s else set(cand_words[-6:])
            probe_words = cand_words if cand_start >= ex_s else ex_words
            novel_tail_words = [w for w in probe_words if w not in tail_window]
            is_short_tail_continuation = len(novel_tail_words) <= 3
        token_hit = (not disjoint_continuation or is_short_tail_continuation) and token_ov >= 0.52

        if token_hit or seq_ratio >= 0.64 or substring_hit:
            return True, cand_is_fuller

    # 3) 발화 시작 시점이 0.38초 미만으로 사실상 동일한 두 세그먼트(0.35초 겹침 플래시 방지)
    if start_diff < 0.38:
        return True, cand_is_fuller

    # 4) 청크 이음매에서 직전 문장 꼬리(3+단어)를 그대로 반복한 짧은 꼬리 파편 차단
    seam_gap = cand_start - ex_e
    if -0.10 <= seam_gap <= 0.45 and len(ex_words) >= 4 and 2 <= len(cand_words) <= 8:
        tail_set = set(ex_words[-6:])
        head_words = cand_words[: min(5, len(cand_words))]
        head_overlap = sum(1 for w in head_words if w in tail_set)
        novel_words = [w for w in cand_words if w not in tail_set]
        if head_overlap >= 3 and len(novel_words) <= 2:
            return True, False

    return False, False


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
    ) -> None:
        self.session_id = session_id
        self.options = options
        self._settings = settings
        self._audio = audio_extractor
        self._asr_registry = asr_registry
        self._translator_registry = translator_registry
        self._cache = cache_repo
        self._state_repo = state_repo
        self._state_key = build_live_state_key(options, settings) if state_repo is not None else ""

        self._cond = threading.Condition()
        self.status: LiveSessionStatus = LiveSessionStatus.IDLE
        self.duration_sec: float = max(0.0, float(options.media_duration_sec or 0.0))
        self.playback_sec: float = max(0.0, float(options.start_sec))
        self.is_paused: bool = False
        self.generation_id: int = 1
        self.stop_flag: bool = False
        self.detected_language: str = options.source_lang if options.source_lang != "auto" else "auto"
        self._locked_source_lang: Optional[str] = (
            None if options.source_lang in ("", "auto") else options.source_lang
        )
        self._lang_vote_history: list[str] = []
        self.error: Optional[str] = None
        self.current_chunk: Optional[tuple[float, float]] = None
        self.restored_from_save: bool = False
        self.saved_compressed_bytes: int = 0
        self._preloaded_completed: bool = False

        self._intervals = IntervalTracker()
        self._batch_scheduler = AdaptiveBatchScheduler(options.batch_schedule)
        self._segments: list[SubtitleSegment] = []
        self._next_seg_id: int = 1
        self._context_history: list[str] = []
        self._subscribers: list[Queue[Optional[dict[str, Any]]]] = []
        self._worker: Optional[threading.Thread] = None
        self._epoch_first_chunk: bool = True
        self._epoch_chunk_index: int = 0
        self._last_planned_end: Optional[float] = None
        self._force_single_stream_asr: bool = False
        self._speaker_clusterer: Optional[OnlineSpeakerClusterer] = (
            self._build_speaker_clusterer() if options.enable_speaker_diarization else None
        )
        self._prefetcher = _AudioPrefetcher(audio_extractor)
        self._tier2_queue: Queue[
            Optional[tuple[int, list[SubtitleSegment], list[str], Any, str, str, str]]
        ] = Queue(maxsize=8)
        self._tier2_worker: Optional[threading.Thread] = None
        self._warmup_thread: Optional[threading.Thread] = None
        self._speaker_backfill_thread: Optional[threading.Thread] = None
        self._persistence_enabled: bool = True
        self._user_edited_indices: set[int] = set()
        self._has_user_edits: bool = False
        self._register_tracker = SpeakerRegisterTracker(
            preferred_register=getattr(options, "preferred_register", "auto") or "auto"
        )
        self._retranslate_subtitles: Optional[ExtractedSubtitles] = preloaded_retranslate_subtitles
        self._speaker_refs: dict[str, dict[str, Any]] = {}
        self._speaker_cluster_refs: dict[str, list[dict[str, Any]]] = {}
        self._speaker_cluster_seq: int = 0
        self._speaker_ref_lock = threading.Lock()
        self._backup_revision: int = 0
        self._last_saved_backup_sig: Optional[tuple[Any, ...]] = None
        self._last_persist_monotonic: float = 0.0
        self.backup_file_path: Optional[Path] = None
        self._restore_saved_state()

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
        rerun_mode = str(getattr(self.options, "rerun_mode", "none") or "none").strip().lower()
        if self.options.ignore_saved_state or rerun_mode in ("retranslate_only", "full_asr"):
            if self.options.ignore_saved_state and self._state_repo is not None and self._state_key:
                try:
                    self._state_repo.delete(self._state_key)
                except Exception as exc:
                    logger.warning("저장 상태 초기화 실패 (%s): %s", self.session_id, exc)
            return
        if not self.options.use_saved_state:
            return

        saved: Optional[SavedSessionState] = None
        if self._state_repo is not None and self._state_key:
            try:
                saved = self._state_repo.load(self._state_key)
            except Exception as exc:
                logger.warning("저장 상태 로드 실패 (%s): %s", self.session_id, exc)

        backup_state: Optional[SavedSessionState] = None
        backup_edited_indices: set[int] = set()
        can_use_local_backup = (
            not self.options.source_url
            and self.options.subtitle_extractor is None
            and self.options.video_path.is_file()
        )
        if can_use_local_backup:
            q_sig = build_portable_quality_signature(self.options, self._settings)
            loaded_backup = load_substream_backup(
                self.options.video_path,
                media_title=self.options.media_title,
                state_key=self._state_key or "",
                expected_quality_signature=q_sig,
                expected_input_profile=build_subtitle_input_profile(self.options),
            )
            if loaded_backup is not None:
                backup_state, backup_edited_indices = loaded_backup

        # 사용자가 교정한 이력이나 포터블 백업(.substream.json)이 있으면 외부 .smi/.srt보다 우선 복원
        if backup_state is None and (saved is None or not saved.has_user_edits):
            try:
                if self.options.subtitle_extractor is None and self.options.video_path.is_file():
                    sidecar_check = extract_sidecar_subtitle_segments(
                        self.options.video_path,
                        source_lang=self.options.source_lang,
                        target_lang=self._effective_target_lang(self.detected_language),
                    )
                    if sidecar_check is not None and sidecar_check.already_translated:
                        return
            except Exception:
                pass

        restored_from_portable = False
        effective_saved: Optional[SavedSessionState] = saved
        if saved is None and backup_state is not None:
            effective_saved = backup_state
            restored_from_portable = True
        elif saved is not None and backup_state is not None:
            if (backup_state.has_user_edits and not saved.has_user_edits) or (
                backup_state.is_completed and not saved.is_completed
            ):
                effective_saved = backup_state
                restored_from_portable = True

        if effective_saved is None:
            return

        if (
            not getattr(effective_saved, "has_user_edits", False)
            and _has_corrupted_spaceless_korean(
                effective_saved.segments,
                effective_saved.detected_language,
            )
        ):
            logger.info(
                "띄어쓰기 누락 구버전 한국어 저장 상태를 감지해 폐기하고 새로 인식합니다 (%s)",
                self.session_id,
            )
            if saved is not None and self._state_repo is not None and self._state_key:
                try:
                    self._state_repo.delete(self._state_key)
                except Exception:
                    pass
            return

        self.duration_sec = max(0.0, float(effective_saved.duration_sec))
        saved_pb = max(0.0, float(getattr(effective_saved, "playback_sec", 0.0) or 0.0))
        if float(self.options.start_sec or 0.0) <= 0.0 and saved_pb > 0.0:
            if self.duration_sec > 0.0 and saved_pb >= max(0.0, self.duration_sec - 2.0) and self.duration_sec >= 15.0:
                self.playback_sec = 0.0
            else:
                self.playback_sec = min(saved_pb, max(0.0, self.duration_sec - 0.5)) if self.duration_sec > 0.0 else saved_pb
        if effective_saved.detected_language:
            self.detected_language = effective_saved.detected_language
            if self._locked_source_lang is None and effective_saved.detected_language not in ("", "auto"):
                self._locked_source_lang = effective_saved.detected_language
        for iv_s, iv_e in effective_saved.intervals:
            self._intervals.add(iv_s, iv_e)
        self._segments = []
        self._next_seg_id = 1
        self._merge_and_collect_new_locked(list(effective_saved.segments))
        sanitized_restored = False
        if self._segments:
            kept_segs: list[SubtitleSegment] = []
            for seg in self._segments:
                clean_src = sanitize_translated_subtitle_text(seg.source_text)
                clean_trn_lines = [
                    sanitize_translated_subtitle_text(line)
                    for line in str(seg.translated_text or "").splitlines()
                ]
                clean_trn = "\n".join(line for line in clean_trn_lines if line)
                if clean_src != seg.source_text or clean_trn != seg.translated_text:
                    sanitized_restored = True
                if not clean_src and not clean_trn:
                    sanitized_restored = True
                    continue
                kept_segs.append(
                    replace(
                        seg,
                        index=len(kept_segs) + 1,
                        source_text=clean_src or seg.source_text,
                        translated_text=clean_trn,
                    )
                    if (clean_src != seg.source_text or clean_trn != seg.translated_text or len(kept_segs) + 1 != seg.index)
                    else seg
                )
            self._segments = kept_segs
        if restored_from_portable:
            self._user_edited_indices.update(backup_edited_indices)
            logger.info(
                "포터블 백업(.substream.json)에서 자막·화자 상태 즉시 복원 (%s · %d문장)",
                self.session_id,
                len(self._segments),
            )
        elif backup_state is not None and backup_edited_indices:
            self._user_edited_indices.update(backup_edited_indices)

        donor_enriched = 0
        if self._segments:
            donor_enriched = self._enrich_segments_with_speaker_donor(
                self._segments,
                extra_donor=backup_state,
            )
            if donor_enriched > 0:
                logger.info(
                    "기존 저장 상태에서 누락된 화자 정보 자동 복구 (%s · %d문장)",
                    self.session_id,
                    sum(1 for s in self._segments if getattr(s, "speaker", "")),
                )
        if self._segments:
            self._next_seg_id = max(int(s.index) for s in self._segments) + 1
            self._register_tracker.resolve_batch_targets(
                [getattr(s, "speaker", "") for s in self._segments],
                [s.source_text for s in self._segments],
                [s.translated_text for s in self._segments],
                source_lang=self.detected_language,
                target_lang=self._effective_target_lang(self.detected_language),
            )
            self._context_history = [
                c
                for c in (
                    format_bilingual_context_entry(
                        s.source_text, s.translated_text, getattr(s, "speaker", "")
                    )
                    for s in self._segments[-6:]
                )
                if c
            ]
        self.restored_from_save = True
        self._has_user_edits = bool(
            getattr(effective_saved, "has_user_edits", False) or self._user_edited_indices
        )
        self.saved_compressed_bytes = int(getattr(effective_saved, "compressed_bytes", 0) or 0)

        fully_covered = bool(effective_saved.is_completed) or (
            self.duration_sec > 0
            and self._intervals.covered_span_in_range(0.0, self.duration_sec)
            >= self.duration_sec - 0.5
        )
        if donor_enriched > 0 or restored_from_portable or sanitized_restored:
            self._persist_state(is_completed=fully_covered)
        elif (
            can_use_local_backup
            and (fully_covered or self._has_user_edits)
            and find_backup_json_path(self.options.video_path, media_title=self.options.media_title) is None
        ):
            self._export_portable_backup(force=True)

        if fully_covered:
            self.status = LiveSessionStatus.COMPLETED
            self._preloaded_completed = True

    def disable_persistence(self) -> None:
        """작업 상태 초기화 후 세션 종료 시 이전 상태가 다시 저장되지 않도록 잠급니다."""
        with self._cond:
            self._persistence_enabled = False

    def _tts_ref_dir(self) -> Path:
        base = self._settings.resolve_path(self._settings.temp_dir) / "tts_refs" / self.session_id
        base.mkdir(parents=True, exist_ok=True)
        return base

    @staticmethod
    def _score_tts_ref_candidate(dur_sec: float, text: str) -> float:
        clipped = min(6.5, max(0.0, float(dur_sec)))
        score = clipped - abs(clipped - 4.2) * 0.65
        if len((text or "").strip()) >= 14:
            score += 0.35
        return score

    @staticmethod
    def _is_dialogue_ref_text(source_text: str, translated_text: str = "") -> bool:
        """음성 참조용 대사 문장인지 검사합니다(효과음·화면 자막 *...* 등 제외)."""
        src = (source_text or "").strip()
        trn = (translated_text or "").strip()
        if len(src) < 6:
            return False
        if src.startswith(("[", "♪", "♫", "*")) or src.endswith("*"):
            return False
        if trn.startswith(("[", "♪", "♫", "*")) or trn.endswith("*"):
            return False
        return True

    @staticmethod
    def _analyze_wav_dialogue_quality(pcm: Any, sr: int) -> tuple[bool, float, float]:
        """오디오 슬라이스가 BGM 단독이 아닌 실제 발화 대역/변조를 갖는지 평가합니다."""
        import numpy as _np

        arr = _np.asarray(pcm, dtype=_np.float32).reshape(-1)
        if arr.size < max(1, int(0.30 * max(8000, int(sr)))):
            return False, 0.0, 0.0
        rms = float(_np.sqrt(_np.mean(arr ** 2)))
        if rms < 0.008:
            return False, rms, 0.0
        frame = max(64, int(0.025 * sr))
        hop = max(32, int(0.010 * sr))
        if arr.size < frame + hop:
            return True, rms, 1.0
        frames = _np.lib.stride_tricks.sliding_window_view(arr, frame)[::hop]
        rms_fr = _np.sqrt(_np.mean(frames ** 2, axis=1) + 1e-12)
        rms_cv = float(_np.std(rms_fr) / (_np.mean(rms_fr) + 1e-8))
        win = _np.hanning(frame).astype(_np.float32)
        pow_spec = (_np.abs(_np.fft.rfft(frames * win, axis=1)) + 1e-10) ** 2
        freqs = _np.fft.rfftfreq(frame, 1.0 / float(sr))
        sub_e = float(_np.mean(pow_spec[:, freqs < 160.0]))
        voice_e = float(_np.mean(pow_spec[:, (freqs >= 300.0) & (freqs <= 3400.0)]))
        voice_sub = voice_e / (sub_e + 1e-10)
        # 저주파 서브베이스(<160Hz) 단독 + 평탄 진폭 포락선(rms_cv < 0.50)만 비음성으로 거부해 중저음 남성의 잔잔한 발화 보존
        is_speech = not (voice_sub < 0.025 and rms_cv < 0.50)
        return is_speech, rms, voice_sub

    @staticmethod
    def _read_wav_pcm_float32(wav_path: Path) -> tuple[Any, int]:
        import numpy as _np

        with wave.open(str(wav_path), "rb") as rf:
            sr = rf.getframerate() or 16000
            nch = rf.getnchannels() or 1
            sw = rf.getsampwidth()
            total = rf.getnframes()
            if total <= 0:
                return _np.empty(0, dtype=_np.float32), sr
            raw = rf.readframes(total)
        if sw == 2:
            arr = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32) / 32768.0
        elif sw == 4:
            arr = _np.frombuffer(raw, dtype=_np.int32).astype(_np.float32) / 2147483648.0
        else:
            arr = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32) / 32768.0
        if nch > 1:
            arr = arr.reshape(-1, nch).mean(axis=1)
        return arr.astype(_np.float32, copy=False), int(sr)

    def _extract_tts_ref_clip(
        self,
        out_wav: Path,
        *,
        start_sec: float,
        duration_sec: float,
    ) -> Optional[Path]:
        """저주파 영화 BGM을 감쇠(`highpass=f=110,lowpass=f=7600`)하여 참조 클립을 추출합니다."""
        for audio_filter in ("highpass=f=110,lowpass=f=7600", None):
            try:
                extracted = self._extract_wav_with_refresh(
                    out_wav,
                    audio_filter=audio_filter,
                    start_sec=max(0.0, float(start_sec)),
                    duration_sec=max(0.35, float(duration_sec)),
                )
                if extracted is not None and Path(extracted).is_file():
                    return Path(extracted)
            except Exception as exc:
                if audio_filter is None:
                    logger.debug("TTS 참조 오디오 추출 실패 (%.2f~%.2fs): %s", start_sec, start_sec + duration_sec, exc)
        return None

    def _extract_ref_audio_profile(self, start_sec: float, end_sec: float) -> tuple[Any, bool, float]:
        """구간 오디오의 CAM++ 화자 성문 벡터, 발화 여부, 음성/저역 비를 반환합니다."""
        dur = max(0.35, min(6.5, float(end_sec) - float(start_sec)))
        try:
            with tempfile.NamedTemporaryFile(
                prefix=f"substream_qemb_{self.session_id}_",
                suffix=".wav",
                dir=str(self._tts_ref_dir()),
                delete=False,
            ) as tf:
                tmp_path = Path(tf.name)
            try:
                extracted = self._extract_tts_ref_clip(tmp_path, start_sec=start_sec, duration_sec=dur)
                if extracted is None or not extracted.is_file():
                    return None, False, 0.0
                pcm, sr = self._read_wav_pcm_float32(extracted)
                is_speech, _, voice_sub = self._analyze_wav_dialogue_quality(pcm, sr)
                embedder = get_shared_speaker_embedder()
                emb = embedder.extract_embedding(pcm, sr) if (embedder is not None and pcm.size > 0) else None
                return emb, is_speech, float(voice_sub)
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        except Exception as exc:
            logger.debug("TTS 화자 성문 임베딩 추출 스킵 (%.2f~%.2fs): %s", start_sec, end_sec, exc)
            return None, False, 0.0

    def _extract_ref_embedding(self, start_sec: float, end_sec: float) -> tuple[Any, bool]:
        """구간 오디오의 CAM++ 화자 성문 벡터와 실제 대사 음질 여부를 반환합니다."""
        emb, is_speech, _ = self._extract_ref_audio_profile(start_sec, end_sec)
        return emb, is_speech

    def _maybe_capture_tts_ref_from_wav(
        self,
        *,
        speaker: str,
        wav_path: Path,
        local_start_sec: float,
        local_end_sec: float,
        source_text: str,
    ) -> None:
        """실시간 추출 WAV 청크에서 화자별 대표 원음(2.2~6.5초)을 비차단 방식으로 캡처합니다."""
        clean_text = (source_text or "").strip()
        dur = float(local_end_sec) - float(local_start_sec)
        if dur < 2.2 or dur > 10.0 or not self._is_dialogue_ref_text(clean_text):
            return
        if not wav_path.is_file():
            return

        speaker_key = (speaker or "S1").strip().upper() or "S1"
        safe_name = re.sub(r"[^A-Za-z0-9_\-]", "_", speaker_key)
        slice_dur = min(6.5, dur)
        score = self._score_tts_ref_candidate(slice_dur, clean_text)

        with self._speaker_ref_lock:
            prev = self._speaker_refs.get(speaker_key)
            if prev is not None and Path(prev.get("path", "")).is_file():
                # 3.2점(~3.5~5.5초) 이상의 참조음이 이미 있으면 프롬프트 캐시 히트를 위해 교체하지 않음
                if float(prev.get("score", 0.0)) >= 3.2 or score <= float(prev.get("score", 0.0)) + 0.4:
                    return
            try:
                with wave.open(str(wav_path), "rb") as rf:
                    sr = rf.getframerate()
                    nch = rf.getnchannels()
                    sw = rf.getsampwidth()
                    total = rf.getnframes()
                    if sr <= 0 or total <= 0 or sw != 2:
                        return
                    start_f = max(0, int(round(max(0.0, float(local_start_sec)) * sr)))
                    end_f = min(total, int(round((max(0.0, float(local_start_sec)) + slice_dur) * sr)))
                    if end_f - start_f < int(2.0 * sr):
                        return
                    rf.setpos(start_f)
                    raw_frames = rf.readframes(end_f - start_f)

                import numpy as _np

                pcm = _np.frombuffer(raw_frames, dtype=_np.int16)
                if nch > 1:
                    pcm = pcm.reshape(-1, nch).mean(axis=1).astype(_np.int16)
                is_speech, rms, _ = self._analyze_wav_dialogue_quality(
                    pcm.astype(_np.float32) / 32768.0,
                    sr,
                )
                if not is_speech or rms < 0.008:
                    return

                out_wav = self._tts_ref_dir() / f"{safe_name}.wav"
                tmp_wav = out_wav.with_suffix(".tmp.wav")
                with wave.open(str(tmp_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(pcm.tobytes())
                tmp_wav.replace(out_wav)

                self._speaker_refs[speaker_key] = {
                    "path": str(out_wav),
                    "text": clean_text,
                    "duration": round((end_f - start_f) / float(sr), 3),
                    "score": score,
                    "cache_key": f"{self.session_id}:{speaker_key}",
                }
            except Exception as exc:
                logger.debug("TTS 화자 참조 클립 캡처 스킵 (%s): %s", speaker_key, exc)

    @classmethod
    def _is_non_dialogue_sound_cue(cls, source_text: str, translated_text: str = "") -> bool:
        src = (source_text or "").strip()
        trn = (translated_text or "").strip()
        if not src and not trn:
            return True
        if src.startswith(("[", "♪", "♫", "*")) or src.endswith("*"):
            return True
        if trn.startswith(("[", "♪", "♫", "*")) or trn.endswith("*"):
            return True
        return False

    @classmethod
    def _segment_is_non_dialogue_cue(
        cls,
        segs: list[SubtitleSegment],
        req_start: float,
        req_end: float,
    ) -> bool:
        best_seg = None
        best_overlap = 0.0
        for seg in segs:
            s0 = float(seg.start_sec)
            s1 = float(seg.end_sec)
            ov = min(req_end, s1) - max(req_start, s0)
            if ov > best_overlap:
                best_overlap = ov
                best_seg = seg
        if best_seg is None:
            for seg in segs:
                if abs(float(seg.start_sec) - req_start) <= 0.45:
                    best_seg = seg
                    break
        if best_seg is None:
            return False
        src = (getattr(best_seg, "source_text", "") or "").strip()
        trn = (getattr(best_seg, "translated_text", "") or "").strip()
        return cls._is_non_dialogue_sound_cue(src, trn)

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
        """요청 구간과 동일 성문을 공유하는 근접 대사(또는 최대 2.2s 간격 연속 발화 병합)를 선택합니다."""
        import numpy as _np

        req_dur = max(0.0, req_end - req_start)
        nearby: list[tuple[int, SubtitleSegment]] = []
        for i, seg in enumerate(segs):
            src = (getattr(seg, "source_text", "") or "").strip()
            trn = (getattr(seg, "translated_text", "") or "").strip()
            if not self._is_dialogue_ref_text(src, trn):
                continue
            seg_spk = (getattr(seg, "speaker", "") or "S1").strip().upper() or "S1"
            if raw_spk and seg_spk != speaker_key:
                continue
            if abs(float(seg.start_sec) - req_start) <= 45.0:
                nearby.append((i, seg))
        # 인접 8초 이내의 충분히 긴 발화(>=1.5s)를 먼저 평가해 0.8s 단문 클립 고립 방지
        nearby.sort(
            key=lambda pair: (
                0
                if (
                    float(pair[1].end_sec) - float(pair[1].start_sec) >= 1.5
                    and abs(float(pair[1].start_sec) - req_start) <= 8.0
                )
                else 1,
                abs(float(pair[1].start_sec) - req_start),
            )
        )

        best_span: Optional[tuple[float, float, str, float, Any]] = None
        best_score = -1e9
        checked = 0
        # 명료 음성(voice_sub>=0.60)은 0.35 유지(짧은 다른 화자 구분), 잔잔한 BGM(voice_sub<0.60)일 때만 인접 5초 이내 0.14 허용
        strict_clear_query = req_voice_sub >= 0.60
        for _, (seg_idx, cand) in enumerate(nearby):
            if checked >= 8:
                break
            c_start = max(0.0, float(cand.start_sec))
            c_end = max(c_start + 0.35, float(cand.end_sec))
            c_dur = c_end - c_start
            if c_dur < 0.7 or c_dur > 14.0:
                continue
            checked += 1
            cand_emb, is_speech = self._extract_ref_embedding(c_start, c_end)
            if not is_speech:
                continue
            sim = 1.0
            if query_emb is not None and cand_emb is not None:
                sim = float(_np.dot(query_emb, cand_emb))
                if abs(c_start - req_start) > 0.25:
                    if strict_clear_query or abs(c_start - req_start) > 5.0:
                        if sim < 0.35:
                            continue
                    elif sim < 0.14:
                        continue

            # 뒤이어 2.2초 이내 간격으로 같은 화자 대사가 이어지면 3.6~6.0초 명료 클립으로 병합
            span_start = c_start
            span_end = min(c_start + 6.0, c_end)
            span_txt = (getattr(cand, "source_text", "") or "").strip()
            for nxt in segs[seg_idx + 1 : seg_idx + 4]:
                if (span_end - span_start) >= 3.8:
                    break
                nxt_src = (getattr(nxt, "source_text", "") or "").strip()
                nxt_trn = (getattr(nxt, "translated_text", "") or "").strip()
                if not self._is_dialogue_ref_text(nxt_src, nxt_trn):
                    break
                nxt_spk = (getattr(nxt, "speaker", "") or "S1").strip().upper() or "S1"
                if raw_spk and nxt_spk != speaker_key:
                    break
                gap = float(nxt.start_sec) - span_end
                if gap > 2.2:
                    break
                if float(nxt.end_sec) - span_start > 6.4:
                    break
                nxt_emb, nxt_speech = self._extract_ref_embedding(float(nxt.start_sec), float(nxt.end_sec))
                if not nxt_speech:
                    break
                anchor_cmp = cand_emb if cand_emb is not None else query_emb
                min_merge_sim = 0.25 if (gap <= 2.2 and raw_spk) else 0.38
                if anchor_cmp is not None and nxt_emb is not None and float(_np.dot(anchor_cmp, nxt_emb)) < min_merge_sim:
                    break
                span_end = float(nxt.end_sec)
                span_txt = f"{span_txt} {nxt_src}".strip()

            span_dur = span_end - span_start
            sc = self._score_tts_ref_candidate(span_dur, span_txt)
            if span_dur >= 2.2:
                sc += 2.2
            if span_dur >= 4.0:
                sc += 1.2
            sc += max(0.0, sim) * 1.5 - min(2.0, abs(span_start - req_start) / 25.0)
            if sc > best_score:
                best_score = sc
                best_span = (span_start, span_end, span_txt, sc, cand_emb if cand_emb is not None else query_emb)
            # 3.8초 이상 충분한 동일 성문 참조가 확보되면 추가 검색 조기 종료
            if span_dur >= 3.8 and (sim >= 0.40 or (abs(span_start - req_start) <= 5.0 and sim >= 0.20)):
                break

        if best_span is None and req_dur >= 0.55:
            q_speech = query_emb is not None
            if q_speech:
                best_span = (req_start, min(req_start + 6.0, req_end), "", 1.0, query_emb)
        return best_span

    @staticmethod
    def _touch_cluster_scene(entry: dict[str, Any], req_start: float, req_end: float) -> None:
        windows = entry.setdefault("scene_windows", [])
        for win in windows:
            if (win[0] - 10.0) <= req_start <= (win[1] + 16.0):
                win[0] = min(win[0], req_start)
                win[1] = max(win[1], req_end)
                return
        windows.append([req_start, req_end])

    def get_tts_speaker_reference(
        self,
        speaker: str = "",
        *,
        segment_start_sec: Optional[float] = None,
        segment_end_sec: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """Qwen3-TTS 원음 클론용 화자(성문 클러스터) 대표 WAV와 원문 전사를 반환합니다."""
        import numpy as _np

        raw_spk = (speaker or "").strip().upper()
        key = raw_spk or "S1"
        safe_name = re.sub(r"[^A-Za-z0-9_\-]", "_", key)

        with self._speaker_ref_lock:
            with self._cond:
                segs = list(self._segments)

            # 특정 대사 구간이 함께 전달되면 동일 성문 클러스터 재사용 또는 근접 씬 발화 기준으로 추출
            if segment_start_sec is not None:
                req_start = max(0.0, float(segment_start_sec))
                req_end = max(req_start + 0.45, float(segment_end_sec or (req_start + 1.8)))
                is_non_dialogue = self._segment_is_non_dialogue_cue(segs, req_start, req_end)
                clusters = self._speaker_cluster_refs.setdefault(key, [])

                # *...*, [음악] 등 비발화 캡션 구간은 새 클러스터 생성을 금지하고 기존 최근 클러스터만 반환
                if is_non_dialogue:
                    if clusters:
                        closest = min(
                            clusters,
                            key=lambda e: abs(float(e.get("anchor_start", 0.0)) - req_start),
                        )
                        if Path(closest.get("path", "")).is_file():
                            return dict(closest["info"])
                    return None

                query_emb, query_is_speech, query_voice_sub = self._extract_ref_audio_profile(req_start, req_end)

                if clusters:
                    local_best = None
                    local_sim = -1.0
                    local_gap = 1e9
                    best_cluster = None
                    best_sim = -1.0
                    for entry in clusters:
                        c_path = Path(entry.get("path", ""))
                        if not c_path.is_file():
                            continue
                        c_emb = entry.get("emb")
                        if query_emb is not None and c_emb is not None:
                            sim = float(_np.dot(query_emb, c_emb))
                            if sim > best_sim:
                                best_sim = sim
                                best_cluster = entry
                            for w0, w1 in entry.get("scene_windows") or []:
                                if (w0 - 10.0) <= req_start <= (w1 + 16.0):
                                    gap = max(0.0, req_start - w1)
                                    if sim > local_sim or (abs(sim - local_sim) < 1e-6 and gap < local_gap):
                                        local_sim = sim
                                        local_best = entry
                                        local_gap = gap
                                    break
                        elif abs(float(entry.get("anchor_start", -999.0)) - req_start) <= 30.0:
                            local_best = entry
                            local_sim = 1.0
                            local_gap = 0.0
                            break

                    # 1) 현재 진행 중인 동일 씬 내부: 일반 sim>=0.24 또는 BGM 마스킹(voice_sub<0.60) & 공백<=10s 내 sim>=0.04 유지
                    if local_best is not None and (
                        local_sim >= 0.24
                        or (query_voice_sub < 0.60 and local_gap <= 10.0 and local_sim >= 0.04)
                    ):
                        self._touch_cluster_scene(local_best, req_start, req_end)
                        return dict(local_best["info"])

                    # 2) 전역 재매칭: 멀리 떨어진 다른 씬의 동일 성문(>=0.35)만 허용해 무관한 BGM 클러스터 점프 차단
                    if best_cluster is not None and query_is_speech and best_sim >= 0.35:
                        self._touch_cluster_scene(best_cluster, req_start, req_end)
                        return dict(best_cluster["info"])

                span = self._build_local_cluster_span(
                    segs=segs,
                    speaker_key=key,
                    raw_spk=raw_spk,
                    req_start=req_start,
                    req_end=req_end,
                    query_emb=query_emb,
                    req_voice_sub=query_voice_sub,
                )
                if span is not None:
                    sp_start, sp_end, sp_txt, sp_score, sp_emb = span
                    sp_dur = min(6.5, max(0.55, sp_end - sp_start))
                    self._speaker_cluster_seq += 1
                    cid = f"c{self._speaker_cluster_seq}"
                    out_wav = self._tts_ref_dir() / f"{safe_name}_{cid}.wav"
                    extracted = self._extract_tts_ref_clip(out_wav, start_sec=sp_start, duration_sec=sp_dur)
                    if extracted is not None and extracted.is_file():
                        # 병합된 전체 참조 오디오(S1_cN.wav) 자체의 성문을 저장해 후속 발화 전 구간과 일관 매칭
                        final_emb = sp_emb
                        try:
                            ext_pcm, ext_sr = self._read_wav_pcm_float32(extracted)
                            ext_embedder = get_shared_speaker_embedder()
                            if ext_embedder is not None and ext_pcm.size > 0:
                                calc_emb = ext_embedder.extract_embedding(ext_pcm, ext_sr)
                                if calc_emb is not None:
                                    final_emb = calc_emb
                        except Exception:
                            pass
                        info = {
                            "path": str(extracted),
                            "text": sp_txt,
                            "duration": round(sp_dur, 3),
                            "score": sp_score,
                            "cache_key": f"{self.session_id}:{key}:{cid}",
                        }
                        clusters.append(
                            {
                                "emb": final_emb,
                                "anchor_start": sp_start,
                                "scene_windows": [[min(sp_start, req_start), max(sp_start + sp_dur, req_end)]],
                                "path": str(extracted),
                                "info": info,
                            }
                        )
                        while len(clusters) > 12:
                            clusters.pop(0)
                        self._speaker_refs.setdefault(key, info)
                        return dict(info)

            cached = self._speaker_refs.get(key)
            if cached is not None and Path(cached.get("path", "")).is_file():
                return dict(cached)
            if not raw_spk and self._speaker_refs:
                for item in self._speaker_refs.values():
                    if Path(item.get("path", "")).is_file():
                        return dict(item)

            scored_cands: list[tuple[float, SubtitleSegment]] = []
            for pass_strict in (True, False):
                for seg in segs:
                    txt = (getattr(seg, "source_text", "") or "").strip()
                    trn = (getattr(seg, "translated_text", "") or "").strip()
                    if not self._is_dialogue_ref_text(txt, trn):
                        continue
                    dur = float(seg.end_sec) - float(seg.start_sec)
                    if dur < 1.3 or dur > 14.0:
                        continue
                    seg_spk = (getattr(seg, "speaker", "") or "S1").strip().upper() or "S1"
                    if pass_strict and raw_spk and seg_spk != key:
                        continue
                    sc = self._score_tts_ref_candidate(dur, txt)
                    if dur >= 2.2:
                        sc += 2.0
                    scored_cands.append((sc, seg))
                if scored_cands:
                    break

            if not scored_cands:
                return None

            scored_cands.sort(key=lambda item: item[0], reverse=True)
            best_seg: Optional[SubtitleSegment] = None
            best_score = scored_cands[0][0]
            out_wav = self._tts_ref_dir() / f"{safe_name}.wav"
            for sc, cand_seg in scored_cands[:6]:
                extract_start = max(0.0, float(cand_seg.start_sec))
                raw_dur = float(cand_seg.end_sec) - extract_start
                extract_dur = min(6.5, max(2.2, raw_dur))
                extracted = self._extract_tts_ref_clip(out_wav, start_sec=extract_start, duration_sec=extract_dur)
                if extracted is None or not extracted.is_file():
                    continue
                try:
                    pcm, sr = self._read_wav_pcm_float32(extracted)
                    is_speech, _, _ = self._analyze_wav_dialogue_quality(pcm, sr)
                except Exception:
                    is_speech = True
                if is_speech or best_seg is None:
                    best_seg = cand_seg
                    best_score = sc
                    if is_speech:
                        break

            if best_seg is None or not out_wav.is_file():
                return None

            extract_start = max(0.0, float(best_seg.start_sec))
            extract_dur = min(6.5, max(2.2, float(best_seg.end_sec) - extract_start))
            info = {
                "path": str(out_wav),
                "text": (best_seg.source_text or "").strip(),
                "duration": round(extract_dur, 3),
                "score": best_score,
                "cache_key": f"{self.session_id}:{key}",
            }
            self._speaker_refs[key] = info
            return dict(info)

    def _build_saved_state_locked(self, *, is_completed: Optional[bool] = None) -> SavedSessionState:
        dur = float(self.duration_sec)
        intervals = self._intervals.as_tuples()
        segments = list(self._segments)
        comp_flag = (
            bool(is_completed)
            if is_completed is not None
            else (
                self.status == LiveSessionStatus.COMPLETED
                or (dur > 0 and self._intervals.covered_span_in_range(0.0, dur) >= dur - 0.5)
            )
        )
        return SavedSessionState(
            state_key=self._state_key,
            video_path=self.options.source_url or str(self.options.video_path.resolve()),
            duration_sec=dur,
            playback_sec=float(self.playback_sec),
            detected_language=self.detected_language,
            source_lang=self.options.source_lang,
            target_lang=self._effective_target_lang(self.detected_language),
            intervals=intervals,
            segments=segments,
            is_completed=comp_flag,
            media_title=self.options.media_title,
            has_user_edits=bool(self._has_user_edits),
        )

    def _export_portable_backup(
        self,
        *,
        snapshot: Optional[SavedSessionState] = None,
        force: bool = False,
        target_path: Optional[Path] = None,
    ) -> Optional[Path]:
        """로컬 영상 폴더에 `.substream.json` 포터블 백업 파일을 자동 동기화합니다."""
        if not self._persistence_enabled:
            return None
        if target_path is None:
            if self.options.source_url:
                return None
            try:
                if not self.options.video_path.is_file():
                    return None
            except OSError:
                return None

        with self._cond:
            snap = snapshot or self._build_saved_state_locked()
            if not snap.segments:
                return None
            edited_copy = set(self._user_edited_indices)
            rev = int(self._backup_revision)
            spk_count = sum(1 for s in snap.segments if getattr(s, "speaker", ""))
            sig = (len(snap.segments), bool(snap.is_completed), len(edited_copy), rev, spk_count)

        out_path = target_path
        if out_path is None:
            existing = find_backup_json_path(self.options.video_path, media_title=self.options.media_title)
            if not force and not snap.is_completed and not snap.has_user_edits and existing is None:
                return None
            out_path = existing or target_backup_json_path(self.options.video_path)

        if not force and self._last_saved_backup_sig == sig and out_path.is_file():
            return out_path

        try:
            q_sig = build_portable_quality_signature(self.options, self._settings)
            saved_path = save_substream_backup(
                out_path,
                snap,
                glossary=getattr(self.options, "glossary", ""),
                speaker_diarization_mode=getattr(self.options, "speaker_diarization_mode", "gender_fixed"),
                quality_signature=q_sig,
                subtitle_input_profile=build_subtitle_input_profile(self.options),
                user_edited_indices=edited_copy,
                video_filename=self.options.video_path.name if not self.options.source_url else None,
            )
            self._last_saved_backup_sig = sig
            self.backup_file_path = saved_path
            return saved_path
        except Exception as exc:
            logger.warning("포터블 백업(.substream.json) 저장 실패 (%s): %s", self.session_id, exc)
            return None

    def _persist_state(self, *, is_completed: Optional[bool] = None) -> None:
        """현재까지 확보된 구간·자막을 압축 저장소에 영구 저장하고 포터블 백업을 동기화합니다."""
        if not self._persistence_enabled:
            return
        with self._cond:
            snapshot = self._build_saved_state_locked(is_completed=is_completed)
            if snapshot.duration_sec <= 0 or (not snapshot.intervals and not snapshot.segments):
                return
        if self._state_repo is not None and self._state_key:
            try:
                comp_bytes = self._state_repo.save(snapshot)
                self._last_persist_monotonic = time.monotonic()
                with self._cond:
                    self.saved_compressed_bytes = int(comp_bytes)
            except Exception as exc:
                logger.warning("작업 상태 자동 저장 실패 (%s): %s", self.session_id, exc)
        self._export_portable_backup(snapshot=snapshot)

    def _maybe_persist_incremental(self, *, min_interval_sec: float = 4.0) -> None:
        """장편 청크/기존자막 처리 중 중간 진행률(구간·세그먼트)을 주기적으로 체크포인트 저장합니다."""
        if not self._persistence_enabled or self.stop_flag:
            return
        if (time.monotonic() - float(self._last_persist_monotonic or 0.0)) < float(min_interval_sec):
            return
        self._persist_state(is_completed=False)

    def _build_speaker_clusterer(self) -> OnlineSpeakerClusterer:
        cache_dir = None
        if self._settings is not None and hasattr(self._settings, "resolve_path"):
            try:
                cache_dir = self._settings.resolve_path(self._settings.models_cache_dir)
            except Exception:
                cache_dir = None
        mode = str(getattr(self.options, "speaker_diarization_mode", "gender_fixed") or "gender_fixed")
        return OnlineSpeakerClusterer(
            models_cache_dir=cache_dir,
            enable_neural_embedding=getattr(self._settings, "enable_speaker_embedding_onnx", True),
            enable_gender=True,
            speaker_mode=mode,
        )

    def _enrich_segments_with_speaker_donor(
        self,
        segments: list[SubtitleSegment],
        *,
        extra_donor: Optional[SavedSessionState] = None,
    ) -> int:
        """화자 정보가 비어 있는 세그먼트에 동일 영상의 다른 저장 상태/백업에서 분석된 화자·성별을 보충합니다."""
        if not segments:
            return 0
        if all(
            getattr(s, "speaker", "") or getattr(s, "speaker_gender", "")
            for s in segments
        ):
            return 0

        donor = extra_donor
        if donor is None or not any(
            getattr(d, "speaker", "") or getattr(d, "speaker_gender", "")
            for d in (donor.segments or [])
        ):
            load_donor = getattr(self._state_repo, "load_latest_speaker_donor", None) if self._state_repo is not None else None
            if callable(load_donor):
                try:
                    donor = load_donor(str(self.options.video_path), exclude_key=self._state_key)
                except Exception as exc:
                    logger.debug("화자 보충 donor 조회 생략 (%s): %s", self.session_id, exc)
                    donor = None
            if (
                (donor is None or not donor.segments)
                and not self.options.source_url
                and self.options.subtitle_extractor is None
                and self.options.video_path.is_file()
            ):
                loaded_bk = load_substream_backup(
                    self.options.video_path,
                    media_title=self.options.media_title,
                    state_key=self._state_key or "",
                )
                if loaded_bk is not None:
                    donor = loaded_bk[0]
        if donor is None or not donor.segments:
            return 0
        donor_with_spk = [
            d
            for d in donor.segments
            if getattr(d, "speaker", "") or getattr(d, "speaker_gender", "")
        ]
        if not donor_with_spk:
            return 0

        enriched = 0
        for seg in segments:
            if getattr(seg, "speaker", "") or getattr(seg, "speaker_gender", ""):
                continue
            best_donor: Optional[SubtitleSegment] = None
            best_score = -1e9
            for cand in donor_with_spk:
                overlap = min(seg.end_sec, cand.end_sec) - max(seg.start_sec, cand.start_sec)
                start_diff = abs(seg.start_sec - cand.start_sec)
                if overlap <= 0.15 and start_diff > 0.85:
                    continue
                score = overlap - start_diff * 0.65
                if score > best_score:
                    best_score = score
                    best_donor = cand
            if best_donor is None:
                continue
            if best_donor.speaker:
                seg.speaker = best_donor.speaker
            if not seg.speaker_gender and best_donor.speaker_gender:
                seg.speaker_gender = best_donor.speaker_gender
            if not seg.voice_id and best_donor.voice_id:
                seg.voice_id = best_donor.voice_id
            if (
                getattr(seg, "speech_onset_sec", None) is None
                and getattr(best_donor, "speech_onset_sec", None) is not None
            ):
                seg.speech_onset_sec = best_donor.speech_onset_sec
            enriched += 1
        return enriched

    def enable_speaker_analysis(self, speaker_mode: Optional[str] = None) -> dict[str, Any]:
        """재생 도중 AI 더빙 자동 성별 매칭을 켠 경우 이후 청크는 물론 기존 자막에도 소급 적용합니다."""
        with self._cond:
            self.options.enable_speaker_diarization = True
            if speaker_mode:
                self.options.speaker_diarization_mode = str(speaker_mode).strip() or "gender_fixed"
            if self._speaker_clusterer is None:
                self._speaker_clusterer = self._build_speaker_clusterer()
            elif speaker_mode:
                self._speaker_clusterer.set_speaker_mode(self.options.speaker_diarization_mode)
                self._reconcile_segments_with_clusterer_locked()
            pending_count = sum(
                1
                for seg in self._segments
                if not (seg.speaker_gender or seg.voice_id) or getattr(seg, "speech_onset_sec", None) is None
            )
            scheduled = False
            if (
                pending_count > 0
                and not self.stop_flag
                and (
                    self._speaker_backfill_thread is None
                    or not self._speaker_backfill_thread.is_alive()
                )
            ):
                t = threading.Thread(
                    target=self._run_speaker_backfill,
                    name=f"live-spk-backfill-{self.session_id}",
                    daemon=True,
                )
                self._speaker_backfill_thread = t
                t.start()
                scheduled = True
            profiles = self._speaker_clusterer.get_speaker_profiles()
            return {
                "enabled": True,
                "mode": getattr(self._speaker_clusterer, "speaker_mode", "gender_fixed"),
                "speakers": profiles,
                "backfill_scheduled": scheduled,
                "pending_segments": pending_count,
            }

    def _reconcile_segments_with_clusterer_locked(self) -> bool:
        """모드 전환 시 기존 세그먼트의 화자/성별/성우 매핑을 현재 클러스터 상태로 정리합니다."""
        if self._speaker_clusterer is None:
            return False
        profiles = self._speaker_clusterer.get_speaker_profiles()
        by_gender: dict[str, dict[str, Any]] = {}
        for prof in profiles.values():
            g = str(prof.get("gender") or "")
            if g and g not in by_gender:
                by_gender[g] = prof
        updated = False
        for idx, seg in enumerate(self._segments):
            if seg.index in self._user_edited_indices:
                continue
            if seg.speaker and seg.speaker in profiles:
                continue
            target = by_gender.get(seg.speaker_gender) if seg.speaker_gender else None
            if target is not None:
                self._segments[idx] = replace(
                    seg,
                    speaker=str(target.get("speaker") or seg.speaker),
                    voice_id=str(target.get("voice_id") or seg.voice_id),
                )
                updated = True
        return updated

    def _run_speaker_backfill(self) -> None:
        """이미 생성된 자막 구간 중 화자·성별 또는 실제 발화 시작점(onset) 정보가 비어 있는 구간을 백그라운드에서 소급 분석합니다."""
        with self._cond:
            if self.stop_flag or self._speaker_clusterer is None:
                return
            clusterer = self._speaker_clusterer
            pb = float(self.playback_sec)
            pending = [
                (
                    int(seg.index),
                    float(seg.start_sec),
                    float(seg.end_sec),
                    str(seg.source_text or ""),
                )
                for seg in self._segments
                if seg.index not in self._user_edited_indices
                and (
                    not (seg.speaker_gender or seg.voice_id)
                    or getattr(seg, "speech_onset_sec", None) is None
                )
            ]

        if not pending:
            return

        # 현재 재생 위치 직전(-3초) 이후 구간을 먼저 분석해 체감 대기 시간 최소화
        ahead_items = sorted((item for item in pending if item[2] >= pb - 3.0), key=lambda x: x[1])
        behind_items = sorted((item for item in pending if item[2] < pb - 3.0), key=lambda x: x[1])

        def _group_windows(
            items: list[tuple[int, float, float, str]]
        ) -> list[list[tuple[int, float, float, str]]]:
            windows: list[list[tuple[int, float, float, str]]] = []
            cur: list[tuple[int, float, float, str]] = []
            for item in items:
                if not cur:
                    cur = [item]
                    continue
                span = item[2] - cur[0][1]
                gap = item[1] - cur[-1][2]
                if span > 60.0 or gap > 14.0:
                    windows.append(cur)
                    cur = [item]
                else:
                    cur.append(item)
            if cur:
                windows.append(cur)
            return windows

        windows = _group_windows(ahead_items) + _group_windows(behind_items)
        any_updated = False
        try:
            with tempfile.TemporaryDirectory(prefix=f"substream_spk_{self.session_id}_") as tmp_dir:
                tmp_root = Path(tmp_dir)
                for w_idx, win_items in enumerate(windows):
                    with self._cond:
                        if self.stop_flag:
                            break
                    win_start = max(0.0, win_items[0][1] - 0.15)
                    win_end = max(win_start + 0.5, win_items[-1][2] + 0.15)
                    wav_path = tmp_root / f"backfill_{w_idx}.wav"
                    try:
                        extracted = self._extract_wav_with_refresh(
                            wav_path,
                            audio_filter=None,
                            start_sec=win_start,
                            duration_sec=win_end - win_start,
                        )
                    except Exception as exc:
                        logger.debug(
                            "화자 소급 분석 오디오 추출 생략 (%s %.1f~%.1fs): %s",
                            self.session_id,
                            win_start,
                            win_end,
                            exc,
                        )
                        continue

                    win_audio = load_wav_mono_16k(extracted)
                    speech_profile = (
                        compute_chunk_speech_profile(win_audio, 16000)
                        if win_audio is not None and win_audio.size > 0
                        else None
                    )

                    pending_events: list[dict[str, Any]] = []
                    for seg_idx, s_start, s_end, s_text in win_items:
                        with self._cond:
                            if self.stop_flag:
                                break
                            cur_seg = next((s for s in self._segments if s.index == seg_idx), None)
                            if cur_seg is None:
                                continue
                            need_speaker = not (cur_seg.speaker_gender or cur_seg.voice_id)
                            need_onset = getattr(cur_seg, "speech_onset_sec", None) is None

                        if not (need_speaker or need_onset):
                            continue

                        onset_sec = s_start
                        if need_onset and speech_profile is not None:
                            onset_sec = detect_speech_onset_in_profile(
                                s_start,
                                s_end,
                                text=s_text,
                                profile=speech_profile,
                                profile_start_sec=win_start,
                            )

                        eff_start = onset_sec if (need_onset and speech_profile is not None) else s_start
                        prof = None
                        if need_speaker:
                            local_start = max(0.0, eff_start - win_start)
                            local_end = max(local_start + 0.15, s_end - win_start)
                            prof = clusterer.assign_profile_from_wav_slice(
                                extracted,
                                local_start_sec=local_start,
                                local_end_sec=local_end,
                            )
                            self._maybe_capture_tts_ref_from_wav(
                                speaker=prof.speaker or "S1",
                                wav_path=extracted,
                                local_start_sec=local_start,
                                local_end_sec=local_end,
                                source_text=s_text,
                            )

                        with self._cond:
                            if self.stop_flag:
                                break
                            target = next((s for s in self._segments if s.index == seg_idx), None)
                            if target is None or target.index in self._user_edited_indices:
                                continue
                            seg_changed = False
                            if getattr(target, "speech_onset_sec", None) is None and speech_profile is not None:
                                target.speech_onset_sec = round(onset_sec, 3)
                                if onset_sec - target.start_sec >= 0.14 and onset_sec <= target.end_sec - 0.30:
                                    target.start_sec = round(onset_sec, 3)
                                seg_changed = True
                            if (
                                not (target.speaker_gender or target.voice_id)
                                and prof is not None
                                and (prof.speaker or prof.gender or prof.voice_id)
                            ):
                                target.speaker = prof.speaker
                                target.speaker_gender = prof.gender
                                target.voice_id = prof.voice_id
                                seg_changed = True
                            if not seg_changed:
                                continue
                            any_updated = True
                            pending_events.append(
                                {
                                    "type": "subtitle_update",
                                    "session_id": self.session_id,
                                    "segment": target.to_dict(),
                                }
                            )
                            if len(pending_events) >= 8:
                                for evt in pending_events:
                                    self._publish_locked(evt)
                                pending_events.clear()

                    if pending_events:
                        with self._cond:
                            if not self.stop_flag:
                                for evt in pending_events:
                                    self._publish_locked(evt)

                    for candidate in {wav_path, extracted}:
                        if isinstance(candidate, Path) and candidate.exists():
                            try:
                                candidate.unlink(missing_ok=True)
                            except OSError:
                                pass
        except Exception as exc:
            logger.debug("화자 소급 분석 백그라운드 워커 종료 (%s): %s", self.session_id, exc)
        finally:
            if any_updated and self._persistence_enabled:
                self._persist_state()

    def get_speaker_profiles(self) -> dict[str, dict[str, Any]]:
        """현재까지 감지된 화자·성별·추천 성우 매핑 테이블을 반환합니다."""
        with self._cond:
            if self._speaker_clusterer is None:
                return {}
            return self._speaker_clusterer.get_speaker_profiles()

    def get_speaker_analysis_state(self) -> dict[str, Any]:
        """소급 화자·성별 분석 진행 상태와 세그먼트별 최신 화자/성우 매핑을 반환합니다."""
        with self._cond:
            backfill_running = bool(
                self._speaker_backfill_thread is not None and self._speaker_backfill_thread.is_alive()
            )
            pending_count = sum(
                1
                for seg in self._segments
                if not (seg.speaker_gender or seg.voice_id) or getattr(seg, "speech_onset_sec", None) is None
            )
            profiles = (
                self._speaker_clusterer.get_speaker_profiles()
                if self._speaker_clusterer is not None
                else {}
            )
            segments = [
                {
                    "index": seg.index,
                    "start_sec": round(float(seg.start_sec), 3),
                    "end_sec": round(float(seg.end_sec), 3),
                    "speaker": seg.speaker,
                    "speaker_gender": seg.speaker_gender,
                    "voice_id": seg.voice_id,
                    **(
                        {"speech_onset_sec": round(float(seg.speech_onset_sec), 3)}
                        if getattr(seg, "speech_onset_sec", None) is not None
                        else {}
                    ),
                }
                for seg in self._segments
                if seg.speaker or seg.speaker_gender or seg.voice_id or getattr(seg, "speech_onset_sec", None) is not None
            ]
            return {
                "enabled": bool(self.options.enable_speaker_diarization),
                "mode": str(getattr(self.options, "speaker_diarization_mode", "gender_fixed") or "gender_fixed"),
                "backfill_running": backfill_running,
                "pending_segments": pending_count,
                "speakers": profiles,
                "segments": segments,
            }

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
                if not already_covered:
                    self._batch_scheduler.reset()
                    self._epoch_first_chunk = True
                    self._epoch_chunk_index = 0
                    self._context_history.clear()
                    self._last_planned_end = None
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
            }
            self._publish_locked(payload)
        if preempted:
            self._prefetcher.clear()
        return payload

    def heartbeat(self, position_sec: float, paused: bool = False) -> dict[str, Any]:
        """플레이어 현재 재생 위치·일시정지 상태를 갱신하고 선행 버퍼가 필요해지면 워커를 깨웁니다."""
        pos = max(0.0, float(position_sec))
        with self._cond:
            if self.duration_sec > 0:
                pos = min(pos, self.duration_sec)
            self.playback_sec = pos
            self.is_paused = bool(paused)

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
                    self._cond.notify_all()

            if self.status == LiveSessionStatus.PAUSED_LOOKAHEAD and self._has_pending_work_locked():
                self._cond.notify_all()

            cur_policy = self._current_policy_locked()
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
            self._has_user_edits = True
            self._user_edited_indices.update(int(s.index) for s in self._segments)
            self._backup_revision += 1
        self._persist_state()

    def _invalidate_speaker_cluster_ranges(self, ranges: list[tuple[str, float, float]]) -> None:
        if not ranges:
            return
        with self._speaker_ref_lock:
            for spk_key, r_start, r_end in ranges:
                clean_key = (spk_key or "S1").strip().upper() or "S1"
                self._speaker_refs.pop(clean_key, None)
                entries = self._speaker_cluster_refs.get(clean_key)
                if not entries:
                    continue
                kept: list[dict[str, Any]] = []
                for entry in entries:
                    wins = entry.get("scene_windows") or []
                    rem_wins = [
                        w for w in wins if (float(w[1]) < r_start - 0.5) or (float(w[0]) > r_end + 0.5)
                    ]
                    anchor = float(entry.get("anchor_start", -999.0))
                    anchor_hit = (r_start - 1.0) <= anchor <= (r_end + 1.0)
                    if rem_wins and not anchor_hit:
                        entry["scene_windows"] = rem_wins
                        kept.append(entry)
                if kept:
                    self._speaker_cluster_refs[clean_key] = kept
                else:
                    self._speaker_cluster_refs.pop(clean_key, None)

    def _sync_existing_video_sidecars(self, segments: list[SubtitleSegment]) -> list[str]:
        if not segments or self.options.source_url:
            return []
        video_path = self.options.video_path
        try:
            if not video_path.is_file():
                return []
            resolved_video = video_path.resolve()
        except Exception:
            return []

        stem = (
            sanitize_media_title(self.options.media_title, fallback=resolved_video.stem)
            if self.options.media_title
            else resolved_video.stem
        )
        parent = resolved_video.parent
        candidates = [
            (parent / f"{stem}.smi", "smi", True),
            (parent / f"{stem}.ko.smi", "smi", False),
            (parent / f"{stem}.srt", "srt", False),
            (parent / f"{stem}.ko.srt", "srt", False),
        ]
        synced: list[str] = []
        for target_path, fmt, bilingual in candidates:
            if not target_path.is_file():
                continue
            try:
                writer = get_subtitle_writer(fmt)
                writer.write(segments, target_path, bilingual=bilingual, title=stem)
                synced.append(str(target_path))
            except Exception as exc:
                logger.warning("기존 사이드카 자막 갱신 실패 (%s): %s", target_path, exc)
        return synced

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
                        next_voice = "M3" if next_gender == "male" else "F1"
                    elif next_spk != old_spk and next_spk in known_meta and known_meta[next_spk][1]:
                        next_voice = known_meta[next_spk][1]
                    elif not getattr(target, "voice_id", "") and next_gender in ("male", "female"):
                        next_voice = "M3" if next_gender == "male" else "F1"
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
                self._user_edited_indices.add(int(target.index))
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
        self._persist_state()
        backup_path = self.backup_file_path
        if backup_path is None and sync_sidecars:
            backup_path = self._export_portable_backup(force=True)
        synced_files = self._sync_existing_video_sidecars(sorted_snapshot) if sync_sidecars else []
        return {
            "ok": True,
            "updated_count": len(updated_segments),
            "segments": [s.to_dict() for s in updated_segments],
            "saved_bytes": int(self.saved_compressed_bytes),
            "synced_files": synced_files,
            "backup_file": str(backup_path) if backup_path else None,
        }

    def _current_policy_locked(self, *, is_backfill: bool = False) -> _BatchPolicy:
        """현재 재생·버퍼·일시정지 상태에 대응하는 동적 배치 정책을 반환합니다."""
        ahead = self._intervals.buffered_ahead(self.playback_sec)
        return self._batch_scheduler.select_policy(
            effective_ahead_sec=ahead,
            is_paused=self.is_paused,
            is_backfill=is_backfill,
        )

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
            "restored_from_save": self.restored_from_save,
            "saved_bytes": self.saved_compressed_bytes,
            "gpu_used_vram_mb": gpu.used_vram_mb,
            "gpu_total_vram_mb": gpu.total_vram_mb,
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
                ),
                False,
            )

        fwd = self._intervals.next_uncovered_from(
            self.playback_sec,
            max(self.playback_sec, self.duration_sec),
            extra_covered=extra_covered,
        )
        if fwd is not None and (fwd[1] - fwd[0]) >= 0.25:
            return fwd, False

        back = self._intervals.next_uncovered_from(
            0.0,
            self.playback_sec,
            extra_covered=extra_covered,
        )
        if back is not None and (back[1] - back[0]) >= 0.25:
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

    def _supports_bulk_ramp(self) -> bool:
        """Full 모드에서 대용량 일괄 청크 확장을 적용할 장편 영상(>210초) 여부를 반환합니다."""
        return self._is_full_mode and self.duration_sec > 210.0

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
        target_bulk = long_sec if self.duration_sec > 600.0 else bulk_sec
        if is_backfill:
            return target_bulk, True
        if is_first or chunk_index <= 0:
            return first_sec, False
        if chunk_index == 1:
            return base_sec, False

        # 재생 중 전방 선행 버퍼가 45초 미만이면 대용량 일괄 청크로 넘어가지 않고 저지연 스트리밍을 유지(자막 공백 방지)
        ahead_sec = self._intervals.buffered_ahead(self.playback_sec)
        if not self.is_paused and ahead_sec < 45.0:
            return base_sec, False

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
            # 비연속 구간(백필 점프 등) 진입 시 이전 문맥이 번역을 오염시키지 않도록 초기화
            self._context_history.clear()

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

    def _merge_and_collect_new_locked(
        self,
        candidates: list[SubtitleSegment],
        *,
        updated_out: Optional[list[SubtitleSegment]] = None,
    ) -> list[SubtitleSegment]:
        added: list[SubtitleSegment] = []
        updated_seen: set[int] = set()
        for cand in candidates:
            start = max(0.0, float(cand.start_sec))
            raw_end = float(cand.end_sec)
            if raw_end <= start + 0.02:
                continue

            # Word-aligned cues already have acoustic boundaries. Do not extend
            # short speech or clip it using a character-count duration heuristic.
            end = raw_end

            duplicate = False
            replace_target: Optional[SubtitleSegment] = None
            for existing in self._segments:
                is_dup, should_replace = _analyze_overlap_duplicate(existing, cand, start, end)
                if is_dup:
                    duplicate = True
                    if should_replace:
                        replace_target = existing
                    break

            if duplicate:
                if replace_target is not None:
                    merged_end = round(max(float(replace_target.end_sec), end), 3)
                    for other in self._segments:
                        if other is replace_target:
                            continue
                        if float(replace_target.start_sec) < float(other.start_sec) < merged_end:
                            merged_end = round(
                                max(float(replace_target.start_sec) + 0.20, float(other.start_sec) - 0.02),
                                3,
                            )
                    replace_target.end_sec = merged_end
                    replace_target.source_text = cand.source_text
                    replace_target.translated_text = cand.translated_text
                    replace_target.translation_cache_key = cand.translation_cache_key
                    if cand.tier:
                        replace_target.tier = cand.tier
                    if getattr(cand, "speaker", ""):
                        replace_target.speaker = cand.speaker
                        replace_target.speaker_gender = getattr(cand, "speaker_gender", "")
                        replace_target.voice_id = getattr(cand, "voice_id", "")
                    if updated_out is not None and replace_target.index not in updated_seen:
                        updated_out.append(replace_target)
                        updated_seen.add(replace_target.index)
                continue

            # 중간 대사 없이 동일한 무대 태그([music]/[음악] 등)가 직전 큐와 연속되면 중복 추가를 생략
            cand_stage_key = normalize_stage_cue_key(cand.source_text) or normalize_stage_cue_key(cand.translated_text)
            if cand_stage_key is not None and self._segments:
                preceding = [s for s in self._segments if float(s.start_sec) <= start]
                if preceding:
                    last_prev = max(preceding, key=lambda s: float(s.start_sec))
                    prev_stage_key = normalize_stage_cue_key(last_prev.source_text) or normalize_stage_cue_key(
                        last_prev.translated_text
                    )
                    if prev_stage_key == cand_stage_key:
                        continue

            # 인접 세그먼트와 타임라인이 겹치지 않도록 클리핑(0.02초 안전 간격 확보)
            for existing in self._segments:
                if existing.start_sec <= start < existing.end_sec:
                    clipped_end = round(
                        max(existing.start_sec + 0.20, min(existing.end_sec, start - 0.02)),
                        3,
                    )
                    if abs(clipped_end - existing.end_sec) >= 0.01:
                        existing.end_sec = clipped_end
                        if updated_out is not None and existing.index not in updated_seen:
                            updated_out.append(existing)
                            updated_seen.add(existing.index)
                    if start <= existing.end_sec:
                        start = round(existing.end_sec + 0.02, 3)
                elif start < existing.start_sec < end:
                    end = round(max(start + 0.20, existing.start_sec - 0.02), 3)

            if end <= start + 0.05:
                continue

            new_seg = SubtitleSegment(
                index=self._next_seg_id,
                start_sec=round(start, 3),
                end_sec=round(end, 3),
                source_text=cand.source_text,
                translated_text=cand.translated_text,
                source_lang=cand.source_lang,
                target_lang=cand.target_lang,
                tier=cand.tier,
                speaker=getattr(cand, "speaker", ""),
                speaker_gender=getattr(cand, "speaker_gender", ""),
                voice_id=getattr(cand, "voice_id", ""),
                speech_onset_sec=getattr(cand, "speech_onset_sec", None),
                translation_cache_key=cand.translation_cache_key,
            )
            self._next_seg_id += 1
            self._segments.append(new_seg)
            added.append(new_seg)

        if added or updated_seen:
            self._segments.sort(key=lambda s: (s.start_sec, s.end_sec))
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

    def _tier2_loop(self) -> None:
        """Tier-1 초벌 자막을 백그라운드에서 문맥·용어집 검수(Tier-2)해 SSE `subtitle_update`로 반영합니다."""
        storage_prefix = normalize_glossary(self.options.glossary)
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
                dft_texts = [s.translated_text for s in draft_subs]
                with self._cond:
                    spk_regs = self._register_tracker.snapshot_hints()
                tier2_hints = build_asr_line_hints(
                    draft_subs,
                    target_lang=tgt_lang,
                    speaker_registers=spk_regs,
                )
                refine_kwargs: dict[str, Any] = {
                    "source_lang": src_lang,
                    "target_lang": tgt_lang,
                    "context_before": context_copy,
                }
                if storage_prefix and _supports_kwarg(refine_fn, "glossary"):
                    refine_kwargs["glossary"] = storage_prefix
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

                cache_writes: list[tuple[str, str, str]] = []
                updated_events: list[dict[str, Any]] = []
                with self._cond:
                    if self.stop_flag or self.generation_id != epoch_gen:
                        continue
                    harmonized_refs = self._register_tracker.resolve_batch_targets(
                        [getattr(s, "speaker", "") for s in draft_subs],
                        src_texts,
                        [(r or o.translated_text or o.source_text).strip() for o, r in zip(draft_subs, refined_list)],
                        source_lang=src_lang,
                        target_lang=tgt_lang,
                        context_before=context_copy,
                    )
                    for orig_sub, raw_ref in zip(draft_subs, harmonized_refs):
                        cleaned = wrap_korean_subtitle(
                            (raw_ref or orig_sub.translated_text or orig_sub.source_text).strip(),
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
                        if self.options.use_translation_cache and orig_sub.translation_cache_key:
                            cache_writes.append((orig_sub.source_text, cleaned, orig_sub.translation_cache_key))
                        target.translated_text = cleaned
                        target.tier = "refined"
                        updated_events.append(
                            {
                                "type": "subtitle_update",
                                "session_id": self.session_id,
                                "segment": target.to_dict(),
                            }
                        )
                    for evt in updated_events:
                        self._publish_locked(evt)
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

    def _try_extract_existing_subtitles(self, video_path: Path) -> Optional[ExtractedSubtitles]:
        """기존 자막 우선 옵션, 외부 SMI/한국어 자막, 또는 하드섭 OCR 옵션 시 추출합니다."""
        if self._retranslate_subtitles is not None:
            return self._retranslate_subtitles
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
                    ignore_sidecar=ignore_sidecar,
                    ffmpeg_bin=self._settings.ffmpeg_bin,
                    ffprobe_bin=self._settings.ffprobe_bin,
                    ocr_progress_callback=_ocr_progress,
                )
        except Exception as exc:
            logger.warning("실시간 플레이어 기존 자막 추출 실패(ASR 폴백): %s", exc)
            return None
        if extracted is None or not extracted.segments:
            return None
        if extracted.already_translated and extracted.pretranslated_segments and self._effective_target_lang(extracted.language).split("-")[0] == "ko":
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
                source_label=extracted.source_label,
                is_auto=extracted.is_auto,
                available_languages=extracted.available_languages,
            )
        return extracted

    def _run_preextracted_subtitles_loop(
        self,
        extracted: ExtractedSubtitles,
        translator: Any,
        model_cache_key: str,
    ) -> None:
        """기존 자막 세그먼트를 ASR 없이 재생 헤드/선행 버퍼 기준으로 즉시 번역·스트리밍합니다.
        이미 한국어 번역이 포함된 자막(already_translated=True)이면 번역기 호출 없이 즉시 전체 출력합니다.
        """
        segs = extracted.segments
        total_cues = len(segs)
        last_cue_end = max(float(s.end_sec) for s in segs) if segs else 0.1
        with self._cond:
            self.detected_language = extracted.language
            if extracted.language and extracted.language != "auto":
                self._locked_source_lang = extracted.language
            if self.duration_sec <= 0.1:
                self.duration_sec = max(0.1, float(self.options.media_duration_sec or 0.0), last_cue_end)

        if extracted.already_translated and extracted.pretranslated_segments and self._effective_target_lang(extracted.language).split("-")[0] == "ko":
            pre_list = list(extracted.pretranslated_segments)
            total_pre = len(pre_list)
            self._emit_work_progress(
                "extract",
                100,
                f"기존 한국어 자막 감지({extracted.source_label}) · 오디오 추출 생략",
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
                f"한국어 자막 포함({extracted.source_label}) · 번역 처리 없이 그대로 즉시 출력",
                chunk_percent=100,
                asr_detected=total_pre,
            )
            gpu = get_gpu_status()
            self._enrich_segments_with_speaker_donor(pre_list)
            with self._cond:
                self.status = LiveSessionStatus.STREAMING
                self._intervals.add(0.0, max(self.duration_sec, last_cue_end))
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
                            f"한국어 자막({extracted.source_label}) 번역 없이 즉시 출력 완료 (100% · {len(self._segments)}문장)"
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
                            get_subtitle_writer("smi").write(
                                sorted_segs,
                                vpath.parent / f"{vpath.stem}.smi",
                                bilingual=self.options.bilingual,
                                title=vpath.stem,
                            )
                            # 하드섭 OCR 중간 단계에서 생성된 원어 단독 .smi 는 통합 .smi 완성 후 정리
                            if "하드섭 OCR" in extracted.source_label:
                                src_code = (extracted.language or "en").strip().lower()
                                for suffix in (f".{src_code}.smi", f".{src_code}.srt"):
                                    tmp_sidecar = vpath.parent / f"{vpath.stem}{suffix}"
                                    tmp_sidecar.unlink(missing_ok=True)
                            auto_saved_note = " · 같은 폴더에 한/영 통합 .SMI 자동 저장 완료"
                    except Exception as exc:
                        logger.warning("자막 번역 완료 후 SMI 자동 저장 실패: %s", exc)
                gpu = get_gpu_status()
                with self._cond:
                    self.status = LiveSessionStatus.COMPLETED
                    ahead = round(self._intervals.buffered_ahead(self.playback_sec), 1)
                    self._publish_locked(
                        {
                            "type": "status",
                            "session_id": self.session_id,
                            "status": self.status.value,
                            "message": (
                                f"기존 자막 전체 번역 완료 (100% · {len(self._segments)}문장)"
                                f"{auto_saved_note or ' · .SMI/.SRT 저장 가능'}"
                            ),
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

            translated = translate_chunk_with_cache(
                batch_segs,
                translator,
                self._cache,
                source_lang=self.detected_language,
                target_lang=self._effective_target_lang(self.detected_language),
                model_cache_key=model_cache_key,
                use_cache=self.options.use_translation_cache,
                context_before=context_copy,
                max_line_chars=self.options.max_line_chars,
                glossary=self.options.glossary,
                reflection_pass=self.options.reflection_pass,
                register_tracker=self._register_tracker,
                concise_dubbing=bool(getattr(self.options, "concise_dubbing", False)),
                cancel_check=lambda: self._is_stale(epoch_gen),
                allow_unresolved_fallback=True,
            )
            eff_tgt_ext = self._effective_target_lang(self.detected_language)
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
        """선행 자막이 충분히 확보된 상태에서 Qwen3 GPU 합성 중이면 SM 경합 방지를 위해 잠시 양보합니다."""
        if plan is not None and plan.is_backfill:
            return
        if float(ahead_sec or 0.0) < 12.0:
            return
        if not is_gpu_tts_busy():
            return
        target_epoch = plan.epoch_gen if plan is not None else check_epoch
        deadline = time.monotonic() + max(0.2, float(max_wait_sec))
        while is_gpu_tts_busy():
            if self.stop_flag:
                return
            if target_epoch is not None and self._is_stale(target_epoch):
                return
            rem = deadline - time.monotonic()
            if rem <= 0:
                return
            if wait_while_gpu_tts_busy(min(0.25, rem)):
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
                if not extracted_subs.already_translated:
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

            asr_engine = self._asr_registry.get_engine(self.options.asr_backend)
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

            # 첫 청크 오디오 추출/ASR과 동시에 로컬 LLM(llama-server)을 백그라운드 사전 기동하여 초기 지연 단축
            # 단, 명시적 동일 언어(예: 한국어 영상 → 한국어 자막)는 번역을 건너뛰므로 LLM 기동을 생략
            warmup_fn = getattr(translator, "warmup", None)
            eff_explicit_tgt = self._effective_target_lang(self.options.source_lang)
            same_explicit_lang = is_same_language_passthrough(self.options.source_lang, eff_explicit_tgt)
            if (
                not same_explicit_lang
                and callable(warmup_fn)
                and getattr(translator, "translator_id", "") == "llm_local"
                and not bool(getattr(translator, "is_loaded", True))
            ):
                gpu_info = get_gpu_status(refresh=False)
                if (
                    gpu_info.total_vram_mb >= 12000
                    or self.options.device == "cpu"
                    or not gpu_info.cuda_available
                ):
                    def _safe_warmup() -> None:
                        try:
                            if not self.stop_flag:
                                warmup_fn()
                        except Exception as w_exc:
                            logger.debug("번역기 백그라운드 사전 기동 보류(청크 번역 시 재시도): %s", w_exc)

                    t_warm = threading.Thread(
                        target=_safe_warmup,
                        name=f"live-warmup-{self.session_id}",
                        daemon=True,
                    )
                    self._warmup_thread = t_warm
                    t_warm.start()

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

            preset = ASR_PRESETS.get(self.options.asr_preset, ASR_PRESETS["accurate_v3"])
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
                    self._persist_state(is_completed=True)
                    gpu = get_gpu_status()
                    with self._cond:
                        self.status = LiveSessionStatus.COMPLETED
                        ahead = round(self._intervals.buffered_ahead(self.playback_sec), 1)
                        cur_policy = self._current_policy_locked()
                        self._publish_locked(
                            {
                                "type": "status",
                                "session_id": self.session_id,
                                "status": self.status.value,
                                "message": (
                                    f"전체 영상 자막 생성 완료 (100% · {len(self._segments)}문장) · "
                                    ".SMI/.SRT 저장 가능"
                                ),
                                "position_sec": round(self.playback_sec, 2),
                                "duration_sec": round(self.duration_sec, 2),
                                "buffer_mode": "full" if self._is_full_mode else "lookahead_3m",
                                "lookahead_sec": self.options.lookahead_sec,
                                "buffered_ahead_sec": ahead,
                                "buffer_percent": 100,
                                "covered_intervals": self._intervals.to_list(),
                                "batch_target": cur_policy.target_count,
                                "batch_label": "전체 완료",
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
                            asr_engine=asr_engine,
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
                            for eng in (translator, asr_engine):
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

    def _process_chunk(
        self,
        *,
        plan: _ChunkPlan,
        video_path: Path,
        temp_dir: Path,
        audio_filter: Optional[str],
        asr_engine: Any,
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
            with self._cond:
                effective_source_lang = self._locked_source_lang or self.options.source_lang

            asr_opts = PipelineOptions(
                video_path=video_path,
                asr_backend=self.options.asr_backend,
                asr_preset=self.options.asr_preset,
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
                glossary=self.options.glossary,
                media_title=self.options.media_title,
                asr_initial_prompt=getattr(self.options, "asr_initial_prompt", ""),
            )

            def on_lang(lang: str, prob: float) -> None:
                clean_lang = (lang or "").strip().lower()
                if not clean_lang or clean_lang == "auto":
                    return
                newly_locked = False
                with self._cond:
                    self.detected_language = clean_lang
                    if self._locked_source_lang is None:
                        self._lang_vote_history.append(clean_lang)
                        consecutive_agree = (
                            len(self._lang_vote_history) >= 2
                            and self._lang_vote_history[-1] == self._lang_vote_history[-2]
                        )
                        if float(prob or 0.0) >= 0.65 or consecutive_agree:
                            self._locked_source_lang = clean_lang
                            newly_locked = True
                            self._publish_locked(
                                {
                                    "type": "language_detected",
                                    "detected_language": clean_lang,
                                    "effective_target_lang": self._effective_target_lang(clean_lang),
                                    "probability": round(float(prob or 0.0), 3),
                                    "locked": True,
                                }
                            )
                if newly_locked:
                    logger.info(
                        "LivePlayerSession %s: 원어 자동 감지 확정 → %s (신뢰도 %.1f%%)",
                        self.session_id,
                        clean_lang,
                        float(prob or 0.0) * 100.0,
                    )

            pending_batch: list[AsrSegment] = []
            pending_started_at: Optional[float] = None
            pending_chars: int = 0
            prev_text = ""
            consecutive_same = 0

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
                nonlocal prev_text, consecutive_same
                g_start = extract_start + float(seg.start_sec)
                g_end = extract_start + float(seg.end_sec)
                if overlap > 0 and (
                    g_end <= plan.chunk_start + 0.05
                    or (
                        g_start < plan.chunk_start - 0.15
                        and (plan.chunk_start - g_start) >= 0.60 * max(0.1, g_end - g_start)
                    )
                ):
                    return None
                text = seg.text.strip()
                if self.options.enable_hallucination_filter:
                    if is_hallucinated_text(text) or is_low_confidence_filler(
                        text, seg.avg_logprob, seg.no_speech_prob
                    ):
                        return None
                    text = normalize_repetitions(text)
                    if text == prev_text:
                        consecutive_same += 1
                        if consecutive_same >= 2:
                            return None
                    else:
                        consecutive_same = 0
                    prev_text = text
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
            ) -> None:
                nonlocal asr_done_sec, trans_done_sec
                if not batch_segs or self._is_stale(plan.epoch_gen):
                    return
                batch_segs = coalesce_asr_segments(batch_segs)
                if not batch_segs:
                    return
                with self._cond:
                    context_copy = list(self._context_history[-6:])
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

                translate_chunk_with_cache(
                    batch_segs,
                    translator,
                    self._cache,
                    source_lang=self.detected_language,
                    target_lang=self._effective_target_lang(self.detected_language),
                    model_cache_key=model_cache_key,
                    use_cache=self.options.use_translation_cache,
                    context_before=context_copy,
                    max_line_chars=self.options.max_line_chars,
                    glossary=self.options.glossary,
                    reflection_pass=False if tier2_async else self.options.reflection_pass,
                    on_partial_translated=lambda subs: _emit_batch_subs(subs, is_final_tail=False),
                    default_tier="draft" if tier2_async else "final",
                    defer_cache_write=tier2_async,
                    register_tracker=self._register_tracker,
                    concise_dubbing=bool(getattr(self.options, "concise_dubbing", False)),
                    cancel_check=lambda: self._is_stale(plan.epoch_gen),
                    allow_unresolved_fallback=True,
                )

                if self._is_stale(plan.epoch_gen):
                    return

                with self._cond:
                    if self.stop_flag or self.generation_id != plan.epoch_gen:
                        return
                    trans_done_sec = max(trans_done_sec, batch_end)
                    self._intervals.add(plan.chunk_start, trans_done_sec)
                    for sub in sorted(context_subs, key=lambda s: (s.start_sec, s.index)):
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
                nonlocal pending_started_at, pending_chars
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
                if (
                    flush_reason != "end_of_chunk"
                    and len(pending_batch) >= 2
                    and is_stitch_orphan_segment(pending_batch[-1])
                ):
                    carry_orphan = pending_batch.pop()
                batch_used = len(pending_batch)
                is_local_llm = getattr(translator, "translator_id", "") == "llm_local"
                llm_loaded = bool(getattr(translator, "is_loaded", False))
                if is_local_llm and not llm_loaded:
                    trans_msg = f"[3/3] 선택한 로컬 번역 모델 로드 및 {batch_used}문장 번역 중..."
                else:
                    trans_msg = f"[3/3] {batch_used}문장 한국어 문맥 번역 중 ({range_txt})..."
                self._yield_for_gpu_tts(plan, eff_ahead)
                translate_and_publish_batch(
                    list(pending_batch),
                    batch_target=used_policy.target_count,
                    batch_label=used_policy.label,
                    trans_msg=trans_msg,
                    flush_reason=flush_reason,
                    advance_scheduler=True,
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

            chunk_emitted_count = 0
            if plan.use_bulk_pipeline:
                bulk_segments: list[AsrSegment] = []
                last_asr_emit_at = time.monotonic()
                for seg in asr_engine.transcribe_stream(
                    wav_path,
                    asr_opts,
                    on_detected_language=on_lang,
                    cancel_check=lambda: self._is_stale(plan.epoch_gen),
                ):
                    if self._is_stale(plan.epoch_gen):
                        return
                    norm = normalize_segment(seg, len(bulk_segments) + 1)
                    if norm is None:
                        continue
                    bulk_segments.append(norm)
                    chunk_emitted_count += 1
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

                bulk_segments = coalesce_asr_segments(bulk_segments)
                is_local_llm = getattr(translator, "translator_id", "") == "llm_local"
                if is_local_llm:
                    g_size = max(1, int(getattr(self._settings, "live_full_llm_group_size", 12)))
                    p_groups = max(1, int(getattr(self._settings, "live_full_llm_parallel_groups", 4)))
                    wave_size = g_size * p_groups
                else:
                    wave_size = 16

                with self._cond:
                    curr_ahead = self._intervals.buffered_ahead(self.playback_sec)
                    is_playing_tight = (not plan.is_backfill) and (not self.is_paused) and curr_ahead < 75.0
                if is_playing_tight:
                    wave_size = min(wave_size, max(16, (wave_size + 1) // 2))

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
                    on_detected_language=on_lang,
                    cancel_check=lambda: self._is_stale(plan.epoch_gen),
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

            if self._is_stale(plan.epoch_gen):
                return

            with self._cond:
                self._intervals.add(plan.chunk_start, plan.chunk_end)
                self._epoch_first_chunk = False
                self._epoch_chunk_index += 1
                done_buf_pct = self._compute_lookahead_percent_locked()
                cur_policy = self._current_policy_locked(is_backfill=plan.is_backfill)
                cur_label = "일괄 고속" if plan.use_bulk_pipeline else cur_policy.label
                done_msg = (
                    f"구간 완료 ({range_txt} · 대사 없음, 다음 구간 탐색)"
                    if chunk_emitted_count == 0
                    else f"선행 자막 확보: {plan.chunk_end:.0f}초 지점까지 처리 ({cur_label})"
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
                        "message": done_msg,
                    }
                )
            self._persist_state()
        finally:
            try:
                wav_path.unlink(missing_ok=True)
            except OSError:
                pass


def shift_segments_by_offset(
    segments: list[SubtitleSegment], offset_sec: float = 0.0
) -> list[SubtitleSegment]:
    """자막 세그먼트 타임스탬프를 전역 싱크 오프셋(`offset_sec`)만큼 비파괴적으로 이동합니다."""
    shift = float(offset_sec or 0.0)
    if abs(shift) < 1e-4:
        return segments
    shifted: list[SubtitleSegment] = []
    for seg in segments:
        new_start = max(0.0, round(float(seg.start_sec) + shift, 3))
        new_end = max(new_start + 0.2, round(float(seg.end_sec) + shift, 3))
        shifted.append(replace(seg, start_sec=new_start, end_sec=new_end))
    return shifted


class LivePlayerManager:
    """활성 실시간 플레이어 세션을 중앙에서 생성·조회·종료·저장하는 매니저."""

    def __init__(
        self,
        settings: AppSettings,
        *,
        audio_extractor: Optional[AudioExtractorInterface] = None,
        asr_registry: Optional[AsrEngineRegistry] = None,
        translator_registry: Optional[TranslatorRegistry] = None,
        cache_repo: Optional[TranslationCacheRepositoryInterface] = None,
        state_repo: Optional[SessionStateRepositoryInterface] = None,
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
        self._state_repo = state_repo or SqliteSessionStateRepository(
            settings.resolve_path(settings.session_state_db_path)
        )
        self._lock = threading.Lock()
        self._sessions: dict[str, LivePlayerSession] = {}

    @property
    def audio_extractor(self) -> AudioExtractorInterface:
        return self._audio

    def _build_retranslate_subtitles(self, options: LivePlayerOptions) -> Optional[ExtractedSubtitles]:
        """기존 세션 또는 저장 상태에서 원문·타임라인·화자 정보를 추출해 번역만 재실행할 입력을 구성합니다."""
        source_segments: list[SubtitleSegment] = []
        detected_lang = options.source_lang if options.source_lang not in ("", "auto") else "auto"
        source_dur = float(options.media_duration_sec or 0.0)
        had_corrupted_ko = False

        src_sid = str(getattr(options, "source_session_id", "") or "").strip()
        if src_sid:
            prev_session = self.get_session(src_sid)
            if prev_session is not None:
                with prev_session._cond:
                    cand_segs = list(prev_session._segments)
                    cand_lang = prev_session.detected_language or detected_lang
                    cand_dur = float(prev_session.duration_sec or 0.0)
                if cand_segs:
                    if _has_corrupted_spaceless_korean(cand_segs, cand_lang):
                        had_corrupted_ko = True
                    else:
                        source_segments = cand_segs
                        if cand_lang and cand_lang != "auto":
                            detected_lang = cand_lang
                        if source_dur <= 0 and cand_dur > 0:
                            source_dur = cand_dur

        if not source_segments and self._state_repo is not None:
            lookup_key = options.source_url or str(options.video_path.resolve())
            load_cands = getattr(self._state_repo, "load_candidates_by_video", None)
            if callable(load_cands):
                cand_states = load_cands(lookup_key, limit=12)
            else:
                load_latest = getattr(self._state_repo, "load_latest_by_video", None)
                single = load_latest(lookup_key) if callable(load_latest) else None
                cand_states = [single] if single is not None else []
            for saved in cand_states:
                if not saved or not saved.segments:
                    continue
                if _has_corrupted_spaceless_korean(saved.segments, saved.detected_language):
                    had_corrupted_ko = True
                    continue
                source_segments = list(saved.segments)
                if saved.detected_language and saved.detected_language != "auto":
                    detected_lang = saved.detected_language
                if source_dur <= 0 and saved.duration_sec > 0:
                    source_dur = float(saved.duration_sec)
                break

        if not source_segments and not options.source_url and options.video_path.is_file():
            loaded_backup = load_substream_backup(
                options.video_path,
                media_title=options.media_title,
            )
            if loaded_backup is not None and loaded_backup[0].segments:
                saved_b = loaded_backup[0]
                if _has_corrupted_spaceless_korean(saved_b.segments, saved_b.detected_language):
                    had_corrupted_ko = True
                else:
                    source_segments = list(saved_b.segments)
                    if saved_b.detected_language and saved_b.detected_language != "auto":
                        detected_lang = saved_b.detected_language
                    if source_dur <= 0 and saved_b.duration_sec > 0:
                        source_dur = float(saved_b.duration_sec)

        if not source_segments:
            if had_corrupted_ko:
                return None
            raise ValueError("번역만 재실행할 기존 원문 자막이 없습니다. 음성인식부터 다시 시작해 주세요.")

        if source_dur > 0 and options.media_duration_sec <= 0:
            options.media_duration_sec = source_dur

        asr_segs = [
            AsrSegment(
                index=idx,
                start_sec=float(seg.start_sec),
                end_sec=float(seg.end_sec),
                text=str(seg.source_text or "").strip(),
                language=detected_lang,
                speaker=getattr(seg, "speaker", "") or "",
                speaker_gender=getattr(seg, "speaker_gender", "") or "",
                voice_id=getattr(seg, "voice_id", "") or "",
                speech_onset_sec=getattr(seg, "speech_onset_sec", None),
            )
            for idx, seg in enumerate(source_segments, start=1)
            if str(seg.source_text or "").strip()
        ]
        if not asr_segs:
            raise ValueError("기존 세션에 유효한 원문 텍스트가 없어 번역만 재실행할 수 없습니다.")
        return ExtractedSubtitles(
            segments=asr_segs,
            language=detected_lang,
            source_label="기존 원문(번역만 재실행)",
            is_auto=False,
            already_translated=False,
        )

    def create_session(self, options: LivePlayerOptions, *, auto_start: bool = True) -> LivePlayerSession:
        """새 실시간 플레이어 세션을 생성합니다. 단일 GPU 보호를 위해 기존 활성 세션을 종료합니다."""
        rerun_mode = str(getattr(options, "rerun_mode", "none") or "none").strip().lower()
        preloaded_retranslate: Optional[ExtractedSubtitles] = None
        if rerun_mode == "retranslate_only":
            preloaded_retranslate = self._build_retranslate_subtitles(options)
            if preloaded_retranslate is None:
                logger.info(
                    "한국어 띄어쓰기가 누락된 구버전 원문만 존재하여 '음성인식부터 다시(full_asr)'로 자동 전환합니다."
                )
                options.rerun_mode = "full_asr"
                options.ignore_saved_state = True
                options.ignore_sidecar_subtitles = True

        session_id = uuid.uuid4().hex[:12]
        session = LivePlayerSession(
            session_id=session_id,
            options=options,
            settings=self._settings,
            audio_extractor=self._audio,
            asr_registry=self._asr_registry,
            translator_registry=self._translator_registry,
            cache_repo=self._cache,
            state_repo=self._state_repo,
            preloaded_retranslate_subtitles=preloaded_retranslate,
        )
        with self._lock:
            for existing in self._sessions.values():
                if not existing.stop_flag:
                    existing.stop()
            self._sessions[session_id] = session
            self._prune_sessions_locked(protected_id=session_id)
        if auto_start:
            session.start()
        return session

    def get_session(self, session_id: str) -> Optional[LivePlayerSession]:
        with self._lock:
            return self._sessions.get(session_id)

    def stop_session(self, session_id: str) -> bool:
        session = self.get_session(session_id)
        if session is None:
            return False
        session.stop()
        with self._lock:
            self._prune_sessions_locked(protected_id=session_id)
        return True

    def _prune_sessions_locked(self, protected_id: Optional[str] = None) -> None:
        """Keep recent exports available; release only finished, disconnected workers."""
        limit = self._settings.retained_player_sessions
        newest_id = next(reversed(self._sessions), None)
        for sid, session in list(self._sessions.items()):
            if len(self._sessions) <= limit:
                break
            if sid in (protected_id, newest_id):
                continue
            with session._cond:
                terminal = session.stop_flag or session.status in (
                    LiveSessionStatus.COMPLETED, LiveSessionStatus.FAILED, LiveSessionStatus.CANCELLED,
                )
                worker_finished = session._worker is None or not session._worker.is_alive()
                releasable = terminal and worker_finished and not session._subscribers
            if releasable:
                del self._sessions[sid]

    def has_active_work(self) -> bool:
        """현재 GPU 추론·스트리밍 작업을 수행 중인 플레이어 세션 여부를 반환합니다."""
        with self._lock:
            sessions = list(self._sessions.values())
        return any(
            not s.stop_flag
            and s.status
            in (
                LiveSessionStatus.LOADING,
                LiveSessionStatus.STREAMING,
                LiveSessionStatus.SEEKING,
            )
            for s in sessions
        )

    def unload_models(self) -> None:
        """플레이어 레지스트리에 캐싱된 ASR/번역 GPU 모델을 해제합니다."""
        self._asr_registry.unload_all()
        self._translator_registry.unload_all()

    def has_loaded_asr(self) -> bool:
        """현재 CUDA 메모리에 ASR 모델이 적재되어 있는지 반환합니다."""
        get_instances = getattr(self._asr_registry, "get_loaded_instances", None)
        instances = get_instances() if callable(get_instances) else []
        for eng in instances:
            if getattr(eng, "_model", None) is not None:
                return True
        return False

    def reconfigure_translators_for_vram(self) -> bool:
        """실행 중인 로컬 번역 서버를 Qwen3 GPU 더빙 공존용 RAM 하이브리드 프로파일로 전환합니다."""
        reconfigured = False
        get_loaded = getattr(self._translator_registry, "get_loaded_instances", None)
        instances = get_loaded() if callable(get_loaded) else []
        for tr in instances:
            fn = getattr(tr, "reconfigure_for_vram_headroom", None)
            if callable(fn) and fn():
                reconfigured = True
        return reconfigured

    def close_all_subscribers(self) -> None:
        """서버 종료 시 대기 중인 모든 실시간 플레이어 SSE 구독자를 즉시 깨웁니다."""
        with self._lock:
            sessions = list(self._sessions.values())
        for session in sessions:
            with session._cond:
                session._close_subscribers_locked()

    def stop_all(self, timeout: float = 3.0, *, persist: bool = True) -> bool:
        """Persist progress (unless disabled) and wait briefly before exit or reset."""
        with self._lock:
            sessions = list(self._sessions.values())
        for session in sessions:
            if not persist:
                session.disable_persistence()
            session.stop(persist=persist)
        deadline = time.monotonic() + timeout
        for session in sessions:
            if session._worker is not None:
                session._worker.join(timeout=max(0.0, deadline - time.monotonic()))
        return all(s._worker is None or not s._worker.is_alive() for s in sessions)

    def get_active_session_ids(self) -> set[str]:
        """현재 종료되지 않았거나 워커가 동작 중인 세션 ID 집합을 반환합니다."""
        with self._lock:
            sessions = list(self._sessions.items())
        active: set[str] = set()
        for sid, s in sessions:
            alive = s._worker is not None and s._worker.is_alive()
            if not s.stop_flag or alive:
                active.add(sid)
        return active

    def get_active_source_urls(self) -> set[str]:
        """현재 활성 세션이 참조 중인 원본 URL/미디어 키 집합을 반환합니다."""
        with self._lock:
            sessions = list(self._sessions.values())
        urls: set[str] = set()
        for s in sessions:
            alive = s._worker is not None and s._worker.is_alive()
            if not s.stop_flag or alive:
                src = getattr(s.options, "source_url", None) or ""
                if src:
                    urls.add(str(src))
        return urls

    def get_storage_stats(self) -> dict[str, Any]:
        """저장된 작업 상태 및 번역 캐시 통계 요약을 반환합니다."""
        state_stats_fn = getattr(self._state_repo, "get_stats", None)
        cache_stats_fn = getattr(self._cache, "get_stats", None)
        state_stats = (
            dict(state_stats_fn())
            if callable(state_stats_fn)
            else {"count": len(self.list_recent_sessions(limit=50)), "completed_count": 0, "segment_count": 0, "compressed_bytes": 0, "db_bytes": 0}
        )
        cache_stats = (
            dict(cache_stats_fn())
            if callable(cache_stats_fn)
            else {"count": 0, "db_bytes": 0}
        )
        return {
            "session_state": state_stats,
            "translation_cache": cache_stats,
        }

    def clear_saved_states(self, *, stop_active: bool = True) -> dict[str, Any]:
        """저장된 모든 작업 상태를 비우고 필요 시 활성 세션을 재저장 없이 중단합니다."""
        had_active = False
        if stop_active:
            with self._lock:
                had_active = any(not s.stop_flag for s in self._sessions.values())
            self.stop_all(timeout=2.5, persist=False)
            with self._lock:
                self._sessions.clear()
        clear_fn = getattr(self._state_repo, "clear_all", None)
        cleared_count = int(clear_fn()) if callable(clear_fn) else 0
        return {
            "cleared_count": cleared_count,
            "stopped_active_sessions": had_active,
        }

    def clear_translation_cache(self) -> int:
        """누적된 번역 캐시를 전체 삭제하고 삭제 건수를 반환합니다."""
        clear_fn = getattr(self._cache, "clear_all", None)
        return int(clear_fn()) if callable(clear_fn) else 0

    def _collect_live_session_overlays(self) -> dict[str, dict[str, Any]]:
        """현재 메모리에 올라온 활성/최근 세션의 실시간 처리율 스냅샷을 영상 경로 기준으로 반환합니다."""
        with self._lock:
            sessions = list(self._sessions.values())
        overlays: dict[str, dict[str, Any]] = {}
        for sess in sessions:
            try:
                vp = sess.options.source_url or str(sess.options.video_path.resolve())
            except Exception:
                vp = sess.options.source_url or str(sess.options.video_path)
            norm_key = str(vp or "").strip().lower()
            if not norm_key:
                continue
            with sess._cond:
                dur = max(0.0, float(sess.duration_sec or 0.0))
                pb = max(0.0, float(sess.playback_sec or 0.0))
                is_comp = sess.status == LiveSessionStatus.COMPLETED or (
                    dur > 0.0 and sess._intervals.covered_span_in_range(0.0, dur) >= dur - 0.5
                )
                cov_sec = round(
                    dur if is_comp else (sess._intervals.covered_span_in_range(0.0, dur) if dur > 0.0 else 0.0),
                    2,
                )
                cov_pct = 100.0 if is_comp else (round(min(100.0, (cov_sec / dur) * 100.0), 1) if dur > 0.0 else 0.0)
                is_active_proc = (
                    not sess.stop_flag
                    and sess.status in (LiveSessionStatus.LOADING, LiveSessionStatus.STREAMING, LiveSessionStatus.SEEKING)
                )
                seg_cnt = len(sess._segments)
                det_lang = str(sess.detected_language or "")
                media_title = str(sess.options.media_title or "").strip()
                saved_bytes = int(sess.saved_compressed_bytes or 0)
                cur_status = sess.status.value
            if is_comp or cov_sec > 0.0 or seg_cnt > 0 or is_active_proc:
                overlays[norm_key] = {
                    "state_key": sess._state_key,
                    "video_path": vp,
                    "title": media_title,
                    "is_youtube": norm_key.startswith(("http://", "https://")),
                    "duration_sec": round(dur, 2),
                    "playback_sec": round(pb, 2),
                    "watch_pct": round(min(100.0, (pb / dur) * 100.0), 1) if dur > 0.0 else 0.0,
                    "covered_sec": cov_sec,
                    "covered_pct": cov_pct,
                    "progress_pct": cov_pct,
                    "segment_count": seg_cnt,
                    "is_completed": bool(is_comp),
                    "is_active_processing": bool(is_active_proc),
                    "active_status": cur_status,
                    "detected_language": det_lang,
                    "total_compressed_bytes": saved_bytes,
                }
        return overlays

    def list_recent_sessions(self, limit: int = 12) -> list[dict[str, Any]]:
        """저장된 최근 시청/자막화 영상 목록을 반환합니다."""
        list_fn = getattr(self._state_repo, "list_recent", None)
        items = list(list_fn(limit=limit)) if callable(list_fn) else []
        overlays = self._collect_live_session_overlays()
        if overlays:
            for item in items:
                norm_key = str(item.get("video_path") or "").strip().lower()
                ov = overlays.get(norm_key)
                if ov:
                    item.update(
                        {
                            "duration_sec": ov["duration_sec"] or item.get("duration_sec", 0.0),
                            "playback_sec": ov["playback_sec"],
                            "covered_sec": ov["covered_sec"],
                            "covered_pct": ov["covered_pct"],
                            "segment_count": max(int(item.get("segment_count") or 0), ov["segment_count"]),
                            "is_completed": ov["is_completed"],
                            "is_active_processing": ov["is_active_processing"],
                        }
                    )
        return items

    def list_saved_videos(self, limit: int = 200) -> list[dict[str, Any]]:
        """저장된 전체 영상 및 작업 상태 그룹 목록을 반환합니다(실시간 활성 세션 상태 포함)."""
        list_fn = getattr(self._state_repo, "list_saved_videos", None)
        items = list(list_fn(limit=limit)) if callable(list_fn) else self.list_recent_sessions(limit=limit)
        overlays = self._collect_live_session_overlays()
        if not overlays:
            return items
        seen: set[str] = set()
        for item in items:
            norm_key = str(item.get("video_path") or "").strip().lower()
            seen.add(norm_key)
            ov = overlays.get(norm_key)
            if ov:
                item["duration_sec"] = ov["duration_sec"] or item.get("duration_sec", 0.0)
                item["playback_sec"] = ov["playback_sec"]
                item["watch_pct"] = ov["watch_pct"]
                item["covered_sec"] = ov["covered_sec"]
                item["covered_pct"] = ov["covered_pct"]
                item["progress_pct"] = ov["covered_pct"]
                item["segment_count"] = max(int(item.get("segment_count") or 0), ov["segment_count"])
                item["is_completed"] = ov["is_completed"]
                item["is_active_processing"] = ov["is_active_processing"]
                item["active_status"] = ov["active_status"]
                if ov["title"] and not item.get("title"):
                    item["title"] = ov["title"]
        return items

    def delete_recent_session(
        self,
        *,
        video_path: Optional[str] = None,
        clear_all: bool = False,
    ) -> int:
        """최근 시청 기록을 단일 항목 또는 전체 삭제합니다."""
        if clear_all:
            clear_fn = getattr(self._state_repo, "clear_all", None)
            return int(clear_fn()) if callable(clear_fn) else 0
        if video_path:
            del_fn = getattr(self._state_repo, "delete_by_video_path", None)
            return int(del_fn(video_path)) if callable(del_fn) else 0
        return 0

    def export_session_subtitles(
        self,
        session_id: str,
        *,
        formats: list[str],
        bilingual: bool = False,
        save_next_to_video: bool = True,
        edited_segments: Optional[list[SubtitleSegment]] = None,
        offset_sec: float = 0.0,
    ) -> dict[str, Path]:
        session = self.get_session(session_id)
        if session is None:
            raise KeyError(f"플레이어 세션을 찾을 수 없습니다: {session_id}")

        if edited_segments is not None:
            session.update_edited_segments(edited_segments)
        segments = shift_segments_by_offset(session.get_segments_sorted(), offset_sec)

        video_path = session.options.video_path.resolve()
        is_remote_source = bool(session.options.source_url)
        stem = (
            sanitize_media_title(session.options.media_title, fallback=video_path.stem)
            if session.options.media_title
            else video_path.stem
        )
        out_dir = (
            video_path.parent
            if (save_next_to_video and not is_remote_source)
            else (self._settings.resolve_path(self._settings.output_dir) / stem)
        )
        out_dir.mkdir(parents=True, exist_ok=True)

        saved: dict[str, Path] = {}
        for fmt in formats:
            clean_fmt = fmt.lower().strip()
            writer = get_subtitle_writer(clean_fmt)
            target = out_dir / f"{stem}.{clean_fmt}"
            writer.write(segments, target, bilingual=bilingual, title=stem)
            saved[clean_fmt] = target
        backup_out = (
            out_dir / f"{video_path.stem}.substream.json"
            if (save_next_to_video and not is_remote_source)
            else (out_dir / f"{stem}.substream.json")
        )
        session._export_portable_backup(force=True, target_path=backup_out)
        return saved

    def mux_session_video(
        self,
        session_id: str,
        *,
        container: str = "auto",
        bilingual: bool = False,
        save_next_to_video: bool = True,
        edited_segments: Optional[list[SubtitleSegment]] = None,
        video_source_path: Optional[Path] = None,
        offset_sec: float = 0.0,
    ) -> Path:
        """현재 플레이어 세션의 자막을 원본(또는 유튜브 로컬 캐시) 영상과 무손실 병합합니다."""
        session = self.get_session(session_id)
        if session is None:
            raise KeyError(f"플레이어 세션을 찾을 수 없습니다: {session_id}")

        if edited_segments is not None:
            session.update_edited_segments(edited_segments)
        segments = shift_segments_by_offset(session.get_segments_sorted(), offset_sec)
        if not segments:
            raise ValueError("병합할 자막이 아직 생성되지 않았습니다.")

        raw_video_path = session.options.video_path.resolve()
        src_video = Path(video_source_path).resolve() if video_source_path is not None else raw_video_path
        is_remote_source = bool(session.options.source_url)
        stem = (
            sanitize_media_title(session.options.media_title, fallback=src_video.stem)
            if session.options.media_title
            else raw_video_path.stem
        )
        out_dir = (
            src_video.parent
            if (save_next_to_video and not is_remote_source)
            else (self._settings.resolve_path(self._settings.output_dir) / stem)
        )
        mux_res = mux_segments_into_video(
            src_video,
            segments,
            out_dir,
            stem=stem,
            ffmpeg_bin=self._settings.ffmpeg_bin,
            container=container,
            subtitle_lang=session.options.target_lang,
            bilingual=bilingual,
            subtitle_title=f"SubStream AI ({session.options.target_lang})",
        )
        return mux_res.output_path
