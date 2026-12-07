# SnapPlayer 배포 · 릴리스 관리 가이드

이 문서는 SnapPlayer의 **버전 일원화, 최소 용량 클린 배포판 빌드, 런타임 자동 설치, GitHub Actions CI 검증, 릴리스 아카이브·GitHub Pages 공개 관리** 절차를 정리합니다.

---

## 1. 버전 관리 단일 진실 공급원 (SSOT)

- **원천 파일**: [`pyproject.toml`](../pyproject.toml) → `[project] version` (현재 `0.5.5`)
- **런타임 전파 경로**: [`config.py`](../config.py)의 `APP_VERSION`이 소스 체크아웃에서는 `pyproject.toml`을, `wheel` 설치 환경에서는 `importlib.metadata.version("snapplayer")`를 읽어 [`server.py`](../server.py) (`FastAPI.version`), `GET /api/system/info` ([`api/routers/system.py`](../api/routers/system.py)), UI **설정 → 프로그램 정보** 탭에 자동 반영합니다.
- **버전 승격 정책**: [`AGENTS.md`](../AGENTS.md)(배포 미포함 내부 규약)의 SemVer 배치 기준에 따라 배포 단위로 `PATCH`/`MINOR`를 자동 승격하고, 공개된 태그·ZIP은 덮어쓰지 않고 새 버전으로 게시합니다.
- 새 릴리스 준비 시 아래 2곳만 버전을 갱신합니다:
  1. [`pyproject.toml`](../pyproject.toml) (`version = "x.y.z"`)
  2. [`CHANGELOG.md`](../CHANGELOG.md) 및 `README*.md` 배지·안내

---

## 2. 최소 용량 클린 배포본 빌드 (`scripts/build_dist.py`)

[`scripts/build_dist.py`](../scripts/build_dist.py)는 `.venv/`, `data/` 내 대용량 모델·캐시·DB·내장 WebView2 프로필(`data/webview_profile/`)·`.env`, `tests/`, `.git/`을 제외하고 순수 실행 코드와 런처만 추출합니다.

### 포함 및 제외 항목

| 구분 | 대상 |
| :--- | :--- |
| **루트 실행 파일 (`ROOT_FILES`)** | `cli.py`, `config.py`, `console_launcher.py`, `desktop_app.py`, `server.py`, `pyproject.toml`, `.env.example`, `install_snapplayer.bat`, `start_snapplayer.bat`, `README*.md`, `CHANGELOG.md`, `THIRD_PARTY_NOTICES.md` |
| **패키지·UI 디렉터리 (`COPY_DIRS`)** | `api/`, `core/`, `ui/`, `docs/images/` (`__pycache__`, `*.pyc` 자동 제외) |
| **보조 문서·스크립트 (`EXTRA_FILES`)** | `docs/SETUP.md`, `scripts/setup_runtime.py` |
| **빈 데이터 골격 (`EMPTY_DATA_DIRS`)** | `data/models/`, `data/output/`, `data/runtime/bin/` |
| **완전 제외** | `.venv/`, `data/*.db`, `data/models/*`, `data/youtube_cache/`, `data/webview_profile/`, `.env`, `logs/`, `tests/`, `AGENTS.md`, `open_dev_dashboard.bat`, `scripts/dev_dashboard.py` |

### 빌드 명령어

> [!NOTE]
> [`AGENTS.md`](../AGENTS.md) 운영 규약에 따라 `scripts/build_dist.py` 스테이징 빌드와 `--zip` 아카이브 생성은 **사용자가 수동으로 명시 요청한 릴리스 작업 시에만** 실행하며, 평소 개발·커밋 흐름에서는 자동 생성하지 않습니다.

```powershell
# 공개 GitHub Release용 클린 배포본 + ZIP (수동 릴리스 시에만 실행)
.venv\Scripts\python.exe scripts\build_dist.py --target build\SnapPlayer-v0.5.5-stage --clean --zip build\SnapPlayer-v0.5.5-win64-src.zip
```

> [!WARNING]
> `--clean` 옵션은 스테이징 폴더 내부 내용만 초기화하며, [`scripts/build_dist.py`](../scripts/build_dist.py)의 `_is_unsafe_clean_target()` 안전 가드가 **`.git`·`.venv`·`tests`가 있거나 사용자 파일이 들어 있는 `data/` 폴더, 배포 표식 파일(`.snapplayer-dist`)이 없는 기존 설치 폴더**에 대한 `--clean` 실행을 자동 차단합니다. 이미 `.venv`·모델·DB가 설치된 기존 폴더(예: `C:\SnapPlayer`)를 업데이트할 때는 아래처럼 새 스테이징 폴더에 먼저 빌드한 뒤 코드·문서만 덮어쓰기(overlay)하세요.

