# 품질 · 성능 최적화 전후 실측 보고서 (2026-12-07)

> **요약**: 7가지 최적화·품질 가설을 실제 오프라인 · GPU · FFmpeg · Supertonic-3 환경에서 계측하고, **실측 성과가 확인된 4개 트랙(Track 1 · Track 3-B · Track 4-A · Track 5)만 채택**했으며, **무성과·역효과가 확인된 3개 가설(Track 2 · Track 3-A · Track 4-B)은 즉시 폐기·원복**했습니다. (추가로 UI 탐색바 스토리보드 제어 로직을 [`ui/modules/seek-preview.js`](../../../ui/modules/seek-preview.js)로 분리·단위테스트 보강 완료)

---

## 1. 실험 설계 및 검증 환경

- **하드웨어 / 모델**: Windows 11 · RTX 4080 (`float16`), `Systran/faster-whisper-large-v3`, `IndexTeam/Index-Translate-9B.Q4_K_M.gguf` (`llama.cpp` CUDA `np=6, c=12288, fit_target=1920`), `Supertonic-3` CPU ONNX (`threads=6, speed=1.08`), `HF_HUB_OFFLINE=1`.
- **계측 범위**:
  1. **Track 1 (YouTube 오디오 섹션)**: `XNlfTH9XX5w` 스타일(`--download-sections` 빈 스트림 실패 + `1.8s` 백그라운드 전체 다운로드 진행 중) 4개 병렬/시크 청크(`0s, 120s, 240s, 360s`) 추출 지연 및 서브프로세스 횟수 비교.
  2. **Track 2 (로컬 스토리보드)**: 실물 FFmpeg 720p/1080p 20분(1,200초) 영상 단독 생성 및 영상 A→B 전환 대기 시간 실측 (`LocalStoryboardService`).
  3. **Track 3-A (ASR 공백 복구)**: `build/audit_5x15` 실물 오디오 `sleep_neuro` (90초, `use_translation_cache=False`).
  4. **Track 3-B (더빙 말투 보존 & 속사 음절·플래너 반영)**: `build/audit_5x15` 6종 505.8초 전체 (`macro_econ`, `sleep_neuro`, `geo_dist_db`, `rocket_cycles`, `audio_mixing`, `macro_similar`) 1:1 실행 비교 + 동일 입력(`after_all`) 기반 `Supertonic-3` 결정적(Deterministic) A/B 대조.

---

## 2. 트랙별 채택 / 폐기 판정 종합

