# SnapPlayer

**v0.3.0** · 언어 선택: [English](README.md) · **한국어** · [日本語](README.ja.md)

**작성자: SnapSketch**

> **영상 파일을 끌어다 놓거나 유튜브 링크만 붙여넣으면, 내 PC에서 실시간 AI 자막 + 남·여 화자별 AI 음성 더빙 + 30fps 하드섭 OCR 추출까지 한 번에 제공하는 독립 로컬 AI 미디어 스튜디오**

클라우드 유료 API 과금 없이 로컬 GPU(`llama.cpp` CUDA + Gemma-3 12B / Index-Translate-9B / TranslateGemma E2B, `faster-whisper`, `Qwen3-ASR`, `Qwen3-TTS`)와 ONNX/경량 엔진(`Edge-TTS`, `Supertonic-3` TTS, `w2v2-L-robust-6`, `CAM++`, `RapidOCR`)의 이종 하이브리드 파이프라인으로 **실시간 AI 자막**, **남·여 자동 매칭 및 원음 클론 AI 더빙**, **30fps 하드섭 OCR 추출 및 통합 `.smi` 제작**, **단어 클릭 사전 학습**, **한국어/영어 다국어 UI 및 선택형 YouTube 내 구독 연동**을 모두 로컬에서 처리합니다.

> 📚 문서 바로가기: [설치 가이드](docs/SETUP.md) · [아키텍처](docs/ARCHITECTURE.md) · [유지보수 핸드북](docs/MAINTENANCE.md) · [배포·릴리스 관리](docs/DEPLOYMENT.md) · [변경 이력](CHANGELOG.md) · [기술 리포트](docs/reports/README.md) · [제3자 라이선스](THIRD_PARTY_NOTICES.md)

---

## 🖼️ 화면 미리보기

### 1. 기본 플레이어 화면
![SnapPlayer 실시간 자막 플레이어 메인 화면](./docs/images/01-player-main.png)

### 2. 주요 워크플로우 상세 화면

| 툴바 빠른 설정 팝오버 | 통합 환경 설정 · AI 파이프라인 |
| :---: | :---: |
| ![툴바 퀵 프로필 팝오버](./docs/images/02-quick-profile-popover.png) | ![통합 환경 설정 빠른 프로필 탭](./docs/images/03-settings-quick.png) |
| **실시간 AI 더빙 · Auto-Ducking · 화자 분리** | **저장된 영상 · 자막 작업 개별 관리 모달** |
| ![더빙 화자 설정 탭](./docs/images/04-settings-dubbing.png) | ![저장된 영상 자막 작업 개별 관리 모달](./docs/images/05-saved-videos-modal.png) |

---

## 🚀 빠른 시작

1. Windows 10/11에 **Python 3.11 또는 3.12**와 **Microsoft Edge WebView2 Runtime**을 준비합니다.
2. 루트의 [`install_snapplayer.bat`](./install_snapplayer.bat)을 실행하면 `.venv` 생성, NVIDIA CUDA 12.4(또는 CPU) PyTorch 설치, 패키지 설치, `ffmpeg`/`ffprobe`/`yt-dlp` 자동 점검([`scripts/setup_runtime.py`](./scripts/setup_runtime.py))이 한 번에 완료됩니다. (수동 설정 및 OAuth 구성은 [설치 가이드](docs/SETUP.md) 참고)
3. [`start_snapplayer.bat`](./start_snapplayer.bat)을 실행하면 무콘솔 PyWebView 데스크톱 창([`desktop_app.py`](./desktop_app.py))이 열립니다. (`.venv`가 없으면 첫 실행 시 자동으로 설치기를 먼저 수행합니다.)
4. 첫 실행 시 기본 AI 모델이 비어 있으면 **기본 AI 모델 패키지 온보딩**이 표시됩니다:
   - **`표준 AI 패키지` (`standard`, VRAM 10GB+ 권장)**: `VoxLingua107 LID`, `Parakeet v3`, `Faster-Whisper Large-v3`, `Qwen3-4B-Instruct` 요약 사이드카, `Index-Translate 9B`
   - **`경량 AI 패키지` (`lite`, VRAM 4GB+ 권장)**: `VoxLingua107 LID`, `Parakeet v3`, `Faster-Whisper Large-v3`, `TranslateGemma E2B`
