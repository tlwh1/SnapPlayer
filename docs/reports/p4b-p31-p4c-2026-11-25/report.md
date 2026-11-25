# P4-B · V0.1 · P3.1-B · P3.1-A 구현 및 P4-C 오프라인 실험 완료 보고서

- 작성 일시: 2026-11-25
- 대상 범위: **P4-B**(일본어 단어 경계 최적화) → **V0.1**(계측 분류 수정 + 첫 더빙 게이트) → **P3.1-B**(STARTUP/PLAYING/SEEKING/PAUSED 라이프사이클 분리) → **P3.1-A**(폐루프 의미·배속 상한·동적 마감·재생 보호) → **P4-C**(일본어 선택적 음향 재인식 오프라인 실험, 프로덕션 비활성)
- 기본 플래그 정책 유지([config.py](../../../config.py)):
  - `enable_isochronous_dubbing = False`
  - `enable_adaptive_degradation = False`
  - `enable_closed_loop_dubbing = False`
- 신규 AI 모델 다운로드 없음 (기존 로컬 캐시 `Faster-Whisper Large-v3`, `Parakeet-TDT-0.6B-v3 ONNX`, `Index-Translate-9B-GGUF`, `Supertonic-3` 사용)

---

## 1. 단계별 변경·검증 커밋 이력

| 단계 | 커밋 | 주요 변경 파일 | 핵심 내용 |
| :--- | :--- | :--- | :--- |
| **P4-B** | `c768bb5` | `core/infra/asr/vad_segmenter.py`, `tests/test_japanese_word_boundary.py` | 일본어(`ja`) 한정 ±4토큰 비용 탐색 기반 분할점 선정(`choose_ja_split_index`, `_is_natural_ja_particle_boundary`), +4자/+0.6초 소프트 여유, 대안 부재 시 폴백 사유 로깅 |
| **V0.1** | `34426c6` | `ui/tts-dubber.js`, `ui/app.js`, `ui/index.html`, `docs/reports/v0-p4a-2026-11-25/dubber_driver.cjs`, `tests/test_dubbing_timing.cjs` | 정상 발화 후 무음/첫 더빙 지연/실제 미합성 누락/Seek/일시정지/중첩/슬롯 초과 7종 분리, 첫 더빙 클립 준비 후 재생 시작 게이트(`assessInitialDubReadiness`, `startFirstDubGatedPlayback`) |
| **P3.1-B** | `4cb567b` | `core/domain/adaptive_policy.py`, `core/service/live_player_service.py`, `tests/test_adaptive_policy.py` | `STARTUP` / `PLAYING` / `SEEKING` / `PAUSED` 라이프사이클 분리, `STARTUP` (`B=0`) `startup_fast_path` 적용으로 초기 `EMERGENCY` 오작동 차단, 텔레메트리(`lifecycle`, `startup_fast_path`) 노출 |
| **P3.1-A** | `cf8fc14` | `core/infra/translation/prompt_utils.py`, `core/infra/translation/quality_gate.py`, `core/service/translation_helper.py`, `core/service/tts_dubbing_service.py`, `api/routers/tts.py`, `ui/tts-dubber.js`, `ui/index.html`, `tests/test_closed_loop_dubbing.py`, `tests/test_dubbing_timing.cjs` | `specific`/`only`/`at least`/`unless`/시간 관계/부정·의문문 의미 보존 검증, 엔진별 유효 배속 상한(`get_engine_speed_profile`: Supertonic `1.58x` 네이티브 vs WSOLA `1.42x`, GPU TTS `qwen3`/`qwen3_clone` 및 `edge_tts` 자동 폐루프 제외), 2단계 재합성 채택 게이트(`evaluateClosedLoopResynthAdoption`), EWMA/p90 기반 동적 마감 여유 시간(`computeClosedLoopRequiredSlackSec`), 예약·재생 중 오디오 보호 |

---

