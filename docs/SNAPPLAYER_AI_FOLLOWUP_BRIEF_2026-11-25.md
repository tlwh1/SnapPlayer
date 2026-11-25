# SnapPlayer Phase 1~3 구현 완료 · 실전 E2E 결과 브리핑 및 후속 피드백 요청

> **문서 목적**: 이 문서는 이전 아키텍처 제안(`SnapPlayer_AI_Implementation_Spec.md`) 및 후속 기술 조율 내용을 바탕으로 **Phase 0 ~ Phase 3 구현, 단위·통합 검증, 그리고 임의 유튜브 2편 실전 E2E A/B 테스트까지 완료한 현재 상황**을 공유하기 위한 브리핑입니다.  
> **설계 AI에게 요청하는 피드백 방향**: Phase 1~3의 기본 골격은 코드 반영과 실전 검증까지 끝났습니다. 따라서 **이미 완료된 구조 재제안은 생략**하고, **실전 E2E에서 드러난 구체적 한계 3가지, 기본 플래그(`True`) 승격 조건, 그리고 다음 단계(Phase 4 일본어 ASR 고도화)**에 대해 날카로운 기술적 피드백을 부탁드립니다.

---

## 1. 그동안 반영 완료된 작업 (Phase 0 → Phase 3)

| 단계 | 커밋 | 핵심 구현 및 검증 결과 | 주요 파일 |
| :--- | :---: | :--- | :--- |
| **Phase 0** | `8709395`<br>`748ffa7`<br>`f00cdd3`<br>`75d7b6e` | • 다국어 시각·수량·단위 오역 검출(`quantity_check`)<br>• 120초+ 영상 12fps 하드섭 OCR 스트리밍 워커<br>• 동일 화자 연속 한국어 TTS 슬롯 배분(`planDubbingTimeline`, 최대 +0.35s)<br>• 유튜브 자동 말투(`register_policy`), Whisper 핫워드 역주입 차단, `json3` 단어 타이밍 보간 | `translation_helper.py`<br>`ui/tts-dubber.js` |
| **Phase 1**<br>(실시간 계측) | `142bfcd` | • 백엔드(`asr`, `translation`) ↔ 프론트엔드(`tts_ready_until_sec`, `tts_buffer_sec`, `tts_production_rate`) 2계층 계측 분리<br>• `/api/tts/synthesize` 응답에 `X-Substream-TTS-Raw-Duration`(WSOLA 전 원시 길이) · `X-Substream-TTS-Synth-Ms` 노출<br>• 예측 고갈 시간 공식 $T_{\text{empty}} = \frac{B}{P - R}$ (`P > R`일 때만 산출, 정지/의도적 휴지기 제외) | `core/domain/runtime_metrics.py`<br>`core/service/tts_dubbing_service.py`<br>`api/routers/tts.py`<br>`ui/tts-dubber.js` |
| **Phase 2**<br>(4단계 적응 제어) | `d3977eb` | • 모델 스왑/VRAM 재할당 없이 파라미터만 조절하는 `AdaptiveDegradationController` 구현 (`NORMAL → CAUTION → CRITICAL → EMERGENCY`)<br>• 버퍼 절대량 $B$와 고갈 시간 $T_{\text{empty}}$ 이중 판정 + 하강 신속 / 복구 히스테리시스(10s 유지)<br>• `CRITICAL`/`EMERGENCY` 시 저위험 선별 리플렉션만 보류(`defer_low_risk_reflection=True`), **수치(`quantity_mismatch`)·부정어(`missing_negation`)·CJK 혼입·원문 복사는 끝까지 강제**<br>• 피처 플래그 `enable_adaptive_degradation=False` (기본 비활성) | `core/domain/adaptive_policy.py`<br>`core/service/live_player_service.py`<br>`config.py` |
| **Phase 3**<br>(번역↔TTS 폐루프) | `df4f20a` | • 프론트엔드(`ui/tts-dubber.js`) 중심 폐루프: 1차 합성 즉시 `bufferCache` 적재 후 `raw_duration_sec / slot_budget_sec >= 1.35`이고 마감 여유 $\ge 1.2$초일 때만 **큐 리비전당 최대 1회** `POST /api/tts/condense-dub` 호출<br>• 백엔드 `condense_dubbing_candidate()`가 `quantity_mismatch`, `missing_negation`, `register_mismatch`(`yo`/`반말` 별칭 정규화 포함) 등 품질 게이트 검증<br>• `generation_id`/리비전 무효화 가드, 미로드 로컬 LLM(`is_loaded=False`)·`passthrough` 자동 스킵<br>• 화면 자막(`seg.translated_text`)은 **완전 불변**, 더빙 전용 텍스트(`dubTextOverrides`)만 2차 재합성 원시 길이 감소(`raw2 < raw1`) 검증 후 교체(실패 시 초기 오디오 폴백)<br>• 피처 플래그 `enable_closed_loop_dubbing=False` (기본 비활성) | `api/schemas.py`<br>`api/routers/tts.py`<br>`core/service/translation_helper.py`<br>`ui/tts-dubber.js`<br>`ui/app.js` |

