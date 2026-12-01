"""Regression: a forced owner exit must not leave a VRAM-holding worker."""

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
