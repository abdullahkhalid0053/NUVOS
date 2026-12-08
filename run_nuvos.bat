@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"

if not exist ".venv\Scripts\pythonw.exe" (
    echo [NUVOS] Virtual environment not found. Running uv sync...
    uv sync --python 3.12
    if errorlevel 1 (
        echo [NUVOS] Failed to create .venv. Please ensure uv is installed.
        pause
        exit /b 1
    )
)

if not exist ".env" (
    if exist ".env.example" (
        copy /Y ".env.example" ".env" >nul
    )
)

start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0main.py" %*
