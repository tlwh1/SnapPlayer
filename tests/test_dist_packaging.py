"""클린 배포판 생성 및 런타임 바이너리 PATH 등록 테스트."""

from __future__ import annotations

import os
from pathlib import Path

from core.runtime_env import _REGISTERED_RUNTIME_BINS, ensure_runtime_bin_on_path
from scripts.build_dist import build_distribution


def test_build_distribution_excludes_runtime_caches_and_includes_launchers(tmp_path: Path) -> None:
    target = tmp_path / "dist_snap"
    summary = build_distribution(target)

    assert summary["file_count"] > 10
    assert summary["total_mb"] < 50.0  # 모델/가상환경 제외 순수 배포판 경량 검증

    for required in (
        "install_snapplayer.bat",
        "start_snapplayer.bat",
        "pyproject.toml",
        "desktop_app.py",
        "server.py",
        "scripts/setup_runtime.py",
        "ui/index.html",
        "ui/modules/i18n.js",
        "core/service/model_manager_service.py",
    ):
        assert (target / required).exists(), f"Missing in dist: {required}"

    # 모델·가상환경·테스트·로컬 캐시는 포함되지 않아야 함
    assert not (target / ".venv").exists()
    assert not (target / "tests").exists()
    assert not (target / "data" / "youtube_cache").exists()
    assert list((target / "data" / "models").iterdir()) == []
    assert (target / "data" / "runtime" / "bin").is_dir()


def test_ensure_runtime_bin_on_path_prepends_directory(tmp_path: Path, monkeypatch) -> None:
    bin_dir = tmp_path / "data" / "runtime" / "bin"
    bin_dir.mkdir(parents=True)
    resolved = str(bin_dir.resolve())
    _REGISTERED_RUNTIME_BINS.discard(resolved)
    monkeypatch.setenv("PATH", r"C:\Windows\System32")

    added = ensure_runtime_bin_on_path(bin_dir)
    assert resolved in added
    assert os.environ["PATH"].split(os.pathsep)[0] == resolved
    _REGISTERED_RUNTIME_BINS.discard(resolved)
