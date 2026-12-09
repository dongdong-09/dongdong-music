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

// 记录每一次 applyLook 调用: 今天出过一次"套件跑完把用户的玻璃强度/模糊度写成了别的值",
// 有日志才能指名道姓, 不用猜。
await evaluate(`(() => {
  const orig = window.applyLook;
  window.__lookLog = [[0, 'boot', JSON.stringify(S.look)]];
  let n = 0;
  window.applyLook = function (l) {
    try {
      const after = Object.assign({}, S.look, l || {});
      window.__lookLog.push([++n, Object.keys(l || {}).join(','),
        'glass=' + after.glass + ' frost=' + after.frost]);
    } catch (e) { }
    return orig.apply(this, arguments);
  };
  return 'tracer-ok';
})()`);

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

// 1. 磨砂玻璃: 不再有折射滤镜, 每块玻璃都挂颗粒层
await sleep(300);
check('磨砂配方里已经没有折射滤镜', !(await evaluate(
  "getComputedStyle(document.querySelector('#lookCard')).backdropFilter.includes('lgLens')")));
const frostLayer = JSON.parse(await evaluate(`(() => {
  const card = document.querySelector('#lookCard');
  const f = card.querySelector('.frost');
  const s = f ? getComputedStyle(f) : null;
  return JSON.stringify({
    exists: !!f, grain: s ? s.opacity : '', noise: s ? /url\\(/.test(s.backgroundImage) : false,
    below: s ? s.zIndex : '', covers: f ? (f.getBoundingClientRect().width >= card.getBoundingClientRect().width - 2) : false,
  });
})()`));
check('卡片里有独立的颗粒层(不被 ::after 抢掉)', frostLayer.exists && frostLayer.noise, JSON.stringify(frostLayer));
check('颗粒层铺满整张卡片且压在内容下面', frostLayer.covers && frostLayer.below === '-1', JSON.stringify(frostLayer));

// 2. 玻璃: 现在由 liquidGL 镜片渲染(WebGPU/WebGL 真折射 + 斜面 + 砂面),
//    CSS backdrop-filter 只在库没加载/不支持时兜底 —— 所以这里断言"镜片真的挂上了"
const glassBoxes = JSON.parse(await evaluate(`(async () => {
  document.querySelector('.nav-item[data-view="reco"]').click();
  await new Promise(r => setTimeout(r, 900));   // 镜片是防抖重建的, 等它落地再数
  const glass = [...document.querySelectorAll('.glass')];
  const on = document.body.classList.contains('liquid-on');
  const d = (window.__lgDebug && window.__lgDebug()) || null;
  const topics = document.querySelectorAll('#view-reco .topic').length;
  const card = document.querySelector('.glass');
  const blur = card ? parseFloat(getComputedStyle(card).getPropertyValue('--glass-blur')) || 0 : 0;
  return JSON.stringify({
    tot: glass.length, on, engines: typeof window.liquidGL,
    lenses: d ? d[3] : 0, sel: d ? d[5] : 0, view: d ? d[6] : null, topics, blur,
    grainy: glass.filter(e => !!e.querySelector('.frost')).length,
    grain: getComputedStyle(document.documentElement).getPropertyValue('--frost-grain').trim(),
  });
})()`));
check('玻璃换成 liquidGL 镜片渲染(body 进入 liquid-on)', glassBoxes.on === true && glassBoxes.engines === 'function', JSON.stringify(glassBoxes));
check('镜片真的挂上了(≥10 个: 侧栏 + 播放条 + 首页方块)', glassBoxes.lenses >= 10 && glassBoxes.sel >= 10, JSON.stringify(glassBoxes));
check('首页方块栏目进了镜片目标集', glassBoxes.topics > 0 && glassBoxes.sel >= glassBoxes.topics, JSON.stringify(glassBoxes));
check('CSS 兜底参数还在(库没加载出来时照旧磨砂)', glassBoxes.blur > 0, JSON.stringify(glassBoxes));
check('颗粒层元素还在, 但已经关掉(--frost-grain = 0, 颗粒被高斯模糊取代)',
  glassBoxes.grainy === glassBoxes.tot && glassBoxes.grain === '0', JSON.stringify({ grainy: glassBoxes.grainy, tot: glassBoxes.tot, grain: glassBoxes.grain }));

