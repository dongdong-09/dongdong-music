/* ============================================================
   MusicDL 前端 · 液态玻璃 / 律动背景 / 全屏歌词
   ============================================================ */
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// 记住用户的小习惯(音量/循环模式/每源数量), 下次打开还是这样
const PREF_KEY = 'dd.prefs';
function prefs() { try { return JSON.parse(localStorage.getItem(PREF_KEY) || '{}'); } catch (e) { return {}; } }
function remember(k, v) { try { const p = prefs(); p[k] = v; localStorage.setItem(PREF_KEY, JSON.stringify(p)); } catch (e) { } }

const S = {
  view: 'reco', sources: [], picked: new Set(), size: 5, filter: 'all', showAllSrc: false,
  job: null, results: [], checked: new Set(), jobTimer: null,
  queue: [], qi: -1, cur: null, loop: 'list',
  tasks: [], taskTimer: null,
  library: [], libChecked: new Set(), libReady: false, libFilter: '',
  cfg: {}, lyric: { lines: [], idx: -1 },
  resolving: new Set(),
  tasteJob: null, taste: [], tasteTimer: null, tasteDone: false,
  tasteOpen: false,
  topicLoading: new Set(),
  fs: false, inited: false, audioReady: false,
};

const audio = $('#audio');
const $fs = $('#fsLyric');

async function api(path, opts) {
  const r = await fetch(path, opts);
  let data = null;
  try { data = await r.json(); } catch (e) { data = null; }
  if (!r.ok) throw new Error((data && data.error) || ('HTTP ' + r.status));
  return data;
}
const post = (p, body) => api(p, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body || {}) });
const fmtTime = s => { s = Math.max(0, Math.round(s || 0)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
const fmtSize = b => { b = +b || 0; if (!b) return '—'; const u = ['B', 'KB', 'MB', 'GB']; let i = 0; while (b >= 1024 && i < 3) { b /= 1024; i++; } return (i === 0 ? b + ' B' : b.toFixed(1) + ' ' + u[i]); };
const fmtDate = t => { const d = new Date(t * 1000); return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };

let toastTimer = null;
function toast(msg) {
  let el = $('#toast');
  if (!el) { el = document.createElement('div'); el.id = 'toast'; document.body.appendChild(el); }
  el.textContent = msg;
  el.className = 'show';
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = ''; }, 2600);
}
function setStatus(text, cls) { const p = $('#statusPill'); p.textContent = text; p.className = 'pill' + (cls ? ' ' + cls : ''); }

/* ---------------------------------------------------------------- 律动背景 */
const V = { rms: 0, bass: 0, mid: 0, high: 0 };
let actx = null, analyser = null, freqData = null, graphTried = false;
const cvMain = $('#vis'), cvFs = $('#fsVis');
const ctxMain = cvMain.getContext('2d'), ctxFs = cvFs.getContext('2d');

function initAudioGraph() {
  if (graphTried) { if (actx && actx.state === 'suspended') actx.resume(); return; }
  graphTried = true;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return;
  try {
    actx = new AC();
    const node = actx.createMediaElementSource(audio);
    analyser = actx.createAnalyser();
    analyser.fftSize = 1024;
    analyser.smoothingTimeConstant = .76;
    node.connect(analyser);
    analyser.connect(actx.destination);
    freqData = new Uint8Array(analyser.frequencyBinCount);
    actx.resume();
  } catch (err) { actx = null; analyser = null; }
}
function bandAvg(a, from, to) { let s = 0, n = 0; for (let i = from; i < to && i < a.length; i++) { s += a[i]; n++; } return n ? s / n / 255 : 0; }

function fitCanvas(cv, ctx) {
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const w = cv.clientWidth || window.innerWidth, h = cv.clientHeight || window.innerHeight;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
    cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { w, h };
}
function drawSpectrum(cv, ctx, playing, hk) {
  const { w, h } = fitCanvas(cv, ctx);
  ctx.clearRect(0, 0, w, h);
  const bars = 68, gap = 2, bw = (w - gap * bars) / bars;
  const grad = ctx.createLinearGradient(0, h * .35, 0, h);
  grad.addColorStop(0, `rgba(236,72,153,${.25 + V.high * .5})`);
  grad.addColorStop(.5, `rgba(139,92,246,${.22 + V.bass * .45})`);
  grad.addColorStop(1, `rgba(34,211,238,${.10 + V.mid * .3})`);
  ctx.fillStyle = grad;
  for (let i = 0; i < bars; i++) {
    let v;
    if (analyser && playing && freqData) {
      const t = i / bars;
      const from = Math.floor(Math.pow(t, 1.85) * 420) + 1;
      const to = Math.max(from + 1, Math.floor(Math.pow((i + 1) / bars, 1.85) * 420) + 2);
      v = bandAvg(freqData, from, to);
      v = Math.pow(v, .82) * (1 + t * .5);
    } else {
      v = .05 + .05 * Math.sin(Date.now() / 700 + i * .28);
    }
    const bh = Math.max(2, v * h * (hk || .55));
    const x = i * (bw + gap);
    ctx.beginPath();
    const r = Math.min(bw / 2, 4);
    ctx.moveTo(x, h);
    ctx.lineTo(x, h - bh + r);
    ctx.quadraticCurveTo(x, h - bh, x + r, h - bh);
    ctx.lineTo(x + bw - r, h - bh);
    ctx.quadraticCurveTo(x + bw, h - bh, x + bw, h - bh + r);
    ctx.lineTo(x + bw, h);
    ctx.closePath();
    ctx.fill();
  }
}
let lastVis = 0;
/* ---------------- 音乐律动条: 单独一层, 跟背景模式无关 ---------------- */
const vizCv = $('#vizBar'), vizCtx = vizCv ? vizCv.getContext('2d') : null;
const vizPeak = new Float32Array(220);      // 每一格的慢落峰值, 用来算"这一下有多响"
const vizLive = new Float32Array(220);      // [本地补丁] 最后一帧的真实高度, 暂停时从这里往下落
let vizMix = 1;                             // [本地补丁] 0=跟音乐 1=静息; 缓动变化 ⇒ 暂停不再瞬切
function drawVizBar(ts, playing) {
  if (!vizCtx || !S.look || !S.look.viz_on) return;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const w = vizCv.clientWidth || window.innerWidth;
  const h = vizCv.clientHeight || 16;
  if (!w) return;
  if (vizCv.width !== Math.round(w * dpr) || vizCv.height !== Math.round(h * dpr)) {
    vizCv.width = Math.round(w * dpr);
    vizCv.height = Math.round(h * dpr);
  }
  vizCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
  vizCtx.clearRect(0, 0, w, h);
  const n = Math.max(28, Math.min(180, Math.round(w / 9)));
  const gain = Math.max(0.4, Math.min(2.6, (+S.look.viz_gain || 120) / 100));
  const [c1, c2] = vizColors();
  const grad = vizCtx.createLinearGradient(0, 0, w, 0);
  grad.addColorStop(0, c1);
  grad.addColorStop(1, c2);
  vizCtx.fillStyle = grad;
  const bw = w / n;
  for (let i = 0; i < n; i++) {
    let v;
    let vLive = 0;                                // [本地补丁] 这一格的真实高度(暂停时从它往下落)
    if (analyser && playing && freqData) {
      const t = i / n;
      const from = Math.floor(Math.pow(t, 1.7) * 460) + 1;
      const to = Math.max(from + 1, Math.floor(Math.pow((i + 1) / n, 1.7) * 460) + 2);
      v = Math.min(1, bandAvg(freqData, from, to) * gain * (1 + t * .25));
      // 落差: 先跟这一格自己的"慢落峰值"比一次 —— 当前比峰值弱多少就压多少,
      // 再过一道 gamma 把中低段整体压下去, 于是一首歌里最响和最轻的能差出大半个高度
      const pk = vizPeak[i] = Math.max(v, (vizPeak[i] || 0) * .90);
      const rel = pk > .004 ? v / pk : 0;
      v = Math.pow(v, 1.52) * (.20 + .80 * Math.pow(rel, 1.15));
      if (v > .015) v = Math.max(v, .04);           // 有声音就留一小截, 别整格消失
      vLive = v;
      vizLive[i] = v;
    } else {
      vLive = vizLive[i] || 0;                      // 暂停: 从最后一帧的真实高度开始落
    }
    // [本地补丁] 真实高度与静息波形按 vizMix 混合: 暂停时是"收住", 不是"一帧跳到底"
    const vRest = .03 + .09 * Math.pow((Math.sin(ts / 1100 + i * .32) + 1) / 2, 1.7);
    const vOut = vLive * (1 - vizMix) + vRest * vizMix;
    const bh = Math.max(2, Math.min(h, vOut * h));
    const x = i * bw;
    vizCtx.fillRect(x + bw * .18, h - bh, Math.max(1, bw * .64), bh);
  }
}
function visLoop(ts) {
  requestAnimationFrame(visLoop);
  const playing = !audio.paused && !audio.ended && audio.currentTime > 0;
  let bT, mT, hT, rT;
  if (analyser && playing) {
    analyser.getByteFrequencyData(freqData);
    bT = bandAvg(freqData, 2, 14); mT = bandAvg(freqData, 18, 90); hT = bandAvg(freqData, 110, 320);
    rT = Math.min(1, (bT * .6 + mT * .3 + hT * .1) * 1.25);
  } else {
    const s = (Math.sin(ts / 2600) + 1) / 2;
    bT = .07 + s * .05; mT = .06 + s * .03; hT = .05; rT = .10 + s * .05;
  }
  const k = ts - lastVis > 90 ? .32 : .16; lastVis = ts;
  V.bass += (bT - V.bass) * (bT > V.bass ? k : .07);
  V.mid += (mT - V.mid) * (mT > V.mid ? k : .07);
  V.high += (hT - V.high) * (hT > V.high ? k : .07);
  V.rms += (rT - V.rms) * (rT > V.rms ? k : .07);
  // [本地补丁] vizMix 缓动: 暂停约 0.6s 化到静息, 重新播放再化回来(原来硬切)
  const mixTarget = (analyser && playing) ? 0 : 1;
  vizMix += (mixTarget - vizMix) * .075;
  if (Math.abs(vizMix - mixTarget) < .002) vizMix = mixTarget;
  const st = document.body.style;
  st.setProperty('--bass', V.bass.toFixed(3));
  st.setProperty('--mid', V.mid.toFixed(3));
  st.setProperty('--high', V.high.toFixed(3));
  st.setProperty('--rms', V.rms.toFixed(3));
  drawVizBar(ts, playing);
  if (!document.body.classList.contains('no-wave')) {
    drawSpectrum(cvMain, ctxMain, playing, .46);
    if (S.fs) drawSpectrum(cvFs, ctxFs, playing, .58);
  }
  syncLyrics(audio.currentTime);
}

/* ---------------------------------------------------------------- 视图切换 */
const VIEW_ORDER = ['reco', 'search', 'tasks', 'library', 'pl', 'plone', 'settings', 'about'];
function showView(v) {
  const changed = S.view !== v;
  const dir = VIEW_ORDER.indexOf(v) < VIEW_ORDER.indexOf(S.view) ? 'up' : 'down';
  S.view = v;
  try {
    const hash = '#' + v + (v === 'search' && S.jid ? '?job=' + S.jid : '');
    if (location.hash !== hash) history.replaceState(null, '', hash);
  } catch (e) { }
  $$('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.view === v || (v === 'plone' && b.dataset.view === 'pl')));
  lgNavPill();                                   // [本地补丁] 让选中底滑过去, 不是瞬切
  lgRowsIn(v);                                   // [本地补丁] 切进歌单/推荐时列表整列错峰入场
  ['reco', 'search', 'tasks', 'library', 'pl', 'plone', 'settings', 'about'].forEach(k => {
    const el = $('#view-' + k);
    const on = k === v;
    el.classList.toggle('hidden', !on);
    if (on && changed) {
      el.dataset.dir = dir;
      [...el.children].forEach((c, i) => c.style.setProperty('--i', Math.min(i, 8)));  // 逐块错峰进场
      el.classList.remove('enter'); void el.offsetWidth; el.classList.add('enter');
      clearTimeout(el._enterT); el._enterT = setTimeout(() => el.classList.remove('enter'), 1400);  // 放完就摘, 别让 fill:both 一直挂着(会连带 backdrop root 一起坏掉)
    }
  });
  if (v === 'reco') loadReco();
  if (v === 'tasks') pollTasks(true);
  if (v === 'library') loadLibrary();
  if (v === 'pl') loadPlGrid();
  if (v === 'settings') { loadConfig(); loadCache(); loadTray(); }
  if (v === 'about') loadAbout();
  // [本地补丁·探针] 只在地址带 ?dbg 的窗口里工作(你自己的窗口不会跑它): 切视图之后, 把每一刻的
  // 镜片数 / 还在跑的动画数 / 卡的 backdrop-filter 计算值回传服务端记进 app.log。
  // 为什么要这个: "过一下子才糊"是毫秒级的事, 录屏只能看出"变了", 看不出"是谁在什么时候变的"。
  if (String(location.search).indexOf('dbg') >= 0) {
    const _v = v, _t0 = performance.now();
    const _snap = (tag) => {
      let anim = -1; try { anim = document.getAnimations().filter(a => a.playState === 'running').length; } catch (e) { }
      let nl = -1; try { nl = lgMap.size; } catch (e) { }
      let bf = ''; try {
        const c = document.querySelector('#view-' + _v + ' .glass') || document.querySelector('#view-' + _v + ' > *');
        bf = c ? getComputedStyle(c).backdropFilter : 'no-el';
      } catch (e) { }
      let bd = ''; try { bd = (window.liquidGL && window.liquidGL.__blurDebug) ? JSON.stringify(window.liquidGL.__blurDebug()) : ''; } catch (e) { }
      const msg = ['view=' + _v, 'ms=' + Math.round(performance.now() - _t0), tag, 'lenses=' + nl,
        'anim=' + anim, 'backdrop=' + bf, 'bgSeed=' + (document.getElementById('bgSeed') ? 1 : 0), bd].join(' | ');
      try { fetch('/api/dbg?d=' + encodeURIComponent(msg)).catch(() => { }); } catch (e) { }
    };
    ['0', '30', '90', '200', '500', '900', '1500'].forEach(ms => setTimeout(() => _snap('t' + ms), +ms));
  }
  lgSyncSoon(40);                    // 换了视图 → 同步镜片(只加新的, 老的原地留着, 所以看不到重载)
}
$$('.nav-item').forEach(b => b.onclick = () => showView(b.dataset.view));

/* 刷新/深链: #library 直接落在本地库, #search?job=j3 回到那次搜索结果 */
function restoreRoute() {
  const raw = (location.hash || '').replace(/^#/, '');
  if (!raw) return;
  const [view, query] = raw.split('?');
  if (!['reco', 'search', 'tasks', 'library', 'pl', 'settings', 'about'].includes(view)) return;
  const jid = query ? new URLSearchParams(query).get('job') : '';
  if (view === 'search' && jid) {
    S.jid = jid;
    showView('search');
    startJobPolling(jid);
  } else {
    showView(view);
  }
}

/* ---------------------------------------------------------------- 音源 */
async function loadSources() {
  const d = await api('/api/sources');
  S.sources = d.sources || [];
  S.picked = new Set((d.picked || []).filter(x => S.sources.some(s => s.id === x)));
  if (!S.picked.size) S.sources.slice(0, 6).forEach(s => S.picked.add(s.id));
  S.size = d.size || 5;
  if (prefs().size) S.size = +prefs().size;            // 记住的"每源几首"
  $('#sizeSel').value = String(S.size);
  renderChips();
}
function renderChips() {
  const box = $('#srcChips');
  const list = S.showAllSrc ? S.sources : S.sources.filter(s => s.group === '常用国内');
  let html = '', lastGroup = '';
  list.forEach(s => {
    if (S.showAllSrc && s.group !== lastGroup) { lastGroup = s.group; html += `<span class="muted" style="align-self:center;margin:2px 4px 0 2px">${esc(s.group)}</span>`; }
    html += `<button class="chip ${S.picked.has(s.id) ? 'on' : ''}" data-src="${esc(s.id)}">${esc(s.label)}</button>`;
  });
  box.innerHTML = html;
  box.querySelectorAll('.chip').forEach(c => c.onclick = () => {
    const id = c.dataset.src;
    S.picked.has(id) ? S.picked.delete(id) : S.picked.add(id);
    c.classList.toggle('on');
  });
  $('#moreSrc').textContent = S.showAllSrc ? '收起音源' : '更多音源';
}
$('#moreSrc').onclick = () => { S.showAllSrc = !S.showAllSrc; renderChips(); };
$('#sizeSel').onchange = e => { S.size = +e.target.value; remember('size', S.size); };

/* ---------------------------------------------------------------- 列表同步 */
/* 列表同步: 内容签名变了就原地重填(解析中 -> 可试听 不用等切页刷新), 并闪一下 */
function syncList(box, items, opts) {
  const seen = new Set();
  items.forEach((it, idx) => {
    const k = opts.key(it, idx);
    seen.add(k);
    let el = box.querySelector(`[data-k="${k}"]`);
    const sig = opts.sig ? String(opts.sig(it)) : '';
    if (!el) {
      el = opts.render(it, idx);
      el.dataset.k = k;
      el.dataset.sig = sig;
      el.style.setProperty('--i', Math.min(idx, 16));
      box.appendChild(el);
    } else if (opts.sig && opts.refill && el.dataset.sig !== sig) {
      el.dataset.sig = sig;
      opts.refill(el, it, idx);
      if (opts.flash !== false) {
        el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
        setTimeout(() => el.classList.remove('flash'), 900);
      }
    }
    if (opts.update) opts.update(el, it, idx);
  });
  [...box.children].forEach(el => { if (el.dataset.k && !seen.has(el.dataset.k)) el.remove(); });
}
/* 一行网络歌曲的内容指纹: 后端把 pending 升级成可试听时, 指纹变化 -> 重填 */
const resolvingOf = it => !!(it.resolving || S.resolving.has(it.sid));
const trackSig = it => [it.pending, it.defer, resolvingOf(it), it.stream, it.unavailable,
  it.ext, it.size, it.lossless, it.duration, it.coverUrl, it.sourceLabel].join('|');
const trackOpts = () => ({
  key: it => it.sid, sig: trackSig,
  render: (it, i) => trackRow(it, i),
  refill: (el, it) => fillTrackRow(el, it),
  update: (el, it) => {
    el.classList.toggle('picked', S.checked.has(it.sid));
    el.classList.toggle('playing', !!(S.cur && S.cur.kind === 'net' && S.cur.sid === it.sid));
  },
});
function refreshTracks() {
  if ($('#results').children.length || S.results.length) renderResults();
  if (S.taste.length) renderTaste();
}
function fillTrackRow(el, it) {
  const picked = S.checked.has(it.sid);
  const cover = it.coverUrl || '';
  const extTag = it.ext ? (it.lossless ? `<i class="tag lossless">${esc(it.ext.toUpperCase())}</i>` : `<i class="tag lossy">${esc(it.ext.toUpperCase())}</i>`) : '';
  const stateTag = it.pending ? '<i class="tag warn">解析中</i>'
    : it.unavailable ? '<i class="tag warn">无直链</i>'
      : it.defer ? `<i class="tag defer${resolvingOf(it) ? ' busy' : ''}">${resolvingOf(it) ? '解析中' : '点播'}</i>` : extTag;
  el.className = 'row track' + (picked ? ' picked' : '') + (it.pending ? ' pending' : '') + (it.stream ? ' ready' : '');
  el.innerHTML = `
    <label class="tick"><input type="checkbox" ${picked ? 'checked' : ''}></label>
    <div class="thumb" style="${cover ? `background-image:url(${cover})` : ''}">${cover ? '' : '♪'}
      <span class="eq" aria-hidden="true"><i></i><i></i><i></i></span></div>
    <div class="col-main">
      <div class="name">${esc(it.name || '未知歌曲')}
        ${stateTag}
        ${it.stream ? '<i class="tag play">可试听</i>' : ''}
      </div>
      <div class="sub">${esc(it.singer || '未知歌手')}${it.album ? ' · ' + esc(it.album) : ''} · ${esc(it.sourceLabel || it.source || '')}</div>
    </div>
    <div class="col-dur">${esc(it.duration || '—')}</div>
    <div class="col-size">${esc(it.size && it.size !== '0 B' ? it.size : (it.pending ? '解析中' : it.defer ? (resolvingOf(it) ? '解析中' : '点播解析') : '—'))}</div>
    <div class="row-act">
      ${heartHtml(songOfTrack(it))}
      <button class="icon sm${it.stream ? ' solid-btn' : ''}" data-act="play" title="${it.pending || it.defer ? '点播解析后试听' : '试听'}">
        <svg viewBox="0 0 24 24" class="solid"><path d="${PLAY_PATH}"/></svg></button>
      <button class="icon sm" data-act="dl" title="下载这一首" ${it.unavailable ? 'disabled' : ''}>
        <svg viewBox="0 0 24 24"><path d="M12 4v10"/><path d="M8 11l4 4 4-4"/><path d="M5 19h14"/></svg></button>
      <button class="icon sm" data-act="more" title="更多（右键也有）">⋯</button>
    </div>`;
  el.querySelector('input').onchange = e => {
    e.target.checked ? S.checked.add(it.sid) : S.checked.delete(it.sid);
    el.classList.toggle('picked', e.target.checked);
    $('#cntText').textContent = `已选 ${S.checked.size} / ${S.results.length}`;
  };
  el.querySelector('[data-act=play]').onclick = e => { e.stopPropagation(); playItem(it); };
  el.querySelector('[data-act=dl]').onclick = e => { e.stopPropagation(); downloadSids([it.sid], it.name); };
  el.querySelector('[data-act=more]').onclick = e => { e.stopPropagation(); openRowMenu(it, e.currentTarget); };
  el.ondblclick = () => playItem(it);
  return el;
}
function trackRow(it, i) {
  return fillTrackRow(document.createElement('div'), it);
}
const netTrack = it => ({
  kind: 'net', sid: it.sid, name: it.name, singer: it.singer, album: it.album,
  url: `/api/stream?sid=${it.sid}`, cover: it.coverUrl || '',
  lyricUrl: `/api/lyric?sid=${it.sid}`, durationS: it.durationS || 0, sourceLabel: it.sourceLabel, ext: it.ext, lossless: it.lossless,
});
async function playItem(it) {
  if (!it.pending && !it.defer && it.stream) return playTrack(netTrack(it));
  if (it.unavailable) return toast('这首解析不到直链（可能是会员曲目）');
  S.resolving.add(it.sid); it.resolving = true; refreshTracks();
  toast(`正在解析「${it.name}」的下载地址…`);
  const stopResolving = () => { S.resolving.delete(it.sid); it.resolving = false; refreshTracks(); };
  try { await post('/api/resolve', { sid: it.sid }); } catch (e) { }
  const t0 = Date.now();
  const timer = setInterval(async () => {
    if (Date.now() - t0 > 45000) {
      clearInterval(timer);
      it.defer = true; it.pending = false; stopResolving();
      return toast('解析超时，换个音源试试');
    }
    try {
      const d = await api('/api/item?sid=' + it.sid);
      const cur = d.item;
      if (!cur || cur.pending || cur.defer) return;      // 还在解析, 继续等(别急着把"解析中"撤掉)
      clearInterval(timer);
      Object.assign(it, cur);
      stopResolving();
      if (cur.stream) playTrack(netTrack(cur));
      else toast('这首解析不到直链（可能是会员曲目）');
    } catch (e) { clearInterval(timer); stopResolving(); }
  }, 800);
}
const libTrack = it => ({
  kind: 'local', id: it.id, name: it.title, singer: it.artist, album: it.album,
  url: `/api/file?id=${it.id}`, cover: it.hasCover ? `/api/coverfile?id=${it.id}` : '',
  lyricUrl: `/api/library/lyric?id=${it.id}`, durationS: it.durationS || 0,
  sourceLabel: '本地', ext: it.ext, lossless: it.lossless, hasLyric: it.hasLyric,
});

/* ---------------------------------------------------------------- 推荐 */
function topicCard(t, i, playlists) {
  const el = document.createElement('button');
  const src = (playlists || {})[t.id];
  el.className = 'topic';
  el.style.setProperty('--hue', t.hue || 268);
  el.style.setProperty('--i', i);
  el.dataset.k = t.id;
  el.innerHTML = `<div class="emoji">${esc(t.emoji || '♪')}</div><div class="tt">${esc(t.title)}</div>` +
    `<div class="ts">${esc(t.sub || '')}</div>` +
    `<div class="tq">${src && src.name ? '整张歌单 · ' + esc(src.name).slice(0, 22) : '整张歌单 · 100 首'}</div>`;
  el.onclick = () => openTopic(t);
  return el;
}
function chartCard(c, i) {
  const el = document.createElement('button');
  el.className = 'topic';
  el.style.setProperty('--hue', 210 + (i * 26));
  el.style.setProperty('--i', i);
  el.dataset.k = c.id;
  el.innerHTML = `<div class="emoji">${esc(c.emoji || '📀')}</div><div class="tt">${esc(c.title)}</div><div class="ts">${esc(c.sub || '')} · 榜单</div>`;
  el.onclick = () => openChart(c);
  return el;
}
let recoLoaded = false;
async function loadReco() {
  if (recoLoaded) return;
  recoLoaded = true;
  try {
    const d = await api('/api/reco/topics');
    const tc = $('#topicCards'), cc = $('#chartCards');
    tc.innerHTML = ''; cc.innerHTML = '';
    (d.topics || []).forEach((t, i) => tc.appendChild(topicCard(t, i, d.playlists || {})));
    (d.charts || []).forEach((c, i) => cc.appendChild(chartCard(c, i)));
    $('#heroSub').textContent = (d.seeds && d.seeds.length)
      ? '口味种子：' + d.seeds.join('、') + `　（本地库 ${d.libCount || 0} 首）`
      : '按你的本地库和搜索偏好挑种子';
  } catch (err) { toast('推荐加载失败: ' + err.message); }
}
/* 为你推荐默认收起: 不占地方, 也不在进页面时白等 */
function setTasteFold(on) {
  S.tasteOpen = !!on;
  try { localStorage.setItem('dd.tasteOpen', on ? '1' : '0'); } catch (e) { }
  $('#tasteBox').classList.toggle('open', !!on);
  $('#tasteList').classList.toggle('hidden', !on);
  if (on) setTimeout(() => lgRowsIn('reco'), 30);   // [本地补丁] 展开时让列表错峰入场(行是收起时建好的)
  if (on && !S.taste.length && !S.tasteJob) tasteBatch();
  if (!on) $('#tasteEmpty').classList.add('hidden');
}
$('#tasteFold').onclick = () => setTasteFold(!S.tasteOpen);
$('#tasteFold').onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setTasteFold(!S.tasteOpen); } };
async function tasteBatch() {
  if (!S.tasteOpen) {            // 点「换一批」自动展开
    S.tasteOpen = true;
    $('#tasteBox').classList.add('open');
    $('#tasteList').classList.remove('hidden');
    try { localStorage.setItem('dd.tasteOpen', '1'); } catch (e) { }
  }
  $('#tasteBtn').textContent = '换一批中…';
  try {
    const d = await post('/api/reco/taste');
    S.tasteJob = d.job; S.taste = []; S.tasteDone = false;
    $('#tasteList').innerHTML = '';
    $('#tasteEmpty').classList.remove('hidden');
    $('#tasteEmpty').textContent = '正在按你的口味挑选…';
    $('#heroSub').textContent = (d.seeds && d.seeds.length) ? '口味种子：' + d.seeds.join('、') : '按你的本地库挑的';
    pollTaste();
  } catch (err) { toast('推荐失败: ' + err.message); }
  finally { $('#tasteBtn').textContent = '换一批'; }
}
function pollTaste() {
  clearTimeout(S.tasteTimer);
  S.tasteTimer = setTimeout(async () => {
    if (!S.tasteJob) return;
    try {
      const d = await api('/api/search/' + S.tasteJob);
      S.taste = d.results || [];
      S.tasteDone = d.done;
      S.tasteKind = d.kind;
      renderTaste();
      if (!S.tasteDone) pollTaste();
      else if (!S.taste.length) $('#tasteEmpty').classList.remove('hidden');
    } catch (err) { /* 忽略单次失败 */ }
  }, S.taste.length ? 700 : 900);
}
function renderTaste() {
  const box = $('#tasteList');
  syncList(box, S.taste, trackOpts());
  if (S.taste.length) {
    $('#heroTitle').textContent = `挑给你的 ${S.taste.length} 首`;
    $('#tasteEmpty').classList.add('hidden');
  }
  ensureLazyObs();
}
async function openTopic(t) {
  const el = $(`#topicCards [data-k="${t.id}"]`);
  if (el) el.classList.add('loading');
  try {
    const d = await post('/api/reco/topic', { id: t.id });
    showSearchView(`推荐 · ${t.title}`, t.sub);
    startJobPolling(d.job);
  } catch (err) { toast('开不了这个主题: ' + err.message); }
  finally { if (el) setTimeout(() => el.classList.remove('loading'), 600); }
}
async function openChart(c) {
  const el = $(`#chartCards [data-k="${c.id}"]`);
  if (el) el.classList.add('loading');
  toast(`${c.title} · ${c.sub} 正在解析，歌单越长越慢…`);
  try {
    const d = await post('/api/reco/chart', { id: c.id });
    showSearchView(`榜单 · ${c.title}`, c.sub);
    startJobPolling(d.job, 2000);
  } catch (err) { toast('榜单打不开: ' + err.message); }
  finally { if (el) setTimeout(() => el.classList.remove('loading'), 800); }
}
$('#tasteBtn').onclick = () => tasteBatch();
$('#tastePlay').onclick = () => {
  const list = S.taste.filter(t => t.stream).map(netTrack);
  if (!list.length) return toast('还没有推荐结果');
  playQueue(list, 0, '推荐队列');
};
$('#tasteDl').onclick = () => downloadSids(S.taste.filter(t => t.ok).map(t => t.sid), '推荐列表');

