"""SQLite 기반 유사 영상 도메인 지식 메모리 저장소 어댑터."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Optional

from core.domain.domain_memory import (
    DomainKnowledgeRecord,
    DomainMemoryRepositoryInterface,
)
from core.logger import get_logger

logger = get_logger("substream.repo.domain_memory")


class SqliteDomainMemoryRepository(DomainMemoryRepositoryInterface):
    """로컬 SQLite DB에 영상별 주제·다의어·핵심 개념 용어집을 경량 보관합니다."""

    def __init__(self, db_path: Path, *, max_records: int = 400) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._max_records = max(20, int(max_records))
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS domain_memory (
                    signature_key TEXT PRIMARY KEY,
                    source_lang TEXT NOT NULL,
                    target_lang TEXT NOT NULL,
                    domain_id TEXT NOT NULL DEFAULT '',
                    channel_key TEXT NOT NULL DEFAULT '',
                    title_sample TEXT NOT NULL DEFAULT '',
                    topic_premise TEXT NOT NULL DEFAULT '',
                    topic_tokens_json TEXT NOT NULL DEFAULT '[]',
                    word_senses_json TEXT NOT NULL DEFAULT '[]',
                    glossary_entries_json TEXT NOT NULL DEFAULT '[]',
                    hotwords_json TEXT NOT NULL DEFAULT '[]',
                    hit_count INTEGER NOT NULL DEFAULT 1,
                    updated_at REAL NOT NULL DEFAULT 0.0
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_domain_memory_lang_updated
                ON domain_memory (source_lang, target_lang, updated_at DESC)
                """
            )
            conn.commit()

    def load_candidates(
        self,
        *,
        source_lang: str,
        target_lang: str,
        limit: int = 120,
    ) -> list[DomainKnowledgeRecord]:
        src = (source_lang or "").strip().lower().split("-")[0]
        tgt = (target_lang or "ko").strip().lower().split("-")[0]
        if not src or not tgt:
            return []
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT * FROM domain_memory
                    WHERE source_lang = ? AND target_lang = ?
                    ORDER BY updated_at DESC, hit_count DESC
                    LIMIT ?
                    """,
                    (src, tgt, max(1, int(limit))),
                ).fetchall()
        except sqlite3.Error as exc:
            logger.debug("도메인 메모리 후보 조회 생략: %s", exc)
            return []
        out: list[DomainKnowledgeRecord] = []
        for r in rows:
            out.append(
                DomainKnowledgeRecord(
                    signature_key=str(r["signature_key"]),
                    source_lang=str(r["source_lang"]),
                    target_lang=str(r["target_lang"]),
                    domain_id=str(r["domain_id"] or ""),
                    channel_key=str(r["channel_key"] or ""),
                    title_sample=str(r["title_sample"] or ""),
                    topic_premise=str(r["topic_premise"] or ""),
                    topic_tokens=tuple(json.loads(r["topic_tokens_json"] or "[]")),
                    word_senses=tuple(json.loads(r["word_senses_json"] or "[]")),
                    glossary_entries=tuple(json.loads(r["glossary_entries_json"] or "[]")),
                    hotwords=tuple(json.loads(r["hotwords_json"] or "[]")),
                    hit_count=int(r["hit_count"] or 1),
                    updated_at=float(r["updated_at"] or 0.0),
                )
            )
        return out

    def upsert(self, record: DomainKnowledgeRecord) -> None:
        if not record.signature_key or not record.source_lang or not record.target_lang:
            return
        now_ts = record.updated_at if record.updated_at > 0 else time.time()
        try:
            with self._lock, self._connect() as conn:
                existing = conn.execute(
                    "SELECT * FROM domain_memory WHERE signature_key = ?",
                    (record.signature_key,),
                ).fetchone()
                if existing is not None:
                    merged_tokens = _merge_unique(
                        json.loads(existing["topic_tokens_json"] or "[]"),
                        record.topic_tokens,
                        limit=48,
                    )
                    merged_senses = _merge_keyed_pairs(
                        json.loads(existing["word_senses_json"] or "[]"),
                        record.word_senses,
                        limit=20,
                    )
                    merged_glossary = _merge_keyed_pairs(
                        json.loads(existing["glossary_entries_json"] or "[]"),
                        record.glossary_entries,
                        limit=24,
                    )
                    merged_hotwords = _merge_unique(
                        json.loads(existing["hotwords_json"] or "[]"),
                        record.hotwords,
                        limit=20,
                    )
                    conn.execute(
                        """
                        UPDATE domain_memory SET
                            domain_id = CASE WHEN ? != '' THEN ? ELSE domain_id END,
                            channel_key = CASE WHEN ? != '' THEN ? ELSE channel_key END,
                            title_sample = CASE WHEN ? != '' THEN ? ELSE title_sample END,
                            topic_premise = CASE WHEN ? != '' THEN ? ELSE topic_premise END,
                            topic_tokens_json = ?,
                            word_senses_json = ?,
                            glossary_entries_json = ?,
                            hotwords_json = ?,
                            hit_count = hit_count + 1,
                            updated_at = ?
                        WHERE signature_key = ?
                        """,
                        (
                            record.domain_id,
                            record.domain_id,
                            record.channel_key,
                            record.channel_key,
                            record.title_sample,
                            record.title_sample,
                            record.topic_premise,
                            record.topic_premise,
                            json.dumps(merged_tokens, ensure_ascii=False),
                            json.dumps(merged_senses, ensure_ascii=False),
                            json.dumps(merged_glossary, ensure_ascii=False),
                            json.dumps(merged_hotwords, ensure_ascii=False),
                            now_ts,
                            record.signature_key,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO domain_memory (
                            signature_key, source_lang, target_lang, domain_id, channel_key,
                            title_sample, topic_premise, topic_tokens_json, word_senses_json,
                            glossary_entries_json, hotwords_json, hit_count, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record.signature_key,
                            record.source_lang,
                            record.target_lang,
                            record.domain_id,
                            record.channel_key,
                            record.title_sample,
                            record.topic_premise,
                            json.dumps(list(record.topic_tokens[:48]), ensure_ascii=False),
                            json.dumps(list(record.word_senses[:20]), ensure_ascii=False),
                            json.dumps(list(record.glossary_entries[:24]), ensure_ascii=False),
                            json.dumps(list(record.hotwords[:20]), ensure_ascii=False),
                            max(1, int(record.hit_count)),
                            now_ts,
                        ),
                    )
                    conn.execute(
                        """
                        DELETE FROM domain_memory
                        WHERE signature_key NOT IN (
                            SELECT signature_key FROM domain_memory
                            ORDER BY updated_at DESC, hit_count DESC
                            LIMIT ?
                        )
                        """,
                        (self._max_records,),
                    )
                conn.commit()
        except sqlite3.Error as exc:
            logger.debug("도메인 메모리 저장 생략: %s", exc)

    def clear(self) -> None:
        try:
            with self._lock, self._connect() as conn:
                conn.execute("DELETE FROM domain_memory")
                conn.commit()
        except sqlite3.Error:
            pass


def _merge_unique(existing: list[str], incoming: tuple[str, ...], *, limit: int) -> list[str]:
    out = list(dict.fromkeys([*(str(x).strip() for x in existing if str(x).strip()), *(str(x).strip() for x in incoming if str(x).strip())]))
    return out[:limit]


def _merge_keyed_pairs(existing: list[str], incoming: tuple[str, ...], *, limit: int) -> list[str]:
    by_key: dict[str, str] = {}
    order: list[str] = []
    for raw in (*existing, *incoming):
        item = str(raw or "").strip()
        if "=" not in item:
            continue
        k, _, v = item.partition("=")
        k_low = k.strip().lower()
        if not k_low or not v.strip():
            continue
        if k_low not in by_key:
            order.append(k_low)
        by_key[k_low] = f"{k.strip()}={v.strip()}"
    return [by_key[k] for k in order[:limit]]
