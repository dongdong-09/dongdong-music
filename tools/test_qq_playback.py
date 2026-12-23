# -*- coding: utf-8 -*-
"""QQ 会员音质原生取流回归（隔离 runtime + 纯内存假上游，绝不访问真实 QQ）。

运行：python -X utf8 tools/test_qq_playback.py
覆盖官方音乐 LoginServer 续期、轮换凭据持久化、zzc 签名、签名 GetEVkey
授权、媒体档位、降级实报、试听/非 Range 拒绝、invalidq 类别与熔断、
凭据域隔离、凭据切换清缓存及应用的完整 Range 代理。
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='ddmusic-qq-playback-selftest-'))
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
import qq_playback as qp
import app


checks = []
def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    checks.append(name)
    print(f'[PASS] {name}')


# 全部为明显的合成值；测试输出从不打印真实标识、票据或授权 URL。
UID = '9000000001'
OLD_KEY = 'SYNTHETIC_ONLY_OLD_MUSIC_KEY_aaaaaaaa'
NEW_KEY = 'SYNTHETIC_ONLY_NEW_MUSIC_KEY_bbbbbbbb'
REFRESH = 'SYNTHETIC_ONLY_REFRESH_TOKEN_cccccccc'
ACCESS = 'SYNTHETIC_ONLY_ACCESS_TOKEN_dddddddd'
REFRESH2 = 'SYNTHETIC_ONLY_ROTATED_REFRESH_TOKEN_hhhhhhhh'
OPENID2 = 'SYNTHETIC_ONLY_ROTATED_OPENID_iiiiiiii'
OPENID = 'SYNTHETIC_ONLY_OPENID_eeeeeeee'
EUIN = 'SYNTHETIC_ONLY_EUIN_ffffffff'
STREAM_SECRET = 'SYNTHETIC_ONLY_VKEY_NEVER_REAL_123456789'
UPSTREAM_MSG = '198.51.100.77;invalidq;SYNTHETIC_RAW_UPSTREAM_DETAIL_NEVER_SHOW'
MID = 'SyntheticMid01'
MEDIA = 'SyntheticMedia02'
SIZES = {'size_hires': 5_000_000, 'size_flac': 4_000_000, 'size_320mp3': 3_000_000, 'size_128mp3': 1_200_000}
CLOCK = [1000.0]


def synthetic_cookies(token=OLD_KEY):
    return {
        'uin': UID, 'qqmusic_uin': UID, 'qm_keyst': token, 'qqmusic_key': token,
        'psrf_qqrefresh_token': REFRESH, 'psrf_qqaccess_token': ACCESS,
        'psrf_qqopenid': OPENID, 'psrf_qqunionid': 'SYNTHETIC_ONLY_UNIONID_gggggggg',
        'psrf_musickey_createtime': '1700000000', 'psrf_access_token_expiresAt': '1999999999',
        'euin': EUIN, 'uin_cookie': 'CALLER_FIELD_MUST_NOT_BE_FORWARDED',
        'x_unrecognized_cookie': 'NOT_FOR_WIRE',
    }


class FakeResponse:
    def __init__(self, status=200, payload=None, headers=None, cookies=None, content=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.cookies = cookies or {}
        self.content = content if content is not None else b''
        self.closed = False

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def close(self):
        self.closed = True


class MemoryUpstream:
    """记录协议形状并返回可控授权的假官方接口；不接触任何网络。"""
    def __init__(self):
        self.mode = 'ok'
        self.renew_calls = []
        self.signed_calls = []
        self.stream_calls = []
        self.song_mid = MID
        self.media_mid = MEDIA

    @staticmethod
    def _encrypted_reply(payload):
        """模拟 ag-1 响应：官方线协议是 JSON 明文与固定协议掩码逐字节异或。"""
        plain = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        wire = bytes(a ^ b for a, b in zip(plain, qp._CGI_RESPONSE_MASK))
        return FakeResponse(payload=None, content=wire)

    def reset(self, mode):
        self.mode = mode
        self.renew_calls.clear()
        self.signed_calls.clear()
        self.stream_calls.clear()
        self.song_mid, self.media_mid = MID, MEDIA

    def post(self, url, **kw):
        if 'musicu.fcg' in url:
            body = json.loads(kw['data'].decode('utf-8'))
            self.renew_calls.append({
                'headers': dict(kw.get('headers') or {}), 'body': body,
                'allow_redirects': kw.get('allow_redirects'),
            })
            if self.mode == 'renew_fail':
                # 错误应答故意夹带 musickey/msg；实现不得收下，也不得回显。
                return FakeResponse(payload={'code': 0, 'req': {'code': -1901, 'data': {
                    'musickey': 'BOGUS_DEFAULT_KEY_MUST_NOT_BE_ACCEPTED', 'msg': UPSTREAM_MSG}}})
            cookies = {'psrf_qqopenid': '', 'psrf_qqrefresh_token': REFRESH, 'psrf_qqaccess_token': ACCESS,
                       'psrf_musickey_createtime': '1700001234', 'psrf_access_token_expiresAt': '0'}
            return FakeResponse(payload={'code': 0, 'req': {'code': 0, 'data': {
                'musickey': NEW_KEY, 'keyExpiresIn': 3600, 'musickeyCreateTime': 1700001234,
                'refresh_token': REFRESH2, 'openid': OPENID2}}}, cookies=cookies)
        if 'musics.fcg' in url:
            supplied_sign = (kw.get('params') or {}).get('sign')
            encrypted = 'encoding' in (kw.get('params') or {})
            if encrypted:
                nonce_and_cipher = __import__('base64').b64decode(kw['data'])
                decryptor = qp.AES.new(qp._CGI_GCM_KEY, qp.AES.MODE_GCM, nonce=nonce_and_cipher[:12])
                raw = decryptor.decrypt_and_verify(nonce_and_cipher[12:-16], nonce_and_cipher[-16:]).decode('utf-8')
            else:
                raw = kw['data'].decode('utf-8')
            parsed = json.loads(raw)
            self.signed_calls.append({
                'module': (parsed.get('req') or parsed.get('req_1'))['module'],
                'method': (parsed.get('req') or parsed.get('req_1'))['method'],
                'raw': raw, 'sign_ok': supplied_sign == qp.sign_payload(raw),
                'headers': dict(kw.get('headers') or {}), 'body': parsed,
                'encrypted': encrypted, 'encoding': (kw.get('params') or {}).get('encoding'),
                'allow_redirects': kw.get('allow_redirects'),
            })
            if (parsed.get('req') or {}).get('method') == 'CgiGetTrackInfo':
                file_info = {} if self.mode == 'no_sizes' else dict(SIZES)
                file_info['media_mid'] = self.media_mid
                return FakeResponse(payload={'code': 0, 'req': {'code': 0, 'data': {
                    'tracks': [{'mid': self.song_mid, 'file': file_info}]}}})
            if self.mode == 'invalidq':
                return FakeResponse(payload={'code': 0, 'req': {'code': 104009, 'data': {
                    'msg': UPSTREAM_MSG, 'midurlinfo': [{'purl': 'https://ws.stream.qqmusic.qq.com/' + STREAM_SECRET}]}}})
            names = (parsed.get('req') or parsed.get('req_1'))['param']['filename']
            infos = []
            for name in names:
                tier = next(t for t in qp.TIERS if name.startswith(t.prefix))
                grant = True
                code = 0
                if self.mode == 'downgrade128' and tier.code != '128k':
                    grant, code = False, 104003
                if self.mode == 'denied':
                    grant, code = False, 104003
                if self.mode == 'empty':
                    grant, code = False, 0
                if self.mode == 'invalid_item':
                    grant, code = False, 104005
                purl = ('https://ws.stream.qqmusic.qq.com/' + name + '?vkey=' + STREAM_SECRET) if grant else ''
                info = {'filename': name, 'result': code, 'purl': purl, 'vkey': STREAM_SECRET if grant else ''}
                if self.mode == 'bad_filename':
                    info['filename'] = 'M999unexpected.mp3'
                infos.append(info)
            grant_data = {'midurlinfo': infos, 'sip': ['https://ws.stream.qqmusic.qq.com/']}
            if encrypted:
                return self._encrypted_reply({'code': 0, 'req_1': {'code': 0, 'data': grant_data}})
            return FakeResponse(payload={'code': 0, 'req': {'code': 0, 'data': grant_data}})
        raise AssertionError('unexpected fake endpoint')

    def get(self, url, **kw):
        self.stream_calls.append({'url': url, 'headers': dict(kw.get('headers') or {}),
                                  'allow_redirects': kw.get('allow_redirects')})
        name = url.split('/')[-1].split('?')[0]
        tier = next(t for t in qp.TIERS if name.startswith(t.prefix))
        expected = SIZES[tier.size_key]
        mode = self.mode
        if mode == 'preview_all' or (mode == 'preview_higher' and tier.code != '128k'):
            expected //= 4
        if mode == 'nonseekable':
            return FakeResponse(status=200, headers={'Content-Type': 'audio/mpeg', 'Content-Length': str(expected)})
        return FakeResponse(status=206, headers={
            'Content-Type': 'audio/flac' if tier.ext == 'flac' else 'audio/mpeg',
            'Content-Range': f'bytes 0-1/{expected}', 'Content-Length': '2', 'Accept-Ranges': 'bytes'})


def client_for(up):
    return qp.QQMusicPlayback(clock=lambda: CLOCK[0], transport=lambda: up)


# 1. 协议基元与完整成功路径。
ok('公开 zzc 向量与摘要形状', qp.sign_payload('hello world') == 'zzcfb3415bc4nfoxmd9uik71mkomtubjfjp141a1cbbcc'
   and qp.sign_payload('123') == 'zzcec1b555gzqzg7laztguyjl2bu20r6x1w50c55f60')
up = MemoryUpstream()
cli = client_for(up)
got = cli.resolve({'id': MID}, synthetic_cookies())
ok('真实续期→权威媒体信息→签名授权→完整流核验才返回高档',
   got.get('valid') and got.get('quality') == 'flac24bit' and got.get('ext') == 'flac'
   and got.get('size_bytes') == SIZES['size_hires']
   and got.get('vip_quality_verified') is True and got.get('native_quality_verified') is True
   and got.get('bitrate_kbps') == 0
   and got.get('category') == 'ok', str({k: got.get(k) for k in ('valid', 'quality', 'category')}))
renew = up.renew_calls[0]
renew_body = renew['body']
renew_param = renew_body['req']['param']
ok('续期走音乐 LoginServer 而非授权码兑换，登录类型为数值 2 且不跟随重定向', renew['allow_redirects'] is False
   and renew_body['req']['module'] == 'music.login.LoginServer' and renew_body['req']['method'] == 'Login'
   and renew_body['comm'] == {'tmeLoginType': 2, 'g_tk': 5381, 'platform': 'yqq', 'ct': 24, 'cv': 0}
   and type(renew_body['comm']['tmeLoginType']) is int
   and renew['headers'].get('Content-Type') == 'application/x-www-form-urlencoded'
   and 'psrf_qqrefresh_token' not in renew['headers'].get('Cookie', ''))
ok('续期请求完整携带当前票据与本账号刷新凭据', renew_param == {
   'openid': OPENID, 'access_token': ACCESS, 'refresh_token': REFRESH,
   'expired_in': 1999999999, 'musicid': int(UID), 'musickey': OLD_KEY,
   'refresh_key': '', 'loginMode': 2})
ok('续期的新票与轮换凭据进入内存工作集，空 Set-Cookie 不清掉已有字段',
   cli._working.get('qm_keyst') == NEW_KEY and cli._working.get('psrf_qqopenid') == OPENID2
   and cli._working.get('psrf_qqrefresh_token') == REFRESH2
   and cli._working.get('psrf_musickey_createtime') == '1700001234')
ok('续期后用签名接口读取权威目录与 EVkey 授权，不再走对同一票据拒绝的旧路由',
   [c['method'] for c in up.signed_calls] == ['CgiGetTrackInfo', 'CgiGetEVkey']
   and all(c['sign_ok'] for c in up.signed_calls))
track_call, vkey_call = up.signed_calls
ok('取链接口用续期后的新票、正确摘要、官方模块和降序音质文件名，不把授权送给错误模块',
   track_call['body']['comm']['authst'] == NEW_KEY
   and not track_call['encrypted'] and not vkey_call['encrypted']
   and vkey_call['body']['comm']['ct'] == 19 and vkey_call['body']['comm']['cv'] == 1859
   and vkey_call['body']['comm']['uin'] == UID
   and vkey_call['body']['comm']['authst'] == NEW_KEY
   and vkey_call['body']['comm']['qqmusic_key'] == NEW_KEY
   and vkey_call['body']['comm']['g_tk'] == qp.hash33(NEW_KEY)
   and vkey_call['body']['comm']['g_tk_new_20200303'] == qp.hash33(NEW_KEY)
   and vkey_call['body']['req']['module'] == 'music.vkey.GetEVkey'
   and vkey_call['body']['req']['method'] == 'CgiGetEVkey'
   and len(vkey_call['body']['req']['param']['guid']) == 10 and vkey_call['body']['req']['param']['guid'].isdigit()
   and vkey_call['body']['req']['param']['uin'] == UID
   and vkey_call['body']['req']['param']['ctx'] == 0
   and vkey_call['body']['req']['param']['songmid'] == [MID] * 4
   and vkey_call['body']['req']['param']['songtype'] == [0] * 4
   and vkey_call['body']['req']['param']['filename'] == [
       'RS01' + MEDIA + '.flac', 'F000' + MEDIA + '.flac', 'M800' + MEDIA + '.mp3', 'M500' + MEDIA + '.mp3']
   )
wire = track_call['headers'].get('Cookie', '')
wire_fields = dict(part.split('=', 1) for part in wire.split('; '))
expected_wire = {
    'uin': UID, 'qqmusic_uin': UID, 'qm_keyst': NEW_KEY, 'qqmusic_key': NEW_KEY,
    'musickey': NEW_KEY, 'psrf_qqopenid': OPENID2,
    'psrf_qqunionid': 'SYNTHETIC_ONLY_UNIONID_gggggggg', 'psrf_qqaccess_token': ACCESS,
    'psrf_qqrefresh_token': REFRESH2, 'psrf_musickey_createtime': '1700001234',
    'psrf_access_token_expiresAt': '1999999999', 'euin': EUIN,
}
ok('签名音乐接口回传续期后的票据与同批官方会话字段，保留新式票据所需的配套 Cookie',
   wire_fields == expected_wire and vkey_call['headers'].get('Cookie') == wire)
ok('音乐接口不转发调用方的任意 Cookie 名，也不接受可破坏请求头的字段值',
   'CALLER_FIELD_MUST_NOT_BE_FORWARDED' not in wire and 'NOT_FOR_WIRE' not in wire
   and qp.QQMusicPlayback._wire_cookie(UID, NEW_KEY, {
       'pgv_info': 'synthetic=ok', 'skey': 'BAD\r\nX-Injected: 1', 'qsid': 'BAD;OTHER=x',
       'psrf_qqrefresh_token': 'BAD\nLEAK', 'x_unknown': 'NEVER'})
   == f'uin={UID}; qqmusic_uin={UID}; qm_keyst={NEW_KEY}; qqmusic_key={NEW_KEY}; pgv_info=synthetic=ok')
cdn = up.stream_calls[0]
ok('授权流探测只发 Range，不带登录 Cookie 或引用页之外的账号字段',
   cdn['headers'].get('Range') == 'bytes=0-1' and 'Cookie' not in cdn['headers']
   and not any(x in json.dumps(cdn['headers']) for x in (NEW_KEY, OLD_KEY, REFRESH, REFRESH2, ACCESS, EUIN))
   and cdn['allow_redirects'] is False)
before_renew = len(up.renew_calls)
got_again = cli.resolve({'id': MID}, synthetic_cookies())
ok('有效期内复用续期结果，不对每首歌重复刷新', got_again.get('valid') and len(up.renew_calls) == before_renew)
saved_after_renew = dict(synthetic_cookies(NEW_KEY))
saved_after_renew.update({'psrf_qqrefresh_token': REFRESH2, 'psrf_qqopenid': OPENID2,
                          'psrf_musickey_createtime': '1700001234'})
got_saved = cli.resolve({'id': MID}, saved_after_renew)
ok('账号文件保存续期新票后，下一次传入新票仍复用同一份有效票据而不重复续期',
   got_saved.get('valid') and len(up.renew_calls) == before_renew)
got_stale = cli.resolve({'id': MID}, synthetic_cookies())
ok('并发调用仍持有换代前快照时，不把同一账号误当换号清缓存或重复续期',
   got_stale.get('valid') and len(up.renew_calls) == before_renew)
CLOCK[0] += 3301
cli.resolve({'id': MID}, synthetic_cookies())
ok('临近票据到期主动续期', len(up.renew_calls) == before_renew + 1)

# 2. 实际授权档位与安全降级；绝不把较低档标成高档。
CLOCK[0] += 10000
up.reset('downgrade128'); cli.reset()
got = cli.resolve({'id': MID}, synthetic_cookies())
ok('高档未授权时如实回落并报告实际标准档', got.get('valid') and got.get('quality') == '128k'
   and got.get('ext') == 'mp3' and got.get('quality_label') == '标准 128K'
   and got.get('bitrate_kbps') == 128 and got.get('size_bytes') == SIZES['size_128mp3']
   and got.get('native_quality_verified') is True and got.get('vip_quality_verified') is False)
up.reset('preview_higher'); cli.reset()
got = cli.resolve({'id': MID}, synthetic_cookies())
ok('高抽样档实为短试听会逐档拒绝，最终只返回完整标准档', got.get('valid') and got.get('quality') == '128k'
   and got.get('size_bytes') == SIZES['size_128mp3'] and len(up.stream_calls) >= 2)

# 3. 各类失败收束为受控类别，不能冒充完整音频。
for mode, category in (('preview_all', 'incomplete_stream'), ('nonseekable', 'stream_not_seekable'),
                       ('empty', 'no_grant'), ('denied', 'quality_not_granted'),
                       ('invalid_item', 'upstream_refused'), ('bad_filename', 'protocol_changed'),
                       ('no_sizes', 'metadata_missing')):
    up.reset(mode); cli.reset(); CLOCK[0] += 1000
    bad = cli.resolve({'id': MID}, synthetic_cookies())
    ok(f'{mode} 不发播放授权而返回 {category}', bad.get('valid') is False and bad.get('category') == category
       and 'url' not in bad and STREAM_SECRET not in json.dumps(bad), str(bad.get('category')))
ok('全试听时尝试过低档仍不得放行', up.mode == 'no_sizes' and not bad.get('url'))

up.reset('invalidq'); cli.reset(); CLOCK[0] += 1000
bad = cli.resolve({'id': MID}, synthetic_cookies())
serialized = json.dumps(bad)
ok('invalidq 单独分类且不回显上游正文、IP、链接或票据', bad.get('valid') is False
   and bad.get('category') == 'credential_rejected' and bad.get('node') == 104009
   and all(x not in serialized for x in (UPSTREAM_MSG, STREAM_SECRET, OLD_KEY, NEW_KEY, REFRESH)))
calls_before = len(up.signed_calls)
again = cli.resolve({'id': MID}, synthetic_cookies())
ok('明确拒绝后短时熔断，避免每首歌重复打上游', again.get('category') == 'credential_rejected'
   and len(up.signed_calls) == calls_before)
CLOCK[0] += qp.REJECT_BACKOFF + 1
cli.resolve({'id': MID}, synthetic_cookies())
ok('冷却后允许重试一次', len(up.signed_calls) > calls_before)

up.reset('renew_fail'); cli.reset(); CLOCK[0] += 10000
got = cli.resolve({'id': MID}, synthetic_cookies())
ok('错误续期应答不覆盖好票；仍可用旧票单独尝试', got.get('valid') and up.signed_calls
   and all((c['body']['comm'].get('authst') == OLD_KEY) if not c['encrypted'] else
           (c['body']['comm']['g_tk'] == qp.hash33(OLD_KEY)) for c in up.signed_calls)
   and 'BOGUS_DEFAULT_KEY_MUST_NOT_BE_ACCEPTED' not in json.dumps(got))
up.reset('ok'); cli.reset()
ok('缺失或非法字段不发起网络请求', cli.resolve({'id': '../bad'}, synthetic_cookies()).get('category') == 'metadata_missing'
   and cli.resolve({'id': MID}, {'uin': UID, 'qm_keyst': 'tiny'}).get('category') == 'credential_missing'
   and not up.signed_calls and not up.renew_calls)

# 续期结果只能从成功应答进入工作集，并在成功后可交给调用方持久化。
CLOCK[0] += 10000
persisted = {}
cli_persist = qp.QQMusicPlayback(clock=lambda: CLOCK[0], transport=lambda: up,
                                 on_renew=lambda old, new: persisted.update(stale=old, fresh=new))
got = cli_persist.resolve({'id': MID}, synthetic_cookies())
fresh_snapshot = persisted.get('fresh') or {}
ok('成功续期回调收到完整轮换快照，含新票、新刷新凭据与新时间且只含白名单字段',
   got.get('valid') and fresh_snapshot.get('qm_keyst') == NEW_KEY
   and fresh_snapshot.get('psrf_qqrefresh_token') == REFRESH2
   and fresh_snapshot.get('psrf_qqopenid') == OPENID2
   and fresh_snapshot.get('psrf_musickey_createtime') == '1700001234'
   and persisted.get('stale', {}).get('qm_keyst') == OLD_KEY
   and 'x_unrecognized_cookie' not in fresh_snapshot and 'uin_cookie' not in fresh_snapshot)
before = len(up.renew_calls)
got2 = cli_persist.resolve({'id': MID}, fresh_snapshot)
ok('回调保存的新票再次传入时沿用内存票据，不再触发票据续期', got2.get('valid')
   and cli_persist.renew_count == 1 and len(up.renew_calls) == before)
cli_persist._on_renew = lambda old, new: (_ for _ in ()).throw(RuntimeError('synthetic persist failure'))
cli_persist.reset()
CLOCK[0] += 10000
got3 = cli_persist.resolve({'id': MID}, synthetic_cookies())
ok('持久化钩子异常不回滚已经成功的官方续期，也不把凭据异常泄露给用户', got3.get('valid')
   and got3.get('quality') == 'flac24bit' and cli_persist.renew_count == 2)
cli_persist._on_renew = None


# 4. 应用接线：实时会员确认让 QQ 进入会员音质路径；只有原生完整流才显示档位。
COOKIES = synthetic_cookies()
acct = {'qq': {'cookies': COOKIES, 'uin': UID, 'vipType': 'VIP', 'savedAt': 1700000000}}
(TMP / 'runtime' / 'accounts.json').write_text(json.dumps(acct), encoding='utf-8')
# 应用持久化只接受同一登录谱系的白名单轮换字段，且不破坏其它账号资料。
renew_stale = dict(COOKIES)
renew_fresh = dict(saved_after_renew)
renew_fresh['x_unknown_response_field'] = 'MUST_NOT_BE_STORED'
persisted_ok = app.qq_persist_renewed_session(renew_stale, renew_fresh)
on_disk = json.loads((TMP / 'runtime' / 'accounts.json').read_text(encoding='utf-8'))
stored_ck = on_disk['qq']['cookies']
ok('应用回调把轮换后的票据、刷新凭据、开放标识与时间原子写回，并保留原登录时间及无关字段',
   persisted_ok and stored_ck['qm_keyst'] == NEW_KEY and stored_ck['qqmusic_key'] == NEW_KEY
   and stored_ck['psrf_qqrefresh_token'] == REFRESH2 and stored_ck['psrf_qqopenid'] == OPENID2
   and stored_ck['psrf_musickey_createtime'] == '1700001234'
   and stored_ck.get('uin_cookie') == COOKIES['uin_cookie'] and 'x_unknown_response_field' not in stored_ck
   and on_disk['qq']['savedAt'] == 1700000000 and on_disk['qq']['vipType'] == 'VIP')
new_login_stale = dict(renew_stale)
new_login_fresh = dict(renew_fresh)
new_login_stale['psrf_qqrefresh_token'] = 'SYNTHETIC_OTHER_ACCOUNT_REFRESH_TOKEN'
new_login_fresh['psrf_qqrefresh_token'] = REFRESH2
new_login_fresh['qm_keyst'] = qp._safe_value('SYNTHETIC_OTHER_ACCOUNT_TICKET_MUST_NOT_OVERWRITE')
ok('迟到的旧续期结果不能覆盖随后重新登录取得的另一条凭据',
   app.qq_persist_renewed_session(new_login_stale, new_login_fresh) is False
   and json.loads((TMP / 'runtime' / 'accounts.json').read_text(encoding='utf-8'))['qq']['cookies']['qm_keyst'] == NEW_KEY)
(TMP / 'runtime' / 'accounts.json').write_text(json.dumps(acct), encoding='utf-8')
LOGS = []
app.log = lambda *a, **k: LOGS.append(' '.join(str(x) for x in a))
app.qq_membership = lambda ck=None, timeout=6.0: {'known': True, 'vip': True, 'label': 'VIP', 'stale': False}


class AppFakeBackend:
    def __init__(self):
        self._port = 32124
        self.vip = ('KugouMusicClient',)
        self.rules = {}
        self.rows = {}
        self.inspect_calls = []
        self.stream_urls = []

    def vip_sources(self):
        return tuple(self.vip)

    def inspect(self, meta):
        source = meta.get('source') or ''
        self.inspect_calls.append((source, str(meta.get('id') or ''), meta.get('quality')))
        rule = self.rules.get((source, str(meta.get('id') or ''), meta.get('quality')))
        return dict(rule) if rule else {'valid': False, 'preview_only': False, 'reason': 'not_found'}

    def search(self, source, query, limit=8):
        return [dict(x) for x in self.rows.get(source, [])][:limit]

    def stream_url(self, meta):
        url = f'http://127.0.0.1:{self._port}/stream?source={meta.get("source")}&quality={meta.get("quality")}'
        self.stream_urls.append(url)
        return url

    def valid(self, source, ident, quality=None, ext='mp3', size=2_500_000):
        self.rules[(source, ident, quality)] = {
            'valid': True, 'preview_only': False, 'reason': '', 'size_bytes': size,
            'size': f'{size / 1024 / 1024:.2f} MB', 'url': f'https://fake.invalid/{ident}.{ext}'}


fake = AppFakeBackend()
app._go_backend = lambda: fake
app.GO_BACKEND = fake
app.QQ_PLAYBACK = cli


def reset_app(upstream_mode):
    up.reset(upstream_mode)
    cli.reset()
    CLOCK[0] += 10000
    fake.inspect_calls.clear()
    fake.stream_urls.clear()
    fake.rules.clear()
    fake.rows.clear()
    with app.ST.lock:
        app.ST.pending.clear()
        app.ST.items.clear()
        app.ST.sessions.clear()
        app.ST.resolving.clear()
    LOGS.clear()


def meta_for(ident, name='合成验收曲', singer='合成歌手', dur=240):
    return {'id': ident, 'vendor': 'qq', 'source': 'QQMusicClient', 'name': name,
            'singer': singer, 'album': '合成专辑', 'durationS': dur, 'cover': '', 'extra': {}, 'rank': 0}


def add_item(ident, name='合成验收曲'):
    return app.song_to_item(app.GoTrack(meta_for(ident, name), 'QQMusicClient'), 'QQMusicClient')


server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
server.daemon_threads = True
port = server.server_address[1]
app.PORT = port
app.UI_PORT[0] = app.SERVER_PORT[0] = port
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{port}'

try:
    reset_app('ok')
    # 仅 title+实际 size 是授权结果；不把 0 误写成无损检查缺失。
    item = add_item(MID)
    before_vip, before_ok = int(app._GO_SCHED.get('vip_hits') or 0), int(app._GO_SCHED.get('native_qq_ok') or 0)
    out = app._go_resolve_one(item['sid'], explicit=True)
    song = app.ST.sessions.get(item['sid'])
    ok('应用实时会员确认将 QQ 纳入音质路径，原生完整授权优先且不重复请求 sidecar',
       out and out['stream'] and out['source'] == 'QQMusicClient' and out['ext'] == 'flac'
       and out['lossless'] is True and out['qualityLabel'] == 'Hi-Res FLAC'
       and out['vipQualityVerified'] is True and fake.inspect_calls == []
       and int(app._GO_SCHED['native_qq_ok']) == before_ok + 1
       and int(app._GO_SCHED['vip_hits']) == before_vip + 1)
    ok('授权 URL 只活在后端歌曲对象，不进入歌曲 JSON 或日志',
       song is not None and song.download_url.startswith('https://ws.stream.qqmusic.qq.com/')
       and STREAM_SECRET in song.download_url
       and STREAM_SECRET not in json.dumps(out) and STREAM_SECRET not in '\n'.join(LOGS)
       and all(x not in json.dumps(out) for x in (OLD_KEY, NEW_KEY, REFRESH, ACCESS)))
    api = json.loads(urlopen(BASE + '/api/vip-source', timeout=8).read().decode('utf-8'))
    ok('会员来源接口只报告平台标签，QQ 由实时会员确认启用',
       api.get('ok') and api.get('active') and any(x.get('id') == 'QQMusicClient' for x in api.get('sources', []))
       and any(x.get('id') == 'KugouMusicClient' for x in api.get('sources', []))
       and all(x in ('id', 'label') for row in api.get('sources', []) for x in row))
    # 每日推荐/歌单带原始 mid：点原曲必须直接核验原曲，而不是用歌名重新搜到另一个版本。
    before_vip, before_ok = int(app._GO_SCHED.get('vip_hits') or 0), int(app._GO_SCHED.get('native_qq_ok') or 0)
    direct = app._go_reopen_qq_song('合成原曲', '合成歌手', '合成专辑', 239, '', MID)
    dsid = (direct or {}).get('sid')
    dsong = app.ST.sessions.get(dsid) if dsid else None
    ok('QQ 账号原曲按原始 mid 直接取得完整原生会员流，不发起跨源搜索、不丢录音身份',
       bool(direct) and direct.get('stream') is True and direct.get('source') == 'QQMusicClient'
       and direct.get('qualityLabel') == 'Hi-Res FLAC' and direct.get('vipQualityVerified') is True
       and direct.get('sizeBytes') == SIZES['size_hires'] and fake.inspect_calls == []
       and int(app._GO_SCHED['native_qq_ok']) == before_ok + 1 and int(app._GO_SCHED['vip_hits']) == before_vip + 1
       and dsong is not None and STREAM_SECRET in (dsong.download_url or '')
       and STREAM_SECRET not in json.dumps(direct)
       and all(x not in json.dumps(direct) + '\n'.join(LOGS) for x in (OLD_KEY, NEW_KEY, REFRESH, REFRESH2, ACCESS)))
    no_media = MemoryUpstream()
    no_media.reset('invalid_item')
    old_client = app.QQ_PLAYBACK
    app.QQ_PLAYBACK = client_for(no_media)
    failed_direct = app._go_reopen_qq_song('合成原曲', '合成歌手', '合成专辑', 239, '', MID)
    app.QQ_PLAYBACK = old_client
    ok('原曲原生授权失败时不冒充会员成功，交回原回退链且不把上游正文写进日志',
       failed_direct is None and fake.inspect_calls == []
       and [c['method'] for c in no_media.signed_calls] == ['CgiGetTrackInfo', 'CgiGetEVkey']
       and all(x not in '\n'.join(LOGS) for x in (UPSTREAM_MSG, OLD_KEY, NEW_KEY, REFRESH, REFRESH2, ACCESS)))
    account_track = app.qq_track({'name': '合成原曲', 'mid': MID, 'id': 123, 'interval': 239, 'singer': [], 'album': {}})
    js_source = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
    ok('QQ 账号曲目携带来源标记，前端重新打开和队列升级都保留原始 mid 发给后端',
       account_track.get('vendor') == 'qq' and account_track.get('mid') == MID
       and 'body.qqMid = qqMid' in js_source and "t.vendor === 'qq' ? t.mid" in js_source
       and 'base.qqMid = t.mid' in js_source and 'entry.qqMid = t.mid' in js_source
       and "qq_mid=body.get('qqMid')" in (ROOT / 'app.py').read_text(encoding='utf-8'))

    # 用真实应用的 HTTP 代理验证原生授权流的完整 Range 传递和断流错误脱敏。
    total = SIZES['size_hires']
    seen_headers = []

    class StreamBody:
        def __init__(self, start, end):
            self.start, self.end = start, end

        def iter_content(self, chunk=131072):
            for pos in range(self.start, self.end + 1, chunk):
                yield bytes((i % 251) for i in range(pos, min(self.end + 1, pos + chunk)))

        def close(self):
            pass

    def fake_stream_get(url, headers=None, **kw):
        seen_headers.append(dict(headers or {}))
        value = (headers or {}).get('Range', '')
        if value == 'bytes=0-1':
            start, end = 0, 1
        elif value.startswith('bytes='):
            left = value[6:].split('-', 1)
            start, end = int(left[0]), int(left[1])
        else:
            start, end = 0, total - 1
        return StreamResp(206, {'Content-Type': 'audio/flac', 'Content-Length': str(end - start + 1),
                               'Content-Range': f'bytes {start}-{end}/{total}', 'Accept-Ranges': 'bytes'},
                          StreamBody(start, end))

    class StreamResp:
        def __init__(self, status, headers, body):
            self.status_code, self.headers, self.body = status, headers, body

        def iter_content(self, chunk):
            return self.body.iter_content(chunk)

        def close(self):
            self.body.close()

    with patch.object(requests, 'get', fake_stream_get):
        req = Request(BASE + f'/api/stream?sid={item["sid"]}', headers={'Range': 'bytes=100-199'})
        with urlopen(req, timeout=8) as response:
            body = response.read()
            ok('原生授权流经应用返回真实 206、Content-Range 与正确的 100 字节',
               response.status == 206 and response.headers.get('Content-Range') == f'bytes 100-199/{total}'
               and response.headers.get('Content-Length') == '100'
               and response.headers.get('Accept-Ranges') == 'bytes'
               and body == bytes((i % 251) for i in range(100, 200)))
            ok('代理原样转发 Range，授权 URL 与账号凭据不发给错误的域',
               seen_headers[-1].get('Range') == 'bytes=100-199'
               and seen_headers[-1].get('Referer') == 'https://y.qq.com/'
               and not any(x in json.dumps(seen_headers[-1]) for x in (OLD_KEY, NEW_KEY, REFRESH, ACCESS, STREAM_SECRET)))
        req = Request(BASE + f'/api/stream?sid={item["sid"]}', headers={'Range': 'bytes=0-1'})
        with urlopen(req, timeout=8) as response:
            ok('首个 Range 起点也可流式取回', response.status == 206 and len(response.read()) == 2)
        req = Request(BASE + f'/api/stream?sid={item["sid"]}', headers={'Range': 'bytes=4999998-4999999'})
        with urlopen(req, timeout=8) as response:
            ok('尾部字节范围对应权威总长', response.status == 206 and len(response.read()) == 2
               and response.headers.get('Content-Range') == f'bytes 4999998-4999999/{total}')
        # 平台明确不按 Range 返回时，不能仅凭 200 标成会员档（原生探测已经拦在解析阶段）。
        # 已解析后若源站行为变化，代理也保留上游真实状态，不伪造 206。
        def nonrange_get(url, headers=None, **kw):
            return StreamResp(200, {'Content-Type': 'audio/flac', 'Content-Length': '4'}, StreamBody(0, 3))
        with patch.object(requests, 'get', nonrange_get):
            req = Request(BASE + f'/api/stream?sid={item["sid"]}', headers={'Range': 'bytes=0-1'})
            with urlopen(req, timeout=8) as response:
                ok('播放中源站不再支持 Range 时不伪造部分响应', response.status == 200
                   and 'Content-Range' not in response.headers and response.read() == bytes((i % 251) for i in range(4)))
        def broken_get(url, headers=None, **kw):
            raise requests.exceptions.ConnectionError(f'https://ws.stream.qqmusic.qq.com/M800? vkey={STREAM_SECRET} refused')
        with patch.object(requests, 'get', broken_get):
            try:
                urlopen(Request(BASE + f'/api/stream?sid={item["sid"]}', headers={'Range': 'bytes=0-1'}), timeout=8)
                failed_properly = False
            except HTTPError as err:
                error_body = err.read().decode('utf-8')
                failed_properly = err.code == 502
            ok('流代理异常不回显 requests 文本里的签名 URL/vkey',
               failed_properly and STREAM_SECRET not in error_body and '取流失败' in error_body
               and STREAM_SECRET not in '\n'.join(LOGS))

    # 原生只授权标准档：保留真实来源和完整流，但不计作会员高档命中。
    reset_app('downgrade128')
    before_vip = int(app._GO_SCHED.get('vip_hits') or 0)
    item = add_item(MID)
    out = app._go_resolve_one(item['sid'], explicit=True)
    ok('原生最终只授权标准档时如实显示标准 128K，不计会员命中',
       out and out['stream'] and out['ext'] == 'mp3' and out['qualityLabel'] == '标准 128K'
       and out['vipQualityVerified'] is False and int(app._GO_SCHED['vip_hits']) == before_vip
       and app.ST.sessions[item['sid']]._native_download_url.startswith('https://ws.stream.qqmusic.qq.com/'),
       str({'out': {k: (out or {}).get(k) for k in ('stream', 'ext', 'qualityLabel', 'vipQualityVerified')},
            'vip_hit_delta': int(app._GO_SCHED['vip_hits']) - before_vip,
            'native_kept': bool(app.ST.sessions[item['sid']]._native_download_url)}))

    # 原生会员档失效，sidecar 只给普通 mp3：可以播放，但绝不显示 SQ/HQ 或计作会员命中。
    reset_app('preview_all')
    fake.valid('QQMusicClient', MID, 'auto', ext='mp3', size=2_400_000)
    before_vip = int(app._GO_SCHED.get('vip_hits') or 0)
    before_fail = int(app._GO_SCHED.get('native_qq_failed') or 0)
    item = add_item(MID)
    out = app._go_resolve_one(item['sid'], explicit=True)
    song = app.ST.sessions.get(item['sid'])
    ok('会员音质只给试听时回退 sidecar 普通档，并如实去掉会员档标签',
       out and out['stream'] and out['ext'] == 'mp3' and out['qualityLabel'] == ''
       and out['vipQualityVerified'] is False and song is not None and song._native_download_url == ''
       and fake.inspect_calls == [('QQMusicClient', MID, 'auto')]
       and int(app._GO_SCHED['vip_hits']) == before_vip
       and int(app._GO_SCHED['native_qq_failed']) == before_fail + 1
       and all(x not in json.dumps(out) + '\n'.join(LOGS) for x in (STREAM_SECRET, UPSTREAM_MSG)),
       str({'out': {k: (out or {}).get(k) for k in ('stream', 'ext', 'qualityLabel', 'vipQualityVerified', 'source')},
            'inspect': fake.inspect_calls, 'native_url': getattr(song, '_native_download_url', 'missing') == '',
            'vip_hit_delta': int(app._GO_SCHED['vip_hits']) - before_vip,
            'native_fail_delta': int(app._GO_SCHED['native_qq_failed']) - before_fail}))

    # 原生票据被拒、sidecar 与全部替补都失败：向页面给出固定、安全的重新登录提示。
    reset_app('invalidq')
    item = add_item(MID)
    out = app._go_resolve_one(item['sid'], explicit=True)
    failed_item = app.ST.items.get(item['sid'], {})
    ok('全部回退失败才显示明确票据类别，不显示上游 invalidq 正文或地址',
       out is None and failed_item.get('unavailable') is True
       and failed_item.get('resolveError') == qp.failure_text('credential_rejected')
       and all(x not in json.dumps(failed_item, ensure_ascii=False) + '\n'.join(LOGS)
               for x in (UPSTREAM_MSG, 'invalidq', STREAM_SECRET, OLD_KEY, NEW_KEY, REFRESH)))

    # 退出/换票/重新扫码：账号保存清空内存派生状态，下一次必须重新验证。
    cli._working = {'marker': 'derived-state'}
    cli._rejected_until = CLOCK[0] + 9999
    app.acct_save({'qq': {'cookies': synthetic_cookies(NEW_KEY), 'uin': UID, 'savedAt': 1700000001}})
    ok('账号票据变更清空续期结果与拒绝熔断，不复用上一账号的派生状态',
       cli._working == {} and cli._rejected_until == 0.0 and cli._source_fingerprint == '')
    source = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
    ok('结果行只展示后端明确返回的授权档位', 'it.qualityLabel' in source and 'it.vipQualityVerified' in source
       and '实际取得' in source)
finally:
    server.shutdown()
    server.server_close()

print(f'\nALL PASS: {len(checks)} checks')
