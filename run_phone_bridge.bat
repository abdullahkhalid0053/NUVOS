@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"

if not exist ".venv\Scripts\python.exe" (
    echo [NUVOS] Virtual environment not found. Running uv sync...
    uv sync --python 3.12
    if errorlevel 1 (
        echo [NUVOS] Failed to create .venv. Please ensure uv is installed.
        pause
        exit /b 1
    )
)

echo [NUVOS] Starting Twilio + Gemini Live Phone Bridge...
".venv\Scripts\python.exe" -m server.twilio_bridge %*
if errorlevel 1 (
    echo [NUVOS] Phone bridge exited with error code %errorlevel%.
    pause
)
