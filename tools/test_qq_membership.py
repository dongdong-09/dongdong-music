# -*- coding: utf-8 -*-
"""QQ 会员身份检测回归（全新临时 runtime/config + 假 HTTP，不读真实账号）。

运行：python -X utf8 tools/test_qq_membership.py
覆盖实时 VIP 应答、普通/匿名/异常结构、超时/重试退避、过期缓存、凭据切换
以及账号总览覆盖旧 vipType；不访问真实 QQ，不把历史资料当会员凭据。
"""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-qq-member-selftest-'))
(TMP / 'runtime').mkdir()
(TMP / 'downloads').mkdir()
os.environ['DD_MUSIC_RUNTIME_DIR'] = str(TMP / 'runtime')
os.environ['DD_MUSIC_CONFIG_PATH'] = str(TMP / 'config.json')
(TMP / 'config.json').write_text(json.dumps({
    'save_dir': str(TMP / 'downloads'), 'online_engine': 'go',
    'go_auto_fallback': True, 'vip_source_priority': True, 'suspend_to_tray': False,
}), encoding='utf-8')
sys.path.insert(0, str(ROOT))

import requests
import app

checks = []
SECRET = 'SYNTHETIC_QQ_KEY_NEVER_REAL_0f8b7c'
SECRET2 = 'SYNTHETIC_QQ_KEY_NEVER_REAL_b0b7a1'
SECRET3 = 'SYNTHETIC_QQ_KEY_NEVER_REAL_1ec4d2'


def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    checks.append(name)
    print(f'[PASS] {name}' + (f' — {detail}' if detail else ''))


class State:
    mode = 'vip'
    delay = 0.0
    calls = []


class FakeQQ(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            n = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(n).decode('utf-8'))
            req = body.get('req_0') or {}
            # Never retain headers/cookies/body; only boolean request shape.
            State.calls.append({
                'path': self.path, 'has_cookie': bool(self.headers.get('Cookie')),
                'module': req.get('module'), 'method': req.get('method'),
                'uin': (body.get('comm') or {}).get('uin'), 'param': req.get('param'),
            })
            if State.delay:
                time.sleep(State.delay)
            if State.mode == 'vip':
                status, data = 200, {'code': 0, 'req_0': {'code': 0, 'data': {'svip': 1, 'identity': {'vip': 1, 'level': 1}}}}
            elif State.mode == 'nonvip':
                status, data = 200, {'code': 0, 'req_0': {'code': 0, 'data': {'svip': 0, 'identity': {'vip': 0, 'level': 0}}}}
            elif State.mode == 'http500':
                status, data = 500, {'error': 'synthetic upstream failure'}
            elif State.mode == 'cgi_error':
                status, data = 200, {'code': 0, 'req_0': {'code': -1901, 'data': {'svip': 1, 'identity': {'vip': 1}}}}
            elif State.mode == 'malformed':
                status, data = 200, {'code': 0, 'req_0': {'code': 0, 'data': {'unexpected': 'shape'}}}
            elif State.mode == 'flag_string_zero':
                status, data = 200, {'code': 0, 'req_0': {'code': 0, 'data': {'svip': '0', 'identity': {'vip': 'false'}}}}
            elif State.mode == 'svip_true':
                status, data = 200, {'code': 0, 'req_0': {'code': 0, 'data': {'svip': 'true', 'identity': {'vip': 0}}}}
            else:
                status, data = 200, {'code': 1, 'req_0': {'code': 1}}
            raw = json.dumps(data).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


def reset(mode='vip', delay=0.0):
    with app.QQ_MEMBERSHIP_LOCK:
        app.QQ_MEMBERSHIP_CACHE.clear()
        app.QQ_MEMBERSHIP_RETRY.clear()
    State.calls.clear()
    State.mode = mode
    State.delay = delay


def shape(m):
    return {k: m.get(k) for k in ('known', 'vip', 'label', 'stale')}


