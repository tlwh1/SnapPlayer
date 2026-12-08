// 통합 UI 워크스페이스 · 배치 스튜디오 · 다국어(i18n) 회귀 테스트

// ── 병합 섹션: test_review_p1_p2_ui.cjs ──
(() => {
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function makeEl(id = "", tagName = "DIV") {
  const classes = new Set();
  const attrs = new Map();
  const listeners = new Map();
  return {
    id,
    tagName,
    type: "",
    value: "",
    checked: false,
    disabled: false,
    isConnected: true,
    textContent: "",
    title: "",
    src: "",
    readyState: 1,
    currentTime: 0,
    paused: true,
    style: { width: "", setProperty() {}, removeProperty() {} },
    dataset: {},
    children: [],
    options: [],
    add(opt) { this.options.push(opt); },
    listeners,
    classList: {
      add(...names) { names.forEach((n) => classes.add(n)); },
      remove(...names) { names.forEach((n) => classes.delete(n)); },
      toggle(name, force) {
        if (force === undefined) {
          if (classes.has(name)) classes.delete(name);
          else classes.add(name);
        } else if (force) classes.add(name);
        else classes.delete(name);
        return classes.has(name);
      },
      contains(name) { return classes.has(name); },
    },
    contains() { return false; },
    closest() { return null; },
    matches() { return false; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    removeEventListener(ev, fn) {
      const list = listeners.get(ev);
      if (list) listeners.set(ev, list.filter((x) => x !== fn));
    },
    appendChild(child) { this.children.push(child); },
    replaceChildren() { this.children = []; },
    insertBefore() {},
    focus() {},
    blur() {},
    select() {},
    setAttribute(k, v) { attrs.set(String(k), String(v)); },
    removeAttribute(k) { attrs.delete(String(k)); },
    getAttribute(k) { return attrs.get(String(k)) ?? ""; },
    hasAttribute(k) { return attrs.has(String(k)); },
    getBoundingClientRect() { return { width: 800, height: 450, left: 0, top: 0, right: 800, bottom: 450 }; },
    play: async () => {},
    pause() {},
    load() {},
  };
}

function bootApp({ fetchImpl, onDocumentQuerySelector } = {}) {
  const elements = new Map();
  const getEl = (id) => {
    if (!elements.has(id)) {
      const tag = id.endsWith("Btn") ? "BUTTON" : id === "liveVideo" ? "VIDEO" : "DIV";
      elements.set(id, makeEl(id, tag));
    }
    return elements.get(id);
  };
  for (const id of [
    "playerUseSavedState", "playerVideoPath", "playerSourceLang", "playerTranslatorBackend",
    "playerAsrPreset", "playerLlmBaseUrl", "playerLlmModel", "liveVideo", "playerStartBtn",
    "playerWorkActionBtn", "liveStatusPill", "liveStatusText", "liveHeaderTitle",
    "liveStatusMessage", "liveWorkProgressWrap", "liveWorkMetaBox", "liveWorkPercent",
    "liveWorkFill", "bufferFallbackFill", "bufferTimeline", "liveWorkSteps",
    "liveMediaMetaBar", "liveMediaMetaText", "liveTranscriptWrap", "liveCountPill",
    "liveSaveEditsBtn", "liveSaveEditsLabel", "liveSaveEditsError",
    "settingsModal", "modelManagerModal", "savedVideosModal", "appDialogModal",
    "reprocessModal", "lexiconModal", "vocabularyModal",
  ]) {
    getEl(id);
  }
  getEl("settingsModal").classList.add("hidden");
  getEl("modelManagerModal").classList.add("hidden");
  getEl("savedVideosModal").classList.add("hidden");
  getEl("appDialogModal").classList.add("hidden");
  getEl("playerDownloadsModal").classList.add("hidden");
  getEl("reprocessModal").classList.add("hidden");
  getEl("lexiconModal").classList.add("hidden");
  getEl("vocabularyModal").classList.add("hidden");

  const storage = new Map();
  const docListeners = new Map();
  const sandbox = {
    console, setTimeout, clearTimeout,
    setInterval: () => 1, clearInterval() {},
    Math, Date, JSON, Array, Object, String, Number, Boolean, Map, Set, RegExp, Error, Promise,
    URL, URLSearchParams, encodeURIComponent, decodeURIComponent,
    Option: function (text, value) { return { text, value }; },
    performance: { now: () => 1000 },
    navigator: {},
    fetch: fetchImpl || (async () => ({ ok: true, json: async () => ({ ok: true }) })),
    EventSource: function () { return { close() {}, addEventListener() {} }; },
    Intl: { Segmenter: undefined },
    document: {
      getElementById: (id) => getEl(id),
      querySelectorAll: () => [],
      querySelector: onDocumentQuerySelector || (() => null),
      addEventListener: (ev, fn) => {
        if (!docListeners.has(ev)) docListeners.set(ev, []);
        docListeners.get(ev).push(fn);
      },
      createElement: (tag) => makeEl("", tag.toUpperCase()),
      createDocumentFragment: () => makeEl("frag"),
      activeElement: null,
      fullscreenElement: null,
      webkitFullscreenElement: null,
      documentElement: makeEl("html"),
      body: makeEl("body"),
    },
    ResizeObserver: function () { return { observe() {} }; },
    AudioContext: function () {
      return { state: "suspended", createGain: () => ({ gain: { value: 1 }, connect() {} }), destination: {} };
    },
    CustomEvent: function () {},
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    location: { href: "http://localhost/", origin: "http://localhost", pathname: "/", search: "" },
    history: { state: {}, replaceState() {} },
    requestAnimationFrame: () => 0,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  sandbox.window.addEventListener = () => {};
  const ctx = vm.createContext(sandbox);

  const root = path.join(__dirname, "..");
  for (const rel of [
    "ui/player-audio.js",
    "ui/auto-scroll-controller.js",
    "ui/tts-dubber.js",
    "ui/overlay-speaker.js",
    "ui/modules/store.js",
    "ui/modules/core-state.js",
    "ui/modules/youtube-player.js",
    "ui/modules/batch-studio.js",
    "ui/modules/model-manager.js",
    "ui/modules/dict-and-vocab.js",
    "ui/modules/saved-and-cache.js",
    "ui/modules/summary-modal.js",
    "ui/modules/media-session.js",
    "ui/modules/seek-preview.js",
    "ui/modules/player-exports.js",
    "ui/app.js",
  ]) {
    vm.runInContext(fs.readFileSync(path.join(root, rel), "utf8"), ctx, { filename: rel });
  }
  vm.runInContext("window.__testState = state;", ctx);
  return { ctx, state: ctx.__testState, docListeners, getEl };
}

test("flushLiveSegmentEdits serializes in-flight patches, ignores stale response, and preserves failed edits for retry", async () => {
  const pendingResponses = [];
  const { ctx, state } = bootApp({
    fetchImpl: (url, opts) => new Promise((resolve) => {
      pendingResponses.push({ url, body: JSON.parse(opts.body), resolve });
    }),
  });

  state.liveSessionId = "sess-rev-1";
  state.liveSegments = [
    { index: 1, start_sec: 0.5, end_sec: 2.0, source_text: "Hello", translated_text: "초기", tier: "final" },
  ];

  // 편집 A 전송
  state.liveSegments[0].translated_text = "편집 A";
  ctx.queueLiveSegmentPatch(1, { translated_text: "편집 A" }, { immediate: true });
  // 편집 B 연속 전송 (A가 in-flight인 동안 B는 대기 큐에 누적되어 A 종료 직후 전송됨)
  state.liveSegments[0].translated_text = "편집 B";
  ctx.queueLiveSegmentPatch(1, { translated_text: "편집 B" }, { immediate: true });

  assert.equal(pendingResponses.length, 1);
  assert.equal(pendingResponses[0].body.edits[0].translated_text, "편집 A");
  assert.equal(pendingResponses[0].body.edits[0].rev, 1);

  // A 응답 도착 -> B가 자동으로 후속 전송됨
  pendingResponses[0].resolve({
    ok: true,
    json: async () => ({
      ok: true,
      segments: [{ index: 1, source_text: "Hello", translated_text: "편집 A", tier: "final" }],
    }),
  });
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  assert.equal(pendingResponses.length, 2);
  assert.equal(pendingResponses[1].body.edits[0].translated_text, "편집 B");
  assert.equal(pendingResponses[1].body.edits[0].rev, 2);
  // A 응답이 도착했어도 로컬에 이미 더 최신 B(rev=2)가 있었으므로 B를 덮어쓰지 않아야 함
  assert.equal(state.liveSegments[0].translated_text, "편집 B");

  pendingResponses[1].resolve({
    ok: true,
    json: async () => ({
      ok: true,
      segments: [{ index: 1, source_text: "Hello", translated_text: "편집 B", tier: "final" }],
    }),
  });
  await new Promise(setImmediate);
  assert.equal(state.liveSegments[0].translated_text, "편집 B");
  assert.equal(state.liveHasSavedState, true);

  // 편집 C 전송 후 저장 실패(500 / ok:false) 시 재시도 큐에 복구되어야 함
  state.liveSegments[0].translated_text = "편집 C";
  ctx.queueLiveSegmentPatch(1, { translated_text: "편집 C" }, { immediate: true });
  assert.equal(pendingResponses.length, 3);
  pendingResponses[2].resolve({
    ok: false,
    json: async () => ({ ok: false, detail: "DB 쓰기 오류" }),
  });
  await new Promise(setImmediate);
  assert.equal(state.liveHasSavedState, false);
  assert.equal(state.livePendingEdits.get(1)?.translated_text, "편집 C");
  assert.match(state.liveSaveError, /DB 쓰기 오류/);
});

test("failed field patch merges without dropping newer edit on another field, Ctrl+S keeps sync_sidecars false, and stale retranslate is ignored", async () => {
  const sentBodies = [];
  const pendingReqs = [];
  const { ctx, state, docListeners, getEl } = bootApp({
    fetchImpl: (url, opts) => new Promise((resolve) => {
      sentBodies.push({ url, body: JSON.parse(opts.body) });
      pendingReqs.push({ url, resolve });
    }),
  });

  state.mode = "player";
  state.liveSessionId = "sess-field-1";
  state.liveSegments = [
    { index: 1, start_sec: 0.5, end_sec: 2.0, source_text: "Orig", translated_text: "원래 번역", tier: "final" },
  ];

  // 1) source_text 전송 실패 동안 같은 행의 translated_text 편집이 들어오면 두 필드 모두 병합 유지되어야 함
  ctx.queueLiveSegmentPatch(1, { source_text: "Edited Source" }, { immediate: true });
  ctx.queueLiveSegmentPatch(1, { translated_text: "새 번역" }, { immediate: false });
  assert.equal(pendingReqs.length, 1);
  pendingReqs[0].resolve({
    ok: false,
    json: async () => ({ ok: false, detail: "일시 실패" }),
  });
  await new Promise(setImmediate);
  assert.equal(state.livePendingEdits.get(1)?.source_text, "Edited Source");
  assert.equal(state.livePendingEdits.get(1)?.translated_text, "새 번역");

  // 2) Ctrl+S(교정 저장)는 기존 외부 자막을 덮어쓰지 않도록 sync_sidecars: false로 전송되어야 함
  let ctrlSPrevented = false;
  for (const fn of docListeners.get("keydown") || []) {
    fn({
      key: "s",
      code: "KeyS",
      ctrlKey: true,
      metaKey: false,
      altKey: false,
      shiftKey: false,
      preventDefault() { ctrlSPrevented = true; },
      stopPropagation() {},
    });
  }
  assert.equal(ctrlSPrevented, true);
  await new Promise(setImmediate);
  const patchCall = sentBodies.at(-1);
  assert.equal(patchCall.body.sync_sidecars, false);
  assert.equal(patchCall.body.edits[0].source_text, "Edited Source");
  assert.equal(patchCall.body.edits[0].translated_text, "새 번역");
  pendingReqs.at(-1).resolve({
    ok: true,
    json: async () => ({
      ok: true,
      segments: [{ index: 1, source_text: "Edited Source", translated_text: "새 번역", tier: "final" }],
    }),
  });
  await new Promise(setImmediate);

  // 3) 다른 영상(세션 전환) 뒤 도착한 늦은 retranslate 응답은 새 영상의 1번 행을 덮어쓰지 않아야 함
  const rePromise = ctx.retranslateLiveSegments([1]);
  state.liveSessionId = "sess-other-video";
  state.liveSegments = [
    { index: 1, start_sec: 0.5, end_sec: 2.0, source_text: "New Video", translated_text: "새 영상 번역", tier: "final" },
  ];
  pendingReqs.at(-1).resolve({
    ok: true,
    json: async () => ({
      ok: true,
      updated_count: 1,
      segments: [{ index: 1, source_text: "Edited Source", translated_text: "옛 영상 재번역", tier: "final" }],
    }),
  });
  await rePromise;
  assert.equal(state.liveSegments[0].translated_text, "새 영상 번역");
});

test("Space on focused button/checkbox does not toggle video playback, Tab stays trapped in modal, Escape closes topmost only", () => {
  let toggleCalls = 0;
  let focusTarget = null;
  const modalFirstBtn = makeEl("modalFirstBtn", "BUTTON");
  const modalLastBtn = makeEl("modalLastBtn", "BUTTON");
  modalFirstBtn.focus = () => { focusTarget = modalFirstBtn; };
  modalLastBtn.focus = () => { focusTarget = modalLastBtn; };

  const { ctx, state, docListeners, getEl } = bootApp({
    onDocumentQuerySelector: (sel) => {
      if (sel === ".modal-backdrop:not(.hidden)") {
        for (const id of ["modelManagerModal", "settingsModal"]) {
          if (!getEl(id).classList.contains("hidden")) return getEl(id);
        }
      }
      return null;
    },
  });

  state.mode = "player";
  const video = getEl("liveVideo");
  video.setAttribute("src", "/stream.mp4");
  ctx.window.__toggleLivePlayWithBurst = () => { toggleCalls += 1; };

  // 1) '교정 저장' 버튼과 체크박스에 초점을 둔 채 Space 입력 시 재생 전환이 호출되지 않아야 함
  const chk = makeEl("chkTest", "INPUT");
  chk.type = "checkbox";
  for (const focusedCtrl of [getEl("liveSaveEditsBtn"), chk]) {
    ctx.document.activeElement = focusedCtrl;
    let prevented = false;
    for (const fn of docListeners.get("keydown") || []) {
      fn({
        key: " ",
        code: "Space",
        ctrlKey: false,
        metaKey: false,
        altKey: false,
        shiftKey: false,
        preventDefault() { prevented = true; },
        stopPropagation() {},
      });
    }
    assert.equal(toggleCalls, 0);
    assert.equal(prevented, false);
  }

  // 2) 설정 모달을 열고 위에 모델 관리 모달을 연 뒤 Tab 트랩 및 Escape 1회 입력 검증
  const triggerBtn = getEl("tabSettingsBtn");
  let triggerFocused = 0;
  triggerBtn.focus = () => { triggerFocused += 1; };
  ctx.document.activeElement = triggerBtn;

  ctx.openSettingsModal();
  assert.equal(getEl("settingsModal").classList.contains("hidden"), false);

  const modelModal = getEl("modelManagerModal");
  modelModal.contains = (node) => node === modalFirstBtn || node === modalLastBtn;
  modelModal.querySelectorAll = () => [modalFirstBtn, modalLastBtn];
  ctx.openModelManagerModal();
  assert.equal(modelModal.classList.contains("hidden"), false);

  // 마지막 요소에서 Tab -> 첫 요소로 순환
  ctx.document.activeElement = modalLastBtn;
  let tabPrevented = false;
  for (const fn of docListeners.get("keydown") || []) {
    fn({
      key: "Tab",
      code: "Tab",
      ctrlKey: false,
      metaKey: false,
      altKey: false,
      shiftKey: false,
      preventDefault() { tabPrevented = true; },
      stopPropagation() {},
    });
  }
  assert.equal(tabPrevented, true);
  assert.equal(focusTarget, modalFirstBtn);

  // 첫 번째 Escape -> 모델 관리만 닫혀야 함
  for (const fn of docListeners.get("keydown") || []) {
    fn({
      key: "Escape",
      code: "Escape",
      ctrlKey: false,
      metaKey: false,
      altKey: false,
      shiftKey: false,
      preventDefault() {},
      stopPropagation() {},
    });
  }
  assert.equal(modelModal.classList.contains("hidden"), true);
  assert.equal(getEl("settingsModal").classList.contains("hidden"), false);

  // 두 번째 Escape -> 설정 모달 닫히고 호출 버튼으로 포커스 복귀
  for (const fn of docListeners.get("keydown") || []) {
    fn({
      key: "Escape",
      code: "Escape",
      ctrlKey: false,
      metaKey: false,
      altKey: false,
      shiftKey: false,
      preventDefault() {},
      stopPropagation() {},
    });
  }
  assert.equal(getEl("settingsModal").classList.contains("hidden"), true);
  assert.ok(triggerFocused >= 1);
});

test("clipboard YouTube detector makes zero remote requests and strips videoId from notice when remotePreference is off", async () => {
  const file = path.join(__dirname, "..", "ui", "modules", "clipboard-youtube.js");
  const nodes = Object.fromEntries(
    ["panel", "title", "detail", "progress", "thumbnail", "openButton", "dismissButton", "preference", "remotePreference"]
      .map((key) => [key, makeEl(key, "INPUT")])
  );
  const requests = [];
  const notices = [];
  const timers = [];
  let clipText = "";
  const sandbox = {
    URL, AbortController,
    document: { addEventListener() {} },
    setInterval() {},
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout() {},
    fetch: (url) => {
      requests.push(url);
      return Promise.resolve({ ok: true, json: async () => ({ title: "Remote Title" }) });
    },
    addEventListener() {},
    localStorage: { getItem: () => null, setItem() {} },
  };
  sandbox.window = sandbox;
  vm.runInNewContext(fs.readFileSync(file, "utf8"), sandbox);

  const preview = sandbox.SnapPlayerClipboardYouTube.bind({
    ...nodes,
    read: async () => clipText,
    canRead: () => true,
    canShow: () => true,
    currentPath: () => "",
    updateNotice: (notice) => notices.push(notice),
    open: () => {},
  });

  // 기본 상태: remotePreference 체크됨(true) -> 초기에는 메타 준비 전까지 보류하다가 완료 시 1회 표시
  assert.equal(nodes.remotePreference.checked, true);
  await preview.scan();
  clipText = "https://www.youtube.com/watch?v=dQw4w9WgXcQ";
  await preview.scan();
  assert.equal(notices.length, 0);
  while (timers.length) await timers.shift()();
  await new Promise(setImmediate);

  assert.ok(requests.some((u) => u.includes("/api/media/youtube/metadata-preview")));
  assert.equal(notices.at(-1)?.remotePrepare, true);
  assert.equal(notices.at(-1)?.videoId, "dQw4w9WgXcQ");

  // 사용자가 원격 미리보기를 끄면 이후 새 링크부터는 원격 요청·외부 썸네일·videoId 전달을 즉시 차단해야 함
  const reqCountAfterDefault = requests.length;
  nodes.remotePreference.checked = false;
  for (const fn of nodes.remotePreference.listeners.get("change") || []) fn();
  clipText = "https://www.youtube.com/watch?v=abcdefghijk";
  await preview.scan();
  while (timers.length) await timers.shift()();
  await new Promise(setImmediate);

  assert.equal(requests.length, reqCountAfterDefault);
  assert.equal(nodes.thumbnail.getAttribute("src"), "");
  assert.equal(nodes.panel.classList.contains("hidden"), false);
  assert.equal(notices.at(-1)?.remotePrepare, false);
  assert.equal(notices.at(-1)?.videoId, "");
  assert.notEqual(notices.at(-1)?.title, notices.at(-1)?.status);
  assert.match(notices.at(-1)?.status || "", /abcdefghijk/);
});

test("SnapI18n translates empty stage, clipboard rows, and language selects in English, and renderLocalModelOptions selects installed lite E2B model", () => {
  const koLocaleFile = path.join(__dirname, "..", "ui", "locales", "ko.js");
  const enLocaleFile = path.join(__dirname, "..", "ui", "locales", "en.js");
  const i18nFile = path.join(__dirname, "..", "ui", "modules", "i18n.js");
  const sandbox = {
    navigator: { language: "en-US", languages: ["en-US"] },
    document: { documentElement: { lang: "ko" }, querySelectorAll: () => [] },
    localStorage: { getItem: () => null, setItem() {} },
    dispatchEvent() {},
    CustomEvent: function (n, o) { return { name: n, detail: o?.detail }; },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(fs.readFileSync(koLocaleFile, "utf8"), sandbox);
  vm.runInNewContext(fs.readFileSync(enLocaleFile, "utf8"), sandbox);
  vm.runInNewContext(fs.readFileSync(i18nFile, "utf8"), sandbox);
  assert.equal(sandbox.SnapI18n.t("player.empty.title"), "Open a video to get started");
  assert.equal(sandbox.SnapI18n.t("settings.general.ytClipLocal"), "Detect YouTube Links from Clipboard Locally");
  assert.equal(sandbox.SnapI18n.t("lang.autoRec"), "Auto Detect (Recommended)");

  const { ctx, state } = bootApp();
  state.defaultLocalLlmModel = "IndexTeam/Index-Translate-9B-GGUF";
  state.localLlmModel = "IndexTeam/Index-Translate-9B-GGUF";
  state.modelsData = {
    models: [
      { category: "llm", model_id: "IndexTeam/Index-Translate-9B-GGUF", title: "Index 9B", installed: false },
      { category: "llm", model_id: "17slever17/translate-gemma-4-sub-e2b-GGUF", title: "E2B", installed: true },
    ],
  };
  ctx.renderLocalModelOptions();
  assert.equal(state.localLlmModel, "17slever17/translate-gemma-4-sub-e2b-GGUF");
});

test("deleteSavedVideoPaths surfaces warning toast when portable backup unlink reports failed_files", async () => {
  const toasts = [];
  const { ctx } = bootApp({
    fetchImpl: async (url) => {
      if (String(url).includes("/api/system/saved-videos/delete")) {
        return {
          ok: true,
          json: async () => ({
            ok: false,
            deleted_count: 1,
            failed_files: ["D:/Videos/clip.substream.json"],
            items: [],
            stats: null,
          }),
        };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });
  ctx.showAppConfirm = async () => true;
  ctx.renderRecentVideosMenu = () => {};
  ctx.showToast = (title, message, isError) => {
    toasts.push({ title, message, isError: Boolean(isError) });
  };
  await ctx.deleteSavedVideoPaths(["D:/Videos/clip.mp4"], "clip");
  assert.equal(toasts.length, 1);
  assert.equal(toasts[0].isError, true);
  assert.match(toasts[0].message, /clip\.substream\.json/);
});

test("canceling official YouTube modal keeps existing playback session, clipboard preserves ?t=, and hud.tts i18n keys exist", async () => {
  const stopCalls = [];
  let modalOpen = null;
  const { ctx, state, getEl } = bootApp({
    fetchImpl: async (url) => {
      const sUrl = String(url);
      if (sUrl.includes("/api/media/youtube/resolve")) {
        return {
          ok: true,
          json: async () => ({
            video_id: "newVid99999",
            webpage_url: "https://www.youtube.com/watch?v=newVid99999",
            title: "New Video",
            duration_sec: 120,
            hls_url: "",
            formats: [],
            subtitle_info: { has_official: true, official_langs: ["ko"], has_auto: false, auto_target_langs: [] },
            saved_state: { has_saved: false },
          }),
        };
      }
      if (sUrl.includes("/stop")) {
        stopCalls.push(sUrl);
        return { ok: true, json: async () => ({ stopped: true }) };
      }
      return { ok: true, json: async () => ({}) };
    },
  });

  state.liveSessionId = "active-sess-1";
  state.liveVideoPath = "https://www.youtube.com/watch?v=oldVid11111";
  state.liveSegments = [{ index: 1, start_sec: 0, end_sec: 2, source_text: "Old", translated_text: "기존" }];
  getEl("playerVideoPath").value = state.liveVideoPath;
  getEl("liveOverlayEnabled").checked = true;
  getEl("playerYoutubeTrackPolicy").value = "prompt";
  ctx.showAppDialog = () => new Promise((resolve) => { modalOpen = resolve; });

  const loadPromise = ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=newVid99999");
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(stopCalls.length, 0);
  modalOpen(null);
  await loadPromise;

  assert.equal(stopCalls.length, 0);
  assert.equal(state.liveSessionId, "active-sess-1");
  assert.equal(state.liveSegments.length, 1);
  assert.equal(getEl("playerVideoPath").value, "https://www.youtube.com/watch?v=oldVid11111");

  // 클립보드 YouTube 감지 시 ?t=78s 보존 및 영어 i18n 더빙 팝오버 키 검증
  const clipFile = path.join(__dirname, "..", "ui", "modules", "clipboard-youtube.js");
  const clipSandbox = { URL, window: {} };
  vm.runInNewContext(fs.readFileSync(clipFile, "utf8"), clipSandbox);
  const parsed = clipSandbox.window.SnapPlayerClipboardYouTube.findLastYouTubeVideo(
    "https://youtu.be/G16uT6hC2pw?t=78s"
  );
  assert.equal(parsed?.url, "https://www.youtube.com/watch?v=G16uT6hC2pw&t=78s");

  const koLocaleFile = path.join(__dirname, "..", "ui", "locales", "ko.js");
  const enLocaleFile = path.join(__dirname, "..", "ui", "locales", "en.js");
  const i18nFile = path.join(__dirname, "..", "ui", "modules", "i18n.js");
  const i18nSandbox = {
    navigator: { language: "en-US", languages: ["en-US"] },
    document: { documentElement: { lang: "ko" }, querySelectorAll: () => [] },
    localStorage: { getItem: () => null, setItem() {} },
    dispatchEvent() {},
    CustomEvent: function (n, o) { return { name: n, detail: o?.detail }; },
  };
  i18nSandbox.window = i18nSandbox;
  i18nSandbox.globalThis = i18nSandbox;
  vm.runInNewContext(fs.readFileSync(koLocaleFile, "utf8"), i18nSandbox);
  vm.runInNewContext(fs.readFileSync(enLocaleFile, "utf8"), i18nSandbox);
  vm.runInNewContext(fs.readFileSync(i18nFile, "utf8"), i18nSandbox);
  assert.equal(i18nSandbox.SnapI18n.t("hud.tts.voiceSpeed"), "Voice · Speed");
  assert.equal(i18nSandbox.SnapI18n.t("hud.tts.closeLabel"), "Close AI dubbing settings");
});

test("every data-i18n* key in ui/index.html resolves cleanly in ko/en/ja dictionaries, full body has zero unlocalized Hangul, and media-session guards stale audio error listeners", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "ui", "index.html"), "utf8");
  const koLocaleFile = path.join(__dirname, "..", "ui", "locales", "ko.js");
  const enLocaleFile = path.join(__dirname, "..", "ui", "locales", "en.js");
  const jaLocaleFile = path.join(__dirname, "..", "ui", "locales", "ja.js");
  const i18nFile = path.join(__dirname, "..", "ui", "modules", "i18n.js");
  const mediaSessionFile = path.join(__dirname, "..", "ui", "modules", "media-session.js");

  const runI18n = (lang) => {
    const sb = {
      navigator: { language: lang, languages: [lang] },
      document: { documentElement: { lang }, querySelectorAll: () => [] },
      localStorage: { getItem: () => null, setItem() {} },
      dispatchEvent() {},
      CustomEvent: function (n, o) { return { name: n, detail: o?.detail }; },
    };
    sb.window = sb;
    sb.globalThis = sb;
    vm.runInNewContext(fs.readFileSync(koLocaleFile, "utf8"), sb);
    vm.runInNewContext(fs.readFileSync(enLocaleFile, "utf8"), sb);
    vm.runInNewContext(fs.readFileSync(jaLocaleFile, "utf8"), sb);
    vm.runInNewContext(fs.readFileSync(i18nFile, "utf8"), sb);
    return sb.SnapI18n;
  };
  const i18nKo = runI18n("ko-KR");
  const i18nEn = runI18n("en-US");
  const i18nJa = runI18n("ja-JP");

  const attrKeys = new Set();
  for (const m of html.matchAll(/\bdata-i18n(?:-(?:placeholder|title|aria-label))?="([^"]+)"/g)) {
    attrKeys.add(m[1]);
  }
  assert.ok(attrKeys.size >= 100);
  for (const key of attrKeys) {
    assert.notEqual(i18nKo.t(key), key, `missing ko translation for ${key}`);
    assert.notEqual(i18nEn.t(key), key, `missing en translation for ${key}`);
    assert.notEqual(i18nJa.t(key), key, `missing ja translation for ${key}`);
  }
  assert.equal(i18nEn.t("menu.more.label"), "More");
  assert.equal(i18nJa.t("menu.more.label"), "その他");
  assert.equal(i18nEn.t("menu.export.label"), "Export");
  assert.equal(i18nEn.t("quick.registerLabel"), "Tone / Register");
  assert.equal(i18nEn.t("hud.caption.modeBoth"), "Bilingual");
  assert.equal(i18nEn.t("hud.speed.title"), "Playback Speed");

  // ui/index.html 전체 정적 HTML 텍스트 노드 중 동적/숨김/자칭 제외 전 영역에 data-i18n* 누락 한글이 없어야 함
  const bodyStart = html.indexOf("<body");
  assert.ok(bodyStart > 0);
  const bodyHtml = html.slice(bodyStart).replace(/<!--[\s\S]*?-->/g, "");
  const skipDynamicIds = new Set([
    "settingsActiveProfileBadge",
    "settingsPageTitle",
    "pipeSummaryAsr",
    "pipeSummaryTrans",
    "pipeSummaryTts",
    "settingsTtsEngine",
  ]);
  const tagStack = [];
  const leakedHtmlHangul = [];
  for (const tok of bodyHtml.matchAll(/<(\/?)([a-zA-Z0-9-]+)([^>]*)>|([^<]+)/g)) {
    if (tok[2]) {
      const isClose = tok[1] === "/";
      const tag = tok[2].toLowerCase();
      const rawAttrs = tok[3] || "";
      if (isClose) {
        while (tagStack.length) {
          if (tagStack.pop().tag === tag) break;
        }
      } else if (!/\/>$/.test(rawAttrs) && !["input", "br", "hr", "img", "meta", "link"].includes(tag)) {
        const idMatch = rawAttrs.match(/\bid="([^"]+)"/);
        const clsMatch = rawAttrs.match(/\bclass="([^"]+)"/);
        const ariaHidden = /\baria-hidden="true"/.test(rawAttrs);
        const hasI18n = /\bdata-i18n(?:-html)?=/.test(rawAttrs);
        const valueMatch = rawAttrs.match(/\bvalue="([^"]+)"/);
        tagStack.push({
          tag,
          id: idMatch ? idMatch[1] : "",
          cls: clsMatch ? clsMatch[1] : "",
          ariaHidden,
          hasI18n,
          value: valueMatch ? valueMatch[1] : "",
        });
      }
    } else if (tok[4]) {
      const txt = tok[4].trim();
      if (!txt || !/[\uAC00-\uD7A3]/.test(txt)) continue;
      if (tagStack.some((f) => f.tag === "script" || f.tag === "style" || f.ariaHidden || /\bhidden\b|\bsr-only\b/.test(f.cls))) {
        continue;
      }
      if (tagStack.some((f) => skipDynamicIds.has(f.id))) continue;
      const top = tagStack[tagStack.length - 1];
      if (top && top.tag === "option" && top.value === "ko") continue;
      const hasI18n = tagStack.slice(-3).some((f) => f.hasI18n);
      if (!hasI18n) {
        leakedHtmlHangul.push(`${top ? top.id || top.tag : "?"}: ${txt.slice(0, 40)}`);
      }
    }
  }
  assert.deepEqual(leakedHtmlHangul, []);

  // media-session.js: 새 영상 전환 시 이전 영상의 pairedAudio error 리스너가 해제되고 복귀 호출이 발생하지 않아야 함
  const msSandbox = { window: {}, encodeURIComponent };
  vm.runInNewContext(fs.readFileSync(mediaSessionFile, "utf8"), msSandbox);
  const listeners = new Map();
  const pairedAudio = {
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    removeEventListener(ev, fn) {
      if (listeners.has(ev)) listeners.set(ev, listeners.get(ev).filter((x) => x !== fn));
    },
  };
  let fallbackCalls = 0;
  const mockState = { liveLoadToken: 1, liveVideoPath: "https://yt/vidA", ytNativeDubActive: false };
  const ctrl = msSandbox.window.SnapPlayerMediaSession.createController({
    state: mockState,
    el: (id) => (id === "livePairedAudio" ? pairedAudio : id === "liveVideo" ? { play: async () => {} } : null),
    resolvePlayerTargetLangForSource: () => "ko",
    showAppDialog: async () => null,
    attachLiveVideo: () => true,
    attachPairedAudioMeta: () => { fallbackCalls += 1; },
    stopLiveSession: async () => {},
    startLiveSession: async () => {},
    rebuildLiveTranscript: () => {},
    resolveYouTubeMetadata: async () => ({}),
    showYouTubeBootOverlay: () => {},
    hideYouTubeBootOverlay: () => {},
    updateYouTubeBootStage: () => {},
    setLiveStatusBadge: () => {},
    setLiveWorkProgress: () => {},
    syncPlayerWorkAction: () => {},
    syncPlayerPathDisplay: () => {},
    recordRecentTitle: () => {},
    extractYouTubeVideoIdClient: () => "",
    applyYouTubeBootThumbnail: () => {},
    isYouTubeUrl: () => true,
    isMultiSourceOrPlaylistInput: () => false,
    expandPlayerPlaylist: async () => false,
    extractYouTubePlaylistParam: () => "",
    ensureTtsDubber: () => null,
    syncTtsTickTimer: () => {},
    updateLiveSubtitleSourceBar: () => {},
    showToast: () => {},
  });

  ctrl.activateYoutubeNativeDubPlayback("https://yt/vidA", {}, { lang_base: "ko", label: "한국어" }, { skipPlay: true, loadToken: 1 });
  const errHandlerA = listeners.get("error")?.[0];
  assert.equal(typeof errHandlerA, "function");

  mockState.liveLoadToken = 2;
  mockState.liveVideoPath = "https://yt/vidB";
  ctrl.activateYoutubeNativeDubPlayback("https://yt/vidB", {}, { lang_base: "ko", label: "한국어" }, { skipPlay: true, loadToken: 2 });
  assert.equal((listeners.get("error") || []).includes(errHandlerA), false);
  errHandlerA();
  assert.equal(fallbackCalls, 0);
});

