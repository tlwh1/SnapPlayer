const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function makeNode(tagName, id = "") {
  const attrs = new Map();
  const classes = new Set();
  const listeners = new Map();
  const children = [];
  const node = {
    tagName: String(tagName || "DIV").toUpperCase(),
    id,
    hidden: false,
    disabled: false,
    paused: false,
    ended: false,
    value: "",
    textContent: "",
    title: "",
    listeners,
    children,
    style: {},
    dataset: {},
    classList: {
      add(...xs) { xs.forEach((x) => classes.add(x)); },
      remove(...xs) { xs.forEach((x) => classes.delete(x)); },
      toggle(x, f) { f ? classes.add(x) : classes.delete(x); return classes.has(x); },
      contains(x) { return classes.has(x); },
    },
    set className(v) {
      classes.clear();
      String(v || "").split(/\s+/).filter(Boolean).forEach((x) => classes.add(x));
    },
    get className() {
      return [...classes].join(" ");
    },
    setAttribute(k, v) {
      const sv = String(v);
      attrs.set(k, sv);
      if (k === "id") node.id = sv;
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        node.dataset[camel] = sv;
      }
    },
    getAttribute(k) {
      return attrs.has(k) ? attrs.get(k) : null;
    },
    append(...xs) {
      xs.forEach((x) => { if (x && typeof x === "object") children.push(x); });
    },
    replaceChildren(...xs) {
      children.length = 0;
      node.append(...xs);
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const arr = listeners.get(type) || [];
      listeners.set(type, arr.filter((item) => item !== fn));
    },
    dispatchEvent(evt) {
      (listeners.get(evt.type) || []).forEach((fn) => fn(evt));
    },
    showPopover() { classes.add(":popover-open"); },
    hidePopover() { classes.delete(":popover-open"); },
    matches(sel) { return sel === ":popover-open" && classes.has(":popover-open"); },
    focus() {},
    remove() {},
    play() { node.paused = false; return Promise.resolve(); },
    pause() { node.paused = true; },
    click() { node.onclick?.(); },
    getBoundingClientRect() { return { left: 20, top: 600 }; },
    closest() { return null; },
    querySelector(sel) { return node.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      if (node._registry && node._registry[sel]) return node._registry[sel];
      return [];
    },
  };
  return node;
}

function loadInlineYoutubeHarness({ pywebviewApi = null, initialStorage = null, stateOverride = null, resolveMetadata, targetBuffer = () => 5, extraSandbox = null } = {}) {
  const storeMap = new Map(Object.entries(initialStorage || {}));
  const elementsById = new Map();
  const playedPaths = [];
  const toasts = [];

  for (const id of [
    "youtubeHomeView",
    "playerWorkspace",
    "youtubeHomeBar",
    "playerGrid",
    "liveMediaMetaAvatar",
    "liveMediaMetaText",
    "openYoutubeExplore",
    "showPlayerModeBtn",
    "resumeInYoutubeBtn",
    "youtubeReturnStatus",
    "youtubeHandoffFallbackBtn",
    "emptyYoutubeBtn",
    "liveVideo",
    "livePairedAudio",
    "liveTtsEnabled",
    "liveVideoStage",
    "settingsModal",
    "playerDownloadsModal",
    "playerOpenMenu",
    "tabPlayerBtn",
  ]) {
    const tag = id.endsWith("Btn") || id === "liveMediaMetaAvatar" || id === "openYoutubeExplore" ? "button" : "div";
    const n = makeNode(tag, id);
    if (["settingsModal", "playerDownloadsModal", "playerOpenMenu", "youtubeHomeView", "youtubeHandoffFallbackBtn"].includes(id)) {
      n.classList.add("hidden");
    }
    elementsById.set(id, n);
  }

  const openExploreBtn = elementsById.get("openYoutubeExplore");
  const playerModeBtn = elementsById.get("showPlayerModeBtn");

  const youtubeHomeView = elementsById.get("youtubeHomeView");
  const playerWorkspace = elementsById.get("playerWorkspace");
  const youtubeHomeBar = elementsById.get("youtubeHomeBar");
  const homeStage = makeNode("div");
  homeStage.getBoundingClientRect = () => ({ left: 40, top: 96, width: 922, height: 612 });
  homeStage.clientLeft = 1;
  homeStage.clientTop = 1;
  homeStage.clientWidth = 920;
  homeStage.clientHeight = 610;
  const homeSnapshotEl = makeNode("img");
  homeSnapshotEl.classList.add("hidden");
  const homeUrlEl = makeNode("span");
  const homeTipEl = makeNode("span");
  const homeFallback = makeNode("div");
  const homeFallbackMsg = makeNode("p");
  const homeActionButtons = ["player", "back", "forward", "reload", "home", "open_external", "toggle_ad_filter"].map((act) => {
    const b = makeNode("button");
    b.setAttribute("data-home-action", act);
    return b;
  });
  homeStage._registry = {
    ".youtube-home-snapshot": [homeSnapshotEl],
    ".youtube-home-fallback": [homeFallback],
    "[data-home-fallback-msg]": [homeFallbackMsg],
  };
  youtubeHomeBar._registry = {
    ".youtube-home-tip": [homeTipEl],
    "[data-home-action]": homeActionButtons.slice(1),
    '[data-home-action="back"]': [homeActionButtons[1]],
    '[data-home-action="forward"]': [homeActionButtons[2]],
    '[data-home-action="open_external"]': [homeActionButtons[5]],
    '[data-home-action="toggle_ad_filter"]': [homeActionButtons[6]],
  };
  youtubeHomeView._registry = {
    ".youtube-home-stage": [homeStage],
    "[data-home-action]": [homeActionButtons[0]],
    '[data-home-action="player"]': [homeActionButtons[0]],
  };

  let profileMenu = null;
  const externalOpened = [];
  const docListeners = new Map();
  const winListeners = new Map();

  const bodyNode = makeNode("body", "documentBody");
  const document = {
    hidden: false,
    fullscreenElement: null,
    body: {
      classList: bodyNode.classList,
      append(node) {
        if (node.id === "channelProfileMenu") profileMenu = node;
      },
    },
    getElementById(id) { return elementsById.get(id) || null; },
    querySelectorAll() { return []; },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    createElement(tag) { return makeNode(tag); },
    exitFullscreen: () => Promise.resolve(),
  };

  const sandbox = {
    document,
    window: {
      innerWidth: 1280,
      innerHeight: 800,
      location: { search: "" },
      addEventListener(type, fn) {
        if (!winListeners.has(type)) winListeners.set(type, []);
        winListeners.get(type).push(fn);
      },
      open(u) { externalOpened.push(u); },
      ...(pywebviewApi ? { pywebview: { api: pywebviewApi } } : {}),
    },
    localStorage: {
      getItem: (k) => (storeMap.has(k) ? storeMap.get(k) : null),
      setItem: (k, v) => storeMap.set(k, String(v)),
    },
    Image: function Image() { return { addEventListener() {} }; },
    MutationObserver: function MutationObserver() { return { observe() {}, disconnect() {} }; },
    ResizeObserver: function ResizeObserver() { return { observe() {}, disconnect() {} }; },
    requestAnimationFrame: (fn) => { fn(); return 1; },
    setTimeout,
    clearTimeout,
    URL,
    URLSearchParams,
    AbortController,
    performance,
    formatClock: (seconds) => String(seconds),
    getVideoForwardBufferSec: targetBuffer,
    state: {
      mode: "player",
      liveVideoPath: "",
      liveStarting: false,
      liveResolving: false,
      liveMediaMeta: null,
      _openedFromYoutubeHome: false,
      ...(stateOverride || {}),
    },
    closeAllToolbarDropdowns() {},
    isYouTubeUrl: (u) => String(u || "").includes("youtube.com"),
    resolveYouTubeMetadata: resolveMetadata || (async () => ({ title: "Video" })),
    cancelFirstDubPlaybackGate() {},
    showToast(message) { toasts.push(message); },
    loadAndStartLiveVideo: async (url, opts) => {
      const video = elementsById.get("liveVideo");
      video.readyState = 4;
      video.currentTime = 0;
      video.playbackRate = 1;
      video.play = async () => { video.paused = false; video.currentTime += 0.04; };
      const cut = await opts.prepareYoutubeHandoff({ video, audio: null, loadToken: sandbox.state.liveLoadToken });
      if (!cut) return false;
      sandbox.state.liveVideoPath = url;
      playedPaths.push({ url, snapshot: { ...cut } });
      return true;
    },
    ...(extraSandbox || {}),
  };

  const code = fs.readFileSync(path.join(__dirname, "..", "ui", "modules", "channel-library.js"), "utf8");
  vm.runInNewContext(code, sandbox, { filename: "channel-library.js" });

  return {
    elementsById,
    youtubeHomeView,
    playerWorkspace,
    youtubeHomeBar,
    playerGrid: elementsById.get("playerGrid"),
    openExploreBtn,
    playerModeBtn,
    emptyYoutubeBtn: elementsById.get("emptyYoutubeBtn"),
    liveVideo: elementsById.get("liveVideo"),
    homeStage,
    homeSnapshotEl,
    homeUrlEl,
    homeTipEl,
    homeFallback,
    homeFallbackMsg,
    homeActionButtons,
    profileMenu,
    externalOpened,
    playedPaths,
    toasts,
    sandboxWindow: sandbox.window,
    sandboxDocument: sandbox.document,
    state: sandbox.state,
  };
}

