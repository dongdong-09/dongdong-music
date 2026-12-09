/**
 * 对账: 卡片(隔着玻璃)看到的到底是不是 #bgBlur 里那张糊图。CDP + 自己的 profile。
 * 屏幕上裁一块卡片区域, 再从 #bgBlur.toDataURL() 里裁同一块, 各算一次高频能量:
 *   - 两者接近 → 镜片确实在采样糊图(糊度问题在别处)
 *   - 屏幕那块明显更高 → 卡片显示的是没糊的东西
 * 用法: node tools/probe_blur_pixels.mjs
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PY = 'C:\\Users\\wzq07\\AppData\\Local\\Python\\pythoncore-3.15-64\\python.exe';
const PORT = 9347;
const PROFILE = path.join(process.env.TEMP || os.tmpdir(), 'dd-blurpx');
const OUT = path.join(process.env.TEMP || os.tmpdir(), 'dd-glass-shots');
fs.mkdirSync(OUT, { recursive: true });
const sleep = ms => new Promise(r => setTimeout(r, ms));

const URL_ = process.argv[2] || 'http://127.0.0.1:8765/';   // 默认跟应用窗口一样: 开根地址、--app 模式
const edge = (() => {
  fs.rmSync(PROFILE, { recursive: true, force: true });      // 每次干净启动: 不然浏览器会拿缓存里的旧 JS
  return spawn(EDGE, [`--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
    `--app=${URL_}`, '--window-size=1360,900',
    '--no-first-run', '--no-default-browser-check', '--disable-features=Translate'], { stdio: 'ignore' });
})();

let ws, seq = 0; const pending = new Map();
const send = (m, p = {}) => new Promise((res, rej) => { const id = ++seq; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method: m, params: p })); });
const evaluate = async e => {
  const r = await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
  return r.result.value;
};
const hfOf = file => new Promise(res => {
  const p = spawn(PY, ['-X', 'utf8', path.join(process.cwd(), 'tools', 'grain_metric.py'), file], { stdio: ['ignore', 'pipe', 'pipe'] });
  let s = ''; p.stdout.on('data', c => s += c); p.on('close', () => { const m = /高频能量\s+([\d.]+)/.exec(s); res(m ? Number(m[1]) : NaN); });
});

try {
  let target = null;
  for (let i = 0; i < 40 && !target; i++) {
    await sleep(500);
    try { target = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find(t => t.type === 'page' && t.webSocketDebuggerUrl); } catch { }
  }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); } };
  await send('Runtime.enable'); await send('Page.enable'); await send('Log.enable');
  // 注意: 这里**不做** Emulation.setDeviceMetricsOverride —— 一改设备像素比, 库的 WebGPU
  // 后端会被重建/丢掉, 玻璃就"不渲染"了, 那是探针自己造出来的假象, 不是应用的问题。
  if (process.env.DD_EMU === '1') {
    await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1000, deviceScaleFactor: 2, mobile: false });
  }
  const logs = [];
  ws.addEventListener('message', ev => {
    const m = JSON.parse(ev.data);
    if (m.method === 'Log.entryAdded') logs.push(`[${m.params.entry.level}] ${m.params.entry.text}`.slice(0, 200));
    if (m.method === 'Runtime.consoleAPICalled' && ['error', 'warning'].includes(m.params.type))
      logs.push(`[console.${m.params.type}] ${(m.params.args || []).map(a => a.value || a.description || '').join(' ')}`.slice(0, 200));
  });
  await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1000, deviceScaleFactor: 1, mobile: false });
  for (let i = 0; i < 60; i++) { try { if (await evaluate("document.querySelectorAll('.nav-item').length >= 7")) break; } catch { } await sleep(500); }
  await sleep(3000);
  await evaluate("(() => { const v = document.querySelector('#bgPic video'); if (v) v.pause(); return 1; })()");
  await sleep(600);

  // 找一个大块栏目卡(背景基本全是壁纸的地方)
  const info = JSON.parse(await evaluate(`(() => {
    const cards = [...document.querySelectorAll('#view-reco .topic')];
    const el = cards.find(c => { const r = c.getBoundingClientRect(); return r.width > 200 && r.height > 150; }) || cards[0];
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return JSON.stringify({ x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height),
      opacity: st.opacity, bf: (st.backdropFilter || st.webkitBackdropFilter || 'none').slice(0, 40),
      text: (el.textContent || '').trim().slice(0, 8),
      canvases: document.querySelectorAll('body > canvas, body > div > canvas').length });
  })()`));
  console.log('   卡片: ' + JSON.stringify(info));

  const lib = JSON.parse(await evaluate(`(() => {
    const r = window.__liquidGLRenderer__;
    const sb = document.querySelector('.sidebar');
    return JSON.stringify({
      hasRenderer: !!r,
      lenses: r && r.lenses ? r.lenses.length : -1,
      backend: r && r.backend ? (r.backend.kind || r.backend.constructor && r.backend.constructor.name || '?') : null,
      liquidOn: document.body.classList.contains('liquid-on'),
      sidebarOpacity: sb ? getComputedStyle(sb).opacity : null,
      canvasCount: document.querySelectorAll('canvas').length,
      bgBlurDisp: (() => { const c = document.querySelector('#bgBlur'); return c ? getComputedStyle(c).display + '/' + c.width + 'x' + c.height : 'none'; })(),
    });
  })()`));
  console.log('   库里渲染器: ' + JSON.stringify(lib));
  if (logs.length) { console.log('   控制台:'); logs.slice(-8).forEach(l => console.log('     ' + l)); }
  else console.log('   控制台: (无 error/warning)');

  // 卡片里挑一块"只有背景、没有文字"的地方(右下角往回收一点)
  const clip = { x: info.x + Math.round(info.w * 0.55), y: info.y + Math.round(info.h * 0.55), width: 140, height: 90, scale: 1 };
  const r1 = await send('Page.captureScreenshot', { clip });
  fs.writeFileSync(path.join(OUT, 'px-card-screen.png'), Buffer.from(r1.data, 'base64'));

  // 同一块位置, 从 #bgBlur 里裁(用 devicePixelRatio=1 的画布坐标对齐 CSS 坐标)
  const dataUrl = await evaluate(`(() => { const c = document.querySelector('#bgBlur');
    const k = c.width / window.innerWidth;
    const t = document.createElement('canvas'); t.width = ${clip.width}; t.height = ${clip.height};
    t.getContext('2d').drawImage(c, ${clip.x} * k, ${clip.y} * k, ${clip.width} * k, ${clip.height} * k, 0, 0, ${clip.width}, ${clip.height});
    return t.toDataURL('image/png'); })()`);
  fs.writeFileSync(path.join(OUT, 'px-card-canvas.png'), Buffer.from(dataUrl.split(',')[1], 'base64'));

  const hfScreen = await hfOf(path.join(OUT, 'px-card-screen.png'));
  const hfCanvas = await hfOf(path.join(OUT, 'px-card-canvas.png'));
  console.log(`   屏幕上的卡片区 高频 ${hfScreen.toFixed(2)}   #bgBlur 同区域 高频 ${hfCanvas.toFixed(2)}   比值 ${(hfScreen / hfCanvas).toFixed(2)}`);
  console.log(`   截图: ${path.join(OUT, 'px-card-screen.png')}  ${path.join(OUT, 'px-card-canvas.png')}`);
} catch (e) {
  console.log('   ! ' + e.message);
} finally {
  try { ws && ws.close(); } catch { }
  try { edge.kill(); } catch { }
}
