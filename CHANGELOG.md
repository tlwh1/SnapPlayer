# 변경 이력 (Changelog)

SnapPlayer의 주요 버전별 변경 내역을 기록합니다.  
배포·빌드·릴리스 절차는 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)를 참고하세요.

---

## [Unreleased]

### 변경 · 정리 (Changed & Removed)
- **인라인 `YouTube 홈 ↔ 자막 플레이어` 단일 스테이지 융합 및 시작 화면 설정 추가** ([`ui/index.html`](ui/index.html), [`ui/channel-library.css`](ui/channel-library.css), [`ui/modules/channel-library.js`](ui/modules/channel-library.js), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/app.js`](ui/app.js), [`ui/locales/ko.js`](ui/locales/ko.js), [`ui/locales/en.js`](ui/locales/en.js), [`ui/locales/ja.js`](ui/locales/ja.js), [`tests/test_channel_library_ui.cjs`](tests/test_channel_library_ui.cjs)):
  - 별도 모달(`dialog.channel-library`)을 폐지하고, 메인 플레이어 스테이지(`#playerGrid`) 내부에서 `YouTube 홈` 탐색과 AI 자막 재생이 한 화면으로 매끄럽게 전환되도록 통합했습니다.
  - 영상 시청 중 상단 `YouTube 홈` 버튼·`Alt+←`·마우스 뒤로가기(`button 3`)로 즉시 직전 YouTube 화면(스크롤·검색 결과 보존)으로 돌아가고, `← 영상으로` / `Alt+→`로 이어볼 수 있으며, 채널 프로필 메뉴에서도 `SnapPlayer에서 채널 열기`를 통해 인앱 탐색이 이어집니다.
  - 상단 전환 버튼(`#openYoutubeExplore`)이 플레이어 모드에서는 빨간 YouTube 아이콘(`YouTube 홈`), YouTube 모드에서는 심플한 파란 원형 재생 아이콘(`.player-return-mark`, `플레이어`/`영상으로`)으로 명확히 대칭 토글되도록 개선했습니다.
  - 상단 드롭다운·모달이 열릴 때 자식 `WebView2`를 `.youtube-home-stage` 내측(`clientLeft`/`clientTop`)에 맞춰 정렬하고 무손실 PNG `CapturePreviewAsync` 스냅샷(`.youtube-home-snapshot`)을 배경에 유지해 경계선 깜빡임이나 흐림 없이 팝업·모달이 위에 겹치도록 개선했으며, **설정 → 일반 → 시작 화면**(`플레이어 대기 화면 (기본값)` / `YouTube 홈 화면`) 및 빈 화면 `YouTube 홈` 1클릭 진입 버튼을 추가했습니다.
- **중복 YouTube 탐색 탭 및 Google OAuth 구독 피드 백엔드 제거** ([`api/routers/__init__.py`](api/routers/__init__.py), [`api/routers/media.py`](api/routers/media.py), [`scripts/build_dist.py`](scripts/build_dist.py), [`tests/test_dist_packaging.py`](tests/test_dist_packaging.py), [`tests/test_packaging_wheel.py`](tests/test_packaging_wheel.py)):
  - 내장 `YouTube 홈`이 검색·구독·채널 탐색을 직접 대체함에 따라 중복되던 `즐겨찾기`·`내 구독`·`검색 결과`·`최근 재생` 모달 탭과 백엔드 OAuth·구독피드·채널업로드·유튜브검색 엔드포인트(`api/routers/youtube_account.py`, `core/service/youtube_subscription_feed.py`, `/api/media/youtube/channel-uploads`, `/api/media/youtube/search`)를 제거했습니다(자막 기록·시청 위치 관리는 기존 `#recentVideosMenu`·`#savedVideosModal`이 유지).
- **빈 화면 `샘플 체험 (0 GB)` UI·API·에셋 제거** ([`ui/index.html`](ui/index.html), [`ui/app.js`](ui/app.js), [`api/routers/media.py`](api/routers/media.py), [`ui/locales/ko.js`](ui/locales/ko.js), [`ui/locales/en.js`](ui/locales/en.js), [`ui/locales/ja.js`](ui/locales/ja.js)):
  - 빈 플레이어 화면을 `[파일 열기]`·`[링크 붙여넣기]`·`[YouTube 홈]` 3버튼 단일 행으로 정리하고 `/api/media/demo-sample` 및 `ui/samples/` 에셋을 제거했습니다.

### 추가 (Added)
- **YouTube 탐색 `홈` 탭 신설 · 내장 WebView2 실탐색 및 SnapPlayer 즉시 재생 연동** ([`desktop_app.py`](desktop_app.py), [`ui/modules/channel-library.js`](ui/modules/channel-library.js), [`ui/channel-library.css`](ui/channel-library.css), [`ui/index.html`](ui/index.html), [`ui/locales/ko.js`](ui/locales/ko.js), [`ui/locales/en.js`](ui/locales/en.js), [`ui/locales/ja.js`](ui/locales/ja.js), [`tests/test_desktop_app.py`](tests/test_desktop_app.py), [`tests/test_channel_library_ui.cjs`](tests/test_channel_library_ui.cjs)):
  - `YouTube 탐색` 첫 번째 탭으로 실제 `youtube.com` 웹 화면을 도킹하는 **`홈`** 탭을 신설하고, 데스크톱 앱에서 YouTube 계정이 연결·로그인된 상태일 때 `즐겨찾기` 대신 `홈` 화면으로 우선 진입하도록 구성했습니다(기존 `즐겨찾기`·`내 구독`·`최근 재생`·`검색 결과` 탭은 그대로 유지).
  - [`desktop_app.py`](desktop_app.py)에 메인 `WebView2`와 동일 `UserDataFolder` 환경을 공유하는 자식 `WebView2` 컨트롤(`sync_youtube_home_browser`, `youtube_home_command`, `get_youtube_home_state`)과 `/watch`·`/shorts`·`/live`·SPA 클릭 가로채기(`_YT_HOME_INJECT_JS` + `NavigationStarting` + `HistoryChanged` + `NewWindowRequested`)를 추가해 유튜브를 자유롭게 탐색하다 영상 클릭 시 즉시 SnapPlayer 플레이어로 재생되도록 연동했습니다.
  - `.youtube-home-stage`가 모달 전체 높이를 채우도록 [`ui/channel-library.css`](ui/channel-library.css) Flexbox 명시도를 교정하고, 내장 WebView2에서 Google 로그인 시 Windows 보안 패스키(WebAuthn) 팝업 오류가 발생하지 않도록 비밀번호·2단계 인증 폴백 가드(`disableEmbeddedPasskeys`)와 Google 지역 도메인(`google.co.kr` 등) 허용·툴바 로그인 안내 문구를 보강했습니다.
- **일본어(`ja`) UI 풀 로컬라이제이션 및 다국어(`SnapI18n`) 무누수 일괄 전환 완성** ([`ui/locales/ja.js`](ui/locales/ja.js), [`ui/locales/ko.js`](ui/locales/ko.js), [`ui/locales/en.js`](ui/locales/en.js), [`ui/modules/i18n.js`](ui/modules/i18n.js), [`ui/modules/core-state.js`](ui/modules/core-state.js), [`ui/modules/channel-library.js`](ui/modules/channel-library.js), [`ui/index.html`](ui/index.html), [`ui/app.js`](ui/app.js), [`tests/test_i18n.cjs`](tests/test_i18n.cjs), [`tests/test_review_p1_p2_ui.cjs`](tests/test_review_p1_p2_ui.cjs), [`tests/test_dist_packaging.py`](tests/test_dist_packaging.py)):
  - [`ui/locales/ja.js`](ui/locales/ja.js)를 신규 추가해 2,074개 전체 UI 키(`ko`/`en`/`ja` 100% 1:1 키·플레이스홀더 일치)와 동아시아식 조회수 단위(`万`/`億`), `ja-JP` 날짜/상대시간 포맷터(`SnapI18n.getDateLocale()`), OS/브라우저 일본어(`ja-JP`) 시스템 자동 감지를 지원합니다.
  - 정적 HTML(`ui/index.html` 및 `channel-library.js` 동적 모달)과 `ui/app.js`·전체 서브 모듈(`core-state.js`, `clipboard-youtube.js`, `bgm-preserver.js`, `saved-and-cache.js`, `lexicon-modal.js`, `batch-studio.js`, `summary-modal.js`, `dict-and-vocab.js`, `model-manager.js`)에 남아 있던 잔여 하드코딩 한국어 및 이진(`ko`-vs-`en`) 분기를 모두 제거하고 `snapplayer:langchange` 실시간 재동기화를 연결했습니다.
  - 신규 언어 추가 시 로케일 파일 1개 추가와 HTML `<script>` 1줄 로드만으로 설정 드롭다운·자동 감지·전체 키 검증 테스트(`tests/test_i18n.cjs`, `tests/test_review_p1_p2_ui.cjs`)까지 자동 확장되도록 구조화했습니다.
- **확장형 다국어 로케일 레지스트리(`SnapI18n`) 및 영문 UI 전수 보완** ([`ui/modules/i18n.js`](ui/modules/i18n.js), [`ui/locales/ko.js`](ui/locales/ko.js), [`ui/locales/en.js`](ui/locales/en.js), [`ui/index.html`](ui/index.html), [`ui/app.js`](ui/app.js), [`ui/modules/media-io.js`](ui/modules/media-io.js), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/modules/model-manager.js`](ui/modules/model-manager.js), [`tests/test_i18n.cjs`](tests/test_i18n.cjs), [`tests/test_review_p1_p2_ui.cjs`](tests/test_review_p1_p2_ui.cjs), [`tests/test_dist_packaging.py`](tests/test_dist_packaging.py)):
  - 단일 거대 `ui/modules/i18n.js` 내장 사전을 코어 레지스트리(`registerLocale`, `getSupportedLocales`, `onChange`, `[data-i18n-locale-select]` 자동 구성, 비한국어 로케일의 영어 우선 폴백)와 개별 로케일 팩(`ui/locales/ko.js`, `ui/locales/en.js`) 구조로 분리해 신규 언어 팩 추가 시 코어 수정 없이 확장할 수 있도록 개편했습니다.
  - 설정 모달 전체 탭(`일반`, `자막·번역`, `자막 모양`, `AI 더빙`, `모델·저장 공간`, `단축키`), 상단 헤더/드롭다운, 하단 HUD·믹서·파일/세션 상태 문자열과 동적 요약·툴팁, **자막 모양 실시간 미리보기(`settings.appearance.previewTr`/`previewSrc`), AI 더빙 성우 선택창(`#liveTtsVoice`/`#settingsTtsVoice`), 모델 카탈로그(22종)·ASR 프리셋(10종)·설치 배지·모델 관리 모달(`#modelManagerModal`)**까지 `ko`/`en` 전면 현지화하고 `snapplayer:langchange` 실시간 재동기화를 연결했습니다.
  - `D:\SnapPlayer` 로컬 배포 미러링 경로를 폐기하고 워크스페이스 단일 환경으로 통합했으며, [`docs/index.html`](docs/index.html) 랜딩 이미지·GIF에 버전 캐시 무력화 쿼리(`?v=0.5.2`)를 추가했습니다.
  - `ui/app.js`(`devReload`·`showAppDialog`/`showAppConfirm`/`showAppAlert`·안전 종료 오버레이·플레이어 토스트 전반) 및 UI 서브 모듈(`youtube-player.js`, `saved-and-cache.js`, `summary-modal.js`, `dict-and-vocab.js`, `channel-library.js`, `lexicon-modal.js`, `media-io.js`, `batch-studio.js`)의 모든 사용자 메시지·알림창을 [`SnapI18n.tr`](ui/modules/i18n.js) 기반으로 전면 현지화했습니다.
- **무모델(`0 GB`) 원클릭 내장 인터랙티브 데모 & README/랜딩 워크플로우 GIF** ([`ui/samples/snapplayer-demo.mp4`](ui/samples/snapplayer-demo.mp4), [`ui/samples/snapplayer-demo.smi`](ui/samples/snapplayer-demo.smi), [`api/routers/media.py`](api/routers/media.py), [`ui/index.html`](ui/index.html), [`ui/app.js`](ui/app.js), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/modules/i18n.js`](ui/modules/i18n.js), [`docs/images/demo-workflow.gif`](docs/images/demo-workflow.gif), [`README.md`](README.md), [`README.ko.md`](README.ko.md), [`README.ja.md`](README.ja.md), [`docs/SETUP.md`](docs/SETUP.md), [`docs/index.html`](docs/index.html)):
  - AI 모델을 다운로드하지 않은 `0 GB` 초기 상태에서도 빈 화면의 **`샘플 체험 (0 GB)`**(`#emptyDemoBtn`) 클릭 또는 기존 한/영 `.smi`/`.srt` 사이드카 포함 로컬 영상 열기 시 모델 설치 모달에 막히지 않고 즉시 이중 자막 오버레이·문장 클릭 이동·인라인 번역 교정·`A-B` 쉐도잉을 체험할 수 있도록 `GET /api/media/demo-sample` 및 사이드카 프리체크 우회를 추가했습니다.
  - 개인정보·OS 크롬을 배제하고 순수 앱 영역만 담은 실제 워크플로우 GIF(`docs/images/demo-workflow.gif`)를 생성해 다국어 `README`와 GitHub Pages 히어로 섹션에 반영했습니다.

### 수정 (Fixed)
- **v0.5.2 리뷰 후속 P1·P2 및 다국어/런처 정밀 보완** ([`core/service/live/state_persistence.py`](core/service/live/state_persistence.py), [`core/service/live_player_service.py`](core/service/live_player_service.py), [`api/routers/player.py`](api/routers/player.py), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/app.js`](ui/app.js), [`core/infra/translation/quantity_check.py`](core/infra/translation/quantity_check.py), [`core/infra/tts/pronunciation_ko.py`](core/infra/tts/pronunciation_ko.py), [`core/infra/translation/language_profiles.py`](core/infra/translation/language_profiles.py), [`start_snapplayer.bat`](start_snapplayer.bat)):
  - **P1**: 재처리 세션에서 주기적 자동저장이 돌기 전 첫 수동 편집(`patch_segments`)에서도 기존 `base_key` 사용자 교정본을 덮어쓰지 않도록 리비전 키를 고정(`_pinned_revision_key`)하고, 다른 출력 언어 설정에서 과거 교정본을 이어볼 때 저장 `target_lang`(`_restored_target_lang`)이 변질되지 않도록 보존했습니다.
  - **P2**: 일본어·중국어(`ja`/`zh`) 출력 환경에서도 로컬 번역 모델 없이 `0 GB` 한/영 `.smi` 데모가 즉시 동작하도록 세션 전용 `sourceLangOverride`/`targetLangOverride` 및 `.smi` 이중 자막 자동 재파싱을 적용했습니다.
  - **P2**: 만료되었거나 존재하지 않는 `artifact_id` 다운로드/병합 요청 시 최신 산출물 `200` 폴백 대신 HTTP `410`을 엄격 반환하도록 수정했습니다.
  - **P2**: 유튜브 공식 자막 선택 시 자동 자막 폴백(`allowAutoCaptions: true`)을 허용하고, `livePlaybackToken`·`hideYouTubeBootOverlay()` 소유권 가드를 분리해 다른 영상 모달 취소 후에도 기존 영상의 공식 더빙 원음 복구가 유지되며, `?t=78s`/`&start=`/`#t=` 시작 시점이 URL 정규화 후에도 `start_sec`과 초기 시크에 보존되도록 개선했습니다.
  - 프랑스어 소수점(`0,125 kg`)·공백 천단위(`1 500 mètres`) 수량 검증, `2024 AI 산업` 연도 소행성 TTS 오독 방지, `Voy al cine.`(`es`) 및 `The annual meetup is in Zürich.`(`en`) 언어 판별 정확도, `start_snapplayer.bat --console --no-restart` 플래그 전달을 수정했습니다.

### 개선 (Improved)
- **영문 UI(`SnapI18n`) HUD·팝오버·메뉴 전수 보완 & 미디어 세션 경계 모듈화** ([`ui/index.html`](ui/index.html), [`ui/modules/i18n.js`](ui/modules/i18n.js), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/app.js`](ui/app.js), [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`tests/test_review_p1_p2_ui.cjs`](tests/test_review_p1_p2_ui.cjs)):
  - 상단 빠른 설정·더보기·내보내기 메뉴와 스테이지 자막·더빙·배속 팝오버, 기본 HUD 1·2단 컨트롤까지 `ko`/`en` `data-i18n*` 키 `118`종을 전수 보완하고 HTML-사전 정합성 자동 테스트를 추가했습니다.
  - 거대 [`ui/app.js`](ui/app.js)에서 YouTube 트랙 선택·모달 확정·공식 더빙 오디오 전환·세션 교체 진입점(`loadAndStartLiveVideo`)을 독립 [`ui/modules/media-session.js`](ui/modules/media-session.js) 모듈로 분리했습니다.

---

## [0.5.2] - 2026-12-03

### 수정 (Fixed)
- **수동 교정 덮어쓰기 방지 & 이어보기 저장 키 일치** ([`core/service/live/state_persistence.py`](core/service/live/state_persistence.py), [`core/infra/repository/session_state_repo.py`](core/infra/repository/session_state_repo.py), [`core/infra/subtitle/portable_backup.py`](core/infra/subtitle/portable_backup.py), [`api/routers/media.py`](api/routers/media.py), [`api/routers/player.py`](api/routers/player.py), [`ui/app.js`](ui/app.js)):
  - 같은 프로필을 `skip_saved_restore=True` / `use_saved_state=False` / `rerun_mode`로 재처리할 때 기존 SQLite·포터블 백업(`has_user_edits=True`)을 덮어쓰지 않고 별도 리비전(`::rev-...`, `recent_hidden=1`)에 분리 기록하며, `이전 작업 이어보기` 모달이 표시한 `state_key`(`resume_state_key`)를 그대로 복원하도록 정렬했습니다.
- **유럽식 천단위 숫자 파싱 크래시 방지 & 독일어 `Minuten` 지원** ([`core/infra/translation/quantity_check.py`](core/infra/translation/quantity_check.py)):
  - `1.234.567 Meter`, `1,200,000 metros`, `1.500 kilómetros` 등의 천단위 구분자에서 `decimal.InvalidOperation`으로 세션이 중단되던 문제를 수정하고 독일어 `minuten`/`metern` 단위를 추가했습니다.
- **자막·병합 다운로드 불변 산출물(`artifact_id`), 모달 취소 유지, YouTube 자막 폴백, SMI 복원, 혼합 언어·`Neptune`·천체 TTS·UI/런처·CI 안정화** ([`api/routers/player.py`](api/routers/player.py), [`core/infra/subtitle/extractor.py`](core/infra/subtitle/extractor.py), [`core/infra/translation/language_profiles.py`](core/infra/translation/language_profiles.py), [`core/infra/translation/terminology_ko.py`](core/infra/translation/terminology_ko.py), [`core/infra/tts/pronunciation_ko.py`](core/infra/tts/pronunciation_ko.py), [`core/infra/tts/supertonic_adapter.py`](core/infra/tts/supertonic_adapter.py), [`ui/app.js`](ui/app.js), [`ui/modules/clipboard-youtube.js`](ui/modules/clipboard-youtube.js), [`ui/index.html`](ui/index.html), [`ui/modules/i18n.js`](ui/modules/i18n.js), [`start_snapplayer.bat`](start_snapplayer.bat)):
  - `POST /export`·`POST /mux`에 불변 `artifact_id` 스냅샷을 부여해 교차 다운로드/병합 덮어쓰기를 막고, 공식 모달 취소 시 기존 세션을 유지하며, 공식 자막 URL 실패 시 자동 자막 폴백 및 12개 언어 절단을 해소했습니다.
  - `source_lang="auto"` 세션 복원 시 `FRCC` 원문 언어 태그를 보존하고, 짧은 스페인어(`No puedo salir de casa.`)·차용어 포함 영어(`What is déjà vu?`)·IT/DB 문맥(`AWS Neptune`) 오판·과교정과 `Kepler-186f`/`2024 YR4` TTS 독음을 보완했습니다.
  - `mouseleave` HUD 숨김 타이머 포커스 보호, 클립보드 `?t=` 유지, `#liveHudTtsPopover` 영문 `data-i18n` 적용, `start_snapplayer.bat --console` 인자 전달, 모델 미설치 CI의 빈 `supertonic3` 폴더 생성 가드(`has_supertonic_weights()`)를 반영했습니다.

### 추가 (Added)
- **비전체화면 영상·빈 캔버스 드래그 창 이동 & 클릭 재생 오작동 방지** ([`desktop_app.py`](desktop_app.py), [`ui/app.js`](ui/app.js), [`ui/style.css`](ui/style.css), [`tests/test_desktop_app.py`](tests/test_desktop_app.py), [`tests/test_ui_live_work.cjs`](tests/test_ui_live_work.cjs)):
  - 전체화면이 아닐 때 영상 화면이나 빈 스테이지 캔버스를 `5px` 이상 드래그하면 Win32 창 이동(`start_drag`)이 동작하며, 최대화 상태에서 드래그할 경우 커서 비율을 유지해 일반 창으로 자연스럽게 복원되고 드래그 직후 클릭 재생/일시정지·더블클릭·최근 목록 열림을 차단합니다. (자막 위치 드래그 오버레이·하단 HUD·버튼 위에서는 제외)

### 개선 (Improved)
- **더빙·재생 품질 향상 최적화 3종 상시 활성화 및 설정 옵션 UI 정리** ([`config.py`](config.py), [`ui/index.html`](ui/index.html), [`ui/app.js`](ui/app.js), [`api/routers/tts.py`](api/routers/tts.py), [`core/service/live_player_service.py`](core/service/live_player_service.py), [`tests/test_server_api.py`](tests/test_server_api.py), [`tests/test_adaptive_policy.py`](tests/test_adaptive_policy.py)):
  - `적응형 재생 안정화`(`enable_adaptive_degradation`), `자연스러운 더빙 길이 조절`(`enable_closed_loop_dubbing`), `음성 싱크 정밀 보정`(`enable_isochronous_dubbing`) 3종을 기본 `True`로 상시 활성화하고, 설정 UI(`더빙 · 재생 실험적 최적화`)에서 불필요한 토글 체크박스를 제거했습니다.
- **전체화면 키보드 단축키 시 하단 컨트롤바 비노출(마우스 전용) & 행성·섹터 식별 기호(`184JF`→`일팔사제이에프`) 한국어 TTS 발음 정규화** ([`ui/app.js`](ui/app.js), [`ui/index.html`](ui/index.html), [`core/infra/tts/pronunciation_ko.py`](core/infra/tts/pronunciation_ko.py), [`tests/test_ui_live_work.cjs`](tests/test_ui_live_work.cjs), [`tests/test_pronunciation_ko.py`](tests/test_pronunciation_ko.py)):
  - 전체화면에서 `F`(풀화면 전환), `C`/`B`(자막), `D`/`V`(더빙/보컬), `Z`/`X`/`S`(배속), `M`/방향키 등 키보드 단축키 입력 및 풀화면 전환 직후 리사이즈 합성 `mousemove`로 하단 컨트롤바가 불필요하게 나타나지 않고 실제 마우스 이동/호버 시에만 반응하도록 개선했습니다.
  - `184JF`(`일팔사제이에프`), `TOI-700d`, `K2-18b`, `HD 189733b`, `NGC 1275`, `2024YR4` 같은 행성·천체·구역 영숫자 기호를 물리 단위(`4K`, `60fps`, `100GB`, `35mm`, `HD 1080p`)와 오탐 없이 구분해 한 글자씩 정확하게 낭독하도록 `_stage_designations_and_codes()`를 추가했습니다.
- **천문·행성·과학 및 사진·삼각대 도메인 번역 정확도 · BPE 혼입 탐지 · 단음절 더빙 발음 정비** ([`core/infra/translation/terminology_ko.py`](core/infra/translation/terminology_ko.py), [`core/infra/translation/domain_context.py`](core/infra/translation/domain_context.py), [`core/infra/translation/glossary_extractor.py`](core/infra/translation/glossary_extractor.py), [`core/infra/translation/short_utterance_bypass.py`](core/infra/translation/short_utterance_bypass.py), [`core/infra/translation/script_bleed_ko.py`](core/infra/translation/script_bleed_ko.py), [`core/infra/translation/quality_gate.py`](core/infra/translation/quality_gate.py), [`core/infra/translation/prompt_utils.py`](core/infra/translation/prompt_utils.py), [`core/service/tts_dubbing_service.py`](core/service/tts_dubbing_service.py), [`core/service/summary_service.py`](core/service/summary_service.py), [`api/routers/media.py`](api/routers/media.py)):
  - 천문·행성 문맥(`Neptune`→`해왕성`, `Pluto`→`명왕성`, `Uranus/Saturn/Jupiter/Mars/Venus/Mercury`) 및 과학 원소·물질 상태(`hydrogen`→`수소` 역가드, `supercritical`→`초임계`, `superionic ice`→`초이온 얼음`, `rocky core`→`암석 핵`, `educated speculation`→`근거 있는 추측`)의 직역·AI 코드명 혼동을 1차 프롬프트·자동 용어집·2차 후처리·요약/제목/챕터까지 일관되게 방지·교정합니다.
  - 사진·삼각대 촬영 문맥(`tripod`, `hook`→`고리`, `knobs`→`조절 노브`, `lens hood`→`렌즈 후드`, `lens foot`→`렌즈 풋`, `retract`→`접다`, `silent mode`→`무음 모드`, `telephoto`→`망원`, `wet environment`→`습한 환경`, `extended exif/exit data`→`확장 EXIF 데이터`)과 Whisper 분절(`tri pod`, `Tele photo`, `sil ent`, `super critical`, `12,02 6`) 복구, 한글+영문소문자 BPE 혼입(`네ptune`, `트립odal`) 품질 게이트 감지를 추가했습니다.
  - 단독 허밍·간투사(`Mm-hmm.`/`Hmm.`/`음음.`)를 `음...`으로 일원화하고 한국어 TTS 정규화에서 단독 `음...`을 한 호흡 장음(`으음.`)으로 발화하도록 개선했습니다.
- **AI 더빙 팝오버 레이아웃 정비 & 클립보드 알림창 썸네일·`무시` 문구 개선** ([`ui/index.html`](ui/index.html), [`ui/style.css`](ui/style.css), [`ui/modules/clipboard-youtube.js`](ui/modules/clipboard-youtube.js), [`desktop_app.py`](desktop_app.py)):
  - `#liveHudTtsPopover`의 속도 선택창(`1.08x`) 잘림(`1.....`)과 가운데 몰림 현상을 해결하고 `성우·속도`/`음량` 2열 그리드 및 하단 1줄(`보컬 제거·BGM 유지` + `더빙 환경 설정…`) 배치로 공간을 정돈했습니다.
  - 데스크톱/앱 클립보드 알림창의 `취소`를 `무시`로 다듬고, 중복 `"YouTube 영상"` 문구 제거 및 기본 원격 미리보기 활성화(`oEmbed` + `mqdefault.jpg` keep-alive 고속 조회·캐시)로 **썸네일과 제목이 모두 확보된 뒤 중간 상태 없이 바로 팝업**이 뜨도록 개선했습니다(설정에서 끄기 시 무네트워크 로컬 배지 유지).
- **`start_snapplayer.bat` 실행 시 `desktop_app.py` 변경 자동 인계 재시작** ([`desktop_app.py`](desktop_app.py), [`tests/test_desktop_app.py`](tests/test_desktop_app.py)):
  - `--refresh` 경로에서 UI/백엔드만 변경된 경우 기존처럼 무깜빡이 인플레이스 새로고침을 수행하고, `desktop_app.py` 자체가 변경된 경우에는 `_launcher_changed_for_refresh()`가 차이를 감지해 별도 `--restart` 요구 안내 없이 자동으로 새 런처·창으로 안전 인계합니다.
- **상단 툴바 1줄 고정 · 2단 데크 메타 우선순위 맞춤(`닉네임·조회수` 1순위, 중복 시간 제외)** ([`ui/style.css`](ui/style.css), [`ui/index.html`](ui/index.html), [`ui/app.js`](ui/app.js), [`scripts/browser_e2e_smoke.mjs`](scripts/browser_e2e_smoke.mjs), [`tests/test_ui_live_work.cjs`](tests/test_ui_live_work.cjs)):
  - 최소 창 폭(`1000×660`)에서도 상단 `.player-media-bar`와 하단 2단 데크(`#liveStageActions` · `#playerBottomToolbar`)가 줄바꿈 없이 유지됩니다.
  - 1줄차 idle 단독 상태 점을 제거하고 더빙 버튼의 중복 점/라벨(`한국어 더빙`→`더빙`→`🎤`)을 정리했으며, 2줄차는 `◀/↻/▶` 및 단일 토글형 `끝 정지` 버튼을 먼저 축소하고 중복 재생시간을 빼 **`닉네임`·`조회수`(1순위) → `업로드일` → `화질`** 순으로 숫자 잘림 없이 동적 피팅(`fitLiveMediaMetaItems()`)합니다.
- **유튜브 공식 더빙(미처리) 선택 시 일반 자막 → 자동 생성 자막 우선 폴백 및 자막만 AI 생성 선택 지원** ([`core/infra/subtitle/extractor.py`](core/infra/subtitle/extractor.py), [`core/service/live_player_service.py`](core/service/live_player_service.py), [`ui/app.js`](ui/app.js), [`ui/index.html`](ui/index.html), [`tests/test_existing_subtitle_fastpath.py`](tests/test_existing_subtitle_fastpath.py)):
  - 유튜브 공식 더빙 오디오가 있을 때 목표 언어 **일반(수동) 자막**을 우선 로드하고, 없으면 **유튜브 자동 생성·번역 자막**으로 즉시 폴백해 `0자막` 상태를 없앴습니다. 또한 사용자가 공식 더빙은 그대로 들으면서 **자막만 앱 AI로 따로 생성**하거나 `교체` 메뉴에서 자막 소스만 전환할 수 있습니다.

---

## [0.5.1] - 2026-12-02

### 수정 (Fixed)
- **YouTube 공식 자막·더빙 선택창 저장 교정본 보존 및 취소(`X`/Esc) 분리 (P1)** ([`ui/app.js`](ui/app.js), [`ui/index.html`](ui/index.html), [`api/routers/media.py`](api/routers/media.py), [`api/routers/player.py`](api/routers/player.py), [`core/service/live/state_persistence.py`](core/service/live/state_persistence.py), [`core/infra/subtitle/source_profile.py`](core/infra/subtitle/source_profile.py)):
  - 기존 SQLite 작업(`saved_state`) 보유 시 3버튼 선택창(`이전 작업 이어보기` / `유튜브 공식 사용` / `앱 직접 생성`)과 `dismissValue=null`(`X`/Esc 취소 시 세션 미시작)을 도입하고, 소스 전환 시 DB 행을 삭제하지 않는 `skip_saved_restore` 경로를 분리했습니다.
- **YouTube 다운로드(`GET /download`) 미저장 화면 교정 누락 & SMI 트랙 언어 기록 수정** ([`api/routers/player.py`](api/routers/player.py), [`core/service/live/manager.py`](core/service/live/manager.py), [`core/infra/subtitle/extractor.py`](core/infra/subtitle/extractor.py)):
  - 직전 `POST /export`에서 확정한 파일 경로를 재사용해 다운로드 응답 해시가 내보내기 파일과 일치하도록 수정했고, `_pair_source_and_target_segments()`에 실제 `source_lang`/`target_lang`을 전달해 SMI 클래스(`ENCC`/`JPCC` 등)가 정확히 기록됩니다.
- **무모델 공식 자막 실행 · 비더빙 트랙 필터 · 더빙 실패 원음 복귀 · 풀화면 키보드 HUD 유지** ([`ui/app.js`](ui/app.js), [`core/infra/media/youtube_formats.py`](core/infra/media/youtube_formats.py)):
  - 번역 추론 없는 `preferTargetSubtitle` 경로는 로컬 번역 모델 설치 검사를 건너뛰며, `descriptive`/`commentary`/`음성 해설` 트랙을 더빙 후보에서 제외하고 더빙 오디오 오류 시 원음으로 자동 복귀합니다. 풀화면 HUD에서는 `:focus-visible` 키보드 초점을 유지하면서 포인터 클릭 잔여 포커스와 충돌하지 않게 개선했습니다.
- **혼용 라틴 언어 판별 · 수량 검수 정밀화 · 무발화 보컬 분리 스킵 & README 버전 표기 정리** ([`core/infra/translation/language_profiles.py`](core/infra/translation/language_profiles.py), [`core/infra/translation/quantity_check.py`](core/infra/translation/quantity_check.py), [`core/service/vocal_separation_service.py`](core/service/vocal_separation_service.py), [`README.md`](README.md), [`README.ko.md`](README.ko.md), [`README.ja.md`](README.ja.md)):
  - `mixed` 청크 내 `es`/`fr`/`de` 고유 단서 분리, 유럽식 소수점 쉼표(`1,5`) 및 번역문 수량 통누락 검출, 알려진 발화가 전혀 겹치지 않는 청크의 AI 보컬 분리 생략, README 3개 언어판 `v0.5.x` 표기 일원화를 반영했습니다.

---

## [0.5.0] - 2026-12-02

### 추가 (Added)
- **유튜브 공식 더빙·유튜버 제작 자막 감지 및 미처리/직접 생성 선택 모달** ([`core/infra/media/youtube_formats.py`](core/infra/media/youtube_formats.py), [`core/infra/media/youtube_resolver.py`](core/infra/media/youtube_resolver.py), [`core/infra/subtitle/extractor.py`](core/infra/subtitle/extractor.py), [`api/routers/media.py`](api/routers/media.py), [`api/routers/player.py`](api/routers/player.py), [`ui/app.js`](ui/app.js)):
  - 목표 언어의 유튜브 다국어 공식 더빙(`dubbed_audio_tracks`, `/api/media/youtube-audio?audio_lang=`) 및 자동 생성 자막을 제외한 유튜버 제작 공식 자막(`subtitles`, `prefer_target_subtitle`)이 감지되면 **유튜브 공식 그대로(미처리) 재생** 또는 **앱에서 직접 AI 생성**을 선택하는 모달을 제공합니다.
- **플레이어 2단 슬림 통합 데크 & 풀화면 플로팅 사이드바·즉시 전환 HUD** ([`ui/index.html`](ui/index.html), [`ui/app.js`](ui/app.js), [`ui/style.css`](ui/style.css)):
  - 기본/와이드/풀화면 공용 2단 컨트롤 데크(재생바·더빙·보컬제거 통합 캡슐·화질·배속·반복/쉐도잉·사이드바 토글)로 재구성하고, 초기화면(기본/와이드)에서도 하단 컨트롤 바가 상시 노출되어 설정 상태를 즉시 확인할 수 있습니다.
  - 풀화면에서 우측 사이드바를 영상/자막 축소 없는 오버레이 플로팅으로 전환하고, 우측 벽 호버 호출과 하단 컨트롤 HUD 간 지연·슬라이드 없는 즉시(Instant) 상호 배타 전환을 구현했습니다.
- **마우스 휠 클릭 풀화면 전환 & 실용 단축키 6종·단축키 허브 개편** ([`ui/app.js`](ui/app.js), [`ui/index.html`](ui/index.html)):
  - 영상 스테이지/플레이어 영역 마우스 휠(중클릭)로 풀화면/기본화면 전환을 지원하고, `D`(AI 더빙), `V`(보컬 제거), `Z`/`X`/`S`(배속 조절·초기화), `/`(자막 피드 검색), `Shift+←/→`(챕터 이동), `N`(구간 반복 횟수) 단축키 및 설정 단축키 탭 검색·카테고리 필터를 추가했습니다.

### 개선 (Improved)
- **보컬 제거 상태 더빙 중 배경음 덕킹 비적용 & 초기 오디오 기본값 정비** ([`ui/tts-dubber.js`](ui/tts-dubber.js), [`ui/modules/bgm-preserver.js`](ui/modules/bgm-preserver.js), [`ui/app.js`](ui/app.js)):
  - 보컬 제거가 켜진 상태에서는 원음 보컬 중복이 없으므로 AI 더빙 발화 중 추가 BGM 덕킹을 생략하고 믹서 UI/툴팁으로 현재 상태를 명확히 안내합니다. (최초 실행 기본값: 더빙 중 배경음 `15%`, 보컬 제거 `OFF`).

---

## [0.4.0] - 2026-12-02

### 추가 (Added)
- **다국어 혼용(`mixed`) 모드 및 Windows 시스템 언어 연동 자동 출력** ([`core/service/live_player_service.py`](core/service/live_player_service.py), [`core/service/pipeline_service.py`](core/service/pipeline_service.py), [`core/service/translation_helper.py`](core/service/translation_helper.py), [`core/infra/translation/language_profiles.py`](core/infra/translation/language_profiles.py)):
  - 다국어 혼용 영상에서 세그먼트별 언어를 판별해 목표 언어와 동일한 구간은 번역기를 거치지 않고 선택적으로 패스스루하며, Windows 시스템 로케일과 연동된 자동 출력 언어 선택 및 일본어·중국어·프랑스어 등 다국어 공통/언어별 파이프라인 분리를 구현했습니다.
- **영·일 단문 `O(1)` 번역 바이패스 & 유휴 GPU VRAM 자동 회수 (`gpu_idle_reclaimer`)** ([`core/infra/translation/short_utterance_bypass.py`](core/infra/translation/short_utterance_bypass.py), [`core/service/gpu_idle_reclaimer.py`](core/service/gpu_idle_reclaimer.py)):
  - 고빈도 감탄사/단문(전각 부호 `？/！/～`·존대/반말·용어집 가드 포함)을 LLM 큐 없이 `0ms` 즉시 치환하고, 동일 언어·무발화 구간에서는 `llama-server` 기동을 지연하며 유휴 GPU 모델(보조 `60s` / 주력 `180s`)을 자동 회수합니다.
- **개발자 전용 로컬 관제 대시보드 (`open_dev_dashboard.bat`)** ([`scripts/dev_dashboard.py`](scripts/dev_dashboard.py), 배포본 미포함).

### 개선 (Improved)
- **번역·더빙 효율화 & Supertonic-3 발화 길이 정밀 보정** ([`core/infra/translation/prompt_utils.py`](core/infra/translation/prompt_utils.py), [`core/infra/tts/supertonic_adapter.py`](core/infra/tts/supertonic_adapter.py)):
  - 더빙 ON 시 후속 무음 공백(최대 `0.65s`)을 반영한 1-Pass 길이 힌트(`spoken_budget`)와 Supertonic-3 초단음절·단문 2구간 길이 예측 모델로 영어 5장르(10분) 기준 총 번역 시간 `-19.1%`, 고배속(1.5x+) `-57.1%`, 예측 MAE `-55.0%`(`0.151s -> 0.068s`), 일본어 MAE `-64.8%`(`0.227s -> 0.080s`)를 달성했습니다.
- **`FireRedVAD` 희소 보컬 분리 & 중간 무손실 PCM WAV 직결** ([`core/service/vocal_separation_service.py`](core/service/vocal_separation_service.py), [`core/infra/media/vocal_separator.py`](core/infra/media/vocal_separator.py)):
  - 활성 발화 구간만 패킹해 `HTDemucs`를 실행하고 중간 부분 청크는 무손실 WAV + 메모리 NumPy PCM 크로스페이드(`_crossfade_wav_files`)로 병합해 GPU 분리 소요 시간을 최대 `-64.9%` 단축했습니다.

### 수정 (Fixed)
- **보이스제거 영상 전환 선점·실시간 재생 우선순위 스케줄링 & 프론트 이중 시작 차단** ([`core/runtime_env.py`](core/runtime_env.py), [`core/service/vocal_separation_service.py`](core/service/vocal_separation_service.py), [`core/service/summary_service.py`](core/service/summary_service.py), [`core/service/batch_queue_service.py`](core/service/batch_queue_service.py), [`api/routers/audio.py`](api/routers/audio.py), [`ui/modules/bgm-preserver.js`](ui/modules/bgm-preserver.js)):
  - 영상 전환 시 기존 음원 분리·FFmpeg 작업을 즉시 선점 취소(`preempt_other_active`, `~0.9ms`), 긴급 BGM(`bgm_ahead < 28s`) 2차 롤링 청크 `20s` 분할, 선행 자막(`15s`)·배경 요약/배치 큐 간 `wait_for_live_gpu_priority()` 상호 양보, 프론트 `startingInFlightKey` 중복 시작 차단 및 종료 6초 전 `350ms` 고속 폴링을 적용해 18초 프리뷰 이후 원음 재노출 병목을 해소했습니다.

---

## [0.3.2] - 2026-12-01

### 개선 (Improved)
- **해외·신규 사용자 온보딩, README 및 GitHub Pages 전면 개편** ([`README.md`](README.md), [`README.ko.md`](README.ko.md), [`README.ja.md`](README.ja.md), [`docs/index.html`](docs/index.html), [`docs/SETUP.md`](docs/SETUP.md)):
  - 영문·한국어·일본어 README 최상단에 제품 핵심 가치(이중 AI 자막 시청 · 인라인 교정 · 한국어 AI 더빙 · 하드섭 OCR), **Windows 최신 릴리스 ZIP 직접 다운로드 링크**, 실행 요구사항(`Lite ~6.82 GB` / `Standard ~11.75 GB` 및 모델 다운로드 전 즉시 `.srt`/`.smi` 재생 가이드) 및 메인 스크린샷 갤러리를 배치하고, 세부 엔진 목록은 접이식 섹션으로 정리했습니다.
  - [`docs/index.html`](docs/index.html)에 실제 앱 스크린샷 갤러리, 최신 ZIP 다운로드 버튼, GitHub 저장소 바로가기를 추가하면서 Google OAuth 투명성·개인정보/약관 안내를 그대로 유지했습니다.
- **배포 ZIP 내 이미지 동봉 및 상대 링크 정리** ([`scripts/build_dist.py`](scripts/build_dist.py), [`docs/SETUP.md`](docs/SETUP.md), [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)):
  - `docs/images/` 스크린샷을 클린 배포 패키지에 포함하고, ZIP에 미포함된 개발자 문서 링크(`ARCHITECTURE.md`, `MAINTENANCE.md`, `DEPLOYMENT.md`, `docs/reports/`)를 GitHub 원격 URL로 연결해 압축 해제 후 깨지는 링크를 제거했습니다.

---

## [0.3.1] - 2026-12-01

### 수정 (Fixed)
- **동시 저장·포터블 백업 리비전 역전 차단** ([`core/service/live/state_persistence.py`](core/service/live/state_persistence.py), [`core/infra/subtitle/portable_backup.py`](core/infra/subtitle/portable_backup.py)):
  - `persist_state()`가 단일 `_cond` 락 구간 안에서 스냅샷과 모노토닉 `_backup_revision`·교정 인덱스를 함께 캡처해 `export_portable_backup()`에 전달하도록 수정해, 락 해제 후 뒤늦게 완료된 구형 저장이 최신 리비전 번호를 달고 `.substream.json`을 덮어쓰는 경합을 차단했습니다.
  - `save_substream_backup()`이 `media.state_key`와 `writer_session_id`를 함께 기록해 동일 세션 내 역순 리비전 쓰기는 차단하고 앱 재시작 이후 신규 세션의 첫 교정은 정상 허용합니다.
- **특수문자(`[...]`) 포함 파일명 백업 아카이브 정리 & 삭제 실패 알림** ([`core/infra/subtitle/portable_backup.py`](core/infra/subtitle/portable_backup.py), [`api/routers/system.py`](api/routers/system.py), [`ui/modules/saved-and-cache.js`](ui/modules/saved-and-cache.js)):
  - `delete_substream_backup()`이 `Path.glob()` 대신 디렉터리 순회 리터럴 접두사 비교로 전환해 `clip [1080p].substream.saved-*.json` 같은 대괄호 포함 아카이브까지 빠짐없이 정리하고, 삭제 실패 파일 목록(`failed_files`)을 UI 경고 토스트까지 전달합니다.
- **영상 병합 비파괴 분리 · 배치 큐 SSE 원자 종료 · 런처/배포 가드 보완** ([`core/service/live/manager.py`](core/service/live/manager.py), [`core/service/batch_queue_service.py`](core/service/batch_queue_service.py), [`start_snapplayer.bat`](start_snapplayer.bat), [`scripts/build_dist.py`](scripts/build_dist.py)):
  - `mux_session_video()`가 임시 오프셋/편집본으로 세션·DB를 덮어쓰지 않도록 읽기 전용으로 전환했고, 배치 큐 워커 종료 시 스냅샷 발행과 구독자 종료를 동일 락으로 원자화했습니다.
  - `start_snapplayer.bat`가 `.snapplayer_installed` 복원 전 `scripts/setup_runtime.py --check`를 검증하며, `scripts/build_dist.py --clean`이 `build/`/`dist/`/`tmp/` 스테이징 경로의 반복 클린 빌드를 지원합니다.

---

## [0.3.0] - 2026-12-01

### 추가 (Added)
- **무콘솔 PyWebView 데스크톱 앱 & 핫리프레시** ([`desktop_app.py`](desktop_app.py), [`start_snapplayer.bat`](start_snapplayer.bat)): 창 상태 영구 저장, 서버/UI 코드 리비전 불일치 감지 토스트, 동일 창 안전 갱신(`--refresh`) 및 명시 재시작(`--restart`) 지원.
- **최소 용량 클린 배포 & 원클릭 설치 파이프라인** ([`scripts/build_dist.py`](scripts/build_dist.py), [`scripts/setup_runtime.py`](scripts/setup_runtime.py), [`install_snapplayer.bat`](install_snapplayer.bat)): `nvidia-smi` 기반 CUDA 12.4/CPU PyTorch 자동 설치, `ffmpeg`/`ffprobe`/`yt-dlp` 자동 점검, 첫 실행 기본 AI 모델 번들(`standard` / `lite`) 온보딩 구현.
- **중앙 다국어 인프라 (`SnapI18n`) 및 프로그램 정보 다국어 최적화** ([`ui/modules/i18n.js`](ui/modules/i18n.js), [`api/routers/system.py`](api/routers/system.py)): 시스템 로케일(`auto` → `ko`/`en`) 자동 판별, 설정 내 언어·지역 전환, 프로그램 정보·런타임 진단 다국어 표시.
- **YouTube 내 구독 일괄 배치 조회 & 선택형 Google OAuth PKCE** ([`api/routers/youtube_account.py`](api/routers/youtube_account.py), [`core/service/youtube_subscription_feed.py`](core/service/youtube_subscription_feed.py), [`ui/modules/channel-library.js`](ui/modules/channel-library.js)): Atom RSS + Data API v3 `videos.list` 1회 일괄 조회 최적화, 공식 다국어 제목(`localizations`) 지원, Windows DPAPI 로컬 토큰 암호화 및 OAuth 심사용 정적 웹 문서(`docs/index.html`, `privacy.html`, `terms.html`) 추가.
- **GitHub Actions CI & 실제 Chromium CDP Core E2E 스모크** ([`.github/workflows/ci.yml`](.github/workflows/ci.yml), [`scripts/browser_e2e_smoke.mjs`](scripts/browser_e2e_smoke.mjs), [`tests/test_browser_e2e.py`](tests/test_browser_e2e.py), [`tests/test_packaging_wheel.py`](tests/test_packaging_wheel.py)).
- **차세대 1~4순위 AI 파이프라인**: `HTDemucs v4` (20× 실시간) 음원 분리 및 더블버퍼 BGM 보존, `FireRedVAD ONNX` + `Word-Timeline SSOT`, `OnlineSpeakerClusterer` (`CAM++` 선비교 + `w2v2-L`) + `ArrivalOrderSpeakerCache`, 키프레임 `RapidOCR`/`VLM` 시각 맥락 추출, `IndexTTS 2.5` + 벡터 WSOLA 등시성 더빙, 통합 자막·TTS 발음 사전(`data/lexicon.db`).

### 수정 (Fixed)
- **GitHub Actions 영문 Windows CI 호환성 및 오프라인 안정성** ([`core/logger.py`](core/logger.py), [`core/infra/asr/speaker_gender_classifier.py`](core/infra/asr/speaker_gender_classifier.py), [`pyproject.toml`](pyproject.toml)):
  - `ensure_utf8_stdio()`로 비-UTF-8(`cp1252`) 콘솔에서의 `--help` `UnicodeEncodeError` 해결.
  - `pyproject.toml`에 `opencv-python-headless`, `rapidocr-onnxruntime`, `torchaudio` 누락 의존성 추가.
  - `HF_HUB_OFFLINE`·`TRANSFORMERS_OFFLINE` 환경에서 `Zenodo(w2v2)` 및 HF Hub 원격 다운로드를 즉시 차단하고 내장 음향 F0/MFCC 폴백으로 전환.
  - `en-US` 브라우저 E2E 로케일 고정 및 Windows `subprocess` UTF-8 파이프 디코딩(`encoding="utf-8", errors="replace"`) 보강.
- **문서·배포 관리 일원화**: 다국어 README(`README.md`, `README.ko.md`, `README.ja.md`), [`docs/SETUP.md`](docs/SETUP.md), [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/MAINTENANCE.md`](docs/MAINTENANCE.md), [`.env.example`](.env.example), [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) 전면 최신화.
