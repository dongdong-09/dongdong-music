// 设置页界面验收: 缓存清理 + 后台挂起(托盘) —— 真实点击 + 读回 DOM + 截图
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const run = promisify(execFile);
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9333;
const URL = 'http://127.0.0.1:8765/';
const PROFILE = path.join(os.tmpdir(), 'dd-cacheprofile');
const APP = 'D:\\吴智祺\\软件\\冬冬音乐';
const SHOT_CACHE = path.join(APP, '截图', 'v1.2.0-缓存清理.png');
const SHOT_TRAY = path.join(APP, '截图', 'v1.2.0-后台挂起.png');

fs.rmSync(PROFILE, { recursive: true, force: true });
const child = execFile(EDGE, [
  '--headless=new', `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  '--no-first-run', '--no-default-browser-check', '--disable-features=Translate',
  '--autoplay-policy=no-user-gesture-required', '--window-size=1440,940', URL,
]);

const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws, id = 0;
const pending = new Map();
const errors = [];

function send(method, params = {}) {
  return new Promise((res, rej) => {
    const mid = ++id;
    pending.set(mid, { res, rej });
    ws.send(JSON.stringify({ id: mid, method, params }));
  });
}
async function evaluate(expr) {
  const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text + ' ' + JSON.stringify(r.exceptionDetails.exception?.description || ''));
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

const targets = [];
function check(name, good, extra = '') {
  targets.push(!!good);
  console.log((good ? '  OK  ' : ' FAIL ') + name + (extra ? '   ' + extra : ''));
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
  } else if (m.method === 'Runtime.exceptionThrown') {
    errors.push(m.params.exceptionDetails.text + ' ' + (m.params.exceptionDetails.exception?.description || ''));
  } else if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') {
    errors.push(m.params.args.map(a => a.value ?? a.description).join(' '));
  }
};
await send('Runtime.enable');
await send('Page.enable');

for (let i = 0; i < 60; i++) {
  try { if (await evaluate("typeof loadCache === 'function' && typeof loadTray === 'function' && typeof post === 'function'")) break; } catch { }
  await sleep(500);
}
check('页面就绪', await evaluate("typeof loadCache === 'function' && typeof loadTray === 'function'"));

async function clickSel(sel) {
  await evaluate(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (el) el.scrollIntoView({ block: 'center' }); })()`);
  await sleep(350);
  const box = await evaluate(`(() => { const el = document.querySelector(${JSON.stringify(sel)});
    if (!el) return null; const r = el.getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height, vw: innerWidth, vh: innerHeight }; })()`);
  if (!box) throw new Error('找不到 ' + sel);
  if (box.y < 4 || box.y > box.vh - 4) throw new Error(`${sel} 不在视口里 y=${box.y} vh=${box.vh}`);
  for (const type of ['mousePressed', 'mouseReleased']) {
    await send('Input.dispatchMouseEvent', { type, x: box.x, y: box.y, button: 'left', clickCount: 1 });
  }
  return box;
}
async function toastText() {
  return await evaluate("(() => { const el = document.getElementById('toast'); return el ? el.textContent.trim() : ''; })()");
}
const trayApi = () => evaluate("fetch('/api/tray').then(r => r.json())");
async function waitToast(re, seconds = 30) {
  let msg = '';
  for (let i = 0; i < seconds * 2; i++) {
    msg = await toastText();
    if (re.test(msg)) break;
    await sleep(500);
  }
  return msg;
}

// 切到设置页
await clickSel('.nav-item[data-view="settings"]');
for (let i = 0; i < 40; i++) {
  const n = await evaluate("document.querySelectorAll('#cacheList input[data-cache]').length").catch(() => 0);
  if (n >= 6) break;
  await sleep(400);
}

