# -*- coding: utf-8 -*-
"""队列封面跨重启回归（真实 Chromium/Edge + 隔离后端；不读真实账号/配置）。

运行：python -X utf8 tools/test_cover_queue.py
开发依赖：playwright（仅验收脚本）。没有图形界面，不操作正在运行的应用窗口。

覆盖：localStorage 里旧 sid、/api/stream、/api/cover 临时地址在页面恢复时被丢弃，
保留平台原生 play 引用与已知原始封面；旧平台条目/普通搜索条目点播时重新解析，
新封面上屏；恢复阶段不会拿着撞号的旧 sid 去请求错误封面。
"""
import io
import os
import sys
import json
import time
import shutil
import wave
import tempfile
import threading
from pathlib import Path
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-cover-ui-'))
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

import app
from playwright.sync_api import sync_playwright

checks = []


def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    checks.append(name)
    print(f'[PASS] {name}' + (f' — {detail}' if detail else ''))


def make_wav():
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b'\x00\x00' * 40000)
    return buf.getvalue()


WAV = make_wav()
BROWSERS = [
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
]
BROWSER = next((p for p in BROWSERS if os.path.isfile(p)), '')
if not BROWSER:
    raise SystemExit('需要本机 Chrome 或 Edge 才能运行界面回归')

server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{server.server_address[1]}'
ORIGIN = f'{BASE}/fixtures/origin-cover-a.jpg'       # 只作原始封面标记，由浏览器路由拦截，不访问网络
NEW_A = '/api/cover?sid=s-new-1&v=1111111111111111'
NEW_B = '/api/cover?sid=s-new-2&v=2222222222222222'
NEW_C = '/api/cover?sid=s-new-3&v=3333333333333333'
LEGACY = [
    {'kind': 'net', 'sid': 's1', 'name': '平台曲目甲', 'singer': '测试歌手', 'album': '平台专辑',
     'durationS': 201, 'sourceLabel': '酷狗音乐', 'mineKey': 'mid-fixture-1', 'qid': 'old-q-1',
     'play': {'hash': 'fixturehash', 'quality': 'high'}, 'originCover': ORIGIN,
     'url': '/api/stream?sid=s1', 'cover': '/api/cover?sid=s1', 'lyricUrl': '/api/lyric?sid=s1',
     'ext': 'flac', 'lossless': True},
    {'kind': 'net', 'sid': 's2', 'name': '旧平台占位乙', 'singer': '旧歌手', 'album': '旧专辑',
     'durationS': 190, 'sourceLabel': '酷狗音乐', 'mineKey': 'mid-fixture-2', 'qid': 'old-q-2',
     'url': '/api/stream?sid=s2', 'cover': '/api/cover?sid=s2', 'lyricUrl': '/api/lyric?sid=s2'},
    {'kind': 'net', 'sid': 's3', 'name': '普通搜索占位丙', 'singer': '测试歌手', 'album': '搜索专辑',
     'durationS': 177, 'sourceLabel': 'QQ音乐', 'qid': 'old-q-3',
     'url': '/api/stream?sid=s3', 'cover': '/api/cover?sid=s3', 'lyricUrl': '/api/lyric?sid=s3'},
    {'kind': 'fav', 'song': {'name': '收藏不动丁', 'singer': '测试歌手', 'coverUrl': '/api/coverfile?id=local-fixture'}},
]


def response(name, singer, album, cover, duration):
    return {'ok': True, 'kind': 'net', 'item': {
        'sid': cover.split('sid=')[1].split('&')[0], 'stream': True, 'pending': False, 'defer': False,
        'unavailable': False, 'name': name, 'singer': singer, 'album': album, 'durationS': duration,
        'coverUrl': cover, 'hasCover': True, 'source': 'KugouMusicClient', 'sourceLabel': '酷狗音乐',
        'ext': 'mp3', 'lossless': False, 'duration': '03:00', 'size': '4 MB', 'orig': False,
    }}


responses = [
    response('平台曲目甲', '测试歌手', '平台专辑', NEW_A, 201),
    response('重新找到的乙', '旧歌手', '实际专辑乙', NEW_B, 190),
    response('重新找到的丙', '测试歌手', '实际专辑丙', NEW_C, 177),
]
reopen_bodies, requested, errors = [], [], []

