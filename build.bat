@echo off
rem Builds dist\TTS Studio\TTS Studio.exe. Options: --portable  --skip-tests
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating the environment with Python 3.12...
    py -3.12 -m venv .venv || (echo Python 3.12 was not found. & exit /b 1)
)
set "PIP_CACHE_DIR=%~dp0data\cache\pip"
".venv\Scripts\python.exe" -m pip install -q -r requirements-dev.txt || (echo Failed to install build requirements. & exit /b 1)
".venv\Scripts\python.exe" tools\build_exe.py %*
exit /b %errorlevel%
