const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function makeMockElement(id = "") {
  const classes = new Set();
  const attrs = new Map();
  const childrenBySelector = new Map();
  const listeners = new Map();
  const elem = {
    id,
    listeners,
    value: "",
    checked: false,
    disabled: false,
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
    classList: {
      add(...names) { names.forEach((n) => classes.add(n)); },
      remove(...names) { names.forEach((n) => classes.delete(n)); },
      toggle(name, force) {
        if (force === undefined) {
          if (classes.has(name)) classes.delete(name);
          else classes.add(name);
        } else if (force) {
          classes.add(name);
        } else {
          classes.delete(name);
        }
        return classes.has(name);
      },
      contains(name) { return classes.has(name); },
    },
    _classes: classes,
    set _innerHTML(v) { this.__html = v; },
    get innerHTML() { return this.__html || ""; },
    set innerHTML(val) {
      this.__html = String(val || "");
      childrenBySelector.clear();
      this.children = [];
      if (id === "liveTranscriptWrap" && this.__html.includes("live-waiting-card")) {
        const card = makeMockElement("liveWaitingCard");
        const elapsedEl = makeMockElement("liveWaitingElapsed");
        const msgEl = makeMockElement("liveWaitingMsg");
        const fillEl = makeMockElement("liveWaitingFill");
        const stepsEl = makeMockElement("liveWaitingSteps");
        const stepNodes = ["extract", "asr", "translate"].map((step) => {
          const n = makeMockElement(`step-${step}`);
          n.dataset.step = step;
          return n;
        });
        stepsEl.querySelectorAll = () => stepNodes;
        card.querySelector = (sel) => {
          if (sel === ".live-waiting-elapsed") return elapsedEl;
          if (sel === ".live-waiting-msg") return msgEl;
          if (sel === ".live-waiting-fill") return fillEl;
          if (sel === ".live-waiting-steps") return stepsEl;
          return null;
        };
        card.querySelectorAll = () => [];
        childrenBySelector.set(".live-waiting-card", card);
      } else if (id === "liveTranscriptWrap" && this.__html.includes("empty-transcript")) {
        childrenBySelector.set(".empty-transcript", makeMockElement("emptyTranscript"));
      }
    },
    querySelector(sel) { return childrenBySelector.get(sel) || null; },
    querySelectorAll() { return []; },
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    removeEventListener(ev, fn) {
      const list = listeners.get(ev);
      if (list) listeners.set(ev, list.filter((x) => x !== fn));
    },
    click() {
      for (const fn of [...(listeners.get("click") || [])]) {
        fn({ target: this, currentTarget: this, preventDefault() {}, stopPropagation() {} });
      }
    },
    appendChild(child) { this.children.push(child); },
    replaceChildren(...nodes) {
      this.children = nodes.flatMap((node) => node.id === "fragment" ? node.children : [node]);
    },
    insertBefore() {},
    focus() {},
    blur() {},
    select() {},
    setAttribute(k, v) { attrs.set(String(k), String(v)); },
    removeAttribute(k) { attrs.delete(String(k)); },
    getAttribute(k) { return attrs.get(String(k)) ?? ""; },
    hasAttribute(k) { return attrs.has(String(k)); },
    getBoundingClientRect() { return { width: 800, height: 450, left: 0, top: 0, right: 800, bottom: 450 }; },
    closest() { return null; },
    matches() { return false; },
    play: async () => {},
    pause() {},
    load() {},
  };
  return elem;
}

function bootUiRuntime({ fetchImpl } = {}) {
  const elements = new Map();
  const getOrCreateEl = (id) => {
    if (!elements.has(id)) elements.set(id, makeMockElement(id));
    return elements.get(id);
  };
  for (const presetId of [
    "playerUseSavedState",
    "playerVideoPath",
    "playerSourceLang",
    "playerTranslatorBackend",
    "playerAsrPreset",
    "playerLlmBaseUrl",
    "playerLlmModel",
    "liveVideo",
    "playerStartBtn",
    "playerWorkActionBtn",
    "liveStatusPill",
    "liveStatusText",
    "liveHeaderTitle",
    "liveStatusMessage",
    "liveWorkProgressWrap",
    "liveWorkMetaBox",
    "liveWorkPercent",
    "liveWorkFill",
    "bufferTimeline",
    "liveWorkSteps",
    "liveMediaMetaBar",
    "liveMediaMetaText",
    "liveTranscriptWrap",
    "liveCountPill",
  ]) {
    getOrCreateEl(presetId);
  }
  getOrCreateEl("playerUseSavedState").checked = true;
  getOrCreateEl("playerSourceLang").value = "auto";
  getOrCreateEl("playerTranslatorBackend").value = "llm_local";
  getOrCreateEl("playerAsrPreset").value = "accurate_v3";
  getOrCreateEl("playerDownloadsModal").classList.add("hidden");

  let nowMs = 1000;
  const timers = new Set();
  const docListeners = new Map();
  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    setInterval(fn) {
      const id = timers.size + 1;
      timers.add(id);
      return id;
    },
    clearInterval(id) {
      timers.delete(id);
    },
    Math,
    Date,
    JSON,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Map,
    Set,
    RegExp,
    Error,
    Promise,
    URL,
    URLSearchParams,
    Option: function (text, value) { return { text, value }; },
    encodeURIComponent,
    decodeURIComponent,
    performance: {
      now: () => nowMs,
      setNow(v) { nowMs = v; },
    },
    navigator: {},
    fetch: fetchImpl || (async () => ({ ok: true, json: async () => ({}) })),
    EventSource: function () {
      return { close() {}, addEventListener() {} };
    },
    Intl: { Segmenter: undefined },
    document: {
      getElementById: (id) => getOrCreateEl(id),
      querySelectorAll: () => [],
      querySelector: () => null,
      addEventListener: (ev, fn) => {
        if (!docListeners.has(ev)) docListeners.set(ev, []);
        docListeners.get(ev).push(fn);
      },
      removeEventListener: (ev, fn) => {
        const list = docListeners.get(ev);
        if (list) docListeners.set(ev, list.filter((x) => x !== fn));
      },
      createElement: (tag) => makeMockElement(tag),
      createDocumentFragment: () => makeMockElement("fragment"),
      activeElement: null,
      fullscreenElement: null,
      webkitFullscreenElement: null,
      documentElement: makeMockElement("html"),
      body: makeMockElement("body"),
    },
    ResizeObserver: function () { return { observe() {} }; },
    AudioContext: function () {
      return {
        state: "suspended",
        currentTime: 0,
        resume: async () => {},
        createGain: () => ({ gain: { value: 1, setValueAtTime() {}, setTargetAtTime() {} }, connect() {} }),
        createMediaElementSource: () => ({ connect() {} }),
        createBiquadFilter: () => ({ type: "", frequency: { value: 0 }, Q: { value: 0 }, connect() {} }),
        createChannelSplitter: () => ({ connect() {} }),
        createChannelMerger: () => ({ connect() {} }),
        destination: {},
      };
    },
    CustomEvent: function () {},
    localStorage: { getItem: () => null, setItem() {} },
    location: { href: "http://localhost/", origin: "http://localhost", pathname: "/", search: "" },
    history: { state: {}, replaceState() {} },
    requestAnimationFrame: () => 0,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  sandbox.window.addEventListener = () => {};

  const ctx = vm.createContext(sandbox);
  const files = [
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
    "ui/modules/bgm-preserver.js",
    "ui/modules/media-session.js",
    "ui/modules/seek-preview.js",
    "ui/modules/player-exports.js",
    "ui/app.js",
  ];
  const rootDir = path.join(__dirname, "..");
  for (const rel of files) {
    vm.runInContext(fs.readFileSync(path.join(rootDir, rel), "utf8"), ctx, { filename: rel });
  }
  vm.runInContext("window.__testState = state;", ctx);
  return { ctx, state: ctx.__testState, elements, timers, docListeners };
}

test("타임라인은 이어보기부터 준비된 자막과 실제 처리 구간만 표시한다", () => {
  const { ctx, state, elements } = bootUiRuntime();
  const video = elements.get("liveVideo");
  video.duration = 200;
  video.currentTime = 80;
  state.liveIntervals = [{ start_sec: 80, end_sec: 88 }, { start_sec: 199.8, end_sec: 250 }];
  state.liveActiveChunk = { start_sec: 88, end_sec: 100 };
  ctx.renderBufferMap();

  const covered = elements.get("bufferCoveredLayer").children;
  assert.equal(covered.length, 2);
  assert.equal(covered[0].style.left, "40%");
  assert.equal(covered[0].style.width, "4%");
  assert.ok(Math.abs(parseFloat(covered[1].style.width) - 0.1) < 1e-6);
  assert.equal(ctx.subtitleStatusAt(40, 200), "자막 미처리");
  assert.equal(ctx.subtitleStatusAt(80, 200), "자막 준비됨");
  assert.equal(ctx.subtitleStatusAt(88, 200), "자막 처리 중");

  video.duration = NaN;
  state.liveDurationSec = 0;
  ctx.renderBufferMap();
  assert.equal(elements.get("bufferCoveredLayer").children.length, 0);
  assert.equal(elements.get("bufferActiveLayer").children.length, 0);
});

test("늦게 도착한 재생 응답이 최신 자막 범위나 다른 영상의 처리바를 되돌리지 않는다", async () => {
  let resolveResponse;
  const { ctx, state } = bootUiRuntime({ fetchImpl: () => new Promise((resolve) => { resolveResponse = resolve; }) });
  state.liveSessionId = "old";
  state.liveIntervals = [{ start_sec: 80, end_sec: 88 }];
  let pending = ctx.sendLiveHeartbeat();
  const current = [{ start_sec: 80, end_sec: 96 }];
  state.liveIntervals = current;
  resolveResponse({ ok: true, json: async () => ({ covered_intervals: [{ start_sec: 80, end_sec: 88 }] }) });
  await pending;
  assert.equal(state.liveIntervals, current);

  pending = ctx.sendLiveHeartbeat();
  state.liveSessionId = "new";
  state.liveIntervals = [];
  resolveResponse({ ok: true, json: async () => ({ covered_intervals: current }) });
  await pending;
  assert.equal(state.liveIntervals.length, 0);
});

test("setLiveWorkProgress and syncLiveWorkUI render elapsedSec/chunkPct and hover tooltips without ReferenceError", () => {
  const { ctx, state, elements, timers } = bootUiRuntime();
  state.liveSegments = [];
  state.liveLookaheadSec = 180;
  state.liveDurationSec = 884;
  state.liveBufferMode = "lookahead";

  ctx.updateSystemInfo({ gpu: { cuda_available: false }, ffmpeg_available: false });
  ctx.syncLiveWorkUI();
  assert.equal(elements.get("liveWorkMetaBox").classList.contains("hidden"), true);
  assert.equal(elements.get("liveCudaNotice").classList.contains("hidden"), true);

  ctx.setLiveStatusBadge("loading");
  elements.get("liveStatusMessage").textContent = "저장 상태 확인 및 GPU 실시간 자막 준비 중...";

  ctx.setLiveWorkProgress({
    active: true,
    phase: "asr",
    percent: 12,
    chunkPercent: 34,
    message: "음성 인식 중...",
    resetClock: true,
  });

  // 2.5초 경과 후 재갱신
  ctx.performance.setNow(3500);
  ctx.setBufferedAheadLabel(42);
  ctx.syncLiveWorkUI();

  const card = elements.get("liveTranscriptWrap").querySelector(".live-waiting-card");
  assert.ok(card, "live-waiting-card should be created when active with 0 segments");
  assert.equal(card.querySelector(".live-waiting-elapsed").textContent, "경과 2.5초");
  assert.equal(card.querySelector(".live-waiting-msg").textContent, "음성 인식 중...");
  assert.equal(card.querySelector(".live-waiting-fill").style.width, "34%");

  assert.equal(elements.get("liveWorkPercent").textContent, "12%");
  assert.equal(elements.get("liveWorkMetaBox").classList.contains("hidden"), false);
  assert.equal(elements.get("liveCudaNotice").classList.contains("hidden"), false);
  assert.equal(elements.get("liveWorkFill").style.width, "12%");
  assert.match(elements.get("liveWorkMetaBox").title, /선행 목표 3분/);
  assert.match(elements.get("liveWorkMetaBox").title, /42초 확보/);
  assert.match(elements.get("liveWorkMetaBox").title, /경과 2\.5초/);
  assert.match(elements.get("bufferTimeline").title, /42초 확보/);
  assert.ok(timers.size >= 1, "active timer should be scheduled");

  ctx.markLiveSessionCompleted({ buffer_percent: 100, message: "완료" });
  assert.equal(elements.get("liveWorkProgressWrap").classList.contains("is-completed"), true);
  assert.equal(elements.get("liveWorkProgressWrap").classList.contains("is-ready"), true);
  assert.equal(timers.size, 0, "timer should be cleared after completion");
});

test("startLiveSession reaches POST /api/player/sessions cleanly and always resets state.liveStarting", async () => {
  const fetchCalls = [];
  const { ctx, state, elements } = bootUiRuntime({
    fetchImpl: async (url, init) => {
      fetchCalls.push({ url, method: init?.method || "GET", body: init?.body || "" });
      return {
        ok: true,
        json: async () => ({
          session_id: "sess_test_1",
          status: "loading",
          duration_sec: 884,
          restored_from_save: false,
        }),
      };
    },
  });

  state.localLlmModel = "translate_gemma4_sub-E2B-Q4_K_XL.gguf";
  ctx.attachLiveVideo = () => true;
  ctx.syncPairedAudioNow = () => {};
  ctx.renderBufferMap = () => {};
  ctx.scrollLiveTranscriptToTime = () => {};
  ctx.syncPlayerSettingTabs = () => {};
  ctx.updatePlayerSettingSummary = () => {};
  const toastCalls = [];
  ctx.showToast = (title, desc) => { toastCalls.push({ title, desc }); };
  elements.get("playerVideoPath").value = "https://www.youtube.com/watch?v=ZmAApzHc8Mo&t=148s";

  const mediaMeta = {
    video_id: "ZmAApzHc8Mo",
    webpage_url: "https://www.youtube.com/watch?v=ZmAApzHc8Mo",
    stream_url: "/api/youtube/media/ZmAApzHc8Mo",
    title: "Tamron 35-150mm",
    duration_sec: 884,
    chapters: [],
  };
  await ctx.startLiveSession({ mediaMeta });

  const postCall = fetchCalls.find((c) => c.url === "/api/player/sessions" && c.method === "POST");
  assert.ok(postCall, "POST /api/player/sessions must be invoked after setLiveWorkProgress");
  assert.equal(state.liveSessionId, "sess_test_1");
  assert.equal(state.liveStarting, false);

  const video = elements.get("liveVideo");
  video.readyState = 1;
  video.currentTime = 148;
  state.liveCompleted = true;
  let playbackStarted = false;
  ctx.startFirstDubGatedPlayback = () => { playbackStarted = true; };
  assert.equal(await ctx.startLiveSession({ mediaMeta, youtubePlayback: { seconds: 0, playing: false } }), true);
  const posts = fetchCalls.filter((c) => c.url === "/api/player/sessions" && c.method === "POST");
  assert.equal(posts.length, 2);
  assert.equal(JSON.parse(posts.at(-1).body).start_sec, 0);
  assert.equal(video.currentTime, 0);
  assert.equal(playbackStarted, false);
});

test("startLiveSession resets state.liveStarting even if pre-fetch setup throws", async () => {
  const { ctx, state, elements } = bootUiRuntime();
  state.localLlmModel = "translate_gemma4_sub-E2B-Q4_K_XL.gguf";
  let alertCalled = false;
  ctx.showAppAlert = async () => { alertCalled = true; };
  ctx.attachLiveVideo = () => { throw new Error("simulated pre-fetch failure"); };
  ctx.syncPlayerSettingTabs = () => {};
  elements.get("playerVideoPath").value = "https://www.youtube.com/watch?v=ZmAApzHc8Mo&t=148s";

  await ctx.startLiveSession({
    mediaMeta: {
      video_id: "ZmAApzHc8Mo",
      webpage_url: "https://www.youtube.com/watch?v=ZmAApzHc8Mo",
      stream_url: "/api/youtube/media/ZmAApzHc8Mo",
      title: "Tamron 35-150mm",
      duration_sec: 884,
      chapters: [],
    },
  });

  assert.equal(alertCalled, true);
  assert.equal(state.liveStarting, false);
});

test("renderTtsStatusBadge updates phase dataset and tooltip without mutating textContent width", () => {
  const { ctx } = bootUiRuntime();
  const badge = ctx.document.getElementById("liveTtsStatusBadge");

  ctx.renderTtsStatusBadge({ text: "더빙 중 · ♂ M3", phase: "speaking", detail: "" });
  assert.equal(badge.dataset.phase, "speaking");
  assert.equal(badge.dataset.tooltipTone, "success");
  assert.equal(badge.title, "더빙 중 · ♂ M3");
  assert.equal(badge.textContent, "");
  assert.equal(badge.classList.contains("is-hd"), true);

  ctx.renderTtsStatusBadge({ text: "더빙 대기 중", phase: "ready", detail: "" });
  assert.equal(badge.dataset.phase, "ready");
  assert.equal(badge.dataset.tooltipTone, "success");
  assert.equal(badge.title, "더빙 대기 중");
  assert.equal(badge.textContent, "");

  ctx.renderTtsStatusBadge({ text: "더빙 오류", phase: "error", detail: "모델 응답 지연" });
  assert.equal(badge.dataset.phase, "error");
  assert.equal(badge.dataset.tooltipTone, "error");
  assert.equal(badge.title, "더빙 오류 — 모델 응답 지연");
  assert.equal(badge.classList.contains("is-error"), true);
});

test("buildShareableMediaLink, copyTextToClipboard fallback, and syncPlayerPathDisplay copy button contract", async () => {
  const { ctx } = bootUiRuntime();

  // 1. 유튜브 URL 원본 / 타임스탬프 링크 조합 및 로컬 경로 예외 처리
  assert.equal(
    ctx.buildShareableMediaLink("https://www.youtube.com/watch?v=abc123xyz00"),
    "https://www.youtube.com/watch?v=abc123xyz00"
  );
  assert.equal(
    ctx.buildShareableMediaLink("https://www.youtube.com/watch?v=abc123xyz00", {
      includeTimestamp: true,
      currentTimeSec: 78.9,
    }),
    "https://www.youtube.com/watch?v=abc123xyz00&t=78s"
  );
  assert.equal(
    ctx.buildShareableMediaLink("C:\\videos\\sample.mp4", {
      includeTimestamp: true,
      currentTimeSec: 78,
    }),
    "C:\\videos\\sample.mp4"
  );

  // 2. navigator.clipboard 실패 시 /api/system/clipboard POST 폴백 동작 검증
  const postedPayloads = [];
  ctx.navigator.clipboard = {
    writeText: async () => {
      throw new Error("denied");
    },
  };
  ctx.fetch = async (url, init) => {
    postedPayloads.push({ url, init });
    return {
      ok: true,
      json: async () => ({ ok: true }),
    };
  };
  const copied = await ctx.copyTextToClipboard("https://www.youtube.com/watch?v=abc123xyz00");
  assert.equal(copied, true);
  assert.equal(postedPayloads.length, 1);
  assert.equal(postedPayloads[0].url, "/api/system/clipboard");
  assert.equal(postedPayloads[0].init.method, "POST");
  assert.equal(
    JSON.parse(postedPayloads[0].init.body).text,
    "https://www.youtube.com/watch?v=abc123xyz00"
  );

  // 3. 경로 유무에 따른 #playerCopyPathBtn 및 #playerPathWrap.has-copy-btn 동기화 검증
  const input = ctx.document.getElementById("playerVideoPath");
  const wrap = ctx.document.getElementById("playerPathWrap");
  const copyBtn = ctx.document.getElementById("playerCopyPathBtn");

  input.value = "";
  ctx.syncPlayerPathDisplay();
  assert.equal(wrap.classList.contains("has-copy-btn"), false);
  assert.equal(copyBtn.classList.contains("hidden"), true);

  input.value = "https://www.youtube.com/watch?v=abc123xyz00";
  ctx.syncPlayerPathDisplay();
  assert.equal(wrap.classList.contains("has-copy-btn"), true);
  assert.equal(copyBtn.classList.contains("hidden"), false);
});

test("syncLiveAutoGlossaryState, applyLiveAutoGlossaryToInput, and startLiveSession quality options contract", async () => {
  const postedBodies = [];
  const { ctx, state, elements } = bootUiRuntime({
    fetchImpl: async (url, init) => {
      if (url === "/api/player/sessions" && init?.method === "POST") {
        const body = JSON.parse(init.body || "{}");
        postedBodies.push(body);
        return {
          ok: true,
          json: async () => ({
            session_id: "sess_ag_ui",
            status: "loading",
            duration_sec: 120,
            auto_glossary: body.auto_glossary,
            selective_reflection: body.selective_reflection,
            auto_glossary_text: "RapidMask=래피드 마스크\nTK9=티케이9",
            auto_glossary_hotwords: "RapidMask, TK9",
            auto_glossary_count: 2,
          }),
        };
      }
      return { ok: true, json: async () => ({}) };
    },
  });

  state.localLlmModel = "translate_gemma4_sub-E2B-Q4_K_XL.gguf";
  ctx.attachLiveVideo = () => true;
  ctx.syncPairedAudioNow = () => {};
  ctx.renderBufferMap = () => {};
  ctx.scrollLiveTranscriptToTime = () => {};
  ctx.syncPlayerSettingTabs = () => {};
  ctx.updatePlayerSettingSummary = () => {};
  const toastCalls = [];
  ctx.showToast = (title, desc) => { toastCalls.push({ title, desc }); };

  const mergeBtn = ctx.document.getElementById("playerApplyAutoGlossaryBtn");
  const glossaryBox = ctx.document.getElementById("playerGlossary");
  const hint = ctx.document.getElementById("playerGlossaryHint");
  const autoGlossChk = ctx.document.getElementById("playerAutoGlossary");
  const selRefChk = ctx.document.getElementById("playerSelectiveReflection");

  autoGlossChk.checked = true;
  selRefChk.checked = false;
  glossaryBox.value = "TK9=티케이나인";

  elements.get("playerVideoPath").value = "https://www.youtube.com/watch?v=abc123xyz00";
  await ctx.startLiveSession({
    mediaMeta: {
      video_id: "abc123xyz00",
      webpage_url: "https://www.youtube.com/watch?v=abc123xyz00",
      stream_url: "/api/youtube/media/abc123xyz00",
      title: "RapidMask Workflow",
      duration_sec: 120,
      chapters: [],
    },
  });

  assert.equal(postedBodies.length, 1);
  assert.equal(postedBodies[0].auto_glossary, true);
  assert.equal(postedBodies[0].selective_reflection, false);
  assert.equal(state.liveAutoGlossaryCount, 2);
  assert.equal(mergeBtn.classList.contains("hidden"), false);
  assert.match(hint.textContent, /자동 시딩 활성 \(2개\)/);

  ctx.applyLiveAutoGlossaryToInput();
  assert.equal(glossaryBox.value.includes("TK9=티케이나인"), true);
  assert.equal(glossaryBox.value.includes("TK9=티케이9"), false);
  assert.equal(glossaryBox.value.includes("RapidMask=래피드 마스크"), true);
  assert.match(hint.textContent, /1개를 내 용어집에 병합했습니다/);
  assert.equal(toastCalls.length, 1);
});

test("TTS dropdowns normalize legacy engines to Supertonic and expose Auto/Female/Male with F2/M3 defaults", async () => {
  const { ctx } = bootUiRuntime();
  const liveSel = ctx.document.getElementById("liveTtsEngine");
  const settingsSel = ctx.document.getElementById("settingsTtsEngine");
  const voiceSel = ctx.document.getElementById("liveTtsVoice");

  // 이전 세션에 edge_tts/F1이 저장된 상태라도 Supertonic + female/F2로 안전 정규화
  ctx.saveTtsPrefs({
    enabled: true,
    engine: "edge_tts",
    voiceId: "F1",
    speed: 1.08,
  });
  ctx.renderTtsEngineOptions();
  ctx.populateTtsVoiceOptions(voiceSel, "supertonic", ctx.loadTtsPrefs().voiceId);

  assert.deepEqual(
    liveSel.children.map((o) => o.value),
    ["supertonic"]
  );
  assert.deepEqual(
    settingsSel.children.map((o) => o.value),
    ["supertonic"]
  );
  assert.deepEqual(
    voiceSel.children.map((o) => o.value),
    ["auto", "female", "male"]
  );
  assert.equal(liveSel.value, "supertonic");
  assert.equal(settingsSel.value, "supertonic");
  assert.equal(ctx.loadTtsPrefs().engine, "supertonic");
  assert.equal(ctx.loadTtsPrefs().femaleVoice, "F2");
  assert.equal(ctx.loadTtsPrefs().maleVoice, "M3");
});

test("applySummaryChaptersIfMissing populates distinguishable AI chapters only when official chapters are absent", () => {
  const { ctx, state } = bootUiRuntime();
  state.liveDurationSec = 900;
  const wrap = ctx.document.getElementById("liveChapterWrap");
  const label = ctx.document.getElementById("liveChapterLabel");
  const btnText = ctx.document.getElementById("liveChapterBtnText");
  const menuTitle = ctx.document.getElementById("liveChapterMenuTitle");
  const statusBadge = ctx.document.getElementById("liveChapterTranslateState");

  // 1) 공식 챕터가 없을 때 AI 요약 타임라인 -> AI 생성 챕터로 승격 + 구분 배지 적용
  ctx.setupChaptersForMedia([]);
  assert.equal(wrap.classList.contains("hidden"), true);
  ctx.applySummaryChaptersIfMissing({
    generator_mode: "ai",
    timeline: [
      { start_sec: 30, end_sec: 201, title: "모허 절벽 접근", summary: "**입장료 15유로** 안내" },
      { start_sec: 201, end_sec: 329, title: "창작 영감 확보", summary: "사진 잡지 협업" },
    ],
  });
  assert.equal(state.liveChapterSource, "ai_summary");
  assert.equal(state.liveChapters.length, 2);
  assert.equal(wrap.classList.contains("hidden"), false);
  assert.equal(wrap.classList.contains("is-generated-chapters"), true);
  assert.equal(label.textContent, "AI 챕터");
  assert.match(btnText.textContent, /^AI · /);
  assert.match(menuTitle.textContent, /AI 생성 챕터/);
  assert.equal(statusBadge.textContent, "AI 요약 자동 생성");
  assert.equal(statusBadge.classList.contains("is-ai-generated"), true);

  // 2) 유튜브 공식 챕터가 이미 존재하면 요약 결과로 덮어쓰지 않고 공식 챕터 유지
  ctx.setupChaptersForMedia([{ start_sec: 0, title: "Official Intro" }]);
  assert.equal(state.liveChapterSource, "official");
  assert.equal(wrap.classList.contains("is-generated-chapters"), false);
  assert.equal(label.textContent, "챕터");
  ctx.applySummaryChaptersIfMissing({
    generator_mode: "ai",
    timeline: [{ start_sec: 30, title: "AI Overwrite Attempt" }],
  });
  assert.equal(state.liveChapterSource, "official");
  assert.equal(state.liveChapters[0].title, "Official Intro");

  // 3) AI 생성 챕터 초기화(reset -> null) 시 깔끔하게 비워짐
  ctx.setupChaptersForMedia([]);
  ctx.applySummaryChaptersIfMissing({
    generator_mode: "ai",
    timeline: [{ start_sec: 10, title: "구간 A" }],
  });
  assert.equal(state.liveChapters.length, 1);
  ctx.applySummaryChaptersIfMissing(null);
  assert.equal(state.liveChapters.length, 0);
  assert.equal(state.liveChapterSource, "");
  assert.equal(wrap.classList.contains("hidden"), true);
});

test("applySpeakerBadge renders single 남자/여자 button with gender color only during TTS auto gender match, and session always enables gender_fixed", async () => {
  const fetchCalls = [];
  const { ctx, state, elements } = bootUiRuntime({
    fetchImpl: async (url, init) => {
      fetchCalls.push({ url, method: init?.method || "GET", body: init?.body || "" });
      if (String(url).startsWith("/api/player/sessions")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ session_id: "sess_gender_always", status: "queued" }),
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    },
  });
  state.localLlmModel = "translate_gemma4_sub-E2B-Q4_K_XL.gguf";
  ctx.syncPlayerSettingTabs = () => {};
  ctx.attachLiveVideo = () => {};
  ctx.showToast = () => {};

  const ttsChk = ctx.document.getElementById("liveTtsEnabled");
  const ttsVoice = ctx.document.getElementById("liveTtsVoice");

  ttsChk.checked = false;
  ttsVoice.value = "auto";
  assert.equal(ctx.isLiveSpeakerBadgeEnabled(), false);

  ttsChk.checked = true;
  ttsVoice.value = "M3";
  assert.equal(ctx.isLiveSpeakerBadgeEnabled(), false);

  ttsChk.checked = true;
  ttsVoice.value = "auto";
  assert.equal(ctx.isLiveSpeakerBadgeEnabled(), true);

  const meta = {
    children: [],
    appendChild(child) {
      child.remove = () => {
        this.children = this.children.filter((c) => c !== child);
      };
      this.children.push(child);
    },
    querySelector(sel) {
      const cls = sel.startsWith(".") ? sel.slice(1) : sel;
      return this.children.find((c) => String(c.className || "").split(/\s+/).includes(cls)) || null;
    },
  };
  ctx.applySpeakerBadge(meta, "S2", true, "male", "M3", true);
  assert.equal(meta.children.length, 1);
  assert.equal(meta.children[0].className, "speaker-badge gender-male");
  assert.equal(meta.children[0].textContent, "남자");
  assert.equal(meta.querySelector(".speaker-gender-btn"), null);

  ctx.applySpeakerBadge(meta, "S1", true, "female", "F1", true);
  assert.equal(meta.children.length, 1);
  assert.equal(meta.children[0].className, "speaker-badge gender-female");
  assert.equal(meta.children[0].textContent, "여자");

  ctx.applySpeakerBadge(meta, "S1", false, "female", "F1", true);
  assert.equal(meta.children.length, 0);

  ttsChk.checked = false;
  elements.get("playerVideoPath").value = "https://www.youtube.com/watch?v=ZmAApzHc8Mo";
  await ctx.startLiveSession({
    mediaMeta: {
      video_id: "ZmAApzHc8Mo",
      webpage_url: "https://www.youtube.com/watch?v=ZmAApzHc8Mo",
      stream_url: "/api/youtube/media/ZmAApzHc8Mo",
      title: "Demo",
      duration_sec: 120,
      chapters: [],
    },
  });
  const sessionCall = fetchCalls.find((c) => c.url === "/api/player/sessions" && c.method === "POST");
  assert.ok(sessionCall);
  const body = JSON.parse(sessionCall.body);
  assert.equal(body.enable_speaker_diarization, true);
  assert.equal(body.speaker_diarization_mode, "gender_fixed");
});

