"""验收「关闭页面后音乐继续播放」：真实 Chromium 窗口、本地 WAV、真实鼠标点原生 X / 真实 Alt+F4、Ctrl+W、SW_HIDE，再叫回原页面。

用法：python tools\\test_background_audio.py
依赖开发机上的 Playwright（仅验收脚本需要，播放器本身不依赖它）。
使用临时源码副本、随机空闲端口和独立浏览器配置；原生输入验收会短暂把测试窗置于前台并真实点击/按键一次，
随后恢复鼠标指针。不碰正在使用的音乐库等其他实例。
"""
import ctypes
import ctypes.wintypes as wt
import json
import math
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)       # 原生按钮坐标用真实物理像素
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.gettempdir()) / 'dd-bg-audio-test'
TITLE = '后台播放验收'
PORT = 0
results = []


def check(name, ok, extra=''):
    results.append(bool(ok))
    print(('  OK  ' if ok else ' FAIL ') + name + ('   ' + str(extra) if extra else ''), flush=True)


def get(path):
    with urllib.request.urlopen(f'http://127.0.0.1:{PORT}{path}', timeout=8) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def post(path, payload):
    req = urllib.request.Request(
        f'http://127.0.0.1:{PORT}{path}',
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def wait_for(fn, timeout=15, step=.15):
    until = time.time() + timeout
    last = None
    while time.time() < until:
        try:
            last = fn()
            if last:
                return last
        except Exception as err:
            last = err
        time.sleep(step)
    # 最后一次连接失败是异常对象，不能当“可用”返回（否则后端退出也会误报健康）。
    return last if last and not isinstance(last, BaseException) else None


def make_fixture_wave(path, seconds=24):
    """足够长、不刺耳的本地 PCM 曲目，让隐藏期间能连续观察真实播放进度。"""
    rate = 8000
    frames = rate * seconds
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        # 很轻的 440Hz 正弦波；测试目录独立，不会出现在日常曲库。
        buf = bytearray()
        for i in range(frames):
            buf += struct.pack('<h', int(180 * math.sin(2 * math.pi * 440 * i / rate)))
            if len(buf) >= 65536:
                w.writeframesraw(buf)
                buf.clear()
        if buf:
            w.writeframesraw(buf)


def native_app_windows(include_hidden=False):
    u = ctypes.windll.user32
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(hwnd, _):
        if not include_hidden and not u.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(hwnd, cls, 128)
        if 'Chrome_WidgetWin' not in cls.value:
            return True
        buf = ctypes.create_unicode_buffer(512)
        u.GetWindowTextW(hwnd, buf, 512)
        if '冬冬音乐' in buf.value:
            found.append((int(hwnd), buf.value))
        return True

    u.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def hit_test(hwnd, x, y):
    u = ctypes.windll.user32
    result = ctypes.c_size_t(0)
    lp = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    ok = u.SendMessageTimeoutW(hwnd, 0x0084, 0, lp, 0x0002, 120, ctypes.byref(result))
    return int(result.value) if ok else None


def native_geometry(hwnd):
    u = ctypes.windll.user32
    dwm = ctypes.windll.dwmapi
    window = wt.RECT()
    buttons = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(window))
    hr = dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(buttons), ctypes.sizeof(buttons))
    return window, (buttons.left, buttons.top, buttons.right, buttons.bottom) if hr == 0 else None, hr


def bring_to_front(hwnd):
    u = ctypes.windll.user32
    u.GetForegroundWindow.restype = wt.HWND
    u.ShowWindow(hwnd, 5)
    u.SwitchToThisWindow(hwnd, True)
    u.SetForegroundWindow(hwnd)
    time.sleep(.3)
    return int(u.GetForegroundWindow() or 0) == int(hwnd)


