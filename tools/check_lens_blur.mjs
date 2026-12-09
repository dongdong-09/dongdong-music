/**
 * 判定"卡片有没有实时糊自己背后的东西": 量**播放条**(固定玻璃, 内容从它下面滚过去)。
 *   真·实时折射整页 -> 滚动前后播放条那块玻璃的像素明显变化
 *   折射"提前糊好的壁纸" -> 那块玻璃几乎不动(壁纸是固定的)
 * 用法: node tools/check_lens_blur.mjs
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9359;
const OUT = path.join(process.env.TEMP || os.tmpdir(), 'dd-glass-shots');
const PROFILE = path.join(process.env.TEMP || os.tmpdir(), 'dd-lensblur');
fs.mkdirSync(OUT, { recursive: true });
fs.rmSync(PROFILE, { recursive: true, force: true });
const edge = spawn(EDGE, [`--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  '--app=http://127.0.0.1:8765/', '--window-size=1480,960', '--force-device-scale-factor=1.5',
  '--no-first-run', '--no-default-browser-check'], { stdio: 'ignore' });

let ws, seq = 0; const pending = new Map();
const send = (m, p = {}) => new Promise((res, rej) => { const id = ++seq; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method: m, params: p })); });
const sleep = ms => new Promise(r => setTimeout(r, ms));
const evaluate = async expr => {
  const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result && r.result.value;
};
const shot = async (clip, name) => {
  const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false, clip });
  const f = path.join(OUT, name); fs.writeFileSync(f, Buffer.from(r.data, 'base64')); return f;
};

try {
  let target = null;
  for (let i = 0; i < 40 && !target; i++) {
    await sleep(400);
    try { target = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find(t => t.type === 'page' && t.webSocketDebuggerUrl); } catch { }
  }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); }
  };
  await send('Page.enable'); await send('Runtime.enable');
  await send('Page.bringToFront');
  await send('Emulation.setFocusEmulationEnabled', { enabled: true });
  for (let i = 0; i < 30; i++) {
    if (await evaluate("!!(document.querySelector('#bgPic img, #bgPic video') && window.__lgDebug)")) break;
    await sleep(500);
  }
  console.log('  采样目标(应为 body): ' + await evaluate('(() => { try { const d = __lgDebug(); return d ? String(d[13]) : null } catch (e) { return "err" } })()'));
  console.log('  镜片数: ' + await evaluate('(() => { try { const d = __lgDebug(); return d ? d[8] : null } catch (e) { return null } })()'));

  // 播放条那块玻璃的中间偏左(避开歌词文字, 取一块平坦区)
  const box = await evaluate(`(() => {
    const el = document.querySelector('footer.player.glass');
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return JSON.stringify({ x: r.left, y: r.top, w: r.width, h: r.height });
  })()`);
  if (!box) throw new Error('找不到播放条');
  const b = JSON.parse(box);
  const clip = { x: Math.round(b.x + b.w * 0.06), y: Math.round(b.y + 6), width: 260, height: Math.round(b.h * 0.5), scale: 1.5 };
  console.log('  播放条取样区: ' + JSON.stringify(clip) + '  (播放条 ' + Math.round(b.w) + 'x' + Math.round(b.h) + ')');

  const before = await shot(clip, 'g-bar-before.png');
  const table = await evaluate(`(() => {
    const out = [];
    document.querySelectorAll('#view-reco .glass, #view-reco .topic, .sidebar.glass, footer.player.glass').forEach(el => {
      const cs = getComputedStyle(el);
      out.push({
        el: el.className.split(' ').slice(0, 2).join('.') + '#' + (el.id || '-'),
        plain: el.classList.contains('lg-plain'),          // 没抢到 WebGL 镜片
        bd: (cs.backdropFilter || cs.webkitBackdropFilter || 'none').slice(0, 34),
      });
    });
    return JSON.stringify(out);
  })()`);
  const rows = JSON.parse(table);
  console.log('  卡片 / 玻璃面共 ' + rows.length + ' 个:');
  for (const r of rows) {
    console.log('    ' + (r.plain ? 'CSS 兜底 ' : 'WebGL镜片') + '  ' + r.bd.padEnd(34) + '  ' + r.el);
  }
  const scrolled = await evaluate(`(() => {
    const v = document.querySelector('section.view');
    if (!v) return 'no-view';
    v.scrollTop = Math.min(v.scrollHeight - v.clientHeight, v.scrollTop + 320);
    return String(v.scrollTop);
  })()`);
  await sleep(900);
  const after = await shot(clip, 'g-bar-after.png');
  const full = await send('Page.captureScreenshot', { format: 'png' });
  const fullPath = path.join(OUT, 'g-cards-final.png');
  fs.writeFileSync(fullPath, Buffer.from(full.data, 'base64'));
  console.log('  整窗截图: ' + fullPath);
  console.log('  滚动位移: ' + scrolled);
  console.log('  前: ' + before);
  console.log('  后: ' + after);
} catch (e) {
  console.log('   ! ' + e.message);
} finally {
  try { ws && ws.close(); } catch { }
  try { edge.kill(); } catch { }
}
