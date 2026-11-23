# SnapPlayer 유지보수 · 아키텍처 가이드

이 문서는 SnapPlayer의 계층 구조, 품질 고도화 파이프라인, 규칙 확장 지점, API·UI 옵션 추가 체크리스트 및 트러블슈팅 절차를 정리한 **개발·유지보수용 핸드북**입니다.
전체 End-to-End 차세대 파이프라인(1~4순위)과 인터페이스 확장 계약은 [`docs/ARCHITECTURE.md`](./ARCHITECTURE.md)를 함께 참고하세요.

---

## 1. 계층 아키텍처

```mermaid
flowchart LR
  UI["웹 UI<br/>(ui/index.html · app.js · modules/)"] -->|HTTP / SSE| API["FastAPI 라우터<br/>(api/schemas.py · api/routers/)"]
  API --> SVC["서비스 계층<br/>(core/service/live_player_service.py · pipeline_service.py · translation_helper.py · tts_dubbing_service.py)"]
  SVC --> DOM["도메인 모델 · 포트<br/>(core/domain/models.py · interfaces.py)"]
  SVC --> INFRA["인프라 어댑터 & 품질 모듈<br/>(core/infra/asr · translation · tts · subtitle · media · repository)"]
  INFRA --> DATA["영구 저장소 & 로컬 런타임<br/>(data/*.db · models · runtime · output/)"]
```

### 계층별 책임 경계

| 계층 | 주요 경로 | 책임 및 변경 규칙 |
| :--- | :--- | :--- |
| **프레젠테이션(UI)** | [`ui/index.html`](../ui/index.html), [`ui/app.js`](../ui/app.js), [`ui/modules/`](../ui/modules/) | 상태 스토어([`store.js`](../ui/modules/store.js), [`core-state.js`](../ui/modules/core-state.js)) · SSE 이벤트 수신 · 사용자 설정(`localStorage`) 관리. 백엔드 로직 직접 구현 금지 |
| **API / 전송(Transport)** | [`api/schemas.py`](../api/schemas.py), [`api/routers/`](../api/routers/), [`server.py`](../server.py) | Pydantic 스키마 검증, 요청 파라미터 → 도메인 옵션(`PipelineOptions`, `LivePlayerOptions`) 매핑, 로컬 전용 접근 가드 |
| **애플리케이션 서비스** | [`core/service/`](../core/service/) | 실시간 스트리밍 스케줄링([`live/`](../core/service/live/)), 청크 번역/품질 게이트 조율([`translation_helper.py`](../core/service/translation_helper.py)), TTS 더빙 큐/화자 라우팅([`tts_dubbing_service.py`](../core/service/tts_dubbing_service.py)) |
| **도메인** | [`core/domain/models.py`](../core/domain/models.py), [`core/domain/interfaces.py`](../core/domain/interfaces.py) | `AsrSegment`, `SubtitleSegment`, `PipelineOptions`, `LivePlayerOptions` 등 순수 데이터 모델 및 어댑터 추상 계약 |
| **인프라 / 품질 엔진** | [`core/infra/`](../core/infra/) | 외부 엔진(`llama.cpp`, `faster-whisper`, `edge-tts`, `supertonic`, `qwen3`, `yt-dlp`) 및 순수 한국어 품질 규칙/DB 리포지토리 |

---

## 2. 품질 엔진 · 규칙 유지보수 치트시트

새 영상에서 어색한 자막 표현, 오인식, TTS 어색한 숫자·외래어 발음을 발견했을 때 수정할 정확한 파일 매핑입니다.