## 2. P4-B 일본어 단어 경계 최적화 실측 결과

### 2.1 스냅샷 회귀 테스트
- [tests/test_japanese_word_boundary.py](../../../tests/test_japanese_word_boundary.py) 포함 ASR 세그먼테이션 회귀 검증 통과:
  - `一 | 人`, `データベ | ース`, `血 | 液`, `意味か | ってこと`, 숫자+단위 분절, 연속 한자/장문 가타카나(안전 대안 없을 때 폴백 및 사유 기록), 무구두점 장문 + SSOT 화자 경계, 중국어(`zh`)·한국어(`ko`) 회귀 없음 확인.

### 2.2 실음성 3편 Before/After (`eval_p4c_offline.py` / `p4c_offline_results.json`)

> 실측 조건: [p4c_offline_results.json](p4c_offline_results.json) 기준 동일 16kHz WAV와 청크 프로파일(`18s + 30s`, overlap `2.5s`)로 P4-B 적용 후 라이브 청크 파이프라인 재실행, 기존 P4-A 진단 결과([p4a_diagnosis.json](../v0-p4a-2026-11-25/p4a_diagnosis.json))와 대조.

| 영상 ID | 분석 구간 | Before (`p4a_diagnosis.json`) | After (`P4-B`) | 비고 |
| :--- | :--- | :--- | :--- | :--- |
| `3qJXDMMXUpI` | 0~108s (`23` 세그먼트) | 65.03~71.86s `全部一 \| 人で準備する` 및 E2E `70.66s` 내부 분절 | **`全部一人で準備するつもりでいたんですけれども`**, `post_anomalies = 0` | 실시간 E2E(`95s`)에서도 `65.18~70.66s: ...全部一人で` + `70.68~71.86s: 準備する`로 단어 내부 분절 해소 |
| `GZRCpEGmhS0` | 0~180s (`67` 세그먼트) | `データベ \| ース` (`5.14s`), `意味か \| ってこと` (`104.84s`), `料理 \| って` 등 `word_internal_split=4` | **`データベース化してありますので`**, **`...意味かってことなんじゃないかって思います`**로 결합; 잔존 2건(`97.56s 料理\|料理의量`, `16.7s 料理\|って`) | `데이터베\|스`·`의미か\|ってこと` 해소. 잔존 16.7s는 `料理` 뒤 소문자 `っ` 시작 조사 분절, 97.56s는 중복 발화 청크 경계 |
| `YNEe6ld_vnk` | 0~180s (`87` 세그먼트) | `16.82s: ちょっと血 \| 液チェック` (`word_internal_split=1`) | `16.82s: ちょっと血 \| 液チェック` 및 `156.09s: 今 \| 佐藂ルーバー` (`post_anomalies = 2`) | **`16.82s`는 1번 청크(`0~18s`) 말미 `apply_trailing_holdback` / `ChunkWordBoundaryCoordinator` 청크 절단 경계에서 발생해 `split_words_to_cues` 단일 세그먼트 탐색으로 해소되지 않음** |

---

## 3. P4-C 일본어 선택적 음향 재인식 오프라인 실험 결과

