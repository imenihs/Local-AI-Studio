@echo off
rem Opens the local recovery menu for the protected administrator:
rem reset the password, choose another administrator, or register one.
rem Works without the Web UI and without knowing any command.
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0local-ai-studio"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] local-ai-studio\.venv was not found. Run the setup first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m studio.user_auth admin-recovery
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
