@echo off
setlocal enabledelayedexpansion
title Fog Mode - Connecting Train Monitor
cd /d "%~dp0"

echo ========================================================
echo   Fog Mode - Connecting Train Monitor (Auto-Start)
echo ========================================================

if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo Created .env from .env.example. Edit .env anytime to add API/Twilio keys.
    )
)

set "PY_CMD="
where py >nul 2>&1 && set "PY_CMD=py -3"
if "%PY_CMD%"=="" (
    where python >nul 2>&1 && set "PY_CMD=python"
)
if "%PY_CMD%"=="" (
    echo ERROR: Python 3.11+ was not found on your PATH.
    echo Please install Python from https://www.python.org/downloads/ and check "Add python.exe to PATH".
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv ...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo ERROR: Could not create virtual environment.
        pause
        exit /b 1
    )
)

echo Checking required packages...
".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r backend\requirements.txt
if errorlevel 1 (
    echo ERROR: Package installation failed. Check your internet connection.
    pause
    exit /b 1
)

set "PORT=8000"
for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
    if /i "%%A"=="PORT" set "PORT=%%B"
)

echo.
echo Starting Fog Mode on http://127.0.0.1:%PORT% ...
echo Opening your browser automatically. Keep this window open while watching trips.
echo Press Ctrl+C to stop.
echo.

start "" cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:%PORT%/?v=latest"
".venv\Scripts\python.exe" -m uvicorn local_server:app --app-dir backend --host 127.0.0.1 --port %PORT%
pause
