@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
title SnapPlayer - Server Console
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv\Scripts\python.exe was not found.
    echo Run "uv venv" and install dependencies first.
    echo.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -u console_launcher.py --restart %*

if errorlevel 1 (
    echo.
    echo [ERROR] SnapPlayer exited with an error.
    pause
    exit /b 1
)

endlocal
exit /b 0
