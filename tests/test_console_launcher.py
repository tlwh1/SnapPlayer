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


