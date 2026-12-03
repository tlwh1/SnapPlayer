"""프론트엔드 디자인 토큰 통일성 · 폰트 번들 · 이모지/하드코딩 회귀 방지 테스트."""

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parent.parent
UI_DIR = ROOT / "ui"


def _strip_css_comments(css_text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)


def test_tokens_css_and_local_font_exist_and_loaded_first() -> None:
    tokens_path = UI_DIR / "tokens.css"
    font_path = UI_DIR / "vendor" / "fonts" / "PretendardVariable.woff2"
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")

    assert tokens_path.is_file(), "ui/tokens.css 파일이 필요합니다."
    assert font_path.is_file() and font_path.stat().st_size > 100_000, "로컬 PretendardVariable.woff2 폰트가 필요합니다."

    tokens_pos = index_html.find("/static/tokens.css")
    style_pos = index_html.find("/static/style.css")
    assert tokens_pos != -1 and style_pos != -1, "index.html에 tokens.css와 style.css 링크가 모두 있어야 합니다."
    assert tokens_pos < style_pos, "tokens.css는 style.css보다 먼저 로드되어야 합니다."


def test_style_css_has_no_hardcoded_color_literals() -> None:
    for css_name in ("style.css", "channel-library.css"):
        css_text = (UI_DIR / css_name).read_text(encoding="utf-8")
        code_only = _strip_css_comments(css_text)

        hex_matches = re.findall(r"#[0-9a-fA-F]{3,8}\b", code_only)
        rgb_matches = re.findall(r"rgba?\(\s*\d+", code_only)

        assert not hex_matches, f"{css_name}에 하드코딩 hex 색상이 남아있습니다: {hex_matches[:10]}"
        assert not rgb_matches, f"{css_name}에 하드코딩 rgb/rgba 숫자가 남아있습니다: {rgb_matches[:10]}"
        assert "Pretendard" not in code_only, f"{css_name}의 font-family는 var(--font-sans) 토큰을 사용해야 합니다."


def test_ui_has_no_slop_emojis_and_keeps_empty_stage_actions() -> None:
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    app_js = (UI_DIR / "app.js").read_text(encoding="utf-8")

    slop_emojis = set("📋📁🗂✨🎤📄🎞⚡🚀💎🔊🔇🎵⚙📦🎬🧹🗑🔍💬📚🎙🌐💡📂")
    found_in_html = sorted({ch for ch in index_html if ch in slop_emojis})
    assert not found_in_html, f"index.html에 이모지 장식이 남아있습니다: {found_in_html}"

    for elem_id in ("emptyBrowseBtn", "emptyPasteBtn"):
        assert f'id="{elem_id}"' in index_html, f"빈 화면 액션 버튼 #{elem_id} 이 index.html에 있어야 합니다."
        assert elem_id in app_js, f"#{elem_id} 이벤트 바인딩이 app.js에 있어야 합니다."
    assert 'id="emptySampleBtn"' not in index_html, "3분 샘플 버튼(#emptySampleBtn)은 폐기되어야 합니다."
    assert 'id="emptyDemoBtn"' not in index_html, "샘플 체험 버튼(#emptyDemoBtn)은 폐기되어야 합니다."
    assert 'id="loadSampleBtn"' not in index_html, "3분 샘플 메뉴(#loadSampleBtn)는 폐기되어야 합니다."


def test_dynamic_hud_buttons_lock_width_to_prevent_layout_shift() -> None:
    style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    tts_dubber_js = (UI_DIR / "tts-dubber.js").read_text(encoding="utf-8")

    # 동적 라벨 변경 시 좌우 흔들림 방지를 위한 고정폭 선언 검증
    for selector in (
        r"\.cp-cc-toggle-btn\s*\{[^}]*\bwidth\s*:",
        r"#liveHudSpeedBtn\s*\{[^}]*\bwidth\s*:",
        r"\.cp-tts-switch\s*\{[^}]*\bmin-width\s*:",
        r"\.quick-profile-btn\s*\{[^}]*\bwidth\s*:",
    ):
        assert re.search(selector, style_css, flags=re.S), f"고정폭 레이아웃 시프트 방지 규칙이 누락되었습니다: {selector}"
    assert re.search(r'id="liveHudTtsLabel"[^>]*>한국어 더빙<', index_html)

    # HUD 더빙 상태 라벨은 5자 이하의 균일한 짧은 문자열을 유지해야 함
    _, _, tail = tts_dubber_js.partition("function resolveMinimalDubHudState")
    assert tail, "resolveMinimalDubHudState 함수를 찾을 수 없습니다."
    hud_body = tail.split("\n  const EDGE_TTS_CANONICAL", 1)[0]
    labels = re.findall(r'text:\s*"([^"]+)"', hud_body)
    assert len(labels) >= 5, f"HUD 상태 라벨 목록을 추출하지 못했습니다: {labels}"
    assert all(len(lbl) <= 5 for lbl in labels), f"HUD 더빙 상태 라벨은 짧게 유지되어야 합니다: {labels}"