| 개선 영역 | 수정 대상 파일 | 핵심 심볼 / 구조 | 비고 |
| :--- | :--- | :--- | :--- |
| **TTS 구어체 발음/약어 사전** | [`core/infra/tts/pronunciation_rules_ko.json`](../core/infra/tts/pronunciation_rules_ko.json)<br/>사용자 커스텀: `data/tts_pronunciation_overrides.json` | `acronyms`, `brand_terms`, `units`, `native_counters`, `sino_counters` | 코드 수정 없이 JSON만 추가해도 자동 반영 (`data/tts_pronunciation_overrides.json` 우선 병합) |
| **TTS 한국어 숫자·수사 읽기** | [`core/infra/tts/korean_number_reader.py`](../core/infra/tts/korean_number_reader.py)<br/>[`core/infra/tts/pronunciation_ko.py`](../core/infra/tts/pronunciation_ko.py) | `normalize_korean_tts_text()` | 기수/서수, 소수·퍼센트·페이지 등 단위 조사 결합 규칙 |
| **직역투·전문용어·ASR 오인식 교정** | [`core/infra/translation/terminology_ko.py`](../core/infra/translation/terminology_ko.py) | `correct_korean_translation_calques()` | `저랑→나랑`, `당신이→네가`, `보여드릴게→보여줄게`, 사진·보정·일반 오역 규칙 |
| **반말/해요체 자동 결정 정책 (SSOT)** | [`core/infra/translation/register_policy.py`](../core/infra/translation/register_policy.py) | `RegisterPolicyConfig`, `extract_register_evidence()`, `resolve_auto_register()`, `decide_auto_register_from_media()` | 참고 자막(유튜브 CC·로컬 사이드카·첫 ASR 청크)·발화 속도(WPM/CPS)·여백 비율·화행·메타데이터 기반 사전 결정. 임계값/가중치 튜닝 단일 지점 |
| **반말/해요체 세션 잠금 · 어미 정규화** | [`core/infra/translation/register_consistency.py`](../core/infra/translation/register_consistency.py) | `detect_korean_register()`, `convert_korean_register()`, `SpeakerRegisterTracker.apply_auto_decision()` | 세션 단일 말투 잠금(`session_locked_register`)으로 독자 대상 혼용 0% 유지 + 다문장·줄바꿈 종결어미 안전 변환 |
| **초반 언어 인지 · 무음 환각 가드 · ASR 라우팅 (SSOT)** | [`core/infra/asr/language_detector.py`](../core/infra/asr/language_detector.py) | `probe_initial_asr_route()`, `ChunkLanguageLockTracker`, `build_auto_routing_summary()` | 유튜브 원어 트랙 + 무VRAM ONNX LID + 무음/BGM 환각 차단 → 영·유럽어(`Parakeet v3`) / 일·다국어(`Large-v3`) 2분류 라우팅 |
| **AI 요약 사이드카 · 한국어 말머리 현지화** | [`core/service/summary_service.py`](../core/service/summary_service.py)<br/>[`core/service/summary_helpers.py`](../core/service/summary_helpers.py) | `VideoSummaryService`, `localize_summary_headings()`, `needs_target_script_localization()` | `Qwen3-4B-Instruct` 무스왑 요약 사이드카, `summary-v4|` 캐시 키, 한국어 스키마 + 영문 제목/소제목 자동 현지화 가드 |
| **다국어·다소스 영구 챕터 저장소** | [`core/infra/repository/chapter_repo.py`](../core/infra/repository/chapter_repo.py)<br/>[`api/routers/summary_vocab.py`](../api/routers/summary_vocab.py)<br/>[`api/routers/media.py`](../api/routers/media.py) | `SqliteChapterRepository`, `canonical_chapter_media_key()`, `GET/POST/DELETE /api/chapters` | `data/chapter_cache.db`에 `(media_key, source_kind, lang)` 단위로 유튜브 공식 번역·AI 챕터 다국어 영구 저장 및 개별 재시도/삭제 |
| **Selective Quality Gate (선별 2차 구제)** | [`core/infra/translation/quality_gate.py`](../core/infra/translation/quality_gate.py)<br/>[`core/service/translation_helper.py`](../core/service/translation_helper.py) | `detect_translation_quality_risks()`, `score_translation_candidate()`, `select_best_translation_candidate()` | 위험 신호(미번역·축약/팽창·직역투·어조 이탈) 감지 후 다중 후보(`temperature=0.38/0.58`) 재랭킹 |
| **자동 용어집 백그라운드 시딩** | [`core/infra/translation/glossary_extractor.py`](../core/infra/translation/glossary_extractor.py)<br/>[`core/service/live_player_service.py`](../core/service/live_player_service.py) | `extract_glossary_with_translator()`, `_maybe_start_auto_glossary()`, `_effective_glossary()` | 수동 용어집 우선순위 유지 + `auto_glossary_ready` SSE 이벤트 발행 |
| **미완결 절 합본 번역 · 시간축 투영** | [`core/infra/translation/clause_projection.py`](../core/infra/translation/clause_projection.py) | 절 단위 병합 및 원 타임스탬프 구간 분할 투영 | 어순 차이로 인한 앞뒤 잘림 방지 |
| **메타데이터 ASR 핫워드 · 문맥 시딩** | [`core/infra/media/metadata_context.py`](../core/infra/media/metadata_context.py) | `build_media_context_and_hotwords()` | 영상 제목·설명·챕터 → `asr_hotwords`, `media_context` |
| **유튜브 자동 CC 절 경계 정리** | [`core/infra/asr/vad_segmenter.py`](../core/infra/asr/vad_segmenter.py)<br/>[`core/infra/subtitle/extractor.py`](../core/infra/subtitle/extractor.py) | `find_en_dangling_tail_count()`, `_rebalance_punctuationless_cc_segments()` | 구두점 없는 자동 자막 꼬리 토큰(`as it`, `that we` 등) 다음 절 이관 |
| **플레이어 HUD · PiP 가드 · 피드 자동 높이 · 활성/최근 마킹** | [`ui/player-audio.js`](../ui/player-audio.js)<br/>[`ui/app.js`](../ui/app.js)<br/>[`ui/style.css`](../ui/style.css) | `bindPipPlaybackGuard()`, `autoResizeKoEditor()`, `.active-seg` / `.recent-seg`, `restoreSavedChaptersForMedia()` | PiP 해제 자동 일시정지 방지, `field-sizing: content` + `ResizeObserver` 다줄 잘림 방지, 현재 발화(파랑)/최근 정지(회색) 상호 배타 하이라이트 |
| **통합 자막·TTS 발음 사전 (Lexicon)** | [`core/service/lexicon_service.py`](../core/service/lexicon_service.py)<br/>[`core/infra/repository/lexicon_repo.py`](../core/infra/repository/lexicon_repo.py)<br/>[`api/routers/lexicon.py`](../api/routers/lexicon.py)<br/>[`ui/modules/lexicon-modal.js`](../ui/modules/lexicon-modal.js) | `LexiconService`, `apply_subtitle_corrections()`, `build_tts_pronunciation_map()` | `data/lexicon.db` 영구 저장, 한글 음차 자동 매칭, 세션 자막 즉시 반영 및 `hit_count` 추적 |
| **1순위 · 배경음 보존 음원 분리 & 음성 향상** | [`core/infra/media/vocal_separator.py`](../core/infra/media/vocal_separator.py)<br/>[`core/service/vocal_separation_service.py`](../core/service/vocal_separation_service.py)<br/>[`api/routers/audio.py`](../api/routers/audio.py)<br/>[`ui/modules/bgm-preserver.js`](../ui/modules/bgm-preserver.js) | `MelBandRoFormerAdapter`, `FfmpegCenterCancelSeparator`, `ClearerVoiceSpeechEnhancer`, `VocalSeparationService` | `POST /api/audio/separation/start` 비동기 코얼레싱·디스크 LRU 캐시, UI `#quickTtsPreserveBgmChk` 반주 스템 실시간 동기화 |
| **2순위 · Sortformer 도착순서 화자 캐시 & 차세대 ASR** | [`core/infra/asr/speaker_diarizer.py`](../core/infra/asr/speaker_diarizer.py)<br/>[`core/infra/asr/crisper_whisper_adapter.py`](../core/infra/asr/crisper_whisper_adapter.py)<br/>[`core/infra/asr/nextgen_streaming_adapters.py`](../core/infra/asr/nextgen_streaming_adapters.py)<br/>[`core/infra/asr/registry.py`](../core/infra/asr/registry.py) | `ArrivalOrderSpeakerCache`, `SortformerNeMoDiarizer`, `CrisperWhisperAsrAdapter`, `VibeVoiceAsrAdapter`, `MoonshineV2AsrAdapter` | 청크 경계 화자 ID 역전 방지(Top-K 앵커 + 스냅샷 직렬화), `intended`/`verbatim` 이중 정책, `ASR_PRESETS` 3종 확장 |
| **3순위 · 키프레임 OCR/VLM 시각 맥락 추출** | [`core/infra/subtitle/visual_context.py`](../core/infra/subtitle/visual_context.py)<br/>[`core/service/visual_context_service.py`](../core/service/visual_context_service.py)<br/>[`api/routers/media.py`](../api/routers/media.py) | `RapidOcrVisualContextExtractor`, `VlmVisualContextExtractor`, `VisualContextService`, `POST /api/media/visual-context` | 로컬 영상 세션 시작 시 비차단 데몬 스레드로 슬라이드·코드 고유명사 추출 → `_effective_asr_hotwords()` / `_effective_glossary()` 자동 병합 |
| **4순위 · IndexTTS 2.5 등시성 발화 길이 제어 더빙** | [`core/infra/tts/indextts_adapter.py`](../core/infra/tts/indextts_adapter.py)<br/>[`core/service/tts_dubbing_service.py`](../core/service/tts_dubbing_service.py)<br/>[`core/infra/tts/registry.py`](../core/infra/tts/registry.py)<br/>[`ui/tts-dubber.js`](../ui/tts-dubber.js) | `IndexTts2Adapter`, `compute_duration_token_budget()`, `synthesize_clip(..., target_duration_sec, isochronous_mode)` | `IndexTTS 2.5` 명시적 토큰 길이·감정 분리 제어 + 전 엔진 범용 WSOLA 등시성 예산 맞춤(`0.86x~1.42x`) 및 `X-Substream-TTS-Isochronous` 응답 헤더 |