/* ---------------------------------------------------------------- 搜索 */
function showSearchView(label, note) {
  showView('search');
  $('#resEmpty').classList.add('hidden');
  if (label) { setStatus('搜索中…', 'busy'); $('#cntText').textContent = `${label} · 解析中`; }
}
function startJobPolling(jid, interval) {
  S.job = jid;
  S.results = [];
  S.checked.clear();
  $('#results').innerHTML = '';
  clearTimeout(S.jobTimer);
  const tick = async () => {
    try {
      const d = await api('/api/search/' + jid);
      if (S.job !== jid) return;
      S.results = d.results || [];
      S.label = d.label || d.keyword || '';
      const running = Object.values(d.progress || {}).filter(v => v === 'running').length;
      setStatus(d.done ? `完成 · ${S.results.length} 条` : `搜索中 · 已有 ${S.results.length} 条`, d.done ? 'ok' : 'busy');
      $('#cntText').textContent = d.done
        ? `已选 ${S.checked.size} / ${S.results.length}`
        : `${d.note || '搜索中'} · 已出 ${S.results.length} 首`;
      renderResults();
      if (!d.done) S.jobTimer = setTimeout(tick, interval || 800);
      else if (!S.results.length) { $('#resEmpty').classList.remove('hidden'); $('#resEmpty').textContent = '没搜到结果，换个关键词或音源试试。'; }
      else startListRefresh();                  // 还有没解析好的行: 接着慢速刷, 补一个亮一个
    } catch (err) { setStatus('搜索出错', 'err'); }
  };
  tick();
}
function visibleResults() {
  if (S.filter === 'lossless') return S.results.filter(r => r.lossless);
  if (S.filter === 'playable') return S.results.filter(r => r.stream);
  return S.results;
}
function renderResults() {
  const box = $('#results');
  const items = visibleResults();
  syncList(box, items, trackOpts());
  ensureLazyObs();
}
/* ---------------- 可视区懒解析: 滚到哪一行就解析哪一行 ----------------
   榜单/歌单打开时后端只先解析头 12 首, 剩下的等这里的可视区请求(批量走快通道),
   所以首屏几秒就能放; 没滚到的地方交给后台慢慢补。 */
const lazySeen = new WeakSet();
let lazyObs = null, lazyBuf = new Set(), lazyTimer = null, lazyBusy = false;
function lazyPool() {
  const m = new Map();
  [...S.results, ...S.taste].forEach(it => { if (it && it.sid) m.set(it.sid, it); });
  return m;
}
function scheduleLazyFlush() {
  clearTimeout(lazyTimer);
  lazyTimer = setTimeout(flushLazy, 220);
}
async function flushLazy() {
  if (lazyBusy || !lazyBuf.size) return;
  const pool = lazyPool();
  const sids = [];
  for (const sid of [...lazyBuf]) {
    lazyBuf.delete(sid);
    const it = pool.get(sid);
    if (!it || it.stream || it.unavailable) continue;
    if (!(it.pending || it.defer)) continue;
    sids.push(sid);
    if (sids.length >= 12) break;
  }
  if (!sids.length) return;
  lazyBusy = true;
  try { await post('/api/resolve', { sids }); } catch (e) { }
  lazyBusy = false;
  startListRefresh();
}
function ensureLazyObs() {
  if (!window.IntersectionObserver) return;
  if (!lazyObs) {
    lazyObs = new IntersectionObserver(es => {
      es.forEach(e => {
        const k = e.target.dataset && e.target.dataset.k;
        if (e.isIntersecting && k) lazyBuf.add(k);
      });
      if (lazyBuf.size) scheduleLazyFlush();
    }, { rootMargin: '280px 0px' });
  }
  ['#results', '#tasteList'].forEach(sel => {
    const box = $(sel); if (!box) return;
    box.querySelectorAll('[data-k]').forEach(el => {
      if (lazySeen.has(el)) return;
      lazySeen.add(el);
      lazyObs.observe(el);
    });
  });
}
/* 后台补齐/懒解析出来的行自己亮: 列表里还有没解析好的, 就慢速刷一会儿 */
let listRefresh = null;
function listHasPending() {
  return S.results.some(it => !it.stream && !it.unavailable && (it.pending || it.defer));
}
function startListRefresh() {
  if (listRefresh) return;
  const jid = S.job, t0 = Date.now();
  const tick = async () => {
    if (!jid || S.job !== jid || !listHasPending() || Date.now() - t0 > 240000) { listRefresh = null; return; }
    try {
      const d = await api('/api/search/' + jid);
      if (S.job !== jid) { listRefresh = null; return; }
      if (d.results) S.results = d.results;
      S.label = d.label || d.keyword || S.label;
      if (d.done) setStatus(`完成 · ${S.results.length} 条`, 'ok');
      $('#cntText').textContent = d.done
        ? `已选 ${S.checked.size} / ${S.results.length}`
        : `${d.note || '搜索中'} · 已出 ${S.results.length} 首`;
      renderResults();
    } catch (e) { }
    listRefresh = setTimeout(tick, 3500);
  };
  listRefresh = setTimeout(tick, 3500);
}
$('#filters').onclick = e => {
  const b = e.target.closest('.chip'); if (!b) return;
  $$('#filters .chip').forEach(c => c.classList.toggle('active', c === b));
  S.filter = b.dataset.filter;
  renderResults();
};
async function doSearch() {
  const kw = $('#kw').value.trim();
  if (!kw) { toast('先输入关键词'); return; }
  showSearchView();
  try {
    const d = await api(`/api/search?kw=${encodeURIComponent(kw)}&srcs=${[...S.picked].join(',')}&n=${S.size}`);
    startJobPolling(d.job);
  } catch (err) { setStatus('搜索失败', 'err'); toast('搜索失败: ' + err.message); }
}
$('#searchBtn').onclick = doSearch;
$('#kw').onkeydown = e => { if (e.key === 'Enter' && !e.isComposing && !composing) doSearch(); };
let composing = false;                                 // 中文输入法候选框里的回车不算搜索
$('#kw').addEventListener('compositionstart', () => { composing = true; });
$('#kw').addEventListener('compositionend', () => { composing = false; });
$('#selAll').onclick = () => { visibleResults().forEach(r => S.checked.add(r.sid)); renderResults(); $('#cntText').textContent = `已选 ${S.checked.size} / ${S.results.length}`; };
$('#selNone').onclick = () => { S.checked.clear(); renderResults(); $('#cntText').textContent = `已选 0 / ${S.results.length}`; };
$('#selLossless').onclick = () => {
  S.checked.clear();
  S.results.forEach(r => { if (r.lossless && r.ok) S.checked.add(r.sid); });
  renderResults();
  $('#cntText').textContent = `已选 ${S.checked.size} / ${S.results.length}`;
};
$('#playAll').onclick = () => {
  const list = visibleResults().filter(r => r.stream).map(netTrack);
  if (!list.length) return toast('还没有可试听的结果');
  playQueue(list, 0, '搜索结果');
};
$('#dlSel').onclick = () => downloadSids([...S.checked], '勾选的歌曲');

/* ---------------------------------------------------------------- 下载 */
async function downloadSids(sids, label) {
  if (!sids || !sids.length) { toast('没有可下载的条目'); return; }
  try {
    const d = await post('/api/download', { sids });
    toast(`已加入 ${ (d.tasks || []).length } 个下载任务${label ? '：' + label : ''}`);
    showView('tasks');
    pollTasks(true);
  } catch (err) { toast('下载失败: ' + err.message); }
}
const pctOf = t => Math.max(0, Math.min(100, +(t && t.pct) || 0));
function taskRow(t, i) {
  const el = document.createElement('div');
  el.className = 'row task';
  el.innerHTML = `
    <div class="thumb">${t.state === 'done' ? '✓' : t.state === 'failed' ? '!' : '↓'}</div>
    <div class="col-main">
      <div class="name">${esc(t.name || '未命名')}<i class="tag lossy">${esc(t.sourceLabel || t.source || '')}</i></div>
      <div class="sub">${esc(t.singer || '')} ${t.path ? '· ' + esc(t.path.split('\\').pop()) : ''}</div>
      <div class="bar ${t.state === 'done' ? 'done' : t.state === 'failed' ? 'fail' : ''}"><i style="width:${pctOf(t)}%"></i></div>
    </div>
    <div class="col-dur">${pctOf(t).toFixed(1)}%</div>
    <div class="col-size">${t.state === 'downloading' && t.speed ? (t.speed / 1048576).toFixed(1) + ' MB/s' : (t.total ? fmtSize(t.total) : '—')}</div>
    <div class="row-act">
      ${t.state === 'done' && t.path ? '<button class="ghost small" data-act="reveal">打开位置</button>' : `<span class="state ${t.state === 'failed' ? 'fail' : t.state === 'done' ? 'done' : 'run'}">${t.state === 'failed' ? '失败' : t.state === 'done' ? '完成' : t.state === 'queued' ? '排队' : t.state === 'parsing' ? '解析中' : '下载中'}</span>`}
    </div>`;
  if (t.error) el.querySelector('.sub').textContent += ' · ' + t.error;
  const rb = el.querySelector('[data-act=reveal]');
  if (rb) rb.onclick = () => post('/api/reveal', { path: t.path });
  return el;
}
async function pollTasks(now) {
  clearTimeout(S.taskTimer);
  const run = async () => {
    try {
      const d = await api('/api/tasks');
      S.tasks = d.tasks || [];
      const act = S.tasks.filter(t => t.state === 'queued' || t.state === 'downloading').length;
      const done = S.tasks.filter(t => t.state === 'done').length;
      $('#taskBadge').textContent = act ? String(act) : '';
      $('#taskSummary').textContent = S.tasks.length ? `${S.tasks.length} 个任务 · 进行中 ${act} · 完成 ${done}` : '暂无下载任务';
      $('#taskEmpty').classList.toggle('hidden', S.tasks.length > 0);
      syncList($('#taskList'), S.tasks, { key: t => t.tid, render: taskRow, update: (el, t) => {
        const bar = el.querySelector('.bar i'); if (bar) bar.style.width = pctOf(t) + '%';
      } });
      if (act) { S.taskTimer = setTimeout(run, 700); pollLibrarySoon(); }
    } catch (err) { /* 忽略 */ }
  };
  run();
  if (now && !S.tasks.length) setTimeout(run, 400);
}
$('#taskClear').onclick = async () => { await post('/api/tasks/clear'); pollTasks(true); };
function pollLibrarySoon() { clearTimeout(pollLibrarySoon.t); pollLibrarySoon.t = setTimeout(() => { S.libReady = false; if (S.view === 'library') loadLibrary(); }, 1500); }

/* ---------------------------------------------------------------- 本地库 */
async function loadLibrary(force) {
  try {
    const d = await api('/api/library' + (force ? '?force=1' : ''));
    S.library = d.items || [];
    S.libReady = true;
    $('#libBadge').textContent = S.library.length ? String(S.library.length) : '';
    $('#libInfo').textContent = `${S.library.length} 首 · ${fmtSize(S.library.reduce((a, b) => a + (b.sizeBytes || 0), 0))}`;
    $('#sideHint').textContent = d.dir || '';
    renderLibrary();
  } catch (err) { toast('本地库读取失败: ' + err.message); }
}
function libRow(it, i) {
  const el = document.createElement('div');
  const on = S.libChecked.has(it.id);
  el.className = 'row lib' + (on ? ' picked' : '');
  el.innerHTML = `
    <label class="tick"><input type="checkbox" ${on ? 'checked' : ''}></label>
    <div class="thumb" style="${it.hasCover ? `background-image:url(/api/coverfile?id=${it.id})` : ''}">${it.hasCover ? '' : '♪'}</div>
    <div class="col-main">
      <div class="name">${esc(it.title)}
        ${it.lossless ? `<i class="tag lossless">${esc((it.ext || '').toUpperCase())}</i>` : `<i class="tag lossy">${esc((it.ext || '').toUpperCase())}</i>`}
        ${it.hasLyric ? '<i class="tag play">词</i>' : '<i class="tag warn">无词</i>'}
      </div>
      <div class="sub">${esc(it.artist || '未知歌手')}${it.album ? ' · ' + esc(it.album) : ''} · ${esc(it.rel)}</div>
    </div>
    <div class="col-dur">${it.durationS ? fmtTime(it.durationS) : '—'}</div>
    <div class="col-size">${fmtSize(it.sizeBytes)}</div>
    <div class="row-act">
      ${heartHtml(songOfLib(it))}
      <button class="icon sm" data-act="play" title="播放"><svg viewBox="0 0 24 24"><path d="M8 5l11 7-11 7z"/></svg></button>
      <button class="icon sm" data-act="lyric" title="看歌词"><svg viewBox="0 0 24 24"><path d="M4 6h16"/><path d="M4 12h10"/><path d="M4 18h7"/></svg></button>
      <button class="icon sm" data-act="reveal" title="定位文件"><svg viewBox="0 0 24 24"><path d="M3 7h6l2 2h10v10H3z"/></svg></button>
      <button class="icon sm" data-act="more" title="更多">⋯</button>
      <button class="icon sm" data-act="del" title="删除"><svg viewBox="0 0 24 24"><path d="M5 7h14"/><path d="M9 7V5h6v2"/><path d="M7 7l1 13h8l1-13"/></svg></button>
    </div>`;
  el.querySelector('input').onchange = e => {
    e.target.checked ? S.libChecked.add(it.id) : S.libChecked.delete(it.id);
    el.classList.toggle('picked', e.target.checked);
    updateLibCount();
  };
  el.querySelector('[data-act=play]').onclick = e => { e.stopPropagation(); playTrack(libTrack(it)); };
  el.querySelector('[data-act=lyric]').onclick = async e => {
    e.stopPropagation();
    playTrack(libTrack(it));
    setTimeout(() => { if (!S.fs) openFs(); }, 260);
  };
  el.querySelector('[data-act=reveal]').onclick = e => { e.stopPropagation(); post('/api/reveal', { path: it.path }); };
  el.querySelector('[data-act=more]').onclick = e => { e.stopPropagation(); openRowMenu(it, e.currentTarget); };
  el.querySelector('[data-act=del]').onclick = e => { e.stopPropagation(); deleteItems([it.id]); };
  el.ondblclick = () => playTrack(libTrack(it));
  return el;
}
function renderLibrary() {
  const q = S.libFilter.trim().toLowerCase();
  const items = q ? S.library.filter(it => [it.title, it.artist, it.album, it.rel].join(' ').toLowerCase().includes(q)) : S.library;
  syncList($('#libList'), items, {
    key: it => it.id,
    render: (it, i) => libRow(it, i),
    update: (el, it) => {
      el.classList.toggle('picked', S.libChecked.has(it.id));
      el.classList.toggle('playing', S.cur && S.cur.kind === 'local' && S.cur.id === it.id);
    },
  });
  $('#libEmpty').classList.toggle('hidden', items.length > 0);
  if (!items.length) $('#libEmpty').textContent = q ? '没有匹配的文件。' : '下载目录里还没有音乐。';
  updateLibCount();
}
function updateLibCount() {
  const n = S.libChecked.size;
  $('#libDel').textContent = n ? `删除选中 (${n})` : '删除选中';
  $('#libDel').disabled = !n;
}
$('#libFilter').oninput = e => { S.libFilter = e.target.value; renderLibrary(); };
$('#libRefresh').onclick = () => loadLibrary(true);
$('#libSelAll').onclick = () => {
  const q = S.libFilter.trim().toLowerCase();
  const items = q ? S.library.filter(it => [it.title, it.artist, it.album, it.rel].join(' ').toLowerCase().includes(q)) : S.library;
  items.forEach(it => S.libChecked.add(it.id));
  renderLibrary();
};
$('#libSelNone').onclick = () => { S.libChecked.clear(); renderLibrary(); };
$('#libDel').onclick = () => deleteItems([...S.libChecked]);
$('#libPlayAll').onclick = () => {
  const q = S.libFilter.trim().toLowerCase();
  const items = q ? S.library.filter(it => [it.title, it.artist, it.album, it.rel].join(' ').toLowerCase().includes(q)) : S.library;
  if (!items.length) return toast('本地库是空的');
  playQueue(items.map(libTrack), 0, '本地库');
};
async function deleteItems(ids) {
  if (!ids || !ids.length) { toast('先勾选要删除的文件'); return; }
  const names = ids.map(id => (S.library.find(x => x.id === id) || {}).file).filter(Boolean);
  const msg = `删除 ${ids.length} 个文件？\n\n${names.slice(0, 10).join('\n')}${names.length > 10 ? `\n…还有 ${names.length - 10} 个` : ''}\n\n会连同名 .lrc 和封面一起丢进回收站（可从回收站还原）。`;
  if (!confirm(msg)) return;
  try {
    const r = await post('/api/library/delete', { ids });
    const okN = (r.deleted || []).length, failN = (r.failed || []).length;
    toast(failN ? `删除 ${okN} 个，失败 ${failN} 个` : `已删除 ${okN} 个文件（回收站，${fmtSize(r.freed)}）`);
    (r.deleted || []).forEach(id => S.libChecked.delete(id));
    if (S.cur && S.cur.kind === 'local' && (r.deleted || []).includes(S.cur.id)) {
      audio.pause(); audio.removeAttribute('src'); S.cur = null;
      $('#npTitle').textContent = '未播放'; $('#npArtist').textContent = '选一首歌开始'; $('#npCover').style.backgroundImage = '';
      document.body.classList.remove('playing');
    }
    await loadLibrary(true);
  } catch (err) { toast('删除失败: ' + err.message); }
}

