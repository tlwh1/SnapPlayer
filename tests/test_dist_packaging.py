"""클린 배포판 생성 및 런타임 바이너리 PATH 등록 테스트."""

from __future__ import annotations

import os
from pathlib import Path

from core.runtime_env import _REGISTERED_RUNTIME_BINS, ensure_runtime_bin_on_path
from scripts.build_dist import build_distribution


def test_build_distribution_excludes_runtime_caches_and_includes_launchers(tmp_path: Path) -> None:
    target = tmp_path / "dist_snap"
    summary = build_distribution(target, include_oauth=False)

    assert summary["file_count"] > 10
    assert summary["total_mb"] < 50.0  # 모델/가상환경 제외 순수 배포판 경량 검증
    assert summary["oauth_bundled"] is False
    assert not (target / "resources" / "youtube-oauth-client.json").exists()

    for required in (
        "install_snapplayer.bat",
        "start_snapplayer.bat",
        "pyproject.toml",
        "desktop_app.py",
        "server.py",
        "scripts/setup_runtime.py",
        "ui/index.html",
        "ui/locales/ko.js",
        "ui/locales/en.js",
        "ui/locales/ja.js",
        "ui/modules/i18n.js",
        "docs/SETUP.md",
        "docs/images/01-player-main.png",
        "ui/samples/snapplayer-demo.mp4",
        "ui/samples/snapplayer-demo.smi",
        "core/service/model_manager_service.py",
    ):
        assert (target / required).exists(), f"Missing in dist: {required}"

    # 모델·가상환경·테스트·로컬 캐시·내부 에이전트 규약·개발자 대시보드는 배포본에 포함되지 않아야 함
    assert not (target / ".venv").exists()
    assert not (target / "tests").exists()
    assert not (target / "AGENTS.md").exists()
    assert not (target / ".agents").exists()
    assert not (target / "open_dev_dashboard.bat").exists()
    assert not (target / "scripts" / "dev_dashboard.py").exists()
    assert not (target / "data" / "youtube_cache").exists()
    assert list((target / "data" / "models").iterdir()) == []
    assert (target / "data" / "runtime" / "bin").is_dir()

    # 배포본에 동봉된 README/SETUP 문서의 모든 상대 링크가 실제 배포본 내부 파일을 가리켜야 함
    import re
    broken_links = []
    for doc_rel in ("README.md", "README.ko.md", "README.ja.md", "docs/SETUP.md"):
        doc_path = target / doc_rel
        text = doc_path.read_text(encoding="utf-8")
        for match in re.finditer(r"\]\(([^)]+)\)", text):
            href = match.group(1).strip().split("#")[0]
            if not href or href.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (doc_path.parent / href).resolve()
            if not resolved.exists():
                broken_links.append((doc_rel, href))
    assert not broken_links, f"Broken links in distribution archive: {broken_links}"


def test_ensure_runtime_bin_on_path_prepends_directory(tmp_path: Path, monkeypatch) -> None:
    bin_dir = tmp_path / "data" / "runtime" / "bin"
    bin_dir.mkdir(parents=True)
    resolved = str(bin_dir.resolve())
    _REGISTERED_RUNTIME_BINS.discard(resolved)
    monkeypatch.setenv("PATH", r"C:\Windows\System32")

    added = ensure_runtime_bin_on_path(bin_dir)
    assert resolved in added
    path_parts = os.environ["PATH"].split(os.pathsep)
    assert resolved in path_parts
    assert path_parts.index(resolved) < path_parts.index(r"C:\Windows\System32")
    _REGISTERED_RUNTIME_BINS.discard(resolved)


