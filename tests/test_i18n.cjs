const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function loadI18nHarness(navLang = "ko-KR") {
  const storage = new Map();
  const events = [];
  const sampleNode = {
    dataset: { i18n: "settings.tab.general" },
    textContent: "일반",
  };
  const docEl = { lang: "ko" };
  const window = {
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    dispatchEvent: (evt) => events.push(evt),
  };
  const document = {
    documentElement: docEl,
    querySelectorAll: (sel) => (sel === "[data-i18n]" ? [sampleNode] : []),
  };
  const sandbox = {
    window,
    document,
    navigator: { language: navLang, languages: [navLang] },
    CustomEvent: function CustomEvent(type, init) {
      return { type, detail: init?.detail };
    },
  };
  const code = fs.readFileSync(path.join(__dirname, "..", "ui", "modules", "i18n.js"), "utf8");
  vm.runInNewContext(code, sandbox, { filename: "i18n.js" });
  return { i18n: window.SnapI18n, docEl, sampleNode, events };
}

test("SnapI18n resolves system auto language to ko on Korean locale and en on global locales", () => {
  const ko = loadI18nHarness("ko-KR");
  assert.equal(ko.i18n.getUiLangPreference(), "auto");
  assert.equal(ko.i18n.getUiLang(), "ko");
  assert.equal(ko.i18n.getDefaultOutputLang(), "ko");
  assert.equal(ko.i18n.getPreferredYoutubeTitleLang(), "ko");

  const en = loadI18nHarness("en-US");
  assert.equal(en.i18n.getUiLang(), "en");
  assert.equal(en.i18n.getDefaultOutputLang(), "en");
  assert.equal(en.i18n.getPreferredYoutubeTitleLang(), "en");

  const fr = loadI18nHarness("fr-FR");
  assert.equal(fr.i18n.getUiLang(), "en");
  assert.equal(fr.i18n.getDefaultOutputLang(), "en");

  const ja = loadI18nHarness("ja-JP");
  assert.equal(ja.i18n.getUiLang(), "en");
  assert.equal(ja.i18n.resolveSystemOutputLang(), "ja");
  assert.equal(ja.i18n.getDefaultOutputLang(), "ja");

  const zh = loadI18nHarness("zh-TW");
  assert.equal(zh.i18n.resolveSystemOutputLang(), "zh");
  assert.equal(zh.i18n.getDefaultOutputLang(), "zh");
  assert.equal(ko.i18n.t("lang.systemAuto"), "시스템 언어 (자동)");
  assert.equal(ja.i18n.t("lang.systemAuto"), "System Language (Auto)");
});

test("SnapI18n switches UI language, applies DOM translations, and toggles YouTube title mode", () => {
  const h = loadI18nHarness("ko-KR");
  h.i18n.setUiLang("en");
  assert.equal(h.docEl.lang, "en");
  assert.equal(h.sampleNode.textContent, "General");
  assert.equal(h.i18n.t("yt.explore.subAllCount", { count: 39 }), "Subscriptions · All 39 channels");
  assert.equal(h.events.length, 1);
  assert.equal(h.events[0].detail.uiLang, "en");

  h.i18n.setYoutubeTitleMode("original");
  assert.equal(h.i18n.getPreferredYoutubeTitleLang(), "");
  h.i18n.setYoutubeTitleMode("localized");
  assert.equal(h.i18n.getPreferredYoutubeTitleLang(), "en");
  assert.equal(h.i18n.t("about.missionTitle"), "What SnapPlayer Aims For");
  assert.equal(h.i18n.t("about.rev.latest"), "Up to date");
});