/* ---------------------------------------------------------------- 播放器 */
function playTrack(track, queue, index) {
  if (queue && queue.length) { S.queue = queue; S.qi = index || 0; }
  else if (!S.queue.some(t => (t.sid && t.sid === track.sid) || (t.id && t.id === track.id))) { S.queue = [track]; S.qi = 0; }
  S.cur = track;
  initAudioGraph();
  audio.src = track.url;
  audio.load();
  clearTimeout(PL.stall);
  if (String(track.url || '').includes('/api/stream')) {
    // 有的音源直链会"连上但不给数据", 12 秒还没动静就当它坏了
    PL.stall = setTimeout(() => {
      if (audio.currentTime > 0.2 || PL.retried === trackKey(S.cur)) return;
      if (S.cur && trackKey(S.cur) === trackKey(track)) retryStale(track);
    }, 12000);
  }
  const p = audio.play();
  if (p && p.catch) p.catch(() => toast('这首先播不出来，换一个试试'));
  document.body.classList.add('playing');
  document.body.classList.add('beat');
  updateNowPlaying();
  loadLyric(track);
  post('/api/history', { name: track.name, artist: track.singer }).catch(() => { });
  if (navigator.mediaSession) {
    try {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: track.name || '', artist: track.singer || '', album: track.album || '',
        artwork: track.cover ? [{ src: track.cover, sizes: '300x300', type: 'image/jpeg' }] : [],
      });
    } catch (e) { }
  }
  markPlayingRows();
  syncNowLike();
  queueSave();
  if (!$('#qDrawer').classList.contains('hidden')) renderQueue();
  if (S.view !== 'search') setStatus(audio.paused ? '准备播放' : '播放中', 'ok');
}
function playQueue(list, idx, label) {
  if (!list.length) return toast('列表里没有可播放的');
  S.queue = list; S.qi = idx;
  playTrack(list[idx], list, idx);
  toast(`播放「${label}」共 ${list.length} 首`);
}
function updateNowPlaying() {
  const t = S.cur;
  if (!t) return;
  $('#npTitle').textContent = t.name || '未命名';
  $('#npArtist').textContent = [t.singer, t.sourceLabel].filter(Boolean).join(' · ');
  const cv = $('#npCover');
  cv.style.backgroundImage = t.cover ? `url(${t.cover})` : '';
  $('#fsTitle').textContent = t.name || '未命名';
  $('#fsArtist').textContent = t.singer || '—';
  $('#fsCd').textContent = [t.album, t.sourceLabel, t.lossless ? '无损' : (t.ext || '').toUpperCase()].filter(Boolean).join(' · ');
  $('#fsCover').src = t.cover || '';
  $('#fsGlow').style.backgroundImage = t.cover ? `url(${t.cover})` : '';
  $('#fsCoverBox').style.visibility = t.cover ? 'visible' : 'hidden';
  reportTraySong([t.name, t.singer].filter(Boolean).join(' - '));
}
function markPlayingRows() {
  $$('.row.track').forEach(el => el.classList.toggle('playing', !!(S.cur && S.cur.kind === 'net' && el.dataset.k === S.cur.sid)));
  $$('.row.lib').forEach(el => el.classList.toggle('playing', !!(S.cur && S.cur.kind === 'local' && el.dataset.k === S.cur.id)));
}
function togglePlay() {
  if (!S.cur) { const first = visibleResults().find(r => r.stream); if (first) return playTrack(netTrack(first)); if (S.library.length) return playTrack(libTrack(S.library[0])); return toast('先选一首歌'); }
  if (audio.paused) { initAudioGraph(); audio.play().catch(() => { }); } else audio.pause();
}
function nextTrack(auto) {
  if (!S.queue.length) return;
  if (S.loop === 'shuffle') S.qi = Math.floor(Math.random() * S.queue.length);
  else S.qi = (S.qi + 1) % S.queue.length;
  playTrack(S.queue[S.qi], S.queue, S.qi);
  if (auto) toast('下一首');
}
function prevTrack() {
  if (!S.queue.length) return;
  if (audio.currentTime > 3) { audio.currentTime = 0; return; }
  S.qi = (S.qi - 1 + S.queue.length) % S.queue.length;
  playTrack(S.queue[S.qi], S.queue, S.qi);
}
/* 圆角实心图标: 线条更细更干净, 不靠粗描边撑形状 */
const PLAY_PATH = 'M8.9 6.1c0-1 1.1-1.7 2-1.1l8.3 5.2c.8.5.8 1.7 0 2.2l-8.3 5.2c-.9.5-2-.1-2-1.1z';
const PAUSE_MARKUP = '<rect x="8.4" y="5.5" width="3" height="13" rx="1.5"/><rect x="14.3" y="5.5" width="3" height="13" rx="1.5"/>';
function setPlayIcon(playing) {
  [['#playIcon', '#btnPlay'], ['#fsPlayIcon', '#fsPlay']].forEach(([sel]) => {
    const svg = $(sel); if (!svg) return;
    svg.innerHTML = playing ? PAUSE_MARKUP : `<path d="${PLAY_PATH}"/>`;
    svg.classList.remove('pop'); void svg.offsetWidth; svg.classList.add('pop');
    setTimeout(() => svg.classList.remove('pop'), 320);
  });
}
$('#btnPlay').onclick = togglePlay;
$('#btnNext').onclick = () => nextTrack();
$('#btnPrev').onclick = prevTrack;
$('#fsPlay').onclick = togglePlay;
$('#fsNext').onclick = () => nextTrack();
$('#fsPrev').onclick = prevTrack;
audio.onplay = () => { document.body.classList.add('playing', 'beat'); setPlayIcon(true); };
audio.onpause = () => { document.body.classList.remove('playing'); setPlayIcon(false); };
audio.onended = () => {
  if (S.loop === 'one') { audio.currentTime = 0; audio.play(); }
  else if (S.loop === 'list' && S.qi >= S.queue.length - 1) { document.body.classList.remove('playing'); setPlayIcon(false); }
  else nextTrack(true);
};
audio.onerror = () => {
  setStatus('播放失败', 'err');
  retryStale(S.cur);
};
audio.addEventListener('playing', () => { clearTimeout(PL.stall); PL.retried = ''; });
audio.addEventListener('timeupdate', () => { if (audio.currentTime > 0.2) clearTimeout(PL.stall); });
/* 直链过期 / 连接卡死(一个字节都不给) 时, 同一首重找一次音源, 别让用户自己去列表里再点一遍 */
function retryStale(t) {
  if (!t) return false;
  const key = trackKey(t);
  const i = S.queue.findIndex(x => trackKey(x) === key);
  if (PL.retried === key) {
    // 重找过还是不行: 别让用户对着静音发呆, 直接往下走
    toast('这首的音源不行，跳到下一首');
    if (i >= 0 && i + 1 < S.queue.length) setTimeout(() => playFav(S.queue[i + 1], S.queue, i + 1), 600);
    return false;
  }
  PL.retried = key;
  const song = songOfPlayable(t);
  if (!song || !song.name) return false;
  PL.pool.delete(plKey(song.name, song.singer));
  toast('这个音源不行，换一个…');
  setTimeout(() => { playFav(i >= 0 ? S.queue[i] : { kind: 'fav', song }, S.queue, i); }, 500);
  return true;
}
audio.addEventListener('playing', () => {
  if (S.view !== 'search') setStatus('播放中', 'ok');
});
audio.onloadedmetadata = () => {
  $('#dur').textContent = fmtTime(audio.duration);
  $('#fsDur').textContent = fmtTime(audio.duration);
  syncProgress();
};
/* 进度条: 白点(滑钮)和彩色填充必须同一帧写, 否则一个先到一个后到, 看着就是对不上 */
const SEEKS = [$('#seek'), $('#fsSeek')];
let seekDragging = null, seekRaf = 0;
// 填充色的分界点按"滑钮中心"算(滑钮本身占宽), 这样白点正好压在那条分界线上
const THUMB = 13;
function paintRange(el, frac) {
  const f = Math.min(1, Math.max(0, frac || 0));
  const w = el.clientWidth || 0;
  const fw = THUMB / 2 + Math.max(0, w - THUMB) * f;
  el.style.setProperty('--fw', fw.toFixed(2) + 'px');
  el.style.setProperty('--f', String(f));
  el.style.setProperty('--pct', (f * 100) + '%');
}
function syncProgress() {
  const cur = audio.currentTime || 0, dur = audio.duration || 0;
  $('#cur').textContent = fmtTime(cur);
  $('#fsCur').textContent = fmtTime(cur);
  if (!dur || !isFinite(dur)) return;
  const pct = Math.min(100, Math.max(0, (cur / dur) * 100));
  const v = String(Math.round(pct * 10));
  for (const el of SEEKS) {
    if (el === seekDragging) continue;        // 正在拖的那一根交给手指, 别抢
    if (el.value !== v) el.value = v;         // 滑钮位置
    paintRange(el, pct / 100);                // 填充色, 同一帧写
  }
}
function tickProgress() {
  syncProgress();
  seekRaf = audio.paused ? 0 : requestAnimationFrame(tickProgress);
}
function kickProgress() { if (!seekRaf && !audio.paused && !audio.ended) seekRaf = requestAnimationFrame(tickProgress); }
audio.ontimeupdate = syncProgress;
audio.onseeked = syncProgress;
audio.ondurationchange = syncProgress;
audio.addEventListener('play', kickProgress);
audio.addEventListener('playing', kickProgress);
addEventListener('resize', () => { syncProgress(); paintRange(vol, audio.volume); });  // dd: repaintRanges
audio.addEventListener('pause', () => { syncProgress(); });
audio.addEventListener('ended', () => { syncProgress(); });
function bindSeek(el) {
  el.oninput = () => {
    paintRange(el, el.value / 1000);                        // 拖动时填充跟着手指
    if (audio.duration) audio.currentTime = (el.value / 1000) * audio.duration;
  };
  el.onchange = () => { if (seekDragging === el) seekDragging = null; syncProgress(); };
  el.addEventListener('pointerdown', () => { seekDragging = el; });
  el.addEventListener('pointerup', () => { if (seekDragging === el) seekDragging = null; syncProgress(); });
  el.addEventListener('pointercancel', () => { if (seekDragging === el) seekDragging = null; syncProgress(); });
  el.addEventListener('blur', () => { if (seekDragging === el) { seekDragging = null; syncProgress(); } });
}
bindSeek($('#seek')); bindSeek($('#fsSeek'));
const vol = $('#vol');
vol.oninput = () => { audio.volume = vol.value / 100; paintRange(vol, vol.value / 100); remember('vol', +vol.value); };
paintRange(vol, audio.volume);
$('#btnMute').onclick = () => { audio.muted = !audio.muted; $('#btnMute').style.opacity = audio.muted ? .45 : 1; };
$('#btnLoop').onclick = () => {
  S.loop = S.loop === 'list' ? 'one' : S.loop === 'one' ? 'shuffle' : 'list';
  toast(S.loop === 'list' ? '列表循环' : S.loop === 'one' ? '单曲循环' : '随机播放');
  $('#btnLoop').style.color = S.loop === 'list' ? '' : 'var(--accent3)';
  remember('loop', S.loop);
};
function restorePrefs() {
  const p = prefs();
  if (typeof p.vol === 'number' && p.vol >= 0 && p.vol <= 100) {
    audio.volume = p.vol / 100; vol.value = p.vol; paintRange(vol, p.vol / 100);
  }
  if (p.loop === 'list' || p.loop === 'one' || p.loop === 'shuffle') {
    S.loop = p.loop;
    $('#btnLoop').style.color = S.loop === 'list' ? '' : 'var(--accent3)';
  }
  if (p.size) { S.size = +p.size; }
}
if (navigator.mediaSession) {
  try {
    navigator.mediaSession.setActionHandler('play', togglePlay);
    navigator.mediaSession.setActionHandler('pause', togglePlay);
    navigator.mediaSession.setActionHandler('nexttrack', () => nextTrack());
    navigator.mediaSession.setActionHandler('previoustrack', prevTrack);
  } catch (e) { }
}

/* ---------------------------------------------------------------- 歌词 */
function parseLrc(text) {
  if (!text) return [];
  const out = [];
  let offset = 0;
  const re = /\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g;
  text.split(/\r?\n/).forEach(raw => {
    const om = /\[offset:\s*(-?\d+)\]/i.exec(raw);
    if (om) { offset = (+om[1] || 0) / 1000; return; }
    const times = [];
    let m; re.lastIndex = 0;
    while ((m = re.exec(raw))) times.push((+m[1]) * 60 + (+m[2]) + (m[3] ? +('0.' + m[3]) : 0));
    if (!times.length) return;
    const txt = raw.replace(re, '').replace(/\[[a-z]+:[^\]]*\]/gi, '').trim();
    times.forEach(t => out.push({ t: t + offset, text: txt }));
  });
  out.sort((a, b) => a.t - b.t);
  return out;
}
// 没有时间轴的歌词(纯文本 lrc / 音源只给了词): 照样显示出来, 只是不高亮不跟随
const CREDIT_RE = /^(作词|作曲|编曲|制作人|出品|发行|监制|混音|母带|录音|吉他|贝斯|鼓|键盘|和声|统筹|企划|OP|SP)[:：]/i;
function plainLyric(text) {
  if (!text) return [];
  const lines = text.split(/\r?\n/)
    .map(l => l.replace(/\[[a-z]+:[^\]]*\]/gi, '').trim())
    .filter(l => l && !(CREDIT_RE.test(l) && l.length < 20));
  if (lines.length < 2) return [];
  return lines.map(l => ({ t: null, text: l }));
}
async function loadLyric(track) {
  renderLyricLines([]);
  const grab = async () => {
    const r = await fetch(track.lyricUrl);
    const text = await r.text();
    return { lines: parseLrc(text), text };
  };
  try {
    let { lines, text } = await grab();
    if (!lines.length && track.kind === 'net') {
      // 后端会在后台再找一份（可能略慢），等一下再问一次
      setLyricPane('#lyricsBody', '<div class="muted pad">歌词找一下…</div>');
      await new Promise(r => setTimeout(r, 3500));
      if (S.cur !== track) return;
      ({ lines, text } = await grab());
    }
    if (S.cur !== track) return;
    let staticOnly = false;
    if (!lines.length) {
      lines = plainLyric(text);                     // 没有时间轴也把词显示出来
      staticOnly = lines.length > 0;
    }
    S.lyric = { lines, idx: -1 };
    renderLyricLines(lines);
    if (staticOnly) toast('这首歌只有纯文本歌词（没有时间轴）');
    if (!lines.length) showNoLyric(track);
  } catch (err) { renderLyricLines([]); showNoLyric(track); }
}
function showNoLyric(track) {
  const hint = track.kind === 'local'
    ? `<div class="muted pad">没有找到歌词。<br><br><button class="ghost small" id="findLyric">联网找一份</button></div>`
    : '<div class="muted pad">这首歌没有提供歌词</div>';
  setLyricPane('#lyricsBody', hint);
  setLyricPane('#fsLines', `<div class="fl inst">${track.kind === 'local' ? '本地文件没有歌词，点右侧「联网找一份」' : '这首歌没有提供歌词'}</div>`);
  const btn = $('#findLyric');
  if (btn) btn.onclick = async () => {
    btn.textContent = '找歌词中…'; btn.disabled = true;
    try {
      const d = await post('/api/library/findlyric', { id: track.id });
      if (d.ok) {
        const lines = parseLrc(d.text);
        S.lyric = { lines, idx: -1 };
        renderLyricLines(lines);
        toast('歌词找到啦，已存成同名 .lrc');
        S.libReady = false;
      } else { toast('没找到歌词，换个音源试试'); btn.textContent = '联网找一份'; btn.disabled = false; }
    } catch (err) { toast('找歌词失败: ' + err.message); btn.textContent = '联网找一份'; btn.disabled = false; }
  };
}
function setLyricPane(sel, html) {
  const box = typeof sel === 'string' ? $(sel) : sel;
  if (!box) return;
  box.innerHTML = html;
  box._track = null; box._y = 0; box._manual = false;
}
function lyricTrack(box) {
  // 歌词放在一条"轨"里整体平移: 比逐帧写 scrollTop 顺, 也不会和 scroll-behavior 打架
  let t = box.firstElementChild;
  if (!t || !t.classList.contains('lyric-track')) {
    box.innerHTML = '<div class="lyric-track"></div>';
    t = box.firstElementChild;
  }
  if (!box._wheel) attachLyricWheel(box);
  padLyricTrack(box);
  return t;
}
function padLyricTrack(box) {
  const t = box._track || box.firstElementChild;
  if (!t) return;
  const pad = Math.max(1, Math.round(box.clientHeight * 0.5));
  if (t._pad !== pad) { t.style.paddingTop = pad + 'px'; t.style.paddingBottom = pad + 'px'; t._pad = pad; }
}
function attachLyricWheel(box) {
  box._wheel = true;
  box.addEventListener('wheel', e => {
    const t = box._track; if (!t) return;
    e.preventDefault();
    const max = Math.max(0, t.scrollHeight - box.clientHeight);
    const from = box._manual ? box._y : (box._y || 0);
    box._manual = true;
    box._y = Math.min(max, Math.max(0, from + e.deltaY));
    t.classList.add('dragging');
    t.style.transform = `translate3d(0, ${-box._y}px, 0)`;
    clearTimeout(box._mtimer);
    box._mtimer = setTimeout(() => { box._manual = false; t.classList.remove('dragging'); }, 3500);
  }, { passive: false });
  window.addEventListener('resize', () => { padLyricTrack(box); if (!box._manual) centerLyric(box, box._idx, box._center); });
}
function centerLyric(box, idx, center, force) {
  if (!box) return;
  const t = box._track; if (!t) return;
  box._idx = idx; box._center = center;
  if (box._manual && !force) return;
  const el = t.children[idx]; if (!el) return;
  padLyricTrack(box);
  const max = Math.max(0, t.scrollHeight - box.clientHeight);
  const y = Math.max(0, Math.min(max, el.offsetTop - box.clientHeight * center + el.clientHeight / 2));
  box._y = y;
  t.style.transform = `translate3d(0, ${-y}px, 0)`;
}
function renderLyricLines(lines) {
  const side = $('#lyricsBody'), fs = $('#fsLines');
  const put = (box, html, cls) => {
    if (!lines.length) {
      box.innerHTML = html;
      box._track = null; box._y = 0; box._manual = false;
      return;
    }
    const t = lyricTrack(box);
    t.innerHTML = html;
    box._track = t; box._y = 0; box._manual = false; box._idx = -1;
    t.style.transform = 'translate3d(0,0,0)';
    t.classList.remove('dragging');
    padLyricTrack(box);
    // 整首歌词换掉时淡入, 别硬切
    if (lines.length) {
      t.classList.remove('swap');
      void t.offsetWidth;
      t.classList.add('swap');
      setTimeout(() => t.classList.remove('swap'), 700);
    }
  };
  put(side, '<div class="muted pad">播放歌曲后显示歌词</div>');
  put(fs, '<div class="fl inst">♪ 纯音乐 / 暂无歌词</div>');
  if (!lines.length) return;
  put(side, lines.map((l, i) => `<div class="lv" data-i="${i}">${esc(l.text || '♪')}</div>`).join(''));
  put(fs, lines.map((l, i) => `<div class="fl ${l.text ? '' : 'inst'}" data-i="${i}">${esc(l.text || '♪')}</div>`).join(''));
  [side, fs].forEach(box => box.onclick = e => {
    const el = e.target.closest('[data-i]'); if (!el) return;
    const t = lines[+el.dataset.i];
    if (t && t.t != null) audio.currentTime = t.t;    // 纯文本歌词没有时间轴, 点了不跳
    box._manual = false;                              // 点了歌词就回到自动居中
    const tr = box._track; if (tr) tr.classList.remove('dragging');
  });
  S.lyric = { lines, idx: -1 };
}
function syncLyrics(t) {
  const L = S.lyric.lines;
  if (!L || !L.length || L[0].t == null) return;      // 静态歌词: 不跟随不强调
  let lo = 0, hi = L.length - 1, idx = -1;
  const tt = t + 0.18;
  while (lo <= hi) { const mid = (lo + hi) >> 1; if (L[mid].t <= tt) { idx = mid; lo = mid + 1; } else hi = mid - 1; }
  if (idx === S.lyric.idx) return;
  S.lyric.idx = idx;
  [['#lyricsBody', 0.5], ['#fsLines', 0.42]].forEach(([sel, center]) => {
    const box = $(sel); if (!box) return;
    const nodes = box._track ? box._track.children : box.querySelectorAll('.lv, .fl');
    for (let i = 0; i < nodes.length; i++) {
      const n = nodes[i], on = i === idx;
      n.classList.toggle('on', on);
      n.classList.toggle('near', Math.abs(i - idx) === 1);
    }
    centerLyric(box, idx, center);
  });
}
let lyrPaneT = 0;
function setLyricsPane(open) {
  const pane = $('#lyricsPane');
  if (!pane) return;
  clearTimeout(lyrPaneT);
  const app = $('#app');
  if (open) {
    pane.classList.remove('hidden', 'pane-out');
    app.style.gridTemplateColumns = '244px minmax(0, 1fr) 268px';
    void pane.offsetWidth;                       // 让动画从第 0 帧重新开始
    pane.classList.add('pane-in');
    lyrPaneT = setTimeout(() => pane.classList.remove('pane-in'), 480);
    $('#btnLyric').classList.add('on');
    // 面板刚显示时高度才有效, 重新算一次居中留白并对齐当前行
    requestAnimationFrame(() => {
      const box = $('#lyricsBody');
      padLyricTrack(box);
      centerLyric(box, box._idx, box._center === undefined ? .5 : box._center, true);
    });
  } else {
    // [本地补丁] 先滑出去, 滑完再隐藏并把内容区放宽 —— 原来是"啪"一下没了
    pane.classList.remove('pane-in');
    pane.classList.add('pane-out');
    $('#btnLyric').classList.remove('on');
    lyrPaneT = setTimeout(() => {
      pane.classList.add('hidden');
      pane.classList.remove('pane-out');
      app.style.gridTemplateColumns = '244px minmax(0, 1fr) 0px';
    }, 300);
  }
}
$('#btnLyric').onclick = () => {
  const pane = $('#lyricsPane');
  setLyricsPane(pane.classList.contains('hidden') || pane.classList.contains('pane-out'));
};
$('#lyricsClose').onclick = () => $('#btnLyric').click();

