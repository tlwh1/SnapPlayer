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
      "settings.general.ytClipLocal": "로컬 클립보드 YouTube 링크 감지",
      "settings.general.ytClipLocalSub": "복사한 텍스트에서 YouTube 링크 형식만 로컬로 감지해 열기 배너를 표시합니다.",
      "settings.general.ytClipRemote": "감지 시 원격 메타데이터·재생 미리 준비",
      "settings.general.ytClipRemoteSub": "허용 시 복사한 링크의 제목·썸네일·재생 경로를 미리 YouTube에 조회합니다. 끄면 '영상 열기'를 누를 때만 요청합니다.",
      "settings.general.ytClipDesktop": "Windows 우하단 링크 알림",
      "settings.general.ytClipDesktopSub": "알림을 꺼도 앱에서 감지한 링크를 열 수 있습니다.",
      "settings.general.ytAccount": "YouTube 계정",
      "settings.general.ytAccountManage": "계정 연결 관리",
      "settings.subtitles.sourceLang": "영상 원본 언어",
      "settings.subtitles.targetLang": "번역 출력 언어",
      "settings.subtitles.supportScope": "지원 범위 · 입력: 한·영·일·중(정식), 스페인어·프랑스어(실험) · 출력: 한·영·일·중",
      "player.quick.sourceLang": "입력 언어",
      "player.quick.targetLang": "출력 언어",
      "player.empty.aria": "영상이 선택되지 않았습니다. 클릭하여 최근 재생 목록 열기",
      "player.empty.title": "재생할 영상을 열어보세요",
      "player.empty.desc": "파일을 끌어다 놓거나 유튜브 링크를 붙여넣으면 실시간 AI 자막이 바로 생성됩니다.",
      "player.empty.openFile": "파일 열기",
      "player.empty.pasteLink": "링크 붙여넣기",
      "player.empty.hint": "빈 화면을 클릭하면 최근 본 영상 목록이 열립니다 · 단축키 Ctrl+V",
      "lang.autoRec": "자동 감지 (추천)",
      "lang.autoShort": "자동 감지",
      "lang.mixed": "다국어 혼용",
      "lang.systemAuto": "시스템 언어 (자동)",
      "lang.ko": "한국어",
      "lang.en": "영어",
      "lang.ja": "일본어",
      "lang.zh": "중국어",
      "lang.es": "스페인어",
      "lang.fr": "프랑스어",
      "about.tagline": "로컬 영상과 YouTube를 AI 자막·더빙으로 즐기는 Windows 플레이어",
      "about.version": "버전",
      "about.pid": "서버 PID",
      "about.started": "서버 기동",
      "about.revision": "코드 리비전",
      "about.author": "만든이",
      "about.since": "개발 시작",
      "about.sinceDate": "2026년 11월",
      "about.missionTitle": "SnapPlayer가 지향하는 것",
      "about.missionBody": "보고 싶은 영상을 언어 장벽 없이 즐길 수 있도록 만듭니다. 가능한 처리는 내 PC에서 수행하고, 원문의 뜻과 말투를 자연스러운 출력 언어로 옮깁니다. 자막과 더빙은 영상 타이밍에 맞추고, 궁금한 표현은 사전에서 찾아 단어장에 모아 다시 볼 수 있게 합니다.",
      "about.guideTitle": "사용 안내",
      "about.guide1": "열기 · 붙여넣기에서 로컬 영상을 선택하거나 YouTube 링크를 붙여넣습니다.",
      "about.guide2": "자막 피드에서 원하는 대사를 찾아 그 시점으로 이동할 수 있습니다.",
      "about.guide3": "설정의 일반 · 자막·번역에서 언어를 조절하고, AI 더빙에서 음성을 켤 수 있습니다.",
      "about.reportIssue": "문제 신고",
      "about.privacy": "개인정보처리방침",
      "about.rev.latest": "최신 일치",
      "about.rev.launcher": "런처 --restart 필요",
      "about.rev.server": "서버 재시작 필요",
      "about.rev.ui": "화면 새로고침 필요",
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
      "hud.tts.dialogLabel": "플레이어 AI 더빙 설정",
      "hud.tts.groupLabel": "실시간 한국어 AI 더빙(TTS)",
      "hud.tts.toggleTitle": "실시간 한국어 AI 더빙 켜기/끄기",
      "hud.tts.title": "AI 더빙 (한국어 음성)",
      "hud.tts.test": "테스트",
      "hud.tts.testTitle": "선택한 성우 목소리 샘플 미리듣기",
      "hud.tts.closeTitle": "닫기 (Esc)",
      "hud.tts.closeLabel": "AI 더빙 설정 닫기",
      "hud.tts.voiceSpeed": "성우·속도",
      "hud.tts.voiceTitle": "더빙 성우 선택 (자동 시 화자 성별 맞춤 · 고급에서 세부 음색 변경)",
      "hud.tts.speedTitle": "기본 말하기 속도 (자막 길이에 따라 최대 1.48배속 자동 맞춤)",
      "hud.tts.volume": "음량",
      "hud.tts.mixerTitle": "더빙 목소리(최대 200%) 및 원음 크기 실시간 음량 믹서",
      "hud.tts.bgmTitle": "원음 보컬을 제거해 보컬 충돌이 없으므로 더빙 중에도 배경음(BGM/SFX)을 줄이지 않고 100% 그대로 유지합니다",
      "hud.tts.bgmLabel": "원음 보컬 제거 · BGM 유지",
      "hud.tts.openSettings": "더빙 환경 설정…",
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
      "settings.general.ytClipLocal": "Detect YouTube Links from Clipboard Locally",
      "settings.general.ytClipLocalSub": "Detects YouTube URL patterns locally in clipboard text and displays a quick open banner.",
      "settings.general.ytClipRemote": "Preload Remote Metadata & Playback on Detection",
      "settings.general.ytClipRemoteSub": "When enabled, prefetches title, thumbnail, and stream URL. When off, only requests when clicking Open Video.",
      "settings.general.ytClipDesktop": "Windows Bottom-Right Link Notification",
      "settings.general.ytClipDesktopSub": "You can still open detected links in-app even if desktop alerts are turned off.",
      "settings.general.ytAccount": "YouTube Account",
      "settings.general.ytAccountManage": "Manage Account Connection",
      "settings.subtitles.sourceLang": "Source Video Language",
      "settings.subtitles.targetLang": "Translation Output Language",
      "settings.subtitles.supportScope": "Support scope · Input: ko/en/ja/zh (core), es/fr (experimental) · Output: ko/en/ja/zh",
      "player.quick.sourceLang": "Input Language",
      "player.quick.targetLang": "Output Language",
      "player.empty.aria": "No video selected. Click to open recent videos",
      "player.empty.title": "Open a video to get started",
      "player.empty.desc": "Drop a local media file or paste a YouTube link to generate live AI subtitles right away.",
      "player.empty.openFile": "Open File",
      "player.empty.pasteLink": "Paste Link",
      "player.empty.hint": "Click the empty canvas to browse recent videos · Shortcut Ctrl+V",
      "lang.autoRec": "Auto Detect (Recommended)",
      "lang.autoShort": "Auto",
      "lang.mixed": "Multilingual (Mixed)",
      "lang.systemAuto": "System Language (Auto)",
      "lang.ko": "Korean",
      "lang.en": "English",
      "lang.ja": "Japanese",
      "lang.zh": "Chinese",
      "lang.es": "Spanish",
      "lang.fr": "French",
      "about.tagline": "Windows desktop player for local videos and YouTube with AI subtitles & dubbing",
      "about.version": "Version",
      "about.pid": "Server PID",
      "about.started": "Server Started",
      "about.revision": "Code Revision",
      "about.author": "Author",
      "about.since": "Started",
      "about.sinceDate": "Nov 2026",
      "about.missionTitle": "What SnapPlayer Aims For",
      "about.missionBody": "Watch videos without language barriers. Processing runs locally on your PC whenever possible, translating meaning and tone naturally into your preferred language, keeping subtitles and dubbing synced to playback, and letting you save lookups to your vocabulary.",
      "about.guideTitle": "Quick Start Guide",
      "about.guide1": "Choose a local video or paste a YouTube link from Open / Paste.",
      "about.guide2": "Find any line in the subtitle feed and click it to jump right to that moment.",
      "about.guide3": "Adjust languages under General / Subtitles & Translation, and enable voices in AI Dubbing.",
      "about.reportIssue": "Report Issue",
      "about.privacy": "Privacy Policy",
      "about.rev.latest": "Up to date",
      "about.rev.launcher": "Launcher --restart needed",
      "about.rev.server": "Server restart needed",
      "about.rev.ui": "UI reload needed",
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
      "hud.tts.dialogLabel": "Player AI Dubbing Settings",
      "hud.tts.groupLabel": "Live Korean AI Dubbing (TTS)",
      "hud.tts.toggleTitle": "Toggle live AI dubbing",
      "hud.tts.title": "AI Dubbing (Voice)",
      "hud.tts.test": "Test",
      "hud.tts.testTitle": "Preview selected dubbing voice",
      "hud.tts.closeTitle": "Close (Esc)",
      "hud.tts.closeLabel": "Close AI dubbing settings",
      "hud.tts.voiceSpeed": "Voice · Speed",
      "hud.tts.voiceTitle": "Select dubbing voice (Auto matches speaker gender)",
      "hud.tts.speedTitle": "Base speaking rate (auto-scales up to 1.48x to fit subtitle slot)",
      "hud.tts.volume": "Volume",
      "hud.tts.mixerTitle": "Live volume mixer for dubbing voice (up to 200%) and original audio",
      "hud.tts.bgmTitle": "Removes original vocals while keeping 100% of background music and SFX",
      "hud.tts.bgmLabel": "Remove Vocals · Keep BGM",
      "hud.tts.openSettings": "Dubbing Settings…",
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
    return SUPPORTED_UI_LANGS.has(raw) ? raw : "auto";
  }

  function getUiLang() {
    const pref = getUiLangPreference();
    return pref === "auto" ? resolveSystemLang() : pref;
  }

  function getDefaultOutputLang() {
    const pref = getUiLangPreference();
    return pref === "auto" ? resolveSystemOutputLang() : pref;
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
    resolveSystemOutputLang,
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
