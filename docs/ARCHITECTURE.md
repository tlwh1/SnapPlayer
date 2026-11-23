# SnapPlayer 아키텍처 가이드

> 이 문서는 SnapPlayer의 5계층 클린 아키텍처, End-to-End 차세대 AI 파이프라인(음원 분리 · Sortformer 화자 캐시 · 차세대 ASR · 키프레임 OCR/VLM 맥락 주입 · 등시성 AI 더빙), 추상 인터페이스 확장 계약(OCP) 및 VRAM 예산 관리 전략을 정리합니다.
>
> 일상적인 유지보수 체크리스트와 트러블슈팅은 [`docs/MAINTENANCE.md`](./MAINTENANCE.md), 프로젝트 개요는 [`../README.md`](../README.md)를 참고하세요.

---

## 1. End-to-End 차세대 AI 미디어 파이프라인

```mermaid
flowchart TB
  MEDIA["영상 / 오디오 입력<br/>(로컬 MP4·MKV · YouTube HLS)"]

  subgraph P1["1순위: 배경음(BGM/SFX) 보존 음원 분리"]
    SEP["VocalSeparationService<br/>(비동기 코얼레싱 · 디스크 LRU 캐시)"]
    ROF["Mel-Band RoFormer / ClearerVoice<br/>(미설치 시 FFmpeg 센터 감쇠 폴백)"]
    BGM["반주 스템 서빙 (/api/audio/separation/*)<br/>→ UI BgmPreserver 실시간 동기화"]
    SEP --> ROF --> BGM
  end

  subgraph P3["3순위: 키프레임 화면 맥락 추출 (비차단 백그라운드)"]
    KF["OpenCV 키프레임 샘플러"]
    VLM["VlmVisualContextExtractor<br/>(Qwen3-VL / InternVL, OpenAI-호환)"]
    OCR["RapidOcrVisualContextExtractor<br/>(무VRAM CPU ONNX 기본 폴백)"]
    KF --> VLM
    VLM -.->|미설정/오류 폴백| OCR
  end

  subgraph P2["2순위: 스트리밍 ASR & Sortformer 화자 분리"]
    LID["사전 언어 감지 (VoxLingua107 ONNX · 무VRAM)"]
    ASR["AsrEngineRegistry<br/>Faster-Whisper · Parakeet v3 · Qwen3-ASR<br/>CrisperWhisper 2.0 · VibeVoice-ASR · Moonshine v2"]
    DIAR["OnlineSpeakerClusterer +<br/>ArrivalOrderSpeakerCache (Sortformer AOSC)<br/>(선택: NeMo Sortformer v2)"]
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
| **UI (`ui/`)** | `index.html`, `app.js`, `tts-dubber.js`, `modules/bgm-preserver.js`, `modules/lexicon-modal.js`, `modules/store.js` | 플레이어 제어, SSE 수신, 활성(파랑)/최근(회색) 자막 하이라이트, BGM 스템 동기화, 통합 사전 UI | HTTP/SSE → `api/` |
| **API (`api/`, `server.py`)** | `api/schemas.py`, `api/routers/{audio,jobs,lexicon,media,player,summary_vocab,system,tts}.py` | Pydantic 요청 검증, 로컬 접근 제어(`LocalAccessMiddleware`), 서비스 싱글턴 조립 | `api/` → `core/service/` |
| **Service (`core/service/`)** | `live_player_service.py`, `pipeline_service.py`, `vocal_separation_service.py`, `visual_context_service.py`, `tts_dubbing_service.py`, `lexicon_service.py`, `model_manager_service.py` | 유스케이스 조율, 비동기 작업 코얼레싱, 캐시 수명·LRU 관리, 스트리밍 스케줄링 | `core/service/` → `core/domain/` + `core/infra/` |
| **Domain (`core/domain/`)** | `models.py`, `interfaces.py` | 불변 도메인 모델(`AsrSegment`, `SubtitleSegment`, `VocalSeparationResult`, `VisualContextSnapshot`) 및 ABC 계약 | 외부 프레임워크 무의존 |
| **Infra (`core/infra/`)** | `asr/`, `translation/`, `tts/`, `subtitle/`, `media/`, `repository/`, `dictionary/` | 외부 모델/엔진 어댑터, SQLite 저장소, FFmpeg/OpenCV/RapidOCR/ONNX/HTTP 연동 | `core/domain/` 구현 |

---

## 3. 추상 인터페이스(ABC) 확장 계약 (OCP)

신규 엔진·백엔드를 추가할 때 기존 서비스 계층을 수정하지 않고 [`core/domain/interfaces.py`](../core/domain/interfaces.py)의 추상 클래스를 구현해 레지스트리에 등록합니다.

| 인터페이스 | 레지스트리 / 서비스 | 구현 어댑터 | 비고 |
| :--- | :--- | :--- | :--- |
| `AsrEngineInterface` | [`AsrEngineRegistry`](../core/infra/asr/registry.py) | `FasterWhisperAsrAdapter`, `ParakeetOnnxAsrAdapter`, `Qwen3AsrAdapter`, `CrisperWhisperAsrAdapter`, `VibeVoiceAsrAdapter`, `MoonshineV2AsrAdapter`, `WhisperJavCliAsrAdapter` | `ASR_PRESETS` 및 `resolve_asr_backend()` 연동 |
| `TranslatorInterface` | [`TranslatorRegistry`](../core/infra/translation/registry.py) | `LlamaCppTranslatorAdapter`, `OpenAiCompatTranslatorAdapter`, `PassthroughTranslatorAdapter` | 16GB VRAM 동적 슬롯 프로파일 연동 |
| `TtsEngineInterface` | [`TtsEngineRegistry`](../core/infra/tts/registry.py) | `EdgeTtsAdapter`, `SupertonicTtsAdapter`, `Qwen3TtsAdapter`, `IndexTts2Adapter` | `supports_duration_control` 플래그로 1-패스/WSOLA 자동 분기 |
| `VocalSeparatorInterface` | [`VocalSeparatorRegistry`](../core/infra/media/vocal_separator.py) | `MelBandRoFormerAdapter`, `FfmpegCenterCancelSeparator` | `auto` 모드 시 RoFormer 우선, 미설치 시 FFmpeg 자동 폴백 |
| `SpeechEnhancerInterface` | [`VocalSeparatorRegistry`](../core/infra/media/vocal_separator.py) | `ClearerVoiceSpeechEnhancer` | `clearvoice` 미설치 시 FFmpeg FFT 디노이저 자동 폴백 |
| `VisualContextExtractorInterface` | [`VisualContextService`](../core/service/visual_context_service.py) | `VlmVisualContextExtractor`, `RapidOcrVisualContextExtractor` | VLM 미설정/오류 시 무VRAM RapidOCR 자동 폴백 |

---

## 4. VRAM 예산 관리 및 무중단 폴백 매트릭스

16GB VRAM 단일 GPU 환경(예: RTX 4080)에서 모든 기능이 안정적으로 공존하도록 기본 경로를 CPU/ONNX 우선·GPU 동적 예산제로 설계했습니다.

| 기능 | 권장 SOTA 백엔드 | 기본 내장 폴백 (0 추가 패키지) | VRAM 점유 (기본) |
| :--- | :--- | :--- | :--- |
| **1순위 · 음원 분리** | `Mel-Band RoFormer` (`audio-separator`) | `FfmpegCenterCancelSeparator` (스테레오 센터 감쇠) | 0 MB (FFmpeg CPU) / ~1.5 GB (RoFormer) |
| **1순위 · 음성 향상** | `ClearerVoice-Studio` (`MossFormer2_SE_48K`) | FFmpeg `highpass/lowpass/afftdn` | 0 MB (FFmpeg CPU) |
| **2순위 · 화자 분리** | `Streaming Sortformer v2` (`nemo_toolkit`) | `OnlineSpeakerClusterer` + `ArrivalOrderSpeakerCache` (`CAM++` ONNX) | 0 MB (CPU ONNX) |
| **2순위 · 차세대 ASR** | `CrisperWhisper 2.0` / `VibeVoice-ASR` / `Moonshine v2` | `Parakeet v3` (무VRAM) / `Faster-Whisper Large-v3` | 0 MB (Parakeet/Moonshine) / ~3 GB (Whisper) |
| **3순위 · 화면 맥락 추출** | `Qwen3-VL` / `InternVL 3.5` (`VLM_BASE_URL`) | `RapidOcrVisualContextExtractor` (`cv2` + `rapidocr_onnxruntime`) | 0 MB (CPU ONNX) |
| **4순위 · 등시성 AI 더빙** | `IndexTTS 2.5` (`INDEXTTS_API_URL`, 명시적 토큰 길이 제어) | 범용 WSOLA 등시성 맞춤 + `Supertonic-3` / `Edge-TTS` | 0 MB (Supertonic/Edge) / ~2.5 GB (Qwen3/IndexTTS) |

- `_unload_all_cached_models()`([`server.py`](../server.py))가 ASR · 번역 LLM · TTS · 음원 분리 레지스트리의 VRAM/메모리를 일괄 회수합니다.
- GPU TTS(`qwen3`, `qwen3_clone`) 활성화 시 `_build_live_translator_profile()`이 LLM 병렬 슬롯과 `fit_target_mb`를 자동 축소해 OOM을 예방합니다.
