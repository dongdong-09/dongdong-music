# -*- coding: utf-8 -*-
"""go-music-lib 在线引擎自测（隔离临时目录；不读真实账号/收藏/下载目录）。

运行：python -X utf8 tools/test_go_engine.py
覆盖：元数据优先搜索、受控解析、并发去重/上限、试听拒绝、QQ 短版替补、
Range 取流、完整下载与 mutagen 校验、歌词、手动指定平台。
"""
import os
import sys
import json
import time
import shutil
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-go-selftest-'))
(TMP / 'runtime').mkdir()
(TMP / 'downloads').mkdir()
os.environ['DD_MUSIC_RUNTIME_DIR'] = str(TMP / 'runtime')
os.environ['DD_MUSIC_CONFIG_PATH'] = str(TMP / 'config.json')
(TMP / 'config.json').write_text(json.dumps({
    'save_dir': str(TMP / 'downloads'), 'search_size_per_source': 5,
    'download_concurrency': 2, 'suspend_to_tray': False, 'frameless': False,
    'online_engine': 'go', 'go_resolve_concurrency': 2, 'go_auto_fallback': True,
}), encoding='utf-8')
sys.path.insert(0, str(ROOT))

import requests
from http.server import ThreadingHTTPServer
import app

checks = []


def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    checks.append(name)
    print(f'[PASS] {name}' + (f' — {detail}' if detail else ''))


def wait_for(fn, timeout=15, step=0.06):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(step)
    return last


def windows_alive(pid):
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        if not k.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == 259
    finally:
        k.CloseHandle(h)


server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
server.daemon_threads = True
port = server.server_address[1]
app.PORT = port
app.UI_PORT[0] = app.SERVER_PORT[0] = port
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{port}'
real_backend_fn = app._go_backend