5. **실시간 플레이어 탭**에서 원하는 영상을 엽니다.
   - **스마트 통합 열기 (파란 Split 버튼)**: 클릭 시 클립보드에 유튜브 링크가 있으면 자동 붙여넣기·즉시 재생하고, 없으면 로컬 파일 열기 창을 띄웁니다(우측 드롭다운으로 `붙여넣기` / `로컬 파일 열기` 직접 선택 가능 · 드래그 앤 드롭 지원).
   - **유튜브 탐색 & 내 구독 (`YouTube 탐색 → 내 구독`)**: URL 또는 재생목록(`playlist?list=...`) 붙여넣기 시 원어 오디오 고정 + `hls.js` 적응형 스트리밍 + 공식 다국어 제목(`localizations`) + 32px 채널 아바타를 표시하며, 선택적으로 Google OAuth(`youtube.readonly` · Windows DPAPI 로컬 암호화)를 연결하면 Atom RSS + Data API v3 1회 일괄 배치 조회로 구독 채널 최신 업로드를 불러옵니다.
   - **재작업 모달**: 자막 소스(AI인식/기존자막/하드섭 OCR)·번역 모델·말투·AI 더빙·보컬 제거·요약 옵션까지 최신 파이프라인에 맞춰 1클릭 재실행합니다.
6. **UI 언어 및 지역 (`SnapI18n`)**: **설정(`Ctrl+,`) → 일반 → 언어 및 지역**에서 시스템 자동 감지(`auto` → 한국어/English) 또는 수동 UI 언어를 전환할 수 있으며, **프로그램 정보** 탭에서 앱 버전(`v0.3.0`)·런타임 상태를 다국어로 확인할 수 있습니다.
7. 기본 보기에서 플레이어와 자막 목록 사이의 구분선을 드래그해 너비를 조절합니다. 비율은 자동 저장되며, 구분선을 더블클릭하면 기본 너비로 돌아갑니다.

---

## ✨ 핵심 기능

### 1. 통합 환경 설정 · 번역 프리셋 · 플레이어 컨트롤
- **원클릭 번역 모델 프로필 (`TRANSLATION_OPTIMIZED_PRESETS`)**:
  - **`⚡ E2B 초고속 · 더빙`** (`17slever17/translate-gemma-4-sub-e2b-GGUF`): 1줄 병렬 번역(`group_size=1`), 줄밀림 제로, 전체 Reflection OFF
  - **`🚀 9B 고속 · 정확`** (`IndexTeam/Index-Translate-9B-GGUF`): Q4_K_M 양자화 + 고속 번호 모드(`prefer_plain_numbered`, 4문장×6병렬 슬롯) 기반 일/영/중 고속·저오류 번역 (`Qwen3-4B-Instruct` 요약 사이드카 무스왑 공존 지원)
  - 선별 품질 검수는 영어·일본어·중국어 원문과 한국어 번역의 시각·수량·단위를 대조하고 값이 어긋나는 문장을 다시 검토합니다.
  - **`💎 Gemma-3 12B 정밀 · 균형`** (`unsloth/gemma-3-12b-it-GGUF`): 4줄 문맥(`group_size=4`), 전체 Reflection OFF(선별 품질 게이트 ON), 원문 어휘·관용구 뉘앙스 최상 보존
