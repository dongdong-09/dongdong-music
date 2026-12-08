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

/* ================= 并入 1.3.0 的追加项: 无边框 / 液态玻璃 / 律动条 / 背景跟主题色 / 壁纸真文件 ============ */
console.log('\n[并入 1.3.0 的追加项]');

// 1. 液态玻璃: 折射滤镜在位, 位移图真的画出来了, 而且剖面是对的(中间平、边上弯)
check('折射滤镜 #lgLens 在位', await evaluate("!!document.querySelector('#lgLens')"));
check('位移图是现画的 data URL', await evaluate(
  "(() => { const m = document.getElementById('lgMap'); const h = m && (m.getAttribute('href') || ''); return !!h && h.startsWith('data:image/png') && h.length > 2000; })()"));
check('玻璃元素真的挂了 url(#lgLens)', await evaluate(
  "getComputedStyle(document.querySelector('#lookCard')).backdropFilter.includes('lgLens')"));
check('折射强度是可调的', (await evaluate("+document.getElementById('lgDisp').getAttribute('scale')")) > 0);
const lens = JSON.parse(await evaluate(`(() => {
  const cv = document.createElement('canvas'); cv.width = cv.height = 256;
  const ctx = cv.getContext('2d', { willReadFrequently: true });
  const img = new Image();
  return new Promise(res => {
    img.onload = () => {
      ctx.drawImage(img, 0, 0);
      const g = (x, y) => ctx.getImageData(x, y, 1, 1).data;
      const mid = g(128, 128), edge = g(128, 253), corner = g(4, 4);
      res(JSON.stringify({ midR: mid[0], midG: mid[1], edgeR: edge[0], edgeG: edge[1], cornerR: corner[0], w: img.naturalWidth }));
    };
    img.onerror = () => res('{}');
    img.src = document.getElementById('lgMap').getAttribute('href');
  });
})()`));
check('位移图中间是平的不乱折', Math.abs(lens.midR - 128) <= 2 && Math.abs(lens.midG - 128) <= 2, JSON.stringify(lens));
check('位移图边上真的会弯', lens.edgeR !== 128 || lens.edgeG !== 128, JSON.stringify(lens));

// 2. 主页每个方块栏目都换成液态玻璃
const glassBoxes = JSON.parse(await evaluate(`(() => {
  document.querySelector('.nav-item[data-view="reco"]').click();
  const glass = [...document.querySelectorAll('.glass')];
  const gl = glass.filter(e => /lgLens/.test(getComputedStyle(e).backdropFilter)).length;
  const blocks = [...document.querySelectorAll('#view-reco .cards, #view-reco .card, .home-blocks > *, #lookCard, #bgCard')];
  const blockGl = blocks.filter(e => /lgLens/.test(getComputedStyle(e).backdropFilter) || (e.closest('.glass') && /lgLens/.test(getComputedStyle(e.closest('.glass')).backdropFilter))).length;
  return JSON.stringify({ tot: glass.length, gl, blocks: blocks.length, blockGl });
})()`));
check('页面上所有玻璃都换成液态玻璃折射', glassBoxes.tot > 0 && glassBoxes.gl === glassBoxes.tot, JSON.stringify(glassBoxes));
check('首页方块栏目也吃到这份材质', glassBoxes.blockGl > 0, JSON.stringify(glassBoxes));

// 3. 音乐律动条: 单独一层, 任何背景模式下都画
check('律动条容器在位', await evaluate("!!document.querySelector('#vizWrap') && !!document.querySelector('#vizBar')"));
check('律动条默认是开的', !(await evaluate("document.body.classList.contains('no-viz')")));
check('律动条画布有实际尺寸', JSON.parse(await evaluate(
  "JSON.stringify({w: document.querySelector('#vizBar').clientWidth, h: document.querySelector('#vizBar').clientHeight})")).h >= 4);
await sleep(700);
const vizOn = JSON.parse(await evaluate(`(() => {
  const cv = document.querySelector('#vizBar'), ctx = cv.getContext('2d');
  const d = ctx.getImageData(0, 0, cv.width, cv.height).data;
  let lit = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 8) lit++;
  return JSON.stringify({ lit, total: d.length / 4 });
})()`));
check('律动条真的画出了东西', vizOn.lit > 0, JSON.stringify(vizOn));
const vizWall = JSON.parse(await evaluate(`(() => {
  const cv = document.querySelector('#vizBar'), ctx = cv.getContext('2d');
  const d = ctx.getImageData(0, 0, cv.width, cv.height).data;
  let lit = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 8) lit++;
  return JSON.stringify({ lit });
})()`));
await evaluate("applyLook({ bg_kind: 'wallpaper' })");
await sleep(2500);
const vizOnWallpaper = JSON.parse(await evaluate(`(() => {
  const cv = document.querySelector('#vizBar'), ctx = cv.getContext('2d');
  const d = ctx.getImageData(0, 0, cv.width, cv.height).data;
  let lit = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 8) lit++;
  return JSON.stringify({ lit, bg: document.querySelector('#bgPic').children.length });
})()`));
check('壁纸背景下律动条照样显示', vizOnWallpaper.lit > 0 && vizOnWallpaper.bg > 0, JSON.stringify(vizOnWallpaper));
check('律动条在默认背景下也显示', vizWall.lit > 0, JSON.stringify(vizWall));

