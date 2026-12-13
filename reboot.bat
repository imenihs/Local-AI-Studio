@echo off
rem Restarts Local AI Studio: stop, wait for ports to release, then start.
setlocal
call "%~dp0stop.bat" --no-pause
if errorlevel 1 (
  echo [ERROR] Stop failed. Not starting.
  pause
  exit /b 1
)
timeout /t 2 /nobreak >nul
rem Foreground so startup completion/failure is visible in this window.
call "%~dp0start.bat" --foreground
exit /b %ERRORLEVEL%
