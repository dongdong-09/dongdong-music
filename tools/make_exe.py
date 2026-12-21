#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""冬冬音乐 · 打包成 Windows exe

    python tools\\make_exe.py                # 打成 exe 目录 + zip
    python tools\\make_exe.py --no-zip       # 只打包, 不压 zip
    python tools\\make_exe.py --out D:\\分享  # 指定 zip 输出目录

用的是 PyInstaller(onedir 模式)。
**为什么不用 onefile**: 依赖里带着 curl_cffi / av / lxml / cryptography 这些二进制,
onefile 每次启动都要先把几百兆解压到 %TEMP%, 冷启动十几秒起步, 而且更容易被杀软误报;
onedir 是"一个文件夹 + 里面一个 exe", 双击即用。

打完在 build\\dist\\冬冬音乐\\ 里:  冬冬音乐.exe + _internal\\ + 停止 冬冬音乐.bat + 说明
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(APP_DIR, 'build')
DIST = os.path.join(BUILD, 'dist')
WORK = os.path.join(BUILD, 'work')
EXE_NAME = '冬冬音乐'

QUICKSTART = """冬冬音乐 · exe 版
=================================

怎么用
------
1. 整个文件夹解压到任意位置（比如 D:\\冬冬音乐），别只把 exe 拖出来 ——
   exe 旁边的 _internal 文件夹是它的运行库，缺了会报错。
2. 双击 冬冬音乐.exe。第一次启动会稍慢（要初始化），之后秒开。
3. 点窗口的关闭按钮、按 Alt+F4 后，窗口会隐藏到托盘，音乐继续在后台播放；
   点托盘图标回到原窗口、原进度。想彻底退出就用托盘右键「退出冬冬音乐」，
   或双击「停止 冬冬音乐.bat」。

不用装 Python，不用装任何东西。窗口外壳用的是系统自带的 Edge/Chrome。

东西存在哪
----------
全部在这个文件夹里，删掉整个文件夹就是卸载：

    下载\\                 下载的歌
    runtime\\app.log       运行日志（出问题看这个）
    runtime\\playlists.json 喜欢和自建歌单
    runtime\\chromium-profile\\  Chromium 窗口的配置（旧 webprofile 仅作历史缓存）
    cache\\                搜索缓存（可删）

设置
----
第一次启动会生成 config.json（下载目录默认就是本文件夹的「下载」）。
改音源、改一次搜几条，编辑它然后重启程序。

杀软提示
--------
PyInstaller 打的包偶尔会被 Defender/SmartScreen 拦一下。
没有加壳没有加密，点「更多信息 → 仍要运行」即可；不放心可以先右键看属性，
或者用源码版自己跑。

说明与许可
----------
音源来自各平台公开接口，版权归各平台与作者。自己听可以，别二次分发或售卖。
内置的 musicdl 是 PolyForm Noncommercial 1.0.0 许可：只能非商业用途。
"""

STOP_BAT = """@echo off
rem 关掉正在跑的冬冬音乐(exe 版)
if not exist "%~dp0{exe}" (
  echo 找不到 {exe}, 请把这个 bat 和 exe 放在同一个文件夹里。
  pause
  exit /b 1
)
"%~dp0{exe}" --stop
echo 已发出停止指令。
ping -n 2 127.0.0.1 >nul
"""


def app_version():
    src = open(os.path.join(APP_DIR, 'app.py'), encoding='utf-8').read()
    v = re.search(r"APP_VERSION\s*=\s*'([^']+)'", src)
    b = re.search(r"APP_BUILD\s*=\s*'([^']+)'", src)
    return (v.group(1) if v else '0.0.0'), (b.group(1) if b else '')


def rm(path):
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.exists(path):
        os.remove(path)


