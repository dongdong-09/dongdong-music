#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""网页壁纸下的液态玻璃：真实安装壁纸 + 隔离副本 + 真实 Chromium 窗口验收。

    python -X utf8 tools\\test_web_glass.py
    python -X utf8 tools\\test_web_glass.py --exe   # 验收刚打出来的 build\\dist 本地 EXE

只在 %TEMP% 的隔离副本里运行，不读/写用户 config.json，不碰 8765 服务，
不修改 Wallpaper Engine 的壁纸文件。验证三件事：
1. 网页壁纸由浏览器原生 backdrop-filter 实测模糊，不是只有磨砂参数却没有像素变化；
2. 卡片里的背景会跟着网页动画实时变化，且卸掉 GPU 镜片后没有残留黑画布；
3. 切回静态图片时 liquidGL 折射镜片正常重建。
"""
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / 'build'
COPY = ('app.py', 'online_go.py', 'desktop_lyrics.py', 'window_guard.py', 'we_pkg.py', 'performance_probe.py', 'icon.ico', 'CHANGELOG.md')
LOOK = {
    'accent': 265, 'glass': 31, 'frost': 22, 'wave': True, 'motion': True,
    'bg_kind': 'wallpaper', 'bg_image': '', 'bg_dim': 0, 'bg_blur': 0, 'bg_fit': 'cover',
    'we_mode': 'pick', 'we_pick': '',
    'viz_on': False, 'viz_color': 'theme', 'viz_c1': '#ff5c8a', 'viz_c2': '#8b5cf6',
    'viz_h': 16, 'viz_gain': 120, 'viz_alpha': 85,
}


def free_port():
    # 避开系统动态端口段：这台机器上个别动态回环端口会被防火墙静默丢包，绑定成功≠能连。
    for port in range(43000, 45000):
        with socket.socket() as s:
            try:
                s.bind(('127.0.0.1', port))
                return port
            except OSError:
                continue
    raise RuntimeError('找不到空闲的固定测试端口')


def request_json(port, path, body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data,
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=90) as r:
        return json.loads(r.read().decode('utf-8'))


def edge_gradient(img, box):
    """ROI 内相邻像素的最大/平均通道差；锐利条纹大，高斯模糊后很小。"""
    x0, y0, x1, y1 = map(int, box)
    rgb = img.crop((x0, y0, x1, y1)).convert('RGB')
    w, h = rgb.size
    data = rgb.tobytes()
    strongest = total = 0
    for y in range(h):
        row = y * w
        for x in range(w - 1):
            i = 3 * (row + x)
            a, b = data[i:i + 3], data[i + 3:i + 6]
            d = max(abs(a[c] - b[c]) for c in range(3))
            strongest = max(strongest, d)
            total += d
    return {'max': strongest, 'mean': round(total / max(1, (w - 1) * h), 2)}


def image_difference(a, b, box):
    from PIL import ImageChops, ImageStat
    diff = ImageChops.difference(a.crop(box), b.crop(box))
    return round(sum(ImageStat.Stat(diff).mean) / 3, 2)


def main():
    from PIL import Image
    from playwright.sync_api import sync_playwright
    BUILD.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix='dd-webglass-test-'))
    exe_mode = '--exe' in sys.argv
    if exe_mode:
        dist = ROOT / 'build' / 'dist' / '冬冬音乐'
        if not (dist / '冬冬音乐.exe').is_file():
            raise RuntimeError('找不到本地 EXE，请先运行 python tools\\make_exe.py --no-zip')
        for item in dist.iterdir():
            shutil.copytree(item, tmp / item.name) if item.is_dir() else shutil.copy2(item, tmp / item.name)
    else:
        (tmp / '下载').mkdir()
        for name in COPY:
            shutil.copy2(ROOT / name, tmp / name)
        for name in ('web', 'vendor'):
            shutil.copytree(ROOT / name, tmp / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    cfg = {'save_dir': str(tmp / '下载'), 'suspend_to_tray': False, 'frameless': True,
           'update_check': False, 'appearance': dict(LOOK)}
    (tmp / 'config.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')
    port = free_port()
    cmd = ([str(tmp / '冬冬音乐.exe')] if exe_mode else [sys.executable, '-X', 'utf8', str(tmp / 'app.py')]) + ['--no-window', '--no-tray', f'--port={port}']
    proc = subprocess.Popen(cmd,
                            cwd=tmp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    pw = ctx = None
    errors = []
    try:
        for _ in range(120):
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=0.8) as r:
                    if json.loads(r.read().decode('utf-8')).get('ok') and proc.poll() is None:
                        break
            except Exception:
                if proc.poll() is not None:
                    raise RuntimeError(f'隔离服务已退出（exit {proc.returncode}）')
            time.sleep(.25)
        else:
            raise RuntimeError('隔离服务没有启动')
        info = request_json(port, '/api/wallpaper')
        web = next((w for w in info.get('items', []) if w.get('kind') == 'web' and w.get('dir')), None)
        if not web:
            print('SKIP：这台机器没有安装可选的网页壁纸，未运行浏览器验收。')
            return
        web_path = str(Path(web['dir']) / 'index.html')
        request_json(port, '/api/config', {'appearance': {'bg_kind': 'wallpaper', 'we_mode': 'pick', 'we_pick': web_path}})
        print(('本地 EXE' if exe_mode else '源码隔离副本') + ' · 隔离壁纸：', web.get('title') or web.get('name') or Path(web['dir']).name, flush=True)
        if exe_mode:
            about = request_json(port, '/api/about')
            assert about.get('version') == '1.4.2', about.get('version')
            assert b'lgSetWebWallpaper' in urllib.request.urlopen(f'http://127.0.0.1:{port}/web/app.js', timeout=15).read()
            assert b'body.web-wallpaper canvas[data-liquid-ignore]' in urllib.request.urlopen(f'http://127.0.0.1:{port}/web/style.css', timeout=15).read()
            print('EXE 版本与内置前端：', about.get('version'), '含网页壁纸 CSS-only 修复', flush=True)

        chromium = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Google/Chrome/Application/chrome.exe'
        pw = sync_playwright().start()
        ctx = pw.chromium.launch_persistent_context(str(tmp / 'profile'), headless=False,
            executable_path=str(chromium) if chromium.is_file() else None,
            args=[f'--app=http://127.0.0.1:{port}/', '--window-size=1440,1000', '--window-position=40,40',
                  '--no-first-run', '--no-default-browser-check', '--disable-features=Translate,CalculateNativeWinOcclusion',
                  '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding', '--disable-background-timer-throttling',
                  '--disable-extensions', '--disable-component-extensions-with-background-pages',
                  '--disable-default-apps', '--disable-sync', '--disable-background-networking',
                  '--disable-component-update', '--no-service-autorun', '--metrics-recording-only',
                  '--no-pings', '--disable-domain-reliability', '--disable-breakpad', '--process-per-site'])
        page = next((p for p in ctx.pages if p.url.startswith(f'http://127.0.0.1:{port}')), ctx.pages[0])
        page.on('pageerror', lambda e: errors.append('pageerror: ' + str(e)[:300]))
        page.on('console', lambda m: errors.append('console.error: ' + m.text[:300]) if m.type == 'error' else None)
        page.wait_for_load_state('domcontentloaded', timeout=30000)
        page.wait_for_function("() => typeof S !== 'undefined' && S.inited && S.look.glass === 31", timeout=60000)
        page.wait_for_function("() => document.body.classList.contains('web-wallpaper') && document.querySelector('#bgPic iframe')", timeout=30000)
        time.sleep(3)

        web_state = page.evaluate("""(() => { const t=document.querySelector('.view:not(.hidden) .topic');
          const g=document.querySelector('.sidebar.glass'), p=document.querySelector('footer.player.glass');
          const bd=e=>getComputedStyle(e).backdropFilter;
          return {body:document.body.className, suspended:lgWebCssOnly, lenses:lgMap.size,
            renderer:!!window.__liquidGLRenderer__, lgCanvases:document.querySelectorAll('canvas[data-liquid-ignore]').length,
            liquidOn:document.body.classList.contains('liquid-on'), topicBd:bd(t), sidebarBd:bd(g), playerBd:bd(p),
            cssBlur:getComputedStyle(document.documentElement).getPropertyValue('--glass-blur').trim(),
            iframeVisibility:getComputedStyle(document.querySelector('#bgPic iframe')).visibility}; })()""")
        print('网页壁纸态：', web_state, flush=True)
        assert web_state['suspended'] and 'web-wallpaper' in web_state['body']
        assert web_state['lenses'] == 0 and not web_state['renderer'] and web_state['lgCanvases'] == 0 and not web_state['liquidOn']
        for key in ('topicBd', 'sidebarBd', 'playerBd'):
            assert web_state[key].startswith('blur(5.6') and 'saturate(1.05)' in web_state[key], (key, web_state[key])
        assert web_state['iframeVisibility'] == 'visible'
        page.screenshot(path=str(BUILD / 'web-wallpaper-glass-real.png'))

        # 高对比、本身在移动的网页：若卡片只是低清静帧或遮了一块 Petri 快照，下面的梯度/帧差不可能成立。
        synth = """<!doctype html><meta charset=utf-8><style>
          html,body{margin:0;width:100%;height:100%;overflow:hidden}
          body{background:repeating-linear-gradient(90deg,#ff296d 0 42px,#f5fbff 42px 68px,#16c8ff 68px 104px,#101020 104px 132px);background-size:132px 100%;animation:pan 2.4s linear infinite alternate}
          @keyframes pan{from{background-position:0 0}to{background-position:132px 0}}
          .ring{position:absolute;left:56%;top:12%;width:34vw;height:34vw;border-radius:50%;background:radial-gradient(circle at 34% 32%,#fff 0 5%,#ffe35a 5.5% 18%,#ff3d9e 18.5% 38%,#6d35ff 39% 62%,#07112c 63%);animation:orbit 2s ease-in-out infinite alternate}
          @keyframes orbit{from{transform:translate(-2vw,0) rotate(0)}to{transform:translate(3vw,7vh) rotate(16deg)}}
          .bar{position:absolute;right:2%;bottom:5%;width:44vw;height:28vh;background:repeating-linear-gradient(135deg,#fff 0 14px,#111a35 14px 30px);border-radius:3vw;transform:rotate(-9deg)}
          h1{position:absolute;left:5%;bottom:6%;margin:0;color:white;font:900 108px/1 Arial;text-shadow:0 4px 0 #000}
        </style><div class=ring></div><div class=bar></div><h1>WEB WALLPAPER</h1>"""
        page.evaluate("""(html) => new Promise((resolve, reject) => {
          const f=document.querySelector('#bgPic iframe'); const timer=setTimeout(()=>reject(new Error('srcdoc timeout')),8000);
          f.addEventListener('load',()=>{clearTimeout(timer);resolve(true)},{once:true}); f.srcdoc=html;
        })""", synth)
        time.sleep(.8)
        rects = page.evaluate("""(() => { const rs=[...document.querySelectorAll('.view:not(.hidden) .topic')].map(e=>e.getBoundingClientRect()).filter(r=>r.width>100).sort((a,b)=>a.top-b.top||a.left-b.left);
          const a=rs[0], row2=rs.find(r=>r.top>a.bottom+2); const p=r=>({l:Math.round(r.left),t:Math.round(r.top),r:Math.round(r.right),b:Math.round(r.bottom)});
          return {card:p(a),next:p(row2)}; })()""")
        a = rects['card']
        inside = (a['l'] + round((a['r'] - a['l']) * .59), a['t'] + 12, a['r'] - 12, a['b'] - 12)
        raw = (a['l'], a['b'] + 3, a['r'], rects['next']['t'] - 3)
        frosted_img = Image.open(io.BytesIO(page.screenshot())).convert('RGB')
        time.sleep(.48)
        later_img = Image.open(io.BytesIO(page.screenshot())).convert('RGB')
        frosted = edge_gradient(frosted_img, inside)
        raw_edges = edge_gradient(frosted_img, raw)
        live_diff = image_difference(frosted_img, later_img, inside)
        raw_live_diff = image_difference(frosted_img, later_img, raw)
        print('高对比测试：卡片内梯度', frosted, '相邻原背景梯度', raw_edges, '动画', .48, '秒前后卡片内像素差', live_diff, '原背景差', raw_live_diff, flush=True)
        assert raw_edges['max'] >= 120 and raw_edges['mean'] >= 3, raw_edges
        assert frosted['max'] <= max(30, raw_edges['max'] * .3) and frosted['mean'] < raw_edges['mean'] * .6, frosted
        assert live_diff >= 1.0 and raw_live_diff >= 1.0, (live_diff, raw_live_diff)
        frosted_img.save(BUILD / 'web-wallpaper-glass-frosted.png')

        # 阴性对照：只在内存关掉 CSS 模糊，同样的区域必须立刻露出锐利条纹，证明上面的低梯度来自真实光学模糊。
        control = page.add_style_tag(content='.view .topic{backdrop-filter:none!important;-webkit-backdrop-filter:none!important}')
        time.sleep(.12)
        no_blur_img = Image.open(io.BytesIO(page.screenshot())).convert('RGB')
        unblurred = edge_gradient(no_blur_img, inside)
        no_blur_img.save(BUILD / 'web-wallpaper-glass-control.png')
        control.evaluate('(e) => e.remove()')
        print('阴性对照：关闭原生模糊后卡片内梯度', unblurred, flush=True)
        # 对照图里的卡片仍有半透明主题罩色，平均差会随条纹相位小幅浮动；
        # 关键看高频边缘是否重新出现：模糊态最大渐变只有个位数，无模糊时是几十。
        assert unblurred['max'] >= max(20, frosted['max'] * 2.5), (unblurred, frosted)

        # 切回静态图片，liquidGL 应完整重建；不能修好网页壁纸后把图片/视频壁纸的折射弄丢。
        # 图片只放在临时目录，运行时 applyLook(..., false) 不写 config。
        img_path = tmp / 'switch-static.png'
        im = Image.new('RGB', (1600, 900))
        pix = im.load()
        for y in range(900):
            for x in range(1600):
                pix[x, y] = ((x * 255 // 1600), (y * 255 // 900), (90 + ((x // 80 + y // 80) % 2) * 125))
        im.save(img_path)
        page.evaluate("(p) => applyLook({bg_kind:'image',bg_image:p}, false)", str(img_path))
        page.wait_for_function("() => !document.body.classList.contains('web-wallpaper') && document.querySelector('#bgPic img') && lgMap.size > 0", timeout=30000)
        page.wait_for_function("() => { const r=window.__liquidGLRenderer__; return r && r.hasTexture && r.staticSnapshotCanvas && window.__lgSyncCheck().worstDelta < 1; }", timeout=30000)
        static_state = page.evaluate("""(() => { const r=window.__liquidGLRenderer__; return {body:document.body.className,lenses:lgMap.size,worst:window.__lgSyncCheck().worstDelta,
          renderer:!!r,texture:[r.textureWidth,r.textureHeight],liquidOn:document.body.classList.contains('liquid-on'),lgCanvases:document.querySelectorAll('canvas[data-liquid-ignore]').length}; })()""")
        print('切回静态图片：', static_state, flush=True)
        assert static_state['renderer'] is True and static_state['lenses'] > 0 and static_state['worst'] < 1
        assert static_state['liquidOn'] and static_state['lgCanvases'] > 0 and 'web-wallpaper' not in static_state['body']
        page.screenshot(path=str(BUILD / 'web-wallpaper-glass-switched-image.png'))

        page.evaluate("(p) => applyLook({bg_kind:'wallpaper',we_mode:'pick',we_pick:p}, false)", web_path)
        page.wait_for_function("() => document.body.classList.contains('web-wallpaper') && lgMap.size === 0 && !window.__liquidGLRenderer__", timeout=30000)
        time.sleep(1)
        back = page.evaluate("""({body:document.body.className,lenses:lgMap.size,renderer:!!window.__liquidGLRenderer__,lgCanvases:document.querySelectorAll('canvas[data-liquid-ignore]').length,bd:getComputedStyle(document.querySelector('.topic')).backdropFilter})""")
        print('再切回网页壁纸：', back, flush=True)
        assert back['lenses'] == 0 and not back['renderer'] and back['lgCanvases'] == 0 and back['bd'].startswith('blur(5.6')
        assert not errors, errors
        print('PASS：网页壁纸实时模糊、动态响应、无残留画布、静态图片模式恢复，全部通过。')
    finally:
        try:
            if ctx:
                ctx.close()
        finally:
            if pw:
                pw.stop()
            try:
                urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{port}/api/shutdown', method='POST'), timeout=3).read()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