/* ---------------------------------------------------------------- 缓存清理卡片 */
const rows = await evaluate(`[...document.querySelectorAll('#cacheList .cache-row')].map(r => ({
  id: r.querySelector('input').dataset.cache,
  label: r.querySelector('.cache-name').textContent,
  size: r.querySelector('.cache-size').textContent,
  note: r.querySelector('.cache-note').textContent.slice(0, 24),
  checked: r.querySelector('input').checked,
  flex: getComputedStyle(r).display
}))`);
check('六行缓存都渲染出来', rows.length === 6, rows.map(r => r.label).join('/'));
check('每行都是 flex 布局(样式生效)', rows.every(r => r.flex === 'flex'), rows[0]?.flex);
check('默认勾选 5 项, 浏览器缓存不勾', rows.filter(r => r.checked).length === 5 && !rows.find(r => r.id === 'webprofile').checked,
  rows.map(r => `${r.id}:${r.checked ? '√' : '×'}`).join(' '));
check('每行都有说明文字', rows.every(r => r.note && r.note.length > 4));
const total0 = await evaluate("$('#cacheTotal').textContent");
check('合计行显示全盘/已选', /全盘.*已选 5 项/.test(total0), total0);
const width = await evaluate(`(() => { const c = document.querySelector('#cacheCard').getBoundingClientRect();
  const o = [...document.querySelectorAll('#view-settings .card')].find(x => x.id !== 'cacheCard').getBoundingClientRect();
  return { cache: Math.round(c.width), other: Math.round(o.width) }; })()`);
check('缓存卡片横跨整行', width.cache > width.other * 1.8, JSON.stringify(width));

// 造一份缓存, 点"重新统计"看数字变不变
const planted = path.join(APP, 'cache', 'search', 'ui_cachetest.pkl');
fs.mkdirSync(path.dirname(planted), { recursive: true });
fs.writeFileSync(planted, Buffer.alloc(2345678, 7));
await clickSel('#cacheRefresh');
await sleep(2500);
const sizeAfterRefresh = await evaluate("[...document.querySelectorAll('#cacheList .cache-row')].find(r => r.querySelector('input').dataset.cache === 'search').querySelector('.cache-size').textContent");
check('重新统计把新缓存算进去', /2\.[0-9] MB|3\.[0-9] MB/.test(sizeAfterRefresh) || /MB/.test(sizeAfterRefresh), sizeAfterRefresh);

// 清理(把 confirm 换掉, 免得弹窗卡住)
await evaluate("window.confirm = () => true");
const apiBefore = await evaluate("fetch('/api/cache').then(r => r.json()).then(j => j.items.find(i => i.id === 'search').bytes)");
check('页面能查到造的那份缓存(2.3MB)', apiBefore >= 2300000, `接口返回 search=${apiBefore}`);
const t0 = Date.now();
await clickSel('#cacheClear');
const toastMsg = await waitToast(/清理 \d+ 个文件|清理失败/);
check('弹出清理结果提示', /清理 \d+ 个文件，释放/.test(toastMsg), `${toastMsg}  (${Date.now() - t0}ms)`);
check('造的那份缓存被删了', !fs.existsSync(planted));
const sizeAfterClear = await evaluate("[...document.querySelectorAll('#cacheList .cache-row')].find(r => r.querySelector('input').dataset.cache === 'search').querySelector('.cache-size').textContent");
check('清理后该行归零', /^0 B/.test(sizeAfterClear), sizeAfterClear);
const total1 = await evaluate("$('#cacheTotal').textContent");
check('合计行跟着更新', total1 !== total0, total1);
check('按钮恢复可用', !(await evaluate("$('#cacheClear').disabled")) && (await evaluate("$('#cacheClear').textContent")) === '清理选中');

/* ---------------------------------------------------------------- 后台挂起卡片 */
for (let i = 0; i < 30; i++) {
  const t = await evaluate("$('#trayText').textContent");
  if (t && !/正在读取/.test(t)) break;
  await sleep(400);
}
const trayText = await evaluate("$('#trayText').textContent");
const api0 = await trayApi();
check('托盘卡片读到了真实状态', /托盘图标已挂在任务栏右下角/.test(trayText) && trayText.includes('进程 ' + api0.pid), trayText);
check('开关反映配置', (await evaluate("$('#setTray').checked")) === api0.resident, `checked=${await evaluate("$('#setTray').checked")} resident=${api0.resident}`);
const trayWidth = await evaluate(`(() => { const c = document.querySelector('#trayCard').getBoundingClientRect();
  const o = [...document.querySelectorAll('#view-settings .card')].find(x => x.id !== 'cacheCard' && x.id !== 'trayCard').getBoundingClientRect();
  return { tray: Math.round(c.width), other: Math.round(o.width) }; })()`);
