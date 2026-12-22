# -*- coding: utf-8 -*-
"""从默认 Rust 入口验收 go 在线引擎（仅临时副本，不碰真实 8765／账号／收藏）。

运行：python -X utf8 tools/test_go_rust_entry.py
验证 Rust 公开入口 → Python 兼容层 → go sidecar 的实际启动链、真实取流下载，
以及正常退出／强制结束 Rust 后嵌套 sidecar 的回收。
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / 'build' / 'rust' / 'dd-music-rs.exe'
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-go-rust-entry-'))
PASS = []


def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    PASS.append(name)
    print(f'[PASS] {name}' + (f' — {detail}' if detail else ''), flush=True)


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def port_alive(port):
    try:
        with socket.create_connection(('127.0.0.1', int(port)), timeout=0.5):
            return True
    except OSError:
        return False


def win_alive(pid):
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
    finally:
        k.CloseHandle(h)


def wait_for(fn, timeout=20, step=0.1):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = fn()
            if last:
                return last
        except Exception:
            pass
        time.sleep(step)
    return last


def launch(port, wp, tag):
    log = open(TMP / f'{tag}.log', 'wb')
    p = subprocess.Popen([str(EXE), f'--root={TMP}', f'--port={port}', f'--worker-port={wp}', '--no-shell'],
                         cwd=TMP, stdout=log, stderr=subprocess.STDOUT,
                         creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return p, log


def close_log(p, log):
    if p is not None and p.poll() is None:
        p.kill()
        try:
            p.wait(timeout=5)
        except Exception:
            pass
    if log:
        log.close()


proc = None
log = None
try:
    ok('Rust 发布入口存在', EXE.is_file(), f'{EXE.stat().st_size} bytes')
    digest = hashlib.sha256(EXE.read_bytes()).hexdigest().upper()
    print(f'[INFO] entry SHA256 {digest}', flush=True)
    for name in ('app.py', 'online_go.py', 'desktop_lyrics.py', 'window_guard.py', 'we_pkg.py', 'performance_probe.py',
                 'kugou_account.py', 'qq_playback.py', 'qq_web_login.py', 'icon.ico', 'CHANGELOG.md'):
        shutil.copy2(ROOT / name, TMP / name)
    for name in ('web', 'vendor'):
        shutil.copytree(ROOT / name, TMP / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shutil.copytree(ROOT / 'build' / 'go', TMP / 'build' / 'go')
    (TMP / 'runtime').mkdir()
    (TMP / '下载').mkdir()
    (TMP / 'config.json').write_text(json.dumps({
        'save_dir': str(TMP / '下载'), 'suspend_to_tray': False, 'frameless': True,
        'update_check': False, 'search_size_per_source': 5, 'download_concurrency': 2,
        'online_engine': 'go', 'go_resolve_concurrency': 2, 'go_auto_fallback': True,
    }, ensure_ascii=False, indent=2), encoding='utf-8')

    # 1) 正常路径：Rust 入口的 health/about 如实反馈 worker 的 go 引擎。
    port, wp = free_port(), free_port()
    base = f'http://127.0.0.1:{port}'
    proc, log = launch(port, wp, 'graceful')
    h = wait_for(lambda: (lambda x: x if x.get('worker') == 'ready' else None)(requests.get(base + '/api/health', timeout=1).json()), 25)
    ok('Rust 自动拉起 Python 与在线引擎状态就绪', h and h['engine'] == 'rust' and h['worker'] == 'ready'
       and h['onlineEngine'] == 'go-music-lib' and h['goVersion'] == 'v1.1.11' and h['sources'] == 13
       and h['musicdl'] is None and h['app'] == '1.5.3', str((h or {}).get('worker')))
    a = requests.get(base + '/api/about', timeout=5).json()
    ok('关于页由 Rust 汇总真实 go 许可证', a['version'] == '1.5.3' and a['runtime']['onlineEngine'] == 'go-music-lib'
       and a['runtime']['goVersion'] == 'v1.1.11' and any('go-music-lib' in x['name'] and x['license'] == 'AGPL-3.0' for x in a['licenses']))
    ok('前端已加载本次版本与引擎文案', 'go-music-lib' in requests.get(base + '/web/app.js', timeout=5).text)
    r = requests.get(base + '/api/search', params={'kw': '周杰伦 稻香', 'srcs': 'MiguMusicClient', 'n': 3, 'dbg': 1}, timeout=8)
    jid = r.json().get('job')
    job = wait_for(lambda: (lambda j: j if j.get('done') else None)(requests.get(base + '/api/search/' + jid, timeout=3).json()), 18)
    ok('经 Rust 代理的搜索结果先到', bool(job) and len(job['results']) >= 1 and job['progress'].get('MiguMusicClient') == 'ok')
    pick = next((x for x in job['results'] if x['name'] == '稻香' and '周杰伦' in x['singer']), job['results'][0])
    ok('默认入口只交付待解析元数据', pick['pending'] is True and not pick['stream'])
    wh1 = requests.get(f'http://127.0.0.1:{wp}/api/health', timeout=3).json()
    go_pid = wh1['backend']['pid']
    ok('go sidecar 仅本机回环运行且搜索未触发 inspect', wh1['backend']['running'] and wh1['backend']['stats']['inspect_calls'] == 0
       and win_alive(go_pid), f'pid={go_pid}')
    requests.post(base + '/api/resolve', json={'sid': pick['sid']}, timeout=5)
    cur = wait_for(lambda: (lambda it: it if it.get('stream') or it.get('unavailable') else None)(requests.get(base + '/api/item?sid=' + pick['sid'], timeout=3).json()['item']), 15)
    ok('经默认入口显式解析成功', cur and cur.get('stream') and cur['source'] == 'MiguMusicClient' and cur['ext'] == 'mp3' and not cur.get('pending'))
    r = requests.get(base + '/api/stream', params={'sid': pick['sid']}, headers={'Range': 'bytes=0-65535'}, stream=True, timeout=20)
    chunk = r.raw.read(65536); r.close()
    ok('Rust 代理到 Python 再到 go 的 Range 206 真音频', r.status_code == 206 and len(chunk) == 65536 and chunk[:3] == b'ID3'
       and r.headers.get('Content-Type') == 'audio/mpeg', r.headers.get('Content-Range', ''))
    tid = requests.post(base + '/api/download', json={'sids': [pick['sid']]}, timeout=5).json()['tasks'][0]
    task = wait_for(lambda: next((dict(t) for t in requests.get(base + '/api/tasks', timeout=3).json()['tasks']
                                   if t['tid'] == tid and t['state'] in ('done', 'failed')), None), 50, 0.15)
    ok('经默认入口的下载任务完整结束', task and task['state'] == 'done' and task['pct'] == 100 and task['got'] == task['total'] and task['got'] > 0,
       f"{task.get('got') if task else 0} bytes")
    p = os.path.abspath(task['path']) if task else ''
    ok('文件只写进隔离下载目录、大小完整且可解码', p.startswith(os.path.abspath(str(TMP / '下载')) + os.sep) and os.path.getsize(p) == task['got']
       and __import__('mutagen').File(p).info.length > 180, p)
    # 正常退出：Rust 等 Python 退出，Python 再关 go；三层的回环端口和进程都应消失。
    requests.post(base + '/api/shutdown', timeout=5)
    ok('正常退出时 Rust 进程结束', wait_for(lambda: proc.poll() is not None, 10))
    ok('正常退出时嵌套 go 子进程随 Python 回收', wait_for(lambda: not win_alive(go_pid), 6))
    ok('正常退出时内部兼容端口关闭', wait_for(lambda: not port_alive(wp), 6))
    log.close(); log = None; proc = None

    # 2) 强制结束 Rust（不执行清理代码）：Windows Job 应连带回收 Python，再由 Python 的 Job 回收 go。
    port2, wp2 = free_port(), free_port()
    proc, log = launch(port2, wp2, 'forced')
    base2 = f'http://127.0.0.1:{port2}'
    h2 = wait_for(lambda: (lambda x: x if x.get('worker') == 'ready' else None)(requests.get(base2 + '/api/health', timeout=1).json()), 25)
    r = requests.get(base2 + '/api/search', params={'kw': '周杰伦 晴天', 'srcs': 'MiguMusicClient', 'n': 2}, timeout=8)
    jid2 = r.json().get('job')
    job2 = wait_for(lambda: (lambda j: j if j.get('done') else None)(requests.get(base2 + '/api/search/' + jid2, timeout=3).json()), 18)
    wh2 = requests.get(f'http://127.0.0.1:{wp2}/api/health', timeout=3).json()
    go2 = wh2['backend']['pid']
    ok('强杀测试前三层确实在运行', bool(h2) and bool(job2) and wh2['backend']['running'] and win_alive(go2), f'go pid={go2}')
    proc.kill(); proc.wait(timeout=5)
    ok('Rust 被强杀后 Python 兼容进程退出', wait_for(lambda: not port_alive(wp2), 6))
    ok('Rust 被强杀后 go sidecar 也被系统 Job 回收', wait_for(lambda: not win_alive(go2), 6), f'pid={go2}')
    log.close(); log = None; proc = None
    print(f'\nALL PASS: {len(PASS)} checks', flush=True)
finally:
    close_log(proc, log)
    # 只清理本脚本创建的临时前缀目录；先停可能残留的进程。
    resolved = TMP.resolve(); temp_root = Path(tempfile.gettempdir()).resolve()
    if resolved.is_dir() and resolved.parent == temp_root and resolved.name.startswith('ddmusic-go-rust-entry-'):
        shutil.rmtree(resolved, ignore_errors=True)
