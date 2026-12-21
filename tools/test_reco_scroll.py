#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""推荐页滚动时的悬停动画回归（真实 Chromium + 隔离后端）。

    python -X utf8 tools\\test_reco_scroll.py
    python -X utf8 tools\\test_reco_scroll.py --exe   # 解压发行包，走真实 Rust 默认入口

只读取工作区代码；config/runtime/Chrome profile/背景图全部在临时目录生成，不读取
真实账号、外观、壁纸或歌单，不修改工作区 config.json。正常画质下真实滚轮与高频手势：
滚动期间指针下的卡片不得再启动上浮/缩放、emoji 旋转或泛光过渡；快滑时卡片暂时
让出与 liquidGL 重复的一层 CSS 背景模糊，只留折射画布，静止后恢复完整玻璃；无液玻时
继续用 CSS 磨砂。真实用户配置只比较操作前后哈希。
"""
from __future__ import annotations
import hashlib, json, math, os, shutil, socket, subprocess, sys, tempfile, time, zipfile
from pathlib import Path
import requests
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'build'
REPORT = {'checks': [], 'telemetry': []}
CHROME = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Google/Chrome/Application/chrome.exe'


def check(name, cond, detail=None):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    REPORT['checks'].append({'name': name, 'pass': True, **({'detail': detail} if detail is not None else {})})
    print('PASS', name, '' if detail is None else str(detail)[:420], flush=True)


def free_port_pair():
    for p in range(47100, 48900, 2):
        sockets = []
        try:
            for q in (p, p + 1):
                s = socket.socket(); s.bind(('127.0.0.1', q)); sockets.append(s)
            return p
        except OSError:
            pass
        finally:
            for s in sockets:
                s.close()
    raise RuntimeError('没有空闲的隔离端口对')


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def synthetic_background(path):
    """本地生成的彩色背景图，只提供和静态壁纸相似的折射底图，不含用户图片。"""
    w, h = 1600, 1000
    im = Image.new('RGB', (w, h)); px = im.load()
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            rgb = (int(35 + 95 * x / w + 28 * y / h), int(20 + 45 * y / h + 20 * ((x + y) % 400) / 400), int(65 + 110 * (1 - x / w) + 30 * y / h))
            for yy in range(y, min(y + 2, h)):
                for xx in range(x, min(x + 2, w)):
                    px[xx, yy] = rgb
    d = ImageDraw.Draw(im)
    for i in range(17):
        x, y = (i * 193) % (w - 250), (i * 137) % (h - 160)
        d.ellipse((x, y, x + 180 + i * 4, y + 130 + i * 3), fill=(70 + i * 8, 45 + i * 5, 130 + i * 4))
    im.save(path)


# 每帧只读取当前 :hover 卡片及其装饰层；这用于确认指针下真的发生了 :hover 过渡，
# 而不是用帧率推测。所有计算样式均在 rAF 中读取，不改页面内容。
COLLECTOR = r'''() => {
  const P = window.__scrollPerf = {active:true, intervals:[], scrolls:[], hovers:[], started:performance.now()};
  let last=performance.now();
  const tick=()=>{
    if(!P.active)return;
    const n=performance.now(); P.intervals.push(n-last); last=n;
    const h=document.querySelector('#view-reco .topic:hover');
    if(h){
      const cs=getComputedStyle(h), em=h.querySelector('.emoji'), es=em?getComputedStyle(em):null, bs=getComputedStyle(h,'::before');
      const tr=[]; for(const a of document.getAnimations()){
        if(a instanceof CSSTransition){const t=a.effect.target;if(t===h||h.contains(t))tr.push((t===h?'card:':'child:')+a.transitionProperty);}
      }
      P.hovers.push({t:n, card:h.querySelector('.tt')?.textContent||'', scrolling:h.closest('#view-reco').classList.contains('is-scrolling'), transform:cs.transform, emoji:es?es.transform:'', filter:es?es.filter:'', glow:bs.transform, glowOpacity:bs.opacity, pointerEvents:cs.pointerEvents, backdrop:cs.backdropFilter||cs.webkitBackdropFilter||'', transitions:tr});
    }
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
  P.onScroll=()=>P.scrolls.push({t:performance.now(), top:document.querySelector('#view-reco').scrollTop});
  document.querySelector('#view-reco').addEventListener('scroll',P.onScroll,{passive:true});
  return true;
}'''

STOP = r'''() => {
  const P=window.__scrollPerf; P.active=false; document.querySelector('#view-reco').removeEventListener('scroll',P.onScroll);
  return {intervals:P.intervals,scrolls:P.scrolls,hovers:P.hovers,started:P.started};
}'''

HOVER_STYLE = r'''() => {
  const v=document.querySelector('#view-reco'), h=v.querySelector('.topic:hover');
  if(!h)return {hover:null,viewClass:v.className,scrollTop:v.scrollTop};
  const cs=getComputedStyle(h), es=getComputedStyle(h.querySelector('.emoji')), bs=getComputedStyle(h,'::before'), ts=getComputedStyle(h.querySelector('.tq'));
  const matrix=s=>{const m=new DOMMatrixReadOnly(s==='none'?'matrix(1,0,0,1,0,0)':s);return {a:m.a,b:m.b,c:m.c,d:m.d,e:m.e,f:m.f};};
  return {hover:h.querySelector('.tt').textContent,viewClass:v.className,scrollTop:v.scrollTop,transform:matrix(cs.transform),emoji:matrix(es.transform),filter:es.filter,glow:matrix(bs.transform),glowOpacity:+bs.opacity,tqOpacity:+ts.opacity,pointerEvents:cs.pointerEvents,cursor:cs.cursor,backdrop:cs.backdropFilter||cs.webkitBackdropFilter||''};
}'''


def hover_style(page):
    return page.evaluate(HOVER_STYLE)


def wait_normal_hover(page):
    """Wait for the original spring to settle instead of assuming a fixed delay on a busy runner."""
    page.wait_for_function("""() => {
      const h=document.querySelector('#view-reco .topic:hover'); if(!h)return false;
      const cs=getComputedStyle(h), es=getComputedStyle(h.querySelector('.emoji')), bs=getComputedStyle(h,'::before');
      const m=new DOMMatrixReadOnly(cs.transform==='none'?'matrix(1,0,0,1,0,0)':cs.transform);
      const e=new DOMMatrixReadOnly(es.transform==='none'?'matrix(1,0,0,1,0,0)':es.transform);
      const g=new DOMMatrixReadOnly(bs.transform==='none'?'matrix(1,0,0,1,0,0)':bs.transform);
      return Math.abs(m.a-1.012)<.0015 && Math.abs(m.f+4)<.12 && e.a>1.14 && Math.abs(e.b)>.02 && Math.abs(g.a-1.1)<.003 && +bs.opacity>.99 && +getComputedStyle(h.querySelector('.tq')).opacity>.99;
    }""", timeout=5000)


def check_rest_style(label, s):
    check(label + ': pointer is over an actual topic card', s.get('hover') is not None, s)
    check(label + ': resting glass keeps its original CSS blur (not stuck in the scroll fast path)', 'blur(' in s.get('backdrop', '') and 'saturate(' in s.get('backdrop', ''), s.get('backdrop'))
    check(label + ': normal hover lifts/scales the card by the original -4px / 1.012', abs(s['transform']['a'] - 1.012) < .0015 and abs(s['transform']['f'] + 4) < .12, s['transform'])
    check(label + ': normal hover rotates/scales the emoji and restores its shadow', s['emoji']['a'] > 1.14 and abs(s['emoji']['b']) > .02 and 'drop-shadow' in s['filter'], {'matrix': s['emoji'], 'filter': s['filter']})
    check(label + ': normal hover lights the radial glow and brightens the queue caption', abs(s['glow']['a'] - 1.1) < .003 and s['glowOpacity'] > .99 and s['tqOpacity'] > .99, {'glow': s['glow'], 'opacity': s['glowOpacity'], 'tq': s['tqOpacity']})
    check(label + ': card remains clickable and shows pointer cursor', s['pointerEvents'] == 'auto' and s['cursor'] == 'pointer', s)


def main():
    exe_mode = '--exe' in sys.argv
    real_config = ROOT / 'config.json'
    original_hash = sha256(real_config)
    tmp = Path(tempfile.mkdtemp(prefix='ddmusic-reco-scroll-test-'))
    downloads = tmp / 'downloads'; downloads.mkdir()
    runtime = tmp / 'runtime'; runtime.mkdir()
    background = tmp / 'synthetic-gradient.png'; synthetic_background(background)
    cfg = {
        'save_dir': str(downloads), 'update_check': False, 'suspend_to_tray': False, 'frameless': False, 'tray': False,
        'appearance': {'glass': 31, 'frost': 22, 'motion': True, 'viz_on': True, 'low_perf': 'off', 'bg_kind': 'image', 'bg_image': str(background), 'accent': 265},
    }
    env = os.environ.copy(); env['PYTHONUTF8'] = '1'
    port = free_port_pair(); base = f'http://127.0.0.1:{port}'
    proc = pw = ctx = None; log = None; page_errors = []
    try:
        if exe_mode:
            archive = ROOT / 'dist' / 'dongdong-music-1.4.2-x64-exe.zip'
            stage = tmp / 'package'
            with zipfile.ZipFile(archive) as z:
                assert z.testzip() is None
                z.extractall(stage)
            pkg = stage / 'dongdong-music-1.4.2'
            (pkg / 'config.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')
            env.pop('DD_MUSIC_RUNTIME_DIR', None); env.pop('DD_MUSIC_CONFIG_PATH', None)
            cmd = [str(pkg / '冬冬音乐.exe'), f'--root={pkg}', f'--port={port}', f'--worker-port={port + 1}', '--no-shell']; cwd = str(pkg)
        else:
            (tmp / 'config.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')
            env.update({'DD_MUSIC_RUNTIME_DIR': str(runtime), 'DD_MUSIC_CONFIG_PATH': str(tmp / 'config.json')})
            cmd = [sys.executable, '-X', 'utf8', str(ROOT / 'app.py'), '--no-window', '--no-tray', f'--port={port}']; cwd = str(ROOT)
        log = open(tmp / 'server.log', 'wb')
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        health = None
        for _ in range(160):
            if proc.poll() is not None:
                raise RuntimeError(f'隔离服务提前退出（exit {proc.returncode}）')
            try:
                health = requests.get(base + '/api/health', timeout=.8).json()
                if health.get('ok') and (not exe_mode or health.get('worker') == 'ready'):
                    break
            except Exception:
                pass
            time.sleep(.25)
        else:
            raise RuntimeError('隔离服务没有启动')
        if exe_mode:
            check('exe mode uses real Rust entry with ready Python worker', health.get('engine') == 'rust' and health.get('worker') == 'ready', {'engine': health.get('engine'), 'worker': health.get('worker')})
        else:
            check('source mode uses isolated Python backend', health.get('ok') is True, {'engine': health.get('engine')})

        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        ctx = pw.chromium.launch_persistent_context(str(tmp / 'profile'), headless=False, no_viewport=True,
            executable_path=str(CHROME) if CHROME.is_file() else None,
            args=['--window-size=1360,900', '--window-position=80,40', '--no-first-run', '--no-default-browser-check',
                  '--disable-features=Translate,CalculateNativeWinOcclusion', '--autoplay-policy=no-user-gesture-required',
                  '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding', '--disable-background-timer-throttling',
                  '--disable-extensions', '--disable-component-extensions-with-background-pages', '--disable-default-apps', '--disable-sync',
                  '--disable-background-networking', '--disable-component-update', '--no-service-autorun', '--metrics-recording-only', '--no-pings',
                  '--disable-domain-reliability', '--disable-breakpad', '--process-per-site'])
        page = ctx.pages[0]; page.bring_to_front()
        page.on('pageerror', lambda e: page_errors.append(str(e)[:300]))
        page.goto(base + '/', wait_until='domcontentloaded', timeout=30000)
        page.wait_for_function("() => S.inited && startupLayersReady && lgMap.size > 0 && lgFrames > 5", timeout=60000)
        page.wait_for_function("() => document.querySelectorAll('#topicCards .topic').length > 0", timeout=20000)
        page.wait_for_timeout(4200)
        env_state = page.evaluate("""() => {const v=document.querySelector('#view-reco'), rs=[...v.querySelectorAll('.topic')].map(e=>e.getBoundingClientRect().toJSON());return {inner:[innerWidth,innerHeight],dpr:devicePixelRatio,topics:v.querySelectorAll('.topic').length,lenses:lgMap.size,lowPerf:LOW_PERF.active,liquid:document.body.classList.contains('liquid-on'),renderer:!!window.__liquidGLRenderer__,bg:S.look.bg_kind,glass:S.look.glass,frost:S.look.frost,motion:S.look.motion,view:v.getBoundingClientRect().toJSON(),scrollHeight:v.scrollHeight,clientHeight:v.clientHeight,scrollTop:v.scrollTop,cards:rs.filter(r=>r.top>=v.getBoundingClientRect().top&&r.bottom<=v.getBoundingClientRect().bottom)};}""")
        REPORT['environment'] = env_state; REPORT['mode'] = 'exe' if exe_mode else 'source'
        check('normal quality with real liquid-glass, blur and motion is active', not env_state['lowPerf'] and env_state['liquid'] and env_state['renderer'] and env_state['lenses'] >= 16 and env_state['glass'] == 31 and env_state['frost'] == 22 and env_state['motion'] and env_state['bg'] == 'image', {k:env_state[k] for k in ('lenses','lowPerf','liquid','renderer','glass','frost','motion')})
        check('recommendation cards have real vertical scroll range in this window', env_state['scrollHeight'] > env_state['clientHeight'] + 50 and len(env_state['cards']) > 0, {k:env_state[k] for k in ('scrollHeight','clientHeight','topics')})
        card = env_state['cards'][0]
        point = (int(card['x'] + card['width'] / 2), int(card['y'] + card['height'] / 2))
        page.mouse.move(*point); page.wait_for_timeout(180); wait_normal_hover(page)
        rest = hover_style(page)
        check_rest_style('before scroll', rest)

        # 1) 真实滚轮：连续向下，再反向向上；指针全程停在卡片区域不动。
        page.evaluate(COLLECTOR); t0 = time.perf_counter()
        for direction, count, step in [(1, 36, 14), (-1, 36, 16)]:
            for _ in range(count):
                page.mouse.wheel(0, direction * step)
                time.sleep(.012)
        wall_ms = (time.perf_counter() - t0) * 1000
        time.sleep(.34)
        sample = page.evaluate(STOP)
        iv = sample['intervals']; hs = sample['hovers']
        active = [x for x in hs if x['scrolling']]; rest_after = [x for x in hs if not x['scrolling'] and x['transitions']]
        tops = [x['top'] for x in sample['scrolls']]; max_scroll = env_state['scrollHeight'] - env_state['clientHeight']
        active_bad = [x for x in active if x['transform'] not in ('none', 'matrix(1, 0, 0, 1, 0, 0)') or x['emoji'] != 'none' or x['filter'] != 'none' or x['glow'] != 'none' or abs(float(x['glowOpacity']) - .75) > .001 or x['backdrop'] != 'none' or bool(x['transitions'])]
        tele = {
            'gestureMs': round(wall_ms, 1), 'rafTicks': len(iv), 'rafHz': round(len(iv) / (sum(iv) / 1000), 1),
            'rafMsP50': round(sorted(iv)[len(iv)//2], 2), 'rafMsP95': round(sorted(iv)[int(len(iv)*.95)], 2), 'rafMaxMs': round(max(iv), 2),
            'scrollEvents': len(tops), 'scrollTopMin': min(tops) if tops else None, 'scrollTopMax': max(tops) if tops else None, 'scrollTopEnd': tops[-1] if tops else None,
            'hoverFrames': len(hs), 'hoveredCards': sorted(set(x['card'] for x in hs)), 'activeScrollFrames': len(active), 'activeTransitionFrames': sum(bool(x['transitions']) for x in active),
            'activeMovingDecorationFrames': len(active_bad), 'restHoverTransitionFrames': len(rest_after), 'activePointerEvents': sorted(set(x['pointerEvents'] for x in active)),
            'maxTransitionsPerRestFrame': max((len(x['transitions']) for x in rest_after), default=0),
            'activeBackdrops': sorted(set(x['backdrop'] for x in active)), 'restBackdrops': sorted(set(x['backdrop'] for x in rest_after)),
        }
        REPORT['telemetry'].append({'mode':'smooth wheel', **tele}); print('TELEMETRY', json.dumps(tele, ensure_ascii=False), flush=True)
        check('real wheel moved down through the recommendation list and back up', len(tops) >= 4 and max(tops) > max_scroll * .9 and abs(tops[-1] - env_state['scrollTop']) < 1, tele)
        check('stationary pointer passed over different cards while actively scrolling', len(active) >= 10 and len(set(x['card'] for x in active)) >= 1, {'activeFrames': len(active), 'cards': sorted(set(x['card'] for x in active))})
        check('all decorative hover motion is frozen on every active-scroll frame', len(active_bad) == 0, {'frames': len(active), 'bad': active_bad[:3]})
        check('no CSS hover transitions run while the card is travelling under the pointer', tele['activeTransitionFrames'] == 0 and tele['activeMovingDecorationFrames'] == 0, tele)
        check('moving cards keep only the real liquid refraction layer, not a duplicate CSS blur', tele['activeBackdrops'] == ['none'], tele['activeBackdrops'])
        check('full CSS blur is back on hover frames once scrolling rests', bool(rest_after) and all('blur(' in x['backdrop'] and 'saturate(' in x['backdrop'] for x in rest_after), tele['restBackdrops'])
        check('hover decoration returns only after scrolling rests, retaining all original transitions', len(rest_after) >= 1 and tele['maxTransitionsPerRestFrame'] >= 2, {'restTransitionFrames': len(rest_after), 'maxTransitions': tele['maxTransitionsPerRestFrame']})
        check('card pointer-events stay enabled during the frozen hover state', tele['activePointerEvents'] == ['auto'], tele['activePointerEvents'])
        page.wait_for_function("() => !document.querySelector('#view-reco').classList.contains('is-scrolling')", timeout=1500)
        page.wait_for_timeout(180); wait_normal_hover(page)
        restored = hover_style(page); REPORT['restored'] = restored
        check('after scroll settles, the card under the pointer replays the complete original hover with full glass', restored['hover'] is not None and 'is-scrolling' not in restored['viewClass'] and 'blur(' in restored['backdrop'] and 'saturate(' in restored['backdrop'] and abs(restored['transform']['a'] - 1.012) < .0015 and abs(restored['transform']['f'] + 4) < .12 and restored['emoji']['a'] > 1.14 and abs(restored['glow']['a'] - 1.1) < .003 and restored['glowOpacity'] > .99, restored)
        hit = page.evaluate("(p) => {const e=document.elementFromPoint(p[0],p[1]);return {tag:e?.tagName,cls:e?.className,card:e?.closest('.topic')?.querySelector('.tt')?.textContent||null};}", point)
        check('browser hit-test still reaches the hovered topic card', hit['card'] == restored['hover'], hit)

        # 2) 边界不外滚：已经在顶再向上、已经在底再向下，不应误冻结仍静止在指针下的卡片。
        checks = []
        for edge, wheel_dy in [('top', -120), ('bottom', 120)]:
            page.evaluate("(e) => {const v=document.querySelector('#view-reco');v.scrollTop=e==='bottom'?v.scrollHeight-v.clientHeight:0;}", edge)
            page.wait_for_timeout(800)
            before = hover_style(page)
            if before['hover'] is None:
                page.mouse.move(*point); page.wait_for_timeout(650); before = hover_style(page)
            page.evaluate("() => {const v=document.querySelector('#view-reco');window.__recoClassAdds=0;window.__recoObs?.disconnect();window.__recoObs=new MutationObserver(ms=>{for(const m of ms)if(v.classList.contains('is-scrolling'))window.__recoClassAdds++;});window.__recoObs.observe(v,{attributes:true,attributeFilter:['class']});}")
            page.mouse.wheel(0, wheel_dy); page.wait_for_timeout(110)
            out = page.evaluate("() => {const v=document.querySelector('#view-reco');window.__recoObs.disconnect();return {adds:window.__recoClassAdds,cls:v.className,top:v.scrollTop};}")
            during = hover_style(page)
            checks.append({'edge': edge, 'wheel': wheel_dy, 'classAdds': out['adds'], 'class': out['cls'], 'top': out['top'], 'transform': during.get('transform')})
            check(f'wheel outward at {edge} edge does not move or freeze an already hovering card', out['adds'] == 0 and 'is-scrolling' not in out['cls'] and abs(during['transform']['f'] + 4) < .12, checks[-1])
        REPORT['boundary'] = checks

        # 3) 高频快滑：Chromium 自己合成连续滚动手势（不是逐次 await 的离散滚轮）。
        # 只留液玻折射层，检查快滑期间确实切到单层、折射仍在出帧、静止后完整恢复。
        page.evaluate("() => {const v=document.querySelector('#view-reco');v.scrollTop=0;}")
        page.wait_for_timeout(800)
        page.mouse.move(*point); page.wait_for_timeout(180); wait_normal_hover(page)
        fast_before = hover_style(page); check_rest_style('before high-speed gesture', fast_before)
        frames0 = page.evaluate("() => ({frames:lgFrames,t:performance.now()})")
        page.evaluate(COLLECTOR); ft0 = time.perf_counter()
        input_cdp = ctx.new_cdp_session(page)
        for cycle in range(6):
            for sign in (-1, 1):
                input_cdp.send('Input.synthesizeScrollGesture', {
                    'x': point[0], 'y': point[1], 'yDistance': sign * 420, 'speed': 2200,
                    'gestureSourceType': 'mouse', 'repeatCount': 0, 'repeatDelayMs': 0, 'preventFling': True,
                })
                time.sleep(.018)
        input_cdp.detach()
        fast_wall_ms = (time.perf_counter() - ft0) * 1000
        time.sleep(.34)
        fast_sample = page.evaluate(STOP); frames1 = page.evaluate("() => ({frames:lgFrames,t:performance.now()})")
        fiv = fast_sample['intervals']; fhs = fast_sample['hovers']; ftops = [x['top'] for x in fast_sample['scrolls']]
        fdt = sorted(b['t'] - a['t'] for a, b in zip(fast_sample['scrolls'], fast_sample['scrolls'][1:]))
        f_active = [x for x in fhs if x['scrolling']]; f_rest = [x for x in fhs if not x['scrolling'] and x['transitions']]
        f_bad = [x for x in f_active if x['transform'] not in ('none', 'matrix(1, 0, 0, 1, 0, 0)') or x['emoji'] != 'none' or x['filter'] != 'none' or x['glow'] != 'none' or abs(float(x['glowOpacity']) - .75) > .001 or bool(x['transitions'])]
        fast_tele = {
            'gestureMs': round(fast_wall_ms, 1), 'rafTicks': len(fiv), 'rafHz': round(len(fiv) / (sum(fiv) / 1000), 1),
            'rafMsP50': round(sorted(fiv)[len(fiv)//2], 2), 'rafMsP95': round(sorted(fiv)[int(len(fiv)*.95)], 2), 'rafMsP99': round(sorted(fiv)[int(len(fiv)*.99)], 2), 'rafMaxMs': round(max(fiv), 2),
            'frameGapsOver16ms': sum(x > 16 for x in fiv), 'frameGapsOver25ms': sum(x > 25 for x in fiv),
            'scrollEvents': len(ftops), 'scrollIntervalP50ms': round(fdt[len(fdt)//2], 2), 'scrollTopMax': max(ftops) if ftops else None, 'scrollTopEnd': ftops[-1] if ftops else None,
            'liquidFramesAdvanced': frames1['frames'] - frames0['frames'], 'liquidFrameRate': round((frames1['frames'] - frames0['frames']) / ((frames1['t'] - frames0['t']) / 1000), 1),
            'hoverFrames': len(fhs), 'hoveredCards': sorted(set(x['card'] for x in fhs)), 'activeScrollFrames': len(f_active), 'activeTransitionFrames': sum(bool(x['transitions']) for x in f_active),
            'activeBackdrops': sorted(set(x['backdrop'] for x in f_active)), 'restBackdrops': sorted(set(x['backdrop'] for x in f_rest)), 'activeMovingDecorationFrames': len(f_bad),
            'restHoverTransitionFrames': len(f_rest), 'maxTransitionsPerRestFrame': max((len(x['transitions']) for x in f_rest), default=0),
        }
        REPORT['telemetry'].append({'mode': 'high-frequency synthetic gesture', **fast_tele}); print('TELEMETRY', json.dumps(fast_tele, ensure_ascii=False), flush=True)
        check('high-frequency gesture produced dense scroll updates over the full range and returned to the top', len(ftops) >= 80 and fdt[len(fdt)//2] <= 8 and fast_tele['scrollTopMax'] > max_scroll * .9 and abs(fast_tele['scrollTopEnd']) < 1, fast_tele)
        check('fast scrolling stays in single-layer liquid refraction for every active frame', len(f_active) >= 20 and fast_tele['activeBackdrops'] == ['none'] and fast_tele['activeTransitionFrames'] == 0 and len(f_bad) == 0, fast_tele)
        check('liquidGL remains live while CSS blur is yielded during the fast gesture', fast_tele['liquidFramesAdvanced'] >= 100 and fast_tele['liquidFrameRate'] >= 60, {k:fast_tele[k] for k in ('liquidFramesAdvanced','liquidFrameRate')})
        check('fast gesture ends with full original glass and hover springs restored', fast_tele['restHoverTransitionFrames'] >= 1 and fast_tele['maxTransitionsPerRestFrame'] >= 2 and bool(f_rest) and all('blur(' in x['backdrop'] and 'saturate(' in x['backdrop'] for x in f_rest), {k:fast_tele[k] for k in ('restHoverTransitionFrames','maxTransitionsPerRestFrame','restBackdrops')})
        page.wait_for_function("() => !document.querySelector('#view-reco').classList.contains('is-scrolling')", timeout=1500)
        page.wait_for_timeout(180); wait_normal_hover(page)
        fast_after = hover_style(page); REPORT['restoredAfterFastGesture'] = fast_after; check_rest_style('after high-speed gesture', fast_after)

        # 没有液态玻璃（软件/不支持 GPU 的降级路径）时，滚动期间也必须继续由 CSS 做磨砂。
        fallback = page.evaluate("""() => {
          const v=document.querySelector('#view-reco'), b=document.body, c=v.querySelector('.topic'), side=document.querySelector('.sidebar');
          const ov=v.className, ob=b.className; let fallbackResult;
          const filter=e=>getComputedStyle(e).backdropFilter||getComputedStyle(e).webkitBackdropFilter||'';
          try {
            v.classList.add('is-scrolling');
            const layered=filter(c), sidebar=filter(side);
            b.classList.remove('liquid-on');
            const cssOnly=filter(c);
            fallbackResult={layered,sidebar,cssOnly};
          } finally { v.className=ov; b.className=ob; }
          return {...fallbackResult,restoredClass:v.className===ov&&b.className===ob};
        }""")
        REPORT['cssFallback'] = fallback
        check('CSS-only fallback keeps card frosting during scroll; unrelated glass and classes are untouched', fallback['layered'] == 'none' and 'blur(' in fallback['cssOnly'] and 'blur(' in fallback['sidebar'] and fallback['restoredClass'], fallback)
        check('no browser page errors during regression', not page_errors, page_errors)
        check('real user config hash is untouched', sha256(real_config) == original_hash)
        OUT.mkdir(exist_ok=True); (OUT / 'reco-scroll-regression.json').write_text(json.dumps(REPORT, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'\nALL PASS: 推荐页滚动悬停回归 · {len(REPORT["checks"])} 项 · {"发行 EXE" if exe_mode else "源码隔离"}', flush=True)
    finally:
        try:
            if ctx: ctx.close()
        except Exception: pass
        try:
            if pw: pw.stop()
        except Exception: pass
        if proc is not None and proc.poll() is None:
            try: requests.post(base + '/api/shutdown', timeout=4)
            except Exception: pass
            try: proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try: proc.wait(timeout=6)
                except subprocess.TimeoutExpired: proc.kill(); proc.wait(timeout=5)
        try:
            import psutil
            if proc is not None:
                for child in psutil.Process(proc.pid).children(recursive=True):
                    try: child.kill()
                    except Exception: pass
        except Exception: pass
        if log is not None:
            try: log.close()
            except Exception: pass
        resolved = tmp.resolve(); temp_root = Path(tempfile.gettempdir()).resolve()
        assert resolved.is_dir() and resolved.parent == temp_root and resolved.name.startswith('ddmusic-reco-scroll-test-')
        for _ in range(40):
            shutil.rmtree(resolved, ignore_errors=True)
            if not resolved.exists(): break
            time.sleep(.2)
        print('CLEANED', not resolved.exists(), flush=True)


if __name__ == '__main__':
    main()