/* ---------------------------------------------------------------- 全屏歌词 */
function openFs() {
  if (!S.cur && !S.library.length) { toast('先选一首歌'); return; }
  S.fs = true;
  $('#npCover').classList.add('on');
  $('#npCover').title = '收起全屏歌词 (Esc)';
  $fs.classList.remove('hidden', 'closing');
  requestAnimationFrame(() => {
    fitCanvas(cvFs, ctxFs);
    const box = $('#fsLines');
    padLyricTrack(box);
    centerLyric(box, box._idx, box._center === undefined ? .42 : box._center, true);
  });
  syncLyrics(audio.currentTime - .2);
  setPlayIcon(!audio.paused);
}
function closeFs() {
  if (!S.fs) return;
  S.fs = false;
  $('#npCover').classList.remove('on');
  $('#npCover').title = '点开全屏歌词';
  $fs.classList.add('closing');
  setTimeout(() => { $fs.classList.add('hidden'); $fs.classList.remove('closing'); }, 320);
}
$('#fsToggle').onclick = () => closeFs();
$('#fsLyric').ondblclick = e => { if (e.target === $fs) closeFs(); };
// 全屏歌词统一走播放条左下角那张封面: 没开就开, 开着就关
function toggleFs() { S.fs ? closeFs() : openFs(); }
$('#npCover').onclick = toggleFs;
$('#fsCoverBox').onclick = () => closeFs();
$('#npCover').onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleFs(); } };

/* ---------------------------------------------------------------- 关于 */
let aboutCache = null;
async function loadAbout() {
  try {
    const a = aboutCache || (aboutCache = await api('/api/about'));
    $('#abName').textContent = a.app + ' ' + a.version;
    $('#abLine').textContent = `v${a.version} · 构建 ${a.build} · 制作者 ${a.author}`;
    document.title = a.app;
    $('#abLicenses').innerHTML = (a.licenses || []).map(d => `
      <div class="lic">
        <div class="lic-top"><b>${esc(d.name)}</b>${d.version ? `<span class="muted">${esc(d.version)}</span>` : ''}
          <span class="tag">${esc(d.license)}</span>
          <a class="lnk" href="${esc(d.url)}" target="_blank" rel="noreferrer">主页 ↗</a>
        </div>
        <div class="muted">${esc(d.note || '')}</div>
      </div>`).join('');
    const rt = a.runtime || {};
    const rows = [
      ['应用', `${a.app} ${a.version}`],
      ['制作者', a.author],
      ['构建日期', a.build],
      ['Python', rt.python || '—'],
      ['musicdl', rt.musicdl || '—'],
      ['已注册音源', (rt.sources || 0) + ' 个'],
      ['服务地址', rt.host || '—'],
      ['程序目录', rt.app_dir || '—'],
      ['下载目录', rt.save_dir || '—'],
      ['运行日志', rt.log || '—'],
      ['口味记录', rt.state || '—'],
      ['上游项目', a.upstream || '—'],
    ];
    $('#abRuntime').innerHTML = rows.map(([k, v]) =>
      `<div class="kv-row"><span class="muted">${esc(k)}</span><span class="kv-v">${esc(v)}</span></div>`).join('');
    $('#abNotice').innerHTML = (a.notice || []).map(t => `<li>${esc(t)}</li>`).join('');
    $('#abUpstream').onclick = () => window.open(a.upstream, '_blank');
  } catch (err) { toast('关于页读取失败: ' + err.message); }
}
$('#abLog').onclick = () => post('/api/reveal', { path: 'log' }).catch(() => { });
$('#abDir').onclick = () => post('/api/reveal', { what: 'app' }).catch(() => { });

/* ---------------------------------------------------------------- 设置 */
async function loadConfig() {
  try {
    const c = await api('/api/config');
    S.cfg = c;
    $('#setDir').value = c.save_dir || '';
    $('#setSize').value = c.search_size_per_source || 5;
    $('#setConc').value = c.download_concurrency || 3;
    $('#setSub').checked = !!c.source_subfolder;
    $('#cfgPath').textContent = 'config.json';
    const h = await api('/api/health');
    $('#healthText').textContent = `musicdl ${h.musicdl} · 已注册音源 ${h.sources} 个 · 进程 ${h.pid} · 下载目录 ${h.save_dir}`;
    $('#sideHint').textContent = h.save_dir || '';
    document.body.classList.toggle('frameless', !!h.frameless);      // 无边框时顶栏右上角出现窗口按钮
    if ($('#winCard')) $('#winCard').classList.toggle('hidden', !h.frameless);
    applyAppearance(c.appearance || {});                             // 主题色 / 玻璃 / 背景 / 律动条
    $('#setFrameless').checked = !!h.frameless;
  } catch (err) { toast('设置读取失败: ' + err.message); }
}
$('#setSave').onclick = async () => {
  await post('/api/config', {
    search_size_per_source: +$('#setSize').value || 5,
    download_concurrency: +$('#setConc').value || 3,
    source_subfolder: $('#setSub').checked,
  });
  toast('已保存');
};
$('#setDirSave').onclick = async () => { await post('/api/config', { save_dir: $('#setDir').value.trim() }); toast('下载目录已更新'); S.libReady = false; };
$('#setDirOpen').onclick = () => post('/api/reveal', { path: $('#setDir').value.trim() });
$('#openFolder').onclick = () => post('/api/reveal', {});
$('#openConfig').onclick = () => post('/api/openconfig');
$('#shutdownBtn').onclick = async () => { if (!confirm('关闭后台服务？窗口会断开，下次点快捷方式会重新启动。')) return; try { await post('/api/shutdown'); } catch (e) { } toast('后台服务已关闭'); };
$('#setGlass').oninput = e => applyLook({ glass: +e.target.value });
$('#setFrost').oninput = e => { applyLook({ frost: +e.target.value }); };
$('#setWave').onchange = e => applyLook({ wave: e.target.checked });
$('#setMotion').onchange = e => applyLook({ motion: e.target.checked });
function applyLook(o) {
  const cur = JSON.parse(localStorage.getItem('musicdl-look') || '{}');
  const next = Object.assign({ glass: 100, wave: true, motion: true }, cur, o);
  localStorage.setItem('musicdl-look', JSON.stringify(next));
  const g = next.glass / 100;
  document.documentElement.style.setProperty('--glass-alpha', (0.03 + g * 0.11).toFixed(3));
  document.documentElement.style.setProperty('--glass-blur',
    (Math.max(0, Math.min(100, (S.look || {}).frost == null ? 60 : +S.look.frost)) / 100 * 28).toFixed(1) + 'px');
  document.body.classList.toggle('no-wave', !next.wave);
  document.body.classList.toggle('no-motion', !next.motion);
  $('#setGlass').value = next.glass;
  $('#setWave').checked = next.wave;
  $('#setMotion').checked = next.motion;
}

/* ---------------------------------------------------------------- 缓存清理 */
const cachePicked = new Set();
function fmtBytes(n) {
  n = +n || 0;
  if (n < 1024) return n + ' B';
  if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
  return (n / 1048576).toFixed(n < 10485760 ? 2 : 1) + ' MB';
}
async function loadCache(rerender) {
  try {
    const r = await api('/api/cache');
    S.cache = r;
    if (rerender !== false && !cachePicked.size) r.items.forEach(i => { if (i.tick) cachePicked.add(i.id); });
    renderCache();
  } catch (err) {
    $('#cacheList').innerHTML = `<p class="muted">缓存统计失败：${err.message}</p>`;
  }
}
function renderCache() {
  const r = S.cache;
  if (!r) return;
  $('#cacheList').innerHTML = r.items.map(i => `
    <label class="cache-row${i.tick ? '' : ' soft'}">
      <input type="checkbox" data-cache="${i.id}" ${cachePicked.has(i.id) ? 'checked' : ''}>
      <span class="cache-name">${i.label}</span>
      <span class="cache-size">${fmtBytes(i.bytes)}${i.memItems ? ` · 内存 ${i.memItems} 项` : ''}</span>
      <span class="cache-note">${i.note}</span>
    </label>`).join('');
  $$('#cacheList input[data-cache]').forEach(el => {
    el.onchange = () => {
      if (el.checked) cachePicked.add(el.dataset.cache); else cachePicked.delete(el.dataset.cache);
      $('#cacheTotal').textContent = cacheTotalText();
    };
  });
  $('#cacheTotal').textContent = cacheTotalText();
}
function cacheTotalText() {
  const r = S.cache;
  const picked = r.items.filter(i => cachePicked.has(i.id));
  const bytes = picked.reduce((a, i) => a + i.bytes, 0);
  return `全盘 ${fmtBytes(r.totalBytes)} / ${r.totalFiles} 个文件 · 已选 ${picked.length} 项 ${fmtBytes(bytes)}`;
}
$('#cacheRefresh').onclick = () => loadCache(false).then(() => toast('已重新统计'));
$('#cacheFolder').onclick = () => post('/api/reveal', {});
$('#cacheClear').onclick = async () => {
  const r0 = S.cache;
  if (!cachePicked.size || !r0) return toast('先勾选要清理的项目');
  const names = r0.items.filter(i => cachePicked.has(i.id)).map(i => i.label).join('、');
  if (!confirm(`清理：${names}？\n\n歌单、下载的音乐、config.json 都不会动。`)) return;
  const btn = $('#cacheClear');
  btn.disabled = true;
  btn.textContent = '清理中…';
  try {
    const r = await post('/api/cache/clear', { targets: [...cachePicked] });
    S.cache = r;
    renderCache();
    const stuck = r.items.filter(i => i.failed).map(i => i.label);
    toast(`清理 ${r.freedFiles} 个文件，释放 ${fmtBytes(r.freedBytes)}`
      + (stuck.length ? ` · ${stuck.join('、')} 有文件被占用没删掉` : ''));
    console.log('[cache] cleared', r.cleared);
  } catch (err) {
    toast('清理失败：' + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = '清理选中';
  }
};

/* ---------------------------------------------------------------- 后台挂起(托盘) */
async function loadTray() {
  try {
    const t = await api('/api/tray');
    S.tray = t;
    const mins = Math.max(1, Math.round((t.idleLimit || 1800) / 60));
    $('#trayText').textContent = [
      t.available ? '托盘图标已挂在任务栏右下角' : '托盘没起来：' + (t.error || '原因未知'),
      t.windowOpen ? '窗口开着' : '窗口关着',
      t.resident ? '关窗后继续驻留' : `关窗后 ${mins} 分钟没动静就退出`,
      '进程 ' + t.pid,
      t.song ? '正在播放：' + t.song : '',
    ].filter(Boolean).join(' · ');
    $('#setTray').checked = !!t.resident;
    reportTraySong(S.cur ? [S.cur.name, S.cur.singer].filter(Boolean).join(' - ') : '');
  } catch (err) {
    $('#trayText').textContent = '读不到托盘状态：' + err.message;
  }
}
$('#setTray').onchange = async e => {
  await post('/api/config', { suspend_to_tray: e.target.checked });
  toast(e.target.checked ? '关窗后会留在托盘里' : '关窗后仍会按空闲时间自动退出');
  loadTray();
};
$('#trayOpen').onclick = async () => { await post('/api/tray/action', { action: 'open' }); toast('窗口叫回来了'); setTimeout(loadTray, 1200); };
$('#traySuspend').onclick = async () => {
  const r = await post('/api/tray/action', { action: 'suspend' });
  toast(r.closed ? `关掉了 ${r.closed} 个窗口，进程还在托盘里` : '没找到播放器窗口（可能已经关了）');
  setTimeout(loadTray, 1200);
};
$('#trayClear').onclick = async () => {
  const r = await post('/api/tray/action', { action: 'clear' });
  toast(`清理 ${r.freedFiles} 个缓存文件，释放 ${fmtBytes(r.freedBytes)}`);
  loadCache(false);
};
$('#trayQuit').onclick = async () => {
  if (!confirm('彻底退出冬冬音乐？托盘图标和后台服务都会关掉。')) return;
  await post('/api/tray/action', { action: 'quit' });
  toast('已退出，窗口会断开');
};
let lastTraySong = null;
function reportTraySong(text) {
  const t = String(text || '').slice(0, 80);
  if (t === lastTraySong) return;
  lastTraySong = t;
  post('/api/tray/song', { text: t }).catch(() => { });
}

/* ---------------------------------------------------------------- 快捷键 */
/* ---- 磨砂颗粒: 每块 .glass 里塞一层颗粒(样式在 CSS 的 .glass > .frost) ----
   动态生成的卡片(歌单、更新日志、壁纸列表)后加进来也要补上, 所以挂个 MutationObserver 兜着。 */
function installFrost(root) {
  (root || document).querySelectorAll('.glass').forEach(el => {
    if (!el.querySelector(':scope > .frost')) {
      const i = document.createElement('i');
      i.className = 'frost';
      el.prepend(i);
    }
  });
}
function watchFrost() {
  installFrost();
  let t = 0;
  new MutationObserver(() => {
    clearTimeout(t);
    t = setTimeout(() => installFrost(), 120);
  }).observe(document.body, { childList: true, subtree: true });
}

/* ---------------- 按键动效: 键盘上每按一个键, 对应控件动一下 + 中间冒一句提示 ----------------
   控件本体加一个临时动画类(强制回流后再加, 动画才能连着放第二次); 提示元素用 CSS 动画自取自灭 */
function keyAnim(sel, kind) {
  const el = typeof sel === 'string' ? $(sel) : sel;
  if (!el) return;
  const cls = kind === 'left' ? 'key-left' : kind === 'right' ? 'key-right' : kind === 'ring' ? 'key-ring' : 'key-flash';
  el.classList.remove('key-flash', 'key-left', 'key-right', 'key-ring');
  void el.offsetWidth;
  el.classList.add(cls);
  setTimeout(() => el.classList.remove(cls), 520);
}
let hintEl = null;
function keyHint(text) {
  if (!hintEl) { hintEl = document.createElement('div'); hintEl.id = 'keyHint'; document.body.appendChild(hintEl); }
  hintEl.textContent = text;
  hintEl.style.animation = 'none';
  void hintEl.offsetWidth;
  hintEl.style.animation = '';
}

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    keyHint('Esc 关闭 / 退出');
    closeCtx(); closeModal(false);
    if ($('#qDrawer').classList.contains('open')) { toggleQueue(false); return; }
  }
  if (e.key === 'Escape' && S.fs) { closeFs(); return; }
  const el = document.activeElement;
  const tag = (el && el.tagName) || '';
  const typing = /INPUT|SELECT|TEXTAREA/.test(tag) || !!(el && el.isContentEditable);
  if (e.key === ' ' && !typing) {
    // 焦点常留在刚点过的按钮上, 空格会再触发一次 click —— 于是「播放」又被自己按停
    e.preventDefault();
    e.stopPropagation();
    if (tag === 'BUTTON' && el.blur) el.blur();
    if (!e.repeat) {
      keyAnim('#btnPlay');                    // 动画先放, 后面真去播的时候出错也不影响这一下反馈
      try { togglePlay(); } catch (err) { /* 没歌可播也不影响按键反馈 */ }
      keyHint(audio.paused ? '␣ 播放' : '␣ 暂停');
    }
    return;
  }
  if (e.key === 'MediaPlayPause') { e.preventDefault(); togglePlay(); keyAnim('#btnPlay'); keyHint('⏯ 播放 / 暂停'); return; }
  if (e.key === 'MediaTrackNext') { e.preventDefault(); $('#btnNext').click(); keyAnim('#btnNext'); keyHint('⏭ 下一首'); return; }
  if (e.key === 'MediaTrackPrevious') { e.preventDefault(); $('#btnPrev').click(); keyAnim('#btnPrev'); keyHint('⏮ 上一首'); return; }
  if (typing) return;
  if (e.key === '/') { e.preventDefault(); $('#kw').focus(); keyAnim('.searchbox', 'ring'); keyHint('/ 搜索框'); return; }
  if (e.key === 'q' || e.key === 'Q') { keyAnim('#btnQueue'); keyHint('Q 播放队列'); try { toggleQueue(); } catch (err) { } return; }
  if (e.key === 'f' || e.key === 'F') {
    const wantFs = !S.fs;
    keyAnim('#npCover');
    try { wantFs ? openFs() : closeFs(); } catch (err) { }
    keyHint(wantFs ? 'F 全屏歌词' : 'F 收起全屏歌词');
    return;
  }
  if (e.key === 'ArrowRight') {
    keyAnim('#seek', 'right');                       // 没在放歌也要动一下 —— 按键反馈不能缺
    if (audio.duration) audio.currentTime = Math.min(audio.duration, audio.currentTime + 5);
    keyHint(audio.duration ? '→ 快进 5 秒' : '→ 快进 5 秒（还没在放歌）');
  }
  if (e.key === 'ArrowLeft') {
    keyAnim('#seek', 'left');
    if (audio.duration) audio.currentTime = Math.max(0, audio.currentTime - 5);
    keyHint(audio.duration ? '← 后退 5 秒' : '← 后退 5 秒（还没在放歌）');
  }
  if (e.key === 'ArrowUp') {
    audio.volume = Math.min(1, audio.volume + .05); vol.value = audio.volume * 100; paintRange(vol, audio.volume);
    keyAnim('#vol'); keyHint('↑ 音量 ' + Math.round(audio.volume * 100) + '%');
  }
  if (e.key === 'ArrowDown') {
    audio.volume = Math.max(0, audio.volume - .05); vol.value = audio.volume * 100; paintRange(vol, audio.volume);
    keyAnim('#vol'); keyHint('↓ 音量 ' + Math.round(audio.volume * 100) + '%');
  }
});

/* ============================================================
   喜欢 · 歌单 · 播放队列
   ============================================================ */
const PL = {
  lists: [], liked: new Set(), cur: null, songs: [], total: 0, checked: new Set(), page: 200, pool: new Map(),
  seq: 0, qDrag: null, qDrop: null, dragK: null, dropAt: null, retried: '',
};

