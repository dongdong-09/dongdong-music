/**
 * 隔离实验: liquidGL 的 snapshot 目标换成 canvas 之后, 镜片还渲不渲染。
 * 同一页里依次用 body / 包层的 div / 裸 canvas 各建一个测试镜片, 看元素 opacity
 * 有没有被库接管(库接管后会把它设成 0)。CDP + 干净 profile。
 * 用法: node tools/probe_lib_iso.mjs
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9348;
const PROFILE = path.join(process.env.TEMP || os.tmpdir(), 'dd-libiso');
const sleep = ms => new Promise(r => setTimeout(r, ms));

fs.rmSync(PROFILE, { recursive: true, force: true });
const edge = spawn(EDGE, [`--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  '--no-first-run', '--no-default-browser-check', '--window-size=1400,900',
  'http://127.0.0.1:8765/web/index.html'], { stdio: 'ignore' });

let ws, seq = 0; const pending = new Map(); const warns = [];
const send = (m, p = {}) => new Promise((res, rej) => { const id = ++seq; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method: m, params: p })); });
const evaluate = async e => {
  const r = await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text + ' @ ' + e.slice(0, 60));
  return r.result.value;
};

try {
  let target = null;
  for (let i = 0; i < 40 && !target; i++) {
    await sleep(500);
    try { target = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find(t => t.type === 'page' && t.webSocketDebuggerUrl); } catch { }
  }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); }
    if (m.method === 'Log.entryAdded' && /WebGL context/i.test(m.params.entry.text)) warns.push(Date.now());
  };
  await send('Runtime.enable'); await send('Page.enable'); await send('Log.enable');
  for (let i = 0; i < 60; i++) { try { if (await evaluate("document.querySelectorAll('.nav-item').length >= 7")) break; } catch { } await sleep(500); }
  await sleep(3000);

  const n0 = await evaluate("document.querySelectorAll('canvas').length");
  console.log(`   页面加载后: canvas ${n0} 个, 已存在镜片 ${await evaluate("(window.__liquidGLRenderer__||{}).lenses ? window.__liquidGLRenderer__.lenses.length : -1")}`);
  console.log(`   加载阶段 WebGL 上下文告警: ${warns.length} 次`);

  // 页面上现成的两块玻璃现在被库接管了吗(接管后 opacity 会是 0)
  console.log('   现有元素: ' + await evaluate(`JSON.stringify({
    sidebar: getComputedStyle(document.querySelector('.sidebar')).opacity,
    card: (() => { const c = document.querySelector('#view-reco .topic'); return c ? getComputedStyle(c).opacity : null; })(),
    lensCanvasCount: [...document.querySelectorAll('canvas')].filter(c => c.width > 1000).length,
  })`));

  const cases = [
    ['body', 'body'],
    ['包层div #bgBlurWrap', '#bgBlurWrap'],
    ['裸 canvas #bgBlur', '#bgBlur'],
  ];
  for (const [label, snap] of cases) {
    const nw = warns.length;
    const res = await evaluate(`(async () => {
      const d = document.createElement('div');
      d.style.cssText = 'position:fixed;left:${40 + cases.findIndex(c => c[0] === label) * 240}px;top:520px;width:200px;height:110px;z-index:99999';
      document.body.appendChild(d);
      const before = getComputedStyle(d).opacity;
      try {
        const lens = liquidGL({ target: __lgTestSel(d), snapshot: '${snap}', engine: 'auto', resolution: 1,
          refraction: 0.03, bevelDepth: 0.1, bevelWidth: 0.1, frost: 0, specular: true, shadow: false, tilt: false, reveal: 'fade' });
        await new Promise(r => setTimeout(r, 1200));
        const st = getComputedStyle(d);
        const canv = [...document.querySelectorAll('canvas')].filter(c => c.width > 1000 && c.width < 2000);
        const r2 = d.getBoundingClientRect();
        const hit = document.elementFromPoint(r2.x + 10, r2.y + 10);
        const out = { opacity: st.opacity, lensOk: !!lens, bigCanvases: canv.length,
          topAt: hit ? (hit.tagName + '.' + (hit.className || '')) : null, painted: hit !== d };
      } catch (e) { return 'throw: ' + e.message; }
      return JSON.stringify(out);
    })().then ? null : null`);
    // 上面那句只是占位说明; 真正的执行在下面(用唯一选择器)
    const real = await evaluate(`(async () => {
      const n = (window.__lgIsoN = (window.__lgIsoN || 0) + 1);
      const d = document.createElement('div');
      d.dataset.lgiso = String(n);
      d.style.cssText = 'position:fixed;left:' + (40 + (n - 1) * 240) + 'px;top:520px;width:200px;height:110px;z-index:99999;background:rgba(255,255,255,0.02)';
      document.body.appendChild(d);
      try {
        liquidGL({ target: '[data-lgiso="' + n + '"]', snapshot: '${snap}', engine: 'auto', resolution: 1,
          refraction: 0.03, bevelDepth: 0.1, bevelWidth: 0.1, frost: 0, specular: true, shadow: false, tilt: false, reveal: 'fade' });
      } catch (e) { return 'throw: ' + e.message; }
      await new Promise(r => setTimeout(r, 1500));
      const st = getComputedStyle(d);
      const r2 = d.getBoundingClientRect();
      const hit = document.elementFromPoint(Math.round(r2.x + 10), Math.round(r2.y + 10));
      return JSON.stringify({ opacity: st.opacity, top: hit ? hit.tagName + '.' + (hit.className || '') : null,
        covered: hit !== d, cans: document.querySelectorAll('canvas').length });
    })()`);
    console.log(`   snapshot=${label}: ${real}   (+${warns.length - nw} 次上下文告警)`);
  }
  const after = await evaluate(`JSON.stringify({ sidebar: getComputedStyle(document.querySelector('.sidebar')).opacity,
    cards: [...document.querySelectorAll('#view-reco .topic')].slice(0, 3).map(c => getComputedStyle(c).opacity) })`);
  console.log('   实验后现有元素: ' + after);
} catch (e) {
  console.log('   ! ' + e.message);
} finally {
  console.log(`   总 WebGL 上下文告警: ${warns.length} 次`);
  try { ws && ws.close(); } catch { }
  try { edge.kill(); } catch { }
}
