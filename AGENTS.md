# SnapPlayer 에이전트 내부 운영 규약 (배포본 미포함)

이 파일은 SnapPlayer 개발 에이전트가 매 세션 자동으로 참고하는 **내부 장기 기억 문서**입니다.  
[`scripts/build_dist.py`](scripts/build_dist.py)의 배포 대상에 포함되지 않으므로 최종 사용자 배포 ZIP에는 포함되지 않습니다.

---

## 자동 버전 업그레이드 체계 (SemVer `MAJOR.MINOR.PATCH`)

사용자가 버전을 명시하지 않더라도, 아래 기준에 따라 **매 커밋마다 기계적으로 올리지 않고 릴리스 단위로** 자동 승격 여부를 판단합니다.

### 1. 언제 올리는가 (릴리스 배치 원칙)
- 작업 도중 중간 수정·단일 파일 편집·테스트 보강만으로는 버전을 올리지 않습니다.
- **실제 릴리스 묶음 시점** — 즉 (1) 사용자가 수동으로 요청한 릴리스 아카이브 생성·게시, (2) 의미 있는 버그수정·기능 묶음이 마감되는 시점에 직전 태그(`git describe --tags --abbrev=0`) 대비 누적 변경을 기준으로 승격합니다. (로컬 별도 배포 폴더 미러링은 폐기되어 수행하지 않습니다.)
- **배포·ZIP 자동 생성 금지 (사용자 지시)**: `scripts/build_dist.py` 스테이징 빌드나 `--zip` 아카이브 생성은 **사용자가 수동으로 명시 요청하지 않는 한 실행하지 않습니다.**
- **공개 태그 불변 원칙**: 이미 GitHub Release에 공개된 `vX.Y.Z` 자산의 바이너리/ZIP 해시가 바뀌는 코드 수정이 포함되면 동일 `vX.Y.Z` 태그를 덮어쓰지 않고 최소 `PATCH` (`+0.0.1`)를 올려 새 버전으로 배포합니다.

### 2. 얼마나 올리는가 (`0.x.y` 기준)

| 등급 | 판단 기준 | 예시 |
| :--- | :--- | :--- |
| **유지 (Bump 생략)** | 배포 결과물(`build_dist.py` 출력)에 영향이 없는 변경 | 테스트 추가/안정화, CI 설정, 개발자용 내부 문서·리포트 정리 |
| **`PATCH` (`+0.0.1`)** | 안정성·동시성·버그 수정 묶음, 리뷰 P1/P2 해결, 런처·설치기 보완, 소규모 UI/옵션 개선 | 리뷰 피드백 일괄 반영, 백업/DB 레이스 수정, 배포 스크립트 가드 보완 |
| **`MINOR` (`+0.1.0`)** | 사용자 체감 신규 기능군·워크플로우·대규모 구조 개편 묶음 | 새 AI 엔진/파이프라인, PyWebView/OAuth/배치 스튜디오 등 신규 화면·기능군, 다국어 체계 도입 |
| **`MAJOR` (`+1.0.0`)** | `1.0.0` 정식 GA 전환 또는 저장 포맷·외부 API의 하위 호환 파괴 변경 | **반드시 사용자 사전 확인 후 수동 승인 시에만 승격** |

### 3. 버전 반영 체크리스트
1. **SSOT 갱신**: `pyproject.toml`의 `[project] version` 변경 (`config.APP_VERSION` → API/UI 자동 반영, 코드 내 버전 하드코딩 금지).
2. **릴리스 문서 동기화**: `CHANGELOG.md` 상단 새 버전 섹션 추가, `README.md` / `README.ko.md` / `README.ja.md` / `docs/SETUP.md` 버전 배지 및 `docs/DEPLOYMENT.md` 예시 최신화.
3. **검증 및 게시**: 로컬 JS/Python 오프라인 전수 테스트 및 `SnapPlayer CI` 통과 확인 (배포 스테이징/`--zip` 빌드 및 태그 푸시/`gh release create`는 **사용자 수동 요청 시에만** 실행).

---

## 자막 · 더빙 품질 유지보수

- ASR, 번역, TTS 발음, 더빙 타이밍을 수정하기 전에 [자막·더빙 품질 유지보수](docs/QUALITY_MAINTENANCE.md)에서 증상에 해당하는 단계와 담당 코드를 확인합니다.
- 실제 선택된 원음부터 원문·번역·TTS 입력·합성음·플레이어 출력까지 대조해 최초로 어긋난 단계를 수정합니다. 같은 유형의 오답과 정상 사례를 함께 비교하고 사용자 교정과 명시적 용어집을 우선합니다.
- [비교검수 보고서](docs/reports/translation-quality-2026-12-05/report.html)의 실측 범위를 유지합니다. 독립 Qwen·MetricX는 검수 후보를 찾는 실험 경로이며, 자동 수정은 원문 근거로 검증된 유형별로 판단합니다.
- 저VRAM 배치나 첫 자막 최적화는 모델과 원음을 고정한 상태에서 첫 자막·합성 응답·재생 중 버퍼를 각각 비교합니다. 실물 GPU와 GPU 예산을 제한한 시험을 구분해 기록합니다. [저VRAM 회귀 검증](docs/QUALITY_MAINTENANCE.md#저vram과-첫-자막-회귀-검증)

---

## YouTube 광고 · 재생 지연 회귀 대응

내장 YouTube에서 **광고 차단 프로그램 경고창**, 광고 영상·검은 광고 대기 화면, 건너뛰기 실패, 초기 2~4초 버퍼링 또는 필터 변경 뒤 재생 중단이 발생하면 [`snapplayer-youtube-ad-triage`](.agents/skills/snapplayer-youtube-ad-triage/SKILL.md)를 먼저 읽고 적용합니다. 경고창과 초기 재생 지연은 각각의 기준으로 재현하고, [YouTube 유지보수 기록](docs/MAINTENANCE.md#내장-youtube-광고-차단-경고와-초기-재생-지연)에 확인 범위를 남깁니다.

---

## 개발자 전용 로컬 관제 대시보드 (배포본 미포함)

- **원클릭 실행**: [`open_dev_dashboard.bat`](open_dev_dashboard.bat) (`http://127.0.0.1:4988/`, 외부 `Origin` 차단, 1화면 무스크롤 요약 + 아코디언 상세 펼치기)
- **정적 스냅샷 갱신**: `.venv\Scripts\python.exe scripts\dev_dashboard.py --snapshot build\dev-dashboard\index.html`
- **포함 범위**: CI 통과 내역, 14일 오너 전용 Traffic(조회/클론/유입), 릴리스 다운로드, GitHub Issues, Pages 헬스, 로컬 워크스페이스 및 실행 중 앱(`:4900`) 상태, 빠른 작동 검사 버튼(`POST /api/run-checks`). [`scripts/build_dist.py`](scripts/build_dist.py) 배포 패키지에는 포함되지 않습니다.
