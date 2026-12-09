/**
 * 抓页面加载时的 JS 报错(Runtime.exceptionThrown / console)。
 * 用法: node tools/get_page_error.mjs
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const URL_ = process.argv[2] || 'http://127.0.0.1:8765/';
const PORT = 9356;
const PROFILE = path.join(process.env.TEMP || os.tmpdir(), 'dd-pageerror');
fs.rmSync(PROFILE, { recursive: true, force: true });
const edge = spawn(EDGE, [`--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`,
  `--app=${URL_}`, '--window-size=1200,800', '--no-first-run', '--no-default-browser-check'], { stdio: 'ignore' });

let ws, seq = 0; const pending = new Map(); const events = [];
const send = (m, p = {}) => new Promise((res, rej) => { const id = ++seq; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method: m, params: p })); });
const sleep = ms => new Promise(r => setTimeout(r, ms));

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
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); return; }
    if (m.method === 'Runtime.exceptionThrown') {
      const d = m.params.exceptionDetails || {};
      events.push('异常: ' + (d.exception && (d.exception.description || d.exception.value) || d.text) + '  @ ' + d.url + ':' + d.lineNumber + ':' + d.columnNumber);
    }
    if (m.method === 'Log.entryAdded') {
      const e = m.params.entry || {};
      if (e.level === 'error' || e.level === 'warning') events.push(e.level + ': ' + e.text + (e.url ? '  @ ' + e.url + ':' + e.lineNumber : ''));
    }
    if (m.method === 'Runtime.consoleAPICalled' && (m.params.type === 'error' || m.params.type === 'warning')) {
      events.push('console.' + m.params.type + ': ' + (m.params.args || []).map(a => a.value || a.description || '').join(' '));
    }
  };
  await send('Runtime.enable'); await send('Log.enable'); await send('Page.enable');
  await send('Page.reload', { ignoreCache: true });
  await sleep(6000);
  const state = await send('Runtime.evaluate', {
    expression: `JSON.stringify({ 镜片: (window.__lgDebug ? (typeof __lgDebug === 'function' ? '有' : '有') : '没有'),
      壁纸: (document.querySelector('#bgPic video, #bgPic img') ? '有' : '没有'),
      canvases: document.querySelectorAll('canvas').length,
      bgBlurWrap: !!document.querySelector('#bgBlurWrap') })`, returnByValue: true,
  });
  console.log('页面状态: ' + (state.result && state.result.value));
  if (!events.length) console.log('没有捕获到报错');
  for (const e of [...new Set(events)].slice(0, 12)) console.log('  ' + e);
} catch (e) {
  console.log('   ! ' + e.message);
} finally {
  try { ws && ws.close(); } catch { }
  try { edge.kill(); } catch { }
}