test("inline YouTube keeps native navigation and transfers position in both directions on request", async () => {
  const bridgeCalls = [];
  const bridgeCommands = [];
  const nativeControls = [];
  const homeState = {
    supported: true,
    ready: true,
    visible: false,
    url: "https://www.youtube.com/",
    title: "YouTube",
    canGoBack: false,
    canGoForward: false,
    loggedIn: true,
    error: "",
  };
  const pywebviewApi = {
    async get_youtube_home_state() { return { ...homeState }; },
    async sync_youtube_handoff_control(control) { nativeControls.push({ ...control }); },
    async sync_youtube_home_browser(payload) {
      bridgeCalls.push(payload);
      homeState.visible = Boolean(payload?.visible);
      return { ...homeState };
    },
    async youtube_home_command(action, url) {
      bridgeCommands.push({ action, url });
      return {
        ...homeState,
        url: action === "subscriptions" ? "https://www.youtube.com/feed/subscriptions" : (url || homeState.url),
      };
    },
  };

  const snapshot = { id: "abc12345678", seconds: 754.25, playing: false };
  const playbackCalls = [];
  pywebviewApi.youtube_home_playback = async (action, payload) => {
    playbackCalls.push([action, payload && { ...payload }]);
    return action === "inspect" || action === "capture" ? snapshot : true;
  };
  const h = loadInlineYoutubeHarness({ pywebviewApi });

  // 1) 초기 기본값(player)에서는 플레이어 대기 화면 유지
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.equal(h.playerGrid.classList.contains("is-youtube-home"), false);
  assert.equal(h.youtubeHomeView.classList.contains("hidden"), true);

  // 2) 빈 화면 'YouTube 홈' 버튼 클릭 시 모달 없이 단일 스테이지로 YouTube 홈 진입 및 WebView2 도킹
  h.emptyYoutubeBtn.onclick({ stopPropagation() {} });
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), true);
  assert.equal(h.playerGrid.classList.contains("is-youtube-home"), true);
  assert.equal(h.youtubeHomeView.classList.contains("hidden"), false);
  assert.equal(h.openExploreBtn.getAttribute("aria-pressed"), "true");
  assert.ok(bridgeCalls.some((p) => p.visible === true && p.x === 41 && p.y === 97 && p.width === 920 && p.height === 610));

  // 3) 드롭다운/모달 열림 시 preserveSnapshot=true 와 함께 WebView2 숨김 + 스냅샷 배경 유지 후 닫히면 복귀(비동기 완료 뒤 스냅샷 제거)
  h.elementsById.get("playerDownloadsModal").classList.remove("hidden");
  h.sandboxWindow.__snapYoutubeHome.sync();
  assert.deepEqual({ ...bridgeCalls[bridgeCalls.length - 1] }, { visible: false, preserveSnapshot: true });
  assert.equal(h.sandboxWindow.__snapSetYoutubeHomeSnapshot("data:image/png;base64,ZmFrZQ=="), true);
  assert.equal(h.homeSnapshotEl.classList.contains("hidden"), false);
  h.elementsById.get("playerDownloadsModal").classList.add("hidden");
  h.sandboxWindow.__snapYoutubeHome.sync();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(bridgeCalls[bridgeCalls.length - 1].visible, true);
  assert.equal(h.homeSnapshotEl.classList.contains("hidden"), true);

  const url = "https://www.youtube.com/watch?v=abc12345678";
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, title: "Video" });
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), true);
  assert.deepEqual(h.playedPaths, []);
  assert.equal(nativeControls.at(-1).id, snapshot.id);
  const revision = nativeControls.at(-1).revision;
  h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "ready" });
  assert.ok(nativeControls.at(-1).revision > revision);
  assert.equal(h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id: "wrong123456" }), undefined);
  await h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id: snapshot.id });
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.equal(h.playerGrid.classList.contains("is-youtube-home"), false);
  assert.deepEqual(h.playedPaths, [{ url, snapshot }]);
  assert.equal(bridgeCalls[bridgeCalls.length - 1].visible, false);

  const youtubeBtn = h.elementsById.get("resumeInYoutubeBtn");
  h.sandboxWindow.__snapYoutubeHome.syncPlaybackControls();
  assert.equal(youtubeBtn.classList.contains("hidden"), false);
  h.liveVideo.currentTime = 848.5;
  h.liveVideo.paused = false;
  const returning = youtubeBtn.listeners.get("click")[0]();
  assert.equal(h.liveVideo.paused, true);
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.equal(youtubeBtn.getAttribute("aria-label"), "취소");
  const [action, { requestId, ...target }] = playbackCalls.at(-1);
  assert.equal(action, "restore");
  assert.deepEqual(target, { id: snapshot.id, seconds: 848.5, playing: true });
  await Promise.resolve();
  h.sandboxWindow.__snapYoutubeRestoreResult({ requestId: "stale", result: "unavailable" });
  assert.match(h.elementsById.get("youtubeReturnStatus").textContent, /재생 위치 맞추는 중/);
  assert.equal(bridgeCalls.at(-1).visible, false);
  h.sandboxWindow.__snapYoutubeRestoreResult({ requestId, result: "restored" });
  await returning;
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), true);
  assert.equal(h.elementsById.get("youtubeReturnStatus").hidden, true);
  h.sandboxWindow.__snapYoutubeHome.leave();

  // 5) 시청 중 상단 'YouTube 홈' 버튼 클릭 시 영상 일시정지 후 이전 탐색 화면 복귀, '영상으로' 복귀 시 이어재생
  h.liveVideo.paused = false;
  h.openExploreBtn.onclick();
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), true);
  assert.equal(h.liveVideo.paused, true);
  assert.equal(h.playerModeBtn.getAttribute("aria-pressed"), "false");
  assert.equal(h.openExploreBtn.getAttribute("aria-pressed"), "true");

  h.playerModeBtn.onclick();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.equal(bridgeCalls.at(-1).exitFullscreen, true);
  assert.equal(h.liveVideo.paused, false);

  // 6) 채널 아바타 메뉴에서 'SnapPlayer에서 채널 열기' 선택 시 인앱 YouTube 홈으로 채널 URL 이동
  h.state.liveMediaMeta = {
    uploader: "Fireship",
    channel_url: "https://www.youtube.com/@Fireship",
  };
  h.elementsById.get("liveMediaMetaAvatar").onclick();
  const inAppBtn = h.profileMenu.children.find((node) => node.tagName === "BUTTON");
  assert.ok(inAppBtn);
  inAppBtn.onclick();
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), true);
  assert.deepEqual(bridgeCommands[bridgeCommands.length - 1], {
    action: "navigate",
    url: "https://www.youtube.com/@Fireship",
  });
});

test("a watch page offers a toolbar handoff when the old launcher cannot mount the in-video button", () => {
  const id = "abc12345678";
  const h = loadInlineYoutubeHarness({
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true }; },
      async youtube_home_playback() { return null; },
    },
  });
  const button = h.elementsById.get("youtubeHandoffFallbackBtn");
  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url: `https://www.youtube.com/watch?v=${id}`, ready: true });
  assert.equal(button.classList.contains("hidden"), false);
  h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "mounted", id });
  assert.equal(button.classList.contains("hidden"), true);
  h.sandboxWindow.__snapYoutubeHome.leave();
  assert.equal(button.classList.contains("hidden"), true);
});

test("Shorts handoff preserves the route and resumes the same video in both directions", async () => {
  const id = "abc12345678";
  const url = `https://www.youtube.com/shorts/${id}`;
  const snapshot = { id, seconds: 5.5, playing: false };
  let reverseTarget;
  const h = loadInlineYoutubeHarness({
    pywebviewApi: {
      async sync_youtube_home_browser() { return { url, ready: true }; },
      async youtube_home_playback(action, target) {
        if (action === "inspect" || action === "capture") return { ...snapshot };
        if (action === "restore") reverseTarget = { ...target };
        return true;
      },
    },
  });
  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  await h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });
  assert.deepEqual(h.playedPaths, [{ url, snapshot: { ...snapshot, shorts: true } }]);

  h.liveVideo.currentTime = 7.25;
  h.liveVideo.paused = false;
  const returning = h.elementsById.get("resumeInYoutubeBtn").listeners.get("click")[0]();
  const { requestId, ...playback } = reverseTarget;
  assert.deepEqual(playback, { id, seconds: 7.25, playing: true, shorts: true });
  h.sandboxWindow.__snapYoutubeRestoreResult({ requestId, result: "restored" });
  await returning;
});

test("cold handoff describes the dubbing setting and can be canceled without interrupting YouTube", async () => {
  const id = "abc12345678";
  const url = `https://www.youtube.com/watch?v=${id}`;
  const snapshot = { id, seconds: 42.75, playing: true };
  const calls = [];
  const notices = [];
  let requestSignal;
  const h = loadInlineYoutubeHarness({
    pywebviewApi: {
      async sync_youtube_home_browser() { return { url, ready: true }; },
      async sync_youtube_handoff_control(payload) { notices.push({ ...payload }); return true; },
      async youtube_home_playback(action, payload) {
        calls.push([action, payload && { ...payload }]);
        return action === "inspect" || action === "capture" ? snapshot : true;
      },
    },
    resolveMetadata(_url, _quality, { signal }) {
      requestSignal = signal;
      return new Promise((resolve, reject) => signal.addEventListener("abort", () => reject(signal.reason), { once: true }));
    },
  });
  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  const action = () => h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });
  for (const [enabled, detail] of [
    [true, "AI 더빙 켜짐"],
    [false, "AI 더빙 꺼짐"],
  ]) {
    h.elementsById.get("liveTtsEnabled").checked = enabled;
    const preparing = action();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(notices.at(-1)?.detail, detail);
    h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "cancel", id });
    await preparing;
    assert.equal(requestSignal.aborted, true);
  }
  assert.deepEqual(calls, [["inspect", { id }], ["inspect", { id }]]);
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), true);
  assert.deepEqual(h.playedPaths, []);
});

test("a delayed native navigation update leaves the active video handoff intact", async () => {
  const id = "abc12345678";
  const url = `https://www.youtube.com/watch?v=${id}`;
  let finishMetadata;
  const h = loadInlineYoutubeHarness({
    pywebviewApi: {
      async sync_youtube_home_browser() { return { revision: 1, ready: true }; },
      async youtube_home_playback(action) {
        return action === "inspect" || action === "capture" ? { id, seconds: 11, playing: true } : true;
      },
    },
    resolveMetadata: () => new Promise((resolve) => { finishMetadata = resolve; }),
  });
  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ revision: 3, url, ready: true });
  const opening = h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });
  await new Promise((resolve) => setImmediate(resolve));
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ revision: 2, url: "https://www.youtube.com/watch?v=older123456" });
  const extBtn = h.homeActionButtons.find((b) => b.dataset.homeAction === "open_external");
  assert.ok(extBtn.title.includes(url));
  assert.ok(!extBtn.title.includes("older123456"));
  assert.match(h.homeTipEl.textContent, /이어보기 준비 중/);
  finishMetadata({ title: "Current" });
  await opening;
  assert.equal(h.playedPaths[0].url, url);
});

test("a moving standby keeps YouTube visible until there is playback buffer beyond the cut", async () => {
  const id = "abc12345678";
  const url = `https://www.youtube.com/watch?v=${id}`;
  const commands = [];
  let buffer = 0.1;
  const h = loadInlineYoutubeHarness({
    targetBuffer: () => buffer,
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action) {
        commands.push(action);
        return { id, seconds: 11, playing: true };
      },
    },
  });
  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  const opening = h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });
  await new Promise((resolve) => setTimeout(resolve, 55));
  assert.equal(h.liveVideo.paused, false);
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), true);
  assert.ok(!commands.includes("capture"));
  buffer = 1.2;
  await opening;
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.equal(commands.at(-1), "capture");
});

