---
name: snapplayer-youtube-ad-triage
description: SnapPlayer Windows 내장 YouTube의 광고 영상, 검은 광고 대기 화면, 건너뛰기 실패, 광고 필터 적용 후 본영상 재생 오류를 재현하고 수정합니다. 공개 필터 규칙과 Chromium 대조 검증을 사용합니다.
---

# SnapPlayer YouTube 광고 회귀 대응

본영상이 원래 위치와 배속으로 재생되도록 고친다. 광고 영상이 검게 가려져도 노란 타임라인, 카운트다운, `광고 숨김`, `건너뛰기`가 남으면 광고 대기는 계속된 것이다.

## 조사

1. 내장 WebView2인지, 일반 영상·라이브·Shorts인지, 첫 진입·추천 영상 클릭·재개 중 언제 발생하는지 확인한다. 광고 타이머와 건너뛰기 상태를 기록한다. 실행 중인 Windows 런처가 새 스크립트를 이미 등록했는지도 확인한다. 내장 스크립트는 자식 WebView2의 문서 생성 시 등록된다.
2. 프로젝트 루트의 `desktop_app.py`에서 `_install_youtube_ad_request_filter`(`/instream/ad_status.js` 포함)와 `_YT_HOME_INJECT_JS` 안의 `installPlayerAdFilter`, `filterPlayerBody`, `installAdDisplayFilter`, `installSabrDelayRecovery`, `isPlayerRequest`, `advanceSeparateAd`를 읽는다. `toggle_ad_filter`와 `ui/modules/channel-library.js`의 **필터 없이 다시 시도**는 같은 내장 창에서 대조하는 경로다. 일반 Chrome에 설치한 AdGuard는 내장 WebView2에 자동으로 적용되지 않는다.
3. 새 광고 형식이면 현재 공개 규칙에서 재생 응답의 진입점, 제거하는 필드, 라이브·프리미어 예외를 찾아 대조한다. 규칙을 그대로 묶어 배포하기 전에 SnapPlayer에 필요한 범위를 확인한다. [AdGuard Scriptlets](https://github.com/AdguardTeam/Scriptlets) · [AdGuard Filters](https://github.com/AdguardTeam/AdguardFilters) · [uBlock Origin Quick Fixes](https://github.com/uBlockOrigin/uAssetsCDN/blob/main/filters/quick-fixes.txt)

## 증상별 대응

| 증상 | 우선 확인 | 합격 조건 |
| --- | --- | --- |
| 검은 화면과 광고 타이머가 남음 | 재생 응답의 광고 슬롯과 광고 전용 요청 | 본영상의 스트림과 자막 데이터가 남고 광고 슬롯이 재생 전에 제거됨 |
| 추천 영상이나 재생목록 전환에서 광고가 나옴 | `/get_watch`, `/resolve_url`, `/watch`, `/playlist` 응답과 중첩·배열의 `playerResponse` | 같은 응답 배열의 다른 항목이 유지됨 |
| `fetch`를 필터링해도 광고가 나옴 | 초기 `ytplayer.config`, XHR, 기존 `fetch` 참조의 `Response.json()`, 직접 `JSON.parse` | 실제로 놓친 읽기 경로에서도 광고 필드만 제거됨 |
| 건너뛰기 버튼이 떠도 계속 재생됨 | 광고 상태에서 버튼 이름·클래스·활성화 시점과 재시도 | 첫 클릭이 무시되는 경우 다시 시도하며 광고 링크나 일반 재생 버튼을 누르지 않음 |
| 건너뛰기 없는 광고가 남음 | 본영상과 별도 미디어 타임라인인지 확인 | 분리된 광고만 끝으로 이동하고 본영상 배속·음소거가 복원됨 |
| 본영상 시작까지 2~4초 초기 대기(버퍼링/알림) | `videoplayback?rn=1` 소용량(`backoffTimeMs`) 응답 및 `onSnackbarMessage`·`installSabrDelayRecovery`·`/instream/ad_status.js` 가드 | `params` 폴백(`eAFgAQ` 등)으로 즉시 본영상 재요청되며, 라이브·로그인 필요·프리미어·무필터 재시도는 건드리지 않음 |

- 네트워크 차단은 광고 전용 호스트와 경로에 한정한다. `googlevideo.com`은 본영상에도 사용될 수 있다.
- 응답 변경 시 본영상 스트림·자막·재생 가능 상태와 HTTP 상태를 보존한다. `Response`의 `clone()`·`bodyUsed`, XSSI 접두사도 확인한다. 직접 JSON 파싱에서는 플레이어 데이터의 형태가 확인되지 않는 응답이나 사용자 지정 `reviver`가 있는 호출의 동작을 보존한다.
- 광고 상태 표시만으로 본영상 시간축을 이동시키지 않는다. 분리된 광고 미디어라고 확인할 수 있는 경우에만 탐색·가속을 사용한다. 광고가 본영상 스트림과 결합되어 있으면 구분이 가능한지 먼저 확인한다.
- `Array.prototype.push`·`Promise.prototype.then`·`Node.prototype.appendChild` 같은 고빈도 전역 훅이나 문서 전체 노드별 `querySelectorAll` 순회를 피해 일반 재생·피드 렌더링 지연을 유발하지 않는다.

## 검증과 기록

- 같은 입력으로 기존·수정 결과를 비교한다. 일반 재생 응답, 중첩된 사전 로딩 응답, 기존 `fetch` 참조로 읽은 응답, 직접 JSON 파싱 중 재현과 관련된 경우를 포함한다. 광고 필드 제거와 함께 본영상·자막 정보, 범위 밖 응답 보존을 확인한다.
- 루트에서 `node --test tests/test_channel_library_ui.cjs`와 `.venv/Scripts/python.exe -m pytest -q tests/test_desktop_app.py -k youtube`를 실행한다. 실제 Chromium 비교에는 임시 프로필과 합성 응답을 사용한다. 실제 YouTube 재생을 검증했다면 사용한 재생 경로와 관찰한 결과를 따로 기록한다.
- 2026-12-04 로컬 Chromium 비교에서는 합성 응답 4개 경로 중 광고 슬롯 제거가 2개에서 4개로 늘었다. 새로 통과한 경로는 기존 `fetch` 참조의 `Response.json()`과 직접 JSON 파싱이었다. 테스트에는 사용자의 실제 YouTube 광고가 포함되지 않았다.
- 2026-12-04 실제 YouTube SPA 계측(`youtube.com/results` → `/watch` 클릭)에서 광고 슬롯 제거 후 첫 SABR 요청(`rn=1`)이 128B 백오프 스톨을 받으며 `onSnackbarMessage`("동영상 끊김 현상이 발생하나요?")와 함께 ~4초 강제 대기하던 문제를 `installSabrDelayRecovery` + `/instream/ad_status.js` 200 응답으로 해결했다(`video2_warm` `4,489ms → 1,939ms`, `video1_cold` `3,115ms`, `sawAd: false`; 합성 벤치 `fetchAdsMs` `4.4ms → 2.0ms`, `domScriptMs` `29.28ms → 9.36ms`, JS 15건·Python 20건 통과).
- 결과에 최초 재현 조건, 변경한 경로, 통과한 검사, 실제 YouTube에서 확인한 범위를 남긴다. 새 회귀가 재현되면 관련 테스트와 이 스킬의 판단 기준을 갱신한다.