- **단일 자동 스마트 ASR 라우팅 (`language_detector.py`) & Word-Timeline SSOT (`firered_vad.py`, `word_stitcher.py`, `coverage_guard.py`)**:
  - **`자동 스마트`** (`auto`): 유튜브 원어 트랙 + 무VRAM CPU ONNX 언어 감지(LID) + 무음·BGM 인트로 환각 차단 가드로 초반 언어를 판별해 **영어·유럽 25개국어는 `Parakeet-TDT 0.6B v3`(무VRAM · 물리 코어 스레드 최적화)**, **일본어·기타 다국어는 `Whisper Large-v3`**로 중복 옵션 없이 자동 라우팅합니다.
  - **FireRedVAD ONNX (~2.2MB CPU · 무VRAM) + 4-State 히스테리시스 VAD** 및 **Word-Timeline SSOT 경계 봉합(Holdback · Coverage Guard)**으로 청크 경계 단어 잘림·중복·무음 구간 TDT 붕괴를 구조적으로 차단합니다.
- **설정 팝업** (`Ctrl+,`)
  - **일반 · 자막**에서 자막 글꼴, 색상, 외곽선, 크기, 언어별 검은 배경의 불투명도(0~100%, 기본 50%)를 조절합니다. 기본 글꼴은 스위트(SUITE)입니다.
  - **AI 더빙**에서 목소리, 오디오 믹서와 배경음 보존을 설정합니다. 플레이어 바 위의 AI 보컬 제거 상태 표시도 여기에서 켜거나 끌 수 있습니다.
  - **고급**에서 AI 처리 옵션과 저장 공간을 관리합니다. **단축키** 탭은 `?`로 바로 열 수 있습니다.
  - 재생 중인 영상이 있으면 설정 변경 후 모달 하단 **`↻ 현재 영상에 바로 적용`** 으로 별도 창 이동 없이 즉시 재번역·재인식합니다.
- **플레이어 HUD 내장 컨트롤 & 1줄 최하단 학습 바**:
  - **플레이어 내부 HUD**: 화질 선택, 자막 분할 칩(`C` 온/오프 · `B` 모드 전환 · 크기 팝오버), AI 더빙 엔진·성우·속도·통합 오디오 믹서 팝오버, 볼륨 제어(슬라이더·`%`·OSD·휠/`↑`/`↓` 5% 조절)를 영상 HUD에 통합 내장했습니다.
  - **1줄 최하단 바 & 유튜브 채널 아바타**: 좌측 영상 메타 바(`#liveMediaMetaBar`) 끝단에 일체형 `32px` 원형 유튜브 채널 아바타(`GET /api/media/youtube/channel-avatar`, 디스크 캐시)·새 탭 바로가기 링크를 배치하고, 우측 문장 쉐도잉·A-B 구간 반복과 1줄로 정렬했습니다.
  - **보컬 제거**는 플레이어 아래의 칩을 눌러 켜고 끕니다. AI 반주가 준비된 구간은 타임라인에 표시되며, 처리 단계와 예상 시간은 믹서에서 볼 수 있습니다.
  - **스마트 자동 스크롤 & 자막 피드 자동 높이 (`AutoScrollController`, `field-sizing: content`)**: 영상 자막 오버레이 체크 해제 상태에서도 활성 대사를 추적하며, 요약 탭 전환·창 리사이즈·다줄 번역문에서도 우측 자막 피드 텍스트가 잘리지 않도록 네이티브 `field-sizing: content` + `ResizeObserver` 이중 보정을 적용했습니다.
  - **PiP 해제 재생 유지 (`bindPipPlaybackGuard`)**: PiP 창 닫기(`X`)·`P` 단축키·탭 복귀 시 브라우저 자동 일시정지 현상을 방지합니다.

