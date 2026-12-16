@echo off
rem First-time setup: Python environment, Ollama, models (safe to run again).
rem Options are passed to local-ai-studio\tools\setup.ps1, e.g. setup.bat -Python C:\Python313\python.exe
rem --no-pause (for scripted runs) is consumed here, not forwarded to setup.ps1.
setlocal
set "NO_PAUSE="
set "SETUP_ARGS="
:parse
if "%~1"=="" goto :parsed
if /i "%~1"=="--no-pause" (set "NO_PAUSE=1") else (set "SETUP_ARGS=%SETUP_ARGS% %1")
shift
goto :parse
:parsed
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\setup.ps1" %SETUP_ARGS%
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" echo [ERROR] Setup did not finish. See the messages above.
if not defined NO_PAUSE pause
exit /b %RESULT%
