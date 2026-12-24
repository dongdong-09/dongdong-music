#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""冬冬音乐的启动校验，以及（仅在需要修复时）创建独立 .venv 的备用安装器。

新版完整发行包已经内置 python\\ 和全部依赖，正常使用不需要运行本脚本。由
「首次运行.bat」调用时，先校验内置运行时，就绪则直接打开播放器；只有内置
运行时缺失或不完整时才用本机完整 Python 在 .venv 中安装 requirements.txt。
不会向 PATH 或全局 Python 安装包。手动调用：

    python -X utf8 tools\\first_run.py
    python -X utf8 tools\\first_run.py --no-launch
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REQUIREMENTS = ROOT / 'requirements.txt'
VENV_DIR = ROOT / '.venv'
PIP_CACHE = ROOT / 'runtime' / 'pip-cache'
STAMP_NAME = '.ddmusic-deps.json'
STAMP_SCHEMA = 1
MIN_PYTHON = (3, 10)
TUNA_INDEX = 'https://pypi.tuna.tsinghua.edu.cn/simple'
CHECK_CODE = (
    "import importlib\n"
    "for name in ('requests', 'PIL', 'musicdl', 'pystray', 'playwright', 'qrcode', 'numpy'):\n"
    "    importlib.import_module(name)\n"
)


def say(text=''):
    print(text, flush=True)


def fail(text, code=1):
    say('\n[未完成] ' + text)
    return code


def sha256_file(path):
    h = hashlib.sha256()
    with path.open('rb') as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def venv_python(env_dir):
    if os.name == 'nt':
        return env_dir / 'Scripts' / 'python.exe'
    return env_dir / 'bin' / 'python'


def sanitized_env():
    """隔离外部 pip 重定向/PYTHONPATH，确保装进并验证的是本目录的 .venv。"""
    env = os.environ.copy()
    for key in ('PYTHONHOME', 'PYTHONPATH', 'PIP_USER', 'PIP_TARGET', 'PIP_PREFIX',
                'PIP_ROOT', 'VIRTUAL_ENV'):
        env.pop(key, None)
    env['PYTHONUTF8'] = '1'
    env['PIP_DISABLE_PIP_VERSION_CHECK'] = '1'
    return env


def run_checked(args, env, capture=False, timeout=None):
    try:
        return subprocess.run(args, cwd=str(ROOT), env=env, timeout=timeout,
                              stdout=subprocess.PIPE if capture else None,
                              stderr=subprocess.STDOUT if capture else None)
    except (OSError, subprocess.SubprocessError) as err:
        say(f'无法执行 {args[0]}: {err}')
        return None


def dependencies_import(py, env):
    """只做导入探针；失败时不把子进程 traceback 当作安装失败的全部说明。"""
    p = run_checked([str(py), '-X', 'utf8', '-c', CHECK_CODE], env, capture=True, timeout=90)
    return p is not None and p.returncode == 0, (p.stdout or b'') if p is not None else b''


