"""유튜브 URL 파싱 · 포맷/HLS 점수화 · 오디오 캐시 검증 및 스트림 메타 모델."""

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
    channel_url: str = ""
    channel_avatar: str = ""
    upload_date: str = ""
    view_count: int = 0
    is_live: bool = False
    video_variants: list[Dict[str, Any]] = field(default_factory=list)
    default_quality: str = ""
    recommended_hd_quality: str = ""
    hls_manifest_url: str = ""
    hls_variants: list[Dict[str, Any]] = field(default_factory=list)
    hls_audio_url: str = ""
    language: str = ""
    description: str = ""
    storyboard: Optional[Dict[str, Any]] = None
    dubbed_audio_tracks: list[dict[str, Any]] = field(default_factory=list)

    def public_dubbed_audio_tracks(self) -> list[dict[str, Any]]:
        """업스트림 URL·헤더를 제거한 공개용 유튜브 공식 더빙 오디오 트랙 목록을 반환한다."""
        tracks: list[dict[str, Any]] = []
        for item in self.dubbed_audio_tracks or []:
            if not isinstance(item, dict):
                continue
            lang = str(item.get("lang") or "").strip()
            lang_base = str(item.get("lang_base") or "").strip()
            if not lang_base:
                continue
            tracks.append(
                {
                    "lang": lang or lang_base,
                    "lang_base": lang_base,
                    "label": str(item.get("label") or lang or lang_base).strip(),
                    "role": str(item.get("role") or "dubbed").strip(),
                    "format_id": str(item.get("format_id") or "").strip(),
                    "format_note": str(item.get("format_note") or "").strip(),
                    "ext": str(item.get("ext") or "").strip(),
                    "abr": float(item.get("abr") or 0.0),
                }
            )
        return tracks
    tags: list[str] = field(default_factory=list)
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

    def public_storyboard(self) -> Optional[Dict[str, Any]]:
        """업스트림 URL을 숨기고 프록시 경로만 노출한 호버 미리보기 스토리보드 메타를 반환합니다."""
        sb = self.storyboard
        if not isinstance(sb, dict):
            return None
        sheets = sb.get("sheets") or []
        if not sheets:
            return None
        from urllib.parse import quote

        encoded = quote(self.webpage_url, safe="")
        public_sheets: list[Dict[str, Any]] = []
        for idx, sheet in enumerate(sheets):
            if not isinstance(sheet, dict):
                continue
            public_sheets.append(
                {
                    "url": f"/api/media/youtube-storyboard?url={encoded}&sheet={idx}",
                    "cols": int(sheet.get("cols") or 1),
                    "rows": int(sheet.get("rows") or 1),
                    "count": int(sheet.get("count") or 1),
                    "start_sec": float(sheet.get("start_sec") or 0.0),
                    "end_sec": float(sheet.get("end_sec") or 0.0),
                }
            )
        if not public_sheets:
            return None
        return {
            "kind": "youtube",
            "status": "ready",
            "frame_width": int(sb.get("frame_width") or 160),
            "frame_height": int(sb.get("frame_height") or 90),
            "sheets": public_sheets,
        }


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


_DUBBED_LANG_LABELS: Dict[str, str] = {
    "ko": "한국어",
    "en": "영어",
    "ja": "일본어",
    "zh": "중국어",
    "es": "스페인어",
    "fr": "프랑스어",
    "de": "독일어",
    "pt": "포르투갈어",
    "ru": "러시아어",
    "vi": "베트남어",
    "th": "태국어",
    "id": "인도네시아어",
    "hi": "힌디어",
    "ar": "아랍어",
}


_NON_DUB_NOTE_KEYWORDS: tuple[str, ...] = (
    "original",
    "descriptive",
    "audio description",
    "commentary",
    "화면 해설",
    "음성 해설",
)


def _extract_dubbed_audio_tracks(
    formats: list[Dict[str, Any]],
    *,
    payload: Optional[Dict[str, Any]] = None,
    video_lang: str = "",
) -> list[Dict[str, Any]]:
    """유튜브 영상의 다국어 공식 더빙 오디오 트랙 목록을 언어별로 추출합니다."""
    vid_lang = _lang_base(video_lang)
    best_by_lang: Dict[str, tuple[tuple[int, int, int, float], Dict[str, Any]]] = {}
    for fmt in formats or []:
        if not isinstance(fmt, dict):
            continue
        vcodec = str(fmt.get("vcodec") or "none").lower()
        acodec = str(fmt.get("acodec") or "none").lower()
        proto = str(fmt.get("protocol") or "").lower()
        ext = str(fmt.get("ext") or "m4a").lower()
        url = str(fmt.get("url") or "")
        if not url or vcodec != "none" or acodec == "none":
            continue
        if proto not in {"https", "http"}:
            continue

        raw_lang = str(fmt.get("language") or "").strip()
        lang_base = _lang_base(raw_lang)
        if not lang_base:
            continue

        note = str(fmt.get("format_note") or "").strip()
        note_lower = note.lower()
        if any(kw in note_lower for kw in _NON_DUB_NOTE_KEYWORDS):
            continue
        is_explicit_dubbed = ("dubbed" in note_lower) or ("더빙" in note_lower)
        is_foreign_audio = bool(vid_lang and lang_base != vid_lang)
        if not (is_explicit_dubbed or is_foreign_audio):
            continue

        non_drc = 0 if "drc" in note_lower else 1
        is_m4a = 1 if (ext == "m4a" or "mp4a" in acodec) else 0
        abr = float(fmt.get("abr") or fmt.get("tbr") or 0.0)
        score = (1 if is_explicit_dubbed else 0, non_drc, is_m4a, abr)
        prev = best_by_lang.get(lang_base)
        if prev is None or score > prev[0]:
            label = _DUBBED_LANG_LABELS.get(lang_base) or raw_lang or lang_base
            best_by_lang[lang_base] = (
                score,
                {
                    "lang": raw_lang or lang_base,
                    "lang_base": lang_base,
                    "label": label,
                    "role": "dubbed",
                    "format_id": str(fmt.get("format_id") or "").strip(),
                    "format_note": note,
                    "ext": ext,
                    "abr": round(abr, 1),
                    "url": url,
                    "headers": _extract_fmt_headers(fmt, payload),
                },
            )

    ordered = sorted(
        (entry[1] for entry in best_by_lang.values()),
        key=lambda item: (0 if item["lang_base"] == "ko" else 1, item["lang_base"]),
    )
    return ordered