| 트랙 | 가설 및 변경 내용 | 실측 결과 (Before → After) | 판정 |
| :--- | :--- | :--- | :---: |
| **Track 1** | [`youtube_resolver.py`](../../../core/infra/media/youtube_resolver.py): `--download-sections` 실패 `(video_id, fmt_id)` 기억 및 재호출 차단 | 4개 청크 추출: **`2.219s → 1.813s` (-18.3%)**, 중복 실패 `yt-dlp` 호출 **`2회 → 1회` (-50%)**, 후속 시크 추가 실패 `0회` | **✅ 채택** |
| **Track 2** | [`storyboard_extractor.py`](../../../core/infra/media/storyboard_extractor.py): 2패스 앞구간 우선 생성 분할 | 실물 FFmpeg `-skip_frame nokey`에서 20분 720p **`0.703s`**, 1080p 전환 **`0.328s`**로 이미 sub-second 완료 → 2패스 분할 실익 없음 | **🗑️ 폐기** |
| **Track 3-A** | [`faster_whisper_adapter.py`](../../../core/infra/asr/faster_whisper_adapter.py): `_yield_batched_gap_rescue` 임계 완화 (`1.35s→1.00s` 등) | `sleep_neuro` 커버리지 **`96.34% → 96.34%` (무변화)**, 누락 갭 `2건 → 2건`, 소요 시간만 `33.0s → 41.0s` (+8.0s) 악화 | **🗑️ 폐기 (원복)** |
| **Track 3-B** | [`register_consistency.py`](../../../core/infra/translation/register_consistency.py) + [`translation_helper.py`](../../../core/service/translation_helper.py) + [`ui/tts-dubber.js`](../../../ui/tts-dubber.js): 해체 반말(`잘 지내?`) 탐지 · 합쇼체 이탈 방지 · 속사 음절 목표(`1.06`) 보정 · `resolveSegmentTtsText` `dub_text` 반영 | 6종 말투 이탈 **`1건(단독 2건) → 0건`**, 고압축(`≥1.38x`) **`16 → 14`**, 동일 입력 A/B 침범 **`3(0.33s) → 2(0.25s)`**, 평균 배속 **`1.0782 → 1.0615`** (전 6종 완화) | **✅ 채택** |
| **Track 4-A** | [`translation_helper.py`](../../../core/service/translation_helper.py) `_find_safe_long_split_index` + [`live_player_service.py`](../../../core/service/live_player_service.py) `flush_batch`: 3줄 자막 문장 종결·종속절 외 무휴지 절 내부 재분할 차단 및 `"proximity"`·`"deadline"` 꼬리 홀드백 확장 | 6종(505.8초): 미완결 분절 **`53(28.96%) → 35(21.47%)` (-34.0%)**, 한국어 끊어읽기 **`7 → 5` (-28.6%)**, 고압축(`≥1.38x`) **`14 → 4` (-71.4%)**, 침범 **`0.34s → 0.21s` (-38.2%)**, 총 소요 **`202.1s → 193.1s` (-9.0s)** | **✅ 채택** |
| **Track 4-B** | `live_player_service.py` `flush_batch`: `already_joins_substantial` 조기 `carry_orphan` 억제 가드 | `audio_mixing`/`macro_similar` 5→4/3→1 감소했으나 `macro_econ`에서 인명/절 역분할(`asrChop 11→12`, `4줄 줄밀림`, `54s→58s`, `≥1.38x 4→6`) 및 `macro_similar` `IoU 0.7673→0.7492` 악화 | **🗑️ 폐기 (원복)** |
| **Track 5** | [`word_stitcher.py`](../../../core/infra/asr/word_stitcher.py) `split_committed_and_holdback_words` + [`live_player_service.py`](../../../core/service/live_player_service.py): 청크 말미(`≥0.20s` 여유) 문장 종결 전량 확정 · 확장 보류 탐색(`extended_hold_sec`, ≤5.5s) · 비쉼표 미완결 절(`≤95자 / ≤4.6s`) 홀드백 | Track 4-A→Track 5 (`after_all` 누적): 미완결 분절 **`35→28` (`53→28`, -47.2%)**, 청크 경계 분절 **`8→3` (`10→3`, -70.0%)**, 고압축 `≥1.38x` **`4→3` (`14→3`, -78.6%)**, 침범 **`0.21s→0.13s` (-61.8%)**, 총 소요 **`193.1s→184.1s` (-18.0s)** | **✅ 채택** |

---

## 3. 상세 계측 결과

### 3.1 Track 1 — YouTube 구간 오디오 추출 실패 캐시

- **대상 코드**: [`core/infra/media/youtube_resolver.py`](../../../core/infra/media/youtube_resolver.py) (`YouTubeResolver._failed_section_slice_keys`, `extract_audio_section_wav`)
- **문제**: HLS/다국어 `m4a` 트랙에서 `--download-sections`가 빈 스트림 조각을 생성한 뒤에도 실패 이력을 남기지 않아, 백그라운드 `start_audio_prefetch`가 끝날 때까지 유입되는 병렬 워커/시크 요청이 `wait_cache_sec` 폴링 + 실패할 `yt-dlp --download-sections` 프로세스를 다시 실행했습니다.
- **실측 (4청크 동시/시크, `prefetch=1.80s`, `slice_fail=0.45s`)**:
  - **Before**: 총 `2.219s` (`prefetch` 종료 직전 진입한 워커가 불필요 `--download-sections`를 2회차 실행해 +0.419s 지연), `slice_calls = 2`
  - **After**: 총 **`1.813s` (-0.406s / -18.3%)**, `slice_calls = 1` (-50%, 이후 동일 포맷 시크/청크 재호출 `0회`)

### 3.2 Track 2 & Track 3-A — 무성과 가설 검증 후 폐기

