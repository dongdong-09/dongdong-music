# -*- coding: utf-8 -*-
"""官方网页登录会话采集（仅用于用户本人在 QQ 音乐官方页面完成授权）。

QQ 互联的扫码协议即使换到了音乐 key，也不等同于 QQ 音乐网页实际签发的
播放域会话。这里不再猜测 Cookie 字段：打开一个全新的真实 Chromium 会话，
让官方页面自己完成 QQ 登录和音乐域跳转，只读取该浏览器实际收到的会话。

只在内存中把采集结果交给调用方；临时浏览器资料目录在退出时删除。
不打印、不落盘任何 Cookie、URL 参数或上游原始应答。
"""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from pathlib import Path


LOGIN_URL = 'https://y.qq.com/n/ryqq/profile'
LOGIN_FALLBACK_URL = 'https://y.qq.com/'
PLAYER_URL = 'https://y.qq.com/n/ryqq/player'
WARMUP_DELAY = 5.0
SESSION_TTL = 300.0

PLAYBACK_KEYS = ('qm_keyst', 'qqmusic_key', 'music_key', 'wxskey')
_PRIORITY = (
    'uin', 'qqmusic_uin', 'wxuin', 'login_type', 'qm_keyst', 'qqmusic_key',
    'music_key', 'musickey', 'p_skey', 'skey', 'psrf_qqopenid',
    'psrf_qqunionid', 'psrf_qqaccess_token', 'psrf_qqrefresh_token',
    'wxopenid', 'wxunionid', 'wxrefresh_token', 'wxskey', 'p_uin', 'ptcz', 'RK',
)
_ACTIVE = {'opening', 'waiting', 'authorizing', 'authorized'}


def _present(value):
    text = str(value or '').strip()
    return bool(text and text not in ('0', 'null', 'undefined'))


def _cookie_value(mapping, names):
    for name in names:
        if _present(mapping.get(name)):
            return str(mapping[name])
    return ''


def qq_uin_from_cookies(mapping):
    """QQ 网页会在 uin/qqmusic_uin 等字段里带前导 o；只取真实数字身份。"""
    raw = _cookie_value(mapping, ('uin', 'qqmusic_uin', 'wxuin', 'p_uin'))
    digits = ''.join(ch for ch in raw if ch.isdigit())
    return digits.lstrip('0') or digits


def has_account_session(mapping):
    if not qq_uin_from_cookies(mapping):
        return False
    return bool(_cookie_value(mapping, (
        'p_skey', 'skey', 'psrf_qqaccess_token', 'psrf_qqrefresh_token',
        'wxrefresh_token', 'wxskey',
    ) + PLAYBACK_KEYS))


def has_playback_session(mapping):
    return bool(qq_uin_from_cookies(mapping) and _cookie_value(mapping, PLAYBACK_KEYS))


