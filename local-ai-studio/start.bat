@echo off
rem Starts Local AI Studio on 127.0.0.1:8765.
rem - Uses the project venv (.venv) and the project-local Ollama (..\ollama\bin, models in ..\ollama\models).
rem - Run ..\setup.bat once first to create both.
setlocal
if "%~1"=="" goto :args_ok
echo [ERROR] local-ai-studio\start.bat takes no options. Use ..\start.bat --foreground.
exit /b 2
:args_ok
cd /d "%~dp0"

set "OLLAMA_DIR=%~dp0..\ollama"
set "OLLAMA_MODELS=%OLLAMA_DIR%\models"
set "OLLAMA_HOST=127.0.0.1:11434"
set "MCP_KEY_FILE=%~dp0..\runtime\mcp-gateway\studio-upstream-key.txt"
if exist "%MCP_KEY_FILE%" set /p "LOCALAI_MCP_API_KEY="<"%MCP_KEY_FILE%"
set "PYTHONDONTWRITEBYTECODE=1"
rem Optional per-PC settings (not in git), e.g. set "LOCALAI_ENABLE_UNSANDBOXED_TESTS=1".
if exist "%~dp0start.local.bat" call "%~dp0start.local.bat"

rem --max-time: a hung Studio accepts the connection but never answers; without
rem a limit this check waits forever and hidden start.bat processes pile up.
curl.exe --silent --fail --max-time 5 --output nul http://127.0.0.1:8765/dev
if not errorlevel 1 (
  echo [OK] Local AI Studio is already running. Web UI: http://127.0.0.1:8765/
  exit /b 0
)

if exist ".venv\Scripts\python.exe" goto :venv_ok
echo [ERROR] .venv not found. Run setup.bat in the project root first. Logs: ..\runtime\logs
goto :fail
:venv_ok
if exist "%OLLAMA_DIR%\bin\ollama.exe" goto :ollama_ok
echo [ERROR] %OLLAMA_DIR%\bin\ollama.exe not found. Run setup.bat in the project root first.
goto :fail
:ollama_ok

rem Starts each Ollama in config.json "ollama_servers" (Qwen has its own q8_0-KV server).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\start-ollama.ps1"
if errorlevel 1 goto :fail

rem uvicorn runs hidden via tools\start-studio.ps1; logs go to ..\runtime\logs.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\start-studio.ps1"
if errorlevel 1 goto :fail
rem start-studio.ps1 already verified http://127.0.0.1:8765/dev responds.
echo [OK] Local AI Studio started. Web UI: http://127.0.0.1:8765/ Logs: ..\runtime\logs
exit /b 0

:fail
rem Hidden/no-pause launch: never open Explorer or wait for a key. The root
rem start.bat reports the failure (with the log location) by notification
rem and runtime\logs\startup.log. Direct launch keeps the window with pause.
if not defined LOCALAI_HIDDEN_LAUNCH if not defined LOCALAI_NO_PAUSE pause
exit /b 1
