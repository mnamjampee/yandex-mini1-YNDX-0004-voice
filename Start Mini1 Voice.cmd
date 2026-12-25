@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" goto run

echo Preparing Mini1 Voice Kit...
where py >nul 2>&1
if not errorlevel 1 (set "PY=py -3") else (set "PY=python")
%PY% -m venv ".venv"
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install -e "."
if errorlevel 1 goto fail

:run
start "" ".venv\Scripts\pythonw.exe" -m mini1voice.gui
exit /b 0

:fail
echo.
echo Could not start Mini1 Voice Kit. Install Python 3.10 or newer and check Docker Desktop.
pause
exit /b 1

