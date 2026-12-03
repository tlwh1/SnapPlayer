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

function loadInlineYoutubeHarness({ pywebviewApi = null, initialStorage = null, stateOverride = null } = {}) {
  const storeMap = new Map(Object.entries(initialStorage || {}));
  const elementsById = new Map();
  const playedPaths = [];

  for (const id of [
    "youtubeHomeView",
    "playerGrid",
    "liveMediaMetaAvatar",
    "liveMediaMetaText",
    "openYoutubeExplore",
    "emptyYoutubeBtn",
    "liveVideo",
    "livePairedAudio",
    "liveVideoStage",
    "settingsModal",
    "playerOpenMenu",
    "tabPlayerBtn",
  ]) {
    const tag = id.endsWith("Btn") || id === "liveMediaMetaAvatar" || id === "openYoutubeExplore" ? "button" : "div";
    const n = makeNode(tag, id);
    if (["settingsModal", "playerOpenMenu", "youtubeHomeView"].includes(id)) {
      n.classList.add("hidden");
    }
    elementsById.set(id, n);
  }

  const openExploreBtn = elementsById.get("openYoutubeExplore");
  const openExploreLabel = makeNode("span");
  openExploreLabel.textContent = "YouTube 홈";
  openExploreBtn._registry = { span: [openExploreLabel] };

  const youtubeHomeView = elementsById.get("youtubeHomeView");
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
  const homeActionButtons = ["player", "back", "forward", "reload", "home", "subscriptions", "open_external"].map((act) => {
    const b = makeNode("button");
    b.setAttribute("data-home-action", act);
    return b;
  });
  homeStage._registry = {
    ".youtube-home-snapshot": [homeSnapshotEl],
    ".youtube-home-fallback": [homeFallback],
    "[data-home-fallback-msg]": [homeFallbackMsg],
  };
  youtubeHomeView._registry = {
    "[data-home-url]": [homeUrlEl],
    ".youtube-home-tip": [homeTipEl],
    ".youtube-home-stage": [homeStage],
    "[data-home-action]": homeActionButtons,
    '[data-home-action="player"]': [homeActionButtons[0]],
    '[data-home-action="back"]': [homeActionButtons[1]],
    '[data-home-action="forward"]': [homeActionButtons[2]],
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
    loadAndStartLiveVideo: (url) => {
      sandbox.state.liveVideoPath = url;
      playedPaths.push(url);
      return Promise.resolve();
    },
  };

  const code = fs.readFileSync(path.join(__dirname, "..", "ui", "modules", "channel-library.js"), "utf8");
  vm.runInNewContext(code, sandbox, { filename: "channel-library.js" });

  return {
    elementsById,
    youtubeHomeView,
    playerGrid: elementsById.get("playerGrid"),
    openExploreBtn,
    openExploreLabel,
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
    sandboxWindow: sandbox.window,
    sandboxDocument: sandbox.document,
    state: sandbox.state,
  };
}

test("inline YouTube Home stage toggles with player, hides on overlays, plays clicked video, and jumps to channel", async () => {
  const bridgeCalls = [];
  const bridgeCommands = [];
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
  h.elementsById.get("settingsModal").classList.remove("hidden");
  h.sandboxWindow.__snapYoutubeHome.sync();
  assert.deepEqual({ ...bridgeCalls[bridgeCalls.length - 1] }, { visible: false, preserveSnapshot: true });
  assert.equal(h.sandboxWindow.__snapSetYoutubeHomeSnapshot("data:image/png;base64,ZmFrZQ=="), true);
  assert.equal(h.homeSnapshotEl.classList.contains("hidden"), false);
  h.elementsById.get("settingsModal").classList.add("hidden");
  h.sandboxWindow.__snapYoutubeHome.sync();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(bridgeCalls[bridgeCalls.length - 1].visible, true);
  assert.equal(h.homeSnapshotEl.classList.contains("hidden"), true);

  // 4) 영상 클릭 콜백 시 탐색 뷰를 숨기고 SnapPlayer 플레이어에서 즉시 재생
  h.sandboxWindow.__snapHandleEmbeddedYoutubeVideo("https://www.youtube.com/watch?v=abc12345678");
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
  assert.equal(h.playerGrid.classList.contains("is-youtube-home"), false);
  assert.equal(h.state._openedFromYoutubeHome, true);
  assert.deepEqual(h.playedPaths, ["https://www.youtube.com/watch?v=abc12345678"]);
  assert.equal(bridgeCalls[bridgeCalls.length - 1].visible, false);

  // 5) 시청 중 상단 'YouTube 홈' 버튼 클릭 시 영상 일시정지 후 이전 탐색 화면 복귀, '영상으로' 복귀 시 이어재생
  h.liveVideo.paused = false;
  h.openExploreBtn.onclick();
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), true);
  assert.equal(h.liveVideo.paused, true);
  assert.equal(h.openExploreLabel.textContent, "영상으로");
  assert.equal(h.openExploreBtn.getAttribute("aria-pressed"), "true");

  const backToPlayerBtn = h.homeActionButtons.find((b) => b.dataset.homeAction === "player");
  backToPlayerBtn.onclick();
  assert.equal(h.sandboxWindow.__snapYoutubeHome.isActive(), false);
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

test("youtube home guards stale async syncs, ignores closed-home video callbacks, uses localized error codes, and exits desktop-fullscreen cleanly", async () => {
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
  assert.equal(h.homeUrlEl.textContent, "https://www.youtube.com/results?search_query=latest");

  // 4) 홈을 닫은 뒤 도착한 지연 영상 콜백은 무시되어야 함
  h.sandboxWindow.__snapYoutubeHome.leave({ resumePlayback: false });
  const beforePlayed = h.playedPaths.length;
  h.sandboxWindow.__snapHandleEmbeddedYoutubeVideo("https://www.youtube.com/watch?v=late9999999");
  assert.equal(h.playedPaths.length, beforePlayed);
});