### 2. 범용 자막 품질 고도화 파이프라인 & 체계적 자동 말투(어조) 정책
- **1단계 · 메타데이터 기반 ASR 핫워드 & 도메인 문맥 자동 시딩 (`metadata_context.py`)**: 영상 제목·설명·챕터에서 고유명사와 도메인 용어를 자동 추출해 `asr_hotwords` 및 `media_context`로 ASR·번역 프롬프트에 주입합니다.
- **2단계 · 미완결 절 합본 번역·시간축 투영 (`clause_projection.py`) & 자동 CC 경계 보정 (`vad_segmenter.py`, `extractor.py`)**: 구두점 없는 유튜브 자동 CC나 짤막하게 끊긴 영어 절을 의미 단위로 합본 번역한 뒤 원 타임스탬프에 맞춰 자연스럽게 재투영합니다.
- **3단계 · Selective Quality Gate (`quality_gate.py`) & 자동 용어집 백그라운드 시딩 (`auto_glossary`)**:
  - 초안 중 미번역 영문/한자·가나 잔존, 의미 축약/팽창, 직역투(`당신이`, `하는 것입니다`), 어조 이탈 등 **위험 문장(~10~15%)만 선별**해 `temperature=0.38/0.58` 다중 후보 생성 후 Quality Gate + MBR-Lite 유사도 점수로 자동 구제·실시간 갱신합니다.
  - 영상 초반 대사가 모이면 백그라운드에서 고유명사/전문용어를 1회 추출(`auto_glossary`)해 이후 번역·Tier-2·ASR 핫워드에 자동 반영하며, SSE `auto_glossary_ready` 이벤트를 통해 UI **`+ 자동 용어 병합`** 버튼으로 수동 용어집에 중복 없이 병합할 수 있습니다 (수동 용어집 우선순위 보존).
- **4단계 · 참고 자막·발화 밀도 기반 자동 말투 결정 정책 (`register_policy.py`, `register_consistency.py`, `terminology_ko.py`)**:
  - `자동(auto)` 말투 모드에서 번역 시작 전 유튜브 CC·로컬 사이드카 참고 자막(없으면 첫 ASR 청크)과 메타데이터, 발화 속도(`WPM`/`CPS`)·여백 비율·화행·원문 문법 표지를 1회 사전 분석해 해요체/반말을 결정하고, 단일 진행자 영상은 세션 전체를 단일 말투로 100% 고정(`session_locked_register`)해 독자 대상 반말/요체 혼용을 차단합니다.
  - `저랑→나랑`, `당신이→네가`, `보여드릴게→보여줄게`, 잔여 높임 제거 및 사진·영상·일반 ASR 오인식 교정을 자동 수행합니다.

### 3. 실시간 선행 자막 플레이어 · 다국어 영구 챕터 · AI 요약 사이드카
- **3분 선행 버퍼(`lookahead_3m`) / 전체 스마트 자막(`full`) & 3색 타임라인**: 시청 위치 앞 3분을 우선 확보하거나 영상 전체를 백그라운드 완성합니다.
- **유튜브 `hls.js` 적응형 스트리밍 (`hls_proxy.py`, `hls.min.js`)**: 원어 오디오 트랙 고정, 적응형·수동 화질 전환(`360p ~ 2160p`), `403` 차단 시 로컬 캐시 폴백 및 쿠키 파일/브라우저 자동 추출 지원.
- **다국어·다소스 영구 챕터 저장 & 0ms 자동 로드 (`chapter_repo.py`, `GET/POST/DELETE /api/chapters`)**:
  - 유튜브 공식 챕터 번역(`official`)과 AI/요약 생성 챕터(`ai_summary`, `extractive_summary`)를 영상 식별자(`yt:id` / `local:path`)·방식·언어 단위로 `data/chapter_cache.db`에 zlib 압축 영구 저장합니다 (`버퍼·번역 비우기` 시 보존).
  - 동일 영상 재열람 시 중복 LLM 호출 없이 즉시 복원되며, 챕터 팝오버 상단 1줄 컨트롤에서 **공식 ↔ ✨ AI 전환 · 저장 언어(`✓`) 즉시 전환/추가 생성 · 개별 재시도(`↻`) · 개별 삭제(`✕`)**를 지원합니다.
