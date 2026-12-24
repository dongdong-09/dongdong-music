#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""冬冬音乐 v1.5.3 · Windows x64 双发行打包（完整版 / 精简版）。

把已构建的 Rust 主程序、官方便携 Python 3.14 与全部第三方依赖、内部 Python
兼容进程所需源码、Web 前端和随项目的 go-music-dl sidecar 放进干净目录，输出
可运行 zip 与 SHA-256 清单。zip 内的冬冬音乐.exe 不是独立程序，不另发裸 exe。

    python -X utf8 tools\\make_windows_release.py                 # 构建两种
    python -X utf8 tools\\make_windows_release.py --variant full  # 只内置浏览器版
    python -X utf8 tools\\make_windows_release.py --variant slim  # 只调用本机浏览器版

两种包都内置同一份 Python 3.14.11、59 个依赖（含 qrcode/numpy）和引擎：
  full（完整版）：另带 Playwright 匹配的 Chromium，目标机不需要预装浏览器。
  slim（精简版）：只从发行包剔除 python/playwright-browsers，保持包体小；要求目标机
                  已有 Google Chrome、Chromium 或 Microsoft Edge，QQ 官方网页授权也用
                  本机浏览器。不会把浏览器下载到用户目录。
解压根目录分别为 dongdong-music-1.5.3-full 与 dongdong-music-1.5.3-slim，避免混包。
构建前先运行 python -X utf8 tools\\build_python_runtime.py 生成完整运行时。
本脚本不读取用户 config/runtime/cache/歌单；发行配置从空白开始由程序补默认值。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from make_release import neutralize  # noqa: E402

GO_SHA256 = '3B0F0DFB178BD49E944072F7666B03514780A855311F22B14BF53A77F501A7BE'
BUNDLED_RUNTIME = ROOT / 'build' / 'python-embed' / 'runtime'
RUNTIME_FILES = (
    'app.py', 'desktop_lyrics.py', 'online_go.py', 'performance_probe.py', 'kugou_account.py', 'qq_playback.py', 'qq_web_login.py',
    'we_pkg.py', 'window_guard.py', 'icon.ico', 'requirements.txt', '首次运行.bat',
    'LICENSE', 'LICENSE-中文说明.md', 'README.md', '使用说明.md', 'CHANGELOG.md',
)
RUNTIME_DIRS = ('web', 'vendor')
GO_FILES = ('music-dl.exe', 'LICENSE', 'README.md', 'RELEASE-NOTES-v1.1.11.md', 'VERSION.txt')
TEXT_EXTS = {'.py', '.js', '.css', '.html', '.json', '.md', '.txt', '.ps1', '.bat'}
PRIVATE_PATTERNS = (
    (re.compile(r'wzq07', re.I), '本机用户名'),
    (re.compile(r'吴智祺'), '本机用户名(中文)'),
    (re.compile(r'"default_search_cookies"\s*:\s*"[^"]+"'), '登录 Cookie'),
)

START_BAT = """@echo off
setlocal
rem DongDong Music - start the packaged Rust desktop entry in the background.
set "ROOT=%~dp0"
set "EXE=%ROOT%冬冬音乐.exe"
if not exist "%EXE%" (
  echo DongDongMusic.exe was not found. Re-extract the complete zip.
  pause
  exit /b 1
)
start "" /D "%ROOT%" "%EXE%" --root="%ROOT%." --port=8765 %*
exit /b 0
"""

