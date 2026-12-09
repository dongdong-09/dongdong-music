// 玻璃接上去之后: 真实点击能不能打到卡片/nav(镜片不能把交互吃掉), 帧率, 顺便截图
// 用法: node tools/probe_glass_hit.mjs
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9339;
const URL = 'http://127.0.0.1:8765/';
const PROFILE = path.join(os.tmpdir(), 'dd-glassprof3');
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
async function shot(name) {
  const r = await send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
}
async function clickAt(x, y) {
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
  await sleep(60);
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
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
  ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); p.res(m.result); } };
  await send('Page.enable');
  await send('Runtime.enable');
  await sleep(5000);

  const count = await evaluate(`(() => { const d = window.__lgDebug && window.__lgDebug();
    return { 镜片: d && d[3], 玻璃总数: d && d[4], 选中: d && d[5], 视图: d && d[6],
             topic: document.querySelectorAll('.topic').length, row: document.querySelectorAll('.row').length,
             canvas: document.querySelectorAll('canvas').length }; })()`);
  console.log('   镜片 ' + count.镜片 + ' / 选中 ' + count.选中 + ' (玻璃类 ' + count.玻璃总数 +
              ', topic ' + count.topic + ', row ' + count.row + ', canvas ' + count.canvas + ')  视图=' + count.视图);

  // 命中测试: 卡片中心那一点, 到底是谁接的
  const hit = await evaluate(`(() => {
    const el = document.querySelector('#view-reco .topic'); if (!el) return null;
    const r = el.getBoundingClientRect(); const x = r.x + r.width / 2, y = r.y + r.height / 2;
    const t = document.elementFromPoint(x, y);
    return { x: Math.round(x), y: Math.round(y), tag: t && t.tagName, cls: t ? String(t.className).slice(0, 50) : null,
             insideCard: !!(t && t.closest('.topic')), pe: t ? getComputedStyle(t).pointerEvents : null,
             cardPE: getComputedStyle(el).pointerEvents };
  })()`);
  console.log('   卡片中心命中: ' + JSON.stringify(hit));

  // 真实鼠标点击侧栏「设置」——走完整命中链(镜片可能把事件吃掉)
  const nav = await evaluate(`(() => { const el = document.querySelector('.nav-item[data-view="settings"]');
    if (!el) return null; const r = el.getBoundingClientRect();
    const t = document.elementFromPoint(r.x + r.width/2, r.y + r.height/2);
    return { x: r.x + r.width/2, y: r.y + r.height/2, hitNav: !!(t && t.closest('[data-view="settings"]')), hitTag: t && t.tagName }; })()`);
  console.log('   nav 命中测试: ' + JSON.stringify(nav));
  await clickAt(nav.x, nav.y);
  await sleep(1000);
  const after = await evaluate(`S.view`);
  console.log('   点完之后 S.view = ' + after + (after === 'settings' ? '  ✓ 交互正常' : '  ✗ 点击被镜片吃掉了'));

  const fpsOf = async (res) => {
    await evaluate('window.__lgRes(' + res + ')');
    await sleep(1800);
    const f = await evaluate(`new Promise(res => { let n = 0; const t0 = performance.now();
      const tick = () => { n++; if (performance.now() - t0 < 2500) requestAnimationFrame(tick);
        else res(+(n / ((performance.now() - t0) / 1000)).toFixed(1)); }; requestAnimationFrame(tick); })`);
    console.log('   折射分辨率 ' + res + ' → ' + f + ' fps');
    return f;
  };
  await fpsOf(1.25);
  await fpsOf(0.6);
  await fpsOf(0.4);
  await evaluate('window.__lgRes(0)');
  await sleep(1800);

  await sleep(1200);
  await shot('hit-settings.png');                        // 现在停在设置页
  await evaluate(`showView('reco')`);
  await sleep(1600);
  await shot('hit-reco.png');
  console.log('   截图: ' + OUT + '\\hit-reco.png / hit-settings.png');
  try { child.kill(); } catch { }
  process.exit(0);
}
main().catch(e => { console.error('探针失败: ' + e.message); try { child.kill(); } catch { } process.exit(1); });
