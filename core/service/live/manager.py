"""실시간 플레이어 세션 생명주기, 최근 시청 목록, 자막 내보내기 및 영상 병합 매니저."""

from __future__ import annotations

import hashlib
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional, Union

from config import AppSettings
from core.domain.interfaces import (
    AudioExtractorInterface,
    SessionStateRepositoryInterface,
    TranslationCacheRepositoryInterface,
)
from core.domain.models import (
    AsrSegment,
    LivePlayerOptions,
    LiveSessionStatus,
    SubtitleSegment,
)
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.ffmpeg_audio import FfmpegAudioExtractor
from core.infra.media.youtube_resolver import sanitize_media_title
from core.infra.repository.domain_memory_repo import SqliteDomainMemoryRepository
from core.infra.repository.session_state_repo import SqliteSessionStateRepository, recent_media_key
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.subtitle.extractor import ExtractedSubtitles
from core.infra.subtitle.muxer import mux_segments_into_video
from core.infra.subtitle.portable_backup import delete_substream_backup, load_substream_backup
from core.infra.subtitle.writers import get_subtitle_writer
from core.infra.translation.registry import TranslatorRegistry
from core.logger import get_logger
from core.service.domain_memory_service import DomainMemoryService
from core.service.live.overlap_merger import (
    _has_corrupted_spaceless_korean,
    shift_segments_by_offset,
)


if TYPE_CHECKING:
    from core.service.live_player_service import LivePlayerSession