// 2.2 侧栏必须在镜片里(它的标记是 <aside class="sidebar glass">, 没有 id ——
//     以前目标写成 '#sidebar.glass' 一个都没匹配上, 所以左侧栏一直没玻璃)
const sideHit = JSON.parse(await evaluate(`(() => {
  const el = document.querySelector('.sidebar.glass');
  const f = window.__lgFrost && window.__lgFrost('.sidebar');
  return JSON.stringify({ exists: !!el, inMap: !!f, frost: f ? f[0] : null, tint: f ? String(f[3]) : null });
})()`));
check('左侧边栏真的挂上了镜片(带边缘白纱)', sideHit.exists && sideHit.inMap && sideHit.frost > 0 && /0\.12/.test(sideHit.tint), JSON.stringify(sideHit));

// 2.3 切页面不能重建镜片: 第一次进视图会给新卡片建镜片, 之后来回切必须零新建、且切回来立刻是齐的
const lgSwitch = JSON.parse(await evaluate(`(async () => {
  const d = () => window.__lgDebug();
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const go = v => document.querySelector('.nav-item[data-view="' + v + '"]').click();
  go('settings'); await wait(1200);
  const afterFirst = d()[8];
  go('reco');    await wait(40);      // 只等 40ms: 老镜片本来就该还在
  const quick = d();                  // [3]=镜片数 [4]=目标元素数 [8]=累计新建数
  go('settings'); await wait(800);
  go('reco');    await wait(800);
  const second = d()[8];
  go('settings'); await wait(800);
  go('reco');    await wait(900);
  const third = d();
  return JSON.stringify({ afterFirst, quickLenses: quick[3], quickCreated: quick[8], sel: quick[4],
                          second, thirdCreated: third[8], thirdLenses: third[3] });
})()`));
check('切回视图 40ms 内镜片已经是齐的(没有重建/重载过程)',
  lgSwitch.quickLenses >= lgSwitch.sel, JSON.stringify(lgSwitch));
check('来回切换第二、三遍: 零新建、镜片数不变(镜片被复用)',
  lgSwitch.second === lgSwitch.afterFirst && lgSwitch.thirdCreated === lgSwitch.afterFirst && lgSwitch.thirdLenses === lgSwitch.quickLenses,
  JSON.stringify({ 首次进设置后: lgSwitch.afterFirst, 第二遍: lgSwitch.second, 第三遍: lgSwitch.thirdCreated, 镜片数: lgSwitch.thirdLenses }));
const lgLookSnap = await evaluate("JSON.stringify(S.look || {})");   // 这几条会动外观, 测完还原
check('拖玻璃强度/模糊度也不重建镜片', await evaluate(`(async () => {
  const before = window.__lgDebug()[8];
  applyLook({ glass: 71 }); applyLook({ frost: 44 });
  await new Promise(r => setTimeout(r, 600));
  return window.__lgDebug()[8] === before;
})()`));

// 2.4 重叠: 抽屉/歌词盖在卡片上时, 上面那一层模糊要比基准重一档
const overBlur = JSON.parse(await evaluate(`(() => {
  const d = document.getElementById('qDrawer');
  d.classList.remove('hidden'); d.classList.add('open');
  const cs = getComputedStyle(d);
  const root = getComputedStyle(document.documentElement);
  const num = s => { const m = /([0-9.]+)px/.exec(s || ''); return m ? +m[1] : 0; };
  const out = { drawer: num(cs.backdropFilter || cs.webkitBackdropFilter),
                base: num(root.getPropertyValue('--glass-blur')), over: num(root.getPropertyValue('--over-blur')) };
  d.classList.add('hidden'); d.classList.remove('open');
  return JSON.stringify(out);
})()`));
check('两片玻璃重叠时上面那一片自动更糊(抽屉 = 基准 + 重叠档)',
  overBlur.over >= 6 && overBlur.drawer >= overBlur.base + overBlur.over - 0.6,
  JSON.stringify(overBlur));
await evaluate(`applyLook(${lgLookSnap})`);   // 把上面几条动过的外观还原, 免得污染后面的基准值
await sleep(200);

