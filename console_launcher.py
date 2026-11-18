"""로컬 서버 및 전체 하위 처리 프로세스 트리의 가시 콘솔 소유자."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from config import load_settings
from core.infra.managed_process import close_process_job, start_owned_process
from core.infra.port_helper import open_dashboard_url, probe_app_health, resolve_server_port


BASE_DIR = Path(__file__).resolve().parent
_CONSOLE_CTRL_HANDLER = None


def _configure_console_utf8() -> None:
    """Windows 콘솔 창에서 한글 로그가 깨지지 않도록 UTF-8 입출력을 설정합니다."""
    if sys.platform == "win32":
        try:
            import ctypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=False)
            kernel.SetConsoleOutputCP(65001)
            kernel.SetConsoleCP(65001)
            kernel.SetConsoleTitleW("SnapPlayer - AI 자막 · 더빙 서버 콘솔")
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _register_console_close_handler() -> None:
    """콘솔 X 버튼(CTRL_CLOSE_EVENT) 또는 Ctrl+C 시 하위 프로세스 Job을 즉시 종료합니다."""
    global _CONSOLE_CTRL_HANDLER
    if sys.platform != "win32" or _CONSOLE_CTRL_HANDLER is not None:
        return
    try:
        import ctypes
        from ctypes import wintypes

        handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        def _on_ctrl(ctrl_type: int) -> bool:
            if ctrl_type in (0, 1, 2, 5, 6):  # CTRL_C, CTRL_BREAK, CTRL_CLOSE, LOGOFF, SHUTDOWN
                close_process_job()
                if ctrl_type == 2:
                    return False
            return False

        cb = handler_type(_on_ctrl)
        kernel = ctypes.WinDLL("kernel32", use_last_error=False)
        if kernel.SetConsoleCtrlHandler(cb, True):
            _CONSOLE_CTRL_HANDLER = cb
    except Exception:
        pass


def _print_banner() -> None:
    print("========================================================", flush=True)
    print("           SnapPlayer AI 자막 · 더빙 서버 콘솔", flush=True)
    print("========================================================", flush=True)


class ConsoleOwnerLock:
    """단일 런처가 소유권을 유지하도록 파일 잠금을 관리합니다(비정상 종료 시 OS가 자동 해제)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.file = None

    def acquire(self) -> bool:
        if self.file is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, BlockingIOError):
            handle.close()
            return False
        self.file = handle
        return True

    def release(self) -> None:
        handle, self.file = self.file, None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _read_owner_manifest(path: Path, port: int) -> dict | None:
    try:
        owner = json.loads(path.read_text(encoding="utf-8"))
        if owner.get("port") == port and owner.get("token") and owner.get("launcher_pid"):
            return owner
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _request_restart(host: str, port: int, token: str) -> bool:
    request = urllib.request.Request(
        f"http://{host}:{port}/api/admin/restart",
        data=b"{}",
        headers={"Content-Type": "application/json", "X-Substream-Restart-Token": token},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=4.0) as response:
            result = json.loads(response.read().decode("utf-8"))
            return 200 <= response.status < 300 and result.get("ok") is True
    except (OSError, ValueError, urllib.error.URLError, urllib.error.HTTPError):
        return False


