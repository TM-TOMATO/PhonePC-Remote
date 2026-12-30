@echo off
cd /d "%~dp0"
title PhonePC Remote

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo ========================================================
    echo [ERROR] Python is not installed or not in system PATH.
    echo Please install Python: https://www.python.org
    echo ========================================================
    echo.
    pause
    exit /b 1
)

python -c "import importlib.util as u, sys; sys.exit(any(u.find_spec(m) is None for m in ('aiohttp','qrcode','PIL','cv2','mss','numpy','pyaudiowpatch')))"
if %errorlevel% neq 0 (
    echo [*] Installing dependencies...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo [ERROR] Installing the dependencies failed.
        pause
        exit /b 1
    )
)

python main.py %*
if %errorlevel% neq 0 (
    echo.
    echo [!] PhonePC Remote stopped with an error.
    pause
)
