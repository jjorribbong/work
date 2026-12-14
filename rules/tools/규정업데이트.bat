@echo off
cd /d "%~dp0"
rem Python: py launcher first, then python (Microsoft Store alias is skipped)
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (python -c "import sys" >nul 2>nul && set "PY=python")
if not defined PY (
  echo Python not found. Install Python 3 from https://www.python.org/downloads/ and check "Add python.exe to PATH".
  pause
  exit /b 1
)
%PY% update_gui.py
if errorlevel 1 pause
