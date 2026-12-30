@echo off
rem Starts Local AI Studio (gateway + Ollama + app) without leaving windows open.
rem Double-clicking relaunches this script hidden. The result (with version)
rem is reported by balloon notification and runtime\logs\startup.log; no
rem folder or window is opened, even on failure. The notification names the
rem log location. Pass --foreground to run in this window.
setlocal
if not "%~2"=="" goto :usage
if "%~1"=="" goto :hidden
if /i "%~1"=="--foreground" goto :run
if /i "%~1"=="--hidden-run" goto :run
goto :usage
:hidden
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -ArgumentList '--hidden-run' -WindowStyle Hidden"
exit /b %ERRORLEVEL%
:usage
echo [ERROR] Usage: start.bat [--foreground]
exit /b 2

:run
if /i "%~1"=="--hidden-run" set "LOCALAI_HIDDEN_LAUNCH=1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\start-mcp-gateway.ps1"
if errorlevel 1 (
  echo [ERROR] Could not start the Web and MCP gateway. Check runtime\mcp-gateway\logs.
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\show_startup_result.ps1" -Status fail -Message "[ERROR] Local AI Studio gateway failed to start. Logs: runtime\mcp-gateway\logs"
  rem Hidden/no-pause runs must not open Explorer or wait for a key:
  rem show_startup_result.ps1 already notified and logged the log location.
  if not defined LOCALAI_HIDDEN_LAUNCH if not defined LOCALAI_NO_PAUSE pause
  exit /b 1
)
rem Already answering before the start means nothing was started here. Say so,
rem and leave the version out: the running one may be older than the files.
set "LOCALAI_WAS_RUNNING="
curl.exe --silent --fail --max-time 5 --output nul http://127.0.0.1:8765/dev
if not errorlevel 1 set "LOCALAI_WAS_RUNNING=1"
call "%~dp0local-ai-studio\start.bat"
if errorlevel 1 (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\show_startup_result.ps1" -Status fail -Message "[ERROR] Local AI Studio failed to start. Logs: runtime\logs"
  exit /b 1
)
if defined LOCALAI_WAS_RUNNING (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\show_startup_result.ps1" -Status running -Message "[OK] Local AI Studio was already running and was not restarted. To apply an update, run reboot.bat."
  exit /b 0
)
rem Startup complete: gateway and app both responded (checked in each script).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\show_startup_result.ps1" -Status ok -Message "[OK] Local AI Studio started. Web UI: http://127.0.0.1:8765/ Logs: runtime\logs"
exit /b 0
