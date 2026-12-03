# SnapPlayer 에이전트 내부 운영 규약 (배포본 미포함)

이 파일은 SnapPlayer 개발 에이전트가 매 세션 자동으로 참고하는 **내부 장기 기억 문서**입니다.  
[`scripts/build_dist.py`](scripts/build_dist.py)의 배포 대상에 포함되지 않으므로 최종 사용자 배포 ZIP에는 포함되지 않습니다.

---

## 자동 버전 업그레이드 체계 (SemVer `MAJOR.MINOR.PATCH`)

사용자가 버전을 명시하지 않더라도, 아래 기준에 따라 **매 커밋마다 기계적으로 올리지 않고 릴리스 단위로** 자동 승격 여부를 판단합니다.

### 1. 언제 올리는가 (릴리스 배치 원칙)
- 작업 도중 중간 수정·단일 파일 편집·테스트 보강만으로는 버전을 올리지 않습니다.
- **실제 릴리스 묶음 시점** — 즉 (1) GitHub Release 아카이브 생성·게시, (2) 의미 있는 버그수정·기능 묶음이 마감되는 시점에 직전 태그(`git describe --tags --abbrev=0`) 대비 누적 변경을 기준으로 승격합니다. (로컬 별도 배포 폴더 미러링은 폐기되어 수행하지 않습니다.)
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
3. **검증 및 게시**: 로컬 JS/Python 오프라인 전수 테스트 및 `SnapPlayer CI` 통과 확인 → 필요 시 `scripts/build_dist.py --target build\SnapPlayer-v<VER>-stage --clean --zip build\SnapPlayer-v<VER>-win64-src.zip --no-oauth` 빌드 → 새 태그 `v<VER>` 푸시 및 `gh release create v<VER>` 게시.

---

## YouTube 광고 · 재생 지연 회귀 대응

내장 YouTube에서 광고 영상이나 검은 광고 대기 화면이 다시 나오거나, 건너뛰기가 실패하거나, 광고 필터 사용 시 본영상 시작까지 2~4초 이상 지연·버퍼링 스톨이 발생하거나, 광고 필터 변경 뒤 본영상 재생이 멈추면 [`snapplayer-youtube-ad-triage`](.agents/skills/snapplayer-youtube-ad-triage/SKILL.md)를 먼저 읽고 적용합니다.

---

## 개발자 전용 로컬 관제 대시보드 (배포본 미포함)

- **원클릭 실행**: [`open_dev_dashboard.bat`](open_dev_dashboard.bat) (`http://127.0.0.1:4988/`, 외부 `Origin` 차단, 1화면 무스크롤 요약 + 아코디언 상세 펼치기)
- **정적 스냅샷 갱신**: `.venv\Scripts\python.exe scripts\dev_dashboard.py --snapshot build\dev-dashboard\index.html`
- **포함 범위**: CI 통과 내역, 14일 오너 전용 Traffic(조회/클론/유입), 릴리스 다운로드, GitHub Issues, Pages 헬스, 로컬 워크스페이스 및 실행 중 앱(`:4900`) 상태, 빠른 작동 검사 버튼(`POST /api/run-checks`). [`scripts/build_dist.py`](scripts/build_dist.py) 배포 패키지에는 포함되지 않습니다.
