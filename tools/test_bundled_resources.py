# -*- coding: utf-8 -*-
"""完整包运行资源回归：二维码生成、DXT 加速库、锁定清单与内置浏览器优先级。

运行：python -X utf8 tools/test_bundled_resources.py
不访问网络、不读取真实账号或配置；使用临时目录与合成文件。
"""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-bundled-resources-'))
(TMP / 'runtime').mkdir()
(TMP / 'downloads').mkdir()
os.environ['DD_MUSIC_RUNTIME_DIR'] = str(TMP / 'runtime')
os.environ['DD_MUSIC_CONFIG_PATH'] = str(TMP / 'config.json')
(TMP / 'config.json').write_text(json.dumps({
    'save_dir': str(TMP / 'downloads'), 'suspend_to_tray': False, 'frameless': False,
}), encoding='utf-8')
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))

import app
import build_python_runtime as runtime_builder
import make_windows_release as release_builder
import qq_web_login
import we_pkg
from PIL import Image

checks = []


def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    checks.append(name)
    print(f'[PASS] {name}' + (f' — {detail}' if detail else ''))


def make_fake_browser(root):
    exe = root / 'python' / 'playwright-browsers' / 'chromium-9999' / 'chrome-win64' / 'chrome.exe'
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b'MZ synthetic browser fixture')
    return exe


