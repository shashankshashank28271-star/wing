@echo off
title WING - JARVIS AI Assistant
set "WING_HOME=C:\Users\ASUS\OneDrive\Desktop\wing"
cd /d "%WING_HOME%"
color 0b
echo ========================================================
echo                 WING - JARVIS CO-PILOT
echo                 Operator: Sir Shashank
echo ========================================================
echo.
echo [1/2] Initializing Core Server on 0.0.0.0:8000 (Phone and Remote Access)...
start /b "" "%WING_HOME%\.venv\Scripts\python.exe" -m uvicorn main:app --host 0.0.0.0 --port 8000
timeout /t 2 /nobreak >nul
echo [2/2] Launching WING Neural Voice Butler...
echo.
"%WING_HOME%\.venv\Scripts\python.exe" "%WING_HOME%\headless_wing.py"
pause
