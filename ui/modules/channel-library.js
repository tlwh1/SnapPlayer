(() => {
  const youtubeHomeView = document.getElementById("youtubeHomeView");
  const playerGrid = document.getElementById("playerGrid");
  const profile = document.getElementById("liveMediaMetaAvatar");
  const openExploreBtn = document.getElementById("openYoutubeExplore");
  const emptyYoutubeBtn = document.getElementById("emptyYoutubeBtn");
  if (!youtubeHomeView && !profile) return;

  const homeUrlEl = youtubeHomeView?.querySelector("[data-home-url]") || null;
  const homeTipEl = youtubeHomeView?.querySelector(".youtube-home-tip") || null;
  const homeStage = youtubeHomeView?.querySelector(".youtube-home-stage") || null;
  const homeSnapshotEl = homeStage?.querySelector(".youtube-home-snapshot") || null;
  const homeFallback = homeStage?.querySelector(".youtube-home-fallback") || null;
  const homeFallbackMsg = homeStage?.querySelector("[data-home-fallback-msg]") || null;

  const tr = (key, fallback, vars = null) => {
    if (window.SnapI18n?.tr) return window.SnapI18n.tr(key, fallback, vars);
    if (!vars) return fallback;
    let out = fallback;
    for (const [k, v] of Object.entries(vars)) out = out.replaceAll(`{${k}}`, String(v ?? ""));
    return out;
  };

  let active = false;
  let pausedForBrowse = false;
  let syncReqSeq = 0;
  let browserSessionGen = 0;
  const homeBrowser = {
    ready: false,
    url: "https://www.youtube.com/",
    title: "YouTube",
    canGoBack: false,
    canGoForward: false,
    loggedIn: false,
    error: "",
    errorCode: "",
  };

  function isDesktopHomeSupported() {
    return Boolean(
      typeof window !== "undefined" && typeof window.pywebview?.api?.sync_youtube_home_browser === "function"
    );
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
      "lexiconModal",
      "appDialogModal",
      "appShutdownOverlay",
      "playerOpenMenu",
      "playerMoreMenu",
      "playerExportMenu",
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
    if ("ready" in nextState) homeBrowser.ready = Boolean(nextState.ready);
    if (nextState.url) homeBrowser.url = String(nextState.url);
    if (nextState.title) homeBrowser.title = String(nextState.title);
    if ("canGoBack" in nextState) homeBrowser.canGoBack = Boolean(nextState.canGoBack);
    if ("canGoForward" in nextState) homeBrowser.canGoForward = Boolean(nextState.canGoForward);
    if ("loggedIn" in nextState) homeBrowser.loggedIn = Boolean(nextState.loggedIn);
    if ("errorCode" in nextState) homeBrowser.errorCode = String(nextState.errorCode || "");
    if ("error" in nextState) homeBrowser.error = String(nextState.error || "");
  }

  function updateToolbarToggleButton() {
    if (!openExploreBtn) return;
    openExploreBtn.setAttribute("aria-pressed", active ? "true" : "false");
    const labelSpan = openExploreBtn.querySelector("span");
    const hasLoadedVideo = Boolean(typeof state !== "undefined" && state?.liveVideoPath);
    if (active) {
      const nextText = hasLoadedVideo
        ? tr("yt.explore.videoLabel", "영상으로")
        : tr("yt.explore.playerLabel", "플레이어");
      if (labelSpan) labelSpan.textContent = nextText;
      openExploreBtn.setAttribute("aria-label", nextText);
      openExploreBtn.title = tr("yt.explore.backToPlayerTitle", "플레이어 화면으로 돌아가기");
    } else {
      const nextText = tr("topbar.ytExplore", "YouTube 홈");
      if (labelSpan) labelSpan.textContent = nextText;
      openExploreBtn.setAttribute("aria-label", nextText);
      openExploreBtn.title = tr("topbar.ytExploreTitle", "YouTube 홈 열기 / 플레이어 전환");
    }
    const backPlayerBtn = youtubeHomeView?.querySelector('[data-home-action="player"]');
    if (backPlayerBtn) {
      backPlayerBtn.textContent = hasLoadedVideo
        ? tr("yt.explore.backToVideo", "← 영상으로")
        : tr("yt.explore.backToPlayer", "← 플레이어");
    }
  }

  function renderHomeBrowser() {
    updateToolbarToggleButton();
    if (homeUrlEl) {
      homeUrlEl.textContent = homeBrowser.url || "https://www.youtube.com/";
      homeUrlEl.title = homeBrowser.title ? `${homeBrowser.title}\n${homeBrowser.url}` : homeBrowser.url;
    }
    if (homeTipEl) {
      const curUrl = String(homeBrowser.url || "");
      const isAuthFlow = /accounts\.(google|youtube)\./i.test(curUrl);
      homeTipEl.textContent = isAuthFlow
        ? tr("yt.explore.homeAuthTip", "비밀번호·2단계 인증으로 로그인하세요")
        : !homeBrowser.loggedIn
        ? tr("yt.explore.homeLoginHint", "YouTube 한 번 로그인 시 이 창에 유지됩니다")
        : tr("yt.explore.homeClickPlayTip", "영상 클릭 시 SnapPlayer로 바로 재생");
    }
    if (youtubeHomeView) {
      const backBtn = youtubeHomeView.querySelector('[data-home-action="back"]');
      const fwdBtn = youtubeHomeView.querySelector('[data-home-action="forward"]');
      if (backBtn) backBtn.disabled = !isDesktopHomeSupported() || !homeBrowser.canGoBack;
      if (fwdBtn) fwdBtn.disabled = !isDesktopHomeSupported() || !homeBrowser.canGoForward;
    }
    if (homeFallback) {
      const hideFallback = isDesktopHomeSupported() && homeBrowser.ready && !homeBrowser.error;
      homeFallback.hidden = hideFallback;
    }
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
    const reqSeq = ++syncReqSeq;
    const reqGen = browserSessionGen;
    try {
      const ret = window.pywebview.api.sync_youtube_home_browser(payload);
      if (ret && typeof ret.then === "function") {
        void ret
          .then((st) => {
            if (reqSeq !== syncReqSeq || reqGen !== browserSessionGen) return;
            applyHomeStatePayload(st);
            if (wantVisible && active && !hasOverlappingOverlay()) {
              clearYoutubeHomeSnapshot();
            }
            if (active) renderHomeBrowser();
          })
          .catch(() => {});
      } else if (wantVisible && !hasOverlappingOverlay()) {
        clearYoutubeHomeSnapshot();
      }
    } catch {}
  }

  function runYoutubeHomeCommand(action, url = "") {
    if (action === "player") {
      leave({ resumePlayback: true });
      return;
    }
    if (action === "open_external" && !isDesktopHomeSupported()) {
      window.open(url || homeBrowser.url || "https://www.youtube.com/", "_blank", "noopener,noreferrer");
      return;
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
      const video = document.getElementById("liveVideo");
      const paired = document.getElementById("livePairedAudio");
      const wasPlaying = Boolean(video && !video.paused && !video.ended);
      if (wasPlaying) pausedForBrowse = true;
      try { video?.pause?.(); } catch {}
      try { paired?.pause?.(); } catch {}
    }
    browserSessionGen += 1;
    const entrySeq = ++syncReqSeq;
    const entryGen = browserSessionGen;
    active = true;
    youtubeHomeView.classList.remove("hidden");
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
    requestAnimationFrame(() => syncYoutubeHomeBrowser());
    return true;
  }

  function leave({ resumePlayback = false } = {}) {
    const resume = Boolean(resumePlayback && pausedForBrowse);
    pausedForBrowse = false;
    active = false;
    browserSessionGen += 1;
    syncReqSeq += 1;
    syncYoutubeHomeBrowser(false);
    youtubeHomeView?.classList.add("hidden");
    playerGrid?.classList.remove("is-youtube-home");
    updateToolbarToggleButton();
    if (resume) {
      const video = document.getElementById("liveVideo");
      try {
        video?.play?.().catch?.(() => {});
      } catch {}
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

  window.__snapHandleEmbeddedYoutubeVideo = (videoUrl) => {
    const clean = String(videoUrl || "").trim();
    if (!clean || !active) return;
    if (typeof state !== "undefined" && state) {
      state._openedFromYoutubeHome = true;
    }
    pausedForBrowse = false;
    leave({ resumePlayback: false });
    void loadAndStartLiveVideo(clean, { forceReplace: true, fromYoutubeHome: true });
  };

  window.__snapYoutubeHome = {
    isActive: () => active,
    enter,
    leave,
    toggle,
    openChannel,
    sync: () => syncYoutubeHomeBrowser(),
    runCommand: runYoutubeHomeCommand,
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
      "lexiconModal",
      "appDialogModal",
      "appShutdownOverlay",
      "playerOpenMenu",
      "playerMoreMenu",
      "playerExportMenu",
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
  if (youtubeHomeView) {
    for (const actionBtn of youtubeHomeView.querySelectorAll("[data-home-action]")) {
      actionBtn.onclick = () => runYoutubeHomeCommand(actionBtn.dataset.homeAction);
    }
  }
  if (openExploreBtn) {
    openExploreBtn.onclick = () => toggle();
  }
  if (emptyYoutubeBtn) {
    emptyYoutubeBtn.onclick = (e) => {
      e?.stopPropagation?.();
      enter({ pausePlayback: false });
    };
  }

  window.SnapI18n?.apply?.(youtubeHomeView);
  updateToolbarToggleButton();
  window.addEventListener("snapplayer:langchange", () => {
    menu.setAttribute("aria-label", tr("channel.menuAria", "채널 메뉴"));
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
    if (active) syncYoutubeHomeBrowser();
    else applyStartupViewPreference();
  });
  setTimeout(applyStartupViewPreference, 0);
})();