- **무스왑 공존형 AI 요약 사이드카 & 한국어 말머리 현지화 (`summary_service.py`, `summary_helpers.py`)**:
  - `Index-Translate-9B`와 VRAM 공존 가능한 `Qwen3-4B-Instruct` 사이드카로 타임라인 요약을 생성하고, 한국어 요약 시 한국어 네이티브 스키마 + 파싱 후 영문 제목/소제목 자동 현지화 가드(`localize_summary_headings`)를 적용합니다.
- **대용량 로컬 MP4 무손실 B-프레임 보정 & 불변 ETag `206` 고속 시크**: `moov/stbl` `ctts` 누락 MP4의 `-c:v copy -bsf:v dts2pts` 자동 보정 및 1GB 기본 경량 디스크 캐시.

### 4. 실시간 한국어 AI 더빙(TTS) · 배경음(BGM) 보존 · 등시성 발화 길이 제어 · Sortformer 화자 분리
- **5중 TTS 엔진 & 등시성(Isochronous) 발화 길이 제어 (`tts_dubbing_service.py`, `indextts_adapter.py`, `tts-dubber.js`)**:
  - **`Supertonic-3` (CPU ONNX, 44.1kHz)**: VRAM 충돌 없는 초고속 합성 (`F1~F5`, `M1~M5`, 96MB 인메모리 캐시 · C/SIMD 벡터 WSOLA 배속 7.9× 가속 · 다중 코어 2-슬롯 동시 프리페치)
  - **`Edge-TTS` (`edge_adapter.py`)**: Microsoft 신경망 성우(`SunHi`, `InJoon` 등) 초경량 스트리밍 합성 및 타임아웃 시 Supertonic 자동 폴백
  - **`Qwen3-TTS 0.6B` (격리 CUDA 워커 `data/runtime/qwen_tts_venv`)**: 성우 모드(`CustomVoice`) 및 원음 클론(`Base`) 지원 (`data/models/` 오프라인 로드 연동)
  - 확인된 동일 화자의 연속 한국어 대사는 뒤에 남는 시간을 앞 대사에 배분합니다. 대사 시작을 조정하는 범위는 최대 0.35초이며 화자 전환 시각과 원본 자막 시각은 유지합니다.
  - **`IndexTTS 2.5` (`indextts_adapter.py`, arXiv:2506.21619/2601.03888)**: 명시적 토큰 길이(`duration_tokens`) 제어 + 음색/감정 분리 제어(`emotion_prompt`, `emotion_alpha`) 지원, 미연동 시 Supertonic 자동 폴백 + 전 엔진 범용 벡터 WSOLA 등시성 길이 예산 맞춤(`0.86x~1.42x`) 제공
- **0ms 실시간 + 초고속 HTDemucs(20×) 배경음 보존 음원 분리 더빙 (`vocal_separator.py`, `vocal_separation_service.py`, `bgm-preserver.js`)**:
  - 토글 즉시 **0ms WebAudio 3밴드 크로스오버 필터(`135~6200Hz`, `-22dB`)**로 보컬을 억제하고, 백그라운드에서 **초고속·저VRAM `HTDemucs v4`**(RTX 4080 기준 ~20× 실시간 · ~760MB VRAM, 미설치 시 `BS-RoFormer` → `FFmpeg` 3밴드 자동 폴백)가 버전별 불변 롤링 청크(`18s → +40s → +60s → +90s…`, Windows `WinError 32` 방지)를 생성해 **더블 버퍼(`<audio>` 2중 선로딩)**로 0ms 무중단 승격합니다.
  - 보컬 제거 해제·더빙 종료·영상 전환 시 `POST /api/audio/separation/{stem_id}/cancel`로 추론 스텝 단위로 즉시 중단하며, 4개 UI 컨트롤(빠른설정·HUD·오디오믹서·상세설정)이 양방향 동기화됩니다.
