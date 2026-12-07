# 품질 · 성능 최적화 전후 실측 보고서 (2026-12-07)

> **요약**: 4가지 개선 가설을 실제 오프라인·GPU·FFmpeg·Supertonic-3 환경에서 계측하고, **실측 성과가 확인된 2개 트랙(YouTube 오디오 섹션 실패 캐시, 더빙 말투·속사 음절·플래너 정렬)만 채택**했으며, **무성과·실익 미미가 판명된 2개 가설(로컬 스토리보드 2패스 분할, Faster-Whisper 유성 공백 임계 완화)은 즉시 폐기·원복**했습니다.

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

## 4. 회귀 검증 상태

- 추가된 회귀 테스트:
  - [`tests/test_youtube_support.py`](../../../tests/test_youtube_support.py): `extract_audio_section_wav` 실패 포맷 기억 후 `--download-sections` 재호출 0회 검증
  - [`tests/test_register_consistency.py`](../../../tests/test_register_consistency.py): `"잘 지내?"` 반말 탐지 및 `_assess_dubbing_candidate`의 반말·합쇼체(`formal_register_shift`) 이탈 차단 검증
  - [`tests/test_dubbing_timing.cjs`](../../../tests/test_dubbing_timing.cjs): `resolveSegmentTtsText`의 `dub_text` 우선 사용 검증
