@echo off
rem ============================================================
rem  冬冬音乐 启动器 (现代播放器界面 / 无黑框)
rem  双击本文件 = 启动后台服务并打开播放器窗口
rem  找 Python 的顺序: 首次运行.bat 记下的 -> PATH 里的 pythonw -> pyw
rem ============================================================
setlocal
set "APP_DIR=%~dp0"
set "PYW="
if exist "%APP_DIR%runtime\python_path.txt" for /f "usebackq delims=" %%p in ("%APP_DIR%runtime\python_path.txt") do set "PYW=%%p"
if not defined PYW if exist "C:\Users\wzq07\AppData\Local\Python\pythoncore-3.15-64\pythonw.exe" set "PYW=C:\Users\wzq07\AppData\Local\Python\pythoncore-3.15-64\pythonw.exe"
if not defined PYW for /f "delims=" %%p in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%p"
if not defined PYW for /f "delims=" %%p in ('where pyw 2^>nul') do if not defined PYW set "PYW=%%p"
if not defined PYW (
  echo.
  echo   没找到 Python。请先双击「首次运行.bat」跑一次安装。
  echo.
  pause
  exit /b 1
)
start "" /D "%APP_DIR%" "%PYW%" "%APP_DIR%app.py"
exit /b 0
