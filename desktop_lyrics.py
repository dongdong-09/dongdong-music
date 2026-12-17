"""冬冬音乐 · 桌面歌词

独立的小窗口进程, 不依赖浏览器窗口是否在最前面。主播放器还是唯一的播放方,
它把当前歌曲 / 播放进度 / 已解析的歌词同步到 app.py 的内存; 本文件的两部分各司其职:

* Manager: app.py 导入它, 管子进程、保存位置和配色、中转播放控制和主页面发来的快照;
* --worker: 独立的置顶原生窗口(Tk), 只做绘制、拖动和按钮输入, 自己不播放音频。

这样歌词可以盖在浏览器、桌面或其他软件上, 主窗口最小化也不影响; 主页面关了,
心跳会自然停掉这个子进程, 不会留下一个孤儿窗口。
"""
import ctypes
import json
import math
import os
import subprocess
import sys
import threading
import time
import traceback
import types
import urllib.request


WINDOW_TITLE = '冬冬桌面歌词'
SCRIPT_PATH = os.path.abspath(__file__)
STYLES = ['solid', 'clear', 'blur', 'glass']
# 框体尺寸是逻辑像素；默认值保持原来的 980 × 190，四边与圆角随新比例重绘。
WIN_W, WIN_H = 980, 190
BOX_MIN_W, BOX_MAX_W = 640, 1440
BOX_MIN_H, BOX_MAX_H = 150, 360
DEFAULT_CONFIG = {'font': 34, 'theme': 0, 'style': 'solid', 'opacity': 100,
                  'width': WIN_W, 'height': WIN_H,
                  'show_next': True, 'show_progress': True, 'shadow': True,
                  'locked': False, 'x': None, 'y': None, 'wanted': False}
HEARTBEAT_LOST = 8.0
HEARTBEAT_HIDDEN = 75.0            # 最小化后 Chromium 会把定时器降到约一分钟一次, 给足宽限
WORKER_FLAGS = 0x08000000             # CREATE_NO_WINDOW


def _idle_play():
    return {'title': '', 'artist': '', 'status': 'idle', 'playing': False, 'time': 0.0,
            'duration': 0.0, 'lines': [], 'received': time.time()}


def _as_int(value, default, lo, hi):
    try:
        return max(lo, min(hi, int(value)))
    except Exception:
        return default


def _safe_text(value, limit):
    if not isinstance(value, str):
        value = '' if value is None else str(value)
    return value.replace('\x00', '').strip()[:limit]


class Manager:
    """主进程里的唯一管理者 (只在 app.py 里实例化一次)。所有状态都在内存里, 设置单独落盘。"""

    def __init__(self, runtime_dir):
        self.runtime_dir = runtime_dir
        self.settings_path = os.path.join(runtime_dir, 'desktop_lyrics.json')
        self.log_path = os.path.join(runtime_dir, 'desktop_lyrics.log')
        self.lock = threading.RLock()
        self.proc = None
        self.port = 0
        self.started_at = 0.0
        self.last_heartbeat = 0.0
        self.hidden = False
        self.last_error = ''
        self.commands = []
        self.seq = 0
        self.play = _idle_play()
        self.config = self._load_config()

    def _log(self, text):
        try:
            os.makedirs(self.runtime_dir, exist_ok=True)
            with open(self.log_path, 'a', encoding='utf-8') as fp:
                fp.write(time.strftime('%Y-%m-%d %H:%M:%S ') + str(text) + '\n')
        except Exception:
            pass

    def _load_config(self):
        cfg = dict(DEFAULT_CONFIG)
        try:
            with open(self.settings_path, 'r', encoding='utf-8') as fp:
                raw = json.load(fp)
            if isinstance(raw, dict):
                cfg['font'] = _as_int(raw.get('font'), cfg['font'], 22, 48)
                cfg['theme'] = _as_int(raw.get('theme'), cfg['theme'], 0, 3)
                cfg['style'] = raw.get('style') if raw.get('style') in STYLES else cfg['style']
                cfg['opacity'] = _as_int(raw.get('opacity'), cfg['opacity'], 40, 100)
                cfg['width'] = _as_int(raw.get('width'), cfg['width'], BOX_MIN_W, BOX_MAX_W)
                cfg['height'] = _as_int(raw.get('height'), cfg['height'], BOX_MIN_H, BOX_MAX_H)
                for key in ('show_next', 'show_progress', 'shadow'):
                    cfg[key] = bool(raw.get(key, cfg[key]))
                cfg['locked'] = bool(raw.get('locked', False))
                for key in ('x', 'y'):
                    if raw.get(key) is not None:
                        cfg[key] = _as_int(raw.get(key), None, -20000, 20000)
                cfg['wanted'] = bool(raw.get('wanted', False))
        except Exception:
            pass
        return cfg

    def _save_config_locked(self):
        try:
            os.makedirs(self.runtime_dir, exist_ok=True)
            tmp = self.settings_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as fp:
                json.dump(self.config, fp, ensure_ascii=False, indent=2)
            os.replace(tmp, self.settings_path)
        except Exception as err:
            self.last_error = '保存桌面歌词设置失败: %s' % (err,)

    def _log_tail(self, limit=240):
        try:
            with open(self.log_path, 'rb') as fp:
                fp.seek(0, os.SEEK_END)
                size = fp.tell()
                fp.seek(max(0, size - 1500))
                text = fp.read().decode('utf-8', 'replace')
            lines = [x.strip() for x in text.splitlines() if x.strip()]
            return (lines[-1] if lines else '')[:limit]
        except Exception:
            return ''

    def _check_alive_locked(self):
        p = self.proc
        if p is None:
            return False
        code = p.poll()
        if code is None:
            return True
        self.proc = None
        if code:
            tail = self._log_tail()
            self.last_error = ('歌词窗口已退出 (%s)%s' % (code, ': ' + tail if tail else ''))[:300]
            self._log('worker exited code=%s %s' % (code, tail))
        return False

    def _status_locked(self):
        alive = self._check_alive_locked()
        grace = HEARTBEAT_HIDDEN if self.hidden else HEARTBEAT_LOST
        if alive and self.last_heartbeat and time.time() - self.last_heartbeat > grace:
            self._log('worker heartbeat lost; stopping overlay')
            self._stop_locked(False)
            alive = False
        return {'ok': True, 'active': alive,
                'pid': self.proc.pid if alive and self.proc is not None else 0,
                'locked': bool(self.config['locked']), 'font': int(self.config['font']),
                'theme': int(self.config['theme']), 'wanted': bool(self.config['wanted']),
                'style': self.config['style'], 'opacity': int(self.config['opacity']),
                'width': int(self.config['width']), 'height': int(self.config['height']),
                'show_next': bool(self.config['show_next']), 'show_progress': bool(self.config['show_progress']),
                'shadow': bool(self.config['shadow']),
                'cursor': int(self.seq), 'error': '' if alive else self.last_error}

    def _worker_exe(self):
        exe = sys.executable
        folder = os.path.dirname(exe)
        if os.path.basename(exe).lower() == 'python.exe':
            guess = os.path.join(folder, 'pythonw.exe')
            if os.path.isfile(guess):
                return guess
        return exe

    def _start_locked(self, port):
        if self._check_alive_locked():
            return
        self.last_error = ''
        try:
            os.makedirs(self.runtime_dir, exist_ok=True)
            exe = self._worker_exe()
            if getattr(sys, 'frozen', False):
                # exe 版只有一个入口 (app.py)；由它识别专用开关并转进这个 worker。
                cmd = [exe, '--desktop-lyrics-worker', '--worker', '--port=%d' % int(port),
                       '--app-pid=%d' % os.getpid()]
                cwd = os.path.dirname(exe)
            else:
                cmd = [exe, SCRIPT_PATH, '--worker', '--port=%d' % int(port),
                       '--app-pid=%d' % os.getpid()]
                cwd = os.path.dirname(SCRIPT_PATH)
            env = os.environ.copy()
            env['PYTHONIOENCODING'] = 'utf-8'
            with open(self.log_path, 'ab') as logf:
                self.proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL,
                                             stdout=logf, stderr=logf, close_fds=True, env=env,
                                             creationflags=WORKER_FLAGS if os.name == 'nt' else 0)
            self.port = int(port)
            self.started_at = self.last_heartbeat = time.time()
            self.commands = []
            self.seq = 0
            self.play = _idle_play()
            self.hidden = False
            self._log('worker started pid=%s port=%s' % (self.proc.pid, port))
        except Exception as err:
            self.proc = None
            self.last_error = '桌面歌词启动失败: %s' % (err,)
            self._log(self.last_error)

    def _stop_locked(self, by_user):
        p, self.proc = self.proc, None
        if by_user:
            self.config['wanted'] = False
            self._save_config_locked()
        self.last_heartbeat = 0.0
        self.commands = []
        if p is not None:
            try:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=1.2)
                    except Exception:
                        p.kill()
            except Exception:
                pass
        if by_user:
            self.last_error = ''

    def auto_start(self, port):
        with self.lock:
            if self.config.get('wanted'):
                self._start_locked(port)
            return self._status_locked()

    def set_enabled(self, on, port):
        with self.lock:
            if on:
                if not self.config.get('wanted'):
                    self.config['wanted'] = True
                    self._save_config_locked()
                self._start_locked(port)
            else:
                self._stop_locked(True)
            return self._status_locked()

    def status(self):
        with self.lock:
            return self._status_locked()

    def state_for_worker(self):
        with self.lock:
            st = self._status_locked()
            if not st['active']:
                return {'ok': False, 'active': False}
            out = dict(st)
            out.update({'play': dict(self.play), 'now': time.time()})
            return out

    def sync(self, body, since=0):
        with self.lock:
            st = self._status_locked()
            if not st['active']:
                st['commands'] = []
                return st
            self.last_heartbeat = time.time()
            try:
                now = time.time()
                self.hidden = bool(body.get('hidden'))
                status = _safe_text(body.get('status'), 24) or 'idle'
                if status not in ('playing', 'paused', 'idle', 'loading', 'error'):
                    status = 'idle'
                play = {'title': _safe_text(body.get('title'), 180),
                        'artist': _safe_text(body.get('artist'), 180),
                        'status': status, 'playing': bool(body.get('playing')),
                        'time': max(0.0, min(86400.0, float(body.get('time') or 0))),
                        'duration': max(0.0, min(86400.0, float(body.get('duration') or 0))),
                        'received': now}
                lines = body.get('lines')
                if isinstance(lines, list):
                    clean = []
                    for row in lines[:400]:
                        if not isinstance(row, dict):
                            continue
                        text = _safe_text(row.get('text'), 500)
                        stamp = row.get('t')
                        if stamp is not None:
                            try:
                                stamp = float(stamp)
                                if not math.isfinite(stamp) or stamp < 0 or stamp > 86400:
                                    stamp = None
                            except Exception:
                                stamp = None
                        if stamp is None and not text:
                            continue
                        clean.append({'t': stamp, 'text': text})
                    play['lines'] = clean
                else:
                    play['lines'] = self.play.get('lines') or []
                self.play = play
            except Exception as err:
                self._log('sync ignored malformed snapshot: %r' % (err,))
            now = time.time()
            self.commands = [c for c in self.commands if now - c['at'] <= 3.5][-30:]
            st = self._status_locked()
            st['commands'] = [dict(c) for c in self.commands if c['id'] > int(since or 0)]
            return st

    def add_command(self, cmd):
        if cmd not in ('prev', 'toggle', 'next', 'settings'):
            return {'ok': False, 'error': 'unknown command'}
        with self.lock:
            if not self._check_alive_locked():
                return {'ok': False, 'error': 'desktop lyrics is not active'}
            self.seq += 1
            self.commands.append({'id': self.seq, 'cmd': cmd, 'at': time.time()})
            return {'ok': True, 'cursor': self.seq}

    def update_config(self, body):
        with self.lock:
            changed = False
            if 'font' in body:
                value = _as_int(body.get('font'), self.config['font'], 22, 48)
                changed |= value != self.config['font']
                self.config['font'] = value
            if 'theme' in body:
                value = _as_int(body.get('theme'), self.config['theme'], 0, 3)
                changed |= value != self.config['theme']
                self.config['theme'] = value
            if 'style' in body and body.get('style') in STYLES:
                changed |= body['style'] != self.config['style']
                self.config['style'] = body['style']
            if 'opacity' in body:
                value = _as_int(body.get('opacity'), self.config['opacity'], 40, 100)
                changed |= value != self.config['opacity']
                self.config['opacity'] = value
            for key, lo, hi in (('width', BOX_MIN_W, BOX_MAX_W), ('height', BOX_MIN_H, BOX_MAX_H)):
                if key in body:
                    value = _as_int(body.get(key), self.config[key], lo, hi)
                    changed |= value != self.config[key]
                    self.config[key] = value
            for key in ('show_next', 'show_progress', 'shadow'):
                if key in body:
                    value = bool(body.get(key))
                    changed |= value != self.config[key]
                    self.config[key] = value
            if 'locked' in body:
                value = bool(body.get('locked'))
                changed |= value != self.config['locked']
                self.config['locked'] = value
            for key in ('x', 'y'):
                if key in body and body.get(key) is not None:
                    value = _as_int(body.get(key), self.config.get(key) or 0, -20000, 20000)
                    changed |= value != self.config.get(key)
                    self.config[key] = value
            if changed:
                self._save_config_locked()
            return self._status_locked()

    def request_close(self):
        with self.lock:
            self.config['wanted'] = False
            self._save_config_locked()
            return {'ok': True}

    def shutdown(self):
        """应用退出时清掉子进程; 不改 wanted, 下次打开还能恢复。"""
        with self.lock:
            self._stop_locked(False)


# --------------------------------------------------------------------------- 窗口进程
KEY_COLOR = '#010203'

THEMES = [
    {'name': '绯雾', 'bg1': '#23152b', 'bg2': '#17111f', 'border': '#694360',
     'title': '#b9a4c7', 'cur': '#ffe8f5', 'glow': '#9b3d78', 'next': '#c9afd6',
     'shadow': '#130b1d',
     'accent': '#ff7dbe', 'btn': '#30213a', 'btnhover': '#4b2d53', 'track': '#3e2e48', 'btntext': '#f2e5f7'},
    {'name': '冰蓝', 'bg1': '#142536', 'bg2': '#0d1723', 'border': '#315773',
     'title': '#96b3ca', 'cur': '#e3f8ff', 'glow': '#19759f', 'next': '#9fc6dc',
     'shadow': '#06111e',
     'accent': '#45d4ff', 'btn': '#1a3042', 'btnhover': '#244860', 'track': '#213a4d', 'btntext': '#e4f4ff'},
    {'name': '琥珀', 'bg1': '#2b2115', 'bg2': '#1b150f', 'border': '#6d5431',
     'title': '#ceb78d', 'cur': '#fff2d2', 'glow': '#9f641e', 'next': '#d7be91',
     'shadow': '#160f09',
     'accent': '#ffc15a', 'btn': '#362a1b', 'btnhover': '#503d25', 'track': '#463723', 'btntext': '#fff0d2'},
    {'name': '月白', 'bg1': '#242731', 'bg2': '#15171e', 'border': '#4d5467',
     'title': '#aab3c7', 'cur': '#ffffff', 'glow': '#536283', 'next': '#b4bfd3',
     'shadow': '#080b12',
     'accent': '#dbe8ff', 'btn': '#282d3a', 'btnhover': '#3a4355', 'track': '#343a4a', 'btntext': '#f3f6ff'},
]

