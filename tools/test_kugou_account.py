# -*- coding: utf-8 -*-
"""隔离验证酷狗官方账号歌单适配（不联网、不读取真实账号）。"""
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import kugou_account as ka

PASS = 0


def ok(cond, label):
    global PASS
    if not cond:
        raise AssertionError(label)
    PASS += 1
    print('[PASS]', label)


COOKIES = {'token': 'unit-test-token-not-real', 'userid': '123456789', 'KUGOU_API_MID': '987654321',
           'dfid': 'unit-dfid', 'KUGOU_API_GUID': 'unit-guid', 'KUGOU_API_MAC': 'unit-mac'}


class Response:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        return self.payload


def install_fake(payloads):
    calls = []

    def fake_post(url, params=None, data=None, headers=None, timeout=None):
        body = json.loads(data.decode('utf-8'))
        calls.append({'url': url, 'params': dict(params or {}), 'data': data,
                      'body': body, 'headers': dict(headers or {}), 'timeout': timeout})
        value = payloads(calls[-1])
        if isinstance(value, BaseException):
            raise value
        return value if isinstance(value, Response) else Response(value)
    ka.requests.post = fake_post
    return calls


def test_readiness():
    ok(not ka.official_session_ready({}), '无 Cookie 不当作官方会话')
    ok(not ka.official_session_ready({'token': 't', 'userid': '12'}), '只有旧 token/userid 不可冒用新协议')
    ok(not ka.official_session_ready({**COOKIES, 'userid': '0'}), 'userid=0 不当作登录')
    ok(ka.official_session_ready(COOKIES), '完整官方设备会话可读取账号云歌单')


def test_signing_and_playlists():
    rows = [
        {'listid': 1, 'name': '默认收藏', 'count': 0, 'pic': '', 'list_create_userid': 123456789,
         'list_create_username': '隔离测试昵称', 'create_user_pic': '//img.example/avatar.jpg'},
        {'listid': 2, 'name': '我喜欢', 'count': '1562', 'pic': '//img.example/like-{size}.jpg'},
        {'listid': 12, 'name': '不是喜欢歌单', 'count': 25, 'pic': 'https://img.example/a.jpg',
         'list_create_username': '好友'},
        {'listid': 12, 'name': '重复卡片', 'count': 99},
        {'listid': 'bad', 'name': '无效编号', 'count': 1},
    ]
    calls = install_fake(lambda c: {'status': 1, 'error_code': 0, 'data': {'info': rows}})
    ka.clear_cache()
    got = ka.fetch_playlists(COOKIES)
    ok(len(calls) == 1 and calls[0]['url'].endswith('/v7/get_all_list'), '歌单读取走官方 KugouLite 网关')
    call = calls[0]
    params_without_sig = {k: v for k, v in call['params'].items() if k != 'signature'}
    canonical = ''.join(sorted(f'{k}={v}' for k, v in params_without_sig.items()))
    expected = hashlib.md5((ka.KUGOU_LITE_SIGN + canonical + call['data'].decode('utf-8') + ka.KUGOU_LITE_SIGN).encode()).hexdigest()
    ok(call['params']['signature'] == expected, '签名覆盖全部实际参数、原始 JSON 与官方 App 盐')
    ok(call['params']['mid'] == COOKIES['KUGOU_API_MID'] and call['params']['dfid'] == COOKIES['dfid'] and call['params']['appid'] == '3116', '请求带 MID/dfid 与 KugouLite appid')
    ok(call['headers']['Cookie'].count('KUGOU_API_MID=987654321') == 1 and call['headers']['x-router'] == 'cloudlist.service.kugou.com', '设备 Cookie 与路由头正确')
    ok(len(got['created']) == 2 and got['fav'] == [] and len(got['liked']) == 5, '保留两张有效创建歌单，fav 为空，我喜欢为独立对象')
    ok(got['liked']['id'] == 'cloudlist:2' and got['liked']['trackCount'] == 1562, '我喜欢使用云歌单稳定 ID 与真实数量')
    ok(all(x['id'].startswith('cloudlist:') for x in got['created']) and len({x['id'] for x in got['created']}) == 2, '创建/收藏列表 ID 稳定且去重')
    ok(got['profile'] == {'nickname': '隔离测试昵称', 'avatar': 'https://img.example/avatar.jpg'}, '仅以本人云歌单 creator 补显示昵称/头像')
    ok(all('profile' not in x and 'cookies' not in x for x in got['created']), '账号响应不含 Cookie 或原始资料')


