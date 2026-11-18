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
        print("[INFO] This console owns the server and all processing workers.", flush=True)
        print("[INFO] Ctrl+C: save and stop. Closing this window: stop all owned processes.", flush=True)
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
                            print(f"[READY] {state['url']} | Server PID {state['pid']}", flush=True)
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
            print("\n[INFO] Stopping SnapPlayer...", flush=True)
            try:
                process.wait(timeout=8)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                print("[INFO] Finishing remaining owned processes.", flush=True)
            return 0
        finally:
            close_process_job()
            if sys.platform != "win32" and process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
            if hasattr(process, "close"):
                process.close()
            print("[INFO] Server and processing workers have stopped.", flush=True)
            current_owner = _read_owner_manifest(owner_path, port)
            if current_owner and current_owner.get("launcher_pid") == launcher_pid:
                owner_path.unlink(missing_ok=True)
            owner_lock.release()


def _wait_for_restart_owner(
    *, host: str, port: int, old_server_pid: int | None, owner_lock: ConsoleOwnerLock,
) -> int:
    deadline = time.monotonic() + 45.0
    url = f"http://{host}:{port}"
    print("[INFO] Restart requested. Waiting for the old console and server to close...", flush=True)
    while time.monotonic() < deadline:
        health = probe_app_health(port, host=host, timeout=0.15)
        if health and old_server_pid is not None and health.get("pid") != old_server_pid:
            print("[INFO] Another launcher completed the restart.", flush=True)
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
                print("[INFO] The restarted server is already ready.", flush=True)
                open_dashboard_url(f"http://{host}:{next_port}")
                owner_lock.release()
                return 0
            return _run_owned_server(host, next_port, owner_lock)
        time.sleep(0.2)
    print("[ERROR] Timed out waiting for the old console to release the server.", flush=True)
    print("[INFO] The existing dashboard is still available.", flush=True)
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
            print("[INFO] SnapPlayer is already running. Opening its dashboard.", flush=True)
            print(
                "[INFO] This older or unmanaged server cannot be restarted automatically. "
                "Close its original console once, then launch this BAT again.",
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
            return _wait_for_restart_owner(
                host=host, port=port, old_server_pid=owner.get("server_pid"), owner_lock=owner_lock,
            )
        print("[INFO] SnapPlayer is already running. Opening its dashboard.", flush=True)
        if restart:
            print("[INFO] Automatic restart is unavailable for this older or unmanaged instance.", flush=True)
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
                print("[INFO] SnapPlayer is starting in the original console.", flush=True)
                open_dashboard_url(f"http://{host}:{port}")
                owner_lock.release()
                return 0
            return _run_owned_server(host, port, owner_lock)
        current = probe_app_health(port, host=host, timeout=0.15)
        if current:
            print("[INFO] SnapPlayer is starting in the original console.", flush=True)
            open_dashboard_url(f"http://{host}:{current.get('port', port)}")
            return 0
        time.sleep(0.2)
    print("[ERROR] Timed out waiting for the original console to start.", flush=True)
    return 1


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="SnapPlayer console launcher")
    parser.add_argument("--restart", action="store_true", help="Explicitly restart a managed running server")
    raise SystemExit(run_console(restart=parser.parse_args().restart))
