"""개발자 전용 로컬 관제 대시보드(scripts/dev_dashboard.py) 단위·서버 테스트."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import scripts.dev_dashboard as dd


def test_collect_github_ops_handles_missing_gh_and_parses_mock_responses(monkeypatch) -> None:
    monkeypatch.setattr(dd, "_probe_http", lambda url, timeout=4.0: {"ok": True, "status": 200, "latency_ms": 42})

    no_gh = dd.collect_github_ops(gh_bin="")
    assert no_gh["gh_available"] is False
    assert no_gh["pages"]["status"] == 200

    def _fake_gh_json(_bin, args, timeout=12.0):
        joined = " ".join(args)
        if "repo view" in joined:
            return {
                "visibility": "PUBLIC",
                "isPrivate": False,
                "stargazerCount": 3,
                "forkCount": 1,
                "description": "demo",
                "homepageUrl": "https://tlwh1.github.io/SnapPlayer/",
                "repositoryTopics": [{"name": "windows"}, {"name": "subtitles"}],
            }
        if "run list" in joined:
            return [
                {
                    "databaseId": 101,
                    "workflowName": "SnapPlayer CI",
                    "status": "completed",
                    "conclusion": "success",
                    "createdAt": "2026-12-02T00:00:00Z",
                    "headSha": "abc1234",
                    "url": "https://github.com/tlwh1/SnapPlayer/actions/runs/101",
                }
            ]
        if "/traffic/views" in joined:
            return {"count": 12, "uniques": 4, "views": [{"timestamp": "2026-12-01T00:00:00Z", "count": 12, "uniques": 4}]}
        if "/traffic/clones" in joined:
            return {"count": 5, "uniques": 2}
        if "/traffic/popular/referrers" in joined:
            return [{"referrer": "github.com", "count": 6, "uniques": 3}]
        if "/releases" in joined:
            return [
                {
                    "tag_name": "v0.3.2",
                    "name": "SnapPlayer v0.3.2",
                    "published_at": "2026-12-01T13:26:11Z",
                    "html_url": "https://github.com/tlwh1/SnapPlayer/releases/tag/v0.3.2",
                    "assets": [{"name": "SnapPlayer-v0.3.2-win64-src.zip", "size": 7225974, "download_count": 7}],
                }
            ]
        if "issue list" in joined:
            return [{"number": 1, "title": "Need feature", "state": "OPEN", "url": "https://github.com/tlwh1/SnapPlayer/issues/1"}]
        return None

    monkeypatch.setattr(dd, "_run_gh_json", _fake_gh_json)
    ok_gh = dd.collect_github_ops(gh_bin="gh")
    assert ok_gh["gh_available"] is True
    assert ok_gh["stars"] == 3
    assert ok_gh["traffic"]["views_count"] == 12
    assert ok_gh["traffic"]["clones_count"] == 5
    assert ok_gh["total_release_downloads"] == 7
    assert ok_gh["open_issue_count"] == 1
    assert ok_gh["topics"] == ["windows", "subtitles"]


def test_dev_dashboard_server_serves_html_snapshot_and_blocks_foreign_origin(tmp_path: Path, monkeypatch) -> None:
    fake_snap = {
        "generated_at": "2026-12-02 08:25:00",
        "git": {
            "version": "0.3.2",
            "branch": "main",
            "head_sha": "5b1b7f2",
            "latest_tag": "v0.3.2",
            "version_matches_tag": True,
            "modified_count": 0,
            "untracked_count": 0,
            "commits": [],
        },
        "local": {"active_app": {"running": False}, "ops_exists": True, "ops_models_gb": 0.0, "ops_ffmpeg_ready": True},
        "github": {
            "visibility": "PUBLIC",
            "is_private": False,
            "stars": 0,
            "forks": 0,
            "topics": ["windows"],
            "runs": [],
            "traffic": {"views_count": 6, "views_uniques": 1, "daily_views": [], "clones_count": 1, "referrers": []},
            "releases": [],
            "total_release_downloads": 7,
            "issues": [],
            "open_issue_count": 0,
            "pages": {"ok": True, "status": 200, "latency_ms": 50},
        },
    }
    monkeypatch.setattr(dd, "build_snapshot", lambda **_kw: fake_snap)
    monkeypatch.setattr(dd, "run_quick_local_checks", lambda **_kw: {"ok": True, "checked_at": "08:25:00", "node_summary": "ok", "python_summary": "ok"})

    # 정적 HTML 렌더링 확인
    html_text = dd.render_dashboard_html(fake_snap)
    assert "SnapPlayer 내 앱 한눈에" in html_text
    assert "Developer Control Center" in html_text
    assert '<details class="acc">' in html_text
    assert "5b1b7f2" in html_text

    server = ThreadingHTTPServer(("127.0.0.1", 0), dd.make_handler(root_dir=tmp_path))
    port = server.server_address[1]
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
            assert resp.status == 200
            assert "Developer Control Center" in resp.read().decode("utf-8")

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot") as resp:
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
            assert payload["git"]["version"] == "0.3.2"

        # 외부 Origin 차단이 동작해야 함
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/run-checks",
            method="POST",
            headers={"Origin": "https://evil.example.com"},
        )
        try:
            urllib.request.urlopen(req)
            assert False, "Expected 403 Forbidden for external Origin"
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
    finally:
        server.shutdown()
        server.server_close()