QUICKSTART = """冬冬音乐 v1.5.3 · Windows x64
================================

怎么启动（两种包都内置 Python 和全部依赖，按电脑情况选一种下载）
  发布页提供两种可独立运行的完整 zip，千万不要两个都下载：
  - 完整版 dongdong-music-1.5.3-x64-full.zip：约 505 MiB，另带完整 Chromium；
    不解压额外文件，不需要本机已有 Chrome/Edge，适合想解压即用或电脑没有浏览器。
  - 精简版 dongdong-music-1.5.3-x64-slim.zip：约 178 MiB，不含内置 Chromium；
    更省磁盘，但播放窗口和 QQ 官方网页授权要求本机已有 Chrome/Chromium/Edge。
  本包：@EDITION@
  ！！本软件没有可以单独运行的 exe，请全部解压下面这个 zip。
  1. 下载 @ZIP@，右键「全部解压缩」到可写的普通文件夹。
     不要直接在压缩包的预览窗口里双击 exe，也不要只把 exe 拖到桌面。
  2. 进入解压出的 @FOLDER@ 文件夹，直接双击「冬冬音乐.exe」即可。
     不需要安装 Python，不需要 pip，不需要双击「首次运行.bat」，也不需要联网安装依赖。
     已有实例时再次启动只会唤回窗口；第一次打开通常等几秒。
  3. 也可以双击「启动 冬冬音乐.bat」；彻底退出用托盘右键 →「退出冬冬音乐」或
     「停止 冬冬音乐.bat」。
  4. 如果弹出「无法启动」：请按中文提示处理，通常说明解压不完整或 python 文件夹
     被删除/安全软件隔离。完整重新解压一次，不要只复制 exe。程序不会静默消失。
     若仍失败，请把对话框末尾或 runtime 下的日志一起发给维护者。

包内已自带什么、仍依赖什么
   - 内置官方 Windows x64 便携 Python 3.14.11 与 59 个锁定的运行依赖（含 requests、
    Pillow、qrcode、numpy、musicdl、pystray、Playwright、ffmpeg/av、Node 驱动等），位于 python\\。
    只有这个完整包需要下载一次；不会在目标电脑安装 Python 或改动系统 Python 的包。
  - 启动、加载依赖、打开主界面都不需要联网，也没有首次 pip 安装等待。联网仅用于
    搜索音乐、播放/下载、账号授权、歌词/封面等在线功能。
  - 完整版窗口和 QQ 官方网页授权使用包内 Python 的 Playwright Chromium，无需预装
    Chrome/Edge，也无需另外运行 Playwright 浏览器下载。精简版不含 Chromium，
    两个功能使用本机已有的 Chrome/Chromium/Edge；两版都不需要系统 Python/pip。
  - 请保留整个解压目录（尤其 python\\、web\\、build\\go\\ 和 exe），不要只搬走 exe；
    移动整个文件夹后仍可直接启动，不必重新安装。
  - 保留「首次运行.bat」仅作高级备用修复：内置运行时就绪时它只校验并启动；
    只有内置运行时缺失/损坏时才会尝试用本机完整 Python 3.10+ 与联网安装 .venv。
    正常使用不需要它，也不需要系统预装 Python。

v1.5.3 更新摘要（含内置资源补齐、真实会员音质修复、启动诊断、登录入口恢复、封面与官方网页授权）
  - 修复用户实际扫码时报“本机画不出二维码（缺 qrcode 库）”：完整包现在内置
    qrcode 8.3.1 与 Pillow，并实际用内置解释器画码、编码 PNG、验证黑白像素；
    同时补齐 Wallpaper Engine 贴图解码加速库 numpy；两个发行包都包含这些库，
    登录二维码不再依赖用户机器的 Python 包。完整版另带匹配的 Chromium，精简版
    窗口/官方网页授权使用本机浏览器。
  - 此前单独发布的 dongdong-music-1.5.3-x64.exe 只是 Rust 外壳，缺少同一目录下的
    app.py、web 等完整文件，双击会静默退出；现已停止发布该裸 exe，只提供完整 zip。
    新外壳遇到文件不全、找不到 Python，或 Python 启动后因缺少依赖退出，都会显示
    中文错误对话框；新版两种完整包已内置便携 Python 3.14.11 和全部依赖，解压即用，
    无需先安装 Python 或联网跑首次安装。若内置文件缺失或损坏，对话框会提示完整重下。
  - 修复开机短暂断网后所有平台登录入口消失：QQ 资料刷新异常不再带倒整份账号状态；
    状态读不到仍可打开 QQ 官方网页授权、各平台扫码、重试或粘贴 Cookie，网络恢复后
    自动读回账号或未登录态，不误退登、不清缓存、不打断正在进行的登录。
  - 修复歌曲封面错配：封面代理地址带源图修订号，不再只按重启后会复用的临时 sid
    命中浏览器缓存；旧地址和回退源不缓存，换播放源仍保留最初选定的封面。
  - 恢复旧播放队列时丢弃失效的临时曲目地址、代理封面，保留已知原始封面和平台
    原生播放引用；点播时重新解析，平台曲目和普通搜索入队曲目都会刷新为实际封面。
  - 修复 QQ 音乐已登录会员有时只显示“普通账号”：账号页实时查询 VipLogin
    会员身份，不再用旧个人主页可能为 0 的 vipType 下结论；扫码与手动 Cookie
    登录保存标签时同样以实时结果为准，无需重新扫码。
  - 会员身份与可播音质分开：仅回复会员身份，不夸大成可用无损。探测失败或无
    已知结果时显示“会员权益校验中”，短时退避，不把会员误报为普通或匿名。
  - 扫码换票日志不再记录含访问令牌、刷新令牌的原始应答；账号登录成功日志
    也移除昵称、uin。升级无需重新扫码。
  - QQ 音乐新增「官方网页授权（推荐）」：应用打开隔离的官方网页窗口，用户
    在其中扫码确认，只保存这次真实浏览器会话；旧登录及备用扫码不自动改动。
  - 修复 QQ 会员档回退：续期改走官方音乐 LoginServer，正确新票走签名 EVkey，
    原曲保留 mid 直达核验；只有账号实际取得并通过完整流核验的档位才显示蓝色标签。
    新票轮换字段原子落盘，不重启播放。不同曲目权益不同，原曲被拒仍诚实回退。
  - 修复已展开账号列表的回退曲目每 3 秒重开并重复请求：只解析当前可见列表，
    每首每轮自动尝试一次。实测续期票取得无损/高品质流，应用代理完整无损流长度
    与权威大小吻合；界面可显示并点播实测档位，真实抽样的无权益曲目不冒充会员。
  - 官方网页授权使用 Playwright 驱动；完整版已内置匹配的 Chromium 与驱动，
    精简版、源码环境使用本机 Chrome/Chromium/Edge。

隐私与校验
  - 包内 config.json 是全新的最小配置，不含原机外观、歌单、账号或 Cookie；
    runtime、cache、下载目录和截图均未带入。
  - 发行包附带 go-music-dl 的 AGPL-3.0 许可、README 和版本记录，请保留。
  - 校验值与完整更新见 GitHub Release v1.5.3；更多说明见 README.md、CHANGELOG.md。
"""

