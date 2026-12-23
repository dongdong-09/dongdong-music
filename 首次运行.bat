@echo off
setlocal
chcp 65001 >nul
set "ROOT=%~dp0"
cd /d "%ROOT%"
title DongDong Music - startup check and fallback setup
rem Normal launch: just double-click DongDongMusic.exe. This file is an optional repair helper.
if not exist "%ROOT%python\python.exe" goto :find_system
"%ROOT%python\python.exe" -X utf8 "%ROOT%tools\first_run.py" --bundled-only %*
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" exit /b 0
echo.
echo The bundled runtime did not pass verification; trying fallback setup with installed Python.
echo.
:find_system
set "PYEXE="
if defined DD_BOOTSTRAP_PYTHON if exist "%DD_BOOTSTRAP_PYTHON%" set "PYEXE=%DD_BOOTSTRAP_PYTHON%"
if not defined PYEXE (
  py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
  if not errorlevel 1 set "PYEXE=py"
)
if not defined PYEXE (
  python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
  if not errorlevel 1 set "PYEXE=python"
)
if not defined PYEXE (
  echo.
  echo Python 3.10 or newer was not found.
  echo Install full Python 3 from https://www.python.org/downloads/windows/
  echo Tick "Add python.exe to PATH", then run this file again.
  echo.
  pause
  exit /b 1
)
if "%PYEXE%"=="py" (
  py -3 -X utf8 "%ROOT%tools\first_run.py" %*
) else (
  "%PYEXE%" -X utf8 "%ROOT%tools\first_run.py" %*
)
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo Setup did not finish. Read the message above, then try again.
  pause
)
exit /b %RC%
