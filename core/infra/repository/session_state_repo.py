"""SQLite + zlib 압축 기반 실시간 플레이어 작업 상태 저장소.

영상별 처리 완료 타임라인 구간(intervals)과 자막 세그먼트를
반복 JSON 키를 제거한 콤팩트 배열로 직렬화한 뒤 zlib(deflate) 압축해 저장합니다.
일반 JSON/텍스트 대비 약 80~90% 용량을 절감하며, 재오픈 시 기존 작업을
중복 실행하지 않고 즉시 이어하거나 완료 상태로 복원할 수 있습니다.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from config import ASR_PRESETS, AppSettings
from core.domain.interfaces import SessionStateRepositoryInterface
from core.domain.models import LivePlayerOptions, SavedSessionState, SubtitleSegment
from core.infra.media.youtube_formats import extract_youtube_video_id
from core.infra.translation.prompt_utils import glossary_digest
from core.infra.subtitle.source_profile import build_subtitle_input_profile


_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def is_glued_latin_subtitle(text: str) -> bool:
    """과거 단어 경계 버그로 영문 띄어쓰기가 모두 붙어 저장된 오염 자막인지 판별합니다."""
    s = (text or "").strip()
    if len(s) < 22 or " " in s or "\n" in s or "\t" in s:
        return False
    low = s.lower()
    if "http://" in low or "https://" in low or "www." in low or _CJK_CHAR_RE.search(s):
        return False
    alphas = [ch for ch in low if "a" <= ch <= "z"]
    return len(alphas) >= 18 and len(set(alphas)) >= 7


def _compute_covered_stats(
    raw_intervals: Any,
    duration_sec: float,
    is_completed: bool,
) -> tuple[float, float]:
    """직렬화된 구간 목록(iv)을 병합해 실제 자막 처리 길이(초)와 완료율(%)을 계산합니다."""
    dur = max(0.0, float(duration_sec or 0.0))
    if is_completed and dur > 0.0:
        return round(dur, 2), 100.0
    parsed: list[tuple[float, float]] = []
    for iv in (raw_intervals or []):
        if not isinstance(iv, (list, tuple)) or len(iv) < 2:
            continue
        try:
            s = max(0.0, float(iv[0]))
            e = float(iv[1])
        except (TypeError, ValueError):
            continue
        if dur > 0.0:
            e = min(dur, e)
        if e > s:
            parsed.append((s, e))
    if not parsed:
        return 0.0, (100.0 if is_completed else 0.0)
    parsed.sort(key=lambda item: item[0])
    merged_span = 0.0
    cur_s, cur_e = parsed[0]
    for s, e in parsed[1:]:
        if s <= cur_e + 0.05:
            if e > cur_e:
                cur_e = e
        else:
            merged_span += cur_e - cur_s
            cur_s, cur_e = s, e
    merged_span += cur_e - cur_s
    if dur > 0.0:
        merged_span = min(dur, merged_span)
        pct = round(min(100.0, (merged_span / dur) * 100.0), 1)
    else:
        pct = 100.0 if is_completed else 0.0
    return round(merged_span, 2), pct


def build_live_state_key(options: LivePlayerOptions, settings: Optional[AppSettings] = None) -> str:
    """영상 파일 메타데이터(경로·크기·수정시각)와 ASR/번역 모델 조합으로 고유 키를 생성합니다.

    buffer_mode(3분 vs Full)나 start_sec 변경 시에도 기존 작업 진행률을 그대로
    공유·이어하기 위해 버퍼 모드는 키에서 의도적으로 제외합니다.
    """
    if options.media_key:
        media_identity = options.media_key.strip().lower()
        file_sig = "stream"
    else:
        resolved = options.video_path.resolve()
        try:
            st = resolved.stat()
            file_sig = f"{st.st_size}|{st.st_mtime_ns}"
        except OSError:
            file_sig = "0|0"
        media_identity = str(resolved).lower()

    effective_settings = settings or AppSettings()
    remote_llm = options.translator_backend == "openai_compat"
    preset = ASR_PRESETS.get(options.asr_preset, {})
    identity = {
        "revision": "validated-translation-source-v9",
        "subtitle_input": build_subtitle_input_profile(options),
        "media": media_identity,
        "file": file_sig,
        "asr_backend": options.asr_backend,
        "asr_preset": options.asr_preset,
        "asr_parameters": preset,
        "asr_model": options.asr_model or preset.get("model") or effective_settings.default_asr_model,
        "source_lang": options.source_lang,
        "target_lang": options.target_lang,
        **(
            {"korean_target_lang": str(getattr(options, "korean_target_lang", "ko") or "ko").strip().lower()}
            if str(getattr(options, "korean_target_lang", "ko") or "ko").strip().lower() not in ("", "ko")
            else {}
        ),
        "translator_backend": options.translator_backend,
        "translator_model": options.translator_model or (
            effective_settings.llm_model if remote_llm else effective_settings.default_local_llm_model
        ),
        "llm_endpoint": (options.llm_base_url or effective_settings.llm_base_url).rstrip("/") if remote_llm else "",
        "audio_filter": options.apply_audio_filter,
        "hallucination_filter": options.enable_hallucination_filter,
        "max_line_chars": options.max_line_chars,
        "device": options.device,
        "compute_type": options.compute_type,
    }
    g_digest = glossary_digest(getattr(options, "glossary", ""))
    if g_digest:
        identity["glossary_sha256"] = g_digest
    if getattr(options, "reflection_pass", False):
        identity["reflection_pass"] = True
    pref_reg = str(getattr(options, "preferred_register", "auto") or "auto").strip().lower()
    if pref_reg in ("polite", "casual"):
        identity["preferred_register"] = pref_reg
    if getattr(options, "concise_dubbing", False):
        identity["concise_dubbing"] = True
    if getattr(options, "enable_speaker_diarization", False):
        identity["speaker_diarization"] = True
        identity["speaker_diarization_mode"] = str(
            getattr(options, "speaker_diarization_mode", "gender_fixed") or "gender_fixed"
        )
    raw = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def recent_media_key(video_path: str) -> str:
    if video_id := extract_youtube_video_id(video_path):
        return f"youtube:{video_id}"
    return os.path.normcase(os.path.abspath(video_path))


class SqliteSessionStateRepository(SessionStateRepositoryInterface):
    """스레드 안전한 SQLite + zlib 압축 작업 상태 저장소."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._thumbnail_revision = 0
        self._deleted_thumbnail_revisions: dict[str, int] = {}
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS session_states (
                    state_key TEXT PRIMARY KEY,
                    video_path TEXT NOT NULL,
                    duration_sec REAL NOT NULL,
                    is_completed INTEGER NOT NULL DEFAULT 0,
                    segment_count INTEGER NOT NULL DEFAULT 0,
                    compressed_bytes INTEGER NOT NULL DEFAULT 0,
                    payload_zlib BLOB NOT NULL,
                    updated_at TEXT NOT NULL,
                    recent_hidden INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            if "recent_hidden" not in {row[1] for row in conn.execute("PRAGMA table_info(session_states)")}:
                conn.execute("ALTER TABLE session_states ADD COLUMN recent_hidden INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS recent_thumbnails (
                    media_key TEXT PRIMARY KEY,
                    image BLOB NOT NULL,
                    uploader TEXT NOT NULL DEFAULT '',
                    preview_ready INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            if "preview_ready" not in {row[1] for row in conn.execute("PRAGMA table_info(recent_thumbnails)")}:
                conn.execute("ALTER TABLE recent_thumbnails ADD COLUMN preview_ready INTEGER NOT NULL DEFAULT 0")
            conn.commit()

    def get_recent_thumbnail(
        self,
        video_path: str,
        build: Optional[Callable[[], Optional[bytes]]] = None,
        uploader: str = "",
        *,
        preview: bool = False,
    ) -> Optional[bytes]:
        key = recent_media_key(video_path)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT image, uploader, preview_ready FROM recent_thumbnails WHERE media_key = ?", (key,)
            ).fetchone()
            if row:
                if uploader and uploader != row[1]:
                    conn.execute("UPDATE recent_thumbnails SET uploader = ? WHERE media_key = ?", (uploader, key))
                if not preview or row[2] or build is None:
                    return bytes(row[0])
            if build is None:
                return None
            revision = (self._thumbnail_revision, self._deleted_thumbnail_revisions.get(key))

        image = build()
        with self._lock, self._connect() as conn:
            if revision != (self._thumbnail_revision, self._deleted_thumbnail_revisions.get(key)):
                return None
            if image:
                conn.execute(
                    """
                    INSERT INTO recent_thumbnails (media_key, image, uploader, preview_ready) VALUES (?, ?, ?, ?)
                    ON CONFLICT(media_key) DO UPDATE SET
                        image = CASE WHEN excluded.preview_ready > preview_ready THEN excluded.image ELSE image END,
                        uploader = COALESCE(NULLIF(excluded.uploader, ''), uploader),
                        preview_ready = MAX(preview_ready, excluded.preview_ready)
                    """,
                    (key, image, uploader, int(preview)),
                )
            row = conn.execute("SELECT image FROM recent_thumbnails WHERE media_key = ?", (key,)).fetchone()
            return bytes(row[0]) if row else None

    @staticmethod
    def _decode_row(state_key: str, row: tuple[Any, ...]) -> Optional[SavedSessionState]:
        video_path, duration_sec, is_completed, compressed_bytes, payload_blob, updated_at = row
        try:
            raw_json = zlib.decompress(bytes(payload_blob)).decode("utf-8")
            data = json.loads(raw_json)
        except Exception:
            return None

        detected_lang = str(data.get("lang") or "").strip()
        src_lang = str(data.get("sl") or "").strip()
        if not src_lang or src_lang == "auto":
            src_lang = detected_lang if detected_lang and detected_lang not in ("auto", "mixed") else "ja"
        tgt_lang = str(data.get("tl") or "ko")
        intervals = [
            (float(iv[0]), float(iv[1]))
            for iv in (data.get("iv") or [])
            if isinstance(iv, (list, tuple)) and len(iv) >= 2 and float(iv[1]) > float(iv[0])
        ]
        segments: list[SubtitleSegment] = []
        raw_tiers = data.get("tiers") if isinstance(data.get("tiers"), dict) else {}
        saved_indices = data.get("indices") if isinstance(data.get("indices"), dict) else {}
        saved_languages = data.get("segment_languages") if isinstance(data.get("segment_languages"), dict) else {}
        for idx, item in enumerate(data.get("seg") or [], start=1):
            if not isinstance(item, (list, tuple)) or len(item) < 4:
                continue
            row = str(idx - 1)
            seg_tier = str(raw_tiers.get(row) or "final").strip() or "final"
            languages = saved_languages.get(row)
            seg_source, seg_target = languages if isinstance(languages, list) and len(languages) == 2 else (src_lang, tgt_lang)
            segments.append(
                SubtitleSegment(
                    index=int(saved_indices.get(row, idx)),
                    start_sec=float(item[0]),
                    end_sec=float(item[1]),
                    source_text=str(item[2]),
                    translated_text=str(item[3]),
                    source_lang=str(seg_source or src_lang),
                    target_lang=str(seg_target or tgt_lang),
                    tier=seg_tier,
                    speaker=str(item[4]) if len(item) >= 5 and item[4] else "",
                    speaker_gender=str(item[5]) if len(item) >= 6 and item[5] else "",
                    voice_id=str(item[6]) if len(item) >= 7 and item[6] else "",
                    speech_onset_sec=(
                        float(item[7]) if len(item) >= 8 and item[7] is not None else None
                    ),
                )
            )

        has_user_edits = bool(data.get("ue", False))
        edited = data.get("edited_indices")
        if not has_user_edits and any(is_glued_latin_subtitle(seg.source_text) for seg in segments):
            return None

        return SavedSessionState(
            state_key=state_key,
            video_path=str(video_path),
            duration_sec=float(data.get("d", duration_sec) or duration_sec or 0.0),
            playback_sec=float(data.get("p", 0.0) or 0.0),
            detected_language=str(data.get("lang") or src_lang),
            source_lang=src_lang,
            target_lang=tgt_lang,
            intervals=intervals,
            segments=segments,
            is_completed=bool(data.get("c", is_completed)),
            compressed_bytes=int(compressed_bytes or len(payload_blob)),
            updated_at=str(updated_at or ""),
            media_title=str(data.get("t") or "").strip() or None,
            has_user_edits=has_user_edits,
            subtitle_source_kind=str(data.get("sk") or "").strip(),
            subtitle_source_label=str(data.get("slb") or "").strip(),
            audio_mode=str(data.get("am") or "").strip(),
            user_edited_indices=frozenset(edited) if isinstance(edited, list) else None,
        )

    def load(self, state_key: str) -> Optional[SavedSessionState]:
        """zlib 압축된 작업 상태를 복호화해 SavedSessionState로 복원합니다."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT video_path, duration_sec, is_completed, compressed_bytes, payload_zlib, updated_at
                FROM session_states
                WHERE state_key = ?
                """,
                (state_key,),
            ).fetchone()
        if not row:
            return None
        return self._decode_row(state_key, row)

    def load_latest_speaker_donor(
        self,
        video_path: str,
        *,
        exclude_key: str = "",
    ) -> Optional[SavedSessionState]:
        """동일 영상의 다른 옵션 키에 저장된 가장 최근 화자 분석/교정 데이터를 조회합니다."""
        target = str(video_path or "").strip()
        if not target:
            return None
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT state_key, video_path, duration_sec, is_completed, compressed_bytes, payload_zlib, updated_at
                FROM session_states
                WHERE lower(video_path) = lower(?)
                ORDER BY updated_at DESC
                LIMIT 12
                """,
                (target,),
            ).fetchall()
        for row in rows:
            row_key = str(row[0] or "")
            if exclude_key and row_key == exclude_key:
                continue
            decoded = self._decode_row(row_key, row[1:])
            if decoded is None or not decoded.segments:
                continue
            if any(getattr(s, "speaker", "") or getattr(s, "speaker_gender", "") for s in decoded.segments):
                return decoded
        return None

    def load_candidates_by_video(
        self,
        video_path: str,
        *,
        limit: int = 12,
    ) -> list[SavedSessionState]:
        """동일 영상 경로/URL의 저장 세션 목록을 완료·최신 순으로 최대 `limit`건 조회합니다."""
        target = str(video_path or "").strip()
        if not target:
            return []
        safe_limit = max(1, min(30, int(limit)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT state_key, video_path, duration_sec, is_completed, compressed_bytes, payload_zlib, updated_at
                FROM session_states
                WHERE lower(video_path) = lower(?)
                  AND (instr(state_key, '::rev-') = 0 OR recent_hidden = 0)
                ORDER BY is_completed DESC, updated_at DESC
                LIMIT ?
                """,
                (target, safe_limit),
            ).fetchall()
        out: list[SavedSessionState] = []
        for row in rows:
            decoded = self._decode_row(str(row[0] or ""), row[1:])
            if decoded is not None and decoded.segments:
                out.append(decoded)
        return out

    def load_latest_by_video(self, video_path: str) -> Optional[SavedSessionState]:
        """동일 영상 경로/URL의 가장 최근 저장 세션을 조회합니다 (완료된 세션 우선)."""
        candidates = self.load_candidates_by_video(video_path, limit=10)
        return candidates[0] if candidates else None

    def save(self, state: SavedSessionState, *, recent_hidden: bool = False) -> int:
        """구간/세그먼트를 콤팩트 배열 + zlib 압축 BLOB으로 원자 저장합니다."""
        compact = {
            "v": 1,
            "d": round(float(state.duration_sec), 3),
            "p": round(float(state.playback_sec), 2),
            "lang": state.detected_language,
            "sl": state.source_lang,
            "tl": state.target_lang,
            "c": bool(state.is_completed),
            "iv": [[round(float(s), 3), round(float(e), 3)] for s, e in state.intervals],
            "seg": [
                (
                    [
                        round(float(seg.start_sec), 3),
                        round(float(seg.end_sec), 3),
                        seg.source_text,
                        seg.translated_text,
                        seg.speaker,
                        getattr(seg, "speaker_gender", ""),
                        getattr(seg, "voice_id", ""),
                        round(float(seg.speech_onset_sec), 3),
                    ]
                    if getattr(seg, "speech_onset_sec", None) is not None
                    else (
                        [
                            round(float(seg.start_sec), 3),
                            round(float(seg.end_sec), 3),
                            seg.source_text,
                            seg.translated_text,
                            seg.speaker,
                            getattr(seg, "speaker_gender", ""),
                            getattr(seg, "voice_id", ""),
                        ]
                        if (
                            getattr(seg, "speaker", "")
                            or getattr(seg, "speaker_gender", "")
                            or getattr(seg, "voice_id", "")
                        )
                        else [
                            round(float(seg.start_sec), 3),
                            round(float(seg.end_sec), 3),
                            seg.source_text,
                            seg.translated_text,
                        ]
                    )
                )
                for seg in state.segments
            ],
        }
        if state.media_title:
            compact["t"] = str(state.media_title).strip()
        if getattr(state, "has_user_edits", False):
            compact["ue"] = True
        if state.user_edited_indices is not None:
            compact["edited_indices"] = sorted(state.user_edited_indices)
        saved_indices = {str(i): int(seg.index) for i, seg in enumerate(state.segments) if seg.index != i + 1}
        if saved_indices:
            compact["indices"] = saved_indices
        saved_languages = {
            str(i): [seg.source_lang, seg.target_lang]
            for i, seg in enumerate(state.segments)
            if (seg.source_lang, seg.target_lang) != (state.source_lang, state.target_lang)
        }
        if saved_languages:
            compact["segment_languages"] = saved_languages
        if getattr(state, "subtitle_source_kind", ""):
            compact["sk"] = str(state.subtitle_source_kind).strip()
        if getattr(state, "subtitle_source_label", ""):
            compact["slb"] = str(state.subtitle_source_label).strip()
        if getattr(state, "audio_mode", ""):
            compact["am"] = str(state.audio_mode).strip()
        non_final_tiers = {
            str(i): str(getattr(seg, "tier", "") or "").strip()
            for i, seg in enumerate(state.segments)
            if str(getattr(seg, "tier", "") or "").strip() not in ("", "final")
        }
        if non_final_tiers:
            compact["tiers"] = non_final_tiers
        encoded = json.dumps(compact, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        compressed = zlib.compress(encoded, level=6)
        now_iso = datetime.now(timezone.utc).isoformat()
        comp_len = len(compressed)

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO session_states (
                    state_key, video_path, duration_sec, is_completed,
                    segment_count, compressed_bytes, payload_zlib, updated_at, recent_hidden
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(state_key) DO UPDATE SET
                    video_path = excluded.video_path,
                    duration_sec = excluded.duration_sec,
                    is_completed = excluded.is_completed,
                    segment_count = excluded.segment_count,
                    compressed_bytes = excluded.compressed_bytes,
                    payload_zlib = excluded.payload_zlib,
                    updated_at = excluded.updated_at,
                    recent_hidden = excluded.recent_hidden
                """,
                (
                    state.state_key,
                    state.video_path,
                    float(state.duration_sec),
                    1 if state.is_completed else 0,
                    len(state.segments),
                    comp_len,
                    sqlite3.Binary(compressed),
                    now_iso,
                    1 if recent_hidden else 0,
                ),
            )
            conn.commit()
        return comp_len

    def delete(self, state_key: str) -> bool:
        """저장된 작업 상태 레코드를 삭제합니다."""
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM session_states WHERE state_key = ?",
                (state_key,),
            )
            conn.commit()
            return cur.rowcount > 0

    def list_recent(self, limit: int = 12) -> list[dict[str, Any]]:
        """최근 시청·작업한 영상 목록을 중복 없이 최신순으로 반환합니다."""
        fetch_cap = max(12, int(limit) * 3)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT state_key, video_path, duration_sec, is_completed, segment_count, payload_zlib, updated_at
                FROM session_states
                WHERE recent_hidden = 0
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (fetch_cap,),
            ).fetchall()

        results: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        for state_key, video_path, duration_sec, is_completed, seg_count, payload_blob, updated_at in rows:
            raw_path = str(video_path or "").strip()
            if not raw_path:
                continue
            norm_key = recent_media_key(raw_path)
            if norm_key in seen_paths:
                continue
            seen_paths.add(norm_key)

            playback_sec = 0.0
            media_title = ""
            raw_iv: Any = None
            try:
                data = json.loads(zlib.decompress(bytes(payload_blob)).decode("utf-8"))
                playback_sec = float(data.get("p", 0.0) or 0.0)
                media_title = str(data.get("t") or "").strip()
                raw_iv = data.get("iv")
            except Exception:
                pass

            is_yt = raw_path.lower().startswith(("http://", "https://"))
            dur_val = round(float(duration_sec or 0.0), 2)
            cov_sec, cov_pct = _compute_covered_stats(raw_iv, dur_val, bool(is_completed))
            results.append(
                {
                    "state_key": str(state_key),
                    "video_path": raw_path,
                    "title": media_title,
                    "is_youtube": is_yt,
                    "duration_sec": dur_val,
                    "playback_sec": round(playback_sec, 2),
                    "covered_sec": cov_sec,
                    "covered_pct": cov_pct,
                    "segment_count": int(seg_count or 0),
                    "is_completed": bool(is_completed),
                    "updated_at": str(updated_at or ""),
                }
            )
            if len(results) >= max(1, int(limit)):
                break
        if results:
            keys = [recent_media_key(item["video_path"]) for item in results]
            placeholders = ",".join("?" for _ in keys)
            with self._lock, self._connect() as conn:
                uploaders = dict(conn.execute(
                    f"SELECT media_key, uploader FROM recent_thumbnails WHERE media_key IN ({placeholders})", keys
                ))
            for item, key in zip(results, keys):
                item["uploader"] = uploaders.get(key, "")
        return results

    def _matching_video_paths_locked(self, conn: sqlite3.Connection, target: str) -> list[str]:
        if video_id := extract_youtube_video_id(target):
            rows = conn.execute(
                "SELECT DISTINCT video_path FROM session_states WHERE instr(video_path, ?) > 0", (video_id,)
            ).fetchall()
            return [path for (path,) in rows if extract_youtube_video_id(path) == video_id]
        rows = conn.execute(
            "SELECT DISTINCT video_path FROM session_states WHERE lower(video_path) = lower(?)", (target,)
        ).fetchall()
        return [path for (path,) in rows]

    def hide_recent_by_video_path(self, video_path: str) -> int:
        """저장된 작업 상태(자막·교정본)는 유지한 채 최근 재생 목록 노출과 썸네일 캐시만 제거합니다."""
        target = str(video_path or "").strip()
        if not target:
            return 0
        key = recent_media_key(target)
        with self._lock, self._connect() as conn:
            matches = [(path,) for path in self._matching_video_paths_locked(conn, target)]
            affected = 0
            if matches:
                cur = conn.executemany(
                    "UPDATE session_states SET recent_hidden = 1 WHERE video_path = ? AND recent_hidden = 0",
                    matches,
                )
                affected = int(cur.rowcount or 0)
            conn.execute("DELETE FROM recent_thumbnails WHERE media_key = ?", (key,))
            conn.commit()
            self._deleted_thumbnail_revisions[key] = self._deleted_thumbnail_revisions.get(key, 0) + 1
            return affected

    def hide_all_recent(self) -> int:
        """저장된 작업 상태는 보존하고 최근 재생 목록 노출과 썸네일 캐시만 모두 비웁니다."""
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE session_states SET recent_hidden = 1 WHERE recent_hidden = 0")
            conn.execute("DELETE FROM recent_thumbnails")
            conn.commit()
            self._thumbnail_revision += 1
            self._deleted_thumbnail_revisions.clear()
            return int(cur.rowcount or 0)

    def unhide_recent(self, video_path: str) -> int:
        """영상을 다시 열 때 최근 재생 목록에서 숨겨졌던 노출 상태를 복원합니다."""
        target = str(video_path or "").strip()
        if not target:
            return 0
        with self._lock, self._connect() as conn:
            matches = [(path,) for path in self._matching_video_paths_locked(conn, target)]
            if not matches:
                return 0
            cur = conn.executemany(
                "UPDATE session_states SET recent_hidden = 0 WHERE video_path = ? AND recent_hidden != 0",
                matches,
            )
            conn.commit()
            return int(cur.rowcount or 0)

    def delete_by_video_path(self, video_path: str) -> int:
        """지정된 영상 경로/URL의 저장된 작업 상태와 최근 기록을 영구 삭제합니다."""
        target = str(video_path or "").strip()
        if not target:
            return 0
        key = recent_media_key(target)
        with self._lock, self._connect() as conn:
            matches = [(path,) for path in self._matching_video_paths_locked(conn, target)]
            cur = conn.executemany("DELETE FROM session_states WHERE video_path = ?", matches) if matches else None
            conn.execute("DELETE FROM recent_thumbnails WHERE media_key = ?", (key,))
            conn.commit()
            self._deleted_thumbnail_revisions[key] = self._deleted_thumbnail_revisions.get(key, 0) + 1
            return int(cur.rowcount or 0) if cur is not None else 0

    def list_saved_videos(self, limit: int = 200) -> list[dict[str, Any]]:
        """저장된 모든 영상을 영상 경로 기준으로 묶어 메타·용량·진행률과 함께 반환합니다."""
        max_items = max(1, min(1000, int(limit or 200)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT state_key, video_path, duration_sec, is_completed, segment_count,
                       compressed_bytes, payload_zlib, updated_at
                FROM session_states
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (max_items * 5,),
            ).fetchall()

        grouped: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for state_key, video_path, duration_sec, is_completed, seg_count, comp_bytes, payload_blob, updated_at in rows:
            raw_path = str(video_path or "").strip()
            if not raw_path:
                continue
            norm_key = recent_media_key(raw_path)

            playback_sec = 0.0
            media_title = ""
            detected_lang = ""
            has_user_edits = False
            raw_iv: Any = None
            try:
                data = json.loads(zlib.decompress(bytes(payload_blob)).decode("utf-8"))
                playback_sec = float(data.get("p", 0.0) or 0.0)
                media_title = str(data.get("t") or "").strip()
                detected_lang = str(data.get("lang") or data.get("sl") or "").strip()
                has_user_edits = bool(data.get("ue", False))
                raw_iv = data.get("iv")
            except Exception:
                pass

            c_bytes = int(comp_bytes or len(payload_blob or b""))
            row_completed = bool(is_completed)
            existing = grouped.get(norm_key)
            if existing is None:
                if len(order) >= max_items:
                    continue
                is_yt = raw_path.lower().startswith(("http://", "https://"))
                dur = round(float(duration_sec or 0.0), 2)
                pb = round(playback_sec, 2)
                cov_sec, cov_pct = _compute_covered_stats(raw_iv, dur, row_completed)
                watch_pct = round(min(100.0, (pb / dur) * 100.0), 1) if dur > 0 else 0.0
                # 진행률(%)은 시청 위치가 아닌 실제 자막 처리 완료율 기준으로 제공
                grouped[norm_key] = {
                    "state_key": str(state_key),
                    "video_path": raw_path,
                    "title": media_title,
                    "is_youtube": is_yt,
                    "duration_sec": dur,
                    "playback_sec": pb,
                    "watch_pct": watch_pct,
                    "covered_sec": cov_sec,
                    "covered_pct": cov_pct,
                    "progress_pct": cov_pct,
                    "segment_count": int(seg_count or 0),
                    "is_completed": row_completed,
                    "has_completed_version": row_completed,
                    "completed_state_count": 1 if row_completed else 0,
                    "detected_language": detected_lang,
                    "has_user_edits": has_user_edits,
                    "state_count": 1,
                    "total_compressed_bytes": c_bytes,
                    "updated_at": str(updated_at or ""),
                }
                order.append(norm_key)
            else:
                existing["state_count"] += 1
                existing["total_compressed_bytes"] += c_bytes
                if not existing["title"] and media_title:
                    existing["title"] = media_title
                if row_completed:
                    existing["has_completed_version"] = True
                    existing["completed_state_count"] += 1
                if has_user_edits:
                    existing["has_user_edits"] = True

        return [grouped[k] for k in order]

    def get_stats(self) -> dict[str, int]:
        """저장된 작업 상태 건수, 완료 건수, 총 자막 문장 수 및 용량을 반환합니다."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*),
                    COALESCE(SUM(CASE WHEN is_completed != 0 THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(segment_count), 0),
                    COALESCE(SUM(compressed_bytes), 0)
                FROM session_states
                """
            ).fetchone()
        try:
            db_bytes = int(self._db_path.stat().st_size) if self._db_path.is_file() else 0
        except OSError:
            db_bytes = 0
        return {
            "count": int(row[0] or 0) if row else 0,
            "completed_count": int(row[1] or 0) if row else 0,
            "segment_count": int(row[2] or 0) if row else 0,
            "compressed_bytes": int(row[3] or 0) if row else 0,
            "db_bytes": db_bytes,
        }

    def clear_all(self) -> int:
        """저장된 모든 최근 세션 기록을 비웁니다."""
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM session_states")
            conn.execute("DELETE FROM recent_thumbnails")
            conn.commit()
            self._thumbnail_revision += 1
            self._deleted_thumbnail_revisions.clear()
            return int(cur.rowcount or 0)
