# SnapPlayer V0 (계측 재검증·2×2 E2E) 및 P4-A (일본어 ASR 원인 진단) 완료 보고서

- **작성 일시**: 2026-11-25 12:42 KST
- **검증 대상 코드 기준 커밋**: `df4f20a` (본 코드 로직 변경 없음, `enable_isochronous_dubbing=False`, `enable_adaptive_degradation=False`, `enable_closed_loop_dubbing=False` 유지)
- **범위 준수**: P3.1 / P4-B / P4-C 제품 기능 구현은 착수하지 않았으며, V0 진단 드라이버·러너 및 P4-A 진단 스크립트만 추가·실행했습니다.

---

## 1. 실행 환경 및 검증 대상 커밋

- **하드웨어**: NVIDIA GeForce RTX 4080 (16,376 MiB VRAM), Windows
- **모델 / 파이프라인**:
  - ASR: `faster_whisper` (`accurate_v3` / `Systran/faster-whisper-large-v3`, `cuda`, `float16`), `FireRedVAD ONNX` (무VRAM CPU)
  - 번역: `llm_local` (`IndexTeam/Index-Translate-9B-GGUF`)
  - TTS: `supertonic` (`voice_id="auto"`, `speed=1.08`, `lang="ko"`, `enable_isochronous_dubbing=False`)
  - 세션 옵션: `lookahead_3m` (`lookahead_sec=180.0`, `first_chunk_sec=18.0`, `chunk_sec=30.0`), `use_translation_cache=False`, `use_saved_state=False`, `prefer_existing_subtitles=False`, `enable_speaker_diarization=True` (`gender_fixed`), `preferred_register="auto"`
