@echo off
cd /d "%~dp0"
python -B editor.py %*
if errorlevel 1 pause