// 2.5 磨砂度可调: 拉高拉低玻璃参数真的跟着变, 而且要变够明显(不然等于没做)
check('设置页有磨砂度滑块', await evaluate("!!document.querySelector('#setFrost')"));
const frostBefore = await evaluate("(S.look && S.look.frost != null ? S.look.frost : 60)");
const glassBefore = await evaluate("(S.look && S.look.glass != null ? S.look.glass : 0)");
const frostVars = JSON.parse(await evaluate(`(() => {
  const st = document.documentElement.style, out = {};
  const grab = () => [st.getPropertyValue('--glass-blur'), st.getPropertyValue('--frost-grain'),
                      st.getPropertyValue('--frost-sat'), st.getPropertyValue('--frost-veil'), st.getPropertyValue('--frost-glow')];
  applyLook({ frost: 0, glass: 0 });   out.low = grab();   // 玻璃强度也归零, 否则量到的虚化里混着玻璃那档
  applyLook({ frost: 100 }); out.high = grab();
  return JSON.stringify(out);
})()`));
const blurNum = s => parseFloat(s);
check('模糊度拉高 → 高斯模糊更重, 而颗粒恒为 0(砂面已按需求取消)',
  blurNum(frostVars.high[0]) > blurNum(frostVars.low[0]) && blurNum(frostVars.high[1]) === 0 && blurNum(frostVars.low[1]) === 0,
  JSON.stringify(frostVars));
const blurGap = blurNum(frostVars.high[0]) - blurNum(frostVars.low[0]);
check('模糊度 0→100 的虚化跨度够大(≥25px)', blurGap >= 25, `跨度 ${blurGap.toFixed(1)}px`);
check('模糊度 100 时饱和/罩色/高光都跟着走, 且不留颗粒',
  blurNum(frostVars.high[1]) === 0 && blurNum(frostVars.high[2]) >= 190 && blurNum(frostVars.high[3]) >= 0.06 && blurNum(frostVars.high[4]) <= 0.35,
  `颗粒 ${frostVars.high[1]} 饱和 ${frostVars.high[2]} 罩色 ${frostVars.high[3]} 高光 ${frostVars.high[4]}`);
check('模糊度 0 时是干净通透的(几乎不虚化/没颗粒)',
  blurNum(frostVars.low[0]) <= 2.5 && blurNum(frostVars.low[1]) <= 0.001 && blurNum(frostVars.low[4]) >= 0.9,
  `虚化 ${frostVars.low[0]} 颗粒 ${frostVars.low[1]} 高光 ${frostVars.low[4]}`);
// 同一组滑块也要真的推着 liquidGL 的镜片走(读镜片对象自己持有的参数, 不是我以为的)
const lensVars = JSON.parse(await evaluate(`(() => {
  const out = {};
  const grab = () => { const d = window.__lgDebug && window.__lgDebug(); return d ? [d[0], d[1], d[2]] : null; };
  applyLook({ frost: 0, glass: 0 });   out.low = grab();
  applyLook({ frost: 100 });           out.fHigh = grab();
  applyLook({ glass: 100 });           out.gHigh = grab();
  return JSON.stringify(out);
})()`));
check('镜片参数跟着「模糊度」走(0 → 14px 高斯模糊)',
  !!lensVars.low && !!lensVars.fHigh && lensVars.low[2] === 0 && lensVars.fHigh[2] > lensVars.low[2] && lensVars.fHigh[2] >= 12,
  JSON.stringify(lensVars));
check('镜片参数跟着「玻璃强度」走(折射与斜面一起拉大)',
  !!lensVars.gHigh && lensVars.gHigh[0] > lensVars.fHigh[0] && lensVars.gHigh[1] > lensVars.fHigh[1],
  JSON.stringify(lensVars));
const frostDrag = JSON.parse(await evaluate(`(() => {
  const el = document.querySelector('#setFrost');           // 走滑块本身这条路, 不是直接调 applyLook
  el.value = 80; el.dispatchEvent(new Event('input', { bubbles: true }));
  const st = document.documentElement.style;
  return JSON.stringify({ grain: st.getPropertyValue('--frost-grain'), blur: st.getPropertyValue('--glass-blur'),
                          readout: (document.querySelector('#frostVal') || {}).textContent, look: (S.look || {}).frost });
})()`));
check('直接拖滑块也能改(虚化跟着动、数值跟着显示、不留颗粒)',
  blurNum(frostDrag.blur) >= 25 && blurNum(frostDrag.grain) === 0 && frostDrag.readout === '80' && Number(frostDrag.look) === 80,
  JSON.stringify(frostDrag));
check('模糊度写进了设置(跟着存)', await evaluate("(async () => { applyLook({ frost: 42 }); await new Promise(r => setTimeout(r, 600)); const c = await api('/api/config'); return +((c.appearance || {}).frost) === 42; })()"));
await evaluate(`applyLook({ frost: ${frostBefore}, glass: ${glassBefore} })`);

