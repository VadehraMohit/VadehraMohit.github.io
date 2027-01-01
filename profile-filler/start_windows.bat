@echo off
setlocal
cd /d "%~dp0"

echo ============================================
echo   Profile Filler -- Local Launcher (Windows)
echo ============================================

set "PYTHON_CMD="
where py >nul 2>&1 && set "PYTHON_CMD=py -3"
if "%PYTHON_CMD%"=="" (
  where python >nul 2>&1 && set "PYTHON_CMD=python"
)

if "%PYTHON_CMD%"=="" (
  echo Error: Python 3 was not found on your PATH.
  echo Install Python 3.11+ from https://www.python.org/downloads/ and check "Add python.exe to PATH".
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating local Python virtual environment (.venv)...
  %PYTHON_CMD% -m venv .venv
  if errorlevel 1 (
    echo Failed to create virtual environment.
    pause
    exit /b 1
  )
)

if not exist ".venv\.deps_installed" (
  echo Installing required Python packages...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo Failed to install dependencies. Check your internet connection and retry.
    pause
    exit /b 1
  )
  type nul > ".venv\.deps_installed"
)

echo Launching Profile Filler on http://127.0.0.1:8000 ...
".venv\Scripts\python.exe" run.py
if errorlevel 1 (
  echo Profile Filler exited with an error.
  pause
)
endlocal
