# -*- coding: utf-8 -*-
"""受控的本机 go-music-dl 进程与 HTTP 客户端。

这个模块只负责三件事：管理官方 go-music-dl 子进程、把搜索页解析成纯元数据、
调用 inspect/lyric/download。它不导入 musicdl，也不做自动换源；何时解析、解析
哪个候选、失败后怎样降级全部由 app.py 的在线调度器决定。

后端固定使用官方 v1.1.11 的 ``web --no-browser --base-path /music`` 模式。
搜索端上游只提供服务端渲染 HTML，因此这里用标准库 HTMLParser 解析稳定的
``li.song-card`` 上的 data-* 属性；inspect、歌词和音频则走各自的 HTTP 接口。
"""
from __future__ import annotations

import atexit
import ctypes
import json
import os
import re
import sqlite3
import socket
import subprocess
import sys
import threading
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen


BACKEND_VERSION = 'v1.1.11'
BASE_PATH = '/music'
DEFAULT_TIMEOUT = 12.0
UA = 'DongDongMusic/1.5.1 (local go-music-lib adapter)'


# app 内一直使用旧音源 id 作为界面/歌单的稳定标识；这里只在边界转换成后端短名。
SOURCE_TO_VENDOR = {
    'NeteaseMusicClient': 'netease',
    'QQMusicClient': 'qq',
    'KugouMusicClient': 'kugou',
    'KuwoMusicClient': 'kuwo',
    'MiguMusicClient': 'migu',
    'QianqianMusicClient': 'qianqian',
    'BilibiliMusicClient': 'bilibili',
    'SodaMusicClient': 'soda',
    'FiveSingMusicClient': 'fivesing',
    'JamendoMusicClient': 'jamendo',
    'JooxMusicClient': 'joox',
    'AppleMusicClient': 'apple',
    'SpotifyMusicClient': 'spotify',
}
VENDOR_TO_SOURCE = {v: k for k, v in SOURCE_TO_VENDOR.items()}
GO_SOURCE_ORDER = [
    'NeteaseMusicClient', 'QQMusicClient', 'KugouMusicClient', 'KuwoMusicClient',
    'MiguMusicClient', 'QianqianMusicClient', 'SodaMusicClient', 'BilibiliMusicClient',
    'FiveSingMusicClient', 'JamendoMusicClient', 'JooxMusicClient',
    'AppleMusicClient', 'SpotifyMusicClient',
]


class GoBackendError(RuntimeError):
    """后端不可达或返回了不能理解的数据。message 可以直接展示给本机用户。"""


