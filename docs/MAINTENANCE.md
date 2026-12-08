# SnapPlayer 유지보수 · 아키텍처 가이드

이 문서는 SnapPlayer의 계층 구조, 품질 고도화 파이프라인, 규칙 확장 지점, API·UI 옵션 추가 체크리스트 및 트러블슈팅 절차를 정리한 **개발·유지보수용 핸드북**입니다.
전체 End-to-End 차세대 파이프라인(1~4순위)과 인터페이스 확장 계약은 [`docs/ARCHITECTURE.md`](./ARCHITECTURE.md), 배포·릴리스 절차는 [`docs/DEPLOYMENT.md`](./DEPLOYMENT.md), 변경 이력은 [`CHANGELOG.md`](../CHANGELOG.md)를 함께 참고하세요.

Windows에서 처음 실행하는 방법은 [설치 가이드](SETUP.md)를 참고하세요.

## 공개 전 확인

- 공개할 커밋의 작성자·커미터 이메일을 확인하고, 개인 이메일이 담긴 개발 이력은 비공개로 보관합니다.
- 공개할 파일에서 사용자 경로, 키, 쿠키, 로컬 DB, `data/webview_profile/` 내장 브라우저 프로필, 영상과 로그를 확인합니다. 보고서의 첨부 이미지와 내장 미디어도 검토 대상입니다.
- 화면 예시는 직접 제작하거나 공개 사용 권한이 확인된 영상으로 준비합니다. [제3자 라이선스 고지](../THIRD_PARTY_NOTICES.md)를 배포 파일과 함께 유지합니다.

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

새 영상에서 품질 문제가 보이면 [자막·더빙 품질 유지보수](QUALITY_MAINTENANCE.md)에서 원인 단계와 검증 범위를 먼저 좁힙니다. 아래 표는 담당 모듈과 진입점을 빠르게 찾는 데 사용합니다.

