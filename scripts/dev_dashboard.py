"""SnapPlayer 개발자 전용 로컬 관제 대시보드 (127.0.0.1 전용 · 배포본 미포함).

저장소 상태, GitHub Actions CI, 오너 전용 Traffic(조회수·유입·클론), Releases 다운로드,
GitHub Issues, Pages 헬스, 로컬 D:\\SnapPlayer 운영본 및 실행 중인 SnapPlayer 인스턴스 상태를
로컬 루프백 웹페이지(`http://127.0.0.1:4988`)에서 한눈에 확인하고 빠른 점검을 실행합니다.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse


ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_REPO = "tlwh1/SnapPlayer"
DEFAULT_PAGES_URL = "https://tlwh1.github.io/SnapPlayer/"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 4988
DEFAULT_OPS_DIR = Path(os.environ.get("SNAPPLAYER_OPS_DIR") or r"D:\SnapPlayer")


def _find_gh_bin() -> Optional[str]:
    """시스템 PATH 또는 기본 설치 경로에서 GitHub CLI(`gh`) 실행 파일을 찾습니다."""
    found = shutil.which("gh")
    if found:
        return found
    default_win = Path(r"C:\Program Files\GitHub CLI\gh.exe")
    if default_win.is_file():
        return str(default_win)
    return None


def _run_cmd(
    args: list[str],
    *,
    cwd: Optional[Path] = None,
    timeout: float = 15.0,
) -> tuple[int, str, str]:
    """서브프로세스 명령을 UTF-8로 안전하게 실행합니다."""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "check": False,
    }
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(args, **kwargs)
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def _run_gh_json(gh_bin: str, args: list[str], *, timeout: float = 12.0) -> Any:
    code, out, _ = _run_cmd([gh_bin, *args], timeout=timeout)
    if code != 0 or not out:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def _dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file():
                try:
                    total += item.stat().st_size
                except OSError:
                    pass
    except OSError:
        return 0.0
    return round(total / (1024 * 1024), 1)


def _probe_http(url: str, *, timeout: float = 3.5) -> dict[str, Any]:
    started = time.monotonic()
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "SnapPlayer-DevDashboard/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            body = resp.read(16384)
            return {
                "ok": 200 <= resp.status < 400,
                "status": int(resp.status),
                "latency_ms": elapsed_ms,
                "body": body.decode("utf-8", errors="replace"),
            }
    except urllib.error.HTTPError as exc:
        return {
            "ok": False,
            "status": int(exc.code),
            "latency_ms": int((time.monotonic() - started) * 1000),
            "error": str(exc),
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": 0,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "error": str(exc),
        }


def collect_git_state(root_dir: Path = ROOT_DIR) -> dict[str, Any]:
    """로컬 Git 저장소 버전·커밋·태그·작업 트리 상태를 수집합니다."""
    pyproject_version = "0+unknown"
    manifest = root_dir / "pyproject.toml"
    if manifest.is_file():
        try:
            with manifest.open("rb") as fh:
                pyproject_version = str(tomllib.load(fh)["project"]["version"])
        except Exception:
            pass

    _, branch, _ = _run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root_dir)
    _, head_sha, _ = _run_cmd(["git", "rev-parse", "--short", "HEAD"], cwd=root_dir)
    _, latest_tag, _ = _run_cmd(["git", "describe", "--tags", "--abbrev=0"], cwd=root_dir)
    _, status_out, _ = _run_cmd(["git", "status", "--porcelain"], cwd=root_dir)
    _, log_out, _ = _run_cmd(
        ["git", "log", "-n", "6", "--pretty=format:%h|%cs|%s"],
        cwd=root_dir,
    )

    modified = 0
    untracked = 0
    for line in status_out.splitlines():
        if not line.strip():
            continue
        if line.startswith("??"):
            untracked += 1
        else:
            modified += 1

    commits: list[dict[str, str]] = []
    for line in log_out.splitlines():
        parts = line.split("|", 2)
        if len(parts) == 3:
            commits.append({"sha": parts[0], "date": parts[1], "subject": parts[2]})

    return {
        "version": pyproject_version,
        "branch": branch or "-",
        "head_sha": head_sha or "-",
        "latest_tag": latest_tag or "-",
        "version_matches_tag": (latest_tag == f"v{pyproject_version}") if latest_tag else False,
        "modified_count": modified,
        "untracked_count": untracked,
        "commits": commits,
        "has_agents_policy": (root_dir / "AGENTS.md").is_file(),
    }


def collect_local_runtime(root_dir: Path = ROOT_DIR, ops_dir: Path = DEFAULT_OPS_DIR) -> dict[str, Any]:
    """실행 중인 로컬 SnapPlayer 앱과 D:\\SnapPlayer 운영본·스테이징 상태를 점검합니다."""
    active_app: Optional[dict[str, Any]] = None
    for port in range(4900, 4910):
        health = _probe_http(f"http://127.0.0.1:{port}/api/health", timeout=0.25)
        if not health.get("ok"):
            continue
        info_res = _probe_http(f"http://127.0.0.1:{port}/api/system/info", timeout=0.5)
        info_json: dict[str, Any] = {}
        if info_res.get("ok"):
            try:
                info_json = json.loads(str(info_res.get("body") or "{}"))
            except ValueError:
                info_json = {}
        active_app = {
            "running": True,
            "port": port,
            "url": f"http://127.0.0.1:{port}/",
            "version": info_json.get("version") or "-",
            "pid": info_json.get("server_pid") or info_json.get("pid") or "-",
            "gpu_name": ((info_json.get("gpu") or {}).get("name") if isinstance(info_json.get("gpu"), dict) else None) or info_json.get("gpu_name") or "-",
            "ffmpeg_ready": bool(info_json.get("ffmpeg_ready", False)),
        }
        break

    if active_app is None:
        active_app = {"running": False, "port": None, "url": None}

    ops_exists = ops_dir.is_dir()
    ops_venv = (ops_dir / ".venv" / "Scripts" / "python.exe").is_file()
    ops_oauth = (ops_dir / "data" / "youtube-oauth-client.json").is_file() or (
        ops_dir / "resources" / "youtube-oauth-client.json"
    ).is_file()
    ops_ffmpeg = (ops_dir / "data" / "runtime" / "bin" / "ffmpeg.exe").is_file()
    ops_models_mb = _dir_size_mb(ops_dir / "data" / "models") if ops_exists else 0.0
    ops_cache_mb = _dir_size_mb(ops_dir / "data" / "youtube_cache") if ops_exists else 0.0

    build_dir = root_dir / "build"
    zips = sorted(build_dir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True) if build_dir.is_dir() else []
    latest_zip = (
        {
            "name": zips[0].name,
            "size_mb": round(zips[0].stat().st_size / (1024 * 1024), 2),
        }
        if zips
        else None
    )

    return {
        "active_app": active_app,
        "ops_dir": str(ops_dir),
        "ops_exists": ops_exists,
        "ops_venv_ready": ops_venv,
        "ops_oauth_ready": ops_oauth,
        "ops_ffmpeg_ready": ops_ffmpeg,
        "ops_models_gb": round(ops_models_mb / 1024.0, 2),
        "ops_cache_mb": ops_cache_mb,
        "latest_local_zip": latest_zip,
    }


def collect_github_ops(
    repo: str = DEFAULT_REPO,
    pages_url: str = DEFAULT_PAGES_URL,
    *,
    gh_bin: Optional[str] = None,
) -> dict[str, Any]:
    """GitHub CLI(`gh`)를 통해 비공개 트래픽(조회수·클론), CI, 릴리스, 이슈 현황을 수집합니다."""
    resolved_gh = gh_bin if gh_bin is not None else _find_gh_bin()
    pages_probe = _probe_http(pages_url, timeout=4.0)

    if not resolved_gh:
        return {
            "gh_available": False,
            "error": "GitHub CLI(gh)를 찾을 수 없습니다.",
            "pages": {"url": pages_url, **pages_probe},
        }

    repo_meta: dict[str, Any] = {}
    runs: list[dict[str, Any]] = []
    traffic_views: dict[str, Any] = {}
    traffic_clones: dict[str, Any] = {}
    referrers: list[dict[str, Any]] = []
    releases: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []

    def _load_repo():
        nonlocal repo_meta
        data = _run_gh_json(
            resolved_gh,
            ["repo", "view", repo, "--json", "visibility,isPrivate,stargazerCount,forkCount,description,homepageUrl,repositoryTopics"],
        )
        if isinstance(data, dict):
            repo_meta = data

    def _load_runs():
        nonlocal runs
        data = _run_gh_json(
            resolved_gh,
            ["run", "list", "--repo", repo, "--limit", "8", "--json", "databaseId,workflowName,status,conclusion,createdAt,headSha,url"],
        )
        if isinstance(data, list):
            runs = data

    def _load_traffic():
        nonlocal traffic_views, traffic_clones, referrers
        v = _run_gh_json(resolved_gh, ["api", f"repos/{repo}/traffic/views"])
        c = _run_gh_json(resolved_gh, ["api", f"repos/{repo}/traffic/clones"])
        r = _run_gh_json(resolved_gh, ["api", f"repos/{repo}/traffic/popular/referrers"])
        if isinstance(v, dict):
            traffic_views = v
        if isinstance(c, dict):
            traffic_clones = c
        if isinstance(r, list):
            referrers = r

    def _load_releases():
        nonlocal releases
        data = _run_gh_json(resolved_gh, ["api", f"repos/{repo}/releases"])
        if isinstance(data, list):
            releases = [
                {
                    "tag_name": rel.get("tag_name") or "",
                    "name": rel.get("name") or "",
                    "published_at": str(rel.get("published_at") or "")[:10],
                    "url": rel.get("html_url") or "",
                    "downloads": sum(int(a.get("download_count") or 0) for a in (rel.get("assets") or [])),
                    "assets": [
                        {
                            "name": a.get("name") or "",
                            "size_mb": round(int(a.get("size") or 0) / (1024 * 1024), 2),
                            "download_count": int(a.get("download_count") or 0),
                        }
                        for a in (rel.get("assets") or [])
                    ],
                }
                for rel in data[:8]
            ]

    def _load_issues():
        nonlocal issues
        data = _run_gh_json(
            resolved_gh,
            ["issue", "list", "--repo", repo, "--state", "all", "--limit", "10", "--json", "number,title,state,createdAt,url,author"],
        )
        if isinstance(data, list):
            issues = data

    workers = [
        threading.Thread(target=fn, daemon=True)
        for fn in (_load_repo, _load_runs, _load_traffic, _load_releases, _load_issues)
    ]
    for w in workers:
        w.start()
    for w in workers:
        w.join(timeout=14.0)

    total_downloads = sum(int(r.get("downloads") or 0) for r in releases)
    open_issues = [it for it in issues if str(it.get("state") or "").upper() == "OPEN"]
    topics = [t.get("name") for t in (repo_meta.get("repositoryTopics") or []) if isinstance(t, dict) and t.get("name")]

    return {
        "gh_available": True,
        "repo": repo,
        "visibility": repo_meta.get("visibility") or "UNKNOWN",
        "is_private": bool(repo_meta.get("isPrivate", False)),
        "stars": int(repo_meta.get("stargazerCount") or 0),
        "forks": int(repo_meta.get("forkCount") or 0),
        "description": repo_meta.get("description") or "",
        "homepage_url": repo_meta.get("homepageUrl") or "",
        "topics": topics,
        "runs": runs,
        "traffic": {
            "views_count": int(traffic_views.get("count") or 0),
            "views_uniques": int(traffic_views.get("uniques") or 0),
            "daily_views": traffic_views.get("views") or [],
            "clones_count": int(traffic_clones.get("count") or 0),
            "clones_uniques": int(traffic_clones.get("uniques") or 0),
            "referrers": referrers[:6],
        },
        "releases": releases,
        "total_release_downloads": total_downloads,
        "issues": issues,
        "open_issue_count": len(open_issues),
        "pages": {
            "url": pages_url,
            "ok": bool(pages_probe.get("ok")),
            "status": int(pages_probe.get("status") or 0),
            "latency_ms": int(pages_probe.get("latency_ms") or 0),
        },
    }


def build_snapshot(
    *,
    root_dir: Path = ROOT_DIR,
    ops_dir: Path = DEFAULT_OPS_DIR,
    repo: str = DEFAULT_REPO,
    pages_url: str = DEFAULT_PAGES_URL,
    gh_bin: Optional[str] = None,
) -> dict[str, Any]:
    """전체 개발자 대시보드 JSON 스냅샷을 구성합니다."""
    return {
        "generated_at": datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"),
        "git": collect_git_state(root_dir=root_dir),
        "local": collect_local_runtime(root_dir=root_dir, ops_dir=ops_dir),
        "github": collect_github_ops(repo=repo, pages_url=pages_url, gh_bin=gh_bin),
    }


def run_quick_local_checks(root_dir: Path = ROOT_DIR) -> dict[str, Any]:
    """개발자가 대시보드 버튼으로 즉시 실행할 수 있는 빠른 오프라인 점검(Node + 패키징)을 수행합니다."""
    py_exe = (
        str(DEFAULT_OPS_DIR / ".venv" / "Scripts" / "python.exe")
        if (DEFAULT_OPS_DIR / ".venv" / "Scripts" / "python.exe").is_file()
        else sys.executable
    )
    node_code, node_out, node_err = _run_cmd(["node", "--test", "tests/*.cjs"], cwd=root_dir, timeout=45.0)
    py_code, py_out, py_err = _run_cmd(
        [py_exe, "-m", "pytest", "tests/test_dist_packaging.py", "tests/test_dev_dashboard.py", "-q"],
        cwd=root_dir,
        timeout=45.0,
    )
    return {
        "ok": node_code == 0 and py_code == 0,
        "checked_at": datetime.now().strftime("%H:%M:%S"),
        "node_ok": node_code == 0,
        "node_summary": "\n".join((node_out or node_err).splitlines()[-8:]),
        "python_ok": py_code == 0,
        "python_summary": "\n".join((py_out or py_err).splitlines()[-8:]),
    }


def render_dashboard_html(snapshot: Optional[dict[str, Any]] = None) -> str:
    """초기 스냅샷(선택)을 내장한 바이브코더 맞춤형 무스크롤 로컬 관제 대시보드 HTML을 생성합니다."""
    initial_json = json.dumps(snapshot, ensure_ascii=False).replace("</", "<\\/") if snapshot else "null"
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>SnapPlayer 내 앱 한눈에 · Developer Control Center</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #0b1019;
      --panel: #131b29;
      --panel-2: #192436;
      --border: #26344d;
      --text: #eff4fb;
      --muted: #97a8c2;
      --blue: #3b82f6;
      --green: #10b981;
      --amber: #f59e0b;
      --red: #ef4444;
      --mono: "Cascadia Mono", Consolas, monospace;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font: 13.5px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", "Malgun Gothic", sans-serif;
    }}
    a {{ color: #93c5fd; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    code {{ font: 12px var(--mono); color: #cbd5e1; }}
    .wrap {{ max-width: 1280px; margin: 0 auto; padding: 14px 18px 24px; }}
    .topbar {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
      padding: 10px 16px; background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    }}
    .brand {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
    .brand h1 {{ margin: 0; font-size: 17px; letter-spacing: -0.02em; }}
    .lock-pill {{
      padding: 2px 9px; border-radius: 999px; font-size: 11px; font-weight: 700;
      background: rgba(16, 185, 129, 0.14); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.35);
    }}
    .actions {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }}
    .stamp {{ color: var(--muted); font: 11.5px var(--mono); }}
    .btn {{
      cursor: pointer; border: 1px solid var(--border); background: var(--panel-2); color: var(--text);
      padding: 6px 12px; border-radius: 8px; font-size: 12.5px; font-weight: 600;
    }}
    .btn:hover {{ background: #1e2c42; }}
    .btn-primary {{ background: var(--blue); border-color: var(--blue); color: #fff; }}
    .btn-primary:hover {{ background: #2563eb; }}
    .btn:disabled {{ opacity: 0.55; cursor: wait; }}
    .kpi-grid {{
      display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-top: 10px;
    }}
    .card {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px;
    }}
    .card-head {{
      display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px;
    }}
    .card h2 {{ margin: 0; font-size: 13px; color: #cbd5e1; font-weight: 700; }}
    .big-num {{ font-size: 21px; font-weight: 800; letter-spacing: -0.02em; line-height: 1.2; }}
    .sub {{ color: var(--muted); font-size: 12px; margin-top: 4px; }}
    .pill {{
      display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700;
    }}
    .ok {{ background: rgba(16,185,129,0.16); color: #6ee7b7; }}
    .warn {{ background: rgba(245,158,11,0.16); color: #fcd34d; }}
    .bad {{ background: rgba(239,68,68,0.16); color: #fca5a5; }}
    .neutral {{ background: rgba(148,163,184,0.15); color: #cbd5e1; }}
    .main-board {{
      display: grid; grid-template-columns: minmax(0, 1.05fr) minmax(0, 0.95fr); gap: 10px; margin-top: 10px;
    }}
    .shortcut-grid {{
      display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-top: 6px;
    }}
    .shortcut {{
      display: block; padding: 9px 10px; border-radius: 9px; background: var(--panel-2);
      border: 1px solid var(--border); color: var(--text);
    }}
    .shortcut:hover {{ border-color: var(--blue); text-decoration: none; background: #1d2b40; }}
    .shortcut b {{ display: block; font-size: 12.5px; }}
    .shortcut span {{ display: block; font-size: 11px; color: var(--muted); margin-top: 1px; }}
    .live-strip {{
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      margin-top: 8px; padding: 7px 10px; border-radius: 8px; background: #0e1420; border: 1px solid var(--border);
      font-size: 12px;
    }}
    .chart {{
      display: grid; grid-template-columns: repeat(14, minmax(0, 1fr)); gap: 5px; align-items: end;
      height: 74px; padding-top: 8px;
    }}
    .bar-col {{ display: flex; flex-direction: column; align-items: center; gap: 2px; height: 100%; justify-content: flex-end; }}
    .bar {{
      width: 100%; min-height: 3px; border-radius: 4px 4px 2px 2px; background: linear-gradient(180deg, #60a5fa, #2563eb);
    }}
    .bar-val {{ font: 10px var(--mono); color: #cbd5e1; }}
    .bar-date {{ font: 9.5px var(--mono); color: var(--muted); }}
    .recent-notes {{
      list-style: none; padding: 0; margin: 8px 0 0; display: flex; flex-direction: column; gap: 4px;
    }}
    .recent-notes li {{
      display: flex; justify-content: space-between; gap: 10px; font-size: 12px;
      padding: 4px 8px; border-radius: 6px; background: #0e1420;
    }}
    .recent-notes .txt {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #dbe5f3; }}
    .recent-notes .dt {{ flex-shrink: 0; font: 11px var(--mono); color: var(--muted); }}
    .accordions {{ display: flex; flex-direction: column; gap: 8px; margin-top: 10px; }}
    details.acc {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 10px; overflow: hidden;
    }}
    details.acc summary {{
      cursor: pointer; list-style: none; padding: 9px 14px; font-weight: 700; font-size: 13px;
      display: flex; justify-content: space-between; align-items: center; gap: 10px; user-select: none;
    }}
    details.acc summary::-webkit-details-marker {{ display: none; }}
    details.acc summary:hover {{ background: var(--panel-2); }}
    .acc-meta {{ font-size: 11.5px; font-weight: 500; color: var(--muted); }}
    .acc-body {{ padding: 0 14px 14px; border-top: 1px solid var(--border); }}
    .eq-col {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; margin-top: 12px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
    th, td {{ text-align: left; padding: 7px 6px; border-bottom: 1px solid var(--border); vertical-align: middle; }}
    th {{ color: var(--muted); font-weight: 600; font-size: 11px; }}
    .cmd-list {{ display: flex; flex-direction: column; gap: 7px; margin-top: 10px; }}
    .cmd-row {{
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      padding: 7px 10px; border-radius: 8px; background: #0c111b; border: 1px solid var(--border);
    }}
    .cmd-row pre {{
      margin: 0; font: 11.5px/1.4 var(--mono); overflow-x: auto; white-space: pre-wrap; word-break: break-all; color: #e2e8f0;
    }}
    .copy-btn {{
      flex-shrink: 0; border: 1px solid var(--border); background: var(--panel-2); color: var(--text);
      padding: 4px 10px; border-radius: 6px; font-size: 11.5px; cursor: pointer;
    }}
    .check-box {{
      margin-top: 10px; padding: 10px 12px; border-radius: 10px; background: #0c111b; border: 1px solid var(--border);
      font: 12px/1.5 var(--mono); white-space: pre-wrap; color: #cbd5e1;
    }}
    .hidden {{ display: none; }}
    @media (max-width: 980px) {{
      .kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .main-board, .eq-col {{ grid-template-columns: 1fr; }}
      .shortcut-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    }}
    @media (max-width: 580px) {{
      .kpi-grid, .shortcut-grid {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header class="topbar">
      <div class="brand">
        <h1>SnapPlayer 내 앱 한눈에</h1>
        <span class="lock-pill">🔒 나만 보는 화면</span>
        <span id="repoVisPill" class="pill neutral">확인 중...</span>
      </div>
      <div class="actions">
        <span id="updatedStamp" class="stamp">불러오는 중...</span>
        <button id="runChecksBtn" class="btn" type="button">⚡ 작동 검사하기</button>
        <button id="refreshBtn" class="btn btn-primary" type="button">↻ 새로고침</button>
      </div>
    </header>

    <div id="checkResultBox" class="check-box hidden"></div>

    <!-- 첫 화면 1단: 한눈에 보는 핵심 요약 카드 4개 -->
    <section class="kpi-grid" aria-label="한눈에 보는 요약">
      <article class="card">
        <div class="card-head"><h2>전체 건강 상태</h2><span id="ciStatusPill" class="pill neutral">-</span></div>
        <div id="kpiHealth" class="big-num">-</div>
        <div id="kpiHealthSub" class="sub">-</div>
      </article>
      <article class="card">
        <div class="card-head"><h2>방문자 · 다운로드</h2><span id="starsPill" class="pill neutral">★ 0</span></div>
        <div id="kpiTraffic" class="big-num">-</div>
        <div id="kpiTrafficSub" class="sub">-</div>
      </article>
      <article class="card">
        <div class="card-head"><h2>사용자 문의 · 피드백</h2><span id="tagMatchPill" class="pill neutral">-</span></div>
        <div id="kpiIssues" class="big-num">-</div>
        <div id="kpiIssuesSub" class="sub">-</div>
      </article>
      <article class="card">
        <div class="card-head"><h2>내 PC 앱 준비 상태</h2><span id="liveAppPill" class="pill neutral">-</span></div>
        <div id="kpiLocal" class="big-num">-</div>
        <div id="kpiLocalSub" class="sub">-</div>
      </article>
    </section>

    <!-- 첫 화면 2단: 자주 쓰는 바로가기 + 최근 흐름 요약 -->
    <section class="main-board" aria-label="주요 관리 도구 및 최근 흐름">
      <article class="card">
        <div class="card-head">
          <h2>자주 여는 곳 바로가기</h2>
          <span class="sub" style="margin:0;">클릭하면 새 탭에서 열립니다</span>
        </div>
        <div class="shortcut-grid">
          <a class="shortcut" href="https://github.com/tlwh1/SnapPlayer/actions" target="_blank" rel="noopener noreferrer">
            <b>🧪 자동 검사실</b><span>코드 올릴 때마다 통과 여부 확인</span>
          </a>
          <a class="shortcut" href="https://github.com/tlwh1/SnapPlayer/graphs/traffic" target="_blank" rel="noopener noreferrer">
            <b>📊 방문자 통계</b><span>몇 명이 들어와서 봤는지</span>
          </a>
          <a class="shortcut" href="https://github.com/tlwh1/SnapPlayer/issues" target="_blank" rel="noopener noreferrer">
            <b>💬 문의 · 버그함</b><span>사용자가 남긴 글 확인</span>
          </a>
          <a class="shortcut" href="https://github.com/tlwh1/SnapPlayer/releases" target="_blank" rel="noopener noreferrer">
            <b>📦 배포 ZIP 목록</b><span>올려둔 설치 파일과 받은 수</span>
          </a>
          <a class="shortcut" href="https://tlwh1.github.io/SnapPlayer/" target="_blank" rel="noopener noreferrer">
            <b>🌐 공개 홈페이지</b><span>외부에 보이는 소개 화면</span>
          </a>
          <a class="shortcut" href="https://github.com/notifications" target="_blank" rel="noopener noreferrer">
            <b>🔔 내 알림함</b><span>새 문의·경고 알림 모아보기</span>
          </a>
        </div>
        <div class="live-strip">
          <span id="liveAppSummary">내 PC 플레이어 상태 확인 중...</span>
          <a id="liveAppShortcut" href="http://127.0.0.1:4900/" target="_blank" rel="noopener noreferrer">플레이어 열기 ↗</a>
        </div>
      </article>

      <article class="card">
        <div class="card-head">
          <h2>최근 2주 방문 흐름 · 요즘 바뀐 것</h2>
          <a href="https://github.com/tlwh1/SnapPlayer/graphs/traffic" target="_blank" rel="noopener noreferrer">자세히 ↗</a>
        </div>
        <div id="trafficChart" class="chart"></div>
        <ul id="recentSummaryList" class="recent-notes">
          <li><span class="txt">최근 변경 사항 불러오는 중...</span></li>
        </ul>
      </article>
    </section>

    <!-- 하단 펼치기: 평소엔 접혀 있어 스크롤 없이 한눈에 보이고, 필요할 때만 펼쳐 상세 확인 -->
    <div class="accordions">
      <details class="acc">
        <summary>
          <span>▸ 📦 배포 버전별 다운로드 &amp; 자동 검사 상세 기록 보기</span>
          <span id="accReleaseSummary" class="acc-meta">클릭해서 펼치기</span>
        </summary>
        <div class="acc-body">
          <div class="eq-col">
            <div>
              <div class="card-head" style="margin-top:10px;"><h2>배포 버전별 ZIP 다운로드</h2><a href="https://github.com/tlwh1/SnapPlayer/releases" target="_blank" rel="noopener noreferrer">Releases ↗</a></div>
              <table>
                <thead><tr><th>버전</th><th>배포일</th><th>ZIP 크기</th><th>다운로드</th></tr></thead>
                <tbody id="releasesBody"><tr><td colspan="4">불러오는 중...</td></tr></tbody>
              </table>
            </div>
            <div>
              <div class="card-head" style="margin-top:10px;"><h2>최근 자동 검사(GitHub Actions) 기록</h2><a href="https://github.com/tlwh1/SnapPlayer/actions" target="_blank" rel="noopener noreferrer">Actions ↗</a></div>
              <table>
                <thead><tr><th>작업</th><th>결과</th><th>커밋</th><th>시각 (UTC)</th></tr></thead>
                <tbody id="runsBody"><tr><td colspan="4">불러오는 중...</td></tr></tbody>
              </table>
            </div>
          </div>
        </div>
      </details>

      <details class="acc">
        <summary>
          <span>▸ 💬 사용자 문의 목록 &amp; 전체 수정 이력(커밋) 보기</span>
          <span id="accIssueSummary" class="acc-meta">클릭해서 펼치기</span>
        </summary>
        <div class="acc-body">
          <div class="eq-col">
            <div>
              <div class="card-head" style="margin-top:10px;"><h2>GitHub Issues · 유입 출처</h2><a href="https://github.com/tlwh1/SnapPlayer/issues" target="_blank" rel="noopener noreferrer">Issues ↗</a></div>
              <div id="issuesBox" class="sub" style="margin-bottom:8px;">불러오는 중...</div>
              <div id="referrersLine" class="sub">-</div>
            </div>
            <div>
              <div class="card-head" style="margin-top:10px;"><h2>최근 수정 커밋 기록</h2></div>
              <table>
                <thead><tr><th>커밋</th><th>날짜</th><th>내용</th></tr></thead>
                <tbody id="commitsBody"><tr><td colspan="3">불러오는 중...</td></tr></tbody>
              </table>
            </div>
          </div>
        </div>
      </details>

      <details class="acc">
        <summary>
          <span>▸ 🛠️ 개발자 세부 수치 · 복사용 명령어 · Google OAuth 링크</span>
          <span id="accDevSummary" class="acc-meta">클릭해서 펼치기</span>
        </summary>
        <div class="acc-body">
          <div class="eq-col">
            <div>
              <div class="card-head" style="margin-top:10px;"><h2>로컬 환경 · Git 세부 정보</h2></div>
              <div id="devDetailBox" class="sub">-</div>
              <div class="sub" style="margin-top:8px;">
                버전 자동 승격 규칙(<code>AGENTS.md</code>): 문서/테스트만 정리=유지 · 버그/안정화 묶음=<code>+0.0.1</code>(PATCH) · 큰 신기능=<code>+0.1.0</code>(MINOR) ·
                <a href="https://console.cloud.google.com/apis/credentials" target="_blank" rel="noopener noreferrer">Google Cloud OAuth 콘솔 ↗</a>
              </div>
            </div>
            <div>
              <div class="card-head" style="margin-top:10px;"><h2>자주 쓰는 터미널 명령어 (1클릭 복사)</h2></div>
              <div class="cmd-list" id="cmdList"></div>
            </div>
          </div>
        </div>
      </details>
    </div>
  </div>

  <script>
    const INITIAL_SNAPSHOT = {initial_json};
    const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({{ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }}[c]));
    const cleanSubject = (s) => String(s ?? "").replace(/^\\uFEFF/, "").replace(/^\\[[^\\]]+\\]\\s*/, "").trim();

    function buildCommands(ver) {{
      return [
        ["전체 Python 테스트 실행", String.raw`$env:HF_HUB_OFFLINE='1'; D:\\SnapPlayer\\.venv\\Scripts\\python.exe -m pytest -q --tb=short`],
        ["UI 테스트 실행 (Node)", String.raw`node --test tests\\*.cjs`],
        ["새 배포 ZIP 만들기 (v" + ver + ")", String.raw`D:\\SnapPlayer\\.venv\\Scripts\\python.exe scripts\\build_dist.py --target build\\SnapPlayer-v` + ver + String.raw`-stage --clean --zip build\\SnapPlayer-v` + ver + String.raw`-win64-src.zip --no-oauth`],
        ["내 PC(D:\\SnapPlayer) 최신 반영", String.raw`robocopy "build\\SnapPlayer-v` + ver + String.raw`-stage" "D:\\SnapPlayer" /MIR /XD .venv data __pycache__ /XF youtube-account.dpapi youtube-oauth-client.json`],
        ["PC 그래픽카드·도구 진단", String.raw`D:\\SnapPlayer\\.venv\\Scripts\\python.exe cli.py --diagnose`],
      ];
    }}

    function renderSnapshot(data) {{
      if (!data) return;
      const g = data.git || {{}};
      const loc = data.local || {{}};
      const gh = data.github || {{}};
      const tr = gh.traffic || {{}};
      const pg = gh.pages || {{}};

      document.getElementById("updatedStamp").textContent = "갱신: " + (data.generated_at || "-");

      const visPill = document.getElementById("repoVisPill");
      visPill.textContent = gh.is_private ? "비공개 (Private)" : ("공개 중 · v" + (g.version || "-"));
      visPill.className = "pill " + (gh.is_private ? "warn" : "ok");

      const latestCi = (gh.runs || []).find((r) => String(r.workflowName || "").includes("SnapPlayer CI"));
      const ciOk = Boolean(latestCi && latestCi.conclusion === "success");
      const ciPill = document.getElementById("ciStatusPill");
      ciPill.textContent = latestCi ? (ciOk ? "자동검사 통과 ✓" : "점검 필요 !") : "확인 전";
      ciPill.className = "pill " + (ciOk ? "ok" : "bad");

      document.getElementById("kpiHealth").textContent = (ciOk && pg.ok) ? "모두 정상 ✓" : "확인 필요 !";
      document.getElementById("kpiHealthSub").textContent =
        `코드 자동검사 ${{ciOk ? "통과" : "미통과"}} · 소개 홈페이지 ${{pg.ok ? "정상(" + (pg.latency_ms || 0) + "ms)" : "오류"}}`;

      document.getElementById("starsPill").textContent = `★ ${{gh.stars ?? 0}}`;
      document.getElementById("kpiTraffic").textContent = `방문 ${{tr.views_count ?? 0}} · 받은 수 ${{gh.total_release_downloads ?? 0}}`;
      document.getElementById("kpiTrafficSub").textContent =
        `2주간 순방문 ${{tr.views_uniques ?? 0}}명 · 클론 ${{tr.clones_count ?? 0}}회 · 포크 ${{gh.forks ?? 0}}개`;

      const ver = g.version || "-";
      const tagPill = document.getElementById("tagMatchPill");
      tagPill.textContent = g.version_matches_tag ? `최신 v${{ver}}` : `작업 중 (v${{ver}})`;
      tagPill.className = "pill " + (g.version_matches_tag ? "ok" : "warn");
      const openCount = Number(gh.open_issue_count ?? 0);
      document.getElementById("kpiIssues").textContent = openCount === 0 ? "새 문의 0건" : `새 문의 ${{openCount}}건`;
      document.getElementById("kpiIssuesSub").textContent =
        openCount === 0 ? "접수된 불편 신고 없음 · 메일 창구 열림" : "문의 · 버그함에서 내용을 확인해 주세요";

      const active = loc.active_app || {{}};
      const appPill = document.getElementById("liveAppPill");
      appPill.textContent = active.running ? "지금 켜져 있음 🟢" : "현재 꺼져 있음";
      appPill.className = "pill " + (active.running ? "ok" : "neutral");
      document.getElementById("kpiLocal").textContent = loc.ops_exists ? "설치 정상 ✓" : "설치 폴더 없음";
      document.getElementById("kpiLocalSub").textContent =
        `AI 모델 ${{loc.ops_models_gb ?? 0}}GB · 영상도구(FFmpeg) ${{loc.ops_ffmpeg_ready ? "준비됨" : "없음"}}`;

      const liveLink = document.getElementById("liveAppShortcut");
      const liveSum = document.getElementById("liveAppSummary");
      if (active.running && active.url) {{
        liveLink.href = active.url;
        liveLink.textContent = "열린 앱 바로 보기 ↗";
        liveSum.textContent = `지금 내 PC에서 SnapPlayer(v${{active.version}})가 실행 중입니다`;
      }} else {{
        liveLink.href = "http://127.0.0.1:4900/";
        liveLink.textContent = "포트 :4900 확인 ↗";
        liveSum.textContent = "지금 내 PC에서 플레이어는 꺼져 있습니다 (필요 시 start_snapplayer.bat 실행)";
      }}

      // 14일 트래픽 컴팩트 차트
      const chart = document.getElementById("trafficChart");
      const daily = Array.isArray(tr.daily_views) ? tr.daily_views.slice(-14) : [];
      const maxViews = Math.max(1, ...daily.map((d) => Number(d.count || 0)));
      if (!daily.length) {{
        chart.innerHTML = `<div class="sub">집계된 일별 방문 기록이 아직 없습니다.</div>`;
      }} else {{
        chart.innerHTML = daily.map((d) => {{
          const cnt = Number(d.count || 0);
          const pct = cnt > 0 ? Math.max(12, Math.round((cnt / maxViews) * 100)) : 5;
          const label = String(d.timestamp || "").slice(5, 10);
          return `<div class="bar-col" title="${{esc(label)}}: ${{cnt}}회 (${{Number(d.uniques || 0)}}명)">
            <span class="bar-val">${{cnt || ""}}</span>
            <div class="bar" style="height:${{pct}}%"></div>
            <span class="bar-date">${{esc(label)}}</span>
          </div>`;
        }}).join("");
      }}

      const commits = g.commits || [];
      const notesList = document.getElementById("recentSummaryList");
      notesList.innerHTML = commits.slice(0, 3).map((c) => `
        <li>
          <span class="txt" title="${{esc(c.subject)}}">• ${{esc(cleanSubject(c.subject))}}</span>
          <span class="dt">${{esc(String(c.date || "").slice(5))}}</span>
        </li>`).join("") || `<li><span class="txt">최근 수정 내역 없음</span></li>`;

      // 아코디언 요약 텍스트 갱신
      const rels = gh.releases || [];
      const runs = gh.runs || [];
      document.getElementById("accReleaseSummary").textContent =
        `버전 ${{rels.length}}개 · 총 ${{gh.total_release_downloads ?? 0}}회 다운로드 · 최근 검사 ${{runs.length}}건`;
      document.getElementById("accIssueSummary").textContent =
        `문의 ${{openCount}}건 · 최근 커밋 ${{commits.length}}건`;
      document.getElementById("accDevSummary").textContent =
        `브랜치 ${{g.branch}} (${{g.head_sha}}) · 수정 ${{g.modified_count}}개`;

      // 상세 테이블 채우기 (아코디언 내부)
      document.getElementById("releasesBody").innerHTML = rels.length
        ? rels.map((r) => {{
            const a = (r.assets || [])[0];
            return `<tr>
              <td><a href="${{esc(r.url)}}" target="_blank" rel="noopener noreferrer"><b>${{esc(r.tag_name)}}</b></a></td>
              <td>${{esc(r.published_at || "-")}}</td>
              <td>${{a ? esc(a.size_mb + " MB") : "-"}}</td>
              <td><b>${{Number(r.downloads || 0)}}</b></td>
            </tr>`;
          }}).join("")
        : `<tr><td colspan="4">게시된 릴리스가 없습니다.</td></tr>`;

      document.getElementById("runsBody").innerHTML = runs.length
        ? runs.map((r) => {{
            const ok = r.conclusion === "success";
            const cls = r.conclusion ? (ok ? "ok" : "bad") : "warn";
            const label = r.conclusion || r.status || "-";
            return `<tr>
              <td><a href="${{esc(r.url)}}" target="_blank" rel="noopener noreferrer">${{esc(r.workflowName || "-")}}</a></td>
              <td><span class="pill ${{cls}}">${{esc(label)}}</span></td>
              <td><code>${{esc(String(r.headSha || "").slice(0, 7))}}</code></td>
              <td>${{esc(String(r.createdAt || "").slice(5, 16).replace("T", " "))}}</td>
            </tr>`;
          }}).join("")
        : `<tr><td colspan="4">실행 기록을 불러올 수 없습니다.</td></tr>`;

      const issues = gh.issues || [];
      document.getElementById("issuesBox").innerHTML = issues.length
        ? issues.slice(0, 6).map((it) => `<div>#${{it.number}} <a href="${{esc(it.url)}}" target="_blank" rel="noopener noreferrer">${{esc(it.title)}}</a> <span class="pill ${{it.state === "OPEN" ? "warn" : "neutral"}}">${{esc(it.state)}}</span></div>`).join("")
        : `현재 등록된 GitHub Issue가 없습니다. (이메일 문의: <code>tlwh11@gmail.com</code>)`;

      const refs = Array.isArray(tr.referrers) ? tr.referrers : [];
      document.getElementById("referrersLine").textContent = refs.length
        ? "유입 출처: " + refs.map((r) => `${{r.referrer}} (${{r.count}})`).join(" · ")
        : "아직 외부 유입 출처(Referrer) 데이터가 집계되지 않았습니다.";

      document.getElementById("commitsBody").innerHTML = commits.map((c) => `<tr>
        <td><code>${{esc(c.sha)}}</code></td>
        <td>${{esc(c.date)}}</td>
        <td>${{esc(c.subject)}}</td>
      </tr>`).join("");

      document.getElementById("devDetailBox").innerHTML = `
        <div>• 저장소 브랜치: <code>${{esc(g.branch)}}</code> · 최신 커밋 <code>${{esc(g.head_sha)}}</code> · 태그 <code>${{esc(g.latest_tag)}}</code></div>
        <div>• 작업 폴더 변경: 수정 ${{g.modified_count ?? 0}}건 / 미추적 ${{g.untracked_count ?? 0}}건</div>
        <div>• 운영 폴더(<code>${{esc(loc.ops_dir || "-")}}</code>): 가상환경 ${{loc.ops_venv_ready ? "O" : "X"}} · OAuth ${{loc.ops_oauth_ready ? "O" : "X"}} · YouTube 캐시 ${{loc.ops_cache_mb ?? 0}}MB</div>
        <div>• 검색 토픽: ${{(gh.topics || []).length ? gh.topics.map((t) => `<code>${{esc(t)}}</code>`).join(" ") : "없음"}}</div>
      `;

      const cmdList = document.getElementById("cmdList");
      cmdList.innerHTML = buildCommands(ver).map(([title, cmd], idx) => `
        <div class="cmd-row">
          <div><div style="font-size:11px;color:var(--muted);margin-bottom:2px;">${{esc(title)}}</div><pre id="cmd-${{idx}}">${{esc(cmd)}}</pre></div>
          <button class="copy-btn" type="button" data-idx="${{idx}}">복사</button>
        </div>`).join("");
      cmdList.querySelectorAll(".copy-btn").forEach((btn) => {{
        btn.addEventListener("click", async () => {{
          const text = document.getElementById("cmd-" + btn.dataset.idx)?.textContent || "";
          try {{
            await navigator.clipboard.writeText(text);
            btn.textContent = "복사됨!";
            setTimeout(() => {{ btn.textContent = "복사"; }}, 1200);
          }} catch {{}}
        }});
      }});
    }}

    async function refreshSnapshot(force = false) {{
      const btn = document.getElementById("refreshBtn");
      btn.disabled = true;
      try {{
        const res = await fetch("/api/snapshot" + (force ? "?refresh=1" : ""));
        if (res.ok) renderSnapshot(await res.json());
      }} finally {{
        btn.disabled = false;
      }}
    }}

    document.getElementById("refreshBtn").addEventListener("click", () => refreshSnapshot(true));
    document.getElementById("runChecksBtn").addEventListener("click", async () => {{
      const btn = document.getElementById("runChecksBtn");
      const box = document.getElementById("checkResultBox");
      btn.disabled = true;
      box.classList.remove("hidden");
      box.textContent = "전체 기능(UI 142건 + 패키징/대시보드 테스트) 작동 검사 중...";
      try {{
        const res = await fetch("/api/run-checks", {{ method: "POST" }});
        const data = await res.json();
        box.textContent = `[${{data.checked_at || "-"}}] 작동 검사 결과: ${{data.ok ? "모두 통과 ✓" : "일부 실패 !"}}\n\n[UI 검사]\n${{data.node_summary || "-"}}\n\n[패키징·대시보드 검사]\n${{data.python_summary || "-"}}`;
      }} catch (err) {{
        box.textContent = "점검 실행 오류: " + (err?.message || err);
      }} finally {{
        btn.disabled = false;
      }}
    }});

    if (INITIAL_SNAPSHOT) renderSnapshot(INITIAL_SNAPSHOT);
    else void refreshSnapshot(false);
  </script>
</body>
</html>
"""


