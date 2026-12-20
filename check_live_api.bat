@echo off
title Fog Mode - Check Live Railway Endpoint
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" tools\find_live_endpoint.py 12004
) else (
    python tools\find_live_endpoint.py 12004
)
echo.
pause
