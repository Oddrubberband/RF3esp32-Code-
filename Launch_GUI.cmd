@echo off
setlocal
cd /d "%~dp0field-desktop"
if exist "dist\RF3Desktop\RF3Desktop.exe" (
    start "" "dist\RF3Desktop\RF3Desktop.exe" --backend serial %*
    exit /b 0
)
python "host_gui\run_gui.py" --backend serial %*
exit /b %errorlevel%
