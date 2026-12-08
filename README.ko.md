# SnapPlayer

**v0.6.0 · 작성자: SnapSketch** · [English](README.md) · **한국어** · [日本語](README.ja.md)

[![SnapPlayer CI](https://github.com/tlwh1/SnapPlayer/actions/workflows/ci.yml/badge.svg)](https://github.com/tlwh1/SnapPlayer/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/tlwh1/SnapPlayer?label=Windows%20ZIP%20%EB%8B%A4%EC%9A%B4%EB%A1%9C%EB%93%9C)](https://github.com/tlwh1/SnapPlayer/releases/latest)
![Platform](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D6)
![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12-3776AB)
![Status](https://img.shields.io/badge/Status-Active%20Development%20(Pre--1.0)-f59e0b)

> **영어·일본어 등 해외 영상을 한국어 이중 자막으로 보다가, 같은 화면에서 문장을 클릭해 이동·교정하고 필요할 때 배경음을 살린 한국어 AI 더빙까지 바로 켜는 Windows 로컬 미디어 스튜디오입니다.**
>
> *개발 진행 중 (`v0.6.x` Pre-1.0): 정식 `1.0.0` 출시 전까지 기능과 기본 설정이 빠르게 개선·변경될 수 있습니다.*

**[Windows 최신 ZIP 다운로드](https://github.com/tlwh1/SnapPlayer/releases/latest)** · **[1분 설치 · 첫 실행 가이드](docs/SETUP.md)** · **[제품 소개 페이지](https://tlwh1.github.io/SnapPlayer/)**

*Windows 10/11 · Python 3.11/3.12 · Edge WebView2 지원. 대용량 AI 모델을 받기 전에도 기존 `.srt`/`.smi`가 있는 로컬 영상이나 **`YouTube 홈`**의 대상 언어 공식 자막 영상으로 플레이어·편집·내보내기를 즉시 사용할 수 있으며, 무자막 영상의 AI 생성은 선택형 번들(`Lite ~6.82 GB` / `Standard ~11.75 GB`) 설치 후 동작합니다.*

![SnapPlayer 실시간 자막 플레이어 워크플로우: 이중 자막, 문장 클릭 이동, 인라인 실시간 교정](docs/images/demo-workflow.gif)

---

## 🚀 1분 설치 & 바로 시작하기 (Windows 10/11)

### 준비 사항
- **OS**: Windows 10 / 11 (64-bit)
- **Python**: **3.11 또는 3.12** ([python.org](https://www.python.org/downloads/windows/) 또는 `uv`) + **Microsoft Edge WebView2 Runtime**
- **하드웨어**: NVIDIA CUDA GPU 권장 (CPU/무VRAM 전용 경로인 `Parakeet v3`, `FireRedVAD`, `Supertonic-3`도 동작)

### 방법 A — 배포 ZIP으로 바로 실행 (권장)
1. **[GitHub Releases](https://github.com/tlwh1/SnapPlayer/releases/latest)** 에서 최신 `SnapPlayer-v*-win64-src.zip`을 받아 압축을 풉니다(예: `C:\SnapPlayer`).
2. 루트의 [`install_snapplayer.bat`](./install_snapplayer.bat)을 1회 실행하면 `.venv` 생성, NVIDIA CUDA 12.4(또는 CPU) PyTorch 설치, 의존성 설치, `ffmpeg`/`ffprobe`/`yt-dlp` 자동 점검([`scripts/setup_runtime.py`](./scripts/setup_runtime.py))이 한 번에 끝납니다.
3. [`start_snapplayer.bat`](./start_snapplayer.bat)을 실행해 무콘솔 PyWebView 데스크톱 창을 엽니다(`.venv`가 없으면 첫 실행 시 설치기를 자동 호출합니다).

### 방법 B — Git 저장소 클론
```powershell
git clone https://github.com/tlwh1/SnapPlayer.git
cd SnapPlayer
.\install_snapplayer.bat
.\start_snapplayer.bat
```

### 모델 다운로드 전에 먼저 체험하기 → 선택형 AI 번들 받기
- **즉시 시작 (`0 GB`)**: 앱 첫 화면의 **`파일 열기`**, **`링크 붙여넣기`**, **`YouTube 홈`** 버튼으로 로컬 `.mp4`/`.mkv`와 기존 `.srt`/`.smi`(또는 공식 자막 YouTube URL)를 열면 대용량 모델 없이 바로 이중 자막 오버레이, 자막 클릭 이동·인라인 교정, `A-B` 쉐도잉, 사전 검색을 사용할 수 있습니다.
- **로컬 AI 모델 번들 (`더보기 → 모델 관리`)**:
  - **`경량 AI 패키지 (Lite · ~6.82 GB, 4GB+ VRAM)`**: `VoxLingua107 LID`, `Parakeet v3`, `Faster-Whisper Large-v3`, `TranslateGemma E2B`
  - **`표준 AI 패키지 (Standard · ~11.75 GB, 10GB+ VRAM)`**: `VoxLingua107 LID`, `Parakeet v3`, `Faster-Whisper Large-v3`, `Index-Translate 9B`, 요약용 `Qwen3-4B-Instruct`
  - 가용 VRAM이 적은 CUDA GPU에서도 **모델 관리**에서 Index-9B를 개별 설치하고 선택할 수 있습니다. 가중치 배치와 실측 범위는 [저VRAM Index-9B 가이드](docs/SETUP.md#low-vram-index-9b)를 참고하세요.
- **UI 언어 및 시작 화면 전환 (`SnapI18n`)**: **설정(`Ctrl+,`) → 일반**에서 UI 언어(`auto`·한국어·English·日本語)와 **시작 화면**(`플레이어 대기 화면` / `YouTube 홈`)을 선택하고, **프로그램 정보** 탭에서 앱 버전(`v0.6.0`)과 GPU/런타임 상태를 다국어로 확인합니다.

---

## 🖼️ 주요 워크플로우 화면

| 툴바 빠른 설정 팝오버 | 통합 환경 설정 · AI 파이프라인 |
| :---: | :---: |
| ![툴바 퀵 프로필 팝오버](./docs/images/02-quick-profile-popover.png) | ![통합 환경 설정 빠른 프로필 탭](./docs/images/03-settings-quick.png) |
| **실시간 AI 더빙 · Auto-Ducking · 화자 분리** | **저장된 영상 · 자막 작업 개별 관리 모달** |
| ![더빙 화자 설정 탭](./docs/images/04-settings-dubbing.png) | ![저장된 영상 자막 작업 개별 관리 모달](./docs/images/05-saved-videos-modal.png) |

---

## ✨ 핵심 기능

### 1. 통합 환경 설정 · 번역 프리셋 · 플레이어 컨트롤
- **원클릭 번역 모델 프로필 (`TRANSLATION_OPTIMIZED_PRESETS`)**:
  - **`⚡ E2B 초고속 · 더빙`** (`17slever17/translate-gemma-4-sub-e2b-GGUF`): 1줄 병렬 번역(`group_size=1`), 줄밀림 제로, 전체 Reflection OFF
  - **`🚀 9B 고속 · 정확`** (`IndexTeam/Index-Translate-9B-GGUF`): Q4_K_M 양자화 + 고속 번호 모드(`prefer_plain_numbered`, 4문장×6병렬 슬롯) 기반 일/영/중 고속·저오류 번역 (`Qwen3-4B-Instruct` 요약 사이드카 무스왑 공존 지원)
  - 선별 품질 검수는 영어·일본어·중국어 원문과 한국어 번역의 시각·수량·단위를 대조하고 값이 어긋나는 문장을 다시 검토합니다.
  - **`💎 Gemma-3 12B 정밀 · 균형`** (`unsloth/gemma-3-12b-it-GGUF`): 4줄 문맥(`group_size=4`), 전체 Reflection OFF(선별 품질 게이트 ON), 원문 어휘·관용구 뉘앙스 최상 보존
- **단일 자동 스마트 ASR 라우팅 (`language_detector.py`) & Word-Timeline SSOT (`firered_vad.py`, `word_stitcher.py`, `coverage_guard.py`)**:
  - **`자동 스마트`** (`auto`)는 유튜브 원어 트랙, CPU ONNX 언어 판별, 무음·BGM 구간 확인을 통해 입력 언어를 선택합니다. Parakeet이 설치돼 있으면 **영어를 포함한 지원 유럽 언어 25개**를 CPU의 `Parakeet-TDT 0.6B v3`로 처리합니다. **일본어와 기타 언어**에는 기본적으로 `Whisper Large-v3`를 사용합니다.
  - **FireRedVAD ONNX (~2.2MB CPU · 무VRAM) + 4-State 히스테리시스 VAD** 및 **Word-Timeline SSOT 경계 봉합**으로 청크 경계 단어 잘림·중복·무음 구간 붕괴를 차단합니다.
- **플레이어 2단 슬림 데크 · 풀화면 플로팅 사이드바 · 드래그 창 이동**:
  - 기본/와이드/풀화면 공용 2단 컨트롤 데크(재생·상태·자막·더빙·보컬제거 통합 캡슐·화질·배속·쉐도잉·`A-B` 반복·사이드바 토글)가 창 최소 폭(`1000×660`)이나 스플리터 축소 시에도 아이콘 우선순위 축소로 항상 2줄을 유지합니다.
  - 비전체화면 상태에서는 영상 본체나 빈 캔버스를 드래그해 창을 바로 옮길 수 있으며(드래그 후 클릭 재생/일시정지 오작동 방지), 미디어 바 2줄차는 `닉네임·조회수`를 최우선으로 깔끔하게 배치합니다.
  - 자막 빠른 설정 팝오버와 전체 설정에서 **투명(0%) · 반투명(35%) · 진하게(65%)** 배경 프리셋과 불투명도 슬라이더를 실시간 양방향 조절할 수 있으며, 플레이어 옵션 팝오버 폭을 컴팩트(`312~328px`)하게 정리했습니다.
  - 풀화면에서는 우측 자막 사이드바를 플로팅 오버레이로 전환하고, 하단 컨트롤 HUD는 **마우스 움직임에만 반응**(키보드 단축키 조작 시 화면 가림 없음)하며 우측 벽 호버 사이드바와 즉시 상호 배타 전환됩니다. 유튜브 `32px` 원형 채널 아바타와 PiP 해제 재생 유지도 지원합니다.

### 2. 자막 품질 고도화 · 실시간 교정 · 포터블 백업
- **4단계 자막 정밀화 & 도메인·음성 혼입 교정**: 메타데이터 기반 핫워드 자동 시딩(`metadata_context.py`), 미완결 절 합본 투영(`clause_projection.py`), 천문·행성(`Neptune→해왕성` 등)·과학·사진/삼각대 도메인 교정과 **한글+영문 소문자 BPE 혼입(`mixed_script_bleed`)** · Whisper 분절 복구를 포함한 **Selective Quality Gate**(`quality_gate.py`) + 자동 용어집(`auto_glossary`), 참고 자막·발화 속도 기반 자동 말투 일관화(`register_policy.py`)를 적용합니다.
- **비파괴 편집·백업·내보내기**. 오른쪽 자막 피드에서 재생 위치를 이동하거나 문장을 교정할 수 있습니다. 교정본은 SQLite(`data/session_states.db`)와 영상 폴더의 `.substream.json`에 저장됩니다. **더보기 → 내보내기**에서 `.srt`·`.smi` 저장이나 영상과 자막의 무손실 병합을 시작하고, **더보기 → 다운로드 · 내보내기**에서 작업 상태와 결과를 확인합니다.

### 3. 실시간 선행 자막 · 유튜브 `hls.js` · 클립보드 감지 · 인라인 YouTube 홈
- **자막 처리바 & 호버 미니썸네일 프리뷰**. 일반 플레이어는 현재 재생 위치 앞의 자막을 먼저 처리하고, 남은 구간은 백그라운드에서 채웁니다. 파란색은 자막이 준비된 구간, 초록색은 처리 중인 구간입니다. 회색은 재생 위치를 나타냅니다. 처리바에 마우스를 올리면 YouTube 스토리보드·로컬 키프레임(`-skip_frame nokey`) 기반 미니썸네일 프리뷰와 타임스탬프, 챕터 제목(AI 생성 챕터는 `AI` 배지 구분)을 바로 확인할 수 있습니다.
- **유튜브 `hls.js`, 공식 더빙·자막 무모달 자동 정책 & 클립보드 즉시 알림**:
  - 유튜브 공식 더빙·자막이 있는 영상도 매번 확인창으로 흐름을 끊지 않고 바로 재생(`auto` 정책: 저장된 교정본 즉시 복원 · 공식 더빙+자동자막 스마트 조합 · 상단 6초 알림 칩 표시)하며, 하단 더빙/출처 팝오버에서 오디오 트랙(원어·유튜브 공식·앱 AI)과 자막 출처를 각각 1클릭으로 독립 전환할 수 있습니다(필요 시 **설정 → 고급**에서 기존 선택창 모드 선택 가능).
  - **플레이어와 YouTube 모드 전환**. 좌상단의 **플레이어** 또는 **YouTube**를 눌러 각 모드에서 보던 화면으로 돌아갑니다. 현재 영상과 재생 위치를 넘기려면 영상 하단의 **AI 자막으로 이어보기** 또는 **YouTube에서 이어보기**를 누릅니다. 쇼츠에서는 영상 옆 조작 버튼 열에 파란 이어보기 아이콘이 있습니다. 전환 준비 중에도 YouTube 재생은 계속되며, 진행 안내 옆 **취소** 버튼으로 중단할 수 있습니다. 일반 플레이어에서는 영상 우클릭으로 작은 창(PiP), 현재 시점 링크 복사, 자막 복사, 문장 다시 듣기에 접근할 수 있습니다.
  - **내장 YouTube와 클립보드**. Edge WebView2에서 YouTube 홈·구독·검색을 이용하고, 시청 페이지에서 **필터 ON / 필터 OFF**를 바꿀 수 있습니다. 로그인 세션은 로컬 `data/webview_profile/`에 저장됩니다. YouTube 링크를 복사하면 **재생** 또는 **무시**를 선택하는 팝업을 띄울 수 있습니다.

### 4. 한국어 AI 더빙(TTS) · 배경음(BGM) 보존 · 화자 분리
- **5중 TTS & 상시 등시성·폐루프 발화 제어**: `Supertonic-3` (CPU ONNX), `Edge-TTS`, `Qwen3-TTS 0.6B`(원음 클론 포함), `IndexTTS 2.5`를 2열 성우·배속 팝오버에서 바로 전환하며, 적응형 버퍼 안정화 · 폐루프 재압축 · 벡터 WSOLA 등시성 싱크 보정이 기본 상시 동작합니다.
- **보컬 제거와 배경음 보존**. 분리된 반주가 준비되면 더빙이 쉬는 구간에도 반주를 계속 재생합니다. YouTube에서 이어보기로 들어올 때는 첫 반주가 준비될 때까지 원음을 재생합니다. 이후 현재 위치의 반주를 불러오는 동안에는 Web Audio 필터로 보컬을 줄입니다.
- **ArrivalOrderSpeakerCache & 천체·고유명사 TTS 발음 정규화**: 청크 경계·스킵 구간에서도 `CAM++` 선비교로 남/여 성우를 일관 매칭하며, 통합 사전(`data/lexicon.db`) · 감탄사(`Mm-hmm→음...` 장음화) · 행성/천체 영숫자 기호(`184JF→일팔사제이에프` 등) 읽기 규칙으로 어색한 발음을 자동 교정합니다.

### 5. 키프레임 OCR/VLM 맥락 추출 · 30fps 하드섭 OCR · 사전/단어장
- **키프레임 시각 맥락 추출**: `RapidOCR`(무VRAM 기본) 또는 VLM(`Qwen3-VL` 등)으로 화면 텍스트·이름표를 추출해 ASR 핫워드/용어집에 주입합니다.
- **30fps 하드섭 OCR 추출**: 영상 내 고정 영자막을 프레임 단위로 추적 추출해 한/영 통합 `.smi`(`KRCC`+`ENCC`) 및 `.srt`를 생성합니다.
- **단어 클릭 사전 & 단어장**: Jisho / Free Dictionary API 연동, Anki/CSV/TSV 내보내기 지원.

---

<details>
<summary><strong>CLI 사용법 · 로컬 data/ 모델 구조 · 주요 단축키 펼치기</strong></summary>

### CLI 및 하드섭 워크플로우
```powershell
# 1. GPU / CUDA / FFmpeg 환경 진단
.venv\Scripts\python.exe cli.py --diagnose

# 2. 단일 영상 또는 폴더 일괄 자막 생성
.venv\Scripts\python.exe cli.py "D:\Videos\sample.mp4" --same-dir -f srt,smi

# 3. 30fps 하드섭 영자막 추출 (GitHub/소스 체크아웃 환경 전용 에이전트 스킬)
.venv\Scripts\python.exe .agents\skills\hardsub-smi-extractor\scripts\hardsub_ocr.py "D:\Videos\hardsub.mp4"
```

### 로컬 AI 모델 저장소 구성 (`data/`)
| 분야 | 모델 / 런타임 | 저장 위치 |
| :--- | :--- | :--- |
| **번역 · 요약 LLM** | `Index-Translate-9B-GGUF`, `Gemma-3 12B`, `TranslateGemma E2B`, `Qwen3-4B-Instruct`, `llama.cpp` CUDA | `data/models/`, `data/runtime/llama_cpp/` |
| **음성 인식 (ASR)** | `faster-whisper-large-v3`, `parakeet-tdt-0.6b-v3-onnx`, `Qwen3-ASR`, `CrisperWhisper 2.0`, `VibeVoice-ASR`, `Moonshine v2` | `data/models/` |
| **시각 맥락 · OCR** | `RapidOCR PP-OCRv4/v3` (무VRAM), `Qwen3-VL-4B-Instruct` (선택) | `data/runtime/models/`, `data/models/` |
| **음원 분리 · 더빙** | `HTDemucs v4`, `BS-RoFormer`, `supertonic3`, `Qwen3-TTS 0.6B`, `IndexTTS-2.5` | `data/models/`, `data/runtime/qwen_tts_venv/` |
| **화자 · 성별 분석** | `wespeaker_campplus_onnx`, `w2v2_age_gender_6`, `voice_gender_onnx_q8`, `Sortformer` | `data/models/` |

### 주요 단축키
- **`Ctrl + ,`** / **`?`**: 환경 설정 모달 / 단축키 안내 열기 (검색·카테고리 필터 지원)
- **`Space` / `K`**: 재생·일시정지 · **`←` / `→` (`J` / `L`)**: 5초(10초) 이동 · **`↑` / `↓` / `M`**: 음량 5% / 음소거
- 일반 플레이어에서는 영상 위나 볼륨 조절부에서 마우스 휠로 음량을 조절할 수 있습니다.
- **`F` / `마우스 휠 클릭`** / **`T` / `P`**: 전체화면 / 와이드 모드 / PiP
- **`C` / `B` / `D` / `V`**: 자막 토글 / 자막 모드 순환 / AI 더빙 토글 / 보컬 제거 토글
- **`Z` / `X` / `S`** · **`/`**: 배속 -0.1x / +0.1x / 1.0x 초기화 · 자막 피드 검색
- **`Shift + ←/→`** · **`[` / `]` / `\`** · **`,` / `R` / `.` / `U` / `N`**: 챕터 이동 · `A-B` 반복 · 문장 이전/다시듣기/다음/끝 정지/반복 횟수

</details>

---

## 📚 문서 & 테스트 안내

- [1분 설치 · 첫 실행 가이드](docs/SETUP.md)
- [변경 이력 (Changelog)](CHANGELOG.md)
- [제3자 라이선스 안내](THIRD_PARTY_NOTICES.md)
- [아키텍처 가이드 (GitHub)](https://github.com/tlwh1/SnapPlayer/blob/main/docs/ARCHITECTURE.md) · [유지보수 핸드북 (GitHub)](https://github.com/tlwh1/SnapPlayer/blob/main/docs/MAINTENANCE.md) · [배포·릴리스 관리 (GitHub)](https://github.com/tlwh1/SnapPlayer/blob/main/docs/DEPLOYMENT.md) · [기술 리포트 (GitHub)](https://github.com/tlwh1/SnapPlayer/blob/main/docs/reports/README.md)

```powershell
# 오프라인 전수 테스트 및 수동 릴리스 패키징 예시 (개발 환경; ZIP 빌드는 수동 릴리스 시에만 실행)
$env:HF_HUB_OFFLINE='1'; .venv\Scripts\python.exe -m pytest -q
Get-ChildItem -Path ui -Recurse -Filter *.js | ForEach-Object { node --check $_.FullName }
node --test tests\*.cjs
.venv\Scripts\python.exe scripts\build_dist.py --target build\SnapPlayer-dist --clean --zip build\SnapPlayer-v0.6.0-win64-src.zip
```

## 라이선스 및 상용 이용

SnapPlayer의 자체 소스 코드에는 현재 **오픈소스 프로젝트 라이선스가 지정되어 있지 않으며**(평가·개인 사용 목적의 source-available 공개), 함께 사용되거나 동봉되는 서드파티 구성 요소는 각 라이선스를 따릅니다([`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md)).

추후 유료 상용 라이선스가 별도로 제공될 수 있습니다. 라이선스 문의: [@tlwh1](https://github.com/tlwh1) · [tlwh11@gmail.com](mailto:tlwh11@gmail.com).

도움이 되셨다면 **GitHub Star ⭐**로 응원해 주세요! 버그 제보·기능 제안은 [GitHub Issues](https://github.com/tlwh1/SnapPlayer/issues)로 남겨 주세요(개인 경로·토큰·미디어 파일은 제외).
