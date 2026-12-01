@echo off
setlocal
title Utility Management App
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0utility\run_op.ps1" python -m streamlit run apps\management_app.py
pause
endlocal
