@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0boards\custom-pcb-sense\Flash_Manual.ps1" -Board custom %*
exit /b %errorlevel%