### 단위 · 통합 테스트 현황 (모의 환경 기준)
- **Python (`pytest`)**: Phase 1·2·3 및 TTS·수치·서버 API 관련 핵심 7개 모듈 **85 passed** (`tests/test_closed_loop_dubbing.py` 9개, `tests/test_adaptive_policy.py`, `tests/test_runtime_metrics.py`, `tests/test_translation_quantities.py`, `tests/test_isochronous_dubbing.py`, `tests/test_tts_dubbing.py`, `tests/test_server_api.py`).
- **Frontend JS (`node --test`)**: 전체 103개 테스트 **103 passed, 0 failed** (`tests/test_dubbing_timing.cjs` 폐루프 3개 시나리오 포함).

---

## 2. 실전 임의 유튜브 E2E A/B 테스트 결과 (`7da5c26`)

Mock이 아닌 **실제 FastAPI 서버 + 실제 GPU/CPU 모델(`faster-whisper-large-v3`, `IndexTeam/Index-Translate-9B-GGUF`, `Supertonic-3` 1.08x) + 실제 `ui/tts-dubber.js` 드라이버**를 연결해 기존 벤치마크와 무관한 유튜브 2편(`0.0s → 90.0s` 실시간 `1.0x` 재생, `lookahead_3m=180s`, 번역 캐시 OFF, 기존 CC OFF)을 `Baseline (Phase 2/3 OFF)` vs `Treatment (Phase 2/3 ON)`로 비교 실측했습니다. (하드웨어: RTX 4080 16GB)

### 2.1. 영상 1 — 영어 (`XeSu9fBJ2sI`: *The Most Controversial Problem in Philosophy*, 618s)

| 지표 | Baseline (`OFF`) | Treatment (`ON`) | 변화 / 관찰 |
| :--- | :---: | :---: | :--- |
| 오류 건수 (`errors`) | `0` | `0` | 무오류 완주 |
| 첫 자막 도착 (`ttfsSec`) | `14.72s` | **`9.25s`** | 초반 `EMERGENCY` 경량화 덕분 |
| 번역 `p95` 지연 (`llmP95Ms`) | `8,649.9ms` | **`3,974.0ms`** | **-54.1%** (저위험 리플렉션 보류) |
| TTS 합성 평균 (`avgSynthMs`) | `954.4ms` | `927.8ms` | 초고속 안정 유지 |
| 평균 TTS 연속 버퍼 (`avgTtsBufferSec`) | `15.83s` | **`17.10s`** | **+1.27s** 확보 |
| 종료 시 번역 버퍼 (`finalTranslationBufferSec`) | `172.55s` | **`179.92s`** | 3분 선행 버퍼 완주(`buffer_full`) |
| `>= 1.35x` 초과 발화 건수 | `3`건 | `3`건(마감 임박 1건 제외 `2`건 진입) | 0~2s 초반 1건(`2.269x`)은 `slack < 1.2s`로 안전 스킵 |
| 폐루프 시도 / 채택 (`condense-dub`) | `0 / 0` | **`2 / 2` (100% 채택)** | 호출 지연 `620.1ms` / `563.3ms` |

