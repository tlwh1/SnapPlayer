(() => {
  /**
   * SnapPlayer 중앙 언어·로케일 관리 모듈 (Single Source of Truth).
   * - UI 언어(`auto` | `ko` | `en`): 기본값 `auto`로 OS/브라우저 로케일(한국어->ko, 그 외->en)을 따릅니다.
   * - 기본 출력 언어: UI 언어를 따라가되 사용자가 출력 언어를 명시적으로 선택하면 해당 설정을 우선합니다.
   * - YouTube 제목 표시 모드(`localized` | `original`): 공식 다국어 제목 우선 여부를 제어합니다.
   */
  const UI_LANG_KEY = "snapplayer.uiLang";
  const YOUTUBE_TITLE_MODE_KEY = "snapplayer.youtubeTitleMode";
  const SUPPORTED_UI_LANGS = new Set(["auto", "ko", "en"]);
  const SUPPORTED_TITLE_MODES = new Set(["localized", "original"]);

  const MESSAGES = {
    ko: {
      "settings.title": "환경 설정",
      "settings.reset": "플레이어 설정 초기화",
      "settings.close": "✕ 닫기",
      "settings.closePlain": "닫기",
      "settings.autoSaveNote": "모든 변경 사항은 즉시 자동 저장됩니다.",
      "settings.tab.general": "일반",
      "settings.tab.subtitles": "자막·번역",
      "settings.tab.appearance": "자막 모양",
      "settings.tab.dubbing": "AI 더빙",
      "settings.tab.advanced": "모델·저장 공간",
      "settings.tab.shortcuts": "단축키",
      "settings.tab.about": "프로그램 정보",
      "settings.lang.section": "언어 및 지역",
      "settings.lang.uiLabel": "앱 UI 언어",
      "settings.lang.uiDesc": "시스템 자동 선택 시 한국어 환경에서는 한국어, 해외 환경에서는 영어로 자동 표시됩니다.",
      "settings.lang.uiAuto": "시스템 언어 자동 (한국어 / English)",
      "settings.lang.uiKo": "한국어 (Korean)",
      "settings.lang.uiEn": "English",
      "settings.lang.ytTitleLabel": "YouTube 탐색 제목 표시",
      "settings.lang.ytTitleDesc": "크리에이터가 다국어 제목을 등록한 영상은 현재 앱 언어로 우선 표시합니다.",
      "settings.lang.ytTitleLocalized": "공식 다국어 제목 우선 (권장)",
      "settings.lang.ytTitleOriginal": "채널 원어 제목 유지",
      "settings.general.ytDetect": "YouTube 링크 감지",
      "settings.general.ytAccount": "YouTube 계정",
      "settings.general.ytAccountManage": "계정 연결 관리",
      "settings.subtitles.sourceLang": "영상 원본 언어",
      "settings.subtitles.targetLang": "번역 출력 언어",
      "yt.explore.title": "YouTube 탐색",
      "yt.explore.searchPlaceholder": "영상 검색",
      "yt.explore.searchBtn": "검색",
      "yt.explore.tab.favorites": "즐겨찾기",
      "yt.explore.tab.subscriptions": "내 구독",
      "yt.explore.tab.recent": "최근 재생",
      "yt.explore.tab.search": "검색 결과",
      "yt.explore.filter.all": "전체",
      "yt.explore.filter.videos": "영상",
      "yt.explore.filter.shorts": "쇼츠",
      "yt.explore.sort.newest": "최신순",
      "yt.explore.sort.oldest": "오래된순",
      "yt.explore.refresh": "수동 조회",
      "yt.explore.subAll": "구독 모아보기",
      "yt.explore.subAllCount": "구독 모아보기 · 전체 {count}개 채널",
      "yt.explore.subTopCount": "구독 모아보기 · 처음 {count}개 채널",
      "yt.explore.favAll": "모든 즐겨찾기 채널",
      "yt.explore.subLoading": "구독 채널 {count}개 한 번에 조회 중…",
      "yt.explore.subRefreshed": "구독 영상 목록을 갱신했습니다.",
      "yt.explore.subPartialFail": "일부 구독 채널({count}개)을 가져오지 못했습니다. 수동 조회로 다시 시도할 수 있습니다.",
      "yt.explore.subFailed": "구독 영상 목록을 가져오지 못했습니다. 수동 조회로 다시 시도할 수 있습니다.",
      "yt.explore.subExpired": "YouTube 연결 권한이 만료되었습니다. 다시 연결해 주세요.",
      "yt.explore.cooldown": "최근 조회한 목록입니다. 1분 간격으로 다시 조회할 수 있어요.",
    },
    en: {
      "settings.title": "Preferences",
      "settings.reset": "Reset Player Settings",
      "settings.close": "✕ Close",
      "settings.closePlain": "Close",
      "settings.autoSaveNote": "All changes are saved automatically.",
      "settings.tab.general": "General",
      "settings.tab.subtitles": "Subtitles & Translation",
      "settings.tab.appearance": "Subtitle Style",
      "settings.tab.dubbing": "AI Dubbing",
      "settings.tab.advanced": "Models & Storage",
      "settings.tab.shortcuts": "Shortcuts",
      "settings.tab.about": "About",
      "settings.lang.section": "Language & Region",
      "settings.lang.uiLabel": "App UI Language",
      "settings.lang.uiDesc": "Auto uses Korean on Korean systems and English on other regions.",
      "settings.lang.uiAuto": "System Auto (한국어 / English)",
      "settings.lang.uiKo": "한국어 (Korean)",
      "settings.lang.uiEn": "English",
      "settings.lang.ytTitleLabel": "YouTube Explorer Titles",
      "settings.lang.ytTitleDesc": "Prefer official creator-localized titles matching your app language when available.",
      "settings.lang.ytTitleLocalized": "Prefer Official Localized Titles (Recommended)",
      "settings.lang.ytTitleOriginal": "Keep Original Channel Titles",
      "settings.general.ytDetect": "YouTube Link Detection",
      "settings.general.ytAccount": "YouTube Account",
      "settings.general.ytAccountManage": "Manage Account Connection",
      "settings.subtitles.sourceLang": "Source Video Language",
      "settings.subtitles.targetLang": "Translation Output Language",
      "yt.explore.title": "YouTube Explorer",
      "yt.explore.searchPlaceholder": "Search videos",
      "yt.explore.searchBtn": "Search",
      "yt.explore.tab.favorites": "Favorites",
      "yt.explore.tab.subscriptions": "Subscriptions",
      "yt.explore.tab.recent": "Recent",
      "yt.explore.tab.search": "Search Results",
      "yt.explore.filter.all": "All",
      "yt.explore.filter.videos": "Videos",
      "yt.explore.filter.shorts": "Shorts",
      "yt.explore.sort.newest": "Newest",
      "yt.explore.sort.oldest": "Oldest",
      "yt.explore.refresh": "Refresh",
      "yt.explore.subAll": "Subscriptions Feed",
      "yt.explore.subAllCount": "Subscriptions · All {count} channels",
      "yt.explore.subTopCount": "Subscriptions · First {count} channels",
      "yt.explore.favAll": "All Favorite Channels",
      "yt.explore.subLoading": "Loading {count} subscribed channels in one batch…",
      "yt.explore.subRefreshed": "Updated subscription feed.",
      "yt.explore.subPartialFail": "Could not load {count} subscribed channel(s). Try Refresh.",
      "yt.explore.subFailed": "Failed to load subscription feed. Try Refresh.",
      "yt.explore.subExpired": "YouTube authorization expired. Please reconnect.",
      "yt.explore.cooldown": "Recently updated. You can refresh again every 1 minute.",
    },
  };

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
    const primary = String(candidates[0] || "en").trim().toLowerCase();
    return primary.startsWith("ko") ? "ko" : "en";
  }

  function getUiLangPreference() {
    const raw = String(readStorage(UI_LANG_KEY, "auto")).trim().toLowerCase();
    return SUPPORTED_UI_LANGS.has(raw) ? raw : "auto";
  }

  function getUiLang() {
    const pref = getUiLangPreference();
    return pref === "auto" ? resolveSystemLang() : pref;
  }

  function getDefaultOutputLang() {
    return getUiLang();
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
    let text = MESSAGES[lang]?.[key] ?? MESSAGES.ko[key] ?? key;
    if (vars && typeof vars === "object") {
      for (const [k, v] of Object.entries(vars)) {
        text = text.replaceAll(`{${k}}`, String(v ?? ""));
      }
    }
    return text;
  }

  function apply(root = document) {
    if (!root || typeof root.querySelectorAll !== "function") return;
    if (document?.documentElement) {
      document.documentElement.lang = getUiLang();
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

  function setUiLang(pref) {
    const next = String(pref || "auto").trim().toLowerCase();
    const normalized = SUPPORTED_UI_LANGS.has(next) ? next : "auto";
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
    resolveSystemLang,
    getUiLangPreference,
    getUiLang,
    setUiLang,
    getDefaultOutputLang,
    getYoutubeTitleMode,
    setYoutubeTitleMode,
    getPreferredYoutubeTitleLang,
    t,
    apply,
  };
})();
