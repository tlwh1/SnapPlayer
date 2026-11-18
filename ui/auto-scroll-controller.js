(function (root) {
  "use strict";

  /**
   * 자동 스크롤 중 사용자의 수동 탐색을 감지해 일정 시간(기본 5초) 동안
   * 일시 수동 모드로 전환했다가, 추가 스크롤 입력이 없으면 자동 복귀시키는 컨트롤러.
   */
  function createAutoScrollController(options = {}) {
    const resumeDelayMs = Math.max(1000, Number(options.resumeDelayMs || 5000));
    const programmaticGuardMs = Math.max(150, Number(options.programmaticGuardMs || 600));
    const nowFn = typeof options.now === "function" ? options.now : () => Date.now();
    const setTimer = typeof options.setTimeout === "function" ? options.setTimeout : (fn, ms) => globalThis.setTimeout(fn, ms);
    const clearTimer = typeof options.clearTimeout === "function" ? options.clearTimeout : (id) => globalThis.clearTimeout(id);
    const setIntervalFn = typeof options.setInterval === "function" ? options.setInterval : (fn, ms) => globalThis.setInterval(fn, ms);
    const clearIntervalFn = typeof options.clearInterval === "function" ? options.clearInterval : (id) => globalThis.clearInterval(id);
    const onStateChange = typeof options.onStateChange === "function" ? options.onStateChange : () => {};
    const onResume = typeof options.onResume === "function" ? options.onResume : () => {};

    let enabled = options.initialEnabled !== undefined ? Boolean(options.initialEnabled) : true;
    let paused = false;
    let resumeAtMs = 0;
    let programmaticUntilMs = 0;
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
      const remainingMs = paused ? Math.max(0, resumeAtMs - nowFn()) : 0;
      return {
        enabled,
        paused,
        remainingMs,
        remainingSec: paused ? Math.max(1, Math.ceil(remainingMs / 1000)) : 0,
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

    function resumeNow({ showNotice = true, triggerScroll = true } = {}) {
      const wasPaused = paused;
      _clearTimers();
      paused = false;
      resumeAtMs = 0;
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
      _clearFlashTimer();
      resumeNoticeVisible = false;
      paused = true;
      resumeAtMs = nowFn() + resumeDelayMs;
      _clearTimers();
      resumeTimerId = setTimer(() => {
        resumeTimerId = null;
        resumeNow({ showNotice: true, triggerScroll: true });
      }, resumeDelayMs);
      countdownTimerId = setIntervalFn(() => {
        if (!paused) {
          _clearTimers();
          return;
        }
        _emit();
      }, 250);
      _emit();
      return true;
    }

    function handleScrollEvent() {
      if (!enabled) return false;
      if (isWithinProgrammaticGuard()) return false;
      return notifyManualScroll();
    }

    function setEnabled(nextEnabled) {
      enabled = Boolean(nextEnabled);
      _clearTimers();
      _clearFlashTimer();
      paused = false;
      resumeAtMs = 0;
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
      resumeNoticeVisible = false;
      _emit();
    }

    return {
      canAutoScroll,
      getSnapshot,
      markProgrammaticScroll,
      clearProgrammaticScroll,
      isWithinProgrammaticGuard,
      notifyManualScroll,
      handleScrollEvent,
      resumeNow,
      setEnabled,
      reset,
    };
  }

  const api = { createAutoScrollController };
  root.SubstreamAutoScroll = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(globalThis);
