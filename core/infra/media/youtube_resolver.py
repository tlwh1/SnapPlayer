"""유튜브 URL 파싱 및 yt-dlp 기반 실시간 스트림/오디오 해석기."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse


_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,32}$")
_PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _is_valid_cached_audio_file(path: Optional[Path]) -> bool:
    """로컬 캐시 오디오 파일이 비어 있거나 헤더만 있는 손상 스텁(예: 71B ftypM4A)이 아닌지 검증합니다."""
    if path is None:
        return False
    try:
        if not path.is_file():
            return False
        size = int(path.stat().st_size)
        if size <= 0:
            return False
        # MP4/M4A 컨테이너 시그니처(ftyp)가 있는데 moov/moof/mdat 박스가 전혀 없으면 불완전 스텁으로 간주
        if size < 16384 or path.suffix.lower() in {".m4a", ".mp4"}:
            with path.open("rb") as fp:
                head = fp.read(min(size, 65536))
            if b"ftyp" in head[:32] and not any(atom in head for atom in (b"moov", b"moof", b"mdat")):
                if size <= 65536:
                    return False
                with path.open("rb") as fp:
                    fp.seek(max(0, size - 65536))
                    tail = fp.read(65536)
                if not any(atom in tail for atom in (b"moov", b"moof", b"mdat")):
                    return False
        return True
    except OSError:
        return False


def _ensure_valid_or_unlink_audio(path: Optional[Path]) -> bool:
    """캐시 오디오가 유효하면 True를 반환하고, 손상 스텁이면 즉시 삭제 후 False를 반환합니다."""
    if _is_valid_cached_audio_file(path):
        return True
    if path is not None:
        try:
            if path.is_file():
                path.unlink(missing_ok=True)
        except OSError:
            pass
    return False


class YouTubeResolveError(RuntimeError):
    """유튜브 영상 정보 또는 스트림 URL 해석 실패 예외."""


@dataclass
class YouTubeStreamInfo:
    """해석된 유튜브 스트림 및 메타데이터."""

    video_id: str
    webpage_url: str
    title: str
    duration_sec: float
    playback_url: str
    audio_url: str
    http_headers: Dict[str, str] = field(default_factory=dict)
    playback_headers: Dict[str, str] = field(default_factory=dict)
    audio_headers: Dict[str, str] = field(default_factory=dict)
    audio_format_id: str = ""
    audio_ext: str = "m4a"
    paired_audio: bool = False
    thumbnail: str = ""
    uploader: str = ""
    is_live: bool = False
    video_variants: list[Dict[str, Any]] = field(default_factory=list)
    default_quality: str = ""
    recommended_hd_quality: str = ""
    hls_manifest_url: str = ""
    hls_variants: list[Dict[str, Any]] = field(default_factory=list)
    hls_audio_url: str = ""
    language: str = ""
    chapters: list[Dict[str, Any]] = field(default_factory=list)
    local_audio_path: Optional[Path] = None
    local_fallback_path: Optional[Path] = None
    info_json_path: Optional[Path] = None
    resolved_at: float = field(default_factory=time.monotonic)

    def has_hls(self) -> bool:
        """이 영상에 즉시 재생 가능한 HLS(.m3u8) 매니페스트/변형이 있는지 반환합니다."""
        return bool(self.hls_manifest_url or self.hls_variants)

    def select_video_variant(
        self, quality: Optional[str] = None
    ) -> tuple[str, Dict[str, str], Optional[Dict[str, Any]]]:
        """요청된 화질('auto', '1080p', '720p', format_id 등)에 맞는 스트림 URL·헤더·변형 메타를 반환합니다."""
        base_headers = self.playback_headers or self.http_headers
        q = str(quality or "").strip().lower()
        if not q or q in {"auto", "default"} or not self.video_variants:
            matched = next(
                (v for v in self.video_variants if v.get("url") == self.playback_url),
                None,
            )
            return self.playback_url, base_headers, matched

        for v in self.video_variants:
            if (
                str(v.get("id") or "").lower() == q
                or str(v.get("format_id") or "").lower() == q
            ):
                return (
                    str(v.get("url") or self.playback_url),
                    dict(v.get("headers") or base_headers),
                    v,
                )

        digits = "".join(ch for ch in q if ch.isdigit())
        if digits:
            target_h = int(digits)
            candidates = [v for v in self.video_variants if int(v.get("height") or 0) > 0]
            if candidates:
                lower_or_eq = [v for v in candidates if int(v.get("height") or 0) <= target_h]
                picked = (
                    max(lower_or_eq, key=lambda v: int(v.get("height") or 0))
                    if lower_or_eq
                    else min(candidates, key=lambda v: int(v.get("height") or 0))
                )
                return (
                    str(picked.get("url") or self.playback_url),
                    dict(picked.get("headers") or base_headers),
                    picked,
                )

        return self.playback_url, base_headers, None

    def public_variants(self) -> list[Dict[str, Any]]:
        """프론트엔드에 노출할 안전한 화질 목록(업스트림 URL/헤더 제외)을 반환합니다."""
        items: list[Dict[str, Any]] = []
        for v in self.video_variants:
            items.append(
                {
                    "id": str(v.get("id") or ""),
                    "label": str(v.get("label") or v.get("id") or ""),
                    "height": int(v.get("height") or 0),
                    "fps": int(v.get("fps") or 30),
                    "tbr": float(v.get("tbr") or 0.0),
                    "has_audio": bool(v.get("has_audio")),
                    "vcodec": str(v.get("vcodec") or ""),
                    "ext": str(v.get("ext") or ""),
                }
            )
        return items

    def public_hls_variants(self) -> list[Dict[str, Any]]:
        """HLS 적응형 스트리밍용 화질 목록(업스트림 URL 제외)을 반환합니다."""
        items: list[Dict[str, Any]] = []
        for v in self.hls_variants:
            items.append(
                {
                    "id": str(v.get("id") or ""),
                    "label": str(v.get("label") or v.get("id") or ""),
                    "height": int(v.get("height") or 0),
                    "fps": int(v.get("fps") or 30),
                    "tbr": float(v.get("tbr") or 0.0),
                    "has_audio": True,
                    "vcodec": str(v.get("vcodec") or ""),
                    "ext": "m3u8",
                    "protocol": "hls",
                }
            )
        return items


def _build_hls_variants(
    formats: list[Dict[str, Any]],
    fallback_headers: Optional[Dict[str, str]] = None,
) -> list[Dict[str, Any]]:
    """yt-dlp 포맷 목록에서 HLS(.m3u8) 적응형 화질 변형 목록을 추립니다."""
    best_by_height: Dict[int, tuple[tuple[int, int, float], Dict[str, Any]]] = {}
    for fmt in formats:
        proto = str(fmt.get("protocol") or "").lower()
        if proto not in {"m3u8", "m3u8_native"}:
            continue
        vcodec = str(fmt.get("vcodec") or "none").lower()
        url = str(fmt.get("url") or "").strip()
        height = int(fmt.get("height") or 0)
        if not url or vcodec == "none" or height <= 0:
            continue

        # 1080p 이하는 H.264(avc1) 우선, 초고해상도(1440p+)는 VP9/AV1 허용
        is_h264 = 1 if ("avc1" in vcodec or "h264" in vcodec) else 0
        is_vp9 = 1 if ("vp9" in vcodec or "vp09" in vcodec) else 0
        fps = int(round(float(fmt.get("fps") or 30)))
        tbr = float(fmt.get("tbr") or 0.0)
        if height <= 1080:
            rank = (is_h264, is_vp9, tbr)
        else:
            rank = (is_vp9, is_h264, tbr)

        existing = best_by_height.get(height)
        if existing is None or rank > existing[0]:
            fps_suffix = f"{fps}" if fps >= 48 else ""
            best_by_height[height] = (
                rank,
                {
                    "id": f"{height}p",
                    "label": f"{height}p{fps_suffix}",
                    "height": height,
                    "width": int(fmt.get("width") or round(height * 16 / 9)),
                    "fps": fps,
                    "tbr": tbr,
                    "has_audio": True,
                    "vcodec": str(fmt.get("vcodec") or ""),
                    "ext": "m3u8",
                    "protocol": "hls",
                    "format_id": str(fmt.get("format_id") or ""),
                    "url": url,
                    "headers": dict(fmt.get("http_headers") or fallback_headers or {}),
                },
            )

    variants = [item[1] for item in best_by_height.values()]
    variants.sort(key=lambda v: (int(v.get("height") or 0), float(v.get("tbr") or 0.0)), reverse=True)
    return variants


def _pick_hls_original_audio_url(
    formats: list[Dict[str, Any]],
    video_language: str = "",
) -> str:
    """yt-dlp HLS 포맷 중 원어(original) 고음질 오디오 플레이리스트 URL을 선택합니다."""
    best_score = -10_000
    best_url = ""
    lang_norm = str(video_language or "").strip().lower()
    lang_base = lang_norm.split("-")[0] if lang_norm else ""

    for fmt in formats:
        proto = str(fmt.get("protocol") or "").lower()
        if proto not in {"m3u8", "m3u8_native"}:
            continue
        if str(fmt.get("vcodec") or "none").lower() != "none":
            continue
        url = str(fmt.get("url") or "").strip()
        if not url:
            continue
        note = str(fmt.get("format_note") or "").lower()
        fmt_lang = str(fmt.get("language") or "").lower()
        fid = str(fmt.get("format_id") or "").lower()
        tbr = float(fmt.get("abr") or fmt.get("tbr") or 0.0)

        score = 0
        if "original" in note:
            score += 1000
        if "dubbed" in note:
            score -= 800
        if fid.startswith("234"):
            score += 200
        elif fid.startswith("233"):
            score += 50
        if lang_norm and fmt_lang == lang_norm:
            score += 300
        elif lang_base and fmt_lang and (fmt_lang == lang_base or fmt_lang.startswith(lang_base + "-")):
            score += 200
        if "default" in note:
            score += 80
        score += int(min(100, tbr))

        if score > best_score:
            best_score = score
            best_url = url
    return best_url


def is_remote_media_url(raw: str | Path | None) -> bool:
    """http/https 원격 미디어 URL 여부를 반환합니다."""
    if raw is None:
        return False
    text = str(raw).strip().lower()
    return text.startswith("http://") or text.startswith("https://")


def extract_youtube_video_id(raw: str | None) -> Optional[str]:
    """유튜브 URL에서 video_id를 추출합니다. 유효하지 않으면 None을 반환합니다."""
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if not text.lower().startswith(("http://", "https://")):
        # youtube.com/... 처럼 스킴이 생략된 입력 보조 처리
        if any(host in text.lower() for host in ("youtube.com/", "youtu.be/")):
            text = "https://" + text
        else:
            return None

    try:
        parsed = urlparse(text)
    except ValueError:
        return None

    host = (parsed.hostname or "").lower()
    if host not in _YOUTUBE_HOSTS:
        return None

    video_id: Optional[str] = None
    path_parts = [part for part in parsed.path.split("/") if part]
    if host.endswith("youtu.be"):
        if path_parts:
            video_id = path_parts[0]
    else:
        qs = parse_qs(parsed.query)
        if qs.get("v"):
            video_id = qs["v"][0]
        elif len(path_parts) >= 2 and path_parts[0] in {"shorts", "live", "embed", "v"}:
            video_id = path_parts[1]

    if video_id and _VIDEO_ID_RE.match(video_id):
        return video_id
    return None


def is_youtube_url(raw: str | None) -> bool:
    """입력 문자열이 지원되는 유튜브 영상 URL인지 판별합니다."""
    return extract_youtube_video_id(raw) is not None


def normalize_youtube_url(raw: str) -> str:
    """재생목록 파라미터 등을 제거한 정규 유튜브 watch URL을 반환합니다."""
    video_id = extract_youtube_video_id(raw)
    if not video_id:
        raise YouTubeResolveError(f"유효한 유튜브 영상 주소가 아닙니다: {raw}")
    return f"https://www.youtube.com/watch?v={video_id}"


def _parse_youtube_url(raw: str | None) -> Optional[tuple[str, str, list[str], dict[str, list[str]]]]:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if not text.lower().startswith(("http://", "https://")):
        if any(host in text.lower() for host in ("youtube.com/", "youtu.be/")):
            text = "https://" + text
        else:
            return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host not in _YOUTUBE_HOSTS:
        return None
    path_parts = [part for part in parsed.path.split("/") if part]
    return text, host, path_parts, parse_qs(parsed.query)


def extract_youtube_playlist_id(raw: str | None) -> Optional[str]:
    """유튜브 URL에서 재생목록(list=) ID를 추출합니다."""
    parsed_info = _parse_youtube_url(raw)
    if parsed_info is None:
        return None
    _, _, path_parts, qs = parsed_info
    plist_id = (qs.get("list") or [""])[0].strip()
    if not plist_id or not _PLAYLIST_ID_RE.match(plist_id):
        return None
    # watch?v=...&list=RD... 자동 믹스 라디오는 무한 생성 목록이므로 /playlist 명시 시에만 허용
    is_explicit_playlist_page = bool(path_parts and path_parts[0] == "playlist")
    if plist_id.startswith("RD") and not is_explicit_playlist_page:
        return None
    return plist_id


def is_youtube_playlist_url(raw: str | None) -> bool:
    """유튜브 재생목록 URL 여부를 반환합니다."""
    return extract_youtube_playlist_id(raw) is not None


def sanitize_media_title(title: str | None, *, fallback: str = "youtube", max_len: int = 80) -> str:
    """Windows/Unix 파일 시스템에서 안전한 파일명 stem으로 정규화합니다."""
    raw = str(title or "").strip()
    cleaned = _INVALID_FILENAME_CHARS_RE.sub("_", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-")
    if not cleaned:
        cleaned = fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" ._-")
    return cleaned or fallback


def _lang_base(lang: Any) -> str:
    text = str(lang or "").strip().lower()
    return text.split("-")[0] if text else ""


def _extract_fmt_headers(*sources: Optional[Dict[str, Any]]) -> Dict[str, str]:
    headers: Dict[str, str] = {}
    for src in reversed(sources):
        if isinstance(src, dict) and isinstance(src.get("http_headers"), dict):
            headers.update({str(k): str(v) for k, v in src["http_headers"].items() if v is not None})
    headers.setdefault(
        "User-Agent",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    )
    return headers


def _score_progressive_format(fmt: Dict[str, Any], *, video_lang: str = "") -> tuple[int, int, int, int, float]:
    vcodec = str(fmt.get("vcodec") or "none").lower()
    acodec = str(fmt.get("acodec") or "none").lower()
    proto = str(fmt.get("protocol") or "").lower()
    ext = str(fmt.get("ext") or "").lower()
    url = str(fmt.get("url") or "")
    if not url or vcodec == "none" or acodec == "none":
        return (-1, -1, -1, -1, -1.0)
    if proto not in {"https", "http"}:
        return (-1, -1, -1, -1, -1.0)

    fmt_lang = _lang_base(fmt.get("language"))
    vid_lang = _lang_base(video_lang)
    lang_match = 1 if (not vid_lang or not fmt_lang or fmt_lang == vid_lang) else 0
    is_mp4 = 1 if ext == "mp4" else 0
    is_h264 = 1 if ("avc1" in vcodec or "h264" in vcodec) else 0
    height = int(fmt.get("height") or 0)
    height_score = height if height <= 720 else max(360, 1440 - height)
    tbr = float(fmt.get("tbr") or 0.0)
    return (lang_match, is_mp4, is_h264, height_score, tbr)


def _codec_preference_rank(ext: str, vcodec: str) -> int:
    """Chromium HTML5 `<video>` 호환성 및 하드웨어 가속 우선순위 점수."""
    e = str(ext or "").lower()
    vc = str(vcodec or "").lower()
    if e == "mp4" and ("avc1" in vc or "h264" in vc):
        return 4
    if "avc1" in vc or "h264" in vc:
        return 3
    if e == "mp4" and ("vp09" in vc or "vp9" in vc):
        return 3
    if "vp09" in vc or "vp9" in vc or "vp8" in vc:
        return 2
    if "av01" in vc or "av1" in vc:
        return 1
    return 0


def _build_video_variants(
    formats: list[Dict[str, Any]],
    *,
    payload: Dict[str, Any],
    video_lang: str = "",
    prefer_paired_audio: bool = False,
) -> list[Dict[str, Any]]:
    """해상도별(2160p~144p) 최적 브라우저 재생용 스트림 카탈로그를 생성합니다."""
    vid_lang = _lang_base(video_lang)
    best_by_height: Dict[int, tuple[tuple[int, int, int, int, float], Dict[str, Any]]] = {}

    for fmt in formats:
        vcodec = str(fmt.get("vcodec") or "none").lower()
        acodec = str(fmt.get("acodec") or "none").lower()
        proto = str(fmt.get("protocol") or "").lower()
        ext = str(fmt.get("ext") or "").lower()
        url = str(fmt.get("url") or "")
        height = int(fmt.get("height") or 0)
        if not url or vcodec == "none" or height <= 0:
            continue
        if proto not in {"https", "http"}:
            continue

        has_raw_audio = acodec != "none"
        fmt_lang = _lang_base(fmt.get("language"))
        dubbed_mismatch = bool(has_raw_audio and vid_lang and fmt_lang and fmt_lang != vid_lang)
        effective_audio = has_raw_audio and not dubbed_mismatch

        codec_rank = _codec_preference_rank(ext, vcodec)
        if prefer_paired_audio and dubbed_mismatch:
            audio_rank = -1
        else:
            audio_rank = 1 if effective_audio else 0

        fps = float(fmt.get("fps") or 0.0)
        fps_rank = 1 if fps >= 48.0 else 0
        tbr = float(fmt.get("tbr") or 0.0)
        score = (codec_rank, audio_rank, fps_rank, 1 if ext == "mp4" else 0, tbr)

        prev = best_by_height.get(height)
        if prev is None or score > prev[0]:
            fps_int = int(round(fps)) if fps > 0 else 30
            label = f"{height}p60" if fps_int >= 50 else f"{height}p"
            best_by_height[height] = (
                score,
                {
                    "id": f"{height}p",
                    "label": label,
                    "height": height,
                    "fps": fps_int,
                    "tbr": round(tbr, 1),
                    "has_audio": effective_audio,
                    "vcodec": vcodec,
                    "ext": ext,
                    "format_id": str(fmt.get("format_id") or ""),
                    "url": url,
                    "headers": _extract_fmt_headers(fmt, payload),
                },
            )

    return [best_by_height[h][1] for h in sorted(best_by_height.keys(), reverse=True)]


def _extract_chapters(payload: Dict[str, Any], *, max_chapters: int = 120) -> list[Dict[str, Any]]:
    """유튜브 `.info.json` 챕터 메타데이터를 정규화해 반환합니다."""
    raw = payload.get("chapters")
    if not isinstance(raw, list):
        return []
    chapters: list[Dict[str, Any]] = []
    for idx, ch in enumerate(raw[:max_chapters], start=1):
        if not isinstance(ch, dict):
            continue
        try:
            start = max(0.0, float(ch.get("start_time") or 0.0))
            end = float(ch.get("end_time") or 0.0)
        except (TypeError, ValueError):
            continue
        if end <= start:
            continue
        title = str(ch.get("title") or "").strip() or f"챕터 {idx}"
        chapters.append(
            {
                "index": len(chapters) + 1,
                "title": title,
                "start_sec": round(start, 2),
                "end_sec": round(end, 2),
            }
        )
    return chapters


def _score_video_only_format(fmt: Dict[str, Any]) -> tuple[int, int, int, float]:
    vcodec = str(fmt.get("vcodec") or "none").lower()
    acodec = str(fmt.get("acodec") or "none").lower()
    proto = str(fmt.get("protocol") or "").lower()
    ext = str(fmt.get("ext") or "").lower()
    url = str(fmt.get("url") or "")
    if not url or vcodec == "none" or acodec != "none":
        return (-1, -1, -1, -1.0)
    if proto not in {"https", "http"}:
        return (-1, -1, -1, -1.0)

    is_mp4 = 1 if ext == "mp4" else 0
    is_h264 = 1 if ("avc1" in vcodec or "h264" in vcodec) else 0
    height = int(fmt.get("height") or 0)
    if height <= 0:
        height_score = 0
    elif height <= 720:
        height_score = height
    else:
        height_score = max(360, 1440 - height)
    tbr = float(fmt.get("tbr") or 0.0)
    return (is_mp4, is_h264, height_score, tbr)


def _score_audio_format(fmt: Dict[str, Any], *, video_lang: str = "") -> tuple[int, int, int, int, float]:
    vcodec = str(fmt.get("vcodec") or "none").lower()
    acodec = str(fmt.get("acodec") or "none").lower()
    proto = str(fmt.get("protocol") or "").lower()
    ext = str(fmt.get("ext") or "").lower()
    url = str(fmt.get("url") or "")
    if not url or vcodec != "none" or acodec == "none":
        return (-1, -1, -1, -1, -1.0)
    if proto not in {"https", "http"}:
        return (-1, -1, -1, -1, -1.0)

    note = str(fmt.get("format_note") or "").lower()
    fmt_lang = _lang_base(fmt.get("language"))
    vid_lang = _lang_base(video_lang)
    # 다국어 더빙 트랙 중 원어(original/default)를 최우선 선택
    if "original" in note or "default" in note:
        orig_score = 2
    elif not fmt_lang or (vid_lang and fmt_lang == vid_lang):
        orig_score = 1
    else:
        orig_score = 0

    non_drc = 0 if "drc" in note else 1
    is_m4a = 1 if (ext == "m4a" or "mp4a" in acodec) else 0
    abr = float(fmt.get("abr") or fmt.get("tbr") or 0.0)
    # 16kHz ASR은 48kbps m4a(139)로도 동일 인식률을 내면서 용량/수신 속도가 2.6배 빠름
    if 40.0 <= abr <= 80.0:
        band = 2
    elif 80.0 < abr <= 165.0:
        band = 1
    else:
        band = 0
    return (orig_score, non_drc, is_m4a, band, abr)


class YouTubeResolver:
    """yt-dlp JSON 메타데이터/스트림 URL 해석 및 TTL 캐시 관리자."""

    def __init__(self, settings: Any, *, cache_ttl_sec: float = 3600.0) -> None:
        self._settings = settings
        self._cache_ttl_sec = max(60.0, float(cache_ttl_sec))
        self._cache: Dict[str, YouTubeStreamInfo] = {}
        self._guard = threading.Lock()
        self._video_locks: Dict[str, threading.Lock] = {}
        self._audio_locks: Dict[str, threading.Lock] = {}
        self._prefetching_ids: set[str] = set()
        self._prune_lock = threading.Lock()
        self._access_lock = threading.Lock()
        self._last_access_ts: Dict[str, float] = {}

    def _touch_cache_file(self, path: Optional[Path]) -> None:
        """FileResponse ETag(st_mtime)를 변경하지 않고 LRU 접근 시각만 갱신합니다."""
        if path is None:
            return
        now = time.time()
        with self._access_lock:
            self._last_access_ts[path.name] = now
        try:
            if path.is_file():
                st = path.stat()
                os.utime(path, (now, st.st_mtime))
        except OSError:
            pass

    @staticmethod
    def _is_active_temp_cache_file(name: str) -> bool:
        low = name.lower()
        return ".part" in low or low.endswith(".tmp")

    @staticmethod
    def _extract_cache_group_key(name: str) -> str:
        """캐시 파일명에서 video_id 묶음 키를 추출해 동일 영상 파일을 함께 관리합니다."""
        if name.startswith(".") and name.endswith(".info.json"):
            vid = name[1:-len(".info.json")]
            if vid:
                return vid
        if "_audio_" in name:
            vid = name.split("_audio_", 1)[0]
            if vid:
                return vid
        if name.endswith("_video.mp4"):
            vid = name[:-len("_video.mp4")]
            if vid:
                return vid
        if "." in name:
            vid = name.split(".", 1)[0]
            if vid:
                return vid
        return f"file:{name}"

    def _effective_disk_cache_limit_bytes(self) -> int:
        raw_mb = getattr(self._settings, "youtube_cache_max_mb", 1024)
        try:
            mb = int(raw_mb)
        except (TypeError, ValueError):
            mb = 1024
        return max(0, mb) * 1024 * 1024

    def _touch_stream_info_files(self, info: YouTubeStreamInfo) -> None:
        self._touch_cache_file(info.local_audio_path)
        self._touch_cache_file(info.local_fallback_path)
        self._touch_cache_file(info.info_json_path)

    def prune_disk_cache(
        self,
        *,
        max_bytes: Optional[int] = None,
        keep_video_ids: Optional[set[str]] = None,
        purge_video_files: bool = False,
    ) -> dict[str, int]:
        """유튜브 디스크 캐시 총량이 상한을 넘으면 오래된 영상 세트(LRU)부터 자동 정리합니다.

        `purge_video_files=True`인 경우 보호 대상(`keep_video_ids`)을 제외한 잔여 영상(.mp4/.webm 등) 파일도
        우선 제거해 스트리밍 영상 자체를 디스크에 장기 누적하지 않습니다.
        """
        limit_bytes = (
            max(0, int(max_bytes))
            if max_bytes is not None
            else self._effective_disk_cache_limit_bytes()
        )
        cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
        if not cache_dir.is_dir():
            return {"pruned_files": 0, "freed_bytes": 0, "remaining_bytes": 0}

        protect = {str(v).strip() for v in (keep_video_ids or set()) if str(v).strip()}
        with self._prune_lock:
            groups: dict[str, dict[str, Any]] = {}
            total_bytes = 0
            try:
                entries = list(cache_dir.iterdir())
            except OSError:
                return {"pruned_files": 0, "freed_bytes": 0, "remaining_bytes": 0}

            pruned_files = 0
            freed_bytes = 0
            evicted_video_ids: set[str] = set()
            video_exts = {".mp4", ".webm", ".mkv", ".mov", ".m4v"}

            with self._access_lock:
                access_snapshot = dict(self._last_access_ts)

            for entry in entries:
                if not entry.is_file() or self._is_active_temp_cache_file(entry.name):
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                size = int(st.st_size)
                mtime = max(float(st.st_mtime), access_snapshot.get(entry.name, 0.0))
                gkey = self._extract_cache_group_key(entry.name)
                if (
                    purge_video_files
                    and gkey not in protect
                    and entry.suffix.lower() in video_exts
                    and "_audio_" not in entry.name
                ):
                    try:
                        entry.unlink()
                        freed_bytes += size
                        pruned_files += 1
                        with self._access_lock:
                            self._last_access_ts.pop(entry.name, None)
                        if not gkey.startswith("file:"):
                            evicted_video_ids.add(gkey)
                        continue
                    except OSError:
                        pass
                total_bytes += size
                grp = groups.get(gkey)
                if grp is None:
                    grp = {"mtime": mtime, "bytes": size, "files": [(size, entry)]}
                    groups[gkey] = grp
                else:
                    if mtime > grp["mtime"]:
                        grp["mtime"] = mtime
                    grp["bytes"] += size
                    grp["files"].append((size, entry))

            if limit_bytes > 0 and total_bytes > limit_bytes:
                ordered_keys = sorted(groups.keys(), key=lambda k: groups[k]["mtime"])
                for gkey in ordered_keys:
                    if total_bytes <= limit_bytes:
                        break
                    if gkey in protect:
                        continue
                    grp = groups[gkey]
                    # 용량 확보 효과와 안전성을 위해 대용량 미디어 파일을 먼저, 메타(.info.json)는 마지막에 제거
                    files_sorted = sorted(
                        grp["files"],
                        key=lambda item: (1 if item[1].name.endswith(".info.json") else 0, -item[0]),
                    )
                    for fsize, fpath in files_sorted:
                        try:
                            fpath.unlink()
                            total_bytes -= fsize
                            freed_bytes += fsize
                            pruned_files += 1
                            with self._access_lock:
                                self._last_access_ts.pop(fpath.name, None)
                        except OSError:
                            continue
                    if not gkey.startswith("file:"):
                        evicted_video_ids.add(gkey)

            if evicted_video_ids:
                with self._guard:
                    for vid in evicted_video_ids:
                        cached = self._cache.get(vid)
                        if cached is None:
                            continue
                        if cached.local_audio_path and not cached.local_audio_path.is_file():
                            cached.local_audio_path = None
                        if cached.local_fallback_path and not cached.local_fallback_path.is_file():
                            cached.local_fallback_path = None
                        if cached.info_json_path and not cached.info_json_path.is_file():
                            cached.info_json_path = None

            return {
                "pruned_files": pruned_files,
                "freed_bytes": freed_bytes,
                "remaining_bytes": max(0, total_bytes),
            }

    def _get_video_lock(self, video_id: str) -> threading.Lock:
        with self._guard:
            lock = self._video_locks.get(video_id)
            if lock is None:
                lock = threading.Lock()
                self._video_locks[video_id] = lock
            return lock

    def _get_audio_lock(self, video_id: str) -> threading.Lock:
        with self._guard:
            lock = self._audio_locks.get(video_id)
            if lock is None:
                lock = threading.Lock()
                self._audio_locks[video_id] = lock
            return lock

    def resolve_yt_dlp_bin(self) -> str:
        """사용 가능한 yt-dlp 실행 파일 경로를 찾습니다."""
        configured = getattr(self._settings, "yt_dlp_bin", None)
        if configured:
            p = self._settings.resolve_path(configured)
            if p.exists():
                return str(p)
            found = shutil.which(str(configured))
            if found:
                return found

        base_dir = Path(getattr(self._settings, "base_dir", Path(__file__).resolve().parents[3]))
        local_candidates = (
            base_dir / "data" / "runtime" / "bin" / "yt-dlp.exe",
            base_dir / "data" / "runtime" / "yt-dlp.exe",
            base_dir / "bin" / "yt-dlp.exe",
            Path(sys.executable).resolve().parent / "yt-dlp.exe",
            base_dir / ".venv" / "Scripts" / "yt-dlp.exe",
        )
        for cand_path in local_candidates:
            if cand_path.is_file():
                return str(cand_path)

        for candidate in ("yt-dlp", "yt-dlp.exe"):
            found = shutil.which(candidate)
            if found:
                return found

        raise YouTubeResolveError(
            "yt-dlp 실행 파일을 찾을 수 없습니다. (data/runtime/bin/yt-dlp.exe 또는 PATH 확인 필요)"
        )

    def resolve(self, raw_url: str, *, force_refresh: bool = False, allow_download_fallback: bool = True) -> YouTubeStreamInfo:
        """유튜브 URL에서 재생용 스트림 URL과 오디오 추출용 URL을 해석합니다."""
        video_id = extract_youtube_video_id(raw_url)
        if not video_id:
            raise YouTubeResolveError(f"유효한 유튜브 영상 주소가 아닙니다: {raw_url}")

        if not force_refresh:
            with self._guard:
                cached = self._cache.get(video_id)
                if cached and (time.monotonic() - cached.resolved_at) < self._cache_ttl_sec:
                    if cached.playback_url or (cached.local_fallback_path and cached.local_fallback_path.exists()):
                        self._touch_stream_info_files(cached)
                        return cached

        video_lock = self._get_video_lock(video_id)
        with video_lock:
            if not force_refresh:
                with self._guard:
                    cached = self._cache.get(video_id)
                    if cached and (time.monotonic() - cached.resolved_at) < self._cache_ttl_sec:
                        if cached.playback_url or (cached.local_fallback_path and cached.local_fallback_path.exists()):
                            self._touch_stream_info_files(cached)
                            return cached

            canonical_url = f"https://www.youtube.com/watch?v={video_id}"
            payload = self._run_yt_dlp_json(canonical_url)
            formats = payload.get("formats") or []
            video_lang = str(payload.get("language") or "")

            best_prog = None
            best_prog_score = (-1, -1, -1, -1, -1.0)
            best_vonly = None
            best_vonly_score = (-1, -1, -1, -1.0)
            best_audio = None
            best_audio_score = (-1, -1, -1, -1, -1.0)

            for fmt in formats:
                ps = _score_progressive_format(fmt, video_lang=video_lang)
                if ps > best_prog_score:
                    best_prog_score = ps
                    best_prog = fmt
                vs = _score_video_only_format(fmt)
                if vs > best_vonly_score:
                    best_vonly_score = vs
                    best_vonly = fmt
                as_ = _score_audio_format(fmt, video_lang=video_lang)
                if as_ > best_audio_score:
                    best_audio_score = as_
                    best_audio = fmt

            prog_lang = _lang_base((best_prog or {}).get("language"))
            vid_lang_base = _lang_base(video_lang)
            dubbed_mismatch = bool(prog_lang and vid_lang_base and prog_lang != vid_lang_base)

            paired_audio = bool(
                (dubbed_mismatch or best_prog is None)
                and (best_prog is not None or best_vonly is not None)
                and best_audio is not None
                and not payload.get("is_live")
            )
            # 브라우저 <video> 기본 컨트롤의 스피커·볼륨 비활성화 방지를 위해 오디오 트랙을 포함한 best_prog를 우선 사용
            playback_fmt = best_prog if best_prog is not None else (best_vonly if paired_audio else None)

            playback_url = str((playback_fmt or {}).get("url") or payload.get("url") or "")
            audio_url = str((best_audio or {}).get("url") or playback_url or "")
            audio_fmt_id = str((best_audio or {}).get("format_id") or "")
            audio_ext = str((best_audio or {}).get("ext") or "m4a").lower()

            playback_headers = _extract_fmt_headers(playback_fmt, payload)
            audio_headers = _extract_fmt_headers(best_audio, payload)
            variants = (
                []
                if payload.get("is_live")
                else _build_video_variants(
                    formats,
                    payload=payload,
                    video_lang=video_lang,
                    prefer_paired_audio=paired_audio,
                )
            )
            default_height = int((playback_fmt or {}).get("height") or 0)
            default_quality = f"{default_height}p" if default_height > 0 else ""
            if default_quality and playback_url and not any(v["id"] == default_quality for v in variants):
                variants.append(
                    {
                        "id": default_quality,
                        "label": default_quality,
                        "height": default_height,
                        "fps": int(round(float((playback_fmt or {}).get("fps") or 30))),
                        "tbr": round(float((playback_fmt or {}).get("tbr") or 0.0), 1),
                        "has_audio": not paired_audio,
                        "vcodec": str((playback_fmt or {}).get("vcodec") or "").lower(),
                        "ext": str((playback_fmt or {}).get("ext") or "mp4").lower(),
                        "format_id": str((playback_fmt or {}).get("format_id") or ""),
                        "url": playback_url,
                        "headers": playback_headers,
                    }
                )
                variants.sort(key=lambda v: int(v.get("height") or 0), reverse=True)

            hls_manifest_url = str(payload.get("manifest_url") or "").strip()
            if not hls_manifest_url:
                hls_manifest_url = next(
                    (
                        str(fmt.get("manifest_url") or "").strip()
                        for fmt in formats
                        if fmt.get("manifest_url")
                    ),
                    "",
                )
            hls_variants = (
                []
                if payload.get("is_live")
                else _build_hls_variants(formats, fallback_headers=playback_headers)
            )
            hls_audio_url = _pick_hls_original_audio_url(formats, video_language=video_lang)
            if not playback_url and hls_variants:
                playback_url = str(hls_variants[-1].get("url") or "")

            hd_candidates = [v for v in variants if 720 <= int(v.get("height") or 0) <= 1080]
            if hd_candidates:
                recommended_hd_quality = max(
                    hd_candidates, key=lambda v: int(v.get("height") or 0)
                )["id"]
            elif variants:
                recommended_hd_quality = variants[0]["id"]
            elif hls_variants:
                hls_hd = [v for v in hls_variants if 720 <= int(v.get("height") or 0) <= 1080]
                recommended_hd_quality = (
                    max(hls_hd, key=lambda v: int(v.get("height") or 0))["id"]
                    if hls_hd
                    else hls_variants[0]["id"]
                )
            else:
                recommended_hd_quality = default_quality

            info = YouTubeStreamInfo(
                video_id=video_id,
                webpage_url=canonical_url,
                title=str(payload.get("title") or f"YouTube ({video_id})").strip(),
                duration_sec=float(payload.get("duration") or 0.0),
                playback_url=playback_url,
                audio_url=audio_url,
                http_headers=playback_headers,
                playback_headers=playback_headers,
                audio_headers=audio_headers,
                audio_format_id=audio_fmt_id,
                audio_ext=audio_ext,
                paired_audio=paired_audio,
                thumbnail=str(payload.get("thumbnail") or ""),
                uploader=str(payload.get("uploader") or payload.get("channel") or ""),
                is_live=bool(payload.get("is_live")),
                video_variants=variants,
                default_quality=default_quality,
                recommended_hd_quality=recommended_hd_quality,
                hls_manifest_url=hls_manifest_url,
                hls_variants=hls_variants,
                hls_audio_url=hls_audio_url,
                language=video_lang,
                chapters=_extract_chapters(payload),
            )
            info.info_json_path = self._save_info_json(video_id, payload)

            # 로컬 캐시된 오디오 파일이 이미 존재하면 무결성 확인 후 연결(손상 스텁은 자동 제거)
            if audio_fmt_id and not info.is_live:
                cached_audio = self._build_cached_audio_path(video_id, audio_fmt_id, audio_ext)
                if _ensure_valid_or_unlink_audio(cached_audio):
                    self._touch_cache_file(cached_audio)
                    info.local_audio_path = cached_audio
                else:
                    info.local_audio_path = None

            if not info.is_live:
                cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
                cached_muxed = cache_dir / f"{video_id}.mp4"
                if (
                    not (cached_muxed.is_file() and cached_muxed.stat().st_size > 0)
                    and info.local_audio_path is not None
                ):
                    legacy_video_only = cache_dir / f"{video_id}_video.mp4"
                    if legacy_video_only.is_file() and legacy_video_only.stat().st_size > 0:
                        remuxed = self._try_remux_cached_video_and_audio(
                            legacy_video_only, info.local_audio_path, cached_muxed
                        )
                        if remuxed is not None:
                            cached_muxed = remuxed
                            self.prune_disk_cache(keep_video_ids={video_id})
                if cached_muxed.is_file() and cached_muxed.stat().st_size > 0:
                    self._touch_cache_file(cached_muxed)
                    info.local_fallback_path = cached_muxed
                    info.paired_audio = False

            # 결합 progressive MP4가 전혀 없는 특수 영상은 소형 캐시 MP4 폴백 제공
            if not info.playback_url and not info.local_fallback_path and allow_download_fallback:
                local_path = self._download_fallback_mp4(
                    video_id, canonical_url, video_only=False, audio_format_id=audio_fmt_id
                )
                info.local_fallback_path = local_path
                info.paired_audio = False
                if not info.audio_url:
                    info.audio_url = str(local_path)

            if not info.playback_url and not info.local_fallback_path:
                raise YouTubeResolveError("브라우저에서 직접 재생 가능한 유튜브 스트림을 찾지 못했습니다.")

            with self._guard:
                self._cache[video_id] = info
            return info

    def _build_cached_audio_path(self, video_id: str, audio_format_id: str, audio_ext: str) -> Path:
        cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
        safe_fid = sanitize_media_title(audio_format_id or "orig", fallback="orig", max_len=24).replace(" ", "_")
        clean_ext = re.sub(r"[^a-z0-9]", "", (audio_ext or "m4a").lower()) or "m4a"
        return cache_dir / f"{video_id}_audio_{safe_fid}.{clean_ext}"

    def _save_info_json(self, video_id: str, payload: Dict[str, Any]) -> Optional[Path]:
        """해석된 yt-dlp JSON에서 불필요한 대용량 필드(다국어 자동자막 100여 종 등)를 경량화해 저장합니다."""
        if not isinstance(payload, dict) or not payload.get("formats"):
            return None
        try:
            slim_payload = dict(payload)
            slim_payload.pop("heatmap", None)
            auto_caps = slim_payload.get("automatic_captions")
            if isinstance(auto_caps, dict) and len(auto_caps) > 8:
                src_lang = str(slim_payload.get("language") or "").strip().lower()[:2]
                keep_base = {"en", "ja", "ko", "zh"}
                if src_lang:
                    keep_base.add(src_lang)
                slim_payload["automatic_captions"] = {
                    k: v
                    for k, v in auto_caps.items()
                    if str(k).endswith("-orig")
                    or str(k).split("-")[0].lower() in keep_base
                }
            cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
            cache_dir.mkdir(parents=True, exist_ok=True)
            info_path = cache_dir / f".{video_id}.info.json"
            tmp_path = cache_dir / f".{video_id}.info.json.tmp"
            tmp_path.write_text(json.dumps(slim_payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, info_path)
            return info_path
        except OSError:
            return None

    @staticmethod
    def _build_yt_dlp_source_args(info: YouTubeStreamInfo, *, prefer_info_json: bool = True) -> tuple[list[str], bool]:
        """캐시된 info.json 우선(--load-info-json) 또는 원본 URL 인자를 생성합니다."""
        info_json = getattr(info, "info_json_path", None)
        if prefer_info_json and info_json is not None and Path(info_json).is_file():
            return ["--load-info-json", str(info_json)], True
        args: list[str] = []
        if shutil.which("node"):
            args.extend(["--js-runtimes", "node"])
        args.append(info.webpage_url)
        return args, False

    def _run_yt_dlp_audio_download(
        self,
        info: YouTubeStreamInfo,
        base_args: list[str],
        out_path: Path,
        *,
        timeout_sec: float,
        swallow_errors: bool = False,
    ) -> tuple[bool, Optional[subprocess.CompletedProcess[str]]]:
        """캐시된 info.json 우선 실행 후 실패 시 원본 URL로 1회 폴백하여 오디오를 수신합니다."""
        yt_dlp_bin = self.resolve_yt_dlp_bin()
        last_proc: Optional[subprocess.CompletedProcess[str]] = None
        for prefer_json in (True, False):
            source_args, used_json = self._build_yt_dlp_source_args(info, prefer_info_json=prefer_json)
            cmd = [yt_dlp_bin, "--no-warnings", "--no-playlist", *base_args, "-o", str(out_path), *source_args]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_sec,
                )
            except Exception:
                out_path.unlink(missing_ok=True)
                if not swallow_errors and not used_json:
                    raise
                if not used_json:
                    break
                continue
            last_proc = proc
            if proc.returncode == 0 and _ensure_valid_or_unlink_audio(out_path):
                return True, proc
            out_path.unlink(missing_ok=True)
            if not used_json:
                break
        return False, last_proc

    @staticmethod
    def _format_section_timestamp(sec: float) -> str:
        val = max(0.0, float(sec))
        hours = int(val // 3600)
        rem = val - hours * 3600
        mins = int(rem // 60)
        secs = rem - mins * 60
        return f"{hours:02d}:{mins:02d}:{secs:06.3f}"

    def try_get_cached_audio(self, raw_url: str) -> Optional[Path]:
        """블로킹 없이 로컬 캐시에 완성된 유튜브 오디오 파일이 있는지 반환합니다."""
        info = self.resolve(raw_url)
        if _ensure_valid_or_unlink_audio(info.local_audio_path):
            return info.local_audio_path
        info.local_audio_path = None
        if info.audio_format_id and not info.is_live:
            candidate = self._build_cached_audio_path(info.video_id, info.audio_format_id, info.audio_ext)
            if _ensure_valid_or_unlink_audio(candidate):
                info.local_audio_path = candidate
                return candidate
        return None

    def extract_audio_section_wav(
        self,
        raw_url: str,
        wav_path: Path,
        *,
        audio_extractor: Any,
        start_sec: float,
        duration_sec: float,
        audio_filter: Optional[str] = None,
        wait_cache_sec: float = 1.2,
    ) -> Path:
        """캐시 적중(0.04초) 또는 yt-dlp 부분 구간 고속 추출을 통해 16kHz WAV 청크를 생성합니다.

        전체 오디오 다운로드 완료를 기다리지 않고 첫 구간이나 임의 시크 구간을 즉시 처리하며,
        유튜브 VOD에서 원격 `ffmpeg -ss` 스로틀(수백 초 정지)을 우회합니다.
        """
        info = self.resolve(raw_url)
        wav_path.parent.mkdir(parents=True, exist_ok=True)
        if info.is_live:
            return audio_extractor.extract_wav(
                info.audio_url or info.playback_url,
                wav_path,
                sample_rate=16000,
                audio_filter=audio_filter,
                start_sec=start_sec,
                duration_sec=duration_sec,
            )

        cached = self.try_get_cached_audio(raw_url)
        if cached is not None:
            return audio_extractor.extract_wav(
                cached,
                wav_path,
                sample_rate=16000,
                audio_filter=audio_filter,
                start_sec=start_sec,
                duration_sec=duration_sec,
            )

        # 백그라운드 전체 캐싱이 이미 진행 중이었던 경우에만 짧은 유예 대기 (방금 시작한 Cold 추출은 대기 없이 즉시 구간 추출)
        started_now = bool(self.start_audio_prefetch(info))
        effective_wait = 0.0 if (started_now and (start_sec <= 0.5 or info.duration_sec > 45.0)) else max(0.0, float(wait_cache_sec))
        deadline = time.monotonic() + effective_wait
        while time.monotonic() < deadline:
            time.sleep(0.1)
            cached = self.try_get_cached_audio(raw_url)
            if cached is not None:
                return audio_extractor.extract_wav(
                    cached,
                    wav_path,
                    sample_rate=16000,
                    audio_filter=audio_filter,
                    start_sec=start_sec,
                    duration_sec=duration_sec,
                )

        # 전체 파일이 아직 다운로드 중이면 해당 구간만 yt-dlp --download-sections 로 고속 수신
        s_sec = max(0.0, float(start_sec))
        e_sec = max(s_sec + 0.5, s_sec + float(duration_sec))
        section_spec = f"*{self._format_section_timestamp(s_sec)}-{self._format_section_timestamp(e_sec)}"
        fmt_id = info.audio_format_id or "bestaudio[ext=m4a]/bestaudio"
        clean_ext = re.sub(r"[^a-z0-9]", "", (info.audio_ext or "m4a").lower()) or "m4a"
        slice_path = wav_path.with_suffix(f".slice.{clean_ext}")
        wav_path.parent.mkdir(parents=True, exist_ok=True)
        slice_path.unlink(missing_ok=True)

        try:
            ok, _proc = self._run_yt_dlp_audio_download(
                info,
                ["-f", fmt_id, "--download-sections", section_spec],
                slice_path,
                timeout_sec=60,
                swallow_errors=True,
            )
            if ok:
                return audio_extractor.extract_wav(
                    slice_path,
                    wav_path,
                    sample_rate=16000,
                    audio_filter=audio_filter,
                    start_sec=0.0,
                    duration_sec=duration_sec,
                )
        finally:
            slice_path.unlink(missing_ok=True)

        # 부분 추출 실패 시 전체 오디오 캐시 완료를 대기해 로컬 추출 (원격 ffmpeg 스로틀 방지)
        local_audio = self.ensure_local_audio(raw_url)
        return audio_extractor.extract_wav(
            local_audio,
            wav_path,
            sample_rate=16000,
            audio_filter=audio_filter,
            start_sec=start_sec,
            duration_sec=duration_sec,
        )

    def start_audio_prefetch(self, info: YouTubeStreamInfo) -> bool:
        """원어 오디오 트랙을 백그라운드 스레드에서 미리 다운로드합니다 (중복 실행 방지)."""
        if info.is_live or not info.audio_format_id:
            return False
        if _ensure_valid_or_unlink_audio(info.local_audio_path):
            return False
        info.local_audio_path = None
        with self._guard:
            if info.video_id in self._prefetching_ids:
                return False
            self._prefetching_ids.add(info.video_id)
        thread = threading.Thread(
            target=self._prefetch_audio_worker,
            args=(info.video_id, info.webpage_url),
            daemon=True,
        )
        thread.start()
        return True

    def _prefetch_audio_worker(self, video_id: str, canonical_url: str) -> None:
        try:
            self.ensure_local_audio(canonical_url)
        except Exception:
            pass
        finally:
            with self._guard:
                self._prefetching_ids.discard(video_id)

    def ensure_local_audio(self, raw_url: str) -> Path:
        """유튜브 원어 오디오 트랙을 로컬 캐시에 고속 수신해 FFmpeg 0.03초 추출이 가능하도록 보장합니다."""
        info = self.resolve(raw_url)
        if info.is_live:
            raise YouTubeResolveError("실시간 생방송 스트림은 사전 오디오 캐싱을 지원하지 않습니다.")
        if _ensure_valid_or_unlink_audio(info.local_audio_path):
            self._touch_cache_file(info.local_audio_path)
            return info.local_audio_path
        info.local_audio_path = None

        audio_lock = self._get_audio_lock(info.video_id)
        with audio_lock:
            info = self.resolve(raw_url)
            if _ensure_valid_or_unlink_audio(info.local_audio_path):
                self._touch_cache_file(info.local_audio_path)
                return info.local_audio_path
            info.local_audio_path = None

            fmt_id = info.audio_format_id or "bestaudio[ext=m4a]/bestaudio"
            out_path = self._build_cached_audio_path(info.video_id, fmt_id, info.audio_ext)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if _ensure_valid_or_unlink_audio(out_path):
                self._touch_cache_file(out_path)
                info.local_audio_path = out_path
                return out_path

            part_path = out_path.with_suffix(f".part{out_path.suffix}")
            if part_path.exists():
                part_path.unlink(missing_ok=True)

            ok, proc = self._run_yt_dlp_audio_download(
                info,
                ["-f", fmt_id],
                part_path,
                timeout_sec=180,
                swallow_errors=False,
            )
            if not ok:
                err_detail = ((proc.stderr or proc.stdout or "") if proc is not None else "").strip()
                raise YouTubeResolveError(f"유튜브 오디오 트랙 다운로드 실패: {err_detail[-300:]}")

            os.replace(part_path, out_path)
            self._touch_cache_file(out_path)
            info.local_audio_path = out_path
            self.prune_disk_cache(keep_video_ids={info.video_id})
            return out_path

    def _exec_yt_dlp_json(self, extra_args: list[str], target_url: str, *, timeout_sec: int = 40) -> Dict[str, Any]:
        yt_dlp_bin = self.resolve_yt_dlp_bin()
        cmd = [yt_dlp_bin, "--no-warnings", *extra_args]
        if shutil.which("node"):
            cmd.extend(["--js-runtimes", "node"])
        cmd.append(target_url)

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired as exc:
            raise YouTubeResolveError("유튜브 영상 정보 조회 시간이 초과되었습니다.") from exc
        except OSError as exc:
            raise YouTubeResolveError(f"yt-dlp 실행 실패: {exc}") from exc

        if proc.returncode != 0:
            err_detail = (proc.stderr or proc.stdout or "").strip()
            last_line = err_detail.splitlines()[-1] if err_detail else "알 수 없는 오류"
            raise YouTubeResolveError(f"유튜브 스트림 조회 실패: {last_line}")

        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise YouTubeResolveError(f"yt-dlp JSON 파싱 실패: {exc}") from exc

    def _run_yt_dlp_json(self, canonical_url: str) -> Dict[str, Any]:
        return self._exec_yt_dlp_json(["--no-playlist", "--dump-single-json"], canonical_url, timeout_sec=40)

    def expand_playlist(self, raw_url: str, *, max_items: int = 50) -> list[dict[str, Any]]:
        """유튜브 재생목록 URL을 개별 영상 목록([{source, title, duration_sec, kind}])으로 확장합니다."""
        plist_id = extract_youtube_playlist_id(raw_url)
        if not plist_id:
            vid = extract_youtube_video_id(raw_url)
            if vid:
                return [{"source": f"https://www.youtube.com/watch?v={vid}", "title": vid, "duration_sec": 0.0, "kind": "youtube"}]
            raise YouTubeResolveError(f"유효한 유튜브 재생목록 주소가 아닙니다: {raw_url}")

        playlist_url = f"https://www.youtube.com/playlist?list={plist_id}"
        payload = self._exec_yt_dlp_json(
            ["--flat-playlist", "--dump-single-json", "--playlist-end", str(max(1, int(max_items)))],
            playlist_url,
            timeout_sec=60,
        )
        raw_entries = payload.get("entries") or []
        items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for entry in raw_entries:
            if not isinstance(entry, dict):
                continue
            raw_id = str(entry.get("id") or "").strip()
            entry_url = str(entry.get("webpage_url") or entry.get("url") or "").strip()
            vid = raw_id if _VIDEO_ID_RE.match(raw_id) else (extract_youtube_video_id(entry_url) or "")
            if not vid or vid in seen_ids:
                continue
            seen_ids.add(vid)
            title = str(entry.get("title") or vid).strip()
            if title in {"[Private video]", "[Deleted video]"}:
                continue
            items.append(
                {
                    "source": f"https://www.youtube.com/watch?v={vid}",
                    "title": title,
                    "duration_sec": float(entry.get("duration") or 0.0),
                    "kind": "youtube",
                    "playlist_title": str(payload.get("title") or "").strip(),
                }
            )
            if len(items) >= max_items:
                break
        if not items:
            fallback_vid = extract_youtube_video_id(raw_url)
            if fallback_vid:
                return [{"source": f"https://www.youtube.com/watch?v={fallback_vid}", "title": fallback_vid, "duration_sec": 0.0, "kind": "youtube"}]
            raise YouTubeResolveError("재생목록에서 처리 가능한 영상을 찾지 못했습니다.")
        return items

    def _download_fallback_mp4(
        self, video_id: str, canonical_url: str, *, video_only: bool = False, audio_format_id: str = "",
    ) -> Path:
        yt_dlp_bin = self.resolve_yt_dlp_bin()
        cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        out_path = cache_dir / (f"{video_id}_video.mp4" if video_only else f"{video_id}.mp4")
        if out_path.exists() and out_path.stat().st_size > 0:
            self._touch_cache_file(out_path)
            return out_path

        hls = "bv[protocol^=m3u8][height<=1080][vcodec^=avc1]"
        direct = "bv[height<=1080][vcodec^=avc1]"
        audio = audio_format_id or "ba[ext=m4a]"
        formats = f"{hls}/{direct}" if video_only else f"{hls}+{audio}/{direct}+{audio}/b[ext=mp4]/b"
        cmd = [
            yt_dlp_bin,
            "--no-warnings",
            "--no-playlist",
            "--check-formats",
            "--socket-timeout",
            "15",
            "--retries",
            "2",
            "--fragment-retries",
            "2",
            "--concurrent-fragments",
            "8",
            "-f",
            formats,
            "--merge-output-format",
            "mp4",
            "--remux-video",
            "mp4",
            "-o",
            str(out_path),
        ]
        if shutil.which("node"):
            cmd.extend(["--js-runtimes", "node"])
        cmd.append(canonical_url)

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        if proc.returncode != 0 or not out_path.exists():
            err_detail = (proc.stderr or proc.stdout or "").strip()
            raise YouTubeResolveError(f"유튜브 폴백 캐시 다운로드 실패: {err_detail[-300:]}")
        self._touch_cache_file(out_path)
        self.prune_disk_cache(keep_video_ids={video_id})
        return out_path

    def _resolve_ffmpeg_bin(self) -> Optional[str]:
        configured = getattr(self._settings, "ffmpeg_bin", None)
        if configured:
            p = self._settings.resolve_path(configured)
            if p.exists():
                return str(p)
            found = shutil.which(str(configured))
            if found:
                return found
        return shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")

    def _try_remux_cached_video_and_audio(
        self, video_path: Path, audio_path: Path, out_path: Path
    ) -> Optional[Path]:
        """기존 무음 비디오 캐시(_video.mp4)와 원어 오디오 캐시(_audio.*)를 무손실 리먹싱합니다."""
        if out_path.is_file() and out_path.stat().st_size > 0:
            return out_path
        if not (video_path.is_file() and video_path.stat().st_size > 0):
            return None
        if not (audio_path.is_file() and audio_path.stat().st_size > 0):
            return None
        ffmpeg_bin = self._resolve_ffmpeg_bin()
        if not ffmpeg_bin:
            return None

        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = out_path.with_suffix(".remux.mp4")
        tmp_path.unlink(missing_ok=True)
        cmd = [
            ffmpeg_bin,
            "-y",
            "-i",
            str(video_path),
            "-i",
            str(audio_path),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            "-shortest",
            str(tmp_path),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                os.replace(tmp_path, out_path)
                return out_path
        except (OSError, subprocess.TimeoutExpired):
            pass
        tmp_path.unlink(missing_ok=True)
        return None

    def ensure_local_playback(self, raw_url: str) -> Path:
        """Recover rejected CDN URLs using yt-dlp's tested formats (including HLS) muxed with original audio."""
        info = self.resolve(raw_url)
        if info.is_live:
            raise YouTubeResolveError("실시간 생방송은 로컬 영상 캐싱을 지원하지 않습니다.")
        with self._get_video_lock(info.video_id):
            cache_dir = self._settings.resolve_path(self._settings.youtube_cache_dir)
            muxed_path = cache_dir / f"{info.video_id}.mp4"
            legacy_video_only = cache_dir / f"{info.video_id}_video.mp4"
            if (
                not (muxed_path.is_file() and muxed_path.stat().st_size > 0)
                and info.local_audio_path is not None
                and legacy_video_only.is_file()
                and legacy_video_only.stat().st_size > 0
            ):
                remuxed = self._try_remux_cached_video_and_audio(
                    legacy_video_only, info.local_audio_path, muxed_path
                )
                if remuxed is not None:
                    self._touch_cache_file(remuxed)
                    info.local_fallback_path = remuxed
                    info.paired_audio = False
                    self.prune_disk_cache(keep_video_ids={info.video_id})
                    return remuxed
            try:
                path = self._download_fallback_mp4(
                    info.video_id, info.webpage_url,
                    video_only=False, audio_format_id=info.audio_format_id,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise YouTubeResolveError(f"유튜브 재생 캐시 다운로드 실패: {exc}") from exc
            info.local_fallback_path = path
            info.paired_audio = False
            return path

    def extract_existing_subtitles(
        self,
        raw_url: str,
        *,
        source_lang: str = "ja",
        target_lang: str = "ko",
        allow_auto_captions: bool = True,
        prefer_target_lang: bool = False,
    ):
        """캐시된 .info.json을 활용해 유튜브 공식 CC 또는 자동 자막을 내려받습니다."""
        from core.infra.subtitle.extractor import extract_youtube_subtitle_segments

        info = self.resolve(raw_url)
        if info.info_json_path is None or not info.info_json_path.is_file():
            info = self.resolve(raw_url, force_refresh=True)
        if info.info_json_path is None or not info.info_json_path.is_file():
            return None
        return extract_youtube_subtitle_segments(
            info.info_json_path,
            source_lang=source_lang,
            target_lang=target_lang,
            allow_auto_captions=allow_auto_captions,
            prefer_target_lang=prefer_target_lang,
        )

    def inspect_subtitle_tracks(self, info_or_url: Any) -> dict[str, Any]:
        """유튜브 영상의 공식 CC / 자동 생성 자막 보유 현황을 조회합니다."""
        from core.infra.subtitle.extractor import inspect_youtube_subtitle_tracks

        info = info_or_url if hasattr(info_or_url, "info_json_path") else self.resolve(str(info_or_url))
        return inspect_youtube_subtitle_tracks(getattr(info, "info_json_path", None))

    def get_memory_cache_count(self) -> int:
        """메모리에 캐시된 유튜브 스트림 URL 해석 항목 수를 반환합니다."""
        with self._guard:
            return len(self._cache)

    def clear_memory_cache(self) -> int:
        """인메모리 유튜브 스트림 URL 해석 TTL 캐시를 비웁니다."""
        with self._guard:
            count = len(self._cache)
            self._cache.clear()
            self._prefetching_ids.clear()
            return count