def test_empty_playlist_contract():
    install_fake(lambda c: {'status': 1, 'data': {'info': []}})
    got = ka.fetch_playlists(COOKIES)
    ok(got['created'] == [] and got['fav'] == [] and got['liked']['id'] == '' and got['liked']['name'] == '我喜欢',
       '空列表仍返回旧界面要求的 liked 占位对象')


def sample_row(i, page):
    return {'ID': 900000 + i, 'hash': f'{(i + 1):032x}', 'FileHash': '', 'SQFileHash': '', 'HQFileHash': '',
            'name': f'测试歌手 - 示例歌曲{i}.MP3' if i % 2 == 0 else f'测试歌手 - 示例歌曲{i}.flac', 'timelen': 183000 + i,
            'audio_id': 7200000 + i, 'Audioid': 0, 'album_audio_id': 0, 'MixSongID': 0,
            'cover': 'https://img.example/cover-{size}.jpg',
            'singerinfo': [{'name': '测试歌手'}, {'name': '客座歌手'}],
            'albuminfo': {'name': f'专辑{page}'}, 'trans_param': {}}


def test_tracks_paging_and_normalization():
    def payload(call):
        page = call['body']['page']
        count = 300 if page < 3 else 50
        rows = [sample_row((page - 1) * 300 + i, page) for i in range(count)]
        if page == 1:
            rows += [{'ID': 1, 'name': '坏 hash', 'hash': '0' * 32, 'timelen': 1},
                     {'ID': 2, 'name': '缺 hash', 'hash': '', 'FileHash': '', 'timelen': 1}]
        return {'status': 1, 'data': {'count': 650, 'info': rows}}
    calls = install_fake(payload)
    ka.clear_cache()
    got = ka.fetch_tracks(COOKIES, 'cloudlist:2', 0, 30)
    ok(got['total'] == 650 and len(got['tracks']) == 30, '650 首云歌单按页取全，首屏切片30首')
    ok(sorted(c['body']['page'] for c in calls) == [1, 2, 3], '只请求实际存在的3页且并发顺序可恢复')
    ok(all(c['url'].endswith('/v4/get_list_all_file') and c['headers']['x-router'] == 'cloudlist.service.kugou.com' for c in calls), '曲目读取走官方云歌单 v4 网关')
    ok(all(c['body']['pagesize'] == 300 and c['body']['userid'] == COOKIES['userid'] and c['body']['listid'] == '2' for c in calls), '分页参数含 listid/userid/pagesize')
    first = got['tracks'][0]
    play = first.get('play') or {}
    ok({key: value for key, value in first.items() if key != 'play'} == {
        'name': '示例歌曲0', 'singer': '测试歌手/客座歌手', 'album': '专辑1', 'mid': '7200000', 'songId': 7200000,
        'cover': 'https://img.example/cover-300.jpg', 'durationS': 183}, '曲目规整为账号页原字段并去除歌手前缀/补封面/毫秒转秒')
    ok(play == {'source': 'kugou', 'id': f'{1:032x}', 'extra': {
        'hash': f'{1:032x}', 'file_hash': f'{1:032x}', 'audio_id': '7200000', 'album_audio_id': '900000'}},
       '平台曲目附带原生播放引用，不再只能靠歌名跨源重搜')
    ok(all(not x['name'].startswith('测试歌手 - ') and not x['name'].lower().endswith(('.mp3', '.flac')) and x['durationS'] > 0 for x in got['tracks']), '全部曲目去掉歌手前缀与原始文件扩展名，歌名可直接参与跨源匹配')
    n = len(calls)
    again = ka.fetch_tracks(COOKIES, 'cloudlist:2', 30, 30)
    ok(len(calls) == n and len(again['tracks']) == 30 and again['tracks'][0]['songId'] == 7200030, '翻下一页命中内存缓存，不重复抓650首')
    tail = ka.fetch_tracks(COOKIES, 'cloudlist:2', 630, 30)
    ok(len(tail['tracks']) == 20 and tail['total'] == 650, '末页只返回剩余曲目，total 供前端加载更多')


