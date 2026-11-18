@echo off
setlocal
title SnapPlayer - Server Console
cd /d "%~dp0"

echo ========================================================
echo               SnapPlayer (Auto Unique Port)
echo ========================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment .venv was not found.
    echo Please run uv venv and install dependencies first.
    echo.
    pause
    exit /b 1
)

echo [INFO] Starting SnapPlayer Server...
echo [INFO] Press Ctrl+C or close this window to stop.
echo [INFO] Run again to open the dashboard. Use --restart to apply updates.
echo.

".venv\Scripts\python.exe" -u console_launcher.py %*

if errorlevel 1 (
    echo.
    echo [ERROR] SnapPlayer exited with an error.
    pause
    exit /b 1
)

endlocal
exit /b 0
