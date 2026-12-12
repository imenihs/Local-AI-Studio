@echo off
setlocal
cd /d "%~dp0"
set "GUARD=%~dp0..\..\localai-supervisor"
if not exist "%GUARD%" mkdir "%GUARD%"
if exist "%GUARD%\release_guard.py" (
  echo Existing independent release guard kept unchanged.
) else (
  copy "%~dp0..\release_guard.py" "%GUARD%\release_guard.py" >nul
  if errorlevel 1 exit /b 1
  echo Release guard installed in %GUARD%
)