/* 和 Python 端 item_key 保持一致: 歌名|第一位歌手(归一化) */
function plNorm(s) { return String(s == null ? '' : s).replace(/[\s\-_()（）\[\]【】·.,，、!！?？'"“”‘’]/g, '').toLowerCase(); }
function plMainSinger(s) { return plNorm(String(s == null ? '' : s).split(/[、,，/&;；]|feat\.?|ft\.?|with\s/i)[0]); }
function plKey(name, singer) { return plNorm(name) + '|' + plMainSinger(singer); }

/* ---- 各种来源 -> 一条收藏记录 ---- */
function songOfTrack(it) {          // 网络搜索结果行
  if (!it) return null;
  return {
    name: it.name, singer: it.singer, album: it.album, sourceLabel: it.sourceLabel || it.source,
    durationS: it.durationS || 0, cover: (/^https?:/.test(it.coverUrl || '') ? it.coverUrl : ''),
    coverUrl: it.coverUrl || '', ext: it.ext, lossless: it.lossless,
  };
}
function songOfLib(it) {            // 本地库行
  if (!it) return null;
  return {
    name: it.title, singer: it.artist, album: it.album, sourceLabel: '本地',
    durationS: it.durationS || 0, localId: it.id,
    coverUrl: it.hasCover ? `/api/coverfile?id=${it.id}` : '', ext: it.ext, lossless: it.lossless,
  };
}
function songOfPlayable(t) {        // 播放队列里的 track
  if (!t) return null;
  if (t.kind === 'fav') return t.song;
  if (t.kind === 'local') return {
    name: t.name, singer: t.singer, album: t.album, sourceLabel: '本地', durationS: t.durationS || 0,
    localId: t.id, coverUrl: t.cover || '', ext: t.ext, lossless: t.lossless,
  };
  return {
    name: t.name, singer: t.singer, album: t.album, sourceLabel: t.sourceLabel, durationS: t.durationS || 0,
    coverUrl: t.cover || '', ext: t.ext, lossless: t.lossless,
  };
}
const isLiked = song => !!song && PL.liked.has(plKey(song.name, song.singer));

function heartHtml(song) {
  if (!song || !song.name) return '';
  const k = plKey(song.name, song.singer);
  const on = PL.liked.has(k);
  return `<button class="heart${on ? ' on' : ''}" data-heart="${esc(k)}"
    title="${on ? '取消喜欢' : '喜欢（收进「我喜欢的音乐」）'}">${on ? '♥' : '♡'}</button>`;
}
function repaintHearts() {
  $$('[data-heart]').forEach(b => {
    const on = PL.liked.has(b.dataset.heart);
    b.classList.toggle('on', on);
    b.textContent = on ? '♥' : '♡';
  });
  syncNowLike();
}
function syncNowLike() {
  const song = songOfPlayable(S.cur);
  const on = isLiked(song);
  const b = $('#btnLike'), f = $('#fsLike');
  if (b) { b.classList.toggle('on', on); b.title = on ? '取消喜欢' : '喜欢这首歌'; }
  if (f) { f.classList.toggle('on', on); f.textContent = on ? '♥ 已喜欢' : '♥ 喜欢'; }
}

/* ---- 喜欢 ---- */
async function toggleLike(song, force, btn) {
  if (!song || !song.name) { toast('这首没有歌名，收不了'); return; }
  const k = plKey(song.name, song.singer);
  const on = force == null ? !PL.liked.has(k) : !!force;
  if (on) PL.liked.add(k); else PL.liked.delete(k);
  if (btn) {
    btn.classList.toggle('on', on);
    if (!btn.querySelector('svg')) btn.textContent = on ? '♥' : '♡';   // 图形按钮别被文字覆盖掉
    btn.classList.add('beat');
    setTimeout(() => btn.classList.remove('beat'), 520);
  }
  repaintHearts();
  try {
    const r = await post('/api/pl/like', { song, on });
    const n = r.likedCount != null ? r.likedCount : PL.liked.size;
    $('#plBadge').textContent = n ? String(n) : '';
    toast(on ? (r.dupe ? '已经在「我喜欢的音乐」里了' : `已收进「我喜欢的音乐」（共 ${n} 首）`) : '已取消喜欢');
    const likedCard = PL.lists.find(l => l.builtin);
    if (likedCard) likedCard.n = n;
    if (S.view === 'pl') loadPlGrid();
    if (S.view === 'plone' && PL.cur && PL.cur.id === 'liked') loadPlSongs('liked', true);
  } catch (err) {
    if (on) PL.liked.delete(k); else PL.liked.add(k);
    repaintHearts();
    toast('收藏失败: ' + err.message);
  }
}
$('#btnLike').onclick = () => toggleLike(songOfPlayable(S.cur), null, $('#btnLike'));
$('#fsLike').onclick = () => toggleLike(songOfPlayable(S.cur), null, $('#fsLike'));

/* 行内 ❤ 统一走事件代理(列表是重建的, 逐个绑定会丢) */
document.addEventListener('click', e => {
  const b = e.target.closest('[data-heart]');
  if (!b) return;
  e.stopPropagation();
  const row = b.closest('.row, .qrow');
  let song = null;
  if (row) {
    if (row.classList.contains('qrow')) song = songOfPlayable(S.queue[+row.dataset.qi]);
    else if (row.classList.contains('plsong')) song = PL.songs.find(s => s.k === row.dataset.k) || null;
    else if (row.classList.contains('lib')) song = songOfLib((S.library || []).find(x => x.id === row.dataset.id));
    else {
      const sid = row.dataset.k;
      const it = (S.results || []).find(x => x.sid === sid) || (S.taste || []).find(x => x.sid === sid)
        || (PL.pool.get(sid) || null);
      song = songOfTrack(it);
    }
  }
  toggleLike(song, null, b);
}, true);

/* ---- 歌单列表页(卡片网格) ---- */
async function loadPlGrid() {
  try {
    const d = await api('/api/pl');
    PL.lists = d.lists || [];
    PL.liked = new Set(d.likedKeys || []);
    $('#plBadge').textContent = d.likedCount ? String(d.likedCount) : '';
    const box = $('#plGrid');
    box.innerHTML = '';
    PL.lists.forEach((l, i) => box.appendChild(plCard(l, i)));
    $('#plEmpty').classList.toggle('hidden', PL.lists.length > 0);
    repaintHearts();
  } catch (err) { toast('歌单加载失败: ' + err.message); }
}
function plCard(l, i) {
  const el = document.createElement('button');
  el.className = 'plcard';
  el.style.setProperty('--i', i);
  el.dataset.id = l.id;
  el.innerHTML = `
    <div class="pc-art" style="${l.coverUrl ? `background-image:url(${esc(l.coverUrl)})` : ''}">${l.coverUrl ? '' : '♪'}
      ${l.builtin ? '<span class="pc-like">♥</span>' : ''}
      <span class="pc-play"><svg viewBox="0 0 24 24" class="solid" width="16" height="16"><path d="M8 5l11 7-11 7z"/></svg></span>
    </div>
    <div class="pc-name">${esc(l.name)}</div>
    <div class="pc-sub">${l.n} 首${l.builtin ? ' · 我喜欢的' : ''}</div>`;
  el.querySelector('.pc-play').onclick = e => { e.stopPropagation(); playPlaylist(l.id, l.name); };
  el.onclick = () => openPlOne(l.id);
  return el;
}
$('#plNew').onclick = async () => {
  const name = await askText('新建歌单', '', '歌单名字，比如「深夜开车」');
  if (name == null || !name) return;
  try {
    const r = await post('/api/pl/new', { name });
    toast(`已建好「${r.list.name}」，右键任意一行就能往里加歌`);
    await loadPlGrid();
  } catch (err) { toast('新建失败: ' + err.message); }
};
$('#plImport').onclick = () => $('#plFile').click();
$('#plFile').onchange = async e => {
  const f = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!f) return;
  try {
    const text = await f.text();
    const r = await post('/api/pl/import', { name: f.name.replace(/\.[^.]+$/, ''), filename: f.name, text });
    toast(`导入 ${r.parsed} 首，进了 ${r.added} 首`);
    await loadPlGrid();
    if (r.listId) openPlOne(r.listId);
  } catch (err) { toast('导入失败: ' + err.message); }
};

/* ---- 歌单详情(二级页) ---- */
function openPlOne(id) {
  PL.checked.clear();
  PL.cur = { id };
  showView('plone');
  loadPlSongs(id, true).catch(err => toast('读取歌单失败: ' + err.message));
}
$('#plBack').onclick = () => { PL.cur = null; showView('pl'); };
async function loadPlSongs(id, reset) {
  const offset = reset ? 0 : PL.songs.length;
  const d = await api(`/api/pl/songs?listId=${encodeURIComponent(id)}&offset=${offset}&limit=${PL.page}`);
  PL.cur = { id: d.id, name: d.name, builtin: d.builtin };
  PL.songs = reset ? d.songs : PL.songs.concat(d.songs);
  PL.total = d.total;
  renderPlSongs();
}
$('#plMore').onclick = () => loadPlSongs(PL.cur.id, false);
function renderPlSongs() {
  const l = PL.cur || {};
  $('#plOneName').textContent = l.name || '歌单';
  $('#plOneKind').textContent = l.builtin ? '我喜欢的音乐' : '自建歌单';
  $('#plOneSub').textContent = `${PL.total} 首${l.builtin ? ' · 点 ❤ 自动收进来' : ''}${PL.total > PL.songs.length ? `（已显示 ${PL.songs.length}）` : ''}`;
  const cover = (PL.songs[0] || {}).coverUrl || '';
  $('#plOneCover').style.backgroundImage = cover ? `url(${esc(cover)})` : '';
  $('#plOneCover').textContent = cover ? '' : '♪';
  $('#plOneActs').innerHTML = `
    <button class="primary" id="plPlayAll">播放全部</button>
    <button class="ghost" id="plQueueAll">加入队列</button>
    <button class="ghost" id="plDlAll">全部下载</button>
    ${l.builtin ? '' : '<button class="ghost" id="plRename">改名</button><button class="ghost" id="plDelList">删除歌单</button>'}
    <button class="ghost" id="plExpJson">导出 JSON</button>
    <button class="ghost" id="plExpM3u">导出 m3u8</button>`;
  $('#plPlayAll').onclick = () => playPlaylist(PL.cur.id, PL.cur.name);
  $('#plQueueAll').onclick = async () => {
    const d = await api(`/api/pl/songs?listId=${encodeURIComponent(PL.cur.id)}&offset=0&limit=1000`);
    if (!d.songs.length) return toast('这张歌单还是空的');
    appendQueue(d.songs.map(s => ({ kind: 'fav', song: s })), l.name);
  };
  $('#plDlAll').onclick = () => downloadFavs(PL.songs);
  if (!l.builtin) {
    $('#plRename').onclick = async () => {
      const name = await askText('歌单改名', PL.cur.name || '', '新名字');
      if (name == null || !name) return;
      await post('/api/pl/rename', { listId: PL.cur.id, name });
      toast('名字改好了');
      await loadPlSongs(PL.cur.id, true);
      loadPlGrid();
    };
    $('#plDelList').onclick = async () => {
      if (!confirm(`删除歌单「${PL.cur.name}」？歌不会丢，只是这张单子没了。`)) return;
      await post('/api/pl/delete', { listId: PL.cur.id });
      toast('歌单已删除');
      PL.cur = null;
      showView('pl');
    };
  }
  $('#plExpJson').onclick = () => exportPl(PL.cur.id, 'json');
  $('#plExpM3u').onclick = () => exportPl(PL.cur.id, 'm3u');

  const box = $('#plSongs');
  box.innerHTML = '';
  const frag = document.createDocumentFragment();
  PL.songs.forEach((s, i) => frag.appendChild(favRow(s, i)));
  box.appendChild(frag);
  $('#plSongsEmpty').classList.toggle('hidden', PL.songs.length > 0);
  $('#plMore').classList.toggle('hidden', PL.songs.length >= PL.total);
  updatePlSel();
}
function favRow(s, i) {
  const el = document.createElement('div');
  const on = PL.checked.has(s.k);
  el.className = 'row plsong' + (on ? ' picked' : '');
  el.draggable = true;
  el.dataset.k = s.k;
  el.dataset.i = i;
  const curSong = songOfPlayable(S.cur);
  el.classList.toggle('playing', !!curSong && plKey(curSong.name, curSong.singer) === s.k);
  el.innerHTML = `
    <span class="drag" title="按住拖动排序">⋮⋮</span>
    <label class="tick"><input type="checkbox" ${on ? 'checked' : ''}></label>
    <div class="thumb" style="${s.coverUrl ? `background-image:url(${esc(s.coverUrl)})` : ''}">${s.coverUrl ? '' : '♪'}</div>
    <div class="col-main">
      <div class="name">${esc(s.name)}
        ${s.localId ? '<i class="tag play">本地</i>' : '<i class="tag lossy">网络</i>'}
        ${s.lossless ? '<i class="tag lossless">无损</i>' : ''}
      </div>
      <div class="sub">${esc(s.singer || '未知歌手')}${s.album ? ' · ' + esc(s.album) : ''}${s.sourceLabel ? ' · ' + esc(s.sourceLabel) : ''}</div>
    </div>
    <div class="col-dur">${s.durText || fmtTime(s.durationS)}</div>
    <div class="row-act">
      ${heartHtml(s)}
      <button class="icon sm" data-act="play" title="播放"><svg viewBox="0 0 24 24"><path d="M8 5l11 7-11 7z"/></svg></button>
      <button class="icon sm" data-act="queue" title="加入播放列表"><svg viewBox="0 0 24 24"><path d="M4 7h10"/><path d="M4 12h10"/><path d="M4 17h7"/><path d="M17 12v7"/><path d="M13.5 15.5h7"/></svg></button>
      <button class="icon sm" data-act="more" title="更多">⋯</button>
      <button class="icon sm" data-act="rm" title="从歌单移出"><svg viewBox="0 0 24 24"><path d="M6 6l12 12"/><path d="M18 6L6 18"/></svg></button>
    </div>`;
  el.querySelector('input').onchange = e => {
    e.target.checked ? PL.checked.add(s.k) : PL.checked.delete(s.k);
    el.classList.toggle('picked', e.target.checked);
    updatePlSel();
  };
  el.querySelector('[data-act=play]').onclick = e => { e.stopPropagation(); playFav({ kind: 'fav', song: s }, favQueue(), i); };
  el.querySelector('[data-act=queue]').onclick = e => { e.stopPropagation(); appendQueue([{ kind: 'fav', song: s }], PL.cur && PL.cur.name); };
  el.querySelector('[data-act=more]').onclick = e => { e.stopPropagation(); openFavMenu(s, e.currentTarget); };
  el.querySelector('[data-act=rm]').onclick = e => { e.stopPropagation(); removeFavs([s.k]); };
  el.ondblclick = () => playFav({ kind: 'fav', song: s }, favQueue(), i);
  el.oncontextmenu = e => { if (e.target.closest('.drag') || e.target.closest('input')) return; e.preventDefault(); openFavMenu(s, el); };
  el.ondragstart = e => {
    PL.dragK = s.k;
    el.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    try { e.dataTransfer.setData('text/plain', s.k); } catch (err) { }
  };
  el.ondragend = () => { el.classList.remove('dragging'); PL.dragK = null; clearDropHints(); };
  el.ondragover = e => {
    if (!PL.dragK || PL.dragK === s.k) return;
    e.preventDefault();
    const r = el.getBoundingClientRect();
    const after = (e.clientY - r.top) > r.height / 2;
    clearDropHints();
    el.classList.add(after ? 'drop-after' : 'drop-before');
    PL.dropAt = { k: s.k, after };
  };
  el.ondrop = async e => {
    e.preventDefault();
    const at = PL.dropAt;
    clearDropHints();
    if (!PL.dragK || !at || PL.dragK === at.k) return;
    await moveFav(PL.dragK, at.k, at.after);
  };
  return el;
}
function clearDropHints() { $$('.drop-before, .drop-after').forEach(x => x.classList.remove('drop-before', 'drop-after')); }
function updatePlSel() {
  const n = PL.checked.size;
  $('#plSelInfo').textContent = n ? `已选 ${n} 首` : '勾选多首可以批量加歌 / 移出';
  $('#plSelDel').textContent = n ? `移出选中 (${n})` : '移出选中';
  $('#plSelAdd').disabled = !n;
  $('#plSelQueue').disabled = !n;
  $('#plSelDel').disabled = !n;
}
$('#plSelAll').onclick = () => { PL.songs.forEach(s => PL.checked.add(s.k)); renderPlSongs(); };
$('#plSelNone').onclick = () => { PL.checked.clear(); renderPlSongs(); };
$('#plSelDel').onclick = () => removeFavs([...PL.checked]);
$('#plSelQueue').onclick = () => {
  const list = PL.songs.filter(s => PL.checked.has(s.k)).map(s => ({ kind: 'fav', song: s }));
  if (!list.length) return toast('先勾选几首');
  appendQueue(list, PL.cur && PL.cur.name);
};
$('#plSelAdd').onclick = async () => {
  const songs = PL.songs.filter(s => PL.checked.has(s.k));
  if (!songs.length) return toast('先勾选几首');
  const ids = await pickAndAdd(songs, true);
  if (ids) { PL.checked.clear(); renderPlSongs(); }
};

async function removeFavs(keys) {
  if (!keys || !keys.length) return toast('先勾选几首');
  const songs = PL.songs.filter(s => keys.includes(s.k));
  try {
    if (PL.cur && PL.cur.builtin) {
      for (const s of songs) await post('/api/pl/like', { song: s, on: false });
    } else {
      await post('/api/pl/remove', { listId: PL.cur.id, songs });
    }
  } catch (err) { return toast('移出失败: ' + err.message); }
  keys.forEach(k => { PL.checked.delete(k); PL.liked.delete(k); });
  toast(`移出 ${keys.length} 首`);
  repaintHearts();
  await loadPlSongs(PL.cur.id, true);
  loadPlGrid();
}
async function moveFav(dragK, atK, after) {
  const keys = PL.songs.map(s => s.k);
  const from = keys.indexOf(dragK);
  if (from < 0) return;
  keys.splice(from, 1);
  let to = keys.indexOf(atK);
  if (to < 0) to = keys.length;
  else if (after) to += 1;
  keys.splice(to, 0, dragK);
  const byKey = new Map(PL.songs.map(s => [s.k, s]));
  PL.songs = keys.map(k => byKey.get(k)).filter(Boolean);
  renderPlSongs();
  try { await post('/api/pl/reorder', { listId: PL.cur.id, keys }); }
  catch (err) { toast('顺序没存上: ' + err.message); loadPlSongs(PL.cur.id, true); }
}
async function exportPl(id, fmt) {
  try {
    const r = await fetch(`/api/pl/export?listId=${encodeURIComponent(id)}&fmt=${fmt}`);
    const text = await r.text();
    const name = ((PL.cur && PL.cur.name) || 'playlist').replace(/[\\/:*?"<>|]/g, '_');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
    a.download = `${name}.${fmt === 'm3u' ? 'm3u8' : 'json'}`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    toast('已导出 ' + a.download);
  } catch (err) { toast('导出失败: ' + err.message); }
}

/* 歌单点歌: 本地有就秒开, 没有就重新解析 ---- */
function favQueue() { return PL.songs.map(s => ({ kind: 'fav', song: s })); }
/* 先把播放条刷成"正在解析这首", 解析完再交给 playTrack 接管 */
function paintNow(track) {
  const song = songOfPlayable(track) || {};
  $('#npTitle').textContent = song.name || '未播放';
  $('#npArtist').textContent = [song.singer, song.sourceLabel].filter(Boolean).join(' · ') || '正在播放';
  $('#npCover').style.backgroundImage = song.coverUrl ? `url(${esc(song.coverUrl)})` : '';
  $('#npCover').textContent = song.coverUrl ? '' : '';
  document.body.classList.add('playing');
  setPlayIcon(true);
  syncNowLike();
  if (S.fs) { $('#fsTitle').textContent = song.name || ''; $('#fsArtist').textContent = song.singer || ''; }
}
async function playPlaylist(id, name) {
  const d = await api(`/api/pl/songs?listId=${encodeURIComponent(id)}&offset=0&limit=500`);
  if (!d.songs.length) return toast('这张歌单还是空的');
  d.songs.forEach(s => PL.pool.set(plKey(s.name, s.singer), s));
  const q = d.songs.map(s => ({ kind: 'fav', song: s }));
  toast(`开始播放「${name || d.name}」，共 ${d.total} 首`);
  playFav(q[0], q, 0);
}
async function playFav(track, queue, index) {
  const song = track.song || track;
  const k = plKey(song.name, song.singer);
  const my = ++PL.seq;                 // 点了别的歌之后, 这次迟到的解析结果就不要了
  if (queue && queue.length) { S.queue = queue; S.qi = index || 0; }
  S.cur = track;
  queueSave();
  if (!$('#qDrawer').classList.contains('hidden')) renderQueue();
  paintNow(track);
  const hit = PL.pool.get(k);
  const stale = () => my !== PL.seq;
  try {
    if (hit && hit.localId) {
      const t = libTrack(await libFull(hit.localId));
      return stale() ? undefined : playTrack(t, queue, index);
    }
    setStatus('解析中…', 'busy');
    $('#npArtist').textContent = `${song.singer || ''} · 正在重新找音源…`;
    const slow = setTimeout(() => { if (!stale()) setStatus('音源有点慢，再等等…', 'busy'); }, 8000);
    let r;
    try {
      r = await post('/api/reopen', { name: song.name, singer: song.singer, durationS: song.durationS });
    } finally { clearTimeout(slow); }
    if (stale()) return;
    if (r.kind === 'local') {
      PL.pool.set(k, { k, localId: r.item.id });
      return playTrack(libTrack(await libFull(r.item.id)), queue, index);
    }
    const it = r.item;
    PL.pool.set(k, Object.assign({}, it, { k }));
    if (it.stream) return playTrack(netTrack(it), queue, index);
    return playItem(it);                   // 原有的点播解析 + 轮询接手
  } catch (err) {
    if (stale()) return;
    setStatus('这首没了', 'warn');
    toast(`「${song.name}」没解析到: ` + err.message);
    if (queue && index + 1 < queue.length) setTimeout(() => playFav(queue[index + 1], queue, index + 1), 700);
  }
}
/* 本地库详情: 库里没有这次扫描到的文件时, 就按 id 现取一份 */
async function libFull(id) {
  const real = (S.library || []).find(x => x.id === id);
  if (real) return real;
  try {
    const d = await api('/api/library');
    S.library = d.items || d.songs || [];
    const hit = S.library.find(x => x.id === id);
    if (hit) return hit;
  } catch (e) { }
  return { id, title: '本地曲目', artist: '', album: '', durationS: 0, ext: '', lossless: false, hasLyric: false, hasCover: false };
}
async function downloadFavs(songs) {
  const sids = [], pending = [];
  for (const s of songs) {
    const hit = PL.pool.get(plKey(s.name, s.singer));
    if (hit && hit.sid) sids.push(hit.sid);
    else if (hit && hit.localId) { /* 已经是本地文件了 */ }
    else pending.push(s);
  }
  if (sids.length) downloadSids(sids, '歌单批量');
  let n = 0;
  for (const s of pending.slice(0, 50)) {
    try {
      const r = await post('/api/reopen', { name: s.name, singer: s.singer, durationS: s.durationS });
      if (r.kind === 'net' && r.item && r.item.sid) {
        PL.pool.set(plKey(s.name, s.singer), Object.assign({}, r.item, { k: plKey(s.name, s.singer) }));
        downloadSids([r.item.sid], s.name);
        n++;
      } else if (r.kind === 'local') { n++; }
    } catch (e) { }
  }
  toast(`提交下载：直接送 ${sids.length} 首${n ? '，新解析 ' + n + ' 首' : '，其余解析不到'}`);
}

/* ---- 播放队列(抽屉) ---- */
function trackKey(t) {
  if (!t) return '';
  if (t.kind === 'fav') { const s = t.song; return 'fav:' + plKey(s.name, s.singer); }
  return t.kind === 'local' ? 'local:' + t.id : 'net:' + t.sid;
}
function queueSave() {
  try {
    localStorage.setItem('dd.queue', JSON.stringify({
      q: S.queue.map(t => (t.kind === 'fav' ? { kind: 'fav', song: t.song } : t)), i: S.qi,
    }));
  } catch (e) { }
}
function queueLoad() {
  try {
    const d = JSON.parse(localStorage.getItem('dd.queue') || '{}');
    if (Array.isArray(d.q) && d.q.length) { S.queue = d.q; S.qi = Math.min(Math.max(0, d.i || 0), d.q.length - 1); }
  } catch (e) { }
}
function appendQueue(tracks, label) {
  if (!tracks || !tracks.length) return;
  let added = 0;
  tracks.forEach(t => {
    const k = trackKey(t);
    if (S.queue.some(x => trackKey(x) === k)) return;
    t.manual = true;
    S.queue.push(t);
    added++;
  });
  queueSave();
  renderQueue();
  toast(added ? `已加入播放列表：${added} 首（队列共 ${S.queue.length} 首）` : '这些歌已经在播放列表里了');
}
function toggleQueue(force) {
  const d = $('#qDrawer');
  const on = force == null ? !d.classList.contains('open') : !!force;
  d.classList.toggle('hidden', !on);
  d.classList.toggle('open', on);
  $('#btnQueue').classList.toggle('on', on);
  if (on) { renderQueue(); lgRowsIn('q'); }   // [本地补丁] 打开队列抽屉时整列错峰入场(原来一行动画都没有)
}
$('#btnQueue').onclick = e => { e.stopPropagation(); toggleQueue(); };
$('#qClose').onclick = () => toggleQueue(false);
$('#qClear').onclick = () => {
  if (!S.queue.length) return;
  S.queue = []; S.qi = -1; queueSave(); renderQueue(); toast('队列清空了');
};
$('#qSave').onclick = async () => {
  if (!S.queue.length) return toast('队列是空的');
  const songs = S.queue.map(songOfPlayable).filter(s => s && s.name);
  const name = await askText('存成歌单', `队列 ${fmtDate(Date.now() / 1000)}`, '歌单名字');
  if (name == null || !name) return;
  try {
    const r = await post('/api/pl/new', { name });
    await post('/api/pl/add', { listId: r.list.id, songs });
    toast(`已存成「${r.list.name}」(${songs.length} 首)`);
    loadPlGrid();
  } catch (err) { toast('存歌单失败: ' + err.message); }
};
let qSig = '';
let qLen = 0;
function queueSig() {
  return S.queue.map(t => trackKey(t)).join('\u0001') + '\u0002' + trackKey(S.cur);
}
function renderQueue(force) {
  const box = $('#qList');
  if (!box) return;
  // [本地补丁] 队列没真变就不重建 —— 原来每次调用都整列重建, 滚动位置回到顶部、序号整列重排,
  // 看着就是"数字乱跳"。签名一样时只更新计数和当前曲高亮。
  const sig = queueSig();
  if (!force && sig === qSig) {
    $('#qCount').textContent = `${S.queue.length} 首`;
    const badge0 = $('#qBadge');
    if (badge0) { badge0.textContent = S.queue.length > 99 ? '99+' : String(S.queue.length); badge0.classList.toggle('hidden', !S.queue.length); }
    const curK0 = trackKey(S.cur);
    [...box.children].forEach((el, i) => el.classList.toggle('cur', !!curK0 && curK0 === trackKey(S.queue[i])));
    return;
  }
  qSig = sig;
  const qGrew = S.queue.length > qLen;          // [本地补丁] 只有"变多了"才播入场动画(删一首不该整列重跳)
  qLen = S.queue.length;
  const keepScroll = box.scrollTop;
  $('#qCount').textContent = `${S.queue.length} 首`;
  const badge = $('#qBadge');
  if (badge) {
    badge.textContent = S.queue.length > 99 ? '99+' : String(S.queue.length);
    badge.classList.toggle('hidden', !S.queue.length);
  }
  $('#qEmpty').classList.toggle('hidden', S.queue.length > 0);
  box.innerHTML = '';
  const frag = document.createDocumentFragment();
  S.queue.forEach((t, i) => {
    const s = songOfPlayable(t) || {};
    const el = document.createElement('div');
    el.className = 'qrow' + (S.cur && trackKey(S.cur) === trackKey(t) ? ' cur' : '');
    el.draggable = true;
    el.dataset.qi = i;
    el.innerHTML = `
      <span class="qi">${i + 1}</span>
      <span class="qcover" style="${s.coverUrl ? `background-image:url(${esc(s.coverUrl)});background-size:cover` : ''}">${s.coverUrl ? '' : '♪'}</span>
      <span class="qmain"><span class="qn">${esc(s.name || '—')}</span>
        <span class="qs">${esc(s.singer || '')}${s.sourceLabel ? ' · ' + esc(s.sourceLabel) : ''}${t.manual ? ' · 手动加入' : ''}</span></span>
      ${heartHtml(s)}
      <button class="qdel" title="从队列移除">✕</button>`;
    el.onclick = e => {
      if (e.target.closest('.qdel') || e.target.closest('[data-heart]')) return;
      playTrack(t, S.queue, i);
    };
    el.querySelector('.qdel').onclick = e => {
      e.stopPropagation();
      S.queue.splice(i, 1);
      if (S.qi >= i) S.qi = Math.max(0, S.qi - 1);
      queueSave();
      renderQueue();
    };
    el.ondragstart = e => { PL.qDrag = i; el.classList.add('dragging'); e.dataTransfer.effectAllowed = 'move'; try { e.dataTransfer.setData('text/plain', String(i)); } catch (err) { } };
    el.ondragend = () => { el.classList.remove('dragging'); PL.qDrag = null; clearDropHints(); };
    el.ondragover = e => {
      if (PL.qDrag == null || PL.qDrag === i) return;
      e.preventDefault();
      const r = el.getBoundingClientRect();
      const after = (e.clientY - r.top) > r.height / 2;
      clearDropHints();
      el.classList.add(after ? 'drop-after' : 'drop-before');
      PL.qDrop = { i, after };
    };
    el.ondrop = e => {
      e.preventDefault();
      clearDropHints();
      const d = PL.qDrop;
      if (PL.qDrag == null || !d || d.i === PL.qDrag) return;
      const curK = trackKey(S.cur);
      const [moved] = S.queue.splice(PL.qDrag, 1);
      const to = d.after ? d.i + 1 : d.i;
      S.queue.splice(to > PL.qDrag ? to - 1 : to, 0, moved);
      S.qi = Math.max(0, S.queue.findIndex(x => trackKey(x) === curK));
      queueSave();
      renderQueue();
    };
    frag.appendChild(el);
  });
  box.appendChild(frag);
  box.scrollTop = keepScroll;                 // [本地补丁] 重建也把滚动位置放回去(否则看队列时会被顶回顶部)
  if (qGrew) lgRowsIn('q');
}

/* ---- 右键菜单 ---- */
const MENU_LOADING = '<span class="til">读取中…</span>';
function openCtx(x, y, html, bind) {
  const m = $('#ctxMenu');
  m.innerHTML = html;
  m.classList.remove('hidden');
  const r = m.getBoundingClientRect();
  m.style.left = Math.max(6, Math.min(x, innerWidth - r.width - 8)) + 'px';
  m.style.top = Math.max(6, Math.min(y, innerHeight - r.height - 8)) + 'px';
  if (bind) bind(m);
}
function closeCtx() { $('#ctxMenu').classList.add('hidden'); }
document.addEventListener('click', e => { if (!e.target.closest('#ctxMenu')) closeCtx(); });
window.addEventListener('blur', closeCtx);
document.addEventListener('scroll', closeCtx, true);
async function menuPlaylistsHtml() {
  await loadPlGrid();                 // 菜单里的歌单永远是最新的(刚建的也在)
  const mine = PL.lists.filter(l => !l.builtin);
  return mine.map(l => `<button data-list="${esc(l.id)}">${esc(l.name)}<span class="muted" style="margin-left:auto">${l.n}</span></button>`).join('')
    + '<button data-newlist="1">＋ 新建歌单…</button>';
}
function bindMenuList(m, songs) {
  m.querySelectorAll('[data-list]').forEach(b => b.onclick = async () => {
    closeCtx();
    const r = await post('/api/pl/add', { listId: b.dataset.list, songs });
    toast(r.result[0].added ? '已加进歌单' : '已经在里面了');
    if (S.view === 'pl') loadPlGrid();
  });
  const nl = m.querySelector('[data-newlist]');
  if (nl) nl.onclick = async () => {
    closeCtx();
    const name = await askText('新建歌单', '', '歌单名字');
    if (name == null || !name) return;
    try {
      const r = await post('/api/pl/new', { name });
      const r2 = await post('/api/pl/add', { listId: r.list.id, songs });
      toast(`已建「${r.list.name}」并加进 ${r2.result[0].added} 首`);
      loadPlGrid();
    } catch (err) { toast('没加成: ' + err.message); }
  };
}
function openRowMenu(it, anchor) {
  const song = songOfTrack(it);
  if (!song) return;
  const r = anchor.getBoundingClientRect();
  const on = isLiked(song);
  openCtx(r.left - 190, r.bottom + 4, `
    <div class="til">${esc(song.name)} · ${esc(song.singer || '')}</div>
    <button data-a="like">${on ? '♡ 取消喜欢' : '♥ 喜欢'}</button>
    <div class="sub"><button data-a="noop">加入歌单 ▸</button><div class="submenu">${MENU_LOADING}</div></div>
    <button data-a="queue">加入播放列表</button>
    <button data-a="dl">下载这首</button>
    <div class="sep"></div>
    <button data-a="copy">复制歌名</button>`, async m => {
    m.querySelector('.submenu').innerHTML = await menuPlaylistsHtml();
    bindMenuList(m, [song]);
    m.querySelector('[data-a=like]').onclick = () => { closeCtx(); toggleLike(song); };
    m.querySelector('[data-a=queue]').onclick = () => { closeCtx(); appendQueue([netTrack(it)], '右键'); };
    m.querySelector('[data-a=dl]').onclick = () => { closeCtx(); downloadSids([it.sid], it.name); };
    m.querySelector('[data-a=copy]').onclick = () => { closeCtx(); copyText(`${song.name} - ${song.singer}`); };
  });
}
function openFavMenu(s, anchor) {
  const r = anchor.getBoundingClientRect();
  const on = isLiked(s);
  // 歌单里的行几乎占满一屏, 菜单往左边放会盖住导航: 放不下就贴到行的右侧
  let mx = r.left - 190;
  if (mx < 260) mx = Math.min(r.right - 210, window.innerWidth - 210);
  openCtx(mx, r.bottom + 4, `
    <div class="til">${esc(s.name)} · ${esc(s.singer || '')}</div>
    <button data-a="like">${on ? '♡ 取消喜欢' : '♥ 喜欢'}</button>
    <div class="sub"><button data-a="noop">加入其它歌单 ▸</button><div class="submenu">${MENU_LOADING}</div></div>
    <button data-a="queue">加入播放列表</button>
    <div class="sep"></div>
    <button data-a="rm">${PL.cur && PL.cur.builtin ? '取消喜欢（从这里拿走）' : '从这张歌单移出'}</button>`, async m => {
    m.querySelector('.submenu').innerHTML = await menuPlaylistsHtml();
    bindMenuList(m, [s]);
    m.querySelector('[data-a=like]').onclick = () => { closeCtx(); toggleLike(s); };
    m.querySelector('[data-a=queue]').onclick = () => { closeCtx(); appendQueue([{ kind: 'fav', song: s }], PL.cur && PL.cur.name); };
    m.querySelector('[data-a=rm]').onclick = () => { closeCtx(); removeFavs([s.k]); };
  });
}
function openLibMenu(it, row) {
  const song = songOfLib(it);
  const r = row.getBoundingClientRect();
  const on = isLiked(song);
  openCtx(r.left + 40, r.top + r.height - 6, `
    <div class="til">${esc(song.name)} · ${esc(song.singer || '')}</div>
    <button data-a="like">${on ? '♡ 取消喜欢' : '♥ 喜欢'}</button>
    <div class="sub"><button data-a="noop">加入歌单 ▸</button><div class="submenu">${MENU_LOADING}</div></div>
    <button data-a="queue">加入播放列表</button>
    <button data-a="play">播放</button>
    <button data-a="reveal">定位文件</button>`, async m => {
    m.querySelector('.submenu').innerHTML = await menuPlaylistsHtml();
    bindMenuList(m, [song]);
    m.querySelector('[data-a=like]').onclick = () => { closeCtx(); toggleLike(song); };
    m.querySelector('[data-a=queue]').onclick = () => { closeCtx(); appendQueue([libTrack(it)], '右键'); };
    m.querySelector('[data-a=play]').onclick = () => { closeCtx(); playTrack(libTrack(it)); };
    m.querySelector('[data-a=reveal]').onclick = () => { closeCtx(); post('/api/reveal', { path: it.path }); };
  });
}
async function pickAndAdd(songs, multi) {
  await loadPlGrid();
  const ids = await pickDialog(PL.lists.filter(l => !l.builtin));
  if (!ids || !ids.length) return null;
  const real = ids.filter(x => x !== '__new');
  if (ids.includes('__new')) {
    const name = await askText('新建歌单', '', '歌单名字');
    if (name) { const r = await post('/api/pl/new', { name }); real.push(r.list.id); }
  }
  if (!real.length) return null;
  const r = await post('/api/pl/add', { listIds: real, songs });
  const added = (r.result || []).reduce((a, x) => a + (x.added || 0), 0);
  toast(`处理 ${real.length} 张歌单，新加进去 ${added} 首`);
  loadPlGrid();
  if (PL.cur && real.includes(PL.cur.id)) loadPlSongs(PL.cur.id, true);
  return real;
}
/* 多选歌单弹窗 */
function pickDialog(list) {
  return new Promise(resolve => {
    const m = $('#modal');
    $('#modalTitle').textContent = '加入哪些歌单？';
    const inp = $('#modalInput');
    inp.classList.add('hidden');
    const old = m.querySelector('.modal-pick');
    if (old) old.remove();
    const box = document.createElement('div');
    box.className = 'modal-pick';
    box.style.cssText = 'max-height:280px;overflow:auto';
    box.innerHTML = list.map(l => `<label class="pick-row"><input type="checkbox" value="${esc(l.id)}"> ${esc(l.name)} <span class="muted">${l.n} 首</span></label>`).join('')
      + '<label class="pick-row"><input type="checkbox" value="__new"> ＋ 新建歌单…</label>';
    m.querySelector('.modal-box').insertBefore(box, m.querySelector('.modal-acts'));
    m.classList.remove('hidden');
    const done = vals => {
      inp.classList.remove('hidden');
      box.remove();
      m.classList.add('hidden');
      $('#modalOk').onclick = null;
      $('#modalCancel').onclick = null;
      resolve(vals);
    };
    $('#modalOk').onclick = () => done([...box.querySelectorAll('input:checked')].map(x => x.value));
    $('#modalCancel').onclick = () => done(null);
  });
}
function copyText(t) {
  if (navigator.clipboard) navigator.clipboard.writeText(t).then(() => toast('已复制：' + t), () => toast(t));
  else toast(t);
}

/* ---- 通用输入弹窗 ---- */
let modalResolve = null;
function askText(title, value, hint) {
  return new Promise(resolve => {
    modalResolve = resolve;
    const m = $('#modal');
    $('#modalTitle').textContent = title;
    const inp = $('#modalInput');
    inp.classList.remove('hidden');
    inp.value = value || '';
    inp.placeholder = hint || '';
    const old = m.querySelector('.modal-pick');
    if (old) old.remove();
    m.classList.remove('hidden');
    setTimeout(() => { inp.focus(); inp.select(); }, 40);
    $('#modalOk').onclick = () => { const v = inp.value.trim(); resolve3(v); };
    $('#modalCancel').onclick = () => resolve3(null);
    inp.onkeydown = e => {
      if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); resolve3(inp.value.trim()); }
      if (e.key === 'Escape') { e.preventDefault(); resolve3(null); }
    };
    function resolve3(v) {
      inp.onkeydown = null;
      m.classList.add('hidden');
      modalResolve = null;
      resolve(v);
    }
  });
}
function closeCtxKeys() { closeCtx(); }
function closeModal() {
  const m = $('#modal');
  if (m) m.classList.add('hidden');
  $('#modalCancel').onclick = null;
  $('#modalOk').onclick = null;
}

/* 右键: 列表 / 本地库 / 下载页 */
['#results', '#tasteList'].forEach(sel => {
  const box = $(sel);
  if (!box) return;
  box.addEventListener('contextmenu', e => {
    const row = e.target.closest('.row.track');
    if (!row) return;
    const sid = row.dataset.k;
    const it = (S.results || []).find(x => x.sid === sid) || (S.taste || []).find(x => x.sid === sid) || PL.pool.get(sid);
    if (!it) return;
    e.preventDefault();
    openRowMenu(it, row);
  });
});
$('#libList').addEventListener('contextmenu', e => {
  const row = e.target.closest('.row.lib');
  if (!row) return;
  const it = (S.library || []).find(x => x.id === row.dataset.id);
  if (!it) return;
  e.preventDefault();
  openLibMenu(it, row);
});
const dlBox = $('#taskList');
if (dlBox) dlBox.addEventListener('contextmenu', e => {
  const row = e.target.closest('.row');
  if (!row) return;
  const t = (S.tasks || []).find(x => String(x.tid) === String(row.dataset.k));
  if (!t || !t.name) return;
  e.preventDefault();
  const song = { name: t.name, singer: t.singer || '', album: '', sourceLabel: t.sourceLabel || '', durationS: t.durationS || 0 };
  const on = isLiked(song);
  const r = row.getBoundingClientRect();
  openCtx(r.left + 40, r.top + r.height - 6, `
    <div class="til">${esc(song.name)}</div>
    <button data-a="like">${on ? '♡ 取消喜欢' : '♥ 喜欢'}</button>
    <div class="sub"><button data-a="noop">加入歌单 ▸</button><div class="submenu">${MENU_LOADING}</div></div>`, async m => {
    m.querySelector('.submenu').innerHTML = await menuPlaylistsHtml();
    bindMenuList(m, [song]);
    m.querySelector('[data-a=like]').onclick = () => { closeCtx(); toggleLike(song); };
  });
});

/* ---------------------------------------------------------------- 启动 */
/* 注意: 这里必须等整个脚本解析完再跑 ——
   applyLook() 会一路走到 applyBackground(), 而背景那几张 const (bgPic / bgLayer 之类)
   在文件后面才声明, 直接同步调用会踩到 TDZ: "Cannot access 'bgPic' before initialization",
   整个 init 就断在半路(律动循环、窗口尺寸上报全都不执行了)。 */
function bootInit() {
  setTimeout(() => { init().catch(err => console.error('启动失败', err)); }, 0);
}
async function init() {
  applyLook({});
  watchFrost();                       // 每块玻璃补一层磨砂颗粒(动态加的卡片也会被兜住)
  lgWatch();                          // 卡片重画了就重建液态玻璃镜片
  lgSyncSoon(120);                    // 首屏渲染完再挂镜片
  requestAnimationFrame(visLoop);
  window.addEventListener('resize', () => { fitCanvas(cvMain, ctxMain); if (S.fs) fitCanvas(cvFs, ctxFs); });
  $('#audio').volume = .85;
  restorePrefs();
  api('/api/about').then(a => { aboutCache = a; document.title = a.app; $('#ver').textContent = 'v' + a.version; }).catch(() => { });
  let fold = '0';
  try { fold = localStorage.getItem('dd.tasteOpen') || '0'; } catch (e) { }
  setTasteFold(fold === '1');
  await loadSources();
  await loadConfig();
  setStatus('就绪', 'ok');
  queueLoad();
  loadPlGrid();                       // 喜欢集合 + 歌单角标, 首屏就绪
  renderQueue();
  pollTasks(true);
  watchAssets();
  if (location.hash) restoreRoute(); else loadReco();
  updateLibCount();
  S.inited = true;
  if (!location.hash) $('#kw').focus();
}
bootInit();
/* 前端资源改动自检: 后端 asset_version 变了(改了 app.js/style.css/index.html)就自动刷新一次,
   省得每次都让用户手动 F5。播放中不打断: 先记下来, 等这次放完/暂停时再刷 */
let assetV = '';
let pendingReload = false;
async function watchAssets() {
  try {
    const r = await api('/api/assetver');
    assetV = r && r.v ? r.v : '';
  } catch (e) { return; }
  setInterval(async () => {
    if (!assetV) return;
    let now = '';
    try { now = (await api('/api/assetver') || {}).v || ''; } catch (e) { return; }
    if (now && now !== assetV) {
      assetV = now;
      const busy = S.cur && !audio.paused;
      if (busy) { pendingReload = true; setStatus('界面有更新，这首放完自动刷新', 'warn'); return; }
      location.reload();
    }
  }, 30000);
  // 放完/暂停时补一次
  audio.addEventListener('pause', () => { if (pendingReload) { pendingReload = false; location.reload(); } });
}

window.addEventListener('hashchange', () => restoreRoute());

/* ============================================================
   v1.3.0 —— 外观自定义 · 背景（含 Wallpaper Engine）· 窗口 · 更新与日志
   ============================================================ */
const LOOK_DEFAULT = {
  accent: 265, glass: 100, frost: 60, wave: true, motion: true,
  bg_kind: 'none', bg_image: '', bg_dim: 45, bg_blur: 0, bg_fit: 'cover',
  we_mode: 'current', we_pick: '',
  viz_on: true, viz_color: 'theme', viz_c1: '#ff5c8a', viz_c2: '#8b5cf6',
  viz_h: 16, viz_gain: 120, viz_alpha: 85,
};
const ACCENT_PRESETS = [265, 330, 200, 160, 45, 15, 0];
S.look = Object.assign({}, LOOK_DEFAULT);
let lookTimer = 0, weCache = null, updCache = null;

/* ---------------- 液态玻璃：交给上游库 liquidGL（MIT · github.com/naughtyduk/liquidGL · v3.0.0） ----------------
   以前那套是自己拿 backdrop-filter + 现画 SVG 位移图拼的，观感一般，已经删掉。
   现在把 .glass 交给 liquidGL：WebGPU → WebGL → CSS backdrop-filter 自动降级，
   真折射、斜面高光、砂面颗粒都由它算；背景里的 <video> 它自己会识别。
   库里的 refraction / bevelDepth / bevelWidth / frost / aberration / specular 每帧都从 lens.options 读，
   所以滑块直接改这些字段就能实时生效，不用重建镜片。 */
let lgMap = new Map();          // 元素 → 镜片, 一一对应。切页面时绝不拆(隐藏的镜片库自己会跳过)
let lgTimer = 0, lgLast = 0, lgOvlTimer = 0, lgSeq = 0, lgCreated = 0;
let lgRes = 1.25, lgResOverride = 0;
const LG_OVER_BLUR = 7;         // 两片玻璃重叠时, 上面那一片多糊这么多 px

/* 折射快照的分辨率是这套效果里最贵的一项: 动态壁纸每帧要把整屏重传一次纹理, 得降档;
   静态图和纯色背景可以用高分辨率。lgResOverride 给探针比较用。 */
function lgWantRes() {
  if (lgResOverride) return lgResOverride;
  // 注意: 这里的容器是 class="bg-pic"(不是 id #bgPic) —— 之前那个选择器一个都匹配不上,
  // 于是用着视频壁纸也按静态图给 1.5 倍快照, 每帧重传放大后的纹理, 白白四倍开销。
  const dyn = document.querySelector('.bg-pic video, .bg-pic canvas, .bg-pic iframe, .bg video, .bg canvas');
  return dyn ? 0.75 : 1.5;
}

/* 当前该有镜片的元素: 侧栏 + 播放条 + 当前视图里的玻璃/方块/歌单卡。
   这只决定"新建", 不决定"保留" —— 切走的视图镜片留着, 切回来零成本、不闪。 */
function lgTargets() {
  const view = '#view-' + (S.view || 'reco');
  // .sidebar 没有 id(是 <aside class="sidebar glass">), 之前写 '#sidebar.glass' 一个都没匹配上 ——
  // 侧边栏因此从来没进过镜片目标, 这就是"左边侧边栏没有玻璃效果"的真因。
  return [
    '.sidebar.glass', 'footer.player.glass',
    view + ' .glass:not(.hidden)',
    view + ' .topic', view + ' .pl-item', view + ' .pl-top',
  ].join(', ');
}
const LG_KEEP = '.glass, .topic, .pl-item, .pl-top';   // 还在这些里面就留着镜片

function lgSelFor(el) {                 // 一次只加一个元素, 得给它一个唯一选择器
  if (!el.dataset.lgid) el.dataset.lgid = String(++lgSeq);
  return '[data-lgid="' + el.dataset.lgid + '"]';
}
/* 模糊度: 一个刻度, 两个用法 ——
   ① lgFrostPx(): CSS px(0..40), 和「壁纸模糊」那张滑块同量程同量纲(CSS 的 blur(Npx) 里 N 就是
      高斯标准差)。给 .row/.we-item 这些不是镜片的小块用, 也报给快照层。
   ② lgBlurPx(): 同样的 px 换算成镜片着色器要的纹素半径。σ = sqrt((w²-1)/4)(三次 box ≈ 高斯),
      镜片那圈 exp(-2.5ρ²) 的等效半径/标准差 ≈ 2.236, 半径 = u_frost*4 个纹素, 所以要
      u_frost = px * 2.236 * 倍率 / 4。于是两个滑块同样的数字 ≈ 同样的模糊尺度。 */
const LG_FROST_SIGMA = 2.236;
function lgFrostPx() {
  const fr = Math.max(0, Math.min(100, (S.look || {}).frost == null ? 60 : +S.look.frost)) / 100;
  return Math.pow(fr, 1.3) * 40;                         // 与 --bg-blur 同量程: 0..40px
}
function lgBlurPx() {
  const scale = (lgRes || 1) * (window.devicePixelRatio || 1);
  return lgFrostPx() * LG_FROST_SIGMA * scale / 4;
}
function lgGlassStrength() {
  return Math.max(0, Math.min(100, +((S.look || {}).glass) || 0)) / 100;
}
function lgOptsFor(el) {
  const g = lgGlassStrength();
  // 侧栏和播放条底下常年是壁纸边缘(常常很暗), 给一层更实的白纱, 不然"看着像没玻璃"
  const edge = el.classList.contains('sidebar') || el.tagName === 'FOOTER';
  return {
    target: lgSelFor(el), snapshot: 'body', engine: 'auto', resolution: lgRes,
    refraction: 0.004 + g * 0.016,       // 玻璃强度 → 把背景掰弯的力度(压低了, 见下面 frost 的说明)
    bevelDepth: 0.030 + g * 0.090,       // 斜面深度
    bevelWidth: 0.120 + g * 0.100,       // 斜面宽度
    // [本地补丁] 镜片自己出糊, 糊的是"库内那张已经糊好的常驻纹理"(app.js lgSync 里 setSnapshotBlur)。
    // 原来 frost:0 + CSS backdrop-filter 那套: CSS 的采样是每次重新挂载就丢、异步补的 ——
    // 切视图/回主页时卡片后面会先清晰、过一下子才糊(用户报的"一秒左右")。换成镜片采样常驻纹理,
    // 纹理开机糊一次、只有换壁纸才重糊, 切视图时不动 ⇒ 第一帧就是最终观感。
    // 折射压到 0.004~0.02: 糊过的纹理再被折射放大, 会扭成一条条彩带(库里记过这个坑), 轻一点就看不出来。
    frost: 0,                            // 镜片不再自己糊: 糊由"库内那张按滑块值糊好的常驻纹理"出(见 lgSync)
    // 一点点色散, 更像真玻璃。注意 offset 是屏幕 UV 比例(玻璃拉满时边缘约 5% 屏宽),
    // 所以系数要按 px 量级给: 0.05~0.11 会让每个通道错开 4~8px, 边缘糊成一条条彩虹。
    aberration: 0.010 + g * 0.022,
    specular: true,                      // 边缘镜面高光
    shadow: false,                       // 镜片多, 投影留给 CSS(库的投影层很吃性能)
    tilt: false, reveal: 'fade',      // 交叉淡入: 卡片自带 CSS 玻璃一直亮着, 镜片画布渐显盖上去
    tint: edge ? 'rgba(255,255,255,0.12)' : 'rgba(255,255,255,0.05)',
  };
}
/* 滑块动了: 直接改镜片字段。库每帧都从 lens.options 读一次 → 下一帧就变, 不用重建 */
/* [本地补丁] 玻璃定稿了才让窗口露面 -------------------------------------------
   窗口是先在屏幕外起的(app.py: open_window / reveal_app_window), 由页面喊一声
   POST /api/boot-ok 才挪进来。原来一建好镜片就喊 —— 那会儿壁纸还是 index.html 首帧垫的
   那张, 液态镜片也才刚建立, 人被看见之后还会再看到玻璃"变一次"(用户的话: 界面出来了,
   但玻璃过一会儿才糊/才变好看)。所以改成三件事都齐了才喊:
     ① 镜片建好(body 有 liquid-on)  ② 首帧垫片 bgSeed 已撤  ③ 之后 450ms 背景没再换过
   再多等两帧。最多重试到 3.2 秒, 到点就认输直接喊(服务端 open_window 里还有 4.5 秒兜底)。 */
const ddBootT0 = (window.performance && performance.now) ? performance.now() : Date.now();
let ddGlassAt = 0;
function ddGlassSettled() {
  ddGlassAt = (window.performance && performance.now) ? performance.now() : Date.now();
}
function ddNow() { return (window.performance && performance.now) ? performance.now() : Date.now(); }
function ddTryBootOk() {
  if (window.__ddBootOk) return;
  const lensOn = document.body.classList.contains('liquid-on');
  const seeded = !!document.getElementById('bgSeed');
  const settled = ddGlassAt > 0 && (ddNow() - ddGlassAt >= 450);
  if (!(lensOn && !seeded && settled) && (ddNow() - ddBootT0) < 3200) {
    setTimeout(ddTryBootOk, 120);
    return;
  }
  window.__ddBootOk = 1;
  requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => {
    try { fetch('/api/boot-ok', { method: 'POST' }).catch(() => { }); } catch (e) { }
    // 露面之后再把动画时长归零摘掉, 之后滑块/切页的过渡照旧(见 index.html 里的 dd-boot)
    setTimeout(() => { try { document.documentElement.classList.remove('dd-boot'); } catch (e) { } }, 1200);
  }, 140)));
}


