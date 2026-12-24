# -*- coding: utf-8 -*-
"""发行启动器诊断回归：裸 exe、缺解释器、解释器启动后缺依赖，都必须给出可执行的中文原因。

运行：python -X utf8 tools\\test_launcher_diagnostics.py
使用当前已构建的 build/rust/dd-music-rs.exe 和临时目录；DD_NO_ERROR_DIALOG 只用于
大部分自动化断言，最后一个场景真实启动原生错误对话框并核实窗口标题。
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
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
    ok('缺少 Python 的提示给出所需版本、首次运行入口、PATH 与日志路径',
       all(x in err2 for x in ('没有可用的 Python 3 播放环境', 'Python 3.10', 'PATH', '首次运行.bat',
                               '独立环境', r'runtime\rust-backend-python.log')), err2[:260])

    # 场景二 b：是完整包但 python\ 被漏解压/误删。应识别发行清单，不能误诊为“没装系统 Python”。
    expected = TMP / 'expected-bundle'
    (expected / 'web').mkdir(parents=True)
    (expected / 'web' / 'app.js').write_text('// fixture\n', encoding='utf-8')
    (expected / 'app.py').write_text('# fixture\n', encoding='utf-8')
    (expected / 'release-manifest.json').write_text('{"pythonBundled": true}\n', encoding='utf-8')
    env2b = base_env()
    env2b.pop('DD_PYTHON', None)
    p2b = run(EXE, [f'--root={expected}', f'--port={free_port()}', f'--worker-port={free_port()}'], expected, env2b)
    err2b = p2b.stderr.decode('utf-8', errors='replace')
    ok('完整包缺少 python 文件夹时明确诊断为内置运行时无法启动',
       p2b.returncode == 1 and '内置 Python 运行环境无法启动' in err2b and '没有可用的 Python 3' not in err2b,
       err2b[:260])
    ok('内置运行时缺失的提示指向重新完整解压和 python\\python.exe，而不是要求安装系统 Python',
       all(x in err2b for x in ('重新下载并完整解压', r'python\python.exe', '安全软件隔离', '首次运行.bat')), err2b[:320])

    # 场景三：python.exe 确实能启动，但 app.py 在导入第三方包时崩溃。
    # 这正是上一版漏掉的路径：Rust 的 spawn() 是成功的；必须观察工作进程退出并展示新日志。
    broken = TMP / 'missing-dependency'
    (broken / 'web').mkdir(parents=True)
    (broken / 'runtime').mkdir()
    (broken / 'web' / 'app.js').write_text('// fixture\n', encoding='utf-8')
    (broken / 'app.py').write_text('import definitely_missing_fixture_dep\n', encoding='utf-8')
    old_log = broken / 'runtime' / 'rust-backend-python.log'
    old_log.write_text("ModuleNotFoundError: No module named 'stale_old_dependency'\n", encoding='utf-8')
    env3 = base_env()
    env3['DD_PYTHON'] = sys.executable
    p3 = run(EXE, [f'--root={broken}', f'--port={free_port()}', f'--worker-port={free_port()}'], broken, env3)
    err3 = p3.stderr.decode('utf-8', errors='replace')
    out3 = p3.stdout.decode('utf-8', errors='replace')
    ok('工作进程导入失败时带界面启动器以非零退出，不再返回 0 静默消失',
       p3.returncode == 1, f'rc={p3.returncode}')
    ok('日志里的真实缺包名被识别，提示创建独立环境与首次运行脚本',
       all(x in err3 for x in ('Python 播放环境缺少依赖：definitely_missing_fixture_dep',
                               '首次运行.bat', 'requirements.txt', '不会改动系统 Python', '冬冬音乐.exe')),
       err3[:260])
    ok('只分析本次新增日志，旧次运行的 requests/其他报错不会张冠李戴',
       'stale_old_dependency' not in err3 and 'stale_old_dependency' not in out3)

    # 场景三 b：托盘退出/空闲退出由 Python 直接 os._exit(0)，不会调用 Rust 的
    # /api/shutdown。0 是正常结束，不能因为没提前置 intentional 就误报“意外退出”。
    # 这里用真实启动器拉起一个只以 0 退出的最小工作进程，不依赖托盘桌面。
    clean = TMP / 'clean-worker-exit'
    (clean / 'web').mkdir(parents=True)
    (clean / 'runtime').mkdir()
    (clean / 'web' / 'app.js').write_text('// fixture\n', encoding='utf-8')
    (clean / 'app.py').write_text(
        "import os, time\nprint('fixture: intentional tray-style exit', flush=True)\n"
        "time.sleep(1.2)\nos._exit(0)\n", encoding='utf-8')
    env3b = base_env()
    env3b['DD_PYTHON'] = sys.executable
    p3b = run(EXE, [f'--root={clean}', f'--port={free_port()}', f'--worker-port={free_port()}'], clean, env3b)
    out3b = p3b.stdout.decode('utf-8', errors='replace')
    err3b = p3b.stderr.decode('utf-8', errors='replace')
    ok('工作进程未经 /api/shutdown 直接以退出码 0 结束时，启动器安静返回 0，不误报意外退出',
       p3b.returncode == 0 and 'Rust 后端已停止' in out3b and not err3b.strip(),
       f'rc={p3b.returncode}, stderr={err3b[:180]!r}')
    ok('正常结束输出不进入“启动失败/运行中意外退出”诊断路径',
       all(x not in out3b + err3b for x in ('启动失败', '无法启动', '运行中意外退出')),
       out3b.strip().splitlines()[-1] if out3b.strip() else '(no stdout)')

    # 场景四：不加自动化开关时，缺依赖必须留下真实可见的原生对话框，而不是只写 stderr。
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    env4 = os.environ.copy()
    env4.pop('DD_NO_ERROR_DIALOG', None)
    env4['DD_PYTHON'] = sys.executable
    dialog_proc = None
    try:
        dialog_proc = subprocess.Popen(
            [str(EXE), f'--root={broken}', f'--port={free_port()}', f'--worker-port={free_port()}'],
            cwd=str(broken), env=env4, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        title = '冬冬音乐 · 无法启动'
        hwnd = 0
        deadline = time.time() + 8
        while time.time() < deadline and dialog_proc.poll() is None:
            hwnd = user32.FindWindowW(None, title) or 0
            if hwnd:
                break
            time.sleep(0.1)
        ok('缺依赖的普通双击出现标题为「冬冬音乐 · 无法启动」的真实原生窗口',
           bool(hwnd) and dialog_proc.poll() is None, f'hwnd={hwnd}')
        if hwnd:
            user32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0)  # WM_CLOSE，只关本次测试对话框
            try:
                rc4 = dialog_proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                rc4 = None
            ok('关闭错误提示后启动器以失败状态退出，不残留后台进程', rc4 == 1, f'rc={rc4}')
    finally:
        if dialog_proc is not None and dialog_proc.poll() is None:
            dialog_proc.kill()
            dialog_proc.wait(timeout=5)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print(f'\nALL PASS: {len(checks)} checks')