| 개선 영역 | 수정 대상 파일 | 핵심 심볼 / 구조 | 비고 |
| :--- | :--- | :--- | :--- |
| **TTS 구어체 발음/약어 사전** | [`core/infra/tts/pronunciation_rules_ko.json`](../core/infra/tts/pronunciation_rules_ko.json)<br/>사용자 커스텀: `data/tts_pronunciation_overrides.json` | `acronyms`, `brand_terms`, `units`, `native_counters`, `sino_counters` | 코드 수정 없이 JSON만 추가해도 자동 반영 (`data/tts_pronunciation_overrides.json` 우선 병합) |
| **TTS 한국어 숫자·수사·기호 읽기 & 상시 등시성 최적화** | [`core/infra/tts/korean_number_reader.py`](../core/infra/tts/korean_number_reader.py)<br/>[`core/infra/tts/pronunciation_ko.py`](../core/infra/tts/pronunciation_ko.py)<br/>[`core/service/tts_dubbing_service.py`](../core/service/tts_dubbing_service.py) | `normalize_ko_tts_pronunciation()`, `convert_korean_numbers_for_tts()`, `_stage_designations_and_codes()` | 기수/서수·단위 조사 결합, 행성·천체 영숫자 기호(`184JF→일팔사제이에프`, `Kepler-186f`, `2024 YR4` 등) 발음 전개, 단독 `음...`→`으음.` 장음 합성, 3종 최적화(`enable_adaptive_degradation`, `enable_closed_loop_dubbing`, `enable_isochronous_dubbing`) 상시 `True` 기본값 |
| **직역투·도메인 전문용어·BPE 혼입 교정** | [`core/infra/translation/terminology_ko.py`](../core/infra/translation/terminology_ko.py)<br/>[`core/infra/translation/script_bleed_ko.py`](../core/infra/translation/script_bleed_ko.py)<br/>[`core/infra/translation/domain_context.py`](../core/infra/translation/domain_context.py)<br/>[`core/infra/translation/short_utterance_bypass.py`](../core/infra/translation/short_utterance_bypass.py) | `correct_korean_translation_calques()`, `sanitize_korean_mixed_script_bleed()` | 직역투 교정, 천문/행성(`Neptune→해왕성` 등)·과학(`hydrogen` 역보호)·사진/삼각대 용어, `Mm-hmm→음...` 감탄사, 한글+영문소문자 BPE 혼입 및 Whisper 분절 복구 |
| **반말/해요체 자동 결정 정책 (SSOT)** | [`core/infra/translation/register_policy.py`](../core/infra/translation/register_policy.py) | `RegisterPolicyConfig`, `extract_register_evidence()`, `resolve_auto_register()`, `decide_auto_register_from_media()` | 참고 자막(유튜브 CC·로컬 사이드카·첫 ASR 청크)·발화 속도(WPM/CPS)·여백 비율·화행·메타데이터 기반 사전 결정. 임계값/가중치 튜닝 단일 지점 |
| **반말/해요체 세션 잠금 · 어미 정규화** | [`core/infra/translation/register_consistency.py`](../core/infra/translation/register_consistency.py) | `detect_korean_register()`, `convert_korean_register()`, `SpeakerRegisterTracker.apply_auto_decision()` | 세션 단일 말투 잠금(`session_locked_register`)으로 독자 대상 혼용 0% 유지 + 다문장·줄바꿈 종결어미 안전 변환 |
| **초반 언어 인지 · 무음 환각 가드 · ASR 라우팅 (SSOT)** | [`core/infra/asr/language_detector.py`](../core/infra/asr/language_detector.py) | `probe_initial_asr_route()`, `ChunkLanguageLockTracker`, `build_auto_routing_summary()` | 선택된 오디오의 신뢰도 높은 언어 판별을 우선하며 증거가 부족할 때 YouTube 메타데이터를 사용합니다. 무음·BGM 환각을 걸러 언어별 인식기를 선택합니다. |
| **AI 요약 사이드카 · 한국어 말머리 현지화** | [`core/service/summary_service.py`](../core/service/summary_service.py)<br/>[`core/service/summary_helpers.py`](../core/service/summary_helpers.py) | `VideoSummaryService`, `localize_summary_headings()`, `needs_target_script_localization()` | `Qwen3-4B-Instruct` 무스왑 요약 사이드카, `summary-v4|` 캐시 키, 한국어 스키마 + 영문 제목/소제목 자동 현지화 가드 |
| **다국어·다소스 영구 챕터 저장소** | [`core/infra/repository/chapter_repo.py`](../core/infra/repository/chapter_repo.py)<br/>[`api/routers/summary_vocab.py`](../api/routers/summary_vocab.py)<br/>[`api/routers/media.py`](../api/routers/media.py) | `SqliteChapterRepository`, `canonical_chapter_media_key()`, `GET/POST/DELETE /api/chapters` | `data/chapter_cache.db`에 `(media_key, source_kind, lang)` 단위로 유튜브 공식 번역·AI 챕터 다국어 영구 저장 및 개별 재시도/삭제 |
| **Selective Quality Gate (선별 2차 구제)** | [`core/infra/translation/quality_gate.py`](../core/infra/translation/quality_gate.py)<br/>[`core/service/translation_helper.py`](../core/service/translation_helper.py) | `detect_translation_quality_risks()`, `score_translation_candidate()`, `select_best_translation_candidate()` | 위험 신호(미번역·축약/팽창·직역투·어조 이탈) 감지 후 다중 후보(`temperature=0.38/0.58`) 재랭킹 |
| **자동 용어집 백그라운드 시딩 · 1-Pass 음절 예산** | [`core/infra/translation/glossary_extractor.py`](../core/infra/translation/glossary_extractor.py)<br/>[`core/infra/translation/prompt_utils.py`](../core/infra/translation/prompt_utils.py)<br/>[`core/service/live_player_service.py`](../core/service/live_player_service.py) | `extract_glossary_with_translator()`, `sanitize_extracted_glossary_entries()`, `format_cue_hints_block()` | 수동 용어집 우선, 행성·과학원소·로켓 사이클·`GDP/GNP` 약어 교정, 한국어 더빙 `target <= N Korean syllables` 1-Pass 목표 제시 |
| **유사 영상 도메인 메모리 · 개념 클러스터 예열** | [`core/service/domain_memory_service.py`](../core/service/domain_memory_service.py)<br/>[`core/infra/repository/domain_memory_repo.py`](../core/infra/repository/domain_memory_repo.py) | `DomainMemoryService`, `_CONCEPT_CLUSTER_MAP`, `prewarm_from_domain_memory()`, `_promote_domain_memory_on_completion()` | 무VRAM(~0.5ms) `data/domain_memory.db` 조회, 5대 개념 클러스터 토큰 브리징, 세션 완료 시 `SessionTermLedger` 반복 용어쌍 승격 |
| **청크 병합 · 단어 경계 이월 · `dub_text_auto` 전파** | [`core/service/live/overlap_merger.py`](../core/service/live/overlap_merger.py)<br/>[`core/service/live/chunk_word_boundary.py`](../core/service/live/chunk_word_boundary.py) | `merge_candidate_segments()`, `_analyze_overlap_duplicate()`, `ChunkWordBoundaryCoordinator` | `dub_text_auto` 불리언 손실 차단, 순차 병렬 문장(신규 내용어·`seam_gap>0.12s`) 오인 삭제 방지, 스트리밍 미완결 꼬리 절 슬라이딩 이월 |
| **미완결 절 합본 번역 · 시간축 투영** | [`core/infra/translation/clause_projection.py`](../core/infra/translation/clause_projection.py) | 절 단위 병합 및 원 타임스탬프 구간 분할 투영 | 어순 차이로 인한 앞뒤 잘림 방지 |
| **메타데이터 ASR 핫워드 · 문맥 시딩** | [`core/infra/media/metadata_context.py`](../core/infra/media/metadata_context.py) | `build_media_context_and_hotwords()` | 영상 제목·설명·챕터 → `asr_hotwords`, `media_context` |
| **유튜브 자동 CC 절 경계 정리** | [`core/infra/asr/vad_segmenter.py`](../core/infra/asr/vad_segmenter.py)<br/>[`core/infra/subtitle/extractor.py`](../core/infra/subtitle/extractor.py) | `find_en_dangling_tail_count()`, `_rebalance_punctuationless_cc_segments()` | 구두점 없는 자동 자막 꼬리 토큰(`as it`, `that we` 등) 다음 절 이관 |
| **플레이어 2단 HUD · 자막 배경(`0/35/65%`) · 팝오버 슬림화 · 드래그 창 이동 · 클립보드 썸네일** | [`ui/player-audio.js`](../ui/player-audio.js)<br/>[`ui/app.js`](../ui/app.js)<br/>[`ui/modules/clipboard-youtube.js`](../ui/modules/clipboard-youtube.js)<br/>[`ui/style.css`](../ui/style.css)<br/>[`ui/tokens.css`](../ui/tokens.css)<br/>[`desktop_app.py`](../desktop_app.py)<br/>[`api/routers/media.py`](../api/routers/media.py) | `#liveStageActions`, `#playerBottomToolbar` (`fitLiveMediaMetaItems()`), `#liveHudCaptionPopover`, `applySubtitleStyleSettings()`, `SUBTITLE_BG_PRESETS` (`clear: 0, soft: 35, dark: 65`), `.cp-caption-popover` 등 `312~328px` 폭 통일, `.live-stage.fullscreen-floating`, `start_drag`, `update_clipboard_notice()`, 단축키 허브(`D`/`V`/`Z`/`X`/`S`/`/`/`N`) | 최소 폭(`1000×660`) 2단 데크 & 2줄차 `닉네임·조회수` 우선 피팅, 유리 흐림 제거 및 `35%` 기본 배경 불투명도·HUD/설정 양방향 동기화, 비전체화면 영상/캔버스 드래그 창 이동(클릭 재생 억제), 풀화면 키보드 비노출 마우스 전용 HUD, `oEmbed`+`mqdefault.jpg` 준비 완료 후 클립보드 팝업(`무시`), 2열 TTS 팝오버 |
| **YouTube 공식 더빙·자막 무모달 자동 정책 & 오디오·자막 분리 전환** | [`core/infra/media/youtube_formats.py`](../core/infra/media/youtube_formats.py)<br/>[`core/infra/media/youtube_resolver.py`](../core/infra/media/youtube_resolver.py)<br/>[`core/infra/repository/session_state_repo.py`](../core/infra/repository/session_state_repo.py)<br/>[`api/routers/player.py`](../api/routers/player.py)<br/>[`ui/modules/media-session.js`](../ui/modules/media-session.js)<br/>[`ui/app.js`](../ui/app.js) | `dubbed_audio_tracks` (음성 해설/`descriptive` 제외), `resolveYoutubeAutoTrackPlan()`, `audio_mode` 저장/복원(`/api/player/sessions/{id}/audio-mode`), `#liveAutoPolicyChip`, `#playerYoutubeTrackPolicy` (`auto`/`ai`/`prompt`), `skip_saved_restore` | 기본 `auto` 정책으로 저장본 즉시 복원 및 첫 재생 스마트 조합(공식 더빙+자동자막 시 자막만 앱 AI 생성)을 모달 없이 실행하고, 6초 1줄 알림 칩 + HUD 오디오 3종/출처 팝오버 1클릭 독립 전환 지원 (`prompt` 선택 시 기존 3버튼 모달 유지) |
| **탐색바 호버 미니썸네일 프리뷰 (`X-2`) & 챕터 툴팁** | [`core/infra/media/storyboard_extractor.py`](../core/infra/media/storyboard_extractor.py)<br/>[`core/infra/media/youtube_formats.py`](../core/infra/media/youtube_formats.py)<br/>[`api/routers/media.py`](../api/routers/media.py)<br/>[`ui/modules/seek-preview.js`](../ui/modules/seek-preview.js)<br/>[`ui/app.js`](../ui/app.js)<br/>[`ui/index.html`](../ui/index.html)<br/>[`ui/style.css`](../ui/style.css) | `LocalStoryboardService`, `SnapPlayerSeekPreview`, `is_valid_storyboard_url()`, `/api/media/youtube-storyboard`, `/api/media/local-storyboard`, `#liveHudSeekTooltip`, `.cp-seek-tooltip-chapter-row` | YouTube `sb*`(최대 320×180, SSRF 검증 프록시 64시트 LRU RAM) 및 로컬 `-skip_frame nokey` 5×5 타일 시트(`data/tmp/storyboard_cache/` 256MB LRU) 통합, 중복 자막 상태 문구 제거 및 우하단 시간 알약+구분선 1줄 중앙 정렬 챕터(AI 챕터 `AI` 배지) 표시 |
| **통합 자막·TTS 발음 사전 (Lexicon)** | [`core/service/lexicon_service.py`](../core/service/lexicon_service.py)<br/>[`core/infra/repository/lexicon_repo.py`](../core/infra/repository/lexicon_repo.py)<br/>[`api/routers/lexicon.py`](../api/routers/lexicon.py)<br/>[`ui/modules/lexicon-modal.js`](../ui/modules/lexicon-modal.js) | `LexiconService`, `apply_subtitle_corrections()`, `build_tts_pronunciation_map()` | `data/lexicon.db` 영구 저장, 한글 음차 자동 매칭, 세션 자막 즉시 반영 및 `hit_count` 추적 |
| **1순위 · 0ms 실시간 + HTDemucs(20×) 배경음 보존 음원 분리** | [`core/infra/media/vocal_separator.py`](../core/infra/media/vocal_separator.py)<br/>[`core/service/vocal_separation_service.py`](../core/service/vocal_separation_service.py)<br/>[`api/routers/audio.py`](../api/routers/audio.py)<br/>[`ui/modules/bgm-preserver.js`](../ui/modules/bgm-preserver.js)<br/>[`ui/tts-dubber.js`](../ui/tts-dubber.js) | `HtDemucsAdapter`, `MelBandRoFormerAdapter`, `FfmpegCenterCancelSeparator`, `VocalSeparationService`, `liveBgmAudioStandby`, `#liveBgmStatusChip`, `#bufferBgmLayer` | `auto` 시 `HTDemucs`(20× · 760MB) 우선, 불변 리비전 파일(`instrumental_partial_r{rev}`)로 Windows `WinError 32` 차단, `POST .../cancel` 즉시 중단, `progress_pct`/`eta_sec` 상단 칩·타임라인·믹서 노출, 0ms WebAudio 3밴드 필터(`135~6200Hz`, `-22dB`) + 일시정지 시 원음 보컬 잔류음 뮤트 가드 + 더블버퍼 무중단 승격 |
| **2순위 · FireRedVAD · Word-Timeline SSOT & 고속 화자 분리** | [`core/infra/asr/firered_vad.py`](../core/infra/asr/firered_vad.py)<br/>[`core/infra/asr/word_stitcher.py`](../core/infra/asr/word_stitcher.py)<br/>[`core/infra/asr/coverage_guard.py`](../core/infra/asr/coverage_guard.py)<br/>[`core/infra/asr/speaker_diarizer.py`](../core/infra/asr/speaker_diarizer.py)<br/>[`core/infra/asr/parakeet_adapter.py`](../core/infra/asr/parakeet_adapter.py) | `FireRedVadOnnx`, `TimeAwareWordStitcher`, `heal_uncovered_speech_gaps()`, `OnlineSpeakerClusterer` (`CAM++` 선비교), `ParakeetOnnxAsrAdapter` | 무VRAM 4-State 히스테리시스 VAD, 경계 Holdback·TDT blank 복구, `CAM++` 선비교(`sim>=0.72`) + `w2v2` 3초 캡, 무성(`f0_hz<=0`)·저신뢰 초단편 성별 플립 차단, Parakeet 물리 코어 스레드 정렬 |
| **로컬 LLM 고속 번역 · 6슬롯 선행 웨이브** | [`core/infra/translation/llama_cpp_adapter.py`](../core/infra/translation/llama_cpp_adapter.py)<br/>[`core/infra/translation/registry.py`](../core/infra/translation/registry.py)<br/>[`core/service/live_player_service.py`](../core/service/live_player_service.py) | `prefer_plain_numbered`, `_supports_bulk_ramp()`, `_translate_wave_parallel()` | `Index-Translate 9B`에 고속 번호 모드 + 4문장×6병렬 슬롯 적용(`peg-native 500`·문맥 분할 0건), `lookahead_3m`도 초반 40초 확보 후 6슬롯 일괄 GPU 웨이브 가속 |
| **3순위 · 키프레임 OCR/VLM 시각 맥락 추출** | [`core/infra/subtitle/visual_context.py`](../core/infra/subtitle/visual_context.py)<br/>[`core/service/visual_context_service.py`](../core/service/visual_context_service.py)<br/>[`api/routers/media.py`](../api/routers/media.py) | `RapidOcrVisualContextExtractor`, `VlmVisualContextExtractor`, `VisualContextService`, `POST /api/media/visual-context` | 로컬 영상 세션 시작 시 비차단 데몬 스레드로 슬라이드·코드 고유명사 추출 → `_effective_asr_hotwords()` / `_effective_glossary()` 자동 병합 |
| **4순위 · 벡터 WSOLA · Supertonic 2-슬롯 · IndexTTS 2.5 등시성 더빙** | [`core/infra/tts/time_stretch.py`](../core/infra/tts/time_stretch.py)<br/>[`core/infra/tts/supertonic_adapter.py`](../core/infra/tts/supertonic_adapter.py)<br/>[`core/infra/tts/indextts_adapter.py`](../core/infra/tts/indextts_adapter.py)<br/>[`core/service/tts_dubbing_service.py`](../core/service/tts_dubbing_service.py) | `wsola_time_stretch()` (C/SIMD 벡터화 7.9×), `SupertonicTtsAdapter` (`Semaphore(2)`), `IndexTts2Adapter` | `np.cumsum`+`np.correlate` 벡터 WSOLA + 다중코어 2-슬롯 동시 프리페치(`1.87×` 처리량) + 전 엔진 범용 등시성 길이 예산 맞춤(`0.86x~1.42x`) |
| **다국어(I18n) · 프로그램 정보 · 출력 언어 기본값** | [`ui/modules/i18n.js`](../ui/modules/i18n.js)<br/>[`api/routers/system.py`](../api/routers/system.py)<br/>[`ui/app.js`](../ui/app.js) | `SnapI18n`, `getDefaultOutputLang()`, `GET /api/system/info`, `#settingsAboutPanel` | `auto` → 시스템 로케일(`ko`/`en`) 자동 판별, 프로그램 정보 탭·런타임 진단 다국어 렌더 |
| **인라인 `YouTube 홈 ↔ 플레이어` & 클립보드 감지** | [`desktop_app.py`](../desktop_app.py)<br/>[`ui/modules/channel-library.js`](../ui/modules/channel-library.js)<br/>[`core/infra/media/youtube_resolver.py`](../core/infra/media/youtube_resolver.py)<br/>[`ui/modules/tooltip-manager.js`](../ui/modules/tooltip-manager.js)<br/>[`ui/modules/clipboard-youtube.js`](../ui/modules/clipboard-youtube.js) | `sync_youtube_home_browser()`, `_push_youtube_home_state()`, `disableEmbeddedPasskeys()`, `_install_youtube_ad_request_filter()`, `installPlayerAdFilter()`, `installSabrDelayRecovery()`, `extract_audio_section_wav()`, `CapturePreviewAsync()`, `computeTooltipPosition()` | 좌측 고정 모드 버튼 `#showPlayerModeBtn`·`#openYoutubeExplore`와 우측 설정 `#tabSettingsBtn`, `YouTube 홈` 1줄 통합 툴바(`#youtubeHomeBar`) 및 WebView2 도킹, `inspect` `pending`/`unavailable` 분리·`900ms` 디바운스·`4.5s` 폴링/`fallbackPending`·QHD→`720p` 선컷오버 후 `1.4s` 승격, `--download-sections` 빈 슬라이스 시 `ensure_local_audio()` 안전 폴백, 광고·SABR 초기 지연(2~4초) 복구 및 `필터 ON`/`필터 OFF` 토글, `oEmbed` 썸네일 배지 |
| **자막 저장 · 무손실 병합 · 다운로드 보관함** | [`core/infra/subtitle/export_artifacts.py`](../core/infra/subtitle/export_artifacts.py)<br/>[`core/infra/subtitle/muxer.py`](../core/infra/subtitle/muxer.py)<br/>[`api/routers/player.py`](../api/routers/player.py)<br/>[`ui/modules/player-exports.js`](../ui/modules/player-exports.js) | `store_player_artifacts()`, `locate_player_artifact()`, `mux_subtitles_into_video()`, `playerExports`, `#playerDownloadsModal`, `#liveVideoContextMenu` | 영상 ID 기반 병합 경로 및 작업별 임시 파일 격리, 7일·128건 디스크 기반 불변 산출물 스냅샷(`export_artifacts`/`mux_artifacts`), `localStorage` 작업 이력 및 영상 우클릭 메뉴(`PiP`/시점 링크/자막 복사/다시 듣기) |
| **확장형 다국어 (`SnapI18n` `ko`/`en`/`ja`)** | [`ui/modules/i18n.js`](../ui/modules/i18n.js)<br/>[`ui/locales/ko.js`](../ui/locales/ko.js)<br/>[`ui/locales/en.js`](../ui/locales/en.js)<br/>[`ui/locales/ja.js`](../ui/locales/ja.js) | `registerLocale()`, `getSupportedLocales()`, `getDateLocale()` | 코어-로케일 분리 레지스트리, `auto` 시스템 언어 감지, `snapplayer:langchange` 실시간 재동기화 |
| **클린 배포 · 런타임 설치 · 모델 번들 온보딩** | [`scripts/build_dist.py`](../scripts/build_dist.py)<br/>[`scripts/setup_runtime.py`](../scripts/setup_runtime.py)<br/>[`install_snapplayer.bat`](../install_snapplayer.bat)<br/>[`core/service/model_manager_service.py`](../core/service/model_manager_service.py) | `build_distribution()`, `MODEL_BUNDLES` (`standard` / `lite`), `ensure_ffmpeg()`, `ensure_yt_dlp()` | `.venv`·`data/` 제외 경량 배포본 빌드, `nvidia-smi` 기반 CUDA 12.4/CPU 분기, 첫 실행 번들 다운로드 |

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
   - [`ui/index.html`](../ui/index.html): 설정 모달(`#settingsModal`), HUD 빠른 설정 팝오버(`#liveHudCaptionPopover`/`#liveHudTtsPopover`), 재처리 모달(`#reprocessModal`)
   - [`ui/app.js`](../ui/app.js): `savePlayerSettings()`, `loadSavedPlayerSettings()`, `resetPlayerSettingsBtn`, `startLiveSession()` 요청 본문, `openReprocessModal` / `confirmReprocessModalBtn` 동기화, 이벤트 리스너
   - [`ui/modules/batch-studio.js`](../ui/modules/batch-studio.js): `buildBatchJobPayload()` (직접 호출·테스트용 공용 페이로드 헬퍼, `forcePassthrough` 분기 포함)
