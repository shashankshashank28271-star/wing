@echo off
title WING - Face Recognition Training
cd /d "%~dp0"
color 0a
".\.venv\Scripts\python.exe" train_shashank_face.py
pause
