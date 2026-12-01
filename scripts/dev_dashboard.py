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
    """초기 스냅샷(선택)을 내장한 개발자 전용 로컬 관제 대시보드 HTML을 생성합니다."""
    initial_json = json.dumps(snapshot, ensure_ascii=False).replace("</", "<\\/") if snapshot else "null"
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>SnapPlayer Developer Control Center · Local Only</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #090d14;
      --panel: #111824;
      --panel-2: #172030;
      --border: #253147;
      --text: #edf2f9;
      --muted: #93a4be;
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
      font: 14px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", "Malgun Gothic", sans-serif;
    }}
    a {{ color: #93c5fd; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    code {{ font: 12.5px var(--mono); color: #cbd5e1; }}
    .wrap {{ max-width: 1320px; margin: 0 auto; padding: 20px 22px 56px; }}
    .topbar {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
      padding: 14px 18px; background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
    }}
    .brand {{ display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }}
    .brand h1 {{ margin: 0; font-size: 19px; letter-spacing: -0.02em; }}
    .lock-pill {{
      padding: 3px 9px; border-radius: 999px; font-size: 11.5px; font-weight: 700;
      background: rgba(16, 185, 129, 0.14); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.35);
    }}
    .actions {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }}
    .stamp {{ color: var(--muted); font: 12px var(--mono); }}
    .btn {{
      cursor: pointer; border: 1px solid var(--border); background: var(--panel-2); color: var(--text);
      padding: 8px 13px; border-radius: 9px; font-size: 13px; font-weight: 600;
    }}
    .btn:hover {{ background: #1e2a3f; }}
    .btn-primary {{ background: var(--blue); border-color: var(--blue); color: #fff; }}
    .btn-primary:hover {{ background: #2563eb; }}
    .btn:disabled {{ opacity: 0.55; cursor: wait; }}
    .kpi-grid {{
      display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-top: 16px;
    }}
    .card {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 16px 18px;
    }}
    .card-head {{
      display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px;
    }}
    .card h2 {{ margin: 0; font-size: 14.5px; color: #cbd5e1; font-weight: 700; }}
    .big-num {{ font-size: 26px; font-weight: 800; letter-spacing: -0.03em; line-height: 1.2; }}
    .sub {{ color: var(--muted); font-size: 12.5px; margin-top: 6px; }}
    .pill {{
      display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11.5px; font-weight: 700;
    }}
    .ok {{ background: rgba(16,185,129,0.16); color: #6ee7b7; }}
    .warn {{ background: rgba(245,158,11,0.16); color: #fcd34d; }}
    .bad {{ background: rgba(239,68,68,0.16); color: #fca5a5; }}
    .neutral {{ background: rgba(148,163,184,0.15); color: #cbd5e1; }}
    .two-col {{
      display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.85fr); gap: 14px; margin-top: 14px;
    }}
    .eq-col {{
      display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; margin-top: 14px;
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
    th, td {{ text-align: left; padding: 8px 6px; border-bottom: 1px solid var(--border); vertical-align: middle; }}
    th {{ color: var(--muted); font-weight: 600; font-size: 11.5px; }}
    .chart {{
      display: grid; grid-template-columns: repeat(14, minmax(0, 1fr)); gap: 6px; align-items: end;
      height: 108px; padding-top: 14px;
    }}
    .bar-col {{ display: flex; flex-direction: column; align-items: center; gap: 4px; height: 100%; justify-content: flex-end; }}
    .bar {{
      width: 100%; min-height: 4px; border-radius: 5px 5px 2px 2px; background: linear-gradient(180deg, #60a5fa, #2563eb);
    }}
    .bar-val {{ font: 10.5px var(--mono); color: #cbd5e1; }}
    .bar-date {{ font: 10px var(--mono); color: var(--muted); }}
    .shortcut-grid {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 10px; margin-top: 10px;
    }}
    .shortcut {{
      display: block; padding: 11px 12px; border-radius: 10px; background: var(--panel-2);
      border: 1px solid var(--border); color: var(--text);
    }}
    .shortcut:hover {{ border-color: var(--blue); text-decoration: none; background: #1c283c; }}
    .shortcut b {{ display: block; font-size: 13px; }}
    .shortcut span {{ display: block; font-size: 11.5px; color: var(--muted); margin-top: 2px; }}
    .cmd-list {{ display: flex; flex-direction: column; gap: 8px; margin-top: 8px; }}
    .cmd-row {{
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      padding: 8px 10px; border-radius: 8px; background: #0c111b; border: 1px solid var(--border);
    }}
    .cmd-row pre {{
      margin: 0; font: 12px/1.4 var(--mono); overflow-x: auto; white-space: pre-wrap; word-break: break-all; color: #e2e8f0;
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
      .two-col, .eq-col {{ grid-template-columns: 1fr; }}
    }}
    @media (max-width: 580px) {{
      .kpi-grid {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header class="topbar">
      <div class="brand">
        <h1>SnapPlayer Developer Control Center</h1>
        <span class="lock-pill">🔒 나만 보는 로컬 전용 (127.0.0.1)</span>
        <span id="repoVisPill" class="pill neutral">확인 중...</span>
      </div>
      <div class="actions">
        <span id="updatedStamp" class="stamp">로딩 중...</span>
        <button id="runChecksBtn" class="btn" type="button">⚡ 빠른 테스트 점검</button>
        <button id="refreshBtn" class="btn btn-primary" type="button">↻ 실시간 새로고침</button>
      </div>
    </header>

    <div id="checkResultBox" class="check-box hidden"></div>

    <section class="kpi-grid" aria-label="핵심 상태 요약">
      <article class="card">
        <div class="card-head"><h2>버전 · Git 상태</h2><span id="tagMatchPill" class="pill neutral">-</span></div>
        <div id="kpiVersion" class="big-num">-</div>
        <div id="kpiGitSub" class="sub">-</div>
      </article>
      <article class="card">
        <div class="card-head"><h2>CI · 홈페이지</h2><span id="ciStatusPill" class="pill neutral">-</span></div>
        <div id="kpiPages" class="big-num">-</div>
        <div id="kpiCiSub" class="sub">-</div>
      </article>
      <article class="card">
        <div class="card-head"><h2>14일 트래픽 · 다운로드</h2><span id="starsPill" class="pill neutral">★ 0</span></div>
        <div id="kpiTraffic" class="big-num">-</div>
        <div id="kpiTrafficSub" class="sub">-</div>
      </article>
      <article class="card">
        <div class="card-head"><h2>피드백 · 로컬 운영본</h2><span id="liveAppPill" class="pill neutral">-</span></div>
        <div id="kpiIssues" class="big-num">-</div>
        <div id="kpiLocalSub" class="sub">-</div>
      </article>
    </section>

    <section class="two-col">
      <article class="card">
        <div class="card-head">
          <h2>14일 일별 방문 추이 (오너 전용 Traffic API)</h2>
          <a href="https://github.com/tlwh1/SnapPlayer/graphs/traffic" target="_blank" rel="noopener noreferrer">GitHub Traffic 열기 ↗</a>
        </div>
        <div id="trafficChart" class="chart"></div>
        <div id="referrersLine" class="sub">유입 출처 확인 중...</div>
      </article>

      <article class="card">
        <div class="card-head">
          <h2>릴리스별 다운로드 현황</h2>
          <a href="https://github.com/tlwh1/SnapPlayer/releases" target="_blank" rel="noopener noreferrer">Releases ↗</a>
        </div>
        <table>
          <thead><tr><th>버전</th><th>배포일</th><th>ZIP 크기</th><th>다운로드</th></tr></thead>
          <tbody id="releasesBody"><tr><td colspan="4">불러오는 중...</td></tr></tbody>
        </table>
      </article>
    </section>

    <section class="eq-col">
      <article class="card">
        <div class="card-head">
          <h2>최근 GitHub Actions 실행 내역</h2>
          <a href="https://github.com/tlwh1/SnapPlayer/actions" target="_blank" rel="noopener noreferrer">Actions ↗</a>
        </div>
        <table>
          <thead><tr><th>워크플로우</th><th>상태</th><th>커밋</th><th>시각 (UTC)</th></tr></thead>
          <tbody id="runsBody"><tr><td colspan="4">불러오는 중...</td></tr></tbody>
        </table>
      </article>

      <article class="card">
        <div class="card-head">
          <h2>GitHub Issues &amp; 최근 커밋</h2>
          <a href="https://github.com/tlwh1/SnapPlayer/issues" target="_blank" rel="noopener noreferrer">Issues ↗</a>
        </div>
        <div id="issuesBox" class="sub" style="margin-bottom: 12px;">불러오는 중...</div>
        <table>
          <thead><tr><th>커밋</th><th>날짜</th><th>요약</th></tr></thead>
          <tbody id="commitsBody"><tr><td colspan="3">불러오는 중...</td></tr></tbody>
        </table>
      </article>
    </section>

    <section class="eq-col">
      <article class="card">
        <div class="card-head"><h2>관리 화면 원클릭 바로가기</h2></div>
        <div class="shortcut-grid">
          <a class="shortcut" href="https://github.com/tlwh1/SnapPlayer/actions" target="_blank" rel="noopener noreferrer">
            <b>GitHub Actions</b><span>CI 테스트 통과·실패 로그 확인</span>
          </a>
          <a class="shortcut" href="https://github.com/tlwh1/SnapPlayer/graphs/traffic" target="_blank" rel="noopener noreferrer">
            <b>Insights · Traffic</b><span>방문자·클론·유입 경로 통계</span>
          </a>
          <a class="shortcut" href="https://github.com/tlwh1/SnapPlayer/issues" target="_blank" rel="noopener noreferrer">
            <b>GitHub Issues</b><span>버그 제보·기능 요청 확인</span>
          </a>
          <a class="shortcut" href="https://github.com/tlwh1/SnapPlayer/releases" target="_blank" rel="noopener noreferrer">
            <b>Releases</b><span>배포 ZIP 버전·다운로드 수</span>
          </a>
          <a class="shortcut" href="https://github.com/notifications" target="_blank" rel="noopener noreferrer">
            <b>GitHub 알림함</b><span>이슈·댓글·CI 알림 모음</span>
          </a>
          <a class="shortcut" href="https://tlwh1.github.io/SnapPlayer/" target="_blank" rel="noopener noreferrer">
            <b>공식 홈페이지 (Pages)</b><span>소개·개인정보·약관 실서비스</span>
          </a>
          <a class="shortcut" href="https://console.cloud.google.com/apis/credentials" target="_blank" rel="noopener noreferrer">
            <b>Google Cloud OAuth</b><span>YouTube OAuth 심사/클라이언트</span>
          </a>
          <a id="liveAppShortcut" class="shortcut" href="http://127.0.0.1:4900/" target="_blank" rel="noopener noreferrer">
            <b>실행 중 SnapPlayer</b><span id="liveAppShortcutDesc">로컬 포트 탐지 중...</span>
          </a>
        </div>
      </article>

      <article class="card">
        <div class="card-head">
          <h2>자주 쓰는 개발·배포 명령어 (1클릭 복사)</h2>
          <span class="pill neutral">AGENTS.md 기준</span>
        </div>
        <div class="cmd-list" id="cmdList"></div>
        <div class="sub" style="margin-top: 10px;">
          버전 승격 기준: 내부 정리/테스트=유지 · 버그/안정화 묶음=<code>+0.0.1</code>(PATCH) · 신규 기능군=<code>+0.1.0</code>(MINOR) · 공개 ZIP 해시 변경 시 새 태그 게시
        </div>
      </article>
    </section>
  </div>

  <script>
    const INITIAL_SNAPSHOT = {initial_json};
    const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({{ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }}[c]));

    function buildCommands(ver) {{
      return [
        ["로컬 오프라인 Python 전수 테스트", String.raw`$env:HF_HUB_OFFLINE='1'; D:\\SnapPlayer\\.venv\\Scripts\\python.exe -m pytest -q --tb=short`],
        ["JS 문법 및 Node UI 테스트", String.raw`node --test tests\\*.cjs`],
        ["클린 배포 ZIP 빌드 (v" + ver + ")", String.raw`D:\\SnapPlayer\\.venv\\Scripts\\python.exe scripts\\build_dist.py --target build\\SnapPlayer-v` + ver + String.raw`-stage --clean --zip build\\SnapPlayer-v` + ver + String.raw`-win64-src.zip --no-oauth`],
        ["D:\\SnapPlayer 운영본 미러링", String.raw`robocopy "build\\SnapPlayer-v` + ver + String.raw`-stage" "D:\\SnapPlayer" /MIR /XD .venv data __pycache__ /XF youtube-account.dpapi youtube-oauth-client.json`],
        ["런타임·GPU 환경 진단", String.raw`D:\\SnapPlayer\\.venv\\Scripts\\python.exe cli.py --diagnose`],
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
      visPill.textContent = gh.is_private ? "PRIVATE" : (gh.visibility || "PUBLIC");
      visPill.className = "pill " + (gh.is_private ? "warn" : "ok");

      const ver = g.version || "-";
      document.getElementById("kpiVersion").textContent = "v" + ver;
      const tagPill = document.getElementById("tagMatchPill");
      tagPill.textContent = g.version_matches_tag ? ("태그 일치 · " + g.latest_tag) : ("직전 태그 " + (g.latest_tag || "-"));
      tagPill.className = "pill " + (g.version_matches_tag ? "ok" : "warn");
      document.getElementById("kpiGitSub").textContent =
        `브랜치 ${{g.branch}} · HEAD ${{g.head_sha}} · 수정 ${{g.modified_count}} / 미추적 ${{g.untracked_count}}`;

      const latestCi = (gh.runs || []).find((r) => String(r.workflowName || "").includes("SnapPlayer CI"));
      const ciPill = document.getElementById("ciStatusPill");
      const ciOk = latestCi && latestCi.conclusion === "success";
      ciPill.textContent = latestCi ? (ciOk ? "CI 통과" : (latestCi.conclusion || latestCi.status)) : "미확인";
      ciPill.className = "pill " + (ciOk ? "ok" : "bad");
      document.getElementById("kpiPages").textContent = pg.ok ? `Pages HTTP ${{pg.status}}` : `Pages 오류 (${{pg.status || 0}})`;
      document.getElementById("kpiCiSub").textContent =
        `응답 ${{pg.latency_ms || 0}}ms · 최근 CI ${{latestCi ? String(latestCi.createdAt || "").slice(0, 16).replace("T", " ") : "-"}}`;

      document.getElementById("starsPill").textContent = `★ ${{gh.stars ?? 0}} · 포크 ${{gh.forks ?? 0}}`;
      document.getElementById("kpiTraffic").textContent = `${{tr.views_count ?? 0}}뷰 / ${{gh.total_release_downloads ?? 0}}다운`;
      document.getElementById("kpiTrafficSub").textContent =
        `14일 순방문 ${{tr.views_uniques ?? 0}}명 · 클론 ${{tr.clones_count ?? 0}}회 · 토픽 ${{(gh.topics || []).length}}개`;

      const active = loc.active_app || {{}};
      const appPill = document.getElementById("liveAppPill");
      appPill.textContent = active.running ? `앱 실행 중 (:${{active.port}})` : "앱 종료됨";
      appPill.className = "pill " + (active.running ? "ok" : "neutral");
      document.getElementById("kpiIssues").textContent = `이슈 ${{gh.open_issue_count ?? 0}}건`;
      document.getElementById("kpiLocalSub").textContent =
        `운영폴더: ${{loc.ops_exists ? "준비" : "없음"}} · 모델 ${{loc.ops_models_gb ?? 0}}GB · FFmpeg ${{loc.ops_ffmpeg_ready ? "O" : "X"}}`;

      const liveLink = document.getElementById("liveAppShortcut");
      const liveDesc = document.getElementById("liveAppShortcutDesc");
      if (active.running && active.url) {{
        liveLink.href = active.url;
        liveDesc.textContent = `v${{active.version}} · PID ${{active.pid}} · ${{active.gpu_name}}`;
      }} else {{
        liveLink.href = "http://127.0.0.1:4900/";
        liveDesc.textContent = "현재 미실행 (start_snapplayer.bat로 실행)";
      }}

      // 14일 트래픽 바 차트
      const chart = document.getElementById("trafficChart");
      const daily = Array.isArray(tr.daily_views) ? tr.daily_views.slice(-14) : [];
      const maxViews = Math.max(1, ...daily.map((d) => Number(d.count || 0)));
      if (!daily.length) {{
        chart.innerHTML = `<div class="sub">집계된 일별 트래픽 데이터가 아직 없습니다.</div>`;
      }} else {{
        chart.innerHTML = daily.map((d) => {{
          const cnt = Number(d.count || 0);
          const pct = cnt > 0 ? Math.max(10, Math.round((cnt / maxViews) * 100)) : 4;
          const label = String(d.timestamp || "").slice(5, 10);
          return `<div class="bar-col" title="${{esc(label)}}: ${{cnt}}회 (순방문 ${{Number(d.uniques || 0)}}명)">
            <span class="bar-val">${{cnt || ""}}</span>
            <div class="bar" style="height:${{pct}}%"></div>
            <span class="bar-date">${{esc(label)}}</span>
          </div>`;
        }}).join("");
      }}
      const refs = Array.isArray(tr.referrers) ? tr.referrers : [];
      document.getElementById("referrersLine").textContent = refs.length
        ? "유입 출처: " + refs.map((r) => `${{r.referrer}} (${{r.count}})`).join(" · ")
        : "아직 외부 유입 출처(Referrer) 데이터가 집계되지 않았습니다.";

      // 릴리스 테이블
      const relBody = document.getElementById("releasesBody");
      const rels = gh.releases || [];
      relBody.innerHTML = rels.length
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

      // CI 실행 테이블
      const runsBody = document.getElementById("runsBody");
      const runs = gh.runs || [];
      runsBody.innerHTML = runs.length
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

      // Issues & Commits
      const issuesBox = document.getElementById("issuesBox");
      const issues = gh.issues || [];
      issuesBox.innerHTML = issues.length
        ? issues.slice(0, 4).map((it) => `<div>#${{it.number}} <a href="${{esc(it.url)}}" target="_blank" rel="noopener noreferrer">${{esc(it.title)}}</a> <span class="pill ${{it.state === "OPEN" ? "warn" : "neutral"}}">${{esc(it.state)}}</span></div>`).join("")
        : `현재 열리거나 최근 등록된 GitHub Issue가 없습니다. (메일 창구: <code>tlwh11@gmail.com</code>)`;

      const commitsBody = document.getElementById("commitsBody");
      const commits = g.commits || [];
      commitsBody.innerHTML = commits.map((c) => `<tr>
        <td><code>${{esc(c.sha)}}</code></td>
        <td>${{esc(c.date)}}</td>
        <td>${{esc(c.subject)}}</td>
      </tr>`).join("");

      // 명령어 목록
      const cmdList = document.getElementById("cmdList");
      cmdList.innerHTML = buildCommands(ver).map(([title, cmd], idx) => `
        <div class="cmd-row">
          <div><div style="font-size:11.5px;color:var(--muted);margin-bottom:2px;">${{esc(title)}}</div><pre id="cmd-${{idx}}">${{esc(cmd)}}</pre></div>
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
      box.textContent = "빠른 오프라인 점검(Node UI 142건 + 패키징/대시보드 테스트) 실행 중...";
      try {{
        const res = await fetch("/api/run-checks", {{ method: "POST" }});
        const data = await res.json();
        box.textContent = `[${{data.checked_at || "-"}}] 전체 결과: ${{data.ok ? "PASS" : "FAIL"}}\n\n[Node UI]\n${{data.node_summary || "-"}}\n\n[Python Packaging & Dev]\n${{data.python_summary || "-"}}`;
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
