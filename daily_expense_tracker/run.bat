@echo off
title Daily Expense Tracker Launcher
color 0A
echo ========================================================
echo   DAILY EXPENSE TRACKER - LAUNCHING SYSTEM...
echo ========================================================
echo.

set "PY_EXE=C:\Users\Shreya k\AppData\Local\Programs\Python\Python314\python.exe"

if exist "%PY_EXE%" (
    set "RUNNER=%PY_EXE%"
) else (
    set "RUNNER=python"
)

echo Using Python runner: %RUNNER%
echo.
echo 1. Installing required packages...
"%RUNNER%" -m pip install -r requirements.txt
echo.
echo 2. Starting Flask Web Application...
echo.
echo Opening http://127.0.0.1:5000 in your browser!
echo.
start http://127.0.0.1:5000
"%RUNNER%" app.py
pause
