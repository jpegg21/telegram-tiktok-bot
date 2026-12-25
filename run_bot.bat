@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"
set "VENV_OK=0"
if exist "%VENV_PY%" (
    "%VENV_PY%" -c "import sys" >nul 2>&1
    if not errorlevel 1 set "VENV_OK=1"
)

if "%VENV_OK%"=="0" (
    if exist ".venv" (
        echo [!] Existing .venv is broken or points to a missing Python. Rebuilding...
        rmdir /s /q ".venv"
    )
    set "BASE_PY="
    python --version >nul 2>&1
    if not errorlevel 1 (
        set "BASE_PY=python"
    ) else (
        py -3 --version >nul 2>&1
        if not errorlevel 1 set "BASE_PY=py -3"
    )
    if not defined BASE_PY (
        echo [ERROR] Python not found. Install Python 3.11+ and try again.
        pause
        exit /b 1
    )
    echo [1/2] Creating virtual environment .venv...
    %BASE_PY% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment .venv.
        pause
        exit /b 1
    )
    echo [2/2] Installing dependencies...
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies from requirements.txt.
        pause
        exit /b 1
    )
) else (
    "%VENV_PY%" -c "import aiogram, yt_dlp, dotenv, curl_cffi" >nul 2>&1
    if errorlevel 1 (
        echo [!] Installing missing dependencies...
        "%VENV_PY%" -m pip install -r requirements.txt
        if errorlevel 1 (
            echo [ERROR] Failed to install dependencies from requirements.txt.
            pause
            exit /b 1
        )
    )
)

if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo [!] Created .env from .env.example.
        echo [!] Open .env, paste your TELEGRAM_BOT_TOKEN, and run run_bot.bat again.
    ) else (
        echo [ERROR] Missing .env and .env.example.
    )
    pause
    exit /b 1
)

"%VENV_PY%" bot.py
if errorlevel 1 (
    echo.
    echo [!] Bot exited with an error. Check the message above.
    pause
)
