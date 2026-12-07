"""영상 폴더 동반 포터블 백업(.substream.json) 직렬화 및 복원 모듈.

중앙 SQLite(session_states.db)가 초기화되거나 영상 폴더를 다른 드라이브·PC로 옮겨도
자막 텍스트뿐 아니라 화자 번호(speaker), 성별(speaker_gender), 자동 성우(voice_id),
정밀 발화 시작 시점(speech_onset_sec), 사용자 교정 이력, 용어집을 재처리 없이
그대로 복원할 수 있도록 영상과 같은 폴더에 `<영상파일명>.substream.json`을 관리합니다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from config import ASR_PRESETS, AppSettings
from core.domain.models import LivePlayerOptions, PipelineOptions, SavedSessionState, SubtitleSegment
from core.infra.repository.session_state_repo import is_glued_latin_subtitle
from core.infra.subtitle.source_profile import build_subtitle_input_profile
from core.infra.media.youtube_resolver import sanitize_media_title
from core.infra.translation.prompt_utils import glossary_digest

logger = logging.getLogger(__name__)

BACKUP_FILE_SUFFIX = ".substream.json"
BACKUP_SCHEMA_VERSION = 1
_UPLOAD_PREFIX_RE = re.compile(r"^[0-9a-f]{8}_(.+)$", re.IGNORECASE)
_BACKUP_LOCKS_GUARD = threading.Lock()
_BACKUP_WRITE_LOCKS: dict[str, threading.Lock] = {}


def _backup_write_lock(path: Path) -> threading.Lock:
    try:
        key = str(path.resolve()).lower()
    except OSError:
        key = str(path).lower()
    with _BACKUP_LOCKS_GUARD:
        lock = _BACKUP_WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _BACKUP_WRITE_LOCKS[key] = lock
        return lock


def delete_substream_backup(
    video_path: Path | str,
    *,
    media_title: Optional[str] = None,
    failed_paths: Optional[list[str]] = None,
) -> int:
    """로컬 영상 폴더의 `.substream.json` 및 아카이브 백업 파일을 삭제합니다."""
    vpath = Path(video_path)
    targets: set[Path] = set()
    primary = find_backup_json_path(vpath, media_title=media_title)
    if primary is not None:
        targets.add(primary)
    try:
        resolved = vpath.resolve()
    except OSError:
        resolved = vpath
    if resolved.parent.is_dir():
        stems = {resolved.stem, _strip_upload_prefix(resolved.stem)}
        if media_title:
            safe_t = sanitize_media_title(media_title, fallback="")
            if safe_t:
                stems.add(safe_t)
        backup_stem_suffix = (
            BACKUP_FILE_SUFFIX[:-5]
            if BACKUP_FILE_SUFFIX.endswith(".json")
            else BACKUP_FILE_SUFFIX
        )
        archive_prefixes = tuple(
            prefix
            for st in [s for s in stems if s]
            for prefix in (f"{st}{backup_stem_suffix}.saved-", f"{st}.saved-")
        )
        for st in [s for s in stems if s]:
            cand = resolved.parent / f"{st}{BACKUP_FILE_SUFFIX}"
            if cand.is_file():
                targets.add(cand)
        if archive_prefixes:
            # 파일명에 `[1080p]` 등 glob 특수문자가 포함돼도 리터럴로 비교되도록 iterdir() + startswith 사용
            for entry in resolved.parent.iterdir():
                name = entry.name
                if name.endswith(".json") and name.startswith(archive_prefixes) and entry.is_file():
                    targets.add(entry)

    removed = 0
    for p in targets:
        with _backup_write_lock(p):
            try:
                if p.exists():
                    p.unlink()
                    removed += 1
            except OSError as exc:
                logger.warning("포터블 백업 삭제 실패 (%s): %s", p, exc)
                if failed_paths is not None:
                    text = str(p)
                    if text not in failed_paths:
                        failed_paths.append(text)
    return removed


def build_portable_quality_signature(
    options: LivePlayerOptions | PipelineOptions,
    settings: Optional[AppSettings] = None,
) -> str:
    """경로·드라이브·화자분리 토글과 무관한 자막 품질·모델 설정 시그니처를 계산합니다."""
    effective_settings = settings or AppSettings()
    remote_llm = options.translator_backend == "openai_compat"
    preset = ASR_PRESETS.get(options.asr_preset, {})
    payload = {
        "revision": "validated-translation-source-v9",
        "subtitle_input": build_subtitle_input_profile(options),
        "asr_backend": options.asr_backend,
        "asr_preset": options.asr_preset,
        "asr_parameters": preset,
        "asr_model": options.asr_model or preset.get("model") or effective_settings.default_asr_model,
        "source_lang": options.source_lang,
        "target_lang": options.target_lang,
        "translator_backend": options.translator_backend,
        "translator_model": options.translator_model or (
            effective_settings.llm_model if remote_llm else effective_settings.default_local_llm_model
        ),
        "llm_endpoint": (options.llm_base_url or effective_settings.llm_base_url).rstrip("/") if remote_llm else "",
        "audio_filter": bool(options.apply_audio_filter),
        "hallucination_filter": bool(options.enable_hallucination_filter),
        "max_line_chars": int(options.max_line_chars),
        "device": options.device,
        "compute_type": options.compute_type,
    }
    g_digest = glossary_digest(getattr(options, "glossary", ""))
    if g_digest:
        payload["glossary_sha256"] = g_digest
    if getattr(options, "reflection_pass", False):
        payload["reflection_pass"] = True
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _strip_upload_prefix(stem: str) -> str:
    m = _UPLOAD_PREFIX_RE.match(stem or "")
    return m.group(1) if m else (stem or "")


def target_backup_json_path(video_path: Path) -> Path:
    """로컬 영상 파일 옆에 저장할 포터블 백업(.substream.json) 경로를 반환합니다."""
    resolved = video_path.resolve()
    return resolved.parent / f"{resolved.stem}{BACKUP_FILE_SUFFIX}"


def find_backup_json_path(
    video_path: Path,
    *,
    media_title: Optional[str] = None,
) -> Optional[Path]:
    """영상과 같은 폴더에서 대응하는 `.substream.json` 백업 파일을 탐색합니다."""
    try:
        resolved = video_path.resolve()
    except OSError:
        resolved = video_path
    parent = resolved.parent
    if not parent.is_dir():
        return None

    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(stem: str) -> None:
        clean = str(stem or "").strip()
        if not clean:
            return
        cand = parent / f"{clean}{BACKUP_FILE_SUFFIX}"
        key = str(cand).lower()
        if key not in seen:
            seen.add(key)
            candidates.append(cand)

    _add(resolved.stem)
    _add(_strip_upload_prefix(resolved.stem))
    if media_title:
        _add(sanitize_media_title(media_title, fallback=""))

    for cand in candidates:
        if cand.is_file():
            return cand

    # 업로드 임시 파일(xxxxxxxx_원본명.substream.json) 형태도 폴백 매칭
    stripped_target = _strip_upload_prefix(resolved.stem).lower()
    if stripped_target:
        try:
            for item in sorted(parent.glob(f"*{BACKUP_FILE_SUFFIX}")):
                if not item.is_file():
                    continue
                item_base = item.name[: -len(BACKUP_FILE_SUFFIX)]
                if _strip_upload_prefix(item_base).lower() == stripped_target:
                    return item
        except OSError:
            pass
    return None


def save_substream_backup(
    backup_path: Path,
    state: SavedSessionState,
    *,
    glossary: str = "",
    speaker_diarization_mode: str = "gender_fixed",
    quality_signature: str = "",
    user_edited_indices: Optional[Iterable[int]] = None,
    video_filename: Optional[str] = None,
    subtitle_input_profile: Optional[dict[str, bool]] = None,
    backup_revision: Optional[int] = None,
    writer_session_id: str = "",
    preserve_existing_user_edits: bool = False,
) -> Path:
    """세션의 자막·화자·성별·성우·발화 타이밍 메타데이터를 `.substream.json`으로 원자 저장합니다."""
    raw_edited = state.user_edited_indices if user_edited_indices is None else user_edited_indices
    edited_set = {int(idx) for idx in (raw_edited or ())}
    speakers: dict[str, dict[str, str]] = {}
    seg_items: list[dict[str, Any]] = []

    for seg in sorted(state.segments, key=lambda s: (float(s.start_sec), int(s.index))):
        spk = str(getattr(seg, "speaker", "") or "").strip().upper()
        gender = str(getattr(seg, "speaker_gender", "") or "").strip().lower()
        voice = str(getattr(seg, "voice_id", "") or "").strip().upper()
        if spk:
            entry = speakers.setdefault(spk, {"gender": "", "voice_id": ""})
            if gender and not entry["gender"]:
                entry["gender"] = gender
            if voice and not entry["voice_id"]:
                entry["voice_id"] = voice

        seg_payload: dict[str, Any] = {
            "index": int(seg.index),
            "start_sec": round(float(seg.start_sec), 3),
            "end_sec": round(float(seg.end_sec), 3),
            "source_text": str(seg.source_text or ""),
            "translated_text": str(seg.translated_text or ""),
        }
        if seg.source_lang and seg.source_lang != state.source_lang:
            seg_payload["source_lang"] = seg.source_lang
        if seg.target_lang and seg.target_lang != state.target_lang:
            seg_payload["target_lang"] = seg.target_lang
        onset = getattr(seg, "speech_onset_sec", None)
        if onset is not None:
            seg_payload["speech_onset_sec"] = round(float(onset), 3)
        if spk:
            seg_payload["speaker"] = spk
        if gender:
            seg_payload["speaker_gender"] = gender
        if voice:
            seg_payload["voice_id"] = voice
        seg_tier = str(getattr(seg, "tier", "") or "").strip()
        if seg_tier and seg_tier != "final":
            seg_payload["tier"] = seg_tier
        if int(seg.index) in edited_set:
            seg_payload["user_edited"] = True
        seg_items.append(seg_payload)

    doc: dict[str, Any] = {
        "schema_version": BACKUP_SCHEMA_VERSION,
        "backup_revision": int(backup_revision) if backup_revision is not None else 0,
        "writer_session_id": str(writer_session_id or ""),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "media": {
            "filename": video_filename or Path(str(state.video_path or "")).name,
            "state_key": str(state.state_key or ""),
            "source_hash": (
                hashlib.sha256(str(state.video_path or "").strip().lower().encode("utf-8")).hexdigest()[:16]
                if str(state.video_path or "").strip()
                else ""
            ),
            "duration_sec": round(float(state.duration_sec or 0.0), 3),
            "playback_sec": round(float(state.playback_sec or 0.0), 2),
            "detected_language": str(state.detected_language or state.source_lang or "auto"),
            "source_lang": str(state.source_lang or "auto"),
            "target_lang": str(state.target_lang or "ko"),
            "title": str(state.media_title or "").strip(),
            "subtitle_source_kind": str(getattr(state, "subtitle_source_kind", "") or "").strip(),
            "subtitle_source_label": str(getattr(state, "subtitle_source_label", "") or "").strip(),
            "audio_mode": str(getattr(state, "audio_mode", "") or "").strip(),
        },
        "options": {
            "glossary": str(glossary or "").strip(),
            "speaker_diarization_mode": str(speaker_diarization_mode or "gender_fixed"),
            "quality_signature": str(quality_signature or "").strip(),
            "subtitle_input": subtitle_input_profile,
        },
        "is_completed": bool(state.is_completed),
        "has_user_edits": bool(getattr(state, "has_user_edits", False) or edited_set),
        "intervals": [
            [round(float(s), 3), round(float(e), 3)]
            for s, e in (state.intervals or [])
            if float(e) > float(s)
        ],
        "speakers": speakers,
        "segments": seg_items,
    }

    backup_path.parent.mkdir(parents=True, exist_ok=True)
    with _backup_write_lock(backup_path):
        if backup_path.is_file():
            previous_bytes = backup_path.read_bytes()
            try:
                previous = json.loads(previous_bytes)
            except (ValueError, UnicodeDecodeError):
                previous = {}
            if (
                backup_revision is not None
                and isinstance(previous, dict)
                and str((previous.get("media") or {}).get("state_key") or "") == str(state.state_key or "")
                and str(previous.get("writer_session_id") or "") == str(writer_session_id or "")
            ):
                try:
                    prev_rev = int(previous.get("backup_revision") or 0)
                except (TypeError, ValueError):
                    prev_rev = 0
                if int(backup_revision) < prev_rev:
                    return backup_path
            if (
                subtitle_input_profile is not None
                and isinstance(previous, dict)
                and (
                    previous.get("has_user_edits")
                    or any(isinstance(row, dict) and row.get("user_edited") for row in previous.get("segments", []))
                )
            ):
                if preserve_existing_user_edits and not doc.get("has_user_edits"):
                    # 같은 프로필 재처리 시 기존 수동 교정 백업을 덮어쓰지 않고 별도 리비전 파일로 기록
                    rev_suffix = re.sub(r"[^A-Za-z0-9_-]", "", str(writer_session_id or "reprocess"))[:16] or "reprocess"
                    rev_path = backup_path.with_name(f"{backup_path.stem}.rev-{rev_suffix}.json")
                    rev_tmp = rev_path.with_name(
                        f".{rev_path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
                    )
                    try:
                        rev_tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
                        os.replace(rev_tmp, rev_path)
                    finally:
                        if rev_tmp.exists():
                            rev_tmp.unlink(missing_ok=True)
                    return rev_path
                previous_options = previous.get("options")
                previous_options = previous_options if isinstance(previous_options, dict) else {}
                previous_profile = previous_options.get("subtitle_input") or {
                    "prefer_existing_subtitles": False, "prefer_hardsub_ocr": False,
                }
                if previous_profile != subtitle_input_profile:
                    digest = hashlib.sha256(previous_bytes).hexdigest()[:12]
                    archived = backup_path.with_name(f"{backup_path.stem}.saved-{digest}.json")
                    try:
                        with archived.open("xb") as handle:
                            handle.write(previous_bytes)
                    except FileExistsError:
                        pass
        tmp_path = backup_path.with_name(
            f".{backup_path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        )
        text = json.dumps(doc, ensure_ascii=False, indent=2)
        try:
            tmp_path.write_text(text, encoding="utf-8")
            os.replace(tmp_path, backup_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
    return backup_path


def load_substream_backup(
    video_path: Path,
    *,
    media_title: Optional[str] = None,
    state_key: str = "",
    expected_quality_signature: str = "",
    expected_input_profile: Optional[dict[str, bool]] = None,
) -> Optional[tuple[SavedSessionState, set[int]]]:
    """영상 폴더에 존재하는 `.substream.json`을 읽어 `SavedSessionState`와 교정 인덱스를 복원합니다."""
    backup_path = find_backup_json_path(video_path, media_title=media_title)
    if backup_path is None:
        return None
    try:
        raw = json.loads(backup_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("포터블 백업(.substream.json) 파싱 실패 (%s): %s", backup_path, exc)
        return None
    if not isinstance(raw, dict):
        return None

    raw_segs = raw.get("segments")
    if not isinstance(raw_segs, list) or not raw_segs:
        return None

    media = raw.get("media") if isinstance(raw.get("media"), dict) else {}
    opts_doc = raw.get("options") if isinstance(raw.get("options"), dict) else {}
    has_edits_flag = bool(raw.get("has_user_edits", False))
    if expected_input_profile is not None:
        saved_profile = opts_doc.get("subtitle_input") or {
            "prefer_existing_subtitles": False, "prefer_hardsub_ocr": False,
        }
        if saved_profile != expected_input_profile:
            return None
    saved_qsig = str(opts_doc.get("quality_signature") or "").strip()
    if (
        expected_quality_signature
        and not has_edits_flag
        and not any(isinstance(it, dict) and it.get("user_edited") for it in raw_segs)
        and saved_qsig != expected_quality_signature
    ):
        return None
    src_lang = str(media.get("source_lang") or "auto").strip() or "auto"
    tgt_lang = str(media.get("target_lang") or "ko").strip() or "ko"
    detected_lang = str(media.get("detected_language") or src_lang).strip() or src_lang
    speakers_meta = raw.get("speakers") if isinstance(raw.get("speakers"), dict) else {}

    segments: list[SubtitleSegment] = []
    edited_indices: set[int] = set()
    max_end = 0.0
    for seq, item in enumerate(raw_segs, start=1):
        if not isinstance(item, dict):
            continue
        try:
            start_sec = max(0.0, float(item.get("start_sec", 0.0)))
            end_sec = max(start_sec + 0.05, float(item.get("end_sec", start_sec + 0.5)))
        except (TypeError, ValueError):
            continue
        idx_val = int(item.get("index") or seq)
        spk = str(item.get("speaker") or "").strip().upper()
        spk_info = speakers_meta.get(spk) if spk and isinstance(speakers_meta.get(spk), dict) else {}
        gender = str(item.get("speaker_gender") or spk_info.get("gender") or "").strip().lower()
        voice = str(item.get("voice_id") or spk_info.get("voice_id") or "").strip().upper()
        onset_raw = item.get("speech_onset_sec")
        onset_sec: Optional[float] = None
        if onset_raw is not None:
            try:
                onset_sec = float(onset_raw)
            except (TypeError, ValueError):
                onset_sec = None

        seg_tier = str(item.get("tier") or "final").strip() or "final"
        segments.append(
            SubtitleSegment(
                index=idx_val,
                start_sec=round(start_sec, 3),
                end_sec=round(end_sec, 3),
                source_text=str(item.get("source_text") or ""),
                translated_text=str(item.get("translated_text") or ""),
                source_lang=str(item.get("source_lang") or src_lang),
                target_lang=str(item.get("target_lang") or tgt_lang),
                tier=seg_tier,
                speaker=spk,
                speaker_gender=gender,
                voice_id=voice,
                speech_onset_sec=onset_sec,
            )
        )
        if item.get("user_edited"):
            edited_indices.add(idx_val)
        if end_sec > max_end:
            max_end = end_sec

    if not segments:
        return None

    duration_sec = max(0.0, float(media.get("duration_sec") or 0.0), max_end)
    playback_sec = max(0.0, float(media.get("playback_sec") or 0.0))
    is_completed = bool(raw.get("is_completed", True))
    intervals: list[tuple[float, float]] = []
    for iv in raw.get("intervals") or []:
        if isinstance(iv, (list, tuple)) and len(iv) >= 2:
            try:
                iv_s, iv_e = float(iv[0]), float(iv[1])
                if iv_e > iv_s:
                    intervals.append((iv_s, iv_e))
            except (TypeError, ValueError):
                continue
    if not intervals and duration_sec > 0 and is_completed:
        intervals = [(0.0, duration_sec)]

    title_val = str(media.get("title") or "").strip() or None
    has_edits = bool(raw.get("has_user_edits", False) or edited_indices)
    if not has_edits and any(is_glued_latin_subtitle(seg.source_text) for seg in segments):
        return None
    state = SavedSessionState(
        state_key=state_key,
        video_path=str(video_path.resolve()) if video_path.exists() else str(video_path),
        duration_sec=duration_sec,
        playback_sec=playback_sec,
        detected_language=detected_lang,
        source_lang=src_lang,
        target_lang=tgt_lang,
        intervals=intervals,
        segments=segments,
        is_completed=is_completed,
        updated_at=str(raw.get("updated_at") or ""),
        media_title=title_val,
        has_user_edits=has_edits,
        subtitle_source_kind=str(media.get("subtitle_source_kind") or "").strip(),
        subtitle_source_label=str(media.get("subtitle_source_label") or "").strip(),
        audio_mode=str(media.get("audio_mode") or "").strip(),
        user_edited_indices=frozenset(edited_indices) if edited_indices else None,
    )
    return state, edited_indices
