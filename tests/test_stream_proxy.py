"""유튜브 고화질 스트리밍 Keep-Alive·Range 선행 블록 캐시 프록시 및 통계 엔드포인트 테스트."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from core.infra.media.stream_proxy import UpstreamMediaStreamProxy, parse_byte_range
from core.infra.media.youtube_resolver import YouTubeStreamInfo
import server


def test_parse_byte_range_variants() -> None:
    assert parse_byte_range(None) == (0, None, False, False)
    assert parse_byte_range("bytes=0-4") == (0, 4, True, False)
    assert parse_byte_range("bytes=1048576-") == (1048576, None, True, False)
    assert parse_byte_range("bytes=-512") == (0, None, True, True)


def test_stream_proxy_block_cache_prefetch_lru_and_403_refresh(tmp_path: Path) -> None:
    payload = bytes((i % 251 for i in range(900 * 1024)))
    total_len = len(payload)
    range_calls: list[str] = []
    version = {"expired": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if "expired=1" in str(request.url):
            return httpx.Response(403, content=b"forbidden")
        rng = request.headers.get("range", "")
        range_calls.append(rng)
        s, e, _, _ = parse_byte_range(rng)
        end = min(e if e is not None else total_len - 1, total_len - 1)
        body = payload[s : end + 1]
        return httpx.Response(
            206,
            content=body,
            headers={
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes {s}-{end}/{total_len}",
                "Content-Length": str(len(body)),
                "Accept-Ranges": "bytes",
            },
        )

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        proxy = UpstreamMediaStreamProxy(
            max_cache_bytes=16 * 1024 * 1024,
            block_bytes=256 * 1024,
            prefetch_blocks=2,
            prefetch_concurrency=2,
            small_probe_bytes=32 * 1024,
        )
        proxy._loop_clients[id(loop)] = httpx.AsyncClient(transport=httpx.MockTransport(handler))

        holder_info = SimpleNamespace(url="https://cdn.example/video.mp4?expired=1", is_live=False)

        def refresh_cb():
            version["expired"] = False
            return SimpleNamespace(url="https://cdn.example/video.mp4?expired=0", is_live=False)

        def make_req(range_hdr: str | None) -> SimpleNamespace:
            hdrs = {"range": range_hdr} if range_hdr else {}
            return SimpleNamespace(headers=hdrs)

        # 1) 첫 open-ended Range 요청: 403 자동 갱신 + 전체 본문 스트리밍 + 백그라운드 선행 프리패치 작동
        resp1 = await proxy.proxy_media(
            make_req("bytes=0-"),
            cache_key="vid1:1080p",
            info=holder_info,
            select_url=lambda si: si.url,
            select_headers=lambda si: {},
            refresh_info=refresh_cb,
        )
        assert resp1.status_code == 206
        assert resp1.headers["x-substream-stream-mode"] == "cached-pipeline"
        assert resp1.headers["content-range"] == f"bytes 0-{total_len - 1}/{total_len}"

        chunks1: list[bytes] = []
        async for chunk in resp1.body_iterator:
            chunks1.append(chunk)
        assert b"".join(chunks1) == payload
        assert version["expired"] is False

        # 백그라운드 프리패치 태스크 완료 대기
        if proxy._bg_tasks:
            await asyncio.gather(*list(proxy._bg_tasks), return_exceptions=True)

        calls_after_first = len(range_calls)
        assert calls_after_first >= 3

        # 2) 동일 영상 중간 Seek 재요청(쉐도잉 반복/화질 전환 시나리오): 업스트림 재호출 0회 (100% RAM 캐시 히트)
        resp2 = await proxy.proxy_media(
            make_req("bytes=262144-600000"),
            cache_key="vid1:1080p",
            info=SimpleNamespace(url="https://cdn.example/video.mp4?expired=0", is_live=False),
            select_url=lambda si: si.url,
            select_headers=lambda si: {},
        )
        assert resp2.status_code == 206
        chunks2: list[bytes] = []
        async for chunk in resp2.body_iterator:
            chunks2.append(chunk)
        assert b"".join(chunks2) == payload[262144 : 600000 + 1]
        assert len(range_calls) == calls_after_first

        stats = proxy.get_stream_stats("vid1:1080p")
        assert stats["measured_kbps"] > 0
        assert stats["prefetch_hits"] >= 1
        assert stats["cached_mb"] > 0

        await proxy.aclose()

    asyncio.run(scenario())


def test_youtube_stream_stats_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_info = YouTubeStreamInfo(
        video_id="statvid001",
        webpage_url="https://www.youtube.com/watch?v=statvid001",
        title="Stats Video",
        duration_sec=120.0,
        playback_url="https://video.example/360p.mp4",
        audio_url="https://audio.example/140.m4a",
        video_variants=[
            {"id": "1080p", "label": "1080p", "height": 1080, "url": "https://video.example/1080p.mp4"},
            {"id": "360p", "label": "360p", "height": 360, "url": "https://video.example/360p.mp4"},
        ],
    )
    monkeypatch.setattr(server.youtube_resolver, "resolve", lambda url, **kw: fake_info)
    server.stream_proxy._get_or_create_meta("statvid001:1080p", "video/mp4")
    server.stream_proxy._record_throughput("statvid001:1080p", 5 * 1024 * 1024, 1.0)

    try:
        with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
            res = client.get(
                "/api/media/youtube-stream-stats",
                params={"url": fake_info.webpage_url, "quality": "1080p"},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["ok"] is True
            assert body["quality"] == "1080p"
            assert body["measured_kbps"] > 30000
    finally:
        server.stream_proxy.invalidate_stream("statvid001:1080p")


def test_stream_proxy_403_recovers_with_local_fallback_file(tmp_path: Path) -> None:
    fallback_mp4 = tmp_path / "cached_fallback.mp4"
    fallback_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42fallbackbody")

    def always_403(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, content=b"forbidden")

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        proxy = UpstreamMediaStreamProxy(block_bytes=256 * 1024, prefetch_blocks=0)
        proxy._loop_clients[id(loop)] = httpx.AsyncClient(transport=httpx.MockTransport(always_403))

        resp = await proxy.proxy_media(
            SimpleNamespace(headers={"range": "bytes=0-"}),
            cache_key="vid403:1438p",
            info=SimpleNamespace(url="https://cdn.example/1438p.webm", is_live=False),
            select_url=lambda si: si.url,
            select_headers=lambda si: {},
            fallback_media_type="video/webm",
            local_fallback=lambda: fallback_mp4,
        )
        assert resp.status_code == 200
        assert resp.media_type == "video/mp4"
        assert Path(resp.path) == fallback_mp4
        await proxy.aclose()

    asyncio.run(scenario())


def test_stream_proxy_low_latency_handoff_still_uses_explicit_local_fallback_on_403(tmp_path: Path) -> None:
    fallback_m4a = tmp_path / "cached_audio.m4a"
    fallback_m4a.write_bytes(b"\x00\x00\x00\x18ftypM4A audiofallback")

    def always_403(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, content=b"forbidden")

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        proxy = UpstreamMediaStreamProxy(block_bytes=256 * 1024, prefetch_blocks=0)
        proxy._loop_clients[id(loop)] = httpx.AsyncClient(transport=httpx.MockTransport(always_403))

        resp = await proxy.proxy_media(
            SimpleNamespace(headers={"range": "bytes=0-"}),
            cache_key="vid403:audio",
            info=SimpleNamespace(url="https://cdn.example/audio.m4a", is_live=False),
            select_url=lambda si: si.url,
            select_headers=lambda si: {},
            fallback_media_type="audio/mp4",
            local_fallback=lambda: fallback_m4a,
            low_latency=True,
        )
        assert resp.status_code == 200
        assert Path(resp.path) == fallback_m4a
        await proxy.aclose()

    asyncio.run(scenario())
