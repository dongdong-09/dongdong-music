"""把播放器原生窗口的关闭动作改为「隐藏后台播放」。

Chromium（Google Chrome / Chromium）的 --app 窗口有关闭按钮；点击它或按 Alt+F4 / Ctrl+W 时，
真正销毁页面的是浏览器自己，网页拿不到可取消的事件。这里在系统输入到达浏览器前识别：
  * 鼠标左键落在本播放器原生标题栏的 HTCLOSE 按钮上；
  * 本播放器在前台时按下 Alt+F4 或 Ctrl+W。
确认托盘驻留可用后，吞掉这次关闭输入，并通知主程序用 SW_HIDE 隐藏原窗口。
托盘「退出冬冬音乐」、--stop、/api/shutdown 不走这里，仍会真正销毁窗口。

只在 Windows 上启用；钩子线程退出/进程结束时系统自动撤销 WH_MOUSE_LL / WH_KEYBOARD_LL。
不记录键鼠内容，不读取或拦截其他窗口的输入。
"""
import ctypes
import ctypes.wintypes as wt
import os
import threading
import time


IS_WINDOWS = os.name == 'nt'
_state = None

if IS_WINDOWS:
    _user32 = ctypes.WinDLL('user32', use_last_error=True)
    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [('pt', wt.POINT), ('mouseData', wt.DWORD), ('flags', wt.DWORD),
                    ('time', wt.DWORD), ('dwExtraInfo', ctypes.c_size_t)]

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [('vkCode', wt.DWORD), ('scanCode', wt.DWORD), ('flags', wt.DWORD),
                    ('time', wt.DWORD), ('dwExtraInfo', ctypes.c_size_t)]

    _user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HMODULE, wt.DWORD]
    _user32.SetWindowsHookExW.restype = ctypes.c_void_p
    _user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    _user32.UnhookWindowsHookEx.restype = wt.BOOL
    _user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
    _user32.CallNextHookEx.restype = ctypes.c_ssize_t
    _user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    _user32.GetMessageW.restype = wt.BOOL
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    _user32.DispatchMessageW.restype = ctypes.c_ssize_t
    _user32.GetForegroundWindow.restype = wt.HWND
    _user32.WindowFromPoint.argtypes = [wt.POINT]
    _user32.WindowFromPoint.restype = wt.HWND
    _user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    _user32.GetAncestor.restype = wt.HWND
    _user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.SendMessageTimeoutW.argtypes = [
        wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)]
    _user32.SendMessageTimeoutW.restype = wt.LPARAM
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
    _kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wt.HMODULE
    _kernel32.GetCurrentThreadId.restype = wt.DWORD


def enable_dpi_awareness():
    """主进程要按真实物理像素理解标题栏点击坐标；未声明时 150% 缩放下 WM_NCHITTEST 会得到 0。"""
    if not IS_WINDOWS:
        return False
    try:
        fn = _user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wt.BOOL
        if fn(ctypes.c_void_p(-4)):               # PER_MONITOR_AWARE_V2
            return True
    except Exception:
        pass
    try:
        return ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0
    except Exception:
        return False


class _Guard:
    def __init__(self, app_name, should_hide, hide):
        self.app_name = app_name
        self.should_hide = should_hide
        self.hide = hide
        self.lock = threading.Lock()
        self.last_hide = 0.0
        self.swallow_up = False
        self.thread_id = 0
        self.hooks = []
        self.errors = []
        self.ready = threading.Event()
        self.hide_count = 0
        self.keepalive = None
        self.stats = {'down': 0, 'player': 0, 'hit': 0, 'key': 0}


def _is_player(hwnd, app_name):
    if not hwnd:
        return False
    cls = ctypes.create_unicode_buffer(128)
    if not _user32.GetClassNameW(hwnd, cls, len(cls)):
        return False
    if 'Chrome_WidgetWin' not in cls.value:
        return False
    title = ctypes.create_unicode_buffer(512)
    _user32.GetWindowTextW(hwnd, title, len(title))
    return app_name in title.value


def _is_caption_close(hwnd, x, y):
    """问 Chromium 自己的非客户区命中测试：这个点是不是原生关闭按钮 HTCLOSE(20)。"""
    result = ctypes.c_size_t(0)
    lparam = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    ok = _user32.SendMessageTimeoutW(hwnd, 0x0084, 0, lparam, 0x0002, 180, ctypes.byref(result))
    return bool(ok) and int(result.value) == 20


