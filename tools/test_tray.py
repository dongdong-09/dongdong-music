"""后台挂起(任务栏托盘)验收

覆盖:
  1) 托盘可用 / 状态接口字段
  2) 窗口开着时"打开窗口"不会再开一个(只是叫到前面)
  3) 关窗 -> 进程仍活着(pid 不变、托盘还在) -> 再从托盘开回来
  4) 驻留开关: suspend_to_tray=true 时空闲不退出(隔离副本, --idle-seconds=12)
  5) 关掉驻留后, 同样的空闲时间会退出(老行为)
  6) --no-tray 时不挂托盘, 状态接口如实上报
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

PY = os.environ.get('DD_PY') or sys.executable or 'python'   # 别写死本机用户名/路径(分享包里会带出去)
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = 'http://127.0.0.1:8765'
ok = []


def check(name, good, extra=''):
    ok.append(bool(good))
    print(('  OK  ' if good else ' FAIL ') + name + (f'   {extra}' if extra else ''))


def api(path, timeout=30):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def post(path, obj=None, timeout=60):
    req = urllib.request.Request(BASE + path, data=json.dumps(obj or {}).encode(),
                                 headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def app_windows():
    """数一下有几个"冬冬音乐"播放器窗口(用 user32, 和 app.py 同一套判据)"""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    out = []

    def cb(hwnd, _):
        if not u.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(hwnd, cls, 128)
        if 'Chrome_WidgetWin' not in cls.value:
            return True
        buf = ctypes.create_unicode_buffer(512)
        u.GetWindowTextW(hwnd, buf, 512)
        if '冬冬音乐' in buf.value:
            out.append(hwnd)
        return True

    u.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(cb), 0)
    return out


def wait_for(fn, seconds=25, step=1.0):
    t0 = time.time()
    while time.time() - t0 < seconds:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


print('=== 正在运行的实例 ===')
t = api('/api/tray')
check('托盘可用', t.get('available'), f"pystray={t.get('pystray')} error={t.get('error')!r}")
check('状态接口字段齐全', all(k in t for k in ('available', 'resident', 'windowOpen', 'song', 'pid', 'idleLimit')),
      f"idleLimit={t.get('idleLimit')}s windowOpen={t.get('windowOpen')}")
pid0 = t['pid']

print('=== 窗口开着时点"打开窗口" ===')
n0 = len(app_windows())
r = post('/api/tray/action', {'action': 'open'})
time.sleep(4)
n1 = len(app_windows())
check('没有多开窗口', n1 <= max(1, n0), f'{n0} -> {n1}')
check('窗口还在', n1 >= 1)

print('=== 报告正在播放(托盘提示用) ===')
post('/api/tray/song', {'text': '测试歌 - 测试歌手'})
check('状态接口能看到正在播放', api('/api/tray')['song'] == '测试歌 - 测试歌手')

print('=== 关掉窗口 -> 进程留在托盘 ===')
r = post('/api/tray/action', {'action': 'suspend'})
check('关窗动作生效', r.get('closed', 0) >= 1, f"closed={r['closed']}")
check('窗口真的没了', wait_for(lambda: len(app_windows()) == 0, 10))
time.sleep(2)
t2 = api('/api/tray')
check('进程还活着(pid 没变)', t2['pid'] == pid0, f"pid={t2['pid']}")
check('托盘还在', t2['available'])
check('状态显示窗口关着', t2['windowOpen'] is False)
check('日志写了继续挂起', '进程继续挂起' in open(os.path.join(APP, 'runtime', 'app.log'), encoding='utf-8', errors='replace').read()[-4000:])

print('=== 从托盘开回来 ===')
post('/api/tray/action', {'action': 'open'})
check('窗口回来了', wait_for(lambda: len(app_windows()) >= 1, 30), f'窗数={len(app_windows())}')

print('=== 驻留开关(隔离副本, 空闲 12 秒) ===')
TMP = os.path.join(os.environ['TEMP'], 'dd-tray-test')
shutil.rmtree(TMP, ignore_errors=True)
os.makedirs(TMP)
for name in ('app.py', 'config.json', 'requirements.txt'):
    shutil.copy2(os.path.join(APP, name), os.path.join(TMP, name))
shutil.copytree(os.path.join(APP, 'web'), os.path.join(TMP, 'web'))
shutil.copy2(os.path.join(APP, 'icon.ico'), os.path.join(TMP, 'icon.ico'))
env = {k: v for k, v in os.environ.items() if not k.startswith('PYTHON')}
env['PATH'] = r'C:\Windows\System32;C:\Windows'


def copy_port(cfg_extra=None, extra_args=()):
    cfg = json.load(open(os.path.join(TMP, 'config.json'), encoding='utf-8-sig'))
    cfg.update(cfg_extra or {})
    json.dump(cfg, open(os.path.join(TMP, 'config.json'), 'w', encoding='utf-8'), ensure_ascii=False)


copy_port({'suspend_to_tray': True, 'save_dir': os.path.join(TMP, '下载')})
p = subprocess.Popen([PY, os.path.join(TMP, 'app.py'), '--no-window', '--idle-seconds=12', '--port=8766'],
                     cwd=TMP, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.CREATE_NO_WINDOW)
port = None
for _ in range(45):
    time.sleep(1)
    for cand in range(8766, 8772):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{cand}/api/tray', timeout=0.6) as resp:
                if b'"ok"' in resp.read(200):
                    port = cand
                    break
        except Exception:
            continue
    if port:
        break
check('副本起得来', bool(port), f'port={port}')
if port:
    tb = json.loads(urllib.request.urlopen(f'http://127.0.0.1:{port}/api/tray', timeout=10).read().decode())
    check('副本: 托盘已挂', tb['available'])
    check('副本: idleLimit 认了参数', tb['idleLimit'] == 12, f"{tb['idleLimit']}")
    time.sleep(22)
    alive = p.poll() is None
    check('驻留开着: 空闲 22 秒也不退出', alive, f'exit={p.poll()}')
    if alive:
        try:
            urllib.request.urlopen(f'http://127.0.0.1:{port}/api/tray', timeout=5).read()
            check('驻留中接口照常响应', True)
        except Exception as e:
            check('驻留中接口照常响应', False, str(e))
        req = urllib.request.Request(f'http://127.0.0.1:{port}/api/config',
                                     data=json.dumps({'suspend_to_tray': False}).encode(),
                                     headers={'Content-Type': 'application/json'}, method='POST')
        urllib.request.urlopen(req, timeout=10).read()
        time.sleep(1)
        # 让 watchdog 重新计一次空闲: 再等一轮
        urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=5).read()
        check('关掉驻留后: 空闲超时会自己退出', wait_for(lambda: p.poll() is not None, 45, 2.0),
              f'exit={p.poll()}')
    else:
        check('关掉驻留后: 空闲超时会自己退出', False, '前面就已经退了')
try:
    p.kill()
except Exception:
    pass

print('=== 带 --no-tray 的副本 ===')
p2 = subprocess.Popen([PY, os.path.join(TMP, 'app.py'), '--no-window', '--no-tray', '--idle-seconds=10', '--port=8768'],
                      cwd=TMP, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      creationflags=subprocess.CREATE_NO_WINDOW)
port2 = None
for _ in range(45):
    time.sleep(1)
    for cand in range(8768, 8774):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{cand}/api/tray', timeout=0.6) as resp:
                if b'"ok"' in resp.read(300):
                    port2 = cand
                    break
        except Exception:
            continue
    if port2:
        break
if port2:
    t3 = json.loads(urllib.request.urlopen(f'http://127.0.0.1:{port2}/api/tray', timeout=10).read().decode())
    check('--no-tray: 如实上报没有托盘', t3['available'] is False and t3['pystray'] is True,
          f"available={t3['available']}")
    check('--no-tray: 空闲到点仍然会退出(老行为)', wait_for(lambda: p2.poll() is not None, 45, 2.0),
          f'exit={p2.poll()}')
else:
    check('--no-tray 副本起得来', False)
try:
    p2.kill()
except Exception:
    pass
shutil.rmtree(TMP, ignore_errors=True)

print(f'\n{sum(ok)}/{len(ok)} 通过')
sys.exit(0 if all(ok) else 1)
