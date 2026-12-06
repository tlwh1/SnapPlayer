# SnapPlayer 아키텍처 가이드

> 이 문서는 SnapPlayer의 5계층 클린 아키텍처, End-to-End 차세대 AI 파이프라인(음원 분리 · Sortformer 화자 캐시 · 차세대 ASR · 키프레임 OCR/VLM 맥락 주입 · 등시성 AI 더빙), 추상 인터페이스 확장 계약(OCP) 및 VRAM 예산 관리 전략을 정리합니다.
>
> 일상적인 유지보수 체크리스트와 트러블슈팅은 [`docs/MAINTENANCE.md`](./MAINTENANCE.md), 설치 안내는 [`docs/SETUP.md`](./SETUP.md), 배포·릴리스 관리는 [`docs/DEPLOYMENT.md`](./DEPLOYMENT.md), 프로젝트 개요는 [`../README.md`](../README.md)를 참고하세요.

---

## 1. End-to-End 차세대 AI 미디어 파이프라인

```mermaid
flowchart TB
  MEDIA["영상 / 오디오 입력<br/>(로컬 MP4·MKV · YouTube HLS)"]

  subgraph P1["1순위: 실시간 0ms + HTDemucs(20x) 배경음 보존 음원 분리"]
    SEP["VocalSeparationService<br/>(불변 리비전 롤링 청크 · 진행률/ETA · 즉시 취소 · LRU)"]
    ROF["HtDemucsAdapter (20x · 760MB VRAM 기본)<br/>→ MelBandRoFormer / FFmpeg 3밴드 폴백"]
    BGM["더블버퍼 BgmPreserver + 0ms WebAudio 3밴드 필터<br/>+ 상단 칩·타임라인·믹서 진행률 노출"]
    SEP --> ROF --> BGM
  end

  subgraph P3["3순위: 키프레임 화면 맥락 추출 (비차단 백그라운드)"]
    KF["OpenCV 키프레임 샘플러"]
    VLM["VlmVisualContextExtractor<br/>(Qwen3-VL / InternVL, OpenAI-호환)"]
    OCR["RapidOcrVisualContextExtractor<br/>(무VRAM CPU ONNX 기본 폴백)"]
    KF --> VLM
    VLM -.->|미설정/오류 폴백| OCR
  end

  subgraph P2["2순위: FireRedVAD · Word-Timeline SSOT ASR & 고속 화자 분리"]
    LID["사전 언어 감지 (VoxLingua107 ONNX · 무VRAM)<br/>+ FireRedVAD ONNX (4-State 히스테리시스)"]
    ASR["AsrEngineRegistry + Word-Timeline SSOT<br/>Parakeet v3 (무VRAM) · Faster-Whisper · Qwen3-ASR<br/>CrisperWhisper 2.0 · VibeVoice-ASR · Moonshine v2"]
    DIAR["OnlineSpeakerClusterer (CAM++ 선비교 고속 성별 캐시) +<br/>ArrivalOrderSpeakerCache (Sortformer AOSC)"]
    LID --> ASR --> DIAR
  end

  subgraph TRANS["번역 · 통합 사전 · 품질 게이트"]
    LEX["LexiconService (data/lexicon.db)<br/>자막 표기 · TTS 발음 · 오역 금지어 · 한글 음차 매칭"]
    TR["TranslatorRegistry<br/>llama.cpp CUDA (Gemma-3 12B / Index-9B / E2B) · OpenAI-호환"]
    QG["Selective Quality Gate +<br/>RegisterPolicy + ClauseProjection"]
    TR --> QG
    LEX --> TR
    LEX --> QG
  end

  subgraph P4["4순위: 등시성(Isochronous) AI 더빙"]
    TTS_SVC["TtsDubbingService<br/>등시성 발화 길이 예산 맞춤 (네이티브 / WSOLA)"]
    TTS_REG["TtsEngineRegistry<br/>Edge-TTS · Supertonic-3 · Qwen3-TTS · IndexTTS 2.5"]
    TTS_SVC --> TTS_REG
  end

  MEDIA --> SEP
  MEDIA --> KF
  MEDIA --> LID
  VLM -->|고유명사·용어 힌트| ASR
  VLM -->|용어집 힌트| TR
  OCR -->|고유명사 핫워드| ASR
  LEX -->|ASR 핫워드| ASR
  DIAR --> TR
  QG -->|SSE subtitle / subtitle_update| TTS_SVC
  LEX -->|TTS 발음 규칙| TTS_SVC
```

