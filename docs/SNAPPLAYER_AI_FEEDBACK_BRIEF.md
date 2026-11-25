# SnapPlayer 기술 현황 및 외부 AI 피드백 검토 브리핑

> **문서 목적**: 이 문서는 실시간 한국어 AI 자막·더빙 로컬 미디어 스튜디오 **SnapPlayer**의 실제 아키텍처, 구현 완료 기능, 이전 AI 피드백에 대한 기술적 평가, 그리고 앞으로 해결하고자 하는 핵심 과제를 정리한 자료입니다.  
> **외부 AI에게 요청하는 피드백 방향**: 아래 내용을 참고하여 **이미 구현된 기본 파이프라인은 반복 제안하지 말고**, 현재 구조의 병목 해소·동적 적응 제어·번역-TTS 폐루프 연동 등 **한 단계 더 고도화된 아키텍처와 알고리즘** 중심으로 구체적인 개선안을 제시해 주세요.

---

## 1. SnapPlayer 한눈에 보기

- **프로젝트 성격**: 클라우드 유료 API 과금 없이 로컬 GPU/CPU에서 동작하는 **실시간 AI 자막 + 남·여 화자별·원음 클론 AI 더빙 + 20× 배경음 보존 음원 분리 + 12~30fps 하드섭 OCR 추출** 미디어 플레이어 (로컬 MP4/MKV 및 YouTube HLS 지원)
- **기술 스택**:
  - **Backend**: Python (`FastAPI`), `SQLite` 캐시/세션/챕터/사전 저장소, `FFmpeg`, `OpenCV`, `llama.cpp` (CUDA), `ONNX Runtime`
  - **Frontend**: Vanilla JS (`ui/app.js`, `ui/tts-dubber.js`, `ui/modules/bgm-preserver.js` 등), `hls.js`, WebAudio API, SSE(Server-Sent Events)
- **5계층 클린 아키텍처**:
  - `UI (ui/)` → `API (api/, server.py)` → `Service (core/service/)` → `Domain (core/domain/)` → `Infra (core/infra/)`
  - 주요 추상 인터페이스(`AsrEngineInterface`, `TranslatorInterface`, `TtsEngineInterface`, `VocalSeparatorInterface`, `VisualContextExtractorInterface`) 기반 레지스트리 패턴 적용

---

## 2. 현재 사용 중인 AI 모델 및 로컬 파이프라인

### 2.1. 음성 인식 (ASR) & VAD & 화자 분리
- **사전 언어 감지 (LID)**: `VoxLingua107 ONNX` (무VRAM CPU) + 유튜브 원어 트랙 메타 + 무음/BGM 인트로 환각 차단 가드
- **VAD**: `FireRedVAD ONNX` (~2.2MB CPU, 무VRAM) + 4-State 히스테리시스 VAD + `Word-Timeline SSOT` (`word_stitcher.py`, `coverage_guard.py`)로 청크 경계 단어 잘림/중복 방지
- **ASR 엔진 (`ASR_PRESETS` & `language_detector.py` 자동 라우팅)**:
  - 영어·유럽 25개국어 기본: `Parakeet-TDT 0.6B v3` (`istupakov/parakeet-tdt-0.6b-v3-onnx`, INT8 CPU, 무VRAM)
  - 일본어·기타 다국어 기본: `Faster-Whisper Large-v3` (`Systran/faster-whisper-large-v3`)
  - 추가 어댑터 지원: `Qwen3-ASR 0.6B/1.7B`, `CrisperWhisper 2.0`, `VibeVoice-ASR`, `Moonshine v2`
- **화자 분리 & 성별 판별**: `OnlineSpeakerClusterer` (`WeSpeaker CAM++` 선비교 고속 캐시 + `w2v2-L-robust-6` 성별 판별) + `ArrivalOrderSpeakerCache` (`Sortformer v2` 도착 순서 기반 Top-K 앵커 캐시로 청크·스킵 구간 화자 ID 역전 방지)