_STORYBOARD_DOMAIN_SUFFIXES: tuple[str, ...] = (
    "ytimg.com",
    "ggpht.com",
    "googleusercontent.com",
)


def is_valid_storyboard_url(raw_url: str) -> bool:
    """유튜브 CDN 도메인에 속한 스토리보드 이미지 URL인지 검증합니다."""
    clean = str(raw_url or "").strip()
    if not clean:
        return False
    try:
        parsed = urlparse(clean)
    except ValueError:
        return False
    if parsed.scheme not in {"https", "http"}:
        return False
    host = (parsed.hostname or "").lower()
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in _STORYBOARD_DOMAIN_SUFFIXES)


def _extract_storyboard_spec(
    formats: list[Dict[str, Any]],
    *,
    duration_sec: float = 0.0,
) -> Optional[Dict[str, Any]]:
    """yt-dlp 포맷 목록에서 탐색바 미니썸네일용 최적 스토리보드 스프라이트 사양을 추출합니다."""
    candidates: list[tuple[tuple[int, int, int], Dict[str, Any]]] = []
    for fmt in formats or []:
        if not isinstance(fmt, dict):
            continue
        fmt_id = str(fmt.get("format_id") or "").lower()
        vcodec = str(fmt.get("vcodec") or "").lower()
        ext = str(fmt.get("ext") or "").lower()
        if not (vcodec == "images" or ext == "mhtml" or fmt_id.startswith("sb")):
            continue
        width = int(fmt.get("width") or 0)
        height = int(fmt.get("height") or 0)
        rows = int(fmt.get("rows") or 0)
        cols = int(fmt.get("columns") or 0)
        fragments = fmt.get("fragments") or []
        if width <= 0 or height <= 0 or rows <= 0 or cols <= 0 or not isinstance(fragments, list) or not fragments:
            continue

        try:
            fps = float(fmt.get("fps") or 0.0)
        except (TypeError, ValueError):
            fps = 0.0
        capacity = rows * cols
        cursor = 0.0
        sheets: list[Dict[str, Any]] = []
        valid = True
        for frag in fragments:
            if not isinstance(frag, dict):
                continue
            frag_url = str(frag.get("url") or "").strip()
            if not is_valid_storyboard_url(frag_url):
                valid = False
                break
            try:
                frag_dur = float(frag.get("duration") or 0.0)
            except (TypeError, ValueError):
                frag_dur = 0.0
            if frag_dur <= 0.0:
                if fps > 0.0:
                    frag_dur = capacity / fps
                elif len(fragments) == 1 and duration_sec > 0.0:
                    frag_dur = float(duration_sec)
            if frag_dur <= 0.0:
                valid = False
                break
            count = max(1, min(capacity, int(round(frag_dur * fps)))) if fps > 0.0 else capacity
            start_sec = round(cursor, 4)
            end_sec = round(cursor + frag_dur, 4)
            sheets.append(
                {
                    "url": frag_url,
                    "cols": cols,
                    "rows": rows,
                    "count": count,
                    "start_sec": start_sec,
                    "end_sec": end_sec,
                }
            )
            cursor += frag_dur

        if not valid or not sheets:
            continue

        # 30분 이하 일반 영상은 sb0(320x180) 다운샘플 선명도를 우선하고, 초장편은 시트 부담이 적은 sb1(160x90)을 우선 선택
        total_span = cursor if cursor > 0.0 else float(duration_sec or 0.0)
        is_long_vod = max(float(duration_sec or 0.0), total_span) > 1800.0
        total_frames = sum(s["count"] for s in sheets)
        if not is_long_vod:
            if 240 <= width <= 400:
                tier = (4, -width, total_frames)
            elif 160 <= width < 240:
                tier = (3, width, total_frames)
            elif width > 400:
                tier = (2, -width, total_frames)
            else:
                tier = (1, width, total_frames)
        else:
            if 160 <= width < 240:
                tier = (4, width, total_frames)
            elif 240 <= width <= 400:
                tier = (3, -width, total_frames)
            elif width > 400:
                tier = (2, -width, total_frames)
            else:
                tier = (1, width, total_frames)
        candidates.append((tier, {"frame_width": width, "frame_height": height, "sheets": sheets}))

    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