- **한국어 TTS 구어체 발음 규칙 & 통합 자막·발음 사전 (`lexicon_service.py`, `korean_number_reader.py`, `pronunciation_ko.py`)**:
  - 언어쌍별 **통합 자막 표기·TTS 발음·오역 금지어 사전(`data/lexicon.db`)**으로 한글 음차 자동 매칭, 세션 자막 즉시 일괄 반영, JSON 가져오기/내보내기를 지원하며, 숫자·단위·외래어 발음 사전(`pronunciation_rules_ko.json`)을 자동 결합합니다.
- **Streaming Sortformer 도착순서 화자 캐시 & CAM++ 선비교 고속 성별 판별 (`speaker_diarizer.py`, `w2v2-L-robust-6`, `CAM++`)**:
  - `ArrivalOrderSpeakerCache`(arXiv:2507.18446 원리 Top-K 앵커 캐시) + 고속 `WeSpeaker CAM++` 선비교(`sim>=0.72` 동일 화자 시 `w2v2-L` 중복 추론 생략, ~9× 가속)로 청크 경계·스킵 구간에서도 화자 ID 역전 없이 빠르게 성우를 매칭하며, 발화 중(파랑 `.active-seg`)과 최근/일시정지(회색 `.recent-seg`) 자막을 상호 배타적으로 마킹합니다.

### 5. 키프레임 OCR/VLM 맥락 추출 · 차세대 ASR · 30fps 하드섭 · 사전/단어장
- **키프레임 화면 텍스트 OCR/VLM 맥락 자동 주입 (`visual_context.py`, `visual_context_service.py`, `POST /api/media/visual-context`)**:
  - 로컬 영상 재생 시작 시 비차단 백그라운드로 슬라이드·코드·인물 명패의 고유명사를 무VRAM `RapidOCR`(또는 `VLM_BASE_URL` 설정 시 `Qwen3-VL` / `InternVL 3.5`, 실패 시 RapidOCR 폴백)로 추출해 ASR 핫워드와 자동 용어집에 즉시 주입합니다.
- **차세대 ASR 프리셋 7종 (`faster_whisper_adapter.py`, `parakeet_adapter.py`, `qwen3_asr_adapter.py`, `crisper_whisper_adapter.py`, `nextgen_streaming_adapters.py`)**:
  - `Whisper Large-v3`, `Parakeet-TDT 0.6B v3`(무VRAM), `Qwen3-ASR 0.6B/1.7B`에 더해 **`CrisperWhisper 2.0`**(`intended`/`verbatim` 이중 전사 정책), **`VibeVoice-ASR`**(단일 패스 ASR+화자+핫워드), **`Moonshine v2`**(에르고딕 슬라이딩 윈도우 ONNX) 어댑터를 지원합니다.
- **30fps 하드섭 OCR 추출 (`core/infra/subtitle/hardsub_ocr.py`, 에이전트 스킬 `.agents/skills/hardsub-smi-extractor`)**:
  - 120초 이상 영상의 병렬 경로는 기본 초당 12회 자막 획의 변화를 검사합니다. 각 구간의 대표 프레임을 읽고 인식 신뢰도가 낮으면 앞뒤 프레임과 대조합니다.
  - 화면 하단 고정 자막을 프레임 단위로 추출해 한/영 통합 `.smi`(KRCC+ENCC) 및 `.ko.smi`/`.en.smi`/`.srt` 생성
- **단어 클릭 사전 & 어학 단어장 (`lookup_service.py`, `vocabulary_repo.py`)**: Jisho / Free Dictionary API 조회, Anki/CSV/TSV 내보내기, 용어집 일괄 반영

---

## 📦 로컬 AI 모델 저장소 구성 (`data/`)

음성인식 · 번역 · OCR · 더빙 · 화자 분리 모델이 앱 내부 `data/`에 통합 관리됩니다.