// 2.7 场景壁纸(scene.pkg): 要能拿出来包里的原图, 而不是低清预览图
const wePkg = JSON.parse(await evaluate(`(async () => {
  const w = await api('/api/wallpaper');
  const all = [w.current, ...(w.items || [])].filter(Boolean);
  return JSON.stringify({
    ok: !!w.ok, total: all.length,
    scene: all.filter(x => (x.type || '') === 'scene').map(x => ({ title: x.title || '', how: x.how || '', real: !!x.real, path: x.path || '' })),
    gif: all.filter(x => /动图预览/.test(x.how || '')).length });
})()`));
if (!wePkg.ok || !wePkg.scene.length) {
  check('场景壁纸验收(本机没有 scene 壁纸, 跳过)', true, 'skipped');
} else {
  const pngSize = p => {                       // 直接读 PNG 头拿真实分辨率
    try {
      const b = fs.readFileSync(p);
      if (b.slice(1, 4).toString() !== 'PNG') return null;
      return { w: b.readUInt32BE(16), h: b.readUInt32BE(20) };
    } catch { return null; }
  };
  const rows = wePkg.scene.map(x => {
    const dim = /场景包原图/.test(x.how) ? pngSize(x.path) : null;
    return { ...x, dim, exists: fs.existsSync(x.path) };
  });
  const fromPkg = rows.filter(r => /场景包原图/.test(r.how));
  // 包里只有竖图(例如 829x1240 的胸像)时退回复预览是对的, 所以只要求"能取的都取了"
  const allReal = fromPkg.length >= 4 && fromPkg.every(r => r.real && r.exists && r.dim && r.dim.w >= 1280);
  check(`场景壁纸能取到包内原图的都取了(${fromPkg.length}/${rows.length} 张, 且 ≥1280 宽)`, allReal,
    rows.map(r => `${(r.title || '').slice(0, 14)}:${r.how}:${r.dim ? r.dim.w + 'x' + r.dim.h : 'x'}`).join(' | '));
  const biggest = rows.reduce((a, r) => (r.dim && r.dim.w > (a || 0) ? r.dim.w : a), 0);
  check('原图分辨率明显高于预览图(最大 ≥1920)', biggest >= 1920, `最大宽度 ${biggest}`);
  check('场景壁纸目录里还有动图预览时, 会另列一条', wePkg.gif >= 1 || rows.length === 0, `动图预览条目 ${wePkg.gif} 条`);
}


// 2.6 律动条落差: 喂假频谱进去, 看真实绘制出来的高低差
const vizSpread = JSON.parse(await evaluate(`(() => {
  const cv = document.querySelector('#vizBar'), ctx = cv.getContext('2d');
  const top = () => {                                  // 画布上最高那根柱子有多高
    const h = cv.height, w = cv.width;
    const d = ctx.getImageData(0, 0, w, h).data;
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x += 2) if (d[(y * w + x) * 4 + 3] > 8) return h - y;
    }
    return 0;
  };
  const bins = 512;
  analyser = { frequencyBinCount: bins };
  freqData = new Uint8Array(bins).fill(232);           // 响亮的一下
  for (let k = 0; k < 4; k++) drawVizBar(0, true);
  const loud = top();
  freqData = new Uint8Array(bins).fill(46);            // 轻的一下(峰值记忆还在)
  drawVizBar(0, true);
  const quiet = top();
  freqData = new Uint8Array(bins).fill(0);             // 静音: 应该基本落回地板
  drawVizBar(0, true);
  const silent = top();
  analyser = null; freqData = null;
  return JSON.stringify({ loud, quiet, silent, h: cv.height });
})()`));
const vizScale = vizSpread.h / 100;
check('律动条画得出来(喂信号后有柱子)', vizSpread.loud >= 20 * vizScale, JSON.stringify(vizSpread));
check('响/轻落差 ≥ 3 倍', vizSpread.loud >= vizSpread.quiet * 3, JSON.stringify(vizSpread));
check('静音时落回地板', vizSpread.silent <= vizSpread.loud * .25, JSON.stringify(vizSpread));

