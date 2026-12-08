# 자막·더빙 품질 유지보수

재생 중 발견한 문제는 **선택된 원음 → 원문 자막 → 번역 자막 → TTS 입력 → 합성음 → 플레이어 출력** 순서로 확인합니다. 처음 어긋나는 단계가 수정의 출발점입니다. 앞 단계의 오류가 확인되면 그 단계를 고친 뒤 뒤쪽 결과를 다시 측정합니다.

이 문서는 진단과 변경 범위를 정하는 데 사용합니다. 파일별 기능 목록은 [유지보수 가이드](MAINTENANCE.md), 이전 실측과 실패 예시는 [자막·더빙 비교검수 보고서](reports/translation-quality-2026-12-05/report.html) 및 [5×15분(+유사 영상) 실시간 품질 딥 감사 보고서](reports/deep-quality-5x15-2026-12-06/report.md)에 있습니다.

## 1. 증상으로 수정 지점 찾기

| 처음 확인된 증상 | 먼저 확인할 증거 | 담당 코드와 검증 |
| --- | --- | --- |
| 자동 원어가 틀리거나 엉뚱한 인식기를 고름 | 실제 선택된 오디오 트랙 ID, WAV의 발화 언어, 라우팅 출처, 명시적 언어 설정 | [`language_detector.py`](../core/infra/asr/language_detector.py)의 `probe_initial_asr_route()`. 실시간은 [`live_player_service.py`](../core/service/live_player_service.py), 일괄은 [`pipeline_service.py`](../core/service/pipeline_service.py). [라우팅 회귀 테스트](../tests/test_asr_routing_and_engines.py) |
| 원음에는 이어지는 말이 있는데 원문 자막이 끊겨 뜻이 달라짐 | 두 조각의 실제 발화, 단어 시각, 화자, 구두점, 간격. 같은 문장인지 확인 | [`segment_coalescer.py`](../core/infra/asr/segment_coalescer.py)의 병합 판단(`max_latin_chars`), [`word_stitcher.py`](../core/infra/asr/word_stitcher.py)의 시각 경계, [`overlap_merger.py`](../core/service/live/overlap_merger.py)의 순차 문장 이음매 보존. [번역 조율 회귀 테스트](../tests/test_translation_orchestration.py) · [도메인·용어 테스트](../tests/test_translation_terminology_and_domain.py) |
| 유사한 주제 영상인데 초반 용어·다의어 번역이 매번 늦게 잡히거나 약어가 틀림 | 세션 시작 시 `domain_memory_matched` 로그, 초기 시딩 용어쌍, 개념 클러스터 일치 토큰 | [`domain_memory_service.py`](../core/service/domain_memory_service.py)의 `_CONCEPT_CLUSTER_MAP` 및 [`glossary_extractor.py`](../core/infra/translation/glossary_extractor.py)의 `sanitize_extracted_glossary_entries()`. [도메인 메모리 테스트](../tests/test_translation_terminology_and_domain.py) |
| 단일 화자 영상에서 짧은 단어·추임새 구간만 반대 성별 성우로 튐 | 해당 세그먼트 길이(`dur`), 음향 F0(`f0_hz`), 성별 신뢰도(`confidence`) | [`speaker_diarizer.py`](../core/infra/asr/speaker_diarizer.py)의 `OnlineSpeakerClusterer._assign_embedding_internal()`. [화자 분리·분절 테스트](../tests/test_asr_vad_diarization_and_segments.py) |
| 원문 자막에서 이름이 틀림 | 음성에서 들린 이름과 영상 내 표기, 해당 문장과 인접 문장, 사용자 용어집 | [`terminology_ko.py`](../core/infra/translation/terminology_ko.py)의 `repair_contextual_asr_terms()`, [`translation_helper.py`](../core/service/translation_helper.py)의 원문 보정 진입점. 이름과 일반 단어가 겹치면 둘 다 검증 |
| 원문은 맞고 번역의 뜻·시각·인명·말투가 틀림 | 원문·번역의 주체, 상대, 부정, 수치·단위, 앞뒤 조건, 화자 관계 | [`quality_gate.py`](../core/infra/translation/quality_gate.py)의 위험 탐지와 후보 선택, [`quantity_check.py`](../core/infra/translation/quantity_check.py)의 수치·시간 비교, [`terminology_ko.py`](../core/infra/translation/terminology_ko.py)의 용어 교정, [`translation_helper.py`](../core/service/translation_helper.py)의 재번역 조율. [수치·용어 테스트](../tests/test_translation_terminology_and_domain.py) · [품질 검사 테스트](../tests/test_translation_orchestration.py) |
| 화면 자막은 맞는데 합성음이 이름이나 숫자를 이상하게 읽음 | 자막의 뜻, `normalize_tts_text()` 결과, 실제 합성 WAV를 순서대로 대조 | [`tts_dubbing_service.py`](../core/service/tts_dubbing_service.py)의 TTS 입력 정규화, [`pronunciation_ko.py`](../core/infra/tts/pronunciation_ko.py)의 음역과 세션 발음, [`pronunciation_rules_ko.json`](../core/infra/tts/pronunciation_rules_ko.json)의 고정 발음. [TTS·더빙 회귀 테스트](../tests/test_tts_and_dubbing_pipeline.py) |
| 합성음은 맞는데 늦게 시작하거나 문장 끝이 잘리고 다음 화자와 겹침 | 원음·합성음의 발화 시작과 끝, 중간 쉼, 다음 화자 시각, 실제 플레이어 재생 시각 | 합성 길이·배속은 [`tts_dubbing_service.py`](../core/service/tts_dubbing_service.py), 의미 보존 축약은 [`translation_helper.py`](../core/service/translation_helper.py)의 `condense_dubbing_candidate()`, 재생 예약은 [`ui/tts-dubber.js`](../ui/tts-dubber.js). [등시성·더빙 테스트](../tests/test_tts_and_dubbing_pipeline.py) · [플레이어 타이밍 테스트](../tests/test_dubbing_timing.cjs) |
| 더빙 상태 안내나 이어보기 모드 전환이 실제 재생과 다름 | 전환 직전 위치와 오디오 상태, 전환 후 실제 트랙과 재생 시각, 사이드바와 창 폭에 따른 화면 | [`ui/modules/youtube-player.js`](../ui/modules/youtube-player.js), [`ui/modules/media-session.js`](../ui/modules/media-session.js), [`ui/app.js`](../ui/app.js), [`ui/style.css`](../ui/style.css). 전환과 화면 배치 단계에서 재현 |
| 첫 자막이 늦거나 재생 중 번역·더빙 버퍼가 빔 | 원음 언어 판별 시각, ASR 및 번역 서버 기동 시각, 첫 자막·합성 응답, 실제 재생 위치의 버퍼, CUDA·CPU 실행 경로 | [저VRAM과 첫 자막 회귀 검증](#저vram과-첫-자막-회귀-검증) |

품질 판단에 필요한 입력을 재현할 때 영상·트랙 ID, 시각, 원음, 원문, 번역, 실제 TTS 입력, 출력 WAV를 가능한 범위에서 함께 기록합니다. 저장 작업은 읽기 전용 사본으로 재현하고, 검수 로그와 임시 결과는 `build/`에 둡니다. 사람의 수동 교정과 사용자 용어집은 자동 생성 결과보다 우선합니다.

### YouTube 이어보기의 오디오 순서

1. 자막과 영상이 준비되면 원음으로 전환합니다. 더빙 합성과 반주 준비는 이 과정에서 진행할 수 있습니다.
2. 전환 순간에 이미 시작한 대사는 원음으로 마저 듣습니다. 준비된 더빙을 다음 대사 시작 시각에 재생하고, 그때부터 원음에 설정된 감쇠를 적용합니다.
3. 보컬 제거가 켜져 있고 첫 더빙 대사를 재생했다면, 대사 사이에 현재 시각과 맞는 반주를 서서히 올립니다. 반주가 버퍼링되거나 준비 구간을 벗어나면 원음으로 돌아가며 더빙 재생은 이어집니다.

오디오 단계는 `liveHandoffAudio`에서 확인합니다. 전환 시각은 [channel-library.js](../ui/modules/channel-library.js), 실제 더빙 시작·완료와 오디오 게인은 [tts-dubber.js](../ui/tts-dubber.js), 반주 준비와 재생 동기는 [bgm-preserver.js](../ui/modules/bgm-preserver.js)에서 추적합니다. 자막, 더빙, 반주가 각각 준비된 시각과 실제로 들리기 시작한 시각을 구분해 확인합니다.

## 2. 채택된 개선과 실험의 경계

| 적용 범위 | 확인한 효과와 조건 |
| --- | --- |
| **자동 원어 라우팅** | 선택된 오디오의 언어를 확인합니다. 신뢰도가 충분한 원음 감지가 YouTube 메타데이터와 충돌하면 원음으로 라우팅합니다. 영어 메타데이터가 붙은 일본어 게임 영상에서 효과를 확인했습니다. 명시적 원어 선택, 다국어 혼용 설정, 무음·낮은 신뢰도는 별도의 기존 처리 경로를 따릅니다. 동일 세션의 선택된 인식기는 뒤 청크에서 재사용합니다. |
| **문맥이 확인된 원문·용어 교정** | 제품 문맥에서 `Codec`을 `Codex`로 바로잡고, 일반적인 `audio codec`과 구분합니다. `Dots`처럼 다의어인 제품명은 원문과 문맥이 맞을 때 적용하며 명시적 용어집과 Lexicon을 우선합니다. 음차가 필요한 인명은 이름 전체의 발음을 검수합니다. 숫자 묶음처럼 읽는 법이 확정되지 않으면 불확실 사례로 남깁니다. |
| **음성 경계를 근거로 한 문장 복구** | 같은 화자와 짧은 간격, 연결 어미를 근거로 일본어 `助けて`와 `くれてありがとう`를 합쳐 “도와줘서 고마워”로 번역했습니다. 다른 화자, 끝맺은 문장, 긴 침묵은 별도 경계로 검사합니다. |
| **번역 품질 검사와 좁은 자동 수정** | ‘아침 9시’, ‘저녁 7시’, ‘하지 말라는’처럼 의미가 맞는 표현을 오탐하지 않도록 했습니다. 한글 어미에 다른 문자계 어간이 섞인 경우는 재번역 신호로 분류합니다. 자동 오전·오후 교정은 영→한에서 AM·PM이 명시된 원문의 단일 시각과 번역의 시·분이 일치하고 시간대 표기가 없는 경우에 한합니다. 별도 검증 세트에서 오답 4개를 교정했고, 조정·검증 세트 전체의 정상 후보 40개는 보존했습니다. |
| **독립 Qwen 검수와 MetricX 실험** | 별도의 읽기 전용 검수 경로입니다. 자체 검증에서 같은 27줄을 봤을 때 기존 규칙 및 표본 추출의 15건에서 결합 방식의 25건으로 늘었습니다. 공개 Park & Padó 표본은 9→9건, WMT25 표본은 5→4건이었습니다. Qwen이 표시한 오류 줄 23개 가운데 오류 유형까지 맞은 건 3개였습니다. 이 결과는 검수 후보 제시에 사용하며, 인용이나 높은 모델 점수만으로 자동 재번역·덮어쓰기를 결정할 근거로 삼지 않습니다. |

더빙에서 발화 **길이 차이**와 **구간 겹침**은 별개의 지표입니다. 최근 두 영상의 동일 구간 24개에서 길이 오차 중앙값은 282ms에서 234ms로 줄었습니다. 합쳐진 사례를 포함해 다시 비교한 25구간의 발화 겹침 중앙값은 82.7%에서 82.4%로 소폭 하락했습니다. 지정 구절의 재인식은 0/4에서 4/4로 개선됐습니다. 길이·발음·정렬·청취 자연스러움의 결론을 각각 기록합니다. [실측 표와 실패 사례](reports/translation-quality-2026-12-05/report.html#audio)

## 3. 수정과 검증 순서

1. **기준 결과를 먼저 기록합니다.** 원문과 자막에 문제가 있는지 확인한 후 렌더링된 음성까지 따라갑니다. 한 구간의 버그라도 영상 전체를 재처리하기 전에 필요한 앞뒤 대사부터 재현합니다.
2. **같은 유형의 오류와 정상 대사를 함께 넣습니다.** 예를 들어 행위자·상대 뒤집힘, 부정 반전, 시간대 변환, 다른 화자, 일반 `codec`처럼 비슷하지만 정상인 대사를 포함합니다. 특정 영상 제목이나 한 예문에서만 맞는 치환은 원문·문맥을 바꿔 다시 점검합니다.
3. **담당 단계에서 변경합니다.** 기존 검수기·용어집·시각 정보를 재사용합니다. 입력 언어, 화자, `speech_onset_sec`, 사용자 교정, 명시적 용어집처럼 뒤 단계가 사용하는 정보를 보존합니다. 공용 함수를 바꿨다면 새 번역과 캐시 적중, 실시간과 일괄 중 영향받는 경로를 각각 확인합니다.
4. **같은 조건에서 전후를 비교합니다.** 같은 원음과 모델·화자·합성 설정을 쓰고, 샘플을 조정용과 별도 검증용으로 나눕니다. 사람에게 보낼 검수 줄 수를 같게 맞춰 오류 탐지·미탐·오탐을 집계합니다. 오류가 있는 줄을 골랐는지와 정확한 유형·근거를 표시했는지도 따로 기록합니다. 정상 통과 구간의 표본을 확인해 놓친 오류를 봅니다.
5. **속도와 자동 적용 범위를 같이 판단합니다.** 지연은 모델 로드, 요청당 처리 시간, 첫 자막 표시와 버퍼 스톨을 구분합니다. 합성은 발화 길이, 구간 겹침, 다음 화자 침범 및 발음을 따로 비교합니다. 검수 후보를 보여주는 결과와 사용자에게 반영되는 수정은 구분하고, 검증한 유형과 범위만 보고서에 남깁니다.

## 4. 로컬에서 재현

아래 PowerShell 명령은 저장소 루트에서 실행합니다. 기본 대조 세트는 [영·일→한 40쌍](reports/translation-quality-2026-12-05/contrast.tsv)이며 조정용 12쌍과 검증용 28쌍을 분리합니다.

```powershell
$env:HF_HUB_OFFLINE = '1'
.venv\Scripts\python.exe scripts\translation_quality_audit.py --output build\quality-maintenance\baseline.json
.venv\Scripts\python.exe -m pytest -q tests/test_auto_asr_routing.py tests/test_translation_helper.py tests/test_translation_quantities.py tests/test_quality_gate_and_auto_glossary.py tests/test_independent_review.py tests/test_tts_dubbing.py tests/test_isochronous_dubbing.py
node --test tests/test_dubbing_timing.cjs
```

위 기준 실행에서는 JSON의 `baseline`을 읽습니다. `--judge`를 생략하면 독립 검수 상태는 `unverified`입니다.

독립 검수에는 로컬 `Qwen3-4B-Instruct-2507`과 llama.cpp 런타임이 필요합니다. `--input`에 `.substream.json` 사본이나 `source`, `translation`, `source_lang`이 들어간 JSONL을 넘깁니다. `--judge-budget`은 모델에 보낼 줄 수의 상한입니다. `--apply-verified`를 추가하면 검수 JSON의 `reviewed_export`에 확정 교정이 반영된 한국어 대사 사본이 생깁니다. 검수만 실행할 때는 이 옵션 없이 확인합니다.

```powershell
.venv\Scripts\python.exe scripts\translation_quality_audit.py --input .\sample.substream.json --output build\quality-maintenance\review.json --judge --judge-budget 10
```

공개 비교를 재현할 때 `--mqm`에는 [Park & Padó TSV](https://github.com/DojunPark/multidimensional_MTE)의 `En_Ko_MQM_Quality_Scores.tsv`를, `--wmt`에는 [WMT25 Task 2 공식 배포본](https://data.statmt.org/wmt25/metrics-qetask2/)의 `Task2/mqm_generalMT2025_en-ko_KR_with_errors.json`을 사용합니다. `--metricx`에는 [MetricX 가중치와 설정](https://huggingface.co/google/metricx-24-hybrid-large-v2p6-bfloat16), [mT5 토크나이저](https://huggingface.co/google/mt5-xl)의 `spiece.model`이 들어 있는 로컬 디렉터리를 넘깁니다. 공개 표본에 Qwen 검수까지 실행하려면 `--judge --judge-public`을 함께 사용합니다. [집계 JSON](reports/translation-quality-2026-12-05/metrics.json)

더빙은 원음과 전후 WAV를 같은 기준 시각으로 놓고 아래 실행기로 비교합니다. 매니페스트는 배열이며, 각 항목에 `id`와 `source`, `before`, `after`를 넣습니다. 세 오디오 항목은 `path`와 기준점부터의 `offset`(초)을 가진 클립 배열입니다. 경로는 매니페스트 파일 기준입니다. 다음 화자 침범은 `next_onset`, 지정 발음은 `expected_phrases`와 로컬 모델 폴더를 가리키는 `--asr-model`을 제공한 경우에 검증합니다. 발음 재인식 결과는 인식기의 표기 선택에도 영향을 받으므로 중요한 사례는 청취와 함께 봅니다. [더빙 검수 실행기](../scripts/dubbing_quality_audit.py)

```powershell
.venv\Scripts\python.exe scripts\dubbing_quality_audit.py --manifest build\quality-maintenance\audio-manifest.json --output build\quality-maintenance\audio-results.json
```

실제 실시간 파이프라인 전반(ASR→번역→JS 플래너→Supertonic)을 소규모 슬라이스로 빠르게 검증할 때는 `build\audit_5x15\run_audit.py --manifest manifest_micro.json` 단축 벤치(6종 · 505.8초)를 활용할 수 있으며, 상세 지표는 [5×15분+유사영상 보고서](reports/deep-quality-5x15-2026-12-06/report.md)에 정리되어 있습니다.

### 저VRAM과 첫 자막 회귀 검증

1. 같은 오디오 트랙, ASR 프리셋, 번역 가중치·말투·용어집, 더빙 성우·배속을 고정합니다. 실제 처리 시간을 대조할 때는 저장 세션과 번역 캐시 사용 여부를 통일하고, 모델이 내려간 첫 실행과 모델 또는 프롬프트 캐시를 재사용하는 반복 실행을 따로 기록합니다.
2. 처음 자막이 표시된 시각과 첫 합성 응답을 각각 기록합니다. 재생 중에는 같은 시점의 번역·더빙 선행 버퍼와 합성 실패를 비교합니다. 버퍼 0초 관측에는 실제 발화 사이의 공백도 포함될 수 있으므로 끊김은 재생 기록과 함께 확인합니다.
3. 서버의 `gpu_layers`, `fit_target`, `np`, `c`와 최종 실행 장치를 확인합니다. `c`는 전체 컨텍스트이고 `np`는 슬롯 수입니다. 테스트에서 VRAM을 제한했다면 앱이 받은 장치 정보, llama.cpp에 준 메모리 예산, 실제 하드웨어를 함께 기록합니다. [현재 메모리 배치와 기동 조건](ARCHITECTURE.md#로컬-gguf-배치와-첫-자막-준비)
4. 같은 원음에서 첫 자막의 텍스트·시각과 번역 의미를 대조합니다. 기동 실패 경로는 저VRAM 백그라운드 시도 후 실제 번역 요청이 재시도하는지 확인합니다. [GPU 배치·버퍼 실측](reports/index9b-low-vram-2026-12-07/report.html) · [첫 자막·출력 비교](reports/index9b-startup-2026-12-07/report.html)

```powershell
$env:HF_HUB_OFFLINE = '1'
$startupChecks = @(
  'tests/test_auto_asr_routing.py::test_confident_selected_audio_overrides_incorrect_video_language'
  'tests/test_phase3_gpu_lifecycle.py::test_low_vram_warmup_after_asr_requires_headroom_and_never_spawns_cpu'
  'tests/test_llama_cpp_adapter.py::test_llama_cpp_startup_only_retries_memory_errors_on_cpu'
  'tests/test_llama_cpp_adapter.py::test_llama_cpp_first_wave_uses_negotiated_slot_count'
  'tests/test_tts_dubbing.py::test_cpu_tts_profile_maximizes_gpu_parallel_slots_without_hybrid_throttle'
)
.venv\Scripts\python.exe -m pytest -q @startupChecks
node --test tests/test_dubbing_timing.cjs
```

다음 유지보수가 재현할 수 있도록 보고서에 **영향받은 단계, 기준·변경 결과, 비교 구간·설정, 오탐·미탐, 실제 적용 범위**를 남깁니다. `build/`의 개인 작업 사본 대신 [보고서 아카이브](reports/README.md)에 공용으로 재현할 수 있는 대조 세트와 집계 결과를 연결합니다.