test("returning to a prepared player triggers seek subtitles and cuts over without blocking on subtitle coverage", async () => {
  const id = "abc12345678";
  const url = `https://www.youtube.com/watch?v=${id}`;
  const commands = [];
  const seekedPositions = [];
  const h = loadInlineYoutubeHarness({
    stateOverride: {
      liveVideoPath: url, liveSessionId: "existing", liveLoadToken: 1,
      liveSegments: [{ start_sec: 1, end_sec: 3, translated_text: "이전 구간 자막" }],
      liveIntervals: [{ start_sec: 0, end_sec: 5 }],
    },
    extraSandbox: {
      notifyLiveSeekImmediate: (sec) => { seekedPositions.push(sec); },
    },
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action) {
        commands.push(action);
        return { id, seconds: 11, playing: false };
      },
    },
  });
  h.liveVideo.readyState = 4;
  h.liveVideo.duration = 60;
  h.liveVideo.currentTime = 1;
  h.liveVideo.playbackRate = 1;
  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  await h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });

  // 자막 커버리지(11초)가 아직 없더라도 영상 위치 동기화 후 즉시 전환하고 백그라운드 시크 우선 요청을 보냄
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.equal(commands.at(-1), "capture");
  assert.equal(h.liveVideo.currentTime, 11);
  assert.equal(h.liveVideo.paused, true);
  assert.ok(seekedPositions.some((p) => Math.abs(p - 11) < 0.05));
});

test("an unsuccessful YouTube restore returns to the previously playing SnapPlayer video", async () => {
  let requestId;
  const url = "https://www.youtube.com/watch?v=abc12345678";
  const h = loadInlineYoutubeHarness({
    pywebviewApi: {
      async sync_youtube_home_browser() { return { revision: 1, ready: true, url }; },
      async youtube_home_playback(action, target) {
        if (action === "restore") requestId = target.requestId;
        return true;
      },
    },
    stateOverride: { liveVideoPath: url },
  });
  h.liveVideo.paused = false;
  h.liveVideo.currentTime = 42;
  const returning = h.elementsById.get("resumeInYoutubeBtn").listeners.get("click")[0]();
  h.sandboxWindow.__snapYoutubeRestoreResult({ requestId, result: "autoplayBlocked" });
  await returning;
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.equal(h.liveVideo.paused, false);
  assert.equal(h.liveVideo.currentTime, 42);
  assert.match(h.toasts[0], /자동 재생이 차단/);
});

test("injected YouTube playback reads only the active content video and confirms actual restoration", async () => {
  const desktopPy = fs.readFileSync(path.join(__dirname, "..", "desktop_app.py"), "utf8");
  const inject = desktopPy.match(/_YT_HOME_INJECT_JS\s*=\s*r"""([\s\S]*?)"""/)[1];
  const id = "abc12345678";
  const source = new URL(`https://www.youtube.com/watch?v=${id}`);
  const history = { pushState() {} };
  const originalPushState = history.pushState;
  let isLive = false;
  let isAd = false;
  let keydown;
  let exits = 0;
  let autoplayBlocked = false;
  const messages = [];
  const video = {
    paused: false, ended: false, currentTime: 123.45, duration: 150, readyState: 2,
    pause() { this.paused = true; },
    play() {
      if (autoplayBlocked) return Promise.reject(new Error("autoplay blocked"));
      this.paused = false;
      return Promise.resolve();
    },
  };
  const sandbox = {
    window: { addEventListener() {}, chrome: { webview: { postMessage(message) { messages.push({ ...message }); } } } },
    location: source,
    history,
    document: {
      addEventListener(name, listener) { if (name === "keydown") keydown = listener; },
      fullscreenElement: null,
      exitFullscreen() { exits += 1; return Promise.resolve(); },
      getElementById: () => ({
        classList: { contains: (name) => name === "ad-showing" && isAd },
        querySelector: () => video,
        getVideoData: () => ({ video_id: id, isLive }),
      }),
    },
    sessionStorage: { getItem: () => null, removeItem() {} },
    setTimeout,
    clearTimeout,
    URLSearchParams,
  };
  vm.runInNewContext(inject, sandbox);
  const playback = sandbox.window.__snapYoutubePlayback;
  keydown({ key: "Escape" });
  assert.equal(exits, 0);
  sandbox.document.fullscreenElement = video;
  keydown({ key: "Escape" });
  assert.equal(exits, 1);
  assert.equal(history.pushState, originalPushState);
  assert.equal(playback("capture", { id: "other123456" }), null);
  assert.equal(video.paused, false);
  assert.equal(playback("inspect", { id }).seconds, 123.45);
  assert.equal(video.paused, false);
  assert.equal(playback("capture", { id, expectedSeconds: 122, playing: true }), null);
  assert.equal(video.paused, false);
  assert.deepEqual(
    { ...playback("capture", { id }) },
    { id, seconds: 123.45, playing: true, captionsOn: false, captionTrack: null, audioTrack: null }
  );
  assert.equal(video.paused, true);
  assert.equal(playback("restore", { id, seconds: 95.25, playing: false, requestId: "paused" }), true);
  assert.equal(video.currentTime, 95.25);
  assert.equal(video.paused, true);
  assert.deepEqual(messages.at(-1), { type: "playback_restore", requestId: "paused", result: "restored" });
  autoplayBlocked = true;
  playback("restore", { id, seconds: 101, playing: true, requestId: "blocked" });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(messages.at(-1), { type: "playback_restore", requestId: "blocked", result: "autoplayBlocked" });
  autoplayBlocked = false;
  playback("restore", { id, seconds: 102, playing: true, requestId: "playing" });
  assert.equal(video.paused, false);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(messages.at(-1), { type: "playback_restore", requestId: "playing", result: "restored" });
  isAd = true;
  assert.equal(playback("capture", { id }), null);
  isAd = false;
  isLive = true;
  assert.equal(playback("capture", { id }), null);

  source.pathname = `/shorts/${id}`;
  isLive = false;
  video.paused = false;
  video.currentTime = 3.25;
  const adjacent = { ...video, currentTime: 9 };
  sandbox.document.querySelectorAll = () => [["other123456", adjacent], [id, video]].map(([videoId, item]) => ({
    getVideoData: () => ({ video_id: videoId }),
    getClientRects: () => [1],
    classList: { contains: () => false },
    querySelector: () => item,
  }));
  assert.equal(playback("capture", { id: "other123456" }), null);
  assert.deepEqual(
    { ...playback("capture", { id }) },
    { id, seconds: 3.25, playing: true, captionsOn: false, captionTrack: null, audioTrack: null }
  );
  assert.equal(adjacent.paused, false);
});

test("YouTube removes ad slots from known player inputs and leaves unrelated JSON intact", async () => {
  const desktopPy = fs.readFileSync(path.join(__dirname, "..", "desktop_app.py"), "utf8");
  const script = desktopPy.match(/_YT_HOME_INJECT_JS\s*=\s*r"""([\s\S]*?)"""/)[1];
  const media = {
    streamingData: { formats: [{ url: "https://media.example.org/videoplayback" }] },
    videoDetails: { videoId: "abc12345678" },
    captions: { tracks: [] },
    playabilityStatus: { status: "OK" },
  };
  const adPlayerData = { ...media, adPlacements: [1], playerAds: [2], adSlots: [3] };
  const body = JSON.stringify(adPlayerData);
  let responseBody = body;
  class TestXHR {
    open() { this.readyState = 1; }
    get response() { return this.responseType === "json" ? JSON.parse(responseBody) : responseBody; }
    get responseText() { return responseBody; }
  }
  class FixtureResponse extends Response {}
  const window = {
    fetch: async () => Object.defineProperties(new Response(responseBody, {
      status: 201,
      statusText: "Created",
      headers: {
        "content-type": "application/json",
        "content-length": String(responseBody.length),
        "content-encoding": "gzip",
        "x-player-data": "preserved",
      },
    }), {
      url: { value: "https://www.youtube.com/youtubei/v1/player" },
      type: { value: "basic" },
      redirected: { value: true },
    }),
    Request,
    Response: FixtureResponse,
    XMLHttpRequest: TestXHR,
    addEventListener() {},
  };
  const sandbox = {
    window,
    location: new URL("https://www.youtube.com/watch?v=abc12345678"),
    document: { addEventListener() {} },
    sessionStorage: { getItem: () => null },
    setTimeout,
    clearTimeout,
    URLSearchParams,
    URL,
    Headers,
    Response,
    ReadableStream,
    TextDecoder,
    TextEncoder,
  };
  const context = vm.createContext(sandbox);
  vm.runInContext(script, context);

  sandbox.inlineText = JSON.stringify({
    adPlacements: ["unrelated wrapper field"],
    playerResponse: adPlayerData,
  });
  assert.deepEqual(structuredClone(vm.runInContext("JSON.parse(inlineText)", context)), JSON.parse(sandbox.inlineText));
  assert.deepEqual(structuredClone(vm.runInContext("JSON.parse(inlineText, (key, value) => value)", context)), JSON.parse(sandbox.inlineText));
  assert.deepEqual(await new FixtureResponse(body).json(), adPlayerData);
  const cachedResponse = Object.defineProperty(new FixtureResponse(body), "url", { value: "https://www.youtube.com/youtubei/v1/player" });
  assert.deepEqual(await cachedResponse.json(), media);

  window.ytInitialPlayerResponse = { ...adPlayerData };
  assert.deepEqual(window.ytInitialPlayerResponse, media);
  window.ytplayer = {};
  window.ytplayer.config = { args: { player_response: body, unchanged: true } };
  assert.deepEqual(JSON.parse(window.ytplayer.config.args.player_response), media);
  assert.equal(window.ytplayer.config.args.unchanged, true);
  responseBody = JSON.stringify({ playerResponse: adPlayerData, unchanged: true });
  assert.deepEqual(await (await window.fetch("/youtubei/v1/player")).json(), { playerResponse: media, unchanged: true });
  responseBody = JSON.stringify([{ playerResponse: adPlayerData }, { response: { captions: media.captions } }]);
  const watchResponse = await window.fetch("/youtubei/v1/get_watch?prettyPrint=false");
  assert.deepEqual(await new Response(watchResponse.body).json(), [{ playerResponse: media }, { response: { captions: media.captions } }]);
  const prefetch = {
    endpoint: { watchEndpoint: { unserializedPrefetchData: { playerResponse: adPlayerData } } },
  };
  responseBody = JSON.stringify(prefetch);
  const xhrPrefetch = new TestXHR();
  xhrPrefetch.open("POST", "/youtubei/v1/resolve_url");
  xhrPrefetch.readyState = 4;
  assert.deepEqual(JSON.parse(xhrPrefetch.responseText).endpoint.watchEndpoint.unserializedPrefetchData.playerResponse, media);
  assert.deepEqual(await (await window.fetch("https://example.net/youtubei/v1/resolve_url")).json(), prefetch);
  assert.deepEqual(await (await window.fetch("/youtubei/v1/browse")).json(), prefetch);
  responseBody = body;
  const unrelatedRequest = new Request("data:application/json," + encodeURIComponent(body));
  Object.defineProperty(unrelatedRequest, "url", { value: "https://www.youtube.com/youtubei/v1/player" });
  assert.deepEqual(await (await window.fetch(unrelatedRequest)).json(), adPlayerData);
  assert.deepEqual(await (await window.fetch(new URL("https://www.youtube.com/youtubei/v1/player"))).json(), media);
  const response = await window.fetch(new Request("https://www.youtube.com/youtubei/v1/player?prettyPrint=false"));
  assert.ok(response instanceof Response);
  assert.equal(response.status, 201);
  assert.equal(response.statusText, "Created");
  assert.equal(response.headers.get("x-player-data"), "preserved");
  assert.equal(response.headers.get("content-length"), null);
  assert.equal(response.headers.get("content-encoding"), null);
  const cloned = response.clone();
  assert.equal(cloned.url, "https://www.youtube.com/youtubei/v1/player");
  assert.equal(cloned.type, "basic");
  assert.equal(cloned.redirected, true);
  assert.deepEqual(await cloned.json(), media);
  assert.deepEqual(JSON.parse(await new Response(response.clone().body).text()), media);
  assert.deepEqual(JSON.parse(new TextDecoder().decode(await response.clone().arrayBuffer())), media);
  assert.deepEqual(JSON.parse(await (await response.clone().blob()).text()), media);
  assert.equal(response.bodyUsed, false);
  assert.deepEqual(JSON.parse(await response.text()), media);
  assert.equal(response.bodyUsed, true);
  assert.throws(() => response.clone(), TypeError);
  await assert.rejects(response.arrayBuffer(), TypeError);
  assert.equal(await (await window.fetch("/youtubei/v1/browse")).text(), body);

  let upstream;
  const streamWindow = {
    ...window,
    __snapYoutubeHomeHooked: false,
    fetch: async () => new Response(new ReadableStream({ start(controller) { upstream = controller; } })),
  };
  vm.runInNewContext(script, { ...sandbox, window: streamWindow });
  const early = await streamWindow.fetch("/youtubei/v1/get_watch");
  const reader = early.body.getReader();
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();
  const first = { playerResponse: { ...adPlayerData, title: '눈, " ] \\ 장면' } };
  const firstClean = { playerResponse: { ...media, title: first.playerResponse.title } };
  const firstChunk = encoder.encode(")]}'\n" + `[${JSON.stringify(first)},`);
  const split = firstChunk.indexOf(0xeb) + 1;
  upstream.enqueue(firstChunk.slice(0, split));
  upstream.enqueue(firstChunk.slice(split));
  let flushed = "";
  const expectedPrefix = ")]}'\n" + `[${JSON.stringify(firstClean)},`;
  while (flushed.length < expectedPrefix.length) flushed += decoder.decode((await reader.read()).value, { stream: true });
  assert.equal(flushed, expectedPrefix);
  upstream.enqueue(encoder.encode('{"tail":true}]'));
  upstream.close();
  assert.equal(decoder.decode((await reader.read()).value), '{"tail":true}]');
  assert.equal((await reader.read()).done, true);

  const request = new TestXHR();
  request.open("POST", "/youtubei/v1/player");
  assert.equal(request.responseText, body);
  request.readyState = 4;
  assert.deepEqual(JSON.parse(request.responseText), media);
  request.responseType = "json";
  assert.deepEqual(request.response, media);
  request.open("POST", "/youtubei/v1/browse");
  request.readyState = 4;
  assert.deepEqual(request.response, adPlayerData);

  const xssiPrefix = ")]}'\r\n";
  responseBody = xssiPrefix + body;
  const protectedResponse = await window.fetch("/youtubei/v1/player");
  const protectedText = await protectedResponse.text();
  assert.ok(protectedText.startsWith(xssiPrefix));
  assert.deepEqual(JSON.parse(protectedText.slice(xssiPrefix.length)), media);
  request.responseType = "";
  request.open("POST", "/youtubei/v1/player");
  request.readyState = 4;
  assert.equal(request.responseText, protectedText);

  responseBody = "\n" + JSON.stringify({ ...media, unrelated: { adSlots: ["keep"] } }) + "\n";
  assert.equal(await (await window.fetch("/youtubei/v1/player")).text(), responseBody);
  responseBody = '{"adSlots": [invalid}';
  assert.equal(await (await window.fetch("/youtubei/v1/player")).text(), responseBody);

  responseBody = body;
  const retryWindow = { fetch: async () => new Response(body), __snapYoutubeDisableAdFilter: true, addEventListener() {} };
  vm.runInNewContext(script, { ...sandbox, window: retryWindow });
  retryWindow.ytInitialPlayerResponse = { ...adPlayerData };
  assert.deepEqual(retryWindow.ytInitialPlayerResponse, adPlayerData);
  assert.deepEqual(await (await retryWindow.fetch("/youtubei/v1/player")).json(), adPlayerData);
  assert.equal(typeof retryWindow.__snapYoutubePlayback, "function");
});

