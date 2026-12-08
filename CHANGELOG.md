# 변경 이력 (Changelog)

SnapPlayer의 주요 버전별 변경 내역을 기록합니다.  
배포·빌드·릴리스 절차는 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)를 참고하세요.

---

## [0.6.0] - 2026-12-08

### 추가 · 개선 (Added & Improved)

- **저VRAM Index-9B 실행**. llama.cpp가 가용 VRAM에 맞춰 GGUF 레이어를 배치하고, CPU 더빙을 사용하는 경우 번역 슬롯 수를 줄이면서 대사 문맥을 확보합니다. [전후 비교](docs/reports/index9b-low-vram-2026-12-07/report.html)
- **영·일 첫 자막 준비**. 선택한 원음의 언어를 확인하고 ASR 모델을 로드한 뒤, VRAM과 RAM 여유가 있는 저VRAM CUDA 환경에서 번역 서버를 병렬로 준비합니다. [시작 방식 비교](docs/reports/index9b-startup-2026-12-07/report.html)
- **탐색바 호버 미니썸네일 프리뷰 (`X-2` 카드 UI) 및 챕터 툴팁 간소화** ([`core/infra/media/storyboard_extractor.py`](core/infra/media/storyboard_extractor.py), [`core/infra/media/youtube_formats.py`](core/infra/media/youtube_formats.py), [`api/routers/media.py`](api/routers/media.py), [`ui/modules/seek-preview.js`](ui/modules/seek-preview.js), [`ui/app.js`](ui/app.js), [`ui/index.html`](ui/index.html), [`ui/style.css`](ui/style.css)):
  - YouTube `sb*` 스토리보드(최대 320×180 해상도 상향·SSRF 호스트 검증 프록시 `/api/media/youtube-storyboard` · 64시트 LRU RAM 캐시)와 로컬 영상 키프레임 스킵(`-skip_frame nokey`) 5×5 타일 시트(`LocalStoryboardService`, `/api/media/local-storyboard`, 최대 256MB LRU)를 `#liveHudSeekTooltip`에 통합했습니다.
  - 중복 자막 상태(`#liveHudSeekTooltipStatus`) 및 공식 챕터 라벨을 제거하고, 썸네일 우하단 시간 알약 + 중앙 정렬 구분선 1줄 챕터 푸터(AI·요약 챕터만 `AI` 말머리 배지 표시)로 개편했습니다.
