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
  let innerHtmlValue = "";
  const node = {
    tagName: String(tagName || "DIV").toUpperCase(),
    id,
    open: false,
    hidden: false,
    disabled: false,
    value: "",
    textContent: "",
    scrollTop: 0,
    listeners,
    children,
    parentElement: null,
    style: {},
    dataset: {},
    options: [],
    classList: {
      add(...xs) { xs.forEach((x) => classes.add(x)); },
      remove(...xs) { xs.forEach((x) => classes.delete(x)); },
      toggle(x, f) { f ? classes.add(x) : classes.delete(x); return classes.has(x); },
      contains(x) { return classes.has(x); },
    },
    set className(v) { classes.clear(); String(v || "").split(/\s+/).filter(Boolean).forEach((x) => classes.add(x)); },
    get className() { return [...classes].join(" "); },
    set innerHTML(v) { innerHtmlValue = String(v || ""); },
    get innerHTML() { return innerHtmlValue; },
    setAttribute(k, v) {
      const sv = String(v);
      attrs.set(k, sv);
      if (k === "id") node.id = sv;
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        node.dataset[camel] = sv;
      }
    },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    append(...xs) { xs.forEach((x) => { if (x && typeof x === "object") children.push(x); }); },
    prepend(...xs) { xs.slice().reverse().forEach((x) => { if (x && typeof x === "object") children.unshift(x); }); },
    contains(target) { return children.includes(target); },
    replaceChildren(...xs) {
      children.length = 0;
      if (node.tagName === "SELECT") node.options = [];
      node.append(...xs);
    },
    add(opt) { node.options.push(opt); if (opt && !node.value) node.value = opt.value || ""; },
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
    showModal() { node.open = true; },
    close() { node.open = false; node.dispatchEvent({ type: "close" }); },
    showPopover() { classes.add(":popover-open"); },
    hidePopover() { classes.delete(":popover-open"); },
    matches(sel) { return sel === ":popover-open" && classes.has(":popover-open"); },
    focus() {},
    remove() {},
    setCustomValidity() {},
    reportValidity() { return true; },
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

