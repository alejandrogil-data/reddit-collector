@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Install it from https://www.python.org/downloads/windows/
  echo and tick "Add python.exe to PATH" during the installation. Then run this file again.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating the Python environment ^(first run only^)...
  python -m venv .venv
)

".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt

echo.
echo Starting the collector. Press Ctrl+C to stop; run again later to continue.
echo.
".venv\Scripts\python.exe" reddit_collector.py

echo.
pause
