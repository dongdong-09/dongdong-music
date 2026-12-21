"""把 exe 版当成"别人的电脑"跑一遍: 清空 PATH 里的 Python, 看是不是真的自带运行时"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'build', 'dist', '冬冬音乐')
DEST = os.path.join(os.environ['TEMP'], 'dd-exe-run')
EXE = os.path.join(DEST, '冬冬音乐.exe')

shutil.rmtree(DEST, ignore_errors=True)
os.makedirs(DEST)
for item in os.listdir(SRC):
    s, d = os.path.join(SRC, item), os.path.join(DEST, item)
    shutil.copytree(s, d) if os.path.isdir(s) else shutil.copy2(s, d)
print(f'复制到干净目录: {DEST}')

env = {k: v for k, v in os.environ.items() if not k.upper().startswith('PYTHON')}
env['PATH'] = r'C:\Windows\System32;C:\Windows'     # 把 Python 相关路径全摘掉
env.pop('PYTHONHOME', None)
env['PYTHONIOENCODING'] = 'utf-8'
print('PATH =', env['PATH'])
print('PYTHON* 变量:', [k for k in os.environ if k.upper().startswith('PYTHON')] or '无')

t0 = time.time()
p = subprocess.Popen([EXE], cwd=DEST, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
port = None
for i in range(90):
    time.sleep(1)
    for cand in range(8765, 8776):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{cand}/api/health', timeout=0.6) as r:
                d = json.loads(r.read().decode())
            if d.get('ok'):
                port = cand
                break
        except Exception:
            continue
    if port:
        break
print(f'启动耗时 {time.time() - t0:.1f} 秒, 端口 {port}')
if not port:
    print('FAIL: exe 没起来')
    p.kill()
    sys.exit(1)

res = []


def check(name, ok, extra=''):
    res.append(ok)
    print(('  OK  ' if ok else ' FAIL ') + name + ('   ' + str(extra) if extra else ''))


def get(path, raw=False):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=20) as r:
        b = r.read()
    return b if raw else b.decode('utf-8', 'replace')


h = json.loads(get('/api/health'))
check('健康检查', h.get('ok') and h.get('sources', 0) > 40, f"musicdl={h.get('musicdl')} 音源={h.get('sources')} import_error={h.get('import_error')!r}")

about = json.loads(get('/api/about'))
rt = about.get('runtime') or {}
check('app_dir = exe 所在目录', os.path.normcase(rt.get('app_dir', '')) == os.path.normcase(DEST), rt.get('app_dir'))
check('save_dir = exe 目录\\下载', os.path.normcase(os.path.dirname(rt.get('save_dir', ''))) == os.path.normcase(DEST) and rt.get('save_dir', '').endswith('下载'), rt.get('save_dir'))
check('内置 Python 版本', bool(rt.get('python')), rt.get('python'))

html = get('/')
check('首页 HTML', '<html' in html.lower() and len(html) > 3000, f'{len(html)} 字节')
js = get('/web/app.js')
check('前端 app.js', len(js) > 50000 and 'paintRange' in js, f'{len(js)} 字节')
css = get('/web/style.css')
check('前端 style.css', 'var(--fw' in css, f'{len(css)} 字节')
ico = get('/favicon.ico', raw=True)
check('内置图标', len(ico) > 100, f'{len(ico)} 字节')

for src_name in ('NeteaseMusicClient', 'KugouMusicClient', 'MiguMusicClient'):
    try:
        d = json.loads(get(f'/api/search?kw=%E8%B5%B7%E9%A3%8E%E4%BA%86&srcs={src_name}&n=3'))
        n = sum(len(v) for v in (d.get('items') or d).values()) if isinstance(d.get('items') or d, dict) else len(d.get('items') or [])
        check(f'搜索 {src_name}', n > 0, f'{n} 条')
    except Exception as err:
        check(f'搜索 {src_name}', False, repr(err)[:90])

lib = json.loads(get('/api/library'))
check('本地曲库接口', isinstance(lib, dict), list(lib)[:4])
pl = json.loads(get('/api/pl'))
lists = pl.get('lists') if isinstance(pl, dict) else pl
check('歌单接口(喜欢内置)', any(x.get('id') == 'liked' and x.get('builtin') for x in lists),
      [(x.get('id'), x.get('name')) for x in lists])
cache = json.loads(get('/api/cache'))
check('缓存清理接口(6 类)', len(cache.get('items') or []) == 6,
      ' | '.join(f"{i['label']}={i['bytes']}" for i in (cache.get('items') or [])))
creq = urllib.request.Request(f'http://127.0.0.1:{port}/api/cache/clear', data=b'{"targets":[]}',
                              headers={'Content-Type': 'application/json'}, method='POST')
cres = json.loads(urllib.request.urlopen(creq, timeout=60).read().decode())
check('清理接口: 空选择什么都不动', cres.get('ok') and cres.get('freedFiles') == 0 and cres.get('freedBytes') == 0,
      f"freedFiles={cres.get('freedFiles')}")

# 后台挂起(托盘): exe 里 pystray + Pillow 都得真的能用
tray = json.loads(get('/api/tray'))
check('托盘和原生关闭保护在 exe 里都挂上了', tray.get('available') is True and tray.get('pystray') is True
      and tray.get('nativeGuard', {}).get('installed') == 2,
      f"available={tray.get('available')} nativeGuard={tray.get('nativeGuard')} error={tray.get('error')!r}")
for _ in range(40):                     # Edge 窗口起来要几秒, 先等它
    if json.loads(get('/api/tray')).get('windowOpen'):
        break
    time.sleep(1)
tray = json.loads(get('/api/tray'))
check('托盘状态: 窗口开着 + 默认驻留', tray.get('windowOpen') is True and tray.get('resident') is True,
      f"windowOpen={tray.get('windowOpen')} resident={tray.get('resident')}")
sreq = urllib.request.Request(f'http://127.0.0.1:{port}/api/tray/song',
                              data=json.dumps({'text': 'exe 验收 - 测试'}, ensure_ascii=False).encode('utf-8'),
                              headers={'Content-Type': 'application/json'}, method='POST')
json.loads(urllib.request.urlopen(sreq, timeout=20).read().decode())
check('托盘提示能跟着换正在播放', json.loads(get('/api/tray')).get('song') == 'exe 验收 - 测试')
areq = urllib.request.Request(f'http://127.0.0.1:{port}/api/tray/action', data=b'{"action":"suspend"}',
                              headers={'Content-Type': 'application/json'}, method='POST')
sres = json.loads(urllib.request.urlopen(areq, timeout=30).read().decode())
check('托盘隐藏窗口动作生效（页面留作后台播放）', sres.get('closed', 0) >= 1 and sres.get('hidden') is True,
      f"closed={sres.get('closed')} hidden={sres.get('hidden')}")
time.sleep(3)
tray2 = json.loads(get('/api/tray'))
check('关窗后窗口隐藏、进程仍挂在托盘里(pid 不变)',
      tray2.get('pid') == tray.get('pid') and tray2.get('available') is True and tray2.get('windowOpen') is False
      and tray2.get('windowHidden') is True,
      f"pid={tray2.get('pid')} windowOpen={tray2.get('windowOpen')} windowHidden={tray2.get('windowHidden')} available={tray2.get('available')}")
urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{port}/api/tray/action', data=b'{"action":"open"}',
                                              headers={'Content-Type': 'application/json'}, method='POST'), timeout=30).read()
back = False
for _ in range(40):
    time.sleep(1)
    try:
        tr = json.loads(get('/api/tray'))
        if tr.get('windowOpen') and not tr.get('windowHidden'):
            back = True
            break
    except Exception:
        pass
check('托盘又能把窗口叫回来', back)

log_path = os.path.join(DEST, 'runtime', 'app.log')
check('日志写在 exe 旁边', os.path.exists(log_path), log_path)
if os.path.exists(log_path):
    tail = open(log_path, encoding='utf-8', errors='replace').read()
    check('日志里有 serving on / 窗口已开', 'serving on' in tail and 'opened app window' in tail,
          [x for x in tail.splitlines() if 'serving on' in x or 'opened app window' in x][-2:])

browser = subprocess.run(['powershell', '-NoProfile', '-Command',
                          "(Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" | Where-Object { $_.CommandLine -like '*--app=http://127.0.0.1*' -and $_.CommandLine -notlike '*--type=*' } | Measure-Object).Count"],
                         capture_output=True, text=True, env=env)
check('播放器窗口已打开(Chromium --app)', browser.stdout.strip().isdigit() and int(browser.stdout.strip()) > 0, f'app 根进程 {browser.stdout.strip()}')

check('没有悄悄用系统的 Python', not os.path.exists(os.path.join(DEST, 'python.exe')) and 'pythoncore' not in env['PATH'])

# 停止: 先 shutdown 接口, 再用 exe --stop 验证第二次能重启
try:
    urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{port}/api/shutdown', data=b'', method='POST'), timeout=5).read()
except Exception:
    pass
time.sleep(3)
gone = True
try:
    urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=1.0).read()
    gone = False
except Exception:
    gone = True
check('shutdown 接口能关掉', gone, f'端口 {port} 还在响应={not gone}')

p2 = subprocess.Popen([EXE], cwd=DEST, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
port2 = None
for i in range(60):
    time.sleep(1)
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=0.6) as r:
            if b'"ok"' in r.read(200):
                port2 = port
                break
    except Exception:
        continue
check('第二次启动', port2 is not None, f'端口 {port2}')
r = subprocess.run([EXE, '--stop'], cwd=DEST, env=env, capture_output=True, text=True, timeout=30)
time.sleep(3)
alive = False
try:
    urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=0.8).read()
    alive = True
except Exception:
    alive = False
check('冬冬音乐.exe --stop 能关掉实例', r.returncode == 0 and not alive, f'退出码 {r.returncode} 还在跑={alive}')
for proc in (p, p2):
    try:
        proc.kill()
    except Exception:
        pass

print(f'\n{sum(res)}/{len(res)} 通过')
sys.exit(0 if all(res) else 1)
