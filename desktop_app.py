"""SnapPlayer 독립 데스크톱 앱 창(pywebview 프레임리스 + 무콘솔 백그라운드 서버) 런처."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

import webview

from config import load_settings
from console_launcher import (
    ConsoleOwnerLock,
    _consume_restart_sentinel,
    _read_owner_manifest,
    _request_restart,
    _terminate_old_launcher_console,
    _terminate_pid_tree,
    _write_json_atomic,
    _write_restart_sentinel,
)
from core.infra.managed_process import close_process_job, start_owned_process
from core.infra.port_helper import probe_app_health, resolve_server_port


BASE_DIR = Path(__file__).resolve().parent
APP_USER_MODEL_ID = "SnapPlayer.Desktop.App.1"
APP_ICON_PATH = BASE_DIR / "ui" / "app_icon.ico"
WEBVIEW_PROFILE_DIR = BASE_DIR / "data" / "webview_profile"
WINDOW_STATE_PATH = WEBVIEW_PROFILE_DIR / "window_state.json"
DEFAULT_WIN_WIDTH = 1360
DEFAULT_WIN_HEIGHT = 860


def _sanitize_normal_bounds(bounds: Any) -> Optional[tuple[int, int, int, int]]:
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
        return None
    try:
        x, y, w, h = (int(bounds[0]), int(bounds[1]), int(bounds[2]), int(bounds[3]))
    except (TypeError, ValueError):
        return None
    if w < 640 or h < 420:
        return None
    return (x, y, w, h)


def load_window_state(state_path: Path = WINDOW_STATE_PATH) -> dict[str, Any]:
    """직전 실행의 창 최대화 여부 및 일반 크기 좌표를 로드합니다."""
    default_state: dict[str, Any] = {"maximized": False, "normal_bounds": None}
    try:
        if not state_path.is_file():
            return default_state
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default_state
        return {
            "maximized": bool(raw.get("maximized", False)),
            "normal_bounds": _sanitize_normal_bounds(raw.get("normal_bounds")),
        }
    except Exception:
        return default_state


def save_window_state(
    *,
    maximized: bool,
    normal_bounds: Any = None,
    state_path: Path = WINDOW_STATE_PATH,
) -> None:
    """창 최대화 여부 및 일반 크기 좌표를 원자적으로 저장합니다."""
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        clean_bounds = _sanitize_normal_bounds(normal_bounds)
        payload = {
            "maximized": bool(maximized),
            "normal_bounds": list(clean_bounds) if clean_bounds is not None else None,
        }
        _write_json_atomic(state_path, payload)
    except Exception:
        pass


def _apply_dwm_win11_frame(hwnd: int, *, maximized: bool) -> None:
    """Windows 11 DWM 다크 프레임·둥근 모서리·미세 외곽 테두리를 상태에 맞게 적용합니다."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        import ctypes
        import ctypes.wintypes as wt

        dwm = ctypes.WinDLL("dwmapi", use_last_error=False)
        h = wt.HWND(hwnd)
        # 20: DWMWA_USE_IMMERSIVE_DARK_MODE (Windows 11 다크 섀도·애니메이션 연동)
        dark_val = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(h, 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val))
        # 33: DWMWA_WINDOW_CORNER_PREFERENCE (최대화 시 직각=1, 일반 시 둥근 모서리=2)
        corner_val = ctypes.c_int(1 if maximized else 2)
        dwm.DwmSetWindowAttribute(h, 33, ctypes.byref(corner_val), ctypes.sizeof(corner_val))
        # 34: DWMWA_BORDER_COLOR (일반 창에는 절제된 1px 다크 보더 #2b3240, 최대화 시 제거)
        border_val = ctypes.c_uint(0xFFFFFFFE if maximized else 0x0040322B)
        dwm.DwmSetWindowAttribute(h, 34, ctypes.byref(border_val), ctypes.sizeof(border_val))
    except Exception:
        pass


def _is_pid_running(pid: int | None) -> bool:
    """대상 OS 프로세스가 아직 살아 있는지 확인합니다."""
    if not pid or int(pid) <= 0:
        return False
    target = int(pid)
    if sys.platform == "win32":
        try:
            import ctypes
            import ctypes.wintypes as wt

            kernel = ctypes.WinDLL("kernel32", use_last_error=False)
            kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
            kernel.OpenProcess.restype = wt.HANDLE
            kernel.CloseHandle.argtypes = [wt.HANDLE]
            kernel.CloseHandle.restype = wt.BOOL
            # SYNCHRONIZE (0x00100000) | PROCESS_QUERY_LIMITED_INFORMATION (0x1000)
            handle = kernel.OpenProcess(0x00101000, False, target)
            if not handle:
                return False
            try:
                import _winapi

                return _winapi.WaitForSingleObject(int(handle), 0) != 0
            finally:
                kernel.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(target, 0)
        return True
    except OSError:
        return False


def _wait_pid_exit(pid: int | None, timeout: float = 5.0) -> bool:
    if not _is_pid_running(pid):
        return True
    deadline = time.monotonic() + max(0.1, float(timeout))
    while time.monotonic() < deadline:
        if not _is_pid_running(pid):
            return True
        time.sleep(0.08)
    return not _is_pid_running(pid)


