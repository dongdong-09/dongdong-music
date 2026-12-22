# -*- coding: utf-8 -*-
"""酷狗官方引擎登录态（KugouLite）的账号歌单适配。

应用旧版账号页使用网页/旧 Android 参数读取歌单，只认旧扫码票据。v1.5.1 改为
官方引擎签发的会员设备会话后，token/userid 仍有效，但设备号和请求签名属于
另一套 App 协议，旧接口会返回空列表。这里按 music-lib 的同一套 KUGOU_API_MID
+ dfid + 签名协议读取个人云歌单，并把结果转换成应用原有界面的形状。

只在主进程内用已保存的 Cookie 发请求；不日志请求参数、Cookie、原始响应。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
import threading
import time

import requests


KUGOU_LITE_APPID = '3116'
KUGOU_LITE_VERSION = '11440'
KUGOU_LITE_SIGN = 'LnT6xpN3khm36zse0QzvmgTZ3waWdRSA'
_GATEWAY = 'https://gateway.kugou.com'
_UA = 'Android15-1070-11083-46-0-DiscoveryDRADProtocol-wifi'
_PAGE_SIZE = 300
_MAX_TRACKS = 30000
_CACHE_TTL = 300.0
_CACHE = {}
_CACHE_LOCK = threading.Lock()
_MEDIA_SUFFIX = re.compile(r'\.(?:mp3|flac|m4a|aac|ogg|wav|ape|wma|dsf|dff|alac|opus|m4r)\s*$', re.I)
_HASH_RE = re.compile(r'^[0-9a-fA-F]{32}$')


class KugouAccountError(RuntimeError):
    """可由账号界面直接展示的受控错误；不携带上游正文或认证参数。"""


def official_session_ready(cookies):
    """是否持有官方引擎签发的 App 设备会话（不是靠历史 vipType 推断）。"""
    if not isinstance(cookies, dict):
        return False
    return bool(str(cookies.get('token') or '').strip()
                and str(cookies.get('userid') or '').strip() not in ('', '0')
                and str(cookies.get('KUGOU_API_MID') or '').strip())


def clear_cache():
    with _CACHE_LOCK:
        _CACHE.clear()


def _text(value):
    if value is None:
        return ''
    raw = str(value).strip()
    return '' if raw.upper() in ('NULL', 'NONE', 'NAN', 'UNDEFINED') else raw


def _integer(value, default=0):
    try:
        if isinstance(value, bool):
            return default
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return default
        return int(float(value))
    except Exception:
        return default


def _identifier(value):
    """网关 ID 可能是整数、浮点 2.0 或字符串；统一为十进制文本。"""
    if value is None or isinstance(value, bool):
        return ''
    if isinstance(value, int):
        return str(value) if value > 0 else ''
    if isinstance(value, float):
        return str(int(value)) if value > 0 else ''
    text = _text(value)
    if text.isdigit():
        return text if int(text) > 0 else ''
    return ''


def _cookie_header(cookies):
    return '; '.join(f'{k}={v}' for k, v in cookies.items() if k and v not in (None, ''))


def _post_signed(cookies, path, body, extra_params=None, extra_headers=None, timeout=25.0):
    """KugouLite Android 签名 POST。签名原文使用即将发送的 JSON 文本。"""
    data = json.dumps(body, ensure_ascii=False, separators=(',', ':'))
    mid = _text(cookies.get('KUGOU_API_MID'))
    dfid = _text(cookies.get('dfid')) or '-'
    params = {
        'dfid': dfid, 'mid': mid, 'uuid': '-', 'appid': KUGOU_LITE_APPID,
        'clientver': KUGOU_LITE_VERSION, 'clienttime': str(int(time.time())),
        'token': str(cookies.get('token') or ''), 'userid': str(cookies.get('userid') or ''),
    }
    if extra_params:
        params.update({str(k): str(v) for k, v in extra_params.items()})
    canonical = ''.join(sorted(f'{k}={v}' for k, v in params.items()))
    params['signature'] = hashlib.md5(
        (KUGOU_LITE_SIGN + canonical + data + KUGOU_LITE_SIGN).encode('utf-8')).hexdigest()
    headers = {
        'User-Agent': _UA, 'Content-Type': 'application/json',
        'dfid': dfid, 'clienttime': params['clienttime'], 'mid': mid,
        'kg-rc': '1', 'kg-thash': '5d816a0', 'kg-rec': '1',
        'kg-rf': 'B9EDA08A64250DEFFBCADDEE00F8F25F',
        'Cookie': _cookie_header(cookies),
    }
    if extra_headers:
        headers.update(extra_headers)
    try:
        # 异常文本可能包含完整查询串（其中有 token），不要写日志或带给上层。
        response = requests.post(_GATEWAY + path, params=params, data=data.encode('utf-8'),
                                 headers=headers, timeout=timeout)
        if response.status_code != 200:
            raise KugouAccountError('酷狗账号服务暂时不可用，请稍后重试')
        payload = response.json()
    except KugouAccountError:
        raise
    except Exception as err:
        raise KugouAccountError(f'酷狗账号服务响应异常（{type(err).__name__}）') from None
    if not isinstance(payload, dict):
        raise KugouAccountError('酷狗账号服务返回了无法识别的数据')
    status = _integer(payload.get('status'), -1)
    if status not in (0, 1) or _integer(payload.get('error_code'), 0) != 0 or _integer(payload.get('errcode'), 0) != 0:
        # 不展示上游 error 原文，避免服务端在错误时回显任何登录字段。
        raise KugouAccountError('酷狗账号登录态未被接受，请在软件内重新扫码登录')
    return payload


def _clean_cover(value):
    raw = _text(value).replace('{size}', '240')
    if raw.startswith('//'):
        raw = 'https:' + raw
    return raw if raw.lower().startswith(('http://', 'https://')) else ''


def fetch_playlists(cookies, timeout=20.0):
    """读取用户「我喜欢」与收藏/创建云歌单，返回旧账号页的 created/fav/liked。

    另返回 profile（仅昵称/头像）供外层账号卡片显示；会员资格绝不从这里判断。
    """
    if not official_session_ready(cookies):
        raise KugouAccountError('缺少酷狗官方设备会话，请在软件内重新扫码登录')
    uid = _text(cookies.get('userid'))
    body = {'userid': uid, 'token': _text(cookies.get('token')),
            'total_ver': 979, 'type': 2, 'page': 1, 'pagesize': 100}
    payload = _post_signed(cookies, '/v7/get_all_list', body,
                           extra_params={'plat': '1'},
                           extra_headers={'x-router': 'cloudlist.service.kugou.com'}, timeout=timeout)
    data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
    rows = data.get('info') if isinstance(data.get('info'), list) else []
    created, liked, seen = [], None, set()
    profile = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        list_id = _identifier(row.get('listid'))
        name = _text(row.get('name'))
        if not list_id or not name:
            continue
        lid = 'cloudlist:' + list_id
        if lid in seen:
            continue
        seen.add(lid)
        count = max(0, _integer(row.get('count')))
        cover = _clean_cover(row.get('pic'))
        creator = _text(row.get('list_create_username')) or _text(row.get('username'))
        own = _identifier(row.get('list_create_userid')) == uid
        if own and creator and not profile.get('nickname'):
            profile['nickname'] = creator
        if own:
            avatar = _text(row.get('create_user_pic'))
            if avatar.startswith('//'):
                avatar = 'https:' + avatar
            if avatar.lower().startswith(('http://', 'https://')):
                profile['avatar'] = avatar
        one = {'id': lid, 'name': name, 'cover': cover, 'trackCount': count}
        if creator:
            one['creator'] = creator
        if '喜欢' in name and liked is None:
            liked = {'id': lid, 'name': name, 'cover': cover,
                     'trackCount': count, 'dirid': 0}
        else:
            created.append(one)
    if liked is None:
        liked = {'id': '', 'name': '我喜欢', 'cover': '', 'trackCount': 0, 'dirid': 0}
    return {'created': created, 'fav': [], 'liked': liked, 'profile': profile}


def _valid_hash(value):
    raw = _text(value)
    return bool(raw and raw != '0' * 32)


def _native_play(row, trans):
    """把云歌单的原始音质哈希整理成官方引擎可识别的原生播放引用。

    平台音乐里的曲目本来就有酷狗 songid/hash；不能只靠歌名跨平台重搜。
    这里按官方 cloudlist.go 的同类规则，把 128k/320k/无损等 hash 分档，
    让已经验证过会员权益的引擎继续走 quality=auto。
    """
    goods = row.get('relate_goods') if isinstance(row.get('relate_goods'), list) else []
    sq_hash = _hash_only(row.get('SQFileHash'))
    hq_hash = _hash_only(row.get('HQFileHash'))
    file_hash = _hash_only(row.get('FileHash')) or _hash_only(row.get('hash'))
    for good in goods:
        if not isinstance(good, dict):
            continue
        good_hash = _hash_only(good.get('hash'))
        if not good_hash:
            continue
        bitrate = _integer(good.get('bitrate'))
        if bitrate >= 700:
            sq_hash = good_hash
        elif bitrate >= 320:
            hq_hash = good_hash
    raw_hash = _hash_only(row.get('hash'))
    ogg_320 = _hash_only(trans.get('ogg_320_hash'))
    ogg_128 = _hash_only(trans.get('ogg_128_hash'))
    res_hash = _hash_only(row.get('ResFileHash'))
    final_hash = next((value for value in (sq_hash, hq_hash, res_hash, ogg_320,
                                           raw_hash, file_hash, ogg_128) if value), '')
    if not final_hash:
        return None
    audio_id = _identifier(row.get('audio_id') or row.get('Audioid'))
    album_audio_id = _identifier(
        row.get('album_audio_id') or row.get('MixSongID') or row.get('ID') or audio_id)
    album_info = row.get('albuminfo') if isinstance(row.get('albuminfo'), dict) else {}
    album_id = _identifier(row.get('album_id') or row.get('AlbumID') or album_info.get('id'))
    privilege = -1
    for source_value in [row.get('privilege')] + [g.get('privilege') for g in goods if isinstance(g, dict)]:
        if source_value is None:
            continue
        privilege = max(privilege, _integer(source_value))
    extra = {
        'hash': final_hash, 'ogg_320_hash': ogg_320, 'ogg_128_hash': ogg_128,
        'sq_hash': sq_hash, 'file_hash': file_hash, 'res_hash': res_hash,
        'mv_hash': _hash_only(row.get('mvhash')), 'hq_hash': hq_hash,
        'audio_id': audio_id, 'album_audio_id': album_audio_id, 'album_id': album_id,
    }
    if privilege >= 0:
        extra['privilege'] = str(privilege)
    return {'source': 'kugou', 'id': final_hash,
            'extra': {key: value for key, value in extra.items() if value}}


def _hash_only(value):
    raw = _text(value)
    return raw.lower() if _HASH_RE.fullmatch(raw) and raw != '0' * 32 else ''


def _normalize_song(row):
    """从云歌单条目提取与旧账号页一致的曲目字段；不保存或暴露完整上游对象。"""
    if not isinstance(row, dict):
        return None
    trans = row.get('trans_param') if isinstance(row.get('trans_param'), dict) else {}
    # 与官方 cloudlist.go 的候选顺序一致：只把带有效文件 hash 的条目当作可取歌曲。
    candidates = (row.get('SQFileHash'), row.get('HQFileHash'), row.get('ResFileHash'),
                  trans.get('ogg_320_hash'), row.get('hash'), row.get('FileHash'),
                  trans.get('ogg_128_hash'))
    if not any(_valid_hash(value) for value in candidates):
        return None
    raw_name = _text(row.get('name')) or _text(row.get('filename'))
    if not raw_name:
        return None
    parts = raw_name.split(' - ', 1)
    title = parts[1].strip() if len(parts) == 2 and parts[1].strip() else raw_name
    # 云歌单原始 name 常带实际文件名后缀（如 ".mp3"）。那是存储文件名，不是歌名；
    # 必须去掉，否则界面不干净，平台音乐重新找源时也无法与搜索结果同名匹配。
    title = _MEDIA_SUFFIX.sub('', title).strip() or title
    singers = []
    singer_info = row.get('singerinfo')
    if isinstance(singer_info, list):
        for artist in singer_info:
            if isinstance(artist, dict) and _text(artist.get('name')):
                singers.append(_text(artist.get('name')))
    singer = '/'.join(singers)
    if not singer and len(parts) == 2:
        singer = parts[0].strip()
    album_info = row.get('albuminfo') if isinstance(row.get('albuminfo'), dict) else {}
    album = _text(album_info.get('name'))
    sid = 0
    for key in ('audio_id', 'Audioid', 'album_audio_id', 'MixSongID', 'ID'):
        sid = _integer(row.get(key))
        if sid > 0:
            break
    duration = _integer(row.get('timelen'))
    if duration > 1000:
        duration //= 1000
    cover = _text(row.get('cover')) or _text(trans.get('union_cover'))
    if cover.startswith('//'):
        cover = 'https:' + cover
    cover = cover.replace('{size}', '300')
    track = {'name': title, 'singer': singer, 'album': album, 'mid': str(sid or ''),
             'songId': sid, 'cover': cover, 'durationS': duration}
    native_play = _native_play(row, trans)
    if native_play:
        track['play'] = native_play
    return track


def _cache_keys(cookies, list_id):
    auth = _text(cookies.get('token')) + '\n' + _text(cookies.get('userid')) + '\n' + _text(cookies.get('KUGOU_API_MID'))
    return hashlib.sha256((auth + '\n' + list_id).encode('utf-8')).hexdigest()


def _fetch_tracks(cookies, list_id, timeout):
    uid = _text(cookies.get('userid'))
    def page(number):
        body = {'listid': list_id, 'userid': uid, 'area_code': 1, 'show_relate_goods': 1,
                'pagesize': _PAGE_SIZE, 'allplatform': 1, 'show_cover': 1, 'type': 0,
                'token': _text(cookies.get('token')), 'page': number}
        payload = _post_signed(cookies, '/v4/get_list_all_file', body,
                               extra_headers={'x-router': 'cloudlist.service.kugou.com'}, timeout=timeout)
        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        info = data.get('info') if isinstance(data.get('info'), list) else []
        total = max(0, _integer(data.get('count')))
        return info, total
    first, total = page(1)
    if not first or total <= 0:
        return []
    total = min(total, _MAX_TRACKS)
    pages = (total + _PAGE_SIZE - 1) // _PAGE_SIZE
    # 官方服务对 pagesize=300 每页最多返回 300。第一页已确认总数；其余页有界并行。
    if len(first) < _PAGE_SIZE and total > len(first):
        # 异常/限流可能只回 50；仍按实际条数推进，避免把半页误当整页。
        collected = list(first)
        next_page = 2
        while len(collected) < total and next_page <= 100:
            batch, _ = page(next_page)
            if not batch:
                break
            collected.extend(batch)
            next_page += 1
        rows = collected
    else:
        rows = list(first)
        if pages > 1:
            with ThreadPoolExecutor(max_workers=min(4, pages - 1)) as pool:
                futures = [(n, pool.submit(page, n)) for n in range(2, pages + 1)]
                for n, fut in futures:
                    try:
                        batch, _ = fut.result(timeout=timeout)
                    except Exception:
                        raise KugouAccountError('读取酷狗歌单曲目时网络中断，请稍后重试') from None
                    rows.extend(batch)
    tracks, seen = [], set()
    for row in rows:
        track = _normalize_song(row)
        if not track:
            continue
        # 同一首歌可能因多版本 hash 重复出现在云端；按界面身份去重，保留云端顺序。
        identity = (track['name'], track['singer'], track['songId'])
        if identity in seen:
            continue
        seen.add(identity)
        tracks.append(track)
    return tracks


def fetch_tracks(cookies, list_id, offset=0, limit=30, timeout=25.0):
    """读取整张云歌单并按 app 的 offset/limit 切片；重复翻页不重复请求上游。"""
    if not official_session_ready(cookies):
        raise KugouAccountError('缺少酷狗官方设备会话，请在软件内重新扫码登录')
    raw_id = _text(list_id)
    if not raw_id.startswith('cloudlist:'):
        raise KugouAccountError('这张旧式歌单暂不支持新版酷狗账号读取，请使用扫码登录后同步的云歌单')
    cloud_id = _identifier(raw_id.split(':', 1)[1])
    if not cloud_id:
        raise KugouAccountError('歌单编号无效')
    offset = max(0, _integer(offset))
    limit = max(1, min(100, _integer(limit, 30) or 30))
    key = _cache_keys(cookies, cloud_id)
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            tracks = hit[1]
        else:
            tracks = None
    if tracks is None:
        tracks = _fetch_tracks(cookies, cloud_id, timeout)
        with _CACHE_LOCK:
            cutoff = time.monotonic() - _CACHE_TTL
            for old in [k for k, v in _CACHE.items() if v[0] < cutoff]:
                _CACHE.pop(old, None)
            # 同时只保留最近少量歌单，避免多个大歌单长期占用内存。
            while len(_CACHE) >= 8:
                _CACHE.pop(next(iter(_CACHE)))
            _CACHE[key] = (time.monotonic(), tracks)
    return {'tracks': list(tracks[offset:offset + limit]), 'total': len(tracks)}
