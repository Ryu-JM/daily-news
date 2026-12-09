@echo off
rem Daily News server launcher (creates .venv and installs packages on first run)
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto :run

set "PY="
where python >nul 2>nul && python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY where py >nul 2>nul && set "PY=py -3"
if not defined PY goto :nopython

echo [setup] Creating virtual environment...
%PY% -m venv .venv || goto :error
echo [setup] Installing packages...
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || goto :error

:run
if not exist ".env" copy ".env.example" ".env" >nul
echo Server: http://127.0.0.1:8000  (Ctrl+C to stop)
".venv\Scripts\python.exe" -m app.main
goto :eof

:nopython
echo Python 3.11+ was not found. Install it from https://www.python.org/downloads/
pause
goto :eof

:error
echo Setup failed. See the messages above.
pause