5. **계약 & 회귀 테스트**:
   - [`tests/test_server_api_and_runtime.py`](../tests/test_server_api_and_runtime.py): API 스키마/옵션 전달 및 HTML/JS ID 계약 검증
   - [`tests/test_ui_workspace_and_i18n.cjs`](../tests/test_ui_workspace_and_i18n.cjs) 및 [`tests/test_ui_live_work.cjs`](../tests/test_ui_live_work.cjs): 프론트엔드 페이로드 및 상태 검증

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
| `data/domain_memory.db` | 유사 영상 주제 브리프·다의어·도메인 용어·개념 클러스터 기억 저장소 | 유사 주제 영상 진입 시 첫 청크 전(`t=0s`) 사전 예열 지식 초기화 |
| `data/tmp/vocal_stems/` | 음원 분리(BGM 보존) 비동기 생성 스템 및 불변 리비전 롤링 파일 디스크 LRU 캐시 (`VOCAL_SEPARATION_CACHE_MB`) | BGM 유지 더빙 재활성화 시 자동 재생성 |
| `data/tmp/storyboard_cache/` | 로컬 영상 키프레임 스킵(`-skip_frame nokey`) 5×5 타일 시트 JPEG 디스크 LRU 캐시 (최대 `256MB`) | 탐색바 호버 시 백그라운드 1패스로 자동 재생성 |
| `data/tmp/{export,mux}_artifacts/` | 자막 저장·영상 병합 불변 스냅샷 버킷 (버킷당 최대 128건 · 7일 보관, 일반 버퍼 정리에서 보호) | 이전 다운로드·병합 재다운로드 링크 만료 (`410`/`404`) |
| `data/tmp/youtube_cache/.channel_avatars.json` | 유튜브 채널 프로필 아바타 URL 디스크 캐시 (최대 400채널 · 176px 정규화) | 다음 유튜브 재생 시 비동기 자동 재조회 |
| `data/runtime_prefs.json` | YouTube 캐시 상한 등 런타임 환경설정 영구값 | 기본값(`1024MB`) 복원 |
| `data/tts_pronunciation_overrides.json` | 사용자 커스텀 TTS 발음 사전 (선택 생성) | 기본 사전(`pronunciation_rules_ko.json`)만 사용 |
| `data/webview_profile/` | Edge WebView2 내장 `YouTube 홈` 프로필·로그인 쿠키 (로컬 전용, 배포본 제외) | 재로그인 필요 외 앱 실행 무영향 |