test("English UI dynamic sync keeps zero Korean leakage, and media-session handles B cancel & ?t=78s", async () => {
  const koLocaleFile = path.join(__dirname, "..", "ui", "locales", "ko.js");
  const enLocaleFile = path.join(__dirname, "..", "ui", "locales", "en.js");
  const jaLocaleFile = path.join(__dirname, "..", "ui", "locales", "ja.js");
  const i18nFile = path.join(__dirname, "..", "ui", "modules", "i18n.js");
  const mediaSessionFile = path.join(__dirname, "..", "ui", "modules", "media-session.js");

  // 1) English / Japanese UI 상태에서 주요 동적 함수 실행 시 한국어 덮어쓰기 0건 검증
  const { ctx, state, getEl } = bootApp();
  ctx.window.navigator = { language: "en-US", languages: ["en-US"] };
  vm.runInNewContext(fs.readFileSync(koLocaleFile, "utf8"), ctx);
  vm.runInNewContext(fs.readFileSync(enLocaleFile, "utf8"), ctx);
  vm.runInNewContext(fs.readFileSync(jaLocaleFile, "utf8"), ctx);
  vm.runInNewContext(fs.readFileSync(i18nFile, "utf8"), ctx);
  ctx.window.SnapI18n = ctx.SnapI18n;
  ctx.SnapI18n.setUiLang("en");

  ctx.syncSettingsReapplyBar();
  ctx.updatePlayerSettingSummary();
  ctx.syncMinimalHudAndDevDiagnostics();
  ctx.syncSmartOpenButtonUi("smart");
  ctx.updateLiveSubtitleSourceBar({ kind: "", label: "", restoredFromSave: false });
  ctx.syncLiveMediaMetaBar();
  assert.equal(/[\uAC00-\uD7A3]/.test(getEl("settingsDirtyNotice").textContent), false);
  assert.equal(getEl("settingsDirtyNotice").textContent, "All changes are saved automatically.");
  assert.equal(/[\uAC00-\uD7A3]/.test(getEl("playerSettingSummaryText").textContent), false);
  assert.equal(/[\uAC00-\uD7A3]/.test(getEl("liveHudTtsSwitch").textContent), false);
  assert.equal(/[\uAC00-\uD7A3]/.test(getEl("playerSmartOpenLabel").textContent), false);
  assert.equal(/[\uAC00-\uD7A3]/.test(getEl("liveSourceActiveBox").textContent), false);
  assert.equal(/[\uAC00-\uD7A3]/.test(getEl("liveMediaMetaText").textContent), false);

  // 1-2) 사진 1·2·3 회귀 검증: 자막 미리보기, AI 더빙 Voice 옵션, 설치 배지 및 카탈로그 모델 영문 변환
  assert.equal(ctx.SnapI18n.t("settings.appearance.previewTr"), "But most people make mistakes here.");
  ctx.populateTtsVoiceOptions(getEl("liveTtsVoice"), "supertonic", "male");
  ctx.syncSettingsTtsMirrors();
  const maleOpt = (getEl("settingsTtsVoice").children || getEl("liveTtsVoice").children || []).find((o) => o.value === "male");
  if (maleOpt) assert.equal(maleOpt.textContent, "Male");
  const mockBtn = { classList: { toggle() {} }, dataset: { translationProfile: "default_9b" }, querySelector: () => null, appendChild(ch) { this._badge = ch; } };
  ctx._applyInstallBadgeToButton(mockBtn, true, ctx.SnapI18n.localizeModel({ model_id: "IndexTeam/Index-Translate-9B-GGUF", title: "x" }).title);
  assert.equal(mockBtn._badge.textContent, "Installed");
  assert.match(mockBtn.title, /Fast · Default · JA\/EN\/ZH Balanced/);
  ctx._applyInstallBadgeToButton(mockBtn, false, "E2B");
  assert.equal(mockBtn._badge.textContent, "Not Installed");
  assert.equal(
    ctx.SnapI18n.localizeModel({ model_id: "IndexTeam/Index-Translate-9B-GGUF", title: "raw" }).title,
    "Index-Translate 9B GGUF (Fast · Default · JA/EN/ZH Balanced)"
  );

  // 1-3) dev-reload / 토스트 / 다이얼로그 영문 변환 검증 (코드 갱신 확인됨 포함)
  const devVerdict = ctx.window.__snapVerifyDevReloadPayload(
    {
      message: "화면 코드를 새로 불러와 UI 변경을 적용했습니다.",
      uiChanged: true,
      serverChanged: false,
      launcherChanged: false,
      nextUiRev: "437e75ab",
      nextServerRev: "e980a2cd",
    },
    { pid: 37056, ui_rev: "437e75ab", server_rev: "e980a2cd", server_restart_needed: false }
  );
  assert.equal(devVerdict.title, "Code Update Confirmed");
  assert.equal(/[\uAC00-\uD7A3]/.test(devVerdict.body), false);
  assert.match(devVerdict.body, /UI 437e75 · Server e980a2 · PID 37056/);
  const noChangeVerdict = ctx.window.__snapVerifyDevReloadPayload(
    {
      message: "변경된 파일이 없어 현재 화면만 초기화했습니다.",
      uiChanged: false,
      serverChanged: false,
      launcherChanged: false,
      nextUiRev: "437e75ab",
      nextServerRev: "e980a2cd",
    },
    { pid: 37056, ui_rev: "437e75ab", server_rev: "e980a2cd", server_restart_needed: false }
  );
  assert.equal(noChangeVerdict.title, "Code Update Confirmed");
  assert.equal(/[\uAC00-\uD7A3]/.test(noChangeVerdict.body), false);
  assert.match(noChangeVerdict.body, /No changed files detected; refreshed current view\./);
  assert.equal(ctx.SnapI18n.tr("dialog.ok", "확인"), "OK");
  assert.equal(ctx.SnapI18n.tr("toast.resetSettingsTitle", "플레이어 설정 초기화"), "Player Settings Reset");
  assert.equal(ctx.SnapI18n.tr("mod.sumCopyTitle", "요약 복사 완료"), "Summary Copied");

  // 1-4) Japanese UI 전환 후 주요 동적 동기화 · dev-reload 한국어 누수 0건 검증
  ctx.SnapI18n.setUiLang("ja");
  ctx.syncSettingsReapplyBar();
  ctx.updatePlayerSettingSummary();
  ctx.syncMinimalHudAndDevDiagnostics();
  ctx.syncSmartOpenButtonUi("smart");
  ctx.updateLiveSubtitleSourceBar({ kind: "", label: "", restoredFromSave: false });
  ctx.syncLiveMediaMetaBar();
  for (const id of [
    "settingsDirtyNotice",
    "playerSettingSummaryText",
    "liveHudTtsSwitch",
    "playerSmartOpenLabel",
    "liveSourceActiveBox",
    "liveMediaMetaText",
  ]) {
    assert.equal(/[\uAC00-\uD7A3]/.test(getEl(id).textContent), false, `Japanese UI leaked Hangul in ${id}`);
  }
  assert.equal(getEl("settingsDirtyNotice").textContent, "すべての変更は自動的に保存されます。");
  assert.equal(ctx.SnapI18n.t("settings.appearance.previewTr"), "でも、ほとんどの方はここでよくミスをしてしまいます。");
  const jaNoChange = ctx.window.__snapVerifyDevReloadPayload(
    {
      message: "변경된 파일이 없어 현재 화면만 초기화했습니다.",
      uiChanged: false,
      serverChanged: false,
      launcherChanged: false,
      nextUiRev: "437e75ab",
      nextServerRev: "e980a2cd",
    },
    { pid: 37056, ui_rev: "437e75ab", server_rev: "e980a2cd", server_restart_needed: false }
  );
  assert.equal(jaNoChange.title, "コード更新を確認");
  assert.equal(/[\uAC00-\uD7A3]/.test(jaNoChange.body), false);
  assert.match(jaNoChange.body, /変更ファイルがないため現在の画面のみリフレッシュしました。/);

  // 2) YouTube ?t=78s 정규화 후에도 initialStartSec: 78 전달 + B 모달 취소 시 A 원음 복구 유지
  const sessionCalls = [];
  let modalOpen = null;
  const listeners = new Map();
  const pairedAudioEl = {
    src: "",
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    removeEventListener(ev, fn) {
      if (listeners.has(ev)) listeners.set(ev, listeners.get(ev).filter((x) => x !== fn));
    },
  };
  let fallbackCalls = 0;
  const msSb = { URL, URLSearchParams, window: {} };
  vm.runInNewContext(fs.readFileSync(mediaSessionFile, "utf8"), msSb);
  const msState = { liveLoadToken: 1, livePlaybackToken: 0, liveVideoPath: "", ytNativeDubActive: false };
  const msCtrl = msSb.window.SnapPlayerMediaSession.createController({
    state: msState,
    el: (id) => {
      if (id === "livePairedAudio") return pairedAudioEl;
      if (id === "liveVideo") return { play: async () => {}, currentTime: 0 };
      if (id === "playerVideoPath") return { value: "" };
      if (id === "liveOverlayEnabled") return { checked: true };
      if (id === "liveTtsEnabled") return { checked: false };
      if (id === "playerYoutubeTrackPolicy") return { value: "prompt" };
      if (id === "liveStatusMessage") return { textContent: "" };
      return null;
    },
    resolvePlayerTargetLangForSource: () => "ko",
    showAppDialog: () => new Promise((res) => { modalOpen = res; }),
    attachLiveVideo: () => true,
    attachPairedAudioMeta: () => { fallbackCalls += 1; },
    stopLiveSession: async () => {},
    startLiveSession: async (opts) => { sessionCalls.push(opts); },
    rebuildLiveTranscript: () => {},
    resolveYouTubeMetadata: async (u) => ({
      video_id: "vid78s",
      webpage_url: "https://www.youtube.com/watch?v=vid78s",
      title: "Timestamp Video",
      subtitle_info: u.includes("vid78s")
        ? { has_official: false, official_langs: [], has_auto: false, auto_target_langs: [] }
        : { has_official: true, official_langs: ["ko"], has_auto: false, auto_target_langs: [] },
      audio_tracks: u.includes("vid78s") ? [] : [{ lang_base: "ko", label: "한국어", is_dubbed: true }],
      saved_state: { has_saved: false },
    }),
    showYouTubeBootOverlay: () => {},
    hideYouTubeBootOverlay: () => {},
    updateYouTubeBootStage: () => {},
    setLiveStatusBadge: () => {},
    setLiveWorkProgress: () => {},
    syncPlayerWorkAction: () => {},
    syncPlayerPathDisplay: () => {},
    recordRecentTitle: () => {},
    extractYouTubeVideoIdClient: () => "",
    applyYouTubeBootThumbnail: () => {},
    isYouTubeUrl: () => true,
    isMultiSourceOrPlaylistInput: () => false,
    expandPlayerPlaylist: async () => false,
    extractYouTubePlaylistParam: () => "",
    ensureTtsDubber: () => null,
    syncTtsTickTimer: () => {},
    updateLiveSubtitleSourceBar: () => {},
    showToast: () => {},
  });

  await msCtrl.loadAndStartLiveVideo("https://youtu.be/vid78s?t=78s");
  assert.equal(sessionCalls.at(-1)?.initialStartSec, 78);
  assert.equal(msCtrl.parseYouTubeStartSec("https://youtu.be/abc?t=1m18s"), 78);

  // A 영상 공식 더빙 재생 시작 후 B 영상 모달 열었다가 취소해도 A 원음 복구가 동작해야 함
  msState.liveVideoPath = "https://www.youtube.com/watch?v=vidA";
  msCtrl.activateYoutubeNativeDubPlayback("https://www.youtube.com/watch?v=vidA", {}, { lang_base: "ko", label: "한국어" }, { skipPlay: true });
  const loadB = msCtrl.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidB_modal");
  await new Promise((r) => setTimeout(r, 15));
  modalOpen(null);
  await loadB;
  assert.equal(msState.liveVideoPath, "https://www.youtube.com/watch?v=vidA");
  listeners.get("error")[0]();
  assert.equal(fallbackCalls, 1);
});
})();

