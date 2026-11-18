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
    const canStartPlay =
      typeof audio.play === "function" &&
      (forcePlay || audio.readyState === undefined || audio.readyState >= 1);
    // 비디오가 아직 버퍼링 대기(readyState < 3) 중일 때 오디오만 먼저 0초부터 재생됐다가 되감기는 현상 방지
    const videoReadyToPlay =
      video.readyState === undefined || Number(video.readyState) >= 3;
    if (video.paused || video.ended || !videoReadyToPlay) {
      if (!audio.paused && typeof audio.pause === "function") audio.pause();
    } else if ((audio.paused || forcePlay) && canStartPlay) {
      Promise.resolve(audio.play()).catch(() => {});
    }
  }

  const api = { readLaunch, initialPreferences, toggle, adjustVolume, syncPaired };
  root.SubstreamPlayerAudio = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(globalThis);
