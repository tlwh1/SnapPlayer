"""SQLite + zlib 압축 기반 영상 요약 타임라인 캐시 저장소.

완료된 번역/자막 세그먼트에 대해 생성된 AI 요약 타임라인 결과를 영구 저장하여,
동일 영상 재열람 시 중복 LLM 추론 없이 즉시 요약 타임라인 탭을 복원합니다.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from core.domain.interfaces import SummaryRepositoryInterface
from core.domain.models import VideoSummaryResult


class SqliteSummaryRepository(SummaryRepositoryInterface):
    """스레드 안전한 SQLite + zlib 압축 영상 요약 저장소."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS video_summaries (
                    summary_key TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    generator_mode TEXT NOT NULL,
                    segment_count INTEGER NOT NULL DEFAULT 0,
                    compressed_bytes INTEGER NOT NULL DEFAULT 0,
                    payload_zlib BLOB NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def get(self, summary_key: str) -> Optional[VideoSummaryResult]:
        key = str(summary_key or "").strip()
        if not key:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload_zlib FROM video_summaries WHERE summary_key = ?",
                (key,),
            ).fetchone()
        if not row:
            return None
        try:
            raw_json = zlib.decompress(bytes(row[0])).decode("utf-8")
            payload = json.loads(raw_json)
            if not isinstance(payload, dict):
                return None
            return VideoSummaryResult.from_dict(payload)
        except Exception:
            return None

    def put(self, summary: VideoSummaryResult) -> int:
        payload_dict = summary.to_dict()
        encoded = json.dumps(payload_dict, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        compressed = zlib.compress(encoded, level=6)
        now_iso = datetime.now(timezone.utc).isoformat()
        comp_len = len(compressed)

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO video_summaries (
                    summary_key, title, generator_mode, segment_count,
                    compressed_bytes, payload_zlib, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    summary.summary_key,
                    summary.title,
                    summary.generator_mode,
                    int(summary.segment_count),
                    comp_len,
                    sqlite3.Binary(compressed),
                    now_iso,
                ),
            )
            conn.commit()
        return comp_len

    def delete(self, summary_key: str) -> bool:
        key = str(summary_key or "").strip()
        if not key:
            return False
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM video_summaries WHERE summary_key = ?",
                (key,),
            )
            conn.commit()
            return cur.rowcount > 0

    def get_stats(self) -> dict[str, Any]:
        """저장된 요약 건수와 DB 파일 크기를 반환합니다."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(compressed_bytes), 0) FROM video_summaries"
            ).fetchone()
        try:
            db_bytes = int(self._db_path.stat().st_size) if self._db_path.is_file() else 0
        except OSError:
            db_bytes = 0
        return {
            "count": int(row[0] or 0) if row else 0,
            "compressed_bytes": int(row[1] or 0) if row else 0,
            "db_bytes": db_bytes,
        }

    def clear_all(self) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM video_summaries")
            conn.commit()
            return int(cur.rowcount or 0)
