/**
 * 只验一件事: 批量渲染进来的列表条目, 会不会被"进场补间"的观察器接住。
 * 一次性往真实容器里塞 3 个 .row, 看它们有没有拿到 just-in / --i / animation-name。
 * 顺便看单塞 1 个时**不该**被接住(状态更新不该闪)。
 *
 * 用法: node tools/check_stagger.mjs
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const URL_ = process.argv[2] || 'http://127.0.0.1:8765/';
const PORT = 9353;
const PROFILE = path.join(process.env.TEMP || os.tmpdir(), 'dd-stagger');
fs.rmSync(PROFILE, { recursive: true, force: true });
const edge = spawn(EDGE, [`--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  `--app=${URL_}`, '--window-size=1360,900', '--no-first-run', '--no-default-browser-check'], { stdio: 'ignore' });

let ws, seq = 0; const pending = new Map();
const send = (m, p = {}) => new Promise((res, rej) => { const id = ++seq; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method: m, params: p })); });
const evaluate = async e => {
  const r = await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
  return r.result.value;
};
const sleep = ms => new Promise(r => setTimeout(r, ms));

try {
  let target = null;
  for (let i = 0; i < 40 && !target; i++) {
    await sleep(500);
    try { target = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find(t => t.type === 'page' && t.webSocketDebuggerUrl); } catch { }
  }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); } };
  await send('Runtime.enable');
  for (let i = 0; i < 40; i++) { try { if (await evaluate("!!document.querySelector('#results')")) break; } catch { } await sleep(400); }
  await send('Page.bringToFront');
  await sleep(1200);

  const probe = async (n, sel, mode) => JSON.stringify(await evaluate(`(async () => {
    const box = document.querySelector(${JSON.stringify(sel)}); if (!box) return 'no-container';
    if (${JSON.stringify(mode)} === 'batch') {
      // 真实渲染路径: innerHTML/fragment 一次性塞进去 —— 观察器收到的是一条"加了 N 个"的记录
      box.insertAdjacentHTML('beforeend', Array.from({length: ${n}},
        (_, i) => '<div class="row">测试条目 ' + i + '</div>').join(''));
    } else {
      // 逐个 appendChild: 会变成 N 条"只加了 1 个"的记录, 应当**不**触发(状态更新不该闪)
      for (let i = 0; i < ${n}; i++) {
        const d = document.createElement('div'); d.className = 'row'; d.textContent = '测试条目 ' + i;
        box.appendChild(d);
      }
    }
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const rows = [...box.querySelectorAll('.row')].slice(-${n});
    const out = rows.map(el => ({ cls: el.className, i: el.style.getPropertyValue('--i'),
      anim: getComputedStyle(el).animationName, delay: getComputedStyle(el).animationDelay }));
    rows.forEach(el => el.remove());
    return out;
  })()`));

  console.log('探针: __staggerRun=' + await evaluate("typeof window.__staggerRun") +
    '  observe 报错=' + JSON.stringify(await evaluate('window.__staggerErr || null')) +
    '  body.class=' + JSON.stringify(await evaluate('document.body.className')));
  console.log('批量塞 3 个(innerHTML, #results): ' + await probe(3, '#results', 'batch'));
  console.log('逐个 append 3 个(单条更新, 应不触发): ' + await probe(3, '#results', 'each'));
  console.log('批量塞 3 个(innerHTML, 歌单列表): ' + await probe(3, '#plOneSongs, #plSongs, .list', 'batch'));
  await sleep(300);
  console.log('残留的 just-in 数量(应随时间清空): ' + await evaluate("document.querySelectorAll('.just-in').length"));
} catch (e) {
  console.log('   ! ' + e.message);
} finally {
  try { ws && ws.close(); } catch { }
  try { edge.kill(); } catch { }
}
