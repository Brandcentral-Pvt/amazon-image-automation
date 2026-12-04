@echo off
REM Gemini image automation. Arguments and the Python exit code are preserved.
setlocal
set "APP_ROOT=%~dp0"
set "APP_PY=%APP_ROOT%.venv\Scripts\python.exe"
if not exist "%APP_PY%" (
    echo ERROR: Create .venv and install requirements.txt first.
    exit /b 2
)
cd /d "%APP_ROOT%"
"%APP_PY%" "%APP_ROOT%run.py" generate %*
set "APP_RESULT=%ERRORLEVEL%"
exit /b %APP_RESULT%
