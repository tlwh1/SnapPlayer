"""유튜브 HLS(.m3u8) 매니페스트 재작성 및 Keep-Alive 세그먼트 프록시.

YouTube의 signed HLS(m3u8) 스트림은 일반 progressive/DASH URL이 403으로
차단되는 환경에서도 안정적으로 200/206 응답을 제공합니다. 이 모듈은:
1) 마스터 매니페스트에서 더빙 오디오 트랙을 제거하고 원어(original) 오디오를 DEFAULT=YES로 고정
2) 동일 해상도·프레임 중복/저음질 그룹을 정리해 H.264(avc1) 중심 적응형 레벨 구성
3) 내부 토큰 레지스트리 기반 SSRF 차단 및 Keep-Alive 세그먼트 프록시 제공
을 담당합니다.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Awaitable, Callable, Dict, Optional
from urllib.parse import quote, urljoin, urlparse

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import Response, StreamingResponse


_ATTR_URI_RE = re.compile(r'URI="([^"]+)"')
_ATTR_DEFAULT_RE = re.compile(r"\bDEFAULT=(?:YES|NO)\b")
_ATTR_AUTOSELECT_RE = re.compile(r"\bAUTOSELECT=(?:YES|NO)\b")
_M3U8_CONTENT_TYPE = "application/vnd.apple.mpegurl; charset=utf-8"

_PRIVATE_HOST_LITERALS = {"localhost", "localhost.localdomain", "ip6-localhost"}


def _extract_attr(line: str, key: str) -> str:
    """HLS 태그 라인에서 KEY="VALUE" 또는 KEY=VALUE 값을 추출합니다."""
    m = re.search(rf'\b{re.escape(key)}="([^"]*)"', line)
    if m:
        return m.group(1)
    m = re.search(rf"\b{re.escape(key)}=([^,\s]+)", line)
    return m.group(1) if m else ""


def _codec_family(codecs_raw: str) -> str:
    low = codecs_raw.lower()
    if "avc1" in low or "h264" in low:
        return "avc1"
    if "vp09" in low or "vp9" in low:
        return "vp9"
    if "av01" in low or "av1" in low:
        return "av1"
    return "other"


def _resolution_height(res_raw: str) -> int:
    if "x" not in res_raw:
        return 0
    try:
        return int(res_raw.split("x", 1)[1].strip())
    except ValueError:
        return 0


def _score_audio_media_line(line: str, original_language: str = "") -> int:
    """#EXT-X-MEDIA:TYPE=AUDIO 라인에서 원어(original) 오디오 우선순위를 점수화합니다."""
    uri = _extract_attr(line, "URI").lower()
    name = _extract_attr(line, "NAME").lower()
    lang = _extract_attr(line, "LANGUAGE").lower()
    content_id = _extract_attr(line, "YT-EXT-AUDIO-CONTENT-ID").lower()

    score = 0
    if "original" in name or "acont%3doriginal" in uri or "acont=original" in uri or content_id.endswith(".4"):
        score += 1000
    if "dubbed" in name or "acont%3ddubbed" in uri or "acont=dubbed" in uri:
        score -= 800
    if original_language:
        orig_low = original_language.lower().strip()
        orig_base = orig_low.split("-")[0]
        if lang == orig_low:
            score += 300
        elif lang and orig_base and (lang == orig_base or lang.startswith(orig_base + "-")):
            score += 200
    if "default" in name:
        score += 100
    if "DEFAULT=YES" in line:
        score += 20
    return score


def _force_default_autoselect(line: str) -> str:
    """#EXT-X-MEDIA 오디오 라인에 DEFAULT=YES,AUTOSELECT=YES를 강제 반영합니다."""
    if _ATTR_DEFAULT_RE.search(line):
        updated = _ATTR_DEFAULT_RE.sub("DEFAULT=YES", line)
    else:
        updated = f"{line},DEFAULT=YES"
    if _ATTR_AUTOSELECT_RE.search(updated):
        updated = _ATTR_AUTOSELECT_RE.sub("AUTOSELECT=YES", updated)
    else:
        updated = f"{updated},AUTOSELECT=YES"
    return updated