test("YouTube watch offers an unfiltered reload and reports the active filter mode", async () => {
  const calls = [];
  const watch = "https://www.youtube.com/watch?v=abc12345678";
  const browser = { ready: true, revision: 1, url: watch, adFilterEnabled: true };
  const h = loadInlineYoutubeHarness({
    pywebviewApi: {
      async get_youtube_home_state() { return browser; },
      async sync_youtube_home_browser() { return browser; },
      async youtube_home_command(action) {
        calls.push(action);
        return { ...browser, adFilterEnabled: false, revision: 2 };
      },
    },
  });
  h.sandboxWindow.__snapYoutubeHome.enter();
  await new Promise((resolve) => setImmediate(resolve));
  const retry = h.homeActionButtons.find((button) => button.dataset.homeAction === "toggle_ad_filter");
  assert.equal(retry.hidden, false);
  assert.equal(retry.disabled, false);
  assert.equal(retry.textContent, "필터 ON");
  assert.equal(retry.classList.contains("is-filter-on"), true);
  assert.equal(retry.classList.contains("is-filter-off"), false);
  assert.equal(retry.getAttribute("aria-pressed"), "true");
  retry.onclick();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(calls, ["toggle_ad_filter"]);
  assert.equal(retry.textContent, "필터 OFF");
  assert.equal(retry.classList.contains("is-filter-off"), true);
  assert.equal(retry.classList.contains("is-filter-on"), false);
  assert.equal(retry.getAttribute("aria-pressed"), "false");
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ ...browser, revision: 3, url: "https://www.youtube.com/" });
  assert.equal(retry.hidden, true);
});

test("YouTube retries a recognized skip button while an ad is active and restores playback audio", () => {
  const desktopPy = fs.readFileSync(path.join(__dirname, "..", "desktop_app.py"), "utf8");
  const script = desktopPy.match(/_YT_HOME_INJECT_JS\s*=\s*r"""([\s\S]*?)"""/)[1];
  const video = { muted: false, currentTime: 27.5 };
  const adClasses = new Set();
  let syncAd;
  let updateNotices;
  let style;
  let skips = 0;
  let timerId = 0;
  const timers = new Map();
  const dismiss = { matches: () => true, closest: () => null, getAttribute: () => null, textContent: "사이트 방문" };
  const skip = {
    disabled: true,
    matches() { return true; },
    closest() { return null; },
    getAttribute() { return null; },
    textContent: "건너뛰기",
    getClientRects() { return [{}]; },
    click() { skips += 1; },
  };
  const player = {
    classList: { contains: (name) => adClasses.has(name) },
    querySelector: () => video,
    querySelectorAll: () => [dismiss, skip],
  };
  vm.runInNewContext(script, {
    window: { addEventListener() {} },
    location: new URL("https://www.youtube.com/watch?v=abc12345678"),
    document: {
      readyState: "complete",
      createElement: () => ({}),
      head: { appendChild(node) { style = node.textContent; } },
      addEventListener() {},
      getElementById: () => player,
      querySelectorAll: () => [],
    },
    MutationObserver: class {
      constructor(callback) { this.callback = callback; }
      observe(target) {
        if (target === player) syncAd = this.callback;
        else updateNotices = this.callback;
      }
      disconnect() {}
    },
    getComputedStyle: () => ({ visibility: "visible" }),
    sessionStorage: { getItem: () => null },
    setTimeout(fn) { const id = ++timerId; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); },
    URLSearchParams,
  });

  assert.match(style, /ytd-ad-slot-renderer/);
  assert.match(style, /:is\(\.ad-showing, \.ad-interrupting\).*video\s*\{\s*visibility: hidden/);
  assert.match(style, /\[data-snap-interruption-notice\][\s\S]*?display: none/);
  for (const text of ["동영상 끊김 현상이 발생하나요?", "Experiencing interruptions? Find out why"]) {
    const attributes = new Map();
    const notice = {
      nodeType: 1, textContent: text, matches: () => true, closest() { return this; },
      querySelectorAll: () => [], toggleAttribute: (name, enabled) => attributes.set(name, enabled),
    };
    updateNotices([{ target: { nodeType: 1, closest: () => null }, addedNodes: [notice] }]);
    assert.equal(attributes.get("data-snap-interruption-notice"), true);
    notice.textContent = "재생 중 오류가 발생했습니다";
    updateNotices([{ target: { nodeType: 3, parentElement: notice }, addedNodes: [] }]);
    assert.equal(attributes.get("data-snap-interruption-notice"), false);
  }
  assert.equal(video.muted, false);
  adClasses.add("ad-interrupting");
  syncAd();
  assert.equal(video.muted, true);
  assert.equal(skips, 0);
  skip.disabled = false;
  syncAd();
  syncAd();
  assert.equal(skips, 1);
  const [[id, retry]] = timers;
  timers.delete(id);
  retry();
  assert.equal(skips, 2);
  adClasses.clear();
  syncAd();
  assert.equal(timers.size, 0);
  assert.equal(video.muted, false);
  assert.equal(video.currentTime, 27.5);

  video.muted = true;
  adClasses.add("ad-showing");
  syncAd();
  adClasses.clear();
  syncAd();
  assert.equal(video.muted, true);
});

test("a separate non-skippable pre-roll advances without seeking the content timeline", () => {
  const desktopPy = fs.readFileSync(path.join(__dirname, "..", "desktop_app.py"), "utf8");
  const script = desktopPy.match(/_YT_HOME_INJECT_JS\s*=\s*r"""([\s\S]*?)"""/)[1];
  let adShowing = false;
  let sync;
  const video = { duration: 180, currentTime: 9, currentSrc: "blob:content", readyState: 1, playbackRate: 1.25 };
  const player = {
    classList: { contains: (name) => adShowing && name === "ad-showing" },
    querySelector: () => video,
    querySelectorAll: () => [],
  };
  const window = { addEventListener() {} };
  vm.runInNewContext(script, {
    window,
    location: new URL("https://www.youtube.com/watch?v=abc12345678"),
    document: { head: { appendChild() {} }, createElement: () => ({}), getElementById: () => player, addEventListener() {}, querySelectorAll: () => [] },
    MutationObserver: class { constructor(callback) { sync = callback; } observe() {} disconnect() {} },
    sessionStorage: { getItem: () => null },
    setTimeout, clearTimeout, URLSearchParams,
  });
  window.ytInitialPlayerResponse = { videoDetails: { videoId: "abc12345678", lengthSeconds: "180" } };
  adShowing = true;
  sync();
  assert.equal(video.currentTime, 9);
  assert.equal(video.playbackRate, 1.25);

  Object.assign(video, {
    duration: 15, currentTime: 1, currentSrc: "blob:ad",
    seekable: { length: 1, end: () => 15 },
    buffered: { length: 1, start: () => 0, end: () => 4 },
  });
  sync();
  assert.equal(video.currentTime, 1);
  video.buffered = { length: 1, start: () => 0, end: () => 15 };
  sync();
  assert.equal(video.currentTime, 14.97);
  assert.equal(video.playbackRate, 16);
  assert.equal(video.muted, true);

  adShowing = false;
  Object.assign(video, { duration: 180, currentTime: 0, currentSrc: "blob:content" });
  sync();
  assert.equal(video.currentTime, 0);
  assert.equal(video.playbackRate, 1.25);
  assert.ok(!video.muted);
});

