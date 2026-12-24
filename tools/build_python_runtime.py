#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""为 Windows x64 完整发行包构建内置的便携 Python + 全部第三方依赖。

输出：build/python-embed/runtime/（由 make_windows_release.py 复制为包内 python/）。
用户无需安装 Python、pip 或联网跑首次安装；解压后 Rust 启动器直接选用内置
python/python.exe。仅用标准库，实际下载/解包/安装需要联网。

    python -X utf8 tools\\build_python_runtime.py

输入固定为 python.org 官方 embeddable zip（校验 SHA-256）和锁定的 requirements-
bundled.lock。所有包使用 cp314/win_amd64 的二进制 wheel；唯一只有源码包的
construct==2.8.8 先构建为纯 Python wheel。另用包内 Playwright 驱动下载版本匹配的
Chromium，随运行时一起装入包中；不会读取本机全局 Python 的 site-packages。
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
BROWSER_CACHE = WORK / 'playwright-browsers-cache'
BROWSERS_SUBDIR = 'playwright-browsers'
LOCK = ROOT / 'tools' / 'requirements-bundled.lock'

PYTHON_VERSION = '3.14.11'
EMBED_NAME = f'python-{PYTHON_VERSION}-embed-amd64.zip'
EMBED_URL = f'https://www.python.org/ftp/python/{PYTHON_VERSION}/{EMBED_NAME}'
EMBED_SIZE = 12_663_205
EMBED_SHA256 = '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964'
CONSTRUCT_VERSION = '2.8.8'
EXPECTED_PACKAGES = 59
IMPORTS = ('requests', 'PIL', 'PIL.Image', 'pystray', 'playwright.sync_api',
           'musicdl.musicdl', 'av', 'greenlet', 'lxml.etree', 'cryptography',
           'curl_cffi', 'orjson', 'Crypto', 'Cryptodome', 'rich', 'ytmusicapi',
           'qrcode', 'numpy')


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


def find_chromium(root):
    """找 Playwright 解出的完整 Chromium（不是 headless shell）。"""
    root = Path(root)
    candidates = sorted(root.glob('chromium-*/chrome-win64/chrome.exe'))
    candidates += sorted(root.glob('chromium-*/chrome-win/chrome.exe'))
    for exe in candidates:
        if exe.is_file() and exe.stat().st_size > 1_000_000:
            return exe
    return None


