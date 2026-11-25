# P4-D · P3.1 감사 · V1 실제 Chrome 검증 · UI 토글 & RC 준비 완료 보고서

- 작성 일시: 2026-11-25
- 대상 커밋: `457630b`(P4-D) → `5ba7649`(P3.1 감사) → `f72cfa6`(UI 토글·최소 HUD·배속 상한 정합성) + 본 보고서
- 기본 플래그 정책 유지([config.py](../../../config.py)):
  - `enable_adaptive_degradation = False`
  - `enable_closed_loop_dubbing = False`
  - `enable_isochronous_dubbing = False`
- P4-C 선택적 음향 재인식: **프로덕션 비활성(실험 종료 상태 유지)**
- 신규 AI 모델 다운로드·신규 DB 추가·대규모 아키텍처 변경 없음

---

## 1. 변경 파일 및 커밋 내역

| 커밋 | 단계 | 변경 파일 | 핵심 내용 |
| :--- | :--- | :--- | :--- |
| `457630b` | **P4-D** | `core/infra/asr/vad_segmenter.py`, `core/infra/asr/word_stitcher.py`, `core/service/live/chunk_word_boundary.py`, `tests/test_japanese_word_boundary.py` | 일본어 경계 비용 함수 `score_ja_word_boundary` 공용화, `split_committed_and_holdback_words` 일본어 holdback 경계 최적화 및 `ChunkWordBoundaryCoordinator` CJK `max_chars=36`·복수 화자 분리 보존 |
| `5ba7649` | **P3.1 감사** | `core/infra/translation/quality_gate.py`, `core/service/live_player_service.py`, `ui/tts-dubber.js`, `ui/index.html`, `tests/test_closed_loop_dubbing.py`, `tests/test_adaptive_policy.py`, `tests/test_dubbing_timing.cjs` | 폐루프 통계 정합성(`attempts == accepted+rejected+failed+cancelled`, 프리페치 vs 실제 재생 `playedCondensedCount` 분리), `뿐만 아니라`/`3개 이상`/`안돼요` 의역 오기각 제거, `STARTUP` 25s/`playback_sec<=0.5` 고착 방지 |
| `f72cfa6` | **V1 보완 & UI** | `core/service/tts_dubbing_service.py`, `core/domain/models.py`, `api/schemas.py`, `api/routers/player.py`, `api/routers/tts.py`, `core/service/live_player_service.py`, `ui/tts-dubber.js`, `ui/app.js`, `ui/index.html`, `tests/test_dubbing_timing.cjs`, `tests/test_server_api.py` | Supertonic `effective_speed_cap` `1.580` 통일, 3종 독립 토글(기본 `False`), 미지원 엔진 안내, 5종 최소 HUD(`resolveMinimalDubHudState`), 개발자 상세 계측 `<details>`, 세션 중 옵션 전환 API(`/dubbing-options`) |

---

## 2. P4-D 일본어 청크 경계 개선 결과

### 2.1 동일 조건 Before/After 실측 ([eval_p4d_boundaries.py](eval_p4d_boundaries.py) / [p4d_boundary_comparison.json](p4d_boundary_comparison.json))
동일 16kHz WAV, 동일 청크 스케줄(`18s + 30s`, overlap `2.5s`), 동일 평가 구간 및 동일 경계 이상 검출 기준으로 대조하였다.

| 영상 ID | 분석 구간 | Pre-P4-B | Post-P4-B | Post-P4-D | 변화 상세 |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `3qJXDMMXUpI` | 0~108s (`23` segs) | `word_internal_split=0` (라이브 `65.03~71.86` `一\|人` 존재) | `0` | **`0`** | `全部一人で準備するつもりでいたんですけれども` 유지 |
| `GZRCpEGmhS0` | 0~180s (`69` segs) | `word_internal_split=4`, `duplicate=1` | `2` (`smallKana=1`, `kanji=1`) | **`1`** (`smallKana=0`, `kanji=1`) | `15.255s 堀本さん料理 \| って` → **`堀本さん料理って` + `どういう意味ですか…`** 로 해소. 잔존 1건(`97.56s`: `料理` \| `料理の量って`)은 Whisper 자체 연속 중복 인식이며 단어 내부 절단 아님 |
| `YNEe6ld_vnk` | 0~180s (`87` segs) | `word_internal_split=1` | `2` (`16.82s 血\|液`, `156.09s 今\|佐藂`) | **`1`** (`156.09s` 화자 전환 경계만 잔존) | **`16.82s ちょっと血 \| 液チェック` 완전 해소** (`COM0: ...一回そぎ落としたらちょっと` → `REC1: 15.36~20.72s 血液チェックと検査戻したい`). 잔존 1건(`156.09s`: `…今` \| `佐藂ルーバー…`)은 두 화자(`深澤`→`佐藂`) 간 전환 경계 |