| 분야 | 모델 / 런타임 | 저장 위치 |
| :--- | :--- | :--- |
| **번역 · 요약 LLM** | `unsloth/gemma-3-12b-it-GGUF`, `IndexTeam/Index-Translate-9B-GGUF`, `unsloth/Qwen3-4B-Instruct-2507-GGUF`(요약 사이드카), `llama.cpp` CUDA | `data/models/`, `data/runtime/llama_cpp/` |
| **음성 인식 (ASR)** | `Systran/faster-whisper-large-v3`, `istupakov/parakeet-tdt-0.6b-v3-onnx`, `Qwen3-ASR`, `CrisperWhisper 2.0`, `VibeVoice-ASR`, `Moonshine v2` | `data/models/` |
| **영상 글자인식 · 시각 맥락** | `RapidOCR PP-OCRv4/v3` (무VRAM 기본), `Qwen/Qwen3-VL-4B-Instruct` (선택 VLM) | `data/runtime/models/`, `data/models/` |
| **음원 분리 · 음성 향상** | `HTDemucs v4` (실시간 20× 기본), `BS-RoFormer` (정밀 선택), `ClearerVoice-Studio` (선택), FFmpeg 3밴드 폴백 | `data/models/vocal_separation/`, `data/tmp/vocal_stems/` |
| **AI 더빙 (TTS)** | `supertonic3` (ONNX), `edge-tts`, `Qwen3-TTS 0.6B (CustomVoice / Base)`, `IndexTeam/IndexTTS-2.5` (선택 등시성 서버) | `data/models/`, `data/runtime/qwen_tts_venv/` |
| **화자 · 성별 분석** | `w2v2_age_gender_6`, `voice_gender_onnx_q8`, `wespeaker_campplus_onnx`, `nvidia/diar_streaming_sortformer_4spk-v2` (선택) | `data/models/` |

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
├── install_snapplayer.bat           # 원클릭 .venv·CUDA PyTorch·FFmpeg·yt-dlp 설치기
├── start_snapplayer.bat             # Windows 데스크톱 앱 실행 런처 (--console 시 콘솔 모드)
├── desktop_app.py                   # PyWebView 무콘솔 데스크톱 창, 코드 리비전 감시, 핫리프레시(--refresh)
├── console_launcher.py              # 콘솔 소유권 락, 안전 재시작, 브라우저 분리 실행
├── server.py                        # FastAPI 앱 진입점 및 런타임 싱글턴/스트림 브릿지
├── cli.py                           # 일괄 자막 생성 및 GPU 환경 진단 CLI
├── config.py                        # AppSettings(.env), APP_VERSION SSOT, 쓰기 가능 데이터 루트 해석
├── pyproject.toml                   # 독립 패키지 명세 (snapplayer v0.3.0)
├── api/
│   ├── schemas.py                   # Pydantic 요청/응답 스키마
│   └── routers/                     # audio, jobs, lexicon, media, player, summary_vocab, system, tts, youtube_account
├── core/
│   ├── domain/                      # 도메인 모델(PipelineOptions, VocalSeparationResult 등) & ABC 인터페이스
│   ├── service/                     # live_player, live/, pipeline, batch_queue, vocal_separation, visual_context,
│   │                                # lexicon, tts_dubbing, summary, model_manager, youtube_subscription_feed
│   └── infra/                       # asr, translation, tts, subtitle, media, dictionary, repository, port_helper, managed_process
├── ui/
│   ├── index.html / style.css / tokens.css
│   ├── app.js                       # 플레이어·SSE·설정 제어 메인 컨트롤러
│   ├── modules/                     # i18n(SnapI18n), store, core-state, bgm-preserver, channel-library,
│   │                                # clipboard-youtube, lexicon-modal, batch-studio, dict-and-vocab, model-manager,
│   │                                # saved-and-cache, summary-modal, tooltip-manager, youtube-player
│   └── tts-dubber.js / player-audio.js / auto-scroll-controller.js / overlay-speaker.js
├── scripts/
│   ├── build_dist.py                # 최소 용량 클린 배포판·ZIP 아카이브 생성기
│   ├── setup_runtime.py             # FFmpeg/FFprobe·yt-dlp 자동 점검/설치기
│   └── browser_e2e_smoke.mjs        # Chromium CDP Core E2E + 3,000행 피드 성능 스모크
├── .github/workflows/ci.yml         # Frontend JS/Node UI + Windows Python/Wheel/Browser E2E CI
├── .agents/skills/                  # hardsub-smi-extractor 등 전용 에이전트 스킬
├── docs/
│   ├── SETUP.md / ARCHITECTURE.md / MAINTENANCE.md / DEPLOYMENT.md
│   ├── OAUTH_VERIFICATION_GUIDE.md / index.html / privacy.html / terms.html
│   ├── images/                      # UI 스크린샷 (TED-Ed 실영상 기반)
│   └── reports/                     # 기술 검토 · 벤치마크 · 복구 검증 리포트 아카이브
├── tests/                           # 백엔드(pytest) 및 프론트엔드(node:test *.cjs) 테스트
└── data/                            # 로컬 모델, 런타임(bin, llama_cpp, qwen_tts_venv), DB, DPAPI 토큰, 캐시
```

- **안전 재시작 & 프로세스 정리**: 데스크톱 창이 열린 상태에서 [`start_snapplayer.bat`](./start_snapplayer.bat) 을 다시 실행하면 코드 변경 여부를 판별해 같은 창에서 즉시 UI/서버를 안전 갱신(`--refresh`)합니다(전체 재시작은 `start_snapplayer.bat --restart`, 콘솔 모드는 `start_snapplayer.bat --console`). 콘솔 모드에서 창(`X`)을 닫거나 `Ctrl+C`를 누르면 Windows Job Object가 하위 프로세스를 함께 회수합니다.
- **테스트·오프라인 환경변수**: 브라우저 자동 실행 억제는 `SNAPPLAYER_NO_BROWSER=1`, 데이터 경로 분리는 `SNAPPLAYER_DATA_DIR`, 오프라인 모델 다운로드 차단은 `HF_HUB_OFFLINE=1`을 사용합니다.

---

## 🧪 테스트 · CI 및 클린 배포 검증

```powershell
# 1. 전체 백엔드 단위·통합 테스트 (CI와 동일한 오프라인 모드 시뮬레이션 가능)
$env:HF_HUB_OFFLINE='1'; .venv\Scripts\python.exe -m pytest -q