test("startupView preference opens embedded YouTube Home automatically on boot and passkey guard holds", async () => {
  const bridgeCalls = [];
  const pywebviewApi = {
    async get_youtube_home_state() {
      return { supported: true, ready: true, visible: false, url: "https://www.youtube.com/", title: "YouTube", canGoBack: false, canGoForward: false, loggedIn: false, error: "" };
    },
    async sync_youtube_home_browser(payload) {
      bridgeCalls.push(payload);
      return { supported: true, ready: true, visible: Boolean(payload?.visible), url: "https://www.youtube.com/", title: "YouTube", canGoBack: false, canGoForward: false, loggedIn: false, error: "" };
    },
    async youtube_home_command() { return {}; },
  };

  const h = loadInlineYoutubeHarness({
    pywebviewApi,
    initialStorage: { "snapplayer.startupView.v1": "youtube" },
  });

  await new Promise((r) => setTimeout(r, 20));
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), true);
  assert.equal(h.playerGrid.classList.contains("is-youtube-home"), true);
  assert.ok(bridgeCalls.some((p) => p.visible === true));
  assert.match(h.homeTipEl.textContent, /로그인/);

  // 1) CSS 단일 스테이지 숨김 및 전체 높이 규칙 검증
  const css = fs.readFileSync(path.join(__dirname, "..", "ui", "channel-library.css"), "utf8");
  assert.match(css, /\.player-grid\.is-youtube-home\s*\{[\s\S]*?grid-template-columns:/);
  assert.match(css, /\.youtube-home-stage\s*\{[\s\S]*?flex:\s*1 1 0%/);

  // 2) desktop_app.py 의 내장 패스키 차단 주입 스크립트 실행 검증
  const desktopPy = fs.readFileSync(path.join(__dirname, "..", "desktop_app.py"), "utf8");
  const injectMatch = desktopPy.match(/_YT_HOME_INJECT_JS\s*=\s*r"""([\s\S]*?)"""/);
  assert.ok(injectMatch);
  function FakeContainer() {}
  let passwordDelegated = false;
  FakeContainer.prototype.get = async (opts) => {
    passwordDelegated = Boolean(opts?.password);
    return { id: "pw" };
  };
  FakeContainer.prototype.create = async () => ({ id: "pw-created" });
  const fakeCreds = new FakeContainer();
  const injectSandbox = {
    window: {
      PublicKeyCredential: {
        isUserVerifyingPlatformAuthenticatorAvailable: async () => true,
        isConditionalMediationAvailable: async () => true,
        getClientCapabilities: async () => ({ passkeyPlatformAuthenticator: true }),
      },
      CredentialsContainer: FakeContainer,
      addEventListener() {},
    },
    navigator: { credentials: fakeCreds },
    location: { origin: "https://accounts.google.com", hostname: "accounts.google.com", href: "https://accounts.google.com/v3/signin" },
    document: { addEventListener() {}, querySelectorAll: () => [] },
    history: { pushState() {} },
    DOMException,
    URL,
    setTimeout,
  };
  vm.runInNewContext(injectMatch[1], injectSandbox, { filename: "yt-home-inject.js" });
  assert.equal(await injectSandbox.window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable(), false);
  assert.equal(await injectSandbox.window.PublicKeyCredential.isConditionalMediationAvailable(), false);
  await assert.rejects(() => fakeCreds.get({ publicKey: { challenge: new Uint8Array(8) } }), { name: "NotSupportedError" });
  await fakeCreds.get({ password: true });
  assert.equal(passwordDelegated, true);
});

test("youtube home guards stale async syncs, hides handoff when closed, uses localized errors, and exits fullscreen", async () => {
  let resolveSlowSync = null;
  let seq = 0;
  let fsCleared = false;
  const pywebviewApi = {
    async sync_youtube_home_browser(payload) {
      seq += 1;
      const callIdx = seq;
      if (callIdx === 2) {
        return await new Promise((r) => {
          resolveSlowSync = r;
        });
      }
      return {
        supported: true,
        ready: false,
        visible: Boolean(payload?.visible),
        url: payload?.visible ? "https://www.youtube.com/results?search_query=new" : "https://www.youtube.com/",
        canGoBack: true,
        canGoForward: false,
        errorCode: "webview_init_failed",
        error: "내부 한국어 오류 원문",
      };
    },
    async youtube_home_command() {
      return {
        supported: true,
        ready: true,
        visible: true,
        url: "https://www.youtube.com/results?search_query=latest",
        canGoBack: true,
        canGoForward: false,
      };
    },
    async get_youtube_home_state() {
      return { supported: true, ready: true, visible: true, url: "https://www.youtube.com/" };
    },
    async set_fullscreen(v) {
      if (v === false) fsCleared = true;
    },
  };

  const h = loadInlineYoutubeHarness({ pywebviewApi });
  h.sandboxWindow.SnapI18n = {
    t: (k) => (k === "yt.explore.homeErrorCode.webview_init_failed" ? "内蔵 WebView2 の初期化に失敗しました。" : k),
    tr: (k, fb) => fb,
  };
  h.sandboxDocument.body.classList.add("desktop-fullscreen");
  h.elementsById.get("liveVideoStage").classList.add("is-pseudo-fullscreen");

  // 1) enter() 시 body.desktop-fullscreen, pseudo-fullscreen, native set_fullscreen(false) 모두 해제되어야 함
  assert.equal(h.sandboxWindow.__snapYoutubeHome.enter({ pausePlayback: true }), true);
  await new Promise((r) => setTimeout(r, 25));
  assert.equal(h.sandboxDocument.body.classList.contains("desktop-fullscreen"), false);
  assert.equal(h.elementsById.get("liveVideoStage").classList.contains("is-pseudo-fullscreen"), false);
  assert.equal(fsCleared, true);

  // 2) 한국어 오류 원문 대신 errorCode 현지화 문구만 본문에 노출되고 원문은 title 진단에 남아야 함
  await h.sandboxWindow.__snapYoutubeHome.sync();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(h.homeFallbackMsg.textContent, "内蔵 WebView2 の初期化に失敗しました。");
  assert.equal(h.homeFallbackMsg.title, "내부 한국어 오류 원문");

  // 3) 늦은 이전 응답(seq 2)이 최신 검색 상태(seq 3)를 되돌리지 않아야 함
  const slowP = h.sandboxWindow.__snapYoutubeHome.sync();
  await h.sandboxWindow.__snapYoutubeHome.runCommand("home");
  await new Promise((r) => setTimeout(r, 10));
  resolveSlowSync?.({
    supported: true,
    ready: true,
    visible: true,
    url: "https://www.youtube.com/stale-old-url",
    canGoBack: false,
    canGoForward: false,
  });
  await slowP;
  await new Promise((r) => setTimeout(r, 10));
  const extBtn = h.homeActionButtons.find((b) => b.dataset.homeAction === "open_external");
  assert.ok(h.homeTipEl.title.includes("https://www.youtube.com/results?search_query=latest"));
  assert.ok(extBtn.title.includes("https://www.youtube.com/results?search_query=latest"));

  // 4) Late navigation updates cannot offer a handoff on the closed surface.
  h.sandboxWindow.__snapYoutubeHome.leave({ resumePlayback: false });
  const beforePlayed = h.playedPaths.length;
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url: "https://www.youtube.com/watch?v=late9999999" });
  assert.equal(h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id: "late9999999" }), undefined);
  assert.equal(h.playedPaths.length, beforePlayed);
});

