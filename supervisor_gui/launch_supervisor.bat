@echo off
REM Read-only PySide6 supervisor launcher (never writes .pyc into repo, never touches .venv).
setlocal
set "HERE=%~dp0"
pushd "%HERE%.." >nul
set "REPO=%CD%"
popd >nul

set "PY=%REPO%\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONIOENCODING=utf-8"

"%PY%" -X utf8 -B -m supervisor_gui %*
exit /b %ERRORLEVEL%
