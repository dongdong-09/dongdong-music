# -*- coding: utf-8 -*-
"""官方网页授权会话选择/一次性交付回归（只使用合成 Cookie，不启动浏览器、不访问网络）。"""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-qq-web-login-selftest-'))
(TMP / 'runtime').mkdir()
os.environ['DD_MUSIC_RUNTIME_DIR'] = str(TMP / 'runtime')
os.environ['DD_MUSIC_CONFIG_PATH'] = str(TMP / 'config.json')
(TMP / 'config.json').write_text(json.dumps({'save_dir': str(TMP / 'downloads')}), encoding='utf-8')
sys.path.insert(0, str(ROOT))
import qq_web_login as qwl

checks = []


def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    checks.append(name)
    print(f'[PASS] {name}')


NOW = 1800000000.0
UID = '9000000001'
NEW = 'SYNTHETIC_WEB_ISSUED_PLAYBACK_KEY_aaaaaaaa'
OLD = 'SYNTHETIC_QQ_DOMAIN_OLD_KEY_bbbbbbbb'
GENERIC = 'SYNTHETIC_GENERIC_WEB_SESSION_cccccccc'


def row(name, value, domain='.y.qq.com', path='/', expires=0, secure=True, **extra):
    return {'name': name, 'value': value, 'domain': domain, 'path': path,
            'expires': expires, 'secure': secure, 'httpOnly': False, **extra}


ready = {'uin': 'o' + UID, 'qm_keyst': NEW, 'qqmusic_key': NEW}
ok('真实 uin 与音乐票据同时存在才算播放授权完成', qwl.has_playback_session(ready))
ok('只有手机授权通用会话不算拿到音乐票据',
   not qwl.has_playback_session({'uin': UID, 'p_skey': GENERIC})
   and qwl.has_account_session({'uin': UID, 'p_skey': GENERIC}))
ok('仅有票据没有账号身份也不接受',
   not qwl.has_playback_session({'qm_keyst': NEW})
   and not qwl.has_playback_session({'uin': UID, 'qm_keyst': '0'}))
ok('微信扫码登录域可识别', qwl.has_playback_session({'wxuin': UID, 'wxskey': NEW}))

rows = [
    row('qm_keyst', OLD, domain='.qq.com'),
    row('qm_keyst', NEW, domain='.y.qq.com', httpOnly=True),
    row('uin', 'o' + UID, domain='.qq.com'),
    row('uin', UID, domain='.y.qq.com'),
    row('qm_keyst', 'UNRELATED_SITE_VALUE', domain='.example.invalid'),
    row('expired_music_key', OLD, expires=NOW - 1),
    row('future_music_key', NEW, expires=NOW + 86400),
]
chosen, header = qwl.select_browser_cookies(rows, now=NOW)
ok('同名票据优先官方音乐域的新签发值', chosen.get('qm_keyst') == NEW and OLD not in header)
ok('同名 uin 优先音乐域且保留原始标识供官方校验', chosen.get('uin') == UID)
ok('其他域名与过期 Cookie 不会被拼入', 'UNRELATED' not in header and 'expired_music_key' not in header
   and 'future_music_key' in header)
ok('请求头不重复同名且不泄漏为空键', header.count('qm_keyst=') == 1 and all(part.split('=', 1)[0] for part in header.split('; ')))
ok('完整网页会话字段一并保留', qwl.has_playback_session(chosen))


class FakeEntry:
    def __init__(self):
        self.clicked = False

    def wait_for(self, **kw):
        assert kw.get('state') == 'visible'

    def click(self, **kw):
        self.clicked = True


class FakeLoginPage:
    def __init__(self):
        self.entry = FakeEntry()

    def get_by_text(self, text, exact=False):
        assert text == '立即登录' and exact
        return type('Entries', (), {'first': self.entry})()


opener = FakeLoginPage()
ok('官网退出态页面只点可见登录入口展开原生二维码', qwl.open_official_login_panel(opener)
   and opener.entry.clicked)
ok('官网入口不可用时不猜坐标、不提交任何凭据',
   not qwl.open_official_login_panel(object()))


class FakeAuthorized(qwl.QQWebLogin):
    def _run(self, gen, stop):
        self._update(gen, 'authorized', 'done')
        with self._lock:
            self._cookies = {'uin': UID, 'qm_keyst': NEW}


class FakeStopped(qwl.QQWebLogin):
    def _run(self, gen, stop):
        stop.wait(2)


fake = FakeAuthorized()
initial = fake.start()
deadline = time.time() + 2
while fake.snapshot()['state'] != 'authorized' and time.time() < deadline:
    time.sleep(0.01)
snap = fake.snapshot()
ok('后台授权状态对外只有状态和说明，不含票据', snap.get('state') == 'authorized'
   and set(snap) == {'state', 'message'} and NEW not in repr(snap))
taken = fake.take_authorized()
ok('授权结果只交付一次', bool(taken and taken.get('qm_keyst') == NEW)
   and fake.take_authorized() is None and fake.snapshot()['state'] == 'idle')
ok('交付的是独立副本', taken.get('uin') == UID and 'qqmusic_key' not in taken)

slow = FakeStopped()
slow.start()
ok('取消会终止正在等待的授权任务', slow.cancel().get('state') == 'cancelled')
deadline = time.time() + 2
while slow._thread.is_alive() and time.time() < deadline:
    time.sleep(0.01)
ok('取消后窗口任务退出且不留下可交付结果', not slow._thread.is_alive() and slow.take_authorized() is None)

# 应用保存层：用合成上游身份/会员结果验证“原样保存官方浏览器会话”，绝不联网。
import app
app.qq_profile = lambda ck: {'uin': UID, 'nickname': '合成测试用户', 'avatar': 'synthetic-avatar'}
app.qq_membership = lambda ck: {'known': True, 'vip': True, 'label': 'VIP', 'stale': False}
app._go_sync_login_cookies = lambda: None
generic_only = {'uin': UID, 'p_skey': GENERIC}
acc, err = app.qq_finish_web_login(generic_only)
ok('应用层绝不把通用网页会话当完整播放授权保存', acc is None and bool(err)
   and not (TMP / 'runtime' / 'accounts.json').exists())
official = {'uin': UID, 'qqmusic_uin': UID, 'qm_keyst': NEW, 'p_skey': GENERIC,
            'psrf_qqrefresh_token': 'SYNTHETIC_REFRESH_cccccccc'}
acc, err = app.qq_finish_web_login(official)
saved = app.acct_load().get('qq') or {}
ok('应用只保存官方会话原值，不合成、不覆盖票据字段', acc and not err
   and saved.get('cookies') == official and saved.get('uin') == UID
   and saved.get('authSource') == 'official-web' and saved.get('vipType') == 'VIP'
   and (saved.get('savedAt') or 0) > 0)

print(f'\nALL PASS: {len(checks)} checks')