test("YouTube response fast paths, multipart/mixed streaming, and XHR caching filter ads with minimal overhead", async () => {
  const desktopPy = fs.readFileSync(path.join(__dirname, "..", "desktop_app.py"), "utf8");
  const script = desktopPy.match(/_YT_HOME_INJECT_JS\s*=\s*r"""([\s\S]*?)"""/)[1];
  const media = {
    streamingData: { formats: [{ url: "https://media.example.org/videoplayback" }] },
    videoDetails: { videoId: "abc12345678", lengthSeconds: "300" },
  };
  const adPayload = { ...media, adPlacements: [{ id: "ad1" }], adSlots: [{ id: "slot1" }] };
  const rawAdJson = JSON.stringify(adPayload);
  let parseCalls = 0;
  function countingParse(...args) {
    parseCalls += 1;
    return JSON.parse(...args);
  }

  let mpUpstream;
  let xhrReads = 0;
  class CachingXHR {
    open() { this.readyState = 1; }
    get responseText() {
      xhrReads += 1;
      return rawAdJson;
    }
    get response() { return this.responseText; }
  }
  const window = {
    fetch: async (url) => {
      if (String(url).includes("multipart")) {
        return new Response(new ReadableStream({ start(c) { mpUpstream = c; } }), {
          status: 200,
          headers: { "content-type": "multipart/mixed; boundary=mpBnd" },
        });
      }
      if (String(url).includes("xssi")) {
        return new Response(")]}'\n" + rawAdJson, {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response(rawAdJson, {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    },
    Response,
    XMLHttpRequest: CachingXHR,
    addEventListener() {},
  };
  const context = vm.createContext({
    window,
    JSON: { parse: countingParse, stringify: JSON.stringify },
    location: new URL("https://www.youtube.com/watch?v=abc12345678"),
    document: { addEventListener() {} },
    sessionStorage: { getItem: () => null },
    setTimeout, clearTimeout, URLSearchParams, URL, Headers, Response, ReadableStream, TextDecoder, TextEncoder,
  });
  vm.runInContext(script, context);

  // 1) Direct .json() fast path bypasses stream re-encoding and satisfies bodyUsed/clone/arrayBuffer
  const jsonResp = await window.fetch("/youtubei/v1/player");
  assert.equal(jsonResp.bodyUsed, false);
  const jsonPromise = jsonResp.json();
  assert.equal(jsonResp.bodyUsed, true);
  assert.throws(() => jsonResp.clone(), TypeError);
  await assert.rejects(jsonResp.arrayBuffer(), TypeError);
  assert.deepEqual(await jsonPromise, media);

  // 2) Direct .text() fast path preserves XSSI prefix
  const textResp = await window.fetch("/youtubei/v1/player?xssi=1");
  const textOut = await textResp.text();
  assert.ok(textOut.startsWith(")]}'\n"));
  assert.deepEqual(JSON.parse(textOut.slice(5)), media);

  // 3) multipart/mixed emits first filtered part before second part arrives, updating Content-Length
  const mpResp = await window.fetch("/youtubei/v1/get_watch?multipart=1");
  const mpReader = mpResp.body.getReader();
  const enc = new TextEncoder();
  const dec = new TextDecoder();
  const part1 = JSON.stringify({ playerResponse: adPayload });
  const expectedPart1 = JSON.stringify({ playerResponse: media });
  mpUpstream.enqueue(enc.encode(`--mpBnd\r\nContent-Type: application/json\r\nContent-Length: ${Buffer.byteLength(part1)}\r\n\r\n${part1}\r\n--mp`));
  mpUpstream.enqueue(enc.encode("Bnd\r\n"));
  let flushedMp = "";
  while (!flushedMp.includes("--mpBnd\r\nContent-Type")) {
    flushedMp += dec.decode((await mpReader.read()).value, { stream: true });
    if (flushedMp.includes(expectedPart1)) break;
  }
  assert.ok(flushedMp.includes(expectedPart1));
  assert.ok(!flushedMp.includes("adPlacements"));
  assert.ok(flushedMp.includes(`Content-Length: ${Buffer.byteLength(expectedPart1)}`));
  mpUpstream.enqueue(enc.encode('Content-Type: application/json\r\n\r\n{"next":true}\r\n--mpBnd--\r\n'));
  mpUpstream.close();
  while (true) {
    const { value, done } = await mpReader.read();
    if (done) break;
    flushedMp += dec.decode(value, { stream: true });
  }
  assert.ok(flushedMp.includes('{"next":true}'));

  // 4) XHR.responseText caches filtered result for repeated reads of the same text
  const xhr = new CachingXHR();
  xhr.open("POST", "/youtubei/v1/player");
  xhr.readyState = 4;
  parseCalls = 0;
  const firstRead = xhr.responseText;
  const secondRead = xhr.responseText;
  assert.equal(firstRead, secondRead);
  assert.deepEqual(JSON.parse(firstRead), media);
  assert.equal(parseCalls, 1);
  assert.equal(xhrReads, 2);
});

test("YouTube live DOM observer avoids matches/querySelectorAll on normal nodes and disconnects ad observer", async () => {
  const desktopPy = fs.readFileSync(path.join(__dirname, "..", "desktop_app.py"), "utf8");
  const script = desktopPy.match(/_YT_HOME_INJECT_JS\s*=\s*r"""([\s\S]*?)"""/)[1];
  const adClasses = new Set();
  const docCallbacks = [];
  let adTreeCallback = null;
  let adTreeDisconnected = 0;
  let playerClassCallback = null;
  let toastNode = null;
  const snackbars = [];
  const hosts = [];
  const docListeners = new Map();
  let getElementByIdCalls = 0;

  const video = { muted: false, currentTime: 5 };
  const player = {
    isConnected: true,
    classList: { contains: (name) => adClasses.has(name) },
    querySelector: () => video,
    querySelectorAll: () => [],
  };

  vm.runInNewContext(script, {
    window: { addEventListener() {} },
    location: new URL("https://www.youtube.com/watch?v=abc12345678"),
    document: {
      readyState: "complete",
      createElement: () => ({}),
      head: { appendChild() {} },
      addEventListener(type, fn) { docListeners.set(type, fn); },
      getElementById(id) {
        if (id === "movie_player") { getElementByIdCalls += 1; return player; }
        if (id === "toast") return toastNode;
        return null;
      },
      getElementsByTagName(tag) { return tag === "snackbar-view-model" ? snackbars : []; },
      getElementsByClassName(cls) { return cls === "ytSnackbarContainerHost" ? hosts : []; },
      querySelectorAll: () => [],
    },
    MutationObserver: class {
      constructor(cb) { this.cb = cb; }
      observe(target, opts) {
        if (target === player) {
          if (opts?.subtree) adTreeCallback = this.cb;
          else playerClassCallback = this.cb;
        } else {
          docCallbacks.push(this.cb);
        }
      }
      disconnect() {
        if (this.cb === adTreeCallback) adTreeDisconnected += 1;
      }
    },
    queueMicrotask,
    sessionStorage: { getItem: () => null },
    setTimeout, clearTimeout, URLSearchParams,
  });

  // Normal DOM insertion never invokes matches/querySelectorAll on inserted nodes
  const ordinary = {
    nodeType: 1, tagName: "DIV",
    matches() { throw new Error("unexpected matches"); },
    querySelectorAll() { throw new Error("unexpected querySelectorAll"); },
  };
  for (const cb of docCallbacks) cb([{ target: ordinary, addedNodes: [ordinary] }]);
  await new Promise((r) => queueMicrotask(r));

  // Interruption snackbar detected via live collection
  const attrs = new Map();
  const snackbar = {
    nodeType: 1, tagName: "SNACKBAR-VIEW-MODEL", isConnected: true,
    textContent: "Experiencing interruptions? Find out why",
    toggleAttribute: (k, v) => attrs.set(k, v),
    removeAttribute: (k) => attrs.delete(k),
  };
  snackbars.push(snackbar);
  for (const cb of docCallbacks) cb([]);
  await new Promise((r) => queueMicrotask(r));
  assert.equal(attrs.get("data-snap-interruption-notice"), true);

  // timeupdate skips getElementById during normal playback
  const beforeCalls = getElementByIdCalls;
  docListeners.get("timeupdate")?.({ type: "timeupdate" });
  assert.equal(getElementByIdCalls, beforeCalls);

  // Ad start/end toggles adTreeObserver and disconnects on end
  adClasses.add("ad-showing");
  playerClassCallback();
  assert.ok(adTreeCallback);
  const disconnectsBefore = adTreeDisconnected;
  adClasses.clear();
  playerClassCallback();
  assert.equal(adTreeDisconnected, disconnectsBefore + 1);
});

test("syncYoutubeHomeBrowser skips redundant native syncs for identical ready payloads", async () => {
  const calls = [];
  const h = loadInlineYoutubeHarness({
    pywebviewApi: {
      async get_youtube_home_state() { return { supported: true, ready: true, visible: true, url: "https://www.youtube.com/" }; },
      async sync_youtube_home_browser(payload) {
        calls.push(payload);
        return { supported: true, ready: true, visible: Boolean(payload?.visible), url: "https://www.youtube.com/" };
      },
      async youtube_home_command() { return {}; },
    },
  });
  h.sandboxWindow.__snapYoutubeHome.enter();
  await new Promise((r) => setImmediate(r));
  assert.equal(calls.length, 1);
  h.sandboxWindow.__snapYoutubeHome.sync();
  await new Promise((r) => setImmediate(r));
  assert.equal(calls.length, 1);
  h.sandboxWindow.__snapYoutubeHome.leave();
  assert.equal(calls.length, 2);
  assert.equal(calls[1].visible, false);
});

test("YouTube recovers immediately from SABR initial buffering stall without affecting live, login-gated, or unfiltered playback", async () => {
  const desktopPy = fs.readFileSync(path.join(__dirname, "..", "desktop_app.py"), "utf8");
  const script = desktopPy.match(/_YT_HOME_INJECT_JS\s*=\s*r"""([\s\S]*?)"""/)[1];

  function createHarness({ disableFilter = false, initialLogo = "" } = {}) {
    class FakeMap extends Map {}
    const loadCalls = [];
    let playerResp = {
      videoDetails: { videoId: "abc12345678", isLive: false },
      playabilityStatus: { status: "OK" },
      playerConfig: { playbackStartConfig: { startSeconds: 42 } },
    };
    let stats = { buffer_health_seconds: "0.00 s", resolution: "0x0", debug_info: "USDAI, SABR" };
    let isBuffering = true;
    let nextFetchPayload = { playabilityStatus: { status: "OK" }, videoDetails: { videoId: "abc12345678" } };
    const player = {
      classList: { contains: () => false },
      getPlayerResponse: () => playerResp,
      getStatsForNerds: () => stats,
      getPlayerStateObject: () => ({ isBuffering }),
      getPlayerState: () => (isBuffering ? 3 : 1),
      loadVideoById: (id, start) => loadCalls.push({ id, start }),
    };
    const windowObj = {
      Map: FakeMap,
      addEventListener() {},
      ytInitialData: initialLogo ? { topbar: { desktopTopbarRenderer: { logo: { topbarLogoRenderer: { iconImage: { iconType: initialLogo } } } } } } : {},
      fetch: async () => new Response(JSON.stringify(nextFetchPayload), { headers: { "content-type": "application/json" } }),
      Response,
      ...(disableFilter ? { __snapYoutubeDisableAdFilter: true } : {}),
    };
    const context = vm.createContext({
      window: windowObj,
      JSON: { parse: JSON.parse, stringify: JSON.stringify },
      location: new URL("https://www.youtube.com/watch?v=abc12345678"),
      document: {
        addEventListener() {},
        getElementById: (id) => (id === "movie_player" ? player : null),
      },
      sessionStorage: { getItem: () => null },
      setTimeout, clearTimeout, URLSearchParams, URL, Headers, Response, ReadableStream, TextDecoder, TextEncoder,
    });
    vm.runInContext(script, context);
    return {
      context,
      windowObj,
      FakeMap,
      loadCalls,
      setResp: (r) => { playerResp = r; },
      setStats: (s) => { stats = s; },
      setBuffering: (b) => { isBuffering = b; },
      setNextFetchPayload: (p) => { nextFetchPayload = p; },
      triggerSnackbar: () => new FakeMap().has("onSnackbarMessage"),
    };
  }

  // 1) Normal SABR stall triggers recovery, injects params + #reloadxhr without mutating source, handles UNPLAYABLE fallback, and clears on OK
  const h = createHarness();
  assert.equal(h.windowObj.google_ad_status, 1);
  h.triggerSnackbar();
  assert.deepEqual(h.loadCalls, [{ id: "abc12345678", start: 42 }]);
  const reqBody = {
    context: { client: { clientName: "WEB", configInfo: { appInstallData: "keep-orig" } } },
    videoId: "abc12345678",
    playbackContext: { contentPlaybackContext: { referer: "https://www.youtube.com/watch?v=abc12345678" } },
  };
  const firstSerialized = JSON.parse(vm.runInContext("JSON.stringify", h.context)(reqBody));
  assert.equal(firstSerialized.params, "eAFgAQ");
  assert.equal(firstSerialized.playbackContext.contentPlaybackContext.referer.endsWith("#reloadxhr"), true);
  assert.equal("appInstallData" in firstSerialized.context.client.configInfo, false);
  assert.equal("params" in reqBody, false);
  assert.equal(reqBody.context.client.configInfo.appInstallData, "keep-orig");

  // UNPLAYABLE switches to fallback param oAEBogYBLg
  h.setNextFetchPayload({ playabilityStatus: { status: "UNPLAYABLE" }, videoDetails: { videoId: "abc12345678" } });
  await (await h.windowObj.fetch("/youtubei/v1/player")).json();
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(h.loadCalls.length, 2);
  const secondSerialized = JSON.parse(vm.runInContext("JSON.stringify", h.context)(reqBody));
  assert.equal(secondSerialized.params, "oAEBogYBLg");

  // OK response clears active recovery injection
  h.setNextFetchPayload({ playabilityStatus: { status: "OK" }, videoDetails: { videoId: "abc12345678" } });
  await (await h.windowObj.fetch("/youtubei/v1/player")).json();
  const afterOkSerialized = JSON.parse(vm.runInContext("JSON.stringify", h.context)(reqBody));
  assert.equal("params" in afterOkSerialized, false);

  // Guards: live stream, LOGIN_REQUIRED, SSAP AD, already-playing resolution, Premium, and unfiltered retry
  for (const setup of [
    () => { const x = createHarness(); x.setResp({ videoDetails: { videoId: "abc12345678", isLive: true }, playabilityStatus: { status: "OK" } }); return x; },
    () => { const x = createHarness(); x.setResp({ videoDetails: { videoId: "abc12345678" }, playabilityStatus: { status: "LOGIN_REQUIRED" } }); return x; },
    () => { const x = createHarness(); x.setStats({ buffer_health_seconds: "0.00 s", resolution: "0x0", debug_info: "SSAP, AD" }); return x; },
    () => { const x = createHarness(); x.setStats({ buffer_health_seconds: "5.20 s", resolution: "1280x720@30", debug_info: "SABR" }); return x; },
    () => createHarness({ initialLogo: "YOUTUBE_PREMIUM_LOGO" }),
    () => createHarness({ disableFilter: true }),
  ]) {
    const g = setup();
    g.triggerSnackbar();
    assert.equal(g.loadCalls.length, 0);
  }
});

test("separate mode buttons preserve the workspace and its playback on return", async () => {
  const desktopPy = fs.readFileSync(path.join(__dirname, "..", "desktop_app.py"), "utf8");
  assert.equal(desktopPy.includes("installPlayerHandoffButton"), false);
  assert.equal(desktopPy.includes("handoff_to_player"), false);

  const playbackActions = [];
  const externalCommands = [];
  let wasPlayingInYoutube = true;
  const h = loadInlineYoutubeHarness({
    pywebviewApi: {
      async get_youtube_home_state() {
        return { supported: true, ready: true, visible: true, loggedIn: true, adFilterEnabled: true, url: "https://www.youtube.com/watch?v=abc12345678", title: "Demo Video - YouTube" };
      },
      async sync_youtube_home_browser() {
        return { supported: true, ready: true, visible: true, loggedIn: true, adFilterEnabled: true, url: "https://www.youtube.com/watch?v=abc12345678", title: "Demo Video - YouTube" };
      },
      async youtube_home_command(action, url) {
        if (action === "open_external") externalCommands.push(url);
        return { supported: true, ready: true, visible: true, loggedIn: true, adFilterEnabled: true, url: "https://www.youtube.com/watch?v=abc12345678", title: "Demo Video - YouTube" };
      },
      async youtube_home_playback(action, payload) {
        playbackActions.push({ action, payload });
        if (action === "pause") return { pausedActive: wasPlayingInYoutube, id: wasPlayingInYoutube ? "abc12345678" : "" };
        return true;
      },
    },
  });

  h.sandboxWindow.__snapYoutubeHome.enter();
  await new Promise((r) => setImmediate(r));
  assert.equal(h.playerWorkspace.classList.contains("is-youtube-home"), true);
  assert.equal(h.openExploreBtn.getAttribute("aria-pressed"), "true");
  assert.equal(h.playerModeBtn.getAttribute("aria-pressed"), "false");
  h.openExploreBtn.onclick();
  assert.equal(h.playerWorkspace.classList.contains("is-youtube-home"), true);
  assert.equal(h.homeTipEl.textContent, "Demo Video");

  // External browser command always passes current watch URL cleanly
  h.homeActionButtons.find((b) => b.dataset.homeAction === "open_external").onclick();
  assert.deepEqual(externalCommands, ["https://www.youtube.com/watch?v=abc12345678"]);

  // Leaving YouTube while playing pauses video, and returning resumes it automatically
  h.playerModeBtn.onclick();
  assert.equal(h.playerWorkspace.classList.contains("is-youtube-home"), false);
  await new Promise((r) => setImmediate(r));
  h.openExploreBtn.onclick();
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(playbackActions.some((e) => e.action === "resume" && e.payload?.id === "abc12345678"), true);

  // Leaving YouTube when already paused does not auto-resume on return
  playbackActions.length = 0;
  wasPlayingInYoutube = false;
  h.playerModeBtn.onclick();
  await new Promise((r) => setImmediate(r));
  h.openExploreBtn.onclick();
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(playbackActions.some((e) => e.action === "resume"), false);

  // Non-watch YouTube Home keeps idle tip blank and adFilter hidden
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ revision: 9, url: "https://www.youtube.com/", loggedIn: true, ready: true, adFilterEnabled: true, title: "YouTube" });
  assert.equal(h.homeTipEl.textContent, "");
  assert.equal(h.homeActionButtons.find((b) => b.dataset.homeAction === "toggle_ad_filter").hidden, true);
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ revision: 10, url: "https://www.youtube.com/watch?v=abc12345678", loggedIn: true, ready: true, adFilterEnabled: true, title: "Demo Video - YouTube" });
  assert.equal(h.homeActionButtons.find((b) => b.dataset.homeAction === "toggle_ad_filter").hidden, false);

  // The Player button returns to Player mode, even after navigation in YouTube.
  h.playerModeBtn.onclick();
  assert.equal(h.playerWorkspace.classList.contains("is-youtube-home"), false);
  assert.equal(h.openExploreBtn.getAttribute("aria-pressed"), "false");
  assert.equal(h.playerModeBtn.getAttribute("aria-pressed"), "true");
});

test("handoff with AI dubbing enabled completes cutover even when AudioContext stays suspended or playback crosses subtitle edge", async () => {
  const id = "abc12345678";
  const url = `https://www.youtube.com/watch?v=${id}`;
  const commands = [];
  let ytSec = 20.0;
  const h = loadInlineYoutubeHarness({
    targetBuffer: () => 2.0,
    stateOverride: {
      liveVideoPath: url,
      liveSessionId: "sess-dub-handoff",
      liveLoadToken: 1,
      liveSegments: [{ start_sec: 18.0, end_sec: 20.5, translated_text: "현재 구간 자막" }],
      liveIntervals: [{ start_sec: 16.0, end_sec: 20.5 }],
    },
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action) {
        commands.push(action);
        if (action === "inspect") {
          const cur = ytSec;
          ytSec += 0.25;
          return { id, seconds: cur, playing: true };
        }
        if (action === "capture") return { id, seconds: ytSec, playing: true };
        return true;
      },
    },
  });
  h.elementsById.get("liveTtsEnabled").checked = true;
  // 부모 WebView2에 사용자 제스처가 없어 AudioContext가 suspended 상태로 남는 조건 모사
  h.sandboxWindow.ensureTtsDubber = () => ({
    preparePlaybackAudio: () => () => false,
  });
  h.liveVideo.readyState = 4;
  h.liveVideo.duration = 120;
  h.liveVideo.currentTime = 20.0;
  h.liveVideo.playbackRate = 1;
  // play() 시 currentTime이 살짝 앞으로 이동하며 20.5s 경계를 막 지나가더라도 1.5s 최근 커버리지로 컷오버 유지
  const origPlay = h.liveVideo.play.bind(h.liveVideo);
  h.liveVideo.play = async () => {
    await origPlay();
    h.liveVideo.currentTime = 20.9;
  };

  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  await h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });

  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.ok(commands.includes("capture"));
  assert.equal(h.state.liveHandoffAudio?.phase, "original");
});

