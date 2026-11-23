"""언어쌍별 자막·TTS 통합 사전(Lexicon) 및 교정 피드백 SQLite 영구 저장소."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Optional, Sequence

from core.domain.lexicon import (
    LexiconEntry,
    LexiconFeedbackEvent,
    normalize_lexicon_lang,
    parse_avoid_variants,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SqliteLexiconRepository:
    """언어쌍별 자막 표기·TTS 발음·오역 금지어 및 교정 피드백 코퍼스를 저장하는 SQLite 저장소."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._lock = threading.RLock()
        self._version = 1
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def _bump_version(self) -> None:
        self._version += 1

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lexicon_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_lang TEXT NOT NULL DEFAULT 'en',
                    target_lang TEXT NOT NULL DEFAULT 'ko',
                    source_term TEXT NOT NULL,
                    source_term_norm TEXT NOT NULL,
                    subtitle_target TEXT NOT NULL DEFAULT '',
                    tts_target TEXT NOT NULL DEFAULT '',
                    avoid_variants_json TEXT NOT NULL DEFAULT '[]',
                    scope TEXT NOT NULL DEFAULT 'global',
                    domain_tag TEXT NOT NULL DEFAULT '',
                    media_identity TEXT NOT NULL DEFAULT '',
                    priority INTEGER NOT NULL DEFAULT 100,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    note TEXT NOT NULL DEFAULT '',
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    created_from TEXT NOT NULL DEFAULT 'manual',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(source_lang, target_lang, source_term_norm, scope, media_identity)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_lexicon_pair_enabled
                ON lexicon_entries (source_lang, target_lang, enabled, priority DESC)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_lexicon_updated
                ON lexicon_entries (updated_at DESC)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lexicon_feedback_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_lang TEXT NOT NULL DEFAULT 'en',
                    target_lang TEXT NOT NULL DEFAULT 'ko',
                    source_term TEXT NOT NULL DEFAULT '',
                    source_sentence TEXT NOT NULL DEFAULT '',
                    before_subtitle TEXT NOT NULL DEFAULT '',
                    after_subtitle TEXT NOT NULL DEFAULT '',
                    before_tts TEXT NOT NULL DEFAULT '',
                    after_tts TEXT NOT NULL DEFAULT '',
                    translator_model TEXT NOT NULL DEFAULT '',
                    tts_engine TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_lexicon_fb_created
                ON lexicon_feedback_events (created_at DESC)
                """
            )
            conn.commit()

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> LexiconEntry:
        try:
            raw_av = json.loads(row["avoid_variants_json"] or "[]")
        except Exception:
            raw_av = []
        return LexiconEntry(
            id=int(row["id"]),
            source_lang=str(row["source_lang"] or "en"),
            target_lang=str(row["target_lang"] or "ko"),
            source_term=str(row["source_term"] or ""),
            subtitle_target=str(row["subtitle_target"] or ""),
            tts_target=str(row["tts_target"] or ""),
            avoid_variants=parse_avoid_variants(raw_av),
            scope=str(row["scope"] or "global"),
            domain_tag=str(row["domain_tag"] or ""),
            media_identity=str(row["media_identity"] or ""),
            priority=int(row["priority"] or 100),
            enabled=bool(row["enabled"]),
            note=str(row["note"] or ""),
            hit_count=int(row["hit_count"] or 0),
            created_from=str(row["created_from"] or "manual"),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
        )

    @staticmethod
    def _row_to_feedback(row: sqlite3.Row) -> LexiconFeedbackEvent:
        return LexiconFeedbackEvent(
            id=int(row["id"]),
            source_lang=str(row["source_lang"] or "en"),
            target_lang=str(row["target_lang"] or "ko"),
            source_term=str(row["source_term"] or ""),
            source_sentence=str(row["source_sentence"] or ""),
            before_subtitle=str(row["before_subtitle"] or ""),
            after_subtitle=str(row["after_subtitle"] or ""),
            before_tts=str(row["before_tts"] or ""),
            after_tts=str(row["after_tts"] or ""),
            translator_model=str(row["translator_model"] or ""),
            tts_engine=str(row["tts_engine"] or ""),
            created_at=str(row["created_at"] or ""),
        )

    def list_entries(
        self,
        *,
        source_lang: Optional[str] = None,
        target_lang: Optional[str] = None,
        q: str = "",
        scope: Optional[str] = None,
        media_identity: Optional[str] = None,
        enabled_only: bool = False,
        limit: int = 500,
    ) -> list[LexiconEntry]:
        clauses: list[str] = []
        params: list[Any] = []

        if source_lang:
            norm_src = normalize_lexicon_lang(source_lang, default="auto")
            if norm_src != "auto":
                clauses.append("(source_lang = ? OR source_lang = 'auto')")
                params.append(norm_src)
        if target_lang:
            norm_tgt = normalize_lexicon_lang(target_lang, default="ko")
            if norm_tgt != "auto":
                clauses.append("target_lang = ?")
                params.append(norm_tgt)
        if scope:
            clean_scope = str(scope).strip().lower()
            if clean_scope in ("global", "media"):
                clauses.append("scope = ?")
                params.append(clean_scope)
        if media_identity is not None:
            clean_media = str(media_identity).strip()
            if clean_media:
                clauses.append("(scope = 'global' OR media_identity = ?)")
                params.append(clean_media)
            else:
                clauses.append("scope = 'global'")
        if enabled_only:
            clauses.append("enabled = 1")
        clean_q = str(q or "").strip()
        if clean_q:
            like = f"%{clean_q}%"
            clauses.append(
                "(source_term LIKE ? OR subtitle_target LIKE ? OR tts_target LIKE ? "
                "OR avoid_variants_json LIKE ? OR domain_tag LIKE ? OR note LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(5000, int(limit or 500)))
        sql = (
            f"SELECT * FROM lexicon_entries {where_sql} "
            "ORDER BY CASE WHEN scope = 'media' THEN 0 ELSE 1 END, "
            "priority DESC, LENGTH(source_term) DESC, updated_at DESC "
            "LIMIT ?"
        )
        params.append(lim)
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def get_entry(self, entry_id: int) -> Optional[LexiconEntry]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM lexicon_entries WHERE id = ?", (int(entry_id),)).fetchone()
        return self._row_to_entry(row) if row is not None else None

    def upsert_entry(
        self,
        *,
        source_lang: str,
        target_lang: str,
        source_term: str,
        subtitle_target: str,
        tts_target: str = "",
        avoid_variants: Sequence[str] = (),
        scope: str = "global",
        domain_tag: str = "",
        media_identity: str = "",
        priority: int = 100,
        enabled: bool = True,
        note: str = "",
        created_from: str = "manual",
    ) -> LexiconEntry:
        clean_src_term = str(source_term or "").strip()
        clean_sub = str(subtitle_target or "").strip()
        clean_tts = str(tts_target or "").strip()
        if not clean_src_term:
            raise ValueError("원문 용어(source_term)를 입력해 주세요.")
        if not clean_sub and not clean_tts:
            raise ValueError("자막 표기 또는 TTS 발음 중 최소 1개 이상 입력해 주세요.")
        if not clean_sub:
            clean_sub = clean_src_term

        norm_src = normalize_lexicon_lang(source_lang, default="en")
        norm_tgt = normalize_lexicon_lang(target_lang, default="ko")
        clean_scope = "media" if str(scope or "").strip().lower() == "media" and str(media_identity or "").strip() else "global"
        clean_media = str(media_identity or "").strip() if clean_scope == "media" else ""
        clean_domain = str(domain_tag or "").strip()[:48]
        clean_note = str(note or "").strip()[:240]
        clean_from = str(created_from or "manual").strip()[:24] or "manual"
        eff_priority = max(1, min(999, int(priority or 100)))
        av_tuple = parse_avoid_variants(avoid_variants)
        av_json = json.dumps(list(av_tuple), ensure_ascii=False)
        norm_key = clean_src_term.lower()
        now = _now_iso()

        with self._lock, self._connect() as conn:
            existing = conn.execute(
                """
                SELECT id, avoid_variants_json FROM lexicon_entries
                WHERE source_lang = ? AND target_lang = ? AND source_term_norm = ?
                  AND scope = ? AND media_identity = ?
                """,
                (norm_src, norm_tgt, norm_key, clean_scope, clean_media),
            ).fetchone()
            if existing is not None:
                entry_id = int(existing["id"])
                merged_av = parse_avoid_variants(
                    list(parse_avoid_variants(json.loads(existing["avoid_variants_json"] or "[]")))
                    + list(av_tuple)
                ) if (created_from == "inline_edit" and av_tuple) else av_tuple
                conn.execute(
                    """
                    UPDATE lexicon_entries
                    SET source_term = ?, subtitle_target = ?, tts_target = ?,
                        avoid_variants_json = ?, domain_tag = ?, priority = ?,
                        enabled = ?, note = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_src_term,
                        clean_sub,
                        clean_tts,
                        json.dumps(list(merged_av), ensure_ascii=False),
                        clean_domain,
                        eff_priority,
                        1 if enabled else 0,
                        clean_note,
                        now,
                        entry_id,
                    ),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO lexicon_entries (
                        source_lang, target_lang, source_term, source_term_norm,
                        subtitle_target, tts_target, avoid_variants_json,
                        scope, domain_tag, media_identity, priority, enabled,
                        note, hit_count, created_from, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                    """,
                    (
                        norm_src,
                        norm_tgt,
                        clean_src_term,
                        norm_key,
                        clean_sub,
                        clean_tts,
                        av_json,
                        clean_scope,
                        clean_domain,
                        clean_media,
                        eff_priority,
                        1 if enabled else 0,
                        clean_note,
                        clean_from,
                        now,
                        now,
                    ),
                )
                entry_id = int(cur.lastrowid)
            conn.commit()
            self._bump_version()
            row = conn.execute("SELECT * FROM lexicon_entries WHERE id = ?", (entry_id,)).fetchone()
        return self._row_to_entry(row)

    def update_entry(
        self,
        entry_id: int,
        *,
        source_lang: Optional[str] = None,
        target_lang: Optional[str] = None,
        source_term: Optional[str] = None,
        subtitle_target: Optional[str] = None,
        tts_target: Optional[str] = None,
        avoid_variants: Optional[Sequence[str]] = None,
        scope: Optional[str] = None,
        domain_tag: Optional[str] = None,
        media_identity: Optional[str] = None,
        priority: Optional[int] = None,
        enabled: Optional[bool] = None,
        note: Optional[str] = None,
    ) -> Optional[LexiconEntry]:
        with self._lock, self._connect() as conn:
            cur_row = conn.execute("SELECT * FROM lexicon_entries WHERE id = ?", (int(entry_id),)).fetchone()
            if cur_row is None:
                return None
            cur = self._row_to_entry(cur_row)
            n_src_lang = normalize_lexicon_lang(source_lang, default=cur.source_lang) if source_lang is not None else cur.source_lang
            n_tgt_lang = normalize_lexicon_lang(target_lang, default=cur.target_lang) if target_lang is not None else cur.target_lang
            n_src_term = str(source_term).strip() if source_term is not None else cur.source_term
            n_sub = str(subtitle_target).strip() if subtitle_target is not None else cur.subtitle_target
            n_tts = str(tts_target).strip() if tts_target is not None else cur.tts_target
            if not n_src_term:
                raise ValueError("원문 용어(source_term)는 비울 수 없습니다.")
            if not n_sub and not n_tts:
                raise ValueError("자막 표기 또는 TTS 발음 중 최소 1개 이상 입력해 주세요.")
            if not n_sub:
                n_sub = n_src_term
            n_av = parse_avoid_variants(avoid_variants) if avoid_variants is not None else cur.avoid_variants
            n_scope = str(scope).strip().lower() if scope is not None else cur.scope
            n_media = str(media_identity).strip() if media_identity is not None else cur.media_identity
            if n_scope != "media" or not n_media:
                n_scope = "global"
                n_media = ""
            n_domain = str(domain_tag).strip()[:48] if domain_tag is not None else cur.domain_tag
            n_prio = max(1, min(999, int(priority))) if priority is not None else cur.priority
            n_enabled = bool(enabled) if enabled is not None else cur.enabled
            n_note = str(note).strip()[:240] if note is not None else cur.note
            now = _now_iso()

            conn.execute(
                """
                UPDATE lexicon_entries
                SET source_lang = ?, target_lang = ?, source_term = ?, source_term_norm = ?,
                    subtitle_target = ?, tts_target = ?, avoid_variants_json = ?,
                    scope = ?, domain_tag = ?, media_identity = ?, priority = ?,
                    enabled = ?, note = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    n_src_lang,
                    n_tgt_lang,
                    n_src_term,
                    n_src_term.lower(),
                    n_sub,
                    n_tts,
                    json.dumps(list(n_av), ensure_ascii=False),
                    n_scope,
                    n_domain,
                    n_media,
                    n_prio,
                    1 if n_enabled else 0,
                    n_note,
                    now,
                    int(entry_id),
                ),
            )
            conn.commit()
            self._bump_version()
            updated = conn.execute("SELECT * FROM lexicon_entries WHERE id = ?", (int(entry_id),)).fetchone()
        return self._row_to_entry(updated) if updated is not None else None

    def delete_entry(self, entry_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM lexicon_entries WHERE id = ?", (int(entry_id),))
            conn.commit()
            deleted = cur.rowcount > 0
            if deleted:
                self._bump_version()
        return deleted

    def increment_hits(self, entry_ids: Sequence[int]) -> None:
        unique_ids = sorted({int(i) for i in entry_ids if int(i) > 0})
        if not unique_ids:
            return
        with self._lock, self._connect() as conn:
            conn.executemany(
                "UPDATE lexicon_entries SET hit_count = hit_count + 1 WHERE id = ?",
                [(eid,) for eid in unique_ids],
            )
            conn.commit()

    def record_feedback(
        self,
        *,
        source_lang: str,
        target_lang: str,
        source_term: str,
        source_sentence: str = "",
        before_subtitle: str = "",
        after_subtitle: str = "",
        before_tts: str = "",
        after_tts: str = "",
        translator_model: str = "",
        tts_engine: str = "",
    ) -> LexiconFeedbackEvent:
        now = _now_iso()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO lexicon_feedback_events (
                    source_lang, target_lang, source_term, source_sentence,
                    before_subtitle, after_subtitle, before_tts, after_tts,
                    translator_model, tts_engine, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    normalize_lexicon_lang(source_lang, default="en"),
                    normalize_lexicon_lang(target_lang, default="ko"),
                    str(source_term or "").strip()[:120],
                    str(source_sentence or "").strip()[:400],
                    str(before_subtitle or "").strip()[:400],
                    str(after_subtitle or "").strip()[:400],
                    str(before_tts or "").strip()[:400],
                    str(after_tts or "").strip()[:400],
                    str(translator_model or "").strip()[:120],
                    str(tts_engine or "").strip()[:48],
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM lexicon_feedback_events WHERE id = ?", (int(cur.lastrowid),)).fetchone()
        return self._row_to_feedback(row)

    def list_feedback(self, *, limit: int = 100) -> list[LexiconFeedbackEvent]:
        lim = max(1, min(1000, int(limit or 100)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM lexicon_feedback_events ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
        return [self._row_to_feedback(r) for r in rows]

    def count_entries(self, *, enabled_only: bool = False) -> int:
        sql = "SELECT COUNT(*) FROM lexicon_entries" + (" WHERE enabled = 1" if enabled_only else "")
        with self._lock, self._connect() as conn:
            row = conn.execute(sql).fetchone()
        return int(row[0]) if row else 0

    def get_analytics_summary(self) -> dict[str, Any]:
        """추후 번역/발음 로직 고도화를 위한 언어쌍별 통계·상위 히트·피드백 요약을 반환합니다."""
        with self._lock, self._connect() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM lexicon_entries").fetchone()[0])
            enabled_cnt = int(conn.execute("SELECT COUNT(*) FROM lexicon_entries WHERE enabled = 1").fetchone()[0])
            tts_cnt = int(
                conn.execute("SELECT COUNT(*) FROM lexicon_entries WHERE enabled = 1 AND tts_target != ''").fetchone()[0]
            )
            fb_cnt = int(conn.execute("SELECT COUNT(*) FROM lexicon_feedback_events").fetchone()[0])
            pair_rows = conn.execute(
                """
                SELECT source_lang, target_lang, COUNT(*) AS cnt
                FROM lexicon_entries
                GROUP BY source_lang, target_lang
                ORDER BY cnt DESC
                """
            ).fetchall()
            top_rows = conn.execute(
                """
                SELECT source_term, subtitle_target, tts_target, hit_count, source_lang, target_lang
                FROM lexicon_entries
                WHERE hit_count > 0
                ORDER BY hit_count DESC, updated_at DESC
                LIMIT 10
                """
            ).fetchall()
        return {
            "total_entries": total,
            "enabled_entries": enabled_cnt,
            "tts_custom_entries": tts_cnt,
            "feedback_events_count": fb_cnt,
            "language_pairs": [
                {"source_lang": str(r["source_lang"]), "target_lang": str(r["target_lang"]), "count": int(r["cnt"])}
                for r in pair_rows
            ],
            "top_hit_entries": [
                {
                    "source_term": str(r["source_term"]),
                    "subtitle_target": str(r["subtitle_target"]),
                    "tts_target": str(r["tts_target"]),
                    "hit_count": int(r["hit_count"]),
                    "source_lang": str(r["source_lang"]),
                    "target_lang": str(r["target_lang"]),
                }
                for r in top_rows
            ],
        }