def _is_local_request(headers: Any, client_ip: str) -> bool:
    if client_ip not in ("127.0.0.1", "::1", "localhost"):
        return False
    host = str(headers.get("Host") or "").split(":")[0].lower()
    if host and host not in ("127.0.0.1", "localhost"):
        return False
    for origin_hdr in ("Origin", "Referer"):
        raw = str(headers.get(origin_hdr) or "").strip()
        if raw:
            parsed = urlparse(raw)
            if (parsed.hostname or "").lower() not in ("127.0.0.1", "localhost"):
                return False
    return True


def make_handler(
    *,
    root_dir: Path = ROOT_DIR,
    ops_dir: Path = DEFAULT_OPS_DIR,
    repo: str = DEFAULT_REPO,
    pages_url: str = DEFAULT_PAGES_URL,
):
    cache_lock = threading.Lock()
    cached_snapshot: dict[str, Any] = {"ts": 0.0, "data": None}

    def _get_snapshot(*, force: bool = False) -> dict[str, Any]:
        with cache_lock:
            now = time.monotonic()
            if not force and cached_snapshot["data"] is not None and (now - cached_snapshot["ts"]) < 15.0:
                return cached_snapshot["data"]
        snap = build_snapshot(root_dir=root_dir, ops_dir=ops_dir, repo=repo, pages_url=pages_url)
        with cache_lock:
            cached_snapshot["ts"] = time.monotonic()
            cached_snapshot["data"] = snap
        return snap

    class _DevDashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if not _is_local_request(self.headers, self.client_address[0]):
                self._send_json({"ok": False, "detail": "Local loopback only"}, status=HTTPStatus.FORBIDDEN)
                return
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                body = render_dashboard_html().encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path == "/api/snapshot":
                force = "refresh=1" in (parsed.query or "")
                self._send_json(_get_snapshot(force=force))
                return
            self._send_json({"ok": False, "detail": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if not _is_local_request(self.headers, self.client_address[0]):
                self._send_json({"ok": False, "detail": "Local loopback only"}, status=HTTPStatus.FORBIDDEN)
                return
            parsed = urlparse(self.path)
            if parsed.path == "/api/run-checks":
                self._send_json(run_quick_local_checks(root_dir=root_dir))
                return
            self._send_json({"ok": False, "detail": "Not found"}, status=HTTPStatus.NOT_FOUND)

    return _DevDashboardHandler


def _is_port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex((host, port)) == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="SnapPlayer 개발자 전용 로컬 관제 대시보드")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--snapshot", type=Path, default=None, help="정적 HTML 스냅샷만 생성하고 종료")
    parser.add_argument("--json", action="store_true", help="현재 상태 JSON을 표준출력으로 인쇄하고 종료")
    args = parser.parse_args()

    if args.json:
        print(json.dumps(build_snapshot(), ensure_ascii=False, indent=2))
        return 0

    if args.snapshot is not None:
        out_path = args.snapshot.expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(render_dashboard_html(build_snapshot()), encoding="utf-8")
        print(str(out_path))
        return 0

    url = f"http://127.0.0.1:{args.port}/"
    if _is_port_open("127.0.0.1", args.port):
        print(f"SnapPlayer Dev Console이 이미 실행 중입니다: {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    handler = make_handler()
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"SnapPlayer Developer Control Center: {url} (Ctrl+C 종료)")
    if not args.no_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