### 2.2. 번역 · 품질 게이트 · 문맥 기억
- **번역 LLM (`llama.cpp` CUDA, 16GB VRAM 동적 슬롯 프로파일)**:
  - `⚡ E2B 초고속 · 더빙`: `translate-gemma-4-sub-e2b-GGUF` (1줄 병렬, 줄밀림 제로)
  - `🚀 9B 고속 · 정확`: `Index-Translate-9B-GGUF` (Q4_K_M, 4문장×6병렬 슬롯)
  - `💎 12B 정밀 · 균형`: `gemma-3-12b-it-GGUF` (4줄 문맥)
  - 요약 사이드카: `Qwen3-4B-Instruct-2507-GGUF` (9B와 무스왑 VRAM 공존)
- **문맥·용어·품질 제어**:
  - **미완결 절 병합·시간축 재투영**: `clause_projection.py`
  - **키프레임 화면 맥락**: `OpenCV` + `RapidOCR` (무VRAM 기본) 또는 `Qwen3-VL`/`InternVL` → 고유명사 ASR 핫워드 및 번역 용어집 주입
  - **자동 용어집 백그라운드 시딩**: 초반 대사 분석 후 고유명사 추출·자동 반영 (`Faster-Whisper`에는 자가참조 환각 방지를 위해 자동 용어집 핫워드 역주입 차단)
  - **통합 사전 (`LexiconService`, `data/lexicon.db`)**: 자막 표기·TTS 발음·오역 금지어·한글 음차 매칭
  - **선별 품질 게이트 (`Selective Quality Gate`, `quality_gate.py`)**: 전체 Reflection 대신 미번역 CJK/영문 잔존, 부정어 누락, 이웃 줄 복제, 어조 이탈, **시각/수량/단위 불일치(`quantity_check.py`)** 등 위험 문장만 선별해 다중 후보 재평가·구제
  - **자동 말투 정책 (`register_policy.py`, `register_consistency.py`)**: 참고 자막/초반 청크·메타데이터·발화 속도(WPM/CPS)·여백 비율·문법 단서를 사전 분석해 해요체/반말을 결정하고 단일 화자 영상은 세션 전체 말투를 고정

### 2.3. 한국어 AI 더빙 (TTS) & 배경음 보존
- **TTS 엔진 (`TtsEngineRegistry`)**:
  - `Supertonic-3` (CPU ONNX, 44.1kHz, 96MB 인메모리 캐시, 2-슬롯 동시 프리페치, 무VRAM)
  - `Edge-TTS` (스트리밍 폴백)
  - `Qwen3-TTS 0.6B` (격리 CUDA 워커: `CustomVoice` 성우 / `Base` 원음 클론)
  - `IndexTTS 2.5` (토큰 길이 `duration_tokens` 제어 + 감정 분리 제어)
- **등시성 길이 맞춤 & 타임라인 배분**:
  - 백엔드(`tts_dubbing_service.py`): C/SIMD 벡터 **WSOLA (`wsola_time_stretch`)**로 음높이를 유지한 채 `0.86x~1.42x` 배속 보정 (`target_duration_sec`, `max_duration_sec`)
  - 프론트엔드(`ui/tts-dubber.js`): `planDubbingTimeline`으로 **동일 화자·음성 연속 한국어 대사에서 뒤쪽 여유 시간을 역방향·순방향 패스로 앞 대사에 배분** (최대 0.35초 범위 내 시작 시각 조정, 화자 전환 시각·원본 좌표 불변)
- **배경음(BGM) 보존**: 토글 즉시 `0ms WebAudio 3밴드 크로스오버 필터` 적용 → 백그라운드에서 `HTDemucs v4` (RTX 4080 기준 ~20× 실시간, ~760MB VRAM) 롤링 청크 생성 후 더블 버퍼 무중단 승격 (`BS-RoFormer` / `FFmpeg` 자동 폴백)

### 2.4. 선행 버퍼링 및 캐싱
- **선행 버퍼 전략**: `lookahead_3m` (재생 위치 앞 3분 우선 확보) / `full` (백그라운드 전체 완성), Seek 시 해당 구간 최우선 번역, 일시정지 시 백그라운드 선행 처리(`PAUSED_LOOKAHEAD`)
- **TTS 프리페치**: 재생 시점 기준 앞 24초 구간 사전 합성 및 오디오 버퍼 캐싱
- **영구 저장소**: 번역 캐시(`SqliteTranslationCache`), 세션 상태, 다국어 챕터(`data/chapter_cache.db`)