### 3.1 `Qwen3-ASR` 모델 경로 진입 원인 확인
- [qwen3_asr_adapter.py](../../../core/infra/asr/qwen3_asr_adapter.py#L244-L245)에서 `preset = ASR_PRESETS.get(options.asr_preset, ASR_PRESETS["qwen3_asr_fast"])` 및 `model_name = options.asr_model or preset["model"]`를 사용하므로, `PipelineOptions(asr_backend="qwen3_asr")` 호출 시 기본값(`asr_preset="accurate_v3"`, `asr_model="Systran/faster-whisper-large-v3"`)이 그대로 전달되어 CTranslate2 Faster-Whisper 모델 경로로 진입한 것으로 확인되었다.
- 로컬 HuggingFace 캐시(`~/.cache/huggingface/hub`) 조회 결과 `Qwen/Qwen3-ASR-*` 가중치는 캐시되어 있지 않으며, 규칙에 따라 신규 모델 다운로드 없이 기존 상주 `Systran/faster-whisper-large-v3`로만 오프라인 실험을 수행했다.

### 3.2 실험 조건 및 실측 수치 ([eval_p4c_offline.py](eval_p4c_offline.py) / [p4c_offline_results.json](p4c_offline_results.json))
- 모델: 상주 `Systran/faster-whisper-large-v3` (`device=cuda`, `compute_type=float16`, `beam_size=5`, `condition_on_previous_text=False`)
- 주 트리거 규칙 (`no_speech_prob` 미사용):
  1) 가타카나 연속 3자 이상(`[ァ-ヶー]{3,}`) 포함 **AND** `min(word.prob) < 0.72`
  2) **또는** `avg_logprob < -0.45` (길이 4자 이상)
- 재인식 방법: 대상 세그먼트 전후 약 `10초` 크롭(`max 12s`) 1회 실행 후 원 타임스탬프(`[seg_start - 0.18, seg_end + 0.18]`) 중점 포함 단어 추출.

#### (1) 트리거 빈도 · 추가 지연 · 자원 사용
| 항목 | `3qJXDMMXUpI` (0~108s) | `GZRCpEGmhS0` (0~180s) | `YNEe6ld_vnk` (0~180s) | 합계 / 전체 |
| :--- | ---: | ---: | ---: | ---: |
| 전체 세그먼트 수 | 23 | 67 | 87 | **177** |
| 주 규칙 트리거 수 (비율) | 2 (8.7%) | 8 (11.9%) | 39 (44.8%) | **49 (27.7%)** |
| 텍스트 변경 발생 수 | 2 | 7 | 38 | **47** |
| 추가 ASR 지연 (평균 / p95 / 최대 / 총합) | - | - | - | **861.1 ms / 1,194.4 ms / 1,352.5 ms / 42,193.2 ms** |

- 프로세스 RSS: 실험 시작 `426.3 MB` → 종료 `1,088.5 MB` (Whisper 모델 상주 포함). (`torch.cuda.memory_allocated()`는 CTranslate2 네이티브 CUDA 할당을 추적하지 않아 `0.0 MB`로 표시되며, 유휴 RTX 4080 기준 `nvidia-smi` 전체 점유 `1,360 / 16,376 MiB`.)
- 참고로 `GZRCpEGmhS0`/`YNEe6ld_vnk`의 YouTube `.ja.json3` 자막은 원본 영상과 인트로/구간 오프셋이 존재해 타임스탬프 직접 대조의 정확 기준(ground truth)으로는 한계가 있어, 사전 검증 오인식 4건과 49건 전수 텍스트 감사 결과를 분리 보고한다.

#### (2) 검증된 오인식 탐지율 · 교정 성공률 · 정상 발화 훼손율
- **사전 확인된 실제 오인식 4건 대조**:
  1. `3qJXDMMXUpI` `37.59s` `オープンしました` (정답: `応募しました`): **미탐지** (`min_word_prob = 0.8945 >= 0.72`, `avg_logprob = -0.0126`). 보조 민감도 분석(`< 0.92`, `533.5 ms`)으로 강제 재인식해도 중심 10초 크롭에서는 여전히 `オープンしました` 출력(VAD/윈도우 시작 위치에 극도로 민감).
  2. `3qJXDMMXUpI` `88.82s` `アイティア` (정답: `アイデア`): **탐지 성공** (`prob = 0.5601`) → `では出てこないアイディアとかがたくさん出てきて` (핵심 어휘는 `アイディア`로 근접 개선되었으나 전후 경계 단어 유입).
  3. `GZRCpEGmhS0` `46.4s` `費用を加えてないので` (정답: `火をくわえてないので`): **탐지 성공** (`min_prob = 0.0008`, 동반 가타카나 `サラダ` 덕분에 트리거) → **`火をくわえてないので`로 실제 교정 성공** (단 끝부분 인접 단어 `コ` 유입).
  4. `GZRCpEGmhS0` `102.06s` `断りに合うように` (정답: `理に`): **미탐지** (가타카나 부재, `avg_logprob = -0.1655`).
  - **요약**: 검증 오류 4건 중 **탐지 2/4 (50.0%)**, **완전 교정 1/4 (25.0%)** (+ 부분 변이 1건).
