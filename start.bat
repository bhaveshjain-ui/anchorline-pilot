@echo off
REM Anchorline Pilot: start scheduler + dashboard (http://localhost:8000). Stop with Ctrl+C.
cd /d "%~dp0"
title Anchorline Pilot (paper trading) - press Ctrl+C to stop
.venv\Scripts\python.exe scripts\run_live.py
pause
