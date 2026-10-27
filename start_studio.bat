@echo off
rem Double-click this file to open Studio (the front end for the video pipeline).
rem Same as the desktop shortcut, but keeps this console open so you can see what's happening.
cd /d "%~dp0"
title Studio - Server
rem Uses its own .venv if it has one, otherwise the one in ..\ai_video_pipeline
if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
) else if exist "..\ai_video_pipeline\.venv\Scripts\activate.bat" (
    call "..\ai_video_pipeline\.venv\Scripts\activate.bat"
) else (
    echo Couldn't find a .venv folder here or in ..\ai_video_pipeline.
    echo.
)
python studio_app.py
echo.
echo Studio has stopped.
pause