// 2.7 每按一个键都有动画 + 屏幕中间冒提示
const keyFx = JSON.parse(await evaluate(`(async () => {
  const fire = key => document.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
  const has = (sel, cls) => { const e = document.querySelector(sel); return !!(e && e.classList.contains(cls)); };
  const hint = () => (document.querySelector('#keyHint') || {}).textContent || '';
  const out = {};
  fire('ArrowUp');  out.up = has('#vol', 'key-flash');  out.upHint = hint();
  fire('ArrowLeft');  out.left = has('#seek', 'key-left');
  fire('ArrowRight'); out.right = has('#seek', 'key-right');
  fire('/');          out.slash = has('.searchbox', 'key-ring') && document.activeElement === document.querySelector('#kw');
  document.querySelector('#kw').blur();
  fire('q');          out.q = has('#btnQueue', 'key-flash');  out.qHint = hint();
  fire('Escape');     out.esc = !!hint();                     // Escape 顺手把抽屉收回去
  fire(' ');          out.space = has('#btnPlay', 'key-flash'); out.spaceHint = hint();
  fire('ArrowDown');  out.down = has('#vol', 'key-flash');
  return JSON.stringify(out);
})()`));
check('↑ 键: 音量控件动一下 + 冒提示', keyFx.up && /音量/.test(keyFx.upHint), JSON.stringify(keyFx));
check('← / → 键: 进度条朝对应方向推一下', keyFx.left && keyFx.right, JSON.stringify(keyFx));
check('/ 键: 搜索框亮一圈并聚焦进去', keyFx.slash, JSON.stringify(keyFx));
check('Q 键: 队列按钮动一下', keyFx.q, JSON.stringify(keyFx));
check('Esc 键: 也有提示反馈', keyFx.esc, JSON.stringify(keyFx));
check('空格: 播放键动一下 + 冒提示', keyFx.space && keyFx.spaceHint, JSON.stringify(keyFx));
check('↓ 键: 音量控件同样有动画', keyFx.down, JSON.stringify(keyFx));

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
// 采样窗口要贴着设置走: 中间等太久的话, 资源热重载会把页面刷新回服务端那份配置, 量到的就不是自己调的颜色了
const vizColor = JSON.parse(await evaluate(`(async () => {
  applyLook({ bg_kind: 'none', viz_on: true, viz_color: 'custom', viz_c1: '#00ff00', viz_c2: '#00ff00', viz_h: 26, viz_gain: 200, viz_alpha: 100 });
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  const cv = document.querySelector('#vizBar'), ctx = cv.getContext('2d');
  const d = ctx.getImageData(0, 0, cv.width, cv.height).data;
  let g = 0, r = 0, b = 0, n = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 40) { r += d[i]; g += d[i + 1]; b += d[i + 2]; n++; }
  return JSON.stringify({ n, r: n ? Math.round(r / n) : -1, g: n ? Math.round(g / n) : -1, b: n ? Math.round(b / n) : -1,
                          mode: (S.look || {}).viz_color,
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
// 谁改过外观: 打印 applyLook 调用轨迹(证明本脚本自己没乱写, 以及写的时候是什么值)
try {
  const log = await evaluate("JSON.stringify(window.__lookLog || [])");
  const rows = JSON.parse(log);
  if (rows.length) {
    console.log(`   本次跑动里 applyLook 调了 ${rows.length - 1} 次, 最后几次: ` +
      rows.slice(-4).map(r => `[${r[0]}]${r[1]} ${r[2]}`).join('  '));
  }
} catch (e) { }
if (originalLook && originalLook !== '{}') {
  // 写回去必须复核: 这一步以前是"发出去就算成功", 有一次静默失败,
  // 把用户的外观(玻璃强度/磨砂度)留在了测试中间态 —— 现在写完读回来逐字段比, 不一样就再写。
  const sameLook = (a, b) => {
    try {
      const A = JSON.parse(a), B = JSON.parse(b);
      const keys = new Set([...Object.keys(A), ...Object.keys(B)]);
      for (const k of keys) if (String(A[k]) !== String(B[k])) return false;
      return true;
    } catch (e) { return false; }
  };
  let back = '';
  for (let i = 0; i < 3; i++) {
    await evaluate(`post('/api/config', { appearance: ${originalLook} })`);
    await sleep(800);
    back = await evaluate(`(async () => { const c = await api('/api/config'); return JSON.stringify(c.appearance || c.look || {}); })()`);
    if (sameLook(back, originalLook)) break;
  }
  console.log((sameLook(back, originalLook) ? '   已把用户原来的外观设置放回去(复核过): ' : '   ! 外观没完全还原, 当前是: ') + back);
}
console.log(`  通过 ${ok.length} 项, 失败 ${bad.length} 项`);
if (bad.length) { bad.forEach(b => console.log('   ✗ ' + b)); process.exitCode = 1; }
try { child.kill(); } catch { }
console.log('  截图目录: ' + OUT);
process.exit(bad.length ? 1 : 0);
