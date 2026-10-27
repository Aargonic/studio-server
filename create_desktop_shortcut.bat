@echo off
rem Double-click once to put a "Studio" icon on your desktop and in the Start menu.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0make_shortcut.ps1" -Folder "%~dp0."
echo.
pause
