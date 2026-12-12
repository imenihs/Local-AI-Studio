@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\start-mcp-gateway.ps1"
if errorlevel 1 (
  echo [ERROR] Could not start the Web and MCP gateway. Check runtime\mcp-gateway\logs.
  pause
  exit /b 1
)
call "%~dp0local-ai-studio\start.bat"
exit /b %ERRORLEVEL%
