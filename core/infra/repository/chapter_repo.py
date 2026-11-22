"""SQLite + zlib 압축 기반 다국어·다소스 영상 챕터 영구 저장소.

유튜브 공식 챕터 번역본(`official`)과 AI/요약 생성 챕터(`ai_summary`, `extractive_summary`)를
영상 식별자(`media_key`) · 생성 방식(`source_kind`) · 언어(`lang`) 단위로 함께 영구 저장하여,
동일 영상 재열람 시 중복 LLM 추론 없이 0ms 자동 복원하고 여러 언어 버전을 나란히 보관·전환·개별 재시도합니다.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence
from urllib.parse import parse_qs, urlparse

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
VALID_CHAPTER_SOURCE_KINDS = ("official", "ai_summary", "extractive_summary")


def extract_youtube_video_id(raw: str) -> str:
    """유튜브 URL 또는 ID에서 11자 video_id를 추출합니다."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if _YT_ID_RE.fullmatch(text):
        return text
    if "youtube.com" not in text.lower() and "youtu.be" not in text.lower():
        return ""
    try:
        parsed = urlparse(text)
    except Exception:
        return ""
    host = (parsed.hostname or "").lower()
    path_parts = [p for p in (parsed.path or "").split("/") if p]
    if host.endswith("youtu.be") and path_parts and _YT_ID_RE.fullmatch(path_parts[0]):
        return path_parts[0]
    if "youtube.com" in host:
        v = (parse_qs(parsed.query or "").get("v") or [""])[0]
        if _YT_ID_RE.fullmatch(v):
            return v
        if len(path_parts) >= 2 and path_parts[0] in {"shorts", "live", "embed", "v"}:
            if _YT_ID_RE.fullmatch(path_parts[1]):
                return path_parts[1]
    return ""


def canonical_chapter_media_key(media_identity: str, *, video_id: str = "") -> str:
    """URL 파라미터/경로 표기 차이를 흡수한 일관된 영상 챕터 식별 키를 생성합니다."""
    vid = str(video_id or "").strip()
    if vid and _YT_ID_RE.fullmatch(vid):
        return f"yt:{vid.lower()}"
    raw = str(media_identity or "").strip()
    if not raw:
        return ""
    extracted_vid = extract_youtube_video_id(raw)
    if extracted_vid:
        return f"yt:{extracted_vid.lower()}"
    if raw.lower().startswith(("http://", "https://")):
        return raw.lower()
    try:
        if "/" in raw or "\\" in raw or ":" in raw:
            return f"local:{str(Path(raw).expanduser().resolve()).lower()}"
    except Exception:
        pass
    return f"local:{raw.lower()}"


def normalize_chapter_lang(lang: Optional[str], default: str = "ko") -> str:
    """언어 코드를 표준 기본 코드(ko/en/ja/zh 등)로 정규화합니다."""
    raw = str(lang or "").strip().lower()
    if not raw or raw == "auto":
        return default
    return re.split(r"[-_]", raw, maxsplit=1)[0] or default


def normalize_chapter_source_kind(source_kind: Optional[str], default: str = "ai_summary") -> str:
    """챕터 출처 종류를 허용된 값으로 정규화합니다."""
    clean = str(source_kind or "").strip().lower()
    if clean in VALID_CHAPTER_SOURCE_KINDS:
        return clean
    if clean == "ai":
        return "ai_summary"
    if clean in ("extractive", "summary"):
        return "extractive_summary"
    return default


