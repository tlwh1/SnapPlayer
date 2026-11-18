"""Windows 소유자 프로세스 수명에 네이티브 하위 프로세스 트리를 묶어 관리합니다."""

from __future__ import annotations

import atexit
import ctypes
import os
import subprocess
import sys
import threading
from ctypes import wintypes


_JOB_HANDLE = None
_JOB_LOCK = threading.Lock()


def close_process_job() -> None:
    """Job Object 핸들을 닫아 소속된 모든 잔여 하위 프로세스를 일괄 종료합니다."""
    global _JOB_HANDLE
    with _JOB_LOCK:
        job, _JOB_HANDLE = _JOB_HANDLE, None
    if job is not None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        kernel.CloseHandle(job)


def _assign_handle_to_process_job(process_handle: int) -> None:
    if sys.platform != "win32":
        return

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("ProcessUserTimeLimit", ctypes.c_longlong),
            ("JobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL

    global _JOB_HANDLE
    with _JOB_LOCK:
        if _JOB_HANDLE is None:
            job = kernel.CreateJobObjectW(None, None)
            if not job:
                raise ctypes.WinError(ctypes.get_last_error())
            limits = ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                error = ctypes.get_last_error()
                kernel.CloseHandle(job)
                raise ctypes.WinError(error)
            _JOB_HANDLE = job
            atexit.register(close_process_job)
        if not kernel.AssignProcessToJobObject(_JOB_HANDLE, wintypes.HANDLE(process_handle)):
            raise ctypes.WinError(ctypes.get_last_error())


def assign_to_process_job(proc: subprocess.Popen) -> None:
    """콘솔이 강제 종료되어 Python 정리를 건너뛰더라도 소유 워커를 함께 종료하도록 등록합니다."""
    if sys.platform == "win32":
        _assign_handle_to_process_job(int(proc._handle))


class WindowsOwnedProcess:
    """일시 중지(Suspended) 상태로 생성되어 소유자 Job에 할당된 뒤 재개되는 프로세스 래퍼."""

    def __init__(self, handle: int, pid: int, args: list[str]) -> None:
        self._handle = handle
        self.pid = pid
        self.args = args

    def poll(self):
        import _winapi
        if _winapi.WaitForSingleObject(self._handle, 0) == 0:
            return _winapi.GetExitCodeProcess(self._handle)
        return None

    def wait(self, timeout=None):
        import _winapi
        milliseconds = _winapi.INFINITE if timeout is None else max(0, int(timeout * 1000))
        if _winapi.WaitForSingleObject(self._handle, milliseconds) == _winapi.WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(self.args, timeout)
        return _winapi.GetExitCodeProcess(self._handle)

    def terminate(self) -> None:
        import _winapi
        _winapi.TerminateProcess(self._handle, 1)

    def close(self) -> None:
        import _winapi
        if self._handle is not None:
            _winapi.CloseHandle(self._handle)
            self._handle = None


def start_owned_process(args: list[str], *, cwd=None, env=None):
    """시작 단계에서 생성되는 자식 프로세스까지 포함해 전체 서버 트리를 소유합니다."""
    if sys.platform != "win32":
        return subprocess.Popen(args, cwd=cwd, env=env)

    import _winapi
    import msvcrt
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESTDHANDLES
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetConsoleWindow.argtypes = []
    kernel.GetConsoleWindow.restype = wintypes.HWND
    creation_flags = 0x00000004  # CREATE_SUSPENDED
    if not kernel.GetConsoleWindow():
        creation_flags |= subprocess.CREATE_NO_WINDOW
    inherited = []
    null_files = []
    try:
        for field, std_id, mode in (
            ("hStdInput", _winapi.STD_INPUT_HANDLE, "rb"),
            ("hStdOutput", _winapi.STD_OUTPUT_HANDLE, "wb"),
            ("hStdError", _winapi.STD_ERROR_HANDLE, "wb"),
        ):
            handle = _winapi.GetStdHandle(std_id)
            if handle in (None, 0, -1):
                null_file = open(os.devnull, mode)
                null_files.append(null_file)
                handle = msvcrt.get_osfhandle(null_file.fileno())
            current = _winapi.GetCurrentProcess()
            duplicate = _winapi.DuplicateHandle(current, handle, current, 0, True, _winapi.DUPLICATE_SAME_ACCESS)
            inherited.append(duplicate)
            setattr(startup, field, duplicate)
        startup.lpAttributeList = {"handle_list": inherited}
        process_handle, thread_handle, pid, _ = _winapi.CreateProcess(
            None, subprocess.list2cmdline(args), None, None, True,
            creation_flags,
            env, str(cwd) if cwd is not None else None, startup,
        )
    finally:
        for handle in inherited:
            _winapi.CloseHandle(handle)
        for null_file in null_files:
            null_file.close()
    try:
        _assign_handle_to_process_job(process_handle)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel.ResumeThread.restype = wintypes.DWORD
        if kernel.ResumeThread(thread_handle) == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
    except BaseException:
        _winapi.TerminateProcess(process_handle, 1)
        _winapi.WaitForSingleObject(process_handle, 5000)
        _winapi.CloseHandle(process_handle)
        raise
    finally:
        _winapi.CloseHandle(thread_handle)
    return WindowsOwnedProcess(process_handle, pid, args)
