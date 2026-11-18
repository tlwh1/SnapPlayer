"""어학 학습 단어장·문장 스크랩 SQLite 저장소 및 Anki/CSV/TSV 내보내기 모듈."""

from __future__ import annotations

import csv
import html
import io
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fmt_mmss(seconds: float) -> str:
    total = max(0, int(seconds))
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


class SqliteVocabularyRepository:
    """클릭 조회 단어와 자막 문장을 예문·타임스탬프와 함께 영구 저장하는 SQLite 저장소."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS vocabulary_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    word TEXT NOT NULL,
                    reading TEXT NOT NULL DEFAULT '',
                    meaning_ko TEXT NOT NULL DEFAULT '',
                    part_of_speech TEXT NOT NULL DEFAULT '',
                    source_lang TEXT NOT NULL DEFAULT 'ja',
                    example_source TEXT NOT NULL DEFAULT '',
                    example_translated TEXT NOT NULL DEFAULT '',
                    media_path TEXT NOT NULL DEFAULT '',
                    media_title TEXT NOT NULL DEFAULT '',
                    timestamp_sec REAL NOT NULL DEFAULT 0.0,
                    note TEXT NOT NULL DEFAULT '',
                    entry_kind TEXT NOT NULL DEFAULT 'word',
                    review_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_vocab_word_lang
                ON vocabulary_items (word, source_lang, entry_kind)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_vocab_updated
                ON vocabulary_items (updated_at DESC)
                """
            )
            conn.commit()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        ts = float(row["timestamp_sec"] or 0.0)
        return {
            "id": int(row["id"]),
            "word": str(row["word"]),
            "reading": str(row["reading"] or ""),
            "meaning_ko": str(row["meaning_ko"] or ""),
            "part_of_speech": str(row["part_of_speech"] or ""),
            "source_lang": str(row["source_lang"] or "ja"),
            "example_source": str(row["example_source"] or ""),
            "example_translated": str(row["example_translated"] or ""),
            "media_path": str(row["media_path"] or ""),
            "media_title": str(row["media_title"] or ""),
            "timestamp_sec": round(ts, 2),
            "timestamp_label": _fmt_mmss(ts),
            "note": str(row["note"] or ""),
            "entry_kind": str(row["entry_kind"] or "word"),
            "review_count": int(row["review_count"] or 0),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def save_item(
        self,
        *,
        word: str,
        reading: str = "",
        meaning_ko: str = "",
        part_of_speech: str = "",
        source_lang: str = "ja",
        example_source: str = "",
        example_translated: str = "",
        media_path: str = "",
        media_title: str = "",
        timestamp_sec: float = 0.0,
        note: str = "",
        entry_kind: str = "word",
    ) -> dict[str, Any]:
        """단어 또는 문장을 저장하거나 기존 동일 항목을 최신 문맥으로 갱신합니다."""
        clean_word = str(word or "").strip()
        if not clean_word:
            raise ValueError("저장할 단어나 문장이 비어 있습니다.")

        clean_kind = "sentence" if str(entry_kind).strip().lower() == "sentence" else "word"
        clean_lang = (source_lang or "ja").strip().lower() or "ja"
        now = _now_iso()
        ts = max(0.0, float(timestamp_sec or 0.0))

        with self._lock, self._connect() as conn:
            existing = conn.execute(
                """
                SELECT * FROM vocabulary_items
                WHERE word = ? AND source_lang = ? AND entry_kind = ?
                LIMIT 1
                """,
                (clean_word, clean_lang, clean_kind),
            ).fetchone()

            if existing is not None:
                next_reading = reading.strip() or str(existing["reading"] or "")
                next_meaning = meaning_ko.strip() or str(existing["meaning_ko"] or "")
                next_pos = part_of_speech.strip() or str(existing["part_of_speech"] or "")
                next_ex_src = example_source.strip() or str(existing["example_source"] or "")
                next_ex_tr = example_translated.strip() or str(existing["example_translated"] or "")
                next_media_path = media_path.strip() or str(existing["media_path"] or "")
                next_media_title = media_title.strip() or str(existing["media_title"] or "")
                next_ts = ts if (media_path.strip() or ts > 0) else float(existing["timestamp_sec"] or 0.0)
                next_note = note.strip() or str(existing["note"] or "")

                conn.execute(
                    """
                    UPDATE vocabulary_items
                    SET reading = ?, meaning_ko = ?, part_of_speech = ?,
                        example_source = ?, example_translated = ?,
                        media_path = ?, media_title = ?, timestamp_sec = ?,
                        note = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        next_reading,
                        next_meaning,
                        next_pos,
                        next_ex_src,
                        next_ex_tr,
                        next_media_path,
                        next_media_title,
                        next_ts,
                        next_note,
                        now,
                        int(existing["id"]),
                    ),
                )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM vocabulary_items WHERE id = ?",
                    (int(existing["id"]),),
                ).fetchone()
                return self._row_to_dict(updated)  # type: ignore[arg-type]

            cur = conn.execute(
                """
                INSERT INTO vocabulary_items (
                    word, reading, meaning_ko, part_of_speech, source_lang,
                    example_source, example_translated, media_path, media_title,
                    timestamp_sec, note, entry_kind, review_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    clean_word,
                    reading.strip(),
                    meaning_ko.strip(),
                    part_of_speech.strip(),
                    clean_lang,
                    example_source.strip(),
                    example_translated.strip(),
                    media_path.strip(),
                    media_title.strip(),
                    ts,
                    note.strip(),
                    clean_kind,
                    now,
                    now,
                ),
            )
            conn.commit()
            created = conn.execute(
                "SELECT * FROM vocabulary_items WHERE id = ?",
                (int(cur.lastrowid),),
            ).fetchone()
            return self._row_to_dict(created)  # type: ignore[arg-type]

    def list_items(
        self,
        *,
        query: str = "",
        source_lang: str = "",
        entry_kind: str = "",
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        """필터 조건에 맞는 단어장 항목을 최신순으로 조회합니다."""
        clauses: list[str] = []
        params: list[Any] = []

        q = (query or "").strip()
        if q:
            like = f"%{q}%"
            clauses.append(
                "(word LIKE ? OR reading LIKE ? OR meaning_ko LIKE ? OR example_source LIKE ? OR example_translated LIKE ? OR media_title LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])

        lang = (source_lang or "").strip().lower()
        if lang and lang != "all":
            clauses.append("source_lang = ?")
            params.append(lang)

        kind = (entry_kind or "").strip().lower()
        if kind in {"word", "sentence"}:
            clauses.append("entry_kind = ?")
            params.append(kind)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(1000, int(limit)))
        params.append(lim)

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM vocabulary_items {where_sql} ORDER BY updated_at DESC, id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def count_items(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM vocabulary_items").fetchone()
        return int(row["cnt"]) if row is not None else 0

    def update_item(
        self,
        item_id: int,
        *,
        meaning_ko: Optional[str] = None,
        reading: Optional[str] = None,
        note: Optional[str] = None,
        increment_review: bool = False,
    ) -> Optional[dict[str, Any]]:
        """단어장 항목의 뜻·메모 수정 또는 복습 횟수 +1을 반영합니다."""
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM vocabulary_items WHERE id = ?",
                (int(item_id),),
            ).fetchone()
            if existing is None:
                return None

            next_meaning = existing["meaning_ko"] if meaning_ko is None else str(meaning_ko).strip()
            next_reading = existing["reading"] if reading is None else str(reading).strip()
            next_note = existing["note"] if note is None else str(note).strip()
            next_review = int(existing["review_count"] or 0) + (1 if increment_review else 0)
            now = _now_iso()

            conn.execute(
                """
                UPDATE vocabulary_items
                SET meaning_ko = ?, reading = ?, note = ?, review_count = ?, updated_at = ?
                WHERE id = ?
                """,
                (next_meaning, next_reading, next_note, next_review, now, int(item_id)),
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM vocabulary_items WHERE id = ?",
                (int(item_id),),
            ).fetchone()
            return self._row_to_dict(updated)  # type: ignore[arg-type]

    def delete_item(self, item_id: int) -> bool:
        """단어장 항목을 삭제합니다."""
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM vocabulary_items WHERE id = ?", (int(item_id),))
            conn.commit()
            return cur.rowcount > 0

    def export_text(
        self,
        fmt: str = "csv",
        *,
        query: str = "",
        source_lang: str = "",
        entry_kind: str = "",
    ) -> tuple[bytes, str, str]:
        """단어장 항목을 Anki / CSV / TSV 다운로드 바이트·파일명·MIME 타입으로 변환합니다."""
        clean_fmt = (fmt or "csv").strip().lower()
        items = self.list_items(
            query=query,
            source_lang=source_lang,
            entry_kind=entry_kind,
            limit=1000,
        )

        if clean_fmt == "anki":
            lines: list[str] = [
                "#separator:tab",
                "#html:true",
                "#tags column:3",
            ]
            for it in items:
                w = html.escape(it["word"])
                r = html.escape(it["reading"]) if it["reading"] else ""
                pos = html.escape(it["part_of_speech"]) if it["part_of_speech"] else ""
                ex_src = html.escape(it["example_source"]) if it["example_source"] else ""
                meaning = html.escape(it["meaning_ko"] or "(뜻 미입력)")
                ex_tr = html.escape(it["example_translated"]) if it["example_translated"] else ""
                note = html.escape(it["note"]) if it["note"] else ""
                src_info = (
                    f"{html.escape(it['media_title'])} ({it['timestamp_label']})"
                    if it["media_title"]
                    else it["timestamp_label"]
                )

                front_parts = [f"<b>{w}</b>"]
                if r:
                    front_parts.append(f"[{r}]")
                if pos:
                    front_parts.append(f"<i>({pos})</i>")
                front = " ".join(front_parts)
                if ex_src and ex_src != w:
                    front += f"<br><br><small>{ex_src}</small>"

                back = f"<b>{meaning}</b>"
                if ex_tr:
                    back += f"<br><br>{ex_tr}"
                if note:
                    back += f"<br><small>메모: {note}</small>"
                if src_info and it["timestamp_sec"] > 0:
                    back += f"<br><small style='color:#64748b'>🎬 {src_info}</small>"

                # 탭/개행 제거로 Anki 3컬럼 무결성 보장
                front = front.replace("\t", " ").replace("\r", " ").replace("\n", " ")
                back = back.replace("\t", " ").replace("\r", " ").replace("\n", " ")
                tags = f"substream {it['source_lang']} {it['entry_kind']}"
                lines.append(f"{front}\t{back}\t{tags}")

            return ("\n".join(lines) + "\n").encode("utf-8"), "substream_anki_cards.txt", "text/plain; charset=utf-8"

        delimiter = "\t" if clean_fmt == "tsv" else ","
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=delimiter)
        writer.writerow(
            [
                "유형",
                "단어/문장",
                "읽기",
                "품사",
                "한국어 뜻",
                "원문 예문",
                "한국어 번역",
                "언어",
                "영상 제목",
                "타임스탬프",
                "복습횟수",
                "메모",
            ]
        )
        for it in items:
            writer.writerow(
                [
                    "문장" if it["entry_kind"] == "sentence" else "단어",
                    it["word"],
                    it["reading"],
                    it["part_of_speech"],
                    it["meaning_ko"],
                    it["example_source"],
                    it["example_translated"],
                    it["source_lang"],
                    it["media_title"],
                    it["timestamp_label"],
                    it["review_count"],
                    it["note"],
                ]
            )

        ext = "tsv" if clean_fmt == "tsv" else "csv"
        mime = "text/tab-separated-values; charset=utf-8" if clean_fmt == "tsv" else "text/csv; charset=utf-8"
        return buf.getvalue().encode("utf-8-sig"), f"substream_vocabulary.{ext}", mime