# 浅色底景上的反色墨色。和四套配色同色相，但把明度压到足够深；下一句比主歌词再深一点，
# 因为它的字号小、笔画细。halo 是反转时用的浅色描边，保证窗内一半暗一半亮也能分级读清。
ADAPTIVE_DARK_INKS = [
    {'cur': '#2c1329', 'next': '#301a2c', 'halo': '#fff3fa', 'accent': '#7a1454'},
    {'cur': '#0c2638', 'next': '#132c3e', 'halo': '#edfaff', 'accent': '#005070'},
    {'cur': '#3b240b', 'next': '#3a2a12', 'halo': '#fff8e8', 'accent': '#6b3c00'},
    {'cur': '#111722', 'next': '#1b2230', 'halo': '#f6f8ff', 'accent': '#274666'},
]
# sRGB 三通道各 256 项的线性光查表，采样每个像素时不做 pow，两段歌词加进度条一次探测也很轻。
_SRGB_LINEAR = tuple(v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
                     for v in (i / 255.0 for i in range(256)))


def _ink_luminance(value):
    """相对明度(WCAG)。value 可以是 #rrggbb 或 0..255 的 RGB 三元组。"""
    if isinstance(value, str):
        value = tuple(int(value.lstrip('#')[i:i + 2], 16) for i in (0, 2, 4))
    r, g, b = value
    return .2126 * _SRGB_LINEAR[int(r)] + .7152 * _SRGB_LINEAR[int(g)] + .0722 * _SRGB_LINEAR[int(b)]


def _ink_contrast(lum_a, lum_b):
    lo, hi = sorted((float(lum_a), float(lum_b)))
    return (hi + .05) / (lo + .05)


def _ink_rgb(value):
    if isinstance(value, str):
        return tuple(int(value.lstrip('#')[i:i + 2], 16) for i in (0, 2, 4))
    return tuple(int(v) for v in value[:3])


