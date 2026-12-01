"""구독 채널 최신 영상 일괄 조회 서비스 (공식 Atom RSS 병렬 수집 + Data API 메타데이터 배치 보강)."""

from __future__ import annotations

import asyncio
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any

import httpx

logger = logging.getLogger(__name__)

YOUTUBE_FEED_URL = "https://www.youtube.com/feeds/videos.xml"
YOUTUBE_VIDEOS_API_URL = "https://www.googleapis.com/youtube/v3/videos"

CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
ISO_DURATION_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")

RSS_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}

MAX_FEED_CHANNELS = 50
MAX_RSS_CONCURRENCY = 10
RSS_TIMEOUT_SEC = 5.0
VIDEOS_API_TIMEOUT_SEC = 6.0
MAX_VIDEOS_PER_API_BATCH = 50
MAX_ENRICHED_VIDEOS = 100
FEED_CACHE_TTL_SEC = 300.0
FEED_REFRESH_COOLDOWN_SEC = 60.0
FEED_CACHE_MAX_ENTRIES = 16


def normalize_channel_id(raw: str) -> str | None:
    """`channel/UC...` 또는 `UC...` 형식을 검증하고 순수 채널 ID를 반환한다."""
    value = str(raw or "").strip()
    if value.startswith("channel/"):
        value = value[len("channel/"):]
    return value if CHANNEL_ID_RE.fullmatch(value) else None


def parse_iso8601_duration(value: str | None) -> int | None:
    """YouTube ISO-8601 길이 문자열(예: `PT13M39S`)을 초 단위 정수로 변환한다."""
    if not value:
        return None
    match = ISO_DURATION_RE.fullmatch(str(value).strip())
    if not match:
        return None
    hours, minutes, seconds = (int(part) if part else 0 for part in match.groups())
    total = hours * 3600 + minutes * 60 + seconds
    return total if total > 0 else None


def pick_localized_title(localizations: dict[str, Any] | None, preferred_lang: str | None) -> str | None:
    """YouTube `localizations` 맵에서 선호 언어(`ko`, `en` 등)에 맞는 공식 번역 제목을 선택한다."""
    if not isinstance(localizations, dict) or not preferred_lang:
        return None
    target = str(preferred_lang).strip().lower()
    if not target:
        return None
    base = target.split("-")[0]
    normalized_map = {
        str(k).strip().lower(): v
        for k, v in localizations.items()
        if isinstance(v, dict) and str(v.get("title") or "").strip()
    }
    for candidate in (target, base):
        if candidate in normalized_map:
            return str(normalized_map[candidate]["title"]).strip()
    for key, val in normalized_map.items():
        if key.split("-")[0] == base:
            return str(val["title"]).strip()
    return None


def _parse_published_ts(value: str | None) -> float:
    """ISO-8601 게시 시각을 정렬용 Unix 타임스탬프로 변환한다."""
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def parse_channel_rss(xml_bytes: bytes, channel_id: str) -> list[dict[str, Any]]:
    """단일 채널의 YouTube Atom RSS XML을 파싱해 영상 메타데이터 목록으로 변환한다."""
    root = ET.fromstring(xml_bytes)
    channel_key = f"channel/{channel_id}"
    entries: list[dict[str, Any]] = []
    for entry in root.findall("atom:entry", RSS_NS):
        video_id = (entry.findtext("yt:videoId", namespaces=RSS_NS) or "").strip()
        if not VIDEO_ID_RE.fullmatch(video_id):
            continue
        link_el = entry.find("atom:link[@rel='alternate']", RSS_NS)
        if link_el is None:
            link_el = entry.find("atom:link", RSS_NS)
        href = (link_el.attrib.get("href") or "") if link_el is not None else ""
        video_type = "shorts" if "/shorts/" in href else "videos"
        title = (entry.findtext("atom:title", namespaces=RSS_NS) or "").strip() or video_id
        published_at = (entry.findtext("atom:published", namespaces=RSS_NS) or "").strip() or None
        stats_el = entry.find("media:group/media:community/media:statistics", RSS_NS)
        view_count: int | None = None
        if stats_el is not None:
            raw_views = stats_el.attrib.get("views", "")
            if raw_views.isdigit():
                view_count = int(raw_views)
        entries.append(
            {
                "id": video_id,
                "channel_key": channel_key,
                "type": video_type,
                "title": title,
                "duration": None,
                "view_count": view_count,
                "published_at": published_at,
            }
        )
    return entries


async def _fetch_single_channel_rss(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    channel_id: str,
) -> tuple[str, list[dict[str, Any]], bool]:
    """세마포어 제한 내에서 단일 채널의 RSS 피드를 비동기 조회한다."""
    async with semaphore:
        try:
            response = await client.get(
                YOUTUBE_FEED_URL,
                params={"channel_id": channel_id},
                timeout=RSS_TIMEOUT_SEC,
            )
            response.raise_for_status()
            return channel_id, parse_channel_rss(response.content, channel_id), True
        except (httpx.HTTPError, ET.ParseError, ValueError):
            return channel_id, [], False