---

## 3. 새 파이프라인/설정 옵션 추가 체크리스트

새 기능 플래그나 옵션을 추가할 때는 아래 순서를 누락 없이 통과시켜야 설정·API·일괄 큐·재처리·테스트 간 불일치를 막을 수 있습니다.

1. **도메인 모델**: [`core/domain/models.py`](../core/domain/models.py)의 `PipelineOptions`와 `LivePlayerOptions` 모두에 기본값과 함께 필드 추가
2. **환경 설정(필요 시)**: [`config.py`](../config.py) `AppSettings` + [`.env.example`](../.env.example) 동기화
3. **API 스키마 & 라우터**:
   - [`api/schemas.py`](../api/schemas.py) (`CreateJobRequest`, `CreatePlayerSessionRequest`)
   - [`api/routers/jobs.py`](../api/routers/jobs.py) (`_create_registered_job` — `CreateBatchQueueRequest`가 `_run_queued_job_item`을 통해 자동 상속)
   - [`api/routers/player.py`](../api/routers/player.py) (`create_player_session`)
4. **프론트엔드 UI**:
   - [`ui/index.html`](../ui/index.html): 설정 모달(`#settingsModal`), 일괄 스튜디오(`#batchWorkspace`), 재처리 모달(`#reprocessModal`)
   - [`ui/app.js`](../ui/app.js): `savePlayerSettings()`, `loadSavedPlayerSettings()`, `resetPlayerSettingsBtn`, `startLiveSession()` 요청 본문, `openReprocessModal` / `confirmReprocessModalBtn` 동기화, 이벤트 리스너
   - [`ui/modules/batch-studio.js`](../ui/modules/batch-studio.js): `buildBatchJobPayload()` (`forcePassthrough` 분기 포함)