function lgLive(skipBlur) {
  const g = lgGlassStrength(), blur = lgBlurPx();
  for (const lens of lgMap.values()) {
    const o = lens && lens.options; if (!o) continue;
    o.refraction = 0.004 + g * 0.046;
    o.bevelDepth = 0.030 + g * 0.120;
    o.bevelWidth = 0.120 + g * 0.100;
    o.aberration = 0.010 + g * 0.022;
    o.specular = true;
    if (!skipBlur) o.frost = 0;          // 糊在那张常驻纹理上(见 lgSync 里的 setSnapshotBlur)
  }
}
/* 谁压着谁: 先比生效的 z-index, 一样就比文档顺序(后面的盖前面的) */
function lgZ(el) {
  let n = el, z = 0;
  while (n && n !== document.body) {
    const cs = getComputedStyle(n);
    if (cs.zIndex !== 'auto' && /^(absolute|relative|fixed|sticky)$/.test(cs.position)) {
      z = parseInt(cs.zIndex, 10) || 0; break;
    }
    n = n.parentElement;
  }
  return z;
}
/* 两片玻璃叠在一起时, 上面那一片自动再加一档模糊 —— 不然两层内容糊在一起, 后面那层老透上来 */
function lgOverlap() {
  const items = [...lgMap.keys()].filter(el => el.isConnected);
  if (items.length < 2) return;
  const boxes = items.map(el => el.getBoundingClientRect());
  let blurred = 0;
  for (let i = 0; i < items.length; i++) {
    const a = items[i], ra = boxes[i];
    const o = lgMap.get(a) && lgMap.get(a).options;
    if (!o || ra.width < 1 || ra.height < 1) continue;
    let onTop = false;
    for (let j = 0; j < items.length && !onTop; j++) {
      if (i === j) continue;
      const rb = boxes[j];
      if (rb.width < 1 || rb.height < 1) continue;
      if (ra.left >= rb.right - 2 || ra.right <= rb.left + 2 ||
          ra.top >= rb.bottom - 2 || ra.bottom <= rb.top + 2) continue;   // 没叠上
      const za = lgZ(a), zb = lgZ(items[j]);
      onTop = za !== zb ? za > zb : !!(items[j].compareDocumentPosition(a) & 4);  // 4 = FOLLOWING
    }
    // 模糊统一由 CSS backdrop-filter 出(见 style.css 里 body.liquid-on .glass/.topic),
    // 镜片只负责折射 —— 所以这里恒为 0。
    // 以前是"压在上面那一片再加一小档"(base 或 base+6), 和 CSS 那层各糊各的: 每次重叠关系
    // 变化(切页面/开抽屉/滚动/进歌单)磨砂度就在 0 和 base 之间跳一次 —— 两种纹理的突变。
    o.frost = 0;
    if (onTop) blurred++;
  }
  lgOverlapCount = blurred;
}
let lgOverlapCount = 0;
let lgFirstCapDone = false;   // 启动补抓只做一次(切页面不算)
/* [本地补丁] 侧栏那条选中底: 量出当前按钮的位置用 transform 滑过去(末段带一点回弹 = 非线性)。
   原来每个按钮自己带背景, 切换是一帧跳完, 完全没有"滑过去"的过程。 */
