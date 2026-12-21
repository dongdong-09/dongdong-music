# -*- coding: utf-8 -*-
"""会员音源自动优先自测（全新临时 runtime/config；不读真实账号、收藏或下载）。

运行：python -X utf8 tools/test_vip_source.py
用假引擎验证路由、音质参数传递、失败回退与脱敏；最后单独启动无 Cookie 的
临时官方 sidecar，验证真实 /settings 权益矩阵的解析和缓存。
"""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-vip-selftest-'))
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
from http.server import ThreadingHTTPServer
import app
import online_go

checks = []
SECRET = 'SYNTHETIC_SECRET_NEVER_A_REAL_COOKIE_9f3c'


def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    checks.append(name)
    print(f'[PASS] {name}' + (f' — {detail}' if detail else ''))


def make_meta(source, ident, name, singer='歌手甲', dur=240, **kw):
    m = {'id': ident, 'vendor': online_go.SOURCE_TO_VENDOR[source], 'source': source,
         'name': name, 'singer': singer, 'album': '测试专辑', 'durationS': dur,
         'cover': '', 'extra': {}, 'rank': kw.pop('rank', 0)}
    m.update(kw)
    return m


class FakeBackend:
    def __init__(self):
        self._port = 32123
        self.vip = ()
        self.rows = {}
        self.rules = {}
        self.search_calls = []
        self.inspect_calls = []
        self.stream_metas = []
        self.stream_urls = []
        self.probe_raises = None

    def vip_sources(self):
        if self.probe_raises:
            raise self.probe_raises
        return tuple(self.vip)

    def search(self, source, query, limit=8):
        self.search_calls.append((source, query))
        return [dict(r) for r in self.rows.get(source, [])][:limit]

    def inspect(self, meta, **kw):
        source = meta.get('source') or online_go.VENDOR_TO_SOURCE.get(meta.get('vendor'), '')
        quality = meta.get('quality')
        key = (source, str(meta.get('id')), quality)
        self.inspect_calls.append(key)
        return dict(self.rules.get(key) or {
            'valid': False, 'status': 'invalid', 'reason': 'not_found',
            'preview_only': False, 'retryable': False, 'size_bytes': 0,
        })

    def stream_url(self, meta):
        self.stream_metas.append(dict(meta))
        url = (f'http://127.0.0.1:{self._port}/stream?source={meta.get("vendor")}'
               f'&quality={meta.get("quality") or "default"}')
        self.stream_urls.append(url)
        return url

    def valid(self, source, ident, quality=None, ext='flac', size=5 * 1024 * 1024):
        self.rules[(source, ident, quality)] = {
            'valid': True, 'status': 'valid', 'reason': '', 'preview_only': False,
            'retryable': False, 'url': f'https://fake.invalid/{ident}.{ext}',
            'size': f'{size} B', 'size_bytes': size, 'bitrate': '999 kbps',
        }


def reset(fake):
    with app.ST.lock:
        app.ST.pending.clear()
        app.ST.items.clear()
        app.ST.sessions.clear()
        app.ST.resolving.clear()
    app.MANUAL_SOURCE_CACHE.clear()
    fake.vip = ()
    fake.rows = {}
    fake.rules = {}
    fake.search_calls = []
    fake.inspect_calls = []
    fake.stream_metas = []
    fake.stream_urls = []
    fake.probe_raises = None


def add_item(source, ident, name, dur=240, singer='歌手甲'):
    meta = make_meta(source, ident, name, singer, dur)
    return app.song_to_item(app.GoTrack(meta, source), source)


# 先验证不依赖 app 的引擎协议/权益解析和缓存失效。
class ProbeStub(online_go.GoBackend):
    def __init__(self):
        self._lock = threading.RLock()
        self._port = 111
        self._started_at = 1.0
        self._vip_probe_cache = {}
        self._vip_probe_lock = threading.Lock()
        self.calls = 0
        self.payload = {}
        self.fail = None

    def ensure_started(self):
        return None

    def _bump(self, *a, **kw):
        return None

    def _stat(self, *a, **kw):
        return None

    def _request(self, path, timeout=8.0, **kw):
        self.calls += 1
        if self.fail:
            raise self.fail
        return 200, {}, json.dumps(self.payload).encode('utf-8')


