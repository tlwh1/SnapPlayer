(function (root) {
  "use strict";

  function readLaunch(href) {
    const url = new URL(href);
    const development = url.searchParams.get("dev") === "1";
    const requestedMute = url.searchParams.get("mute") === "1";
    // 일회용 실행 옵션을 제거해 북마크·새로고침 시에도 음소거가 고정되지 않도록 합니다.
    url.searchParams.delete("mute");
    url.searchParams.delete("dev");
    return {
      development,
      startMuted: development && requestedMute,
      legacyMute: !development && requestedMute,
      cleanUrl: `${url.pathname}${url.search}${url.hash}`,
    };
  }

  function initialPreferences(launch, saved) {
    const rawVolume = Number(saved.volume);
    let volume = Number.isFinite(rawVolume) ? Math.max(0, Math.min(1, rawVolume)) : 1;
    // 저장된 볼륨이 0이면 스피커 음소거 해제 시에도 소리가 나지 않으므로 기본 가청 볼륨으로 보정
    if (volume === 0) volume = 0.8;
    return {
      muted: launch.startMuted || (!launch.legacyMute && Boolean(saved.muted)),
      volume,
    };
  }

  function toggle(video) {
    const willUnmute = video.muted || video.volume === 0;
    video.muted = !willUnmute;
    if (willUnmute && video.volume === 0) video.volume = 0.8;
  }

  function adjustVolume(video, delta) {
    if (!video) return { volume: 1, muted: false, percent: 100 };
    const step = Number(delta || 0);
    const cur = video.muted
      ? 0
      : Number.isFinite(Number(video.volume))
      ? Math.max(0, Math.min(1, Number(video.volume)))
      : 1;
    const next = Math.max(0, Math.min(1, Math.round((cur + step) * 100) / 100));
    video.volume = next;
    video.muted = next === 0;
    return {
      volume: next,
      muted: Boolean(video.muted),
      percent: Math.round(next * 100),
    };
  }

  function syncPaired(video, audio, forcePlay = false, forceSeek = false) {
    audio.muted = Boolean(video.muted);
    audio.volume = Number.isFinite(video.volume) ? video.volume : 1;
    audio.playbackRate = Number(video.playbackRate || 1);
    const canStartPlay =
      typeof audio.play === "function" &&
      (forcePlay || audio.readyState === undefined || audio.readyState >= 1);
    // 비디오가 아직 버퍼링 대기(readyState < 3) 중일 때 오디오만 먼저 0초부터 재생됐다가 되감기는 현상 방지
    const videoReadyToPlay =
      video.readyState === undefined || Number(video.readyState) >= 3;
    const shouldPause = Boolean(video.paused || video.ended || !videoReadyToPlay);
    // 일시정지/대기 전환 시 시크 이벤트보다 먼저 pause()를 확정해 진행 중인 play()나 버퍼 잔류음 누수를 차단
    if (shouldPause && typeof audio.pause === "function") {
      audio.pause();
    }
    const videoTime = Number(video.currentTime || 0);
    const timeDiff = Math.abs(Number(audio.currentTime || 0) - videoTime);
    if (Number.isFinite(videoTime) &&
        ((forceSeek && timeDiff > 0.05) || timeDiff > 0.25)) {
      try {
        audio.currentTime = videoTime;
      } catch {
        // 오디오 메타데이터 로드 후 재동기화합니다.
      }
    }
    if (shouldPause) {
      if (!audio.paused && typeof audio.pause === "function") audio.pause();
    } else if ((audio.paused || forcePlay) && canStartPlay) {
      Promise.resolve(audio.play()).catch(() => {});
    }
  }

  /**
   * Chromium 계열에서 PiP 창 닫기(X) 또는 PiP 해제 시 브라우저가 자동으로 발생시키는
   * 순간 일시정지(pause)를 구분해 재생 상태를 매끄럽게 복원합니다.
   */
  function bindPipPlaybackGuard(
    video,
    {
      onExitRestored = null,
      recentPauseWindowMs = 650,
      postExitGuardMs = 400,
      nowFn = () => Date.now(),
      scheduleFn = (fn, ms) => setTimeout(fn, ms),
    } = {}
  ) {
    if (!video || typeof video.addEventListener !== "function") {
      return { markExiting: () => {}, cancelGuard: () => {}, isGuardingPause: () => false };
    }
    let inPip = false;
    let wasPlayingInPip = false;
    let lastPipPauseAt = 0;
    let explicitExitWantPlay = false;
    let postExitGuardUntil = 0;
    let restoreAttempts = 0;

    const resumePlayback = () => {
      if (video.ended) return;
      if (video.paused && typeof video.play === "function") {
        Promise.resolve(video.play()).catch(() => {});
      }
      if (typeof onExitRestored === "function") {
        onExitRestored();
      }
    };

    video.addEventListener("enterpictureinpicture", () => {
      inPip = true;
      wasPlayingInPip = !video.paused && !video.ended;
      lastPipPauseAt = 0;
      explicitExitWantPlay = false;
      postExitGuardUntil = 0;
    });

    const onPlayLike = () => {
      if (inPip) {
        wasPlayingInPip = true;
        lastPipPauseAt = 0;
      }
    };
    video.addEventListener("play", onPlayLike);
    video.addEventListener("playing", onPlayLike);

    video.addEventListener("pause", () => {
      const now = nowFn();
      if (inPip) {
        if (lastPipPauseAt === 0) {
          lastPipPauseAt = now;
        }
        return;
      }
      if (now < postExitGuardUntil && restoreAttempts < 2) {
        restoreAttempts += 1;
        scheduleFn(() => {
          if (nowFn() <= postExitGuardUntil + 50 && video.paused && !video.ended) {
            resumePlayback();
          }
        }, 16);
      }
    });

    video.addEventListener("leavepictureinpicture", () => {
      const now = nowFn();
      const recentAutoPause =
        wasPlayingInPip && lastPipPauseAt > 0 && now - lastPipPauseAt <= recentPauseWindowMs;
      const shouldResume =
        !video.ended && (explicitExitWantPlay || !video.paused || recentAutoPause);

      inPip = false;
      wasPlayingInPip = false;
      lastPipPauseAt = 0;
      explicitExitWantPlay = false;

      if (shouldResume) {
        postExitGuardUntil = now + postExitGuardMs;
        restoreAttempts = 0;
        resumePlayback();
        scheduleFn(() => {
          if (video.paused && !video.ended && nowFn() <= postExitGuardUntil) {
            resumePlayback();
          }
        }, 60);
      }
    });

    return {
      markExiting() {
        explicitExitWantPlay = !video.paused && !video.ended;
      },
      cancelGuard() {
        postExitGuardUntil = 0;
        explicitExitWantPlay = false;
      },
      isGuardingPause() {
        return nowFn() < postExitGuardUntil;
      },
    };
  }

  const api = {
    readLaunch,
    initialPreferences,
    toggle,
    adjustVolume,
    syncPaired,
    bindPipPlaybackGuard,
  };
  root.SubstreamPlayerAudio = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(globalThis);