---

## 3. 이전 AI 피드백(7가지 자체 엔진 제안) vs SnapPlayer 실제 현황 대조

이전 피드백에서 제안한 7가지 영역을 현재 `SnapPlayer` 코드와 대조하면 다음과 같습니다.

| 제안 영역 | 현재 상태 | 실제 구현 요약 |
| :--- | :---: | :--- |
| **① 실시간 문장 판단 엔진** | **구현 완료** | `FireRedVAD` + `Word-Timeline SSOT` + `clause_projection.py`로 문장 경계·미완결 절 합본·시간축 재투영 처리 중 |
| **② 영상 시간에 맞는 번역 생성** | **구현 완료** | `concise_dubbing` 및 `_condense_overbudget_translations` 구현, `quantity_check.py`로 축약 시 숫자/단위 변조 차단 |
| **③ 실시간 음성 싱크 자동 제어** | **고도화 구현** | 벡터 WSOLA(`wsola_time_stretch`) + 등시성 예산(`target_duration_sec`) + `planDubbingTimeline` 연속 화자 슬롯 배분 적용 (`enable_isochronous_dubbing` 기본값은 `False`) |
| **④ 문맥 기억 엔진** | **구현 완료** | 메타데이터 + 화면 OCR/VLM + `auto_glossary` + `LexiconService` + `Selective Quality Gate` + `register_policy`/`register_consistency` 다층 적용 |
| **⑤ 등장인물별 음성 관리** | **구현 완료** | `CAM++` + `w2v2-L` + `ArrivalOrderSpeakerCache` + 화자별/성별/원음 클론 성우 매핑 |
| **⑥ 성능 기반 자동 모델 선택** | **부분 구현** | 정적 프리셋(`E2B`/`9B`/`12B`), 언어별 무VRAM 라우팅(`Parakeet` vs `Whisper`), VAD 무음 차단, 캐시 재사용은 완료. **재생 중 실시간 부하/버퍼 고갈 감지 동적 강등은 미구현** |
| **⑦ 미래 구간 선행 더빙** | **구현 완료** | `lookahead_3m` / `full` 버퍼링 + Seek 최우선 처리 + 24초 TTS 선행 프리페치 동작 중 |

---

## 4. 이전 AI 피드백에 대한 우리의 기술적 검토

1. **방향성 평가 (✅ 타당함)**
   - 거대 AI 모델을 통째로 학습·대체하지 않고, **모델 사이의 경계(문장 분할·길이 제어·싱크 보정·품질 게이트)를 결정론적 경량 엔진으로 제어**하는 전략은 `SnapPlayer`가 실제로 성공적으로 취하고 있는 핵심 철학과 정확히 일치합니다.

2. **보완/교정이 필요한 부분 (⚠️ 걸러야 할 점)**
   - **"미로 AI(수동 가중치 설계 신경망)를 싱크 제어·버퍼 관리·스케줄링에 직접 적용" 제안은 실익이 낮음**:
     - `planDubbingTimeline`, 버퍼/캐시 무효화, 작업 우선순위 스케줄링은 이미 순수 Python/JS 결정론적 알고리즘으로 마이크로초 단위로 동작하며 단위 테스트(`tests/test_dubbing_timing.cjs` 등)로 검증됩니다. 이를 가중치 행렬로 구현하면 디버깅과 유지보수성만 저하됩니다.
   - **재생 중 대용량 AI 모델 실시간 스왑 제안의 리스크**:
     - `Index-Translate-9B` ↔ `E2B` 또는 `Whisper Large-v3`를 재생 중 언로드·재로드하면 몇 초간 VRAM 스파이크와 끊김이 발생합니다. 런타임 부하 대응은 **모델 교체보다 경량 파라미터 강등**(`selective_reflection` 비활성, 배치 크기 조절, `concise_dubbing` 강제 등)이 훨씬 실용적입니다.
   - **실시간 지연 목표(1~3초)의 전제 차이**:
     - `SnapPlayer`는 생방송 스트림보다 유튜브/로컬 파일 기반 **선행 버퍼링(`lookahead_3m`) 플레이어** 비중이 크므로, 초기 2~7초 이후에는 재생 중 체감 지연이 거의 0초에 가깝게 동작하는 구조입니다.

