# -*- coding: utf-8 -*-
"""平台音乐 → 我的歌单 → 指定歌曲下载（真实浏览器 + 真实下载引擎，隔离验收）。

    python -X utf8 tools\\test_mine_download.py
    python -X utf8 tools\\test_mine_download.py --exe   # 解压发行 zip，用真实 Rust 默认入口验收

账号接口使用一份假的“网易云已登录、含一张一首歌的歌单”响应，只用于让页面显示平台歌单；
不读取本机账号、Cookie、config.json、收藏或下载目录。点下下载按钮之后，/api/reopen、
/api/download、/api/tasks 全部走真实后端和 go-music-lib，公网在线取流并验证落盘音频。
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import requests
from playwright.sync_api import sync_playwright

TITLE, SINGER, DURATION_S = '稻香', '周杰伦', 223


def free_port():
    for port in range(45100, 47000):
        with socket.socket() as s:
            try:
                s.bind(('127.0.0.1', port))
                return port
            except OSError:
                continue
    raise RuntimeError('找不到空闲的固定测试端口')


def free_port_pair():
    for port in range(45100, 47000, 2):
        with socket.socket() as a, socket.socket() as b:
            try:
                a.bind(('127.0.0.1', port))
                b.bind(('127.0.0.1', port + 1))
                return port
            except OSError:
                continue
    raise RuntimeError('找不到连续空闲的固定测试端口')


def wait_for(fn, timeout, step=0.2):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(step)
    return last


def main():
    tmp = Path(tempfile.mkdtemp(prefix='ddmusic-mine-dl-test-'))
    runtime, downloads = tmp / 'runtime', tmp / 'downloads'
    downloads.mkdir()
    exe_mode = '--exe' in sys.argv
    cfg = {
        'save_dir': str(downloads), 'search_size_per_source': 5,
        'download_concurrency': 2, 'online_engine': 'go', 'go_auto_fallback': True,
        'update_check': False, 'suspend_to_tray': False, 'frameless': False, 'tray': False,
        'appearance': {'motion': False, 'viz_on': False},
    }
    env = os.environ.copy()
    env['PYTHONUTF8'] = '1'
    port = free_port_pair() if exe_mode else free_port()
    base = f'http://127.0.0.1:{port}'
    if exe_mode:
        archive = ROOT / 'dist' / 'dongdong-music-1.4.2-x64-exe.zip'
        stage = tmp / 'package'
        with zipfile.ZipFile(archive) as z:
            assert z.testzip() is None
            z.extractall(stage)
        pkg = stage / 'dongdong-music-1.4.2'
        # 只改隔离解压副本，让它把测试音频落到本次临时目录。
        (pkg / 'config.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')
        env.pop('DD_MUSIC_RUNTIME_DIR', None)
        env.pop('DD_MUSIC_CONFIG_PATH', None)
        cmd = [str(pkg / '冬冬音乐.exe'), f'--root={pkg}', f'--port={port}',
               f'--worker-port={port + 1}', '--no-shell']
        cwd = str(pkg)
    else:
        runtime.mkdir()
        (tmp / 'config.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')
        env.update({'DD_MUSIC_RUNTIME_DIR': str(runtime), 'DD_MUSIC_CONFIG_PATH': str(tmp / 'config.json')})
        cmd = [sys.executable, '-X', 'utf8', str(ROOT / 'app.py'), '--no-window', '--no-tray', f'--port={port}']
        cwd = str(ROOT)
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    pw = browser = None
    seen, errors = [], []
    try:
        for _ in range(120):
            try:
                h = requests.get(base + '/api/health', timeout=0.8).json()
                if h.get('ok') and proc.poll() is None and (not exe_mode or h.get('worker') == 'ready'):
                    break
            except Exception:
                if proc.poll() is not None:
                    raise RuntimeError(f'隔离服务提前退出（exit {proc.returncode}）')
            time.sleep(0.25)
        else:
            raise RuntimeError('隔离服务没有启动')
        if exe_mode:
            assert h.get('engine') == 'rust' and h.get('worker') == 'ready', h
            print(f'[模式] 发行包真实默认入口 Rust → Python 兼容进程 → go 引擎 · 隔离端口 {port}/{port + 1}', flush=True)
        else:
            assert h.get('engine') == 'go-music-lib', h

        pw = sync_playwright().start()
        chrome = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Google/Chrome/Application/chrome.exe'
        browser = pw.chromium.launch(
            headless=True, executable_path=str(chrome) if chrome.is_file() else None,
            args=['--no-first-run', '--no-default-browser-check', '--disable-extensions', '--disable-sync',
                  '--disable-background-networking', '--disable-component-update'],
        )
        ctx = browser.new_context(viewport={'width': 1280, 'height': 900}, locale='zh-CN')
        page = ctx.new_page()
        page.on('pageerror', lambda e: errors.append('pageerror: ' + str(e)[:300]))
        page.on('console', lambda m: errors.append('console.error: ' + m.text[:300]) if m.type == 'error' else None)
        page.on('request', lambda r: seen.append((r.method, urlparse(r.url).path, r.post_data)) if urlparse(r.url).path.startswith('/api/') else None)

        def account_fixture(route):
            path = urlparse(route.request.url).path
            now = int(time.time())
            if path == '/api/account/status':
                data = {'ok': True, 'platforms': {'netease': {
                    'key': 'netease', 'label': '网易云音乐', 'mark': '云', 'mode': 'account',
                    'supports': {'qr': True, 'daily': True, 'fm': True}, 'loggedIn': True,
                    'nickname': '离线测试账号', 'avatar': '', 'uinMasked': '0000', 'vipType': 0, 'savedAt': now,
                }}}
            elif path == '/api/account/netease/playlists':
                data = {'ok': True,
                        'created': [{'id': '900001', 'name': '通勤测试歌单', 'cover': '', 'trackCount': 1, 'dirid': 0, 'creator': '离线测试账号'}],
                        'fav': [], 'liked': {'id': '900002', 'name': '我喜欢的音乐', 'cover': '', 'trackCount': 0, 'dirid': 0}}
            elif path == '/api/account/netease/daily':
                data = {'ok': True, 'date': '2026-12-21', 'name': '每日推荐', 'tracks': []}
            elif path == '/api/account/netease/fm':
                data = {'ok': True, 'tracks': []}
            elif path == '/api/account/netease/tracks':
                # 形状与 app.py:acct_track / ncm_action_tracks 一致；只有元数据，没有任何 sid/直链。
                data = {'ok': True, 'offset': 0, 'name': '通勤测试歌单', 'total': 1, 'tracks': [{
                    'name': TITLE, 'singer': SINGER, 'album': '魔杰座', 'mid': '', 'songId': 186016,
                    'cover': '', 'durationS': DURATION_S,
                }]}
            else:
                return route.abort()
            return route.fulfill(status=200, content_type='application/json; charset=utf-8',
                                 body=json.dumps(data, ensure_ascii=False))

        page.route('**/api/account/**', account_fixture)
        page.goto(base + '/', wait_until='domcontentloaded', timeout=30000)
        page.wait_for_function("() => typeof S !== 'undefined' && S.inited", timeout=30000)
        page.click('.nav-item[data-view="mine"]')
        page.wait_for_function("() => S.mine && S.mine.account && S.mine.real !== '' && !S.mine.listsBusy", timeout=15000)

        card = page.locator('#mineCreated .plcard').filter(has_text='通勤测试歌单').first
        assert card.count() == 1, '登录后的「我的歌单」没有显示测试歌单'
        card.click()
        page.wait_for_function("() => S.view === 'mineone' && document.querySelectorAll('#mineTracks .row.mine-track').length === 1", timeout=15000)
        row = page.locator('#mineTracks .row.mine-track').first
        assert TITLE in row.inner_text() and SINGER in row.inner_text(), row.inner_text()
        dl = row.locator('[data-act="dl"]')
        assert dl.count() == 1 and dl.is_visible() and dl.is_enabled() and dl.get_attribute('title') == '下载这一首'

        # 三个操作都要落在行内且互不重叠：喜欢 / 下载 / 播放。
        boxes = row.evaluate("""row => {
          const r = row.getBoundingClientRect();
          const acts = [...row.querySelectorAll('.row-act > *')].map(e => {
            const b = e.getBoundingClientRect(); return {label:e.title, left:b.left, right:b.right, top:b.top, bottom:b.bottom};
          });
          return {right:r.right, client:row.clientWidth, scroll:row.scrollWidth, acts};
        }""")
        acts = boxes['acts']
        assert len(acts) == 3 and [a['label'] for a in acts] == ['喜欢（收进「我喜欢的音乐」）', '下载这一首', '播放'], acts
        assert all(acts[i]['right'] <= acts[i + 1]['left'] + 0.5 for i in range(2)), acts
        assert acts[-1]['right'] <= boxes['right'] + 0.5 and boxes['scroll'] <= boxes['client'] + 1, boxes
        print('[PASS] 我的歌单详情每首歌都有可见、可点、不挤出行的下载按钮', flush=True)

        # 等待页面正常的预取拿到会话；点击下载应直接复用，不再重复 reopen。
        page.wait_for_function("""() => { const m=S.mine, t=m.dirTracks[0], h=m.pool.get(mineSig(t));
          return !!(h && h.sid && !h.unavailable); }""", timeout=35000)
        reuse = page.evaluate("() => { const m=S.mine,t=m.dirTracks[0],h=m.pool.get(mineSig(t)); return {sid:h.sid, stream:!!h.stream, src:h.sourceLabel||''}; }")
        opened_before = len([1 for m, p, _ in seen if m == 'POST' and p == '/api/reopen'])
        assert opened_before == 1, f'预取应只 reopen 一次，实际 {opened_before}'
        dl.click()
        # 点下后立刻锁定按钮，不给连点重复建任务的机会。
        page.wait_for_function("() => S.view === 'tasks'", timeout=30000)
        page.wait_for_function("() => document.querySelectorAll('#taskList .row').length === 1", timeout=10000)
        opened_after = len([1 for m, p, _ in seen if m == 'POST' and p == '/api/reopen'])
        assert opened_after == opened_before, f'已有会话却重复 reopen：{opened_before} -> {opened_after}'
        dl_posts = [json.loads(body) for m, p, body in seen if m == 'POST' and p == '/api/download']
        assert dl_posts == [{'sids': [reuse['sid']]}], dl_posts
        print(f'[PASS] 点击单曲下载复用预取会话 {reuse["sid"]}，只提交一个下载任务', flush=True)

        task = wait_for(lambda: next((t for t in requests.get(base + '/api/tasks', timeout=5).json().get('tasks', [])
                                      if t.get('state') in ('done', 'failed')), None), 75)
        assert task and task.get('state') == 'done', task
        path = Path(task['path'])
        assert path.is_file() and path.resolve().is_relative_to(downloads.resolve()), task
        assert path.stat().st_size == task['got'] == task['total'] > 100000, task
        assert not list(downloads.glob('*.part')), '下载完成后不应残留 .part'
        with path.open('rb') as f:
            magic = f.read(3)
        assert magic == b'ID3' or magic[:2] in (b'\xff\xfb', b'\xff\xf3', b'\xff\xf2'), magic
        from mutagen import File as MFile
        audio = MFile(str(path))
        assert audio is not None and 180 < audio.info.length < 260, getattr(audio, 'info', None)
        assert task.get('error', '') == '', task
        try:
            page.wait_for_function("""() => { const row=document.querySelector('#taskList .row.task');
                return !!row && row.dataset.state === 'done' && row.querySelector('.bar.done') && row.querySelector('[data-act="reveal"]'); }""", timeout=15000)
        except Exception:
            print('DEBUG task view:', page.evaluate("""() => ({view:S.view, tasks:S.tasks, badge:document.querySelector('#taskBadge').textContent,
                summary:document.querySelector('#taskSummary').textContent, list:document.querySelector('#taskList').innerText,
                html:document.querySelector('#taskList').innerHTML.slice(0,1200), timer:!!S.taskTimer})"""), flush=True)
            raise
        ui_text = page.locator('#taskList').inner_text()
        assert TITLE in ui_text and path.name in ui_text and '打开位置' in ui_text and '100.0%' in ui_text, ui_text
        assert '完成 1' in page.locator('#taskSummary').inner_text(), page.locator('#taskSummary').inner_text()
        assert not errors, errors
        print('[PASS] 平台歌单指定歌曲真实下载完成并出现在下载页', flush=True)
        print(f'  文件：{path.name} · {task["got"]:,} 字节 · {audio.info.length:.2f} 秒 · {task.get("sourceLabel", "")} · {reuse["src"]}', flush=True)

        # 以下的 reopen / download 使用受控响应，只验证同一套真实按钮和前端状态机：
        # 冷启动、预取失效重开、重复点击、来源找不到、入队失败、任务创建失败、本地已有。
        page.wait_for_function("() => mineResolving.size === 0", timeout=10000)
        mock = {'mode': 'net', 'seq': 0, 'reopen': 0, 'downloads': []}

        def mock_reopen(route):
            mock['reopen'] += 1
            if mock['mode'] == 'missing':
                return route.fulfill(status=404, content_type='application/json; charset=utf-8',
                                     body=json.dumps({'error': '音源里没找到这首歌'}, ensure_ascii=False))
            if mock['mode'] == 'local':
                return route.fulfill(status=200, content_type='application/json; charset=utf-8',
                                     body=json.dumps({'ok': True, 'kind': 'local', 'item': {'id': 'local-test', 'path': str(downloads / '已有.mp3')}}, ensure_ascii=False))
            mock['seq'] += 1
            return route.fulfill(status=200, content_type='application/json; charset=utf-8',
                                 body=json.dumps({'ok': True, 'kind': 'net', 'item': {
                                     'sid': f'mock-dl-{mock["seq"]}', 'name': TITLE, 'singer': SINGER,
                                     'sourceLabel': '测试音源', 'pending': True}}, ensure_ascii=False))

        def mock_download(route):
            mock['downloads'].append(json.loads(route.request.post_data or '{}'))
            if mock['mode'] == 'empty':
                return route.fulfill(status=200, content_type='application/json', body='{"tasks":[]}')
            if mock['mode'] == 'boom':
                return route.fulfill(status=500, content_type='application/json; charset=utf-8',
                                     body=json.dumps({'error': '模拟网络错误'}, ensure_ascii=False))
            return route.fulfill(status=200, content_type='application/json',
                                 body=json.dumps({'tasks': [f'mock-task-{len(mock["downloads"])}']}))

        page.route('**/api/reopen', mock_reopen)
        page.route('**/api/download', mock_download)

        def show_row():
            # 去下载页再回来，详情上下文会按产品逻辑收掉；走真实入口重新点开我的歌单。
            page.evaluate("() => showView('mine')")
            page.wait_for_function("() => S.view === 'mine' && !document.querySelector('#view-mine').classList.contains('hidden')", timeout=5000)
            card.click()
            page.wait_for_function("""() => { const b=document.querySelector('#mineTracks .row.mine-track [data-act="dl"]');
                return S.view === 'mineone' && !!b && !b.disabled && b.getClientRects().length > 0; }""", timeout=5000)

        def clear_pool():
            # 阻止自动预取在本组受控用例背后发真实请求；下载入口本身不读 mineRetried。
            page.evaluate("() => { const m=S.mine,t=m.dirTracks[0],s=mineSig(t); m.pool.delete(s); mineRetried.add(s); }")

        def toast_text():
            return page.locator('#toast').inner_text()

        # 1) 冷启动：池里没有会话，必须真的先 reopen，再提交它返回的 sid。
        show_row(); clear_pool()
        mock.update(mode='net')
        rp0, dl0 = mock['reopen'], len(mock['downloads'])
        row.locator('[data-act="dl"]').click()
        page.wait_for_function("() => S.view === 'tasks'", timeout=5000)
        assert mock['reopen'] == rp0 + 1 and mock['downloads'][dl0:] == [{'sids': [f'mock-dl-{mock["seq"]}']}], mock
        print('[PASS] 无预取会话时先 reopen，再下载返回的 sid', flush=True)

        # 2) 会话被播放/预取标成 unavailable：不能拿死 sid 下载，要换新会话；旧会话则直接复用。
        show_row()
        page.evaluate("() => { const m=S.mine,t=m.dirTracks[0],s=mineSig(t); m.pool.set(s,{sid:'dead-sid',unavailable:true,sig:s}); mineRetried.add(s); }")
        mock.update(mode='net')
        rp0, dl0 = mock['reopen'], len(mock['downloads'])
        row.locator('[data-act="dl"]').click()
        page.wait_for_function("() => S.view === 'tasks'", timeout=5000)
        fresh_sid = f'mock-dl-{mock["seq"]}'
        assert mock['reopen'] == rp0 + 1 and mock['downloads'][dl0:] == [{'sids': [fresh_sid]}], mock
        assert page.evaluate("() => S.mine.pool.get(mineSig(S.mine.dirTracks[0])).sid") == fresh_sid
        print('[PASS] 失效的预取会话不会提交，重新取回可用 sid', flush=True)

        # 3) 重复触发：同步连点两次只有第一次能拿锁、发 reopen、提交任务，结束后按钮恢复。
        show_row(); clear_pool()
        mock.update(mode='net')
        rp0, dl0 = mock['reopen'], len(mock['downloads'])
        both = page.evaluate("""async () => {
          const m=S.mine, t=m.dirTracks[0], el=document.querySelector('#mineTracks .row.mine-track');
          const b=el.querySelector('[data-act="dl"]'); m.pool.delete(mineSig(t));
          const p1=downloadMineTrack(t,el);
          const during={disabled:b.disabled,title:b.title};
          const p2=downloadMineTrack(t,el);
          const busyToast=document.querySelector('#toast').textContent;
          await Promise.all([p1,p2]);
          return {during,busyToast,after:{disabled:b.disabled,title:b.title},view:S.view};
        }""")
        assert both['during'] == {'disabled': True, 'title': '正在准备下载…'} and '正在准备下载' in both['busyToast'], both
        assert both['after'] == {'disabled': False, 'title': '下载这一首'} and both['view'] == 'tasks', both
        assert mock['reopen'] == rp0 + 1 and len(mock['downloads']) == dl0 + 1, mock
        print('[PASS] 连点只建一个任务，准备期间按钮禁用、完成后恢复', flush=True)

        # 4) 所有音源都找不到：留在当前页，给明确失败提示，不发下载请求，按钮可重试。
        show_row(); clear_pool()
        mock.update(mode='missing')
        rp0, dl0 = mock['reopen'], len(mock['downloads'])
        row.locator('[data-act="dl"]').click()
        page.wait_for_function("() => document.querySelector('#toast').textContent.includes('音源里没找到这首歌')", timeout=5000)
        state = page.evaluate("() => ({view:S.view,disabled:document.querySelector('#mineTracks .row.mine-track [data-act=dl]').disabled})")
        assert '下载失败' in toast_text() and state == {'view': 'mineone', 'disabled': False}, (toast_text(), state)
        assert mock['reopen'] == rp0 + 1 and len(mock['downloads']) == dl0, mock
        print('[PASS] 找不到音源时留在歌单并提示失败，按钮恢复可重试', flush=True)

        # 5) 本地库已有：不重复入队。
        show_row(); clear_pool()
        mock.update(mode='local')
        dl0 = len(mock['downloads'])
        row.locator('[data-act="dl"]').click()
        page.wait_for_function("() => document.querySelector('#toast').textContent.includes('已经在本地曲库')", timeout=5000)
        assert len(mock['downloads']) == dl0 and page.evaluate("() => S.view") == 'mineone'
        print('[PASS] 本地已有的歌曲不重复下载，并说明原因', flush=True)

        # 6) 后端返回 200 但 tasks 为空：不能误报“已加入 0 个任务”。
        show_row(); clear_pool()
        mock.update(mode='empty')
        dl0 = len(mock['downloads'])
        row.locator('[data-act="dl"]').click()
        page.wait_for_function("() => document.querySelector('#toast').textContent.includes('暂时无法加入下载队列')", timeout=5000)
        state = page.evaluate("() => ({view:S.view,disabled:document.querySelector('#mineTracks .row.mine-track [data-act=dl]').disabled})")
        assert state == {'view': 'mineone', 'disabled': False} and len(mock['downloads']) == dl0 + 1, (toast_text(), state)
        print('[PASS] 后端未创建任务时提示无法加入队列，不切页也不误报成功', flush=True)

        # 7) 入队请求本身报错：同一失败提示，按钮恢复。
        show_row(); clear_pool()
        mock.update(mode='boom')
        row.locator('[data-act="dl"]').click()
        page.wait_for_function("() => document.querySelector('#toast').textContent.includes('模拟网络错误')", timeout=5000)
        state = page.evaluate("() => ({view:S.view,disabled:document.querySelector('#mineTracks .row.mine-track [data-act=dl]').disabled})")
        assert '下载失败' in toast_text() and state == {'view': 'mineone', 'disabled': False}, (toast_text(), state)
        print('[PASS] 入队报错时显示真实原因并恢复按钮', flush=True)

        print('\nALL PASS: 平台歌单单曲下载浏览器验收', flush=True)
    finally:
        if browser:
            try:
                browser.close()
            except Exception:
                pass
        if pw:
            try:
                pw.stop()
            except Exception:
                pass
        if proc.poll() is None:
            try:
                requests.post(base + '/api/shutdown', timeout=3)
            except Exception:
                pass
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        # 等 sidecar 释放完临时目录句柄再清；只清理本次创建的带前缀目录。
        temp_root = Path(tempfile.gettempdir()).resolve()
        resolved = tmp.resolve()
        assert resolved.is_dir() and resolved.parent == temp_root and resolved.name.startswith('ddmusic-mine-dl-test-')
        for _ in range(30):
            shutil.rmtree(resolved, ignore_errors=True)
            if not resolved.exists():
                break
            time.sleep(0.2)


if __name__ == '__main__':
    main()