- **오탐(FP) 및 정상 어휘 훼손 실태 (전수 49건 감사)**:
  - 정상 발화 포함 오탐 트리거가 다수이며(특히 다화자 잡음 구간 `YNEe6ld_vnk`에서 `44.8%` 폭증),
  - 크롭 후 단어 중점 매칭 재조합 과정에서 **시작/끝 경계 이탈 및 인접 발화 혼입(`reText[0] != origText[0]` 또는 첫 글자 절단)이 `39 / 49건 (79.6%)`**, 공백 소멸 `1건`(`佐藁え? → ""`) 발생.
  - 정상 단어·고유명사 직접 훼손 사례 확인: `ウエイターの仲間である → 仕事ではなくウェイターの仏である`, `よっしゃーありがとうございます → しいよっしゃーあれだす`, `チョコピーナッツバター → ョコピーナッツバター`, `ルンバ深澤そう → トルンギャカそう`.
- **판정**: 현재 구조의 10초 로컬 크롭 + 고정 확률 임계값 기반 P4-C는 **오탐 과다·고확신 환각 미탐·심각한 경계 훼손(79.6%)**으로 인해 **프로덕션 비활성 유지(실험 종료)** 가 타당하다.

---

## 4. V0.1 · P3.1-B · P3.1-A 통합 회귀 및 최소 실 E2E 검증 결과

### 4.1 통합 자동화 회귀 테스트
- **Python (`pytest`)**: 19개 테스트 파일 **`225 passed`** (`13.76s`)
- **JavaScript (`node --test`)**: 전체 `tests/*.cjs` **`108 passed, 0 failed, 0 skipped`**
- **주의 — 실행 환경 경계**: 본 머신에 Chrome/Playwright 브라우저가 설치되어 있지 않아(`playwright_py=False`, `chrome=None`), UI 더빙 스케줄러 E2E 검증은 Node `SimAudioContext`(WAV 헤더 길이·타이머 모사) 기반 [dubber_driver.cjs](../v0-p4a-2026-11-25/dubber_driver.cjs)로 실행하였다. 실제 Chrome의 `GainNode` 지수 램핑·장치 오디오 버퍼 지연·자동재생 제스처 정책은 본 측정에 포함되지 않는다.

### 4.2 최소 실 E2E 검증 ([run_minimal_e2e.py](run_minimal_e2e.py) / [minimal_e2e_summary.json](minimal_e2e_summary.json))

