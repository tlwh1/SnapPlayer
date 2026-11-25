"""실시간 ASR·번역·TTS 버퍼 여유, 타임라인 생산 속도(R), 고갈 예상 시간(T_empty) 및 지연 계측 순수 도메인 모듈."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
from typing import Any, Optional, Sequence


def contiguous_ready_until(
    intervals: Sequence[tuple[float, float]],
    position_sec: float,
    tolerance_sec: float = 0.25,
) -> float:
    """현재 재생 위치에서 끊김 없이 연속 준비된 타임라인 끝 시각(초)을 반환합니다."""
    pos = max(0.0, float(position_sec))
    tol = max(0.0, float(tolerance_sec))
    for start_sec, end_sec in intervals:
        s = float(start_sec)
        e = float(end_sec)
        if s - tol <= pos < e:
            return max(pos, e)
    return pos


def compute_buffer_seconds(ready_until_sec: float, position_sec: float) -> float:
    """연속 준비 구간 끝 시각과 현재 재생 위치 사이의 버퍼 여유(초)를 반환합니다."""
    return round(max(0.0, float(ready_until_sec) - float(position_sec)), 3)


def estimate_depletion_seconds(
    buffer_sec: float,
    playback_rate: float,
    production_rate: Optional[float],
    *,
    paused: bool = False,
) -> Optional[float]:
    """T_empty = B / (P - R) 공식을 기반으로 버퍼 고갈 예상 시간(초)을 계산합니다.

    일시정지(paused), 정지 배속(P <= 0), 또는 생산 속도가 재생 속도 이상(R >= P)이면 None(고갈되지 않음)을 반환합니다.
    """
    if paused:
        return None
    p = float(playback_rate or 0.0)
    if p <= 0.0 or production_rate is None:
        return None
    r = max(0.0, float(production_rate))
    if r >= p:
        return None
    b = max(0.0, float(buffer_sec))
    return round(b / (p - r), 2)


class ProductionRateTracker:
    """실제 시간(monotonic wall-clock) 1초당 연속 준비된 영상 타임라인 증가량(R)을 EWMA로 추적합니다."""

    def __init__(self, *, alpha: float = 0.35, min_dt_sec: float = 0.25) -> None:
        self._alpha = max(0.05, min(0.95, float(alpha)))
        self._min_dt_sec = max(0.05, float(min_dt_sec))
        self._generation_id: Optional[int] = None
        self._last_ready_until: Optional[float] = None
        self._last_mono: Optional[float] = None
        self._ewma_rate: Optional[float] = None

    def reset(
        self,
        *,
        generation_id: Optional[int] = None,
        ready_until_sec: Optional[float] = None,
        now_mono: Optional[float] = None,
    ) -> None:
        """탐색(Seek)·재설정 시 누적 기준선을 초기화합니다."""
        self._generation_id = generation_id
        self._last_ready_until = ready_until_sec
        self._last_mono = now_mono
        self._ewma_rate = None

    def observe(
        self,
        ready_until_sec: float,
        now_mono: float,
        *,
        generation_id: Optional[int] = None,
        is_working: bool = True,
        buffer_full: bool = False,
    ) -> Optional[float]:
        """연속 준비 구간 끝 시각 관측치를 반영하고 최신 EWMA 생산 속도(R)를 반환합니다."""
        ready = max(0.0, float(ready_until_sec))
        now = float(now_mono)

        if generation_id is not None and self._generation_id is not None and generation_id != self._generation_id:
            self.reset(generation_id=generation_id, ready_until_sec=ready, now_mono=now)
            return self._ewma_rate

        if self._last_ready_until is None or self._last_mono is None:
            self._generation_id = generation_id
            self._last_ready_until = ready
            self._last_mono = now
            return self._ewma_rate

        # Seek 등으로 ready_until 기준선이 크게 후퇴한 경우 기준만 재정렬하고 속도는 왜곡하지 않음
        if ready + 0.5 < self._last_ready_until:
            self._last_ready_until = ready
            self._last_mono = now
            return self._ewma_rate

        dt = now - self._last_mono
        if dt < self._min_dt_sec:
            return self._ewma_rate

        delta_media = max(0.0, ready - self._last_ready_until)
        # 버퍼 만충·일시정지 등 의도적 idle 구간에서는 0 샘플을 섞어 R을 인위적으로 끌어내리지 않음
        if (is_working and not buffer_full) or delta_media > 0.05:
            inst_rate = min(20.0, delta_media / dt)
            if self._ewma_rate is None:
                self._ewma_rate = inst_rate
            else:
                self._ewma_rate = self._alpha * inst_rate + (1.0 - self._alpha) * self._ewma_rate

        self._generation_id = generation_id
        self._last_ready_until = ready
        self._last_mono = now
        return self._ewma_rate

    @property
    def rate(self) -> Optional[float]:
        if self._ewma_rate is None:
            return None
        return round(self._ewma_rate, 3)


class LatencyWindowStats:
    """최근 N회 실행 지연시간(ms)의 마지막 값과 P95를 경량 집계합니다."""

    def __init__(self, maxlen: int = 64) -> None:
        self._samples: deque[float] = deque(maxlen=max(4, int(maxlen)))
        self._last_ms: Optional[float] = None

    def record(self, elapsed_ms: float) -> None:
        val = max(0.0, float(elapsed_ms))
        self._last_ms = val
        self._samples.append(val)

    def snapshot(self) -> dict[str, Any]:
        if not self._samples:
            return {"last_ms": None, "p95_ms": None, "count": 0}
        ordered = sorted(self._samples)
        idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
        return {
            "last_ms": round(self._last_ms or 0.0, 1),
            "p95_ms": round(ordered[idx], 1),
            "count": len(ordered),
        }


@dataclass(frozen=True)
class StageTelemetryInput:
    """세션 상태·스냅샷 직렬화를 위한 단계별 런타임 계측 입력."""

    generation_id: int
    playhead_sec: float
    playback_rate: float
    paused: bool
    idle_state: str
    contiguous_asr_ready_until: float
    contiguous_translation_ready_until: float
    asr_production_rate: Optional[float]
    translation_production_rate: Optional[float]
    contiguous_tts_ready_until: Optional[float]
    tts_buffer_sec: Optional[float]
    tts_production_rate: Optional[float]
    tts_active: bool
    asr_stats: dict[str, Any]
    translate_stats: dict[str, Any]
    queue_wait_stats: dict[str, Any]


def build_runtime_telemetry_snapshot(data: StageTelemetryInput) -> dict[str, Any]:
    """API/SSE 응답에 포함되는 표준화된 경량 런타임 계측 사전을 생성합니다."""
    asr_buf = compute_buffer_seconds(data.contiguous_asr_ready_until, data.playhead_sec)
    tr_buf = compute_buffer_seconds(data.contiguous_translation_ready_until, data.playhead_sec)
    tts_buf = (
        round(max(0.0, float(data.tts_buffer_sec)), 3)
        if data.tts_buffer_sec is not None
        else (
            compute_buffer_seconds(data.contiguous_tts_ready_until, data.playhead_sec)
            if data.contiguous_tts_ready_until is not None
            else None
        )
    )
    return {
        "generation_id": int(data.generation_id),
        "playhead_sec": round(float(data.playhead_sec), 3),
        "playback_rate": round(float(data.playback_rate), 3),
        "paused": bool(data.paused),
        "idle_state": str(data.idle_state),
        "contiguous_asr_ready_until": round(float(data.contiguous_asr_ready_until), 3),
        "contiguous_translation_ready_until": round(float(data.contiguous_translation_ready_until), 3),
        "contiguous_tts_ready_until": (
            round(float(data.contiguous_tts_ready_until), 3)
            if data.contiguous_tts_ready_until is not None
            else None
        ),
        "asr_buffer_sec": asr_buf,
        "translation_buffer_sec": tr_buf,
        "tts_buffer_sec": tts_buf,
        "asr_production_rate": data.asr_production_rate,
        "translation_production_rate": data.translation_production_rate,
        "tts_production_rate": data.tts_production_rate,
        "tts_active": bool(data.tts_active),
        "translation_t_empty_sec": estimate_depletion_seconds(
            tr_buf,
            data.playback_rate,
            data.translation_production_rate,
            paused=data.paused,
        ),
        "tts_t_empty_sec": (
            estimate_depletion_seconds(
                tts_buf,
                data.playback_rate,
                data.tts_production_rate,
                paused=data.paused,
            )
            if tts_buf is not None and data.tts_active
            else None
        ),
        "asr_ms": data.asr_stats,
        "translate_ms": data.translate_stats,
        "queue_wait_ms": data.queue_wait_stats,
    }