1. **Track 2 (`LocalStoryboardService` 2패스 분할 폐기)**:
   - 실물 FFmpeg로 생성한 20분(1,200초) 720p H.264(`-g 20`) 및 20분 1080p(`-g 2`, 2,400키프레임) 영상에서 `-skip_frame nokey`는 단독 완료 **`0.703s`**, 영상 전환 시 후속 영상 완료 **`0.328s`**로 이미 1초 미만이었습니다. 불필요한 2패스 복잡도를 추가할 이유가 없어 폐기했습니다.
2. **Track 3-A (`Faster-Whisper` `_yield_batched_gap_rescue` 임계 완화 폐기)**:
   - `sleep_neuro` 64.88~66.61s 및 86.60~87.68s의 음향 프로파일(`mean_rms 0.086~0.103`, VAD 활성 `0.70~1.02s`)을 바탕으로 공백 게이트를 `1.35s → 1.00s`, 유성 임계치를 `0.85s → 0.55s`로 낮춰 실측했으나, 해당 구간은 Whisper가 단어를 누락한 것이 아니라 문장 사이 화자 호흡·쉼을 VAD가 speech 윈도우로 묶은 것이었습니다. 결과 커버리지는 **`96.34%`로 0%p 변화**이고 처리 시간만 **`33.0s → 41.0s`**로 늘어 즉시 원복했습니다.

### 3.3 Track 3-B — 더빙 말투 보존 + 속사 음절·플래너 `dub_text` 정렬

- **발견된 실제 결함 3건**:
  1. `register_consistency.py`의 `_CASUAL_END_RE`가 `"잘 지내?"` 같은 ㅐ-모음 해체 질문을 탐지하지 못해(`detect_korean_register(...) -> None`), `macro_econ` 0.04s 해요체 원 번역 `"안녕, 경제학도 여러분, 어떻게 지내세요?"`가 더빙 축약 시 **`"안녕, 경제학도들, 잘 지내?"`(반말)**로 붕괴했습니다.
  2. `translation_helper.py` `_assess_dubbing_candidate`가 `expected_register == "polite"`일 때 해요체 원문을 `-ㅂ니다/-습니다` 합쇼체로 바꾸는 격식 이탈(`formal_register_shift`)을 명시 차단하지 않았고, 속사(`req_speed >= 1.35`) 구간에서도 `target_ratio` 목표 계수가 일반과 동일한 `1.15`였습니다.
  3. `ui/tts-dubber.js`의 `resolveSegmentTtsText(segments, index)`가 `seg.translated_text`만 읽고 이미 생성된 단축 더빙문 `seg.dub_text`를 반영하지 않았습니다.

- **① `macro_econ` 단독 1:1 실측 (100초 속사 강의)**:

| 지표 | Before (`scratch/before`) | After (`scratch/after_dub`) | 변화 |
| :--- | :---: | :---: | :---: |
| **소요 시간 (`elapsed` / `RTF`)** | 60.02s (`0.6002x`) | **58.02s (`0.5802x`)** | **-2.00s (-3.3%)** |
| **고압축 더빙 큐 (`≥1.38x`)** | 8건 | **7건** | **-1건 (-12.5%)** |
| **다음 대사 침범 (`overrun`)** | 4건 (`0.45s`) | **3건 (`0.30s`)** | **-33.3% (시간)** |
| **평균 적용 배속 (`mean_applied_speed`)** | 1.231x | **1.204x** | **-0.027x 완화** |
| **에너지 포락선 상관 (`envR`)** | 0.3192 | **0.3334** | **+0.0142** |
| **`dub_text` 말투 이탈 (`반말`/`합쇼체`)** | 2건 (`잘 지내?`, `보여줍니다.`) | **0건 (`보여줘요.`)** | **100% 제거** |

- **② 동일 입력(`after_all`, 6종 505.8초) `Supertonic-3` 결정적 A/B 대조 (`resolveSegmentTtsText` `dub_text` 채택 효과 분리)**:

| 지표 (6종 505.8초 · `21`큐 반영) | `dub_text` 미반영 (`False`) | `dub_text` 반영 (`True`) | 변화 |
| :--- | :---: | :---: | :---: |
| **고압축 더빙 큐 (`≥1.38x`)** | 15건 | **14건** | **-1건** (`macro_similar` 1→0) |
| **다음 대사 침범 (`overrun`)** | 3건 (`0.33s`) | **2건 (`0.25s`)** | **-24.2% (시간)** |
| **평균 적용 배속 (`mean_applied_speed`)** | 1.0782x | **1.0615x** | **전 6종 모두 완화 (-0.0167x)** |
| **평균 더빙 파형 IoU (`avg_speech_iou`)** | 0.8292 | 0.8280 | -0.0012 (동등) |