def _run_owned_server(host: str, port: int, owner_lock: ConsoleOwnerLock) -> int:
    state_root = BASE_DIR / "data" / "tmp"
    state_root.mkdir(parents=True, exist_ok=True)
    owner_path = state_root / "console_owner.json"
    launcher_pid = os.getpid()
    token = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory(prefix="console_", dir=state_root) as state_dir:
        state_file = Path(state_dir) / "server.json"
        owner = {"launcher_pid": launcher_pid, "server_pid": None, "port": port,
                 "url": f"http://{host}:{port}", "token": token}
        _write_json_atomic(owner_path, owner)
        child_env = os.environ.copy()
        child_env["SNAPPLAYER_HOST"] = host
        child_env["SNAPPLAYER_PORT"] = str(port)
        child_env["SNAPPLAYER_LAUNCHER_STATE"] = str(state_file)
        child_env["SNAPPLAYER_RESTART_TOKEN"] = token
        child_env["SUBSTREAM_HOST"] = host
        child_env["SUBSTREAM_PORT"] = str(port)
        child_env["SUBSTREAM_LAUNCHER_STATE"] = str(state_file)
        child_env["SUBSTREAM_RESTART_TOKEN"] = token
        # 브라우저 프로세스는 서버 종료 시 함께 종료되는 Job 외부에서 실행해야 함
        child_env["SNAPPLAYER_NO_BROWSER"] = "1"
        child_env["WEB_JONKU_NO_BROWSER"] = "1"
        _register_console_close_handler()
        print("[안내] 이 콘솔 창이 서버와 모든 AI 작업(음성인식·번역·더빙)을 함께 관리합니다.", flush=True)
        print("[안내] 종료하려면 Ctrl+C를 누르거나 콘솔 창(X)을 닫으세요. 하위 프로세스도 전부 종료됩니다.", flush=True)
        process = start_owned_process(
            [sys.executable, "-u", str(BASE_DIR / "server.py")], cwd=BASE_DIR, env=child_env,
        )
        dashboard_opened = False
        try:
            while process.poll() is None:
                if not dashboard_opened and state_file.is_file():
                    try:
                        state = json.loads(state_file.read_text(encoding="utf-8"))
                        health = probe_app_health(state["port"], host=host, timeout=0.15)
                        if health and health.get("app") in ("snapplayer", "substream-studio") and health.get("pid") == state["pid"]:
                            owner["server_pid"] = state["pid"]
                            _write_json_atomic(owner_path, owner)
                            print(f"[준비 완료] {state['url']} | 서버 PID: {state['pid']} (대시보드를 엽니다)", flush=True)
                            open_dashboard_url(state["url"])
                            dashboard_opened = True
                    except (OSError, ValueError, KeyError):
                        pass
                try:
                    process.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass
            code = process.wait()
            if code == 0 and not dashboard_opened and not state_file.exists():
                # 다른 런처가 시작 경합에서 먼저 실행된 경우
                open_dashboard_url(f"http://{host}:{port}")
            return code
        except KeyboardInterrupt:
            print("\n[안내] SnapPlayer 서버를 안전하게 종료합니다...", flush=True)
            try:
                process.wait(timeout=8)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                print("[안내] 남은 AI 작업 프로세스를 강제 정리합니다...", flush=True)
            return 0
        finally:
            close_process_job()
            if sys.platform != "win32" and process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
            if hasattr(process, "close"):
                process.close()
            print("[종료 완료] 서버와 모든 하위 AI 작업 프로세스가 정리되었습니다.", flush=True)
            current_owner = _read_owner_manifest(owner_path, port)
            if current_owner and current_owner.get("launcher_pid") == launcher_pid:
                owner_path.unlink(missing_ok=True)
            owner_lock.release()


def _wait_for_restart_owner(
    *, host: str, port: int, old_server_pid: int | None, owner_lock: ConsoleOwnerLock,
) -> int:
    deadline = time.monotonic() + 45.0
    url = f"http://{host}:{port}"
    print("[안내] 재시작 요청을 전송했습니다. 기존 콘솔과 서버 종료를 기다리는 중...", flush=True)
    while time.monotonic() < deadline:
        health = probe_app_health(port, host=host, timeout=0.15)
        if health and old_server_pid is not None and health.get("pid") != old_server_pid:
            print("[안내] 다른 콘솔 런처가 재시작을 완료했습니다.", flush=True)
            open_dashboard_url(f"http://{host}:{health.get('port', port)}")
            return 0
        if owner_lock.acquire():
            mode, next_port = resolve_server_port(
                "snapplayer", host=host, preferred_port=port,
            )
            if mode == "already_running":
                if health and health.get("pid") == old_server_pid:
                    owner_lock.release()
                    time.sleep(0.2)
                    continue
                print("[안내] 재시작된 서버가 이미 준비되었습니다.", flush=True)
                open_dashboard_url(f"http://{host}:{next_port}")
                owner_lock.release()
                return 0
            return _run_owned_server(host, next_port, owner_lock)
        time.sleep(0.2)
    print("[오류] 기존 콘솔의 종료 대기가 시간 초과되었습니다.", flush=True)
    print("[안내] 기존 대시보드 창은 계속 사용할 수 있습니다.", flush=True)
    open_dashboard_url(url)
    return 1