def test_player_only_ui_and_simplified_settings_structure() -> None:
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    app_js = (UI_DIR / "app.js").read_text(encoding="utf-8")

    # 일괄 자막 UI 제거 및 공용 미디어 I/O 모듈 분리 확인
    assert 'id="tabBatchBtn"' not in index_html, "#tabBatchBtn 은 UI에서 제거되어야 합니다."
    assert 'id="batchWorkspace"' not in index_html, "#batchWorkspace 는 UI에서 제거되어야 합니다."
    assert "batch-studio.js" not in index_html, "batch-studio.js 로드는 index.html에서 제거되어야 합니다."
    assert "/static/modules/media-io.js" in index_html, "공용 media-io.js 모듈이 index.html에 로드되어야 합니다."
    assert (UI_DIR / "modules" / "media-io.js").is_file(), "ui/modules/media-io.js 파일이 존재해야 합니다."

    # 설정 탭과 연결된 패널 확인
    for tab_id in ("general", "dubbing", "advanced", "shortcuts", "about"):
        assert f'data-settings-tab="{tab_id}"' in index_html, f"설정 탭 {tab_id} 가 index.html에 있어야 합니다."
        assert f'data-settings-panel="{tab_id}"' in index_html, f"설정 패널 {tab_id} 가 index.html에 있어야 합니다."

    # 간편 설정 팝오버 언어 선택 및 고급 탭 이동 버튼 확인
    assert 'id="quickPlayerSourceLang"' in index_html, "간편 팝오버에 입력 언어 선택이 있어야 합니다."
    assert 'id="playerTargetLang"' in index_html, "간편 팝오버에 출력 언어 선택이 있어야 합니다."
    assert 'id="quickOpenAdvancedSettingsBtn"' in index_html, "고급·모델 설정 바로가기 버튼이 있어야 합니다."
    assert "quickOpenAdvancedSettingsBtn" in app_js, "고급·모델 설정 버튼 이벤트 바인딩이 app.js에 있어야 합니다."


def test_youtube_video_id_extractor_supports_shorts_and_live() -> None:
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    assert node, "node 실행 파일이 필요합니다."
    app_js = (UI_DIR / "app.js").read_text(encoding="utf-8")
    match = re.search(r"function extractYouTubeVideoIdClient\(rawUrl\)\s*\{[\s\S]*?\n\}", app_js)
    assert match, "extractYouTubeVideoIdClient 함수를 ui/app.js에서 찾을 수 없습니다."

    script = (
        match.group(0)
        + "\nconst cases = {\n"
        + '  watch: extractYouTubeVideoIdClient("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=12s"),\n'
        + '  shorts: extractYouTubeVideoIdClient("https://www.youtube.com/shorts/abc123XYZ_-?si=foo"),\n'
        + '  shortsNoProto: extractYouTubeVideoIdClient("youtube.com/shorts/short999_AB"),\n'
        + '  live: extractYouTubeVideoIdClient("https://youtube.com/live/liveId12345"),\n'
        + '  embed: extractYouTubeVideoIdClient("https://www.youtube.com/embed/embId67890"),\n'
        + '  shortHost: extractYouTubeVideoIdClient("https://youtu.be/shortHostId1?si=xyz"),\n'
        + "};\nconsole.log(JSON.stringify(cases));"
    )
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    result = json.loads(proc.stdout.strip())
    assert result == {
        "watch": "dQw4w9WgXcQ",
        "shorts": "abc123XYZ_-",
        "shortsNoProto": "short999_AB",
        "live": "liveId12345",
        "embed": "embId67890",
        "shortHost": "shortHostId1",
    }


def test_bundled_subtitle_fonts_and_violet_ai_summary_theme_contract() -> None:
    fonts_dir = UI_DIR / "vendor" / "fonts"
    for fname in (
        "PretendardVariable.woff2",
        "NanumSquareNeo.woff2",
        "NanumSquareNeoB.woff2",
        "SUITE-Variable.woff2",
        "SUIT-Variable.woff2",
        "MaruBuri-SemiBold.woff2",
        "MaruBuri-Bold.woff2",
    ):
        fpath = fonts_dir / fname
        assert fpath.is_file() and fpath.stat().st_size > 100_000, f"내장 무료 자막 폰트 {fname}가 누락되었습니다."
        assert fpath.read_bytes()[:4] == b"wOF2", f"{fname} 파일이 유효한 WOFF2 포맷이 아닙니다."

    tokens_css = (UI_DIR / "tokens.css").read_text(encoding="utf-8")
    for token_name in (
        "--sub-font-pretendard",
        "--sub-font-nanum-square-neo",
        "--sub-font-suite",
        "--sub-font-suit",
        "--sub-font-maruburi",
        "--sub-font-family",
    ):
        assert token_name in tokens_css

    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="liveHudSubFontSelect"' in index_html
    for font_key in ("pretendard", "nanum_square_neo", "suite", "suit", "maruburi"):
        assert f'data-sub-font="{font_key}"' in index_html

    style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
    assert ".chapter-control-wrap.is-official-chapters" in style_css
    assert ".live-summary-wrap.is-ai-theme .summary-ts-btn" in style_css
    assert ".side-panel-tab.is-ai-theme.is-active" in style_css
    assert style_css.count('html[data-sub-font="pretendard"]') == 1, "data-sub-font 중복 규칙이 없어야 합니다."
    assert ".live-video-stage.is-pseudo-fullscreen html[data-sub-font" not in style_css, "깨진 자막 셀렉터가 없어야 합니다."