function loadChannelLibraryHarness(fetchImpl) {
  const storeMap = new Map();
  const elementsById = new Map();
  for (const id of ["liveMediaMetaAvatar", "liveMediaMetaText", "openChannelLibrary", "openYoutubeExplore", "saveCurrentVideoFavorite", "openYoutubeAccountSettings"]) {
    elementsById.set(id, makeNode("button", id));
  }

  let dialogNode = null;
  const viewButtons = ["favorites", "subscriptions", "recent", "search"].map((v) => {
    const b = makeNode("button");
    b.setAttribute("data-view", v);
    return b;
  });
  const shelfButtons = ["videos", "channels", "feed"].map((s) => {
    const b = makeNode("button");
    b.setAttribute("data-shelf", s);
    return b;
  });
  const tabButtons = ["all", "videos", "shorts"].map((t) => {
    const b = makeNode("button");
    b.setAttribute("data-tab", t);
    return b;
  });
  const channelSelect = makeNode("select");
  const sortSelect = makeNode("select");
  sortSelect.value = "newest";
  const refreshBtn = makeNode("button");
  const statusEl = makeNode("p");
  const gridEl = makeNode("div");
  const favoritesTools = makeNode("div");
  const shelfTools = makeNode("div");
  const groupSelect = makeNode("select");
  const shelfFilter = makeNode("input");
  const manageGroupsBtn = makeNode("button");
  const searchTools = makeNode("div");
  const searchSort = makeNode("select");
  searchSort.value = "relevance";
  const searchLength = makeNode("select");
  searchLength.value = "all";
  const searchSaved = makeNode("input");
  const searchForm = makeNode("form");
  const searchInput = makeNode("input");
  const searchSubmit = makeNode("button");
  const moreBtn = makeNode("button");
  const closeBtn = makeNode("button");
  const searchFooter = makeNode("div");
  moreBtn.parentElement = searchFooter;
  const accountTools = makeNode("section");
  const accountTitle = makeNode("h3");
  const accountMsg = makeNode("p");
  const accountConnect = makeNode("button");
  const accountRetry = makeNode("button");
  const accountHome = makeNode("a");
  const accountDisconnect = makeNode("button");
  const accountSync = makeNode("button");
  const accountMore = makeNode("button");
  const accountFav = makeNode("button");
  const accountIntro = makeNode("div");

  accountTools._registry = {
    "[data-account-title]": [accountTitle],
    "[data-account-message]": [accountMsg],
    "[data-account-connect]": [accountConnect],
    "[data-account-retry]": [accountRetry],
    "[data-account-home]": [accountHome],
    "[data-account-disconnect]": [accountDisconnect],
    "[data-account-sync]": [accountSync],
    "[data-account-more]": [accountMore],
    "[data-account-favorite]": [accountFav],
    ".youtube-account-intro": [accountIntro],
  };
  shelfTools._registry = {
    "[data-shelf]": shelfButtons,
    "[data-manage-groups]": [manageGroupsBtn],
  };
  searchForm._registry = {
    input: [searchInput],
    button: [searchSubmit],
  };
  searchTools._registry = {
    "[data-search-sort]": [searchSort],
    "[data-search-length]": [searchLength],
    "[data-search-saved]": [searchSaved],
  };

  const createdDialogs = [];
  const toasts = [];
  const document = {
    body: { append(node) { if (node.className.includes("channel-library")) dialogNode = node; } },
    activeElement: null,
    getElementById(id) { return elementsById.get(id) || null; },
    querySelectorAll() { return []; },
    createElement(tag) {
      const node = makeNode(tag);
      if (tag === "dialog") {
        createdDialogs.push(node);
        if (createdDialogs.length === 1) {
          node._registry = {
            "[data-channel-select]": [channelSelect],
            "[data-sort]": [sortSelect],
            "[data-refresh]": [refreshBtn],
            ".channel-library-status": [statusEl],
            ".channel-library-grid": [gridEl],
            ".channel-library-tools": [favoritesTools],
            ".favorite-library-tools": [shelfTools],
            "[data-favorite-group]": [groupSelect],
            "[data-favorite-filter]": [shelfFilter],
            ".youtube-search-tools": [searchTools],
            "[data-search-sort]": [searchSort],
            "[data-search-length]": [searchLength],
            "[data-search-saved]": [searchSaved],
            form: [searchForm],
            "[data-more]": [moreBtn],
            "[data-close]": [closeBtn],
            ".youtube-account-tools": [accountTools],
            ".youtube-search-footer": [searchFooter],
            "[data-view]": viewButtons,
            "[data-tab]": tabButtons,
            "[data-shelf]": shelfButtons,
            "time": [],
          };
        }
      }
      return node;
    },
  };

  const sandbox = {
    document,
    window: { innerWidth: 1280, innerHeight: 800, addEventListener() {}, open() {} },
    localStorage: {
      getItem: (k) => (storeMap.has(k) ? storeMap.get(k) : null),
      setItem: (k, v) => storeMap.set(k, String(v)),
    },
    Option: function Option(text, value) { return { text, value: value ?? text }; },
    Image: function Image() { return { addEventListener() {} }; },
    MutationObserver: function MutationObserver() { return { observe() {}, disconnect() {} }; },
    fetch: fetchImpl,
    setTimeout,
    clearTimeout,
    setInterval: () => 1,
    clearInterval() {},
    crypto: { getRandomValues: (arr) => arr.fill(7) },
    state: { liveVideoPath: "https://www.youtube.com/watch?v=abcDEF12345", liveMediaTitle: "Demo Clip", liveMediaMeta: { uploader: "DemoChan" }, liveDurationSec: 125 },
    showToast: (msg) => toasts.push(msg),
    mergeRecentEntries: () => [],
    fetchServerRecentVideos: () => Promise.resolve(),
    formatClock: (sec) => `${Math.floor(Number(sec || 0) / 60)}:${String(Math.floor(Number(sec || 0) % 60)).padStart(2, "0")}`,
    formatCompactViewCount: (n) => `${n}회`,
    formatUploadTime: () => "방금 전",
    loadAndStartLiveVideo: () => Promise.resolve(),
    isYouTubeUrl: (u) => String(u || "").includes("youtube.com"),
    extractYouTubeVideoIdClient: () => "abcDEF12345",
    recentMediaKey: (u) => `yt:${u}`,
    isRecentShortsPath: () => false,
    sanitizeExternalHttpUrl: (u) => (/^https?:\/\//.test(String(u || "")) ? u : ""),
    closeAllToolbarDropdowns() {},
    closeSettingsModal() {},
    openMediaPath() {},
    URL,
    URLSearchParams,
    AbortSignal,
  };
  const code = fs.readFileSync(path.join(__dirname, "..", "ui", "modules", "channel-library.js"), "utf8");
  vm.runInNewContext(code, sandbox, { filename: "channel-library.js" });
  return {
    dialogNode,
    elementsById,
    viewButtons,
    tabButtons,
    channelSelect,
    gridEl,
    accountTools,
    accountTitle,
    accountMsg,
    accountConnect,
    accountHome,
    searchInput,
    searchForm,
    statusEl,
    toasts,
  };
}

test("channel-library boots, checks subscriptions unconfigured state, and queries YouTube search API", async () => {
  const fetched = [];
  const harness = loadChannelLibraryHarness(async (url) => {
    fetched.push(String(url));
    if (String(url).includes("/api/youtube-account/status")) {
      return { ok: true, async json() { return { configured: false, connected: false, pending: false, message: "" }; } };
    }
    if (String(url).includes("/api/media/youtube/search")) {
      return {
        ok: true,
        async json() {
          return { entries: [{ id: "vid00000001", title: "Search Hit", channel: "Tester", duration: 95 }], has_more: false };
        },
      };
    }
    return { ok: true, async json() { return { items: [], entries: [] }; } };
  });

  assert.ok(harness.dialogNode);
  // 1) 탐색 버튼으로 다이얼로그 열기 및 검색 요청
  const openExploreListeners = harness.elementsById.get("openYoutubeExplore").listeners.get("click") || [];
  assert.equal(openExploreListeners.length, 1);
  openExploreListeners[0]();
  assert.equal(harness.dialogNode.open, true);

  harness.searchInput.value = "snapplayer demo";
  const submitListeners = harness.searchForm.listeners.get("submit") || [];
  submitListeners[0]({ preventDefault() {} });
  await new Promise((r) => setTimeout(r, 20));
  assert.ok(fetched.some((u) => u.startsWith("/api/media/youtube/search?q=snapplayer+demo&page=1")));

  // 2) 내 구독 탭 전환 시 미설정 OAuth 상태 안내 확인
  const subsBtn = harness.viewButtons.find((b) => b.dataset.view === "subscriptions");
  subsBtn.onclick();
  await new Promise((r) => setTimeout(r, 20));
  assert.ok(fetched.some((u) => u === "/api/youtube-account/status"));
  assert.equal(harness.accountConnect.hidden, true);
  assert.equal(harness.accountHome.hidden, false);
  assert.equal(harness.accountTools.hidden, false);
  assert.match(harness.accountMsg.textContent, /계정 연결을 사용할 수 없어요/);
});

test("subscriptions view fetches all channels in one batch subscription-feed call without channel-uploads", async () => {
  const calls = [];
  const channels = Array.from({ length: 7 }, (_, i) => ({
    key: `channel/UC${String(i).padStart(22, "0")}`,
    name: `Channel ${i + 1}`,
    avatar: "",
  }));

  const harness = loadChannelLibraryHarness(async (url, opts = {}) => {
    const u = String(url);
    calls.push({ url: u, method: opts.method || "GET", body: opts.body || "" });
    if (u === "/api/youtube-account/status") {
      return { ok: true, async json() { return { configured: true, connected: true, pending: false, message: "", channel_name: "Tester" }; } };
    }
    if (u.startsWith("/api/youtube-account/subscriptions?")) {
      return { ok: true, async json() { return { channels, cursor: "" }; } };
    }
    if (u === "/api/youtube-account/subscription-feed") {
      return {
        ok: true,
        async json() {
          return {
            entries: [
              { id: "vid00000001", channel_key: channels[0].key, type: "videos", title: "Full Video", duration: 600, view_count: 100, published_at: "2026-12-01T08:00:00Z" },
              { id: "vid00000002", channel_key: channels[6].key, type: "shorts", title: "Short Clip", duration: 30, view_count: 200, published_at: "2026-12-01T09:00:00Z" },
            ],
            channels_checked: 7,
            failed_channels: 0,
            failed_channel_keys: [],
            cached: false,
          };
        },
      };
    }
    throw new Error("Unexpected endpoint: " + u);
  });

  harness.elementsById.get("openYoutubeExplore").listeners.get("click")[0]();
  const subsBtn = harness.viewButtons.find((b) => b.dataset.view === "subscriptions");
  subsBtn.onclick();
  await new Promise((r) => setTimeout(r, 30));

  const feedCalls = calls.filter((c) => c.url === "/api/youtube-account/subscription-feed");
  assert.equal(feedCalls.length, 1);
  assert.equal(feedCalls[0].method, "POST");
  const payload = JSON.parse(feedCalls[0].body);
  assert.equal(payload.channel_ids.length, 7);
  assert.equal(calls.some((c) => c.url.includes("/api/media/youtube/channel-uploads")), false);
  assert.equal(harness.gridEl.children.length, 2);
  assert.equal(harness.channelSelect.children[0].text, "구독 모아보기 · 전체 7개 채널");

  // 쇼츠 탭 전환 및 개별 채널 선택 시 추가 네트워크 요청 없이 캐시에서 즉시 렌더
  const shortsTab = harness.tabButtons.find((b) => b.dataset.tab === "shorts");
  shortsTab.onclick();
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(harness.gridEl.children.length, 1);
  assert.equal(calls.filter((c) => c.url === "/api/youtube-account/subscription-feed").length, 1);

  harness.channelSelect.value = channels[6].key;
  harness.channelSelect.onchange();
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(harness.gridEl.children.length, 1);
  assert.equal(calls.filter((c) => c.url === "/api/youtube-account/subscription-feed").length, 1);
});
