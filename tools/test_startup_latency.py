# -*- coding: utf-8 -*-
"""默认启动链的冷启动／再次唤回回归测试（仅临时副本，不碰真实账号、收藏或下载）。

运行：python -X utf8 tools/test_startup_latency.py

在启动端口附近放一个“只 accept、永不响应”的本地回环端口，模拟 Windows 上
关闭／过滤端口让 connect 或 HTTP 长时间不回包的现场。旧版启动器按端口串行探测，
会被这种端口拖住几十秒；本测试要求冷启动仍有界、窗口进程能起来，且再次双击
只唤回唯一实例后迅速退出。
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / 'build' / 'rust' / 'dd-music-rs.exe'
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-startup-'))


def free_block(n=20):
    """找一段连接测试可独占的连续回环端口，避开系统动态端口区。"""
    for base in range(42000, 54000):
        held = []
        try:
            for port in range(base, base + n):
                s = socket.socket()
                s.bind(('127.0.0.1', port))
                held.append(s)
            return base
        except OSError:
            continue
        finally:
            for s in held:
                s.close()
    raise RuntimeError('找不到连续的空闲测试端口')


def log_tail(path):
    try:
        return Path(path).read_text(encoding='utf-8', errors='replace')[-1800:]
    except OSError:
        return ''


proc = None
second = None
logfile = None
base = None
bh_stop = threading.Event()
bh_sock = None
held_conns = []
thread = None
try:
    assert EXE.is_file(), f'缺少 {EXE}'
    for name in ('app.py', 'online_go.py', 'desktop_lyrics.py', 'window_guard.py', 'we_pkg.py', 'performance_probe.py', 'icon.ico', 'CHANGELOG.md'):
        shutil.copy2(ROOT / name, TMP / name)
    for name in ('web', 'vendor'):
        shutil.copytree(ROOT / name, TMP / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shutil.copytree(ROOT / 'build' / 'go', TMP / 'build' / 'go')
    (TMP / 'runtime').mkdir()
    (TMP / '下载').mkdir()
    (TMP / 'config.json').write_text(json.dumps({
        'save_dir': str(TMP / '下载'), 'suspend_to_tray': True, 'frameless': True,
        'update_check': False, 'search_size_per_source': 5, 'download_concurrency': 2,
        'online_engine': 'go', 'go_resolve_concurrency': 2, 'go_auto_fallback': True,
    }, ensure_ascii=False, indent=2), encoding='utf-8')

    port = free_block()
    # 同一次启动会在 port..port+19 中寻找已有实例；+13 故意只 accept 不回 HTTP。
    # 正常已关闭端口会立即 RST，这种静默端口才能稳定复现旧版的串行等待。
    bh_sock = socket.socket()
    bh_sock.bind(('127.0.0.1', port + 13))
    bh_sock.listen(8)
    bh_sock.settimeout(0.15)

    def accept_and_stall():
        while not bh_stop.is_set():
            try:
                conn, _ = bh_sock.accept()
                held_conns.append(conn)
            except socket.timeout:
                continue
            except OSError:
                break

    thread = threading.Thread(target=accept_and_stall, daemon=True)
    thread.start()

    base = f'http://127.0.0.1:{port}'
    args = [str(EXE), f'--root={TMP}', f'--port={port}']
    # 不加 --no-shell：刻意走用户双击时的同一路径（单实例探测在 shell 模式下才启用）。
    logfile = open(TMP / 'startup-rust.log', 'wb')
    t0 = time.perf_counter()
    proc = subprocess.Popen(args, cwd=TMP, stdout=logfile, stderr=subprocess.STDOUT,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    health = None
    last_error = ''
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            r = requests.get(base + '/api/health', timeout=0.35)
            h = r.json()
            if h.get('engine') == 'rust' and h.get('worker') == 'ready':
                health = h
                break
        except Exception as e:
            last_error = str(e)
        time.sleep(0.035)
    cold_s = time.perf_counter() - t0
    assert health is not None, f'冷启动未就绪（{cold_s:.2f}s，{last_error}）：{log_tail(TMP / "startup-rust.log")}'
    assert cold_s < 6.0, f'冷启动被静默端口拖慢：{cold_s:.2f}s'
    assert health.get('app') == '1.4.2' and health.get('pid') == proc.pid and health.get('backend', {}).get('running') is False
    print(f'[PASS] 冷启动有界 — {cold_s:.2f}s 到 worker=ready，静默端口未阻塞，go sidecar 仍懒启动', flush=True)

    # 默认窗口外壳必须是 Chromium，而不是原来的 Edge；同时核对是真正的新窗口进程。
    tray = None
    for _ in range(100):
        try:
            t = requests.get(base + '/api/tray', timeout=0.8).json()
            if t.get('available') and t.get('windowOpen'):
                tray = t
                break
        except Exception:
            pass
        time.sleep(0.1)
    assert tray is not None, 'Chromium 窗口没有出现或托盘未就绪'
    assert tray.get('browser') == 'chromium' and os.path.basename(tray.get('browserPath', '')).lower() in ('chrome.exe', 'chromium.exe'), tray
    assert os.path.isfile(tray.get('browserPath', ''))
    assert os.path.normcase(tray.get('browserProfile', '')) == os.path.normcase(str(TMP / 'runtime' / 'chromium-profile'))
    assert tray.get('resident') is True and tray.get('nativeGuard', {}).get('installed') == 2, tray

    def app_browser_roots():
        ps = (
            "(Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" | "
            f"Where-Object {{ $_.CommandLine -like '*--app=http://127.0.0.1:{port}*' -and $_.CommandLine -notlike '*--type=*' }} | "
            "ForEach-Object { \"$($_.Name):$($_.ProcessId)\" }) -join ','"
        )
        r = subprocess.run(['powershell', '-NoProfile', '-Command', ps], capture_output=True, text=True, timeout=20)
        return [x for x in r.stdout.strip().split(',') if x]

    roots0 = app_browser_roots()
    assert len(roots0) == 1 and roots0[0].startswith('chrome.exe:'), roots0
    print(f'[PASS] 默认窗口已切到 Chromium — {roots0[0]}，独立 chromium-profile，原生关闭保护 2/2', flush=True)

    # 新加的实例发现入口必须是 Rust 纯内存响应，不能访问 Python。
    t_ping = time.perf_counter()
    ping = requests.get(base + '/api/ping', timeout=0.8).json()
    ping_ms = (time.perf_counter() - t_ping) * 1000
    assert ping.get('engine') == 'rust' and ping.get('ok') is True and ping.get('pid') == proc.pid and ping_ms < 500
    print(f'[PASS] 原生实例探测轻量 — {ping_ms:.1f}ms，不依赖兼容进程', flush=True)

    # 原有托盘驻留/隐藏与叫回仍走同一个 Chromium 窗口，隐藏不杀浏览器/页面。
    hidden_reply = requests.post(base + '/api/tray/action', json={'action': 'suspend'}, timeout=4).json()
    hidden = None
    for _ in range(60):
        t = requests.get(base + '/api/tray', timeout=1).json()
        if t.get('windowHidden') and not t.get('windowOpen'):
            hidden = t
            break
        time.sleep(0.1)
    assert hidden is not None and hidden_reply.get('hidden') is True and hidden_reply.get('closed', 0) >= 1, (hidden_reply, hidden)
    assert app_browser_roots() == roots0 and proc.poll() is None
    requests.post(base + '/api/tray/action', json={'action': 'open'}, timeout=4).raise_for_status()
    visible = None
    for _ in range(80):
        t = requests.get(base + '/api/tray', timeout=1).json()
        if t.get('windowOpen') and not t.get('windowHidden'):
            visible = t
            break
        time.sleep(0.1)
    assert visible is not None and app_browser_roots() == roots0, (visible, app_browser_roots())
    assert requests.get(base + '/api/health', timeout=2).json().get('pid') == proc.pid
    print('[PASS] 隐藏到托盘再叫回仍是同一 Chromium 窗口，后台服务保持不变', flush=True)

    # 正常再次双击：同一目标目录、同一公开端口；只发一次唤回并迅速退出，不新建第二套服务。
    t1 = time.perf_counter()
    second = subprocess.Popen(args, cwd=TMP, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        code = second.wait(timeout=4)
    except subprocess.TimeoutExpired:
        second.kill()
        second.wait(timeout=3)
        raise AssertionError('再次打开超过 4 秒仍未退出：单实例唤回被拖住')
    warm_s = time.perf_counter() - t1
    assert code == 0 and warm_s < 2.5, f'再次打开耗时 {warm_s:.2f}s，退出码 {code}'
    assert proc.poll() is None
    again = requests.get(base + '/api/health', timeout=2).json()
    assert again.get('pid') == proc.pid and again.get('worker') == 'ready' and again.get('app') == '1.4.2'
    print(f'[PASS] 再次打开只唤回唯一实例 — {warm_s * 1000:.0f}ms 退出，原服务与兼容进程仍可用', flush=True)
finally:
    if second is not None and second.poll() is None:
        second.kill()
        try:
            second.wait(timeout=3)
        except Exception:
            pass
    if proc is not None and base is not None:
        if proc.poll() is None:
            try:
                requests.post(base + '/api/shutdown', timeout=3)
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
                try:
                    proc.wait(timeout=4)
                except Exception:
                    pass
    if logfile is not None:
        logfile.close()
    bh_stop.set()
    if bh_sock is not None:
        try:
            bh_sock.close()
        except OSError:
            pass
    for c in held_conns:
        try:
            c.close()
        except OSError:
            pass
    if thread is not None:
        thread.join(timeout=1)
    shutil.rmtree(TMP, ignore_errors=True)

print('ALL PASS: 5 startup and Chromium window checks', flush=True)
