# SnapPlayer Phase 1~3 실전 유튜브 E2E 결과보고서 (2026-11-25)

**검증 대상 커밋**: `df4f20a` (`Phase 1` 실시간 버퍼 텔레메트리 + `Phase 2` 4단계 적응 제어 + `Phase 3` 프론트엔드 주도 번역-TTS 폐루프 더빙)  
**테스트 일시**: 2026-11-25 11:53 ~ 12:01 KST  
**실행 환경**:
- GPU: NVIDIA GeForce RTX 4080 (16GB VRAM)
- ASR: `faster_whisper` (`accurate_v3` / `Systran/faster-whisper-large-v3`)
- 번역: `llm_local` (`IndexTeam/Index-Translate-9B-GGUF`)
- TTS: `supertonic` (`voice_id="auto"`, `speed=1.08`, `lang="ko"`)
- 재생 모드: `lookahead_3m` (`lookahead_sec=180.0`, `first_chunk_sec=18.0`, `chunk_sec=30.0`, 캐시 미사용 `use_translation_cache=False`, 기존 유튜브 CC 미사용 `prefer_existing_subtitles=False`)
- 프론트엔드 연동: [dubber_driver.cjs](dubber_driver.cjs)를 통해 실제 [ui/tts-dubber.js](../../../ui/tts-dubber.js) (`createTtsDubber`)와 격리된 실서버(`uvicorn server:app`)를 HTTP/SSE로 직결하고 `0.0s → 90.0s` 구간을 실시간 `1.0x` 재생으로 구동

---

## 1. 테스트 대상 임의 유튜브 영상 (2편)

기존 벤치마크와 겹치지 않는 임의의 공개 유튜브 영상 2편을 선정해 각각 **Baseline(`Phase 2 OFF, Phase 3 OFF`)** vs **Treatment(`Phase 2 ON, Phase 3 ON`)** A/B 실측(총 4회 독립 서버 실행, Run마다 캐시·DB 완전 초기화)을 수행했습니다.

| 영상 ID | 언어 | 길이 | 제목 | URL |
| :--- | :---: | :---: | :--- | :--- |
| `XeSu9fBJ2sI` | 영어(`en`) | 618s | *The Most Controversial Problem in Philosophy* | https://www.youtube.com/watch?v=XeSu9fBJ2sI |
| `3qJXDMMXUpI` | 일본어(`ja`) | 394s | *【派遣前研修から帰国後まで】日本語パートナーズ密着インタビュー...* | https://www.youtube.com/watch?v=3qJXDMMXUpI |

---

## 2. Before / After 정량 비교 요약

모든 수치는 [summary.json](summary.json)에 저장된 실제 서버·드라이버 계측 값입니다.

### 2-1. 영어 영상 (`XeSu9fBJ2sI`, 빠른 연속 해설)

| 지표 | Baseline (`Phase 2/3 OFF`) | Treatment (`Phase 2/3 ON`) | 변화 / 해석 |
| :--- | :---: | :---: | :--- |
| 오류 건수 (`errors`) | `0` | `0` | 무오류 완주 |
| 첫 자막 도착 (`ttfsSec`) | `14.72s` | **`9.25s`** | 초기 긴급 경량화로 초반 응답 단축 |
| 전체 구동 시간 (`wallTotalSec`) | `106.62s` | `101.36s` | 동일 90초 재생 구간 `-5.26s` |
| 인식 세그먼트 수 | `88` | `92` | 스트리밍 청크 정상 처리 |
| 번역 `p95` 지연 (`llmP95Ms`) | `8,649.9ms` | **`3,974.0ms`** | **-54.1%** (`EMERGENCY` 시 저위험 리플렉션 보류 효과) |
| TTS 합성 평균 시간 (`avgSynthMs`) | `954.4ms` | `927.8ms` | 일관된 1초 미만 고속 합성 |
| 평균 TTS 연속 버퍼 (`avgTtsBufferSec`) | `15.83s` | **`17.10s`** | **+1.27s** 확보 |
| 최대 TTS 연속 버퍼 (`maxTtsBufferSec`) | `24.74s` | `25.20s` | 안정적 여유 유지 |
| 종료 시점 번역 버퍼 (`finalTranslationBufferSec`) | `172.55s` | **`179.92s`** | 3분 선행 버퍼 100% 도달(`buffer_full`) |
| 원시 발화 `>= 1.35x` 초과 비율 호출 | `3`건 | `3`건(초기 1건 + 폐루프 대상 2건) | 마감 경과 1건 제외 2건 폐루프 진입 |
| 폐루프 축약 (`condense-dub`) 시도/채택 | `0 / 0` | **`2 / 2` (100% 채택)** | 기각·오역·실패 0건 |
| 평균 원시 길이 비율 (`avgRawSpeedRatio`) | `1.016x` | **`0.986x`** | `-0.030x` 감소 |

