"""독립 데스크톱 앱 셸(desktop_app.py) 및 단계별 안전 종료 API 회귀 테스트."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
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