test("leave and handoff cutover synchronize live transcript viewport immediately after player workspace becomes visible", async () => {
  const id = "abc12345678";
  const url = `https://www.youtube.com/watch?v=${id}`;
  const syncCalls = [];
  const h = loadInlineYoutubeHarness({
    targetBuffer: () => 2.0,
    stateOverride: {
      liveVideoPath: url,
      liveSessionId: "sess-sync-scroll",
      liveLoadToken: 1,
      liveSegments: [{ start_sec: 44.0, end_sec: 46.5, translated_text: "그리고 바닷가 쪽도 있고." }],
      liveIntervals: [{ start_sec: 42.0, end_sec: 46.5 }],
    },
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action) {
        if (action === "inspect" || action === "capture") return { id, seconds: 45.0, playing: false };
        return true;
      },
    },
  });
  h.sandboxWindow.__snapSyncTranscriptViewport = (opts) => {
    syncCalls.push({
      hiddenInGrid: h.playerGrid.classList.contains("is-youtube-home"),
      ...(opts || {}),
    });
    return true;
  };
  h.liveVideo.readyState = 4;
  h.liveVideo.duration = 120;
  h.liveVideo.currentTime = 45.0;
  h.liveVideo.playbackRate = 1;

  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  await h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });

  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.ok(syncCalls.length >= 1);
  assert.equal(syncCalls.every((c) => c.hiddenInGrid === false), true);
  assert.equal(syncCalls.at(-1).force, true);
  assert.equal(syncCalls.at(-1).instant, true);
});

test("handoff guards accidental pre-cutover cancel (no focus hijack, no busy re-activate) and starts BGM only after commit", async () => {
  const desktopPy = fs.readFileSync(path.join(__dirname, "..", "desktop_app.py"), "utf8");
  assert.doesNotMatch(desktopPy, /if \(hadButtonFocus\) cancel\.focus/);
  assert.match(desktopPy, /if \(!control\?\.busy\) sendHandoffAction\(event, "activate"\)/);

  const id = "abc12345678";
  const url = `https://www.youtube.com/watch?v=${id}`;
  let bgmSyncCalls = 0;
  let stagingWhenBgmSynced = null;
  const h = loadInlineYoutubeHarness({
    targetBuffer: () => 2.0,
    extraSandbox: {
      ensureBgmPreserver: () => ({
        syncState() {
          bgmSyncCalls += 1;
          stagingWhenBgmSynced = Boolean(h.state.liveHandoffPreload);
        },
        syncPlayback() {},
      }),
    },
    stateOverride: {
      liveVideoPath: url,
      liveSessionId: "sess-bgm-after-cut",
      liveLoadToken: 1,
      liveSegments: [{ start_sec: 44.0, end_sec: 46.5, translated_text: "그리고 바닷가 쪽도 있고." }],
      liveIntervals: [{ start_sec: 42.0, end_sec: 46.5 }],
    },
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action) {
        if (action === "inspect" || action === "capture") return { id, seconds: 45.0, playing: false };
        return true;
      },
    },
  });
  h.liveVideo.readyState = 4;
  h.liveVideo.duration = 120;
  h.liveVideo.currentTime = 45.0;
  h.liveVideo.playbackRate = 1;

  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  await h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });

  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.equal(bgmSyncCalls >= 1, true);
  assert.equal(stagingWhenBgmSynced, false);
});