### 2-2. 일본어 영상 (`3qJXDMMXUpI`, 여유 호흡 인터뷰)

| 지표 | Baseline (`Phase 2/3 OFF`) | Treatment (`Phase 2/3 ON`) | 변화 / 해석 |
| :--- | :---: | :---: | :--- |
| 오류 건수 (`errors`) | `0` | `0` | 무오류 완주 |
| 첫 자막 도착 (`ttfsSec`) | `10.74s` | `12.47s` | 네트워크/청크 변동 범위 내 |
| 인식 세그먼트 수 / TTS 호출 | `48 / 19` | `46 / 19` | 동일 19개 합성 슬롯 |
| 번역 `p95` 지연 (`llmP95Ms`) | `3,462.0ms` | `2,929.1ms` | 안정적 저지연 |
| 평균 TTS 연속 버퍼 (`avgTtsBufferSec`) | `30.55s` | `31.46s` | 30초 이상 충분한 여유 |
| 원시 발화 `>= 1.35x` 초과 건수 | `0`건 (최대 `1.117x`) | `0`건 (최대 `0.924x`) | 여유 발화로 폐루프 불필요(미발동 `0/0`) |
| 최종 적응 상태 (`finalAdaptiveState`) | `NORMAL (disabled)` | `NORMAL (buffer_full)` | 불필요한 경량화 없이 정상 유지 |

---

## 3. Phase 2 적응 제어 실전 전이 검증

`XeSu9fBJ2sI` Treatment 실행의 `server.stderr.log`에 기록된 실제 상태 전이 이력입니다.

1. `11:56:08` — `NORMAL -> CRITICAL` (`reason=degrade_to_critical`, `B=3.59s`, `T_empty=None`)
2. `11:56:08` — `CRITICAL -> EMERGENCY` (`reason=emergency_immediate`, `B=0.00s`, `T_empty=None`)
3. `11:56:32` — `EMERGENCY -> CRITICAL` (`reason=recover_to_critical`, `B=23.07s`, `T_empty=61.16`)
4. `11:56:43` — `CRITICAL -> CAUTION` (`reason=recover_to_caution`, `B=19.39s`, `T_empty=None`)

- **해석**: 첫 세그먼트 대기 중 버퍼 `B=0.00s` 구간에서 즉시 `EMERGENCY`로 진입해 선택적 품질 게이트(`selective_reflection`)의 저위험 재검수를 보류하고 생산 속도를 끌어올렸습니다(`translate_ms.p95_ms`: `8,649.9ms → 3,974.0ms`). 이후 24초·11초 간격의 히스테리시스를 통과해 `CRITICAL → CAUTION`으로 계단식 복구되었습니다. 반면 발화 간격이 넉넉한 일본어 인터뷰(`3qJXDMMXUpI`)에서는 처음부터 충분한 버퍼가 확보되어 `NORMAL`을 그대로 유지했습니다.

---

## 4. Phase 3 폐루프 더빙 축약 실측 사례

`XeSu9fBJ2sI` Treatment 실행에서 `requiredSpeed >= 1.35` 및 마감 여유(`>= 1.2s`)를 만족해 실제 `/api/tts/condense-dub`과 2차 재합성까지 수행된 **2건의 실제 입출력**입니다.