test("renderAutoRoutingBar and summary chips display live auto-routed ASR model cleanly", () => {
  const { ctx, state, elements } = bootUiRuntime();
  state.presets = {
    accurate_v3: { label: "자동·통합 초정밀 · Large-v3", short_label: "Large-v3 통합 추천", recommended: true, word_timestamps: true },
    english_fast: { label: "영어·유럽어 · Parakeet v3", short_label: "Parakeet v3 · 무VRAM", recommended: true, word_timestamps: true },
  };
  state.autoRouting = {
    parakeet_ready: true,
    ja_preset: "accurate_v3",
    ja_effective_preset: "accurate_v3",
  };
  elements.get("playerSourceLang").value = "auto";
  elements.get("playerAsrPreset").value = "accurate_v3";
  elements.get("playerTranslatorBackend").value = "llm_local";
  state.localLlmModel = "IndexTeam/Index-Translate-9B-GGUF";

  const bar = ctx.document.getElementById("playerAutoRouteBar");
  ctx.renderAutoRoutingBar();
  assert.equal(bar.classList.contains("hidden"), false);
  assert.equal(bar.children.length, 3);  // 제목 + 영·유럽어 + 일본어·다국어 2분류

  // 수동 언어 고정 시 자동 라우팅 안내 바 숨김
  elements.get("playerSourceLang").value = "ja";
  ctx.renderAutoRoutingBar();
  assert.equal(bar.classList.contains("hidden"), true);

  // 자동 스마트 실행 중 영어 -> Parakeet v3 라우팅 확정 시 상단 칩/요약 즉시 반영
  elements.get("playerSourceLang").value = "auto";
  state.liveDetectedLanguage = "en";
  state.liveResolvedAsrPreset = "english_fast";
  state.liveLangDetectDetail = "유튜브 원어 자동자막(en-orig)";
  ctx.updatePlayerSettingSummary();

  assert.match(ctx.document.getElementById("playerSettingSummaryText").textContent, /자동 \(영어\) · Parakeet 무VRAM/);
  assert.equal(ctx.document.getElementById("playerQuickProfileChipText").textContent, "영어 → 한국어");
  assert.match(ctx.document.getElementById("playerQuickProfileBtn").title, /en-orig/);
});

test("restoreSavedChaptersForMedia restores persisted chapters cleanly and skips duplicate official translation", async () => {
  const fetchCalls = [];
  const { ctx, state, elements } = bootUiRuntime({
    fetchImpl: async (url) => {
      fetchCalls.push(String(url));
      if (String(url).startsWith("/api/chapters?")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            variants: [
              { source_kind: "official", lang: "ko", chapter_count: 2 },
              { source_kind: "ai_summary", lang: "ja", chapter_count: 2 },
            ],
            active_track: {
              source_kind: "official",
              lang: "ko",
              chapters: [
                { start_sec: 0, title: "Intro", translated_title: "저장된 도입" },
                { start_sec: 120, title: "Lighting", translated_title: "저장된 조명" },
              ],
            },
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    },
  });

  state.liveVideoPath = "https://www.youtube.com/watch?v=dQw4w9WgXcQ";
  state.liveDurationSec = 300;
  state.liveOfficialChapters = [
    { start_sec: 0, title: "Intro" },
    { start_sec: 120, title: "Lighting" },
  ];

  await ctx.restoreSavedChaptersForMedia(state.liveVideoPath, {
    video_id: "dQw4w9WgXcQ",
    chapters: state.liveOfficialChapters,
  });

  assert.equal(state.liveChapterRestored, true);
  assert.equal(state.liveChapterVariants.length, 2);
  assert.equal(state.liveChapters[0].translated_title, "저장된 도입");
  assert.equal(state.liveChapters[1].translated_title, "저장된 조명");
  assert.equal(fetchCalls.some((u) => u.includes("/api/youtube/chapters/translate")), false);

  // 디스크 캐시 현황에 챕터 저장 통계가 함께 표시됨
  ctx.renderSystemCacheStats({
    session_state: { count: 2, completed_count: 2, compressed_bytes: 1024 },
    translation_cache: { count: 10 },
    chapter_cache: { count: 4, compressed_bytes: 2048 },
    youtube_cache: { disk_bytes: 0, limit_mb: 1024, usage_percent: 0 },
    preview_cache: { bytes: 0 },
    temp_files: { bytes: 0 },
    total_buffer_bytes: 0,
  });
  assert.match(elements.get("cacheStatsSummary").textContent, /챕터 4건/);
});

test("translation profile buttons stay active without conciseDubbing interference", () => {
  const { ctx, state, elements } = bootUiRuntime();
  const profileBtns = [];
  ["e2b_fast", "index9b_balanced", "gemma12b_balanced"].forEach((pid) => {
    const btn = {
      dataset: { translationProfile: pid },
      classList: new Set(["quick-pop-pill"]),
      attrs: {},
      classListObj: null,
      setAttribute(k, v) { this.attrs[k] = v; },
    };
    btn.classList = {
      toggle(name, on) { if (on) btn.attrs[name] = true; else delete btn.attrs[name]; return Boolean(on); },
      contains(name) { return Boolean(btn.attrs[name]); },
    };
    profileBtns.push(btn);
  });
  const origQsa = ctx.document.querySelectorAll;
  ctx.document.querySelectorAll = (sel) => (sel === "[data-translation-profile]" ? profileBtns : origQsa(sel));

  elements.get("playerTranslatorBackend").value = "llm_local";
  state.localLlmModel = "IndexTeam/Index-Translate-9B-GGUF";
  elements.get("playerReflectionPass").checked = false;

  ctx.syncTranslationProfileButtons();
  assert.equal(profileBtns[0].classList.contains("is-active"), false);
  assert.equal(profileBtns[1].classList.contains("is-active"), true);
  assert.equal(profileBtns[2].classList.contains("is-active"), false);
});

test("autoResizeKoEditor prevents clipped multiline transcript text when hidden or resized", () => {
  const { ctx } = bootUiRuntime();
  const fakeEditor = {
    value: "그래서 지금 몇 가지 다른 구도를\n가지고 좀 놀아보는 중이에요.",
    rows: 1,
    scrollHeight: 0,
    style: { height: "" },
    dataset: {},
  };

  // 1) 요약 탭 등으로 숨겨진 상태(scrollHeight=0)에서도 명시 줄 수(rows=2)와 pending 플래그 보존
  ctx.autoResizeKoEditor(fakeEditor);
  assert.equal(fakeEditor.rows, 2);
  assert.equal(fakeEditor.dataset.needsResize, "1");

  // 2) 다시 보이게 되었을 때 border-box 보더(+2px)를 포함해 전체 높이로 정확히 확장
  fakeEditor.scrollHeight = 40;
  ctx.autoResizeKoEditor(fakeEditor);
  assert.equal(fakeEditor.style.height, "42px");
  assert.equal(fakeEditor.dataset.needsResize, undefined);

  // 3) 네이티브 field-sizing: content 지원 브라우저에서는 인라인 고정 높이를 비워 브라우저 자동 높이 위임
  ctx.CSS = { supports: (prop, val) => prop === "field-sizing" && val === "content" };
  ctx.autoResizeKoEditor(fakeEditor);
  assert.equal(fakeEditor.style.height, "");
  assert.equal(fakeEditor.rows, 2);
});

test("syncLiveMediaMetaBar formats YouTube/local metadata and syncLiveWorkUI switches header slot on completion with chapters", () => {
  const { ctx, state, elements } = bootUiRuntime();
  const bar = elements.get("liveMediaMetaBar");
  const text = elements.get("liveMediaMetaText");
  const progressWrap = elements.get("liveWorkProgressWrap");
  const pill = elements.get("liveStatusPill");
  const msg = elements.get("liveStatusMessage");

  // 1) 초기 대기 상태
  ctx.syncLiveMediaMetaBar();
  assert.equal(bar.classList.contains("is-empty"), true);
  assert.equal(text.textContent, "영상 정보 대기 중");

  // 2) 유튜브 메타데이터 (채널 · 조회수 · 업로드일 · 화질 · 길이) + 채널 홈 새 탭 링크 검증
  state.liveVideoPath = "https://www.youtube.com/watch?v=dQw4w9WgXcQ";
  state.liveMediaTitle = "Landscape Guide";
  state.liveMediaMeta = {
    uploader: "Nigel Danson",
    channel_url: "https://www.youtube.com/@NigelDanson",
    view_count: 482103,
    upload_date: "20250314",
    duration_sec: 670,
  };
  state.ytActiveQuality = "1080p";
  ctx.syncLiveMediaMetaBar();
  assert.equal(bar.classList.contains("is-empty"), false);
  assert.equal(bar.classList.contains("has-channel-avatar"), true);
  const avatarEl = elements.get("liveMediaMetaAvatar");
  assert.equal(avatarEl.classList.contains("hidden"), false);
  assert.equal(avatarEl.classList.contains("is-link"), true);
  assert.equal(avatarEl.getAttribute("href"), "https://www.youtube.com/@NigelDanson");
  assert.match(avatarEl.innerHTML, /<span class="meta-avatar-initial" aria-hidden="true">N<\/span>/);

  // 아바타 URL이 주어지면 이미지 엘리먼트도 함께 렌더
  state.liveMediaMeta.channel_avatar = "https://yt3.googleusercontent.com/nigel=s176-c";
  ctx.syncLiveMediaMetaBar();
  assert.match(avatarEl.innerHTML, /src="https:\/\/yt3\.googleusercontent\.com\/nigel=s176-c"/);
  assert.match(avatarEl.innerHTML, /referrerpolicy="no-referrer"/);

  assert.match(text.innerHTML, /<button type="button" class="meta-item is-channel is-link channel-profile-trigger" data-meta-kind="channel" aria-controls="channelProfileMenu" aria-expanded="false">Nigel Danson <span aria-hidden="true">▴<\/span><\/button>/);
  assert.match(text.innerHTML, /조회수 48\.2만회/);
  assert.match(text.innerHTML, /2025\.03\.14/);
  assert.match(text.innerHTML, /1080p/);
  assert.doesNotMatch(text.innerHTML, /11:10/);

  // 3) 로컬 영상 파일 (해상도 · 확장자) -> 아바타 슬롯·중복 시간 자동 제외
  state.liveVideoPath = "C:\\videos\\sample_clip.mp4";
  state.liveMediaMeta = { duration_sec: 125 };
  elements.get("liveVideo").videoWidth = 1920;
  elements.get("liveVideo").videoHeight = 1080;
  ctx.syncLiveMediaMetaBar();
  assert.equal(bar.classList.contains("has-channel-avatar"), false);
  assert.equal(avatarEl.classList.contains("hidden"), true);
  assert.match(text.innerHTML, /1920×1080/);
  assert.match(text.innerHTML, /MP4/);
  assert.doesNotMatch(text.innerHTML, /02:05/);

  // 4) 완료 상태 + 챕터 존재 시 has-chapters 토글 및 배지 툴팁 미러링
  msg.textContent = "저장된 자막 상태 불러옴 (154문장)";
  ctx.setupChaptersForMedia([{ start_sec: 0, title: "서론" }], { source: "official", skipAutoTranslate: true });
  ctx.setLiveStatusBadge("completed");
  ctx.syncLiveWorkUI();
  assert.equal(progressWrap.classList.contains("is-completed"), true);
  assert.equal(progressWrap.classList.contains("has-chapters"), true);
  assert.match(pill.title, /154문장/);
});

test("translateLiveMediaTitleAsync and syncLiveHeaderTitle display output-language title next to status pill", async () => {
  const { ctx, state, elements } = bootUiRuntime();
  const titleEl = elements.get("liveHeaderTitle");
  const progressWrap = elements.get("liveWorkProgressWrap");

  let fetchCalls = 0;
  ctx.fetch = async (url, init) => {
    fetchCalls += 1;
    assert.equal(url, "/api/media/title/translate");
    const reqBody = JSON.parse(init.body);
    assert.equal(reqBody.target_lang, "ko");
    return {
      ok: true,
      async json() {
        return {
          ok: true,
          original_title: reqBody.title,
          translated_title: "악천후 속 풍경 사진 촬영기",
          translated: true,
        };
      },
    };
  };

  state.liveVideoPath = "https://www.youtube.com/watch?v=abc123def45";
  state.liveMediaTitle = "Photographing Landscapes in Challenging Weather";
  await ctx.translateLiveMediaTitleAsync();
  assert.equal(fetchCalls, 1);
  assert.equal(titleEl.textContent, "악천후 속 풍경 사진 촬영기");
  assert.match(titleEl.title, /원제: Photographing Landscapes in Challenging Weather/);
  assert.match(titleEl.title, /새 탭에서 YouTube 영상 열기/);
  assert.equal(titleEl.classList.contains("is-link"), true);
  assert.equal(titleEl.getAttribute("href"), "https://www.youtube.com/watch?v=abc123def45");
  assert.equal(progressWrap.classList.contains("has-header-title"), true);

  // 이미 한국어 제목일 때는 추가 API 호출 없이 즉시 원제 표시
  state.liveMediaTitle = "니콘 Z8 풍경 사진 실전 가이드";
  state.liveTranslatedMediaTitle = "";
  state.liveTranslatedMediaLang = "";
  await ctx.translateLiveMediaTitleAsync();
  assert.equal(fetchCalls, 1);
  assert.equal(titleEl.textContent, "니콘 Z8 풍경 사진 실전 가이드");

  // 로컬 영상일 때는 제목 링크 비활성화
  state.liveVideoPath = "C:\\videos\\local_demo.mp4";
  state.liveMediaTitle = "local_demo";
  ctx.syncLiveHeaderTitle();
  assert.equal(titleEl.classList.contains("is-link"), false);
  assert.equal(titleEl.hasAttribute("href"), false);
});

test("YouTube link paste boots thumbnail overlay, waiting skeleton, and global paste shortcut immediately", async () => {
  const { ctx, state, elements, docListeners } = bootUiRuntime();
  const bootOverlay = ctx.document.getElementById("liveYoutubeBootOverlay");
  const bootBg = ctx.document.getElementById("liveYoutubeBootBg");
  const stageEl = ctx.document.getElementById("liveVideoStage");
  const transcriptWrap = ctx.document.getElementById("liveTranscriptWrap");

  let releaseResolve = null;
  ctx.fetch = async (url) => {
    const u = String(url);
    if (u.startsWith("/api/media/youtube/resolve")) {
      await new Promise((r) => {
        releaseResolve = r;
      });
      return {
        ok: true,
        async json() {
          return {
            webpage_url: "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            video_id: "dQw4w9WgXcQ",
            title: "Test YouTube Video",
            duration_sec: 120,
            preview_url: "https://example.com/preview.mp4",
          };
        },
      };
    }
    if (u === "/api/player/sessions") {
      return {
        ok: true,
        async json() {
          return { session_id: "yt-boot-test", status: "running" };
        },
      };
    }
    return { ok: true, async json() { return {}; } };
  };

  // 1) 전역 paste 이벤트로 유튜브 URL 붙여넣기 즉시 부트 오버레이 + 썸네일 + 스켈레톤 대기 카드가 표시됨
  for (const modalId of ["settingsModal", "savedVideosModal", "modelManagerModal", "vocabModal", "lexiconModal", "appDialogModal"]) {
    ctx.document.getElementById(modalId).classList.add("hidden");
  }
  state.mode = "player";
  let prevented = false;
  const pasteHandlers = docListeners.get("paste") || [];
  assert.ok(pasteHandlers.length >= 1);
  pasteHandlers[pasteHandlers.length - 1]({
    clipboardData: { getData: () => "https://www.youtube.com/watch?v=dQw4w9WgXcQ" },
    preventDefault() {
      prevented = true;
    },
  });
  await new Promise((r) => setTimeout(r, 15));

  assert.equal(prevented, true);
  assert.equal(state.liveBooting, true);
  assert.equal(stageEl.classList.contains("is-booting"), true);
  assert.equal(bootOverlay.classList.contains("hidden"), false);
  assert.match(bootBg.src, /i\.ytimg\.com\/vi\/dQw4w9WgXcQ\/hqdefault\.jpg/);
  assert.equal(state.liveWorkActive, true);
  assert.match(transcriptWrap.innerHTML, /live-waiting-skeleton/);

  // 2) resolve 완료 후 attachLiveVideo 호출 시 부트 오버레이 정리
  if (releaseResolve) releaseResolve();
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(state.liveBooting, false);
  assert.equal(bootOverlay.classList.contains("hidden"), true);
  assert.equal(stageEl.classList.contains("is-booting"), false);
});

test("setupCustomPlayerHud wires close buttons for popovers and supports 0.05x micro to 2.00x playback speed controls", () => {
  const { ctx, elements } = bootUiRuntime();
  const getEl = (id) => ctx.document.getElementById(id);
  const makeBtn = (id, dataset = {}) => {
    const node = getEl(id);
    node.dataset = { ...dataset };
    return node;
  };
  const liveVideo = getEl("liveVideo");
  liveVideo.playbackRate = 1.0;
  liveVideo.paused = true;
  liveVideo.ended = false;
  liveVideo.duration = 120;
  liveVideo.currentTime = 0;

  const captionPop = getEl("liveHudCaptionPopover");
  const ttsPop = getEl("liveHudTtsPopover");
  const speedPop = getEl("liveHudSpeedPopover");
  captionPop.classList.add("hidden");
  ttsPop.classList.add("hidden");
  speedPop.classList.add("hidden");

  const p1 = makeBtn("speedPreset05", { speedRate: "0.5" });
  const p2 = makeBtn("speedPreset175", { speedRate: "1.75" });
  const p3 = makeBtn("speedPreset2", { speedRate: "2" });
  speedPop.querySelectorAll = (sel) => (sel === ".cp-speed-preset-btn" ? [p1, p2, p3] : []);

  const speedSlider = getEl("liveHudSpeedSlider");
  speedSlider.value = "1.00";

  const clickEvt = () => ({ stopPropagation() {}, preventDefault() {}, detail: 1 });
  ctx.setupCustomPlayerHud(liveVideo);

  // 1) 자막/더빙 팝업 닫기 버튼(×) 동작 확인
  elements.get("liveHudCaptionModeBtn").listeners.get("click")[0](clickEvt());
  assert.equal(captionPop.classList.contains("hidden"), false);
  elements.get("liveHudCaptionCloseBtn").listeners.get("click")[0](clickEvt());
  assert.equal(captionPop.classList.contains("hidden"), true);

  elements.get("liveHudTtsMenuBtn").listeners.get("click")[0](clickEvt());
  assert.equal(ttsPop.classList.contains("hidden"), false);
  elements.get("liveHudTtsCloseBtn").listeners.get("click")[0](clickEvt());
  assert.equal(ttsPop.classList.contains("hidden"), true);

  // 2) 배속 팝업 열기 -> 0.05 미세 조절 / 슬라이더 / 프리셋(1.75x) / 최대 2.00x 제한 / 1.0x 초기화 / 닫기
  elements.get("liveHudSpeedBtn").listeners.get("click")[0](clickEvt());
  assert.equal(speedPop.classList.contains("hidden"), false);

  elements.get("liveHudSpeedUpBtn").listeners.get("click")[0](clickEvt());
  assert.equal(liveVideo.playbackRate, 1.05);
  assert.equal(elements.get("liveHudSpeedBtn").textContent, "1.05x");
  assert.equal(elements.get("liveHudSpeedReadout").textContent, "1.05x");

  elements.get("liveHudSpeedDownBtn").listeners.get("click")[0](clickEvt());
  assert.equal(liveVideo.playbackRate, 1.0);
  assert.equal(elements.get("liveHudSpeedBtn").textContent, "1.0x");

  speedSlider.value = "1.40";
  speedSlider.listeners.get("input")[0]();
  assert.equal(liveVideo.playbackRate, 1.4);
  assert.equal(elements.get("liveHudSpeedReadout").textContent, "1.40x");

  p2.listeners.get("click")[0](clickEvt());
  assert.equal(liveVideo.playbackRate, 1.75);
  assert.equal(p2.classList.contains("is-active"), true);

  // 2.00x 상한 및 0.25x 하한 스냅 검증
  speedSlider.value = "3.5";
  speedSlider.listeners.get("input")[0]();
  assert.equal(liveVideo.playbackRate, 2.0);
  assert.equal(elements.get("liveHudSpeedBtn").textContent, "2.0x");

  elements.get("liveHudSpeedResetBtn").listeners.get("click")[0](clickEvt());
  assert.equal(liveVideo.playbackRate, 1.0);
  assert.equal(elements.get("liveHudSpeedReadout").textContent, "1.00x");

  elements.get("liveHudSpeedCloseBtn").listeners.get("click")[0](clickEvt());
  assert.equal(speedPop.classList.contains("hidden"), true);
});

test("liveAutoScrollCtrl pauses auto-resume while video is paused and resumes on play when auto-scroll is checked", () => {
  const { ctx } = bootUiRuntime();
  ctx.requestAnimationFrame = () => 1;
  ctx.cancelAnimationFrame = () => {};
  const getEl = (id) => ctx.document.getElementById(id);
  const liveVideo = getEl("liveVideo");
  const autoChk = getEl("liveAutoScroll");
  const wrap = getEl("liveTranscriptWrap");
  const statusEl = getEl("liveAutoScrollStatus");
  const resumeBtn = getEl("liveAutoScrollResumeBtn");
  autoChk.checked = true;
  autoChk.listeners.get("change")[0]({ target: autoChk });
  wrap.clientHeight = 300;
  wrap.scrollHeight = 1200;
  liveVideo.paused = true;
  liveVideo.ended = false;
  ctx.setupCustomPlayerHud(liveVideo);

  const fireWheel = () => wrap.listeners.get("wheel")[0]({ ctrlKey: false, deltaY: 120, deltaX: 0 });

  // 1) 일시정지 상태에서 휠 스크롤 시 '5초 후 자동 복귀' 카운트다운 대신 일시정지 수동 상태만 표시
  fireWheel();
  assert.match(resumeBtn.textContent, /일시정지 · 수동 스크롤 중/);
  assert.equal(statusEl.textContent, "수동 (일시정지)");
  assert.equal(ctx.isLiveAutoScrollReady(), false);

  // 2) 영상이 재생되면 체크박스가 켜져 있으므로 자동 스크롤 복귀로 전환됨
  liveVideo.paused = false;
  (liveVideo.listeners.get("play") || []).forEach((fn) => fn());
  assert.equal(ctx.isLiveAutoScrollReady(), true);
  assert.equal(resumeBtn.textContent, "▶ 자동 스크롤로 복귀했습니다");

  // 3) 재생 중 휠 스크롤 시에는 기존 5초 카운트다운 표시, 일시정지 이벤트 시 카운트다운 중단
  fireWheel();
  assert.match(resumeBtn.textContent, /5초 후 자동 복귀/);
  liveVideo.paused = true;
  (liveVideo.listeners.get("pause") || []).forEach((fn) => fn());
  assert.match(resumeBtn.textContent, /일시정지 · 수동 스크롤 중/);
});

test("setPlayerWideMode toggles appShell single-row cinema header on player mode and restores topbar in batch mode", () => {
  const { ctx, state } = bootUiRuntime();
  ctx.requestAnimationFrame = (fn) => {
    if (typeof fn === "function") fn();
    return 1;
  };
  const getEl = (id) => ctx.document.getElementById(id);
  const appShell = getEl("appShell");
  const playerGrid = getEl("playerGrid");
  const panelToggle = getEl("playerTranscriptToggleBtn");

  state.mode = "player";
  ctx.setPlayerWideMode(true, { persist: false, focusScroll: false });
  assert.equal(appShell.classList.contains("is-wide-mode"), true);
  assert.equal(playerGrid.classList.contains("is-wide-mode"), true);
  assert.equal(panelToggle.getAttribute("aria-expanded"), "false");

  // 일괄 자막 폐기 후에도 플레이어 단일 모드로 와이드 1줄 시네마 바 일관 유지
  ctx.switchMode("player");
  assert.equal(appShell.classList.contains("is-wide-mode"), true);

  panelToggle.listeners.get("click")[0]();
  assert.equal(state.playerWideMode, false);
  assert.equal(appShell.classList.contains("is-wide-mode"), false);
  assert.equal(playerGrid.classList.contains("is-wide-mode"), false);
  assert.equal(panelToggle.getAttribute("aria-expanded"), "true");
});

test("app.js lexicon wiring uses upsertLiveTranscriptCard and submitForm recovers if onAppliedToSession throws", async () => {
  const rootDir = path.resolve(__dirname, "..");
  const appJs = fs.readFileSync(path.join(rootDir, "ui/app.js"), "utf8");
  const indexHtml = fs.readFileSync(path.join(rootDir, "ui/index.html"), "utf8");
  const lexJs = fs.readFileSync(path.join(rootDir, "ui/modules/lexicon-modal.js"), "utf8");

  assert.equal(appJs.includes("upsertLiveSegment"), false);
  assert.equal(appJs.includes("state.liveDetectedLang "), false);
  assert.equal(appJs.includes("liveTtsEngineSelect"), false);
  assert.match(appJs, /upsertLiveTranscriptCard\(seg\)/);
  assert.match(appJs, /state\.liveSessionId\s*\|\|\s*state\.liveExportSessionId\s*\|\|\s*null/);
  assert.match(indexHtml, /\/static\/modules\/lexicon-modal\.js\?v=\d{8}_\d+/);
  assert.match(indexHtml, /\/static\/modules\/bgm-preserver\.js\?v=\d{8}_\d+/);
  assert.match(indexHtml, /\/static\/app\.js\?v=\d{8}_\d+/);
  assert.match(indexHtml, /\/static\/style\.css\?v=\d{8}_\d+/);

  const elems = new Map();
  const getElem = (id) => {
    if (!elems.has(id)) elems.set(id, makeMockElement(id));
    return elems.get(id);
  };
  [
    "lexSrcLangSelect",
    "lexTgtLangSelect",
    "lexSourceTermInput",
    "lexSubtitleTargetInput",
    "lexTtsTargetInput",
    "lexAvoidInput",
    "lexScopeSelect",
    "lexDomainTagInput",
    "lexSaveBtn",
    "lexCancelEditBtn",
    "lexiconModalStatus",
    "lexiconEntriesList",
  ].forEach(getElem);

  getElem("lexSrcLangSelect").value = "en";
  getElem("lexTgtLangSelect").value = "ko";
  getElem("lexSourceTermInput").value = "Context7";
  getElem("lexSubtitleTargetInput").value = "Context 7";
  getElem("lexTtsTargetInput").value = "컨텍스트 세븐";
  getElem("lexScopeSelect").value = "global";

  const fetchCalls = [];
  const ctx = vm.createContext({
    console: { ...console, warn: () => {} },
    setTimeout,
    clearTimeout,
    URLSearchParams,
    URL: { revokeObjectURL: () => {} },
    encodeURIComponent,
    document: {
      getElementById: (id) => elems.get(id) || null,
      createElement: () => makeMockElement("div"),
    },
    fetch: async (url, opts = {}) => {
      fetchCalls.push({ url, method: opts.method || "GET" });
      if (url === "/api/lexicon" && opts.method === "POST") {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            total: 1,
            enabled_total: 1,
            applied: { updated_indices: [1], updated_segments: [{ index: 1 }], tts_invalidate_indices: [1] },
          }),
        };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          items: [{ id: 1, source_lang: "en", target_lang: "ko", source_term: "Context7", subtitle_target: "Context 7", tts_target: "컨텍스트 세븐", enabled: true }],
          total: 1,
          enabled_total: 1,
          feedback_total: 0,
        }),
      };
    },
  });
  ctx.globalThis = ctx;
  vm.runInContext(lexJs, ctx);

  ctx.SubstreamLexicon.initLexiconManager({
    getActiveSessionId: () => "sess_1",
    onAppliedToSession: () => {
      throw new Error("simulated UI error");
    },
  });
  getElem("lexSaveBtn").listeners.get("click")[0]();
  await new Promise((r) => setTimeout(r, 30));

  const statusNode = getElem("lexiconModalStatus");
  assert.match(statusNode.textContent, /저장 완료/);
  assert.equal(statusNode.classList.contains("is-error"), false);
  assert.equal(getElem("lexSourceTermInput").value, "");
  assert.equal(fetchCalls.some((c) => c.url === "/api/lexicon" && c.method === "POST"), true);
  assert.equal(fetchCalls.some((c) => c.url.startsWith("/api/lexicon?") && c.method === "GET"), true);
});

test("liveOverlayCtrl marks active playing subtitle blue (.active-seg) and last-spoken/paused subtitle gray (.recent-seg) mutually exclusively", () => {
  const { ctx, state } = bootUiRuntime();
  ctx.requestAnimationFrame = () => 1;
  ctx.cancelAnimationFrame = () => {};
  const getEl = (id) => ctx.document.getElementById(id);
  const video = getEl("liveVideo");
  const wrap = getEl("liveTranscriptWrap");
  video.getAttribute = (k) => (k === "src" ? "/media/test.mp4" : "");
  video.paused = false;
  video.ended = false;

  const cardsByIdx = new Map();
  wrap.querySelector = (sel) => {
    const m = String(sel || "").match(/data-index="(\d+)"/);
    return m ? (cardsByIdx.get(Number(m[1])) || null) : null;
  };
  [845, 846, 847].forEach((idx) => {
    const c = makeMockElement(`card-${idx}`);
    c.dataset.index = String(idx);
    cardsByIdx.set(idx, c);
  });

  state.liveSegments = [
    { index: 845, start_sec: 1602, end_sec: 1603, source_text: "And there are like", translated_text: "그리고 그런 것들이..." },
    { index: 846, start_sec: 1617, end_sec: 1618, source_text: "Um but I also", translated_text: "음, 근데 내가 또," },
    { index: 847, start_sec: 1618.1, end_sec: 1620, source_text: "to give the impression", translated_text: "적어도 이런 인상은" },
  ];

  const assertExclusive = (expectedActive, expectedRecent) => {
    assert.equal(state.liveActiveSegIndex, expectedActive);
    assert.equal(state.liveRecentSegIndex, expectedRecent);
    for (const [idx, card] of cardsByIdx.entries()) {
      const hasActive = card.classList.contains("active-seg");
      const hasRecent = card.classList.contains("recent-seg");
      assert.equal(hasActive && hasRecent, false, `card ${idx} must never have both active-seg and recent-seg`);
      assert.equal(hasActive, idx === expectedActive, `card ${idx} active-seg`);
      assert.equal(hasRecent, idx === expectedRecent, `card ${idx} recent-seg`);
    }
  };

  const fireSync = () => (video.listeners.get("timeupdate") || []).forEach((fn) => fn());

  // 1) 첫 자막 #845 재생 중 -> 파랑(active-seg)
  video.currentTime = 1602.5;
  (video.listeners.get("play") || []).forEach((fn) => fn());
  assertExclusive(845, null);

  // 2) 긴 침묵 구간(1603 ~ 1617) 진입 -> #845 파랑 해제 후 회색(recent-seg)으로 전환
  video.currentTime = 1609.0;
  fireSync();
  assertExclusive(null, 845);

  // 3) 다음 대사 #846 시작 -> #845 회색 해제, #846 파랑
  video.currentTime = 1617.5;
  fireSync();
  assertExclusive(846, null);

  // 4) 연속 발화(#846 -> #847) -> 회색 거치지 않고 바로 #847 파랑
  video.currentTime = 1618.5;
  fireSync();
  assertExclusive(847, null);

  // 5) 재생 중 일시정지 -> #847 파랑에서 즉시 회색으로 전환
  video.paused = true;
  (video.listeners.get("pause") || []).forEach((fn) => fn());
  assertExclusive(null, 847);

  // 6) 다시 재생 -> #847 회색에서 즉시 파랑으로 복귀
  video.paused = false;
  (video.listeners.get("play") || []).forEach((fn) => fn());
  assertExclusive(847, null);

  // 7) 첫 자막 이전 인트로 구간(10s)으로 탐색 -> 파랑·회색 모두 없음
  video.currentTime = 10.0;
  fireSync();
  assertExclusive(null, null);
});

