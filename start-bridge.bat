@echo off
cd /d "%~dp0"
python -m zhongling.bridge %*
pause
