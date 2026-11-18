# SnapPlayer

> **영상 파일을 끌어다 놓거나 유튜브 링크만 붙여넣으면, 내 PC에서 실시간 한국어 AI 자막 + 남·여 화자별 AI 음성 더빙 + 30fps 하드섭 OCR 추출까지 한 번에 제공하는 독립 로컬 AI 미디어 스튜디오**

클라우드 유료 API 과금 없이 로컬 GPU(`llama.cpp` CUDA + Gemma-3 12B / TranslateGemma E2B, `faster-whisper`, `Qwen3-ASR`, `Qwen3-TTS`)와 CPU ONNX(`Supertonic-3` TTS, `w2v2-L-robust-6`, `CAM++`, `RapidOCR`)의 이종 하이브리드 파이프라인으로 **실시간 AI 자막**, **남·여 자동 매칭 및 원음 클론 AI 더빙**, **30fps 하드섭 OCR 추출 및 통합 `.smi` 제작**, **단어 클릭 사전 학습**을 모두 로컬에서 처리합니다.

---

## 🖼️ 화면 미리보기

### 1. 실시간 자막 플레이어 & 3색 선행 타임라인
![SnapPlayer 실시간 자막 플레이어 메인 화면](./docs/images/01-player-main.png)

### 2. 주요 워크플로우 상세 화면

| 툴바 퀵 프로필 전환 팝오버 | 6탭 통합 환경 설정 · 원클릭 프로필 |
| :---: | :---: |
| ![툴바 퀵 프로필 팝오버](./docs/images/02-quick-profile-popover.png) | ![통합 환경 설정 빠른 프로필 탭](./docs/images/03-settings-quick.png) |
| **실시간 AI 더빙 · Auto-Ducking · 화자 분리** | **저장된 영상 · 자막 작업 개별 관리 모달** |
| ![더빙 화자 설정 탭](./docs/images/04-settings-dubbing.png) | ![저장된 영상 자막 작업 개별 관리 모달](./docs/images/05-saved-videos-modal.png) |

---

## 🚀 30초 빠른 시작

1. 루트의 [`start_snapplayer.bat`](./start_snapplayer.bat) 을 **더블클릭**하세요.
2. 잠시 뒤 브라우저가 자동으로 열립니다 (기본 대역: `4900~4999`, 단독 포트 헬퍼 자동 충돌 회피 및 중복 실행 시 `--restart` 기본 동작으로 최신 코드 반영 재시작).
3. **실시간 플레이어 탭**에서 원하는 영상을 엽니다.
   - **로컬 영상**: 화면 중앙에 영상(`.mp4`, `.mkv`, `.avi`, `.webm` 등)을 **드래그 앤 드롭**하거나 `열기` / `폴더` 클릭
   - **유튜브 영상**: 유튜브 URL 또는 재생목록(`playlist?list=...`) 붙여넣기 (`붙여넣기` 버튼 지원 · 원어 오디오 고정 + `hls.js` 적응형 스트리밍)
4. 2~8초 안에 하단 자막·오른쪽 자막 피드가 생성되며, **원하는 시점을 클릭해 탐색(Seek)** 하면 해당 위치부터 최우선 번역합니다.
5. **플레이어 상단 퀵 칩**(`⚡ E2B · 자동 · 자동말투 ▾`)에서 1클릭으로 번역 모델·말투를 전환하거나, **`⚙ 설정`**(`Ctrl+,`) 팝업 모달에서 6개 카테고리별 세부 설정을 바로 조정할 수 있습니다.

---

## ✨ 핵심 기능

### 1. 통합 6탭 설정 팝업 · 원클릭 최적화 프리셋 · 퀵 워크플로우
- **원클릭 AI 프로필**:
  - **`⚡ E2B 초고속 · 더빙`** (`17slever17/translate-gemma-4-sub-e2b-GGUF`): 1줄 병렬 번역(`group_size=1`), 줄밀림 제로, Reflection OFF, TTS용 간결 구어체(`concise_dubbing`) ON — 빠른 소비·더빙 시청에 최적화
  - **`💎 Gemma-3 12B 정밀 · 균형`** (`unsloth/gemma-3-12b-it-GGUF`): 4줄 문맥(`group_size=4`), Reflection OFF(1-Pass 고속), 원문 어휘·관용구 뉘앙스 최상 보존
- **목적 중심 6탭 설정 팝업 (`#settingsModal`, 단축키 `Ctrl+,`)**:
  - `⚡ 빠른 프로필` / `🎙 더빙 · 화자` / `📝 자막 소스` (AI 인식 vs 기존 자막 vs 30fps 하드섭 OCR 3택1) / `💾 버퍼 · 저장소` / `🔧 고급 엔진` / `⌨ 단축키 안내` (`?` 키)
  - 재생 중인 영상이 있으면 설정 변경 후 모달 하단 **`↻ 현재 영상에 바로 적용`** 으로 별도 창 이동 없이 즉시 재번역·재인식합니다.