| 항목 | `XeSu9fBJ2sI` (`105s`, P2 ON · P3 ON · Isochronous ON) | `3qJXDMMXUpI` (`95s`, 기본값 OFF·OFF·OFF) |
| :--- | :--- | :--- |
| **TTFS (첫 자막)** | `8.081 s` | `8.556 s` |
| **첫 더빙 준비 (`firstDubReadySec`)** | `8.804 s` | `9.154 s` |
| **재생 시작 벽시계 (`playbackStartWallSec`)** | `8.880 s` (`first_dub_ready` 게이트 작동) | `8.560 s` (`initial_silence` 바이패스 작동) |
| **첫 오디오 재생 (`firstAudioPlayWallSec`)** | `8.881 s` (대기 없이 즉시 출력) | `25.543 s` (초반 무음 후 첫 발화) |
| **라이프사이클 & 초기 적응 상태** | `STARTUP` 대기 중 서버 `PAUSED -> NORMAL` 유지 (`EMERGENCY` 오진입 0건); 이후 `PLAYING` 1.69s 시점 B=1.8s에서 정상 `EMERGENCY` 진입 후 `CRITICAL -> CAUTION -> NORMAL` 회복 (`전이 3회`) | `NORMAL` 106.66s (`전이 0회`) |
| **Underrun 분류 (`V0.1`)** | 실제 누락 `underrunCount = 2` (`0.302 s`), 정상 발화 후 무음 `31 ticks (4.758 s)` 분리 제외 | 실제 누락 **`underrunCount = 0`**, 정상 발화 후 무음 **`124 ticks (19.281 s)`** 분리 제외 |
| **중첩 / 슬롯 초과** | `concurrentOverlapCount = 0`, `slotOverflowCount = 2` | `concurrentOverlapCount = 0`, `slotOverflowCount = 2` |
| **폐루프 통계 (`P3.1-A`)** | `attempts=4`, `accepted=2` (`CapCross=1`, `TargetCross=1`), `rejected=1`, `failed=0`, `skippedDeadline=1`, `skippedPlayback=1`, `skippedEngine=0` | `attempts=0` (OFF 동작 유지) |
| **폐루프 실측 사례** | ① `87.257s` (`specific question` 누락 후보) → **`quality_rejected:missing_qualifier_specific`** 로 의미 손실 차단!<br>② `109.09s`: `raw 3.573s → 2.668s` (`1.35x` 하회 교차 채택)<br>③ `116.68s`: `raw 5.401s → 4.664s`, **`adj 3.791s → 3.510s` (`<= 3.52s` 슬롯 내로 `1.42x` WSOLA 상한 초과 해소)** | - |
| **자원 사용 (Peak RAM / Peak VRAM)** | `11,606.2 MB` / `7,566.0 MB` (`avgGpuUtil 36.7%`) | `8,980.4 MB` / `11,594.0 MB` (`avgGpuUtil 23.4%`) |
| **스키마 오류 (`schemaErrors`)** | `0` | `0` |

### 4.3 `Parakeet-TDT-0.6B-v3 ONNX` 영어 호환성 검증
- 캐시 오디오([XeSu9fBJ2sI_audio_139.m4a](../../../data/youtube_cache/XeSu9fBJ2sI_audio_139.m4a) 앞 `25s`) 대상 `parakeet_onnx` / `english_fast` 실행 결과: **`5.76 s` 완료, `9`개 영어 세그먼트 정상 추출** (구두점·언어 코드 `en` 정상, 일본어 P4-B 변경으로 인한 무회귀 확인).

---

## 5. 잔존 한계 및 후속 권장 사항
1. **청크 절단 경계(`16.82s` `血\|液`)**: `split_words_to_cues` 단일 세그먼트 경계 탐색(`P4-B`)은 동일 세그먼트/청크 내부 분절을 효과적으로 해결하나, 18초 청크 말미 `ChunkWordBoundaryCoordinator.apply_trailing_holdback`에서 끊기는 한자 복합어는 별도 청크 경계 휴지/토큰 정렬 보강 대상이다.
2. **WSOLA 배속 상한 헤더 정밀도**: 백엔드 `X-Substream-TTS-Effective-Cap`은 `base_speed` 기준 총 배속 상한(`1.580`)을 전달하고, 프론트엔드 `resolveEngineClosedLoopProfile`은 `X-Substream-TTS-Isochronous: 1`일 때 WSOLA 단일 패스 배율 상한 `1.42`를 `requiredRatioCap`으로 사용해 정합성을 유지한다.
3. **실 브라우저 WebAudio 수동 확인**: `SimAudioContext`에서 첫 더빙 게이트, underrun 배제, 비중첩 재생이 검증되었으므로, 실제 Chrome/Edge에서 `enable_adaptive_degradation`·`enable_closed_loop_dubbing` 토글 시 오디오 끊김 여부를 최종 청취 확인하는 것을 권장한다.