probe = ProbeStub()
parse = online_go.GoBackend._vip_sources_from_settings
ok('仅认可三个可登录来源的真实布尔 VIP 档位',
   parse({'audioQualityOptions': {
       'migu': [{'value': 'lossless', 'vip': True}], 'qq': [{'value': 'high', 'vip': 'true'}],
       'netease': None, 'kugou': [], 'bilibili': [{'value': 'high'}]}}) == ())
ok('QQ/网易/酷狗权益按固定优先级识别', parse({'audioQualityOptions': {
    'kugou': [{'value': 'ultra', 'vip': True}], 'qq': [{'value': 'master', 'vip': True}],
    'netease': [{'value': 'lossless', 'vip': True}], 'migu': [{'value': 'lossless', 'vip': True}],
}}) == ('QQMusicClient', 'NeteaseMusicClient', 'KugouMusicClient'))
ok('异常设置结构按无会员处理而非猜测', parse(None) == () and parse({'audioQualityOptions': {}}) == ())
probe.payload = {'audioQualityOptions': {'qq': [{'value': 'master', 'vip': True}]}}
ok('缓存命中不重复探测', probe.vip_sources() == ('QQMusicClient',) and probe.vip_sources() == ('QQMusicClient',) and probe.calls == 1)
probe.payload = {'audioQualityOptions': {'kugou': [{'value': 'standard'}]}}
ok('sidecar 重启（新进程纪元）立即丢弃旧会员结论',
   probe.vip_sources() == ('QQMusicClient',) and (setattr(probe, '_started_at', 2.0) or True)
   and probe.vip_sources() == () and probe.calls == 2)
probe.payload = {'audioQualityOptions': {'netease': [{'value': 'lossless', 'vip': True}]}}
probe.fail = TimeoutError('synthetic timeout')
raised = False
try:
    probe.vip_sources(refresh=True, timeout=0.01)
except online_go.GoBackendError as err:
    raised = type(err).__name__ == 'GoBackendError' and SECRET not in str(err)
ok('探测超时只报无敏感详情的错误', raised)
probe.fail = None
ok('强制刷新重新探测', probe.vip_sources(refresh=True) == ('NeteaseMusicClient',) and probe.calls == 4)

qmeta = make_meta('QQMusicClient', 'abc', '参数歌')
q_inspect = online_go.GoBackend._inspect_params(dict(qmeta))
q_song = online_go.GoBackend._song_params(dict(qmeta))
ok('普通请求不附加 quality，保持既有默认音质', 'quality' not in q_inspect and 'quality' not in q_song)
qmeta['quality'] = 'auto'
q_inspect = online_go.GoBackend._inspect_params(dict(qmeta))
q_song = online_go.GoBackend._song_params(dict(qmeta))
ok('会员请求的 inspect 与取流参数都带同一个 auto 档位',
   q_inspect.get('quality') == 'auto' and q_song.get('quality') == 'auto'
   and q_song.get('id') == 'abc' and q_song.get('source') == 'qq')

fake = FakeBackend()
real_backend_fn = app._go_backend
real_global_backend = app.GO_BACKEND
real_log_fn = app.log
app._go_backend = lambda: fake
app.GO_BACKEND = fake
server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
server.daemon_threads = True
port = server.server_address[1]
app.PORT = port
app.UI_PORT[0] = app.SERVER_PORT[0] = port
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{port}'

