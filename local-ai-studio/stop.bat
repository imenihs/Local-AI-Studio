@echo off
setlocal
if "%~1"=="" goto :run
if /i "%~1"=="--no-pause" if "%~2"=="" goto :run
echo [ERROR] Usage: stop.bat [--no-pause]
exit /b 2
:run
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\stop.ps1"
set "RESULT=%ERRORLEVEL%"
if /i not "%~1"=="--no-pause" pause
exit /b %RESULT%
