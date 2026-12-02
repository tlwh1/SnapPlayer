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
      "player.empty.trySample": "샘플 체험 (0 GB)",
      "player.empty.trySampleTitle": "AI 모델 다운로드 없이(0 GB) 내장 샘플과 기존 자막으로 플레이어를 바로 체험합니다",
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
      "quick.btnTitle": "영상 언어 · 번역 말투 · AI 더빙 빠른 설정",
      "quick.dialogLabel": "언어 · 말투 · 더빙 빠른 설정",
      "quick.registerLabel": "번역 말투",
      "quick.registerGroup": "빠른 말투 선택",
      "quick.regAuto": "자동",
      "quick.regPolite": "해요체",
      "quick.regCasual": "반말",
      "quick.dubTitle": "한국어 AI 더빙",
      "quick.ttsTestTitle": "현재 성우 목소리 미리듣기",
      "quick.dubShort": "더빙",
      "quick.voiceAria": "빠른 성우 목소리 선택",
      "quick.speedAria": "빠른 말하기 속도 선택",
      "quick.bgmTitle": "원음 보컬만 제거하고 배경음·효과음(BGM/SFX)을 유지한 채 AI 더빙합니다",
      "quick.bgmLabel": "원음 목소리 줄이고 배경음(BGM) 유지",
      "quick.openSettings": "자막·더빙 설정…",
      "quick.openAdvanced": "고급 · 모델…",
      "quick.reapply": "↻ 바꾼 설정으로 현재 영상 재적용",
      "menu.more.title": "단어장 · 사전 · 모델 관리 · 추가 작업",
      "menu.more.label": "더보기",
      "menu.more.aria": "추가 작업 및 옵션",
      "menu.more.favorite": "☆ 현재 영상 즐겨찾기에 저장",
      "menu.more.vocabTitle": "저장한 단어 · 문장 단어장 열기 및 Anki/CSV 내보내기",
      "menu.more.vocab": "단어장",
      "menu.more.lexiconTitle": "언어쌍별 자막 표기 · TTS 음성 발음 통합 사전 관리",
      "menu.more.lexicon": "사전",
      "menu.more.modelsTitle": "로컬 AI 모델 다운로드 · 삭제 · 디스크 용량 관리",
      "menu.more.models": "모델 관리",
      "menu.more.ocrTitle": "영상 화면에 박힌 자체 자막(영자막 등)을 30fps RapidOCR로 추출해 번역 및 같은 폴더에 저장합니다",
      "menu.more.ocr": "하드섭 OCR 추출·번역",
      "menu.more.reprocessTitle": "저장된 자막·작업 기록을 무시하고 처음부터 다시 작업합니다",
      "menu.more.reprocess": "처음부터 다시 작업",
      "menu.more.settingsTitle": "클릭해 음성인식·언어·번역·버퍼 설정 변경",
      "menu.more.settings": "상세 AI · 번역 옵션 설정",
      "menu.export.title": "자막(.SMI/.SRT) 저장 및 영상 무손실 병합",
      "menu.export.label": "내보내기",
      "menu.export.aria": "자막 및 영상 내보내기",
      "menu.export.smiTitle": "영상과 같은 폴더에 .SMI 자막 저장",
      "menu.export.smi": ".SMI 자막 저장",
      "menu.export.srtTitle": "영상과 같은 폴더에 .SRT 자막 저장",
      "menu.export.srt": ".SRT 자막 저장",
      "menu.export.muxTitle": "현재 자막을 원본 영상에 재인코딩 없이 무손실 병합 저장 (.mp4/.mkv)",
      "menu.export.mux": "영상+자막 무손실 병합 (.mp4/.mkv)",
      "menu.export.openFolder": "폴더 열기",
      "hud.caption.dialogLabel": "플레이어 자막 빠른 설정",
      "hud.caption.toggleTitle": "영상 위 실시간 자막 켜기/끄기 (단축키 C)",
      "hud.caption.title": "영상 자막 (C)",
      "hud.caption.reset": "위치·크기 초기화",
      "hud.caption.resetTitle": "현재 화면 크기·위치 초기화 (Shift+R)",
      "hud.caption.closeLabel": "영상 자막 설정 닫기",
      "hud.caption.modeLabel": "표시 (B)",
      "hud.caption.modeAria": "오버레이 자막 표시 모드",
      "hud.caption.modeTranslated": "번역",
      "hud.caption.modeTranslatedTitle": "번역 자막만 표시",
      "hud.caption.modeSource": "원문",
      "hud.caption.modeSourceTitle": "원문 자막만 표시",
      "hud.caption.modeBoth": "원문+번역",
      "hud.caption.modeBothTitle": "원문과 번역 함께 표시",
      "hud.caption.sizeAria": "영상 자막 글자 크기 조절 (1세트: 기본·와이드 / 2세트: 전체화면 독립)",
      "hud.caption.sizeLabelTitle": "1세트(기본·와이드 공용)와 2세트(전체화면 전용)가 별도로 저장됩니다",
      "hud.caption.sizeDownTitle": "자막 글자 작게 (단축키 -)",
      "hud.caption.sizeSliderAria": "영상 자막 크기 퍼센트",
      "hud.caption.sizePctTitle": "현재 화면의 기본 자막 크기로 복원",
      "hud.caption.sizeUpTitle": "자막 글자 크게 (단축키 =/+)",
      "hud.caption.fontLabel": "자막 글꼴",
      "hud.caption.fontAria": "영상 자막 글꼴 선택",
      "hud.caption.fontTitle": "내장 무료 오픈소스 자막 글꼴 즉시 전환",
      "hud.caption.openAppearance": "자막 모양 설정…",
      "hud.caption.menuBtnTitle": "자막 모드·크기 메뉴 열기 (우클릭·휠·단축키 B: 번역/원문/원+번 순환)",
      "hud.caption.menuBtnAria": "자막 모드 및 크기 메뉴",
      "hud.speed.dialogLabel": "재생 배속 세부 설정",
      "hud.speed.title": "재생 배속",
      "hud.speed.reset": "1.0x 초기화",
      "hud.speed.resetTitle": "표준 1.00배속으로 초기화",
      "hud.speed.closeLabel": "재생 배속 설정 닫기",
      "hud.speed.presetsAria": "자주 쓰는 배속 빠른 선택",
      "hud.speed.sliderGroupAria": "0.05배속 단위 미세 조절",
      "hud.speed.slowerTitle": "0.05배속 느리게",
      "hud.speed.sliderAria": "재생 배속 슬라이더 (0.25x~2.00x, 0.05단위)",
      "hud.speed.fasterTitle": "0.05배속 빠르게",
      "hud.speed.hint": "0.25x ~ 2.00x · 0.05 단위 미세 조절 (휠/버튼/슬라이더)",
      "hud.speed.btnTitle": "재생 배속 세부 조절 (클릭: 배속 패널 · 휠: 0.05x 미세 조절 · 우클릭: 1.0x)",
      "hud.play.title": "재생 / 일시정지 (Space, K)",
      "hud.play.aria": "재생 / 일시정지",
      "hud.audio.ctrlTitle": "볼륨 및 음소거 · 휠 또는 ↑/↓ 키로 조절 (유튜브 HD 분리 음성에서도 항상 동작)",
      "hud.audio.muteTitle": "음소거 토글 (단축키 M)",
      "hud.audio.muteAria": "음소거 토글",
      "hud.audio.volAria": "음량 조절",
      "hud.tts.btnTitle": "실시간 한국어 AI 더빙 켜기/끄기 (우클릭 시 설정 메뉴)",
      "hud.tts.menuBtnTitle": "AI 더빙 엔진·성우·속도·믹서 설정 열기",
      "hud.tts.menuBtnAria": "AI 더빙 설정 메뉴",
      "hud.tts.preparing": "음성 준비 중",
      "hud.bgm.chipTitle": "한국어 더빙을 켜면 원음 보컬 제거를 사용할 수 있어요.",
      "hud.bgm.chipLabel": "보컬 제거",
      "hud.quality.title": "유튜브 화질 설정 (자동 전환 또는 수동 고정)",
      "hud.quality.aria": "유튜브 재생 화질",
      "hud.pip.title": "작은 창(PiP) 모드 (단축키 P)",
      "hud.pip.aria": "작은 창 모드",
      "hud.fs.title": "자막 포함 전체화면 (단축키 F)",
      "hud.fs.aria": "자막 포함 전체화면 전환",
      "hud.chapter.label": "챕터",
      "hud.chapter.title": "유튜브·AI 챕터 빠른 이동",
      "hud.shadow.groupAria": "문장 단위 쉐도잉 학습",
      "hud.shadow.prevTitle": "이전 대사 처음으로 (단축키 ,)",
      "hud.shadow.replayTitle": "현재 대사 다시 듣기 (단축키 R)",
      "hud.shadow.nextTitle": "다음 대사 처음으로 (단축키 .)",
      "hud.shadow.lineLabel": "대사",
      "hud.shadow.repeatTitle": "현재 문장 자동 반복 횟수",
      "hud.shadow.pauseEndTitle": "문장 끝에서 자동 일시정지 (단축키 U · 받아쓰기/따라말하기)",
      "hud.shadow.pauseEndLabel": "끝 정지",
      "hud.shadow.badgeTitle": "문장 쉐도잉 진행 상태",
      "hud.ab.groupAria": "A-B 쉐도잉 구간 반복",
      "hud.ab.aTitle": "반복 시작점 A 지정 (단축키 [)",
      "hud.ab.bTitle": "반복 끝점 B 지정 및 구간 반복 (단축키 ])",
      "hud.ab.clear": "해제",
      "hud.ab.clearTitle": "A-B 반복 해제 (단축키 \\)",
      "hud.ab.badgeTitle": "현재 A-B 쉐도잉 반복 구간",
      "hud.transcriptToggle.title": "자막 패널 닫기 (단축키 T)",
      "hud.transcriptToggle.aria": "자막 패널",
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
      "player.empty.trySample": "Try Demo Sample (0 GB)",
      "player.empty.trySampleTitle": "Try playback, sentence seeking, and inline editing right away with 0 GB AI weights",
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
      "quick.btnTitle": "Quick Language · Register · AI Dubbing Settings",
      "quick.dialogLabel": "Quick Language, Register, and Dubbing Settings",
      "quick.registerLabel": "Tone / Register",
      "quick.registerGroup": "Quick tone selection",
      "quick.regAuto": "Auto",
      "quick.regPolite": "Polite",
      "quick.regCasual": "Casual",
      "quick.dubTitle": "AI Voice Dubbing",
      "quick.ttsTestTitle": "Preview current dubbing voice",
      "quick.dubShort": "Dubbing",
      "quick.voiceAria": "Quick dubbing voice selection",
      "quick.speedAria": "Quick dubbing speed selection",
      "quick.bgmTitle": "Remove original vocals while preserving background music and SFX during AI dubbing",
      "quick.bgmLabel": "Reduce Vocals · Keep Original BGM",
      "quick.openSettings": "Subtitles & Dubbing…",
      "quick.openAdvanced": "Advanced · Models…",
      "quick.reapply": "↻ Reapply updated settings to current video",
      "menu.more.title": "Vocabulary · Lexicon · Model Manager · More Actions",
      "menu.more.label": "More",
      "menu.more.aria": "Additional actions and options",
      "menu.more.favorite": "☆ Save current video to Favorites",
      "menu.more.vocabTitle": "Open saved words/sentences vocabulary & export Anki/CSV",
      "menu.more.vocab": "Vocabulary",
      "menu.more.lexiconTitle": "Manage bilingual subtitle spelling & TTS pronunciation lexicon",
      "menu.more.lexicon": "Lexicon",
      "menu.more.modelsTitle": "Download, remove, and manage local AI models",
      "menu.more.models": "Model Manager",
      "menu.more.ocrTitle": "Extract burned-in hardsub captions via 30fps RapidOCR, translate, and save beside video",
      "menu.more.ocr": "Hardsub OCR Extract & Translate",
      "menu.more.reprocessTitle": "Ignore saved subtitles/history and reprocess from scratch",
      "menu.more.reprocess": "Reprocess from Scratch",
      "menu.more.settingsTitle": "Configure speech recognition, language, translation, and buffer options",
      "menu.more.settings": "Detailed AI & Translation Options",
      "menu.export.title": "Save subtitles (.SMI/.SRT) & lossless video muxing",
      "menu.export.label": "Export",
      "menu.export.aria": "Export subtitles and video",
      "menu.export.smiTitle": "Save .SMI subtitle beside the video",
      "menu.export.smi": "Save .SMI Subtitles",
      "menu.export.srtTitle": "Save .SRT subtitle beside the video",
      "menu.export.srt": "Save .SRT Subtitles",
      "menu.export.muxTitle": "Losslessly mux current subtitles into video without re-encoding (.mp4/.mkv)",
      "menu.export.mux": "Lossless Video+Subtitle Mux (.mp4/.mkv)",
      "menu.export.openFolder": "Open Folder",
      "hud.caption.dialogLabel": "Quick Subtitle Overlay Settings",
      "hud.caption.toggleTitle": "Toggle video subtitle overlay (Shortcut: C)",
      "hud.caption.title": "Subtitles (C)",
      "hud.caption.reset": "Reset Size/Pos",
      "hud.caption.resetTitle": "Reset current subtitle size & position (Shift+R)",
      "hud.caption.closeLabel": "Close subtitle settings",
      "hud.caption.modeLabel": "Display (B)",
      "hud.caption.modeAria": "Subtitle overlay display mode",
      "hud.caption.modeTranslated": "Target",
      "hud.caption.modeTranslatedTitle": "Show translated subtitles only",
      "hud.caption.modeSource": "Source",
      "hud.caption.modeSourceTitle": "Show original subtitles only",
      "hud.caption.modeBoth": "Bilingual",
      "hud.caption.modeBothTitle": "Show both source and translated subtitles",
      "hud.caption.sizeAria": "Adjust subtitle font size (Windowed vs. Fullscreen stored separately)",
      "hud.caption.sizeLabelTitle": "Normal/Wide preset and Fullscreen preset are saved separately",
      "hud.caption.sizeDownTitle": "Decrease subtitle font size (Shortcut: -)",
      "hud.caption.sizeSliderAria": "Subtitle size percentage",
      "hud.caption.sizePctTitle": "Reset to default subtitle size for current view",
      "hud.caption.sizeUpTitle": "Increase subtitle font size (Shortcut: =/+)",
      "hud.caption.fontLabel": "Subtitle Font",
      "hud.caption.fontAria": "Select video subtitle font",
      "hud.caption.fontTitle": "Switch built-in open-source subtitle font immediately",
      "hud.caption.openAppearance": "Subtitle Appearance…",
      "hud.caption.menuBtnTitle": "Open subtitle mode & size menu (Right-click / Wheel / Shortcut B)",
      "hud.caption.menuBtnAria": "Subtitle mode and size menu",
      "hud.speed.dialogLabel": "Playback Speed Settings",
      "hud.speed.title": "Playback Speed",
      "hud.speed.reset": "Reset 1.0x",
      "hud.speed.resetTitle": "Reset to standard 1.00x speed",
      "hud.speed.closeLabel": "Close playback speed settings",
      "hud.speed.presetsAria": "Quick speed presets",
      "hud.speed.sliderGroupAria": "Fine adjustment in 0.05x steps",
      "hud.speed.slowerTitle": "0.05x slower",
      "hud.speed.sliderAria": "Playback speed slider (0.25x to 2.00x, step 0.05)",
      "hud.speed.fasterTitle": "0.05x faster",
      "hud.speed.hint": "0.25x – 2.00x · 0.05x fine step (Wheel / Buttons / Slider)",
      "hud.speed.btnTitle": "Adjust playback speed (Click: panel · Wheel: ±0.05x · Right-click: 1.0x)",
      "hud.play.title": "Play / Pause (Space, K)",
      "hud.play.aria": "Play or Pause",
      "hud.audio.ctrlTitle": "Volume & Mute · Scroll wheel or ↑/↓ keys (works on HD YouTube paired audio)",
      "hud.audio.muteTitle": "Toggle Mute (Shortcut: M)",
      "hud.audio.muteAria": "Toggle Mute",
      "hud.audio.volAria": "Volume Control",
      "hud.tts.btnTitle": "Toggle Live AI Dubbing (Right-click: settings)",
      "hud.tts.menuBtnTitle": "Open AI dubbing voice, speed & mixer menu",
      "hud.tts.menuBtnAria": "AI dubbing settings menu",
      "hud.tts.preparing": "Preparing Voice",
      "hud.bgm.chipTitle": "Enable AI Dubbing to use real-time vocal separation (Keep BGM)",
      "hud.bgm.chipLabel": "Vocal Off",
      "hud.quality.title": "YouTube stream quality (Auto or manual lock)",
      "hud.quality.aria": "YouTube playback quality",
      "hud.pip.title": "Picture-in-Picture Mode (Shortcut: P)",
      "hud.pip.aria": "Picture-in-Picture mode",
      "hud.fs.title": "Fullscreen with Subtitles (Shortcut: F)",
      "hud.fs.aria": "Toggle fullscreen with subtitles",
      "hud.chapter.label": "Chapters",
      "hud.chapter.title": "Jump to YouTube or AI chapter",
      "hud.shadow.groupAria": "Sentence-by-sentence shadowing study",
      "hud.shadow.prevTitle": "Start of previous line (Shortcut: ,)",
      "hud.shadow.replayTitle": "Replay current line (Shortcut: R)",
      "hud.shadow.nextTitle": "Start of next line (Shortcut: .)",
      "hud.shadow.lineLabel": "Line",
      "hud.shadow.repeatTitle": "Auto-repeat count for current sentence",
      "hud.shadow.pauseEndTitle": "Auto-pause at end of each line (Shortcut: U)",
      "hud.shadow.pauseEndLabel": "End Pause",
      "hud.shadow.badgeTitle": "Sentence shadowing status",
      "hud.ab.groupAria": "A-B shadowing loop",
      "hud.ab.aTitle": "Set loop start point A (Shortcut: [)",
      "hud.ab.bTitle": "Set loop end point B & start loop (Shortcut: ])",
      "hud.ab.clear": "Clear",
      "hud.ab.clearTitle": "Clear A-B loop (Shortcut: \\)",
      "hud.ab.badgeTitle": "Active A-B loop interval",
      "hud.transcriptToggle.title": "Toggle subtitle panel (Shortcut: T)",
      "hud.transcriptToggle.aria": "Subtitle Panel",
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
