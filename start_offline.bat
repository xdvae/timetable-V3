@echo off
REM UniSchedule offline: double-click this file (Windows).
REM First run creates its own Python environment (.venv-offline), installs
REM everything, builds the website, then opens http://127.0.0.1:5050
cd /d "%~dp0"
set VENV=.venv-offline
if exist "%VENV%\Scripts\python.exe" goto check

echo Creating Python environment...
REM OR-Tools needs Python 3.10-3.13; prefer 3.12 via the py launcher.
for %%V in (3.12 3.13 3.11 3.10) do (
    py -%%V -c "import sys" >nul 2>&1 && (py -%%V -m venv %VENV% && goto check)
)
python -m venv %VENV% || (echo Install Python 3.12 from https://www.python.org/downloads/ & pause & exit /b 1)

:check
"%VENV%\Scripts\python.exe" -c "import flask, ortools, dotenv" >nul 2>&1 && goto run
echo Installing requirements, first run only...
"%VENV%\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo Could not install the requirements. OR-Tools needs Python 3.10 to 3.13.
    echo Install Python 3.12 from https://www.python.org/downloads/ then delete the %VENV% folder and run this again.
    pause
    exit /b 1
)

:run
"%VENV%\Scripts\python.exe" run_local.py
pause
