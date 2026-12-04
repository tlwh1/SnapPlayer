"""실시간 자막 스트리밍 청크·구간·배치 스케줄러 및 백그라운드 오디오 프리페처."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Union

from core.domain.interfaces import AudioExtractorInterface
from core.logger import get_logger


logger = get_logger("substream.service.live_player")


@dataclass(frozen=True)
class _BatchPolicy:
    """재생·버퍼·일시정지·백필 상태에 따라 선택되는 스마트 배치 정책."""

    target_count: int
    max_chars: int
    deadline_sec: float
    label: str


class AdaptiveBatchScheduler:
    """초저지연·긴급추격·균형·고속(일시정지/백필) 상태를 넘나드는 상황 적응형 배치 스케줄러."""

    def __init__(self, schedule: Optional[list[int] | tuple[int, ...]] = None) -> None:
        raw = [int(x) for x in (schedule or [2, 4, 8]) if int(x) > 0]
        self._schedule: tuple[int, ...] = tuple(raw) if raw else (2, 4, 8)
        self._stage_idx: int = 0

    def current_target(self) -> int:
        """현재 단계의 기본 목표 배치 문장 수를 반환합니다."""
        idx = min(self._stage_idx, len(self._schedule) - 1)
        return self._schedule[idx]

    def advance(self) -> int:
        """배치 완료 후 다음 단계로 승격하고 새 배치 크기를 반환합니다."""
        if self._stage_idx < len(self._schedule) - 1:
            self._stage_idx += 1
        return self.current_target()

    def reset(self) -> None:
        """탐색(스킵) 직후 초고속 첫 자막 출력을 위해 배치 크기를 초기 단계(2문장)로 리셋합니다."""
        self._stage_idx = 0

    def select_policy(
        self,
        *,
        effective_ahead_sec: float,
        is_paused: bool = False,
        is_backfill: bool = False,
    ) -> _BatchPolicy:
        """버퍼 여유·재생/일시정지·백필 여부에 맞춰 최적의 문장/문자/대기 한도 정책을 선택합니다."""
        if self._stage_idx == 0 and not is_backfill:
            first_target = min(2, self._schedule[0])
            return _BatchPolicy(
                target_count=first_target,
                max_chars=160,
                deadline_sec=1.2,
                label=f"초저지연 {first_target}문장",
            )

        if is_paused or is_backfill:
            return _BatchPolicy(
                target_count=12,
                max_chars=480,
                deadline_sec=8.0,
                label="고속 12문장",
            )

        if self._stage_idx == 1:
            mid_target = self._schedule[1] if len(self._schedule) > 1 else self.current_target()
            return _BatchPolicy(
                target_count=mid_target,
                max_chars=240,
                deadline_sec=4.0,
                label=f"균형 {mid_target}문장",
            )

        if effective_ahead_sec < 8.0:
            return _BatchPolicy(
                target_count=2,
                max_chars=160,
                deadline_sec=2.0,
                label="긴급 추격 2문장",
            )

        if effective_ahead_sec < 20.0:
            return _BatchPolicy(
                target_count=4,
                max_chars=240,
                deadline_sec=4.0,
                label="균형 4문장",
            )

        if effective_ahead_sec >= 60.0:
            return _BatchPolicy(
                target_count=12,
                max_chars=480,
                deadline_sec=8.0,
                label="고속 12문장",
            )

        std_target = self.current_target()
        return _BatchPolicy(
            target_count=std_target,
            max_chars=340,
            deadline_sec=6.0,
            label=f"표준 {std_target}문장",
        )

    def should_flush(
        self,
        *,
        pending_count: int,
        total_chars: int,
        wait_elapsed_sec: float,
        first_start_sec: Optional[float],
        playback_sec: float,
        effective_ahead_sec: float,
        is_paused: bool = False,
        is_backfill: bool = False,
    ) -> tuple[bool, _BatchPolicy, str]:
        """문장 수·누적 글자수·재생 임박·대기 상한을 평가해 즉시 번역 플러시 여부를 반환합니다."""
        policy = self.select_policy(
            effective_ahead_sec=effective_ahead_sec,
            is_paused=is_paused,
            is_backfill=is_backfill,
        )
        if pending_count <= 0:
            return False, policy, ""
        if pending_count >= policy.target_count:
            return True, policy, "count"
        if total_chars >= policy.max_chars:
            return True, policy, "chars"
        if (
            not is_paused
            and not is_backfill
            and self._stage_idx >= 1
            and first_start_sec is not None
            and (first_start_sec - playback_sec) <= 3.5
        ):
            return True, policy, "proximity"
        if not is_paused and not is_backfill and wait_elapsed_sec >= policy.deadline_sec:
            return True, policy, "deadline"
        return False, policy, ""


class IntervalTracker:
    """처리 완료된 영상 타임라인 구간을 병합·조회하는 순수 도메인 유틸리티."""

    def __init__(self, merge_tolerance_sec: float = 0.05) -> None:
        self._tol = merge_tolerance_sec
        self._intervals: list[list[float]] = []

    def add(self, start_sec: float, end_sec: float) -> list[tuple[float, float]]:
        """구간을 추가하고 겹치거나 인접한 구간을 병합합니다."""
        s = max(0.0, float(start_sec))
        e = float(end_sec)
        if e <= s:
            return self.as_tuples()

        self._intervals.append([s, e])
        self._intervals.sort(key=lambda iv: (iv[0], iv[1]))

        merged: list[list[float]] = []
        for iv in self._intervals:
            if not merged or iv[0] > merged[-1][1] + self._tol:
                merged.append([iv[0], iv[1]])
            else:
                merged[-1][1] = max(merged[-1][1], iv[1])
        self._intervals = merged
        return self.as_tuples()

    def is_covered(self, position_sec: float, left_tol_sec: float = 0.25) -> bool:
        """지정 시각이 이미 자막 처리된 구간 내부에 있는지 확인합니다."""
        pos = max(0.0, float(position_sec))
        for s, e in self._intervals:
            if s - left_tol_sec <= pos < e - 0.05:
                return True
        return False

    def next_uncovered_from(
        self,
        start_pos_sec: float,
        horizon_sec: float,
        extra_covered: Optional[tuple[float, float]] = None,
        *,
        min_gap_sec: float = 0.0,
    ) -> Optional[tuple[float, float]]:
        """start_pos_sec 이후 [start_pos_sec, horizon_sec) 내에서 가장 먼저 처리할 미처리 구간 경계를 반환합니다.

        반환값 `(uncovered_start, limit_end)` 에서 `limit_end`는 `horizon_sec` 또는 다음 이미 처리된 구간의 시작입니다.
        전체가 이미 커버되었으면 `None`을 반환합니다.
        `extra_covered` 가 주어지면 상태를 변경하지 않고 해당 진행 중 구간까지 합산해 다음 미처리 구간을 시뮬레이션합니다.
        `min_gap_sec`보다 짧은 빈 구간은 건너뛰고 다음 구간을 찾습니다.
        """
        cursor = max(0.0, float(start_pos_sec))
        limit = max(cursor, float(horizon_sec))
        if limit <= cursor + 0.05:
            return None

        intervals = self._intervals
        if extra_covered is not None and extra_covered[1] > extra_covered[0]:
            temp = [[float(s), float(e)] for s, e in self._intervals]
            temp.append([max(0.0, float(extra_covered[0])), float(extra_covered[1])])
            temp.sort(key=lambda iv: (iv[0], iv[1]))
            merged: list[list[float]] = []
            for iv in temp:
                if not merged or iv[0] > merged[-1][1] + self._tol:
                    merged.append(iv)
                else:
                    merged[-1][1] = max(merged[-1][1], iv[1])
            intervals = merged

        for s, e in intervals:
            if e <= cursor + 0.05:
                continue
            gap_end = min(limit, s)
            if gap_end > cursor + 0.05 and gap_end - cursor >= min_gap_sec:
                return (cursor, gap_end)
            cursor = e
            if cursor >= limit - 0.05:
                return None

        return (cursor, limit) if cursor < limit - 0.05 and limit - cursor >= min_gap_sec else None

    def buffered_ahead(self, position_sec: float) -> float:
        """현재 재생 위치부터 끊김 없이 확보된 전방 자막 길이(초)를 반환합니다."""
        pos = max(0.0, float(position_sec))
        for s, e in self._intervals:
            if s - 0.25 <= pos < e:
                return max(0.0, e - pos)
        return 0.0

    def covered_span_in_range(self, start_sec: float, end_sec: float) -> float:
        """[start_sec, end_sec] 범위 안에서 이미 커버된 총 시간(초)을 반환합니다."""
        lo = max(0.0, float(start_sec))
        hi = max(lo, float(end_sec))
        if hi <= lo:
            return 0.0
        total = 0.0
        for s, e in self._intervals:
            ov_s = max(lo, s)
            ov_e = min(hi, e)
            if ov_e > ov_s:
                total += ov_e - ov_s
        return min(hi - lo, total)

    def as_tuples(self) -> list[tuple[float, float]]:
        return [(s, e) for s, e in self._intervals]

    def to_list(self) -> list[dict[str, float]]:
        return [{"start_sec": round(s, 2), "end_sec": round(e, 2)} for s, e in self._intervals]


@dataclass
class _ChunkPlan:
    chunk_start: float
    chunk_end: float
    epoch_gen: int
    is_epoch_first: bool
    is_backfill: bool = False
    use_bulk_pipeline: bool = False


class _AudioPrefetcher:
    """다음 청크 WAV 추출을 CPU 백그라운드 스레드에서 선행 수행하는 프리페처."""

    def __init__(self, audio_extractor: AudioExtractorInterface) -> None:
        self._audio = audio_extractor
        self._lock = threading.Lock()
        self._key: Optional[tuple[int, float, float]] = None
        self._wav_path: Optional[Path] = None
        self._thread: Optional[threading.Thread] = None
        self._ok: bool = False

    @staticmethod
    def _make_key(epoch_gen: int, chunk_start: float, chunk_end: float) -> tuple[int, float, float]:
        return (int(epoch_gen), round(float(chunk_start), 2), round(float(chunk_end), 2))

    def start_prefetch(
        self,
        *,
        epoch_gen: int,
        chunk_start: float,
        chunk_end: float,
        video_path: Union[Path, str],
        wav_path: Path,
        audio_filter: Optional[str],
        extract_start: float,
        extract_dur: float,
        chunk_extractor: Optional[Callable[[Path, Optional[str], float, float], Optional[Path]]] = None,
    ) -> None:
        key = self._make_key(epoch_gen, chunk_start, chunk_end)
        with self._lock:
            if self._key == key and self._thread is not None:
                return
            self._key = key
            self._wav_path = wav_path
            self._ok = False

            def _run() -> None:
                ok = False
                try:
                    if chunk_extractor is not None:
                        extracted = chunk_extractor(
                            wav_path,
                            audio_filter,
                            extract_start,
                            extract_dur,
                        )
                        ok = bool(extracted and Path(extracted).exists())
                    else:
                        self._audio.extract_wav(
                            video_path,
                            wav_path,
                            sample_rate=16000,
                            audio_filter=audio_filter,
                            start_sec=extract_start,
                            duration_sec=extract_dur,
                        )
                        ok = wav_path.exists()
                except Exception as exc:
                    logger.debug("백그라운드 오디오 프리페치 생략 (%s): %s", wav_path.name, exc)
                    ok = False
                with self._lock:
                    if self._key == key:
                        self._ok = ok
                    elif wav_path.exists():
                        try:
                            wav_path.unlink(missing_ok=True)
                        except OSError:
                            pass

            t = threading.Thread(
                target=_run,
                name=f"live-prefetch-{epoch_gen}-{int(chunk_start)}",
                daemon=True,
            )
            self._thread = t
            t.start()

    def take(self, epoch_gen: int, chunk_start: float, chunk_end: float) -> Optional[Path]:
        key = self._make_key(epoch_gen, chunk_start, chunk_end)
        with self._lock:
            if self._key != key:
                return None
            t = self._thread
            wav = self._wav_path
        if t is not None and t.is_alive():
            t.join(timeout=8.0)
        with self._lock:
            if self._key == key and self._ok and wav is not None and wav.exists():
                self._key = None
                self._wav_path = None
                self._thread = None
                self._ok = False
                return wav
            return None

    def clear(self) -> None:
        with self._lock:
            t = self._thread
            wav = self._wav_path
            self._key = None
            self._wav_path = None
            self._thread = None
            self._ok = False
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        if wav is not None:
            try:
                wav.unlink(missing_ok=True)
            except OSError:
                pass
