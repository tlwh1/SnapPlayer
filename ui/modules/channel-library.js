(() => {
  const youtubeHomeView = document.getElementById("youtubeHomeView");
  const playerWorkspace = document.getElementById("playerWorkspace");
  const youtubeHomeBar = document.getElementById("youtubeHomeBar");
  const playerGrid = document.getElementById("playerGrid");
  const profile = document.getElementById("liveMediaMetaAvatar");
  const playerModeBtn = document.getElementById("showPlayerModeBtn");
  const openExploreBtn = document.getElementById("openYoutubeExplore");
  const emptyYoutubeBtn = document.getElementById("emptyYoutubeBtn");
  const handoffFallbackBtn = document.getElementById("youtubeHandoffFallbackBtn");
  const resumeInYoutubeBtn = document.getElementById("resumeInYoutubeBtn");
  const youtubeReturnStatus = document.getElementById("youtubeReturnStatus");
  if (!youtubeHomeView && !profile) return;

  const homeUrlEl = youtubeHomeBar?.querySelector("[data-home-url]") || youtubeHomeView?.querySelector("[data-home-url]") || null;
  const homeTipEl = youtubeHomeBar?.querySelector(".youtube-home-tip") || youtubeHomeView?.querySelector(".youtube-home-tip") || null;
  const homeStage = youtubeHomeView?.querySelector(".youtube-home-stage") || null;
  const homeSnapshotEl = homeStage?.querySelector(".youtube-home-snapshot") || null;
  const homeFallback = homeStage?.querySelector(".youtube-home-fallback") || null;
  const homeFallbackMsg = homeStage?.querySelector("[data-home-fallback-msg]") || null;
  const homeRetryBtn = document.getElementById("youtubeHomeRetryBtn");

  const tr = (key, fallback, vars = null) => {
    if (window.SnapI18n?.tr) return window.SnapI18n.tr(key, fallback, vars);
    if (!vars) return fallback;
    let out = fallback;
    for (const [k, v] of Object.entries(vars)) out = out.replaceAll(`{${k}}`, String(v ?? ""));
    return out;
  };

  let active = false;
  let pausedForBrowse = false;
  let youtubeResumePromise = null;
  let youtubeResumeToken = 0;
  let syncInFlightPromise = null;
  let syncReqSeq = 0;
  let browserSessionGen = 0;
  let handoff = null;
  let nativeHandoffKey = "";
  let nativeHandoffRevision = 0;
  let mountedHandoffId = "";
  let fallbackWatchId = "";
  let handoffFallbackTimer = null;
  let handoffNotice = "";
  let warmupTimer = null;
  let warmupPending = false;
  const warmedUntil = new Map();
  let returningToYoutube = null;
  let youtubeReturnSequence = 0;
  let lastSyncedHomePayload = "";
  const homeBrowser = {
    revision: -1,
    ready: false,
    url: "https://www.youtube.com/",
    title: "YouTube",
    canGoBack: false,
    canGoForward: false,
    loggedIn: false,
    adFilterEnabled: null,
    error: "",
    errorCode: "",
  };

  function isDesktopHomeSupported() {
    return Boolean(
      typeof window !== "undefined" && typeof window.pywebview?.api?.sync_youtube_home_browser === "function"
    );
  }

  function watchVideoId(rawUrl) {
    try {
      const url = new URL(rawUrl);
      let id = "";
      if (url.hostname === "youtu.be") id = url.pathname.slice(1);
      else if (["youtube.com", "www.youtube.com", "m.youtube.com"].includes(url.hostname)) {
        id = url.pathname === "/watch"
          ? url.searchParams.get("v") || ""
          : url.pathname.match(/^\/shorts\/([A-Za-z0-9_-]{11})\/?$/)?.[1] || "";
      }
      return /^[A-Za-z0-9_-]{11}$/.test(id) ? id : "";
    } catch { return ""; }
  }

  function sendPlaybackCommand(action, snapshot) {
    return window.pywebview?.api?.youtube_home_playback?.(action, snapshot)?.catch(() => null);
  }

  function syncPlaybackControls() {
    const connected = typeof window.pywebview?.api?.youtube_home_playback === "function";
    syncNativeHandoffControl();
    syncHandoffFallback();
    if (resumeInYoutubeBtn) {
      const available = connected && !active && typeof state !== "undefined" &&
        !state.liveMediaMeta?.is_live && Boolean(watchVideoId(state.liveVideoPath));
      resumeInYoutubeBtn.classList.toggle("hidden", !available);
      resumeInYoutubeBtn.disabled = !available || Boolean(state.liveResolving || state.liveStarting);
      const text = returningToYoutube ? tr("yt.handoff.cancel", "취소") : tr("yt.handoff.toYoutube", "YouTube에서 이어보기");
      const label = resumeInYoutubeBtn.querySelector(".cp-handoff-label");
      if (label && label.textContent !== text) label.textContent = text;
      resumeInYoutubeBtn.classList.toggle("is-handoff-busy", Boolean(returningToYoutube));
      resumeInYoutubeBtn.setAttribute("aria-label", text);
      resumeInYoutubeBtn.setAttribute("data-tooltip-disabled", returningToYoutube ? "true" : "false");
    }
    if (youtubeReturnStatus) {
      youtubeReturnStatus.textContent = returningToYoutube ? tr("yt.handoff.youtubeRestoring", "YouTube 재생 위치 맞추는 중…") : "";
      youtubeReturnStatus.hidden = !returningToYoutube;
    }
  }

  function nativeHandoffId() {
    return active && homeBrowser.ready && !returningToYoutube
      && typeof window.pywebview?.api?.youtube_home_playback === "function"
      ? watchVideoId(homeBrowser.url) : "";
  }

  function handoffFeedback() {
    const stage = handoff?.phase;
    if (stage === "buffer") return tr("yt.handoff.buffering", "영상·소리 준비 중…");
    if (stage === "subtitle") return tr("yt.handoff.subtitles", "현재 구간 자막 준비 중…");
    if (stage === "sync") return tr("yt.handoff.syncing", "재생 위치 맞추는 중…");
    return stage ? tr("yt.handoff.preparingAt", "이어보기 준비 중…")
      : tr("yt.handoff.toPlayer", "AI 자막으로 이어보기");
  }

  function handoffHelp() {
    if (!handoff || handoff.reusePlayer) return "";
    return document.getElementById("liveTtsEnabled")?.checked
      ? tr("yt.handoff.dubOn", "AI 더빙 켜짐")
      : tr("yt.handoff.dubOff", "AI 더빙 꺼짐");
  }

  function syncNativeHandoffControl(force = false) {
    const api = window.pywebview?.api;
    if (typeof api?.sync_youtube_handoff_control !== "function") return;
    const payload = {
      id: nativeHandoffId(),
      label: handoffFeedback(),
      detail: handoff ? handoffHelp() : "",
      cancelLabel: tr("yt.handoff.cancel", "취소"),
      busy: Boolean(handoff),
    };
    const key = JSON.stringify(payload);
    if (!force && key === nativeHandoffKey) return;
    nativeHandoffKey = key;
    nativeHandoffRevision = Math.max(Date.now(), nativeHandoffRevision + 1);
    void Promise.resolve(api.sync_youtube_handoff_control({ ...payload, revision: nativeHandoffRevision, confirmMount: force })).catch(() => {
      if (nativeHandoffKey === key) nativeHandoffKey = "";
    });
  }

  function syncHandoffFallback() {
    if (!handoffFallbackBtn) return;
    const id = nativeHandoffId();
    const watchNeedsFallback = Boolean(id && id !== mountedHandoffId);
    const modernBridge = typeof window.pywebview?.api?.sync_youtube_handoff_control === "function";
    if (!watchNeedsFallback || fallbackWatchId !== id) {
      clearTimeout(handoffFallbackTimer);
      handoffFallbackTimer = null;
      fallbackWatchId = watchNeedsFallback ? id : "";
      handoffFallbackBtn.classList.add("hidden");
    }
    const label = handoffFallbackBtn.querySelector("[data-handoff-label]");
    const text = handoff ? tr("yt.handoff.cancel", "취소") : handoffFeedback();
    if (label) {
      if (label.textContent !== text) label.textContent = text;
    }
    handoffFallbackBtn.classList.toggle("is-handoff-busy", Boolean(handoff));
    handoffFallbackBtn.setAttribute("data-tooltip-disabled", handoff ? "true" : "false");
    handoffFallbackBtn.setAttribute("aria-label", text);
    if (!watchNeedsFallback) return;
    if (!modernBridge) {
      handoffFallbackBtn.classList.remove("hidden");
    } else if (handoffFallbackTimer === null && handoffFallbackBtn.classList.contains("hidden")) {
      handoffFallbackTimer = setTimeout(() => {
        handoffFallbackTimer = null;
        if (nativeHandoffId() === id && mountedHandoffId !== id) handoffFallbackBtn.classList.remove("hidden");
      }, 1200);
    }
  }

  window.__snapYoutubeHandoffEvent = (event) => {
    if (event?.browser) {
      applyHomeStatePayload(event.browser);
      if (active) renderHomeBrowser();
    }
    if (event?.action === "ready") {
      mountedHandoffId = "";
      syncNativeHandoffControl(true);
      syncHandoffFallback();
    }
    if (event?.action === "mounted" && event.id) {
      mountedHandoffId = event.id;
      syncHandoffFallback();
      scheduleHandoffWarmup();
    }
    if (event?.action === "playing" && event.id === nativeHandoffId()) scheduleHandoffWarmup();
    if (event?.action === "cancel" && handoff?.id === event.id) cancelHandoff();
    if (event?.action === "activate" && !handoff && event.id && event.id === nativeHandoffId()) return resumeInSnapPlayer();
  };

  function scheduleHandoffWarmup() {
    clearTimeout(warmupTimer);
    const id = nativeHandoffId();
    if (!id || id !== mountedHandoffId || handoff || document.hidden || warmupPending ||
        warmedUntil.get(id) > Date.now() || state.liveSessionId && watchVideoId(state.liveVideoPath) === id) return;
    warmupTimer = setTimeout(async () => {
      if (nativeHandoffId() !== id || handoff || document.hidden || hasOverlappingOverlay()) return;
      warmupPending = true;
      try {
        const snapshot = await sendPlaybackCommand("inspect", { id });
        if (!snapshot?.playing || nativeHandoffId() !== id || handoff || document.hidden || hasOverlappingOverlay()) return;
        for (const [key, expires] of warmedUntil) if (expires <= Date.now()) warmedUntil.delete(key);
        warmedUntil.set(id, Date.now() + 60000);
        const params = new URLSearchParams({ url: `https://www.youtube.com/watch?v=${id}`, warmup: "true" });
        await fetch(`/api/media/youtube/resolve?${params}`, { priority: "low" });
      } catch {
        // The explicit handoff can still resolve the video on demand.
      } finally {
        warmupPending = false;
        if (nativeHandoffId() !== id) scheduleHandoffWarmup();
      }
    }, 1500);
  }

  function cancelHandoff() {
    if (!handoff) return;
    const attempt = handoff;
    handoff = null;
    attempt.controller.abort();
    renderHomeBrowser();
  }

  function hasHandoffSubtitles(seconds, duration) {
    const subtitleTime = Math.max(0, seconds - (Number(state.liveSubtitleOffsetSec) || 0));
    if ((state.liveSegments || []).some((seg) =>
      Number(seg.start_sec) <= subtitleTime && subtitleTime < Number(seg.end_sec) &&
      String(seg.translated_text || "").trim())) return true;
    const through = Math.min(subtitleTime + 0.65, duration > 0 ? duration : Infinity);
    // Known coverage also allows a legitimate silence between two cues.
    return (state.liveIntervals || []).some((span) =>
      Number(span.start_sec) <= subtitleTime && Number(span.end_sec) >= through);
  }

  async function prepareHandoffPlayback(attempt, target, shorts) {
    // 영상·오디오 스트림 확보 즉시 전환하고(자막/더빙/보이스제거 완료까지 차단하지 않음), 백그라운드로 실시간 반영
    const { video, loadToken, requiresSubtitles = false } = target || {};
    const getAudio = () => {
      if (typeof target?.getAudio === "function") return target.getAudio() || null;
      if (target?.audio) return target.audio;
      return state.livePairedAudioActive ? document.getElementById("livePairedAudio") : null;
    };
    const syncPreloadAudio = () => {
      const activeAudio = getAudio();
      if (!activeAudio) return null;
      if (!activeAudio.muted) activeAudio.muted = true;
      if (activeAudio.preload !== "auto") activeAudio.preload = "auto";
      return activeAudio;
    };
    const startedAt = performance.now();
    const deadline = startedAt + 40000;
    const sessionId = state.liveSessionId;
    const current = () => handoff === attempt && active && !attempt.controller.signal.aborted &&
      state.liveLoadToken === loadToken && watchVideoId(homeBrowser.url) === attempt.id &&
      (!requiresSubtitles || Boolean(sessionId && state.liveSessionId === sessionId));
    const waitFor = async (ready) => {
      const mediaDeadline = Math.min(deadline, performance.now() + 30000);
      while (current() && performance.now() < mediaDeadline) {
        if (video?.error || getAudio()?.error) return false;
        if (ready()) return true;
        await new Promise((resolve) => setTimeout(resolve, 32));
      }
      return false;
    };
    const hasLead = (media, rate) => {
      const remaining = Number.isFinite(media.duration) ? media.duration - media.currentTime : Infinity;
      const elapsed = performance.now() - startedAt;
      const effRate = elapsed > 12000 ? Math.min(rate, 0.12) : rate;
      const minReady = elapsed > 14000 ? 2 : 3;
      const required = Math.min(effRate, Math.max(0, remaining - 0.10));
      return media.readyState >= minReady && getVideoForwardBufferSec(media) >= required;
    };
    if (!video || !current()) return null;

    const originalMuted = video.muted;
    const originalRate = video.playbackRate;
    const originalPreload = video.preload;
    const initialAudio = getAudio();
    const originalAudioPreload = initialAudio ? initialAudio.preload : "";
    const preload = {
      release() {
        if (state.liveHandoffPreload !== preload) return;
        playerWorkspace?.classList.remove("is-handoff-staging");
        video.preload = originalPreload;
        const activeAudio = getAudio();
        if (activeAudio) activeAudio.preload = originalAudioPreload;
        if (!committed) {
          video.pause();
          video.muted = originalMuted;
          video.playbackRate = originalRate;
          if (activeAudio) { activeAudio.pause(); activeAudio.muted = originalMuted; }
        }
        state.liveHandoffPreload = null;
        if (committed) {
          // 컷오버 시점을 기준으로 초기 무음 폴백 타이머를 다시 시작하고 자막·더빙부터 깨움
          state.liveDubSessionStartedAtMs = performance.now();
          const dubber = typeof ensureTtsDubber === "function"
            ? ensureTtsDubber()
            : (typeof liveTtsDubber !== "undefined" ? liveTtsDubber : null);
          dubber?.refreshPrefetch?.();
          dubber?.tick?.();
          const bgmCtrl = typeof ensureBgmPreserver === "function"
            ? ensureBgmPreserver()
            : (typeof liveBgmPreserver !== "undefined" ? liveBgmPreserver : null);
          bgmCtrl?.syncState?.();
        }
      },
    };
    state.liveHandoffPreload = preload;
    playerWorkspace?.classList.add("is-handoff-staging");
    attempt.phase = "buffer";
    renderHomeBrowser();
    let committed = false;
    let seekLead = 0.25;
    let previousSource = null;
    let inspectMisses = 0;
    let captureMisses = 0;
    const fail = (reason) => {
      attempt.failReason = reason;
      if (typeof console !== "undefined" && console.warn) {
        console.warn("[SnapPlayer][Handoff] failed:", reason, {
          id: attempt.id,
          phase: attempt.phase,
          videoErr: video?.error?.code || 0,
          audioErr: audio?.error?.code || 0,
        });
      }
      return null;
    };
    try {
      video.muted = true;
      const startAudio = syncPreloadAudio();
      if (typeof liveBgmPreserver !== "undefined") liveBgmPreserver?.syncPlayback();
      video.preload = "auto";
      // Chromium may defer loading a hidden element indefinitely until play is requested.
      // Keep the standby muted until the remote player has acknowledged the cutover.
      if (video.readyState < 2) void video.play().catch(() => {});
      if (startAudio && startAudio.readyState < 2) void startAudio.play().catch(() => {});
      // 부모 WebView2에는 사용자 제스처가 없어 AudioContext가 suspended일 수 있으므로 pre-warm만 시도하고 컷오버를 차단하지 않음
      if (typeof ensureTtsDubber === "function") {
        void ensureTtsDubber()?.preparePlaybackAudio?.();
      }
      if (!await waitFor(() => {
        const a = syncPreloadAudio();
        return video.readyState >= 2 && (!a || a.readyState >= 2);
      })) {
        const a = getAudio();
        return fail(video?.error ? `meta-video-err-${video.error.code}` : a?.error ? `meta-audio-err-${a.error.code}` : "meta-timeout");
      }
      video.pause();
      if (getAudio()) getAudio().pause();
      while (current() && performance.now() < deadline) {
        const audio = syncPreloadAudio();
        let source = await sendPlaybackCommand("inspect", { id: attempt.id });
        if (!current()) return fail("aborted-before-inspect");
        if (!source || source.pending || source.id !== attempt.id || !Number.isFinite(source.seconds)) {
          if (attempt.fallbackPending && (performance.now() - startedAt) > 1500) {
            source = {
              id: attempt.id,
              seconds: Number(video.currentTime || 0),
              playing: true,
              rate: 1,
              syntheticFallback: true,
            };
          } else {
            if (++inspectMisses >= 24) return fail(source?.reason ? `inspect-${source.reason}` : "inspect-miss");
            await new Promise((resolve) => setTimeout(resolve, 120));
            continue;
          }
        }
        inspectMisses = 0;
        const sourceRate = Number.isFinite(source.rate) && source.rate > 0 ? source.rate : 1;
        video.playbackRate = sourceRate;
        if (audio) audio.playbackRate = sourceRate;

        const sampledAt = performance.now();
        if (requiresSubtitles && typeof notifyLiveSeekImmediate === "function" &&
            !hasHandoffSubtitles(source.seconds, video.duration)) {
          const drifted = previousSource
            ? Math.abs(source.seconds - (previousSource.seconds + (previousSource.playing
                ? (sampledAt - previousSource.sampledAt) * previousSource.rate / 1000 : 0))) > 2.5
            : Boolean(attempt.reusePlayer);
          if (drifted) notifyLiveSeekImmediate(source.seconds);
        }
        previousSource = { ...source, sampledAt, rate: sourceRate };
        const position = Math.min(source.seconds + (source.playing ? seekLead * video.playbackRate : 0),
          Math.max(0, (video.duration || Infinity) - 0.03));
        const drift = source.seconds - video.currentTime;
        // 스탠드바이가 약간 앞서 버퍼링된 경우 재시크하지 않고 일시정지 상태로 유튜브 재생 도달을 대기 (단, fallbackPending 합성 시크 제외)
        if (!source.syntheticFallback && source.playing && drift < -0.35 && drift >= -4.5 && video.readyState >= 2) {
          if (!video.paused) video.pause();
          if (audio && !audio.paused) audio.pause();
          await new Promise((resolve) => setTimeout(resolve, 90));
          continue;
        }
        if (!video.paused && source.playing && drift > 0.12 && drift <= 1.25 && hasLead(video, 0.35 * sourceRate)) {
          // Correction while muted avoids repeated CDN range seeks around the cutover.
          video.playbackRate = sourceRate * 1.45;
          if (audio) audio.playbackRate = video.playbackRate;
          await new Promise((resolve) => setTimeout(resolve, 140));
          continue;
        }
        const needSeek = source.playing
          ? (drift > 1.25 || drift < -4.5) && Math.abs(video.currentTime - position) > 0.08
          : Math.abs(video.currentTime - position) > 0.08;
        const seekStartedAt = performance.now();
        if (needSeek) {
          video.currentTime = position;
          if (audio) {
            if (!audio.paused) audio.pause();
            if (Math.abs(audio.currentTime - position) > 0.08) audio.currentTime = position;
          }
          if (source.playing) {
            // 일시정지된 숨겨진 비디오 요소가 readyState=1/2에서 정지하지 않도록 비디오만 음소거 프리버퍼링 시작 (오디오는 비디오 시크 후 동기화)
            void Promise.resolve(video.play()).catch(() => {});
          }
        }
        if (!await waitFor(() => {
          const a = syncPreloadAudio();
          return !video.seeking && video.readyState >= 2 && (!a || (!a.seeking && a.readyState >= 2));
        })) {
          const a = getAudio();
          return fail(video?.error ? `seek-video-err-${video.error.code}` : a?.error ? `seek-audio-err-${a.error.code}` : "seek-timeout");
        }
        const activeAudio = syncPreloadAudio();
        if (needSeek) {
          const seekSec = Math.max(0, (performance.now() - seekStartedAt) / 1000);
          seekLead = Math.min(5.0, Math.max(0.25, seekSec + 0.35));
          if (source.playing) {
            const latestDrift = (source.seconds + seekSec) - video.currentTime;
            if (latestDrift > 1.25) {
              // 실제 버퍼링에 걸린 시간만큼 리드를 키워 1회 재정렬
              continue;
            }
          }
        }

        if (source.playing) {
          if (activeAudio && Math.abs(activeAudio.currentTime - video.currentTime) > 0.12) {
            activeAudio.currentTime = video.currentTime;
            await waitFor(() => !activeAudio.seeking && activeAudio.readyState >= 2);
          }
          const start = video.currentTime;
          let refused = false;
          let playAborted = false;
          void Promise.resolve(video.play()).catch((err) => {
            if (err?.name === "AbortError") playAborted = true;
            else refused = true;
          });
          if (activeAudio) {
            void Promise.resolve(activeAudio.play()).catch((err) => {
              if (err?.name === "AbortError") playAborted = true;
              else refused = true;
            });
          }
          let resyncedAudioAt = 0;
          if (!await waitFor(() => {
            if (refused || playAborted) return true;
            const liveAudio = syncPreloadAudio();
            if (liveAudio && !video.seeking && video.readyState >= 3 && !liveAudio.seeking &&
                Math.abs(liveAudio.currentTime - video.currentTime) >= 0.45 &&
                performance.now() - resyncedAudioAt > 450) {
              resyncedAudioAt = performance.now();
              liveAudio.currentTime = video.currentTime;
            }
            return !video.paused && hasLead(video, 0.45 * sourceRate) &&
              video.currentTime > start + 0.02 &&
              (!liveAudio || (!liveAudio.paused && hasLead(liveAudio, 0.45 * sourceRate) &&
                Math.abs(liveAudio.currentTime - video.currentTime) < 0.45));
          })) {
            const a = getAudio();
            return fail(video?.error ? `play-video-err-${video.error.code}` : a?.error ? `play-audio-err-${a.error.code}` : "play-timeout");
          }
          if (refused) return fail("play-refused");
          if (playAborted) {
            await new Promise((resolve) => setTimeout(resolve, 60));
            continue;
          }
        } else {
          video.pause();
          if (activeAudio) activeAudio.pause();
        }

        // The child WebView pauses only if it still matches the running standby.
        if (attempt.phase !== "sync") {
          attempt.phase = "sync";
          renderHomeBrowser();
        }
        const captureReq = captureMisses < 3
          ? { id: attempt.id, expectedSeconds: video.currentTime, playing: source.playing }
          : { id: attempt.id };
        let cutover = await sendPlaybackCommand("capture", captureReq);
        if (!current()) {
          if (cutover && active && watchVideoId(homeBrowser.url) === attempt.id) {
            void sendPlaybackCommand("restore", shorts ? { ...cutover, shorts: true } : cutover);
          }
          return fail("aborted-at-capture");
        }
        if (!cutover) {
          if (attempt.fallbackPending && (source.syntheticFallback || (performance.now() - startedAt) > 2000) && !video.paused && video.readyState >= 2) {
            void sendPlaybackCommand("pause", { id: attempt.id });
            cutover = {
              id: attempt.id,
              seconds: Number(video.currentTime || 0),
              playing: true,
              muted: false,
            };
          } else {
            captureMisses += 1;
            seekLead = Math.min(5.0, Math.max(seekLead, ((performance.now() - sampledAt) / 1000) + 0.35));
            continue;
          }
        }
        const cutoverAudio = syncPreloadAudio();
        if (source.playing && (video.paused || video.readyState < 2 || (cutoverAudio && cutoverAudio.readyState < 2))) {
          if (cutover.playing) await sendPlaybackCommand("resume", { id: attempt.id });
          continue;
        }
        if (Number.isFinite(cutover.seconds) && Math.abs(video.currentTime - cutover.seconds) > 0.18) {
          video.currentTime = cutover.seconds;
          if (cutoverAudio && Math.abs(cutoverAudio.currentTime - cutover.seconds) > 0.18) cutoverAudio.currentTime = cutover.seconds;
        }

        committed = true;
        handoff = null;
        const subReadyAtCut = !requiresSubtitles
          || hasHandoffSubtitles(video.currentTime, video.duration)
          || hasHandoffSubtitles(Math.max(0, video.currentTime - 1.5), video.duration);
        state.liveHandoffAudio = {
          phase: "original",
          positionSec: video.currentTime,
          firstDubComplete: false,
          vocalSuppressionLatched: false,
          cutoverGraceUntilMs: performance.now() + 1400,
          subReadyAtCut,
          ytCaptionsOn: Boolean(cutover.captionsOn ?? source.captionsOn),
          ytCaptionTrack: cutover.captionTrack || source.captionTrack || null,
          ytAudioTrack: cutover.audioTrack || source.audioTrack || null,
        };
        video.playbackRate = sourceRate;
        video.muted = Boolean(originalMuted || cutover.muted);
        if (cutoverAudio) {
          cutoverAudio.playbackRate = sourceRate;
          cutoverAudio.muted = video.muted;
        }
        leave({ keepYoutubeResume: false, alreadyPaused: true });
        window.SnapTooltip?.hide?.(true);
        window.__snapSyncTranscriptViewport?.({
          force: Boolean(document.getElementById("liveAutoScroll")?.checked ?? true),
          instant: true,
        });
        document.getElementById("liveVideoStage")?.focus?.({ preventScroll: true });
        if (attempt.targetUpgradeQuality && typeof switchYouTubeQuality === "function") {
          const targetQ = attempt.targetUpgradeQuality;
          setTimeout(() => {
            if (!state.liveStarting && !state.liveResolving && watchVideoId(state.liveVideoPath) === attempt.id) {
              void switchYouTubeQuality(targetQ, { reason: "upgrade" });
            }
          }, 1400);
        }
        return { ...cutover, seconds: video.currentTime, ...(shorts ? { shorts: true } : {}) };
      }
      return fail("sync-deadline");
    } finally {
      preload.release();
    }
  }

  async function resumeInSnapPlayer(opts = {}) {
    if (handoff) {
      // 명시적 취소(fallback 버튼 등)에서만 취소하고, 일반 버튼 중복 클릭은 기존 핸드오프를 보호
      if (opts?.allowCancel && handoff.phase !== "sync") cancelHandoff();
      return;
    }
    const id = watchVideoId(homeBrowser.url);
    if (!active || !id) return;
    const shorts = new URL(homeBrowser.url).pathname.startsWith("/shorts/");
    const video = document.getElementById("liveVideo");
    const paired = document.getElementById("livePairedAudio");
    const reusePlayer = Boolean(video && watchVideoId(state.liveVideoPath) === id && state.liveSessionId &&
      !state.liveModelDirty && !state.liveStarting && !state.liveResolving);
    const attempt = { id, controller: new AbortController(), phase: "resolve", reusePlayer, fallbackPending: false };
    handoff = attempt;
    handoffNotice = "";
    renderHomeBrowser();

    try {
      let initial = null;
      const inspectDeadline = performance.now() + 4500;
      while (handoff === attempt && active && !attempt.controller.signal.aborted) {
        const probe = await sendPlaybackCommand("inspect", { id });
        if (handoff !== attempt || !active) return;
        if (probe?.unavailable) {
          handoffNotice = tr("yt.handoff.unavailable", "일반 영상이 재생되면 AI 자막으로 이어볼 수 있습니다.");
          return;
        }
        if (probe && !probe.pending && probe.id === id && Number.isFinite(probe.seconds) && probe.seconds >= 0) {
          initial = probe;
          break;
        }
        if (performance.now() >= inspectDeadline) {
          if (probe === null || probe?.pending) {
            initial = { id, seconds: 0, playing: true, fallbackPending: true };
            attempt.fallbackPending = true;
          }
          break;
        }
        await new Promise((resolve) => setTimeout(resolve, 180));
      }
      if (handoff !== attempt || !active) return;
      if (!initial || initial.id !== id || !Number.isFinite(initial.seconds) || initial.seconds < 0) {
        handoffNotice = tr("yt.handoff.unavailable", "일반 영상이 재생되면 AI 자막으로 이어볼 수 있습니다.");
        return;
      }
      const url = shorts ? `https://www.youtube.com/shorts/${id}` : `https://www.youtube.com/watch?v=${id}`;
      const prepare = (target) => prepareHandoffPlayback(attempt, target, shorts);
      let started;
      if (reusePlayer) {
        const requiresSubtitles = Boolean((document.getElementById("liveOverlayEnabled")?.checked ?? true) ||
          document.getElementById("liveTtsEnabled")?.checked);
        if (requiresSubtitles && !hasHandoffSubtitles(initial.seconds, video.duration) &&
            typeof notifyLiveSeekImmediate === "function") notifyLiveSeekImmediate(initial.seconds);
        started = await prepare({ video, audio: state.livePairedAudioActive ? paired : null,
          loadToken: state.liveLoadToken, requiresSubtitles });
      } else {
        const rawPref = String(state?.ytQualityPref || "").trim();
        const prefHeight = parseInt(rawPref, 10) || 0;
        const fastHandoffQ = prefHeight > 1080 ? "720p" : undefined;
        if (fastHandoffQ) attempt.targetUpgradeQuality = rawPref;
        const mediaMeta = await resolveYouTubeMetadata(url, fastHandoffQ, { signal: attempt.controller.signal });
        if (handoff !== attempt || !active) return;
        if (mediaMeta.is_live) {
          handoffNotice = tr("yt.handoff.unavailable", "일반 영상이 재생되면 AI 자막으로 이어볼 수 있습니다.");
          return;
        }
        const latest = await sendPlaybackCommand("inspect", { id });
        if (handoff !== attempt || !active) return;
        const effectiveSnapshot =
          latest && !latest.pending && latest.id === id && Number.isFinite(latest.seconds) && latest.seconds >= 0
            ? latest
            : initial;
        if (effectiveSnapshot.fallbackPending) attempt.fallbackPending = true;
        started = await loadAndStartLiveVideo(url, {
          forceReplace: true, fromYoutubeHome: true, keepPlaylist: true, mediaMeta, youtubePlayback: effectiveSnapshot,
          prepareYoutubeHandoff: prepare, signal: attempt.controller.signal, skipNativeDubPrompt: true,
        });
      }
      if (started && typeof sendLiveHeartbeat === "function") void sendLiveHeartbeat();
      if (!started && !attempt.controller.signal.aborted) {
        handoffNotice = tr("yt.handoff.staysYoutube", "전환에 실패했어요. YouTube에서 계속 볼 수 있어요.");
      }
    } catch {
      if (!attempt.controller.signal.aborted) {
        handoffNotice = tr("yt.handoff.staysYoutube", "전환에 실패했어요. YouTube에서 계속 볼 수 있어요.");
      }
    } finally {
      if (handoff === attempt) cancelHandoff();
    }
  }

  async function resumeInYoutube() {
    if (returningToYoutube) {
      completeYoutubeReturn(returningToYoutube, "cancelled");
      return;
    }
    const video = document.getElementById("liveVideo");
    const path = state.liveVideoPath;
    const id = watchVideoId(path);
    if (active || !id || !video || state.liveMediaMeta?.is_live) return;
    const snapshot = { id, seconds: Number(video.currentTime || 0), playing: !video.paused && !video.ended };
    if (new URL(path).pathname.startsWith("/shorts/")) snapshot.shorts = true;
    const attempt = { requestId: `yt-${Date.now()}-${++youtubeReturnSequence}` };
    const completion = new Promise((resolve) => { attempt.resolve = resolve; });
    returningToYoutube = attempt;
    if (snapshot.playing) pausedForBrowse = true;
    video.pause();
    syncPlaybackControls();
    const generation = browserSessionGen;
    attempt.timer = setTimeout(() => completeYoutubeReturn(attempt, "unavailable"), 22000);
    void Promise.resolve(sendPlaybackCommand("restore", { ...snapshot, requestId: attempt.requestId })).then((accepted) => {
      if (!accepted) completeYoutubeReturn(attempt, "unavailable");
    });
    const result = await completion;
    if (active || generation !== browserSessionGen || state.liveVideoPath !== path) return;
    if (result === "restored") {
      youtubeResumePromise = null;
      enter({ pausePlayback: false });
    } else {
      pausedForBrowse = false;
      if (snapshot.playing) void video.play().catch(() => {});
      if (result === "cancelled") return;
      const message = result === "autoplayBlocked"
        ? tr("yt.handoff.youtubeAutoplayBlocked", "YouTube에서 자동 재생이 차단됐어요. SnapPlayer에서 계속 볼 수 있어요.")
        : tr("yt.handoff.youtubeRestoreFailed", "YouTube에서 재생 위치를 맞추지 못했어요. SnapPlayer에서 계속 볼 수 있어요.");
      showToast(message, "", true);
    }
  }

  function completeYoutubeReturn(attempt, result) {
    if (attempt !== returningToYoutube) return;
    returningToYoutube = null;
    clearTimeout(attempt.timer);
    if (result !== "restored") void sendPlaybackCommand("pause", { requestId: attempt.requestId });
    attempt.resolve(result);
    renderHomeBrowser();
  }

  function isOverlayVisible(node) {
    if (!node) return false;
    if (node.hidden) return false;
    return !node.classList?.contains?.("hidden");
  }

  function hasOverlappingOverlay() {
    if (typeof document === "undefined" || typeof document.getElementById !== "function") return false;
    for (const id of [
      "settingsModal",
      "modelManagerModal",
      "vocabularyModal",
      "reprocessModal",
      "savedVideosModal",
      "playerDownloadsModal",
      "lexiconModal",
      "appDialogModal",
      "appShutdownOverlay",
      "playerOpenMenu",
      "playerMoreMenu",
      "playerQuickProfilePopover",
      "liveSourcePopover",
      "recentVideosMenu",
      "liveChapterPopover",
      "liveSubtitleSourcePopover",
    ]) {
      if (isOverlayVisible(document.getElementById(id))) return true;
    }
    try {
      if (menu?.matches?.(":popover-open")) return true;
    } catch {}
    return false;
  }

  function applyHomeStatePayload(nextState) {
    if (!nextState || typeof nextState !== "object") return;
    const revision = nextState.revision;
    if (homeBrowser.revision >= 0 && (!Number.isSafeInteger(revision) || revision < homeBrowser.revision)) return;
    if (Number.isSafeInteger(revision)) homeBrowser.revision = revision;
    if ("ready" in nextState) {
      homeBrowser.ready = Boolean(nextState.ready);
      if (!homeBrowser.ready) lastSyncedHomePayload = "";
    }
    if (nextState.url && homeBrowser.url !== nextState.url) {
      handoffNotice = "";
      homeBrowser.url = String(nextState.url);
    }
    if (nextState.title) homeBrowser.title = String(nextState.title);
    if ("canGoBack" in nextState) homeBrowser.canGoBack = Boolean(nextState.canGoBack);
    if ("canGoForward" in nextState) homeBrowser.canGoForward = Boolean(nextState.canGoForward);
    if ("loggedIn" in nextState) homeBrowser.loggedIn = Boolean(nextState.loggedIn);
    if ("adFilterEnabled" in nextState) homeBrowser.adFilterEnabled = nextState.adFilterEnabled;
    if ("errorCode" in nextState) homeBrowser.errorCode = String(nextState.errorCode || "");
    if ("error" in nextState) homeBrowser.error = String(nextState.error || "");
    if (handoff && watchVideoId(homeBrowser.url) !== handoff.id) cancelHandoff();
  }

  function updateToolbarToggleButton() {
    syncPlaybackControls();
    playerModeBtn?.setAttribute("aria-pressed", active ? "false" : "true");
    openExploreBtn?.setAttribute("aria-pressed", active ? "true" : "false");
  }

  function queryHomeAction(selector) {
    return youtubeHomeBar?.querySelector(selector) || youtubeHomeView?.querySelector(selector) || null;
  }

  function renderHomeBrowser() {
    updateToolbarToggleButton();
    const curUrl = String(homeBrowser.url || "https://www.youtube.com/");
    if (homeUrlEl) {
      homeUrlEl.textContent = curUrl;
      homeUrlEl.title = homeBrowser.title ? `${homeBrowser.title}\n${curUrl}` : curUrl;
    }
    if (homeTipEl) {
      const isAuthFlow = /accounts\.(google|youtube)\./i.test(curUrl);
      const isWatch = Boolean(watchVideoId(curUrl));
      const cleanTitle = String(homeBrowser.title || "").replace(/\s*[-–|·]\s*YouTube\s*$/i, "").trim();
      const showFallbackStatus = handoff && handoff.id !== mountedHandoffId;
      const status = handoffNotice || (showFallbackStatus ? [handoffFeedback(), handoffHelp()].filter(Boolean).join(" · ") : "");
      homeTipEl.textContent = status
        ? status
        : isAuthFlow
        ? tr("yt.explore.homeAuthTip", "비밀번호·2단계 인증으로 로그인하세요")
        : isWatch && cleanTitle
        ? cleanTitle
        : !homeBrowser.loggedIn
        ? tr("yt.explore.homeLoginHint", "YouTube 한 번 로그인 시 이 창에 유지됩니다")
        : "";
      homeTipEl.title = status || (homeBrowser.title ? `${homeBrowser.title}\n${curUrl}` : curUrl);
    }
    const backBtn = queryHomeAction('[data-home-action="back"]');
    const fwdBtn = queryHomeAction('[data-home-action="forward"]');
    const adFilterBtn = queryHomeAction('[data-home-action="toggle_ad_filter"]');
    const extBtn = queryHomeAction('[data-home-action="open_external"]');
    if (backBtn) backBtn.disabled = !isDesktopHomeSupported() || !homeBrowser.canGoBack;
    if (fwdBtn) fwdBtn.disabled = !isDesktopHomeSupported() || !homeBrowser.canGoForward;
    if (adFilterBtn) {
      adFilterBtn.hidden = !isDesktopHomeSupported() || !watchVideoId(curUrl)
        || new URL(curUrl).pathname !== "/watch" || typeof homeBrowser.adFilterEnabled !== "boolean";
      adFilterBtn.disabled = !homeBrowser.ready || Boolean(handoff || returningToYoutube);
      const filterOn = Boolean(homeBrowser.adFilterEnabled);
      adFilterBtn.classList?.toggle?.("is-filter-on", filterOn);
      adFilterBtn.classList?.toggle?.("is-filter-off", !filterOn);
      adFilterBtn.setAttribute?.("aria-pressed", filterOn ? "true" : "false");
      adFilterBtn.textContent = filterOn
        ? tr("yt.explore.adFilterRetry", "필터 ON")
        : tr("yt.explore.adFilterEnable", "필터 OFF");
      adFilterBtn.title = filterOn
        ? tr("yt.explore.adFilterRetryTitle", "광고 필터 적용 중 · 클릭 시 필터 끄고 새로고침")
        : tr("yt.explore.adFilterEnableTitle", "광고 필터 꺼짐 · 클릭 시 다시 켜고 새로고침");
    }
    if (extBtn) {
      const extBase = tr("yt.explore.homeOpenExternalTitle", "외부 브라우저에서 열기");
      extBtn.title = curUrl ? `${extBase}\n${curUrl}` : extBase;
    }
    if (homeFallback) {
      const hideFallback = isDesktopHomeSupported() && homeBrowser.ready && !homeBrowser.error;
      homeFallback.hidden = hideFallback;
    }
    if (homeRetryBtn) homeRetryBtn.hidden = !isDesktopHomeSupported() || !homeBrowser.errorCode;
    if (homeFallbackMsg) {
      if (!isDesktopHomeSupported()) {
        homeFallbackMsg.textContent = tr(
          "yt.explore.homeDesktopOnlyMsg",
          "실제 YouTube 홈 화면 임베드는 SnapPlayer 데스크톱 앱 창에서 지원됩니다. 아래 버튼으로 브라우저에서 열거나 플레이어로 돌아갈 수 있습니다."
        );
        homeFallbackMsg.removeAttribute?.("title");
      } else if (homeBrowser.error || homeBrowser.errorCode) {
        const code = String(homeBrowser.errorCode || "").trim();
        const codeKey = code ? `yt.explore.homeErrorCode.${code}` : "";
        const localized =
          codeKey && typeof window.SnapI18n?.t === "function" ? window.SnapI18n.t(codeKey) : "";
        homeFallbackMsg.textContent =
          localized && localized !== codeKey
            ? localized
            : tr("yt.explore.homeErrorGeneric", "YouTube 홈 화면을 불러오지 못했습니다.");
        if (homeBrowser.error) {
          homeFallbackMsg.title = String(homeBrowser.error);
        } else {
          homeFallbackMsg.removeAttribute?.("title");
        }
      } else {
        homeFallbackMsg.textContent = tr("yt.explore.homeLoadingMsg", "YouTube 홈 화면을 불러오는 중...");
        homeFallbackMsg.removeAttribute?.("title");
      }
    }
  }

  function clearYoutubeHomeSnapshot() {
    if (!homeSnapshotEl) return;
    homeSnapshotEl.classList?.add?.("hidden");
    try {
      homeSnapshotEl.removeAttribute?.("src");
    } catch {}
    homeSnapshotEl.src = "";
  }

  function syncYoutubeHomeBrowser(forceVisible = null) {
    const inPlayerTab = typeof state === "undefined" || state.mode !== "batch";
    const overlayBlocking = Boolean(active && inPlayerTab && !document.hidden && hasOverlappingOverlay());
    const wantVisible =
      forceVisible === null
        ? Boolean(active && inPlayerTab && !document.hidden && !overlayBlocking)
        : Boolean(forceVisible);
    if (!active) {
      clearYoutubeHomeSnapshot();
    }
    if (!isDesktopHomeSupported()) return;
    let payload = {
      visible: false,
      preserveSnapshot: Boolean(forceVisible === null && overlayBlocking && active),
    };
    if (forceVisible === false) payload.exitFullscreen = true;
    if (wantVisible && homeStage && typeof homeStage.getBoundingClientRect === "function") {
      const rect = homeStage.getBoundingClientRect();
      const cl = Number(homeStage.clientLeft || 0);
      const ct = Number(homeStage.clientTop || 0);
      const cw = Number(homeStage.clientWidth || 0) || Math.max(0, Number(rect?.width || 0) - cl * 2);
      const ch = Number(homeStage.clientHeight || 0) || Math.max(0, Number(rect?.height || 0) - ct * 2);
      if (rect && cw >= 48 && ch >= 48) {
        payload = {
          visible: true,
          x: rect.left + cl,
          y: rect.top + ct,
          width: cw,
          height: ch,
          viewportWidth: window.innerWidth || 1280,
          viewportHeight: window.innerHeight || 800,
        };
      }
    }
    const payloadKey = JSON.stringify(payload);
    if (forceVisible === null && homeBrowser.ready && payloadKey === lastSyncedHomePayload) {
      if (wantVisible && !hasOverlappingOverlay()) clearYoutubeHomeSnapshot();
      syncInFlightPromise = null;
      return;
    }
    lastSyncedHomePayload = payloadKey;
    const reqSeq = ++syncReqSeq;
    const reqGen = browserSessionGen;
    try {
      const ret = window.pywebview.api.sync_youtube_home_browser(payload);
      if (ret && typeof ret.then === "function") {
        const tracked = ret
          .then((st) => {
            if (reqSeq !== syncReqSeq || reqGen !== browserSessionGen) return;
            applyHomeStatePayload(st);
            if (wantVisible && active && !hasOverlappingOverlay()) {
              clearYoutubeHomeSnapshot();
            }
            if (active) renderHomeBrowser();
          })
          .catch(() => {
            lastSyncedHomePayload = "";
          });
        syncInFlightPromise = tracked;
        void tracked;
        return;
      }
      syncInFlightPromise = null;
      if (wantVisible && !hasOverlappingOverlay()) {
        clearYoutubeHomeSnapshot();
      }
    } catch {
      syncInFlightPromise = null;
      lastSyncedHomePayload = "";
    }
  }

  function runYoutubeHomeCommand(action, url = "") {
    if (action === "player") {
      leave({ resumePlayback: true });
      return;
    }
    if (action === "open_external") {
      const targetUrl = url || homeBrowser.url || "https://www.youtube.com/";
      if (!isDesktopHomeSupported()) {
        window.open(targetUrl, "_blank", "noopener,noreferrer");
        return;
      }
      url = targetUrl;
    }
    if (!isDesktopHomeSupported()) return;
    const reqSeq = ++syncReqSeq;
    const reqGen = browserSessionGen;
    try {
      const ret = window.pywebview.api.youtube_home_command(action, url);
      if (ret && typeof ret.then === "function") {
        void ret
          .then((st) => {
            if (reqSeq !== syncReqSeq || reqGen !== browserSessionGen) return;
            applyHomeStatePayload(st);
            if (active) renderHomeBrowser();
          })
          .catch(() => {});
      }
    } catch {}
  }

  function enter({ url = "", pausePlayback = true } = {}) {
    if (!youtubeHomeView || !playerGrid) return false;
    if (returningToYoutube) completeYoutubeReturn(returningToYoutube, "cancelled");
    document.getElementById("liveVideoContextMenu")?.hidePopover?.();
    const pendingResumeCheck = !url && !returningToYoutube && !handoff ? youtubeResumePromise : null;
    const resumeGen = ++youtubeResumeToken;
    youtubeResumePromise = null;
    if (typeof closeAllToolbarDropdowns === "function") closeAllToolbarDropdowns();
    if (typeof state !== "undefined" && state.mode === "batch") {
      document.getElementById("tabPlayerBtn")?.click();
    }
    if (typeof window !== "undefined" && typeof window.__snapExitFullscreen === "function") {
      window.__snapExitFullscreen({ restorePlayback: false });
    } else if (typeof document !== "undefined") {
      if (document.fullscreenElement) {
        try { document.exitFullscreen?.().catch?.(() => {}); } catch {}
      }
      document.getElementById("liveVideoStage")?.classList?.remove?.("is-pseudo-fullscreen");
      document.body?.classList?.remove?.("desktop-fullscreen");
      try { window.pywebview?.api?.set_fullscreen?.(false)?.catch?.(() => {}); } catch {}
    }
    if (pausePlayback) {
      if (typeof cancelFirstDubPlaybackGate === "function") cancelFirstDubPlaybackGate();
      const video = document.getElementById("liveVideo");
      const paired = document.getElementById("livePairedAudio");
      const wasPlaying = Boolean(video && !video.paused && !video.ended);
      if (wasPlaying) pausedForBrowse = true;
      try { video?.pause?.(); } catch {}
      try { paired?.pause?.(); } catch {}
    }
    browserSessionGen += 1;
    lastSyncedHomePayload = "";
    const entrySeq = ++syncReqSeq;
    const entryGen = browserSessionGen;
    active = true;
    youtubeHomeView.classList.remove("hidden");
    playerWorkspace?.classList?.add?.("is-youtube-home");
    playerGrid.classList.add("is-youtube-home");
    renderHomeBrowser();
    if (isDesktopHomeSupported()) {
      try {
        const ret = window.pywebview.api.get_youtube_home_state?.();
        if (ret && typeof ret.then === "function") {
          void ret
            .then((st) => {
              if (entrySeq !== syncReqSeq || entryGen !== browserSessionGen) return;
              applyHomeStatePayload(st);
              if (active) renderHomeBrowser();
            })
            .catch(() => {});
        }
      } catch {}
    }
    if (url) {
      runYoutubeHomeCommand("navigate", url);
    }
    requestAnimationFrame(() => {
      syncYoutubeHomeBrowser();
      const syncDone = syncInFlightPromise;
      if (!pendingResumeCheck) return;
      void Promise.all([Promise.resolve(pendingResumeCheck), Promise.resolve(syncDone)])
        .then(([pauseInfo]) => {
          if (!active || resumeGen !== youtubeResumeToken || handoff || returningToYoutube) return;
          const targetId = String(pauseInfo?.id || "");
          if (!pauseInfo?.pausedActive || !targetId || watchVideoId(homeBrowser.url) !== targetId) return;
          void sendPlaybackCommand("resume", { id: targetId });
        })
        .catch(() => {});
    });
    return true;
  }

  function leave({ resumePlayback = false, cancelledRestore = returningToYoutube?.requestId, keepYoutubeResume = true, alreadyPaused = false } = {}) {
    const pausing = active && !alreadyPaused ? sendPlaybackCommand("pause", cancelledRestore ? { requestId: cancelledRestore } : null) : null;
    youtubeResumeToken += 1;
    youtubeResumePromise = (active && keepYoutubeResume && !cancelledRestore && !handoff) ? pausing : null;
    cancelHandoff();
    const resume = Boolean(resumePlayback && pausedForBrowse);
    pausedForBrowse = false;
    active = false;
    handoffNotice = "";
    browserSessionGen += 1;
    lastSyncedHomePayload = "";
    if (returningToYoutube) completeYoutubeReturn(returningToYoutube, "cancelled");
    syncReqSeq += 1;
    syncYoutubeHomeBrowser(false);
    youtubeHomeView?.classList.add("hidden");
    playerWorkspace?.classList?.remove?.("is-youtube-home");
    playerGrid?.classList.remove("is-youtube-home");
    updateToolbarToggleButton();
    window.__snapSyncTranscriptViewport?.({ instant: true });
    if (resume) {
      const generation = browserSessionGen;
      void Promise.resolve(pausing).then(() => {
        if (!active && generation === browserSessionGen) document.getElementById("liveVideo")?.play?.().catch?.(() => {});
      });
    }
    return true;
  }

  function toggle() {
    if (active) return leave({ resumePlayback: true });
    return enter({ pausePlayback: true });
  }

  function openChannel(channelUrl) {
    const clean = String(channelUrl || "").trim();
    if (!clean) return false;
    return enter({ url: clean, pausePlayback: true });
  }

  window.__snapUpdateYoutubeHomeState = (nextState) => {
    applyHomeStatePayload(nextState);
    if (active) renderHomeBrowser();
  };

  window.__snapYoutubeRestoreResult = ({ requestId, result } = {}) => {
    if (returningToYoutube && returningToYoutube.requestId === requestId) completeYoutubeReturn(returningToYoutube, result);
  };

  window.__snapSetYoutubeHomeSnapshot = (dataUrl) => {
    const clean = String(dataUrl || "").trim();
    if (!clean || !active || !hasOverlappingOverlay()) {
      clearYoutubeHomeSnapshot();
      return false;
    }
    if (!homeSnapshotEl) return false;
    homeSnapshotEl.src = clean;
    homeSnapshotEl.classList?.remove?.("hidden");
    return true;
  };

  window.__snapYoutubeHome = {
    isActive: () => active,
    enter,
    leave,
    toggle,
    openChannel,
    sync: () => syncYoutubeHomeBrowser(),
    runCommand: runYoutubeHomeCommand,
    syncPlaybackControls,
  };

  // 하단 채널 아바타 클릭 메뉴 (인앱 채널 열기 · 외부 열기)
  function avatar(channel) {
    const badge = document.createElement("span");
    badge.className = "channel-library-avatar";
    badge.textContent = (channel.name || "?").trim().slice(0, 1).toUpperCase();
    if (channel.avatar) {
      const img = new Image();
      img.alt = "";
      img.loading = "lazy";
      img.decoding = "async";
      img.referrerPolicy = "no-referrer";
      img.addEventListener("error", () => img.remove());
      img.src = channel.avatar;
      badge.append(img);
    }
    return badge;
  }

  function currentChannel() {
    const meta = typeof state !== "undefined" ? state.liveMediaMeta : null;
    if (!meta?.uploader || typeof isYouTubeUrl !== "function" || !isYouTubeUrl(state.liveVideoPath)) return null;
    for (const address of [meta.channel_url, meta.uploader_url]) {
      try {
        const url = new URL(address);
        if (
          !["www.youtube.com", "youtube.com", "m.youtube.com"].includes(url.hostname) ||
          !["https:", "http:"].includes(url.protocol)
        ) {
          continue;
        }
        const path = decodeURIComponent(url.pathname);
        const key = path.match(/^\/((?:channel\/UC[A-Za-z0-9_-]{22})|(?:@|user\/|c\/)[\p{L}\p{N}_.-]{1,100})(?:\/|$)/u)?.[1];
        if (key) return { key, name: meta.uploader, avatar: meta.channel_avatar || meta.uploader_avatar };
      } catch {}
    }
    return { name: meta.uploader, avatar: meta.channel_avatar || meta.uploader_avatar };
  }

  const menu = document.createElement("div");
  menu.id = "channelProfileMenu";
  menu.setAttribute("popover", "auto");
  menu.setAttribute("aria-label", tr("channel.menuAria", "채널 메뉴"));
  menu.setAttribute("data-i18n-aria-label", "channel.menuAria");
  document.body.append(menu);

  function menuButton(label, handler) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = label;
    btn.onclick = handler;
    return btn;
  }

  function showProfile(trigger) {
    if (menu.matches(":popover-open")) {
      menu.hidePopover();
      return;
    }
    const channel = currentChannel();
    if (!channel) return;
    const heading = document.createElement("div");
    heading.className = "channel-profile-heading";
    const identity = document.createElement("div");
    identity.textContent = channel.name;
    if (channel.key?.startsWith("@")) {
      const handle = document.createElement("small");
      handle.textContent = channel.key;
      identity.append(handle);
    }
    heading.append(avatar(channel), identity);

    const openInApp = menuButton(tr("yt.explore.openChannelInApp", "SnapPlayer에서 채널 열기"), () => {
      menu.hidePopover();
      if (!channel.key) return;
      openChannel("https://www.youtube.com/" + channel.key);
    });
    openInApp.disabled = !channel.key;

    const openExternal = menuButton(tr("yt.explore.chHome", "YouTube 채널 홈 ↗"), () => {
      menu.hidePopover();
      if (!channel.key) return;
      window.open("https://www.youtube.com/" + channel.key, "_blank", "noopener,noreferrer");
    });
    openExternal.disabled = !channel.key;

    menu.replaceChildren(heading, openInApp, openExternal);
    const rect = profile?.getBoundingClientRect();
    if (rect) {
      menu.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - 236)) + "px";
      menu.style.bottom = Math.max(8, window.innerHeight - rect.top + 8) + "px";
    }
    menu.showPopover();
    trigger.setAttribute("aria-expanded", "true");
    menu.querySelector("button:enabled")?.focus();
    const observer = new MutationObserver(() => {
      if (!currentChannel() || currentChannel()?.key !== channel.key || profile?.classList.contains("hidden")) {
        menu.hidePopover();
      }
    });
    if (profile) {
      observer.observe(profile, { attributes: true, attributeFilter: ["class", "data-avatar-key"] });
    }
    function onClose() {
      if (menu.matches(":popover-open")) return;
      observer.disconnect();
      menu.removeEventListener("toggle", onClose);
    }
    menu.addEventListener("toggle", onClose);
  }

  menu.addEventListener("toggle", () => {
    for (const trigger of document.querySelectorAll('[aria-controls="channelProfileMenu"]')) {
      trigger.setAttribute("aria-expanded", String(menu.matches(":popover-open")));
    }
    if (active) syncYoutubeHomeBrowser();
  });
  document.getElementById("liveMediaMetaText")?.addEventListener("click", (event) => {
    const trigger = event.target.closest(".channel-profile-trigger");
    if (trigger) showProfile(trigger);
  });
  if (profile) profile.onclick = () => showProfile(profile);

  // 모달/드롭다운 열림 감지로 자식 WebView2가 HTML 팝업을 가리지 않도록 자동 숨김/복원
  if (typeof MutationObserver === "function" && typeof document.getElementById === "function") {
    const overlayObserver = new MutationObserver(() => {
      if (active) syncYoutubeHomeBrowser();
    });
    for (const id of [
      "settingsModal",
      "modelManagerModal",
      "vocabularyModal",
      "reprocessModal",
      "savedVideosModal",
      "playerDownloadsModal",
      "lexiconModal",
      "appDialogModal",
      "appShutdownOverlay",
      "playerOpenMenu",
      "playerMoreMenu",
      "playerQuickProfilePopover",
      "liveSourcePopover",
      "recentVideosMenu",
      "liveChapterPopover",
      "liveSubtitleSourcePopover",
    ]) {
      const node = document.getElementById(id);
      if (node && typeof overlayObserver.observe === "function") {
        overlayObserver.observe(node, { attributes: true, attributeFilter: ["class", "hidden"] });
      }
    }
  }

  window.addEventListener("resize", () => {
    if (menu.matches(":popover-open")) menu.hidePopover();
    if (active) syncYoutubeHomeBrowser();
  });
  if (typeof document.addEventListener === "function") {
    document.addEventListener("visibilitychange", () => {
      if (active) syncYoutubeHomeBrowser();
    });
  }
  if (typeof ResizeObserver === "function" && homeStage) {
    new ResizeObserver(() => {
      if (active) syncYoutubeHomeBrowser();
    }).observe(homeStage);
  }
  for (const scope of [youtubeHomeBar, youtubeHomeView]) {
    if (!scope) continue;
    for (const actionBtn of scope.querySelectorAll("[data-home-action]")) {
      actionBtn.onclick = () => runYoutubeHomeCommand(actionBtn.dataset.homeAction);
    }
  }
  if (openExploreBtn) {
    openExploreBtn.onclick = () => !active && enter();
  }
  if (playerModeBtn) {
    playerModeBtn.onclick = () => active && leave({ resumePlayback: true });
  }
  resumeInYoutubeBtn?.addEventListener("click", resumeInYoutube);
  handoffFallbackBtn?.addEventListener("click", () => resumeInSnapPlayer({ allowCancel: true }));
  if (emptyYoutubeBtn) {
    emptyYoutubeBtn.onclick = (e) => {
      e?.stopPropagation?.();
      enter({ pausePlayback: false });
    };
  }

  window.SnapI18n?.apply?.(youtubeHomeBar);
  window.SnapI18n?.apply?.(youtubeHomeView);
  updateToolbarToggleButton();
  window.addEventListener("snapplayer:langchange", () => {
    menu.setAttribute("aria-label", tr("channel.menuAria", "채널 메뉴"));
    if (youtubeHomeBar) window.SnapI18n?.apply?.(youtubeHomeBar);
    if (youtubeHomeView) window.SnapI18n?.apply?.(youtubeHomeView);
    renderHomeBrowser();
  });

  function applyStartupViewPreference() {
    try {
      const pref = String(localStorage.getItem("snapplayer.startupView.v1") || "player").trim();
      if (pref !== "youtube") return;
    } catch {
      return;
    }
    const launchParams = typeof window !== "undefined" ? new URLSearchParams(window.location?.search || "") : null;
    if (launchParams?.get("video") || launchParams?.get("path") || launchParams?.get("url")) return;
    if (typeof state !== "undefined" && (state?.liveVideoPath || state?.liveStarting || state?.liveResolving)) return;
    if (!active) enter({ pausePlayback: false });
    else syncYoutubeHomeBrowser();
  }

  window.addEventListener("pywebviewready", () => {
    syncPlaybackControls();
    if (active) syncYoutubeHomeBrowser();
    else applyStartupViewPreference();
  });
  setTimeout(applyStartupViewPreference, 0);
})();
