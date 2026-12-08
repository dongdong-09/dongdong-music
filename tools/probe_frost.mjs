// 磨砂度到底有没有效果: 同一个卡片区域, 0 / 45 / 100 三档各截一张, 顺便报参数
// 用法: node tools/probe_frost.mjs
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9336;
const URL = 'http://127.0.0.1:8765/';
const PROFILE = path.join(os.tmpdir(), 'dd-frostprofile');
const OUT = path.join(process.env.TEMP || os.tmpdir(), 'dd-frost-shots');

fs.rmSync(PROFILE, { recursive: true, force: true });
fs.mkdirSync(OUT, { recursive: true });
const child = execFile(EDGE, [
  '--headless=new', `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  '--no-first-run', '--no-default-browser-check', '--disable-features=Translate',
  '--window-size=1500,1100', URL,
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
async function main() {
  let wsUrl = null;
  for (let i = 0; i < 40 && !wsUrl; i++) {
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
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(m.error.message)) : p.res(m.result); }
  };
  await send('Page.enable');
  await sleep(3500);
  await evaluate("document.querySelector('.nav-item[data-view=\"settings\"]').click()");
  await sleep(900);

  for (const fr of [0, 45, 100]) {
    await evaluate(`applyLook({ frost: ${fr} })`);
    await sleep(700);
    const box = JSON.parse(await evaluate(`(() => {
      const el = document.querySelector('#lookCard'); el.scrollIntoView({block:'center'});
      const r = el.getBoundingClientRect();
      const st = document.documentElement.style, f = el.querySelector('.frost');
      return JSON.stringify({ x: r.x, y: r.y, w: r.width, h: r.height,
        blur: st.getPropertyValue('--glass-blur'), grain: st.getPropertyValue('--frost-grain'),
        veil: st.getPropertyValue('--frost-veil'), glow: st.getPropertyValue('--frost-glow'),
        sat: st.getPropertyValue('--frost-sat'),
        computed: f ? getComputedStyle(f).opacity : '', blend: f ? getComputedStyle(f).mixBlendMode : '',
        back: getComputedStyle(el).backdropFilter });
    })()`));
    await sleep(400);
    const s = await send('Page.captureScreenshot', {
      format: 'png',
      clip: { x: Math.round(box.x), y: Math.round(box.y), width: Math.round(box.w), height: Math.round(box.h), scale: 1 },
    });
    const f = path.join(OUT, `frost-${fr}.png`);
    fs.writeFileSync(f, Buffer.from(s.data, 'base64'));
    console.log(`  磨砂度 ${String(fr).padStart(3)} → blur=${box.blur} grain=${box.grain} veil=${box.veil} glow=${box.glow} sat=${box.sat} 颗粒层opacity=${box.computed} blend=${box.blend}`);
    console.log(`              backdrop-filter: ${box.back}  · 截图 ${path.basename(f)} ${Math.round(fs.statSync(f).size / 1024)} KB`);
  }
  // 走滑块本身这条路(不是直接调 applyLook): 这才是用户真正拖的那个控件
  const viaSlider = JSON.parse(await evaluate(`(() => {
    const el = document.querySelector('#setFrost');
    const before = getComputedStyle(document.documentElement).getPropertyValue('--glass-blur');
    el.value = 90; el.dispatchEvent(new Event('input', { bubbles: true }));
    const after = getComputedStyle(document.documentElement).getPropertyValue('--glass-blur');
    return JSON.stringify({ before, after, look: (S.look || {}).frost,
      grain: getComputedStyle(document.documentElement).getPropertyValue('--frost-grain'),
      store: (() => { try { return (JSON.parse(localStorage.getItem('musicdl-look') || '{}')).frost; } catch (e) { return 'err'; } })() });
  })()`));
  console.log(`  拖滑块 0→90: --glass-blur ${viaSlider.before} → ${viaSlider.after} · S.look.frost=${viaSlider.look} · grain=${viaSlider.grain} · localStorage=${viaSlider.store}`);
  await evaluate("applyLook({ frost: 60 })");
  await sleep(500);

  try { child.kill(); } catch { }
  console.log('  截图目录: ' + OUT);
  process.exit(0);
}
main().catch(e => { console.error('  失败: ' + e.message); try { child.kill(); } catch { } process.exit(1); });
