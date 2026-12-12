@echo off
setlocal
set "RESULT=0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\start-mcp-gateway.ps1" -Stop
if errorlevel 1 set "RESULT=1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-ai-studio\tools\stop.ps1"
if errorlevel 1 set "RESULT=1"
if /i not "%~1"=="--no-pause" pause
exit /b %RESULT%
