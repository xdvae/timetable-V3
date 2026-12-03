@echo off
REM UniSchedule offline: double-click this file (Windows).
REM First run creates a private Python environment, installs everything,
REM builds the website, then opens http://127.0.0.1:5050
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Creating Python environment...
    python -m venv .venv || (echo Python 3.12+ is needed: https://www.python.org/downloads/ & pause & exit /b 1)
)
".venv\Scripts\python.exe" -c "import flask, ortools, dotenv" 2>nul || (
    echo Installing requirements, first run only...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || (pause & exit /b 1)
)
".venv\Scripts\python.exe" run_local.py
pause
