"""독립 데스크톱 앱 셸(desktop_app.py) 및 단계별 안전 종료 API 회귀 테스트."""

from __future__ import annotations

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