### 2.2 추가 처리 지연·자원 사용량 및 원문 불변 조건
- **처리 시간 / 메모리**: 3편 합산 Pass-1 청크 ASR+P4-D 경계 처리 `52.65s` (`3qJXDMMXUpI` `11.22s`, `GZRCpEGmhS0` `15.13s`, `YNEe6ld_vnk` `26.26s`), 프로세스 RSS `1,085.2 MB`. (P4-B/D 경계 비용 탐색은 CPU 문자열 연산으로 1세그먼트당 1ms 미만 수준이며 추가 GPU 추론 없음)
- **원문 손실·중복·타임스탬프·화자 불변**: [test_japanese_word_boundary.py](../../../tests/test_japanese_word_boundary.py) 10개 스냅샷/불변 테스트(`血|液`, `一|人`, `データベ|ース`, `意味か|ってこと`, `料理|って`, 숫자+단위, 청크 말미 화자 전환, 긴 무음 후 복귀, Seek/generation reset, 중/한 무회귀) **전부 통과**, 3편 실음성에서도 결합 글자 수(`355` / `1,232` / `1,141`자) 손실 없이 Word-Timeline SSOT 유지 확인.

---

## 3. P3.1 안전성 및 텔레메트리 정합성 감사 결과

### 3.1 폐루프 통계 정합성 및 프리페치/실재생 분리
- **기존 불일치 수정**: 이전 `XeSu9fBJ2sI` 105초 E2E에서 `attempts=4`에 `accepted=2, rejected=1, skippedPlayback=1`로 집계돼 시도 전 스킵과 시도 후 취소가 한 카운터에 섞이던 문제를 수정했다.
- **개선 구조([tts-dubber.js](../../../ui/tts-dubber.js))**:
  - 시도 전 스킵: `skippedEngine`, `skippedDeadline`, `skippedPrePlayback` (`attempts` 미증가)
  - 시도 후 상호배타 결과: **`attempts == accepted + rejected + failed + cancelled`** (진행 중 제외)
  - **프리페치 vs 실제 재생 구분**: `109.09s` 및 `116.68s` 사례는 30초 선행 프리페치 창에서 선행 채택(`accepted`)된 것이었으며, 실제 WebAudio `playBufferForSegment` 진입 시점에만 `playedCondensedCount`를 별도 증가시키도록 분리·검증했다.

