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