5. **계약 & 회귀 테스트**:
   - [`tests/test_server_api.py`](../tests/test_server_api.py): API 스키마/옵션 전달 및 HTML/JS ID 계약 검증
   - [`tests/test_batch_studio_mode.cjs`](../tests/test_batch_studio_mode.cjs) 및 [`tests/test_ui_live_work.cjs`](../tests/test_ui_live_work.cjs): 프론트엔드 페이로드 및 상태 검증

---

## 4. 데이터 저장소 · 캐시 및 트러블슈팅

### 주요 영구 파일 (`data/`)

| 파일 / 폴더 | 역할 | 초기화 시 영향 |
| :--- | :--- | :--- |
| `data/session_states.db` | 실시간 플레이어 작업 진행본(zlib 압축 세그먼트/커버 구간, 구버전 띄어쓰기 손상 자동 차단 가드 포함) | 최근 영상 이어보기·저장 상태 초기화 |
| `data/translation_cache.db` | 모델/옵션 키 기반 번역 문장 SQLite 캐시 | 동일 문장 재번역 발생 (재번역 캐시 우회는 UI 재처리 모달에서 선택 가능) |
| `data/summary_cache.db` | 타임라인 요약 결과 캐시 (`summary-v4|` 키 · 한국어 말머리 현지화 적용) | 요약 탭 재요청 시 재생성 |
| `data/chapter_cache.db` | 다국어·다소스 영구 챕터 저장소 (`video_chapters`, 유튜브 공식 번역 + AI/요약 챕터) | `버퍼·번역 비우기` 시 보존 · `작업 상태 비우기`/`전체 초기화`/영상 삭제 시 정리 |
| `data/vocabulary.db` | 사전 클릭 저장 어학 단어장 | 개인 저장 단어장 초기화 (백업 권장) |
| `data/lexicon.db` | 언어쌍별 통합 자막 표기 · TTS 발음 · 오역 금지어 사전 | 개인 등록 용어·발음 사전 초기화 (JSON 내보내기 백업 권장) |
| `data/tmp/vocal_stems/` | 음원 분리(BGM 보존) 비동기 생성 스템 디스크 LRU 캐시 (`VOCAL_SEPARATION_CACHE_MB`) | BGM 유지 더빙 재활성화 시 자동 재생성 |
| `data/runtime_prefs.json` | YouTube 캐시 상한 등 런타임 환경설정 영구값 | 기본값(`1024MB`) 복원 |
| `data/tts_pronunciation_overrides.json` | 사용자 커스텀 TTS 발음 사전 (선택 생성) | 기본 사전(`pronunciation_rules_ko.json`)만 사용 |

