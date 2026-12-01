@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PY_BIN="
if exist ".venv\Scripts\python.exe" (
    set "PY_BIN=.venv\Scripts\python.exe"
) else if exist "D:\SnapPlayer\.venv\Scripts\python.exe" (
    set "PY_BIN=D:\SnapPlayer\.venv\Scripts\python.exe"
) else (
    where py >nul 2>&1
    if not errorlevel 1 (
        set "PY_BIN=py -3.12"
    ) else (
        set "PY_BIN=python"
    )
)

echo [SnapPlayer Dev] Starting Developer Control Center on http://127.0.0.1:4988/ ...
%PY_BIN% "%~dp0scripts\dev_dashboard.py" %*