- **플레이어 툴바 퀵 칩 (`#playerQuickProfileBtn`) & 스마트 UI 편의 기능**:
  - 툴바 퀵 팝오버에서 `E2B ↔ 12B`, 말투(`자동 / 해요체 / 반말`), 언어, 간결 더빙을 즉시 전환
  - **영상 HUD 볼륨 제어**: 슬라이더·음량 `%`·오버레이 OSD·휠 및 `↑`/`↓` 키 5% 단위 조절 (유튜브 분리 오디오 포함)
  - **스마트 자동 스크롤**: 자막 피드를 수동 스크롤하면 잠시 일시정지 배지를 띄운 뒤, 5초간 조작이 없으면 자동으로 따라가기 재개

### 2. 실시간 선행 자막 플레이어 & 스마트 스트리밍·시크
- **3분 선행 버퍼(`lookahead_3m`) / 전체 스마트 자막(`full`) & 3색 타임라인**: 시청 위치 앞 3분을 우선 확보하거나 영상 전체를 백그라운드 완성합니다.
- **유튜브 `hls.js` 적응형 스트리밍 (`hls_proxy.py`, `hls.min.js v1.7.4`)**: 원어 오디오 트랙 고정, 적응형·수동 화질 전환(`360p ~ 2160p`), `403` 차단 시 로컬 캐시 폴백.
- **대용량 로컬 MP4 무손실 B-프레임 보정 & 불변 ETag `206` 고속 시크**: `moov/stbl` `ctts` 누락 MP4의 `-c:v copy -bsf:v dts2pts` 자동 보정 및 1GB 기본 경량 디스크 캐시.

### 3. 실시간 한국어 AI 더빙(TTS) & 남·여 화자·성별 자동 구분
- **이중 TTS 엔진 (`tts_dubbing_service.py`, `tts-dubber.js`)**:
  - **`Supertonic-3` (CPU ONNX, 44.1kHz)**: VRAM 충돌 없이 초고속 합성 (`F1~F5`, `M1~M5`, 96MB 인메모리 캐시)
  - **`Qwen3-TTS 0.6B` (격리 CUDA 워커 `data/runtime/qwen_tts_venv`)**: 성우 모드(`CustomVoice`) 및 원음 클론(`Base`) 지원 (`data/models/` 오프라인 로드 연동)
- **3단계 성별 판별 & 512차원 화자 클러스터링 (`w2v2-L-robust-6`, `voice-gender-classifier-onnx-q8`, `wespeaker-voxceleb-campplus-LM`)**:
  - 화자별 성별/음색 자동 배정, 최대 `1.58x` 등시간 배속, 비절단 연속 큐(`pendingQueue`), 발화 연동 자막 잠금(Audio-Driven Subtitle Lock)
- **한국어 말투(어조) 통일 & TTS 맞춤 간결 구어체**: 자동 / 해요체 / 반말 고정 및 추임새 정리를 통한 TTS 급가속 완화.

### 4. 영상 하드섭(30fps RapidOCR) · ASR 정밀 분할 · 사전/단어장/병합
- **30fps 하드섭 OCR 추출 (`core/infra/subtitle/hardsub_ocr.py`, 에이전트 스킬 `.agents/skills/hardsub-smi-extractor`)**:
  - 화면에 박힌 자막을 `PP-OCRv4 Det` + `en_PP-OCRv3 Rec` 로 프레임 단위 추출 후 한/영 통합 `.smi`(KRCC+ENCC) 및 `.ko.smi`/`.en.smi`/`.srt` 저장
- **ASR 프리셋 & 사전 구절 병합 (`faster_whisper_adapter.py`, `qwen3_asr_adapter.py`, `segment_coalescer.py`)**:
  - Whisper `Large-v3` (다국어 기본), `Distil-Large-v3` (영어 고속), `Kotoba-Whisper v2.0`, `Qwen3-ASR` 지원
- **단어 클릭 사전 & 어학 단어장 (`lookup_service.py`, `vocabulary_repo.py`)**: Jisho / Free Dictionary API 조회, Anki/CSV/TSV 내보내기, 용어집 일괄 반영

---

## 📦 로컬 AI 모델 저장소 구성 (`data/`)

이주 완료 기준으로 음성인식 · 번역 · OCR · 더빙 · 화자 분리 모델이 모두 앱 내부 `data/`에 통합되어 있습니다.

| 분야 | 모델 / 런타임 | 저장 위치 |
| :--- | :--- | :--- |
| **번역 LLM** | `unsloth/gemma-3-12b-it-GGUF`, `17slever17/translate-gemma-4-sub-e2b-GGUF`, `llama.cpp` CUDA | `data/models/`, `data/runtime/llama_cpp/` |
| **음성 인식 (ASR)** | `Systran/faster-whisper-large-v3`, `faster-distil-whisper-large-v3`, `kotoba-whisper-v2.0-faster` | `data/models/` |
| **영상 글자인식 (OCR)** | `en_PP-OCRv3_rec_infer.onnx`, `RapidOCR PP-OCRv4 Det / Cls` | `data/runtime/models/`, `.venv/.../rapidocr_onnxruntime/models/` |
| **AI 더빙 (TTS)** | `supertonic3` (ONNX), `Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice`, `Qwen/Qwen3-TTS-12Hz-0.6B-Base` | `data/models/`, `data/runtime/qwen_tts_venv/` |
| **화자 · 성별 분석** | `w2v2_age_gender_6`, `voice_gender_onnx_q8`, `wespeaker_campplus_onnx` | `data/models/` |

