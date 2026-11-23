(function (root) {
  "use strict";

  /**
   * 자동 스크롤 중 사용자의 수동 탐색을 감지해 일정 시간(기본 5초) 동안
   * 일시 수동 모드로 전환했다가, 추가 스크롤 입력이 없으면 자동 복귀시키는 컨트롤러.
   */
  function createAutoScrollController(options = {}) {
    const resumeDelayMs = Math.max(1000, Number(options.resumeDelayMs || 5000));
    const programmaticGuardMs = Math.max(150, Number(options.programmaticGuardMs || 600));
    const requireManualIntent = Boolean(options.requireManualIntent);
    const manualIntentHoldTimeoutMs = Math.max(800, Number(options.manualIntentHoldTimeoutMs || 4000));
    const nowFn = typeof options.now === "function" ? options.now : () => Date.now();
    const setTimer = typeof options.setTimeout === "function" ? options.setTimeout : (fn, ms) => globalThis.setTimeout(fn, ms);
    const clearTimer = typeof options.clearTimeout === "function" ? options.clearTimeout : (id) => globalThis.clearTimeout(id);
    const setIntervalFn = typeof options.setInterval === "function" ? options.setInterval : (fn, ms) => globalThis.setInterval(fn, ms);
    const clearIntervalFn = typeof options.clearInterval === "function" ? options.clearInterval : (id) => globalThis.clearInterval(id);
    const onStateChange = typeof options.onStateChange === "function" ? options.onStateChange : () => {};
    const onResume = typeof options.onResume === "function" ? options.onResume : () => {};

    let enabled = options.initialEnabled !== undefined ? Boolean(options.initialEnabled) : true;
    let paused = false;
    let mediaPaused = Boolean(options.initialMediaPaused);
    let resumeAtMs = 0;
    let programmaticUntilMs = 0;
    let manualIntentUntilMs = 0;
    let manualIntentHold = false;
    let suppressUntilMs = 0;
    let resumeTimerId = null;
    let countdownTimerId = null;
    let flashTimerId = null;
    let resumeNoticeVisible = false;

    function _clearTimers() {
      if (resumeTimerId !== null) {
        clearTimer(resumeTimerId);
        resumeTimerId = null;
      }
      if (countdownTimerId !== null) {
        clearIntervalFn(countdownTimerId);
        countdownTimerId = null;
      }
    }

    function _clearFlashTimer() {
      if (flashTimerId !== null) {
        clearTimer(flashTimerId);
        flashTimerId = null;
      }
    }

    function getSnapshot() {
      const hasCountdown = paused && !mediaPaused && resumeAtMs > 0;
      const remainingMs = hasCountdown ? Math.max(0, resumeAtMs - nowFn()) : 0;
      return {
        enabled,
        paused,
        mediaPaused,
        remainingMs,
        remainingSec: hasCountdown ? Math.max(1, Math.ceil(remainingMs / 1000)) : 0,
        resumeNoticeVisible,
      };
    }

    function _emit() {
      onStateChange(getSnapshot());
    }

    function canAutoScroll() {
      return enabled && !paused;
    }

    function markProgrammaticScroll(customDurationMs) {
      const dur = Number.isFinite(Number(customDurationMs)) && Number(customDurationMs) > 0
        ? Number(customDurationMs)
        : programmaticGuardMs;
      const candidateUntil = nowFn() + dur;
      if (candidateUntil > programmaticUntilMs) {
        programmaticUntilMs = candidateUntil;
      }
    }

    function clearProgrammaticScroll(tailGuardMs = 0) {
      const tail = Math.max(0, Number(tailGuardMs || 0));
      programmaticUntilMs = tail > 0 ? nowFn() + tail : 0;
    }

    function isWithinProgrammaticGuard() {
      return nowFn() < programmaticUntilMs;
    }

    function isWithinScrollSuppression() {
      return nowFn() < suppressUntilMs;
    }

    function isManualIntentActive() {
      return nowFn() < manualIntentUntilMs;
    }

    function armManualIntent(durationMs = 800, { hold = false } = {}) {
      if (!enabled) return false;
      const dur = Math.max(100, Number(durationMs || 800));
      const candidateUntil = nowFn() + dur;
      if (candidateUntil > manualIntentUntilMs) {
        manualIntentUntilMs = candidateUntil;
      }
      if (hold) {
        manualIntentHold = true;
      }
      // 명시적 사용자 스크롤 입력은 수동 배치 억제 상태를 즉시 해제
      suppressUntilMs = 0;
      return true;
    }

    function releaseManualIntent(tailMs = 250) {
      manualIntentHold = false;
      const tail = Math.max(0, Number(tailMs || 0));
      manualIntentUntilMs = tail > 0 ? nowFn() + tail : 0;
    }

    function suppressScrollDetection(durationMs = 600) {
      const dur = Math.max(0, Number(durationMs || 0));
      const candidateUntil = nowFn() + dur;
      if (candidateUntil > suppressUntilMs) {
        suppressUntilMs = candidateUntil;
      }
      if (!manualIntentHold) {
        manualIntentUntilMs = 0;
      }
    }

    function resumeNow({ showNotice = true, triggerScroll = true } = {}) {
      const wasPaused = paused;
      _clearTimers();
      paused = false;
      resumeAtMs = 0;
      manualIntentHold = false;
      manualIntentUntilMs = 0;
      markProgrammaticScroll(Math.max(programmaticGuardMs, 1500));
      if (wasPaused && showNotice && enabled) {
        resumeNoticeVisible = true;
        _clearFlashTimer();
        flashTimerId = setTimer(() => {
          flashTimerId = null;
          resumeNoticeVisible = false;
          _emit();
        }, 1400);
      }
      _emit();
      if (enabled && triggerScroll) {
        onResume();
      }
    }

    function notifyManualScroll() {
      if (!enabled) return false;
      programmaticUntilMs = 0;
      suppressUntilMs = 0;
      _clearFlashTimer();
      resumeNoticeVisible = false;
      paused = true;
      _clearTimers();
      // 영상이 일시정지 상태이면 5초 자동 복귀 카운트다운을 돌리지 않고 수동 탐색을 유지한다.
      if (mediaPaused) {
        resumeAtMs = 0;
        _emit();
        return true;
      }
      resumeAtMs = nowFn() + resumeDelayMs;
      resumeTimerId = setTimer(() => {
        resumeTimerId = null;
        resumeNow({ showNotice: true, triggerScroll: true });
      }, resumeDelayMs);
      countdownTimerId = setIntervalFn(() => {
        if (!paused || mediaPaused) {
          _clearTimers();
          return;
        }
        _emit();
      }, 250);
      _emit();
      return true;
    }

    function setMediaPaused(nextPaused) {
      const next = Boolean(nextPaused);
      if (mediaPaused === next) return;
      mediaPaused = next;
      if (mediaPaused) {
        // 재생 중 수동 스크롤 카운트다운 도중 일시정지되면 타이머를 멈춰 스크롤 튕김을 방지한다.
        _clearTimers();
        resumeAtMs = 0;
        _emit();
        return;
      }
      // 일시정지 중 수동 스크롤 상태였다면 재생 재개 시 자동 스크롤 체크가 켜져 있을 때 즉시 복귀한다.
      if (enabled && paused) {
        resumeNow({ showNotice: true, triggerScroll: true });
        return;
      }
      _emit();
    }

    function handleScrollEvent() {
      if (!enabled) return false;
      if (isWithinScrollSuppression()) return false;
      if (isWithinProgrammaticGuard()) return false;
      if (requireManualIntent && !isManualIntentActive()) return false;
      if (manualIntentHold) {
        const nextHoldUntil = nowFn() + manualIntentHoldTimeoutMs;
        if (nextHoldUntil > manualIntentUntilMs) {
          manualIntentUntilMs = nextHoldUntil;
        }
      }
      return notifyManualScroll();
    }

    function setEnabled(nextEnabled) {
      enabled = Boolean(nextEnabled);
      _clearTimers();
      _clearFlashTimer();
      paused = false;
      resumeAtMs = 0;
      manualIntentHold = false;
      manualIntentUntilMs = 0;
      suppressUntilMs = 0;
      resumeNoticeVisible = false;
      _emit();
      if (enabled) {
        onResume();
      }
    }

    function reset() {
      _clearTimers();
      _clearFlashTimer();
      paused = false;
      resumeAtMs = 0;
      programmaticUntilMs = 0;
      manualIntentHold = false;
      manualIntentUntilMs = 0;
      suppressUntilMs = 0;
      resumeNoticeVisible = false;
      _emit();
    }

    return {
      canAutoScroll,
      getSnapshot,
      markProgrammaticScroll,
      clearProgrammaticScroll,
      isWithinProgrammaticGuard,
      isWithinScrollSuppression,
      isManualIntentActive,
      armManualIntent,
      releaseManualIntent,
      suppressScrollDetection,
      notifyManualScroll,
      handleScrollEvent,
      resumeNow,
      setEnabled,
      setMediaPaused,
      reset,
    };
  }

  const api = { createAutoScrollController };
  root.SubstreamAutoScroll = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(globalThis);
