"""验收 exe 版里的桌面歌词：不依赖系统 Python/Tk，真启子进程、真建悬浮窗、真加载 Haze。

用法：python tools\\test_exe_lyrics.py
使用独立端口 8785 和临时目录，不碰正在使用的音乐库；会短暂显示歌词窗用于截图验收。
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

# 截图和 GetWindowRect 用真实物理像素，避免测试进程 DPI 虚拟化把框截到别处。
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(APP_DIR, 'build', 'dist', '冬冬音乐')
DEST = os.path.join(os.environ['TEMP'], 'dd-exe-lyrics-run')
EXE = os.path.join(DEST, '冬冬音乐.exe')
BASE_PORT = 8785
WINDOW_TITLE = '冬冬桌面歌词'
results = []


def check(name, ok, extra=''):
    results.append(bool(ok))
    print(('  OK  ' if ok else ' FAIL ') + name + ('   ' + str(extra) if extra else ''), flush=True)


def get(path):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=12) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def post(path, payload):
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}',
                                 data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                                 headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def module_paths(pid):
    """列出歌词子进程已加载的 DLL，确认真的是包内 Haze 在工作而不是空有文件。"""
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.OpenProcess.restype = wt.HANDLE
    k32.CloseHandle.argtypes = [wt.HANDLE]
    psapi.EnumProcessModules.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p), wt.DWORD, ctypes.POINTER(wt.DWORD)]
    psapi.EnumProcessModules.restype = wt.BOOL
    psapi.GetModuleFileNameExW.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.LPWSTR, wt.DWORD]
    psapi.GetModuleFileNameExW.restype = wt.DWORD
    h = k32.OpenProcess(0x0410, False, int(pid))
    if not h:
        return []
    try:
        arr = (ctypes.c_void_p * 2048)()
        needed = wt.DWORD()
        if not psapi.EnumProcessModules(h, arr, ctypes.sizeof(arr), ctypes.byref(needed)):
            return []
        out = []
        for i in range(min(needed.value // ctypes.sizeof(ctypes.c_void_p), len(arr))):
            buf = ctypes.create_unicode_buffer(1024)
            if psapi.GetModuleFileNameExW(h, arr[i], buf, len(buf)):
                out.append(buf.value)
        return out
    finally:
        k32.CloseHandle(h)


shutil.rmtree(DEST, ignore_errors=True)
shutil.copytree(SRC, DEST)
print(f'复制 exe 发行目录到干净临时目录: {DEST}', flush=True)

# 像另一台没装 Python 的 Windows 一样启动；只保留系统 DLL 搜索路径。
env = {k: v for k, v in os.environ.items() if not k.upper().startswith('PYTHON')}
env['PATH'] = r'C:\Windows\System32;C:\Windows'
env['PYTHONIOENCODING'] = 'utf-8'
p = subprocess.Popen([EXE, '--no-window', '--no-tray', f'--port={BASE_PORT}'],
                     cwd=DEST, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
port = None
t0 = time.time()
try:
    for _ in range(80):
        time.sleep(1)
        if p.poll() is not None:
            break
        for cand in range(BASE_PORT, BASE_PORT + 20):
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{cand}/api/health', timeout=.5) as r:
                    d = json.loads(r.read().decode('utf-8'))
                if d.get('ok'):
                    port = cand
                    break
            except Exception:
                pass
        if port:
            break
    check('无 Python 环境启动独立 exe', port is not None, f'{time.time() - t0:.1f} 秒，端口 {port}')
    if not port:
        raise RuntimeError('exe 未启动，无法继续桌面歌词验收')

    st0 = get('/api/desktop-lyrics/status')
    check('初始桌面歌词关闭', st0.get('ok') and not st0.get('active') and not st0.get('wanted'), st0)

    on = post('/api/desktop-lyrics/toggle', {'on': True})
    st = {}
    for _ in range(35):
        st = get('/api/desktop-lyrics/status')
        if st.get('active') and st.get('pid'):
            break
        time.sleep(.5)
    check('API 开启歌词，exe 内 worker 进程存活', st.get('active') and st.get('pid', 0) > 0 and not st.get('error'), st)
    worker_pid = int(st.get('pid') or 0)

    log_path = os.path.join(DEST, 'runtime', 'desktop_lyrics.log')
    log_text = ''
    worker_hwnd = 0
    for _ in range(30):
        if os.path.exists(log_path):
            log_text = open(log_path, encoding='utf-8', errors='replace').read()
            m = re.search(r'desktop lyrics worker pid=(\d+) hwnd=(\d+)', log_text)
            if m:
                worker_pid, worker_hwnd = int(m.group(1)), int(m.group(2))
                break
        time.sleep(.4)
    u = ctypes.windll.user32
    check('Tk 真正创建了原生歌词窗', bool(worker_hwnd and u.IsWindow(worker_hwnd)), f'pid={worker_pid} hwnd={worker_hwnd}')
    check('歌词窗可见', bool(worker_hwnd and u.IsWindowVisible(worker_hwnd)))
    check('worker 路径来自这个 exe 发行目录', os.path.normcase(os.path.abspath(os.path.join(DEST, '冬冬音乐.exe'))) in [os.path.normcase(x) for x in module_paths(worker_pid)],
          next((x for x in module_paths(worker_pid) if x.lower().endswith('.exe')), ''))

    # 推一首带时间戳的假播放快照，走它真正的轮询/渲染链路。
    sync = post('/api/desktop-lyrics/sync', {
        'title': '冬冬音乐 exe 验收', 'artist': '打包后的桌面歌词', 'status': 'playing', 'playing': True,
        'time': 5.2, 'duration': 128.0,
        'lines': [{'t': 0.0, 'text': '把喜欢的歌，放在桌面正中。'}, {'t': 4.6, 'text': '逐字亮起，跟着旋律走。'},
                  {'t': 9.0, 'text': '冬冬音乐 · 桌面歌词 exe 版'}]})
    time.sleep(2.2)
    st = get('/api/desktop-lyrics/status')
    check('同步歌词后 worker 仍存活', sync.get('ok') and st.get('active') and not st.get('error'))
    log_text = open(log_path, encoding='utf-8', errors='replace').read() if os.path.exists(log_path) else ''
    check('渲染链路无异常栈', 'Traceback' not in log_text and 'failed:' not in log_text)

    if worker_hwnd and u.IsWindow(worker_hwnd):
        r = wt.RECT()
        if u.GetWindowRect(worker_hwnd, ctypes.byref(r)):
            try:
                from PIL import ImageGrab
                os.makedirs(os.path.join(APP_DIR, 'build'), exist_ok=True)
                ImageGrab.grab(bbox=(r.left, r.top, r.right + 1, r.bottom + 1), all_screens=True).save(
                    os.path.join(APP_DIR, 'build', 'exe-lyrics-solid-验收.png'))
            except Exception as err:
                print('  note: screenshot skipped:', repr(err))

    # 切到毛玻璃：workers 必须从包内 _MEIPASS/vendor/haze 真加载 haze.dll。
    cfg = post('/api/desktop-lyrics/config', {'style': 'glass', 'theme': 1, 'opacity': 92})
    check('切到毛玻璃样式', cfg.get('ok') and cfg.get('style') == 'glass', cfg.get('error') or cfg.get('style'))
    haze_loaded = False
    loaded = []
    for _ in range(30):
        time.sleep(.35)
        loaded = module_paths(worker_pid)
        if any(x.replace('/', '\\').lower().endswith(r'\vendor\haze\haze.dll') for x in loaded):
            haze_loaded = True
            break
        if not get('/api/desktop-lyrics/status').get('active'):
            break
    st = get('/api/desktop-lyrics/status')
    check('毛玻璃 worker 存活且无错误', st.get('active') and not st.get('error'), st.get('error') or '')
    check('worker 已加载包内 Haze DLL', haze_loaded, next((x for x in loaded if 'haze' in x.lower()), '未找到'))
    time.sleep(1.6)
    log_text = open(log_path, encoding='utf-8', errors='replace').read() if os.path.exists(log_path) else ''
    check('毛玻璃渲染无异常栈', 'Traceback' not in log_text and 'failed:' not in log_text)
    if worker_hwnd and u.IsWindow(worker_hwnd):
        r = wt.RECT()
        if u.GetWindowRect(worker_hwnd, ctypes.byref(r)):
            try:
                from PIL import ImageGrab
                ImageGrab.grab(bbox=(r.left, r.top, r.right + 1, r.bottom + 1), all_screens=True).save(
                    os.path.join(APP_DIR, 'build', 'exe-lyrics-glass-验收.png'))
            except Exception as err:
                print('  note: screenshot skipped:', repr(err))

    off = post('/api/desktop-lyrics/toggle', {'on': False})
    for _ in range(15):
        st = get('/api/desktop-lyrics/status')
        if not st.get('active'):
            break
        time.sleep(.3)
    check('关闭歌词后 worker 退出、窗口销毁', off.get('ok') and not st.get('active') and not (worker_hwnd and u.IsWindow(worker_hwnd)), st.get('error') or '')
finally:
    if port:
        try:
            post('/api/shutdown', {})
        except Exception:
            pass
    try:
        p.wait(timeout=6)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass
    # 只清本次复制出来的固定临时目录。
    time.sleep(.8)
    shutil.rmtree(DEST, ignore_errors=True)

print(f'\n{sum(results)}/{len(results)} 通过', flush=True)
sys.exit(0 if results and all(results) else 1)
