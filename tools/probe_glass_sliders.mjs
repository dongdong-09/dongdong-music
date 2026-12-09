// 玻璃强度 / 磨砂度 滑块有没有真的驱动 liquidGL, 顺带量帧率
// 用法: node tools/probe_glass_sliders.mjs
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9338;
const URL = 'http://127.0.0.1:8765/';
const PROFILE = path.join(os.tmpdir(), 'dd-glassprof2');
const OUT = path.join(process.env.TEMP || os.tmpdir(), 'dd-glass-shots');

fs.rmSync(PROFILE, { recursive: true, force: true });
fs.mkdirSync(OUT, { recursive: true });
const child = execFile(EDGE, [
  `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  '--no-first-run', '--no-default-browser-check', '--disable-features=Translate',
  '--window-size=1600,1100', '--window-position=40,40', URL,
]);

const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws, id = 0;
const pending = new Map();
function send(method, params = {}) {
  return new Promise((res, rej) => { const mid = ++id; pending.set(mid, { res, rej }); ws.send(JSON.stringify({ id: mid, method, params })); });
}
async function evaluate(expr) {
  const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
  return r.result.value;
}
async function shot(name, clip) {
  const r = await send('Page.captureScreenshot', { format: 'png', clip: { ...clip, scale: 1 }, captureBeyondViewport: false });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
}

// 两张卡片所在的一块区域(视口 CSS 像素)
const CLIP = { x: 265, y: 115, width: 480, height: 205 };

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
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); p.res(m.result); }
  };
  await send('Page.enable');
  await send('Runtime.enable');
  await sleep(4500);

  const cases = [
    ['glass-g0-f0', { glass: 0, frost: 0 }],
    ['glass-g0-f100', { glass: 0, frost: 100 }],
    ['glass-g100-f0', { glass: 100, frost: 0 }],
    ['glass-g39-f60', { glass: 39, frost: 60 }],
  ];
  for (const [name, patch] of cases) {
    await evaluate(`applyLook(${JSON.stringify(patch)})`);
    await sleep(1100);
    const st = await evaluate(`(() => {
      const l = S.look || {};
      const d = (window.__lgDebug && window.__lgDebug()) || null;
      return { glass: l.glass, frost: l.frost, d };
    })()`);
    await shot(name + '.png', CLIP);
    const d = st.d || [];
    console.log(`   ${name}  glass=${st.glass} frost=${st.frost}  →  refraction=${d[0]} bevelDepth=${d[1]} frost=${d[2]}px  镜片=${d[3]}/${d[4]} 选中=${d[5]} 视图=${d[6]}`);
  }

  // 帧率: 视频壁纸 + 二十来个镜片跑 2 秒
  const fps = await evaluate(`new Promise(res => {
    let n = 0; const t0 = performance.now();
    const tick = () => { n++; if (performance.now() - t0 < 2000) requestAnimationFrame(tick);
      else res({ fps: +(n / ((performance.now() - t0) / 1000)).toFixed(1), frames: n,
                 lenses: document.querySelectorAll('.glass').length,
                 canvases: document.querySelectorAll('canvas').length }); };
    requestAnimationFrame(tick);
  })`);
  console.log(`   帧率 ${fps.fps} fps (${fps.frames} 帧 / 2s, ${fps.lenses} 块玻璃, ${fps.canvases} 个 canvas)`);

  const gpu = await evaluate(`(() => { const r = window.__liquidGLRenderer__ || {};
    return { engine: String(r._engine || ''), backend: String(r.backend || ''), z: r._zIndex,
             tex: r.textureWidth + 'x' + r.textureHeight, fails: r._backendFailed }; })()`);
  console.log('   渲染后端: ' + JSON.stringify(gpu));
  const f = path.join(OUT, 'glass-g39-f60.png');
  console.log('   截图目录: ' + OUT + '   (含 ' + f + ')');
  try { child.kill(); } catch { }
  process.exit(0);
}
main().catch(e => { console.error('探针失败: ' + e.message); try { child.kill(); } catch { } process.exit(1); });