def click_native_close(hwnd):
    """真实系统鼠标输入：点 Chromium 自己画的标题栏 X，经底层钩子后应变成隐藏。

    点之前先用 WM_NCHITTEST 确认该像素确实返回 HTCLOSE(20)，不靠猜坐标；
    点完立即把用户的鼠标指针位置恢复，测试窗口位于独立的位置。
    """
    u = ctypes.windll.user32
    wr, _buttons, _hr = native_geometry(hwnd)
    x, y = wr.right - 40, wr.top + 20       # 原生按钮行，避开圆角和右边界
    if hit_test(hwnd, x, y) != 20:
        raise RuntimeError(f'测试坐标 ({x},{y}) 没落在原生关闭按钮上')
    if not bring_to_front(hwnd):
        raise RuntimeError('没把测试窗口带到前台，不发送真实鼠标点击')
    old = wt.POINT()
    u.GetCursorPos(ctypes.byref(old))
    u.SetCursorPos(x, y)
    time.sleep(.18)
    u.mouse_event(0x0002, 0, 0, 0, 0)       # LEFTDOWN
    time.sleep(.07)
    u.mouse_event(0x0004, 0, 0, 0, 0)       # LEFTUP
    time.sleep(.15)
    u.SetCursorPos(old.x, old.y)
    return (x, y)


def press_hotkey(hwnd, modifier, key):
    """真实系统按键，覆盖 Alt+F4 / Ctrl+W 这类由 Chromium 处理的关闭手势。"""
    u = ctypes.windll.user32
    if not bring_to_front(int(hwnd)):
        raise RuntimeError('没把测试窗口带到前台，不发送真实快捷键')
    u.keybd_event(modifier, 0, 0, 0)
    time.sleep(.09)
    u.keybd_event(key, 0, 0, 0)
    time.sleep(.12)
    u.keybd_event(key, 0, 2, 0)
    time.sleep(.06)
    u.keybd_event(modifier, 0, 2, 0)


