@echo off
setlocal
"%USERPROFILE%\.platformio\penv\Scripts\python.exe" "%~dp0build_boards.py" --build --board custom
exit /b %errorlevel%
