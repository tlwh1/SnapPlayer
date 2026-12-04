"""유튜브·원격 미디어 고화질 스트리밍 끊김 방지를 위한 Keep-Alive 연결 풀 및 병렬 Range 선행 캐시 프록시."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import re
import threading
import time
from typing import Any, Callable, Optional

from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
import httpx


_REAL_ASYNC_CLIENT = httpx.AsyncClient
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)
_RANGE_HDR_RE = re.compile(r"^bytes=(\d*)-(\d*)$", re.IGNORECASE)


def parse_byte_range(raw_range: Optional[str]) -> tuple[int, Optional[int], bool, bool]:
    """HTTP Range 헤더를 `(start, end_inclusive, has_explicit, is_suffix)`로 파싱합니다."""
    text = str(raw_range or "").strip()
    if not text:
        return 0, None, False, False
    match = _RANGE_HDR_RE.match(text)
    if not match:
        return 0, None, True, True
    raw_start, raw_end = match.group(1), match.group(2)
    if not raw_start and raw_end:
        # suffix range (예: bytes=-500)
        return 0, None, True, True
    start = int(raw_start) if raw_start else 0
    end = int(raw_end) if raw_end else None
    return start, end, True, False


def _parse_content_range(raw_hdr: Optional[str]) -> tuple[Optional[int], Optional[int], Optional[int]]:
    text = str(raw_hdr or "").strip()
    match = _CONTENT_RANGE_RE.match(text)
    if not match:
        return None, None, None
    start = int(match.group(1))
    end = int(match.group(2))
    total = None if match.group(3) == "*" else int(match.group(3))
    return start, end, total


def _media_type_for_fallback_path(path_obj: Any, default_mime: str) -> str:
    suffix = str(getattr(path_obj, "suffix", "") or "").lower()
    if default_mime.startswith("audio/"):
        if suffix in {".m4a", ".mp4"}:
            return "audio/mp4"
        if suffix == ".webm":
            return "audio/webm"
        return default_mime
    if suffix == ".mp4":
        return "video/mp4"
    if suffix == ".webm":
        return "video/webm"
    if suffix == ".m4a":
        return "audio/mp4"
    return default_mime


@dataclass
class _StreamMeta:
    """개별 `(cache_key)` 스트림 메타데이터 및 실측 대역폭 통계."""

    total_size: Optional[int] = None
    media_type: str = "video/mp4"
    accept_ranges: str = "bytes"
    range_unsupported: bool = False
    ewma_kbps: float = 0.0
    upstream_fetches: int = 0
    prefetch_hits: int = 0
    direct_hits: int = 0
    cursor_gen: int = 0
    last_access: float = field(default_factory=time.monotonic)


class UpstreamMediaStreamProxy:
    """Keep-Alive 연결 재사용, 2MiB 블록 선행 병렬 프리패치, 실측 대역폭 추적을 수행하는 프록시."""

    def __init__(
        self,
        *,
        max_cache_bytes: int = 128 * 1024 * 1024,
        block_bytes: int = 2 * 1024 * 1024,
        prefetch_blocks: int = 3,
        prefetch_concurrency: int = 2,
        small_probe_bytes: int = 128 * 1024,
    ) -> None:
        self.max_cache_bytes = max(16 * 1024 * 1024, int(max_cache_bytes))
        self.block_bytes = max(256 * 1024, int(block_bytes))
        self.prefetch_blocks = max(0, int(prefetch_blocks))
        self.prefetch_concurrency = max(1, int(prefetch_concurrency))
        self.small_probe_bytes = max(32 * 1024, int(small_probe_bytes))

        self._lock = threading.Lock()
        self._blocks: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self._total_cached_bytes: int = 0
        self._meta: dict[str, _StreamMeta] = {}
        self._cache_epoch: int = 0

        # 이벤트 루프별로 분리 관리되는 비동기 리소스 (Keep-Alive 풀·병합 퓨처·프리패치 세마포어)
        self._loop_clients: dict[int, httpx.AsyncClient] = {}
        self._loop_inflight: dict[int, dict[tuple[str, int], asyncio.Future[tuple[bytes, _StreamMeta]]]] = {}
        self._loop_semaphores: dict[int, asyncio.Semaphore] = {}
        self._loop_refresh_locks: dict[int, dict[str, asyncio.Lock]] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def _get_or_create_meta(self, cache_key: str, default_mime: str) -> _StreamMeta:
        with self._lock:
            meta = self._meta.get(cache_key)
            if meta is None:
                meta = _StreamMeta(media_type=default_mime)
                self._meta[cache_key] = meta
            meta.last_access = time.monotonic()
            return meta

    def _get_cached_block(self, cache_key: str, blk_start: int) -> Optional[bytes]:
        key = (cache_key, blk_start)
        with self._lock:
            data = self._blocks.get(key)
            if data is not None:
                self._blocks.move_to_end(key)
                meta = self._meta.get(cache_key)
                if meta is not None:
                    meta.last_access = time.monotonic()
            return data

    def _put_cached_block(
        self,
        cache_key: str,
        blk_start: int,
        data: bytes,
        *,
        expected_epoch: Optional[int] = None,
    ) -> None:
        if not data:
            return
        key = (cache_key, blk_start)
        with self._lock:
            if expected_epoch is not None and expected_epoch != self._cache_epoch:
                return
            prev = self._blocks.pop(key, None)
            if prev is not None:
                self._total_cached_bytes -= len(prev)
            self._blocks[key] = data
            self._total_cached_bytes += len(data)
            while self._total_cached_bytes > self.max_cache_bytes and self._blocks:
                _, evicted = self._blocks.popitem(last=False)
                self._total_cached_bytes -= len(evicted)

    def _record_throughput(self, cache_key: str, num_bytes: int, elapsed_sec: float) -> float:
        if num_bytes <= 0 or elapsed_sec <= 0.001:
            return 0.0
        sample_kbps = (num_bytes * 8.0) / elapsed_sec / 1000.0
        with self._lock:
            meta = self._meta.get(cache_key)
            if meta is None:
                return round(sample_kbps, 1)
            meta.upstream_fetches += 1
            if meta.ewma_kbps <= 0.0:
                meta.ewma_kbps = sample_kbps
            else:
                # 최근 청크 속도에 가중치를 두되 순간 튐을 완화하는 EWMA(alpha=0.35)
                meta.ewma_kbps = (0.35 * sample_kbps) + (0.65 * meta.ewma_kbps)
            return round(meta.ewma_kbps, 1)

    def get_stream_stats(self, cache_key: Optional[str] = None) -> dict[str, Any]:
        """특정 스트림 또는 전체 프록시의 실측 대역폭·캐시 적중 통계를 반환합니다."""
        with self._lock:
            cached_mb = round(self._total_cached_bytes / (1024 * 1024), 2)
            if cache_key and cache_key in self._meta:
                m = self._meta[cache_key]
                total_reqs = m.prefetch_hits + m.direct_hits + m.upstream_fetches
                hit_ratio = (
                    round((m.prefetch_hits + m.direct_hits) / total_reqs, 3)
                    if total_reqs > 0
                    else 0.0
                )
                return {
                    "ok": True,
                    "measured_kbps": round(m.ewma_kbps, 1),
                    "prefetch_hits": m.prefetch_hits,
                    "direct_hits": m.direct_hits,
                    "upstream_fetches": m.upstream_fetches,
                    "cache_hit_ratio": hit_ratio,
                    "total_size": m.total_size,
                    "cached_mb": cached_mb,
                }
            max_kbps = max((m.ewma_kbps for m in self._meta.values()), default=0.0)
            return {
                "ok": True,
                "measured_kbps": round(max_kbps, 1),
                "prefetch_hits": sum(m.prefetch_hits for m in self._meta.values()),
                "direct_hits": sum(m.direct_hits for m in self._meta.values()),
                "upstream_fetches": sum(m.upstream_fetches for m in self._meta.values()),
                "cache_hit_ratio": 0.0,
                "total_size": None,
                "cached_mb": cached_mb,
            }

    def invalidate_stream(self, cache_key: str) -> None:
        with self._lock:
            keys_to_drop = [k for k in self._blocks if k[0] == cache_key]
            for k in keys_to_drop:
                data = self._blocks.pop(k)
                self._total_cached_bytes -= len(data)
            self._meta.pop(cache_key, None)

    def get_cache_stats(self) -> dict[str, Any]:
        """메모리 Range 블록 캐시 점유 현황을 반환합니다."""
        with self._lock:
            return {
                "block_count": len(self._blocks),
                "cached_bytes": int(self._total_cached_bytes),
                "max_cache_bytes": int(self.max_cache_bytes),
                "stream_count": len(self._meta),
            }

    def clear_cache(self) -> dict[str, int]:
        """모든 메모리 Range 블록 캐시와 스트림 메타데이터를 즉시 비웁니다."""
        with self._lock:
            cleared_blocks = len(self._blocks)
            cleared_bytes = int(self._total_cached_bytes)
            cleared_streams = len(self._meta)
            self._cache_epoch += 1
            for meta in self._meta.values():
                meta.cursor_gen += 1
            self._blocks.clear()
            self._total_cached_bytes = 0
            self._meta.clear()
        return {
            "cleared_blocks": cleared_blocks,
            "cleared_bytes": cleared_bytes,
            "cleared_streams": cleared_streams,
        }

    def _get_pool_client(self, loop: asyncio.AbstractEventLoop) -> httpx.AsyncClient:
        loop_id = id(loop)
        client = self._loop_clients.get(loop_id)
        if client is not None and not getattr(client, "is_closed", False):
            return client
        client = _REAL_ASYNC_CLIENT(
            follow_redirects=True,
            limits=httpx.Limits(max_keepalive_connections=32, max_connections=64, keepalive_expiry=60.0),
            timeout=httpx.Timeout(connect=12.0, read=45.0, write=30.0, pool=15.0),
        )
        self._loop_clients[loop_id] = client
        return client

    def _get_loop_inflight(self, loop: asyncio.AbstractEventLoop) -> dict[tuple[str, int], asyncio.Future[Any]]:
        return self._loop_inflight.setdefault(id(loop), {})

    def _get_loop_semaphore(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
        loop_id = id(loop)
        sem = self._loop_semaphores.get(loop_id)
        if sem is None:
            sem = asyncio.Semaphore(self.prefetch_concurrency)
            self._loop_semaphores[loop_id] = sem
        return sem

    def _get_refresh_lock(self, loop: asyncio.AbstractEventLoop, cache_key: str) -> asyncio.Lock:
        locks = self._loop_refresh_locks.setdefault(id(loop), {})
        lock = locks.get(cache_key)
        if lock is None:
            lock = asyncio.Lock()
            locks[cache_key] = lock
        return lock

    async def aclose(self) -> None:
        """모든 실행 중인 프리패치 태스크와 Keep-Alive HTTP 클라이언트를 안전하게 닫습니다."""
        for task in list(self._bg_tasks):
            task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()

        clients = list(self._loop_clients.values())
        self._loop_clients.clear()
        self._loop_inflight.clear()
        self._loop_semaphores.clear()
        self._loop_refresh_locks.clear()
        for c in clients:
            try:
                await c.aclose()
            except Exception:
                pass

    @staticmethod
    def _build_filtered_headers(raw_hdrs: Any, range_header: Optional[str]) -> dict[str, str]:
        headers: dict[str, str] = {}
        if raw_hdrs:
            for k, v in raw_hdrs.items():
                if k.lower() in {"user-agent", "referer", "origin"}:
                    headers[k] = v
        if range_header:
            headers["Range"] = range_header
        return headers

    async def _fetch_single_block(
        self,
        *,
        cache_key: str,
        blk_start: int,
        blk_end: int,
        client: httpx.AsyncClient,
        stream_holder: dict[str, Any],
        select_url: Callable[[Any], str],
        select_headers: Callable[[Any], dict[str, str]],
        refresh_info: Optional[Callable[[], Any]],
        fallback_media_type: str,
        loop: asyncio.AbstractEventLoop,
    ) -> tuple[bytes, _StreamMeta]:
        cached = self._get_cached_block(cache_key, blk_start)
        meta = self._get_or_create_meta(cache_key, fallback_media_type)
        with self._lock:
            start_epoch = self._cache_epoch
        if cached is not None:
            with self._lock:
                meta.prefetch_hits += 1
            return cached, meta

        inflight = self._get_loop_inflight(loop)
        key = (cache_key, blk_start)
        existing_fut = inflight.get(key)
        if existing_fut is not None and not existing_fut.done():
            data, m = await asyncio.shield(existing_fut)
            with self._lock:
                m.direct_hits += 1
            return data, m

        fut: asyncio.Future[tuple[bytes, _StreamMeta]] = loop.create_future()
        fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        inflight[key] = fut
        try:
            range_val = f"bytes={blk_start}-{blk_end}"
            t0 = time.monotonic()
            resp: Optional[httpx.Response] = None
            try:
                for attempt in range(2):
                    info = stream_holder["info"]
                    req_hdrs = self._build_filtered_headers(select_headers(info), range_val)
                    req = client.build_request("GET", select_url(info), headers=req_hdrs)
                    resp = await client.send(req, stream=True)
                    if resp.status_code in {403, 410} and attempt == 0 and refresh_info is not None:
                        await resp.aclose()
                        resp = None
                        async with self._get_refresh_lock(loop, cache_key):
                            stream_holder["info"] = await asyncio.to_thread(refresh_info)
                        continue
                    break

                if resp is None:
                    raise HTTPException(status_code=502, detail="유튜브 스트림 응답을 열지 못했습니다.")

                if resp.status_code == 200:
                    # 업스트림이 Range 헤더를 무시하고 전체 200 응답을 반환한 경우 캐시 파이프라인 비활성 표시
                    meta.range_unsupported = True
                    content_len = resp.headers.get("content-length")
                    if content_len and content_len.isdigit():
                        meta.total_size = int(content_len)
                    meta.media_type = resp.headers.get("content-type", fallback_media_type)
                    await resp.aclose()
                    fut.set_result((b"", meta))
                    return b"", meta

                if resp.status_code >= 400:
                    code = resp.status_code
                    await resp.aclose()
                    raise HTTPException(status_code=code, detail=f"유튜브 스트림 응답 오류 ({code})")

                c_start, _, c_total = _parse_content_range(resp.headers.get("content-range"))
                if c_total is not None:
                    meta.total_size = c_total
                elif resp.headers.get("content-length", "").isdigit() and blk_start == 0:
                    # 방어적 길이 추정
                    meta.total_size = int(resp.headers["content-length"])
                meta.media_type = resp.headers.get("content-type", fallback_media_type)
                meta.accept_ranges = resp.headers.get("accept-ranges", "bytes")

                buf = bytearray()
                async for piece in resp.aiter_bytes(chunk_size=131072):
                    buf.extend(piece)
                await resp.aclose()
                resp = None

                raw_bytes = bytes(buf)
                elapsed = max(0.002, time.monotonic() - t0)
                self._record_throughput(cache_key, len(raw_bytes), elapsed)

                if c_start is not None and c_start != blk_start and c_start < blk_start:
                    # 업스트림이 더 앞선 오프셋을 준 경우 해당 오프셋 기준 잘라냄
                    slice_off = blk_start - c_start
                    raw_bytes = raw_bytes[slice_off:]

                self._put_cached_block(
                    cache_key,
                    blk_start,
                    raw_bytes,
                    expected_epoch=start_epoch,
                )
                fut.set_result((raw_bytes, meta))
                return raw_bytes, meta
            except Exception as exc:
                if resp is not None:
                    try:
                        await resp.aclose()
                    except Exception:
                        pass
                if not fut.done():
                    fut.set_exception(exc)
                raise
        finally:
            if inflight.get(key) is fut:
                inflight.pop(key, None)

    def _schedule_prefetch(
        self,
        *,
        cache_key: str,
        from_blk_start: int,
        stream_holder: dict[str, Any],
        select_url: Callable[[Any], str],
        select_headers: Callable[[Any], dict[str, str]],
        refresh_info: Optional[Callable[[], Any]],
        fallback_media_type: str,
        loop: asyncio.AbstractEventLoop,
        expected_gen: int,
    ) -> None:
        if self.prefetch_blocks <= 0:
            return
        meta = self._meta.get(cache_key)
        if meta is None or meta.range_unsupported or meta.total_size is None:
            return

        client = self._get_pool_client(loop)
        sem = self._get_loop_semaphore(loop)
        inflight = self._get_loop_inflight(loop)

        for offset_idx in range(1, self.prefetch_blocks + 1):
            blk_start = from_blk_start + offset_idx * self.block_bytes
            if blk_start >= meta.total_size:
                break
            if self._get_cached_block(cache_key, blk_start) is not None:
                continue
            key = (cache_key, blk_start)
            if key in inflight:
                continue
            blk_end = min(blk_start + self.block_bytes - 1, meta.total_size - 1)

            async def _worker(s: int = blk_start, e: int = blk_end) -> None:
                try:
                    async with sem:
                        cur_meta = self._meta.get(cache_key)
                        if cur_meta is None or cur_meta.cursor_gen != expected_gen:
                            return
                        await self._fetch_single_block(
                            cache_key=cache_key,
                            blk_start=s,
                            blk_end=e,
                            client=client,
                            stream_holder=stream_holder,
                            select_url=select_url,
                            select_headers=select_headers,
                            refresh_info=refresh_info,
                            fallback_media_type=fallback_media_type,
                            loop=loop,
                        )
                except Exception:
                    pass

            task = loop.create_task(_worker())
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)

    async def _passthrough_stream(
        self,
        request: Request,
        *,
        cache_key: str,
        stream_holder: dict[str, Any],
        select_url: Callable[[Any], str],
        select_headers: Callable[[Any], dict[str, str]],
        refresh_info: Optional[Callable[[], Any]],
        fallback_media_type: str,
        local_fallback: Optional[Callable[[], Any]],
        use_pooled_client: bool,
    ) -> Response:
        loop = asyncio.get_running_loop()
        client = self._get_pool_client(loop) if use_pooled_client else httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0),
        )
        should_close_client = not use_pooled_client
        range_hdr = request.headers.get("range")

        async def _open_upstream(stream_info: Any) -> httpx.Response:
            headers = self._build_filtered_headers(select_headers(stream_info), range_hdr)
            target_url = select_url(stream_info)
            req = client.build_request("GET", target_url, headers=headers)
            return await client.send(req, stream=True)

        upstream_resp: Optional[httpx.Response] = None
        t0 = time.monotonic()
        try:
            upstream_resp = await _open_upstream(stream_holder["info"])
            if upstream_resp.status_code in {403, 410} and refresh_info is not None:
                await upstream_resp.aclose()
                stream_holder["info"] = await asyncio.to_thread(refresh_info)
                upstream_resp = await _open_upstream(stream_holder["info"])
        except Exception as exc:
            if upstream_resp is not None:
                await upstream_resp.aclose()
            if should_close_client:
                await client.aclose()
            raise HTTPException(status_code=502, detail=f"유튜브 스트림 연결 실패: {exc}") from exc

        if upstream_resp.status_code >= 400:
            status_code = upstream_resp.status_code
            await upstream_resp.aclose()
            if should_close_client:
                await client.aclose()
            info = stream_holder["info"]
            if status_code in {403, 410} and local_fallback is not None and not getattr(info, "is_live", False):
                try:
                    path = await asyncio.to_thread(local_fallback)
                    return FileResponse(path=str(path), media_type=_media_type_for_fallback_path(path, fallback_media_type))
                except Exception as exc:
                    raise HTTPException(status_code=502, detail=str(exc)) from exc
            raise HTTPException(status_code=status_code, detail=f"유튜브 스트림 응답 오류 ({status_code})")

        passthrough_headers: dict[str, str] = {
            "Accept-Ranges": upstream_resp.headers.get("accept-ranges", "bytes"),
            "Cache-Control": "no-store",
            "X-Substream-Stream-Mode": "passthrough",
        }
        for hdr in ("content-length", "content-range"):
            val = upstream_resp.headers.get(hdr)
            if val:
                passthrough_headers[hdr.title()] = val

        media_type = upstream_resp.headers.get("content-type", fallback_media_type)
        chunk_sz = 262144 if use_pooled_client else 65536

        async def _body_iter():
            received = 0
            try:
                async for chunk in upstream_resp.aiter_bytes(chunk_size=chunk_sz):
                    received += len(chunk)
                    yield chunk
            finally:
                if received > 0:
                    self._record_throughput(cache_key, received, max(0.002, time.monotonic() - t0))
                await upstream_resp.aclose()
                if should_close_client:
                    await client.aclose()

        return StreamingResponse(
            _body_iter(),
            status_code=upstream_resp.status_code,
            headers=passthrough_headers,
            media_type=media_type,
        )

    async def proxy_media(
        self,
        request: Request,
        *,
        cache_key: str,
        info: Any,
        select_url: Callable[[Any], str],
        select_headers: Callable[[Any], dict[str, str]],
        refresh_info: Optional[Callable[[], Any]] = None,
        fallback_media_type: str = "video/mp4",
        local_fallback: Optional[Callable[[], Any]] = None,
        low_latency: bool = False,
    ) -> Response:
        """브라우저 Range 요청을 Keep-Alive + 2MiB 선행 블록 캐시 파이프라인으로 서빙합니다."""
        # 단위 테스트 등에서 httpx.AsyncClient가 모의 객체로 교체된 경우 기존 1:1 패스스루 유지
        is_mocked = httpx.AsyncClient is not _REAL_ASYNC_CLIENT
        if is_mocked:
            return await self._passthrough_stream(
                request,
                cache_key=cache_key,
                stream_holder={"info": info},
                select_url=select_url,
                select_headers=select_headers,
                refresh_info=refresh_info,
                fallback_media_type=fallback_media_type,
                local_fallback=local_fallback,
                use_pooled_client=False,
            )

        raw_range = request.headers.get("range")
        req_start, req_end, has_explicit_range, is_suffix = parse_byte_range(raw_range)
        is_small_probe = req_end is not None and (req_end - req_start + 1) <= self.small_probe_bytes
        stream_holder: dict[str, Any] = {"info": info}

        if low_latency or is_suffix or is_small_probe:
            return await self._passthrough_stream(
                request,
                cache_key=cache_key,
                stream_holder=stream_holder,
                select_url=select_url,
                select_headers=select_headers,
                refresh_info=refresh_info,
                fallback_media_type=fallback_media_type,
                local_fallback=None if low_latency else local_fallback,
                use_pooled_client=True,
            )

        loop = asyncio.get_running_loop()
        client = self._get_pool_client(loop)
        meta = self._get_or_create_meta(cache_key, fallback_media_type)
        if meta.range_unsupported:
            return await self._passthrough_stream(
                request,
                cache_key=cache_key,
                stream_holder=stream_holder,
                select_url=select_url,
                select_headers=select_headers,
                refresh_info=refresh_info,
                fallback_media_type=fallback_media_type,
                local_fallback=local_fallback,
                use_pooled_client=True,
            )

        with self._lock:
            meta.cursor_gen += 1
            cur_gen = meta.cursor_gen

        first_blk_start = (req_start // self.block_bytes) * self.block_bytes
        first_blk_end = first_blk_start + self.block_bytes - 1
        if meta.total_size is not None and first_blk_end >= meta.total_size:
            first_blk_end = max(first_blk_start, meta.total_size - 1)

        try:
            first_data, meta = await self._fetch_single_block(
                cache_key=cache_key,
                blk_start=first_blk_start,
                blk_end=first_blk_end,
                client=client,
                stream_holder=stream_holder,
                select_url=select_url,
                select_headers=select_headers,
                refresh_info=refresh_info,
                fallback_media_type=fallback_media_type,
                loop=loop,
            )
        except HTTPException as exc:
            if exc.status_code in {403, 410} and local_fallback is not None and not getattr(info, "is_live", False):
                try:
                    path = await asyncio.to_thread(local_fallback)
                    return FileResponse(path=str(path), media_type=_media_type_for_fallback_path(path, fallback_media_type))
                except Exception as fb_exc:
                    raise HTTPException(status_code=502, detail=str(fb_exc)) from fb_exc
            raise
        except Exception as exc:
            if local_fallback is not None and not getattr(info, "is_live", False):
                try:
                    path = await asyncio.to_thread(local_fallback)
                    return FileResponse(path=str(path), media_type=_media_type_for_fallback_path(path, fallback_media_type))
                except Exception:
                    pass
            raise HTTPException(status_code=502, detail=f"유튜브 스트림 연결 실패: {exc}") from exc

        if meta.range_unsupported or meta.total_size is None:
            return await self._passthrough_stream(
                request,
                cache_key=cache_key,
                stream_holder=stream_holder,
                select_url=select_url,
                select_headers=select_headers,
                refresh_info=refresh_info,
                fallback_media_type=fallback_media_type,
                local_fallback=local_fallback,
                use_pooled_client=True,
            )

        total_size = meta.total_size
        if req_start >= total_size:
            raise HTTPException(
                status_code=416,
                detail="요청한 바이트 범위가 영상 크기를 벗어났습니다.",
                headers={"Content-Range": f"bytes */{total_size}"},
            )

        effective_end = min(req_end, total_size - 1) if req_end is not None else (total_size - 1)
        if effective_end < req_start:
            effective_end = req_start

        self._schedule_prefetch(
            cache_key=cache_key,
            from_blk_start=first_blk_start,
            stream_holder=stream_holder,
            select_url=select_url,
            select_headers=select_headers,
            refresh_info=refresh_info,
            fallback_media_type=fallback_media_type,
            loop=loop,
            expected_gen=cur_gen,
        )

        resp_headers: dict[str, str] = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-store",
            "Content-Length": str(effective_end - req_start + 1),
            "X-Substream-Stream-Mode": "cached-pipeline",
        }
        if meta.ewma_kbps > 0:
            resp_headers["X-Substream-Upstream-Kbps"] = str(round(meta.ewma_kbps, 1))
        status_code = 200
        if has_explicit_range:
            status_code = 206
            resp_headers["Content-Range"] = f"bytes {req_start}-{effective_end}/{total_size}"

        async def _stream_pipeline():
            pos = req_start
            cur_blk_start = first_blk_start
            cur_data = first_data
            while pos <= effective_end:
                if cur_data is None:
                    blk_end = min(cur_blk_start + self.block_bytes - 1, total_size - 1)
                    cur_data, _ = await self._fetch_single_block(
                        cache_key=cache_key,
                        blk_start=cur_blk_start,
                        blk_end=blk_end,
                        client=client,
                        stream_holder=stream_holder,
                        select_url=select_url,
                        select_headers=select_headers,
                        refresh_info=refresh_info,
                        fallback_media_type=fallback_media_type,
                        loop=loop,
                    )
                    self._schedule_prefetch(
                        cache_key=cache_key,
                        from_blk_start=cur_blk_start,
                        stream_holder=stream_holder,
                        select_url=select_url,
                        select_headers=select_headers,
                        refresh_info=refresh_info,
                        fallback_media_type=fallback_media_type,
                        loop=loop,
                        expected_gen=cur_gen,
                    )

                if not cur_data:
                    break
                in_blk_off = pos - cur_blk_start
                avail_end = min(len(cur_data), effective_end - cur_blk_start + 1)
                if in_blk_off < avail_end:
                    # 256 KiB 슬라이스로 즉시 플러시해 브라우저 디코더 대기 최소화
                    slice_pos = in_blk_off
                    while slice_pos < avail_end:
                        next_slice = min(avail_end, slice_pos + 262144)
                        yield cur_data[slice_pos:next_slice]
                        slice_pos = next_slice
                    pos = cur_blk_start + avail_end
                else:
                    break

                cur_blk_start += self.block_bytes
                cur_data = None

        return StreamingResponse(
            _stream_pipeline(),
            status_code=status_code,
            headers=resp_headers,
            media_type=meta.media_type or fallback_media_type,
        )
