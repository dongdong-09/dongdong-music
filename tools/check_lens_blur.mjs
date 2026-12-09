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
  // 滚动 70 帧的帧时间: SVG 位移滤镜加在几十个玻璃面上, 必须确认没把滚动拖卡
  const fps = await evaluate(`(async () => {
    const v = document.querySelector('section.view');
    if (!v) return 'no-view';
    const t = []; let last = performance.now(), n = 0;
    await new Promise(res => {
      const step = () => {
        const now = performance.now(); t.push(now - last); last = now; n++;
        v.scrollTop += 3;
        if (n < 70) requestAnimationFrame(step); else res();
      };
      requestAnimationFrame(step);
    });
    t.shift(); t.sort((a, b) => a - b);
    const q = p => t[Math.min(t.length - 1, Math.floor(t.length * p))];
    return JSON.stringify({ 中位: +q(0.5).toFixed(1), p95: +q(0.95).toFixed(1),
      最差: +t[t.length - 1].toFixed(1), 超33ms: t.filter(x => x > 33).length, 帧数: t.length });
  })()`);
  console.log('  滚动帧时间(ms): ' + fps);
  const vars = await evaluate(`(() => {
    const rs = getComputedStyle(document.documentElement);
    return JSON.stringify({
      glassBlur: rs.getPropertyValue('--glass-blur').trim(),
      lgPlainBlur: rs.getPropertyValue('--lg-plain-blur').trim(),
      frostSat: rs.getPropertyValue('--frost-sat').trim(),
      refractScale: (document.querySelector('#ddRefract feDisplacementMap') || {}).scale ?
        document.querySelector('#ddRefract feDisplacementMap').getAttribute('scale') : 'no-filter',
    });
  })()`);
  console.log('  关键变量: ' + vars);
  const table = await evaluate(`(() => {
    const seen = new Map();
    document.querySelectorAll('.glass, .topic, .pl-item, .pl-top, .we-card, .row, .cl-head, .qd-item, [class*=glass]').forEach(el => {
      const cs = getComputedStyle(el);
      const key = (el.className || '(无类名)').toString().split(' ').filter(c => c && !/lg-plain|lg-lens/.test(c)).join('.') || '(无类名)';
      const bd = cs.backdropFilter || cs.webkitBackdropFilter || 'none';
      const kind = /none/.test(bd) ? 'none' : (/url\\(/.test(bd) ? 'url(折射)' : 'blur(纯糊)');
      const k = key + '  ->  ' + kind;
      const o = seen.get(k) || { n: 0, bd };
      o.n++;
      seen.set(k, o);
    });
    return JSON.stringify([...seen.entries()].map(([k, v]) => k + '   x' + v.n + '   [' + v.bd.slice(0, 40) + ']').sort());
  })()`);
  console.log('  全站玻璃面/卡片类名统计:');
  for (const line of JSON.parse(table)) console.log('    ' + line);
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
