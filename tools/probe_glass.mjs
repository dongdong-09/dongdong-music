// 液态玻璃接入诊断: liquidGL 到底有没有起来、镜片画在哪、有没有报错
// 用法: node tools/probe_glass.mjs [headless]
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9337;
const URL = 'http://127.0.0.1:8765/';
const PROFILE = path.join(os.tmpdir(), 'dd-glassprofile');
const OUT = path.join(process.env.TEMP || os.tmpdir(), 'dd-glass-shots');
const HEADLESS = process.argv.includes('headless');

fs.rmSync(PROFILE, { recursive: true, force: true });
fs.mkdirSync(OUT, { recursive: true });
const flags = [
  `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  '--no-first-run', '--no-default-browser-check', '--disable-features=Translate',
  '--window-size=1600,1100', '--window-position=40,40',
];
if (HEADLESS) flags.unshift('--headless=new');
flags.push(URL);
const child = execFile(EDGE, flags);

const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws, id = 0;
const pending = new Map();
const logs = [];
function send(method, params = {}) {
  return new Promise((res, rej) => { const mid = ++id; pending.set(mid, { res, rej }); ws.send(JSON.stringify({ id: mid, method, params })); });
}
async function evaluate(expr) {
  const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text + ' :: ' + JSON.stringify(r.exceptionDetails.exception?.description || ''));
  return r.result.value;
}
async function shot(name, clip) {
  const p = { format: 'png', captureBeyondViewport: false };
  if (clip) p.clip = { ...clip, scale: 1 };
  const r = await send('Page.captureScreenshot', p);
  const f = path.join(OUT, name);
  fs.writeFileSync(f, Buffer.from(r.data, 'base64'));
  return f;
}

async function main() {
  let wsUrl = null;
  for (let i = 0; i < 60 && !wsUrl; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
      const page = list.find(t => t.type === 'page' && t.webSocketDebuggerUrl);
      if (page) wsUrl = page.webSocketDebuggerUrl;
    } catch { }
    if (!wsUrl) await sleep(500);
  }
  if (!wsUrl) throw new Error('连不上调试端口');
  ws = new WebSocket(wsUrl);
  await new Promise(r => { ws.onopen = r; });
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); p.res(m.result); return; }
    if (m.method === 'Runtime.consoleAPICalled' && ['error', 'warning'].includes(m.params.type)) {
      logs.push(m.params.type + ': ' + m.params.args.map(a => a.value ?? a.description ?? a.type).join(' ').slice(0, 200));
    }
    if (m.method === 'Runtime.exceptionThrown') {
      logs.push('exception: ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text).slice(0, 300));
    }
  };
  await send('Page.enable');
  await send('Runtime.enable');
  await sleep(4000);

  const diag = await evaluate(`(() => {
    const canvases = [...document.querySelectorAll('canvas')].map(c => {
      const r = c.getBoundingClientRect(); const cs = getComputedStyle(c);
      return { w: c.width, h: c.height, dw: Math.round(r.width), dh: Math.round(r.height),
               x: Math.round(r.x), y: Math.round(r.y), z: cs.zIndex, pos: cs.position, op: cs.opacity, disp: cs.display,
               parent: c.parentElement ? (c.parentElement.id || c.parentElement.className || c.parentElement.tagName) : null,
               cls: c.className || null, style: (c.getAttribute('style') || '').slice(0, 120) };
    });
    const ren = window.__liquidGLRenderer__ || null;
    const gl = document.createElement('canvas');
    return {
      hasLib: typeof window.liquidGL,
      body: document.body.className,
      glassCount: document.querySelectorAll('.glass').length,
      lensTargets: document.querySelectorAll('.glass:not(.hidden)').length,
      webgl2: !!gl.getContext('webgl2'), webgl: !!gl.getContext('webgl'), webgpu: !!navigator.gpu,
      hasRenderer: !!ren,
      rendererKeys: ren ? Object.keys(ren).slice(0, 24) : [],
      lensCount: ren && ren.lenses ? ren.lenses.length : null,
      engineName: ren ? (ren.engine || ren.engineName || ren._engine || null) : null,
      canvasTotal: canvases.length,
      canvases,
      firstCardStyle: (() => { const c = document.querySelector('#view-reco .glass'); if (!c) return null;
        const cs = getComputedStyle(c); const r = c.getBoundingClientRect();
        return { bg: cs.background.slice(0, 60), bf: cs.backdropFilter, z: cs.zIndex, pos: cs.position,
                 inline: (c.getAttribute('style') || '').slice(0, 160),
                 x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) }; })(),
      appStyle: (() => { const a = document.querySelector('.app'); const cs = getComputedStyle(a);
        return { z: cs.zIndex, pos: cs.position, iso: cs.isolation }; })(),
      renderer0: (() => {
        const ren = window.__liquidGLRenderer__; if (!ren) return null;
        return { z: ren._zIndex, anchor: ren._anchor ? ren._anchor.tagName + '.' + (ren._anchor.className || '') : null,
                 lenses: ren.lenses ? ren.lenses.length : null, backend: String(ren._engine || ren.backend).slice(0, 40),
                 tw: ren.textureWidth, th: ren.textureHeight,
                 canvasParent: ren.canvas ? (ren.canvas.parentElement.id || ren.canvas.parentElement.className) : null };
      })(),
    };
  })()`);
  console.log(JSON.stringify(diag, null, 2));
  if (logs.length) console.log('--- console ---\n' + logs.join('\n'));

  const f1 = await shot('glass-reco.png');
  console.log('截图: ' + f1);
  await evaluate(`document.querySelector('.nav-item[data-view="settings"]').click()`);
  await sleep(1200);
  const f2 = await shot('glass-settings.png');
  console.log('截图: ' + f2);
  if (child) child.kill();
  process.exit(0);
}
main().catch(e => { console.error('探针失败: ' + e.message); try { child.kill(); } catch { } process.exit(1); });