def _takeover_flag_path(state_root: Path, launcher_pid: int) -> Path:
    return state_root / f"desktop_takeover_{int(launcher_pid)}.flag"


def _write_takeover_flag(state_root: Path, launcher_pid: int | None) -> None:
    if not launcher_pid or int(launcher_pid) <= 0 or int(launcher_pid) == os.getpid():
        return
    try:
        state_root.mkdir(parents=True, exist_ok=True)
        _takeover_flag_path(state_root, int(launcher_pid)).write_text("1", encoding="utf-8")
    except OSError:
        pass


def _consume_takeover_flag(state_root: Path, launcher_pid: int) -> bool:
    flag = _takeover_flag_path(state_root, int(launcher_pid))
    if not flag.is_file():
        return False
    try:
        flag.unlink(missing_ok=True)
    except OSError:
        pass
    return True


def ensure_app_icon(icon_path: Path = APP_ICON_PATH) -> Optional[Path]:
    """ui/logo.svg 디자인 기반의 다중 해상도 Windows 작업표시줄 아이콘(.ico)을 생성·보장합니다."""
    if icon_path.is_file() and icon_path.stat().st_size > 1024:
        return icon_path
    try:
        from PIL import Image, ImageDraw

        size = 512
        scale = size / 40.0
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))

        # #3b82f6 -> #06b6d4 대각 선형 그라데이션 배경
        grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        px = grad.load()
        c0 = (59, 130, 246)
        c1 = (6, 182, 212)
        denom = float(max(1, (size - 1) * 2))
        for y in range(size):
            for x in range(size):
                t = (x + y) / denom
                r = int(c0[0] + (c1[0] - c0[0]) * t)
                g = int(c0[1] + (c1[1] - c0[1]) * t)
                b = int(c0[2] + (c1[2] - c0[2]) * t)
                px[x, y] = (r, g, b, 255)

        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, size - 1, size - 1],
            radius=int(round(10 * scale)),
            fill=255,
        )
        img.paste(grad, (0, 0), mask)

        draw = ImageDraw.Draw(img)
        # 재생 삼각형 (M16 10.5 L26.5 17 L16 23.5 Z)
        draw.polygon(
            [
                (16 * scale, 10.5 * scale),
                (26.5 * scale, 17 * scale),
                (16 * scale, 23.5 * scale),
            ],
            fill=(255, 255, 255, 255),
        )
        # 상단 자막 바 (x=9.5, y=27.5, w=21, h=3, rx=1.5)
        draw.rounded_rectangle(
            [9.5 * scale, 27.5 * scale, 30.5 * scale, 30.5 * scale],
            radius=1.5 * scale,
            fill=(255, 255, 255, 255),
        )
        # 하단 자막 바 (x=13, y=32.5, w=14, h=2.4, opacity=0.65)
        draw.rounded_rectangle(
            [13 * scale, 32.5 * scale, 27 * scale, 34.9 * scale],
            radius=1.2 * scale,
            fill=(255, 255, 255, int(255 * 0.65)),
        )

        icon_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(
            icon_path,
            format="ICO",
            sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)],
        )
        return icon_path
    except Exception:
        return icon_path if icon_path.is_file() else None


def _set_windows_app_user_model_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.WinDLL("shell32", use_last_error=False).SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass

_RESIZE_HIT_TEST = {
    "left": 10,
    "right": 11,
    "top": 12,
    "top-left": 13,
    "top-right": 14,
    "bottom": 15,
    "bottom-left": 16,
    "bottom-right": 17,
}

