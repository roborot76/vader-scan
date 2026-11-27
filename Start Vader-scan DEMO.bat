@echo off
REM Starts Vader-scan with the pretend van (no PCAN needed).
title Vader-scan DEMO
cd /d "%~dp0"
python vader_scan.py --demo
echo.
echo Vader-scan stopped. If there is an error above, send it to Claude.
pause