---

## 🎮 주요 단축키

- **`Ctrl + ,`**: 통합 환경 설정 팝업 열기 (`Esc`로 닫기)
- **`?`**: 단축키 안내 탭 바로 열기
- **`Space` / `K`**: 재생 · 일시정지 | **`←` / `→` (`J` / `L`)**: 5초(10초) 이동 | **`↑` / `↓` / `M`**: 음량 5% 조절 / 음소거
- **`F` / `T` / `P`**: 자막 포함 전체화면 / 와이드 모드 / 작은 창(PiP)
- **`C` / `B`**: 자막 표시 토글 / 오버레이 모드 순환 (번역 → 원문 → 원문+번역)
- **`[` / `]` / `\`** · **`,` / `R` / `.` / `U`**: A-B 쉐도잉 반복 · 문장 단위 이전/다시듣기/다음/끝 정지

---

## 💻 CLI 및 하드섭 스킬 사용법

```powershell
# 1. GPU / CUDA / FFmpeg 환경 진단
.venv\Scripts\python.exe cli.py --diagnose

# 2. 단일 영상 또는 폴더 일괄 자막 생성
.venv\Scripts\python.exe cli.py "D:\Videos\sample.mp4" --same-dir -f srt,smi

# 3. 30fps 하드섭 영자막 추출 -> 한/영 통합 SMI 워크플로우 (.agents/skills/hardsub-smi-extractor)
.venv\Scripts\python.exe .agents\skills\hardsub-smi-extractor\scripts\hardsub_ocr.py "D:\Videos\hardsub.mp4"
```

---

## 🏗️ 디렉터리 구조 & 실행 생명주기

```text
SnapPlayer/
├── start_snapplayer.bat             # Windows 런처 진입점 (순수 ASCII + CRLF)
├── console_launcher.py              # 콘솔 소유권 락, SSE 안전 재시작, 브라우저 분리 실행
├── server.py                        # FastAPI API, SSE, 미디어/유튜브 HLS/프리뷰/TTS 프록시
├── cli.py                           # 일괄 자막 생성 및 GPU 환경 진단 CLI
├── config.py                        # .env 설정(AppSettings), ASR 프리셋 및 캐시 상한
├── pyproject.toml                   # 독립 패키지 명세 (snapplayer)
├── core/
│   ├── domain/                      # 도메인 모델 & 인터페이스(ASR/LLM/TTS)
│   ├── service/                     # live_player, tts_dubbing, translation_helper, model_manager, batch_queue, storage_cache
│   └── infra/                       # port_helper(독립 포트 관리), managed_process, media, asr, tts, translation, subtitle, dictionary, repository
├── ui/                              # 웹 UI (index.html, app.js, style.css, tts-dubber.js, player-audio.js, auto-scroll-controller.js)
├── .agents/skills/                  # hardsub-smi-extractor 등 전용 에이전트 스킬
├── docs/reports/                    # 기술 검토 · 벤치마크 · 복구 검증 리포트 아카이브
├── tests/                           # 백엔드/프론트엔드 단위·통합 테스트
└── data/                            # 로컬 모델, 런타임(llama_cpp, qwen_tts_venv), DB, 캐시
```

- **안전 재시작 & 프로세스 정리**: 콘솔이 열린 상태에서 [`start_snapplayer.bat`](./start_snapplayer.bat) 을 다시 실행하면 기존 서버 세션을 안전 저장·종료한 뒤 **최신 코드 기준으로 자동 재시작**하고 이전 콘솔 창을 닫습니다(재시작 없이 대시보드만 열려면 `start_snapplayer.bat --no-restart`). 콘솔 창(`X`)을 닫거나 `Ctrl+C`를 누르면 Windows Job Object가 하위 서버·`llama-server`·`ffmpeg`를 함께 회수합니다.
- **테스트 환경변수**: 브라우저 자동 실행 억제는 `SNAPPLAYER_NO_BROWSER=1` (또는 `WEB_JONKU_NO_BROWSER=1`)을 지원합니다.

---

## 🧪 테스트 및 검증

```powershell
# 전체 백엔드·통합 테스트
.venv\Scripts\python.exe -m pytest -q

# 프론트엔드 문법 및 오디오/더빙 모듈 테스트
node --check ui\app.js
node --check ui\tts-dubber.js
node --test tests\test_player_audio.cjs tests\test_tts_dubber.cjs
```
