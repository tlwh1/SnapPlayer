---
name: hardsub-smi-extractor
description: 영상 자체에 박혀 있는 하드섭(영자막 등)을 30fps RapidOCR로 정밀 추출해 한/영 다국어 통합 .smi 자막(KRCC+ENCC) 1종으로 생성·연동할 때 사용합니다.
---

# Hardsub SMI Extractor (30fps RapidOCR + 한/영 통합 SMI 생성)

영상 화면 하단에 구워진(Hardcoded) 자체 자막(영문 또는 한/중/영 병기 자막)을 **30fps(1프레임 단위, ~33ms 정밀도) `RapidOCR`(`PP-OCRv4 Det` + `en_PP-OCRv3 Rec`)** 로 추출하여, 영상과 같은 폴더에서 팟플레이어/SnapPlayer 등이 한국어(`.KRCC`)와 영어(`.ENCC`)를 각각 골라 보거나 동시 표시할 수 있는 **한/영 다국어 통합 `.smi` 파일 1개**를 생성합니다.

---

## 1. SnapPlayer 앱 내장 기능으로 실행 (권장)

`SnapPlayer` 앱에 하드섭 OCR 추출 및 한/영 통합 `.smi` 저장 기능이 기본 탑재되어 있습니다.

- **플레이어 상단 툴바**: `[더보기]` → `[하드섭 OCR 추출·번역]` 버튼(`#playerHardsubOcrBtn`) 클릭 시 즉시 영상의 하드섭을 30fps RapidOCR로 추출 → 문맥 번역 → 같은 폴더에 `<stem>.smi` (`.KRCC` + `.ENCC` 통합) 1종 자동 저장 및 실시간 재생
- **설정 모달(`Ctrl+,`) → `자막 소스` 탭 / 일괄 자막 탭**: `화면 하드섭(OCR) 추출 우선` 선택
- **REST API 직접 호출**:
  ```powershell
  Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:4900/api/subtitles/hardsub-ocr" `
    -ContentType "application/json" `
    -Body (@{ video_path = "C:\path\to\video.mp4"; source_lang = "en"; save_sidecar = $true } | ConvertTo-Json)
  ```
- **한국어 SMI 무번역 즉시 출력**: 같은 폴더에 통합 `.smi`(한국어 `.KRCC` 포함) 또는 외부 `.ko.smi`가 존재하면 `SnapPlayer`는 ASR과 번역(LLM)을 모두 생략하고 즉시 자막을 출력합니다. 외국어 사이드카(`.en.smi`, `.ja.smi` 등)만 있고 한국어가 없을 때는 자동 번역 후 통합 `.smi`를 저장합니다.

---

## 2. 에이전트 CLI 2단계 워크플로우 (작품 맞춤 직접 번역 시)

에이전트가 특정 세계관(예: 해리포터 등)에 맞춰 대사를 직접 정밀 번역해야 할 때는 아래 2단계 스크립트를 실행합니다.

### Step 1: 30fps 하드섭 원어 자막 및 타임스탬프 추출
```powershell
.\.venv\Scripts\python.exe .\.agents\skills\hardsub-smi-extractor\scripts\hardsub_ocr.py "<영상_절대_경로>" --lang en
# 일본어 하드섭 추출 시:
.\.venv\Scripts\python.exe .\.agents\skills\hardsub-smi-extractor\scripts\hardsub_ocr.py "<영상_절대_경로>" --lang ja
```
- 임시 작업 산출물:
  - `<stem>.<lang>.txt` (`HH:MM:SS.mmm\tTEXT`)
  - `<stem>.cues.json`

### Step 2: 작품 세계관 맞춤 한국어 번역 후 통합 SMI 생성 (중간 파일 자동 정리)
`<stem>.<lang>.txt`의 각 줄을 작품/캐릭터 말투에 맞게 한국어로 번역하여 `ko_lines.txt`로 저장한 뒤 실행합니다:
```powershell
.\.venv\Scripts\python.exe .\.agents\skills\hardsub-smi-extractor\scripts\build_smi_pack.py `
  --video "<영상_절대_경로>" `
  --ko-file "<한국어_번역_파일_경로>"
```
- 최종 산출물 (영상과 동일한 폴더, `^[0-9a-f]{8}_` 업로드 접두사가 있으면 원본 파일명 포함):
  - `<stem>.smi` (`.KRCC` 한국어 + `.ENCC`/`.JPCC` 원어 다국어 통합 SAMI 1종; Step 1 중간 파일 자동 정리)
