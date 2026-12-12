@echo off
rem First-time setup: Python environment, Ollama, models (safe to run again).
rem Options are passed to local-ai-studio\tools\setup.ps1, e.g. setup.bat -Python C:\Python313\python.exe
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\setup.ps1" %*
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" echo [ERROR] Setup did not finish. See the messages above.
pause
exit /b %RESULT%