test("SnapPlayerBgmPreserver keeps ready accompaniment between dub lines and updates mixer labels", async () => {
  const rootDir = path.resolve(__dirname, "..");
  const appJs = fs.readFileSync(path.join(rootDir, "ui/app.js"), "utf8");
  const bgmJs = fs.readFileSync(path.join(rootDir, "ui/modules/bgm-preserver.js"), "utf8");

  // 1) 영상 attach + 세션 확정 직후 BGM 자동 시작 계약 검증
  assert.match(appJs, /state\.liveSessionId\s*=\s*data\.session_id[\s\S]{0,400}ensureBgmPreserver\(\)\?\.syncState\(\)/);
  assert.match(appJs, /disableNativeTracks\(video\);\s*\r?\n\s*ensureBgmPreserver\(\)\?\.syncState\(\)/);
  assert.match(appJs, /"더빙 중 배경음\(BGM\)"/);
  assert.match(appJs, /function setPreserveBgmMode\(/);
  assert.match(appJs, /"quickTtsPreserveBgmChk", "liveHudTtsPreserveBgmChk", "settingsTtsPreserveBgmChk"/);
  assert.match(appJs, /\[data-bgm-mode\]/);

  // 2) bgm-preserver가 보컬 제거 스템 재생 시 더빙 중 덕킹(duckLevel)을 적용하지 않고 video.volume을 그대로 유지하는지 런타임 검증
  let createdAudioEl = null;
  const sandbox = {
    window: {},
    localStorage: { getItem: () => "1", setItem: () => {} },
    document: {
      getElementById: () => null,
      createElement: () => {
        const el = {
          id: "liveBgmAudio",
          style: {},
          dataset: {},
          readyState: 4,
          seeking: false,
          paused: true,
          muted: false,
          volume: 1.0,
          playbackRate: 1.0,
          currentTime: 5.0,
          _attrs: new Map(),
          addEventListener: () => {},
          getAttribute(k) { return this._attrs.get(k) ?? null; },
          removeAttribute(k) { this._attrs.delete(k); },
          set src(v) { this._attrs.set("src", v); },
          load: () => {},
          play: () => { el.paused = false; return Promise.resolve(); },
          pause: () => { el.paused = true; },
        };
        if (!createdAudioEl) createdAudioEl = el;
        return el;
      },
      body: { appendChild: () => {} },
    },
    performance: { now: () => 5000 },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    fetch: async () => ({
      ok: true,
      json: async () => ({
        stem_id: "stem_xyz",
        status: "completed",
        backend_id: "ffmpeg_center_cancel",
        instrumental_url: "/api/audio/separation/stem_xyz/instrumental",
      }),
    }),
  };
  sandbox.window = sandbox;
  vm.runInNewContext(bgmJs, sandbox);

  const video = { muted: false, volume: 0.8, playbackRate: 1.0, currentTime: 5.0, paused: false, ended: false, readyState: 4 };
  let firstDubComplete = false;
  let speaking = false;
  const stemTransitions = [];
  const ctrl = sandbox.SnapPlayerBgmPreserver.createBgmPreserver({
    getVideo: () => video,
    getSessionId: () => "sess_1",
    getVideoPath: () => "C:\\video\\demo.mp4",
    isTtsEnabled: () => true,
    canRouteStem: (alreadyRouted) => firstDubComplete && (alreadyRouted || !speaking),
    setStemOutput: (_audio, audible, immediate) => {
      stemTransitions.push({audible, immediate});
      return true;
    },
  });

  try {
    ctrl.syncState();
    await new Promise((r) => setTimeout(r, 25));
    assert.equal(ctrl.getProgressInfo().phase, "ready");
    assert.equal(ctrl.isActive(), false);
    assert.equal(stemTransitions.some(({audible}) => audible), false);
    firstDubComplete = true;
    speaking = true;
    ctrl.syncPlayback();
    assert.equal(ctrl.isActive(), false);
    speaking = false;
    ctrl.syncPlayback();
    assert.equal(ctrl.isActive(), true);
    assert.deepEqual(stemTransitions.at(-1), {audible: true, immediate: false});
    assert.equal(createdAudioEl.muted, false);
    assert.equal(video.muted, false);
    createdAudioEl.readyState = 1;
    ctrl.syncPlayback();
    assert.equal(ctrl.isActive(), false);
    assert.equal(createdAudioEl.muted, true);
    assert.deepEqual(stemTransitions.at(-1), {audible: false, immediate: true});
    assert.ok(createdAudioEl);
    assert.ok(Math.abs(createdAudioEl.volume - 0.8) < 0.001);

    createdAudioEl.readyState = 4;
    video.currentTime = 5.2;
    createdAudioEl.currentTime = 5.2;
    ctrl.syncPlayback(false);
    assert.equal(ctrl.isActive(), true);
    assert.equal(createdAudioEl.muted, false);
    assert.ok(Math.abs(createdAudioEl.volume - 0.8) < 0.001);
    assert.equal(video.muted, false);
    ctrl.setEnabled(false);
    assert.equal(ctrl.isActive(), false);
  } finally {
    ctrl.destroy();
  }

  // 3) 실시간 WebAudio 보컬 제거(realtimeCancel) 시에도 tts-dubber가 더빙 덕킹을 이중 적용하지 않는지 계약 확인
  const dubberJs = fs.readFileSync(path.join(rootDir, "ui/tts-dubber.js"), "utf8");
  assert.match(dubberJs, /const shouldDuck = Boolean\(enabled && ducked && !realtimeCancel\)/);

  // 4) 믹서 UI에서 보컬 제거 켜짐 시 덕킹 슬라이더 비활성화·'미적용 · 100%'·안내 문구 전환 및 원음 복귀 시 15% 복원 검증
  const { ctx } = bootUiRuntime();
  const ttsChk = ctx.document.getElementById("liveTtsEnabled");
  const duckChannel = ctx.document.getElementById("liveTtsDuckingChannel");
  const duckRange = ctx.document.getElementById("liveTtsDuckingRange");
  const duckVal = ctx.document.getElementById("liveTtsDuckingVal");
  const mixerFoot = ctx.document.getElementById("liveTtsMixerFoot");

  ttsChk.checked = true;
  ctx.setPreserveBgmMode(true, { fromToggle: false });
  assert.equal(duckRange.disabled, true);
  assert.equal(duckRange.value, "100");
  assert.equal(duckVal.textContent, "미적용 · 100%");
  assert.equal(duckChannel.classList.contains("is-ducking-bypassed"), true);
  assert.match(mixerFoot.textContent, /100% 유지/);

  ctx.setPreserveBgmMode(false, { fromToggle: false });
  assert.equal(duckRange.disabled, false);
  assert.equal(duckRange.value, "15");
  assert.equal(duckVal.textContent, "15%");
  assert.equal(duckChannel.classList.contains("is-ducking-bypassed"), false);
});

test("SnapPlayerBgmPreserver handles progressive partial preview and seamless upgrade", async () => {
  const rootDir = path.resolve(__dirname, "..");
  const bgmJs = fs.readFileSync(path.join(rootDir, "ui", "modules", "bgm-preserver.js"), "utf8");
  let pollCount = 0;
  let audioEl = null;
  const phases = [];
  const storage = new Map([["snapplayer.tts.preserve_bgm", "1"]]);
  const sandbox = {
    console,
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    document: {
      getElementById: () => audioEl,
      createElement: (tag) => {
        if (tag !== "audio") return {};
        const el = {
          id: "",
          preload: "auto",
          style: {},
          dataset: {},
          paused: true,
          seeking: false,
          readyState: 4,
          currentTime: 0,
          playbackRate: 1,
          volume: 1,
          muted: false,
          _attrs: new Map(),
          setAttribute(k, v) { this._attrs.set(k, String(v)); },
          addEventListener: () => {},
          getAttribute(k) { return this._attrs.get(k) ?? null; },
          removeAttribute(k) { this._attrs.delete(k); },
          set src(v) { this._attrs.set("src", v); },
          load: () => {},
          play: () => { el.paused = false; return Promise.resolve(); },
          pause: () => { el.paused = true; },
        };
        audioEl = el;
        return el;
      },
      body: { appendChild: () => {} },
    },
    performance: { now: () => 5000 },
    setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 15)),
    clearTimeout,
    setInterval: () => 1,
    clearInterval: () => {},
    fetch: async (url) => {
      if (String(url).includes("/start")) {
        return {
          ok: true,
          json: async () => ({
            stem_id: "stem_prog",
            status: "partial",
            is_partial: true,
            revision: 1,
            ready_start_sec: 0,
            ready_end_sec: 24,
            backend_id: "mel_band_roformer",
            instrumental_url: "/api/audio/separation/stem_prog/instrumental?stage=partial&rev=1",
          }),
        };
      }
      pollCount += 1;
      return {
        ok: true,
        json: async () => ({
          stem_id: "stem_prog",
          status: "completed",
          is_partial: false,
          revision: 2,
          ready_start_sec: 0,
          ready_end_sec: 120,
          backend_id: "mel_band_roformer",
          instrumental_url: "/api/audio/separation/stem_prog/instrumental",
        }),
      };
    },
  };
  sandbox.window = sandbox;
  vm.runInNewContext(bgmJs, sandbox);

  const video = { muted: false, volume: 1.0, playbackRate: 1.0, currentTime: 5.0, paused: false, ended: false, readyState: 4 };
  const ctrl = sandbox.SnapPlayerBgmPreserver.createBgmPreserver({
    getVideo: () => video,
    getSessionId: () => "sess_prog",
    getVideoPath: () => "C:\\video\\long.mp4",
    isTtsEnabled: () => true,
    onStatus: (info) => phases.push(info.phase),
  });

  try {
    ctrl.syncState();
    await new Promise((r) => setTimeout(r, 8));
    assert.ok(phases.includes("partial"));
    assert.equal(ctrl.isActive(), true);

    await new Promise((r) => setTimeout(r, 35));
    assert.ok(pollCount >= 1);
    assert.ok(phases.includes("ready"));
    assert.equal(audioEl.getAttribute("src"), "/api/audio/separation/stem_prog/instrumental");
    assert.equal(ctrl.isActive(), true);
  } finally {
    ctrl.destroy();
  }
});

test("SnapPlayerBgmPreserver cancels pending server separation when toggled off or media changes", async () => {
  const rootDir = path.resolve(__dirname, "..");
  const bgmJs = fs.readFileSync(path.join(rootDir, "ui", "modules", "bgm-preserver.js"), "utf8");
  const calledUrls = [];
  const storage = new Map([["snapplayer.tts.preserve_bgm", "1"]]);
  const sandbox = {
    console,
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    document: {
      getElementById: () => null,
      createElement: () => ({ style: {}, dataset: {}, _attrs: new Map(), setAttribute(k, v) { this._attrs.set(k, String(v)); }, getAttribute(k) { return this._attrs.get(k) ?? null; }, removeAttribute(k) { this._attrs.delete(k); }, addEventListener: () => {}, load: () => {}, play: () => Promise.resolve(), pause: () => {} }),
      body: { appendChild: () => {} },
    },
    performance: { now: () => 5000 },
    setTimeout,
    clearTimeout,
    setInterval: () => 1,
    clearInterval: () => {},
    fetch: async (url) => {
      calledUrls.push(String(url));
      if (String(url).includes("/start")) {
        return {
          ok: true,
          json: async () => ({
            stem_id: "stem_cancel_me",
            status: "running",
            backend_id: "mel_band_roformer",
          }),
        };
      }
      return { ok: true, json: async () => ({ stem_id: "stem_cancel_me", status: "cancelled" }) };
    },
  };
  sandbox.window = sandbox;
  vm.runInNewContext(bgmJs, sandbox);

  const video = { muted: false, volume: 1.0, playbackRate: 1.0, currentTime: 0, paused: true, readyState: 4 };
  const ctrl = sandbox.SnapPlayerBgmPreserver.createBgmPreserver({
    getVideo: () => video,
    getSessionId: () => "sess_cancel",
    getVideoPath: () => "C:\\video\\long.mp4",
    isTtsEnabled: () => true,
  });

  try {
    ctrl.syncState();
    await new Promise((r) => setTimeout(r, 15));
    ctrl.setEnabled(false);
    await new Promise((r) => setTimeout(r, 10));
    assert.ok(calledUrls.includes("/api/audio/separation/stem_cancel_me/cancel"));
  } finally {
    ctrl.destroy();
  }
});

test("SnapPlayerBgmPreserver streams progressPct/etaSec/stageLabel telemetry and UI replaces normal BGM toast popups with chip/timeline/mixer bar", async () => {
  const rootDir = path.resolve(__dirname, "..");
  const bgmJs = fs.readFileSync(path.join(rootDir, "ui", "modules", "bgm-preserver.js"), "utf8");
  const html = fs.readFileSync(path.join(rootDir, "ui", "index.html"), "utf8");
  const appJs = fs.readFileSync(path.join(rootDir, "ui", "app.js"), "utf8");

  // UI DOM 요소 및 중복 토스트 제거 계약 확인
  assert.ok(html.includes('id="liveBgmStatusChip"'));
  assert.ok(html.includes('id="bufferBgmLayer"'));
  assert.ok(html.includes('id="liveTtsBgmProgressWrap"'));
  assert.ok(!appJs.includes('showToast("실시간 보컬 제거 ON"'));
  assert.ok(!appJs.includes('showToast(\n          "AI 반주 선행 재생"'));
  assert.ok(!appJs.includes('showToast("AI BGM 보존 완료"'));
  assert.ok(appJs.includes('BGM 실시간 필터 유지'));

  const pollQueue = [
    {
      stem_id: "stem_prog",
      status: "running",
      backend_id: "mel_band_roformer",
      duration_sec: 120,
      progress_pct: 12.5,
      eta_sec: 42,
      stage_label: "Stage 1 선행 분리",
    },
    {
      stem_id: "stem_prog",
      status: "partial",
      backend_id: "mel_band_roformer",
      duration_sec: 120,
      is_partial: true,
      revision: 1,
      ready_start_sec: 0,
      ready_end_sec: 18,
      progress_pct: 38.0,
      eta_sec: 26,
      stage_label: "AI 반주 롤링 확장",
      instrumental_url: "/api/audio/separation/stem_prog/instrumental?rev=1",
    },
    {
      stem_id: "stem_prog",
      status: "completed",
      backend_id: "mel_band_roformer",
      duration_sec: 120,
      is_partial: false,
      revision: 2,
      ready_start_sec: 0,
      ready_end_sec: 120,
      progress_pct: 100,
      eta_sec: 0,
      stage_label: "전체 AI 분리 완료",
      instrumental_url: "/api/audio/separation/stem_prog/instrumental?rev=2",
    },
  ];
  const statuses = [];
  const storage = new Map([["snapplayer.tts.preserve_bgm", "1"]]);
  const timers = [];
  const sandbox = {
    console,
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    document: {
      getElementById: () => null,
      createElement: () => ({
        style: {},
        dataset: {},
        _attrs: new Map(),
        setAttribute(k, v) { this._attrs.set(k, String(v)); },
        getAttribute(k) { return this._attrs.get(k) ?? null; },
        removeAttribute(k) { this._attrs.delete(k); },
        addEventListener: () => {},
        load: () => {},
        play: () => Promise.resolve(),
        pause: () => {},
      }),
      body: { appendChild: () => {} },
    },
    performance: { now: () => 5000 },
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    fetch: async (url) => {
      if (String(url).includes("/start")) {
        return {
          ok: true,
          json: async () => ({
            stem_id: "stem_prog",
            status: "queued",
            backend_id: "mel_band_roformer",
            duration_sec: 120,
            progress_pct: 0,
            stage_label: "대기 중",
          }),
        };
      }
      const next = pollQueue.shift() || { stem_id: "stem_prog", status: "completed", progress_pct: 100 };
      return { ok: true, json: async () => next };
    },
  };
  sandbox.window = sandbox;
  vm.runInNewContext(bgmJs, sandbox);

  const ctrl = sandbox.SnapPlayerBgmPreserver.createBgmPreserver({
    getVideo: () => ({ muted: false, volume: 1.0, playbackRate: 1.0, currentTime: 2, paused: false, readyState: 4 }),
    getSessionId: () => "sess_prog",
    getVideoPath: () => "C:\\video\\music.mp4",
    isTtsEnabled: () => true,
    onStatus: (info) => statuses.push(info),
  });

  try {
    ctrl.syncState();
    await new Promise((r) => setTimeout(r, 10));
    while (timers.length > 0) {
      const nextFn = timers.shift();
      await nextFn();
    }
    const phases = statuses.map((s) => `${s.phase}:${s.progressPct}:${s.etaSec}`);
    assert.ok(phases.includes("separating:12.5:42"));
    assert.ok(phases.includes("partial:38:26"));
    assert.ok(phases.includes("ready:100:0"));
    const finalInfo = ctrl.getProgressInfo();
    assert.equal(finalInfo.phase, "ready");
    assert.equal(finalInfo.progressPct, 100);
    assert.equal(finalInfo.readyEndSec, 120);
  } finally {
    ctrl.destroy();
  }
});

test("resetWorkspaceToInitial restores chapters, subtitle source bar, BGM chip/layer, search, and count pill to clean initial state", async () => {
  const { ctx, state } = bootUiRuntime();

  // 사전 요소 준비 (초기 DOM 상태 모사)
  const chapterWrap = ctx.document.getElementById("liveChapterWrap");
  const chapterBtnText = ctx.document.getElementById("liveChapterBtnText");
  const sourceBtn = ctx.document.getElementById("liveSourceSwitchBtn");
  const sourceText = ctx.document.getElementById("liveSourceBadgeText");
  const sourceRestored = ctx.document.getElementById("liveSourceRestoredTag");
  const revertBtn = ctx.document.getElementById("liveRevertSourceBtn");
  const bgmChip = ctx.document.getElementById("liveBgmStatusChip");
  const bgmLayer = ctx.document.getElementById("bufferBgmLayer");
  const searchBar = ctx.document.getElementById("liveSearchBar");
  const searchInput = ctx.document.getElementById("liveSearchInput");
  const countPill = ctx.document.getElementById("liveCountPill");

  // 1) 재생/완료 후 오염된 UI 상태 설정
  state.liveVideoPath = "https://www.youtube.com/watch?v=sPGzM3ktJVE";
  state.liveDurationSec = 697;
  state.liveOfficialChapters = [{ start_sec: 0, title: "Intro" }];
  state.liveChapterVideoId = "sPGzM3ktJVE";
  state.liveChapterVariants = [{ source_kind: "ai_summary", lang: "ko" }];
  ctx.setupChaptersForMedia(
    [{ start_sec: 9, title: "AI의 우주 확장과 인간 역할", source: "ai_summary" }],
    { source: "ai_summary", lang: "ko", restored: true, variants: state.liveChapterVariants }
  );
  assert.equal(chapterWrap.classList.contains("hidden"), false);

  ctx.updateLiveSubtitleSourceBar({
    kind: "youtube",
    label: "유튜브 자동 CC (en/json3)",
    restoredFromSave: true,
  });
  state.liveHasPreviousSource = true;
  revertBtn.classList.remove("hidden");
  assert.equal(sourceText.textContent, "유튜브 자동 CC (en/json3)");
  assert.equal(sourceRestored.classList.contains("hidden"), false);

  // BGM ready 상태 모사 (실제 BGM 보존 활성 상태 기준)
  const ttsChk = ctx.document.getElementById("liveTtsEnabled");
  ttsChk.checked = true;
  ctx.setPreserveBgmMode?.(true, { fromToggle: false });
  bgmChip.classList.remove("hidden");
  bgmChip.classList.add("is-ready");
  bgmLayer.classList.remove("hidden");
  bgmLayer.style.width = "100%";

  state.liveSearchQuery = "테스트";
  searchInput.value = "테스트";
  searchBar.classList.remove("hidden");
  countPill.textContent = "271개 자막";

  // 2) 로고 클릭 시 실행되는 resetWorkspaceToInitial() 호출
  await ctx.resetWorkspaceToInitial();

  // 3) 새로고침 초기 상태와 동일하게 복원되었는지 검증
  assert.equal(state.liveVideoPath, "");
  assert.equal(state.liveDurationSec, 0);
  assert.equal(state.liveOfficialChapters.length, 0);
  assert.equal(state.liveChapterVariants.length, 0);
  assert.equal(state.liveChapterVideoId, "");
  assert.equal(state.liveChapterSource, "");
  assert.equal(chapterWrap.classList.contains("hidden"), true);
  assert.equal(chapterBtnText.textContent, "00:00 · 챕터");

  assert.equal(sourceBtn.dataset.sourceKind, "idle");
  assert.equal(sourceText.textContent, "대기 중");
  assert.equal(sourceRestored.classList.contains("hidden"), true);
  assert.equal(revertBtn.classList.contains("hidden"), true);
  assert.equal(state.liveHasPreviousSource, false);

  assert.equal(bgmLayer.classList.contains("hidden"), true);
  assert.equal(bgmLayer.style.width, "0%");
  assert.equal(bgmChip.classList.contains("is-ready"), false);
  assert.equal(ctx.document.getElementById("liveWorkMetaBox").classList.contains("hidden"), true);

  assert.equal(state.liveSearchQuery, "");
  assert.equal(searchInput.value, "");
  assert.equal(searchBar.classList.contains("hidden"), true);
  assert.equal(countPill.textContent, "0");
  assert.equal(
    ctx.document.getElementById("liveStatusMessage").textContent,
    "영상을 선택하거나 드래그해서 놓으면 즉시 자막을 생성하며 재생합니다."
  );
});

test("createSummaryController defaults to compact 1-2 line TOC view and toggles detailed view cleanly", () => {
  const rootDir = path.resolve(__dirname, "..");
  const modalJs = fs.readFileSync(path.join(rootDir, "ui", "modules", "summary-modal.js"), "utf8");
  const storage = new Map();
  const wrapEl = { innerHTML: "", querySelectorAll: () => [], querySelector: () => null };
  const sandbox = {
    console,
    window: {
      localStorage: {
        getItem: (k) => (storage.has(k) ? storage.get(k) : null),
        setItem: (k, v) => storage.set(k, String(v)),
      },
    },
    escapeHtml: (v) => String(v ?? ""),
    formatClock: (sec) => {
      const s = Math.max(0, Math.round(Number(sec) || 0));
      return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    },
    buildSummaryLangSelectHtml: () => '<select class="summary-lang-select"></select>',
    applySummaryToolbarSelectChange: () => {},
    showToast: () => {},
    copyTextToClipboard: async () => true,
  };
  vm.runInNewContext(modalJs, sandbox);

  const ctrl = sandbox.createSummaryController({
    scope: "live",
    summaryWrapEl: wrapEl,
    getSegments: () => [],
    getMeta: () => ({ outputTargetLang: "ko" }),
    onJumpToTime: () => {},
    onJumpToTranscript: () => {},
  });
  ctrl.summary = {
    title: "촬영 전략 요약",
    category: "튜토리얼",
    overview: "핵심 촬영 전략을 다룹니다.",
    keywords: ["흑백 촬영", "구도"],
    takeaways: ["핵심 결론 문장"],
    duration_sec: 600,
    segment_count: 200,
    generator_mode: "ai",
    model_name: "Qwen3-4B",
    timeline: [
      {
        index: 1,
        start_sec: 5,
        end_sec: 66,
        title: "정오 흑백 활용",
        summary: "정오 강한 빛을 흑백으로 전환",
        key_points: ["포드 트랜짓 100km당 8.3리터"],
      },
    ],
  };

  ctrl.render();
  assert.equal(ctrl.viewMode, "compact");
  assert.ok(wrapEl.innerHTML.includes("summary-timeline-item is-compact"));
  assert.ok(!wrapEl.innerHTML.includes("포드 트랜짓 100km당 8.3리터"));
  assert.ok(!wrapEl.innerHTML.includes("summary-takeaways-card"));
  assert.ok(!wrapEl.innerHTML.includes("summary-keyword-row"));

  ctrl.setViewMode("detailed");
  assert.equal(ctrl.viewMode, "detailed");
  assert.equal(storage.get("snapplayer.summary.view_mode"), "detailed");
  assert.ok(wrapEl.innerHTML.includes("포드 트랜짓 100km당 8.3리터"));
  assert.ok(wrapEl.innerHTML.includes("summary-takeaways-card"));
  assert.ok(wrapEl.innerHTML.includes("summary-keyword-row"));
});

test("SubstreamLexicon supports 3-intent payload resolution, token chips, scan/quick-add markup, and correction hover popover", () => {
  const repoRoot = path.resolve(__dirname, "..");
  const indexHtml = fs.readFileSync(path.join(repoRoot, "ui/index.html"), "utf8");
  const lexJs = fs.readFileSync(path.join(repoRoot, "ui/modules/lexicon-modal.js"), "utf8");

  for (const id of [
    "dictPopAddLexiconBtn",
    "lexScanUnhandledBtn",
    "lexScanPanel",
    "lexContextBanner",
    "lexIntentTabs",
    "lexAdvancedDetails",
    "lexImpactBadge",
    "correctionHoverPopover",
  ]) {
    assert.ok(indexHtml.includes(id), `Expected markup id ${id} in ui/index.html`);
  }

  const lexCtx = vm.createContext({
    console,
    setTimeout,
    clearTimeout,
    document: { getElementById: () => null },
  });
  lexCtx.globalThis = lexCtx;
  vm.runInContext(lexJs, lexCtx);

  const tokens = lexCtx.SubstreamLexicon.buildTokenChips("Try Gemini 4 with LangGraph today.", { isSource: true });
  assert.ok(tokens.includes("Gemini 4"));
  assert.ok(tokens.includes("LangGraph"));

  assert.equal(
    lexCtx.SubstreamLexicon.inferLexiconIntent({ source_term: "Mythos", subtitle_target: "Mythos", tts_target: "미도스" }),
    "tts_only"
  );
  assert.equal(
    lexCtx.SubstreamLexicon.inferLexiconIntent({ source_term: "wide angle", subtitle_target: "광각", tts_target: "" }),
    "subtitle_only"
  );

  const ttsOnlyResolved = lexCtx.SubstreamLexicon.resolveFormPayloadByIntent(
    { source_term: "Mythos", subtitle_target: "", tts_target: "미도스" },
    "tts_only"
  );
  assert.equal(ttsOnlyResolved.subtitle_target, "Mythos");
  assert.equal(ttsOnlyResolved.tts_target, "미도스");

  const subOnlyResolved = lexCtx.SubstreamLexicon.resolveFormPayloadByIntent(
    { source_term: "wide angle", subtitle_target: "광각", tts_target: "딴소리" },
    "subtitle_only"
  );
  assert.equal(subOnlyResolved.subtitle_target, "광각");
  assert.equal(subOnlyResolved.tts_target, "");

  // app.js 교정 이력 + 호버 상세 팝오버 검증
  const { ctx, state } = bootUiRuntime();
  const hoverPop = ctx.document.getElementById("correctionHoverPopover");
  const badgeEl = makeMockElement("badge");
  badgeEl.getBoundingClientRect = () => ({ left: 100, right: 240, top: 100, bottom: 120 });
  state.liveSegments = [
    {
      index: 7,
      source_text: "Try Gemini 4.",
      translated_text: "제미나이 4를 써보세요.",
      corrections: [],
    },
  ];
  ctx.recordSegCorrection(state.liveSegments[0], {
    kind: "lexicon",
    label: "사전 교정",
    before: "제미니 4를 써보세요.",
    after: "제미나이 4를 써보세요.",
    rules: ["Gemini 4 → 제미나이 4"],
  });
  ctx.showCorrectionHoverPopover(badgeEl, 7);
  assert.equal(hoverPop.classList.contains("hidden"), false);
  assert.ok(hoverPop.innerHTML.includes("Gemini 4 → 제미나이 4"));
  assert.ok(hoverPop.innerHTML.includes("<del>제미니</del>"));
  assert.ok(hoverPop.innerHTML.includes("<ins>제미나이</ins>"));
  ctx.hideCorrectionHoverPopover();
  assert.equal(hoverPop.classList.contains("hidden"), true);
});

test("formatTranscriptCardDisplayText merges 2-line subtitle breaks cleanly and syncCardCorrectionTag disables duplicate native/custom tooltip", () => {
  const { ctx } = bootUiRuntime();
  assert.equal(
    ctx.formatTranscriptCardDisplayText("하지만 이제 심해 동물들을\n찾을 새로운 방법도 생겼어요."),
    "하지만 이제 심해 동물들을 찾을 새로운 방법도 생겼어요."
  );
  // 화자 구분 대시(-) 목록 개행은 보존
  assert.equal(
    ctx.formatTranscriptCardDisplayText("- 안녕하세요\n- 반갑습니다"),
    "- 안녕하세요\n- 반갑습니다"
  );

  const badge = makeMockElement("idxBadge");
  badge.classList.add("hint-text");
  const card = {
    querySelector(sel) {
      return sel === ".transcript-card-head .hint-text" ? badge : null;
    },
  };
  ctx.syncCardCorrectionTag(card, {
    index: 19,
    corrections: [{ kind: "refined", label: "AI 문맥 검수", before: "전 문장", after: "후 문장", rules: [] }],
  });
  assert.equal(badge.classList.contains("has-correction-info"), true);
  assert.equal(badge.getAttribute("data-tooltip-disabled"), "true");
  assert.ok(!badge.getAttribute("title"));
});

