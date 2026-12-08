"""PyWebView 데스크톱 셸 · 런처 · 워커 프로세스 · 관제 대시보드 · 배포 패키징 · E2E/디자인 토큰 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_desktop_app.py]
# ══════════════════════════════════════════════════════════════════════════════

from copy import deepcopy
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import desktop_app
import server


ROOT = Path(__file__).resolve().parent.parent


def test_desktop_shell_dom_and_headless_launcher_present() -> None:
    index_html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
    bat = (ROOT / "start_snapplayer.bat").read_text(encoding="utf-8")

    for elem_id in (
        "desktopTopbar",
        "windowResizeEdges",
        "desktopWindowControls",
        "winMinBtn",
        "winMaxBtn",
        "winCloseBtn",
        "appShutdownOverlay",
        "appShutdownSteps",
    ):
        assert f'id="{elem_id}"' in index_html, f"#{elem_id} 요소가 ui/index.html에 있어야 합니다."

    assert "initDesktopShellIntegration" in app_js
    assert "__snapDesktopUpdateShutdown" in app_js
    assert (ROOT / "ui" / "app_icon.ico").is_file(), "작업표시줄용 ui/app_icon.ico 파일이 존재해야 합니다."
    assert desktop_app.ensure_app_icon().is_file()
    assert "desktop_app.py" in bat
    assert "pythonw.exe" in bat
    assert "--console" in bat


def test_admin_shutdown_endpoints_auth_and_steps(monkeypatch) -> None:
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    monkeypatch.setenv("SNAPPLAYER_RESTART_TOKEN", "secret-desktop-token")
    # 토큰 누락/불일치 거부
    assert client.post("/api/admin/shutdown").status_code == 403
    assert client.get("/api/admin/shutdown/status").status_code == 403

    called = {"count": 0}
    fake_snapshot = {
        "active": True,
        "done": False,
        "phase": "saving",
        "pid": 1234,
        "port": 4900,
        "steps": [
            {"id": "saving", "label": "재생 세션 · 작업 상태 저장", "status": "running", "detail": "저장 중"},
            {"id": "stopping_workers", "label": "실행 중인 AI · FFmpeg 작업 정리", "status": "pending", "detail": ""},
            {"id": "releasing_models", "label": "AI 모델 메모리 · 스트림 해제", "status": "pending", "detail": ""},
            {"id": "closing_server", "label": "로컬 서버 안전 종료", "status": "pending", "detail": ""},
        ],
    }

    def _fake_start():
        called["count"] += 1
        return dict(fake_snapshot)

    monkeypatch.setattr(server, "start_graceful_shutdown", _fake_start)
    monkeypatch.setattr(server, "get_shutdown_status", lambda: dict(fake_snapshot))

    headers = {"X-Substream-Restart-Token": "secret-desktop-token"}
    res_post = client.post("/api/admin/shutdown", headers=headers)
    assert res_post.status_code == 202
    assert called["count"] == 1
    body = res_post.json()
    assert body["ok"] is True
    assert [s["id"] for s in body["steps"]] == [
        "saving",
        "stopping_workers",
        "releasing_models",
        "closing_server",
    ]

    res_get = client.get("/api/admin/shutdown/status", headers=headers)
    assert res_get.status_code == 200
    assert res_get.json()["phase"] == "saving"


def test_window_bridge_state_and_fullscreen_toggle(monkeypatch, tmp_path: Path) -> None:
    class DummyNative:
        is_fullscreen = False
        WindowState = "Normal"

    class DummyWindow:
        def __init__(self) -> None:
            self.native = DummyNative()
            self.minimized = False
            self.destroyed = False

        def minimize(self) -> None:
            self.minimized = True

        def toggle_fullscreen(self) -> None:
            self.native.is_fullscreen = not self.native.is_fullscreen

        def destroy(self) -> None:
            self.destroyed = True

    session = desktop_app.DesktopAppSession(
        restart=False, preferred_port=4988, window_state_path=tmp_path / "window_state.json"
    )
    session.window = DummyWindow()
    session.server_pid = 4321
    bridge = desktop_app.WindowBridge(session)

    st = bridge.get_window_state()
    assert st["desktop"] is True
    assert st["fullscreen"] is False
    assert st["server_pid"] == 4321

    # 이미 False면 toggle_fullscreen 미호출
    assert bridge.set_fullscreen(False) == {"fullscreen": False}
    assert bridge.set_fullscreen(True) == {"fullscreen": True}
    # 이미 True면 중복 토글 방지
    assert bridge.set_fullscreen(True) == {"fullscreen": True}
    assert bridge.set_fullscreen(False) == {"fullscreen": False}

    bridge.minimize()
    assert session.window.minimized is True


@pytest.mark.parametrize("previous_state", ["Normal", "Maximized"])
def test_youtube_fullscreen_fills_client_and_restores_docked_view(monkeypatch, tmp_path: Path, previous_state: str) -> None:
    def rect(x, y, width, height):
        return SimpleNamespace(X=x, Y=y, Width=width, Height=height)

    class Child:
        Visible = True
        Bounds = rect(40, 160, 1200, 680)

        def SetBounds(self, *bounds):
            self.Bounds = rect(*bounds)

        def BringToFront(self):
            pass

        def Focus(self):
            self.focused = True

    class Host:
        WindowState = previous_state
        ClientSize = rect(0, 0, 1280, 860)
        Handle = SimpleNamespace(ToInt64=lambda: 0)
        is_fullscreen = False
        toggles = 0

        def toggle_fullscreen(self):
            self.toggles += 1
            self.is_fullscreen = not self.is_fullscreen
            self.WindowState = "Maximized" if self.is_fullscreen else "Normal"
            self.ClientSize = rect(0, 0, 2560, 1440) if self.is_fullscreen else rect(0, 0, 1280, 860)

    host, child = Host(), Child()
    session = desktop_app.DesktopAppSession(window_state_path=tmp_path / "window_state.json")
    session.window = SimpleNamespace(native=host)
    session._yt_home_ctrl = child
    session._yt_home_visible = True
    session._yt_home_ready = True
    script_calls = []
    session._yt_home_core = SimpleNamespace(ContainsFullScreenElement=True, ExecuteScriptAsync=script_calls.append)
    monkeypatch.setattr(session, "persist_window_state", lambda: True)
    monkeypatch.setattr(desktop_app.sys, "platform", "win32")

    assert session._set_youtube_home_fullscreen(host, True) is True
    assert desktop_app._rect_bounds(child.Bounds) == (0, 0, 2560, 1440)
    assert child.focused
    session.sync_youtube_home_browser({"visible": False})
    assert child.Visible and host.is_fullscreen
    assert desktop_app.WindowBridge(session).set_fullscreen(False) == {"fullscreen": True}

    session.sync_youtube_home_browser({
        "visible": True,
        "x": 30, "y": 100, "width": 2470, "height": 1300,
        "viewportWidth": 2560, "viewportHeight": 1440,
    })
    assert session._set_youtube_home_fullscreen(host, False) is False
    assert desktop_app._rect_bounds(child.Bounds) == (40, 160, 1200, 680)
    assert host.WindowState == previous_state
    assert host.toggles == 2

    assert session._set_youtube_home_fullscreen(host, True) is True
    session.sync_youtube_home_browser({"visible": False, "exitFullscreen": True})
    assert not host.is_fullscreen and not child.Visible
    assert host.WindowState == previous_state
    assert len(script_calls) == 1 and "document.exitFullscreen()" in script_calls[0]


def test_desktop_persistent_profile_and_takeover_flag(tmp_path: Path) -> None:
    src = (ROOT / "desktop_app.py").read_text(encoding="utf-8")
    assert "private_mode=False" in src, "WebView2 localStorage 영속화를 위해 private_mode=False여야 합니다."
    assert "WEBVIEW_PROFILE_DIR" in src and "storage_path=" in src

    desktop_app._write_takeover_flag(tmp_path, 999999)
    assert desktop_app._consume_takeover_flag(tmp_path, 999999) is True
    assert desktop_app._consume_takeover_flag(tmp_path, 999999) is False

    x, y = desktop_app._compute_initial_centered_origin(1360, 860)
    assert (x is None and y is None) or (x >= 0 and y >= 0)


def test_window_maximized_state_persistence_and_win11_full_buffer_defaults(tmp_path: Path) -> None:
    state_file = tmp_path / "window_state.json"
    assert desktop_app.load_window_state(state_file) == {"maximized": False, "normal_bounds": None}

    desktop_app.save_window_state(
        maximized=True,
        normal_bounds=(120, 80, 1360, 860),
        state_path=state_file,
    )
    loaded = desktop_app.load_window_state(state_file)
    assert loaded == {"maximized": True, "normal_bounds": (120, 80, 1360, 860)}

    # 잘못된 크기의 normal_bounds는 무시되어야 함
    desktop_app.save_window_state(
        maximized=False,
        normal_bounds=(0, 0, 100, 100),
        state_path=state_file,
    )
    assert desktop_app.load_window_state(state_file) == {"maximized": False, "normal_bounds": None}

    # 세션 초기 생성 시 저장된 최대화 상태 복원 확인
    desktop_app.save_window_state(
        maximized=True,
        normal_bounds=(200, 100, 1360, 860),
        state_path=state_file,
    )
    session = desktop_app.DesktopAppSession(
        restart=False,
        preferred_port=4989,
        window_state_path=state_file,
    )
    assert session._manual_maximized is True
    assert session._normal_bounds == (200, 100, 1360, 860)

    # Full 버퍼 기본값 및 선행 버퍼 선택 UI 폐기 검증
    html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    assert 'name="playerBufferStrategy"' not in html
    assert 'id="playerLookaheadSec"' not in html
    assert "3분 선행 버퍼" not in html
    assert 'id="liveStageMixerBtn"' not in html
    assert 'class="cp-hud-sep"' in html

    from api.schemas import CreatePlayerSessionRequest
    from core.domain.models import LivePlayerOptions

    req = CreatePlayerSessionRequest(video_path="dummy.mp4")
    opts = LivePlayerOptions(video_path="dummy.mp4")
    assert req.buffer_mode == "full" and float(req.lookahead_sec) == 0.0
    assert opts.buffer_mode == "full" and float(opts.lookahead_sec) == 0.0


def test_window_restore_uses_saved_monitor_and_centers_invalid_bounds(monkeypatch, tmp_path: Path) -> None:
    def rect(x, y, width, height):
        return SimpleNamespace(X=x, Y=y, Width=width, Height=height)

    primary = SimpleNamespace(WorkingArea=rect(0, 0, 1920, 1040))
    secondary = SimpleNamespace(WorkingArea=rect(-1600, 0, 1600, 860))
    system = ModuleType("System")
    system.Drawing = SimpleNamespace(Size=lambda w, h: (w, h))
    windows = ModuleType("System.Windows")
    windows.Forms = SimpleNamespace(
        FormStartPosition=SimpleNamespace(Manual="manual"),
        Screen=SimpleNamespace(AllScreens=[primary, secondary], PrimaryScreen=primary),
    )
    system.Windows = windows
    monkeypatch.setitem(sys.modules, "System", system)
    monkeypatch.setitem(sys.modules, "System.Drawing", system.Drawing)
    monkeypatch.setitem(sys.modules, "System.Windows", windows)
    monkeypatch.setitem(sys.modules, "System.Windows.Forms", windows.Forms)

    class NativeWindow:
        DeviceDpi = 96

        def SetBounds(self, *bounds):
            self.bounds = bounds

    native = NativeWindow()
    session = desktop_app.DesktopAppSession(window_state_path=tmp_path / "window_state.json")
    saved = (-1510, 40, 1200, 760)
    session._normal_bounds = saved
    assert session._restore_normal_window(native) == (secondary.WorkingArea, True)
    assert native.bounds == saved

    # 모니터 분리, 화면 밖에 걸친 위치, 최소 크기 위반은 모두 주 모니터 기본값으로 복구합니다.
    windows.Forms.Screen.AllScreens = [primary]
    for invalid in (saved, (1200, 70, 1360, 860), (100, 100, 999, 660), (100, 100, 8000, 8000)):
        session._normal_bounds = invalid
        assert session._restore_normal_window(native) == (primary.WorkingArea, False)
        assert native.bounds == (280, 90, 1360, 860)

    # 작업표시줄로 인해 기본 크기보다 작은 화면에서도 창 전체가 보입니다.
    primary.WorkingArea = rect(0, 32, 1024, 600)
    session._normal_bounds = None
    assert session._restore_normal_window(native) == (primary.WorkingArea, False)
    assert native.bounds == (0, 32, 1024, 600)
    assert native.MinimumSize == (1000, 600)


def test_window_shutdown_records_environment_before_server_steps(monkeypatch, tmp_path: Path) -> None:
    state_path = tmp_path / "window_state.json"
    session = desktop_app.DesktopAppSession(window_state_path=state_path)
    session._normal_bounds = (667, 493, 1360, 860)
    bridge = desktop_app.WindowBridge(session)
    assert bridge.get_player_split() == {"saved": False}
    assert bridge.save_player_split(36.25) is True

    payloads = []
    monkeypatch.setattr(session, "_push_shutdown_ui", lambda payload: payloads.append(deepcopy(payload)))
    monkeypatch.setattr(session, "cleanup_owner_resources", lambda: None)
    monkeypatch.setattr(desktop_app.time, "sleep", lambda *_: None)
    session.execute_graceful_shutdown()

    assert payloads[0]["phase"] == "environment"
    assert payloads[0]["steps"][0]["status"] == "running"
    assert payloads[-1]["steps"][0]["status"] == "done"
    assert desktop_app.load_window_state(state_path)["normal_bounds"] == (667, 493, 1360, 860)
    reloaded = desktop_app.WindowBridge(desktop_app.DesktopAppSession(window_state_path=state_path))
    assert reloaded.get_player_split() == {"saved": True, "percent": 36.25}
    assert reloaded.save_player_split(None) is True
    assert reloaded.get_player_split() == {"saved": True, "percent": None}


def test_system_runtime_revision_and_dev_reload_payload(monkeypatch, tmp_path: Path) -> None:
    import json
    import re
    import server

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    health = client.get("/api/health").json()
    assert health["started_at"] == server.SERVER_STARTED_AT
    assert health["ui_rev"] == server.BOOT_CODE_REVISION["ui_rev"]
    assert health["server_rev"] == server.BOOT_CODE_REVISION["server_rev"]

    status = client.get("/api/system/status").json()
    rt = status["runtime"]
    assert rt["pid"] > 0
    assert rt["server_rev"] == server.BOOT_CODE_REVISION["server_rev"]
    assert rt["server_restart_needed"] is False
    assert rt["ui_reload_needed"] is False

    # 디스크 상 서버 파일이 변경된 경우 server_restart_needed가 True로 보고되어야 함
    fake_boot = {**server.BOOT_CODE_REVISION, "server_rev": "deadbeef"}
    monkeypatch.setattr(server, "BOOT_CODE_REVISION", fake_boot)
    mismatch = client.get("/api/system/status").json()["runtime"]
    assert mismatch["server_restart_needed"] is True

    # DesktopAppSession._apply_development_reload()가 구조화된 JSON 지문을 sessionStorage에 기록하는지 검증
    session = desktop_app.DesktopAppSession(window_state_path=tmp_path / "window_state.json")
    session.server_pid = 1001
    old_ui = (("ui/app.js", 1, 10),)
    old_srv = (("server.py", 1, 10),)
    old_launcher = (("desktop_app.py", 1, 10),)
    new_ui = (("ui/app.js", 2, 12),)
    session._loaded_code = (old_ui, old_srv, old_launcher)
    monkeypatch.setattr(desktop_app, "_code_revision", lambda: (new_ui, old_srv, old_launcher))

    evaluated_scripts: list[str] = []

    class DummyWindow:
        def evaluate_js(self, script: str):
            evaluated_scripts.append(script)
            if script.startswith("window.__snapPrepareDevReload"):
                return True
            return None

    session.window = DummyWindow()
    assert session._apply_development_reload() is True
    reload_call = next(s for s in evaluated_scripts if "snapplayer.devReload" in s)
    match = re.search(r"sessionStorage\.setItem\('snapplayer\.devReload',\s*(.+?)\);\s*\}", reload_call)
    assert match is not None
    payload = json.loads(json.loads(match.group(1)))
    assert payload["uiChanged"] is True
    assert payload["serverChanged"] is False
    assert payload["launcherChanged"] is False
    assert payload["prevPid"] == 1001
    assert payload["nextUiRev"] and payload["nextUiRev"] != payload["prevUiRev"]

    root_dir = Path(__file__).resolve().parent.parent
    html = (root_dir / "ui" / "index.html").read_text(encoding="utf-8")
    for elem_id in ("settingsRuntimePid", "settingsServerStartedAt", "settingsCodeRevision"):
        assert f'id="{elem_id}"' in html


def test_compute_drag_restore_bounds_and_start_drag_bridge(tmp_path: Path, monkeypatch) -> None:
    """최대화 상태에서 드래그 시작 시 커서 비율을 유지한 복원 좌표를 계산하고 start_drag()를 안전히 실행합니다."""
    import desktop_app

    # 1920x1040 작업 영역, normal_bounds=1200x720, 커서 중앙 (960, 520) -> X = 960 - 600 = 360, Y = 520 - 360 = 160
    bx, by, bw, bh = desktop_app._compute_drag_restore_bounds(
        (960, 520),
        (0, 0, 1920, 1040),
        (100, 80, 1200, 720),
    )
    assert (bw, bh) == (1200, 720)
    assert bx == 360
    assert by == 160

    # 좌상단 모서리 커서 클램핑 검증
    cx, cy, _, _ = desktop_app._compute_drag_restore_bounds(
        (10, 5),
        (0, 0, 1920, 1040),
        (100, 80, 1200, 720),
    )
    assert cx >= 0 and cy >= 0

    session = desktop_app.DesktopAppSession(window_state_path=tmp_path / "window_state.json")
    bridge = desktop_app.WindowBridge(session)

    # 전체화면일 때는 드래그 차단
    monkeypatch.setattr(session, "_is_native_fullscreen", lambda: True)
    assert bridge.start_drag() == {"started": False, "maximized": False}

    # 일반/최대화 화면일 때는 restore_maximized=True로 Win32 HTCAPTION 드래그 호출
    calls: list[tuple[int, bool]] = []
    monkeypatch.setattr(session, "_is_native_fullscreen", lambda: False)
    monkeypatch.setattr(session, "_is_native_maximized", lambda: False)
    monkeypatch.setattr(
        session,
        "_send_win32_nclbutton",
        lambda hit_code, restore_maximized=False: calls.append((hit_code, restore_maximized)),
    )
    res = bridge.start_drag()
    assert res == {"started": True, "maximized": False}
    assert calls == [(2, True)]


def test_fetch_youtube_thumbnail_bytes_and_clipboard_ignore_caption(monkeypatch) -> None:
    """클립보드 알림 썸네일 조회의 mqdefault->hqdefault 폴백과 캐시·'무시' 문구를 검증합니다."""
    import sys
    import desktop_app

    desktop_app._CLIPBOARD_THUMB_CACHE.clear()
    desktop_app._CLIPBOARD_THUMB_HTTP = None
    assert desktop_app._fetch_youtube_thumbnail_bytes("invalid") is None

    tried: list[str] = []

    class _FakeResp:
        def __init__(self, payload: bytes):
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self) -> bytes:
            return self._payload

    def _fake_urlopen(req, timeout=1.4):
        tried.append(req.full_url)
        if "mqdefault.jpg" in req.full_url:
            raise OSError("404")
        return _FakeResp(b"\xff\xd8" + b"0" * 600)

    monkeypatch.setitem(sys.modules, "httpx", None)
    monkeypatch.setattr(desktop_app.urllib.request, "urlopen", _fake_urlopen)
    data = desktop_app._fetch_youtube_thumbnail_bytes("dQw4w9WgXcQ")
    assert data is not None and len(data) == 602
    assert len(tried) == 2
    assert tried[0].endswith("/mqdefault.jpg") and tried[1].endswith("/hqdefault.jpg")
    # 두 번째 조회는 인메모리 캐시 적중으로 네트워크 재호출 없이 즉시 반환되어야 함
    cached_data = desktop_app._fetch_youtube_thumbnail_bytes("dQw4w9WgXcQ")
    assert cached_data == data and len(tried) == 2

    src = (Path(__file__).resolve().parent.parent / "desktop_app.py").read_text(encoding="utf-8")
    assert '(244, 104, 74, "무시", "cancel")' in src


def test_launcher_changed_for_refresh_detection(monkeypatch) -> None:
    """실행 중 런처와 디스크 desktop_app.py 리비전이 다르면 --refresh 시 자동 인계 재시작을 선택합니다."""
    import json
    import desktop_app

    monkeypatch.setattr(desktop_app, "_code_revision", lambda: ((), (), (("desktop_app.py", 1, 10),)))
    disk_rev = desktop_app.summarize_code_revision(desktop_app._code_revision())["launcher_rev"]

    # 1) owner.launcher_rev 가 현재 디스크와 같으면 인플레이스 새로고침 유지 (False)
    assert desktop_app._launcher_changed_for_refresh({"launcher_rev": disk_rev, "port": 4900}) is False

    # 2) owner.launcher_rev 가 다르면 자동 인계 필요 (True)
    assert desktop_app._launcher_changed_for_refresh({"launcher_rev": "old_rev_1234", "port": 4900}) is True

    # 3) 구버전 owner(launcher_rev 미포함)면 /api/system/status runtime.launcher_restart_needed 로 판별
    class _StatusResp:
        def __init__(self, body: str):
            self._body = body.encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self) -> bytes:
            return self._body

    monkeypatch.setattr(
        desktop_app.urllib.request,
        "urlopen",
        lambda req, timeout=0.45: _StatusResp(json.dumps({"runtime": {"launcher_restart_needed": True}})),
    )
    assert desktop_app._launcher_changed_for_refresh({"port": 4900}) is True

    monkeypatch.setattr(
        desktop_app.urllib.request,
        "urlopen",
        lambda req, timeout=0.45: _StatusResp(json.dumps({"runtime": {"launcher_restart_needed": False}})),
    )
    assert desktop_app._launcher_changed_for_refresh({"port": 4900}) is False


def test_youtube_home_url_filter_and_rect_scaling() -> None:
    """내장 YouTube 홈 웹뷰가 재생 영상 URL·허용 호스트·DPI 스케일링을 정확히 판별합니다."""
    import desktop_app

    # 1) 재생 URL 추출/정규화 및 일반 탐색 URL 제외
    assert desktop_app._extract_playable_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&pp=ygUQ") == (
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )
    assert desktop_app._extract_playable_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=78s") == (
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=78s"
    )
    assert desktop_app._extract_playable_youtube_url("https://www.youtube.com/shorts/abcdefghijk") == (
        "https://www.youtube.com/shorts/abcdefghijk"
    )
    assert desktop_app._extract_playable_youtube_url("https://youtu.be/abcdefghijk?t=12") == (
        "https://www.youtube.com/watch?v=abcdefghijk&t=12"
    )
    assert desktop_app._extract_playable_youtube_url("https://www.youtube.com/") is None
    assert desktop_app._extract_playable_youtube_url("https://www.youtube.com/feed/subscriptions") is None
    assert desktop_app._extract_playable_youtube_url("https://www.youtube.com/@Fireship") is None
    assert desktop_app._extract_playable_youtube_url("https://www.youtube.com/results?search_query=ai") is None
    assert desktop_app._extract_playable_youtube_url("https://accounts.google.com/ServiceLogin") is None

    # 2) 내장 웹뷰 허용 도메인 판별 (YouTube + Google 지역별 로그인만 허용, 외부 도메인 차단)
    assert desktop_app._is_allowed_youtube_browser_url("https://www.youtube.com/") is True
    assert desktop_app._is_allowed_youtube_browser_url("https://accounts.google.com/v3/signin") is True
    assert desktop_app._is_allowed_youtube_browser_url("https://accounts.google.co.kr/accounts/SetSID") is True
    assert desktop_app._is_allowed_youtube_browser_url("https://consent.youtube.com/") is True
    assert desktop_app._is_allowed_youtube_browser_url("https://github.com/tlwh1/SnapPlayer") is False
    assert desktop_app._is_allowed_youtube_browser_url("javascript:alert(1)") is False
    assert "disableEmbeddedPasskeys" in desktop_app._YT_HOME_INJECT_JS
    assert "isConditionalMediationAvailable" in desktop_app._YT_HOME_INJECT_JS

    # 3) DOM CSS 좌표 -> WinForms DPI 픽셀 좌표 변환 (150% 스케일 기준)
    assert desktop_app._scale_dom_rect_to_client(
        {"x": 100, "y": 80, "width": 800, "height": 500, "viewportWidth": 1280, "viewportHeight": 800},
        1920,
        1200,
    ) == (150, 120, 1200, 750)
    assert desktop_app._scale_dom_rect_to_client(
        {"x": 0, "y": 0, "width": 20, "height": 20, "viewportWidth": 1280, "viewportHeight": 800},
        1280,
        800,
    ) is None

    # 4) PNG 무손실 프리뷰 Data URL 인코딩
    assert desktop_app._encode_png_data_url(b"") == ""
    assert desktop_app._encode_png_data_url(b"abc") == "data:image/png;base64,YWJj"


def test_youtube_webview_filters_ad_requests_without_blocking_video(monkeypatch) -> None:
    sdk = ModuleType("Microsoft.Web.WebView2.Core")
    sdk.CoreWebView2WebResourceContext = SimpleNamespace(All="all contexts")
    sdk.CoreWebView2WebResourceRequestSourceKinds = SimpleNamespace(All="all sources")
    monkeypatch.setitem(sys.modules, sdk.__name__, sdk)
    dotnet_io = ModuleType("System.IO")
    dotnet_io.MemoryStream = lambda content: content
    dotnet_text = ModuleType("System.Text")
    dotnet_text.Encoding = SimpleNamespace(UTF8=SimpleNamespace(GetBytes=lambda value: value.encode("utf-8")))
    monkeypatch.setitem(sys.modules, dotnet_io.__name__, dotnet_io)
    monkeypatch.setitem(sys.modules, dotnet_text.__name__, dotnet_text)

    class ResourceRequested:
        def __iadd__(self, callback):
            self.callback = callback
            return self

    rules = []
    core = SimpleNamespace(
        AddWebResourceRequestedFilter=lambda *args: rules.append(args),
        WebResourceRequested=ResourceRequested(),
        Environment=SimpleNamespace(CreateWebResourceResponse=lambda *args: args),
    )
    enabled = True
    desktop_app._install_youtube_ad_request_filter(core, lambda: enabled)
    assert ("*://*.doubleclick.net/*", "all contexts", "all sources") in rules
    assert ("*://www.youtube.com/pagead/*", "all contexts", "all sources") in rules
    assert ("*://*", "all contexts", "all sources") not in rules

    ad_urls = [
        "https://googleads.g.doubleclick.net/pagead/viewthroughconversion/123/",
        "https://static.doubleclick.net/instream/ad_status.js",
        "https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js",
        "https://www.googleadservices.com/pagead/conversion/123/",
        "https://www.youtube.com/pagead/adview?id=123",
        "https://www.youtube.com/api/stats/ads?ver=2",
        "https://youtubei.googleapis.com/youtubei/v1/player/ad_break?prettyPrint=false",
    ]
    content_urls = [
        "https://www.youtube.com/watch?v=abc12345678",
        "https://www.youtube.com/youtubei/v1/player",
        "https://www.youtube.com/youtubei/v1/get_watch",
        "https://www.youtube.com/api/stats/watchtime?v=abc12345678",
        "https://www.youtube.com/api/stats/ads-elsewhere",
        "https://rr1---sn.googlevideo.com/videoplayback?id=123",
        "https://i.ytimg.com/vi/abc12345678/hqdefault.jpg",
        "https://example.org/?url=https://ad.doubleclick.net/pagead/",
        "https://googleadservices.com.example.org/pagead/",
    ]
    for url in ad_urls + content_urls:
        args = SimpleNamespace(Request=SimpleNamespace(Uri=url), Response=None)
        core.WebResourceRequested.callback(core, args)
        if "/player/ad_break?" in url:
            assert args.Response == (b"{}", 200, "OK", "Content-Type: application/json\r\nCache-Control: no-store")
        elif url.endswith("/instream/ad_status.js"):
            assert args.Response == (
                b"window.google_ad_status = 1;",
                200,
                "OK",
                "Content-Type: application/javascript\r\nCache-Control: no-store",
            )
        elif url in ad_urls:
            assert args.Response == (None, 204, "No Content", "Cache-Control: no-store")
        else:
            assert args.Response is None
    enabled = False
    args = SimpleNamespace(Request=SimpleNamespace(Uri=ad_urls[-1]), Response=None)
    core.WebResourceRequested.callback(core, args)
    assert args.Response is None


def test_youtube_ad_filter_retry_keeps_current_child_and_rolls_forward_on_registration(monkeypatch, tmp_path: Path) -> None:
    system = ModuleType("System")
    system.Action = lambda handler: handler
    monkeypatch.setitem(sys.modules, "System", system)
    loaded = []
    added = []
    removed = []
    completions = []

    def register(script):
        added.append(script)
        return SimpleNamespace(
            IsFaulted=False, IsCanceled=False, Result=f"script-{len(added)}",
            GetAwaiter=lambda: SimpleNamespace(OnCompleted=completions.append),
        )

    core = SimpleNamespace(
        Source="https://www.youtube.com/watch?v=abc12345678",
        AddScriptToExecuteOnDocumentCreatedAsync=register,
        RemoveScriptToExecuteOnDocumentCreated=removed.append,
        Reload=lambda: loaded.append(core.Source),
    )
    session = desktop_app.DesktopAppSession(window_state_path=tmp_path / "window-state.json")
    session._yt_home_core = core
    session._yt_home_ready = True
    session._yt_home_script_id = "original"
    monkeypatch.setattr(session, "_run_on_ui_thread", lambda handler: handler(None))

    session.youtube_home_command("toggle_ad_filter")
    session.youtube_home_command("toggle_ad_filter")
    assert len(added) == 1 and added[0].startswith("window.__snapYoutubeDisableAdFilter = true;")
    assert not loaded and not removed
    completions.pop()()
    assert loaded == [core.Source] and removed == ["original"]
    assert session._yt_home_core is core
    assert session.get_youtube_home_state()["adFilterEnabled"] is False

    session.youtube_home_command("toggle_ad_filter")
    core.Source = "https://www.youtube.com/watch?v=late0000000"
    completions.pop()()
    assert len(loaded) == 1 and removed[-1] == "script-2"
    assert session.get_youtube_home_state()["adFilterEnabled"] is False

    session.youtube_home_command("toggle_ad_filter")
    assert added[-1] == desktop_app._YT_HOME_INJECT_JS
    completions.pop()()
    assert loaded[-1] == core.Source and removed[-1] == "script-1"
    assert session.get_youtube_home_state()["adFilterEnabled"] is True


def test_youtube_home_playback_uses_child_and_preserves_main_control_lookup(tmp_path: Path) -> None:
    import json
    import desktop_app

    session = desktop_app.DesktopAppSession(window_state_path=tmp_path / "win_state.json")

    class _Ctrl:
        def __init__(self, tag: str):
            self.Tag = tag
            self.CoreWebView2 = object()

    class _Collection(list):
        @property
        def Count(self) -> int:
            return len(self)

    class _Native:
        def __init__(self):
            self.Controls = _Collection([
                _Ctrl(desktop_app._YT_HOME_CONTROL_TAG),
                _Ctrl("main"),
            ])

    found = session._find_main_webview_control(_Native())
    assert found is not None and found.Tag == "main"

    scripts: list[str] = []
    snapshot = {"id": "dQw4w9WgXcQ", "seconds": 754.25, "playing": False}

    class _Task:
        Result = json.dumps(snapshot)

        def Wait(self, timeout: int) -> bool:
            return timeout > 0

    class _Core:
        def ExecuteScriptAsync(self, script: str) -> _Task:
            scripts.append(script)
            return _Task()

    session._run_on_ui_thread = lambda callback: callback(_Native())
    initialization_requests: list[object] = []
    session._ensure_youtube_home_browser = initialization_requests.append
    assert session.youtube_home_playback("restore", {**snapshot, "seconds": float("nan")}) is None
    assert session.youtube_home_playback("restore", {**snapshot, "requestId": "invalid token!"}) is None
    assert session.youtube_home_playback("restore", {**snapshot, "requestId": "yt-1"}) is True
    assert len(initialization_requests) == 1
    assert session._yt_home_return_preparing is True
    assert session._yt_home_pending_playback == {**snapshot, "requestId": "yt-1"}
    assert session._yt_home_pending_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=754s"
    session.youtube_home_playback("pause", {"requestId": "yt-1"})
    assert session._yt_home_return_preparing is False
    assert session._yt_home_pending_playback is None
    assert session.youtube_home_playback("restore", {**snapshot, "requestId": "yt-1"}) is False
    session._yt_home_core = _Core()
    assert session.youtube_home_playback("capture", {"id": snapshot["id"]}) == snapshot
    assert session.youtube_home_playback("resume", {"id": snapshot["id"]}) == snapshot
    assert scripts == [
        'window.__snapYoutubePlayback?.("capture", {"id": "dQw4w9WgXcQ"})',
        'window.__snapYoutubePlayback?.("resume", {"id": "dQw4w9WgXcQ"})',
    ]


def test_youtube_home_open_external_validates_http_url_and_ignores_local_paths(monkeypatch) -> None:
    session = desktop_app.DesktopAppSession()
    opened: list[str] = []
    monkeypatch.setattr(session, "_open_external_url", lambda url: opened.append(url) or True)

    with session._yt_home_lock:
        session._yt_home_state["url"] = "C:\\Users\\test\\Desktop"  # local path must never be opened
    session.youtube_home_command("open_external", "")
    assert opened == ["https://www.youtube.com/"]

    session.youtube_home_command("open_external", "file:///C:/Windows")
    assert opened[-1] == "https://www.youtube.com/"

    session.youtube_home_command("open_external", "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert opened[-1] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    assert desktop_app.DesktopAppSession._open_external_url(session, "C:\\Windows") is False
    assert desktop_app.DesktopAppSession._open_external_url(session, "about:blank") is False


def test_youtube_home_state_versions_native_updates() -> None:
    session = desktop_app.DesktopAppSession()
    old = session.get_youtube_home_state()
    with session._yt_home_lock:
        session._update_youtube_home_state_locked(url="https://www.youtube.com/watch?v=abc12345678", ready=True)
    current = session.get_youtube_home_state()
    assert current["revision"] > old["revision"]
    assert current["url"].endswith("abc12345678")
    assert old["ready"] is False and current["ready"] is True
    with session._yt_home_lock:
        session._update_youtube_home_state_locked(ready=True)
    assert session.get_youtube_home_state()["revision"] == current["revision"]


def test_youtube_home_recovers_top_level_renderer_and_releases_failed_child(monkeypatch) -> None:
    session = desktop_app.DesktopAppSession()
    calls = []
    child = SimpleNamespace(Visible=True, Dispose=lambda: calls.append("dispose"))
    native = SimpleNamespace(Controls=SimpleNamespace(Remove=lambda ctrl: calls.append(("remove", ctrl))))
    session._yt_home_ctrl = child
    session._yt_home_core = SimpleNamespace(Reload=lambda: calls.append("reload"))
    session._yt_home_ready = True
    session._yt_home_visible = True
    monkeypatch.setattr(session, "_push_youtube_home_event", lambda name, payload: calls.append((name, payload)))
    session._recover_youtube_home_browser(native, child, "RenderProcessExited")
    assert calls[-1] == "reload"
    assert session._yt_home_recovering and not child.Visible
    assert session.get_youtube_home_state()["ready"] is False
    assert session._yt_home_ctrl is child

    session._recover_youtube_home_browser(native, child, "BrowserProcessExited")
    assert ("remove", child) in calls and "dispose" in calls
    assert session._yt_home_ctrl is None and session._yt_home_core is None
    assert not session._yt_home_initializing and not session._yt_home_recovering
    assert session.get_youtube_home_state()["errorCode"] == "webview_process_failed"
    count = len(calls)
    session._recover_youtube_home_browser(native, child, "RenderProcessExited")
    assert len(calls) == count


def test_youtube_home_state_skips_duplicate_revision_pushes(monkeypatch) -> None:
    session = desktop_app.DesktopAppSession()
    pushed: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(session, "_push_youtube_home_event", lambda name, payload: pushed.append((name, payload)))

    session._push_youtube_home_state()
    assert len(pushed) == 1
    session._push_youtube_home_state()
    assert len(pushed) == 1

    with session._yt_home_lock:
        session._update_youtube_home_state_locked(ready=False)  # no-op change
    session._push_youtube_home_state()
    assert len(pushed) == 1

    with session._yt_home_lock:
        session._update_youtube_home_state_locked(ready=True)
    session._push_youtube_home_state()
    assert len(pushed) == 2
    assert pushed[-1][1]["ready"] is True


# ══════════════════════════════════════════════════════════════════════════════
# [test_console_launcher.py]
# ══════════════════════════════════════════════════════════════════════════════

import json
import os
from pathlib import Path
from types import SimpleNamespace

import console_launcher as launcher


def test_duplicate_launch_opens_existing_dashboard_without_owning_it(monkeypatch):
    opened = []
    monkeypatch.setattr(launcher, 'load_settings', lambda: SimpleNamespace(substream_host='127.0.0.1', substream_port=12345))
    monkeypatch.setattr(launcher, 'resolve_server_port', lambda *a, **kw: ('already_running', 12347))
    monkeypatch.setattr(launcher, 'open_dashboard_url', opened.append)
    monkeypatch.setattr(launcher, 'start_owned_process', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('duplicate worker')))
    assert launcher.run_console() == 0
    assert opened == ['http://127.0.0.1:12347']


def test_console_owner_lock_is_exclusive_and_released(tmp_path):
    first = launcher.ConsoleOwnerLock(tmp_path / 'owner.lock')
    second = launcher.ConsoleOwnerLock(tmp_path / 'owner.lock')
    assert first.acquire()
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()


def test_duplicate_launch_requests_restart_for_managed_owner(tmp_path, monkeypatch):
    opened = []

    class HeldLock:
        def __init__(self, path):
            pass

        def acquire(self):
            return False

        def release(self):
            pass

    owner_dir = tmp_path / 'data' / 'tmp'
    owner_dir.mkdir(parents=True)
    (owner_dir / 'console_owner.json').write_text(json.dumps({
        'launcher_pid': 100,
        'server_pid': 101,
        'port': 12347,
        'token': 'private',
    }))
    monkeypatch.setattr(launcher, 'BASE_DIR', tmp_path)
    monkeypatch.setattr(launcher, 'ConsoleOwnerLock', HeldLock)
    monkeypatch.setattr(launcher, 'load_settings', lambda: SimpleNamespace(substream_host='127.0.0.1', substream_port=12345))
    monkeypatch.setattr(launcher, 'resolve_server_port', lambda *a, **kw: ('already_running', 12347))
    monkeypatch.setattr(launcher, '_request_restart', lambda host, port, token: token == 'private')
    monkeypatch.setattr(launcher, '_wait_for_restart_owner', lambda **kwargs: opened.append(kwargs) or 0)
    monkeypatch.setattr(launcher, 'open_dashboard_url', lambda url: opened.append(url))
    assert launcher.run_console() == 0
    assert opened == ['http://127.0.0.1:12347']
    opened.clear()
    assert launcher.run_console(restart=True) == 0
    assert opened[0]['host'] == '127.0.0.1'
    assert opened[0]['port'] == 12347
    assert opened[0]['old_server_pid'] == 101


def test_restart_waits_for_old_owner_then_starts_new_server(monkeypatch):
    class Lock:
        attempts = 0

        def acquire(self):
            self.attempts += 1
            return self.attempts >= 2

        def release(self):
            pass

    health = iter([{'pid': 101}, None])
    monkeypatch.setattr(launcher, 'probe_app_health', lambda *a, **kw: next(health, None))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _seconds: None)
    monkeypatch.setattr(launcher, 'resolve_server_port', lambda *a, **kw: ('bind', 12347))
    monkeypatch.setattr(launcher, '_run_owned_server', lambda host, port, lock: (host, port, lock))
    owner_lock = Lock()
    result = launcher._wait_for_restart_owner(
        host='127.0.0.1', port=12347, old_server_pid=101, owner_lock=owner_lock,
    )
    assert result[0:2] == ('127.0.0.1', 12347)
    assert result[2] is owner_lock


def test_only_console_owner_opens_browser_using_actual_server_port(tmp_path, monkeypatch):
    events = []
    original_browser_env = os.environ.get('WEB_JONKU_NO_BROWSER')

    class Process:
        code = None

        def poll(self):
            return self.code

        def wait(self, timeout=None):
            self.code = 0
            return 0

        def close(self):
            events.append('process_closed')

    def spawn(args, *, cwd, env):
        assert env['WEB_JONKU_NO_BROWSER'] == '1'
        assert args[-1] == str(tmp_path / 'server.py')
        state = {'port': 12346, 'pid': 1234, 'url': 'http://127.0.0.1:12346'}
        from pathlib import Path
        Path(env['SUBSTREAM_LAUNCHER_STATE']).write_text(json.dumps(state))
        return Process()

    monkeypatch.setattr(launcher, 'BASE_DIR', tmp_path)
    monkeypatch.setattr(launcher, 'load_settings', lambda: SimpleNamespace(substream_host='127.0.0.1', substream_port=12345))
    monkeypatch.setattr(launcher, 'resolve_server_port', lambda *a, **kw: ('bind', 12345))
    monkeypatch.setattr(launcher, 'start_owned_process', spawn)
    monkeypatch.setattr(launcher, 'probe_app_health', lambda port, **kw: {'app': 'snapplayer', 'pid': 1234})
    monkeypatch.setattr(launcher, 'open_dashboard_url', lambda url: events.append(('browser', url)))
    monkeypatch.setattr(launcher, 'close_process_job', lambda: events.append('job_closed'))
    assert launcher.run_console() == 0
    assert events == [('browser', 'http://127.0.0.1:12346'), 'job_closed', 'process_closed']
    assert os.environ.get('WEB_JONKU_NO_BROWSER') == original_browser_env
    assert not list((tmp_path / 'data' / 'tmp').glob('console_[0-9a-f]*'))
    assert not (tmp_path / 'data' / 'tmp' / 'console_owner.json').exists()


def test_sse_iter_queue_unblocks_immediately_on_server_shutdown() -> None:
    import asyncio
    import queue
    import threading
    import server as srv

    srv._SERVER_STOP_EVENT.clear()
    sub_q: queue.Queue = queue.Queue()
    cleaned = False

    def cleanup() -> None:
        nonlocal cleaned
        cleaned = True

    async def _run() -> list[str]:
        chunks: list[str] = []

        def trigger_stop() -> None:
            import time
            time.sleep(0.05)
            srv._notify_all_sse_shutdown()

        t = threading.Thread(target=trigger_stop, daemon=True)
        t.start()
        async for chunk in srv._iter_sse_queue(sub_q, cleanup, initial_item={'ok': True}):
            chunks.append(chunk)
        return chunks

    try:
        items = asyncio.run(_run())
    finally:
        srv._SERVER_STOP_EVENT.clear()

    assert len(items) == 1
    assert '"ok": true' in items[0]
    assert cleaned is True


def test_restart_does_not_exit_new_console_when_http_restart_fails_or_lock_races(tmp_path, monkeypatch):
    owner_dir = tmp_path / 'data' / 'tmp'
    owner_dir.mkdir(parents=True)
    (owner_dir / 'console_owner.json').write_text(json.dumps({
        'launcher_pid': 777,
        'server_pid': 888,
        'port': 4900,
        'token': 'old-token',
    }), encoding='utf-8')

    killed: list[int | None] = []
    started: list[tuple[str, int]] = []

    class FakeLock:
        def __init__(self, _path):
            self.calls = 0

        def acquire(self):
            self.calls += 1
            # 첫 확인은 기존 런처(777) 보유, 이후 락 해제
            return self.calls >= 2

        def release(self):
            pass

    resolve_seq = iter([
        ('already_running', 4900),
        ('already_running', 4900),  # 락은 회수됐지만 소켓 종료 중인 레이스 상황
        ('bind', 4900),
    ])
    monkeypatch.setattr(launcher, 'BASE_DIR', tmp_path)
    monkeypatch.setattr(launcher, 'ConsoleOwnerLock', FakeLock)
    monkeypatch.setattr(launcher, 'load_settings', lambda: SimpleNamespace(substream_host='127.0.0.1', substream_port=4900))
    monkeypatch.setattr(launcher, 'resolve_server_port', lambda *a, **kw: next(resolve_seq, ('bind', 4900)))
    monkeypatch.setattr(launcher, 'probe_app_health', lambda *a, **kw: None)
    monkeypatch.setattr(launcher, '_request_restart', lambda *a, **kw: False)
    monkeypatch.setattr(launcher, '_terminate_pid_tree', lambda pid: killed.append(pid))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(launcher, '_run_owned_server', lambda host, port, lock: started.append((host, port)) or 0)

    rc = launcher.run_console(restart=True)
    assert rc == 0
    assert started == [('127.0.0.1', 4900)]
    # 정상 인계 시에는 구 server_pid(888)만 중단해 구 런처가 센티넬을 읽고 exit 0(pause 없음)으로 닫히게 함
    assert 888 in killed
    assert 777 not in killed
    assert launcher._restart_sentinel_path(owner_dir, 777).is_file()


def test_wait_for_restart_closes_old_bat_cmd_window_after_grace(tmp_path, monkeypatch):
    killed: list[int | None] = []
    started: list[int] = []

    class StickyLock:
        attempts = 0

        def acquire(self):
            self.attempts += 1
            return self.attempts >= 3

        def release(self):
            pass

    monkeypatch.setattr(launcher, 'BASE_DIR', tmp_path)
    monkeypatch.setattr(launcher, 'probe_app_health', lambda *a, **kw: None)
    monkeypatch.setattr(launcher, 'resolve_server_port', lambda *a, **kw: ('bind', 4900))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(launcher, '_terminate_pid_tree', lambda pid: killed.append(pid))
    monkeypatch.setattr(
        launcher,
        '_find_parent_bat_cmd_pid',
        lambda pid: 5550 if pid == 777 else 9990,
    )
    monkeypatch.setattr(launcher, '_run_owned_server', lambda host, port, lock: started.append(port) or 0)

    rc = launcher._wait_for_restart_owner(
        host='127.0.0.1',
        port=4900,
        old_server_pid=888,
        old_launcher_pid=777,
        owner_lock=StickyLock(),
        state_root=tmp_path,
        grace_sec=0.0,
    )
    assert rc == 0
    assert started == [4900]
    # 유예 초과 시 구 파이썬 런처(pause 유발) 대신 구 .bat cmd.exe 부모 창(5550)을 닫음
    assert 888 in killed and 5550 in killed and 9990 not in killed


def test_restart_from_unlocked_orphan_server_takes_over_current_console(tmp_path, monkeypatch):
    killed: list[int | None] = []
    started: list[int] = []

    class FreeLock:
        def __init__(self, _path):
            pass

        def acquire(self):
            return True

        def release(self):
            pass

    resolve_seq = iter([('already_running', 4900), ('bind', 4900)])
    monkeypatch.setattr(launcher, 'BASE_DIR', tmp_path)
    monkeypatch.setattr(launcher, 'ConsoleOwnerLock', FreeLock)
    monkeypatch.setattr(launcher, 'load_settings', lambda: SimpleNamespace(substream_host='127.0.0.1', substream_port=4900))
    monkeypatch.setattr(launcher, 'resolve_server_port', lambda *a, **kw: next(resolve_seq, ('bind', 4900)))
    monkeypatch.setattr(launcher, 'probe_app_health', lambda *a, **kw: {'app': 'snapplayer', 'pid': 9001})
    monkeypatch.setattr(launcher, '_request_restart', lambda *a, **kw: False)
    monkeypatch.setattr(launcher, '_terminate_pid_tree', lambda pid: killed.append(pid))
    monkeypatch.setattr(launcher.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(launcher, '_run_owned_server', lambda host, port, lock: started.append(port) or 0)

    rc = launcher.run_console(restart=True)
    assert rc == 0
    assert 9001 in killed
    assert started == [4900]


def test_start_snapplayer_bat_console_no_restart_strips_console_flag(tmp_path: Path):
    import sys

    bat_path = Path(__file__).resolve().parent.parent / "start_snapplayer.bat"
    text = bat_path.read_text(encoding="utf-8")
    assert 'if /I not "%~1"=="--console" goto launch_desktop' in text
    assert 'set "CONSOLE_RESTART_FLAG=--restart"' in text
    assert 'if /I "%~1"=="--no-restart"' in text
    assert "console_launcher.py %CONSOLE_RESTART_FLAG%%CONSOLE_EXTRA_ARGS%" in text

    if sys.platform == "win32":
        import subprocess

        # Windows CMD 환경에서 실제 .bat 파싱 시 --console --no-restart 가 --restart 를 제거하고 전달하는지 검증
        (tmp_path / ".venv" / "Scripts").mkdir(parents=True)
        (tmp_path / ".venv" / "Scripts" / "python.exe").write_text("", encoding="utf-8")
        (tmp_path / ".venv" / ".snapplayer_installed").write_text("ok\n", encoding="utf-8")
        probe_bat = tmp_path / "start_snapplayer.bat"
        probe_text = text.replace(
            '".venv\\Scripts\\python.exe" -u console_launcher.py %CONSOLE_RESTART_FLAG%%CONSOLE_EXTRA_ARGS%',
            "echo CMDLINE=%CONSOLE_RESTART_FLAG%%CONSOLE_EXTRA_ARGS%",
        )
        probe_bat.write_text(probe_text, encoding="utf-8")

        res_default = subprocess.run(
            ["cmd", "/c", str(probe_bat), "--console"],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        assert res_default.returncode == 0
        assert "CMDLINE=--restart" in res_default.stdout

        res_no_restart = subprocess.run(
            ["cmd", "/c", str(probe_bat), "--console", "--no-restart"],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        assert res_no_restart.returncode == 0
        assert "CMDLINE= --no-restart" in res_no_restart.stdout
        assert "--restart" not in res_no_restart.stdout.replace("--no-restart", "")


# ══════════════════════════════════════════════════════════════════════════════
# [test_managed_process.py]
# ══════════════════════════════════════════════════════════════════════════════

import ctypes
import json
import subprocess
import sys
import time
from ctypes import wintypes

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object lifecycle")
def test_worker_exits_when_owner_is_forcibly_terminated() -> None:
    owner = subprocess.Popen(
        [sys.executable, "-c", "\n".join([
            "import subprocess, sys",
            "from core.infra.managed_process import assign_to_process_job",
            "worker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])",
            "assign_to_process_job(worker)",
            "print(worker.pid, flush=True)",
            "sys.stdin.read()",
        ])],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = None
    try:
        line = owner.stdout.readline().strip()
        assert line.isdigit(), owner.stderr.read()
        handle = kernel.OpenProcess(0x100001, False, int(line))  # SYNCHRONIZE | TERMINATE
        assert handle
        owner.terminate()
        owner.wait(timeout=5)
        assert kernel.WaitForSingleObject(handle, 5000) == 0
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)
        if handle:
            kernel.TerminateProcess(handle, 1)
            kernel.CloseHandle(handle)
        for pipe in (owner.stdin, owner.stdout, owner.stderr):
            pipe.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console owner lifecycle")
@pytest.mark.parametrize("forced", [False, True])
def test_console_owner_reclaims_entire_process_tree_but_not_unrelated_processes(tmp_path, forced):
    state_file = tmp_path / 'workers.json'
    stop_file = tmp_path / 'stop-owner'
    worker_script = "\n".join([
        "import json, os, subprocess, sys, time",
        "from pathlib import Path",
        "from core.infra.managed_process import assign_to_process_job",
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], creationflags=subprocess.CREATE_NO_WINDOW)",
        "assign_to_process_job(child)",
        f"p = Path({str(state_file)!r})",
        "tmp = p.with_suffix('.tmp')",
        "tmp.write_text(json.dumps([os.getpid(), child.pid]), encoding='utf-8')",
        "os.replace(tmp, p)",
        "time.sleep(120)",
    ])
    owner_script = "\n".join([
        "import sys, time",
        "from pathlib import Path",
        "from core.infra.managed_process import start_owned_process, close_process_job",
        f"worker = start_owned_process([sys.executable, '-c', {worker_script!r}])",
        "print(worker.pid, flush=True)",
        f"while not Path({str(stop_file)!r}).exists(): time.sleep(0.02)",
        "close_process_job()",
        "worker.wait(timeout=5)",
        "worker.close()",
    ])
    owner = subprocess.Popen(
        [sys.executable, '-c', owner_script], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    unrelated = subprocess.Popen(
        [sys._base_executable, '-c', 'import time; time.sleep(120)'],
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handles = []
    try:
        line = owner.stdout.readline().strip()
        assert line.isdigit(), owner.stderr.read()
        deadline = time.monotonic() + 12
        loaded_pids = None
        while time.monotonic() < deadline:
            if state_file.exists():
                try:
                    raw = state_file.read_text(encoding="utf-8")
                    if raw.strip():
                        loaded_pids = json.loads(raw)
                        break
                except (OSError, ValueError):
                    pass
            time.sleep(0.02)
        if loaded_pids is None:
            stop_file.write_text('stop')
            owner.wait(timeout=8)
            pytest.fail(owner.stderr.read())
        pids = [int(line), *loaded_pids]
        for pid in pids:
            handle = kernel.OpenProcess(0x100001, False, pid)
            assert handle
            handles.append(handle)
        if forced:
            owner.terminate()
        else:
            stop_file.write_text('stop')
        owner.wait(timeout=8)
        if not forced:
            assert owner.returncode == 0, owner.stderr.read()
        assert all(kernel.WaitForSingleObject(h, 5000) == 0 for h in handles)
        assert unrelated.poll() is None
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)
        for handle in handles:
            kernel.TerminateProcess(handle, 1)
            kernel.CloseHandle(handle)
        unrelated.terminate()
        unrelated.wait(timeout=5)
        for pipe in (owner.stdout, owner.stderr):
            if not pipe.closed:
                pipe.close()


# ══════════════════════════════════════════════════════════════════════════════
# [test_dev_dashboard.py]
# ══════════════════════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════════════════════
# [test_dist_packaging.py]
# ══════════════════════════════════════════════════════════════════════════════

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


def test_build_distribution_excludes_oauth_secrets_and_user_tokens(tmp_path: Path, monkeypatch) -> None:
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
    target = tmp_path / "dist_clean"
    summary = bd.build_distribution(target, include_oauth=True)

    assert summary["oauth_bundled"] is False
    assert not (target / "resources" / "youtube-oauth-client.json").exists()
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


# ══════════════════════════════════════════════════════════════════════════════
# [test_packaging_wheel.py]
# ══════════════════════════════════════════════════════════════════════════════

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from core.domain.models import MediaInfo
from core.infra.repository.session_state_repo import SqliteSessionStateRepository


ROOT_DIR = Path(__file__).resolve().parent.parent


def _remove_build_dir_if_new(existed_before: bool, path: Path) -> None:
    if not existed_before and path.exists():
        shutil.rmtree(path, ignore_errors=True)


def test_wheel_package_includes_runtime_and_serves_ui_isolated(tmp_path: Path) -> None:
    """setuptools wheel 빌드에 api·desktop_app·ui 정적 자산과 엔트리포인트가 포함되고 격리 경로에서 기동된다."""
    from setuptools import build_meta

    wheel_out = tmp_path / "wheel_out"
    unpack_dir = tmp_path / "wheel_unpack"
    wheel_out.mkdir(parents=True, exist_ok=True)
    unpack_dir.mkdir(parents=True, exist_ok=True)

    build_existed = (ROOT_DIR / "build").exists()
    egg_existed = (ROOT_DIR / "snapplayer.egg-info").exists()
    orig_cwd = os.getcwd()
    try:
        os.chdir(ROOT_DIR)
        wheel_name = build_meta.build_wheel(str(wheel_out))
    finally:
        os.chdir(orig_cwd)
        _remove_build_dir_if_new(build_existed, ROOT_DIR / "build")
        _remove_build_dir_if_new(egg_existed, ROOT_DIR / "snapplayer.egg-info")

    wheel_path = wheel_out / wheel_name
    assert wheel_path.is_file()

    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())
        zf.extractall(unpack_dir)

    required_members = {
        "cli.py",
        "config.py",
        "console_launcher.py",
        "desktop_app.py",
        "server.py",
        "api/__init__.py",
        "api/schemas.py",
        "api/routers/__init__.py",
        "api/routers/media.py",
        "api/routers/player.py",
        "core/__init__.py",
        "core/logger.py",
        "core/service/live_player_service.py",
        "core/infra/subtitle/writers.py",
        "ui/index.html",
        "ui/app.js",
        "ui/style.css",
        "ui/tokens.css",
        "ui/channel-library.css",
        "ui/modules/channel-library.js",
        "ui/vendor/hls.min.js",
    }
    missing = sorted(required_members - names)
    assert not missing, f"wheel 누락 파일: {missing}"

    dist_info_dirs = list(unpack_dir.glob("*.dist-info"))
    assert len(dist_info_dirs) == 1
    entry_points = (dist_info_dirs[0] / "entry_points.txt").read_text(encoding="utf-8")
    assert "snapplayer = cli:main" in entry_points
    assert "snapplayer-desktop = desktop_app:main" in entry_points

    probe_code = """