def main(argv):
    do_zip = '--no-zip' not in argv
    out_dir = os.path.dirname(APP_DIR)
    for i, a in enumerate(argv):
        if a == '--out' and i + 1 < len(argv):
            out_dir = argv[i + 1]

    ver, build = app_version()
    print(f'冬冬音乐 {ver} ({build})  →  exe')
    print(f'源目录: {APP_DIR}\n')

    # ---- 0. 自检 ----
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print('没装 PyInstaller。先跑:  python -m pip install pyinstaller')
        return 1
    for need in ('app.py', 'web\\index.html', 'web\\app.js', 'icon.ico', 'vendor\\haze\\haze.dll'):
        if not os.path.exists(os.path.join(APP_DIR, need)):
            print(f'缺少 {need}，先确认这是不是完整的程序目录')
            return 1

    # ---- 1. 清干净 ----
    rm(DIST)
    rm(WORK)
    rm(os.path.join(BUILD, f'{EXE_NAME}.spec'))
    os.makedirs(BUILD, exist_ok=True)

    # ---- 2. PyInstaller ----
    args = [
        sys.executable, '-m', 'PyInstaller',
        '--noconfirm', '--clean', '--windowed',
        '--name', EXE_NAME,
        '--icon', os.path.join(APP_DIR, 'icon.ico'),
        '--add-data', os.path.join(APP_DIR, 'web') + os.pathsep + 'web',
        '--add-data', os.path.join(APP_DIR, 'icon.ico') + os.pathsep + '.',
        '--add-data', os.path.join(APP_DIR, 'vendor', 'haze') + os.pathsep + os.path.join('vendor', 'haze'),
        '--collect-all', 'musicdl',          # 各音源客户端是动态登记的, 静态分析抓不全
        '--collect-all', 'curl_cffi',        # 带 libcurl-impersonate 的二进制
        '--collect-all', 'pystray',          # 后台挂起用的任务栏托盘(pystray 后端是运行时选的, 静态分析抓不到)
        '--hidden-import', 'pystray._win32',
        '--hidden-import', 'we_pkg',         # 场景包拆图(we_pkg.py 是在函数里 import 的)
        '--collect-submodules', 'musicdl',
        '--exclude-module', 'matplotlib',
        # numpy 不排除: 拆 scene.pkg 里 8K 的 DXT5 贴图要靠它, 纯 Python 兜底要几分钟
        '--paths', APP_DIR,
        '--distpath', DIST,
        '--workpath', WORK,
        '--specpath', BUILD,
        os.path.join(APP_DIR, 'app.py'),
    ]
    print('命令:\n  ' + ' '.join(f'"{a}"' if ' ' in a else a for a in args[1:]) + '\n')
    t0 = time.time()
    p = subprocess.run(args, cwd=APP_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = (p.stdout or b'').decode('utf-8', 'replace')
    print(out[-3000:])
    if p.returncode != 0:
        print(f'\nPyInstaller 失败, 退出码 {p.returncode}')
        return p.returncode
    print(f'\nPyInstaller 用时 {time.time() - t0:.0f} 秒')

    exe_dir = os.path.join(DIST, EXE_NAME)
    exe_path = os.path.join(exe_dir, EXE_NAME + '.exe')
    if not os.path.exists(exe_path):
        print('没找到产物 exe:', exe_path)
        return 1

    # ---- 3. 补上人要看的东西 ----
    with open(os.path.join(exe_dir, '停止 冬冬音乐.bat'), 'w', encoding='gbk', newline='') as fp:
        fp.write(STOP_BAT.format(exe=EXE_NAME + '.exe').replace('\n', '\r\n'))
    with open(os.path.join(exe_dir, '先看我.txt'), 'w', encoding='utf-8', newline='') as fp:
        fp.write(QUICKSTART.replace('\n', '\r\n'))
    for extra in ('使用说明.md', 'config.json', 'LICENSE', 'LICENSE-中文说明.md', 'CHANGELOG.md'):
        src = os.path.join(APP_DIR, extra)
        if os.path.exists(src):
            if extra == 'config.json':
                cfg = json.loads(open(src, encoding='utf-8-sig').read())
                cfg['save_dir'] = '下载'
                # 发布包不带本机的主题与壁纸路径；启动时由内置默认外观补齐。
                cfg.pop('appearance', None)
                for _, c in (cfg.get('clients_cfg') or {}).items():
                    if isinstance(c, dict):
                        for k in list(c):
                            if 'cookie' in k.lower() or 'token' in k.lower():
                                c[k] = ''
                open(os.path.join(exe_dir, extra), 'w', encoding='utf-8').write(
                    json.dumps(cfg, ensure_ascii=False, indent=2))
            else:
                shutil.copy2(src, os.path.join(exe_dir, extra))
    os.makedirs(os.path.join(exe_dir, '下载'), exist_ok=True)

    # ---- 4. 体积体检 ----
    files = []
    for dp, dn, fn in os.walk(exe_dir):
        for f in fn:
            fp = os.path.join(dp, f)
            files.append((os.path.getsize(fp), os.path.relpath(fp, exe_dir)))
    total = sum(s for s, _ in files)
    print(f'\n产物: {exe_dir}')
    print(f'  {len(files)} 个文件, 解开 {total / 1048576:.1f} MB, exe 本体 {os.path.getsize(exe_path) / 1048576:.1f} MB')
    print('  最占地方的:')
    for s, rel in sorted(files, reverse=True)[:8]:
        print(f'    {s / 1048576:7.1f} MB  {rel}')

    if not do_zip:
        return 0

    # ---- 5. zip ----
    os.makedirs(out_dir, exist_ok=True)
    name = f'冬冬音乐-{ver}-Windows-x64-exe版'
    zip_path = os.path.join(out_dir, name + '.zip')
    rm(zip_path)
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for dp, dn, fn in os.walk(exe_dir):
            for f in fn:
                fp = os.path.join(dp, f)
                # ZIP 规范用正斜杠，保证 Windows / 其他解压工具都能还原目录层级。
                z.write(fp, os.path.join(name, os.path.relpath(fp, exe_dir)).replace(os.sep, '/'))
    h = hashlib.sha256()
    with open(zip_path, 'rb') as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b''):
            h.update(chunk)
    print(f'\nzip: {zip_path}')
    print(f'     {os.path.getsize(zip_path) / 1048576:.1f} MB   sha256 {h.hexdigest()[:32]}...')
    print('\n对方: 整个文件夹解压 → 双击 冬冬音乐.exe。不用装 Python。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
