@echo off
cd /d "%~dp0"
python run.py --restart --no-browser %*
pause
