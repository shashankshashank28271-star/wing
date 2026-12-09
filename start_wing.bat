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
echo Starting WING voice assistant and embedded Phone Bridge...
echo.
"%WING_HOME%\.venv\Scripts\python.exe" "%WING_HOME%\headless_wing.py"
pause
