@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
cd /d "%~dp0"

set "NO_PAUSE=0"
if /I "%~1"=="--no-pause" set "NO_PAUSE=1"

echo ============================================================
echo   SnapPlayer - Environment Setup
echo ============================================================

set "UV_EXE="
for /f "delims=" %%I in ('where uv 2^>nul') do if not defined UV_EXE set "UV_EXE=%%I"
if not defined UV_EXE if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_EXE=%USERPROFILE%\.local\bin\uv.exe"
if not defined UV_EXE if exist "%LOCALAPPDATA%\uv\uv.exe" set "UV_EXE=%LOCALAPPDATA%\uv\uv.exe"

set "HAS_NVIDIA=0"
where nvidia-smi >nul 2>&1
if not errorlevel 1 (
    nvidia-smi >nul 2>&1 && set "HAS_NVIDIA=1"
)

if exist ".venv\.snapplayer_installed" del /f /q ".venv\.snapplayer_installed" >nul 2>&1

if defined UV_EXE (
    echo [1/4] Using uv: "!UV_EXE!"
    if not exist ".venv\Scripts\python.exe" (
        echo [2/4] Creating Python 3.12 virtual environment...
        "!UV_EXE!" venv --python 3.12 .venv
        if errorlevel 1 goto :fail
    ) else (
        echo [2/4] Existing .venv found.
    )

    echo [3/4] Installing PyTorch and SnapPlayer dependencies...
    if "!HAS_NVIDIA!"=="1" (
        echo       NVIDIA GPU detected -^> Installing CUDA 12.4 PyTorch...
        "!UV_EXE!" pip install --python ".venv\Scripts\python.exe" torch torchaudio --index-url https://download.pytorch.org/whl/cu124
        if errorlevel 1 goto :fail
    ) else (
        echo       No NVIDIA GPU detected -^> Installing CPU PyTorch...
        "!UV_EXE!" pip install --python ".venv\Scripts\python.exe" torch torchaudio
        if errorlevel 1 goto :fail
    )
    "!UV_EXE!" pip install --python ".venv\Scripts\python.exe" -e .
    if errorlevel 1 goto :fail
) else (
    echo [1/4] uv unavailable, checking Python 3.11/3.12 launcher...
    set "PY_CMD="
    py -3.12 -V >nul 2>&1 && set "PY_CMD=py -3.12"
    if not defined PY_CMD py -3.11 -V >nul 2>&1 && set "PY_CMD=py -3.11"
    if not defined PY_CMD (
        python -c "import sys; raise SystemExit(0 if (3,11) <= sys.version_info[:2] <= (3,12) else 1)" >nul 2>&1 && set "PY_CMD=python"
    )
    if not defined PY_CMD (
        echo [ERROR] Python 3.11 or 3.12 is required. Install Python 3.12 or uv and retry.
        goto :fail
    )
    if not exist ".venv\Scripts\python.exe" (
        echo [2/4] Creating virtual environment via !PY_CMD!...
        !PY_CMD! -m venv .venv
        if errorlevel 1 goto :fail
    ) else (
        echo [2/4] Existing .venv found.
    )
    echo [3/4] Installing PyTorch and SnapPlayer dependencies...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    if errorlevel 1 goto :fail
    if "!HAS_NVIDIA!"=="1" (
        echo       NVIDIA GPU detected -^> Installing CUDA 12.4 PyTorch...
        ".venv\Scripts\python.exe" -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu124
    ) else (
        echo       No NVIDIA GPU detected -^> Installing CPU PyTorch...
        ".venv\Scripts\python.exe" -m pip install torch torchaudio
    )
    if errorlevel 1 goto :fail
    ".venv\Scripts\python.exe" -m pip install -e .
    if errorlevel 1 goto :fail
)

echo [4/4] Checking FFmpeg and yt-dlp binaries...
".venv\Scripts\python.exe" scripts\setup_runtime.py
if errorlevel 1 goto :fail

echo ok>".venv\.snapplayer_installed"

echo.
echo [OK] SnapPlayer setup complete.
if "%NO_PAUSE%"=="0" pause
endlocal
exit /b 0

:fail
if exist ".venv\.snapplayer_installed" del /f /q ".venv\.snapplayer_installed" >nul 2>&1
echo.
echo [ERROR] SnapPlayer setup failed. Check network connection and retry.
if "%NO_PAUSE%"=="0" pause
endlocal
exit /b 1
