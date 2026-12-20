@echo off
rem ===========================================================================
rem  Organ-on-Chip System - one-click start (Windows)
rem  Double-click this file, or run it from a terminal:   start.cmd [--lan]
rem  It is a .cmd file, so the PowerShell "running scripts is disabled" policy
rem  does not affect it.
rem ===========================================================================
setlocal
cd /d "%~dp0"
title Organ-on-Chip System

set "VENV_PY=backend\.venv\Scripts\python.exe"
if exist "%VENV_PY%" goto run

echo [start] creating the Python environment in backend\.venv ...
for %%V in (3.13 3.12 3.11 3.10) do (
  py -%%V -c "import sys" >nul 2>&1 && (
    py -%%V -m venv backend\.venv && goto installed
  )
)
python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1 && (
  python -m venv backend\.venv && goto installed
)
echo.
echo [start] PROBLEM: Python 3.10 - 3.13 was not found.
echo         Install Python 3.13 from https://www.python.org/downloads/ (tick "Add python.exe to PATH"),
echo         then double-click start.cmd again.
goto end

:installed
"%VENV_PY%" -m pip install --disable-pip-version-check --upgrade pip >nul 2>&1

:run
"%VENV_PY%" tools\launch.py %*

:end
echo.
pause
endlocal