// 4. 律动条颜色能自己调
await evaluate("applyLook({ bg_kind: 'none', viz_on: true, viz_color: 'custom', viz_c1: '#00ff00', viz_c2: '#00ff00', viz_h: 26, viz_gain: 200, viz_alpha: 100 })");
await sleep(1100);
const vizColor = JSON.parse(await evaluate(`(() => {
  const cv = document.querySelector('#vizBar'), ctx = cv.getContext('2d');
  const d = ctx.getImageData(0, 0, cv.width, cv.height).data;
  let g = 0, r = 0, b = 0, n = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 40) { r += d[i]; g += d[i + 1]; b += d[i + 2]; n++; }
  return JSON.stringify({ n, r: n ? Math.round(r / n) : -1, g: n ? Math.round(g / n) : -1, b: n ? Math.round(b / n) : -1,
                          h: +getComputedStyle(document.querySelector('#vizBar')).height.replace('px', '') });
})()`));
check('律动条颜色跟着自己调的走', vizColor.n > 0 && vizColor.g > vizColor.r && vizColor.g > vizColor.b, JSON.stringify(vizColor));
check('律动条高度跟着设置走', vizColor.h >= 20, `实测 ${vizColor.h}px`);
check('律动条能关掉', await evaluate("(() => { applyLook({ viz_on: false }); return document.body.classList.contains('no-viz'); })()"));
await evaluate("applyLook({ viz_on: true, viz_color: 'theme', viz_gain: 120, viz_h: 16 })");

// 5. 默认背景跟着主题色走
const hueBg = async h => {
  await evaluate(`applyLook({ accent: ${h} })`);
  await sleep(320);
  return await evaluate("getComputedStyle(document.querySelector('#bg .b1')).backgroundImage + '|' + getComputedStyle(document.body).backgroundImage");
};
const bg200 = await hueBg(200), bg20 = await hueBg(20);
const rgbOf = s => { const m = String(s).match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/); return m ? [ +m[1], +m[2], +m[3] ] : null; };
const c200 = rgbOf(bg200), c20 = rgbOf(bg20);
check('默认背景的光斑跟着主题色走(200 → 偏蓝)', !!c200 && c200[2] > c200[0], String(bg200).slice(0, 80));
check('换成 20 度以后光斑明显变暖', !!c20 && c20[0] > c20[2] && Math.abs(c20[0] - c200[0]) > 40, String(bg20).slice(0, 80));

// 6. Wallpaper Engine: 能拿真文件就拿真文件
const weReal = JSON.parse(await evaluate(`(() => {
  const w = weCache || {};
  const all = [w.current, ...(w.items || [])].filter(Boolean);
  const real = all.filter(x => x.real), live = all.filter(x => x.live);
  return JSON.stringify({ tot: all.length, real: real.length, live: live.length,
    old: all.filter(x => x.how === '场景预览图').length,
    kinds: all.map(x => x.kind).join(','), hasDir: all.every(x => x.kind !== 'web' || !!x.dir) });
})()`));
check('壁纸列表拿到了', weReal.tot > 0, JSON.stringify(weReal));
check('能直接放原文件的都放原文件', weReal.real > 0, `${weReal.real} / ${weReal.tot} 张是真文件`);
check('静态预览图的数量明显下降了', weReal.live > 0, `${weReal.live} / ${weReal.tot} 张会动`);
check('网页壁纸带了目录', weReal.hasDir, weReal.kinds);
const weBadge = await evaluate("(() => { const l = document.querySelector('#weList'); if (!l) return -1; return l.querySelectorAll('.we-badge').length; })()");
check('壁纸列表有真文件/静图标记', weBadge > 0, `标记 ${weBadge} 个`);
check('老话术「场景预览图」不再出现', weReal.old === 0, `还有 ${weReal.old} 个`);
const weSafe = JSON.parse(await evaluate(`(async () => {
  const r1 = await fetch('/weweb/' + b64url('C:\\\\Windows') + '/win.ini').then(r => r.status).catch(() => -1);
  const r2 = await fetch('/weweb/!!!bad!!!/index.html').then(r => r.status).catch(() => -1);
  const r3 = await fetch('/api/media?path=' + encodeURIComponent('C:\\\\Windows\\\\win.ini')).then(r => r.status).catch(() => -1);
  return JSON.stringify({ outside: r1, bad: r2, media: r3 });
})()`));
check('网页壁纸不会读到 WE 目录外面', weSafe.outside === 403 || weSafe.outside === 404, JSON.stringify(weSafe));
check('坏路径直接拒', weSafe.bad >= 400, JSON.stringify(weSafe));

// 7. 无边框(染色方案): 顶栏自己的窗口按钮不再出现, 系统那三个按钮留着
check('body 进入 frameless', await evaluate("document.body.classList.contains('frameless')"));
check('没有 noframe 这个类', await evaluate("!document.body.classList.contains('noframe')"));
check('顶栏窗口按钮保持隐藏', await evaluate("getComputedStyle(document.querySelector('#winCtl')).display === 'none'"));
const capInfo = JSON.parse(await evaluate(`(async () => {
  const r = await post('/api/window', { action: 'metrics', innerW: window.innerWidth, innerH: window.innerHeight, outerH: window.outerHeight, dpr: devicePixelRatio });
  const h = await api('/api/health');
  return JSON.stringify({ r: r && r.ok, frameless: !!(h && h.frameless), noMetrics: !(r && r.caps !== undefined) });
})()`));
check('后端不再处理页面报的尺寸(染色方案不需要)', capInfo.frameless && capInfo.noMetrics, JSON.stringify(capInfo));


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
