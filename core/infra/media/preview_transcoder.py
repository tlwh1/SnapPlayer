"""브라우저 <video> 미지원 컨테이너/코덱(MKV, AC3, DTS, AVI, HEVC 등) 자동 호환 프록시 서비스."""

from __future__ import annotations

import hashlib
import os
import struct
import subprocess
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Optional

from core.domain.models import MediaInfo
from core.infra.ffmpeg_audio import FfmpegAudioExtractor
from core.logger import get_logger


logger = get_logger("substream.media.preview")

DIRECT_SAFE_CONTAINERS = frozenset({
    ".mp4", ".m4v", ".webm", ".m4a", ".mp3", ".wav", ".ogg", ".aac", ".flac", ".opus",
})
MP4_CTTS_CHECK_CONTAINERS = frozenset({".mp4", ".m4v", ".mov"})
LARGE_FASTSTART_SKIP_BYTES = 512 * 1024 * 1024
BROWSER_SAFE_VIDEO_CODECS = frozenset({"", "h264", "vp8", "vp9", "av1"})
REMUX_COPYABLE_VIDEO_CODECS = frozenset({"", "h264", "vp8", "vp9", "av1", "hevc"})
BROWSER_SAFE_AUDIO_CODECS = frozenset({
    "", "aac", "mp3", "opus", "vorbis", "flac", "alac", "pcm_s16le", "pcm_s24le", "pcm_f32le",
})


def _mp4_has_ctts_atom(media_path: Path) -> Optional[bool]:
    """MP4 컨테이너의 비디오 stbl 박스 안에 ctts(구성 시간 오프셋) 아톰이 있는지 빠르게 확인합니다.

    Returns:
        True: ctts 아톰 존재
        False: moov/stbl 구조를 정상 탐색했으나 ctts 아톰 없음
        None: 파일 열기/파싱 불가(비표준 또는 손상 파일)
    """
    container_boxes = {b"moov", b"trak", b"mdia", b"minf", b"stbl"}
    found_stbl = False
    try:
        file_size = media_path.stat().st_size
        if file_size < 16:
            return None
        with media_path.open("rb") as fp:
            def _scan(start: int, end: int, depth: int = 0) -> bool:
                nonlocal found_stbl
                if depth > 8:
                    return False
                pos = start
                while pos + 8 <= end:
                    fp.seek(pos)
                    hdr = fp.read(8)
                    if len(hdr) < 8:
                        break
                    box_size, box_type = struct.unpack(">I4s", hdr)
                    hdr_len = 8
                    if box_size == 1:
                        ext = fp.read(8)
                        if len(ext) < 8:
                            break
                        box_size = struct.unpack(">Q", ext)[0]
                        hdr_len = 16
                    elif box_size == 0:
                        box_size = end - pos
                    if box_size < hdr_len:
                        break
                    box_end = min(end, pos + box_size)
                    if box_type == b"ctts":
                        return True
                    if box_type == b"stbl":
                        found_stbl = True
                    if box_type in container_boxes:
                        if _scan(pos + hdr_len, box_end, depth + 1):
                            return True
                    pos = box_end
                return False

            if _scan(0, file_size):
                return True
            return False if found_stbl else None
    except OSError:
        return None


def _stream_needs_bframe_pts_repair(media_path: Path, video_codec: str) -> bool:
    """MP4/M4V/MOV H.264·HEVC 스트림이 ctts 없이 B-프레임을 포함해 PTS 역전(화면 흔들림)이 발생하는지 판별합니다."""
    if media_path.suffix.lower() not in MP4_CTTS_CHECK_CONTAINERS:
        return False
    if video_codec not in {"h264", "hevc"}:
        return False

    has_ctts = _mp4_has_ctts_atom(media_path)
    if has_ctts is not False:
        return False

    try:
        import av  # PyAV 헤더 검사(디코딩 없이 SPS has_b_frames 및 패킷 PTS==DTS 빠르게 확인)

        with av.open(str(media_path)) as container:
            if not container.streams.video:
                return False
            vstream = container.streams.video[0]
            if not getattr(vstream.codec_context, "has_b_frames", False):
                return False
            eq_count = 0
            pkt_checked = 0
            for pkt in container.demux(vstream):
                if pkt.dts is None:
                    continue
                pkt_checked += 1
                if pkt.pts == pkt.dts:
                    eq_count += 1
                if pkt_checked >= 12:
                    break
            return pkt_checked > 0 and eq_count == pkt_checked
    except Exception:
        return False


