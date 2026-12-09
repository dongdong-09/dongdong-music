/**
 * 玻璃状态体检 v2(CDP + 干净 profile, 跟应用窗口同样的 --app 参数)。
 *
 * 取样区必须选**没有文字、也没有元素自身渐变**的地方 —— 侧栏中下部那片空白玻璃:
 * 它在镜片里, 底下就是整张壁纸, 所以"玻璃里到底显示的是什么"能直接量出来。
 * 卡片不行: 卡片有自己的渐变和标题文字, 高频能量全被文字盖住(上一版就栽在这)。
 *
 *   [1] rAF 节流检查: 后台窗口 rAF 会被 Chromium 节流, 那时库的渲染循环根本不跑,
 *       量出来全是假象, 所以先 bringToFront 再判断。
 *   [2] 镜片状态: 底图(#bgBlur)有没有糊、糊多少、平均亮度多少、镜片 tint 现在是什么。
 *   [3] 玻璃里的底图**有没有在动**(视频壁纸时应当一直在变)。
 *   [3b] 玻璃里显示的**是不是**那张糊图: 屏幕裁剪 vs 糊图同区域。
 *   [4] 整窗截图, 用眼睛看。
 *   [5] 滚轮真实滚动时的帧时间(把"卡顿"量化)。
 *   [6] 页面里把壁纸换成纯暗/纯亮(不碰用户的 config.json), 看亮度自适应跟不跟。
 *   [7] 模糊质量: 玻璃区 vs 裸露壁纸区的高频能量(比值 = 到底糊了多少)。
 *
 * 用法: node tools/probe_glass_state.mjs [url]
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PY = 'C:\\Users\\wzq07\\AppData\\Local\\Python\\pythoncore-3.15-64\\python.exe';
const URL_ = process.argv[2] || 'http://127.0.0.1:8765/';
const PORT = 9350;
const PROFILE = path.join(process.env.TEMP || os.tmpdir(), 'dd-glass-state');
const OUT = path.join(process.env.TEMP || os.tmpdir(), 'dd-glass-shots');
fs.mkdirSync(OUT, { recursive: true });
const sleep = ms => new Promise(r => setTimeout(r, ms));

fs.rmSync(PROFILE, { recursive: true, force: true });
const edge = spawn(EDGE, [`--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  `--app=${URL_}`, '--window-size=1360,900', '--no-first-run', '--no-default-browser-check',
  '--disable-features=Translate'], { stdio: 'ignore' });

let ws, seq = 0; const pending = new Map();
const send = (m, p = {}) => new Promise((res, rej) => { const id = ++seq; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method: m, params: p })); });
const evaluate = async e => {
  const r = await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
  return r.result.value;
};
const shot = async (clip, name) => {
  const r = await send('Page.captureScreenshot', clip ? { clip } : {});
  const f = path.join(OUT, name);
  fs.writeFileSync(f, Buffer.from(r.data, 'base64'));
  return f;
};
const py = (script, ...args) => new Promise(res => {
  const p = spawn(PY, ['-W', 'ignore', '-X', 'utf8', path.join(process.cwd(), 'tools', script), ...args], { stdio: ['ignore', 'pipe', 'pipe'] });
  let s = ''; p.stdout.on('data', c => s += c); p.stderr.on('data', c => s += c);
  p.on('close', () => res(s.trim().replace(/\s+/g, ' ')));
});
const hfOf = async f => {
  const out = await py('grain_metric.py', f);
  const m = out.match(/高频能量\s+([\d.]+)/);
  return m ? +m[1] : out;
};
const rafFps = async ms => evaluate(`new Promise(r => { let n = 0; const t0 = performance.now();
  const f = () => { n++; if (performance.now() - t0 < ${ms}) requestAnimationFrame(f); else r(Math.round(n * 1000 / (performance.now() - t0))); };
  requestAnimationFrame(f); })`);

const region = async (cssSel, dx, dy, w, h) => JSON.parse(await evaluate(`(() => {
  const el = document.querySelector(${JSON.stringify(cssSel)}); if (!el) return 'null';
  const b = el.getBoundingClientRect();
  return JSON.stringify({ x: Math.round(b.x + ${dx}), y: Math.round(b.y + ${dy}), width: ${w}, height: ${h}, scale: 1 });
})()`));

try {
  let target = null;
  for (let i = 0; i < 40 && !target; i++) {
    await sleep(500);
    try { target = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find(t => t.type === 'page' && t.webSocketDebuggerUrl); } catch { }
  }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); } };
  await send('Runtime.enable'); await send('Page.enable');
  await send('Emulation.setFocusEmulationEnabled', { enabled: true });
  for (let i = 0; i < 60; i++) { try { if (await evaluate("document.querySelectorAll('.nav-item').length >= 7")) break; } catch { } await sleep(500); }
  await send('Page.bringToFront');
  await sleep(1500);
  // 关键: 后台窗口 rAF 会被节流(实测 0 fps), 那时库的渲染循环和底图循环都不跑, 量什么都是假的。
  // 先确认 rAF 真的在跑, 不行就一直置前; 实在不行就明说这次数据不可信。
  let fps = 0;
  for (let i = 0; i < 12; i++) {
    fps = await rafFps(500);
    if (fps >= 20) break;
    try { await send('Page.bringToFront'); } catch { }
    await sleep(900);
  }
  console.log(`[1] rAF 帧率 ${fps} fps` + (fps < 20 ? '   ✗ 窗口被节流, 本次数据不可信!' : '   ✓ 窗口在前台, 数据可信'));
  await sleep(800);

  console.log('[0] 等壁纸就位(WE 视频要读文件 + 解码, 给足时间)');
  for (let i = 0; i < 40; i++) { try { if (await evaluate("!!document.querySelector('#bgPic video, #bgPic img')")) break; } catch { } await sleep(500); }
  await sleep(1800);
  console.log('   壁纸: ' + await evaluate("(() => { const v = document.querySelector('#bgPic video'); const im = document.querySelector('#bgPic img'); return v ? 'video ' + v.videoWidth + 'x' + v.videoHeight + ' paused=' + v.paused : (im ? 'img ' + im.naturalWidth + 'x' + im.naturalHeight : 'none'); })()"));

  console.log('[1] rAF 帧率(见上)');

  console.log('[2] 镜片与底图状态');
  const st = JSON.parse(await evaluate(`(() => {
    const R = window.__liquidGLRenderer__;
    const tints = R && R.lenses ? [...R.lenses].map(l => l && l.options && l.options.tint).filter(Boolean) : [];
    return JSON.stringify({
      canvases: document.querySelectorAll('canvas').length,
      bgBlur: window.__bgBlurProbe ? window.__bgBlurProbe() : null,
      dbg: window.__lgDebug ? __lgDebug() : null,
      lensCount: tints.length, tints: [...new Set(tints)],
    });
  })()`));
  console.log('   bgBlur: ' + JSON.stringify(st.bgBlur));
  console.log('   dbg(下标10=有效模糊 11=糊图档 12=尺寸 13=采样目标 14=分辨率): ' + JSON.stringify(st.dbg));
  console.log('   镜片 tint(' + st.lensCount + ' 个): ' + JSON.stringify(st.tints));

  const clip = await region('#view-reco .topic', 20, 180, 160, 100);   // 第一张主题卡片的空白处(有玻璃、没有文字)
  console.log('   取样区(侧栏空白玻璃): ' + JSON.stringify(clip));

  console.log('[3] 玻璃里的底图有没有在动');
  const A = await shot(clip, 'g-a.png');
  await sleep(1600);
  const B = await shot(clip, 'g-b.png');
  console.log('   玻璃区 1.6s 差分: ' + await py('img_diff.py', A, B));

  console.log('[3b] 玻璃里显示的到底是不是那张糊图');
  const regionPng = await evaluate(`(() => {
    const c = document.querySelector('#bgBlur'); if (!c) return null;
    const t = document.createElement('canvas'); t.width = ${clip.width}; t.height = ${clip.height};
    t.getContext('2d').drawImage(c, ${clip.x}, ${clip.y}, ${clip.width}, ${clip.height}, 0, 0, ${clip.width}, ${clip.height});
    return t.toDataURL('image/png');
  })()`);
  if (regionPng) {
    const cf = path.join(OUT, 'g-conv.png');
    fs.writeFileSync(cf, Buffer.from(regionPng.split(',')[1], 'base64'));
    console.log(`   屏幕玻璃区高频 ${await hfOf(A)}   糊图同区域高频 ${await hfOf(cf)}   两图差分: ${await py('img_diff.py', A, cf)}`);
  }

  console.log('[7] 模糊质量: 玻璃区 vs 同一块原始壁纸(在页面里按 cover 比例重画一张参考图, 不含任何界面)');
  const refPng = await evaluate(`(() => {
    const src = document.querySelector('#bgPic img, #bgPic video'); if (!src) return null;
    const iw = src.naturalWidth || src.videoWidth, ih = src.naturalHeight || src.videoHeight;
    if (!iw) return null;
    const vw = innerWidth, vh = innerHeight, k = Math.max(vw / iw, vh / ih);
    const dw = iw * k, dh = ih * k, ox = (vw - dw) / 2, oy = (vh - dh) / 2;
    const t = document.createElement('canvas'); t.width = ${clip.width}; t.height = ${clip.height};
    t.getContext('2d').drawImage(src, ox - ${clip.x}, oy - ${clip.y}, dw, dh);
    return t.toDataURL('image/png');
  })()`);
  if (refPng) {
    const rf = path.join(OUT, 'g-ref.png');
    fs.writeFileSync(rf, Buffer.from(refPng.split(',')[1], 'base64'));
    const gHf = await hfOf(A), rHf = await hfOf(rf);
    console.log(`   玻璃区高频 ${gHf}   原始壁纸同区域高频 ${rHf}   比值 ${typeof gHf === 'number' && typeof rHf === 'number' && rHf ? (gHf / rHf).toFixed(3) : '?'}   (越小 = 糊得越透)`);
  } else { console.log('   ! 拿不到壁纸源'); }

  console.log('[4] 整窗截图: ' + await shot(null, 'g-full.png'));

  console.log('[5] 滚轮真实滚动时帧时间');
  const perf = await evaluate(`new Promise(async r => { r('见下'); })`);
  const sp = await send('Runtime.evaluate', {
    expression: `new Promise(r => {
      const deltas = []; let prev = performance.now(); let n = 0;
      const step = () => { const t = performance.now(); deltas.push(t - prev); prev = t; n++;
        if (n < 70) requestAnimationFrame(step);
        else { deltas.sort((a,b)=>a-b);
          r(JSON.stringify({ 帧数: deltas.length, 中位: +deltas[Math.floor(deltas.length/2)].toFixed(1),
            p95: +deltas[Math.floor(deltas.length*0.95)].toFixed(1), 最差: +deltas[deltas.length-1].toFixed(1),
            超过33ms: deltas.filter(d => d > 33).length })); } };
      requestAnimationFrame(step);
    })`, awaitPromise: true, returnByValue: true,
  });
  // 一边滚一边量: 用真实滚轮事件打在主内容区
  const scrollPromise = (async () => {
    for (let i = 0; i < 70; i++) {
      await send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: 1100, y: 700, deltaX: 0, deltaY: 140, modifiers: 0 });
      await sleep(3);
    }
  })();
  const res = await send('Runtime.evaluate', {
    expression: `new Promise(r => { const deltas = []; let prev = performance.now(); let n = 0;
      const step = () => { const t = performance.now(); deltas.push(t - prev); prev = t; n++;
        if (n < 70) requestAnimationFrame(step);
        else { deltas.sort((a,b)=>a-b);
          r(JSON.stringify({ 帧数: deltas.length, 中位: +deltas[Math.floor(deltas.length/2)].toFixed(1),
            p95: +deltas[Math.floor(deltas.length*0.95)].toFixed(1), 最差: +deltas[deltas.length-1].toFixed(1),
            超过33ms: deltas.filter(d => d > 33).length })); } };
      requestAnimationFrame(step); })`, awaitPromise: true, returnByValue: true,
  });
  await scrollPromise;
  console.log('   滚动中帧时间: ' + res.result.value);
  const scrolled = await evaluate(`JSON.stringify([document.scrollingElement, ...[...document.querySelectorAll('*')].filter(e => e.scrollTop > 0)]
    .map(e => e && (e.tagName + '.' + String(e.className || '').split(' ')[0] + '=' + e.scrollTop)))`);
  console.log('   滚动位移(证明真的滚了): ' + scrolled);

  console.log('[6] 换底图 / 亮度自适应(只改页面里 img.src)');
  const snapshot = async () => JSON.parse(await evaluate(`JSON.stringify({
    blur: window.__bgBlurProbe ? window.__bgBlurProbe() : null,
    tints: (() => { const R = window.__liquidGLRenderer__;
      return R && R.lenses ? [...new Set([...R.lenses].map(l => l && l.options && l.options.tint).filter(Boolean))] : []; })(),
  })`));
  const setWall = color => evaluate(`(() => {
    const im = document.querySelector('#bgPic img'); if (!im) return 'no-img';
    if (!window.__ddOrig) window.__ddOrig = im.src;
    const c = document.createElement('canvas'); c.width = c.height = 2;
    const g = c.getContext('2d'); g.fillStyle = '${color}'; g.fillRect(0, 0, 2, 2);
    im.src = c.toDataURL(); return 'ok';
  })()`);
  const E0 = await snapshot();
  console.log('   原始:  lum=' + (E0.blur && E0.blur.lum) + '  tint=' + JSON.stringify(E0.tints));
  await setWall('#0a0a12');
  await sleep(700);
  const E1 = await snapshot();
  const Y = await shot(clip, 'g-dark.png');
  console.log('   换暗:  lum=' + (E1.blur && E1.blur.lum) + '  tint=' + JSON.stringify(E1.tints) + '  玻璃区差分 ' + await py('img_diff.py', A, Y));
  await setWall('#f2f2f2');
  await sleep(700);
  const E2 = await snapshot();
  const Z = await shot(clip, 'g-bright.png');
  console.log('   换亮:  lum=' + (E2.blur && E2.blur.lum) + '  tint=' + JSON.stringify(E2.tints) + '  玻璃区差分 ' + await py('img_diff.py', A, Z));
  await evaluate("(() => { const im = document.querySelector('#bgPic img'); if (im && window.__ddOrig) im.src = window.__ddOrig; return 1; })()");
  await sleep(700);
  const E3 = await snapshot();
  console.log('   还原:  lum=' + (E3.blur && E3.blur.lum) + '  tint=' + JSON.stringify(E3.tints));

  console.log('[8] A/B: 糊图管线 vs 库原来的"每帧栅格化整页"(同一个滚动各量一次)');
  const measureScroll = async () => {
    const p = (async () => {
      for (let i = 0; i < 70; i++) {
        await send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: 1100, y: 700, deltaX: 0, deltaY: 140, modifiers: 0 });
        await sleep(3);
      }
    })();
    const out = await send('Runtime.evaluate', {
      expression: `new Promise(r => { const d = []; let prev = performance.now(); let n = 0;
        const step = () => { const t = performance.now(); d.push(t - prev); prev = t; n++;
          if (n < 70) requestAnimationFrame(step);
          else { d.sort((a,b)=>a-b); r(JSON.stringify({ 中位: +d[Math.floor(d.length/2)].toFixed(1),
            p95: +d[Math.floor(d.length*0.95)].toFixed(1), 最差: +d[d.length-1].toFixed(1),
            超过33ms: d.filter(x => x > 33).length })); } };
        requestAnimationFrame(step); })`, awaitPromise: true, returnByValue: true,
    });
    await p;
    return out.result.value;
  };
  await evaluate("(() => { window.__ddSB = window.StackBlur; const el = document.querySelector('section.view'); if (el) el.scrollTop = 0; return 1; })()");
  await sleep(400);
  console.log('   A 糊图管线(镜片采样 #bgBlur): ' + await measureScroll());
  await evaluate("(() => { window.StackBlur = undefined; return 1; })()");     // 让 lgUseBlurLib() 变假 → 退回老路
  await evaluate("showView('search'); showView('reco'); 1");
  await sleep(1500);
  console.log('   当前采样目标: ' + JSON.stringify(await evaluate('JSON.stringify(__lgDebug ? __lgDebug().slice(11) : null)')));
  await evaluate("(() => { const el = document.querySelector('section.view'); if (el) el.scrollTop = 0; return 1; })()");
  await sleep(400);
  console.log('   B 老路(镜片采样整页 body): ' + await measureScroll());
  await evaluate("(() => { window.StackBlur = window.__ddSB; return 1; })()");
  await evaluate("showView('search'); showView('reco'); 1");
  await sleep(1200);
  console.log('   还原后采样目标: ' + JSON.stringify(await evaluate('JSON.stringify(__lgDebug ? __lgDebug().slice(11) : null)')));
} catch (e) {
  console.log('   ! ' + e.message);
} finally {
  try { ws && ws.close(); } catch { }
  try { edge.kill(); } catch { }
}
