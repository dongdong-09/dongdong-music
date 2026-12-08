@echo off
rem ============================================================
rem  冬冬音乐 首次运行 (只有新机器上需要跑一次)
rem  1. 检查 Python  2. 装依赖  3. 记下解释器  4. 自检并启动
rem ============================================================
chcp 936 >nul
setlocal enabledelayedexpansion
title 冬冬音乐 · 首次运行
cd /d "%~dp0"

echo.
echo   冬冬音乐  ·  首次运行准备
echo   ----------------------------------------------------------
echo.

set "PY="
for /f "delims=" %%p in ('where py 2^>nul') do if not defined PY set "PY=py -3"
if not defined PY for /f "delims=" %%p in ('where python 2^>nul') do if not defined PY set "PY=python"
if not defined PY (
  echo   [X] 没找到 Python。
  echo       请先装 Python 3.9 或更高版本: https://www.python.org/downloads/
  echo       安装时记得勾上 "Add python.exe to PATH"，装完关掉这个窗口重跑一次。
  echo.
  pause
  exit /b 1
)

for /f "delims=" %%v in ('%PY% -c "import sys;print(sys.version.split()[0])" 2^>nul') do set "PYV=%%v"
echo   [1/4] 找到 Python !PYV!

%PY% -c "import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)" 2>nul
if errorlevel 1 (
  echo   [X] 这个 Python 太老了，需要 3.9 以上。装个新的再来。
  echo.
  pause
  exit /b 1
)
echo   [2/4] 版本够用

echo   [3/4] 装依赖 (musicdl + Pillow)，第一次要下载几十兆，耐心等一下...
%PY% -m pip install --upgrade pip -q 2>nul
%PY% -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
  echo   [!] 国内镜像没成功，换官方源再试一次...
  %PY% -m pip install -r requirements.txt
  if errorlevel 1 (
    echo   [X] 依赖没装上。多半是网络问题：挂个代理，或者手动跑
    echo       %PY% -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
  )
)
echo   [4/4] 依赖装好了
echo.

rem ---- 记下解释器路径, 启动器照着用 (优先 pythonw, 不带黑框) ----
if not exist "runtime" mkdir "runtime" >nul 2>nul
for /f "delims=" %%p in ('%PY% -c "import sys,os;d=os.path.dirname(sys.executable);w=os.path.join(d,'pythonw.exe');print(w if os.path.isfile(w) else sys.executable)"') do set "PYEXE=%%p"
>"runtime\python_path.txt" echo !PYEXE!
echo   解释器: !PYEXE!

echo.
echo   自检:
%PY% -c "import musicdl, PIL; print('        musicdl', musicdl.__version__); print('        Pillow  ', PIL.__version__)"
if errorlevel 1 (
  echo   [X] 自检没过，把上面报的错发给我看看。
  pause
  exit /b 1
)

rem ---- config.json 不存在时, 程序自己会生成一份 (下载目录 = 本目录下的「下载」文件夹) ----

echo.
echo   ----------------------------------------------------------
echo   全部就绪，正在启动播放器...
echo   以后双击「启动 冬冬音乐.bat」就行，这个窗口可以关掉了。
echo.
rem 等 3 秒 (用 ping 而不是 timeout: 输入被重定向时 timeout 会直接失败)
ping -n 3 127.0.0.1 >nul
start "" "启动 冬冬音乐.bat"
exit /b 0