def test_native_quality_hashes():
    row = sample_row(7, 2)
    row['hash'] = '1' * 32
    row['relate_goods'] = [
        {'hash': '2' * 32, 'bitrate': 128, 'privilege': 8},
        {'hash': '3' * 32, 'bitrate': 320, 'privilege': 10},
        {'hash': '4' * 32, 'bitrate': 1560, 'privilege': 10},
    ]
    row['trans_param'] = {'ogg_320_hash': '5' * 32, 'ogg_128_hash': '6' * 32}
    play = ka._normalize_song(row)['play']
    ok(play['id'] == '4' * 32 and play['extra']['hash'] == '4' * 32, '原生播放优先使用最高有效音质 hash')
    ok(play['extra']['sq_hash'] == '4' * 32 and play['extra']['hq_hash'] == '3' * 32
       and play['extra']['file_hash'] == '1' * 32 and play['extra']['ogg_320_hash'] == '5' * 32,
       '保留分档 hash 供官方引擎按当前账号逐档取流')
    ok(play['extra']['audio_id'] == '7200007' and play['extra']['album_audio_id'] == '900007'
       and play['extra'].get('privilege') == '10', '携带官方取流所需的音频 ID 与音质权益提示')
    ok('token' not in str(play).lower() and 'userid' not in str(play).lower(), '原生播放引用不包含登录凭据')


def test_errors_never_leak_auth():
    install_fake(lambda c: RuntimeError('connect failed https://gateway.example/?token=TOP_SECRET_TOKEN&mid=SECRET_MID'))
    ka.clear_cache()
    try:
        ka.fetch_playlists(COOKIES)
        ok(False, '网络异常应抛出受控错误')
    except ka.KugouAccountError as err:
        ok('TOP_SECRET_TOKEN' not in str(err) and 'SECRET_MID' not in str(err) and 'RuntimeError' in str(err), '网络异常只保留类型，不泄露 URL/凭据')
    install_fake(lambda c: {'status': 0, 'error_code': 20010, 'errmsg': 'TOP_SECRET_TOKEN rejected'})
    try:
        ka.fetch_tracks(COOKIES, 'cloudlist:2')
        ok(False, '上游拒绝应抛出受控错误')
    except ka.KugouAccountError as err:
        ok('TOP_SECRET_TOKEN' not in str(err), '上游拒绝正文不回显给界面')
    install_fake(lambda c: Response({}, 500))
    try:
        ka.fetch_playlists(COOKIES)
        ok(False, '非200应抛出受控错误')
    except ka.KugouAccountError as err:
        ok('暂时不可用' in str(err), '服务端错误给出可重试的受控提示')


def test_input_guards():
    for bad in ({**COOKIES, 'token': ''}, {'token': 't', 'userid': '1'}):
        try:
            ka.fetch_tracks(bad, 'cloudlist:2')
            ok(False, '缺少设备授权应拒绝')
        except ka.KugouAccountError:
            ok(True, '缺少官方设备凭据时拒绝读取而不冒用旧协议')
    install_fake(lambda c: {'status': 1, 'data': {}})
    try:
        ka.fetch_tracks(COOKIES, 'old-gcid-123')
        ok(False, '未知歌单 ID 应拒绝')
    except ka.KugouAccountError as err:
        ok('旧式歌单' in str(err), '非云歌单返回可解释的受控提示')


if __name__ == '__main__':
    test_readiness()
    test_signing_and_playlists()
    test_empty_playlist_contract()
    test_tracks_paging_and_normalization()
    test_native_quality_hashes()
    test_errors_never_leak_auth()
    test_input_guards()
    ka.clear_cache()
    print(f'\nALL PASS: {PASS} checks')
