# [보관용 아카이브] Google OAuth 정식 심사 통과 가이드 (SnapPlayer)

> [!NOTE]
> **v0.5.3부터 폐기됨**: Google OAuth PKCE 구독 피드 백엔드(`api/routers/youtube_account.py`, `core/service/youtube_subscription_feed.py`)는 내장 Edge WebView2 **인라인 `YouTube 홈`** 단일 스테이지 통합으로 대체되어 제거되었습니다. 이 문서는 기존 GitHub Pages·콘솔 심사 기록 보관용으로만 유지됩니다.

Google Cloud Console(`snapplayer-516311`)의 브랜딩·스코프·앱 정보는 아래 공개 URL 및 문서를 기준으로 구성되었습니다. 전체 GitHub Pages 및 릴리스 절차는 [`DEPLOYMENT.md`](./DEPLOYMENT.md)를 함께 참고하세요.

## 1. GitHub Pages 공개 활성화 (최초 1회)

Google OAuth 심사를 제출하기 전에 아래 URL들이 실제로 `200 OK`로 열려야 합니다.

1. 현재 변경사항(`docs/index.html`, `docs/privacy.html`, `docs/terms.html`, `docs/assets/snapplayer-logo-120.png`)을 GitHub(`origin/main`)에 push 합니다.
2. GitHub 저장소(`https://github.com/tlwh1/SnapPlayer`) → **Settings → Pages**:
   - **Source**: `Deploy from a branch`
   - **Branch**: `main` / `/docs` 선택 후 **Save**
3. 약 1~2분 뒤 아래 주소가 정상 열리는지 확인합니다:
   - 홈페이지: `https://tlwh1.github.io/SnapPlayer/`
   - 개인정보처리방침: `https://tlwh1.github.io/SnapPlayer/privacy.html`
   - 서비스 약관: `https://tlwh1.github.io/SnapPlayer/terms.html`

## 2. Google Search Console 도메인 소유권 확인

Google OAuth 심사 시 `tlwh1.github.io` 소유권 확인이 필요합니다.

1. [Google Search Console](https://search.google.com/search-console) 접속 → **URL 접두어**에 `https://tlwh1.github.io/SnapPlayer/` 입력
2. 확인 방법 중 **HTML 태그** 선택 후 `<meta name="google-site-verification" content="..." />` 복사
3. `docs/index.html` 상단 주석 자리에 해당 `<meta>` 태그를 붙여넣고 commit & push → Search Console에서 **확인** 클릭

> 참고: 현재 공개 문서와 브랜딩 지원 이메일은 `tlwh11@gmail.com`으로 구성되어 있습니다. 향후 공용 지원 주소로 분리하고 싶다면 [Google Groups](https://groups.google.com)에서 지원 그룹 이메일을 생성해 교체할 수 있습니다.

## 3. 인증 센터(Verification Center) 스코프 사유 영문 템플릿

Google 인증 센터에서 `https://www.googleapis.com/auth/youtube.readonly` 요청 사유를 물을 때 아래 문구를 그대로 복사해 입력할 수 있습니다:

> SnapPlayer is a local Windows desktop media player and AI subtitle studio. Connecting a Google account is optional. When a user clicks "Connect Google Account" in YouTube Explorer -> Subscriptions, SnapPlayer uses `https://www.googleapis.com/auth/youtube.readonly` solely to fetch the user's channel display name and their subscribed YouTube channels (channel ID, title, avatar) to display recent uploads inside the local desktop UI. OAuth tokens are encrypted locally using Windows DPAPI and are never transmitted to any developer or third-party server.

## 4. 심사 제출용 데모 영상(YouTube 일부공개) 촬영 체크리스트

1. SnapPlayer 실행 → **YouTube 탐색 → 내 구독 → Google 계정으로 연결** 클릭
2. 열린 브라우저의 **주소창 전체(`accounts.google.com/...` 및 `client_id=...` 파라미터 포함)** 와 **"SnapPlayer" 동의 화면** 이 선명히 보이도록 녹화
3. 권한 허용 후 SnapPlayer로 돌아와 **구독 채널 목록 및 최신 영상이 로드되는 화면**까지 촬영해 YouTube 일부공개(Unlisted)로 업로드 후 링크 제출
