@echo off
setlocal
set PYTHON_EXE="C:\Users\Robert\AppData\Local\Python\pythoncore-3.14-64\python.exe"
set LOG_FILE="%~dp0logs\nightly_cron.log"
set RUN_OP="%~dp0utility\run_op.ps1"

echo ================================================== >> %LOG_FILE%
echo UtilityBilling Nightly ETL Started: %date% %time% >> %LOG_FILE%
echo ================================================== >> %LOG_FILE%

cd /d "%~dp0"

echo Running sync_meters.py... >> %LOG_FILE%
powershell -NoProfile -ExecutionPolicy Bypass -File %RUN_OP% %PYTHON_EXE% scripts\sync_meters.py >> %LOG_FILE% 2>&1
if %ERRORLEVEL% neq 0 (
    echo [ERROR] sync_meters.py failed with exit code %ERRORLEVEL% >> %LOG_FILE%
)

echo. >> %LOG_FILE%
echo Running main.py... >> %LOG_FILE%
powershell -NoProfile -ExecutionPolicy Bypass -File %RUN_OP% %PYTHON_EXE% scripts\main.py >> %LOG_FILE% 2>&1
if %ERRORLEVEL% neq 0 (
    echo [ERROR] main.py failed with exit code %ERRORLEVEL% >> %LOG_FILE%
)

echo. >> %LOG_FILE%
echo ================================================== >> %LOG_FILE%
echo UtilityBilling Nightly ETL Finished: %date% %time% >> %LOG_FILE%
echo ================================================== >> %LOG_FILE%
endlocal
