@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0boards\devboard-ebyte\Flash_Manual.ps1" -Board devboard %*
exit /b %errorlevel%
