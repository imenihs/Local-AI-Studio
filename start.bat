@echo off
rem Starts Local AI Studio (gateway + Ollama + app) without leaving windows open.
rem Double-clicking relaunches this script hidden; on failure the log folder
rem (runtime\logs) is opened instead. Pass --foreground to run in this window.
setlocal
if /i "%~1"=="--foreground" goto :run
if /i "%~1"=="--hidden-run" goto :run
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -ArgumentList '--hidden-run' -WindowStyle Hidden"
exit /b %ERRORLEVEL%

:run
if /i "%~1"=="--hidden-run" set "LOCALAI_HIDDEN_LAUNCH=1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\start-mcp-gateway.ps1"
if errorlevel 1 (
  echo [ERROR] Could not start the Web and MCP gateway. Check runtime\mcp-gateway\logs.
  if defined LOCALAI_HIDDEN_LAUNCH (
    if exist "%~dp0runtime\mcp-gateway\logs" start "" explorer.exe "%~dp0runtime\mcp-gateway\logs"
  ) else (
    pause
  )
  exit /b 1
)
call "%~dp0local-ai-studio\start.bat"
exit /b %ERRORLEVEL%
