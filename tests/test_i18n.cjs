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
  for (const rel of ["ui/locales/ko.js", "ui/locales/en.js", "ui/modules/i18n.js"]) {
    const code = fs.readFileSync(path.join(__dirname, "..", rel), "utf8");
    vm.runInNewContext(code, sandbox, { filename: path.basename(rel) });
  }
  return { i18n: window.SnapI18n, docEl, sampleNode, localeSelectNode, localeSelectOptions, events };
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

test("SnapI18n registry supports adding new locale packs dynamically with en-first fallback and select population", () => {
  const koPack = require("../ui/locales/ko.js");
  const enPack = require("../ui/locales/en.js");
  const koKeys = Object.keys(koPack.messages).sort();
  const enKeys = Object.keys(enPack.messages).sort();
  assert.deepEqual(enKeys, koKeys, "ko and en locale dictionaries must have identical key sets");

  const h = loadI18nHarness("ja-JP", { includeSelect: true });
  assert.equal(h.i18n.registerLocale("ja", {
    nativeName: "日本語 (Japanese)",
    shortName: "日本語",
    outputDefault: "ja",
    messages: {
      "settings.title": "環境設定",
    },
  }), true);
  assert.equal(h.i18n.getUiLang(), "ja");
  assert.equal(h.i18n.t("settings.title"), "環境設定");
  // 미번역 키는 한국어가 아닌 영어(en)로 우선 폴백되어야 함
  assert.equal(h.i18n.t("menu.more.label"), "More");

  h.i18n.apply();
  assert.deepEqual(
    h.localeSelectOptions.map((o) => o.value),
    ["auto", "ko", "en", "ja"]
  );
  assert.equal(h.localeSelectOptions[3].textContent, "日本語 (Japanese)");
});