---

## 2. 계층별 의존성 구조 (Separation of Concerns)

| 계층 | 핵심 모듈 | 책임 | 의존 방향 |
| :--- | :--- | :--- | :--- |
| **UI (`ui/`)** | `index.html`, `app.js`, `tts-dubber.js`, `locales/{ko,en,ja}.js`, `modules/{i18n,bgm-preserver,channel-library,clipboard-youtube,media-session,player-exports,lexicon-modal,store,...}.js` | 플레이어 제어, `SnapI18n` 다국어 UI(`ko`/`en`/`ja`), 인라인 `YouTube 홈 ↔ 플레이어` 스테이지 전환, 미디어 열기·세션 경계·내보내기 대기열 관리, 클립보드 YouTube 감지·썸네일 팝업, SSE 수신, BGM 스템 동기화, 통합 사전 UI | HTTP/SSE → `api/` |
| **API (`api/`, `server.py`)** | `api/schemas.py`, `api/routers/{audio,jobs,lexicon,media,player,summary_vocab,system,tts}.py` | Pydantic 요청 검증, 로컬 접근 제어(`LocalAccessMiddleware`), 서비스 싱글턴 조립 | `api/` → `core/service/` |
| **Service (`core/service/`)** | `live_player_service.py`, `live/{overlap_merger,chunk_word_boundary,manager}.py`, `domain_memory_service.py`, `pipeline_service.py`, `vocal_separation_service.py`, `visual_context_service.py`, `tts_dubbing_service.py`, `lexicon_service.py`, `model_manager_service.py`, `summary_service.py` | 유스케이스 조율, 실시간 스트리밍 스케줄링·병합, 유사 영상 무VRAM 지식 예열, 비동기 작업 코얼레싱, 모델 번들 온보딩, 캐시 수명·LRU 관리 | `core/service/` → `core/domain/` + `core/infra/` |
| **Domain (`core/domain/`)** | `models.py`, `domain_memory.py`, `interfaces.py` | 불변 도메인 모델(`AsrSegment`, `SubtitleSegment`, `VocalSeparationResult`, `VisualContextSnapshot`) 및 ABC 계약 | 외부 프레임워크 무의존 |
| **Infra (`core/infra/`)** | `asr/`, `translation/`, `tts/`, `subtitle/`, `media/`, `repository/` (`domain_memory_repo.py` 등), `dictionary/` | 외부 모델/엔진 어댑터, SQLite 저장소, FFmpeg/OpenCV/RapidOCR/ONNX/HTTP 연동 | `core/domain/` 구현 |

---

## 3. 추상 인터페이스(ABC) 확장 계약 (OCP)

신규 엔진·백엔드를 추가할 때 기존 서비스 계층을 수정하지 않고 [`core/domain/interfaces.py`](../core/domain/interfaces.py)의 추상 클래스를 구현해 레지스트리에 등록합니다.

