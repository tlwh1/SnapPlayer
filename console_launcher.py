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

from typing import Optional

from config import BASE_DIR as _CONFIG_BASE_DIR, DATA_DIR, load_settings
from core.infra.managed_process import close_process_job, start_owned_process
from core.infra.port_helper import open_dashboard_url, probe_app_health, resolve_server_port


BASE_DIR = Path(__file__).resolve().parent
_CONSOLE_CTRL_HANDLER = None


def _default_state_root() -> Path:
    """테스트의 BASE_DIR 모의 치환을 유지하면서 wheel 설치 시 쓰기 가능한 상태 디렉터리를 반환합니다."""
    if BASE_DIR != _CONFIG_BASE_DIR:
        return BASE_DIR / "data" / "tmp"
    return DATA_DIR / "tmp"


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


def _read_owner_manifest(path: Path, port: int | None = None) -> dict | None:
    try:
        owner = json.loads(path.read_text(encoding="utf-8"))
        if (port is None or owner.get("port") == port) and owner.get("launcher_pid"):
            return owner
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _restart_sentinel_path(state_root: Path, launcher_pid: int) -> Path:
    return state_root / f"console_restart_{int(launcher_pid)}.flag"


def _write_restart_sentinel(state_root: Path, launcher_pid: int | None) -> None:
    if not launcher_pid or int(launcher_pid) <= 0:
        return
    try:
        state_root.mkdir(parents=True, exist_ok=True)
        _restart_sentinel_path(state_root, int(launcher_pid)).write_text("1", encoding="utf-8")
    except OSError:
        pass


def _consume_restart_sentinel(state_root: Path, launcher_pid: int) -> bool:
    flag = _restart_sentinel_path(state_root, int(launcher_pid))
    if not flag.is_file():
        return False
    try:
        flag.unlink(missing_ok=True)
    except OSError:
        pass
    return True


