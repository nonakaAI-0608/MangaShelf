@echo off
cd /d "%~dp0"
where pyw >nul 2>nul
if not errorlevel 1 (
    start "" pyw -3 launcher.py
    exit /b 0
)
where pythonw >nul 2>nul
if not errorlevel 1 (
    start "" pythonw launcher.py
    exit /b 0
)
echo Python 3.10 or newer is required: https://www.python.org/downloads/windows/
pause