try:
    ok('隔离目录生效', app.RUNTIME_DIR == str(TMP / 'runtime') and app.CONFIG_PATH == str(TMP / 'config.json'))
    ok('默认 go 模式且未导入 musicdl', app.GO_ENABLED and app.musicdl_mod is None)
    h = requests.get(BASE + '/api/health', timeout=5).json()
    ok('health 标注 go 引擎且懒启动', h.get('engine') == 'go-music-lib' and h.get('goVersion') == 'v1.1.11'
       and h.get('backend', {}).get('running') is False and app.musicdl_mod is None)
    cats = requests.get(BASE + '/api/sources', timeout=5).json()
    ok('音源目录来自 go 能力表', len(cats.get('sources') or []) == 13 and any(s['id'] == 'MiguMusicClient' for s in cats['sources']))
    charts = requests.get(BASE + '/api/reco/topics', timeout=5).json().get('charts') or []
    ok('推荐榜单只展示已验证的网易入口', len(charts) == 4 and all(c['source'] == 'NeteaseMusicClient' for c in charts))

    # 1) 元数据搜索不触发 inspect；HTTP 并发点播同一 sid 只解析一次。
    r = requests.get(BASE + '/api/search', params={'kw': '周杰伦 稻香', 'srcs': 'MiguMusicClient', 'n': 3, 'dbg': 1}, timeout=10)
    ok('搜索 API 可启动 job', r.status_code == 200 and r.json().get('job'), r.text[:80])
    jid = r.json()['job']
    job = wait_for(lambda: (lambda j: j if j.get('done') else None)(requests.get(BASE + '/api/search/' + jid, timeout=5).json()), 15)
    ok('元数据 job 完成', bool(job) and job['progress'].get('MiguMusicClient') == 'ok' and len(job['results']) >= 1)
    pick = next((x for x in job['results'] if x['name'] == '稻香' and '周杰伦' in x['singer']), job['results'][0])
    sid = pick['sid']
    stats0 = app.GO_BACKEND.health()['stats']
    ok('搜索只出 pending 元数据', pick['pending'] is True and pick['stream'] is False and pick['ext'] == '')
    ok('搜索阶段 inspect=0', stats0['inspect_calls'] == 0, f"search_calls={stats0['search_calls']}")

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=5) as pool:
        replies = list(pool.map(lambda _: requests.post(BASE + '/api/resolve', json={'sid': sid}, timeout=5).json(), range(5)))
    ok('五次并发点播均被接受/去重', all(x.get('pending') and x.get('queue', {}).get('accepted') == 1 for x in replies))
    cur = wait_for(lambda: (lambda it: it if it.get('stream') or it.get('unavailable') else None)(requests.get(BASE + '/api/item?sid=' + sid, timeout=5).json()['item']), 15)
    stats1 = app.GO_BACKEND.health()['stats']
    ok('同 sid 并发只发生一次 inspect', cur and cur.get('stream') and stats1['inspect_calls'] - stats0['inspect_calls'] == 1,
       f"delta={stats1['inspect_calls'] - stats0['inspect_calls']}")
    ok('原平台咪咕解析成功', cur['source'] == 'MiguMusicClient' and cur['ext'] == 'mp3' and cur['ok'] and cur['pending'] is False)

    # 2) 代理 Range 206 与全量下载完整性。
    r = requests.get(BASE + '/api/stream', params={'sid': sid}, headers={'Range': 'bytes=0-65535'}, stream=True, timeout=25)
    chunk = r.raw.read(65536)
    r.close()
    ok('流代理支持 Range 206', r.status_code == 206 and len(chunk) == 65536 and r.headers.get('Content-Type') == 'audio/mpeg'
       and r.headers.get('Content-Range', '').startswith('bytes 0-65535/'), r.headers.get('Content-Range', ''))
    ok('返回真实 MP3 帧（ID3 头）', chunk[:3] == b'ID3', chunk[:3].hex())
    tid = requests.post(BASE + '/api/download', json={'sids': [sid]}, timeout=5).json()['tasks'][0]
    task = wait_for(lambda: next((dict(t) for t in requests.get(BASE + '/api/tasks', timeout=5).json()['tasks']
                                   if t['tid'] == tid and t['state'] in ('done', 'failed')), None), 50, 0.15)
    ok('下载任务完整成功', task and task['state'] == 'done' and task['pct'] == 100 and task['got'] == task['total'] and task['got'] > 0,
       f"{task.get('got') if task else 0} bytes")
    if task and task.get('path'):
        p = os.path.abspath(task['path'])
        allowed = os.path.abspath(app.CONFIG['save_dir'])
        ok('输出仅在隔离下载目录且大小一致', p.startswith(allowed + os.sep) and os.path.isfile(p) and os.path.getsize(p) == task['got'])
        from mutagen import File as MFile
        mf = MFile(p)
        ok('mutagen 识别完整音频与时长', mf is not None and mf.info.length > 180 and int(getattr(mf.info, 'bitrate', 0)) >= 128000,
           f'{type(mf).__name__} {mf.info.length:.2f}s {getattr(mf.info, "bitrate", 0)}bps')
        os.remove(p)
        ok('清理本次测试下载文件', not os.path.exists(p))
    r = requests.get(BASE + '/api/lyric', params={'sid': sid}, timeout=15)
    ok('歌词来自 go 且过滤占位', r.status_code == 200 and len(app.re.findall(r'\[\d+:\d+', r.text)) >= 3 and '纯音乐 / 无歌词' not in r.text,
       f'{len(r.text)} chars')

    # 收藏/歌单重开：只给原名、歌手、时长和封面，重新从 go 多源搜索并受控解析，不用旧 musicdl。
    reopened = requests.post(BASE + '/api/reopen', json={'name': '稻香', 'singer': '周杰伦', 'durationS': 223.5}, timeout=20).json()
    ritem = reopened.get('item') or {}
    ok('重开歌曲返回新会话且先列元数据', reopened.get('ok') and reopened.get('kind') == 'net' and ritem.get('pending') is True
       and ritem.get('source') in ('MiguMusicClient', 'KuwoMusicClient', 'NeteaseMusicClient', 'QQMusicClient', 'KugouMusicClient'), ritem.get('name', ''))
    rcur = wait_for(lambda: (lambda it: it if it.get('stream') or it.get('unavailable') else None)(requests.get(BASE + '/api/item?sid=' + ritem.get('sid', ''), timeout=5).json().get('item') or {}), 18)
    ok('重开歌曲显式解析后来源真实且可播', bool(rcur) and rcur.get('stream') and rcur.get('pending') is False and rcur.get('durationS', 0) >= 180
       and rcur.get('source') in ('MiguMusicClient', 'KuwoMusicClient') and rcur.get('ok'), f"{rcur.get('sourceLabel') if rcur else ''} {rcur.get('durationS') if rcur else 0}s")
    rr = requests.get(BASE + '/api/stream', params={'sid': ritem.get('sid')}, headers={'Range': 'bytes=0-2047'}, stream=True, timeout=20)
    rsample = rr.raw.read(2048); rr.close()
    ok('重开后的会话可真实取流', rr.status_code in (200, 206) and len(rsample) == 2048 and rsample[:3] in (b'ID3', b'fLa'), rr.headers.get('Content-Type', ''))

    # 3) QQ 百余秒短版：显式解析时替换为同歌同歌手的完整咪咕/酷我录音，并如实反映实际来源。
    before_qq = app.GO_BACKEND.health()['stats']
    qq_jid = app.start_search('周杰伦 晴天', ['QQMusicClient'], 5)
    job = wait_for(lambda: (lambda j: j if j and j.get('done') else None)(app.ST.jobs.get(qq_jid)), 15)
    ok('QQ 元数据搜索完成且不解析', bool(job) and job['progress'].get('QQMusicClient') == 'ok'
       and app.GO_BACKEND.health()['stats']['inspect_calls'] == before_qq['inspect_calls'])
    short = next((x for x in job['results'] if x['name'] == '晴天' and x['singer'] == '周杰伦'), None)
    ok('QQ 搜索找到周杰伦《晴天》', short is not None, f'{len(job["results"])} rows')
    before = app.GO_BACKEND.health()['stats']
    app._go_enqueue_resolve([short['sid']], explicit=False)
    prefetched = app._go_wait_resolved(short['sid'], 12)
    ok('QQ 短版被预取时不直接交付，只转 defer 留待点播', prefetched.get('defer') is True and prefetched.get('pending') is False
       and not prefetched.get('stream') and not prefetched.get('unavailable') and short['sid'] in app.ST.pending
       and app.GO_BACKEND.health()['stats']['inspect_calls'] - before['inspect_calls'] == 1)
    ok('预取短版不触发跨源搜索', app.GO_BACKEND.health()['stats']['search_calls'] == before['search_calls'])
    requests.post(BASE + '/api/resolve', json={'sid': short['sid']}, timeout=5)
    got = wait_for(lambda: (lambda it: it if it.get('stream') or it.get('unavailable') else None)(requests.get(BASE + '/api/item?sid=' + short['sid'], timeout=5).json()['item']), 18)
    after = app.GO_BACKEND.health()['stats']
    ok('QQ 短版显式点播自动落到完整替补', got and got['stream'] and got['source'] in ('MiguMusicClient', 'KuwoMusicClient') and got['durationS'] >= 150,
       f"{got.get('sourceLabel') if got else ''} {got.get('durationS') if got else 0}s")
    ok('替补最多一个平台、原平台+替补共两次 inspect', after['inspect_calls'] - before['inspect_calls'] == 2
       and after['search_calls'] - before['search_calls'] == 1, f"inspect_delta={after['inspect_calls'] - before['inspect_calls']}")
    ok('替补成功计数且不谎称 QQ 原曲', app._GO_SCHED['short_fallbacks'] >= 1 and got['source'] != 'QQMusicClient' and not got.get('shortVersion'))
    r = requests.get(BASE + '/api/stream', params={'sid': short['sid']}, headers={'Range': 'bytes=0-1023'}, stream=True, timeout=25)
    sample = r.raw.read(1024); r.close()
    ok('替补后的播放会话可真实取流', r.status_code in (200, 206) and len(sample) == 1024 and sample[:3] == b'ID3')

    # 4) 手动指定平台：只能本平台，且当前短版可手动切到完整咪咕。
    r = requests.post(BASE + '/api/playback-source', json={'source': 'MiguMusicClient', 'name': '晴天', 'singer': '周杰伦', 'durationS': 116}, timeout=20).json()
    ok('手动指定咪咕可从短版切到完整版', r.get('ok') is True and r.get('source') == 'MiguMusicClient' and r.get('ext') == 'mp3', str(r.get('error') or r.get('size')))
    r = requests.post(BASE + '/api/playback-source', json={'source': 'QQMusicClient', 'name': '晴天', 'singer': '周杰伦', 'durationS': 269}, timeout=20).json()
    ok('手动指定 QQ 不拿百余秒版本冒充完整原曲', r.get('ok') is False)

    # 5) 用假后端验证 preview_only、预取失败 defer、显式失败 unavailable，以及 worker 并发上限。
    #    不调用真实流/搜索，不修改真实会上；原 _go_backend 在 finally 恢复。
    class FakeBackend:
        def __init__(self):
            self.lock = threading.Lock(); self.active = 0; self.max_active = 0; self.calls = 0; self.mode = 'invalid'
        def inspect(self, meta, **kw):
            with self.lock:
                self.calls += 1; self.active += 1; self.max_active = max(self.max_active, self.active)
            try:
                time.sleep(0.16)
                if self.mode == 'preview':
                    return {'valid': True, 'status': 'valid', 'preview_only': True, 'url': 'http://invalid.example/x.mp3', 'size_bytes': 500000}
                return {'valid': False, 'status': 'invalid', 'reason': 'not_found', 'preview_only': False}
            finally:
                with self.lock:
                    self.active -= 1

    fake = FakeBackend()
    old_auto = app.CONFIG.get('go_auto_fallback')
    app.CONFIG['go_auto_fallback'] = False
    app._go_backend = lambda: fake
    def make_fake(tag):
        meta = {'id': 'fake-' + tag, 'vendor': 'netease', 'source': 'NeteaseMusicClient', 'name': '测试曲' + tag,
                'singer': '测试歌手', 'album': '', 'durationS': 220, 'cover': '', 'extra': {}}
        track = app.GoTrack(meta, 'NeteaseMusicClient')
        item = app.song_to_item(track, 'NeteaseMusicClient')
        return item['sid']
    many = [make_fake(str(i)) for i in range(6)]
    app._go_enqueue_resolve(many, explicit=False)
    app._go_wait_resolved(many[-1], 8)
    states = [app.ST.items[s] for s in many]
    ok('预取 worker 有界且确实并行', fake.max_active == 2 and fake.calls == 6, f'max_active={fake.max_active}, calls={fake.calls}')
    ok('预取失败只转 defer，保留元数据待显式重试', all(it.get('defer') is True and it.get('pending') is False and not it.get('unavailable') for it in states)
       and all(s in app.ST.pending for s in many))
    fake.mode = 'preview'
    app._go_enqueue_resolve([many[0]], explicit=True)
    cur = app._go_wait_resolved(many[0], 5)
    ok('preview_only 即使 valid 也绝不交付', cur.get('unavailable') is True and not cur.get('stream') and cur.get('pending') is False and cur.get('defer') is False)
    ok('显式失败给出可解释错误并移除待解析标记', '试听' in cur.get('resolveError', '') and many[0] not in app.ST.pending, cur.get('resolveError', ''))
    app._go_backend = real_backend_fn
    app.CONFIG['go_auto_fallback'] = old_auto

    # 6) 结束后真实 sidecar 退出、无残留进程；临时目录只删除本次前缀目录。
    pid = app.GO_BACKEND.health().get('pid')
    app.shutdown_online_backend()
    time.sleep(0.4)
    ok('shutdown 后后端停止且子进程退出', app.GO_BACKEND.health().get('running') is False and not windows_alive(pid), f'pid={pid}')
    print(f'\nALL PASS: {len(checks)} checks')
finally:
    app._go_backend = real_backend_fn
    try:
        server.shutdown(); server.server_close()
    except Exception:
        pass
    try:
        app.shutdown_online_backend()
    except Exception:
        pass
    resolved_tmp = TMP.resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    if resolved_tmp.is_dir() and resolved_tmp.parent == temp_root and resolved_tmp.name.startswith('ddmusic-go-selftest-'):
        shutil.rmtree(resolved_tmp, ignore_errors=True)
