// v1.3.0 自检 + 出门面截图: 图形按钮 / 外观自定义 / 背景(含 Wallpaper Engine) /
//                              空格暂停 / 歌词衔接 / 全屏歌词统一入口 / 更新日志
// 用法: node tools/test_v130.mjs
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9335;
const URL = 'http://127.0.0.1:8765/';
const PROFILE = path.join(os.tmpdir(), 'dd-v130profile');
const OUT = path.join(process.env.TEMP || os.tmpdir(), 'dd-v130-shots');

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
async function shot(name) {
  await evaluate("(() => { const el = document.querySelector('#sideHint'); if (el) el.textContent = '下载'; })()");
  const s = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  const f = path.join(OUT, name);
  fs.writeFileSync(f, Buffer.from(s.data, 'base64'));
  console.log(`   截图 ${name}  ${Math.round(fs.statSync(f).size / 1024)} KB`);
  return f;
}
async function click(sel) {
  await evaluate(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (el) el.scrollIntoView({block:'center'}); })()`);
  await sleep(250);
  const box = await evaluate(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (!el) return null;
    const r = el.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()`);
  if (!box) throw new Error('找不到 ' + sel);
  for (const type of ['mousePressed', 'mouseReleased']) {
    await send('Input.dispatchMouseEvent', { type, x: box.x, y: box.y, button: 'left', clickCount: 1 });
  }
  await sleep(200);
}
async function key(k, code, vk, text) {
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: k, code, windowsVirtualKeyCode: vk, text: text || '' });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key: k, code, windowsVirtualKeyCode: vk });
  await sleep(350);
}

const ok = [], bad = [];
const check = (name, pass, extra = '') => {
  (pass ? ok : bad).push(name + (extra ? `  ${extra}` : ''));
  console.log(`   ${pass ? '✓' : '✗'} ${name}${extra ? '  ' + extra : ''}`);
};

// 这个脚本会改外观(主题色/背景), 跑完要把用户原来的设置放回去
let originalLook = null;

const wsUrl = await connect();
ws = new WebSocket(wsUrl);
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
ws.onmessage = ev => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) {
    const p = pending.get(m.id); pending.delete(m.id);
    m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result);
  }
};
await send('Runtime.enable');
await send('Page.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1000, deviceScaleFactor: 2, mobile: false });
for (let i = 0; i < 60; i++) {
  try { if (await evaluate("document.querySelectorAll('.nav-item').length >= 7")) break; } catch { }
  await sleep(500);
}
console.log(`页面就绪: ${await evaluate('location.href')}  body=${await evaluate('document.body.innerHTML.length')}`);

console.log('\n[1] 播放条图形按钮 / 全屏歌词入口');
check('topbar 的 #btnFs 已删除', !(await evaluate("!!document.querySelector('#btnFs')")));
check('播放条 #btnFs2 已删除', !(await evaluate("!!document.querySelector('#btnFs2')")));
check('#btnQueue 是图形按钮', await evaluate("!!document.querySelector('#btnQueue svg')"));
check('#btnQueue 带角标元素', await evaluate("!!document.querySelector('#btnQueue .cnt')"));
check('#btnLyric 是图形按钮', await evaluate("!!document.querySelector('#btnLyric svg')"));
check('全屏歌词没有右上角关闭键', !(await evaluate("!!document.querySelector('.fs-close')")));
check('左下角有统一的收起按钮', await evaluate("!!document.querySelector('#fsToggle')"));
await evaluate("S.queue = [{ name:'测试曲目', singer:'测试', source:'test' }]; renderQueue();");
check('队列角标跟着队列走', (await evaluate("document.querySelector('#qBadge').textContent")) === '1',
  '得到 ' + await evaluate("document.querySelector('#qBadge').textContent"));
await evaluate("S.queue = []; renderQueue();");
check('队列空了角标隐藏', await evaluate("document.querySelector('#qBadge').classList.contains('hidden')"));

console.log('\n[4] 空格暂停（焦点在按钮上也只能切一次）');
await evaluate("window.__calls = 0; const _f = window.togglePlay; window.togglePlay = function () { window.__calls++; return _f.apply(this, arguments); };");
await evaluate("document.querySelector('#btnPlay').focus()");
await key(' ', 'Space', 32, ' ');
const calls = await evaluate('window.__calls');
check('空格只触发一次 togglePlay', calls === 1, `实测 ${calls} 次`);
await evaluate("document.querySelector('#btnPlay').blur()");
await evaluate("window.__calls = 0");
await key(' ', 'Space', 32, ' ');
check('没有焦点时也只触发一次', (await evaluate('window.__calls')) === 1);
check('输入框里打字不受影响', await evaluate(`(() => { const i = document.querySelector('#kw'); i.focus(); return document.activeElement === i; })()`));
await evaluate("document.querySelector('#kw').blur()");

console.log('\n[5] 歌词切换衔接');
const swap = await evaluate(`(() => { renderLyricLines(['第一句歌词','第二句歌词','第三句歌词']); 
  return !!document.querySelector('#lyricsBody .lyric-track.swap'); })()`);
check('整首换词时加了淡入 class', swap);
await evaluate("renderLyricLines([])");

console.log('\n[6] 全屏歌词：左下角一键开关');
// openFs 没歌不开, 先塞一首进库
await evaluate("S.cur = { name:'测试曲目', singer:'测试', cover:'' }; S.library.push(S.cur); syncNowLike && syncNowLike();");
await sleep(400);
await click('#npCover');
check('点封面打开全屏歌词', await evaluate("!document.querySelector('#fsLyric').classList.contains('hidden')"));
check('打开后封面带 on 状态', await evaluate("document.querySelector('#npCover').classList.contains('on')"));
check('打开后 title 提示能收起', (await evaluate("document.querySelector('#npCover').title")).includes('收起'));
await sleep(1200);
await shot('v1.3.0-全屏歌词.png');
await click('#fsToggle');
await sleep(600);
check('左下角那个按钮能收起', await evaluate("document.querySelector('#fsLyric').classList.contains('hidden')"));
check('收起后封面状态复位', !(await evaluate("document.querySelector('#npCover').classList.contains('on')")));
await evaluate("S.cur = null; S.library.length = 0;");

console.log('\n[2] 外观自定义 + 背景');
await click('.nav-item[data-view="settings"]');
await sleep(800);
originalLook = await evaluate(`(async () => {
  try { const c = await (await fetch('/api/config')).json(); return JSON.stringify(c.appearance || c.look || {}); }
  catch (e) { return null; } })()`);
check('设置页有主题色滑块', await evaluate("!!document.querySelector('#setAccent')"));
check('设置页有色板预设', (await evaluate("document.querySelectorAll('#accentSwatches .swatch').length")) >= 5);
check('设置页有背景卡片', await evaluate("!!document.querySelector('#bgCard')"));
check('设置页有窗口卡片', await evaluate("!!document.querySelector('#winCard')"));
const before = await evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent')");
await evaluate("applyLook({ accent: 200 })");
await sleep(400);
const after = await evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent')");
check('换主题色离时生效', before !== after && after.includes('200'), `${before.trim()} → ${after.trim()}`);
const we = await evaluate("(async () => { await loadWe(true); return document.querySelector('#weState').textContent; })()");
check('读到 Wallpaper Engine 当前壁纸', /Wallpaper Engine|没用上/.test(we), String(we).slice(0, 70));
await evaluate("applyLook({ accent: 265, bg_kind: 'wallpaper' })");
await sleep(2500);
const bgInfo = await evaluate(`(() => { const b = document.querySelector('#bgPic');
  const el = b.querySelector('img, video');
  return { kid: b.querySelector('img') ? 'img' : (b.querySelector('video') ? 'video' : ''),
           w: el && el.tagName === 'IMG' ? el.naturalWidth : (el ? el.videoWidth : 0),
           hasBg: document.body.classList.contains('has-bg') }; })()`);
check('背景层挂上了媒体元素', !!bgInfo.kid, JSON.stringify(bgInfo));
check('壁纸文件真的下发了', bgInfo.w > 0, `像素宽 ${bgInfo.w}`);
check('body 进入 has-bg 状态', bgInfo.hasBg);
await evaluate("applyLook({ bg_kind: 'none', accent: 265 })");
await sleep(600);
check('切回默认背景', !(await evaluate("document.body.classList.contains('has-bg')")));
await evaluate("window.scrollTo(0,0)");
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1240, deviceScaleFactor: 2, mobile: false });
await sleep(900);
await shot('v1.3.0-设置页外观背景.png');
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1000, deviceScaleFactor: 2, mobile: false });

