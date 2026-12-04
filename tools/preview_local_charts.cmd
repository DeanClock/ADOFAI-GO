@echo off
setlocal
cd /d "%~dp0.."
call "tools\preview_ui.cmd" --page library --tab local
exit /b %ERRORLEVEL%
