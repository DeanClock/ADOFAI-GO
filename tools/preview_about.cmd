@echo off
setlocal
call "%~dp0preview_ui.cmd" --page settings --tab about %*
exit /b %ERRORLEVEL%
