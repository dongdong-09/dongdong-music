# -*- coding: utf-8 -*-
"""封面身份与浏览器缓存回归（隔离临时目录，不读真实账号/配置/曲库）。

运行：python -X utf8 tools/test_cover_identity.py

验证：封面 URL 带源图修订号；模拟后端重启后同 sid 指向另一首歌时 URL 必变；
旧的无修订号 URL 与错误修订号响应不缓存；最初选定的封面优先，优先源失败
回退实际源时不把回退图缓存在错误修订号上。
"""
import io
import os
import sys
import json
import time
import shutil
import hashlib
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-cover-selftest-'))
(TMP / 'runtime').mkdir()
(TMP / 'downloads').mkdir()
os.environ['DD_MUSIC_RUNTIME_DIR'] = str(TMP / 'runtime')
os.environ['DD_MUSIC_CONFIG_PATH'] = str(TMP / 'config.json')
os.environ['NO_PROXY'] = '127.0.0.1,localhost'
os.environ['no_proxy'] = '127.0.0.1,localhost'
(TMP / 'config.json').write_text(json.dumps({
    'save_dir': str(TMP / 'downloads'), 'suspend_to_tray': False, 'frameless': False,
}), encoding='utf-8')
sys.path.insert(0, str(ROOT))

import requests
from PIL import Image
import app

checks = []


def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    checks.append(name)
    print(f'[PASS] {name}' + (f' — {detail}' if detail else ''))


def jpeg(color):
    buf = io.BytesIO()
    Image.new('RGB', (32, 32), color).save(buf, 'JPEG', quality=92)
    return buf.getvalue()


IMG = {'a.jpg': jpeg((194, 52, 61)), 'b.jpg': jpeg((39, 115, 178))}


class ImageFixture(BaseHTTPRequestHandler):
    def do_GET(self):
        data = IMG.get(urlsplit(self.path).path.lstrip('/'))
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type', 'image/jpeg')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


images = ThreadingHTTPServer(('127.0.0.1', 0), ImageFixture)
threading.Thread(target=images.serve_forever, daemon=True).start()
A = f'http://127.0.0.1:{images.server_address[1]}/a.jpg'
B = f'http://127.0.0.1:{images.server_address[1]}/b.jpg'
MISSING = f'http://127.0.0.1:{images.server_address[1]}/missing.jpg'
server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{server.server_address[1]}'


def reset_process_memory():
    """模拟新的后端进程：内存会话清空、sid 序号回到起点；不碰磁盘图片缓存。"""
    with app.ST.lock:
        app._seq[0] = 0
        for name in ('sessions', 'items', 'pending', 'cover_prefs'):
            getattr(app.ST, name).clear()


def song(name, cover):
    return app.GoTrack({
        'id': 'fixture-' + name, 'name': name, 'singer': 'Fixture', 'album': 'Cover Test',
        'durationS': 180, 'cover': cover,
    }, 'KugouMusicClient')


def cover_get(item, **query):
    u = urlsplit(item['coverUrl'] if not query else '/api/cover?' + '&'.join(f'{k}={v}' for k, v in query.items()))
    params = parse_qs(u.query)
    r = requests.get(f'{BASE}{u.path}?{u.query}', timeout=8)
    return r, params


def revision(cover_url):
    return hashlib.sha1(cover_url.encode('utf-8')).hexdigest()[:16]


try:
    reset_process_memory()
    a = app.song_to_item(song('alpha', A), 'KugouMusicClient')
    url_a = a['coverUrl']
    qa = parse_qs(urlsplit(url_a).query)
    ok('条目封面使用带修订号的地址', a['hasCover'] and qa.get('sid') == ['s1'] and qa.get('v') == [revision(A)], url_a)
    ra, pa = cover_get(a)
    ok('版本化封面返回最初源图', ra.status_code == 200 and ra.content == IMG['a.jpg'] and ra.headers.get('Content-Type') == 'image/jpeg')
    ok('源 URL 匹配的修订号可被浏览器安全缓存', pa.get('v') == [revision(A)] and 'immutable' in ra.headers.get('Cache-Control', '') and 'private' in ra.headers.get('Cache-Control', ''), ra.headers.get('Cache-Control', ''))

    # 新进程把 s1 分给另一首歌：同一 sid，但封面地址必须有不同修订号。
    reset_process_memory()
    b = app.song_to_item(song('beta', B), 'KugouMusicClient')
    qb = parse_qs(urlsplit(b['coverUrl']).query)
    ok('重启同 sid 换歌后封面 URL 不再相同', qa.get('sid') == qb.get('sid') == ['s1'] and url_a != b['coverUrl'] and qb.get('v') == [revision(B)], b['coverUrl'])
    rb, pb = cover_get(b)
    ok('新修订号地址绕过旧缓存并返回新歌封面', rb.status_code == 200 and rb.content == IMG['b.jpg'] and rb.content != ra.content and 'immutable' in rb.headers.get('Cache-Control', ''))
    rold = requests.get(BASE + '/api/cover?sid=s1', timeout=8)
    ok('遗留无修订号 URL 返回当前新图但禁止缓存', rold.status_code == 200 and rold.content == IMG['b.jpg'] and rold.headers.get('Cache-Control') == 'no-store', rold.headers.get('Cache-Control', ''))
    rwrong = requests.get(BASE + '/api/cover?sid=s1&v=' + revision(A), timeout=8)
    ok('错误修订号不把回退图缓存在旧键上', rwrong.status_code == 200 and rwrong.content == IMG['b.jpg'] and rwrong.headers.get('Cache-Control') == 'no-store', rwrong.headers.get('Cache-Control', ''))

    # 最初选定源的封面必须稳定；实际播放源换了也不跟着换图。
    reset_process_memory()
    first = app.song_to_item(song('gamma', A), 'KugouMusicClient')
    app.song_to_item(song('gamma', B), 'NeteaseMusicClient', 's1')
    with app.ST.lock:
        again = dict(app.ST.items['s1'])
        remembered = app.ST.cover_prefs.get('s1')
    ok('实际播放源变更但原选封面保持不变', again['coverUrl'] == first['coverUrl'] and remembered == A and cover_get(again)[0].content == IMG['a.jpg'])

    # 优先封面失败才回退实际源；回退响应不得按优先源的修订号长期缓存。
    reset_process_memory()
    sid = app.nextid('s')
    app._remember_cover(sid, MISSING)
    fallback = app.song_to_item(song('delta', B), 'KugouMusicClient', sid)
    rf = requests.get(BASE + fallback['coverUrl'], timeout=8)
    ok('优先封面缺失时可回退实际源且不缓存回退响应', rf.status_code == 200 and rf.content == IMG['b.jpg'] and rf.headers.get('Cache-Control') == 'no-store', rf.headers.get('Cache-Control', ''))

    no_cover = app.song_to_item(song('epsilon', ''), 'KugouMusicClient')
    ok('无封面曲目不生成伪封面地址', no_cover['hasCover'] is False and no_cover['coverUrl'] == '')
    print(f'\nALL PASS: {len(checks)} checks')
finally:
    for srv in (server, images):
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
    resolved_tmp = TMP.resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    if resolved_tmp.is_dir() and resolved_tmp.parent == temp_root and resolved_tmp.name.startswith('ddmusic-cover-selftest-'):
        shutil.rmtree(resolved_tmp, ignore_errors=True)