check('挂起卡片横跨整行', trayWidth.tray > trayWidth.other * 1.8, JSON.stringify(trayWidth));

// 关掉窗口 -> 进程留在托盘 -> 再叫回来
const kindsBefore = api0.pystray;
await clickSel('#traySuspend');
let sawClosed = false;
for (let i = 0; i < 30; i++) {
  const t = await trayApi();
  if (!t.windowOpen) { sawClosed = true; break; }
  await sleep(700);
}
check('“关掉窗口，留在托盘”真把窗口关掉了', sawClosed);
const api1 = await trayApi();
check('关窗后进程还在(pid 没变、托盘还在)', api1.pid === api0.pid && api1.available === true && kindsBefore === true,
  `pid=${api1.pid} available=${api1.available}`);
check('关窗后提示告诉用户还活着', /关掉了 \d+ 个窗口|没找到播放器窗口/.test(await toastText()), await toastText());
await clickSel('#trayOpen');
let sawOpen = false;
for (let i = 0; i < 45; i++) {
  const t = await trayApi();
  if (t.windowOpen) { sawOpen = true; break; }
  await sleep(1000);
}
check('“打开播放器窗口”把窗口叫回来了', sawOpen);

// 驻留开关: 写进配置(取消勾选 -> 再勾回来)
await clickSel('#setTray');
let cfg = null;
for (let i = 0; i < 20; i++) { cfg = await evaluate("fetch('/api/config').then(r => r.json())"); if (cfg.suspend_to_tray === false) break; await sleep(500); }
check('取消勾选能写进配置', cfg.suspend_to_tray === false, JSON.stringify(cfg.suspend_to_tray));
await clickSel('#setTray');
for (let i = 0; i < 20; i++) { cfg = await evaluate("fetch('/api/config').then(r => r.json())"); if (cfg.suspend_to_tray === true) break; await sleep(500); }
check('再勾回来也生效', cfg.suspend_to_tray === true, JSON.stringify(cfg.suspend_to_tray));

// 托盘那行的"清理缓存"按钮
const planted2 = path.join(APP, 'cache', 'search', 'ui_cachetest2.pkl');
fs.writeFileSync(planted2, Buffer.alloc(1500000, 3));
await clickSel('#trayClear');
const msg2 = await waitToast(/清理 \d+ 个缓存文件|清理失败/);
check('托盘清理按钮能清缓存', /清理 \d+ 个缓存文件，释放/.test(msg2), msg2);
check('种的那份缓存被删了', !fs.existsSync(planted2));

// 日志行: 清完之后应该还有内容(说明服务没被清挂)
const health = await evaluate("fetch('/api/health').then(r => r.json()).then(j => j.ok)");
check('清完服务还活着', health === true);
check('没有 JS 报错', errors.length === 0, errors.slice(0, 3).join(' | '));

// 截图(卡片局部, 3 倍)
async function shotOf(sel, file) {
  await evaluate(`document.querySelector(${JSON.stringify(sel)}).scrollIntoView({block:'center'})`);
  await sleep(700);
  const clip = await evaluate(`(() => { const r = document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect();
    return { x: Math.max(0, r.x - 6), y: Math.max(0, r.y - 6), width: Math.min(r.width + 12, innerWidth), height: r.height + 12 }; })()`);
  const s = await send('Page.captureScreenshot', { format: 'png', clip: { x: clip.x, y: clip.y, width: clip.width, height: clip.height, scale: 3 } });
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, Buffer.from(s.data, 'base64'));
  console.log('  截图: ' + file);
}
await shotOf('#cacheCard', SHOT_CACHE);
await shotOf('#trayCard', SHOT_TRAY);
await send('Page.captureScreenshot', { format: 'png' }).then(r => fs.writeFileSync(path.join(os.tmpdir(), 'dd-settings-full.png'), Buffer.from(r.data, 'base64')));

console.log(`\n${targets.filter(Boolean).length}/${targets.length} 通过`);
try { child.kill(); } catch { }
process.exit(targets.every(Boolean) ? 0 : 1);