function lgNavPill(instant) {
  const pill = document.getElementById('navPill');
  const nav = pill && pill.parentElement;
  if (!pill || !nav) return;
  const act = nav.querySelector('.nav-item.active');
  if (!act) { pill.classList.remove('on'); return; }
  if (instant) pill.style.transition = 'none';
  pill.style.transform = 'translateY(' + act.offsetTop + 'px)';
  pill.style.height = act.offsetHeight + 'px';
  pill.classList.add('on');
  if (instant) { void pill.offsetHeight; pill.style.transition = ''; }
}
/* [本地补丁] 进视图时让列表整列错峰入场: 行是在隐藏的视图里建好的, 动画早就放完了,
   所以切进来要重放一次(否则"播放列表完全没有动画")。 */
function lgRowsIn(view) {
  // 只接管行列表; 卡片(#plGrid)有自己的入场动画, 不抢
  const map = { plone: ['#plSongs'], reco: ['#tasteList'], search: ['#results'], library: ['#libList'], q: ['#qList'] };
  (map[view] || []).forEach(sel => {
    const box = document.querySelector(sel);
    if (!box) return;
    [...box.children].forEach((el, i) => el.style.setProperty('--i', Math.min(i, 16)));
    box.classList.remove('rows-in'); void box.offsetWidth; box.classList.add('rows-in');
    clearTimeout(box._rowsInT);
    box._rowsInT = setTimeout(() => box.classList.remove('rows-in'), 1200);
  });
}
window.addEventListener('resize', () => lgNavPill(true));

function lgOverlapSoon(ms) {
  clearTimeout(lgOvlTimer);
  lgOvlTimer = setTimeout(lgOverlap, ms == null ? 150 : ms);
}
/* 同步镜片: 只加新的、只拆真没了的, 别的原地不动 —— 所以切页面是瞬时的, 看不到重载 */
function lgSync() {
  if (typeof window.liquidGL !== 'function') return false;
  lgRes = lgWantRes();
  const want = new Set(document.querySelectorAll(lgTargets()));
  for (const el of [...lgMap.keys()]) {
    const keep = el.isConnected && el.matches(LG_KEEP);
    if (!want.has(el) && !keep) { try { lgMap.get(el).destroy(); } catch (e) { } lgMap.delete(el); }
  }
  // 模糊由 CSS backdrop-filter 出(见 style.css 里 body.liquid-on .glass 那条),
  // 快照层不再糊 —— 镜片只负责折射。原来那套"糊在快照层"已停用。
  // 库的首次抓取发生在布局稳定之前, 常常抓到一张尺寸不对的小图(实测 580x240, 正常应 1092x651 ——
  // 小图上按 CSS px 糊会显得过糊)。所以启动时补抓一次; 这时候画布/元素都不动, 观感上什么也看不见。
  if (!lgFirstCapDone) {
    lgFirstCapDone = true;
    setTimeout(() => { try { if (window.liquidGL && window.liquidGL.recapture) window.liquidGL.recapture(); } catch (e) { } }, 900);
  }
  for (const el of want) lgAdd(el);
  document.body.classList.toggle('liquid-on', lgMap.size > 0);
  lgLive(); lgOverlap();
  lgSnapshotBlur();       // [本地补丁] 镜片的糊来自这张常驻纹理, 数值没变就是空转(切视图时不动它)
  // [本地补丁] 镜片建好了, 但还要等玻璃定稿(见 ddTryBootOk)才让窗口从屏幕外挪回来
  ddTryBootOk();
  return lgMap.size > 0;
}
function lgAdd(el) {
  if (lgMap.has(el)) return;
  try {
    const r = window.liquidGL(lgOptsFor(el));
    const lens = Array.isArray(r) ? r[0] : r;
    if (lens && lens.options) {
      el.classList.add('lensed');          // [本地补丁] 只有真挂上镜片的块才关掉内部二次糊
      lgMap.set(el, lens); lgCreated++;
      lens.options.frost = 0;            // 糊在那张常驻纹理上, 镜片只折射(见 lgSync 里的 setSnapshotBlur)
      setTimeout(lgHealReveal, 500);     // 露出动画可能卡住(见 lgHealReveal), 建完兜一次
    }
  } catch (err) { console.warn('liquidGL 挂镜片失败, 退回 CSS 磨砂', err); }
}
/* 背景换档(动态↔静态)会改快照分辨率, 那是建渲染器时定死的, 只有这种时候才真的重建 */
function lgEnsureRes() {
  const want = lgWantRes();
  if (want === lgRes) return false;
  const old = lgMap.size;
  for (const lens of lgMap.values()) { try { lens.destroy(); } catch (e) { } }
  lgMap.clear(); lgRes = want;
  if (old) lgSync();
  return true;
}
/* 换了背景(壁纸/图片/视频)之后必须重抓快照: 库把整页抓成一张纹理给镜片采样,
   不重抓的话卡片里还是上一个背景(而且新壁纸常常是异步加载, 抓早了也白抓, 所以抓两次)。 */
let lgCapTimers = [];
function lgBgSig() {
  try {
    const el = document.querySelector('.bg-pic, .bg img, .bg video, #bgLayer, .bg');
    if (!el) return '';
    const cs = getComputedStyle(el);
    return (cs.backgroundImage || '') + '|' + (el.currentSrc || el.src || '') + '|' + cs.backgroundSize;
  } catch (e) { return ''; }
}
/* [本地补丁] 当前壁纸是不是"动的"(视频 / 网页 / 动态)。
   动的壁纸不能走"常驻纹理"那条路: 库对视频会把每一帧都 CPU 糊一遍, 糊过的那帧是卡住的旧帧,
   透过卡片看就是错位/失真, 而且每帧糊一遍也撑不住。所以动的壁纸回退到 CSS backdrop-filter
   (它逐帧跟着视频走, 本来就不失真)。 */
function lgWallLive() {
  try {
    // ① 首选程序解析壁纸时钉下的那个类(applyBackground 里挂) —— 它是事实, 不会飘
    if (document.body.classList.contains('wall-live')) return true;
    // ② 其次看库自己: 它扫到视频/动态节点, 就一定会每帧糊快照 —— 必须跟它保持一致
    try {
      const d = (window.liquidGL && window.liquidGL.__blurDebug) ? window.liquidGL.__blurDebug() : null;
      if (d && ((+d.videoNodes || 0) > 0 || (+d.dynamicNodes || 0) > 0)) return true;
    } catch (e) { }
    // ③ 兜底: 现场查(启动早期元素还没建起来时只有这条能用)
    const L = S.look || {};
    if (L.bg_kind === 'image' && isVideoExt(L.bg_image || '')) return true;
    const el = document.querySelector('.bg-pic');
    if (!el) return false;
    if (isVideoExt(el.getAttribute('data-src') || '')) return true;
    return !!el.querySelector('video, iframe, .bg-web, [data-live="1"]');
  } catch (e) { return false; }
}
/* [本地补丁] 把"糊"这件事交给库内那张快照纹理(镜片的 frost 采样它, 见 lgOptsFor)。
   只在数值真的变了的时候调一次: 它内部会重抓整页 + 重糊一遍(CPU 糊, 慢机器上接近一秒) ——
   那是开机和换壁纸该干的活, 绝不能切视图时干。数值没变就什么都不做(切视图时这一步是空转)。
   动的壁纸(视频/网页)一律用 0 关掉, 并把 CSS 那条路让回来: 见 lgWallLive() 上面的说明。 */
let lgSnapBlurDone = '';
function lgSnapshotBlur() {
  try {
    const L = window.liquidGL;
    if (!L) return;
    const live = lgWallLive();
    const px = live ? 0 : Math.round(lgFrostPx() * 10) / 10;   // 滑块那个 CSS px(库内部自己乘 scaleFactor)
    const key = (live ? 'live' : 'still') + ':' + px;
    if (key === lgSnapBlurDone) return;
    lgSnapBlurDone = key;
    // 静态壁纸: 挂了镜片的块关掉 CSS 糊(糊来自常驻纹理, 切视图零延迟)
    // 动的壁纸: 必须留着 CSS 糊 —— 它逐帧跟着视频走, 换来的代价是切视图时那点延迟, 但不会失真
    document.body.classList.toggle('snap-frost', !live && px > 0.2);
    if (L.setSnapshotBlur) L.setSnapshotBlur(px);
    if (L.setSnapshotBlurEnabled) L.setSnapshotBlurEnabled(px > 0.2);
  } catch (e) { }
}
function lgRecaptureSoon(delays) {
  lgCapTimers.forEach(clearTimeout); lgCapTimers = [];
  let sig = '';
  (delays || [260, 1100]).forEach(ms => lgCapTimers.push(setTimeout(() => {
    // 第二次只在背景真的又变了的时候才抓: 固定抓两次会让卡片里闪两下("玻璃重新加载")
    const now = lgBgSig();
    if (ms > 300 && now === sig) return;
    sig = now;
    try {
      lgHealReveal();
      if (window.liquidGL && window.liquidGL.rescanVideos) window.liquidGL.rescanVideos();
      if (window.liquidGL && window.liquidGL.recapture) window.liquidGL.recapture();
    } catch (e) { }
  }, ms)));
}
/* [本地补丁] 露出动画的自愈。库把镜片元素和画布都设成 opacity 0, 靠 _reveal() 的
   requestAnimationFrame 动画拉起来 —— 窗口一旦被遮挡/最小化, 浏览器把 RAF 停掉, 动画就卡在
   半路, 而 renderer._revealAnimating 永远停在 true, 之后所有 _reveal() 直接 return。
   后果: 回到前台时玻璃整块不显示, 卡片还停在 opacity 0(整张卡看不见)。
   所以窗口重新可见/获得焦点时、以及每次换背景后都兜一次: 先重放, 700ms 后仍没到位就直接赋。 */
function lgHealReveal() {
  try {
    const L = window.liquidGL;
    if (!L || !L.healReveal) return;
    L.healReveal(false);
    setTimeout(() => { try { L.healReveal(true); } catch (e) { } }, 700);
  } catch (e) { }
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) lgHealReveal(); });
window.addEventListener('focus', lgHealReveal);
function lgSyncSoon(ms, immediate) {
  // [本地补丁] 默认**当场**先同步一次, 再安排延迟那次。
  // 原来只安排 ms 毫秒后再同步 —— 这段时间里新画出来的卡片是"平玻璃"(只有 CSS 磨砂、没有
  // 镜片折射), 切视图 / 第二次回主页时看着就是"过一下子才变好看"。现在就同步, 新内容的
  // 第一帧就已经挂好镜片; 延迟那次保留, 兜住异步到货的内容。
  // 传 immediate=false 则只安排不立即(给"冷却期内补挂"用)。
  if (immediate !== false) {
    try { lgEnsureRes(); lgSync(); lgLast = Date.now(); } catch (e) { }
  }
  clearTimeout(lgTimer);
  lgTimer = setTimeout(() => { lgLast = Date.now(); lgEnsureRes(); lgSync(); }, ms == null ? 60 : ms);
}
function lgStop() {                      // 只在彻底关掉时用
  for (const lens of lgMap.values()) { try { lens.destroy(); } catch (e) { } }
  lgMap.clear(); lgOverlapCount = 0;
  document.body.classList.remove('liquid-on');
}
/* 自测探针用: 报"库里那些镜片现在真实持有的参数"(不是我以为的) */
window.__lgDebug = () => {
  const lens = [...lgMap.values()].find(l => l && l.options);
  if (!lens) return null;
  const o = lens.options;
  const sel = lgTargets();
  return [o.refraction, o.bevelDepth, o.frost, lgMap.size,
          document.querySelectorAll('.glass').length, document.querySelectorAll(sel).length, S.view, lgRes,
          lgCreated, lgOverlapCount, lgFrostPx()];
};
/* 探针专用: 换分辨率重建, 用来量帧率 */
window.__lgRes = r => { lgResOverride = r || 0; lgEnsureRes(); lgSync(); };
/* 探针专用: 某块玻璃现在真实持有的模糊值 / 基准值 / 当前有几块因重叠被加糊 */
window.__lgFrost = sel => {
  const el = document.querySelector(sel);
  const lens = el && lgMap.get(el);
  if (!lens || !lens.options) return null;
  return [lens.options.frost, lgFrostPx(), lgOverlapCount, lens.options.tint];
};
function lgWatch() {
  if (typeof MutationObserver !== 'function') return;
  const mo = new MutationObserver(muts => {
    // 库自己往里插 canvas(镜片本体), 这种变动不算内容变动, 不然会无限同步
    const onlyCanvas = muts.every(m => [...m.addedNodes, ...m.removedNodes].every(n => n.nodeName === 'CANVAS'));
    if (onlyCanvas) return;
    // [本地补丁] 原来这里 `if (Date.now() - lgLast < 400) return;` 会把这次同步**丢掉** ——
    // 快速切视图(内容在上一次同步后 400ms 内到货)时新卡片就一直保持"平玻璃", 得等下一次交互
    // 才补上, 这正是"切回来还是过一下子才有模糊"。现在不丢: 当场同步一次(见 lgSyncSoon),
    // 只把兜底那次往后排一点, 别和刚才那下打架。
    const since = Date.now() - lgLast;
    lgSyncSoon(since < 200 ? 200 : 60);
  });
  for (const sel of ['.main', '.sidebar', 'footer.player']) {
    const el = document.querySelector(sel);
    if (el) mo.observe(el, { childList: true, subtree: true });
  }
  // 滚动时压着的玻璃会换人(比如内容滑到播放条底下), 顺手把重叠那一档刷新
  const onScroll = () => lgOverlapSoon(120);
  window.addEventListener('scroll', onScroll, { passive: true });
  const main = document.querySelector('.main');
  if (main) main.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', () => lgOverlapSoon(200), { passive: true });
}

