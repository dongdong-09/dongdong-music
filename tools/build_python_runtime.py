#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""为 Windows x64 完整发行包构建内置的便携 Python + 全部第三方依赖。

输出：build/python-embed/runtime/（由 make_windows_release.py 复制为包内 python/）。
用户无需安装 Python、pip 或联网跑首次安装；解压后 Rust 启动器直接选用内置
python/python.exe。仅用标准库，实际下载/解包/安装需要联网。

    python -X utf8 tools\\build_python_runtime.py

输入固定为 python.org 官方 embeddable zip（校验 SHA-256）和锁定的 requirements-
bundled.lock。所有包使用 cp314/win_amd64 的二进制 wheel；唯一只有源码包的
construct==2.8.8 先构建为纯 Python wheel。不会读取本机全局 Python 的 site-packages。
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / 'build' / 'python-embed'
DOWNLOADS = WORK / 'downloads'
WHEELS = WORK / 'wheels'
CACHE = WORK / 'pip-cache'
RUNTIME = WORK / 'runtime'
LOCK = ROOT / 'tools' / 'requirements-bundled.lock'

PYTHON_VERSION = '3.14.11'
EMBED_NAME = f'python-{PYTHON_VERSION}-embed-amd64.zip'
EMBED_URL = f'https://www.python.org/ftp/python/{PYTHON_VERSION}/{EMBED_NAME}'
EMBED_SIZE = 12_663_205
EMBED_SHA256 = '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964'
CONSTRUCT_VERSION = '2.8.8'
EXPECTED_PACKAGES = 57
IMPORTS = ('requests', 'PIL', 'PIL.Image', 'pystray', 'playwright.sync_api',
           'musicdl.musicdl', 'av', 'greenlet', 'lxml.etree', 'cryptography',
           'curl_cffi', 'orjson', 'Crypto', 'Cryptodome', 'rich', 'ytmusicapi')


def say(text=''):
    print(text, flush=True)


def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def run(args, env=None):
    say('  ' + ' '.join(str(x) for x in args[:6]) + ' …')
    subprocess.run([str(x) for x in args], cwd=str(ROOT), env=env, check=True)


def get_embed_zip():
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    dst = DOWNLOADS / EMBED_NAME
    if not (dst.is_file() and dst.stat().st_size == EMBED_SIZE and sha256(dst) == EMBED_SHA256):
        say(f'下载官方 Python {PYTHON_VERSION} embeddable（{EMBED_SIZE:,} 字节）…')
        tmp = dst.with_suffix('.download')
        req = urllib.request.Request(EMBED_URL, headers={'User-Agent': 'dongdong-music-runtime-builder'})
        with urllib.request.urlopen(req, timeout=120) as response, tmp.open('wb') as out:
            shutil.copyfileobj(response, out)
        if tmp.stat().st_size != EMBED_SIZE or sha256(tmp) != EMBED_SHA256:
            tmp.unlink(missing_ok=True)
            raise SystemExit('Python embeddable 下载长度或 SHA-256 不匹配')
        os.replace(tmp, dst)
    say(f'官方运行时校验通过：{EMBED_NAME}  sha256={EMBED_SHA256}')
    return dst


def get_construct_wheel():
    WHEELS.mkdir(parents=True, exist_ok=True)
    wheel = WHEELS / f'construct-{CONSTRUCT_VERSION}-py2.py3-none-any.whl'
    if not wheel.is_file():
        say('construct 只有源码包；构建纯 Python wheel（不执行包代码）…')
        # 全局 pip 缓存可能属于别的安装而不可写，这里明确禁用缓存；构建产物另存。
        run([sys.executable, '-m', 'pip', 'wheel', '--no-cache-dir', '--no-deps', '--wheel-dir', WHEELS,
             '--disable-pip-version-check', '--no-input', '--progress-bar', 'off',
             f'construct=={CONSTRUCT_VERSION}'])
    if not wheel.is_file():
        raise SystemExit('construct wheel 未生成')
    return wheel


def pip_install(site_packages):
    get_construct_wheel()
    env = os.environ.copy()
    for key in ('PYTHONPATH', 'PYTHONHOME', 'PIP_USER', 'PIP_TARGET', 'PIP_PREFIX', 'PIP_ROOT', 'VIRTUAL_ENV'):
        env.pop(key, None)
    env['PIP_DISABLE_PIP_VERSION_CHECK'] = '1'
    report = WORK / 'pip-report-bundled.json'
    run([sys.executable, '-m', 'pip', 'install', '--cache-dir', CACHE, '--find-links', WHEELS,
         '--target', site_packages, '--python-version', '3.14', '--platform', 'win_amd64',
         '--implementation', 'cp', '--abi', 'cp314', '--only-binary=:all:', '--no-compile',
         '--upgrade', '--disable-pip-version-check', '--no-input', '--progress-bar', 'off',
         '--report', report, '-r', LOCK], env)
    data = json.loads(report.read_text(encoding='utf-8'))
    installed = {x['metadata']['name'].lower(): x['metadata']['version'] for x in data.get('install', [])}
    wanted = {}
    for line in LOCK.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line and not line.startswith('#'):
            name, version = line.split('==', 1)
            wanted[name.lower()] = version
    if len(installed) != EXPECTED_PACKAGES or installed != wanted:
        raise SystemExit(f'安装结果与锁定清单不一致：期望 {len(wanted)} 个，实际 {len(installed)} 个')
    return dict(sorted(installed.items()))


