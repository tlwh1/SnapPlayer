"""실시간 플레이어 배경음(BGM/SFX) 보존 더빙용 비동기 음원 분리 및 디스크 LRU 캐시 서비스."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Union

from core.domain.models import VocalSeparationResult
from core.infra.media.vocal_separator import VocalSeparatorRegistry
from core.logger import get_logger

logger = get_logger("substream.service.vocal_separation")


@dataclass
class _SeparationJobState:
    stem_id: str
    status: str = "queued"  # queued | running | completed | failed
    backend_id: str = "auto"
    model_name: str = ""
    duration_sec: float = 0.0
    error: str = ""
    result: Optional[VocalSeparationResult] = None
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        inst_url = (
            f"/api/audio/separation/{self.stem_id}/instrumental"
            if self.status == "completed" and self.result and self.result.instrumental_path.is_file()
            else None
        )
        voc_url = (
            f"/api/audio/separation/{self.stem_id}/vocals"
            if self.status == "completed" and self.result and self.result.vocals_path and self.result.vocals_path.is_file()
            else None
        )
        return {
            "stem_id": self.stem_id,
            "status": self.status,
            "backend_id": self.result.backend_id if self.result else self.backend_id,
            "model_name": self.result.model_name if self.result else self.model_name,
            "duration_sec": round(self.result.duration_sec if self.result else self.duration_sec, 3),
            "cached": bool(self.result.cached) if self.result else False,
            "instrumental_url": inst_url,
            "vocals_url": voc_url,
            "error": self.error,
        }


class VocalSeparationService:
    """영상 오디오에서 보컬을 제거한 BGM 스템을 비동기 생성·캐싱·서빙하는 서비스."""

    def __init__(
        self,
        registry: VocalSeparatorRegistry,
        cache_dir: Path,
        *,
        ffmpeg_bin: str = "ffmpeg",
        max_cache_bytes: int = 512 * 1024 * 1024,
    ) -> None:
        self._registry = registry
        self._cache_dir = Path(cache_dir)
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._ffmpeg_bin = ffmpeg_bin or "ffmpeg"
        self._max_cache_bytes = max(32 * 1024 * 1024, int(max_cache_bytes))
        self._lock = threading.RLock()
        self._jobs: dict[str, _SeparationJobState] = {}

    @property
    def registry(self) -> VocalSeparatorRegistry:
        return self._registry

    @staticmethod
    def build_stem_id(
        media_identity: str,
        *,
        backend: str = "auto",
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
    ) -> str:
        raw = f"v2|{media_identity.strip()}|{backend.strip().lower()}|{start_sec or 0:.2f}|{duration_sec or 0:.2f}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _find_cached_result(self, stem_id: str, backend_hint: str) -> Optional[VocalSeparationResult]:
        stem_dir = self._cache_dir / stem_id
        if not stem_dir.is_dir():
            return None
        inst_path = None
        voc_path = None
        for ext in (".m4a", ".wav", ".mp3", ".ogg"):
            cand_i = stem_dir / f"instrumental{ext}"
            if cand_i.is_file() and cand_i.stat().st_size > 128:
                inst_path = cand_i
                break
        for ext in (".m4a", ".wav", ".mp3", ".ogg"):
            cand_v = stem_dir / f"vocals{ext}"
            if cand_v.is_file() and cand_v.stat().st_size > 128:
                voc_path = cand_v
                break
        if inst_path is None:
            return None
        try:
            inst_path.touch()
        except OSError:
            pass
        return VocalSeparationResult(
            stem_id=stem_id,
            vocals_path=voc_path,
            instrumental_path=inst_path,
            backend_id=backend_hint,
            model_name="cached",
            duration_sec=0.0,
            cached=True,
        )

    def _extract_stereo_source(
        self,
        media_source: Union[Path, str],
        out_wav: Path,
        *,
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
    ) -> Path:
        ffmpeg_exec = shutil.which(self._ffmpeg_bin) or self._ffmpeg_bin
        cmd = [ffmpeg_exec, "-y", "-hide_banner", "-loglevel", "error"]
        if start_sec is not None and float(start_sec) > 0:
            cmd.extend(["-ss", f"{float(start_sec):.3f}"])
        cmd.extend(["-i", str(media_source)])
        if duration_sec is not None and float(duration_sec) > 0:
            cmd.extend(["-t", f"{float(duration_sec):.3f}"])
        cmd.extend(["-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(out_wav)])
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not out_wav.is_file():
            err = (proc.stderr or "").strip()
            raise RuntimeError(f"분리용 스테레오 오디오 추출 실패: {err or proc.returncode}")
        return out_wav

    def _prune_cache_if_needed(self, keep_stem_id: str = "") -> None:
        try:
            entries: list[tuple[float, int, Path]] = []
            total = 0
            for child in self._cache_dir.iterdir():
                if not child.is_dir():
                    continue
                size = sum(f.stat().st_size for f in child.rglob("*") if f.is_file())
                mtime = child.stat().st_mtime
                entries.append((mtime, size, child))
                total += size
            if total <= self._max_cache_bytes:
                return
            entries.sort(key=lambda item: item[0])
            for _mtime, size, folder in entries:
                if total <= self._max_cache_bytes:
                    break
                if keep_stem_id and folder.name == keep_stem_id:
                    continue
                shutil.rmtree(folder, ignore_errors=True)
                total -= size
        except Exception as exc:
            logger.debug("음원 분리 캐시 정리 중 경고: %s", exc)

    def start_separation(
        self,
        media_source: Union[Path, str],
        *,
        media_identity: str = "",
        backend: str = "auto",
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
        run_async: bool = True,
        source_resolver: Optional[Callable[[], Union[Path, str]]] = None,
    ) -> dict[str, Any]:
        adapter = self._registry.get(backend)
        resolved_backend = adapter.backend_id
        identity = (media_identity or str(media_source)).strip()
        stem_id = self.build_stem_id(
            identity,
            backend=resolved_backend,
            start_sec=start_sec,
            duration_sec=duration_sec,
        )

        with self._lock:
            existing = self._jobs.get(stem_id)
            if existing is not None and existing.status in ("queued", "running", "completed"):
                if existing.status == "completed" and existing.result and existing.result.instrumental_path.is_file():
                    return existing.to_dict()
                if existing.status in ("queued", "running"):
                    return existing.to_dict()

            cached = self._find_cached_result(stem_id, resolved_backend)
            if cached is not None:
                job = _SeparationJobState(
                    stem_id=stem_id,
                    status="completed",
                    backend_id=resolved_backend,
                    model_name=cached.model_name,
                    duration_sec=cached.duration_sec,
                    result=cached,
                )
                self._jobs[stem_id] = job
                return job.to_dict()

            job = _SeparationJobState(
                stem_id=stem_id,
                status="queued",
                backend_id=resolved_backend,
            )
            self._jobs[stem_id] = job

        def _worker() -> None:
            with self._lock:
                job.status = "running"
                job.updated_at = time.time()
            stem_dir = self._cache_dir / stem_id
            stem_dir.mkdir(parents=True, exist_ok=True)
            src_wav = stem_dir / "_input_stereo.wav"
            try:
                actual_src = source_resolver() if source_resolver is not None else media_source
                src_path = Path(actual_src) if not str(actual_src).startswith(("http://", "https://")) else None
                if src_path is not None and src_path.suffix.lower() == ".wav" and not start_sec and not duration_sec:
                    input_for_sep = src_path
                else:
                    input_for_sep = self._extract_stereo_source(
                        actual_src,
                        src_wav,
                        start_sec=start_sec,
                        duration_sec=duration_sec,
                    )
                res = adapter.separate(input_for_sep, stem_dir, stem_id=stem_id)
                with self._lock:
                    job.result = res
                    job.backend_id = res.backend_id
                    job.model_name = res.model_name
                    job.duration_sec = res.duration_sec
                    job.status = "completed"
                    job.updated_at = time.time()
                self._prune_cache_if_needed(keep_stem_id=stem_id)
            except Exception as exc:
                logger.warning("음원 분리 실패(stem=%s, backend=%s): %s", stem_id, resolved_backend, exc)
                with self._lock:
                    job.status = "failed"
                    job.error = str(exc)
                    job.updated_at = time.time()
            finally:
                try:
                    src_wav.unlink(missing_ok=True)
                except OSError:
                    pass

        if run_async:
            t = threading.Thread(target=_worker, name=f"vocal-sep-{stem_id[:8]}", daemon=True)
            t.start()
        else:
            _worker()
        return job.to_dict()

    def get_status(self, stem_id: str) -> Optional[dict[str, Any]]:
        clean_id = (stem_id or "").strip()
        if not clean_id:
            return None
        with self._lock:
            job = self._jobs.get(clean_id)
            if job is not None:
                return job.to_dict()
        cached = self._find_cached_result(clean_id, "cached")
        if cached is not None:
            return _SeparationJobState(
                stem_id=clean_id,
                status="completed",
                backend_id=cached.backend_id,
                result=cached,
            ).to_dict()
        return None

    def get_stem_path(self, stem_id: str, kind: str = "instrumental") -> Optional[Path]:
        clean_id = (stem_id or "").strip()
        clean_kind = (kind or "instrumental").strip().lower()
        if clean_kind not in ("instrumental", "vocals"):
            return None
        with self._lock:
            job = self._jobs.get(clean_id)
            if job is not None and job.result is not None:
                target = job.result.instrumental_path if clean_kind == "instrumental" else job.result.vocals_path
                if target is not None and target.is_file():
                    return target
        stem_dir = self._cache_dir / clean_id
        if not stem_dir.is_dir():
            return None
        for ext in (".m4a", ".wav", ".mp3", ".ogg"):
            cand = stem_dir / f"{clean_kind}{ext}"
            if cand.is_file() and cand.stat().st_size > 128:
                return cand
        return None
