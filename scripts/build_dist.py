"""SnapPlayer 최소 용량 클린 배포판 생성 스크립트.

모델 가중치·가상환경(.venv)·개인 캐시·DB·로그를 제외한 순수 실행 소스만
대상 폴더(및 선택적 ZIP 아카이브)로 추출합니다.
"""

from __future__ import annotations

import argparse
import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent

ROOT_FILES: tuple[str, ...] = (
    "cli.py",
    "config.py",
    "console_launcher.py",
    "desktop_app.py",
    "server.py",
    "pyproject.toml",
    ".env.example",
    "README.md",
    "README.ko.md",
    "README.ja.md",
    "CHANGELOG.md",
    "THIRD_PARTY_NOTICES.md",
    "install_snapplayer.bat",
    "start_snapplayer.bat",
)

COPY_DIRS: tuple[str, ...] = ("api", "core", "ui", "docs/images")
EXTRA_FILES: tuple[str, ...] = ("docs/SETUP.md", "scripts/setup_runtime.py")
EMPTY_DATA_DIRS: tuple[str, ...] = ("data/models", "data/output", "data/runtime/bin")

IGNORED_DIR_NAMES = frozenset({"__pycache__", ".pytest_cache", ".venv", ".git", "node_modules"})
IGNORED_SUFFIXES = frozenset({".pyc", ".pyo"})
DIST_SENTINEL_NAME = ".snapplayer-dist"


def _ignore_filter(_dir: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for name in names:
        if name in IGNORED_DIR_NAMES or any(name.endswith(sfx) for sfx in IGNORED_SUFFIXES):
            ignored.add(name)
    return ignored


STAGING_PARENT_NAMES = frozenset({"build", "dist", "tmp"})


def _is_unsafe_clean_target(target: Path) -> str | None:
    resolved = target.expanduser().resolve()
    root_resolved = ROOT_DIR.expanduser().resolve()
    if resolved == root_resolved or resolved in root_resolved.parents:
        return f"소스 체크아웃 루트 또는 상위 경로는 --clean으로 초기화할 수 없습니다: {target}"
    if root_resolved in resolved.parents:
        rel_parts = resolved.relative_to(root_resolved).parts
        # DEPLOYMENT.md 권장 build/<릴리스> 등 스테이징 하위 경로(build/dist/tmp)만 허용하고 소스/데이터 폴더는 차단
        if len(rel_parts) < 2 or rel_parts[0].lower() not in STAGING_PARENT_NAMES:
            return f"허용된 스테이징 폴더(build/dist/tmp) 밖의 체크아웃 하위 경로는 --clean으로 초기화할 수 없습니다: {target}"
    for marker in (".git", "tests", ".venv"):
        if (resolved / marker).exists():
            return f"개발/가상환경 디렉터리({marker})가 포함된 폴더는 --clean으로 초기화할 수 없습니다: {target}"
    data_dir = resolved / "data"
    if data_dir.is_dir():
        has_user_files = any(p.is_file() for p in data_dir.rglob("*"))
        if has_user_files:
            return f"사용자 데이터/모델이 들어 있는 data 폴더는 --clean으로 초기화할 수 없습니다: {target}"
    if not (resolved / DIST_SENTINEL_NAME).is_file():
        return f"빌더가 생성한 배포 표식({DIST_SENTINEL_NAME})이 없는 폴더는 --clean으로 초기화할 수 없습니다: {target}"
    return None


def _prepare_target_dir(target: Path, *, clean: bool) -> None:
    if target.exists():
        entries = list(target.iterdir())
        if entries:
            if not clean:
                raise FileExistsError(f"대상 폴더가 비어 있지 않습니다: {target} (--clean 사용 가능)")
            reason = _is_unsafe_clean_target(target)
            if reason:
                raise RuntimeError(reason)
            for item in entries:
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
    else:
        target.mkdir(parents=True, exist_ok=True)


def build_distribution(
    target: Path,
    *,
    clean: bool = False,
    zip_output: Path | None = None,
    include_oauth: bool = True,
) -> dict[str, Any]:
    """대상 경로에 최소 용량 SnapPlayer 배포본을 구성합니다."""
    resolved_target = target.expanduser().resolve()
    _prepare_target_dir(resolved_target, clean=clean)

    for rel in ROOT_FILES:
        src = ROOT_DIR / rel
        if src.is_file():
            shutil.copy2(src, resolved_target / rel)

    for rel_dir in COPY_DIRS:
        src_dir = ROOT_DIR / rel_dir
        if src_dir.is_dir():
            shutil.copytree(src_dir, resolved_target / rel_dir, ignore=_ignore_filter, dirs_exist_ok=True)

    for rel_file in EXTRA_FILES:
        src = ROOT_DIR / rel_file
        if src.is_file():
            dest = resolved_target / rel_file
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)

    res_dir = ROOT_DIR / "resources"
    if res_dir.is_dir():
        shutil.copytree(res_dir, resolved_target / "resources", ignore=_ignore_filter, dirs_exist_ok=True)

    bundled_oauth = resolved_target / "resources" / "youtube-oauth-client.json"
    if include_oauth and not bundled_oauth.is_file():
        local_oauth = ROOT_DIR / "data" / "youtube-oauth-client.json"
        if local_oauth.is_file():
            bundled_oauth.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local_oauth, bundled_oauth)
    elif not include_oauth and bundled_oauth.is_file():
        bundled_oauth.unlink()

    for rel_empty in EMPTY_DATA_DIRS:
        (resolved_target / rel_empty).mkdir(parents=True, exist_ok=True)

    (resolved_target / DIST_SENTINEL_NAME).write_text(
        "snapplayer-clean-distribution\n", encoding="utf-8"
    )

    file_count = 0
    total_bytes = 0
    for item in resolved_target.rglob("*"):
        if item.is_file():
            file_count += 1
            total_bytes += item.stat().st_size

    zip_bytes = 0
    if zip_output is not None:
        resolved_zip = zip_output.expanduser().resolve()
        resolved_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(resolved_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for item in sorted(resolved_target.rglob("*")):
                if item.is_file():
                    zf.write(item, arcname=item.relative_to(resolved_target).as_posix())
        zip_bytes = resolved_zip.stat().st_size

    return {
        "target": str(resolved_target),
        "file_count": file_count,
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "oauth_bundled": bundled_oauth.is_file(),
        "zip_path": str(zip_output.expanduser().resolve()) if zip_output is not None else "",
        "zip_mb": round(zip_bytes / (1024 * 1024), 2) if zip_bytes else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SnapPlayer 최소 용량 클린 배포판 생성기")
    parser.add_argument("--target", type=Path, required=True, help="배포본을 생성할 대상 폴더 경로")
    parser.add_argument("--clean", action="store_true", help="기존 SnapPlayer 배포 폴더를 비우고 새로 생성")
    parser.add_argument("--zip", type=Path, default=None, help="함께 생성할 ZIP 아카이브 경로")
    parser.add_argument("--no-oauth", action="store_true", help="로컬 YouTube OAuth 클라이언트 JSON 동봉 제외")
    args = parser.parse_args(argv)

    summary = build_distribution(
        args.target,
        clean=args.clean,
        zip_output=args.zip,
        include_oauth=not args.no_oauth,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
