# 변경 이력 (Changelog)

SnapPlayer의 주요 버전별 변경 내역을 기록합니다.  
배포·빌드·릴리스 절차는 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)를 참고하세요.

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
