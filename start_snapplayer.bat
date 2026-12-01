@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    if exist "%~dp0install_snapplayer.bat" (
        echo [SnapPlayer] First run detected. Running automatic environment setup...
        call "%~dp0install_snapplayer.bat" --no-pause
        if errorlevel 1 (
            echo.
            echo [ERROR] Automatic setup failed. Please run install_snapplayer.bat directly.
            pause
            exit /b 1
        )
    ) else (
        echo [ERROR] .venv\Scripts\python.exe was not found.
        echo Run install_snapplayer.bat first.
        echo.
        pause
        exit /b 1
    )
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