// ── 병합 섹션: test_batch_studio_mode.cjs ──
(() => {
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function createStubElement(id, extra = {}) {
  const classes = new Set(extra.classes || []);
  const listeners = {};
  return {
    id,
    value: extra.value ?? "",
    checked: Boolean(extra.checked),
    disabled: false,
    textContent: extra.textContent ?? "",
    dataset: extra.dataset || {},
    attrs: {},
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      toggle: (c, force) => {
        if (force === undefined) {
          if (classes.has(c)) classes.delete(c);
          else classes.add(c);
        } else if (force) classes.add(c);
        else classes.delete(c);
      },
      contains: (c) => classes.has(c),
    },
    setAttribute(k, v) {
      this.attrs[k] = String(v);
    },
    addEventListener(type, fn) {
      (listeners[type] ||= []).push(fn);
    },
    dispatchEvent(type) {
      for (const fn of listeners[type] || []) fn({ target: this });
    },
  };
}

function loadBatchStudioHarness() {
  const elems = {
    batchPreferHardsubOcr: createStubElement("batchPreferHardsubOcr", { checked: false }),
    batchPreferSubtitles: createStubElement("batchPreferSubtitles", { checked: false }),
    batchHardsubBandRow: createStubElement("batchHardsubBandRow", { classes: ["hidden"] }),
    batchHardsubBand: createStubElement("batchHardsubBand", { value: "bottom_line" }),
    batchLangPresetGroup: createStubElement("batchLangPresetGroup"),
    batchAsrPresetField: createStubElement("batchAsrPresetField"),
    presetDesc: createStubElement("presetDesc"),
    batchAsrBackendField: createStubElement("batchAsrBackendField"),
    batchKoreanTargetField: createStubElement("batchKoreanTargetField"),
    batchAsrAdvancedToggles: createStubElement("batchAsrAdvancedToggles"),
    batchLangAsrRow: createStubElement("batchLangAsrRow", { classes: ["two-col"] }),
    sourceLangLabel: createStubElement("sourceLangLabel", { textContent: "원본 음성 언어" }),
    startBtn: createStubElement("startBtn", { textContent: "자막 생성 시작" }),
    startRawExtractBtn: createStubElement("startRawExtractBtn"),
    cancelBtn: createStubElement("cancelBtn"),
    translatorBackend: createStubElement("translatorBackend", { value: "llm_local" }),
    llmModel: createStubElement("llmModel", { value: "" }),
    llmBaseUrl: createStubElement("llmBaseUrl", { value: "" }),
    llmApiKey: createStubElement("llmApiKey", { value: "" }),
    sourceLang: createStubElement("sourceLang", { value: "ja" }),
    batchKoreanTargetLang: createStubElement("batchKoreanTargetLang", { value: "ko" }),
    saveNextToVideo: createStubElement("saveNextToVideo", { checked: true }),
    asrBackend: createStubElement("asrBackend", { value: "faster_whisper" }),
    asrPreset: createStubElement("asrPreset", { value: "accurate_v3" }),
    bilingualCheck: createStubElement("bilingualCheck", { checked: true }),
    batchShowSpeakerCheck: createStubElement("batchShowSpeakerCheck", { checked: false }),
    applyAudioFilter: createStubElement("applyAudioFilter", { checked: true }),
    hallucinationFilter: createStubElement("hallucinationFilter", { checked: true }),
    startSec: createStubElement("startSec", { value: "" }),
    durationSec: createStubElement("durationSec", { value: "" }),
    batchGlossary: createStubElement("batchGlossary", { value: "" }),
    batchAutoGlossary: createStubElement("batchAutoGlossary", { checked: true }),
    batchReflectionPass: createStubElement("batchReflectionPass", { checked: true }),
    batchSelectiveReflection: createStubElement("batchSelectiveReflection", { checked: true }),
    muxVideoCheck: createStubElement("muxVideoCheck", { checked: false }),
    muxContainerSelect: createStubElement("muxContainerSelect", { value: "auto" }),
  };
  const modeBtns = ["asr", "sidecar", "hardsub_ocr"].map((m) =>
    createStubElement(`mode_${m}`, {
      dataset: { batchSourceMode: m },
      classes: m === "asr" ? ["batch-source-mode-btn", "is-active"] : ["batch-source-mode-btn"],
    })
  );

  const code = fs.readFileSync(
    path.resolve(__dirname, "..", "ui", "modules", "batch-studio.js"),
    "utf8"
  );
  const ctx = {
    window: {},
    document: {
      querySelectorAll: (sel) =>
        sel.includes("batch-source-mode-btn") ? modeBtns : [],
    },
    el: (id) => elems[id] || null,
    state: { localLlmModel: "gemma-3-12b", presets: {} },
    savePlayerSettings: () => {},
    updatePlayerSettingSummary: () => {},
    syncLangProfileButtons: () => {},
    syncTranslationProfileButtons: () => {},
    renderBatchQueueUI: () => {},
    setTimeout,
    clearTimeout,
  };
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  return { ctx, elems, modeBtns };
}

test("setBatchSourceMode toggles hardsub OCR UI and hides ASR-only sections", () => {
  const { ctx, elems, modeBtns } = loadBatchStudioHarness();
  assert.equal(ctx.getBatchSourceMode(), "asr");

  ctx.setBatchSourceMode("hardsub_ocr");
  assert.equal(elems.batchPreferHardsubOcr.checked, true);
  assert.equal(elems.batchPreferSubtitles.checked, false);
  assert.equal(elems.batchHardsubBandRow.classList.contains("hidden"), false);
  assert.equal(elems.batchLangPresetGroup.classList.contains("hidden"), true);
  assert.equal(elems.batchAsrPresetField.classList.contains("hidden"), true);
  assert.equal(elems.batchAsrBackendField.classList.contains("hidden"), true);
  assert.equal(elems.batchAsrAdvancedToggles.classList.contains("hidden"), true);
  assert.equal(elems.startBtn.textContent, "하드섭 OCR · 번역 시작");
  assert.equal(modeBtns[2].classList.contains("is-active"), true);

  ctx.setBatchSourceMode("asr");
  assert.equal(elems.batchPreferHardsubOcr.checked, false);
  assert.equal(elems.batchHardsubBandRow.classList.contains("hidden"), true);
  assert.equal(elems.batchLangPresetGroup.classList.contains("hidden"), false);
  assert.equal(elems.startBtn.textContent, "자막 생성 시작");
});

test("buildBatchJobPayload supports forcePassthrough without mutating translatorBackend", () => {
  const { ctx, elems } = loadBatchStudioHarness();
  ctx.setBatchSourceMode("hardsub_ocr");
  const rawPayload = ctx.buildBatchJobPayload("demo.mp4", ["smi"], { forcePassthrough: true });
  assert.equal(rawPayload.translator_backend, "passthrough");
  assert.equal(rawPayload.prefer_hardsub_ocr, true);
  assert.equal(rawPayload.hardsub_band, "bottom_line");
  assert.equal(rawPayload.bilingual, false);
  assert.equal(rawPayload.auto_glossary, false);
  assert.equal(rawPayload.selective_reflection, false);
  assert.equal(elems.translatorBackend.value, "llm_local");

  const normalPayload = ctx.buildBatchJobPayload("demo.mp4", ["smi"], { forcePassthrough: false });
  assert.equal(normalPayload.auto_glossary, true);
  assert.equal(normalPayload.selective_reflection, true);
  assert.equal(normalPayload.enable_speaker_diarization, true);
  assert.equal(normalPayload.speaker_diarization_mode, "gender_fixed");
  assert.equal(normalPayload.include_speaker_labels, false);

  elems.batchShowSpeakerCheck.checked = true;
  const withSpeakerPayload = ctx.buildBatchJobPayload("demo.mp4", ["smi"], { forcePassthrough: false });
  assert.equal(withSpeakerPayload.include_speaker_labels, true);
});

test("resolveOrUploadDroppedFiles resolves direct local path without uploading and blocks unconfirmed upload on localhost", async () => {
  const code = fs.readFileSync(
    path.resolve(__dirname, "..", "ui", "modules", "batch-studio.js"),
    "utf8"
  );
  const fetchCalls = [];
  let confirmCalls = 0;
  let uploadAttempted = false;
  class FakeXmlHttpRequest {
    open(_method, url) {
      if (String(url).includes("/api/media/upload")) uploadAttempted = true;
    }
    send() {}
  }
  const fakeWindow = {
    location: { hostname: "127.0.0.1" },
    crypto: {
      subtle: {
        digest: async () => new Uint8Array(32).buffer,
      },
    },
  };
  const ctx = {
    window: fakeWindow,
    document: { querySelectorAll: () => [] },
    el: () => null,
    state: { recentServerItems: [] },
    XMLHttpRequest: FakeXmlHttpRequest,
    FormData: class { append() {} },
    fetch: async (url, init) => {
      fetchCalls.push({ url, init });
      const body = JSON.parse(init.body);
      const name = body.items[0].filename;
      if (name === "DLDSS-517.mp4") {
        return {
          ok: true,
          json: async () => ({
            results: [{ found: true, path: "E:\\토렌트\\2D\\DLDSS-517.mp4", filename: "DLDSS-517.mp4" }],
          }),
        };
      }
      return { ok: true, json: async () => ({ results: [{ found: false, path: "", filename: name }] }) };
    },
    showAppConfirm: async () => {
      confirmCalls += 1;
      return false;
    },
    showToast: () => {},
    setTimeout,
    clearTimeout,
  };
  vm.createContext(ctx);
  vm.runInContext(code, ctx);

  const mkFakeFile = (name, size) => ({
    name,
    size,
    slice: () => ({ arrayBuffer: async () => new Uint8Array(16).buffer }),
  });
  const statusEl = { textContent: "" };

  // 1) 원본 경로 탐색 성공 시 업로드 없이 즉시 원본 경로 반환
  const hitRes = await ctx.resolveOrUploadDroppedFiles([mkFakeFile("DLDSS-517.mp4", 7173269771)], null, statusEl);
  assert.equal(hitRes.length, 1);
  assert.equal(hitRes[0].path, "E:\\토렌트\\2D\\DLDSS-517.mp4");
  assert.equal(hitRes[0].direct, true);
  assert.equal(uploadAttempted, false);

  // 2) localhost에서 원본 경로 미확인 + 대용량 파일 -> 확인 거부 시 임시 업로드 차단
  const missRes = await ctx.resolveOrUploadDroppedFiles([mkFakeFile("MISSING-999.mp4", 500 * 1024 * 1024)], null, statusEl);
  assert.equal(missRes.length, 0);
  assert.equal(confirmCalls, 1);
  assert.equal(uploadAttempted, false);
  assert.match(statusEl.textContent, /임시 업로드를 건너뛰었습니다/);
});
})();

