#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Python 旧后端 vs Rust 原生核心 vs Rust+兼容进程：同机同数据隔离基准。

    python -X utf8 tools\\bench_rust_backend.py

所有服务都是 %TEMP% 副本，不接触真实 config.json 或 8765 实例。
HTTP 负载由 aiohttp 异步客户端发送；报告 RPS、延迟分位和范围读取吞吐。
"""
import asyncio
import hashlib
import json
import multiprocessing
import os
import platform
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / 'build' / 'rust' / 'dd-music-rs.exe'
OUT = ROOT / 'build' / 'rust-backend-bench.json'
COPY = ('app.py', 'desktop_lyrics.py', 'window_guard.py', 'we_pkg.py', 'performance_probe.py', 'icon.ico', 'CHANGELOG.md')


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def http_json(port, path, timeout=2):
    import http.client
    c = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        c.request('GET', path)
        r = c.getresponse()
        data = r.read()
        if r.status != 200:
            raise RuntimeError(f'HTTP {r.status}: {data[:100]!r}')
        return json.loads(data)
    finally:
        c.close()


def wait_until(port, proc, predicate, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            raise RuntimeError(f'进程提前退出: {proc.returncode}')
        try:
            h = http_json(port, '/api/health', .7)
            if predicate(h):
                return h
        except Exception:
            pass
        time.sleep(.01)
    raise TimeoutError(f'端口 {port} 未就绪')


def stop(port, proc, log):
    try:
        # 独立核心的 /api/shutdown 只结束进程；不关心响应体格式。
        import http.client
        c = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
        c.request('POST', '/api/shutdown', body=b'')
        c.getresponse().read()
        c.close()
    except Exception:
        pass
    try:
        proc.wait(timeout=6)
    except Exception:
        proc.kill()
        proc.wait()
    log.close()


def launch(tmp, port, kind):
    log = open(tmp / f'bench-{kind}.log', 'ab')
    if kind == 'python':
        cmd = [sys.executable, '-X', 'utf8', str(tmp / 'app.py'), '--no-window', '--no-tray', f'--port={port}']
    elif kind == 'rust-native':
        cmd = [str(RUST), f'--root={tmp}', f'--port={port}', '--no-worker']
    else:
        cmd = [str(RUST), f'--root={tmp}', f'--port={port}', f'--worker-port={free_port()}', '--no-shell']
    proc = subprocess.Popen(cmd, cwd=tmp, stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return proc, log


async def timed_bench(url, *, concurrency, seconds, headers=None, expected_size=None):
    import aiohttp
    timeout = aiohttp.ClientTimeout(total=15)
    connector = aiohttp.TCPConnector(limit=0, limit_per_host=0, force_close=False, enable_cleanup_closed=False)
    lat = []
    total = 0
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        async def one():
            nonlocal total
            local = []
            while not stop_at.is_set():
                t = time.perf_counter()
                async with session.get(url, headers=headers) as r:
                    data = await r.read()
                    if r.status not in (200, 206) or not data:
                        raise RuntimeError(f'{url}: HTTP {r.status}, {len(data)} bytes')
                    if expected_size is not None and len(data) != expected_size:
                        raise RuntimeError(f'{url}: 期望 {expected_size} 字节，实得 {len(data)}，HTTP {r.status}')
                local.append(time.perf_counter() - t)
            lat.extend(local)
            total += len(local)
        # 先串行预热连接池，不计入统计。
        for _ in range(3):
            async with session.get(url, headers=headers) as r:
                await r.read()
        first_size = None
        stop_at = asyncio.Event()
        tasks = [asyncio.create_task(one()) for _ in range(concurrency)]
        t0 = time.perf_counter()
        await asyncio.sleep(seconds)
        stop_at.set()
        await asyncio.gather(*tasks)
        elapsed = time.perf_counter() - t0
    lat.sort()
    def pct(q): return lat[min(len(lat) - 1, int(len(lat) * q))] * 1000
    return {'client_processes': 1, 'concurrency': concurrency, 'seconds': round(elapsed, 3), 'requests': total, 'rps': round(total / elapsed, 1),
            'p50_ms': round(pct(.5), 3), 'p95_ms': round(pct(.95), 3), 'p99_ms': round(pct(.99), 3)}


def _load_process(url, concurrency, seconds, headers, expected_size, ready, go, results):
    """一个独立客户端进程；多个进程同时打同一服务，避免单个 aiohttp 事件循环成为虚假上限。"""
    import aiohttp
    async def run():
        timeout = aiohttp.ClientTimeout(total=15)
        connector = aiohttp.TCPConnector(limit=0, limit_per_host=0, force_close=False, enable_cleanup_closed=False)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
            for _ in range(3):
                async with session.get(url, headers=headers) as r:
                    wanted = 206 if '/api/media?' in url else 200
                    if r.status != wanted and expected_size is not None: raise RuntimeError(f'{url}: HTTP {r.status}, expected {wanted}')
                    await r.read()
            async def one():
                local = []
                while not stop_at.is_set():
                    t = time.perf_counter()
                    async with session.get(url, headers=headers) as r:
                        data = await r.read()
                        wanted = 206 if '/api/media?' in url else 200
                        if (expected_size is not None and r.status != wanted) or r.status not in (200, 206) or not data:
                            raise RuntimeError(f'{url}: HTTP {r.status}, {len(data)} bytes')
                        if expected_size is not None and len(data) != expected_size:
                            raise RuntimeError(f'{url}: 期望 {expected_size} 字节，实得 {len(data)}，HTTP {r.status}')
                    local.append(time.perf_counter() - t)
                return local
            stop_at = asyncio.Event()
            ready.put(1)
            await asyncio.to_thread(go.wait, 30)
            t0 = time.perf_counter()
            tasks = [asyncio.create_task(one()) for _ in range(concurrency)]
            await asyncio.sleep(seconds)
            stop_at.set()
            lists = await asyncio.gather(*tasks)
            elapsed = time.perf_counter() - t0
            return elapsed, [x for part in lists for x in part]
    try:
        elapsed, latencies = asyncio.run(run())
        results.put(('ok', elapsed, latencies))
    except BaseException as exc:
        results.put(('error', repr(exc), []))


def multiproc_bench(url, *, processes, concurrency_each, seconds, headers=None, expected_size=None):
    """保持总并发不变，把负载分摊给多个客户端进程。计时从所有客户端就绪后统一发令。"""
    ctx = multiprocessing.get_context('spawn')
    ready, go, results = ctx.Queue(), ctx.Event(), ctx.Queue()
    procs = [ctx.Process(target=_load_process, args=(url, concurrency_each, seconds, headers, expected_size, ready, go, results)) for _ in range(processes)]
    for p in procs: p.start()
    try:
        for _ in procs: ready.get(timeout=30)
        go.set()
        lat = []
        elapsed = 0.0
        total = 0
        for _ in procs:
            state, secs, local = results.get(timeout=seconds + 30)
            if state != 'ok': raise RuntimeError(f'负载客户端失败: {secs}')
            elapsed = max(elapsed, secs)
            total += len(local)
            lat.extend(local)
    finally:
        go.set()
        for p in procs:
            p.join(timeout=5)
            if p.is_alive(): p.terminate(); p.join(timeout=2)
    lat.sort()
    def pct(q): return lat[min(len(lat) - 1, int(len(lat) * q))] * 1000
    rps = total / elapsed
    result = {'client_processes': processes, 'concurrency': processes * concurrency_each, 'seconds': round(elapsed, 3), 'requests': total,
              'rps': round(rps, 1), 'p50_ms': round(pct(.5), 3), 'p95_ms': round(pct(.95), 3), 'p99_ms': round(pct(.99), 3)}
    if expected_size:
        result['bytes_per_response'] = expected_size
        result['mib_per_s'] = round(rps * expected_size / 1048576, 1)
    return result


async def workloads(port, media_path):
    def u(path): return f'http://127.0.0.1:{port}{path}'
    health = u('/api/health')
    static = u('/web/app.js')
    playlists = u('/api/pl')
    media_url = u('/api/media?path=' + urllib.parse.quote(str(media_path), safe=''))
    app_size = (ROOT / 'web' / 'app.js').stat().st_size
    out = {
        'health_c1': await timed_bench(health, concurrency=1, seconds=1.5),
    }
    out['health_c32'] = await asyncio.to_thread(multiproc_bench, health, processes=4, concurrency_each=8, seconds=2)
    out['playlists_c32'] = await asyncio.to_thread(multiproc_bench, playlists, processes=4, concurrency_each=8, seconds=2)
    out['appjs_c32'] = await asyncio.to_thread(multiproc_bench, static, processes=4, concurrency_each=8, seconds=2, expected_size=app_size)
    # 只读 1 MiB（0..1048575），并校验 Content-Length/实际体，不使用整文件下载冒充范围吞吐。
    out['range1m_c32'] = await asyncio.to_thread(multiproc_bench, media_url, processes=4, concurrency_each=8, seconds=2,
                                                 headers={'Range': 'bytes=0-1048575'}, expected_size=1048576)
    return out


async def measure_mode(tmp, kind, media_path):
    port = free_port()
    proc, log = launch(tmp, port, kind)
    try:
        def ready(h):
            if kind == 'python': return h.get('ok') is True
            if kind == 'rust-hybrid': return h.get('worker') == 'ready'
            return h.get('ok') is True
        h = wait_until(port, proc, ready, 120)
        time.sleep(.3)
        return await workloads(port, media_path)
    finally:
        stop(port, proc, log)


def cold_starts(tmp, kind, *, runs, python_cmd=False):
    times = []
    for i in range(runs):
        port = free_port()
        t0 = time.perf_counter()
        proc, log = launch(tmp, port, kind)
        try:
            # Popen 只算进程创建；用很短的超时探针，避免 Windows 对拒绝连接的长重试扭曲结果。
            deadline = t0 + (90 if python_cmd else 15)
            while time.perf_counter() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f'{kind} 提前退出 {proc.returncode}')
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=.025):
                        break
                except OSError:
                    time.sleep(.002)
            else:
                raise TimeoutError(kind)
            # 原生核心公开 socket 已监听即算启动；混合和 Python 还须等 /api/health 可用/兼容进程 ready。
            if kind == 'rust-hybrid':
                wait_until(port, proc, lambda h: h.get('worker') == 'ready', 120)
            elif kind == 'python':
                wait_until(port, proc, lambda h: h.get('ok') is True, 120)
            else:
                http_json(port, '/api/health', 2)
            times.append(round((time.perf_counter() - t0) * 1000, 1))
        finally:
            stop(port, proc, log)
        time.sleep(.15)
    return {'runs_ms': times, 'median_ms': round(statistics.median(times), 1)}


def main():
    import aiohttp  # noqa: F401
    assert RUST.is_file(), f'缺少 {RUST}'
    tmp = Path(tempfile.mkdtemp(prefix='dd-rust-bench-'))
    try:
        (tmp / '下载').mkdir()
        for name in COPY:
            shutil.copy2(ROOT / name, tmp / name)
        for name in ('web', 'vendor'):
            shutil.copytree(ROOT / name, tmp / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        (tmp / 'config.json').write_text(json.dumps({'save_dir': str(tmp / '下载'), 'frameless': True, 'suspend_to_tray': False, 'update_check': False, 'appearance': {'bg_kind': 'none'}}, ensure_ascii=False), encoding='utf-8')
        media = tmp / 'bench.mp4'
        media.write_bytes(bytes(range(256)) * 65536)  # 16 MiB
        report = {'environment': {'timestamp_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'platform': platform.platform(),
                                  'logical_cpus': os.cpu_count(), 'python': sys.version.split()[0], 'aiohttp': aiohttp.__version__,
                                  'rust_binary_bytes': RUST.stat().st_size, 'rust_binary_sha256': hashlib.sha256(RUST.read_bytes()).hexdigest()},
                  'method': {'transport': 'loopback HTTP/1.1, persistent connections, isolated TEMP copy, no online music calls',
                             'cold_start': 'CreateProcess until socket accepts; Python also /api/health OK, hybrid also worker=ready; 3-5 runs, median',
                             'single_process': 'one asyncio aiohttp client, concurrency=1, 1.5 seconds after warmup',
                             'multi_process': '4 independent spawned aiohttp clients x 8 tasks = 32 offered requests, 2 seconds after warmup; no client errors',
                             'range': 'GET /api/media with Range: bytes=0-1048575; assert HTTP 206 and actual body length 1048576',
                             'caveat': 'same-machine end-to-end load includes test client CPU/memory; hybrid worker does not serve these native endpoints; does not measure musicdl network search/download'},
                  'cold_start': {}, 'load': {}}

        print('冷启动（进程创建 → 端口接受连接；Python/混合另等健康/兼容进程就绪）', flush=True)
        report['cold_start']['rust-native'] = cold_starts(tmp, 'rust-native', runs=5)
        report['cold_start']['rust-hybrid'] = cold_starts(tmp, 'rust-hybrid', runs=3)
        report['cold_start']['python'] = cold_starts(tmp, 'python', runs=3, python_cmd=True)
        for k, v in report['cold_start'].items():
            print(f"  {k:13s} {v['median_ms']:7.1f} ms  {v['runs_ms']}", flush=True)

        for mode in ('python', 'rust-native', 'rust-hybrid'):
            print(f'负载测试：{mode} …', flush=True)
            data = asyncio.run(measure_mode(tmp, mode, media))
            report['load'][mode] = data
            for name, m in data.items():
                line = f"  {name:16s} {m['rps']:8.1f} req/s  p50 {m['p50_ms']:7.2f} ms  p95 {m['p95_ms']:7.2f}  p99 {m['p99_ms']:7.2f}"
                if 'mib_per_s' in m:
                    line += f"  {m['mib_per_s']:.1f} MiB/s"
                print(line, flush=True)
        OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'\n报告: {OUT}', flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    multiprocessing.freeze_support()
    main()
