// 量"隔着玻璃看背景"的噪点: 玻璃区 vs 同屏背景区的高频能量比。
// 比例越接近 0 说明玻璃越干净平滑; 有砂面颗粒时这个比值会顶到 1 甚至更高。
// 用法: node tools/probe_glass_grain.mjs <tag>
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9343;
const URL = 'http://127.0.0.1:8765/';
const TAG = process.argv[2] || 'run';
const PROFILE = path.join(os.tmpdir(), 'dd-grain');
const OUT = path.join(process.env.TEMP || os.tmpdir(), 'dd-glass-shots');

fs.rmSync(PROFILE, { recursive: true, force: true });
fs.mkdirSync(OUT, { recursive: true });
const child = execFile(EDGE, [
  `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  '--no-first-run', '--no-default-browser-check', '--disable-features=Translate',
  '--window-size=2040,1350', '--window-position=20,20', URL,
]);

const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws, id = 0;
const pending = new Map();
function send(method, params = {}) {
  return new Promise((res, rej) => { const mid = ++id; pending.set(mid, { res, rej }); ws.send(JSON.stringify({ id: mid, method, params })); });
}
async function evaluate(expr) {
  const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text + ' ' + (r.exceptionDetails.exception?.description || ''));
  return r.result.value;
}
async function clipShot(name, x, y, w, h) {
  const r = await send('Page.captureScreenshot', { format: 'png', clip: { x, y, width: w, height: h, scale: 1 } });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
  return path.join(OUT, name);
}
let look0 = null;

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
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(m.error.message)) : p.res(m.result); }
  };
  await send('Runtime.enable');
  await send('Page.enable');
  await sleep(9000);

  look0 = await evaluate("(async () => { const c = await (await fetch('/api/config')).json(); return JSON.stringify(c.appearance || {}); })()");
  // 把壁纸冻住: 背景不动, 才能干净地量高频噪点(不然量到的是视频本身的运动)
  const paused = await evaluate("(() => { const v = document.querySelector('#bgPic video'); if (!v) return false; v.pause(); return v.paused; })()");
  // 模糊拉满: 颗粒在这个档位最明显
  await evaluate("applyLook({ frost: 100, glass: 60 })");
  await sleep(1200);

  const rects = JSON.parse(await evaluate(`(() => {
    const side = document.querySelector('.sidebar').getBoundingClientRect();
    return JSON.stringify({
      glass: [Math.round(side.left + side.width * 0.3), Math.round(side.top + side.height * 0.5), 120, 120],
      backdrop: [Math.round(side.right + 40), Math.round(side.top + side.height * 0.5), 120, 120],
      lensFrost: (window.__lgFrost && window.__lgFrost('.sidebar')) ? window.__lgFrost('.sidebar')[0] : null,
      blurVar: getComputedStyle(document.documentElement).getPropertyValue('--glass-blur').trim(),
    });
  })()`));

  const g = await clipShot(`grain-${TAG}-glass.png`, ...rects.glass);
  const b = await clipShot(`grain-${TAG}-backdrop.png`, ...rects.backdrop);
  console.log(`   视频已冻结: ${paused}   镜片模糊: ${rects.lensFrost}px   CSS 虚化: ${rects.blurVar}`);
  console.log(`   玻璃区截图: ${g}`);
  console.log(`   背景区截图: ${b}`);
  console.log(`   区域: 玻璃 ${JSON.stringify(rects.glass)}  背景 ${JSON.stringify(rects.backdrop)}`);

  await evaluate(`post('/api/config', { appearance: ${look0} })`);
  await sleep(500);
  try { child.kill(); } catch { }
}
main().catch(async e => {
  console.error('探针出错:', e.message);
  if (look0) { try { await evaluate(`post('/api/config', { appearance: ${look0} })`); } catch { } }
  try { child.kill(); } catch { }
  process.exit(1);
});
