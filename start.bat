@echo off
cd /d "%~dp0"

set "VENV_PYW=%~dp0.venv\Scripts\pythonw.exe"
set "VENV_PY=%~dp0.venv\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo [Error] Virtual environment not found: %VENV_PY%
    pause
    exit /b 1
)

set "PLAYWRIGHT_BROWSERS_PATH=0"

if /i "%~1"=="--console" (
    "%VENV_PY%" "%~dp0main.py"
    if errorlevel 1 pause
    exit /b 0
)

start "" "%VENV_PYW%" "%~dp0main.py"
