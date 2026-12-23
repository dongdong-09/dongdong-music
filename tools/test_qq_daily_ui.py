# -*- coding: utf-8 -*-
"""QQ 每日推荐界面回归（隔离 runtime + 真实 Chromium + 纯合成数据）。

运行：python -X utf8 tools/test_qq_daily_ui.py
覆盖：折叠/未选中的入口不后台解析；展开后保留原始 qqMid；待解析回退项只尝试一次，
不会在每 3 秒的刷新里重开；只有后端核验的会员档在行内与播放器显示，点击后 audio
实际播放的是该条目的本地代理地址。
"""
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import wave
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-qq-daily-ui-'))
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


BROWSER = next((p for p in [
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
] if os.path.isfile(p)), '')
if not BROWSER:
    raise SystemExit('需要本机 Chrome 或 Edge 才能运行界面回归')


def make_wav():
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b'\x00\x00' * 80000)
    return buf.getvalue()


WAV = make_wav()
GOOD_MID, BAD_MID = 'SYNTHQQGOOD0001', 'SYNTHQQBAD00002'
GOOD_SID, BAD_SID = 's-qq-good', 's-qq-fallback'
TRACKS = [
    {'name': '合成原曲甲', 'singer': '合成歌手甲', 'album': '合成专辑甲', 'durationS': 225,
     'cover': '', 'mid': GOOD_MID, 'vendor': 'qq', 'songId': 90001},
    {'name': '合成原曲乙', 'singer': '合成歌手乙', 'album': '合成专辑乙', 'durationS': 310,
     'cover': '', 'mid': BAD_MID, 'vendor': 'qq', 'songId': 90002},
]
reopen_bodies = []
server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{server.server_address[1]}'


def platforms():
    def one(key, label, mark, mode='account'):
        return {'key': key, 'label': label, 'mark': mark, 'mode': mode,
                'supports': {'qr': True, 'daily': mode == 'account', 'fm': mode == 'account'},
                'cookieHint': '', 'loggedIn': mode == 'account', 'nickname': '合成测试账号',
                'avatar': '', 'uinMasked': 'QQ 100****01', 'vipType': 'VIP' if key == 'qq' else 0,
                'savedAt': 1700000001}
    return {'qq': one('qq', 'QQ 音乐', 'QQ'), 'netease': one('netease', '网易云音乐', '网易', 'off'),
            'kugou': one('kugou', '酷狗音乐', '酷狗', 'off'), 'kuwo': one('kuwo', '酷我音乐', '酷我', 'collect')}


def route_account(route, req):
    path = urlsplit(req.url).path
    if path == '/api/account/status':
        payload = {'ok': True, 'platforms': platforms()}
    elif path == '/api/account/qq/daily':
        payload = {'ok': True, 'date': '2026-12-23', 'tracks': TRACKS}
    elif path == '/api/account/qq/playlists':
        payload = {'ok': True, 'created': [], 'fav': [], 'liked': None}
    else:
        payload = {'ok': True, 'tracks': [], 'created': [], 'fav': [], 'total': 0}
    route.fulfill(status=200, content_type='application/json', body=json.dumps(payload, ensure_ascii=False))


def route_reopen(route, req):
    body = json.loads(req.post_data or '{}')
    reopen_bodies.append(body)
    good = body.get('qqMid') == GOOD_MID
    item = {
        'sid': GOOD_SID if good else BAD_SID,
        'name': body.get('name'), 'singer': body.get('singer'), 'album': body.get('album'),
        'durationS': body.get('durationS'), 'source': 'QQMusicClient', 'sourceLabel': 'QQ音乐',
        'ext': 'flac' if good else '', 'lossless': good, 'ok': True, 'stream': good,
        'pending': not good, 'defer': False, 'qualityLabel': '无损 FLAC' if good else '',
        'vipQualityVerified': good, 'sizeBytes': 38123456 if good else 0, 'coverUrl': '',
    }
    route.fulfill(status=200, content_type='application/json',
                  body=json.dumps({'kind': 'net', 'item': item}, ensure_ascii=False))


def route_stream(route, req):
    route.fulfill(status=200, headers={'Content-Type': 'audio/wav', 'Content-Length': str(len(WAV)),
                                       'Accept-Ranges': 'bytes', 'Cache-Control': 'no-store'}, body=WAV)