- **Phase 2 실서버 상태 전이 로그 (`server.stderr.log`)**:
  1. `11:56:08` `NORMAL -> CRITICAL` (`degrade_to_critical`, `B=3.59s`)
  2. `11:56:08` `CRITICAL -> EMERGENCY` (`emergency_immediate`, `B=0.00s`)
  3. `11:56:32` `EMERGENCY -> CRITICAL` (`recover_to_critical`, `B=23.07s`, `T_empty=61.16`)
  4. `11:56:43` `CRITICAL -> CAUTION` (`recover_to_caution`, `B=19.39s`)
- **Phase 3 폐루프 실제 입출력 2건**:
  1. **사례 1 (`slot=2.08s`)**:
     - 자막 원문(불변): `"근데 진짜 재밌는 게, 방금\n그 질문에 답을 하셨잖아요."`
     - 더빙 축약본: `"근데 진짜 재밌는 건, 방금 그 질문에 답하셨잖아요."` (`21자 → 20자`)
     - 원시 TTS 길이: `3.042s → 2.913s` (`-0.129s / -4.2%`, `1.462x → 1.400x`)
  2. **사례 2 (`slot=3.76s`)**:
     - 자막 원문(불변): `"제 생각에 이건 그녀에게 어떤 구체적인 질문을\n하느냐에 따라 크게 달라지는 것 같아요."`
     - 더빙 축약본: `"제 생각에 이건 그녀에게 어떤 질문을 하느냐에 따라 크게 달라지는 것 같아요."` (`35자 → 31자`, `"구체적인"` 4음절 제거)
     - 원시 TTS 길이: `5.777s → 5.056s` (**`-0.721s / -12.5%`**, `1.536x → 1.345x`로 `1.35x` 이하 진입)

### 2.2. 영상 2 — 일본어 (`3qJXDMMXUpI`: 일본어 파트너즈 인터뷰, 394s)
- 발화 호흡이 넉넉해 19개 TTS 합성 구간의 평균 원시 비율이 `0.617x` / `0.581x`(`>= 1.35x` `0`건), 평균 TTS 버퍼 `30.55s` / `31.46s`로 충분했습니다.
- 결과적으로 Phase 2(`NORMAL` 유지)와 Phase 3(`0/0` 미발동) 모두 불필요한 개입 없이 정숙하게 동작했습니다.

---

## 3. 실전 테스트에서 드러난 한계 및 설계 AI에게 묻는 5가지 질문

실제 유튜브를 돌려보며 코드 레벨에서 미처 보지 못했던 현상들이 구체적으로 드러났습니다. 아래 **5가지 질문**에 대해 실용적이고 정량적인 설계 의견을 요청합니다.

### [Q1] Phase 3 축약 강도 보수성 — "1~2음절만 줄고 끝나는 사례"를 어떻게 개선할까?
- 사례 1에서 `target_ratio`를 계산해 LLM(`Index-Translate-9B`)에 넘겼는데도 `"답을 하셨잖아요" → "답하셨잖아요"`처럼 **겨우 1음절(-4.2%)만 줄어 `1.40x`에 머무는 경우**가 나왔습니다.
- **질문**:
  1. `condense_dubbing_candidate()`가 최소 감축 비율/음절(예: 최소 12~15% 또는 3음절 이상 감축 시에만 재합성 진행)을 검사해 **재합성 TTS 비용 대비 이득이 미미한 후보를 아예 걸러내는 것**이 나을까요?
  2. 반대로 WSOLA/Supertonic이 `1.40x`까지 무리 없이 소화한다면 `1.40x` 결과도 채택해 조금이라도 빠르게 만드는 현재 정책(`raw2 < raw1`)이 맞을까요? LLM 프롬프트에서 한국어 구어체 압축률(수식어·지시어 생략)을 끌어올릴 구체적 팁도 궁금합니다.

