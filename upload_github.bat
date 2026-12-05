@echo off
setlocal DisableDelayedExpansion

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0upload_github.ps1"
set "UPLOAD_EXIT_CODE=%ERRORLEVEL%"

echo.
pause
exit /b %UPLOAD_EXIT_CODE%