test("readClipboardRawTextSafe uses desktop bridge and /api/system/clipboard first without triggering navigator.clipboard permission popup", async () => {
  let promptCalls = 0;
  const { ctx } = bootUiRuntime({
    fetchImpl: async (url) => {
      if (url === "/api/system/clipboard") {
        return { ok: true, json: async () => ({ ok: true, text: "https://youtube.com/shorts/abc123XYZ_-" }) };
      }
      return { ok: true, json: async () => ({}) };
    },
  });
  ctx.navigator.clipboard = {
    readText: async () => {
      promptCalls += 1;
      return "should-not-call";
    },
  };
  const clip = await ctx.readClipboardRawTextSafe();
  assert.equal(clip, "https://youtube.com/shorts/abc123XYZ_-");
  assert.equal(promptCalls, 0);
});

test("applySubtitleFontSetting updates dataset/CSS variable/HUD select and persists, and official vs AI chapter & summary themes switch blue/violet", () => {
  const lsStore = new Map();
  const { ctx, elements } = bootUiRuntime();
  ctx.window.localStorage = {
    getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
    setItem: (k, v) => lsStore.set(k, String(v)),
  };
  const cssProps = new Map();
  ctx.document.documentElement.style.setProperty = (k, v) => cssProps.set(k, v);
  assert.equal(ctx.document.documentElement.dataset.subFont, "suite");
  ctx.applySubtitleFontSetting("maruburi");
  assert.equal(ctx.document.documentElement.dataset.subFont, "maruburi");
  assert.equal(cssProps.get("--sub-font-family"), "var(--sub-font-maruburi)");
  assert.equal(elements.get("liveHudSubFontSelect").value, "maruburi");

  ctx.savePlayerSettings();
  ctx.applySubtitleFontSetting("pretendard");
  ctx.loadSavedPlayerSettings();
  assert.equal(ctx.document.documentElement.dataset.subFont, "maruburi");

  const wrap = ctx.document.getElementById("liveChapterWrap");
  ctx.setupChaptersForMedia([{ start_sec: 10, title: "Intro" }], { source: "official", skipAutoTranslate: true });
  assert.equal(wrap.classList.contains("is-official-chapters"), true);
  assert.equal(wrap.classList.contains("is-generated-chapters"), false);

  ctx.setupChaptersForMedia([{ start_sec: 10, title: "AI Intro" }], { source: "ai_summary", skipAutoTranslate: true });
  assert.equal(wrap.classList.contains("is-generated-chapters"), true);
  assert.equal(wrap.classList.contains("is-official-chapters"), false);

  // 요약 타임라인 AI vs 비AI 테마 전환 검증
  const sumBtn = makeMockElement("liveTabSummaryBtn");
  const sumBadge = makeMockElement("liveSummaryTabBadge");
  const sumWrap = makeMockElement("liveSummaryWrap");
  const sumCtrl = ctx.createSummaryController({
    scope: "live",
    panelEl: makeMockElement("panelEl"),
    primaryTabBtnEl: makeMockElement("primBtn"),
    summaryTabBtnEl: sumBtn,
    badgeEl: sumBadge,
    primaryWrapEl: makeMockElement("primWrap"),
    summaryWrapEl: sumWrap,
    getMeta: () => ({}),
    getSegments: () => [],
    isVisible: () => true,
  });
  sumCtrl.summary = { generator_mode: "ai", title: "AI 요약", overview: "요약", timeline: [{ start_sec: 0, title: "서론", summary: "내용" }], keywords: [] };
  sumCtrl.render();
  assert.equal(sumBtn.classList.contains("is-ai-theme"), true);
  assert.equal(sumBadge.classList.contains("is-ai-theme"), true);
  assert.equal(sumWrap.classList.contains("is-ai-theme"), true);

  sumCtrl.summary = { generator_mode: "extractive", title: "구조 요약", overview: "요약", timeline: [{ start_sec: 0, title: "서론", summary: "내용" }], keywords: [] };
  sumCtrl.render();
  assert.equal(sumBtn.classList.contains("is-ai-theme"), false);
  assert.equal(sumBadge.classList.contains("is-ai-theme"), false);
  assert.equal(sumWrap.classList.contains("is-ai-theme"), false);
});

test("subtitle background opacity persists, including the transparent setting", () => {
  const { ctx, elements } = bootUiRuntime();
  const storage = new Map();
  ctx.window.localStorage = {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
  };
  const cssProps = new Map();
  ctx.document.documentElement.style.setProperty = (key, value) => cssProps.set(key, value);
  const slider = elements.get("playerSubBgOpacity");
  assert.equal(slider.value, "50");
  slider.value = "0";
  slider.listeners.get("input")[0]({ target: slider });
  assert.equal(elements.get("playerSubBgOpacityValue").textContent, "0%");
  assert.equal(cssProps.get("--sub-bg-opacity"), "0");

  ctx.applyPlayerDisplaySettings({});
  assert.equal(cssProps.get("--sub-bg-opacity"), "0.5");
  ctx.loadSavedPlayerSettings();
  assert.equal(slider.value, "0");
});

test("subtitle background blur and presets sync across HUD and settings and persist", () => {
  const { ctx, elements } = bootUiRuntime();
  const storage = new Map();
  ctx.window.localStorage = {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
  };
  const cssProps = new Map();
  ctx.document.documentElement.style.setProperty = (key, value) => cssProps.set(key, value);

  const hudOpacity = elements.get("liveHudSubBgOpacity");
  const settingsOpacity = elements.get("playerSubBgOpacity");
  const hudBlur = elements.get("liveHudSubBgBlur");
  const settingsBlur = elements.get("playerSubBgBlur");

  ctx.applyPlayerDisplaySettings({});
  assert.equal(cssProps.get("--sub-bg-opacity"), "0.5");
  assert.equal(cssProps.get("--sub-bg-blur"), "6px");
  assert.equal(ctx.document.documentElement.dataset.subBgBlur, "30");
  assert.equal(hudOpacity.value, "50");
  assert.equal(hudBlur.value, "30");

  hudOpacity.value = "0";
  hudOpacity.listeners.get("input")[0]({ target: hudOpacity });
  assert.equal(settingsOpacity.value, "0");
  assert.equal(elements.get("playerSubBgOpacityValue").textContent, "0%");
  assert.equal(elements.get("liveHudSubBgOpacityValue").textContent, "0%");
  assert.equal(cssProps.get("--sub-bg-opacity"), "0");

  hudBlur.value = "70";
  hudBlur.listeners.get("input")[0]({ target: hudBlur });
  assert.equal(settingsBlur.value, "70");
  assert.equal(elements.get("playerSubBgBlurValue").textContent, "70%");
  assert.equal(elements.get("liveHudSubBgBlurValue").textContent, "70%");
  assert.equal(cssProps.get("--sub-bg-blur"), "14px");
  assert.equal(ctx.document.documentElement.dataset.subBgBlur, "70");

  ctx.applyPlayerDisplaySettings({ subBgStyle: "clear" });
  assert.equal(cssProps.get("--sub-bg-opacity"), "0");
  assert.equal(cssProps.get("--sub-bg-blur"), "0px");
  assert.equal(ctx.document.documentElement.dataset.subBgBlur, "0");

  ctx.loadSavedPlayerSettings();
  assert.equal(settingsOpacity.value, "0");
  assert.equal(hudOpacity.value, "0");
  assert.equal(settingsBlur.value, "70");
  assert.equal(hudBlur.value, "70");
  assert.equal(cssProps.get("--sub-bg-blur"), "14px");
});

test("the player bar BGM toggle can be switched off and back on and respects its visibility preference", () => {
  const { ctx, elements } = bootUiRuntime();
  const storage = new Map();
  ctx.window.localStorage = {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
  };
  vm.runInContext(`
    let bgmEnabled = true;
    liveBgmPreserver = {
      isEnabled: () => bgmEnabled,
      setEnabled: (enabled) => { bgmEnabled = enabled; },
      isActive: () => true,
      getProgressInfo: () => ({ phase: "ready" }),
    };
    let dubbingEnabled = true;
    liveTtsDubber = {
      isEnabled: () => dubbingEnabled,
      setEnabled: (enabled) => { dubbingEnabled = enabled; },
      syncMediaRouting() {},
    };
  `, ctx);
  ctx.syncPreserveBgmControls();
  const preference = elements.get("settingsShowBgmStatusChip");
  const chip = elements.get("liveBgmStatusChip");
  const badge = elements.get("liveTtsBgmModeBadge");
  const overlaySwitch = elements.get("liveHudTtsPreserveBgmChk");
  assert.equal(chip.classList.contains("hidden"), false);
  assert.equal(chip.getAttribute("aria-pressed"), "true");
  chip.listeners.get("click")[0]();
  assert.equal(chip.getAttribute("aria-pressed"), "false");
  assert.equal(chip.classList.contains("hidden"), false);
  assert.equal(overlaySwitch.checked, false);
  chip.listeners.get("click")[0]();
  assert.equal(chip.getAttribute("aria-pressed"), "true");
  assert.equal(overlaySwitch.checked, true);

  vm.runInContext("liveTtsDubber.setEnabled(false)", ctx);
  ctx.syncPreserveBgmControls();
  assert.equal(chip.disabled, true);
  assert.equal(chip.getAttribute("aria-pressed"), "false");
  assert.match(chip.title, /한국어 더빙을 켜면/);
  chip.listeners.get("click")[0]();
  assert.equal(overlaySwitch.checked, true);
  vm.runInContext("liveTtsDubber.setEnabled(true)", ctx);
  ctx.syncPreserveBgmControls();
  assert.equal(chip.disabled, false);
  assert.equal(chip.getAttribute("aria-pressed"), "true");

  preference.checked = false;
  preference.listeners.get("change")[0]();
  assert.equal(chip.classList.contains("hidden"), true);
  assert.equal(badge.classList.contains("hidden"), false);
  assert.equal(overlaySwitch.checked, true);

  ctx.applyPlayerDisplaySettings({});
  assert.equal(chip.classList.contains("hidden"), false);
  ctx.loadSavedPlayerSettings();
  assert.equal(preference.checked, false);
  assert.equal(chip.classList.contains("hidden"), true);
});

test("active work stays in the toolbar and reprocessing is available from More", () => {
  const { ctx, state, elements } = bootUiRuntime();
  const button = elements.get("playerWorkActionBtn");
  const { document } = ctx;
  const label = document.getElementById("playerWorkActionLabel");
  const reprocess = document.getElementById("playerReprocessBtn");
  const actions = [];
  ctx.stopLiveSession = (notify) => actions.push(["stop", notify]);
  ctx.openReprocessModal = () => actions.push(["reprocess"]);
  const click = () => button.listeners.get("click")[0]({ currentTarget: button });

  ctx.syncPlayerWorkAction();
  assert.equal(button.classList.contains("hidden"), true);
  state.liveVideoPath = "test.mp4";
  state.liveStarting = true;
  ctx.syncPlayerWorkAction();
  assert.equal(label.textContent, "준비 중");
  assert.equal(button.disabled, true);
  click();
  assert.deepEqual(actions, []);

  state.liveSessionId = "test-session";
  state.liveStarting = false;
  ctx.syncPlayerWorkAction();
  assert.equal(label.textContent, "중단");
  assert.equal(button.disabled, false);
  click();
  state.liveCompleted = true;
  ctx.syncPlayerWorkAction();
  assert.equal(button.classList.contains("hidden"), true);
  assert.equal(reprocess.disabled, false);
  reprocess.listeners.get("click")[0]();
  assert.deepEqual(actions, [["stop", true], ["reprocess"]]);
});

test("player splitter resizes by pointer and keyboard, persists the ratio, and resets to the default", () => {
  const { ctx, elements } = bootUiRuntime();
  const grid = elements.get("playerGrid");
  const handle = elements.get("playerSplitHandle");
  const transcript = elements.get("playerTranscriptPanel");
  const storage = new Map();
  const storageKey = "snapplayer.transcriptWidthPercent.v1";
  ctx.window.localStorage = {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key),
  };
  grid.clientWidth = 1400;
  handle.offsetWidth = 12;
  handle.setPointerCapture = () => {};
  let width = 420;
  grid.style.setProperty = (_, value) => { width = parseFloat(value) * 14; };
  grid.style.removeProperty = () => { width = 420; };
  transcript.getBoundingClientRect = () => ({ width });
  ctx.window.getComputedStyle = () => ({
    getPropertyValue: (key) => key === "--transcript-min-width" ? "320px" : "45%",
  });
  const fire = (name, detail = {}) => handle.listeners.get(name)[0]({
    pointerId: 1, preventDefault() {}, stopPropagation() {}, ...detail,
  });

  fire("pointerdown", { button: 0, clientX: 980 });
  fire("pointermove", { clientX: 910 });
  assert.equal(handle.getAttribute("aria-valuenow"), "35");
  fire("pointerup");
  assert.equal(storage.get(storageKey), "35");

  fire("keydown", { key: "End" });
  assert.equal(handle.getAttribute("aria-valuenow"), "45");
  assert.equal(storage.get(storageKey), "45");
  fire("dblclick");
  assert.equal(handle.getAttribute("aria-valuenow"), "30");
  assert.equal(storage.has(storageKey), false);
});

test("opening a local file skips startup dubbing wait and plays after a late preview source", async () => {
  let previewReady;
  const { ctx, elements, state } = bootUiRuntime({
    fetchImpl: () => new Promise((resolve) => { previewReady = resolve; }),
  });
  const video = elements.get("liveVideo");
  state.liveVideoPath = "test.mp4";
  state.livePreviewPrepToken = 1;
  state.liveSessionId = "session";
  elements.get("liveTtsEnabled").checked = true;
  let plays = 0;
  video.play = async () => { plays++; };
  Object.defineProperty(video, "src", {
    set: (src) => video.setAttribute("src", src),
    get: () => video.getAttribute("src"),
  });
  const preparing = ctx.prepareAndAttachLocalPreview(video, state.liveVideoPath, 1);
  ctx.startFirstDubGatedPlayback({ video, sessionId: "session" });
  assert.equal(state.liveStartupMetrics.gateReason, "local_playback_first");
  assert.equal(plays, 0);
  assert.equal(state.livePendingPreviewPlay, true);
  previewReady({ ok: true, json: async () => ({ state: "ready" }) });
  await preparing;
  assert.equal(plays, 1);
  assert.equal(state.livePendingPreviewPlay, false);
});

test("playback feedback offers a retry after a stall and clears on real progress", () => {
  const { ctx, elements } = bootUiRuntime();
  const video = makeMockElement("testVideo");
  const timers = new Map();
  let timerId = 0;
  ctx.setTimeout = (fn, ms) => { timers.set(++timerId, { fn, ms }); return timerId; };
  ctx.clearTimeout = (id) => timers.delete(id);
  video.paused = false;
  let retryCalls = 0;
  video.pause = () => { video.paused = true; };
  video.play = async () => { video.paused = false; retryCalls++; };
  const feedback = ctx.bindLivePlaybackFeedback(video);
  const notice = elements.get("livePlaybackNotice");
  const message = elements.get("livePlaybackNoticeText");
  const retry = elements.get("livePlaybackRetryBtn");

  feedback.setGate(true);
  assert.equal(retry.textContent, "지금 재생");
  feedback.setGate(false);
  [...timers.values()].find(({ ms }) => ms === 850).fn();
  assert.equal(message.textContent, "재생을 시작하는 중…");
  assert.equal(retry.classList.contains("hidden"), true);
  [...timers.values()].find(({ ms }) => ms === 4200).fn();
  assert.equal(retry.textContent, "다시 재생");
  assert.equal(retry.classList.contains("hidden"), false);

  retry.listeners.get("click").at(-1)();
  assert.equal(retryCalls, 1);
  video.currentTime = 0.25;
  video.listeners.get("timeupdate")[0]();
  assert.equal(notice.classList.contains("hidden"), true);
});

test("desktop restores the split ratio from its profile even with empty browser storage", async () => {
  const { ctx, elements } = bootUiRuntime();
  const writes = [];
  const css = new Map();
  const grid = elements.get("playerGrid");
  const handle = elements.get("playerSplitHandle");
  grid.style.setProperty = (key, value) => css.set(key, value);
  grid.style.removeProperty = (key) => css.delete(key);
  ctx.pywebview = { api: {
    get_player_split: async () => ({ saved: true, percent: 36.25 }),
    save_player_split: async (percent) => { writes.push(percent); return true; },
  } };
  const flush = ctx.bindPlayerSplitHandle();
  await new Promise(setImmediate);
  assert.equal(css.get("--transcript-width"), "36.25%");
  handle.listeners.get("dblclick").at(-1)();
  assert.equal(await flush(), true);
  assert.deepEqual(writes, [null]);
  assert.equal(css.has("--transcript-width"), false);
});

test("clipboard video preview keeps the newest link through slow lookups and a stale open click", async () => {
  const file = path.join(__dirname, "..", "ui", "modules", "clipboard-youtube.js");
  const nodes = Object.fromEntries(
    ["panel", "title", "detail", "thumbnail", "openButton", "dismissButton", "preference"]
      .map((key) => [key, makeMockElement(key)])
  );
  const timers = new Map();
  const requests = [];
  const opened = [];
  let text = "";
  let id = 0;
  const sandbox = {
    URL, AbortController,
    document: { addEventListener() {} },
    setInterval() {},
    setTimeout: (fn) => { timers.set(++id, fn); return id; },
    clearTimeout: (key) => timers.delete(key),
    fetch: (url, { signal }) => new Promise((respond) => requests.push({ url, signal, respond })),
    addEventListener() {},
    localStorage: { getItem: () => null },
  };
  sandbox.window = sandbox;
  vm.runInNewContext(fs.readFileSync(file, "utf8"), sandbox);
  const feature = sandbox.SnapPlayerClipboardYouTube;
  const video = feature.findLastYouTubeVideo(
    "https://youtu.be/abcdefghijk https://www.youtube.com/shorts/12345678901?si=tracking"
  );
  assert.equal(video.url, "https://www.youtube.com/shorts/12345678901");
  assert.equal(feature.findLastYouTubeVideo("https://youtube.com.example/watch?v=abcdefghijk"), null);
  assert.equal(feature.findLastYouTubeVideo("https://www.youtube.com/playlist?list=PLAYLIST"), null);

  const preview = feature.bind({
    ...nodes,
    read: async () => text,
    canRead: () => true,
    canShow: () => true,
    canOpen: () => true,
    currentPath: () => "",
    open: (url) => opened.push(url),
  });
  const runLookup = () => {
    const [key, fn] = [...timers].at(-1);
    timers.delete(key);
    return fn();
  };
  const reply = (request, title) => request.respond({ ok: true, json: async () => ({ title }) });
  await preview.scan();
  text = "https://youtu.be/abcdefghijk";
  await preview.scan();
  const oldLookup = runLookup();
  text = video.url;
  await preview.scan();
  const metaReqs = () => requests.filter((r) => String(r.url).includes("metadata-preview"));
  assert.equal(metaReqs()[0].signal.aborted, true);
  const newLookup = runLookup();
  await new Promise(setImmediate);
  reply(metaReqs()[1], "Latest title");
  await newLookup;
  reply(metaReqs()[0], "Old title");
  await oldLookup;
  await new Promise(setImmediate);
  assert.equal(nodes.title.textContent, "Latest title");

  const clickOpen = nodes.openButton.listeners.get("click")[0];
  text = "https://www.youtube.com/watch?v=zyxwvutsrqp";
  await clickOpen();
  assert.deepEqual(opened, []);
  await clickOpen();
  assert.deepEqual(opened, ["https://www.youtube.com/watch?v=zyxwvutsrqp"]);
  assert.equal(nodes.panel.classList.contains("hidden"), true);
});

test("chapter menu follows the active source theme when switching between official and AI chapters", () => {
  const { ctx, state } = bootUiRuntime();
  state.liveChapters = [{ start_sec: 12, title: "Test chapter", summary: "Summary" }];
  const list = ctx.document.getElementById("liveChapterMenuList");
  for (const [source, aiTheme] of [["official", false], ["ai_summary", true], ["extractive_summary", true], ["official", false]]) {
    state.liveChapterSource = source;
    ctx.renderChapterMenuList();
    assert.equal(list.classList.contains("is-ai-theme"), aiTheme);
    assert.equal(list.children[0].classList.contains("is-active"), true);
    assert.equal(list.children[0].children[0].textContent, "00:12");
  }
});

test("recent thumbnails use one image identity for watch and Shorts URLs", () => {
  const { ctx } = bootUiRuntime();
  const watch = "https://www.youtube.com/watch?v=MW_OU5duS3w&t=10";
  const shorts = "https://www.youtube.com/shorts/MW_OU5duS3w";
  const image = makeMockElement("thumbnail");
  const slot = makeMockElement("slot");
  slot.querySelector = () => image;
  ctx.syncRecentThumbnail(slot, watch, { prepare: true });
  const url = new URL(image.src, "http://localhost");
  assert.equal(url.searchParams.get("path"), "https://www.youtube.com/watch?v=MW_OU5duS3w");
  assert.equal(url.searchParams.get("prepare"), "true");
  image.onload();
  ctx.syncRecentThumbnail(slot, shorts, { prepare: true });
  assert.equal(slot.classList.contains("has-image"), true);
  assert.equal(ctx.recentMediaKey(watch), ctx.recentMediaKey(shorts));
  assert.match(ctx.formatRecentSubMeta({
    uploader: "Test channel", is_youtube: true, playback_sec: 35, duration_sec: 300,
    is_completed: true, segment_count: 96,
  }), /^Test channel · 00:35부터 이어보기 · 자막 완료/);
});

test("vertical player layout requires a 16:9 video and room for controls and subtitles", () => {
  const { ctx } = bootUiRuntime();
  const layout = { width: 1070, frameInset: 10, controlsHeight: 116, rowGap: 6 };
  assert.equal(ctx.canStackPlayerLayout({ ...layout, height: 590 }), false);
  assert.equal(ctx.canStackPlayerLayout({ ...layout, height: 938 }), false);
  assert.equal(ctx.canStackPlayerLayout({ ...layout, height: 939 }), true);
  assert.equal(ctx.canStackPlayerLayout({ ...layout, height: 939, controlsHeight: 140 }), false);
  assert.equal(ctx.canStackPlayerLayout({ ...layout, width: 1160, height: 1200 }), false);
});

test("subtitle sizing scales with the rendered image and shares the user setting across layouts", () => {
  const lsStore = new Map();
  const { ctx, elements, docListeners } = bootUiRuntime();
  ctx.window.localStorage = {
    getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
    setItem: (k, v) => lsStore.set(k, String(v)),
  };

  const scale = ctx.computeVideoSubtitleScale;
  assert.equal(scale(1040, 520, 2), 1);
  assert.equal(scale(1040, 900, 2), 1, "letterboxing does not enlarge subtitles");
  assert.ok(scale(2080, 1040, 2) > 1.4 && scale(2080, 1040, 2) < 1.65);
  assert.equal(scale(3840, 2160), 1.65);
  assert.equal(scale(220, 150), 0.75);

  const stage = ctx.document.getElementById("liveVideoStage");
  const overlay = ctx.document.getElementById("liveSubtitleOverlay");
  const slider = ctx.document.getElementById("liveSubSizeSlider");
  const pctBtn = ctx.document.getElementById("liveSubSizePctBtn");
  ctx.document.fullscreenElement = null;

  const fireSlider = (pct) => {
    slider.value = String(pct);
    const listeners = elements.get("liveSubSizeSlider")?.listeners?.get("input") || [];
    listeners.forEach((fn) => fn({ target: slider }));
  };
  const fireFsChange = () => {
    (docListeners.get("fullscreenchange") || []).forEach((fn) => fn({}));
  };

  assert.equal(pctBtn.textContent, "149%");
  fireSlider(140);
  assert.equal(pctBtn.textContent, "140%");
  ctx.setPlayerWideMode(true, { persist: false, focusScroll: false });
  fireFsChange();
  assert.equal(pctBtn.textContent, "140%");

  stage.classList.add("is-pseudo-fullscreen");
  fireFsChange();
  assert.equal(pctBtn.textContent, "140%");
  fireSlider(115);
  assert.equal(pctBtn.textContent, "115%");

  stage.classList.remove("is-pseudo-fullscreen");
  fireFsChange();
  assert.equal(pctBtn.textContent, "115%");
  assert.equal(slider.value, "115");
  pctBtn.listeners.get("click")[0]();
  assert.equal(slider.value, "149");
  assert.ok(overlay);
});

test("bgm-preserver deduplicates concurrent start calls, sends playback_sec query, and accelerates polling near partial boundary", async () => {
  const bgmPath = path.join(__dirname, "..", "ui", "modules", "bgm-preserver.js");
  const bgmJs = fs.readFileSync(bgmPath, "utf-8");

  let startCalls = 0;
  const pollUrls = [];
  const timerDelays = [];
  const timerFns = [];
  let releaseStart = null;
  const startGate = new Promise((resolve) => {
    releaseStart = resolve;
  });

  const storage = new Map([["snapplayer.tts.preserve_bgm", "1"]]);
  const pollQueue = [
    {
      stem_id: "stem_dedup",
      status: "partial",
      backend_id: "htdemucs",
      duration_sec: 120,
      is_partial: true,
      revision: 1,
      ready_start_sec: 0,
      ready_end_sec: 18,
      progress_pct: 25,
      eta_sec: 20,
      stage_label: "Stage 1 선행 분리",
      instrumental_url: "/api/audio/separation/stem_dedup/instrumental?rev=1",
    },
    {
      stem_id: "stem_dedup",
      status: "completed",
      backend_id: "htdemucs",
      duration_sec: 120,
      is_partial: false,
      revision: 2,
      ready_start_sec: 0,
      ready_end_sec: 120,
      progress_pct: 100,
      eta_sec: 0,
      stage_label: "완료",
      instrumental_url: "/api/audio/separation/stem_dedup/instrumental?rev=2",
    },
  ];

  const sandbox = {
    console,
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    document: {
      getElementById: () => null,
      createElement: () => ({
        style: {},
        dataset: {},
        _attrs: new Map(),
        setAttribute(k, v) { this._attrs.set(k, String(v)); },
        getAttribute(k) { return this._attrs.get(k) ?? null; },
        removeAttribute(k) { this._attrs.delete(k); },
        addEventListener: () => {},
        load: () => {},
        play: () => Promise.resolve(),
        pause: () => {},
      }),
      body: { appendChild: () => {} },
    },
    performance: { now: () => 5000 },
    setTimeout: (fn, delay) => {
      timerFns.push(fn);
      timerDelays.push(delay);
      return timerFns.length;
    },
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    fetch: async (url) => {
      const sUrl = String(url);
      if (sUrl.includes("/start")) {
        startCalls += 1;
        await startGate;
        return {
          ok: true,
          json: async () => ({
            stem_id: "stem_dedup",
            status: "queued",
            backend_id: "htdemucs",
            duration_sec: 120,
            progress_pct: 0,
          }),
        };
      }
      pollUrls.push(sUrl);
      const next = pollQueue.shift() || { stem_id: "stem_dedup", status: "completed", progress_pct: 100 };
      return { ok: true, json: async () => next };
    },
  };
  sandbox.window = sandbox;
  vm.runInNewContext(bgmJs, sandbox);

  let videoTime = 14;
  const ctrl = sandbox.SnapPlayerBgmPreserver.createBgmPreserver({
    getVideo: () => ({ muted: false, volume: 1.0, playbackRate: 1.0, currentTime: videoTime, paused: false, readyState: 4 }),
    getSessionId: () => "sess_dedup",
    getVideoPath: () => "C:\\video\\demo.mp4",
    isTtsEnabled: () => true,
  });

  try {
    // /start 응답 대기 중 연속 syncState() 호출이 와도 중복 POST /start 를 보내지 않아야 함
    ctrl.syncState();
    ctrl.syncState();
    await new Promise((r) => setTimeout(r, 5));
    assert.equal(startCalls, 1);

    releaseStart();
    await new Promise((r) => setTimeout(r, 10));

    // 첫 번째 폴링은 partial(ready_end_sec=18), currentTime=14 => 경계 6초 이내이므로 350ms 고속 폴링 예약
    assert.ok(timerFns.length >= 1);
    const fn1 = timerFns.shift();
    timerDelays.shift();
    await fn1();

    assert.ok(pollUrls.some((u) => u.includes("playback_sec=14.00")), `playback_sec 미포함: ${pollUrls.join(",")}`);
    assert.equal(timerDelays[0], 350);

    // 두 번째 폴링에서 completed 도달
    const fn2 = timerFns.shift();
    await fn2();
    assert.equal(ctrl.getProgressInfo().phase, "ready");
  } finally {
    ctrl.destroy();
  }
});