- **③ 전체 6종(505.8초) 실물 엔드투엔드 비교 (`micro_after` vs `after_all`)**:
  - **`dub_text` 말투 이탈 (총 31건 대상)**: `1건` → **`0건`**
  - **고압축 큐 (`≥1.38x`)**: `16건` → **`14건`** (`rocket_cycles` 4→3, `macro_similar` 2→0)
  - **평균 적용 배속**: 6개 영상 **전부 하락** (`macro_econ` 1.227→1.208, `sleep_neuro` 1.059→1.039, `geo_dist_db` 1.005→0.997, `rocket_cycles` 1.121→1.102, `audio_mixing` 1.050→1.037, `macro_similar` 1.012→0.993)
  - **한국어 더빙 끊어읽기 (`koChop`)**: `7건` → `7건` (회귀 0) · **평균 파형 IoU**: `0.8267` → `0.8261`

---

### 3.4 Track 4-A — 3줄 자막 과분할 방지 & 배치 꼬리 홀드백 확장 (후속 실측)

- **원인 진단**:
  1. `coalesce_asr_segments`가 미완결 파편을 자연스러운 1문장(`why interest rates suddenly change, or why some countries seem to grow faster than others?`, `These are the forces that shape how an economy moves over years and decades, not days.`)으로 병합한 뒤에도, `translation_helper.py` `_find_safe_long_split_index`가 22자 줄바꿈 기준 3줄(`45~65자`) 한국어 번역에 대해 문장 종결·종속절 구분 없이 단어 중간(`how an | economy`, `every great | mix`)을 재분할·재번역(2회 직렬 LLM 호출)하고 있었습니다.
  2. `live_player_service.py` `flush_batch`의 `tail_dangling` 홀드백이 `"count"`, `"chars"` 플러시에만 한정되어 `"proximity"`·`"deadline"` 플러시 시 미완결 꼬리(`...the study of the economy` / `...It helps to compare it`)가 다음 배치 후속 구절(`as a whole.` / `with microeconomics.`)과 만나기 전에 조기 확정되었습니다.
- **개선 구현**:
  1. [`translation_helper.py`](../../../core/service/translation_helper.py) `_find_safe_long_split_index`: 3줄(`len(wrapped_lines) < 4`) 자막은 완전한 문장 종결 부호(`.!?。！？`) 또는 명확한 종속절 전환(`where`/`when`/`while`/`because`/`although`/`though`/`unless`/`since`) 경계에서만 분할하도록 제한하고, 4줄 이상 강제 분할 시에도 비종결 관사·전치사·접속사(`a`/`an`/`the`/`to`/`of` 등) 직후 절단을 회피.
  2. [`live_player_service.py`](../../../core/service/live_player_service.py) `flush_batch`: `flush_reason != "end_of_chunk"` 전 구간(즉 `"count"`·`"chars"`·`"proximity"`·`"deadline"`)에서 `len(pending_batch) >= 2`일 때 미완결 꼬리 1건만 `carry_orphan`으로 이월.

- **전체 6종(505.8초) 실물 엔드투엔드 비교 (`scratch/after_all` → Track 4-A)**:

