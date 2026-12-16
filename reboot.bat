@echo off
rem Restarts Local AI Studio: stop, wait for ports to release, then start.
rem --no-pause keeps scripted runs from waiting for a key on failure
rem (propagated to start.bat via LOCALAI_NO_PAUSE).
setlocal
if "%~1"=="" goto :run
if /i not "%~1"=="--no-pause" goto :usage
if not "%~2"=="" goto :usage
set "LOCALAI_NO_PAUSE=1"
:run
call "%~dp0stop.bat" --no-pause
if errorlevel 1 (
  echo [ERROR] Stop failed. Not starting.
  if not defined LOCALAI_NO_PAUSE pause
  exit /b 1
)
timeout /t 2 /nobreak >nul
rem Foreground so startup completion/failure is visible in this window.
call "%~dp0start.bat" --foreground
exit /b %ERRORLEVEL%
:usage
echo [ERROR] Usage: reboot.bat [--no-pause]
exit /b 2
