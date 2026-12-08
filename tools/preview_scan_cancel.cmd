@echo off
rem Synthetic source acceptance: real scan cancellation in a fresh temporary profile.
call "%~dp0preview_ui.cmd" --scenario scan-cancel %*
exit /b %ERRORLEVEL%
