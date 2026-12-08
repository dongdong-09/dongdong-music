// 出 README 用的界面截图: 推荐页 / 搜索结果 / 设置页
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9334;
const URL = 'http://127.0.0.1:8765/';
const PROFILE = path.join(os.tmpdir(), 'dd-shotprofile');
const OUT = 'D:\\吴智祺\\软件\\冬冬音乐\\截图';

fs.rmSync(PROFILE, { recursive: true, force: true });
const child = execFile(EDGE, [
  '--headless=new', `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  '--no-first-run', '--no-default-browser-check', '--disable-features=Translate',
  '--window-size=1500,1000', URL,
]);

const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws, id = 0;
const pending = new Map();
function send(method, params = {}) {
  return new Promise((res, rej) => {
    const mid = ++id;
    pending.set(mid, { res, rej });
    ws.send(JSON.stringify({ id: mid, method, params }));
  });
}
async function evaluate(expr) {
  const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
  return r.result.value;
}
async function connect() {
  for (let i = 0; i < 40; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
      const page = list.find(t => t.type === 'page' && t.webSocketDebuggerUrl);
      if (page) return page.webSocketDebuggerUrl;
    } catch { }
    await sleep(500);
  }
  throw new Error('连不上调试端口');
}
async function shot(file, scale = 2) {
  // 截图里不留本机真实路径(README 要公开)
  await evaluate("(() => { const el = document.querySelector('#sideHint'); if (el) el.textContent = '下载'; })()");
  const s = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  fs.writeFileSync(file, Buffer.from(s.data, 'base64'));
  console.log('  ' + path.basename(file) + '  ' + Math.round(fs.statSync(file).size / 1024) + ' KB');
}
async function clickSel(sel) {
  await evaluate(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (el) el.scrollIntoView({block:'center'}); })()`);
  await sleep(300);
  const box = await evaluate(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (!el) return null;
    const r = el.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()`);
  for (const type of ['mousePressed', 'mouseReleased']) {
    await send('Input.dispatchMouseEvent', { type, x: box.x, y: box.y, button: 'left', clickCount: 1 });
  }
}

const wsUrl = await connect();
ws = new WebSocket(wsUrl);
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
ws.onmessage = ev => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) {
    const p = pending.get(m.id);
    pending.delete(m.id);
    m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result);
  }
};
await send('Runtime.enable');
await send('Page.enable');
let ready = false;
for (let i = 0; i < 60; i++) {
  try { if (await evaluate("document.querySelectorAll('.nav-item').length >= 7")) { ready = true; break; } } catch { }
  await sleep(500);
}
console.log(`  页面: ${await evaluate('location.href')}  readyState=${await evaluate('document.readyState')}  ` +
  `body=${await evaluate('document.body ? document.body.innerHTML.length : -1')}  ` +
  `nav=${await evaluate("document.querySelectorAll('.nav-item').length")}  ready=${ready}`);
if (!ready) {
  console.log('  正文片段: ' + String(await evaluate("document.body ? document.body.innerText.slice(0,300).replace(/\\s+/g,' ') : '(无 body)'")));
  process.exit(2);
}
fs.mkdirSync(OUT, { recursive: true });

console.log('推荐页:');
await evaluate("document.querySelector('.nav-item[data-view=\"reco\"]').click()");
await sleep(3000);
await shot(path.join(OUT, 'v1.2.0-主页.png'));

console.log('搜索结果:');
await evaluate("document.querySelector('.nav-item[data-view=\"search\"]').click()");
await sleep(800);
await evaluate(`(() => { const i = document.querySelector('#kw'); i.focus(); i.value = '起风了'; i.dispatchEvent(new Event('input', { bubbles: true })); })()`);
await sleep(300);
await clickSel('#searchBtn');
for (let i = 0; i < 90; i++) {
  const n = await evaluate("document.querySelectorAll('#view-search .row.track').length").catch(() => 0);
  if (n >= 8) break;
  await sleep(1000);
}
await sleep(2500);
const rows = await evaluate("document.querySelectorAll('#view-search .row.track').length");
console.log('  结果行: ' + rows);
await shot(path.join(OUT, 'v1.2.0-搜索.png'));

console.log('设置页:');
await evaluate("document.querySelector('.nav-item[data-view=\"settings\"]').click()");
await sleep(2000);
await evaluate("window.scrollTo(0, 0)");
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1180, deviceScaleFactor: 2, mobile: false });
await sleep(1200);
await shot(path.join(OUT, 'v1.2.0-设置页.png'));
await send('Emulation.clearDeviceMetricsOverride');

console.log('\n完成');
try { child.kill(); } catch { }
process.exit(0);
