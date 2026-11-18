"""SQLite 기반 번역 캐시 저장소.

동일한 원문 대사와 모델 조합에 대한 번역 결과를 영구 캐싱하여
작업 중단 후 재실행(Resume) 시 중복 번역 연산과 API 비용을 제거합니다.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from pathlib import Path
from typing import Optional

from core.domain.interfaces import TranslationCacheRepositoryInterface


class SqliteTranslationCache(TranslationCacheRepositoryInterface):
    """스레드 안전한 SQLite 번역 캐시 구현체."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self._db_path), timeout=10.0)

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS translation_cache (
                    cache_key TEXT PRIMARY KEY,
                    source_lang TEXT NOT NULL,
                    target_lang TEXT NOT NULL,
                    model_key TEXT NOT NULL,
                    source_text TEXT NOT NULL,
                    translated_text TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.commit()

    @staticmethod
    def _make_key(
        source_text: str,
        source_lang: str,
        target_lang: str,
        model_key: str,
    ) -> str:
        raw = f"{source_lang}|{target_lang}|{model_key}|{source_text.strip()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(
        self,
        source_text: str,
        source_lang: str,
        target_lang: str,
        model_key: str,
    ) -> Optional[str]:
        key = self._make_key(source_text, source_lang, target_lang, model_key)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT translated_text FROM translation_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            return str(row[0]) if row else None

    def put(
        self,
        source_text: str,
        translated_text: str,
        source_lang: str,
        target_lang: str,
        model_key: str,
    ) -> None:
        key = self._make_key(source_text, source_lang, target_lang, model_key)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO translation_cache (
                    cache_key, source_lang, target_lang, model_key, source_text, translated_text
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (key, source_lang, target_lang, model_key, source_text.strip(), translated_text),
            )
            conn.commit()

    def get_stats(self) -> dict[str, int]:
        """캐시된 번역 문장 건수와 DB 파일 크기를 반환합니다."""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM translation_cache").fetchone()
        try:
            db_bytes = int(self._db_path.stat().st_size) if self._db_path.is_file() else 0
        except OSError:
            db_bytes = 0
        return {
            "count": int(row[0] or 0) if row else 0,
            "db_bytes": db_bytes,
        }

    def clear_all(self) -> int:
        """저장된 모든 번역 캐시 레코드를 삭제하고 삭제 건수를 반환합니다."""
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM translation_cache")
            conn.commit()
            return int(cur.rowcount or 0)