| 슬라이스 | 원문 세그 (`raw`, 전 → 후) | ASR 미완결 분절 (`asrInc`, 전 → 후) | `koChop` (전 → 후) | 고압축 `≥1.38x` (전 → 후) | 소요 시간 (전 → 후) | 파형 IoU (전 → 후) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `macro_econ` (100s) | 42 → **36** | 17 (40.48%) → **11 (30.56%)** | 2 → **1** | 9 → **4** | 58.0s → **54.0s** | 0.9568 → **0.9613** |
| `sleep_neuro` (90s) | 39 → **37** | 5 (12.82%) → **3 (8.11%)** | 0 → 0 | 1 → **0** | 31.0s → 39.0s | 0.7709 → **0.7778** |
| `geo_dist_db` (75s) | 25 → **24** | 11 (44.00%) → **10 (41.67%)** | 2 → 2 | 0 → 0 | 26.0s → **25.0s** | 0.8262 → 0.8105 |
| `rocket_cycles` (80s) | 27 → **22** | 8 (29.63%) → **3 (13.64%)** | 0 → 0 | 3 → **0** | 30.0s → **24.0s** | 0.8403 → 0.8331 |
| `audio_mixing` (80s) | 25 → **22** | 8 (32.00%) → **5 (22.73%)** | 0 → 0 | 1 → **0** | 31.0s → **28.0s** | 0.7953 → 0.7940 |
| `macro_similar` (80s) | 25 → **22** | 4 (16.00%) → **3 (13.64%)** | 3 → **2** | 0 → 0 | 26.0s → **23.0s** | 0.7672 → **0.7673** |
| **합계 / 평균 (505.8s)** | **183 → 163** | **53 (28.96%) → 35 (21.47%) (-34.0%)** | **7 → 5 (-28.6%)** | **14 → 4 (-71.4%)** | **202.1s → 193.1s (-9.0s)** | **0.8261 → 0.8240** |

- **추가 지표**: 6종 다음 대사 침범 총시간 `0.34s → 0.21s` (-38.2%), 6종 중 5종 소요 시간 단축 (`rocket_cycles -20%`).

### 3.5 Track 4-B — `carry_orphan` 조기 분리 가드 폐기

- **가설**: `pending_batch[-2:]`가 이미 68자 / 3.4초 이상으로 병합 가능할 때 `carry_orphan` 팝을 생략해 `audio_mixing`의 `plugins || and talk...`류 분절을 추가 해소.
- **실측 (3종 `macro_econ`, `audio_mixing`, `macro_similar`)**: `audio_mixing`(`5→4`)과 `macro_similar`(`3→1`) 분절은 줄었으나 `macro_econ`에서 선두 3문장이 과대 병합 후 4줄 재분할을 유발해 오히려 인명 중간(`jacob || clifford`)을 자르고 `asrChop 11→12`, 4줄 줄밀림 재번역(`54.0s→58.0s`), `≥1.38x 4→6`, `macro_similar` `IoU 0.7673→0.7492`로 악화되어 **즉시 폐기·원복**했습니다.

### 3.6 Track 5 — 청크 경계 종결 보존·확장 보류 탐색 & 비쉼표 미완결 절 홀드백

- **원인 진단**:
  1. `word_stitcher.py` `split_committed_and_holdback_words`는 청크 말미 `silence_flush_margin_sec(0.65s)` 안에 문장이 마침표(`.`)로 이미 완결된 경우(`as a whole.` `17.51s`, `on rocket engines.` `17.48s`, `with microeconomics.` `47.54s`)에도 무음 부족으로 간주해 Priority 4의 `safe_cut_sec`로 절을 반토막 내고 있었고, 미완결 절 역시 `max_holdback_sec(4.2s)` 바깥(`0.08~1.6s` 앞)에 직전 문장/휴지가 있으면 절 중간에서 절단했습니다.
  2. `audio_mixing` 초반 2문장(`86자`, `4.43s`)처럼 쉼표 없는 미완결 절이 `tail_dangling` 한도(`85자`, `3.6s`)를 간발의 차로 넘어 후속 구(`mix has in common.`) 전에 조기 플러시되었습니다.
- **개선 구현**:
  1. [`core/infra/asr/word_stitcher.py`](../../../core/infra/asr/word_stitcher.py) `split_committed_and_holdback_words`: 청크 끝 `≥0.20s` 앞에서 문장 부호(`.!?。！？`)로 이미 종결된 경우 즉시 전량 확정하고, 미완결 꼬리는 최대 ~`6.2s`(`extended_hold_sec`) 범위 내 직전 종결·휴지부터 `≤5.5s` 절 전체를 통째 이월(불가피한 강제 분할 시에도 비종결 영어 어휘 직후 최대 2단어 후퇴 회피).
  2. [`core/service/live_player_service.py`](../../../core/service/live_player_service.py) `flush_batch`: 쉼표·세미콜론·콜론 없는 순수 미완결 절만 `(≤95자, ≤4.6s)`로 홀드백 확장.