### 기존 설치 폴더 무중단 코드 동기화 예시

```powershell
# 1) 스테이징 클린 빌드
.venv\Scripts\python.exe scripts\build_dist.py --target build\dist_stage --clean

# 2) data/, .venv/ 는 보존하고 소스·리소스만 반영
robocopy build\dist_stage C:\SnapPlayer /E /XD .venv data __pycache__
```

---

## 3. 대상 PC 설치 · 런타임 자동 복구 흐름

1. 사용자가 압축 해제 후 [`install_snapplayer.bat`](../install_snapplayer.bat) 또는 [`start_snapplayer.bat`](../start_snapplayer.bat) 실행
2. `install_snapplayer.bat`가 `uv` 또는 `py -3.12`/`py -3.11`로 `.venv` 생성 → `nvidia-smi` 감지 시 CUDA 12.4 `torch`·`torchaudio`(미감지 시 CPU 버전) 설치 → `pip install -e .` 실행
3. [`scripts/setup_runtime.py`](../scripts/setup_runtime.py)가 `PATH` 또는 `data/runtime/bin/`의 `ffmpeg.exe`, `ffprobe.exe`, `yt-dlp.exe`를 점검·자동 다운로드
4. 앱 첫 실행 시 빈 `data/models/`가 감지되면 UI 온보딩 모달이 **`표준 AI 패키지` (`standard`, 10GB+ VRAM)** 또는 **`경량 AI 패키지` (`lite`, 4GB+ VRAM)** 일괄 다운로드를 안내 (`ModelManagerService`)

---

## 4. 배포 전 품질 게이트 & GitHub Actions CI

모든 릴리스 커밋은 [`SnapPlayer CI`](../.github/workflows/ci.yml) 양쪽 Job이 모두 녹색(`success`)이어야 합니다.

| CI Job | 실행 환경 | 검증 항목 |
| :--- | :--- | :--- |
| **`Frontend JS Syntax & Node UI Tests`** | `ubuntu-latest`, Node 22 | `ui/*.js`, `ui/modules/*.js` 전수 `node --check` + `node --test tests/*.cjs` (프론트엔드 UI 단위 테스트 일체) |
| **`Windows Python, Wheel Packaging & Browser E2E`** | `windows-latest`, Python 3.12, `HF_HUB_OFFLINE=1` | `choco install ffmpeg`, `pip install -e .[dev]`, `python -m pytest -q --tb=short` (Wheel 격리 기동, 클린 배포 빌드, Chromium CDP Core E2E 및 전체 백엔드 회귀 테스트) |

로컬에서 CI와 동일한 오프라인 조건으로 사전 검증하려면:

```powershell
$env:HF_HUB_OFFLINE='1'; .venv\Scripts\python.exe -m pytest -q tests/test_dist_packaging.py tests/test_packaging_wheel.py tests/test_browser_e2e.py
Get-ChildItem ui\*.js, ui\modules\*.js, ui\locales\*.js | ForEach-Object { node --check $_.FullName }
node --test tests\*.cjs
```

---

## 5. GitHub Release & GitHub Pages 배포 체크리스트

### A. 공개 릴리스 태그 및 아카이브 게시

1. `CHANGELOG.md`와 `pyproject.toml` 버전 확인 및 `main` 브랜치 CI 통과 확인
2. 공개용 클린 ZIP 생성(`data/`, `.env`, `data/webview_profile/` 미포함 재확인)
3. 태그 생성 및 GitHub Release 게시:

```powershell
git tag -a v0.5.5 -m "SnapPlayer v0.5.5"
git push origin v0.5.5
gh release create v0.5.5 build\SnapPlayer-v0.5.5-win64-src.zip --title "SnapPlayer v0.5.5" --notes-file CHANGELOG.md
```

### B. GitHub Pages 프로젝트 공개 웹 문서

- 정적 웹 자산 위치: [`docs/index.html`](index.html), [`docs/privacy.html`](privacy.html), [`docs/terms.html`](terms.html), [`docs/assets/snapplayer-logo-120.png`](assets/snapplayer-logo-120.png)
- GitHub 저장소 **Settings → Pages**에서 `Deploy from a branch` · `main` / `/docs`를 활성화하면 `https://tlwh1.github.io/SnapPlayer/` 경로로 즉시 서빙됩니다.