try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=BROWSER, args=['--mute-audio'])
        page = browser.new_page(viewport={'width': 1400, 'height': 980}, locale='zh-CN')
        page_errors = []
        page.on('pageerror', lambda e: page_errors.append(str(e)[:180]))
        page.route('**/api/account/**', route_account)
        page.route('**/api/reopen', route_reopen)
        page.route('**/api/stream**', route_stream)
        page.goto(BASE + '/', wait_until='domcontentloaded', timeout=30000)
        page.wait_for_selector('#kw', state='visible', timeout=15000)
        page.locator('.nav-item[data-view="mine"]').first.click()
        page.wait_for_function("() => S.mine && S.mine.ready && S.mine.account && S.mine.daily.length === 2", timeout=10000)

        # 折叠的每日推荐不在当前视区；等一个完整的后台轮询周期，也不能拿它去请求授权。
        page.wait_for_timeout(3600)
        ok('每日推荐折叠且未选中时，后台不为隐藏曲目发起重开或取流',
           reopen_bodies == [] and page.evaluate("S.mine.ent") == 'pl', str(len(reopen_bodies)))

        page.locator('.me-btn[data-ent="daily"]').click()
        page.locator('#mineDailyOpen').click()
        page.wait_for_function("() => { const a=S.mine.pool.get('SYNTHQQGOOD0001'); const b=S.mine.pool.get('SYNTHQQBAD00002'); return a && a.stream && b && b.sid; }", timeout=10000)
        first_calls = list(reopen_bodies)
        ok('展开的 QQ 推荐逐首携带原始 qqMid 交给后端，正常原曲立即得到会员无损条目',
           len(first_calls) == 2 and all(x.get('qqMid') in (GOOD_MID, BAD_MID) for x in first_calls)
           and sum(x.get('qqMid') == GOOD_MID for x in first_calls) == 1
           and page.evaluate("S.mine.pool.get('SYNTHQQGOOD0001').vipQualityVerified") is True)

        # 回退条目有 sid 但尚未解析；旧轮询会在每 3 秒重开一次。等两个周期后必须仍各一次。
        page.wait_for_timeout(6800)
        counts = {m: sum(x.get('qqMid') == m for x in reopen_bodies) for m in (GOOD_MID, BAD_MID)}
        ok('待解析的回退项只自动尝试一次，后续轮询不再重开原曲或重复请求授权',
           counts == {GOOD_MID: 1, BAD_MID: 1} and len(reopen_bodies) == 2, str(counts))

        good_row = page.locator(f'.row.mine-track[data-k="{GOOD_MID}"]')
        bad_row = page.locator(f'.row.mine-track[data-k="{BAD_MID}"]')
        good_tag = good_row.locator('.name .tag.quality')
        ok('只有后端完整流核验过的原曲在账号列表显示蓝色无损档标签，回退项不冒充会员档',
           good_tag.count() == 1 and good_tag.inner_text() == '无损 FLAC'
           and bad_row.locator('.tag.quality').count() == 0
           and bad_row.locator('.tag.warn').count() == 0)

        good_row.locator('[data-act="play"]').click()
        page.wait_for_function("() => S.cur && S.cur.sid === 's-qq-good' && !audio.paused && audio.readyState >= 2", timeout=12000)
        state = page.evaluate("({src: audio.currentSrc, paused: audio.paused, ready: audio.readyState, label: S.cur.qualityLabel, verified: S.cur.vipQualityVerified, footer: document.querySelector('#npArtist').textContent})")
        ok('点击原曲后浏览器实际播放会员档条目，本地代理地址与条目一致，播放器明确显示无损 FLAC',
           state['src'].startswith(BASE + '/api/stream?sid=' + GOOD_SID) and not state['paused'] and state['ready'] >= 2
           and state['label'] == '无损 FLAC' and state['verified'] is True
           and ('QQ音乐' in state['footer'] or 'QQ 音乐' in state['footer'])
           and '无损 FLAC' in state['footer'], str(state))
        ok('整个真实前端流程无脚本异常，后台轮询也没有新增授权请求', page_errors == [] and len(reopen_bodies) == 2, str(page_errors))
        browser.close()
finally:
    server.shutdown()
    server.server_close()
    shutil.rmtree(TMP, ignore_errors=True)

print(f'\nALL PASS: {len(checks)} checks')
