# -*- coding: utf-8 -*-
"""平台登录入口恢复回归（本地隔离服务 + 真实 Chromium；不读真实账号/配置/网络）。

运行：python -X utf8 tools/test_account_login_recovery.py
覆盖：账号总览中 QQ 资料校验异常不拖垮其它平台；状态接口暂时失败时
QQ/网易云/酷狗登录入口仍然可见；官方网页授权和三平台扫码仍能发起；
网络恢复事件与后台退避会自动读回状态，不把“读不到”冒充登录失效。
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-login-recovery-'))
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
import requests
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

# 仅用合成账号与合成票据；没有任何外部请求。
SECRETS = ['fixture-qq-secret', 'fixture-netease-secret', 'fixture-kugou-secret']
accounts = {
    'qq': {'cookies': {'uin': '10001', 'qm_keyst': SECRETS[0]}, 'uin': '10001',
           'nickname': '离线测试账号', 'avatar': '', 'vipType': 0, 'savedAt': 1700000001},
    'netease': {'cookies': {'MUSIC_U': SECRETS[1]}, 'uid': '20002',
                'nickname': '离线测试云账号', 'avatar': '', 'savedAt': 1700000001},
    'kugou': {'cookies': {'fixture': SECRETS[2]}, 'uid': '30003',
              'nickname': '离线测试酷狗账号', 'avatar': '', 'savedAt': 1700000001},
}
Path(app.ACCOUNT_PATH).write_text(json.dumps(accounts, ensure_ascii=False), encoding='utf-8')
server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{server.server_address[1]}'

orig_profile, orig_log = app.qq_profile, app.log
logs = []
app.log = lambda *a, **kw: logs.append(' '.join(str(x) for x in a))

def profile_offline(_cookies=None):
    raise ConnectionError('synthetic profile outage ' + SECRETS[0])


def all_secret_free(payload):
    raw = json.dumps(payload, ensure_ascii=False) + ''.join(logs)
    return all(s not in raw for s in SECRETS)


try:
    app.qq_profile = profile_offline
    r = requests.post(BASE + '/api/account/status', json={}, timeout=4)
    d = r.json()
    plats = d.get('platforms') or {}
    ok('QQ 资料校验抛异常，账号总览仍返回四个平台', r.status_code == 200 and d.get('ok') is True
       and set(plats) == {'qq', 'netease', 'kugou', 'kuwo'} and len(plats) == 4, f'http={r.status_code}')
    q = plats.get('qq') or {}
    ok('资料校验异常保留已存账号与其它平台登录态，会员标签只写校验中',
       q.get('loggedIn') is True and q.get('nickname') == '离线测试账号'
       and q.get('vipType') == '会员权益校验中' and plats['netease'].get('loggedIn') is True
       and plats['kugou'].get('loggedIn') is True and bool(q.get('uinMasked')),
       f"qq={q.get('loggedIn')}/{q.get('vipType')} other={plats['netease'].get('loggedIn')}/{plats['kugou'].get('loggedIn')}")
    ok('异常响应与日志不带票据或异常正文', all_secret_free(d) and not any('synthetic profile outage' in x for x in logs))

    app.qq_profile = lambda _cookies=None: None
    r = requests.post(BASE + '/api/account/status', json={}, timeout=4)
    d = r.json()
    ok('接口明确返回无效资料时仍只清 QQ，登录失效语义未被吞掉',
       r.status_code == 200 and d['platforms']['qq'].get('loggedIn') is False
       and d['platforms']['netease'].get('loggedIn') is True and d['platforms']['kugou'].get('loggedIn') is True)
finally:
    app.qq_profile, app.log = orig_profile, orig_log

# ---- 真实浏览器：状态接口故障与恢复 -------------------------------------------------
status_mode = {'value': 'fail'}
calls = []


def status_platforms(logged):
    def p(key, label, mark, qr=True, mode='account', vip=0):
        return {'key': key, 'label': label, 'mark': mark, 'mode': mode,
                'supports': {'qr': qr, 'daily': mode == 'account', 'fm': mode == 'account'},
                'cookieHint': '离线测试 Cookie 提示', 'cookieHint': '', 'loggedIn': bool(logged and mode == 'account'),
                'nickname': ('恢复测试账号' if logged and key == 'qq' else (label + '离线账号' if logged else '')),
                'avatar': '', 'uinMasked': ('QQ 100****01' if logged and key == 'qq' else ('200****02' if logged else '')),
                'vipType': (vip if logged else 0), 'savedAt': (1700000001 if logged else 0)}
    return {'qq': p('qq', 'QQ 音乐', 'QQ', vip='VIP'), 'netease': p('netease', '网易云音乐', '网易'),
            'kugou': p('kugou', '酷狗音乐', '酷狗'),
            'kuwo': p('kuwo', '酷我音乐', '酷我', qr=False, mode='collect')}


PNG = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
started = []


def route_api(route, req):
    path = urlsplit(req.url).path
    if path == '/api/account/status':
        mode = status_mode['value']
        calls.append(('status', mode))
        if mode == 'fail':
            route.fulfill(status=502, content_type='application/json',
                          body=json.dumps({'ok': False, 'error': 'fixture offline'}, ensure_ascii=False))
        else:
            route.fulfill(status=200, content_type='application/json',
                          body=json.dumps({'ok': True, 'platforms': status_platforms(mode == 'ok_logged')}, ensure_ascii=False))
        return
    if path == '/api/account/qq/web_login_start':
        started.append(('qq_web', 'fixture'))
        route.fulfill(status=200, content_type='application/json',
                      body=json.dumps({'ok': True, 'state': 'opening', 'message': '离线测试：官方窗口任务已启动'}, ensure_ascii=False))
        return
    if path == '/api/account/qq/web_login_cancel':
        calls.append(('web_cancel', 'qq'))
        route.fulfill(status=200, content_type='application/json',
                      body='{"ok":true,"state":"cancelled"}')
        return
    if path == '/api/account/qq/web_login_poll':
        route.fulfill(status=200, content_type='application/json',
                      body=json.dumps({'ok': True, 'state': 'waiting', 'message': '离线测试：等待扫码'}, ensure_ascii=False))
        return
    if path.endswith('/qr'):
        key = path.split('/')[3]
        started.append(('legacy_qr', key))
        route.fulfill(status=200, content_type='application/json',
                      body=json.dumps({'ok': True, 'qrId': 'fixture-qr-' + key, 'expiresIn': 120, 'png': PNG}, ensure_ascii=False))
        return
    if path.endswith('/qr_poll'):
        route.fulfill(status=200, content_type='application/json', body='{"ok":true,"state":"waiting"}')
        return
    route.fulfill(status=200, content_type='application/json',
                  body='{"ok":true,"tracks":[],"created":[],"fav":[],"total":0}')


try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=BROWSER, args=['--mute-audio'])
        page = browser.new_page(viewport={'width': 1280, 'height': 840}, locale='zh-CN')
        page_errors = []
        page.on('pageerror', lambda e: page_errors.append(str(e)[:180]))
        page.route('**/api/account/**', route_api)
        page.goto(BASE + '/', wait_until='domcontentloaded', timeout=30000)
        page.wait_for_selector('#kw', state='visible', timeout=15000)
        page.locator('.nav-item[data-view="mine"]').first.click()
        page.wait_for_function("() => typeof S!=='undefined' && S.mine && S.mine.ready && !!S.mine.loadErr", timeout=6000)

        def vis(sel):
            return page.locator(sel).is_visible()

        ok('状态接口失败时登录卡仍显示且不冒充未登录/失效',
           vis('#mineLogin') and vis('#mineLoginRetry') and vis('#mineWebLoginBtn') and vis('#mineQrBtn')
           and not vis('#mineBody') and '状态未知' in page.locator('#mineTabs').inner_text()
           and 'fixture offline' in page.locator('#mineLoginErr').inner_text(),
           page.locator('#mineLoginHint').inner_text()[:90])
        ok('状态失败文案同时给出重试与直接登录两种动作',
           all(x in page.locator('#mineLoginErr').inner_text() for x in ('重试读取', '直接重新登录'))
           and '重试读取' in page.locator('#mineLoginHint').inner_text()
           and '扫码' in page.locator('#mineLoginHint').inner_text())
        ok('Cookie 兜底入口未被状态故障隐藏', vis('#mineCookieFold'))

        # 其余平台即使是第一次读取状态，也只短暂重试状态，不撤掉自己的登录方式。
        platform_ui = {}
        for key in ('netease', 'kugou', 'qq'):
            page.locator(f'#mineTabs [data-p="{key}"]').click()
            page.wait_for_function("k => S.mine && S.mine.key===k && S.mine.ready && !!S.mine.loadErr", arg=key, timeout=5000)
            platform_ui[key] = {'qr': vis('#mineQrBtn'), 'web': vis('#mineWebLoginBtn'), 'retry': vis('#mineLoginRetry'),
                                'cookie': vis('#mineCookieFold'), 'body': vis('#mineBody')}
        ok('QQ/网易云/酷狗在状态失败时都保留各自可用的登录入口',
           all(v['qr'] and v['retry'] and v['cookie'] and not v['body'] for v in platform_ui.values())
           and platform_ui['qq']['web'] and not platform_ui['netease']['web'] and not platform_ui['kugou']['web'],
           str(platform_ui))

        # 状态接口仍然 502，但扫码/官方授权端点可用时，按钮必须真的能发起登录。
        for key in ('netease', 'kugou'):
            page.locator(f'#mineTabs [data-p="{key}"]').click()
            page.wait_for_function("k => S.mine && S.mine.key===k && !!S.mine.loadErr", arg=key, timeout=5000)
            page.locator('#mineQrBtn').click()
            page.wait_for_function("k => S.mine && S.mine.key===k && !!S.mine.qr && !S.mine.qrLoading", arg=key, timeout=5000)
            ok(f'{key} 状态未知时仍能真正发起扫码并显示二维码',
               vis('#mineQrBody') and vis('#mineQrCancel') and page.locator('#mineQrImg').get_attribute('src') == PNG
               and not vis('#mineQrBtn') and not page.locator('#mineLoginErr').inner_text().strip())
            page.locator('#mineQrCancel').click()
            page.wait_for_function("k => S.mine && S.mine.key===k && !S.mine.qr && !S.mine.qrLoading", arg=key, timeout=4000)
            ok(f'{key} 取消后登录方式恢复且可再次点击', vis('#mineQrBtn') and vis('#mineCookieFold'))

        page.locator('#mineTabs [data-p="qq"]').click()
        page.wait_for_function("() => S.mine && S.mine.key==='qq' && !S.mine.qr && !S.mine.statusBusy", timeout=5000)
        # 若背景重试刚好结束，清掉它留下的状态，再让按钮在已知状态未知时发起授权。
        if not page.evaluate("() => !!S.mine.loadErr"):
            status_mode['value'] = 'ok_unlogged_event'
            page.evaluate("() => window.dispatchEvent(new Event('online'))")
            page.wait_for_function("() => S.mine && S.mine.key==='qq' && !S.mine.loadErr && !S.mine.account && !S.mine.statusBusy", timeout=5000)
            status_mode['value'] = 'fail'
            page.reload(wait_until='domcontentloaded')
            page.wait_for_selector('#kw', state='visible', timeout=15000)
            page.locator('.nav-item[data-view="mine"]').first.click()
            page.wait_for_function("() => S.mine && S.mine.key==='qq' && !!S.mine.loadErr", timeout=6000)
        page.locator('#mineWebLoginBtn').click()
        page.wait_for_function("() => S.mine && S.mine.qr && S.mine.qr.web && !S.mine.qrLoading", timeout=5000)
        ok('QQ 状态未知时官方网页授权仍被发起并显示等待界面',
           vis('#mineQrBody') and vis('#mineQrCancel') and any(x == ('qq_web', 'fixture') for x in started)
           and '官方' in page.locator('#mineQrState').inner_text())
        page.locator('#mineQrCancel').click()
        page.wait_for_function("() => S.mine && !S.mine.qr && !S.mine.qrLoading", timeout=4000)
        page.locator('#mineQrBtn').click()
        page.wait_for_function("() => S.mine && S.mine.qr && !S.mine.qr.web && !S.mine.qrLoading", timeout=5000)
        ok('QQ 备用扫码入口也仍可点击，不把旧入口一起禁用',
           vis('#mineQrBody') and any(x == ('legacy_qr', 'qq') for x in started))
        page.locator('#mineQrCancel').click()
        page.wait_for_function("() => S.mine && !S.mine.qr && !S.mine.qrLoading", timeout=4000)
        ok('真实 Chromium 全流程无脚本异常', not page_errors, str(page_errors[:2]))

        # 1) 网络恢复事件：从状态未知自动读回“未登录”，登录卡与三种方式正常。
        status_mode['value'] = 'fail'
        page.reload(wait_until='domcontentloaded')
        page.wait_for_selector('#kw', state='visible', timeout=15000)
        page.locator('.nav-item[data-view="mine"]').first.click()
        page.wait_for_function("() => S.mine && S.mine.ready && !!S.mine.loadErr && !S.mine.statusBusy", timeout=6000)
        n0 = len(calls)
        status_mode['value'] = 'ok_unlogged'
        page.evaluate("() => window.dispatchEvent(new Event('online'))")
        page.wait_for_function("() => S.mine && !S.mine.loadErr && !S.mine.account && !S.mine.statusBusy", timeout=5000)
        ok('online 事件触发状态恢复：不必手动重试即读回未登录',
           len(calls) > n0 and vis('#mineWebLoginBtn') and vis('#mineQrBtn') and not vis('#mineLoginRetry')
           and not page.locator('#mineLoginErr').inner_text().strip()
           and '未登录' in page.locator('#mineTabs').inner_text() and '状态未知' not in page.locator('#mineTabs').inner_text())

        # 2) 没有任何网络事件时也会后台退避恢复；恢复后原登录态直接回账号页，不误报失效。
        status_mode['value'] = 'fail'
        page.reload(wait_until='domcontentloaded')
        page.wait_for_selector('#kw', state='visible', timeout=15000)
        page.locator('.nav-item[data-view="mine"]').first.click()
        page.wait_for_function("() => S.mine && S.mine.ready && !!S.mine.loadErr && !S.mine.statusBusy", timeout=6000)
        status_mode['value'] = 'ok_logged'
        t0 = time.monotonic()
        page.wait_for_function("() => S.mine && !S.mine.loadErr && S.mine.account && !S.mine.statusBusy", timeout=8000)
        elapsed = time.monotonic() - t0
        ok('后台退避自动恢复原账号态，不把临时读不到当登录失效',
           vis('#mineBody') and vis('#mineAccount') and not vis('#mineLogin') and not vis('#mineLoginRetry')
           and page.locator('#mineNick').inner_text() == '恢复测试账号'
           and '已登录' in page.locator('#mineTabs').inner_text(), f'{elapsed:.2f}s')
        ok('恢复后的完整界面无脚本异常', not page_errors, str(page_errors[:2]))
        browser.close()
except Exception:
    try:
        server.shutdown()
        server.server_close()
    except Exception:
        pass
    shutil.rmtree(TMP, ignore_errors=True)
    raise

server.shutdown()
server.server_close()
shutil.rmtree(TMP, ignore_errors=True)
print(f'ALL PASS: {len(checks)} checks')
