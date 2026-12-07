"""실시간 세션 작업 상태 DB 영속화, `.substream.json` 포터블 백업 및 사이드카 자막 동기화 모듈."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Optional

from core.domain.models import LiveSessionStatus, SavedSessionState, SubtitleSegment
from core.infra.media.youtube_formats import extract_youtube_video_id
from core.infra.media.youtube_resolver import sanitize_media_title
from core.infra.repository.session_state_repo import is_glued_latin_subtitle
from core.infra.subtitle.extractor import extract_sidecar_subtitle_segments
from core.infra.subtitle.portable_backup import (
    build_portable_quality_signature,
    find_backup_json_path,
    load_substream_backup,
    save_substream_backup,
    target_backup_json_path,
)
from core.infra.subtitle.source_profile import build_subtitle_input_profile
from core.infra.subtitle.writers import get_subtitle_writer
from core.infra.translation.prompt_utils import sanitize_translated_subtitle_text
from core.infra.translation.register_consistency import convert_korean_register, format_bilingual_context_entry
from core.logger import get_logger
from core.service.live.overlap_merger import _has_corrupted_spaceless_korean


if TYPE_CHECKING:
    from core.service.live_player_service import LivePlayerSession


logger = get_logger("substream.service.live_player")


class LiveStatePersistence:
    """실시간 세션의 SQLite 스냅샷 복원/저장 및 포터블 백업·사이드카 동기화를 담당합니다."""

    def __init__(self, session: "LivePlayerSession") -> None:
        self._s = session
        self._base_state_key: str = str(getattr(session, "_state_key", "") or "")
        self._protected_edit_base_checked: bool = False
        self._protected_edit_base_active: bool = False
        self._pinned_revision_key: Optional[str] = None
        self._restored_target_lang: Optional[str] = None

    def _same_media_target(self, saved_video_path: str) -> bool:
        s = self._s
        cand = str(saved_video_path or "").strip()
        if not cand:
            return False
        cur_target = str(s.options.source_url or s.options.video_path).strip()
        yt_saved = extract_youtube_video_id(cand)
        yt_cur = extract_youtube_video_id(cur_target)
        if yt_saved and yt_cur:
            return yt_saved == yt_cur
        try:
            cur_norm = (
                s.options.source_url.strip().lower()
                if s.options.source_url
                else str(s.options.video_path.resolve()).lower()
            )
        except OSError:
            cur_norm = cur_target.lower()
        return cand.lower() == cur_norm

    def _should_protect_existing_user_edits_locked(self) -> bool:
        s = self._s
        if self._pinned_revision_key:
            return True
        rerun_mode = str(getattr(s.options, "rerun_mode", "none") or "none").strip().lower()
        reprocess_mode = (
            bool(getattr(s.options, "skip_saved_restore", False))
            or bool(s.options.ignore_saved_state)
            or not bool(s.options.use_saved_state)
            or rerun_mode in ("retranslate_only", "full_asr")
        )
        if not reprocess_mode or s._state_repo is None:
            return False
        base_key = self._base_state_key or str(s._state_key or "")
        if not base_key:
            return False
        if not self._protected_edit_base_checked:
            self._protected_edit_base_checked = True
            try:
                existing = s._state_repo.load(base_key)
                self._protected_edit_base_active = bool(existing and existing.has_user_edits)
                if self._protected_edit_base_active:
                    self._pinned_revision_key = f"{base_key}::rev-{s.session_id}"
            except Exception:
                self._protected_edit_base_active = False
        return self._protected_edit_base_active

    def segments_for_restore(self, saved: SavedSessionState) -> list[SubtitleSegment]:
        segments = list(saved.segments or [])
        register = str(self._s.options.preferred_register or "").strip().lower()
        edited = saved.user_edited_indices
        if (register not in ("casual", "polite") or (saved.has_user_edits and edited is None)
                or getattr(self._s.options, "prefer_target_subtitle", False)):
            return segments
        edited = edited or frozenset()
        normalized = []
        for seg in segments:
            if seg.index in edited or not (seg.target_lang or saved.target_lang or "").lower().startswith("ko"):
                normalized.append(seg)
                continue
            source_lang = seg.source_lang
            if not source_lang or source_lang in ("auto", "mixed"):
                source_lang = saved.detected_language
            if (source_lang or "").lower().startswith("ko"):
                normalized.append(seg)
                continue
            text = convert_korean_register(
                seg.translated_text,
                register,
                harmonize_formal=register == "polite",
                source_text=seg.source_text,
                source_lang=source_lang,
            )
            normalized.append(replace(seg, translated_text=text) if text != seg.translated_text else seg)
        return normalized

    def restore_segments_locked(self, saved: SavedSessionState) -> bool:
        """Restore committed cues directly, keeping the saved IDs used to protect manual edits."""
        s = self._s
        segments = self.segments_for_restore(saved)
        segments.sort(key=lambda seg: (seg.start_sec, seg.end_sec))
        edited = saved.user_edited_indices
        # Older snapshots mark the session as edited without identifying the affected cues.
        if edited is None and saved.has_user_edits:
            edited = frozenset(seg.index for seg in segments)
        edited = edited or frozenset()
        restored: list[SubtitleSegment] = []
        restored_edits: set[int] = set()
        used_indices: set[int] = set()
        next_id = max((seg.index for seg in segments), default=0) + 1
        changed = False
        for seg in segments:
            index = seg.index
            if index <= 0 or index in used_indices:
                index = max(1, next_id)
                next_id = index + 1
                changed = True
            if seg.index in edited:
                restored_edits.add(index)
                source, translated = seg.source_text, seg.translated_text
            else:
                source = sanitize_translated_subtitle_text(seg.source_text)
                translated = "\n".join(filter(None, (
                    sanitize_translated_subtitle_text(line)
                    for line in str(seg.translated_text or "").splitlines()
                )))
                changed |= source != seg.source_text or translated != seg.translated_text
                if not source and not translated:
                    continue
            used_indices.add(index)
            restored.append(replace(seg, index=index, source_text=source or seg.source_text, translated_text=translated))
        s._segments = restored
        s._next_seg_id = max(used_indices, default=0) + 1
        s._user_edited_indices = restored_edits
        s._has_user_edits = bool(saved.has_user_edits or restored_edits)
        return changed

    def restore_saved_state(self) -> None:
        """저장된 DB 작업 상태 또는 영상 폴더의 `.substream.json` 백업을 자동 복원합니다."""
        s = self._s
        if getattr(s.options, "skip_saved_restore", False):
            return
        rerun_mode = str(getattr(s.options, "rerun_mode", "none") or "none").strip().lower()
        if s.options.ignore_saved_state or rerun_mode in ("retranslate_only", "full_asr"):
            # 강제 재작업/재생성 시에도 새 결과를 저장하기 전(또는 기존 교정본이 있을 때) 기존 레코드를 조기 삭제하지 않습니다.
            return
        if not s.options.use_saved_state:
            return

        saved: Optional[SavedSessionState] = None
        resume_key = str(getattr(s.options, "resume_state_key", "") or "").strip()
        if s._state_repo is not None:
            if resume_key and resume_key != (s._state_key or ""):
                try:
                    resumed = s._state_repo.load(resume_key)
                    if resumed is not None and resumed.segments and self._same_media_target(resumed.video_path):
                        saved = resumed
                        s._state_key = resume_key
                        self._base_state_key = resume_key
                except Exception as exc:
                    logger.warning("이어보기 저장 키 로드 실패 (%s): %s", s.session_id, exc)
            if saved is None and s._state_key:
                try:
                    saved = s._state_repo.load(s._state_key)
                except Exception as exc:
                    logger.warning("저장 상태 로드 실패 (%s): %s", s.session_id, exc)

        backup_state: Optional[SavedSessionState] = None
        can_use_local_backup = (
            not s.options.source_url
            and s.options.subtitle_extractor is None
            and s.options.video_path.is_file()
        )
        if can_use_local_backup:
            q_sig = build_portable_quality_signature(s.options, s._settings)
            loaded_backup = load_substream_backup(
                s.options.video_path,
                media_title=s.options.media_title,
                state_key=s._state_key or "",
                expected_quality_signature=q_sig,
                expected_input_profile=build_subtitle_input_profile(s.options),
            )
            if loaded_backup is not None:
                backup_state, _ = loaded_backup

        # 사용자가 교정한 이력이나 포터블 백업(.substream.json)이 있으면 외부 .smi/.srt보다 우선 복원
        if backup_state is None and (saved is None or not saved.has_user_edits):
            try:
                if s.options.subtitle_extractor is None and s.options.video_path.is_file():
                    sidecar_check = extract_sidecar_subtitle_segments(
                        s.options.video_path,
                        source_lang=s.options.source_lang,
                        target_lang=s._effective_target_lang(s.detected_language),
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
            and (
                _has_corrupted_spaceless_korean(
                    effective_saved.segments,
                    effective_saved.detected_language,
                )
                or any(is_glued_latin_subtitle(seg.source_text) for seg in effective_saved.segments)
            )
        ):
            logger.info(
                "띄어쓰기 누락 구버전 저장 상태를 감지해 폐기하고 새로 인식합니다 (%s)",
                s.session_id,
            )
            if saved is not None and s._state_repo is not None and s._state_key:
                try:
                    s._state_repo.delete(s._state_key)
                except Exception:
                    pass
            return

        s.duration_sec = max(0.0, float(effective_saved.duration_sec))
        saved_pb = max(0.0, float(getattr(effective_saved, "playback_sec", 0.0) or 0.0))
        if not s.options.playback_handoff and float(s.options.start_sec or 0.0) <= 0.0 and saved_pb > 0.0:
            if s.duration_sec > 0.0 and saved_pb >= max(0.0, s.duration_sec - 2.0) and s.duration_sec >= 15.0:
                s.playback_sec = 0.0
            else:
                s.playback_sec = min(saved_pb, max(0.0, s.duration_sec - 0.5)) if s.duration_sec > 0.0 else saved_pb
        if effective_saved.detected_language:
            _opt_src = str(s.options.source_lang or "").strip().lower()
            s.detected_language = "mixed" if _opt_src == "mixed" else effective_saved.detected_language
            if (
                s._locked_source_lang is None
                and _opt_src != "mixed"
                and effective_saved.detected_language not in ("", "auto", "mixed")
            ):
                s._locked_source_lang = effective_saved.detected_language
        restored_tgt = str(getattr(effective_saved, "target_lang", "") or "").strip()
        if restored_tgt:
            self._restored_target_lang = restored_tgt
        for iv_s, iv_e in effective_saved.intervals:
            s._intervals.add(iv_s, iv_e)
            if hasattr(s, "_asr_intervals"):
                s._asr_intervals.add(iv_s, iv_e)
        sanitized_restored = self.restore_segments_locked(effective_saved)
        if restored_from_portable:
            logger.info(
                "포터블 백업(.substream.json)에서 자막·화자 상태 즉시 복원 (%s · %d문장)",
                s.session_id,
                len(s._segments),
            )

        donor_enriched = 0
        if s._segments:
            # Donor enrichment fills vacant speaker fields and leaves assigned speakers intact.
            donor_enriched = s._enrich_segments_with_speaker_donor(
                s._segments,
                extra_donor=backup_state,
            )
            if donor_enriched > 0:
                logger.info(
                    "기존 저장 상태에서 누락된 화자 정보 자동 복구 (%s · %d문장)",
                    s.session_id,
                    sum(1 for seg in s._segments if getattr(seg, "speaker", "")),
                )
        if s._segments:
            s._register_tracker.resolve_batch_targets(
                [getattr(seg, "speaker", "") for seg in s._segments],
                [seg.source_text for seg in s._segments],
                [seg.translated_text for seg in s._segments],
                source_lang=s.detected_language,
                target_lang=s._effective_target_lang(s.detected_language),
            )
            s._context_history = [
                c
                for c in (
                    format_bilingual_context_entry(
                        seg.source_text, seg.translated_text, getattr(seg, "speaker", "")
                    )
                    for seg in s._segments[-6:]
                )
                if c
            ]
        s.restored_from_save = True
        s.subtitle_source_kind = str(getattr(effective_saved, "subtitle_source_kind", "") or "").strip() or "saved"
        s.subtitle_source_label = (
            str(getattr(effective_saved, "subtitle_source_label", "") or "").strip()
            or "저장된 자막 (출처 미기록)"
        )
        if not getattr(s, "audio_mode", ""):
            s.audio_mode = str(getattr(effective_saved, "audio_mode", "") or "").strip()
        s.saved_compressed_bytes = int(getattr(effective_saved, "compressed_bytes", 0) or 0)

        fully_covered = bool(effective_saved.is_completed) or (
            s.duration_sec > 0
            and s._intervals.covered_span_in_range(0.0, s.duration_sec)
            >= s.duration_sec - 0.5
        )
        if donor_enriched > 0 or restored_from_portable or sanitized_restored:
            self.persist_state(is_completed=fully_covered)
        elif (
            can_use_local_backup
            and (fully_covered or s._has_user_edits)
            and find_backup_json_path(s.options.video_path, media_title=s.options.media_title) is None
        ):
            self.export_portable_backup(force=True)

        if fully_covered:
            s.status = LiveSessionStatus.COMPLETED
            s._preloaded_completed = True

    def build_saved_state_locked(self, *, is_completed: Optional[bool] = None) -> SavedSessionState:
        s = self._s
        segments = [replace(seg) for seg in s._segments]
        dur = float(s.duration_sec or 0.0)
        if dur <= 0.0 and segments:
            dur = max((float(seg.end_sec) for seg in segments), default=0.0)
        intervals = s._intervals.as_tuples()
        comp_flag = (
            bool(is_completed)
            if is_completed is not None
            else (
                s.status == LiveSessionStatus.COMPLETED
                or (dur > 0 and s._intervals.covered_span_in_range(0.0, dur) >= dur - 0.5)
            )
        )
        raw_opt_src = str(s.options.source_lang or "").strip()
        det_lang = str(s.detected_language or "").strip()
        eff_saved_src = (
            det_lang
            if raw_opt_src.lower() in ("", "auto") and det_lang.lower() not in ("", "auto", "mixed")
            else (raw_opt_src or "auto")
        )
        return SavedSessionState(
            state_key=s._state_key,
            video_path=s.options.source_url or str(s.options.video_path.resolve()),
            duration_sec=dur,
            playback_sec=float(s.playback_sec),
            detected_language=s.detected_language,
            source_lang=eff_saved_src,
            target_lang=self._restored_target_lang or s._effective_target_lang(s.detected_language),
            intervals=intervals,
            segments=segments,
            is_completed=comp_flag,
            media_title=s.options.media_title,
            has_user_edits=bool(s._has_user_edits),
            subtitle_source_kind=str(getattr(s, "subtitle_source_kind", "") or "").strip(),
            subtitle_source_label=str(getattr(s, "subtitle_source_label", "") or "").strip(),
            audio_mode=str(getattr(s, "audio_mode", "") or "").strip(),
            user_edited_indices=frozenset(s._user_edited_indices),
        )

    def export_portable_backup(
        self,
        *,
        snapshot: Optional[SavedSessionState] = None,
        backup_revision: Optional[int] = None,
        user_edited_indices: Optional[Iterable[int]] = None,
        force: bool = False,
        target_path: Optional[Path] = None,
        preserve_existing_user_edits: bool = False,
    ) -> Optional[Path]:
        """로컬 영상 폴더에 `.substream.json` 포터블 백업 파일을 자동 동기화합니다."""
        s = self._s
        if not s._persistence_enabled:
            return None
        if target_path is None:
            if s.options.source_url:
                return None
            try:
                if not s.options.video_path.is_file():
                    return None
            except OSError:
                return None

        if snapshot is not None and backup_revision is not None:
            # 호출자가 동일 락 구간에서 캡처한 스냅샷과 리비전을 그대로 사용해
            # 락 해제 후 최신 리비전 번호가 예전 자막에 잘못 붙는 역전을 방지합니다.
            snap = snapshot
            rev = int(backup_revision)
            edited_copy = {int(idx) for idx in (user_edited_indices or ())}
        else:
            with s._cond:
                snap = snapshot or self.build_saved_state_locked()
                edited_copy = (
                    {int(idx) for idx in user_edited_indices}
                    if user_edited_indices is not None
                    else set(s._user_edited_indices)
                )
                rev = int(backup_revision) if backup_revision is not None else int(s._backup_revision)
        if not snap.segments:
            return None
        spk_count = sum(1 for seg in snap.segments if getattr(seg, "speaker", ""))
        sig = (len(snap.segments), bool(snap.is_completed), len(edited_copy), rev, spk_count)

        out_path = target_path
        if out_path is None:
            existing = find_backup_json_path(s.options.video_path, media_title=s.options.media_title)
            if not force and not snap.is_completed and not snap.has_user_edits and existing is None:
                return None
            out_path = existing or target_backup_json_path(s.options.video_path)

        with s._cond:
            is_cached = not force and s._last_saved_backup_sig == sig
        if is_cached and out_path.is_file():
            return out_path

        try:
            q_sig = build_portable_quality_signature(s.options, s._settings)
            saved_path = save_substream_backup(
                out_path,
                snap,
                glossary=getattr(s.options, "glossary", ""),
                speaker_diarization_mode=getattr(s.options, "speaker_diarization_mode", "gender_fixed"),
                quality_signature=q_sig,
                subtitle_input_profile=build_subtitle_input_profile(s.options),
                user_edited_indices=edited_copy,
                video_filename=s.options.video_path.name if not s.options.source_url else None,
                backup_revision=rev,
                writer_session_id=s.session_id,
                preserve_existing_user_edits=preserve_existing_user_edits,
            )
            with s._cond:
                if rev >= int(s._backup_revision):
                    s._last_saved_backup_sig = sig
                    s.backup_file_path = saved_path
                elif s.backup_file_path is None:
                    s.backup_file_path = saved_path
            return saved_path
        except Exception as exc:
            logger.warning("포터블 백업(.substream.json) 저장 실패 (%s): %s", s.session_id, exc)
            return None

    def persist_state(self, *, is_completed: Optional[bool] = None, raise_on_error: bool = False) -> bool:
        """현재까지 확보된 구간·자막을 압축 저장소에 영구 저장하고 포터블 백업을 동기화합니다."""
        s = self._s
        db_attempted = False
        db_saved = False
        with s._cond:
            if not s._persistence_enabled:
                return False
            snapshot = self.build_saved_state_locked(is_completed=is_completed)
            if snapshot.duration_sec <= 0 or (not snapshot.intervals and not snapshot.segments):
                return False
            content_sig = (
                bool(snapshot.is_completed),
                bool(snapshot.has_user_edits),
                len(s._user_edited_indices),
                str(getattr(snapshot, "audio_mode", "") or ""),
                tuple(
                    (
                        int(seg.index),
                        round(float(seg.start_sec), 3),
                        round(float(seg.end_sec), 3),
                        seg.source_text,
                        seg.translated_text,
                        seg.source_lang,
                        seg.target_lang,
                        getattr(seg, "tier", "final"),
                        getattr(seg, "speaker", ""),
                        getattr(seg, "speaker_gender", ""),
                        getattr(seg, "voice_id", ""),
                    )
                    for seg in snapshot.segments
                ),
                tuple((round(float(a), 3), round(float(b), 3)) for a, b in snapshot.intervals),
            )
            if content_sig != getattr(s, "_last_persisted_content_sig", None):
                s._backup_revision += 1
                s._last_persisted_content_sig = content_sig
            snap_rev = int(s._backup_revision)
            snap_edited = set(s._user_edited_indices)
            protect_edits = self._should_protect_existing_user_edits_locked()
            if s._state_repo is not None and s._state_key:
                db_attempted = True
                try:
                    if protect_edits:
                        base_k = self._base_state_key or s._state_key
                        rev_key = self._pinned_revision_key or f"{base_k}::rev-{s.session_id}"
                        self._pinned_revision_key = rev_key
                        rev_snapshot = replace(snapshot, state_key=rev_key)
                        # 새 리비전에 사용자 교정이 포함되면 저장 목록·URL 복원에서 최신 교정본으로 다시 열 수 있게 노출
                        comp_bytes = s._state_repo.save(
                            rev_snapshot,
                            recent_hidden=not bool(snapshot.has_user_edits),
                        )
                    else:
                        comp_bytes = s._state_repo.save(snapshot)
                    s._last_persist_monotonic = time.monotonic()
                    s.saved_compressed_bytes = int(comp_bytes)
                    db_saved = int(comp_bytes) > 0
                except Exception as exc:
                    logger.warning("작업 상태 자동 저장 실패 (%s): %s", s.session_id, exc)
                    if raise_on_error:
                        raise
        backup_path = self.export_portable_backup(
            snapshot=snapshot,
            backup_revision=snap_rev,
            user_edited_indices=snap_edited,
            preserve_existing_user_edits=bool(
                protect_edits
                or (
                    not s._has_user_edits
                    and (
                        bool(getattr(s.options, "skip_saved_restore", False))
                        or bool(s.options.ignore_saved_state)
                        or not bool(s.options.use_saved_state)
                        or str(getattr(s.options, "rerun_mode", "none") or "none").strip().lower()
                        in ("retranslate_only", "full_asr")
                    )
                )
            ),
        )
        if db_attempted:
            return db_saved
        return backup_path is not None

    def maybe_persist_incremental(self, *, min_interval_sec: float = 4.0) -> None:
        """장편 청크/기존자막 처리 중 중간 진행률(구간·세그먼트)을 주기적으로 체크포인트 저장합니다."""
        s = self._s
        if not s._persistence_enabled or s.stop_flag:
            return
        if (time.monotonic() - float(s._last_persist_monotonic or 0.0)) < float(min_interval_sec):
            return
        self.persist_state(is_completed=False)

    def sync_existing_video_sidecars(self, segments: list[SubtitleSegment]) -> list[str]:
        s = self._s
        if not segments or s.options.source_url:
            return []
        video_path = s.options.video_path
        try:
            if not video_path.is_file():
                return []
            resolved_video = video_path.resolve()
        except Exception:
            return []

        stem = (
            sanitize_media_title(s.options.media_title, fallback=resolved_video.stem)
            if s.options.media_title
            else resolved_video.stem
        )
        parent = resolved_video.parent
        candidates = [
            (parent / f"{stem}.snapplayer.smi", "smi", True),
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