def _request_hide(state):
    now = time.monotonic()
    with state.lock:
        if now - state.last_hide < 0.55:
            return
        state.last_hide = now

    def work():
        try:
            state.hide()
            state.hide_count += 1
        except Exception as err:
            state.errors.append('hide: %r' % (err,))

    threading.Thread(target=work, name='native-close-hide', daemon=True).start()


def _mouse_proc(code, message, lparam):
    state = _state
    try:
        if code >= 0 and state is not None:
            if message == 0x0201:                       # WM_LBUTTONDOWN
                with state.lock:
                    state.stats['down'] += 1
                info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                hwnd = _user32.WindowFromPoint(info.pt)
                # 实测在 Chromium 的非客户区按下时，WindowFromPoint 可能返回 NULL；前台窗正是它，兜底用前台窗。
                if not hwnd:
                    hwnd = _user32.GetForegroundWindow()
                root = _user32.GetAncestor(hwnd, 2) if hwnd else None   # GA_ROOT
                is_player = bool(root and _is_player(root, state.app_name))
                if is_player:
                    with state.lock:
                        state.stats['player'] += 1
                if is_player and state.should_hide() and _is_caption_close(root, info.pt.x, info.pt.y):
                    with state.lock:
                        state.stats['hit'] += 1
                    with state.lock:
                        state.swallow_up = True
                    _request_hide(state)
                    return 1
            elif message == 0x0202:                     # WM_LBUTTONUP：连松手也一起吞，避免落到底下别的窗口
                with state.lock:
                    if state.swallow_up:
                        state.swallow_up = False
                        return 1
    except Exception as err:
        if state is not None:
            state.errors.append('mouse: %r' % (err,))
    return _user32.CallNextHookEx(None, code, message, lparam)


def _key_proc(code, message, lparam):
    state = _state
    try:
        if code >= 0 and state is not None and message in (0x0100, 0x0104):   # keydown / syskeydown
            info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            vk = int(info.vkCode)
            alt = bool(info.flags & 0x20) or bool(_user32.GetAsyncKeyState(0x12) & 0x8000)
            ctrl = bool(_user32.GetAsyncKeyState(0x11) & 0x8000)
            if (vk == 0x73 and alt) or (vk == 0x57 and ctrl):    # Alt+F4 / Ctrl+W
                hwnd = _user32.GetForegroundWindow()
                if hwnd and _is_player(hwnd, state.app_name) and state.should_hide():
                    with state.lock:
                        state.stats['key'] += 1
                    _request_hide(state)
                    return 1
    except Exception as err:
        if state is not None:
            state.errors.append('key: %r' % (err,))
    return _user32.CallNextHookEx(None, code, message, lparam)


def _hook_loop(state):
    state.thread_id = int(_kernel32.GetCurrentThreadId())
    module = _kernel32.GetModuleHandleW(None)
    mouse_proc = HOOKPROC(_mouse_proc)
    key_proc = HOOKPROC(_key_proc)
    state.keepalive = (mouse_proc, key_proc)
    for kind, proc, name in ((14, mouse_proc, 'mouse'), (13, key_proc, 'keyboard')):
        hook = _user32.SetWindowsHookExW(kind, proc, module, 0)
        if hook:
            state.hooks.append(hook)
        else:
            state.errors.append('%s hook: winerror %s' % (name, ctypes.get_last_error()))
    state.ready.set()
    if not state.hooks:
        return
    msg = wt.MSG()
    while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        _user32.TranslateMessage(ctypes.byref(msg))
        _user32.DispatchMessageW(ctypes.byref(msg))


def start(app_name, should_hide, hide):
    """安装钩子；should_hide() 每次实时判断托盘驻留开关。返回是否至少装上一只。"""
    global _state
    if not IS_WINDOWS or _state is not None:
        return bool(_state and _state.hooks)
    state = _Guard(app_name, should_hide, hide)
    _state = state
    threading.Thread(target=_hook_loop, args=(state,), name='native-close-guard', daemon=True).start()
    state.ready.wait(2.5)
    return bool(state.hooks)


def status():
    state = _state
    if state is None:
        return {'installed': 0, 'errors': []}
    return {'installed': len(state.hooks), 'errors': list(state.errors)[-5:], 'hideCount': state.hide_count,
            'stats': dict(state.stats)}


def stop():
    state = _state
    if state is not None and state.thread_id:
        _user32.PostThreadMessageW(state.thread_id, 0x0012, 0, 0)   # WM_QUIT
