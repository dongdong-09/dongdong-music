@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\stop.ps1"
ping -n 2 127.0.0.1 >nul
exit /b 0
