@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo It isn't running.
  exit /b 0
)
.venv\Scripts\python -m app stop