# 2. 패키징 · 클린 배포판 · 실제 Chromium Browser E2E 테스트
.venv\Scripts\python.exe -m pytest tests/test_dist_packaging.py tests/test_packaging_wheel.py tests/test_browser_e2e.py -q

# 3. 프론트엔드 JS 문법 검사 및 전체 Node UI 단위 테스트 (.cjs 전체)
node --check ui\app.js
Get-ChildItem ui\*.js, ui\modules\*.js | ForEach-Object { node --check $_.FullName }
node --test tests\*.cjs

# 4. 최소 용량 클린 배포본 및 ZIP 아카이브 빌드
.venv\Scripts\python.exe scripts\build_dist.py --target build\SnapPlayer-dist --clean --zip build\SnapPlayer-v0.3.0.zip --no-oauth
```

---

## 라이선스 및 상용 이용

SnapPlayer 자체 코드에는 현재 **프로젝트 라이선스가 없습니다**. 포함된 글꼴·라이브러리와 선택형 모델에는 각 배포처의 이용 조건이 적용됩니다. [제3자 라이선스 고지](THIRD_PARTY_NOTICES.md)

향후 별도 유료 상용 라이선스를 제공할 수 있습니다. 이용 조건은 저장소 소유자 [@tlwh1](https://github.com/tlwh1) 또는 [tlwh11@gmail.com](mailto:tlwh11@gmail.com)으로 문의해 주세요.