test("unified HUD stays visible while docked and reveals only on bottom-hotzone hover in fullscreen", async () => {
  const { ctx, elements } = bootUiRuntime();
  const getEl = (id) => ctx.document.getElementById(id);
  const stage = getEl("liveVideoStage");
  const hud = getEl("livePlayerHud");
  const liveVideo = getEl("liveVideo");
  const chapterMenu = getEl("liveChapterMenu");
  const mixerPop = getEl("liveTtsMixerPopover");
  const captionPop = getEl("liveHudCaptionPopover");
  const ttsPop = getEl("liveHudTtsPopover");
  const speedPop = getEl("liveHudSpeedPopover");
  mixerPop.classList.add("hidden");
  captionPop.classList.add("hidden");
  ttsPop.classList.add("hidden");
  speedPop.classList.add("hidden");
  chapterMenu.classList.add("hidden");
  stage.classList.remove("is-empty", "is-pseudo-fullscreen", "is-stage-fullscreen", "is-hud-hidden");
  stage.getBoundingClientRect = () => ({ left: 0, top: 0, width: 1280, height: 720, right: 1280, bottom: 720 });
  hud.contains = () => false;

  liveVideo.paused = false;
  liveVideo.ended = false;
  liveVideo.duration = 120;
  liveVideo.currentTime = 10;

  const scheduled = [];
  ctx.setTimeout = (fn, delay) => {
    const id = scheduled.length + 1;
    scheduled.push({ id, fn, delay, cleared: false });
    return id;
  };
  ctx.clearTimeout = (id) => {
    const found = scheduled.find((t) => t.id === id);
    if (found) found.cleared = true;
  };

  ctx.setupCustomPlayerHud(liveVideo);

  const dispatchStage = (ev, payload) => {
    for (const fn of stage.listeners.get(ev) || []) fn(payload);
  };

  // 1) 비풀화면(도킹 바): 재생 중 mouseleave/mousemove에도 is-hud-hidden 이 붙지 않음
  dispatchStage("mouseleave", {});
  dispatchStage("mousemove", { clientY: 200, target: stage });
  assert.equal(stage.classList.contains("is-hud-hidden"), false);

  // 2) 풀화면 전환 후 유휴 타이머 만료 시 자동 숨김, 이후 마우스 움직임 감지(clientX=400, clientY=200) 시 즉시 표시
  stage.classList.add("is-pseudo-fullscreen", "is-stage-fullscreen");
  ctx.__syncHudModeForFullscreen();
  const fsTimer = scheduled.filter((t) => !t.cleared).at(-1);
  assert.ok(fsTimer);
  fsTimer.fn();
  assert.equal(stage.classList.contains("is-hud-hidden"), true);

  dispatchStage("mousemove", { clientX: 400, clientY: 200, target: stage });
  assert.equal(stage.classList.contains("is-hud-hidden"), false);

  // 4) 챕터 메뉴 오픈·2행 반복횟수 select 포커스 중에는 자동 숨김이 잠기고, 해제 시 도킹 표시로 복귀
  scheduled.length = 0;
  chapterMenu.classList.remove("hidden");
  ctx.__scheduleCustomHudHide();
  assert.equal(scheduled.filter((t) => !t.cleared).length, 0);
  chapterMenu.classList.add("hidden");

  ctx.document.activeElement = getEl("liveSegRepeatSelect");
  ctx.__scheduleCustomHudHide();
  assert.equal(scheduled.filter((t) => !t.cleared).length, 0);
  ctx.document.activeElement = null;

  stage.classList.remove("is-pseudo-fullscreen", "is-stage-fullscreen");
  stage.classList.add("is-hud-hidden");
  ctx.__syncHudModeForFullscreen();
  assert.equal(stage.classList.contains("is-hud-hidden"), false);
});

test("fullscreen chapter menu migrates host to stage, HUD popovers anchor above triggers, and fullscreen sidebar width resizes with bounds", () => {
  const lsStore = new Map();
  const { ctx } = bootUiRuntime();
  ctx.window.localStorage = {
    getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
    setItem: (k, v) => lsStore.set(k, String(v)),
    removeItem: (k) => lsStore.delete(k),
  };
  ctx.window.innerWidth = 1280;
  ctx.window.innerHeight = 720;

  const getEl = (id) => ctx.document.getElementById(id);
  const stage = getEl("liveVideoStage");
  const liveVideo = getEl("liveVideo");
  const captionPop = getEl("liveHudCaptionPopover");
  const ttsPop = getEl("liveHudTtsPopover");
  const speedPop = getEl("liveHudSpeedPopover");
  const chapterMenu = getEl("liveChapterMenu");
  const mixerPop = getEl("liveTtsMixerPopover");
  const captionModeBtn = getEl("liveHudCaptionModeBtn");
  const ttsMenuBtn = getEl("liveHudTtsMenuBtn");
  const speedBtn = getEl("liveHudSpeedBtn");
  const chapterBtn = getEl("liveChapterBtn");
  const fsDock = getEl("fullscreenTranscriptDock");
  const fsHandle = getEl("fullscreenTranscriptResizeHandle");

  for (const p of [captionPop, ttsPop, speedPop, chapterMenu, mixerPop]) {
    p.classList.add("hidden");
  }
  stage.appendChild = (node) => {
    node.parentElement = stage;
    return node;
  };
  ctx.document.body = ctx.document.body || {};
  ctx.document.body.appendChild = (node) => {
    node.parentElement = ctx.document.body;
    return node;
  };

  // 사이드바가 켜져 있더라도 영상·자막·HUD 폭을 축소하지 않고 전체 뷰포트(x=1280)를 유지함
  stage.classList.add("is-pseudo-fullscreen", "is-stage-fullscreen", "has-fullscreen-transcript");
  fsDock.hidden = false;
  fsDock.getBoundingClientRect = () => ({ left: 900, right: 1280, top: 0, bottom: 720, width: 380, height: 720 });

  captionModeBtn.getBoundingClientRect = () => ({ left: 680, right: 704, top: 650, bottom: 678, width: 24, height: 28 });
  ttsMenuBtn.getBoundingClientRect = () => ({ left: 780, right: 804, top: 650, bottom: 678, width: 24, height: 28 });
  speedBtn.getBoundingClientRect = () => ({ left: 1180, right: 1226, top: 650, bottom: 678, width: 46, height: 28 });
  chapterBtn.getBoundingClientRect = () => ({ left: 420, right: 620, top: 684, bottom: 710, width: 200, height: 26 });

  captionPop.getBoundingClientRect = () => ({ width: 260, height: 220 });
  ttsPop.getBoundingClientRect = () => ({ width: 288, height: 240 });
  speedPop.getBoundingClientRect = () => ({ width: 304, height: 200 });
  chapterMenu.getBoundingClientRect = () => ({ width: 340, height: 260 });

  ctx.setupCustomPlayerHud(liveVideo);
  const clickEvt = () => ({ stopPropagation() {}, preventDefault() {}, detail: 1 });

  // 1) CC / 더빙 / 배속 팝오버가 각각 트리거 버튼 직상단 & 전체 뷰포트(<=1280px) 기준 앵커 배치
  captionModeBtn.listeners.get("click")[0](clickEvt());
  assert.equal(captionPop.classList.contains("hidden"), false);
  assert.equal(captionPop.style.top, `${650 - 220 - 8}px`);
  assert.equal(captionPop.style.left, `${680 + 12 - 130}px`);

  ttsMenuBtn.listeners.get("click")[0](clickEvt());
  assert.equal(ttsPop.classList.contains("hidden"), false);
  assert.equal(captionPop.classList.contains("hidden"), true);
  assert.equal(ttsPop.style.top, `${650 - 240 - 8}px`);
  assert.equal(ttsPop.style.left, `${780 + 12 - 144}px`);

  speedBtn.listeners.get("click")[0](clickEvt());
  assert.equal(speedPop.classList.contains("hidden"), false);
  assert.equal(speedPop.style.top, `${650 - 200 - 8}px`);
  assert.equal(speedPop.style.left, `${1280 - 304 - 10}px`);

  // 2) pseudo-fullscreen에서도 챕터 메뉴 열기 시 stage 내부로 호스트 이동되어 최상단 노출
  chapterBtn.listeners.get("click")[0](clickEvt());
  assert.equal(chapterMenu.classList.contains("hidden"), false);
  assert.equal(chapterMenu.parentElement, stage);
  assert.equal(chapterMenu.style.top, `${684 - 260 - 6}px`);

  // 3) 풀화면 사이드바 리사이즈 허용 범위(280px ~ min(640, 52vw)=640px) 및 드래그·더블클릭 초기화
  assert.equal(ctx.clampFullscreenTranscriptWidth(180), 280);
  assert.equal(ctx.clampFullscreenTranscriptWidth(900), 640);
  const cssVars = new Map();
  stage.style.setProperty = (k, v) => cssVars.set(k, v);
  stage.style.removeProperty = (k) => cssVars.delete(k);

  ctx.bindFullscreenTranscriptResize();
  fsHandle.listeners.get("pointerdown")[0]({ button: 0, pointerId: 1, clientX: 900, preventDefault() {}, stopPropagation() {} });
  fsHandle.listeners.get("pointermove")[0]({ pointerId: 1, clientX: 820 }); // +80px -> 460px
  assert.equal(cssVars.get("--fullscreen-transcript-width"), "460px");
  assert.equal(lsStore.get("substream.fullscreenTranscriptWidth.v1"), "460");
  fsHandle.listeners.get("pointerup")[0]({ pointerId: 1 });
  fsHandle.listeners.get("dblclick")[0]({ preventDefault() {}, stopPropagation() {} });
  assert.equal(cssVars.has("--fullscreen-transcript-width"), false);
});

test("fullscreen transcript sidebar floats on right edge, auto-hides outside, and responds to right-wall hover only when enabled", () => {
  const { ctx } = bootUiRuntime();
  ctx.window.innerWidth = 1280;
  ctx.window.innerHeight = 720;

  const scheduled = [];
  ctx.setTimeout = (fn, delay) => {
    const id = scheduled.length + 1;
    scheduled.push({ id, fn, delay, cleared: false });
    return id;
  };
  ctx.clearTimeout = (id) => {
    const found = scheduled.find((t) => t.id === id);
    if (found) found.cleared = true;
  };

  const getEl = (id) => ctx.document.getElementById(id);
  const stage = getEl("liveVideoStage");
  const dock = getEl("fullscreenTranscriptDock");
  const panel = getEl("playerTranscriptPanel");
  const grid = getEl("playerGrid");
  const toggleBtn = getEl("fullscreenTranscriptToggleBtn");
  const searchInput = getEl("liveSearchInput");
  searchInput.tagName = "INPUT";
  for (const popId of [
    "dictPopover",
    "correctionHoverPopover",
    "lexiconModal",
    "liveChapterMenu",
    "liveHudCaptionPopover",
    "liveHudTtsPopover",
    "liveHudSpeedPopover",
    "liveTtsMixerPopover",
  ]) {
    getEl(popId).classList.add("hidden");
  }

  grid.appendChild = (node) => { node.parentElement = grid; return node; };
  dock.appendChild = (node) => { node.parentElement = dock; return node; };
  stage.appendChild = (node) => { node.parentElement = stage; return node; };
  ctx.document.body = ctx.document.body || {};
  ctx.document.body.appendChild = (node) => { node.parentElement = ctx.document.body; return node; };

  const hud = getEl("livePlayerHud");
  const liveVideo = getEl("liveVideo");
  liveVideo.paused = true;
  panel.parentElement = grid;
  dock.hidden = true;
  stage.classList.add("is-pseudo-fullscreen", "is-stage-fullscreen");
  stage.getBoundingClientRect = () => ({ left: 0, right: 1280, top: 0, bottom: 720, width: 1280, height: 720 });
  dock.getBoundingClientRect = () => ({ left: 900, right: 1280, top: 0, bottom: 720, width: 380, height: 720 });
  hud.getBoundingClientRect = () => ({ left: 0, right: 1280, top: 628, bottom: 720, width: 1280, height: 92 });
  hud.contains = () => false;
  dock.contains = (node) => Boolean(node && (node === dock || node === panel || node === searchInput));
  panel.contains = (node) => Boolean(node && (node === panel || node === searchInput));

  const dispatchStage = (ev, payload) => {
    for (const fn of stage.listeners.get(ev) || []) fn(payload);
  };

  // 1) 사이드바 OFF 상태에서는 우측 벽(clientX=1272)을 터치해도 나타나지 않음
  dispatchStage("mousemove", { clientX: 1272, clientY: 300, target: stage });
  assert.equal(stage.classList.contains("has-fullscreen-transcript"), false);
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), false);
  assert.equal(dock.hidden, true);

  // 2) 일시정지 상태에서도 사이드바 ON 토글 시 즉시 사이드바가 열리고 하단 HUD는 숨겨짐(양립 불가)
  ctx.toggleFullscreenTranscript();
  assert.equal(stage.classList.contains("has-fullscreen-transcript"), true);
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), true);
  assert.equal(stage.classList.contains("is-hud-hidden"), true);
  assert.equal(dock.hidden, false);
  assert.equal(toggleBtn.getAttribute("aria-expanded"), "true");

  const initialTimer = scheduled.filter((t) => !t.cleared).at(-1);
  assert.ok(initialTimer && initialTimer.delay >= 1000);
  initialTimer.fn();
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), false);
  assert.equal(stage.classList.contains("has-fullscreen-transcript"), true);

  // 3) ON 상태에서 우측 벽 핫존(1280 - 1265 = 15px <= 36px) 도달 시 즉시 재표시되고 HUD는 숨김 유지
  dispatchStage("mousemove", { clientX: 1265, clientY: 300, target: stage });
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), true);
  assert.equal(stage.classList.contains("is-hud-hidden"), true);

  // 4) 사이드바 내부 하단(clientX=1100, clientY=700)으로 마우스를 내려도 하단 HUD가 열리지 않음
  dispatchStage("mousemove", { clientX: 1100, clientY: 700, target: dock });
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), true);
  assert.equal(stage.classList.contains("is-hud-hidden"), true);

  // 5) 사이드바 영역 호버 중에는 자동 숨김이 멈추고, 영상 중앙(clientX=400, clientY=200) 이탈 시 즉시 사이드바 닫히고 HUD 표시
  scheduled.length = 0;
  dock.listeners.get("mouseenter")[0]({ target: dock });
  assert.equal(scheduled.filter((t) => !t.cleared).length, 0);

  dock.listeners.get("mouseleave")[0]({ relatedTarget: stage });
  dispatchStage("mousemove", { clientX: 400, clientY: 200, target: stage });
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), false);
  assert.equal(stage.classList.contains("is-hud-hidden"), false);

  // 6) 우측 벽으로 다시 연 뒤, 사이드바 바깥 하단(clientX=400, clientY=660) 이동 시 HUD가 나타나고 사이드바는 즉시 닫힘
  dispatchStage("mousemove", { clientX: 1270, clientY: 300, target: stage });
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), true);
  assert.equal(stage.classList.contains("is-hud-hidden"), true);

  dispatchStage("mousemove", { clientX: 400, clientY: 660, target: stage });
  assert.equal(stage.classList.contains("is-hud-hidden"), false);
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), false);

  // 7) 하단 HUD가 열린 상태에서 하단 바 우측 끝 버튼(clientX=1255, clientY=660)에서는 HUD가 유지되고, 우측 끝 벽(clientX=1275) 터치 시 사이드바 전환
  dispatchStage("mousemove", { clientX: 1255, clientY: 660, target: stage });
  assert.equal(stage.classList.contains("is-hud-hidden"), false);
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), false);

  // 8) 우측 벽(clientX=1270, clientY=300)으로 가면 HUD가 즉시 숨고 사이드바가 열리며, 검색창 포커스 중엔 잠김
  dispatchStage("mousemove", { clientX: 1270, clientY: 300, target: stage });
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), true);
  assert.equal(stage.classList.contains("is-hud-hidden"), true);
  scheduled.length = 0;
  ctx.document.activeElement = searchInput;
  ctx.__scheduleFullscreenTranscriptHide(100);
  assert.equal(scheduled.filter((t) => !t.cleared).length, 0);
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), true);
  ctx.document.activeElement = null;

  // 9) 사이드바 OFF 토글 시 즉시 닫히고, 이후 우측 벽 터치에도 반응 없음
  ctx.toggleFullscreenTranscript();
  assert.equal(stage.classList.contains("has-fullscreen-transcript"), false);
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), false);
  assert.equal(dock.hidden, true);
  assert.equal(toggleBtn.getAttribute("aria-expanded"), "false");

  dispatchStage("mousemove", { clientX: 1275, clientY: 300, target: stage });
  assert.equal(stage.classList.contains("is-fs-transcript-visible"), false);
});

test("middle-click toggles fullscreen, new shortcuts (D/V/Z/X/S///Shift+Arrows/N) execute cleanly, and shortcuts panel filters", () => {
  const { ctx, state, docListeners } = bootUiRuntime();
  ctx.Event = function (type) { this.type = type; };
  ctx.showToast = () => {};

  const getEl = (id) => ctx.document.getElementById(id);
  const stage = getEl("liveVideoStage");
  const liveVideo = getEl("liveVideo");
  const ttsChk = getEl("liveTtsEnabled");
  const repeatSel = getEl("liveSegRepeatSelect");
  const wireDispatch = (node) => {
    node.dispatchEvent = (evt) => {
      for (const fn of node.listeners.get(evt?.type || "") || []) fn(evt);
    };
  };
  wireDispatch(ttsChk);
  wireDispatch(repeatSel);
  const searchBar = getEl("liveSearchBar");
  const searchInput = getEl("liveSearchInput");

  liveVideo.setAttribute("src", "/api/media/preview?path=demo.mp4");
  liveVideo.playbackRate = 1.0;
  liveVideo.paused = false;
  liveVideo.ended = false;
  liveVideo.duration = 180;
  liveVideo.currentTime = 10;

  // 1) 마우스 휠 버튼(button=1) 스테이지 클릭 -> preventDefault + auxclick 시 풀화면 전환, HUD 버튼은 무시
  let fsToggleCalls = 0;
  vm.runInContext("liveOverlayCtrl.toggleFullscreen = () => { window.__fsToggleTestCalls = (window.__fsToggleTestCalls || 0) + 1; };", ctx);
  let mousedownPrevented = false;
  const stageTarget = { closest: () => null };
  for (const fn of stage.listeners.get("mousedown") || []) {
    fn({ button: 1, target: stageTarget, preventDefault() { mousedownPrevented = true; } });
  }
  assert.equal(mousedownPrevented, true);
  for (const fn of stage.listeners.get("auxclick") || []) {
    fn({ button: 1, target: stageTarget, preventDefault() {}, stopPropagation() {} });
  }
  assert.equal(ctx.window.__fsToggleTestCalls, 1);

  const btnTarget = { closest: (sel) => (sel.includes("button") ? {} : null) };
  for (const fn of stage.listeners.get("auxclick") || []) {
    fn({ button: 1, target: btnTarget, preventDefault() {}, stopPropagation() {} });
  }
  assert.equal(ctx.window.__fsToggleTestCalls, 1);

  // 2) 신규 단축키 D(더빙), V(보컬 제거), Z/X/S(배속), /(검색), Shift+←/→(챕터), N(반복 횟수)
  const dispatchKey = (key, code, { shiftKey = false } = {}) => {
    const evt = {
      key,
      code,
      shiftKey,
      ctrlKey: false,
      metaKey: false,
      altKey: false,
      preventDefault() {},
      stopPropagation() {},
    };
    for (const fn of docListeners.get("keydown") || []) fn(evt);
  };

  state.mode = "player";
  ttsChk.checked = false;
  dispatchKey("d", "KeyD");
  assert.equal(ttsChk.checked, true);
  dispatchKey("d", "KeyD");
  assert.equal(ttsChk.checked, false);

  dispatchKey("v", "KeyV");
  assert.equal(ctx.ensureBgmPreserver().isEnabled(), true);
  dispatchKey("v", "KeyV");
  assert.equal(ctx.ensureBgmPreserver().isEnabled(), false);

  dispatchKey("x", "KeyX");
  assert.ok(Math.abs(liveVideo.playbackRate - 1.1) < 0.01);
  dispatchKey("z", "KeyZ");
  assert.ok(Math.abs(liveVideo.playbackRate - 1.0) < 0.01);
  dispatchKey("x", "KeyX");
  dispatchKey("s", "KeyS");
  assert.ok(Math.abs(liveVideo.playbackRate - 1.0) < 0.01);

  searchBar.classList.add("hidden");
  let searchFocused = false;
  searchInput.focus = () => { searchFocused = true; };
  dispatchKey("/", "Slash");
  assert.equal(searchBar.classList.contains("hidden"), false);
  assert.equal(searchFocused, true);

  state.liveChapters = [
    { start_sec: 0, title: "Intro" },
    { start_sec: 45, title: "Main" },
    { start_sec: 110, title: "Ending" },
  ];
  dispatchKey("ArrowRight", "ArrowRight", { shiftKey: true });
  assert.equal(Math.round(liveVideo.currentTime), 45);
  liveVideo.currentTime = 50;
  dispatchKey("ArrowLeft", "ArrowLeft", { shiftKey: true });
  assert.equal(Math.round(liveVideo.currentTime), 45);
  dispatchKey("ArrowLeft", "ArrowLeft", { shiftKey: true });
  assert.equal(Math.round(liveVideo.currentTime), 0);

  repeatSel.value = "1";
  dispatchKey("n", "KeyN");
  assert.equal(repeatSel.value, "2");
  dispatchKey("n", "KeyN");
  assert.equal(repeatSel.value, "3");
  dispatchKey("n", "KeyN");
  assert.equal(repeatSel.value, "0");
});