def validate_hls_upstream_url(raw_url: str) -> str:
    """SSRF 방어를 위해 http/https 스킴 및 사설/루프백 IP 호스트를 차단합니다."""
    url = str(raw_url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise HTTPException(status_code=400, detail="지원하지 않는 HLS 업스트림 스킴입니다.")
    host = (parsed.hostname or "").strip().lower()
    if not host or host in _PRIVATE_HOST_LITERALS or host.endswith(".local"):
        raise HTTPException(status_code=403, detail="허용되지 않은 HLS 업스트림 호스트입니다.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return url
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
        raise HTTPException(status_code=403, detail="내부 네트워크 HLS 요청은 차단됩니다.")
    return url


class YouTubeHlsProxy:
    """YouTube HLS 마스터·서브 매니페스트 재작성 및 세그먼트 Keep-Alive 프록시."""

    def __init__(
        self,
        *,
        max_tokens: int = 24000,
        token_ttl_sec: float = 6 * 3600.0,
        on_bytes_transferred: Optional[Callable[[int], None]] = None,
    ) -> None:
        self._max_tokens = max(512, int(max_tokens))
        self._token_ttl_sec = max(60.0, float(token_ttl_sec))
        self._on_bytes_transferred = on_bytes_transferred
        self._lock = threading.Lock()
        self._tokens: OrderedDict[str, tuple[str, float, Dict[str, str]]] = OrderedDict()
        self._client: Optional[httpx.AsyncClient] = None
        self._client_cls: Any = None
        self._client_lock = threading.Lock()

    def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        """Keep-Alive AsyncClient 반환. 테스트에서 httpx.AsyncClient가 패치되면 임시 클라이언트를 사용합니다."""
        current_cls = httpx.AsyncClient
        if self._client_cls is not None and current_cls is not self._client_cls:
            return current_cls(follow_redirects=True, timeout=httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0)), True
        with self._client_lock:
            if self._client is None or self._client.is_closed or self._client_cls is None:
                self._client_cls = current_cls
                is_monkeypatched = getattr(current_cls, "__module__", "") != "httpx._client"
                if is_monkeypatched:
                    return current_cls(follow_redirects=True), True
                self._client = current_cls(
                    follow_redirects=True,
                    timeout=httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0),
                    limits=httpx.Limits(max_connections=24, max_keepalive_connections=12, keepalive_expiry=45.0),
                )
            return self._client, False

    async def aclose(self) -> None:
        client = None
        with self._client_lock:
            if self._client is not None:
                client = self._client
                self._client = None
        if client is not None and not client.is_closed:
            await client.aclose()

    def register_url(self, video_id: str, url: str, headers: Optional[Dict[str, str]] = None) -> str:
        """검증된 업스트림 URL을 토큰으로 등록하고 짧은 토큰 ID를 반환합니다."""
        clean_url = validate_hls_upstream_url(url)
        digest = hashlib.sha256(f"{video_id}|{clean_url}".encode("utf-8")).hexdigest()[:20]
        now = time.monotonic()
        hdrs = dict(headers or {})
        with self._lock:
            self._tokens[digest] = (clean_url, now, hdrs)
            self._tokens.move_to_end(digest)
            while len(self._tokens) > self._max_tokens:
                self._tokens.popitem(last=False)
        return digest

    def resolve_token(self, token: str) -> tuple[str, Dict[str, str]]:
        now = time.monotonic()
        with self._lock:
            entry = self._tokens.get(token)
            if entry is None:
                raise HTTPException(status_code=410, detail="만료되었거나 유효하지 않은 HLS 토큰입니다.")
            url, created_at, hdrs = entry
            if (now - created_at) > self._token_ttl_sec:
                self._tokens.pop(token, None)
                raise HTTPException(status_code=410, detail="만료된 HLS 토큰입니다.")
            self._tokens.move_to_end(token)
            return url, dict(hdrs)

    def _build_proxy_headers(self, base_headers: Dict[str, str], extra_range: Optional[str] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {}
        for k, v in base_headers.items():
            kl = k.lower()
            if kl in {"user-agent", "referer", "origin", "accept-language"}:
                headers[k] = v
        headers.setdefault("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
        if extra_range:
            headers["Range"] = extra_range
        return headers

    def rewrite_master_manifest(
        self,
        manifest_text: str,
        *,
        video_id: str,
        base_url: str,
        headers: Optional[Dict[str, str]] = None,
        original_language: str = "",
    ) -> str:
        """마스터 매니페스트에서 원어 오디오만 남기고 적응형 스트림 목록을 로컬 프록시로 재작성합니다."""
        raw_lines = [ln.strip() for ln in str(manifest_text or "").splitlines() if ln.strip()]
        header_tags: list[str] = []
        audio_groups: dict[str, list[tuple[int, str]]] = {}
        stream_pairs: list[tuple[str, str]] = []

        i = 0
        while i < len(raw_lines):
            ln = raw_lines[i]
            if ln.startswith("#EXT-X-MEDIA:"):
                media_type = _extract_attr(ln, "TYPE").upper()
                if media_type == "AUDIO":
                    gid = _extract_attr(ln, "GROUP-ID") or "default"
                    score = _score_audio_media_line(ln, original_language=original_language)
                    audio_groups.setdefault(gid, []).append((score, ln))
                # TYPE=SUBTITLES 등 내장 자막 트랙은 앱 자체 번역 자막 오버레이와 겹치지 않게 제외
                i += 1
                continue
            if ln.startswith("#EXT-X-STREAM-INF:"):
                next_url = ""
                if i + 1 < len(raw_lines) and not raw_lines[i + 1].startswith("#"):
                    next_url = raw_lines[i + 1]
                    i += 2
                else:
                    i += 1
                if next_url:
                    stream_pairs.append((ln, next_url))
                continue
            if ln.startswith("#EXTM3U") or ln.startswith("#EXT-X-INDEPENDENT-SEGMENTS"):
                if ln not in header_tags:
                    header_tags.append(ln)
            i += 1

        if "#EXTM3U" not in header_tags:
            header_tags.insert(0, "#EXTM3U")

        # 각 오디오 그룹에서 원어(최고 점수) 트랙 1개만 남기고 DEFAULT=YES 강제
        selected_audio_lines: list[str] = []
        for gid in sorted(audio_groups.keys()):
            candidates = audio_groups[gid]
            _, best_line = max(candidates, key=lambda item: item[0])
            best_line = _force_default_autoselect(best_line)

            def _rewrite_media_uri(m: re.Match[str]) -> str:
                abs_u = urljoin(base_url, m.group(1))
                tid = self.register_url(video_id, abs_u, headers)
                return f'URI="/api/media/youtube-hls/playlist?vid={quote(video_id, safe="")}&tid={tid}"'

            selected_audio_lines.append(_ATTR_URI_RE.sub(_rewrite_media_uri, best_line))

        # 동일 (height, fps_bucket) 기준 고음질 오디오 그룹("234" 등) + <=1080p H.264(avc1) 우선 선별
        has_group_234 = any(_extract_attr(inf, "AUDIO") == "234" for inf, _ in stream_pairs)
        best_by_slot: dict[tuple[int, int], tuple[int, str, str]] = {}
        for inf, rel_url in stream_pairs:
            res = _extract_attr(inf, "RESOLUTION")
            height = _resolution_height(res)
            if height <= 0:
                continue
            audio_gid = _extract_attr(inf, "AUDIO")
            if has_group_234 and audio_gid == "233":
                # 동일 화질의 저음질 오디오 페어는 제거해 레벨 목록 깔끔하게 유지
                continue
            try:
                fps_val = int(round(float(_extract_attr(inf, "FRAME-RATE") or 30)))
            except ValueError:
                fps_val = 30
            fps_bucket = 60 if fps_val >= 48 else 30
            codecs = _extract_attr(inf, "CODECS")
            fam = _codec_family(codecs)
            try:
                bw = int(float(_extract_attr(inf, "BANDWIDTH") or 0))
            except ValueError:
                bw = 0

            # 1080p 이하는 H.264(avc1) 하드웨어 디코딩 최우선, 1440p+는 VP9/AV1 허용
            if height <= 1080:
                codec_rank = 300 if fam == "avc1" else (200 if fam == "vp9" else 100)
            else:
                codec_rank = 300 if fam == "vp9" else (200 if fam == "avc1" else 150)
            audio_rank = 50 if audio_gid == "234" else 0
            total_rank = codec_rank + audio_rank
            slot = (height, fps_bucket)
            existing = best_by_slot.get(slot)
            if existing is None or (total_rank, bw) > (existing[0], int(float(_extract_attr(existing[1], "BANDWIDTH") or 0))):
                best_by_slot[slot] = (total_rank, inf, rel_url)

        sorted_streams = sorted(
            best_by_slot.items(),
            key=lambda kv: (kv[0][0], kv[0][1]),
        )

        out_lines = list(header_tags)
        out_lines.extend(selected_audio_lines)
        for _slot, (_rank, inf, rel_url) in sorted_streams:
            abs_u = urljoin(base_url, rel_url)
            tid = self.register_url(video_id, abs_u, headers)
            out_lines.append(inf)
            out_lines.append(f"/api/media/youtube-hls/playlist?vid={quote(video_id, safe='')}&tid={tid}")

        return "\n".join(out_lines) + "\n"

    def build_synthetic_master_manifest(
        self,
        *,
        video_id: str,
        hls_variants: list[Dict[str, Any]],
        hls_audio_url: str = "",
        headers: Optional[Dict[str, str]] = None,
        original_language: str = "",
    ) -> str:
        """manifest_url이 없는 경우 formats 내 HLS 변형들로부터 마스터 .m3u8을 합성합니다."""
        out_lines = ["#EXTM3U", "#EXT-X-INDEPENDENT-SEGMENTS"]
        has_audio_group = False
        if hls_audio_url:
            has_audio_group = True
            aud_tid = self.register_url(video_id, hls_audio_url, headers)
            lang_attr = f',LANGUAGE="{original_language}"' if original_language else ""
            out_lines.append(
                f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="orig"{lang_attr},NAME="Original",DEFAULT=YES,AUTOSELECT=YES,'
                f'URI="/api/media/youtube-hls/playlist?vid={quote(video_id, safe="")}&tid={aud_tid}"'
            )
        ordered = sorted(hls_variants, key=lambda v: (int(v.get("height") or 0), int(v.get("fps") or 30)))
        for v in ordered:
            u = str(v.get("url") or "").strip()
            if not u:
                continue
            vh = dict(v.get("headers") or headers or {})
            tid = self.register_url(video_id, u, vh)
            h = max(144, int(v.get("height") or 360))
            w = int(v.get("width") or round(h * 16 / 9))
            fps = int(v.get("fps") or 30)
            bw = max(100_000, int(float(v.get("tbr") or 800) * 1000))
            vcodec = str(v.get("vcodec") or "avc1.4D401F")
            codecs_attr = f"{vcodec},mp4a.40.2" if has_audio_group else vcodec
            audio_attr = ',AUDIO="orig"' if has_audio_group else ""
            out_lines.append(
                f'#EXT-X-STREAM-INF:BANDWIDTH={bw},CODECS="{codecs_attr}",RESOLUTION={w}x{h},FRAME-RATE={fps}{audio_attr}'
            )
            out_lines.append(f"/api/media/youtube-hls/playlist?vid={quote(video_id, safe='')}&tid={tid}")
        return "\n".join(out_lines) + "\n"

    def rewrite_media_playlist(
        self,
        playlist_text: str,
        *,
        video_id: str,
        base_url: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> str:
        """미디어 서브 매니페스트의 초기화(#EXT-X-MAP/#EXT-X-KEY) 및 세그먼트 URL을 로컬 프록시로 치환합니다."""
        out_lines: list[str] = []
        for raw_ln in str(playlist_text or "").splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            if ln.startswith("#"):
                if (ln.startswith("#EXT-X-MAP:") or ln.startswith("#EXT-X-KEY:")) and 'URI="' in ln:
                    def _rewrite_tag_uri(m: re.Match[str]) -> str:
                        abs_u = urljoin(base_url, m.group(1))
                        tid = self.register_url(video_id, abs_u, headers)
                        return f'URI="/api/media/youtube-hls/segment?vid={quote(video_id, safe="")}&tid={tid}"'

                    ln = _ATTR_URI_RE.sub(_rewrite_tag_uri, ln)
                out_lines.append(ln)
            else:
                abs_u = urljoin(base_url, ln)
                tid = self.register_url(video_id, abs_u, headers)
                out_lines.append(f"/api/media/youtube-hls/segment?vid={quote(video_id, safe='')}&tid={tid}")
        return "\n".join(out_lines) + "\n"

    async def fetch_text(self, upstream_url: str, base_headers: Dict[str, str]) -> str:
        clean_url = validate_hls_upstream_url(upstream_url)
        client, ephemeral = self._get_client()
        req_headers = self._build_proxy_headers(base_headers)
        try:
            resp = await client.get(clean_url, headers=req_headers)
            if resp.status_code >= 400:
                raise HTTPException(
                    status_code=502 if resp.status_code >= 500 else resp.status_code,
                    detail=f"유튜브 HLS 매니페스트 응답 오류 (HTTP {resp.status_code})",
                )
            return resp.text
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"유튜브 HLS 매니페스트 연결 오류: {exc}") from exc
        finally:
            if ephemeral:
                await client.aclose()

    async def serve_master_manifest(self, info: Any) -> Response:
        headers = dict(getattr(info, "playback_headers", None) or getattr(info, "http_headers", None) or {})
        manifest_url = str(getattr(info, "hls_manifest_url", "") or "").strip()
        original_lang = str(getattr(info, "language", "") or "").strip()
        if manifest_url:
            text = await self.fetch_text(manifest_url, headers)
            rewritten = self.rewrite_master_manifest(
                text,
                video_id=info.video_id,
                base_url=manifest_url,
                headers=headers,
                original_language=original_lang,
            )
            return Response(
                content=rewritten,
                media_type=_M3U8_CONTENT_TYPE,
                headers={"Cache-Control": "no-store", "X-Substream-Stream-Mode": "hls-master"},
            )

        hls_variants = list(getattr(info, "hls_variants", None) or [])
        if not hls_variants:
            raise HTTPException(status_code=404, detail="이 영상에서는 HLS 스트림을 사용할 수 없습니다.")
        synthetic = self.build_synthetic_master_manifest(
            video_id=info.video_id,
            hls_variants=hls_variants,
            hls_audio_url=str(getattr(info, "hls_audio_url", "") or ""),
            headers=headers,
            original_language=original_lang,
        )
        return Response(
            content=synthetic,
            media_type=_M3U8_CONTENT_TYPE,
            headers={"Cache-Control": "no-store", "X-Substream-Stream-Mode": "hls-synthetic-master"},
        )

    async def serve_media_playlist(self, *, video_id: str, token: str) -> Response:
        upstream_url, hdrs = self.resolve_token(token)
        text = await self.fetch_text(upstream_url, hdrs)
        rewritten = self.rewrite_media_playlist(
            text,
            video_id=video_id,
            base_url=upstream_url,
            headers=hdrs,
        )
        return Response(
            content=rewritten,
            media_type=_M3U8_CONTENT_TYPE,
            headers={"Cache-Control": "no-store", "X-Substream-Stream-Mode": "hls-playlist"},
        )

    async def serve_segment(self, request: Request, *, video_id: str, token: str) -> Response:
        upstream_url, hdrs = self.resolve_token(token)
        range_hdr = request.headers.get("range")
        req_headers = self._build_proxy_headers(hdrs, extra_range=range_hdr)
        client, ephemeral = self._get_client()
        upstream_resp: Optional[httpx.Response] = None
        try:
            req = client.build_request("GET", upstream_url, headers=req_headers)
            upstream_resp = await client.send(req, stream=True)
            if upstream_resp.status_code >= 400:
                status = upstream_resp.status_code
                await upstream_resp.aclose()
                upstream_resp = None
                raise HTTPException(
                    status_code=502 if status >= 500 else status,
                    detail=f"유튜브 HLS 세그먼트 응답 오류 (HTTP {status})",
                )
        except httpx.HTTPError as exc:
            if upstream_resp is not None:
                await upstream_resp.aclose()
            if ephemeral:
                await client.aclose()
            raise HTTPException(status_code=502, detail=f"유튜브 HLS 세그먼트 연결 오류: {exc}") from exc

        resp_headers: Dict[str, str] = {
            "Cache-Control": "private, max-age=300",
            "X-Substream-Stream-Mode": "hls-segment",
        }
        for key in ("content-length", "content-range", "accept-ranges"):
            val = upstream_resp.headers.get(key)
            if val:
                resp_headers[key.title()] = val

        raw_ct = (upstream_resp.headers.get("content-type") or "").strip()
        if raw_ct and raw_ct != "application/octet-stream":
            media_type = raw_ct
        else:
            media_type = "video/mp2t"

        on_bytes = self._on_bytes_transferred

        async def _iter_chunks():
            try:
                async for chunk in upstream_resp.aiter_bytes(chunk_size=65536):
                    if chunk and on_bytes is not None:
                        on_bytes(len(chunk))
                    yield chunk
            finally:
                await upstream_resp.aclose()
                if ephemeral:
                    await client.aclose()

        return StreamingResponse(
            _iter_chunks(),
            status_code=upstream_resp.status_code,
            headers=resp_headers,
            media_type=media_type,
        )