async def _enrich_videos_metadata(
    client: httpx.AsyncClient,
    video_ids: list[str],
    access_token: str,
    preferred_lang: str = "",
) -> dict[str, dict[str, Any]]:
    """YouTube Data API `videos.list` 배치 호출(최대 50개/회)로 길이·조회수·다국어 제목을 일괄 보강한다."""
    enriched: dict[str, dict[str, Any]] = {}
    headers = {"Authorization": f"Bearer {access_token}"}
    targets = video_ids[:MAX_ENRICHED_VIDEOS]
    for start in range(0, len(targets), MAX_VIDEOS_PER_API_BATCH):
        chunk = targets[start : start + MAX_VIDEOS_PER_API_BATCH]
        if not chunk:
            continue
        try:
            response = await client.get(
                YOUTUBE_VIDEOS_API_URL,
                params={
                    "part": "contentDetails,statistics,snippet,localizations",
                    "id": ",".join(chunk),
                },
                headers=headers,
                timeout=VIDEOS_API_TIMEOUT_SEC,
            )
            if not response.is_success:
                logger.debug("videos.list batch enrichment skipped: status=%s", response.status_code)
                continue
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            logger.debug("videos.list batch enrichment failed", exc_info=True)
            continue
        for item in payload.get("items") or []:
            vid = str(item.get("id") or "")
            if not VIDEO_ID_RE.fullmatch(vid):
                continue
            content_details = item.get("contentDetails") or {}
            statistics = item.get("statistics") or {}
            snippet = item.get("snippet") or {}
            raw_views = statistics.get("viewCount")
            view_count = int(raw_views) if isinstance(raw_views, str) and raw_views.isdigit() else None
            enriched[vid] = {
                "duration": parse_iso8601_duration(content_details.get("duration")),
                "view_count": view_count,
                "published_at": snippet.get("publishedAt"),
                "localized_title": pick_localized_title(item.get("localizations"), preferred_lang),
            }
    return enriched


class YoutubeSubscriptionFeedService:
    """구독 채널 피드 일괄 조회 및 TTL 인메모리 캐시 관리 서비스."""

    def __init__(self) -> None:
        self._cache: dict[tuple[tuple[str, ...], str], tuple[float, dict[str, Any]]] = {}

    def clear_cache(self) -> None:
        """계정 연결/해제 시 구독 피드 캐시를 비운다."""
        self._cache.clear()

    async def fetch_feed(
        self,
        client: httpx.AsyncClient,
        channel_ids: list[str],
        access_token: str | None = None,
        refresh: bool = False,
        preferred_lang: str = "",
    ) -> dict[str, Any]:
        """여러 구독 채널의 최신 업로드를 병렬 RSS + 배치 API로 한 번에 조회한다."""
        normalized: list[str] = []
        seen: set[str] = set()
        for raw_id in channel_ids:
            cid = normalize_channel_id(raw_id)
            if cid and cid not in seen:
                seen.add(cid)
                normalized.append(cid)
                if len(normalized) >= MAX_FEED_CHANNELS:
                    break

        if not normalized:
            return {
                "entries": [],
                "channels_checked": 0,
                "failed_channels": 0,
                "failed_channel_keys": [],
                "cached": False,
            }

        pref_lang = str(preferred_lang or "").strip().lower()
        cache_key = (tuple(sorted(normalized)), pref_lang)
        cached = self._cache.get(cache_key)
        ttl = FEED_REFRESH_COOLDOWN_SEC if refresh else FEED_CACHE_TTL_SEC
        if cached and time.monotonic() - cached[0] < ttl:
            return {**cached[1], "cached": True}

        semaphore = asyncio.Semaphore(MAX_RSS_CONCURRENCY)
        results = await asyncio.gather(
            *(_fetch_single_channel_rss(client, semaphore, cid) for cid in normalized)
        )

        entries: list[dict[str, Any]] = []
        failed_channel_keys: list[str] = []
        for cid, channel_entries, ok in results:
            if not ok:
                failed_channel_keys.append(f"channel/{cid}")
            else:
                entries.extend(channel_entries)

        entries.sort(key=lambda item: _parse_published_ts(item.get("published_at")), reverse=True)

        if access_token and entries:
            unique_ids = list(dict.fromkeys(item["id"] for item in entries))
            metadata_map = await _enrich_videos_metadata(client, unique_ids, access_token, preferred_lang=pref_lang)
            for item in entries:
                extra = metadata_map.get(item["id"])
                if not extra:
                    continue
                if extra.get("duration") is not None:
                    item["duration"] = extra["duration"]
                if extra.get("view_count") is not None:
                    item["view_count"] = extra["view_count"]
                if extra.get("published_at"):
                    item["published_at"] = extra["published_at"]
                if extra.get("localized_title"):
                    item["original_title"] = item["title"]
                    item["title"] = extra["localized_title"]

        result = {
            "entries": entries,
            "channels_checked": len(normalized),
            "failed_channels": len(failed_channel_keys),
            "failed_channel_keys": failed_channel_keys,
            "cached": False,
        }

        if len(failed_channel_keys) < len(normalized):
            if len(self._cache) >= FEED_CACHE_MAX_ENTRIES:
                self._cache.pop(next(iter(self._cache)))
            self._cache[cache_key] = (time.monotonic(), result)

        return result


subscription_feed_service = YoutubeSubscriptionFeedService()