test("초기 오디오 기본값(배경음 15%·보컬제거 OFF) 및 유튜브 공식 더빙·자막 선택창 분기를 검증한다", async () => {
  const sessionCalls = [];
  const fetchImpl = async (url, init = {}) => {
    const rawUrl = String(url || "");
    if (rawUrl.includes("/api/media/youtube/resolve")) {
      const parsedUrl = new URL(rawUrl, "http://localhost");
      const urlStr = String(parsedUrl.searchParams.get("url") || "");
      const hasDub = urlStr.includes("vidDub") || urlStr.includes("vidBoth");
      const hasOfficialSub = urlStr.includes("vidSub") || urlStr.includes("vidBoth");
      const hasNoSub = urlStr.includes("vidDubNoSub");
      const hasSaved = urlStr.includes("vidSaved");
      return {
        ok: true,
        status: 200,
        json: async () => ({
          video_id: urlStr.split("v=")[1] || "vid12345678",
          webpage_url: urlStr,
          title: "Creator Track Video",
          duration_sec: 90,
          preview_url: "/api/media/youtube-stream?url=" + encodeURIComponent(urlStr),
          paired_audio: false,
          original_language: "en",
          dubbed_audio_tracks: hasDub
            ? [{ lang: "ko", lang_base: "ko", label: "한국어", format_id: "140-ko", format_note: "Korean, dubbed" }]
            : [],
          subtitle_info: {
            has_official: hasOfficialSub,
            has_auto: !hasNoSub,
            official_langs: hasOfficialSub ? ["en", "ko"] : [],
            auto_langs: hasNoSub ? [] : ["en"],
            auto_target_langs: hasNoSub ? [] : ["en", "ko"],
            summary_ready: !hasNoSub || hasOfficialSub,
          },
          saved_state: hasSaved
            ? { has_saved: true, segment_count: 5, edited_count: 2, has_user_edits: true }
            : { has_saved: false, segment_count: 0, edited_count: 0, has_user_edits: false },
          qualities: [{ id: "720p", label: "720p", height: 720, has_audio: true }],
        }),
      };
    }
    if (rawUrl === "/api/player/sessions") {
      sessionCalls.push(JSON.parse(init.body || "{}"));
      return {
        ok: true,
        status: 200,
        json: async () => ({
          session_id: "sess_" + sessionCalls.length,
          status: "loading",
          duration_sec: 90,
        }),
      };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({}),
    };
  };

  const { ctx, elements, state } = bootUiRuntime({ fetchImpl });
  const getEl = (id) => ctx.document.getElementById(id);
  state.localLlmModel = "translate_gemma4_sub-E2B-Q4_K_XL.gguf";
  const overlayChk = getEl("liveOverlayEnabled");
  const ttsChk = getEl("liveTtsEnabled");
  const targetSel = getEl("playerTargetLang");
  const sourceSel = getEl("playerSourceLang");
  const pairedAudio = getEl("livePairedAudio");
  const appDialogModal = getEl("appDialogModal");
  appDialogModal.classList.add("hidden");
  const confirmBtn = getEl("appDialogConfirmBtn");
  const cancelBtn = getEl("appDialogCancelBtn");
  const dialogTitle = getEl("appDialogTitle");

  // 1) 초기값 확인: 더빙 중 배경음 15%, 보컬 제거 OFF
  const defaultPrefs = ctx.loadTtsPrefs();
  assert.equal(defaultPrefs.duckLevel, 0.15);
  assert.equal(ctx.ensureBgmPreserver().isEnabled(), false);

  overlayChk.checked = true;
  ttsChk.checked = true;
  sourceSel.value = "auto";
  targetSel.value = "ko";
  getEl("playerYoutubeTrackPolicy").value = "prompt";

  const clickWhenModalOpen = async (btn, promise) => {
    for (let i = 0; i < 40; i += 1) {
      await new Promise((r) => setTimeout(r, 10));
      if (!appDialogModal.classList.contains("hidden")) {
        btn.click();
        break;
      }
    }
    return promise;
  };

  const altBtn = getEl("appDialogAltBtn");
  const optionChk = getEl("appDialogOptionChk");

  // 2) 유튜브 공식 더빙만 있고 일반 자막은 없으나 생성 자막이 있는 경우 -> "유튜브 더빙·생성 자막 (미처리)" 선택 시 allow_auto_captions=true + audio_lang=ko
  await clickWhenModalOpen(confirmBtn, ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidDub12345"));
  assert.match(dialogTitle.textContent, /유튜브 공식 더빙·생성 자막 감지/);
  assert.equal(sessionCalls.length, 1);
  assert.equal(state.ytNativeDubActive, true);
  assert.equal(state.livePairedAudioActive, true);
  assert.equal(sessionCalls[0].prefer_existing_subtitles, true);
  assert.equal(sessionCalls[0].prefer_target_subtitle, true);
  assert.equal(sessionCalls[0].allow_auto_captions, true);
  assert.ok(String(pairedAudio.src || "").includes("audio_lang=ko"));

  // 2-1) 같은 영상에서 "자막만 앱 AI 생성 (더빙 유지)" 선택 시 공식 더빙 유지 + prefer_target_subtitle=false 로 자막만 AI 처리
  await clickWhenModalOpen(altBtn, ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidDub12345"));
  assert.equal(sessionCalls.length, 2);
  assert.equal(state.ytNativeDubActive, true);
  assert.equal(sessionCalls[1].prefer_target_subtitle, false);

  // 2-2) 공식 더빙만 있고 일반/자동 자막 모두 없는 영상(vidDubNoSub) -> 공식 더빙 + 앱 AI 자막으로 즉시 진입 (0자막 방지)
  await clickWhenModalOpen(confirmBtn, ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidDubNoSub"));
  assert.equal(sessionCalls.length, 3);
  assert.equal(state.ytNativeDubActive, true);
  assert.equal(sessionCalls[2].prefer_target_subtitle, false);
  assert.equal(sessionCalls[2].prefer_existing_subtitles, false);

  // 3) 유튜버 공식 자막만 있는 경우 -> "유튜버 자막 사용" 선택 시 prefer_target_subtitle=true & allow_auto_captions=true (공식 URL 실패 시 자동 자막 폴백 허용)
  await clickWhenModalOpen(confirmBtn, ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidSub12345"));
  assert.match(dialogTitle.textContent, /유튜버 공식 자막 감지/);
  assert.equal(sessionCalls.length, 4);
  assert.equal(state.ytNativeDubActive, false);
  assert.equal(sessionCalls[3].prefer_existing_subtitles, true);
  assert.equal(sessionCalls[3].prefer_target_subtitle, true);
  assert.equal(sessionCalls[3].allow_auto_captions, true);

  // 4) 유튜버 공식 자막만 있는데 사용자가 "앱에서 직접 생성" 선택 시 ASR 경로로 생성(저장 DB 삭제 안 함)
  await clickWhenModalOpen(cancelBtn, ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidSub12345"));
  assert.equal(sessionCalls.length, 5);
  assert.equal(sessionCalls[4].prefer_existing_subtitles, false);
  assert.equal(sessionCalls[4].ignore_saved_state, false);
  assert.equal(sessionCalls[4].skip_saved_restore, true);

  // 5) 유튜브 공식 더빙 + 유튜버 일반 자막 모두 있는 경우 -> "유튜브 더빙·일반 자막 (미처리)" 선택 시 더빙 + 일반자막 동시 동작
  await clickWhenModalOpen(confirmBtn, ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidBoth1234"));
  assert.match(dialogTitle.textContent, /유튜브 공식 더빙·자막 감지/);
  assert.equal(sessionCalls.length, 6);
  assert.equal(state.ytNativeDubActive, true);
  assert.equal(sessionCalls[5].prefer_existing_subtitles, true);
  assert.equal(sessionCalls[5].prefer_target_subtitle, true);
  assert.equal(sessionCalls[5].allow_auto_captions, true);
  assert.equal(sessionCalls[5].ignore_saved_state, false);
  assert.equal(sessionCalls[5].skip_saved_restore, true);
  assert.ok(String(pairedAudio.src || "").includes("audio_lang=ko"));

  // 6) 닫기(X) 클릭 시 아무 세션 요청도 시작하지 않고 취소되어야 함
  const closeBtn = getEl("appDialogCloseBtn");
  const prevCallCount = sessionCalls.length;
  await clickWhenModalOpen(closeBtn, ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidSub12345"));
  assert.equal(sessionCalls.length, prevCallCount);

  // 7) 로컬 번역 모델 미설치 상태에서도 공식 목표언어 자막 경로(유튜버 자막 사용)는 모델 관리 창에 막히지 않아야 함
  state.modelsData = { models: [{ model_id: "translate_gemma4_sub-E2B-Q4_K_XL.gguf", installed: false }] };
  await clickWhenModalOpen(confirmBtn, ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidSub12345"));
  assert.equal(sessionCalls.length, prevCallCount + 1);
  assert.equal(sessionCalls.at(-1).prefer_target_subtitle, true);

  // 8) 기존 저장 교정본이 있는 영상(vidSubSaved)을 다시 열면 "이전 작업 이어보기"(ignore=false, skip=false) 및 전환 시 보존
  state.modelsData = { models: [{ model_id: "translate_gemma4_sub-E2B-Q4_K_XL.gguf", installed: true }] };
  await clickWhenModalOpen(confirmBtn, ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidSubvidSaved1"));
  assert.match(confirmBtn.textContent, /이전 작업 이어보기/);
  assert.equal(sessionCalls.at(-1).ignore_saved_state, false);
  assert.equal(sessionCalls.at(-1).skip_saved_restore, false);
  await clickWhenModalOpen(altBtn, ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidSubvidSaved1"));
  assert.equal(sessionCalls.at(-1).ignore_saved_state, false);
  assert.equal(sessionCalls.at(-1).skip_saved_restore, true);
  assert.equal(sessionCalls.at(-1).prefer_target_subtitle, true);
  assert.ok(optionChk);

  // Prepare the session at the YouTube timestamp before releasing the standby player.
  getEl("playerPreferredRegister").value = "casual";
  for (const useOfficial of [false, true]) {
    getEl("playerPreferSubtitles").checked = useOfficial;
    const before = sessionCalls.length;
    const handoff = { seconds: 24.25, playing: true };
    const started = await ctx.loadAndStartLiveVideo(`https://www.youtube.com/watch?v=vidSub1234${Number(useOfficial)}`, {
      forceReplace: true, fromYoutubeHome: true, keepPlaylist: true, skipNativeDubPrompt: true,
      youtubePlayback: handoff, signal: new AbortController().signal,
      async prepareYoutubeHandoff({ video, requiresSubtitles }) {
        assert.equal(sessionCalls.length, before + 1);
        const request = sessionCalls.at(-1);
        assert.equal(request.playback_handoff, true);
        assert.equal(request.start_sec, handoff.seconds);
        assert.equal(request.preferred_register, "casual");
        assert.equal(request.prefer_target_subtitle, useOfficial);
        assert.equal(request.skip_saved_restore, useOfficial);
        assert.equal(requiresSubtitles, true);
        assert.equal(video.paused, true);
        return useOfficial ? null : handoff;
      },
    });
    assert.equal(started, !useOfficial);
    if (useOfficial) assert.equal(state.liveSessionId, null);
  }

  // YouTube에서 원어 자막("en") 또는 한국어 자막("ko")을 켜고 이어보기한 경우 세팅을 자동 계승
  getEl("playerPreferSubtitles").checked = false;
  await ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidSubEnHint", {
    forceReplace: true, fromYoutubeHome: true, keepPlaylist: true, skipNativeDubPrompt: true,
    youtubePlayback: { seconds: 15.0, playing: true, captionsOn: true, captionTrack: { languageCode: "en" } },
    signal: new AbortController().signal,
    prepareYoutubeHandoff: async () => ({ seconds: 15.0, playing: true }),
  });
  assert.equal(sessionCalls.at(-1).source_lang, "en");

  await ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidSubKoHint", {
    forceReplace: true, fromYoutubeHome: true, keepPlaylist: true, skipNativeDubPrompt: true,
    youtubePlayback: { seconds: 15.0, playing: true, captionsOn: true, captionTrack: { languageCode: "ko" } },
    signal: new AbortController().signal,
    prepareYoutubeHandoff: async () => ({ seconds: 15.0, playing: true }),
  });
  assert.equal(sessionCalls.at(-1).prefer_target_subtitle, true);
  assert.equal(sessionCalls.at(-1).skip_saved_restore, true);
});

test("무모달 스마트 자동 정책·저장본 트랙 메모리 복원·듀얼 오디오/자막 전환 및 알림 칩을 검증한다", async () => {
  const sessionCalls = [];
  const audioModeCalls = [];
  let modalPromptCount = 0;

  const fetchImpl = async (url, init = {}) => {
    const rawUrl = String(url || "");
    if (rawUrl.includes("/api/media/youtube/resolve")) {
      const parsedUrl = new URL(rawUrl, "http://localhost");
      const urlStr = String(parsedUrl.searchParams.get("url") || "");
      const hasDub = urlStr.includes("vidDub") || urlStr.includes("vidBoth") || urlStr.includes("vidSavedDub");
      const hasOfficialSub = urlStr.includes("vidOfficialSub") || urlStr.includes("vidBoth");
      const hasSavedDub = urlStr.includes("vidSavedDub");
      const hasSavedOnly = urlStr.includes("vidSavedPlain");
      return {
        ok: true,
        status: 200,
        json: async () => ({
          video_id: urlStr.split("v=")[1] || "vid_auto_1",
          webpage_url: urlStr,
          title: "Smart Auto Video",
          duration_sec: 120,
          preview_url: "/api/media/youtube-stream?url=" + encodeURIComponent(urlStr),
          paired_audio: true,
          audio_preview_url: "/api/media/youtube-audio?url=" + encodeURIComponent(urlStr),
          original_language: "en",
          dubbed_audio_tracks: hasDub
            ? [{ lang: "ko", lang_base: "ko", label: "한국어", format_id: "140-ko", format_note: "Korean, dubbed" }]
            : [],
          subtitle_info: {
            has_official: hasOfficialSub,
            has_auto: true,
            official_langs: hasOfficialSub ? ["en", "ko"] : ["en"],
            auto_langs: ["en"],
            auto_target_langs: ["en", "ko"],
          },
          saved_state: hasSavedDub
            ? {
                has_saved: true,
                state_key: "sk_dub_1",
                segment_count: 14,
                has_user_edits: false,
                audio_mode: "yt_dub:ko",
              }
            : hasSavedOnly
            ? {
                has_saved: true,
                state_key: "sk_plain_1",
                segment_count: 253,
                has_user_edits: false,
                audio_mode: "",
              }
            : { has_saved: false, state_key: "", segment_count: 0, has_user_edits: false, audio_mode: "" },
          qualities: [{ id: "720p", label: "720p", height: 720, has_audio: false }],
        }),
      };
    }
    if (rawUrl === "/api/player/sessions") {
      const body = JSON.parse(init.body || "{}");
      sessionCalls.push(body);
      return {
        ok: true,
        status: 200,
        json: async () => ({
          session_id: "sess_auto_" + sessionCalls.length,
          status: "loading",
          duration_sec: 120,
          restored_from_save: !body.ignore_saved_state && !body.skip_saved_restore && rawUrl === "/api/player/sessions"
            ? Boolean(body.resume_state_key)
            : false,
          audio_mode: body.audio_mode || "",
        }),
      };
    }
    if (rawUrl.includes("/audio-mode")) {
      audioModeCalls.push(JSON.parse(init.body || "{}"));
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  const { ctx, state } = bootUiRuntime({ fetchImpl });
  const getEl = (id) => ctx.document.getElementById(id);
  state.localLlmModel = "translate_gemma4_sub-E2B-Q4_K_XL.gguf";
  getEl("liveOverlayEnabled").checked = true;
  getEl("liveTtsEnabled").checked = true;
  getEl("playerTargetLang").value = "ko";
  getEl("playerYoutubeTrackPolicy").value = "auto";
  const origShowAppDialog = ctx.showAppDialog;
  ctx.showAppDialog = async (...args) => {
    modalPromptCount += 1;
    return origShowAppDialog(...args);
  };

  // 1) 스크린샷 상황: 공식 더빙·자동 자막 + 이전 저장(253문장) -> 모달 0회 + 즉시 이어보기 + 알림 칩 표시
  await ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidDubSavedPlain_vidSavedPlain");
  assert.equal(modalPromptCount, 0);
  assert.equal(sessionCalls.at(-1).resume_state_key, "sk_plain_1");
  assert.equal(sessionCalls.at(-1).skip_saved_restore, false);
  assert.equal(getEl("liveAutoPolicyChip").classList.contains("hidden"), false);
  assert.match(getEl("liveAutoPolicyText").textContent, /253문장/);

  // 2) 이전 저장본에 yt_dub:ko 트랙 메모리가 있으면 재방문 시 유튜브 공식 더빙 오디오도 함께 복원
  await ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidSavedDub1");
  assert.equal(modalPromptCount, 0);
  assert.equal(state.ytNativeDubActive, true);
  assert.equal(sessionCalls.at(-1).resume_state_key, "sk_dub_1");
  assert.equal(sessionCalls.at(-1).audio_mode, "yt_dub:ko");
  assert.match(getEl("liveAutoPolicyText").textContent, /유튜브 더빙/);

  // 3) 첫 재생 + 공식 더빙 O + 자동 자막만 O -> 공식 더빙 유지 + 자막은 앱 AI 생성(creator_dub_ai_sub)
  await ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidDubOnly1");
  assert.equal(modalPromptCount, 0);
  assert.equal(state.ytNativeDubActive, true);
  assert.equal(sessionCalls.at(-1).prefer_target_subtitle, false);
  assert.equal(sessionCalls.at(-1).audio_mode, "yt_dub:ko");
  assert.match(getEl("liveAutoPolicyText").textContent, /자막은 앱 AI/);

  // 4) HUD 오디오 트랙 독립 전환(유튜브 공식 -> 앱 AI 더빙 -> 원어 -> 유튜브 공식), <video> 리로드 없이 전환
  const pairedAudio = getEl("livePairedAudio");
  ctx.switchYoutubeAudioTrackMode("ai_dub");
  assert.equal(state.ytNativeDubActive, false);
  assert.equal(getEl("liveTtsEnabled").checked, true);
  assert.equal(String(pairedAudio.src || "").includes("audio_lang=ko"), false);
  assert.equal(audioModeCalls.at(-1).audio_mode, "");

  ctx.switchYoutubeAudioTrackMode("original");
  assert.equal(state.ytNativeDubActive, false);
  assert.equal(getEl("liveTtsEnabled").checked, false);

  ctx.switchYoutubeAudioTrackMode("yt_dub");
  assert.equal(state.ytNativeDubActive, true);
  assert.ok(String(pairedAudio.src || "").includes("audio_lang=ko"));
  assert.equal(audioModeCalls.at(-1).audio_mode, "yt_dub:ko");

  // 5) 첫 재생 + 공식 더빙 O + 공식 자막 O -> 즉시 공식 더빙 + 공식 자막
  await ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidBothAuto1");
  assert.equal(modalPromptCount, 0);
  assert.equal(state.ytNativeDubActive, true);
  assert.equal(sessionCalls.at(-1).prefer_target_subtitle, true);
  assert.equal(sessionCalls.at(-1).prefer_existing_subtitles, true);

  // 6) "ai" 정책에서는 공식 더빙/공식 자막을 무시하고 앱 AI로 즉시 시작
  getEl("playerYoutubeTrackPolicy").value = "ai";
  await ctx.loadAndStartLiveVideo("https://www.youtube.com/watch?v=vidBothAuto2");
  assert.equal(modalPromptCount, 0);
  assert.equal(state.ytNativeDubActive, false);
  assert.equal(sessionCalls.at(-1).prefer_existing_subtitles, false);
  assert.equal(sessionCalls.at(-1).audio_mode, "");
});

test("전체화면 HUD 내 키보드 초점(Tab/:focus-visible) 유지 시 숨김 타이머가 HUD를 숨기지 않는다", () => {
  const scheduled = [];
  const { ctx, docListeners } = bootUiRuntime();
  const getEl = (id) => ctx.document.getElementById(id);

  ctx.setTimeout = (fn, delay) => {
    const id = scheduled.length + 1;
    const entry = { id, fn, delay, cleared: false };
    scheduled.push(entry);
    return id;
  };
  ctx.clearTimeout = (id) => {
    const found = scheduled.find((t) => t.id === id);
    if (found) found.cleared = true;
  };

  for (const popId of [
    "liveChapterMenu",
    "liveHudCaptionPopover",
    "liveHudTtsPopover",
    "liveHudSpeedPopover",
    "liveTtsMixerPopover",
  ]) {
    getEl(popId).classList.add("hidden");
  }

  const stage = getEl("liveVideoStage");
  const hud = getEl("livePlayerHud");
  const playBtn = getEl("livePlayPauseBtn");
  const video = getEl("liveVideo");
  video.paused = false;
  video.ended = false;
  stage.classList.remove("is-empty");
  stage.classList.add("is-pseudo-fullscreen", "is-stage-fullscreen");
  hud.contains = (node) => Boolean(node && (node === hud || node === playBtn));
  playBtn.matches = (sel) => sel === ":focus-visible";

  // Tab 키로 HUD 재생 버튼에 포커스 이동 시 유휴 타이머가 돌아도 숨기지 않음
  for (const fn of docListeners.get("keydown") || []) {
    fn({ key: "Tab", code: "Tab", preventDefault() {}, stopPropagation() {} });
  }
  ctx.document.activeElement = playBtn;
  scheduled.length = 0;
  ctx.__scheduleCustomHudHide(100);
  assert.equal(stage.classList.contains("is-hud-hidden"), false);
  assert.equal(scheduled.filter((t) => !t.cleared).length, 0);

  // 포커스가 벗어난 뒤 포인터 클릭 후에는 유휴 타이머로 정상 숨김
  ctx.document.activeElement = null;
  playBtn.matches = () => false;
  for (const fn of hud.listeners.get("pointerdown") || []) fn({ stopPropagation() {} });
  ctx.__scheduleCustomHudHide(100);
  const t = scheduled.filter((x) => !x.cleared).at(-1);
  assert.ok(t);
  t.fn();
  assert.equal(stage.classList.contains("is-hud-hidden"), true);
});

test("전체화면에서 F·C·B·D·Z·방향키 등 키보드 단축키 입력은 하단 컨트롤바를 깨우지 않고 마우스 이동만 반응한다", () => {
  const { ctx, docListeners } = bootUiRuntime();
  ctx.Event = ctx.Event || function (type) { return { type }; };
  const getEl = (id) => ctx.document.getElementById(id);
  for (const chkId of ["liveOverlayEnabled", "liveTtsEnabled"]) {
    const el = getEl(chkId);
    if (el && !el.dispatchEvent) {
      el.dispatchEvent = (ev) => { for (const fn of el.listeners.get(ev.type) || []) fn(ev); };
    }
  }
  const stage = getEl("liveVideoStage");
  const hud = getEl("livePlayerHud");
  const video = getEl("liveVideo");
  video.src = "https://example.com/v.mp4";
  video.getAttribute = (k) => (k === "src" ? "https://example.com/v.mp4" : null);
  video.paused = false;
  video.ended = false;
  video.duration = 120;
  video.currentTime = 20;
  hud.contains = () => false;
  stage.classList.remove("is-empty");
  stage.getBoundingClientRect = () => ({ left: 0, top: 0, width: 1280, height: 720, right: 1280, bottom: 720 });
  for (const popId of ["liveChapterMenu", "liveHudCaptionPopover", "liveHudTtsPopover", "liveHudSpeedPopover", "liveTtsMixerPopover"]) {
    getEl(popId).classList.add("hidden");
  }

  const fireKey = (key, code, extra = {}) => {
    const evt = { key, code, shiftKey: false, ctrlKey: false, altKey: false, metaKey: false, preventDefault() {}, stopPropagation() {}, ...extra };
    for (const fn of docListeners.get("keydown") || []) fn(evt);
  };

  // 1) F 키로 풀화면 진입 시 하단 컨트롤바가 나타나지 않고 즉시 숨김 상태가 유지되어야 함
  fireKey("f", "KeyF");
  assert.equal(stage.classList.contains("is-pseudo-fullscreen"), true);
  assert.equal(stage.classList.contains("is-hud-hidden"), true);

  // 2) 풀화면에서 F 진입 직후 정적 리사이즈 합성 mousemove는 무시되며, C/B/Z/방향키도 HUD를 깨우지 않음
  for (const fn of stage.listeners.get("mousemove") || []) fn({ clientX: 500, clientY: 400, target: stage });
  assert.equal(stage.classList.contains("is-hud-hidden"), true);
  fireKey("c", "KeyC");
  fireKey("c", "KeyC");
  fireKey("b", "KeyB");
  fireKey("z", "KeyZ");
  fireKey("ArrowRight", "ArrowRight");
  assert.equal(stage.classList.contains("is-hud-hidden"), true);

  // 3) 사용자가 실제로 마우스를 8px 이상 움직이면 즉시 하단 HUD가 나타남
  for (const fn of stage.listeners.get("mousemove") || []) fn({ clientX: 520, clientY: 420, target: stage });
  assert.equal(stage.classList.contains("is-hud-hidden"), false);
});

test("좁은 폭 축소용 span(.cp-time-cur/.cp-cc-mode) 존재 시 JS 갱신이 마크업을 보존하고 CSS 2단 데크 줄바꿈 가드를 유지한다", () => {
  const fs = require("fs");
  const { ctx } = bootUiRuntime();
  const getEl = (id) => ctx.document.getElementById(id);

  // 1) liveHudTime·liveHudCaptionBtn 내부 span 존재 시 기존처럼 전체 덮어쓰지 않고 하위 span만 갱신해야 CSS 반응형 숨김이 유지됨
  const timeEl = getEl("liveHudTime");
  const curSpan = ctx.document.createElement("span");
  curSpan.classList.add("cp-time-cur");
  const totSpan = ctx.document.createElement("span");
  totSpan.classList.add("cp-time-total");
  timeEl.querySelector = (sel) => (sel === ".cp-time-cur" ? curSpan : sel === ".cp-time-total" ? totSpan : null);

  const captionBtn = getEl("liveHudCaptionBtn");
  const modeSpan = ctx.document.createElement("span");
  modeSpan.classList.add("cp-cc-mode");
  captionBtn.querySelector = (sel) => (sel === ".cp-cc-mode" ? modeSpan : null);

  const liveVideo = getEl("liveVideo");
  liveVideo.duration = 125;
  liveVideo.currentTime = 42;
  getEl("liveOverlayEnabled").checked = true;
  ctx.__syncCustomHudControls();
  assert.equal(curSpan.textContent, "00:42");
  assert.equal(totSpan.textContent, " / 02:05");
  assert.equal(modeSpan.textContent, " · 번역");

  // 2) style.css·index.html에 780px 이하 2단 데크 줄바꿈 강제(flex-wrap: nowrap) 및 단계별 아이콘 축소 마크업이 반영되었는지 검증
  const css = fs.readFileSync("ui/style.css", "utf8");
  const html = fs.readFileSync("ui/index.html", "utf8");
  assert.ok(html.includes('class="ui-ico cp-tts-ico"'));
  assert.ok(html.includes('class="ui-ico bgm-chip-ico"'));
  assert.ok(html.includes('class="ui-ico pause-end-ico"'));
  assert.ok(html.includes('class="cp-cc-mode"'));
  assert.ok(css.includes("@container video-stage (max-width: 780px)"));
  assert.ok(css.includes("@container video-stage (max-width: 680px)"));
  assert.ok(css.includes("@container video-stage (max-width: 600px)"));
  assert.equal(css.includes("order: -1;\n    flex: 1 0 100%;"), false);

  // 3) 2줄차 메타바에는 중복 시간(18:38)을 빼고 닉네임·조회수 1순위 클래스를 부여해야 함
  const { state: s2, ctx: ctx2 } = bootUiRuntime();
  s2.liveVideoPath = "https://www.youtube.com/watch?v=abc12345678";
  s2.liveMediaMeta = {
    uploader: "Mads Peter Iversen",
    view_count: 125000,
    upload_date: "20260115",
    active_quality: "1440p60",
    duration_sec: 1118,
  };
  ctx2.syncLiveMediaMetaBar();
  const metaHtml = ctx2.document.getElementById("liveMediaMetaText").innerHTML;
  assert.ok(metaHtml.includes('data-meta-kind="channel"'));
  assert.ok(metaHtml.includes('data-meta-kind="views"'));
  assert.ok(metaHtml.includes("조회수 12.5만회"));
  assert.ok(metaHtml.includes('data-meta-kind="date"'));
  assert.ok(metaHtml.includes('data-meta-kind="quality"'));
  assert.equal(metaHtml.includes("18:38"), false);
});

test("전체화면이 아닐 때 영상·빈 캔버스 드래그 시 창 이동을 호출하고 클릭 재생/최근목록 오작동을 방지한다", async () => {
  const { ctx, docListeners } = bootUiRuntime();
  const getEl = (id) => ctx.document.getElementById(id);
  ctx.setTimeout = setTimeout;
  ctx.clearTimeout = clearTimeout;
  ctx.performance.setNow(1000);

  let dragStarts = 0;
  let maximizeIcons = null;
  ctx.window.pywebview = {
    api: {
      start_drag: () => {
        dragStarts += 1;
        return Promise.resolve({ started: true, maximized: false });
      },
    },
  };
  ctx.window.__snapSyncMaxButtonIcon = (m) => {
    maximizeIcons = m;
  };

  const stage = getEl("liveVideoStage");
  const video = getEl("liveVideo");
  const hud = getEl("livePlayerHud");
  const overlay = getEl("liveSubtitleOverlay");
  const emptyState = getEl("liveEmptyState");
  const recentMenu = getEl("recentVideosMenu");

  for (const id of [
    "liveTtsMixerPopover",
    "liveHudCaptionPopover",
    "liveHudTtsPopover",
    "liveHudSpeedPopover",
    "liveChapterMenu",
    "channelProfileMenu",
    "fullscreenTranscriptDock",
    "playerTranscriptPanel",
  ]) {
    const m = getEl(id);
    m.contains = (t) => t === m;
  }
  stage.classList.remove("is-empty");
  hud.contains = (t) => t === hud;
  overlay.contains = (t) => t === overlay;
  emptyState.contains = (t) => t === emptyState;
  video.setAttribute("src", "/media/sample.mp4");
  video.paused = true;
  let playCalls = 0;
  let pauseCalls = 0;
  video.play = () => {
    playCalls += 1;
    video.paused = false;
    return Promise.resolve();
  };
  video.pause = () => {
    pauseCalls += 1;
    video.paused = true;
  };

  const fire = (target, type, props = {}) => {
    const evt = {
      type,
      target,
      button: 0,
      buttons: 1,
      detail: 1,
      clientX: 100,
      clientY: 100,
      preventDefault() {},
      stopPropagation() {},
      ...props,
    };
    const list =
      target === ctx.document
        ? docListeners.get(type) || []
        : target.listeners?.get(type) || [];
    for (const fn of [...list]) fn(evt);
    return evt;
  };

  // 1) 일반 창에서 영상 영역 5px 이상 드래그 -> start_drag 호출 + 이후 click 발생해도 재생 토글 차단
  fire(stage, "mousedown", { target: video, clientX: 200, clientY: 200, buttons: 1 });
  fire(ctx.document, "mousemove", { target: video, clientX: 212, clientY: 204, buttons: 1 });
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(dragStarts, 1);
  assert.equal(maximizeIcons, false);

  fire(stage, "click", { target: video, clientX: 212, clientY: 204, detail: 1 });
  await new Promise((r) => setTimeout(r, 210));
  assert.equal(playCalls, 0);
  assert.equal(pauseCalls, 0);

  // 2) 드래그 없이 단순 클릭(또는 4px 미만 미세 흔들림) -> 창 이동 없이 정상 재생
  ctx.performance.setNow(3000);
  fire(stage, "mousedown", { target: video, clientX: 200, clientY: 200, buttons: 1 });
  fire(ctx.document, "mousemove", { target: video, clientX: 202, clientY: 201, buttons: 1 });
  fire(ctx.document, "mouseup", { target: video, clientX: 202, clientY: 201, buttons: 0 });
  assert.equal(dragStarts, 1);
  fire(stage, "click", { target: video, clientX: 202, clientY: 201, detail: 1 });
  await new Promise((r) => setTimeout(r, 220));
  assert.equal(playCalls, 1);

  // 3) 자막 오버레이·HUD 위에서는 창 드래그 금지
  fire(stage, "mousedown", { target: overlay, clientX: 100, clientY: 100, buttons: 1 });
  fire(ctx.document, "mousemove", { target: overlay, clientX: 140, clientY: 140, buttons: 1 });
  fire(ctx.document, "mouseup", { target: overlay, clientX: 140, clientY: 140, buttons: 0 });
  fire(stage, "mousedown", { target: hud, clientX: 100, clientY: 100, buttons: 1 });
  fire(ctx.document, "mousemove", { target: hud, clientX: 140, clientY: 140, buttons: 1 });
  fire(ctx.document, "mouseup", { target: hud, clientX: 140, clientY: 140, buttons: 0 });
  assert.equal(dragStarts, 1);

  // 4) 전체화면 상태에서는 영상 드래그로 창 이동 금지
  stage.classList.add("is-stage-fullscreen");
  fire(stage, "mousedown", { target: video, clientX: 200, clientY: 200, buttons: 1 });
  fire(ctx.document, "mousemove", { target: video, clientX: 240, clientY: 240, buttons: 1 });
  fire(ctx.document, "mouseup", { target: video, clientX: 240, clientY: 240, buttons: 0 });
  assert.equal(dragStarts, 1);
  stage.classList.remove("is-stage-fullscreen");

  // 5) 빈 캔버스(#liveEmptyState) 드래그 시 창 이동 호출 + 최근 목록 메뉴 자동 열림 차단
  stage.classList.add("is-empty");
  recentMenu.classList.add("hidden");
  fire(stage, "mousedown", { target: emptyState, clientX: 150, clientY: 150, buttons: 1 });
  fire(ctx.document, "mousemove", { target: emptyState, clientX: 175, clientY: 165, buttons: 1 });
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(dragStarts, 2);
  fire(emptyState, "click", { target: emptyState, clientX: 175, clientY: 165, detail: 1 });
  assert.equal(recentMenu.classList.contains("hidden"), true);
});

test("AI 더빙 팝오버 속도 선택창 확장·하단 한줄 배치 및 클립보드 '무시' 문구·폴백 썸네일 구조를 유지한다", () => {
  const fs = require("fs");
  const html = fs.readFileSync("ui/index.html", "utf8");
  const css = fs.readFileSync("ui/style.css", "utf8");
  assert.ok(html.includes('id="youtubeClipboardDismiss"'));
  assert.ok(html.includes(">무시</button>"));
  assert.ok(html.includes('class="youtube-clipboard-art-fallback"'));
  assert.ok(html.includes('class="cp-tts-footer-row"'));
  assert.ok(css.includes("flex: 0 0 80px;"));
  assert.ok(css.includes("grid-template-columns: 54px minmax(0, 1fr);"));
});

test("자막 이동(jumpLiveVideoTo) 시 핸드오프 바닥값을 해제하고 미캐시 자막 합성을 잠시 대기해 해당 자막부터 더빙한다", async () => {
  const { ctx, elements, state } = bootUiRuntime();
  const intervals = new Map();
  let intervalId = 0;
  ctx.setInterval = (fn, ms) => { const id = ++intervalId; intervals.set(id, { fn, ms }); return id; };
  ctx.clearInterval = (id) => { intervals.delete(id); };
  const video = elements.get("liveVideo");
  video.readyState = 4;
  video.duration = 120;
  let playCalls = 0;
  video.pause = () => { video.paused = true; };
  video.play = async () => { video.paused = false; playCalls += 1; };

  state.liveVideoPath = "https://www.youtube.com/watch?v=test_seek_dub";
  state.liveSessionId = "sess_seek_dub";
  state.liveHandoffAudio = { phase: "original", positionSec: 12.0, firstDubComplete: false };
  elements.get("liveTtsEnabled").checked = true;

  let clipReady = false;
  let seekAnchor = null;
  let seekSegIdx = null;
  let tickCount = 0;
  ctx.__setTestSeekStub = ({
    getReady: () => clipReady,
    onSeek: (sec, idx) => { seekAnchor = sec; seekSegIdx = idx; },
    onTick: () => { tickCount += 1; },
  });
  vm.runInContext(`
    liveTtsDubber = {
      isEnabled: () => true,
      syncMediaRouting: () => {},
      handleSeek: (opts) => { __setTestSeekStub.onSeek(opts?.seekTargetSec ?? null, opts?.targetSegIndex ?? null); },
      assessFirstDubReadiness: (_t, _st, idx) =>
        __setTestSeekStub.getReady()
          ? { ready: true, reason: "first_dub_ready", targetIndex: idx ?? 1 }
          : { ready: false, reason: "awaiting_first_dub", targetIndex: idx ?? 1 },
      getState: () => ({ enabled: true, lastErrorMessage: "" }),
      tick: () => { __setTestSeekStub.onTick(); },
    };
  `, ctx);

  ctx.jumpLiveVideoTo(45.0, true, { targetSegIndex: 96 });
  assert.equal(state.liveHandoffAudio, null);
  assert.equal(seekAnchor, 45.0);
  assert.equal(seekSegIdx, 96);
  assert.equal(playCalls, 0);

  // seeking/seeked 이벤트가 연쇄 발생해도 targetSegIndex=96 보존
  video.currentTime = 44.96;
  for (const fn of video.listeners.get("seeking") || []) fn();
  assert.equal(seekSegIdx, 96);
  for (const fn of video.listeners.get("seeked") || []) fn();
  assert.equal(seekSegIdx, 96);

  const seekProbe = [...intervals.values()].find(({ ms }) => ms === 60);
  assert.ok(seekProbe);
  seekProbe.fn();
  assert.equal(playCalls, 0);

  clipReady = true;
  seekProbe.fn();
  assert.equal(playCalls, 1);
  assert.ok(tickCount >= 2);
});

test("SnapPlayerBgmPreserver activates partial stems with 0.2s initial offset and swaps rolling upgrades without dropping stemRouted", async () => {
  const rootDir = path.resolve(__dirname, "..");
  const bgmJs = fs.readFileSync(path.join(rootDir, "ui", "modules", "bgm-preserver.js"), "utf8");
  const makeAudio = (id) => {
    const listeners = new Map();
    const attrs = new Map();
    const el = {
      id,
      preload: "auto",
      style: {},
      dataset: {},
      paused: true,
      seeking: false,
      readyState: 4,
      currentTime: 0,
      playbackRate: 1,
      volume: 1,
      muted: false,
      setAttribute(k, v) { attrs.set(k, String(v)); },
      getAttribute(k) { return attrs.get(k) ?? null; },
      removeAttribute(k) { attrs.delete(k); },
      addEventListener(ev, fn) {
        if (!listeners.has(ev)) listeners.set(ev, []);
        listeners.get(ev).push(fn);
      },
      removeEventListener(ev, fn) {
        const arr = listeners.get(ev);
        if (!arr) return;
        const idx = arr.indexOf(fn);
        if (idx >= 0) arr.splice(idx, 1);
      },
      dispatch(ev) {
        for (const fn of [...(listeners.get(ev) || [])]) fn();
      },
      get src() { return attrs.get("src") || ""; },
      set src(v) { attrs.set("src", String(v)); },
      load() {},
      play() { el.paused = false; el.dispatch("playing"); return Promise.resolve(); },
      pause() { el.paused = true; },
    };
    return el;
  };
  const elMap = new Map();
  const storage = new Map([["snapplayer.tts.preserve_bgm", "1"]]);
  const pollResponses = [
    {
      stem_id: "stem_roll",
      status: "partial",
      is_partial: true,
      revision: 2,
      ready_start_sec: 0,
      ready_end_sec: 60,
      backend_id: "htdemucs",
      instrumental_url: "/api/audio/separation/stem_roll/instrumental?stage=partial&rev=2",
    },
    {
      stem_id: "stem_roll",
      status: "partial",
      is_partial: true,
      revision: 3,
      ready_start_sec: 0,
      ready_end_sec: 120,
      backend_id: "htdemucs",
      instrumental_url: "/api/audio/separation/stem_roll/instrumental?stage=partial&rev=3",
    },
  ];
  const timerQueue = [];
  const sandbox = {
    console,
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    document: {
      getElementById: (id) => elMap.get(id) || null,
      createElement: (tag) => (tag === "audio" ? makeAudio(`created_${elMap.size}`) : {}),
      body: {
        appendChild: (node) => { if (node?.id) elMap.set(node.id, node); },
      },
    },
    performance: { now: () => 5000 },
    setTimeout: (fn) => { timerQueue.push(fn); return timerQueue.length; },
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    fetch: async (url) => {
      if (String(url).includes("/start")) {
        return {
          ok: true,
          json: async () => ({
            stem_id: "stem_roll",
            status: "partial",
            is_partial: true,
            revision: 1,
            ready_start_sec: 0,
            ready_end_sec: 24,
            backend_id: "htdemucs",
            instrumental_url: "/api/audio/separation/stem_roll/instrumental?stage=partial&rev=1",
          }),
        };
      }
      return { ok: true, json: async () => pollResponses.shift() || { stem_id: "stem_roll", status: "completed" } };
    },
  };
  sandbox.window = sandbox;
  vm.runInNewContext(bgmJs, sandbox);

  let allowStem = false;
  const video = { muted: false, volume: 1.0, playbackRate: 1.0, currentTime: 5.0, paused: false, ended: false, readyState: 4 };
  const activeHistory = [];
  const ctrl = sandbox.SnapPlayerBgmPreserver.createBgmPreserver({
    getVideo: () => video,
    getSessionId: () => "sess_roll",
    getVideoPath: () => "C:\\video\\roll.mp4",
    isTtsEnabled: () => true,
    setStemOutput: () => allowStem,
    onRestoreRouting: () => activeHistory.push(ctrl.isActive()),
  });

  try {
    ctrl.syncState();
    await new Promise((r) => setTimeout(r, 15));
    const a1 = elMap.get("liveBgmAudio");
    assert.ok(a1);
    // AudioContext suspended(allowStem=false)이면 거짓으로 active=true 보고 금지
    assert.equal(ctrl.isActive(), false);

    // 0.18s 초기 오차가 있더라도 DRIFT_TOLERANCE_SEC(0.25s) 이내면 partial 단계에서 즉시 보컬 제거 활성화
    allowStem = true;
    a1.currentTime = 4.82;
    ctrl.syncPlayback(false);
    assert.equal(ctrl.isActive(), true);

    // rev=2 로드 중 rev=3이 덮어쓰더라도 이전 리스너가 standby.pause()를 호출하거나 stemRouted가 끊기지 않아야 함
    video.currentTime = 12.0;
    await timerQueue.shift()();
    const standby = elMap.get("liveBgmAudioStandby");
    assert.ok(standby);
    assert.equal(ctrl.isActive(), true);
    await timerQueue.shift()();
    assert.equal(ctrl.isActive(), true);

    activeHistory.length = 0;
    standby.dispatch("loadedmetadata");
    standby.dispatch("canplay");
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(standby.paused, false);
    assert.equal(ctrl.isActive(), true);
    assert.equal(activeHistory.includes(false), false);
  } finally {
    ctrl.destroy();
  }
});

test("rebuildLiveTranscript defers scroll while panel is hidden and syncLiveTranscriptViewport snaps to paused timestamp on reveal", () => {
  const { ctx, state } = bootUiRuntime();
  ctx.requestAnimationFrame = (fn) => {
    if (typeof fn === "function") fn();
    return 1;
  };
  const getEl = (id) => ctx.document.getElementById(id);
  const wrap = getEl("liveTranscriptWrap");
  const autoChk = getEl("liveAutoScroll");
  const liveVideo = getEl("liveVideo");
  autoChk.checked = true;
  liveVideo.setAttribute("src", "https://www.youtube.com/watch?v=sync1234567");
  liveVideo.paused = true;
  liveVideo.currentTime = 45.0;

  const origCreateElement = ctx.document.createElement;
  ctx.document.createTextNode = (txt) => ({ nodeType: 3, textContent: String(txt || "") });
  ctx.document.createElement = (tag) => {
    const node = origCreateElement(tag);
    node.querySelector = (sel) => {
      if (!node._sub) node._sub = new Map();
      if (!node._sub.has(sel)) {
        const child = makeMockElement(sel);
        child.value = "";
        child.style = { width: "", height: "", setProperty() {}, removeProperty() {} };
        node._sub.set(sel, child);
      }
      return node._sub.get(sel);
    };
    node.querySelectorAll = () => [];
    return node;
  };
  const cards = new Map();
  const scrollCalls = [];
  wrap.scrollTop = 1800;
  wrap.clientHeight = 0;
  wrap.scrollHeight = 0;
  wrap.getBoundingClientRect = () =>
    wrap.clientHeight > 0 ? { top: 100, height: wrap.clientHeight } : { top: 0, height: 0 };
  wrap.scrollTo = ({ top, behavior }) => {
    wrap.scrollTop = top;
    scrollCalls.push({ top, behavior });
  };
  wrap.querySelector = (sel) => {
    const m = /^\.transcript-card\[data-index="(\d+)"\]$/.exec(sel || "");
    if (!m) return null;
    const idx = Number(m[1]);
    if (!cards.has(idx)) {
      const c = makeMockElement(`card-${idx}`);
      c.getBoundingClientRect = () => ({
        top: 100 + idx * 90 - wrap.scrollTop,
        height: 80,
      });
      cards.set(idx, c);
    }
    return cards.get(idx);
  };
  wrap.querySelectorAll = (sel) => {
    if (sel === ".transcript-card") return Array.from(cards.values());
    return [];
  };

  const segments = Array.from({ length: 12 }, (_, idx) => ({
    index: idx,
    start_sec: idx * 4.5,
    end_sec: (idx + 1) * 4.5,
    source_text: `Source ${idx}`,
    translated_text: `번역 ${idx}`,
  }));

  // 1) YouTube 홈 상태(hidden, clientHeight=0)에서 세그먼트 재구성 시 이전 scrollTop은 초기화되고 실측 전 scrollTo는 보류됨
  ctx.rebuildLiveTranscript(segments);
  assert.equal(wrap.scrollTop, 0);
  assert.equal(scrollCalls.length, 0);
  assert.equal(state.liveActiveSegIndex, null);
  assert.equal(state.liveRecentSegIndex, 10);
  assert.equal(cards.get(10).classList.contains("recent-seg"), true);

  // 2) 플레이어 전환으로 목록이 표시되자마자 일시정지 상태여도 현재 재생 위치 카드(#10)로 즉시 스냅 정렬됨
  wrap.clientHeight = 300;
  wrap.scrollHeight = 1400;
  const ok = ctx.window.__snapSyncTranscriptViewport({ force: true, instant: true });
  assert.equal(ok, true);
  assert.equal(scrollCalls.length, 1);
  assert.equal(scrollCalls[0].behavior, "auto");
  assert.ok(scrollCalls[0].top > 600, `expected scrollTop centered near card #10, got ${scrollCalls[0].top}`);
});

test("handoff vocal suppression stays off in original phase, engages immediately on first dub cue, and stays latched if stem pauses", () => {
  let stemActiveNow = false;
  let capturedOpts = null;
  const { ctx, state } = bootUiRuntime();
  ctx.window.SubstreamTtsDubber = {
    createTtsDubber(opts) {
      capturedOpts = opts;
      return {
        isEnabled: () => true,
        setEnabled() {},
        updateConfig() {},
        syncMediaRouting() {},
        handleSeek() {},
        resetMedia() {},
        destroy() {},
      };
    },
  };
  ctx.window.SnapPlayerBgmPreserver = {
    createBgmPreserver() {
      return {
        isEnabled: () => true,
        isActive: () => stemActiveNow,
        getProgressInfo: () => ({ phase: stemActiveNow ? "partial" : "separating", progressPct: 25 }),
        setEnabled() {},
        syncState() {},
        syncPlayback() {},
        resetMedia() {},
      };
    },
  };
  const getEl = (id) => ctx.document.getElementById(id);
  getEl("liveTtsEnabled").checked = true;
  vm.runInContext("liveTtsDubber = null; liveBgmPreserver = null;", ctx);
  ctx.ensureTtsDubber();
  ctx.ensureBgmPreserver();
  assert.ok(capturedOpts);

  // 1) 핸드오프 직후 original(유튜브/원어 청취) 단계에서는 보컬 억제가 꺼져 있음
  state.liveHandoffAudio = {
    phase: "original",
    positionSec: 45,
    firstDubComplete: false,
    vocalSuppressionLatched: false,
  };
  assert.equal(capturedOpts.isRealtimeVocalCancelActive(), false);

  // 2) 첫 더빙 발화가 시작되면 즉시 phase='dubbing', vocalSuppressionLatched=true 되어 실시간 보컬 억제 필터 즉시 가동
  capturedOpts.onCueAudioStart();
  assert.equal(state.liveHandoffAudio.phase, "dubbing");
  assert.equal(state.liveHandoffAudio.vocalSuppressionLatched, true);
  assert.equal(capturedOpts.isRealtimeVocalCancelActive(), true);

  // 3) AI 스템 활성화 -> phase 전환 후 스킵 등으로 AI 스템이 일시 비활성화되어도 실시간 보컬 억제가 즉시 인계되어 꺼지지 않음
  stemActiveNow = true;
  assert.equal(capturedOpts.isRealtimeVocalCancelActive(), false);
  stemActiveNow = false;
  assert.equal(capturedOpts.isRealtimeVocalCancelActive(), true);
});

test("unified toolbar stop button renders inline 4-stage priority pipeline (asr, translate, dub, bgm) without extra area", () => {
  const { ctx, state, elements } = bootUiRuntime();
  const makeNode = (attr, val) => ({
    dataset: { [attr]: val },
    classList: {
      classes: new Set(),
      toggle(cls, force) {
        if (force === undefined) {
          if (this.classes.has(cls)) this.classes.delete(cls);
          else this.classes.add(cls);
        } else if (force) this.classes.add(cls);
        else this.classes.delete(cls);
      },
      contains(cls) { return this.classes.has(cls); },
      remove(...cls) { cls.forEach((c) => this.classes.delete(c)); },
    },
  });
  const stripNodes = ["asr", "translate", "dub", "bgm"].map((k) => makeNode("pipe", k));
  const stepNodes = ["asr", "translate", "dub", "bgm"].map((k) => makeNode("step", k));
  const stripEl = elements.get("playerPipelineStrip");
  stripEl.querySelectorAll = () => stripNodes;
  const stepsEl = elements.get("liveWorkSteps");
  stepsEl.querySelectorAll = (sel) => (sel === "[data-step]" ? stepNodes : []);
  stepsEl.querySelector = () => stepNodes[2];

  ctx.window.SubstreamTtsDubber = {
    createTtsDubber: () => ({
      isEnabled: () => true, setEnabled() {}, updateConfig() {},
      syncMediaRouting() {}, resetMedia() {}, destroy() {},
    }),
  };
  let bgmPhaseNow = "separating";
  ctx.window.SnapPlayerBgmPreserver = {
    createBgmPreserver: () => ({
      isEnabled: () => true,
      isActive: () => bgmPhaseNow === "ready",
      getProgressInfo: () => ({ phase: bgmPhaseNow, progressPct: bgmPhaseNow === "ready" ? 100 : 35 }),
      setEnabled() {}, syncState() {}, syncPlayback() {}, resetMedia() {},
    }),
  };
  const getEl = (id) => ctx.document.getElementById(id);
  getEl("liveTtsEnabled").checked = true;
  getEl("liveHudTtsPreserveBgmChk").checked = true;
  vm.runInContext("liveTtsDubber = null; liveBgmPreserver = null;", ctx);
  ctx.ensureTtsDubber();
  ctx.ensureBgmPreserver();

  state.liveVideoPath = "english_demo.mp4";
  state.liveSessionId = "pipe-ui-sess";
  state.liveWorkActive = true;
  state.liveWorkPhase = "translate";
  state.liveWorkPercent = 28;
  state.liveLastTtsPhase = "synth";
  ctx.syncLiveWorkUI();

  const btn = elements.get("playerWorkActionBtn");
  assert.equal(btn.classList.contains("hidden"), false);
  assert.equal(stripEl.classList.contains("hidden"), false);
  const byPipe = Object.fromEntries(stripNodes.map((n) => [n.dataset.pipe, n.classList.classes]));
  assert.ok(byPipe.asr.has("is-done"));
  assert.ok(byPipe.translate.has("is-active"));
  assert.ok(byPipe.dub.has("is-active"));
  assert.ok(byPipe.bgm.has("is-active"));
  assert.match(btn.title, /①음성인식.*②자막.*③더빙.*④보컬 제거/);

  bgmPhaseNow = "ready";
  state.liveCompleted = true;
  ctx.syncLiveWorkUI();
  assert.equal(btn.classList.contains("hidden"), true);
});

test("sequential pipeline enforces video original -> subtitle -> dubbing -> vocal removal order across cutover grace seeking", () => {
  let ttsOpts = null;
  let bgmOpts = null;
  const { ctx, state, elements } = bootUiRuntime();
  ctx.window.SubstreamTtsDubber = {
    createTtsDubber(opts) {
      ttsOpts = opts;
      return {
        isEnabled: () => true,
        setEnabled() {},
        updateConfig() {},
        syncMediaRouting() {},
        handleSeek() {},
        resetMedia() {},
        destroy() {},
      };
    },
  };
  ctx.window.SnapPlayerBgmPreserver = {
    createBgmPreserver(opts) {
      bgmOpts = opts;
      return {
        isEnabled: () => true,
        isActive: () => false,
        getProgressInfo: () => ({ phase: "idle", progressPct: 0 }),
        setEnabled() {},
        syncState() {},
        syncPlayback() {},
        resetMedia() {},
      };
    },
  };
  const getEl = (id) => ctx.document.getElementById(id);
  getEl("liveTtsEnabled").checked = true;
  getEl("liveHudTtsPreserveBgmChk").checked = true;
  vm.runInContext("liveTtsDubber = null; liveBgmPreserver = null;", ctx);
  ctx.ensureTtsDubber();
  ctx.ensureBgmPreserver();
  assert.ok(ttsOpts && bgmOpts);

  // 1) 컷오버 직후 original 단계 + 비동기 seeking 유예 내에서는 보컬 제거/AI 분리 차단
  state.liveHandoffAudio = {
    phase: "original",
    positionSec: 30,
    firstDubComplete: false,
    vocalSuppressionLatched: false,
    cutoverGraceUntilMs: ctx.performance.now() + 1400,
  };
  assert.equal(ttsOpts.isRealtimeVocalCancelActive(), false);
  assert.equal(bgmOpts.canRouteStem(), false);
  assert.equal(bgmOpts.canStartSeparation(), false);

  // 컷오버 seeking 유예 중에는 original 상태가 소실되지 않아야 함
  const video = elements.get("liveVideo");
  for (const fn of video.listeners.get("seeking") || []) fn();
  assert.equal(state.liveHandoffAudio?.phase, "original");
  assert.equal(ttsOpts.isRealtimeVocalCancelActive(), false);
  assert.equal(bgmOpts.canStartSeparation(), false);

  // 2) 첫 더빙 발화(onCueAudioStart)가 시작되면 즉시 보컬 제거·AI 분리 개방
  ttsOpts.onCueAudioStart();
  assert.equal(state.liveHandoffAudio?.phase, "dubbing");
  assert.equal(ttsOpts.isRealtimeVocalCancelActive(), true);
  assert.equal(bgmOpts.canRouteStem(), true);
  assert.equal(bgmOpts.canStartSeparation(), true);
});

test("dub pipeline waits until subtitles cover playback and avoids premature vocal unlock before first sub", () => {
  const { ctx, state, elements } = bootUiRuntime();
  let fakeNow = 50000;
  ctx.performance.now = () => fakeNow;
  let cachedCount = 0;
  let inflightCount = 0;
  ctx.window.SubstreamTtsDubber = {
    createTtsDubber: () => ({
      isEnabled: () => true,
      getTelemetry: () => ({ cachedCount, inflightCount }),
      setEnabled() {}, updateConfig() {}, syncMediaRouting() {}, resetMedia() {}, destroy() {},
    }),
  };
  ctx.window.SnapPlayerBgmPreserver = {
    createBgmPreserver: () => ({
      isEnabled: () => true,
      isActive: () => false,
      getProgressInfo: () => ({ phase: "idle", progressPct: 0 }),
      setEnabled() {}, syncState() {}, syncPlayback() {}, resetMedia() {},
    }),
  };
  const getEl = (id) => ctx.document.getElementById(id);
  getEl("liveTtsEnabled").checked = true;
  getEl("liveHudTtsPreserveBgmChk").checked = true;
  vm.runInContext("liveTtsDubber = null; liveBgmPreserver = null;", ctx);
  ctx.ensureTtsDubber();
  ctx.ensureBgmPreserver();

  const video = elements.get("liveVideo");
  video.currentTime = 40;
  state.liveWaitingForFirstDub = true;
  state.liveDubSessionStartedAtMs = 10000; // 스테이징이 40초 걸렸더라도 아직 자막 미도착이면 차단
  state.liveFirstSubArrivedAtMs = 0;
  state.liveSegments = [];
  state.liveIntervals = [];
  state.liveLastTtsPhase = "ready";

  // 자막이 없으면 ttsPhase=ready여도 더빙 완료(done)로 표시하면 안 됨
  assert.equal(ctx.resolveLivePipelineStages().dub.status, "queued");
  assert.equal(ctx.canStartBgmSeparation(), false);

  // 자막 1개가 0~10초에 도착했지만 재생 위치(40초)를 덮지 못하고 있으면 여전히 보컬 제거 대기
  state.liveFirstSubArrivedAtMs = 15000;
  state.liveSegments = [{ start_sec: 0, end_sec: 10, translated_text: "intro" }];
  assert.equal(ctx.resolveLivePipelineStages().dub.status, "queued");
  assert.equal(ctx.canStartBgmSeparation(), false);

  // 첫 더빙 합성 중(inflightCount > 0, cachedCount === 0)에는 완료(초록) 대신 진행 중(active)으로 표시
  inflightCount = 1;
  assert.equal(ctx.resolveLivePipelineStages().dub.status, "active");

  // 현재 재생 위치(40초)에 자막이 도달하고 무음 폴백 12초가 지나면 안전하게 개방
  state.liveIntervals = [{ start_sec: 35, end_sec: 45 }];
  assert.equal(ctx.canStartBgmSeparation(), true);
  cachedCount = 1;
  assert.equal(ctx.resolveLivePipelineStages().dub.status, "done");
});

test("seekbar chapter tooltip shows only timestamp, compact AI prefix badge for AI chapters, and chapter title", () => {
  const { ctx, state, elements } = bootUiRuntime();
  const rafQueue = [];
  ctx.requestAnimationFrame = (fn) => {
    rafQueue.push(fn);
    return rafQueue.length;
  };
  ctx.cancelAnimationFrame = () => {};
  const flushRaf = () => {
    while (rafQueue.length > 0) rafQueue.shift()();
  };
  const seekBar = elements.get("liveHudSeekBar");
  seekBar.getBoundingClientRect = () => ({ left: 0, width: 100 });
  const video = elements.get("liveVideo");
  video.duration = 200;
  state.liveDurationSec = 200;

  ctx.setupLivePlayerControls();
  const pointerMoveHandlers = seekBar.listeners.get("pointermove") || [];
  assert.ok(pointerMoveHandlers.length > 0);

  // 1) 공식 챕터: 자막 미처리·공식 챕터 문구 없이 시간 + 챕터 제목만 표시
  ctx.setupChaptersForMedia([{ start_sec: 40, end_sec: 90, title: "빛·기상 조건" }], { source: "official" });
  for (const fn of pointerMoveHandlers) fn({ clientX: 25 }); // 50s
  flushRaf();

  const tooltip = elements.get("liveHudSeekTooltip");
  assert.equal(elements.get("liveHudSeekTooltipTime").textContent, "00:50");
  assert.equal(elements.get("liveHudSeekTooltipSource").textContent, "");
  assert.equal(elements.get("liveHudSeekTooltipChapter").textContent, "빛·기상 조건");
  assert.equal(tooltip.classList.contains("has-chapter"), true);
  assert.equal(tooltip.classList.contains("is-ai-chapter"), false);

  // 2) AI 생성 챕터: 짧은 AI 말머리 배지 + 챕터 제목 표시
  ctx.setupChaptersForMedia([{ start_sec: 40, end_sec: 90, title: "핵심 원리 요약" }], { source: "ai_summary" });
  for (const fn of pointerMoveHandlers) fn({ clientX: 30 }); // 60s
  flushRaf();

  assert.equal(elements.get("liveHudSeekTooltipTime").textContent, "01:00");
  assert.equal(elements.get("liveHudSeekTooltipSource").textContent, "AI");
  assert.equal(elements.get("liveHudSeekTooltipChapter").textContent, "핵심 원리 요약");
  assert.equal(tooltip.classList.contains("has-chapter"), true);
  assert.equal(tooltip.classList.contains("is-ai-chapter"), true);
});

test("seekbar thumbnail preview slices sprite coordinates across YouTube sheets and handles async local storyboard polling", async () => {
  const { ctx, state, elements } = bootUiRuntime({
    fetchImpl: async (reqUrl) => {
      if (String(reqUrl).includes("/api/media/local-storyboard")) {
        return {
          ok: true,
          json: async () => ({
            kind: "local",
            status: "ready",
            frame_width: 176,
            frame_height: 99,
            sheets: [
              { url: "/api/media/local-storyboard-sheet?key=0123456789abcdef&sheet=0", cols: 5, rows: 5, count: 10, start_sec: 0, end_sec: 100 },
            ],
          }),
        };
      }
      return { ok: true, json: async () => ({}) };
    },
  });
  const rafQueue = [];
  ctx.requestAnimationFrame = (fn) => {
    rafQueue.push(fn);
    return rafQueue.length;
  };
  ctx.cancelAnimationFrame = () => {};
  const flushRaf = () => {
    while (rafQueue.length > 0) rafQueue.shift()();
  };

  const seekBar = elements.get("liveHudSeekBar");
  seekBar.getBoundingClientRect = () => ({ left: 0, width: 100 });
  const video = elements.get("liveVideo");
  video.duration = 200;
  state.liveDurationSec = 200;
  ctx.setupLivePlayerControls();
  const pointerMoveHandlers = seekBar.listeners.get("pointermove") || [];

  // 1) YouTube 스토리보드 2장 시트 좌표 슬라이싱 검증
  ctx.attachLiveVideo("https://www.youtube.com/watch?v=sbUiTest0001", {
    title: "SB Demo",
    duration_sec: 200,
    preview_url: "/api/media/youtube-stream?url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3DsbUiTest0001",
    storyboard: {
      kind: "youtube",
      status: "ready",
      frame_width: 160,
      frame_height: 90,
      sheets: [
        { url: "/api/media/youtube-storyboard?url=x&sheet=0", cols: 5, rows: 5, count: 25, start_sec: 0, end_sec: 100 },
        { url: "/api/media/youtube-storyboard?url=x&sheet=1", cols: 5, rows: 5, count: 25, start_sec: 100, end_sec: 200 },
      ],
    },
  });
  video.duration = 200;
  state.liveDurationSec = 200;

  // 108s -> 시트 1, localRatio = 0.08 -> frameIdx = 2 -> col=2, row=0 -> -352px 0px
  for (const fn of pointerMoveHandlers) fn({ clientX: 54 });
  flushRaf();

  const tooltip = elements.get("liveHudSeekTooltip");
  const thumb = elements.get("liveHudSeekTooltipThumb");
  assert.equal(tooltip.classList.contains("has-thumb"), true);
  assert.equal(thumb.style.width, "176px");
  assert.equal(thumb.style.height, "99px");
  assert.equal(thumb.style.backgroundSize, "880px auto");
  assert.equal(thumb.style.backgroundPosition, "-352px -0px");
  assert.match(thumb.style.backgroundImage, /youtube-storyboard\?url=x&sheet=1/);

  // 2) 로컬 영상 연결 시 /api/media/local-storyboard 자동 조회 및 썸네일 적용
  ctx.attachLiveVideo("C:\\videos\\sample_local.mp4", { title: "Local Demo", duration_sec: 100 });
  await new Promise((resolve) => setTimeout(resolve, 0));
  video.duration = 100;
  state.liveDurationSec = 100;

  // 55s -> frameIdx = 5 -> col=0, row=1 -> -0px -99px
  for (const fn of pointerMoveHandlers) fn({ clientX: 55 });
  flushRaf();

  assert.equal(tooltip.classList.contains("has-thumb"), true);
  assert.equal(thumb.style.backgroundPosition, "-0px -99px");
  assert.match(thumb.style.backgroundImage, /local-storyboard-sheet\?key=0123456789abcdef&sheet=0/);
});

// ── 병합 섹션: test_overlay_speaker.cjs ──
(() => {
const test = require("node:test");
const assert = require("node:assert/strict");

const overlaySpk = require("../ui/overlay-speaker.js");

test("shouldShowOverlaySpeakerPrefix는 AI 더빙 남·여 자동 매칭(auto) + 남·여 혼재 시에만 표시한다", () => {
  const mixedSegs = [
    { index: 1, speaker: "S1", speaker_gender: "male" },
    { index: 2, speaker: "S2", speaker_gender: "female" },
  ];
  const singleGenderSegs = [
    { index: 1, speaker: "S1", speaker_gender: "male" },
    { index: 2, speaker: "S3", speaker_gender: "male" },
  ];

  // 동일 성별만 있는 영상은 자동 더빙이어도 오버레이 접두 생략
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: singleGenderSegs,
      ttsEnabled: true,
      ttsVoiceId: "auto",
    }),
    false
  );

  // 남·여 혼재 + AI 더빙 자동 매칭 -> 표시
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: mixedSegs,
      ttsEnabled: true,
      ttsVoiceId: "auto",
    }),
    true
  );

  // 남자 성우(M4) / 여자 성우(F1) 고정 선택 -> 숨김
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: mixedSegs,
      ttsEnabled: true,
      ttsVoiceId: "M4",
    }),
    false
  );
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: mixedSegs,
      ttsEnabled: true,
      ttsVoiceId: "F1",
    }),
    false
  );

  // AI 더빙 꺼짐 -> 숨김
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: mixedSegs,
      ttsEnabled: false,
      ttsVoiceId: "auto",
    }),
    false
  );
});