def already_ready(py, env, stamp_path, req_sha):
    try:
        stamp = json.loads(stamp_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    if not isinstance(stamp, dict) or stamp.get('schema') != STAMP_SCHEMA:
        return False
    if stamp.get('requirementsSha256') != req_sha:
        return False
    ok, _ = dependencies_import(py, env)
    return ok


def create_venv(env):
    say(f'基础解释器：{sys.executable}')
    say(f'独立环境目录：{VENV_DIR}')
    if VENV_DIR.exists() and not (VENV_DIR / 'pyvenv.cfg').is_file():
        return fail(f'{VENV_DIR} 已存在但不是冬冬音乐创建的虚拟环境。请把它改名或移走后再运行。', 2)
    args = [sys.executable, '-m', 'venv']
    if VENV_DIR.exists():
        args.append('--clear')
    args.append(str(VENV_DIR))
    say('[1/3] 创建独立 Python 环境（不会改动系统 Python 已有的包）…')
    p = run_checked(args, env)
    py = venv_python(VENV_DIR)
    if p is None or p.returncode != 0 or not py.is_file():
        return fail(
            '无法创建虚拟环境。请使用 python.org 的完整 Python 3.10 或更高版本'
            '（需要自带 venv 和 pip，不能是精简嵌入版）。安装时勾选 '
            '"Add python.exe to PATH"，然后重新双击「首次运行.bat」。', 2)
    return 0


def install_check(py, env):
    say('[2/3] 安装 requirements.txt 中的依赖。首次需要联网，可能要几分钟，请勿关闭窗口…')
    override = os.environ.get('DD_PIP_INDEX_URL', '').strip()
    tuna = os.environ.get('DD_PIP_TUNA_URL', TUNA_INDEX).strip()
    sources = []
    if override:
        sources.append(('指定的 pip 源', ['--index-url', override]))
    else:
        sources.append(('pip 默认源（PyPI 或本机 pip 配置）', []))
        if tuna:
            sources.append(('清华 PyPI 镜像', ['--index-url', tuna]))
    # 不使用用户全局 pip 缓存：它可能属于管理员/其他 Python 而不可写，导致安装半途失败。
    # 放在解压目录 runtime 下既隔离又能让换镜像重试复用已下载的缓存。
    base = [str(py), '-m', 'pip', 'install', '--cache-dir', str(PIP_CACHE),
            '--disable-pip-version-check', '--no-input',
            '--progress-bar', 'off', '--retries', '2', '--timeout', '30',
            '--prefer-binary', '-r', str(REQUIREMENTS)]
    for label, extra in sources:
        say(f'  当前使用：{label}')
        p = run_checked(base + extra, env)
        if p is not None and p.returncode == 0:
            break
        say(f'  这个源未完成安装（退出码 {getattr(p, "returncode", "未知")}），将保留已下载缓存尝试下一个源。')
    else:
        return fail(
            '依赖没有安装成功。请检查网络、代理或磁盘空间后，重新双击「首次运行.bat」；'
            '已下载的包会复用。若公司网络只能访问内部镜像，可设置 DD_PIP_INDEX_URL '
            '为可用源再运行。', 3)

    say('[3/3] 验证依赖能实际导入，并检查依赖关系…')
    ok, output = dependencies_import(py, env)
    if not ok:
        tail = output.decode('utf-8', errors='replace').strip().splitlines()[-8:]
        if tail:
            say('\n'.join(tail))
        return fail('依赖文件装完了，但导入验证失败。请把上面的错误发给维护者，并重新运行「首次运行.bat」。', 4)
    chk = run_checked([str(py), '-m', 'pip', 'check'], env, capture=True, timeout=60)
    if chk is None or chk.returncode != 0:
        if chk is not None and chk.stdout:
            say(chk.stdout.decode('utf-8', errors='replace').strip()[:1800])
        return fail('依赖版本有冲突，pip check 未通过。请重新运行「首次运行.bat」；仍然失败请把此窗口内容发给维护者。', 5)
    # 成功后才清理安装缓存；失败时保留，重新双击会从已有下载继续。
    shutil.rmtree(PIP_CACHE, ignore_errors=True)
    return 0


def launch_player(py, env):
    return _launch_player(py, env, bundled=False)


def _launch_player(py, env, bundled=False):
    exe = ROOT / '冬冬音乐.exe'
    if not exe.is_file():
        exe = ROOT / 'build' / 'rust' / 'dd-music-rs.exe'
    if not exe.is_file():
        return fail('找不到「冬冬音乐.exe」。请重新下载并完整解压发行 zip，不要只拖出 exe。', 6)
    child_env = env.copy()
    child_env['DD_PYTHON'] = str(py)
    flags = getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
    try:
        p = subprocess.Popen([str(exe), f'--root={ROOT}'], cwd=str(ROOT), env=child_env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             close_fds=True, creationflags=flags)
    except OSError as err:
        return fail(f'依赖已就绪，但无法启动播放器：{err}', 7)
    time.sleep(1.2)
    code = p.poll()
    if code is not None:
        say(f'启动器已提前退出（代码 {code}）。若桌面上有「无法启动」对话框，请按其中的提示处理；')
        say(f'也可查看 {ROOT / "runtime"} 下的日志。')
        return 7
    if bundled:
        say(f'\n内置运行环境已就绪，播放器已启动（进程 {p.pid}）。首次打开可能需要几秒。')
    else:
        say(f'\n安装完成，播放器已启动（进程 {p.pid}）。首次打开可能需要几秒。')
    say('以后直接双击「冬冬音乐.exe」即可；遇到启动失败会显示中文原因，不再静默退出。')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description='冬冬音乐启动校验与备用环境修复')
    ap.add_argument('--no-launch', action='store_true', help='只准备环境，不自动打开播放器（自动化验收用）')
    ap.add_argument('--bundled-only', action='store_true', help='只校验发行包内置运行时；未就绪返回 8，不改建 .venv（批处理内部用）')
    args = ap.parse_args(argv)
    if sys.version_info < MIN_PYTHON:
        return fail(f'需要 Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 或更高版本，当前是 {sys.version.split()[0]}。'
                    '请安装较新的完整版 Python 后重试。', 2)
    for required in (REQUIREMENTS, ROOT / 'app.py', ROOT / 'web' / 'app.js'):
        if not required.is_file():
            return fail(f'缺少完整包文件：{required.name}。请重新下载发行 zip 并「全部解压缩」，不要只拖出 exe。', 2)
    say('冬冬音乐 · 首次运行环境准备')
    say('=' * 46)
    env = sanitized_env()
    req_sha = sha256_file(REQUIREMENTS)
    bundled = ROOT / 'python' / 'python.exe'
    if bundled.is_file():
        ok, _ = dependencies_import(bundled, env)
        if ok:
            say('检测到本发行包已内置完整 Python 和全部依赖，无需安装或联网。')
            if args.no_launch:
                say('[--no-launch] 内置运行时已就绪，跳过启动播放器。')
                return 0
            return _launch_player(bundled, env, bundled=True)
        if args.bundled_only:
            say('内置运行环境未通过导入校验，将尝试用本机完整 Python 创建备用环境。')
            return 8
    elif args.bundled_only:
        say('没有找到内置 python\\python.exe，将尝试用本机完整 Python 创建备用环境。')
        return 8
    py = venv_python(VENV_DIR)
    stamp_path = VENV_DIR / STAMP_NAME
    if py.is_file() and already_ready(py, env, stamp_path, req_sha):
        say('检测到本目录的独立环境已安装完成，不会重复下载。')
    else:
        rc = create_venv(env)
        if rc:
            return rc
        rc = install_check(py, env)
        if rc:
            return rc
        stamp = {
            'schema': STAMP_SCHEMA, 'requirementsSha256': req_sha,
            'pythonVersion': sys.version.split()[0], 'installedAt': time.strftime('%Y-%m-%d %H:%M:%S'),
        }
        stamp_path.write_text(json.dumps(stamp, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        say('依赖安装并校验完成，已记录环境标记。')
    if args.no_launch:
        say('[--no-launch] 已跳过启动播放器。')
        return 0
    return launch_player(py, env)


if __name__ == '__main__':
    raise SystemExit(main())