_LOADING_HTML = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 100%; height: 100%;
    background: #0b0d12; color: #f3f5f8;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    overflow: hidden; user-select: none;
  }
  .frame {
    width: 100%; height: 100%;
    border: 1px solid rgba(255,255,255,0.08);
    display: flex; flex-direction: column;
  }
  .bar {
    height: 44px; padding: 0 14px;
    display: flex; align-items: center; justify-content: space-between;
    border-bottom: 1px solid rgba(255,255,255,0.06);
    background: #10131a;
    cursor: default;
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 14px; }
  .close-btn {
    width: 30px; height: 26px; border: 0; border-radius: 6px;
    background: transparent; color: #9ea7b3; font-size: 14px; cursor: pointer;
  }
  .close-btn:hover { background: #e5484d; color: #fff; }
  .center {
    flex: 1; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 14px;
  }
  .spinner {
    width: 30px; height: 30px; border-radius: 50%;
    border: 2.5px solid rgba(59,124,240,0.25);
    border-top-color: #3b7cf0;
    animation: spin 0.8s linear infinite;
  }
  .msg { font-size: 14px; color: #c7d0dd; }
  .sub { font-size: 12px; color: #7e8896; }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
  <div class="frame">
    <div class="bar" onmousedown="if(event.target===this||event.target.closest('.brand')){window.pywebview&&window.pywebview.api.start_drag();}">
      <div class="brand">
        <svg width="22" height="22" viewBox="0 0 40 40" xmlns="http://www.w3.org/2000/svg">
          <rect width="40" height="40" rx="10" fill="#3b7cf0"/>
          <path d="M16 10.5L26.5 17L16 23.5V10.5Z" fill="#ffffff"/>
          <rect x="9.5" y="27.5" width="21" height="3" rx="1.5" fill="#ffffff"/>
          <rect x="13" y="32.5" width="14" height="2.4" rx="1.2" fill="#ffffff" fill-opacity="0.65"/>
        </svg>
        <span>SnapPlayer</span>
      </div>
      <button class="close-btn" type="button" onclick="window.pywebview&&window.pywebview.api.request_app_close()" title="닫기">✕</button>
    </div>
    <div class="center">
      <div class="spinner"></div>
      <div id="loadingMsg" class="msg">SnapPlayer 엔진을 준비하고 있습니다…</div>
      <div id="loadingSub" class="sub">로컬 서버 및 GPU 환경 확인 중</div>
    </div>
  </div>
</body>
</html>
"""


def _resolve_python_for_server() -> str:
    """pythonw에서 실행 중이어도 서버 프로세스는 인코딩/시그널이 안정적인 python.exe로 기동합니다."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        candidate = exe.with_name("python.exe")
        if candidate.is_file():
            return str(candidate)
    return str(exe)


class DesktopAppSession:
    """데스크톱 창 수명주기와 백그라운드 서버 프로세스·단계별 안전 종료를 통합 관리합니다."""

    def __init__(
        self,
        *,
        restart: bool = True,
        preferred_port: Optional[int] = None,
        window_state_path: Optional[Path] = None,
    ) -> None:
        self.restart = restart
        self.preferred_port = preferred_port
        self.settings = load_settings()
        self.host = self.settings.substream_host
        self.port = int(preferred_port or self.settings.substream_port)
        self.token = secrets.token_urlsafe(32)
        self.state_root = BASE_DIR / "data" / "tmp"
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.owner_lock = ConsoleOwnerLock(self.state_root / "console_owner.lock")
        self.owner_path = self.state_root / "console_owner.json"
        self.state_dir_obj: Optional[tempfile.TemporaryDirectory[str]] = None
        self.server_proc: Any = None
        self.server_pid: Optional[int] = None
        self.window: Optional[webview.Window] = None
        self.allow_destroy = False
        self._closing_lock = threading.Lock()
        self._closing_started = False
        self.window_state_path = Path(window_state_path) if window_state_path else WINDOW_STATE_PATH
        saved_window_state = load_window_state(self.window_state_path)
        self._normal_bounds: Optional[tuple[int, int, int, int]] = saved_window_state.get("normal_bounds")
        self._manual_maximized = bool(saved_window_state.get("maximized", False))
        self._centered_once = False
        self._state_saved_on_close = False

    def _run_on_ui_thread(self, fn: Any) -> Any:
        native = getattr(self.window, "native", None) if self.window else None
        if native is None:
            return None
        try:
            if getattr(native, "InvokeRequired", False):
                import System  # type: ignore

                result_box: list[Any] = []
                done = threading.Event()

                def _invoke() -> None:
                    try:
                        result_box.append(fn(native))
                    finally:
                        done.set()

                native.Invoke(System.Action(_invoke))
                done.wait(timeout=2.0)
                return result_box[0] if result_box else None
            return fn(native)
        except Exception:
            return None

    def _apply_win32_window_polish(self) -> None:
        """Windows 프레임리스 창에 아이콘·둥근 모서리·작업영역 기준 최대화 보정을 적용합니다."""
        if sys.platform != "win32":
            return

        icon_path = ensure_app_icon()

        def _apply(native: Any) -> None:
            import ctypes
            import ctypes.wintypes as wt

            hwnd = native.Handle.ToInt32()
            # 작업표시줄 및 Alt+Tab 아이콘 명시적 적용 (WinForms + Win32 WM_SETICON)
            if icon_path and icon_path.is_file():
                try:
                    import System.Drawing as Drawing  # type: ignore

                    native.ShowIcon = True
                    native.Icon = Drawing.Icon(str(icon_path))
                except Exception:
                    pass
                try:
                    user32 = ctypes.WinDLL("user32", use_last_error=False)
                    user32.LoadImageW.argtypes = [
                        wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT,
                    ]
                    user32.LoadImageW.restype = wt.HANDLE
                    hicon_big = user32.LoadImageW(None, str(icon_path), 1, 48, 48, 0x0010)
                    hicon_sm = user32.LoadImageW(None, str(icon_path), 1, 16, 16, 0x0010)
                    if hicon_big:
                        user32.SendMessageW(wt.HWND(hwnd), 0x0080, 1, hicon_big)  # ICON_BIG
                    if hicon_sm:
                        user32.SendMessageW(wt.HWND(hwnd), 0x0080, 0, hicon_sm)  # ICON_SMALL
                except Exception:
                    pass

            # Windows 11 DWM 프레임·둥근 모서리·미세 외곽 테두리 적용
            _apply_dwm_win11_frame(hwnd, maximized=self._manual_maximized)
            # 작업표시줄을 침범하지 않도록 최대화 경계 설정 및 저장된 상태/정중앙 배치
            try:
                import System.Drawing as Drawing  # type: ignore
                import System.Windows.Forms as WinForms  # type: ignore

                wa = WinForms.Screen.FromControl(native).WorkingArea
                native.MaximizedBounds = wa
                if self._manual_maximized and not getattr(native, "is_fullscreen", False):
                    native.Location = Drawing.Point(int(wa.X), int(wa.Y))
                    native.Size = Drawing.Size(int(wa.Width), int(wa.Height))
                    if self._normal_bounds is None:
                        fb_w = min(DEFAULT_WIN_WIDTH, int(wa.Width))
                        fb_h = min(DEFAULT_WIN_HEIGHT, int(wa.Height))
                        fb_x = int(wa.X + max(0, (int(wa.Width) - fb_w) // 2))
                        fb_y = int(wa.Y + max(0, (int(wa.Height) - fb_h) // 2))
                        self._normal_bounds = (fb_x, fb_y, fb_w, fb_h)
                    self._centered_once = True
                elif (
                    not self._centered_once
                    and not self._manual_maximized
                    and not getattr(native, "is_fullscreen", False)
                    and str(native.WindowState) == "Normal"
                ):
                    sz = native.Size
                    cx = int(wa.X + max(0, (int(wa.Width) - int(sz.Width)) // 2))
                    cy = int(wa.Y + max(0, (int(wa.Height) - int(sz.Height)) // 2))
                    native.Location = Drawing.Point(cx, cy)
                    self._centered_once = True
            except Exception:
                pass

        self._run_on_ui_thread(_apply)

    def _focus_webview(self) -> None:
        def _focus(native: Any) -> None:
            try:
                native.Activate()
                # 부모 Form이 아닌 자식 WebView2 컨트롤만 앞으로/포커스(부모 Form 포커스 시 배경 가림 방지)
                controls = getattr(native, "Controls", None)
                if controls is not None:
                    for i in range(controls.Count):
                        ctrl = controls[i]
                        ctrl.Visible = True
                        ctrl.BringToFront()
                        ctrl.Focus()
            except Exception:
                pass

        self._run_on_ui_thread(_focus)
        if self.window is not None:
            try:
                self.window.evaluate_js("window.focus();")
            except Exception:
                pass

    def _attach_webview_recovery_guard(self, target_url: str) -> None:
        """WebView2 렌더러 프로세스 예기치 종료 시 검은 화면 방지를 위해 자동 복구합니다."""
        if sys.platform != "win32":
            return

        def _hook(native: Any) -> None:
            try:
                controls = getattr(native, "Controls", None)
                if controls is None:
                    return
                for i in range(controls.Count):
                    ctrl = controls[i]
                    core = getattr(ctrl, "CoreWebView2", None)
                    if core is None:
                        continue

                    def _on_process_failed(_sender: Any, _args: Any) -> None:
                        if self.allow_destroy or self._closing_started:
                            return
                        try:
                            ctrl.Reload()
                        except Exception:
                            try:
                                self.window.load_url(target_url)
                            except Exception:
                                pass

                    core.ProcessFailed += _on_process_failed
                    ctrl.Visible = True
                    ctrl.BringToFront()
                    break
            except Exception:
                pass

        self._run_on_ui_thread(_hook)

    def _watch_takeover_or_server_exit(self) -> None:
        """새 인스턴스 인계 신호 또는 서버 외부 종료 감지 시 현재 창을 안전하게 자동 닫습니다."""
        self_pid = os.getpid()
        while not self.allow_destroy and not self._closing_started:
            if _consume_takeover_flag(self.state_root, self_pid):
                self.execute_graceful_shutdown()
                return
            proc = self.server_proc
            if proc is not None and proc.poll() is not None:
                self.cleanup_owner_resources()
                self.allow_destroy = True
                if self.window is not None:
                    try:
                        self.window.destroy()
                    except Exception:
                        pass
                return
            time.sleep(0.12)

    def _send_win32_nclbutton(self, hit_code: int) -> None:
        if sys.platform != "win32":
            return

        def _send(native: Any) -> None:
            import ctypes
            import ctypes.wintypes as wt

            hwnd = native.Handle.ToInt32()
            user32 = ctypes.WinDLL("user32", use_last_error=False)
            user32.ReleaseCapture()
            user32.SendMessageW(wt.HWND(hwnd), 0x00A1, hit_code, 0)  # WM_NCLBUTTONDOWN

        self._run_on_ui_thread(_send)

    def _is_native_fullscreen(self) -> bool:
        if self.window is None:
            return False
        native = getattr(self.window, "native", None)
        return bool(getattr(native, "is_fullscreen", False))

    def _is_native_maximized(self) -> bool:
        if self.window is None:
            return False
        if self._manual_maximized:
            return True
        native = getattr(self.window, "native", None)
        if native is None:
            return False
        try:
            return str(native.WindowState) == "Maximized"
        except Exception:
            return False

    def persist_window_state(self) -> None:
        """현재 창의 최대화 여부 및 일반 크기 좌표를 디스크에 기록합니다."""
        maximized = bool(self._manual_maximized)
        normal_bounds = self._normal_bounds
        if sys.platform == "win32" and self.window is not None:
            def _capture(native: Any) -> tuple[bool, Optional[tuple[int, int, int, int]]]:
                if getattr(native, "is_fullscreen", False):
                    return (bool(self._manual_maximized), self._normal_bounds)
                ws = str(getattr(native, "WindowState", "Normal"))
                if self._manual_maximized or ws == "Maximized":
                    return (True, self._normal_bounds)
                if ws == "Normal":
                    loc = native.Location
                    size = native.Size
                    bounds = _sanitize_normal_bounds((int(loc.X), int(loc.Y), int(size.Width), int(size.Height)))
                    return (False, bounds or self._normal_bounds)
                return (bool(self._manual_maximized), self._normal_bounds)

            captured = self._run_on_ui_thread(_capture)
            if isinstance(captured, tuple) and len(captured) == 2:
                maximized, normal_bounds = bool(captured[0]), captured[1]
                self._normal_bounds = normal_bounds

        save_window_state(
            maximized=maximized,
            normal_bounds=normal_bounds,
            state_path=self.window_state_path,
        )

    def _toggle_workarea_maximize(self) -> bool:
        """프레임리스 창에서 작업표시줄을 가리지 않는 작업영역 기준 최대화/복원을 수행합니다."""
        if self.window is None:
            return False

        if sys.platform != "win32":
            if self._is_native_maximized():
                self.window.restore()
                self._manual_maximized = False
            else:
                self.window.maximize()
                self._manual_maximized = True
            self.persist_window_state()
            return self._manual_maximized

        def _toggle(native: Any) -> bool:
            import System.Drawing as Drawing  # type: ignore
            import System.Windows.Forms as WinForms  # type: ignore

            if getattr(native, "is_fullscreen", False):
                return True

            wa = WinForms.Screen.FromControl(native).WorkingArea
            if not self._manual_maximized and str(native.WindowState) != "Maximized":
                loc = native.Location
                size = native.Size
                self._normal_bounds = _sanitize_normal_bounds((int(loc.X), int(loc.Y), int(size.Width), int(size.Height))) or self._normal_bounds
                native.Location = Drawing.Point(int(wa.X), int(wa.Y))
                native.Size = Drawing.Size(int(wa.Width), int(wa.Height))
                self._manual_maximized = True
                _apply_dwm_win11_frame(native.Handle.ToInt32(), maximized=True)
                return True

            if str(native.WindowState) == "Maximized":
                native.WindowState = WinForms.FormWindowState.Normal
            bounds = _sanitize_normal_bounds(self._normal_bounds)
            if bounds is None:
                fb_w = min(DEFAULT_WIN_WIDTH, int(wa.Width))
                fb_h = min(DEFAULT_WIN_HEIGHT, int(wa.Height))
                bounds = (
                    int(wa.X + max(0, (int(wa.Width) - fb_w) // 2)),
                    int(wa.Y + max(0, (int(wa.Height) - fb_h) // 2)),
                    fb_w,
                    fb_h,
                )
            nx, ny, nw, nh = bounds
            native.Location = Drawing.Point(nx, ny)
            native.Size = Drawing.Size(nw, nh)
            self._manual_maximized = False
            self._normal_bounds = bounds
            _apply_dwm_win11_frame(native.Handle.ToInt32(), maximized=False)
            return False

        res = self._run_on_ui_thread(_toggle)
        self.persist_window_state()
        return bool(res)

    def _start_or_takeover_server(self) -> str:
        """단일 서버 소유권을 확보하고 무콘솔(Job 연동)로 server.py를 시작합니다."""
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            if self.owner_lock.acquire():
                mode, port = resolve_server_port(
                    "snapplayer", host=self.host, preferred_port=self.port,
                )
                if mode == "already_running":
                    owner = _read_owner_manifest(self.owner_path, port)
                    health = probe_app_health(port, host=self.host, timeout=0.35)
                    old_server_pid = (health or {}).get("pid") or (owner or {}).get("server_pid")
                    old_launcher_pid = (owner or {}).get("launcher_pid")
                    self.owner_lock.release()
                    if not self.restart:
                        self.port = port
                        return f"http://{self.host}:{port}/?desktop=1"
                    _write_takeover_flag(self.state_root, old_launcher_pid)
                    requested = bool(owner and owner.get("token") and _request_restart(self.host, port, owner["token"]))
                    if not requested:
                        _write_restart_sentinel(self.state_root, old_launcher_pid)
                        _terminate_pid_tree(old_server_pid)
                    if old_launcher_pid and int(old_launcher_pid) != os.getpid():
                        if not _wait_pid_exit(old_launcher_pid, timeout=4.5):
                            _terminate_pid_tree(old_launcher_pid)
                    time.sleep(0.18)
                    continue
                self.port = port
                return self._spawn_owned_server(port)

            mode, port = resolve_server_port(
                "snapplayer", host=self.host, preferred_port=self.port,
            )
            owner = _read_owner_manifest(self.owner_path, port) or _read_owner_manifest(self.owner_path)
            health = probe_app_health(port, host=self.host, timeout=0.35)
            old_server_pid = (health or {}).get("pid") or (owner or {}).get("server_pid")
            old_launcher_pid = (owner or {}).get("launcher_pid")
            if self.restart and old_launcher_pid and int(old_launcher_pid) != os.getpid():
                _write_takeover_flag(self.state_root, old_launcher_pid)
                requested = bool(owner and owner.get("token") and _request_restart(self.host, port, owner["token"]))
                if not requested:
                    _write_restart_sentinel(self.state_root, old_launcher_pid)
                    _terminate_pid_tree(old_server_pid)
                    _terminate_old_launcher_console(old_launcher_pid)
                if not _wait_pid_exit(old_launcher_pid, timeout=4.5):
                    _terminate_pid_tree(old_launcher_pid)
                time.sleep(0.18)
                continue
            if mode == "already_running" and not self.restart:
                self.port = port
                return f"http://{self.host}:{port}/?desktop=1"
            time.sleep(0.25)

        raise RuntimeError("기존 SnapPlayer 인스턴스 정리에 실패해 새 서버를 시작하지 못했습니다.")

    def _spawn_owned_server(self, port: int) -> str:
        self.state_dir_obj = tempfile.TemporaryDirectory(prefix="desktop_", dir=self.state_root)
        state_file = Path(self.state_dir_obj.name) / "server.json"
        launcher_pid = os.getpid()
        owner = {
            "launcher_pid": launcher_pid,
            "server_pid": None,
            "port": port,
            "url": f"http://{self.host}:{port}",
            "token": self.token,
        }
        _write_json_atomic(self.owner_path, owner)

        child_env = os.environ.copy()
        child_env["SNAPPLAYER_HOST"] = self.host
        child_env["SNAPPLAYER_PORT"] = str(port)
        child_env["SNAPPLAYER_LAUNCHER_STATE"] = str(state_file)
        child_env["SNAPPLAYER_RESTART_TOKEN"] = self.token
        child_env["SNAPPLAYER_DESKTOP_MODE"] = "1"
        child_env["SUBSTREAM_HOST"] = self.host
        child_env["SUBSTREAM_PORT"] = str(port)
        child_env["SUBSTREAM_LAUNCHER_STATE"] = str(state_file)
        child_env["SUBSTREAM_RESTART_TOKEN"] = self.token
        child_env["SNAPPLAYER_NO_BROWSER"] = "1"
        child_env["WEB_JONKU_NO_BROWSER"] = "1"

        python_exe = _resolve_python_for_server()
        self.server_proc = start_owned_process(
            [python_exe, "-u", str(BASE_DIR / "server.py")],
            cwd=BASE_DIR,
            env=child_env,
        )

        # 헬스체크 대기 (최대 20초)
        wait_deadline = time.monotonic() + 20.0
        while time.monotonic() < wait_deadline:
            if self.allow_destroy or self._closing_started:
                break
            if self.server_proc.poll() is not None:
                if _consume_restart_sentinel(self.state_root, launcher_pid):
                    break
                raise RuntimeError("SnapPlayer 로컬 서버가 예기치 않게 종료되었습니다.")
            if state_file.is_file():
                try:
                    info = json.loads(state_file.read_text(encoding="utf-8"))
                    health = probe_app_health(int(info["port"]), host=self.host, timeout=0.2)
                    if health and health.get("pid") == info.get("pid"):
                        self.server_pid = int(info["pid"])
                        self.port = int(info["port"])
                        owner["server_pid"] = self.server_pid
                        owner["port"] = self.port
                        owner["url"] = str(info["url"])
                        _write_json_atomic(self.owner_path, owner)
                        return f"http://{self.host}:{self.port}/?desktop=1"
                except (OSError, ValueError, KeyError):
                    pass
            time.sleep(0.08)

        raise RuntimeError("SnapPlayer 서버 응답 대기 시간이 초과되었습니다.")

    def _push_shutdown_ui(self, payload: dict[str, Any]) -> None:
        if self.window is None:
            return
        try:
            encoded = json.dumps(payload, ensure_ascii=False)
            self.window.evaluate_js(
                f"window.__snapDesktopUpdateShutdown && window.__snapDesktopUpdateShutdown({encoded});"
            )
        except Exception:
            pass

    def _api_post_shutdown(self) -> Optional[dict[str, Any]]:
        req = urllib.request.Request(
            f"http://{self.host}:{self.port}/api/admin/shutdown",
            data=b"{}",
            headers={"Content-Type": "application/json", "X-Substream-Restart-Token": self.token},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    def _api_get_shutdown_status(self) -> Optional[dict[str, Any]]:
        req = urllib.request.Request(
            f"http://{self.host}:{self.port}/api/admin/shutdown/status",
            headers={"X-Substream-Restart-Token": self.token},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=0.8) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    def execute_graceful_shutdown(self) -> None:
        """서버 안전 종료 단계를 UI 오버레이에 실시간 표시한 뒤 창과 프로세스를 정리합니다."""
        with self._closing_lock:
            if self._closing_started:
                return
            self._closing_started = True

        self.persist_window_state()
        self._state_saved_on_close = True

        initial_steps = [
            {"id": "saving", "label": "재생 세션 · 작업 상태 저장", "status": "running", "detail": "서버에 안전 종료 요청 중…"},
            {"id": "stopping_workers", "label": "실행 중인 AI · FFmpeg 작업 정리", "status": "pending", "detail": ""},
            {"id": "releasing_models", "label": "AI 모델 메모리 · 스트림 해제", "status": "pending", "detail": ""},
            {"id": "closing_server", "label": "로컬 서버 안전 종료", "status": "pending", "detail": ""},
        ]
        self._push_shutdown_ui({"active": True, "done": False, "phase": "saving", "steps": initial_steps})

        if self.server_proc is not None and self.server_proc.poll() is None:
            started_resp = self._api_post_shutdown()
            if started_resp and started_resp.get("steps"):
                self._push_shutdown_ui(started_resp)

            latest_steps = (started_resp or {}).get("steps") or initial_steps
            deadline = time.monotonic() + 5.5
            while time.monotonic() < deadline:
                if self.server_proc.poll() is not None:
                    break
                status = self._api_get_shutdown_status()
                if status and status.get("steps"):
                    latest_steps = status["steps"]
                    self._push_shutdown_ui(status)
                time.sleep(0.09)

            proc_exited = self.server_proc.poll() is not None
            if not proc_exited:
                # 제한 시간 내 미종료 시 Job Object로 하위 AI·FFmpeg 트리 일괄 정리
                for step in latest_steps:
                    if step["status"] != "done":
                        step["status"] = "done"
                        if step["id"] == "closing_server":
                            step["detail"] = "잔여 프로세스 강제 정리 완료"
                self._push_shutdown_ui({"active": True, "done": True, "phase": "done", "steps": latest_steps})
                close_process_job()
            else:
                for step in latest_steps:
                    step["status"] = "done"
                    if step["id"] == "closing_server":
                        pid_str = f"PID {self.server_pid}" if self.server_pid else "로컬 서버"
                        step["detail"] = f"{pid_str} 안전 종료 확인 완료"
                self._push_shutdown_ui({"active": True, "done": True, "phase": "done", "steps": latest_steps})
        else:
            for step in initial_steps:
                step["status"] = "done"
                step["detail"] = "완료"
            self._push_shutdown_ui({"active": True, "done": True, "phase": "done", "steps": initial_steps})

        time.sleep(0.32)
        self.cleanup_owner_resources()
        self.allow_destroy = True
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:
                pass

    def cleanup_owner_resources(self) -> None:
        if not self._state_saved_on_close:
            self.persist_window_state()
            self._state_saved_on_close = True
        close_process_job()
        proc = self.server_proc
        self.server_proc = None
        if proc is not None:
            try:
                proc.wait(timeout=2.0)
            except Exception:
                pass
            if hasattr(proc, "close"):
                try:
                    proc.close()
                except Exception:
                    pass
        current_owner = _read_owner_manifest(self.owner_path, self.port)
        if current_owner and current_owner.get("launcher_pid") == os.getpid():
            self.owner_path.unlink(missing_ok=True)
        self.owner_lock.release()
        if self.state_dir_obj is not None:
            try:
                self.state_dir_obj.cleanup()
            except Exception:
                pass
            self.state_dir_obj = None


class WindowBridge:
    """프론트엔드 JavaScript에서 네이티브 데스크톱 창과 종료 흐름을 제어하는 브릿지."""

    def __init__(self, session: DesktopAppSession) -> None:
        self._session = session

    def get_window_state(self) -> dict[str, Any]:
        return {
            "desktop": True,
            "maximized": self._session._is_native_maximized(),
            "fullscreen": self._session._is_native_fullscreen(),
            "server_pid": self._session.server_pid,
            "port": self._session.port,
        }

    def start_drag(self) -> None:
        if not self._session._is_native_fullscreen():
            self._session._send_win32_nclbutton(2)  # HTCAPTION

    def start_resize(self, edge: str) -> None:
        hit = _RESIZE_HIT_TEST.get(str(edge or "").strip().lower())
        if hit and not self._session._is_native_fullscreen() and not self._session._is_native_maximized():
            self._session._send_win32_nclbutton(hit)

    def minimize(self) -> None:
        if self._session.window is not None:
            self._session.window.minimize()

    def toggle_maximize(self) -> dict[str, Any]:
        maximized = self._session._toggle_workarea_maximize()
        return {"maximized": maximized}

    def set_fullscreen(self, enabled: bool) -> dict[str, Any]:
        if self._session.window is None:
            return {"fullscreen": False}
        target = bool(enabled)
        current = self._session._is_native_fullscreen()
        if target != current:
            self._session.window.toggle_fullscreen()
            time.sleep(0.03)
        return {"fullscreen": self._session._is_native_fullscreen()}

    def toggle_fullscreen(self) -> dict[str, Any]:
        if self._session.window is None:
            return {"fullscreen": False}
        self._session.window.toggle_fullscreen()
        time.sleep(0.03)
        return {"fullscreen": self._session._is_native_fullscreen()}

    def read_clipboard(self) -> dict[str, Any]:
        """브라우저 권한 팝업 없이 네이티브 OS 클립보드 텍스트를 직접 읽습니다."""
        if sys.platform == "win32":
            def _win_read(_native: Any) -> Optional[str]:
                try:
                    import System.Windows.Forms as WinForms  # type: ignore

                    if WinForms.Clipboard.ContainsText():
                        return str(WinForms.Clipboard.GetText() or "")
                    return ""
                except Exception:
                    return None

            res = self._session._run_on_ui_thread(_win_read)
            if res is not None:
                return {"ok": True, "text": str(res).strip()}
        try:
            from api.routers.system import _read_clipboard_text

            return {"ok": True, "text": str(_read_clipboard_text() or "").strip()}
        except Exception:
            return {"ok": False, "text": ""}

    def request_app_close(self) -> dict[str, Any]:
        threading.Thread(
            target=self._session.execute_graceful_shutdown,
            daemon=True,
            name="desktop-close-runner",
        ).start()
        return {"closing": True}


def _compute_primary_workarea_rect() -> Optional[tuple[int, int, int, int]]:
    """작업표시줄을 제외한 주 모니터 작업영역 (x, y, width, height)을 계산합니다."""
    try:
        screens = webview.screens
        if not screens:
            return None
        scr = screens[0]
        if sys.platform == "win32":
            import ctypes

            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            wa = RECT()
            user32 = ctypes.WinDLL("user32", use_last_error=False)
            mon_w = int(user32.GetSystemMetrics(0) or 0)
            mon_h = int(user32.GetSystemMetrics(1) or 0)
            ok = bool(user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(wa), 0))  # SPI_GETWORKAREA
            if ok and mon_w > 0 and mon_h > 0:
                wa_x = int(scr.x + (wa.left / mon_w) * scr.width)
                wa_y = int(scr.y + (wa.top / mon_h) * scr.height)
                wa_w = int(((wa.right - wa.left) / mon_w) * scr.width)
                wa_h = int(((wa.bottom - wa.top) / mon_h) * scr.height)
                return (wa_x, wa_y, max(640, wa_w), max(420, wa_h))
        return (int(scr.x), int(scr.y), int(scr.width), int(scr.height))
    except Exception:
        return None


def _compute_initial_centered_origin(win_width: int, win_height: int) -> tuple[Optional[int], Optional[int]]:
    """창 생성 첫 프레임부터 작업표시줄을 제외한 주 모니터 정중앙에 배치되도록 초기 논리 좌표를 계산합니다."""
    rect = _compute_primary_workarea_rect()
    if rect is None:
        return (None, None)
    wa_x, wa_y, wa_w, wa_h = rect
    return (
        wa_x + max(0, (wa_w - win_width) // 2),
        wa_y + max(0, (wa_h - win_height) // 2),
    )


def run_desktop_app(*, restart: bool = True, preferred_port: Optional[int] = None) -> int:
    _set_windows_app_user_model_id()
    icon_path = ensure_app_icon()
    WEBVIEW_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    session = DesktopAppSession(restart=restart, preferred_port=preferred_port)
    bridge = WindowBridge(session)

    # 창을 열기 전에 기존 창·서버 인계 및 새 서버 준비를 완료해
    # WebView2 UserDataFolder 경합 및 _LOADING_HTML->load_url 전환 검은 화면을 원천 방지
    target_url = session._start_or_takeover_server()

    win_width, win_height = DEFAULT_WIN_WIDTH, DEFAULT_WIN_HEIGHT
    if session._manual_maximized:
        wa_rect = _compute_primary_workarea_rect()
        if wa_rect is not None:
            init_x, init_y, win_width, win_height = wa_rect
        else:
            init_x, init_y = _compute_initial_centered_origin(win_width, win_height)
    else:
        init_x, init_y = _compute_initial_centered_origin(win_width, win_height)

    window = webview.create_window(
        "SnapPlayer — 실시간 AI 자막 플레이어",
        url=target_url,
        js_api=bridge,
        width=win_width,
        height=win_height,
        x=init_x,
        y=init_y,
        min_size=(1000, 660),
        resizable=True,
        frameless=True,
        easy_drag=False,
        background_color="#0b0d12",
        text_select=False,
    )
    session.window = window

    def _on_closing() -> bool:
        if session.allow_destroy:
            return True
        bridge.request_app_close()
        return False

    def _on_shown() -> None:
        session._apply_win32_window_polish()

    def _on_loaded() -> None:
        session._attach_webview_recovery_guard(target_url)
        session._focus_webview()

    window.events.closing += _on_closing
    window.events.shown += _on_shown
    window.events.loaded += _on_loaded

    def _bootstrap_worker() -> None:
        threading.Thread(
            target=session._watch_takeover_or_server_exit,
            daemon=True,
            name="desktop-takeover-watcher",
        ).start()

    try:
        webview.start(
            _bootstrap_worker,
            gui="edgechromium" if sys.platform == "win32" else None,
            debug=False,
            private_mode=False,
            storage_path=str(WEBVIEW_PROFILE_DIR),
            icon=str(icon_path) if icon_path else None,
        )
    finally:
        session.cleanup_owner_resources()
    return 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="SnapPlayer 독립 데스크톱 앱")
    parser.add_argument("--restart", dest="restart", action="store_true", help="기존 서버를 안전 재시작 후 앱 창 실행")
    parser.add_argument("--no-restart", dest="restart", action="store_false", help="이미 실행 중이면 재시작 없이 연결")
    parser.add_argument("--port", type=int, default=None, help="우선 사용할 로컬 포트")
    parser.set_defaults(restart=True)
    args = parser.parse_args()
    raise SystemExit(run_desktop_app(restart=args.restart, preferred_port=args.port))
