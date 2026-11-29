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
    style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
    code_only = _strip_css_comments(style_css)

    hex_matches = re.findall(r"#[0-9a-fA-F]{3,8}\b", code_only)
    rgb_matches = re.findall(r"rgba?\(\s*\d+", code_only)

    assert not hex_matches, f"style.css에 하드코딩 hex 색상이 남아있습니다: {hex_matches[:10]}"
    assert not rgb_matches, f"style.css에 하드코딩 rgb/rgba 숫자가 남아있습니다: {rgb_matches[:10]}"
    assert "Pretendard" not in code_only, "style.css의 font-family는 var(--font-sans) 토큰을 사용해야 합니다."


def test_ui_has_no_slop_emojis_and_keeps_empty_stage_actions() -> None:
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    app_js = (UI_DIR / "app.js").read_text(encoding="utf-8")

    slop_emojis = set("📋📁🗂✨🎤📄🎞⚡🚀💎🔊🔇🎵⚙📦🎬🧹🗑🔍💬📚🎙🌐💡📂")
    found_in_html = sorted({ch for ch in index_html if ch in slop_emojis})
    assert not found_in_html, f"index.html에 이모지 장식이 남아있습니다: {found_in_html}"

    for elem_id in ("emptyBrowseBtn", "emptyPasteBtn", "emptySampleBtn"):
        assert f'id="{elem_id}"' in index_html, f"빈 화면 액션 버튼 #{elem_id} 이 index.html에 있어야 합니다."
        assert elem_id in app_js, f"#{elem_id} 이벤트 바인딩이 app.js에 있어야 합니다."
