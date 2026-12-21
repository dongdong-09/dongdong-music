#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""冬冬音乐 v1.5.0 · Windows x64 当前架构发行打包。

把已构建的 Rust 主程序、内部 Python 兼容进程所需源码、Web 前端和随项目的
go-music-dl sidecar 放进干净目录，输出完整 zip、独立 Rust exe 与 SHA-256 清单。

    python -X utf8 tools\\make_windows_release.py
    python -X utf8 tools\\make_windows_release.py --out dist

这是混合架构发行包：目标机仍需可用的 python + requirements.txt 依赖及
Chromium/Chrome（或 Edge）。不是旧 PyInstaller 的免 Python 单文件包。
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
RUNTIME_FILES = (
    'app.py', 'desktop_lyrics.py', 'online_go.py', 'performance_probe.py',
    'we_pkg.py', 'window_guard.py', 'icon.ico', 'requirements.txt',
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

QUICKSTART = """冬冬音乐 v1.5.0 · Windows x64
================================

怎么启动
  1. 先把整个 zip 解压到一个可写的普通文件夹，不要只拖出 exe。
  2. 双击「冬冬音乐.exe」，或双击「启动 冬冬音乐.bat」。
  3. 等约两秒会打开播放器窗口；再次启动只会唤回已有窗口。
  4. 彻底退出：托盘右键 →「退出冬冬音乐」，或双击「停止 冬冬音乐.bat」。

运行前提（这是混合架构，不是免安装依赖的单文件包）
  - Windows x64。
  - 本机 PATH 中有可用的 Python 3；也可以设 DD_PYTHON 指向解释器。
  - 已安装 requirements.txt 的依赖：python -m pip install -r requirements.txt
  - 已安装 Chromium 或 Google Chrome；都没有时兼容回退 Microsoft Edge。
  - Rust 主程序负责窗口、托盘、本地接口和兼容进程托管；在线解析、下载、
    账号与桌面歌词等仍由包内 Python 兼容进程和 go-music-dl 完成。

v1.5.0 更新摘要（相较 v1.4.2）
  - 已登录平台账号的会员权益由官方引擎按当前 Cookie 实测，不再只信历史 vipType。
    实测有 QQ/网易云/酷狗会员时，原始会员源自动请求该账号实际可用的最高音质；
    点播/下载非会员源的歌曲会先直接找时长相容的会员平台，再按 QQ→网易云→酷狗
    的稳定顺序选择，歌单/收藏重开同样优先。普通账号与原回退链保持不变。
  - 歌名、歌手、真实时长、完整非试听仍是硬条件；会员候选不合格不会拿来顶替。
    手动指定播放源不会被自动换走，但手动切到会员平台时同样使用会员档。
    下载复用解析后的真实来源与同一音质参数；退出/切号后随 sidecar 重载失效。
  - 设置新增 vip_source_priority（默认开启）；关闭或探测失败时保守按普通账号。
    /api/vip-source 只返回经实测的启用平台标签，不含账号资料或 Cookie。

隐私与校验
  - 包内 config.json 是全新的最小配置，不含原机外观、歌单、账号或 Cookie；
    runtime、cache、下载目录和截图均未带入。
  - 发行包附带 go-music-dl 的 AGPL-3.0 许可、README 和版本记录，请保留。
  - 校验值与完整更新见 GitHub Release v1.5.0；更多说明见 README.md、CHANGELOG.md。
"""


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
    args = ap.parse_args(argv)
    out = Path(args.out).resolve()
    source = (ROOT / 'app.py').read_text(encoding='utf-8')
    match = re.search(r"APP_VERSION\s*=\s*'([^']+)'", source)
    if not match:
        raise SystemExit('无法从 app.py 读取 APP_VERSION')
    ver = match.group(1)
    if ver != '1.5.0':
        raise SystemExit(f'此发行脚本针对 1.5.0，当前源码版本为 {ver}')
    rust_exe = ROOT / 'build' / 'rust' / 'dd-music-rs.exe'
    if not rust_exe.is_file() or rust_exe.read_bytes()[:2] != b'MZ':
        raise SystemExit('缺少有效的 Rust 构建产物，请先运行 rust-backend/build.ps1')
    go_exe = ROOT / 'build' / 'go' / 'music-dl.exe'
    if not go_exe.is_file() or sha256(go_exe).upper() != GO_SHA256:
        raise SystemExit('build/go/music-dl.exe 缺失或不是预期的官方 v1.1.11 二进制')
    for rel in RUNTIME_FILES + tuple(f'build/go/{n}' for n in GO_FILES):
        if not (ROOT / rel).is_file():
            raise SystemExit(f'发行所需文件缺失: {rel}')

    tmp_root = Path(tempfile.mkdtemp(prefix='dd-win-release-'))
    stage = tmp_root / f'dongdong-music-{ver}'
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
        go_stage = stage / 'build' / 'go'
        go_stage.mkdir(parents=True)
        for name in GO_FILES:
            shutil.copy2(ROOT / 'build' / 'go' / name, go_stage / name)
        (stage / 'tools').mkdir()
        shutil.copy2(ROOT / 'tools' / 'stop.ps1', stage / 'tools' / 'stop.ps1')
        # Fresh, non-personal config. Programs merge their defaults for missing keys.
        (stage / 'config.json').write_text(json.dumps({'save_dir': '下载'}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        exe_name = '冬冬音乐.exe'
        shutil.copy2(rust_exe, stage / exe_name)
        (stage / '启动 冬冬音乐.bat').write_bytes(START_BAT.replace('\n', '\r\n').encode('gbk'))
        (stage / '停止 冬冬音乐.bat').write_bytes((ROOT / '停止 冬冬音乐.bat').read_bytes())
        (stage / '先看我.txt').write_bytes(b'\xef\xbb\xbf' + QUICKSTART.replace('\n', '\r\n').encode('utf-8'))
        manifest = {
            'product': '冬冬音乐', 'version': ver, 'platform': 'windows-x64', 'builtAt': datetime.now().astimezone().isoformat(timespec='seconds'),
            'entry': exe_name, 'architecture': 'Rust entry + Python compatibility worker + go-music-dl sidecar; requires Python deps and Chromium/Chrome',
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

        out.mkdir(parents=True, exist_ok=True)
        zip_path = out / f'dongdong-music-{ver}-x64-exe.zip'
        part_zip = out / (zip_path.name + '.part')
        files = sorted(p for p in stage.rglob('*') if p.is_file())
        with zipfile.ZipFile(part_zip, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for p in files:
                arc = f'dongdong-music-{ver}/' + p.relative_to(stage).as_posix()
                z.write(p, arc)
        with zipfile.ZipFile(part_zip) as z:
            if z.testzip() is not None or len(z.namelist()) != len(files):
                raise SystemExit('发行 zip 自检失败')
        os.replace(part_zip, zip_path)
        raw_exe = out / f'dongdong-music-{ver}-x64.exe'
        shutil.copy2(stage / exe_name, raw_exe)
        report = {
            **manifest, 'files': len(files), 'uncompressedBytes': sum(p.stat().st_size for p in files),
            'artifacts': {
                zip_path.name: {'bytes': zip_path.stat().st_size, 'sha256': sha256(zip_path)},
                raw_exe.name: {'bytes': raw_exe.stat().st_size, 'sha256': sha256(raw_exe)},
            },
        }
        report_path = out / f'release-manifest-{ver}.json'
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(f'冬冬音乐 v{ver} · Windows x64')
        print(f'暂存 {len(files)} 个文件，解压后 {report["uncompressedBytes"] / 1048576:.2f} MB；隐私扫描通过，ZIP CRC 自检通过')
        for name, info in report['artifacts'].items():
            print(f'{out / name}\n  {info["bytes"]:,} 字节  SHA-256 {info["sha256"]}')
        print(f'清单 {report_path}')
        return 0
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == '__main__':
    raise SystemExit(main())