test("prepareHandoffPlayback retries on transient inspect null and AbortError from video.play instead of aborting cutover", async () => {
  const id = "abc12345678";
  const url = `https://www.youtube.com/watch?v=${id}`;
  let inspectCount = 0;
  let playAttempt = 0;
  const commands = [];
  const h = loadInlineYoutubeHarness({
    targetBuffer: () => 2.0,
    stateOverride: {
      liveVideoPath: url,
      liveSessionId: "sess-retry-cut",
      liveLoadToken: 1,
      liveSegments: [{ start_sec: 44.0, end_sec: 46.5, translated_text: "테스트 자막" }],
      liveIntervals: [{ start_sec: 42.0, end_sec: 46.5 }],
    },
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action) {
        commands.push(action);
        if (action === "inspect") {
          inspectCount += 1;
          if (inspectCount === 2) return null; // 일시적 null 미스 시뮬레이션
          return { id, seconds: 45.0, playing: true };
        }
        if (action === "capture") return { id, seconds: 45.0, playing: true };
        return true;
      },
    },
  });
  h.liveVideo.readyState = 4;
  h.liveVideo.duration = 120;
  h.liveVideo.currentTime = 45.0;
  h.liveVideo.playbackRate = 1;
  const origPlay = h.liveVideo.play.bind(h.liveVideo);
  h.liveVideo.play = async () => {
    playAttempt += 1;
    if (playAttempt === 1) {
      h.liveVideo.paused = true;
      const err = new Error("interrupted by pause");
      err.name = "AbortError";
      throw err;
    }
    h.liveVideo.paused = false;
    h.liveVideo.currentTime += 0.04;
    return origPlay();
  };

  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  await h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });

  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.ok(playAttempt >= 2);
  assert.ok(commands.includes("capture"));
  assert.ok(Number.isFinite(h.state.liveHandoffAudio?.cutoverGraceUntilMs));
});

test("prepareHandoffPlayback falls back to unconditioned capture after repeated drift misses instead of timing out at deadline", async () => {
  const id = "abc12345678";
  const url = `https://www.youtube.com/watch?v=${id}`;
  const capturePayloads = [];
  let ytSec = 80.0;
  const h = loadInlineYoutubeHarness({
    stateOverride: { liveVideoPath: url, liveSessionId: "existing", liveLoadToken: 1 },
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action, payload) {
        if (action === "inspect") {
          ytSec += 0.9;
          return { id, seconds: ytSec, playing: true };
        }
        if (action === "capture") {
          capturePayloads.push(payload);
          if (payload && "expectedSeconds" in payload) {
            return null;
          }
          return { id, seconds: ytSec, playing: true };
        }
        return true;
      },
    },
  });
  h.liveVideo.readyState = 4;
  h.liveVideo.duration = 240;
  h.liveVideo.currentTime = 80.0;
  h.liveVideo.playbackRate = 1;
  const origPlay = h.liveVideo.play.bind(h.liveVideo);
  h.liveVideo.play = async () => {
    h.liveVideo.paused = false;
    h.liveVideo.currentTime += 0.04;
    return origPlay();
  };

  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  await h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });

  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.ok(capturePayloads.length >= 4);
  assert.equal("expectedSeconds" in capturePayloads.at(-1), false);
});

test("prepareHandoffPlayback tracks paired audio dynamically when fallback attaches livePairedAudio mid-staging", async () => {
  const id = "hlsfb123456";
  const url = `https://www.youtube.com/watch?v=${id}`;
  const pairedAudio = {
    currentTime: 0,
    duration: 180,
    readyState: 1,
    seeking: false,
    paused: true,
    muted: false,
    preload: "metadata",
    playbackRate: 1,
    async play() {
      this.paused = false;
      this.currentTime += 0.05;
    },
    pause() { this.paused = true; },
  };
  let inspectCount = 0;
  let captured = false;
  const h = loadInlineYoutubeHarness({
    targetBuffer: () => 2.0,
    stateOverride: { liveLoadToken: 1, livePairedAudioActive: false },
    extraSandbox: {
      async resolveYouTubeMetadata(targetUrl) {
        return { video_id: id, title: "HLS fallback demo", webpage_url: targetUrl, is_live: false };
      },
      async loadAndStartLiveVideo(_u, opts) {
        h.state.livePairedAudioActive = false;
        const cut = await opts.prepareYoutubeHandoff({
          video: h.liveVideo,
          audio: null,
          getAudio: () => (h.state.livePairedAudioActive ? pairedAudio : null),
          loadToken: h.state.liveLoadToken,
        });
        return Boolean(cut);
      },
    },
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action) {
        if (action === "inspect") {
          inspectCount += 1;
          if (inspectCount >= 3) {
            h.state.livePairedAudioActive = true;
            pairedAudio.readyState = 4;
          }
          return { id, seconds: 20.0, playing: true };
        }
        if (action === "capture") {
          captured = true;
          return { id, seconds: 20.0, playing: true };
        }
        return true;
      },
    },
  });
  h.liveVideo.readyState = 4;
  h.liveVideo.duration = 180;
  h.liveVideo.currentTime = 20.0;
  h.liveVideo.playbackRate = 1;
  const origPlay = h.liveVideo.play.bind(h.liveVideo);
  h.liveVideo.play = async () => {
    h.liveVideo.paused = false;
    h.liveVideo.currentTime += 0.05;
    return origPlay();
  };

  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  await h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });

  assert.equal(captured, true);
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.equal(Math.abs(pairedAudio.currentTime - 20.0) < 0.25, true);
  assert.equal(pairedAudio.muted, h.liveVideo.muted);
});

test("resumeInSnapPlayer refuses only unavailable inspect and falls back cleanly when pending persists", async () => {
  const id = "pendfb12345";
  const url = `https://www.youtube.com/watch?v=${id}`;

  // 1) unavailable: true -> 즉시 거절하고 loadAndStartLiveVideo를 호출하지 않음
  let unavailableLoads = 0;
  const hUnavail = loadInlineYoutubeHarness({
    extraSandbox: {
      async resolveYouTubeMetadata(targetUrl) {
        return { video_id: id, title: "Live demo", webpage_url: targetUrl, is_live: false };
      },
      async loadAndStartLiveVideo() {
        unavailableLoads += 1;
        return true;
      },
    },
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action) {
        if (action === "inspect") return { id, unavailable: true, reason: "live" };
        return null;
      },
    },
  });
  hUnavail.sandboxWindow.__snapYoutubeHome.enter();
  hUnavail.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  await hUnavail.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });
  assert.equal(unavailableLoads, 0);
  assert.equal(hUnavail.sandboxWindow.__snapYoutubeHome.isActive(), true);

  // 2) pending: true 가 4.5s 이상 지속돼도 0s fallbackPending 으로 전환 진행
  let fallbackLoads = 0;
  let captured = false;
  const hPend = loadInlineYoutubeHarness({
    targetBuffer: () => 2.0,
    extraSandbox: {
      async resolveYouTubeMetadata(targetUrl) {
        return { video_id: id, title: "Pending demo", webpage_url: targetUrl, is_live: false };
      },
      async loadAndStartLiveVideo(_u, opts) {
        fallbackLoads += 1;
        const cut = await opts.prepareYoutubeHandoff({ video: hPend.liveVideo, audio: null });
        return Boolean(cut);
      },
    },
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action) {
        if (action === "inspect") return { id, pending: true, reason: "loading" };
        if (action === "capture") {
          captured = true;
          return null;
        }
        return true;
      },
    },
  });
  hPend.liveVideo.readyState = 4;
  hPend.liveVideo.duration = 120;
  hPend.liveVideo.currentTime = 0;
  hPend.liveVideo.playbackRate = 1;
  const origPlay = hPend.liveVideo.play.bind(hPend.liveVideo);
  hPend.liveVideo.play = async () => {
    hPend.liveVideo.paused = false;
    hPend.liveVideo.currentTime += 0.05;
    return origPlay();
  };

  hPend.sandboxWindow.__snapYoutubeHome.enter();
  hPend.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  await hPend.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });
  assert.equal(fallbackLoads, 1);
  assert.equal(captured, true);
  assert.equal(hPend.sandboxWindow.__snapYoutubeHome.isActive(), false);
});

test("duplicate activate events do not self-cancel handoff and 1440p cuts via 720p then upgrades", async () => {
  const id = "duphq123456";
  const url = `https://www.youtube.com/watch?v=${id}`;
  const loadCalls = [];
  const resolveQualities = [];
  const upgradedQualities = [];
  let releaseLoad;
  const loadGate = new Promise((resolve) => { releaseLoad = resolve; });

  const h = loadInlineYoutubeHarness({
    targetBuffer: () => 2.0,
    stateOverride: { ytQualityPref: "1440p" },
    extraSandbox: {
      async resolveYouTubeMetadata(targetUrl, qualityPref) {
        resolveQualities.push(qualityPref || null);
        return { video_id: id, title: "QHD demo", webpage_url: targetUrl, is_live: false };
      },
      async switchYouTubeQuality(q, opts) {
        upgradedQualities.push({ q, reason: opts?.reason || null });
        return true;
      },
      async loadAndStartLiveVideo(targetUrl, opts) {
        h.state.liveVideoPath = targetUrl;
        loadCalls.push({ targetUrl, mediaMeta: opts?.mediaMeta || null });
        await loadGate;
        const cut = await opts.prepareYoutubeHandoff({ video: h.liveVideo, audio: null });
        return Boolean(cut);
      },
    },
    pywebviewApi: {
      async sync_youtube_home_browser() { return { ready: true, url }; },
      async youtube_home_playback(action) {
        if (action === "inspect") return { id, seconds: 10.0, playing: true };
        if (action === "capture") return { id, seconds: 10.0, playing: true };
        return true;
      },
    },
  });
  h.liveVideo.readyState = 4;
  h.liveVideo.duration = 200;
  h.liveVideo.currentTime = 10.0;
  h.liveVideo.playbackRate = 1;
  const origPlay = h.liveVideo.play.bind(h.liveVideo);
  h.liveVideo.play = async () => {
    h.liveVideo.paused = false;
    h.liveVideo.currentTime += 0.05;
    return origPlay();
  };

  h.sandboxWindow.__snapYoutubeHome.enter();
  h.sandboxWindow.__snapUpdateYoutubeHomeState({ url, ready: true });
  const firstRun = h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });
  await new Promise((r) => setTimeout(r, 30));
  // 진행 중 중복 activate는 자폭 취소되지 않아야 함
  await h.sandboxWindow.__snapYoutubeHandoffEvent({ action: "activate", id });
  releaseLoad();
  await firstRun;

  assert.equal(resolveQualities[0], "720p");
  assert.equal(loadCalls.length, 1);
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  await new Promise((r) => setTimeout(r, 1550));
  assert.ok(upgradedQualities.some((u) => u.q === "1440p" && u.reason === "upgrade"));
});