---

## 5. 외부 AI에게 추가로 자문하고 싶은 실질적 고도화 과제 (Q1~Q5)

이미 위 기반을 갖춘 `SnapPlayer`를 한 단계 더 끌어올리기 위해 아래 5가지 주제에 대한 구체적 설계 아이디어를 요청합니다.

1. **[Q1] 런타임 부하·버퍼 고갈 감지 기반 동적 경량화 (Adaptive Degradation) 제어기**
   - 모델 재로딩 없이, 재생 위치 대비 선행 자막/더빙 버퍼 여유(예: 남은 버퍼 초수)와 LLM 큐 지연시간을 모니터링해 **`selective_reflection` 일시 스킵, 그룹 크기 축소, 프리페치 폭 조절**을 부드럽게 전환·복구하는 히스테리시스 제어 설계는 어떻게 구성하는 것이 좋을까요?
2. **[Q2] 길이 인식 번역(`concise_dubbing`) ↔ 등시성 TTS(WSOLA `0.86x~1.42x`) 폐루프 연동**
   - 현재는 번역 길이 축약과 TTS WSOLA 배속 보정·연속 화자 슬롯 배분(`planDubbingTimeline`)이 앞뒤 단계로 분리되어 있습니다. 실제 합성 길이가 슬롯 대비 과도한 배속(예: `1.35x` 이상)을 요구할 때만 **원문 핵심 의미와 수치(`quantity_check.py`)를 보존하며 재압축**하는 효율적 피드백 루프 설계가 궁금합니다.
3. **[Q3] 다화자·혼합 장르에서의 자동 말투(`register_policy`) 및 한국어 어미 자연스러움 향상**
   - 강의·TED·인터뷰·일상 브이로그·일본어 요리 영상 등 다양한 콘텐츠에서 LLM 추가 호출 없이 초경량 규칙/사전 분석만으로 **발화 밀도 오판과 호칭/종결어미 부자연스러움을 줄일 개선 포인트**가 있을까요?
4. **[Q4] 저사양/이종 GPU(8GB VRAM 이하, CPU 전용 등) 자동 프로파일 추천**
   - 최초 실행 시 GPU VRAM·시스템 RAM·CPU 물리 코어 수를 프로빙해 `ASR 프리셋 + 번역 모델(E2B/9B/12B) + TTS 엔진 + 보컬 분리(HTDemucs vs FFmpeg)` 조합을 안전하게 자동 추천하는 휴리스틱/벤치마크 기준을 제안해 주세요.
5. **[Q5] 비영어권(특히 일본어) ASR 품질·속도 최적화**
   - 영어는 무VRAM `Parakeet-TDT 0.6B v3`로 매우 빠르고 안정적이지만, 일본어 등에서는 `Whisper Large-v3` 의존으로 VRAM 점유와 편집 거리/환각 편차가 큽니다. `Qwen3-ASR`, `CrisperWhisper 2.0`, `Moonshine v2` 등 차세대 어댑터를 활용한 하이브리드 운용 전략이 궁금합니다.

---

## 6. 현재 가장 집중 점검 중인 영역 요약 (참고)
- 유튜브 자동 말투(`register_policy` / `register_consistency`) 정확도 개선 및 A/B 벤치마크
- `Faster-Whisper` 자동 핫워드 역주입 차단 및 YouTube `json3` 자막 단어 타이밍 보간
- 번역 시각·수량·단위 불일치(`quantity_mismatch`) 검수 및 연속 동일 화자 한국어 더빙 슬롯 배분(`planDubbingTimeline`)
- 120초 이상 영상 12fps 하드섭 OCR 스트리밍 워커 안정화