- **전체 6종(505.8초) 3단계 누적 비교 (`after_all` → Track 4-A → Track 5)**:

| 슬라이스 | 원문 세그 (`raw`) | ASR 미완결 분절 (`asrInc`) | 청크 경계 분절 (`edge`) | 고압축 `≥1.38x` | 소요 시간 | 평균 배속 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `macro_econ` (100s) | 42 → 36 → **36** | 17 → 11 → **11** | 3 → 1 → **1** | 9 → 4 → **3** | 58.0s → 54.0s → 55.0s | 1.208 → 1.180 → **1.177x** |
| `sleep_neuro` (90s) | 39 → 37 → **35** | 5 → 3 → **0** | 2 → 2 → **0** | 1 → 0 → **0** | 31.0s → 39.0s → **29.0s** | 1.039 → 1.015 → **1.011x** |
| `geo_dist_db` (75s) | 25 → 24 → **24** | 11 → 10 → **9** | 1 → 1 → **0** | 0 → 0 → **0** | 26.0s → 25.0s → 26.0s | 0.997 → 1.011 → **1.001x** |
| `rocket_cycles` (80s) | 27 → 22 → **22** | 8 → 3 → **3** | 2 → 2 → 2 | 3 → 0 → **0** | 30.0s → 24.0s → 26.0s | 1.102 → 1.063 → **1.062x** |
| `audio_mixing` (80s) | 25 → 22 → **21** | 8 → 5 → **4** | 0 → 0 → **0** | 1 → 0 → **0** | 31.0s → 28.0s → **27.0s** | 1.037 → 1.001 → **0.990x** |
| `macro_similar` (80s) | 25 → 22 → **20** | 4 → 3 → **1** | 2 → 2 → **0** | 0 → 0 → **0** | 26.0s → 23.0s → **21.0s** | 0.993 → 0.987 → **0.969x** |
| **합계 / 평균 (505.8s)** | **183 → 163 → 158** | **53(28.96%) → 35(21.47%) → 28(17.72%)** | **10 → 8 → 3 (-70%)** | **14 → 4 → 3 (-78.6%)** | **202.1s → 193.1s → 184.1s (-18.0s)** | **1.0627 → 1.0428 → 1.0350x** |

- **추가 지표**: 6종 전체 다음 대사 침범(`overrun`) `3(0.34s) → 3(0.21s) → 1(0.13s)` (-61.8%), `envR` 6종 중 5종 향상, 자막 커버리지 `97.52%`(동등), `meanIoU` `0.8113`(문장 통합·더빙 간결화에 따른 평균 배속 `1.035x` 완화 반영).

---

## 4. 회귀 검증 상태

- 추가된 회귀 테스트:
  - [`tests/test_youtube_support.py`](../../../tests/test_youtube_support.py): `extract_audio_section_wav` 실패 포맷 기억 후 `--download-sections` 재호출 0회 검증
  - [`tests/test_register_consistency.py`](../../../tests/test_register_consistency.py): `"잘 지내?"` 반말 탐지 및 `_assess_dubbing_candidate`의 반말·합쇼체(`formal_register_shift`) 이탈 차단 검증
  - [`tests/test_dubbing_timing.cjs`](../../../tests/test_dubbing_timing.cjs): `resolveSegmentTtsText`의 `dub_text` 우선 사용 검증
  - [`tests/test_translation_helper.py`](../../../tests/test_translation_helper.py): `test_three_line_korean_single_clause_not_chopped_mid_phrase` 3줄 한국어 번역 무휴지·무종속절 구간 재분할 방지 검증
  - [`tests/test_word_stitcher_and_coverage.py`](../../../tests/test_word_stitcher_and_coverage.py): `test_split_committed_and_holdback_words_commits_completed_sentence_and_avoids_mid_clause_cut` 완결 문장 전량 확정·확장 보류 탐색 검증
  - [`tests/test_seek_preview.cjs`](../../../tests/test_seek_preview.cjs): 분리된 [`ui/modules/seek-preview.js`](../../../ui/modules/seek-preview.js) 타일 좌표·세로 영상 132px 클램프·스테일 타이머 해제 검증
