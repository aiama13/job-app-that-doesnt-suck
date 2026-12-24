@echo off
setlocal
cd /d "%~dp0"
fc /b requirements.txt .venv\ready >nul 2>&1 && goto start
echo Setting up. This takes a few minutes the first time.
if exist .venv\Scripts\python.exe goto install
set PY=
for %%p in ("python" "py -3") do if not defined PY (
  %%~p -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 && set "PY=%%~p"
)
if not defined PY goto nopython
%PY% -m venv .venv || goto fail
:install
.venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt || goto fail
copy /y requirements.txt .venv\ready >nul
:start
.venv\Scripts\python -m app run || goto problem
exit /b 0
:nopython
echo Python is missing or too old. Get it from https://www.python.org/downloads/
echo Then open this again.
goto problem
:fail
echo Setup failed. Check that you are online, then try again.
:problem
pause
exit /b 1