logger = get_logger("substream.service.live_player")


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
        domain_memory_service: Optional[DomainMemoryService] = None,
        session_cls: Optional[Callable[..., "LivePlayerSession"]] = None,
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
        self._domain_memory = domain_memory_service or DomainMemoryService(
            SqliteDomainMemoryRepository(
                settings.resolve_path(getattr(settings, "domain_memory_db_path", Path("data/domain_memory.db")))
            )
        )
        self._session_cls = session_cls
        self._lock = threading.Lock()
        self._export_lock = threading.Lock()
        self._sessions: dict[str, "LivePlayerSession"] = {}
        self._previous_source_snapshots: dict[str, dict[str, Any]] = {}
        self._dub_duration_predictor: Optional[Callable[[str], Optional[float]]] = None
        self._last_activity_at: float = time.monotonic()

    def set_dub_duration_predictor(
        self,
        predictor: Optional[Callable[[str], Optional[float]]],
    ) -> None:
        """번역 청크 완료 시 더빙 전용 대사(`dub_text`) 길이 예측기를 연결합니다."""
        self._dub_duration_predictor = predictor

    @property
    def audio_extractor(self) -> AudioExtractorInterface:
        return self._audio

    def _resolve_session_cls(self) -> Callable[..., "LivePlayerSession"]:
        if self._session_cls is not None:
            return self._session_cls
        from core.service.live_player_service import LivePlayerSession

        return LivePlayerSession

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

    @staticmethod
    def _media_identity_key(source_url: Optional[str], video_path: Path) -> str:
        if source_url:
            return f"url:{str(source_url).strip()}"
        try:
            return f"file:{str(video_path.resolve()).lower()}"
        except OSError:
            return f"file:{str(video_path).lower()}"

    def get_previous_source_info(self, *, source_url: Optional[str] = None, video_path: Union[Path, str] = "") -> Optional[dict[str, Any]]:
        key = self._media_identity_key(source_url, Path(video_path))
        with self._lock:
            entry = self._previous_source_snapshots.get(key)
        if not entry:
            return None
        snap = entry["state"]
        return {
            "available": True,
            "source_kind": snap.subtitle_source_kind or "saved",
            "source_label": snap.subtitle_source_label or "직전 자막",
            "segment_count": len(snap.segments or []),
        }

    def create_session(self, options: LivePlayerOptions, *, auto_start: bool = True) -> "LivePlayerSession":
        """새 실시간 플레이어 세션을 생성합니다. 단일 GPU 보호를 위해 기존 활성 세션을 종료합니다."""
        media_id_key = self._media_identity_key(options.source_url, options.video_path)
        restore_prev = bool(getattr(options, "restore_previous_source", False))
        rerun_mode = str(getattr(options, "rerun_mode", "none") or "none").strip().lower()
        preloaded_retranslate: Optional[ExtractedSubtitles] = None
        preloaded_source_kind = ""
        preloaded_source_label = ""
        preloaded_restore_state = None

        if restore_prev:
            with self._lock:
                entry = self._previous_source_snapshots.get(media_id_key)
                if entry is not None:
                    preloaded_restore_state = entry["state"]
            if preloaded_restore_state is None:
                raise ValueError("복원할 직전 자막 소스 기록이 없습니다.")
        elif rerun_mode == "retranslate_only":
            src_sid = str(getattr(options, "source_session_id", "") or "").strip()
            if src_sid:
                prev_s = self.get_session(src_sid)
                if prev_s is not None:
                    preloaded_source_kind = str(getattr(prev_s, "subtitle_source_kind", "") or "").strip()
                    preloaded_source_label = str(getattr(prev_s, "subtitle_source_label", "") or "").strip()
            if not preloaded_source_label and self._state_repo is not None:
                lookup_key = options.source_url or str(options.video_path.resolve())
                saved_latest = getattr(self._state_repo, "load_latest_by_video", lambda _k: None)(lookup_key)
                if saved_latest is not None:
                    preloaded_source_kind = str(getattr(saved_latest, "subtitle_source_kind", "") or "").strip()
                    preloaded_source_label = str(getattr(saved_latest, "subtitle_source_label", "") or "").strip()
            preloaded_retranslate = self._build_retranslate_subtitles(options)
            if preloaded_retranslate is None:
                logger.info(
                    "한국어 띄어쓰기가 누락된 구버전 원문만 존재하여 '음성인식부터 다시(full_asr)'로 자동 전환합니다."
                )
                options.rerun_mode = "full_asr"
                options.ignore_saved_state = True
                options.ignore_sidecar_subtitles = True
                preloaded_source_kind = ""
                preloaded_source_label = ""

        # 소스 교체를 시작하기 전에 같은 영상의 기존 세션 자막을 1단계 백업해 두어 즉시 원복 가능하게 유지
        if not restore_prev and rerun_mode != "retranslate_only" and (
            options.ignore_saved_state
            or options.custom_subtitle_path is not None
            or options.prefer_hardsub_ocr
            or options.ignore_sidecar_subtitles
            or options.embedded_stream_index is not None
        ):
            src_sid = str(getattr(options, "source_session_id", "") or "").strip()
            candidate_sess = self.get_session(src_sid) if src_sid else None
            if candidate_sess is None:
                with self._lock:
                    for sess in reversed(list(self._sessions.values())):
                        if self._media_identity_key(sess.options.source_url, sess.options.video_path) == media_id_key:
                            candidate_sess = sess
                            break
            if candidate_sess is not None:
                with candidate_sess._cond:
                    has_segs = len(candidate_sess._segments) > 0
                    snap_state = (
                        candidate_sess._build_saved_state_locked()
                        if has_segs and hasattr(candidate_sess, "_build_saved_state_locked")
                        else None
                    )
                if snap_state is not None and snap_state.segments:
                    with self._lock:
                        self._previous_source_snapshots[media_id_key] = {
                            "state": snap_state,
                            "saved_at": time.monotonic(),
                        }
                        if len(self._previous_source_snapshots) > 8:
                            oldest_key = min(
                                self._previous_source_snapshots,
                                key=lambda k: self._previous_source_snapshots[k]["saved_at"],
                            )
                            self._previous_source_snapshots.pop(oldest_key, None)

        if self._state_repo is not None:
            unhide_fn = getattr(self._state_repo, "unhide_recent", None)
            if callable(unhide_fn):
                lookup_path = options.source_url or str(options.video_path.resolve())
                unhide_fn(lookup_path)

        session_id = uuid.uuid4().hex[:12]
        session_cls = self._resolve_session_cls()
        session = session_cls(
            session_id=session_id,
            options=options,
            settings=self._settings,
            audio_extractor=self._audio,
            asr_registry=self._asr_registry,
            translator_registry=self._translator_registry,
            cache_repo=self._cache,
            state_repo=self._state_repo,
            preloaded_retranslate_subtitles=preloaded_retranslate,
            preloaded_source_kind=preloaded_source_kind,
            preloaded_source_label=preloaded_source_label,
            preloaded_restore_state=preloaded_restore_state,
        )
        if self._dub_duration_predictor is not None:
            session._dub_duration_predictor = self._dub_duration_predictor
        if self._domain_memory is not None:
            session._domain_memory = self._domain_memory
            prewarm_fn = getattr(session, "prewarm_from_domain_memory", None)
            if callable(prewarm_fn):
                prewarm_fn()
        with self._lock:
            for existing in self._sessions.values():
                if not existing.stop_flag:
                    existing.stop()
            self._sessions[session_id] = session
            self._prune_sessions_locked(protected_id=session_id)
        if auto_start:
            session.start()
        return session

    def get_session(self, session_id: str) -> Optional["LivePlayerSession"]:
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
        active = any(
            not s.stop_flag
            and s.status
            in (
                LiveSessionStatus.LOADING,
                LiveSessionStatus.STREAMING,
                LiveSessionStatus.SEEKING,
            )
            for s in sessions
        )
        if active:
            self.touch_activity()
        return active

    def touch_activity(self) -> None:
        """플레이어 GPU 파이프라인 마지막 활동 시각을 갱신합니다."""
        with self._lock:
            self._last_activity_at = time.monotonic()

    def last_activity_monotonic(self) -> float:
        """플레이어 파이프라인이 마지막으로 활동한 단조 시각(monotonic)을 반환합니다."""
        with self._lock:
            return float(self._last_activity_at)

    def should_keep_gpu_warm(self) -> bool:
        """활성 작업 중이거나 일시정지 없이 선행 버퍼를 소비 중인 세션이 있으면 True를 반환합니다."""
        if self.has_active_work():
            return True
        with self._lock:
            sessions = list(self._sessions.values())
        for s in sessions:
            if s.stop_flag:
                continue
            if s.status == LiveSessionStatus.PAUSED_LOOKAHEAD and not bool(getattr(s, "is_paused", False)):
                self.touch_activity()
                return True
        return False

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

    def get_recent_thumbnail(
        self,
        video_path: str,
        build: Optional[Callable[[], Optional[bytes]]] = None,
        uploader: str = "",
        *,
        preview: bool = False,
    ) -> Optional[bytes]:
        get_thumbnail = getattr(self._state_repo, "get_recent_thumbnail", None)
        return get_thumbnail(video_path, build, uploader, preview=preview) if callable(get_thumbnail) else None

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

    def hide_recent_session(
        self,
        *,
        video_path: Optional[str] = None,
        clear_all: bool = False,
    ) -> int:
        """저장된 자막·교정본과 활성 세션 자동 저장은 유지한 채 최근 재생 목록 노출만 숨깁니다."""
        if clear_all:
            hide_all_fn = getattr(self._state_repo, "hide_all_recent", None)
            return int(hide_all_fn()) if callable(hide_all_fn) else 0
        if video_path:
            hide_fn = getattr(self._state_repo, "hide_recent_by_video_path", None)
            return int(hide_fn(video_path)) if callable(hide_fn) else 0
        return 0

    def delete_saved_session(
        self,
        *,
        video_path: Optional[str] = None,
        clear_all: bool = False,
        failed_paths: Optional[list[str]] = None,
    ) -> int:
        """저장된 작업 상태(자막·교정본·포터블 백업)를 영구 삭제하고 활성 세션 자동 저장을 비활성화합니다."""
        backup_targets: list[tuple[Path, Optional[str]]] = []
        if clear_all or video_path:
            key = recent_media_key(video_path) if video_path else ""
            with self._lock:
                sessions = list(self._sessions.values())
            for session in sessions:
                session_path = session.options.source_url or str(session.options.video_path)
                if clear_all or recent_media_key(session_path) == key:
                    session.disable_persistence(reason="deleted")
                    if not session.options.source_url:
                        backup_targets.append((session.options.video_path, session.options.media_title))
        if clear_all:
            list_fn = getattr(self._state_repo, "list_saved_videos", None)
            if callable(list_fn):
                for item in list_fn(limit=500):
                    raw_vp = str(item.get("video_path") or "").strip()
                    if raw_vp and not raw_vp.startswith(("http://", "https://")):
                        backup_targets.append((Path(raw_vp), item.get("media_title")))
            removed_backups = 0
            for vp, title in backup_targets:
                removed_backups += delete_substream_backup(
                    vp,
                    media_title=title,
                    failed_paths=failed_paths,
                )
            clear_fn = getattr(self._state_repo, "clear_all", None)
            db_removed = int(clear_fn()) if callable(clear_fn) else 0
            return db_removed or removed_backups
        if video_path:
            raw_vp = str(video_path).strip()
            removed_backups = 0
            if raw_vp and not raw_vp.startswith(("http://", "https://")):
                backup_targets.append((Path(raw_vp), None))
            for vp, title in backup_targets:
                removed_backups += delete_substream_backup(
                    vp,
                    media_title=title,
                    failed_paths=failed_paths,
                )
            del_fn = getattr(self._state_repo, "delete_by_video_path", None)
            db_removed = int(del_fn(video_path)) if callable(del_fn) else 0
            return db_removed or removed_backups
        return 0

    def delete_recent_session(
        self,
        *,
        video_path: Optional[str] = None,
        clear_all: bool = False,
        delete_saved: bool = False,
    ) -> int:
        """최근 시청 기록을 목록에서 숨기거나(기본값), 명시 요청 시 저장된 작업 상태를 삭제합니다."""
        if delete_saved:
            return self.delete_saved_session(video_path=video_path, clear_all=clear_all)
        return self.hide_recent_session(video_path=video_path, clear_all=clear_all)

    def export_session_subtitles(
        self,
        session_id: str,
        *,
        formats: list[str],
        bilingual: bool = False,
        save_next_to_video: bool = True,
        edited_segments: Optional[list[SubtitleSegment]] = None,
        offset_sec: float = 0.0,
        snapshot_dir: Optional[Path] = None,
        snapshot_out: Optional[dict[str, Path]] = None,
    ) -> dict[str, Path]:
        session = self.get_session(session_id)
        if session is None:
            raise KeyError(f"플레이어 세션을 찾을 수 없습니다: {session_id}")

        # 내보내기는 세션/DB 상태를 덮어쓰지 않고(읽기 전용) 출력 파일만 생성
        source_segs = (
            sorted(edited_segments, key=lambda s: (s.start_sec, s.end_sec))
            if edited_segments is not None
            else session.get_segments_sorted()
        )
        segments = shift_segments_by_offset(source_segs, offset_sec)

        video_path = session.options.video_path.resolve()
        is_remote_source = bool(session.options.source_url)
        stem = (
            sanitize_media_title(session.options.media_title, fallback=video_path.stem)
            if session.options.media_title
            else video_path.stem
        )
        if save_next_to_video and not is_remote_source:
            out_dir = video_path.parent
        else:
            import hashlib as _hashlib
            import json as _json

            base_out_dir = self._settings.resolve_path(self._settings.output_dir)
            source_identity = session.options.source_url or str(video_path)
            source_hash_16 = _hashlib.sha256(source_identity.strip().lower().encode("utf-8")).hexdigest()[:16]
            candidate_dir = base_out_dir / stem
            conflicts = False
            if candidate_dir.is_dir():
                backup_candidate = candidate_dir / f"{stem}.substream.json"
                if backup_candidate.is_file():
                    try:
                        meta = _json.loads(backup_candidate.read_text(encoding="utf-8"))
                        prev_hash = str((meta.get("media") or {}).get("source_hash") or "").strip()
                        if not prev_hash or prev_hash != source_hash_16:
                            conflicts = True
                    except Exception:
                        conflicts = True
                else:
                    for fmt in formats:
                        if (candidate_dir / f"{stem}.{fmt.lower().strip()}").exists():
                            conflicts = True
                            break
            out_dir = (base_out_dir / f"{stem}_{source_hash_16[:8]}") if conflicts else candidate_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        if snapshot_dir is not None:
            snapshot_dir.mkdir(parents=True, exist_ok=True)

        # 동시 export 요청 시 공통 경로 덮어쓰기 레이스를 막기 위해 요청별 불변 스냅샷을 먼저 생성
        staged_by_fmt: dict[str, tuple[Any, Path]] = {}
        for fmt in formats:
            clean_fmt = fmt.lower().strip()
            writer = get_subtitle_writer(clean_fmt)
            if snapshot_dir is not None:
                snap_target = snapshot_dir / f"{stem}.{clean_fmt}"
                writer.write(segments, snap_target, bilingual=bilingual, title=stem)
                staged_by_fmt[clean_fmt] = (writer, snap_target)
            else:
                staged_by_fmt[clean_fmt] = (writer, None)

        export_lock = getattr(self, "_export_lock", None)
        saved: dict[str, Path] = {}
        lock_ctx = export_lock if export_lock is not None else self._lock
        with lock_ctx:
            for clean_fmt, (writer, snap_target) in staged_by_fmt.items():
                target = out_dir / f"{stem}.{clean_fmt}"
                if (
                    save_next_to_video
                    and not is_remote_source
                    and target.exists()
                    and target.resolve() not in session._auto_saved_sidecar_paths
                ):
                    # 기존 외부 원본 자막 파일이 있으면 덮어쓰지 않고 SnapPlayer 전용 파일명으로 분리 저장
                    candidate = out_dir / f"{stem}.snapplayer.{clean_fmt}"
                    suffix_idx = 2
                    while candidate.exists() and candidate.resolve() not in session._auto_saved_sidecar_paths:
                        candidate = out_dir / f"{stem}.snapplayer-{suffix_idx}.{clean_fmt}"
                        suffix_idx += 1
                    target = candidate
                if snap_target is not None and snap_target.is_file():
                    if snap_target.name != target.name:
                        renamed_snap = snap_target.with_name(target.name)
                        shutil.copy2(snap_target, renamed_snap)
                        snap_target = renamed_snap
                    shutil.copy2(snap_target, target)
                    if snapshot_out is not None:
                        snapshot_out[clean_fmt] = snap_target
                else:
                    writer.write(segments, target, bilingual=bilingual, title=stem)
                session._auto_saved_sidecar_paths.add(target.resolve())
                saved[clean_fmt] = target
            backup_out = (
                out_dir / f"{video_path.stem}.substream.json"
                if (save_next_to_video and not is_remote_source)
                else (out_dir / f"{stem}.substream.json")
            )
            session._export_portable_backup(force=True, target_path=backup_out)
            export_cache = getattr(session, "_last_exported_files", None)
            if not isinstance(export_cache, dict):
                export_cache = {}
                session._last_exported_files = export_cache
            offset_key = round(float(offset_sec), 3)
            for fmt_key, saved_path in saved.items():
                export_cache[(fmt_key, bool(bilingual), offset_key)] = saved_path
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

        source_segs = (
            sorted(edited_segments, key=lambda s: (s.start_sec, s.end_sec))
            if edited_segments is not None
            else session.get_segments_sorted()
        )
        segments = shift_segments_by_offset(source_segs, offset_sec)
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
        if is_remote_source:
            source_key = recent_media_key(session.options.source_url)
            source_suffix = hashlib.sha256(source_key.encode("utf-8")).hexdigest()[:16]
            out_dir = out_dir.with_name(f"{stem}_{source_suffix}")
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
            preserve_existing=True,
        )
        return mux_res.output_path