def install_browsers():
    """用包内驱动下载匹配的 Chromium 并复制进运行时，用户无需预装 Chrome/Edge。"""
    BROWSER_CACHE.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    for key in ('PYTHONPATH', 'PYTHONHOME', 'PIP_USER', 'PIP_TARGET', 'PIP_PREFIX', 'PIP_ROOT', 'VIRTUAL_ENV'):
        env.pop(key, None)
    env['PYTHONUTF8'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['PLAYWRIGHT_BROWSERS_PATH'] = str(BROWSER_CACHE)
    run([RUNTIME / 'python.exe', '-X', 'utf8', '-m', 'playwright', 'install', 'chromium',
         '--no-shell', '--no-progress'], env)
    cached_exe = find_chromium(BROWSER_CACHE)
    if cached_exe is None:
        raise SystemExit('Playwright 浏览器安装后未找到 chromium-*/chrome-win64/chrome.exe')
    rel = cached_exe.relative_to(BROWSER_CACHE)
    revision = rel.parts[0]
    dst = RUNTIME / BROWSERS_SUBDIR
    if dst.exists():
        shutil.rmtree(dst)
    # debug.log 可能带本机临时路径；.links 是宿主环境安装索引，两者都无需发行。
    shutil.copytree(BROWSER_CACHE, dst, ignore=shutil.ignore_patterns(
        '.links', 'debug.log', '*.pyc', '*.pyo', '__pycache__'))
    for log in dst.rglob('debug.log'):
        if log.is_file():
            log.unlink()
    installed_exe = dst / rel
    if not installed_exe.is_file():
        raise SystemExit('内置 Chromium 复制不完整')
    return {
        'revision': revision,
        'relativeExecutable': installed_exe.relative_to(RUNTIME).as_posix(),
        'source': 'Playwright Chromium (Google Chrome for Testing)',
    }


def verify_runtime(installed, browser):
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
    functional = (
        "import io\n"
        "from PIL import Image\n"
        "import qrcode\n"
        "qr = qrcode.QRCode(version=None, box_size=8, border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)\n"
        "qr.add_data('https://h5.kugou.com/apps/loginQRCode/html/index.html?appid=1014&qrcode=runtime-probe')\n"
        "qr.make(fit=True)\n"
        "img = qr.make_image(fill_color='black', back_color='white')\n"
        "buf = io.BytesIO(); img.save(buf, format='PNG'); raw = buf.getvalue()\n"
        "assert raw.startswith(b'\\x89PNG\\r\\n\\x1a\\n') and len(raw) > 250, len(raw)\n"
        "decoded = Image.open(io.BytesIO(raw)).convert('RGB'); decoded.load()\n"
        "colors = decoded.getcolors(maxcolors=1_000_000)\n"
        "assert decoded.width >= 21 * 8 and decoded.width == decoded.height, decoded.size\n"
        "assert colors and {c for _, c in colors} == {(0, 0, 0), (255, 255, 255)}, colors\n"
        "import numpy as np\n"
        "arr = np.arange(24, dtype=np.uint8).reshape(2, 3, 4)\n"
        "assert int(arr.sum()) == 276 and arr.shape == (2, 3, 4)\n"
        "print('QR PNG', decoded.size, len(raw), 'bytes; numpy', np.__version__, flush=True)\n"
    )
    run([py, '-X', 'utf8', '-c', functional], env)
    browser_env = env.copy()
    browser_env['PLAYWRIGHT_BROWSERS_PATH'] = str(RUNTIME / BROWSERS_SUBDIR)
    exe = RUNTIME / browser['relativeExecutable']
    browser_probe = (
        "from playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as p:\n"
        f"    browser = p.chromium.launch(headless=True, executable_path={str(exe)!r})\n"
        "    page = browser.new_page()\n"
        "    page.set_content('<title>bundled-browser</title><main id=x>资源自检</main>')\n"
        "    assert page.title() == 'bundled-browser' and page.locator('#x').inner_text() == '资源自检'\n"
        "    print('bundled browser', browser.version, flush=True)\n"
        "    browser.close()\n"
    )
    run([py, '-X', 'utf8', '-c', browser_probe], browser_env)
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
    for p in RUNTIME.rglob('debug.log'):
        if p.is_file():
            p.unlink()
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
    say('[1/5] 解包官方便携运行时 …')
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
    say('[2/5] 安装锁定的 Windows x64 / CPython 3.14 依赖（不调用目标机 pip）…')
    installed = pip_install(site)
    say('[3/5] 用内置驱动装入完整 Chromium（无浏览器预装也可用）…')
    browser = install_browsers()
    say('[4/5] 用内置解释器实际导入、绘制二维码、运行 numpy 并启动内置 Chromium …')
    verify_runtime(installed, browser)
    say('[5/5] 清理构建机路径并写运行时清单 …')
    privacy_scan()
    marker = {
        'schema': 1, 'kind': 'dongdong-music-bundled-python', 'pythonVersion': PYTHON_VERSION,
        'platform': 'windows-x64', 'architecture': 'AMD64', 'sourceUrl': EMBED_URL,
        'sourceBytes': EMBED_SIZE, 'sourceSha256': EMBED_SHA256,
        'requirementsLockSha256': lock_sha, 'packageCount': len(installed), 'packages': installed,
        'importProbe': list(IMPORTS), 'functionalProbe': ['qrcode+Pillow PNG', 'numpy', 'bundled Chromium launch'],
        'browser': browser, 'builtAt': datetime.now().astimezone().isoformat(timespec='seconds'),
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
