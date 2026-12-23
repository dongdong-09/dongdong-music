# -*- coding: utf-8 -*-
"""发行启动器诊断回归：单独复制 exe 或缺少 Python 时，必须快速失败并给出可执行的中文原因。

运行：python -X utf8 tools\\test_launcher_diagnostics.py
使用当前已构建的 build/rust/dd-music-rs.exe 和临时目录；DD_NO_ERROR_DIALOG 只用于
自动化不弹模态框，正常双击的错误对话框另由人工/界面验收确认窗口存在。
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / 'build' / 'rust' / 'dd-music-rs.exe'
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-launcher-check-'))


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def base_env():
    env = os.environ.copy()
    env['DD_NO_ERROR_DIALOG'] = '1'
    env.pop('DD_PYTHON', None)
    return env


def run(exe, args, cwd, env):
    return subprocess.run([str(exe), *args], cwd=str(cwd), env=env, capture_output=True,
                          timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


checks = []


def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    checks.append(name)
    print(f'[PASS] {name}' + (f' — {detail}' if detail else ''))


try:
    if not EXE.is_file():
        raise SystemExit(f'缺少启动器构建产物: {EXE}')

    # 场景一：只把 exe 放在空目录（等价于从裸资产下载或从 zip 里单拖出 exe）。
    alone = TMP / 'alone'
    alone.mkdir()
    single = alone / '冬冬音乐.exe'
    shutil.copy2(EXE, single)
    p = run(single, [], alone, base_env())
    err = p.stderr.decode('utf-8', errors='replace')
    ok('单独复制 exe 会快速失败，不再只写不可见 stderr 后静默消失',
       p.returncode == 1 and not p.stdout.strip() and '找不到完整的程序文件' in err, f'rc={p.returncode}')
    ok('错误说明指向完整解压发行 zip 并保留冬冬音乐.exe 与配套文件同目录',
       all(x in err for x in ('整个解压', '冬冬音乐.exe', '启动 冬冬音乐.bat', 'web/app.js', 'app.py')), err[:180])

    # 场景二：文件结构存在，但本机找不到 Python；带界面启动不能继续悄悄常驻后台。
    root = TMP / 'root'
    (root / 'web').mkdir(parents=True)
    (root / 'web' / 'app.js').write_text('// fixture\n', encoding='utf-8')
    (root / 'app.py').write_text('# fixture\n', encoding='utf-8')
    env = base_env()
    env['DD_PYTHON'] = str(TMP / 'missing' / 'python.exe')
    port, wport = free_port(), free_port()
    p2 = run(EXE, [f'--root={root}', f'--port={port}', f'--worker-port={wport}'], root, env)
    err2 = p2.stderr.decode('utf-8', errors='replace')
    ok('找不到 Python 的带界面启动立即以非零退出，不冒充正常运行',
       p2.returncode == 1 and '没有可用的 Python 3' in err2, f'rc={p2.returncode}')
    ok('缺少 Python 的提示给出 PATH / DD_PYTHON 两种处理与日志路径',
       all(x in err2 for x in ('PATH', 'DD_PYTHON', 'python.exe', r'runtime\rust-backend-python.log')), err2[:180])
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print(f'\nALL PASS: {len(checks)} checks')