def test_build_distribution_bundles_local_oauth_client_without_user_token(tmp_path: Path, monkeypatch) -> None:
    import scripts.build_dist as bd

    fake_root = tmp_path / "repo"
    (fake_root / "api").mkdir(parents=True)
    (fake_root / "core").mkdir(parents=True)
    (fake_root / "ui").mkdir(parents=True)
    (fake_root / "data" / "webview_profile").mkdir(parents=True)
    (fake_root / "data" / "youtube-oauth-client.json").write_text('{"installed":{"client_id":"demo.apps.googleusercontent.com","client_secret":"sec"}}', encoding="utf-8")
    (fake_root / "data" / "webview_profile" / "youtube-account.dpapi").write_bytes(b"secret-user-token")
    (fake_root / "pyproject.toml").write_text('[project]\nname="snapplayer"\nversion="0.3.0"\n', encoding="utf-8")
    (fake_root / "desktop_app.py").write_text("# stub\n", encoding="utf-8")

    monkeypatch.setattr(bd, "ROOT_DIR", fake_root)
    target = tmp_path / "dist_with_oauth"
    summary = bd.build_distribution(target, include_oauth=True)

    assert summary["oauth_bundled"] is True
    assert (target / "resources" / "youtube-oauth-client.json").is_file()
    assert not (target / "data" / "webview_profile" / "youtube-account.dpapi").exists()


def test_build_distribution_clean_rejects_source_and_unsafe_dirs(tmp_path: Path, monkeypatch) -> None:
    import pytest
    import scripts.build_dist as bd

    unsafe = tmp_path / "unsafe_checkout"
    unsafe.mkdir()
    (unsafe / "pyproject.toml").write_text('[project]\nname="snapplayer"\nversion="0.3.0"\n', encoding="utf-8")
    (unsafe / "desktop_app.py").write_text("# stub\n", encoding="utf-8")
    (unsafe / ".git").mkdir()

    # 빌더 표식(.snapplayer-dist)이 없고 .git 등이 있는 폴더는 --clean 거부
    with pytest.raises(RuntimeError):
        build_distribution(unsafe, clean=True, include_oauth=False)

    # 정상 빌드된 폴더는 센티넬 표식이 생성되어 이후 --clean 재빌드 허용
    safe_stage = tmp_path / "safe_stage"
    build_distribution(safe_stage, clean=False, include_oauth=False)
    assert (safe_stage / ".snapplayer-dist").is_file()
    res2 = build_distribution(safe_stage, clean=True, include_oauth=False)
    assert res2["file_count"] > 10

    # 체크아웃 내부 build/<릴리스> 스테이징 경로도 센티넬이 있으면 2회차 --clean 재빌드 허용,
    # 반면 build/ 외 소스 하위 폴더(core/ 등)는 차단
    fake_root = tmp_path / "repo_checkout"
    (fake_root / "api").mkdir(parents=True)
    (fake_root / "core" / "stage").mkdir(parents=True)
    (fake_root / "core" / "stage" / ".snapplayer-dist").write_text("x\n", encoding="utf-8")
    (fake_root / "ui").mkdir(parents=True)
    (fake_root / "pyproject.toml").write_text('[project]\nname="snapplayer"\nversion="0.3.0"\n', encoding="utf-8")
    (fake_root / "desktop_app.py").write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr(bd, "ROOT_DIR", fake_root)

    with pytest.raises(RuntimeError):
        bd.build_distribution(fake_root / "core" / "stage", clean=True, include_oauth=False)

    repo_build_stage = fake_root / "build" / "SnapPlayer-v0.3.0"
    bd.build_distribution(repo_build_stage, clean=False, include_oauth=False)
    assert (repo_build_stage / ".snapplayer-dist").is_file()
    res_repo_clean = bd.build_distribution(repo_build_stage, clean=True, include_oauth=False)
    assert res_repo_clean["file_count"] > 0


def test_windows_install_and_start_scripts_guard_py_cmd_and_partial_venv() -> None:
    root = Path(__file__).resolve().parent.parent
    install_bat = (root / "install_snapplayer.bat").read_text(encoding="utf-8")
    start_bat = (root / "start_snapplayer.bat").read_text(encoding="utf-8")

    assert "EnableDelayedExpansion" in install_bat
    assert "!PY_CMD! -m venv .venv" in install_bat
    assert ".snapplayer_installed" in install_bat
    assert ".snapplayer_installed" in start_bat
    assert "setup_runtime.py" in start_bat
    assert "--check" in start_bat