### 자주 확인하는 트러블슈팅 포인트

- **수정된 UI가 브라우저에 안 보일 때**: 브라우저 강력 새로고침(`Ctrl+F5`) 실행 또는 `start_snapplayer.bat` 재실행(`--restart` 기본 동작으로 최신 코드 반영).
- **이전 번역 결과가 캐시에서 계속 나올 때**: 플레이어 `재처리` 모달에서 **"기존 번역 캐시 무시하고 새로 번역"** 체크 후 재실행.
- **자동 말투(`auto`)가 의도와 다르게 선택될 때**: 서버 로그(`자동 말투 확정: ... (polite=..., casual=...)`)에서 판단 근거를 확인하고 [`core/infra/translation/register_policy.py`](../core/infra/translation/register_policy.py)의 `RegisterPolicyConfig` 임계값·가중치만 조정하면 실시간/일괄 전체에 일관 반영됩니다.
- **특정 언어 챕터만 다시 만들고 싶을 때**: 플레이어 하단 챕터 팝오버 상단에서 방식(`공식`/`✨ AI`)과 언어를 고른 뒤 `↻`(개별 재시도) 또는 `✕`(개별 삭제)를 클릭합니다.
- **우측 자막 목록 카드가 다줄에서 잘릴 때**: `.transcript-card .ko-editor`의 `field-sizing: content` 및 [`ui/app.js`](../ui/app.js)의 `autoResizeKoEditor()` / `#liveTranscriptWrap` `ResizeObserver` 바인딩을 점검합니다.
- **실시간 자동 용어집(`auto_glossary`) 및 키프레임 시각 맥락 동작 확인**: 로컬 영상 세션 시작 직후 `live-visctx-<session_id>` 데몬 스레드가 무VRAM RapidOCR(또는 `VLM_BASE_URL` 설정 시 VLM)로 키프레임 고유명사를 선행 주입하고, 첫 3문장(120자 이상) 확보 후 `live-autoglossary-<session_id>`가 대사 기반 용어집을 보강함.
- **BGM 유지 더빙 폴백 확인**: `audio-separator`(Mel-Band RoFormer) 패키지가 미설치된 환경에서도 `ffmpeg_center_cancel` 내장 폴백으로 즉시 동작하며, 분리 실패 시 기본 원음 오토 더킹으로 안전 복구됨.
- **특정 락 순서 주의**: [`LivePlayerSession`](../core/service/live_player_service.py)에서 `_cond` 보유 중 `_auto_glossary_lock`을 읽을 수 있으므로(`_build_snapshot_locked`), `_auto_glossary_lock` 내부에서 절대 `_cond`를 획득하지 않도록 유지할 것.

---

## 5. 표준 검증 명령어

코드 변경 후 아래 전체 검증 통과를 기준으로 커밋합니다.

```powershell
# 1. 차세대 1~4순위 파이프라인 · 핵심 품질 · API 회귀 테스트
.venv\Scripts\python.exe -m pytest -q tests/test_vocal_separation.py tests/test_nextgen_asr_and_sortformer.py tests/test_visual_context.py tests/test_isochronous_dubbing.py tests/test_register_consistency.py tests/test_summary_timeline.py tests/test_storage_cache_reset.py tests/test_server_api.py tests/test_quality_gate_and_auto_glossary.py

# 2. Python 전체 회귀 테스트
.venv\Scripts\python.exe -m pytest -q

# 3. JS 문법 검증 + Node 프론트엔드 단위 테스트 (.cjs 전체)
node --check ui\app.js
node --check ui\modules\bgm-preserver.js
node --check ui\modules\batch-studio.js
node --check ui\modules\core-state.js
node --check ui\tts-dubber.js
node --test tests\*.cjs
```