VARIANTS = ('full', 'slim')
EDITION_LABELS = {
    'full': '完整版（内置 Chromium，无需本机浏览器）',
    'slim': '精简版（不含 Chromium，使用本机 Chrome/Chromium/Edge）',
}
QUICKSTART_EDITIONS = {
    'full': '完整版 · 内置 Chromium，无需预装浏览器',
    'slim': '精简版 · 不含 Chromium，需要本机已有 Chrome/Chromium/Edge',
}


def archive_names(version, variant):
    """返回 (zip 文件名, 解压根目录名)。两种包根目录不同，防止解压时混包。"""
    if variant not in VARIANTS:
        raise ValueError('unknown release variant: ' + str(variant))
    return f'dongdong-music-{version}-x64-{variant}.zip', f'dongdong-music-{version}-{variant}'


def runtime_copy_ignore(variant):
    """精简版只剔除外置浏览器目录，Python、59 包与所有驱动仍完整保留。"""
    patterns = ['__pycache__', '*.pyc', '*.pyo']
    if variant == 'slim':
        patterns.append('playwright-browsers')
    return shutil.ignore_patterns(*patterns)


def render_quickstart(version, variant):
    zip_name, folder = archive_names(version, variant)
    return (QUICKSTART.replace('@EDITION@', QUICKSTART_EDITIONS[variant])
            .replace('@ZIP@', zip_name).replace('@FOLDER@', folder))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def clean_doc(text: str) -> str:
    # neutralize() also handles the plain local path; cover JSON-escaped backslashes first.
    for old, new in (
        (r'D:\\吴智祺\\软件\\冬冬音乐', r'D:\\冬冬音乐'),
        ('D:/吴智祺/软件/冬冬音乐', 'D:/冬冬音乐'),
    ):
        text = text.replace(old, new)
    return neutralize(text)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out', default=str(ROOT / 'dist'), help='输出目录（默认 dist）')
    ap.add_argument('--variant', choices=('all',) + VARIANTS, default='all',
                    help='all=同时构建完整版和精简版（默认）；full=内置 Chromium；slim=使用本机浏览器')
    args = ap.parse_args(argv)
    out = Path(args.out).resolve()
    source = (ROOT / 'app.py').read_text(encoding='utf-8')
    match = re.search(r"APP_VERSION\s*=\s*'([^']+)'", source)
    if not match:
        raise SystemExit('无法从 app.py 读取 APP_VERSION')
    ver = match.group(1)
    if ver != '1.5.3':
        raise SystemExit(f'此发行脚本针对 1.5.3，当前源码版本为 {ver}')
    rust_exe = ROOT / 'build' / 'rust' / 'dd-music-rs.exe'
    if not rust_exe.is_file() or rust_exe.read_bytes()[:2] != b'MZ':
        raise SystemExit('缺少有效的 Rust 构建产物，请先运行 rust-backend/build.ps1')
    go_exe = ROOT / 'build' / 'go' / 'music-dl.exe'
    if not go_exe.is_file() or sha256(go_exe).upper() != GO_SHA256:
        raise SystemExit('build/go/music-dl.exe 缺失或不是预期的官方 v1.1.11 二进制')
    runtime_marker_path = BUNDLED_RUNTIME / '.dd-bundled-runtime.json'
    if not (BUNDLED_RUNTIME / 'python.exe').is_file() or not runtime_marker_path.is_file():
        raise SystemExit('缺少内置 Python 运行时，请先运行 python -X utf8 tools\\build_python_runtime.py')
    runtime_marker = json.loads(runtime_marker_path.read_text(encoding='utf-8'))
    if (runtime_marker.get('schema') != 1 or runtime_marker.get('kind') != 'dongdong-music-bundled-python'
            or runtime_marker.get('platform') != 'windows-x64' or runtime_marker.get('packageCount') != 59
            or not runtime_marker.get('browser', {}).get('relativeExecutable')):
        raise SystemExit('内置 Python 运行时清单无效或不完整，请重新运行 tools\\build_python_runtime.py')
    browser_exe = BUNDLED_RUNTIME / runtime_marker['browser']['relativeExecutable']
    if (not browser_exe.is_file() or browser_exe.stat().st_size < 1_000_000
            or not (browser_exe.parent / 'chrome.dll').is_file()):
        raise SystemExit('内置 Chromium 不完整，请重新运行 tools\\build_python_runtime.py')
    for rel in RUNTIME_FILES + tuple(f'build/go/{n}' for n in GO_FILES):
        if not (ROOT / rel).is_file():
            raise SystemExit(f'发行所需文件缺失: {rel}')

    variants = VARIANTS if args.variant == 'all' else (args.variant,)
    out.mkdir(parents=True, exist_ok=True)
    built_at = datetime.now().astimezone().isoformat(timespec='seconds')
    built_variants = {}
    artifacts = {}
    for variant in variants:
        zip_name, archive_root = archive_names(ver, variant)
        zip_path = out / zip_name
        outgoing = zip_path.with_suffix(zip_path.suffix + '.part')
        tmp_root = Path(tempfile.mkdtemp(prefix=f'dd-win-release-{variant}-'))
        stage = tmp_root / archive_root
        print(f'[{variant}] 暂存与打包 …', flush=True)
        try:
            stage.mkdir(parents=True)
            # Runtime source and assets: exact bytes from the tested tree.
            for rel in RUNTIME_FILES:
                dst = stage / rel
                if rel.endswith(('.md', '.txt')):
                    dst.write_text(clean_doc((ROOT / rel).read_text(encoding='utf-8')), encoding='utf-8', newline='\n')
                else:
                    shutil.copy2(ROOT / rel, dst)
            for name in RUNTIME_DIRS:
                shutil.copytree(ROOT / name, stage / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.log'))
            # 同一份经构建器验证的运行时。slim 只省掉外置浏览器目录，其余不删改。
            shutil.copytree(BUNDLED_RUNTIME, stage / 'python', ignore=runtime_copy_ignore(variant))
            staged_python = stage / 'python'
            staged_marker_path = staged_python / '.dd-bundled-runtime.json'
            staged_marker = json.loads(staged_marker_path.read_text(encoding='utf-8'))
            if variant == 'full':
                bundled_exe = staged_python / runtime_marker['browser']['relativeExecutable']
                if (not bundled_exe.is_file() or bundled_exe.stat().st_size < 1_000_000
                        or not (bundled_exe.parent / 'chrome.dll').is_file()):
                    raise SystemExit('完整版内置 Chromium 复制不完整，请重新运行构建器')
                staged_marker.update({'variant': 'full', 'browserBundled': True})
                browser_fields = {'browserBundled': True, 'browserMode': 'bundled', 'browser': runtime_marker['browser']}
                architecture = ('Rust entry + bundled Python 3.14.11 compatibility worker with all dependencies + '
                                'bundled Chromium + go-music-dl sidecar')
            else:
                if (staged_python / 'playwright-browsers').exists():
                    raise SystemExit('精简版不应包含 playwright-browsers 目录')
                for pkg in ('qrcode', 'numpy'):
                    if not (staged_python / 'Lib' / 'site-packages' / pkg / '__init__.py').is_file():
                        raise SystemExit(f'精简版仍须包含内置依赖: {pkg}')
                staged_marker.update({'variant': 'slim', 'browserBundled': False})
                staged_marker.pop('browser', None)
                staged_marker['functionalProbe'] = ['qrcode+Pillow PNG', 'numpy']
                browser_fields = {
                    'browserBundled': False, 'browserMode': 'system',
                    'browserRequirement': 'Installed Google Chrome, Chromium, or Microsoft Edge',
                }
                architecture = ('Rust entry + bundled Python 3.14.11 compatibility worker with all dependencies + '
                                'system-installed Chromium/Chrome/Edge + go-music-dl sidecar')
            staged_marker_path.write_text(json.dumps(staged_marker, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')

            go_stage = stage / 'build' / 'go'
            go_stage.mkdir(parents=True)
            for name in GO_FILES:
                shutil.copy2(ROOT / 'build' / 'go' / name, go_stage / name)
            (stage / 'tools').mkdir()
            shutil.copy2(ROOT / 'tools' / 'stop.ps1', stage / 'tools' / 'stop.ps1')
            shutil.copy2(ROOT / 'tools' / 'first_run.py', stage / 'tools' / 'first_run.py')
            # Fresh, non-personal config. Programs merge their defaults for missing keys.
            (stage / 'config.json').write_text(json.dumps({'save_dir': '下载'}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
            exe_name = '冬冬音乐.exe'
            shutil.copy2(rust_exe, stage / exe_name)
            (stage / '启动 冬冬音乐.bat').write_bytes(START_BAT.replace('\n', '\r\n').encode('gbk'))
            (stage / '停止 冬冬音乐.bat').write_bytes((ROOT / '停止 冬冬音乐.bat').read_bytes())
            # ASCII-only batch with CRLF avoids cmd/PowerShell code-page ambiguity; Python prints Chinese UI.
            (stage / '首次运行.bat').write_bytes((ROOT / '首次运行.bat').read_text(encoding='ascii').replace('\n', '\r\n').encode('ascii'))
            (stage / '先看我.txt').write_bytes(b'\xef\xbb\xbf' + render_quickstart(ver, variant).replace('\n', '\r\n').encode('utf-8'))
            manifest = {
                'product': '冬冬音乐', 'version': ver, 'variant': variant, 'edition': EDITION_LABELS[variant],
                'platform': 'windows-x64', 'builtAt': built_at, 'entry': exe_name, 'architecture': architecture,
                'pythonBundled': True, 'pythonRuntimeDirectory': 'python', 'pythonVersion': runtime_marker['pythonVersion'],
                'pythonPackagesLocked': runtime_marker['packageCount'], 'pythonSourceSha256': runtime_marker['sourceSha256'],
                **browser_fields,
                'firstRunRequired': False, 'fallbackRepair': '首次运行.bat', 'localVenv': '.venv',
                'rustExeSha256': sha256(stage / exe_name), 'rustExeBytes': (stage / exe_name).stat().st_size,
                'goMusicDlVersion': 'v1.1.11', 'goMusicDlSha256': GO_SHA256,
            }
            (stage / 'release-manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')

            # Privacy boundary: generated docs/scripts and clean config only; never read user config/runtime.
            bad = []
            for p in stage.rglob('*'):
                if p.is_file() and p.suffix.lower() in TEXT_EXTS:
                    txt = p.read_text(encoding='utf-8', errors='replace')
                    for rx, what in PRIVATE_PATTERNS:
                        if rx.search(txt):
                            bad.append(f'{p.relative_to(stage)} [{what}]')
            cfg = json.loads((stage / 'config.json').read_text(encoding='utf-8'))
            if set(cfg) != {'save_dir'} or cfg['save_dir'] != '下载':
                bad.append('config.json 不是全新发行配置')
            if bad:
                raise SystemExit('发行隐私检查失败: ' + ', '.join(bad))

            files = sorted(p for p in stage.rglob('*') if p.is_file())
            with zipfile.ZipFile(outgoing, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                for p in files:
                    arc = f'{archive_root}/' + p.relative_to(stage).as_posix()
                    z.write(p, arc)
            with zipfile.ZipFile(outgoing) as z:
                names = z.namelist()
                if z.testzip() is not None or len(names) != len(files) or not all(n.startswith(archive_root + '/') for n in names):
                    raise SystemExit('发行 zip 自检失败')
            os.replace(outgoing, zip_path)
            # 兼容旧输出目录：只发布两种可运行完整包，不保留旧单包名或误导性的裸启动器。
            (out / f'dongdong-music-{ver}-x64.exe').unlink(missing_ok=True)
            (out / f'dongdong-music-{ver}-x64-exe.zip').unlink(missing_ok=True)
            artifact = {'bytes': zip_path.stat().st_size, 'sha256': sha256(zip_path)}
            artifacts[zip_name] = {'variant': variant, **artifact}
            built_variants[variant] = {
                **manifest, 'files': len(files), 'uncompressedBytes': sum(p.stat().st_size for p in files),
                'artifact': {'name': zip_name, **artifact},
            }
            print(f'  {len(files)} 个文件，解压后 {built_variants[variant]["uncompressedBytes"] / 1048576:.2f} MiB；'
                  f'隐私扫描与 ZIP CRC 自检通过；{artifact["bytes"]:,} 字节；SHA-256 {artifact["sha256"]}')
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)

    report = {
        'schema': 2, 'product': '冬冬音乐', 'version': ver, 'platform': 'windows-x64', 'builtAt': built_at,
        'pythonBundled': True, 'pythonVersion': runtime_marker['pythonVersion'],
        'pythonPackagesLocked': runtime_marker['packageCount'], 'pythonSourceSha256': runtime_marker['sourceSha256'],
        'goMusicDlVersion': 'v1.1.11', 'goMusicDlSha256': GO_SHA256,
        'variants': built_variants, 'artifacts': artifacts,
    }
    report_path = out / f'release-manifest-{ver}.json'
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'冬冬音乐 v{ver} · Windows x64 · 已构建 {", ".join(variants)}')
    for name, info in artifacts.items():
        print(f'{out / name}\n  [{info["variant"]}] {info["bytes"]:,} 字节  SHA-256 {info["sha256"]}')
    print(f'清单 {report_path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
