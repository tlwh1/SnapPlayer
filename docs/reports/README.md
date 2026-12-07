# SnapPlayer 기술 검토 · 벤치마크 아카이브 (`docs/reports/`)

SnapPlayer 개발·품질 고도화·모델 비교 벤치마크 및 검증 리포트 모음입니다. 아키텍처 개요는 [`../ARCHITECTURE.md`](../ARCHITECTURE.md), 전체 유지보수 가이드는 [`../MAINTENANCE.md`](../MAINTENANCE.md), 배포·릴리스 관리는 [`../DEPLOYMENT.md`](../DEPLOYMENT.md), 프로젝트 개요는 [`../../README.md`](../../README.md)를 참고하세요.

| 폴더 | 일자 | 주요 내용 |
| :--- | :--- | :--- |
| [품질 · 성능 최적화 전후 실측 보고서 (`HTML` / `MD`)](optimization-benchmark-2026-12-07/report.html) · ([`report.md`](optimization-benchmark-2026-12-07/report.md)) | 2026-12-07 | Track 1~5 실측 검증: 유튜브 구간 실패 캐시(-18.3%)·더빙 말투 0이탈·3줄 자막/청크 경계/홀드백 최적화(미완결 분절 -47.2%, 청크 경계 -70%, ≥1.38x -78.6%) 채택 vs 무성과 가설 3건 폐기 |
| [저VRAM 첫 자막과 Index-9B 가속 비교](index9b-startup-2026-12-07/report.html) | 2026-12-07 | GPU 예산을 제한한 RTX 4080에서 영·일 첫 자막·더빙 준비 시점과 MTP·n-gram 비교, 최종 코드 45초 검증 |
| [Index-9B 저VRAM 실행 최적화 전후 비교](index9b-low-vram-2026-12-07/report.html) | 2026-12-07 | 같은 Q4_K_M의 자동 GPU 배치, 슬롯·컨텍스트 실측, 45초 더빙 버퍼 비교 |
| [5×15분(+유사 영상) 실시간 자막·더빙 품질 딥 감사 (`HTML` / `MD`)](deep-quality-5x15-2026-12-06/report.html) · ([`report.md`](deep-quality-5x15-2026-12-06/report.md)) | 2026-12-06 | 5개 주제 15분 영어 영상+유사 경제 5분 영상의 CUDA ASR/LLM+JS 플래너+Supertonic 4단계(`Baseline→After→Final→V2`) 실측 비교 및 505.8초 타깃 단축 벤치(`V3`) 검증 |
| [주제별 단어 선택 번역 개선 전후 비교검증](topic-word-choice-2026-12-06/report.html) | 2026-12-06 | 자동차 정비·법정·게임·요리 등 다양한 주제 5분 구간 대상 `Index-Translate-9B` 주제 브리프·용어 원장·다의어 번역 품질 블라인드 비교 |
| [SnapPlayer 자막·더빙 비교검수 (2026-12-05)](translation-quality-2026-12-05/report.html) | 2026-12-05 | 고정 대조와 공개 영→한 전문가 주석에서 기존 규칙·MetricX·독립 검수 비교, 오전·오후 자동 수정, 합성음 전후 재검증 |
| [SnapPlayer 작업 트리 심층 리뷰 (2026-12-03)](snapplayer-working-tree-deep-review-2026-12-03/index.html) | 2026-12-03 | `d58371a` + 작업 트리 변경분 점검, YouTube 양방향 전환·내보내기 목록·실시간 교정 보존·혼합 언어·병합 덮어쓰기 P1/P2 재현 및 후속 수정 검증 |
| [SnapPlayer v0.5.3 심층 리뷰 (2026-12-03)](snapplayer-v0.5.3-deep-review-2026-12-03/index.html) | 2026-12-03 | `3f1903b` 로컬 후보와 공개 v0.5.2 비교, 실제 WebView2 YouTube 홈, 저장 리비전·기존 다국어 자막·GPU 번역 실측 |
| [SnapPlayer v0.5.2 심층 리뷰 (2026-12-03)](snapplayer-v0.5.2-deep-review-2026-12-03/index.html) | 2026-12-03 | 공개 태그와 `0d07d2b` 비교, 무모델 데모·교정 리비전·내보내기 재검증, GPU 번역과 Windows CI |
| [SnapPlayer 현재 버전 심층 리뷰 (2026-12-03)](snapplayer-current-deep-review-2026-12-03/index.html) | 2026-12-03 | `1ac6779` 운영 소스와 공개 `v0.5.1` 비교, 교정본 보존·실제 Chromium·다국어 7방향 GPU 측정·CI·공개 성장 점검 |
| [SnapPlayer v0.5.0 심층 리뷰 (2026-12-02)](snapplayer-v0.5.0-deep-review-2026-12-02/index.html) | 2026-12-02 | `v0.5.0` YouTube 공식 더빙·자막 선택창, 무모델/트랙 필터, 내보내기 정합성, HUD 포커스·혼용 언어 판별 심층 리뷰 (`v0.5.1` 패치 반영) |
| [SnapPlayer 번역·더빙 효율화 및 저비용 아키텍처 심층 보고서 (2026-12-02)](dubbing-translation-efficiency-2026-12-02/index.html) | 2026-12-02 | 현행 번역·더빙 방식 비평, 영어 5개 장르 실측 기반 자원 소비 해부, 최신 논문(Isochronous NMT·IndexTTS2·Supertonic·Dub-S2ST·RouteLLM)·오픈소스(VideoLingo·KrillinAI·pyvideotrans·open-dubbing) 비교 및 절감 로드맵 |
| [SnapPlayer 다국어 자막 번역 실측 리포트 (2026-12-02)](snapplayer-multilingual-2026-12-02/index.html) | 2026-12-02 | YouTube 5편·8개 번역 방향 실측, 4줄 vs 1줄 묶음 비교 및 다국어 정렬·공통 검수·일본어 말투 개선 우선순위 |
| [SnapPlayer 공개 제품 평가 · v0.3.1 (2026-12-01)](snapplayer-product-review-2026-12-01/index.html) | 2026-12-01 | 첫 사용자 온보딩·README·설치 경험 기준 공개 제품 평가 리포트 (`v0.3.2` 온보딩 개편 반영) |
| [SnapPlayer 4차 재검증 (2026-12-01)](snapplayer-app-review-4-2026-12-01/index.html) | 2026-12-01 | 1~3차 심층 리뷰 조치 항목 4차 재검증 리포트 |
| [SnapPlayer 3차 심층 리뷰 (2026-12-01)](snapplayer-app-review-3-2026-12-01/index.html) | 2026-12-01 | 아키텍처·백엔드·UI 일관성 3차 심층 리뷰 리포트 |
| [SnapPlayer 2차 심층 리뷰 (2026-12-01)](snapplayer-app-review-2-2026-12-01/index.html) | 2026-12-01 | 실시간 파이프라인·동시성·UX 2차 심층 리뷰 리포트 |
| [SnapPlayer 앱 종합 검수 리포트 (2026-12-01)](snapplayer-app-review-2026-12-01/index.html) | 2026-12-01 | 앱 전반 UX·파이프라인·일관성·기능 종합 검수 결과 |
| [SnapPlayer 앱 검수 리포트 (2026-11-24)](snapplayer-app-review-2026-11-24/index.html) | 2026-11-24 | UI/UX·실시간 파이프라인 개선 항목 및 검증 기록 |
| [P4-D·P3.1 감사·V1 Chrome 검증·UI 토글 및 RC 준비 보고서](p4d-rc-2026-11-25/report.md) | 2026-11-25 | 일본어 청크 경계(`血\|液`·`料理\|って`) 해소, P3.1 통계·배속 상한(`1.58x`)·의역 감시 정합성, 실제 Chrome WebAudio 검증·청취 샘플·UI 독립 토글·RC 계획 |
| [P4-B·V0.1·P3.1-A/B 구현 및 P4-C 오프라인 실험 완료 보고서](p4b-p31-p4c-2026-11-25/report.md) | 2026-11-25 | 일본어 단어 경계 최적화, 첫 더빙 재생 게이트/정밀 underrun 분류, 라이프사이클 분리, 폐루프 의미·배속·마감 안전성 보강 및 P4-C 오프라인 실험 결과 |
| [V0 계측·2×2 E2E 및 P4-A 일본어 ASR 진단 보고서](v0-p4a-2026-11-25/report.md) | 2026-11-25 | V0 4종 라이프사이클 검증, 6회 2×2 E2E 비교, 일본어 3편 경계·음향 오인식 단계별 원인 진단 및 P3.1/P4-B/C 권장 범위 |
| [Phase 1~3 실전 유튜브 E2E 결과보고서](closed-loop-e2e-2026-11-25/report.md) | 2026-11-25 | 임의 영·일 유튜브 2편 Before/After E2E 실측, 4단계 적응 제어 전이 및 폐루프 더빙 축약 실증 |
| [TED 지연 원인과 자동 반말 더빙 검증](youtube-auto-register-2026-11-25/followup.html) | 2026-11-25 | 9B 서버 처리량과 단계별 시간, 친구 대화 두 편의 실제 더빙, 조미료 동음이의어·조사·화자 표기 교정 |
| [유튜브 자동 말투와 일본어 인식 전후 비교](youtube-auto-register-2026-11-25/report.html) | 2026-11-25 | 영어 2편·일본어 1편의 5분 구간, 9B 자동 말투·Whisper 용어 반복·M3 더빙 비교 및 청취 샘플 |
| `substream-studio-review-2026-11-16/` | 2026-11-16 | 초기 아키텍처·프론트엔드 전수 감사 리포트 (`substream-studio-deep-review.html`) |
| `substream-studio-improvements-2026-11-16/` | 2026-11-16 | 4B 모델 퇴출 검증, E2B/Moonshine/ASR 벤치마크, 적용 리포트 (`implementation-report.html`, `low-spec-model-experiments.html`, `benchmark-comparison.html`) |
| `substream-studio-recovery-2026-11-18/` | 2026-11-18 | 실제 모델 복구 및 실행 검증 기록 (`verify_real_models.py`, `verification.json`) |
| `substream-studio-review-2026-11-18/` | 2026-11-18 | ASR 비교 및 아키텍처 심층 리뷰 리포트 (`substream-studio-technology-review.html`) |
| `realtime-dubbing-ecosystem-2026-11-18/` | 2026-11-18 | 실시간 영상 번역·AI 더빙 상용 앱·오픈소스·논문(2023~2026) 심층 조사 및 SnapPlayer 비교 보고서 (`realtime-dubbing-deep-research.html`) |
| `tts-benchmark-2026-11-19/` | 2026-11-19 | 다국어 TTS 4종 비교 벤치마크(`Edge-TTS` vs `Supertonic-3` vs `Qwen3` vs `CosyVoice3`, `tts-comparison-report.html` + 샘플 오디오) |
| `index-translate-9b-2026-11-22/` | 2026-11-22 | `Index-Translate-9B (Q4_K_M / Q8_0)` vs `Gemma-3 12B` · `E2B` 한/영/중 번역 품질·속도 비교 벤치마크 (`index-translate-9b-comparison.html`) |
| `realtime-pipeline-optimization-2026-11-24/` | 2026-11-24 | 실시간 감상 파이프라인 전반 최적화(HTDemucs 20× 보컬 분리, Index-Translate 9B 고속 번호 모드·6슬롯 웨이브, CAM++ 선비교, 벡터 WSOLA·Supertonic 2슬롯) 3분 Before/After 벤치마크 리포트 |
