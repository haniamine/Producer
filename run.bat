@echo off
rem TTS Studio launcher. First run creates the GUI venv (Python 3.12) and installs PySide6 + uv.
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo Creating the GUI environment with Python 3.12...
    py -3.12 -m venv .venv
    if errorlevel 1 (
        echo.
        echo Python 3.12 was not found. Install it from https://www.python.org/downloads/ ^(3.12.x, 64-bit^)
        echo and run this file again. Python 3.13/3.14 are not used because most ML libraries lag behind.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Failed to install the GUI requirements. See the messages above.
        pause
        exit /b 1
    )
)

rem pythonw = no console window. Use "run.bat --console" to see logs in a console.
if /i "%~1"=="--console" (
    ".venv\Scripts\python.exe" -m app
) else (
    start "" ".venv\Scripts\pythonw.exe" -m app %*
)
endlocal
