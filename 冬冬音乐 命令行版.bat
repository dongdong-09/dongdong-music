@echo off
chcp 65001 >nul
rem ============================================================
rem  MusicDL 命令行版 (上游原版交互界面)
rem  方向键移�?/ 空格勾�?/ 回车下载 / r 重来 / q 退�?
rem  下载落在: 下载\CLI\musicdl_outputs\ �?
rem ============================================================
setlocal
set "APP_DIR=%~dp0"
set "MUSICDL=C:\Users\wzq07\AppData\Local\Python\pythoncore-3.15-64\Scripts\musicdl.exe"
set "PYTHONIOENCODING=utf-8"
if not exist "%MUSICDL%" set "MUSICDL=musicdl"
if not exist "%APP_DIR%下载\CLI" mkdir "%APP_DIR%下载\CLI"
cd /d "%APP_DIR%下载\CLI"
echo ============================================================
echo  MusicDL 命令行版    下载目录: %APP_DIR%下载\CLI\musicdl_outputs
echo ============================================================
echo.
"%MUSICDL%" %*
echo.
echo MusicDL 已退出�?
pause
exit /b 0
