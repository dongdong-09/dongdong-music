# -*- coding: utf-8 -*-
'''
MusicDL 现代界面后端 (本地 HTTP 服务)
    - 搜索: 多音源并发, 结果逐个返回
    - 试听: 代理转发音频流 (带平台 headers/cookies, 支持 Range 拖动进度)
    - 下载: 后台任务 + 实时进度 (按落盘文件大小计算)
    - 本地库: 扫描下载目录, mutagen 读标签/时长/封面
    - 窗口: 优先用 Chromium/Google Chrome 的 --app 模式打开无地址栏窗口（Edge 仅回退）, 也可以在任意浏览器里访问

依赖: musicdl (pip) + mutagen (随 musicdl 安装) + requests, 均为本机已有。
'''
from __future__ import annotations

import io
import os
import re
import sys
import atexit
import json
import copy
import time
import socket
import shutil
import ctypes
import hashlib
import random
import threading
import subprocess
import traceback
import webbrowser
import mimetypes
from contextlib import suppress
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse, parse_qs, unquote, quote
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import desktop_lyrics as _desktop_lyrics
import window_guard
import online_go as _online_go
import performance_probe
import kugou_account as _kugou_account
import qq_playback as _qq_playback
import qq_web_login as _qq_web_login

def _dir_writable(path):
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, '.w_test')
        with open(probe, 'w', encoding='utf-8') as fp:
            fp.write('1')
        os.remove(probe)
        return True
    except Exception:
        return False


FROZEN = bool(getattr(sys, 'frozen', False))

def _plain_local_path(path):
    r"""去掉 Windows 扩展长度前缀。Rust canonicalize 返回 \\?\D:\...，直接作为 __file__
    传入时 musicdl 的路径清理会把工作目录截成 \\?\D:/，导致所有音源客户端无法初始化。"""
    if os.name == 'nt':
        if path.startswith('\\\\?\\UNC\\'):
            return '\\\\' + path[8:]
        if path.startswith('\\\\?\\') and len(path) > 6:
            return path[4:]
    return path


if FROZEN:
    # 打包成 exe: __file__ 指向临时解包目录, 可写数据(日志/歌单/下载)要挨着 exe 放;
    # exe 被放在只读位置(比如压缩包里直接双击)时退到 %LOCALAPPDATA%
    APP_DIR = _plain_local_path(os.path.dirname(os.path.abspath(sys.executable)))
    if not _dir_writable(APP_DIR):
        APP_DIR = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), '冬冬音乐')
        os.makedirs(APP_DIR, exist_ok=True)
else:
    APP_DIR = _plain_local_path(os.path.dirname(os.path.abspath(__file__)))
BUNDLE_DIR = getattr(sys, '_MEIPASS', APP_DIR)     # exe 版打进包里的静态资源
WEB_DIR = os.path.join(APP_DIR, 'web')
if not os.path.isdir(WEB_DIR):
    WEB_DIR = os.path.join(BUNDLE_DIR, 'web')
ICON_PATH = os.path.join(APP_DIR, 'icon.ico')
if not os.path.exists(ICON_PATH):
    ICON_PATH = os.path.join(BUNDLE_DIR, 'icon.ico')
RUNTIME_DIR = os.path.join(APP_DIR, 'runtime')
# 新版窗口外壳使用独立的 Chromium profile。不复用 Edge 的 webprofile，避免旧进程
# 的缓存锁和浏览器升级迁移影响启动；旧目录只作为可清理的历史缓存保留。
CHROMIUM_PROFILE_DIR = os.path.join(RUNTIME_DIR, 'chromium-profile')
LEGACY_EDGE_PROFILE_DIR = os.path.join(RUNTIME_DIR, 'webprofile')
# 只保存启动器的诊断信息（不含任何账号或配置）；随 /api/tray 只读返回。
BROWSER_INFO = {'path': '', 'family': '', 'version': ''}
CONFIG_PATH = os.path.join(APP_DIR, 'config.json')
if not FROZEN:
    # 仅开发/自动测试使用：让测试数据、日志、账号态完全落进临时目录。
    _rt_override = os.environ.get('DD_MUSIC_RUNTIME_DIR', '').strip()
    if _rt_override:
        RUNTIME_DIR = os.path.abspath(_rt_override)
    _cfg_override = os.environ.get('DD_MUSIC_CONFIG_PATH', '').strip()
    if _cfg_override:
        CONFIG_PATH = os.path.abspath(_cfg_override)
DEFAULT_DOWNLOAD_DIR = os.path.join(APP_DIR, '下载')
SEARCH_CACHE_DIR = os.path.join(APP_DIR, 'cache', 'search')
LOG_PATH = os.path.join(RUNTIME_DIR, 'app.log')


def resolve_save_dir(raw):
    """下载目录: 支持相对路径(跟着程序目录走), 写死了别人机器上没有的路径就回退到 程序目录\\下载"""
    p = str(raw or '').strip() or '下载'
    if not os.path.isabs(p):
        return os.path.join(APP_DIR, p)
    # 绝对路径: 目录在、或者它的父目录在(还没建)就认; 否则说明这份配置是从别的机器搬过来的
    if os.path.isdir(p) or os.path.isdir(os.path.dirname(p)):
        return p
    log(f'config.json 里的下载目录在本机不存在({p}), 改用 {DEFAULT_DOWNLOAD_DIR}')
    return DEFAULT_DOWNLOAD_DIR

HOST = '127.0.0.1'
PORT = 8765
IDLE_SHUTDOWN_SECONDS = 1800

os.makedirs(RUNTIME_DIR, exist_ok=True)
os.makedirs(DEFAULT_DOWNLOAD_DIR, exist_ok=True)
DESKTOP_LYRICS = _desktop_lyrics.Manager(RUNTIME_DIR)


# ---------------------------------------------------------------- 日志 / 输出
class _Log:
    MAX = 2 * 1024 * 1024          # 超过 2MB 轮转一次, 只留一份 .1

    def __init__(self, path):
        self.path = path
        self._n = 0
        self._rotate(init=True)
        self.fp = open(path, 'a', encoding='utf-8', buffering=1)

    def _rotate(self, init=False):
        try:
            if os.path.exists(self.path) and os.path.getsize(self.path) > self.MAX:
                os.replace(self.path, self.path + '.1')      # 覆盖上一份, 磁盘占用封顶 ~4MB
        except Exception:
            pass

    def write(self, text):
        data = text if isinstance(text, str) else str(text)
        try:
            self.fp.write(data)
        except Exception:
            pass
        self._n += 1
        if self._n % 200 == 0:                                # 每 200 行看一次文件大小
            try:
                if self.fp.tell() > self.MAX:
                    self.fp.close()
                    self._rotate()
                    self.fp = open(self.path, 'a', encoding='utf-8', buffering=1)
            except Exception:
                pass
        return len(data or '')

    def flush(self):
        try:
            self.fp.flush()
        except Exception:
            pass

    def truncate(self):
        '''清空日志文件(自己的句柄开着, 只能截断不能删/换名)'''
        try:
            self.fp.flush()
            self.fp.close()
            with open(self.path, 'w', encoding='utf-8'):
                pass
            self.fp = open(self.path, 'a', encoding='utf-8', buffering=1)
            self._n = 0
            return True
        except Exception:
            try:
                self.fp = open(self.path, 'a', encoding='utf-8', buffering=1)
            except Exception:
                pass
            return False

    def isatty(self):
        return False


LOG = _Log(LOG_PATH)
if sys.stdout is None:
    sys.stdout = LOG
if sys.stderr is None:
    sys.stderr = LOG


def log(*args):
    line = ' '.join(str(a) for a in args)
    LOG.write(f'[{time.strftime("%H:%M:%S")}] {line}\n')


# ---------------------------------------------------------------- 图片代理
IMG_MAX = 640                        # 列表/播放条/全屏封面都够用的最长边
IMG_CACHE_BYTES = 48 * 1024 * 1024   # 图片内存缓存预算, 超了按插入顺序淘汰


def _shrink_image(data, ctype):
    '''封面缩到 640px 再发(动辄 3MB 的原图 → 几十 KB), 列表滚动和内存都省;
    没装 Pillow / 缩不动 / 本来就是小图, 就原样返回, 不影响功能'''
    try:
        import io as _io
        from PIL import Image
        im = Image.open(_io.BytesIO(data))
        if max(im.size) <= IMG_MAX:
            return data, ctype
        im.thumbnail((IMG_MAX, IMG_MAX), Image.LANCZOS)
        buf = _io.BytesIO()
        if im.mode in ('RGBA', 'LA', 'P'):
            im.convert('RGBA').save(buf, 'PNG', optimize=True)
            return buf.getvalue(), 'image/png'
        im.convert('RGB').save(buf, 'JPEG', quality=84, optimize=True, progressive=True)
        return buf.getvalue(), 'image/jpeg'
    except Exception:
        return data, ctype


def _img_put(key, data, ctype):
    with ST.lock:
        old = ST.img_cache.pop(key, None)
        if old:
            ST.img_bytes -= old[2]
        ST.img_cache[key] = (data, ctype, len(data))
        ST.img_bytes += len(data)
        while ST.img_bytes > IMG_CACHE_BYTES and len(ST.img_cache) > 1:
            k0 = next(iter(ST.img_cache))
            ST.img_bytes -= ST.img_cache.pop(k0)[2]


# 封面落盘缓存: 内存缓存一重启就没了, 落到 runtime/imgcache 后下次开列表直接读盘
IMG_DISK_DIR = os.path.join(RUNTIME_DIR, 'imgcache')
IMG_DISK_MAX = 120 * 1024 * 1024     # 目录上限 120MB, 超了按最旧的删
_disk_state = {'scanned': False, 'bytes': 0}


def _img_ext(ctype):
    c = (ctype or '').lower()
    if 'png' in c:
        return '.png'
    if 'webp' in c:
        return '.webp'
    if 'gif' in c:
        return '.gif'
    return '.jpg'


def _img_path(key):
    h = hashlib.sha1(key.encode('utf-8', 'ignore')).hexdigest()
    return os.path.join(IMG_DISK_DIR, h[:2], h[2:])


def _disk_get(key):
    p = _img_path(key)
    try:
        st = os.stat(p)
        ctype = 'image/png' if p.endswith('.png') else 'image/webp' if p.endswith('.webp') else 'image/jpeg'
        with open(p, 'rb') as f:
            return f.read(), ctype
    except Exception:
        for ext in ('.jpg', '.png', '.webp', '.gif'):
            try:
                with open(p + ext, 'rb') as f:
                    data = f.read()
                ctype = {'.png': 'image/png', '.webp': 'image/webp', '.gif': 'image/gif'}.get(ext, 'image/jpeg')
                return data, ctype
            except Exception:
                continue
    return None


def _disk_put(key, data, ctype):
    try:
        os.makedirs(IMG_DISK_DIR, exist_ok=True)
        p = _img_path(key) + _img_ext(ctype)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as f:
            f.write(data)
        _disk_state['bytes'] += len(data)
        _prune_img_disk()
    except Exception:
        pass


def _prune_img_disk():
    '''超过上限就按 mtime 从最旧的删起(每 64 次写入才扫一次目录, 不拖慢请求)'''
    _disk_state['scanned'] = True
    _prune_img_disk.n += 1
    if _prune_img_disk.n % 64:
        return
    try:
        files = []
        total = 0
        for root, _dirs, names in os.walk(IMG_DISK_DIR):
            for n in names:
                fp = os.path.join(root, n)
                try:
                    st = os.stat(fp)
                except Exception:
                    continue
                files.append((st.st_mtime, st.st_size, fp))
                total += st.st_size
        _disk_state['bytes'] = total
        if total <= IMG_DISK_MAX:
            return
        files.sort()
        for _mt, size, fp in files:
            if total <= IMG_DISK_MAX * 0.8:
                break
            with suppress(Exception):
                os.remove(fp)
                total -= size
        _disk_state['bytes'] = total
    except Exception:
        pass


_prune_img_disk.n = 0


def img_cached(key, fetch):
    '''统一取图: 内存 → 磁盘 → 网络(顺带写回内存和磁盘)'''
    with ST.lock:
        hit = ST.img_cache.get(key)
    if hit:
        return hit[0], hit[1]
    disk = _disk_get(key)
    if disk:
        _img_put(key, disk[0], disk[1])
        return disk
    got = fetch()
    if not got:
        return None
    data, ctype = got
    _img_put(key, data, ctype)
    _disk_put(key, data, ctype)
    return data, ctype


# ---------------------------------------------------------------- 音乐库依赖
LOSSLESS_EXTS = {'flac', 'wav', 'alac', 'ape', 'wv', 'tta', 'dsf', 'dff'}
AUDIO_EXTS = {'.mp3', '.flac', '.wav', '.m4a', '.aac', '.ogg', '.oga', '.opus', '.wma', '.ape', '.wv', '.tta', '.dsf', '.dff', '.mp4', '.webm'}
MIME_BY_EXT = {'mp3': 'audio/mpeg', 'flac': 'audio/flac', 'wav': 'audio/wav', 'm4a': 'audio/mp4', 'aac': 'audio/aac',
               'ogg': 'audio/ogg', 'oga': 'audio/ogg', 'opus': 'audio/opus', 'wma': 'audio/x-ms-wma', 'ape': 'audio/x-ape',
               'wv': 'audio/x-wavpack', 'tta': 'audio/x-tta', 'dsf': 'audio/dsf', 'dff': 'audio/dff', 'mp4': 'audio/mp4', 'webm': 'audio/webm'}

SOURCE_LABELS = {
    'NeteaseMusicClient': '网易云音乐', 'QQMusicClient': 'QQ音乐', 'KugouMusicClient': '酷狗音乐',
    'KuwoMusicClient': '酷我音乐', 'MiguMusicClient': '咪咕音乐', 'QianqianMusicClient': '千千音乐',
    'BilibiliMusicClient': 'B站音频', 'SodaMusicClient': '汽水音乐', 'MyFreeMP3MusicClient': 'MyFreeMP3',
    'FiveSingMusicClient': '5sing', 'JooxMusicClient': 'JOOX',
    'GequbaoMusicClient': '歌曲宝', 'YinyuedaoMusicClient': '音乐岛', 'BuguyyMusicClient': '布谷音乐',
    'GDStudioMusicClient': 'GD音乐台', 'JBSouMusicClient': '煎饼搜', 'TuneHubMusicClient': 'TuneHub',
    'XiaoBaiMusicClient': '小白音乐', 'MP3JuiceMusicClient': 'MP3Juice', 'MituMusicClient': '米兔音乐',
    'FiveSongMusicClient': '五曲', 'MGMGMP3MusicClient': 'MGMP3', 'LeedodoMusicClient': 'Leedodo',
    'XimalayaMusicClient': '喜马拉雅', 'LizhiMusicClient': '荔枝FM', 'QingtingMusicClient': '蜻蜓FM',
    'LRTSMusicClient': '懒人听书', 'ITunesMusicClient': '苹果播客', 'AppleMusicClient': 'Apple Music',
    'SpotifyMusicClient': 'Spotify', 'YouTubeMusicClient': 'YouTube Music', 'SoundCloudMusicClient': 'SoundCloud',
    'DeezerMusicClient': 'Deezer', 'QobuzMusicClient': 'Qobuz', 'TIDALMusicClient': 'TIDAL',
    'JamendoMusicClient': 'Jamendo', 'AudiusMusicClient': 'Audius', 'CCMixterMusicClient': 'ccMixter',
}
COMMON_SOURCES = ['NeteaseMusicClient', 'QQMusicClient', 'KugouMusicClient', 'KuwoMusicClient', 'MiguMusicClient', 'QianqianMusicClient']
AGGREGATE_SOURCES = ['GDStudioMusicClient', 'JBSouMusicClient', 'TuneHubMusicClient', 'XiaoBaiMusicClient', 'MyFreeMP3MusicClient', 'MP3JuiceMusicClient', 'MituMusicClient', 'FiveSongMusicClient']
RADIO_SOURCES = ['XimalayaMusicClient', 'LizhiMusicClient', 'QingtingMusicClient', 'LRTSMusicClient', 'ITunesMusicClient']
GLOBAL_SOURCES = ['AppleMusicClient', 'SpotifyMusicClient', 'YouTubeMusicClient', 'SoundCloudMusicClient', 'DeezerMusicClient', 'QobuzMusicClient', 'TIDALMusicClient']

# 推荐页: 主题卡片 (每个主题 = 3 条关键词, 分给不同音源并发搜)
RECO_TOPICS = [
    {'id': 'hot-cn', 'title': '华语热歌', 'sub': '平台热播 · 打开就响', 'emoji': '🔥', 'hue': 268,
     'pl': '华语热歌', 'kws': ['热门华语歌曲', '抖音热歌', '华语流行 热歌']},
    {'id': 'new-song', 'title': '新歌首发', 'sub': '最近上新', 'emoji': '✨', 'hue': 296,
     'pl': '新歌 首发', 'kws': ['新歌榜', '新歌首发', '最新歌曲']},
    {'id': 'guofeng', 'title': '古风国风', 'sub': '戏腔与国乐', 'emoji': '🏮', 'hue': 8,
     'pl': '古风', 'kws': ['古风歌曲', '国风 戏腔', '古风 女声']},
    {'id': 'cantonese', 'title': '粤语经典', 'sub': '黄金年代', 'emoji': '🌙', 'hue': 232,
     'pl': '粤语经典', 'kws': ['粤语经典老歌', '粤语 经典金曲', '香港 经典歌曲']},
    {'id': 'rock', 'title': '摇滚现场', 'sub': '失真与鼓点', 'emoji': '🎸', 'hue': 340,
     'pl': '摇滚', 'kws': ['摇滚经典', '华语摇滚', '摇滚 现场版']},
    {'id': 'folk', 'title': '民谣慢歌', 'sub': '木吉他与故事', 'emoji': '🪕', 'hue': 34,
     'pl': '民谣', 'kws': ['民谣歌曲', '民谣 吉他', '城市民谣']},
    {'id': 'rap', 'title': '说唱嘻哈', 'sub': 'Flow 与押韵', 'emoji': '🎤', 'hue': 282,
     'pl': '说唱', 'kws': ['说唱歌曲', '华语说唱', '嘻哈 热门']},
    {'id': 'elec', 'title': '电子律动', 'sub': '合成器与低频', 'emoji': '🎛️', 'hue': 190,
     'pl': '电子音乐', 'kws': ['电子音乐', 'EDM 热门', '电音 舞曲']},
    {'id': 'jazz', 'title': '爵士小酌', 'sub': '慵懒深夜', 'emoji': '🍷', 'hue': 18,
     'pl': '爵士', 'kws': ['爵士乐 经典', '爵士 女声', 'Jazz 轻音乐']},
    {'id': 'piano', 'title': '钢琴纯音', 'sub': '专注与陪伴', 'emoji': '🎹', 'hue': 206,
     'pl': '钢琴 纯音乐', 'kws': ['钢琴曲 轻音乐', '钢琴 纯音乐', '治愈 钢琴曲']},
    {'id': 'anime', 'title': '动漫游戏', 'sub': 'OP / BGM', 'emoji': '🎮', 'hue': 318,
     'pl': '动漫 OP', 'kws': ['动漫 OP', '游戏 BGM', 'ACG 热门']},
    {'id': 'global', 'title': '欧美精选', 'sub': 'Billboard 风', 'emoji': '🌍', 'hue': 158,
     'pl': '欧美流行', 'kws': ['欧美 热门歌曲', 'billboard 热歌', '英文 流行歌曲']},
]

# 推荐页: 官方榜单
RECO_CHARTS = [
    {'id': 'nc-19723756', 'title': '飙升榜', 'sub': '网易云 · 实时', 'emoji': '📈',
     'source': 'NeteaseMusicClient', 'url': 'https://music.163.com/#/playlist?id=19723756'},
    {'id': 'nc-3778678', 'title': '热歌榜', 'sub': '网易云 · 每日', 'emoji': '🔥',
     'source': 'NeteaseMusicClient', 'url': 'https://music.163.com/#/playlist?id=3778678'},
    {'id': 'nc-3779629', 'title': '新歌榜', 'sub': '网易云 · 每日', 'emoji': '🆕',
     'source': 'NeteaseMusicClient', 'url': 'https://music.163.com/#/playlist?id=3779629'},
    {'id': 'nc-2884035', 'title': '原创榜', 'sub': '网易云 · 每周', 'emoji': '🎼',
     'source': 'NeteaseMusicClient', 'url': 'https://music.163.com/#/playlist?id=2884035'},
    {'id': 'qq-26', 'title': '热歌榜', 'sub': 'QQ音乐', 'emoji': '🎧',
     'source': 'QQMusicClient', 'url': 'https://y.qq.com/n/ryqq/playlist/26'},
    {'id': 'kw-tv', 'title': '影视金曲', 'sub': '酷我 · 歌单', 'emoji': '🎬',
     'source': 'KuwoMusicClient', 'url': 'https://www.kuwo.cn/playlist_detail/2793456985'},
]

# 榜单/歌单逐首解析下载地址，先收前 N 首
PLAYLIST_LIMIT = 50
TOPIC_LIMIT = 100        # 主题频道: 整张歌单, 一次摆出来

# ---------------------------------------------------------------- 应用信息
APP_NAME = '冬冬音乐'
APP_VERSION = '1.5.3'
APP_AUTHOR = '大冬冬红色帝国'
APP_BUILD = '2026-12-21'
APP_UPSTREAM = 'https://github.com/guohuiyuan/go-music-dl'
APP_LICENSES = [
    {'name': 'go-music-dl / music-lib', 'version': 'v1.1.11', 'license': 'AGPL-3.0',
     'url': 'https://github.com/guohuiyuan/go-music-dl',
     'note': '当前默认在线引擎：官方 Windows amd64 可执行文件以本机 sidecar 运行，提供平台搜索、受控解析、取流和歌词；本项目只通过它的公开 HTTP 接口调用，未修改上游二进制（许可证与版本记录见 build/go）'},
    {'name': 'liquidGL', 'version': '3.0.0', 'license': 'MIT', 'url': 'https://github.com/naughtyduk/liquidGL',
     'note': '界面玻璃材质的渲染引擎：WebGPU/WebGL 真折射 + 斜面高光 + 砂面颗粒，不支持时自动降级成 CSS backdrop-filter（未做任何修改，见 web/vendor/liquidGL.LICENSE.txt）'},
    {'name': 'Haze', 'version': '0.3.0', 'license': 'MIT', 'url': 'https://github.com/spectrvm1337/Haze-blur',
     'note': '桌面歌词的实时模糊与染色 FFI 构建（未修改上游源码，见 vendor/haze/LICENSE）'},
    {'name': 'musicdl', 'version': '2.14.2', 'license': 'PolyForm Noncommercial 1.0.0',
     'url': 'https://github.com/CharlesPikachu/musicdl',
     'note': '旧版在线引擎，仅作兼容回滚保留；默认 go 模式不导入、不调用（仅限非商业用途）'},
    {'name': 'Python', 'version': '3.15.2', 'license': 'PSF License 2.0',
     'url': 'https://www.python.org/', 'note': '运行时（后台服务就靠它）'},
    {'name': 'requests', 'version': '', 'license': 'Apache-2.0',
     'url': 'https://github.com/psf/requests', 'note': 'HTTP 请求与封面/音频代理'},
    {'name': 'mutagen', 'version': '', 'license': 'GPL-2.0-or-later',
     'url': 'https://github.com/quodlibet/mutagen', 'note': '读取本地音乐标签、内嵌封面与歌词'},
    {'name': 'rich / F2 / tqdm', 'version': '', 'license': 'MIT',
     'url': 'https://github.com/Textualize/rich', 'note': 'musicdl 的终端进度与下载依赖'},
    {'name': 'Chromium 窗口（Google Chrome / Chromium）', 'version': '', 'license': 'BSD-3-Clause 等 Chromium 开源许可；Google Chrome 构建另含其使用条款',
     'url': 'https://www.chromium.org/',
     'note': '默认窗口外壳：优先使用本机 Chromium / Google Chrome 的 --app 模式渲染本地页面；不属于本项目代码'},
    {'name': 'Microsoft Edge', 'version': '', 'license': 'Microsoft 软件许可条款',
     'url': 'https://www.microsoft.com/edge',
     'note': '仅作兼容回退：本机没有可用的 Chromium / Google Chrome 时，才用 Edge --app 保持播放器可用'},
]


def load_config():
    cfg = {
        'save_dir': DEFAULT_DOWNLOAD_DIR,
        'music_sources': list(COMMON_SOURCES),
        'search_size_per_source': 5,
        'source_subfolder': False,
        'download_concurrency': 3,
        'clients_cfg': {},
        'requests_overrides': {},
        'clients_threadings': {},
        # 在线搜索/解析后端：go = go-music-dl sidecar（默认）；legacy_musicdl = 旧引擎回滚。
        'online_engine': 'go',
        'go_resolve_concurrency': 2,      # 全局同时解析的曲目数，建议 1-3
        'go_auto_fallback': True,         # 指定源失败/只给短试听时，至多再查一个完整替补源
        'vip_source_priority': True,      # 本应用已登录账号实测有会员权益时，优先用该平台的认证 VIP 音源
        # 音源搜到、但拿不到可用直链的歌: 保留成"明确不可用"的真实行(只带元数据, 不伪造地址)。
        # 关掉(false)就回到旧行为: 只有拿到直链的歌才出现在结果里
        'search_keep_unplayable': True,
        'suspend_to_tray': True,          # 关窗后进程继续挂在任务栏托盘里, 不自动退出
        'frameless': True,                # 去掉 Chromium 原生标题栏, 顶栏并进软件自己画
        'update_check': True,             # 启动后自动看一眼 GitHub 有没有新版本
        'appearance': {                   # 外观自定义, 前端读/写这一块
            'accent': 265,                # 主题色色相 0-360
            'glass': 100,                 # 玻璃透明度 0-100
            'wave': True,                 # 律动光斑
            'motion': True,               # 界面动效
            'bg_kind': 'none',            # none / image / wallpaper
            'bg_image': '',               # 自定义背景图
            'bg_dim': 45,                 # 背景压暗 0-90
            'bg_blur': 0,                 # 背景模糊 0-40
            'bg_fit': 'cover',            # cover / contain / tile
            'we_mode': 'current',         # current / recent / pick
            'we_pick': '',                # 手动挑的那张壁纸文件
            'viz_on': True,               # 音乐律动条: 单独一层, 任何背景模式下都能显示
            'viz_color': 'theme',         # theme(跟主题色) / wall(跟壁纸取色) / custom(自己调)
            'viz_c1': '#ff5c8a',          # 自己调时的左端色
            'viz_c2': '#8b5cf6',          # 自己调时的右端色
            'viz_h': 16,                  # 律动条高度 px
            'viz_gain': 120,              # 灵敏度 40-260
            'viz_alpha': 85,              # 不透明度 15-100
            'low_perf': 'auto',           # 低性能模式: auto(核显/其他应用全屏时自动) / on / off
        },
    }
    bom = False
    try:
        raw = open(CONFIG_PATH, 'rb').read()
        bom = raw[:3] == b'\xef\xbb\xbf'          # 记事本/PowerShell 存的 UTF-8 会带 BOM, json 解析不了
        data = json.loads(raw.decode('utf-8-sig'))
        if isinstance(data, dict):
            for k, v in data.items():
                if k in ('clients_cfg', 'requests_overrides', 'clients_threadings') and isinstance(v, dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
    except FileNotFoundError:
        save_config(cfg)
    except Exception as err:
        log('config load failed:', err)
    if not cfg.get('save_dir'):
        cfg['save_dir'] = DEFAULT_DOWNLOAD_DIR
    cfg['save_dir'] = resolve_save_dir(cfg.get('save_dir'))
    if bom:
        save_config(cfg)
        log('config.json 带 BOM, 已按 utf-8-sig 读出来并重写成干净版本')
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, 'w', encoding='utf-8') as fp:
            json.dump(cfg, fp, ensure_ascii=False, indent=2)
    except Exception as err:
        log('config save failed:', err)


CONFIG = load_config()
STATE_PATH = os.path.join(RUNTIME_DIR, 'state.json')


# ---------------------------------------------------------------- 口味历史
def _load_state():
    try:
        with open(STATE_PATH, 'r', encoding='utf-8-sig') as fp:
            data = json.load(fp)
        if isinstance(data, dict):
            return {'keywords': list(data.get('keywords') or [])[:60],
                    'artists': dict(data.get('artists') or {}),
                    'played': list(data.get('played') or [])[:200],
                    'topic_playlists': dict(data.get('topic_playlists') or {})}
    except Exception:
        pass
    return {'keywords': [], 'artists': {}, 'played': [], 'topic_playlists': {}}


_state_dirty = [0.0]


def save_state(force=False):
    now = time.time()
    if not force and now - _state_dirty[0] < 5:
        return
    _state_dirty[0] = now
    try:
        with ST.lock:
            snap = json.loads(json.dumps(ST.history))
        snap['artists'] = {k: v for k, v in sorted(snap['artists'].items(), key=lambda kv: -kv[1])[:80]}
        tmp = STATE_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fp:
            json.dump(snap, fp, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_PATH)
    except Exception as err:
        log('save_state failed:', err)


def note_keyword(kw):
    kw = (kw or '').strip()
    if not kw:
        return
    with ST.lock:
        lst = ST.history['keywords']
        if kw in lst:
            lst.remove(kw)
        lst.insert(0, kw)
        del lst[60:]
    save_state()


def note_play(name, artist):
    with ST.lock:
        p = ST.history['played']
        p.insert(0, {'name': name or '', 'artist': artist or '', 't': time.time()})
        del p[200:]
        for a in re.split(r'[、,;&/]|\sfeat\.?\s|\sft\.?\s', artist or ''):
            a = a.strip().strip('.。·、,，;；:：-—_ ')
            if a and 1 < len(a) <= 24:
                ST.history['artists'][a] = int(ST.history['artists'].get(a, 0)) + 1
    save_state()


# ---------------------------------------------------------------- 运行时状态
class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.sessions = {}          # sid -> SongInfo
        self.cover_prefs = {}       # sid -> 最初选定源的封面(独立于实际播放源)
        self.clients = {}           # source -> BaseMusicClient
        self.size_used = {}         # source -> search_size_per_source
        self.jobs = {}              # jid -> search job
        self.tasks = {}             # tid -> download task
        self.lib_items = []         # local library
        self.lib_scan_at = 0
        self.lib_by_id = {}         # lib id -> item
        self.items = {}             # sid -> 前端列表项 (含 pending)
        self.pending = {}           # sid -> 还没解析下载地址的条目
        self.img_cache = {}         # url -> (bytes, ctype, nbytes)
        self.img_bytes = 0          # 图片内存缓存占用, 超过预算就按插入顺序淘汰
        self.wanted = []            # 前端可视区点过名的 sid, 后台补齐时优先处理
        self.lyric_extra = {}       # sid -> 后台补来的歌词
        self.lyric_busy = set()     # 正在补歌词的 sid
        self.resolving = set()      # 正在解析下载地址的 sid (防同一条被重复解析)
        self.stream_sem = threading.Semaphore(3)
        self.history = {'keywords': [], 'artists': {}, 'played': []}


ST = Store()
ST.history = _load_state()
_seq = [0]


# ---------------------------------------------------------------- 在线引擎 (go-music-lib)
# 默认把搜索、解析、取流、歌词交给独立的本机 go-music-dl sidecar。
# 旧 musicdl 代码完整保留在下面，只用于显式回滚，默认既不导入也不执行其慢链。
GO_ENGINE_MODE = str(CONFIG.get('online_engine') or 'go').strip().lower()
GO_ENABLED = GO_ENGINE_MODE != 'legacy_musicdl'
GO_BOOT_LOCK = threading.RLock()
GO_BACKEND = None
KG_QR_BACKEND = None
KG_DISPLAY_LOCK = threading.Lock()
KG_DISPLAY_CACHE = {}
KG_DISPLAY_PROBING = set()
GO_BOOTSTRAPPED = [False]
GO_FALLBACK_SOURCES = ('MiguMusicClient', 'KuwoMusicClient', 'QianqianMusicClient')
VIP_SOURCE_ORDER = ('QQMusicClient', 'NeteaseMusicClient', 'KugouMusicClient')
VIP_QUALITY = 'auto'
QQ_PLAYBACK = _qq_playback.QQMusicPlayback()
QQ_WEB_LOGIN = _qq_web_login.QQWebLogin()


def _qq_member_confirmed(ck=None):
    """已登录且实时会员接口明确为会员；不把历史 vipType 或展示标签当取流能力。"""
    ck = ck or qq_cookies() or {}
    if not isinstance(ck, dict) or not ck or not qq_uin(ck):
        return False
    if not (str(ck.get('qm_keyst') or '') or str(ck.get('qqmusic_key') or '') or str(ck.get('musickey') or '')):
        return False
    try:
        member = qq_membership(ck)
        return bool(member.get('known') and member.get('vip'))
    except Exception:
        return False


def _go_vip_active():
    """返回当前有明确会员权益的来源；实际放行还须逐档取流验证。

    网易/酷狗沿用引擎的音质探测；QQ 的设置接口看不到实时会员态，改由应用
    已实时核实的会员身份启用原生取流尝试。QQ 只有拿到完整授权并核验长度后
    才计作会员音质命中，失败不会把普通回退标成会员档。
    """
    if not GO_ENABLED or not bool(CONFIG.get('vip_source_priority', True)):
        return ()
    found = set()
    try:
        be = _go_backend()
        probe = getattr(be, 'vip_sources', None)
        if probe is not None:
            found = set(probe() or ())
    except Exception as err:
        # 不打印响应正文、Cookie 或账号信息；检测失败只回退普通选源，不影响播放。
        log(f'  vip-source probe skipped: {type(err).__name__}')
    if _qq_member_confirmed():
        found.add('QQMusicClient')
    return tuple(s for s in VIP_SOURCE_ORDER if s in found)


def _go_inspect_source(source, meta, active_vip):
    """解析单个候选；QQ 会员档先走原生取流，失败保留 sidecar 与原回退链。

    返回 (inspect 结果, QQ 原生失败类别)。类别只用于面向用户的固定说明，
    不包含上游正文或任何票据/链接。
    """
    native_failure = ''
    if source == 'QQMusicClient' and source in (active_vip or ()) and qq_cookies():
        native = QQ_PLAYBACK.resolve(meta, qq_cookies() or {})
        if native.get('valid') and not native.get('preview_only'):
            with _GO_Q_LOCK:
                _GO_SCHED['native_qq_ok'] = int(_GO_SCHED.get('native_qq_ok') or 0) + 1
                _GO_SCHED['native_qq_last'] = str(native.get('quality') or '')[:24]
            return native, ''
        native_failure = str(native.get('category') or 'no_grant')
        with _GO_Q_LOCK:
            _GO_SCHED['native_qq_failed'] = int(_GO_SCHED.get('native_qq_failed') or 0) + 1
            _GO_SCHED['native_qq_last'] = native_failure[:40]
        log('  qq native resolve: ' + native_failure[:40])
    res = _go_backend().inspect(meta)
    if native_failure and isinstance(res, dict):
        res = dict(res)
        res['native_qq_attempted'] = True
        res['native_qq_failure'] = native_failure
    return res, native_failure


def _go_with_vip_quality(meta, source, active_vip):
    """给真实会员来源的请求打上自动最高音质标记；不修改来源里原有的其它元数据。"""
    if source not in (active_vip or ()):
        return meta
    out = dict(meta or {})
    out['quality'] = VIP_QUALITY
    return out


def _go_exe_path():
    cands = [os.path.join(APP_DIR, 'build', 'go', 'music-dl.exe')]
    if BUNDLE_DIR != APP_DIR:
        cands.append(os.path.join(BUNDLE_DIR, 'build', 'go', 'music-dl.exe'))
    for p in cands:
        if os.path.isfile(p):
            return p
    return cands[0]


def _go_backend():
    """懒启动 sidecar，首次启动时同步本应用已有登录态。"""
    global GO_BACKEND
    if not GO_ENABLED:
        raise RuntimeError('当前配置使用 legacy_musicdl 在线引擎')
    with GO_BOOT_LOCK:
        if GO_BACKEND is None:
            GO_BACKEND = _online_go.get_backend(
                _go_exe_path(), os.path.join(RUNTIME_DIR, 'go-engine'),
                os.path.join(RUNTIME_DIR, 'go-engine.log'))
        if not GO_BOOTSTRAPPED[0]:
            GO_BACKEND.ensure_started()
            changed = GO_BACKEND.sync_cookies(acct_load(), restart=True)
            GO_BOOTSTRAPPED[0] = True
            h = GO_BACKEND.health()
            log(f"online engine: go-music-lib {_online_go.BACKEND_VERSION} ready (pid {h.get('pid')}, cookies {'updated' if changed else 'unchanged'})")
        return GO_BACKEND


def _go_sync_login_cookies():
    """账号登录/退出后热同步给 sidecar；仅在它已经运行时生效，未运行则首次懒启动同步。"""
    with GO_BOOT_LOCK:
        if not GO_ENABLED or not GO_BOOTSTRAPPED[0] or GO_BACKEND is None:
            return
        try:
            changed = GO_BACKEND.sync_cookies(acct_load(), restart=True)
            if changed:
                log('online engine: local account cookies synchronized')
        except Exception as err:
            log(f'online engine: cookie sync skipped ({type(err).__name__})')


def _kg_qr_backend():
    """官方酷狗会员登录专用 sidecar；独立数据目录，只负责签发完整设备会话。"""
    global KG_QR_BACKEND
    if not GO_ENABLED:
        raise RuntimeError('当前配置使用 legacy_musicdl 在线引擎')
    with GO_BOOT_LOCK:
        if KG_QR_BACKEND is None:
            KG_QR_BACKEND = _online_go.GoBackend(
                _go_exe_path(), os.path.join(RUNTIME_DIR, 'go-kugou-login'),
                os.path.join(RUNTIME_DIR, 'go-kugou-login.log'),
                startup_timeout=15.0, desktop=True)
        KG_QR_BACKEND.ensure_started()
        return KG_QR_BACKEND


def _kg_display_key(cookies):
    """仅用于内存展示缓存的不可逆键；不把登录票据写进缓存键或日志。"""
    raw = '\n'.join(str(cookies.get(k) or '') for k in ('token', 'userid', 'KUGOU_API_MID'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _kg_warm_vip_display(cookies):
    """后台按官方引擎实测结果刷新账号卡标签，不让账号页等待多档音质探测。"""
    if not _kugou_account.official_session_ready(cookies):
        return
    key = _kg_display_key(cookies)
    with KG_DISPLAY_LOCK:
        if key in KG_DISPLAY_CACHE or key in KG_DISPLAY_PROBING:
            return
        KG_DISPLAY_PROBING.add(key)

    def probe():
        active = None
        try:
            active = 'KugouMusicClient' in _go_vip_active()
        finally:
            with KG_DISPLAY_LOCK:
                KG_DISPLAY_PROBING.discard(key)
                if active is not None:
                    if len(KG_DISPLAY_CACHE) >= 8:
                        KG_DISPLAY_CACHE.clear()
                    KG_DISPLAY_CACHE[key] = bool(active)
    threading.Thread(target=probe, name='kg-vip-display', daemon=True).start()


def go_engine_health():
    if not GO_ENABLED:
        return {'engine': 'musicdl-legacy', 'engineLabel': 'musicdl（回滚模式）',
                'version': MUSICDL_VERSION, 'running': False, 'pid': 0}
    try:
        if GO_BACKEND is not None:
            h = GO_BACKEND.health()
        else:
            h = {'engine': 'go-music-lib', 'version': _online_go.BACKEND_VERSION, 'running': False, 'pid': 0}
    except Exception:
        h = {'engine': 'go-music-lib', 'version': _online_go.BACKEND_VERSION, 'running': False, 'pid': 0}
    h['engineLabel'] = 'go-music-lib'
    return h


def shutdown_online_backend():
    """在 os._exit 之前显式关 sidecar；正常情况下 Job Object 也会兜底清理。"""
    global GO_BACKEND
    try:
        if GO_BACKEND is not None:
            GO_BACKEND.shutdown()
    except Exception:
        pass
    try:
        if KG_QR_BACKEND is not None:
            KG_QR_BACKEND.shutdown()
    except Exception:
        pass
    GO_BOOTSTRAPPED[0] = False


atexit.register(shutdown_online_backend)


def _safe_file_part(text, fallback='track'):
    value = clean_text(text) if 'clean_text' in globals() else str(text or '')
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', value).strip(' .')
    return (value[:120] or fallback)


def _go_duration_text(seconds):
    try:
        s = max(0, int(seconds or 0))
    except Exception:
        s = 0
    if s >= 3600:
        return f'{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}'
    return f'{s // 60}:{s % 60:02d}'


def _go_ext_from_inspect(result):
    try:
        path = unquote(urlparse(str((result or {}).get('url') or '')).path).lower()
        suffix = os.path.splitext(path)[1].lstrip('.')
        if suffix in {e.lstrip('.') for e in AUDIO_EXTS}:
            return suffix
    except Exception:
        pass
    return 'mp3'


class GoTrack:
    """把一个 go-music-lib 候选适配成前端已有的轻量歌曲对象。

    未解析：_meta_only=True，只带元数据；解析后：带 sidecar 的稳定流地址。
    不伪造热度、原唱标记或音频时长；短版只是明确标记，绝不冒充完整原曲。
    """

    def __init__(self, meta, source=None, result=None):
        meta = dict(meta or {})
        self.meta = meta
        self.source = source or meta.get('source') or ''
        self.identifier = str(meta.get('id') or '')
        self.song_name = clean_text(meta.get('name'))
        self.singers = clean_text(meta.get('singer'))
        self.album = clean_text(meta.get('album'))
        self._rank = meta.get('rank')
        self.duration_s = max(0, int(meta.get('durationS') or 0))
        self.duration = str(meta.get('duration') or '') or _go_duration_text(self.duration_s)
        self.cover_url = _usable_cover_url(meta.get('cover'))
        self.raw_data = {'search': meta, 'provider': 'go-music-lib'}
        self.lyric = ''
        self._meta_only = True
        self._short_version = False
        self.with_valid_download_url = False
        self.ext = ''
        self.file_size = ''
        self.file_size_bytes = 0
        self.work_dir = ''
        self._save_path = None
        self._download_url_cache = ''
        self._download_url_port = 0
        self._inspect = None
        self.quality_label = ''
        self.bitrate_kbps = 0
        self.vip_quality_verified = False
        self.native_qq_attempted = False
        self._native_download_url = ''
        self.default_download_headers = {}
        self.default_download_cookies = {}
        if result is not None:
            self.apply_resolution(result)

    def apply_resolution(self, result):
        """只有通过 valid、非 preview_only 的 inspect 才能调用。"""
        self._inspect = dict(result or {})
        self.ext = str((result or {}).get('ext') or '').lstrip('.').lower() or _go_ext_from_inspect(result)
        self.file_size = str(result.get('size') or '') or human_size(result.get('size_bytes') or 0)
        self.file_size_bytes = int(result.get('size_bytes') or 0)
        self.quality_label = str(result.get('quality_label') or '')[:24]
        try:
            self.bitrate_kbps = max(0, int(result.get('bitrate_kbps') or 0))
        except Exception:
            self.bitrate_kbps = 0
        self.vip_quality_verified = bool(result.get('vip_quality_verified') and result.get('native_qq'))
        self.native_quality_verified = bool(result.get('native_quality_verified') and result.get('native_qq'))
        self.native_qq_attempted = bool(result.get('native_qq_attempted') or result.get('native_qq'))
        if self.native_quality_verified and isinstance(result.get('url'), str):
            # 已核验的原生授权流只驻留内存；不写设置、日志、状态文件或歌曲元数据。
            self._native_download_url = result['url']
            self.default_download_headers = dict(result.get('headers') or {})
            self.default_download_cookies = dict(result.get('cookies') or {})
        self.with_valid_download_url = True
        self._meta_only = False
        self._download_url_cache = ''
        self._download_url_port = 0
        self._short_version = bool(self.duration_s and self.duration_s <= 150)
        self.raw_data['inspect'] = dict(result.get('raw') or {})

    @property
    def download_url(self):
        if not self.with_valid_download_url or self._meta_only:
            return None
        if self._native_download_url:
            return self._native_download_url
        be = GO_BACKEND
        try:
            port = int(getattr(be, '_port', 0) or 0)
            if not self._download_url_cache or port != self._download_url_port:
                self._download_url_cache = be.stream_url(self.meta) if be is not None else ''
                self._download_url_port = port
            return self._download_url_cache
        except Exception as err:
            log(f'online stream url failed: {type(err).__name__}')
            return None

    @property
    def save_path(self):
        if self._save_path:
            return self._save_path
        base = self.work_dir or CONFIG.get('save_dir') or DEFAULT_DOWNLOAD_DIR
        title = _safe_file_part(self.song_name, 'track')
        artist = _safe_file_part((self.singers or '').split('、')[0], '')
        name = f'{title} - {artist}' if artist else title
        return os.path.join(base, f'{name}.{self.ext or "mp3"}')


def _go_search_raw(source, keyword, size, diag=None):
    t0 = time.time()
    rows = _go_backend().search(source, keyword, int(size or 5))
    out = [GoTrack(r, source) for r in rows]
    for i, track in enumerate(out):
        track._rank = i
    if diag is not None:
        diag.update({'provider': 'go-music-lib', 'meta_raw': len(out), 'meta_extra': len(out),
                     'meta_drop': 0, 'meta_sec': round(time.time() - t0, 3)})
    return out


def nextid(prefix):
    with ST.lock:
        _seq[0] += 1
        return f'{prefix}{_seq[0]}'


# ---------------------------------------------------------------- musicdl 接入
musicdl_mod = None
MusicClientBuilder = None
MUSICDL_VERSION = '?'
IMPORT_ERROR = ''
# 库自带的几个小工具(与 musicdl 内部同一份实现), 只给「无直链元数据通道」用:
# 解析搜索结果这种事跟库用同一份代码, 才不至于自己重写一套然后跟库跑偏
SongInfo = SongInfoUtils = legalizestring = resp2json = safeextractfromdict = None


def import_musicdl():
    global musicdl_mod, MusicClientBuilder, MUSICDL_VERSION, IMPORT_ERROR
    global SongInfo, SongInfoUtils, legalizestring, resp2json, safeextractfromdict
    try:
        from musicdl import musicdl as mod
        from musicdl.modules import MusicClientBuilder as builder
        from musicdl import __version__ as ver
        from musicdl.modules.utils import (SongInfo as _SongInfo, SongInfoUtils as _SongInfoUtils,
                                           legalizestring as _legalizestring, resp2json as _resp2json,
                                           safeextractfromdict as _safeextract)
        musicdl_mod, MusicClientBuilder, MUSICDL_VERSION = mod, builder, ver
        SongInfo, SongInfoUtils = _SongInfo, _SongInfoUtils
        legalizestring, resp2json, safeextractfromdict = _legalizestring, _resp2json, _safeextract
    except Exception as err:
        IMPORT_ERROR = str(err)
        log('musicdl import failed:', err)


def all_sources():
    if GO_ENABLED:
        return list(_online_go.GO_SOURCE_ORDER)
    if MusicClientBuilder is None:
        return []
    try:
        return list(MusicClientBuilder.REGISTERED_MODULES.keys())
    except Exception:
        return []


def source_catalog():
    known = all_sources()
    if GO_ENABLED:
        groups = [('常用国内', COMMON_SOURCES),
                  ('更多音源', ['SodaMusicClient', 'BilibiliMusicClient', 'FiveSingMusicClient',
                                'JamendoMusicClient', 'JooxMusicClient', 'AppleMusicClient', 'SpotifyMusicClient'])]
        seen, out = set(), []
        for gname, names in groups:
            for n in names:
                if n in known and n not in seen:
                    seen.add(n)
                    out.append({'id': n, 'label': SOURCE_LABELS.get(n, n), 'group': gname})
        return out
    groups = [('常用国内', COMMON_SOURCES), ('聚合源', AGGREGATE_SOURCES), ('电台播客', RADIO_SOURCES), ('海外源', GLOBAL_SOURCES)]
    seen, out = set(), []
    for gname, names in groups:
        for n in names:
            if n in known and n not in seen:
                seen.add(n)
                out.append({'id': n, 'label': SOURCE_LABELS.get(n, n), 'group': gname})
    for n in known:
        if n not in seen:
            out.append({'id': n, 'label': SOURCE_LABELS.get(n, n), 'group': '其他'})
    return out


def build_client(source, size=None):
    """现造一个音源客户端（不放进缓存，给需要临时打补丁的场景用）。"""
    size = int(size or CONFIG.get('search_size_per_source', 5))
    # 注意: 这里的每个键都会作为 kwargs 传给 BaseMusicClient, 多一个都会 TypeError
    per = {'work_dir': SEARCH_CACHE_DIR, 'search_size_per_source': size, 'disable_print': True}
    extra = (CONFIG.get('clients_cfg') or {}).get(source)
    if isinstance(extra, dict):
        per.update({k: v for k, v in extra.items() if k not in ('clients_threadings',)})
    threadings = dict(CONFIG.get('clients_threadings') or {})
    if isinstance(extra, dict) and isinstance(extra.get('clients_threadings'), int):
        threadings[source] = extra['clients_threadings']
    mc = musicdl_mod.MusicClient(
        music_sources=[source],
        init_music_clients_cfg={source: per},
        clients_threadings=threadings,
        requests_overrides=CONFIG.get('requests_overrides') or {},
    )
    return mc.music_clients.get(source)


def get_client(source, size=None):
    with ST.lock:
        client = ST.clients.get(source)
        if client is not None and (size is None or ST.size_used.get(source) == size):
            return client
    size = int(size or CONFIG.get('search_size_per_source', 5))
    client = build_client(source, size)
    with ST.lock:
        ST.clients[source] = client
        ST.size_used[source] = size
    return client


def human_size(n):
    try:
        n = float(n or 0)
    except Exception:
        return ''
    if n <= 0:
        return ''
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f'{n:.2f} {unit}' if unit != 'B' else f'{int(n)} B'
        n /= 1024
    return ''


def is_downloadable(song):
    try:
        if getattr(song, 'episodes', None):
            return True
        ext = (getattr(song, 'ext', '') or '').lstrip('.').lower()
        if ext and ext not in {e.lstrip('.') for e in AUDIO_EXTS}:
            return False
        return bool(song.with_valid_download_url)
    except Exception:
        return False


KG_TRIAL_SECONDS = 30.0
KG_PREVIEW_CEILING = 45.0


def _kg_number(value):
    try:
        return float(value or 0)
    except Exception:
        return 0.0


def _kg_meta_seconds(meta):
    if not isinstance(meta, dict):
        return 0.0
    value = _kg_number(meta.get('duration') or meta.get('Duration') or 0)
    return value or _kg_number(meta.get('timelen') or 0) / 1000.0


def _kg_meta_is_preview(meta):
    '''酷狗的付费/受限原曲有时另挂一条 30 秒试听目录: 免费、128K、无高质 hash。
    只认这个指纹, 不把 24/28/33 秒的完整短曲、付费曲或高码率短曲当作试听。'''
    if not isinstance(meta, dict):
        return False
    if abs(_kg_meta_seconds(meta) - KG_TRIAL_SECONDS) > 0.6:
        return False
    if 'Privilege' not in meta or 'PayType' not in meta:
        return False
    if int(_kg_number(meta.get('Privilege'))) != 0 or int(_kg_number(meta.get('PayType'))) != 0:
        return False
    bitrate = _kg_number(meta.get('Bitrate') or meta.get('BitRate') or 0)
    if not 0 < bitrate <= 128000:
        return False
    if any(clean_text(meta.get(key)) for key in
           ('HQFileHash', 'SQFileHash', 'SuperFileHash', 'ResFileHash')):
        return False
    return True


def _kg_returned_seconds(song):
    '''看播放接口实际交付的音频长度。SongInfo.duration_s 在酷狗官方解析里抄的是搜索元数据,
    元数据写 214 秒时它也可能仍是 214; 真正说明拿到 30 秒音频的是 download.timeLength。'''
    raw = getattr(song, 'raw_data', None) or {}
    download = raw.get('download') if isinstance(raw, dict) else None
    if not isinstance(download, dict):
        return 0.0
    for key in ('timeLength', 'timelength', 'duration', 'length'):
        value = _kg_number(download.get(key))
        if value > 0:
            return value / 1000.0 if value > 3600 else value
    return 0.0


def _is_kugou_preview_song(song, expected_s=0):
    '''是否为酷狗交付的短试听。除了试听目录指纹, 还拦截"元数据是整首、接口只给 30 秒"
    的条目; 后者不能靠 SongInfo.duration_s 判断。'''
    if not song or getattr(song, 'source', '') != 'KugouMusicClient':
        return False
    raw = getattr(song, 'raw_data', None) or {}
    meta = raw.get('search') if isinstance(raw, dict) else None
    if isinstance(meta, dict) and _kg_meta_is_preview(meta):
        return True
    actual = _kg_returned_seconds(song)
    if not 0 < actual <= KG_PREVIEW_CEILING:
        return False
    intended = _kg_number(expected_s)
    meta_seconds = _kg_meta_seconds(meta)
    if meta_seconds > actual + 12:
        intended = max(intended, meta_seconds)
    return intended > actual + 12


def clean_text(v):
    '''musicdl 有些音源缺字段会给字符串 'NULL' / 'None', 统一清掉'''
    if v is None:
        return ''
    s = str(v).strip()
    return '' if s.upper() in ('NULL', 'NONE', 'NAN', 'UNDEFINED') else s


def _usable_cover_url(url):
    '''可取的封面地址。酷狗部分目录封面带 {size} 占位符, 先补成实际尺寸再保存。'''
    s = clean_text(url)
    if s.startswith('//'):
        s = 'https:' + s
    if not re.match(r'^https?://', s, re.I):
        return ''
    return s.replace('{size}', '300')


def _cover_revision(url):
    '''封面 URL 的内容身份。sid 只在本次进程内唯一, 不能单独作为浏览器缓存键:
    重启后同一个 sid 可以属于另一首歌, 否则旧歌的封面会被浏览器缓存命中。
    这里摘要的是外部封面地址本身(不包含账号、Cookie 或用户信息)。'''
    u = _usable_cover_url(url)
    return hashlib.sha1(u.encode('utf-8')).hexdigest()[:16] if u else ''


def _remember_cover(sid, url):
    '''记住条目最初选定源的封面; 后续换到别的实际播放源也不覆盖。'''
    u = _usable_cover_url(url)
    if not sid or not u:
        return ''
    with ST.lock:
        ST.cover_prefs.setdefault(sid, u)
        return ST.cover_prefs.get(sid, '')


def stable_uid(source, identifier, name, singer, album=''):
    '''条目的稳定标识: 优先用音源自己的歌曲标识(酷狗是 FileHash), 没有就按 歌名/歌手/专辑 归一化后算一个。
    只标识"哪一行", 与播放/下载地址无关, 同一个源同一首歌每次搜索都一样'''
    ident = clean_text(identifier)
    if ident:
        return f'{source}:{ident}'
    seed = '|'.join((norm_name(name), main_singer(singer), norm_name(album)))
    return f'{source}:#{hashlib.md5(seed.encode("utf-8")).hexdigest()[:16]}'


# ---------------------------------------------------------------- 排序依据 (第 4 轮)
# 前端要"原唱优先、同档看热度、稳定排序", 下面几个字段一律直读平台自己的原始搜索条目:
# 平台没有的就是 None。不拿时长/码率/文件名/返回次序冒充热度, 也不拿发行时间/标题自称"原唱"猜原唱。
# 三源实测口径(第 4 轮探针 5 关键词 × 10 行, 只列真有的):
#   酷狗   OwnerCount 整数(观测 433~2363864) -> kugou_owner_count; (另有更粗的 HeatLevel 1~6, 没采用)
#   网易云 pop 浮点 0~100 热度分 -> netease_pop
#   QQ     搜索条目里没有任何数值热度(hotness 只有文字标签, relainfo 分数恒 0, page_rank 恒 0) -> None
def _raw_row(song):
    '''平台自己的那条原始搜索结果: 库把它整行原样挂在 raw_data['search'] 上(三源都是这么做的)'''
    data = getattr(song, 'raw_data', None)
    row = data.get('search') if isinstance(data, dict) else None
    return row if isinstance(row, dict) else None


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def platform_pop(source, song):
    '''(pop, popKind): 平台自带、同源内可比的数值热度。不同源口径不同, 各自带自己的 popKind,
    前端只在 popKind 相同时才跨源比。平台没给 -> (None, None)'''
    row = _raw_row(song)
    if not row:
        return (None, None)
    if source == 'KugouMusicClient':
        v = row.get('OwnerCount')                 # 酷狗搜索条目自带: 整数
        return (int(v), 'kugou_owner_count') if _is_num(v) else (None, None)
    if source == 'NeteaseMusicClient':
        v = row.get('pop')                        # 网易云搜索条目自带: 0~100 热度分
        return (float(v), 'netease_pop') if _is_num(v) else (None, None)
    # QQMusicClient: 搜索条目里没有数值热度(hotness/vec_hotness 都是文字标签), 只能是 None
    return (None, None)


def platform_orig(source, song):
    '''True = 平台元数据明确"这行就是原唱条目"; False = 平台明确标了翻唱/非原唱版本; 其余 None。
    只读平台自己的标记, 不用热度/发行时间/标题自称去推断。
    酷狗: IsOriginal(0/1), 缺失时退到 trans_param.is_original(1=原唱)
    网易云: originCoverType(1=原唱, 2=翻唱, 3=改编/其他版本, 0=平台没标 -> None),
            另外 originSongSimpleData 指向"另一首歌"时也判 False
    QQ: 搜索条目里没有原唱/翻唱标记 -> None'''
    row = _raw_row(song)
    if not row:
        return None
    if source == 'KugouMusicClient':
        v = row.get('IsOriginal')
        if _is_num(v):
            return bool(int(v))
        tp = row.get('trans_param')
        v = tp.get('is_original') if isinstance(tp, dict) else None
        return True if _is_num(v) and int(v) == 1 else None
    if source == 'NeteaseMusicClient':
        v = row.get('originCoverType')
        if _is_num(v):
            if int(v) == 1:
                return True
            if int(v) in (2, 3):
                return False
        osd = row.get('originSongSimpleData')
        if isinstance(osd, dict) and osd.get('songId') and str(osd.get('songId')) != str(row.get('id') or ''):
            return False                          # 平台自己挂了"原曲"信息 -> 这行是别人的版本
        return None
    return None


def sort_field_diag(items):
    '''diag 用: 本源本次返回的每一行里, rank/pop/orig 各有多少条真有值(全是从平台原始条目读的)'''
    d = {'rank_ok': 0, 'rank_null': 0, 'pop_hits': 0, 'pop_null': 0,
         'orig_true': 0, 'orig_false': 0, 'orig_null': 0, 'pop_kinds': {}}
    for it in items:
        d['rank_ok' if _is_num(it.get('rank')) else 'rank_null'] += 1
        if _is_num(it.get('pop')):
            d['pop_hits'] += 1
            k = str(it.get('popKind') or '')
            d['pop_kinds'][k] = d['pop_kinds'].get(k, 0) + 1
        else:
            d['pop_null'] += 1
        o = it.get('orig')
        d['orig_true' if o is True else 'orig_false' if o is False else 'orig_null'] += 1
    return d


def song_to_item(song, source, sid=None):
    sid = sid or nextid('s')
    # [第11轮] _meta_only 不再等于"这首放不了": 它表示只有平台原始元数据, 还没解析直链。
    # 把原始 search_result 留在 ST.pending, 界面先显示, 可视区/点播时再原地升级。
    meta_only = bool(getattr(song, '_meta_only', False))
    _raw_data = getattr(song, 'raw_data', None) or {}
    _search_meta = _raw_data.get('search') if isinstance(_raw_data, dict) else None
    preview_only = _is_kugou_preview_song(song)
    with ST.lock:
        old_song = ST.sessions.get(sid)
        old_item = ST.items.get(sid)
        if sid not in ST.cover_prefs:
            # 原地补全前, 先把"打开的那一条"的封面存下来。只有选源本身没有封面时,
            # 才让新解析到的实际源封面作为回退。
            prior = _usable_cover_url(getattr(old_song, 'cover_url', None)) if old_song is not None else ''
            if not prior and isinstance(old_item, dict):
                old_cover = str(old_item.get('coverUrl') or '')
                if old_cover.startswith('/api/img?u='):
                    prior = _usable_cover_url(unquote(old_cover[len('/api/img?u='):]))
            if not prior and not (isinstance(old_item, dict) and old_item.get('coverUrl')):
                prior = _usable_cover_url(getattr(song, 'cover_url', None))
            if prior:
                ST.cover_prefs[sid] = prior
        chosen_cover = ST.cover_prefs.get(sid, '')
        ST.sessions[sid] = song
        if meta_only and not preview_only and isinstance(_search_meta, dict) and _search_meta:
            ST.pending[sid] = {'source': source, 'meta': _search_meta}
        else:
            ST.pending.pop(sid, None)
    ext = (getattr(song, 'ext', '') or '').lstrip('.').lower()
    url = getattr(song, 'download_url', None)
    dur = clean_text(getattr(song, 'duration', ''))
    if not dur and getattr(song, 'duration_s', None):
        dur = f'{int(song.duration_s) // 60}:{int(song.duration_s) % 60:02d}'
    pop, pop_kind = platform_pop(source, song)
    rank = getattr(song, '_rank', None)
    item = {
        'sid': sid,
        'uid': stable_uid(source, getattr(song, 'identifier', ''), getattr(song, 'song_name', ''),
                          getattr(song, 'singers', ''), getattr(song, 'album', '')),
        # 排序依据(第 4 轮): rank = 该歌在"本源本次返回列表"里的 0 基下标(平台相关度顺序, 库只滤掉没直链的行、不重排)
        # pop/popKind = 平台自带热度数值 + 口径名; orig = 平台原唱标记(True/False/None) —— 拿不到真值就是 None
        'rank': int(rank) if _is_num(rank) else None,
        'pop': pop,
        'popKind': pop_kind,
        'orig': platform_orig(source, song),
        'name': clean_text(getattr(song, 'song_name', '')),
        'singer': clean_text(getattr(song, 'singers', '')),
        'album': clean_text(getattr(song, 'album', '')),
        'ext': ext,
        'size': getattr(song, 'file_size', '') or human_size(getattr(song, 'file_size_bytes', 0)),
        'sizeBytes': int(getattr(song, 'file_size_bytes', 0) or 0),
        'duration': dur,
        'durationS': int(getattr(song, 'duration_s', 0) or 0),
        'source': source,
        'sourceLabel': SOURCE_LABELS.get(source, source),
        'lossless': ext in LOSSLESS_EXTS,
        'qualityLabel': str(getattr(song, 'quality_label', '') or ''),
        'vipQualityVerified': bool(getattr(song, 'vip_quality_verified', False)),
        'ok': is_downloadable(song) and not preview_only,
        'stream': isinstance(url, str) and url.lower().startswith('http') and not preview_only,
        'hasLyric': bool(getattr(song, 'lyric', None)),
        'hasCover': bool(chosen_cover),
    }
    if preview_only:
        item['previewOnly'] = True
    if getattr(song, '_short_version', False):
        # go-music-lib 的 preview_only 只认平台明确标记的试听；QQ 等仍可能交付
        # 一条真正完整但只有百余秒的短版。这里如实标出，便于 UI/测试与回退策略识别。
        item['shortVersion'] = True
    if item['hasCover']:
        rev = _cover_revision(chosen_cover)
        item['coverUrl'] = f'/api/cover?sid={sid}&v={rev}' if rev else ''
    else:
        item['coverUrl'] = ''
    with ST.lock:
        if not item['stream'] and sid not in ST.pending:
            # 搜索直接拿到的结果既没直链、也没有可解析的元数据 -> 别再挂着「解析中」
            item['unavailable'] = True
        old = ST.items.get(sid)
        if old is None:
            ST.items[sid] = item
        else:
            # 榜单里这一行已经摆出去了(还是 pending), 原地升级成解析好的,
            # 保持同一个 dict 引用, 结果列表不用重排也不会闪
            cover = old.get('coverUrl') or ''
            old.update(item)
            if not old.get('coverUrl'):
                old['coverUrl'] = cover
            old.pop('pending', None)
            old.pop('unavailable', None)
            item = old
    if meta_only and not preview_only:
        # 有可解析的原始元数据 -> 待解析; 没带元数据的坏行才明确标不可用。
        with ST.lock:
            if isinstance(_search_meta, dict) and _search_meta and sid in ST.pending:
                item['pending'] = True
                item['defer'] = False
                item.pop('unavailable', None)
            else:
                item['unavailable'] = True
                item['pending'] = False
                item['defer'] = False
    return item


# ---------------------------------------------------------------- 搜索
def start_search(keyword, sources, size, diag=False):
    jid = nextid('j')
    job = {'jid': jid, 'keyword': keyword, 'done': False, 'results': [], 'progress': {}, 'error': '', 'started': time.time()}
    # diag=True 时(只有带 dbg=1 的搜索才开)额外记录每源原始条数/去重新增/耗时, 平时为 None, 行为不变
    job['diag'] = {} if diag else None
    with ST.lock:
        ST.jobs[jid] = job
        if len(ST.jobs) > 30:
            for k in sorted(ST.jobs, key=lambda k: ST.jobs[k]['started'])[:-20]:
                ST.jobs.pop(k, None)
    sources = [s for s in sources if s in all_sources()] or list(COMMON_SOURCES)
    if GO_ENABLED:
        # 元数据优先：每源只查一次列表，不在搜索时解析任何一条音频地址。
        job['_src_order'] = list(sources)
        for src in sources:
            job['progress'][src] = 'running'
            threading.Thread(target=_go_search_one, args=(job, src, keyword, size), daemon=True).start()
        threading.Thread(target=_search_watchdog, args=(job,), daemon=True).start()
        log(f'search via go-music-lib {keyword!r} sources={len(sources)} size={size}')
        return jid
    job['_src_order'] = list(sources)            # 内部用: 完成后按"各源第0名、各源第1名…"交错排, 不让晚到的源沉到底部
    for src in sources:
        job['progress'][src] = 'running'
    for src in sources:
        threading.Thread(target=_search_one, args=(job, src, keyword, size), daemon=True).start()
    threading.Thread(target=_search_watchdog, args=(job,), daemon=True).start()
    log(f'search {keyword!r} sources={len(sources)} size={size}')
    return jid


def _go_search_one(job, source, keyword, size):
    """只填元数据桶；进度/交错顺序与旧搜索 job 契约保持一致。"""
    t0 = time.time()
    try:
        meta_diag = {}
        tracks = _go_search_raw(source, keyword, size, diag=meta_diag)
        made = []
        with ST.lock:
            for track in tracks:
                made.append(song_to_item(track, source))
            buckets = job.setdefault('_parts', {})
            buckets[source] = made
            order = job.get('_src_order') or list(buckets)
            flat = []
            for pos in range(max((len(v) for v in buckets.values()), default=0)):
                for src in order:
                    arr = buckets.get(src) or []
                    if pos < len(arr):
                        flat.append(arr[pos])
            job['results'][:] = flat
        job['progress'][source] = 'ok' if made else 'empty'
        if job.get('diag') is not None:
            job['diag'][source] = dict(meta_diag, raw=len(tracks), added=len(made), dup=0,
                                       sec=round(time.time() - t0, 3), state=job['progress'][source],
                                       meta_kept=len(made), provider='go-music-lib')
        log(f'  go {source}: {len(made)} metadata rows in {time.time() - t0:.2f}s')
    except Exception as err:
        job['progress'][source] = f'error {str(err)[:160]}'
        if job.get('diag') is not None:
            job['diag'][source] = {'raw': 0, 'added': 0, 'dup': 0, 'meta_kept': 0,
                                   'sec': round(time.time() - t0, 3), 'state': 'error',
                                   'provider': 'go-music-lib'}
        log(f'  go {source} failed: {type(err).__name__}: {str(err)[:180]}')


def _search_one(job, source, keyword, size):
    t0 = time.time()
    try:
        meta_diag = {}
        items = _raw_search(source, keyword, size, with_meta=True, diag=meta_diag)
        added = meta_kept = 0
        made = []
        with ST.lock:
            # [第11轮] 搜索结果保留每个音源自己的候选, 不再跨源 merge_unique。
            # 原因是 APP 还提供按源筛选; 把同名歌折叠成一行、只留"质量更高"的那个来源,
            # 会让 QQ/网易/酷狗的原始结果看起来凭空消失(命令行 musicdl 本来就是分源全部列出)。
            for song in items:
                item = song_to_item(song, source)
                made.append(item)
                added += 1
                if getattr(song, '_meta_only', False):
                    meta_kept += 1
            # 每个源先各留一份桶, 再按源顺序做轮转交错(第0名→第1名→…):
            # 三源同时成功时, 首屏前三条就是三个源各自的第1首, 不会因为酷狗先返回就把 QQ 挤到屏幕外。
            buckets = job.setdefault('_parts', {})
            buckets[source] = made
            order = job.get('_src_order') or list(buckets)
            flat = []
            for pos in range(max((len(v) for v in buckets.values()), default=0)):
                for src in order:
                    arr = buckets.get(src) or []
                    if pos < len(arr):
                        flat.append(arr[pos])
            job['results'][:] = flat
        job['progress'][source] = 'ok' if added else 'empty'
        if job.get('diag') is not None:
            job['diag'][source] = {'raw': len(items), 'added': added, 'dup': max(0, len(items) - added),
                                   'sec': round(time.time() - t0, 1), 'state': job['progress'][source]}
            # 第 4 轮: 排序依据的实数(这几条全是平台原始条目里读出来的, 没编的)
            job['diag'][source].update(sort_field_diag(made))
            if meta_diag:
                job['diag'][source].update(meta_diag)
                job['diag'][source]['meta_kept'] = meta_kept
        log(f'  {source}: {len(items)} results, {added} new' + (f' (其中 {meta_kept} 条先列元数据，稍后解析直链)' if meta_kept else ''))
    except Exception as err:
        job['progress'][source] = f'error {err}'
        if job.get('diag') is not None:
            job['diag'][source] = {'raw': 0, 'added': 0, 'dup': 0, 'sec': round(time.time() - t0, 1),
                                   'state': 'error'}
        log(f'  {source} failed: {err}')


def _search_watchdog(job):
    while True:
        time.sleep(0.4)
        with ST.lock:
            states = list(job['progress'].values())
        if all(s != 'running' for s in states):
            job['done'] = True
            log(f'search done: {len(job["results"])} items')
            return


# ---------------------------------------------------------------- 下载
def prepare_target(song, source):
    base = CONFIG.get('save_dir') or DEFAULT_DOWNLOAD_DIR
    if CONFIG.get('source_subfolder'):
        base = os.path.join(base, SOURCE_LABELS.get(source, source))
    os.makedirs(base, exist_ok=True)
    song.work_dir = base
    song._save_path = None
    try:
        return song.save_path
    except Exception:
        return os.path.join(base, f'{getattr(song, "song_name", "track")}.{getattr(song, "ext", "mp3")}')


def start_download(sids):
    out = []
    for sid in sids:
        with ST.lock:
            song = ST.sessions.get(sid)
            item = dict(ST.items.get(sid) or {})
            pending = sid in ST.pending
        if song is None and not pending:
            continue
        source = (getattr(song, 'source', '') if song else item.get('source', '')) or ''
        tid = nextid('t')
        task = {'tid': tid, 'sid': sid,
                'name': (getattr(song, 'song_name', '') if song else item.get('name', '')) or '',
                'singer': (getattr(song, 'singers', '') if song else item.get('singer', '')) or '',
                'source': source, 'sourceLabel': SOURCE_LABELS.get(source, item.get('sourceLabel', '')),
                'state': 'queued', 'pct': 0, 'got': 0,
                'total': int(getattr(song, 'file_size_bytes', 0) or 0) if song else 0,
                'speed': 0, 'path': '', 'error': '', 'created': time.time(), 'finished': 0}
        with ST.lock:
            ST.tasks[tid] = task
        out.append(tid)
        threading.Thread(target=_download_worker, args=(task, song), daemon=True).start()
    return out


DL_SEM = threading.Semaphore(int(CONFIG.get('download_concurrency') or 3))


def _with_timeout(fn, budget):
    '''跑一个带硬预算的调用: 超时就返回 None, 干活的线程放它自己在后台结束, 不拖住调用方'''
    box = {}

    def run():
        try:
            box['v'] = fn()
        except Exception as err:
            box['e'] = err
    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(max(0.5, budget))
    if th.is_alive():
        log(f'  slow parse timeout after {budget}s, 当作没有直链')
        return None
    if 'e' in box:
        log(f'  slow parse failed: {box["e"]}')
    return box.get('v')


def _await_resolved(sid, budget=40):
    '''别的地方(点播/后台补齐)正在解析这条时, 这里等它出结果, 别急着判死刑'''
    end = time.time() + budget
    while time.time() < end:
        with ST.lock:
            it = dict(ST.items.get(sid) or {})
            sess = ST.sessions.get(sid)
        if sess is not None or it.get('stream') or it.get('unavailable'):
            return sess
        time.sleep(0.5)
    with ST.lock:
        return ST.sessions.get(sid)


def _go_download_worker(task, song):
    """go 模式下载：先受控解析（如需要），再流式落 .part，完整后原子重命名。"""
    sid = task['sid']
    task['state'] = 'parsing'
    task['started'] = time.time()
    deadline = time.time() + 35.0
    if song is None or getattr(song, '_meta_only', True) or not getattr(song, 'with_valid_download_url', False):
        for attempt in range(2):
            with ST.lock:
                item = dict(ST.items.get(sid) or {})
            if item.get('unavailable') and sid not in ST.pending:
                break
            if time.time() >= deadline:
                break
            summary = _go_enqueue_resolve([sid], explicit=True)
            if not summary.get('accepted'):
                with ST.lock:
                    still = sid in ST.pending
                if not still:
                    break
            _go_wait_resolved(sid, timeout=max(0.5, min(20.0, deadline - time.time())))
            with ST.lock:
                cur = ST.sessions.get(sid)
                item = dict(ST.items.get(sid) or {})
            if isinstance(cur, GoTrack) and not cur._meta_only and cur.with_valid_download_url:
                song = cur
                break
            # 若刚才只是在途的预取失败（标了 defer），download 的显式请求再试一次。
            if item.get('unavailable') or sid not in ST.pending:
                break
        if song is None or not isinstance(song, GoTrack) or getattr(song, '_meta_only', True) or not song.with_valid_download_url:
            with ST.lock:
                reason = (ST.items.get(sid) or {}).get('resolveError') or ''
            task['state'] = 'failed'
            task['error'] = reason or '没解析到可下载的完整音频（该平台可能仅提供试听或需要登录）'
            task['finished'] = time.time()
            log(f'download failed: {task["name"]} resolve unavailable')
            return
    src = task['source'] = getattr(song, 'source', '') or task['source']
    task['sourceLabel'] = SOURCE_LABELS.get(src, task.get('sourceLabel', ''))
    task['total'] = int(getattr(song, 'file_size_bytes', 0) or 0) or task.get('total') or 0
    with DL_SEM:
        task['state'] = 'downloading'
        task['started'] = time.time()
        tmp = ''
        try:
            path = prepare_target(song, src)
            if os.path.exists(path):
                stem, ext = os.path.splitext(path)
                n = 2
                while os.path.exists(f'{stem} ({n}){ext}'):
                    n += 1
                path = f'{stem} ({n}){ext}'
            song._save_path = path
            task['path'] = path
            tmp = path + '.part'
            task['total'] = int(getattr(song, 'file_size_bytes', 0) or 0) or task.get('total') or 0
            url = song.download_url
            if not url:
                raise RuntimeError('no_stream_url')
            import requests
            last_err = ''
            for attempt in range(2):
                got = 0
                start_t = last_t = time.time()
                try:
                    task['pct'] = 0
                    task['got'] = 0
                    dl_headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36'}
                    dl_headers.update(getattr(song, 'default_download_headers', None) or {})
                    with requests.get(url, headers=dl_headers,
                                      stream=True, timeout=(8, 35)) as resp:
                        if resp.status_code not in (200, 206):
                            raise RuntimeError(f'http_{resp.status_code}')
                        ctype = str(resp.headers.get('Content-Type') or '').lower()
                        if ctype.startswith('text/html') or 'application/json' in ctype:
                            raise RuntimeError('upstream_not_audio')
                        try:
                            clen = int(resp.headers.get('Content-Length') or 0)
                        except Exception:
                            clen = 0
                        if clen > 0:
                            task['total'] = clen
                        with open(tmp, 'wb') as fp:
                            for chunk in resp.iter_content(chunk_size=128 * 1024):
                                if not chunk:
                                    continue
                                fp.write(chunk)
                                got += len(chunk)
                                now = time.time()
                                task['got'] = got
                                task['pct'] = min(99.5, got * 100.0 / task['total']) if task.get('total') else 0
                                if now - last_t >= 0.25:
                                    task['speed'] = got / max(0.05, now - start_t)
                                    last_t = now
                    if got <= 0:
                        raise RuntimeError('empty_audio')
                    if clen > 0 and got != clen:
                        raise RuntimeError('incomplete_audio')
                    final_size = os.path.getsize(tmp)
                    if final_size != got:
                        raise RuntimeError('incomplete_audio')
                    expected = int(getattr(song, 'file_size_bytes', 0) or 0)
                    if (getattr(song, 'vip_quality_verified', False) and expected > 0
                            and (final_size < expected * 0.95 or final_size > expected * 1.05)):
                        # 只有通过原生完整流核验的歌曲走这里；落盘后再次对照权威总长，试听不能当整曲保存。
                        raise RuntimeError('incomplete_audio')
                    os.replace(tmp, path)
                    task['got'] = final_size
                    task['total'] = final_size
                    task['pct'] = 100
                    task['speed'] = 0
                    task['state'] = 'done'
                    task['error'] = ''
                    break
                except Exception as err:
                    last_err = type(err).__name__ if not str(err).startswith(('http_', 'upstream_', 'empty_', 'incomplete_', 'no_stream')) else str(err)
                    with suppress(Exception):
                        if os.path.exists(tmp):
                            os.remove(tmp)
                    log(f'download attempt {attempt + 1} failed: {task["name"]} ({last_err})')
                    if attempt == 0:
                        time.sleep(0.25)
                        continue
                    raise RuntimeError(last_err)
        except Exception as err:
            task['state'] = 'failed'
            # 不把带签名参数的流 URL 或本地异常细节写进任务错误。
            code = str(err)
            if code.startswith('http_'):
                task['error'] = f'音频服务返回 HTTP {code[5:]}'
            elif code in ('incomplete_audio', 'empty_audio'):
                task['error'] = '下载未完整结束，已清理临时文件，请重试'
            elif code == 'upstream_not_audio':
                task['error'] = '上游没有返回音频文件，请换一首或稍后再试'
            else:
                task['error'] = '下载连接中断或超时，已清理临时文件，请重试'
            with suppress(Exception):
                if tmp and os.path.exists(tmp):
                    os.remove(tmp)
            log(f'download failed: {task["name"]} {type(err).__name__}')
        finally:
            task['finished'] = time.time()
            log(f'download {task["state"]}: {task["name"]} -> {task["path"]}')


def _download_worker(task, song):
    if GO_ENABLED and (song is None or isinstance(song, GoTrack)):
        return _go_download_worker(task, song)
    src = task['source']
    if song is None:
        # 榜单里还没解析到的条目: 这里补一次解析, 拿到直链再下
        task['state'] = 'parsing'
        with ST.lock:
            still = task['sid'] in ST.pending
        if still:
            nc_resolve(task['sid'])
        with ST.lock:
            song = ST.sessions.get(task['sid'])
        if song is None:
            song = _await_resolved(task['sid'])          # 可能在"点播"解析中, 等它一会儿
        if song is None:
            task['state'] = 'failed'
            task['error'] = '没解析到下载地址（会员/下架，或该曲没有可用直链）'
            task['finished'] = time.time()
            return
        src = task['source'] = getattr(song, 'source', '') or src
        task['sourceLabel'] = SOURCE_LABELS.get(src, task.get('sourceLabel', ''))
        task['total'] = task['total'] or int(getattr(song, 'file_size_bytes', 0) or 0)
    with DL_SEM:
        task['state'] = 'downloading'
        task['started'] = time.time()
        try:
            path = prepare_target(song, src)
            task['path'] = path
            if not task['total']:
                task['total'] = int(getattr(song, 'file_size_bytes', 0) or 0)
            client = get_client(src)
            if client is None:
                raise RuntimeError('该音源的客户端未就绪, 先搜索一次同音源的歌')
            threading.Thread(target=_progress_poller, args=(task,), daemon=True).start()
            done = client.download(song_infos=[song]) or []
            if done:
                try:
                    task['path'] = done[0].save_path
                except Exception:
                    pass
                task['state'] = 'done'
                task['pct'] = 100
                if os.path.exists(task['path']):
                    task['got'] = os.path.getsize(task['path'])
            else:
                task['state'] = 'failed'
                task['error'] = task['error'] or '下载返回空 (直链可能已失效)'
        except Exception as err:
            task['state'] = 'failed'
            task['error'] = str(err)
            log('download failed:', task['name'], repr(err))
        finally:
            task['finished'] = time.time()
            log(f'download {task["state"]}: {task["name"]} -> {task["path"]}')


def _progress_poller(task):
    last_got, last_t = 0, time.time()
    while task['state'] == 'downloading':
        time.sleep(0.5)
        if task['state'] != 'downloading':      # 别把 state=done 之后的值覆盖回去
            return
        try:
            if task['path'] and os.path.exists(task['path']):
                got = os.path.getsize(task['path'])
                now = time.time()
                if now - last_t >= 0.9:
                    task['speed'] = max(0.0, (got - last_got) / (now - last_t))
                    last_got, last_t = got, now
                task['got'] = got
                if task['total'] > 0:
                    task['pct'] = min(99.0, got * 100.0 / task['total'])
        except Exception:
            pass


# ---------------------------------------------------------------- 本地库
def library_dir():
    return CONFIG.get('save_dir') or DEFAULT_DOWNLOAD_DIR


LYRIC_EXTS = ('.lrc', '.LRC', '.txt', '.ass')


def lyric_path(audio_path):
    base = os.path.splitext(audio_path)[0]
    for ext in LYRIC_EXTS:
        p = base + ext
        if os.path.exists(p):
            return p
    return ''


def read_text_any(path):
    '''歌词文件编码不确定: utf-8 / gbk / utf-16 都试一遍'''
    for enc in ('utf-8-sig', 'utf-8', 'gbk', 'utf-16', 'big5'):
        try:
            with open(path, 'r', encoding=enc) as fp:
                return fp.read()
        except (UnicodeDecodeError, LookupError):
            continue
        except Exception:
            return ''
    try:
        with open(path, 'rb') as fp:
            return fp.read().decode('utf-8', 'ignore')
    except Exception:
        return ''


def embedded_lyric(path):
    '''读标签里的内嵌歌词 (ID3 USLT / Vorbis LYRICS / MP4 ©lyr)'''
    try:
        from mutagen import File as MutaFile
        ext = os.path.splitext(path)[1].lower()
        if ext in ('.mp3', '.wav'):
            from mutagen.id3 import ID3
            try:
                tags = ID3(path)
            except Exception:
                return ''
            for key in tags.keys():
                if key.startswith('USLT'):
                    return str(tags[key].text or '')
            return ''
        if ext == '.flac':
            from mutagen.flac import FLAC
            fl = FLAC(path)
            for k in ('LYRICS', 'UNSYNCEDLYRICS', 'lyrics', 'LYRIC'):
                v = fl.get(k)
                if v:
                    return v[0] if isinstance(v, list) else str(v)
            return ''
        if ext in ('.m4a', '.mp4'):
            from mutagen.mp4 import MP4
            mp = MP4(path)
            v = (mp.tags or {}).get('©lyr')
            return str(v[0]) if v else ''
        mf = MutaFile(path, easy=True)
        if mf is not None:
            for k in ('lyrics', 'LYRICS', 'unsyncedlyrics'):
                v = mf.get(k)
                if v:
                    return v[0] if isinstance(v, list) else str(v)
    except Exception:
        pass
    return ''


def scan_library(force=False):
    root = library_dir()
    items, cache = [], {}
    try:
        walker = os.walk(root)
    except Exception:
        walker = []
    for cur, dirs, files in walker:
        dirs[:] = [d for d in dirs if not d.startswith('.')]
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            if ext not in AUDIO_EXTS:
                continue
            full = os.path.join(cur, fn)
            try:
                stat = os.stat(full)
            except Exception:
                continue
            items.append((full, stat.st_mtime, stat.st_size))
    items.sort(key=lambda x: x[1], reverse=True)
    items = items[:3000]
    out = []
    for idx, (full, mtime, size) in enumerate(items):
        meta = probe_audio(full, mtime, size)
        rel = os.path.relpath(full, root)
        rid = hashlib.md5(rel.encode('utf-8', 'ignore')).hexdigest()[:12]
        lp = lyric_path(full)
        ext = os.path.splitext(full)[1].lstrip('.').lower()
        out.append({
            'id': rid, 'path': full, 'file': os.path.basename(full),
            'rel': rel,
            'title': meta.get('title') or os.path.splitext(os.path.basename(full))[0],
            'artist': meta.get('artist') or '', 'album': meta.get('album') or '',
            'durationS': int(meta.get('duration') or 0),
            'ext': ext,
            'sizeBytes': size, 'mtime': mtime,
            'hasCover': bool(meta.get('cover')),
            'coverMime': meta.get('cover_mime') or 'image/jpeg',
            'lossless': ext in LOSSLESS_EXTS,
            'hasLyric': bool(lp) or bool(meta.get('has_embedded_lyric')),
            'lrcFile': os.path.basename(lp) if lp else '',
        })
    with ST.lock:
        ST.lib_items = out
        ST.lib_by_id = {i['id']: i for i in out}
        ST.lib_scan_at = time.time()
    return out


def find_lib_item(item_id):
    with ST.lock:
        item = ST.lib_by_id.get(str(item_id or ''))
    if item:
        return item
    for it in scan_library():
        if it['id'] == str(item_id or ''):
            return it
    return None


_PROBE_CACHE = {}


def probe_audio(path, mtime, size):
    key = path
    cached = _PROBE_CACHE.get(key)
    if cached and cached[0] == (mtime, size):
        return cached[1]
    meta = {}
    try:
        from mutagen import File as MutaFile
        mf = MutaFile(path, easy=True)
        if mf is not None:
            def first(k):
                v = mf.get(k)
                if isinstance(v, list):
                    return v[0] if v else ''
                return v or ''
            meta['title'] = clean_text(first('title'))
            meta['artist'] = clean_text(first('artist'))
            meta['album'] = clean_text(first('album'))
            try:
                meta['duration'] = float(getattr(getattr(mf, 'info', None), 'length', 0) or 0)
            except Exception:
                meta['duration'] = 0
            try:                                   # 内嵌歌词 (easy 键, 不额外开文件)
                lyr = mf.get('lyrics') or mf.get('unsyncedlyrics') or mf.get('LYRICS')
                meta['has_embedded_lyric'] = bool(lyr)
            except Exception:
                meta['has_embedded_lyric'] = False
        meta['cover'] = read_cover(path)
        meta['cover_mime'] = read_cover_mime(path)
    except Exception as err:
        log('probe failed:', os.path.basename(path), err)
    _PROBE_CACHE[key] = ((mtime, size), meta)
    if len(_PROBE_CACHE) > 4000:
        _PROBE_CACHE.clear()
    return meta


def read_cover(path):
    '''返回内嵌封面字节, 没有则 b'' (只取一次, 缓存在 _PROBE_CACHE 的 meta 里)'''
    try:
        ext = os.path.splitext(path)[1].lower()
        if ext in ('.mp3', '.wav', '.aiff'):
            from mutagen.id3 import ID3
            try:
                tags = ID3(path)
            except Exception:
                return b''
            for key in tags.keys():
                if key.startswith('APIC'):
                    return bytes(tags[key].data)
        else:
            from mutagen.flac import FLAC
            from mutagen.mp4 import MP4
            if ext == '.flac':
                fl = FLAC(path)
                if fl.pictures:
                    return bytes(fl.pictures[0].data)
            elif ext in ('.m4a', '.mp4'):
                mp = MP4(path)
                covr = mp.tags.get('covr') if mp.tags else None
                if covr:
                    return bytes(covr[0])
            else:
                from mutagen import File as MutaFile
                mf = MutaFile(path)
                pics = getattr(mf, 'pictures', None)
                if pics:
                    return bytes(pics[0].data)
    except Exception:
        return b''
    return b''


def read_cover_mime(path):
    try:
        from mutagen.id3 import ID3
        ext = os.path.splitext(path)[1].lower()
        if ext in ('.mp3', '.wav'):
            tags = ID3(path)
            for key in tags.keys():
                if key.startswith('APIC'):
                    return tags[key].mime or 'image/jpeg'
    except Exception:
        pass
    return 'image/jpeg'


# ---------------------------------------------------------------- 回收站 / 删除
class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [('hwnd', ctypes.c_void_p), ('wFunc', ctypes.c_uint), ('pFrom', ctypes.c_wchar_p),
                ('pTo', ctypes.c_wchar_p), ('fFlags', ctypes.c_uint16), ('fAnyOperationsAborted', ctypes.c_int),
                ('hNameMappings', ctypes.c_void_p), ('lpszProgressTitle', ctypes.c_wchar_p)]


def send_to_recycle_bin(paths):
    '''丢进 Windows 回收站 (删错还能捞回来); 失败返回 False'''
    paths = [os.path.abspath(p) for p in paths if p and os.path.exists(p)]
    if not paths:
        return True
    try:
        buf = '\0'.join(paths) + '\0\0'
        op = _SHFILEOPSTRUCTW(None, 3, buf, None, 0x0040 | 0x0010 | 0x0004 | 0x0400, 0, None, None)
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return res == 0 and not op.fAnyOperationsAborted
    except Exception as err:
        log('recycle bin failed:', err)
        return False


def delete_library_items(ids, permanent=False):
    deleted, failed, freed = [], [], 0
    for i in ids:
        item = find_lib_item(i)
        if not item:
            failed.append({'id': i, 'error': '找不到这个条目'})
            continue
        targets = [item['path']]
        lp = lyric_path(item['path'])
        if lp:
            targets.append(lp)
        base = os.path.splitext(item['path'])[0]
        for ext in ('.jpg', '.jpeg', '.png'):
            if os.path.exists(base + ext):
                targets.append(base + ext)
        ok, err_msg = False, ''
        if permanent:
            try:
                for t in targets:
                    os.remove(t)
                ok = True
            except Exception as err:
                err_msg = str(err)
        else:
            ok = send_to_recycle_bin(targets)
            if not ok:
                try:
                    for t in targets:
                        os.remove(t)
                    ok = True
                except Exception as err:
                    err_msg = str(err)
        if ok:
            freed += int(item.get('sizeBytes') or 0)
            deleted.append(item['id'])
            _PROBE_CACHE.pop(item['path'], None)
        else:
            failed.append({'id': i, 'error': err_msg or '删除失败'})
        log(f'  delete {os.path.basename(item["path"])} -> {"ok" if ok else "fail"}')
    try:
        scan_library()
    except Exception:
        pass
    return {'deleted': deleted, 'failed': failed, 'freed': freed}


# ---------------------------------------------------------------- 本地库歌词
def local_lyric(item):
    lp = lyric_path(item['path'])
    if lp:
        return read_text_any(lp)
    return embedded_lyric(item['path'])


def fetch_lyric_online(item):
    '''本地没歌词时联网找一份, 顺便存成同名 .lrc'''
    if GO_ENABLED:
        kw = ' '.join(x for x in (item.get('title'), item.get('artist')) if x).strip()
        if not kw:
            return ''
        best = ''
        for src in ('NeteaseMusicClient', 'QQMusicClient', 'KuwoMusicClient', 'MiguMusicClient'):
            try:
                rows = _go_backend().search(src, kw, 3)
            except Exception as err:
                log(f'  lyric search {src} failed: {type(err).__name__}')
                continue
            for row in rows or []:
                if norm_name(row.get('name')) != norm_name(item.get('title')):
                    continue
                txt = _go_backend().lyric(row, timeout=6)
                if len(re.findall(r'\[\d+:\d+', txt)) >= 3:
                    best = txt
                    break
            if best:
                break
        if best:
            try:
                out = os.path.splitext(item['path'])[0] + '.lrc'
                with open(out, 'w', encoding='utf-8') as fp:
                    fp.write(best)
                log(f'  lyric saved: {os.path.basename(out)}')
            except Exception as err:
                log('write lrc failed:', err)
        return best
    if not musicdl_mod:
        return ''
    kw = ' '.join(x for x in (item.get('title'), item.get('artist')) if x).strip()
    if not kw:
        return ''
    best = ''
    for src in ('NeteaseMusicClient', 'QQMusicClient', 'KuwoMusicClient', 'MiguMusicClient', 'QianqianMusicClient'):
        if src not in all_sources():
            continue
        try:
            songs = _raw_search(src, kw, 3)
        except Exception as err:
            log(f'  lyric search {src} failed: {err}')
            continue
        for song in songs or []:
            txt = getattr(song, 'lyric', '') or ''
            if len(re.findall(r'\[\d+:\d+', txt)) >= 3:
                best = txt
                break
        if best:
            break
    if best:
        try:
            out = os.path.splitext(item['path'])[0] + '.lrc'
            with open(out, 'w', encoding='utf-8') as fp:
                fp.write(best)
            log(f'  lyric saved: {os.path.basename(out)}')
        except Exception as err:
            log('write lrc failed:', err)
    return best


# ---------------------------------------------------------------- 在线歌词
def fetch_lyric_by_item(item):
    '''在线歌曲(榜单/搜索)没带歌词时, 按歌名+歌手再找一遍'''
    if GO_ENABLED:
        if not item:
            return ''
        kw = ' '.join(x for x in (item.get('name'), item.get('singer')) if x).strip()
        if not kw:
            return ''
        want = norm_name(item.get('name'))
        lead = main_singer(item.get('singer'))
        for src in ('NeteaseMusicClient', 'QQMusicClient', 'KuwoMusicClient', 'MiguMusicClient'):
            try:
                rows = _go_backend().search(src, kw, 4)
            except Exception as err:
                log(f'  lyric search {src} failed: {type(err).__name__}')
                continue
            for row in rows or []:
                if norm_name(row.get('name')) != want:
                    continue
                got = main_singer(row.get('singer'))
                if lead and got and lead != got and lead not in got and got not in lead:
                    continue
                txt = _go_backend().lyric(row, timeout=6)
                if len(re.findall(r'\[\d+:\d+', txt)) >= 3:
                    return txt
        return ''
    if not musicdl_mod or not item:
        return ''
    kw = ' '.join(x for x in (item.get('name'), item.get('singer')) if x).strip()
    if not kw:
        return ''
    for src in ('NeteaseMusicClient', 'QQMusicClient'):
        if src not in all_sources():
            continue
        try:
            songs = _raw_search(src, kw, 3)
        except Exception as err:
            log(f'  lyric search {src} failed: {err}')
            continue
        for song in songs or []:
            if norm_name(getattr(song, 'song_name', '')) != norm_name(item.get('name')):
                continue
            txt = getattr(song, 'lyric', '') or ''
            if len(re.findall(r'\[\d+:\d+', txt)) >= 3:
                return txt
    return ''


def _lyric_fill(sid, item):
    '''后台补歌词: 别把 HTTP 请求卡在慢搜索上'''
    try:
        txt = fetch_lyric_by_item(item)
    except Exception as err:
        log(f'  lyric fill failed {sid}: {err}')
        txt = ''
    with ST.lock:
        ST.lyric_extra[sid] = txt or ''
        ST.lyric_busy.discard(sid)
    if txt:
        log(f'  lyric filled {sid}: {item.get("name")!r}')


def netease_lyric(song_id):
    '''按歌曲 id 直接问网易云要歌词（单独一首, 不会被限流）'''
    if not song_id:
        return ''
    try:
        import requests
        s = requests.Session()
        s.headers.update(NC_HEADERS)
        r = s.post('https://interface3.music.163.com/api/song/lyric',
                   data={'id': song_id, 'cp': 'false', 'tv': '0', 'lv': '0', 'rv': '0',
                         'kv': '0', 'yv': '0', 'ytv': '0', 'yrv': '0'}, timeout=12)
        lrc = (((r.json() or {}).get('lrc') or {}).get('lyric') or '').strip()
        if lrc and lrc.upper() not in ('NULL', 'NONE'):
            return lrc
    except Exception as err:
        log(f'  netease lyric failed {song_id}: {err}')
    return ''


def lyric_for_sid(sid):
    '''歌词: 歌曲自带 -> 直接按 id 要一份 -> 后台按歌名搜一份'''
    with ST.lock:
        song = ST.sessions.get(sid)
        item = dict(ST.items.get(sid) or {})
        text = (getattr(song, 'lyric', '') or '') if song is not None else ''
        if not text:
            text = ST.lyric_extra.get(sid, '')
    if text:
        return text
    if GO_ENABLED:
        if isinstance(song, GoTrack):
            try:
                txt = _go_backend().lyric(song.meta, timeout=6)
            except Exception as err:
                log(f'  go lyric failed {sid}: {type(err).__name__}')
                txt = ''
            if len(re.findall(r'\[\d+:\d+', txt)) >= 3:
                with ST.lock:
                    song.lyric = txt
                    ST.lyric_extra[sid] = txt
                    cur = ST.items.get(sid)
                    if cur is not None:
                        cur['hasLyric'] = True
                return txt
        return ''
    song_id = getattr(song, 'identifier', None) if song is not None else None
    if song_id:
        text = netease_lyric(song_id)
        if text:
            with ST.lock:
                ST.lyric_extra[sid] = text
            return text
    with ST.lock:
        if sid not in ST.lyric_busy:
            ST.lyric_busy.add(sid)
            threading.Thread(target=_lyric_fill, args=(sid, item), daemon=True).start()
    return ''


# ---------------------------------------------------------------- 推荐
def norm_name(s):
    return re.sub(r'[\s\-_()（）\[\]【】·.,，、!！?？\'"“”‘’]', '', str(s or '')).lower()


def main_singer(s):
    '''"周杰伦、方文山" / "A feat. B" -> 只取第一位歌手, 用于跨音源去重'''
    s = re.split(r'[、,，/&;；]|feat\.?|ft\.?|with\s', str(s or ''), maxsplit=1, flags=re.I)[0]
    return norm_name(s)


def item_key(name, singer):
    '''跨音源去重键: 歌名 + 第一位歌手（归一化后）'''
    return (norm_name(name), main_singer(singer))


def _quality(item):
    '''同一首歌在多个音源都搜到时留哪一份: 无损 > 可播 > 体积'''
    return (1 if item.get('lossless') else 0,
            1 if item.get('stream') else 0,
            int(item.get('sizeBytes') or 0))


def merge_unique(results, index, item):
    '''去重入列: 新歌追加; 重复的只在音质更好时原地替换。返回是否追加'''
    key = item_key(item.get('name'), item.get('singer'))
    old_idx = index.get(key)
    if old_idx is None:
        index[key] = len(results)
        results.append(item)
        return True
    old = results[old_idx]
    if _quality(item) > _quality(old):
        keep = old.get('coverUrl') if str(old.get('coverUrl', '')).startswith('/api/cover') else ''
        # [第 4 轮修] 覆盖前先把"关于这首录音的可信标记"和来源痕迹留住:
        #   1) orig 说的是这首录音本身(平台元数据给的), 跨源覆盖时不该丢 —— 来行没带就保留旧行的真值
        #   2) alts 记下被覆盖掉的那一行来自哪个源(只做追溯, 前端排序不用), 免得"哪一源挤掉了谁"查不到
        #   注意: 不搬 pop/popKind —— 那是各源自己的计数口径, 搬家会让"同一口径才比较"失效
        carry_orig = old.get('orig') if item.get('orig') is None else None
        alts = list(old.get('alts') or [])
        if old.get('source') and old.get('source') != item.get('source'):
            alts.append({'source': old.get('source'), 'sourceLabel': old.get('sourceLabel'),
                         'uid': old.get('uid'), 'stream': bool(old.get('stream'))})
        old.update(item)
        if carry_orig is not None:
            old['orig'] = carry_orig
        if alts:
            old['alts'] = alts[:4]
        if not old.get('coverUrl') and keep:
            old['coverUrl'] = keep
        # [第 4 轮修] 覆盖过来的行自己没带 pending/unavailable, 就别留着上一行的:
        # 否则会出现 stream=True 却 unavailable=True 的怪行, 而且跟 /api/item?sid= 的回答打架
        for k in ('pending', 'unavailable'):
            if k not in item:
                old.pop(k, None)
    return False


def local_name_keys():
    if not ST.lib_items:
        try:
            scan_library()
        except Exception:
            pass
    with ST.lock:
        return {norm_name(it.get('title')) for it in ST.lib_items if it.get('title')}


def reco_seeds(limit=4):
    counts = {}
    with ST.lock:
        items = list(ST.lib_items)
        hist = dict(ST.history.get('artists') or {})
        kws = list(ST.history.get('keywords') or [])
    for it in items:
        for a in re.split(r'[、,;&/]|\sfeat\.?\s|\sft\.?\s', it.get('artist') or ''):
            a = a.strip().strip('.。·、,，;；:：-—_ ')
            if a and 1 < len(a) <= 24:
                counts[a] = counts.get(a, 0) + 2
    for a, n in hist.items():
        a = a.strip().strip('.。·、,，;；:：-—_ ')
        if a and 1 < len(a) <= 24:
            counts[a] = counts.get(a, 0) + int(n)
    ranked = [a for a, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])) if a]
    for kw in kws:
        if len(ranked) >= limit:
            break
        if kw not in ranked and 1 < len(kw) <= 24:
            ranked.append(kw)
    return ranked[:limit]


RECO_POOL = ('QQMusicClient', 'NeteaseMusicClient', 'KuwoMusicClient', 'MiguMusicClient', 'QianqianMusicClient', 'KugouMusicClient')


def _pool():
    pool = [s for s in RECO_POOL if s in all_sources()]
    return pool or (list(COMMON_SOURCES) or list(all_sources()))


def _reco_size():
    return max(4, min(12, int(CONFIG.get('search_size_per_source', 5) or 5)))


def start_topic_reco(topic_id):
    """主题频道: 找到一张对应的网易云歌单(一次搜索, 结果存起来), 然后秒开整张"""
    topic = next((t for t in RECO_TOPICS if t['id'] == topic_id), None)
    if topic is None:
        return None
    label = f"{topic['title']} · {topic['sub']}"
    pid = None
    with ST.lock:
        cached = (ST.history.get('topic_playlists') or {}).get(topic_id) or {}
        pid = cached.get('pid')
    if not pid:
        try:
            pid, pname = netease_find_playlist(topic.get('pl') or topic['title'])
        except Exception as err:
            log(f'  topic playlist search failed: {err}')
            pid, pname = None, ''
        if pid:
            with ST.lock:
                ST.history.setdefault('topic_playlists', {})[topic_id] = {'pid': pid, 'name': pname}
                save_state()
    if pid:
        return start_netease_list(label, topic['sub'],
                                  lambda: (pname_of_topic(topic_id) or topic['title'],
                                           netease_playlist_meta(pid, limit=TOPIC_LIMIT)[1]),
                                  limit=TOPIC_LIMIT)
    # 兜底: 老路子(多音源关键词搜索), 慢但稳
    pool, size = _pool(), _reco_size()
    units = [(pool[i % len(pool)], kw, size) for i, kw in enumerate(topic['kws'][:3])]
    return start_multi_search(units, kind='reco', label=topic['title'], note=topic['sub'])


def pname_of_topic(topic_id):
    with ST.lock:
        return ((ST.history.get('topic_playlists') or {}).get(topic_id) or {}).get('name') or ''


def asset_version():
    '''前端资源(app.js/style.css/index.html)的指纹: 改了前端后, 页面自己能发现并自动刷新'''
    h = hashlib.md5()
    for name in ('index.html', 'style.css', 'app.js'):
        p = os.path.join(WEB_DIR, name)
        try:
            stt = os.stat(p)
            h.update(f'{name}:{int(stt.st_mtime)}:{stt.st_size};'.encode())
        except OSError:
            h.update(f'{name}:missing;'.encode())
    return h.hexdigest()[:12]


# ---------------------------------------------------------------- 缓存清理
def _tree_stat(path):
    '''(字节, 文件数)。浏览器 profile 这种几千个小文件的目录也照算, 读不到的就跳过'''
    total = files = 0
    for dp, dn, fn in os.walk(path):
        for f in fn:
            try:
                total += os.path.getsize(os.path.join(dp, f))
                files += 1
            except OSError:
                continue
    return total, files


def _under_app(path):
    '''只允许动程序目录里的东西 —— 下载目录、歌单、config.json 永远不在清理清单里'''
    try:
        return os.path.commonpath([os.path.abspath(path), APP_DIR]) == os.path.abspath(APP_DIR)
    except Exception:
        return False


def cache_targets():
    return [
        {'id': 'search', 'label': '搜索缓存',
         'note': '各音源原始搜索结果，删了只是下次搜索重新拉一遍', 'dirs': [SEARCH_CACHE_DIR], 'tick': True},
        {'id': 'cover', 'label': '封面缓存',
         'note': '封面缩略图（磁盘 + 内存），删了会自动重新下载', 'dirs': [IMG_DISK_DIR], 'tick': True, 'memory': True},
        {'id': 'probe', 'label': '曲库扫描缓存',
         'note': '本地库标签/时长的解析结果，只在内存里', 'dirs': [], 'tick': True, 'memory': True},
        {'id': 'log', 'label': '运行日志',
         'note': 'app.log 清空（文件被自己开着只能截断），app.log.1 直接删',
         'dirs': [], 'files': [LOG_PATH + '.1'], 'tick': True, 'truncate_log': True},
        {'id': 'pycache', 'label': 'Python 字节码',
         'note': '__pycache__，删掉不影响运行',
         'dirs': [os.path.join(APP_DIR, '__pycache__'), os.path.join(APP_DIR, 'tools', '__pycache__')], 'tick': True},
        {'id': 'webprofile', 'label': '窗口浏览器缓存',
         'note': '播放器窗口用的 Chromium profile（及旧版留存的 Edge profile）；窗口开着时部分文件被占用，建议关掉窗口再清',
         'dirs': [CHROMIUM_PROFILE_DIR, LEGACY_EDGE_PROFILE_DIR], 'tick': False},
    ]


def cache_report():
    items = []
    for t in cache_targets():
        total = files = 0
        for d in t.get('dirs') or []:
            b, n = _tree_stat(d)
            total += b
            files += n
        for f in t.get('files') or []:
            try:
                total += os.path.getsize(f)
                files += 1
            except OSError:
                pass
        if t.get('truncate_log'):
            try:
                total += os.path.getsize(LOG_PATH)
                files += 1
            except OSError:
                pass
        item = {k: t[k] for k in ('id', 'label', 'note', 'tick') if k in t}
        item['bytes'] = total
        item['files'] = files
        if t.get('memory'):
            item['memItems'] = len(ST.img_cache) + (len(_PROBE_CACHE) if t['id'] == 'probe' else 0)
            item['memBytes'] = ST.img_bytes if t['id'] == 'cover' else 0
        items.append(item)
    return {
        'ok': True,
        'appDir': APP_DIR,
        'totalBytes': sum(i['bytes'] for i in items),
        'totalFiles': sum(i['files'] for i in items),
        'memBytes': ST.img_bytes,
        'memItems': len(ST.img_cache) + len(_PROBE_CACHE),
        'items': items,
    }


def _purge_dir(path):
    '''删空目录里的内容(目录本身留着), 返回 (释放字节, 删掉文件数, 失败数, 第一条错误)'''
    freed = n = failed = 0
    first_err = ''
    for dp, dn, fn in os.walk(path, topdown=False):
        for f in fn:
            fp = os.path.join(dp, f)
            try:
                size = os.path.getsize(fp)
                os.remove(fp)
                freed += size
                n += 1
            except OSError as err:
                failed += 1
                if not first_err:
                    first_err = f'{os.path.basename(fp)}: {err}'
        for d in dn:
            try:
                os.rmdir(os.path.join(dp, d))
            except OSError:
                pass
    return freed, n, failed, first_err


def clear_cache(ids=None):
    '''ids 为 None = 清全部; 传列表(可以为空) = 只清列表里的'''
    want = set(ids) if isinstance(ids, list) else None
    out = []
    for t in cache_targets():
        if want is not None and t['id'] not in want:
            continue
        freed = files = failed = 0
        err = ''
        for d in t.get('dirs') or []:
            if not _under_app(d):
                err = err or '拒绝: 不在程序目录内'
                continue
            if os.path.isdir(d):
                f1, n1, bad1, e1 = _purge_dir(d)
                freed += f1
                files += n1
                failed += bad1
                err = err or e1
        for f in t.get('files') or []:
            if os.path.exists(f) and _under_app(f):
                try:
                    size = os.path.getsize(f)
                    os.remove(f)
                    freed += size
                    files += 1
                except OSError as e:
                    failed += 1
                    err = err or str(e)
        if t.get('truncate_log'):
            try:
                if os.path.exists(LOG_PATH):
                    size = os.path.getsize(LOG_PATH)
                    if LOG.truncate():
                        freed += size
                        files += 1
                    else:
                        failed += 1
                        err = err or '日志被占用'
            except OSError as e:
                failed += 1
                err = err or str(e)
        if t.get('memory'):
            with ST.lock:
                ST.img_cache.clear()
                ST.img_bytes = 0
            if t['id'] == 'probe':
                _PROBE_CACHE.clear()
        out.append({'id': t['id'], 'label': t['label'], 'freedBytes': freed,
                    'freedFiles': files, 'failed': failed, 'error': err})
        log(f"cache clear: {t['id']}  {freed / 1048576:.2f} MB / {files} 个文件"
            + (f", {failed} 个被占用没删掉" if failed else ''))
    rep = cache_report()
    rep['cleared'] = out
    rep['freedBytes'] = sum(o['freedBytes'] for o in out)
    rep['freedFiles'] = sum(o['freedFiles'] for o in out)
    rep['failed'] = sum(o['failed'] for o in out)
    return rep


def about_info():
    '''关于页: 版本 / 制作者 / 依赖到的开源项目与许可（能探测到的版本号就填真值）'''
    import platform
    py = platform.python_version()
    md = ''
    if not GO_ENABLED:
        try:
            import musicdl
            md = getattr(musicdl, '__version__', '') or ''
            if not md:
                from importlib.metadata import version as _v
                md = _v('musicdl')
        except Exception:
            md = ''
    req = ''
    try:
        from importlib.metadata import version as _v
        req = _v('requests')
    except Exception:
        pass

    for d in APP_LICENSES:
        if d['name'] == 'musicdl' and md:
            d['version'] = md
        if d['name'] == 'Python':
            d['version'] = py
        if d['name'] == 'requests' and req:
            d['version'] = req
    try:
        src_total = len(source_catalog())
    except Exception:
        src_total = 0
    with ST.lock:
        jobs = len(ST.jobs)
        lib = len(ST.lib_items)
    return {
        'app': APP_NAME,
        'version': APP_VERSION,
        'build': APP_BUILD,
        'author': APP_AUTHOR,
        'upstream': APP_UPSTREAM,
        'licenses': APP_LICENSES,
        'runtime': {
            'python': py,
            'musicdl': md,
            'engine': 'go-music-lib' if GO_ENABLED else 'musicdl-legacy',
            'goVersion': _online_go.BACKEND_VERSION if GO_ENABLED else '',
            'host': f'{HOST}:{PORT}',
            'port': PORT,
            'app_dir': APP_DIR,
            'save_dir': CONFIG.get('save_dir') or DEFAULT_DOWNLOAD_DIR,
            'sources': src_total,
            'log': LOG_PATH,
            'state': STATE_PATH,
            'libCount': lib,
            'jobs': jobs,
        },
        'notice': [
            f'{APP_NAME} 是 {APP_AUTHOR} 做的本机播放器外壳：界面、播放器、推荐与本地库由本项目自行实现；'
            + ('当前在线搜索、受控解析、取流与歌词由开源项目 go-music-dl / music-lib 提供（本机 sidecar）。'
               if GO_ENABLED else '当前显式使用旧版 musicdl 回滚引擎。'),
            'go-music-dl / music-lib 采用 GNU AGPL-3.0；musicdl 采用 PolyForm Noncommercial 1.0.0（仅旧引擎回滚使用，仅限非商业用途）。',
            '所有音乐版权归各平台与版权方所有，本工具只做本机播放与下载，请遵守对应平台的使用条款。',
            '窗口外壳优先使用本机已安装的 Chromium / Google Chrome（--app 模式；没有时才兼容回退 Microsoft Edge），页面与数据全部留在本机 127.0.0.1，不上传任何内容。',
        ],
    }


def start_taste_reco():
    """为你推荐: 拿口味种子直接走网易云快搜(元数据秒回), 再并发解析下载地址"""
    seeds = reco_seeds(4)
    if not seeds:
        seeds = ['周杰伦', '林俊杰', '邓紫棋']
    with ST.lock:
        kws = [k for k in (ST.history.get('keywords') or []) if k not in seeds][:2]
    note = '口味种子：' + '、'.join(seeds + kws)

    def fetch():
        words = (seeds + kws)[:5] or ['热歌']
        metas = []
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(5, len(words))) as pool:
            for got in pool.map(lambda w: netease_search_songs(w, 25), words):
                metas.extend(got or [])
        return '为你推荐', metas

    return start_netease_list('为你推荐', note, fetch, limit=80, kind='reco')


def start_chart_reco(chart_id):
    chart = next((c for c in RECO_CHARTS if c['id'] == chart_id), None)
    if chart is None:
        return None
    label = f"{chart['title']} · {chart['sub']}"
    if chart['source'] == 'NeteaseMusicClient':
        pid = re.search(r'id=(\d+)', chart['url'] or '')
        if pid:
            return start_netease_list(label, chart['sub'],
                                      lambda: netease_playlist_meta(pid.group(1), limit=PLAYLIST_LIMIT),
                                      limit=PLAYLIST_LIMIT, kind='chart')
    if GO_ENABLED:
        # 实测 go-music-lib v1.1.11 不解析旧的 QQ 26 歌单链接和酷我 playlist_detail；
        # 不在界面上摆一个点了必然失败的假入口；网易榜单独有官方元数据快路，完整保留。
        return None
    return start_playlist(chart['source'], chart['url'], label=label)


# ---------------------------------------------------------------- 秒开引擎 (网易云)
# musicdl 自带的 parseplaylist / search 每首要走一次坏掉的第三方接口(实测 30s+),
# 这里改成: 先秒回整张列表的元数据, 再并发解析下载地址, 解析好一首点亮一首。
NC_HEADERS = {
    'Referer': 'https://music.163.com/',
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
}
NC_WORKERS = 10
NC_SEARCH_API = 'https://music.163.com/api/search/get/web'


def nc_session():
    import requests
    s = requests.Session()
    s.headers.update(NC_HEADERS)
    return s


def netease_playlist_meta(playlist_id, limit=PLAYLIST_LIMIT):
    '''歌单/榜单: 名字 + 全部曲目元数据 (两个请求, 约 0.3s)'''
    s = nc_session()
    (resp := s.post('https://music.163.com/api/v6/playlist/detail', data={'id': str(playlist_id)}, timeout=15)).raise_for_status()
    playlist = (resp.json() or {}).get('playlist') or {}
    ids = [t.get('id') for t in (playlist.get('trackIds') or []) if isinstance(t, dict)]
    ids = [i for i in ids if i][:limit]
    metas = []
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        r = s.post('https://music.163.com/api/v3/song/detail',
                   data={'c': json.dumps([{'id': x} for x in chunk])}, timeout=20)
        metas.extend((r.json() or {}).get('songs') or [])
    return (clean_text(playlist.get('name')) or f'歌单 {playlist_id}'), metas


def nc_song_to_meta(x):
    '''搜索接口的字段名 -> 详情接口的字段名(ar/al/dt), 下面解析就用同一套'''
    if not isinstance(x, dict):
        return None
    artists = x.get('artists') or x.get('ar') or []
    album = x.get('album') or x.get('al') or {}
    return {
        'id': x.get('id'),
        'name': clean_text(x.get('name')),
        'ar': [{'name': clean_text(a.get('name'))} for a in artists if isinstance(a, dict)],
        'al': {'name': clean_text(album.get('name')), 'picUrl': clean_text(album.get('picUrl'))},
        'dt': x.get('duration') or x.get('dt') or 0,
    }


def netease_search_songs(keyword, limit=20):
    '''快搜: 只要元数据(歌名/歌手/专辑/时长/封面), 不解析下载地址'''
    s = nc_session()
    r = s.get(NC_SEARCH_API, params={'s': keyword, 'type': '1', 'limit': str(limit), 'offset': '0'}, timeout=12)
    songs = ((r.json() or {}).get('result') or {}).get('songs') or []
    return [m for m in (nc_song_to_meta(x) for x in songs) if m and m.get('id') and m.get('name')]


def netease_find_playlist(keyword, limit=10):
    '''按关键词挑一张歌单: 播放量最高、曲目够多的那张'''
    s = nc_session()
    r = s.get(NC_SEARCH_API, params={'s': keyword, 'type': '1000', 'limit': str(limit), 'offset': '0'}, timeout=12)
    lists = ((r.json() or {}).get('result') or {}).get('playlists') or []
    lists = [p for p in lists if isinstance(p, dict) and p.get('id') and (p.get('trackCount') or 0) >= 20]
    if not lists:
        return None, ''
    lists.sort(key=lambda p: -(p.get('playCount') or 0))
    top = lists[0]
    return str(top['id']), clean_text(top.get('name'))


def nc_meta_item(meta, sid):
    '''曲目元数据 -> 一行列表项（下载地址待解析, pending=True）'''
    ar = ', '.join(clean_text(a.get('name')) for a in (meta.get('ar') or []) if isinstance(a, dict) and clean_text(a.get('name')))
    al = meta.get('al') if isinstance(meta.get('al'), dict) else {}
    dur_s = int((meta.get('dt') or 0) / 1000)
    cover = _remember_cover(sid, al.get('picUrl'))
    return {
        'sid': sid,
        'name': clean_text(meta.get('name')) or '未知歌曲',
        'singer': ar or '未知歌手',
        'album': clean_text(al.get('name')),
        'ext': '', 'size': '', 'sizeBytes': 0,
        'duration': f'{dur_s // 3600:02d}:{dur_s % 3600 // 60:02d}:{dur_s % 60:02d}',
        'durationS': dur_s,
        'source': 'NeteaseMusicClient',
        'sourceLabel': SOURCE_LABELS.get('NeteaseMusicClient', '网易云音乐'),
        'lossless': False, 'ok': False, 'stream': False, 'hasLyric': False,
        'hasCover': bool(cover),
        'coverUrl': f'/api/img?u={quote(cover, safe="")}' if cover else '',
        'pending': True, 'defer': False,
    }


def start_netease_list(label, note, fetch_meta, limit=PLAYLIST_LIMIT, kind='chart'):
    '''fetch_meta() -> (名字, [元数据...]); 列表秒回, 下载地址后台并发解析'''
    jid = nextid('j')
    job = {'jid': jid, 'keyword': label, 'label': label, 'kind': kind, 'done': False, 'results': [],
           'progress': {'NeteaseMusicClient': 'running'}, 'error': '', 'started': time.time(),
           'note': note or '正在解析下载地址'}
    with ST.lock:
        ST.jobs[jid] = job
        _trim_jobs()
    threading.Thread(target=_nc_list_worker, args=(job, fetch_meta, limit), daemon=True).start()
    threading.Thread(target=_search_watchdog, args=(job,), daemon=True).start()
    log(f'{kind} {label!r} (limit={limit})')
    return jid


def _nc_list_worker(job, fetch_meta, limit):
    try:
        name, metas = fetch_meta()
        job['chartName'] = name
        entries, seen = [], set()
        with ST.lock:
            for meta in metas or []:
                key = item_key(meta.get('name'), meta.get('singer') or '、'.join(
                    clean_text(a.get('name')) for a in (meta.get('ar') or []) if isinstance(a, dict)))
                if key in seen:
                    continue
                seen.add(key)
                sid = nextid('s')
                item = nc_meta_item(meta, sid)
                ST.items[sid] = item
                ST.pending[sid] = {'source': 'NeteaseMusicClient', 'meta': meta}
                job['results'].append(item)
                entries.append(sid)
                if len(entries) >= limit:
                    break
        if not entries:
            job['note'] = f'{name} · 没取到曲目'
            job['progress']['NeteaseMusicClient'] = 'empty'
            return
        log(f'  list ready: {len(entries)} tracks ({name})')
        if GO_ENABLED:
            # go 模式只交付元数据；滚动可见/点播时才进入全局受控解析队列，
            # 不再自动预解析前 N 首或后台补齐整张歌单。
            job['note'] = f'{name} · 共 {len(entries)} 首 · 点播或滚到可见处再解析'
            job['progress']['NeteaseMusicClient'] = 'ok'
            log(f'  list metadata ready (go): {len(entries)} tracks ({name})')
            return
        head = entries[:LAZY_HEAD]                    # 只先解析头几首, 首屏几秒内就能放
        job['note'] = f'{name} · 共 {len(entries)} 首，正在解析前 {len(head)} 首'
        with ThreadPoolExecutor(max_workers=NC_WORKERS) as pool:
            list(pool.map(lambda s: nc_resolve(s, allow_slow=False), head))
        with ST.lock:
            ready = sum(1 for sid in head if (ST.items.get(sid) or {}).get('stream'))
        later = len(entries) - len(head)
        if later:
            job['note'] = f'{name} · {ready} 首可试听 · 列表滚到哪儿就补哪儿'
            # 客户端的可视区请求会被优先处理(ST.wanted), 没被点到的按顺序在后台补
            threading.Thread(target=_tail_resolve, args=(job, name, entries), daemon=True).start()
        else:
            job['note'] = f'{name} · {ready}/{len(entries)} 首可播放/下载'
        job['progress']['NeteaseMusicClient'] = 'ok' if ready else 'empty'
        log(f'  list resolved: {ready} head ready, {later} left to viewport/backfill')
    except Exception as err:
        job['progress']['NeteaseMusicClient'] = f'error {err}'
        log(f'  list failed: {err}')


CROSS_SOURCES = ('QQMusicClient', 'NeteaseMusicClient', 'KugouMusicClient', 'MiguMusicClient', 'KuwoMusicClient')


def _http_alive(url, timeout=4):
    '''跨音源替补前先确认直链真能取到数据, 免得给出一个 403 的"可试听"'''
    if not isinstance(url, str) or not url.lower().startswith('http'):
        return False
    import requests
    p = urlparse(url)
    for ref in (f'{p.scheme}://{p.netloc}/', None):
        try:
            h = {'User-Agent': 'Mozilla/5.0', 'Range': 'bytes=0-1'}
            if ref:
                h['Referer'] = ref
            r = requests.get(url, headers=h, timeout=timeout, stream=True)
            try:
                if r.status_code in (200, 206):
                    return True
            finally:
                r.close()
        except Exception:
            continue
    return False


def _cross_source_one(src, key, kw, dur=0):
    '''单个音源找同名同歌手的可播版本; 命中返回 (SongInfo, src), 不改任何全局状态'''
    if src not in all_sources():
        return None
    fast = src in FAST_META_SOURCES and CONFIG.get('search_fast_meta', True) and musicdl_mod
    client = None
    try:
        if fast:
            # [第11轮] 补全也先拿原始元数据, 只对同名同歌手的候选调官方解析;
            # 不再让每个替补源跑一遍 1~3 分钟的"三几十个第三方解析站"全链。
            songs = _fast_meta_songs(src, kw, 5, {})
        else:
            songs = _raw_search(src, kw, 5)
    except Exception:
        return None
    fallback = None
    parsed_tries = 0
    for s in songs:
        if item_key(getattr(s, 'song_name', ''), getattr(s, 'singers', '')) != key:
            continue
        if fast:
            raw = getattr(s, 'raw_data', None) or {}
            meta = raw.get('search') if isinstance(raw, dict) else None
            if not isinstance(meta, dict):
                continue
            if parsed_tries >= 3:
                break
            parsed_tries += 1
            try:
                if client is None:
                    client = build_client(src, _reco_size())
                parsed = client._parsewithofficialapiv1(search_result=meta, song_info_flac=None, request_overrides={})
            except Exception:
                parsed = None
            if not parsed or not getattr(parsed, 'with_valid_download_url', False):
                continue
            s = parsed
        if _is_kugou_preview_song(s, dur):
            continue
        if not getattr(s, 'with_valid_download_url', False):
            continue
        if not _http_alive(getattr(s, 'download_url', None)):
            continue
        # 时长差得多的多半是别的版本(现场/remix/同名曲): 先留着, 有更合适的就不用它
        try:
            cand = float(getattr(s, 'duration_s', 0) or 0)
        except Exception:
            cand = 0
        if dur and cand and abs(dur - cand) > 8:
            if fallback is None:
                fallback = (s, src)
            continue
        return (s, src)
    return fallback


def _song_lossless(song):
    return (getattr(song, 'ext', '') or '').lstrip('.').lower() in LOSSLESS_EXTS


def _cross_source_resolve(sid, item, exclude, timeout=9, grace=2.6):
    '''本音源解析不到时, 用 歌名+第一位歌手 去别的音源并行找同一首录音。
    有候选就先留着, grace 秒内等一个无损的; 谁先达标谁赢。返回 (SongInfo, src)。
    比第三方慢通道(单曲 ~25s)快得多, 通常 3~6s 出结果, 且拿到的一定是能播的直链。'''
    key = item_key(item.get('name'), item.get('singer'))
    if not key[0]:
        return None
    first = re.split(r'[、,，/&;；]', clean_text(item.get('singer')))[0].strip()
    kw = f"{clean_text(item.get('name'))} {first}".strip()
    try:
        dur = float(item.get('durationS') or 0)
    except Exception:
        dur = 0
    deadline = time.time() + max(2.0, timeout)
    best = None
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        futs = [pool.submit(_cross_source_one, src, key, kw, dur) for src in CROSS_SOURCES if src != exclude]
        for fut in as_completed(futs, timeout=max(2.0, timeout)):
            with suppress(Exception):
                hit = fut.result()
            if not hit:
                continue
            if _song_lossless(hit[0]):
                best = hit
                break
            if best is None:
                best = hit
                deadline = min(deadline, time.time() + grace)   # 再等一下无损
            if time.time() >= deadline:
                break
    except Exception:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if best:
        log(f'  cross-source hit {sid}: {best[1]} ({getattr(best[0], "ext", "")} {getattr(best[0], "file_size_bytes", 0)} B)')
    return best


TAIL_RESOLVE = 60       # 后台最多继续补这么多(可视区里被点到的排最前面)
TAIL_WORKERS = 3
SLOW_PARSE_BUDGET = 20  # 第三方慢通道单曲预算(秒): 超时就当这首没直链
LAZY_HEAD = 12          # 榜单/歌单先解析头 12 首就交差, 剩下的等可视区来点
_tail_state = {'active': 0}


def _tail_resolve(job, name, entries):
    '''快通道没解析到的条目, 后台慢慢补齐(走跨音源替补, 每首 5~8s)。
    优先补前端可视区点过名的(ST.wanted), 其次按列表顺序; 补一个亮一个。'''
    with ST.lock:
        wanted = [s for s in ST.wanted if s in set(entries) and (ST.items.get(s) or {}).get('defer')]
        rest = [sid for sid in entries if (ST.items.get(sid) or {}).get('defer') and sid not in set(wanted)]
        todo = (wanted + rest)[:TAIL_RESOLVE]
        if _tail_state['active'] >= 2 or not todo:
            return
        _tail_state['active'] += 1
    log(f'  tail resolve: {len(todo)} deferred ({name}), 可视区优先 {min(len(wanted), len(todo))}')
    try:
        with ThreadPoolExecutor(max_workers=TAIL_WORKERS) as pool:
            for i, _ in enumerate(pool.map(lambda s: nc_resolve(s, allow_slow=True), todo), 1):
                with ST.lock:
                    # ST.wanted 是 list(555 行), 这里原来写成 set 的 .discard —— 每次后台补齐都会
                    # 抛 'list' object has no attribute 'discard', 整段 tail resolve 直接进 except,
                    # 后半段(进度回写/收尾)全被跳过。改成 list 的 remove。
                    try:
                        ST.wanted.remove(todo[i - 1])
                    except ValueError:
                        pass
                if i % 4 and i != len(todo):
                    continue
                with ST.lock:
                    ready = sum(1 for sid in entries if (ST.items.get(sid) or {}).get('stream'))
                    later = sum(1 for sid in entries if (ST.items.get(sid) or {}).get('defer'))
                job['note'] = f'{name} · 已就绪 {ready} 首' + (f' · 后台还在补 {later} 首' if later else '')
        with ST.lock:
            ready = sum(1 for sid in entries if (ST.items.get(sid) or {}).get('stream'))
        job['note'] = f'{name} · {ready}/{len(entries)} 首可播放/下载'
        log(f'  tail resolve done: {ready}/{len(entries)} ({name})')
    except Exception as err:
        log(f'  tail resolve failed: {err}')
    finally:
        with ST.lock:
            _tail_state['active'] = max(0, _tail_state['active'] - 1)


# ---------------------------------------------------------------- go 受控解析调度
# 全进程共用一个有界优先级队列：显式点播/下载 > 可视区预取；同 sid 去重；最多 1-3 个 worker。
# 每次解析只 inspect 原平台，必要时最多查一个完整替补平台；没有旧跨源线程池、慢链和预取扇出。
_GO_Q_LOCK = threading.RLock()
_GO_SCHED = {
    'cv': threading.Condition(_GO_Q_LOCK), 'heap': [], 'seq': 0,
    'queued': set(), 'inflight': set(), 'explicit': set(), 'workers': False,
    'dropped': 0, 'resolved': 0, 'failed': 0, 'fallback_hits': 0, 'short_fallbacks': 0, 'vip_hits': 0,
    'native_qq_ok': 0, 'native_qq_failed': 0, 'native_qq_last': '',
    'last': '',
}
_GO_MAX_QUEUE = 32


def _go_workers():
    try:
        return max(1, min(3, int(CONFIG.get('go_resolve_concurrency') or 2)))
    except Exception:
        return 2


def _go_enqueue_resolve(sids, explicit=False):
    """提交解析；只入队不阻塞。重复提交去重，显式请求会提升已排队项优先级。"""
    summary = {'accepted': 0, 'queued': 0, 'inflight': 0, 'skipped': 0, 'dropped': 0}
    with _GO_Q_LOCK:
        q = _GO_SCHED
        for raw in sids or []:
            sid = str(raw or '')
            if not sid:
                continue
            # 只检查当前可见的条目；ST 锁不与队列锁交叉持有，避免锁顺序问题。
            with ST.lock:
                item = ST.items.get(sid)
                if item is None or sid not in ST.pending or item.get('stream'):
                    summary['skipped'] += 1
                    continue
                if item.get('unavailable') and not explicit:
                    summary['skipped'] += 1
                    continue
            if sid in q['queued']:
                if explicit:
                    q['explicit'].add(sid)
                summary['accepted'] += 1
                continue
            if sid in q['inflight']:
                if explicit:
                    q['explicit'].add(sid)
                summary['accepted'] += 1
                continue
            priority = 0 if explicit else 1
            if priority == 1 and len(q['heap']) >= _GO_MAX_QUEUE:
                q['dropped'] += 1
                summary['dropped'] += 1
                summary['skipped'] += 1
                continue
            q['seq'] += 1
            import heapq
            heapq.heappush(q['heap'], (priority, q['seq'], sid))
            q['queued'].add(sid)
            if explicit:
                q['explicit'].add(sid)
            summary['accepted'] += 1
        summary['queued'] = len(q['queued'])
        summary['inflight'] = len(q['inflight'])
        if not q['workers']:
            q['workers'] = True
            for i in range(_go_workers()):
                threading.Thread(target=_go_resolve_worker, name=f'go-resolve-{i + 1}', daemon=True).start()
        q['cv'].notify_all()
    return summary


def _go_resolve_worker():
    import heapq
    q = _GO_SCHED
    while True:
        with q['cv']:
            while not q['heap']:
                q['cv'].wait(timeout=30.0)
            priority, _seq, sid = heapq.heappop(q['heap'])
            q['queued'].discard(sid)
            q['inflight'].add(sid)
            explicit = bool(priority == 0 or sid in q['explicit'])
            q['explicit'].discard(sid)
        try:
            _go_resolve_one(sid, explicit)
        except Exception as err:
            q['failed'] += 1
            q['last'] = f'{sid}: {type(err).__name__}'
            log(f'go resolve worker unexpected error {sid}: {type(err).__name__}: {str(err)[:160]}')
            _go_mark_failed(sid, explicit, '解析过程出错，请稍后再试')
        finally:
            with ST.lock:
                ST.resolving.discard(sid)
            with q['cv']:
                q['inflight'].discard(sid)
                q['cv'].notify_all()


def _go_wait_resolved(sid, timeout=6.0):
    """等指定 sid 离开队列/在途集合（测试与同步兼容接口用）。"""
    end = time.time() + max(0.0, float(timeout or 0))
    with _GO_Q_LOCK:
        while sid in _GO_SCHED['queued'] or sid in _GO_SCHED['inflight']:
            rem = end - time.time()
            if rem <= 0:
                break
            _GO_SCHED['cv'].wait(rem)
    with ST.lock:
        return dict(ST.items.get(sid) or {}) or None


def _go_pending_meta(source, meta):
    if not isinstance(meta, dict):
        return None
    if meta.get('vendor') or ('durationS' in meta and 'extra' in meta):
        m = dict(meta)
        m['source'] = m.get('source') or source
        m['vendor'] = m.get('vendor') or _online_go.SOURCE_TO_VENDOR.get(m['source'], '')
        return m if m.get('id') and m.get('name') else None
    # 网易榜单/推荐直接拿到的官方元数据：ar/al/dt 毫秒。
    gid = meta.get('id')
    name = clean_text(meta.get('name'))
    if not gid or not name:
        return None
    ar = '、'.join(clean_text(a.get('name')) for a in (meta.get('ar') or []) if isinstance(a, dict) and clean_text(a.get('name')))
    al = meta.get('al') if isinstance(meta.get('al'), dict) else {}
    try:
        dt = float(meta.get('dt') or meta.get('duration') or 0)
        dur = int(dt / 1000.0) if dt > 1000 else int(dt)
    except Exception:
        dur = 0
    return {'id': str(gid), 'vendor': 'netease', 'source': 'NeteaseMusicClient',
            'name': name, 'singer': ar, 'album': clean_text(al.get('name')),
            'durationS': dur, 'cover': _clean_cover_url(al.get('picUrl')), 'extra': {}}


def _clean_cover_url(url):
    try:
        return _usable_cover_url(url)
    except Exception:
        return ''


def _go_reason_text(result, source_label):
    if result and result.get('preview_only'):
        return f'{source_label} 只返回试听片段'
    if result and result.get('reason') == 'not_found':
        return f'{source_label} 暂未返回可播放的完整音频'
    if result and result.get('retryable'):
        return f'{source_label} 暂时限流或超时，可稍后重试'
    return f'{source_label} 暂未返回可播放的完整音频'


def _go_candidate_matches(candidate, name, singer):
    if norm_name(candidate.get('name')) != norm_name(name):
        return False
    want, got = main_singer(singer), main_singer(candidate.get('singer'))
    if not want or not got or want == got:
        return True
    shorter, longer = sorted((want, got), key=len)
    return len(shorter) >= 2 and shorter in longer


def _go_find_fallback(name, singer, primary_duration, primary_source, short_primary=False,
                      sources=None, active_vip=()):
    """仅在用户点播/下载或短版替换时，用一次搜索 + 至多两个 inspect 找一个同歌同歌手的完整替补。"""
    lead = re.split(r'[、,，/&;；]', singer or '')[0].strip()
    query = f'{name} {lead}'.strip()
    if not query:
        return None
    dur = float(primary_duration or 0)
    for source in (sources or GO_FALLBACK_SOURCES):
        if source == primary_source:
            continue
        try:
            rows = _go_backend().search(source, query, 8)
        except Exception as err:
            log(f'  go fallback search {source} failed: {type(err).__name__}')
            continue
        candidates = [r for r in rows if _go_candidate_matches(r, name, singer)]
        for cand in candidates[:2]:
            got_dur = float(cand.get('durationS') or 0)
            if short_primary:
                # QQ/网易把一首真完整但只有百余秒的短版标成 valid；只有同歌同歌手、
                # 明显更长的版本才可替换，绝不拿现场/翻唱或另一首歌凑数。
                if got_dur < max(150.0, dur + 30.0):
                    continue
            elif dur > 0 and got_dur > 0 and abs(got_dur - dur) > 12:
                continue
            cand = _go_with_vip_quality(cand, source, active_vip)
            try:
                res, _native = _go_inspect_source(source, cand, active_vip)
            except Exception as err:
                log(f'  go fallback inspect {source} failed: {type(err).__name__}')
                continue
            if not res.get('valid') or res.get('preview_only'):
                continue
            if res.get('size_bytes') and res.get('size_bytes') < 180 * 1024:
                continue
            return GoTrack(cand, source, res)
    return None


def _go_mark_failed(sid, explicit, reason):
    with ST.lock:
        item = ST.items.get(sid)
        if item is None:
            return
        if item.get('stream'):
            return
        if explicit:
            ST.pending.pop(sid, None)
            item['pending'] = False
            item['defer'] = False
            item['unavailable'] = True
            item['resolveError'] = reason or '暂未找到可播放的完整版本'
        else:
            # 可视区预取失败只转成"点一下再试"，保留元数据；不偷偷后台循环扇出。
            item['pending'] = False
            item['defer'] = True
            item.pop('unavailable', None)
    _GO_SCHED['failed'] += 1
    _GO_SCHED['last'] = f'{sid}: {reason or "unavailable"}'[:120]


def _go_resolve_one(sid, explicit=False):
    with ST.lock:
        pend = ST.pending.get(sid)
        item_now = dict(ST.items.get(sid) or {})
    if not pend or item_now.get('stream'):
        return item_now or None
    source = pend.get('source') or 'NeteaseMusicClient'
    meta = _go_pending_meta(source, pend.get('meta'))
    if not meta:
        _go_mark_failed(sid, explicit, '这条缺少可解析的歌曲标识')
        return None
    # 会员权益来自引擎对当前登录态的真实音质探测；账号退出/切换会重启 sidecar，
    # 缓存随之失效。只有探测明确通过的来源才使用 auto（按权益选最高实际可取档）。
    active_vip = _go_vip_active()
    vip_primary = source in active_vip
    auto_fallback = bool(CONFIG.get('go_auto_fallback', True)) and explicit
    vip_route = bool(active_vip and CONFIG.get('go_auto_fallback', True))
    if not explicit and vip_route and not vip_primary:
        # 非会员源的预取不抢先固化普通音质；留给点播/下载时直接走会员源。
        _go_mark_failed(sid, False, '点播时优先尝试已登录的会员音源')
        return None
    meta = _go_with_vip_quality(meta, source, active_vip)
    label = SOURCE_LABELS.get(source, source)
    dur = int(meta.get('durationS') or 0)
    song = None
    hit_source = source
    pre_vip_attempted = False
    # 非会员源点播/下载：先直接找已确认有会员权益的平台，成功就不去解析普通源。
    # 手动选源走 _go_manual_playback_song，不受这段自动优先逻辑覆盖。
    if vip_route and not vip_primary:
        pre_vip_attempted = True
        alt = _go_find_fallback(meta.get('name'), meta.get('singer'), dur, source,
                                short_primary=(dur > 0 and dur <= 150
                                               and source in ('QQMusicClient', 'NeteaseMusicClient')),
                                sources=active_vip, active_vip=active_vip)
        if alt is not None:
            song, hit_source = alt, alt.source
    result = None
    valid = False
    short_susp = False
    native_failure = ''
    if song is None:
        try:
            result, native_failure = _go_inspect_source(source, meta, active_vip)
        except Exception as err:
            log(f'  go inspect {sid} failed: {type(err).__name__}')
            _go_mark_failed(sid, explicit, f'{label} 解析失败，请稍后重试')
            return None
        valid = bool(result.get('valid') and not result.get('preview_only'))
        short_susp = valid and dur > 0 and dur <= 150 and source in ('QQMusicClient', 'NeteaseMusicClient')
    if valid and not short_susp:
        song = GoTrack(meta, source, result)
    elif song is None:
        # 指定平台无效/只给试听，或明确是 QQ/网易的百余秒短版：至多找一次完整替补。
        if auto_fallback:
            alt = None
            # 原始会员源不可用时先试其它会员源；原始非会员源若已在前面试过会员源，
            # 这里不再重复搜索，转而走原来的普通替补。
            if active_vip and not pre_vip_attempted:
                alt = _go_find_fallback(meta.get('name'), meta.get('singer'), dur, source,
                                        short_primary=short_susp, sources=active_vip,
                                        active_vip=active_vip)
            if alt is not None:
                song, hit_source = alt, alt.source
                with _GO_Q_LOCK:
                    _GO_SCHED['fallback_hits'] += 1
                    if short_susp:
                        _GO_SCHED['short_fallbacks'] += 1
            if song is None:
                alt = _go_find_fallback(meta.get('name'), meta.get('singer'), dur, source,
                                        short_primary=short_susp)
                if alt is not None:
                    song, hit_source = alt, alt.source
                    with _GO_Q_LOCK:
                        _GO_SCHED['fallback_hits'] += 1
                        if short_susp:
                            _GO_SCHED['short_fallbacks'] += 1
        if song is None and valid and explicit:
            # 替补没找到时，完整的短版仍可播放，但明确标 shortVersion；不谎称完整原曲。
            song = GoTrack(meta, source, result)
    else:
        # 非会员源直接命中会员替补时，计入既有替补命中诊断。
        with _GO_Q_LOCK:
            _GO_SCHED['fallback_hits'] += 1
    if song is None:
        if native_failure and not valid:
            reason = _qq_playback.failure_text(native_failure)
        else:
            reason = '平台只返回较短版本，点播时再确认完整音频' if (valid and not explicit) else _go_reason_text(result, label)
        _go_mark_failed(sid, explicit, reason)
        return None
    try:
        fresh = song_to_item(song, hit_source, sid)
        with ST.lock:
            ST.pending.pop(sid, None)
            item = ST.items.get(sid) or fresh
            item['pending'] = False
            item['defer'] = False
            item.pop('unavailable', None)
            item.pop('resolveError', None)
            out = dict(item)
        with _GO_Q_LOCK:
            _GO_SCHED['resolved'] += 1
            quality_hit = hit_source in active_vip and not (
                hit_source == 'QQMusicClient' and getattr(song, 'native_qq_attempted', False)
                and not getattr(song, 'vip_quality_verified', False))
            if quality_hit:
                _GO_SCHED['vip_hits'] = int(_GO_SCHED.get('vip_hits') or 0) + 1
            _GO_SCHED['last'] = f'{sid}: {hit_source} {song.ext}'
        log(f'  go resolved {sid}: {SOURCE_LABELS.get(hit_source, hit_source)} {song.ext} {song.file_size}'
            + (' [fallback]' if hit_source != source else '')
            + (' [vip-source]' if quality_hit else '')
            + (f' [{song.quality_label}]' if getattr(song, 'quality_label', '') else ''))
        return out
    except Exception as err:
        log(f'  go apply resolution {sid} failed: {type(err).__name__}')
        _go_mark_failed(sid, explicit, '音频信息写入失败，请重试')
        return None


def nc_resolve(sid, allow_slow=True):
    if GO_ENABLED:
        _go_enqueue_resolve([sid], explicit=bool(allow_slow))
        if allow_slow:
            _go_wait_resolved(sid, timeout=4.0)
        with ST.lock:
            return ST.items.get(sid)
    '''同一条 sid 同一时间只解析一次; 重复调用直接返回当前状态(前端会自己轮询)'''
    with ST.lock:
        if sid in ST.resolving:
            return ST.items.get(sid)
        ST.resolving.add(sid)
    try:
        return _nc_resolve_inner(sid, allow_slow)
    finally:
        with ST.lock:
            ST.resolving.discard(sid)


def _nc_resolve_inner(sid, allow_slow=True):
    '''把一条 pending 解析成可播放/可下载；同一个 sid 原地升级。
    allow_slow=False: 只走官方快速通道（批量预解析用），失败的标 defer 等用户点播，
    meta 留在 ST.pending 里，所以点 ▶ / 下载时会自动重试慢通道。'''
    with ST.lock:
        pend = ST.pending.get(sid)
        if pend is None:
            return ST.items.get(sid)
        source, meta = pend.get('source') or 'NeteaseMusicClient', pend.get('meta') or {}
    log(f'  resolve start {sid} allow_slow={allow_slow} via {threading.current_thread().name}')
    song = None
    hit_src = ''                                     # 跨音源替补命中时记下它来自哪个音源
    try:
        client = build_client(source, _reco_size())
    except Exception as err:
        log(f'  resolve client failed: {err}')
        client = None
    if client is not None:
        try:
            song = client._parsewithofficialapiv1(search_result=meta, song_info_flac=None, request_overrides={})
        except Exception as err:
            log(f'  official parse failed {sid}: {err}')
        if _is_kugou_preview_song(song):
            log(f'  resolve {sid}: 酷狗官方接口只交付试听, 不计为可播版本')
            song = None
        if not getattr(song, 'with_valid_download_url', False) and allow_slow:
            # 先跨音源找一个同名同歌手的可播版本(快), 实在没有再走第三方慢通道(单曲 ~25s)
            hit = None
            with ST.lock:
                cur = dict(ST.items.get(sid) or {})
            if cur.get('name'):
                with suppress(Exception):
                    hit = _cross_source_resolve(sid, cur, source)
            if hit:
                song, hit_src = hit
            else:
                # 第三方慢通道(单曲曾经 25s+, 有时拖到两分钟): 给个硬预算, 超时就当这首没直链,
                # 让界面快点给出"点播/无直链"的结论, 而不是一直转圈
                def _slow():
                    # [第11轮] 官方解析不到不等于没救: QQ 的会员原曲、网易的 VIP 曲在
                    # 上游"全链"里要排在十几个已失效/超时(20s)的解析站之后才能轮到能用的那个。
                    # 这里把实测可用的两个解析器提前单独试, 成功就立刻返回(实测 0.4~5s)。
                    preferred = {
                        'QQMusicClient': ('_parsewithcyapi',),
                        'NeteaseMusicClient': ('_parsewithjfjtapi',),
                    }.get(source, ())
                    for fn_name in preferred:
                        try:
                            candidate = getattr(client, fn_name)(search_result=meta, request_overrides={})
                            if getattr(candidate, 'with_valid_download_url', False):
                                return candidate
                        except Exception:
                            pass
                    return client._parsewiththirdpartapis(search_result=meta, request_overrides={})
                song = _with_timeout(_slow, SLOW_PARSE_BUDGET)
    if _is_kugou_preview_song(song):
        log(f'  resolve {sid}: 丢弃酷狗返回的试听片段')
        song = None
    if not getattr(song, 'with_valid_download_url', False):
        with ST.lock:
            item = ST.items.get(sid)
            if allow_slow:
                ST.pending.pop(sid, None)
                if item is not None:
                    item['pending'] = False
                    item['defer'] = False
                    item['unavailable'] = True
            elif item is not None:
                item['pending'] = False
                item['defer'] = True
        return None
    fresh = song_to_item(song, hit_src or getattr(song, 'source', '') or source, sid)   # 原地升级, 同一个 dict
    log(f'  resolve done {sid} -> {fresh.get("sourceLabel")} {fresh.get("ext")} {fresh.get("size")}')
    with ST.lock:
        ST.pending.pop(sid, None)
        item = ST.items.get(sid) or fresh
        item['pending'] = False
        item['defer'] = False
        item.pop('unavailable', None)
    return item


# ---------------------------------------------------------------- 搜索 (多关键词)
def _trim_jobs():
    if len(ST.jobs) > 40:
        for k in sorted(ST.jobs, key=lambda k: ST.jobs[k]['started'])[:-24]:
            ST.jobs.pop(k, None)


# ---------------------------------------------------------------- 第11轮: 三源"元数据优先"快搜
# 根因不是 App 没发搜索请求, 而是 musicdl.search() 把"搜索"和"逐首试解析直链"绑在一起:
# QQ 原始搜索接口会随机连续返回空 item_song, 网易/酷狗又要对每首歌串行试几十个坏掉的解析站,
# 于是 App 要等 1~4 分钟, 且大量本来平台搜到的歌被 with_valid_download_url 过滤掉。
# 现在主搜索只取平台原始元数据(实测 <1s/源), 全部先展示为"解析中"; 可视区与点播再按需解析。
FAST_META_SOURCES = ('QQMusicClient', 'NeteaseMusicClient', 'KugouMusicClient')
QQ_META_TRIES = 14
KG_META_TRIES = 3
FAST_META_CACHE_TTL = 300
FAST_META_CACHE_MAX = 200
FAST_META_CACHE = {}                         # (source, 关键词规范化, size) -> (写入时间, 原始 rows)
FAST_META_CACHE_LOCK = threading.Lock()
FAST_META_LOCKS = {}                         # 同一个 key 并发搜索只让一个线程去上游, 其余等它写缓存


def _fast_meta_key(source, keyword, size):
    norm = re.sub(r'\s+', ' ', str(keyword or '')).strip().casefold()
    return (source, norm, int(size or 10))


def _fast_meta_lock(key):
    with FAST_META_CACHE_LOCK:
        lock = FAST_META_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            FAST_META_LOCKS[key] = lock
        return lock


def _fast_meta_cache_get(key):
    with FAST_META_CACHE_LOCK:
        entry = FAST_META_CACHE.get(key)
        if not entry:
            return None
        ts, rows = entry
        if time.time() - ts > FAST_META_CACHE_TTL:
            FAST_META_CACHE.pop(key, None)
            return None
        return copy.deepcopy(rows)


def _fast_meta_cache_put(key, rows):
    now = time.time()
    with FAST_META_CACHE_LOCK:
        for old_key in [k for k, (ts, _) in FAST_META_CACHE.items() if now - ts > FAST_META_CACHE_TTL]:
            FAST_META_CACHE.pop(old_key, None)
        while len(FAST_META_CACHE) >= FAST_META_CACHE_MAX and FAST_META_CACHE:
            FAST_META_CACHE.pop(next(iter(FAST_META_CACHE)))
        FAST_META_CACHE[key] = (now, copy.deepcopy(rows))


def _qq_meta_rows_once(client, keyword, size):
    rows = []
    pcode = None
    for entry in (client._constructsearchurls(keyword) or []):
        if not isinstance(entry, dict):
            continue
        meta = dict(entry)
        url = meta.pop('url', '')
        meta.pop('page_no', None)
        if not url:
            continue
        resp = client.post(url, **meta)
        resp.raise_for_status()
        payload = resp2json(resp=resp)
        node = payload.get('music.search.SearchCgiService.DoSearchForQQMusicMobile') if isinstance(payload, dict) else None
        if isinstance(node, dict) and pcode is None:
            pcode = node.get('code')
        batch = safeextractfromdict(payload, ['music.search.SearchCgiService.DoSearchForQQMusicMobile', 'data', 'body', 'item_song'], None)
        if isinstance(batch, list):
            rows.extend(r for r in batch if isinstance(r, dict))
        if len(rows) >= size:
            break
    return rows[:size], pcode


def _qq_meta_rows(keyword, size, diag):
    last = ''
    for attempt in range(1, QQ_META_TRIES + 1):
        try:
            client = build_client('QQMusicClient', size)
            rows, code = _qq_meta_rows_once(client, keyword, size)
            if rows:
                diag['meta_attempts'] = attempt
                return rows
            last = 'empty' if code in (None, 0, '0') else f'code={code}'
        except Exception as err:
            last = type(err).__name__
            code = None
        # 实测 QQ 连续约 20 次后会短时返回 code=2001(约 5s 恢复); 这时不要再每 0.5s 敲一次,
        # 留出 2s 冷却。普通 code=0 的空结果则快速换新 searchid 重试。
        if code not in (None, 0, '0'):
            time.sleep(2.0)
        else:
            time.sleep(min(0.18 + 0.1 * attempt, 0.6))
    diag['meta_attempts'] = QQ_META_TRIES
    diag['meta_error'] = last or 'empty'
    log(f'  QQMusicClient meta: {QQ_META_TRIES} 次都未取到原始结果 ({last or "empty"})')
    return []


def _nc_meta_rows_cloud_once(client, keyword, size):
    raw = []
    for entry in (client._constructsearchurls(keyword, rule={'limit': int(size)}) or []):
        if not isinstance(entry, dict):
            continue
        meta = dict(entry)
        url = meta.pop('url', '')
        meta.pop('page', None)
        if not url:
            continue
        resp = client.post(url, **meta)
        resp.raise_for_status()
        batch = safeextractfromdict(resp2json(resp=resp), ['result', 'songs'], None)
        if isinstance(batch, list):
            raw.extend(r for r in batch if isinstance(r, dict))
        if len(raw) >= size:
            break
    return raw[:size]


def _nc_meta_rows(keyword, size, diag):
    last = ''
    # [第11轮调序] 优先走 musicdl 网易客户端自己的云搜索原始接口(实测 0.3s, 排名稳定):
    # 先前的 /api/search/get/web 单次很快, 但连续搜几次后会连续空响应, 4 次重试反而更慢。
    for attempt in range(1, 3):
        try:
            client = build_client('NeteaseMusicClient', size)
            raw = _nc_meta_rows_cloud_once(client, keyword, size)
            rows = []
            for item in raw:
                meta = nc_song_to_meta(item)
                if isinstance(meta, dict) and meta.get('id') and meta.get('name'):
                    rows.append(meta)
            if rows:
                diag['meta_attempts'] = attempt
                diag['meta_api'] = 'cloudsearch'
                return rows
            last = 'empty'
        except Exception as err:
            last = type(err).__name__
        time.sleep(0.2 * attempt)
    # 云搜索连续异常时再用现有秒开引擎的 /api/search/get/web(仍只取元数据, 不解析直链)。
    for attempt in range(1, 3):
        try:
            rows = netease_search_songs(keyword, limit=size) or []
            if rows:
                diag['meta_attempts'] = 2 + attempt
                diag['meta_fallback'] = 'searchweb'
                return rows[:size]
            last = 'empty'
        except Exception as err:
            last = type(err).__name__
        time.sleep(0.15 * attempt)
    diag['meta_attempts'] = 4
    diag['meta_error'] = last or 'empty'
    log(f'  NeteaseMusicClient meta: 云搜索与快接口均未取到原始结果 ({last or "empty"})')
    return []


def _kugou_meta_rows_once(client, keyword, size):
    rows = []
    for url in (client._constructsearchurls(keyword) or []):
        resp = client.get(url)
        resp.raise_for_status()
        batch = safeextractfromdict(resp2json(resp=resp), ['data', 'lists'], None)
        if isinstance(batch, list):
            rows.extend(r for r in batch if isinstance(r, dict))
        if len(rows) >= size:
            break
    return rows[:size]


def _kugou_meta_rows(keyword, size, diag):
    last = ''
    for attempt in range(1, KG_META_TRIES + 1):
        try:
            client = build_client('KugouMusicClient', size)
            rows = _kugou_meta_rows_once(client, keyword, size)
            if rows:
                diag['meta_attempts'] = attempt
                return rows
            last = 'empty'
        except Exception as err:
            last = type(err).__name__
        time.sleep(0.15 * attempt)
    diag['meta_attempts'] = KG_META_TRIES
    diag['meta_error'] = last or 'empty'
    log(f'  KugouMusicClient meta: {KG_META_TRIES} 次都未取到原始结果 ({last or "empty"})')
    return []


def _qq_meta_song(row, source='QQMusicClient'):
    mid = str(row.get('mid') or row.get('songmid') or '')
    name = row.get('title') or row.get('songname') or row.get('name')
    singer_rows = row.get('singer') or []
    singers = ', '.join(s.get('name') for s in singer_rows if isinstance(s, dict) and s.get('name'))
    album = safeextractfromdict(row, ['album', 'title'], None) or row.get('albumname')
    album_mid = safeextractfromdict(row, ['album', 'mid'], None) or row.get('albummid')
    try:
        duration_s = float(row.get('interval') or 0)
    except Exception:
        duration_s = 0.0
    if not clean_text(name) or not mid:
        return None
    cover = f'https://y.gtimg.cn/music/photo_new/T002R800x800M000{album_mid}.jpg' if album_mid else ''
    song = SongInfo(
        raw_data={'search': row, 'download': {}, 'lyric': {}}, source=source,
        song_name=legalizestring(name), singers=legalizestring(singers), album=legalizestring(album),
        identifier=mid, duration_s=duration_s, duration=SongInfoUtils.seconds2hms(duration_s),
        cover_url=cover,
    )
    song._meta_only = True
    return song


def _nc_meta_search_song(meta, source='NeteaseMusicClient'):
    song_id = meta.get('id')
    name = meta.get('name')
    singers = ', '.join(a.get('name') for a in (meta.get('ar') or []) if isinstance(a, dict) and a.get('name'))
    album = safeextractfromdict(meta, ['al', 'name'], None)
    try:
        duration_s = float(meta.get('dt') or 0) / 1000.0
    except Exception:
        duration_s = 0.0
    if not clean_text(name) or not song_id:
        return None
    song = SongInfo(
        raw_data={'search': meta, 'download': {}, 'lyric': {}}, source=source,
        song_name=legalizestring(name), singers=legalizestring(singers), album=legalizestring(album),
        identifier=str(song_id), duration_s=duration_s, duration=SongInfoUtils.seconds2hms(duration_s),
        cover_url=safeextractfromdict(meta, ['al', 'picUrl'], None),
    )
    song._meta_only = True
    return song


def _fast_meta_songs(source, keyword, size, diag):
    '''只取平台搜索第一页原始条目并转成展示用 SongInfo; 不发逐首直链解析请求。'''
    size = max(1, int(size or 10))
    if diag is None:
        diag = {}
    if source == 'QQMusicClient':
        build = _qq_meta_song
    elif source == 'NeteaseMusicClient':
        build = _nc_meta_search_song
    elif source == 'KugouMusicClient':
        build = _kugou_meta_song
    else:
        return []
    key = _fast_meta_key(source, keyword, size)
    with _fast_meta_lock(key):
        rows = _fast_meta_cache_get(key)
        if rows is not None:
            diag['meta_cache'] = 'hit'
            diag['meta_attempts'] = 0
        else:
            diag['meta_cache'] = 'miss'
            try:
                if source == 'QQMusicClient':
                    rows = _qq_meta_rows(keyword, size, diag)
                elif source == 'NeteaseMusicClient':
                    rows = _nc_meta_rows(keyword, size, diag)
                else:
                    rows = _kugou_meta_rows(keyword, size, diag)
            except Exception as err:
                diag['meta_error'] = f'{type(err).__name__}: {str(err)[:120]}'
                log(f'  {source} fast-meta failed: {type(err).__name__}')
                rows = []
            if rows:
                _fast_meta_cache_put(key, rows)
    out, seen, dropped, preview_dropped = [], set(), 0, 0
    for row in rows:
        if source == 'KugouMusicClient' and _kg_meta_is_preview(row):
            dropped += 1
            preview_dropped += 1
            continue
        try:
            song = build(row, source)
        except Exception:
            song = None
        if song is None:
            dropped += 1
            continue
        ident = str(getattr(song, 'identifier', '') or '').upper()
        if not ident:
            ident = f"{getattr(song, 'song_name', '')}|{getattr(song, 'singers', '')}|{getattr(song, 'duration_s', 0)}"
        if ident in seen:
            continue
        seen.add(ident)
        song._rank = len(out)
        out.append(song)
    diag.update({'meta_mode': 'fast', 'meta_raw': len(rows), 'meta_built': len(out), 'meta_drop': dropped})
    if preview_dropped:
        diag['meta_preview_drop'] = preview_dropped
    return out


def _kugou_meta_page(client, keyword):
    '''照抄 KugouMusicClient._search 的取数方式: 自己构造搜索 URL, 走 client 自己的 get/headers/cookies, 只取第一页'''
    return _kugou_meta_rows_once(client, keyword, 10)


def _kugou_meta_song(search_result, source):
    '''一条酷狗原始搜索结果 -> SongInfo。字段名逐字照抄 kugou.py 自己解析 search_result 时读的那些键,
    一个不新造; 缺字段就给空(缺失字段下面 duration 也兜了 0), 认不出来的返回 None'''
    hash_ = search_result.get('hash') or search_result.get('FileHash') or ''
    name = (search_result.get('songname') or search_result.get('SongName') or search_result.get('songname_original')
            or search_result.get('OriSongName') or search_result.get('filename') or search_result.get('FileName')
            or search_result.get('name') or search_result.get('Name'))
    singers = (search_result.get('singername') or search_result.get('SingerName')
               or ', '.join([s.get('name') for s in (search_result.get('singerinfo') or search_result.get('Singers') or [])
                             if isinstance(s, dict) and s.get('name')]))
    album = (search_result.get('album_name') or search_result.get('AlbumName')
             or safeextractfromdict(search_result, ['albuminfo', 'name'], None))
    try:
        duration_s = float(search_result.get('duration') or search_result.get('Duration') or 0) or (float(search_result.get('timelen') or 0) / 1000)
    except Exception:
        duration_s = 0.0
    if not clean_text(name) and not clean_text(hash_):
        return None                              # 名字和标识都没有: 不知道这是哪首歌, 不摆上桌
    song = SongInfo(
        raw_data={'search': search_result, 'download': {}, 'lyric': {}}, source=source,
        song_name=legalizestring(name), singers=legalizestring(singers), album=legalizestring(album),
        identifier=hash_, duration_s=duration_s, duration=SongInfoUtils.seconds2hms(duration_s),
        cover_url=(safeextractfromdict(search_result, ['trans_param', 'union_cover'], None)
                   or search_result.get('cover_url') or search_result.get('Image')),
    )
    if isinstance(song.cover_url, str) and '{size}' in song.cover_url:
        song.cover_url = song.cover_url.format(size=300)
    song._meta_only = True                       # 见 song_to_item: 这个标记 = 只有原始元数据, 待按需解析直链
    return song


# 无直链元数据通道: 源名 -> (取第一页原始结果, 原始结果 -> SongInfo)
META_SEARCH_SOURCES = {'KugouMusicClient': (_kugou_meta_page, _kugou_meta_song)}


def _meta_search_songs(source, keyword, client, diag):
    '''补回"平台搜到、但拿不到可用直链"的歌(只补元数据, 不构造任何地址)。
    配置 search_keep_unplayable=false 或这个源没适配 -> 返回 None: 连请求都不发, diag 里也不留字段,
    与旧行为完全一致。任何异常都退回旧行为(返回 []), 并把失败原因写进 diag'''
    conf = META_SEARCH_SOURCES.get(source)
    if client is None or conf is None or not CONFIG.get('search_keep_unplayable', True):
        return None
    fetch, build = conf
    try:
        rows = fetch(client, keyword) or []
    except Exception as err:
        diag['meta_raw'] = 0
        diag['meta_extra'] = 0
        diag['meta_drop'] = 0
        diag['meta_error'] = f'{type(err).__name__}: {err}'
        log(f'  {source} meta 通道取数失败, 这次只保留有直链的歌: {err}')
        return []
    out, seen, dropped = [], set(), 0
    for row in rows:
        try:
            song = build(row, source)
        except Exception as err:
            song = None
            diag['meta_error'] = f'{type(err).__name__}: {err}'
        if song is None:
            dropped += 1
            continue
        if song.identifier in seen:              # 同一页里重复的看一眼就够
            continue
        seen.add(song.identifier)
        out.append(song)
    diag['meta_raw'] = len(rows)
    diag['meta_drop'] = dropped
    diag['meta_extra'] = len(out)
    return out


def _raw_search(source, keyword, size, with_meta=False, diag=None):
    if GO_ENABLED:
        return _go_search_raw(source, keyword, size, diag=diag)
    # [第11轮修] App 主搜索走元数据优先快搜; 不再调用 musicdl.search() 的"逐首解析成功才返回"。
    # 保留 with_meta=False 的旧通道给榜单/补全等非主搜索调用; 每次仍新建客户端(第10轮修的复用问题)。
    # 酷狗不论入口都先拿原始元数据: 库的旧 search() 会把 30 秒试听目录当成已解析歌曲直接交上来,
    # 绕过统一的试听判定。先挂 pending, 由点播解析统一校验/换源/标明无完整版。
    if source in FAST_META_SOURCES and CONFIG.get('search_fast_meta', True) and musicdl_mod and (
            with_meta or source == 'KugouMusicClient'):
        return _fast_meta_songs(source, keyword, size, diag)
    # [第10轮修] 旧通道每次新造客户端, 避免 QQ 实例第二次 search 稳定返回 0 的复用缺陷。
    client = build_client(source, size)
    raw = client.search(keyword=keyword)
    if isinstance(raw, dict):                      # MusicClient 包装层返回 {source: [...]}
        items = [it for it in (raw.get(source) or []) if it is not None]
    elif isinstance(raw, list):                    # 单音源客户端直接返回 list[SongInfo]
        items = [it for it in raw if it is not None]
    else:
        items = []
    if with_meta and musicdl_mod:
        box = diag if diag is not None else {}
        extra = _meta_search_songs(source, keyword, client, box)
        if extra:
            # 库自己已经给出的那些歌(有直链的)按"这个源自己的歌曲标识"排掉, 剩下的才是被库丢掉的
            have = {clean_text(getattr(it, 'identifier', '')).upper() for it in items}
            extra = [s for s in extra if clean_text(getattr(s, 'identifier', '')).upper() not in have]
            box['meta_dup'] = box.get('meta_extra', 0) - len(extra)
            items = items + extra
        elif extra is not None:
            box.setdefault('meta_dup', 0)          # 通道跑了但一条都没补到(或取数失败), 数字写清楚
    # rank: 库返回的顺序就是平台搜索结果的顺序(库只把没拿到有效直链的行滤掉, 不重排),
    # 元数据通道补回的行按平台第一页的原始顺序接在后面 —— 统一定义成"本源本次返回列表的 0 基下标"
    for i, it in enumerate(items):
        try:
            it._rank = i
        except Exception:
            pass
    return items


# ---------------------------------------------------------------- 播放器手动选源
# 只用于「当前正在播放的歌曲」：保留原播放条目的 sid 不动，另建一个只供音频流代理的会话。
# 这样选源不会改写搜索结果/歌单，也不会影响歌词、喜欢和下载使用的那条原始记录。
PLAYBACK_SOURCE_POOL = (
    'QQMusicClient', 'NeteaseMusicClient', 'KugouMusicClient',
    'KuwoMusicClient', 'MiguMusicClient',
)
MANUAL_SOURCE_CACHE = {}
MANUAL_SOURCE_LOCK = threading.Lock()
MANUAL_SOURCE_CACHE_TTL = 180


def playback_source_catalog():
    known = set(all_sources())
    return [{'id': src, 'label': SOURCE_LABELS.get(src, src)}
            for src in PLAYBACK_SOURCE_POOL if src in known]


def _manual_source_valid(song, dur=0):
    if not song or not getattr(song, 'with_valid_download_url', False):
        return False
    if _is_kugou_preview_song(song, dur):
        return False
    if not _http_alive(getattr(song, 'download_url', None)):
        return False
    try:
        got = float(getattr(song, 'duration_s', 0) or 0)
    except Exception:
        got = 0
    # 同名同歌手的候选按当前曲目时长排序；差得特别多的不拿来顶替，避免误播现场/翻唱版。
    return not (dur and got and abs(dur - got) > 12)


def _manual_source_slow(client, source, meta):
    '''选定平台后，官方解析拿不到直链时的平台内慢通道；绝不在这里悄悄换到别的平台。'''
    preferred = {
        'QQMusicClient': ('_parsewithcyapi',),
        'NeteaseMusicClient': ('_parsewithjfjtapi',),
    }.get(source, ())
    for fn_name in preferred:
        try:
            candidate = getattr(client, fn_name)(search_result=meta, request_overrides={})
            if getattr(candidate, 'with_valid_download_url', False):
                return candidate
        except Exception:
            pass
    try:
        return client._parsewiththirdpartapis(search_result=meta, request_overrides={})
    except Exception:
        return None


def _manual_source_matches(song, name, singer):
    '''手动选源时允许平台把歌手写成别名/补充说明，例如 买辣椒也用券 -> 冯沁苑(买辣椒也用券)。
    歌名仍要求归一化后完全一致；歌手至少有一方能包含另一方，避免拿同名翻唱顶替。'''
    if norm_name(getattr(song, 'song_name', '')) != norm_name(name):
        return False
    want = main_singer(singer)
    got = main_singer(getattr(song, 'singers', ''))
    if not want or not got:
        return True
    if want == got:
        return True
    shorter, longer = sorted((want, got), key=len)
    return len(shorter) >= 2 and shorter in longer


def _go_manual_playback_song(source, name, singer, duration_s=0, log_result=True):
    """用户手动指定平台：只查该平台；不跨源、不把试听或时长明显不同的版本当原曲。"""
    try:
        dur = float(duration_s or 0)
    except Exception:
        dur = 0.0
    key = item_key(name, singer)
    # 手动指定平台仍然只在本平台内选源，但若该平台已确认有会员权益，同一次
    # inspect/取流要请求账号实际可用的最高档，不能继续固化到普通默认音质缓存。
    active_vip = _go_vip_active()
    quality_tag = VIP_QUALITY if source in active_vip else ''
    cache_key = (source, key, int(round(dur / 3.0)) if dur else 0, quality_tag)
    with MANUAL_SOURCE_LOCK:
        hit = MANUAL_SOURCE_CACHE.get(cache_key)
        if hit and time.time() - hit[0] < MANUAL_SOURCE_CACHE_TTL:
            return hit[1]
        if hit:
            MANUAL_SOURCE_CACHE.pop(cache_key, None)
    label = SOURCE_LABELS.get(source, source)
    first = re.split(r'[、,，/&;；]', singer)[0].strip() if singer else ''
    kw = f'{name} {first}'.strip()
    started = time.time()
    try:
        rows = _go_backend().search(source, kw, 8)
    except Exception as err:
        log(f'  playback-source {label}: 搜索失败 {type(err).__name__}')
        return None
    matches = [r for r in rows if _go_candidate_matches(r, name, singer)]
    if not matches:
        if log_result:
            log(f'  playback-source {label}: 没有同名同歌手候选')
        return None
    matches.sort(key=lambda r: abs(dur - float(r.get('durationS') or 0)) if dur and r.get('durationS') else 1e9)
    chosen = None
    for cand in matches[:4]:
        got_dur = float(cand.get('durationS') or 0)
        if dur and got_dur:
            if dur <= 150:
                # 当前若是百余秒短版，允许手动选到同歌同歌手、明显更长的完整录音；同长短版也接受。
                if abs(dur - got_dur) > 12 and not (got_dur >= 150 and got_dur >= dur + 30):
                    continue
            elif abs(dur - got_dur) > 12:
                continue
        try:
            cand = _go_with_vip_quality(cand, source, active_vip)
            res, _native = _go_inspect_source(source, cand, active_vip)
        except Exception as err:
            log(f'  playback-source {label}: 解析失败 {type(err).__name__}')
            continue
        if not res.get('valid') or res.get('preview_only'):
            continue
        if res.get('size_bytes') and res.get('size_bytes') < 180 * 1024:
            continue
        chosen = GoTrack(cand, source, res)
        break
    if chosen is None:
        if log_result:
            log(f'  playback-source {label}: {len(matches)} 个同名候选无可播放完整版本 ({time.time() - started:.1f}s)')
        return None
    with MANUAL_SOURCE_LOCK:
        MANUAL_SOURCE_CACHE[cache_key] = (time.time(), chosen)
    if log_result:
        log(f'  playback-source {label}: -> {chosen.ext} {chosen.file_size_bytes} B ({time.time() - started:.1f}s)'
            + (f' [{chosen.quality_label}]' if chosen.quality_label else ''))
    return chosen


def _manual_playback_song(source, name, singer, duration_s=0, log_result=True):
    '''只在用户指定的平台里找同名同歌手且真能取到音频的版本。
    返回 SongInfo 或 None，不改当前播放状态。'''
    source = clean_text(source)
    name = clean_text(name)
    singer = clean_text(singer)
    if source not in {s['id'] for s in playback_source_catalog()} or not name:
        return None
    if GO_ENABLED:
        return _go_manual_playback_song(source, name, singer, duration_s, log_result=log_result)
    key = item_key(name, singer)
    if not key[0]:
        return None
    try:
        dur = float(duration_s or 0)
    except Exception:
        dur = 0.0
    cache_key = (source, key, int(round(dur / 3.0)) if dur else 0)
    now = time.time()
    with MANUAL_SOURCE_LOCK:
        hit = MANUAL_SOURCE_CACHE.get(cache_key)
        if hit and now - hit[0] < MANUAL_SOURCE_CACHE_TTL:
            return hit[1]
        if hit:
            MANUAL_SOURCE_CACHE.pop(cache_key, None)

    started = time.time()
    label = SOURCE_LABELS.get(source, source)
    first = re.split(r'[、,，/&;；]', singer)[0].strip() if singer else ''
    kw = f'{name} {first}'.strip()
    fast = source in FAST_META_SOURCES and CONFIG.get('search_fast_meta', True) and musicdl_mod
    try:
        songs = _fast_meta_songs(source, kw, 5, {}) if fast else _raw_search(source, kw, 5)
    except Exception as err:
        log(f'  playback-source {label}: 搜索失败 {err}')
        return None
    matches = [s for s in songs if _manual_source_matches(s, name, singer)]
    if not matches:
        log(f'  playback-source {label}: 没有同名同歌手候选 {name!r} / {singer!r}')
        return None

    def distance(song):
        try:
            got = float(getattr(song, 'duration_s', 0) or 0)
        except Exception:
            got = 0.0
        return abs(dur - got) if dur and got else 1e9

    # 时长只用于同名的多个录音之间排序；同分钟时保留平台搜索顺序。
    matches = sorted(matches, key=distance)
    chosen = None
    client = None
    if fast:
        metas = []
        for raw in matches[:4]:
            raw_data = getattr(raw, 'raw_data', None) or {}
            meta = raw_data.get('search') if isinstance(raw_data, dict) else None
            if isinstance(meta, dict):
                metas.append(meta)
        if metas:
            try:
                client = build_client(source, _reco_size())
            except Exception:
                client = None
        # 先逐个试平台的官方解析（快且通常给出原版音质），命中后立即收手。
        if client is not None:
            for meta in metas[:4]:
                try:
                    candidate = client._parsewithofficialapiv1(
                        search_result=meta, song_info_flac=None, request_overrides={})
                except Exception:
                    candidate = None
                if _manual_source_valid(candidate, dur):
                    chosen = candidate
                    break
        # 官方没有直链（典型情况是会员曲），只在这一个平台内补走慢通道。
        if chosen is None and client is not None:
            for meta in metas[:2]:
                candidate = _with_timeout(
                    lambda m=meta: _manual_source_slow(client, source, m), SLOW_PARSE_BUDGET)
                if _manual_source_valid(candidate, dur):
                    chosen = candidate
                    break
    else:
        # 酷我/咪咕等旧通道返回的已带直链候选；同样只认同名同歌手并且实际能取流的那一个。
        for raw in matches[:4]:
            if _manual_source_valid(raw, dur):
                chosen = raw
                break

    if chosen is None:
        if log_result:
            log(f'  playback-source {label}: {len(matches)} 个同名候选均无可播直链 ({time.time() - started:.1f}s)')
        return None
    with MANUAL_SOURCE_LOCK:
        MANUAL_SOURCE_CACHE[cache_key] = (time.time(), chosen)
    if log_result:
        log(f'  playback-source {label}: {name!r} -> {getattr(chosen, "ext", "")} '
            f'{getattr(chosen, "file_size_bytes", 0)} B ({time.time() - started:.1f}s)')
    return chosen


def manual_playback_result(source, name, singer, duration_s=0):
    '''为当前播放器的指定源建立独立流会话；返回可直接交给前端的快照。'''
    source = clean_text(source)
    name = clean_text(name)
    singer = clean_text(singer)
    catalog = {s['id']: s['label'] for s in playback_source_catalog()}
    if source not in catalog:
        return {'ok': False, 'error': '这个播放源当前没有启用'}
    if not name:
        return {'ok': False, 'error': '当前歌曲缺少标题，换一首试试'}
    song = _manual_playback_song(source, name, singer, duration_s)
    if song is None:
        return {'ok': False, 'source': source, 'sourceLabel': catalog[source],
                'error': f'{catalog[source]}暂时没有找到这首的可播放版本'}
    pid = nextid('p')
    item = song_to_item(song, source, pid)
    if not item.get('stream'):
        return {'ok': False, 'source': source, 'sourceLabel': catalog[source],
                'error': f'{catalog[source]}返回的地址不可播放'}
    return {
        'ok': True, 'streamSid': pid, 'streamUrl': f'/api/stream?sid={pid}',
        'source': source, 'sourceLabel': item.get('sourceLabel') or catalog[source],
        'ext': item.get('ext') or '', 'lossless': bool(item.get('lossless')),
        'size': item.get('size') or '', 'sizeBytes': item.get('sizeBytes') or 0,
        'coverUrl': item.get('coverUrl') or '',
    }


def start_multi_search(units, kind='reco', label='', note=''):
    '''units: [(source, keyword, size), ...] 一个关键词一个音源, 按到达顺序增量出结果'''
    jid = nextid('j')
    job = {'jid': jid, 'keyword': label, 'label': label, 'kind': kind, 'done': False, 'results': [],
           'progress': {}, 'error': '', 'note': note, 'exclude': local_name_keys(), 'started': time.time()}
    with ST.lock:
        ST.jobs[jid] = job
        _trim_jobs()
    valid, started = set(all_sources()), 0
    for src, kw, size in units:
        if src not in valid:
            continue
        key = f'{src}|{kw}'
        job['progress'][key] = 'running'
        threading.Thread(target=_search_unit, args=(job, key, src, kw, size), daemon=True).start()
        started += 1
    if not started:
        job['done'] = True
        return jid
    threading.Thread(target=_search_watchdog, args=(job,), daemon=True).start()
    log(f'{kind} {label!r} units={started}')
    return jid


def _search_unit(job, key, source, keyword, size):
    try:
        songs = _raw_search(source, keyword, size)
        added = 0
        with ST.lock:
            if 'index' not in job:
                job['index'] = {}
                for i, r in enumerate(job['results']):
                    job['index'][item_key(r.get('name'), r.get('singer'))] = i
            for song in songs:
                name, singer = getattr(song, 'song_name', '') or '', getattr(song, 'singers', '') or ''
                if norm_name(name) in job.get('exclude', ()):
                    continue
                item = song_to_item(song, source)
                if merge_unique(job['results'], job['index'], item):
                    added += 1
        job['progress'][key] = 'ok' if added else 'empty'
    except Exception as err:
        job['progress'][key] = f'error {err}'
        log(f'  {source}·{keyword} failed: {err}')


# ---------------------------------------------------------------- 歌单 / 榜单
def start_playlist(source, url, label=''):
    jid = nextid('j')
    job = {'jid': jid, 'keyword': label or url, 'label': label or '歌单', 'kind': 'playlist', 'done': False,
           'results': [], 'progress': {source: 'running'}, 'error': '', 'started': time.time(),
           'note': f'逐首解析下载地址，先出前 {PLAYLIST_LIMIT} 首'}
    with ST.lock:
        ST.jobs[jid] = job
        _trim_jobs()
    threading.Thread(target=_playlist_worker, args=(job, source, url), daemon=True).start()
    threading.Thread(target=_search_watchdog, args=(job,), daemon=True).start()
    log(f'playlist {label!r} via {source}')
    return jid


class _PlaylistEnough(Exception):
    """已经攒够前 N 首，收工。"""


def _playlist_worker(job, source, url):
    seen = {}

    def emit(song):
        """解析出一首就立刻上屏，界面能一边解析一边试听。"""
        try:
            item = song_to_item(song, source)
        except Exception:
            return False
        if not item.get('name') or not item.get('stream'):
            return False
        key = item_key(item['name'], item['singer'])
        if key in seen:
            return False
        seen[key] = item
        with ST.lock:
            job['results'].append(item)
        if len(seen) >= PLAYLIST_LIMIT:
            raise _PlaylistEnough()
        return True

    try:
        # 用一次性的客户端实例，打补丁不会污染缓存里的正式客户端
        client = build_client(source, _reco_size()) or get_client(source, _reco_size())
        patched = []
        for name in ('_parsewiththirdpartapis', '_parsewithofficialapiv1', 'parsewithdeps'):
            orig = getattr(client, name, None)
            if not callable(orig):
                continue

            def hook(*args, _orig=orig, **kwargs):
                out = _orig(*args, **kwargs)
                emit(out)
                return out

            try:
                setattr(client, name, hook)
                patched.append(name)
            except Exception:
                pass
        overrides = (CONFIG.get('requests_overrides') or {}).get(source) or {}
        try:
            songs = client.parseplaylist(url, request_overrides=overrides) or []
        except _PlaylistEnough:
            songs = []
        with ST.lock:
            for song in songs:
                if song is None:
                    continue
                try:
                    item = song_to_item(song, source)
                except Exception:
                    continue
                if not item.get('name') or not item.get('stream'):
                    continue
                key = item_key(item['name'], item['singer'])
                if key in seen:
                    continue
                seen[key] = item
                job['results'].append(item)
        job['progress'][source] = 'ok' if seen else 'empty'
        log(f'  playlist parsed: {len(seen)} songs')
    except Exception as err:
        job['progress'][source] = f'error {err}'
        log(f'  playlist failed: {err}')
    finally:
        try:
            for name in patched:
                delattr(client, name)
        except Exception:
            pass


# ---------------------------------------------------------------- 喜欢 / 歌单
PL_PATH = os.path.join(RUNTIME_DIR, 'playlists.json')
PL_LOCK = threading.RLock()
PL_MAX_SONGS = 20000          # 总曲目上限
PL_MAX_LIST = 5000            # 单歌单上限
PL_KEY = 'liked'              # 「我喜欢的音乐」在 lists 里的内部 id
PL = {'version': 1, 'liked': [], 'lists': []}


def song_key(name, singer):
    '''收藏用的去重键: 歌名|第一位歌手(字符串形式, 便于存 json)'''
    n, s = item_key(name, singer)
    return f'{n}|{s}'


def pl_song(obj):
    '''把前端传来的一行/一首歌, 收成一条收藏记录'''
    if not isinstance(obj, dict):
        return None
    name = clean_text(obj.get('name') or obj.get('title'))
    singer = clean_text(obj.get('singer') or obj.get('artist'))
    if not name:
        return None
    cover = clean_text(obj.get('cover') or '')
    if not cover or cover.startswith('/'):
        cover = ''                      # 封面只在是外链时存, 本地文件的封面按 localId 现取
    try:
        dur = int(obj.get('durationS') or 0)
    except Exception:
        dur = 0
    return {
        'k': song_key(name, singer),
        'name': name,
        'singer': singer or '未知歌手',
        'album': clean_text(obj.get('album')),
        'sourceLabel': clean_text(obj.get('sourceLabel') or obj.get('source') or ''),
        'durationS': dur,
        'cover': cover,
        'localId': clean_text(obj.get('localId') or ''),
        'ext': clean_text(obj.get('ext')),
        'lossless': bool(obj.get('lossless')),
    }


def pl_pub(song):
    '''一条收藏记录 -> 前端用的形状(补上可直接用的 coverUrl)'''
    out = dict(song)
    c = clean_text(out.get('cover'))
    if c.startswith('http'):
        out['coverUrl'] = '/api/img?u=' + quote(c, safe='')
    elif out.get('localId'):
        out['coverUrl'] = '/api/coverfile?id=' + quote(out['localId'], safe='')
    else:
        out['coverUrl'] = ''
    out['durText'] = f'{int(out.get("durationS") or 0) // 60}:{int(out.get("durationS") or 0) % 60:02d}'
    return out


def load_playlists():
    global PL
    try:
        if os.path.exists(PL_PATH):
            with open(PL_PATH, encoding='utf-8-sig') as f:
                data = json.load(f)
            if isinstance(data, dict):
                PL = {'version': 1, 'liked': list(data.get('liked') or []), 'lists': list(data.get('lists') or []),
                      'pseq': int(data.get('pseq') or 0)}
    except Exception as err:
        log(f'playlists load failed: {err}')
    # 修历史脏数据: 老版本用内存计数器发 id, 重启后可能跟已存在的歌单撞号(两张单子同一个 id 就串在一起了)
    used = set()
    fixed = 0
    for lst in PL['lists']:
        lid = str(lst.get('id') or '')
        if not lid or lid in used or lid == PL_KEY:
            PL['_seq'] = PL.get('_seq', PL.get('pseq', 0))
            PL['pseq'] = max(int(PL.get('pseq') or 0), PL.get('_seq') or 0) + 1
            lid = 'p%d' % PL['pseq']
            lst['id'] = lid
            fixed += 1
        used.add(lid)
        with suppress(Exception):
            PL['pseq'] = max(int(PL.get('pseq') or 0), int(lid[1:]) if lid[1:].isdigit() else 0)
    PL.pop('_seq', None)
    if fixed:
        log(f'playlists: 修了 {fixed} 个重复/缺失的歌单 id')
        save_playlists()
    log(f'playlists: 喜欢 {len(PL["liked"])} 首 / 自建歌单 {len(PL["lists"])} 张')


def pl_new_id():
    '''歌单 id 用持久计数器发, 重启也不会跟已有的撞号'''
    with PL_LOCK:
        taken = {str(l.get('id')) for l in PL['lists']}
        for _ in range(10000):
            PL['pseq'] = int(PL.get('pseq') or 0) + 1
            lid = 'p%d' % PL['pseq']
            if lid not in taken and lid != PL_KEY:
                return lid
        return f'p{int(time.time())}'


def save_playlists():
    '''原子写: 先写 .tmp 再 replace, 旧的留一份 .bak'''
    with PL_LOCK:
        try:
            os.makedirs(RUNTIME_DIR, exist_ok=True)
            tmp = PL_PATH + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(PL, f, ensure_ascii=False, separators=(',', ':'))
            if os.path.exists(PL_PATH):
                with suppress(Exception):
                    shutil.copy2(PL_PATH, PL_PATH + '.bak')
            os.replace(tmp, PL_PATH)
        except Exception as err:
            log(f'playlists save failed: {err}')


def pl_list_by_id(list_id):
    list_id = str(list_id or '')
    if list_id == PL_KEY:
        return {'id': PL_KEY, 'name': '我喜欢的音乐', 'createdAt': 0, 'songs': PL['liked'], 'builtin': True}
    for lst in PL['lists']:
        if lst.get('id') == list_id:
            return lst
    return None


def pl_total():
    return len(PL['liked']) + sum(len(x.get('songs') or []) for x in PL['lists'])


def pl_overview():
    lists = [{'id': PL_KEY, 'name': '我喜欢的音乐', 'builtin': True, 'n': len(PL['liked']),
              'coverUrl': (pl_pub(PL['liked'][0]).get('coverUrl') if PL['liked'] else ''),
              'createdAt': 0}]
    for lst in PL['lists']:
        songs = lst.get('songs') or []
        lists.append({'id': lst.get('id'), 'name': lst.get('name') or '未命名歌单',
                      'n': len(songs), 'createdAt': lst.get('createdAt') or 0,
                      'coverUrl': (pl_pub(songs[0]).get('coverUrl') if songs else '')})
    with PL_LOCK:
        keys = [s.get('k') for s in PL['liked'] if s.get('k')]
    return {'ok': True, 'lists': lists, 'likedKeys': keys, 'total': pl_total(),
            'likedCount': len(PL['liked']), 'path': PL_PATH}


def pl_add_songs(list_obj, songs, top=False):
    '''往某个歌单里加歌(按 k 去重)。返回新增条数'''
    have = {s.get('k') for s in (list_obj.get('songs') or [])}
    added = 0
    now = int(time.time())
    for s in songs:
        if not s or not s.get('k'):
            continue
        if s['k'] in have:
            continue
        if len(list_obj.get('songs') or []) >= PL_MAX_LIST or pl_total() >= PL_MAX_SONGS:
            break
        rec = dict(s)
        rec['addedAt'] = now
        if top:
            list_obj['songs'].insert(0, rec)
        else:
            list_obj['songs'].append(rec)
        have.add(s['k'])
        added += 1
    return added


def pl_m3u(songs):
    '''导成 m3u8: 本地已下载的写真实路径(拿去别的播放器能放), 网络歌只留标签和封面'''
    with ST.lock:
        by_id = dict(ST.lib_by_id)
    out = ['#EXTM3U']
    for s in songs:
        dur = int(s.get('durationS') or 0)
        artist = s.get('singer') or ''
        out.append(f"#EXTINF:{dur},{artist} - {s.get('name') or ''}")
        if s.get('album'):
            out.append(f"#EXTALB:{s['album']}")
        if s.get('cover'):
            out.append(f"#EXTIMG:{s['cover']}")
        local = by_id.get(s.get('localId') or '')
        if local:
            out.append(local.get('path') or local.get('file') or '')
    return '\n'.join(out) + '\n'


def pl_parse_import(text, fmt=''):
    '''导入 json / m3u 文本 -> [收藏记录]'''
    text = (text or '').strip()
    songs = []
    if text.startswith('{') or text.startswith('[') or 'json' in (fmt or ''):
        try:
            data = json.loads(text)
        except Exception:
            data = None
        if isinstance(data, dict):
            raw = data.get('songs') or data.get('liked') or (data.get('lists') or [{}])[0].get('songs') or []
        else:
            raw = data or []
        for it in raw:
            rec = pl_song(it) if isinstance(it, dict) else None
            if rec:
                songs.append(rec)
        return songs
    # m3u/m3u8: #EXTINF:<秒>,<歌手> - <歌名>
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            if line.upper().startswith('#EXTINF:'):
                body = line[8:]
                dur, _, title = body.partition(',')
                artist, _, name = title.partition(' - ')
                if not name:
                    artist, name = '', title
                rec = pl_song({'name': name or title, 'singer': artist, 'durationS': dur})
                if rec:
                    songs.append(rec)
            continue
    return songs


_NATIVE_KUGOU_KEYS = frozenset({
    'hash', 'ogg_320_hash', 'ogg_128_hash', 'sq_hash', 'file_hash', 'res_hash',
    'mv_hash', 'hq_hash', 'audio_id', 'album_audio_id', 'album_id', 'privilege',
})
_NATIVE_HASH_KEYS = frozenset({
    'hash', 'ogg_320_hash', 'ogg_128_hash', 'sq_hash', 'file_hash', 'res_hash',
    'mv_hash', 'hq_hash',
})


def _go_native_kugou_meta(name, singer, album, duration_s, cover, native):
    """校验平台音乐带回来的酷狗原生播放引用；只接受白名单内的标量字段。"""
    if not isinstance(native, dict) or native.get('source') != 'kugou':
        return None
    native_id = str(native.get('id') or '').strip().lower()
    if not re.fullmatch(r'[0-9a-f]{32}', native_id) or native_id == '0' * 32:
        return None
    raw_extra = native.get('extra')
    if not isinstance(raw_extra, dict) or len(raw_extra) > len(_NATIVE_KUGOU_KEYS):
        return None
    extra = {}
    for key, value in raw_extra.items():
        if key not in _NATIVE_KUGOU_KEYS or not isinstance(value, (str, int)):
            continue
        value = str(value).strip().lower() if key in _NATIVE_HASH_KEYS else str(value).strip()
        if not value or len(value) > 96:
            continue
        if key in _NATIVE_HASH_KEYS and (not re.fullmatch(r'[0-9a-f]{32}', value) or value == '0' * 32):
            continue
        if key not in _NATIVE_HASH_KEYS and not re.fullmatch(r'[0-9A-Za-z_-]{1,40}', value):
            continue
        extra[key] = value
    if extra.get('hash') != native_id:
        return None
    return {'id': native_id, 'vendor': 'kugou', 'source': 'KugouMusicClient',
            'name': name, 'singer': singer, 'album': album, 'durationS': max(0, int(duration_s or 0)),
            'cover': cover, 'extra': extra, 'rank': 0}


def _go_reopen_qq_song(name, singer, album, duration_s, origin_cover, qq_mid):
    """优先用 QQ 账号曲目的原始 mid 取原曲，保留真实录音的身份。

    每日推荐/歌单条目自带官方 mid，但旧链只把歌名交给搜索，选中的同歌名
    候选可能是其它专辑版本或不可播单曲。这里仍走同一原生校验链：实时会员
    确认、续期、权威档位、完整 Range；拿不到完整原生流就返回 None 交给
    原回退链，绝不把普通 sidecar 音频标记为会员档。
    """
    src = 'QQMusicClient'
    mid = str(qq_mid or '')
    cover = _usable_cover_url(origin_cover)
    if not _qq_playback._valid_mid(mid) or not qq_cookies():
        return None
    active_vip = _go_vip_active()
    if src not in active_vip:
        return None
    meta = {'id': mid, 'vendor': 'qq', 'source': src, 'name': clean_text(name) or '',
            'singer': clean_text(singer) or '', 'album': clean_text(album) or '',
            'durationS': int(duration_s or 0), 'cover': cover, 'extra': {}, 'rank': 0}
    meta = _go_with_vip_quality(meta, src, active_vip)
    try:
        native = QQ_PLAYBACK.resolve(meta, qq_cookies() or {})
    except Exception as err:
        log(f'  reopen qq native failed: {type(err).__name__}')
        return None
    if not (native.get('valid') and not native.get('preview_only')):
        failure = str(native.get('category') or 'no_grant')
        with _GO_Q_LOCK:
            _GO_SCHED['native_qq_failed'] = int(_GO_SCHED.get('native_qq_failed') or 0) + 1
            _GO_SCHED['native_qq_last'] = failure[:40]
        log('  qq native resolve: ' + failure[:40])
        return None
    with _GO_Q_LOCK:
        _GO_SCHED['native_qq_ok'] = int(_GO_SCHED.get('native_qq_ok') or 0) + 1
        _GO_SCHED['native_qq_last'] = str(native.get('quality') or '')[:24]
    try:
        sid = nextid('s')
        if cover:
            _remember_cover(sid, cover)
        song = GoTrack(meta, src, native)
        item = song_to_item(song, src, sid)
        with _GO_Q_LOCK:
            _GO_SCHED['resolved'] = int(_GO_SCHED.get('resolved') or 0) + 1
            if getattr(song, 'vip_quality_verified', False):
                _GO_SCHED['vip_hits'] = int(_GO_SCHED.get('vip_hits') or 0) + 1
            _GO_SCHED['last'] = f'{sid}: {src} {song.ext}'
        log(f'  reopen qq original -> go {SOURCE_LABELS.get(src, src)} {song.ext} {song.file_size}'
            + (f' [{song.quality_label}]' if getattr(song, 'quality_label', '') else ''))
        return dict(item)
    except Exception as err:
        log(f'  reopen qq native apply failed: {type(err).__name__}')
        return None


def _go_reopen_native_song(name, singer, album, duration_s, origin_cover, native):
    """直接用账号歌单的原生 hash 解析，不再把曲名丢去各平台搜索。

    仍整条复用会员优先链：只有引擎实测激活的来源才加 quality=auto；inspect
    与实际取流都携带同一份 extra。不可用/只返回试听时返回 None，让调用方回退。
    """
    meta = _go_native_kugou_meta(name, singer, album, duration_s, origin_cover, native)
    if not meta:
        log('  reopen native skipped: invalid reference')
        return None
    src = 'KugouMusicClient'
    active_vip = _go_vip_active()
    meta = _go_with_vip_quality(meta, src, active_vip)
    try:
        result = _go_backend().inspect(meta)
    except Exception as err:
        log(f'  reopen native inspect failed: {type(err).__name__}')
        return None
    if not (result.get('valid') and not result.get('preview_only')):
        log('  reopen native unavailable: ' + str(result.get('reason') or result.get('status') or 'invalid')[:40])
        return None
    try:
        sid = nextid('s')
        if origin_cover:
            _remember_cover(sid, origin_cover)
        song = GoTrack(meta, src, result)
        item = song_to_item(song, src, sid)
        log(f'  reopen native -> go {SOURCE_LABELS.get(src, src)} {song.ext} {song.file_size}'
            + (' [vip-source]' if src in active_vip else ''))
        return dict(item)
    except Exception as err:
        log(f'  reopen native apply failed: {type(err).__name__}')
        return None


def _go_reopen_song(name, singer, duration_s=0, origin_cover=''):
    """收藏/歌单重新找在线音频：只查元数据、选同歌同歌手最优候选，再交给受控解析队列。"""
    if not name:
        return None, None
    lead = re.split(r'[、,，/&;；]', singer or '')[0].strip()
    query = f'{name} {lead}'.strip()
    sources = ('MiguMusicClient', 'KuwoMusicClient', 'NeteaseMusicClient', 'QQMusicClient', 'KugouMusicClient')
    active_vip = _go_vip_active()

    def one(src):
        try:
            return src, _go_backend().search(src, query, 5)
        except Exception as err:
            log(f'  reopen go search {src} failed: {type(err).__name__}')
            return src, []

    from concurrent.futures import ThreadPoolExecutor
    candidates = []
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        for src, rows in pool.map(one, sources):
            for row in rows or []:
                if _go_candidate_matches(row, name, singer):
                    candidates.append((src, row))
    if not candidates:
        log(f'  reopen {name!r} -> go 没找到同歌同歌手元数据')
        return None, None
    dur = float(duration_s or 0)

    def score(pair):
        src, row = pair
        got = float(row.get('durationS') or 0)
        distance = abs(dur - got) if dur and got else 1e9
        return (distance, sources.index(src), row.get('rank') or 0)

    chosen = None
    if active_vip:
        # 会员平台优先只限时长相容的真实录音；没有合适的会员候选才回归原来的
        # 最接近时长排序，避免为了“用会员”播成现场版、翻唱或另一段录音。
        def vip_ok(pair):
            cs, cr = pair
            if cs not in active_vip:
                return False
            got = float(cr.get('durationS') or 0)
            return not (dur and got and abs(dur - got) > 12)

        usable_vip = [p for p in candidates if vip_ok(p)]
        if usable_vip:
            usable_vip.sort(key=lambda p: (abs(dur - float(p[1].get('durationS') or 0))
                                           if dur and p[1].get('durationS') else 1e9,
                                           active_vip.index(p[0]), p[1].get('rank') or 0))
            chosen = usable_vip[0]
    if chosen is None:
        candidates.sort(key=score)
        chosen = candidates[0]
    src, row = chosen
    row = _go_with_vip_quality(row, src, active_vip)
    sid = nextid('s')
    if origin_cover:
        _remember_cover(sid, origin_cover)
    track = GoTrack(row, src)
    item = song_to_item(track, src, sid)
    # reopen 本身是用户动作：直接以显式优先级进入队列，不预解析无关候选。
    _go_enqueue_resolve([sid], explicit=True)
    log(f'  reopen {name!r} -> go {SOURCE_LABELS.get(src, src)} metadata {sid}'
        + (' [vip-priority]' if src in active_vip else ''))
    with ST.lock:
        return 'net', dict(ST.items.get(sid) or item)


def reopen_song(name, singer, duration_s=0, preferred_cover='', native=None, album='', qq_mid=''):
    '''歌单里点一首歌: 本地库有同名同歌手就直接给本地曲目, 否则重新搜音源拿一个新条目。
    返回 (kind, payload): kind='local' -> 曲目 dict; kind='net' -> 搜索条目 dict(照旧 pending/defer 流程)'''
    name = clean_text(name)
    singer = clean_text(singer)
    origin_cover = _usable_cover_url(preferred_cover)
    if not name:
        return None, None
    key = item_key(name, singer)
    # 1) 本地库优先: 已经下载过就直接放文件, 秒开(库太旧就先重扫一遍)
    with ST.lock:
        lib = list(ST.lib_items)
        stale = (time.time() - ST.lib_scan_at) > 20
    if not lib or stale:
        with suppress(Exception):
            lib = scan_library() or []

    def _local_hit(rows):
        for it in rows:
            if item_key(it.get('title'), it.get('artist')) == key:
                return it
        # 库里没写歌手(或歌手写法不同)时, 按歌名单独兜一手, 免得能秒放的还要去网上找
        for it in rows:
            if norm_name(it.get('title')) == norm_name(name) and (not it.get('artist') or not singer):
                return it
        return None

    hit = _local_hit(lib)
    if hit is None and time.time() - ST.lib_scan_at > 2:
        with suppress(Exception):
            fresh = scan_library() or []
        if fresh:
            hit = _local_hit(fresh)
    if hit is not None:
        log(f'  reopen {name!r} -> 本地 {hit.get("file")}')
        return 'local', hit
    if GO_ENABLED and qq_mid:
        direct = _go_reopen_qq_song(name, singer, album, duration_s, preferred_cover, qq_mid)
        if direct is not None:
            return 'net', direct
    if GO_ENABLED and native:
        direct = _go_reopen_native_song(name, singer, clean_text(album), duration_s, origin_cover, native)
        if direct is not None:
            return 'net', direct
    if GO_ENABLED:
        return _go_reopen_song(name, singer, duration_s, origin_cover)

    def _cover_sid():
        sid = nextid('s')
        if origin_cover:
            _remember_cover(sid, origin_cover)
        return sid

    # 2) 网易云元数据(能走官方快速解析) 和 跨音源直链, 两头同时找 —— 串着等太慢
    meta_err = []
    # 歌名里带「（feat. xxx）」「(Live)」这种后缀的, 原样拿去搜基本搜不到: 去掉括号再来一遍
    base = re.sub(r'[（(\[【][^）)\]】]*[）)\]】]', '', name).strip() or name
    lead = singer.split('、')[0].strip()
    queries = []
    for nm in ([base, name] if base != name else [name]):
        for sg in ([lead, singer] if lead and lead != singer else ([singer] if singer else [''])):
            q = f'{nm} {sg}'.strip()
            if q and q not in queries:
                queries.append(q)

    def _meta_probe():
        for q in queries:
            try:
                got = netease_search_songs(q, 8) or []
            except Exception:
                got = []
            if got:
                meta_err.extend(got)
                return

    hits = []
    hits_lock = threading.Lock()
    dur = float(duration_s or 0)
    keys = []
    for k in (item_key(base, singer), key):
        if k and k not in keys:
            keys.append(k)

    def _probe(src):
        # 歌名带 (Album Version)/(Remastered) 时, base 与原名两条查询分别配各自的 key。
        # 两条同时试: 有的平台只认带后缀的原名, 有的只认去掉后缀的基础名; 串着等会白白多花 7 秒。
        pairs = []
        for q in queries:
            k = key if (q == name or q.startswith(name + ' ')) else keys[0]
            if (k, q) not in pairs:
                pairs.append((k, q))
        got_first = threading.Event()

        def _attempt(k, q):
            if got_first.is_set():
                return
            try:
                got = _cross_source_one(src, k, q, dur)
            except Exception:
                got = None
            if got:
                with hits_lock:
                    if not got_first.is_set():
                        hits.append((src, got))
                        got_first.set()

        probes = [threading.Thread(target=_attempt, args=pair, daemon=True) for pair in pairs]
        for probe_thread in probes:
            probe_thread.start()
        for probe_thread in probes:
            probe_thread.join()

    workers = [threading.Thread(target=_probe, args=(src,), daemon=True) for src in CROSS_SOURCES]
    workers.append(threading.Thread(target=_meta_probe, daemon=True))
    for w in workers:
        w.start()

    def _pick_meta():
        best = None
        for meta in list(meta_err):
            if item_key(meta.get('name'), meta.get('singer') or '、'.join(
                    clean_text(a.get('name')) for a in (meta.get('ar') or []) if isinstance(a, dict))) in keys:
                best = meta
                break
        if best is None and len(meta_err) == 1:
            best = meta_err[0]
        return best

    first = None
    # 先给"能直接播的直链"6 秒: 拿到就用它(点开就响), 拿不到再退回网易云元数据(元数据更全但要现解析)
    fast_deadline = time.time() + 6.0
    while time.time() < fast_deadline:
        with hits_lock:
            if hits:
                break
        if not any(w.is_alive() for w in workers):
            break
        time.sleep(0.05)
    with hits_lock:
        first = hits[0] if hits else None
    if first:
        src, hit = first
        item = song_to_item(hit[0], hit[1], _cover_sid())
        log(f'  reopen {name!r} -> {hit[1]} 直链直接可播 {item.get("sid")}')
        return 'net', item
    # 酷狗试听被拦下后, 有时先等到的是网易云元数据, 而完整替代的直链还在路上(约 7~8 秒)。
    # 元数据兜底还要再解析一轮; 给在途直链一小段收尾时间, 别让刚到的完整版本被它抢跑。
    settle_until = time.time() + 3.5
    while time.time() < settle_until:
        with hits_lock:
            if hits:
                break
        if not any(w.is_alive() for w in workers):
            break
        time.sleep(0.05)
    with hits_lock:
        first = hits[0] if hits else None
    if first:
        src, hit = first
        item = song_to_item(hit[0], hit[1], _cover_sid())
        log(f'  reopen {name!r} -> {hit[1]} 直链直接可播 {item.get("sid")}')
        return 'net', item
    best = None
    deadline = time.time() + 22
    while time.time() < deadline:
        best = _pick_meta()
        if best is not None:
            break
        with hits_lock:
            if hits:
                break
        if not any(w.is_alive() for w in workers):
            break
        time.sleep(0.05)
    if best is None:
        best = _pick_meta()
    if best is not None:
        sid = _cover_sid()
        item = nc_meta_item(best, sid)
        with ST.lock:
            ST.items[sid] = item
            ST.pending[sid] = {'source': 'NeteaseMusicClient', 'meta': best}
        threading.Thread(target=nc_resolve, args=(sid, False), daemon=True).start()
        log(f'  reopen {name!r} -> 网易云重新解析 {sid}')
        return 'net', item
    with hits_lock:
        first = hits[0] if hits else None
    if first:
        src, hit = first
        item = song_to_item(hit[0], hit[1], _cover_sid())
        log(f'  reopen {name!r} -> {hit[1]} 直链直接可播 {item.get("sid")}')
        return 'net', item
    log(f'  reopen {name!r} -> 没找到')
    return None, None


# ---------------------------------------------------------------- HTTP
# ---------------- 平台账号: QQ 音乐 扫码登录 + 我的歌单 ----------------
ACCOUNT_PATH = os.path.join(RUNTIME_DIR, 'accounts.json')
ACC_LOCK = threading.RLock()
QQ_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
QQ_HEADERS = {'User-Agent': QQ_UA, 'Referer': 'https://y.qq.com/', 'Origin': 'https://y.qq.com'}
QQ_MUSICU = 'https://u.y.qq.com/cgi-bin/musicu.fcg'
QQ_PT_APPID = '716027609'          # QQ 互联里 QQ音乐 web 用的 appid
QQ_PT_AID = '100497308'
# QQ音乐网页版真正在用的回调地址(抓包/逆向实录确认), 里面 login_type=1 表示 QQ 登录
QQ_OAUTH_REDIR = 'https://y.qq.com/portal/wx_redirect.html?login_type=1&surl=https%3A%2F%2Fy.qq.com%2F'
QQ_OAUTH_SCOPE = 'get_user_info,get_app_friends'
QQ_QR_TTL = 240                     # 本地保底时长(秒); 真实过期以 QQ 返回的 65 为准
_QQ_QR = {}                         # qrId -> {'s': Session, 'qrsig', 't', 'state', 'msg', 'account'}
_QQ_QR_SEQ = [0]


def acct_load():
    try:
        with open(ACCOUNT_PATH, 'r', encoding='utf-8') as fp:
            d = json.load(fp)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_accounts(d):
    """原子写账号文件；调用方负责 ACC_LOCK 与是否需要清除派生状态。"""
    try:
        os.makedirs(RUNTIME_DIR, exist_ok=True)
        tmp = ACCOUNT_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fp:
            json.dump(d, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, ACCOUNT_PATH)
        return True
    except Exception as e:
        log(f'account: 保存登录态失败 {e}')
        return False


def acct_save(d):
    with ACC_LOCK:
        saved = _write_accounts(d)
    if saved:
        # 新的扫码/粘贴/退出都会换票据；丢弃旧票据续期结果与上游拒绝缓存。
        QQ_PLAYBACK.reset()
        _go_sync_login_cookies()


def qq_cookies():
    return (acct_load().get('qq') or {}).get('cookies') or None


# 续期响应可轮换的播放凭据；只更新这些明确字段，不把任意响应键写进账号。
QQ_RENEWABLE_COOKIE_NAMES = (
    'qm_keyst', 'qqmusic_key', 'musickey', 'psrf_qqrefresh_token',
    'psrf_qqaccess_token', 'psrf_qqopenid', 'psrf_qqunionid', 'euin',
    'psrf_musickey_createtime', 'psrf_access_token_expiresAt', 'refresh_key',
    'qsid', 'p_skey', 'skey', 'music_ignore_pskey',
)


def qq_persist_renewed_session(stale, fresh):
    """保存本次官方续期结果，同时防止旧快照或已退出账号被覆盖。

    这是 QQ_PLAYBACK 的成功续期回调，只做原子持久化；不调用会 reset 的
    acct_save，也不重启在线引擎，避免把刚成功的内存票据立刻清掉。
    """
    if not isinstance(stale, dict) or not isinstance(fresh, dict):
        return False
    with ACC_LOCK:
        acct = acct_load()
        rec = acct.get('qq')
        if not isinstance(rec, dict) or not isinstance(rec.get('cookies'), dict):
            return False
        stored = rec['cookies']
        def norm_uid(value):
            raw = str(value or '').strip()
            return raw[1:] if raw.startswith('o') else raw
        if not norm_uid(stored.get('uin')) or norm_uid(stored.get('uin')) != norm_uid(stale.get('uin')):
            return False
        # 只认这条登录的旧凭据或上次已保存的同一套新凭据；不覆盖新扫码/换号。
        if stored.get('psrf_qqrefresh_token') not in (
                stale.get('psrf_qqrefresh_token'), fresh.get('psrf_qqrefresh_token')):
            return False
        if stored.get('qm_keyst') not in (stale.get('qm_keyst'), fresh.get('qm_keyst')):
            return False
        updated = dict(stored)
        changed = False
        for name in QQ_RENEWABLE_COOKIE_NAMES:
            value = fresh.get(name)
            if (isinstance(value, str) and value and len(value) <= 2048
                    and not any(ch in value for ch in '\r\n;\x00')):
                if updated.get(name) != value:
                    updated[name] = value
                    changed = True
        if not changed:
            return True
        rec['cookies'] = updated
        return _write_accounts(acct)


QQ_PLAYBACK._on_renew = qq_persist_renewed_session


def qq_uin(ck=None):
    ck = ck or qq_cookies() or {}
    for k in ('uin', 'musicid', 'wxuin', 'luin'):
        v = ck.get(k)
        if v and str(v).lstrip('o').isdigit():
            return str(v).lstrip('o')
    return ''


def qq_session(ck=None):
    import requests
    s = requests.Session()
    s.headers.update(QQ_HEADERS)
    if ck:
        s.cookies.update(ck)
    return s


def qq_qrsig_token(qrsig):
    '''ptqrtoken = hash33(qrsig, 0), 官方那段 js 的等价物'''
    e = 0
    for c in qrsig:
        e += (e << 5) + ord(c)
    return 2147483647 & e


def qq_hash33(s, h=5381):
    '''官方 getACSRFToken 的等价物: 种子 5381 —— 授权那步的 g_tk 必须用它算, 算错就换不到 code'''
    for c in (s or ''):
        h += (h << 5) + ord(c)
    return 2147483647 & h


def qq_qr_new():
    '''取一张二维码: 返回 (qrId, png bytes). 这一步不需要登录.'''
    s = qq_session()
    # 先撞一次授权页: 真浏览器是先打开这个父页面, 再由它里面的登录 iframe 出二维码。
    # 不先建这个上下文, 后面的 authorize 会一直 302 回自己。
    # 先打开授权页: 它会 302 到 show?which=Login, 里面那个 xlogin iframe 才是"和授权上下文成对"
    # 的登录框(s_url=login_jump)。必须用同一个 session 加载它, 否则 pt_login_sig 对不上, 父页面不认。
    try:
        rp = s.get('https://graph.qq.com/oauth2.0/authorize',
                   params={'response_type': 'code', 'client_id': '100497308',
                           'redirect_uri': QQ_OAUTH_REDIR, 'scope': QQ_OAUTH_SCOPE,
                           'display': 'pc', 'state': 'state'}, timeout=15, allow_redirects=True)
        # iframe 地址是页面用 JS 拼的: 字面量基址 + encodeURIComponent(s_url) + &pt_3rd_aid=
        m = re.search(r"s_url\s*=\s*'([^']*xlogin[^']*)'\s*\+\s*encodeURIComponent", rp.text or '')
        base = m.group(1) if m else ('https://xui.ptlogin2.qq.com/cgi-bin/xlogin?appid=%s&daid=383&style=33'
                                     '&login_text=%%E7%%99%%BB%%E5%%BD%%95&hide_title_bar=1&hide_border=1'
                                     '&target=self&s_url=' % QQ_PT_APPID)
        iframe = base + 'https%3A%2F%2Fgraph.qq.com%2Foauth2.0%2Flogin_jump&pt_3rd_aid=' + QQ_PT_AID
        rq_if = s.get(iframe, timeout=15)
        log('account: 授权 iframe 已加载(%s, %d字节), pt_login_sig=%s' % (
            'JS基址' if m else '内置基址', len(rq_if.text or ''), '有' if s.cookies.get('pt_login_sig') else '没有'))
    except Exception as e:
        log(f'account: 预授权页失败 {e}')
    # 再走一次 xlogin: 它会种下 pt_login_sig, 后面 ptqrlogin 要拿它把登录态绑到 QQ互联 应用上
    try:
        s.get('https://xui.ptlogin2.qq.com/cgi-bin/xlogin',
              params={'appid': QQ_PT_APPID, 'daid': '383', 'style': '33', 'login_text': '登录',
                      'hide_title_bar': '1', 'hide_border': '1', 'target': 'self',
                      's_url': 'https://graph.qq.com/oauth2.0/login_jump', 'pt_3rd_aid': QQ_PT_AID,
                      'pt_uistyle': '40'}, timeout=15)
    except Exception as e:
        log(f'account: xlogin 失败 {e}')
    # s=3 只给 111px, 界面拉到 156~192px 显示时模块被插值糊掉、手机扫不出来 → 要 s=8(296px)
    r = s.get('https://ssl.ptlogin2.qq.com/ptqrshow',
              params={'appid': QQ_PT_APPID, 'e': '2', 'l': 'M', 's': '8', 'd': '72', 'v': '4',
                      't': str(int(time.time() * 1000)), 'daid': '383', 'pt_3rd_aid': QQ_PT_AID,
                      'u1': 'https://graph.qq.com/oauth2.0/login_jump'}, timeout=15)
    r.raise_for_status()
    qrsig = s.cookies.get('qrsig')
    if not qrsig:
        raise RuntimeError('QQ 没返回 qrsig, 二维码接口可能变了')
    with ACC_LOCK:
        _QQ_QR_SEQ[0] += 1
        qid = f'qq-{int(time.time())}-{_QQ_QR_SEQ[0]}'
        for old in [k for k, v in _QQ_QR.items() if time.time() - v['t'] > 1800]:
            _QQ_QR.pop(old, None)
        _QQ_QR[qid] = {'s': s, 'qrsig': qrsig, 't': time.time(), 'state': 'waiting', 'msg': '',
                       'login_sig': s.cookies.get('pt_login_sig') or s.cookies.get('pt_login_sig'.upper()) or ''}
    log('account: QQ 二维码已生成')
    return qid, r.content


def qq_finish_login(ent, jump=''):
    '''扫码成功之后: 走完 ptlogin -> QQ互联授权 -> 音乐域落地, 抓 cookie, 验证登录态'''
    s = ent['s']
    s.headers.pop('Origin', None)      # GET 导航带跨源 Origin 会让授权接口自跳转, 直接摘掉
    chain = []

    def key_ok():
        c = {x.name: x.value for x in s.cookies}
        return c.get('qm_keyst') or c.get('qqmusic_key') or c.get('musickey')

    def all_cookie_header():
        '''整份 cookie 拼成一个头: ptlogin2 种下的票据都在 .ptlogin2.qq.com 域下,
        requests 按域过滤会一个都不发给 graph.qq.com, 必须手动带上'''
        return '; '.join('%s=%s' % (c.name, c.value) for c in s.cookies)

    def hdrs_for(url):
        host = (url.split('/')[2] if '://' in url else '') or 'y.qq.com'
        return {'Referer': 'https://%s/' % host, 'Cookie': all_cookie_header()}

    def jsjump(text):
        for pat in (r'''location\.(?:href|replace)\s*\(?\s*['"]([^'"]+)['"]''',
                    r'''(?:window|top|self)\.location\s*=\s*['"]([^'"]+)['"]''',
                    r'''<meta[^>]+http-equiv=['"]?refresh['"]?[^>]+url=([^'">\s]+)'''):
            m = re.search(pat, text or '', re.I)
            if m:
                return m.group(1).replace('&amp;', '&')
        return ''

    def note(tag, r, extra=''):
        hop = ' » '.join('%s %s' % (h.status_code, (h.headers.get('Location') or '')[:80])
                         for h in getattr(r, 'history', []))
        chain.append('%s %s%s -> %s%s' % (tag, r.status_code, (' [' + hop + ']') if hop else '',
                                          (r.url or '')[:120], extra))

    def walk(url, tag, allow_redirects=True, **kw):
        if not url:
            return None
        try:
            r = s.get(url, timeout=20, allow_redirects=allow_redirects, headers=hdrs_for(url), **kw)
        except Exception as e:
            chain.append(f'{tag} ERR {str(e)[:70]}')
            return None
        for _ in range(4):                 # 浏览器会执行 JS/meta 跳转, requests 不会 —— 自己跟
            nxt = jsjump(getattr(r, 'text', '') or '')
            if not nxt.startswith('http'):
                break
            chain.append('%s ↳JS跳转 -> %s' % (tag, nxt[:120]))
            try:
                r = s.get(nxt, timeout=20, allow_redirects=True, headers=hdrs_for(nxt))
            except Exception as e:
                chain.append('%s JS跳转 ERR %s' % (tag, str(e)[:60]))
                break
        extra = ''
        ct = r.headers.get('Content-Type') or ''
        body = r.text or ''
        if 'html' in ct:
            m = re.search(r'<title[^>]*>(.*?)</title>', body, re.S | re.I)
            if m:
                extra = ' | 标题=' + clean_text(m.group(1))[:36]
            body = re.sub(r'<[^>]+>', ' ', body)
        txt = clean_text(body)[:220]
        if txt:
            extra += ' | 正文=' + txt
        note(tag, r, extra)
        return r

    def post_walk(url, data, tag):
        try:
            r = s.post(url, data=data, timeout=20, allow_redirects=False, headers=hdrs_for(url))
            note(tag, r)
            return r
        except Exception as e:
            chain.append(f'{tag} ERR {str(e)[:70]}')
            return None

    def find_code(*texts):
        for t in texts:
            s2 = str(t or '')
            for pat in (r'[?&]code=([0-9A-Za-z._-]{8,})',
                        r'"code"\s*:\s*"([0-9A-Za-z._-]{8,})"',
                        r"'code'\s*:\s*'([0-9A-Za-z._-]{8,})'"):
                m = re.search(pat, s2)
                if m:
                    return m.group(1)
        return ''

    def dump_chain():
        for item in chain:
            log('account: 跳转 ' + item)

    # 1) check_sig: 这一跳必须【不跟随】—— p_skey 就在它的响应 Set-Cookie 里, 跟走了就没了
    mm = re.search(r'[?&]ptsigx=([^&]+)', jump or '')
    sigx = mm.group(1) if mm else ''
    mm = re.search(r'[?&]uin=([^&]+)', jump or '')
    pt_uin = mm.group(1) if mm else ''
    r1 = None
    try:
        r1 = s.get('https://ssl.ptlogin2.graph.qq.com/check_sig',
                   params={'uin': pt_uin, 'pttype': '1', 'service': 'ptqrlogin', 'nodirect': '0',
                           'ptsigx': sigx, 's_url': 'https://graph.qq.com/oauth2.0/login_jump',
                           'ptlang': '2052', 'ptredirect': '100', 'aid': QQ_PT_APPID, 'daid': '383',
                           'j_later': '0', 'low_login_hour': '0', 'regmaster': '0',
                           'pt_login_type': '3', 'pt_aid': '0', 'pt_aaid': '16', 'pt_light': '0',
                           'pt_3rd_aid': QQ_PT_AID},
                   timeout=20, allow_redirects=False, headers={'Referer': 'https://xui.ptlogin2.qq.com/'})
        got_pskey = bool(r1.cookies.get('p_skey'))
        chain.append('check_sig(不跟随) http=%s p_skey=%s uin=%s' % (r1.status_code, got_pskey, pt_uin or '-'))
        note('check_sig', r1)
    except Exception as e:
        chain.append('check_sig ERR %s' % str(e)[:70])
    p_skey = (r1.cookies.get('p_skey') if r1 is not None else '') or s.cookies.get('p_skey') or ''
    if not p_skey:
        # 没拿到 p_skey 就把旧走法(跟随跳转)补一遍, 它会把 p_skey 种进 jar
        try:
            r1c = walk(jump, 'check_sig(补跳拿 p_skey)')
            p_skey = s.cookies.get('p_skey') or (r1c.cookies.get('p_skey') if r1c is not None else '') or ''
            chain.append('补跳后 p_skey=%s' % bool(p_skey))
        except Exception as e:
            chain.append('补跳 ERR %s' % str(e)[:60])
    ck_sig = '; '.join('%s=%s' % (k, v) for k, v in (r1.cookies.items() if r1 is not None else []))

    def merged_ck():
        '''授权那步最稳的 cookie: 整个 jar + check_sig 那一跳的(含 p_skey), 后者优先'''
        pairs = {}
        for c in s.cookies:
            pairs[c.name] = c.value
        if r1 is not None:
            for k, v in r1.cookies.items():
                pairs[k] = v
        if p_skey:
            pairs['p_skey'] = p_skey
        return '; '.join('%s=%s' % (k, v) for k, v in pairs.items())

    code = find_code(jump, (r1.text if r1 is not None else ''))
    # 2) QQ互联授权: POST 表单换一次性 code。from_ptlogin/src/update_auth/openapi/g_tk/auth_time/ui
    #    这一串一个都不能少 —— 少了 QQ 就回"确认授权"页(fast_authorize), 拿不到 code。
    #    上一版就是死在这里: 只有 GET + 三个硬猜的 POST, 所以 QQLogin 一次都没执行过。
    if not code:
        import uuid as _uuid
        form = {'response_type': 'code', 'client_id': QQ_PT_AID, 'redirect_uri': QQ_OAUTH_REDIR,
                'scope': QQ_OAUTH_SCOPE, 'state': 'state', 'switch': '', 'from_ptlogin': '1',
                'src': '1', 'update_auth': '1', 'openapi': '1010_1030',
                'g_tk': str(qq_hash33(p_skey)), 'auth_time': str(int(time.time() * 1000)),
                'ui': str(_uuid.uuid4())}
        try:
            r2 = s.post('https://graph.qq.com/oauth2.0/authorize', data=form, timeout=20,
                        allow_redirects=False,
                        headers={'Referer': 'https://graph.qq.com/oauth2.0/show?which=Login&display=pc',
                                 'Cookie': merged_ck() or ck_sig or all_cookie_header()})
            loc = r2.headers.get('Location') or ''
            chain.append('authorize(POST) http=%s p_skey=%s location=%s' % (
                r2.status_code, bool(p_skey), loc[:170]))
            note('authorize(POST)', r2)
            code = find_code(loc, r2.text or '')
            if code:
                chain.append('取到授权码 code=%s…(POST authorize)' % code[:10])
                if not key_ok():
                    walk(loc, '授权回跳')
        except Exception as e:
            chain.append('authorize(POST) ERR %s' % str(e)[:70])
    # 2b) 保底: 上一版的 GET 走法(先跟 302, 落到 fast_authorize 再补 POST)
    if not code:
        r1b = walk(jump, 'check_sig(GET跟随)')
        code = find_code(getattr(r1b, 'url', ''), jump, (getattr(r1b, 'text', '') if r1b is not None else ''))
    if not code:
        auth = 'https://graph.qq.com/oauth2.0/authorize'
        for redir in (QQ_OAUTH_REDIR,):
            q = {'response_type': 'code', 'client_id': QQ_PT_AID, 'redirect_uri': redir,
                 'scope': QQ_OAUTH_SCOPE, 'display': 'pc', 'state': 'state'}
            r2 = walk(auth, 'authorize<' + redir.split('/')[2] + '>', params=q)
            loc = (r2.headers.get('Location') if r2 is not None else '') or ''
            code = find_code(loc, (getattr(r2, 'url', '') if r2 is not None else ''),
                             (getattr(r2, 'text', '') if r2 is not None else ''),
                             ' '.join(h.headers.get('Location') or '' for h in getattr(r2, 'history', [])))
            if not code and r2 is not None and 'fast_authorize' in (r2.url or ''):
                for payload in ({'authorize': '1', 'from_ptlogin': '1', 'src': '1', 'update_auth': '1'},
                                {'confirm': '1'}, {'authorize': '1', 'confirm': '1'}):
                    r3 = post_walk(r2.url, payload, 'fast_authorize<提交%s>' % ','.join(payload))
                    loc3 = (r3.headers.get('Location') if r3 is not None else '') or ''
                    code = find_code(loc3, (getattr(r3, 'text', '') if r3 is not None else ''))
                    if code:
                        walk(loc3, '授权回跳')
                        break
            if code:
                chain.append('取到授权码 code=%s…(GET 保底)' % code[:10])
                break
    if not key_ok():
        walk('https://graph.qq.com/oauth2.0/login_jump' + ('?code=%s' % code if code else ''), 'login_jump')
    # 3) 把 code 上报 QQ音乐换 musicid/musickey —— 票据在这一步才真正到手。
    #    官方 web 的姿势是 cookie 只带 login_type、comm 里 g_tk 固定 5381; 第三方库则连 p_skey 一起发。
    #    两种 cookie + 三种信封都试一遍, 一次扫码尽量把票拿到手(拿不到就只能再扫一次, 代价太大)。
    if code and not key_ok():
        clean_ck = 'login_type=1'
        full_ck = all_cookie_header()
        inner = {'module': 'QQConnectLogin.LoginServer', 'method': 'QQLogin', 'param': {'code': code}}
        tries = [('req/干净cookie', {'g_tk': 5381, 'platform': 'yqq', 'ct': 24, 'cv': 0,
                                     'tmeAppID': 'qqmusic', 'tmeLoginType': 2}, 'req', clean_ck),
                 ('req0/干净cookie', {'g_tk': 5381, 'platform': 'yqq', 'ct': 24, 'cv': 0,
                                      'tmeAppID': 'qqmusic', 'tmeLoginType': 2}, 'req_0', clean_ck),
                 ('模块名/干净cookie', {'g_tk': 5381, 'platform': 'yqq', 'ct': 24, 'cv': 0,
                                        'tmeAppID': 'qqmusic', 'tmeLoginType': 2},
                  'QQConnectLogin.LoginServer', clean_ck),
                 ('req/全cookie', {'cv': '4747474', 'v': '4747474', 'ct': '11', 'tmeAppID': 'qqmusic',
                                   'format': 'json', 'inCharset': 'utf-8', 'outCharset': 'utf-8',
                                   'uid': '0', 'tmeLoginType': '2', 'g_tk': qq_hash33(p_skey)}, 'req', full_ck),
                 ('模块名/全cookie', {'cv': '4747474', 'v': '4747474', 'ct': '11', 'tmeAppID': 'qqmusic',
                                      'format': 'json', 'inCharset': 'utf-8', 'outCharset': 'utf-8',
                                      'uid': '0', 'tmeLoginType': '2', 'g_tk': qq_hash33(p_skey)},
                  'QQConnectLogin.LoginServer', full_ck)]
        for tag, comm, key_name, ckh in tries:
            for node in ('u.y.qq.com', 'szu.y.qq.com', 'shu.y.qq.com'):
                body = {'comm': dict(comm), key_name: dict(inner)}
                try:
                    rq = s.post('https://%s/cgi-bin/musicu.fcg' % node, json=body, timeout=20,
                                headers={'Referer': 'https://y.qq.com/', 'Origin': 'https://y.qq.com',
                                         'Cookie': ckh})
                    js = rq.json() or {}
                    blk = js.get('QQConnectLogin.LoginServer') or js.get('req') or js.get('req_0') or {}
                except Exception as e:
                    chain.append('QQLogin@%s<%s> ERR %s' % (node, tag, str(e)[:60]))
                    continue
                for c in rq.cookies:
                    try:
                        s.cookies.set(c.name, c.value, domain='.qq.com')
                    except Exception:
                        pass
                data = blk.get('data') if isinstance(blk.get('data'), dict) else blk
                mid = data.get('musicid') or data.get('str_musicid') or data.get('musicId') or ''
                mkey = data.get('musickey') or data.get('musicKey') or data.get('qm_keyst') or ''
                # 成功应答含 access_token/refresh_token/openid，绝不能把正文写进
                # 日志或诊断链；这里只记录布尔和接口状态码。
                chain.append('QQLogin@%s<%s> http=%s code=%s musicid=%s musickey=%s' % (
                    node, tag, rq.status_code, blk.get('code'), bool(mid), bool(mkey)))
                # 只有顶层与业务节点都明确成功、且确实签发了非空音乐票据才收下。
                # 不能因错误应答恰好带了默认 musickey 就把一次失败登录存成有效登录。
                top_ok = js.get('code') in (0, '0')
                node_ok = blk.get('code') in (0, '0')
                if top_ok and node_ok and isinstance(mkey, str) and mkey:
                    s.cookies.set('qm_keyst', mkey, domain='.qq.com')
                    s.cookies.set('qqmusic_key', mkey, domain='.qq.com')
                    s.cookies.set('musickey', mkey, domain='.qq.com')
                    if mid:
                        s.cookies.set('uin', str(mid), domain='.qq.com')
                        s.cookies.set('qqmusic_uin', str(mid), domain='.qq.com')
                    # 官方交换应答的刷新/访问凭据、身份关联和签发时间必须一起落地；
                    # 只保存两个 music_key 会留下无法正常续期或缺少播放域身份的会话。
                    for data_key, cookie_key in (
                            ('refresh_token', 'psrf_qqrefresh_token'),
                            ('access_token', 'psrf_qqaccess_token'),
                            ('openid', 'psrf_qqopenid'),
                            ('unionid', 'psrf_qqunionid'),
                            ('encryptUin', 'euin'),
                            ('musickeyCreateTime', 'psrf_musickey_createtime'),
                            ('refresh_key', 'refresh_key')):
                        val = data.get(data_key)
                        if val not in (None, ''):
                            safe_val = str(val).replace('\r', '').replace('\n', '')
                            if safe_val:
                                s.cookies.set(cookie_key, safe_val, domain='.qq.com')
                    expires = data.get('expired_at')
                    if isinstance(expires, (int, str)) and not isinstance(expires, bool):
                        try:
                            if int(expires) > 0:
                                s.cookies.set('psrf_access_token_expiresAt', str(int(expires)), domain='.qq.com')
                        except Exception:
                            pass
                    break
            if key_ok():
                break
    # 4) 音乐域落地页
    for hop in ('https://y.qq.com/', 'https://y.qq.com/n/ryqq/profile', 'https://y.qq.com/portal/profile.html'):
        if key_ok():
            break
        walk(hop, 'y.qq')
    ck = {c.name: c.value for c in s.cookies}
    names = sorted(ck.keys())
    dump_chain()
    log(f'account: QQ 扫码回调后拿到 {len(ck)} 个 cookie: {", ".join(names)}')
    log('account: cookie 域 ' + ', '.join('%s@%s' % (c.name, c.domain) for c in s.cookies)[:900])
    log('account: 票据检查 qm_keyst=%s qqmusic_key=%s musickey=%s uin=%s' % (
        bool(ck.get('qm_keyst')), bool(ck.get('qqmusic_key')), bool(ck.get('musickey')), bool(qq_uin(ck))))
    if not (ck.get('qm_keyst') or ck.get('qqmusic_key') or ck.get('musickey')):
        return None, f'没拿到登录票据（cookie: {", ".join(names[:20])}）'
    prof = qq_profile(ck)
    if not prof:
        return None, '登录票据拿到了，但查不到账号信息'
    member = qq_membership(ck)
    vip_label = _qq_vip_display(member)
    acct = acct_load()
    acct['qq'] = {'cookies': ck, 'uin': prof.get('uin') or qq_uin(ck), 'nickname': prof.get('nickname'),
                  'avatar': prof.get('avatar'), 'vipType': vip_label, 'savedAt': int(time.time())}
    acct_save(acct)
    log('account: QQ 登录成功')
    return acct['qq'], ''


def qq_finish_web_login(cookies):
    '''收下真实官方网页签发的会话；不再用扫码交换结果补造或改写音乐票据。'''
    ck = {str(k): str(v) for k, v in (cookies or {}).items()
          if k and v is not None and str(v) != ''}
    if not _qq_web_login.has_playback_session(ck):
        return None, '官方网页授权尚未完成，请重新扫码登录'
    uid = _qq_web_login.qq_uin_from_cookies(ck)
    old = acct_load().get('qq') or {}
    same_uid = bool(uid and str(old.get('uin') or '') == uid)
    prof = qq_profile(ck) or {}
    member = qq_membership(ck)
    vip_label = _qq_vip_display(member)
    nickname = prof.get('nickname') or (old.get('nickname') if same_uid else '') or ''
    avatar = prof.get('avatar') or (old.get('avatar') if same_uid else '') or ''
    entry = {
        'cookies': ck,
        'uin': prof.get('uin') or uid,
        'nickname': nickname,
        'avatar': avatar,
        'vipType': vip_label if member is not None else (old.get('vipType') if same_uid else '未知'),
        'savedAt': int(time.time()),
        'authSource': 'official-web',
    }
    acct = acct_load()
    acct['qq'] = entry
    acct_save(acct)
    log('account: QQ 官方网页授权已保存（会话字段 %d 个；未改写票据）' % len(ck))
    return entry, ''


def qq_qr_check(qid):
    with ACC_LOCK:
        ent = _QQ_QR.get(qid)
    if not ent:
        return {'state': 'failed', 'msg': '二维码已失效，点一下重新获取'}
    if ent['state'] == 'ok':
        return {'state': 'ok', 'msg': '登录成功', 'account': ent.get('account')}
    if ent['state'] == 'failed':
        return {'state': 'failed', 'msg': ent.get('msg') or '登录失败'}
    if ent['state'] == 'expired' or (ent['state'] == 'waiting' and time.time() - ent['t'] > QQ_QR_TTL):
        ent['state'] = 'expired'
        return {'state': 'expired', 'msg': '二维码已过期，点一下刷新'}
    p = {'u1': 'https://graph.qq.com/oauth2.0/login_jump', 'ptqrtoken': str(qq_qrsig_token(ent['qrsig'])),
         'ptredirect': '0', 'h': '1', 't': '1', 'g': '1', 'from_ui': '1', 'ptlang': '2052',
         'action': f'0-0-{int(time.time() * 1000)}', 'js_ver': '20102616', 'js_type': '1',
         'login_sig': ent.get('login_sig') or '',
         'pt_uistyle': '40', 'aid': QQ_PT_APPID, 'daid': '383', 'pt_3rd_aid': QQ_PT_AID, 'has_onekey': '1'}
    try:
        r = ent['s'].get('https://ssl.ptlogin2.qq.com/ptqrlogin', params=p, timeout=15)
        txt = r.text or ''
    except Exception as e:
        return {'state': ent['state'], 'msg': f'查询扫码状态失败: {e}'}
    m = re.search(r"ptuiCB\('(\d+)','\d+','([^']*)','\d+','([^']*)'", txt)
    if not m:
        return {'state': 'waiting', 'msg': '等待扫码…'}
    code, jump, msg = m.groups()
    if code == '65':
        ent['state'] = 'expired'
        return {'state': 'expired', 'msg': '二维码已过期，点一下刷新'}
    if code == '66':
        return {'state': 'waiting', 'msg': '用手机 QQ 扫一下这个二维码'}
    if code == '67':
        return {'state': 'scanned', 'msg': '已扫码，请在手机上点确认'}
    if code != '0':
        ent['state'] = 'failed'
        ent['msg'] = clean_text(msg) or f'登录失败({code})'
        log(f'account: 扫码返回码 {code} {clean_text(msg)}')
        return {'state': 'failed', 'msg': ent['msg']}
    log(f'account: 手机上已确认, 回调地址 {jump[:140]}')
    acc, err = qq_finish_login(ent, jump)
    if not acc:
        ent['state'] = 'failed'
        ent['msg'] = err
        return {'state': 'failed', 'msg': err}
    ent['state'] = 'ok'
    ent['account'] = {'nickname': acc.get('nickname'), 'avatar': acc.get('avatar'), 'uinMasked': qq_mask(acc.get('uin'))}
    _QQ_QR.pop(qid, None)
    return {'state': 'ok', 'msg': '登录成功', 'account': ent['account']}


def qq_mask(uin):
    uin = str(uin or '')
    return (uin[:3] + '****' + uin[-2:]) if len(uin) > 6 else uin


def qq_comm(ck=None):
    uin = qq_uin(ck)
    return {'ct': '24', 'cv': '0', 'v': '0', 'format': 'json', 'inCharset': 'utf-8', 'outCharset': 'utf-8',
            'uin': uin, 'qq': uin, 'platform': 'yqq.json', 'needNewCode': '0', 'tmeAppID': 'qqmusic'}


def qq_musicu(module, method, param, key='req_0', ck=None, timeout=15):
    '''musicu.fcg 统一信封: {comm, req_n:{module, method, param}}'''
    ck = ck or qq_cookies()
    if not ck:
        return None
    s = qq_session(ck)
    body = {'comm': qq_comm(ck), key: {'module': module, 'method': method, 'param': param}}
    r = s.post(QQ_MUSICU, json=body, timeout=timeout)
    d = r.json() or {}
    blk = d.get(key) or {}
    if blk.get('code') not in (0, None):
        log(f'account: musicu {module}.{method} code={blk.get("code")}')
    return blk.get('data') if isinstance(blk.get('data'), dict) else blk


def qq_fcgi(url, params, ck=None, timeout=15):
    '''老式 c.y.qq.com fcgi: 直接返回 data 字段'''
    ck = ck or qq_cookies()
    if not ck:
        return None
    s = qq_session(ck)
    p = {'format': 'json', 'inCharset': 'utf8', 'outCharset': 'utf-8', 'notice': '0',
         'platform': 'yqq.json', 'needNewCode': '0'}
    p.update(params)
    r = s.get(url, params=p, timeout=timeout)
    try:
        r.encoding = 'utf-8'      # 这些 fcgi 常不带 charset, requests 会按 latin-1 解出一堆乱码
    except Exception:
        pass
    d = r.json() or {}
    if d.get('code') not in (0, None):
        log(f'account: fcgi {url.split("/")[-1]} code={d.get("code")}')
    return d.get('data') if isinstance(d.get('data'), dict) else d


def qq_profile(ck=None):
    '''登录态验证 + 昵称/头像/VIP'''
    ck = ck or qq_cookies()
    if not ck:
        return None
    uin = qq_uin(ck)
    if not uin:
        return None
    d = qq_fcgi('https://c.y.qq.com/rsc/fcgi-bin/fcg_get_profile_homepage.fcg',
                {'cid': '205360838', 'userid': uin, 'reqfrom': '1', 'reqtype': '0'}, ck=ck)
    if not isinstance(d, dict):
        return None
    cr = d.get('creator') or {}
    if not cr.get('nick'):
        return None
    return {'loggedIn': True, 'uin': uin, 'nickname': clean_text(cr.get('nick')),
            'avatar': clean_text(cr.get('headpic')), 'vipType': cr.get('vipType') or 0}


QQ_MEMBERSHIP_CACHE = {}
QQ_MEMBERSHIP_RETRY = {}
QQ_MEMBERSHIP_LOCK = threading.Lock()
QQ_MEMBERSHIP_TTL = 120.0
QQ_MEMBERSHIP_RETRY_AFTER = 12.0


def _qq_member_flag(value):
    '''只把接口明确的会员标志当作肯定；缺字段、未知结构不猜。'''
    return value is True or value == 1 or (isinstance(value, str) and value.strip().lower() in ('1', 'true'))


def _qq_vip_display(member):
    '''展示/保存的统一标签：明确结果才给 VIP 或普通账号，未知不当成 0。'''
    return (member.get('label') or 0) if member.get('known') else '会员权益校验中'


def qq_membership(ck=None, timeout=6.0):
    '''实时查 QQ 音乐会员身份，返回 {known, vip, label, stale}。

    账号资料的 vipType 是旧展示字段，当前会员账号也可能为 0；不能拿它或历史
    缓存判断权益。这里只认 VipLogin 的登录态会员应答，且仅在内存缓存结果。
    缓存键是凭据的摘要，不保存明文；失败不伪造普通账号，也不在日志/返回值
    里带响应正文或凭据。播放档位仍应另由引擎实际取流验证，本函数不承诺音质。
    '''
    ck = ck or qq_cookies() or {}
    uin = qq_uin(ck)
    token = str(ck.get('qm_keyst') or ck.get('qqmusic_key') or ck.get('musickey') or '')
    if not uin or not token:
        return {'known': False, 'vip': False, 'label': 0, 'stale': False}
    key = hashlib.sha256((uin + '\0' + token).encode('utf-8')).hexdigest()
    now = time.monotonic()
    with QQ_MEMBERSHIP_LOCK:
        entry = QQ_MEMBERSHIP_CACHE.get(key)
        if entry and now < entry['fresh_until']:
            return {'known': True, 'vip': entry['vip'], 'label': entry['label'], 'stale': False}
        if now < QQ_MEMBERSHIP_RETRY.get(key, 0.0):
            if entry:
                return {'known': True, 'vip': entry['vip'], 'label': entry['label'], 'stale': True}
            return {'known': False, 'vip': False, 'label': 0, 'stale': False}
    try:
        s = qq_session(ck)
        s.headers.pop('Origin', None)
        body = {
            'comm': {'uin': '0', 'ct': '24', 'cv': '4747474', 'format': 'json'},
            'req_0': {'module': 'VipLogin.VipLoginInter', 'method': 'vip_login_base', 'param': {}},
        }
        r = s.post(QQ_MUSICU, json=body, timeout=timeout)
        if r.status_code != 200:
            raise ValueError('membership http status')
        d = r.json()
        blk = d.get('req_0') if isinstance(d, dict) else None
        if not isinstance(blk, dict) or d.get('code') not in (0, '0', None) or blk.get('code') not in (0, '0', None):
            raise ValueError('membership cgi status')
        data = blk.get('data')
        identity = data.get('identity') if isinstance(data, dict) else None
        if not isinstance(identity, dict):
            raise ValueError('membership payload shape')
        vip = _qq_member_flag(data.get('svip')) or _qq_member_flag(identity.get('vip'))
        label = 'VIP' if vip else 0
        with QQ_MEMBERSHIP_LOCK:
            QQ_MEMBERSHIP_CACHE[key] = {'vip': vip, 'label': label, 'fresh_until': now + QQ_MEMBERSHIP_TTL}
            QQ_MEMBERSHIP_RETRY.pop(key, None)
            if len(QQ_MEMBERSHIP_CACHE) > 64:
                for old in sorted(QQ_MEMBERSHIP_CACHE, key=lambda k: QQ_MEMBERSHIP_CACHE[k]['fresh_until'])[:32]:
                    QQ_MEMBERSHIP_CACHE.pop(old, None)
        return {'known': True, 'vip': vip, 'label': label, 'stale': False}
    except Exception:
        # 不回显异常正文：网络库的错误可能带 URL/头部。只返回受控状态。
        with QQ_MEMBERSHIP_LOCK:
            QQ_MEMBERSHIP_RETRY[key] = now + QQ_MEMBERSHIP_RETRY_AFTER
            entry = QQ_MEMBERSHIP_CACHE.get(key)
        if entry:
            return {'known': True, 'vip': entry['vip'], 'label': entry['label'], 'stale': True}
        return {'known': False, 'vip': False, 'label': 0, 'stale': False}


def qq_track(x):
    if not isinstance(x, dict):
        return None
    name = clean_text(x.get('name')) or clean_text(x.get('title')) or clean_text(x.get('songname'))
    if not name:
        return None
    singers = x.get('singer') or x.get('singers') or []
    singer = '、'.join(clean_text(s.get('name')) for s in singers if isinstance(s, dict) and clean_text(s.get('name')))
    singer = singer or clean_text(x.get('singername')) or ''
    album = x.get('album') or {}
    amid = clean_text(album.get('mid')) or clean_text(x.get('albummid'))
    return {'name': name, 'singer': singer, 'album': clean_text(album.get('name')) or clean_text(x.get('albumname')),
            'mid': clean_text(x.get('mid')) or clean_text(x.get('songmid')),
            'songId': int(x.get('id') or x.get('songid') or 0),
            'cover': f'https://y.gtimg.cn/music/photo_new/T002R300x300M000{amid}.jpg' if amid else '',
            'durationS': int(x.get('interval') or x.get('duration') or 0), 'vendor': 'qq'}


def qq_tracks(raw):
    return [t for t in (qq_track(x) for x in (raw or [])) if t]


def qq_diss_tracks(disstid, dirid=0, offset=0, limit=100):
    '''歌单/我喜欢 的曲目. disstid=0 + dirid=201 就是"我喜欢".'''
    disstid, dirid = int(disstid or 0), int(dirid or 0)
    if disstid:
        dirid = 0        # 具体歌单只认 disstid; 前端按文件夹号传 1/2 会把结果带偏
    d = qq_musicu('music.srfDissInfo.DissInfo', 'CgiGetDiss',
                  {'disstid': disstid, 'dirid': dirid, 'tag': True,
                   'song_begin': int(offset or 0), 'song_num': int(limit or 100),
                   'userinfo': True, 'orderlist': True, 'onlysonglist': False})
    if not isinstance(d, dict):
        return {'name': '', 'cover': '', 'total': 0, 'tracks': []}
    info = d.get('dirinfo') or {}
    songs = d.get('songlist') or []
    name = clean_text(info.get('title')) or clean_text(info.get('dissname')) or ''
    cover = clean_text(info.get('picurl')) or clean_text(info.get('logo')) or ''
    return {'name': name, 'cover': cover, 'total': int(d.get('total_song_num') or len(songs)),
            'tracks': qq_tracks(songs)}


def qq_playlists():
    '''我创建的歌单 + 我收藏的歌单'''
    ck = qq_cookies()
    if not ck:
        return None
    uin = qq_uin(ck)
    created, fav = [], []
    d = qq_fcgi('https://c.y.qq.com/rsc/fcgi-bin/fcg_user_created_diss',
                {'hostuin': uin, 'sin': '0', 'size': '200'}, ck=ck)
    for it in ((d or {}).get('disslist') or []):
        if not isinstance(it, dict):
            continue
        nm = clean_text(it.get('diss_name') or it.get('dissname')) or ''
        tid = str(it.get('tid') or '')
        dirid = str(it.get('dirid') or '')
        # tid=0 的是系统目录(QZone背景音乐/本地上传), dirid 201 是我喜欢(单独列); 其余才是真歌单
        if not nm or not tid or tid == '0' or dirid in ('201', '205', '206'):
            continue
        created.append({'id': tid, 'name': nm,
                        'cover': clean_text(it.get('diss_cover')) or clean_text(it.get('logo')),
                        'trackCount': int(it.get('song_cnt') or it.get('songnum') or 0)})
    d2 = qq_fcgi('https://c.y.qq.com/fav/fcgi-bin/fcg_get_profile_order_asset.fcg',
                 {'ct': '20', 'cid': '205360956', 'userid': uin, 'reqtype': '3', 'sin': '0', 'size': '200'}, ck=ck)
    for it in ((d2 or {}).get('cdlist') or []):
        if not isinstance(it, dict):
            continue
        nm = clean_text(it.get('diss_name') or it.get('dissname')) or ''
        if not nm:
            continue
        fav.append({'id': str(it.get('tid') or it.get('dissid') or ''), 'name': nm,
                    'cover': (clean_text(it.get('diss_cover')) or clean_text(it.get('logo'))
                              or clean_text(it.get('cover'))),
                    'trackCount': int(it.get('songnum') or it.get('song_cnt') or 0),
                    'creator': clean_text((it.get('creator') or {}).get('nick') if isinstance(it.get('creator'), dict) else it.get('nickname'))})
    liked = qq_diss_tracks(0, 201, 0, 1)
    return {'created': created, 'fav': fav,
            'liked': {'id': '0', 'dirid': 201, 'name': '我喜欢', 'cover': liked.get('cover') or '',
                      'trackCount': liked.get('total') or 0}}


def qq_daily():
    '''每日推荐: 首页推荐 feed 里挑动态歌单(subtype 510);
    上游被连打时会整轮吐空 —— 空就短歇一下重来, 免得界面闪成 0 首'''
    def once():
        d = qq_musicu('music.recommend.RecommendFeed', 'get_recommend_feed',
                      {'direction': 0, 'page': 1, 's_num': 0, 'v_cache': []})
        dissid, nm = 0, ''
        if isinstance(d, dict):
            for card in (d.get('recomPlaylist', {}).get('data', {}).get('v_hot') or []):
                if isinstance(card, dict) and card.get('content_id'):
                    dissid = str(card.get('content_id'))
                    break
            if not dissid:
                for shelf in (d.get('shelves') or d.get('vecShelf') or []):
                    if not isinstance(shelf, dict):
                        continue
                    if str(shelf.get('subType') or shelf.get('subtype') or '') == '510':
                        dissid = str(shelf.get('id') or shelf.get('content_id') or '')
                        break
        if dissid:
            got = qq_diss_tracks(dissid, 0, 0, 60)
            nm = got.get('name') or ''
            tr = got.get('tracks') or []
            if tr:
                return tr, nm
        fm = qq_musicu('music.radioProxy.MbTrackRadioSvr', 'get_radio_track',
                       {'id': 99, 'num': 30, 'from': 0, 'scene': 0, 'song_ids': []}) or {}
        return qq_tracks(fm.get('tracks') or fm.get('v_song') or []), nm

    tracks, name = [], ''
    for attempt in range(3):
        tracks, name = once()
        if tracks:
            break
        if attempt < 2:
            time.sleep(0.35)
    return {'date': time.strftime('%Y-%m-%d'), 'name': name or '每日推荐', 'tracks': tracks[:30]}


def qq_fm(num=20):
    '''私人FM: QQ 电台接口一次只吐 5 首左右, 循环攒够 num 首(去重);
    被连打时它偶尔整轮吐空 —— 空一次不算完(原来这里直接 break, 冷启动必闪 0 首)'''
    want = max(1, min(50, int(num or 20)))
    out, seen = [], set()
    empty_streak = 0

    def grab():
        d = qq_musicu('music.radioProxy.MbTrackRadioSvr', 'get_radio_track',
                      {'id': 99, 'num': 5, 'from': 0, 'scene': 0, 'song_ids': []})
        return qq_tracks((d or {}).get('tracks') or (d or {}).get('v_song') or []) if isinstance(d, dict) else []

    for _ in range(12):
        got = grab()
        if not got:
            empty_streak += 1
            if empty_streak >= 3:      # 连着三轮都空, 那才是真给不出来
                break
            time.sleep(0.4)
            continue
        empty_streak = 0
        fresh = 0
        for t in got:
            key = t.get('id') or '%s|%s' % (t.get('name'), t.get('singer'))
            if key in seen:
                continue
            seen.add(key)
            out.append(t)
            fresh += 1
        if fresh == 0:            # 一轮全是重复的, 说明电台暂时给不出新的了
            break
        if len(out) >= want:
            break
    return {'tracks': out[:want]}


def acct_status():
    '''登录态总览: 每个平台一条; 前端按 supports 决定显示哪些区块'''
    acct = acct_load()
    out = {}
    for p in ACCT_PLATFORMS:
        key = p['key']
        rec = acct.get(key) or {}
        logged = bool(rec.get('cookies'))
        if logged and key == 'qq':          # QQ 自带轻量 profile 校验, 顺手刷新昵称/头像
            # 资料校验只是刷新展示，不是所有平台的总开关。网络/DNS/上游异常时
            # 若让异常冒到整条 /api/account/status，会把其它平台也一起变成
            # “状态未知”，前端因而收掉所有登录入口。异常时保留已存账号，
            # 会员标签只写“校验中”；只有接口明确答出无效资料才清登录态。
            profile_failed = False
            try:
                prof = qq_profile(rec.get('cookies'))
            except Exception:
                prof = None
                profile_failed = True
                log('account: QQ 在线资料暂不可用，保留本地账号与其它平台状态')
            if prof:
                rec = {**rec, **{f: prof.get(f) for f in ('nickname', 'avatar', 'vipType')}}
                member = qq_membership(rec.get('cookies') or {})
                # 旧个人主页的 vipType 可能对会员返回 0；会员身份只认实时
                # VipLogin 应答。探测暂不可用时明确显示校验中，不冒称普通账号。
                rec = {**rec, 'vipType': _qq_vip_display(member)}
            elif profile_failed:
                rec = {**rec, 'vipType': '会员权益校验中'}
            else:
                logged = False
        if logged and key == 'kugou' and _kugou_account.official_session_ready(rec.get('cookies') or {}):
            # 外层旧接口不认 KugouLite 新票据，不能把旧 vipType=0 当成普通账号展示。
            # 标签只来自官方引擎实测；探测在后台进行，未知时明确显示校验中。
            display_key = _kg_display_key(rec.get('cookies') or {})
            with KG_DISPLAY_LOCK:
                known = KG_DISPLAY_CACHE.get(display_key)
            if known is None:
                rec = {**rec, 'vipType': '会员权益校验中'}
                _kg_warm_vip_display(rec.get('cookies') or {})
            else:
                rec = {**rec, 'vipType': 'VIP' if known else 0}
        out[key] = {
            'key': key, 'label': p['label'], 'mark': p['mark'],
            'mode': p.get('mode') or 'account',
            'supports': {'qr': p['qr'], 'daily': p['daily'], 'fm': p['fm']},
            'cookieHint': p['cookieHint'],
            'loggedIn': logged,
            'nickname': rec.get('nickname') or '',
            'avatar': rec.get('avatar') or '',
            'uinMasked': acct_mask(key, rec),
            'vipType': rec.get('vipType') or 0,
            'savedAt': rec.get('savedAt') or 0}
    return {'ok': True, 'platforms': out}


def acct_login_cookie(raw):
    '''用浏览器里粘来的 Cookie 登录(扫码链路偶尔不下发票据时的兜底)'''
    raw = str(raw or '').strip()
    if not raw:
        return {'ok': False, 'error': '先把 Cookie 粘进来'}
    ck = {}
    for part in re.split(r'[;\n\r]+', raw):
        if '=' in part:
            k, v = part.split('=', 1)
            k, v = k.strip(), v.strip()
            if k:
                ck[k] = v
    uin = qq_uin(ck)
    if not uin or not (ck.get('qm_keyst') or ck.get('qqmusic_key') or ck.get('musickey') or ck.get('p_skey')):
        return {'ok': False, 'error': '没在 Cookie 里找到 uin 或 qm_keyst/qqmusic_key'}
    ck['uin'] = uin
    prof = qq_profile(ck)
    if not prof:
        return {'ok': False, 'error': 'Cookie 能解析，但 QQ 音乐那边没认（过期了或没复制全）'}
    member = qq_membership(ck)
    vip_label = _qq_vip_display(member)
    acct = acct_load()
    acct['qq'] = {'cookies': ck, 'uin': prof.get('uin') or uin, 'nickname': prof.get('nickname'),
                  'avatar': prof.get('avatar'), 'vipType': vip_label, 'savedAt': int(time.time())}
    acct_save(acct)
    log('account: QQ 用 Cookie 登录成功')
    return {'ok': True, 'platform': {
        'loggedIn': True, 'nickname': prof.get('nickname') or '', 'avatar': prof.get('avatar') or '',
        'uinMasked': qq_mask(acct['qq']['uin']), 'vipType': vip_label,
        'savedAt': acct['qq']['savedAt']}}


# ---------------- 多平台账号: 网易云 / 酷狗 / 酷我 ----------------
# 统一契约: POST /api/account/<平台>/<动作>, 动作 ∈ qr / qr_poll / logout / playlists / tracks / daily / fm / cookie
# 每个平台把自己的实现塞进 ACCT_IMPL[平台], 函数签名统一 f(body) -> dict(直接回给前端的 JSON)
ACCT_PLATFORMS = [
    {'key': 'qq', 'label': 'QQ 音乐', 'mark': 'QQ', 'qr': True, 'daily': True, 'fm': True, 'mode': 'account',
     'cookieHint': '把 y.qq.com 的完整 Cookie 粘进来，必须含 uin 和 qm_keyst（或 qqmusic_key）'},
    {'key': 'netease', 'label': '网易云音乐', 'mark': '云', 'qr': True, 'daily': True, 'fm': True, 'mode': 'account',
     'cookieHint': '把 music.163.com 的完整 Cookie 粘进来，必须含 MUSIC_U'},
    {'key': 'kugou', 'label': '酷狗音乐', 'mark': '狗', 'qr': True, 'daily': False, 'fm': False, 'mode': 'account',
     'cookieHint': '推荐在软件内扫码登录，由官方引擎签发新版设备会话；旧版完整网页 Cookie（含 token 和 userid）仍可手动粘贴'},
    {'key': 'kuwo', 'label': '酷我音乐', 'mark': '我', 'qr': False, 'daily': False, 'fm': False, 'mode': 'collect',
     'cookieHint': '酷我没有账号体系，这里放的是酷我官方推荐歌单，点开就能听'},
]
ACCT_BY_KEY = {p['key']: p for p in ACCT_PLATFORMS}
ACCT_IMPL = {}                      # 平台 -> {动作: 函数}, 由下面各平台的实现段填充
ACCT_ACTIONS = ('qr', 'qr_poll', 'logout', 'playlists', 'tracks', 'daily', 'fm', 'cookie', 'add', 'remove')


def acct_mask(key, rec):
    '''账号显示用的打码: QQ 走它自己的规则, 其它平台保留头尾'''
    if key == 'qq':
        return qq_mask((rec or {}).get('uin'))
    uid = str((rec or {}).get('uid') or '')
    if not uid:
        return ''
    if len(uid) <= 5:
        return uid[0] + '*' * max(0, len(uid) - 1)
    return uid[:3] + '*' * 4 + uid[-2:]


def acct_rec(key):
    return acct_load().get(key) or {}


def acct_cookies_of(key):
    return (acct_load().get(key) or {}).get('cookies') or None


def acct_put(key, cookies, **info):
    '''存登录态: cookies 必存, uid/nickname/avatar/vipType 有就存'''
    acct = acct_load()
    rec = {'cookies': cookies, 'savedAt': int(time.time())}
    for f in ('uid', 'uin', 'nickname', 'avatar', 'vipType'):
        v = info.get(f)
        if v not in (None, ''):
            rec[f] = v
    acct[key] = rec
    acct_save(acct)
    return rec


def acct_drop(key):
    acct = acct_load()
    acct.pop(key, None)
    acct_save(acct)


def acct_login_reply(key, prof):
    '''登录成功后回给前端的那段(形状和 acct_status 里的平台对象一致)'''
    p = ACCT_BY_KEY.get(key) or {}
    return {'key': key, 'label': p.get('label') or key, 'mark': p.get('mark') or '',
            'mode': p.get('mode') or 'account',
            'supports': {'qr': p.get('qr', True), 'daily': p.get('daily', False), 'fm': p.get('fm', False)},
            'cookieHint': p.get('cookieHint') or '',
            'loggedIn': True, 'nickname': prof.get('nickname') or '', 'avatar': prof.get('avatar') or '',
            'uinMasked': acct_mask(key, prof), 'vipType': prof.get('vipType') or 0,
            'savedAt': int(time.time())}


def acct_need_login(key):
    p = ACCT_BY_KEY.get(key) or {}
    return {'ok': False, 'loggedIn': False, 'error': f"还没登录{p.get('label') or key}"}


def acct_track(name, singer, album='', sid=0, cover='', durationS=0, mid=''):
    '''统一曲目形状, 和 QQ 那边保持一致, 前端才能复用'''
    name = clean_text(name) or ''
    if not name:
        return None
    return {'name': name, 'singer': clean_text(singer) or '', 'album': clean_text(album) or '',
            'mid': str(mid or ''), 'songId': int(sid or 0), 'cover': str(cover or '').replace('{size}', '300'),
            'durationS': int(durationS or 0)}


def acct_parse_cookie(raw):
    '''把浏览器里粘来的整段 Cookie 拆成 dict'''
    ck = {}
    for part in re.split(r'[;\n\r]+', str(raw or '')):
        if '=' in part:
            k, v = part.split('=', 1)
            k, v = k.strip(), v.strip()
            if k:
                ck[k] = v
    return ck


def acct_dispatch(key, action, body):
    '''返回 None = 这个平台整体没实现(交给上层 404); 其余情况都回一个 JSON dict'''
    impl = ACCT_IMPL.get(key)
    if not impl:
        return None
    fn = impl.get(action)
    if not fn:
        p = ACCT_BY_KEY.get(key) or {}
        return {'ok': False, 'error': f"{p.get('label') or key} 还没有「{action}」这个接口"}
    try:
        return fn(body or {})
    except Exception as e:
        log(f'account: {key}/{action} 出错 {type(e).__name__}: {e}')
        return {'ok': False, 'error': f'{e}'}


# (平台, 动作, 参数) -> (时间, 上一次非空的返回): 上游被连打时会偶尔吐空, 拿它兜一下
_ACCT_LASTGOOD = {}


def acct_keep_good(key, act, resp, tag=''):
    '''daily/fm 这类"每次都该有内容"的接口, 短时间内被连打时上游会偶尔返回空列表
    (实测: 同一秒两个 QQ 每日推荐, 一个 5 首一个 0 首)。
    只有"这次空 + 10 分钟内有非空结果"才拿旧的顶上, 所以用户真的没内容时不会被掩盖。'''
    if not isinstance(resp, dict) or act not in ('daily', 'fm'):
        return resp
    k = (key, act, tag)
    now = time.time()
    if resp.get('tracks'):
        _ACCT_LASTGOOD[k] = (now, resp)
        return resp
    old = _ACCT_LASTGOOD.get(k)
    if old and now - old[0] < 600:
        log(f'account: {key}/{act} 上游这次给空, 拿 {int(now - old[0])} 秒前的 '
            f'{len(old[1].get("tracks") or [])} 首顶上')
        return {**old[1], 'stale': True}
    return resp


# 二维码会话: qrId -> {t, state, msg, ttl, ...平台自己要存的东西}
_ACCT_QR = {}
_ACCT_QR_SEQ = [0]


def acct_qr_new(key, ttl=240, **extra):
    _ACCT_QR_SEQ[0] += 1
    qid = f'{key}-{int(time.time())}-{_ACCT_QR_SEQ[0]}'
    for old in [k for k, v in _ACCT_QR.items() if time.time() - v.get('t', 0) > 1800]:
        _ACCT_QR.pop(old, None)
    ent = {'t': time.time(), 'state': 'waiting', 'msg': '', 'ttl': ttl, 'key': key}
    ent.update(extra)
    _ACCT_QR[qid] = ent
    return qid


def acct_qr_get(qid):
    return _ACCT_QR.get(str(qid or ''))


def qr_png_big(raw, min_side=260):
    '''平台自己返回的二维码图有时只有一百多像素(QQ 旧参数只有 111px), 放到界面上就被插值糊成一片、
    手机扫不出来。小于 min_side 就用最近邻整数倍放大 —— 模块边缘保持锐利, 扫起来最稳。'''
    if not raw:
        return raw
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw))
        w, h = im.size
        side = min(w, h)
        if side >= min_side:
            return raw
        k = max(2, -(-min_side // side))
        buf = io.BytesIO()
        im.convert('RGB').resize((w * k, h * k), Image.NEAREST).save(buf, format='PNG')
        log(f'account: 二维码 {w}x{h} 偏小, 最近邻放大 {k}x → {w * k}x{h * k}')
        return buf.getvalue()
    except Exception as e:
        log(f'account: 二维码放大失败 {e}')
        return raw


def acct_qr_png(text, box=8):
    '''把二维码内容画成 PNG(网易云这类平台图要自己生成; qrcode 缺失时返回空)'''
    import io as _io
    try:
        import qrcode
    except Exception as e:
        log(f'account: 没有 qrcode 库, 画不出二维码 {e}')
        return b''
    try:
        q = qrcode.QRCode(version=None, box_size=box, border=2,
                          error_correction=qrcode.constants.ERROR_CORRECT_M)
        q.add_data(text)
        q.make(fit=True)
        img = q.make_image(fill_color='black', back_color='white')
        buf = _io.BytesIO()
        img.save(buf, format='PNG')
        return buf.getvalue()
    except Exception as e:
        log(f'account: 生成二维码失败 {e}')
        return b''


def acct_cookie_login(key, raw, verify):
    '''通用 Cookie 兜底登录: 解析 -> 平台自己校验 -> 落盘 -> 回复'''
    raw = str(raw or '').strip()
    if not raw:
        return {'ok': False, 'error': '先把 Cookie 粘进来'}
    ck = acct_parse_cookie(raw)
    if not ck:
        return {'ok': False, 'error': '这段 Cookie 里没解析出键值对'}
    prof = verify(ck)
    if not prof:
        return {'ok': False, 'error': 'Cookie 能解析，但平台那边没认（过期了或没复制全）'}
    rec = acct_put(key, ck, **prof)
    p = ACCT_BY_KEY.get(key) or {}
    log(f"account: {p.get('label') or key} 用 Cookie 登录成功 {prof.get('nickname')} ({prof.get('uid')})")
    return {'ok': True, 'platform': acct_login_reply(key, rec)}


# ---------------- 网易云音乐 ----------------
# 读接口先试老的 /api/, 不行再走 weapi 加密(网页版真正在用的那条); 登录那条风控严, 必须能退到 weapi
NCM_TTL = 300
NCM_MODULUS = ('00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a876aea8a5aa76d2e4176'
               '29ec4ee341f56135fccf695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b'
               '424d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7')
NCM_PUBKEY = '010001'
NCM_NONCE = '0CoJUm6Qyw8W8jud'
NCM_IV = '0102030405060708'
NCM_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
                   'Chrome/122.0.0.0 Safari/537.36'),
    'Referer': 'https://music.163.com/',
    'Origin': 'https://music.163.com',
    'Accept': '*/*',
    'Accept-Language': 'zh-CN,zh;q=0.9',
}


def ncm_session(ck=None):
    import requests
    s = requests.Session()
    s.headers.update(NCM_HEADERS)
    s.cookies.update({'os': 'pc', 'appver': '8.9.70', 'osver': '', 'deviceId': 'dongdongmusic'})
    if ck:
        s.cookies.update(ck)
    return s


def ncm_aes(text, key):
    '''weapi 那两层 AES-CBC'''
    import base64
    from Crypto.Cipher import AES
    raw = text.encode('utf-8')
    pad = 16 - len(raw) % 16
    raw += bytes([pad]) * pad
    return base64.b64encode(AES.new(key.encode('utf-8'), AES.MODE_CBC, NCM_IV.encode('utf-8')).encrypt(raw)).decode()


def ncm_rsa(secret):
    '''把随机密钥倒过来当大整数, 用网易那个公开指数/模数加密'''
    num = int(secret[::-1].encode('utf-8').hex(), 16)
    return format(pow(num, int(NCM_PUBKEY, 16), int(NCM_MODULUS, 16)), 'x').zfill(256)


def ncm_weapi(s, path, payload=None, timeout=15, headers=None, out=None):
    text = json.dumps(payload or {}, ensure_ascii=False)
    secret = ''.join(random.choice('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789')
                     for _ in range(16))
    data = {'params': ncm_aes(ncm_aes(text, NCM_NONCE), secret), 'encSecKey': ncm_rsa(secret)}
    r = s.post('https://music.163.com/weapi' + path, data=data, timeout=timeout, headers=headers or {})
    r.encoding = 'utf-8'
    if out is not None:
        out.append(r)                 # 调用方要看响应头(登录票据走 Set-Cookie, 不在 body 里)
    try:
        return r.json()
    except Exception:
        return {'_status': r.status_code, '_raw': r.text[:200]}


def ncm_api(s, path, payload=None, timeout=15):
    '''先老的 /api/, 拿不到 code=200 再退 weapi; 返回最后拿到的那个 dict(可能带诊断字段)'''
    payload = payload or {}
    got = {}
    try:
        r = s.get('https://music.163.com/api' + path, params=payload, timeout=timeout)
        r.encoding = 'utf-8'
        got = r.json()
    except Exception as e:
        got = {'_err': f'{type(e).__name__}: {e}'}
    if isinstance(got, dict) and got.get('code') == 200:
        return got
    try:
        w = ncm_weapi(s, path, payload, timeout=timeout)
        if isinstance(w, dict) and w.get('code') == 200:
            return w
        if isinstance(w, dict) and w.get('code'):
            got = w                      # weapi 的报错更有参考价值
    except Exception as e:
        log(f'  ncm weapi {path} 失败 {type(e).__name__}: {e}')
    return got if isinstance(got, dict) else {}


def ncm_song(x):
    if not isinstance(x, dict):
        return None
    ar = x.get('ar') or x.get('artists') or []
    al = x.get('al') or x.get('album') or {}
    if not isinstance(al, dict):
        al = {}
    dur = int(x.get('dt') or x.get('duration') or 0)
    return acct_track(x.get('name'), '、'.join(a.get('name') for a in ar
                                               if isinstance(a, dict) and a.get('name')),
                      al.get('name'), x.get('id'), al.get('picUrl') or '', dur // 1000)


def ncm_api_post(s, path, data=None, timeout=20):
    '''要 POST 表单的接口(v3/song/detail 这类), 同样先 /api/ 再 weapi'''
    data = data or {}
    got = {}
    try:
        r = s.post('https://music.163.com/api' + path, data=data, timeout=timeout)
        r.encoding = 'utf-8'
        got = r.json()
    except Exception as e:
        got = {'_err': f'{type(e).__name__}: {e}'}
    if isinstance(got, dict) and got.get('code') == 200:
        return got
    try:
        w = ncm_weapi(s, path, data, timeout=timeout)
        if isinstance(w, dict) and w.get('code') == 200:
            return w
        if isinstance(w, dict) and w.get('code'):
            got = w
    except Exception as e:
        log(f'  ncm weapi(POST) {path} 失败 {type(e).__name__}: {e}')
    return got if isinstance(got, dict) else {}


def ncm_songs(rows):
    return [t for t in (ncm_song(x) for x in (rows or [])) if t]


def ncm_profile(ck=None):
    '''能拿到 profile 就说明登录态有效'''
    ck = ck or acct_cookies_of('netease')
    if not ck:
        return None
    d = ncm_api(ncm_session(ck), '/nuser/account/get', {})
    prof = (d or {}).get('profile') or {}
    uid = prof.get('userId') or prof.get('userid')
    if not uid:
        return None
    return {'uid': str(uid), 'nickname': prof.get('nickname') or '',
            'avatar': prof.get('avatarUrl') or '', 'vipType': int(prof.get('vipType') or 0)}


def ncm_chain_id():
    '''官方那张码里带的链路号, 形状: v1_unknown-<随机6位>_web_login_<毫秒时间戳>
    (连开两次官方登录页实测: 第二段每次都变=随机, 尾段就是当次毫秒时间戳)'''
    return 'v1_unknown-%d_web_login_%d' % (random.randint(100000, 999999), int(time.time() * 1000))


def ncm_scan_url(key, chain=None):
    '''二维码里该编码的地址。必须是 APP 现在认的这条 —— 实测官方登录页画的就是它:
      /st/platform/scanlogin?codekey=<unikey>&chainId=...&hdw_device=web&hdw_appid=web&hitExp=1
    老写法 /login?codekey=<unikey> 已经不认了: 码和 key 都正常、轮询一直 801 等扫码,
    APP 扫了不产生任何扫码事件(日志里连 802 都不会有)。'''
    chain = chain or ncm_chain_id()
    return ('https://music.163.com/st/platform/scanlogin?codekey=%s&chainId=%s'
            '&hdw_device=web&hdw_appid=web&hitExp=1' % (key, chain))


def ncm_qr_new():
    '''拿 unikey: 官方页走的是 weapi(加密)那条, 先走它; 失败再退老的明文接口'''
    s = ncm_session()
    key, err, via = '', '', ''
    try:
        d2 = ncm_weapi(s, '/login/qrcode/unikey', {'type': 1})
        key = (d2 or {}).get('unikey') or ''
        if key:
            via = 'weapi'
        else:
            err = 'weapi: ' + json.dumps(d2, ensure_ascii=False)[:160]
    except Exception as e:
        err = f'weapi 失败 {type(e).__name__}: {e}'
    if not key:
        try:
            r = s.post('https://music.163.com/api/login/qrcode/unikey',
                       data={'type': 1, 'timestamp': int(time.time() * 1000)}, timeout=15)
            r.encoding = 'utf-8'
            d = r.json()
            key = (d or {}).get('unikey') or ''
            if key:
                via = '明文接口(老路)'
            else:
                err = (err + ' | 明文: ' + json.dumps(d, ensure_ascii=False)[:160]).strip(' |')
        except Exception as e:
            err = (err + f' | 明文失败 {type(e).__name__}: {e}').strip(' |')
    if not key:
        raise RuntimeError(f'网易云没给二维码（多为风控）: {err[:200]}')
    chain = ncm_chain_id()
    png = acct_qr_png(ncm_scan_url(key, chain))
    if not png:
        raise RuntimeError('本机画不出二维码（缺 qrcode 库）')
    # chain 必须一起存: 轮询时要原样用 x-login-chain-id 头回传, 服务端才认得出这条链路
    qid = acct_qr_new('netease', ttl=NCM_TTL, unikey=key, chain=chain, cookies=s.cookies.get_dict())
    log(f'account: 网易云二维码已生成 {key[:12]}… 链路 {chain[-13:]}（{via}）')
    return qid, png


def ncm_qr_check(qid):
    ent = acct_qr_get(qid)
    if not ent:
        return {'state': 'failed', 'error': '二维码会话丢了，重新生成一张'}
    if ent.get('state') == 'ok':
        return {'state': 'ok', 'nickname': ent.get('nickname') or ''}
    if time.time() - ent.get('t', 0) > ent.get('ttl', NCM_TTL):
        ent['state'] = 'expired'
        return {'state': 'expired'}
    s = ncm_session(ent.get('cookies') or {})
    key = ent.get('unikey') or ''
    # 官方实现(ctWebLogin 前端包实录)轮询时回传这三样, 少一样扫码事件就落不到这条链路上:
    #   header x-login-chain-id=二维码里那个 chainId / X-loginMethod=QrCode / payload 带 noCheckToken
    # 缺了 chainId 的表现: 手机扫码后能到 802(已扫码), 但点确认永远到不了 803, 也就是"扫了登不上"。
    hd = {'X-loginMethod': 'QrCode', 'x-login-chain-id': ent.get('chain') or ''}
    payload = {'key': key, 'type': 1, 'noCheckToken': True, 'ydDeviceToken': ''}
    d, code = {}, None
    holder = []
    try:
        d2 = ncm_weapi(s, '/login/qrcode/client/login', payload, headers=hd, out=holder)   # 官方页也是走 weapi
        if isinstance(d2, dict) and d2.get('code'):
            d, code = d2, d2.get('code')
    except Exception as e:
        d = {'_err': f'weapi {type(e).__name__}: {e}'}
    if code is None:
        try:
            r = s.post('https://music.163.com/api/login/qrcode/client/login',
                       data=dict(payload, timestamp=int(time.time() * 1000)), timeout=15, headers=hd)
            r.encoding = 'utf-8'
            d = r.json()
            code = (d or {}).get('code')
        except Exception as e:
            d = {'_err': f'明文 {type(e).__name__}: {e}'}
            code = None
    if code in (800, 810):                    # 800 老规范过期 / 810 官方枚举 QrCodeStatus.EXPIRED
        ent['state'] = 'expired'
        return {'state': 'expired'}
    if code == 811:                            # 官方枚举 QrCodeStatus.CLOSED: 手机那边取消了
        ent['state'] = 'failed'
        return {'state': 'failed', 'msg': '手机上取消了这次登录，重新扫一次'}
    if code == 8821:                           # 风控要二次验证(官方这时会弹安全验证)
        ent['state'] = 'failed'
        log('account: 网易云要二次验证 code=8821 %s' % json.dumps(d, ensure_ascii=False)[:200])
        return {'state': 'failed', 'msg': '网易云要你先过安全验证，手机上按提示验证完再扫一次'}
    if code == 802:
        if ent.get('state') != 'scanned':
            log('account: 网易云已扫码, 等手机点确认')
        ent['state'] = 'scanned'
        return {'state': 'scanned'}
    if code not in (800, 801, 802, 803, 810, 811, 8821) and ent.get('_dbg') != code:
        # 规范里没有的返回码 / 网络错: 记一行, 免得扫了没反应又查不到原因
        ent['_dbg'] = code
        log('account: 网易云轮询异常 code=%s %s' % (code, json.dumps(d, ensure_ascii=False)[:220]))
    if code != 803:
        return {'state': 'waiting'}
    # 票据不在响应体里: 官方前端是 credentials:"include", 803 带回来的 Set-Cookie 由浏览器 cookie 罐自动收
    # (官方包里没有任何读 body.cookie 的代码)。requests 的 Session 同样自动存 Set-Cookie, 所以两边合并取。
    raw = ((d or {}).get('cookie') or (d or {}).get('cookies')
           or ((d or {}).get('data') or {}).get('cookie') or '')
    jar = {}
    try:
        jar = dict(s.cookies.get_dict() or {})
    except Exception as e:
        log(f'  netease cookie jar 读取失败 {type(e).__name__}: {e}')
    sc = 0
    if holder:
        try:
            sc = len(holder[0].raw.headers.getlist('Set-Cookie'))
        except Exception:
            sc = 0
    ck = acct_parse_cookie(raw)
    ck.update(jar)
    log('account: 网易云扫码确认到位(803): body cookie %d 字节, Set-Cookie %d 条, 会话罐 %d 项 %s'
        % (len(raw), sc, len(jar), sorted(jar.keys())[:12]))
    if not ck.get('MUSIC_U'):
        ent['state'] = 'failed'
        return {'state': 'failed',
                'error': ('扫码确认了，但没拿到登录票据（缺 MUSIC_U）' if ck else '扫码确认了，但一条 cookie 都没收到')}
    prof = ncm_profile(ck)
    if not prof:
        ent['state'] = 'failed'
        return {'state': 'failed', 'error': '票据拿到了，但网易云没认（可能网络被风控）'}
    acct_put('netease', ck, **prof)
    ent['state'] = 'ok'
    ent['nickname'] = prof.get('nickname') or ''
    log(f"account: 网易云扫码登录成功 {prof.get('nickname')} ({prof.get('uid')})")
    return {'state': 'ok', 'nickname': prof.get('nickname') or '', 'platform': prof}


def ncm_playlists():
    ck = acct_cookies_of('netease')
    if not ck:
        return None
    rec = acct_rec('netease')
    uid = rec.get('uid') or (ncm_profile(ck) or {}).get('uid')
    if not uid:
        return None
    d = ncm_api(ncm_session(ck), '/user/playlist',
                {'uid': uid, 'offset': 0, 'limit': 1000, 'includeVideo': 'true'})
    rows = (d or {}).get('playlist') or []
    created, fav, liked = [], [], {}
    for it in rows:
        if not isinstance(it, dict) or not it.get('name'):
            continue
        one = {'id': str(it.get('id') or ''), 'name': clean_text(it.get('name')),
               'cover': clean_text(it.get('coverImgUrl')), 'trackCount': int(it.get('trackCount') or 0),
               'dirid': 0}
        creator = it.get('creator') if isinstance(it.get('creator'), dict) else {}
        if creator.get('nickname'):
            one['creator'] = clean_text(creator.get('nickname'))
        if it.get('specialType') == 5:                   # 我喜欢的音乐
            liked = {'id': one['id'], 'name': one['name'] or '我喜欢的音乐', 'cover': one['cover'],
                     'trackCount': one['trackCount'], 'dirid': 0}
        elif it.get('subscribed'):
            fav.append(one)
        elif it.get('specialType') in (0, None):
            created.append(one)
    if not liked:
        liked = {'id': '', 'name': '我喜欢的音乐', 'cover': '', 'trackCount': 0, 'dirid': 0}
    return {'created': created, 'fav': fav, 'liked': liked}


def ncm_tracks(pid, offset=0, limit=100):
    '''分页走"详情取全量 trackIds -> v3/song/detail 批量取歌":
    /api/playlist/track/all 已 404, 而详情接口的 n 参数不可信(要 1000 首可能只给 6 首)'''
    ck = acct_cookies_of('netease')
    if not ck:
        return None
    s = ncm_session(ck)
    pid = int(pid or 0)
    d = ncm_api(s, '/v6/playlist/detail', {'id': pid, 'n': 1, 's': 8})
    pl = (d or {}).get('playlist') or {}
    name = clean_text(pl.get('name'))
    cover = clean_text(pl.get('coverImgUrl'))
    ids = []
    for it in (pl.get('trackIds') or []):
        if isinstance(it, dict) and it.get('id'):
            ids.append(int(it['id']))
    if not ids:
        ids = [int(t.get('id')) for t in (pl.get('tracks') or [])
               if isinstance(t, dict) and t.get('id')]
    total = int(pl.get('trackCount') or len(ids))
    off = max(0, int(offset or 0))
    page = ids[off:off + int(limit or 100)]
    songs = []
    for i in range(0, len(page), 200):                   # 批量取(500/批实测也行, 200 更稳)
        chunk = page[i:i + 200]
        c = json.dumps([{'id': x} for x in chunk], ensure_ascii=False)
        got = ncm_api_post(s, '/v3/song/detail', {'c': c})
        songs.extend((got or {}).get('songs') or [])
    return {'name': name, 'cover': cover, 'total': total, 'tracks': ncm_songs(songs)}


def ncm_daily():
    ck = acct_cookies_of('netease')
    if not ck:
        return None
    s = ncm_session(ck)
    # 只有 weapi 的 v3 这条路能拿到日推(老 /api/ 和 /weapi/ 不带 v3 都是 code 301)
    d = ncm_api(s, '/v3/discovery/recommend/songs', {'total': 'true'})
    songs = ((d or {}).get('data') or {}).get('dailySongs') or (d or {}).get('recommend') or []
    if not songs:
        d2 = ncm_api(s, '/v1/discovery/recommend/songs', {'limit': 30})
        songs = ((d2 or {}).get('data') or {}).get('dailySongs') or (d2 or {}).get('recommend') or []
    return {'date': time.strftime('%Y-%m-%d'), 'name': '每日推荐', 'tracks': ncm_songs(songs)[:30]}


def ncm_fm(num=20):
    '''网易云私人FM(/api/radio/get)实测一次只给 1 首, 只能慢慢攒'''
    ck = acct_cookies_of('netease')
    if not ck:
        return None
    want = max(1, min(60, int(num or 20)))
    out, seen = [], set()
    for _ in range(min(45, want + 10)):
        d = ncm_api(ncm_session(ck), '/radio/get', {})
        rows = (d or {}).get('data') or []
        if not rows:
            break
        fresh = 0
        for t in ncm_songs(rows):
            key = t.get('songId') or f"{t.get('name')}|{t.get('singer')}"
            if key in seen:
                continue
            seen.add(key)
            out.append(t)
            fresh += 1
        if fresh == 0 or len(out) >= want:
            break
    return {'tracks': out[:want]}


def ncm_action_tracks(body):
    if not acct_cookies_of('netease'):
        return acct_need_login('netease')
    off = int(body.get('offset') or 0)
    got = ncm_tracks(body.get('id'), off, body.get('limit') or 100)
    if got is None:
        return acct_need_login('netease')
    return {'ok': True, 'offset': off, **got}


def ncm_action_playlists(body):
    got = ncm_playlists()
    if got is None:
        return acct_need_login('netease')
    log(f"account: 网易云歌单 创建{len(got.get('created') or [])} 收藏{len(got.get('fav') or [])} "
        f"我喜欢{got.get('liked', {}).get('trackCount')}")
    return {'ok': True, **got}


def ncm_action_daily(body):
    if not acct_cookies_of('netease'):
        return acct_need_login('netease')
    got = ncm_daily() or {'date': '', 'name': '', 'tracks': []}
    log(f"account: 网易云每日推荐 {len(got.get('tracks') or [])} 首")
    return {'ok': True, **got}


def ncm_action_fm(body):
    if not acct_cookies_of('netease'):
        return acct_need_login('netease')
    got = ncm_fm(body.get('num') or 20) or {'tracks': []}
    log(f"account: 网易云私人FM {len(got.get('tracks') or [])} 首")
    return {'ok': True, **got}


def ncm_action_qr(body):
    import base64
    try:
        qid, png = ncm_qr_new()
    except Exception as e:
        log(f'account: 网易云生成二维码失败 {e}')
        return {'ok': False, 'error': f'生成二维码失败：{e}'}
    return {'ok': True, 'qrId': qid, 'expiresIn': NCM_TTL,
            'png': 'data:image/png;base64,' + base64.b64encode(qr_png_big(png)).decode()}


def ncm_action_logout(body):
    acct_drop('netease')
    log('account: 已退出网易云登录')
    return {'ok': True}


ACCT_IMPL['netease'] = {
    'qr': ncm_action_qr,
    'qr_poll': lambda body: {'ok': True, **ncm_qr_check(body.get('qrId'))},
    'logout': ncm_action_logout,
    'playlists': ncm_action_playlists,
    'tracks': ncm_action_tracks,
    'daily': ncm_action_daily,
    'fm': ncm_action_fm,
    'cookie': lambda body: acct_cookie_login('netease', body.get('cookie'), ncm_profile),
}


# ---------------- 酷我音乐: 只给酷我官方的推荐歌单 ----------------
# 实测: wapi.kuwo.cn 裸请求即通(歌单详情/曲目/推荐), 不需要 csrf/kw_token/Referer;
# www 域那套 /api/www/user/* 已整体下线 —— 登录和导入都不做, 这里只读官方推荐
KWO_BASE = 'https://wapi.kuwo.cn/api/www'
KWO_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
          'Chrome/122.0.0.0 Safari/537.36')


def kwo_get(path, params=None, timeout=15):
    import requests
    try:
        r = requests.get(KWO_BASE + path, params={**(params or {}), 'httpsStatus': 1}, timeout=timeout,
                         headers={'User-Agent': KWO_UA, 'Referer': 'https://www.kuwo.cn/'})
        r.encoding = 'utf-8'
        return r.json()
    except Exception as e:
        log(f'  kuwo {path} 出错 {type(e).__name__}: {e}')
        return {}


def kwo_song(x):
    if not isinstance(x, dict):
        return None
    return acct_track(x.get('name'), x.get('artist'), x.get('album'), x.get('rid'),
                      x.get('pic') or '', x.get('duration'))


def kwo_action_playlists(body):
    '''酷我没有账号也没有导入: 能给的只有它自己的推荐歌单(created 永远空)'''
    fav = []
    d = kwo_get('/rcm/index/playlist', {'id': 93, 'pn': 1, 'rn': 12})
    for x in ((d.get('data') or {}).get('list') or []):
        if isinstance(x, dict) and x.get('id') and x.get('name'):
            fav.append({'id': str(x.get('id')), 'name': clean_text(x.get('name')),
                        'cover': clean_text(x.get('img')), 'trackCount': int(x.get('total') or 0),
                        'creator': clean_text(x.get('uname'))})
    log(f'account: 酷我推荐 {len(fav)} 张')
    return {'ok': True, 'mode': 'collect', 'created': [], 'fav': fav,
            'liked': {'id': '', 'name': '我喜欢', 'cover': '', 'trackCount': 0, 'dirid': 0}}


def kwo_action_tracks(body):
    pid = str(body.get('id') or '')
    if not pid.isdigit():
        return {'ok': False, 'error': '歌单号不对'}
    limit = max(1, min(300, int(body.get('limit') or 100)))
    off = max(0, int(body.get('offset') or 0))
    d = kwo_get('/playlist/playListInfo', {'pid': pid, 'pn': off // limit + 1, 'rn': limit})
    data = d.get('data') or {}
    rows = data.get('musicList') or []
    return {'ok': True, 'offset': off, 'name': clean_text(data.get('name')),
            'cover': clean_text(data.get('img')), 'total': int(data.get('total') or len(rows)),
            'tracks': [t for t in (kwo_song(x) for x in rows) if t]}


ACCT_IMPL['kuwo'] = {                            # 酷我: 只读推荐歌单 + 曲目, 没有登录, 也没有导入
    'playlists': kwo_action_playlists,
    'tracks': kwo_action_tracks,
}


# ---------------- 酷狗音乐 ----------------
# 签名: md5(salt + sort("k=v").join("") + body + salt)
#   web salt 用于 login-user.kugou.com(出码/轮询); and salt 用于 gateway.kugou.com(曲目/歌单/账号),
#   而 gateway 那套要靠 x-router 指路 —— 少了就是 404/502
KG_WEB_SALT = 'NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt'
KG_AND_SALT = 'OIlwieks28dk2k092lksi2UIkp'
KG_SRCAPPID = 2919
KG_APPID = 1005
KG_QR_APPID = 1014          # 建码时用的 web appid(和上面 1005 不同是酷狗自己的规矩)
KG_CLIENTVER = 20489
# 1024 位公钥模数(从酷狗 H5 客户端 crypto.js 的 PEM 解出来, 与 DER 逐字节对上), 自己 pow() 就够, 不依赖加密库
KG_RSA_N = ('C8006ED03842D2628209BD314984CA5ED6CFE06E30C95F9D4704D9C49791D7A935BA950ECB0BC8EBF5F5994F0BAC927A7E'
            'B151B3C1DE343303FA539C83136ECCFD7D7E511E2DBCE18EAA9F784C9B50D443E75865979E0A5E216E46C684066A8D6'
            'B998580BBAA22D73F5790286BB14742E83244E44DB6D707FFE162C5C7002D45')
KG_DEVICE_PATH = os.path.join(RUNTIME_DIR, 'kugou_device.json')
KG_UA_PC = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
            'Chrome/131.0.0.0 Safari/537.36')
KG_UA_AND = 'KuGou2012-20489-AndroidPhone-0-0-0-0-0-0-0'


def kg_device():
    '''mid/uuid/dfid 固化成同一个设备身份: gateway 那套签名要用它, 每次都换容易被拒'''
    dev = getattr(kg_device, '_cache', None)
    if dev:
        return dev
    try:
        with open(KG_DEVICE_PATH, 'r', encoding='utf-8') as fp:
            dev = json.load(fp)
    except Exception:
        dev = None
    if not isinstance(dev, dict) or not dev.get('mid'):
        hexs = '0123456789abcdef'
        alnum = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789'
        dev = {'mid': ''.join(random.choice(hexs) for _ in range(32)),
               'dfid': ''.join(random.choice(alnum) for _ in range(25))}
        dev['uuid'] = dev['mid']
        try:
            os.makedirs(RUNTIME_DIR, exist_ok=True)
            with open(KG_DEVICE_PATH, 'w', encoding='utf-8') as fp:
                json.dump(dev, fp, indent=2)
        except Exception as e:
            log(f'account: 保存酷狗设备身份失败 {e}')
    kg_device._cache = dev
    return dev


def kg_sign(params, salt, body=''):
    s = ''.join(sorted(f'{k}={v}' for k, v in (params or {}).items() if k != 'signature'))
    return hashlib.md5((salt + s + body + salt).encode('utf-8')).hexdigest()


def kg_raw_rsa(plain):
    '''cryptoRSAEncrypt: 明文右侧补 0x00 到 128 字节 -> 大端 raw RSA -> 大写 hex 补到 256 位'''
    padded = plain + b'\x00' * max(0, 128 - len(plain))
    num = int.from_bytes(padded, 'big')
    return format(pow(num, 65537, int(KG_RSA_N, 16)), 'x').upper().zfill(256)


def kg_common(extra=None):
    dev = kg_device()
    p = {'dfid': dev['dfid'], 'mid': dev['mid'], 'uuid': dev['uuid'],
         'appid': KG_APPID, 'clientver': KG_CLIENTVER, 'clienttime': int(time.time())}
    if extra:
        p.update(extra)
    return p


def kg_gateway(path, params, body=None, router='', timeout=25):
    import requests
    dev = kg_device()
    headers = {'User-Agent': KG_UA_AND, 'dfid': dev['dfid'], 'mid': dev['mid']}
    if router:
        headers['x-router'] = router
    try:
        if body is None:
            r = requests.get('https://gateway.kugou.com' + path, params=params, headers=headers, timeout=timeout)
        else:
            headers['Content-Type'] = 'application/json'
            r = requests.post('https://gateway.kugou.com' + path, params=params, data=body,
                              headers=headers, timeout=timeout)
        r.encoding = 'utf-8'
        return r.json()
    except Exception as e:
        log(f'  kugou {path} 出错 {type(e).__name__}: {e}')
        return {}


def kg_qr_new():
    '''出码：默认委托官方引擎创建 KugouLite 会话，会员权益才拿得到。

    旧网页扫码只返回 token/userid，缺少引擎 v5 需要的 KUGOU_API_MID 与设备 dfid，
    即使账号确实有 VIP，引擎也只能按匿名标准档处理。只有未启用官方引擎或后端
    没有官方扫码能力时才保留旧网页流程作兼容；该旧流程不能作为会员探测凭据。
    出码用 web 签名; 图是酷狗直接给的 data:image/png;base64 串, 不用自己画。
    参数照 MakcRe/KuGouMusicApi 那份生产实现: 建码用 web 的 appid=1014 并带上 qrcode_txt,
    查状态用 appid=1005 —— 两个 appid 不一样是它本来的设计(会话按 qrcode 字符串认, 实测都查得到)。'''
    if GO_ENABLED:
        be = _kg_qr_backend()
        creator = getattr(be, 'qr_login_create', None)
        if callable(creator):
            import base64
            try:
                session = creator('kugou', timeout=20.0)
            except Exception as err:
                log(f'account: 酷狗官方登录出码失败 {type(err).__name__}')
                raise RuntimeError('酷狗官方登录通道暂时不可用，请稍后重试') from None
            qr_url = str(session.get('url') or '')
            png = acct_qr_png(qr_url, box=8)
            if not png:
                raise RuntimeError('本机画不出二维码（缺 qrcode 库）')
            qid = acct_qr_new('kugou', ttl=300, official=True, qr_key=session.get('key') or '')
            log('account: 酷狗官方会员登录二维码已生成')
            return qid, 'data:image/png;base64,' + base64.b64encode(qr_png_big(png)).decode()
    return kg_qr_new_legacy()


def kg_qr_new_legacy():
    '''旧网页通道（兼容回退，只产出 token/userid，不作为会员音质凭据）。'''
    import requests
    dev = kg_device()
    p = {'appid': KG_QR_APPID, 'type': 1, 'plat': 4, 'srcappid': KG_SRCAPPID, 'clientver': KG_CLIENTVER,
         'clienttime': int(time.time()), 'mid': dev['mid'], 'uuid': dev['uuid'],
         'qrcode_txt': 'https://h5.kugou.com/apps/loginQRCode/html/index.html?appid=%d&' % KG_APPID}
    p['signature'] = kg_sign(p, KG_WEB_SALT)
    r = requests.get('https://login-user.kugou.com/v2/qrcode', params=p, timeout=15,
                     headers={'User-Agent': KG_UA_PC})
    r.encoding = 'utf-8'
    d = r.json()
    data = d.get('data') if isinstance(d.get('data'), dict) else {}
    qr = str(data.get('qrcode') or '')
    img = str(data.get('qrcode_img') or '')
    if not qr:
        raise RuntimeError(f"酷狗没给二维码: {json.dumps(d, ensure_ascii=False)[:160]}")
    if img.startswith('data:image'):
        try:
            import base64 as _b64
            head, _sep, b64s = img.partition(',')
            img = head + ',' + _b64.b64encode(qr_png_big(_b64.b64decode(b64s))).decode()
        except Exception as e:
            log(f'account: 酷狗二维码放大失败 {e}')
    if not img:
        # 酷狗这个 qrcode_img 时有时无(同样参数这次就没有), 所以图自己画:
        # 内容照它 H5 登录页拼 —— 这条 URL 是我用 pyzbar 反解真实客户端返回的那张图拿到的
        import base64
        png = acct_qr_png('https://h5.kugou.com/apps/loginQRCode/html/index.html?appid=%d&qrcode=%s'
                          % (KG_APPID, qr))
        if png:
            img = 'data:image/png;base64,' + base64.b64encode(qr_png_big(png)).decode()
    if not img:
        raise RuntimeError(f"酷狗没给二维码: {json.dumps(d, ensure_ascii=False)[:160]}")
    qid = acct_qr_new('kugou', ttl=300, qrcode=qr)
    log(f'account: 酷狗二维码已生成 {qr[:12]}…')
    return qid, img


def kg_qr_check(qid):
    '''状态: 0 过期 / 1 等扫码 / 2 扫了待确认 / 4 成功(带 token+userid)'''
    ent = acct_qr_get(qid)
    if not ent:
        return {'state': 'failed', 'error': '二维码会话丢了，重新生成一张'}
    if ent.get('state') == 'ok':
        return {'state': 'ok', 'nickname': ent.get('nickname') or ''}
    if time.time() - ent.get('t', 0) > ent.get('ttl', 300):
        ent['state'] = 'expired'
        return {'state': 'expired'}
    if ent.get('official'):
        try:
            be = _kg_qr_backend()
            checker = getattr(be, 'qr_login_check', None)
            if not callable(checker):
                raise RuntimeError('official login unavailable')
            result = checker(ent.get('qr_key') or '', 'kugou', timeout=20.0)
        except Exception as err:
            log(f'account: 酷狗官方登录轮询失败 {type(err).__name__}')
            return {'state': 'waiting', 'msg': '登录通道暂时没有响应，请稍后再试'}
        status = str(result.get('status') or 'failed')
        if status == 'waiting':
            return {'state': 'waiting'}
        if status == 'scanned':
            ent['state'] = 'scanned'
            return {'state': 'scanned'}
        if status == 'expired':
            ent['state'] = 'expired'
            return {'state': 'expired'}
        if status != 'success':
            return {'state': 'failed', 'error': '酷狗登录没有完成，请重新生成二维码'}
        ck = result.get('cookies') or {}
        _kugou_account.clear_cache()
        with KG_DISPLAY_LOCK:
            KG_DISPLAY_CACHE.clear()
        old = acct_rec('kugou') or {}
        try:
            prof = kg_profile(ck) or {}
        except Exception:
            prof = {}
        # 外层账号资料只用于显示/兼容旧功能；会员判定只认引擎基于新 Cookie 的实测。
        if not prof.get('nickname') and old.get('nickname'):
            prof['nickname'] = old.get('nickname')
        if not prof.get('avatar') and old.get('avatar'):
            prof['avatar'] = old.get('avatar')
        if not prof.get('uid'):
            prof['uid'] = str(ck.get('userid') or '')
        acct_put('kugou', ck, **{k: prof.get(k) for k in ('uid', 'nickname', 'avatar', 'vipType') if prof.get(k) not in (None, '')})
        try:
            _go_backend().invalidate_vip_cache()
        except Exception:
            pass
        _kg_warm_vip_display(ck)
        ent['state'] = 'ok'
        ent['nickname'] = prof.get('nickname') or ''
        log(f"account: 酷狗官方会员登录成功 {prof.get('nickname') or ''} ({prof.get('uid') or ''})")
        return {'state': 'ok', 'nickname': prof.get('nickname') or ''}
    import requests
    dev = kg_device()
    p = {'plat': 4, 'appid': KG_APPID, 'srcappid': KG_SRCAPPID, 'qrcode': ent.get('qrcode') or '',
         'clientver': KG_CLIENTVER, 'clienttime': int(time.time()), 'dfid': dev['dfid'],
         'mid': dev['mid'], 'uuid': dev['uuid']}
    p['signature'] = kg_sign(p, KG_WEB_SALT)
    r = requests.get('https://login-user.kugou.com/v2/get_userinfo_qrcode', params=p, timeout=15,
                     headers={'User-Agent': KG_UA_PC})
    r.encoding = 'utf-8'
    d = r.json()
    data = d.get('data') if isinstance(d.get('data'), dict) else {}
    st = str(data.get('status'))
    if st == '0':
        ent['state'] = 'expired'
        return {'state': 'expired'}
    if st == '2':
        ent['state'] = 'scanned'
        return {'state': 'scanned'}
    if st != '4':
        return {'state': 'waiting'}
    token = str(data.get('token') or '')
    userid = str(data.get('userid') or data.get('uid') or '')
    if not token or not userid:
        return {'state': 'scanned',
                'error': f'扫码过了但没给票据: {json.dumps(data, ensure_ascii=False)[:140]}'}
    ck = {'token': token, 'userid': userid}
    prof = kg_profile(ck) or {}
    prof.setdefault('uid', userid)
    prof.setdefault('nickname', str(data.get('nickname') or ''))
    prof.setdefault('avatar', str(data.get('pic') or ''))
    acct_put('kugou', ck, **prof)
    ent['state'] = 'ok'
    ent['nickname'] = prof.get('nickname') or ''
    log(f"account: 酷狗扫码登录成功 {prof.get('nickname')} ({userid})")
    return {'state': 'ok', 'nickname': prof.get('nickname') or ''}


def kg_profile(ck=None):
    '''能拿到 data 就说明 token 有效(20017 = token 无效, 说明签名那套全对)'''
    ck = ck if isinstance(ck, dict) else (acct_cookies_of('kugou') or {})
    token, userid = str(ck.get('token') or ''), str(ck.get('userid') or '')
    if not token or not userid:
        return None
    ct = int(time.time())
    inner = json.dumps({'token': token, 'clienttime': ct}, separators=(',', ':'))
    body = json.dumps({'visit_time': ct, 'usertype': 1, 'p': kg_raw_rsa(inner.encode('utf-8')),
                       'userid': int(userid) if userid.isdigit() else userid},
                      separators=(',', ':'))
    p = kg_common({'plat': 1, 'token': token, 'userid': userid})
    p['signature'] = kg_sign(p, KG_AND_SALT, body)
    d = kg_gateway('/v2/get_my_info', p, body=body, router='usercenter.kugou.com')
    if d.get('status') == 1 and isinstance(d.get('data'), dict):
        info = d['data']
        return {'uid': str(info.get('userid') or userid),
                'nickname': str(info.get('nickname') or info.get('username') or info.get('name') or ''),
                'avatar': str(info.get('pic') or info.get('headimg') or info.get('img') or ''),
                'vipType': int(info.get('vip_type') or info.get('viptype') or 0)}
    log(f"account: 酷狗 get_my_info 没通过 error_code={d.get('error_code')} "
        f"{json.dumps(d, ensure_ascii=False)[:160]}")
    return None


def kg_looks_like_list(x):
    if not isinstance(x, dict):
        return False
    keys = set(x.keys())
    idk = {'global_collection_id', 'listid', 'specialid', 'slid', 'list_id', 'collection_id'}
    namek = {'listname', 'specialname', 'name', 'list_name', 'title'}
    return bool(keys & idk) and bool(keys & namek)


def kg_walk_lists(obj, out=None, depth=0):
    '''get_all_list 的返回结构官方没文档、也没有真 token 验证过, 所以到处找"看起来像歌单"的对象'''
    if out is None:
        out = []
    if depth > 6:
        return out
    if isinstance(obj, dict):
        if kg_looks_like_list(obj):
            out.append(obj)
        for v in obj.values():
            kg_walk_lists(v, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            kg_walk_lists(v, out, depth + 1)
    return out


def kg_list_id(x, userid=''):
    gcid = str(x.get('global_collection_id') or x.get('collection_id') or '')
    if gcid:
        return gcid
    slid = x.get('slid') or x.get('specialid') or x.get('listid') or x.get('list_id')
    if slid and userid:
        return f'collection_3_{userid}_{slid}_0'
    return str(slid or '')


def kg_playlists():
    ck = acct_cookies_of('kugou') or {}
    token, userid = str(ck.get('token') or ''), str(ck.get('userid') or '')
    if not token or not userid:
        return None
    body = json.dumps({'userid': int(userid) if userid.isdigit() else userid, 'token': token,
                       'total_ver': 979, 'type': 2, 'page': 1, 'pagesize': 100},
                      separators=(',', ':'))
    p = kg_common({'plat': 1, 'token': token, 'userid': userid})
    p['signature'] = kg_sign(p, KG_AND_SALT, body)
    d = kg_gateway('/v7/get_all_list', p, body=body, router='cloudlist.service.kugou.com')
    rows = kg_walk_lists(d)
    if not rows:
        log('account: 酷狗 get_all_list 没解析出歌单, 原始返回 = '
            + json.dumps(d, ensure_ascii=False)[:600])
        return {'created': [], 'fav': [],
                'liked': {'id': '', 'name': '我喜欢', 'cover': '', 'trackCount': 0, 'dirid': 0}}
    created, liked, seen = [], {}, set()
    for x in rows:
        lid = kg_list_id(x, userid)
        nm = clean_text(x.get('listname') or x.get('specialname') or x.get('name') or x.get('title'))
        if not lid or not nm or lid in seen:
            continue
        seen.add(lid)
        one = {'id': lid, 'name': nm,
               'cover': clean_text(x.get('pic') or x.get('imgurl') or x.get('img') or x.get('cover')),
               'trackCount': int(x.get('songcount') or x.get('song_count') or x.get('count')
                                 or x.get('total') or 0)}
        who = clean_text(x.get('nickname') or x.get('username'))
        if who:
            one['creator'] = who
        if '喜欢' in nm:                       # 酷狗没有独立红心接口, 我喜欢就是一张默认歌单
            liked = {'id': lid, 'name': nm, 'cover': one['cover'],
                     'trackCount': one['trackCount'], 'dirid': 0}
        else:
            created.append(one)
    if not liked:
        liked = {'id': '', 'name': '我喜欢', 'cover': '', 'trackCount': 0, 'dirid': 0}
    return {'created': created, 'fav': [], 'liked': liked}


def kg_song(x):
    if not isinstance(x, dict):
        return None
    raw = clean_text(x.get('name')) or ''
    singer = ''
    si = x.get('singerinfo')
    if isinstance(si, list) and si and isinstance(si[0], dict):
        singer = clean_text(si[0].get('name')) or ''
    title = raw
    if singer and raw.startswith(singer + ' - '):        # 这接口的 name 是"歌手 - 歌名"
        title = raw[len(singer) + 3:]
    elif ' - ' in raw and not singer:
        singer, title = raw.split(' - ', 1)
    album = x.get('albuminfo') if isinstance(x.get('albuminfo'), dict) else {}
    return acct_track(title, singer, album.get('name'),
                      x.get('audio_id') or x.get('album_audio_id') or x.get('mixsongid') or 0,
                      clean_text(x.get('cover')) or clean_text(x.get('img')),
                      int(x.get('timelen') or 0) // 1000)


def kg_tracks(gcid, offset=0, limit=30):
    '''曲目: and 签名, 只带 dfid/mid 两个头 —— 千万别加 x-router'''
    p = kg_common({'area_code': 1, 'begin_idx': int(offset or 0), 'plat': 1, 'type': 1, 'mode': 1,
                   'personal_switch': 1, 'pagesize': max(1, min(100, int(limit or 30))),
                   'extend_fields': 'abtags,hot_cmt,popularization',
                   'global_collection_id': str(gcid)})
    p['signature'] = kg_sign(p, KG_AND_SALT, '')         # extend_fields 用未编码的原值进签名
    d = kg_gateway('/pubsongs/v2/get_other_list_file_nofilt', p)
    data = d.get('data') if isinstance(d.get('data'), dict) else {}
    info = data.get('list_info') if isinstance(data.get('list_info'), dict) else {}
    songs = data.get('songs') or []
    return {'name': clean_text(info.get('listname') or info.get('name') or info.get('specialname')),
            'cover': clean_text(info.get('pic') or info.get('imgurl')),
            'total': int(data.get('count') or info.get('songcount') or len(songs)),
            'tracks': [t for t in (kg_song(x) for x in songs) if t]}


def kg_action_qr(body):
    try:
        qid, img = kg_qr_new()
    except Exception as e:
        log(f'account: 酷狗生成二维码失败 {e}')
        return {'ok': False, 'error': f'生成二维码失败：{e}'}
    return {'ok': True, 'qrId': qid, 'expiresIn': 300, 'png': img}


def kg_action_playlists(body):
    ck = acct_cookies_of('kugou') or {}
    if not ck:
        return acct_need_login('kugou')
    if _kugou_account.official_session_ready(ck):
        try:
            got = _kugou_account.fetch_playlists(ck)
        except _kugou_account.KugouAccountError as err:
            log(f'account: 酷狗官方账号歌单读取失败（{type(err).__name__}）')
            return {'ok': False, 'loggedIn': True, 'error': f'歌单读取失败：{err}'}
        except Exception as err:
            log(f'account: 酷狗官方账号歌单适配异常（{type(err).__name__}）')
            return {'ok': False, 'loggedIn': True, 'error': '歌单读取失败，请稍后重试'}
        prof = got.pop('profile', {}) or {}
        rec = acct_rec('kugou') or {}
        patch = {}
        if prof.get('nickname') and not rec.get('nickname'):
            patch['nickname'] = prof['nickname']
        if prof.get('avatar') and not rec.get('avatar'):
            patch['avatar'] = prof['avatar']
        if patch:
            try:
                acct = acct_load()
                if isinstance(acct.get('kugou'), dict):
                    acct['kugou'].update(patch)
                acct_save(acct)
            except Exception as err:
                log(f'account: 酷狗资料显示字段更新跳过（{type(err).__name__}）')
        log(f"account: 酷狗官方云歌单 {len(got.get('created') or [])} 张, "
            f"我喜欢 {got.get('liked', {}).get('trackCount')}")
        return {'ok': True, **got}
    got = kg_playlists()
    if got is None:
        return acct_need_login('kugou')
    log(f"account: 酷狗歌单 {len(got.get('created') or [])} 张, "
        f"我喜欢 {got.get('liked', {}).get('trackCount')}")
    return {'ok': True, **got}


def kg_action_tracks(body):
    ck = acct_cookies_of('kugou') or {}
    if not ck:
        return acct_need_login('kugou')
    off = int(body.get('offset') or 0)
    if _kugou_account.official_session_ready(ck):
        try:
            got = _kugou_account.fetch_tracks(ck, body.get('id'), off, body.get('limit') or 30)
        except _kugou_account.KugouAccountError as err:
            log(f'account: 酷狗官方云歌单曲目读取失败（{type(err).__name__}）')
            return {'ok': False, 'loggedIn': True, 'error': f'歌单曲目读取失败：{err}'}
        except Exception as err:
            log(f'account: 酷狗官方云歌单曲目适配异常（{type(err).__name__}）')
            return {'ok': False, 'loggedIn': True, 'error': '歌单曲目读取失败，请稍后重试'}
        return {'ok': True, 'offset': off, **got}
    return {'ok': True, 'offset': off, **kg_tracks(body.get('id'), off, body.get('limit') or 30)}


def kg_action_logout(body):
    _kugou_account.clear_cache()
    with KG_DISPLAY_LOCK:
        KG_DISPLAY_CACHE.clear()
    acct_drop('kugou')
    log('account: 已退出酷狗登录')
    return {'ok': True}


ACCT_IMPL['kugou'] = {
    'qr': kg_action_qr,
    'qr_poll': lambda body: {'ok': True, **kg_qr_check(body.get('qrId'))},
    'logout': kg_action_logout,
    'playlists': kg_action_playlists,
    'tracks': kg_action_tracks,
    'cookie': lambda body: acct_cookie_login('kugou', body.get('cookie'), kg_profile),
}


class Handler(BaseHTTPRequestHandler):
    server_version = 'DongDongMusic/1.0'
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):  # 静音: 我们自己写日志
        pass

    def handle_one_request(self):
        # 播放器/轮询随时可能掐断连接, 这属于正常行为, 别让它往日志里刷 traceback
        try:
            return BaseHTTPRequestHandler.handle_one_request(self)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError):
            self.close_connection = True

    # ---------- helpers ----------
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _text(self, text, code=200, ctype='text/plain; charset=utf-8'):
        body = text.encode('utf-8') if isinstance(text, str) else text
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _bytes(self, data, ctype='application/octet-stream', cache='public, max-age=86400'):
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', cache)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def _body_json(self):
        try:
            n = int(self.headers.get('Content-Length') or 0)
        except Exception:
            n = 0
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode('utf-8'))
        except Exception:
            return {}

    def _send_file(self, path, ctype=None):
        '''支持 Range 的本地文件发送'''
        try:
            size = os.path.getsize(path)
        except Exception:
            return self._json({'error': 'not found'}, 404)
        ctype = ctype or MIME_BY_EXT.get(os.path.splitext(path)[1].lstrip('.').lower()) or mimetypes.guess_type(path)[0] or 'application/octet-stream'
        start, end = 0, size - 1
        rng = self.headers.get('Range')
        code = 200
        if rng:
            m = re.match(r'bytes=(\d*)-(\d*)', rng.strip())
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = int(m.group(2))
                if not m.group(1) and m.group(2):
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                if start > end:
                    start = end
                code = 206
        length = max(0, end - start + 1)
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Length', str(length))
        if code == 206:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command == 'HEAD':
            return
        with open(path, 'rb') as fp:
            fp.seek(start)
            remain = length
            while remain > 0:
                chunk = fp.read(min(262144, remain))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except Exception:
                    return
                remain -= len(chunk)

    # ---------- routes ----------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urlparse(self.path)
        route, q = u.path, parse_qs(u.query)
        if not route.startswith('/api/tray') and not (route == '/api/desktop-lyrics/state' and q.get('worker')):
            # 托盘/桌面歌词窗口自己的轮询不算"主界面有人在用", 否则主窗口关了以后永远不挂起。
            LAST_HIT[0] = time.time()
            TRAY['seen'] = time.time()
        try:
            if route in ('/', '/index.html'):
                return self._send_file(os.path.join(WEB_DIR, 'index.html'), 'text/html; charset=utf-8')
            if route.startswith('/web/'):
                target = os.path.normpath(os.path.join(WEB_DIR, route[5:]))
                if not target.startswith(WEB_DIR):
                    return self._json({'error': 'forbidden'}, 403)
                if not os.path.exists(target):
                    return self._json({'error': 'not found'}, 404)
                return self._send_file(target)
            if route == '/favicon.ico':
                icon = ICON_PATH
                if os.path.exists(icon):
                    return self._bytes(open(icon, 'rb').read(), 'image/x-icon')
                return self._bytes(b'', 'image/x-icon')
            if route == '/api/tray':
                return self._json(tray_info())
            if route == '/api/performance':
                return self._json(performance_probe.status())
            if route == '/api/desktop-lyrics/status':
                return self._json(DESKTOP_LYRICS.status())
            if route == '/api/desktop-lyrics/state':
                return self._json(DESKTOP_LYRICS.state_for_worker())
            if route == '/api/cache':
                return self._json(cache_report())
            if route == '/api/health':
                eng = go_engine_health() if GO_ENABLED else {
                    'engine': 'musicdl-legacy', 'engineLabel': 'musicdl（回滚模式）',
                    'version': MUSICDL_VERSION, 'running': bool(musicdl_mod), 'pid': 0}
                return self._json({'ok': True, 'musicdl': MUSICDL_VERSION, 'import_error': IMPORT_ERROR,
                                   'sources': len(all_sources()), 'save_dir': library_dir(),
                                   'pid': os.getpid(), 'started': START_TIME,
                                   'app': APP_VERSION, 'frameless': bool(CONFIG.get('frameless', True)),
                                   'engine': eng.get('engine', 'go-music-lib'), 'engineLabel': eng.get('engineLabel', ''),
                                   'goVersion': _online_go.BACKEND_VERSION if GO_ENABLED else '',
                                   'backend': eng})
            if route == '/api/vip-source':
                # 只报告是否有经引擎实测的会员音源与平台标签，不返回账号、Cookie、
                # 昵称或设置正文。未确认时不推断；前端无需依赖此接口即可自动生效。
                enabled = bool(CONFIG.get('vip_source_priority', True))
                active = _go_vip_active()
                return self._json({
                    'ok': True, 'enabled': enabled, 'active': bool(active),
                    'sources': [{'id': s, 'label': SOURCE_LABELS.get(s, s)} for s in active],
                })
            if route == '/api/sources':
                return self._json({'sources': source_catalog(), 'picked': CONFIG.get('music_sources') or COMMON_SOURCES,
                                   'size': CONFIG.get('search_size_per_source', 5)})
            if route == '/api/playback-sources':
                return self._json({'sources': playback_source_catalog()})
            if route == '/api/config':
                safe = dict(CONFIG)
                safe['save_dir'] = library_dir()
                return self._json(safe)
            if route == '/api/search':
                kw = (q.get('kw') or [''])[0].strip()
                srcs = [s for s in (q.get('srcs') or [''])[0].split(',') if s]
                try:
                    size = int((q.get('n') or ['5'])[0])
                except Exception:
                    size = 5
                if not kw:
                    return self._json({'error': 'empty keyword'}, 400)
                if not GO_ENABLED and not musicdl_mod:
                    return self._json({'error': f'musicdl 不可用: {IMPORT_ERROR}'}, 500)
                note_keyword(kw)
                return self._json({'job': start_search(kw, srcs, size, diag=(q.get('dbg') or [''])[0] == '1')})
            if route.startswith('/api/search/'):
                jid = route.rsplit('/', 1)[-1]
                with ST.lock:
                    job = ST.jobs.get(jid)
                if not job:
                    return self._json({'error': 'no such job'}, 404)
                with ST.lock:
                    return self._json({'jid': jid, 'done': job['done'], 'results': list(job['results']),
                                       'progress': dict(job['progress']), 'keyword': job['keyword'],
                                       'label': job.get('label') or job['keyword'], 'kind': job.get('kind', 'search'),
                                       'note': job.get('note', ''), 'diag': job.get('diag') or {}})
            if route == '/api/stream':
                return self._proxy_stream((q.get('sid') or [''])[0])
            if route == '/api/item':
                sid = (q.get('sid') or [''])[0]
                with ST.lock:
                    item = ST.items.get(sid)
                return self._json({'item': dict(item) if item else None})
            if route == '/api/img':
                return self._proxy_image((q.get('u') or [''])[0])
            if route == '/api/pl':
                return self._json(pl_overview())
            if route == '/api/pl/songs':
                list_id = (q.get('listId') or ['liked'])[0]
                try:
                    offset = max(0, int((q.get('offset') or ['0'])[0]))
                    limit = min(1000, max(1, int((q.get('limit') or ['200'])[0])))
                except Exception:
                    offset, limit = 0, 200
                lst = pl_list_by_id(list_id)
                if lst is None:
                    return self._json({'error': '没有这张歌单'}, 404)
                with PL_LOCK:
                    songs = [pl_pub(s) for s in (lst.get('songs') or [])[offset:offset + limit]]
                    total = len(lst.get('songs') or [])
                return self._json({'ok': True, 'id': lst.get('id'), 'name': lst.get('name'),
                                   'builtin': bool(lst.get('builtin')), 'songs': songs,
                                   'total': total, 'offset': offset, 'limit': limit})
            if route == '/api/pl/export':
                list_id = (q.get('listId') or ['liked'])[0]
                fmt = ((q.get('fmt') or ['json'])[0] or 'json').lower()
                lst = pl_list_by_id(list_id)
                if lst is None:
                    return self._json({'error': '没有这张歌单'}, 404)
                songs = lst.get('songs') or []
                if fmt in ('m3u', 'm3u8'):
                    text = pl_m3u(songs)
                    fname = f"{lst.get('name') or 'playlist'}.m3u8"
                    ctype = 'audio/x-mpegurl; charset=utf-8'
                else:
                    text = json.dumps({'version': 1, 'name': lst.get('name'), 'songs': songs},
                                      ensure_ascii=False, indent=2)
                    fname = f"{lst.get('name') or 'playlist'}.json"
                    ctype = 'application/json; charset=utf-8'
                data = text.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Content-Disposition', 'attachment; filename="%s"' % quote(fname))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                return self.wfile.write(data)
            if route == '/api/cover':
                return self._proxy_cover((q.get('sid') or [''])[0], (q.get('v') or [''])[0])
            if route == '/api/lyric':
                sid = (q.get('sid') or [''])[0]
                return self._text(lyric_for_sid(sid))
            if route == '/api/tasks':
                with ST.lock:
                    tasks = sorted(ST.tasks.values(), key=lambda t: t['created'], reverse=True)[:200]
                    snap = [dict(t) for t in tasks]
                for t in snap:
                    t.pop('started', None)
                return self._json({'tasks': snap})
            if route == '/api/library':
                force = (q.get('force') or ['0'])[0] == '1'
                items = scan_library(force=force)
                return self._json({'items': items, 'dir': library_dir()})
            if route == '/api/library/lyric':
                item = find_lib_item((q.get('id') or [''])[0])
                if not item:
                    return self._text('')
                return self._text(local_lyric(item) or '')
            if route == '/api/reco/topics':
                with ST.lock:
                    pls = dict(ST.history.get('topic_playlists') or {})
                go_charts = [c for c in RECO_CHARTS if c.get('source') == 'NeteaseMusicClient'] if GO_ENABLED else RECO_CHARTS
                return self._json({'topics': RECO_TOPICS, 'charts': go_charts, 'seeds': reco_seeds(6),
                                   'playlists': pls, 'libCount': len(ST.lib_items)})
            if route == '/api/dbg':
                # [本地补丁] 页面探针(?dbg=1 时才有)把"切视图之后某一刻"的镜片数、还在跑的
                # 动画数、卡片的 backdrop-filter 计算值回传过来, 直接写进 app.log ——
                # 毫秒级的事情录屏看不清, 得让页面自己报。
                try:
                    log('DBG', unquote(q.get('d', [''])[0])[:500])
                except Exception as _e:
                    log('DBG failed:', _e)
                return self._json({'ok': True})
            if route == '/api/about':
                return self._json(about_info())
            if route == '/api/changelog':
                return self._json(read_changelog())
            if route == '/api/update/check':
                return self._json(update_check(force=bool((q.get('force') or [''])[0])))
            if route == '/api/wallpaper':
                return self._json(we_info())
            if route == '/api/media':
                # 背景图/背景视频专用: 只放行图片和视频扩展名, 别的路径一律不出
                p = unquote((q.get('path') or [''])[0] or '')
                p = os.path.abspath(p)
                if not os.path.isfile(p) or os.path.splitext(p)[1].lower() not in MEDIA_EXTS:
                    return self._json({'error': '只发图片/视频文件'}, 400)
                return self._send_file(p)
            if route.startswith('/weweb/'):
                # 网页壁纸: 把壁纸文件夹整份搬进来 (相对路径要能对上, 所以走路径而不是查询串),
                # 只放行 Wallpaper Engine 目录下的、扩展名白名单内的文件
                import base64 as _b64
                try:
                    rest = route[len('/weweb/'):]
                    token, _, rel = rest.partition('/')
                    root = _b64.urlsafe_b64decode(token + '=' * (-len(token) % 4)).decode('utf-8', 'replace')
                except Exception:
                    return self._json({'error': '网页壁纸路径读不出来'}, 400)
                root = os.path.abspath(root)
                if not we_dir_allowed(root):
                    return self._json({'error': '这个目录不在 Wallpaper Engine 下'}, 403)
                p = os.path.abspath(os.path.join(root, unquote(rel).replace('/', os.sep)))
                if p != root and not p.startswith(root + os.sep):
                    return self._json({'error': '越界了'}, 403)
                if os.path.isdir(p):
                    p = os.path.join(p, 'index.html')
                if not os.path.isfile(p) or os.path.splitext(p)[1].lower() not in WEB_SAFE_EXTS:
                    return self._json({'error': '这个文件不给'}, 404)
                return self._send_file(p)
            if route == '/api/assetver':
                return self._json({'v': asset_version(), 'app': APP_VERSION})
            if route == '/api/file':
                item = find_lib_item((q.get('id') or [''])[0])
                if not item:
                    return self._json({'error': 'no such file'}, 404)
                return self._send_file(item['path'])
            if route == '/api/coverfile':
                item = find_lib_item((q.get('id') or [''])[0])
                if not item:
                    return self._json({'error': 'no such file'}, 404)
                data = read_cover(item['path'])
                if not data:
                    return self._json({'error': 'no cover'}, 404)
                return self._bytes(data, read_cover_mime(item['path']))
            return self._json({'error': 'not found', 'route': route}, 404)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as err:
            log('GET %s failed: %r' % (route, err), traceback.format_exc(limit=2))
            try:
                return self._json({'error': str(err)}, 500)
            except Exception:
                return

    def do_POST(self):
        u = urlparse(self.path)
        route = u.path
        body = self._body_json()
        if not route.startswith('/api/tray'):
            LAST_HIT[0] = time.time()
            TRAY['seen'] = time.time()
        try:
            if route == '/api/tray/song':
                TRAY['song'] = clean_text(body.get('text'))[:80]
                if TRAY['icon'] is not None:
                    try:
                        TRAY['icon'].title = tray_tip()
                    except Exception:
                        pass
                return self._json({'ok': True, 'song': TRAY['song']})
            if route == '/api/tray/action':
                what = str(body.get('action') or '')
                if what == 'open':
                    tray_open()
                    return self._json({'ok': True, 'did': 'open'})
                if what == 'suspend':
                    n = close_app_window()
                    return self._json({'ok': True, 'did': 'suspend', 'closed': n,
                                       'hidden': bool(n and not find_app_window())})
                if what == 'clear':
                    rep = clear_cache(['search', 'cover', 'probe', 'log', 'pycache'])
                    return self._json({'ok': True, 'did': 'clear', 'freedBytes': rep['freedBytes'],
                                       'freedFiles': rep['freedFiles'], 'failed': rep['failed']})
                if what == 'quit':
                    threading.Thread(target=_delayed_exit, daemon=True).start()
                    return self._json({'ok': True, 'did': 'quit'})
                return self._json({'error': '不认识的托盘动作'}, 400)
            if route == '/api/cache/clear':
                return self._json(clear_cache(body.get('targets')))
            if route == '/api/download':
                sids = body.get('sids') or []
                return self._json({'tasks': start_download(sids)})
            if route == '/api/reco/topic':
                jid = start_topic_reco(str(body.get('id') or ''))
                if not jid:
                    return self._json({'error': '没有这个主题'}, 404)
                return self._json({'job': jid})
            if route == '/api/reco/taste':
                return self._json({'job': start_taste_reco(), 'seeds': reco_seeds(6)})
            if route == '/api/reco/chart':
                jid = start_chart_reco(str(body.get('id') or ''))
                if not jid:
                    return self._json({'error': '没有这个榜单'}, 404)
                return self._json({'job': jid})
            if route == '/api/pl/new':
                name = clean_text(body.get('name')) or time.strftime('新歌单 %m-%d %H:%M')
                with PL_LOCK:
                    if len(PL['lists']) >= 200:
                        return self._json({'error': '歌单太多了（上限 200 张）'}, 400)
                    lst = {'id': pl_new_id(), 'name': name[:40], 'createdAt': int(time.time()), 'songs': []}
                    PL['lists'].append(lst)
                    save_playlists()
                log(f'playlist new: {lst["name"]} ({lst["id"]})')
                return self._json({'ok': True, 'list': {'id': lst['id'], 'name': lst['name'], 'n': 0}})
            if route == '/api/pl/rename':
                lst = pl_list_by_id(body.get('listId'))
                if lst is None:
                    return self._json({'error': '没有这张歌单'}, 404)
                if lst.get('builtin'):
                    return self._json({'error': '「我喜欢的音乐」不能改名'}, 400)
                name = clean_text(body.get('name'))
                if not name:
                    return self._json({'error': '名字不能空'}, 400)
                with PL_LOCK:
                    lst['name'] = name[:40]
                    save_playlists()
                return self._json({'ok': True, 'name': lst['name']})
            if route == '/api/pl/delete':
                lst = pl_list_by_id(body.get('listId'))
                if lst is None:
                    return self._json({'error': '没有这张歌单'}, 404)
                if lst.get('builtin'):
                    return self._json({'error': '「我喜欢的音乐」不能删（取消喜欢就没了）'}, 400)
                with PL_LOCK:
                    PL['lists'] = [x for x in PL['lists'] if x.get('id') != lst.get('id')]
                    save_playlists()
                log(f'playlist delete: {lst.get("name")} ({lst.get("id")})')
                return self._json({'ok': True, 'deleted': lst.get('id')})
            if route == '/api/pl/like':
                song = pl_song(body.get('song') or {})
                if not song:
                    return self._json({'error': '这首歌没有歌名，收不了'}, 400)
                on = body.get('on')
                on = True if on is None else bool(on)
                with PL_LOCK:
                    if on:
                        added = pl_add_songs(pl_list_by_id(PL_KEY), [song], top=bool(body.get('top')))
                    else:
                        before = len(PL['liked'])
                        PL['liked'] = [s for s in PL['liked'] if s.get('k') != song['k']]
                        added = len(PL['liked']) - before
                    save_playlists()
                    n = len(PL['liked'])
                if on and not added:
                    return self._json({'ok': True, 'on': True, 'added': 0, 'likedCount': n, 'dupe': True})
                return self._json({'ok': True, 'on': on, 'added': added, 'likedCount': n})
            if route in ('/api/pl/add', '/api/pl/remove'):
                removing = route.endswith('remove')
                list_ids = body.get('listIds') or ([body.get('listId')] if body.get('listId') else [])
                raw = body.get('songs') or []
                if not list_ids:
                    return self._json({'error': '没指定歌单'}, 400)
                recs = [pl_song(x) for x in raw]
                recs = [r for r in recs if r]
                if not recs:
                    return self._json({'error': '没有要处理的歌'}, 400)
                keys = {r['k'] for r in recs}
                if not removing:
                    keys = set()
                done, missed = [], []
                with PL_LOCK:
                    for lid in list_ids:
                        lst = pl_list_by_id(lid)
                        if lst is None:
                            missed.append(lid)
                            continue
                        if removing:
                            before = len(lst.get('songs') or [])
                            lst['songs'] = [s for s in (lst.get('songs') or []) if s.get('k') not in keys]
                            done.append({'id': lid, 'removed': before - len(lst['songs'])})
                        else:
                            done.append({'id': lid, 'added': pl_add_songs(lst, recs)})
                    save_playlists()
                return self._json({'ok': True, 'result': done, 'missed': missed})
            if route == '/api/pl/reorder':
                lst = pl_list_by_id(body.get('listId'))
                if lst is None:
                    return self._json({'error': '没有这张歌单'}, 404)
                songs = lst.setdefault('songs', [])
                keys = body.get('keys')
                with PL_LOCK:
                    if isinstance(keys, list) and keys:
                        order = {str(k): i for i, k in enumerate(keys)}
                        songs.sort(key=lambda s: order.get(s.get('k'), 10 ** 6))
                    else:
                        try:
                            frm = int(body.get('from'))
                            to = int(body.get('to'))
                        except Exception:
                            return self._json({'error': '位置不对'}, 400)
                        if not (0 <= frm < len(songs)):
                            return self._json({'error': '位置不对'}, 400)
                        to = max(0, min(len(songs) - 1, to))
                        songs.insert(to, songs.pop(frm))
                    save_playlists()
                return self._json({'ok': True, 'n': len(songs)})
            if route == '/api/pl/import':
                text = body.get('text') or ''
                songs = pl_parse_import(text, body.get('fmt') or '')
                if not songs:
                    return self._json({'error': '没解析出歌来（支持本程序导出的 JSON 和 m3u/m3u8）'}, 400)
                name = clean_text(body.get('name')) or clean_text(body.get('filename')) or time.strftime('导入 %m-%d %H:%M')
                with PL_LOCK:
                    exist = pl_list_by_id(body.get('listId')) if body.get('listId') else None
                    if exist is not None and not exist.get('builtin'):
                        added = pl_add_songs(exist, songs)
                        save_playlists()
                        return self._json({'ok': True, 'listId': exist.get('id'), 'added': added,
                                           'parsed': len(songs), 'merged': True})
                    lst = {'id': pl_new_id(), 'name': name[:40], 'createdAt': int(time.time()), 'songs': []}
                    PL['lists'].append(lst)
                    added = pl_add_songs(lst, songs)
                    save_playlists()
                log(f'playlist import: {name} +{added}/{len(songs)}')
                return self._json({'ok': True, 'listId': lst['id'], 'added': added, 'parsed': len(songs)})
            if route == '/api/account/status':
                return self._json(acct_status())
            if route == '/api/account/qq/qr':
                import base64
                try:
                    qid, png = qq_qr_new()
                except Exception as e:
                    log(f'account: 生成二维码失败 {e}')
                    return self._json({'ok': False, 'error': f'生成二维码失败：{e}'}, 502)
                return self._json({'ok': True, 'qrId': qid, 'expiresIn': QQ_QR_TTL,
                                   'png': 'data:image/png;base64,'
                                          + base64.b64encode(qr_png_big(png)).decode()})
            if route == '/api/account/qq/qr_poll':
                return self._json({'ok': True, **qq_qr_check(str(body.get('qrId') or ''))})
            if route == '/api/account/qq/logout':
                acct = acct_load()
                acct.pop('qq', None)
                acct_save(acct)
                log('account: 已退出 QQ 登录')
                return self._json({'ok': True})
            if route == '/api/account/qq/playlists':
                got = qq_playlists()
                if got is None:
                    return self._json({'ok': False, 'loggedIn': False, 'error': '还没登录 QQ 音乐'}, 401)
                log(f"account: 歌单 创建{len(got.get('created') or [])} 收藏{len(got.get('fav') or [])} "
                    f"我喜欢{got.get('liked', {}).get('trackCount')}")
                return self._json({'ok': True, **got})
            if route == '/api/account/qq/tracks':
                if not qq_cookies():
                    return self._json({'ok': False, 'loggedIn': False, 'error': '还没登录 QQ 音乐'}, 401)
                off = int(body.get('offset') or 0)
                got = qq_diss_tracks(body.get('id'), body.get('dirid') or 0, off, body.get('limit') or 100)
                return self._json({'ok': True, 'offset': off, **got})
            if route == '/api/account/qq/daily':
                if not qq_cookies():
                    return self._json({'ok': False, 'loggedIn': False, 'error': '还没登录 QQ 音乐'}, 401)
                got = acct_keep_good('qq', 'daily', qq_daily())
                log(f"account: 每日推荐 {len(got.get('tracks') or [])} 首")
                return self._json({'ok': True, **got})
            if route == '/api/account/qq/fm':
                if not qq_cookies():
                    return self._json({'ok': False, 'loggedIn': False, 'error': '还没登录 QQ 音乐'}, 401)
                got = acct_keep_good('qq', 'fm', qq_fm(body.get('num') or 20),
                                     tag=str(body.get('num') or 20))
                log(f"account: 私人FM 续{len(got.get('tracks') or [])} 首")
                return self._json({'ok': True, **got})
            if route == '/api/account/qq/web_login_start':
                # 只启动隔离的官方浏览器会话；旧账号在确认授权前保持不动。
                return self._json({'ok': True, **QQ_WEB_LOGIN.start()})
            if route == '/api/account/qq/web_login_poll':
                state = QQ_WEB_LOGIN.snapshot()
                if state.get('state') == 'authorized':
                    fresh = QQ_WEB_LOGIN.take_authorized()
                    if fresh:
                        acc, err = qq_finish_web_login(fresh)
                        if acc:
                            return self._json({'ok': True, 'state': 'ok', 'msg': '登录成功', 'account': acc})
                        return self._json({'ok': True, 'state': 'failed', 'message': err})
                    state = QQ_WEB_LOGIN.snapshot()
                return self._json({'ok': True, **state})
            if route == '/api/account/qq/web_login_cancel':
                return self._json({'ok': True, **QQ_WEB_LOGIN.cancel()})
            if route == '/api/account/qq/cookie':
                res = acct_login_cookie(body.get('cookie'))
                return self._json(res, 200 if res.get('ok') else 400)
            # 其它平台(网易云/酷狗/酷我)走统一分发: /api/account/<平台>/<动作>
            m_acct = re.match(r'^/api/account/([a-z0-9_]+)/([a-z_]+)$', route)
            if m_acct and m_acct.group(1) in ACCT_IMPL:
                act = m_acct.group(2)
                res = acct_dispatch(m_acct.group(1), act, body)
                if act in ('daily', 'fm'):
                    res = acct_keep_good(m_acct.group(1), act, res,
                                         tag=str((body or {}).get('num') or ''))
                if res is not None:
                    code = 200
                    if res.get('ok') is False:
                        code = 401 if res.get('loggedIn') is False else 400
                    return self._json(res, code)
            if route == '/api/reopen':
                kind, payload = reopen_song(body.get('name'), body.get('singer'), body.get('durationS'),
                                            body.get('cover') or body.get('coverUrl') or '',
                                            body.get('play'), body.get('album') or '',
                                            qq_mid=body.get('qqMid') or '')
                if kind == 'local':
                    return self._json({'ok': True, 'kind': 'local', 'item': payload})
                if kind == 'net':
                    return self._json({'ok': True, 'kind': 'net', 'item': payload})
                return self._json({'ok': False, 'error': '音源里没找到这首，可能下架了'}, 404)
            if route == '/api/playback-source':
                return self._json(manual_playback_result(
                    body.get('source'), body.get('name'), body.get('singer'), body.get('durationS') or 0))
            if route == '/api/resolve':
                sids = body.get('sids')
                lazy = bool(sids)                      # 可视区批量: 只走快通道, 别让单条慢通道拖住首屏
                if sids:
                    sid = str(sids[0])
                else:
                    sid = str(body.get('sid') or '')
                with ST.lock:
                    item = ST.items.get(sid)
                    pend = sid in ST.pending
                if item is None:
                    return self._json({'error': '没有这个条目'}, 404)
                if GO_ENABLED:
                    if lazy:
                        want = []
                        with ST.lock:
                            for s in sids[:16]:
                                s = str(s)
                                if s in want or s not in ST.pending:
                                    continue
                                it = ST.items.get(s) or {}
                                if it.get('stream') or it.get('unavailable') or it.get('defer'):
                                    continue
                                want.append(s)
                                if s not in ST.wanted:
                                    ST.wanted.append(s)
                            ST.wanted[:] = ST.wanted[-200:]
                        summary = _go_enqueue_resolve(want, explicit=False)
                        return self._json({'ok': True, 'batch': True, 'n': summary['accepted'], 'queue': summary})
                    if not pend or item.get('stream'):
                        return self._json({'ok': True, 'item': dict(item)})
                    summary = _go_enqueue_resolve([sid], explicit=True)
                    with ST.lock:
                        cur = dict(ST.items.get(sid) or item)
                    return self._json({'ok': False, 'pending': True, 'item': cur, 'queue': summary})
                if lazy:
                    want, seen = [], set()
                    with ST.lock:
                        for s in sids[:16]:
                            s = str(s)
                            if s in seen or s not in ST.pending:
                                continue
                            seen.add(s)
                            it = ST.items.get(s) or {}
                            if it.get('stream') or it.get('unavailable'):
                                continue
                            want.append(s)
                            if s not in ST.wanted:
                                ST.wanted.append(s)
                        ST.wanted[:] = ST.wanted[-200:]
                    for s in want:
                        threading.Thread(target=nc_resolve, args=(s, False), daemon=True).start()
                    log(f'  viewport resolve: {len(want)} 条快通道 (队列 {len(ST.wanted)})')
                    return self._json({'ok': True, 'batch': True, 'n': len(want)})
                if not pend or item.get('stream'):
                    return self._json({'ok': True, 'item': dict(item)})
                threading.Thread(target=nc_resolve, args=(sid,), daemon=True).start()
                return self._json({'ok': False, 'pending': True, 'item': dict(item)})
            if route == '/api/library/delete':
                ids = body.get('ids') or []
                if not ids:
                    return self._json({'error': '没有选中任何文件'}, 400)
                res = delete_library_items(ids, permanent=bool(body.get('permanent')))
                log(f'library delete: {len(res["deleted"])} ok / {len(res["failed"])} fail')
                return self._json(res)
            if route == '/api/library/findlyric':
                item = find_lib_item(str(body.get('id') or ''))
                if not item:
                    return self._json({'error': 'no such file'}, 404)
                txt = local_lyric(item) or fetch_lyric_online(item)
                if txt:
                    return self._json({'ok': True, 'text': txt})
                return self._json({'ok': False, 'error': '没找到歌词'})
            if route == '/api/history':
                note_play(body.get('name') or '', body.get('artist') or '')
                return self._json({'ok': True})
            if route == '/api/desktop-lyrics/toggle':
                on = bool(body.get('on'))
                port = SERVER_PORT[0] or PORT
                res = DESKTOP_LYRICS.set_enabled(on, port)
                log('desktop lyrics:', 'on' if res.get('active') else 'off', res.get('error') or '')
                return self._json(res)
            if route == '/api/desktop-lyrics/sync':
                since = _desktop_lyrics._as_int(body.get('since'), 0, 0, 1000000000)
                return self._json(DESKTOP_LYRICS.sync(body, since))
            if route == '/api/desktop-lyrics/config':
                return self._json(DESKTOP_LYRICS.update_config(body))
            if route == '/api/desktop-lyrics/command':
                cmd = str(body.get('cmd') or '')
                if cmd == 'close':
                    return self._json(DESKTOP_LYRICS.request_close())
                return self._json(DESKTOP_LYRICS.add_command(cmd))
            if route == '/api/boot-ok':
                # 页面画好了(镜片已就绪): 可以把屏幕外的窗口挪进来了
                reveal_app_window('页面已就绪')
                return self._json({'ok': True})
            if route == '/api/config':
                for k in ('save_dir', 'source_subfolder', 'search_size_per_source', 'download_concurrency',
                          'music_sources', 'suspend_to_tray', 'frameless', 'update_check'):
                    if k in body:
                        CONFIG[k] = bool(body[k]) if k in ('suspend_to_tray', 'frameless', 'update_check') else body[k]
                if isinstance(body.get('appearance'), dict):
                    ap = dict(CONFIG.get('appearance') or {})
                    ap.update(body['appearance'])
                    CONFIG['appearance'] = ap
                save_config(CONFIG)
                if 'frameless' in body:
                    FRAMELESS_SEEN.clear()
                    set_frameless(bool(CONFIG.get('frameless')))
                return self._json({'ok': True, 'config': CONFIG})
            if route == '/api/reveal':
                what = body.get('what') or ''
                if what == 'app':
                    os.startfile(APP_DIR)  # noqa: S606
                    return self._json({'ok': True, 'path': APP_DIR})
                path = body.get('path') or ''
                if path in ('log', 'state'):
                    path = LOG_PATH if path == 'log' else STATE_PATH
                path = path or library_dir()
                if os.path.isfile(path):
                    subprocess.Popen(['explorer', '/select,', os.path.normpath(path)])
                else:
                    os.startfile(os.path.normpath(path))  # noqa: S606
                return self._json({'ok': True, 'path': path})
            if route == '/api/openconfig':
                os.startfile(CONFIG_PATH)  # noqa: S606
                return self._json({'ok': True, 'path': CONFIG_PATH})
            if route == '/api/pick':
                # 自定义背景用: 原生「打开」对话框挑文件 (exe 里没有 tkinter, 直接用 comdlg32)
                return self._json(pick_file(kind=str(body.get('kind') or 'media')))
            if route == '/api/window':
                # 页面顶栏上的窗口按钮: 最小化/关窗/拖动都走这里
                return self._json(window_action(str(body.get('action') or '')))
            if route == '/api/tasks/clear':
                with ST.lock:
                    for tid in [t['tid'] for t in ST.tasks.values() if t['state'] in ('done', 'failed')]:
                        ST.tasks.pop(tid, None)
                return self._json({'ok': True})
            if route == '/api/shutdown':
                self._json({'ok': True})
                threading.Thread(target=_delayed_exit, daemon=True).start()
                return
            return self._json({'error': 'not found'}, 404)
        except Exception as err:
            log('POST %s failed: %r' % (route, err))
            return self._json({'error': str(err)}, 500)

    # ---------- 流代理 ----------
    def _proxy_stream(self, sid):
        with ST.lock:
            song = ST.sessions.get(sid)
            pending = sid in ST.pending
        if song is None:
            if pending:
                if GO_ENABLED:
                    _go_enqueue_resolve([sid], explicit=True)
                else:
                    threading.Thread(target=nc_resolve, args=(sid,), daemon=True).start()
                return self._json({'error': '这首还在解析下载地址，稍等几秒再点'}, 409)
            return self._json({'error': 'unknown session'}, 404)
        if GO_ENABLED and getattr(song, '_meta_only', False):
            if pending:
                _go_enqueue_resolve([sid], explicit=True)
            return self._json({'error': '这首还在解析下载地址，稍等几秒再点'}, 409)
        url = getattr(song, 'download_url', None)
        if not (isinstance(url, str) and url.lower().startswith('http')):
            return self._json({'error': '该来源没有可直接播放的直链'}, 400)
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36'}
        try:
            headers.update({k: v for k, v in (getattr(song, 'default_download_headers', None) or {}).items() if isinstance(v, str)})
        except Exception:
            pass
        rng = self.headers.get('Range')
        if rng:
            headers['Range'] = rng
        import requests
        with ST.stream_sem:
            try:
                resp = requests.get(url, headers=headers, cookies=getattr(song, 'default_download_cookies', None) or {},
                                    stream=True, timeout=(12, 90))
            except Exception as err:
                # requests 的异常文本可能包含完整签名 URL（vkey），不能回给页面或写日志。
                log(f'audio upstream request failed: {type(err).__name__}')
                return self._json({'error': '取流失败，请稍后重试或换一首'}, 502)
            if resp.status_code >= 400:
                resp.close()
                return self._json({'error': f'上游返回 {resp.status_code}'}, 502)
            ext = (getattr(song, 'ext', '') or '').lstrip('.').lower()
            upstream = (resp.headers.get('Content-Type') or '').split(';')[0].strip().lower()
            if GO_ENABLED and (upstream.startswith('text/html') or upstream == 'application/json'):
                resp.close()
                return self._json({'error': '上游没有返回音频文件，请稍后再试或换一首'}, 502)
            # 上游经常把 flac 也标成 audio/mpeg, 优先按扩展名给类型, 否则浏览器可能不认
            ctype = MIME_BY_EXT.get(ext) or upstream or mimetypes.guess_type(url)[0] or 'audio/mpeg'
            if upstream.startswith('text/html'):
                ctype = MIME_BY_EXT.get(ext, 'audio/mpeg')
            self.send_response(resp.status_code if resp.status_code in (200, 206) else 200)
            self.send_header('Content-Type', ctype)
            self.send_header('Accept-Ranges', resp.headers.get('Accept-Ranges', 'bytes'))
            if resp.headers.get('Content-Length'):
                self.send_header('Content-Length', resp.headers['Content-Length'])
            if resp.headers.get('Content-Range'):
                self.send_header('Content-Range', resp.headers['Content-Range'])
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            if self.command == 'HEAD':
                resp.close()
                return
            try:
                for chunk in resp.iter_content(131072):
                    if chunk:
                        self.wfile.write(chunk)
            except Exception:
                pass
            finally:
                resp.close()

    def _proxy_image(self, url):
        '''外链封面代理: 内存缓存 → 磁盘缓存 → 网络(大图缩到 640px 再存)'''
        if not url.lower().startswith('http'):
            return self._json({'error': 'bad url'}, 400)

        def fetch():
            import requests
            resp = requests.get(url, headers={'User-Agent': NC_HEADERS['User-Agent'], 'Referer': 'https://music.163.com/'}, timeout=15)
            if resp.status_code >= 400:
                raise ValueError('upstream %d' % resp.status_code)
            ctype = (resp.headers.get('Content-Type') or 'image/jpeg').split(';')[0]
            return _shrink_image(resp.content, ctype)

        try:
            got = img_cached(url, fetch)
        except Exception as err:
            return self._json({'error': str(err)}, 404)
        if not got:
            return self._json({'error': 'no image'}, 404)
        return self._bytes(got[0], got[1])

    def _proxy_cover(self, sid, rev=''):
        '''条目封面代理: 优先最初选定源的封面, 取不到才回退当前实际源。
        服务端缓存按外部封面 URL 区分; 浏览器缓存键带封面修订号, 同一 sid
        换播放源或跨进程复用都不会命中上一首的图。无修订号/回退源不缓存。'''
        with ST.lock:
            song = ST.sessions.get(sid)
            preferred = ST.cover_prefs.get(sid, '')
        actual = getattr(song, 'cover_url', None) if song is not None else ''
        urls = []
        for raw in (preferred, actual):
            url = _usable_cover_url(raw)
            if url and url not in urls:
                urls.append(url)
        if not urls:
            return self._json({'error': 'no cover'}, 404)

        def fetch_for(url):
            import requests
            resp = requests.get(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': url}, timeout=12)
            if resp.status_code >= 400:
                raise ValueError('upstream %d' % resp.status_code)
            ctype = (resp.headers.get('Content-Type') or 'image/jpeg').split(';')[0]
            return _shrink_image(resp.content, ctype)

        last_error = None
        for url in urls:
            key = 'coverurl:' + hashlib.sha1(url.encode('utf-8')).hexdigest()
            try:
                got = img_cached(key, lambda u=url: fetch_for(u))
            except Exception as err:
                last_error = err
                continue
            if got:
                fresh = bool(rev) and rev == _cover_revision(url)
                return self._bytes(got[0], got[1],
                                   'private, max-age=86400, immutable' if fresh else 'no-store')
        return self._json({'error': str(last_error or 'no image')}, 404)


START_TIME = time.time()
LAST_HIT = [time.time()]
IDLE_LIMIT = [IDLE_SHUTDOWN_SECONDS]


def _delayed_exit():
    time.sleep(0.5)
    log('shutdown requested')
    close_browser_windows()
    DESKTOP_LYRICS.shutdown()
    shutdown_online_backend()
    os._exit(0)


def _idle_watchdog():
    '''窗口关了以后: 挂在托盘里(默认), 或者按老规矩退出进程。
       suspend_to_tray=false 时行为和以前一样。'''
    idle = IDLE_SHUTDOWN_SECONDS
    for a in sys.argv:
        if a.startswith('--idle-seconds='):      # 测试用: 缩短等待
            try:
                idle = max(5, int(a.split('=', 1)[1]))
            except Exception:
                pass
    IDLE_LIMIT[0] = idle
    while True:
        time.sleep(5)
        if time.time() - LAST_HIT[0] <= idle:
            continue
        if TRAY['ready'] and CONFIG.get('suspend_to_tray', True):
            if TRAY['seen']:                     # 窗口刚关掉, 提示一次
                TRAY['seen'] = 0.0
                log(f'窗口已关闭 {int(idle)} 秒没动静, 进程继续挂在任务栏托盘里 (托盘菜单可退出)')
                tray_notify('窗口关了，我还在后台待着；点托盘图标能叫回来')
        else:
            log('idle timeout, exiting')
            close_browser_windows()
            DESKTOP_LYRICS.shutdown()
            shutdown_online_backend()
            os._exit(0)


# ---------------------------------------------------------------- 后台挂起 (任务栏托盘)
try:
    import pystray
    from PIL import Image as PILImage
    TRAY_ERR = ''
except Exception as _tray_err:
    pystray = None
    PILImage = None
    TRAY_ERR = f'{type(_tray_err).__name__}: {_tray_err}'

TRAY = {'icon': None, 'ready': False, 'error': TRAY_ERR, 'song': '', 'seen': 0.0, 'notified': False}
SERVER_PORT = [PORT]
UI_PORT = [PORT]   # 用户浏览器实际访问的入口；Rust 托管时是本机公开端口，不是内部工作端口


def tray_tip():
    base = '冬冬音乐 · 后台挂起中'
    return (base + '\n' + TRAY['song']) if TRAY['song'] else base


def tray_notify(text):
    '''托盘气泡提示; 没有托盘就只写日志'''
    log('tray notify:', text)
    if TRAY['icon'] is not None:
        try:
            TRAY['icon'].notify(text, '冬冬音乐')
        except Exception as err:
            log('tray notify failed:', err)


def _tray_image():
    '''托盘图标: 优先 icon.ico, 失败就现画一个紫色圆'''
    for maker in (lambda: PILImage.open(ICON_PATH).convert('RGBA'),
                  lambda: PILImage.open(os.path.join(BUNDLE_DIR, 'icon.ico')).convert('RGBA')):
        if PILImage is None:
            break
        try:
            img = maker()
            if img.size != (64, 64):
                img = img.resize((64, 64), PILImage.LANCZOS)
            return img
        except Exception:
            continue
    try:
        from PIL import ImageDraw
        img = PILImage.new('RGBA', (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((3, 3, 61, 61), fill=(139, 92, 246, 255))
        d.ellipse((23, 23, 41, 41), fill=(255, 255, 255, 255))
        return img
    except Exception as err:
        log('tray image failed:', err)
        return None


# ================================================================
#   更新日志 · 更新推送 · 壁纸联动 · 无边框窗口
# ================================================================
GH_REPO = 'dongdong-09/dongdong-music'
CHANGELOG_PATH = os.path.join(APP_DIR, 'CHANGELOG.md')
UPDATE_CACHE = {'at': 0.0, 'data': None, 'err': ''}
MEDIA_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.avif', '.mp4', '.webm', '.mov', '.m4v', '.mkv'}
VIDEO_EXTS = {'.mp4', '.webm', '.mov', '.m4v', '.mkv'}


def _ver_tuple(v):
    parts = re.findall(r'\d+', str(v or ''))
    return tuple(int(x) for x in parts[:3]) or (0,)


def read_changelog():
    '''CHANGELOG.md -> {versions:[{version,date,groups:[{title,items}]}], latest, current}

    格式就两行能认:
        ## 1.4.0 · 2026-12-17
        ### 新增
        - 某件事
    其余行(标题、说明、空行)一律忽略, 条目下面的续行会并到上一条里。
    '''
    try:
        text = open(CHANGELOG_PATH, encoding='utf-8').read()
    except Exception as err:
        log('changelog read failed:', err)
        return {'versions': [], 'latest': APP_VERSION, 'current': APP_VERSION,
                'error': 'CHANGELOG.md 读不到', 'path': CHANGELOG_PATH}
    versions, cur, group = [], None, None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith('## '):
            head = line[3:].strip()
            version, _, date = head.partition('·')
            cur = {'version': version.strip().lstrip('vV'), 'date': date.strip(), 'groups': []}
            versions.append(cur)
            group = None
        elif line.startswith('### ') and cur is not None:
            group = {'title': line[4:].strip(), 'items': []}
            cur['groups'].append(group)
        elif line.startswith('- ') and cur is not None:
            if group is None:
                group = {'title': '', 'items': []}
                cur['groups'].append(group)
            group['items'].append(line[2:].strip())
        elif cur is not None and cur['groups'] and group is not None and group['items'] \
                and line and not line.startswith(('#', '>', '|', '```', '*')):
            group['items'][-1] += ' ' + line
    latest = versions[0]['version'] if versions else APP_VERSION
    return {'versions': versions, 'latest': latest, 'current': APP_VERSION, 'path': CHANGELOG_PATH}


def update_check(force=False):
    '''查 GitHub 的 releases: 10 分钟内复用结果, 断网就用上次的缓存兜底'''
    now = time.time()
    if not force and UPDATE_CACHE['data'] is not None and now - UPDATE_CACHE['at'] < 600:
        return UPDATE_CACHE['data']
    info = {'current': APP_VERSION, 'repo': GH_REPO,
            'url': f'https://github.com/{GH_REPO}/releases',
            'checked': time.strftime('%Y-%m-%d %H:%M:%S')}
    try:
        import urllib.request
        req = urllib.request.Request(
            f'https://api.github.com/repos/{GH_REPO}/releases?per_page=15',
            headers={'User-Agent': 'dongdong-music/' + APP_VERSION, 'Accept': 'application/vnd.github+json'})
        with urllib.request.urlopen(req, timeout=9) as resp:
            rels = json.loads(resp.read().decode('utf-8'))
        best = None
        for r in (rels if isinstance(rels, list) else []):
            if r.get('draft'):
                continue
            if best is None or _ver_tuple(r.get('tag_name')) > _ver_tuple(best.get('tag_name')):
                best = r
        if best:
            assets = [{'name': a.get('name'), 'size': a.get('size'),
                       'url': a.get('browser_download_url')} for a in (best.get('assets') or [])]
            info.update({
                'latest': str(best.get('tag_name') or '').lstrip('vV'),
                'name': best.get('name') or '',
                'notes': best.get('body') or '',
                'html_url': best.get('html_url') or info['url'],
                'published': str(best.get('published_at') or '')[:10],
                'prerelease': bool(best.get('prerelease')),
                'assets': assets,
            })
        else:
            info.update({'latest': APP_VERSION, 'name': '', 'notes': '', 'html_url': info['url'],
                         'published': '', 'assets': []})
        info['has_update'] = _ver_tuple(info.get('latest')) > _ver_tuple(APP_VERSION)
        info['ok'] = True
        UPDATE_CACHE.update({'at': now, 'data': info, 'err': ''})
    except Exception as err:
        log('update check failed: %r' % (err,))
        info['ok'] = False
        info['error'] = '%s' % (err,)
        if UPDATE_CACHE['data']:
            info = dict(UPDATE_CACHE['data'])
            info['stale'] = True
            info['error'] = '这次没连上（%s），下面是上次的结果' % (err,)
    return info


# ---------------------------------------------------------------- Wallpaper Engine
def we_config_path():
    '''Wallpaper Engine 的 config.json: 注册表 installPath + Steam 库兜底'''
    cands = []
    if os.name == 'nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\WallpaperEngine') as k:
                for nm in ('installPath', 'installpath', 'InstallPath'):
                    try:
                        v, _ = winreg.QueryValueEx(k, nm)
                    except OSError:
                        continue
                    if v:
                        cands.append(os.path.join(os.path.dirname(str(v).replace('/', os.sep)), 'config.json'))
                    break
        except Exception:
            pass
        for hive, key, val in ((0x80000001, r'Software\Valve\Steam', 'SteamPath'),
                               (0x80000002, r'SOFTWARE\WOW6432Node\Valve\Steam', 'InstallPath')):
            try:
                import winreg
                with winreg.OpenKey(hive, key) as k:
                    steam = str(winreg.QueryValueEx(k, val)[0]).replace('/', os.sep)
                cands.append(os.path.join(steam, 'steamapps', 'common', 'wallpaper_engine', 'config.json'))
            except Exception:
                pass
    for d in ('C', 'D', 'E', 'F'):
        for sub in (r'Program Files (x86)\Steam', r'Program Files\Steam', 'Steam', 'SteamLibrary'):
            cands.append(f'{d}:\\{sub}\\steamapps\\common\\wallpaper_engine\\config.json')
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return ''


WEB_EXTS = ('.html', '.htm')
IMG_EXTS = ('.png', '.jpg', '.jpeg', '.webp', '.avif', '.bmp')
VIDEO_T = tuple(VIDEO_EXTS)
# 网页壁纸要能取到它自己那堆资源, 所以给整目录开口子时只放这些类型
WEB_SAFE_EXTS = IMG_EXTS + VIDEO_T + ('.gif', '.html', '.htm', '.js', '.mjs', '.css', '.json',
                                      '.mp3', '.ogg', '.wav', '.m4a', '.ttf', '.woff', '.woff2',
                                      '.glb', '.gltf', '.bin', '.svg', '.txt', '.xml')
SCAN_EXTS = VIDEO_T + IMG_EXTS + WEB_EXTS + ('.gif',)


def we_roots():
    '''Wallpaper Engine 那几个允许读的目录: 安装目录 + 创意工坊壁纸目录'''
    out = []
    cfg = we_config_path()
    if cfg:
        d = os.path.dirname(cfg)
        out.append(d)
        out.append(os.path.normpath(os.path.join(d, '..', '..', 'workshop')))
    return [x for x in out if x and os.path.isdir(x)]


def we_dir_allowed(path):
    '''网页壁纸只允许读 Wallpaper Engine 目录下的东西'''
    p = os.path.normcase(os.path.abspath(path))
    for r in we_roots():
        r = os.path.normcase(os.path.abspath(r))
        if p == r or p.startswith(r + os.sep):
            return True
    return False


def gif_frames(path):
    '''数 GIF 有几帧(不引 Pillow, 直接扫图像描述符): 动图才说明预览真会动'''
    try:
        data = open(path, 'rb').read(4 * 1024 * 1024)
    except Exception:
        return 0
    if len(data) < 14 or not data[:3] == b'GIF':
        return 0
    flags = data[10]
    i = 13
    if flags & 0x80:
        i += 3 * (2 ** ((flags & 7) + 1))
    n = 0
    while i < len(data) - 1:
        b = data[i]
        if b == 0x2C:                                   # 图像描述符
            n += 1
            i += 10
            lf = data[i - 1] if i - 1 < len(data) else 0
            if lf & 0x80:
                i += 3 * (2 ** ((lf & 7) + 1))
            i += 1                                      # LZW 最小码长
            while i < len(data) and data[i]:
                i += data[i] + 1
            i += 1
        elif b == 0x21:                                 # 扩展块
            i += 2
            while i < len(data) and data[i]:
                i += data[i] + 1
            i += 1
        elif b == 0x3B:                                 # 结束
            break
        else:
            i += 1
    return n


def _scan_dir(d, depth=3, cap=4000):
    '''目录里找真材实料(视频/图/网页), 跳过 preview.* 和缩略图, 返回按"越像背景越靠前"排的列表'''
    hits = []
    n = 0
    for root, dirs, files in os.walk(d):
        if n > cap:
            break
        if root[len(d):].count(os.sep) >= depth:
            dirs[:] = []
        dirs[:] = [x for x in dirs if not x.startswith('.')]
        for f in sorted(files):
            n += 1
            low = f.lower()
            ext = os.path.splitext(low)[1]
            if low.startswith('preview') or low.startswith('thumb'):
                continue
            if ext not in SCAN_EXTS:
                continue
            p = os.path.join(root, f)
            try:
                if os.path.getsize(p) < 2048:
                    continue
            except Exception:
                continue
            hits.append(p)
    def rank(p):
        e = os.path.splitext(p)[1].lower()
        r = 0
        if e in VIDEO_EXTS:
            r = 0
        elif e in IMG_EXTS:
            r = 1
        elif e == '.gif':
            r = 2
        else:
            r = 3
        return (r, len(p))
    return sorted(hits, key=rank)


WE_CACHE = os.path.join(RUNTIME_DIR, 'wecache')
_WE_PKG_LOCK = threading.Lock()          # 抽图只准一个线程同时干, 免得开机预热和设置页撞一起


def we_warm_cache():
    '''开机在后台把场景壁纸的原图先抽出来: 只干一次, 之后设置页打开就是瞬间'''
    try:
        time.sleep(5)                    # 先让窗口和首屏跑完, 别抢 IO
        t0 = time.time()
        info = we_info()
        got = len([x for x in ([info.get('current')] + list(info.get('items') or []))
                   if (x or {}).get('type') == 'scene' and (x or {}).get('real')])
        log('we cache warm: %d 张场景壁纸, %.1fs' % (got, time.time() - t0))
    except Exception as err:
        log('we cache warm failed:', err)


def _we_preview_path(d, prev):
    '''找壁纸目录里的预览图: project.json 里写了的优先, 否则挑 preview*.*'''
    p = os.path.join(d, prev) if prev else ''
    if not (p and os.path.isfile(p)) and os.path.isdir(d):
        for f in sorted(os.listdir(d)):
            if f.lower().startswith('preview') and os.path.splitext(f)[1].lower() in (MEDIA_EXTS | IMG_EXTS):
                p = os.path.join(d, f)
                break
    return p if (p and os.path.isfile(p)) else ''


def we_pkg_shot(d, wid):
    r'''场景壁纸(scene.pkg)的真素材: 把包里的原图抽出来落成 PNG, 结果缓存在 runtime\wecache

    只解一次。抽不出来就返回 None, 调用方照旧退回预览图。
    返回 (png路径, {'name','w','h','fmt'})
    '''
    if not os.path.isdir(d):
        return None
    png = os.path.join(WE_CACHE, wid + '.png')
    meta = os.path.join(WE_CACHE, wid + '.json')
    if os.path.isfile(png) and os.path.isfile(meta):
        try:
            return png, json.load(open(meta, encoding='utf-8'))
        except Exception:
            pass
    pkg = ''
    try:
        for f in sorted(os.listdir(d)):
            if f.lower().endswith('.pkg'):
                pkg = os.path.join(d, f)
                break
    except Exception:
        return None
    if not pkg:
        return None
    try:
        import we_pkg
    except Exception:
        return None
    got = None
    with _WE_PKG_LOCK:                   # 同一个包别被两个线程同时解
        if os.path.isfile(png) and os.path.isfile(meta):
            try:
                return png, json.load(open(meta, encoding='utf-8'))
            except Exception:
                pass
        try:
            got = we_pkg.best_background(pkg, want_w=1920)
        except Exception as err:
            log('we pkg extract failed:', pkg, err)
            return None
    if not got or not got.get('png'):
        return None
    try:
        os.makedirs(WE_CACHE, exist_ok=True)
        with open(png, 'wb') as fh:
            fh.write(got['png'])
        info = {'name': got.get('name'), 'w': got.get('w'), 'h': got.get('h'),
                'fmt': got.get('fmt'), 'pkg': os.path.basename(pkg)}
        with open(meta, 'w', encoding='utf-8') as fh:
            json.dump(info, fh, ensure_ascii=False)
        log('we pkg shot:', wid, info['name'], info['w'], 'x', info['h'])
        return png, info
    except Exception as err:
        log('we pkg save failed:', err)
        return None


def _we_one(path):
    '''把 WE 的 file 字段解析成能直接当背景用的东西

    顺序: 视频/图片原文件 → 网页壁纸(文件夹里真有 index.html, 整页搬进来) →
          文件夹里翻出来的视频 → 图片 → 最后才退回 preview 预览图。
    场景壁纸(scene.pkg)本身不是文件, 只有 WE 自己的引擎能放, 这种情况给预览图并标 live=False,
    前端会说明白"这张得在 Wallpaper Engine 里才真会动"。
    '''
    if not path:
        return None
    p = str(path).replace('/', os.sep)
    d = os.path.dirname(p)
    ext = os.path.splitext(p)[1].lower()
    title, prev, theme, ptype = '', '', None, ''
    pj = os.path.join(d, 'project.json')
    if os.path.isfile(pj):
        try:
            j = json.load(open(pj, encoding='utf-8-sig'))
            title = str(j.get('title') or '')
            prev = str(j.get('preview') or '')
            col = str((((j.get('general') or {}).get('properties') or {}).get('schemecolor') or {}).get('value') or '')
            nums = [float(x) for x in col.split()[:3]]
            if len(nums) == 3:
                theme = [int(max(0.0, min(1.0, x)) * 255) for x in nums]
            ptype = str(j.get('type') or '')
        except Exception:
            ptype = ''
    base = {'title': title or os.path.basename(d), 'type': ptype, 'theme': theme,
            'id': os.path.basename(d), 'dir': d}

    def out(path_, kind, how, live=True, real=True):
        one = dict(base)
        one.update({'path': path_, 'kind': kind, 'how': how, 'live': live, 'real': real})
        return one

    # 1. 原文件本身就是能播的媒体
    if ext in MEDIA_EXTS and os.path.isfile(p):
        one = out(p, 'video' if ext in VIDEO_EXTS else 'image', '原文件')
        if one['kind'] == 'video':
            # 视频要解码出第一帧才有画面 —— 带上下载目录里的预览图, 前端垫在下面当海报,
            # 背景从第一帧就有东西可糊(否则打开时会"过一下子模糊才生效")。
            one['still'] = _we_preview_path(d, prev) or ''
        return one

    # 2. 网页壁纸: 真有 index.html 就把整页搬进来 (WE 里大量壁纸是这种)
    if os.path.isdir(d):
        for name in ('index.html', 'index.htm'):
            if os.path.isfile(os.path.join(d, name)):
                one = out(os.path.join(d, name), 'web', '网页壁纸')
                # 带上同目录的静帧只作 iframe 加载前的海报，不供玻璃取样：很多预览图
                # 与网页内容/比例并不一致（例如方形 logo），网页实时画面直接由 CSS 模糊采样。
                one['still'] = _we_preview_path(d, prev) or ''
                return one
        if ptype.lower() == 'web':
            for f in sorted(os.listdir(d)):
                if os.path.splitext(f)[1].lower() in WEB_EXTS:
                    return out(os.path.join(d, f), 'web', '网页壁纸')

    # 3. 文件夹里翻真材实料 (很多"场景"其实带着一段真视频)
    if os.path.isdir(d):
        hits = [f for f in _scan_dir(d) if not _we_is_asset_inner(f, d)]
        for f in hits:
            e = os.path.splitext(f)[1].lower()
            if e in VIDEO_EXTS:
                one = out(f, 'video', '文件夹里的视频')
                one['still'] = _we_preview_path(d, prev) or ''
                return one
        for f in hits:
            e = os.path.splitext(f)[1].lower()
            if e in IMG_EXTS:
                return out(f, 'image', '文件夹里的图片')

    # 3.5 场景壁纸(scene.pkg): 真素材就压在包里 —— 抽出原图当背景, 比 preview 清楚得多。
    #     原作动不起来(只有 WE 引擎能放), 所以标 static 提示语, 另外把动图预览一起带上,
    #     前端会把它列成第二条, 想要"会动的"就点那条。
    if os.path.isdir(d):
        pick = we_pkg_shot(d, base['id'])
        if pick:
            pw = int((pick[1] or {}).get('w') or 0)
            ph = int((pick[1] or {}).get('h') or 0)
            if pw >= 1280:
                one = out(pick[0], 'image', '场景包原图 %d×%d（静态）' % (pw, ph), live=False)
                gp = _we_preview_path(d, prev)
                if gp and os.path.splitext(gp)[1].lower() == '.gif' and gif_frames(gp) > 1:
                    one['gif'] = gp
                return one

    # 4. 退回预览图 (GIF 是动图的话, 至少真会动)
    prev_path = _we_preview_path(d, prev)
    if prev_path:
        e = os.path.splitext(prev_path)[1].lower()
        live = False
        if e == '.gif':
            live = gif_frames(prev_path) > 1
        elif e in VIDEO_EXTS:
            live = True
        return out(prev_path, 'video' if e in VIDEO_EXTS else 'image',
                   '动图预览' if live else '静态预览图', live=live, real=False)
    return None


def we_item_dirs():
    """所有该出现在列表里的壁纸目录: 创意工坊 content\\431960\\* + 我的项目 + 内置项目"""
    out, seen = [], set()
    for r in we_roots():
        bases = []
        if os.path.basename(os.path.normpath(r)).lower() == 'workshop':
            bases.append(os.path.join(r, 'content', '431960'))
        else:
            for sub in ('myprojects', 'subscribed', 'defaultprojects'):
                bases.append(os.path.join(r, 'projects', sub))
        for b in bases:
            if not os.path.isdir(b):
                continue
            try:
                names = sorted(os.listdir(b))
            except Exception:
                continue
            for name in names:
                d = os.path.join(b, name)
                if not os.path.isdir(d):
                    continue
                k = os.path.normcase(d)
                if k in seen:
                    continue
                seen.add(k)
                out.append(d)
    return out


_WE_MATERIAL_DIRS = {'materials', 'shaders', 'particles', 'models', 'scripts', 'effects',
                     'scenes', 'fonts', 'sounds', 'audio', 'textures', 'images'}


def _we_is_asset_inner(p, root):
    """这个文件是不是躺在工程的素材目录里(贴图/蒙版/着色器) —— 那种不是整幅画面, 不能当壁纸。

    例: defaultprojects\\arsenal\\materials\\pistols\\goldmetal.png 是枪的金属贴图,
    grid.png / flowmask.png / grad.png 是网格/遮罩/渐变, 铺满屏幕就是一片糊。
    """
    try:
        rel = os.path.relpath(p, root).replace('\\', '/').lower().split('/')[:-1]
    except Exception:
        return False
    return any(part in _WE_MATERIAL_DIRS for part in rel)


def we_dir_entry(d):
    """给一个壁纸目录挑出"入口文件"交给 _we_one: 视频 > scene.pkg > 网页 > 图片 > project.json"""
    try:
        names = sorted(os.listdir(d))
    except Exception:
        return None
    low = {n.lower(): n for n in names}
    for cand in sorted(low):
        if os.path.splitext(cand)[1].lower() in VIDEO_EXTS:
            return os.path.join(d, low[cand])
    if 'scene.pkg' in low:
        return os.path.join(d, low['scene.pkg'])
    for cand in ('index.html', 'index.htm'):
        if cand in low:
            return os.path.join(d, low[cand])
    for cand in sorted(low):
        e = os.path.splitext(cand)[1].lower()
        if e in IMG_EXTS and not cand.startswith(('preview', 'thumb')):
            _p = os.path.join(d, low[cand])
            if not _we_is_asset_inner(_p, d):
                return _p
    if 'project.json' in low:
        return os.path.join(d, low['project.json'])
    return None


def we_scan_items(seen_ids):
    """把 we_item_dirs() 里的每一张解析成可选的背景; 按目录名(id)去重"""
    items = []
    for d in we_item_dirs():
        wid = os.path.basename(os.path.normpath(d))
        if wid in seen_ids:
            continue
        entry = we_dir_entry(d)
        if not entry:
            continue
        one = _we_one(entry)
        if not one:
            continue
        if one.get('id') in seen_ids:
            continue
        seen_ids.add(wid)
        seen_ids.add(one.get('id'))
        items.append(one)
    return items


def we_info():
    '''Wallpaper Engine: 当前壁纸 + 最近用过的, 都解析成能当背景的媒体'''
    out = {'ok': False, 'engine': None, 'current': None, 'items': [], 'error': ''}
    cfg_path = we_config_path()
    if not cfg_path:
        out['error'] = '没找到 Wallpaper Engine（没装，或者 config.json 不在常见位置）'
        return out
    try:
        raw = json.load(open(cfg_path, encoding='utf-8-sig'))
    except Exception as err:
        out['error'] = '读不了 Wallpaper Engine 配置: %s' % (err,)
        return out
    gen = {}
    for k, v in raw.items():
        if k.startswith('?') or not isinstance(v, dict):
            continue
        g = v.get('general') or {}
        if g.get('wallpaperconfig') or g.get('wallpaperconfigrecent'):
            gen = g
            break
    if not gen:
        out['error'] = '配置里没有当前壁纸的记录（Wallpaper Engine 没运行过？）'
        out['engine'] = {'config': cfg_path, 'dir': os.path.dirname(cfg_path)}
        return out
    engine = {'config': cfg_path, 'dir': os.path.dirname(cfg_path),
              'running': any('wallpaper' in (p or '').lower() for p in _proc_names())}
    out['engine'] = engine
    seen = set()

    def collect(conf, fallback_title=''):
        files = ((conf or {}).get('selectedwallpapers') or {})
        for mon, d in sorted(files.items()):
            one = _we_one((d or {}).get('file'))
            if one:
                if fallback_title and not one.get('title'):
                    one['title'] = fallback_title
                one['monitor'] = mon
                return one
        return None

    def add_alts(one):
        '''场景壁纸抽出原图后还带着动图预览: 再单独列一条, 想要会动的就点那条'''
        gp = one.pop('gif', '')
        if not gp or not os.path.isfile(gp) or os.path.normcase(gp) in seen:
            return
        seen.add(os.path.normcase(gp))
        alt = dict(one)
        alt.update({'path': gp, 'kind': 'image', 'live': True, 'real': False,
                    'how': '动图预览（原作是场景壁纸）'})
        alt['title'] = (one.get('title') or '') + ' · 动图预览'
        out['items'].append(alt)

    cur = collect(gen.get('wallpaperconfig'))
    if cur:
        out['current'] = cur
        seen.add(os.path.normcase(cur['path']))
        add_alts(cur)
    for r in (gen.get('wallpaperconfigrecent') or []):
        one = collect(r.get('config'), str(r.get('title') or ''))
        if not one:
            continue
        key = os.path.normcase(one['path'])
        if key in seen:
            continue
        seen.add(key)
        one['title'] = str(r.get('title') or one.get('title') or '')
        out['items'].append(one)
        add_alts(one)
    # 上面只拿到"当前 + 最近用过"; 再把机器上装着的壁纸全扫一遍, 不然换一张里看不到它们
    try:
        seen_ids = set()
        for one in ([cur] if cur else []):
            seen_ids.add(one.get('id'))
        for one in list(out['items']):
            seen_ids.add(one.get('id'))
        scanned = we_scan_items(seen_ids)
        for one in scanned:
            out['items'].append(one)
            add_alts(one)
        out['scanned'] = len(scanned)
    except Exception as err:
        log('we scan failed: %r' % (err,))
        out['scanned'] = 0
    out['ok'] = True
    return out


def _proc_names():
    '''当前进程名列表（判断 Wallpaper Engine 在不在跑）'''
    if os.name != 'nt':
        return []
    out = []
    try:
        k32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        arr = (ctypes.c_ulong * 2048)()
        need = ctypes.c_ulong()
        if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(need)):
            return []
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(1024)
        for i in range(need.value // ctypes.sizeof(ctypes.c_ulong)):
            h = k32.OpenProcess(0x1000, False, arr[i])       # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                continue
            size.value = 1024
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                out.append(os.path.basename(buf.value))
            k32.CloseHandle(h)
    except Exception as err:
        log('proc list failed: %r' % (err,))
    return out


# ---------------------------------------------------------------- 窗口操作
def window_action(action):
    '''最小化 / 关窗 / 唤回 / 拖动 / 置顶 —— 给播放器窗口发原生消息'''
    if os.name != 'nt':
        return {'ok': False, 'error': '只有 Windows 有这套'}
    wins = find_app_window()
    if not wins:
        return {'ok': False, 'error': '没找到播放器窗口'}
    hwnd = wins[0]
    u = ctypes.windll.user32
    try:
        if action == 'minimize':
            u.ShowWindow(hwnd, 6)                      # SW_MINIMIZE
        elif action == 'close':
            # 不能真的销毁 Chromium 页面：<audio> 和播放队列都在页面里，销毁后声音会停。
            # 留在托盘时先把窗口隐藏，进程、页面和音频解码线程都继续运行；托盘「彻底退出」才真关。
            n = close_app_window()
            if not n:
                return {'ok': False, 'error': '没找到播放器窗口'}
            return {'ok': True, 'action': 'close', 'hwnd': hwnd, 'closed': n, 'hidden': not bool(find_app_window())}
        elif action == 'restore':
            u.ShowWindow(hwnd, 9)                      # SW_RESTORE
            u.SetForegroundWindow(hwnd)
        elif action == 'drag':
            u.ReleaseCapture()
            u.SendMessageW(hwnd, 0x00A1, 2, 0)         # WM_NCLBUTTONDOWN + HTCAPTION
        elif action == 'toggle-max':
            u.ShowWindow(hwnd, 9 if u.IsZoomed(hwnd) else 3)   # 9=SW_RESTORE 3=SW_MAXIMIZE
        elif action == 'topmost':
            u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        else:
            return {'ok': False, 'error': '不认识的动作: %s' % (action,)}
    except Exception as err:
        return {'ok': False, 'error': str(err)}
    return {'ok': True, 'action': action, 'hwnd': hwnd}


FRAMELESS_SEEN = set()


# DWM 属性号(Windows 11): 深色标题栏 / 边框色 / 标题栏底色 / 标题文字色
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
CAPTION_BG = 0x001C1012          # COLORREF = 0x00BBGGRR, 跟界面顶栏一个色系
CAPTION_FG = 0x00F2EAEA
CAPTION_BD = 0x002A1C1E
DWM_COLOR_DEFAULT = 0xFFFFFFFF


def _dwm_set(dwm, hwnd, attr, value):
    v = ctypes.c_int(value)
    return dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))


def set_frameless(on):
    '''把 Chromium --app 那条白标题栏并进软件: 染成跟界面同色的深色标题栏

    Chromium 的 --app 窗口一定会自己画一条标题栏(硬清 WS_CAPTION 只会变成一条
    半透明假标题栏, 还会挡住页面), 所以走"染色"路线: 底色/文字/边框全部换成界面
    的深色, 最小化/最大化/关闭仍然由系统那三个按钮负责, 顶栏空白处照旧能拖窗口。
    '''
    if os.name != 'nt':
        return 0
    try:
        dwm = ctypes.windll.dwmapi
        u = ctypes.windll.user32
        n = 0
        for hwnd in find_app_window():
            if on:
                _dwm_set(dwm, hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1)
                _dwm_set(dwm, hwnd, DWMWA_CAPTION_COLOR, CAPTION_BG)
                _dwm_set(dwm, hwnd, DWMWA_TEXT_COLOR, CAPTION_FG)
                _dwm_set(dwm, hwnd, DWMWA_BORDER_COLOR, CAPTION_BD)
                style = u.GetWindowLongW(hwnd, -16)
                if not style & 0x00C00000:                      # 万一之前被清掉的 WS_CAPTION 补回来
                    u.SetWindowLongW(hwnd, -16, style | 0x00C00000)
                    u.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0020 | 0x0002 | 0x0001)
            else:
                _dwm_set(dwm, hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 0)
                _dwm_set(dwm, hwnd, DWMWA_CAPTION_COLOR, DWM_COLOR_DEFAULT)
                _dwm_set(dwm, hwnd, DWMWA_TEXT_COLOR, DWM_COLOR_DEFAULT)
                _dwm_set(dwm, hwnd, DWMWA_BORDER_COLOR, DWM_COLOR_DEFAULT)
            n += 1
        return n
    except Exception as err:
        log('set_frameless failed: %r' % (err,))
        return 0


def frameless_watch():
    '''盯着窗口: 新开的窗口、被 Chromium 自己改回浅色的窗口, 过两秒再染一次

    守护线程, 跟着进程一起走, 不需要收尾
    '''
    while True:
        try:
            if CONFIG.get('frameless', True):
                n = set_frameless(True)
                if n and n not in FRAMELESS_SEEN:
                    FRAMELESS_SEEN.add(n)
                    log('窗口标题栏已并入软件: %s 个窗口' % (n,))
        except Exception as err:
            log('frameless_watch: %r' % (err,))
        time.sleep(2.0)


def pick_file(kind='media'):
    '''弹 Windows 原生「打开」对话框, 返回选中的路径 (用户取消就 cancel)'''
    if os.name != 'nt':
        return {'ok': False, 'error': '只有 Windows 有原生对话框'}
    try:
        from ctypes import wintypes
        filt = {
            'media': '图片和视频\0*.png;*.jpg;*.jpeg;*.webp;*.gif;*.bmp;*.avif;*.mp4;*.webm;*.mov;*.m4v\0'
                     '只要图片\0*.png;*.jpg;*.jpeg;*.webp;*.gif;*.bmp;*.avif\0'
                     '只要视频\0*.mp4;*.webm;*.mov;*.m4v\0所有文件\0*.*\0',
        }.get(kind, '所有文件\0*.*\0')

        class OPENFILENAMEW(ctypes.Structure):
            _fields_ = [
                ('lStructSize', wintypes.DWORD), ('hwndOwner', wintypes.HWND),
                ('hInstance', wintypes.HINSTANCE), ('lpstrFilter', wintypes.LPCWSTR),
                ('lpstrCustomFilter', wintypes.LPWSTR), ('nMaxCustFilter', wintypes.DWORD),
                ('nFilterIndex', wintypes.DWORD), ('lpstrFile', wintypes.LPWSTR),
                ('nMaxFile', wintypes.DWORD), ('lpstrFileTitle', wintypes.LPWSTR),
                ('nMaxFileTitle', wintypes.DWORD), ('lpstrInitialDir', wintypes.LPCWSTR),
                ('lpstrTitle', wintypes.LPCWSTR), ('Flags', wintypes.DWORD),
                ('nFileOffset', wintypes.WORD), ('nFileExtension', wintypes.WORD),
                ('lpstrDefExt', wintypes.LPCWSTR), ('lCustData', wintypes.LPARAM),
                ('lpfnHook', ctypes.c_void_p), ('lpTemplateName', wintypes.LPCWSTR)]

        buf = ctypes.create_unicode_buffer(32768)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = (find_app_window() or [0])[0]
        ofn.lpstrFilter = filt
        ofn.lpstrFile = buf
        ofn.nMaxFile = len(buf)
        ofn.lpstrTitle = '挑一张图片或视频当背景'
        ofn.Flags = 0x00080000 | 0x00001000 | 0x00000008      # EXPLORER | FILEMUSTEXIST | PATHMUSTEXIST
        if not ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
            return {'ok': False, 'cancel': True}
        return {'ok': True, 'path': buf.value}
    except Exception as err:
        log('pick_file failed: %r' % (err,))
        return {'ok': False, 'error': str(err)}


_BOOT_REVEALED = {'done': False}
_BOOT_GHOST = {'hooked': False, 'alpha0': False}
_WATCHDOG_STARTED = {'ok': False}


def _ghost_hook(timeout=4.0):
    '''[本地补丁] 窗口一出现就把它变透明并挪到最终位置。

    为什么要这样: 页面的入场动画(CSS animation, .view.enter > * / .rows-in > *)是在窗口
    第一次被合成时才起跑的 —— 窗口放在屏幕外, Chromium 压根不算它"可见", 动画不跑,
    于是"等它定稿再露面"永远等不到, 人看见的还是"出来之后玻璃再变一次"。
    设成 layer alpha=0 则窗口在屏幕内正常合成、动画正常跑, 但人看不见; 等页面说定稿了
    再把 alpha 调回 255 —— 出现的第一帧就是最终样子。'''
    import threading
    import time as _time

    def worker():
        import ctypes
        t0 = _time.time()
        user32 = ctypes.windll.user32
        while _time.time() - t0 < timeout:
            wins = find_app_window()
            if wins:
                hwnd = wins[0]
                try:
                    GWL_EXSTYLE = -20
                    WS_EX_LAYERED = 0x00080000
                    LWA_ALPHA = 2
                    ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED)
                    if not user32.SetLayeredWindowAttributes(hwnd, 0, 0, LWA_ALPHA):
                        # 这条路走不通(某些机器上 Chromium 不吃): 还原样式, 退回"就绪了再挪进来"
                        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
                        log('ghost: SetLayeredWindowAttributes 不可用, 退回等就绪再挪窗口')
                        return
                    _BOOT_GHOST['alpha0'] = True
                    try:
                        # 关掉 DWM 的开窗转场: 不然 alpha 调回 255 时窗口还会自己淡入 ~0.3 秒
                        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 3, ctypes.byref(ctypes.c_int(1)), 4)
                    except Exception:
                        pass
                    user32.SetWindowPos(hwnd, 0, 15, 15, 0, 0, 0x0001 | 0x0004 | 0x0040)
                    _BOOT_GHOST['hooked'] = True
                    log('ghost: 窗口已透明合成(alpha=0)并就位, 等页面定稿')
                except Exception as err:
                    log('ghost hook failed:', err)
                return
            _time.sleep(0.04)

    t = threading.Thread(target=worker, daemon=True)
    t.start()


def _window_watchdog():
    '''[本地补丁] 兜底: 播放器窗口不许长时间待在屏幕外(或透明)。

    为什么要有它: "先在屏幕外起、画好再挪进来"这条路, 一旦"露面"那一步没跑到(端口被旧进程
    占着、页面没喊就绪、标志位被上一次启动用掉……), 结果就是窗口永远看不见 —— 用户只会看到
    "打不开"。这个线程每 1.5 秒看一遍, 连续 4 次(约 6 秒)发现窗口在虚拟屏幕之外就强行挪回来;
    顺带把层叠 alpha 清成不透明。任何异常都不往外抛, 它只是兜底, 不许反过来把程序弄坏。'''
    import threading
    import time as _time

    def worker():
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        strikes = {}
        while True:
            try:
                _time.sleep(1.5)
                for hwnd in find_app_window():
                    r = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(r))
                    vs = (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77),
                          user32.GetSystemMetrics(78), user32.GetSystemMetrics(79))   # 虚拟屏幕 x/y/w/h
                    inside = (r.right > vs[0] + 40 and r.left < vs[0] + vs[2] - 40 and
                              r.bottom > vs[1] + 40 and r.top < vs[1] + vs[3] - 40)
                    if inside:
                        strikes.pop(hwnd, None)
                        continue
                    strikes[hwnd] = strikes.get(hwnd, 0) + 1
                    if strikes[hwnd] >= 4:
                        strikes.pop(hwnd, None)
                        try:
                            GWL_EXSTYLE = -20
                            WS_EX_LAYERED = 0x00080000
                            ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                            if ex & WS_EX_LAYERED:
                                user32.SetLayeredWindowAttributes(hwnd, 0, 255, 2)
                        except Exception:
                            pass
                        user32.SetWindowPos(hwnd, 0, 15, 15, 0, 0, 0x0001 | 0x0004 | 0x0040 | 0x0010)
                        log('watchdog: 窗口在屏幕外太久, 强行拉回 (hwnd=0x%X)' % hwnd)
            except Exception:
                pass

    t = threading.Thread(target=worker, daemon=True)
    t.start()


def _ghost_show(hwnd, user32):
    '''把透明窗口显出来(alpha=0 -> 255)'''
    try:
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        LWA_ALPHA = 2
        try:
            # 露面这一步同样别让 DWM 做开窗淡入(那是"露面后还要 0.3 秒才定下来"的最后一段)
            import ctypes as _ct
            _ct.windll.dwmapi.DwmSetWindowAttribute(hwnd, 3, _ct.byref(_ct.c_int(1)), 4)
        except Exception:
            pass
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if not (ex & WS_EX_LAYERED):
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED)
        user32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)
    except Exception as err:
        log('ghost show failed:', err)


def reveal_app_window(reason=''):
    '''[本地补丁] 让播放器窗口露面(位置就是 Windows 原来给它的 15,15)。

    两条路都通到这里: ①_ghost_hook 已经把窗口设成透明并挪到位 —— 这时调 alpha 就是露面
    (第一帧即为成品); ②透明这条路不可用(或页面没喊) —— 那就把它从屏幕外挪进来。

    窗口是先在屏幕外起的 —— 页面首帧之前是白的, 玻璃/镜片也要过一会儿才画完, 让人在这时候
    看见它, 看到的就是"打开后过一下子模糊才生效"。页面画到镜片就绪会 POST /api/boot-ok,
    这里负责挪回来(只挪一次); open_window 里另有 4 秒兜底, 保证不会一直看不见。'''
    if os.name != 'nt':
        return False
    # 注意: 这里**不能**因为"这个进程已经露面过一次"就提前返回 —— 关掉窗口再双击一次会新开一个
    # 窗口, 那个窗口同样得被挪进来(2026-12-11 的事故: 用户关窗再双击, 两个新窗口都留在屏幕外,
    # 表现为"打不开")。所以本函数任何时候都尽力露面, 幂等。
    try:
        import ctypes
        user32 = ctypes.windll.user32
        wins = find_app_window()
        for hwnd in wins:
            if _BOOT_GHOST['alpha0']:
                _ghost_show(hwnd, user32)          # 透明合成的那条路: 调 alpha 就是露面
            # SWP_NOSIZE | SWP_NOZORDER | SWP_SHOWWINDOW —— 尺寸不动(那是 --window-size 的事)
            user32.SetWindowPos(hwnd, 0, 15, 15, 0, 0, 0x0001 | 0x0004 | 0x0040)
            try:
                user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
        if wins:
            _BOOT_REVEALED['done'] = True
            log('reveal app window x%d (%s)' % (len(wins), reason))
        return bool(wins)
    except Exception as err:
        log('reveal_app_window failed:', err)
        return False


def find_app_window(include_hidden=False):
    '''找播放器窗口(Chromium/Chrome 的 --app 窗口，兼容旧 Edge 窗口), 返回 hwnd 列表。
    include_hidden=True 时也把为了后台播放而隐藏的窗口找出来（叫回窗口用）。'''
    if os.name != 'nt':
        return []
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        out = []

        def cb(hwnd, _):
            if not include_hidden and not user32.IsWindowVisible(hwnd):
                return True
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls, 128)
            if 'Chrome_WidgetWin' not in cls.value:
                return True
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buf, 512)
            if APP_NAME in buf.value:
                out.append(hwnd)
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows(WNDENUMPROC(cb), 0)
        return out
    except Exception as err:
        log('find_app_window failed:', err)
        return []


def close_app_window():
    '''点关闭按钮：默认只隐藏播放器窗口，页面/播放队列/音频继续在后台运行。
    只有托盘可用且开启「关窗后继续驻留」才隐藏；其他情况仍真正关闭窗口。'''
    if os.name != 'nt':
        return 0
    try:
        import ctypes
        wins = find_app_window()
        if not wins:
            return 0
        u = ctypes.windll.user32
        hide = bool(TRAY.get('ready') and CONFIG.get('suspend_to_tray', True))
        if hide:
            for hwnd in wins:
                u.ShowWindow(hwnd, 0)                 # SW_HIDE: 只藏窗，不销毁页面
            log(f'tray: 隐藏播放器窗口 x{len(wins)}（页面保持运行，播放不中断）')
        else:
            for hwnd in wins:
                u.PostMessageW(hwnd, 0x0010, 0, 0)    # 不能驻留托盘时才发 WM_CLOSE
            log(f'tray: 关闭播放器窗口 x{len(wins)}（未开启托盘驻留，播放停止）')
        return len(wins)
    except Exception as err:
        log('close_app_window failed:', err)
        return 0


def close_browser_windows():
    '''真正退出程序时销毁所有播放器窗口（包括已隐藏的），避免留下无声的 Chromium 孤儿窗。'''
    if os.name != 'nt':
        return 0
    try:
        wins = find_app_window(include_hidden=True)
        for hwnd in wins:
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)      # WM_CLOSE
        if wins:
            log(f'exit: 关闭播放器窗口 x{len(wins)}')
        return len(wins)
    except Exception as err:
        log('close_browser_windows failed:', err)
        return 0


def native_close_should_hide():
    '''系统关闭手势何时改成隐藏：只有托盘真挂着且用户开着驻留开关。'''
    return bool(TRAY.get('ready') and CONFIG.get('suspend_to_tray', True))


def native_close_to_tray():
    n = close_app_window()
    if n:
        log(f'guard: 原生关闭手势改为隐藏窗口 x{n}（页面与音频继续）')
    return n


def tray_open(icon=None, item=None):
    '''已经有窗口就把它叫到前面来, 没有才新开一个'''
    # 后台播放时窗口是隐藏的：普通查找只认可见窗，会误以为没有窗口而再开第二个。
    wins = find_app_window(include_hidden=True)
    if wins and os.name == 'nt':
        try:
            import ctypes
            u = ctypes.windll.user32
            for hwnd in wins:
                u.ShowWindow(hwnd, 9 if u.IsIconic(hwnd) else 5)   # 最小化→还原；隐藏→显示并保留最大化状态
                try:
                    u.SwitchToThisWindow(hwnd, True)        # 绕过前台锁定
                except Exception:
                    pass
                u.SetForegroundWindow(hwnd)
            log(f'tray: 把已有窗口叫到前面 x{len(wins)}')
            TRAY['seen'] = time.time()
            return
        except Exception as err:
            log('tray focus failed:', err)
    port = find_running_port() or SERVER_PORT[0]
    open_window(port)
    TRAY['seen'] = time.time()


def tray_suspend(icon=None, item=None):
    if not close_app_window():
        tray_notify('没找到播放器窗口（可能已经关了）')


def tray_clear(icon=None, item=None):
    rep = clear_cache(['search', 'cover', 'probe', 'log', 'pycache'])
    mb = rep['freedBytes'] / 1048576
    tray_notify(f'已清理 {rep["freedFiles"]} 个缓存文件，释放 {mb:.1f} MB')


def tray_folder(icon=None, item=None):
    try:
        os.startfile(CONFIG.get('save_dir') or DEFAULT_DOWNLOAD_DIR)     # noqa: S606
        log('tray: 打开下载目录', CONFIG.get('save_dir'))
    except Exception as err:
        log('tray folder failed:', err)


def tray_quit(icon=None, item=None):
    log('tray: 退出冬冬音乐')
    try:
        if TRAY['icon'] is not None:
            TRAY['icon'].stop()
    except Exception:
        pass
    TRAY['ready'] = False
    _delayed_exit()


def tray_start(port, public_port=None):
    '''把图标挂到任务栏右下角(可能在 ^ 折叠区)。失败不影响播放器本体'''
    SERVER_PORT[0] = public_port or port
    if pystray is None:
        log('tray unavailable:', TRAY_ERR or 'pystray 没装')
        return False
    img = _tray_image()
    if img is None:
        TRAY['error'] = TRAY['error'] or '托盘图标绘制失败'
        return False
    try:
        menu = pystray.Menu(
            pystray.MenuItem('打开播放器窗口', tray_open, default=True),
            pystray.MenuItem(lambda _item: '正在播放: ' + (TRAY['song'] or '—'), None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem('隐藏窗口，继续后台播放', tray_suspend),
            pystray.MenuItem('清理缓存', tray_clear),
            pystray.MenuItem('打开下载目录', tray_folder),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem('退出冬冬音乐', tray_quit),
        )
        icon = pystray.Icon('dongdong-music', img, tray_tip(), menu)
        threading.Thread(target=icon.run, daemon=True).start()
        for _ in range(60):                       # 等它真的挂上去
            time.sleep(0.05)
            if getattr(icon, '_running', False) or getattr(icon, 'visible', False):
                break
        TRAY['icon'] = icon
        TRAY['ready'] = True
        TRAY['error'] = ''
        log('tray icon ready (任务栏右下角, 可能在 ^ 折叠区里)')
        return True
    except Exception as err:
        TRAY['error'] = f'{type(err).__name__}: {err}'
        log('tray start failed:', err)
        return False


def tray_info():
    visible = find_app_window()
    all_wins = find_app_window(include_hidden=True)
    return {
        'ok': True,
        'available': TRAY['ready'],
        'error': TRAY['error'],
        'song': TRAY['song'],
        'resident': bool(CONFIG.get('suspend_to_tray', True)),
        'windowOpen': bool(visible),
        'windowHidden': bool(all_wins) and not bool(visible),
        'idleSeconds': int(time.time() - LAST_HIT[0]),
        'idleLimit': IDLE_LIMIT[0],
        'port': SERVER_PORT[0],
        'pystray': pystray is not None,
        'nativeGuard': window_guard.status(),
        'browser': BROWSER_INFO['family'],
        'browserPath': BROWSER_INFO['path'],
        'browserProfile': CHROMIUM_PROFILE_DIR if BROWSER_INFO['family'] != 'system-default' else '',
        'pid': os.getpid(),
    }


# ---------------------------------------------------------------- 启动
def port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((HOST, port)) == 0


def alive_instance(port):
    try:
        import requests
        r = requests.get(f'http://{HOST}:{port}/api/health', timeout=1.5)
        return r.status_code == 200 and r.json().get('ok')
    except Exception:
        return False


def find_browser():
    """找窗口用的 Chromium 内核浏览器；优先用完整包内置的 Playwright Chromium。

    可用 DD_BROWSER 指定一个 Chromium/Chrome 可执行文件（排在最前）。没有显式指定
    时使用随包 python\\playwright-browsers\\chromium-* 里的浏览器；源码运行或旧包
    没有内置浏览器时，再依次找项目内 Chromium、本机 Chrome/Chromium 和 Edge。
    """
    pf = os.environ.get('ProgramFiles', r'C:\Program Files')
    pf86 = os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')
    local = os.environ.get('LOCALAPPDATA', '')
    cands = [os.environ.get('DD_BROWSER', '').strip()]
    bundled_root = os.path.join(APP_DIR, 'python', 'playwright-browsers')
    try:
        entries = sorted(os.listdir(bundled_root), reverse=True)
    except OSError:
        entries = []
    for entry in entries:
        if entry.startswith('chromium-'):
            folder = os.path.join(bundled_root, entry)
            cands += [os.path.join(folder, 'chrome-win64', 'chrome.exe'),
                      os.path.join(folder, 'chrome-win', 'chrome.exe')]
    # 真正独立的 Chromium 或随项目放置的 Chromium 优先。
    for root in (os.path.join(APP_DIR, 'chromium'), os.path.join(APP_DIR, 'build', 'chromium'),
                 os.path.join(pf, 'Chromium', 'Application'), os.path.join(pf86, 'Chromium', 'Application'),
                 os.path.join(local, 'Chromium', 'Application') if local else ''):
        if root:
            cands += [os.path.join(root, 'chrome.exe'), os.path.join(root, 'chromium.exe')]
    # 本机已安装的 Google Chrome（Chromium 内核的稳定构建）。
    for root in (os.path.join(pf, 'Google', 'Chrome', 'Application'),
                 os.path.join(pf86, 'Google', 'Chrome', 'Application'),
                 os.path.join(local, 'Google', 'Chrome', 'Application') if local else ''):
        if root:
            cands.append(os.path.join(root, 'chrome.exe'))
    # 最后才回退 Edge，保证只有 Edge 的机器仍能打开窗口。
    cands += [os.path.join(pf86, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
              os.path.join(pf, 'Microsoft', 'Edge', 'Application', 'msedge.exe')]
    seen = set()
    for c in cands:
        if not c:
            continue
        key = os.path.normcase(os.path.abspath(c))
        if key in seen:
            continue
        seen.add(key)
        if os.path.isfile(c):
            return os.path.abspath(c)
    return None


def browser_family(path):
    name = os.path.basename(path or '').lower()
    if name == 'msedge.exe':
        return 'edge'
    if name in ('chrome.exe', 'chromium.exe', 'chromium-browser.exe'):
        return 'chromium'
    return 'custom'


def open_window(port):
    url = f'http://{HOST}:{port}/'
    if os.environ.get('DD_DBG'):
        url += '?dbg=1'          # 临时探针: DD_DBG=1 启动时页面会把切视图的毫秒级数据回传(量完就撤)
    browser = find_browser()
    if browser:
        profile = CHROMIUM_PROFILE_DIR
        try:
            os.makedirs(profile, exist_ok=True)
        except Exception as err:
            log('prepare browser profile failed:', err)
        # [本地补丁] 先在屏幕外起: 页面首帧之前是白的、玻璃/镜片也要过一会儿才画完,
        # 让它在这时候就被看见, 就是"打开后过一下子(模糊)才有效果"。页面就绪后由
        # /api/boot-ok 把窗口挪回来(见 reveal_app_window), 另有兜底超时。
        args = [browser, f'--app={url}', f'--user-data-dir={profile}', '--window-size=1360,900',
                '--window-position=-32000,-32000',
                '--no-first-run', '--no-default-browser-check',
                # 屏幕外的窗口 Chromium 会当"被遮挡/不活跃", 不关掉这些它连镜片都懒得建
                '--disable-features=Translate,CalculateNativeWinOcclusion',
                '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
                '--disable-background-timer-throttling',
                # 本地播放器只需渲染自己的页面。关掉隔离窗口用不到的后台扩展/服务，
                # 并把同站渲染进程合并；不要用 --single-process（会破坏媒体解码与稳定隔离）。
                '--disable-extensions', '--disable-component-extensions-with-background-pages',
                '--disable-default-apps', '--disable-sync', '--disable-background-networking',
                '--disable-component-update', '--no-service-autorun',
                '--disable-client-side-phishing-detection', '--metrics-recording-only',
                '--no-pings', '--disable-domain-reliability', '--disable-breakpad',
                '--process-per-site']
        try:
            subprocess.Popen(args, close_fds=True)
            family = browser_family(browser)
            BROWSER_INFO.update({'path': browser, 'family': family})
            log(f'opened app window (off-screen, {family}):', browser)
            # [本地补丁] 每次开窗都是新的一轮: 本轮的"露面"标志必须清零, 否则新窗口永远不露面。
            _BOOT_REVEALED['done'] = False
            _BOOT_GHOST['alpha0'] = False
            if not _WATCHDOG_STARTED['ok']:
                _WATCHDOG_STARTED['ok'] = True
                _window_watchdog()      # 兜底: 6 秒还没露面就强行拉回屏幕(见 _window_watchdog)
            try:
                _t = threading.Timer(4.5, lambda: reveal_app_window('兜底超时'))
                _t.daemon = True
                _t.start()
            except Exception as _e:
                log('reveal fallback timer failed:', _e)
            return True
        except Exception as err:
            log('browser launch failed:', err)
    try:
        BROWSER_INFO.update({'path': '', 'family': 'system-default'})
        webbrowser.open(url)
        return True
    except Exception as err:
        log('webbrowser failed:', err)
        return False


def find_running_port():
    """找一个正在跑的本机实例(exe 版第二次启动、以及停止脚本都用得上)"""
    import urllib.request
    for cand in range(UI_PORT[0], UI_PORT[0] + 20):
        try:
            with urllib.request.urlopen(f'http://{HOST}:{cand}/api/health', timeout=0.6) as resp:
                if b'"ok"' in resp.read(200):
                    return cand
        except Exception:
            continue
    return None


def stop_running():
    import urllib.request
    port = find_running_port()
    if not port:
        return 1
    try:
        req = urllib.request.Request(f'http://{HOST}:{port}/api/shutdown', data=b'', method='POST')
        with urllib.request.urlopen(req, timeout=5) as resp:
            resp.read()
        return 0
    except Exception:
        return 1


def main():
    global PORT
    window_guard.enable_dpi_awareness()
    ui_port_arg = 0
    for a in sys.argv:                       # --port=8766 可以指定端口(同时跑两份时用得上)
        if a.startswith('--port='):
            try:
                PORT = max(1024, min(65535, int(a.split('=', 1)[1])))
            except Exception:
                pass
        elif a.startswith('--ui-port='):
            try:
                ui_port_arg = max(1024, min(65535, int(a.split('=', 1)[1])))
            except Exception:
                pass
    if '--stop' in sys.argv:
        raise SystemExit(stop_running())
    if '--status' in sys.argv:
        pt = find_running_port()
        if not pt:
            print('not running')
            raise SystemExit(1)
        try:
            import urllib.request as _ur
            with _ur.urlopen(f'http://{HOST}:{pt}/api/tray', timeout=3) as resp:
                t = json.loads(resp.read().decode('utf-8', 'replace'))
            print(f'running on http://{HOST}:{pt}  (托盘: {"有" if t.get("available") else "无"}'
                  f'{", 驻留" if t.get("resident") else ", 空闲即退出"}'
                  f'{", 窗口开着" if t.get("windowOpen") else ", 窗口关着"}'
                  f'{", 正在播放: " + t["song"] if t.get("song") else ""})')
        except Exception:
            print(f'running on http://{HOST}:{pt}')
        raise SystemExit(0)
    # go 模式默认完全不导入旧 musicdl（省内存/启动时间，也不触发它的网络工作）。
    # 只有显式 online_engine=legacy_musicdl 回滚时才加载。
    if not GO_ENABLED:
        import_musicdl()
    load_playlists()
    port = PORT
    if port_in_use(port) and alive_instance(port):
        log('existing instance found, opening window only')
        tray_open()          # 窗口开着就调到前面, 没开才新开一个 —— 双击快捷方式不会越点越多
        return 0
    for cand in range(PORT, PORT + 20):
        if not port_in_use(cand):
            port = cand
            break
    server = ThreadingHTTPServer((HOST, port), Handler)
    server.daemon_threads = True
    server.request_queue_size = 128          # 本机播放器会同时开好几条音频流/封面连接, 别让 backlog 卡住新请求
    log(f'serving on http://{HOST}:{port}  (app dir: {APP_DIR})')
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ui_port = ui_port_arg or port
    UI_PORT[0] = ui_port
    SERVER_PORT[0] = ui_port
    LAST_HIT[0] = time.time()
    if '--no-tray' not in sys.argv:
        tray_start(port, public_port=ui_port)
    if os.name == 'nt' and '--no-tray' not in sys.argv:
        window_guard.start(APP_NAME, native_close_should_hide, native_close_to_tray)
        gs = window_guard.status()
        log(f'native close guard: hooks={gs["installed"]}/2 errors={gs["errors"]}')
    threading.Thread(target=_idle_watchdog, daemon=True).start()
    threading.Thread(target=we_warm_cache, daemon=True).start()
    if CONFIG.get('frameless', True):
        threading.Thread(target=frameless_watch, daemon=True).start()
    DESKTOP_LYRICS.auto_start(ui_port)
    if '--no-window' not in sys.argv:
        open_window(ui_port)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        DESKTOP_LYRICS.shutdown()
        shutdown_online_backend()
    return 0


if __name__ == '__main__':
    if '--desktop-lyrics-worker' in sys.argv:
        # PyInstaller 的 exe 入口是 app.py；歌词子进程也从这个 exe 起，
        # 但这个开关必须在主服务初始化前分流，不能启动第二套 HTTP / 托盘。
        _desktop_lyrics.worker_cli()
        raise SystemExit(0)
    sys.exit(main())