test("formatOverlaySpeakerPrefix는 남/여 2분류만 반환하고 화자 번호·기호를 붙이지 않는다", () => {
  const segs = [
    { speaker: "S1", speaker_gender: "male" },
    { speaker: "S2", speaker_gender: "female" },
    { speaker: "S3", speaker_gender: "male" },
    { speaker: "S4", speaker_gender: "" },
  ];
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(segs[0], segs), "남");
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(segs[1], segs), "여");
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(segs[2], segs), "남");
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(segs[3], segs), "");
});

test("speakerColorClass는 화자 번호(S1/S2)가 아닌 성별 기준으로 남자=파랑(gender-male), 여자=분홍(gender-female) 클래스를 반환한다", () => {
  assert.equal(overlaySpk.speakerColorClass("S2", "male"), "gender-male");
  assert.equal(overlaySpk.speakerColorClass("S1", "female"), "gender-female");
  assert.equal(overlaySpk.speakerColorClass("S1", ""), "gender-unset");
});

test("shouldShowTranscriptSpeakerBadge는 TTS 남·여 자동 매칭(auto)이 켜졌을 때만 자막 목록 성별 배지를 표시한다", () => {
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      ttsEnabled: false,
      ttsEngine: "supertonic",
      ttsVoiceId: "auto",
    }),
    false
  );
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      ttsEnabled: true,
      ttsEngine: "supertonic",
      ttsVoiceId: "M3",
    }),
    false
  );
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      ttsEnabled: true,
      ttsEngine: "qwen3_clone",
      ttsVoiceId: "clone",
    }),
    false
  );
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      ttsEnabled: true,
      ttsEngine: "supertonic",
      ttsVoiceId: "auto",
    }),
    true
  );
});
})();

// ── 병합 섹션: test_seek_preview.cjs ──
(() => {
const test = require("node:test");
const assert = require("node:assert/strict");

const { createController } = require("../ui/modules/seek-preview.js");

function makeHarness({ isYouTube = false, imageCtor = null, fetchImpl = null } = {}) {
  const state = {
    liveStoryboard: null,
    liveStoryboardPollTimer: null,
    liveStoryboardToken: 0,
    liveVideoPath: "sample.mp4",
    liveDurationSec: 120,
  };
  const ctrl = createController({
    state,
    el: (id) => (id === "liveVideo" ? { duration: 120 } : null),
    isYouTubeUrl: () => isYouTube,
    imageCtor,
    fetchImpl,
  });
  return { state, ctrl };
}

test("resolveSeekStoryboardTile computes sprite coordinates and clamps portrait frame height to 132px", () => {
  const { state, ctrl } = makeHarness();
  const landscape = ctrl.setLiveStoryboardSpec(
    {
      frame_width: 160,
      frame_height: 90,
      sheets: [
        {
          url: "/sb0.jpg",
          start_sec: 0,
          end_sec: 100,
          cols: 5,
          rows: 2,
          count: 10,
        },
      ],
    },
    "sample.mp4",
  );
  assert.ok(landscape);
  // t=55 -> localRatio=0.55 -> frameIdx=5 -> col=0, row=1
  const tile = ctrl.resolveSeekStoryboardTile(55);
  assert.equal(tile.ready, true);
  assert.equal(tile.cardW, 176);
  assert.equal(tile.cardH, 99);
  assert.equal(tile.bgSize, "880px auto");
  assert.equal(tile.bgPos, "-0px -99px");

  // 세로 영상(9:16)은 카드 높이를 132px 이하로 제한하고 너비를 비율 축소
  ctrl.setLiveStoryboardSpec(
    {
      frame_width: 90,
      frame_height: 160,
      sheets: [{ url: "/portrait.jpg", start_sec: 0, end_sec: 60, cols: 4, rows: 1, count: 4 }],
    },
    "portrait.mp4",
  );
  state.liveVideoPath = "portrait.mp4";
  const portraitTile = ctrl.resolveSeekStoryboardTile(30);
  assert.equal(portraitTile.ready, true);
  assert.equal(portraitTile.cardH, 132);
  assert.ok(portraitTile.cardW >= 76 && portraitTile.cardW < 100);
});

test("setupLiveStoryboardForMedia invalidates stale requests and clears pending poll timers on media switch", async () => {
  const fetchUrls = [];
  const fakeImages = [];
  class FakeImage {
    constructor() {
      this.onload = null;
      this.onerror = null;
      this._src = "";
      fakeImages.push(this);
    }
    set src(val) {
      this._src = val;
    }
  }
  const { state, ctrl } = makeHarness({
    imageCtor: FakeImage,
    fetchImpl: async (url) => {
      fetchUrls.push(url);
      return { ok: true, json: async () => ({ status: "generating" }) };
    },
  });

  state.liveVideoPath = "first.mp4";
  ctrl.setupLiveStoryboardForMedia("first.mp4", null);
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(fetchUrls.length, 1);
  assert.ok(state.liveStoryboardPollTimer !== null);

  state.liveVideoPath = "second.mp4";
  ctrl.setupLiveStoryboardForMedia("second.mp4", {
    storyboard: {
      frame_width: 160,
      frame_height: 90,
      sheets: [{ url: "/second.jpg", start_sec: 0, end_sec: 30, cols: 3, rows: 1, count: 3 }],
    },
  });
  assert.equal(state.liveStoryboardPollTimer, null);
  assert.equal(state.liveStoryboardToken, 2);

  let loadedFired = 0;
  const pendingTile = ctrl.resolveSeekStoryboardTile(10, () => {
    loadedFired += 1;
  });
  assert.deepEqual(pendingTile, { ready: false });
  assert.equal(fakeImages.length, 1);
  fakeImages[0].onload();
  assert.equal(loadedFired, 1);
  const readyTile = ctrl.resolveSeekStoryboardTile(10);
  assert.equal(readyTile.ready, true);
});
})();