| 항목 | 사례 1 (`atSec=82.56s`) | 사례 2 (`atSec=87.71s`) |
| :--- | :--- | :--- |
| 영어 원문 | `"But you know what's really interesting is you just answered that"` | `"I think a lot of this comes down to what specific question is asked of her."` |
| 화면 자막 (`seg.translated_text`) | `"근데 진짜 재밌는 게, 방금\n그 질문에 답을 하셨잖아요."` (**원본 불변**) | `"제 생각에 이건 그녀에게 어떤 구체적인 질문을\n하느냐에 따라 크게 달라지는 것 같아요."` (**원본 불변**) |
| 더빙 축약본 (`dub_text`) | `"근데 진짜 재밌는 건, 방금 그 질문에 답하셨잖아요."` | `"제 생각에 이건 그녀에게 어떤 질문을 하느냐에 따라 크게 달라지는 것 같아요."` |
| 음절 변화 (한국어 발화 음절) | `21자 → 20자` (`-1자`) | `35자 → 31자` (`-4자`, `"구체적인"` 생략) |
| `/api/tts/condense-dub` 지연 | `620.1ms` (`accepted=True`, `risks=[]`) | `563.3ms` (`accepted=True`, `risks=[]`) |
| 배정 슬롯 (`slot_budget_sec`) | `2.08s` | `3.76s` |
| 원시 TTS 길이 변화 | `3.042s → 2.913s` (**`-0.129s`, `-4.2%`**) | `5.777s → 5.056s` (**`-0.721s`, `-12.5%`**) |
| 요구 배속 변화 (`raw / slot`) | `1.462x → 1.400x` | `1.536x → 1.345x` (**`1.35x` 미만으로 정상 진입**) |

- **검증 확인**: 두 건 모두 화면 자막 원문(`seg.translated_text`)은 줄바꿈 포함 단 한 글자도 훼손되지 않았고, 1차 합성 대비 실제 WAV 원시 길이가 줄었음을 재합성 헤더(`X-Substream-TTS-Raw-Duration`)로 실측 검증한 뒤 교체되었습니다. 첫 번째 초과 문장(`0~2초` 초반 구간, `2.269x`)은 재생 임박(`slack < 1.2s`) 조건에 의해 의도대로 안전하게 건너뛰었습니다.

---

## 5. 실전 테스트에서 발견된 개선 포인트 (3가지)

1. **축약 강도의 보수성 (사례 1)**: Index-Translate 9B가 사례 1에서 구어체 표현(`"방금 그 질문에 답을 하셨잖아요"`)을 `-1음절`만 소극적으로 줄여(`3.042s → 2.913s`) 여전히 `1.40x`에 머물렀습니다. `"거기에 바로 답하셨잖아요"` 수준으로 군더더기 수식어를 더 적극적으로 압축하도록 축약 프롬프트/목표 음절 가이드를 보강할 여지가 있습니다.
2. **일본어 ASR 단어 분절 및 동음 오인식 (`3qJXDMMXUpI` 실측)**:
   - `[65.03-71.86s]`: `...全部一` / `人で準備する`처럼 `一人`이 세그먼트 경계에서 한자 단위로 절단되었습니다.
   - `[37.50-41.02s]`: 연수 지원 맥락(`応募しました`)이 `オープンしました`로 인식되어 `"오픈하게 됐어요"`로 번역되었습니다. 향후 Phase 4(일본어 ASR 후처리/문장 경계 보정) 과제로 유효합니다.
3. **E2E 드라이버 텔레메트리 키 불일치 수정**: 초기 실행 시 [dubber_driver.cjs](dubber_driver.cjs)가 서버의 실제 키(`adaptive_state`, `asr_ms.p95_ms`, `translate_ms.p95_ms`) 대신 구 키(`stage`, `asr_p95_ms`)를 읽어 `telemetryTimeline` 시계열의 `server` 객체가 비어 기록되는 문제가 확인되었습니다. 본 보고서 반영과 함께 [dubber_driver.cjs](dubber_driver.cjs) 및 [run_e2e_youtube.py](run_e2e_youtube.py)의 키 매핑을 수정 완료했습니다.

---

## 6. 결론 및 권장 설정

- **기능 정상성**: 임의의 영어·일본어 유튜브 URL 실제 스트리밍 환경에서 Phase 1 계측, Phase 2 4단계 적응 제어(긴급 경량화 → 단계적 복구), Phase 3 폐루프 더빙 축약(로컬 LLM 호출 `~0.6s`, 자막 원문 분리, 길이 단축 실측 교체)이 모두 오류 없이 종단 간(E2E) 정상 동작함을 확인했습니다.
- **권장 활성화**: [config.py](../../../config.py#L132-L133)의 기본값은 안전 배포를 위해 `False`로 유지되어 있으므로, 실사용 체감을 원하시면 `.env` 또는 설정에서 `ENABLE_ADAPTIVE_DEGRADATION=true`, `ENABLE_CLOSED_LOOP_DUBBING=true`로 켜고 사용하시는 것을 권장합니다.