def sanitize_chapter_items(chapters: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """저장·반환용 챕터 항목 목록을 일관된 스키마로 정제합니다."""
    cleaned: list[dict[str, Any]] = []
    for idx, ch in enumerate(chapters or (), start=1):
        if not isinstance(ch, dict):
            continue
        start_sec = round(max(0.0, float(ch.get("start_sec") or 0.0)), 3)
        end_sec = round(max(start_sec, float(ch.get("end_sec") or start_sec)), 3)
        title = str(ch.get("title") or "").strip() or f"챕터 {idx}"
        translated_title = str(ch.get("translated_title") or "").strip()
        summary = str(ch.get("summary") or "").replace("**", "").strip()
        cleaned.append(
            {
                "index": idx,
                "start_sec": start_sec,
                "end_sec": end_sec,
                "title": title,
                "translated_title": translated_title,
                "summary": summary,
            }
        )
    cleaned.sort(key=lambda item: float(item["start_sec"]))
    for pos, item in enumerate(cleaned, start=1):
        item["index"] = pos
    return cleaned


class SqliteChapterRepository:
    """스레드 안전한 SQLite + zlib 압축 다국어·다소스 영상 챕터 저장소."""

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
                CREATE TABLE IF NOT EXISTS video_chapters (
                    chapter_key TEXT PRIMARY KEY,
                    media_key TEXT NOT NULL,
                    media_title TEXT NOT NULL DEFAULT '',
                    source_kind TEXT NOT NULL,
                    lang TEXT NOT NULL,
                    model_name TEXT NOT NULL DEFAULT '',
                    chapter_count INTEGER NOT NULL DEFAULT 0,
                    compressed_bytes INTEGER NOT NULL DEFAULT 0,
                    payload_zlib BLOB NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_video_chapters_media ON video_chapters(media_key)"
            )
            conn.commit()

    @staticmethod
    def _build_key(media_key: str, source_kind: str, lang: str) -> str:
        return f"{media_key}|{source_kind}|{lang}"

    @staticmethod
    def _row_to_variant(row: tuple[Any, ...]) -> dict[str, Any]:
        source_kind, lang, model_name, chapter_count, compressed_bytes, updated_at, media_title = row
        return {
            "source_kind": str(source_kind or "ai_summary"),
            "lang": str(lang or "ko"),
            "model_name": str(model_name or ""),
            "chapter_count": int(chapter_count or 0),
            "compressed_bytes": int(compressed_bytes or 0),
            "updated_at": str(updated_at or ""),
            "media_title": str(media_title or ""),
        }

    @staticmethod
    def _decode_track(row: tuple[Any, ...]) -> Optional[dict[str, Any]]:
        (
            media_key,
            media_title,
            source_kind,
            lang,
            model_name,
            chapter_count,
            compressed_bytes,
            payload_blob,
            updated_at,
        ) = row
        try:
            payload = json.loads(zlib.decompress(bytes(payload_blob)).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        raw_chapters = payload.get("chapters") or []
        chapters = [
            {**ch, "source": str(source_kind or "ai_summary")}
            for ch in raw_chapters
            if isinstance(ch, dict)
        ]
        return {
            "media_key": str(media_key),
            "media_title": str(media_title or ""),
            "source_kind": str(source_kind),
            "lang": str(lang),
            "model_name": str(model_name or ""),
            "chapter_count": int(chapter_count or len(chapters)),
            "compressed_bytes": int(compressed_bytes or len(payload_blob)),
            "updated_at": str(updated_at or ""),
            "origin_sig": str(payload.get("origin_sig") or ""),
            "chapters": chapters,
        }

    def put(
        self,
        media_identity: str,
        *,
        source_kind: str,
        lang: str,
        chapters: Sequence[dict[str, Any]],
        media_title: str = "",
        model_name: str = "",
        origin_sig: str = "",
        video_id: str = "",
    ) -> Optional[dict[str, Any]]:
        """지정한 영상·출처·언어 조합으로 챕터 목록을 영구 저장합니다."""
        media_key = canonical_chapter_media_key(media_identity, video_id=video_id)
        if not media_key:
            return None
        clean_chapters = sanitize_chapter_items(chapters)
        if not clean_chapters:
            return None

        norm_src = normalize_chapter_source_kind(source_kind)
        norm_lang = normalize_chapter_lang(lang, default="ko")
        chapter_key = self._build_key(media_key, norm_src, norm_lang)
        payload = {
            "chapters": clean_chapters,
            "origin_sig": str(origin_sig or ""),
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        compressed = zlib.compress(encoded, level=6)
        now_iso = datetime.now(timezone.utc).isoformat()
        comp_len = len(compressed)

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO video_chapters (
                    chapter_key, media_key, media_title, source_kind, lang,
                    model_name, chapter_count, compressed_bytes, payload_zlib, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chapter_key,
                    media_key,
                    str(media_title or "").strip(),
                    norm_src,
                    norm_lang,
                    str(model_name or "").strip(),
                    len(clean_chapters),
                    comp_len,
                    sqlite3.Binary(compressed),
                    now_iso,
                ),
            )
            conn.commit()

        return {
            "media_key": media_key,
            "media_title": str(media_title or "").strip(),
            "source_kind": norm_src,
            "lang": norm_lang,
            "model_name": str(model_name or "").strip(),
            "chapter_count": len(clean_chapters),
            "compressed_bytes": comp_len,
            "updated_at": now_iso,
            "origin_sig": str(origin_sig or ""),
            "chapters": [{**ch, "source": norm_src} for ch in clean_chapters],
        }

    def get(
        self,
        media_identity: str,
        *,
        source_kind: str,
        lang: str,
        video_id: str = "",
    ) -> Optional[dict[str, Any]]:
        """특정 영상·출처·언어에 해당하는 저장된 챕터 트랙을 반환합니다."""
        media_key = canonical_chapter_media_key(media_identity, video_id=video_id)
        if not media_key:
            return None
        norm_src = normalize_chapter_source_kind(source_kind)
        norm_lang = normalize_chapter_lang(lang, default="ko")
        chapter_key = self._build_key(media_key, norm_src, norm_lang)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT media_key, media_title, source_kind, lang, model_name,
                       chapter_count, compressed_bytes, payload_zlib, updated_at
                FROM video_chapters
                WHERE chapter_key = ?
                """,
                (chapter_key,),
            ).fetchone()
        return self._decode_track(row) if row else None

    def get_best_track(
        self,
        media_identity: str,
        *,
        target_lang: str = "ko",
        source_kind: str = "",
        prefer_official: bool = False,
        video_id: str = "",
    ) -> Optional[dict[str, Any]]:
        """요청 조건(언어·출처 우선순위)에 가장 잘 맞는 저장된 챕터 트랙을 반환합니다."""
        media_key = canonical_chapter_media_key(media_identity, video_id=video_id)
        if not media_key:
            return None
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT media_key, media_title, source_kind, lang, model_name,
                       chapter_count, compressed_bytes, payload_zlib, updated_at
                FROM video_chapters
                WHERE media_key = ?
                ORDER BY updated_at DESC
                """,
                (media_key,),
            ).fetchall()
        if not rows:
            return None

        tracks = [t for t in (self._decode_track(r) for r in rows) if t is not None]
        if not tracks:
            return None

        norm_lang = normalize_chapter_lang(target_lang, default="ko")
        req_src = normalize_chapter_source_kind(source_kind) if source_kind else ""
        if req_src:
            for tr in tracks:
                if tr["source_kind"] == req_src and tr["lang"] == norm_lang:
                    return tr
            for tr in tracks:
                if tr["source_kind"] == req_src:
                    return tr
            return None

        priority_order = (
            ("official", "ai_summary", "extractive_summary")
            if prefer_official
            else ("ai_summary", "official", "extractive_summary")
        )
        for sk in priority_order:
            for tr in tracks:
                if tr["source_kind"] == sk and tr["lang"] == norm_lang:
                    return tr
        for sk in priority_order:
            for tr in tracks:
                if tr["source_kind"] == sk:
                    return tr
        return tracks[0]

    def list_variants(
        self,
        media_identity: str,
        *,
        video_id: str = "",
    ) -> list[dict[str, Any]]:
        """해당 영상에 저장된 모든 `(source_kind, lang)` 챕터 버전 메타 목록을 반환합니다."""
        media_key = canonical_chapter_media_key(media_identity, video_id=video_id)
        if not media_key:
            return []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT source_kind, lang, model_name, chapter_count,
                       compressed_bytes, updated_at, media_title
                FROM video_chapters
                WHERE media_key = ?
                ORDER BY
                    CASE source_kind
                        WHEN 'official' THEN 0
                        WHEN 'ai_summary' THEN 1
                        ELSE 2
                    END,
                    updated_at DESC
                """,
                (media_key,),
            ).fetchall()
        return [self._row_to_variant(r) for r in rows]

    def list_media_variants_map(self, media_identities: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
        """여러 영상 경로/URL에 대한 저장된 챕터 버전 목록을 한 번에 조회합니다."""
        key_to_originals: dict[str, list[str]] = {}
        for raw in media_identities or ():
            mk = canonical_chapter_media_key(str(raw or ""))
            if not mk:
                continue
            key_to_originals.setdefault(mk, []).append(str(raw))
        if not key_to_originals:
            return {}

        placeholders = ",".join("?" for _ in key_to_originals)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT media_key, source_kind, lang, model_name, chapter_count,
                       compressed_bytes, updated_at, media_title
                FROM video_chapters
                WHERE media_key IN ({placeholders})
                ORDER BY updated_at DESC
                """,
                tuple(key_to_originals.keys()),
            ).fetchall()

        by_key: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            mk = str(row[0])
            by_key.setdefault(mk, []).append(self._row_to_variant(row[1:]))
        return {
            orig: by_key[mk]
            for mk, originals in key_to_originals.items()
            if mk in by_key
            for orig in originals
        }

    def delete(
        self,
        media_identity: str,
        *,
        source_kind: str = "",
        lang: str = "",
        video_id: str = "",
    ) -> int:
        """특정 `(source_kind, lang)` 트랙 또는 영상 전체 챕터를 삭제합니다."""
        media_key = canonical_chapter_media_key(media_identity, video_id=video_id)
        if not media_key:
            return 0
        with self._lock, self._connect() as conn:
            if source_kind and lang:
                cur = conn.execute(
                    "DELETE FROM video_chapters WHERE chapter_key = ?",
                    (
                        self._build_key(
                            media_key,
                            normalize_chapter_source_kind(source_kind),
                            normalize_chapter_lang(lang),
                        ),
                    ),
                )
            elif source_kind:
                cur = conn.execute(
                    "DELETE FROM video_chapters WHERE media_key = ? AND source_kind = ?",
                    (media_key, normalize_chapter_source_kind(source_kind)),
                )
            elif lang:
                cur = conn.execute(
                    "DELETE FROM video_chapters WHERE media_key = ? AND lang = ?",
                    (media_key, normalize_chapter_lang(lang)),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM video_chapters WHERE media_key = ?",
                    (media_key,),
                )
            conn.commit()
            return int(cur.rowcount or 0)

    def clear_all(self) -> int:
        """저장된 모든 챕터 캐시를 초기화합니다."""
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM video_chapters")
            conn.commit()
            return int(cur.rowcount or 0)

    def get_stats(self) -> dict[str, Any]:
        """저장된 챕터 트랙 건수·고유 영상 수·DB 크기를 반환합니다."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*), COUNT(DISTINCT media_key), COALESCE(SUM(compressed_bytes), 0)
                FROM video_chapters
                """
            ).fetchone()
        try:
            db_bytes = int(self._db_path.stat().st_size) if self._db_path.is_file() else 0
        except OSError:
            db_bytes = 0
        return {
            "count": int(row[0] or 0) if row else 0,
            "media_count": int(row[1] or 0) if row else 0,
            "compressed_bytes": int(row[2] or 0) if row else 0,
            "db_bytes": db_bytes,
        }