try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=BROWSER, args=['--autoplay-policy=no-user-gesture-required'])
        page = browser.new_page()

        def route_api(route, req):
            u = req.url
            requested.append(u)
            if '/api/reopen' in u:
                reopen_bodies.append(req.post_data_json)
                if not responses:
                    route.fulfill(status=404, content_type='application/json', body='{"ok":false,"error":"no fixture"}')
                    return
                route.fulfill(status=200, content_type='application/json', body=json.dumps(responses.pop(0), ensure_ascii=False))
            elif '/api/stream' in u:
                route.fulfill(status=200, content_type='audio/wav', body=WAV)
            elif '/api/cover' in u or '/fixtures/origin-cover' in u:
                # 不同修订号返回不同响应头便于确认请求确实走了新 URL；内容只用于上屏验收。
                route.fulfill(status=200, content_type='image/png', body=b'\x89PNG\r\n\x1a\nfixture')
            else:
                route.continue_()

        page.route('**/api/reopen', route_api)
        page.route('**/api/stream*', route_api)
        page.route('**/api/cover*', route_api)
        page.route('**/fixtures/origin-cover*', route_api)
        page.on('pageerror', lambda exc: errors.append(str(exc)))

        page.goto(BASE + '/', wait_until='domcontentloaded', timeout=25000)
        page.wait_for_function("typeof S !== 'undefined' && S.inited === true", timeout=25000)
        page.evaluate("q => localStorage.setItem('dd.queue', JSON.stringify({q, i: 0}))", LEGACY)
        page.reload(wait_until='domcontentloaded', timeout=25000)
        page.wait_for_function("typeof S !== 'undefined' && S.inited === true", timeout=25000)

        snap = page.evaluate("S.queue.map(t => ({kind:t.kind,name:songOfPlayable(t).name,sid:t.sid,url:t.url,cover:songOfPlayable(t).coverUrl,originCover:t.originCover,mineKey:t.mineKey,play:t.play,pending:t.pending,manual:t.manual}))")
        stored = page.evaluate("localStorage.getItem('dd.queue')")
        ok('恢复后保留全部曲目且临时 sid/直链/歌词绑定清空',
           len(snap) == 4 and all(not t.get('sid') and not t.get('url') for t in snap[:3]) and all(t.get('pending') is True for t in snap[:3]), str(snap[:3]))
        ok('旧 localStorage 中的撞号地址被立即清理', '/api/stream?sid' not in stored and 'sid=s1' not in stored and 'sid=s2' not in stored and 'sid=s3' not in stored)
        ok('平台曲目保留原始封面、原生 play 引用和 mineKey',
           snap[0]['originCover'] == ORIGIN and snap[0]['cover'] == ORIGIN and snap[0]['mineKey'] == 'mid-fixture-1' and snap[0]['play'] == {'hash': 'fixturehash', 'quality': 'high'}, str(snap[0]))
        ok('无原始地址的旧条目宁可不显图也不借用同号其他歌曲封面', snap[1]['cover'] == '' and snap[2]['cover'] == '', str(snap[1:3]))
        ok('收藏条目不属于临时网络会话，原样保留', snap[3]['kind'] == 'fav' and snap[3]['name'] == '收藏不动丁' and snap[3]['cover'] == '/api/coverfile?id=local-fixture')

        page.locator('#btnQueue').click()
        page.wait_for_selector('#qList .qrow')
        rows = page.locator('#qList .qrow')
        ok('恢复后的队列条目数正确', rows.count() == 4, str(rows.count()))
        styles = [rows.nth(i).locator('.qcover').get_attribute('style') or '' for i in range(4)]
        icons = [rows.nth(i).locator('.qcover').inner_text() for i in range(4)]
        ok('已知原始封面的条目显示原图，失配旧条目不发出错图请求', ORIGIN in styles[0] and 'background-image' not in styles[1] and 'background-image' not in styles[2] and icons[1] == '♪' and icons[2] == '♪', str(styles[:3]))
        bad_initial = [u for u in requested if '/api/cover?sid=s1' in u or '/api/cover?sid=s2' in u or '/api/cover?sid=s3' in u]
        ok('页面恢复阶段没有请求旧 sid 的代理封面', not bad_initial, str(bad_initial))
        ok('启动脚本无未捕获异常', not errors, str(errors[:2]))

        # 点平台条目：保留的原生 play 引用、原始封面随重开请求交回后端，新会话封面替换旧绑定。
        rows.nth(0).click()
        page.wait_for_function("S.queue[0].url && S.queue[0].url.includes('sid=s-new-1') && S.cur === S.queue[0]", timeout=15000)
        ok('平台条目重新解析成功，新封面覆盖旧占位', page.evaluate("S.queue[0].cover") == NEW_A and page.evaluate("S.queue[0].url").endswith('/api/stream?sid=s-new-1') and page.evaluate("S.cur.cover") == NEW_A, str(page.evaluate("({cover:S.queue[0].cover,url:S.queue[0].url})")))
        ok('平台重开请求带原始封面与原生 play 引用，不携带失效 sid', len(reopen_bodies) == 1 and reopen_bodies[0].get('name') == '平台曲目甲' and reopen_bodies[0].get('cover') == ORIGIN and reopen_bodies[0].get('play') == {'hash': 'fixturehash', 'quality': 'high'} and not reopen_bodies[0].get('sid'), str(reopen_bodies[-1]))
        ok('当前播放条已显示重新解析后的正确封面', NEW_A in (page.locator('#npCover').get_attribute('style') or '') and page.evaluate("songOfPlayable(S.cur).coverUrl") == NEW_A)

        # 点旧平台条目：没有 play 的旧记录也要能重新找到，并换成新会话的正确封面。
        rows.nth(1).click()
        page.wait_for_function("reopen => S.queue[1].url && S.queue[1].url.includes('sid=' + reopen) && S.cur === S.queue[1]", arg='s-new-2', timeout=15000)
        ok('旧平台条目重新解析成功，新封面覆盖旧占位', page.evaluate("S.queue[1].cover") == NEW_B and page.evaluate("S.queue[1].url").endswith('/api/stream?sid=s-new-2') and page.evaluate("S.cur.cover") == NEW_B, str(page.evaluate("({cover:S.queue[1].cover,url:S.queue[1].url})")))
        ok('旧平台重开请求只带歌曲元数据，不携带失效的 sid/代理封面', len(reopen_bodies) == 2 and reopen_bodies[-1].get('name') == '旧平台占位乙' and not reopen_bodies[-1].get('cover') and not reopen_bodies[-1].get('sid') and 'play' not in reopen_bodies[-1], str(reopen_bodies[-1]))
        ok('当前播放条已显示重新解析后的正确封面', NEW_B in (page.locator('#npCover').get_attribute('style') or '') and page.evaluate("songOfPlayable(S.cur).coverUrl") == NEW_B)

        # 点普通搜索入队条目：以前重启后没有任何入口能重新解析它。
        rows.nth(2).click()
        page.wait_for_function("S.queue[2].url && S.queue[2].url.includes('sid=s-new-3') && S.cur === S.queue[2]", timeout=15000)
        ok('普通搜索入队条目也能重新解析并刷新封面', page.evaluate("songOfPlayable(S.cur).coverUrl") == NEW_C and page.evaluate("S.queue[2].url").endswith('/api/stream?sid=s-new-3') and len(reopen_bodies) == 3 and reopen_bodies[-1].get('name') == '普通搜索占位丙')
        ok('恢复后的新队列保存的是新会话地址而非旧 sid', page.evaluate("JSON.parse(localStorage.getItem('dd.queue')).q.some(t => t.sid === 's-new-3')") is True and 'sid=s1' not in page.evaluate("localStorage.getItem('dd.queue')"))

        # 再模拟一次重启：新格式平台条目落盘后重新加载，已知原封面/原生 play 仍在，且仍能重建。
        responses.append(response('平台曲目甲', '测试歌手', '平台专辑', NEW_A, 201))
        page.reload(wait_until='domcontentloaded', timeout=25000)
        page.wait_for_function("typeof S !== 'undefined' && S.inited === true", timeout=25000)
        again = page.evaluate("S.queue.map(t => ({name:t.name,pending:t.pending,sid:t.sid,url:t.url,cover:songOfPlayable(t).coverUrl,originCover:t.originCover,mineKey:t.mineKey,play:t.play}))")
        ok('新格式队列再次恢复时仍保留原封面/原生引用并重新成为待解析', again[0]['pending'] is True and not again[0].get('sid') and not again[0].get('url') and again[0]['cover'] == ORIGIN and again[0]['originCover'] == ORIGIN and again[0]['play'] == {'hash': 'fixturehash', 'quality': 'high'} and again[0]['mineKey'] == 'mid-fixture-1', str(again[0]))
        page.locator('#btnQueue').click()
        page.wait_for_selector('#qList .qrow')
        page.locator('#qList .qrow').nth(0).click()
        page.wait_for_function("S.queue[0].url && S.queue[0].url.includes('sid=s-new-1') && S.cur === S.queue[0]", timeout=15000)
        ok('再次重启后点同一平台曲目仍按原始封面/play 重开', len(reopen_bodies) == 4 and reopen_bodies[-1].get('play') == {'hash': 'fixturehash', 'quality': 'high'} and reopen_bodies[-1].get('cover') == ORIGIN and page.evaluate("S.cur.cover") == NEW_A)
        ok('第二轮恢复/点播也无脚本异常', not errors, str(errors[:2]))
        browser.close()

    print(f'\nALL PASS: {len(checks)} checks')
finally:
    try:
        server.shutdown()
        server.server_close()
    except Exception:
        pass
    resolved_tmp = TMP.resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    if resolved_tmp.is_dir() and resolved_tmp.parent == temp_root and resolved_tmp.name.startswith('ddmusic-cover-ui-'):
        shutil.rmtree(resolved_tmp, ignore_errors=True)
