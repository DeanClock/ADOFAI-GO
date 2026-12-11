@echo off
setlocal
"%~dp0..\.venv\Scripts\python.exe" "%~dp0preview_combo_popup.py" %*
exit /b %ERRORLEVEL%
