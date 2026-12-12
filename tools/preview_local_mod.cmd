@echo off
call "%~dp0preview_ui.cmd" --page umm --local-mod
exit /b %ERRORLEVEL%