server = ThreadingHTTPServer(('127.0.0.1', 0), FakeQQ)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
real_musicu = app.QQ_MUSICU
real_profile = app.qq_profile
real_log = app.log
app.QQ_MUSICU = f'http://127.0.0.1:{server.server_address[1]}/cgi-bin/musicu.fcg'
api = None
try:
    ok('隔离环境无真实账号', app.RUNTIME_DIR == str(TMP / 'runtime') and app.ACCOUNT_PATH.startswith(str(TMP)))
    reset()
    m = app.qq_membership({})
    ok('未登录或无播放票据时不探测、不判会员', shape(m) == {'known': False, 'vip': False, 'label': 0, 'stale': False}
       and not State.calls, str(shape(m)))
    m = app.qq_membership({'uin': '10001'})
    ok('只有账号没有票据仍不判会员', not m['known'] and not m['vip'] and not State.calls)

    ck = {'uin': '10001', 'qm_keyst': SECRET}
    m = app.qq_membership(ck, timeout=2)
    ok('真实会员标志显示为 VIP', shape(m) == {'known': True, 'vip': True, 'label': 'VIP', 'stale': False}, str(shape(m)))
    ok('使用 VipLogin.vip_login_base 的 POST 信封且带登录态',
       len(State.calls) == 1 and State.calls[0] == {'path': '/cgi-bin/musicu.fcg', 'has_cookie': True,
       'module': 'VipLogin.VipLoginInter', 'method': 'vip_login_base', 'uin': '0', 'param': {}}, str(State.calls))
    m = app.qq_membership(ck, timeout=2)
    ok('有效缓存命中不重复请求', m['vip'] and not m['stale'] and len(State.calls) == 1)
    with app.QQ_MEMBERSHIP_LOCK:
        keys = list(app.QQ_MEMBERSHIP_CACHE)
    raw_cache = json.dumps(app.QQ_MEMBERSHIP_CACHE, ensure_ascii=False)
    ok('缓存仅用摘要作键且不含票据明文', len(keys) == 1 and len(keys[0]) == 64 and keys[0].isalnum()
       and SECRET not in raw_cache and SECRET not in keys[0], str(keys))

    reset('nonvip')
    m = app.qq_membership({'uin': '10001', 'qqmusic_key': SECRET2}, timeout=2)
    ok('换票立即重新探测，非会员明确为普通账号', shape(m) == {'known': True, 'vip': False, 'label': 0, 'stale': False}
       and len(State.calls) == 1, str(shape(m)))
    reset('flag_string_zero')
    m = app.qq_membership(ck, timeout=2)
    ok('字符串 0/false 不误判会员', m['known'] and not m['vip'] and m['label'] == 0)
    reset('svip_true')
    m = app.qq_membership(ck, timeout=2)
    ok('接口布尔字符串 true 同样识别，但不夸大细分档位', m['known'] and m['vip'] and m['label'] == 'VIP')

    for mode, name in [('malformed', '缺 identity 的异常结构'), ('cgi_error', '业务错误码')]:
        reset(mode)
        m = app.qq_membership(ck, timeout=2)
        ok(name + '按未知处理，不误报普通或会员', shape(m) == {'known': False, 'vip': False, 'label': 0, 'stale': False}
           and len(State.calls) == 1, str(shape(m)))
    reset('http500')
    m = app.qq_membership(ck, timeout=2)
    ok('HTTP 故障按未知处理', not m['known'] and not m['vip'] and m['label'] == 0)
    m = app.qq_membership(ck, timeout=2)
    ok('失败后的短退避避免每次轮询都阻塞', not m['known'] and len(State.calls) == 1)

    reset('vip')
    m = app.qq_membership(ck, timeout=2)
    with app.QQ_MEMBERSHIP_LOCK:
        key = next(iter(app.QQ_MEMBERSHIP_CACHE))
        app.QQ_MEMBERSHIP_CACHE[key]['fresh_until'] = 0.0
    State.mode = 'http500'
    m = app.qq_membership(ck, timeout=2)
    ok('过期后上游暂不可用，保留最近一次成功的会员标签并标 stale',
       shape(m) == {'known': True, 'vip': True, 'label': 'VIP', 'stale': True} and len(State.calls) == 2, str(shape(m)))
    m = app.qq_membership(ck, timeout=2)
    ok('上游故障重试退避期间仍可取最近成功缓存', m['vip'] and m['stale'] and len(State.calls) == 2)
    m = app.qq_membership({'uin': '10001', 'qm_keyst': SECRET3}, timeout=2)
    ok('切换凭据不继承旧账号会员标签', shape(m) == {'known': False, 'vip': False, 'label': 0, 'stale': False}
       and len(State.calls) == 3, str(shape(m)))

    reset('vip', delay=0.35)
    t0 = time.monotonic()
    m = app.qq_membership(ck, timeout=0.06)
    elapsed = time.monotonic() - t0
    ok('请求超时按未知处理且不拖住账号接口', shape(m) == {'known': False, 'vip': False, 'label': 0, 'stale': False}
       and elapsed < 0.3, f'{elapsed:.3f}s')
    time.sleep(0.4)

    # 账号总览用假 profile（旧字段 vipType=0）和本地假会员接口，不请求真实 QQ。
    logs = []
    app.log = lambda *a, **kw: logs.append(' '.join(str(x) for x in a))
    app.qq_profile = lambda cookies=None: {'loggedIn': True, 'uin': '10001', 'nickname': '离线测试账号',
                                            'avatar': '', 'vipType': 0}
    app.ACCOUNT_PATH = str(TMP / 'runtime' / 'accounts.json')

    def account(key, stored_vip=0):
        (TMP / 'runtime' / 'accounts.json').write_text(json.dumps({'qq': {
            'cookies': {'uin': '10001', 'qm_keyst': key}, 'vipType': stored_vip,
            'nickname': '旧资料', 'savedAt': 1}}), encoding='utf-8')

    reset('vip')
    account(SECRET, 0)
    srv = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
    srv.daemon_threads = True
    api_port = srv.server_address[1]
    app.PORT = api_port
    app.UI_PORT[0] = app.SERVER_PORT[0] = api_port
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = requests.post(f'http://127.0.0.1:{api_port}/api/account/status', json={}, timeout=3)
        q = r.json()['platforms']['qq']
        raw = r.text + ''.join(logs)
        ok('账号卡片实时识别会员，覆盖旧资料 vipType=0', r.status_code == 200 and q['loggedIn'] and q['vipType'] == 'VIP'
           and len(State.calls) == 1, str({k: q.get(k) for k in ('loggedIn', 'vipType')}))
        ok('账号接口/日志不泄露票据或缓存的秘密', SECRET not in raw and SECRET not in json.dumps(q, ensure_ascii=False)
           and not any(SECRET in v for v in logs))
        reset('nonvip')
        account(SECRET2, 1)
        r = requests.post(f'http://127.0.0.1:{api_port}/api/account/status', json={}, timeout=3)
        q = r.json()['platforms']['qq']
        ok('历史 vipType=1 遇上当前非 VIP 应答不再误报', q['loggedIn'] and q['vipType'] == 0 and len(State.calls) == 1)
        reset('http500')
        account(SECRET3, 0)
        r = requests.post(f'http://127.0.0.1:{api_port}/api/account/status', json={}, timeout=3)
        q = r.json()['platforms']['qq']
        raw = r.text + ''.join(logs)
        ok('没有已知结果且探测失败时显示校验中，不冒称普通或 VIP',
           q['loggedIn'] and q['vipType'] == '会员权益校验中' and SECRET3 not in raw, str(q.get('vipType')))
    finally:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass

    real_save = app.acct_save
    captured = {}
    try:
        reset('vip')
        app.acct_save = lambda d: captured.update(d)
        res = app.acct_login_cookie('uin=10001; qm_keyst=' + SECRET)
        # 保存账号的本地结构按设计含 Cookie；这里只检查返回给界面和日志的内容。
        raw = json.dumps(res, ensure_ascii=False) + ''.join(logs)
        ok('手动 Cookie 登录也把实时会员标签写入账号并返回',
           res.get('ok') and res.get('platform', {}).get('vipType') == 'VIP'
           and captured.get('qq', {}).get('vipType') == 'VIP' and SECRET not in raw
           and len(State.calls) == 1, str({k: res.get('platform', {}).get(k) for k in ('vipType',)}))
        captured.clear()
        reset('http500')
        res = app.acct_login_cookie('uin=10001; qm_keyst=' + SECRET)
        raw = json.dumps(res, ensure_ascii=False) + ''.join(logs)
        ok('会员探测失败时手动登录返回并保存校验中，不把新登录写成普通账号',
           res.get('ok') and res.get('platform', {}).get('vipType') == '会员权益校验中'
           and captured.get('qq', {}).get('vipType') == '会员权益校验中' and SECRET not in raw
           and len(State.calls) == 1, str({k: res.get('platform', {}).get(k) for k in ('vipType',)}))
    finally:
        app.acct_save = real_save

    print(f'\nALL PASS: {len(checks)} checks')
finally:
    app.QQ_MUSICU = real_musicu
    app.qq_profile = real_profile
    app.log = real_log
    try:
        server.shutdown()
        server.server_close()
    except Exception:
        pass
    resolved_tmp = TMP.resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    if resolved_tmp.parent == temp_root and resolved_tmp.name.startswith('ddmusic-qq-member-selftest-'):
        for _ in range(15):
            shutil.rmtree(resolved_tmp, ignore_errors=True)
            if not resolved_tmp.exists():
                break
            time.sleep(0.2)