### 3.2 6계층 배속 계산 정합성 검증
실제 Chrome E2E 중 **중대한 불일치 1건**을 추가 발견해 수정했다:
- `SupertonicTtsAdapter`가 `supports_native_speed = False`(1.0x 합성 후 WSOLA 적용)로 정의되어 있어, `synthesize_clip`이 `get_engine_speed_profile`을 호출할 때 `1.780` 헤더를 반환하는 반면 `/api/tts/voices`와 프론트엔드 프로파일은 `1.580`을 기대하는 불일치가 존재했다.
- [tts_dubbing_service.py](../../../core/service/tts_dubbing_service.py#L204-L209)에서 `supertonic`의 `effective_speed_cap`을 **`1.580`** 으로 통일해 Chrome 실제 헤더·프로파일 모두 `effectiveSpeedCap=1.58`, `requiredRatioCap=1.463`(비등시성)/`1.42`(WSOLA 등시성)로 일치함을 확인했다.
- 전체 6단계 배속 단위 정리: `base_speed`(0.75~1.55) → 엔진 원시(1.0x ONNX) → WSOLA 등시성(`stretch <= 1.42`) → 슬롯 맞춤 잔여 WSOLA(총합 `<= 1.58`) → WebAudio `computeCatchupRate`(`<= 1.12 * video.playbackRate`) → 영상 재생 속도(`video.playbackRate`). 동일 클립에 중복 배속 곱셈 없음 확인.

### 3.3 의미 보호 규칙 & 초기 적응 제어
- **의역 오기각 발견 및 수정([quality_gate.py](../../../core/infra/translation/quality_gate.py))**: 기존 `_KO_NEGATION_RE`가 `"뿐만 아니라"` 속 `"아니"`를 부정어로 오인해 `"not only ~ but also"` 정상 축약을 `negation_omission_condense`로 기각하던 버그와 `"3개 이상"`/`"안돼요"` 오기각을 수정하고 회귀 테스트를 추가했다.
- **초기 적응 제어**: [live_player_service.py](../../../core/service/live_player_service.py#L1232-L1254)에서 `LIFECYCLE_STARTUP`을 `playback_sec <= 0.5` 및 `25초` 상한으로 제한해 무음 인트로 등에서 `startup_fast_path`가 장시간 고착되지 않도록 보강했다.

---

## 4. V1 실제 Chrome 브라우저 검증 및 청취 샘플

### 4.1 실제 Chrome Headless CDP WebAudio 검증 ([verify_chrome_v1.py](verify_chrome_v1.py) / [v1_chrome_results.json](v1_chrome_results.json))
시스템 설치 Chrome(`C:\Program Files\Google\Chrome\Application\chrome.exe`)을 실제 서버(`uvicorn`)에 연결해 실측한 결과:
- **자동재생 정책·사용자 제스처**: 제스처 전 `AudioContext.state === "suspended"`, 사용자 제스처(`userGesture=true`) 후 `"running"` (`48000Hz`)
- **UI 기본 상태 & 미지원 엔진 안내(`uiDomCheck`)**: 3종 토글 모두 기본 `unchecked`(`defaultsAllOff=true`), 초기 HUD `"더빙 끔"`, `qwen3` 선택 시 `#settingsOptClosedLoopNotice` 표시(`noticeVisibleForQwen=true`)
- **첫 더빙 게이트 & OFF/무음 호환성**: 더빙 OFF(`dubbing_disabled`), 시작부 무음(`initial_silence`), 첫 문장 미준비(`awaiting_first_dub`) → 실제 Supertonic-3 WAV `ctx.decodeAudioData` 후 **`first_dub_ready`** 전이 확인
- **실제 WebAudio 재생·덕킹·일시정지·Seek·배속·오류 폴백**: `<video>` 18초 MP4 재생 중 `observedSpeaking=true`, `observedDucked=true`, `rateDuring125=1.25`, 일시정지 후 speaking 해제(`-1`), Seek + generation 전환 후 잔여 발화 없음(`-1`), TTS 500 에러 시 `errMsgCaptured="Simulated 500"` 정상 폴백, **`maxConcurrentNative = 1`** (단일 `AudioBufferSourceNode` 비중첩 재생 — 초기 스크립트 `stop()` 미후킹 시 `2`가 관측되었으나 `stop()` 동기 해제 검증으로 동시 활성 `1` 확인)
- **브라우저 검증 한계**: Headless `--mute-audio` 모드에서 실행되었으므로 실제 물리 스피커 청감·드래그 다중 Seek 체감은 [수동 브라우저 검증 절차서](manual_browser_checklist.md)를 통해 사람이 최종 확인해야 한다.

### 4.2 동일 구간 Before/After 한국어 더빙 청취 샘플 ([generate_samples.py](generate_samples.py) / [samples_metadata.json](samples_metadata.json))
[samples/](samples/) 디렉터리에 Supertonic-3 44.1kHz WAV 비교 16종 생성 완료:
- `xe_116s_wsola_cap_cross`: 원문(`5.404s / appliedSpeed 1.71`) → 축약(`4.710s / appliedSpeed 1.49`), `clippedSamples=0`
- `xe_109s_target_cross`: 원문(`3.681s / 1.59x`) → 축약(`2.584s / 1.08x`), 무압축 자연 속도 회복
- `xe_95s_specific_preserved`: `"specific question"` → `"정확히 뭘 묻느냐에 따라 달라지는 것 같아요."` (`5.871s → 3.202s`, `1.78x → 1.15x`)
- `ja_3q_65s_natural_ko`: P4-B/D 통합 후 일본어 65.18s 문장 한국어 더빙 (`3.675s` / `2.479s`, `clippedSamples=0`)
- **평가 범위 고지**: AI 에이전트는 물리 오디오를 직접 청취할 수 없으므로 위 객관 지표(`durationSec`, `appliedSpeed`, `rmsDbfs`, `peakDbfs`, `clippedSamples=0`)까지만 확정 기술하며, 1.35x+ 및 종결어미 청감 자연스러움은 [samples/](samples/) 파일의 직접 청취를 통해 확정한다.

---

## 5. UI 설정 · 최소 HUD 및 전체 회귀 테스트 결과

- **UI 3종 독립 토글 & 최소 HUD([ui/index.html](../../../ui/index.html), [ui/app.js](../../../ui/app.js))**:
  - `적응형 재생 안정화`, `자연스러운 더빙 길이 조절`, `음성 싱크 정밀 보정` 3종 체크박스 모두 기본 OFF(`false`), 세션 생성(`/api/player/sessions`) 및 세션 중 전환(`/api/player/sessions/{id}/dubbing-options`) 독립 동작
  - 일반 사용자 HUD 라벨은 `더빙 끔` / `더빙 준비 중` / `AI 더빙 재생 중` / `재생 안정화 중` / `더빙 길이 최적화 중` / `더빙 준비 지연` 으로 제한하고, 상세 수치는 접이식 `<details id="settingsDevDiagnosticsDetails">` 내부로 격리
- **전체 단위 · 회귀 테스트 (f72cfa6 직후 실행)**:
  - **Node (`node --test`)**: 전체 `tests/*.cjs` **`109 passed, 0 failed, 0 skipped`**
  - **Python (`pytest`)**: ASR/경계·적응제어·폐루프·품질게이트·TTS·서버 API 등 19개 모듈 **`229 passed`**

---

## 6. Release Candidate 검증 매트릭스 및 정식 활성화 조건

| 검증 항목 | 현재 상태 | 근거 / 비고 |
| :--- | :---: | :--- |
| RTX 4080 + Faster-Whisper + Supertonic | **완료(단위·최소E2E·Headless Chrome)** | `229`+`109` 회귀, `XeSu9fBJ2sI`/`3qJXDMMXUpI` E2E, Chrome CDP WebAudio 통과 |
| 영어 기본 Parakeet 경로 | **완료(단위 + 25s 실음원)** | `parakeet_onnx` `5.76s` / 9세그먼트 무회귀 |
| 일본어 인터뷰(`3qJXDMMXUpI` 등 3편) | **완료(오프라인/E2E)** | P4-B/D 후 단어 내부·청크 `血\|液` 분절 해소 |
| **수동 물리 청취 & UI 조작** | **미검증(수동 절차 준비)** | [manual_browser_checklist.md](manual_browser_checklist.md) + [samples/](samples/) 청취 필요 |
| GPU TTS(`qwen3`) 및 원음 클론 실 E2E | **부분 검증(단위·제외 확인)** | 폐루프 자동 제외 단위 통과; GPU 클론 장시간 E2E는 RC 대상 |
| 8GB 이하 VRAM / CPU 중심 실행 환경 | **미검증(RC 계획 대상)** | 하드웨어 환경 제약으로 미실행 |
| 다화자 대화·고밀도 영어 장시간·반복 Seek/배속 체감 | **부분 검증(단위·Chrome 18s)** | `test_live_player_service.py` 및 18s Chrome 통과; 장시간(20분+) 반복 Seek/배속 RC 검증 필요 |

### 정식 기본값(`True`) 승격 조건
1. [수동 브라우저 체크리스트](manual_browser_checklist.md) 10개 항목 및 [samples/](samples/) 직접 청취에서 1.35x+ 구간의 음질·BGM 덕킹·초기 출발 체감 통과
2. 장시간(15~30분) 다화자 영상에서 `playbackRate` 전환 및 연속 Seek 10회 이상 시 싱크 누적 오차 및 `underrun` 0~저수준 확인
3. `qwen3` / `qwen3_clone` 및 저사양(<=8GB VRAM) 환경에서 `enable_adaptive_degradation`·`enable_isochronous_dubbing` 부하·지연 회귀 없음 확인
