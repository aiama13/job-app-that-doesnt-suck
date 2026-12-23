@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\ready (
  echo First run: setting up. This takes a few minutes.
  if not exist .venv\Scripts\python.exe python -m venv .venv || goto fail
  .venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt || goto fail
  echo ok> .venv\ready
)
.venv\Scripts\python -m app run || goto problem
exit /b 0
:fail
echo Setup failed. Check that Python is installed and you are online.
:problem
pause
exit /b 1
