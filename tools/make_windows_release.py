#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""冬冬音乐 v1.5.3 · Windows x64 当前架构发行打包。

把已构建的 Rust 主程序、内部 Python 兼容进程所需源码、Web 前端和随项目的
go-music-dl sidecar 放进干净目录，只输出可完整运行的 zip 与 SHA-256 清单。
zip 内的冬冬音乐.exe 不是独立程序，单独拿走无法运行，因此不再另发裸 exe 资产。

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

怎么启动（新电脑第一次先运行依赖安装）
  ！！本软件没有可以单独运行的 exe。发布页只提供完整 zip。
  1. 下载 dongdong-music-1.5.3-x64-exe.zip，右键「全部解压缩」到可写的普通文件夹。
     不要直接在压缩包的预览窗口里双击 exe，也不要只把 exe 拖到桌面。
  2. 进入解压出的 dongdong-music-1.5.3 文件夹。第一次使用请双击「首次运行.bat」：
     - 它会在本文件夹创建独立的 .venv 环境，并安装 requirements.txt 的依赖；
     - 第一次需要联网，可能要几分钟；不用管理员权限，也不会改动你系统 Python
       里已有的其他包，或向全局环境安装东西；
     - 安装并校验成功后会自动打开播放器，之后不必每次再点它。
  3. 以后直接双击「冬冬音乐.exe」，也可以双击「启动 冬冬音乐.bat」。
     已有实例时再次启动只会唤回窗口；第一次打开通常等几秒。
  4. 彻底退出：托盘右键 →「退出冬冬音乐」，或双击「停止 冬冬音乐.bat」。
  5. 若 exe 弹出「无法启动」：按中文提示操作。文件不全会让你完整解压；缺少
     Python 或依赖会提示安装 Python 3.10+／双击「首次运行.bat」。不会再静默消失。
     如果反馈“已安装依赖仍打不开”，请把对话框末尾或 runtime 下的日志一起发给维护者。

运行前提（这是混合架构，不是免安装依赖的单文件包）
  - Windows x64，以及可用的 Chromium / Google Chrome（都没有时回退 Microsoft Edge）。
  - 本机需要有一个完整的 Python 3.10 或更高版本（python.org 安装包，含 venv/pip）。
    不需要预先手工安装 requests、musicdl 等依赖，交给「首次运行.bat」即可。
    安装基础 Python 时建议勾选 Add python.exe to PATH；已有的 Python 也可由 py 启动器找到。
  - 独立环境放在解压目录的 .venv；不要只把 exe 搬走。移动整个文件夹后如果换电脑或
    环境失效，再双击「首次运行.bat」即可检查和重建本目录环境。
  - 在线解析、下载、账号与桌面歌词由包内 Python 兼容进程和 go-music-dl 完成。

v1.5.3 更新摘要（含真实会员音质修复、启动诊断、登录入口恢复、封面与官方网页授权）
  - 此前单独发布的 dongdong-music-1.5.3-x64.exe 只是 Rust 外壳，缺少同一目录下的
    app.py、web 等完整文件，双击会静默退出；现已停止发布该裸 exe，只提供完整 zip。
    新外壳遇到文件不全、找不到 Python，或 Python 启动后因缺少依赖退出，都会显示
    中文错误对话框；缺失依赖时直接提示双击本包里的「首次运行.bat」自动安装。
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
  - 官方网页授权需新增依赖 playwright（已列在 requirements.txt），使用本机
    Chrome/Edge 即可，不需要额外下载 Playwright 浏览器。

隐私与校验
  - 包内 config.json 是全新的最小配置，不含原机外观、歌单、账号或 Cookie；
    runtime、cache、下载目录和截图均未带入。
  - 发行包附带 go-music-dl 的 AGPL-3.0 许可、README 和版本记录，请保留。
  - 校验值与完整更新见 GitHub Release v1.5.3；更多说明见 README.md、CHANGELOG.md。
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
    if ver != '1.5.3':
        raise SystemExit(f'此发行脚本针对 1.5.3，当前源码版本为 {ver}')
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
        shutil.copy2(ROOT / 'tools' / 'first_run.py', stage / 'tools' / 'first_run.py')
        # Fresh, non-personal config. Programs merge their defaults for missing keys.
        (stage / 'config.json').write_text(json.dumps({'save_dir': '下载'}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        exe_name = '冬冬音乐.exe'
        shutil.copy2(rust_exe, stage / exe_name)
        (stage / '启动 冬冬音乐.bat').write_bytes(START_BAT.replace('\n', '\r\n').encode('gbk'))
        (stage / '停止 冬冬音乐.bat').write_bytes((ROOT / '停止 冬冬音乐.bat').read_bytes())
        # ASCII-only batch with CRLF avoids cmd/PowerShell code-page ambiguity; Python prints Chinese UI.
        (stage / '首次运行.bat').write_bytes((ROOT / '首次运行.bat').read_text(encoding='ascii').replace('\n', '\r\n').encode('ascii'))
        (stage / '先看我.txt').write_bytes(b'\xef\xbb\xbf' + QUICKSTART.replace('\n', '\r\n').encode('utf-8'))
        manifest = {
            'product': '冬冬音乐', 'version': ver, 'platform': 'windows-x64', 'builtAt': datetime.now().astimezone().isoformat(timespec='seconds'),
            'entry': exe_name, 'architecture': 'Rust entry + Python compatibility worker + go-music-dl sidecar; requires Python deps and Chromium/Chrome',
            'pythonMin': '3.10', 'firstRun': '首次运行.bat', 'localVenv': '.venv',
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
        # 兼容旧输出目录：不再保留名为“独立 exe”的裸启动器，防止误上传与误下载。
        (out / f'dongdong-music-{ver}-x64.exe').unlink(missing_ok=True)
        report = {
            **manifest, 'files': len(files), 'uncompressedBytes': sum(p.stat().st_size for p in files),
            'artifacts': {
                zip_path.name: {'bytes': zip_path.stat().st_size, 'sha256': sha256(zip_path)},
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