import os, sys
from pathlib import Path
from fastapi.testclient import TestClient

unpack = Path(sys.argv[1])
expected_data_root = Path(sys.argv[2]).resolve()
os.chdir(unpack)
sys.path.insert(0, str(unpack))

import cli, config, console_launcher, desktop_app, server, api
assert Path(server.__file__).resolve().parent == unpack.resolve()
assert server.UI_DIR.is_dir()
assert config.IS_SOURCE_CHECKOUT is False
assert config.APP_DATA_ROOT == expected_data_root
assert desktop_app.WEBVIEW_PROFILE_DIR == config.DATA_DIR / "webview_profile"

try:
    desktop_app.main(["--help"])
except SystemExit as exc:
    assert exc.code == 0

with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
    for path in ("/", "/static/app.js", "/static/tokens.css", "/static/modules/channel-library.js", "/static/channel-library.css", "/api/health"):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} -> {resp.status_code}"
    health = client.get("/api/health").json()
    assert health["ok"] is True
    assert health["app"] == "snapplayer"

assert (expected_data_root / "data").is_dir()
assert not (unpack / "data").exists()
assert not (unpack / "output").exists()
"""
    local_appdata = tmp_path / "local_appdata"
    expected_data_root = local_appdata / "SnapPlayer"
    env = os.environ.copy()
    env["HF_HUB_OFFLINE"] = "1"
    env["LOCALAPPDATA"] = str(local_appdata)
    env["XDG_DATA_HOME"] = str(local_appdata)
    env.pop("SNAPPLAYER_DATA_DIR", None)
    env.pop("SUBSTREAM_DATA_DIR", None)
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(
        [sys.executable, "-c", probe_code, str(unpack_dir), str(expected_data_root)],
        cwd=str(unpack_dir),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


def test_resolve_app_data_root_handles_checkout_wheel_and_env_override(tmp_path: Path, monkeypatch) -> None:
    """소스 체크아웃, 일반 wheel 설치 경로, SNAPPLAYER_DATA_DIR 환경변수를 정확히 구분한다."""
    import config

    monkeypatch.delenv("SNAPPLAYER_DATA_DIR", raising=False)
    monkeypatch.delenv("SUBSTREAM_DATA_DIR", raising=False)

    assert config.resolve_app_data_root(ROOT_DIR) == ROOT_DIR.resolve()

    site_pkg = tmp_path / "site_pkg"
    site_pkg.mkdir()
    local_base = tmp_path / "local_app"
    monkeypatch.setenv("LOCALAPPDATA", str(local_base))
    monkeypatch.setenv("XDG_DATA_HOME", str(local_base))
    assert config.resolve_app_data_root(site_pkg) == (local_base / "SnapPlayer").resolve()

    explicit_dir = tmp_path / "custom_snap_data"
    monkeypatch.setenv("SNAPPLAYER_DATA_DIR", str(explicit_dir))
    assert config.resolve_app_data_root(site_pkg) == explicit_dir.resolve()


def test_core_player_subtitle_load_edit_persist_and_export_e2e(tmp_path: Path, monkeypatch) -> None:
    """로컬 파일·외부 자막 열기 -> 자막 교정 PATCH -> 세션 중지/재오픈 복원 -> SRT·SMI 내보내기 E2E 검증."""
    import server

    media_path = tmp_path / "e2e_sample.mp4"
    media_path.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")

    srt_path = tmp_path / "e2e_sample_sub.srt"
    srt_path.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nHello world\n\n"
        "2\n00:00:04,000 --> 00:00:06,500\nSecond line\n",
        encoding="utf-8",
    )

    repo = SqliteSessionStateRepository(tmp_path / "e2e_session_states.db")
    monkeypatch.setattr(server.player_manager, "_state_repo", repo)
    monkeypatch.setattr(server.settings, "output_dir", tmp_path / "output")

    import time

    # ffprobe 바이너리 없이도 외부 자막 기반 세션 워커가 실제 파싱·저장을 완결하도록 메타데이터 프로브만 모의 처리
    monkeypatch.setattr(
        server.player_manager.audio_extractor,
        "probe",
        lambda path: MediaInfo(path=Path(path), duration_sec=10.0, has_audio=True, audio_codec="aac", video_codec="h264"),
    )

    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        # 1) 로컬 미디어 스트리밍 프리뷰 확인 및 세션 생성 (외부 자막 파일 실제 로드)
        preview_resp = client.get("/api/media/preview", params={"path": str(media_path)})
        assert preview_resp.status_code == 200
        assert preview_resp.content == media_path.read_bytes()

        create_resp = client.post(
            "/api/player/sessions",
            json={
                "video_path": str(media_path),
                "source_lang": "en",
                "target_lang": "ko",
                "translator_backend": "passthrough",
                "custom_subtitle_path": str(srt_path),
            },
        )
        assert create_resp.status_code == 200
        session_id = create_resp.json()["session_id"]

        session = server.player_manager.get_session(session_id)
        assert session is not None
        deadline = time.monotonic() + 5.0
        segs = []
        while time.monotonic() < deadline:
            segs = session.get_segments_sorted()
            if len(segs) >= 2:
                break
            time.sleep(0.05)
        assert len(segs) == 2
        assert segs[0].source_text == "Hello world"

        # 2) 인라인 자막 교정 PATCH 및 SQLite 영구 저장 확인
        patch_resp = client.patch(
            f"/api/player/sessions/{session_id}/segments",
            json={
                "edits": [{"index": 1, "translated_text": "안녕하세요 세상"}],
                "sync_sidecars": False,
            },
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["updated_count"] == 1

        # 3) 하트비트 재생 위치 저장 후 중지 -> 재오픈 시 상태 복원 검증
        hb_resp = client.post(f"/api/player/sessions/{session_id}/heartbeat", json={"position_sec": 3.5})
        assert hb_resp.status_code == 200

        stop_resp = client.post(f"/api/player/sessions/{session_id}/stop")
        assert stop_resp.status_code == 200

        reopen_resp = client.post(
            "/api/player/sessions",
            json={
                "video_path": str(media_path),
                "source_lang": "en",
                "target_lang": "ko",
                "translator_backend": "passthrough",
                "use_saved_state": True,
            },
        )
        assert reopen_resp.status_code == 200
        reopen_body = reopen_resp.json()
        assert reopen_body["restored_from_save"] is True
        reopened_id = reopen_body["session_id"]
        reopened_sess = server.player_manager.get_session(reopened_id)
        assert reopened_sess is not None
        assert reopened_sess.get_segments_sorted()[0].translated_text == "안녕하세요 세상"

        # 4) SRT / SMI 내보내기 및 다운로드 검증
        export_resp = client.post(
            f"/api/player/sessions/{reopened_id}/export",
            json={"formats": ["srt", "smi"], "bilingual": True, "save_next_to_video": True},
        )
        assert export_resp.status_code == 200
        saved = export_resp.json()["saved"]
        assert Path(saved["srt"]).is_file()
        assert Path(saved["smi"]).is_file()
        assert "안녕하세요 세상" in Path(saved["srt"]).read_text(encoding="utf-8")
        smi_text = Path(saved["smi"]).read_text(encoding="utf-8")
        assert "<SAMI>" in smi_text and "안녕하세요 세상" in smi_text

        dl_srt = client.get(f"/api/player/sessions/{reopened_id}/download/srt", params={"bilingual": "true"})
        assert dl_srt.status_code == 200
        assert "안녕하세요 세상" in dl_srt.text

        client.post(f"/api/player/sessions/{reopened_id}/stop")


# ══════════════════════════════════════════════════════════════════════════════
# [test_browser_e2e.py]
# ══════════════════════════════════════════════════════════════════════════════

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest


ROOT_DIR = Path(__file__).resolve().parent.parent
SMOKE_SCRIPT = ROOT_DIR / "scripts" / "browser_e2e_smoke.mjs"


def _find_browser() -> str | None:
    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        ]
    else:
        candidates = [
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
            Path("/usr/bin/microsoft-edge"),
        ]
    for path in candidates:
        if path and path.is_file():
            return str(path)
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_real_browser_core_player_e2e_and_3000_row_feed(tmp_path: Path) -> None:
    """실제 Chromium 헤드리스에서 로컬 MP4·SRT 열기, 오버레이·키보드 탐색, Explore ESC 및 3,000행 피드 렌더를 검증한다."""
    browser = _find_browser()
    ffmpeg = shutil.which("ffmpeg")
    node = shutil.which("node")
    if not browser or not ffmpeg or not node:
        pytest.skip(f"필수 바이너리 부재: browser={browser}, ffmpeg={ffmpeg}, node={node}")

    media_path = tmp_path / "synthetic_e2e.mp4"
    srt_path = tmp_path / "synthetic_e2e.ko.srt"
    srt_path.write_text(
        "1\n00:00:00,500 --> 00:00:04,000\n안녕하세요 E2E 자막 첫 줄\n\n"
        "2\n00:00:05,000 --> 00:00:09,500\n두 번째 구간 자막 표시\n",
        encoding="utf-8",
    )

    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x161820:s=640x360:d=10:r=10",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=16000:cl=mono",
            "-t",
            "10",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(media_path),
        ],
        check=True,
        timeout=30,
    )

    port = _free_port()
    data_root = tmp_path / "e2e_data_root"
    env = os.environ.copy()
    env["HF_HUB_OFFLINE"] = "1"
    env["SNAPPLAYER_NO_BROWSER"] = "1"
    env["SNAPPLAYER_HOST"] = "127.0.0.1"
    env["SNAPPLAYER_PORT"] = str(port)
    env["SNAPPLAYER_DATA_DIR"] = str(data_root)

    server_cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "server:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    srv_proc = subprocess.Popen(
        server_cmd,
        cwd=str(ROOT_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        base_url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 20.0
        ready = False
        while time.monotonic() < deadline:
            if srv_proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"{base_url}/api/health", timeout=0.5) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except OSError:
                time.sleep(0.1)
        assert ready, f"테스트 서버 기동 실패 (returncode={srv_proc.poll()})"

        proc = subprocess.run(
            [
                node,
                str(SMOKE_SCRIPT),
                "--url",
                base_url,
                "--media",
                str(media_path),
                "--srt",
                str(srt_path),
                "--browser",
                browser,
                "--profile",
                str(tmp_path / "browser_profile"),
            ],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        summary = json.loads(proc.stdout.strip().splitlines()[-1])
        assert summary["ok"] is True
        assert summary["subtitleSegmentsLoaded"] >= 2
        assert summary["seekedTimeSec"] >= 5.0
        assert summary["exploreKeyboardVerified"] is True
        assert summary["transcript3000Rows"]["count"] == 3000
        print("CHROMIUM_E2E_SUMMARY:", json.dumps(summary, ensure_ascii=False))
        assert summary["transcript3000Rows"]["elapsedMs"] < 3000.0
    finally:
        srv_proc.terminate()
        try:
            srv_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv_proc.kill()


# ══════════════════════════════════════════════════════════════════════════════
# [test_ui_design_tokens.py]
# ══════════════════════════════════════════════════════════════════════════════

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
    style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
    assert 'id="liveHudSubFontSelect"' in index_html
    for font_key in ("pretendard", "nanum_square_neo", "suite", "suit", "maruburi"):
        assert f'data-sub-font="{font_key}"' in index_html

    for elem_id in ("liveHudSubBgOpacity", "playerSubBgOpacity"):
        assert f'id="{elem_id}"' in index_html
    for deprecated_id in ("liveHudSubBgBlur", "playerSubBgBlur"):
        assert f'id="{deprecated_id}"' not in index_html
    for preset in ("clear", "soft", "dark"):
        assert f'data-sub-bg-preset="{preset}"' in index_html
    assert "--sub-bg-blur" not in style_css
    assert "data-sub-bg-blur" not in style_css
    for popover_sel in (
        r"\.cp-caption-popover\s*\{[^}]*width:\s*min\(328px",
        r"\.cp-tts-popover\s*\{[^}]*width:\s*min\(324px",
        r"\.cp-speed-popover\s*\{[^}]*width:\s*min\(312px",
        r"\.tts-mixer-popover\s*\{[^}]*width:\s*min\(324px",
        r"\.quick-profile-popover\s*\{[^}]*width:\s*min\(328px",
    ):
        assert re.search(popover_sel, style_css, flags=re.S), f"Compact popover width rule missing: {popover_sel}"


    style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
    assert ".chapter-control-wrap.is-official-chapters" in style_css
    assert ".live-summary-wrap.is-ai-theme .summary-ts-btn" in style_css
    assert ".side-panel-tab.is-ai-theme.is-active" in style_css
    assert style_css.count('html[data-sub-font="pretendard"]') == 1, "data-sub-font 중복 규칙이 없어야 합니다."
    assert ".live-video-stage.is-pseudo-fullscreen html[data-sub-font" not in style_css, "깨진 자막 셀렉터가 없어야 합니다."