// ── 병합 섹션: test_auto_scroll_controller.cjs ──
(() => {
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createAutoScrollController } = require('../ui/auto-scroll-controller.js');

function makeFakeClock() {
  let nowMs = 1000;
  let nextId = 1;
  const timers = new Map();

  return {
    now: () => nowMs,
    setTimeout(fn, delay) {
      const id = nextId++;
      timers.set(id, { at: nowMs + delay, every: null, fn });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    setInterval(fn, interval) {
      const id = nextId++;
      timers.set(id, { at: nowMs + interval, every: interval, fn });
      return id;
    },
    clearInterval(id) {
      timers.delete(id);
    },
    advance(ms) {
      const target = nowMs + ms;
      while (true) {
        let earliestId = null;
        let earliestAt = Infinity;
        for (const [id, entry] of timers.entries()) {
          if (entry.at <= target && entry.at < earliestAt) {
            earliestAt = entry.at;
            earliestId = id;
          }
        }
        if (earliestId === null) break;
        const entry = timers.get(earliestId);
        nowMs = entry.at;
        if (entry.every !== null) {
          entry.at = nowMs + entry.every;
        } else {
          timers.delete(earliestId);
        }
        entry.fn();
      }
      nowMs = target;
    },
  };
}

test('ignores programmatic scroll guard and pauses on manual scroll until 5s inactivity', () => {
  const clock = makeFakeClock();
  const states = [];
  let resumeCount = 0;

  const ctrl = createAutoScrollController({
    resumeDelayMs: 5000,
    programmaticGuardMs: 600,
    now: clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
    onStateChange: (snap) => states.push(snap),
    onResume: () => { resumeCount += 1; },
  });

  assert.equal(ctrl.canAutoScroll(), true);

  // 프로그램 스크롤 보호 시간 내 scroll 이벤트는 수동 스크롤로 오인하지 않아야 함
  ctrl.markProgrammaticScroll();
  clock.advance(200);
  assert.equal(ctrl.handleScrollEvent(), false);
  assert.equal(ctrl.canAutoScroll(), true);

  // 사용자가 직접 스크롤하면 일시 수동 모드로 전환되고 5초 카운트다운 시작
  assert.equal(ctrl.notifyManualScroll(), true);
  assert.equal(ctrl.canAutoScroll(), false);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(ctrl.getSnapshot().remainingSec, 5);

  // 3초 뒤 다시 수동 스크롤하면 타이머가 5초로 재연장됨
  clock.advance(3000);
  assert.equal(ctrl.getSnapshot().remainingSec, 2);
  ctrl.notifyManualScroll();
  assert.equal(ctrl.getSnapshot().remainingSec, 5);

  // 4초 경과 시 아직 수동 모드, 5초 도달 시 자동 스크롤 복귀
  clock.advance(4000);
  assert.equal(ctrl.canAutoScroll(), false);
  clock.advance(1000);
  assert.equal(ctrl.canAutoScroll(), true);
  assert.equal(ctrl.getSnapshot().paused, false);
  assert.equal(ctrl.getSnapshot().resumeNoticeVisible, true);
  assert.equal(resumeCount, 1);

  // 1.4초 후 복귀 완료 배지 자동 숨김
  clock.advance(1500);
  assert.equal(ctrl.getSnapshot().resumeNoticeVisible, false);
  assert.ok(states.length >= 4);
});

test('disabling checkbox cancels pending auto-resume and immediate resume works', () => {
  const clock = makeFakeClock();
  let resumeCount = 0;

  const ctrl = createAutoScrollController({
    resumeDelayMs: 5000,
    now: clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
    onResume: () => { resumeCount += 1; },
  });

  ctrl.notifyManualScroll();
  assert.equal(ctrl.getSnapshot().paused, true);

  // 배지 클릭 등으로 즉시 복귀
  ctrl.resumeNow();
  assert.equal(ctrl.canAutoScroll(), true);
  assert.equal(resumeCount, 1);

  // 수동 스크롤 도중 사용자가 자동 스크롤 체크박스를 끄면 자동 복귀하지 않음
  ctrl.notifyManualScroll();
  ctrl.setEnabled(false);
  clock.advance(6000);
  assert.equal(ctrl.canAutoScroll(), false);
  assert.equal(ctrl.notifyManualScroll(), false);
  assert.equal(resumeCount, 1);
});

test('resumeNow protects long smooth-scroll tail frames and wheel cancels guard immediately', () => {
  const clock = makeFakeClock();
  const ctrl = createAutoScrollController({
    resumeDelayMs: 5000,
    programmaticGuardMs: 650,
    now: clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
  });

  ctrl.notifyManualScroll();
  assert.equal(ctrl.getSnapshot().paused, true);

  // resumeNow 직후 장거리 smooth scroll 중 900ms 시점까지 발생하는 scroll 이벤트는 수동 스크롤로 오인하지 않아야 함
  ctrl.resumeNow({ showNotice: true, triggerScroll: true });
  clock.advance(900);
  assert.equal(ctrl.handleScrollEvent(), false);
  assert.equal(ctrl.canAutoScroll(), true);

  // 반면 사용자가 직접 wheel 조작으로 notifyManualScroll을 호출하면 보호 중이라도 즉시 일시 수동 모드로 전환됨
  assert.equal(ctrl.notifyManualScroll(), true);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(ctrl.canAutoScroll(), false);

  // scrollend 후 짧은 tail 보호 동작 검증
  ctrl.resumeNow({ showNotice: true, triggerScroll: true });
  ctrl.clearProgrammaticScroll(120);
  clock.advance(80);
  assert.equal(ctrl.handleScrollEvent(), false);
  clock.advance(100);
  assert.equal(ctrl.handleScrollEvent(), true);
  assert.equal(ctrl.getSnapshot().paused, true);
});

test('requireManualIntent ignores layout/resize/tab-switch scroll events and only pauses on intentional user scroll', () => {
  const clock = makeFakeClock();
  const ctrl = createAutoScrollController({
    resumeDelayMs: 5000,
    programmaticGuardMs: 600,
    requireManualIntent: true,
    manualIntentHoldTimeoutMs: 1200,
    now: clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
  });

  // 1) 의도적 입력(휠/스크롤바/터치/키보드) 없이 발생한 scroll 이벤트(리사이즈·탭전환·스크롤 앵커링)는 무시됨
  assert.equal(ctrl.handleScrollEvent(), false);
  assert.equal(ctrl.canAutoScroll(), true);
  assert.equal(ctrl.getSnapshot().paused, false);

  // 2) 스크롤바 드래그 시작(hold: true) 후 scroll 발생 시 수동 스크롤 모드 진입
  assert.equal(ctrl.armManualIntent(800, { hold: true }), true);
  clock.advance(100);
  assert.equal(ctrl.handleScrollEvent(), true);
  assert.equal(ctrl.getSnapshot().paused, true);

  // 드래그를 놓은 뒤 tailMs(250ms)가 지나면 의도 상태가 자동 해제됨
  ctrl.releaseManualIntent(250);
  clock.advance(300);
  assert.equal(ctrl.isManualIntentActive(), false);

  // 5초 뒤 자동 복귀 후, 다시 의도 없는 scroll 이벤트가 와도 수동 알림이 뜨지 않음
  clock.advance(5000);
  assert.equal(ctrl.canAutoScroll(), true);
  assert.equal(ctrl.handleScrollEvent(), false);
  assert.equal(ctrl.getSnapshot().paused, false);

  // 3) 키보드/트랙 클릭 의도(450ms) 중 레이아웃 리사이즈 억제가 걸리면 일시 차단됨
  ctrl.armManualIntent(450);
  ctrl.suppressScrollDetection(650);
  assert.equal(ctrl.handleScrollEvent(), false);
  assert.equal(ctrl.getSnapshot().paused, false);

  // 반면 직접 휠/터치(notifyManualScroll)는 레이아웃 억제 중에도 즉시 수동 전환됨
  assert.equal(ctrl.notifyManualScroll(), true);
  assert.equal(ctrl.getSnapshot().paused, true);
});

test('overlay controller keeps tracking active segment for feed auto-scroll even when video subtitle overlay is unchecked', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const vm = require('node:vm');

  const appSrc = fs.readFileSync(path.join(__dirname, '..', 'ui', 'app.js'), 'utf8');
  const fnStart = appSrc.indexOf('function createOverlayController(cfg) {');
  const fnEnd = appSrc.indexOf('\n// ============================================================================\n// 파일 / 결과 로딩', fnStart);
  const altEnd = appSrc.indexOf('\nfunction scrollCardIntoView', fnStart);
  const sliceEnd = fnEnd > fnStart ? fnEnd : (altEnd > fnStart ? altEnd : appSrc.indexOf('\nfunction ', fnStart + 40));
  assert.ok(fnStart >= 0 && sliceEnd > fnStart, 'createOverlayController definition must be located');

  // 중괄호 균형으로 createOverlayController 함수 본문을 정확히 추출
  let depth = 0;
  let endIdx = -1;
  for (let i = appSrc.indexOf('{', fnStart); i < appSrc.length; i += 1) {
    const ch = appSrc[i];
    if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth === 0) {
        endIdx = i + 1;
        break;
      }
    }
  }
  assert.ok(endIdx > fnStart);
  const controllerSrc = appSrc.slice(fnStart, endIdx);

  function makeClassList(initial = []) {
    const set = new Set(initial);
    return {
      add: (...cls) => cls.forEach((c) => set.add(c)),
      remove: (...cls) => cls.forEach((c) => set.delete(c)),
      toggle: (c, force) => {
        if (force === undefined) {
          if (set.has(c)) set.delete(c);
          else set.add(c);
        } else if (force) set.add(c);
        else set.delete(c);
      },
      contains: (c) => set.has(c),
    };
  }

  function makeNode(initialClasses = []) {
    return {
      classList: makeClassList(initialClasses),
      className: '',
      dataset: {},
      style: { setProperty: () => {} },
      textContent: '',
      children: [],
      appendChild(child) {
        this.children.push(child);
        if (child && typeof child.textContent === 'string') {
          this.textContent += child.textContent;
        }
      },
      replaceChildren(...nodes) {
        this.children = [];
        this.textContent = '';
        for (const node of nodes) {
          this.appendChild(node);
        }
      },
    };
  }

  const sandbox = {
    OVERLAY_LAYOUT_STORAGE_KEY: 'k1',
    OVERLAY_FULLSCREEN_LAYOUT_STORAGE_KEY: 'k2',
    OVERLAY_DISPLAY_MODES: ['translated', 'source', 'both'],
    loadSavedOverlayLayout: () => ({ scale: 1, bottomPct: null }),
    saveOverlayLayout: () => {},
    loadSavedOverlayMode: () => 'translated',
    saveOverlayMode: () => {},
    findActiveSegmentInList: (list, t) =>
      list.find((s) => t >= s.start_sec && t <= s.end_sec) || null,
    normalizeComparableSubtitleText: (s) => String(s || '').trim().toLowerCase(),
    hasMultipleSpeakers: () => false,
    formatOverlaySpeakerPrefix: () => '',
    speakerColorClass: () => '',
    document: {
      fullscreenElement: null,
      pictureInPictureElement: null,
      createElement: () => makeNode(),
      createTextNode: (txt) => ({ textContent: String(txt) }),
    },
    window: {},
    performance: { now: () => 0 },
  };

  vm.runInNewContext(`${controllerSrc}; this.createOverlayController = createOverlayController;`, sandbox);

  const segments = [
    { index: 1, start_sec: 0.0, end_sec: 3.0, source_text: 'Hello', translated_text: '안녕' },
    { index: 2, start_sec: 3.5, end_sec: 6.5, source_text: 'World', translated_text: '세상' },
  ];
  const videoEl = { currentTime: 1.2, paused: false, ended: false, textTracks: [] };
  const overlayEl = makeNode(['hidden']);
  const speakerEl = makeNode(['hidden']);
  const koEl = makeNode();
  const srcEl = makeNode(['hidden']);
  const enabledEl = { checked: false }; // 영상 자막 언체크 상태
  const activeHistory = [];

  const ctrl = sandbox.createOverlayController({
    videoEl,
    overlayEl,
    speakerEl,
    koEl,
    srcEl,
    enabledEl,
    modeStorageKey: 'test.mode',
    getSegments: () => segments,
    isVisible: () => true,
    onActiveSegment: (idx) => activeHistory.push(idx),
  });

  // 1) 영상 자막이 꺼져 있어도 1번 세그먼트가 활성 추적되어야 하고, 오버레이는 숨김 유지
  ctrl.sync();
  assert.equal(activeHistory.at(-1), 1);
  assert.equal(overlayEl.classList.contains('hidden'), true);

  // 2) 다음 세그먼트로 재생 시간이 이동하면 영상 자막이 꺼져 있어도 2번 세그먼트로 활성 이동(자동 스크롤 트리거)
  videoEl.currentTime = 4.2;
  ctrl.sync();
  assert.equal(activeHistory.at(-1), 2);
  assert.equal(overlayEl.classList.contains('hidden'), true);

  // 3) 영상 자막을 다시 체크하면 오버레이가 즉시 표시됨
  enabledEl.checked = true;
  ctrl.sync();
  assert.equal(overlayEl.classList.contains('hidden'), false);
  assert.equal(koEl.textContent, '세상');

  // 4) 영상 자막을 다시 언체크해도 오버레이만 숨겨지고 활성 세그먼트가 null로 리셋되지 않음
  enabledEl.checked = false;
  ctrl.sync();
  assert.equal(overlayEl.classList.contains('hidden'), true);
  assert.equal(activeHistory.at(-1), 2);
});

test('does not auto-resume while media is paused, and automatically resumes when playback starts if enabled', () => {
  const clock = makeFakeClock();
  const states = [];
  let resumeCount = 0;

  const ctrl = createAutoScrollController({
    resumeDelayMs: 5000,
    initialEnabled: true,
    initialMediaPaused: true,
    now: clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
    onStateChange: (snap) => states.push(snap),
    onResume: () => { resumeCount += 1; },
  });

  // 1) 일시정지 상태에서 수동 스크롤해도 5초 후 자동 복귀하지 않고 수동 대기 유지
  assert.equal(ctrl.notifyManualScroll(), true);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(ctrl.getSnapshot().mediaPaused, true);
  assert.equal(ctrl.getSnapshot().remainingSec, 0);
  assert.equal(ctrl.canAutoScroll(), false);

  clock.advance(15000);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(ctrl.canAutoScroll(), false);
  assert.equal(resumeCount, 0);

  // 2) 영상 재생이 시작되면 자동 스크롤 체크가 켜져 있으므로 즉시 자동 복귀
  ctrl.setMediaPaused(false);
  assert.equal(ctrl.getSnapshot().mediaPaused, false);
  assert.equal(ctrl.getSnapshot().paused, false);
  assert.equal(ctrl.canAutoScroll(), true);
  assert.equal(ctrl.getSnapshot().resumeNoticeVisible, true);
  assert.equal(resumeCount, 1);

  // 3) 재생 중 수동 스크롤 카운트다운 도중 다시 일시정지하면 카운트다운이 중단되어 스크롤 방해 없음
  assert.equal(ctrl.notifyManualScroll(), true);
  assert.equal(ctrl.getSnapshot().remainingSec, 5);
  clock.advance(2000);
  assert.equal(ctrl.getSnapshot().remainingSec, 3);
  ctrl.setMediaPaused(true);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(ctrl.getSnapshot().mediaPaused, true);
  assert.equal(ctrl.getSnapshot().remainingSec, 0);

  clock.advance(10000);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(resumeCount, 1);

  // 4) 자동 스크롤 체크가 꺼져 있을 때 재생을 시작해도 자동으로 이동하지 않음
  ctrl.setEnabled(false);
  ctrl.setMediaPaused(false);
  assert.equal(ctrl.canAutoScroll(), false);
  assert.equal(resumeCount, 1);
});
})();

// ── 병합 섹션: test_tooltip_manager.cjs ──
(() => {
const { test } = require("node:test");
const assert = require("node:assert/strict");
const {
  isTooltipEligible,
  promoteElementTitle,
  computeTooltipPosition,
  createTooltipManager,
} = require("../ui/modules/tooltip-manager.js");

function makeNode(tagName = "BUTTON", attrs = {}) {
  const attrMap = new Map(Object.entries(attrs));
  const classes = new Set();
  const children = [];
  const styleProps = new Map();
  const node = {
    nodeType: 1,
    tagName,
    namespaceURI: "http://www.w3.org/1999/xhtml",
    parentNode: null,
    parentElement: null,
    children,
    textContent: "",
    id: attrs.id || "",
    dataset: {},
    style: {
      left: "",
      top: "",
      setProperty(k, v) { styleProps.set(k, v); },
      removeProperty(k) { styleProps.delete(k); },
      getPropertyValue(k) { return styleProps.get(k) || ""; },
    },
    classList: {
      add(...names) { names.forEach((n) => classes.add(n)); },
      remove(...names) { names.forEach((n) => classes.delete(n)); },
      contains(n) { return classes.has(n); },
    },
    getAttribute(k) { return attrMap.has(k) ? attrMap.get(k) : null; },
    setAttribute(k, v) { attrMap.set(k, String(v)); },
    removeAttribute(k) { attrMap.delete(k); },
    hasAttribute(k) { return attrMap.has(k); },
    appendChild(child) {
      child.parentNode = node;
      child.parentElement = node;
      children.push(child);
      return child;
    },
    remove() {
      if (node.parentNode) {
        const idx = node.parentNode.children.indexOf(node);
        if (idx >= 0) node.parentNode.children.splice(idx, 1);
      }
      node.parentNode = null;
      node.parentElement = null;
    },
    contains(other) {
      if (other === node) return true;
      return children.some((c) => c.contains?.(other));
    },
    querySelectorAll(sel) {
      if (sel !== "[title]") return [];
      const res = [];
      const walk = (cur) => {
        for (const c of cur.children) {
          if (c.hasAttribute?.("title")) res.push(c);
          walk(c);
        }
      };
      walk(node);
      return res;
    },
    getBoundingClientRect() {
      return node._rect || { left: 200, top: 200, width: 80, height: 28 };
    },
    offsetWidth: 120,
    offsetHeight: 32,
  };
  return node;
}

test("isTooltipEligible excludes non-UI/native tags and opt-out elements", () => {
  assert.equal(isTooltipEligible(makeNode("BUTTON")), true);
  assert.equal(isTooltipEligible(makeNode("SPAN")), true);
  assert.equal(isTooltipEligible(makeNode("TITLE")), false);
  assert.equal(isTooltipEligible(makeNode("OPTION")), false);
  assert.equal(isTooltipEligible(makeNode("IFRAME")), false);
  assert.equal(isTooltipEligible(makeNode("BUTTON", { "data-native-title": "true" })), false);
  assert.equal(isTooltipEligible(makeNode("BUTTON", { "data-tooltip-disabled": "true" })), false);
});

test("promoteElementTitle moves title attribute to data-tooltip and removes native title", () => {
  const btn = makeNode("BUTTON", { title: "더빙 준비 완료" });
  const promoted = promoteElementTitle(btn);
  assert.equal(promoted, "더빙 준비 완료");
  assert.equal(btn.getAttribute("data-tooltip"), "더빙 준비 완료");
  assert.equal(btn.hasAttribute("title"), false);

  btn.setAttribute("title", "");
  assert.equal(promoteElementTitle(btn), null);
  assert.equal(btn.hasAttribute("data-tooltip"), false);
});

test("computeTooltipPosition flips top->bottom near upper edge and clamps horizontally", () => {
  const topFlip = computeTooltipPosition({
    anchorRect: { left: 100, top: 10, width: 40, height: 24 },
    tooltipSize: { width: 120, height: 32 },
    viewport: { width: 800, height: 600 },
    placement: "top",
  });
  assert.equal(topFlip.placement, "bottom");
  assert.equal(topFlip.top, 10 + 24 + 9);

  const rightEdgeClamp = computeTooltipPosition({
    anchorRect: { left: 760, top: 200, width: 32, height: 24 },
    tooltipSize: { width: 160, height: 32 },
    viewport: { width: 800, height: 600 },
    placement: "top",
  });
  assert.equal(rightEdgeClamp.placement, "top");
  assert.equal(rightEdgeClamp.left, 800 - 160 - 8);
  assert.equal(rightEdgeClamp.arrowLeft, 760 + 16 - rightEdgeClamp.left);

  // When a native WebView2 overlay (blockedRect) sits below a top-bar button, avoid flipping downward into it
  const blockedTopKeep = computeTooltipPosition({
    anchorRect: { left: 260, top: 50, width: 35, height: 34 },
    tooltipSize: { width: 100, height: 28 },
    viewport: { width: 1000, height: 660 },
    placement: "top",
    blockedRect: { left: 24, top: 90, width: 952, height: 550 },
  });
  assert.equal(blockedTopKeep.placement, "top");
  assert.ok(blockedTopKeep.top + 28 <= 88);

  // Multi-line tall tooltip in top-bar falls back sideways (never downwards into blockedRect)
  const blockedSideFallback = computeTooltipPosition({
    anchorRect: { left: 890, top: 50, width: 32, height: 34 },
    tooltipSize: { width: 220, height: 48 },
    viewport: { width: 1000, height: 660 },
    placement: "top",
    blockedRect: { left: 24, top: 90, width: 952, height: 550 },
  });
  assert.equal(blockedSideFallback.placement, "left");
  assert.ok(blockedSideFallback.top + 48 <= 88);
});

test("createTooltipManager manages portal, tone, aria-describedby, fullscreen host, and setThemeTokens", () => {
  const docEl = makeNode("HTML");
  const body = makeNode("BODY");
  const stage = makeNode("DIV", { id: "stage" });
  const btn = makeNode("BUTTON", { title: "재생/일시정지", "data-tooltip-tone": "success" });
  btn._rect = { left: 300, top: 300, width: 40, height: 28 };
  stage.appendChild(btn);
  body.appendChild(stage);
  docEl.appendChild(body);

  const listeners = new Map();
  const fakeDoc = {
    documentElement: docEl,
    body,
    fullscreenElement: null,
    createElement: (tag) => makeNode(tag.toUpperCase()),
    contains: (node) => docEl.contains(node),
    addEventListener(type, fn) { listeners.set(type, fn); },
    removeEventListener(type) { listeners.delete(type); },
  };
  const fakeWin = {
    innerWidth: 1280,
    innerHeight: 720,
    setTimeout,
    clearTimeout,
    addEventListener() {},
    removeEventListener() {},
  };

  const mgr = createTooltipManager({ document: fakeDoc, window: fakeWin });
  mgr.init();

  assert.equal(btn.hasAttribute("title"), false);
  assert.equal(btn.getAttribute("data-tooltip"), "재생/일시정지");

  mgr.show(btn, { immediate: true });
  const portal = body.children.find((c) => c.id === "snapAppTooltip");
  assert.ok(portal, "tooltip portal must be mounted in body");
  assert.equal(portal.classList.contains("is-visible"), true);
  assert.equal(portal.dataset.tone, "success");
  assert.equal(portal.children[0].textContent, "재생/일시정지");
  assert.equal(btn.getAttribute("aria-describedby"), "snapAppTooltip");

  // 전체화면 진입 시 fullscreenElement 내부로 포털 이동
  fakeDoc.fullscreenElement = stage;
  listeners.get("fullscreenchange")?.();
  assert.equal(portal.parentNode, stage);

  // 중앙 테마 토큰 일괄 변경
  mgr.setThemeTokens({ bg: "#101828", radius: "10px" });
  assert.equal(docEl.style.getPropertyValue("--tooltip-bg"), "#101828");
  assert.equal(docEl.style.getPropertyValue("--tooltip-radius"), "10px");

  mgr.hide(true);
  assert.equal(portal.classList.contains("is-visible"), false);
  assert.equal(btn.getAttribute("aria-describedby"), null);

  mgr.destroy();
});
})();

// ── 병합 섹션: test_ui_store.cjs ──
(() => {
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { createStore } = require("../ui/modules/store.js");

test("createStore set/patch/subscribe dispatches only on real changes and supports unsubscribe", () => {
  const store = createStore({ mode: "player", wide: false, count: 0 });
  const events = [];
  const offWide = store.subscribe("wide", (ev) => events.push(["wide", ev.value, ev.prev]));
  const offAny = store.subscribe("*", (ev) => events.push(["*", ev.topic]));

  assert.equal(store.subscriberCount("wide"), 1);
  assert.equal(store.subscriberCount(), 2);

  // 동일 값 대입 시 중복 알림 금지
  store.set("wide", false);
  assert.deepEqual(events, []);

  store.set("wide", true);
  assert.deepEqual(events, [
    ["wide", true, false],
    ["*", "wide"],
  ]);

  store.patch({ wide: true, count: 3, mode: "batch" });
  assert.equal(store.get("count"), 3);
  assert.equal(store.get("mode"), "batch");

  offWide();
  offAny();
  assert.equal(store.subscriberCount(), 0);
  store.set("wide", false);
  assert.equal(events.length, 4);
});

test("createStore isolates subscriber exceptions so downstream listeners still execute", () => {
  const store = createStore({ liveSegments: [] });
  const seen = [];
  store.subscribe("segments", () => {
    throw new Error("broken subscriber");
  });
  store.subscribe("segments", (payload) => {
    seen.push(payload.count);
  });

  const origWarn = console.warn;
  console.warn = () => {};
  try {
    store.emit("segments", { count: 4 });
  } finally {
    console.warn = origWarn;
  }
  assert.deepEqual(seen, [4]);
});

test("store.js and core-state.js boot cleanly together in browser global scope", () => {
  const sandbox = {
    window: null,
    document: { getElementById: () => null },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  const ctx = vm.createContext(sandbox);
  for (const rel of ["ui/modules/store.js", "ui/modules/core-state.js"]) {
    const code = fs.readFileSync(path.join(__dirname, "..", rel), "utf8");
    vm.runInContext(code, ctx, { filename: rel });
  }
  const res = vm.runInContext(
    "(() => { let notified = false; appStore.subscribe('playerWideMode', () => { notified = true; }); appStore.set('playerWideMode', true); return JSON.stringify({ notified, wide: state.playerWideMode }); })()",
    ctx
  );
  assert.deepEqual(JSON.parse(res), { notified: true, wide: true });
});
})();

// ── 병합 섹션: test_dev_reload_ui.cjs ──
(() => {
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function extractFunctionSource(code, name) {
  const re = new RegExp(`(?:function ${name}|window\\.${name}\\s*=)\\s*`);
  const m = re.exec(code);
  assert.ok(m, `${name} not found in ui/app.js`);
  const start = m.index;
  const braceStart = code.indexOf("{", start);
  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let escaped = false;
  for (let i = braceStart; i < code.length; i += 1) {
    const ch = code[i];
    if (escaped) { escaped = false; continue; }
    if (ch === "\\") { escaped = true; continue; }
    if (!inDouble && !inTemplate && ch === "'") inSingle = !inSingle;
    else if (!inSingle && !inTemplate && ch === '"') inDouble = !inDouble;
    else if (!inSingle && !inDouble && ch === "`") inTemplate = !inTemplate;
    else if (!inSingle && !inDouble && !inTemplate) {
      if (ch === "{") depth += 1;
      else if (ch === "}") {
        depth -= 1;
        if (depth === 0) {
          let end = i + 1;
          if (code[end] === ";") end += 1;
          return code.slice(start, end);
        }
      }
    }
  }
  throw new Error(`Unbalanced braces for ${name}`);
}

test("dev-reload verification distinguishes confirmed updates, server mismatches, launcher restarts, and runtime badges", () => {
  const appJs = fs.readFileSync(path.join(__dirname, "..", "ui", "app.js"), "utf8");
  const snippets = [
    extractFunctionSource(appJs, "formatRuntimeCodeRevisionText"),
    extractFunctionSource(appJs, "__snapVerifyDevReloadPayload"),
  ].join("\n;\n");
  const sandbox = { window: {} };
  vm.runInNewContext(snippets, sandbox);

  const okVerdict = sandbox.window.__snapVerifyDevReloadPayload(
    {
      message: "서버 재시작과 화면 새로고침으로 최신 코드를 적용했습니다.",
      serverChanged: true,
      launcherChanged: false,
      prevPid: 1111,
      nextUiRev: "a1b2c3d4",
      nextServerRev: "e5f6a7b8",
    },
    { pid: 2222, ui_rev: "a1b2c3d4", server_rev: "e5f6a7b8", server_restart_needed: false },
  );
  assert.equal(okVerdict.title, "코드 갱신 확인됨");
  assert.equal(okVerdict.isError, false);
  assert.match(okVerdict.body, /UI a1b2c3 · Server e5f6a7 · PID 1111→2222/);

  const mismatchVerdict = sandbox.window.__snapVerifyDevReloadPayload(
    { message: "새로고침", serverChanged: true, nextServerRev: "newrev12" },
    { pid: 1111, ui_rev: "a1b2c3d4", server_rev: "oldrev99", server_restart_needed: true },
  );
  assert.equal(mismatchVerdict.title, "서버 코드 불일치 감지");
  assert.equal(mismatchVerdict.isError, true);

  const launcherVerdict = sandbox.window.__snapVerifyDevReloadPayload(
    { message: "화면을 초기화했습니다.", launcherChanged: true, nextUiRev: "a1b2c3d4" },
    { pid: 1111, ui_rev: "a1b2c3d4", server_rev: "e5f6a7b8", server_restart_needed: false },
  );
  assert.equal(launcherVerdict.title, "화면 갱신 · 런처 재시작 필요");
  assert.equal(launcherVerdict.isError, true);

  const revClean = sandbox.formatRuntimeCodeRevisionText({
    ui_rev: "a1b2c3d4",
    server_rev: "e5f6a7b8",
    ui_reload_needed: false,
    server_restart_needed: false,
    launcher_restart_needed: false,
  });
  assert.equal(revClean, "UI a1b2c3 · Server e5f6a7 (최신 일치)");

  const revStale = sandbox.formatRuntimeCodeRevisionText({
    ui_rev: "a1b2c3d4",
    server_rev: "e5f6a7b8",
    ui_reload_needed: true,
    server_restart_needed: true,
    launcher_restart_needed: false,
  });
  assert.equal(revStale, "UI a1b2c3 · Server e5f6a7 (서버 재시작 필요 · 화면 새로고침 필요)");
});
})();
