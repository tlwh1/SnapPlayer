"""FFmpeg 기반 무손실 영상 + 자막(소프트 자막 트랙) 병합 유틸리티."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from errno import EMLINK, ENOSYS, EOPNOTSUPP, EPERM
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional

from core.domain.models import SubtitleSegment
from core.infra.subtitle.writers import get_subtitle_writer
from core.logger import get_logger


logger = get_logger("substream.subtitle.muxer")

_ISO639_2_LANG_MAP: dict[str, str] = {
    "ko": "kor",
    "kor": "kor",
    "ja": "jpn",
    "jp": "jpn",
    "jpn": "jpn",
    "en": "eng",
    "eng": "eng",
    "zh": "zho",
    "zh-cn": "zho",
    "zh-tw": "zho",
    "zho": "zho",
}

_MP4_COMPAT_EXTS = {".mp4", ".m4v", ".mov"}
_MKV_COMPAT_EXTS = {".mkv"}


@dataclass(frozen=True)
class SubtitleMuxResult:
    """영상 + 자막 무손실 병합 결과 메타데이터."""

    output_path: Path
    container: str
    subtitle_codec: str
    ffmpeg_cmd: list[str]


def resolve_mux_target_spec(
    video_path: Path,
    *,
    requested_container: str = "auto",
) -> tuple[str, str]:
    """입력 영상 확장자와 요청 컨테이너로부터 (출력 확장자, 자막 코덱)을 결정합니다."""
    req = (requested_container or "auto").strip().lower().lstrip(".")
    if req == "mp4":
        return ".mp4", "mov_text"
    if req == "mkv":
        return ".mkv", "srt"

    src_ext = video_path.suffix.lower()
    if src_ext in _MP4_COMPAT_EXTS:
        return src_ext, "mov_text"
    if src_ext in _MKV_COMPAT_EXTS:
        return ".mkv", "srt"
    # .avi, .ts, .wmv, .flv, .webm 등은 자막 트랙 호환성이 가장 높은 .mkv로 승격합니다.
    return ".mkv", "srt"


def resolve_iso639_2_language(lang_code: str) -> str:
    """2자리 언어 코드를 FFmpeg 스트림 메타데이터용 ISO 639-2 3자리 코드로 변환합니다."""
    key = (lang_code or "ko").strip().lower()
    if key in _ISO639_2_LANG_MAP:
        return _ISO639_2_LANG_MAP[key]
    if len(key) == 3 and key.isalpha():
        return key
    return "und"


def build_default_mux_output_path(
    video_path: Path,
    output_dir: Path,
    *,
    stem: Optional[str] = None,
    requested_container: str = "auto",
) -> tuple[Path, str]:
    """원본 파일을 덮어쓰지 않는 안전한 `*_sub.<ext>` 병합 파일 경로와 자막 코덱을 반환합니다."""
    ext, sub_codec = resolve_mux_target_spec(video_path, requested_container=requested_container)
    base_stem = (stem or video_path.stem).strip() or "video"
    if base_stem.lower().endswith("_sub"):
        candidate_name = f"{base_stem}{ext}"
    else:
        candidate_name = f"{base_stem}_sub{ext}"
    return (output_dir / candidate_name), sub_codec


def _publish_mux_output(staged: Path, target: Path, *, preserve_existing: bool) -> Path:
    if not preserve_existing:
        return staged.replace(target)

    candidate = target
    number = 2
    while True:
        try:
            if os.name == "nt":
                staged.rename(candidate)
            else:
                try:
                    os.link(staged, candidate)
                except OSError as exc:
                    if exc.errno not in {EMLINK, ENOSYS, EOPNOTSUPP, EPERM}:
                        raise
                    # Filesystems without hard links can still reserve a name without overwriting it.
                    with candidate.open("xb"):
                        pass
                    try:
                        staged.replace(candidate)
                    except OSError:
                        candidate.unlink(missing_ok=True)
                        raise
            return candidate
        except FileExistsError:
            candidate = target.with_name(f"{target.stem}-{number}{target.suffix}")
            number += 1


def mux_subtitle_into_video(
    video_path: Path,
    subtitle_path: Path,
    output_path: Path,
    *,
    ffmpeg_bin: str = "ffmpeg",
    container: str = "auto",
    subtitle_lang: str = "ko",
    subtitle_title: str = "SubStream AI",
    preserve_existing: bool = False,
) -> SubtitleMuxResult:
    """재인코딩 없이(`-c:v copy -c:a copy`) 영상에 자막 트랙을 무손실 병합합니다."""
    src_video = Path(video_path).resolve()
    src_sub = Path(subtitle_path).resolve()
    if not src_video.is_file():
        raise FileNotFoundError(f"병합할 원본 영상 파일이 없습니다: {src_video}")
    if not src_sub.is_file():
        raise FileNotFoundError(f"병합할 자막 파일이 없습니다: {src_sub}")

    out_target = Path(output_path).resolve()
    ext, sub_codec = resolve_mux_target_spec(
        src_video,
        requested_container=container if container != "auto" else out_target.suffix or "auto",
    )
    if out_target.suffix.lower() != ext:
        out_target = out_target.with_suffix(ext)
    if out_target == src_video:
        out_target = out_target.with_name(f"{out_target.stem}_sub{ext}")

    out_target.parent.mkdir(parents=True, exist_ok=True)

    iso_lang = resolve_iso639_2_language(subtitle_lang)
    cmd = [
        ffmpeg_bin,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src_video),
        "-i",
        str(src_sub),
        "-map",
        "0:v",
        "-map",
        "0:a?",
        "-map",
        "1:0",
        "-c:v",
        "copy",
        "-c:a",
        "copy",
        "-c:s",
        sub_codec,
        "-metadata:s:s:0",
        f"language={iso_lang}",
        "-metadata:s:s:0",
        f"title={subtitle_title}",
        "-disposition:s:0",
        "default",
    ]
    if ext in _MP4_COMPAT_EXTS:
        cmd.extend(["-movflags", "+faststart"])
    with TemporaryDirectory(prefix=".snapplayer-mux-", dir=out_target.parent) as work_dir:
        tmp_output = Path(work_dir) / f"video{ext}"
        cmd.append(str(tmp_output))
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0 or not tmp_output.is_file() or tmp_output.stat().st_size == 0:
            detail = (proc.stderr or proc.stdout or "알 수 없는 FFmpeg 오류").strip()
            raise RuntimeError(f"영상+자막 무손실 병합 실패: {detail}")
        out_target = _publish_mux_output(tmp_output, out_target, preserve_existing=preserve_existing)
    logger.info(
        "영상+자막 무손실 병합 완료: video=%s, sub=%s -> %s (codec=%s)",
        src_video.name,
        src_sub.name,
        out_target,
        sub_codec,
    )
    return SubtitleMuxResult(
        output_path=out_target,
        container=ext.lstrip("."),
        subtitle_codec=sub_codec,
        ffmpeg_cmd=cmd,
    )


def mux_segments_into_video(
    video_path: Path,
    segments: list[SubtitleSegment],
    output_dir: Path,
    *,
    stem: Optional[str] = None,
    existing_srt_path: Optional[Path] = None,
    ffmpeg_bin: str = "ffmpeg",
    container: str = "auto",
    subtitle_lang: str = "ko",
    bilingual: bool = False,
    subtitle_title: str = "SubStream AI",
    include_speaker: bool = True,
    preserve_existing: bool = False,
) -> SubtitleMuxResult:
    """자막 세그먼트 목록(또는 기존 .srt)을 이용해 영상과 무손실 병합 파일을 생성합니다."""
    if not segments and (existing_srt_path is None or not Path(existing_srt_path).is_file()):
        raise ValueError("병합할 자막 세그먼트가 없습니다.")

    src_video = Path(video_path).resolve()
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    target_path, _ = build_default_mux_output_path(
        src_video,
        out_dir,
        stem=stem,
        requested_container=container,
    )

    srt_path = Path(existing_srt_path).resolve() if existing_srt_path else None
    def mux(subtitle: Path) -> SubtitleMuxResult:
        return mux_subtitle_into_video(
            src_video,
            subtitle,
            target_path,
            ffmpeg_bin=ffmpeg_bin,
            container=container,
            subtitle_lang=subtitle_lang,
            subtitle_title=subtitle_title,
            preserve_existing=preserve_existing,
        )

    if srt_path is not None and srt_path.is_file():
        return mux(srt_path)
    with TemporaryDirectory(prefix=".snapplayer-srt-", dir=out_dir) as work_dir:
        srt_path = Path(work_dir) / "subtitles.srt"
        get_subtitle_writer("srt").write(
            segments,
            srt_path,
            bilingual=bilingual,
            title=stem or src_video.stem,
            include_speaker=include_speaker,
        )
        return mux(srt_path)