def _domain_score(domain, path, expires, now):
    domain = str(domain or '').lstrip('.').lower()
    if domain == 'y.qq.com' or domain.endswith('.y.qq.com'):
        score = 400
    elif domain == 'qqmusic.qq.com' or domain.endswith('.qqmusic.qq.com'):
        score = 360
    elif domain == 'qq.com':
        score = 240
    elif domain.endswith('.qq.com'):
        score = 160
    else:
        return -1
    if str(path or '/') == '/':
        score += 40
    if expires > now:
        score += min(20, int((expires - now) // 86400))
    return score


def select_browser_cookies(rows, now=None):
    """把 Chromium 的分域 Cookie 合成一份请求头；返回 (字典, 请求头)。

    同名 Cookie 可能分别存在于 qq.com 与 y.qq.com。优先采用音乐域实际
    收到的那一份，其次才看通用 QQ 域；不接受其他站点的同名 Cookie。
    """
    now = time.time() if now is None else float(now)
    picked = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        name, value = str(row.get('name') or ''), str(row.get('value') or '')
        if not name or not value:
            continue
        try:
            expires = float(row.get('expires') if row.get('expires') is not None else -1)
        except (TypeError, ValueError):
            expires = -1.0
        if expires > 0 and expires <= now:
            continue
        score = _domain_score(row.get('domain'), row.get('path'), expires, now)
        if score < 0:
            continue
        # 原始候选本身不落盘；排序只在内存里挑选最具体的一份。
        rank = (score, 1 if row.get('secure') else 0, expires,
                str(row.get('domain') or ''), str(row.get('path') or '/'))
        if name not in picked or rank > picked[name][0]:
            picked[name] = (rank, value)
    ordered = [(name, picked[name][1]) for name in _PRIORITY if name in picked]
    seen = {name for name, _ in ordered}
    ordered.extend((name, pair[1]) for name, pair in picked.items() if name not in seen)
    mapping = {name: value for name, value in ordered}
    return mapping, '; '.join(f'{name}={value}' for name, value in ordered)


def find_chromium(explicit=None):
    """返回浏览器可执行文件：显式指定 → 完整包内置 Chromium → 系统 Chrome/Edge。

    不读取用户个人资料目录；源码环境没有内置浏览器时仍可回退系统浏览器。
    """
    candidates = [explicit, os.environ.get('DD_MUSIC_BROWSER_EXE')]
    bundled_root = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'python', 'playwright-browsers')
    try:
        entries = sorted(os.listdir(bundled_root), reverse=True)
    except OSError:
        entries = []
    for entry in entries:
        if entry.startswith('chromium-'):
            folder = os.path.join(bundled_root, entry)
            candidates += [os.path.join(folder, 'chrome-win64', 'chrome.exe'),
                           os.path.join(folder, 'chrome-win', 'chrome.exe')]
    for env_name in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
        root = os.environ.get(env_name)
        if root:
            candidates += [
                os.path.join(root, 'Google', 'Chrome', 'Application', 'chrome.exe'),
                os.path.join(root, 'Chromium', 'Application', 'chrome.exe'),
                os.path.join(root, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
            ]
    candidates += [shutil.which('chrome'), shutil.which('msedge'), shutil.which('chromium')]
    for item in candidates:
        if item and os.path.isfile(item):
            return item
    return ''


def open_official_login_panel(page):
    """点官网自己的「立即登录」入口展开原生扫码弹层；不填写任何凭据、不代点确认。

    官网退出态个人页有时先显示宣传页和按钮，并不会自动弹出二维码。这里只找
    可见的公开入口，失败就留给用户在官方窗口里操作；不读取或提交登录表单值。
    """
    try:
        entry = page.get_by_text('立即登录', exact=True).first
        entry.wait_for(state='visible', timeout=12000)
        entry.click(timeout=4000)
        return True
    except Exception:
        pass
    try:
        # 兼容官网改版后只保留顶栏「登录」的情形。只点可见入口，不按坐标猜。
        entries = page.get_by_text('登录', exact=True)
        for i in range(min(entries.count(), 8)):
            entry = entries.nth(i)
            if entry.is_visible():
                entry.click(timeout=4000)
                return True
    except Exception:
        pass
    return False


class QQWebLogin:
    """一次只运行一个隔离的官方登录窗口；所有 Playwright 调用都在工作线程。"""

    def __init__(self, *, headless=False, executable_path=None, timeout=SESSION_TTL,
                 temp_parent=None):
        self._headless = bool(headless)
        self._executable = executable_path
        self._timeout = float(timeout)
        self._temp_parent = temp_parent
        self._lock = threading.Lock()
        self._gen = 0
        self._state = 'idle'
        self._message = ''
        self._cookies = None
        self._started = 0.0
        self._stop = None
        self._thread = None

    def _snapshot_locked(self):
        return {'state': self._state, 'message': self._message}

    def snapshot(self):
        with self._lock:
            return self._snapshot_locked()

    def start(self):
        with self._lock:
            if self._state in _ACTIVE:
                return self._snapshot_locked()
            self._gen += 1
            gen = self._gen
            stop = threading.Event()
            self._stop = stop
            self._state = 'opening'
            self._message = '正在打开 QQ 音乐官方登录窗口…'
            self._cookies = None
            self._started = time.monotonic()
            worker = threading.Thread(target=self._run, args=(gen, stop),
                                      name='qq-official-web-login', daemon=True)
            self._thread = worker
            worker.start()
            return self._snapshot_locked()

    def cancel(self):
        with self._lock:
            stop = self._stop
            if self._state in ('opening', 'waiting', 'authorizing'):
                self._state = 'cancelled'
                self._message = '已取消官方网页授权'
            if stop:
                stop.set()
            return self._snapshot_locked()

    def take_authorized(self):
        """只交付一次；随后窗口任务归零，避免重复保存同一个会话。"""
        with self._lock:
            if self._state != 'authorized' or not self._cookies:
                return None
            cookies = dict(self._cookies)
            self._cookies = None
            self._state = 'idle'
            self._message = ''
            return cookies

    def _update(self, gen, state, message=''):
        with self._lock:
            if gen != self._gen:
                return
            self._state = state
            self._message = message

    def _run(self, gen, stop):
        profile_dir = ''
        context = None
        try:
            try:
                from playwright.sync_api import sync_playwright
            except Exception:
                self._update(gen, 'failed', '缺少官方网页登录组件，请先安装 requirements.txt 中的 Playwright 依赖')
                return
            executable = find_chromium(self._executable)
            if not executable:
                # 允许 Playwright 已安装的自带 Chromium；系统 Chrome/Edge 仍是首选。
                executable = None
            profile_dir = tempfile.mkdtemp(
                prefix='ddmusic-qq-web-login-',
                dir=self._temp_parent if self._temp_parent and os.path.isdir(self._temp_parent) else None,
            )
            with sync_playwright() as pw:
                options = {
                    'headless': self._headless,
                    'viewport': None,
                    'locale': 'zh-CN',
                    'args': ['--no-first-run', '--no-default-browser-check',
                             '--disable-extensions', '--disable-sync'],
                }
                if executable:
                    options['executable_path'] = executable
                try:
                    context = pw.chromium.launch_persistent_context(profile_dir, **options)
                except Exception:
                    self._update(gen, 'failed', '无法打开官方登录浏览器，请确认已安装 Chrome 或 Edge')
                    return
                page = context.pages[0] if context.pages else context.new_page()
                try:
                    page.goto(LOGIN_URL, wait_until='domcontentloaded', timeout=45000)
                except Exception:
                    if stop.is_set():
                        return
                    try:
                        page.goto(LOGIN_FALLBACK_URL, wait_until='domcontentloaded', timeout=30000)
                    except Exception:
                        self._update(gen, 'failed', '官方登录页暂时无法打开，请检查网络后重试')
                        return
                if stop.is_set():
                    return
                # 只在官网自己的页面点开登录入口，让用户看到官方原生二维码。
                # 不注入脚本、不代填账号密码、不触碰任何验证码/确认按钮。
                open_official_login_panel(page)
                if stop.is_set():
                    return
                self._update(gen, 'waiting', '请在弹出的官方窗口用手机 QQ 扫码并确认登录')
                generic_since = None
                warmup_opened = False
                warmup_page = None
                while not stop.is_set():
                    if time.monotonic() - self._started >= self._timeout:
                        self._update(gen, 'failed', '官方登录窗口已超时，请重新打开')
                        return
                    try:
                        rows = context.cookies()
                    except Exception:
                        self._update(gen, 'failed', '官方登录窗口已关闭，请重新打开')
                        return
                    mapping, _header = select_browser_cookies(rows)
                    if has_playback_session(mapping):
                        # 以官方页面自己写入的稳定结果为准；此时账号与播放域票据都已生成。
                        if not stop.wait(0.35):
                            rows = context.cookies()
                            mapping, _header = select_browser_cookies(rows)
                            if has_playback_session(mapping):
                                with self._lock:
                                    if gen != self._gen or stop.is_set():
                                        return
                                    self._cookies = mapping
                                    self._state = 'authorized'
                                    self._message = '官方网页已完成授权，正在同步账号…'
                                return
                    elif has_account_session(mapping):
                        if generic_since is None:
                            generic_since = time.monotonic()
                        self._update(gen, 'authorizing', '已检测到账号登录，正在等待官方网页签发音乐播放授权…')
                        # 官方 OAuth 回调偶尔只先落到通用 QQ 会话；另开一个真实
                        # 浏览器页访问官方播放器，让站点自己完成票据交换。
                        if not warmup_opened and generic_since and time.monotonic() - generic_since >= WARMUP_DELAY:
                            warmup_opened = True
                            try:
                                warmup_page = context.new_page()
                                warmup_page.goto(PLAYER_URL, wait_until='domcontentloaded', timeout=35000)
                                if not page.is_closed():
                                    page.bring_to_front()
                            except Exception:
                                if stop.is_set():
                                    return
                                # 用户仍可在原窗口完成登录；下一轮继续只读核查 Cookie。
                    stop.wait(0.5)
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            if profile_dir:
                shutil.rmtree(profile_dir, ignore_errors=True)
            with self._lock:
                if gen == self._gen and self._state not in ('authorized', 'failed'):
                    if self._state != 'cancelled':
                        self._state = 'cancelled'
                        self._message = '官方登录窗口已关闭，请重新打开'