try:
    lock_names = {}
    for line in (ROOT / 'tools' / 'requirements-bundled.lock').read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line and not line.startswith('#'):
            name, version = line.split('==', 1)
            lock_names[name.lower()] = version
    ok('锁文件完整列出新增运行库', len(lock_names) == 59 == runtime_builder.EXPECTED_PACKAGES
       and lock_names.get('qrcode') == '8.3.1' and lock_names.get('numpy') == '2.5.5'
       and lock_names.get('colorama') == '0.4.6',
       f'{len(lock_names)} packages, qrcode={lock_names.get("qrcode")}, numpy={lock_names.get("numpy")}')
    ok('构建探针显式覆盖懒加载的二维码库与数值加速库',
       {'qrcode', 'numpy'} <= set(runtime_builder.IMPORTS)
       and any('qrcode.QRCode' in line for line in runtime_builder.verify_runtime.__code__.co_consts if isinstance(line, str)),
       f'{len(runtime_builder.IMPORTS)} imports')
    direct = (ROOT / 'requirements.txt').read_text(encoding='utf-8')
    ok('源码/备用修复直接依赖包含二维码与 Wallpaper Engine 加速库',
       'qrcode' in direct and 'numpy' in direct and 'playwright' in direct)
    full_zip, full_root = release_builder.archive_names('1.5.3', 'full')
    slim_zip, slim_root = release_builder.archive_names('1.5.3', 'slim')
    ok('双发行包名称与解压根目录明确分开，避免混包',
       full_zip == 'dongdong-music-1.5.3-x64-full.zip' and slim_zip == 'dongdong-music-1.5.3-x64-slim.zip'
       and full_root == 'dongdong-music-1.5.3-full' and slim_root == 'dongdong-music-1.5.3-slim'
       and full_root != slim_root)
    fake_runtime = TMP / 'fake-runtime'
    make_fake_browser(fake_runtime)
    for pkg in ('qrcode', 'numpy'):
        p = fake_runtime / 'Lib' / 'site-packages' / pkg / '__init__.py'
        p.parent.mkdir(parents=True)
        p.write_text('# synthetic runtime fixture\n', encoding='utf-8')
    slim_payload = TMP / 'fake-runtime-slim'
    shutil.copytree(fake_runtime, slim_payload, ignore=release_builder.runtime_copy_ignore('slim'))
    ok('精简版只剔除浏览器，仍保留 qrcode、numpy 与 Python 运行时',
       not (slim_payload / 'python' / 'playwright-browsers').exists()
       and all((slim_payload / 'Lib' / 'site-packages' / pkg / '__init__.py').is_file() for pkg in ('qrcode', 'numpy')))
    slim_text = release_builder.render_quickstart('1.5.3', 'slim')
    full_text = release_builder.render_quickstart('1.5.3', 'full')
    ok('两版包内先看我说明各自标明浏览器策略与正确压缩包',
       '@' not in slim_text and slim_zip in slim_text and slim_root in slim_text
       and '本包：精简版 · 不含 Chromium，需要本机已有 Chrome/Chromium/Edge' in slim_text
       and full_zip in full_text and '本包：完整版 · 内置 Chromium，无需预装浏览器' in full_text
       and '两个都下载' in slim_text)

    marker_path = ROOT / 'build' / 'python-embed' / 'runtime' / '.dd-bundled-runtime.json'
    if marker_path.is_file():
        marker = json.loads(marker_path.read_text(encoding='utf-8'))
        browser_rel = (marker.get('browser') or {}).get('relativeExecutable') or ''
        ok('已构建内置运行时清单记录实际功能探针与浏览器',
           marker.get('packageCount') == 59 and {'qrcode', 'numpy'} <= set(marker.get('importProbe') or [])
           and marker.get('functionalProbe') == ['qrcode+Pillow PNG', 'numpy', 'bundled Chromium launch']
           and bool(browser_rel), f'browser={browser_rel}')

    url = 'https://h5.kugou.com/apps/loginQRCode/html/index.html?appid=1014&qrcode=synthetic-check'
    png = app.acct_qr_png(url)
    im = Image.open(__import__('io').BytesIO(png)).convert('RGB')
    im.load()
    colors = {c for _, c in im.getcolors(maxcolors=1000000)}
    ok('酷狗/网易云共用画码入口真实输出可解码的黑白 PNG',
       png.startswith(b'\x89PNG\r\n\x1a\n') and im.width == im.height and im.width >= 21 * 8
       and colors == {(0, 0, 0), (255, 255, 255)}, f'{im.size}, {len(png)} bytes')
    ok('Wallpaper Engine DXT 解码在 numpy 快路径可用',
       we_pkg._np is not None and int(we_pkg._np.__version__.split('.')[0]) == 2)
    got = we_pkg._dxt(bytes.fromhex('ffff000000000000'), 4, 4, 'dxt1')
    ok('DXT1 合成块走快路径并返回完整 RGBA 像素', bool(got) and got[1:] == (4, 4) and len(got[0]) == 64
       and len(set(got[0])) > 0, f'rgba={len(got[0])} bytes')

    bundled_root = TMP / 'fake-app'
    bundled_exe = make_fake_browser(bundled_root)
    explicit = TMP / 'explicit-browser.exe'
    explicit.write_bytes(b'MZ explicit')
    old_app_dir = app.APP_DIR
    old_dd_browser = os.environ.pop('DD_BROWSER', None)
    try:
        app.APP_DIR = str(bundled_root)
        chosen = app.find_browser()
        ok('主窗口优先选择完整包内置 Chromium，而非系统浏览器',
           os.path.normcase(chosen or '') == os.path.normcase(str(bundled_exe)), str(chosen))
        os.environ['DD_BROWSER'] = str(explicit)
        ok('DD_BROWSER 显式覆盖仍然优先', os.path.normcase(app.find_browser() or '') == os.path.normcase(str(explicit)))
    finally:
        app.APP_DIR = old_app_dir
        os.environ.pop('DD_BROWSER', None)
        if old_dd_browser is not None:
            os.environ['DD_BROWSER'] = old_dd_browser

    old_qwl_file = qq_web_login.__file__
    old_dd_music_browser = os.environ.pop('DD_MUSIC_BROWSER_EXE', None)
    try:
        qq_web_login.__file__ = str(bundled_root / 'qq_web_login.py')
        chosen = qq_web_login.find_chromium()
        ok('QQ 官方网页授权优先使用同一个包内 Chromium',
           os.path.normcase(chosen or '') == os.path.normcase(str(bundled_exe)), str(chosen))
        ok('官方网页授权仍支持显式 executable_path',
           os.path.normcase(qq_web_login.find_chromium(str(explicit)) or '') == os.path.normcase(str(explicit)))
    finally:
        qq_web_login.__file__ = old_qwl_file
        if old_dd_music_browser is not None:
            os.environ['DD_MUSIC_BROWSER_EXE'] = old_dd_music_browser
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print(f'ALL PASS: {len(checks)} checks')
