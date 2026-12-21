#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""冬冬音乐 · 打包分享版

把程序打成一个可以直接发给别人的 zip：只带代码和运行需要的东西，
不带你自己的下载、搜索缓存、日志、浏览器配置和界面截图。

    python tools/make_release.py                 # 打包到 上级目录
    python tools/make_release.py --out D:\\分享    # 指定输出目录
    python tools/make_release.py --with-shots    # 连界面截图一起带上(体积会大到几十兆)
    python tools/make_release.py --dry-run       # 只列清单, 不写文件

打完的包里，对方只要解压 + 双击「首次运行.bat」就能用。
"""

import hashlib
import json
import os
import re
import shutil
import sys
import time
import zipfile

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.environ.get('TEMP') or os.environ.get('TMP') or '/tmp'

# 要带的顶层东西
INCLUDE_FILES = [
    'app.py', 'desktop_lyrics.py', 'window_guard.py', 'we_pkg.py', 'performance_probe.py', 'config.json', 'icon.ico', 'README.md', '使用说明.md',
    'requirements.txt', '首次运行.bat', '分享说明.md',
    'LICENSE', 'LICENSE-中文说明.md', 'CHANGELOG.md',
    '启动 冬冬音乐.bat', '停止 冬冬音乐.bat', '自检.bat', '冬冬音乐 命令行版.bat',
]
INCLUDE_DIRS = ['web', 'vendor', 'tools', 'legacy']

# 无论如何都不带的
SKIP_DIRS = {'__pycache__', 'runtime', 'cache', '下载', '截图', '.git', '.idea', '.vscode', 'node_modules', 'build', 'dist'}
SKIP_EXTS = {'.pyc', '.pyo', '.log', '.bak', '.tmp', '.lnk', '.pdb'}
SKIP_NAMES = {'desktop.ini', 'Thumbs.db'}
SKIP_FILES = {os.path.join('tools', 'make_release.py'), os.path.join('tools', 'icon_preview.png')}

# 隐私扫描：这些字样绝不该出现在分享包里
PERSONAL = [
    (re.compile(r'wzq07', re.I), '本机用户名'),
    (re.compile(r'吴智祺'), '本机用户名(中文)'),
    (re.compile(r'[A-Za-z]:\\\\Users\\\\[^\\\\]+', re.I), '别人的用户目录'),
    (re.compile(r'"default_(search|download)_cookies"\s*:\s*"[^"]+"'), '登录 Cookie'),
]
TEXT_EXTS = {'.py', '.js', '.css', '.html', '.json', '.md', '.txt', '.bat', '.ps1', '.m3u'}


def read(path, enc='utf-8'):
    with open(path, 'r', encoding=enc, errors='replace') as fp:
        return fp.read()


def app_version():
    src = read(os.path.join(APP_DIR, 'app.py'))
    ver = re.search(r"APP_VERSION\s*=\s*'([^']+)'", src)
    build = re.search(r"APP_BUILD\s*=\s*'([^']+)'", src)
    return (ver.group(1) if ver else '0.0.0'), (build.group(1) if build else '')


def neutralize(text):
    """把分享包里残留的本机路径/用户名换成中性写法"""
    text = text.replace('D:\\吴智祺\\软件\\冬冬音乐', 'D:\\冬冬音乐')
    text = text.replace('D:/吴智祺/软件/冬冬音乐', 'D:/冬冬音乐')
    text = text.replace('C:\\Users\\wzq07\\AppData\\Local\\Python\\pythoncore-3.15-64', 'C:\\Python')
    text = text.replace('wzq07', '你的用户名').replace('吴智祺', '你的名字')
    return text


def clean_bat(text):
    """分享版: 去掉写死本机解释器/路径的行, 启动器自己会去找 pythonw"""
    out = []
    for line in text.splitlines():
        s = line.strip().lower()
        if re.search(r'[a-z]:\\users\\', line, re.I) or 'wzq07' in line:
            continue                                   # 别人机器上不存在的绝对路径, 整行删掉
        if s.startswith('set "pyw='):
            out.append('set "PYW="')
            continue
        if s.startswith('set "musicdl='):
            out.append('set "MUSICDL=musicdl"   rem 走 PATH, 找不到就自己装一下 musicdl')
            continue
        out.append(line)
    return neutralize('\r\n'.join(out) + '\r\n')


def clean_ps1(text):
    """快捷方式脚本: 把写死的 pythonw 路径换成从 PATH 找"""
    out = []
    for line in text.splitlines():
        if re.match(r'\s*\$PYW\s*=', line):
            out.append("$PYW = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source")
            out.append("if (-not $PYW) { $PYW = (Get-Command pyw.exe -ErrorAction SilentlyContinue).Source }")
            continue
        if re.search(r'[a-z]:\\users\\', line, re.I):
            continue
        out.append(line)
    return neutralize('\r\n'.join(out) + '\r\n')


def clean_config(text):
    """分享版: 下载目录改成相对路径(跟着程序目录走), 清掉任何登录态"""
    try:
        cfg = json.loads(text)
    except Exception:
        cfg = {}
    cfg['save_dir'] = '下载'
    # 不带出本机调好的主题 / 壁纸（尤其 we_pick 会指向个人文件）；缺少该项时程序自动用内置默认外观。
    cfg.pop('appearance', None)
    for name, c in (cfg.get('clients_cfg') or {}).items():
        if isinstance(c, dict):
            for k in list(c):
                if 'cookie' in k.lower() or 'token' in k.lower():
                    c[k] = ''
    return json.dumps(cfg, ensure_ascii=False, indent=2)


def iter_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if fn in SKIP_NAMES or os.path.splitext(fn)[1].lower() in SKIP_EXTS:
                continue
            yield os.path.join(dirpath, fn)


def main(argv):
    out_dir = os.path.dirname(APP_DIR)
    name_override = None
    with_shots = False
    dry = False
    it = iter(range(len(argv)))
    for i in it:
        a = argv[i]
        if a == '--out' and i + 1 < len(argv):
            out_dir = argv[i + 1]
            next(it, None)
        elif a == '--name' and i + 1 < len(argv):
            name_override = argv[i + 1]
            next(it, None)
        elif a == '--with-shots':
            with_shots = True
        elif a in ('--dry-run', '-n'):
            dry = True
        elif a in ('-h', '--help'):
            print(__doc__)
            return 0

    ver, build = app_version()
    pkg = name_override or f'冬冬音乐-{ver}-分享版'
    stage_root = os.path.join(TMP, f'dd-release-{os.getpid()}-{int(time.time())}')
    stage = os.path.join(stage_root, pkg)
    os.makedirs(stage, exist_ok=True)

    print(f'版本: {ver} ({build})')
    print(f'来源: {APP_DIR}')
    print(f'打包: {stage}')
    print()

    # ---- 1. 复制 ----
    copied, missing = 0, []
    for fn in INCLUDE_FILES:
        src = os.path.join(APP_DIR, fn)
        if not os.path.exists(src):
            missing.append(fn)
            continue
        dst = os.path.join(stage, fn)
        if fn.endswith('.bat'):
            with open(dst, 'w', encoding='gbk', errors='replace', newline='') as fp:
                fp.write(clean_bat(read(src, 'gbk')))
        elif fn == 'config.json':
            with open(dst, 'w', encoding='utf-8') as fp:
                fp.write(clean_config(read(src, 'utf-8-sig')))
        elif fn.endswith('.md'):
            with open(dst, 'w', encoding='utf-8') as fp:
                fp.write(neutralize(read(src)))
        else:
            shutil.copy2(src, dst)
        copied += 1
    for dn in INCLUDE_DIRS:
        src = os.path.join(APP_DIR, dn)
        if not os.path.isdir(src):
            missing.append(dn + '/')
            continue
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            rel = os.path.relpath(dirpath, APP_DIR)
            os.makedirs(os.path.join(stage, rel), exist_ok=True)
            for fn in filenames:
                if fn in SKIP_NAMES or os.path.splitext(fn)[1].lower() in SKIP_EXTS:
                    continue
                if os.path.join(rel, fn) in SKIP_FILES:
                    continue
                s2, d2 = os.path.join(dirpath, fn), os.path.join(stage, rel, fn)
                if fn.endswith('.ps1'):
                    with open(d2, 'w', encoding='utf-8', errors='replace', newline='') as fp:
                        fp.write(clean_ps1(read(s2, 'utf-8-sig')))
                elif fn.endswith('.bat'):
                    with open(d2, 'w', encoding='gbk', errors='replace', newline='') as fp:
                        fp.write(clean_bat(read(s2, 'gbk')))
                elif fn.endswith('.md'):
                    with open(d2, 'w', encoding='utf-8', errors='replace', newline='') as fp:
                        fp.write(neutralize(read(s2)))
                else:
                    shutil.copy2(s2, d2)
                copied += 1
    if with_shots:
        src = os.path.join(APP_DIR, '截图')
        if os.path.isdir(src):
            for fn in os.listdir(src):
                if fn.lower().endswith('.png') and fn.startswith('v1.1'):
                    shutil.copy2(os.path.join(src, fn), os.path.join(stage, '截图', fn) if os.path.isdir(os.path.join(stage, '截图')) else stage)
                    copied += 1
    print(f'复制: {copied} 个文件' + (f'  (缺: {", ".join(missing)})' if missing else ''))

    # ---- 2. 隐私扫描 ----
    hits = []
    for path in iter_files(stage):
        if os.path.splitext(path)[1].lower() not in TEXT_EXTS:
            continue
        try:
            text = read(path)
        except Exception:
            continue
        for rx, what in PERSONAL:
            for m in rx.finditer(text):
                hits.append((os.path.relpath(path, stage), what, m.group(0)[:60]))
    if hits:
        print(f'\n!! 发现 {len(hits)} 处可能带隐私的内容:')
        for f, what, s in hits[:20]:
            print(f'   {f}  [{what}]  {s}')
    else:
        print('隐私扫描: 干净 (没有用户名 / 本机绝对路径 / 登录 Cookie)')

    # ---- 3. 打 zip ----
    if dry:
        total = sum(os.path.getsize(p) for p in iter_files(stage))
        print(f'\n--dry-run: 不写 zip。清单 {total / 1024 / 1024:.1f} MB')
        shutil.rmtree(stage_root, ignore_errors=True)
        return 0
    os.makedirs(out_dir, exist_ok=True)
    zip_path = os.path.join(out_dir, pkg + '.zip')
    files = sorted(iter_files(stage))
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in files:
            # ZIP 规范用正斜杠；Windows 的 os.path.join 会产生反斜杠，跨平台解压时会变成文件名的一部分。
            z.write(path, os.path.join(pkg, os.path.relpath(path, stage)).replace(os.sep, '/'))
    size = os.path.getsize(zip_path)
    h = hashlib.sha256()
    with open(zip_path, 'rb') as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b''):
            h.update(chunk)
    print(f'\n包: {zip_path}')
    print(f'    {len(files)} 个文件, {size / 1024 / 1024:.1f} MB')
    print(f'    sha256 {h.hexdigest()[:32]}...')
    print('\n对方要做的事: 解压 -> 双击「首次运行.bat」-> 完事。见包里的「分享说明.md」。')
    shutil.rmtree(stage_root, ignore_errors=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
