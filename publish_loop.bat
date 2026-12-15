@echo off
REM Pushes the dashboard to https://anchorline-pilot-two.vercel.app every 2 minutes (read-only; no orders).
REM Only needed until the trading system is restarted - after that its own "publish" job does this.
cd /d "%~dp0"
title Anchorline - public dashboard copier (safe to close)
.venv\Scripts\python.exe scripts\publish_dashboard.py --loop
