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
echo Starting WING Desktop HUD and authenticated Phone Bridge...
echo.
if exist "%WING_HOME%\connect_phone_usb.bat" call "%WING_HOME%\connect_phone_usb.bat"
set "HOST=0.0.0.0"
set "PORT=8000"
"%WING_HOME%\.venv\Scripts\python.exe" "%WING_HOME%\main.py"
pause
