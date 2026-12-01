@echo off
setlocal
echo =======================================================
echo Starting Daily Data Backfill Process...
echo =======================================================

cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0utility\run_op.ps1" python scripts\backfill_daily.py

echo.
echo =======================================================
echo Backfill process finished.
echo =======================================================
pause
endlocal