| 인터페이스 | 레지스트리 / 서비스 | 구현 어댑터 | 비고 |
| :--- | :--- | :--- | :--- |
| `AsrEngineInterface` | [`AsrEngineRegistry`](../core/infra/asr/registry.py) | `FasterWhisperAsrAdapter`, `ParakeetOnnxAsrAdapter`, `Qwen3AsrAdapter`, `CrisperWhisperAsrAdapter`, `VibeVoiceAsrAdapter`, `MoonshineV2AsrAdapter`, `WhisperJavCliAsrAdapter` | `ASR_PRESETS` 및 `resolve_asr_backend()` 연동 |
| `TranslatorInterface` | [`TranslatorRegistry`](../core/infra/translation/registry.py) | `LlamaCppTranslatorAdapter`, `OpenAiCompatTranslatorAdapter`, `PassthroughTranslatorAdapter` | 16GB VRAM 동적 슬롯 프로파일 연동 |
| `TtsEngineInterface` | [`TtsEngineRegistry`](../core/infra/tts/registry.py) | `EdgeTtsAdapter`, `SupertonicTtsAdapter`, `Qwen3TtsAdapter`, `IndexTts2Adapter` | `supports_duration_control` 플래그로 1-패스/WSOLA 자동 분기 |
| `VocalSeparatorInterface` | [`VocalSeparatorRegistry`](../core/infra/media/vocal_separator.py) | `HtDemucsAdapter`, `MelBandRoFormerAdapter`, `FfmpegCenterCancelSeparator` | `auto` 모드 시 `HTDemucs v4`(실시간 20× · 760MB) 우선 → `BS-RoFormer` → `FFmpeg` 3밴드 자동 폴백 |
| `SpeechEnhancerInterface` | [`VocalSeparatorRegistry`](../core/infra/media/vocal_separator.py) | `ClearerVoiceSpeechEnhancer` | `clearvoice` 미설치 시 FFmpeg FFT 디노이저 자동 폴백 |
| `VisualContextExtractorInterface` | [`VisualContextService`](../core/service/visual_context_service.py) | `VlmVisualContextExtractor`, `RapidOcrVisualContextExtractor` | VLM 미설정/오류 시 무VRAM RapidOCR 자동 폴백 |

---

## 4. VRAM 예산 관리 및 무중단 폴백 매트릭스

16GB VRAM 단일 GPU 환경(예: RTX 4080)에서 모든 기능이 안정적으로 공존하도록 기본 경로를 CPU/ONNX 우선·GPU 동적 예산제로 설계했습니다.

| 기능 | 권장 SOTA 백엔드 | 기본 내장 폴백 (0 추가 패키지) | VRAM 점유 (기본) |
| :--- | :--- | :--- | :--- |
| **1순위 · 음원 분리** | `HTDemucs v4` (실시간 20× 기본) / `BS-RoFormer` (정밀 선택) | 0ms WebAudio 3밴드 필터 + `FfmpegCenterCancelSeparator` | ~760 MB (`HTDemucs`) / ~1.6 GB (`RoFormer`) / 0 MB (`FFmpeg`) |
| **1순위 · 음성 향상** | `ClearerVoice-Studio` (`MossFormer2_SE_48K`) | FFmpeg `highpass/lowpass/afftdn` | 0 MB (FFmpeg CPU) |
| **2순위 · 화자 분리** | `OnlineSpeakerClusterer` (`CAM++` 선비교 + `w2v2` 3초 캡) / `Sortformer v2` | `ArrivalOrderSpeakerCache` + 음향 F0 | 0 MB (CPU ONNX) |
| **2순위 · 차세대 ASR** | `Parakeet v3` (무VRAM · 물리코어 스레드) / `Whisper Large-v3` / `CrisperWhisper 2.0` | `FireRedVAD ONNX` (2.2MB CPU) + `Word-Timeline SSOT` | 0 MB (Parakeet/FireRedVAD) / ~3 GB (Whisper) |
| **3순위 · 화면 맥락 추출** | `Qwen3-VL` / `InternVL 3.5` (`VLM_BASE_URL`) | `RapidOcrVisualContextExtractor` (`cv2` + `rapidocr_onnxruntime`) | 0 MB (CPU ONNX) |
| **4순위 · 등시성 AI 더빙** | `Supertonic-3` (2-슬롯 병렬 프리페치 + C/SIMD 벡터 WSOLA) / `IndexTTS 2.5` | `Edge-TTS` + 범용 벡터 WSOLA 등시성 맞춤 | 0 MB (Supertonic/Edge) / ~2.5 GB (Qwen3/IndexTTS) |

