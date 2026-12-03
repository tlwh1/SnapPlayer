@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
cd /d "%~dp0"

set "NEED_SETUP=0"
if not exist ".venv\Scripts\python.exe" (
    set "NEED_SETUP=1"
) else if not exist ".venv\.snapplayer_installed" (
    ".venv\Scripts\python.exe" -c "import desktop_app, fastapi, webview" >nul 2>&1
    if errorlevel 1 (
        set "NEED_SETUP=1"
    ) else (
        ".venv\Scripts\python.exe" "scripts\setup_runtime.py" --check >nul 2>&1
        if errorlevel 1 (
            set "NEED_SETUP=1"
        ) else (
            echo ok>".venv\.snapplayer_installed"
        )
    )
)

if "%NEED_SETUP%"=="1" (
    if exist "%~dp0install_snapplayer.bat" (
        echo [SnapPlayer] First run or incomplete setup detected. Running environment setup...
        call "%~dp0install_snapplayer.bat" --no-pause
        if errorlevel 1 (
            echo.
            echo [ERROR] Automatic setup failed. Please run install_snapplayer.bat directly.
            pause
            exit /b 1
        )
    ) else (
        echo [ERROR] SnapPlayer environment is missing or incomplete.
        echo Run install_snapplayer.bat first.
        echo.
        pause
        exit /b 1
    )
)

if /I not "%~1"=="--console" goto launch_desktop
title SnapPlayer - Server Console
shift
set "CONSOLE_RESTART_FLAG=--restart"
set "CONSOLE_EXTRA_ARGS="
:collect_console_args
if "%~1"=="" goto run_console_launcher
if /I "%~1"=="--console" (
    shift
    goto collect_console_args
)
if /I "%~1"=="--no-restart" (
    set "CONSOLE_RESTART_FLAG="
    set "CONSOLE_EXTRA_ARGS=%CONSOLE_EXTRA_ARGS% --no-restart"
    shift
    goto collect_console_args
)
set "CONSOLE_EXTRA_ARGS=%CONSOLE_EXTRA_ARGS% %1"
shift
goto collect_console_args
:run_console_launcher
".venv\Scripts\python.exe" -u console_launcher.py %CONSOLE_RESTART_FLAG%%CONSOLE_EXTRA_ARGS%
if errorlevel 1 (
    echo.
    echo [ERROR] SnapPlayer exited with an error.
    pause
    exit /b 1
)
endlocal
exit /b 0

:launch_desktop
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" desktop_app.py --refresh %*
) else (
    start "" ".venv\Scripts\python.exe" desktop_app.py --refresh %*
)

endlocal
exit /b 0
