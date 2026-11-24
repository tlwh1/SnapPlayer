# 실시간 자막 · 음성 · 보컬 제거 파이프라인 최적화 벤치마크 리포트 (2026-11-24)

## 1. 측정 환경 및 조건

- **하드웨어**: AMD Ryzen 7 7800X3D (8C/16T) · NVIDIA GeForce RTX 4080 (16GB VRAM) · Windows 11
- **대상 영상**: `https://youtu.be/ldxFjLJ3rVY` (*3Blue1Brown — How (and why) to take a logarithm of an image*, 영어) 초반 3분 (`00:00~03:00`, 180초)
- **측정 설정 (주력 실사용 구성)**:
  - 인식·자막 소스: `AI인식` (`auto` → `VoxLingua107 ONNX LID` → `Parakeet-TDT 0.6B v3 INT8 ONNX`)
  - 번역 모델·말투: `IndexTeam/Index-Translate-9B-GGUF` (`Q4_K_M`, `llama-server` CUDA `-np 6`) + `반말 (casual)` + `Selective Quality Gate` + `Auto Glossary`
  - 화자·성별 분석: `gender_fixed` (`WeSpeaker CAM++` + `w2v2-L-robust-6`)
  - AI 더빙: `Supertonic-3` (`M3`, `1.08x`)
  - 보컬 제거: `auto` (`HTDemucs v4` 롤링 청크 `18s → +40s → +60s → tail`)

---

## 2. RTX 4080 로컬 음원 분리 모델 3종 실측 비교

실시간 감상 시 GPU ASR / 번역 LLM과 VRAM·연산 경합 없이 1배속 재생을 압도하기 위해 로컬에 설치된 3종 모델을 직접 실측했습니다.

| 모델 (`data/models/vocal_separation/`) | 30초 / 60초 추론 | 실시간 배속 (RTF) | 모델 로드 | 피크 VRAM | 상주 VRAM |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `BS-RoFormer` (`overlap=2`, 기존 기본값) | 4.0s (30s) | ~7.5× *(경합 시 ~1~3×)* | 4.0s | 1,587 MB | 629 MB |
| `MDX23C-8KFFT-InstVoc_HQ` (`bs=4, ov=2`) | 2.20s (30s) | 13.6× | 1.1s | 3,292 MB | 439 MB |
| **`HTDemucs v4` (`shifts=0, ov=0.1`, FFmpeg 파이프)** | **3.07s (60s)** | **19.6×** | **0.39s** | **759 MB** | **~80 MB** |

- `HTDemucs v4`를 `auto` 최우선 백엔드로 승격(`b7b109b`)하고, 매 리비전 불변 파일(`instrumental_partial_r{rev}.m4a`)로 Windows 스트리밍 중 `WinError 32` 파일 잠금에 의한 18초 롤링 중단을 원천 차단했습니다.

---

## 3. 초반 3분 파이프라인 Before vs After 실측 결과 (`52fc7da`)

동일한 180초 오디오 클립과 동일한 벤치마크 하니스에서 캐시 미사용(`use_translation_cache=False`, `use_saved_state=False`) 조건으로 측정했습니다.

| 측정 항목 | BEFORE | AFTER | 개선율 |
| :--- | ---: | ---: | ---: |
| **자막 파이프라인 3분 전체 E2E** (56 → 57문장) | **80.39초** | **38.34초** | **-52.3% (2.10×)** |
| └ 9B 번역 총 소요 (`translate_sec`) | 40.75초 | **20.01초** | **-50.9% (2.04×)** |
| └ ASR·화자 포함 스트림 (`asr_sec`, 청크 수) | 67.10초 (7회) | **19.58초 (3회)** | **-70.8%** |
| └ TTFS (첫 자막 도달) | 7.93초 | **7.46초** | -5.9% |
| **Supertonic3 TTS — WSOLA 배속 처리** (57문장) | **9.78초** | **1.25초** | **-87.3% (7.86×)** |
| **Supertonic3 TTS — 첫 음성 (TTFA)** | 549.1 ms | **460.6 ms** | **-16.1%** |
| **Supertonic3 TTS — 3분 전체 (순차 1스레드)** | 36.59초 (653ms/문장) | **32.27초 (566ms/문장)** | -11.8% |
| **Supertonic3 TTS — 3분 전체 (실제 프론트 2슬롯 병렬)** | 36.59초 *(직렬 뮤텍스)* | **19.61초 (344ms/문장)** | **-46.4% (1.87×)** |
| **보컬 제거 HTDemucs — 1단계 선행 (0~18초)** | 3.67초 | **2.31초** | **-37.1%** |
| **보컬 제거 HTDemucs — 3분 전체 롤링** | 11.96초 (15.1×) | **10.92초 (16.5×)** | 16.5× 실시간 |

---

## 4. 핵심 최적화 항목 요약

1. **번역 `Index-Translate 9B` 고속 번호 모드 & 4문장 그룹 (`llama_cpp_adapter.py`, `registry.py`)**:
   - Qwen3.5 템플릿에서 반복 발생하던 `llama-server` `peg-native 500` 오류 및 6문장 슬롯 컨텍스트 분할(`6→3→1`)을 제거(`prefer_plain_numbered=True`, `group_size<=4`).
2. **3분 선행 모드(`lookahead_3m`) 6슬롯 GPU 병렬 웨이브 해금 (`live_player_service.py`)**:
   - 초반 2청크(`0~48초`) 확보(`ahead_sec >= 40s`) 후 잔여 구간을 일괄 Parakeet + 6슬롯 병렬 번역 웨이브로 처리.
3. **온라인 화자·성별 분류 `CAM++` 선비교 (`speaker_diarizer.py`, `speaker_gender_classifier.py`)**:
   - 고속 `WeSpeaker CAM++`(~12ms)을 먼저 추출해 확립된 동일 화자(`sim>=0.72`, 음향 F0 일치)는 `210ms` `w2v2-L` 중복 추론을 생략하고, `w2v2` 입력 윈도우 상한을 `3.0초`로 조정.
4. **WSOLA C/SIMD 벡터화 & Supertonic 2-슬롯 동시 추론 (`time_stretch.py`, `supertonic_adapter.py`)**:
   - `np.cumsum` + `np.correlate(..., mode="valid")`로 WSOLA 탐색을 벡터화하고, 8코어+ CPU에서 2-슬롯 세마포어로 프리페치 병렬화.
5. **Parakeet v3 ONNX 물리 코어 스레드 정렬 (`parakeet_adapter.py`)**:
   - `intra_op_num_threads = min(8, max(4, cpu // 2))`, `inter_op_num_threads = 1` 명시.