class _SongCardParser(HTMLParser):
    """收集服务端结果列表里的 li.song-card，忽略脚本与嵌套标签。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.cards = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != 'li':
            return
        data = {str(k).lower(): (v if v is not None else '') for k, v in attrs}
        classes = set((data.get('class') or '').split())
        if 'song-card' in classes and data.get('data-id') and data.get('data-source'):
            self.cards.append(data)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def _positive_int(value):
    try:
        n = int(float(str(value).strip()))
        return n if n > 0 else 0
    except Exception:
        return 0


def _duration_text(value):
    """把上游 data-duration 的秒数/分秒串规整为秒。"""
    raw = str(value or '').strip()
    if not raw:
        return 0
    if ':' in raw:
        try:
            parts = [int(x) for x in raw.split(':')]
        except Exception:
            return 0
        total = 0
        for part in parts:
            total = total * 60 + part
        return total if total > 0 else 0
    return _positive_int(raw)


def _clean_cover(raw):
    value = str(raw or '').strip()
    if value.startswith('//'):
        value = 'https:' + value
    if value.lower().startswith(('http://', 'https://')):
        return value
    return ''


def _extra_obj(raw):
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or '{}')
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _parse_size_text(raw):
    """inspect 的 size 是 "10.8 MB" 一类显示值；只用于显示/估算，不冒充真实字节数。"""
    text = str(raw or '').strip()
    m = re.match(r'^\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGT]?i?B|B)\s*$', text, re.I)
    if not m:
        return 0
    unit = m.group(2).upper().replace('IB', 'B')
    mult = {'B': 1, 'KB': 1024, 'MB': 1024 ** 2, 'GB': 1024 ** 3, 'TB': 1024 ** 4}.get(unit, 0)
    return int(float(m.group(1)) * mult) if mult else 0


def parse_search_html(text):
    """从官方结果页提取元数据，绝不从页面文案猜可播放性。"""
    parser = _SongCardParser()
    try:
        parser.feed(str(text or ''))
        parser.close()
    except Exception as err:
        raise GoBackendError(f'搜索结果页解析失败：{err}') from err
    out, seen = [], set()
    for idx, a in enumerate(parser.cards):
        vendor = str(a.get('data-source') or '').strip().lower()
        source = VENDOR_TO_SOURCE.get(vendor)
        gid = str(a.get('data-id') or '').strip()
        if not source or not gid or gid in seen:
            continue
        seen.add(gid)
        extra = _extra_obj(a.get('data-extra'))
        name = str(a.get('data-name') or '').strip()
        if not name:
            continue
        dur = _duration_text(a.get('data-duration'))
        out.append({
            'id': gid, 'vendor': vendor, 'source': source, 'name': name,
            'singer': str(a.get('data-artist') or '').strip(),
            'album': str(a.get('data-album') or '').strip(),
            'album_id': str(a.get('data-album-id') or '').strip(),
            'durationS': dur, 'cover': _clean_cover(a.get('data-cover')),
            'extra': extra, 'rank': idx,
            'size_display': str(a.get('data-sort-size') or '').strip(),
            'bitrate_display': str(a.get('data-sort-bitrate') or '').strip(),
        })
    return out


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return int(s.getsockname()[1])


if os.name == 'nt':
    from ctypes import wintypes

    class _IoCounters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            'ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
            'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ('PerProcessUserTimeLimit', ctypes.c_longlong),
            ('PerJobUserTimeLimit', ctypes.c_longlong),
            ('LimitFlags', wintypes.DWORD),
            ('MinimumWorkingSetSize', ctypes.c_size_t),
            ('MaximumWorkingSetSize', ctypes.c_size_t),
            ('ActiveProcessLimit', wintypes.DWORD),
            ('Affinity', ctypes.c_size_t),
            ('PriorityClass', wintypes.DWORD),
            ('SchedulingClass', wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ('BasicLimitInformation', _BasicLimits),
            ('IoInfo', _IoCounters),
            ('ProcessMemoryLimit', ctypes.c_size_t),
            ('JobMemoryLimit', ctypes.c_size_t),
            ('PeakProcessMemoryUsed', ctypes.c_size_t),
            ('PeakJobMemoryUsed', ctypes.c_size_t),
        ]


def _attach_kill_on_close(proc):
    """Windows: 父进程即使被强杀，Job 句柄关闭也会带走 sidecar，避免孤儿占内存。"""
    if os.name != 'nt':
        return None
    try:
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(job)
            return None
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        if not k32.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle))):
            k32.CloseHandle(job)
            return None
        return job
    except Exception:
        return None


class GoBackend:
    def __init__(self, exe_path, data_dir, log_path=None, startup_timeout=12.0, desktop=False):
        self.exe_path = os.path.abspath(str(exe_path))
        self.data_dir = os.path.abspath(str(data_dir))
        self.log_path = str(log_path or os.path.join(self.data_dir, 'go-engine.log'))
        self.startup_timeout = float(startup_timeout)
        # 仅官方扫码需要 /qr_login（CLI 模式下该路由要求管理员登录）。
        # --desktop 是官方内嵌模式：只监听回环、关闭该管理登录保护；单独数据目录
        # 和日志，不改变主播放 sidecar 的生命周期、Cookie 库或流媒体接口。
        self.desktop = bool(desktop)
        self._lock = threading.RLock()
        self._proc = None
        self._job = None
        self._log_fp = None
        self._port = 0
        self._started_at = 0.0
        self._starts = 0
        self._inspect_cache = {}
        self._vip_probe_cache = {}
        self._vip_probe_lock = threading.Lock()
        self._stats = {
            'search_calls': 0, 'inspect_calls': 0, 'lyric_calls': 0,
            'stream_url_calls': 0, 'restarts': 0, 'errors': 0, 'last_error': '',
        }
        self._stats_lock = threading.Lock()
        atexit.register(self.shutdown)

    @property
    def base(self):
        port = int(self._port or 0)
        return f'http://127.0.0.1:{port}{BASE_PATH}' if port else ''

    def _bump(self, key, value=1):
        with self._stats_lock:
            self._stats[key] = self._stats.get(key, 0) + value

    def _stat(self, key, value):
        with self._stats_lock:
            self._stats[key] = value

    def _alive_locked(self):
        return self._proc is not None and self._proc.poll() is None and self._port

    def _probe_locked(self, timeout=0.7):
        if not self._alive_locked():
            return False
        try:
            req = Request(self.base + '/', headers={'User-Agent': UA})
            with urlopen(req, timeout=timeout) as resp:
                # 首次启动可能跳到 /setup；只要本机 HTTP 服务已响应，就说明进程在听。
                return 100 <= int(resp.status) < 600
        except HTTPError as err:
            return 100 <= int(err.code) < 600
        except Exception:
            return False

    def ensure_started(self):
        with self._lock:
            if self._alive_locked():
                return
            self._stop_locked()
            if not os.path.isfile(self.exe_path):
                raise GoBackendError(
                    f'找不到 go-music-lib 后端：{self.exe_path}。请确认 build\\go\\music-dl.exe 完整。')
            os.makedirs(self.data_dir, exist_ok=True)
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            if self.desktop:
                # 官方桌面模式若缺少这个相对目录会选择系统「音乐」库；提前放在
                # sidecar 自己的数据目录下，仅用于登录，不碰用户的媒体目录。
                os.makedirs(os.path.join(self.data_dir, 'data', 'downloads'), exist_ok=True)
            last = ''
            for _attempt in range(3):
                port = _free_port()
                if self.desktop:
                    args = [self.exe_path, 'web', '--desktop', '--no-browser', f'--port={port}']
                else:
                    args = [self.exe_path, 'web', '--no-browser', f'--port={port}', '--base-path', BASE_PATH]
                try:
                    self._log_fp = open(self.log_path, 'ab', buffering=0)
                    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                    proc = subprocess.Popen(
                        args, cwd=self.data_dir, stdin=subprocess.DEVNULL,
                        stdout=self._log_fp, stderr=subprocess.STDOUT,
                        creationflags=flags, close_fds=True)
                except Exception as err:
                    last = str(err)
                    self._close_log_locked()
                    continue
                self._proc, self._port = proc, port
                self._job = _attach_kill_on_close(proc)
                end = time.time() + self.startup_timeout
                while time.time() < end:
                    if proc.poll() is not None:
                        last = f'进程提前退出（code {proc.returncode}）'
                        break
                    if self._probe_locked(0.5):
                        self._started_at = time.time()
                        self._starts += 1
                        self._stat('restarts', max(0, self._starts - 1))
                        return
                    time.sleep(0.12)
                self._stop_locked()
            raise GoBackendError(f'go-music-lib 后端没有就绪：{last or "启动超时"}')

    def _close_log_locked(self):
        if self._log_fp is not None:
            try:
                self._log_fp.close()
            except Exception:
                pass
            self._log_fp = None

    def _stop_locked(self):
        job, proc = self._job, self._proc
        self._job = self._proc = None
        self._port = 0
        if job is not None and os.name == 'nt':
            try:
                ctypes.WinDLL('kernel32').CloseHandle(wintypes.HANDLE(job))
            except Exception:
                pass
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=1.0)
            except Exception:
                pass
        self._close_log_locked()

    def shutdown(self):
        with self._lock:
            self._stop_locked()

    @staticmethod
    def cookie_headers_from_accounts(accounts):
        """把冬冬音乐自己的账号登录态转成后端认识的 Cookie 请求头，只在内存中转。

        仅处理两套客户端都有的平台。账号文件仍由原程序管理；不读取浏览器、不读取
        其他程序的凭据，也不把这些值写入日志或任何返回值。
        """
        result = {}
        mapping = {
            'qq': 'qq', 'netease': 'netease', 'kugou': 'kugou',
            'bilibili': 'bilibili', 'soda': 'soda',
        }
        if not isinstance(accounts, dict):
            return result
        for account_key, vendor in mapping.items():
            rec = accounts.get(account_key)
            jar = rec.get('cookies') if isinstance(rec, dict) else None
            if not isinstance(jar, dict):
                continue
            pairs = []
            for k, v in jar.items():
                ks, vs = str(k).strip(), str(v).strip() if v is not None else ''
                if ks and vs and '\r' not in ks and '\n' not in ks and '\r' not in vs and '\n' not in vs:
                    pairs.append(f'{ks}={vs}')
            if pairs:
                result[vendor] = '; '.join(pairs)
        return result

    def sync_cookies(self, accounts, restart=True):
        """把本应用已有登录态同步给 go sidecar；返回是否有变化，绝不返回 Cookie。

        官方 Web 端也支持独立登录，但本应用没有嵌入它的管理页，所以这里只复用
        用户已在本应用登录过的平台。设置库与 sidecar 数据都在 runtime 下，随本机
        用户目录权限保护；切换回 legacy 时不使用这份库。
        """
        if not self._alive_locked():
            self.ensure_started()
        desired = self.cookie_headers_from_accounts(accounts)
        managed = ('qq', 'netease', 'kugou', 'bilibili', 'soda')
        db_path = os.path.join(self.data_dir, 'data', 'settings.db')
        changed = False
        try:
            con = sqlite3.connect(db_path, timeout=5.0)
            try:
                table = con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='cookie_entries'").fetchone()
                if not table:
                    return False
                old = dict(con.execute('SELECT source, value FROM cookie_entries').fetchall())
                for vendor in managed:
                    want = desired.get(vendor)
                    have = old.get(vendor)
                    if want is None:
                        # 应用里已退出登录的平台，后端也不能继续带着旧 Cookie。
                        if vendor in old:
                            con.execute('DELETE FROM cookie_entries WHERE source=?', (vendor,))
                            changed = True
                    elif want != have:
                        con.execute(
                            'INSERT INTO cookie_entries(source, value, updated_at) VALUES(?,?,CURRENT_TIMESTAMP) '
                            'ON CONFLICT(source) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP',
                            (vendor, want))
                        changed = True
                con.commit()
            finally:
                con.close()
        except Exception as err:
            self._bump('errors')
            self._stat('last_error', f'cookie-sync {type(err).__name__}')
            return False
        if changed and restart:
            with self._lock:
                self._stop_locked()
                self.ensure_started()
        return changed

    def _request(self, path, params=None, timeout=DEFAULT_TIMEOUT, accept='application/json', method='GET'):
        self.ensure_started()
        with self._lock:
            base = self.base
        url = base + path
        if params:
            url += '?' + urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
        data = b'' if method == 'POST' else None
        req = Request(url, data=data, headers={'User-Agent': UA, 'Accept': accept}, method=method)
        try:
            with urlopen(req, timeout=timeout) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except HTTPError as err:
            body = b''
            try:
                body = err.read(4096)
            except Exception:
                pass
            text = body.decode('utf-8', 'replace')[:300]
            self._bump('errors')
            self._stat('last_error', f'{path} HTTP {err.code}')
            raise GoBackendError(f'go-music-lib {path} 返回 HTTP {err.code}：{text}') from err
        except (URLError, TimeoutError, OSError) as err:
            self._bump('errors')
            self._stat('last_error', f'{path} {type(err).__name__}')
            raise GoBackendError(f'go-music-lib 请求超时或中断：{err}') from err

    def qr_login_create(self, source='kugou', timeout=20.0):
        """创建官方引擎自己的扫码会话；只返回二维码 URL/key，不接触账号资料。

        酷狗会员音质走 KugouLite 的 v5 链路，必须使用引擎创建的登录会话携带的
         token、userid、KUGOU_API_MID 和 dfid。旧网页扫码只给前两项，不能拿它
        推导会员权益；这里直接把引擎的官方会话交给界面继续轮询。
        """
        if source != 'kugou':
            raise GoBackendError('unsupported qr login source')
        try:
            _, _, raw = self._request('/qr_login/kugou', timeout=timeout, method='POST')
            got = json.loads(raw.decode('utf-8'))
            if not isinstance(got, dict):
                raise ValueError('qr session is not an object')
            key = str(got.get('key') or '').strip()
            url = str(got.get('url') or '').strip()
            if not key or not url.startswith('https://'):
                raise ValueError('qr session is incomplete')
            return {'key': key, 'url': url, 'expires_at': int(got.get('expires_at') or 0)}
        except GoBackendError:
            # 上游错误正文可能包含认证参数，统一去掉正文，避免日志或界面泄密。
            raise GoBackendError('官方扫码登录通道暂时不可用') from None
        except Exception as err:
            self._bump('errors')
            self._stat('last_error', f'qr-login-create {type(err).__name__}')
            raise GoBackendError(f'官方扫码登录响应无效：{type(err).__name__}') from None

    def qr_login_check(self, key, source='kugou', timeout=20.0):
        """轮询官方扫码会话；成功时原样带回引擎签发的完整 Cookie（只供内存保存）。"""
        if source != 'kugou' or not str(key or '').strip():
            raise GoBackendError('invalid qr login check')
        try:
            _, _, raw = self._request('/qr_login/kugou', {'key': str(key).strip()}, timeout=timeout)
            got = json.loads(raw.decode('utf-8'))
            if not isinstance(got, dict):
                raise ValueError('qr result is not an object')
            status = str(got.get('status') or 'failed').strip().lower()
            if status not in ('waiting', 'scanned', 'success', 'expired', 'failed'):
                status = 'failed'
            if status != 'success':
                return {'status': status}
            jar = got.get('cookies')
            if not isinstance(jar, dict):
                raise ValueError('qr result has no cookie map')
            cookies = {}
            for k, v in jar.items():
                ks, vs = str(k).strip(), str(v).strip() if v is not None else ''
                if ks and vs and '\r' not in ks and '\n' not in ks and '\r' not in vs and '\n' not in vs:
                    cookies[ks] = vs
            needed = ('token', 'userid', 'KUGOU_API_MID', 'dfid')
            if not all(cookies.get(k) for k in needed):
                raise ValueError('qr result lacks required kugou device cookies')
            self.invalidate_vip_cache()
            return {'status': 'success', 'cookies': cookies}
        except GoBackendError:
            raise GoBackendError('官方扫码登录轮询暂不可用') from None
        except Exception as err:
            self._bump('errors')
            self._stat('last_error', f'qr-login-check {type(err).__name__}')
            raise GoBackendError(f'官方扫码登录响应无效：{type(err).__name__}') from None

    def search(self, source, keyword, limit=10, timeout=DEFAULT_TIMEOUT):
        vendor = SOURCE_TO_VENDOR.get(source)
        if not vendor:
            raise GoBackendError(f'go-music-lib 不支持音源 {source}')
        keyword = str(keyword or '').strip()
        if not keyword:
            return []
        self._bump('search_calls')
        _, headers, body = self._request(
            '/search', {'q': keyword, 'type': 'song', 'sources': vendor},
            timeout=timeout, accept='text/html')
        ctype = str(headers.get('Content-Type') or headers.get('content-type') or '').lower()
        if 'json' in ctype:
            raise GoBackendError('搜索结果不是预期页面（收到 JSON，可能后端版本不匹配）')
        try:
            text = body.decode('utf-8')
        except UnicodeDecodeError:
            text = body.decode('utf-8', 'replace')
        rows = parse_search_html(text)
        # 防后端将来返回混合源时串桶：一个请求只认自己请求的源。
        rows = [r for r in rows if r.get('vendor') == vendor]
        for i, row in enumerate(rows):
            row['rank'] = i
        rows.sort(key=lambda r: r.get('rank', 0))
        limit = max(1, int(limit or 10))
        return rows[:limit]

    @staticmethod
    def _inspect_params(meta):
        source = meta.get('source') or VENDOR_TO_SOURCE.get(meta.get('vendor', ''), '')
        vendor = SOURCE_TO_VENDOR.get(source, meta.get('vendor', ''))
        p = {'id': str(meta.get('id') or ''), 'source': vendor}
        dur = _positive_int(meta.get('durationS') or meta.get('duration'))
        if dur:
            p['duration'] = str(dur)
        extra = _extra_obj(meta.get('extra'))
        if extra:
            p['extra'] = json.dumps(extra, ensure_ascii=False, separators=(',', ':'))
        # 仅会员优先路由会显式写 auto：官方引擎在同一次请求里按账号权益选最高
        # 实际可用档位，逐单曲向下兼容；普通请求不改变原来的默认音质。
        # 此参数也会经 _song_params 带给取流/下载，保证解析与交付的是同一档。
        if str(meta.get('quality') or '').strip() == 'auto':
            p['quality'] = 'auto'
        return p

    def inspect(self, meta, timeout=8.0, use_cache=True):
        """只检查一个指定候选；返回规范化结果，不搜索、不换源。"""
        params = self._inspect_params(meta)
        if not params['id'] or not params['source']:
            return {'valid': False, 'status': 'invalid', 'reason': 'missing_id', 'retryable': False}
        key = json.dumps(params, ensure_ascii=False, sort_keys=True)
        now = time.time()
        if use_cache:
            with self._lock:
                hit = self._inspect_cache.get(key)
                if hit and hit[0] > now:
                    return dict(hit[1])
        self._bump('inspect_calls')
        try:
            _, _, body = self._request('/inspect', params, timeout=timeout)
            raw = json.loads(body.decode('utf-8'))
        except GoBackendError:
            raise
        except Exception as err:
            raise GoBackendError(f'inspect 返回无法解析：{err}') from err
        if not isinstance(raw, dict):
            raise GoBackendError('inspect 返回格式不匹配')
        valid = bool(raw.get('valid')) and str(raw.get('status') or '') == 'valid'
        url = str(raw.get('url') or '') if valid else ''
        result = {
            'valid': bool(valid and url.startswith(('http://', 'https://'))),
            'status': str(raw.get('status') or ('valid' if valid else 'invalid')),
            'reason': str(raw.get('reason') or ''),
            'retryable': bool(raw.get('retryable')),
            'retry_after_ms': int(raw.get('retry_after_ms') or 0),
            'preview_only': bool(raw.get('preview_only')),
            'url': url,
            'size': str(raw.get('size') or ''),
            'size_bytes': _parse_size_text(raw.get('size')),
            'bitrate': str(raw.get('bitrate') or ''),
            'raw': raw,
        }
        # 成功链接短缓存；明确不存在的候选短缓存，避免重复点击连续打上游。
        ttl = 45.0 if result['valid'] else (1.0 if result['retryable'] else 8.0)
        with self._lock:
            self._inspect_cache[key] = (now + ttl, result)
            if len(self._inspect_cache) > 300:
                for k in [k for k, v in self._inspect_cache.items() if v[0] <= now][:150]:
                    self._inspect_cache.pop(k, None)
        return result

    @staticmethod
    def _vip_sources_from_settings(payload):
        """只读官方引擎实际探测到的音质权益，不从昵称/历史 vipType 推断。

        仅本应用支持登录且带会员音质的三个来源参与。其它来源即使把某个音质
        标成 VIP（例如未登录的咪咕也可能有无损档），也不代表本应用用户的会员身份。
        返回来源 id，不保存或返回任何设置正文、Cookie、账号资料。
        """
        options = payload.get('audioQualityOptions') if isinstance(payload, dict) else None
        if not isinstance(options, dict):
            return ()
        result = []
        for vendor, source in (('qq', 'QQMusicClient'), ('netease', 'NeteaseMusicClient'),
                               ('kugou', 'KugouMusicClient')):
            choices = options.get(vendor)
            if not isinstance(choices, list):
                continue
            if any(isinstance(opt, dict) and opt.get('vip') is True and str(opt.get('value') or '').strip()
                   for opt in choices):
                result.append(source)
        return tuple(result)

    def invalidate_vip_cache(self):
        """登录/换号成功后立刻丢弃旧的权益结论，下一次路由按新账号重新探测。"""
        with self._vip_probe_lock:
            self._vip_probe_cache.clear()

    def vip_sources(self, refresh=False, max_age=120.0, timeout=25.0):
        """返回当前引擎账号**实测可用**的会员音源（稳定顺序：QQ、网易云、酷狗）。

        go-music-lib 的 /settings 会用已同步的登录态逐档探测真实可取的音质。
        这里只解析 audioQualityOptions 中带 vip=true 的档位，不使用账号记录里的
        旧 vipType。探测失败会抛异常，由路由层保守地按普通账号处理并回退。
        缓存绑定 sidecar 本次启动；登录/退出导致 cookie 同步重启或官方登录完成时失效。
        酷狗真实会员可能逐曲探测多档，默认等待略长于普通接口。
        """
        self.ensure_started()
        with self._lock:
            stamp = (int(self._port or 0), float(self._started_at or 0))
        now = time.monotonic()
        with self._vip_probe_lock:
            hit = self._vip_probe_cache.get('entry')
            if (not refresh and hit and hit[0] == stamp and now - hit[1] < float(max_age)):
                return tuple(hit[2])
            try:
                _, _, body = self._request('/settings', timeout=timeout)
                payload = json.loads(body.decode('utf-8'))
                if not isinstance(payload, dict):
                    raise ValueError('settings payload is not an object')
                sources = self._vip_sources_from_settings(payload)
            except GoBackendError:
                raise
            except Exception as err:
                self._bump('errors')
                self._stat('last_error', f'vip-probe {type(err).__name__}')
                raise GoBackendError(f'Vip probe failed: {type(err).__name__}') from err
            # 探测期间 sidecar 可能重载了登录态，旧进程的结论不能写进新一代缓存。
            with self._lock:
                if stamp == (int(self._port or 0), float(self._started_at or 0)):
                    self._vip_probe_cache['entry'] = (stamp, now, sources)
            return sources

    @staticmethod
    def _song_params(meta):
        p = GoBackend._inspect_params(meta)
        p.update({
            'name': str(meta.get('name') or ''),
            'artist': str(meta.get('singer') or meta.get('artist') or ''),
            'album': str(meta.get('album') or ''),
            'cover': str(meta.get('cover') or ''),
        })
        return p

    def stream_url(self, meta):
        """返回本机 sidecar 的流入口；它自己附平台头并支持 Range，不依赖会过期的外链。"""
        self._bump('stream_url_calls')
        params = self._song_params(meta)
        params['stream'] = '1'
        self.ensure_started()
        return self.base + '/download?' + urlencode(params, doseq=True)

    def lyric(self, meta, timeout=6.0):
        self._bump('lyric_calls')
        params = self._song_params(meta)
        params['format'] = 'auto'
        try:
            _, _, body = self._request('/lyric', params, timeout=timeout, accept='text/plain')
            text = body.decode('utf-8', 'replace').strip()
        except GoBackendError:
            return ''
        if not text or '纯音乐 / 无歌词' in text[:60] or text.upper() in ('NULL', 'NONE'):
            return ''
        return text

    def health(self):
        with self._lock:
            running = self._alive_locked()
            proc = self._proc
            pid = int(proc.pid) if proc is not None else 0
            port = int(self._port or 0)
        with self._stats_lock:
            stats = dict(self._stats)
        return {
            'engine': 'go-music-lib', 'version': BACKEND_VERSION,
            'running': bool(running), 'pid': pid, 'port': port,
            'data_dir': self.data_dir, 'stats': stats,
        }


_BACKEND = None
_BACKEND_LOCK = threading.Lock()


def get_backend(exe_path, data_dir, log_path=None):
    global _BACKEND
    with _BACKEND_LOCK:
        if _BACKEND is None:
            _BACKEND = GoBackend(exe_path, data_dir, log_path)
        return _BACKEND
