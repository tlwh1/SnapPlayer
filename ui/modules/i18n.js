(() => {
  /**
   * SnapPlayer 중앙 언어·로케일 관리 엔진 (Data-Driven Registry).
   * - 로케일 팩은 `ui/locales/{lang}.js`에서 `window.__SNAP_LOCALES__[code]`로 등록됩니다.
   * - 새로운 UI 언어를 추가할 때는 `ui/locales/{lang}.js` 1개만 추가하고 로드하면
   *   설정 드롭다운(`<select data-i18n-locale-select>`)과 언어 감지·폴백이 자동 확장됩니다.
   */
  const UI_LANG_KEY = "snapplayer.uiLang";
  const YOUTUBE_TITLE_MODE_KEY = "snapplayer.youtubeTitleMode";
  const SUPPORTED_TITLE_MODES = new Set(["localized", "original"]);

  function getRegistry() {
    const g = typeof window !== "undefined" ? window : globalThis;
    if (!g.__SNAP_LOCALES__ || typeof g.__SNAP_LOCALES__ !== "object") {
      g.__SNAP_LOCALES__ = {};
    }
    return g.__SNAP_LOCALES__;
  }

  function registerLocale(code, def) {
    const norm = String(code || "").trim().toLowerCase();
    if (!norm || !def || typeof def !== "object") return false;
    const reg = getRegistry();
    reg[norm] = {
      code: norm,
      nativeName: String(def.nativeName || norm),
      shortName: String(def.shortName || def.nativeName || norm),
      outputDefault: String(def.outputDefault || norm),
      dateLocale: String(def.dateLocale || (norm === "ko" ? "ko-KR" : norm === "ja" ? "ja-JP" : norm === "en" ? "en-US" : norm)),
      messages: def.messages && typeof def.messages === "object" ? def.messages : {},
    };
    return true;
  }

  function getSupportedLocales() {
    const reg = getRegistry();
    const list = Object.values(reg)
      .filter((entry) => entry && entry.code)
      .map((entry) => ({
        code: entry.code,
        nativeName: entry.nativeName || entry.code,
        shortName: entry.shortName || entry.nativeName || entry.code,
        outputDefault: entry.outputDefault || entry.code,
      }));
    if (!list.length) {
      return [
        { code: "ko", nativeName: "한국어 (Korean)", shortName: "한국어", outputDefault: "ko" },
        { code: "en", nativeName: "English", shortName: "English", outputDefault: "en" },
      ];
    }
    return list;
  }

  function isSupportedUiLangPref(code) {
    const c = String(code || "").trim().toLowerCase();
    if (c === "auto") return true;
    const reg = getRegistry();
    return Boolean(reg[c]) || c === "ko" || c === "en";
  }

  function readStorage(key, fallback) {
    try {
      return window.localStorage?.getItem(key) || fallback;
    } catch {
      return fallback;
    }
  }

  function writeStorage(key, value) {
    try {
      window.localStorage?.setItem(key, String(value));
    } catch {
      // 스토리지 비활성 환경 무시
    }
  }

  function resolveSystemLang() {
    const candidates = Array.isArray(navigator?.languages) && navigator.languages.length
      ? navigator.languages
      : [navigator?.language || "en"];
    const reg = getRegistry();
    for (const raw of candidates) {
      const code = String(raw || "").trim().toLowerCase().replace("_", "-").split("-")[0];
      if (reg[code]) return code;
    }
    const primary = String(candidates[0] || "en").trim().toLowerCase();
    return primary.startsWith("ko") ? "ko" : "en";
  }

  function resolveSystemOutputLang() {
    const candidates = Array.isArray(navigator?.languages) && navigator.languages.length
      ? navigator.languages
      : [navigator?.language || "en"];
    for (const raw of candidates) {
      const code = String(raw || "").trim().toLowerCase().replace("_", "-").split("-")[0];
      if (code === "ko" || code === "ja" || code === "zh" || code === "en") {
        return code;
      }
    }
    return "en";
  }

  function getUiLangPreference() {
    const raw = String(readStorage(UI_LANG_KEY, "auto")).trim().toLowerCase();
    return isSupportedUiLangPref(raw) ? raw : "auto";
  }

  function getUiLang() {
    const pref = getUiLangPreference();
    return pref === "auto" ? resolveSystemLang() : pref;
  }

  function getDefaultOutputLang() {
    const pref = getUiLangPreference();
    if (pref === "auto") return resolveSystemOutputLang();
    const pack = getRegistry()[pref];
    return pack?.outputDefault || pref;
  }

  function getDateLocale() {
    const lang = getUiLang();
    const pack = getRegistry()[lang];
    return pack?.dateLocale || (lang === "ko" ? "ko-KR" : lang === "ja" ? "ja-JP" : "en-US");
  }

  function getYoutubeTitleMode() {
    const raw = String(readStorage(YOUTUBE_TITLE_MODE_KEY, "localized")).trim().toLowerCase();
    return SUPPORTED_TITLE_MODES.has(raw) ? raw : "localized";
  }

  function getPreferredYoutubeTitleLang() {
    return getYoutubeTitleMode() === "original" ? "" : getUiLang();
  }

  function t(key, vars = null) {
    const lang = getUiLang();
    const reg = getRegistry();
    // 한국어 이외 언어에서 누락된 키가 있으면 영어(en)를 1차 폴백으로 사용해 한국어 혼입 방지
    const fallbackEn = lang !== "ko" ? reg.en?.messages?.[key] : undefined;
    let text = reg[lang]?.messages?.[key] ?? fallbackEn ?? reg.ko?.messages?.[key] ?? key;
    if (vars && typeof vars === "object") {
      for (const [k, v] of Object.entries(vars)) {
        text = text.replaceAll(`{${k}}`, String(v ?? ""));
      }
    }
    return text;
  }

  function tr(key, koFallback = "", vars = null) {
    const out = t(key, vars);
    if (out && out !== key) return out;
    let text = String(koFallback || key);
    if (vars && typeof vars === "object") {
      for (const [k, v] of Object.entries(vars)) {
        text = text.replaceAll(`{${k}}`, String(v ?? ""));
      }
    }
    return text;
  }

  function populateLocaleSelect(selectNode) {
    if (!selectNode || typeof document?.createElement !== "function") return;
    const pref = getUiLangPreference();
    const locales = getSupportedLocales();
    const existingOpts = typeof selectNode.querySelectorAll === "function"
      ? Array.from(selectNode.querySelectorAll("option"))
      : [];
    const expectedValues = ["auto", ...locales.map((l) => l.code)];
    const needsRebuild =
      existingOpts.length !== expectedValues.length ||
      existingOpts.some((opt, idx) => opt.value !== expectedValues[idx]);

    if (needsRebuild) {
      if (typeof selectNode.replaceChildren === "function") {
        const nextOpts = [];
        const autoOpt = document.createElement("option");
        autoOpt.value = "auto";
        autoOpt.dataset.i18n = "settings.lang.uiAuto";
        autoOpt.textContent = t("settings.lang.uiAuto");
        nextOpts.push(autoOpt);
        for (const loc of locales) {
          const opt = document.createElement("option");
          opt.value = loc.code;
          opt.textContent = loc.nativeName;
          nextOpts.push(opt);
        }
        selectNode.replaceChildren(...nextOpts);
      }
    } else if (existingOpts[0]) {
      existingOpts[0].textContent = t("settings.lang.uiAuto");
    }
    selectNode.value = expectedValues.includes(pref) ? pref : "auto";
  }

  function localizeModel(model) {
    if (!model || typeof model !== "object") return model;
    const id = String(model.model_id || "").trim();
    if (!id) return model;
    const trField = (suffix, fallback) => {
      const k = `modelCat.${id}.${suffix}`;
      const v = t(k);
      return v !== k ? v : fallback;
    };
    return {
      ...model,
      title: trField("title", model.title || id),
      languages: trField("lang", model.languages || ""),
      description: trField("desc", model.description || ""),
    };
  }

  function localizeAsrPreset(key, info) {
    if (!key) return info;
    const src = info && typeof info === "object" ? info : {};
    const trField = (suffix, fallback) => {
      const k = `preset.asr.${key}.${suffix}`;
      const v = t(k);
      return v !== k ? v : fallback;
    };
    return {
      ...src,
      label: trField("label", src.label || key),
      short_label: trField("short", src.short_label || ""),
      description: trField("desc", src.description || ""),
    };
  }

  function apply(root = document) {
    if (!root || typeof root.querySelectorAll !== "function") return;
    if (document?.documentElement) {
      document.documentElement.lang = getUiLang();
    }
    for (const selNode of root.querySelectorAll("[data-i18n-locale-select]")) {
      populateLocaleSelect(selNode);
    }
    for (const node of root.querySelectorAll("[data-i18n]")) {
      const key = node.dataset?.i18n;
      if (key) node.textContent = t(key);
    }
    for (const node of root.querySelectorAll("[data-i18n-placeholder]")) {
      const key = node.dataset?.i18nPlaceholder;
      if (key) node.placeholder = t(key);
    }
    for (const node of root.querySelectorAll("[data-i18n-title]")) {
      const key = node.dataset?.i18nTitle;
      if (key) node.title = t(key);
    }
    for (const node of root.querySelectorAll("[data-i18n-aria-label]")) {
      const key = node.dataset?.i18nAriaLabel;
      if (key) node.setAttribute("aria-label", t(key));
    }
  }

  function emitChange() {
    if (typeof window?.dispatchEvent !== "function" || typeof CustomEvent !== "function") return;
    window.dispatchEvent(new CustomEvent("snapplayer:langchange", {
      detail: {
        preference: getUiLangPreference(),
        uiLang: getUiLang(),
        titleMode: getYoutubeTitleMode(),
      },
    }));
  }

  function onChange(listener) {
    if (typeof listener !== "function" || typeof window?.addEventListener !== "function") {
      return () => {};
    }
    const wrapped = (evt) => listener(evt?.detail || {
      preference: getUiLangPreference(),
      uiLang: getUiLang(),
      titleMode: getYoutubeTitleMode(),
    });
    window.addEventListener("snapplayer:langchange", wrapped);
    return () => {
      try { window.removeEventListener("snapplayer:langchange", wrapped); } catch {}
    };
  }

  function setUiLang(pref) {
    const next = String(pref || "auto").trim().toLowerCase();
    const normalized = isSupportedUiLangPref(next) ? next : "auto";
    writeStorage(UI_LANG_KEY, normalized);
    apply(document);
    emitChange();
    return getUiLang();
  }

  function setYoutubeTitleMode(mode) {
    const next = String(mode || "localized").trim().toLowerCase();
    const normalized = SUPPORTED_TITLE_MODES.has(next) ? next : "localized";
    writeStorage(YOUTUBE_TITLE_MODE_KEY, normalized);
    emitChange();
    return normalized;
  }

  window.SnapI18n = {
    UI_LANG_KEY,
    YOUTUBE_TITLE_MODE_KEY,
    registerLocale,
    getSupportedLocales,
    resolveSystemLang,
    resolveSystemOutputLang,
    getUiLangPreference,
    getUiLang,
    setUiLang,
    getDefaultOutputLang,
    getDateLocale,
    getYoutubeTitleMode,
    setYoutubeTitleMode,
    getPreferredYoutubeTitleLang,
    onChange,
    t,
    tr,
    localizeModel,
    localizeAsrPreset,
    apply,
  };
})();
