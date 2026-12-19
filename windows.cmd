@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONPATH=%~dp0src"
py -3 -m maxwell_lab.cli %*
exit /b %errorlevel%
