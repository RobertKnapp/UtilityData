@echo off
setlocal
title Utility Analysis App
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0utility\run_op.ps1" python -m streamlit run apps\app.py
pause
endlocal