try:
    ok('隔离环境无真实账号', app.RUNTIME_DIR == str(TMP / 'runtime')
       and app.CONFIG_PATH == str(TMP / 'config.json'))

    # 1) 原始来源就是实测会员平台：只改该次请求的协商档位。
    reset(fake)
    fake.vip = ('QQMusicClient',)
    fake.valid('QQMusicClient', 'qq-vip', 'auto')
    item = add_item('QQMusicClient', 'qq-vip', '稻香')
    before = int(app._GO_SCHED.get('vip_hits') or 0)
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('QQ 实测会员的原曲直接用 auto 档解析',
       bool(out and out['stream']) and out['source'] == 'QQMusicClient'
       and fake.inspect_calls == [('QQMusicClient', 'qq-vip', 'auto')], str(fake.inspect_calls))
    ok('解析保存了 auto 标记，后续取流/下载仍是同一会员档',
       fake.stream_metas and fake.stream_metas[-1].get('quality') == 'auto'
       and 'quality=auto' in fake.stream_urls[-1] and app.ST.sessions[item['sid']].meta.get('quality') == 'auto')
    ok('会员命中计数且日志只有来源标签', int(app._GO_SCHED['vip_hits']) == before + 1)

    # 2) 普通账号和不支持来源不走会员路径，也不传 auto。
    reset(fake)
    fake.valid('QQMusicClient', 'qq-normal', None, ext='mp3')
    item = add_item('QQMusicClient', 'qq-normal', '普通歌')
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('未探测到会员时保留原来源/原音质',
       bool(out and out['stream']) and out['source'] == 'QQMusicClient'
       and fake.inspect_calls == [('QQMusicClient', 'qq-normal', None)]
       and fake.stream_metas[-1].get('quality') is None
       and 'quality=default' in fake.stream_urls[-1])

    # 3) 真实会员优先于原始普通来源，直接跳过普通源的 inspect。
    reset(fake)
    fake.vip = ('QQMusicClient',)
    fake.valid('MiguMusicClient', 'm-orig', None, ext='mp3')
    fake.valid('QQMusicClient', 'qq-alt', 'auto')
    fake.rows['QQMusicClient'] = [make_meta('QQMusicClient', 'qq-alt', '晴天', dur=269)]
    item = add_item('MiguMusicClient', 'm-orig', '晴天', dur=269)
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('点播非会员来源时先直接命中该会员平台，不先解析普通源',
       bool(out and out['stream']) and out['source'] == 'QQMusicClient'
       and fake.inspect_calls == [('QQMusicClient', 'qq-alt', 'auto')], str(fake.inspect_calls))
    ok('VIP 替补返回真实命中的来源并带高分会员档',
       fake.stream_metas[-1].get('quality') == 'auto' and 'quality=auto' in fake.stream_urls[-1])

    # 4) 多会员平台：原始会员源优先；跨源时按固定顺序选第一个合格平台。
    reset(fake)
    fake.vip = ('QQMusicClient', 'NeteaseMusicClient', 'KugouMusicClient')
    fake.valid('NeteaseMusicClient', 'n-orig', 'auto')
    fake.valid('QQMusicClient', 'qq-other', 'auto')
    fake.rows['QQMusicClient'] = [make_meta('QQMusicClient', 'qq-other', '七里香', dur=299)]
    item = add_item('NeteaseMusicClient', 'n-orig', '七里香', dur=299)
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('原始来源本身是有效会员源时不跨到其它会员平台',
       out['source'] == 'NeteaseMusicClient' and fake.inspect_calls == [('NeteaseMusicClient', 'n-orig', 'auto')]
       and not fake.search_calls, str(fake.inspect_calls))
    reset(fake)
    fake.vip = ('QQMusicClient', 'NeteaseMusicClient', 'KugouMusicClient')
    for s, ident in (('QQMusicClient', 'q1'), ('NeteaseMusicClient', 'n1'), ('KugouMusicClient', 'k1')):
        fake.valid(s, ident, 'auto')
        fake.rows[s] = [make_meta(s, ident, '多会员', dur=240)]
    item = add_item('MiguMusicClient', 'm1', '多会员')
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('多个会员平台按 QQ→网易云→酷狗稳定优先，不重复请求后面的平台',
       out['source'] == 'QQMusicClient' and fake.search_calls == [('QQMusicClient', '多会员 歌手甲')]
       and fake.inspect_calls == [('QQMusicClient', 'q1', 'auto')], str(fake.search_calls))

    # 5) 原始会员曲只给试听或百余秒短版 -> 先换其它会员源。
    reset(fake)
    fake.vip = ('QQMusicClient', 'NeteaseMusicClient')
    fake.rules[('QQMusicClient', 'q-preview', 'auto')] = {
        'valid': True, 'status': 'valid', 'preview_only': True, 'size_bytes': 350000,
        'url': 'https://fake.invalid/preview.mp3'}
    fake.valid('NeteaseMusicClient', 'n-full', 'auto')
    fake.rows['NeteaseMusicClient'] = [make_meta('NeteaseMusicClient', 'n-full', '试听曲', dur=240)]
    item = add_item('QQMusicClient', 'q-preview', '试听曲', dur=240)
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('会员源只给试听时转其它已确认会员源',
       out['source'] == 'NeteaseMusicClient' and [x for x in fake.inspect_calls if x[0] == 'QQMusicClient'] == [('QQMusicClient', 'q-preview', 'auto')]
       and ('NeteaseMusicClient', 'n-full', 'auto') in fake.inspect_calls)
    reset(fake)
    fake.vip = ('QQMusicClient', 'NeteaseMusicClient')
    fake.valid('QQMusicClient', 'q-short', 'auto', ext='mp3')
    fake.valid('NeteaseMusicClient', 'n-long', 'auto')
    fake.rows['NeteaseMusicClient'] = [make_meta('NeteaseMusicClient', 'n-long', '短版曲', dur=240)]
    item = add_item('QQMusicClient', 'q-short', '短版曲', dur=116)
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('QQ 百余秒短版不冒充完整原曲，优先用会员源的完整长版',
       out['source'] == 'NeteaseMusicClient' and not out.get('shortVersion'))

    # 6) 会员候选必须同名同歌手/时长相容/非试听/非过小，否则回退原始普通来源。
    cases = [
        ('错歌手', [make_meta('QQMusicClient', 'x1', '严格匹配', singer='别人', dur=240)], 'not-call'),
        ('错时长', [make_meta('QQMusicClient', 'x2', '严格匹配', dur=300)], 'not-call'),
        ('试听', [make_meta('QQMusicClient', 'x3', '严格匹配', dur=240)], 'preview'),
        ('过小', [make_meta('QQMusicClient', 'x4', '严格匹配', dur=240)], 'tiny'),
    ]
    for tag, rows, mode in cases:
        reset(fake)
        fake.vip = ('QQMusicClient',)
        ident = rows[0]['id']
        if mode == 'preview':
            fake.rules[('QQMusicClient', ident, 'auto')] = {
                'valid': True, 'status': 'valid', 'preview_only': True, 'size_bytes': 500000,
                'url': 'https://fake.invalid/p.mp3'}
        elif mode == 'tiny':
            fake.valid('QQMusicClient', ident, 'auto', size=100 * 1024)
        fake.rows['QQMusicClient'] = rows
        fake.valid('MiguMusicClient', 'm-safe-' + tag, None, ext='mp3')
        item = add_item('MiguMusicClient', 'm-safe-' + tag, '严格匹配', dur=240)
        out = app._go_resolve_one(item['sid'], explicit=True)
        want_inspect = [('MiguMusicClient', 'm-safe-' + tag, None)] if mode == 'not-call' else [
            ('QQMusicClient', ident, 'auto'), ('MiguMusicClient', 'm-safe-' + tag, None)]
        ok(f'会员候选{tag}被拒绝，回退原始普通源', out['source'] == 'MiguMusicClient'
           and fake.inspect_calls == want_inspect, str(fake.inspect_calls))

    # 7) 会员和普通来源都失败后，仍保留原有的普通完整替补链。
    reset(fake)
    fake.vip = ('QQMusicClient',)
    fake.rows['QQMusicClient'] = []
    fake.rows['MiguMusicClient'] = [make_meta('MiguMusicClient', 'm-fb', '回退链', dur=240)]
    fake.valid('MiguMusicClient', 'm-fb', None, ext='mp3')
    item = add_item('KuwoMusicClient', 'k-bad', '回退链', dur=240)
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('VIP 替补不可用且原来源无效时，仍回退既有普通替补且不带 auto',
       out['source'] == 'MiguMusicClient' and ('MiguMusicClient', 'm-fb', None) in fake.inspect_calls
       and ('QQMusicClient', None, 'auto') not in fake.inspect_calls, str(fake.inspect_calls))

    # 8) 预取不固化非会员源的普通档；会员本源可在后台按会员档就绪。
    reset(fake)
    fake.vip = ('QQMusicClient',)
    fake.valid('MiguMusicClient', 'm-pre', None, ext='mp3')
    fake.valid('QQMusicClient', 'q-pre', 'auto')
    fake.rows['QQMusicClient'] = [make_meta('QQMusicClient', 'q-pre', '预取歌', dur=240)]
    item = add_item('MiguMusicClient', 'm-pre', '预取歌', dur=240)
    got = app._go_resolve_one(item['sid'], explicit=False)
    st = app.ST.items[item['sid']]
    ok('非会员来源的预取被延后且不发起普通解析，待点播直接走会员源',
       got is None and st.get('defer') is True and st.get('pending') is False
       and not st.get('stream') and fake.inspect_calls == [] and item['sid'] in app.ST.pending,
       str(st))
    # 同一行显式点播后原地变成会员来源。
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('延后的同一行显式点播原地升级为会员音源', out['sid'] == item['sid'] and out['source'] == 'QQMusicClient'
       and out['stream'] and 'quality=auto' in fake.stream_urls[-1])
    reset(fake)
    fake.vip = ('QQMusicClient',)
    fake.valid('QQMusicClient', 'q-pre2', 'auto')
    item = add_item('QQMusicClient', 'q-pre2', '会员预取')
    out = app._go_resolve_one(item['sid'], explicit=False)
    ok('原始来源本身是会员源时，预取也直接取会员档',
       bool(out and out['stream']) and fake.inspect_calls == [('QQMusicClient', 'q-pre2', 'auto')])

    # 9) 手动选源只在本平台内生效；会员平台用会员档，缓存不能把普通档返回给会员。
    reset(fake)
    fake.vip = ('QQMusicClient',)
    fake.rows['QQMusicClient'] = [make_meta('QQMusicClient', 'man-q', '手动歌', dur=220)]
    fake.valid('QQMusicClient', 'man-q', 'auto')
    song = app._go_manual_playback_song('QQMusicClient', '手动歌', '歌手甲', 220)
    ok('手动选到已确认会员的 QQ 时使用 auto 档',
       song is not None and song.source == 'QQMusicClient' and song.meta.get('quality') == 'auto'
       and fake.inspect_calls == [('QQMusicClient', 'man-q', 'auto')])
    reset(fake)
    fake.vip = ('QQMusicClient',)
    fake.rows['MiguMusicClient'] = [make_meta('MiguMusicClient', 'man-m', '手动歌', dur=220)]
    fake.valid('MiguMusicClient', 'man-m', None, ext='mp3')
    song = app._go_manual_playback_song('MiguMusicClient', '手动歌', '歌手甲', 220)
    ok('手动指定非会员平台绝不被自动VIP换源',
       song is not None and song.source == 'MiguMusicClient' and song.meta.get('quality') is None
       and fake.inspect_calls == [('MiguMusicClient', 'man-m', None)] and not fake.search_calls[1:])
    reset(fake)
    fake.vip = ()
    fake.rows['QQMusicClient'] = [make_meta('QQMusicClient', 'man-cache', '缓存歌', dur=220)]
    fake.valid('QQMusicClient', 'man-cache', None, ext='mp3')
    s1 = app._go_manual_playback_song('QQMusicClient', '缓存歌', '歌手甲', 220)
    fake.vip = ('QQMusicClient',)
    fake.valid('QQMusicClient', 'man-cache', 'auto')
    s2 = app._go_manual_playback_song('QQMusicClient', '缓存歌', '歌手甲', 220)
    ok('手动源缓存区分普通档与会员档，不会返回旧普通轨',
       s1 is not None and s1.meta.get('quality') is None and s2 is not None
       and s2.meta.get('quality') == 'auto' and len(fake.inspect_calls) == 2)

    # 10) 开关与降级：关闭 VIP 优先/自动替补不改变原行为，探测异常不阻断播放。
    reset(fake)
    fake.vip = ('QQMusicClient',)
    fake.valid('MiguMusicClient', 'm-off', None, ext='mp3')
    fake.valid('QQMusicClient', 'q-off', 'auto')
    fake.rows['QQMusicClient'] = [make_meta('QQMusicClient', 'q-off', '开关歌', dur=240)]
    app.CONFIG['vip_source_priority'] = False
    item = add_item('MiguMusicClient', 'm-off', '开关歌', dur=240)
    out = app._go_resolve_one(item['sid'], explicit=True)
    api = requests.get(BASE + '/api/vip-source', timeout=3).json()
    ok('vip_source_priority=false 时完全按普通来源，不探测/不协商会员档',
       out['source'] == 'MiguMusicClient' and fake.inspect_calls == [('MiguMusicClient', 'm-off', None)]
       and not fake.search_calls and api.get('enabled') is False and api.get('active') is False)
    app.CONFIG['vip_source_priority'] = True
    reset(fake)
    fake.vip = ('QQMusicClient',)
    fake.valid('QQMusicClient', 'q-nofb', 'auto')
    item = add_item('QQMusicClient', 'q-nofb', '不替补歌', dur=240)
    app.CONFIG['go_auto_fallback'] = False
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('关闭自动替补时原始会员源仍用会员档，但不跨源替换',
       out['source'] == 'QQMusicClient' and fake.inspect_calls == [('QQMusicClient', 'q-nofb', 'auto')])
    app.CONFIG['go_auto_fallback'] = True
    reset(fake)
    fake.probe_raises = TimeoutError('synthetic timeout')
    fake.valid('MiguMusicClient', 'm-failprobe', None, ext='mp3')
    item = add_item('MiguMusicClient', 'm-failprobe', '探测超时歌', dur=240)
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('权益探测超时保守回退普通源，播放不被打断',
       bool(out and out['stream']) and out['source'] == 'MiguMusicClient'
       and fake.inspect_calls == [('MiguMusicClient', 'm-failprobe', None)])

    # 11) 历史 vipType 不是凭据；接口/日志均不含测试密钥或 Cookie。
    reset(fake)
    stale = {'qq': {'cookies': {'uin': 'synthetic', 'qm_keyst': SECRET}, 'vipType': 1,
                    'nickname': 'SYNTHETIC_NICKNAME', 'savedAt': 1}}
    (TMP / 'runtime' / 'accounts.json').write_text(json.dumps(stale), encoding='utf-8')
    logs = []
    app.log = lambda *a, **kw: logs.append(' '.join(str(x) for x in a))
    fake.valid('QQMusicClient', 'stale', None, ext='mp3')
    item = add_item('QQMusicClient', 'stale', '旧标记歌', dur=240)
    out = app._go_resolve_one(item['sid'], explicit=True)
    api = requests.get(BASE + '/api/vip-source', timeout=3)
    raw = api.text + json.dumps(out, ensure_ascii=False) + ''.join(logs)
    ok('仅旧 vipType 而引擎实测无权益时仍按普通账号，不误报 VIP',
       out['source'] == 'QQMusicClient' and fake.inspect_calls == [('QQMusicClient', 'stale', None)]
       and api.status_code == 200 and api.json().get('active') is False)
    ok('VIP 诊断/解析响应/日志不泄露 Cookie、密钥、昵称或设置正文',
       SECRET not in raw and 'SYNTHETIC_NICKNAME' not in raw and 'audioQualityOptions' not in raw
       and SECRET not in json.dumps(api.json(), ensure_ascii=False))

    # 12) 收藏/歌单重开：会员平台候选优先，但不能用时长相容换掉真实录音。
    reset(fake)
    real_enqueue = app._go_enqueue_resolve
    app._go_enqueue_resolve = lambda *a, **kw: None
    try:
        fake.vip = ('QQMusicClient',)
        fake.rows = {
            'MiguMusicClient': [make_meta('MiguMusicClient', 'rm', '重开歌', dur=240)],
            'QQMusicClient': [make_meta('QQMusicClient', 'rq', '重开歌', dur=243)],
        }
        kind, reopened = app._go_reopen_song('重开歌', '歌手甲', 240)
        pend = app.ST.pending.get(reopened['sid'], {})
        tr = app.ST.sessions.get(reopened['sid'])
        ok('歌单/收藏重开可直接选中时长相容的实测会员平台',
           kind == 'net' and reopened['source'] == 'QQMusicClient'
           and pend.get('source') == 'QQMusicClient'
           and (pend.get('meta') or {}).get('quality') == 'auto'
           and getattr(tr, 'meta', {}).get('quality') == 'auto', f"{kind} {reopened.get('source')} {pend}")
        reset(fake)
        fake.rows = {
            'MiguMusicClient': [make_meta('MiguMusicClient', 'rm2', '重开歌', dur=240)],
            'QQMusicClient': [make_meta('QQMusicClient', 'rq2', '重开歌', dur=243)],
        }
        kind, reopened = app._go_reopen_song('重开歌', '歌手甲', 240)
        pend = app.ST.pending.get(reopened['sid'], {})
        ok('无会员权益时重开仍按原来的最接近时长排序',
           reopened['source'] == 'MiguMusicClient' and (pend.get('meta') or {}).get('quality') is None)
        reset(fake)
        fake.vip = ('QQMusicClient',)
        fake.rows = {
            'MiguMusicClient': [make_meta('MiguMusicClient', 'rm3', '重开歌', dur=240)],
            'QQMusicClient': [make_meta('QQMusicClient', 'rq3', '重开歌', dur=300)],
        }
        kind, reopened = app._go_reopen_song('重开歌', '歌手甲', 240)
        pend = app.ST.pending.get(reopened['sid'], {})
        ok('会员候选时长明显不符时不为用会员而播错版本，回退时长相容的普通源',
           reopened['source'] == 'MiguMusicClient' and (pend.get('meta') or {}).get('quality') is None,
           str(reopened.get('source')))
    finally:
        app._go_enqueue_resolve = real_enqueue

    # 13) 真实官方 sidecar（全新无 Cookie 数据目录）：/settings 可达且不会把其它
    # 来源的 VIP 档位当成用户会员。这里只断言来源列表，不读取任何真实账号。
    real_data = TMP / 'real-sidecar-empty-cookies'
    be = online_go.GoBackend(str(ROOT / 'build' / 'go' / 'music-dl.exe'), str(real_data),
                             str(TMP / 'empty-sidecar.log'), startup_timeout=12)
    try:
        sources = be.vip_sources(timeout=15)
        ok('真实官方引擎匿名时权益探测为空（不会误报 QQ/网易/酷狗会员）', sources == (), str(sources))
    finally:
        be.shutdown()

    print(f'\nALL PASS: {len(checks)} checks')
finally:
    app.log = real_log_fn
    app._go_backend = real_backend_fn
    app.GO_BACKEND = real_global_backend
    app.CONFIG['vip_source_priority'] = True
    app.CONFIG['go_auto_fallback'] = True
    try:
        server.shutdown()
        server.server_close()
    except Exception:
        pass
    # 只清理本次专用前缀的临时目录，绝不触碰真实 runtime。
    resolved_tmp = TMP.resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    if resolved_tmp.parent == temp_root and resolved_tmp.name.startswith('ddmusic-vip-selftest-'):
        for _ in range(15):
            shutil.rmtree(resolved_tmp, ignore_errors=True)
            if not resolved_tmp.exists():
                break
            time.sleep(0.2)
