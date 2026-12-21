#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Rust 后端隔离验收：只在 %TEMP% 副本上运行，不读真实配置、不碰 8765 实例。

    python -X utf8 tools\\test_rust_backend.py

先验收纯 Rust 核心（--no-worker），再验收带 Python 兼容工作进程的混合模式和真实 Edge。
"""
import base64
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / 'build' / 'rust' / 'dd-music-rs.exe'
BUILD = ROOT / 'build'
COPY = ('app.py', 'online_go.py', 'desktop_lyrics.py', 'window_guard.py', 'we_pkg.py', 'performance_probe.py', 'icon.ico', 'CHANGELOG.md')
LOOK = {
    'accent': 265, 'glass': 31, 'frost': 22, 'wave': True, 'motion': True,
    'bg_kind': 'none', 'bg_image': '', 'bg_dim': 0, 'bg_blur': 0, 'bg_fit': 'cover',
    'we_mode': 'pick', 'we_pick': '', 'viz_on': False, 'viz_color': 'theme',
    'viz_c1': '#ff5c8a', 'viz_c2': '#8b5cf6', 'viz_h': 16, 'viz_gain': 120, 'viz_alpha': 85,
}


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def raw(port, method, path, body=None, headers=None, timeout=30):
    c = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data
    finally:
        c.close()


def call(port, method, path, body=None, timeout=30):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
    status, headers, out = raw(port, method, path, data, {'Content-Type': 'application/json'} if body is not None else {}, timeout)
    try:
        value = json.loads(out.decode('utf-8'))
    except Exception as exc:
        raise AssertionError(f'{method} {path}: HTTP {status}, 非 JSON: {out[:200]!r}') from exc
    return status, headers, value


def ok(port, method, path, body=None, timeout=30):
    status, _, value = call(port, method, path, body, timeout)
    assert status == 200, (method, path, status, value)
    return value


def wait_health(port, proc, predicate=None, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            raise RuntimeError(f'服务提前退出 code={proc.returncode}')
        try:
            _, _, h = call(port, 'GET', '/api/health', timeout=1)
            if predicate is None or predicate(h):
                return h
        except Exception:
            pass
        time.sleep(.05)
    raise TimeoutError(f'端口 {port} 服务未就绪')


def launch(tmp, port, *, worker=False, worker_port=None):
    log = open(tmp / ('hybrid.log' if worker else 'native.log'), 'ab')
    cmd = [str(EXE), f'--root={tmp}', f'--port={port}', f'--we-root={tmp / "wallworkspace"}']
    if worker:
        # 自动验收只开无界面的工作进程，不弹托盘/播放器窗口。
        cmd += [f'--worker-port={worker_port or free_port()}', '--no-shell']
    else:
        cmd += ['--no-worker']
    t0 = time.perf_counter()
    proc = subprocess.Popen(cmd, cwd=tmp, stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return proc, log, t0


def stop(port, proc, log):
    try:
        call(port, 'POST', '/api/shutdown', timeout=3)
    except Exception:
        pass
    try:
        proc.wait(timeout=8)
    except Exception:
        proc.kill()
        proc.wait(timeout=5)
    log.close()


def make_copy(tmp):
    (tmp / '下载').mkdir()
    for name in COPY:
        shutil.copy2(ROOT / name, tmp / name)
    for name in ('web', 'vendor'):
        shutil.copytree(ROOT / name, tmp / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shutil.copytree(ROOT / 'build' / 'go', tmp / 'build' / 'go', ignore=shutil.ignore_patterns('*.log'))
    cfg = {'save_dir': str(tmp / '下载'), 'suspend_to_tray': False, 'frameless': True, 'update_check': False, 'appearance': dict(LOOK)}
    (tmp / 'config.json').write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
    w = tmp / 'wallworkspace' / 'content' / 'testwall'
    (w / 'assets').mkdir(parents=True)
    (w / 'index.html').write_text('<!doctype html><title>fixture</title><script src="assets/a.js"></script><link rel="stylesheet" href="style.css">', encoding='utf-8')
    (w / 'style.css').write_text('html{background:#123456}', encoding='utf-8')
    (w / 'assets' / 'a.js').write_text('window.fixtureLoaded=true;', encoding='utf-8')
    (w / 'secret.exe').write_bytes(b'MZ-not-allowed')
    (tmp / 'wallworkspace' / 'secret.txt').write_text('outside wallpaper dir', encoding='utf-8')
    data = bytes(range(256)) * 65536
    (tmp / 'media.mp4').write_bytes(data)
    return data


def test_core(tmp, media, port):
    print('\n[1] 纯 Rust 核心（--no-worker）', flush=True)
    proc, log, t0 = launch(tmp, port)
    try:
        h = wait_health(port, proc)
        elapsed = time.perf_counter() - t0
        print(f'  冷启动到首个健康响应: {elapsed * 1000:.1f} ms', flush=True)
        assert h['engine'] == 'rust' and h['worker'] == 'off' and h['ok']
        assert h['app'] == '1.4.2' and h['worker'] == 'off'
        # 静态前端/图标直接来自原生文件服务。
        for path, local in [('/', 'web/index.html'), ('/web/app.js', 'web/app.js'), ('/web/style.css', 'web/style.css'), ('/favicon.ico', 'icon.ico')]:
            status, headers, body = raw(port, 'GET', path)
            assert status == 200 and body == (ROOT / local).read_bytes(), (path, status, len(body))
        for path in ('/web/..%2Fapp.py', '/web/%2e%2e%2fapp.py', '/web/..%5capp.py'):
            status, _, body = raw(port, 'GET', path)
            assert status in (403, 404) and b'APP_VERSION' not in body, (path, status, body[:100])
        # 配置：旧文件字段保留，appearance 按要求合并并落盘。
        cfg0 = ok(port, 'GET', '/api/config')
        assert cfg0['appearance']['glass'] == 31 and cfg0['appearance']['viz_h'] == 16
        assert cfg0['save_dir'] == str(tmp / '下载') and cfg0['search_size_per_source'] == 5
        r = ok(port, 'POST', '/api/config', {'appearance': {'accent': 190, 'frost': 28}, 'search_size_per_source': 7})
        assert r['ok'] and r['config']['appearance']['accent'] == 190 and r['config']['appearance']['glass'] == 31
        saved = json.loads((tmp / 'config.json').read_text(encoding='utf-8'))
        assert saved['appearance']['frost'] == 28 and saved['search_size_per_source'] == 7 and saved['update_check'] is False
        print('  配置合并/原子持久化: OK', flush=True)

        # 歌单：喜欢、新建、改名、批量加、排序、导出、导入、删除。
        pl = ok(port, 'GET', '/api/pl')
        assert pl['ok'] and pl['likedCount'] == 0 and pl['lists'][0]['builtin']
        song = {'name': '夜航星', 'singer': '不才', 'album': '测试专辑', 'durationS': 125, 'sourceLabel': '本地测试', 'cover': 'https://example.invalid/a b.jpg?x=1'}
        like = ok(port, 'POST', '/api/pl/like', {'song': song, 'on': True})
        assert like == {'ok': True, 'on': True, 'added': 1, 'likedCount': 1}
        dupe = ok(port, 'POST', '/api/pl/like', {'song': song, 'on': True})
        assert dupe['added'] == 0 and dupe['dupe'] and dupe['likedCount'] == 1
        liked = ok(port, 'GET', '/api/pl/songs?listId=liked')
        row = liked['songs'][0]
        assert row['name'] == '夜航星' and row['durText'] == '2:05' and row['coverUrl'].startswith('/api/img?u=https%3A')
        new = ok(port, 'POST', '/api/pl/new', {'name': '通勤'})
        lid = new['list']['id']
        assert lid == 'p1' and new['list']['n'] == 0
        assert ok(port, 'POST', '/api/pl/rename', {'listId': lid, 'name': '夜跑'})['name'] == '夜跑'
        songs = [{'name': 'Run', 'artist': 'A feat. B', 'durationS': '61'}, {'name': 'Calm', 'singer': 'C'}]
        added = ok(port, 'POST', '/api/pl/add', {'listIds': [lid, 'missing'], 'songs': songs})
        assert added['result'][0]['added'] == 2 and added['missed'] == ['missing'], added
        assert ok(port, 'POST', '/api/pl/reorder', {'listId': lid, 'from': 0, 'to': 1})['n'] == 2
        rows = ok(port, 'GET', f'/api/pl/songs?listId={lid}&offset=0&limit=1')
        assert rows['total'] == 2 and rows['offset'] == 0 and rows['limit'] == 1 and rows['songs'][0]['name'] == 'Calm'
        status, headers, exported = raw(port, 'GET', f'/api/pl/export?listId={lid}&fmt=json')
        assert status == 200 and headers['content-type'].startswith('application/json') and 'attachment' in headers['content-disposition']
        exp = json.loads(exported.decode('utf-8'))
        assert exp['version'] == 1 and exp['name'] == '夜跑' and [s['name'] for s in exp['songs']] == ['Calm', 'Run']
        status, headers, m3u = raw(port, 'GET', f'/api/pl/export?listId={lid}&fmt=m3u8')
        assert status == 200 and headers['content-type'].startswith('audio/x-mpegurl') and b'#EXTM3U' in m3u and '#EXTINF:61'.encode() in m3u
        imported = ok(port, 'POST', '/api/pl/import', {'name': '导入测试', 'fmt': 'm3u8', 'text': '#EXTM3U\n#EXTINF:90,歌手甲 - 第一首\n#EXTINF:120,歌手乙 - 第二首\n'})
        assert imported['parsed'] == 2 and imported['added'] == 2 and imported['listId'] == 'p2'
        merged = ok(port, 'POST', '/api/pl/import', {'listId': 'p2', 'fmt': 'json', 'text': json.dumps({'songs': [{'name': '第三首', 'singer': '丙'}, {'name': '第一首', 'singer': '歌手甲'}]}, ensure_ascii=False)})
        assert merged['merged'] and merged['parsed'] == 2 and merged['added'] == 1
        removed = ok(port, 'POST', '/api/pl/remove', {'listId': 'p2', 'songs': [{'name': '第二首', 'singer': '歌手乙'}]})
        assert removed['result'][0]['removed'] == 1
        temp_list = ok(port, 'POST', '/api/pl/new', {'name': '待删'})['list']['id']
        assert ok(port, 'POST', '/api/pl/delete', {'listId': temp_list})['ok']
        before = ok(port, 'GET', '/api/pl')
        print(f"  歌单 CRUD/导入导出: OK（喜欢 {before['likedCount']}，自建 {len(before['lists']) - 1}，总计 {before['total']}）", flush=True)

        # 本地媒体：16 MiB 原字节、Range、后缀 Range、HEAD；无效扩展名与越界路径拒绝。
        assert len(media) == 16 * 1024 * 1024
        mp = '/api/media?path=' + urllib.parse.quote(str(tmp / 'media.mp4'), safe='')
        status, headers, body = raw(port, 'GET', mp, timeout=60)
        assert status == 200 and body == media and headers['content-length'] == str(len(media)) and headers['accept-ranges'] == 'bytes'
        status, headers, body = raw(port, 'GET', mp, headers={'Range': 'bytes=100-199'})
        assert status == 206 and body == media[100:200] and headers['content-range'] == f'bytes 100-199/{len(media)}'
        status, headers, body = raw(port, 'GET', mp, headers={'Range': 'bytes=-64'})
        assert status == 206 and body == media[-64:] and headers['content-range'] == f'bytes {len(media)-64}-{len(media)-1}/{len(media)}'
        status, headers, body = raw(port, 'HEAD', mp)
        assert status == 200 and not body and headers['content-length'] == str(len(media))
        bad = '/api/media?path=' + urllib.parse.quote(str(tmp / 'config.json'), safe='')
        assert call(port, 'GET', bad)[0] == 400
        print('  16 MiB 本地媒体：完整/字节范围/后缀范围/HEAD 全部逐字节一致', flush=True)

        # 壁纸 iframe 的资源同源服务：只读显式放行的根，资源白名单、防目录穿越。
        wall = tmp / 'wallworkspace' / 'content' / 'testwall'
        token = base64.urlsafe_b64encode(str(wall).encode('utf-8')).decode().rstrip('=')
        for suffix, expect, needle in [('/index.html', 200, b'<title>fixture</title>'), ('/assets/a.js', 200, b'fixtureLoaded=true'), ('/style.css', 200, b'#123456')]:
            status, headers, body = raw(port, 'GET', f'/weweb/{token}{suffix}')
            assert status == expect and needle in body, (suffix, status, body[:80])
        assert raw(port, 'GET', f'/weweb/{token}/secret.exe')[0] == 404
        assert raw(port, 'GET', f'/weweb/{token}/..%2F..%2Fsecret.txt')[0] == 403
        bad_token = base64.urlsafe_b64encode(str(tmp).encode()).decode().rstrip('=')
        assert raw(port, 'GET', f'/weweb/{bad_token}/config.json')[0] == 403
        print('  网页壁纸资源：允许根内正常返回，越界/非白名单拒绝', flush=True)

        # 独立模式明确报告未迁移能力，而不是静默返回伪造数据。
        status, _, body = call(port, 'GET', '/api/search?kw=test')
        assert status == 503 and 'Python' in body['error'] and 'no-worker' in body['error']
        print('  未迁移 API 在独立模式下返回明确 503: OK', flush=True)
    finally:
        stop(port, proc, log)

    # 停掉再起：Rust 自己重新读取刚刚写的 config/playlists。
    proc, log, _ = launch(tmp, port)
    try:
        wait_health(port, proc)
        again = ok(port, 'GET', '/api/pl')
        assert again == before, (again, before)
        cfg = ok(port, 'GET', '/api/config')
        assert cfg['appearance']['accent'] == 190 and cfg['appearance']['frost'] == 28 and cfg['search_size_per_source'] == 7
        print('  Rust 重启后配置与歌单完整保留', flush=True)
    finally:
        stop(port, proc, log)

    # 反向兼容：把同一份数据交给原 Python 后端读/改，再让 Rust 读回来。
    print('  交叉重启：Python 后端读取同理数据…', flush=True)
    py_log = open(tmp / 'python-cross.log', 'wb')
    py = subprocess.Popen([sys.executable, '-X', 'utf8', str(tmp / 'app.py'), '--no-window', '--no-tray', f'--port={port}'], cwd=tmp, stdout=py_log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        hp = wait_health(port, py)
        assert hp['app'] == '1.4.2' and hp.get('engine') == 'go-music-lib'
        py_overview = ok(port, 'GET', '/api/pl')
        assert [(x['id'], x['name'], x['n']) for x in py_overview['lists']] == [(x['id'], x['name'], x['n']) for x in before['lists']]
        assert py_overview['likedKeys'] == before['likedKeys']
        py_rows = ok(port, 'GET', '/api/pl/songs?listId=p2')
        assert py_rows['total'] == 2 and [x['name'] for x in py_rows['songs']] == ['第一首', '第三首']
        changed = ok(port, 'POST', '/api/pl/rename', {'listId': 'p1', 'name': 'Python 改名'})
        assert changed['ok'] and changed['name'] == 'Python 改名'
        print('  Python 读出相同歌单并写入改名: OK', flush=True)
    finally:
        try:
            call(port, 'POST', '/api/shutdown', timeout=3)
        except Exception:
            pass
        try:
            py.wait(timeout=8)
        except Exception:
            py.kill()
        py_log.close()
    proc, log, _ = launch(tmp, port)
    try:
        wait_health(port, proc)
        after = ok(port, 'GET', '/api/pl')
        assert next(x for x in after['lists'] if x['id'] == 'p1')['name'] == 'Python 改名'
        assert after['total'] == before['total']
        print('  Rust 重新读到 Python 写入的改名（双向兼容）: OK', flush=True)
    finally:
        stop(port, proc, log)
    return after


def test_hybrid(tmp, port, expected_total):
    print('\n[2] Rust 主导 + Python 兼容工作进程 + 真实 Edge', flush=True)
    wp = free_port()
    proc, log, t0 = launch(tmp, port, worker=True, worker_port=wp)
    state = {}
    try:
        h = wait_health(port, proc, lambda v: v.get('worker') in ('ready', 'unavailable'), timeout=120)
        state = h
        if h['worker'] != 'ready':
            tail = (tmp / 'runtime' / 'rust-backend-python.log').read_text(encoding='utf-8', errors='replace')[-1200:] if (tmp / 'runtime' / 'rust-backend-python.log').exists() else ''
            raise AssertionError(f"兼容工作进程未就绪: {h} {tail}")
        print(f"  混合模式就绪: {(time.perf_counter() - t0) * 1000:.0f} ms；Rust 公开入口 + 回环兼容进程 {wp}", flush=True)
        assert h['engine'] == 'rust' and h['worker'] == 'ready' and h['sources'] == 13
        assert h['onlineEngine'] == 'go-music-lib' and h['goVersion'] == 'v1.1.11' and h['musicdl'] is None
        about = ok(port, 'GET', '/api/about')
        assert about['engine'] == 'rust' and about['runtime']['engine'] == 'rust' and about['version'] == '1.4.2'
        assert about['runtime']['onlineEngine'] == 'go-music-lib' and about['runtime']['goVersion'] == 'v1.1.11'
        assert any('go-music-lib' in x['name'] and x['license'] == 'AGPL-3.0' for x in about['licenses'])
        # 回归：传给兼容进程的根路径必须是普通本机路径，不能带 \\?\ 扩展前缀。
        worker_about = ok(wp, 'GET', '/api/about')
        worker_app_dir = worker_about['runtime']['app_dir']
        assert worker_app_dir == str(tmp), (worker_app_dir, str(tmp))
        assert not worker_app_dir.startswith('\\\\?\\'), worker_app_dir
        # 在线能力由 Python 适配到 go sidecar，Rust 只代理并保持原 JSON 结构。
        sources = ok(port, 'GET', '/api/sources', timeout=45)
        assert len(sources['sources']) == 13 and sources['size'] == 7, len(sources.get('sources', []))
        assert ok(port, 'GET', '/api/pl')['total'] == expected_total
        # Rust 写入的 config 也会同步给还活着的工作进程；接下来浏览器会从 Rust 原生入口加载页面。
        info = ok(port, 'GET', '/api/wallpaper', timeout=120)
        web = next((w for w in info.get('items', []) if w.get('kind') == 'web' and w.get('dir')), None)
        if web:
            web_path = str(Path(web['dir']) / 'index.html')
            updated = ok(port, 'POST', '/api/config', {'appearance': {'bg_kind': 'wallpaper', 'we_mode': 'pick', 'we_pick': web_path, 'accent': 265, 'glass': 31, 'frost': 22, 'viz_on': False}})
            assert updated['config']['appearance']['we_pick'] == web_path and updated['config']['appearance']['glass'] == 31
            assert ok(port, 'GET', '/api/config')['appearance']['we_pick'] == web_path
            worker_cfg = ok(wp, 'POST', '/api/config', {})  # 空更新只为了读回工作进程当前配置
            assert worker_cfg['config']['appearance']['we_pick'] == web_path, '配置没有同步到兼容工作进程'
            print(f"  /api/sources 代理 {len(sources['sources'])} 个音源；真实网页壁纸 {web.get('title') or Path(web['dir']).name}", flush=True)
            from playwright.sync_api import sync_playwright
            chromium = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Google/Chrome/Application/chrome.exe'
            pw = ctx = None
            errors = []
            try:
                pw = sync_playwright().start()
                ctx = pw.chromium.launch_persistent_context(str(tmp / 'profile'), headless=False,
                    executable_path=str(chromium) if chromium.is_file() else None,
                    args=[f'--app=http://127.0.0.1:{port}/', '--window-size=1440,1000', '--window-position=40,40', '--no-first-run',
                          '--no-default-browser-check', '--disable-features=Translate,CalculateNativeWinOcclusion',
                          '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding', '--disable-background-timer-throttling'])
                page = next((p for p in ctx.pages if p.url.startswith(f'http://127.0.0.1:{port}')), ctx.pages[0])
                page.on('pageerror', lambda e: errors.append('pageerror: ' + str(e)[:280]))
                page.wait_for_load_state('domcontentloaded', timeout=30000)
                page.wait_for_function("() => typeof S !== 'undefined' && S.inited && S.look.glass === 31", timeout=60000)
                page.wait_for_function("() => document.body.classList.contains('web-wallpaper') && document.querySelector('#bgPic iframe')", timeout=30000)
                time.sleep(2.5)
                view = page.evaluate("""(() => {
                  const f=document.querySelector('#bgPic iframe'), t=document.querySelector('.view:not(.hidden) .topic');
                  return {title:document.title, body:document.body.className, lenses:lgMap.size,
                    renderer:!!window.__liquidGLRenderer__, liquidOn:document.body.classList.contains('liquid-on'),
                    cardFrost:getComputedStyle(t).backdropFilter, iframeSrc:f.contentWindow.location.href,
                    iframeLoaded:f.contentDocument && f.contentDocument.readyState,
                    topics:document.querySelectorAll('.view:not(.hidden) .topic').length,
                    playlists:document.querySelectorAll('.sidebar-nav button,.side-item,.nav-item').length};
                })()""")
                print('  真实 Chromium 窗口渲染状态:', {k: v for k, v in view.items() if k != 'iframeSrc'}, flush=True)
                assert view['topics'] >= 12 and view['lenses'] == 0 and not view['renderer'] and not view['liquidOn'], view
                assert view['cardFrost'].startswith('blur(5.6') and view['iframeSrc'].startswith(f'http://127.0.0.1:{port}/weweb/'), view
                assert view['iframeLoaded'] == 'complete'
                BUILD.mkdir(exist_ok=True)
                page.screenshot(path=str(BUILD / 'rust-backend-live.png'))
                assert not errors, errors
                print('  Rust 原生静态/壁纸资源 + Python 兼容音源能力在前端实跑通过，截图 build/rust-backend-live.png', flush=True)
            finally:
                try:
                    if ctx: ctx.close()
                finally:
                    if pw: pw.stop()
        else:
            print('  SKIP 浏览器：本机没有可选的真实网页壁纸；接口代理与配置同步仍已验证。', flush=True)
    finally:
        stop(port, proc, log)
    # 验证清理只结束了 Rust 拉起的那个兼容进程（回环端口关闭）。
    time.sleep(.3)
    try:
        call(wp, 'GET', '/api/health', timeout=.8)
        raise AssertionError('Rust 退出后兼容工作进程仍在监听')
    except AssertionError:
        raise
    except Exception:
        pass
    print('  退出时兼容工作进程一并清理: OK', flush=True)


def test_worker_cleanup_after_parent_killed(tmp, port):
    print('\n[3] Rust 被强制结束时的兼容进程回收', flush=True)
    wp = free_port()
    proc, log, _ = launch(tmp, port, worker=True, worker_port=wp)
    try:
        h = wait_health(port, proc, lambda v: v.get('worker') == 'ready', timeout=120)
        assert h['worker'] == 'ready'
        worker_pid = call(wp, 'GET', '/api/health', timeout=3)[2]['pid']
        proc.kill()  # TerminateProcess：不经 /api/shutdown，不执行 Rust 的清理代码。
        proc.wait(timeout=5)
        deadline = time.time() + 4
        alive = True
        while time.time() < deadline:
            try:
                call(wp, 'GET', '/api/health', timeout=.5)
            except Exception:
                alive = False
                break
            time.sleep(.1)
        assert not alive, f'Rust 被强杀后，其工作进程 {worker_pid} 仍存活并监听 {wp}'
        print(f'  强制结束 Rust 后，其工作进程 {worker_pid} 随 Job 句柄关闭自动退出: OK', flush=True)
    finally:
        if proc.poll() is None:
            stop(port, proc, log)
        else:
            log.close()


def main():
    assert EXE.is_file(), f'缺少 {EXE}，先运行 rust-backend\\build.ps1'
    tmp = Path(tempfile.mkdtemp(prefix='dd-rust-test-'))
    port = free_port()
    try:
        media = make_copy(tmp)
        after = test_core(tmp, media, port)
        test_hybrid(tmp, port, after['total'])
        test_worker_cleanup_after_parent_killed(tmp, port)
        print('\nPASS：Rust 原生核心、数据双向兼容、混合模式与真实 Edge、异常退出回收全部通过。', flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
