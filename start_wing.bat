@echo off
for %%I in ("%~dp0.") do set "WING_HOME=%%~fI"
cd /d "%WING_HOME%"
set "HOST=0.0.0.0"
set "PORT=8000"
if exist "%WING_HOME%\.venv\Scripts\pythonw.exe" (
  start "" "%WING_HOME%\.venv\Scripts\pythonw.exe" "%WING_HOME%main.py"
) else (
  "%WING_HOME%\.venv\Scripts\python.exe" "%WING_HOME%main.py"
)