// ── 병합 섹션: test_i18n.cjs ──
(() => {
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function loadI18nHarness(navLang = "ko-KR", { includeSelect = false } = {}) {
  const storage = new Map();
  const events = [];
  const sampleNode = {
    dataset: { i18n: "settings.tab.general" },
    textContent: "일반",
  };
  const localeSelectOptions = [];
  const localeSelectNode = {
    value: "auto",
    querySelectorAll: () => localeSelectOptions,
    replaceChildren(...opts) {
      localeSelectOptions.splice(0, localeSelectOptions.length, ...opts);
    },
  };
  const docEl = { lang: "ko" };
  const window = {
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    addEventListener: () => {},
    dispatchEvent: (evt) => events.push(evt),
  };
  const document = {
    documentElement: docEl,
    createElement: (tag) => ({ tagName: tag.toUpperCase(), dataset: {}, value: "", textContent: "" }),
    querySelectorAll: (sel) => {
      if (sel === "[data-i18n]") return [sampleNode];
      if (includeSelect && sel === "[data-i18n-locale-select]") return [localeSelectNode];
      return [];
    },
  };
  const sandbox = {
    window,
    document,
    navigator: { language: navLang, languages: [navLang] },
    CustomEvent: function CustomEvent(type, init) {
      return { type, detail: init?.detail };
    },
  };
  sandbox.globalThis = sandbox;
  const localesDir = path.join(__dirname, "..", "ui", "locales");
  const localeFiles = fs
    .readdirSync(localesDir)
    .filter((f) => f.endsWith(".js"))
    .sort((a, b) => {
      const order = { "ko.js": 0, "en.js": 1 };
      return (order[a] ?? 9) - (order[b] ?? 9) || a.localeCompare(b);
    });
  for (const fname of localeFiles) {
    const code = fs.readFileSync(path.join(localesDir, fname), "utf8");
    vm.runInNewContext(code, sandbox, { filename: fname });
  }
  {
    const code = fs.readFileSync(path.join(__dirname, "..", "ui", "modules", "i18n.js"), "utf8");
    vm.runInNewContext(code, sandbox, { filename: "i18n.js" });
  }
  return { i18n: window.SnapI18n, docEl, sampleNode, localeSelectNode, localeSelectOptions, events };
}

test("SnapI18n resolves system auto language across ko, en, ja, and falls back to en on unregistered locales", () => {
  const ko = loadI18nHarness("ko-KR");
  assert.equal(ko.i18n.getUiLangPreference(), "auto");
  assert.equal(ko.i18n.getUiLang(), "ko");
  assert.equal(ko.i18n.getDefaultOutputLang(), "ko");
  assert.equal(ko.i18n.getPreferredYoutubeTitleLang(), "ko");
  assert.equal(ko.i18n.getDateLocale(), "ko-KR");

  const en = loadI18nHarness("en-US");
  assert.equal(en.i18n.getUiLang(), "en");
  assert.equal(en.i18n.getDefaultOutputLang(), "en");
  assert.equal(en.i18n.getPreferredYoutubeTitleLang(), "en");
  assert.equal(en.i18n.getDateLocale(), "en-US");

  const fr = loadI18nHarness("fr-FR");
  assert.equal(fr.i18n.getUiLang(), "en");
  assert.equal(fr.i18n.getDefaultOutputLang(), "en");

  const ja = loadI18nHarness("ja-JP");
  assert.equal(ja.i18n.getUiLang(), "ja");
  assert.equal(ja.i18n.resolveSystemOutputLang(), "ja");
  assert.equal(ja.i18n.getDefaultOutputLang(), "ja");
  assert.equal(ja.i18n.getDateLocale(), "ja-JP");

  const zh = loadI18nHarness("zh-TW");
  assert.equal(zh.i18n.getUiLang(), "en");
  assert.equal(zh.i18n.resolveSystemOutputLang(), "zh");
  assert.equal(zh.i18n.getDefaultOutputLang(), "zh");
  assert.equal(ko.i18n.t("lang.systemAuto"), "시스템 언어 (자동)");
  assert.equal(en.i18n.t("lang.systemAuto"), "System Language (Auto)");
  assert.equal(ja.i18n.t("lang.systemAuto"), "システム言語 (自動)");
});

test("SnapI18n switches UI language, applies DOM translations, and toggles YouTube title mode", () => {
  const h = loadI18nHarness("ko-KR");
  h.i18n.setUiLang("en");
  assert.equal(h.docEl.lang, "en");
  assert.equal(h.sampleNode.textContent, "General");
  assert.equal(h.i18n.t("yt.explore.viewsLabel", { count: "1.2K" }), "1.2K views");
  assert.equal(h.events.length, 1);
  assert.equal(h.events[0].detail.uiLang, "en");

  h.i18n.setYoutubeTitleMode("original");
  assert.equal(h.i18n.getPreferredYoutubeTitleLang(), "");
  h.i18n.setYoutubeTitleMode("localized");
  assert.equal(h.i18n.getPreferredYoutubeTitleLang(), "en");
  assert.equal(h.i18n.t("about.missionTitle"), "What SnapPlayer Aims For");
  assert.equal(h.i18n.t("about.rev.latest"), "Up to date");
});

test("all registered locale packs maintain 100% key parity, HTML script loading, and dynamic extensibility", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "ui", "index.html"), "utf8");
  const localesDir = path.join(__dirname, "..", "ui", "locales");
  const localeFiles = fs.readdirSync(localesDir).filter((f) => f.endsWith(".js")).sort();
  assert.ok(localeFiles.includes("ko.js") && localeFiles.includes("en.js") && localeFiles.includes("ja.js"));

  const koPack = require("../ui/locales/ko.js");
  const koKeys = Object.keys(koPack.messages).sort();
  const varRe = /\{[a-zA-Z0-9_]+\}/g;
  const autonymKeys = new Set([
    "settings.lang.uiAuto",
    "settings.lang.uiKo",
    "settings.subtitles.glossaryPlaceholder",
  ]);

  for (const fname of localeFiles) {
    const code = fname.replace(/\.js$/, "");
    assert.match(html, new RegExp(`/static/locales/${code}\\.js\\?`), `ui/index.html must load ${fname}`);
    const pack = require(path.join(localesDir, fname));
    assert.equal(pack.code, code);
    assert.ok(pack.dateLocale, `Missing dateLocale in ${fname}`);
    assert.deepEqual(Object.keys(pack.messages).sort(), koKeys, `${fname} must have identical keys to ko.js`);
    for (const k of koKeys) {
      const val = String(pack.messages[k] || "");
      assert.ok(val.trim().length > 0, `Empty translation in ${fname} for key ${k}`);
      const koVars = (koPack.messages[k].match(varRe) || []).slice().sort();
      const locVars = (val.match(varRe) || []).slice().sort();
      assert.deepEqual(locVars, koVars, `Placeholder mismatch in ${fname} key ${k}`);
      if (code !== "ko" && !autonymKeys.has(k)) {
        assert.equal(/[\uAC00-\uD7A3]/.test(val), false, `Untranslated Hangul in ${fname} key ${k}: ${val}`);
      }
    }
  }

  const h = loadI18nHarness("es-ES", { includeSelect: true });
  assert.equal(h.i18n.registerLocale("es", {
    nativeName: "Español (Spanish)",
    shortName: "Español",
    outputDefault: "es",
    dateLocale: "es-ES",
    messages: {
      "settings.title": "Preferencias",
    },
  }), true);
  assert.equal(h.i18n.getUiLang(), "es");
  assert.equal(h.i18n.getDateLocale(), "es-ES");
  assert.equal(h.i18n.t("settings.title"), "Preferencias");
  // 미번역 키는 한국어가 아닌 영어(en)로 우선 폴백되어야 함
  assert.equal(h.i18n.t("menu.more.label"), "More");

  h.i18n.apply();
  assert.deepEqual(
    h.localeSelectOptions.map((o) => o.value),
    ["auto", "ko", "en", "ja", "es"]
  );
  assert.equal(h.localeSelectOptions[3].textContent, "日本語 (Japanese)");
  assert.equal(h.localeSelectOptions[4].textContent, "Español (Spanish)");
});
})();