- **실행된 Run 총괄**:
  - **V0 Smoke (Lifecycle 4구간 검증)**: `XeSu9fBJ2sI` (`D_ON_ON`, `--lifecycle-probe`, `MAX_PLAY_SEC=65.0s`) — **1회 완료** ([smoke_summary.json](smoke_summary.json))
  - **V0 2×2 Matrix**: `XeSu9fBJ2sI` 대상 `Round 1 (A, B, C, D)` + `Round 2 (D, C)` — **총 6회 완료** ([matrix_summary.json](matrix_summary.json))
    - ※ 사용자 요청에 따라 장시간 배치(#7 `B_ON_OFF rep=2` 진행 중)를 중단하고 현재까지 완료된 6회 + Smoke 1회 기준으로 정리했습니다. `XeSu9fBJ2sI Round 3`, 다화자 영어 `Y681hXWwhQY`, 일본어 `3qJXDMMXUpI`의 2×2 매트릭스는 시간 제약으로 미실행(Section 15 참조).
  - **P4-A 일본어 ASR 진단**: `3qJXDMMXUpI` 단계별 스냅샷·음향 프로브 + 일본어 3편(`3qJXDMMXUpI`, `GZRCpEGmhS0`, `YNEe6ld_vnk`) 오류 빈도 분석 완료 ([p4a_diagnosis.json](p4a_diagnosis.json))

---

## 2. 2×2 독립 실험 결과표 (`XeSu9fBJ2sI`, `0 → 65.0s` 재생 구간)

유효 배속 상한 확인: [tts_dubbing_service.py](../../../core/service/tts_dubbing_service.py#L453-L478) 실코드 기준으로 `enable_isochronous_dubbing=False`일 때 WSOLA 등시성 스트레치(`1.42x`) 대신 `Supertonic` 네이티브 배속 상한 `max_eff_speed = 1.58x`가 슬롯 맞춤에 적용됩니다.

| Run | Phase 2 | Phase 3 | TTFS (s) | 첫 더빙 준비 (s) | LLM p50 / p95 (ms) | TTS p50 / p95 (ms) | 평균 버퍼 (s) | `>=1.35x` / `>1.58x` 비율 | 폐루프 시도/채택 | 적응 상태 체류 (s) | Peak VRAM / RAM / avg CPU |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- | :---: |
| `A_OFF_OFF r1` | OFF | OFF | `8.843` | `9.580` | `1460.6 / 7441.2` | `805.1 / 3040.2` | `15.80` | `0.0% / 0.0%` | `0 / 0` | `NORMAL: 77.06` | `7594 MB / 11600 MB / 379.6%` |
| `B_ON_OFF r1` | ON | OFF | `9.749` | `10.521` | `1392.1 / 8976.5` | `822.5 / 2527.9` | `15.32` | `3.12% / 3.12%` | `0 / 0` | `NOR 10.4 / EMG 29.5 / CRT 14.2 / CAU 23.8` | `7713 MB / 10661 MB / 388.0%` |
| `C_OFF_ON r1` | OFF | ON | `8.251` | `8.986` | `1386.6 / 10779.0` | `795.6 / 3248.2` | `15.96` | `0.0% / 0.0%` | `0 / 0` | `NORMAL: 76.38` | `7903 MB / 11002 MB / 381.5%` |
| `C_OFF_ON r2` | OFF | ON | `7.989` | `8.698` | `1460.3 / 7165.7` | `794.7 / 2508.5` | `15.49` | `3.12% / 3.12%` | `0 / 0` | `NORMAL: 76.08` | `7687 MB / 11273 MB / 374.4%` |
| `D_ON_ON r1` | ON | ON | `8.039` | `8.748` | `1390.1 / 7961.7` | `832.1 / 2666.0` | `15.86` | `3.12% / 3.12%` | `0 / 0` | `NOR 8.2 / EMG 22.0 / CRT 46.0` | `7767 MB / 10658 MB / 394.1%` |
| `D_ON_ON r2` | ON | ON | `7.987` | `8.740` | `1393.6 / 8156.1` | `791.3 / 2342.8` | `15.69` | `3.12% / 3.12%` | `0 / 0` | `NOR 8.2 / EMG 22.0 / CRT 45.9` | `7830 MB / 10257 MB / 377.4%` |

- **오디오 재생 계측 (`audioPlaybackQuality`)**:

| Run | 재생 이벤트 수 | 드라이버 `sampleUnderrun` 횟수 (누적 초) | 조기 중단 (`earlyCut`) | 동시 중첩 (`overlap`) | 보정 후 슬롯 초과 건수 (`adjusted > 1.03*slot`) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `A_OFF_OFF r1` | `21` | `11 (4.226s)` | `0` | `0` | `3` |
| `B_ON_OFF r1` | `22` | `12 (4.710s)` | `0` | `0` | `4` |
| `C_OFF_ON r1` | `21` | `11 (4.039s)` | `0` | `0` | `2` |
| `C_OFF_ON r2` | `21` | `11 (4.887s)` | `0` | `0` | `3` |
| `D_ON_ON r1` | `22` | `9 (4.805s)` | `0` | `0` | `3` |
| `D_ON_ON r2` | `22` | `13 (5.003s)` | `0` | `0` | `5` |
| `Smoke D r0` (PAUSED+SEEK 포함) | `20` | `9 (3.494s)` | `3` (`SEEK` 시 의도적 중단) | `0` | `5` |

---

## 3. Phase 2 단독 기여도 (`B_ON_OFF` vs `A_OFF_OFF`)

- **상태 전이 동작**: `B_ON_OFF`는 초반 첫 세그먼트 대기·전환 구간에서 `NORMAL (10.41s) → EMERGENCY (29.52s) → CRITICAL (14.20s) → CAUTION (23.77s)`로 전이하며 저위험 리플렉션 보류를 실제 가동했습니다.
- **성능 변화**:
  - `llmP50Ms`: `1460.6ms → 1392.1ms` (`-68.5ms`)로 중앙값은 소폭 개선됐으나, `ttfsSec`(`8.843s → 9.749s`), `llmP95Ms`(`7441.2 → 8976.5ms`), `avgTtsBufferSec`(`15.80 → 15.32s`)는 단일 반복(`r1`) 편차 범위 내에서 오히려 약간 느리게 나타났습니다.
  - 반면 **`B` / `D`에서 초반 `[4.94-10.86]` 문장이 2개로 분절(`4.94-7.02` + `7.02-10.86`)**되면서 `2.08s` 짧은 슬롯(`1.958x ~ 2.316x`)이 생겨 `over135Ratio`가 `0% → 3.12%`로 증가했습니다(ASR 청크 내 발화 분절 변동 + `first_chunk` 경합 영향).
- **판정**: 65초 단구간에서는 `B`가 `A`보다 일관되게 빠르다는 확정적 단독 우위가 아직 재현되지 않았습니다(표본 1회 한계). 다만 `EMERGENCY → CRITICAL → CAUTION` 복구 사다리는 안정적으로 동작했고 RAM 사용량(`11,600 MB → 10,661 MB`)이나 TTS buffer 고갈 악화는 없었습니다.

---

## 4. Phase 3 단독 기여도 (`C_OFF_ON` vs `A_OFF_OFF`)

- **실측 결과**: `C_OFF_ON r1`, `r2` 모두 `MAX_PLAY_SEC=65.0s` 창 안에서는 **`condenseAttempts = 0`** 이었습니다.
- **원인 정밀 추적**:
  - `C_OFF_ON r1`에는 `>=1.35x` 발화가 `0`건이었으며, `C_OFF_ON r2`에서는 `segStart=4.94s` 문장 1건(`2.229x`, `raw=4.637s`, `slot=2.08s`)이 있었으나 요청 시점 영상 시각이 `vidAtReq=6.036s`로 **이미 재생 시점을 넘어(`slack = -1.096s < 1.2s`) 마감 가드에 의해 의도대로 스킵**됐습니다.
  - 반면 이전 `90s` E2E([closed-loop-e2e-2026-11-25/report.md](../closed-loop-e2e-2026-11-25/report.md))에서 폐루프가 2건 발동했던 `82.56s`, `87.71s` 시점은 이번 `65s` 컷오프 이후 구간에 해당해 이번 매트릭스에는 포함되지 않았습니다.
- **판정**: `C_OFF_ON` 단독 실행에서 **마감 임박 구간 보호(`slack < 1.2s` 스킵) 및 비간섭 오버헤드 제로(`ttfs 8.25s/7.99s`로 오히려 빠른 편, `overlap=0`, `earlyCut=0`)** 는 확인됐으나, 65s 제한으로 인해 Phase 3 단독 축약 이득 자체는 이번 매트릭스에서 측정하지 못했습니다.

---

## 5. 두 기능 동시 활성화 시 상호작용 (`D_ON_ON` vs `A / B / C`)

- `D_ON_ON r1/r2`에서 `ttfsSec`는 `8.039s / 7.987s`, `firstDubReadySec`는 `8.748s / 8.740s`로 가장 일관되게 빨랐으며(`llmP50Ms`: `1390.1 / 1393.6ms`, `ttsP95Ms`: `2666.0 / 2342.8ms`), RAM 피크도 `10,658 MB / 10,257 MB`로 안정적이었습니다.
- 다만 `D r1/r2`에서도 `4.94s` 초기 문장의 분절(`slot=2.08s`, `slack=-1.178s / -0.866s`) 때문에 Phase 3 폐루프는 개입하지 않았으므로(`condense=0`), Phase 2+3의 실질적 상호작용(`Phase 2 EMERGENCY 중 /api/tts/condense-dub 동시 호출 시 GPU 경합`)은 `90~120s` 이상 장기 실행에서 추가 검증이 필요합니다.

---

## 6. 번역 및 더빙 품질 회귀 여부

`A_r1`, `B_r1`, `C_r1`, `D_r1`의 전체 세그먼트를 비교한 결과:
1. **저위험 Reflection 보류(`B`, `D`) 회귀 여부**:
   - **수치·단위**: `"over the past20 years"` (`지난 20년간`), `"one third"` (`3분의 1`) — 전 실험군 100% 보존.
   - **부정·한정(`not`, `at least`)**: `[0.16] "Do not hit the like button or the dislike button, at least not yet."` → 4개 실험군 모두 `"좋아요 버튼이나 싫어요 버튼은 아직은 누르지 마세요."`로 부정과 유보 의미 보존.
   - **핵심 수식어(`specific`)**: `[95.91] "what specific question is asked of her"` → 4개 실험군 모두 `"어떤 구체적인 질문을 하느냐에 따라"`로 `specific` 누락 없음(폐루프 미개입 시 원본 번역에 포함됨 확인).
   - **특이 관찰 (`[188.04] "where heads only occurred in one."`)**: `A_r1` (`"동일한 확률을 부여해야 해요."`), `B_r1`/`C_r1` (`"같은 확률을 부여해야 해요."`)에서는 직전 세그먼트와 절 병합·투영(`clause_projection`) 영향으로 `only` 의미가 앞뒤 세그먼트에 흡수된 반면, `D_r1`에서는 `"앞면이 나온 건 단 한 번뿐이니까요."`로 정확히 번역됐습니다. 즉 Phase 2 보류로 인한 열화는 관찰되지 않았으나, `clause_projection` 병합 경계 편차가 존재합니다.
   - **고유명사 음차 편차**: `"Sleeping Beauty"`가 `A`/`C`에서는 `"슬리핑 뷰티"`, `B`/`D`에서는 `"잠자는 미녀"`로 번역됨(저위험 리플렉션 보류 여부에 따른 자연스러운 표현 차이).
2. **Phase 3 축약 품질 회귀**: 이번 V0 65s 6개 Run에서는 `condense=0`이었으며, 기존 90s E2E 사례 2에서 관찰된 `"구체적인"`(`specific`) 삭제 한계는 `P3.1-A`에서 수식어 보존 규칙으로 해결해야 할 핵심 과제로 남습니다.

---

## 7. 반복 실행별 성능 편차 (`C_OFF_ON r1/r2`, `D_ON_ON r1/r2`)

| 조합 | `ttfsSec` 편차 | `llmP95Ms` 편차 | `ttsP95Ms` 편차 | `avgTtsBufferSec` 편차 | 세그먼트 수 | 비고 |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `C_OFF_ON` (`r1` vs `r2`) | `8.251s` vs `7.989s` (`0.26s`) | `10779.0` vs `7165.7ms` (`3.61s`) | `3248.2` vs `2508.5ms` | `15.96s` vs `15.49s` | `80` vs `79` | `r1` 대비 `r2`에서 `4.94s` 분절 여부 차이 |
| `D_ON_ON` (`r1` vs `r2`) | `8.039s` vs `7.987s` (`0.05s`) | `7961.7` vs `8156.1ms` (`0.19s`) | `2666.0` vs `2342.8ms` | `15.86s` vs `15.69s` | `81` vs `79` | `NOR 8.2s / EMG 22.0s / CRT 46.0s` 전이 타이밍까지 거의 동일 |

- `D_ON_ON`은 상태 체류 시간(`8.25/21.96/46.03s` vs `8.22/21.96/45.97s`)과 `TTFS`(`8.04s` vs `7.99s`)가 0.1초 이내로 매우 일관되게 재현됐습니다.

---

## 8. 계측 데이터의 정확성 및 누락 여부

1. **스키마 및 Lifecycle 검증 결과 (`smoke_summary.json`)**:
   - `schemaErrors = []` — 23개 필수 텔레메트리 키(`generation_id`, `adaptive_state`, `asr_buffer_sec`, `translation_buffer_sec`, `tts_buffer_sec`, `tts_t_empty_sec`, `asr_ms`, `translate_ms`, `queue_wait_ms` 등) 누락 **0건**.
   - **4대 Lifecycle 실측 전이 확인 (`XeSu9fBJ2sI_lifecycle_smoke`)**:
     - `wall=0.03s`: `STARTUP` (`idle=paused`, `adaptive=NORMAL`)
     - `wall=9.47s`: `PLAYING` (`idle=active`, `adaptive=EMERGENCY`, `B_tts=0`, `T_empty=0`)
     - `wall=34.30s`: `PAUSED` (`idle=paused`, `B_tr=51.37s`, `B_tts=23.31s`, `T_empty=None` — 정지 중 고갈 예측 무효화 확인)
     - `wall=47.54s`: `SEEKING` (`vid=52.00s`, `B_tts=1.74s` — Seek 직후 버퍼 감소 즉시 반영)
     - `wall=59.81s`: `PLAYING` (`idle=buffer_full`, `adaptive=CRITICAL`, `B_tr=178.92s`, `B_tts=22.93s`)
2. **계측 정확성 주의점 (`sampleUnderrun` 과대 집계 원인)**:
   - 드라이버의 `underrun`이 매 Run `9~13회 (4.0~5.0s)`로 잡혔으나, `audioPlaybackEvents` 상세를 대조한 결과 실제로는 두 가지가 섞여 있습니다:
     1. **진짜 초반 준비 지연 (`0.6~0.7s`)**: 첫 자막 도착(`8.84s`)으로 `video.paused=false` 재생이 시작되지만 첫 TTS WAV 디코드 완료(`9.58s`)까지 `~0.74s` 지연되어 `offsetSec=0.61~0.64s`부터 진입(실제 초반 공백 1건).
     2. **더빙 조기 종료 여백 (허수 `underrun`)**: 예컨대 `3.232s` 오디오를 `1.043x`로 재생해 세그먼트 종료(`4.64s`)보다 `~0.7s` 일찍 말을 마친 경우에도, `sampleUnderrun()`이 `t <= end_sec - 0.08 && activeSources.size === 0` 조건에 걸려 `underrun`으로 오인 집계했습니다(실제 오디오 누락이 아니라 한국어 발화가 원어 슬롯보다 짧아 일찍 끝난 정상 간격).
   - **브라우저와의 범위 차이**: Node `SimAudioContext`는 WAV 헤더 기반 길이 및 `setTimeout` 기반 종료만 모사하므로, 실제 Chrome WebAudio `GainNode` 덕킹 램핑, 오디오 디바이스 출력 버퍼링, 사용자 인터랙션 잠금 해제는 미검증 상태입니다.

---

## 9. 일본어 ASR 단계별 오류 발생 위치 (`P4-A`, [p4a_diagnosis.json](p4a_diagnosis.json))

### 9.1. 사례 A: `3qJXDMMXUpI` `37.50~41.02s` (`応募しました` → `オープンしました`)

| 단계 | 출력 결과 | 수치 / 상태 | 판정 |
| :--- | :--- | :--- | :--- |
| 1. 입력 음원 / VAD | `FireRedVAD` 활성 구간 정상 | `34~44s` RMS 발화 연속 확인 | VAD 정상 |
| 2. YouTube 자동자막 (참고용, 정답 아님) | `[38.24-44.92] そうだなと思ってはい応募しましたここで` | — | 맥락상 `応募` 뒷받침 |
| 3. Whisper 30s/55s 청크 원본 | `面白そうだなと思ってオープンしました` | `avg_logprob=-0.1219`, **`'オ'` word prob=`0.6631`** (`39.32-40.32s`, 1.00s 길이) | **Whisper 긴 윈도우에서 오인식 발생** |
| 4. 동일 Whisper **10초 국소 크롭(`34~44s`)** 3종 | **3개 프로브 전부 `面白そうだなと思って応募しました`** | `avg_logprob=-0.1088`, **`'応'`=`0.9414`, `'募'`=`0.9998`, `'しました'`=`0.9990`** | **음향 자체는 정상, 긴 디코더 문맥 편향 원인 확정** |
| 5. 후속 (`split`/`stitch`/`clause`) | 청크 원본 `オープン`이 그대로 통과 | `reconcile`/`clause_projection` 개입 없음 | 번역(`오픈하게 됐어요`)으로 직결 |

### 9.2. 사례 B: `65.03~71.86s` (`全部一 | 人で準備する`) 및 기타 단어 내부 분절

| 영상 / 시각 | Whisper 원본 단어 | 발생 위치 (코드 라인) | 원인 분류 |
| :--- | :--- | :--- | :--- |
| `3qJXDMMXUpI` `65.03~71.86s` (`全部一 \| 人で準備する`) | `('全部', 69.84-70.20, p=0.358)`, `('一', 70.20-70.34, p=0.661)`, `('人', 70.34-70.56, p=1.0)` — Whisper 원본은 한 세그먼트 내 온전히 결합 | [vad_segmenter.py:604](../../../core/infra/asr/vad_segmenter.py#L604) (`max_dur=5.5s`) + [vad_segmenter.py:363](../../../core/infra/asr/vad_segmenter.py#L363) (`if is_cjk: return cur, []`) | **후처리 절단**: `65.03s`에서 시작한 큐가 `'一'`(`70.34s`, `5.31s`)까지 유지되다 `'人'`(`70.56s`) 추가 시 `5.53s > 5.5s` 초과로 토큰 `'一'`\|`'人'` 경계를 그대로 절단 |
| `GZRCpEGmhS0` `5.14s` (`データベ \| ース化して`) | `...もうデータベ` (`36자`) / `ース化して...` | [vad_segmenter.py:112](../../../core/infra/asr/vad_segmenter.py#L112) (`default_max_chars_for_lang("ja")=36`) | **후처리 절단**: 36자 한도 도달 시 subword 경계 역추적 없이 가타카나 외래어 중간 절단 (`gap=0.0s`) |
| `YNEe6ld_vnk` `16.82s` (`ちょっと血 \| 液チェック`) | `...ちょっと血` (`36자`) / `液チェック...` | 동일 (`max_chars=36`, `is_cjk` 경계 탐색 패스) | **후처리 절단**: 36자 도달 시 한자 복합어 `'血液'` 중간 절단 (`gap=0.0s`) |
| `GZRCpEGmhS0` `104.84s` (`意味か \| ってこと`) | `...みたいな意味か` / `ってこと...` | 동일 | **후처리 절단**: 소문자 촉음 `'って'` 시작 토큰에서 절단 (`gap=0.0s`) |

---

## 10. 오류 유형별 발생 빈도 (일본어 3편 `0~108s` 실측, [p4a_diagnosis.json](p4a_diagnosis.json))

| 오류 유형 | `3qJXDMMXUpI` (23 segs) | `GZRCpEGmhS0` (48 segs) | `YNEe6ld_vnk` (50 segs) | 실측 해석 및 주의점 |
| :--- | :---: | :---: | :---: | :--- |
| 단어 내부 분절 (`word_internal_split`) | `0` (`E2E 180s에선 2건`) | **`4`** | **`1`** | `データベ\|ース`, `血\|液`, `って` 등 `gap=0.0` 강제 절단 빈번 |
| 청크 경계 문장 누락 (`chunk_boundary_missing`) | `0` | `0` | `0` | `Word-Timeline SSOT` + `Holdback`이 누락은 잘 방어함 |
| 중복 인식 (`duplicate_recognition`) | `0` | `1` | `0` | `'料理'` → `'料理の量って'` 부분 중복 1건 |
| 동음/유사음 오인식 (수동 검증) | `1` (`応募`→`オープン`) | 미검증(규칙상 0) | 미검증(규칙상 0) | `segment.avg_logprob`가 높아(`-0.12`) 세그먼트 평균만으론 미탐 |
| 고유명사 / 숫자·단위 오류 | `0 / 0` | `0 / 0` | `0 / 0` | 표본 내 명확한 수치 단위 절단 미발견 |
| 무음 환각 지표 (`no_speech_prob >= 0.6`) | `11` (전부 **오탐**) | `40` (전부 **오탐**) | `0` | 실제 정상 발화에도 Whisper `nsp=0.82~0.92` 기록 → **신뢰 불가 신호** |
| 타임스탬프 이상 (`timestamp_anomaly`) | `0` | `0` | `0` | 단조 증가 및 길이 범위 정상 |

*(※ `Qwen3-ASR` 비교 프로브는 `Systran/faster-whisper-large-v3` 모델 경로 혼선으로 실행 불가 — 신규 다운로드 금지 준수)*

---

## 11. 발견된 실제 병목

1. **초반 첫 더빙 준비 0.74초 간극**: 첫 자막 도착 즉시 재생을 풀면 첫 WAV 디코드 완료까지 `0.6~0.8s`가 비어 첫 문장 앞부분이 offset 점프됨.
2. **CJK `split_words_to_cues`의 맹목적 토큰 경계 절단**: [vad_segmenter.py:363](../../../core/infra/asr/vad_segmenter.py#L363)이 `is_cjk=True`를 무조건 패스해, Whisper가 `一人`, `データベース`, `血液`을 정확히 인식했음에도 `36자`/`5.5s` 상한에 걸려 `gap=0.0s` subword 경계를 그대로 찢어버림.
3. **긴 청크 디코더 편향 + `word.probability` 불균형**: `応募しました` → `オープンしました` 사례처럼 평균 `avg_logprob`는 정상(`-0.12`)이지만 첫 가타카나 토큰 확률이 `0.6631`로 급락했으며, 10초 국소 재인식만으로 `0.94~0.99`의 `応募`를 즉시 복원함.
4. **`V0` 65초 단구간 한계 및 `sampleUnderrun` 계측 정밀도**: `XeSu9fBJ2sI`의 실제 폐루프 대상 발화는 `82s` 이후 구간에 분포해 `65s` 컷오프에서는 미발동(`condense=0`), 드라이버 `sampleUnderrun`은 조기 발화 종료 여백까지 고갈로 오인 집계함.

---

## 12. P3.1-A/B 구현 권장 범위 (V0 실측 기반)

1. **`P3.1-A` (폐루프 안전 보강)**:
   - 기존 프롬프트 + 보호 규칙에 `specific`, `only`, `at least`, `unless` 등 **핵심 수식어·한정어 누락 차단** 추가.
   - `cap` 판정은 `enable_isochronous_dubbing=False` 시 `1.58x`, `True` 시 WSOLA `1.42x` 기준으로 분기하고 **2단계 채택**(상한 교차 / 목표 `1.35x` 교차 / 최소 `>=0.15s & >=0.05x` 이득) 적용.
   - 고정 `1.2s` 마감 대신 `max(1.2, conservative_total_job_latency + margin)` 동적 마감 + 이미 예약된 WebAudio 노드 교체 금지.
2. **`P3.1-B` (STARTUP/SEEK Lifecycle 분리)**:
   - 첫 세그먼트 전 `B=0.00s`에 의한 즉시 `EMERGENCY` 진입 대신 `STARTUP` 구간에서는 명시적 `startup_fast_path`로 분리하고, 실제 `PLAYING` 중 고갈 시에만 `EMERGENCY` 허용.
   - (추가 발견) `firstDubReady`까지 약 `0.74s` 대기하거나 첫 1문장 프리페치 후 재생을 푸는 UX 연동 검토 가치 있음.

---

## 13. P4-B/C 구현 권장 범위 (P4-A 실측 기반)

1. **`P4-B` (무모델 일본어 경계 보정 — 최우선 권장)**:
   - 대상: [vad_segmenter.py](../../../core/infra/asr/vad_segmenter.py#L363) (`split_words_to_cues`)의 `is_cjk=True` 경로.
   - 수정 내용: GPU 재추론 없이, `max_chars=36`/`max_dur=5.5` 도달 시에도 **뒤에서 1~4토큰을 역추적**하여 `한자+한자`, `가타카나 subword(ー 포함)`, `っ/ゃ/ゅ/ょ/ん` 시작, `수사+단위(人/分/時 등)` 내부 절단을 금지하고 직전 구두점(`、`, `。`)이나 조사(`は`, `が`, `を`, `に`, `で`, `て`, `と`) 뒤로 분할점을 이동(허용 여유 예: `+4자` / `+0.6s`).
   - 효과: `3qJXDMMXUpI`의 `一|人`, `GZRCpEGmhS0`의 `データベ|ース`·`って`, `YNEe6ld_vnk`의 `血|液` **전부 모델 로딩/VRAM 0MB 추가로 즉시 해결 가능**.
2. **`P4-C` (선택적 국소 음향 재인식 — 제한적 실험)**:
   - Trigger: `no_speech_prob`는 오탐이 극심하므로 **사용 금지**. 대신 **가타카나 3자+ 포함 세그먼트 중 최소 단어 확률 `min(word.prob) < 0.72`이거나 `avg_logprob < -0.45`** 일 때만 위험 신호로 탐지.
   - 구제: 동일 상주 `Whisper Large-v3`로 해당 세그먼트 ±3초(`~10초` 국소 윈도우)만 `language="ja"`로 1회 재인식(P4-A에서 `応募しました` 100% 복구 실증). 단, `CRITICAL`/`EMERGENCY` 중에는 중단.

---

## 14. 수정 파일, 테스트 결과 및 커밋 내역

- **본 코드(`core/`, `api/`, `ui/`, `config.py`) 수정**: **0건** (기존 Python 85 + JS 103 통과 상태 및 커밋 `df4f20a` 그대로 보존).
- **신규 생성 진단·검증 산출물** (`docs/reports/v0-p4a-2026-11-25/`):
  - [dubber_driver.cjs](dubber_driver.cjs) (`node --check` 통과, `schemaErrors=[]` 확인)
  - [run_v0_matrix.py](run_v0_matrix.py)
  - [diagnose_ja_p4a.py](diagnose_ja_p4a.py)
  - [smoke_summary.json](smoke_summary.json), [matrix_summary.json](matrix_summary.json), [p4a_diagnosis.json](p4a_diagnosis.json), [report.md](report.md)
  - [docs/reports/README.md](../README.md) 색인 갱신

---

## 15. 검증하지 못한 항목 및 남은 위험

1. **중단된 V0 매트릭스 미실행 범위**: `XeSu9fBJ2sI Round 3`, 다화자 영어 `Y681hXWwhQY` (`A/B/C/D`), 일본어 `3qJXDMMXUpI` (`A/B/C/D`), 그리고 `90~180s` 구간(Phase 3 폐루프가 본격 발동하는 후반 구간)은 시간 제약 중단으로 이번 V0 매트릭스에서 미측정.
2. **Parakeet 영어 기본 경로 및 GPU TTS(`Qwen3-TTS`)**: 이번 E2E는 `faster_whisper` + `Supertonic` 조합만 측정해 무VRAM `Parakeet`이나 VRAM 경합이 있는 `Qwen3-TTS`는 미검증.
3. **실브라우저 WebAudio 청감 및 동음 오탐 정밀도**: `SimAudioContext` 기반이므로 실제 Chrome 오디오 출력·덕킹·청감 자연스러움과 P4-C `word.prob < 0.72` 임계치의 False Positive 비율은 `P3.1` / `P4-C` 단계에서 별도 검증 필요.
