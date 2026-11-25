"""버퍼 여유(B) 및 예상 고갈 시간(T_empty) 기반 예측형 적응 제어 순수 도메인 정책 모듈."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

STATE_NORMAL = "NORMAL"
STATE_CAUTION = "CAUTION"
STATE_CRITICAL = "CRITICAL"
STATE_EMERGENCY = "EMERGENCY"

LIFECYCLE_STARTUP = "STARTUP"
LIFECYCLE_PLAYING = "PLAYING"
LIFECYCLE_SEEKING = "SEEKING"
LIFECYCLE_PAUSED = "PAUSED"

_SEVERITY_ORDER: tuple[str, ...] = (
    STATE_NORMAL,
    STATE_CAUTION,
    STATE_CRITICAL,
    STATE_EMERGENCY,
)
_SEVERITY_RANK: dict[str, int] = {name: idx for idx, name in enumerate(_SEVERITY_ORDER)}


@dataclass(frozen=True)
class AdaptiveThresholds:
    """상태 전이 임계값 및 히스테리시스 설정."""

    caution_buffer_sec: float = 16.0
    caution_t_empty_sec: float = 60.0
    critical_buffer_sec: float = 8.0
    critical_t_empty_sec: float = 30.0
    emergency_buffer_sec: float = 3.0
    emergency_t_empty_sec: float = 10.0
    recovery_buffer_margin_sec: float = 4.0
    recovery_t_empty_margin_sec: float = 15.0
    degrade_consecutive_hits: int = 3
    min_hold_sec: float = 5.0
    recovery_stable_sec: float = 10.0


@dataclass(frozen=True)
class AdaptivePolicyDecision:
    """현재 재생 상태에 대해 적용할 경량화 정책 결정."""

    state: str
    reason: str
    effective_buffer_sec: float
    effective_t_empty_sec: Optional[float]
    defer_low_risk_reflection: bool
    defer_background_enrichment: bool
    prioritize_near_playback: bool
    emergency_essential_only: bool
    lifecycle: str = LIFECYCLE_PLAYING
    startup_fast_path: bool = False


def _decision_for_state(
    state: str,
    *,
    reason: str,
    buffer_sec: float,
    t_empty_sec: Optional[float],
    lifecycle: str = LIFECYCLE_PLAYING,
    startup_fast_path: bool = False,
) -> AdaptivePolicyDecision:
    rank = _SEVERITY_RANK.get(state, 0)
    return AdaptivePolicyDecision(
        state=state,
        reason=reason,
        effective_buffer_sec=round(max(0.0, float(buffer_sec)), 3),
        effective_t_empty_sec=round(float(t_empty_sec), 2) if t_empty_sec is not None else None,
        defer_low_risk_reflection=rank >= 1 or startup_fast_path,
        defer_background_enrichment=rank >= 1 or startup_fast_path,
        prioritize_near_playback=rank >= 2 or startup_fast_path,
        emergency_essential_only=rank >= 3 and not startup_fast_path,
        lifecycle=lifecycle,
        startup_fast_path=startup_fast_path,
    )


class AdaptiveDegradationController:
    """빠른 강등·느린 단계적 복구 히스테리시스를 갖춘 버퍼 기반 적응 제어 상태 머신."""

    def __init__(self, thresholds: Optional[AdaptiveThresholds] = None) -> None:
        self._th = thresholds or AdaptiveThresholds()
        self._state: str = STATE_NORMAL
        self._generation_id: Optional[int] = None
        self._last_transition_mono: Optional[float] = None
        self._consecutive_degrade_hits: int = 0
        self._recovery_since_mono: Optional[float] = None
        self._last_reason: str = "init"

    @property
    def state(self) -> str:
        return self._state

    @property
    def reason(self) -> str:
        return self._last_reason

    def reset(
        self,
        *,
        generation_id: Optional[int] = None,
        now_mono: Optional[float] = None,
        reason: str = "seek_reset",
    ) -> None:
        """Seek 또는 설정 전환 시 상태를 NORMAL로 초기화합니다."""
        self._state = STATE_NORMAL
        self._generation_id = generation_id
        self._last_transition_mono = now_mono
        self._consecutive_degrade_hits = 0
        self._recovery_since_mono = None
        self._last_reason = reason

    def _raw_severity(self, buffer_sec: float, t_empty_sec: Optional[float]) -> int:
        th = self._th
        b = max(0.0, float(buffer_sec))
        t = float(t_empty_sec) if t_empty_sec is not None else None
        if b < th.emergency_buffer_sec or (t is not None and t < th.emergency_t_empty_sec):
            return 3
        if b < th.critical_buffer_sec or (t is not None and t < th.critical_t_empty_sec):
            return 2
        if b < th.caution_buffer_sec or (t is not None and t < th.caution_t_empty_sec):
            return 1
        return 0

    def _meets_recovery_threshold(
        self,
        current_rank: int,
        buffer_sec: float,
        t_empty_sec: Optional[float],
    ) -> bool:
        """현재 단계에서 한 단계 아래로 복구하기 위한 여유(+margin) 조건 충족 여부를 판정합니다."""
        if current_rank <= 0:
            return False
        th = self._th
        b = max(0.0, float(buffer_sec))
        t = float(t_empty_sec) if t_empty_sec is not None else None
        if current_rank == 3:
            req_b = th.emergency_buffer_sec + th.recovery_buffer_margin_sec
            req_t = th.emergency_t_empty_sec + th.recovery_t_empty_margin_sec
        elif current_rank == 2:
            req_b = th.critical_buffer_sec + th.recovery_buffer_margin_sec
            req_t = th.critical_t_empty_sec + th.recovery_t_empty_margin_sec
        else:
            req_b = th.caution_buffer_sec + th.recovery_buffer_margin_sec
            req_t = th.caution_t_empty_sec + th.recovery_t_empty_margin_sec
        return b >= req_b and (t is None or t >= req_t)

    def evaluate(
        self,
        buffer_sec: float,
        t_empty_sec: Optional[float],
        now_mono: float,
        *,
        generation_id: Optional[int] = None,
        paused: bool = False,
        buffer_full: bool = False,
        has_valid_sample: bool = True,
        lifecycle: str = LIFECYCLE_PLAYING,
    ) -> AdaptivePolicyDecision:
        """최신 버퍼 여유 및 고갈 예측치를 평가해 라이프사이클별 상태 전이 및 정책 결정을 반환합니다."""
        now = float(now_mono)
        if generation_id is not None and self._generation_id is not None and generation_id != self._generation_id:
            self.reset(generation_id=generation_id, now_mono=now, reason="generation_reset")

        if self._generation_id is None:
            self._generation_id = generation_id
        if self._last_transition_mono is None:
            self._last_transition_mono = now

        lc = str(lifecycle or LIFECYCLE_PLAYING).strip().upper()
        if paused:
            lc = LIFECYCLE_PAUSED

        # SEEKING: 새 위치 준비 우선 (B=0으로 EMERGENCY 강등하지 않음)
        if lc == LIFECYCLE_SEEKING:
            self._consecutive_degrade_hits = 0
            self._recovery_since_mono = None
            return _decision_for_state(
                self._state,
                reason="seeking_fast_path",
                buffer_sec=buffer_sec,
                t_empty_sec=t_empty_sec,
                lifecycle=LIFECYCLE_SEEKING,
                startup_fast_path=True,
            )

        # STARTUP: 첫 자막/첫 오디오 준비 전 B=0만으로 EMERGENCY에 진입하지 않고 별도 startup_fast_path 적용
        if lc == LIFECYCLE_STARTUP:
            self._consecutive_degrade_hits = 0
            self._recovery_since_mono = None
            return _decision_for_state(
                self._state,
                reason="startup_fast_path",
                buffer_sec=buffer_sec,
                t_empty_sec=t_empty_sec,
                lifecycle=LIFECYCLE_STARTUP,
                startup_fast_path=True,
            )

        # 일시정지·버퍼 만충·계측 미확보 구간에서는 의도적 idle로 보고 상태를 흔들지 않음
        if lc == LIFECYCLE_PAUSED or paused or buffer_full or not has_valid_sample:
            self._consecutive_degrade_hits = 0
            self._recovery_since_mono = None
            idle_reason = "paused" if (paused or lc == LIFECYCLE_PAUSED) else (
                "buffer_full" if buffer_full else "insufficient_sample"
            )
            return _decision_for_state(
                self._state,
                reason=idle_reason,
                buffer_sec=buffer_sec,
                t_empty_sec=t_empty_sec,
                lifecycle=LIFECYCLE_PAUSED if (paused or lc == LIFECYCLE_PAUSED) else lc,
            )

        cur_rank = _SEVERITY_RANK[self._state]
        raw_rank = self._raw_severity(buffer_sec, t_empty_sec)
        since_transition = now - self._last_transition_mono

        if raw_rank > cur_rank:
            self._recovery_since_mono = None
            if raw_rank == 3:
                # EMERGENCY는 실제 PLAYING 중 버퍼 고갈에 대해서만 즉시 강등
                self._state = STATE_EMERGENCY
                self._last_transition_mono = now
                self._consecutive_degrade_hits = 0
                self._last_reason = "emergency_immediate"
            else:
                self._consecutive_degrade_hits += 1
                if (
                    self._consecutive_degrade_hits >= max(1, self._th.degrade_consecutive_hits)
                    and since_transition >= self._th.min_hold_sec
                ):
                    self._state = _SEVERITY_ORDER[raw_rank]
                    self._last_transition_mono = now
                    self._consecutive_degrade_hits = 0
                    self._last_reason = f"degrade_to_{self._state.lower()}"
        elif cur_rank > 0 and self._meets_recovery_threshold(cur_rank, buffer_sec, t_empty_sec):
            self._consecutive_degrade_hits = 0
            if self._recovery_since_mono is None:
                self._recovery_since_mono = now
            elif (
                since_transition >= self._th.min_hold_sec
                and (now - self._recovery_since_mono) >= self._th.recovery_stable_sec
            ):
                # 복구는 한 단계씩만 하향해 재진입 진동을 방지
                self._state = _SEVERITY_ORDER[cur_rank - 1]
                self._last_transition_mono = now
                self._recovery_since_mono = None
                self._last_reason = f"recover_to_{self._state.lower()}"
        else:
            self._consecutive_degrade_hits = 0
            self._recovery_since_mono = None

        return _decision_for_state(
            self._state,
            reason=self._last_reason,
            buffer_sec=buffer_sec,
            t_empty_sec=t_empty_sec,
            lifecycle=LIFECYCLE_PLAYING,
        )
