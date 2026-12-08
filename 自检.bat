@echo off
chcp 65001 >nul
rem 一键自检: 版本 / 音源注册 / 搜索连通�?/ 目录可写
setlocal
set "APP_DIR=%~dp0"
set "PYTHONIOENCODING=utf-8"
cd /d "%APP_DIR%"
echo ============================================================
echo  MusicDL 部署自检  (默认关键�? 周杰�? 可加参数)
echo ============================================================
if "%~1"=="" (python "%APP_DIR%tools\smoketest.py") else (python "%APP_DIR%tools\smoketest.py" %*)
echo.
echo 自检结束�?
pause
exit /b 0
