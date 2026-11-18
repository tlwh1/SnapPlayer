"""FFmpeg / FFprobe 기반 미디어 분석 및 오디오 추출 어댑터."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Optional, Union

from core.domain.interfaces import AudioExtractorInterface
from core.domain.models import MediaInfo
from core.infra.media.youtube_resolver import is_remote_media_url


class FfmpegAudioExtractor(AudioExtractorInterface):
    """FFmpeg CLI를 이용해 영상 메타데이터 조회 및 16kHz 모노 WAV 추출을 수행합니다."""

    def __init__(self, ffmpeg_bin: str = "ffmpeg", ffprobe_bin: str = "ffprobe") -> None:
        self._ffmpeg = ffmpeg_bin
        self._ffprobe = ffprobe_bin

    def probe(self, media_path: Union[Path, str]) -> MediaInfo:
        """ffprobe JSON 출력으로 영상/오디오 스트림 정보를 파싱합니다."""
        media_str = str(media_path)
        remote = is_remote_media_url(media_str)
        local_path = None if remote else Path(media_path)
        if local_path is not None and not local_path.exists():
            raise FileNotFoundError(f"미디어 파일을 찾을 수 없습니다: {media_path}")

        cmd = [
            self._ffprobe,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            media_str,
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ffprobe 실행 실패: {proc.stderr.strip()}")

        data = json.loads(proc.stdout or "{}")
        streams = data.get("streams", [])
        fmt = data.get("format", {})

        duration = float(fmt.get("duration") or 0.0)
        file_size = int(fmt.get("size") or (local_path.stat().st_size if local_path is not None else 0))

        has_audio = False
        audio_codec = ""
        sample_rate = 0
        video_codec = ""
        width = 0
        height = 0

        for stream in streams:
            codec_type = stream.get("codec_type")
            if codec_type == "audio" and not has_audio:
                has_audio = True
                audio_codec = stream.get("codec_name", "")
                sample_rate = int(stream.get("sample_rate") or 0)
            elif codec_type == "video" and not video_codec:
                video_codec = stream.get("codec_name", "")
                width = int(stream.get("width") or 0)
                height = int(stream.get("height") or 0)

        return MediaInfo(
            path=local_path if local_path is not None else Path(media_str),
            duration_sec=duration,
            has_audio=has_audio,
            audio_codec=audio_codec,
            video_codec=video_codec,
            width=width,
            height=height,
            sample_rate=sample_rate,
            file_size_bytes=file_size,
        )

    def extract_wav(
        self,
        media_path: Union[Path, str],
        output_wav_path: Path,
        *,
        sample_rate: int = 16000,
        audio_filter: Optional[str] = None,
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
    ) -> Path:
        """ASR 최적 포맷(16kHz, Mono, 16-bit PCM WAV)으로 오디오를 추출합니다."""
        media_str = str(media_path)
        remote = is_remote_media_url(media_str)
        output_wav_path.parent.mkdir(parents=True, exist_ok=True)

        cmd = [self._ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
        if remote:
            cmd.extend(["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "2"])
        if start_sec is not None and start_sec > 0:
            cmd.extend(["-ss", f"{start_sec:.3f}"])
        cmd.extend(["-i", media_str])
        if duration_sec is not None and duration_sec > 0:
            cmd.extend(["-t", f"{duration_sec:.3f}"])

        cmd.extend(["-vn", "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le"])
        if audio_filter:
            cmd.extend(["-af", audio_filter])
        cmd.append(str(output_wav_path))

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0 or not output_wav_path.exists():
            raise RuntimeError(f"FFmpeg 오디오 추출 실패: {proc.stderr.strip()}")
        return output_wav_path