- `_unload_all_cached_models()`([`server.py`](../server.py))가 ASR · 번역 LLM · TTS · 음원 분리 레지스트리의 VRAM/메모리를 일괄 회수합니다.
- GPU TTS(`qwen3`, `qwen3_clone`) 활성화 시 `_build_live_translator_profile()`이 LLM 병렬 슬롯과 `fit_target_mb`를 자동 축소해 OOM을 예방합니다.
- 더빙·재생 핵심 3종 최적화(`enable_adaptive_degradation`, `enable_closed_loop_dubbing`, `enable_isochronous_dubbing` in [`config.py`](../config.py))는 기본 `True`로 상시 활성화되어 별도 실험 옵션 없이 버퍼 안정화와 발화 길이 맞추기를 수행합니다.

---

## 5. 다국어(I18n) · 인라인 YouTube 홈 · 클린 배포 아키텍처

- **확장형 다국어 인프라 (`SnapI18n` · [`ui/modules/i18n.js`](../ui/modules/i18n.js) · [`ui/locales/{ko,en,ja}.js`](../ui/locales/ko.js))**:
  - 코어 레지스트리(`registerLocale`, `getSupportedLocales`, `getDateLocale`, `onChange`)와 언어별 로케일 팩(`ko`, `en`, `ja`)을 분리해 시스템 로케일(`auto` → `ko`/`en`/`ja`) 해석, 기본 출력 번역 언어(`getDefaultOutputLang()`), **프로그램 정보** 탭(`GET /api/system/info`)까지 일관되게 현지화합니다.
- **인라인 `YouTube 홈 ↔ 자막 플레이어` 단일 스테이지 & WebView2 도킹**:
  - [`desktop_app.py`](../desktop_app.py)가 메인 창과 동일 `WEBVIEW_PROFILE_DIR`(`data/webview_profile`)를 공유하는 자식 Edge `WebView2` 컨트롤(`sync_youtube_home_browser`)을 호스팅하며, 비밀번호·2FA 폴백 가드(`disableEmbeddedPasskeys`)와 팝업·드롭다운 오버레이 시 `CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png)` 스냅샷(`.youtube-home-snapshot`) 보존으로 깜빡임 없는 겹침을 제공합니다.
  - [`ui/modules/channel-library.js`](../ui/modules/channel-library.js)가 `#showPlayerModeBtn`과 `#openYoutubeExplore`로 같은 스테이지의 플레이어와 YouTube 화면을 전환합니다. 두 화면은 각자의 재생 상태를 유지합니다. 이어보기 요청은 자식 WebView2의 `#snapplayer-youtube-handoff`에서 `handoff_control` 메시지로 전달하고, 일반 플레이어에서는 `#resumeInYoutubeBtn`을 사용합니다. 일반 영상은 하단 조작부, 쇼츠는 영상 옆 조작 버튼 열에서 이어보기를 실행합니다. 이 모듈은 `Alt+←`·마우스 뒤로가기와 시작 화면(`player`/`youtube`)도 제어합니다.
  - 이어보기는 원본을 재생하면서 대상 영상과 오디오를 음소거로 준비한 뒤 재생 위치를 맞춰 전환합니다. 전환 직후의 재생 위치를 자막 세션의 시작 시각으로 넘겨 첫 8초 구간을 우선 처리합니다. 처리바는 세션이 전달한 `covered_intervals`를 파란 구간으로 표시합니다.
  - [`ui/modules/bgm-preserver.js`](../ui/modules/bgm-preserver.js)는 현재 재생 시각의 반주가 로드되고 영상과 동기화되면 반주로 전환합니다. 첫 반주가 준비되기 전에는 원음을 유지하고, 전환한 반주는 더빙 구간 사이에도 계속 재생합니다.
- **쓰기 가능 데이터 루트 분리 & 클린 배포 (`config.py`, `scripts/build_dist.py`)**:
  - [`config.resolve_app_data_root()`](../config.py#L37-L51)가 소스 체크아웃(`pyproject.toml` 기준), `wheel` 격리 설치(`%LOCALAPPDATA%\SnapPlayer`), `SNAPPLAYER_DATA_DIR` 오버라이드를 자동 구분해 코드 영역과 사용자 데이터(`data/`, `output/`)를 분리합니다.
  - 배포·설치·온보딩 상세 절차는 [`docs/DEPLOYMENT.md`](./DEPLOYMENT.md)를 참고하세요.
