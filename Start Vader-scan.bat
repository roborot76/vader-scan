@echo off
REM Starts Vader-scan with the PCAN. Keep this window open - closing it stops the program.
title Vader-scan
cd /d "%~dp0"
python vader_scan.py
echo.
echo Vader-scan stopped. If there is an error above, send it to Claude.
pause