### [Q2] Phase 2 초반 시작 직후(`B=0.00s`) 즉시 `EMERGENCY` 진입이 최선인가?
- `XeSu9fBJ2sI`에서 세션 시작과 동시에 첫 청크를 기다리는 동안 `B=0.00s`가 되자 Phase 2가 즉시 `EMERGENCY`로 내려가 초반 첫 청크 번역부터 저위험 리플렉션을 보류했고, 덕분에 `ttfsSec`(14.72s → 9.25s)는 빨라졌지만 반대로 초반 청크 품질 보강 기회도 줄었습니다.
- **질문**:
  - 초반 `0~15초` 워밍업 구간에서 즉시 `EMERGENCY`로 내려가 TTFS를 당기는 게 유리할까요, 아니면 **초반 grace window(예: 첫 세그먼트 생성 후 N초 또는 재생 시작 전)** 동안은 `CAUTION`으로 제한하고 재생 중 고갈 시에만 `EMERGENCY`를 허용하는 것이 나을까요?

### [Q3] Phase 2·3 피처 플래그 기본값(`False → True`) 승격 조건
- 현재 `config.py`의 `enable_adaptive_degradation`과 `enable_closed_loop_dubbing`은 모두 기본값이 `False`입니다.
- **질문**:
  - RTX 4080(16GB) + `Supertonic-3` 환경에서는 `condense-dub` 추가 지연이 `~0.6s`, 오류 `0`건으로 매우 안정적이었습니다. 하지만 **로컬 GPU TTS(`Qwen3-TTS`)나 저사양 VRAM(8GB 이하)** 환경에서도 기본 `True`로 켜도 안전할까요, 아니면 엔진/VRAM 조건별 가드(예: GPU TTS 사용 시 폐루프 비활성 또는 최소 여유 조건)를 먼저 넣어야 기본값 승격이 가능할까요?

### [Q4] Phase 4: 실전에서 또 재현된 일본어 ASR 분절·동음 오인식 개선 전략
- 이번 실전 테스트 `3qJXDMMXUpI`에서도 다음과 같은 일본어 ASR 문제가 그대로 관찰되었습니다:
  1. **단어 한가운데 분절**: `それまでは...全部一` (`65.03-70.34s`) / `人で準備する` (`70.34-71.86s`) — `一人`이 세그먼트 경계에서 두 토큰으로 절단됨.
  2. **동음·유사음 오인식**: 연수 지원 맥락의 `応募しました(지원했습니다)`가 `オープンしました(오픈했습니다)`로 인식돼 오역으로 직결됨.
- **질문**:
  - 앞서 설계 AI께서 "일본어 ASR 개선은 보고된 오류율을 고려해 우선순위 재검토 필요"라고 조언하셨습니다. 현재 아키텍처(`Faster-Whisper Large-v3` + `Word-Timeline SSOT` + `Qwen3-ASR` 어댑터 보유)에서 **가장 적은 복잡도와 VRAM 추가 부담으로 이 두 증상(한자 단어 절단 + 동음 오인식)을 크게 줄일 Phase 4 설계안**을 우선순위별로 제안해 주세요.

### [Q5] UI 관측성 및 사용자 제어권 설계
- 현재 `adaptive_state`, `tts_buffer_sec`, `condenseStats`는 내부 텔레메트리로만 오가고 UI 토글이나 상태 표시에는 아직 노출되지 않았습니다.
- **질문**:
  - 일반 사용자에게 복잡한 숫자를 노출하지 않으면서도(예: 과도한 토스트 배제), **"자동 속도 최적화(폐루프) / 적응형 버퍼 안정화"가 켜져 있고 작동 중인지**를 플레이어 HUD에서 최소 비용으로 전달·제어하는 UI 계약은 어떻게 설계하는 것이 좋을까요?

---

## 4. 참고 파일 경로 (워크스페이스 기준)
- E2E 결과보고서: `docs/reports/closed-loop-e2e-2026-11-25/report.md`
- E2E 요약 JSON: `docs/reports/closed-loop-e2e-2026-11-25/summary.json`
- E2E 드라이버 & 러너: `docs/reports/closed-loop-e2e-2026-11-25/dubber_driver.cjs`, `run_e2e_youtube.py`
- 핵심 구현 모듈: `core/domain/runtime_metrics.py`, `core/domain/adaptive_policy.py`, `core/service/translation_helper.py`, `core/service/tts_dubbing_service.py`, `core/service/live_player_service.py`, `api/routers/tts.py`, `ui/tts-dubber.js`, `ui/app.js`, `config.py`