/* 网页壁纸: 整目录搬进来, 相对路径才对得上 */
function b64url(s) {
  return btoa(unescape(encodeURIComponent(s))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function wewebUrl(dir, rel) { return '/weweb/' + b64url(dir || '') + '/' + (rel || 'index.html'); }

/* 背景层插在律动背景后面 (index.html 里没写死, 免得没背景时留个空壳) */
const bgPic = document.createElement('div');
bgPic.className = 'bg-pic';
bgPic.id = 'bgPic';
const bgAnchor = document.querySelector('.bg');
if (bgAnchor) bgAnchor.after(bgPic); else document.body.prepend(bgPic);

function accentVars(h) {
  h = ((+h % 360) + 360) % 360;
  return {
    '--hue': h,                                   // 默认背景那几团光也跟着走
    '--accent': `hsl(${h} 72% 62%)`,
    '--accent2': `hsl(${(h + 62) % 360} 78% 60%)`,
    '--accent3': `hsl(${(h + 290) % 360} 76% 62%)`,
  };
}
function mediaUrl(p) { return '/api/media?path=' + encodeURIComponent(p || ''); }
function isVideoExt(p) { return /\.(mp4|webm|mov|m4v|mkv)$/i.test(p || ''); }

/* 律动条颜色: 跟主题色 / 跟壁纸取色 / 自己调 */
function vizColors() {
  const l = S.look || {};
  if (l.viz_color === 'custom') return [l.viz_c1 || '#ff5c8a', l.viz_c2 || '#8b5cf6'];
  if (l.viz_color === 'wall') {
    const w = (weCache && (pickWallpaper() || weCache.current)) || null;
    const t = w && Array.isArray(w.theme) ? w.theme : null;
    if (t) {
      const h = rgbHue(t);
      if (h != null) return [`hsl(${h} 88% 66%)`, `hsl(${(h + 48) % 360} 82% 62%)`];
    }
  }
  const st = getComputedStyle(document.documentElement);
  return [st.getPropertyValue('--accent2').trim() || '#ff5c8a',
          st.getPropertyValue('--accent').trim() || '#8b5cf6'];
}

function applyLook(patch) {
  if (!S.look) S.look = {};
  Object.assign(S.look, patch || {});
  const l = S.look, st = document.documentElement.style;
  for (const [k, v] of Object.entries(accentVars(l.accent))) st.setProperty(k, v);
  const g = Math.max(0, Math.min(100, +l.glass || 0)) / 100;
  st.setProperty('--glass-alpha', (0.03 + g * 0.11).toFixed(3));
  // 模糊度: 就是高斯模糊, 越糊 → 虚化越重(颗粒感已经取消, 不再叠砂面噪点了)
  // 走 gamma 曲线: 低档变化细腻(0→30 只有 1→7px), 高档照样狠(100 → 33px)
  const fr = Math.max(0, Math.min(100, l.frost == null ? 60 : +l.frost)) / 100;
  const frB = Math.pow(fr, 1.3);
  // [本地补丁] 和「壁纸模糊」同一个刻度: 同一个 0..40px。设置页那些不是镜片的小条
  // (.row/.we-item) 也吃这个变量, 于是卡片内外、镜片内外全是一个量纲。
  st.setProperty('--glass-blur', lgFrostPx().toFixed(1) + 'px');
  // 模糊由 CSS backdrop-filter 出(style.css: body.liquid-on .glass/.topic), 改完这个变量,
  // 浏览器下一帧就按新刻度重糊 —— 不需要再重抓什么快照。
  st.setProperty('--frost-sat', '105%');        // 按要求: 模糊不再改饱和(钉在模糊=0 的取值)
  st.setProperty('--frost-grain', '0');         // 颗粒层关闭(以前是 fr*0.30 的砂面噪点)
  st.setProperty('--frost-veil', '0.008');      // 按要求: 模糊不再改亮度(罩色不加厚)
  st.setProperty('--frost-glow', '0.98');       // 按要求: 模糊不再改高光(斜面高光不随模糊变淡)
  if ($('#frostVal')) $('#frostVal').textContent = Math.round(fr * 100);
  // 存一份给下次的首帧用(见 index.html 里那段内联脚本): 外观要等 /api/config 回来才能算,
  // 那之前浏览器只能用 CSS 里的默认值 —— 打开时就会看见模糊"慢半拍"才变成自己的档位。
  try {
    const keep = ['--accent', '--accent2', '--glass-alpha', '--glass-blur',
      '--frost-sat', '--frost-veil', '--frost-glow', '--frost-grain'];
    const vars = {};
    for (const k of keep) { const v = st.getPropertyValue(k).trim(); if (v) vars[k] = v; }
    localStorage.setItem('dd-look-vars', JSON.stringify(vars));
  } catch (e) { }
  lgLive();                                    // 玻璃强度/模糊度直接写给镜片(下一帧生效, 不重建)
  lgOverlapSoon(60);                           // 模糊基数变了, 重叠那一档跟着重算
  lgSnapshotBlur();                            // [本地补丁] 模糊量变了: 重糊那张常驻纹理(切视图时不会走到这)
  if (patch && ('bg_kind' in patch || 'bg_image' in patch || 'we_pick' in patch || 'we_mode' in patch || 'bg_fit' in patch)) {
    lgSyncSoon(60);
    lgRecaptureSoon();                        // 镜片里的背景也得跟着换, 不然还停在上一个壁纸
  }
  document.body.classList.toggle('no-wave', !l.wave);
  document.body.classList.toggle('no-motion', !l.motion);
  document.body.classList.toggle('no-viz', !l.viz_on);
  st.setProperty('--viz-h', Math.max(4, Math.min(44, +l.viz_h || 16)) + 'px');
  st.setProperty('--viz-alpha', (Math.max(15, Math.min(100, +l.viz_alpha || 85)) / 100).toFixed(2));
  const [vc1, vc2] = vizColors();
  st.setProperty('--viz-c1', vc1);
  st.setProperty('--viz-c2', vc2);
  if ($('#setAccent')) $('#setAccent').value = l.accent;
  if ($('#setGlass')) $('#setGlass').value = l.glass;
  if ($('#setFrost')) $('#setFrost').value = (l.frost == null ? 60 : l.frost);
  if ($('#setWave')) $('#setWave').checked = !!l.wave;
  if ($('#setMotion')) $('#setMotion').checked = !!l.motion;
  if ($('#setViz')) $('#setViz').checked = !!l.viz_on;
  if ($('#setVizColor')) $('#setVizColor').value = l.viz_color || 'theme';
  if ($('#setVizC1')) $('#setVizC1').value = l.viz_c1 || '#ff5c8a';
  if ($('#setVizC2')) $('#setVizC2').value = l.viz_c2 || '#8b5cf6';
  if ($('#setVizH')) $('#setVizH').value = l.viz_h;
  if ($('#setVizGain')) $('#setVizGain').value = l.viz_gain;
  if ($('#setVizAlpha')) $('#setVizAlpha').value = l.viz_alpha;
  if ($('#setBgDim')) $('#setBgDim').value = l.bg_dim;
  if ($('#setBgBlur')) $('#setBgBlur').value = l.bg_blur;
  if ($('#setBgFit')) $('#setBgFit').value = l.bg_fit;
  if ($('#setBgPath')) $('#setBgPath').value = l.bg_image || '';
  document.querySelectorAll('input[name=bgkind]').forEach(r => { r.checked = r.value === l.bg_kind; });
  document.querySelectorAll('#accentSwatches .swatch').forEach(s => s.classList.toggle('on', +s.dataset.h === ((+l.accent % 360) + 360) % 360));
  paintBgRows();
  applyBackground();
  try { localStorage.setItem('musicdl-look', JSON.stringify(l)); } catch (e) { }
  clearTimeout(lookTimer);
  lookTimer = setTimeout(() => { post('/api/config', { appearance: S.look }).catch(() => { }); }, 450);
}
function applyAppearance(a) {
  S.look = Object.assign({}, LOOK_DEFAULT, S.look || {}, a || {});
  applyLook({});
}

/* ---------------- 背景 ---------------- */
function pickWallpaper() {
  if (!weCache) return null;
  const all = [weCache.current, ...(weCache.items || [])].filter(Boolean);
  if (S.look.we_mode === 'pick' && S.look.we_pick) {
    return all.find(x => x.path === S.look.we_pick)
      || { path: S.look.we_pick, kind: isVideoExt(S.look.we_pick) ? 'video' : 'image', title: '', how: '手动选的' };
  }
  if (S.look.we_mode === 'recent' && (weCache.items || []).length) return weCache.items[0];
  return weCache.current || all[0] || null;
}
/* [本地补丁] 背景刚上屏时玻璃可能先合成一帧"没糊上"的(backdrop-filter 用的背景还没就绪),
   要等下一次重绘才正常 —— 用户看到的就是"打开后过一下子模糊才生效"。背景到位时把模糊量
   轻轻拨动一下再拨回去, 逼浏览器按新背景重糊一次(0.3px, 肉眼看不出来)。 */
function lgBackdropKick() {
  const st = document.documentElement.style;
  const cur = st.getPropertyValue('--glass-blur').trim();
  if (!cur) return;
  const n = parseFloat(cur);
  if (!isFinite(n)) return;
  st.setProperty('--glass-blur', (n + 0.3).toFixed(1) + 'px');
  requestAnimationFrame(() => requestAnimationFrame(() => {
    st.setProperty('--glass-blur', cur);
    if (typeof lgLive === 'function') lgLive();
  }));
}
function applyBackground(cached) {
  ddGlassSettled();          // [本地补丁] 背景又换了一次, 定稿计时重来(见 ddTryBootOk)
  const l = S.look;
  const dim = Math.max(0, Math.min(90, +l.bg_dim || 0));
  const blur = Math.max(0, Math.min(40, +l.bg_blur || 0));
  document.documentElement.style.setProperty('--bg-dim', (dim / 100).toFixed(2));
  document.documentElement.style.setProperty('--bg-blur', blur + 'px');
  document.body.classList.toggle('bg-blur', blur > 0);
  bgPic.className = 'bg-pic fit-' + (['cover', 'contain', 'tile'].includes(l.bg_fit) ? l.bg_fit : 'cover');
  let src = '', video = false, key = '', webDir = '', live = true, how = '', stillSrc = '';
  if (cached && cached.key) {
    // 开机先用上次那张把画面撑起来(见 initLook): 那一刻 /api/wallpaper 还没回来,
    // 背景画不上玻璃后面就是空的 —— 看着就像"模糊要过一下子才生效"。
    key = cached.key; src = cached.src || ''; video = !!cached.video;
    webDir = cached.webDir || ''; live = cached.live !== false;
    how = cached.how || ''; stillSrc = cached.stillSrc || '';
  } else if (l.bg_kind === 'image' && l.bg_image) { key = l.bg_image; video = isVideoExt(key); src = mediaUrl(key); how = '自己的文件'; }
  else if (l.bg_kind === 'wallpaper') {
    const w = pickWallpaper();
    if (w) {
      key = w.path;
      how = w.how || '';
      live = w.live !== false;
      video = w.kind === 'video';
      if (w.kind === 'web') { webDir = w.dir || ''; if (w.still) stillSrc = mediaUrl(w.still); }
      else { src = mediaUrl(key); if (w.still) stillSrc = mediaUrl(w.still); }   // 视频壁纸也垫预览图
    }
  }
  document.body.classList.toggle('has-bg', !!key);
  const seedEl = document.getElementById('bgSeed');   // 首帧垫的那张(见 index.html 内联脚本)
  if (seedEl) seedEl.remove();
  // 这次真正画的是哪张, 存一份给下次开机用。守卫提前返回时也要更新, 免得留下过期描述
  // (比如视频壁纸刚补上 still 的那一版)。
  try {
    if (key) localStorage.setItem('dd-bg-last', JSON.stringify({ key, src, video, webDir, live, how, stillSrc, fit: l.bg_fit }));
  } catch (e) { }
  if (bgPic.dataset.key === key) return;      // 同一个文件别反复重建 (视频会从头开始)
  bgPic.dataset.key = key;
  bgPic.innerHTML = '';
  bgPic.classList.remove('drift');
  if (!key) return;
  if (webDir) {
    // [本地补丁] 先垫一张静帧: 液态玻璃的快照抓不到 iframe 的像素, 没有它玻璃里是空的
    // (和图片壁纸一比就看得出"模糊不一样")。iframe 盖在上面, 肉眼还是看得到会动的网页。
    if (stillSrc) {
      const st = document.createElement('img');
      st.className = 'bg-still'; st.alt = ''; st.src = stillSrc;
      bgPic.appendChild(st);
    }
    // 网页壁纸: 整页搬进来 —— 它自己会动
    const fr = document.createElement('iframe');
    fr.src = wewebUrl(webDir);
    fr.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-pointer-lock');
    fr.allow = 'autoplay; fullscreen';
    fr.addEventListener('load', () => lgBackdropKick(), { once: true });
    bgPic.appendChild(fr);
  } else if (video) {
    // [本地补丁] 视频解码出第一帧之前元素是空的, 玻璃后面就没东西 —— 同目录的预览图
    // 先垫在下面并当 poster, 背景从第一帧起就有画面(否则看着像"模糊过一下子才生效")。
    if (stillSrc) {
      const st = document.createElement('img');
      st.className = 'bg-still'; st.alt = ''; st.src = stillSrc;
      bgPic.appendChild(st);
    }
    const v = document.createElement('video');
  // [本地补丁] 视频壁纸是挂上之后才创建的, 库只在初始化扫过 <video>; 开播后重扫一次,
  // 库才会每帧把视频帧合成进快照 —— 卡片里的画面才会跟着动。
  v.addEventListener('playing', () => { lgSnapshotBlur(); lgRecaptureSoon(); });
  v.addEventListener('loadeddata', () => { lgSnapshotBlur(); lgRecaptureSoon(); });
    v.src = src; v.muted = true; v.loop = true; v.autoplay = true; v.playsInline = true;
    if (stillSrc) v.poster = stillSrc;
    v.addEventListener('loadeddata', () => lgBackdropKick(), { once: true });
    bgPic.appendChild(v);
    const pr = v.play();
    if (pr && pr.catch) pr.catch(() => { });
  } else {
    const im = document.createElement('img');
    im.alt = '';
    im.onerror = () => toast('背景读不出来：' + key);
    im.addEventListener('load', () => lgBackdropKick(), { once: true });
    im.src = src;
    bgPic.appendChild(im);
    // 静态预览图(纯场景壁纸)不会动, 给它一点缓慢推移, 免得看着像张死图
    bgPic.classList.toggle('drift', !live);
  }
  // [本地补丁] 把"这片壁纸是动的还是静的"钉在 body 上, 别现场查 DOM。
  // 为什么: 视频元素是挂上之后才创建的, 库自己的扫描也只在初始化跑一次 —— 现场查会飘
  // (实测同一个视频壁纸, 一次判成 videoNodes:1, 一次判成 0, 于是糊的来源在两条路之间乱跳,
  //  跳到"静态"那条就会对视频逐帧 CPU 糊 = 失真)。这里 video/webDir/live 是解析出来的事实。
  const wallLive = !!(video || webDir || live);
  document.body.classList.toggle('wall-live', wallLive);
  lgSnapshotBlur();                 // 动的: 关掉快照糊 + 让 .lensed 用回 CSS 糊(见 lgWallLive 上面)
  const tag = $('#weState');
  if (tag && key && l.bg_kind === 'wallpaper' && !live) {
    tag.title = '这张是纯场景壁纸，Wallpaper Engine 里才真会动；这里用它的预览图 + 缓慢推移';
  }
}
function paintBgRows() {
  const kind = S.look.bg_kind || 'none';
  const ir = $('#bgImageRow'), wr = $('#bgWeRow');
  if (ir) ir.classList.toggle('hidden', kind !== 'image');
  if (wr) wr.classList.toggle('hidden', kind !== 'wallpaper');
  if ($('#weList')) $('#weList').classList.toggle('hidden', kind !== 'wallpaper');
}
async function loadWe(force) {
  const box = $('#weState');
  if (weCache && !force) { paintWe(); return weCache; }
  if (box) box.textContent = '正在读 Wallpaper Engine…';
  try { weCache = await api('/api/wallpaper'); }
  catch (err) { weCache = { ok: false, error: err.message }; }
  paintWe();
  // 列表刚回来, 重新解析一次; 解析出来还是同一张就别重建(视频会从头开始、闪一下),
  // 交给 applyBackground 里的 dataset.key 守卫判断。
  if (S.look.bg_kind === 'wallpaper') applyBackground();
  return weCache;
}
function paintWe() {
  const w = weCache || {}, cur = w.current;
  const box = $('#weState');
  if (box) {
    box.innerHTML = w.ok
      ? `Wallpaper Engine：<b>${esc((cur && cur.title) || '—')}</b>`
        + `<span class="muted">（${esc((cur && cur.how) || '')}${w.engine && w.engine.running ? ' · 正在运行' : ''}）</span>`
        + ` <span class="muted">共 ${(w.items || []).length + (cur ? 1 : 0)} 张可选</span>`
      : `没用上：${esc(w.error || '读不到 Wallpaper Engine')}`;
  }
  const list = $('#weList');
  if (!list) return;
  const all = [cur, ...(w.items || [])].filter(Boolean);
  const sel = S.look.we_mode === 'pick' ? S.look.we_pick : (cur && cur.path);
  const badge = x => {
    if (x.real) return `<span class="we-badge real">真文件</span>`;
    if (x.live) return `<span class="we-badge">动图</span>`;
    return `<span class="we-badge still">静态预览</span>`;
  };
  const kindCN = x => (x.kind === 'video' ? '视频' : x.kind === 'web' ? '网页' : '图片');
  list.innerHTML = all.map(x => `
    <div class="we-item${x.path === sel ? ' on' : ''}" data-p="${esc(x.path)}">
      ${x.kind === 'video' ? '' : `<img src="${mediaUrl(x.kind === 'web' ? (x.path || '') : x.path)}" alt="" loading="lazy">`}
      <div><div class="tt">${esc(x.title || String(x.path).split(/[\\/]/).pop())}</div>
        <div class="kk">${esc(x.how || '')} · ${kindCN(x)} ${badge(x)}</div></div>
    </div>`).join('') || '<p class="muted">没有可用的壁纸</p>';
  list.querySelectorAll('.we-item').forEach(el => el.onclick = () => applyLook({ bg_kind: 'wallpaper', we_mode: 'pick', we_pick: el.dataset.p }));
}
function rgbHue(rgb) {
  if (!Array.isArray(rgb) || rgb.length < 3) return null;
  const [r, g, b] = rgb.map(v => Math.max(0, Math.min(255, +v || 0)) / 255);
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn;
  if (d < 0.001) return null;
  let h;
  if (mx === r) h = ((g - b) / d + 6) % 6;
  else if (mx === g) h = (b - r) / d + 2;
  else h = (r - g) / d + 4;
  return Math.round((h * 60 + 360) % 360);
}

/* ---------------- 设置页绑定 ---------------- */
$('#accentSwatches').innerHTML = ACCENT_PRESETS.map(h =>
  `<i class="swatch" data-h="${h}" title="${h}°" style="background:linear-gradient(135deg,hsl(${h} 72% 62%),hsl(${(h + 62) % 360} 78% 60%))"></i>`).join('');
$('#accentSwatches').onclick = e => { const s = e.target.closest('.swatch'); if (s) applyLook({ accent: +s.dataset.h }); };
$('#setAccent').oninput = e => applyLook({ accent: +e.target.value });
$('#setViz').onchange = e => applyLook({ viz_on: e.target.checked });
$('#setVizColor').onchange = e => applyLook({ viz_color: e.target.value });
$('#setVizC1').oninput = e => applyLook({ viz_color: 'custom', viz_c1: e.target.value });
$('#setVizC2').oninput = e => applyLook({ viz_color: 'custom', viz_c2: e.target.value });
$('#setVizH').oninput = e => applyLook({ viz_h: +e.target.value });
$('#setVizGain').oninput = e => applyLook({ viz_gain: +e.target.value });
$('#setVizAlpha').oninput = e => applyLook({ viz_alpha: +e.target.value });
$('#setBgDim').oninput = e => applyLook({ bg_dim: +e.target.value });
$('#setBgBlur').oninput = e => applyLook({ bg_blur: +e.target.value });
$('#setBgFit').onchange = e => applyLook({ bg_fit: e.target.value });
document.querySelectorAll('input[name=bgkind]').forEach(r => r.onchange = () => {
  applyLook({ bg_kind: r.value });
  if (r.value === 'wallpaper') loadWe();
});
$('#setBgPath').oninput = e => { if (S.look.bg_kind === 'image') applyLook({ bg_image: e.target.value.trim() }); };
$('#setBgPath').onchange = e => applyLook({ bg_kind: 'image', bg_image: e.target.value.trim() });
$('#bgPick').onclick = async () => {
  const btn = $('#bgPick');
  btn.disabled = true; btn.textContent = '等对话框…';
  try {
    const r = await post('/api/pick', { kind: 'media' });
    if (r.ok && r.path) {
      applyLook({ bg_kind: 'image', bg_image: r.path });
      toast('背景已换成：' + r.path.split(/[\\/]/).pop());
    } else if (r.cancel) {
      toast('没选文件');
    } else {
      toast('没打开对话框：' + (r.error || '未知原因'));
    }
  } catch (err) { toast('选文件失败: ' + err.message); }
  btn.disabled = false; btn.textContent = '选文件';
};
$('#bgOpen').onclick = () => { if (S.look.bg_image) window.open(mediaUrl(S.look.bg_image), '_blank'); else toast('先选个文件'); };
$('#weRefresh').onclick = async () => { await loadWe(true); toast('已重新读 Wallpaper Engine'); };
$('#weListBtn').onclick = async () => {
  if (!weCache || !(weCache.items || []).length) { toast('没读到可选的壁纸'); return; }
  const list = $('#weList');
  list.classList.toggle('hidden');
  if (!list.classList.contains('hidden')) list.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
};
$('#weTheme').onclick = () => {
  const cur = weCache && (pickWallpaper() || weCache.current);
  const h = cur ? rgbHue(cur.theme) : null;
  if (h == null) { toast('这张壁纸没写主题色，随便挑一个吧'); return; }
  applyLook({ accent: h });
  toast(`主题色跟着壁纸走：色相 ${h}°`);
};

/* ---------------- 窗口（无边框）---------------- */
async function winAct(action) {
  try { return await post('/api/window', { action }); }
  catch (err) { return { ok: false, error: err.message }; }
}
$('#winMin').onclick = () => winAct('minimize');
$('#winMax').onclick = async () => { const r = await winAct('toggle-max'); if (r && r.ok === false) toast(r.error); };
$('#winClose').onclick = () => winAct('close');
function dragWindow(e) {
  if (e.button !== 0 || !document.body.classList.contains('frameless')) return;
  if (e.target.closest('button, input, select, a, textarea, .searchbox, .wctl')) return;
  winAct('drag');
}
const topbarEl = document.querySelector('.topbar');
if (topbarEl) topbarEl.addEventListener('mousedown', dragWindow);
const brandEl = document.querySelector('.brand');
if (brandEl) brandEl.addEventListener('mousedown', e => dragWindow(e));
$('#setFrameless').onchange = async e => {
  const on = e.target.checked;
  await post('/api/config', { frameless: on });
  document.body.classList.toggle('frameless', on);
  toast(on ? '标题栏并进软件了（窗口两秒内变深色）' : '标题栏恢复系统配色');
};
$('#winState').onclick = async () => {
  try {
    const h = await api('/api/health');
    toast(`无边框 ${h.frameless ? '开' : '关'} · 后端 v${h.app} · 进程 ${h.pid}`);
  } catch (err) { toast('读不到: ' + err.message); }
};

/* ---------------- 更新检查 · 更新日志 ---------------- */
function paintUpdate(r) {
  const box = $('#updBody');
  const cur = (r && r.current) || (aboutCache && aboutCache.version) || '—';
  if ($('#updState')) $('#updState').textContent = `当前版本 v${cur}` + (r && r.checked ? ` · 上次检查 ${r.checked}` : '');
  if (!box) return;
  if (!r || r.ok === false) {
    box.innerHTML = `<p class="muted">这次没查成：${esc((r && r.error) || '网络不通')}。离线不影响使用，下面的更新日志照样能看。</p>`;
    return;
  }
  if (r.has_update) {
    const assets = (r.assets || []).map(a =>
      `<a class="lnk" href="${esc(a.url)}" target="_blank" rel="noreferrer">${esc(a.name)}（${(a.size / 1048576).toFixed(2)} MB）</a>`).join('　');
    box.innerHTML = `
      <div class="ver-line"><span class="tag hot">有新版本</span><b>v${esc(r.latest)}</b>
        ${r.published ? `<span class="muted">发布于 ${esc(r.published)}</span>` : ''}
        <span class="muted">· 本机 v${esc(cur)}</span></div>
      ${assets ? `<div class="muted" style="margin-top:8px">下载：${assets}</div>` : ''}
      ${r.notes ? `<div class="notes">${esc(r.notes)}</div>` : ''}`;
  } else {
    box.innerHTML = `<div class="ver-line"><span class="tag">已是最新</span>
      <span class="muted">GitHub 上最新是 v${esc(r.latest || cur)}${r.stale ? '（这次没连上，用的是上次结果）' : ''}</span></div>`;
  }
}
async function checkUpdate(force) {
  const btn = $('#updCheck');
  if (btn) { btn.disabled = true; btn.textContent = '检查中…'; }
  let r;
  try { r = await api('/api/update/check' + (force ? '?force=1' : '')); }
  catch (err) { r = { ok: false, error: err.message }; }
  if (btn) { btn.disabled = false; btn.textContent = '检查更新'; }
  updCache = r;
  paintUpdate(r);
  return r;
}
$('#updCheck').onclick = () => checkUpdate(true);
$('#updOpen').onclick = () => window.open((updCache && updCache.html_url) || 'https://github.com/dongdong-09/dongdong-music/releases', '_blank');
$('#setUpdateCheck').onchange = async e => {
  await post('/api/config', { update_check: e.target.checked });
  toast(e.target.checked ? '启动时会自动看一眼新版本' : '不再自动检查更新');
};
function mdInline(s) {                       // 更新日志里只用到 **加粗** 和 `代码`
  return esc(s)
    .replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')
    .replace(/`([^`]+)`/g, '<code>$1</code>');
}
function renderChangelog(cl) {
  const box = $('#abChangelog');
  if (!box) return;
  const vs = (cl && cl.versions) || [];
  if (!vs.length) { box.innerHTML = `<p class="muted">${esc((cl && cl.error) || '没有更新日志')}</p>`; return; }
  box.innerHTML = vs.map((v, i) => `
    <div class="cl-item${i === 0 ? ' open' : ''}">
      <div class="cl-head">
        <span class="cl-ver">v${esc(v.version)}</span>
        <span class="cl-date">${esc(v.date || '')}</span>
        ${v.version === (cl.current || '') ? '<span class="tag hot">当前版本</span>' : ''}
        <svg class="arrow" viewBox="0 0 24 24"><path d="M9 5l7 7-7 7"/></svg>
      </div>
      <div class="cl-body">${(v.groups || []).map(g => `
        ${g.title ? `<div class="cl-group">${esc(g.title)}</div>` : ''}
        <ul>${(g.items || []).map(it => `<li>${mdInline(it)}</li>`).join('')}</ul>`).join('')}
      </div>
    </div>`).join('');
  box.querySelectorAll('.cl-head').forEach(h => h.onclick = () => h.parentElement.classList.toggle('open'));
}
async function loadChangelog() {
  try { renderChangelog(await api('/api/changelog')); }
  catch (err) { const b = $('#abChangelog'); if (b) b.innerHTML = `<p class="muted">读不到更新日志：${esc(err.message)}</p>`; }
}
const aboutNav = document.querySelector('[data-view=about]');
if (aboutNav) aboutNav.addEventListener('click', () => { loadChangelog(); checkUpdate(false); });

/* 启动: 先用本地缓存画外观(免闪), 再跟 config.json 对齐 */
(function initLook() {
  try { S.look = Object.assign({}, LOOK_DEFAULT, JSON.parse(localStorage.getItem('musicdl-look') || '{}')); } catch (e) { }
  applyLook({});
  // 先用上一张背景把画面撑起来 —— 不等 /api/wallpaper(那边回来只要 key 一样就不会重建)
  try {
    const d = JSON.parse(localStorage.getItem('dd-bg-last') || 'null');
    if (d && d.key) applyBackground(d);
  } catch (e) { }
  loadWe();
  loadChangelog();
  setTimeout(async () => {
    if (S.cfg && S.cfg.update_check === false) return;
    const r = await checkUpdate(false);
    if (r && r.has_update) {
      toast(`有新版本 v${r.latest}，到「关于」页看更新说明`);
      setStatus(`有新版本 v${r.latest}`, 'warn');
    }
  }, 4000);
})();