### 자주 확인하는 트러블슈팅 포인트

- **수정된 UI·런처가 브라우저/창에 안 보일 때**: 브라우저 강력 새로고침(`Ctrl+F5`) 또는 `start_snapplayer.bat` 재실행(`--refresh`가 UI/백엔드 인플레이스 갱신뿐 아니라 `desktop_app.py` 변경 시 `_launcher_changed_for_refresh()` 감지로 자동 인계 재시작을 수행하며, 강제 초기화가 필요할 때는 `start_snapplayer.bat --restart` 사용).
- 내장 YouTube의 광고 차단 경고창과 초기 버퍼링은 [아래 점검 절차](#내장-youtube-광고-차단-경고와-초기-재생-지연)를 따릅니다.
- **이전 번역 결과가 캐시에서 계속 나올 때**: 플레이어 `재처리` 모달에서 **"기존 번역 캐시 무시하고 새로 번역"** 체크 후 재실행.
- **자동 말투(`auto`)가 의도와 다르게 선택될 때**: 서버 로그(`자동 말투 확정: ... (polite=..., casual=...)`)에서 판단 근거를 확인하고 [`core/infra/translation/register_policy.py`](../core/infra/translation/register_policy.py)의 `RegisterPolicyConfig` 임계값·가중치만 조정하면 실시간/일괄 전체에 일관 반영됩니다.
- **특정 언어 챕터만 다시 만들고 싶을 때**: 플레이어 하단 챕터 팝오버 상단에서 방식(`공식`/`✨ AI`)과 언어를 고른 뒤 `↻`(개별 재시도) 또는 `✕`(개별 삭제)를 클릭합니다.
- **우측 자막 목록 카드가 다줄에서 잘릴 때**: `.transcript-card .ko-editor`의 `field-sizing: content` 및 [`ui/app.js`](../ui/app.js)의 `autoResizeKoEditor()` / `#liveTranscriptWrap` `ResizeObserver` 바인딩을 점검합니다.
- **실시간 자동 용어집(`auto_glossary`) 및 키프레임 시각 맥락 동작 확인**: 로컬 영상 세션 시작 직후 `live-visctx-<session_id>` 데몬 스레드가 무VRAM RapidOCR(또는 `VLM_BASE_URL` 설정 시 VLM)로 키프레임 고유명사를 선행 주입하고, `STARTUP` 초반 구간부터 `live-autoglossary-<session_id>`가 대사 기반 용어집을 추출(`sanitize_extracted_glossary_entries`로 행성명·과학 원소 오역 오염 차단)해 후속 번역·캐시에 반영함.
- **BGM 유지 더빙 폴백·파일 잠금 주의**: `auto` 모드에서는 `HTDemucs v4`(20× 실시간 · 760MB VRAM)를 우선 사용하고 미설치 시 `BS-RoFormer` → `ffmpeg_center_cancel` 순으로 폴백합니다. Windows 스트리밍 중 `WinError 32` 파일 잠금을 막기 위해 부분 파일은 반드시 고유 리비전명(`instrumental_partial_r{rev}.m4a`)으로 생성하고 기존 파일을 덮어쓰지 않도록 유지합니다.
- **Index-Translate 9B `peg-native` 500 오류 주의**: `llama-server`의 Qwen3.5 구조화 출력 파서 충돌을 피하기 위해 [`TranslatorRegistry`](../core/infra/translation/registry.py)에서 `Index-Translate` 계열에는 `prefer_plain_numbered=True` 및 `group_size<=4`를 적용합니다.
- **Index-9B가 CPU로 전환되거나 첫 자막이 늦을 때**는 llama.cpp 시작 로그의 레이어 배치·슬롯·실행 장치와 ASR 준비 시각을 확인합니다. GPU 기동 후의 번역 시간과 재생 중 버퍼도 따로 기록합니다. [실행 조건](ARCHITECTURE.md#로컬-gguf-배치와-첫-자막-준비) · [회귀 검증](QUALITY_MAINTENANCE.md#저vram과-첫-자막-회귀-검증)
- **특정 락 순서 주의**: [`LivePlayerSession`](../core/service/live_player_service.py)에서 `_cond` 보유 중 `_auto_glossary_lock`을 읽을 수 있으므로(`_build_snapshot_locked`), `_auto_glossary_lock` 내부에서 절대 `_cond`를 획득하지 않도록 유지할 것.
- **크로스 로케일(`cp1252` / `en-US`) · 오프라인 CI 방어 규칙**:
  - CLI/런처(`cli.py`, `desktop_app.py`) 진입점에서는 반드시 [`ensure_utf8_stdio()`](../core/logger.py)를 호출해 영문 Windows 콘솔(`cp1252`)에서도 `--help` 한글 출력 시 `UnicodeEncodeError`가 나지 않도록 유지합니다.
  - `pytest` 내 `subprocess.run(..., text=True)` / `Popen(..., text=True)` 호출에는 항상 `encoding="utf-8", errors="replace"`를 명시해 한글 JSON stdout 디코딩 오류를 방지합니다.
  - HTTP/HF Hub에서 보조 모델을 내려받는 모든 모듈은 [`_is_offline_env()`](../core/infra/asr/speaker_gender_classifier.py)처럼 `HF_HUB_OFFLINE`·`TRANSFORMERS_OFFLINE` 환경변수를 존중해 오프라인/CI 실행 시 즉시 내장 폴백으로 전환해야 합니다.
  - 브라우저 E2E 스모크([`scripts/browser_e2e_smoke.mjs`](../scripts/browser_e2e_smoke.mjs))는 `en-US` 등 비한국어 OS 로케일에서도 `.ko.srt` 픽스처가 동일하게 동작하도록 `#playerTargetLang`을 명시 고정합니다.
- **버전 관리 SSOT**: 앱 버전은 [`pyproject.toml`](../pyproject.toml)의 `project.version`만 단일 수정하면 [`config.py`](../config.py) `APP_VERSION`, [`server.py`](../server.py), `/api/system/info`, 프로그램 정보 탭에 자동 반영됩니다.
- **개발자 전용 로컬 관제 대시보드 (배포본 미포함)**: 루트의 [`open_dev_dashboard.bat`](../open_dev_dashboard.bat) 또는 `python scripts/dev_dashboard.py`를 실행하면 `127.0.0.1:4988` 루프백 전용 페이지에서 CI 통과, GitHub Traffic, 릴리스 다운로드, Issues, Pages 헬스, 로컬 워크스페이스 및 실행 중 앱(`:4900`) 상태를 한눈에 확인하고 빠른 테스트를 실행할 수 있습니다(`--snapshot build/dev-dashboard/index.html` 정적 스냅샷 지원).

### 내장 YouTube 광고 차단 경고와 초기 재생 지연

- **광고 차단 프로그램이 허용되지 않는다는 경고창**이 뜨면 영상 URL, 로그인 여부, 첫 진입·추천 영상 클릭 등 진입 경로와 경고가 뜬 시점을 기록합니다. 같은 WebView2에서 같은 영상의 **필터 ON / 필터 OFF**를 비교하고, 수정 확인은 **필터 ON**에서 진행합니다. Chrome용 AdGuard는 내장 WebView2에 자동으로 적용되지 않습니다.
- 경고 조사에서는 광고 요소 숨김이 `ytd-app`·`ytm-app` 내부에 한정되고, 일반 `JSON.parse()` 호출과 재생 경로 밖의 응답이 보존되는지 확인합니다. 광고 필드 제거는 확인된 플레이어 데이터와 재생 응답에 적용합니다. `Request` 객체는 브라우저의 URL 접근자로 재생 요청 여부를 판별합니다. [SnapPlayer 필터 코드](../desktop_app.py) · [AdGuard의 YouTube 예외 규칙](https://github.com/AdguardTeam/AdguardFilters/blob/master/BaseFilter/sections/antiadblock.txt#L6452-L6455) · [YouTube 감지 동작 공개 분석](https://gist.github.com/insin/5e462777544270adcc469dfcc0c013c6)
- **첫 재생까지 2~4초 버퍼링 또는 ‘동영상 끊김 현상이 발생하나요?’ 알림**이 있으면 첫 `videoplayback` 응답과 `installSabrDelayRecovery`를 확인합니다. 팝업의 발생 여부와 본영상 시작 시간은 각각 측정합니다. [SnapPlayer 재생 복구 코드](../desktop_app.py)
- `desktop_app.py`를 수정한 뒤 `start_snapplayer.bat --restart`로 자식 WebView2에 문서 스크립트를 다시 등록합니다. `node --test tests/test_channel_library_ui.cjs`와 `.venv\Scripts\python.exe -m pytest -q tests/test_desktop_packaging_and_ui_tokens.py -k youtube`로 회귀를 확인합니다.
- **2026-12-06 비교 결과.** 임시 Edge 프로필의 합성 페이지에서 수정 후에는 페이지 바깥의 검사 요소와 일반·합성 JSON이 보존됐습니다. **필터 ON**에서 앱 내부 광고 요소는 숨겨졌고, 합성 재생 응답의 광고 필드는 제거되면서 스트림과 자막 정보는 유지됐습니다. JavaScript 188건과 YouTube 데스크톱 Python 검사 11건이 통과했습니다. 사용자에게 경고가 뜬 실제 YouTube 세션에서의 재확인은 남아 있습니다.

---

## 5. 표준 검증 명령어

코드 변경 후 아래 전체 검증 통과를 기준으로 커밋합니다. (GitHub Actions [`SnapPlayer CI`](../.github/workflows/ci.yml) 게이트와 동일)

```powershell
# 1. 차세대 파이프라인 · 스토리보드 · 핵심 품질 · API 회귀 테스트
.venv\Scripts\python.exe -m pytest -q tests/test_vocal_separation.py tests/test_asr_routing_and_engines.py tests/test_tts_and_dubbing_pipeline.py tests/test_translation_register_and_multilingual.py tests/test_summary_timeline.py tests/test_youtube_and_streaming.py tests/test_storage_models_and_regressions.py tests/test_server_api_and_runtime.py tests/test_translation_orchestration.py

# 2. Python 전체 회귀 테스트 (CI 오프라인 환경 시뮬레이션)
$env:HF_HUB_OFFLINE='1'; .venv\Scripts\python.exe -m pytest -q

# 3. JS 문법 검증 (ui/*.js, ui/modules/*.js, ui/locales/*.js) + Node 프론트엔드 단위 테스트 (.cjs 전체)
Get-ChildItem ui\*.js, ui\modules\*.js, ui\locales\*.js | ForEach-Object { node --check $_.FullName }
node --test tests\*.cjs
```
