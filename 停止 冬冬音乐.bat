@echo off
rem ============================================================
rem  冬冬音乐 停止后台服务
rem  关掉播放器窗口后如果还想立刻释放端口, 双击本文件
rem ============================================================
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\stop.ps1"
ping -n 2 127.0.0.1 >nul
pause
exit /b 0
