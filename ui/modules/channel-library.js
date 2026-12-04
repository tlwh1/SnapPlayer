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
      resumeInYoutubeBtn.disabled = !available || returningToYoutube || Boolean(state.liveResolving || state.liveStarting);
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
    if (stage === "sync") return tr("yt.handoff.syncing", "재생 위치 맞추는 중…");
    return stage ? tr("yt.handoff.preparingAt", "재생을 유지하며 이어보기 준비 중…")
      : tr("yt.handoff.toPlayer", "AI 자막으로 이어보기");
  }

  function handoffHelp() {
    return tr("yt.handoff.continues", "현재 영상은 계속 볼 수 있어요 · 누르면 취소");
  }

  function syncNativeHandoffControl(force = false) {
    const api = window.pywebview?.api;
    if (typeof api?.sync_youtube_handoff_control !== "function") return;
    const payload = {
      id: nativeHandoffId(),
      label: handoffFeedback(),
      detail: handoff ? handoffHelp() : "",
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
    const text = handoffFeedback();
    if (label) {
      if (label.textContent !== text) label.textContent = text;
    }
    handoffFallbackBtn.classList.toggle("is-handoff-busy", Boolean(handoff));
    const hint = handoff ? `${text}\n${handoffHelp()}` : text;
    if (handoffFallbackBtn.getAttribute("data-tooltip") !== hint) handoffFallbackBtn.title = hint;
    handoffFallbackBtn.setAttribute("aria-label", hint);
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
    }
    if (event?.action === "activate" && event.id && event.id === nativeHandoffId()) return resumeInSnapPlayer();
  };

  function cancelHandoff() {
    if (!handoff) return;
    const attempt = handoff;
    handoff = null;
    attempt.controller.abort();
    renderHomeBrowser();
  }

  async function prepareHandoffPlayback(attempt, { video, audio, loadToken }, shorts) {
    const deadline = performance.now() + 12000;
    const current = () => handoff === attempt && active && !attempt.controller.signal.aborted &&
      state.liveLoadToken === loadToken && watchVideoId(homeBrowser.url) === attempt.id;
    const waitFor = async (ready) => {
      while (current() && performance.now() < deadline) {
        if (video?.error || audio?.error) return false;
        if (ready()) return true;
        await new Promise((resolve) => setTimeout(resolve, 32));
      }
      return false;
    };
    if (!video || !current()) return null;

    const originalMuted = video.muted;
    const originalRate = video.playbackRate;
    const originalPreload = video.preload;
    const preload = {
      release() {
        if (state.liveHandoffPreload !== preload) return;
        playerWorkspace?.classList.remove("is-handoff-staging");
        video.preload = originalPreload;
        if (!committed) {
          video.pause();
          video.muted = originalMuted;
          video.playbackRate = originalRate;
          if (audio) { audio.pause(); audio.muted = originalMuted; }
        }
        state.liveHandoffPreload = null;
      },
    };
    state.liveHandoffPreload = preload;
    playerWorkspace?.classList.add("is-handoff-staging");
    attempt.phase = "buffer";
    renderHomeBrowser();
    let committed = false;
    let seekLead = 0.08;
    try {
      video.muted = true;
      if (audio) audio.muted = true;
      video.preload = "auto";
      // Chromium may defer loading a hidden element indefinitely until play is requested.
      // Keep the standby muted until the remote player has acknowledged the cutover.
      if (video.readyState < 1) void video.play().catch(() => {});
      const audioReady = typeof ensureTtsDubber === "function"
        ? ensureTtsDubber()?.preparePlaybackAudio?.() : null;
      if (!await waitFor(() => video.readyState >= 1 && (!audio || audio.readyState >= 1))) return null;
      video.pause();
      while (current() && performance.now() < deadline) {
        const source = await sendPlaybackCommand("inspect", { id: attempt.id });
        if (!current() || !source || source.id !== attempt.id || !Number.isFinite(source.seconds)) return null;
        const sourceRate = Number.isFinite(source.rate) && source.rate > 0 ? source.rate : 1;
        video.playbackRate = sourceRate;

        const sampledAt = performance.now();
        const position = Math.min(source.seconds + (source.playing ? seekLead * video.playbackRate : 0),
          Math.max(0, (video.duration || Infinity) - 0.03));
        const drift = source.seconds - video.currentTime;
        if (!video.paused && source.playing && Math.abs(drift) > 0.12 && Math.abs(drift) <= 2) {
          // Correction while muted avoids repeated CDN range seeks around the cutover.
          video.playbackRate = sourceRate * (drift > 0 ? 1.5 : 0.5);
          await new Promise((resolve) => setTimeout(resolve, 160));
          continue;
        }
        if ((video.paused || !source.playing || Math.abs(drift) > 2) &&
            Math.abs(video.currentTime - position) > 0.08) video.currentTime = position;
        if (!await waitFor(() => !video.seeking && video.readyState >= (source.playing ? 3 : 2) &&
          (!audio || (!audio.seeking && audio.readyState >= (source.playing ? 3 : 2))))) return null;

        if (source.playing) {
          const start = video.currentTime;
          let refused = false;
          void Promise.resolve(video.play()).catch(() => { refused = true; });
          if (!await waitFor(() => refused || (!video.paused && video.readyState >= 3 &&
            video.currentTime > start + 0.02 && (!audioReady || audioReady()) &&
            (!audio || (!audio.paused && audio.readyState >= 3 &&
              Math.abs(audio.currentTime - video.currentTime) < 0.25))))) return null;
          if (refused) return null;
        } else {
          video.pause();
        }

        // The child WebView pauses only if it still matches the running standby.
        if (attempt.phase !== "sync") {
          attempt.phase = "sync";
          renderHomeBrowser();
        }
        const cutover = await sendPlaybackCommand("capture", {
          id: attempt.id, expectedSeconds: video.currentTime, playing: source.playing,
        });
        if (!current()) {
          if (cutover && active && watchVideoId(homeBrowser.url) === attempt.id) {
            void sendPlaybackCommand("restore", shorts ? { ...cutover, shorts: true } : cutover);
          }
          return null;
        }
        if (!cutover) {
          seekLead = Math.min(1.25, (performance.now() - sampledAt) / 1000);
          continue;
        }

        committed = true;
        handoff = null;
        state.liveHandoffDubFloor = video.currentTime;
        state.liveHandoffDryAudio = true;
        video.playbackRate = sourceRate;
        video.muted = Boolean(originalMuted || cutover.muted);
        if (audio) {
          audio.playbackRate = sourceRate;
          audio.muted = video.muted;
        }
        leave({ keepYoutubeResume: false, alreadyPaused: true });
        return { ...cutover, seconds: video.currentTime, ...(shorts ? { shorts: true } : {}) };
      }
      return null;
    } finally {
      preload.release();
    }
  }

  async function resumeInSnapPlayer() {
    if (handoff) {
      cancelHandoff();
      return;
    }
    const id = watchVideoId(homeBrowser.url);
    if (!active || !id) return;
    const shorts = new URL(homeBrowser.url).pathname.startsWith("/shorts/");
    const attempt = { id, controller: new AbortController(), phase: "resolve" };
    handoff = attempt;
    renderHomeBrowser();

    try {
      const initial = await sendPlaybackCommand("inspect", { id });
      if (handoff !== attempt || !active) return;
      if (!initial || initial.id !== id || !Number.isFinite(initial.seconds) || initial.seconds < 0) {
        showToast(tr("yt.handoff.unavailable", "일반 영상이 재생되면 AI 자막으로 이어볼 수 있습니다."), "", true);
        return;
      }
      const url = shorts ? `https://www.youtube.com/shorts/${id}` : `https://www.youtube.com/watch?v=${id}`;
      const prepare = (target) => prepareHandoffPlayback(attempt, target, shorts);
      const video = document.getElementById("liveVideo");
      const paired = document.getElementById("livePairedAudio");
      let started;
      if (video && watchVideoId(state.liveVideoPath) === id && state.liveSessionId &&
          !state.liveModelDirty && !state.liveStarting && !state.liveResolving) {
        started = await prepare({ video, audio: state.livePairedAudioActive ? paired : null, loadToken: state.liveLoadToken });
        if (started && typeof notifyLiveSeekImmediate === "function") notifyLiveSeekImmediate(started.seconds);
      } else {
        const mediaMeta = await resolveYouTubeMetadata(url, undefined, { signal: attempt.controller.signal });
        if (handoff !== attempt || !active) return;
        if (mediaMeta.is_live) throw new Error(tr("yt.handoff.unavailable", "일반 영상이 재생되면 AI 자막으로 이어볼 수 있습니다."));
        started = await loadAndStartLiveVideo(url, {
          forceReplace: true, fromYoutubeHome: true, keepPlaylist: true, mediaMeta, youtubePlayback: initial,
          prepareYoutubeHandoff: prepare, signal: attempt.controller.signal, skipNativeDubPrompt: true,
        });
      }
      if (!started && !attempt.controller.signal.aborted) {
        showToast(tr("yt.handoff.openFailed", "AI 자막으로 전환하지 못했습니다."), "", true);
      }
    } catch (error) {
      if (!attempt.controller.signal.aborted) {
        showToast(tr("yt.handoff.openFailed", "AI 자막으로 전환하지 못했습니다."), error.message, true);
      }
    } finally {
      if (handoff === attempt) cancelHandoff();
    }
  }

  async function resumeInYoutube() {
    const video = document.getElementById("liveVideo");
    const id = watchVideoId(state.liveVideoPath);
    if (active || returningToYoutube || !id || !video || state.liveMediaMeta?.is_live) return;
    const snapshot = { id, seconds: Number(video.currentTime || 0), playing: !video.paused && !video.ended };
    if (new URL(state.liveVideoPath).pathname.startsWith("/shorts/")) snapshot.shorts = true;
    const attempt = { requestId: `yt-${Date.now()}-${++youtubeReturnSequence}` };
    const completion = new Promise((resolve) => { attempt.resolve = resolve; });
    returningToYoutube = attempt;
    syncPlaybackControls();
    enter();
    const generation = browserSessionGen;
    attempt.timer = setTimeout(() => completeYoutubeReturn(attempt, "unavailable"), 22000);
    void Promise.resolve(sendPlaybackCommand("restore", { ...snapshot, requestId: attempt.requestId })).then((accepted) => {
      if (!accepted) completeYoutubeReturn(attempt, "unavailable");
    });
    const result = await completion;
    if (active && generation === browserSessionGen && result !== "restored" && result !== "cancelled") {
      leave({ resumePlayback: true, cancelledRestore: attempt.requestId });
      const message = result === "autoplayBlocked"
        ? tr("yt.handoff.youtubeAutoplayBlocked", "YouTube에서 자동 재생이 차단되어 SnapPlayer로 돌아왔습니다.")
        : tr("yt.handoff.youtubeRestoreFailed", "YouTube에서 재생 위치를 복원하지 못해 SnapPlayer로 돌아왔습니다.");
      showToast(message, "", true);
    }
  }

  function completeYoutubeReturn(attempt, result) {
    if (attempt !== returningToYoutube) return;
    returningToYoutube = null;
    clearTimeout(attempt.timer);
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
    if (nextState.url) homeBrowser.url = String(nextState.url);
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
      homeTipEl.textContent = returningToYoutube
        ? tr("yt.handoff.youtubeRestoring", "YouTube 재생 위치를 복원하는 중…")
        : handoff
        ? handoffFeedback()
        : isAuthFlow
        ? tr("yt.explore.homeAuthTip", "비밀번호·2단계 인증으로 로그인하세요")
        : isWatch && cleanTitle
        ? cleanTitle
        : !homeBrowser.loggedIn
        ? tr("yt.explore.homeLoginHint", "YouTube 한 번 로그인 시 이 창에 유지됩니다")
        : "";
      homeTipEl.title = homeBrowser.title ? `${homeBrowser.title}\n${curUrl}` : curUrl;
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
    browserSessionGen += 1;
    lastSyncedHomePayload = "";
    if (returningToYoutube) completeYoutubeReturn(returningToYoutube, "cancelled");
    syncReqSeq += 1;
    syncYoutubeHomeBrowser(false);
    youtubeHomeView?.classList.add("hidden");
    playerWorkspace?.classList?.remove?.("is-youtube-home");
    playerGrid?.classList.remove("is-youtube-home");
    updateToolbarToggleButton();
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
  handoffFallbackBtn?.addEventListener("click", resumeInSnapPlayer);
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