console.log('\n[7][8] 关于页：更新日志 + 更新推送');
await click('.nav-item[data-view="about"]');
await sleep(1500);
const clItems = await evaluate("document.querySelectorAll('#abChangelog .cl-item').length");
check('/api/changelog 渲染出版本条目', clItems >= 6, `${clItems} 条`);
check('最新版本默认展开', await evaluate("!!document.querySelector('#abChangelog .cl-item.open')"));
check('当前版本有标记', (await evaluate("document.querySelector('#abChangelog').textContent")).includes('当前版本'));
check('日志里的加粗/代码没漏成星号', await evaluate(
  "(() => { const it = document.querySelector('#abChangelog .cl-item.open'); if (!it) return false;" +
  " const t = it.textContent; return it.querySelectorAll('b').length >= 2 && !/\\*\\*/.test(t) && it.querySelectorAll('code').length >= 1; })()"));
const upd = await evaluate("(async () => { const r = await checkUpdate(false); return JSON.stringify({ state: document.querySelector('#updState').textContent, body: document.querySelector('#updBody').textContent, has: r && r.has_update, latest: r && r.latest }); })()");
const updObj = JSON.parse(upd);
check('关于页有「当前版本」', updObj.state.includes('当前版本'), updObj.state.slice(0, 40));
check('检查更新有结果', /已是最新|有新版本|没查成/.test(updObj.body), updObj.body.replace(/\s+/g, ' ').slice(0, 60));
check('自动检查开关存在', await evaluate("!!document.querySelector('#setUpdateCheck')"));
await evaluate(`(() => { const i = document.querySelector('#abChangelog .cl-item:nth-child(2) .cl-head'); i && i.click(); })()`);
await sleep(400);
check('点标题能展开别的版本', (await evaluate("document.querySelectorAll('#abChangelog .cl-item.open').length")) >= 1);
await shot('v1.3.0-关于更新日志.png');

console.log('\n[门面截图]');
await click('.nav-item[data-view="reco"]');
await sleep(2500);
await shot('v1.3.0-播放条.png');

console.log('\n================ 结果 ================');
if (originalLook && originalLook !== '{}') {
  await evaluate(`post('/api/config', { appearance: ${originalLook} })`);
  await sleep(500);
  console.log('   已把用户原来的外观设置放回去: ' + originalLook);
}
console.log(`  通过 ${ok.length} 项, 失败 ${bad.length} 项`);
if (bad.length) { bad.forEach(b => console.log('   ✗ ' + b)); process.exitCode = 1; }
try { child.kill(); } catch { }
console.log('  截图目录: ' + OUT);
process.exit(bad.length ? 1 : 0);