def _write_json_atomic(path: Path, value: dict) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value), encoding="utf-8")
    temp.replace(path)


def run_console(*, restart: bool = False) -> int:
    settings = load_settings()
    host = settings.substream_host
    preferred_port = settings.substream_port
    state_root = BASE_DIR / "data" / "tmp"
    state_root.mkdir(parents=True, exist_ok=True)
    owner_lock = ConsoleOwnerLock(state_root / "console_owner.lock")

    if owner_lock.acquire():
        mode, port = resolve_server_port(
            "snapplayer", host=host, preferred_port=preferred_port,
        )
        if mode == "already_running":
            print("[안내] SnapPlayer가 이미 실행 중입니다. 기존 대시보드를 엽니다.", flush=True)
            print(
                "[안내] 수동 실행된 이전 서버라 자동 재시작할 수 없습니다. "
                "기존 콘솔 창을 한 번 닫은 뒤 배치 파일을 다시 실행하세요.",
                flush=True,
            )
            open_dashboard_url(f"http://{host}:{port}")
            owner_lock.release()
            return 0
        return _run_owned_server(host, port, owner_lock)

    mode, port = resolve_server_port(
        "snapplayer", host=host, preferred_port=preferred_port,
    )
    if mode == "already_running":
        owner = _read_owner_manifest(state_root / "console_owner.json", port)
        if restart and owner and _request_restart(host, port, owner["token"]):
            print("[재시작] 이미 실행 중인 SnapPlayer를 종료하고 최신 코드로 다시 시작합니다...", flush=True)
            return _wait_for_restart_owner(
                host=host, port=port, old_server_pid=owner.get("server_pid"), owner_lock=owner_lock,
            )
        print("[안내] SnapPlayer가 이미 실행 중입니다. 기존 대시보드를 엽니다.", flush=True)
        if restart:
            print("[안내] 수동 실행된 이전 서버(관리 토큰 없음)라 기존 대시보드만 엽니다.", flush=True)
        open_dashboard_url(f"http://{host}:{port}")
        return 0

    # 기존 소유 콘솔이 잠금을 먼저 잡았으나 아직 포트를 바인딩하기 전인 경우 대기
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if owner_lock.acquire():
            mode, port = resolve_server_port(
                "snapplayer", host=host, preferred_port=preferred_port,
            )
            if mode == "already_running":
                print("[안내] 기존 콘솔에서 SnapPlayer가 시작되었습니다. 대시보드를 엽니다.", flush=True)
                open_dashboard_url(f"http://{host}:{port}")
                owner_lock.release()
                return 0
            return _run_owned_server(host, port, owner_lock)
        current = probe_app_health(port, host=host, timeout=0.15)
        if current:
            print("[안내] 기존 콘솔에서 SnapPlayer가 시작 중입니다. 대시보드를 엽니다.", flush=True)
            open_dashboard_url(f"http://{host}:{current.get('port', port)}")
            return 0
        time.sleep(0.2)
    print("[오류] 기존 콘솔 시작 대기 시간이 초과되었습니다.", flush=True)
    return 1


if __name__ == "__main__":
    import argparse

    _configure_console_utf8()
    _print_banner()
    parser = argparse.ArgumentParser(description="SnapPlayer 콘솔 런처")
    parser.add_argument("--restart", dest="restart", action="store_true", help="실행 중인 관리형 서버를 종료하고 최신 코드로 재시작")
    parser.add_argument("--no-restart", dest="restart", action="store_false", help="이미 실행 중이면 재시작 없이 대시보드만 열기")
    parser.set_defaults(restart=False)
    raise SystemExit(run_console(restart=parser.parse_args().restart))