def _terminate_pid_tree(pid: int | None) -> None:
    """지정 PID와 하위 프로세스 트리를 OS 레벨에서 안전 종료합니다(자기 자신/부모 콘솔 제외)."""
    if not pid:
        return
    target = int(pid)
    self_pid = os.getpid()
    parent_pid = os.getppid() if hasattr(os, "getppid") else None
    if target <= 0 or target == self_pid or (parent_pid and target == parent_pid):
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(target)],
                capture_output=True,
                check=False,
                timeout=5.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            import signal

            os.kill(target, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        pass


def _find_parent_bat_cmd_pid(pid: int | None) -> int | None:
    """Windows에서 해당 런처를 실행한 start_snapplayer.bat cmd.exe 부모 PID를 조회합니다."""
    if sys.platform != "win32" or not pid or int(pid) <= 0:
        return None
    try:
        ps_cmd = (
            f"$p={int(pid)};"
            "for($i=0;$i -lt 5 -and $p -gt 0;$i++){"
            "$o=Get-CimInstance Win32_Process -Filter \"ProcessId=$p\" -ErrorAction SilentlyContinue;"
            "if(-not $o){break};"
            "if($o.Name -ieq 'cmd.exe' -and $o.CommandLine -like '*start_snapplayer.bat*'){$o.ProcessId;break};"
            "$p=[int]$o.ParentProcessId"
            "}"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (proc.stdout or "").strip().splitlines()
        if proc.returncode == 0 and out and out[0].strip().isdigit():
            return int(out[0].strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def _terminate_old_launcher_console(old_launcher_pid: int | None) -> None:
    """구 런처가 센티넬 종료에 실패한 경우 해당 .bat 콘솔 창까지 깔끔히 닫습니다(pause 방지)."""
    if not old_launcher_pid or int(old_launcher_pid) == os.getpid():
        return
    old_cmd = _find_parent_bat_cmd_pid(old_launcher_pid)
    self_cmd = _find_parent_bat_cmd_pid(os.getpid())
    if old_cmd and old_cmd != self_cmd:
        _terminate_pid_tree(old_cmd)
    else:
        _terminate_pid_tree(old_launcher_pid)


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
    state_root = _default_state_root()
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
            if _consume_restart_sentinel(state_root, launcher_pid):
                print("[안내] 새 콘솔 요청으로 기존 서버를 인계하고 이 콘솔을 종료합니다.", flush=True)
                return 0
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
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            if hasattr(process, "close"):
                process.close()
            print("[종료 완료] 서버와 모든 하위 AI 작업 프로세스가 정리되었습니다.", flush=True)
            current_owner = _read_owner_manifest(owner_path, port)
            if current_owner and current_owner.get("launcher_pid") == launcher_pid:
                owner_path.unlink(missing_ok=True)
            owner_lock.release()


def _wait_for_restart_owner(
    *,
    host: str,
    port: int,
    old_server_pid: int | None,
    owner_lock: ConsoleOwnerLock,
    old_launcher_pid: int | None = None,
    state_root: Path | None = None,
    grace_sec: float = 5.0,
) -> int:
    deadline = time.monotonic() + 30.0
    force_after = time.monotonic() + max(0.0, float(grace_sec))
    last_force_at = -1e9
    url = f"http://{host}:{port}"
    eff_state_root = state_root or _default_state_root()
    owner_path = eff_state_root / "console_owner.json"
    print("[안내] 기존 콘솔·서버 종료를 기다린 후 현재 창에서 새로 시작합니다...", flush=True)

    while time.monotonic() < deadline:
        now = time.monotonic()
        health = probe_app_health(port, host=host, timeout=0.2)
        if owner_lock.acquire():
            mode, next_port = resolve_server_port(
                "snapplayer", host=host, preferred_port=port,
            )
            if mode == "already_running":
                # 락은 회수했으나 기존 서버 소켓이 아직 내려가는 중이면 직접 종료시켜 현재 창이 반드시 인계받는다
                live_health = health or probe_app_health(next_port, host=host, timeout=0.35)
                live_pid = (live_health or {}).get("pid") or old_server_pid
                owner_lock.release()
                if now >= force_after and (now - last_force_at) >= 2.0:
                    print("[안내] 기존 서버 종료 지연으로 프로세스를 직접 정리합니다...", flush=True)
                    _write_restart_sentinel(eff_state_root, old_launcher_pid)
                    _terminate_pid_tree(live_pid)
                    last_force_at = time.monotonic()
                time.sleep(0.2)
                continue
            return _run_owned_server(host, next_port, owner_lock)

        # 다른 제3의 새 런처가 이미 재시작을 완료해 락과 새 server_pid를 잡은 경우에만 양보
        current_owner = _read_owner_manifest(owner_path)
        current_launcher = (current_owner or {}).get("launcher_pid")
        current_server = (current_owner or {}).get("server_pid")
        if (
            health
            and current_launcher
            and current_launcher != old_launcher_pid
            and current_launcher != os.getpid()
            and current_server is not None
            and health.get("pid") == current_server
            and health.get("pid") != old_server_pid
        ):
            print("[안내] 다른 신규 콘솔 런처가 이미 재시작을 완료했습니다.", flush=True)
            open_dashboard_url(f"http://{host}:{health.get('port', port)}")
            return 0

        if now >= force_after and (now - last_force_at) >= 2.0:
            print("[안내] 기존 콘솔 응답 지연으로 이전 콘솔·서버를 직접 정리합니다...", flush=True)
            _write_restart_sentinel(eff_state_root, old_launcher_pid)
            live_pid = (health or {}).get("pid") or old_server_pid
            _terminate_pid_tree(live_pid)
            if old_launcher_pid and old_launcher_pid != os.getpid():
                _terminate_old_launcher_console(old_launcher_pid)
            last_force_at = time.monotonic()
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
    state_root = _default_state_root()
    state_root.mkdir(parents=True, exist_ok=True)
    owner_lock = ConsoleOwnerLock(state_root / "console_owner.lock")
    owner_path = state_root / "console_owner.json"

    if owner_lock.acquire():
        mode, port = resolve_server_port(
            "snapplayer", host=host, preferred_port=preferred_port,
        )
        if mode == "already_running":
            if restart:
                owner = _read_owner_manifest(owner_path, port)
                health = probe_app_health(port, host=host, timeout=0.35)
                old_server_pid = (health or {}).get("pid") or (owner or {}).get("server_pid")
                old_launcher_pid = (owner or {}).get("launcher_pid")
                print("[재시작] 기존 실행 중인 서버를 종료하고 현재 콘솔에서 새로 시작합니다...", flush=True)
                requested = bool(owner and owner.get("token") and _request_restart(host, port, owner["token"]))
                owner_lock.release()
                if not requested:
                    _write_restart_sentinel(state_root, old_launcher_pid)
                    _terminate_pid_tree(old_server_pid)
                return _wait_for_restart_owner(
                    host=host,
                    port=port,
                    old_server_pid=old_server_pid,
                    old_launcher_pid=old_launcher_pid,
                    owner_lock=owner_lock,
                    state_root=state_root,
                    grace_sec=5.0 if requested else 0.5,
                )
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
        owner = _read_owner_manifest(owner_path, port) or _read_owner_manifest(owner_path)
        health = probe_app_health(port, host=host, timeout=0.35)
        old_server_pid = (health or {}).get("pid") or (owner or {}).get("server_pid")
        old_launcher_pid = (owner or {}).get("launcher_pid")
        if restart:
            requested = bool(owner and owner.get("token") and _request_restart(host, port, owner["token"]))
            if requested:
                print("[재시작] 이미 실행 중인 SnapPlayer를 종료하고 최신 코드로 다시 시작합니다...", flush=True)
            else:
                print("[재시작] 기존 서버 응답 지연/관리 토큰 부재로 이전 실행을 직접 종료하고 새로 시작합니다...", flush=True)
                _write_restart_sentinel(state_root, old_launcher_pid)
                _terminate_pid_tree(old_server_pid)
            return _wait_for_restart_owner(
                host=host,
                port=port,
                old_server_pid=old_server_pid,
                old_launcher_pid=old_launcher_pid,
                owner_lock=owner_lock,
                state_root=state_root,
                grace_sec=5.0 if requested else 1.5,
            )
        print("[안내] SnapPlayer가 이미 실행 중입니다. 기존 대시보드를 엽니다.", flush=True)
        open_dashboard_url(f"http://{host}:{port}")
        return 0

    # 기존 소유 콘솔이 잠금을 먼저 잡았으나 아직 포트를 바인딩하기 전인 경우
    if restart:
        owner = _read_owner_manifest(owner_path)
        if owner and owner.get("launcher_pid") and owner.get("launcher_pid") != os.getpid():
            print("[재시작] 시작 대기 중인 이전 콘솔을 정리하고 현재 창에서 새로 시작합니다...", flush=True)
            _write_restart_sentinel(state_root, owner.get("launcher_pid"))
            _terminate_pid_tree(owner.get("server_pid"))
            _terminate_old_launcher_console(owner.get("launcher_pid"))

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if owner_lock.acquire():
            mode, port = resolve_server_port(
                "snapplayer", host=host, preferred_port=preferred_port,
            )
            if mode == "already_running":
                if restart:
                    health = probe_app_health(port, host=host, timeout=0.35)
                    owner_lock.release()
                    _terminate_pid_tree((health or {}).get("pid"))
                    time.sleep(0.2)
                    continue
                print("[안내] 기존 콘솔에서 SnapPlayer가 시작되었습니다. 대시보드를 엽니다.", flush=True)
                open_dashboard_url(f"http://{host}:{port}")
                owner_lock.release()
                return 0
            return _run_owned_server(host, port, owner_lock)
        current = probe_app_health(port, host=host, timeout=0.15)
        if current and not restart:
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