def copy_source(dst):
    dst.mkdir()
    for name in ('app.py', 'online_go.py', 'desktop_lyrics.py', 'window_guard.py', 'we_pkg.py', 'performance_probe.py', 'icon.ico', 'CHANGELOG.md'):
        shutil.copy2(ROOT / name, dst / name)
    for name in ('web', 'vendor'):
        shutil.copytree(ROOT / name, dst / name,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    download = dst / '下载'
    download.mkdir()
    make_fixture_wave(download / f'{TITLE}.wav', seconds=34)
    # 最小隔离配置：不含本机外观、壁纸、账号或 cookie。
    (dst / 'config.json').write_text(json.dumps({
        'save_dir': str(download), 'suspend_to_tray': True, 'frameless': True,
        'update_check': False,
    }, ensure_ascii=False, indent=2), encoding='utf-8')


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def main():
    global PORT
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print('需要开发依赖 Playwright 才能执行真实浏览器播放验收：pip install playwright', flush=True)
        return 2

    shutil.rmtree(TMP, ignore_errors=True)
    copy_source(TMP)
    PORT = free_port()
    env = dict(os.environ)
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    # 复制目录后 --no-window 只起服务/托盘；页面由 Playwright 的 Chromium 以 --app 打开。
    worker_err = open(TMP / 'worker.stderr.log', 'wb')
    proc = subprocess.Popen(
        [sys.executable, '-X', 'utf8', str(TMP / 'app.py'), '--no-window', f'--port={PORT}'],
        cwd=TMP, env=env, stdout=subprocess.DEVNULL, stderr=worker_err,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    ctx = None
    pw = None
    try:
        health = wait_for(lambda: (get('/api/health') or {}).get('ok'), 30)
        check('隔离源码实例启动', bool(health), f'port={PORT}')
        if not health:
            return 1
        tray = wait_for(lambda: (get('/api/tray') or {}).get('available'), 15)
        if not tray:
            try:
                err = get('/api/tray').get('error', '')
            except Exception as e:
                err = f'worker exited={proc.poll()} / tray endpoint: {e}'
            try:
                tail = (TMP / 'runtime' / 'app.log').read_text(encoding='utf-8', errors='replace')[-1400:]
            except Exception:
                tail = ''
            check('隔离实例托盘可用（测试不显示到用户托盘以外）', False, err + '\n' + tail)
            return 1
        check('隔离实例托盘可用（测试不显示到用户托盘以外）', True)
        if not tray:
            return 1

        pw = sync_playwright().start()
        profile = TMP / 'browser-profile'
        # 与正式程序一致优先用已安装的 Chromium 内核（Google Chrome），不选 Edge。
        chromium = (Path(os.environ.get('ProgramFiles', r'C:\Program Files'))
                    / 'Google' / 'Chrome' / 'Application' / 'chrome.exe')
        ctx = pw.chromium.launch_persistent_context(
            str(profile), headless=False, executable_path=str(chromium) if chromium.is_file() else None,
            args=[
                f'--app=http://127.0.0.1:{PORT}/', '--window-size=1100,760',
                '--window-position=70,70', '--no-first-run', '--no-default-browser-check',
                '--disable-features=Translate,CalculateNativeWinOcclusion',
                '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
                '--disable-background-timer-throttling', '--autoplay-policy=no-user-gesture-required',
                '--disable-extensions', '--disable-component-extensions-with-background-pages',
                '--disable-default-apps', '--disable-sync', '--disable-background-networking',
                '--disable-component-update', '--no-service-autorun',
                '--disable-client-side-phishing-detection', '--metrics-recording-only',
                '--no-pings', '--disable-domain-reliability', '--disable-breakpad', '--process-per-site',
            ])
        page = next((p for p in ctx.pages if p.url.startswith(f'http://127.0.0.1:{PORT}')), ctx.pages[0])
        page_errors = []
        page.on('pageerror', lambda e: page_errors.append('pageerror: ' + str(e)[:350]))
        page.on('console', lambda m: page_errors.append('console.error: ' + m.text[:350]) if m.type == 'error' else None)
        page.on('requestfailed', lambda r: page_errors.append('requestfailed: ' + r.url + ' ' + str(r.failure)))
        page.wait_for_load_state('domcontentloaded', timeout=30000)
        try:
            page.wait_for_function("() => typeof S !== 'undefined' && S.inited === true && typeof playTrack === 'function'", timeout=45000)
        except Exception:
            print('Chromium 页面未初始化诊断:', page.url, page_errors[-12:], flush=True)
            print('worker exit:', proc.poll(), flush=True)
            try:
                print((TMP / 'runtime' / 'app.log').read_text(encoding='utf-8', errors='replace')[-1200:], flush=True)
            except Exception:
                pass
            try:
                print('worker stderr:', (TMP / 'worker.stderr.log').read_text(encoding='utf-8', errors='replace')[-3000:], flush=True)
            except Exception:
                pass
            page.screenshot(path=str(ROOT / 'build' / 'bg-chrome-debug.png'))
            raise
        backend = wait_for(lambda: get('/api/tray').get('windowOpen'), 15)
        win_before = native_app_windows(include_hidden=True)
        check('真原生窗口已显示', bool(backend) and bool(win_before), win_before)
        guard = get('/api/tray').get('nativeGuard', {})
        check('原生关闭保护钩子已安装', guard.get('installed') == 2, guard)
        if not win_before or guard.get('installed') != 2:
            return 1
        native_hwnd = win_before[0][0]

        started = page.evaluate("""async (title) => {
            const r = await fetch('/api/library?force=1').then(x => x.json());
            const it = (r.items || []).find(x => x.title === title);
            if (!it) throw new Error('测试 WAV 未被本地曲库识别');
            const t = libTrack(it);
            audio.volume = 0.025;
            playTrack(t, [t], 0);
            return {id: it.id, name: t.name, url: t.url};
        }""", TITLE)
        page.wait_for_function("(title) => !audio.paused && !audio.ended && audio.readyState >= 2 && S.cur && S.cur.name === title", arg=TITLE, timeout=15000)
        before = page.evaluate("({t: audio.currentTime, paused: audio.paused, ready: audio.readyState, state: document.visibilityState, song: S.cur.name})")
        time.sleep(2.2)
        playing = page.evaluate("({t: audio.currentTime, paused: audio.paused})")
        check('隐藏前真实播放且进度推进', not playing['paused'] and playing['t'] - before['t'] >= 1.6,
              f"{before['t']:.2f}s → {playing['t']:.2f}s · {started['name']}")

        # ① 真正用系统鼠标点 Chromium 原生标题栏的 X。不能只测页面上那个隐藏的 #winClose，
        #    实际用户点的关闭按钮属于 Chromium 自己的非客户区，必须走底层输入保护。
        clicked_at = click_native_close(native_hwnd)
        hidden_api = wait_for(lambda: (lambda t: t if t.get('windowHidden') else None)(get('/api/tray')), 4)
        after_x_guard = (hidden_api or get('/api/tray')).get('nativeGuard', {})
        check('真实点击原生 X 只隐藏窗口，钩子接管了关闭', bool(hidden_api) and hidden_api.get('windowOpen') is False
              and after_x_guard.get('hideCount', 0) >= 1,
              f"at={clicked_at} windowOpen={hidden_api.get('windowOpen') if hidden_api else '?'} guard={after_x_guard}")
        if not hidden_api:
            print('DEBUG guard did not intercept; stopping before touching closed page', flush=True)
            return 1
        h0 = page.evaluate("({t: audio.currentTime, paused: audio.paused, ended: audio.ended, state: document.visibilityState, hidden: document.hidden, song: S.cur.name, queue: S.queue.length})")
        # 原生窗已由 IsWindowVisible 确认为隐藏；Chromium 可能因防节流启动参数仍把文档报为 visible，
        # 这里不把某个 visibility 值当成产品要求，直接测真正重要的音频与同一页面状态。
        check('隐藏后仍是同一页、同一首歌、同一条播放队列', h0['song'] == TITLE and h0['queue'] == 1,
              f"visibility={h0['state']} queue={h0['queue']}")
        time.sleep(3.4)
        h1 = page.evaluate("({t: audio.currentTime, paused: audio.paused, ended: audio.ended, ready: audio.readyState, song: S.cur.name})")
        check('隐藏后音频解码与播放进度继续', not h1['paused'] and not h1['ended'] and h1['t'] - h0['t'] >= 2.8,
              f"{h0['t']:.2f}s → {h1['t']:.2f}s · paused={h1['paused']} ready={h1['ready']}")
        h_wins = native_app_windows(include_hidden=True)
        check('隐藏后进程和原生窗口对象仍存活（未销毁页面）', native_app_windows(include_hidden=False) == [] and len(h_wins) == len(win_before)
              and bool(wait_for(lambda: (get('/api/health') or {}).get('pid'), 2)), h_wins)
        tray_song = get('/api/tray').get('song', '')
        check('后台曲目信息仍在托盘状态里', TITLE in tray_song, tray_song)

        opened = post('/api/tray/action', {'action': 'open'})
        visible = wait_for(lambda: (lambda t: t if t.get('windowOpen') and not t.get('windowHidden') else None)(get('/api/tray')), 12)
        check('托盘「打开播放器窗口」把原窗口叫回', opened.get('ok') and bool(visible),
              f"windowOpen={visible.get('windowOpen') if visible else '?'} hidden={visible.get('windowHidden') if visible else '?'}")
        v0 = page.evaluate("({t: audio.currentTime, paused: audio.paused, song: S.cur.name, title: document.title})")
        time.sleep(1.8)
        v1 = page.evaluate("({t: audio.currentTime, paused: audio.paused, song: S.cur.name})")
        check('叫回后还是原页面、原队列并继续播放', v0['song'] == TITLE and not v0['paused'] and not v1['paused'] and v1['t'] - v0['t'] >= 1.3,
              f"{v0['t']:.2f}s → {v1['t']:.2f}s · {v0['title']}")
        check('没有因为找不到隐藏窗口而新开重复窗口', len(native_app_windows(include_hidden=True)) == len(win_before),
              native_app_windows(include_hidden=True))

        # ② 真实按 Alt+F4：同样隐藏，不销毁页面。
        press_hotkey(native_hwnd, 0x12, 0x73)
        alt_hidden = wait_for(lambda: (lambda t: t if t.get('windowHidden') else None)(get('/api/tray')), 12)
        alt_guard = (alt_hidden or {}).get('nativeGuard', {})
        a0 = page.evaluate("({t: audio.currentTime, paused: audio.paused, song: S.cur.name})")
        time.sleep(2.1)
        a1 = page.evaluate("({t: audio.currentTime, paused: audio.paused, ended: audio.ended, song: S.cur.name})")
        check('真实 Alt+F4 同样隐藏窗口，音频继续推进', bool(alt_hidden) and alt_guard.get('hideCount', 0) > after_x_guard.get('hideCount', 0)
              and not a1['paused'] and not a1['ended'] and a1['t'] - a0['t'] >= 1.6 and a1['song'] == TITLE,
              f"{a0['t']:.2f}s → {a1['t']:.2f}s · guard={alt_guard}")

        # ③ 浏览器自己的 Ctrl+W 关闭快捷键同样不能把承载音乐的页面关掉。
        opened = post('/api/tray/action', {'action': 'open'})
        wait_for(lambda: get('/api/tray').get('windowOpen'), 12)
        press_hotkey(native_hwnd, 0x11, 0x57)
        ctrl_hidden = wait_for(lambda: (lambda t: t if t.get('windowHidden') else None)(get('/api/tray')), 10)
        ctrl_guard = (ctrl_hidden or {}).get('nativeGuard', {})
        c0 = page.evaluate("({t: audio.currentTime, paused: audio.paused, song: S.cur.name})")
        time.sleep(1.6)
        c1 = page.evaluate("({t: audio.currentTime, paused: audio.paused, ended: audio.ended, song: S.cur.name})")
        check('真实 Ctrl+W 也转为后台播放，不会关闭页面', bool(ctrl_hidden) and ctrl_guard.get('hideCount', 0) > alt_guard.get('hideCount', 0)
              and not c1['paused'] and not c1['ended'] and c1['t'] - c0['t'] >= 1.2 and c1['song'] == TITLE,
              f"{c0['t']:.2f}s → {c1['t']:.2f}s · guard={ctrl_guard}")

        # ④ 软件内部隐藏按钮走同一个 hide helper，也确认它不会绕开清理逻辑。
        opened = post('/api/tray/action', {'action': 'open'})
        wait_for(lambda: get('/api/tray').get('windowOpen'), 12)
        page.evaluate("document.querySelector('#winClose').click()")
        hidden_again = wait_for(lambda: get('/api/tray').get('windowHidden'), 10)
        check('软件内部关闭控制也保留页面', bool(opened.get('ok')) and bool(hidden_again)
              and page.evaluate("(title) => !audio.paused && S.cur.name === title", TITLE), f"hidden={hidden_again}")
        # 最后验证：从托盘彻底退出必须真销毁隐藏的浏览器页，不能留一个无声孤儿进程。
        quit_res = post('/api/tray/action', {'action': 'quit'})
        stopped = wait_for(lambda: proc.poll() is not None, 12)
        gone = wait_for(lambda: not native_app_windows(include_hidden=True), 12)
        check('彻底退出会关闭隐藏窗口并结束后台进程', quit_res.get('ok') and bool(stopped) and bool(gone),
              f"exit={proc.poll()} windows={native_app_windows(include_hidden=True)}")
    finally:
        try:
            worker_err.close()
        except Exception:
            pass
        try:
            if ctx is not None:
                ctx.close()
        except Exception:
            pass
        try:
            if pw is not None:
                pw.stop()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                try:
                    post('/api/shutdown', {})
                except Exception:
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        proc.kill()
        except Exception:
            pass
        time.sleep(.5)
        shutil.rmtree(TMP, ignore_errors=True)

    print(f'\n{sum(results)}/{len(results)} 通过', flush=True)
    return 0 if results and all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
