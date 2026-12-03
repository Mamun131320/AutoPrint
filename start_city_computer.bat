@echo off
title Auto Print - Wi-Fi Print Queue Server
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
    set "PY_CMD=.venv\Scripts\pythonw.exe"
) else (
    set "PY_CMD=pythonw"
)

echo Starting Auto Print Wi-Fi Print Queue...
echo.

start "" "%PY_CMD%" app.py
