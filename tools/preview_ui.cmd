@echo off
rem Isolated UI acceptance: temporary synthetic data, offline tasks only.
setlocal
cd /d "%~dp0.."
set "PYTHONHOME="
set "__PYVENV_LAUNCHER__="
set "PYTHONIOENCODING=utf-8"
if not exist ".venv\Scripts\python.exe" (
    echo ERROR: The existing project .venv is required.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "tools\preview_ui.py" %*
if errorlevel 1 pause
exit /b %ERRORLEVEL%