- **유튜브 공식 더빙·자막 무모달 자동 정책 및 오디오·자막 분리 전환 (`Dual Switcher`)** ([`core/domain/models.py`](core/domain/models.py), [`core/infra/repository/session_state_repo.py`](core/infra/repository/session_state_repo.py), [`api/routers/player.py`](api/routers/player.py), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/app.js`](ui/app.js)):
  - `SavedSessionState`·포터블 백업·API(`/api/player/sessions/{id}/audio-mode`, `/api/media/youtube/resolve`)에 마지막 사용 트랙(`audio_mode`) 저장·복원을 추가하고, `resolveYoutubeAutoTrackPlan()`으로 저장본은 즉시 이어보고 첫 재생 시 공식 더빙+자동자막이면 자막만 앱 AI 엔진으로 조합합니다.
  - 매번 모달을 띄우지 않고 6초 자동 닫힘 알림 칩(`#liveAutoPolicyChip`)으로 알리며, HUD 더빙 팝오버 3종 오디오 트랙 세그먼트(원어·유튜브 공식·앱 AI)와 `#liveSourcePopover` 자막 출처 전환을 분리 통합하고 설정(`#playerYoutubeTrackPolicy`: `auto`/`ai`/`prompt`)을 추가했습니다.
- **자막 배경 불투명도 HUD·설정 동기화(`0/35/65%`) & 플레이어 옵션 팝오버 폭 슬림화** ([`ui/tokens.css`](ui/tokens.css), [`ui/style.css`](ui/style.css), [`ui/index.html`](ui/index.html), [`ui/app.js`](ui/app.js), [`ui/locales/ko.js`](ui/locales/ko.js), [`ui/locales/en.js`](ui/locales/en.js), [`ui/locales/ja.js`](ui/locales/ja.js)):
  - 자막 박스의 `backdrop-filter` 유리 흐림 효과를 제거해 영상 가림과 합성 부담을 없애고, 기본 배경 불투명도를 `35%`로 조정했습니다.
  - HUD 자막 설정 팝오버(`#liveHudCaptionPopover`)와 전체 설정(`#settingsModal`)에서 **투명(0%) · 반투명(35%) · 진하게(65%)** 원클릭 프리셋과 `0~100%` 슬라이더가 양방향 실시간 동기화됩니다.
  - `.cp-caption-popover` (`328px`)를 비롯해 `.cp-tts-popover`, `.cp-speed-popover`, `.tts-mixer-popover`, `.quick-profile-popover`, `.cp-work-detail-popover` 폭을 `312~360px` 범위로 슬림화했습니다.
- **유튜브 오디오 섹션 실패 캐시 & 더빙 말투·속사 음절·청크 경계 종결 최적화** ([`core/infra/media/youtube_resolver.py`](core/infra/media/youtube_resolver.py), [`core/infra/translation/register_consistency.py`](core/infra/translation/register_consistency.py), [`core/service/translation_helper.py`](core/service/translation_helper.py), [`core/service/live_player_service.py`](core/service/live_player_service.py), [`core/infra/asr/word_stitcher.py`](core/infra/asr/word_stitcher.py), [`ui/tts-dubber.js`](ui/tts-dubber.js), [실측 보고서](docs/reports/optimization-benchmark-2026-12-07/report.html)):
  - `--download-sections` 빈 스트림 실패 포맷을 세션 내 기억해 병렬·시크 청크의 불필요한 `yt-dlp` 재실행을 차단하고, 더빙 축약 시 해체 질문·합쇼체 이탈 방지 및 속사(`≥1.35x`) 음절 보정을 적용했습니다.
  - 3줄 이하 한국어 자막의 절 중간 과분할과 `proximity`/`deadline` 조기 플러시를 막고, `split_committed_and_holdback_words` 확장 홀드백(~6.2s)으로 청크 경계 분절을 `10→3건`(-70%)으로 줄였습니다.
- **개발·배포 내부 운영 규약 및 테스트 스위트 정비** ([`AGENTS.md`](AGENTS.md), `tests/`):
  - 사용자가 수동으로 명시 요청하기 전까지 `scripts/build_dist.py` 스테이징 빌드 및 ZIP 아카이브 자동 생성을 실행하지 않도록 명문화하고, 분산되어 있던 테스트 스위트를 도메인별 20개 파일(`14` Python + `6` Node)로 통합했습니다.

### 수정 (Fixed)

- **콜드 스타트 유튜브 이어보기 실패·버튼 복귀 해결 및 고화질 2단계 승격** ([`core/infra/media/youtube_resolver.py`](core/infra/media/youtube_resolver.py), [`desktop_app.py`](desktop_app.py), [`ui/modules/channel-library.js`](ui/modules/channel-library.js), [`ui/app.js`](ui/app.js)):
  - WebView2 `inspect`에서 초기 로딩/광고(`pending`)와 라이브 방송(`unavailable`)을 분리하고 `900ms` 클릭 디바운스·`4.5s` 폴링/`syntheticFallback` 0s 폴백·`720p` 선컷오버 후 `1.4s` 원화질 승격 및 전체 오디오 캐시 폴백을 적용했습니다.
- **보컬 제거 일시정지 잔류음 차단 및 도메인·고유명사·더빙 말투 품질 보정** ([`ui/modules/bgm-preserver.js`](ui/modules/bgm-preserver.js), [`core/infra/translation/terminology_ko.py`](core/infra/translation/terminology_ko.py), [`core/infra/tts/pronunciation_ko.py`](core/infra/tts/pronunciation_ko.py)):
  - 보컬 제거 상태에서 영상 일시정지 시 WebAudio/스탠바이 보컬 노드로 원음 보컬이 미세하게 새어 나오던 잔류음을 차단했습니다.
  - 카메라·사진 분야 고유명사(`Fujifilm`/`Fuji` 등) 및 도메인 용어·말투 보존 가드를 보완했습니다.

---

## [0.5.5] - 2026-12-07

### 추가 · 개선 (Added & Improved)
- **YouTube 즉시 이어보기 · 순차 파이프라인 및 상단 통합 상태 표시** ([`ui/app.js`](ui/app.js), [`ui/modules/channel-library.js`](ui/modules/channel-library.js), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/modules/youtube-player.js`](ui/modules/youtube-player.js), [`core/service/vocal_separation_service.py`](core/service/vocal_separation_service.py)):
  - **AI 자막으로 이어보기** 시 영상·음성 스트림이 준비되면 즉시 전환하고, 이후 `원음 재생 → ① 음성인식 → ② 자막 → ③ 더빙 → ④ 보컬 제거` 순서대로 실시간 반영하며 활성화된 보컬 제거가 중간에 꺼지지 않도록 래치합니다.
  - 상단 **중단** 버튼 내부에 4단계 상태(`음성 · 자막 · 더빙 · 보컬`)를 추가 레이아웃 없이 통합 표시하고, 자막 선행 여유가 부족할 때는 보컬 분리가 GPU를 양보하도록 제어합니다.
  - 하단 화질 표기(`#liveQualityReadout`)·전환 상태(`.is-switching`) 및 1000px 이상 다중 폭 데크 레이아웃을 정비했습니다.
- **실시간 번역·음성인식·TTS 발음 품질 가드 강화** (`core/infra/translation/*`, `core/infra/tts/pronunciation_ko.py`, `core/infra/asr/language_detector.py`, `docs/QUALITY_MAINTENANCE.md`):
  - 주제 기반 다의어·다국어 용어 원장, 청크 이음매 문장·절 완결성, 수치·금융 식별자 검증, 말투 일관성 및 한국어 TTS 발음 규칙을 보완하고 5×15분 비교검수 보고서와 감사 스크립트를 추가했습니다.

### 수정 (Fixed)
- **첫 시도 이어보기 실패·무음 시작·HLS 폴백 동기화 및 자막 이동/보컬 제거 오류 수정** ([`desktop_app.py`](desktop_app.py), [`ui/tts-dubber.js`](ui/tts-dubber.js), [`ui/modules/channel-library.js`](ui/modules/channel-library.js), [`core/infra/media/stream_proxy.py`](core/infra/media/stream_proxy.py), [`ui/style.css`](ui/style.css), [`tests/conftest.py`](tests/conftest.py)):
  - WebView2 `--autoplay-policy=no-user-gesture-required` 및 `AudioContext` 자동 복구, `readyState >= 2` 대기 후 시크·오디오 동기화, HLS→분리 오디오 폴백 동적 추적, 저지연 프록시 오디오 로컬 폴백 보존으로 전환 직후 무음과 첫 시도 실패를 해결했습니다.
  - 자막 클릭 시 더빙 스킵·부분 구간 보컬 제거 미동작·파이프라인 `●더빙` 조기 완료 표기, `style.css` 하드코딩 색상 토큰, 오프라인 pytest 모델 캐시 경로(`MODELS_CACHE_DIR`)를 수정했습니다.

---

## [0.5.4] - 2026-12-05

### 추가 · 개선 (Added & Improved)
- **YouTube ↔ 플레이어 양방향 이어보기 고도화** ([`ui/modules/channel-library.js`](ui/modules/channel-library.js), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/modules/bgm-preserver.js`](ui/modules/bgm-preserver.js), [`desktop_app.py`](desktop_app.py), [`api/routers/media.py`](api/routers/media.py), [`api/routers/player.py`](api/routers/player.py)):
  - YouTube에서 **AI 자막으로 이어보기**를 누르면 버튼 옆에 준비, 영상·소리 로딩, 재생 위치 맞추기 상태를 표시합니다. 준비 중에도 YouTube에서 시청할 수 있고 같은 버튼으로 취소할 수 있습니다.
  - 일반 플레이어는 현재 시점을 재생할 수 있을 때 화면과 소리를 넘겨받습니다. 보컬 제거를 켜면 첫 반주가 준비될 때까지 원음이 재생되고, 반주로 전환한 뒤에는 더빙이 비는 구간에도 보컬 제거가 유지됩니다. 이어보기에 실패하면 YouTube 재생을 유지합니다.
  - 이어보기 직후 화면에 표시된 재생 위치부터 짧은 구간을 먼저 자막 처리하고, 준비 중 표시에도 자막 작업 시작 시각을 보여줍니다.
  - YouTube 쇼츠 조작 버튼 열에 파란 이어보기 아이콘을 추가했습니다. 일반 플레이어로 옮길 때 재생 위치를 전달하고, YouTube로 돌아갈 때는 같은 쇼츠를 엽니다.
  - YouTube 조작부 구조가 다르면 이어보기를 영상 오른쪽 하단의 조작부 위에 표시하고, 영상 안에 버튼을 표시하지 못하면 상단 영상 제목 옆에서 같은 기능을 사용할 수 있습니다.
- **플레이어 조작 · 우클릭 메뉴 · 처리바 · 자막 크기 통일** ([`ui/index.html`](ui/index.html), [`ui/app.js`](ui/app.js), [`ui/style.css`](ui/style.css), [`ui/locales/ko.js`](ui/locales/ko.js), [`ui/locales/en.js`](ui/locales/en.js), [`ui/locales/ja.js`](ui/locales/ja.js)):
  - 좌상단 **플레이어**·**YouTube**로 각 모드의 시청 화면에 돌아갑니다. 영상과 재생 위치는 두 모드의 영상 하단에서 **AI 자막으로 이어보기** 또는 **YouTube에서 이어보기**로 전달합니다. 두 버튼은 전체화면 왼쪽에 있습니다.
  - 재생 위치는 회색으로, 자막이 준비된 실제 구간은 파란색으로 표시합니다. 현재 위치 마커는 처리바 위에 표시하고 마우스를 올리면 해당 위치의 자막 처리 상태를 볼 수 있습니다.
  - 일반 플레이어에서 영상 위로 마우스 휠을 돌리면 볼륨이 조절됩니다. 자막과 배속 버튼의 휠 동작과 자막 패널 스크롤은 그대로 사용할 수 있습니다.
  - 일반 플레이어 영상 우클릭 메뉴(`#liveVideoContextMenu` · `Shift+F10`)에서 작은 창(PiP), 현재 시점 링크 복사, 현재 자막 복사, 문장 다시 듣기를 사용할 수 있습니다.
  - **더보기**에 자막 재작업, 자막 저장, 영상 병합과 다운로드 목록을 모았습니다. 번역 버튼에는 언어 쌍을 표시하고, 자막 작업 중에는 상단에서 중단할 수 있습니다.
  - 기본 창, 크기 조절·최대화, 와이드, 전체화면에서 자막 크기 설정을 공유합니다. 자막은 검은 여백을 제외한 실제 영상 높이에 맞춰 완만하게 커집니다.
  - 자막 패널 구분선과 여백을 절반으로 줄이고 드래그 영역은 유지했으며, 조작부 글자 크기와 강조를 정리해 YouTube 필터가 켜지면 녹색 점을 표시하고 자막 피드에서는 현재 줄과 포커스가 있는 줄의 편집 도구를 강조합니다.

### 수정 (Fixed)
- **로컬 재생 준비·포커스 테두리 및 UI 계약 테스트 동기화** ([`ui/app.js`](ui/app.js), [`ui/style.css`](ui/style.css), [`tests/test_server_api.py`](tests/test_server_api.py)):
  - 로컬 파일을 열면 영상이 준비되는 대로 재생하며 미리보기 준비가 늦어도 재생 요청을 유지하고, 더빙 준비 중에는 원래 영상부터 재생합니다.
  - YouTube처럼 영상과 오디오를 따로 불러올 때 볼륨 조절부 전체에 표시되던 파란 테두리를 없앴습니다.
  - PiP 우클릭 메뉴(`#livePipMenuBtn`) 및 `<video id="liveVideo">` `tabindex="0"` 전환에 맞춰 [`tests/test_server_api.py`](tests/test_server_api.py) 계약을 동기화했습니다.

---

## [0.5.3] - 2026-12-03

### 추가 · 개선 (Added & Improved)
- **다운로드 · 내보내기**: 자막 저장과 영상 병합을 시작하면 작업 목록에서 대기·처리 상태와 결과를 확인할 수 있습니다. `더보기`와 `내보내기`에서 목록을 다시 열어 데스크톱 앱은 저장 폴더를 열고, 브라우저는 파일을 다운로드할 수 있습니다.
- **인라인 `YouTube 홈 ↔ 자막 플레이어` 단일 스테이지 융합 및 내장 WebView2 실탐색** ([`desktop_app.py`](desktop_app.py), [`ui/index.html`](ui/index.html), [`ui/channel-library.css`](ui/channel-library.css), [`ui/modules/channel-library.js`](ui/modules/channel-library.js), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/app.js`](ui/app.js), [`tests/test_desktop_app.py`](tests/test_desktop_app.py), [`tests/test_channel_library_ui.cjs`](tests/test_channel_library_ui.cjs)):
  - 별도 `YouTube 탐색` 모달(`dialog.channel-library`)을 폐지하고, 메인 플레이어 스테이지(`#playerGrid`) 내부에서 실제 `youtube.com` 피드·검색 탐색(`#youtubeHomeView`)과 AI 자막 플레이어가 한 화면으로 전환되도록 통합했습니다.
  - **YouTube 모드 1줄 통합 툴바**: YouTube 홈 모드 진입 시(`#playerWorkspace.is-youtube-home`) 플레이어 전용 상단 컨트롤을 접고 `#youtubeHomeBar`(`◀` · `▶` · `↻` · `홈` · 영상 제목/상태 · `AI 자막으로 이어보기` · `🛡 필터 ON`/`필터 OFF` · `↗`)를 최상단 1줄에 통합해 중복 2줄 툴바와 읽기 전용 URL 상자를 제거했습니다.
  - 메인 `WebView2`와 동일 `UserDataFolder`(`data/webview_profile`)를 공유하는 자식 `WebView2`에서 YouTube 자체 플레이어로 시청할 수 있으며, YouTube 재생 중 플레이어 화면으로 전환했다가 다시 YouTube로 돌아오면 자동으로 이어서 재생합니다. 일반 영상은 `AI 자막으로 이어보기`와 `YouTube에서 이어보기`로 재생 위치와 재생·일시정지 상태를 이어받습니다.
  - 외부 브라우저 열기(`↗`)가 WinForms STA 스레드에서 OS 기본 웹 브라우저(`UseShellExecute` / `open`)를 직접 실행하도록 개선하고 URL 검증을 강화했습니다.
  - YouTube 자체 전체화면은 현재 모니터를 채우며, 전체화면 해제 시 SnapPlayer 창의 이전 크기와 위치로 돌아옵니다.
  - YouTube 와이드 모드에서 영상 양옆의 앰비언트 조명을 숨깁니다. 광고 브레이크 요청에는 파싱 가능한 빈 JSON을 반환해 본영상 시작이 빈 응답 오류로 지연되는 경로를 줄입니다.
  - 내장 YouTube에서 본영상 재생 정보와 초기 플레이어 설정의 광고 슬롯 및 광고 전용 요청을 필터링합니다. 재생기에 남은 광고는 건너뛰고, 버튼이 없는 경우 본영상과 분리된 광고 타임라인만 끝으로 이동합니다.
  - 상단 모드 전환 토글 버튼(`#openYoutubeExplore`: `YouTube` ↔ `플레이어`/`영상으로`)을 양 모드 모두 **좌측 끝 고정 앵커**로, 설정 버튼(`#tabSettingsBtn`)을 **우측 끝 고정 앵커**로 배치해 전환 시 버튼 이동을 없애고, `[hidden]` 속성 가드로 홈 피드 내 불필요한 필터 토글 노출을 차단하며, 커스텀 툴팁이 내장 YouTube 네이티브 레이어 위로 겹쳐 잘리지 않도록 상단·좌우 우선 배치 로직을 보강했습니다. 채널 프로필 메뉴에서도 인앱 탐색(`SnapPlayer에서 채널 열기`)을 지원합니다.
  - 상단 드롭다운·모달이 열릴 때 `.youtube-home-stage` 내측 경계(`clientLeft`/`clientTop`)에 맞춰 자식 `WebView2`를 정렬하고 무손실 PNG `CapturePreviewAsync` 스냅샷(`.youtube-home-snapshot`)을 배경에 유지해 경계선 깜빡임이나 흐림 없이 팝업이 겹치도록 개선했습니다.
  - **설정 → 일반 → 시작 화면**(`플레이어 대기 화면 (기본값)` / `YouTube 홈 화면`)과 빈 화면 1클릭 `[YouTube 홈]` 버튼(`#emptyYoutubeBtn`), 내장 WebView2 Google 로그인 시 Windows 보안 패스키(WebAuthn) 팝업 오류 회피 가드(`disableEmbeddedPasskeys`)를 추가했습니다.
- **확장형 다국어 로케일 레지스트리(`SnapI18n`) 및 일본어(`ja`) UI 풀 로컬라이제이션** ([`ui/modules/i18n.js`](ui/modules/i18n.js), [`ui/locales/ko.js`](ui/locales/ko.js), [`ui/locales/en.js`](ui/locales/en.js), [`ui/locales/ja.js`](ui/locales/ja.js), [`ui/index.html`](ui/index.html), [`ui/app.js`](ui/app.js), [`ui/modules/media-io.js`](ui/modules/media-io.js), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/modules/model-manager.js`](ui/modules/model-manager.js), [`tests/test_i18n.cjs`](tests/test_i18n.cjs), [`tests/test_review_p1_p2_ui.cjs`](tests/test_review_p1_p2_ui.cjs), [`tests/test_dist_packaging.py`](tests/test_dist_packaging.py)):
  - 코어 레지스트리(`registerLocale`, `getSupportedLocales`, `onChange`, `[data-i18n-locale-select]`)와 개별 로케일 팩(`ko.js`, `en.js`, `ja.js`) 구조로 분리해 `한국어`·`English`·`日本語` 3개 언어를 100% 1:1 키·플레이스홀더 정합성으로 지원하고 시스템 언어(`auto`) 자동 감지를 제공합니다.
  - 설정 모달 전체 탭, 상단 헤더/메뉴, 하단 HUD·팝오버, 자막 모양 실시간 미리보기, AI 더빙 성우 선택창, 모델 카탈로그(22종)·ASR 프리셋(10종), 모든 알림/대화상자에 `snapplayer:langchange` 실시간 재동기화를 연결했습니다.
- **실행 워크플로우 GIF 및 미디어 세션 경계 분리** ([`docs/images/demo-workflow.gif`](docs/images/demo-workflow.gif), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`docs/index.html`](docs/index.html)):
  - 개인정보·OS 크롬을 제외한 순수 앱 워크플로우 GIF(`docs/images/demo-workflow.gif`)를 추가하고 랜딩 자산에 버전 캐시 쿼리(`?v=0.5.3`)를 반영했습니다.
  - [`ui/app.js`](ui/app.js)에서 YouTube 트랙 선택·모달 확정·공식 더빙 오디오 전환·세션 교체 진입점(`loadAndStartLiveVideo`)을 독립 [`ui/modules/media-session.js`](ui/modules/media-session.js) 모듈로 분리했습니다.

### 수정 (Fixed)
- **내장 YouTube 모드 재생 지연 병목 및 초기 SABR 강제 대기(2~4초) 해결** ([`desktop_app.py`](desktop_app.py), [`ui/modules/channel-library.js`](ui/modules/channel-library.js), [`tests/test_channel_library_ui.cjs`](tests/test_channel_library_ui.cjs), [`tests/test_desktop_app.py`](tests/test_desktop_app.py)):
  - **응답·스트림·DOM·IPC 오버헤드 제거**: `Response.json()`/`text()` 직통 고속 경로와 무변경 문서 원본 바이트 직통 전달, `/get_watch` 배열 정규식 점프 스캔·`multipart/mixed` 파트 단위 즉시 방출, `XHR.responseText` 원문 캐싱, 일반 재생 중 `#movie_player` `class` 감시 분리 및 live `HTMLCollection` 기반 O(1) 알림 감시, 호스트(`_push_youtube_home_state` 동일 리비전 중복 푸시 차단)·UI(`syncYoutubeHomeBrowser` 동일 페이로드 생략) 중복 IPC 억제를 적용했습니다.
  - **SABR 초기 재생 2~4초 지연 복구**: 광고 필터 사용 시 첫 SABR 미디어 요청(`googlevideo.com/videoplayback?rn=1`)이 128B `backoffTimeMs` 스톨을 반환해 본영상 시작이 지연되던 문제를 `/instream/ad_status.js` 200 응답(`window.google_ad_status = 1;`)과 `installSabrDelayRecovery()`(`onSnackbarMessage` 감지 즉시 `eAFgAQ` 등 폴백으로 재요청하며, 라이브·로그인 필요·CAPTCHA·Premium·무필터 재시도는 제외)로 해결했습니다.
- **작업 트리 심층 리뷰 후속 수정**
  - 실시간 자막 교정을 겹치는 인식 구간에서 보호하고, SQLite와 포터블 백업에 문장별 언어와 교정 상태를 보존합니다. 장편 자막 복원은 저장한 목록을 그대로 읽으며, 더빙 축약은 문장에 지정된 원어를 우선합니다.
  - 같은 제목의 서로 다른 영상과 병렬 병합에 별도 경로를 사용합니다. 새 내보내기 다운로드는 재생 세션이나 앱을 종료해도 보존 기간 내에 다시 받을 수 있고, 새로고침 중 완료를 확인하지 못한 작업은 목록에 표시합니다.
  - YouTube의 이전 화면 알림을 무시하고, 역방향 이어보기는 탐색·재생이 실제 적용된 뒤 완료합니다. 내장 브라우저가 실패하면 다시 열 수 있고, 광고 필터는 재생 응답을 스트림으로 읽는 경우에도 작동합니다.
- **v0.5.2 리뷰 후속 P1·P2 및 다국어·런처 정밀 보완** ([`core/service/live/state_persistence.py`](core/service/live/state_persistence.py), [`core/service/live_player_service.py`](core/service/live_player_service.py), [`api/routers/player.py`](api/routers/player.py), [`ui/modules/media-session.js`](ui/modules/media-session.js), [`ui/app.js`](ui/app.js), [`core/infra/translation/quantity_check.py`](core/infra/translation/quantity_check.py), [`core/infra/tts/pronunciation_ko.py`](core/infra/tts/pronunciation_ko.py), [`core/infra/translation/language_profiles.py`](core/infra/translation/language_profiles.py), [`start_snapplayer.bat`](start_snapplayer.bat)):
  - **P1**: 재처리 세션에서 자동저장 전 첫 수동 편집(`patch_segments`) 시에도 기존 `base_key` 사용자 교정본을 덮어쓰지 않도록 리비전 키(`_pinned_revision_key`)를 고정하고, 다른 출력 언어에서 과거 교정본을 이어볼 때 저장 `target_lang`(`_restored_target_lang`)이 변질되지 않도록 보존했습니다.
  - **P2**: 일본어·중국어(`ja`/`zh`) 출력 환경에서도 로컬 번역 모델 없이 기존 한/영 `.smi`/`.srt` 사이드카가 즉시 동작하도록 세션 전용 `sourceLangOverride`/`targetLangOverride` 및 `.smi` 이중 자막 자동 재파싱을 적용했습니다.
  - **P2**: 만료·미존재 `artifact_id` 다운로드/병합 요청 시 HTTP `410`을 엄격 반환하고, 유튜브 공식 자막 선택 시 자동 자막 폴백(`allowAutoCaptions: true`)과 `livePlaybackToken`·`hideYouTubeBootOverlay()` 소유권 가드, `?t=`/`&start=`/`#t=` 시작 시점 보존을 수정했습니다.
  - 프랑스어 소수점(`0,125 kg`)·공백 천단위(`1 500 mètres`) 수량 검증, `2024 AI 산업` 연도 소행성 TTS 오독 방지, `es`/`en` 단문 언어 판별 정확도, `start_snapplayer.bat --console --no-restart` 인자 전달을 보완했습니다.

### 제거 · 정리 (Removed)
- **중복 YouTube 탐색 모달 탭 및 Google OAuth 구독 피드 백엔드 제거**:
  - 내장 `YouTube 홈`이 탐색·구독·검색을 직접 제공함에 따라 중복되던 `즐겨찾기`·`내 구독`·`검색 결과`·`최근 재생` 모달 탭과 `api/routers/youtube_account.py`, `core/service/youtube_subscription_feed.py`, `/api/media/youtube/channel-uploads`, `/api/media/youtube/search`를 제거했습니다(자막 기록·시청 위치 관리는 `#recentVideosMenu`·`#savedVideosModal`이 유지).
- **빈 화면 `샘플 체험 (0 GB)` UI·API·에셋 및 `D:\SnapPlayer` 미러링 폐기**:
  - 빈 플레이어 화면을 `[파일 열기]`·`[링크 붙여넣기]`·`[YouTube 홈]` 3버튼으로 정리하고 `/api/media/demo-sample` 및 `ui/samples/`와 로컬 별도 배포 미러링 경로(`D:\SnapPlayer`)를 제거했습니다.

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
- **YouTube 내 구독 일괄 배치 조회 & 선택형 Google OAuth PKCE** (`api/routers/youtube_account.py`, `core/service/youtube_subscription_feed.py`, [`ui/modules/channel-library.js`](ui/modules/channel-library.js) — OAuth 백엔드는 v0.5.3에서 인라인 `YouTube 홈` 통합으로 제거): Atom RSS + Data API v3 `videos.list` 1회 일괄 조회 최적화, 공식 다국어 제목(`localizations`) 지원, Windows DPAPI 로컬 토큰 암호화 및 OAuth 심사용 정적 웹 문서(`docs/index.html`, `privacy.html`, `terms.html`) 추가.
- **GitHub Actions CI & 실제 Chromium CDP Core E2E 스모크** ([`.github/workflows/ci.yml`](.github/workflows/ci.yml), [`scripts/browser_e2e_smoke.mjs`](scripts/browser_e2e_smoke.mjs), [`tests/test_browser_e2e.py`](tests/test_browser_e2e.py), [`tests/test_packaging_wheel.py`](tests/test_packaging_wheel.py)).
- **차세대 1~4순위 AI 파이프라인**: `HTDemucs v4` (20× 실시간) 음원 분리 및 더블버퍼 BGM 보존, `FireRedVAD ONNX` + `Word-Timeline SSOT`, `OnlineSpeakerClusterer` (`CAM++` 선비교 + `w2v2-L`) + `ArrivalOrderSpeakerCache`, 키프레임 `RapidOCR`/`VLM` 시각 맥락 추출, `IndexTTS 2.5` + 벡터 WSOLA 등시성 더빙, 통합 자막·TTS 발음 사전(`data/lexicon.db`).

### 수정 (Fixed)
- **GitHub Actions 영문 Windows CI 호환성 및 오프라인 안정성** ([`core/logger.py`](core/logger.py), [`core/infra/asr/speaker_gender_classifier.py`](core/infra/asr/speaker_gender_classifier.py), [`pyproject.toml`](pyproject.toml)):
  - `ensure_utf8_stdio()`로 비-UTF-8(`cp1252`) 콘솔에서의 `--help` `UnicodeEncodeError` 해결.
  - `pyproject.toml`에 `opencv-python-headless`, `rapidocr-onnxruntime`, `torchaudio` 누락 의존성 추가.
  - `HF_HUB_OFFLINE`·`TRANSFORMERS_OFFLINE` 환경에서 `Zenodo(w2v2)` 및 HF Hub 원격 다운로드를 즉시 차단하고 내장 음향 F0/MFCC 폴백으로 전환.
  - `en-US` 브라우저 E2E 로케일 고정 및 Windows `subprocess` UTF-8 파이프 디코딩(`encoding="utf-8", errors="replace"`) 보강.
- **문서·배포 관리 일원화**: 다국어 README(`README.md`, `README.ko.md`, `README.ja.md`), [`docs/SETUP.md`](docs/SETUP.md), [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/MAINTENANCE.md`](docs/MAINTENANCE.md), [`.env.example`](.env.example), [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) 전면 최신화.