def verify_runtime(installed):
    py = RUNTIME / 'python.exe'
    env = os.environ.copy()
    for key in ('PYTHONPATH', 'PYTHONHOME', 'PIP_USER', 'PIP_TARGET', 'PIP_PREFIX', 'PIP_ROOT', 'VIRTUAL_ENV'):
        env.pop(key, None)
    env['PYTHONUTF8'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    probe = (
        "import importlib, os, pathlib, ssl, sqlite3, sys\n"
        f"root = os.path.normcase(os.path.abspath({str(RUNTIME)!r}))\n"
        "script_root = os.path.normcase(os.path.abspath(os.path.join(root, '..')))\n"
        "assert sys.version_info[:3] == (3, 14, 11), sys.version\n"
        "for p in sys.path:\n"
        "    here = os.path.normcase(os.path.abspath(p))\n"
        "    assert here.startswith(root) or here == script_root, ('external path', p)\n"
        f"for name in {IMPORTS!r}:\n"
        "    importlib.import_module(name)\n"
        "print('embedded Python', sys.version.split()[0], 'imports', len(" + repr(IMPORTS) + "), 'openssl', ssl.OPENSSL_VERSION, flush=True)\n"
    )
    run([py, '-X', 'utf8', '-c', probe], env)
    site = RUNTIME / 'Lib' / 'site-packages'
    for rel in ('playwright/driver/node.exe', 'nodejs_wheel/node.exe'):
        p = site / rel
        if not p.is_file() or p.stat().st_size < 10_000_000:
            raise SystemExit(f'内置驱动缺失或过小：{rel}')
    # 入口包装器（bin/*.exe）由 pip 为构建机生成，嵌入绝对路径且运行库不使用；
    # 导入探针也会生成带构建机路径的 pyc。两者都不进发行包。
    shutil.rmtree(site / 'bin', ignore_errors=True)
    removed = 0
    for p in list(RUNTIME.rglob('*')):
        if p.is_file() and (p.suffix in ('.pyc', '.pyo')):
            p.unlink()
            removed += 1
    for p in list(RUNTIME.rglob('__pycache__')):
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    if removed:
        say(f'已清理导入探针产生的字节码 {removed} 个')


def privacy_scan():
    """二进制也查：防止 pip 生成的 exe 或 pyc 把构建机的用户名/中文路径带出去。"""
    needles = (b'wzq07', '吴智祺'.encode('utf-8'))
    hits = []
    for p in RUNTIME.rglob('*'):
        if not p.is_file():
            continue
        overlap = b''
        with p.open('rb') as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                data = overlap + chunk
                folded = data.lower()
                if any(n in folded for n in needles):
                    hits.append(str(p.relative_to(RUNTIME)))
                    break
                overlap = data[-32:]
    if hits:
        raise SystemExit('内置运行时隐私扫描发现构建机路径: ' + ', '.join(hits[:12]))


def main():
    lock_sha = sha256(LOCK)
    for line in LOCK.read_text(encoding='utf-8').splitlines():
        if line.strip() and not line.startswith('#') and '==' not in line:
            raise SystemExit(f'锁文件格式错误: {line}')
    embed = get_embed_zip()
    say('[1/4] 解包官方便携运行时 …')
    if RUNTIME.exists():
        resolved = RUNTIME.resolve()
        if resolved.parent != WORK.resolve():
            raise SystemExit('拒绝清理非构建目录')
        shutil.rmtree(RUNTIME)
    RUNTIME.mkdir(parents=True)
    with zipfile.ZipFile(embed) as z:
        z.extractall(RUNTIME)
    pth = RUNTIME / 'python314._pth'
    # “..” 是解压根：让内置解释器能找到根目录的 app.py 等模块；仅本目录及标准库入路径。
    pth.write_bytes(b'python314.zip\r\n.\r\n..\r\nLib\\site-packages\r\nimport site\r\n')
    site = RUNTIME / 'Lib' / 'site-packages'
    site.mkdir(parents=True)
    say('[2/4] 安装锁定的 Windows x64 / CPython 3.14 依赖（不调用目标机 pip）…')
    installed = pip_install(site)
    say('[3/4] 用内置解释器实际导入全部关键依赖 …')
    verify_runtime(installed)
    say('[4/4] 清理构建机路径并写运行时清单 …')
    privacy_scan()
    marker = {
        'schema': 1, 'kind': 'dongdong-music-bundled-python', 'pythonVersion': PYTHON_VERSION,
        'platform': 'windows-x64', 'architecture': 'AMD64', 'sourceUrl': EMBED_URL,
        'sourceBytes': EMBED_SIZE, 'sourceSha256': EMBED_SHA256,
        'requirementsLockSha256': lock_sha, 'packageCount': len(installed), 'packages': installed,
        'importProbe': list(IMPORTS), 'builtAt': datetime.now().astimezone().isoformat(timespec='seconds'),
    }
    (RUNTIME / '.dd-bundled-runtime.json').write_text(json.dumps(marker, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    # 清单本身不含本机路径；其余文件已在上一步全量扫描。最后再确认总大小和关键文件。
    files = [p for p in RUNTIME.rglob('*') if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    if not (RUNTIME / 'python.exe').is_file() or len(files) < 600:
        raise SystemExit('内置运行时文件不完整')
    say(f'内置运行时构建完成：{len(files)} 个文件，{total / 1048576:.2f} MB，{len(installed)} 个锁定包')
    say(f'输出：{RUNTIME}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