class MediaPreviewService:
    """ffprobe 코덱 분석 기반 고속 리먹스(Video Copy + AAC) 및 H.264 트랜스코딩 캐시."""

    def __init__(
        self,
        cache_dir: Path,
        audio_extractor: FfmpegAudioExtractor,
        *,
        max_cache_bytes: int = 4 * 1024 * 1024 * 1024,
        max_cache_files: int = 12,
    ) -> None:
        self._cache_dir = cache_dir
        self._audio = audio_extractor
        self._ffmpeg = audio_extractor._ffmpeg
        self._max_cache_bytes = max(64 * 1024 * 1024, int(max_cache_bytes))
        self._max_cache_files = max(2, int(max_cache_files))
        self._locks_guard = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._prep_lock = threading.Lock()
        self._prep_jobs: dict[str, dict[str, Any]] = {}
        self._strategy_lock = threading.Lock()
        self._strategy_cache: OrderedDict[tuple[str, int, int, bool], tuple[str, Optional[MediaInfo]]] = OrderedDict()
        self._access_lock = threading.Lock()
        self._last_access_ts: dict[str, float] = {}

    def _record_access(self, path: Path) -> None:
        """HTTP ETag/Last-Modified(st_mtime)를 변경하지 않고 인메모리 LRU 접근 시각만 갱신합니다."""
        with self._access_lock:
            self._last_access_ts[path.name] = time.time()

    def _get_effective_lru_ts(self, path: Path, fallback_mtime: float) -> float:
        with self._access_lock:
            return max(float(fallback_mtime), self._last_access_ts.get(path.name, 0.0))

    def _get_key_lock(self, key: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def _probe_safe(self, media_path: Path) -> Optional[MediaInfo]:
        try:
            return self._audio.probe(media_path)
        except Exception as exc:
            logger.debug("미리보기 ffprobe 생략(직접 서빙 폴백): %s (%s)", media_path.name, exc)
            return None

    def inspect_strategy(self, media_path: Path, *, force_h264: bool = False) -> tuple[str, Optional[MediaInfo]]:
        """미디어 컨테이너·코덱에 따라 direct / remux / transcode_h264 전략을 결정합니다."""
        try:
            resolved = media_path.resolve()
            st = resolved.stat()
            cache_key = (str(resolved).lower(), int(st.st_size), int(st.st_mtime_ns), bool(force_h264))
        except OSError:
            resolved = media_path
            cache_key = None

        if cache_key is not None:
            with self._strategy_lock:
                cached = self._strategy_cache.get(cache_key)
                if cached is not None:
                    self._strategy_cache.move_to_end(cache_key)
                    return cached

        info = self._probe_safe(media_path)
        if info is None:
            return "direct", None

        v_codec = (info.video_codec or "").strip().lower()
        a_codec = (info.audio_codec or "").strip().lower()
        ext = media_path.suffix.lower()

        if force_h264 and v_codec:
            result: tuple[str, Optional[MediaInfo]] = ("transcode_h264", info)
        elif (
            ext in DIRECT_SAFE_CONTAINERS
            and v_codec in BROWSER_SAFE_VIDEO_CODECS
            and a_codec in BROWSER_SAFE_AUDIO_CODECS
        ):
            if _stream_needs_bframe_pts_repair(media_path, v_codec):
                logger.info(
                    "B-프레임 구성 타임스탬프(ctts) 누락 감지 -> 무손실 타임스탬프 보정 리먹스 전환: %s",
                    media_path.name,
                )
                result = ("remux", info)
            else:
                result = ("direct", info)
        elif v_codec in REMUX_COPYABLE_VIDEO_CODECS:
            result = ("remux", info)
        else:
            result = ("transcode_h264", info)

        if cache_key is not None:
            with self._strategy_lock:
                self._strategy_cache[cache_key] = result
                self._strategy_cache.move_to_end(cache_key)
                while len(self._strategy_cache) > 256:
                    self._strategy_cache.popitem(last=False)

        return result

    @staticmethod
    def _build_cache_key(media_path: Path, strategy: str) -> str:
        resolved = media_path.resolve()
        try:
            st = resolved.stat()
            sig = f"{st.st_size}|{st.st_mtime_ns}"
        except OSError:
            sig = "0|0"
        raw = f"{str(resolved).lower()}|{sig}|{strategy}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _run_ffmpeg(
        self,
        cmd: list[str],
        tmp_output: Path,
        final_output: Path,
        *,
        total_duration_sec: float = 0.0,
        progress_cb: Optional[Callable[[float], None]] = None,
    ) -> bool:
        try:
            full_cmd = list(cmd)
            if progress_cb is not None and len(full_cmd) >= 2:
                full_cmd = [*full_cmd[:-1], "-progress", "pipe:1", "-nostats", full_cmd[-1]]
            proc = subprocess.Popen(
                full_cmd,
                stdout=subprocess.PIPE if progress_cb is not None else subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if progress_cb is not None and proc.stdout is not None:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if line.startswith("out_time_us=") and total_duration_sec > 0:
                        try:
                            out_us = int(line.split("=", 1)[1])
                            pct = min(99.0, max(1.0, (out_us / 1_000_000.0 / total_duration_sec) * 100.0))
                            progress_cb(pct)
                        except ValueError:
                            pass
                    elif line.startswith("out_time_ms=") and total_duration_sec > 0:
                        try:
                            out_ms = int(line.split("=", 1)[1])
                            pct = min(99.0, max(1.0, (out_ms / 1_000_000.0 / total_duration_sec) * 100.0))
                            progress_cb(pct)
                        except ValueError:
                            pass
            stderr_out = proc.stderr.read() if proc.stderr is not None else ""
            ret = proc.wait()
            if ret == 0 and tmp_output.is_file() and tmp_output.stat().st_size > 0:
                os.replace(tmp_output, final_output)
                return True
            logger.warning("FFmpeg 미리보기 변환 실패(code=%s): %s", ret, stderr_out[-500:])
        except Exception as exc:
            logger.warning("FFmpeg 미리보기 변환 예외: %s", exc)
        if tmp_output.exists():
            try:
                tmp_output.unlink()
            except OSError:
                pass
        return False

    def _remux_to_mp4(
        self,
        media_path: Path,
        info: MediaInfo,
        tmp_output: Path,
        final_output: Path,
        *,
        progress_cb: Optional[Callable[[float], None]] = None,
    ) -> bool:
        v_codec = (info.video_codec or "").strip().lower()
        a_codec = (info.audio_codec or "").strip().lower()
        needs_pts_repair = _stream_needs_bframe_pts_repair(media_path, v_codec)

        cmd = [
            self._ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(media_path),
            "-map", "0:v:0?", "-map", "0:a:0?",
            "-sn", "-dn",
        ]
        if v_codec:
            cmd.extend(["-c:v", "copy"])
            if needs_pts_repair and v_codec in {"h264", "hevc"}:
                # B-프레임 ctts 누락 스트림은 재인코딩 없이 비트스트림 POC 순서대로 PTS를 재계산
                cmd.extend(["-bsf:v", "dts2pts"])
            if v_codec == "hevc":
                cmd.extend(["-tag:v", "hvc1"])
        if info.has_audio:
            if a_codec in BROWSER_SAFE_AUDIO_CODECS:
                cmd.extend(["-c:a", "copy"])
            else:
                cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ac", "2"])
        try:
            src_size = media_path.stat().st_size
        except OSError:
            src_size = 0
        # 512MB 초과 대용량 파일은 +faststart 2차 디스크 복사를 생략해 리먹스 시간을 절반으로 단축
        if src_size <= LARGE_FASTSTART_SKIP_BYTES:
            cmd.extend(["-movflags", "+faststart"])
        cmd.append(str(tmp_output))
        return self._run_ffmpeg(
            cmd,
            tmp_output,
            final_output,
            total_duration_sec=info.duration_sec,
            progress_cb=progress_cb,
        )

    def _transcode_h264(
        self,
        media_path: Path,
        info: MediaInfo,
        tmp_output: Path,
        final_output: Path,
        *,
        progress_cb: Optional[Callable[[float], None]] = None,
    ) -> bool:
        audio_args = ["-c:a", "aac", "-b:a", "192k", "-ac", "2"] if info.has_audio else ["-an"]
        base_in = [self._ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(media_path), "-map", "0:v:0?", "-map", "0:a:0?", "-sn", "-dn"]

        # RTX/CUDA 환경에서는 NVENC 고속 인코딩을 우선 시도하고 실패 시 libx264로 자동 폴백
        nvenc_cmd = [
            *base_in,
            "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23", "-pix_fmt", "yuv420p",
            *audio_args,
            "-movflags", "+faststart",
            str(tmp_output),
        ]
        if self._run_ffmpeg(
            nvenc_cmd,
            tmp_output,
            final_output,
            total_duration_sec=info.duration_sec,
            progress_cb=progress_cb,
        ):
            return True

        x264_cmd = [
            *base_in,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            *audio_args,
            "-movflags", "+faststart",
            str(tmp_output),
        ]
        return self._run_ffmpeg(
            x264_cmd,
            tmp_output,
            final_output,
            total_duration_sec=info.duration_sec,
            progress_cb=progress_cb,
        )

    def _prune_cache(self, keep_path: Path) -> None:
        if not self._cache_dir.is_dir():
            return
        entries: list[tuple[float, int, Path]] = []
        total_bytes = 0
        for p in self._cache_dir.glob("*.mp4"):
            if p.name.endswith(".tmp.mp4"):
                continue
            try:
                st = p.stat()
                entries.append((self._get_effective_lru_ts(p, st.st_mtime), st.st_size, p))
                total_bytes += st.st_size
            except OSError:
                continue

        entries.sort(key=lambda item: item[0])
        while (len(entries) > self._max_cache_files or total_bytes > self._max_cache_bytes) and entries:
            _, size, oldest = entries.pop(0)
            if oldest == keep_path:
                continue
            try:
                oldest.unlink()
                total_bytes -= size
                with self._access_lock:
                    self._last_access_ts.pop(oldest.name, None)
            except OSError:
                pass

    def resolve_preview_file(
        self,
        media_path: Path,
        *,
        force_h264: bool = False,
        progress_cb: Optional[Callable[[float], None]] = None,
    ) -> tuple[Path, str]:
        """재생 가능한 로컬 파일 경로와 변환 모드(direct | remux | transcode_h264)를 반환합니다."""
        strategy, info = self.inspect_strategy(media_path, force_h264=force_h264)
        if strategy == "direct" or info is None:
            return media_path, "direct"

        self._cache_dir.mkdir(parents=True, exist_ok=True)
        cache_key = self._build_cache_key(media_path, strategy)
        cached_mp4 = self._cache_dir / f"{cache_key}.mp4"
        lock = self._get_key_lock(cache_key)

        with lock:
            if cached_mp4.is_file() and cached_mp4.stat().st_size > 0:
                # st_mtime을 건드리면 FileResponse ETag가 매 Range 요청마다 바뀌어 If-Range 시크가 200 전체 재전송으로 깨진다.
                self._record_access(cached_mp4)
                return cached_mp4, strategy

            tmp_mp4 = self._cache_dir / f"{cache_key}.tmp.mp4"
            if strategy == "remux":
                if self._remux_to_mp4(media_path, info, tmp_mp4, cached_mp4, progress_cb=progress_cb):
                    self._record_access(cached_mp4)
                    self._prune_cache(cached_mp4)
                    return cached_mp4, "remux"
                logger.info("리먹스 실패로 H.264 트랜스코딩 폴백 전환: %s", media_path.name)

            if self._transcode_h264(media_path, info, tmp_mp4, cached_mp4, progress_cb=progress_cb):
                self._record_access(cached_mp4)
                self._prune_cache(cached_mp4)
                return cached_mp4, "transcode_h264"

        return media_path, "direct"

    def get_prepare_status(self, media_path: Path, *, force_h264: bool = False) -> dict[str, Any]:
        """미리보기 호환 변환(리먹스/H.264) 준비 상태를 반환합니다."""
        strategy, info = self.inspect_strategy(media_path, force_h264=force_h264)
        if strategy == "direct" or info is None:
            return {"state": "ready", "strategy": "direct", "percent": 100.0, "message": "직접 재생 가능"}

        cache_key = self._build_cache_key(media_path, strategy)
        cached_mp4 = self._cache_dir / f"{cache_key}.mp4"
        if cached_mp4.is_file() and cached_mp4.stat().st_size > 0:
            return {"state": "ready", "strategy": strategy, "percent": 100.0, "message": "변환 캐시 준비 완료"}

        with self._prep_lock:
            job = self._prep_jobs.get(cache_key)
            if job is not None:
                return dict(job)
        return {
            "state": "needed",
            "strategy": strategy,
            "percent": 0.0,
            "message": "리먹스 대기 중" if strategy == "remux" else "H.264 트랜스코딩 대기 중",
        }

    def start_prepare(self, media_path: Path, *, force_h264: bool = False) -> dict[str, Any]:
        """필요한 경우 백그라운드로 미리보기 호환 변환을 시작하고 현재 상태를 반환합니다."""
        strategy, info = self.inspect_strategy(media_path, force_h264=force_h264)
        if strategy == "direct" or info is None:
            return {"state": "ready", "strategy": "direct", "percent": 100.0, "message": "직접 재생 가능"}

        cache_key = self._build_cache_key(media_path, strategy)
        cached_mp4 = self._cache_dir / f"{cache_key}.mp4"
        if cached_mp4.is_file() and cached_mp4.stat().st_size > 0:
            return {"state": "ready", "strategy": strategy, "percent": 100.0, "message": "변환 캐시 준비 완료"}

        with self._prep_lock:
            existing = self._prep_jobs.get(cache_key)
            if existing and existing.get("state") == "running":
                return dict(existing)
            initial = {
                "state": "running",
                "strategy": strategy,
                "percent": 0.0,
                "message": "MP4 컨테이너 리먹스 중..." if strategy == "remux" else "H.264/AAC 호환 변환 중...",
            }
            self._prep_jobs[cache_key] = initial

        def _on_progress(pct: float) -> None:
            with self._prep_lock:
                job = self._prep_jobs.get(cache_key)
                if job and job.get("state") == "running":
                    rounded = round(float(pct), 1)
                    job["percent"] = rounded
                    label = "MP4 컨테이너 리먹스 중" if strategy == "remux" else "H.264/AAC 호환 변환 중"
                    job["message"] = f"{label}... {rounded:.0f}%"

        def _worker() -> None:
            try:
                _, resolved_mode = self.resolve_preview_file(
                    media_path,
                    force_h264=force_h264,
                    progress_cb=_on_progress,
                )
                with self._prep_lock:
                    self._prep_jobs[cache_key] = {
                        "state": "ready",
                        "strategy": resolved_mode,
                        "percent": 100.0,
                        "message": "호환 스트림 준비 완료",
                    }
            except Exception as exc:
                with self._prep_lock:
                    self._prep_jobs[cache_key] = {
                        "state": "error",
                        "strategy": strategy,
                        "percent": 0.0,
                        "message": f"호환 변환 실패: {exc}",
                    }

        threading.Thread(
            target=_worker,
            name=f"preview-prep-{cache_key[:8]}",
            daemon=True,
        ).start()
        return dict(initial)

    def get_cache_stats(self) -> dict[str, int]:
        """호환 미리보기(리먹스/트랜스코딩) 캐시 파일 수와 총 바이트 수를 반환합니다."""
        if not self._cache_dir.is_dir():
            return {"files": 0, "bytes": 0}
        files = 0
        total_bytes = 0
        for p in self._cache_dir.iterdir():
            if not p.is_file():
                continue
            try:
                total_bytes += int(p.stat().st_size)
                files += 1
            except OSError:
                continue
        return {"files": files, "bytes": total_bytes}

    def clear_cache(self) -> dict[str, int]:
        """진행 중이 아닌 미리보기 호환 캐시 파일과 준비 작업 상태를 비웁니다."""
        with self._prep_lock:
            active_keys = {
                k for k, job in self._prep_jobs.items() if job.get("state") == "running"
            }
            for k in list(self._prep_jobs):
                if k not in active_keys:
                    self._prep_jobs.pop(k, None)

        if not self._cache_dir.is_dir():
            return {"cleared_files": 0, "freed_bytes": 0}

        cleared_files = 0
        freed_bytes = 0
        for p in list(self._cache_dir.iterdir()):
            if not p.is_file():
                continue
            stem = p.stem.split(".")[0]
            if stem in active_keys:
                continue
            try:
                size = int(p.stat().st_size)
                p.unlink()
                cleared_files += 1
                freed_bytes += size
                with self._access_lock:
                    self._last_access_ts.pop(p.name, None)
            except OSError:
                continue
        return {"cleared_files": cleared_files, "freed_bytes": freed_bytes}
