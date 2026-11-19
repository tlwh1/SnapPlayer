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