def _choose_ink_tone(background, light_color, dark_color, current=None, alpha=1.0, card=None, height=1):
    """看当前文字周围真实的底色分布：比较主题浅墨与深墨的中位对比度，亮底用深墨、暗底用浅墨。

    background 是 _ring_samples 取到的 RGB(Y) 像素；也兼容纯明度值供小规模校验。
    雾面/透明的整窗 alpha 小于 1 时，字本身也被同比例稀释：必须比较真正会显示出来的
    混色，而不是把候选墨色当成不透明。雾面还要先从合成后的卡片颜色反推壁纸，才能知道
    渗上来的光有多亮；否则半透明深字会和变亮的卡面糊在一起。
    已选中的方向有 7% 的粘滞区，动态壁纸亮度在临界值附近来回时不会两套字色高速闪烁。
    """
    if not background:
        return current or 'light'
    alpha = max(.01, min(1.0, float(alpha)))
    card_lo = _ink_rgb(card['bg1']) if card is not None else None
    card_hi = _ink_rgb(card['bg2']) if card is not None else None
    scores = {}
    for tone, color in (('light', light_color), ('dark', dark_color)):
        ink = _ink_rgb(color)
        ratios = []
        for sample in background:
            if isinstance(sample, (int, float)):
                ratios.append(_ink_contrast(_ink_luminance(ink), float(sample)))
                continue
            bg_rgb = sample[:3]
            bg_lum = _ink_luminance(bg_rgb)
            ink_lum = _ink_luminance(ink)
            if alpha < .999:
                if card_lo is not None:
                    yy = float(sample[3]) if len(sample) > 3 else 0.0
                    t = min(1.0, yy / max(1.0, float(height) - 1.0) * 1.35)
                    base = tuple(card_lo[i] + (card_hi[i] - card_lo[i]) * t for i in range(3))
                    denom = max(1e-6, 1.0 - alpha)
                    wall = tuple(max(0.0, min(255.0, (s - alpha * c) / denom)) for s, c in zip(bg_rgb, base))
                else:
                    wall = bg_rgb
                shown = tuple(alpha * i + (1.0 - alpha) * w for i, w in zip(ink, wall))
                ink_lum = _ink_luminance(shown)
            ratios.append(_ink_contrast(ink_lum, bg_lum))
        ratios.sort()
        scores[tone] = ratios[len(ratios) // 2]
    if current == 'dark':
        return 'light' if scores['light'] > scores['dark'] * 1.07 else 'dark'
    if current == 'light':
        return 'dark' if scores['dark'] > scores['light'] * 1.07 else 'light'
    return 'dark' if scores['dark'] > scores['light'] else 'light'


# 实时磨砂的染色。和网页玻璃同一套光学顺序: 先让背后的颜色透上来，再叠柔光、上沿高光和细边；
# 不再用整块灰紫亚克力盖住桌面。RGB 按四套配色分别调过冷暖，强度参与不透明度刻度。
FROST_TINTS = [
    {'blur': (62, 45, 100), 'glass': (66, 43, 112)},
    {'blur': (32, 78, 132), 'glass': (28, 78, 146)},
    {'blur': (108, 72, 32), 'glass': (118, 68, 23)},
    {'blur': (72, 84, 128), 'glass': (78, 88, 142)},
]
# 雾面、模糊、玻璃共用同一几何圆角（原生像素）；表层罩光、单圈细边与原生合成底也跟随这个值。
# DWM 的 DWMWCP_ROUND 只有约 8px，放不下雾面的 31px 圆角，所以实时模糊改由独立合成层按此半径裁切。
FROST_CORNER_RADIUS = 31

# 歌词栏上的快捷设置: 小型原生浮层, 不跟着主播放器页面走。
QUICK_W, QUICK_H = 480, 484
QUICK_STYLES = [('solid', '雾面'), ('clear', '透明'), ('blur', '模糊'), ('glass', '玻璃')]
QUICK_SWATCHES = [
    ('#ff72b6', '#8f6dff', '#ffd0e8'),
    ('#45d4ff', '#397ff4', '#d7f4ff'),
    ('#ffb84d', '#ff8955', '#ffe9b8'),
    ('#dbe8ff', '#94a9cf', '#ffffff'),
]


def _load_worker_config():
    path = os.path.join(os.path.dirname(SCRIPT_PATH), 'runtime', 'desktop_lyrics.json')
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(path, 'r', encoding='utf-8') as fp:
            raw = json.load(fp)
        cfg.update(raw if isinstance(raw, dict) else {})
        cfg['font'] = _as_int(cfg.get('font'), 34, 22, 48)
        cfg['theme'] = _as_int(cfg.get('theme'), 0, 0, len(THEMES) - 1)
        cfg['style'] = cfg.get('style') if cfg.get('style') in STYLES else 'solid'
        cfg['opacity'] = _as_int(cfg.get('opacity'), 100, 40, 100)
        cfg['width'] = _as_int(cfg.get('width'), WIN_W, BOX_MIN_W, BOX_MAX_W)
        cfg['height'] = _as_int(cfg.get('height'), WIN_H, BOX_MIN_H, BOX_MAX_H)
        for key in ('show_next', 'show_progress', 'shadow'):
            cfg[key] = bool(cfg.get(key, DEFAULT_CONFIG[key]))
        cfg['locked'] = bool(cfg.get('locked'))
        for k in ('x', 'y'):
            cfg[k] = None if cfg.get(k) is None else _as_int(cfg.get(k), None, -20000, 20000)
    except Exception:
        pass
    return cfg


def _rounded_points(x1, y1, x2, y2, r):
    return [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
            x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]


def _win_handle(root):
    try:
        frame = root.wm_frame()
        if frame:
            return int(frame, 0)
    except Exception:
        pass
    return root.winfo_id()


def _process_alive(pid):
    """父进程还在吗? 用来防止播放器被强制结束后留下一个孤儿歌词窗, 或旧窗口接到重启后的新进程上。"""
    if os.name != 'nt' or not pid:
        return True
    try:
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = ctypes.c_void_p
        handle = k.OpenProcess(0x00100000 | 0x1000, False, int(pid))
        if not handle:
            return False
        try:
            k.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
            k.WaitForSingleObject.restype = wintypes.DWORD
            return k.WaitForSingleObject(handle, 0) == 0x102
        finally:
            k.CloseHandle.argtypes = [ctypes.c_void_p]
            k.CloseHandle(handle)
    except Exception:
        return True


def run_worker(port, parent_pid=0):
    """独立子进程入口: 原生置顶歌词窗。"""
    # 先声明 DPI, 再建 Tk; 否则高分屏上 Tk 位图会被 Windows 拉伸发糊。
    if os.name == 'nt':
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    import tkinter as tk
    import tkinter.font as tkfont
    from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageGrab, ImageTk

    def _rgb(value):
        value = value.lstrip('#')
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))

    def _mix(a, b, amount):
        return tuple(round(a[i] + (b[i] - a[i]) * amount) for i in range(3))

    class FrostLayer:
        """玻璃材质的表层光学。DWM 负责实时模糊，这里用逐像素透明窗口叠柔光与折射细边。

        主窗仍负责 Tk 画字和业务处理；这层接收鼠标动作并原样转交，不抢焦点，跟着歌词窗移动/隐藏。
        DWM 的染色是均匀的，而应用内的玻璃有方向性的白色罩光和上沿反光，所以拆成两层。
        """

        FINISH = {
            'blur': {'sheen': 50, 'low': 15, 'top': 10, 'top_fade': .34,
                     'rim_light': .66, 'rim_shade': .43, 'rim_width': 1.35,
                     'rim_color': 'white', 'rim_white': 0.0,
                     'glint': 88, 'glint_width': .27},
            'glass': {'sheen': 74, 'low': 26, 'top': 24, 'top_fade': .36,
                      'rim_light': .76, 'rim_shade': .50, 'rim_width': 1.5,
                      'rim_color': 'accent', 'rim_white': 0.24,
                      'glint': 164, 'glint_width': .32},
        }

        def __init__(self, owner_hwnd, input_sink=None, width=WIN_W, height=WIN_H):
            self.hwnd = None
            self.dc = None
            self.bitmap = None
            self.bits = None
            self.visible = False
            self.w, self.h = int(width), int(height)
            self.x = self.y = 0
            self._masks = {}
            self._cache = {}
            if os.name != 'nt' or not owner_hwnd:
                return
            from ctypes import wintypes
            u, g = ctypes.windll.user32, ctypes.windll.gdi32
            self._u, self._g = u, g

            class BLENDFUNCTION(ctypes.Structure):
                _fields_ = [('BlendOp', ctypes.c_ubyte), ('BlendFlags', ctypes.c_ubyte),
                            ('SourceConstantAlpha', ctypes.c_ubyte), ('AlphaFormat', ctypes.c_ubyte)]

            class BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG), ('biHeight', wintypes.LONG),
                            ('biPlanes', wintypes.WORD), ('biBitCount', wintypes.WORD),
                            ('biCompression', wintypes.DWORD), ('biSizeImage', wintypes.DWORD),
                            ('biXPelsPerMeter', wintypes.LONG), ('biYPelsPerMeter', wintypes.LONG),
                            ('biClrUsed', wintypes.DWORD), ('biClrImportant', wintypes.DWORD)]

            self._blend_type = BLENDFUNCTION
            self._header_type = BITMAPINFOHEADER
            u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
            u.CreateWindowExW.restype = wintypes.HWND
            u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            u.ShowWindow.restype = wintypes.BOOL
            u.DestroyWindow.argtypes = [wintypes.HWND]
            u.DestroyWindow.restype = wintypes.BOOL
            u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, wintypes.UINT]
            u.SetWindowPos.restype = wintypes.BOOL
            u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            u.ShowWindow.restype = wintypes.BOOL
            u.DestroyWindow.argtypes = [wintypes.HWND]
            u.DestroyWindow.restype = wintypes.BOOL
            u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, wintypes.UINT]
            u.SetWindowPos.restype = wintypes.BOOL
            u.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                              ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                              wintypes.DWORD, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
            u.UpdateLayeredWindow.restype = wintypes.BOOL
            g.CreateCompatibleDC.argtypes = [wintypes.HDC]
            g.CreateCompatibleDC.restype = wintypes.HDC
            g.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT,
                                           ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
            g.CreateDIBSection.restype = wintypes.HBITMAP
            g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
            g.SelectObject.restype = wintypes.HGDIOBJ
            g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
            g.DeleteDC.argtypes = [wintypes.HDC]

            # 工具浮窗样式的无边框分层表层 + 不抢焦点；鼠标在这里接收后交给主窗处理，归主窗所有并一起隐藏、关闭。
            ex = 0x00080000 | 0x00000080 | 0x08000000 | 0x00000008
            self.hwnd = u.CreateWindowExW(ex, 'STATIC', 'DongDong frost', 0x80000000 | 0x02000000,
                                          0, 0, self.w, self.h, owner_hwnd, None, None, None)
            if not self.hwnd:
                raise OSError('CreateWindowExW failed')
            # 表层只负责光效。它命中时把鼠标动作排队，由主窗的 Tk 定时器调用同一套悬停/按钮/拖动处理；
            # 不依赖系统把透明命中转给另一个顶层窗口，按钮和拖动时的指针捕获仍由这里持有。
            proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                           wintypes.WPARAM, wintypes.LPARAM)
            u.SetCapture.argtypes = [wintypes.HWND]
            u.SetCapture.restype = wintypes.HWND
            u.ReleaseCapture.restype = wintypes.BOOL

            def frost_proc(hwnd, msg, wparam, lparam):
                if msg == 0x0084:                       # WM_NCHITTEST
                    return 1                            # HTCLIENT: 表层接收，再交给主窗处理
                if msg in (0x0200, 0x0201, 0x0202):     # 移动 / 左键按下 / 左键抬起
                    x = ctypes.c_short(lparam & 0xffff).value
                    y = ctypes.c_short((lparam >> 16) & 0xffff).value
                    if msg == 0x0201:
                        u.SetCapture(hwnd)              # 拖出歌词范围、掠过桌面时也不丢动作
                    if input_sink is not None:
                        # lParam 是相对当时窗口的坐标；和窗口一起移动后，主窗稍后处理时要用屏幕坐标。
                        input_sink({0x0200: 'move', 0x0201: 'down', 0x0202: 'up'}[msg], self.x + x, self.y + y)
                    if msg == 0x0202:
                        u.ReleaseCapture()
                    return 0
                if msg == 0x0020:                       # WM_SETCURSOR: 保留主窗刚设好的手形/拖动光标
                    return 1
                return u.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._proc = proc_type(frost_proc)
            u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u.DefWindowProcW.restype = ctypes.c_ssize_t
            u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
            u.SetWindowLongPtrW.restype = ctypes.c_void_p
            self._old_proc = u.SetWindowLongPtrW(self.hwnd, -4, ctypes.cast(self._proc, ctypes.c_void_p))
            self.dc = g.CreateCompatibleDC(None)
            info = BITMAPINFOHEADER()
            info.biSize, info.biWidth, info.biHeight = ctypes.sizeof(info), self.w, -self.h
            info.biPlanes, info.biBitCount, info.biCompression = 1, 32, 0
            bits = ctypes.c_void_p()
            self.bitmap = g.CreateDIBSection(self.dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
            if not self.dc or not self.bitmap:
                raise OSError('CreateDIBSection failed')
            self.bits = bits
            self._old_bitmap = g.SelectObject(self.dc, self.bitmap)

        @staticmethod
        def _radial(w, h, at, rx, ry, power):
            out = bytearray(w * h)
            for y in range(h):
                ny = (y / (h - 1) - at[1]) / ry
                for x in range(w):
                    nx = (x / (w - 1) - at[0]) / rx
                    value = max(0.0, 1.0 - (nx * nx + ny * ny) ** .5)
                    out[y * w + x] = round((value ** power) * 255)
            return Image.frombytes('L', (w, h), bytes(out))

        @staticmethod
        def _directional(w, h, dx, dy, alpha):
            ln = (dx * dx + dy * dy) ** .5
            dx, dy = dx / ln, dy / ln
            cx, cy = (w - 1) / 2, (h - 1) / 2
            span = abs(dx) * (w - 1) + abs(dy) * (h - 1)
            out = bytearray(w * h)
            for y in range(h):
                base = ((0 - cx) * dx + (y - cy) * dy) / span + .5
                for x in range(w):
                    t = max(0.0, min(1.0, base + x * dx / span))
                    out[y * w + x] = max(0, min(255, round(alpha(t) * 255)))
            return Image.frombytes('L', (w, h), bytes(out))

        @staticmethod
        def _scaled(mask, alpha):
            return mask.point(lambda v: (v * int(alpha) + 127) // 255)

        def _white(self, mask, alpha):
            if alpha <= 0:
                return None
            layer = Image.new('RGBA', mask.size, (255, 255, 255, 0))
            layer.putalpha(self._scaled(mask, alpha))
            return layer

        def _colored(self, mask, color, alpha):
            layer = Image.new('RGBA', mask.size, tuple(color) + (0,))
            layer.putalpha(self._scaled(mask, alpha))
            return layer

        def _base_mask(self, name):
            if name in self._masks:
                return self._masks[name]
            if name == 'sheen':
                mask = self._radial(self.w, self.h, (.08, 0), .8, 1.08, 1.65)
            elif name == 'low':
                mask = self._radial(self.w, self.h, (.97, 1.04), .62, .82, 1.8)
            elif name == 'lower':
                mask = self._directional(self.w, self.h, .05, .98, lambda t: max(0.0, (t - .5) * 2))
            else:
                raise KeyError(name)
            self._masks[name] = mask
            return mask

        def _top_mask(self, fade):
            key = ('top', fade)
            if key not in self._masks:
                self._masks[key] = self._directional(self.w, self.h, .04, .99, lambda t: max(0.0, 1.0 - t / fade))
            return self._masks[key]

        def _outline(self, radius, width, inset):
            """一份完整、连续的闭合细边，与外层圆角共用圆心和内缩距离。"""
            key = ('outline', radius, width, inset)
            if key in self._masks:
                return self._masks[key]
            # 以 8 倍采样后取面积均值：没有振铃，圆弧每个像素保留平滑的覆盖率。
            s = 8
            hi = Image.new('L', (self.w * s, self.h * s), 0)
            inset_px = inset * s
            # width 从外边界向内生长；半径只做与外轮廓一致的内缩，不随线宽改变中心。
            r = max(1, round((radius - inset) * s))
            ImageDraw.Draw(hi).rounded_rectangle((inset_px, inset_px, self.w * s - 1 - inset_px, self.h * s - 1 - inset_px),
                                                 radius=r, outline=255, width=max(1, round(width * s)))
            mask = hi.resize((self.w, self.h), Image.Resampling.BOX)
            self._masks[key] = mask
            return mask

        def _glint_mask(self, amount, width_fraction):
            key = ('glint', amount, width_fraction)
            if key in self._masks:
                return self._masks[key]
            mask = Image.new('L', (self.w, self.h), 0)
            left = round(self.w * .055)
            right = left + round(self.w * width_fraction)
            for x in range(left, right):
                t = (x - left) / (right - left)
                mask.putpixel((x, 1), round(amount * math.sin(math.pi * t) ** 1.5))
            mask = mask.filter(ImageFilter.GaussianBlur(.35))
            self._masks[key] = mask
            return mask

        def _clip_mask(self):
            if 'clip' not in self._masks:
                s = 8
                hi = Image.new('L', (self.w * s, self.h * s), 0)
                ImageDraw.Draw(hi).rounded_rectangle((0, 0, self.w * s - 1, self.h * s - 1), radius=FROST_CORNER_RADIUS * s, fill=255)
                self._masks['clip'] = hi.resize((self.w, self.h), Image.Resampling.BOX)
            return self._masks['clip']

        def _art(self, style, theme_idx):
            from PIL import ImageChops
            key = (style, theme_idx)
            if key in self._cache:
                return self._cache[key]
            spec = self.FINISH[style]
            theme = THEMES[theme_idx]
            accent = _rgb(theme['accent'])
            img = Image.new('RGBA', (self.w, self.h), (0, 0, 0, 0))
            layers = [
                self._white(self._base_mask('sheen'), spec['sheen']),
                self._white(self._base_mask('low'), spec['low']),
                self._white(self._top_mask(spec['top_fade']), spec['top']),
            ]
            # 四边和四角共用同一圈描边，仅沿竖直方向平滑改变亮度。
            # 不再叠加多条略不同心的高光线：那会在转角形成亮斑、双边或粗细跳变。
            rim = self._outline(FROST_CORNER_RADIUS, spec['rim_width'], .8)
            light = self._directional(self.w, self.h, .015, .97,
                                      lambda t: spec['rim_light'] + (spec['rim_shade'] - spec['rim_light']) * t)
            rim = ImageChops.multiply(rim, light)
            rim_color = accent if spec['rim_color'] == 'accent' else (255, 255, 255)
            if spec['rim_white']:
                rim_color = _mix(rim_color, (255, 255, 255), spec['rim_white'])
            layers.append(self._colored(rim, rim_color, 255))
            layers.append(self._white(self._glint_mask(spec['glint'], spec['glint_width']), 255))
            for layer in layers:
                if layer is not None:
                    img = Image.alpha_composite(img, layer)
            # 外轮廓与主窗圆角一致，避免矩形高光越过圆角。
            img.putalpha(ImageChops.multiply(img.getchannel('A'), self._clip_mask()))
            red, green, blue, alpha = img.split()
            red = ImageChops.multiply(red, alpha)
            green = ImageChops.multiply(green, alpha)
            blue = ImageChops.multiply(blue, alpha)
            # ULW 要预乘 alpha 的 BGRA；透明区域 RGB 清零，拖动时不会出现杂边。
            data = Image.merge('RGBA', (blue, green, red, alpha)).tobytes()
            self._cache[key] = data
            return data

        def resize(self, width, height):
            """换一张同 DPI 的 DIB，清掉尺寸相关的光学缓存；窗口句柄、鼠标捕获与分层样式原样保留。"""
            width, height = int(width), int(height)
            if (width, height) == (self.w, self.h):
                return
            self.w, self.h = width, height
            self._masks.clear()
            self._cache.clear()
            if not self.hwnd:
                return
            if self.bitmap:
                self._g.SelectObject(self.dc, self._old_bitmap)
                self._g.DeleteObject(self.bitmap)
                self.bitmap = None
            info = self._header_type()
            info.biSize, info.biWidth, info.biHeight = ctypes.sizeof(info), self.w, -self.h
            info.biPlanes, info.biBitCount, info.biCompression = 1, 32, 0
            bits = ctypes.c_void_p()
            self.bitmap = self._g.CreateDIBSection(self.dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
            if not self.bitmap:
                raise OSError('CreateDIBSection resize failed')
            self.bits = bits
            self._old_bitmap = self._g.SelectObject(self.dc, self.bitmap)
            self._u.SetWindowPos(self.hwnd, None, self.x, self.y, self.w, self.h, 0x0004 | 0x0010)

        def show(self, style, theme_idx, opacity):
            if not self.hwnd:
                return
            if style not in ('blur', 'glass'):
                self.hide()
                return
            from ctypes import wintypes
            data = self._art(style, theme_idx)
            ctypes.memmove(self.bits, data, len(data))
            dst = wintypes.POINT(self.x, self.y)
            size = wintypes.SIZE(self.w, self.h)
            src = wintypes.POINT(0, 0)
            blend = self._blend_type(0, 0, 255, 1)
            if not self._u.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(dst), ctypes.byref(size),
                                               self.dc, ctypes.byref(src), 0, ctypes.byref(blend), 2):
                raise OSError('UpdateLayeredWindow failed')
            if not self.visible:
                self.visible = True
                self._u.ShowWindow(self.hwnd, 4)

        def hide(self):
            if self.hwnd and self.visible:
                self._u.ShowWindow(self.hwnd, 0)
                self.visible = False

        def move(self, x, y):
            x, y = int(x), int(y)
            if (x, y) == (self.x, self.y):
                return
            self.x, self.y = x, y
            if self.hwnd and self.visible:
                self._u.SetWindowPos(self.hwnd, None, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)

        def close(self):
            hwnd, self.hwnd = self.hwnd, None
            self.visible = False
            if hwnd:
                try:
                    if self._old_proc:
                        self._u.SetWindowLongPtrW(hwnd, -4, ctypes.c_void_p(self._old_proc))
                    self._u.DestroyWindow(hwnd)
                except Exception:
                    pass
            if self.dc:
                try:
                    if self.bitmap:
                        self._g.SelectObject(self.dc, self._old_bitmap)
                        self._g.DeleteObject(self.bitmap)
                    self._g.DeleteDC(self.dc)
                except Exception:
                    pass
            self.dc = self.bitmap = self.bits = None
            self._cache.clear()

    class BackdropLayer:
        """模糊 / 玻璃的实时底景：独立透明合成窗，用 Windows.UI.Composition 在任意圆角内取景。

        主窗和 FrostLayer 都是 Tk / 分层窗口，没有可用的合成表面；所以这里另建一个没有重定向位图的
        WS_EX_TOPMOST 宿主窗，放在主窗与光效表层之下。Haze 在该窗内以 HostBackdropBrush + 高斯模糊 +
        染色绘制圆角底，几何半径直接跟随 FROST_CORNER_RADIUS，不再受 DWM 固定 8px 的小圆角限制。
        """

        # 沿用原先 DWM 亚克力的染色浓度；模糊和玻璃的底景强度一致，玻璃的浓郁感来自染色和表层折光。
        OPTICS = {
            'blur': {'strength': 10.0, 'saturation': 1.45, 'tint': .285},
            'glass': {'strength': 10.0, 'saturation': 1.45, 'tint': .47},
        }
        HOST_CLASS = 'DongDongBackdropHost'

        def __init__(self, owner_hwnd, frost_hwnd, width, height, x, y):
            self.hwnd = None
            self._handle = None
            self._lib = None
            self._proc = None
            self._owner = owner_hwnd or 0
            self._frost = frost_hwnd or 0
            self.w, self.h, self.x, self.y = int(width), int(height), int(x), int(y)
            self.visible = False
            self._optics = None

        def _ensure_host(self):
            if self.hwnd or os.name != 'nt':
                return bool(self.hwnd)
            from ctypes import wintypes
            u, k = ctypes.windll.user32, ctypes.windll.kernel32
            k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            k.GetModuleHandleW.restype = ctypes.c_void_p
            u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u.DefWindowProcW.restype = ctypes.c_ssize_t
            u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u.PostMessageW.restype = wintypes.BOOL
            hinst = k.GetModuleHandleW(None)
            if self._proc is None:
                proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                               wintypes.WPARAM, wintypes.LPARAM)
                def host_proc(hwnd, msg, wparam, lparam):
                    if msg == 0x02E0 and self._handle:             # WM_DPICHANGED
                        u.PostMessageW(hwnd, 0x8001, 0, 0)         # 待 Haze 更新缩放后，按新 DPI 重算半径 DIP
                    elif msg == 0x8001 and self._handle and self._optics is not None:
                        try:
                            self._apply_optics()
                        except Exception:
                            pass
                    return u.DefWindowProcW(hwnd, msg, wparam, lparam)
                self._proc = proc_type(host_proc)
                class WNDCLASSW(ctypes.Structure):
                    _fields_ = [('style', wintypes.UINT), ('lpfnWndProc', proc_type),
                                ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
                                ('hInstance', ctypes.c_void_p), ('hIcon', ctypes.c_void_p),
                                ('hCursor', ctypes.c_void_p), ('hbrBackground', ctypes.c_void_p),
                                ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR)]
                u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
                u.RegisterClassW.restype = wintypes.ATOM
                cls = WNDCLASSW(0, self._proc, 0, 0, hinst, None, None, None, None, self.HOST_CLASS)
                if not u.RegisterClassW(ctypes.byref(cls)) and k.GetLastError() != 1410:
                    raise OSError('RegisterClassW backdrop host failed: %d' % k.GetLastError())
            u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
            u.CreateWindowExW.restype = wintypes.HWND
            # NOACTIVATE | NOREDIRECTIONBITMAP | TOPMOST | TOOLWINDOW。先隐藏，等实时底景接上后再露出。
            ex = 0x08000000 | 0x00200000 | 0x00000008 | 0x00000080
            self.hwnd = u.CreateWindowExW(ex, self.HOST_CLASS, 'DongDong rounded backdrop', 0x80000000,
                                          self.x, self.y, self.w, self.h, None, None, hinst, None)
            if not self.hwnd:
                raise OSError('CreateWindowExW backdrop host failed: %d' % k.GetLastError())
            return True

        def _ensure_library(self):
            if self._lib is not None:
                return
            from ctypes import wintypes
            bases = []
            if hasattr(sys, '_MEIPASS'):
                bases.append(sys._MEIPASS)
            bases.append(os.path.dirname(SCRIPT_PATH))
            path = next((os.path.join(base, 'vendor', 'haze', 'haze.dll') for base in bases
                         if os.path.isfile(os.path.join(base, 'vendor', 'haze', 'haze.dll'))), '')
            if not path:
                raise OSError('vendor/haze/haze.dll not found')
            # Windows.UI.Composition 的 DispatcherQueue 需要本 GUI 线程是 STA；Tk 自己不会初始化 COM。
            ctypes.windll.ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
            ctypes.windll.ole32.CoInitializeEx.restype = ctypes.c_long
            hr = ctypes.windll.ole32.CoInitializeEx(None, 2)
            if hr not in (0, 1):
                raise OSError('CoInitializeEx failed: 0x%08x' % (hr & 0xffffffff))
            lib = ctypes.CDLL(path)
            lib.haze_attach.argtypes = [ctypes.c_void_p, ctypes.c_float, ctypes.c_float, ctypes.c_float,
                                        ctypes.c_uint32, ctypes.c_float]
            lib.haze_attach.restype = ctypes.c_void_p
            lib.haze_set_style.argtypes = [ctypes.c_void_p, ctypes.c_float, ctypes.c_float, ctypes.c_float,
                                           ctypes.c_uint32, ctypes.c_float, ctypes.c_uint32]
            lib.haze_set_style.restype = None
            lib.haze_detach.argtypes = [ctypes.c_void_p]
            lib.haze_detach.restype = None
            self._lib = lib

        def _place(self, show):
            from ctypes import wintypes
            u = ctypes.windll.user32
            u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, wintypes.UINT]
            u.SetWindowPos.restype = wintypes.BOOL
            flags = 0x0010 | (0x0040 if show else 0)       # NOACTIVATE | SHOWWINDOW
            # 插在主窗后面（两者同为 TOPMOST）；FrostLayer 留在最上面负责罩光和鼠标输入。
            if not u.SetWindowPos(self.hwnd, self._owner, self.x, self.y, self.w, self.h, flags):
                raise OSError('SetWindowPos backdrop host failed')

        def _native_values(self):
            style, theme_idx, opacity = self._optics
            u = ctypes.windll.user32
            u.GetDpiForWindow.argtypes = [ctypes.c_void_p]
            u.GetDpiForWindow.restype = ctypes.c_uint
            dpi = int(u.GetDpiForWindow(self.hwnd)) or 96
            spec = self.OPTICS[style]
            r, g, b = FROST_TINTS[max(0, min(len(FROST_TINTS) - 1, int(theme_idx)))][style]
            rgb = (r << 16) | (g << 8) | b
            tint = max(0.0, min(1.0, spec['tint'] * opacity))
            # 库按 DIP 接收半径并按宿主 DPI 还原；传等效 DIP 才能得到和雾面一样的原生像素半径。
            radius = FROST_CORNER_RADIUS * 96.0 / float(dpi)
            return radius, spec['strength'], tint, rgb, spec['saturation']

        def _apply_optics(self):
            if self._handle and self._optics is not None:
                radius, strength, tint, rgb, saturation = self._native_values()
                self._lib.haze_set_style(self._handle, radius, strength, tint, rgb, saturation, 0)

        def show(self, style, theme_idx, opacity):
            """实时底景跟随样式、主题和不透明度；成功返回 True。"""
            if os.name != 'nt' or style not in self.OPTICS:
                self.hide()
                return False
            self._ensure_host()
            self._ensure_library()
            self._optics = (style, theme_idx, opacity)
            if not self._handle:
                radius, strength, tint, rgb, saturation = self._native_values()
                handle = self._lib.haze_attach(self.hwnd, radius, strength, tint, rgb, saturation)
                if not handle:
                    raise OSError('haze_attach failed')
                self._handle = handle
            else:
                self._apply_optics()
            self._place(True)
            self.visible = True
            return True

        def hide(self):
            # Haze 0.3.0 的 root.SetIsVisible(false) 再恢复 true 后不再出图；离开材质时整体拆掉原生的宿主，
            # 下次进入重新建窗并 attach（会重新建立 HostBackdropBrush 和合成图层），避免残留透明空窗。
            self.hide_and_destroy()

        def hide_and_destroy(self):
            self.visible = False
            handle, self._handle = self._handle, None
            if handle and self._lib is not None:
                self._lib.haze_detach(handle)
            hwnd, self.hwnd = self.hwnd, None
            if hwnd and os.name == 'nt':
                ctypes.windll.user32.DestroyWindow(hwnd)

        def move(self, x, y):
            x, y = int(x), int(y)
            if (x, y) == (self.x, self.y):
                return
            self.x, self.y = x, y
            if self.hwnd and self.visible:
                ctypes.windll.user32.SetWindowPos(self.hwnd, None, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)

        def resize(self, width, height):
            width, height = int(width), int(height)
            if (width, height) == (self.w, self.h):
                return
            self.w, self.h = width, height
            if self.hwnd:
                # Haze 在 WM_SIZE 中同步重排合成图层；隐藏时也同步尺寸，下次显示无需重建。
                ctypes.windll.user32.SetWindowPos(self.hwnd, None, self.x, self.y, width, height, 0x0004 | 0x0010)

        def close(self):
            self.hide_and_destroy()
            self._lib = None

    class QuickSettings:
        """歌词栏齿轮打开的小浮层。原生自绘，独立于浏览器；尺寸和主歌词窗分开。"""

        W, H, S = QUICK_W, QUICK_H, 2
        HINTS = {
            'reset': '恢复默认外观', 'close': '收起快捷设置',
            'style:solid': '雾面 · 柔和渐变，衬底最稳', 'style:clear': '透明 · 只留描边歌词和进度',
            'style:blur': '模糊 · 实时模糊窗后桌面', 'style:glass': '玻璃 · 浓郁染色与折光细边',
            'theme:0': '绯雾配色', 'theme:1': '冰蓝配色', 'theme:2': '琥珀配色', 'theme:3': '月白配色',
            'font_down': '调小歌词字号', 'font_up': '调大歌词字号',
            'size_down': '收紧歌词框体', 'size_up': '放大歌词框体 · 四角高光随形重绘',
            'opacity': '按住拖动，调整材质不透明度',
            'toggle:show_next': '显示 / 隐藏下一句歌词', 'toggle:show_progress': '显示 / 隐藏底部进度线',
            'toggle:shadow': '显示 / 隐藏歌词光晕与阴影',
        }

        def __init__(self, owner, x, y):
            self.owner = owner
            self.top = tk.Toplevel(owner.root)
            self.top.withdraw()
            self.top.overrideredirect(True)
            self.top.configure(bg=KEY_COLOR)
            self.top.attributes('-transparentcolor', KEY_COLOR)
            self.top.attributes('-topmost', True)
            self.top.geometry('%dx%d+%d+%d' % (self.W, self.H, int(x), int(y)))
            self.canvas = tk.Canvas(self.top, width=self.W, height=self.H, bg=KEY_COLOR,
                                    highlightthickness=0, borderwidth=0, bd=0)
            self.canvas.pack(fill='both', expand=True)
            self._fonts = {}
            self._backgrounds = {}
            self._thumbs = {}
            self._mask = None
            self._photo = None
            self._item = None
            self._rendered = None
            self.hover = ''
            self.dragging = None
            self._last_post = 0.0
            self._outside_down = False
            self._regions = [('reset', 386, 20, 32, 32), ('close', 426, 20, 32, 32)]
            for i, (key, _label) in enumerate(QUICK_STYLES):
                self._regions.append(('style:' + key, 22 + i * 111, 88, 103, 70))
            for i in range(len(THEMES)):
                self._regions.append(('theme:%d' % i, 22 + i * 46, 203, 38, 38))
            self._regions += [('font_down', 260, 203, 38, 38), ('font_up', 420, 203, 38, 38),
                              ('size_down', 260, 278, 38, 38), ('size_up', 420, 278, 38, 38),
                              ('opacity', 20, 361, 440, 36),
                              ('toggle:show_next', 22, 404, 140, 39),
                              ('toggle:show_progress', 170, 404, 140, 39),
                              ('toggle:shadow', 318, 404, 140, 39)]
            self.canvas.bind('<Motion>', self._motion)
            self.canvas.bind('<Leave>', self._leave)
            self.canvas.bind('<ButtonPress-1>', self._press)
            self.canvas.bind('<B1-Motion>', self._drag)
            self.canvas.bind('<ButtonRelease-1>', self._release)
            self.top.bind('<Escape>', lambda _e: self.owner._close_quick())
            self.top.protocol('WM_DELETE_WINDOW', self.owner._close_quick)
            self.render()
            self.top.deiconify()
            self.top.lift()
            try:
                self.top.focus_force()
            except Exception:
                pass

        def close(self):
            try:
                self.top.destroy()
            except Exception:
                pass

        def _font(self, px, bold=False):
            key = (float(px), bool(bold))
            if key not in self._fonts:
                folder = os.path.join(os.environ.get('WINDIR', 'C:\\Windows'), 'Fonts')
                path = os.path.join(folder, 'msyhbd.ttc' if bold else 'msyh.ttc')
                self._fonts[key] = ImageFont.truetype(path, max(8, int(round(px * self.S))))
            return self._fonts[key]

        def _background(self, idx):
            if idx in self._backgrounds:
                return self._backgrounds[idx]
            S, w, h = self.S, self.W * self.S, self.H * self.S
            theme = THEMES[idx]
            accent = _rgb(theme['accent'])
            top = _mix(_rgb(theme['bg1']), _rgb('#454769'), .24)
            bottom = _mix(_rgb(theme['bg2']), _rgb('#090b18'), .28)
            img = Image.new('RGB', (w, h), bottom)
            d = ImageDraw.Draw(img)
            for yy in range(h):
                t = yy / max(1, h - 1)
                d.line((0, yy, w, yy), fill=_mix(top, bottom, t))
            img = img.convert('RGBA')
            # 用两片低饱和柔光模拟磨砂玻璃的透光；真正背景仍留在歌词栏本体。
            for fx, fy, fw, fh, color, alpha, blur in (
                (.86, -.08, .58, .50, accent, 54, 48),
                (.00, .43, .42, .48, _mix(accent, _rgb('#655cf5'), .62), 26, 58),
            ):
                layer = Image.new('RGBA', (w, h), (0, 0, 0, 0))
                ImageDraw.Draw(layer).ellipse((int((fx - fw / 2) * w), int((fy - fh / 2) * h),
                                               int((fx + fw / 2) * w), int((fy + fh / 2) * h)),
                                              fill=color + (alpha,))
                img = Image.alpha_composite(img, layer.filter(ImageFilter.GaussianBlur(blur * S)))
            # 后续组件在半透明墨水上作画，因此先转成 RGB：Pillow 的 RGBA 画布不会替墨水的
            # alpha 做混合，直接在 RGBA 上叠色会把内部也变透明，边缘出现小孔。
            img = img.convert('RGB')
            edge = _mix(accent, (255, 255, 255), .45)
            ImageDraw.Draw(img, 'RGBA').rounded_rectangle((1, 1, w - 2, h - 2), radius=22 * S,
                                                          outline=edge + (140,), width=max(1, round(1.2 * S)))
            self._backgrounds[idx] = img
            return img

        def _thumbnail(self, style, idx):
            key = (style, idx)
            if key in self._thumbs:
                return self._thumbs[key]
            S = self.S
            w, h = 50 * S, 30 * S
            theme = THEMES[idx]
            accent = _rgb(theme['accent'])
            text_light = _mix(_rgb(theme['cur']), (255, 255, 255), .28)
            if style == 'solid':
                top, bottom = _mix(_rgb(theme['bg1']), accent, .22), _mix(_rgb(theme['bg2']), (5, 7, 16), .16)
            elif style == 'clear':
                top, bottom = (66, 132, 214), (194, 87, 184)
            elif style == 'blur':
                top, bottom = (63, 78, 121), (34, 39, 67)
            else:
                top, bottom = (102, 78, 252), (240, 87, 173)
            img = Image.new('RGBA', (w, h), (0, 0, 0, 255))
            d = ImageDraw.Draw(img)
            for yy in range(h):
                d.line((0, yy, w, yy), fill=_mix(top, bottom, yy / max(1, h - 1)) + (255,))
            bubbles = Image.new('RGBA', (w, h), (0, 0, 0, 0))
            bd = ImageDraw.Draw(bubbles)
            if style == 'solid':
                bd.ellipse((int(31 * S), int(3 * S), int(47 * S), int(19 * S)), fill=accent + (42,))
            elif style in ('clear', 'glass'):
                # 清透底和折射玻璃上的彩色光球，与播放器里的材质图标相呼应。
                bubbles2 = [
                    (7, 7, 24, 24, (105, 222, 255), 220),
                    (19, 15, 38, 34, (255, 186, 99), 228),
                    (29, -4, 51, 18, (255, 129, 207), 218 if style == 'clear' else 175),
                ]
                for x1, y1, x2, y2, col, al in bubbles2:
                    bd.ellipse((int(x1 * S), int(y1 * S), int(x2 * S), int(y2 * S)), fill=col + (al,))
                if style == 'glass':
                    bd.rounded_rectangle((int(1.5 * S), int(1.5 * S), int(48.5 * S), int(28.5 * S)),
                                         radius=int(8.2 * S), outline=(255, 255, 255, 80), width=S)
            elif style == 'blur':
                for x1, y1, x2, y2, col in ((-4, 1, 24, 29, (93, 174, 255)), (13, 7, 36, 30, (255, 168, 108)),
                                              (29, -2, 52, 21, (255, 122, 197))):
                    bd.ellipse((int(x1 * S), int(y1 * S), int(x2 * S), int(y2 * S)), fill=col + (210,))
                bubbles = bubbles.filter(ImageFilter.GaussianBlur(2.7 * S))
            img = Image.alpha_composite(img, bubbles).convert('RGB')
            mask = Image.new('L', (w, h), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=9 * S, fill=255)
            d = ImageDraw.Draw(img, 'RGBA')
            first = text_light if style != 'clear' else (255, 255, 255)
            second = _mix(accent, (255, 255, 255), .42) if style in ('solid', 'blur') else _mix(accent, (255, 255, 255), .18)
            d.rounded_rectangle((int(12.5 * S), int(10.2 * S), int(35.5 * S), int(13.1 * S)),
                                radius=int(1.5 * S), fill=first + (248,))
            d.rounded_rectangle((int(20.0 * S), int(17.6 * S), int(39.0 * S), int(20.3 * S)),
                                radius=int(1.4 * S), fill=second + (222,))
            d.rounded_rectangle((1, 1, w - 2, h - 2), radius=9 * S, outline=(255, 255, 255, 58), width=max(1, S))
            img = img.convert('RGBA')
            img.putalpha(mask)
            self._thumbs[key] = img
            return img

        def render(self):
            cfg = self.owner.cfg
            idx = max(0, min(len(THEMES) - 1, int(cfg.get('theme') or 0)))
            theme = THEMES[idx]
            accent = _rgb(theme['accent'])
            light = _mix(accent, (255, 255, 255), .58)
            S = self.S
            img = self._background(idx).copy()
            d = ImageDraw.Draw(img, 'RGBA')
            sc = lambda value: int(round(value * S))
            rr = lambda x, y, w, h, r, **kw: d.rounded_rectangle(
                (sc(x), sc(y), sc(x + w), sc(y + h)), radius=sc(r), **kw)
            text = lambda x, y, value, px, bold, color, anchor='lm': d.text(
                (sc(x), sc(y)), value, font=self._font(px, bold), fill=color, anchor=anchor)
            white = (255, 255, 255)

            # 顶栏：标题和两个小图标按钮。
            d.ellipse((sc(22), sc(29), sc(32), sc(39)), fill=accent + (62,))
            d.ellipse((sc(24.3), sc(31.3), sc(29.7), sc(36.7)), fill=light + (255,))
            text(40, 34, '桌面歌词 · 快捷设置', 16, True, white + (248,))
            for rid, rx, ry in (('reset', 386, 20), ('close', 426, 20)):
                hot = self.hover == rid
                rr(rx, ry, 32, 32, 10, fill=(accent + (42,)) if hot else (255, 255, 255, 16),
                   outline=(accent + (190,)) if hot else (255, 255, 255, 34), width=max(1, sc(1)))
                cx, cy = rx + 16, ry + 16
                col = light + (255,) if hot else (244, 242, 252, 235)
                if rid == 'close':
                    for sx in (-1, 1):
                        d.line((sc(cx - 5), sc(cy - 5 * sx), sc(cx + 5), sc(cy + 5 * sx)), fill=col, width=sc(1.8))
                        for px, py in ((cx - 5, cy - 5 * sx), (cx + 5, cy + 5 * sx)):
                            d.ellipse((sc(px - .9), sc(py - .9), sc(px + .9), sc(py + .9)), fill=col)
                else:
                    r = 6.3
                    d.arc((sc(cx - r), sc(cy - r), sc(cx + r), sc(cy + r)), start=-30, end=235,
                          fill=col, width=sc(1.75))
                    # 顶部小三角与圆弧组成逆时针回转箭头。
                    d.polygon([(sc(cx + .3), sc(cy - 8.9)), (sc(cx + 4.6), sc(cy - 6.9)),
                               (sc(cx + .5), sc(cy - 3.3))], fill=col)

            # 材质：四个大图标缩略卡，说明留在底部动态提示里。
            style_now = cfg.get('style', 'solid')
            names = dict(QUICK_STYLES)
            text(22, 72, '材质', 12.5, True, (238, 234, 248, 230))
            text(458, 72, names.get(style_now, '雾面'), 11.5, False, light + (235,), 'rm')
            for i, (key, label) in enumerate(QUICK_STYLES):
                tx = 22 + i * 111
                rid = 'style:' + key
                on, hot = key == style_now, self.hover == rid
                rr(tx, 88, 103, 70, 14, fill=(accent + ((64 if hot else 48),)) if on else
                   ((255, 255, 255, 28) if hot else (255, 255, 255, 15)),
                   outline=(light + (255,)) if on else ((255, 255, 255, 76) if hot else (255, 255, 255, 32)),
                   width=max(1, sc(1.5 if on else 1)))
                thumb = self._thumbnail(key, idx)
                img.paste(thumb.convert('RGB'), (sc(tx + 26.5), sc(97)), thumb.getchannel('A'))
                text(tx + 51.5, 143.5, label, 11.5, True, white + ((252 if on else 228),), 'mm')
                cx, cy = tx + 91, 99
                if on:
                    d.ellipse((sc(cx - 3.8), sc(cy - 3.8), sc(cx + 3.8), sc(cy + 3.8)), fill=(255, 255, 255, 242))
                    d.ellipse((sc(cx - 1.65), sc(cy - 1.65), sc(cx + 1.65), sc(cy + 1.65)), fill=accent + (255,))
                else:
                    d.ellipse((sc(cx - 3.4), sc(cy - 3.4), sc(cx + 3.4), sc(cy + 3.4)),
                              outline=(255, 255, 255, 82), width=max(1, sc(1)))

            # 配色：色球图标；当前名字放在区块标题旁。
            text(22, 183, '配色', 12.5, True, (238, 234, 248, 230))
            text(58, 183.5, theme['name'], 11.5, False, light + (228,))
            for i, cols in enumerate(QUICK_SWATCHES):
                tx, ty = 22 + i * 46, 203
                rid = 'theme:%d' % i
                on, hot = idx == i, self.hover == rid
                d.ellipse((sc(tx), sc(ty), sc(tx + 38), sc(ty + 38)),
                          fill=(accent + ((52 if hot else 40),)) if on else ((255, 255, 255, 26) if hot else (255, 255, 255, 13)),
                          outline=(light + (255,)) if on else ((255, 255, 255, 82) if hot else (255, 255, 255, 31)),
                          width=max(1, sc(1.9 if on else 1)))
                cx, cy = tx + 19, ty + 19
                primary, secondary, pale = (_rgb(c) for c in cols)
                # 一主两辅的三颗独立色球，比同尺寸重叠的圆更容易一眼辨出是配色。
                rim = (18, 14, 34, 185)
                d.ellipse((sc(cx - 12.7), sc(cy - 1.8), sc(cx - 3.9), sc(cy + 7.0)),
                          fill=secondary + (255,), outline=rim, width=sc(.85))
                d.ellipse((sc(cx + 4.3), sc(cy - 1.9), sc(cx + 12.5), sc(cy + 6.3)),
                          fill=pale + (255,), outline=rim, width=sc(.85))
                d.ellipse((sc(cx - 6.45), sc(cy - 8.95), sc(cx + 6.45), sc(cy + 3.95)),
                          fill=primary + (255,), outline=rim, width=sc(.9))
                d.ellipse((sc(cx - 3.55), sc(cy - 6.75), sc(cx - 1.05), sc(cy - 4.25)),
                          fill=_mix(primary, white, .62) + (168,))

            # 字号：减号、实时数值、加号。
            font_val = int(cfg.get('font') or 34)
            text(260, 183, '字号', 12.5, True, (238, 234, 248, 230))
            for rid, bx, cy, enabled, plus in (('font_down', 260, 222, font_val > 22, False),
                                                ('font_up', 420, 222, font_val < 48, True)):
                hot = self.hover == rid and enabled
                d.ellipse((sc(bx), sc(cy - 19), sc(bx + 38), sc(cy + 19)),
                          fill=(accent + ((52 if hot else 38),)) if hot else (255, 255, 255, 20 if enabled else 9),
                          outline=(light + (240,)) if hot else (255, 255, 255, 55 if enabled else 24), width=max(1, sc(1)))
                cx = bx + 19
                col = (light + (255,)) if hot else ((white + (232,)) if enabled else (white + (72,)))
                d.line((sc(cx - 5.3), sc(cy), sc(cx + 5.3), sc(cy)), fill=col, width=sc(1.8))
                for ex in (cx - 5.3, cx + 5.3):
                    d.ellipse((sc(ex - .9), sc(cy - .9), sc(ex + .9), sc(cy + .9)), fill=col)
                if plus:
                    d.line((sc(cx), sc(cy - 5.3), sc(cx), sc(cy + 5.3)), fill=col, width=sc(1.8))
                    for ey in (cy - 5.3, cy + 5.3):
                        d.ellipse((sc(cx - .9), sc(ey - .9), sc(cx + .9), sc(ey + .9)), fill=col)
            nf, uf = self._font(20.5, True), self._font(10.5, False)
            numeric, unit = str(font_val), 'px'
            tw, uw, gap = d.textlength(numeric, font=nf), d.textlength(unit, font=uf), sc(3.2)
            vx = sc(360) - (tw + gap + uw) / 2
            d.text((vx, sc(224)), numeric, font=nf, fill=white + (250,), anchor='lm')
            d.text((vx + tw + gap, sc(226)), unit, font=uf, fill=light + (225,), anchor='lm')

            # 框体：一次同步收放宽、高，网页里还能分别精调。
            box_w = max(BOX_MIN_W, min(BOX_MAX_W, int(cfg.get('width') or WIN_W)))
            box_h = max(BOX_MIN_H, min(BOX_MAX_H, int(cfg.get('height') or WIN_H)))
            text(22, 264, '框体大小', 12.5, True, (238, 234, 248, 230))
            for rid, bx, cy, enabled, plus in (
                    ('size_down', 260, 297, box_w > BOX_MIN_W or box_h > BOX_MIN_H, False),
                    ('size_up', 420, 297, box_w < BOX_MAX_W or box_h < BOX_MAX_H, True)):
                hot = self.hover == rid and enabled
                d.ellipse((sc(bx), sc(cy - 19), sc(bx + 38), sc(cy + 19)),
                          fill=(accent + ((52 if hot else 38),)) if hot else (255, 255, 255, 20 if enabled else 9),
                          outline=(light + (240,)) if hot else (255, 255, 255, 55 if enabled else 24), width=max(1, sc(1)))
                cx = bx + 19
                col = (light + (255,)) if hot else ((white + (232,)) if enabled else (white + (72,)))
                d.line((sc(cx - 5.3), sc(cy), sc(cx + 5.3), sc(cy)), fill=col, width=sc(1.8))
                for ex in (cx - 5.3, cx + 5.3):
                    d.ellipse((sc(ex - .9), sc(cy - .9), sc(ex + .9), sc(cy + .9)), fill=col)
                if plus:
                    d.line((sc(cx), sc(cy - 5.3), sc(cx), sc(cy + 5.3)), fill=col, width=sc(1.8))
                    for ey in (cy - 5.3, cy + 5.3):
                        d.ellipse((sc(cx - .9), sc(ey - .9), sc(cx + .9), sc(ey + .9)), fill=col)
            sf = self._font(17.5, True)
            size_text = '%d × %d' % (box_w, box_h)
            d.text((sc(360) - d.textlength(size_text, font=sf) / 2, sc(299)), size_text, font=sf,
                   fill=white + (250,), anchor='lm')

            # 不透明度：可直接点击或按住拖动。
            opacity = max(40, min(100, int(cfg.get('opacity') or 100)))
            text(22, 348, '不透明度', 12.5, True, (238, 234, 248, 230))
            text(458, 348, '%d%%' % opacity, 12, True, light + (255,), 'rm')
            x0, x1, cy = 31.0, 449.0, 379.0
            kx = x0 + (opacity - 40) / 60.0 * (x1 - x0)
            d.rounded_rectangle((sc(x0), sc(cy - 2.4), sc(x1), sc(cy + 2.4)), radius=sc(2.4), fill=(255, 255, 255, 30))
            if kx > x0 + .2:
                d.rounded_rectangle((sc(x0), sc(cy - 2.4), sc(kx), sc(cy + 2.4)), radius=sc(2.4), fill=accent + (244,))
            hot = self.hover == 'opacity'
            d.ellipse((sc(kx - 12), sc(cy - 12), sc(kx + 12), sc(cy + 12)), fill=accent + ((56 if hot or self.dragging else 34),))
            d.ellipse((sc(kx - 8.6), sc(cy - 7.3), sc(kx + 8.6), sc(cy + 9.9)), fill=(1, 3, 10, 48))
            d.ellipse((sc(kx - 8.2), sc(cy - 8.2), sc(kx + 8.2), sc(cy + 8.2)), fill=(255, 255, 255, 250),
                      outline=light + (245,), width=max(1, sc(1.2)))

            # 三个常用开关，整块都可以点。
            for i, (key, label) in enumerate((('show_next', '下一句'), ('show_progress', '进度条'), ('shadow', '歌词阴影'))):
                tx = 22 + i * 148
                rid = 'toggle:' + key
                on, hot = bool(cfg.get(key, True)), self.hover == rid
                rr(tx, 404, 140, 39, 12.5,
                   fill=(accent + ((46 if hot else 32),)) if on else (white + ((25 if hot else 14),)),
                   outline=(accent + ((158 if on else 78),)) if on else (white + ((64 if hot else 30),)),
                   width=max(1, sc(1)))
                text(tx + 13, 422.8, label, 12.5, True, white + ((244 if on else 218),))
                sx, sy, sw, sh = tx + 99, 414.5, 30, 18
                rr(sx, sy, sw, sh, 9, fill=(accent + (246,)) if on else (255, 255, 255, 38),
                   outline=(light + (135,)) if on else (255, 255, 255, 48), width=max(1, sc(1)))
                kx2 = sx + (20.3 if on else 9.7)
                knob_on = (24, 31, 48, 235) if (accent[0] * .299 + accent[1] * .587 + accent[2] * .114) > 190 else (white + (248,))
                d.ellipse((sc(kx2 - 6.4), sc(sy + 9 - 6.4), sc(kx2 + 6.4), sc(sy + 9 + 6.4)),
                          fill=knob_on if on else (238, 234, 248, 225))

            # 底栏同时充当图标的悬停提示，不再让每个按钮都背一行文字。
            hint = self.HINTS.get(self.hover, '更改即时生效并自动保存')
            d.ellipse((sc(25.2), sc(460.1), sc(29.4), sc(464.3)), fill=(light + (230,)) if self.hover else accent + (190,))
            text(35, 462, hint, 11, False, (light + (238,)) if self.hover else (220, 217, 235, 190))

            small = img.resize((self.W, self.H), Image.Resampling.LANCZOS)
            if self._mask is None:
                hi_mask = Image.new('L', (self.W * S, self.H * S), 0)
                ImageDraw.Draw(hi_mask).rounded_rectangle((0, 0, self.W * S - 1, self.H * S - 1),
                                                         radius=22 * S, fill=255)
                self._mask = hi_mask.resize((self.W, self.H), Image.Resampling.LANCZOS)
            rgb = Image.new('RGB', (self.W, self.H), _rgb(KEY_COLOR))
            rgb.paste(small, (0, 0), self._mask)
            self._photo = ImageTk.PhotoImage(rgb, master=self.top)
            if self._item is None:
                self._item = self.canvas.create_image(0, 0, anchor='nw', image=self._photo, tags=('quick',))
            else:
                self.canvas.itemconfigure(self._item, image=self._photo)
            self._rendered = (idx, cfg.get('style'), cfg.get('font'), cfg.get('opacity'),
                              cfg.get('width'), cfg.get('height'), cfg.get('show_next'), cfg.get('show_progress'),
                              cfg.get('shadow'), self.hover, self.dragging)

        def refresh(self):
            cfg = self.owner.cfg
            state = (max(0, min(len(THEMES) - 1, int(cfg.get('theme') or 0))), cfg.get('style'), cfg.get('font'),
                     cfg.get('opacity'), cfg.get('width'), cfg.get('height'),
                     bool(cfg.get('show_next', True)), bool(cfg.get('show_progress', True)),
                     bool(cfg.get('shadow', True)), self.hover, self.dragging)
            if state != self._rendered:
                self.render()

        def _hit(self, x, y):
            for rid, rx, ry, rw, rh in self._regions:
                if rx <= x <= rx + rw and ry <= y <= ry + rh:
                    return rid
            return ''

        def _motion(self, event):
            if self.dragging == 'opacity':
                self._drag(event)
                return
            rid = self._hit(event.x, event.y)
            if rid != self.hover:
                self.hover = rid
                self.render()
            self.canvas.config(cursor='hand2' if rid else 'arrow')

        def _leave(self, _event):
            if self.dragging:
                return
            if self.hover:
                self.hover = ''
                self.render()
            self.canvas.config(cursor='arrow')

        def _press(self, event):
            rid = self._hit(event.x, event.y)
            if not rid:
                return
            self.hover = rid
            if rid == 'opacity':
                self.dragging = 'opacity'
                self._last_post = 0.0
                self._drag(event)
                return
            self._activate(rid)

        def _drag(self, event):
            if self.dragging != 'opacity':
                return
            x = max(31.0, min(449.0, float(event.x)))
            val = max(40, min(100, int(round(40 + (x - 31.0) / 418.0 * 60))))
            if val == self.owner.cfg.get('opacity'):
                self.render()
                return
            now = time.time()
            if now - self._last_post >= 0.06:
                self._last_post = now
                self.owner._quick_update({'opacity': val})
            else:
                self.owner._quick_preview({'opacity': val})

        def _release(self, event):
            if self.dragging != 'opacity':
                return
            self.dragging = None
            self.owner._quick_update({'opacity': max(40, min(100, int(self.owner.cfg.get('opacity') or 100)))})
            rid = self._hit(event.x, event.y)
            self.hover = rid
            self.canvas.config(cursor='hand2' if rid else 'arrow')
            self.render()

        def _activate(self, rid):
            cfg = self.owner.cfg
            if rid == 'close':
                self.owner._close_quick()
            elif rid == 'reset':
                self.owner._quick_update({'font': 34, 'theme': 0, 'style': 'solid', 'opacity': 100,
                                          'width': WIN_W, 'height': WIN_H,
                                          'show_next': True, 'show_progress': True, 'shadow': True})
            elif rid.startswith('style:'):
                self.owner._quick_update({'style': rid.split(':', 1)[1]})
            elif rid.startswith('theme:'):
                self.owner._quick_update({'theme': int(rid.split(':', 1)[1])})
            elif rid in ('font_down', 'font_up'):
                value = max(22, min(48, int(cfg.get('font') or 34) + (2 if rid == 'font_up' else -2)))
                if value != cfg.get('font'):
                    self.owner._quick_update({'font': value})
            elif rid in ('size_down', 'size_up'):
                step = 1 if rid == 'size_up' else -1
                width = max(BOX_MIN_W, min(BOX_MAX_W, int(cfg.get('width') or WIN_W) + step * 70))
                height = max(BOX_MIN_H, min(BOX_MAX_H, int(cfg.get('height') or WIN_H) + step * 14))
                if (width, height) != (cfg.get('width'), cfg.get('height')):
                    self.owner._quick_update({'width': width, 'height': height})
            elif rid.startswith('toggle:'):
                key = rid.split(':', 1)[1]
                self.owner._quick_update({key: not bool(cfg.get(key, True))})

        def poll_outside(self):
            """点浮层和歌词栏以外的地方时收起。只读全局鼠标键状态，不安装钩子。"""
            try:
                down = bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
            except Exception:
                return
            if self.dragging:
                self._outside_down = down
                return
            if down and not self._outside_down:
                px, py = self.top.winfo_pointerxy()
                tx, ty = self.top.winfo_rootx(), self.top.winfo_rooty()
                in_quick = tx <= px < tx + self.W and ty <= py < ty + self.H
                sx, sy = self.owner.root.winfo_rootx(), self.owner.root.winfo_rooty()
                in_bar = sx <= px < sx + self.owner.w and sy <= py < sy + self.owner.h
                if not in_quick and not in_bar:
                    self.owner._close_quick()
                    return
            self._outside_down = down

    class Overlay:
        def __init__(self):
            self.cfg = _load_worker_config()
            self.w = int(self.cfg['width'])
            self.h = int(self.cfg['height'])
            self.parent_pid = int(parent_pid or 0)
            self.root = tk.Tk()
            self.root.title(WINDOW_TITLE)
            self.root.overrideredirect(True)
            self.root.configure(bg=KEY_COLOR)
            self.root.attributes('-transparentcolor', KEY_COLOR)
            self.root.attributes('-alpha', 0.955)
            self.root.attributes('-topmost', True)
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            x, y = self.cfg.get('x'), self.cfg.get('y')
            if x is None or y is None:
                x, y = max(0, (sw - self.w) // 2), max(40, sh - self.h - 118)
            x = max(0, min(max(0, sw - self.w), int(x)))
            y = max(0, min(max(0, sh - self.h), int(y)))
            self.cfg['x'], self.cfg['y'] = x, y
            self.root.geometry('%dx%d+%d+%d' % (self.w, self.h, x, y))
            self.canvas = tk.Canvas(self.root, width=self.w, height=self.h, bg=KEY_COLOR,
                                    highlightthickness=0, borderwidth=0, bd=0)
            self.canvas.pack(fill='both', expand=True)
            self.fonts = {}
            self.bg_photos = {}
            self.hwnd = None
            self.glass = None
            self.backdrop = None
            self._glass_input = []
            self._input_after = 0
            self.clickthrough = False
            self.hover = False
            self.hover_btn = ''
            self.drag = None
            self.pressed_btn = ''
            self.closing = False
            self.quick = None
            self._toolbar_photos = {}
            self.after_id = None
            self.errors = 0
            self.last_sig = None
            self.state = None
            # 自动墨色是显示结果，不写进用户配置；每句分别根据自己身后的实际底色选浅墨/深墨。
            self._ink_modes = {}
            self._ink_dirty = True
            self._ink_last_at = 0.0
            self._ink_failed_at = 0.0
            self.derived = {'title': '', 'current': '', 'next': '', 'playing': False, 'stamp': 0.0,
                            'dur': 0.0, 'frac': 0.0, 'notice': False}
            self.notice = ''
            self.notice_until = 0.0
            self.lock_pending = False
            self.bar_fill = None
            self.root.update_idletasks()
            self.hwnd = _win_handle(self.root)
            self._base_styles()
            try:
                self.glass = FrostLayer(self.hwnd, lambda kind, x, y: self._glass_input.append((kind, x, y)), self.w, self.h)
                rect = (ctypes.c_int * 4)()
                if ctypes.windll.user32.GetWindowRect(self.hwnd, ctypes.byref(rect)):
                    self.glass.move(rect[0], rect[1])
                self._input_after = self.root.after(16, self._drain_glass_input)
            except Exception as err:
                self.glass = None
                self._glass_input = []
                print('frost layer failed:', repr(err), flush=True)
            try:
                rect = (ctypes.c_int * 4)()
                if ctypes.windll.user32.GetWindowRect(self.hwnd, ctypes.byref(rect)):
                    bx, by = int(rect[0]), int(rect[1])
                else:
                    bx, by = int(self.cfg['x']), int(self.cfg['y'])
                self.backdrop = BackdropLayer(self.hwnd, self.glass.hwnd if self.glass is not None else None,
                                              self.w, self.h, bx, by)
            except Exception as err:
                self.backdrop = None
                print('rounded backdrop init failed:', repr(err), flush=True)
            self._apply_appearance()
            if self.cfg.get('locked'):
                self._apply_clickthrough(True)
                self.root.after(50, lambda: self._apply_clickthrough(True))
            self.canvas.bind('<ButtonPress-1>', self._press)
            self.canvas.bind('<B1-Motion>', self._drag)
            self.canvas.bind('<ButtonRelease-1>', self._release)
            self.canvas.bind('<Motion>', self._motion)
            self.canvas.bind('<Leave>', self._leave)
            self.root.protocol('WM_DELETE_WINDOW', self._finish)
            self._draw()
            print('desktop lyrics worker pid=%s hwnd=%s screen=%sx%s' % (os.getpid(), self.hwnd, sw, sh), flush=True)

        # ---- Win32: 置顶工具窗 / 鼠标穿透 ----
        def _base_styles(self):
            if os.name != 'nt' or not self.hwnd:
                return
            try:
                from ctypes import wintypes
                u = ctypes.windll.user32
                u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
                u.GetWindowLongW.restype = ctypes.c_long
                u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
                u.SetWindowLongW.restype = ctypes.c_long
                ex = u.GetWindowLongW(self.hwnd, -20)
                ex = (ex | 0x00000080 | 0x00080000) & ~0x00040000      # TOOLWINDOW | LAYERED, 去掉 APPWINDOW
                u.SetWindowLongW(self.hwnd, -20, ex)
            except Exception as err:
                print('win styles failed:', repr(err), flush=True)

        def _apply_appearance(self):
            """雾面自绘；透明留空；模糊/玻璃用同半径的原生圆角实时底景 + FrostLayer 罩光。"""
            style = self.cfg.get('style', 'solid')
            opacity = max(.4, min(1.0, float(self.cfg.get('opacity', 100)) / 100.0))
            theme_idx = max(0, min(len(THEMES) - 1, int(self.cfg.get('theme') or 0)))
            self._ink_dirty = True
            try:
                # 文字主窗保持不透明；模糊/玻璃的通透度写进底景染色，文字不跟着变淡。雾面/透明按整窗 alpha 淡化。
                self.root.attributes('-alpha', opacity if style not in ('blur', 'glass') else 1.0)
            except Exception:
                pass
            rounded = False
            if self.backdrop is not None:
                if style in ('blur', 'glass'):
                    try:
                        rounded = bool(self.backdrop.show(style, theme_idx, opacity))
                    except Exception as err:
                        print('rounded backdrop failed:', repr(err), flush=True)
                        try:
                            self.backdrop.hide()
                        except Exception:
                            pass
                else:
                    try:
                        self.backdrop.hide()
                    except Exception as err:
                        print('rounded backdrop hide failed:', repr(err), flush=True)
            if os.name == 'nt' and self.hwnd:
                try:
                    from ctypes import wintypes
                    u = ctypes.windll.user32
                    state, flags, tint = 0, 0, 0
                    if style in ('blur', 'glass') and not rounded:
                        # 仅在不支持合成底景的旧系统回退到 DWM 亚克力；此时受系统固定小圆角限制。
                        r, gg, b = FROST_TINTS[theme_idx][style]
                        state, flags = 4, 0
                        strength = .285 if style == 'blur' else .47
                        alpha = max(1, min(255, int(round(255 * strength * opacity))))
                        tint = (alpha << 24) | (b << 16) | (gg << 8) | r
                    class ACCENT_POLICY(ctypes.Structure):
                        _fields_ = [('AccentState', ctypes.c_int), ('AccentFlags', ctypes.c_int),
                                    ('GradientColor', ctypes.c_uint), ('AnimationId', ctypes.c_int)]
                    accent = ACCENT_POLICY(state, flags, tint, 0)
                    class WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
                        _fields_ = [('Attribute', ctypes.c_int), ('Data', ctypes.c_void_p), ('SizeOfData', ctypes.c_size_t)]
                    data = WINDOWCOMPOSITIONATTRIBDATA(19, ctypes.cast(ctypes.byref(accent), ctypes.c_void_p), ctypes.sizeof(accent))
                    fn = u.SetWindowCompositionAttribute
                    fn.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWCOMPOSITIONATTRIBDATA)]
                    fn.restype = wintypes.BOOL
                    fn(self.hwnd, ctypes.byref(data))
                    # 模糊/玻璃的底景已在自己的宿主窗内裁切；文字窗不再叠 DWM 亚克力或系统小圆角。
                    dwm = ctypes.windll.dwmapi
                    dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
                    dwm.DwmSetWindowAttribute.restype = ctypes.c_long
                    corner = ctypes.c_int(2 if style in ('blur', 'glass') and not rounded else 0)
                    dwm.DwmSetWindowAttribute(self.hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
                    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                               ctypes.c_int, ctypes.c_int, ctypes.c_uint]
                    u.SetWindowPos(self.hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0020 | 0x0010)
                except Exception as err:
                    print('appearance failed:', repr(err), flush=True)
            try:
                if self.glass is not None:
                    self.glass.show(style, theme_idx, opacity)
            except Exception as err:
                print('frost layer failed:', repr(err), flush=True)

        def _apply_clickthrough(self, locked):
            self.clickthrough = bool(locked)
            if os.name != 'nt' or not self.hwnd:
                return
            try:
                from ctypes import wintypes
                u = ctypes.windll.user32
                u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
                u.GetWindowLongW.restype = ctypes.c_long
                u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
                u.SetWindowLongW.restype = ctypes.c_long
                u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_uint]
                ex = u.GetWindowLongW(self.hwnd, -20) | 0x00080000
                if locked:
                    ex |= 0x00000020 | 0x08000000                      # TRANSPARENT | NOACTIVATE
                else:
                    ex &= ~(0x00000020 | 0x08000000)
                u.SetWindowLongW(self.hwnd, -20, ex)
                flags = 0x0002 | 0x0001 | 0x0020                      # NOMOVE | NOSIZE | FRAMECHANGED
                if locked:
                    flags |= 0x0010                                  # NOACTIVATE
                u.SetWindowPos(self.hwnd, wintypes.HWND(-1), 0, 0, 0, 0, flags)
                if locked:
                    self.hover = False
                    self.hover_btn = ''
                    self.drag = None
                    self.root.config(cursor='arrow')
                    self._draw()
                else:
                    try:
                        self.root.attributes('-topmost', True)
                    except Exception:
                        pass
            except Exception as err:
                print('clickthrough failed:', repr(err), flush=True)

        # ---- 读取主进程状态 ----
        def _api(self, path, payload=None, timeout=0.65):
            url = 'http://127.0.0.1:%d%s' % (int(port), path)
            data = None
            headers = {}
            if payload is not None:
                data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                headers['Content-Type'] = 'application/json'
            req = urllib.request.Request(url, data=data, headers=headers, method='POST' if payload is not None else 'GET')
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))

        def _toolbar_layout(self):
            w, h, gap, top = 38, 32, 5, 13
            cmds = ('prev', 'toggle', 'next', 'font_down', 'font_up', 'theme', 'settings', 'lock', 'close')
            left = self.w - 24 - (len(cmds) * w + (len(cmds) - 1) * gap)
            return [(cmd, left + i * (w + gap), top, w, h) for i, cmd in enumerate(cmds)]

        def _close_quick(self):
            quick, self.quick = self.quick, None
            if quick is not None:
                quick.close()

        def _quick_placement(self):
            rx, ry = self.root.winfo_x(), self.root.winfo_y()
            if os.name == 'nt' and self.hwnd:
                # Tk 的 winfo_x 在无边框窗口上会少算不可见的系统边距；浮层锚点用实际窗口矩形。
                rect = (ctypes.c_int * 4)()
                if ctypes.windll.user32.GetWindowRect(self.hwnd, ctypes.byref(rect)):
                    rx, ry = rect[0], rect[1]
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            gear = next(row for row in self._toolbar_layout() if row[0] == 'settings')
            anchor = rx + gear[1] + gear[3] / 2.0
            left = int(max(8, min(sw - QUICK_W - 8, round(anchor - QUICK_W / 2.0))))
            above = ry - QUICK_H - 8
            below = ry + self.h + 8
            if above >= 8:
                top = above
            elif below + QUICK_H <= sh - 8:
                top = below
            elif ry - QUICK_H >= 0:
                top = max(0, ry - QUICK_H)
            else:
                top = int(max(0, min(sh - QUICK_H, ry + self.h + 8)))
            return left, top

        def _open_quick(self):
            self._close_quick()
            left, top = self._quick_placement()
            self.quick = QuickSettings(self, left, top)
            self._draw()

        def _resize_box(self, width, height, save_position=False):
            """围绕框体中心改宽高，夹在桌面内；Tk 画布、DWM 圆角与原生玻璃表层一起换尺寸。"""
            nw = _as_int(width, self.w, BOX_MIN_W, BOX_MAX_W)
            nh = _as_int(height, self.h, BOX_MIN_H, BOX_MAX_H)
            if nw == self.w and nh == self.h:
                return False
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            cx, cy = float(self.cfg['x']) + self.w / 2.0, float(self.cfg['y']) + self.h / 2.0
            nx = max(0, min(max(0, sw - nw), int(round(cx - nw / 2.0))))
            ny = max(0, min(max(0, sh - nh), int(round(cy - nh / 2.0))))
            self.w, self.h = nw, nh
            self.cfg.update({'width': nw, 'height': nh, 'x': nx, 'y': ny})
            self._ink_dirty = True
            self.bg_photos.clear()
            self.root.geometry('%dx%d+%d+%d' % (nw, nh, nx, ny))
            self.canvas.config(width=nw, height=nh)
            self.root.update_idletasks()
            if self.glass is not None:
                self.glass.resize(nw, nh)
                self.glass.move(nx, ny)
            if self.backdrop is not None:
                self.backdrop.resize(nw, nh)
                self.backdrop.move(nx, ny)
            self._apply_appearance()
            if self.quick is not None:
                left, top = self._quick_placement()
                self.quick.top.geometry('%dx%d+%d+%d' % (QUICK_W, QUICK_H, left, top))
                self.quick.top.update_idletasks()
                self.quick.top.lift()
            if save_position:
                try:
                    self._api('/api/desktop-lyrics/config', {'x': nx, 'y': ny})
                except Exception as err:
                    print('box center save failed:', repr(err), flush=True)
            return True

        def _quick_preview(self, patch):
            """先更新到界面，再由调用方节流或提交到主进程。"""
            self.cfg.update(patch)
            self._ink_dirty = True
            if any(key in patch for key in ('width', 'height')):
                self._resize_box(self.cfg.get('width'), self.cfg.get('height'))
            if any(key in patch for key in ('theme', 'style', 'opacity')):
                self._apply_appearance()
            self._draw()
            if self.quick is not None:
                self.quick.render()

        def _quick_update(self, patch):
            patch = dict(patch)
            self._quick_preview(patch)
            if any(key in patch for key in ('width', 'height')):
                patch['x'], patch['y'] = int(self.cfg['x']), int(self.cfg['y'])
            try:
                res = self._api('/api/desktop-lyrics/config', patch)
                # 主进程是配置的唯一真相；只吸收它返回的字段，不重置位置或锁定状态。
                if isinstance(res, dict):
                    self.cfg.update({key: res[key] for key in patch if key in res})
            except Exception as err:
                print('quick config failed:', repr(err), flush=True)
                self._notice('快捷设置未能同步，请稍后再试', 1.8)
            self._draw()
            if self.quick is not None:
                self.quick.refresh()

        def _finish(self):
            if self.closing:
                return
            self.closing = True
            self._close_quick()
            try:
                if self.after_id:
                    self.root.after_cancel(self.after_id)
            except Exception:
                pass
            try:
                if self._input_after:
                    self.root.after_cancel(self._input_after)
                    self._input_after = 0
            except Exception:
                pass
            self._glass_input = []
            if self.backdrop is not None:
                try:
                    self.backdrop.close()
                except Exception as err:
                    print('rounded backdrop close failed:', repr(err), flush=True)
                self.backdrop = None
            if self.glass is not None:
                self.glass.close()
                self.glass = None
            try:
                self.root.destroy()
            except Exception:
                pass

        def _poll(self):
            if self.closing:
                return
            if self.quick is not None:
                self.quick.poll_outside()
                if self.closing:
                    return
            if self.parent_pid and not _process_alive(self.parent_pid):
                self._finish()
                return
            try:
                st = self._api('/api/desktop-lyrics/state?worker=1')
                self.errors = 0
                if not st.get('active'):
                    self._finish()
                    return
                self.state = st
                now = time.time()
                if self.notice and now >= self.notice_until:
                    self.notice = ''
                old_lyrics = (self.derived.get('current'), self.derived.get('next'), self.derived.get('notice'))
                changed = False
                new_locked = bool(st.get('locked'))
                if new_locked != bool(self.cfg.get('locked')):
                    self.cfg['locked'] = new_locked
                    if new_locked:
                        self._close_quick()
                        self._apply_clickthrough(True)
                    else:
                        self.lock_pending = False
                        self._apply_clickthrough(False)
                        self.notice = '已解锁 · 可以拖动、调整框体大小和配色'
                        self.notice_until = now + 1.8
                    changed = True
                appearance_changed = False
                for key, lo, hi in (('font', 22, 48), ('theme', 0, len(THEMES) - 1), ('opacity', 40, 100)):
                    if key == 'opacity' and self.quick is not None and self.quick.dragging:
                        continue
                    value = _as_int(st.get(key), self.cfg[key], lo, hi)
                    if value != self.cfg.get(key):
                        self.cfg[key] = value
                        changed = True
                        if key in ('theme', 'opacity'):
                            appearance_changed = True
                        if key == 'font':
                            self._ink_dirty = True
                size_changed = False
                for key, lo, hi in (('width', BOX_MIN_W, BOX_MAX_W), ('height', BOX_MIN_H, BOX_MAX_H)):
                    value = _as_int(st.get(key), self.cfg[key], lo, hi)
                    if value != self.cfg.get(key):
                        self.cfg[key] = value
                        changed = True
                        size_changed = True
                if size_changed:
                    self._resize_box(self.cfg['width'], self.cfg['height'], save_position=True)
                new_style = st.get('style') if st.get('style') in STYLES else self.cfg.get('style', 'solid')
                if new_style != self.cfg.get('style'):
                    self.cfg['style'] = new_style
                    changed = True
                    appearance_changed = True
                for key in ('show_next', 'show_progress', 'shadow'):
                    value = bool(st.get(key, self.cfg.get(key, True)))
                    if value != bool(self.cfg.get(key, True)):
                        self.cfg[key] = value
                        changed = True
                        self._ink_dirty = True
                if appearance_changed:
                    self._apply_appearance()
                if self.quick is not None:
                    self.quick.refresh()
                self._derive()
                lyrics_changed = old_lyrics != (self.derived.get('current'), self.derived.get('next'), self.derived.get('notice'))
                if lyrics_changed:
                    self._ink_dirty = True
                self._refresh_ink(force=lyrics_changed)
                sig = self._signature()
                if sig != self.last_sig:
                    self._draw()
                elif changed:
                    self._draw()
                self._update_progress()
            except Exception as err:
                self.errors += 1
                if self.errors <= 2:
                    print('poll failed:', repr(err), flush=True)
                if self.errors >= 16:
                    self._finish()
                    return
            if not self.closing:
                self.after_id = self.root.after(110, self._poll)

        def _derive(self):
            st = self.state or {}
            play = st.get('play') or {}
            now = time.time()
            playing = bool(play.get('playing'))
            try:
                tt = max(0.0, float(play.get('time') or 0))
                if playing:
                    tt += max(0.0, min(2.5, now - float(play.get('received') or now)))
                dur = max(0.0, float(play.get('duration') or 0))
                if dur > 0:
                    tt = min(dur, tt)
            except Exception:
                tt, dur = 0.0, 0.0
            title = _safe_text(play.get('title'), 180)
            lines = play.get('lines') if isinstance(play.get('lines'), list) else []
            timed = []
            for row in lines:
                if not isinstance(row, dict):
                    continue
                stamp = row.get('t')
                if isinstance(stamp, (int, float)) and math.isfinite(stamp):
                    timed.append((float(stamp), _safe_text(row.get('text'), 500) or '♪'))
            timed.sort(key=lambda x: x[0])
            current, nxt = '', ''
            if timed:
                idx = -1
                for i, (stamp, _text) in enumerate(timed):
                    if stamp <= tt + 0.18:
                        idx = i
                    else:
                        break
                if idx < 0:
                    current, nxt = '♪ 前奏', timed[0][1]
                else:
                    current = timed[idx][1]
                    nxt = timed[idx + 1][1] if idx + 1 < len(timed) else ''
            elif lines:
                plain = [_safe_text(x.get('text'), 500) for x in lines if isinstance(x, dict) and _safe_text(x.get('text'), 500)]
                current = plain[0] if plain else ''
                nxt = plain[1] if len(plain) > 1 else ''
            elif title:
                current = '♪ 这首歌暂时没有歌词'
                nxt = ''
            else:
                current = '♪ 冬冬音乐'
                nxt = '在播放器里点一首歌，歌词会出现在这里'
            frac = 0.0
            if dur > 0:
                frac = max(0.0, min(1.0, tt / dur))
            elif timed:
                idx = -1
                for i, (stamp, _text) in enumerate(timed):
                    if stamp <= tt + 0.18:
                        idx = i
                if idx >= 0:
                    a = timed[idx][0]
                    b = timed[idx + 1][0] if idx + 1 < len(timed) else max(a + 1.0, tt + 1.0)
                    frac = max(0.0, min(1.0, (tt - a) / max(.01, b - a)))
            if self.notice:
                nxt = self.notice
            self.derived = {'current': current or '♪', 'next': nxt or '',
                            'playing': playing, 'stamp': tt, 'dur': dur, 'frac': frac,
                            'notice': bool(self.notice)}

        def _signature(self):
            d = self.derived
            return (d['current'], d['next'], d['playing'], d['notice'], self.hover, self.hover_btn,
                    self.cfg['font'], self.cfg['theme'], self.cfg['locked'], self.cfg.get('style', 'solid'),
                    self.w, self.h,
                    self.cfg.get('opacity', 100), self.cfg.get('show_next', True),
                    self.cfg.get('show_progress', True), self.cfg.get('shadow', True),
                    tuple(self._ink_modes.get(key, 'light') for key in ('cur', 'next', 'notice', 'bar')))

        # ---- 绘制 ----
        def _font(self, px, weight='normal'):
            key = (int(px), weight)
            if key not in self.fonts:
                self.fonts[key] = tkfont.Font(root=self.root, family='Microsoft YaHei UI', size=-int(px), weight=weight)
            return self.fonts[key]

        def _fit(self, text, px, maxw, weight='normal', minpx=14):
            text = _safe_text(text, 500).replace('\r', ' ').replace('\n', ' ')
            px = max(minpx, int(px))
            if not text:
                return px, ''
            while px > minpx and self._font(px, weight).measure(text) > maxw:
                px -= 1
            text2 = text
            if self._font(px, weight).measure(text2) > maxw:
                while len(text2) > 1 and self._font(px, weight).measure(text2 + '…') > maxw:
                    text2 = text2[:-1]
                text2 = text2.rstrip() + '…'
            return px, text2

        def _text_layout(self):
            """主歌词、下一句、进度条的最终字号与位置；绘制和底景取样共用，避免两边错位。"""
            delta = self.h - WIN_H
            fit_scale = min(1.0, (self.h / float(WIN_H)) ** 1.4)
            main_px = self.cfg['font'] if fit_scale >= 1 else max(16, int(round(self.cfg['font'] * fit_scale)))
            next_px = max(14, int(self.cfg['font'] * .54))
            if fit_scale < 1:
                next_px = max(13, int(round(next_px * fit_scale)))
            cur_px, cur = self._fit(self.derived['current'], main_px, self.w - 116, 'bold', 16)
            nm_px, nxt = self._fit(self.derived['next'], next_px, self.w - 116, 'normal', 13)
            return {'cur_px': cur_px, 'cur': cur, 'nm_px': nm_px, 'nxt': nxt,
                    'ycur': round(92 + .44 * delta, 1), 'ynext': round(139 + .69 * delta, 1),
                    'ybar': round(168 + delta, 1), 'xmid': self.w // 2}

        def _ink(self, theme_idx, key):
            """返回某一行当前该用的前景、反衬光晕与色调方向（亮底深墨 / 暗底浅墨）。"""
            theme = THEMES[theme_idx]
            dark = ADAPTIVE_DARK_INKS[theme_idx]
            mode = self._ink_modes.get(key, 'light')
            dark_halo = dark['halo']
            # 浅墨时的深色光晕仍带当前配色的色相，但比原来的品牌高光更深，过渡到亮壁纸也压得住边。
            light_halo = '#%02x%02x%02x' % _mix(_rgb(theme['shadow']), _rgb(theme['glow']), .24)
            if key == 'bar':
                accent = dark['accent'] if mode == 'dark' else theme['accent']
                track = theme['track'] if mode == 'light' else '#%02x%02x%02x' % _mix(_rgb(theme['track']), _rgb(dark['accent']), .22)
                return {'mode': mode, 'fill': accent, 'track': track}
            if mode == 'dark':
                fill = dark['cur'] if key == 'cur' else dark['next'] if key == 'next' else dark['accent']
                halo = dark_halo
            else:
                if key == 'cur':
                    fill = theme['cur']
                elif key == 'next':
                    # 小字/normal 笔画更细：暗底上的次级色提亮到主色与次色之间，避免有颜色但看不清。
                    fill = '#%02x%02x%02x' % _mix(_rgb(theme['next']), _rgb(theme['cur']), .55)
                else:
                    fill = theme['accent']
                halo = light_halo
            return {'mode': mode, 'fill': fill, 'halo': halo}

        def _ink_text_bounds(self, text, px, weight, x, y):
            """包含抗锯齿外沿与描边的保守文字框；取样只取框外的环，绝不把歌词自己的像素当底景。"""
            font = self._font(px, weight)
            half_w = font.measure(text) / 2.0 + 5
            half_h = max(px * .82, int(font.metrics('linespace')) / 2.0) + 5
            return x - half_w, y - half_h, x + half_w, y + half_h

        def _ring_samples(self, shot, box, pad, exclude=()):
            width, height = shot.size
            pixels = shot.load()
            bx0, by0, bx1, by1 = box
            xa = max(0, int(math.floor(bx0 - pad)))
            xb = min(width - 1, int(math.ceil(bx1 + pad)))
            ya = max(0, int(math.floor(by0 - pad)))
            yb = min(height - 1, int(math.ceil(by1 + pad)))
            # 玻璃外沿有一圈高光，取景退到圆角内部，看到的才是文字真正压着的底色。
            inset = 9.0
            radius = max(4.0, FROST_CORNER_RADIUS - inset)
            right, bottom = width - inset, height - inset
            cx0, cy0, cx1, cy1 = inset + radius, inset + radius, right - radius, bottom - radius
            values = []
            append = values.append
            masks = tuple(exclude) or (box,)
            for yy in range(ya, yb + 1, 2):
                if yy < inset or yy > bottom:
                    continue
                dy = cy0 - yy if yy < cy0 else (yy - cy1 if yy > cy1 else 0.0)
                for xx in range(xa, xb + 1, 2):
                    # 排除整个歌词窗里所有自己画的东西，而不只是正在取样的这一行：主歌词、下一句、
                    # 进度条可能落进彼此的取样环，绝不能把上一行/下一行的亮字误判成壁纸。
                    if any(ex0 <= xx <= ex1 and ey0 <= yy <= ey1 for ex0, ey0, ex1, ey1 in masks):
                        continue
                    if xx < inset or xx > right:
                        continue
                    dx = cx0 - xx if xx < cx0 else (xx - cx1 if xx > cx1 else 0.0)
                    if (dx or dy) and dx * dx + dy * dy > radius * radius:
                        continue
                    r, g, b = pixels[xx, yy]
                    append((r, g, b, yy))
            return values

        def _refresh_ink(self, force=False):
            """定时读取歌词窗所在区域的真实合成底景，按各行的局部对比度自动切浅墨/深墨。

            取景里排除文字框与进度条自身，只分析周围一圈纯底景。模糊/玻璃读到的是
            已经染色、模糊并叠完柔光的最终表面；透明读到壁纸/窗口；雾面读到自己的渐变。
            """
            if self.closing or self.hover or os.name != 'nt' or not self.hwnd:
                return False
            now = time.monotonic()
            if now < self._ink_failed_at:
                return False
            interval = .18 if self._ink_dirty else .75
            if not force and now - self._ink_last_at < interval:
                return False
            self._ink_last_at = now
            try:
                rect = (ctypes.c_int * 4)()
                if not ctypes.windll.user32.GetWindowRect(self.hwnd, ctypes.byref(rect)):
                    return False
                x0, y0, x1, y1 = (int(v) for v in rect)
                if x1 - x0 < 32 or y1 - y0 < 32:
                    return False
                shot = ImageGrab.grab(bbox=(x0, y0, x1, y1), all_screens=True).convert('RGB')
                if shot.size != (self.w, self.h):
                    shot = shot.resize((self.w, self.h), Image.Resampling.BILINEAR)
                layout = self._text_layout()
                theme_idx = max(0, min(len(THEMES) - 1, int(self.cfg.get('theme') or 0)))
                theme = THEMES[theme_idx]
                dark = ADAPTIVE_DARK_INKS[theme_idx]
                style = self.cfg.get('style', 'solid')
                root_alpha = max(.4, min(1.0, float(self.cfg.get('opacity', 100)) / 100.0)) if style in ('solid', 'clear') else 1.0
                card = theme if style == 'solid' and root_alpha < .999 else None
                visible = lambda samples, light_ink, dark_ink, current: _choose_ink_tone(
                    samples, light_ink, dark_ink, current, alpha=root_alpha, card=card, height=self.h)
                old = self._ink_modes
                new = {}
                cur_box = self._ink_text_bounds(layout['cur'], layout['cur_px'], 'bold', layout['xmid'], layout['ycur'])
                show_next = bool(layout['nxt'] and (self.derived.get('notice') or self.cfg.get('show_next', True)))
                exclusions = [cur_box]
                nxt_box = None
                if show_next:
                    nxt_box = self._ink_text_bounds(layout['nxt'], layout['nm_px'], 'normal', layout['xmid'], layout['ynext'])
                    exclusions.append(nxt_box)
                bar_box = None
                if self.cfg.get('show_progress', True):
                    half = (self.w - 76) / 2.0 + 4
                    ybar = layout['ybar']
                    bar_box = (layout['xmid'] - half, ybar - 8, layout['xmid'] + half, ybar + 8)
                    exclusions.append(bar_box)
                samples = self._ring_samples(shot, cur_box, max(14.0, layout['cur_px'] * .5), exclusions)
                new['cur'] = visible(samples, theme['cur'], dark['cur'], old.get('cur'))
                if show_next:
                    samples = self._ring_samples(shot, nxt_box, max(11.0, layout['nm_px'] * .62), exclusions)
                    light_next = '#%02x%02x%02x' % _mix(_rgb(theme['next']), _rgb(theme['cur']), .55)
                    new['next'] = visible(samples, light_next, dark['next'], old.get('next'))
                    new['notice'] = visible(samples, theme['accent'], dark['accent'], old.get('notice'))
                else:
                    for key in ('next', 'notice'):
                        if key in old:
                            new[key] = old[key]
                if bar_box is not None:
                    samples = self._ring_samples(shot, bar_box, 12.0, exclusions)
                    new['bar'] = visible(samples, theme['accent'], dark['accent'], old.get('bar'))
                elif 'bar' in old:
                    new['bar'] = old['bar']
                self._ink_dirty = False
                self._ink_modes = new
                return True
            except Exception as err:
                self._ink_failed_at = now + 2.0
                if not getattr(self, '_ink_warned', False):
                    self._ink_warned = True
                    print('ink probe failed:', repr(err), flush=True)
                return False

        def _make_bg(self, idx):
            if idx in self.bg_photos:
                return self.bg_photos[idx]
            theme = THEMES[idx]
            scale = 4
            w, h = self.w * scale, self.h * scale
            outer = Image.new('RGB', (w, h), KEY_COLOR)
            draw = ImageDraw.Draw(outer)
            box = (4 * scale, 4 * scale, (self.w - 4) * scale - 1, (self.h - 4) * scale - 1)
            draw.rounded_rectangle(box, radius=31 * scale, fill=theme['border'])
            mask = Image.new('L', (w, h), 0)
            inner = (box[0] + scale, box[1] + scale, box[2] - scale, box[3] - scale)
            ImageDraw.Draw(mask).rounded_rectangle(inner, radius=30 * scale, fill=255)
            c1 = tuple(int(theme['bg1'][i:i + 2], 16) for i in (1, 3, 5))
            c2 = tuple(int(theme['bg2'][i:i + 2], 16) for i in (1, 3, 5))
            grad = Image.new('RGB', (w, h), c2)
            gd = ImageDraw.Draw(grad)
            for yy in range(h):
                t = min(1.0, yy / max(1, h - 1) * 1.35)
                color = tuple(round(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))
                gd.line((0, yy, w, yy), fill=color)
            outer.paste(grad, (0, 0), mask)
            small = outer.resize((self.w, self.h), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(small, master=self.root)
            self.bg_photos[idx] = photo
            return photo

        def _draw(self):
            c = self.canvas
            self.last_sig = self._signature()
            theme_idx = max(0, min(len(THEMES) - 1, int(self.cfg.get('theme') or 0)))
            theme = THEMES[theme_idx]
            style = self.cfg.get('style', 'solid')
            c.delete('content')
            c.delete('bg')
            if style == 'solid':
                c.create_image(0, 0, anchor='nw', image=self._make_bg(theme_idx), tags=('bg',))
            d = self.derived
            self.bar_fill = None
            layout = self._text_layout()
            cur_px, cur, nm_px, nxt = layout['cur_px'], layout['cur'], layout['nm_px'], layout['nxt']
            ycur, ynext, ybar, xmid = layout['ycur'], layout['ynext'], layout['ybar'], layout['xmid']
            if self.hover and not self.cfg.get('locked'):
                self._draw_controls(theme)
            # 墨色跟着字后方的实景走；光晕永远取前景的反色系：浅字压深边，深字托浅边。
            cur_ink = self._ink(theme_idx, 'cur')
            halo_dirs = ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1))
            if self.cfg.get('shadow', True):
                # 透明没有底托、反色深字需要暗中显形时用两圈软边；其余保持轻一档的单圈。
                radii = (2, 1) if style == 'clear' or cur_ink['mode'] == 'dark' else (1,)
                for rad in radii:
                    for ox, oy in halo_dirs:
                        c.create_text(xmid + ox, ycur + oy, text=cur, font=self._font(cur_px, 'bold'),
                                      fill=cur_ink['halo'], anchor='center', tags=('content',))
            c.create_text(xmid, ycur, text=cur, font=self._font(cur_px, 'bold'),
                          fill=cur_ink['fill'], anchor='center', tags=('content',))
            if nxt and (d.get('notice') or self.cfg.get('show_next', True)):
                next_ink = self._ink(theme_idx, 'notice' if d.get('notice') else 'next')
                if self.cfg.get('shadow', True):
                    for ox, oy in halo_dirs:
                        c.create_text(xmid + ox, ynext + oy, text=nxt, font=self._font(nm_px),
                                      fill=next_ink['halo'], anchor='center', tags=('content',))
                c.create_text(xmid, ynext, text=nxt, font=self._font(nm_px), fill=next_ink['fill'], anchor='center', tags=('content',))
            if self.cfg.get('show_progress', True):
                bar_ink = self._ink(theme_idx, 'bar')
                c.create_line(38, ybar, self.w - 38, ybar, fill=bar_ink['track'], width=4, capstyle='round', tags=('content',))
                self.bar_fill = c.create_line(38, ybar, 38, ybar, fill=bar_ink['fill'], width=4, capstyle='round', tags=('content',))
            self.bar_y = ybar
            self._update_progress()

        def _update_progress(self):
            if self.bar_fill is None:
                return
            try:
                y = getattr(self, 'bar_y', self.h - 22.0)
                self.canvas.coords(self.bar_fill, 38, y, 38 + (self.w - 76) * float(self.derived.get('frac') or 0), y)
            except Exception:
                pass

        def _toolbar_photo(self, cmd, theme_idx, hover, playing):
            """把线条图标画成抗锯齿位图；底色就是按钮自身颜色，不遮住圆角和高光。"""
            key = (cmd, theme_idx, bool(hover), bool(playing) if cmd == 'toggle' else False)
            if key in self._toolbar_photos:
                return self._toolbar_photos[key]
            theme = THEMES[theme_idx]
            bg = _rgb(theme['btnhover'] if hover else theme['btn'])
            col = _rgb(theme['btntext'])
            S, side = 4, 26
            img = Image.new('RGB', (side * S, side * S), bg)
            d = ImageDraw.Draw(img)
            sc = lambda v: int(round(v * S))
            line = lambda pts, width=1.9, color=col: d.line([(sc(x), sc(y)) for x, y in pts], fill=color,
                                                            width=max(1, sc(width)), joint='curve')
            dot = lambda x, y, r, color=col: d.ellipse((sc(x - r), sc(y - r), sc(x + r), sc(y + r)), fill=color)
            poly = lambda pts, color=col: d.polygon([(sc(x), sc(y)) for x, y in pts], fill=color)
            rrect = lambda x, y, w, h, r, color=col: d.rounded_rectangle((sc(x), sc(y), sc(x + w), sc(y + h)), radius=sc(r), fill=color)
            if cmd == 'prev':
                rrect(5.8, 6.0, 2.35, 14.0, 1.15)
                poly([(9.35, 13), (18.1, 5.9), (18.1, 20.1)])
            elif cmd == 'next':
                poly([(16.65, 13), (7.9, 5.9), (7.9, 20.1)])
                rrect(17.85, 6.0, 2.35, 14.0, 1.15)
            elif cmd == 'toggle' and playing:
                rrect(7.7, 6.2, 3.8, 13.6, 1.65)
                rrect(14.5, 6.2, 3.8, 13.6, 1.65)
            elif cmd == 'toggle':
                poly([(8.9, 5.65), (20.4, 13), (8.9, 20.35)])
            elif cmd in ('font_down', 'font_up'):
                folder = os.path.join(os.environ.get('WINDIR', 'C:\\Windows'), 'Fonts')
                icon_font = ImageFont.truetype(os.path.join(folder, 'msyhbd.ttc'), sc(11.2))
                d.text((sc(13), sc(12.6)), 'A−' if cmd == 'font_down' else 'A+', font=icon_font, fill=col, anchor='mm')
            elif cmd == 'theme':
                dot(13, 9.1, 4.25, (255, 126, 190))
                dot(9.2, 15.25, 4.25, (82, 213, 255))
                dot(16.8, 15.25, 4.25, (255, 193, 92))
                dot(13, 13.1, 1.15, (255, 247, 224))
            elif cmd == 'settings':
                for degree in range(0, 360, 45):
                    a = math.radians(degree)
                    line([(13 + 6.25 * math.cos(a), 13 + 6.25 * math.sin(a)),
                          (13 + 8.9 * math.cos(a), 13 + 8.9 * math.sin(a))], 1.9)
                d.ellipse((sc(6.35), sc(6.35), sc(19.65), sc(19.65)), outline=col, width=sc(1.9))
            elif cmd == 'lock':
                d.arc((sc(7.9), sc(4.2), sc(18.1), sc(15.8)), start=180, end=360, fill=col, width=sc(1.9))
                dot(7.9, 10.2, .95)
                dot(18.1, 10.2, .95)
                rrect(6.75, 11.3, 12.5, 8.8, 2.45)
                dot(13, 15.2, 1.55, bg)
                rrect(12.25, 15.4, 1.5, 2.65, .75, bg)
            elif cmd == 'close':
                line([(8.2, 8.2), (17.8, 17.8)], 1.95)
                line([(17.8, 8.2), (8.2, 17.8)], 1.95)
                for px, py in ((8.2, 8.2), (17.8, 17.8), (17.8, 8.2), (8.2, 17.8)):
                    dot(px, py, .975)
            small = img.resize((side, side), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(small, master=self.root)
            self._toolbar_photos[key] = photo
            return photo

        def _draw_controls(self, theme):
            c = self.canvas
            theme_idx = max(0, min(len(THEMES) - 1, int(self.cfg.get('theme') or 0)))
            playing = bool(self.derived['playing'])
            for cmd, x, y, w, h in self._toolbar_layout():
                hover = self.hover_btn == cmd
                fill = theme['btnhover'] if hover else theme['btn']
                pts = _rounded_points(x, y, x + w, y + h, 10)
                tags = ('content', 'ctrl', 'ctrl:' + cmd)
                c.create_polygon(pts, smooth=True, splinesteps=24, fill=fill, outline='', tags=tags)
                photo = self._toolbar_photo(cmd, theme_idx, hover, playing)
                c.create_image(x + (w - 26) // 2, y + (h - 26) // 2, anchor='nw', image=photo, tags=tags)
            if self.hover_btn:
                hints = {'prev': '上一首', 'toggle': '暂停' if playing else '播放', 'next': '下一首',
                         'font_down': '调小字号 · 当前 %d px' % int(self.cfg.get('font') or 34),
                         'font_up': '调大字号 · 当前 %d px' % int(self.cfg.get('font') or 34),
                         'theme': '切换配色 · ' + THEMES[theme_idx]['name'], 'settings': '快捷设置',
                         'lock': '锁定歌词窗', 'close': '关闭桌面歌词'}
                c.create_text(34, 28.5, text=hints.get(self.hover_btn, ''), fill=theme['btntext'],
                              font=self._font(12), anchor='w', tags=('content',))

        # ---- 鼠标 / 按钮 ----
        def _hit(self, x, y):
            if not self.hover or self.cfg.get('locked'):
                return ''
            for item in reversed(self.canvas.find_overlapping(x, y, x, y)):
                for tag in self.canvas.gettags(item):
                    if tag.startswith('ctrl:'):
                        return tag[5:]
            return ''

        def _press(self, event):
            if self.clickthrough or self.cfg.get('locked'):
                return
            cmd = self._hit(event.x, event.y)
            if cmd:
                self.pressed_btn = cmd
                self._action(cmd)
                return
            if self.quick is not None:
                self._close_quick()
            self.drag = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())
            self.root.config(cursor='fleur')

        def _drag(self, event):
            if self.drag is None or self.clickthrough or self.cfg.get('locked'):
                return
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            x = max(0, min(max(0, sw - self.w), event.x_root - self.drag[0]))
            y = max(0, min(max(0, sh - self.h), event.y_root - self.drag[1]))
            self.root.geometry('+%d+%d' % (x, y))
            self.cfg['x'], self.cfg['y'] = x, y
            if self.glass is not None:
                self.glass.move(x, y)
            if self.backdrop is not None:
                self.backdrop.move(x, y)
            self._ink_dirty = True

        def _release(self, event):
            self.pressed_btn = ''
            if self.drag is not None:
                self.drag = None
                self.root.config(cursor='hand2' if self.hover_btn else 'arrow')
                try:
                    self._api('/api/desktop-lyrics/config', {'x': int(self.cfg['x']), 'y': int(self.cfg['y'])})
                except Exception:
                    pass
                self._ink_dirty = True

        def _drain_glass_input(self):
            """把表层窗口收到的原生鼠标动作交给 Tk，保持原有悬停工具条、拖动和点击行为。"""
            self._input_after = 0
            if self.closing:
                return
            events, self._glass_input = self._glass_input, []
            try:
                for kind, x, y in events:
                    if self.closing or self.glass is None:
                        break
                    # 队列里已换算成事件发生时的屏幕坐标，拖动中窗口移动了也不会漂移。
                    ev = types.SimpleNamespace(x=x - self.glass.x, y=y - self.glass.y, x_root=x, y_root=y)
                    if kind == 'move':
                        if self.drag is not None:
                            self._drag(ev)
                        else:
                            self._motion(ev)
                    elif kind == 'down':
                        if not self.hover and not self.clickthrough and not self.cfg.get('locked'):
                            self._motion(ev)           # 先在指针位置展开工具条，再命中按钮
                        if not self.closing:
                            self._press(ev)
                    elif kind == 'up':
                        self._release(ev)
                # 光效表层接收了命中，主窗自己的 <Leave> 不会触发；每帧检查实际指针是否已移出。
                if (not self.closing and self.hover and self.drag is None and not self.clickthrough
                        and self.glass is not None and self.glass.visible):
                    pt = (ctypes.c_long * 2)()
                    if ctypes.windll.user32.GetCursorPos(pt):
                        if not (self.glass.x <= pt[0] < self.glass.x + self.w and self.glass.y <= pt[1] < self.glass.y + self.h):
                            self._leave(None)
            except Exception as err:
                print('frost input failed:', repr(err), flush=True)
            finally:
                if not self.closing:
                    try:
                        self._input_after = self.root.after(16, self._drain_glass_input)
                    except Exception:
                        pass

        def _motion(self, event):
            if self.clickthrough or self.cfg.get('locked') or self.drag is not None:
                return
            if not self.hover:
                self.hover = True
                self._draw()
                # 先画出工具栏，再命中图标；进入窗口的第一帧也能直接高亮。
                self.hover_btn = self._hit(event.x, event.y)
                if self.hover_btn:
                    self._draw()
                self.root.config(cursor='hand2' if self.hover_btn else 'arrow')
                return
            cmd = self._hit(event.x, event.y)
            if cmd != self.hover_btn:
                self.hover_btn = cmd
                self._draw()
            self.root.config(cursor='hand2' if cmd else 'arrow')

        def _leave(self, _event):
            if self.drag is not None or self.clickthrough:
                return
            self.hover = False
            self.hover_btn = ''
            self.root.config(cursor='arrow')
            self._draw()

        def _notice(self, text, seconds=1.8):
            self.notice = text
            self.notice_until = time.time() + seconds

        def _action(self, cmd):
            if cmd in ('prev', 'toggle', 'next'):
                try:
                    self._api('/api/desktop-lyrics/command', {'cmd': cmd})
                except Exception:
                    pass
                return
            if cmd == 'settings':
                # 齿轮现在打开歌词栏自己的快捷设置；主播放器里的完整设置页仍然保留。
                self.hover = False
                self.hover_btn = ''
                self.root.config(cursor='arrow')
                if self.quick is not None:
                    self._close_quick()
                    self._draw()
                else:
                    self._open_quick()
                return
            if cmd in ('font_down', 'font_up'):
                value = max(22, min(48, int(self.cfg['font']) + (2 if cmd == 'font_up' else -2)))
                if value != self.cfg.get('font'):
                    self._quick_update({'font': value})
                return
            if cmd == 'theme':
                self._quick_update({'theme': (int(self.cfg['theme']) + 1) % len(THEMES)})
                return
            if cmd == 'lock':
                self._close_quick()
                self.cfg['locked'] = True
                self.lock_pending = True
                self.hover = False
                self.hover_btn = ''
                try:
                    self._api('/api/desktop-lyrics/config', {'locked': True})
                except Exception:
                    pass
                self._notice('已锁定 · 在播放器右键桌面歌词按钮解锁', 2.0)
                self._draw()
                self.root.after(1100, self._finish_lock)
                return
            if cmd == 'close':
                try:
                    self._api('/api/desktop-lyrics/command', {'cmd': 'close'}, timeout=0.8)
                except Exception:
                    pass
                self._finish()

        def _finish_lock(self):
            if self.closing:
                return
            if self.cfg.get('locked'):
                self._apply_clickthrough(True)
                self._draw()

        def run(self):
            self.root.after(80, self._poll)
            self.root.mainloop()

    Overlay().run()


def _arg_value(prefix, default=''):
    for arg in sys.argv[1:]:
        if arg.startswith(prefix):
            return arg[len(prefix):]
    return default


def worker_cli():
    """歌词窗入口；源码版由本文件的 --worker 调用，exe 版由 app.py 的专用开关调用。"""
    try:
        run_worker(_as_int(_arg_value('--port=', '0'), 0, 1, 65535),
                   _as_int(_arg_value('--app-pid=', '0'), 0, 0, 99999999))
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)


if __name__ == '__main__':
    if '--worker' in sys.argv:
        worker_cli()
