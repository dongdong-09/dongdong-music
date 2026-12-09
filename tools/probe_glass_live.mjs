// 验收这四条:
//   1) 切页面不再重建镜片(瞬时), 拖强度/模糊滑块也不重建
//   2) 磨砂颗粒取消 → 高斯模糊 + 可调模糊度
//   3) 两片玻璃重叠时, 上面那一片自动加一档模糊(抽屉/歌词走 CSS, 镜片互相叠走 JS)
//   4) 左侧边栏真的有玻璃
// 用法: node tools/probe_glass_live.mjs
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9341;
const URL = 'http://127.0.0.1:8765/';
const PROFILE = path.join(os.tmpdir(), 'dd-glasslive');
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
const results = [];
let look0 = null;              // 用户原来的外观设置, 出错也要还回去
function check(name, pass, data) { results.push([name, !!pass, data]); console.log(`  ${pass ? '✓' : '✗'} ${name}  ${data === undefined ? '' : JSON.stringify(data)}`); }
const go = v => evaluate(`document.querySelector('.nav-item[data-view="${v}"]').click()`);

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
  const errs = [];
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(m.error.message)) : p.res(m.result); }
    if (m.method === 'Runtime.exceptionThrown') errs.push(m.params.exceptionDetails.text + ' ' + (m.params.exceptionDetails.exception?.description || ''));
  };
  await send('Runtime.enable');
  await send('Page.enable');
  await sleep(9000);            // 等库加载 + 首屏镜片

  look0 = await evaluate("(async () => { const c = await (await fetch('/api/config')).json(); return JSON.stringify(c.appearance || {}); })()");

  console.log('\n[1] 切页面 / 拖滑块 不重建');
  const s0 = await evaluate("__lgDebug()");
  check('首屏镜片挂上了(含侧栏)', s0 && s0[3] >= 18, { lenses: s0 && s0[3], created: s0 && s0[8] });
  await go('settings'); await sleep(1400);
  const s1 = await evaluate("__lgDebug()");
  const newInSettings = s1[8] - s0[8];
  await go('reco'); await sleep(40);
  const s2 = await evaluate("__lgDebug()");
  check('切回推荐页 40ms 内镜片就是齐的(没有重建过程)', s2[3] === s1[3] && s2[4] === s0[4], { lenses: s2[3], 目标元素: s2[4] });
  check('切回推荐页一个镜片都没新建', s2[8] === s1[8], { 设置页首次新建: newInSettings, created: s2[8] });
  await go('settings'); await sleep(800);
  await go('reco'); await sleep(800);
  const s3 = await evaluate("__lgDebug()");
  check('第二遍来回切换: 零新建、镜片数不变(镜片是复用的)', s3[8] === s1[8] && s3[3] === s1[3], { created: s3[8], lenses: s3[3] });
  const c0 = await evaluate("__lgDebug()[8]");
  await evaluate("applyLook({ glass: 78 }); applyLook({ frost: 34 })");
  await sleep(600);
  check('拖玻璃强度/模糊度滑块也不重建', (await evaluate("__lgDebug()[8]")) === c0, { created: c0 });

  console.log('\n[2] 高斯模糊(颗粒取消) + 可调');
  await evaluate("applyLook({ frost: 0 })"); await sleep(400);
  const f0 = await evaluate("__lgFrost('.sidebar')");
  await evaluate("applyLook({ frost: 100 })"); await sleep(400);
  const f100 = await evaluate("__lgFrost('.sidebar')");
  check('模糊度 0 → 清晰', f0 && f0[0] === 0, { frost: f0 && f0[0] });
  check('模糊度 100 → 明显高斯模糊(≥12px)', f100 && f100[0] >= 12, { frost: f100 && f100[0] });
  const grain = await evaluate("getComputedStyle(document.documentElement).getPropertyValue('--frost-grain').trim()");
  check('砂面颗粒已取消(--frost-grain = 0)', grain === '0', { grain });
  await evaluate("applyLook({ frost: 60 })"); await sleep(300);

  console.log('\n[3] 重叠时上面那片自动更糊');
  const cssBlur = await evaluate(`(() => {
    const d = document.getElementById('qDrawer');
    d.classList.remove('hidden'); d.classList.add('open');
    const cs = getComputedStyle(d);
    const root = getComputedStyle(document.documentElement);
    const num = s => { const m = /([0-9.]+)px/.exec(s || ''); return m ? +m[1] : 0; };
    return { drawer: num(cs.backdropFilter || cs.webkitBackdropFilter),
             base: num(root.getPropertyValue('--glass-blur')), over: num(root.getPropertyValue('--over-blur')) };
  })()`);
  check('抽屉盖在卡片上: 模糊 = 基准 + 重叠档', cssBlur.drawer >= cssBlur.base + cssBlur.over - 0.6 && cssBlur.over >= 6,
    { 抽屉模糊: cssBlur.drawer, 基准: cssBlur.base, 重叠档: cssBlur.over });
  // 镜片互相叠(侧栏/播放条/卡片同屏)那一档由 lgOverlap 算, 当前布局不重叠 → 报数字即可
  const ovl = await evaluate("__lgDebug()[9]");
  console.log(`  · 当前布局下互相重叠的镜片数: ${ovl}(正常应为 0: 各块玻璃是分开的, 一旦叠上会自动 +7px)`);

  console.log('\n[4] 侧边栏有玻璃');
  const side = await evaluate("__lgFrost('.sidebar')");
  check('侧栏挂着镜片、有模糊、带边缘白纱', side && side[0] > 0 && /0\.12/.test(String(side[3])), { frost: side && side[0], tint: side && side[3] });
  const box = await evaluate("(() => { const r = document.querySelector('.sidebar').getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; })()");
  check('侧栏尺寸正常(不是被隐藏)', box && box[0] > 100 && box[1] > 200, { box });

  await go('reco'); await sleep(1600);
  await shot('live-reco.png');
  await evaluate(`(() => { const d = document.getElementById('qDrawer'); d.classList.add('hidden'); d.classList.remove('open'); })()`);

  console.log('\n[还原外观设置]');
  await evaluate(`post('/api/config', { appearance: ${look0} })`);
  await sleep(800);
  console.log('   ' + await evaluate("(async () => { const c = await (await fetch('/api/config')).json(); return JSON.stringify(c.appearance || {}); })()"));
  if (errs.length) console.log('   控制台异常: ' + errs.slice(0, 3).join(' | '));

  const bad = results.filter(r => !r[1]);
  console.log(`\n  通过 ${results.length - bad.length}, 失败 ${bad.length}`);
  bad.forEach(b => console.log('   ✗ ' + b[0]));
  console.log('   截图: ' + path.join(OUT, 'live-reco.png'));
  try { child.kill(); } catch { }
  process.exitCode = bad.length ? 1 : 0;
}
main().catch(async e => {
  console.error('探针出错:', e.message);
  // 出错也要把用户的外观设置放回去, 不然会把测试用的值留在 config.json 里
  if (look0) { try { await evaluate(`post('/api/config', { appearance: ${look0} })`); console.log('   已还原外观设置'); } catch { } }
  try { child.kill(); } catch { }
  process.exit(1);
});
