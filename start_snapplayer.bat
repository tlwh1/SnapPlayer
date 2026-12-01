@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv\Scripts\python.exe was not found.
    echo Run "uv venv" and install dependencies first.
    echo.
    pause
    exit /b 1
)

if /I "%~1"=="--console" (
    title SnapPlayer - Server Console
    shift
    ".venv\Scripts\python.exe" -u console_launcher.py --restart %*
    if errorlevel 1 (
        echo.
        echo [ERROR] SnapPlayer exited with an error.
        pause
        exit /b 1
    )
    endlocal
    exit /b 0
)

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" desktop_app.py --refresh %*
) else (
    start "" ".venv\Scripts\python.exe" desktop_app.py --refresh %*
)

endlocal
exit /b 0
