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
  srcReady: false, srcLoading: false, srcError: '', srcTouched: false, srcPromise: null,   // 音源表: 到手之前不发搜索请求
  op: null, opSeq: 0,                                                   // 当前搜索操作 + 序号(旧任务靠它失效)
  job: null, results: [], checked: new Set(),
  queue: [], qi: -1, cur: null, loop: 'list',
  tasks: [], taskTimer: null,
  library: [], libChecked: new Set(), libReady: false, libFilter: '',
  cfg: {}, lyric: { lines: [], idx: -1 },
  resolving: new Set(),
  tasteJob: null, taste: [], tasteTimer: null, tasteDone: false,
  tasteOpen: false,
  topicLoading: new Set(),
  fs: false, inited: false, audioReady: false,
  playSources: [],                                    // 播放器里可手动选择的在线平台
  mine: null,
  mp: '', mpStates: {},        // 「我的」页: 当前平台键 + 各平台各自那一份状态
  // 平台歌单详情（二级页 #view-mineone）的一份上下文：一级页选中的是哪张歌单。
  // 曲目本身仍存在 S.mine.dirTracks（和一级页共用一份，不复制状态），这里只记"看的是哪张"。
  mineOne: { open: false, key: '', kind: '', id: '', name: '', creator: '', total: 0, source: '' },
  // 下钻之前一级页的现场（平台 / 会话版本 / 分类 / 滚动位置 / 来源歌单 / 焦点），
  // 全是稳定标识：renderMineCards 每次都会重建卡片节点，记 DOM 引用没有意义。
  mineBack: null,
};

const audio = $('#audio');
const $fs = $('#fsLyric');

async function api(path, opts) {
  const r = await fetch(path, opts);
  let data = null;
  try { data = await r.json(); } catch (e) { data = null; }
  if (!r.ok) {
    // 带上状态码和原始 body: 调用方要区分"没登录(401)"和别的失败（我的页据此切回重新登录卡）
    const err = new Error((data && data.error) || ('HTTP ' + r.status));
    err.status = r.status; err.data = data;
    throw err;
  }
  return data;
}
const postTo = (p, body, signal) => api(p, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body || {}), signal });
const post = (p, body) => postTo(p, body);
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

/* [本地补丁·常驻动效帧预算] 背景漂浮、壁纸缓移、选中项呼吸都是几秒到几十秒的慢动作。
   它们原来交给合成器每个显示刷新都出一帧，在 300Hz 屏上等于每秒 300 次全屏合成。
   这里沿用动画自己的关键帧、曲线和真实时间，只把取样降到合适的帧率（暂停/降低取样，
   不改路径、幅度、周期）。Web Animations 的 currentTime 仍然走原来的 CSS 动画，
   所以外观和原来一样，切到别的页面/改窗口大小时也不需重新计算关键帧。 */
const AMBIENT_CSS_FPS = {
  float1: 15, float2: 15, float3: 15, grain: 2, bgDrift: 15, navGlowRest: 30, navGlowWarm: 30,
  // 播放时也常驻的慢装饰：封面轻摆/泛光、歌名流光、全屏封面浮动、当前歌词呼吸。
  // 它们原本在 300Hz 屏上每帧合成/重画；时间仍按真实经过推进，只降低取样次数。
  coverBreath: 30, titleFlow: 30, fsFloat: 30, activeLine: 30, coverSpin: 30,
};
const AMBIENT_TICK_FPS = 30;
/* 低性能模式（只有核显 / 别的应用正在全屏 / 用户手动开启）：
   关闭模糊与动画，而不是降帧继续渲染。样式的静态覆盖在 style.css 的 body.low-perf；
   这里负责停掉 JS 绘制循环、玻璃镜片和动态壁纸，离开低档时按正常档原样恢复。 */
const LOW_PERF = {
  pref: 'auto', active: false, reasons: [], info: null, error: '',
  fetching: false, watchStarted: false, changedAt: 0,
};
function normalizeLowPerf(v) { return v === 'on' || v === 'off' ? v : 'auto'; }
function lowPerfAdapterName(info, kind) {
  const a = info && Array.isArray(info.adapters) ? info.adapters.find(x => x && x.kind === kind) : null;
  return a && a.name ? a.name : '';
}
function lowPerfStatusText() {
  const p = LOW_PERF;
  if (p.pref === 'on') return '已开启 · 已关闭模糊与动画（手动）';
  if (p.pref === 'off') return '已关闭 · 保留模糊与动画';
  if (p.active) {
    const out = [];
    if (p.reasons.includes('integrated')) {
      const name = lowPerfAdapterName(p.info, 'integrated');
      out.push('检测到集成显卡' + (name ? '（' + name + '）' : ''));
    }
    if (p.reasons.includes('fullscreen')) out.push('检测到其他应用全屏');
    return '已自动开启 · 已关闭模糊与动画 · ' + out.join(' · ');
  }
  if (!p.info) return p.error ? '检测服务暂不可用 · 自动模式未触发，可手动开启' : '正在检测显卡与全屏状态…';
  if (p.info.supported === false) return '当前系统不支持自动检测 · 仍可手动开启';
  if (p.info.probe_error) return '显卡检测异常 · 自动模式暂不触发，可手动开启';
  const parts = [];
  if (p.info.has_integrated && p.info.has_discrete) parts.push('检测到独立显卡与集成显卡');
  else if (p.info.has_discrete) parts.push('检测到独立显卡');
  else if (!p.info.has_integrated) parts.push('未检测到集成显卡');
  parts.push('没有其他应用全屏');
  return '自动待命 · ' + parts.join('，');
}
function renderLowPerfStatus() {
  const el = $('#lowPerfState');
  if (!el) return;
  const text = lowPerfStatusText();
  if (el.textContent !== text) el.textContent = text;
  el.dataset.mode = LOW_PERF.active ? 'on' : (LOW_PERF.pref === 'off' ? 'off' : 'standby');
}
function syncLowPerf() {
  LOW_PERF.pref = normalizeLowPerf(S.look && S.look.low_perf);
  const info = LOW_PERF.info;
  const reasons = [];
  if (LOW_PERF.pref === 'on') reasons.push('manual');
  else if (LOW_PERF.pref === 'auto' && info && info.ok) {
    if (info.integrated_only === true) reasons.push('integrated');
    if (info.other_fullscreen === true) reasons.push('fullscreen');
  }
  const active = reasons.length > 0;
  if (active !== LOW_PERF.active) LOW_PERF.changedAt = performance.now();
  const changed = active !== LOW_PERF.active;
  LOW_PERF.active = active;
  LOW_PERF.reasons = reasons;
  document.body.classList.toggle('low-perf', active);
  if (changed) applyLowPerfRuntime(active);
  renderLowPerfStatus();
  return active;
}
function applyLowPerfRuntime(enter) {
  if (enter) {
    // 不留下任何图形式的持续推进：频谱/律动、进度补帧、镜片动画和动态壁纸全部停下。
    stopVisLoop();
    if (seekRaf) { cancelAnimationFrame(seekRaf); seekRaf = 0; }
    lgSuspendForLowPerf();
    pauseLowPerfWallpaper();
    syncProgress();
    syncLyrics(audio.currentTime);
    return;
  }
  // 正常档恢复：重建刚刚卸掉的镜片，再启动正常档的持续绘制和壁纸。
  if (!lgWebCssOnly) {
    lgRes = lgWantRes();
    if (startupLayersReady) {
      lgSync();
      if (lgMap.size) lgReveal();
    }
  }
  resumeLowPerfWallpaper();
  startVisLoop();
  if (!audio.paused && !audio.ended) {
    syncProgress();
    syncLyrics(audio.currentTime);
    kickProgress();
  }
}
async function refreshLowPerf() {
  if (LOW_PERF.fetching) return;
  LOW_PERF.fetching = true;
  let ctrl = null, timer = 0;
  try {
    if (typeof AbortController === 'function') {
      ctrl = new AbortController();
      timer = setTimeout(() => ctrl.abort(), 1800);
    }
    const r = await fetch('/api/performance', { cache: 'no-store', signal: ctrl && ctrl.signal });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const info = await r.json();
    if (!info || info.ok !== true) throw new Error((info && info.error) || '检测服务返回异常');
    LOW_PERF.info = info;
    LOW_PERF.error = '';
  } catch (err) {
    LOW_PERF.error = err && err.name === 'AbortError' ? '检测超时' : String((err && err.message) || err);
    // 已有硬件信息继续用于自动档；全屏状态可能已变化，不能沿用旧的 true。
    if (LOW_PERF.info) LOW_PERF.info = { ...LOW_PERF.info, other_fullscreen: false };
  } finally {
    clearTimeout(timer);
    LOW_PERF.fetching = false;
    syncLowPerf();
  }
}
function startLowPerfWatch() {
  if (LOW_PERF.watchStarted) return;
  LOW_PERF.watchStarted = true;
  refreshLowPerf();
  setInterval(() => {
    if (!document.hidden && LOW_PERF.pref === 'auto') refreshLowPerf();
  }, 1000);
  window.addEventListener('focus', () => { if (LOW_PERF.pref === 'auto') refreshLowPerf(); });
  window.addEventListener('pointerenter', () => { if (LOW_PERF.pref === 'auto') refreshLowPerf(); }, { passive: true });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && LOW_PERF.pref === 'auto') refreshLowPerf();
  });
}
const ambientAnimClock = new WeakMap();
let ambientAnimAt = -1e9;
function tickAmbientMotion(ts) {
  if (ts - ambientAnimAt < 1000 / AMBIENT_TICK_FPS - .6) return;
  ambientAnimAt = ts;
  if (typeof document.getAnimations !== 'function') return;
  for (const anim of document.getAnimations()) {
    const fps = AMBIENT_CSS_FPS[anim.animationName];
    if (!fps) continue;
    let rec = ambientAnimClock.get(anim);
    if (!rec) {
      const ct = Number(anim.currentTime);
      rec = { baseCt: isFinite(ct) ? ct : 0, baseAt: ts, lastAt: -1e9 };
      ambientAnimClock.set(anim, rec);
      try { anim.pause(); } catch (e) { }
    }
    // 动画元素的样式被别的规则重播时会重新 running；仍按同一个时钟取样。
    if (anim.playState === 'running') { try { anim.pause(); } catch (e) { } }
    // 不透明壁纸已经把 .bg 整层盖住（见 setOpaqueBackdrop），看不见的光斑/颗粒不必取样。
    const target = anim.effect && anim.effect.target;
    if (opaqueBackdrop && target && target.closest && target.closest('.bg')) continue;
    if (ts - rec.lastAt < 1000 / fps - .6) continue;
    rec.lastAt = ts;
    try { anim.currentTime = rec.baseCt + (ts - rec.baseAt); } catch (e) { }
  }
}

function fitCanvas(cv, ctx) {
  // 低性能模式的全屏频谱画布用 1×；正常档保持设备像素比上限 2×。
  const dpr = LOW_PERF.active ? 1 : Math.min(2, window.devicePixelRatio || 1);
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
let lastVis = 0, lastVisPaint = 0, visRaf = 0;
const VIS_FPS_PLAYING = 60, VIS_FPS_RESTING = 24;
/* ---------------- 音乐律动条: 单独一层, 跟背景模式无关 ---------------- */
const vizCv = $('#vizBar'), vizCtx = vizCv ? vizCv.getContext('2d') : null;
const vizPeak = new Float32Array(220);      // 每一格的慢落峰值, 用来算"这一下有多响"
const vizLive = new Float32Array(220);      // [本地补丁] 最后一帧的真实高度, 暂停时从这里往下落
let vizMix = 1;                             // [本地补丁] 0=跟音乐 1=静息; 缓动变化 ⇒ 暂停不再瞬切
function drawVizBar(ts, playing, peakDecay) {
  if (!vizCtx || !S.look || !S.look.viz_on) return;
  // 低档隐藏律动条且不进入本函数；保留 1× 分支，防止切档瞬间的尺寸重排分配大画布。
  const dpr = LOW_PERF.active ? 1 : Math.min(2, window.devicePixelRatio || 1);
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
      const pk = vizPeak[i] = Math.max(v, (vizPeak[i] || 0) * peakDecay);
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
function startVisLoop() {
  if (LOW_PERF.active || visRaf) return;
  visRaf = requestAnimationFrame(visLoop);
}
function stopVisLoop() {
  if (visRaf) cancelAnimationFrame(visRaf);
  visRaf = 0;
  // 下次恢复按全新时间起点取样，不补画停掉期间的起伏。
  lastVis = 0; lastVisPaint = 0; ambientAnimAt = -1e9;
}
function visLoop(ts) {
  visRaf = 0;
  if (LOW_PERF.active) return;              // 低档不排下一帧：不是低帧率，而是零动画绘制。
  visRaf = requestAnimationFrame(visLoop);
  tickAmbientMotion(ts);
  const playing = !audio.paused && !audio.ended && audio.currentTime > 0;
  // 有音乐时 60 帧足够表达每一拍；静息波形本身是约 7 秒的慢呼吸，24 帧已很细。
  // 缓动按真实 dt 计算。浏览器不可见时 rAF 自动停，回来时 lastVis 的 dt 被钳制，不会瞬移。
  const fps = playing ? VIS_FPS_PLAYING : VIS_FPS_RESTING;
  if (lastVisPaint && ts - lastVisPaint < 1000 / fps - .6) return;
  lastVisPaint = ts;
  let bT, mT, hT, rT;
  if (analyser && playing) {
    analyser.getByteFrequencyData(freqData);
    bT = bandAvg(freqData, 2, 14); mT = bandAvg(freqData, 18, 90); hT = bandAvg(freqData, 110, 320);
    rT = Math.min(1, (bT * .6 + mT * .3 + hT * .1) * 1.25);
  } else {
    const s = (Math.sin(ts / 2600) + 1) / 2;
    bT = .07 + s * .05; mT = .06 + s * .03; hT = .05; rT = .10 + s * .05;
  }
  // 用实际帧间隔计算缓动，让高刷新率和视频播放时的律动速度一致。
  const frames = lastVis ? Math.min(ts - lastVis, 80) * .06 : 1;
  lastVis = ts;
  const attack = 1 - Math.pow(.84, frames);
  const release = 1 - Math.pow(.93, frames);
  V.bass += (bT - V.bass) * (bT > V.bass ? attack : release);
  V.mid += (mT - V.mid) * (mT > V.mid ? attack : release);
  V.high += (hT - V.high) * (hT > V.high ? attack : release);
  V.rms += (rT - V.rms) * (rT > V.rms ? attack : release);
  const mixTarget = (analyser && playing) ? 0 : 1;
  vizMix += (mixTarget - vizMix) * (1 - Math.pow(.925, frames));
  if (Math.abs(vizMix - mixTarget) < .002) vizMix = mixTarget;
  const st = document.body.style;
  st.setProperty('--bass', V.bass.toFixed(3));
  st.setProperty('--mid', V.mid.toFixed(3));
  st.setProperty('--high', V.high.toFixed(3));
  st.setProperty('--rms', V.rms.toFixed(3));
  drawVizBar(ts, playing, Math.pow(.90, frames));
  if (!document.body.classList.contains('no-wave')) {
    // 不透明铺满的壁纸后面的频谱完全看不见，连画布上传都可以省掉。
    if (!opaqueBackdrop) drawSpectrum(cvMain, ctxMain, playing, .46);
    if (S.fs) drawSpectrum(cvFs, ctxFs, playing, .58);
  }
  syncLyrics(audio.currentTime);
}

/* ---------------------------------------------------------------- 视图切换 */
const VIEW_ORDER = ['reco', 'mine', 'mineone', 'search', 'tasks', 'library', 'pl', 'plone', 'settings', 'lyricset', 'about'];
function showView(v) {
  // 二级页没有上下文（刷新、深链、点错）时不硬停在空页上：安全回到一级页
  if (v === 'mineone' && !S.mineOne.open) v = 'mine';
  const changed = S.view !== v;
  const prev = S.view;
  const dir = VIEW_ORDER.indexOf(v) < VIEW_ORDER.indexOf(S.view) ? 'up' : 'down';
  S.view = v;
  try {
    const hash = '#' + v + (v === 'search' && S.jid ? '?job=' + S.jid : '');
    if (location.hash !== hash) history.replaceState(null, '', hash);
  } catch (e) { }
  // 二级页不高亮自己的导航项：平台歌单详情仍算「平台音乐」，本机歌单详情仍算「本机歌单」
  $$('.nav-item').forEach(b => b.classList.toggle('active',
    b.dataset.view === v || (v === 'plone' && b.dataset.view === 'pl') || (v === 'mineone' && b.dataset.view === 'mine')
    || (v === 'lyricset' && b.dataset.view === 'settings')));
  lgNavPill();                                   // [本地补丁] 让选中底滑过去, 不是瞬切
  for (const k of VIEW_ORDER) {
    const page = $('#view-' + k);
    page.classList.toggle('hidden', k !== v);
    if (changed && k === v) page.dataset.dir = dir;
  }
  if (changed) lgRowsIn(v);
  // [本地补丁] 首帧顺序: 恢复显示 → 同步镜片 → 同步几何 → 立即画一帧 → 之后才开始动画
  const pg = $('#view-' + v);
  // 顺序按"先定位置, 再同步几何, 最后画"来: 入场动画的起始 transform 必须在
  // 首帧绘制**之前**写下去, 否则首帧的镜片几何是动画前的尺寸(实测差 11.2px),
  // 要到第二帧才对齐。错开顺序后, 首帧就是"玻璃完整 + 和外壳对得上"的。
  // 页面自身先滑(§1), 再让首屏那几张卡片错峰上场(§2/§8); 最后同帧刷几何 + 画一帧
  lgDropHiddenAnims();     // 上一个视图/面板里没跑完的动画先放掉, 不在看不见的地方烧帧
  if (changed) { lgPageIn(pg); lgEnterCards(pg); }
  lgReveal(pg);
  if (v === 'reco') loadReco();
  // 离开「平台音乐」：扫码轮询和倒计时一起停掉（序号 ++，迟到的响应回来也认不出自己）。
  // 回来时 loadMine 会按需复核：还没扫的码重新取一张，别拿离开前的倒计时糊弄。
  // 「平台音乐」的一级页和二级页算同一段：只是下钻看歌单，扫码轮询不必停
  if (prev === 'mine' && v !== 'mine' && v !== 'mineone') stopQrPoll();
  // 离开搜索页: 这次搜索/榜单/推荐立刻失效, 迟到的响应不再往结果区写(切走再切回来也不会被抢回去)
  if (prev === 'search' && v !== 'search') stopSearchOp();
  if (v === 'mine') loadMine();
  if (v === 'mineone') renderMineOne();
  if (v === 'tasks') pollTasks(true);
  if (v === 'library') loadLibrary();
  if (v === 'pl') loadPlGrid();
  if (v === 'settings') {
    if (S.inited) { loadConfig(); loadWindowInfo(); }
    loadCache(); loadTray();
  }
  if (v === 'about') loadAbout();
  if (v === 'lyricset') dlRenderSettings();
  // 离开「平台音乐」这一整段（去了搜索/本地库/本机歌单…）：详情上下文收掉，
  // 一级页那份"返回现场"的许可也一并作废 —— 迟到的返回逻辑再也不许把人拉回歌单。
  if (v !== 'mine' && v !== 'mineone') {
    if (S.mineOne.open) S.mineOne.open = false;
    if (S.mineBack) S.mineBack.restore = false;
  }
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
}
$$('.nav-item').forEach(b => b.onclick = () => {
  // 在二级页里点已经高亮的「平台音乐」= 返回，和返回键走同一条路（把分类/位置/焦点放回去）
  if (b.dataset.view === 'mine' && S.view === 'mineone') { mineReturn(); return; }
  showView(b.dataset.view);
});

/* 刷新/深链: #library 直接落在本地库, #search?job=j3 回到那次搜索结果 */
function restoreRoute() {
  const raw = (location.hash || '').replace(/^#/, '');
  if (!raw) return;
  const [view, query] = raw.split('?');
  if (!['reco', 'mine', 'mineone', 'search', 'tasks', 'library', 'pl', 'settings', 'lyricset', 'about'].includes(view)) return;
  const jid = query ? new URLSearchParams(query).get('job') : '';
  // 平台歌单详情是"带上下文才存在"的页面：刷新后 S.mineOne 是空的，直接回一级页（不硬撑一个空详情）
  if (view === 'mineone' && !S.mineOne.open) { showView('mine'); return; }
  if (view === 'search' && jid) {
    S.jid = jid;
    showView('search');
    startJobPolling(jid);
  } else {
    showView(view);
  }
}

/* ============================================================
   我的（多平台账号：QQ 音乐 / 网易云 / 酷狗 / 酷我）
   接口契约见后端 /api/account/<p>/*，<p> = qq | netease | kugou | kuwo
   状态按平台分开存：S.mpStates[p] 是那一个平台的一份状态，S.mine 永远指向「当前平台」那一份，
   其它渲染代码继续读 S.mine，不用知道平台这回事。
   ============================================================ */
const MP_ORDER = ['qq', 'netease', 'kugou', 'kuwo'];     // tab 顺序就是契约里的键顺序
const MP_SUPPORTS = { qr: true, daily: true, fm: true };  // 服务端没说就当支持（等于升级前 QQ 的行为）
/* 平台表兜底：status 里给了同名字段就用服务端的，没给到（比如后端还没上线的平台）就用这里的 */
const MP_FALLBACK = {
  qq: {
    label: 'QQ 音乐', mark: 'QQ', qrTip: '用手机 QQ 或 QQ 音乐扫一下',
    loginHint: '用手机 QQ 扫码登录，登录后这里会显示你的歌单、我喜欢、每日推荐和私人FM',
    cookieHint: '把 y.qq.com 的完整 Cookie 粘进来，必须含 uin 和 qm_keyst（或 qqmusic_key）',
    cookieHow: '获取方法：浏览器打开 y.qq.com 并登录 → F12 → Network → 随便点一个请求 → 复制请求头里的 Cookie 整段',
  },
  netease: {
    label: '网易云音乐', mark: '网易', qrTip: '用网易云音乐 App 扫一下',
    loginHint: '用网易云音乐 App 扫码登录，登录后这里会显示你的歌单、我喜欢、每日推荐和私人FM',
    cookieHint: '把 music.163.com 的完整 Cookie 粘进来（至少含 MUSIC_U）',
    cookieHow: '获取方法：浏览器打开 music.163.com 并登录 → F12 → Network → 随便点一个请求 → 复制请求头里的 Cookie 整段',
  },
  kugou: {
    label: '酷狗音乐', mark: '酷狗', qrTip: '用酷狗音乐 App 扫一下',
    loginHint: '用酷狗音乐 App 扫码登录，登录后这里会显示你的歌单和推荐',
    cookieHint: '把 kugou.com 的完整 Cookie 粘进来（至少含 token 和 userid）',
    cookieHow: '获取方法：浏览器打开 kugou.com 并登录 → F12 → Network → 随便点一个请求 → 复制请求头里的 Cookie 整段',
  },
  kuwo: {
    // 酷我网页版没有账号体系，也没有导入歌单的能力：这个平台走 collect，只放官方推荐歌单（fav），
    // 登录卡和「我创建的歌单」整块都不渲染。cookieHint 现在的语义 = 那一行说明文字。
    label: '酷我音乐', mark: '酷我', qrTip: '',
    loginHint: '酷我网页版没有账号体系了：把歌单链接贴进索引就行。',
    cookieHint: '酷我没有账号体系，这里放的是酷我官方推荐歌单，点开就能听',
    cookieHow: '',
  },
};
const mpRaw = new Map();      // key -> 服务端 status 里那个平台对象（原样留着，渲染时按字段取）
function mpInfo(p) {
  p = p || 'qq';
  const srv = mpRaw.get(p) || {};
  const fb = MP_FALLBACK[p] || {};
  return {
    key: p,
    // account = 要登录（QQ/网易云/酷狗）；collect = 免登录，拿歌单链接当索引（酷我）。
    // 读不到 mode 就按 account 走，别因为后端没给字段就把登录卡弄丢
    mode: srv.mode === 'collect' ? 'collect' : 'account',
    label: srv.label || fb.label || p,
    mark: srv.mark || fb.mark || p.slice(0, 2).toUpperCase(),
    qrTip: srv.qrTip || fb.qrTip || '用手机 App 扫一下',
    loginHint: srv.hint || srv.loginHint || fb.loginHint || '用手机 App 扫码登录，登录后这里会显示你的歌单和推荐',
    cookieHint: srv.cookieHint || fb.cookieHint || '把这个平台的完整 Cookie 粘进来',
    cookieHow: srv.cookieHow || fb.cookieHow || '获取方法：浏览器登录后 F12 → Network → 随便点一个请求 → 复制请求头里的 Cookie 整段',
    // 能力按后端给的值走：daily/fm 为 false 的整段不显示，qr 为 false 的只留 Cookie 入口
    supports: Object.assign({}, MP_SUPPORTS, srv.supports || {}),
  };
}
/* tab 列表：契约顺序 qq → netease → kugou → kuwo；服务端多给出来的键排在后面（不会丢） */
function mpList() {
  const extra = [...mpRaw.keys()].filter(k => MP_ORDER.indexOf(k) < 0);
  return MP_ORDER.concat(extra).map(mpInfo);
}
const acct = (p, act) => `/api/account/${encodeURIComponent(p || 'qq')}/${act}`;
const mineIsCollect = (p) => mpInfo(p || S.mp).mode === 'collect';
/* 一个平台一份状态：切平台就是换这一份，S.mine 指过去 */
const MINE_EMPTY = (p) => ({
  key: p || 'qq',
  ready: false, loading: false, listsBusy: false, expire: false, account: null,
  created: [], fav: [], liked: null, dir: '', dirId: '', dirTracks: [], dirTotal: 0, dirMore: false, dailyOpen: false,
  daily: [], dailyDate: '', fm: [], played: 0, real: '', pool: new Map(),
  // ent = 当前展开的内容入口(pl|daily|fm)；plTab = 歌单区在看「我创建的」还是「我收藏的」，
  // plTabManual = 用户自己点过分类（点过就不再自动跳，见 renderMinePlTabs）
  ent: 'pl', plTab: '', plTabManual: false,
  // 登录/扫码这一摊的会话账本：reqSeq = 本平台"登录类请求"的序号，取码/轮询/取消/退出/换号/
  // 换平台/离开页面都会 ++，旧回调回来先比序号，不属于当前会话就一声不响地退出；
  // loadErr = 账号状态没读到的原因（读取失败 ≠ 登录失效）；unknown = 还没成功读到过状态
  reqSeq: 0, loadErr: '', unknown: false, statusBusy: false, qrNetFails: 0, qrLoading: false, qrPulling: false,
  qr: null, qrEnd: 0, qrExpired: false, qrFail: false,
});
function mineState(p) { return S.mpStates[p] || (S.mpStates[p] = MINE_EMPTY(p)); }
/* 默认平台 = 第一个已登录的平台，都没有就 qq */
function defaultMinePlatform() {
  const hit = mpList().find(x => { const st = S.mpStates[x.key]; return !!(st && st.account); });
  return hit ? hit.key : 'qq';
}
const MINE_PAGE = 50;        // 歌单一次拉多少首（滚到底 / 加载更多再拉下一页）
const MINE_FM_N = 20;        // 私人FM 一批多少首
const MINE_FM_LOW = 3;       // 队列里剩这么少就悄悄续一批
const mineResolving = new Set();   // 正在解析的曲目（key 用 mineSig）
const mineRetried = new Set();     // 已经换过一次源还找不到的曲目
const minePrefetchTried = new Set(); // 后台已尝试过一次的曲目；待解析回退结果不能在每 3 秒的轮询里反复重开
const mineDownloading = new Set(); // 正在准备下载的曲目（平台 + 行内 key，防重复点击）
const mineDlKey = (m, t) => (m ? m.key : '') + '\u0000' + mineSig(t);
/* QQ 给不出稳定 sid（mid 才是曲目 id）时用 歌名|歌手 当行内 key，和 Python 端 item_key 一致 */
const mineSig = t => t.sig || t.mid || t.songId || plKey(t.name, t.singer);
/* 平台歌单的原生曲目带 play 引用（如酷狗音质分档 hash）：重开/下载时原样交回后端，
   后端才能直接解析这首歌；没有 play 的其它平台记录仍走原来的同名跨源寻找。 */
const reopenBody = t => {
  const body = {
    name: t.name, singer: t.singer || '', album: t.album || '',
    durationS: t.durationS || 0, cover: t.originCover || t.cover || '',
  };
  if (t && t.play && typeof t.play === 'object') body.play = t.play;
  // QQ 账号曲目保留原始 mid，让后端能直接核验原曲，不必先改名重新搜索；
  // 搜索命中别的同名/现场版本时既可能降档，也可能根本不是用户点的那首。
  const qqMid = t && (t.qqMid || (t.vendor === 'qq' ? t.mid : ''));
  if (typeof qqMid === 'string' && /^[A-Za-z0-9]{8,24}$/.test(qqMid)) body.qqMid = qqMid;
  return body;
};
function minePoolAdd(m, list) {
  (list || []).forEach(t => { if (t && t.sid) m.pool.set(mineSig(t), t); });
}
/* 解析过的曲目：在线了 → 可播；解析到底还没有直链 → 置灰「没找到」 */
function mineNoRes(t) {
  const it = t && S.mine && S.mine.pool.get(mineSig(t));
  if (!it || it.stream || it.pending || it.defer) return false;
  if (it.sid && mineResolving.has(it.sid)) return false;
  return true;
}
/* 可视区的行顺手让后端解析：和推荐页共用同一套懒解析（滚到哪解析哪），
   这里登记新行再踢一脚 flush，让头几屏不用等滚动就开始解析 */
function mineResolve() {
  ensureLazyObs();
  clearTimeout(mineResolve._t);
  mineResolve._t = setTimeout(() => { scheduleLazyFlush(); refreshMineRows(); }, 400);
}
/* 在「平台音乐」这一段里时（一级页或二级页），每几秒对一下解析结果
   （解析好的行自己亮起来 / 没找到的置灰）；离开这一段就整个停掉 */
function mineSectionVisible() {
  for (const id of ['view-mine', 'view-mineone']) {
    const el = $('#' + id);
    if (el && !el.classList.contains('hidden')) return true;
  }
  return false;
}
function mineTick() {
  if (!mineSectionVisible()) return;
  const m = S.mine;
  if (!m || !m.account) return;
  renderMineFm();
  refreshMineRows();
  // 只解析当前真正展开给用户看的那一份；折叠的推荐/未选中的 FM 不占账号请求。
  const visible = m.ent === 'daily' ? (m.dailyOpen ? m.daily : [])
    : m.ent === 'fm' ? m.fm
    : m.ent === 'pl' ? m.dirTracks : [];
  minePrefetch(visible);
}
/* 记住上次点开的那张歌单（下次进这一页还能认出它） */
function saveMinePref(patch) {
  let p = prefs().mine;
  if (!p || typeof p !== 'object') p = {};
  Object.assign(p, patch);
  remember('mine', p);
}

/* 登录失效只认**明确**的信号：401 / body 里写明没登录或 state=expired / 后端说票据失效。
   断网、502、超时、读不到都不算 —— 那种情况页面只能说"读取失败，重试"，
   绝不能把用户标成登录失效、也不能把人踢去重新登录。 */
function isExpiredErr(err) {
  if (!err) return false;
  if (err.status === 401) return true;
  const d = err.data;
  if (d && typeof d === 'object' && (d.loggedIn === false || d.state === 'expired')) return true;
  return /还没登录|登录已失效|票据失效|未登录/.test(err.message || '');
}
/* 给用户看的原因：HTTP 错给状态码，连不上就说"网络没通" */
function errText(err) {
  if (!err) return '';
  if (err.status) return ((err.message || '').replace(/^HTTP \d+\s*/, '') || '请求被拒绝') + '（HTTP ' + err.status + '）';
  return '网络没通';
}
/* 一个平台的账号数据（歌单/喜欢/推荐/FM/解析池）。换号、退出、失效都从这里清，
   用户自己的选择（平台/入口/分类）留着不动。 */
function mineResetData(m) {
  if (!m) return;
  m.account = null;
  m.created = []; m.fav = []; m.liked = null; m.real = '';
  m.dir = ''; m.dirId = ''; m.dirTracks = []; m.dirTotal = 0; m.dirMore = false;
  m.daily = []; m.dailyDate = ''; m.dailyOpen = false;
  m.fm = []; m.played = 0;
  if (m.pool && m.pool.clear) m.pool.clear();
  minePrefetchTried.clear();
  // 二级页看的正是这个平台的某张歌单时，账号数据都清了就别停在那张空单子上：退回一级页
  if (m === S.mine && S.mineOne.open && S.mineOne.key === m.key) mineOneClose();
}
/* 状态没读到：还没读到过账号的平台先标成"状态未知"，别冒充"未登录" */
function markAllUnknown() {
  mpList().forEach(info => {
    const st = mineState(info.key);
    if (!st.account) st.unknown = true;
  });
}
/* 未登录 / 失效 / 换号时，把"属于某个账号"的那几块 DOM 也清空。
   数据体本身已经被 hidden 掉了，但读 DOM 还是能读到上个账号的歌单名和曲目，这里一并抹掉。 */
function mineClearBoundDom() {
  ['#mineLikedCards', '#mineCreated', '#mineFav', '#mineTracks', '#mineDailyList', '#mineFmList']
    .forEach(sel => { const e = $(sel); if (e) e.innerHTML = ''; });
  [['#mineCreatedN', '—'], ['#mineFavN', '—'], ['#mineDailyN', '—']]
    .forEach(([sel, v]) => { const e = $(sel); if (e) e.textContent = v; });
  ['#mineTracksMore', '#mineLikedRow', '#mineTracks'].forEach(sel => { const e = $(sel); if (e) e.classList.add('hidden'); });
}
/* status 一次带上所有平台：平台元信息（标签/角标/能力）记进 mpRaw，每个平台的登录态写回它自己那一份 */
function applyMineStatus(d) {
  const plats = (d && d.platforms) || {};
  Object.keys(plats).forEach(k => { if (plats[k] && typeof plats[k] === 'object') mpRaw.set(k, plats[k]); });
  mpList().forEach(info => {
    const p = plats[info.key] || {};
    const st = mineState(info.key);
    st.unknown = false;                       // 这一轮读到了：状态是知道的
    // 从未登录的机器后端也是 loggedIn:false，只有 savedAt>0 才是"曾经登录过" —— 别把初始态当失效
    const everLogged = (+p.savedAt > 0) || !!(st.account && st.account.logged);
    const acc = pickPlat(p, st.account, info);
    st.account = acc;
    if (acc) st.expire = false;
    else if (plats[info.key]) st.expire = everLogged;   // 曾经登录过才算"失效"
  });
  renderMineTabs();
}
/* 一个平台的账号信息：字段形状四个平台一样，昵称兜底带上平台标签 */
function pickPlat(p, old, info) {
  if (!p || !p.loggedIn) return null;
  const prev = old || {};
  const label = (info && info.label) || 'QQ 音乐';
  return {
    nickname: p.nickname || prev.nickname || (label + '用户'),
    avatar: p.avatar || p.avatarUrl || prev.avatar || '',
    uinMasked: p.uinMasked || p.uin || prev.uinMasked || '',
    vipType: (p.vipType == null ? prev.vipType : p.vipType),
    savedAt: +p.savedAt || +prev.savedAt || 0,
    logged: true,
  };
}
/* 账号状态读取失败时退避重试。单个平台资料超时、刚开机 DNS 还没起来都可能
   只持续几秒；窗口即使藏在托盘里也要能自己恢复，不能永远停在“重试读取”。
   这里只重读状态，保留登录卡片和 Retry 按钮；用户开始扫码/授权时立即取消。 */
let mineRetryTimer = 0;
let mineRetryDelay = 0;
function mineCancelStatusRetry(resetDelay) {
  if (mineRetryTimer) { clearTimeout(mineRetryTimer); mineRetryTimer = 0; }
  if (resetDelay) mineRetryDelay = 0;
}
function mineScheduleStatusRetry(delay) {
  mineCancelStatusRetry(false);
  if (!(delay > 0)) { mineRetryDelay = 0; return; }
  mineRetryDelay = delay;
  mineRetryTimer = setTimeout(() => { mineRetryTimer = 0; mineAutoRetryStatus(); }, delay);
}
async function mineAutoRetryStatus() {
  const m = S.mine;
  if (!m || !m.loadErr || m.statusBusy || m.qrLoading || m.qr || qrLive) return;
  const key = m.key, seq = ++m.reqSeq;
  m.statusBusy = true;
  try {
    await mineFetchStatus(false);
    if (m !== S.mine || m.reqSeq !== seq) {
      const cur = S.mine;
      if (cur && cur.loadErr && !cur.statusBusy) mineScheduleStatusRetry(3000);
      return;
    }
    mineCancelStatusRetry(true);
    renderMineTabs(); renderMine();
    if (m.account || mineIsCollect(key)) await loadMineLists(m);
  } catch (e) {
    if (m !== S.mine || m.reqSeq !== seq) {
      const cur = S.mine;
      if (cur && cur.loadErr && !cur.statusBusy) mineScheduleStatusRetry(3000);
      return;
    }
    if (isExpiredErr(e)) { mineCancelStatusRetry(true); mineExpired(); return; }
    m.loadErr = errText(e);
    renderMineTabs(); renderMine();
    mineScheduleStatusRetry(Math.min(30000, Math.max(3000, (mineRetryDelay || 0) * 2)));
  } finally {
    m.statusBusy = false;
  }
}
window.addEventListener('online', () => {
  const m = S.mine;
  if (m && m.loadErr && !m.statusBusy && !m.qrLoading && !m.qr && !qrLive) mineScheduleStatusRetry(250);
});
/* 拉一次全平台状态：首次进「我的」时顺带按契约定默认平台（第一个已登录的，都没有就 qq） */
async function mineFetchStatus(pickDefault) {
  const d = await post('/api/account/status');
  applyMineStatus(d);
  if (pickDefault || !S.mp) S.mp = defaultMinePlatform();
  const m = mineState(S.mp);
  m.ready = true;
  m.loadErr = '';                     // 这一轮读到了：清掉"读取失败"
  m.unknown = false;
  return m;
}
async function loadMine() {
  if (!S.mp) {                                   // 第一次进「我的」：先看全平台状态再定 tab
    $('#mineLoading').classList.remove('hidden');
    let err = null;
    try { await mineFetchStatus(true); } catch (e) { err = e; }
    if (err) {
      // 状态读不到：不硬跳 QQ（回上次记着的平台），也不画成"登录失效"——
      // 明确是登录失效才给重新登录，否则只给「读取失败，重试」。
      const saved = prefs().mine;
      S.mp = (saved && mpList().some(x => x.key === saved.p)) ? saved.p : 'qq';
      const m0 = mineState(S.mp);
      m0.ready = true;
      markAllUnknown();
      if (isExpiredErr(err)) m0.expire = true;
      else { m0.expire = false; m0.loadErr = errText(err); }
    }
    S.mine = mineState(S.mp);
    renderMineTabs();
    renderMine();
    if (S.mine.account || mineIsCollect(S.mp)) loadMineLists();
    if (S.mine.loadErr) mineScheduleStatusRetry(3000);
    return;
  }
  const m = S.mine = mineState(S.mp);
  if (m.ready) {                                 // 这个平台的状态已经清楚：直接渲染（歌单没拉过就补一下）
    renderMine();
    if ((m.account || mineIsCollect(m.key)) && !m.real && !m.listsBusy) loadMineLists();
    else if (m.account && !mineIsCollect(m.key)) {
      // 上次拉到一半就切走了：进页补一次，别让每日推荐/私人FM 一直停在占位文案
      if (mpInfo(m.key).supports.daily !== false && !m.dailyDate) {
        loadMineDaily(m).then(() => { if (m === S.mine) renderMine(); });
      }
      if (mpInfo(m.key).supports.fm !== false && !m.fm.length) loadMineFm(MINE_FM_N, m);
    }
    // 进来时手上还有一张没扫的码（上次离开这一页时轮询被收掉了）：重新取一张，别拿旧倒计时糊弄。
    // 已经有活在跑的这一组就别再插一脚（那会把刚取到的码作废成"刷新中"）。
    else if (!qrLive && m.qr && m.qr.web) {
      // 离开页面已关闭官方窗口任务；回来时显示可重新打开的初始态，不展示过期的等待。
      m.qr = null; m.qrLoading = false; m.qrPulling = false; m.qrNetFails = 0;
      renderMine();
    }
    else if (!qrLive && !m.account && !mineIsCollect(m.key) && m.qr && !m.qrExpired && !m.qrFail
      && mpInfo(m.key).supports.qr !== false) {
      mineStartQr();
    }
    return;
  }
  $('#mineLoading').classList.remove('hidden');
  mineCancelStatusRetry(true);
  let err = null;
  try { await mineFetchStatus(false); } catch (e) { err = e; }
  m.ready = true;
  if (err) {
    markAllUnknown();
    if (isExpiredErr(err)) m.expire = true;                    // 明确的失效
    else { m.expire = false; m.loadErr = errText(err); }       // 只是没读到
    if (m.loadErr) mineScheduleStatusRetry(3000);
  }
  renderMineTabs();
  renderMine();
  if (m.account || mineIsCollect(m.key)) loadMineLists();
}
/* 任何一个接口回 "没登录" 都从这里走：页内直接变成重新登录，不静默失败 */
function mineExpired() {
  const m = S.mine;
  if (!m) return;
  mineCancelStatusRetry(true);
  stopQrPoll();
  m.expire = true;
  m.loadErr = ''; m.unknown = false;
  m.qr = null; m.qrEnd = 0; m.qrExpired = false; m.qrFail = false;
  mineResetData(m);
  renderMineTabs();
  renderMine();
  toast(`${mpInfo(m.key).label}登录已失效，重新登录一次`);
}

/* ---- 账号状态 / 歌单 ---- */
async function loadMineLists(target) {
  const m = target || S.mine;
  if (!m) return;
  const collect = mineIsCollect(m.key);              // collect 模式免登录，永远不进"失效"分支
  if (!m.account && !collect) { m.expire = true; if (m === S.mine) renderMine(); return; }
  if (m.listsBusy) return;
  m.listsBusy = true;
  try {
    const d = await post(acct(m.key, 'playlists'));
    if (!collect && (d.loggedIn === false || d.state === 'expired')) { if (m === S.mine) mineExpired(); return; }
    const created = Array.isArray(d.created) ? d.created : [];
    const fav = Array.isArray(d.fav) ? d.fav : [];
    const liked = (d.liked && typeof d.liked === 'object') ? d.liked : null;
    const first = !m.real;
    m.real = [created.map(x => x.id).join(','), fav.map(x => x.id).join(','), liked ? (liked.dirid || 0) : -1].join('|');
    m.created = created;
    m.fav = fav;
    m.liked = liked;
    // 每日推荐 / 私人FM 按平台能力拉：不支持的整段不显示，也别白打接口
    if (first && !collect && mpInfo(m.key).supports.daily !== false) await loadMineDaily(m);
    if (!collect && mpInfo(m.key).supports.fm !== false && !m.fm.length) loadMineFm(MINE_FM_N, m);  // 进页自动拉一批, 不 await
    if (m === S.mine) renderMine();
  } catch (err) {
    if (m === S.mine) { toast('歌单读取失败: ' + err.message); renderMine(); }
  } finally {
    m.listsBusy = false;
  }
}
/* 歌单曲目 / 每日推荐 / 私人FM 都是同一份曲目形状 */
async function mineFetchTracks(path, body, p) {
  const collect = mineIsCollect(p);
  try {
    const d = await post(path, body || {});
    if (!collect && (d.loggedIn === false || d.state === 'expired')) {
      throw Object.assign(new Error('expired'), { expired: true });
    }
    return {
      tracks: Array.isArray(d.tracks) ? d.tracks : [],
      total: d.total || 0, name: d.name || '',
    };
  } catch (err) {
    // 契约: 未登录时数据接口回 401 {loggedIn:false} —— 和 body 里写着"没登录"一样按失效处理
    if (err && !collect && !err.expired && (err.status === 401 || /还没登录/.test(err.message || ''))) err.expired = true;
    throw err;
  }
}
async function loadMineDaily(target) {
  const m = target || S.mine;
  if (!m) return;
  try {
    const d = await post(acct(m.key, 'daily'));
    if (d.loggedIn === false || d.state === 'expired') { if (m === S.mine) mineExpired(); return; }
    const tracks = Array.isArray(d.tracks) ? d.tracks : [];
    tracks.forEach(t => { if (!t.sig) t.sig = mineSig(t); });
    m.daily = tracks;
    m.dailyDate = d.date || '';
    minePoolAdd(m, tracks);
  } catch (err) {
    if (err.expired && m === S.mine) mineExpired();
  }
}

/* ---- 渲染 ---- */
/* ===== collect 模式（免登录·歌单索引）：酷我网页版没有账号体系 ===== */
/* 硬要求：酷我 tab 上「登录相关的东西一个都不留」——不是 display:none，是压根不挂在 DOM 里。
   做法是把整块节点摘下来（引用和事件监听都留在内存里），切到账号平台时再原样挂回去。 */
const mineParked = {};
function mineParkedEl(id) {
  if (!mineParked[id]) { const n = document.getElementById(id); if (!n) return null; mineParked[id] = n; }
  return mineParked[id];
}
function mineMount(id, show, anchorId) {           // show=true 挂回 anchor 之前, false 从 DOM 摘掉
  const n = mineParkedEl(id);
  const anchor = anchorId ? document.getElementById(anchorId) : null;
  const host = anchor ? anchor.parentElement : null;
  if (!n || !host) return n;
  if (show) { if (!n.isConnected) host.insertBefore(n, anchor); }
  else if (n.isConnected) n.remove();
  return n;
}
function mineMountAccount(show) {                  // 账号卡（连「退出登录」一起）是 #mineBody 的第一个孩子
  const n = mineParkedEl('mineAccount');
  const body = document.getElementById('mineBody');
  if (!n || !body) return n;
  if (show) { if (!n.isConnected) body.insertBefore(n, body.firstChild); }
  else if (n.isConnected) n.remove();
  return n;
}
const mineCreatedSec = () => { const e = $('#mineCreated'); return e && e.closest('.mine-sec'); };
const mineFavSec = () => { const e = $('#mineFav'); return e && e.closest('.mine-sec'); };
const mineLikedSec = () => { const e = $('#mineLikedCards'); return e && e.closest('.mine-sec'); };
/* 只改标题里的那段文字，别把 <span id="mineCreatedN"> 这些计数/说明节点一起冲掉 */
function setBlockTitle(sec, text) {
  const t = sec && sec.querySelector('.block-title');
  if (!t) return;
  for (const n of t.childNodes) if (n.nodeType === 3 && n.nodeValue.trim()) { if (n.nodeValue !== text) n.nodeValue = text; return; }
  t.insertBefore(document.createTextNode(text), t.firstChild);
}
/* collect 模式就一句话说明（文案用后端给的 cookieHint，别自己编） */
function ensureCollectNote() {
  let note = $('#mineCollectNote');
  if (note) return note;
  const body = $('#mineBody');
  if (!body) return null;
  note = document.createElement('div');
  note.id = 'mineCollectNote';
  note.className = 'muted mine-note hidden';
  body.insertBefore(note, body.firstChild);
  return note;
}
/* 按平台模式收尾：酷我(collect) 只剩「推荐歌单」+ 曲目展开，登录/账号/个人喜欢/创建/退出一律不出现。
   分类条自己的显隐与选中交给 renderMinePlTabs，这里只管文案和 capability 收口。 */
function paintMineMode(info) {
  const collect = info.mode === 'collect';
  const note = ensureCollectNote();
  if (note) {
    note.textContent = info.cookieHint || '这个平台没有账号体系，这里放的是官方推荐歌单，点开就能听。';
    note.classList.toggle('hidden', !collect);
  }
  // 「我创建的」在 collect 模式没有数据来源（后端恒给空）：收掉这一类的入口与视图
  paintMinePlTabLabels(info);
  const fEmpty = $('#mineFavEmpty');
  if (fEmpty) fEmpty.textContent = collect ? '酷我推荐暂时没取到。' : '这个账号还没有收藏的歌单。';
  const dsec = $('#mineDailySec'); if (dsec) dsec.classList.toggle('hidden', collect || info.supports.daily === false);
  const fsec = $('#mineFmSec'); if (fsec) fsec.classList.toggle('hidden', collect || info.supports.fm === false);
  // 「我喜欢的音乐」整块收掉（曲目列表已经不在这页了，它在二级页 #view-mineone 里）
  const lsec = mineLikedSec();
  if (lsec) { const t = lsec.querySelector('.block-title'); if (t) t.style.display = collect ? 'none' : ''; }
  const lcards = $('#mineLikedCards'); if (lcards) lcards.classList.toggle('hidden', collect);
  if (collect) { const lrow = $('#mineLikedRow'); if (lrow) lrow.classList.add('hidden'); }
  // 账号卡（含「退出登录」）不在这里处理：collect 时 renderMine 已经把它整个摘出 DOM 了
}
/* 平台切换条：顺序固定 qq → netease → kugou → kuwo。
   每颗都写出「当前」(选中的那颗) 与「已登录/未登录/免登录」(文字)，小圆点只当辅助标记 ——
   状态不能只靠颜色区分。 */
function renderMineTabs() {
  const box = $('#mineTabs');
  if (!box) return;
  const list = mpList();
  const sig = list.map(x => x.key + ':' + x.label + ':' + x.mark).join('|');
  if (box.dataset.sig !== sig) {                 // 标签变了才重建，平时只改状态，别把动效打碎
    box.innerHTML = list.map(x => `<button class="mine-tab" type="button" data-p="${esc(x.key)}" role="tab" aria-selected="false">` +
      `<i class="mt-dot" aria-hidden="true"></i><span class="mt-txt">` +
      `<span class="mt-lbl">${esc(x.label)}</span><span class="mt-state"></span></span></button>`).join('');
    box.dataset.sig = sig;
    box.querySelectorAll('.mine-tab').forEach(b => b.onclick = () => switchMinePlatform(b.dataset.p));
  }
  box.querySelectorAll('.mine-tab').forEach(b => {
    const p = b.dataset.p, st = S.mpStates[p], on = p === S.mp, logged = !!(st && st.account);
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
    const pi = mpInfo(p);
    const collect = pi.mode === 'collect';
    b.title = `${pi.label} · ${collect ? '免登录（官方推荐歌单）' : (logged ? '已登录' : '未登录')}`;
    const dot = b.querySelector('.mt-dot');
    if (dot) dot.classList.toggle('on', logged);
    const stx = b.querySelector('.mt-state');
    // 状态没读到过时写「状态未知」——不能拿"未登录"冒充一个我们并没查证过的结论
    if (stx) stx.textContent = (on ? '当前 · ' : '') +
      (collect ? '免登录' : (logged ? '已登录' : (st && st.unknown ? '状态未知' : '未登录')));
  });
}

/* 只改元素开头那段文字，保住里面的计数节点（#mineCreatedN / #mineFavN） */
function setLeadText(el, text) {
  if (!el) return;
  for (const n of el.childNodes) if (n.nodeType === 3 && n.nodeValue.trim()) { if (n.nodeValue !== text) n.nodeValue = text; return; }
  el.insertBefore(document.createTextNode(text), el.firstChild);
}
/* 内容入口：按平台模式与能力给出口子；collect（酷我）只留推荐歌单 */
function mineEnts(info) {
  const collect = info.mode === 'collect';
  const out = [{ k: 'pl', label: collect ? '推荐歌单' : '我的歌单' }];
  if (!collect && info.supports.daily !== false) out.push({ k: 'daily', label: '每日推荐' });
  if (!collect && info.supports.fm !== false) out.push({ k: 'fm', label: '私人FM' });
  return out;
}
/* 第三行的入口条 + 「只展开一个内容区」。可用项变了才重建按钮，所以反复切换不会重复绑事件 */
function renderMineEntr(info) {
  const m = S.mine, box = $('#mineEntr');
  if (!m || !box) return;
  const list = mineEnts(info);
  const sig = list.map(x => x.k + ':' + x.label).join('|');
  if (box.dataset.sig !== sig) {
    box.innerHTML = list.map(x => `<button class="me-btn" type="button" role="tab" data-ent="${esc(x.k)}">${esc(x.label)}</button>`).join('');
    box.dataset.sig = sig;
    box.querySelectorAll('.me-btn').forEach(b => b.onclick = () => mineSetEnt(b.dataset.ent));
  }
  if (!list.some(x => x.k === m.ent)) m.ent = list[0].k;    // 选中的入口这个平台没有 → 回第一个可用的
  box.querySelectorAll('.me-btn').forEach(b => {
    const on = b.dataset.ent === m.ent;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  ['pl', 'daily', 'fm'].forEach(k => {
    const pane = $('#minePane' + k.charAt(0).toUpperCase() + k.slice(1));
    if (pane) pane.classList.toggle('hidden', k !== m.ent);
  });
}
/* 换内容入口：只动显示，不碰播放队列 */
function mineSetEnt(k) {
  const m = S.mine;
  if (!m || !k || k === m.ent) return;
  m.ent = k;
  renderMine();
  lgSync();
}
/* 歌单分类那两颗按钮的文字跟着平台模式走（collect 只剩「推荐歌单」） */
function paintMinePlTabLabels(info) {
  const collect = info.mode === 'collect';
  const c = $('#minePlTabCreated'), f = $('#minePlTabFav'), bar = $('#minePlTabs');
  if (c) c.classList.toggle('hidden', collect);
  if (f) setLeadText(f, collect ? '推荐歌单' : '我收藏的');
  if (bar) bar.classList.toggle('hidden', collect);          // 只剩一类，分类条没意义
}
/* 歌单区在看哪一类：每平台各记一份；首次进入若创建为空且收藏非空就直接给收藏，
   用户自己点过之后 plTabManual=true，之后一律照用户的选择，不再自动跳。 */
function renderMinePlTabs() {
  const m = S.mine;
  if (!m) return;
  const info = mpInfo(m.key || S.mp);
  const collect = info.mode === 'collect';
  paintMinePlTabLabels(info);
  if (collect) m.plTab = 'fav';
  else if (!m.plTabManual) m.plTab = (!m.created.length && m.fav.length) ? 'fav' : 'created';
  else if (m.plTab !== 'created' && m.plTab !== 'fav') m.plTab = 'created';
  const showCreated = !collect && m.plTab === 'created';
  const vc = $('#minePlViewCreated'), vf = $('#minePlViewFav');
  if (vc) vc.classList.toggle('hidden', !showCreated);
  if (vf) vf.classList.toggle('hidden', showCreated);
  const c = $('#minePlTabCreated'), f = $('#minePlTabFav');
  if (c) { c.classList.toggle('on', showCreated); c.setAttribute('aria-selected', showCreated ? 'true' : 'false'); }
  if (f) { f.classList.toggle('on', !showCreated); f.setAttribute('aria-selected', showCreated ? 'false' : 'true'); }
}
function mineSetPlTab(k) {
  const m = S.mine;
  if (!m || k === m.plTab) return;
  m.plTab = k; m.plTabManual = true;      // 手动选过 → 不再自动跳
  renderMinePlTabs();
  lgSync();
}
/* 切平台：换一份状态 → 重渲染 → 这个平台还没对齐过服务端状态就按需拉一次。
   走的时候把旧平台那一摊全作废：定时器 + 在飞请求 + 序号，连它自己的歌单加载/退出结果
   回来也认不出自己了（模块级的 cookieBusy 例外，那个必须解掉，否则新平台登不进去）。 */
function switchMinePlatform(p) {
  if (!p || p === S.mp || !mpList().some(x => x.key === p)) return;
  stopQrPoll();
  closeMineMenu();
  const old = S.mine;
  if (old) {
    old.reqSeq++;                                              // 旧平台没做完的登录类请求一律作废
    old.qr = null; old.qrEnd = 0; old.qrExpired = false; old.qrFail = false;
    old.qrLoading = false; old.qrPulling = false; old.qrNetFails = 0;
  }
  const ta = $('#mineCookieText'); if (ta) ta.value = '';      // 别把上一个平台的 Cookie 发到别的平台去
  clearCookieErr();
  if (S.mineOne.open) mineOneClose({ restore: false });   // 详情页是"某个平台的某张歌单"：换平台就退出它
  S.mineBack = null;                                      // 一级页的现场也跟着作废：新平台不该继承旧位置
  S.mp = p;
  S.mine = mineState(p);
  loginSay(S.mine, '');                                        // 新平台的登录卡不带着旧平台的错误文案
  renderMineTabs();
  renderMine();
  loadMine();
  // 换了平台就是换了一份列表：位置回到顶部（旧平台的滚动位置留着只会让人以为没切过去）
  const box = mineScrollBox(); if (box) box.scrollTop = 0;
  lgSync();
}
/* 登录卡换皮 + 按能力隐藏整段（每日推荐 / 私人FM 看 supports，扫码按钮在登录卡里处理） */
function paintMineSkin(info) {
  const mark = $('#mineMark'); if (mark) mark.textContent = info.mark;
  const lab = $('#mineLoginLabel'); if (lab) lab.textContent = info.label;
  const card = $('#mineLogin'); if (card) card.dataset.p = info.key;      // 角标底色跟着平台走
  const dsec = $('#mineDailySec'); if (dsec) dsec.classList.toggle('hidden', info.supports.daily === false);
  const fsec = $('#mineFmSec'); if (fsec) fsec.classList.toggle('hidden', info.supports.fm === false);
  const qrBox = $('#mineQrBody'); if (qrBox) qrBox.setAttribute('aria-label', info.label + '登录二维码');
  const qrImg = $('#mineQrImg'); if (qrImg) qrImg.alt = info.label + '登录二维码';
  const ta = $('#mineCookieText');
  if (ta) { ta.placeholder = info.cookieHint; ta.setAttribute('aria-label', info.label + ' Cookie'); }
  const how = $('#mineCookieHow'); if (how) how.textContent = info.cookieHow;
}
function renderMine() {
  const m = S.mine;
  if (!m) return;
  const info = mpInfo(m.key || S.mp);
  const collect = info.mode === 'collect';
  renderMineTabs();
  // collect 平台：登录卡 + 账号卡（退出登录在里面）整个从 DOM 里摘掉，别只是藏起来
  const login = mineMount('mineLogin', !collect, 'mineBody');
  mineMountAccount(!collect);
  paintMineSkin(info);
  renderMineEntr(info);          // 第三行的入口条（能力决定有几颗；选中项失效会自己回落到第一个）
  $('#mineLoading').classList.add('hidden');
  const body = $('#mineBody');
  // collect 模式免登录：不收登录卡，直接把数据体当"已登录"渲染（退出登录也没有）
  const needLogin = !collect && (!!m.expire || !m.account);
  if (login) login.classList.toggle('hidden', !needLogin);
  body.classList.toggle('hidden', needLogin);
  if (needLogin) { mineClearBoundDom(); renderMineLogin(m, info); return; }
  // 已经登上了：登录卡那一摊的提示不许留字（卡片是收着的，但 DOM 里别留上一个账号/上一个平台的错误）
  loginSay(m, '');
  m.qrFail = false; m.qrNetFails = 0;

  const a = m.account;
  if (a) {
    const ava = $('#mineAva');
    ava.style.backgroundImage = a.avatar ? `url("${a.avatar}")` : '';
    ava.textContent = a.avatar ? '' : '♪';
    $('#mineNick').textContent = a.nickname || (info.label + '用户');
    const tags = [];
    if (a.uinMasked) tags.push(info.mark + ' ' + a.uinMasked);
    tags.push(a.vipType ? (typeof a.vipType === 'string' ? a.vipType : 'VIP') : '普通账号');
    $('#mineSub').textContent = tags.join(' · ');
  }

  renderMineCards($('#mineCreated'), $('#mineCreatedEmpty'), m.created, 'created');
  $('#mineCreatedN').textContent = m.created.length ? `${m.created.length} 张` : '—';
  renderMineCards($('#mineFav'), $('#mineFavEmpty'), m.fav, 'fav');
  $('#mineFavN').textContent = m.fav.length ? `${m.fav.length} 张` : '—';
  renderMinePlTabs();            // 分类：每平台各记一份；首次「创建空 + 收藏非空」直接给收藏

  if (m.liked) {
    const lk = m.liked;
    $('#mineLikedCards').innerHTML = `
      <div class="card glass mine-like">
        <div class="mine-like-cover">${lk.cover ? '' : '♥'}</div>
        <div class="mine-like-main">
          <h3>${esc(lk.name || '我喜欢的音乐')}</h3>
          <p class="muted">${lk.trackCount == null ? '—' : lk.trackCount + ' 首'} · 手机上点过心的都在这儿</p>
        </div>
      </div>`;
    const lkCv = $('#mineLikedCards .mine-like-cover');
    if (lkCv && lk.cover) lkCv.style.backgroundImage = `url("${lk.cover}")`;
    // 封面/标题本身也是入口：点一下进二级页看曲目（只浏览，不动正在播放的音乐）
    const lkCard = $('#mineLikedCards .mine-like');
    if (lkCard) {
      lkCard.onclick = () => openMineOne('liked', S.mine.liked || lk);
      lkCard.title = '点开看曲目';
    }
  } else {
    $('#mineLikedCards').innerHTML = '<div class="card glass"><h3>我喜欢的音乐</h3><p class="muted">这个账号下没读到「我喜欢」。</p></div>';
  }

  // 曲目列表不在这页了：唯一的 #mineTracks / #mineTracksMore 已经搬到二级页 #view-mineone。
  // 这一页只渲染"入口"，点开去详情看曲目（状态仍是同一份 m.dir*，详情由 renderMineOne() 画）。
  if (m.liked) {
    $('#mineLikedInfo').textContent = `共 ${m.liked.trackCount == null ? '—' : m.liked.trackCount} 首`;
    $('#mineLikedRow').classList.remove('hidden');
  } else {
    $('#mineLikedRow').classList.add('hidden');
  }
  $('#mineLikedOpen').textContent = '查看歌单';

  renderMineDaily();
  renderMineFm();
  paintMineMode(info);       // 放在最后：collect 的标题/区块/输入行要盖住上面这些默认渲染
  // 从二级页回来时如果数据是"现补拉"的：卡片现在才长出来，位置与焦点补放一次。
  // 只在刚回来那 3 秒内、且用户还在这一页时才补（免得把用户自己刚滚到的位置又拽回去）。
  const b = S.mineBack;
  if (b && b.applyOnRender && S.view === 'mine' && Date.now() - b.at < 3000) {
    b.applyOnRender = false;
    mineApplyScrollFocus(b, 0);
  }
}
/* ============================================================
   平台音乐：一级页的"现场"（下钻前记下来，返回时放回去）
   记的全是稳定标识 —— 平台 key、会话版本、分类、滚动容器的 scrollTop、来源歌单的 kind+id、
   焦点控件的 id / 卡片标识。卡片节点每次 renderMineCards 都会重建，所以不能记旧 DOM 引用；
   找不回来就只停在原分类，绝不顺手打开第一张歌单。
   ============================================================ */
/* 这一份账号会话的稳定标识：退出、换号、重新登录都会变（免登录平台固定 'collect'） */
function mineSessionOf(m) {
  if (!m) return '';
  if (!m.account) return mineIsCollect(m.key) ? 'collect' : '';
  const a = m.account;
  return [a.uinMasked || '', a.nickname || '', a.avatar || '', a.vipType || ''].join('|');
}
function mineScrollBox() { return $('#view-mine'); }   // 真在滚的是 .view 自己（overflow-y: auto）
/* 控件 → 稳定标识：id 优先，卡片用 类别+id，平台标签用平台 key */
function mineFocusIdOf(el) {
  if (!el || el === document.body || el === document.documentElement) return '';
  if (el.id) return '#' + el.id;
  const card = el.closest ? el.closest('#view-mine [data-id][data-kind]') : null;
  if (card) return 'card:' + card.dataset.kind + ':' + card.dataset.id;
  if (el.dataset && el.dataset.p) return 'plat:' + el.dataset.p;
  return '';
}
/* 稳定标识 → 节点（重建过的 DOM 也能找回来）；找不回来给 null */
function mineFocusEl(id) {
  if (!id) return null;
  try {
    if (id.charAt(0) === '#') return document.getElementById(id.slice(1));
    const parts = id.split(':');
    if (parts[0] === 'plat') return $('#mineTabs .mine-tab[data-p="' + parts[1] + '"]');
    if (parts[0] === 'card') {
      const box = parts[1] === 'created' ? $('#mineCreated') : (parts[1] === 'fav' ? $('#mineFav') : null);
      if (!box) return null;
      for (const c of box.children) if (String(c.dataset.id) === String(parts[2])) return c;
    }
  } catch (e) { }
  return null;
}
/* 离开一级页之前：把现场记成一份标识 */
function mineLeaveMemo(kind, id) {
  const m = S.mine, box = mineScrollBox();
  S.mineBack = {
    key: m ? m.key : '', sess: mineSessionOf(m), plTab: m ? m.plTab : '',
    scrollTop: box ? box.scrollTop : 0,
    kind: kind || '', id: id == null ? '' : String(id),
    focusId: mineFocusIdOf(document.activeElement),
    restore: true, applyOnRender: false, at: Date.now(),
  };
  return S.mineBack;
}
/* 返回之后放回现场（一次性）。顺序：认平台与会话 → 分类与数据 → 布局 → 滚动 → 焦点 */
function mineRestoreView() {
  const b = S.mineBack, m = S.mine;
  if (!b || !b.restore || !m) return false;
  if (S.view !== 'mine') return false;               // 用户已经跑到别的页面：迟到的返回不许把人拉回来
  if (m.key !== b.key) { b.restore = false; return false; }   // 换平台了：这份现场作废
  b.restore = false;
  if (mineSessionOf(m) !== b.sess) return false;     // 退出 / 换号：绝不恢复旧账号的现场
  if (!mineIsCollect(m.key) && (b.plTab === 'created' || b.plTab === 'fav')) {
    m.plTab = b.plTab;                               // ① 分类先回来（手动定位过，不再自动跳）
    m.plTabManual = true;
  }
  renderMinePlTabs();
  // ② 数据不在手上（刚重登/换号清过）：补拉一次；等它渲染完再由 renderMine 收尾对齐
  if ((m.account || mineIsCollect(m.key)) && !m.listsBusy
    && !(m.plTab === 'fav' ? m.fav.length : m.created.length)) {
    b.applyOnRender = true;
    loadMineLists(m);
  }
  mineApplyScrollFocus(b, 0);                        // ③ 布局 → 滚动 → 焦点
  return true;
}
/* 放滚动与焦点：列表还没长到位就下一帧再试（最多 8 帧；窗口变窄时自然收敛到能滚的极限） */
function mineApplyScrollFocus(b, tries) {
  const box = mineScrollBox();
  if (!box) return;
  if (tries < 8 && box.scrollHeight - box.clientHeight + 4 < b.scrollTop) {
    requestAnimationFrame(() => mineApplyScrollFocus(b, tries + 1));
    return;
  }
  box.scrollTop = b.scrollTop;
  // 焦点给回"刚才那个控件"；它是重建出来的，只能按标识找。找不到就退到刚才点的那张卡，
  // 还不存在就什么都不点 —— 既不碰列表状态，也不打开歌单。
  const el = mineFocusEl(b.focusId) || mineFocusEl('card:' + b.kind + ':' + b.id);
  if (el && typeof el.focus === 'function') {
    try { el.focus({ preventScroll: true }); }       // 不让浏览器自己再滚一次
    catch (e) { try { el.focus(); } catch (e2) { } }
  }
}
/* 从二级页回来：返回键 / 点已经高亮的「平台音乐」/ 没有上层弹层时的 Esc 都走这里 */
function mineReturn() {
  if (!S.mineOne.open) return false;
  return mineOneClose();                             // true = 真的从二级页退回来了
}

/* ============================================================
   平台歌单详情（二级页 #view-mineone）
   一级页（#view-mine）只负责"选"：点卡片/封面/标题/「查看歌单」都进这里；
   这一页只负责"看"：头部（平台 + 来源 / 歌单名 / 作者 / 曲数 / 播放全部）+ 曲目 + 加载更多。
   曲目状态沿用 S.mine.dir*（和一级页共用一份），所以不产生第二套数据源；
   平台数据一律走原来的账号接口 acct(m.key, 'tracks')，绝不碰本机歌单 /api/pl/*。
   ============================================================ */
const MINEONE_BACK_SRC = { liked: '我喜欢的音乐', created: '我创建的', fav: '我收藏的' };
/* 详情页要用的那张歌单的元信息：名字/作者/曲数在打开时记下来，之后接口只补曲目 */
function mineOneMeta() {
  const one = S.mineOne, m = S.mine;
  const collect = mpInfo((m && m.key) || one.key).mode === 'collect';
  return {
    name: one.name || '歌单',
    kind: one.kind,
    // 免登录平台（酷我）那一列是官方推荐歌单，不能写成「我收藏的」
    source: collect ? '官方推荐' : (MINEONE_BACK_SRC[one.kind] || '平台歌单'),
    label: mpInfo((m && m.key) || one.key).label,
  };
}
/* 头部封面：能用第一首曲目的封面就用，没有就退回 ♪（和本机歌单详情一个观感） */
function mineOnePaintCover() {
  const m = S.mine, one = S.mineOne;
  const box = $('#mineoneCover'); if (!box) return;
  const list = (m && one.kind === m.dir) ? m.dirTracks : [];
  const cover = (one.cover || (list[0] || {}).cover || '');
  box.style.backgroundImage = cover ? `url("${cover}")` : '';
  box.textContent = cover ? '' : '♪';
}
function renderMineOne() {
  const m = S.mine, one = S.mineOne;
  const meta = mineOneMeta();
  $('#mineoneKind').textContent = `${meta.label} · ${meta.source}`;
  $('#mineoneName').textContent = meta.name;
  $('#mineoneName').title = meta.name;
  const list = (m && one.kind === m.dir) ? m.dirTracks : [];
  const total = m && one.kind === m.dir && m.dirTotal ? m.dirTotal : (one.total || 0);
  const bits = [];
  if (one.creator) bits.push('作者：' + one.creator);
  bits.push(total ? `共 ${total} 首` : (one.total ? `共 ${one.total} 首` : '曲数未知'));
  if (total && list.length && list.length < total) bits.push(`已显示 ${list.length} 首`);
  $('#mineoneSub').textContent = bits.join(' · ');
  mineOnePaintCover();
  renderMineRows($('#mineTracks'), list);
  const busy = !!(m && one.kind === m.dir && m.loadingDir);
  $('#mineTracks').classList.toggle('hidden', !list.length);
  $('#mineTracksMore').classList.toggle('hidden', !(m && one.kind === m.dir && m.dirMore));
  // 状态区：加载中 / 出错 / 空歌单，三选一；有曲目时收起来
  const st = $('#mineoneState');
  const msg = one.err ? one.err
    : busy && !list.length ? '正在读取曲目…'
      : (list.length ? '' : '这张歌单里没读到曲目。');
  st.textContent = msg || '';
  st.classList.toggle('hidden', !msg);
  lgSync();
}
/* 打开详情：先记目标 → 立刻切页并把标题/加载提示画出来 → 再等接口（不让人对着空页发呆） */
function openMineOne(kind, l) {
  const m = S.mine;
  if (!m || !m.account && !mineIsCollect(m.key)) { toast('先登录这个平台才能看歌单'); return; }
  l = l || {};
  mineLeaveMemo(kind, l.id);    // 走之前先把一级页的现场记下来（稳定标识，不记节点）
  const name = kind === 'liked' ? (l.name || '我喜欢的音乐') : (l.name || '未命名歌单');
  S.mineOne = {
    open: true, key: m.key, kind, id: l.id == null ? '' : l.id,
    name, creator: l.creator || '', total: l.trackCount || 0,
    dirid: l.dirid || (kind === 'liked' ? 201 : (kind === 'fav' ? 2 : 1)),
    source: MINEONE_BACK_SRC[kind] || '平台歌单', cover: l.cover || '', err: '',
  };
  m.dir = ''; m.dirId = ''; m.dirTracks = []; m.dirTotal = S.mineOne.total; m.dirMore = false;
  showView('mineone');          // 先换页：标题与"正在读取曲目…"立刻可见
  $('#view-mineone').scrollTop = 0;   // 新详情从顶部开始（二级页容器是复用的）
  renderMineOne();
  mineLoadOne(true).catch(() => { });
}
/* 拉一页曲目（reset=false 就是「加载更多」） */
async function mineLoadOne(reset) {
  const m = S.mine, one = S.mineOne;
  if (!m || !one.open || one.key !== m.key) return;
  if (!reset && (m.dir !== one.kind || m.loadingDir)) return;
  const kind = one.kind;
  const offset = reset ? 0 : m.dirTracks.length;
  const dirid = kind === 'liked' ? (one.dirid || 201) : (kind === 'fav' ? 2 : 1);
  const id = kind === 'liked' ? (one.id || 0) : one.id;
  m.dir = kind; m.dirId = one.id; m.loadingDir = true;
  if (reset) { m.dirTracks = []; m.dirMore = false; one.err = ''; }
  if (S.view === 'mineone') renderMineOne();
  try {
    const r = await mineFetchTracks(acct(m.key, 'tracks'), { id: id == null ? '' : id, dirid, offset, limit: MINE_PAGE }, m.key);
    if (!one.open || one.key !== m.key || one.kind !== kind) return;     // 期间返回了/换平台了/又点了别的歌单
    r.tracks.forEach(t => { if (!t.sig) t.sig = mineSig(t); });
    minePoolAdd(m, r.tracks);
    m.dirTracks = reset ? r.tracks : m.dirTracks.concat(r.tracks);
    m.dirTotal = r.total || m.dirTracks.length;
    m.dirMore = m.dirTracks.length < (r.total || m.dirTracks.length);
    saveMinePref({ p: m.key, dirId: one.id, dirKind: kind, dirName: one.name });   // 下次进来还能认出这张
  } catch (err) {
    if (!one.open || one.key !== m.key) return;
    if (err.expired) { if (m === S.mine) mineExpired(); return; }
    one.err = '这张歌单读不出来：' + errText(err);
    toast('这张歌单读不出来: ' + (err.message || '读取失败'));
  } finally {
    if (one.open && one.key === m.key && one.kind === kind) {
      m.loadingDir = false;
      if (S.view === 'mineone') { renderMineOne(); mineResolve(); }
    }
  }
}
/* 关掉二级页上下文。默认顺手把一级页的现场放回去（restore:false 用于换平台/换号这类
   "现场已经不成立"的场合）。返回 true = 用户确实是从二级页退回来的。 */
function mineOneClose(opts) {
  const o = opts || {};
  const wasHere = S.view === 'mineone';
  S.mineOne.open = false;
  if (wasHere) showView('mine');                 // 进是 down、返是 up，方向交给 showView，不动效重来一遍
  if (o.restore !== false) mineRestoreView();    // 分类/数据/滚动/焦点；不在 mine 页时它自己会放弃
  return wasHere;
}
$('#mineoneBack').onclick = () => mineReturn();
$('#mineonePlay').onclick = () => {
  const one = S.mineOne, m = S.mine;
  if (!m || !one.open) return;
  // 只发起播放：不切页、不改"当前在看哪张"（kind/id 用打开时记下来的那份）
  minePlayAll(one.kind, { id: one.id, name: one.name, trackCount: one.total, dirid: one.dirid });
};
/* 「加载更多」：仍然拉平台曲目，接着追加到同一份 m.dirTracks 上 */
$('#mineTracksMore').onclick = () => mineLoadOne(false).catch(() => { });
function renderMineLogin(m, info) {
  info = info || mpInfo(m.key);
  const box = $('#mineQrBody'), btn = $('#mineQrBtn'), rf = $('#mineQrRefresh'), cn = $('#mineQrCancel');
  const v = (id) => document.getElementById(id);
  const canQr = info.supports.qr !== false;
  const webQr = !!(m.qr && m.qr.web);
  const canWeb = m.key === 'qq';
  const webBtn = v('mineWebLoginBtn');
  box.classList.toggle('hidden', !m.qr);
  const qrBox = box.querySelector('.ml-qr-box');
  if (qrBox) qrBox.classList.toggle('web', webQr);
  btn.classList.toggle('hidden', !!m.qr || !canQr);       // 不支持扫码的平台不给这个按钮，只留 Cookie 入口
  btn.classList.toggle('ghost', canWeb);
  btn.textContent = canWeb ? '旧版扫码（备用）' : (m.expire ? '重新扫码登录' : '扫码登录');
  if (webBtn) {
    webBtn.classList.toggle('hidden', !canWeb || !!m.qr || !canQr);
    webBtn.textContent = m.expire ? '重新授权官方网页' : '官方网页授权（推荐）';
  }
  rf.classList.toggle('hidden', !(m.qrExpired || m.qrFail));   // 出错就给「刷新二维码」当重试（码还没拿到时也在）
  rf.textContent = canWeb ? '重新打开官方窗口' : '刷新二维码';
  // 「取消登录」只在真有一轮在跑的时候给：等扫码 / 已扫码才取消得动，
  // 过期或失败的那一轮已经结束了，这时候摆一个"取消"只会让人以为还有东西挂在天上
  if (cn) cn.classList.toggle('hidden', !canQr || !(m.qrLoading || (m.qr && !m.qrExpired && !m.qrFail)));
  // Cookie 兜底入口：二维码拿出来之后收起来；不支持扫码的平台直接摊开（它就是唯一方式，别逼人多点一下）
  const ck = $('#mineCookie');
  ck.classList.toggle('hidden', !!m.qr);
  if (m.qr) openCookie(false);
  else if (!canQr) openCookie(true);
  // 折叠条文案：不支持扫码时它就是唯一入口
  const fold = $('#mineCookieFold');
  if (fold) fold.innerHTML = esc(canQr ? '扫码登录不成功？用 Cookie 登录' : '这个平台只能用 Cookie 登录') +
    '<span class="ml-caret" aria-hidden="true">▾</span>';
  clearCookieErr();
  // 账号状态没读到 ≠ 登录失效：给「重试读取」，也保留扫码 / 网页授权 / Cookie。
  // 状态接口失败往往只是网络或某一个平台超时，不能因此把登录入口一起藏掉。
  const retry = v('mineLoginRetry');
  if (retry) retry.classList.toggle('hidden', !m.loadErr);
  const hint = $('#mineLoginHint');
  // 容器外那行只在真的有当前错误时留字，其他情况一律清掉（否则会把上一个平台的错误文案带过来）
  const hasErr = !!m.loadErr || !!m.qrFail || (m.qrNetFails || 0) >= 2;
  if (!hasErr) loginSay(m, '');
  if (!m.qr) {
    if (m.loadErr && !m.qrFail) {
      loginSay(m, `${info.label}账号状态读取失败：${m.loadErr}。可点「重试读取」，也可以直接重新登录。`);
    }
    if (m.loadErr) {
      const ways = canWeb ? '扫码、官方网页授权或粘贴 Cookie' : '扫码或粘贴 Cookie';
      hint.textContent = `${info.label}账号状态暂时没读到：可以点「重试读取」，也可以直接${ways}登录。`;
    } else if (!canQr) {
      hint.textContent = m.expire ? `${info.label}只能用 Cookie 登录，重新粘一次就行。`
        : `${info.label}只能用 Cookie 登录：把 Cookie 粘进来，登录后就能看到歌单和推荐。`;
    } else {
      hint.textContent = m.expire ? '登录已失效，点这里重新扫码：扫完这一页会自动变回账号数据。' : info.loginHint;
    }
  } else if (webQr) {
    hint.textContent = '请在刚打开的 QQ 音乐官方窗口扫码并确认；不要提前关闭窗口，授权完成后这里会自动同步。';
  } else {
    hint.textContent = info.loginHint;               // 码在手上时，状态由二维码旁边那几行说
  }
}
function renderMineCards(box, emptyBox, lists, kind) {
  box.innerHTML = '';
  if (!lists || !lists.length) { emptyBox.classList.remove('hidden'); lgSync(); return; }
  emptyBox.classList.add('hidden');
  lists.forEach((l, i) => box.appendChild(mineCard(l, i, kind)));
  // 卡片是整批重建的：老节点的镜片已经连着节点一起没了，这里只做"必要的对齐"——
  // 拆掉断掉的、给新加的建起来（不做整幅重绘，那是 lgReveal 的事）
  lgSync();
}
function mineCard(l, i, kind) {
  const el = document.createElement('button');
  el.className = 'plcard';
  el.style.setProperty('--i', i);
  el.dataset.id = l.id;
  el.dataset.kind = kind;
  const cover = l.cover || '';
  el.innerHTML = `
    <div class="pc-art">${cover ? '' : '♪'}
      <span class="pc-play"><svg viewBox="0 0 24 24" class="solid" width="16" height="16"><path d="M8 5l11 7-11 7z"/></svg></span>
    </div>
    <div class="tile-copy">
      <div class="pc-name">${esc(l.name || '未命名歌单')}</div>
      <div class="pc-sub">${l.trackCount == null ? '—' : l.trackCount + ' 首'}${l.creator ? ' · ' + esc(l.creator) : ''}</div>
    </div>`;
  // 封面必须用属性赋值: 拼进 style="..." 时内层双引号会把属性截断成 url( —— 图就永远是空的
  if (cover) el.querySelector('.pc-art').style.backgroundImage = `url("${cover}")`;
  // 封面 / 标题（= 整张卡）只负责"浏览"：点一下进二级页，不动正在播放的音乐
  // 那顆 ▶ 是独立入口（.pc-play 是 span，不嵌套 button）：只发起播放，不切页
  el.querySelector('.pc-play').onclick = e => { e.stopPropagation(); minePlayAll(kind, l); };
  el.onclick = () => openMineOne(kind, l);
  el.title = (l.name || '歌单') + '：点开看曲目';
  return el;
}
function mineRow(t) {
  const el = document.createElement('div');
  const state = mineRowState(t);
  el.className = 'row mine-track' + (state === 'nores' ? ' nores' : '');
  el.dataset.k = mineSig(t);
  el._track = t;
  const cover = t.cover || '';
  el.innerHTML = `
    <div class="thumb">${cover ? '' : '♪'}
      <span class="eq" aria-hidden="true"><i></i><i></i><i></i></span></div>
    <div class="col-main">
      <div class="name">${esc(t.name || '未知歌曲')}${state === 'nores' ? '<i class="tag warn">没找到</i>' : ''}</div>
      <div class="sub">${esc(t.singer || '未知歌手')}${t.album ? ' · ' + esc(t.album) : ''}</div>
    </div>
    <div class="col-dur">${t.durationS ? fmtTime(t.durationS) : '—'}</div>
    <div class="row-act">
      ${heartHtml({ name: t.name, singer: t.singer })}
      <button class="icon sm" data-act="dl" title="${mineDownloading.has(mineDlKey(S.mine, t)) ? '正在准备下载…' : '下载这一首'}" ${mineDownloading.has(mineDlKey(S.mine, t)) ? 'disabled' : ''}><svg viewBox="0 0 24 24"><path d="M12 4v10"/><path d="M8 11l4 4 4-4"/><path d="M5 19h14"/></svg></button>
      <button class="icon sm" data-act="play" title="播放"><svg viewBox="0 0 24 24" class="solid"><path d="${PLAY_PATH}"/></svg></button>
    </div>`;
  if (cover) el.querySelector('.thumb').style.backgroundImage = `url("${cover}")`;
  const song = { name: t.name, singer: t.singer, album: t.album, durationS: t.durationS || 0, coverUrl: t.cover || '' };
  el.querySelector('[data-heart]').onclick = e => { e.stopPropagation(); toggleLike(song, null, e.currentTarget); };
  const pb = el.querySelector('[data-act=play]');
  pb.onclick = e => { e.stopPropagation(); playMineTrack(t, el); };
  const db = el.querySelector('[data-act=dl]');
  db.onclick = e => { e.stopPropagation(); downloadMineTrack(t, el); };
  el.ondblclick = () => playMineTrack(t, el);
  el.onclick = () => { if (mineNoRes(t)) toast('这首没找到，点它换源重试'); };
  return el;
}
/* 一行的三种样子：正常 / 正在解析 / 没找到（没找到的置灰，点它换源重试） */
function mineRowState(t) {
  if (mineResolving.has(mineSig(t))) return 'pending';
  return mineNoRes(t) ? 'nores' : '';
}
function mineFillRow(el, t) {
  const state = mineRowState(t);
  el.classList.toggle('nores', state === 'nores');
  el.classList.toggle('pending', state === 'pending');
  const tag = el.querySelector('.name .tag');
  if (state === 'nores') {
    if (!tag || !tag.classList.contains('warn')) {
      if (tag) tag.remove();
      el.querySelector('.name').insertAdjacentHTML('beforeend', '<i class="tag warn">没找到</i>');
    }
  } else {
    // 账号列表也只展示后端通过完整流核验的会员档；普通回退、试听或仅历史 VIP 标签都不显示。
    const hit = (S.mine && S.mine.pool.get(mineSig(t))) || {};
    const q = hit.stream && hit.vipQualityVerified === true ? String(hit.qualityLabel || '') : '';
    if (q) {
      if (!tag || !tag.classList.contains('quality') || tag.textContent !== q) {
        if (tag) tag.remove();
        el.querySelector('.name').insertAdjacentHTML('beforeend', `<i class="tag quality" title="由当前登录账号实际取得，并通过完整音频范围校验的播放档位">${esc(q)}</i>`);
      }
    } else if (tag) {
      tag.remove();
    }
  }
  const db = el.querySelector('[data-act=dl]');
  if (db) {
    const busy = mineDownloading.has(mineDlKey(S.mine, t));
    db.disabled = busy;
    db.title = busy ? '正在准备下载…' : '下载这一首';
  }
}
function renderMineRows(box, list) {
  box.innerHTML = '';
  if (!list || !list.length) return;
  const frag = document.createDocumentFragment();
  list.forEach((t, i) => {
    const el = mineRow(t);
    if (i < 10) el.style.setProperty('--i', i);
    frag.appendChild(el);
  });
  box.appendChild(frag);
  mineResolve();
}
function refreshMineRows() {
  const m = S.mine;
  if (!m) return;          // init 里 renderQueue 会先跑一次, 那时 S.mine 还没建, 不挡会让启动整个崩掉
  ['#mineTracks', '#mineDailyList', '#mineFmList'].forEach(sel => {
    const box = $(sel); if (!box) return;
    const list = sel === '#mineTracks' ? m.dirTracks : sel === '#mineDailyList' ? m.daily : m.fm;
    [...box.children].forEach((el, i) => { if (list[i]) { mineFillRow(el, list[i]); el.classList.toggle('playing', isMineCur(list[i])); } });
  });
}
function isMineCur(t) {
  const c = S.cur;
  if (!c || !S.mine) return false;
  return !!(c && c.kind === 'net' && c.sid && S.mine.pool.get(mineSig(t)) && S.mine.pool.get(mineSig(t)).sid === c.sid);
}
function renderMineDaily() {
  const m = S.mine;
  renderMineRows($('#mineDailyList'), m.daily);
  $('#mineDailyN').textContent = m.daily.length ? `${m.dailyDate ? m.dailyDate + ' · ' : ''}${m.daily.length} 首` : '—';
  $('#mineDailyInfo').textContent = m.daily.length ? `今天挑了 ${m.daily.length} 首` : '今天这份还没读到，点右上「刷新」重试。';
  $('#mineDailyList').classList.toggle('hidden', !m.dailyOpen || !m.daily.length);
  $('#mineDailyOpen').textContent = m.dailyOpen ? '收起' : '展开曲目';
}
function renderMineFm() {
  const m = S.mine;
  renderMineRows($('#mineFmList'), m.fm);
  const i = fmIndexOfCur();
  $('#mineFmSub').textContent = m.fm.length
    ? (i >= 0
      ? `已排 ${m.fm.length} 首 · 正放到第 ${i + 1} 首；队列里剩 ${MINE_FM_LOW} 首以内会自动再拉一批。`
      : `已排 ${m.fm.length} 首，后面还会自己续；点任意一首先放它。`)
    : '私人FM 还没读到：进这一页会自动拉，也可以点「再来一批」。';
  $('#mineFmStart').textContent = m.fm.length ? '播放这批' : '开始播放';
}
/* 当前播放的这首在 FM 列表里排第几（不在里面就是 -1） */
function fmIndexOfCur() {
  const c = S.cur; if (!c) return -1;
  return S.mine.fm.findIndex(t => trackKey(netTrack(Object.assign({}, t, { sid: (S.mine.pool.get(mineSig(t)) || {}).sid }))) === trackKey(c));
}

/* ---- 歌单入口：一级页只负责"选" ----
   点卡片（封面/标题）、点「查看歌单」、点收藏/创建/推荐里的任意一张，都走同一个入口
   openMineOne(kind, l) → 立刻切到二级页 #view-mineone，再等接口（实现在详情页那一段）。 */
$('#mineLikedOpen').onclick = () => {
  const m = S.mine;
  if (!m || !m.liked) return;
  openMineOne('liked', m.liked);                 // 不再原地展开：去二级页看曲目
};
$('#mineLikedPlay').onclick = () => minePlayAll('liked', S.mine.liked || {});
$('#mineDailyPlay').onclick = () => minePlayAll('daily', {});
$('#mineDailyOpen').onclick = () => {
  S.mine.dailyOpen = !S.mine.dailyOpen;
  renderMineDaily(); lgSync();
};
/* 退出登录：先写清是哪个平台、哪个昵称，确认了才打原来的接口。
   失败就把话说清楚并留着现状（可以再试），绝不吞掉错误还报"已退出"；
   成功只清这一个平台的账号数据，别的平台和本机歌单一动不动。 */
$('#mineLogout').onclick = async () => {
  const m = S.mine;
  if (!m || !m.account) return;
  const key = m.key, info = mpInfo(key);
  const nick = m.account.nickname || (info.label + '用户');
  closeMineMenu();
  const yes = await askConfirm('退出登录',
    `<b>${esc(info.label)}</b> · ${esc(nick)}<br>` +
    '<span class="muted">退出的是这台机器上存着的这个平台的登录票据，本机歌单和别的平台不受影响。</span>',
    '退出登录');
  if (!yes) return;                                  // 取消：什么都不做
  if (m !== S.mine || m.key !== key) return;         // 确认弹窗开着的时候切平台了：放弃
  const btn = $('#mineLogout'), was = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '正在退出…'; }
  const seq = ++m.reqSeq;                            // 这个平台没做完的登录/扫码请求一并作废
  stopQrPoll();
  try {
    const d = await post(acct(key, 'logout'));
    if (m !== S.mine || m.reqSeq !== seq) return;    // 换平台/换号/取消了：不写 DOM 不改状态
    if (!d || d.ok === false) throw new Error((d && d.error) || '服务端没确认退出');
    mineResetData(m);                                // 只清这个平台：账号 + 歌单/喜欢/推荐/FM/解析池
    m.expire = false; m.ready = true; m.loadErr = ''; m.unknown = false;
    m.qr = null; m.qrEnd = 0; m.qrExpired = false; m.qrFail = false;
    renderMineTabs();                                // 小圆点跟着灭
    renderMine();
    toast(`已退出 ${info.label}账号${nick ? '（' + nick + '）' : ''}`);
    // 再对一次全平台状态：让 tab 上的"已登录/未登录"跟服务端一致（失败也不改上面的结论）
    try {
      await mineFetchStatus(false);
      if (m === S.mine && m.reqSeq === seq) { renderMineTabs(); renderMine(); }
    } catch (e) { if (m === S.mine) renderMine(); }
  } catch (e) {
    if (m !== S.mine || m.reqSeq !== seq) return;    // 迟到的失败：不打扰新会话
    toast(`退出失败：${(e && e.message) || '请求没成功'} · 现在的登录状态没动，可以再试一次`);
    renderMine();                                    // 保留现状
  } finally {
    if (btn && m === S.mine) { btn.disabled = false; btn.textContent = was; }
    if (m === S.mine) closeMineMenu();
  }
};

/* ---- 第二行的账号菜单 / 刷新 / 歌单分类 ----
   退出登录本身还是原来那个 #mineLogout，只是从按钮挪进了菜单里。 */
function closeMineMenu() {
  const mn = $('#mineMenu'), btn = $('#mineMenuBtn');
  if (mn && !mn.classList.contains('hidden')) mn.classList.add('hidden');
  if (btn) btn.setAttribute('aria-expanded', 'false');
}
function toggleMineMenu() {
  const mn = $('#mineMenu'), btn = $('#mineMenuBtn');
  if (!mn) return;
  const open = mn.classList.contains('hidden');
  mn.classList.toggle('hidden', !open);
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}
$('#mineMenuBtn').onclick = e => { e.stopPropagation(); toggleMineMenu(); };
$('#mineMenu').onclick = e => { if (e.target.closest && e.target.closest('#mineLogout')) closeMineMenu(); };
document.addEventListener('click', e => { if (!(e.target.closest && e.target.closest('#mineAccount'))) closeMineMenu(); });
/* 刷新：重读一次这个平台的账号状态 + 歌单 / 每日推荐 / 私人FM。
   每个 await 之后都先看还属不属于当前会话，再决定要不要动 DOM 和状态。 */
$('#mineRefreshBtn').onclick = async () => {
  const m = S.mine;
  if (!m) return;
  const key = m.key, seq = ++m.reqSeq;
  mineCancelStatusRetry(true);
  try {
    await mineFetchStatus(false);
    if (m !== S.mine || m.reqSeq !== seq) return;
    mineCancelStatusRetry(true);
    renderMineTabs(); renderMine();
  } catch (e) {
    if (m !== S.mine || m.reqSeq !== seq) return;
    if (isExpiredErr(e)) { mineExpired(); return; }        // 明确的失效才进重新登录
    m.loadErr = errText(e);                                // 读不到 ≠ 失效：只给「重试读取」
    m.expire = false;
    renderMine();
    mineScheduleStatusRetry(3000);
    toast('账号状态读取失败：' + errText(e));
    return;
  }
  await loadMineLists(m);
  if (m !== S.mine || m.reqSeq !== seq) return;
  if (!mineIsCollect(key)) {
    if (mpInfo(key).supports.daily !== false) loadMineDaily(m).then(() => { if (m === S.mine && m.reqSeq === seq) renderMine(); });
    if (mpInfo(key).supports.fm !== false) loadMineFm(MINE_FM_N, m);
  }
};
/* 「重试读取」：状态没读到时的唯一动作 —— 再读一次，读到了就正常渲染，还读不到就还留在这张卡上 */
$('#mineLoginRetry').onclick = async () => {
  const m = S.mine;
  if (!m || m.statusBusy) return;
  const key = m.key, seq = ++m.reqSeq;
  const btn = $('#mineLoginRetry'), was = btn ? btn.textContent : '';
  mineCancelStatusRetry(true);
  m.statusBusy = true;
  if (btn) { btn.disabled = true; btn.textContent = '重试中…'; }
  try {
    await mineFetchStatus(false);
    if (m !== S.mine || m.reqSeq !== seq) return;
    mineCancelStatusRetry(true);
    m.ready = true;
    renderMineTabs(); renderMine();
    if (m.account || mineIsCollect(key)) await loadMineLists(m);
    if (m !== S.mine || m.reqSeq !== seq) return;
    if (m.account) toast('账号状态已读到');
  } catch (e) {
    if (m !== S.mine || m.reqSeq !== seq) return;
    if (isExpiredErr(e)) { mineExpired(); return; }
    m.loadErr = errText(e);
    renderMine();
    mineScheduleStatusRetry(3000);
    toast('还是读不到：' + errText(e));
  } finally {
    m.statusBusy = false;
    if (btn && m === S.mine) { btn.disabled = false; btn.textContent = was; }
  }
};
$('#minePlTabCreated').onclick = () => mineSetPlTab('created');
$('#minePlTabFav').onclick = () => mineSetPlTab('fav');

/* ---- 点歌：走和推荐页一样的入口（歌名+歌手 → 各平台解析 → 播放） ---- */
/* 我的页那一行属于哪份列表(dirTracks / daily / fm) —— 队列快照要按这份列表的显示顺序建 */
function mineListOf(t) {
  const m = S.mine;
  if (!m) return [];
  if (m.dirTracks.includes(t)) return m.dirTracks;
  if (m.daily.includes(t)) return m.daily;
  if (m.fm.includes(t)) return m.fm;
  return [];
}
/* 我的页的一行 → 队列条目: 已经解析到直链就带完整地址, 只有 sid 就先占位(可点播解析),
   还没有 sid 的也照样排队(带 mineKey), 解析好了原地升级 —— 不会变成 net:undefined */
function mineEntryOf(t) {
  const m = S.mine;
  const key = mineSig(t);
  const hit = (m && m.pool.get(key)) || null;
  const label = m ? mpInfo(m.key).label : '';
  const origin = /^https?:\/\//i.test(t.cover || '') ? t.cover : '';
  const base = {
    kind: 'net', name: t.name, singer: t.singer, album: t.album, cover: t.cover || '',
    durationS: t.durationS || 0, sourceLabel: label, mineKey: key, originCover: origin,
  };
  if (t.play && typeof t.play === 'object') base.play = t.play;
  if (t.vendor === 'qq' && typeof t.mid === 'string' && /^[A-Za-z0-9]{8,24}$/.test(t.mid)) base.qqMid = t.mid;
  if (hit && hit.stream) return Object.assign(netTrack(hit), base, { cover: hit.coverUrl || '', pending: false, defer: false });
  if (hit && hit.sid) return Object.assign(base, { sid: hit.sid, pending: false, defer: true, unavailable: !!hit.unavailable });
  return Object.assign(base, { pending: true });
}
/* 把队列里这一条(占位)原地升级成已解析的条目: 下标和队列长度都不变 */
async function mineUpgradeEntry(entry, tok) {
  const m = S.mine;
  if (!entry) return false;
  if (entry.url) return true;
  const key = entry.mineKey || '';
  if (!key && !(entry.kind === 'net' && entry.name)) return false;
  const g = tok || PL.curTok;
  const t = (m && key && m.dirTracks.concat(m.daily, m.fm).find(x => mineSig(x) === key)) || entry;
  if (!entry.originCover && /^https?:\/\//i.test(t.cover || '')) entry.originCover = t.cover;
  if (!entry.play && t.play && typeof t.play === 'object') entry.play = t.play;
  if (!entry.qqMid && t.vendor === 'qq' && typeof t.mid === 'string' && /^[A-Za-z0-9]{8,24}$/.test(t.mid)) entry.qqMid = t.mid;
  if (m && key) {
    const hit = m.pool.get(key);
    if (hit && hit.stream) { Object.assign(entry, netTrack(hit), { mineKey: key }); return true; }
    if (hit && hit.sid) { return mineResolveTo(entry, hit, t, g); }
  }
  // 重启后旧 sid 会失效/撞号: 队列恢复时已经丢弃临时绑定, 这里按原始元数据重新打开。
  // 平台曲目用 mineKey 回到原行; 普通搜索入队的曲目也需要同一个恢复入口。
  const resvKey = key ? 'mine:' + key : 'reopen:' + (entry.qid || entryKey(entry));
  const busyKey = key || resvKey;
  PL.resv.set(resvKey, g ? g.req : PL.req);
  mineResolving.add(busyKey);
  try {
    const r = await post('/api/reopen', reopenBody(t));
    if (!reqSame(g)) { traceReq('mine-upgrade-stale', g, t.name || entry.name || ''); return false; }
    const it = (r && r.item) || null;
    if (it && (it.stream || it.sid)) {
      if (m && key) m.pool.set(key, Object.assign({}, it, { sig: key }));
      if (it.stream) {
        Object.assign(entry, netTrack(it), { name: entry.name || t.name || it.name, singer: entry.singer || t.singer || it.singer });
        if (key) entry.mineKey = key;
        return true;
      }
      return mineResolveTo(entry, it, t, g);
    }
    if (!reqSame(g)) return false;
    toast(`「${t.name || entry.name || '这一首'}」没找到，点它换源重试`);
    return false;
  } catch (e) {
    if (!reqSame(g)) return false;
    toast(`「${t.name || entry.name || '这一首'}」没解析到`);
    return false;
  } finally {
    // 只清自己这一次的"解析中": 期间又点过一次同一首时, 那个新请求的标记不能被这里撤掉
    if (PL.resv.get(resvKey) === (g ? g.req : PL.req)) {
      PL.resv.delete(resvKey);
      mineResolving.delete(busyKey);
      refreshMineRows();
    }
  }
}
/* 有 sid 但还没直链: 走原有的点播解析, 解析好了把队列里那一条原地升级 */
function mineResolveTo(entry, hit, t, tok) {
  const g = tok || PL.curTok;
  entry.sid = hit.sid;
  entry.pending = false;
  entry.defer = true;
  return resolveItemUrl(hit, g).then(ok => {
    if (!reqSame(g)) { traceReq('mine-resolve-stale', g, (t && t.name) || ''); return false; }
    if (!ok) return false;
    Object.assign(entry, netTrack(hit), { mineKey: entry.mineKey, name: entry.name || hit.name, singer: entry.singer || hit.singer });
    return true;
  });
}
async function playMineTrack(t, el) {
  const m = S.mine;
  if (!m) return;
  const key = mineSig(t);
  if (mineResolving.has(key)) return toast('这首正在解析中…');
  const list = mineListOf(t);
  if (!list.length) { toast('这一行不在当前列表里，没有切歌'); return; }
  if (list.length === 1) {                            // 只有一首: 明确的单首行为, 不无限尝试
    const one = mineEntryOf(t);
    S.queue = [qidOf(one), one][1];
    S.qi = 0;
    queueSave();
    if (S.cur) paintNow(S.queue[0]);
    toast('这份列表只有这一首，就在它上面重播/重试，不会往下切');
  } else {
    // 队列快照按这份列表的实际显示顺序建一次; 在快照里用稳定身份定位这一行(不是 indexOf 未命中就回退 0)
    const snap = list.map(mineEntryOf);
    snap.forEach(qidOf);
    const idx = list.indexOf(t);
    const target = snap[idx];
    const i = locateEntry(snap, target);
    if (idx < 0 || i < 0) { toast('这一行不在当前列表里，没有切歌'); return; }
    noteHistory(S.qi);
    S.queue = snap;
    S.qi = i;
    queueSave();
    renderQueue();
  }
  syncQueueCount();
  const entry = S.queue[S.qi];
  if (!entry) { toast('这一行不在当前列表里，没有切歌'); return; }
  const g = reqNew(entry);
  paintNow(entry);
  setStatus('解析中…', 'busy');
  mineResolving.add(key);
  if (el) el.classList.add('pending');
  try {
    const hit = m.pool.get(key);
    if (entry.url) { playTrack(entry, S.queue, S.qi, g); return; }
    if (hit && hit.stream) { Object.assign(entry, netTrack(hit), { mineKey: key, name: entry.name || hit.name, singer: entry.singer || hit.singer }); playTrack(entry, S.queue, S.qi, g); return; }
    if (hit && hit.sid) { if (await mineResolveTo(entry, hit, t, g)) { const j = locateEntry(S.queue, entry); if (j >= 0 && reqSame(g)) { S.qi = j; playTrack(entry, S.queue, j, g); } } return; }
    const ok = await mineUpgradeEntry(entry, g);
    if (!reqSame(g)) return traceReq('mine-play-stale', g, t.name || '');
    if (ok) { const i = locateEntry(S.queue, entry); if (i >= 0) { S.qi = i; playTrack(entry, S.queue, i, g); } return; }
    mineRetried.add(key);                 // 换过一次源还是没找到：置灰，点它再重试
    setStatus('没找到', 'warn');
    if (list.length > 1) toast('这首没找到，点它换源重试（不会自动跳到别的歌）');
  } catch (err) {
    if (!reqSame(g)) return;
    if (err && err.expired) return mineExpired();
    mineRetried.add(key);
    toast('这首没找到，点它换源重试');
    setStatus('没找到', 'warn');
  } finally {
    if (PL.resv.get('mine:' + key) === g.req || !PL.resv.has('mine:' + key)) mineResolving.delete(key);
    if (el) el.classList.remove('pending');
    refreshMineRows();
  }
}
function playMineQueue(label, list, tok) {
  if (!list || !list.length) return toast('这个列表还是空的');
  if (tok && !reqSame(tok)) return traceReq('mine-queue-stale', tok, label);   // 拉列表期间用户点了别的
  const g = reqNew(null);
  // 整份列表都排进队列(顺序 = 页面显示顺序), 没解析好的先占位, 播到它会自动解析
  const snap = list.map(mineEntryOf);
  snap.forEach(qidOf);
  const i = snap.findIndex(e => e.url);
  queueBump();
  S.queue = snap;
  S.qi = i >= 0 ? i : 0;
  queueSave();
  syncQueueCount();
  paintNow(snap[S.qi]);
  playTrackEntry(snap[S.qi], label, g);
}
/* 没解析的曲子后台悄悄解析：歌名+歌手 走同一个入口，解析好的行会自己亮起来 */
let minePrefetching = false;
async function minePrefetch(list) {
  const m = S.mine;
  if (!m || minePrefetching) return;
  const need = (list || m.dirTracks.concat(m.fm)).slice(0, 18)
    .filter(t => {
      const s = mineSig(t);
      return !minePrefetchTried.has(s) && !mineRetried.has(s) && !mineResolving.has(s) && t.name && !((m.pool.get(s) || {}).stream);
    });
  if (!need.length) return;
  minePrefetching = true;
  try {
    for (const t of need) {
      const s = mineSig(t);
      if (minePrefetchTried.has(s)) continue;
      if (mineRetried.has(s) || (m.pool.get(s) || {}).stream) { m.pool.set(s, Object.assign({}, m.pool.get(s) || {}, { pending: false, defer: false })); refreshMineRows(); continue; }
      minePrefetchTried.add(s);
      mineResolving.add(s);
      refreshMineRows();
      try {
        const r = await post('/api/reopen', reopenBody(t));
        const it = r && r.item;
        if (it && (it.stream || it.sid)) m.pool.set(s, Object.assign({}, it, { sig: s }));
        else mineRetried.add(s);
      } catch (e) {
        m.pool.set(s, Object.assign({}, m.pool.get(s) || {}, { pending: false, defer: false }));
        refreshMineRows();
        return;                                // 后端在忙/报错就先停，下一轮再接着解析
      } finally {
        mineResolving.delete(s);
      }
      refreshMineRows();
      await new Promise(res => setTimeout(res, 260));
    }
  } finally {
    minePrefetching = false;
  }
}
/* 播放全部（一级页卡片上的 ▶ / 二级页头部的主按钮都走这里）：
   只发起播放 —— 不改"当前在看哪张"，也不切页。
   曲目已经在手上（正看着的就是这张）就直接播；否则按 id 现拉一页再播，
   绝不拿"上一次展开过的那张"凑数。 */
function minePlayAll(kind, l) {
  const m = S.mine;
  if (!m) return;
  if (kind === 'daily') return playMineQueue('每日推荐', m.daily.slice());
  l = l || {};
  const label = kind === 'liked' ? (l.name || '我喜欢的音乐') : (l.name || (mpInfo(m.key).label + '歌单'));
  if (kind !== 'liked' && m.dir === kind && m.dirId === l.id && m.dirTracks.length) {
    return playMineQueue(label, m.dirTracks.slice());
  }
  const g = reqNew(null);                 // 曲目是现拉的: 拉的过程中用户点别的, 这次就不再抢播放
  Promise.resolve(mineListsOf(m, l, kind)).then(list => {
    if (m !== S.mine) return;
    if (!reqSame(g)) return traceReq('mine-playall-stale', g, label);
    if (!list || !list.length) return toast('这张歌单是空的');
    playMineQueue(label, list, g);
  }).catch(() => { });
}
/* 曲目不在手上时，按 id 拉一页（我喜欢的音乐要 dirid 201，不是 1） */
async function mineListsOf(m, l, kind) {
  l = l || {};
  if (m.dir && m.dirId === l.id && m.dirTracks.length) return m.dirTracks.slice();
  const dirid = kind === 'liked' ? (l.dirid || 201) : (kind === 'fav' ? 2 : 1);
  const id = kind === 'liked' ? (l.id || 0) : l.id;
  try {
    const r = await mineFetchTracks(acct(m.key, 'tracks'), { id: id == null ? '' : id, dirid, offset: 0, limit: MINE_PAGE }, m.key);
    r.tracks.forEach(t => { if (!t.sig) t.sig = mineSig(t); });
    minePoolAdd(m, r.tracks);
    return r.tracks;
  } catch (err) {
    if (err.expired) { if (m === S.mine) mineExpired(); return []; }
    if (m === S.mine) toast('这张歌单读不出来: ' + err.message);
    return [];
  }
}

/* ---- 私人FM：进页拉 20 首，剩 ≤3 首时静默续 ---- */
let fmLastPull = 0;
async function loadMineFm(num, target) {
  const m = target || S.mine;
  if (!m || !m.account || m.fmBusy) return;
  if (mpInfo(m.key).supports.fm === false) return;     // 这个平台没有私人FM：整段都不显示，也别打接口
  m.fmBusy = true;
  try {
    const r = await mineFetchTracks(acct(m.key, 'fm'), { num: num || MINE_FM_N }, m.key);
    const fresh = r.tracks.filter(t => !m.fm.some(x => mineSig(x) === mineSig(t)));
    fresh.forEach(t => { if (!t.sig) t.sig = mineSig(t); });
    minePoolAdd(m, fresh);
    m.fm = m.fm.concat(fresh);
    if (m === S.mine) { renderMineFm(); lgSync(); mineResolve(); }
  } catch (err) {
    if (err.expired) { if (m === S.mine) mineExpired(); return; }
    if (m === S.mine) $('#mineFmSub').textContent = '私人FM 拉取失败: ' + err.message;
  } finally {
    m.fmBusy = false;
  }
}
$('#mineFmStart').onclick = () => {
  const m = S.mine;
  if (!m.fm.length) { toast('先点「再来一批」拉一批'); return loadMineFm(20); }
  S.mineFmOn = true;
  playMineQueue('私人FM', m.fm.slice());
  renderMineFm();
};
$('#mineFmMore').onclick = () => loadMineFm(20);
/* 播放推进时被 audio.onended 叫：队列里剩 ≤3 首就悄悄续一批（"放完自动续"） */
async function mineMaybeContinue(tok) {
  const m = S.mine;
  if (!m || !m.account) return;
  const g = tok || PL.curTok;
  if (S.queue.length < 2) return;
  if (S.queue.length - S.qi > MINE_FM_LOW) return;
  if (fmLastPull && Date.now() - fmLastPull < 5000) return;
  fmLastPull = Date.now();
  const q0 = S.queue;                    // 记住是哪条队列: 回来时它要是被换掉/清空, 这批就不往里塞
  const was = S.queue.length;
  const before = m.fm.length;
  await loadMineFm(MINE_FM_N);
  if (!reqLive(g)) return traceReq('fm-fill-stale', g, 'queue ' + was);
  if (S.queue !== q0) return traceReq('fm-fill-replaced', g, 'queue ' + was);
  const fresh = m.fm.slice(before);
  if (!fresh.length) return;
  const q = fresh.map(t => netTrack(Object.assign({}, t, { sig: mineSig(t) })));
  q.forEach(qidOf);
  S.queue = S.queue.concat(q);
  queueBump();                           // 队列变长了: 之前"沿队列往下走"的延时动作要重新计时
  queueSave();
  renderQueue();
  if (S.view === 'mine') renderMineFm();
  if (was < S.queue.length) toast(`私人FM 又续了 ${S.queue.length - was} 首`);
}

/* ---- 扫码登录 ----
   一轮扫码 = 一个 (平台, 会话序号)。全局同一时刻只保留一组：qrLive 拿着轮询定时器、倒计时定时器
   和这条取码请求的 AbortController。换平台 / 取消 / 重复刷新 / 离开页面都会把这一组收掉并把序号 ++，
   迟到的响应回来时 qrAlive() 就是 false —— 一律不作声地退出，不会用旧结果去改新二维码，
   也不会让旧平台的收尾把新平台的轮询关掉。 */
let qrLive = null;   // { key, seq, poll, tick, ac }
/* 只有"平台没换 + 状态对象没换 + 序号没被 ++ + 这一轮还登记着"才算当前会话 */
function qrAlive(key, seq) {
  return !!(qrLive && qrLive.key === key && qrLive.seq === seq
    && S.mp === key && S.mine && S.mine.key === key && S.mpStates[key] === S.mine);
}
const QR_TXT = {
  loading: ['正在获取二维码…', 'ml-qr-state busy', ''],
  waiting: ['等待扫码', 'ml-qr-state busy', ''],
  scanned: ['已扫码，请在手机上确认', 'ml-qr-state busy', ''],
  success: ['登录成功，正在读取歌单…', 'ml-qr-state ok', ''],
  expired: ['二维码已过期，点「刷新二维码」重新获取', 'ml-qr-state err', '过期的码扫不出结果'],
  failed: ['登录没成功，换一次再试', 'ml-qr-state err', ''],
  net: ['读取失败，正在重试…', 'ml-qr-state err', '网络通了会自动回到等待扫码'],
};
/* 二维码那几行字只有一个出口：不属于当前会话就不写 DOM（否则会把新平台的码字改成旧平台的状态） */
function qrSay(m, kind, msg, tip) {
  if (!m || m !== S.mine) return;
  const info = mpInfo(m.key);
  const t = QR_TXT[kind] || QR_TXT.waiting;
  const st = $('#mineQrState');
  if (st) { st.textContent = msg || t[0]; st.className = t[1]; }
  const tp = $('#mineQrTip');
  if (tp) tp.textContent = tip || t[2] || info.qrTip || '';
}
/* 二维码容器**外面**那行提示：取码失败、轮询读不到、登录没成功都在这里说，码没出来也看得见 */
function loginSay(m, msg) {
  if (!m || m !== S.mine) return;
  const el = $('#mineLoginErr');
  if (!el) return;
  el.textContent = msg || '';
  el.classList.toggle('hidden', !msg);
}
function openCookie(open) {
  const box = $('#mineCookie'), fold = $('#mineCookieFold');
  if (!box) return;
  box.classList.toggle('open', !!open);
  if (fold) fold.setAttribute('aria-expanded', open ? 'true' : 'false');
}
function stopQrPoll(cancelWeb = true) {
  const g = qrLive;
  qrLive = null;
  if (g) {
    if (g.poll) clearInterval(g.poll);
    if (g.tick) clearInterval(g.tick);
    if (g.ac) { try { g.ac.abort(); } catch (e) { } }    // 在飞的取码请求一起作废
    if (g.web && cancelWeb) {
      // 离开页面/取消：关掉本次官方窗口任务，不让后台浏览器悬着。
      try {
        fetch('/api/account/qq/web_login_cancel', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: '{}', keepalive: true,
        }).catch(() => { });
      } catch (e) { }
    }
    const st = S.mpStates[g.key];
    if (st) { st.reqSeq++; st.qrEnd = 0; st.qrPulling = false; }
  }
  return g;
}
async function mineStartQr() {
  const m = S.mine || (S.mine = mineState(S.mp || 'qq'));
  const key = m.key, info = mpInfo(key);
  if (info.supports.qr === false) {                 // 只支持 Cookie 的平台：按钮不给，直接把可用方式摊开
    clearCookieErr();
    openCookie(true);
    loginSay(m, `${info.label}只能用 Cookie 登录：把 Cookie 粘进来就行。`);
    return toast(`${info.label}只能用 Cookie 登录`);
  }
  stopQrPoll();                                    // 上一轮（可能是别的平台的）先收干净
  mineCancelStatusRetry(true);
  m.loadErr = '';
  const seq = ++m.reqSeq;
  const ac = new AbortController();
  qrLive = { key, seq, poll: null, tick: null, ac };
  const hadQr = !!m.qr;                            // 刷新时旧码先留着，别闪成空白
  m.qrLoading = true; m.qrNetFails = 0; m.qrFail = false;
  if (hadQr) m.qrExpired = false;
  loginSay(m, '');
  qrSay(m, 'loading');
  renderMine();
  try {
    const d = await postTo(acct(key, 'qr'), {}, ac.signal);
    if (!qrAlive(key, seq)) return;                // 换平台 / 取消 / 又刷新了：这轮作废
    if (!d || !d.png) throw new Error((d && d.error) || '没拿到二维码');
    m.qr = { id: d.qrId, png: d.png };
    m.qrExpired = false; m.qrFail = false; m.qrNetFails = 0;
    m.qrEnd = Date.now() + (+d.expiresIn || 120) * 1000;
    $('#mineQrImg').src = d.png;
    qrSay(m, 'waiting');
    loginSay(m, '');
    renderMine();
    tickQrLeft(key, seq);
    qrLive.poll = setInterval(function qrPollTick() { minePollQr(key, seq); }, 2000);
  } catch (err) {
    if (!qrAlive(key, seq)) return;                // 自己取消掉的请求：不报错
    if (err && err.name === 'AbortError') return;
    const msg = (err && err.message) || '没拿到二维码';
    m.qrFail = true;
    if (!hadQr) m.qr = null;                       // 有旧码就留着旧码，但不再当有效码用
    loginSay(m, `${info.label}二维码获取失败：${msg}`);   // 容器外显示错误和重试入口
    qrSay(m, 'failed', '二维码获取失败', '点「刷新二维码」再试一次');
    renderMine();
  } finally {
    if (qrAlive(key, seq)) m.qrLoading = false;    // 旧会话别去动新会话的 loading
  }
}
/* QQ 官方网页授权：由桌面后端打开隔离的真实浏览器，用户只和 y.qq.com 官方页面交互。
   前端只轮询进度，不接触 Cookie；后端确认拿到官方音乐域签发的会话后才保存。 */
async function mineStartQqWeb() {
  const m = S.mine || (S.mine = mineState(S.mp || 'qq'));
  if (m.key !== 'qq') return mineStartQr();
  stopQrPoll(false);
  mineCancelStatusRetry(true);
  m.loadErr = '';
  const key = 'qq', seq = ++m.reqSeq;
  qrLive = { key, seq, poll: null, tick: null, ac: null, web: true };
  m.qrLoading = true; m.qrNetFails = 0; m.qrFail = false; m.qrExpired = false; m.qrEnd = 0;
  m.qr = { web: true };
  loginSay(m, '');
  qrSay(m, 'loading', '正在打开 QQ 音乐官方登录窗口…', '首次打开需要几秒，请稍候');
  renderMine();
  try {
    const d = await post('/api/account/qq/web_login_start', {});
    if (!qrAlive(key, seq)) return;
    if (!d || d.ok === false || d.state === 'failed') throw new Error((d && (d.message || d.error)) || '官方窗口未能打开');
    const left = $('#mineQrLeft'); if (left) left.textContent = '在官方窗口内完成登录，无需在本页操作';
    qrSay(m, 'waiting', d.message || '请在弹出的官方窗口用手机 QQ 扫码并确认登录', '扫码并确认后请稍候，官方网页会自动签发音乐播放授权');
    m.qrLoading = false;
    renderMine();
    qrLive.poll = setInterval(function qrPollTick() { minePollQr(key, seq); }, 800);
  } catch (err) {
    if (!qrAlive(key, seq)) return;
    const msg = (err && err.message) || '官方窗口未能打开';
    m.qr = null; m.qrFail = true; m.qrLoading = false;
    loginSay(m, '官方网页授权未能启动：' + msg);
    qrSay(m, 'failed', '官方窗口未能打开', '点「官方网页授权（推荐）」再试一次');
    renderMine();
  }
}
async function minePollQr(key, seq) {
  if (!qrAlive(key, seq)) return;                  // 不是当前会话：连定时器都别碰
  const m = S.mine;
  if (!m.qr) return stopQrPoll();
  if (m.qrPulling) return;
  m.qrPulling = true;
  try {
    if (m.qr.web) {
      const w = await post('/api/account/qq/web_login_poll', {});
      if (!qrAlive(key, seq)) return;
      const ws = (w && w.state) || 'waiting';
      if (ws === 'ok') {
        stopQrPoll();
        qrSay(m, 'success');
        renderMine();
        await mineLoginDone(m, w);
      } else if (ws === 'waiting' || ws === 'opening' || ws === 'authorizing') {
        m.qrNetFails = 0; loginSay(m, '');
        if (ws === 'authorizing') qrSay(m, 'scanned', w.message || '正在等待官方网页签发音乐播放授权…', '账号已确认，请等页面自动跳转；若几秒后仍停在这里，官方窗口会自动刷新播放器授权');
        else qrSay(m, 'waiting', w.message || '请在弹出的官方窗口用手机 QQ 扫码并确认登录', '扫码并确认后请稍候，完成后此页会自动同步会员会话');
      } else {
        stopQrPoll(false);
        m.qr = null; m.qrEnd = 0; m.qrExpired = false; m.qrFail = true;
        const msg = (w && w.message) || '官方网页授权未完成，请重新打开官方窗口';
        loginSay(m, msg);
        qrSay(m, 'failed', '官方网页授权未完成', '点「官方网页授权（推荐）」重新打开官方窗口');
        renderMine();
      }
      return;
    }
    const d = await post(acct(key, 'qr_poll'), { qrId: m.qr.id });
    if (!qrAlive(key, seq)) return;                // 迟到的响应：作废
    const state = (d && d.state) || 'waiting';
    if (state === 'waiting') {
      m.qrNetFails = 0; loginSay(m, '');
      qrSay(m, 'waiting');
    } else if (state === 'scanned') {
      m.qrNetFails = 0; loginSay(m, '');
      qrSay(m, 'scanned', null, d.msg || '手机点一下「确认登录」');
    } else if (state === 'ok') {
      stopQrPoll();                                // 收定时器 + 作废这一轮的后续（含在飞的响应）
      qrSay(m, 'success');
      renderMine();
      await mineLoginDone(m, d);
    } else if (state === 'expired') {
      stopQrPoll();
      m.qrExpired = true;
      qrSay(m, 'expired');
      renderMine();
    } else if (state === 'failed') {
      stopQrPoll();
      m.qrFail = true;
      loginSay(m, (d && d.msg) || '这次登录没成功，点「刷新二维码」换一张');
      qrSay(m, 'failed');
      renderMine();
    }
  } catch (err) {
    if (!qrAlive(key, seq)) return;
    m.qrNetFails = (m.qrNetFails || 0) + 1;
    if (m.qrNetFails >= 2) {                       // 连着读不到：说清是"读取失败"，登录状态一个字不动
      loginSay(m, '读取失败，重试（网络恢复后会自动继续等待扫码）');
      qrSay(m, 'net');
    }
    // 单次失败不动状态，接着轮询
  } finally {
    if (qrAlive(key, seq)) m.qrPulling = false;    // 只有还属于当前会话才把它放回可轮询
  }
}
/* 扫码 / 粘 Cookie 成功：先把这个平台旧账号的数据清干净，再换成新账号（新号不显示上个号的歌单） */
async function mineLoginDone(m, d) {
  if (!m || m !== S.mine) return false;
  const key = m.key, info = mpInfo(key);
  if (d && d.platform) mpRaw.set(key, Object.assign({}, mpRaw.get(key) || {}, d.platform));
  const acc = pickPlat(Object.assign({ loggedIn: true }, (d && d.account) || {}), null, info);
  if (!acc) {                                       // 说成功却没给账号信息：当失败，别乱清也别乱标
    m.qrFail = true;
    loginSay(m, '登录成功但没拿到账号信息，点「刷新二维码」再试一次');
    qrSay(m, 'failed');
    renderMine();
    return false;
  }
  mineResetData(m);                                 // 换号前的数据一律不留
  m.account = acc; m.account.logged = true;
  m.expire = false; m.loadErr = ''; m.unknown = false;
  m.qr = null; m.qrEnd = 0; m.qrExpired = false; m.qrFail = false;
  loginSay(m, '');
  toast(`${info.label}登录成功${acc.nickname ? '：' + acc.nickname : ''}`);
  renderMineTabs(); renderMine();
  const seq = ++m.reqSeq;                           // 之后的歌单加载也归这一轮
  await loadMineLists(m);
  if (m !== S.mine || m.reqSeq !== seq) return true;
  if (!mineIsCollect(key) && mpInfo(key).supports.fm !== false) loadMineFm(MINE_FM_N, m);
  return true;
}
function tickQrLeft(key, seq) {
  if (!qrAlive(key, seq)) return;
  const g = qrLive;
  if (g.tick) clearInterval(g.tick);
  const step = () => {
    if (!qrAlive(key, seq)) { clearInterval(g.tick); g.tick = null; return; }   // 旧会话自己停掉
    const m = S.mine;
    if (!m || !m.qrEnd) { clearInterval(g.tick); g.tick = null; return; }
    const left = Math.max(0, Math.round((m.qrEnd - Date.now()) / 1000));
    const el = $('#mineQrLeft');
    if (el) el.textContent = left ? `二维码 ${left} 秒后过期` : '二维码已过期';
    if (!left) {
      clearInterval(g.tick); g.tick = null;
      if (m.qr && !m.qrExpired) {
        m.qrExpired = true;
        qrSay(m, 'expired');
        renderMine();
      }
      stopQrPoll();
    }
  };
  step();                                            // 立刻写一次，别让人先看一秒"—"
  g.tick = setInterval(function qrCountdown() { step(); }, 1000);
}
$('#mineQrBtn').onclick = () => mineStartQr();
$('#mineWebLoginBtn').onclick = () => mineStartQqWeb();
$('#mineQrRefresh').onclick = () => (S.mine && S.mine.key === 'qq') ? mineStartQqWeb() : mineStartQr();
$('#mineQrCancel').onclick = () => {                // 取消：只收自己这一摊，不打后端、不动登录状态
  const m = S.mine;
  if (!m) return;
  const wasWeb = !!(m.qr && m.qr.web);
  stopQrPoll();
  m.qr = null; m.qrEnd = 0; m.qrExpired = false; m.qrFail = false;
  m.qrLoading = false; m.qrNetFails = 0;
  loginSay(m, '');
  renderMine();
  toast(wasWeb ? '已取消官方网页授权' : '已取消扫码登录');
};

/* ---- 兜底：粘贴这个平台的整段 Cookie 登录（只在未登录/失效态出现；不支持扫码的平台这就是唯一入口） ---- */
let cookieBusy = false;
$('#mineCookieFold').onclick = () => {
  const box = $('#mineCookie');
  const open = !box.classList.contains('open');
  box.classList.toggle('open', open);
  $('#mineCookieFold').setAttribute('aria-expanded', open ? 'true' : 'false');
  if (open) setTimeout(() => { const ta = $('#mineCookieText'); if (ta) ta.focus(); }, 30);
};
/* 兜底的兜底：只在本地"放行或拦下"——空值 / 缺票据字段三类就地提示，不打后端。
   注意：只用于判断，不做任何裁剪或改写；真正发出去的永远是用户粘的整段原文
   （换票据时 cookie 里还可能要带 login_type 这类项，只留 uin+key 会丢东西）。
   QQ 的票据字段名是确定的（uin + qm_keyst/qqmusic_key），其它平台各写各的，本地只粗筛，真伪交给后端。 */
function cookieCheck(raw, p) {
  const s = String(raw || '').trim();
  if (!s) return { ok: false, msg: '先把 Cookie 粘进来' };
  if (p && p !== 'qq') {
    if (!/[=;]/.test(s)) return { ok: false, msg: '这不太像一段 Cookie：至少要看到 name=value 这样的键值对' };
    return { ok: true };
  }
  const FILL = '[^;\\s&]+';
  let uin = '', key = '';
  const takeU = t => { if (!uin) { const m = t.match(new RegExp('(?:^|[?&#;\\s])(?:qqmusic_)?uin=(' + FILL + ')')); if (m) uin = m[1]; } };
  const takeK = t => { if (!key) { const m = t.match(new RegExp('(?:^|[?&#;\\s])(?:qm_keyst|qqmusic_key|qm_keyst_key)=(' + FILL + ')')); if (m) key = m[1]; } };
  for (const seg of s.split(/[;\n\r]+/)) { takeU(seg); takeK(seg); }        // 分号/换行分隔的整段 Cookie
  takeU(s); takeK(s);                                                        // 整段是一个 URL / 一长串
  if (!uin || !key) return { ok: false, msg: '没在 Cookie 里找到 uin 或 qm_keyst/qqmusic_key，换一段再试' };
  return { ok: true };                                                       // 只表示"可以发"，不含任何裁剪后的内容
}
$('#mineCookieBtn').onclick = async () => {
  if (cookieBusy) return;
  const m = S.mine;
  if (!m) return;
  const key = m.key;
  const info = mpInfo(key);
  const ta = $('#mineCookieText'), btn = $('#mineCookieBtn'), err = $('#mineCookieErr');
  const raw = (ta.value || '').trim();                // 整段原文（trim 后）——后端自己解析成字典，保留所有 cookie 对
  const chk = cookieCheck(raw, key);                  // 本地只做放行/拦下
  if (!chk.ok) {
    err.textContent = chk.msg;
    err.classList.remove('hidden');
    ta.focus();
    return;
  }
  cookieBusy = true;
  mineCancelStatusRetry(true);
  m.loadErr = '';
  loginSay(m, '');
  btn.disabled = true;
  const was = btn.textContent;
  btn.textContent = '登录中…';
  err.classList.add('hidden');
  stopQrPoll();                                       // 粘 Cookie 就不要再轮询二维码了
  const seq = ++m.reqSeq;
  const ac = new AbortController();
  const timer = setTimeout(() => ac.abort(), 20000);   // 最长等 20 秒
  try {
    const d = await postTo(acct(key, 'cookie'), { cookie: raw.slice(0, 4096) }, ac.signal);
    if (m !== S.mine || m.reqSeq !== seq) return;      // 换平台/换号/取消：DOM 和状态都不许动
    const p = (d && (d.platform || (d.platforms && d.platforms[key]))) || {};
    const acc = pickPlat(Object.assign({ loggedIn: true }, p), null, info);
    if (!acc) throw new Error((d && d.error) || '登录成功但没拿到账号信息');
    if (d && d.platform) mpRaw.set(key, Object.assign({}, mpRaw.get(key) || {}, d.platform));
    mineResetData(m);                                  // 换号：上个账号的歌单/喜欢/推荐/FM/解析池一律不留
    m.account = acc;
    m.account.logged = true;
    m.expire = false; m.loadErr = ''; m.unknown = false;
    m.qr = null; m.qrEnd = 0; m.qrExpired = false; m.qrFail = false;
    ta.value = '';                                     // 粘进来的 Cookie 用完就从框里去掉
    clearCookieErr();
    openCookie(false);
    toast(`${info.label}登录成功${acc.nickname ? '：' + acc.nickname : ''}`);
    renderMineTabs();
    renderMine();
    await loadMineLists(m);
    if (m !== S.mine || m.reqSeq !== seq) return;
    if (!mineIsCollect(key) && mpInfo(key).supports.fm !== false) loadMineFm(MINE_FM_N, m);
  } catch (e) {
    if (m !== S.mine || m.reqSeq !== seq) return;      // 迟到的失败：不打扰新会话
    const msg = (e && e.name === 'AbortError') ? '登录超时（20 秒），稍后重试' : ((e && e.message) || '登录失败');
    err.textContent = msg;
    err.classList.remove('hidden');
  } finally {
    clearTimeout(timer);
    cookieBusy = false;                                // 这个是模块级的，必须解掉（否则新平台登不进去）
    if (m === S.mine) { btn.disabled = false; btn.textContent = was; }
  }
};
function clearCookieErr() {
  const err = $('#mineCookieErr');
  if (err) { err.textContent = ''; err.classList.add('hidden'); }
}


function loadSources(force) {
  if (S.srcPromise) return S.srcPromise;               // 正在拉: 把这一次的 promise 交回去, 让调用方等完
  if (S.srcReady && !force) return Promise.resolve();
  S.srcPromise = (async () => {
    S.srcLoading = true; S.srcError = '';
    renderChips();
    let d = null;
    try {
      d = await api('/api/sources');
    } catch (err) {
      S.srcReady = false;
      S.srcError = (err && err.message) ? err.message : '加载失败';
      S.srcLoading = false; renderChips();
      return;
    }
    const list = (d.sources || []).filter(s => s && s.id);   // id 就是接口 id, 不从显示名拼
    if (!list.length) {
      S.srcReady = false; S.srcError = '音源列表是空的';
      S.srcLoading = false; renderChips();
      return;
    }
    S.sources = list;
    const known = id => list.some(s => s.id === id);
    if (!S.srcTouched) {
      // 用户没动过才采用服务端那份; 服务端没给就取"常用国内"前 6 个 id
      let picked = (d.picked || []).filter(known);
      if (!picked.length) picked = list.filter(s => s.group === '常用国内').slice(0, 6).map(s => s.id);
      S.picked = new Set(picked);
    } else {
      S.picked = new Set([...S.picked].filter(known));   // 用户动过: 只清掉已经不存在于音源表的 id
    }
    S.size = d.size || 5;
    if (prefs().size) S.size = +prefs().size;            // 记住的"每源几首"
    $('#sizeSel').value = String(S.size);
    S.srcReady = true;
    S.srcLoading = false;
    renderChips();
  })().finally(() => { S.srcPromise = null; });
  return S.srcPromise;
}
function renderChips() {
  const box = $('#srcChips');
  if (!S.srcReady) {                                   // 音源表没到手: 显示状态/重试, 不是一个空 chip 区
    box.innerHTML = '';
    const b = document.createElement('button');
    b.className = 'chip';
    b.textContent = S.srcLoading ? '音源加载中…' : (S.srcError ? '音源加载失败，点这里重试' : '音源加载中…');
    b.disabled = S.srcLoading || !S.srcError;
    b.onclick = () => loadSources(true);
    box.appendChild(b);
    return;
  }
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
    S.srcTouched = true;                               // 用户动过勾选: 之后任何刷新都不许覆盖
    c.classList.toggle('on');
    updateSrcHint();
  });
  $('#moreSrc').textContent = S.showAllSrc ? '收起音源' : '更多音源';
  updateSrcHint();
}
/* 一个音源都没勾时把话说清楚(不靠"悄悄用默认 6 个音源"糊过去) */
function updateSrcHint() {
  const bar = $('#srcChips').parentElement;
  let tip = bar.querySelector('.src-tip');
  if (!S.srcReady || S.picked.size) { if (tip) tip.remove(); return; }
  if (!tip) { tip = document.createElement('span'); tip.className = 'muted src-tip'; bar.appendChild(tip); }
  tip.textContent = '还没选音源：点上面的按钮选一个再搜';
}
$('#moreSrc').onclick = () => { S.showAllSrc = !S.showAllSrc; renderChips(); };
$('#sizeSel').onchange = e => { S.size = +e.target.value; remember('size', S.size); };

/* ---------------------------------------------------------------- 列表同步 */
/* 列表同步: 内容签名变了就原地重填(解析中 -> 可试听 不用等切页刷新), 并闪一下 */
function syncList(box, items, opts) {
  const seen = new Set();
  const target = [];
  items.forEach((it, idx) => {
    const k = opts.key(it, idx);
    seen.add(k);
    let el = box.querySelector(`[data-k="${k}"]`);
    const sig = opts.sig ? String(opts.sig(it)) : '';
    if (!el) {
      el = opts.render(it, idx);
      el.dataset.k = k;
      el.dataset.sig = sig;
      if (idx < 10) el.style.setProperty('--i', idx);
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
    target.push(el);
  });
  [...box.children].forEach(el => { if (el.dataset.k && !seen.has(el.dataset.k)) el.remove(); });
  /* 按目标位置挪动节点(默认关: 只有声明 reorder 的列表才重排)。
     用 insertBefore 只移动位置不对的那些节点: 节点身份不变 ⇒ 勾选/焦点/滚动位置都保住,
     也不会像整页重画那样把正在播放的高亮、懒加载观察器丢掉。 */
  if (opts.reorder) {
    let cursor = box.firstChild;
    for (const el of target) {
      if (el === cursor) { cursor = cursor.nextSibling; continue; }
      box.insertBefore(el, cursor);
    }
  }
}
/* 一行网络歌曲的内容指纹: 后端把 pending 升级成可试听时, 指纹变化 -> 重填 */
const resolvingOf = it => !!(it.resolving || S.resolving.has(it.sid));
const trackSig = it => [it.pending, it.defer, resolvingOf(it), it.stream, it.unavailable, it.shortVersion,
  it.ext, it.size, it.lossless, it.qualityLabel, it.vipQualityVerified, it.duration, it.coverUrl, it.sourceLabel, it.orig].join('|');
const trackOpts = () => ({
  key: it => it.sid, sig: trackSig,
  reorder: true,                                   // 搜索列表按稳定键重排(其它列表不声明 = 维持旧行为)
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
        ${it.qualityLabel ? `<i class="tag quality" title="由当前登录账号实际取得，并通过完整音频范围校验的播放档位">${esc(it.qualityLabel)}</i>` : ''}
        ${it.shortVersion ? '<i class="tag warn" title="平台只交付了百余秒的短版，不代表完整原曲">短版</i>' : ''}
        ${it.orig === true ? '<i class="tag ori">原唱</i>' : ''}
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
  lyricUrl: `/api/lyric?sid=${it.sid}`, durationS: it.durationS || 0, sourceLabel: it.sourceLabel,
  sourceId: it.source || '', ext: it.ext, lossless: it.lossless,
  qualityLabel: it.qualityLabel || '', vipQualityVerified: it.vipQualityVerified === true,
});
/* 只负责"把一项解析到直链", 不碰队列也不换当前曲 —— 调用方自己决定放哪一条。
   这样"我的页/收藏/搜索"各自保住自己的队列, 不会被解析过程顶掉。 */
async function resolveItemUrl(it, tok) {
  if (!it) return null;
  if (!it.pending && !it.defer && it.stream) return it;
  if (it.unavailable || !it.sid) return null;
  const g = tok || PL.curTok;
  PL.resv.set(it.sid, g ? g.req : PL.req);
  S.resolving.add(it.sid); it.resolving = true; refreshTracks();
  toast(`正在解析「${it.name}」的下载地址…`);
  try {
    try { await post('/api/resolve', { sid: it.sid }); } catch (e) { }
    const t0 = Date.now();
    while (Date.now() - t0 < 45000) {
      await new Promise(r => setTimeout(r, 800));
      if (!reqSame(g)) { traceReq('resolve-abort', g, it.name || ''); return null; }   // 期间切歌/清空了: 别再用旧结果
      let d = null;
      try { d = await api('/api/item?sid=' + it.sid); } catch (e) { break; }
      const cur = d && d.item;
      if (!cur || cur.pending || cur.defer) continue;    // 还在解析: 继续等, 别急着把"解析中"撤掉
      if (!reqSame(g)) { traceReq('resolve-abort2', g, it.name || ''); return null; }
      Object.assign(it, cur);
      return cur.stream ? it : null;
    }
    if (!reqSame(g)) return null;
    it.defer = true; it.pending = false;
    return null;
  } finally {
    // 只清自己这一次的标记: 同一首又被点过一次的话, 那个新请求的"解析中"不能被这里撤掉
    if (PL.resv.get(it.sid) === (g ? g.req : PL.req)) {
      PL.resv.delete(it.sid);
      S.resolving.delete(it.sid); it.resolving = false; refreshTracks();
    }
  }
}
/* 搜索结果行: 队列按列表实际显示顺序建一次快照, 再在快照里定位这一行 */
function playSearchRow(it, tok) {
  const target = netTrack(it);
  if (playFromList(visibleResults().map(netTrack), target, '搜索结果', null, tok)) return true;
  const one = netTrack(it);                            // 筛选后看不见它了: 只这一条, 不借用别人的队列
  qidOf(one);
  S.queue = [one]; S.qi = 0;
  syncQueueCount();
  playTrack(one, S.queue, 0, tok);
  return true;
}
async function playItem(it, tok) {
  if (!it) return;
  if (tok && !reqSame(tok)) return traceReq('item-stale-in', tok, it.name || '');
  const g = tok || reqNew(netTrack(it));
  if (!it.pending && !it.defer && it.stream) return playSearchRow(it, g);
  if (it.unavailable) return toast('这首解析不到直链（可能是会员曲目）');
  const ok = await resolveItemUrl(it, g);
  if (!reqSame(g)) return traceReq('item-stale', g, it.name || '');
  if (ok) playSearchRow(it, g);
  else toast('解析超时或者这首拿不到直链，换个音源试试');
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
  el.innerHTML = `<div class="tile-copy"><div class="emoji">${esc(t.emoji || '♪')}</div><div class="tt">${esc(t.title)}</div>` +
    `<div class="ts">${esc(t.sub || '')}</div>` +
    `<div class="tq">${src && src.name ? '整张歌单 · ' + esc(src.name).slice(0, 22) : '整张歌单 · 100 首'}</div></div>`;
  el.onclick = () => openTopic(t);
  return el;
}
function chartCard(c, i) {
  const el = document.createElement('button');
  el.className = 'topic';
  el.style.setProperty('--hue', 210 + (i * 26));
  el.style.setProperty('--i', i);
  el.dataset.k = c.id;
  el.innerHTML = `<div class="tile-copy"><div class="emoji">${esc(c.emoji || '📀')}</div><div class="tt">${esc(c.title)}</div><div class="ts">${esc(c.sub || '')} · 榜单</div></div>`;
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
    if (S.view === 'reco') lgSync();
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
  if (on) lgRowsIn('reco');   // [本地补丁] 展开时让列表错峰入场(行是收起时建好的)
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
/* ---- 操作序号: 每次"新搜索/新榜单/新推荐"都 ++, 所有异步回调先核对 ----
   迟到的创建响应、轮询响应、错误、慢刷新都认不出自己, 不会写 UI,
   也不许清掉新任务的计时器(每个操作的计时器挂在它自己身上)。 */
const SEARCH_SOFT_MS = 180000;          // 单个搜索最多快轮询 3 分钟, 之后转慢刷, 不永久转圈
const SEARCH_LIST_MS = 300000;          // 慢刷总时长上限
function stopSearchOp(quiet) {
  const o = S.op;
  if (!o) return;
  o.dead = true;
  clearTimeout(o.pollTimer); clearTimeout(o.listTimer); clearTimeout(o.softTimer);
  if (S.op === o) S.op = null;
  if (!quiet) setStatus(`已停止 · ${S.results.length} 条`, 'warn');
}
const opAlive = o => !!o && S.op === o && !o.dead;
function newSearchOp(label, kw, srcs, n) {
  stopSearchOp(true);
  S.opSeq += 1;
  const o = { seq: S.opSeq, label: label || '', kw: kw || '', srcs: (srcs || []).slice(), n: n || 0,
              kind: kw ? 'search' : 'job',
              jid: '', pollTimer: null, listTimer: null, softTimer: null, fails: 0, soft: false,
              dead: false, err: '', t0: Date.now() };
  S.op = o;
  return o;
}
const opUrl = o => `/api/search?kw=${encodeURIComponent(o.kw)}&srcs=${o.srcs.join(',')}&n=${o.n}`;
const srcLabel = id => { const s = (S.sources || []).find(x => x.id === id); return (s && s.label) || id; };
/* 只按接口给的 progress 分类, 不猜原因: running 还在跑 / error 失败 / empty 没结果 / 其它算有结果 */
function srcStats(d) {
  const p = (d && d.progress) || {};
  const out = { ok: [], empty: [], failed: [], running: [] };
  Object.keys(p).forEach(k => {
    const v = String(p[k] == null ? '' : p[k]);
    if (v === 'running') out.running.push(k);
    else if (v.indexOf('error') === 0) out.failed.push(k);
    else if (v === 'empty') out.empty.push(k);
    else out.ok.push(k);
  });
  return out;
}
function startJobPolling(jid, interval, op) {
  op = op || newSearchOp('');               // 榜单/推荐/深链: 自己算一次操作, 和关键词搜索互不抢
  if (!opAlive(op)) return;
  op.jid = jid;
  S.job = jid; S.jid = jid;
  S.results = [];
  S.checked.clear();
  $('#results').innerHTML = '';
  $('#resEmpty').classList.add('hidden');
  op.softTimer = setTimeout(() => { if (opAlive(op)) op.soft = true; }, SEARCH_SOFT_MS);
  const tick = async () => {
    if (!opAlive(op)) return;                        // 旧任务: 连状态栏都不碰
    let d = null;
    try { d = await api('/api/search/' + jid); }
    catch (err) {
      if (!opAlive(op)) return;
      op.fails += 1;
      if (op.fails <= 3) { op.pollTimer = setTimeout(tick, Math.min(8000, (interval || 800) * (op.fails + 1))); return; }
      // 有限重试用完: 保留已拿到的结果, 说清是刷新失败, 不写成"没搜到"
      setStatus(`刷新失败 · 已有 ${S.results.length} 条`, 'err');
      showResultEmpty('refresh');
      return;
    }
    if (!opAlive(op) || S.job !== jid) return;        // 序号或 job 对不上: 丢掉这次响应
    op.fails = 0;
    S.results = d.results || [];
    S.label = d.label || d.keyword || '';
    // 深链/刷新恢复进来的搜索任务: 后端会告诉我们关键词, 这样排序依据还是"提交时的关键词"
    if (!op.kw && d.kind === 'search' && d.keyword) { op.kw = d.keyword; op.kind = 'search'; }
    const st = srcStats(d);
    const done = !!d.done;
    setStatus(done ? `完成 · ${S.results.length} 条`
                   : (op.soft ? `部分音源还没回 · 已有 ${S.results.length} 条` : `搜索中 · 已有 ${S.results.length} 条`),
              done ? 'ok' : (op.soft ? 'warn' : 'busy'));
    $('#cntText').textContent = done
      ? `已选 ${S.checked.size} / ${S.results.length}`
      : `${d.note || '搜索中'} · 已出 ${S.results.length} 首`;
    renderResults();
    if (!done && !op.soft) { op.pollTimer = setTimeout(tick, interval || 800); return; }
    if (done && !S.results.length) showResultEmpty('empty', st);
    startListRefresh(op);                            // 还有没解析好的行: 接着慢速刷, 补一个亮一个
  };
  tick();
}
/* ============================ 关键词搜索的稳定排序 ============================
   实际能取到的字段(第 4 轮先核对过, 别假定都存在):
     name/singer/album/durationS/source/sourceLabel/uid —— 一直有(uid = 稳定标识)
     rank —— 该歌在本平台本次返回列表里的下标 = 平台自己的相关度名次
     pop/popKind —— 只有平台真的给了可比热度才是数字, 否则 null(不拿时长/码率/返回次序冒充热度)
     orig —— 只有可靠元数据能确认"原唱标准版"才 true、确认不是才 false, 其余 null(缺证据不贴标)
   分级比较: 每一级是元组里固定的一格, 不做加权总分 ⇒ 比较关系可传递(A>B,B>C ⇒ A>C)。
     1 意图: 歌名精确/部分/不中 → 点名歌手是否满足 → 点名版本是否满足
     2 作品: 已确认原唱标准版 → 未确认/普通版 → 非点名的现场/翻唱/伴奏/变速等版本
     3 热度: 只有同批热度口径完全一致(同 popKind 且覆盖过半)才按热度比; 否则退回
             "平台内原始名次 + 固定音源顺序"稳定交错。缺热度是降级策略, 不伪造。
     4 兜底: uid(稳定标识), 绝不用返回先后
   排序只作用于关键词搜索; 榜单/推荐/歌单保持各自顺序。 */
const VER_MARKS = [
  [/^(live|演唱会|现场|现场版|live版|不插电|unplugged)$/i, 'live'],
  [/^(伴奏|纯伴奏|纯音乐|instrumental|off ?vocal|karaoke|伴唱)$/i, 'inst'],
  [/^(翻唱|cover|女声翻唱|男声翻唱)$/i, 'cover'],
  [/^(remix|混音|dj|dj版|电音版)$/i, 'remix'],
  [/^(加速|慢速|变速|调教|sped ?up|slowed)$/i, 'speed'],
  [/^(女声版|男声版|温柔女声版|童声版|钢琴版|吉他版|纯享版|片段|剪辑版|demo|试听版|铃声版)$/i, 'variant'],
  // 括号里以"版"结尾的短标记(女声独唱版/温柔女声版/剧场版…): 只认括号段或独立词, 不认歌名里的字
  [/^[^()（）\[\]【】]{1,8}版$/, 'variant'],
];
const STD_MARKS = new Set(['live', 'inst', 'cover', 'remix', 'speed', 'variant']);
const hwAscii = s => s.replace(/[\uFF01-\uFF5E]/g, c => String.fromCharCode(c.charCodeAt(0) - 0xFEE0));
const normText = s => hwAscii(String(s == null ? '' : s))
  .replace(/[\u3000\s]+/g, ' ').replace(/[‘’“”]/g, "'").trim().toLowerCase();
/* 版本词只在"括号里或独立词"里认: 歌名本身自带的字不算版本, 标题里自称"原唱"更不算可靠证据 */
function verTagsOf(text) {
  const out = new Set();
  const t = hwAscii(String(text == null ? '' : text));
  const segs = [];
  t.replace(/[(（\[【]([^)）\]】]*)[)）\]】]/g, (m, g) => { segs.push(g); return ' '; })
   .split(/[\s,，、/·\-–—]+/).forEach(x => segs.push(x));
  segs.forEach(seg => {
    const s = normText(seg);
    if (!s || s.length > 12) return;
    for (const [re, tag] of VER_MARKS) if (re.test(s)) { out.add(tag); return; }
  });
  return out;
}
const titleKey = name => normText(String(name == null ? '' : name)
  .replace(/[(（\[【][^)）\]】]*[)）\]】]/g, ' ').replace(/[\s·\-–—]+/g, ''));
/* 关键词里哪部分是歌手、哪部分是歌名、点名了哪个版本(歌手=出现在本批某个歌手字段里的词) */
function intentModel(kw, items) {
  const toks = normText(kw).split(/[\s,，、/]+/).filter(Boolean);
  const ver = new Set();
  toks.forEach(t => verTagsOf(t).forEach(v => ver.add(v)));
  const body = toks.filter(t => !verTagsOf(t).size);
  const singers = new Set();
  body.forEach(t => { if (items.some(it => normText(it.singer).includes(t))) singers.add(t); });
  const titleToks = body.filter(t => !singers.has(t));
  return { ver, singers, titleToks, kwTitle: titleToks.join('') };
}
function popModeOf(items) {
  const withPop = items.filter(it => typeof it.pop === 'number' && it.popKind);
  const kinds = new Set(withPop.map(it => it.popKind));
  if (kinds.size === 1 && withPop.length >= Math.max(2, Math.ceil(items.length / 2))) {
    return { mode: 'pop', kind: [...kinds][0], withPop: withPop.length, total: items.length };
  }
  return { mode: 'rank', mixed: kinds.size > 1, kinds: [...kinds], withPop: withPop.length, total: items.length };
}
const srcOrderIdx = () => { const m = new Map(); (S.sources || []).forEach((s, i) => m.set(s.id, i)); return m; };
/* 只给关键词搜索排序: 榜单/推荐/歌单有自己的顺序, 一律不碰 */
const sortActive = () => !!(S.op && S.op.kind === 'search' && S.op.kw);
function searchOrder(items) {
  const list = items.slice();                         // 副本: 绝不原地改动 S.results
  if (!sortActive() || list.length < 2) { S.popMode = { mode: 'off', total: list.length }; return list; }
  const im = intentModel(S.op.kw, list);
  const pm = popModeOf(list);
  S.popMode = pm;
  const srcIdx = srcOrderIdx();
  const keyOf = it => {
    const nm = normText(it.name), tk = titleKey(it.name);
    const nameTier = !im.titleToks.length ? 0
      : (im.kwTitle && tk === im.kwTitle) ? 0
        : im.titleToks.every(t => nm.includes(t) || tk.includes(t)) ? 1 : 2;
    const singerTier = !im.singers.size ? 0
      : ([...im.singers].every(t => normText(it.singer).includes(t)) ? 0 : 2);
    const vt = verTagsOf(it.name);
    const verTier = !im.ver.size ? 0 : ([...im.ver].every(v => vt.has(v)) ? 0 : 2);
    const nonStd = [...vt].some(v => STD_MARKS.has(v));
    const origTier = (it.orig === true && !nonStd) ? 0 : 1;        // 1 = 未确认或普通版
    const verPenalty = im.ver.size ? (verTier === 0 ? 0 : 1) : (nonStd ? 1 : 0);
    let popFlag = 0, popVal = 0;
    if (pm.mode === 'pop') {
      const has = typeof it.pop === 'number' && it.popKind === pm.kind;
      popFlag = has ? 0 : 1;                                       // 缺热度的降级到后面, 不伪造数值
      popVal = has ? -it.pop : 0;
    }
    const rank = (typeof it.rank === 'number' && it.rank >= 0) ? it.rank : 9999;
    const so = srcIdx.has(it.source) ? srcIdx.get(it.source) : 999;
    return [nameTier, singerTier, verTier, origTier, verPenalty, popFlag, popVal, rank, so, String(it.uid || it.sid || '')];
  };
  const cache = new Map();
  const k = it => { let v = cache.get(it); if (!v) { v = keyOf(it); cache.set(it, v); } return v; };
  list.sort((a, b) => {
    const ka = k(a), kb = k(b);
    for (let i = 0; i < ka.length; i++) {
      if (ka[i] < kb[i]) return -1;
      if (ka[i] > kb[i]) return 1;
    }
    return 0;
  });
  return list;
}
function filterResults() {
  if (S.filter === 'lossless') return S.results.filter(r => r.lossless);
  if (S.filter === 'playable') return S.results.filter(r => r.stream);
  return S.results.slice();                            // 全部: 待解析/不可用的也照原样列出来
}
/* 过滤 + 排序后的有序副本: renderResults / 点歌 / #playAll / 自动接歌 共用同一个顺序 */
function visibleResults() {
  return searchOrder(filterResults());
}
/* 行号(--i 与 data-idx)跟着重排后的位置走 */
function syncRowIdx(box) {
  [...box.children].forEach((el, i) => {
    if (el.dataset.idx !== String(i)) el.dataset.idx = String(i);
    if (i < 10) el.style.setProperty('--i', String(i)); else el.style.removeProperty('--i');
  });
}
/* 只读探针: 给验收脚本和排查用, 不改任何状态 */
window.ddOrderProbe = () => {
  const items = visibleResults();
  return {
    keyword: (S.op && S.op.kw) || '',
    popMode: S.popMode || null,
    filter: S.filter,
    sorted: items.map(it => it.sid),
    dom: [...document.querySelectorAll('#results .row')].map(el => el.dataset.k),
    playable: items.filter(r => r.stream).map(r => r.sid),
    arrival: S.results.map(it => it.sid),          // S.results 的到达顺序: 排序不该动它
    detail: items.map(it => ({ sid: it.sid, name: it.name, singer: it.singer, rank: it.rank,
                               pop: it.pop, popKind: it.popKind, orig: it.orig, stream: !!it.stream })),
  };
};
function applyFilter(key) {
  S.filter = key || 'all';
  remember('filter', S.filter);                      // 记住用户选的筛选, 下次进来还是它
  $$('#filters .chip').forEach(c => c.classList.toggle('active', c.dataset.filter === S.filter));
  renderResults();
}
function renderResults() {
  const box = $('#results');
  const items = visibleResults();                    // 有序副本(排序只作用于关键词搜索)
  syncList(box, items, trackOpts());
  ensureLazyObs();
  syncRowIdx(box);
  if (items.length) { $('#resEmpty').classList.add('hidden'); return; }
  if (S.results.length) resultEmptyFiltered(S.results.length);   // 有结果, 是这个筛选下看不到
}
function resultEmptyFiltered(total) {
  const box = $('#resEmpty');
  box.innerHTML = '';
  const s = document.createElement('span');
  s.textContent = `共找到 ${total} 首，当前筛选下为 0 首。`;
  const b = document.createElement('button');
  b.className = 'ghost'; b.textContent = '查看全部';
  b.onclick = () => applyFilter('all');
  box.appendChild(s); box.appendChild(b);
  box.classList.remove('hidden');
}
/* 空状态只说有证据的话: 哪些源失败(progress=error)、哪些源没结果(empty)、哪些还没回(running) */
function showResultEmpty(kind, st) {
  const box = $('#resEmpty');
  if (S.results.length) return resultEmptyFiltered(S.results.length);
  box.innerHTML = '';
  const add = (text, act) => {
    if (text) { const s = document.createElement('span'); s.textContent = text; box.appendChild(s); }
    if (act) {
      const b = document.createElement('button');
      b.className = 'ghost'; b.textContent = act.label; b.onclick = act.fn;
      box.appendChild(b);
    }
  };
  if (kind === 'refresh') {
    add('结果刷新失败，先显示已经拿到的部分。', { label: '重试', fn: () => { const o = S.op; if (o && o.jid) startJobPolling(o.jid, 800, o); } });
  } else if (kind === 'search-fail') {
    add(`搜索请求出错：${(S.op && S.op.err) || '网络或服务异常'}。`, { label: '重新搜索', fn: () => doSearch() });
  } else {
    const parts = [];
    if (st && st.failed.length) parts.push(`${st.failed.map(srcLabel).join('、')} 失败了`);
    if (st && st.empty.length) parts.push(`${st.empty.map(srcLabel).join('、')} 没有结果`);
    if (st && st.running.length) parts.push(`${st.running.map(srcLabel).join('、')} 还没返回`);
    if (parts.length) add(`${parts.join('；')}。`, { label: '换个关键词', fn: () => $('#kw').focus() });
    else add('没搜到结果，换个关键词或音源试试。', null);
  }
  box.classList.remove('hidden');
}
/* ---------------- 可视区懒解析: 滚到哪一行就解析哪一行 ----------------
   榜单/歌单打开时后端只先解析头 12 首, 剩下的等这里的可视区请求(批量走快通道),
   所以首屏几秒就能放; 没滚到的地方交给后台慢慢补。 */
const lazySeen = new WeakSet();
let lazyObs = null, lazyBuf = new Set(), lazyTimer = null, lazyBusy = false;
function lazyPool() {
  const m = new Map();
  [...S.results, ...S.taste].forEach(it => { if (it && it.sid) m.set(it.sid, it); });
  if (S.mine) S.mine.pool.forEach((it, sid) => { if (it && it.sid && !m.has(sid)) m.set(sid, it); });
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
  startListRefresh(S.op);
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
/* 慢刷的计时器挂在"当前操作"身上(不再是一个全局变量): 旧操作既拦不住新操作, 也清不掉新操作的计时器 */
function listHasPending() {
  return S.results.some(it => !it.stream && !it.unavailable && (it.pending || it.defer));
}
function startListRefresh(op) {
  op = op || S.op;
  if (!opAlive(op) || op.listTimer) return;
  const jid = op.jid;
  const tick = async () => {
    op.listTimer = null;
    if (!opAlive(op) || S.job !== jid) return;
    if (!listHasPending() || Date.now() - op.t0 > SEARCH_LIST_MS) return;
    try {
      const d = await api('/api/search/' + jid);
      if (!opAlive(op) || S.job !== jid) return;
      if (d.results) S.results = d.results;
      S.label = d.label || d.keyword || S.label;
      if (d.done) setStatus(`完成 · ${S.results.length} 条`, 'ok');
      $('#cntText').textContent = d.done
        ? `已选 ${S.checked.size} / ${S.results.length}`
        : `${d.note || '搜索中'} · 已出 ${S.results.length} 首`;
      renderResults();
    } catch (e) { }
    if (opAlive(op)) op.listTimer = setTimeout(tick, 3500);
  };
  op.listTimer = setTimeout(tick, 3500);
}
$('#filters').onclick = e => {
  const b = e.target.closest('.chip'); if (!b) return;
  applyFilter(b.dataset.filter);                     // S.filter / 按钮 / 空状态 一起切
};
async function doSearch() {
  const kw = $('#kw').value.trim();
  if (!kw) { toast('先输入关键词'); return; }
  showSearchView();
  const op = newSearchOp(kw, kw, [...S.picked], S.size);   // 序号在发请求之前就生成
  if (!S.srcReady) {                                       // 音源表没到手: 先补一次, 不靠空 srcs 糊过去
    await loadSources(true);
    if (!opAlive(op)) return;
    if (!S.srcReady) { setStatus('音源还没加载好', 'err'); toast('音源列表没加载出来，点音源区那个按钮重试'); return; }
    op.srcs = [...S.picked];                               // 用补到手的音源表这一刻的勾选
  }
  if (!op.srcs.length) {                                   // 一个都没选: 明确让他选, 不让后端悄悄回退成默认 6 个源
    setStatus('先选音源', 'warn');
    updateSrcHint();
    toast('先在上面的音源里点一个选中');
    return;
  }
  S.results = []; S.checked.clear();                       // 新搜索开始: 立刻把上一次的列表清掉
  $('#results').innerHTML = '';
  $('#resEmpty').classList.add('hidden');
  setStatus('搜索中…', 'busy');
  $('#cntText').textContent = `${kw} · 搜索中`;
  try {
    const d = await api(opUrl(op));
    if (!opAlive(op)) return;                              // 迟到的创建响应: 丢掉
    startJobPolling(d.job, 800, op);
  } catch (err) {
    if (!opAlive(op)) return;
    op.err = (err && err.message) ? err.message : '';
    setStatus('搜索失败', 'err');
    showResultEmpty('search-fail');
    toast('搜索失败: ' + (op.err || '未知错误'));
  }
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
async function enqueueDownloads(sids, label) {
  if (!sids || !sids.length) { toast('没有可下载的条目'); return null; }
  try {
    const d = await post('/api/download', { sids });
    const tasks = (d && Array.isArray(d.tasks)) ? d.tasks : [];
    if (!tasks.length) { toast('这首歌暂时无法加入下载队列，请换一首或稍后重试'); return null; }
    toast(`已加入 ${tasks.length} 个下载任务${label ? '：' + label : ''}`);
    showView('tasks');
    pollTasks(true);
    return tasks;
  } catch (err) { toast('下载失败: ' + err.message); return null; }
}
async function downloadSids(sids, label) {
  return enqueueDownloads(sids, label);
}
/* 平台歌单 / 喜欢 / 每日推荐 / FM 的曲目只有歌名、歌手等元数据，没有搜索列表的 sid。
   下载时先用 /api/reopen 取回这首歌的在线会话，再把 sid 交给同一个下载队列。
   已预取到会话的直接复用；播放/预取标记为 unavailable 的会话没有待解析元数据，重新开一次再试。 */
async function downloadMineTrack(t, el) {
  const m = S.mine;
  if (!m || !t || !t.name) { toast('这首歌缺少可下载的歌名'); return; }
  const key = mineSig(t);
  const lock = mineDlKey(m, t);
  if (mineDownloading.has(lock)) return toast('这首正在准备下载…');
  const btn = el && el.querySelector('[data-act=dl]');
  mineDownloading.add(lock);
  if (btn) { btn.disabled = true; btn.title = '正在准备下载…'; }
  try {
    let hit = m.pool.get(key);
    if (!hit || !hit.sid || hit.unavailable) {
      const r = await post('/api/reopen', reopenBody(t));
      if (r && r.kind === 'local') {
        toast(`「${t.name}」已经在本地曲库，不用重复下载`);
        return;
      }
      const it = r && r.item;
      if (!it || !it.sid) throw new Error((r && r.error) || '音源里没找到这首，可能下架了');
      hit = Object.assign({}, it, { sig: key });
      m.pool.set(key, hit);
      if (m === S.mine) refreshMineRows();
    }
    await enqueueDownloads([hit.sid], t.name);
  } catch (err) {
    toast(`「${t.name}」下载失败: ${(err && err.message) || '没有找到可下载的音源'}`);
  } finally {
    mineDownloading.delete(lock);
    if (btn) { btn.disabled = false; btn.title = '下载这一首'; }
    if (m === S.mine) refreshMineRows();   // 期间若重画过行，也要把新按钮恢复可点
  }
}
const pctOf = t => Math.max(0, Math.min(100, +(t && t.pct) || 0));
function taskRow(t, i) {
  const el = document.createElement('div');
  el.className = 'row task';
  el.dataset.state = t.state || '';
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
      // 下载线程会经过“解析中”（parsing），它同样是进行中的任务；以前只数 queued/downloading，
      // 恰好停在 parsing 的那次轮询会让定时器直接停掉，页面看起来一直卡在“解析中”。
      const act = S.tasks.filter(t => t.state !== 'done' && t.state !== 'failed').length;
      const done = S.tasks.filter(t => t.state === 'done').length;
      $('#taskBadge').textContent = act ? String(act) : '';
      $('#taskSummary').textContent = S.tasks.length ? `${S.tasks.length} 个任务 · 进行中 ${act} · 完成 ${done}` : '暂无下载任务';
      $('#taskEmpty').classList.toggle('hidden', S.tasks.length > 0);
      syncList($('#taskList'), S.tasks, { key: t => t.tid, render: taskRow, update: (el, t) => {
        // 进度数字变了只需改进度条；状态变了必须重画整行，否则“解析中”会一直挂到手动刷新。
        const state = t.state || '';
        if (el.dataset.state !== state) {
          const next = taskRow(t);
          next.dataset.k = el.dataset.k;
          next.style.setProperty('--i', el.style.getPropertyValue('--i') || '0');
          el.replaceWith(next);
          return;
        }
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
  el.querySelector('[data-act=play]').onclick = e => { e.stopPropagation(); playLocalRow(it); };
  el.querySelector('[data-act=lyric]').onclick = async e => {
    e.stopPropagation();
    playLocalRow(it);
    setTimeout(() => { if (!S.fs) openFs(); }, 260);
  };
  el.querySelector('[data-act=reveal]').onclick = e => { e.stopPropagation(); post('/api/reveal', { path: it.path }); };
  el.querySelector('[data-act=more]').onclick = e => { e.stopPropagation(); openRowMenu(it, e.currentTarget); };
  el.querySelector('[data-act=del]').onclick = e => { e.stopPropagation(); deleteItems([it.id]); };
  el.ondblclick = () => playLocalRow(it);
  return el;
}
/* 本地库里"当前看得见的那一份"(带筛选) —— 点歌/播放全部都按这个顺序, 不按内存里的全量顺序 */
function libVisible() {
  const q = (S.libFilter || '').trim().toLowerCase();
  return q ? S.library.filter(it => [it.title, it.artist, it.album, it.rel].join(' ').toLowerCase().includes(q)) : S.library;
}
function playLocalRow(it) {
  playFromList(libVisible().map(libTrack), libTrack(it), '本地库');
}
function renderLibrary() {
  const items = libVisible();
  const q = (S.libFilter || '').trim();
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
  libVisible().forEach(it => S.libChecked.add(it.id));
  renderLibrary();
};
$('#libSelNone').onclick = () => { S.libChecked.clear(); renderLibrary(); };
$('#libDel').onclick = () => deleteItems([...S.libChecked]);
$('#libPlayAll').onclick = () => {
  const items = libVisible();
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
/* 没有 url 的条目绝不能塞进播放器(audio.src = undefined 会让整条播放链断掉):
   按它自己的来源走正确入口 —— 本地 / 收藏 / 待解析的网络曲 / 我的页占位。 */
function playEntryFallback(t, tok) {
  if (!t) { toast('没有可播放的曲目'); return false; }
  if (tok && !reqSame(tok)) return traceReq('fallback-stale', tok, t.name || '');
  const g = tok || reqNew(t);
  if (t.kind === 'local' && t.id) {
    setStatus('本地曲目准备中…', 'busy');
    libFull(t.id).then(it => {
      if (!reqSame(g)) return traceReq('local-full-stale', g, t.name || '');
      playTrack(libTrack(it), S.queue, locateEntry(S.queue, t), g);
    });
    return true;
  }
  if (t.kind === 'fav' && t.song) {
    const i = locateEntry(S.queue, t);
    playFav(t, S.queue, i >= 0 ? i : -1, g);
    return true;
  }
  if (t.mineKey || (t.kind === 'net' && !t.sid && t.name)) {
    mineUpgradeEntry(t, g).then(ok => {
      if (!ok || !reqSame(g)) return traceReq('mine-entry-stale', g, t.name || '');
      const j = locateEntry(S.queue, t);
      if (j >= 0) playQueueAt(j, S.queue[j], g);
    });
    return true;
  }
  if (t.sid) {
    const it = (S.results || []).find(x => x.sid === t.sid) || (S.taste || []).find(x => x.sid === t.sid)
      || PL.pool.get(t.sid) || null;
    if (it) { playItem(it, g); return true; }
    toast('这首还没解析到直链，回列表里点它一下');
    return false;
  }
  toast('这条没有可播放的地址');
  return false;
}
/* 播队列里的某一条(队列和下标已经定好): 有地址就直接放, 没地址交给它自己的解析入口 */
function playTrackEntry(entry, label, tok) {
  if (!entry) { toast('队列里没有这一条'); return false; }
  if (entry.url) {
    playTrack(entry, S.queue, S.qi, tok);
    if (label) toast(`播放「${label}」共 ${S.queue.length} 首`);
    return true;
  }
  if (label) toast(`播放「${label}」共 ${S.queue.length} 首（这一首要先解析）`);
  return playEntryFallback(entry, tok);
}
/* 队列位置落到这一条: 点歌/切歌不管这条要不要先解析, 下标都立刻指向它 ——
   下一次"下一首"就从最新目标往下走, 不会退回上一次的位置。 */
function settleQueuePos(track, queue, index) {
  S.cur = track;
  if (queue && queue.length) {
    S.queue = queue;
    qidOf(track);
    // 点当前队列的第 i 项就沿用队列并更新下标; index 没给/越界时按稳定身份在队列里重新定位
    let i = (Number.isInteger(index) && index >= 0 && index < queue.length && queue[index] === track) ? index
      : locateEntry(queue, track);
    if (i < 0) i = (Number.isInteger(index) && index >= 0 && index < queue.length) ? index : 0;
    noteHistory(S.qi);
    S.qi = i;
  } else {
    // 不带队列: 队列里已经有这首(哪怕是另一个对象/同一首重复入队)就沿用队列, 只同步下标, 不缩成一首
    const i = locateEntry(S.queue, track);
    if (i >= 0) { noteHistory(S.qi); S.qi = i; }
    else { noteHistory(S.qi); qidOf(track); S.queue = [track]; S.qi = 0; }
  }
  syncQueueCount();       // 点歌/切歌常常会把队列换成列表快照(抽屉关着也算队列变了)
}
function playTrack(track, queue, index, tok) {
  if (!track) { toast('没有可播放的曲目'); return; }
  if (tok && !reqSame(tok)) return traceReq('play-stale', tok, track.name || '');   // 迟到的调用: 交给新请求的人去放
  const g = tok || reqNew(track);                          // 链路里传来的令牌沿用, 否则这一次就是新请求
  if (!String(track.url || '').trim()) {
    // 还没解析的条目: 队列和下标先落到这一条(下一次切歌就以它为起点), 解析交给它自己的入口
    settleQueuePos(track, queue, index);
    paintNow(track);
    return playEntryFallback(track, g);
  }
  settleQueuePos(track, queue, index);
  initAudioGraph();
  // 放的不再是私人FM 队列里的歌（换成榜单/本地/搜索了）就别再自动续FM，免得把别人的队列顶掉
  if (S.mineFmOn && !(S.queue || []).some(x => trackKey(x) === trackKey(track))) S.mineFmOn = false;
  audio.src = track.url;
  audio.load();
  clearTimeout(PL.stall);
  PL.curTok = g;
  PL.load = (PL.load || 0) + 1;             // 新的媒体加载: ended/error 的一次性标记跟着这次加载走
  PL.errLoad = -1;
  if (String(track.url || '').includes('/api/stream')) {
    // 有的音源直链会"连上但不给数据", 12 秒还没动静就当它坏了
    PL.stall = setTimeout(() => {
      if (!reqSame(g)) return traceReq('stall-stale', g, track.name || '');
      if (audio.currentTime > 0.2 || PL.retried === trackKey(S.cur)) return;
      if (S.cur && trackKey(S.cur) === trackKey(track)) retryStale(track, g);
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
  list.forEach(qidOf);
  const i = (Number.isInteger(idx) && idx >= 0 && idx < list.length) ? idx : 0;
  S.queue = list; S.qi = i;
  syncQueueCount();
  playTrack(list[i], list, i);
  toast(`播放「${label}」共 ${list.length} 首`);
}
function updateNowPlaying() {
  const t = S.cur;
  if (!t) return;
  $('#npTitle').textContent = t.name || '未命名';
  $('#npArtist').textContent = [t.singer, t.sourceLabel, t.vipQualityVerified ? t.qualityLabel : ''].filter(Boolean).join(' · ');
  const cv = $('#npCover');
  cv.style.backgroundImage = t.cover ? `url(${t.cover})` : '';
  $('#fsTitle').textContent = t.name || '未命名';
  $('#fsArtist').textContent = t.singer || '—';
  $('#fsCd').textContent = [t.album, t.sourceLabel, t.vipQualityVerified ? t.qualityLabel : (t.lossless ? '无损' : (t.ext || '').toUpperCase())].filter(Boolean).join(' · ');
  $('#fsCover').src = t.cover || '';
  $('#fsGlow').style.backgroundImage = t.cover ? `url(${t.cover})` : '';
  $('#fsCoverBox').style.visibility = t.cover ? 'visible' : 'hidden';
  reportTraySong([t.name, t.singer].filter(Boolean).join(' - '));
  refreshPlaybackSourceUI();
  dlKick();
}
function markPlayingRows() {
  $$('.row.track').forEach(el => el.classList.toggle('playing', !!(S.cur && S.cur.kind === 'net' && el.dataset.k === S.cur.sid)));
  $$('.row.lib').forEach(el => el.classList.toggle('playing', !!(S.cur && S.cur.kind === 'local' && el.dataset.k === S.cur.id)));
}
function togglePlay() {
  if (!S.cur) {
    // 没在放歌: 拿当前页面看到的列表快照当队列(页面上没点过任何条目, 别只塞一首进去)
    const vis = visibleResults().map(netTrack);
    const first = vis.find(t => t.url);
    if (first) return playFromList(vis, first, '搜索结果');
    if (S.library.length) return playFromList(S.library.map(libTrack), libTrack(S.library[0]), '本地库');
    return toast('先选一首歌');
  }
  if (audio.paused) { initAudioGraph(); audio.play().catch(() => { }); } else audio.pause();
}
/* 手动切歌的候选: 排除当前项; 明确放不了的(unavailable)尽量跳过; 随机模式必须换到别的项 */
function switchPlan(dir, opts) {
  const n = S.queue.length;
  if (!n) return { err: 'empty' };
  const cur = (Number.isInteger(S.qi) && S.qi >= 0 && S.qi < n) ? S.qi : 0;
  if (n === 1) return { err: 'single' };
  const picks = [];
  for (let step = 1; step < n; step++) {
    const i = dir > 0 ? (cur + step) % n : (cur - step + n * step) % n;
    if (i === cur || picks.includes(i)) continue;
    picks.push(i);
  }
  const ok = picks.filter(i => usableEntry(S.queue[i]));
  const use = ok.length ? ok : picks;
  if (opts && opts.random) return { from: cur, i: use[Math.floor(Math.random() * use.length)], skipped: 0, n };
  const skipped = use.length ? picks.indexOf(use[0]) : 0;
  return { from: cur, i: use[0], skipped, n };
}
function nextTrack(auto, tok) {
  if (tok && !reqSame(tok)) return traceReq('next-stale', tok);      // 迟到的自动续播: 用户已经点了别的
  const auto_ = !!auto;
  const shuffle = S.loop === 'shuffle';
  const plan = switchPlan(1, { random: shuffle });
  if (plan.err === 'empty') { reqNew(null); if (!auto_) toast('播放列表还是空的：先在列表里点一首歌'); return false; }
  if (plan.err === 'single') {
    if (!auto_) { toast('播放列表里只有这一首，没有下一首可切'); return false; }
    playTrackEntry(S.queue[S.qi] || S.queue[0], '', tok);   // 自然播完 + 列表循环: 就这一首就重放它
    return true;
  }
  if (plan.from !== S.qi) noteHistory(S.qi);
  S.qi = plan.i;
  const g = tok || reqNew(S.queue[S.qi]);            // 这一次切歌只开一个请求号(目标就是它), 内部不再 ++
  playTrack(S.queue[S.qi], S.queue, S.qi, g);
  if (auto_) toast('下一首');
  else if (plan.skipped) toast(`下一首：跳过 ${plan.skipped} 首放不了的`);
  return true;
}
function prevTrack() {
  const plan = switchPlan(-1, { random: S.loop === 'shuffle' });
  if (plan.err === 'empty') { reqNew(null); toast('播放列表还是空的：先在列表里点一首歌'); return false; }
  if (plan.err === 'single') { toast('播放列表里只有这一首，没有上一首可切'); return false; }
  if (S.loop === 'shuffle') {
    // 随机上一首: 优先回到实际听过的上一项, 没有历史就用"明确的非当前候选"
    let back = -1;
    while (PL.hist.length) {
      const h = PL.hist.pop();
      if (h !== S.qi && h >= 0 && h < S.queue.length) { back = h; break; }
    }
    if (back < 0) back = plan.i;                       // 无历史: 明确的非当前候选(不是原地不动)
    noteHistory(S.qi);
    S.qi = back;
    playTrack(S.queue[S.qi], S.queue, S.qi, reqNew(S.queue[S.qi]));
    toast('随机上一首');
    return true;
  }
  noteHistory(S.qi);
  S.qi = plan.i;
  playTrack(S.queue[S.qi], S.queue, S.qi, reqNew(S.queue[S.qi]));
  if (plan.skipped) toast(`上一首：跳过 ${plan.skipped} 首放不了的`);
  return true;
}
/* 从某个列表按"它在页面上的实际显示顺序"点歌: 建一次队列快照, 在快照里定位目标。
   找不到目标就说清楚, 不静默播第一首。 */
function playFromList(list, target, label, opts, tok) {
  const snap = (list || []).slice();
  if (!snap.length) { toast((opts && opts.emptyMsg) || '这个列表里没有可播放的'); return false; }
  snap.forEach(qidOf);
  let i = locateEntry(snap, target);
  if (i < 0) {
    if (!target || !entryKey(target)) { toast('这一条没有可播放的信息，没有切歌'); return false; }
    toast('这个列表里没有找到这首歌，没有切歌');
    return false;
  }
  const g = reqNew(snap[i]);
  S.queue = snap;
  S.qi = i;
  syncQueueCount();
  playTrack(snap[i], snap, i, g);
  if (label) setStatus(`播放「${esc(label)}」第 ${i + 1} 首`, 'ok');
  return true;
}
/* 队列第 i 项: 行点击/重排之后靠身份再确认一次, 队列变了就不乱播 */
function playQueueAt(i, t, tok) {
  const idx = (t && S.queue[i] === t) ? i : locateEntry(S.queue, t || S.queue[i]);
  if (idx < 0 || !S.queue[idx]) { toast('队列已经变了，没有切歌'); return false; }
  playTrack(S.queue[idx], S.queue, idx, tok);
  return true;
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
audio.onended = () => fmOnEnded();
/* 私人FM 开着时，先悄悄把后面续上，再走原来的"下一首"逻辑（放完自动续的落点） */
function fmOnEnded() {
  const tok = PL.curTok;
  if (!tok) return;
  // 同一段播放(同一次媒体加载)的 ended 和 error 只推进一次, 不然后面两步会各推一把。
  // 用"真的开始出过声的那次加载"做标记: 推进之后这个值还不更新, 所以同一刻连发的事件都算重复。
  if (PL.advHandled === PL.playedLoad) return traceReq('ended-dup', tok);
  PL.advHandled = PL.playedLoad;
  const g = reqNew(S.cur);
  if (!reqSame(g)) return;
  const fm = !!S.mineFmOn && !!S.mine && !!S.mine.account;
  if (fm && S.queue.length - S.qi <= MINE_FM_LOW + 1) {
    traceReq('fm-continue', g);
    mineMaybeContinue(g).finally(() => {
      if (!reqSame(g)) return traceReq('fm-continue-stale', g);   // 续播回来时已经切歌了: 什么都不做
      nextTrack(true);
    });
    return;
  }
  if (S.loop === 'one') { audio.currentTime = 0; audio.play(); return; }
  if (S.loop === 'list' && S.qi >= S.queue.length - 1) { document.body.classList.remove('playing'); setPlayIcon(false); return; }
  nextTrack(true, g);
}
audio.onerror = () => {
  const g = PL.curTok;
  if (!g || !reqSame(g)) return traceReq('error-stale', g);       // 旧歌的错误事件: 现在放的已经不是它了
  if (PL.advHandled === PL.playedLoad) return traceReq('error-after-advance', g);
  if (PL.errLoad === PL.load) return traceReq('error-dup', g);    // 同一次加载的重复 error 只处理一回
  PL.errLoad = PL.load;
  traceReq('error', g);
  setStatus('播放失败', 'err');
  retryStale(S.cur, g);
};
audio.addEventListener('playing', () => {
  clearTimeout(PL.stall);
  PL.retried = '';
  PL.retryChain = 0;          // 正常播出来了: 连续失败计数归零(失败上限只数连着的)
  PL.playedLoad = PL.load;    // 这一段媒体真的出声了: 它的 ended/error 才算"该推进的那一次"
});
audio.addEventListener('timeupdate', () => { if (audio.currentTime > 0.2) clearTimeout(PL.stall); });
/* 直链过期 / 连接卡死(一个字节都不给) 时, 同一首重找一次音源, 别让用户自己去列表里再点一遍 */
function retryStale(t, tok) {
  if (!t) return false;
  const g = tok || PL.curTok;
  if (!reqSame(g)) return traceReq('retry-stale', g, t.name || '');     // 旧请求: 不碰新歌
  if (!S.cur || trackKey(S.cur) !== trackKey(t)) return traceReq('retry-notcur', g, t.name || '');
  const key = trackKey(t);
  const i = S.queue.findIndex(x => trackKey(x) === key);
  if (PL.retried === key) {
    // 重找过还是不行: 别让用户对着静音发呆, 直接往下走
    if (PL.retryChain >= 3) {                 // 连着几首都拿不到, 停下来提示, 不再往下滚
      PL.retryChain = 0;
      setStatus('这几首都拿不到音源', 'warn');
      toast('连着几首都拿不到音源，先停下来');
      return traceReq('retry-chain-stop', g);
    }
    const next = (i >= 0 && i + 1 < S.queue.length) ? S.queue[i + 1] : null;
    toast('这首的音源不行，跳到下一首');
    if (next) {
      PL.retryChain++;
      setTimeout(() => {
        if (!reqLive(g)) return traceReq('retry-jump-stale', g, (next.name || ''));   // 延时里切了歌/清了队列
        const j = locateEntry(S.queue, next);       // 队列可能被重排过: 按身份重新定位
        if (j < 0) { toast('队列变了，不再自动跳'); return traceReq('retry-jump-gone', g); }
        playFav(S.queue[j], S.queue, j);
      }, 600);
    }
    return false;
  }
  PL.retried = key;
  const song = songOfPlayable(t);
  if (!song || !song.name) return false;
  PL.pool.delete(plKey(song.name, song.singer));
  toast('这个音源不行，换一个…');
  setTimeout(() => {
    if (!reqLive(g)) return traceReq('retry-same-stale', g, song.name || '');
    const j = locateEntry(S.queue, t);
    playFav(j >= 0 ? S.queue[j] : { kind: 'fav', song }, S.queue, j >= 0 ? j : -1);
  }, 500);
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
  seekRaf = 0;
  syncProgress();
  if (LOW_PERF.active) { syncLyrics(audio.currentTime); return; } // 低档由音频事件推进，不持续补帧
  seekRaf = audio.paused ? 0 : requestAnimationFrame(tickProgress);
}
function syncTransport() {
  syncProgress();
  if (LOW_PERF.active) syncLyrics(audio.currentTime);
}
function kickProgress() {
  if (LOW_PERF.active) { syncTransport(); return; }
  if (!seekRaf && !audio.paused && !audio.ended) seekRaf = requestAnimationFrame(tickProgress);
}
audio.ontimeupdate = syncTransport;        // 正常档逐帧补进度；低档只用 timeupdate/seek 等音频事件
audio.onseeked = syncTransport;
audio.ondurationchange = syncTransport;
audio.addEventListener('play', kickProgress);
audio.addEventListener('playing', kickProgress);
addEventListener('resize', () => { syncProgress(); paintRange(vol, audio.volume); });  // dd: repaintRanges
audio.addEventListener('pause', syncTransport);
audio.addEventListener('ended', syncTransport);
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
/* ---- 循环模式: 一张配置表 + 唯一的 syncLoopUI() ----
   切换顺序沿用 list -> one -> shuffle -> list。图标全是本地内联 SVG 路径(24x24 viewBox, 描边用 currentColor),
   不用 emoji / 外部字体 / 网络图片。
   注意: 全局样式 svg { fill:none; stroke:currentColor; stroke-width:1.7; linecap/linejoin:round } 会让
   <text> 填充的数字"消失", 所以单曲循环里的 1 是用描边路径画出来的(带自己的 stroke-width, 更粗更清楚)。 */
const LOOP_MODES = {
  list: {
    label: '列表循环', title: '循环模式：列表循环（点击切换）', aria: '循环模式：列表循环',
    // 上下两条回环箭头
    svg: '<path d="M17 2l4 4-4 4"/><path d="M3 12V9a3 3 0 0 1 3-3h15"/><path d="M7 22l-4-4 4-4"/><path d="M21 12v3a3 3 0 0 1-3 3H3"/>',
  },
  one: {
    label: '单曲循环', title: '循环模式：单曲循环（点击切换）', aria: '循环模式：单曲循环',
    // 回环箭头 + 正中一个 1(旗 + 竖 + 底横, 描边 2.1 比箭头粗, 任何底色都靠 currentColor 显形)
    svg: '<path d="M17 2l4 4-4 4"/><path d="M3 12V9a3 3 0 0 1 3-3h15"/><path d="M7 22l-4-4 4-4"/><path d="M21 12v3a3 3 0 0 1-3 3H3"/>'
      + '<path d="M9.9 10.9 12.2 8.9V15.4" stroke-width="2.1"/><path d="M9.8 15.4h4.8" stroke-width="2.1"/>',
  },
  shuffle: {
    label: '随机播放', title: '循环模式：随机播放（点击切换）', aria: '循环模式：随机播放',
    // 两条交叉的分流箭头
    svg: '<path d="M16 3h5v5"/><path d="M4 20 21 3"/><path d="M21 16v5h-5"/><path d="M15 15l6 6"/><path d="M4 4l5 5"/>',
  },
};
const LOOP_ORDER = ['list', 'one', 'shuffle'];
const loopModeOf = v => (typeof v === 'string' && Object.prototype.hasOwnProperty.call(LOOP_MODES, v)) ? v : 'list';
function syncLoopUI() {
  const m = loopModeOf(S.loop);
  S.loop = m;                                  // 坏值/缺值一律回退 list
  const cfg = LOOP_MODES[m];
  const btn = $('#btnLoop');
  if (!btn) return m;
  const svg = btn.querySelector('svg');
  if (svg) {
    if (svg.getAttribute('data-loop') !== m) {
      svg.innerHTML = cfg.svg;                // 只换 <svg> 内部的本地路径; #btnLoop 节点和事件都不动
      svg.setAttribute('data-loop', m);
    }
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
  }
  btn.style.color = m === 'list' ? '' : 'var(--accent3)';
  btn.title = cfg.title;
  btn.setAttribute('aria-label', cfg.aria);
  btn.dataset.loop = m;
  return m;
}
$('#btnLoop').onclick = () => {
  S.loop = LOOP_ORDER[(LOOP_ORDER.indexOf(loopModeOf(S.loop)) + 1) % LOOP_ORDER.length];
  syncLoopUI();
  toast(LOOP_MODES[S.loop].label);            // 只有用户点击这一次才提示
  remember('loop', S.loop);
};
syncLoopUI();                                  // 初次加载: 先按 S.loop 初值(list)把图标/颜色/title/aria 对一次
function restorePrefs() {
  const p = prefs();
  if (typeof p.vol === 'number' && p.vol >= 0 && p.vol <= 100) {
    audio.volume = p.vol / 100; vol.value = p.vol; paintRange(vol, p.vol / 100);
  }
  S.loop = loopModeOf(p.loop);                 // 认得的三种才用, 坏值/没存过回退 list
  if (p.loop !== undefined && p.loop !== S.loop) remember('loop', S.loop);   // 坏值顺手改回 list, 偏好与界面一致
  if (p.size) { S.size = +p.size; }
  if (p.filter === 'all' || p.filter === 'lossless' || p.filter === 'playable') {
    S.filter = p.filter;                                   // 上次停在哪个筛选, 这次还是哪个
    $$('#filters .chip').forEach(c => c.classList.toggle('active', c.dataset.filter === S.filter));
  }
  syncLoopUI();                                // 恢复结束: 图标/颜色/title/aria-label 一次性对上 S.loop
}
if (navigator.mediaSession) {
  try {
    navigator.mediaSession.setActionHandler('play', togglePlay);
    navigator.mediaSession.setActionHandler('pause', togglePlay);
    // 一次媒体键可能同时从 keydown 和 mediaSession 两条路投递: 只认其中一条, 另一次真实点击照样响应
    navigator.mediaSession.setActionHandler('nexttrack', () => { if (keyOnce('media')) nextTrack(); });
    navigator.mediaSession.setActionHandler('previoustrack', () => { if (keyOnce('media')) prevTrack(); });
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
  const k = entryKey(track);
  // 迟到的歌词只属于它自己那首: 现在放的换了就不许往面板上写(标题/进度/歌词都要看这一条)
  const still = () => S.cur === track || (!!S.cur && entryKey(S.cur) === k);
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
      if (!still()) return traceReq('lyric-stale', PL.curTok, track.name || '');
      ({ lines, text } = await grab());
    }
    if (!still()) return;
    let staticOnly = false;
    if (!lines.length) {
      lines = plainLyric(text);                     // 没有时间轴也把词显示出来
      staticOnly = lines.length > 0;
    }
    S.lyric = { lines, idx: -1 };
    renderLyricLines(lines);
    if (staticOnly) toast('这首歌只有纯文本歌词（没有时间轴）');
    if (!lines.length) showNoLyric(track);
  } catch (err) { if (still()) { renderLyricLines([]); showNoLyric(track); } }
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
  if (!lines.length) {
    S.lyric = { lines: [], idx: -1, owner: S.cur ? entryKey(S.cur) : '' };
    dlKick();
    return;
  }
  put(side, lines.map((l, i) => `<div class="lv" data-i="${i}">${esc(l.text || '♪')}</div>`).join(''));
  put(fs, lines.map((l, i) => `<div class="fl ${l.text ? '' : 'inst'}" data-i="${i}">${esc(l.text || '♪')}</div>`).join(''));
  [side, fs].forEach(box => box.onclick = e => {
    const el = e.target.closest('[data-i]'); if (!el) return;
    const t = lines[+el.dataset.i];
    if (t && t.t != null) audio.currentTime = t.t;    // 纯文本歌词没有时间轴, 点了不跳
    box._manual = false;                              // 点了歌词就回到自动居中
    const tr = box._track; if (tr) tr.classList.remove('dragging');
  });
  S.lyric = { lines, idx: -1, owner: S.cur ? entryKey(S.cur) : '' };
  dlKick();
}
function syncLyrics(t) {
  const L = S.lyric.lines;
  if (!L || !L.length || L[0].t == null) return;      // 静态歌词: 不跟随不强调
  let lo = 0, hi = L.length - 1, idx = -1;
  const tt = t + 0.18;
  while (lo <= hi) { const mid = (lo + hi) >> 1; if (L[mid].t <= tt) { idx = mid; lo = mid + 1; } else hi = mid - 1; }
  if (idx === S.lyric.idx) return;
  S.lyric.idx = idx;
  dlKick();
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
// 退出完成时再隐藏。快速重新打开时，前一次退出不能关掉新面板。
function closePanel(panel, onHidden) {
  panel.classList.add('closing');
  // [本地补丁] 整块面板向右侧滑出(§6/§7), 玻璃跟着面板一起走; 滑完才 hidden。
  // 代次号在 lgSlidePanel 里: 半路重新打开 → 这条关闭作废, 不会把新面板藏掉。
  const dur = panel.id === 'qDrawer' ? LG_A.queue.dur : LG_A.lyric.dur;
  lgSlidePanel(panel, false, dur, () => {
    panel.classList.add('hidden');
    panel.classList.remove('closing');
    onHidden?.();
  });
}
function setLyricsPane(open) {
  const pane = $('#lyricsPane');
  const app = $('#app');
  if (open) {
    pane.classList.remove('hidden', 'closing');
    app.style.gridTemplateColumns = '244px minmax(0, 1fr) 268px';
    $('#btnLyric').classList.add('on');
    // §6 从右侧滑进 360ms(反复开关时从当前位置接着走, 不回跳)
    lgSlidePanel(pane, true, LG_A.lyric.dur);
    lgReveal();             // [本地补丁] 网格变了, 同一任务里把镜片几何和画布刷成新位置
    // 面板刚显示时高度才有效, 重新算一次居中留白并对齐当前行
    requestAnimationFrame(() => {
      const box = $('#lyricsBody');
      padLyricTrack(box);
      centerLyric(box, box._idx, box._center === undefined ? .5 : box._center, true);
    });
  } else {
    $('#btnLyric').classList.remove('on');
    closePanel(pane, () => {
      app.style.gridTemplateColumns = '244px minmax(0, 1fr) 0px';
    });
  }
}
$('#btnLyric').onclick = () => {
  const pane = $('#lyricsPane');
  setLyricsPane(pane.classList.contains('hidden') || pane.classList.contains('closing'));
};
$('#lyricsClose').onclick = () => $('#btnLyric').click();

/* ---------------------------------------------------------------- 桌面歌词
   主页面负责播放和解析歌词, 后端 desktop_lyrics.py 的原生小窗负责置顶显示。
   这里每 180ms 报一次播放快照, 同时把用户在桌面小窗上按的上一首/暂停/下一首带回来执行。 */
const DL_STYLE_META = {
  solid: { name: '雾面', hint: '柔和渐变卡片，衬底最稳，适合长时间看歌词。' },
  clear: { name: '透明', hint: '不画底板，只留带描边的歌词与进度，桌面壁纸原样透出来。' },
  blur: { name: '模糊', hint: '实时磨砂：轻染配色，叠上柔光、上沿高光与细边。' },
  glass: { name: '玻璃', hint: '更浓的配色与强调色边，叠上顶部折射高光，通透有层次。' },
};
const DL_PALETTES = [
  { name: '绯雾', bg1: '#23152b', bg2: '#17111f', border: '#694360', title: '#b9a4c7', cur: '#ffe8f5', glow: '#9b3d78', next: '#c9afd6', accent: '#ff7dbe', shadow: '#130b1d' },
  { name: '冰蓝', bg1: '#142536', bg2: '#0d1723', border: '#315773', title: '#96b3ca', cur: '#e3f8ff', glow: '#19759f', next: '#9fc6dc', accent: '#45d4ff', shadow: '#06111e' },
  { name: '琥珀', bg1: '#2b2115', bg2: '#1b150f', border: '#6d5431', title: '#ceb78d', cur: '#fff2d2', glow: '#9f641e', next: '#d7be91', accent: '#ffc15a', shadow: '#160f09' },
  { name: '月白', bg1: '#242731', bg2: '#15171e', border: '#4d5467', title: '#aab3c7', cur: '#ffffff', glow: '#536283', next: '#b4bfd3', accent: '#dbe8ff', shadow: '#080b12' },
];
// 与原生 FrostLayer / FROST_TINTS 同一套染色：模糊偏轻，玻璃更浓；都使用应用内的白色罩光。
const DL_FROST_TINTS = [
  { blur: 'rgb(62 45 100)', glass: 'rgb(66 43 112)' },
  { blur: 'rgb(32 78 132)', glass: 'rgb(28 78 146)' },
  { blur: 'rgb(108 72 32)', glass: 'rgb(118 68 23)' },
  { blur: 'rgb(72 84 128)', glass: 'rgb(78 88 142)' },
];
// 与 desktop_lyrics.py 的 BOX_MIN_W/BOX_MAX_W/BOX_MIN_H/BOX_MAX_H 保持一致。
const DL_BOX = { minW: 640, maxW: 1440, minH: 150, maxH: 360, defW: 980, defH: 190 };
const DL = {
  on: false, locked: false, font: 34, theme: 0, style: 'solid', opacity: 100, width: 980, height: 190,
  show_next: true, show_progress: true, shadow: true, wanted: false, cursor: 0,
  timer: 0, busy: false, again: false, started: false, toggling: false, gen: 0,
  restartTried: false, netFail: 0,
};
const DLS = { pending: {}, inflight: {}, saveTimer: 0, saving: false, again: false };

function dlPaint() {
  const b = $('#btnDesktopLyric');
  if (!b) return;
  b.classList.toggle('on', DL.on);
  b.classList.toggle('locked', DL.on && DL.locked);
  b.setAttribute('aria-pressed', DL.on ? 'true' : 'false');
  const hint = !DL.on ? '桌面歌词已关闭（左键开启）'
    : (DL.locked ? '桌面歌词已锁定，鼠标可穿透 · 左键关闭 / 右键解锁'
      : '桌面歌词已开启 · 左键关闭 / 右键锁定');
  b.title = hint;
  b.setAttribute('aria-label', hint);
}

function dlSnapshot(since) {
  const t = S.cur || null;
  const song = t ? (songOfPlayable(t) || {}) : {};
  let lines = [];
  if (t && S.lyric && Array.isArray(S.lyric.lines) && S.lyric.owner === entryKey(t)) {
    lines = S.lyric.lines.map(l => ({ t: (typeof l.t === 'number' && isFinite(l.t)) ? l.t : null, text: String(l.text == null ? '' : l.text) }));
  }
  let tm = Number(audio.currentTime);
  if (!isFinite(tm) || tm < 0) tm = 0;
  let dur = Number(audio.duration);
  if (!isFinite(dur) || dur <= 0) dur = Number(song.durationS) || 0;
  let status = 'idle', playing = false;
  if (t) {
    if (audio.error) status = 'error';
    else if (!audio.paused && !audio.ended) {
      if (audio.readyState >= 2) { status = 'playing'; playing = true; }
      else status = 'loading';
    } else status = 'paused';
  }
  return { since, title: song.name || '', artist: song.singer || '', status, playing, time: tm, duration: dur, lines, hidden: !!document.hidden };
}

function dlApplyStatus(st) {
  if (!st) return;
  DL.on = !!st.active; DL.wanted = !!st.wanted;
  const free = k => !(k in DLS.pending) && !(k in DLS.inflight);
  if (free('locked') && st.locked !== undefined) DL.locked = !!st.locked;
  for (const k of ['font', 'theme', 'opacity', 'width', 'height']) {
    if (free(k) && st[k] !== undefined && Number.isFinite(Number(st[k]))) DL[k] = Number(st[k]);
  }
  if (free('style') && typeof st.style === 'string' && DL_STYLE_META[st.style]) DL.style = st.style;
  for (const k of ['show_next', 'show_progress', 'shadow']) {
    if (free(k) && st[k] !== undefined) DL[k] = !!st[k];
  }
  dlRenderSettings();
}

/* 设置二级页的实时预览：与桌面歌词窗读同一份状态，点一下原生窗口就会变。 */
function dlRenderSettings() {
  const pal = DL_PALETTES[Number(DL.theme)] || DL_PALETTES[0];
  const meta = DL_STYLE_META[DL.style] || DL_STYLE_META.solid;
  const entry = $('#dlEntryState');
  if (entry) {
    entry.classList.toggle('on', DL.on);
    entry.classList.toggle('warn', !DL.on && DL.wanted);
    const txt = entry.querySelector('span');
    if (txt) txt.textContent = DL.on ? ('显示中 · ' + meta.name) : (DL.wanted ? '正在恢复…' : '已关闭');
  }
  const view = $('#view-lyricset');
  if (!view) return;
  const state = $('#dlSetState'), power = $('#dlSetPower');
  if (state) {
    state.textContent = DL.on ? '● 显示中' : (DL.wanted ? '正在恢复…' : '已关闭');
    state.className = 'pill dlset-state' + (DL.on ? ' ok' : (DL.wanted ? ' busy' : ''));
  }
  if (power) {
    const action = DL.on ? '关闭桌面歌词' : (DL.wanted ? '重新开启桌面歌词' : '开启桌面歌词');
    // 动作只显示电源图标；提示和无障碍名称仍随开关状态变化。
    power.title = action; power.setAttribute('aria-label', action);
    power.setAttribute('aria-pressed', DL.on ? 'true' : 'false');
    power.classList.toggle('is-on', DL.on);
    power.disabled = !!DL.toggling;
  }
  const mock = $('#dlSetMock');
  if (mock) {
    mock.dataset.style = DL.style;
    const boxW = Math.max(DL_BOX.minW, Math.min(DL_BOX.maxW, Number(DL.width) || DL_BOX.defW));
    const boxH = Math.max(DL_BOX.minH, Math.min(DL_BOX.maxH, Number(DL.height) || DL_BOX.defH));
    const stageEl = $('#dlSetStage');
    const stageW = (stageEl && stageEl.clientWidth) || 568;
    // 预览随宽高独立伸缩；字号按真实字号的示意比例，不把整张预览拉伸变形。
    mock.style.setProperty('--mock-w', Math.round(stageW * (.68 + (boxW - DL_BOX.minW) / (DL_BOX.maxW - DL_BOX.minW) * .28)) + 'px');
    mock.style.setProperty('--mock-h', Math.round(88 + (boxH - DL_BOX.minH) / (DL_BOX.maxH - DL_BOX.minH) * 68) + 'px');
    const fitScale = Math.min(1, Math.pow(boxH / DL_BOX.defH, 1.4));
    const frost = DL_FROST_TINTS[Number(DL.theme)] || DL_FROST_TINTS[0];
    mock.style.setProperty('--dl-frost', frost[DL.style] || frost.blur);
    for (const key of ['bg1', 'bg2', 'border', 'title', 'cur', 'glow', 'next', 'accent', 'shadow']) mock.style.setProperty('--dl-' + key, pal[key]);
    mock.style.setProperty('--mock-cur', Math.max(13, Math.round(DL.font * fitScale * .60)) + 'px');
    mock.style.setProperty('--mock-next', Math.max(9, Math.round(Math.max(14, Math.trunc(DL.font * .54)) * fitScale * .60)) + 'px');
    const matOpacity = Math.max(40, Math.min(100, DL.opacity)) / 100;
    // 模糊/玻璃把通透度加进染色层，罩光与文字保持清晰；雾面和纯透明按整窗淡化，和原生窗一致。
    mock.style.opacity = (DL.style === 'solid' || DL.style === 'clear') ? String(matOpacity) : '1';
    mock.style.setProperty('--dl-veil', String(matOpacity));
    mock.classList.toggle('shadow', !!DL.shadow);
    const nextEl = mock.querySelector('.dlset-mock-next'), bar = mock.querySelector('.dlset-mock-bar');
    if (nextEl) nextEl.style.display = DL.show_next ? '' : 'none';
    if (bar) bar.style.display = DL.show_progress ? '' : 'none';
  }
  for (const b of $$('.dlset-style')) {
    const on = b.dataset.style === DL.style;
    b.classList.toggle('on', on); b.setAttribute('aria-pressed', on ? 'true' : 'false');
  }
  for (const b of $$('.dlset-theme')) {
    const on = Number(b.dataset.theme) === Number(DL.theme);
    b.classList.toggle('on', on); b.setAttribute('aria-pressed', on ? 'true' : 'false');
  }
  const summary = $('#dlSetSummary');
  if (summary) summary.textContent = meta.name + ' · ' + pal.name + ' · ' + DL.font + 'px · ' + DL.width + '×' + DL.height;
  const hint = $('#dlSetHint');
  if (hint) { const s = hint.querySelector('span'); if (s) s.textContent = meta.hint; }
  const opacityVal = $('#dlSetOpacityVal'); if (opacityVal) opacityVal.textContent = DL.opacity + '%';
  const fontVal = $('#dlSetFontVal'); if (fontVal) fontVal.textContent = String(DL.font);
  const widthVal = $('#dlSetWidthVal'); if (widthVal) widthVal.textContent = String(DL.width);
  const heightVal = $('#dlSetHeightVal'); if (heightVal) heightVal.textContent = String(DL.height);
  const bindRange = (sel, value, min, max) => {
    const el = $(sel); if (!el) return;
    if (Number(el.value) !== Number(value)) el.value = String(value);
    if (S.view === 'lyricset') paintRange(el, (Number(value) - min) / (max - min));
  };
  bindRange('#dlSetFont', DL.font, 22, 48);
  bindRange('#dlSetOpacity', DL.opacity, 40, 100);
  bindRange('#dlSetWidth', DL.width, DL_BOX.minW, DL_BOX.maxW);
  bindRange('#dlSetHeight', DL.height, DL_BOX.minH, DL_BOX.maxH);
  for (const [sel, key] of [['#dlSetNext', 'show_next'], ['#dlSetProgress', 'show_progress'], ['#dlSetShadow', 'shadow']]) {
    const el = $(sel); if (el) el.checked = !!DL[key];
  }
  const lock = $('#dlSetLock');
  if (lock) {
    lock.checked = !!DL.locked; lock.disabled = !DL.on;
    const wrap = lock.closest('label'); if (wrap) wrap.classList.toggle('is-disabled', !DL.on);
  }
}

/* 连续拖滑杆时合并请求；在途期间的新改动留在 pending，心跳里的旧状态不会把滑块弹回去。 */
function dlQueueConfig(patch, delay = 45) {
  Object.assign(DL, patch); Object.assign(DLS.pending, patch);
  dlRenderSettings();
  clearTimeout(DLS.saveTimer);
  DLS.saveTimer = setTimeout(() => { DLS.saveTimer = 0; dlPushConfig(); }, delay);
}

async function dlPushConfig() {
  if (DLS.saving) { DLS.again = true; return; }
  const out = Object.assign({}, DLS.pending);
  if (!Object.keys(out).length) return;
  DLS.pending = {}; DLS.inflight = out; DLS.saving = true;
  try {
    const r = await post('/api/desktop-lyrics/config', out);
    DLS.inflight = {};
    dlApplyStatus(r);
  } catch (err) {
    DLS.inflight = {};
    toast('桌面歌词设置保存失败：' + err.message);
    try { dlApplyStatus(await api('/api/desktop-lyrics/status')); } catch (e) { }
  } finally {
    DLS.inflight = {}; DLS.saving = false;
    if (Object.keys(DLS.pending).length) {
      clearTimeout(DLS.saveTimer);
      DLS.saveTimer = setTimeout(() => { DLS.saveTimer = 0; dlPushConfig(); }, DLS.again ? 0 : 24);
    }
    DLS.again = false;
  }
}

function dlOpenSettings(bringFront = true) {
  showView('lyricset');
  dlRenderSettings();
  if (bringFront) {
    // 歌词窗是置顶的，点它的设置按钮时主播放器可能被别的软件挡着，顺手把播放器叫到前面。
    post('/api/tray/action', { action: 'open' }).catch(() => { });
  }
}

function dlRunCommands(list, cursor) {
  for (const item of (Array.isArray(list) ? list : [])) {
    if (!item || (Number.isFinite(Number(item.id)) && Number(item.id) <= DL.cursor)) continue;
    try {
      if (item.cmd === 'prev') prevTrack();
      else if (item.cmd === 'next') nextTrack(false);
      else if (item.cmd === 'toggle') togglePlay();
      else if (item.cmd === 'settings') dlOpenSettings(true);
    } catch (err) { console.error('桌面歌词指令未完成', err); }
  }
  if (Number.isFinite(Number(cursor))) DL.cursor = Number(cursor);
}

function dlLater(ms) {
  clearTimeout(DL.timer);
  DL.timer = setTimeout(() => { DL.timer = 0; dlTick(); }, ms);
}

function dlKick() {
  if (!DL.on || DL.toggling) return;
  if (DL.busy) { DL.again = true; return; }
  dlLater(0);
}

async function dlTick() {
  if (DL.busy) { DL.again = true; return; }
  if (DL.toggling) { dlLater(100); return; }
  DL.busy = true; DL.again = false;
  const gen = DL.gen;
  try {
    if (DL.on) {
      const r = await post('/api/desktop-lyrics/sync', dlSnapshot(DL.cursor));
      if (gen !== DL.gen) return;
      DL.netFail = 0;
      const wasOn = DL.on;
      dlApplyStatus(r);
      if (r && r.active) {
        dlRunCommands(r.commands, r.cursor);
        dlPaint();
      } else {
        dlPaint();
        if (wasOn) toast(r && r.error ? ('桌面歌词已退出：' + r.error) : '桌面歌词已关闭');
      }
    } else {
      let st = await api('/api/desktop-lyrics/status');
      if (gen !== DL.gen) return;
      DL.netFail = 0;
      dlApplyStatus(st);
      if (Number.isFinite(Number(st.cursor))) DL.cursor = Number(st.cursor);
      if (st.wanted && !st.active && !DL.restartTried) {
        DL.restartTried = true;
        try {
          const r = await post('/api/desktop-lyrics/toggle', { on: true });
          if (gen !== DL.gen) return;
          dlApplyStatus(r);
          if (r.active) DL.cursor = Number(r.cursor) || 0;
          else if (r.error) toast('恢复桌面歌词失败：' + r.error);
        } catch (err) { console.warn('恢复桌面歌词失败', err); }
      }
      dlPaint();
    }
  } catch (err) {
    if (gen === DL.gen) {
      DL.netFail = (DL.netFail || 0) + 1;
      if (DL.netFail >= 2 && DL.on) { DL.on = false; dlPaint(); }
    }
  } finally {
    DL.busy = false;
    if (gen === DL.gen) {
      const delay = DL.again ? 0 : (DL.on ? 180 : 1000);
      DL.again = false;
      dlLater(delay);
    } else if (DL.again && !DL.toggling) {
      DL.again = false;
      dlLater(0);
    }
  }
}

async function dlToggle(force) {
  if (DL.toggling) return;
  const on = typeof force === 'boolean' ? force : !DL.on;
  DL.toggling = true; DL.gen++;
  DL.again = false;
  clearTimeout(DL.timer); DL.timer = 0;
  const b = $('#btnDesktopLyric'); if (b) b.disabled = true;
  try {
    const r = await post('/api/desktop-lyrics/toggle', { on });
    dlApplyStatus(r);
    DL.cursor = Number(r.cursor) || 0;
    if (on) {
      if (r.active) {
        DL.restartTried = false;
        toast('桌面歌词已开启 · 悬停小窗可调字号、框体大小、切换配色或打开设置');
      } else toast(r.error || '桌面歌词没有启动成功');
    } else toast('桌面歌词已关闭');
  } catch (err) {
    toast('桌面歌词操作失败：' + err.message);
  } finally {
    DL.toggling = false;
    if (b) b.disabled = false;
    dlPaint();
    dlRenderSettings();
    if (DL.on) dlKick(); else dlLater(1000);
  }
}

function dlSetLock(wantLocked) {
  if (!DL.on) { toast('先左键开启桌面歌词，再设置鼠标穿透'); return; }
  const want = !!wantLocked;
  if (DL.locked === want) { dlRenderSettings(); return; }
  // 和材质设置走同一个串行保存队列：在途的旧心跳不会把刚锁定的状态又拨回去。
  dlQueueConfig({ locked: want }, 0);
  dlPaint();
  toast(want ? '桌面歌词已锁定：鼠标会直接穿过它 · 在底栏桌面歌词按钮右键解锁' : '桌面歌词已解锁：可以拖动、调框体大小和点击小工具栏');
}

const btnDesktopLyric = $('#btnDesktopLyric');
if (btnDesktopLyric) {
  btnDesktopLyric.addEventListener('click', () => dlToggle());
  btnDesktopLyric.addEventListener('contextmenu', e => { e.preventDefault(); dlSetLock(!DL.locked); });
}

/* 桌面歌词二级设置页：点击和滑杆都即时预览、即时写入原生窗口。 */
(() => {
  const back = $('#dlSetBack'); if (back) back.onclick = () => showView('settings');
  const open = $('#openDlSettings'); if (open) open.onclick = () => dlOpenSettings(false);
  const power = $('#dlSetPower'); if (power) power.onclick = () => dlToggle();
  for (const b of $$('.dlset-style')) b.onclick = () => dlQueueConfig({ style: b.dataset.style }, 0);
  for (const b of $$('.dlset-theme')) b.onclick = () => dlQueueConfig({ theme: Number(b.dataset.theme) }, 0);
  const font = $('#dlSetFont');
  if (font) font.addEventListener('input', () => dlQueueConfig({ font: Math.max(22, Math.min(48, Math.round(Number(font.value) || 34))) }, 70));
  const opacity = $('#dlSetOpacity');
  if (opacity) opacity.addEventListener('input', () => dlQueueConfig({ opacity: Math.max(40, Math.min(100, Math.round(Number(opacity.value) || 100))) }, 70));
  const width = $('#dlSetWidth');
  if (width) width.addEventListener('input', () => dlQueueConfig({ width: Math.max(DL_BOX.minW, Math.min(DL_BOX.maxW, Math.round((Number(width.value) || DL_BOX.defW) / 2) * 2)) }, 70));
  const height = $('#dlSetHeight');
  if (height) height.addEventListener('input', () => dlQueueConfig({ height: Math.max(DL_BOX.minH, Math.min(DL_BOX.maxH, Math.round(Number(height.value) || DL_BOX.defH))) }, 70));
  for (const [sel, key] of [['#dlSetNext', 'show_next'], ['#dlSetProgress', 'show_progress'], ['#dlSetShadow', 'shadow']]) {
    const el = $(sel); if (el) el.addEventListener('change', () => dlQueueConfig({ [key]: el.checked }, 0));
  }
  const lock = $('#dlSetLock'); if (lock) lock.addEventListener('change', () => dlSetLock(lock.checked));
  const reset = $('#dlSetReset');
  if (reset) reset.onclick = () => {
    dlQueueConfig({ font: 34, theme: 0, style: 'solid', opacity: 100, width: DL_BOX.defW, height: DL_BOX.defH, show_next: true, show_progress: true, shadow: true }, 0);
    toast('桌面歌词外观已恢复默认');
  };
  addEventListener('resize', () => { if (DL.started && S.view === 'lyricset') dlRenderSettings(); });
})();

function dlStart() {
  if (DL.started) return;
  DL.started = true;
  dlPaint();
  dlTick();
}
/* 播放器的离散状态变化立刻上报；正常播放的进度由 180ms 心跳连续跟上。 */
['play', 'playing', 'pause', 'seeking', 'seeked', 'loadedmetadata', 'durationchange', 'ended', 'error'].forEach(ev => audio.addEventListener(ev, dlKick));
/* 主窗口最小化后浏览器会把定时器降到约一分钟一次；立刻告知后端切换成隐藏页的宽限，别让歌词跟着消失。 */
document.addEventListener('visibilitychange', dlKick);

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
  closePanel($fs);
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
    const onlineGo = rt.onlineEngine === 'go-music-lib' || rt.engine === 'go-music-lib';
    const onlineLegacy = rt.onlineEngine === 'musicdl-legacy' || rt.engine === 'musicdl-legacy';
    const rows = [
      ['应用', `${a.app} ${a.version}`],
      ['制作者', a.author],
      ['构建日期', a.build],
      ['Python', rt.python || '—'],
      ...(onlineGo
        ? [['在线引擎', `go-music-lib ${rt.goVersion || ''}（本机 sidecar）`], ['旧 musicdl', '默认不加载，仅作兼容回滚保留']]
        : onlineLegacy
          ? [['在线引擎', 'musicdl（显式回滚模式）'], ['musicdl', rt.musicdl || '—']]
          : [['在线引擎', '兼容进程启动中或不可用']]),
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
  const revision = savedLookRevision;
  try {
    const c = await api('/api/config');
    S.cfg = c;
    $('#setDir').value = c.save_dir || '';
    $('#setSize').value = c.search_size_per_source || 5;
    $('#setConc').value = c.download_concurrency || 3;
    $('#setSub').checked = !!c.source_subfolder;
    $('#cfgPath').textContent = 'config.json';
    if (revision === lookRevision) applyAppearance(c.appearance || {});
  } catch (err) { toast('设置读取失败: ' + err.message); }
}
async function loadWindowInfo() {
  try {
    const h = await api('/api/health');
    const online = h.onlineEngine || h.engine;
    const engineText = online === 'go-music-lib'
      ? `go-music-lib ${h.goVersion || ''}${h.backend && h.backend.running ? '（已就绪）' : '（按需启动）'}`
      : online === 'musicdl-legacy'
        ? `musicdl ${h.musicdl || ''}（回滚模式）`
        : h.engine === 'rust' ? `Rust ${h.rust || ''} · 在线引擎启动中` : `musicdl ${h.musicdl || ''}（兼容模式）`;
    $('#healthText').textContent = `${engineText} · 已注册音源 ${h.sources} 个 · 进程 ${h.pid} · 下载目录 ${h.save_dir}`;
    $('#sideHint').textContent = h.save_dir || '';
    document.body.classList.toggle('frameless', !!h.frameless);
    if ($('#winCard')) $('#winCard').classList.toggle('hidden', !h.frameless);
    $('#setFrameless').checked = !!h.frameless;
    if (S.view === 'settings') lgSync();
  } catch (err) { toast('运行状态读取失败: ' + err.message); }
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
$('#setLowPerf').onchange = e => {
  const pref = normalizeLowPerf(e.target.value);
  applyLook({ low_perf: pref });
  if (pref === 'auto') refreshLowPerf();
};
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
      t.windowHidden ? '窗口已隐藏，后台继续运行' : (t.windowOpen ? '窗口开着' : '窗口关着'),
      t.resident ? '关窗只隐藏，音乐继续播放' : `关窗会停止播放，${mins} 分钟没动静就退出`,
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
  toast(e.target.checked ? '关闭窗口只隐藏，音乐继续在后台播放' : '关闭窗口会停止播放，并按空闲时间自动退出');
  loadTray();
};
$('#trayOpen').onclick = async () => { await post('/api/tray/action', { action: 'open' }); toast('窗口叫回来了'); setTimeout(loadTray, 1200); };
$('#traySuspend').onclick = async () => {
  const r = await post('/api/tray/action', { action: 'suspend' });
  toast(r.hidden ? '窗口已隐藏，音乐继续在后台播放' : (r.closed ? `关闭了 ${r.closed} 个窗口` : '没找到播放器窗口（可能已经关了）'));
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
  const cls = kind === 'left' ? 'key-left' : kind === 'right' ? 'key-right' : kind === 'ring' ? 'key-ring'
    : kind === 'pop' ? 'key-pop' : 'key-flash';
  el.classList.remove('key-flash', 'key-left', 'key-right', 'key-ring', 'key-pop');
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

/* Esc 的上层顺序：弹窗 > 右键菜单 > 账号菜单 > 播放队列 > 全屏歌词。
   有上层就只关最上面那一层，并把"关了什么"回报（页面返回留到下一次 Esc）。
   队列只看 open：它一关就先把 open 摘掉，动画还在收尾时下一次 Esc 就能继续往下走。 */
function escCloseTopLayer() {
  if (!$('#modal').classList.contains('hidden')) { closeModal(); return 'Esc 关掉弹窗'; }
  if (!$('#ctxMenu').classList.contains('hidden')) { closeCtx(); return 'Esc 关掉菜单'; }
  if (!$('#mineMenu').classList.contains('hidden')) { closeMineMenu(); return 'Esc 关掉账号菜单'; }
  const q = $('#qDrawer');
  if (q && q.classList.contains('open')) { toggleQueue(false); return 'Esc 关掉播放队列'; }
  if (S.fs) { closeFs(); return 'Esc 收起全屏歌词'; }
  return '';
}

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    // 输入法正在组合候选：这一下 Esc 是"取消候选"，不是导航（229 = IME 处理中的老键盘事件）
    if (e.isComposing || e.keyCode === 229) return;
    // 上层优先：一次 Esc 只关掉最上面那一层；关掉之后就此打住，页面返回留给下一次
    const closed = escCloseTopLayer();
    if (closed) { keyHint(closed); return; }
    const el0 = document.activeElement;
    const tag0 = (el0 && el0.tagName) || '';
    const typing0 = /INPUT|SELECT|TEXTAREA/.test(tag0) || !!(el0 && el0.isContentEditable);
    // 焦点在输入框 / 可编辑区域里：不许拿 Esc 退页面
    if (!typing0 && S.view === 'mineone' && mineReturn()) { keyHint('Esc 返回歌单'); return; }
    keyHint('Esc 关闭 / 退出');
    return;
  }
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
  if (e.key === 'MediaPlayPause') { e.preventDefault(); if (keyOnce('key')) togglePlay(); keyAnim('#btnPlay'); keyHint('⏯ 播放 / 暂停'); return; }
  if (e.key === 'MediaTrackNext') { e.preventDefault(); if (keyOnce('key')) $('#btnNext').click(); keyAnim('#btnNext'); keyHint('⏭ 下一首'); return; }
  if (e.key === 'MediaTrackPrevious') { e.preventDefault(); if (keyOnce('key')) $('#btnPrev').click(); keyAnim('#btnPrev'); keyHint('⏮ 上一首'); return; }
  if (typing) return;
  if (e.key === '/') { e.preventDefault(); $('#kw').focus(); keyAnim('.searchbox', 'ring'); keyHint('/ 搜索框'); return; }
  // 队列按钮的反馈只动内部图标层: 角标挂在按钮右上角, 整颗按钮一起缩放/位移的话角标会跟着跳
  if (e.key === 'q' || e.key === 'Q') { keyAnim('#btnQueue svg', 'pop'); keyHint('Q 播放队列'); try { toggleQueue(); } catch (err) { } return; }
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
  seq: 0, qDrag: null, qDrop: null, dragK: null, dropAt: null, retried: '', hist: [],
  /* 异步竞态: 每次"新的点歌/切歌/换队列/清空"都 ++req; ver 只在队列被清空/换掉/增删/重排时 ++。
     解析→重试→实际播放这条链全程共用同一个令牌(自己不会 ++, 所以不会被自己取消)。 */
  /* load/playedLoad: 每一次 audio.load() 算一次媒体加载; ended/error 的"一次性推进"按加载来记,
     所以同一段播放的两个事件(ended + error / ended 连发)只会推进一次。 */
  req: 0, ver: 0, curTok: null, retryChain: 0, resv: new Map(), trace: [],
  srcSeq: 0, srcBusy: false, srcPending: '',
  load: 0, playedLoad: -1, advHandled: -1, errLoad: -1,
};
/* ---- 播放请求令牌 ---- */
function traceReq(kind, g, extra) {
  try {
    PL.trace.push({ at: Date.now() % 1000000, kind, req: g ? g.req : 0, key: (g && g.key) || '',
      cur: S.cur ? entryKey(S.cur) : '', qi: S.qi, len: S.queue.length, x: extra || '' });
    if (PL.trace.length > 240) PL.trace.splice(0, PL.trace.length - 240);
  } catch (e) { }
}
/* 开一次新请求: 旧请求(以及它的定时器/轮询/重试)立刻作废 */
function reqNew(target) {
  clearTimeout(PL.stall);
  const g = { req: ++PL.req, ver: PL.ver, key: target ? entryKey(target) : '', at: Date.now() };
  PL.seq = PL.req;                      // 旧的解析序号跟着走, 老调用点不会失效
  PL.curTok = g;
  PL.srcSeq = (PL.srcSeq || 0) + 1;     // 新一次点歌/切歌/重试使正在等待的手动选源失效
  PL.srcBusy = false;
  PL.srcPending = '';
  traceReq('new', g, target ? (target.name || '') : '');
  return g;
}
function reqSame(g) { return !!g && g.req === PL.req; }
/* 队列侧也要求没变过: 自动续播/延时跳歌这类"沿着队列往下走"的动作才用它 */
function reqLive(g) { return reqSame(g) && (!g || g.ver === PL.ver); }
/* 队列真的被清空/换掉/增删/重排了 */
function queueBump() { PL.ver++; }
/* 读接口: 看当前请求号、队列版本、实际提交的目标(只读, 不改任何状态) */
window.ddReqProbe = () => ({
  req: PL.req, ver: PL.ver, curTok: PL.curTok ? PL.curTok.req : 0,
  cur: S.cur ? entryKey(S.cur) : '', qi: S.qi, len: S.queue.length,
  src: String(audio.currentSrc || audio.src || ''), trace: PL.trace.slice(-60),
});
/* 同一次按键可能同时从 keydown(媒体键) 和 mediaSession 投递两次; 只挡这种"同一次投递",
   不挡第二次点击/第二次按键(两条路分别计时)。 */
let keyRoute = { src: '', at: -1e9 };
function keyOnce(src) {
  const now = performance.now();
  const dup = !!keyRoute.src && keyRoute.src !== src && (now - keyRoute.at) < 150;
  keyRoute = { src, at: now };
  return !dup;
}

/* 和 Python 端 item_key 保持一致: 歌名|第一位歌手(归一化) */
function plNorm(s) { return String(s == null ? '' : s).replace(/[\s\-_()（）\[\]【】·.,，、!！?？'"“”‘’]/g, '').toLowerCase(); }
function plMainSinger(s) { return plNorm(String(s == null ? '' : s).split(/[、,，/&;；]|feat\.?|ft\.?|with\s/i)[0]); }
function plKey(name, singer) { return plNorm(name) + '|' + plMainSinger(singer); }

/* ---- 当前歌曲 · 手动选播放源（底栏与全屏共用同一份状态） ---- */
const PLAYBACK_SOURCE_FALLBACK = [
  { id: 'QQMusicClient', label: 'QQ音乐' },
  { id: 'NeteaseMusicClient', label: '网易云音乐' },
  { id: 'KugouMusicClient', label: '酷狗音乐' },
  { id: 'KuwoMusicClient', label: '酷我音乐' },
];
function playbackSourceRows() {
  const raw = (S.playSources && S.playSources.length) ? S.playSources : PLAYBACK_SOURCE_FALLBACK;
  const out = [];
  raw.forEach(s => { if (s && s.id && !out.some(x => x.id === s.id)) out.push({ id: s.id, label: s.label || s.id }); });
  return out;
}
function currentPlaybackSource() {
  const t = S.cur;
  if (!t) return { id: '', label: '未播放', disabled: true };
  if (t.kind === 'local') return { id: '', label: '本地文件', local: true, disabled: true };
  const rows = playbackSourceRows();
  let id = String(t.sourceId || '');
  let label = String(t.sourceLabel || '');
  let hit = rows.find(s => id && s.id === id) || rows.find(s => label && s.label === label);
  if (hit) { id = id || hit.id; label = label || hit.label; }
  // 歌单恢复出来的旧队列没存 sourceId：按来源名反查；连来源名都不认识的，就把它作为当前项保留。
  if (!id) return { id: '__current__', label: label || '在线音乐', unknown: true, disabled: !!(t.kind === 'fav' && !t.url) };
  return { id, label: label || id, disabled: !!(t.kind === 'fav' && !t.url) };
}
function refreshPlaybackSourceUI() {
  const info = currentPlaybackSource();
  const rows = playbackSourceRows();
  if (info.id && !info.unknown && !rows.some(s => s.id === info.id)) rows.unshift({ id: info.id, label: info.label });
  $$('.play-src-line').forEach(wrap => {
    const sel = wrap.querySelector('select');
    if (!sel) return;
    let html = '';
    if (!info.id) html = `<option value="">${esc(info.label)}</option>`;
    else {
      if (info.unknown) html += `<option value="__current__">${esc(info.label)}</option>`;
      html += rows.map(s => `<option value="${esc(s.id)}">${esc(s.label)}</option>`).join('');
    }
    sel.innerHTML = html;
    const want = PL.srcBusy ? PL.srcPending : (info.id || '');
    sel.value = want;
    sel.disabled = !!info.disabled;
    sel.setAttribute('aria-busy', PL.srcBusy ? 'true' : 'false');
    wrap.classList.toggle('busy', !!PL.srcBusy);
    wrap.classList.toggle('local', !!info.local);
    sel.title = info.local ? '本地文件直接播放，没有在线播放源'
      : info.disabled ? '正在准备播放，稍等片刻再选播放源'
        : PL.srcBusy ? `正在解析「${info.label}」之外的所选平台；点当前来源可取消切换`
          : '为当前歌曲指定播放源；切换时保留播放位置';
  });
}
async function loadPlaybackSources() {
  try {
    const d = await api('/api/playback-sources');
    if (d && Array.isArray(d.sources) && d.sources.length) {
      S.playSources = d.sources.filter(s => s && s.id).map(s => ({ id: s.id, label: s.label || s.id }));
      refreshPlaybackSourceUI();
    }
  } catch (e) { /* 旧服务尚未提供此接口时，保留内置常用源；用户点选时会明确提示失败原因 */ }
}
async function switchPlaybackSource(source) {
  const track = S.cur;
  const info = currentPlaybackSource();
  if (!track || info.local || info.disabled) return;
  if (PL.srcBusy && source === info.id) {
    PL.srcSeq++;
    PL.srcBusy = false; PL.srcPending = '';
    refreshPlaybackSourceUI();
    toast(`已取消切换，继续播放「${info.label}」`);
    return;
  }
  if (!PL.srcBusy && source === info.id) return;
  const target = playbackSourceRows().find(s => s.id === source) || { id: source, label: source };
  if (!String(track.name || '').trim()) { toast('当前歌曲缺少标题，换一首试试'); return; }
  const oldLabel = info.label;
  const g = reqNew(track);
  const seq = ++PL.srcSeq;
  PL.srcBusy = true; PL.srcPending = target.id;
  refreshPlaybackSourceUI();
  setStatus(`正在解析${target.label}…`, 'busy');
  toast(`正在切换为「${target.label}」，原音源会继续播放到新源就绪`);
  try {
    const r = await post('/api/playback-source', {
      source: target.id, name: track.name, singer: track.singer || '', durationS: track.durationS || 0,
    });
    if (seq !== PL.srcSeq || !reqSame(g) || S.cur !== track) return;
    if (!r || !r.ok) {
      toast(`「${target.label}」没有找到可播放的版本，继续播放「${oldLabel}」`);
      setStatus('继续播放原音源', 'ok');
      return;
    }
    const wasPlaying = !audio.paused || (document.body.classList.contains('playing') && !audio.ended);
    const pos = Number.isFinite(audio.currentTime) ? audio.currentTime : 0;
    Object.assign(track, {
      url: r.streamUrl, streamSid: r.streamSid, sourceId: r.source,
      sourceLabel: r.sourceLabel || target.label, ext: r.ext || track.ext, lossless: !!r.lossless, manualSource: true,
    });
    if (r.size) track.size = r.size;
    if (r.coverUrl) track.cover = r.coverUrl;
    const keepPos = () => {
      if (!Number.isFinite(pos) || pos <= .05) return;
      try {
        const limit = Number.isFinite(audio.duration) && audio.duration > 0 ? Math.max(0, audio.duration - .15) : pos;
        audio.currentTime = Math.min(pos, limit);
      } catch (e) { }
    };
    audio.addEventListener('loadedmetadata', keepPos, { once: true });
    clearTimeout(PL.stall);
    PL.retried = '';
    PL.load = (PL.load || 0) + 1;
    PL.errLoad = -1;
    audio.src = track.url;
    audio.load();
    PL.stall = setTimeout(() => {
      if (!reqSame(g)) return traceReq('source-stall-stale', g, track.name || '');
      if (audio.currentTime > .2 || PL.retried === trackKey(S.cur)) return;
      if (S.cur === track) retryStale(track, g);
    }, 12000);
    updateNowPlaying();
    syncNowLike();
    queueSave();
    if (!$('#qDrawer').classList.contains('hidden')) renderQueue();
    if (wasPlaying) {
      const p = audio.play();
      if (p && p.catch) p.catch(() => {
        if (seq === PL.srcSeq && reqSame(g)) { setPlayIcon(false); toast(`已切换为「${track.sourceLabel}」，点播放继续`); }
      });
    } else setPlayIcon(false);
    toast(`已切换为「${track.sourceLabel}」` + (wasPlaying && pos > 1 ? `，从 ${fmtTime(pos)} 继续播放` : ''));
    setStatus('播放源已切换', 'ok');
  } catch (err) {
    if (seq !== PL.srcSeq || !reqSame(g) || S.cur !== track) return;
    toast(`「${target.label}」切换失败，继续播放「${oldLabel}」`);
    setStatus('继续播放原音源', 'ok');
  } finally {
    if (seq === PL.srcSeq) {
      PL.srcBusy = false; PL.srcPending = '';
      refreshPlaybackSourceUI();
    }
  }
}
$('#playSrc').addEventListener('change', e => { switchPlaybackSource(e.currentTarget.value); });
$('#fsPlaySrc').addEventListener('change', e => { switchPlaybackSource(e.currentTarget.value); });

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
    qualityLabel: t.qualityLabel || '', vipQualityVerified: t.vipQualityVerified === true,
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
let plGridSignature;
async function loadPlGrid() {
  try {
    const d = await api('/api/pl');
    PL.lists = d.lists || [];
    PL.liked = new Set(d.likedKeys || []);
    $('#plBadge').textContent = d.likedCount ? String(d.likedCount) : '';
    const box = $('#plGrid');
    const signature = JSON.stringify(PL.lists.map(l => [l.id, l.name, l.n, l.builtin, l.coverUrl]));
    if (signature !== plGridSignature) {
      box.replaceChildren(...PL.lists.map(plCard));
      plGridSignature = signature;
      lgSync();
    }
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
    <div class="tile-copy">
      <div class="pc-name">${esc(l.name)}</div>
      <div class="pc-sub">${l.n} 首${l.builtin ? ' · 我喜欢的' : ''}</div>
    </div>`;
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
  if (i < 10) el.style.setProperty('--i', i);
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
  $('#npArtist').textContent = [song.singer, song.sourceLabel, song.vipQualityVerified ? song.qualityLabel : ''].filter(Boolean).join(' · ') || '正在播放';
  $('#npCover').style.backgroundImage = song.coverUrl ? `url(${esc(song.coverUrl)})` : '';
  $('#npCover').textContent = song.coverUrl ? '' : '';
  document.body.classList.add('playing');
  setPlayIcon(true);
  syncNowLike();
  if (S.fs) { $('#fsTitle').textContent = song.name || ''; $('#fsArtist').textContent = song.singer || ''; }
  refreshPlaybackSourceUI();
}
async function playPlaylist(id, name) {
  const d = await api(`/api/pl/songs?listId=${encodeURIComponent(id)}&offset=0&limit=500`);
  if (!d.songs.length) return toast('这张歌单还是空的');
  d.songs.forEach(s => PL.pool.set(plKey(s.name, s.singer), s));
  const q = d.songs.map(s => ({ kind: 'fav', song: s }));
  toast(`开始播放「${name || d.name}」，共 ${d.total} 首`);
  playFav(q[0], q, 0);
}
async function playFav(track, queue, index, tok) {
  const song = track.song || track;
  const k = plKey(song.name, song.singer);
  // 点了别的歌之后, 这次迟到的解析结果就不要了（新请求会 ++PL.req, 旧的令牌立刻作废）
  if (tok && !reqSame(tok)) return traceReq('fav-stale', tok, song.name || '');
  const g = tok || reqNew(track);
  if (queue && queue.length) {
    queue.forEach(qidOf);
    let i = (Number.isInteger(index) && index >= 0 && index < queue.length && queue[index] === track) ? index
      : locateEntry(queue, track);
    if (i < 0) i = (Number.isInteger(index) && index >= 0 && index < queue.length) ? index : 0;
    noteHistory(S.qi);
    S.queue = queue; S.qi = i;
  } else {
    const i = locateEntry(S.queue, track);          // 不带队列: 在现有队列里定位, 不把队列缩成一首
    if (i >= 0) { noteHistory(S.qi); S.qi = i; }
  }
  S.cur = track;
  queueSave();
  syncQueueCount();
  if (!$('#qDrawer').classList.contains('hidden')) renderQueue();
  paintNow(track);
  const hit = PL.pool.get(k);
  const stale = () => !reqSame(g);
  try {
    if (hit && hit.localId) {
      const t = libTrack(await libFull(hit.localId));
      if (stale()) return traceReq('fav-local-stale', g, song.name || '');
      return playTrack(t, queue, index, g);
    }
    setStatus('解析中…', 'busy');
    $('#npArtist').textContent = `${song.singer || ''} · 正在重新找音源…`;
    const slow = setTimeout(() => { if (!stale()) setStatus('音源有点慢，再等等…', 'busy'); }, 8000);
    let r;
    try {
      r = await post('/api/reopen', reopenBody(song));
    } finally { clearTimeout(slow); }
    if (stale()) return;
    if (r.kind === 'local') {
      PL.pool.set(k, { k, localId: r.item.id });
      const t = libTrack(await libFull(r.item.id));
      if (stale()) return traceReq('fav-local2-stale', g, song.name || '');
      return playTrack(t, queue, index, g);
    }
    const it = r.item;
    PL.pool.set(k, Object.assign({}, it, { k }));
    if (it.stream) return playTrack(netTrack(it), queue, index, g);
    return playItem(it, g);                // 原有的点播解析 + 轮询接手（沿用同一个令牌）
  } catch (err) {
    if (stale()) return;
    setStatus('这首没了', 'warn');
    toast(`「${song.name}」没解析到: ` + err.message);
    const next = (queue && Number.isInteger(index) && index + 1 < queue.length) ? queue[index + 1] : null;
    if (next) {
      setTimeout(() => {
        if (!reqSame(g)) return traceReq('fav-next-stale', g, next.name || '');
        const j = locateEntry(S.queue, next);
        if (j < 0) return traceReq('fav-next-gone', g);
        playFav(S.queue[j], S.queue, j);
      }, 700);
    }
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
      const r = await post('/api/reopen', reopenBody(s));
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
/* 队列条目的稳定身份: 同一首歌在不同列表里是不同对象, 靠 === / indexOf 找会找错;
   但也不能把"没有 sid 的条目"全拼成一个 net:undefined。
   qid  = 入队时发给这一条的身份(重复入队也各是各的);
   entryKey = "是不是同一首歌"的内容标识(没 sid 时退到 歌名+首位歌手)。 */
let qSeq = 0;
const QID_PREFIX = 'q' + Date.now().toString(36) + '-';
function qidOf(t) {
  if (!t) return '';
  if (!t.qid) {
    const id = QID_PREFIX + (++qSeq);
    try { Object.defineProperty(t, 'qid', { value: id, enumerable: true, configurable: true, writable: true }); }
    catch (e) { try { t.qid = id; } catch (e2) { } }
  }
  return t.qid || '';
}
function entryKey(t) {
  if (!t) return '';
  if (t.kind === 'fav') { const s = t.song || {}; return 'fav:' + plKey(s.name, s.singer); }
  if (t.kind === 'local') return t.id ? 'local:' + t.id : 'local:' + plKey(t.name, t.singer);
  if (t.sid) return 'net:' + t.sid;
  return 'netname:' + plKey(t.name, t.singer);          // 待解析条目: 不再变成 net:undefined
}
const trackKey = entryKey;                              // 旧名字保留, 行为统一走 entryKey
/* 在列表里定位一个条目: 先认对象本身, 再认 qid, 然后 sid/本地 id, 最后才按歌名+歌手 */
function locateEntry(list, target) {
  if (!list || !list.length || !target) return -1;
  let i = list.indexOf(target);
  if (i >= 0) return i;
  if (target.qid) { i = list.findIndex(x => x && x.qid === target.qid); if (i >= 0) return i; }
  if (target.sid) { i = list.findIndex(x => x && x.sid && x.sid === target.sid); if (i >= 0) return i; }
  if (target.kind === 'local' && target.id) { i = list.findIndex(x => x && x.kind === 'local' && x.id === target.id); if (i >= 0) return i; }
  if (target.kind === 'fav') { const k = entryKey(target); i = list.findIndex(x => x && entryKey(x) === k); if (i >= 0) return i; }
  const k = entryKey(target);
  if (k && k !== 'netname:') { i = list.findIndex(x => x && entryKey(x) === k); if (i >= 0) return i; }
  return -1;
}
/* 这一条还有没有可能出声(用于手动切歌时跳过明确放不了的项) */
const usableEntry = t => !!t && !t.unavailable && !!(t.url || t.sid || t.pending || t.defer ||
  t.kind === 'fav' || (t.kind === 'local' && t.id) || t.mineKey);
/* 记住"实际听过的那一项", 随机上一首优先回到它 */
function noteHistory(from) {
  if (!S.queue.length) return;
  const i = Number.isInteger(from) ? from : S.qi;
  if (!Number.isInteger(i) || i < 0 || i >= S.queue.length) return;
  if (PL.hist[PL.hist.length - 1] !== i) PL.hist.push(i);
  if (PL.hist.length > 200) PL.hist.splice(0, PL.hist.length - 200);
}
function queueSave() {
  try {
    localStorage.setItem('dd.queue', JSON.stringify({
      q: S.queue.map(t => (t.kind === 'fav' ? { kind: 'fav', song: t.song } : t)), i: S.qi,
    }));
  } catch (e) { }
}
/* 队列存进 localStorage 后可能跨进程: sid、直链、代理封面都是本次后端进程的临时绑定,
   重启后同号可能已经属于另一首歌, 所以恢复时只留可公开重建的曲目信息和平台原生引用。
   这里失配的直接丢弃, 不把旧图/旧流挂到新歌曲上; 点播时由 mineUpgradeEntry 重新解析。 */
function queueFreshNet(t) {
  if (!t || t.kind !== 'net') return t;
  let origin = /^https?:\/\//i.test(t.originCover || '') ? t.originCover
    : (/^https?:\/\//i.test(t.cover || '') ? t.cover : '');
  if (!origin && /^\/api\/img\?u=/.test(t.cover || '')) {
    try { const u = decodeURIComponent(t.cover.slice('/api/img?u='.length)); if (/^https?:\/\//i.test(u)) origin = u; } catch (e) { }
  }
  const e = {
    kind: 'net', name: t.name || '', singer: t.singer || '', album: t.album || '',
    durationS: t.durationS || 0, sourceLabel: t.sourceLabel || '', manual: !!t.manual,
    pending: true, cover: origin,
  };
  if (t.mineKey) e.mineKey = t.mineKey;
  if (origin) e.originCover = origin;
  if (t.play && typeof t.play === 'object') e.play = t.play;
  return e;
}
function queueLoad() {
  try {
    const d = JSON.parse(localStorage.getItem('dd.queue') || '{}');
    if (Array.isArray(d.q) && d.q.length) {
      S.queue = d.q.map(queueFreshNet);                  // 丢弃跨进程失效的 sid/url/代理封面
      S.queue.forEach(t => { delete t.qid; qidOf(t); }); // 存下来的 qid 可能跟上一次会话撞号, 重新发一遍
      queueBump();
      S.qi = Math.min(Math.max(0, d.i || 0), d.q.length - 1);
      queueSave();                                      // 立即清掉 localStorage 里的旧临时绑定
    }
  } catch (e) { }
  syncQueueCount();          // 恢复出来的队列也要立刻反映到角标(不靠抽屉开着)
}
function appendQueue(tracks, label) {
  if (!tracks || !tracks.length) return;
  let added = 0;
  tracks.forEach(t => {
    const k = trackKey(t);
    if (S.queue.some(x => trackKey(x) === k)) return;
    t.manual = true;
    qidOf(t);
    S.queue.push(t);
    added++;
  });
  if (added) queueBump();
  queueSave();
  renderQueue();
  toast(added ? `已加入播放列表：${added} 首（队列共 ${S.queue.length} 首）` : '这些歌已经在播放列表里了');
}
function toggleQueue(force) {
  const d = $('#qDrawer');
  const on = force == null ? !d.classList.contains('open') : !!force;
  if (on === d.classList.contains('open')) return;
  d.classList.toggle('open', on);
  $('#btnQueue').classList.toggle('on', on);
  if (on) {
    d.classList.remove('hidden', 'closing');
    renderQueue();
    lgRowsIn('q');
    // §7 从右侧平滑进入 350ms(整块抽屉, 磨砂是它自己的 CSS backdrop-filter, 全程完整)
    lgSlidePanel(d, true, LG_A.queue.dur);
    lgReveal();             // [本地补丁] 抽屉盖上来, 同帧刷新镜片几何
  } else {
    closePanel(d);
  }
}
$('#btnQueue').onclick = e => { e.stopPropagation(); toggleQueue(); };
$('#qClose').onclick = () => toggleQueue(false);
$('#qClear').onclick = () => {
  if (!S.queue.length) return;
  reqNew(null);            // 清空 = 旧请求全部作废: 还在解析的/等延时的都不许再把歌放回来
  queueBump();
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
let qStructSig = '';                     // 队列结构: 有哪些条目、什么顺序
let qItemSig = '';                       // 条目内容: 每行显示的歌名/歌手/来源/是否手动/封面
let qLen = 0;
/* 数量只有一个来源: S.queue.length。角标 / 抽屉计数都从这里写, 跟抽屉开不开没关系。
   0 首 -> 藏角标; 1-99 -> 数字; 100 起 -> 99+; 抽屉里的 #qCount 永远显示真实条数。 */
function syncQueueCount() {
  const n = S.queue.length;
  const badge = $('#qBadge');
  if (badge) {
    const txt = n > 99 ? '99+' : String(n);
    if (badge.textContent !== txt) badge.textContent = txt;
    badge.classList.toggle('hidden', n === 0);
  }
  const c = $('#qCount');
  if (c) c.textContent = `${n} 首`;
}
/* 队列结构(身份 + 顺序): 换队列/增删/重排会变, 单纯切歌不会变 */
function queueStructSig() {
  return S.queue.map(t => qidOf(t) + '|' + trackKey(t)).join('\u0001');
}
/* 条目内容: 解析回填(歌名/封面/来源)会变, 单纯切歌不会变 */
function queueItemSig() {
  return S.queue.map(t => {
    const s = songOfPlayable(t) || {};
    return [s.name || '', s.singer || '', s.sourceLabel || '', t.manual ? '1' : '', s.coverUrl || ''].join('\u0004');
  }).join('\u0001');
}
function renderQueue(force) {
  const box = $('#qList');
  if (!box) return;
  syncQueueCount();                       // 角标/计数只写这一处, 两个分支不再各写一遍
  // [本地补丁] 队列没真变就不重建 —— 原来每次调用都整列重建, 滚动位置回到顶部、序号整列重排,
  // 看着就是"数字乱跳"。结构 + 条目内容都没变时(典型: 只是切了首歌), 连高亮都不用重建,
  // 只把 .cur 挪一下: 不重播入场动画、滚动位置不动、正在拖的那一行也不会被打断。
  const ss = queueStructSig(), is = queueItemSig();
  if (!force && ss === qStructSig && is === qItemSig) {
    const curK0 = trackKey(S.cur);
    [...box.children].forEach((el, i) => el.classList.toggle('cur', !!curK0 && curK0 === trackKey(S.queue[i])));
    return;
  }
  qStructSig = ss;
  qItemSig = is;
  const qGrew = S.queue.length > qLen;          // [本地补丁] 只有"变多了"才播入场动画(删一首不该整列重跳)
  qLen = S.queue.length;
  const keepScroll = box.scrollTop;
  $('#qEmpty').classList.toggle('hidden', S.queue.length > 0);
  box.innerHTML = '';
  const frag = document.createDocumentFragment();
  S.queue.forEach((t, i) => {
    const s = songOfPlayable(t) || {};
    const el = document.createElement('div');
    el.className = 'qrow' + (S.cur && trackKey(S.cur) === trackKey(t) ? ' cur' : '');
    el.draggable = true;
    el.dataset.qi = i;
    if (i < 10) el.style.setProperty('--i', i);
    el.innerHTML = `
      <span class="qi">${i + 1}</span>
      <span class="qcover" style="${s.coverUrl ? `background-image:url(${esc(s.coverUrl)});background-size:cover` : ''}">${s.coverUrl ? '' : '♪'}</span>
      <span class="qmain"><span class="qn">${esc(s.name || '—')}</span>
        <span class="qs">${esc(s.singer || '')}${s.sourceLabel ? ' · ' + esc(s.sourceLabel) : ''}${t.manual ? ' · 手动加入' : ''}</span></span>
      ${heartHtml(s)}
      <button class="qdel" title="从队列移除">✕</button>`;
    el.onclick = e => {
      if (e.target.closest('.qdel') || e.target.closest('[data-heart]')) return;
      playQueueAt(i, t);
    };
    el.querySelector('.qdel').onclick = e => {
      e.stopPropagation();
      S.queue.splice(i, 1);
      if (S.qi >= i) S.qi = Math.max(0, S.qi - 1);
      queueBump();                       // 队列删了一条: 之前"沿队列往下走"的延时动作不做数了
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
      queueBump();                       // 顺序变了: 提醒延时里的自动跳歌按新顺序重新定位
      queueSave();
      renderQueue();
    };
    frag.appendChild(el);
  });
  box.appendChild(frag);
  box.scrollTop = keepScroll;                 // [本地补丁] 重建也把滚动位置放回去(否则看队列时会被顶回顶部)
  if (qGrew) lgRowsIn('q');
  refreshMineRows();                          // 私人FM 续进来的歌，列表里的"正在播"高亮跟着走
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
    m.querySelector('[data-a=play]').onclick = () => { closeCtx(); playLocalRow(it); };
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
    lgModal(true);                        // §9 打开: 缩放 .96→1 / 260ms
    const done = vals => {
      inp.classList.remove('hidden');
      box.remove();
      lgModal(false);                     // §9 关闭: 180ms 之后再 hidden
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
    lgModal(true);                        // §9 打开: 缩放 .96→1 / 260ms
    setTimeout(() => { inp.focus(); inp.select(); }, 40);
    $('#modalOk').onclick = () => { const v = inp.value.trim(); resolve3(v); };
    $('#modalCancel').onclick = () => resolve3(null);
    inp.onkeydown = e => {
      if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); resolve3(inp.value.trim()); }
      if (e.key === 'Escape') { e.preventDefault(); resolve3(null); }
    };
    function resolve3(v) {
      inp.onkeydown = null;
      lgModal(false);                     // §9 关闭: 180ms
      modalResolve = null;
      resolve(v);
    }
  });
}
function closeCtxKeys() { closeCtx(); }
/* 通用确认弹窗（复用同一个 #modal，把输入框收起来，塞一段说明进去）。返回 true/false。
   退出登录用它：标题里写清平台 + 昵称，取消就是什么都不做。 */
function askConfirm(title, html, okText) {
  return new Promise(resolve => {
    const m = $('#modal');
    $('#modalTitle').textContent = title;
    const inp = $('#modalInput');
    inp.classList.add('hidden');
    inp.onkeydown = null;
    const old = m.querySelector('.modal-pick');
    if (old) old.remove();
    const box = document.createElement('div');
    box.className = 'modal-pick';
    box.innerHTML = html || '';
    const acts = m.querySelector('.modal-acts');
    if (acts) acts.parentNode.insertBefore(box, acts); else m.querySelector('.modal-box').appendChild(box);
    const ok = $('#modalOk');
    const okWas = ok.textContent;
    if (okText) ok.textContent = okText;
    lgModal(true);
    const done = v => {
      ok.textContent = okWas;
      inp.classList.remove('hidden');
      inp.onkeydown = null;
      box.remove();
      $('#modalOk').onclick = null;
      $('#modalCancel').onclick = null;
      lgModal(false);
      resolve(v);
    };
    $('#modalOk').onclick = () => done(true);
    $('#modalCancel').onclick = () => done(false);
  });
}
function closeModal() {
  lgModal(false);                         // §9 关闭: 180ms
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
async function init() {
  const appearanceReady = Promise.all([prepareAppearance(), loadWindowInfo()]);
  watchFrost();
  showWhenReady(appearanceReady);
  startVisLoop();
  window.addEventListener('resize', () => { fitCanvas(cvMain, ctxMain); if (S.fs) fitCanvas(cvFs, ctxFs); });
  $('#audio').volume = .85;
  restorePrefs();
  api('/api/about').then(a => { aboutCache = a; document.title = a.app; $('#ver').textContent = 'v' + a.version; }).catch(() => { });
  let fold = '0';
  try { fold = localStorage.getItem('dd.tasteOpen') || '0'; } catch (e) { }
  setTasteFold(fold === '1');
  loadSources().catch(err => toast('音源读取失败: ' + err.message));
  loadPlaybackSources();
  refreshPlaybackSourceUI();
  setStatus('就绪', 'ok');
  queueLoad();
  loadPlGrid();                       // 喜欢集合 + 歌单角标, 首屏就绪
  renderQueue();
  pollTasks(true);
  watchAssets();
  dlStart();
  setInterval(mineTick, 3000);        // 「我的」页在看的解析结果/私人FM 排数
  if (location.hash) restoreRoute(); else loadReco();
  updateLibCount();
  S.inited = true;
  if (!location.hash) $('#kw').focus();
}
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
  viz_h: 16, viz_gain: 120, viz_alpha: 85, low_perf: 'auto',
};
const ACCENT_PRESETS = [265, 330, 200, 160, 45, 15, 0];
S.look = Object.assign({}, LOOK_DEFAULT);
let lookTimer = 0, lookRevision = 0, savedLookRevision = 0;
let lookWrite = Promise.resolve();
let weCache = null, updCache = null;

/* ---------------- 液态玻璃：交给上游库 liquidGL（MIT · github.com/naughtyduk/liquidGL · v3.0.0） ----------------
   以前那套是自己拿 backdrop-filter + 现画 SVG 位移图拼的，观感一般，已经删掉。
   现在把 .glass 交给 liquidGL：WebGPU → WebGL → CSS backdrop-filter 自动降级，
   真折射、斜面高光、砂面颗粒都由它算；背景里的 <video> 它自己会识别。
   库里的 refraction / bevelDepth / bevelWidth / frost / aberration / specular 每帧都从 lens.options 读，
   所以滑块直接改这些字段就能实时生效，不用重建镜片。 */
let lgMap = new Map();          // 元素 → 镜片, 一一对应。切页面时绝不拆(隐藏的镜片库自己会跳过)
let lgSeq = 0, lgCreated = 0;
let lgRes = 1.25, lgResOverride = 0;
// [本地补丁] 网页壁纸的 iframe 渲染在独立文档里，GPU 镜片抓不到它的实时像素。
// 这种背景不用镜片，交给浏览器原生 backdrop-filter 直接采样 iframe（见 lgSetWebWallpaper）。
let lgWebCssOnly = false;
/* 折射快照的分辨率是这套效果里最贵的一项: 动态壁纸每帧要把整屏重传一次纹理, 得降档;
   静态图和纯色背景可以用高分辨率。lgResOverride 给探针比较用。 */
function lgWantRes() {
  if (lgResOverride) return lgResOverride;
  // 注意: 这里的容器是 class="bg-pic"(不是 id #bgPic) —— 之前那个选择器一个都匹配不上,
  // 于是用着视频壁纸也按静态图给 1.5 倍快照, 每帧重传放大后的纹理, 白白四倍开销。
  const dyn = document.querySelector('.bg-pic video, .bg-pic canvas, .bg-pic iframe, .bg video, .bg canvas');
  return dyn ? 0.75 : 1.5;
}

// Keep a lens when its page is hidden. Newly inserted cards get the same
// optical settings as existing ones, with the CSS blur active underneath.
const LG_TARGETS = '.sidebar.glass, footer.player.glass, .view:not(.hidden) :is(.glass,.topic,.plcard):not(.hidden)';
const lgCssFallback = new WeakSet();

function lgSelFor(el) {                 // 一次只加一个元素, 得给它一个唯一选择器
  if (!el.dataset.lgid) el.dataset.lgid = String(++lgSeq);
  return '[data-lgid="' + el.dataset.lgid + '"]';
}
/* 磨砂度和壁纸模糊都用 CSS 像素。 */
function lgFrostPx() {
  const fr = Math.max(0, Math.min(100, (S.look || {}).frost == null ? 60 : +S.look.frost)) / 100;
  return Math.pow(fr, 1.3) * 40;                         // 与 --bg-blur 同量程: 0..40px
}
function lgGlassStrength() {
  return Math.max(0, Math.min(100, +((S.look || {}).glass) || 0)) / 100;
}
function lgOptsFor(elements, edge) {
  const g = lgGlassStrength();
  return {
    target: elements.map(lgSelFor).join(', '),
    snapshot: 'body', engine: 'auto', resolution: lgRes,
    content: false,                      // Keep labels and controls in the live DOM.
    refraction: 0.004 + g * 0.046,       // 玻璃强度 → 把背景掰弯的力度
    bevelDepth: 0.030 + g * 0.120,       // 斜面深度
    bevelWidth: 0.120 + g * 0.100,       // 斜面宽度
    frost: 0,                            // 镜片自己不再糊(模糊归 CSS backdrop-filter), 只折射
    // 一点点色散, 更像真玻璃。注意 offset 是屏幕 UV 比例(玻璃拉满时边缘约 5% 屏宽),
    // 所以系数要按 px 量级给: 0.05~0.11 会让每个通道错开 4~8px, 边缘糊成一条条彩虹。
    aberration: 0.010 + g * 0.022,
    specular: true,                      // 边缘镜面高光
    shadow: false,                       // 镜片多, 投影留给 CSS(库的投影层很吃性能)
    // This bundled version resolves its reveal callback as soon as the renderer has a texture.
    tilt: false, reveal: 'fade',
    tint: edge ? 'rgba(255,255,255,0.12)' : 'rgba(255,255,255,0.05)',
  };
}
let startupLayersReady = false;
const lensReady = new WeakMap();

async function showWhenReady(appearanceReady) {
  let deadline;
  const prepare = async () => {
    await appearanceReady;
    if (startupLayersReady) return;
    startupLayersReady = true;
    lgSync();
    await Promise.all([...lgMap.values()].map(lens => lensReady.get(lens)));
  };
  const timeout = new Promise(resolve => { deadline = setTimeout(resolve, 3100); });
  try {
    await Promise.race([prepare(), timeout]);
  } catch (err) {
    console.warn('启动外观准备失败', err);
  } finally {
    clearTimeout(deadline);
    if (!startupLayersReady) {
      startupLayersReady = true;
      setTimeout(lgSync, 0);
    }
    document.documentElement.classList.remove('dd-boot');
    lgObserveViews();       // [本地补丁] 异步渲染出来的卡片也走"插入当帧就挂玻璃"
    // Paint the prepared page before the desktop launcher brings the window on-screen.
    let sent = false;
    const reveal = () => {
      if (sent) return;
      sent = true;
      clearTimeout(fallback);
      fetch('/api/boot-ok', { method: 'POST' }).catch(() => { });
    };
    const fallback = setTimeout(reveal, 90);
    requestAnimationFrame(() => requestAnimationFrame(reveal));
  }
}

function lgLive() {
  const g = lgGlassStrength();
  for (const lens of lgMap.values()) {
    const o = lens && lens.options; if (!o) continue;
    o.refraction = 0.004 + g * 0.046;
    o.bevelDepth = 0.030 + g * 0.120;
    o.bevelWidth = 0.120 + g * 0.100;
    o.aberration = 0.010 + g * 0.022;
    o.specular = true;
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
// 仅在诊断工具读取时统计镜片重叠，滚动和切页无需两两比较。
function lgOverlapCount() {
  const items = [...lgMap.keys()].filter(el => el.isConnected);
  if (items.length < 2) return 0;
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
    if (onTop) blurred++;
  }
  return blurred;
}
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
// 只让列表前几行的文字错峰入场，长歌单不需要逐行读写布局。
function lgRowsIn(view) {
  const lists = { plone: '#plSongs', reco: '#tasteList', search: '#results',
    library: '#libList', tasks: '#taskList', q: '#qList', mine: '#mineFmList' };
  if (!lists[view]) return;
  const box = $(lists[view]);
  box.classList.add('rows-in');
  clearTimeout(box._rowsInT);
  box._rowsInT = setTimeout(() => box.classList.remove('rows-in'), 360);
}
window.addEventListener('resize', () => lgNavPill(true));

/* 同步镜片: 只加新的、只拆真没了的, 别的原地不动 —— 所以切页面是瞬时的, 看不到重载 */
function lgSync() {
  if (LOW_PERF.active || !startupLayersReady || lgWebCssOnly || typeof window.liquidGL !== 'function') return false;
  if (!lgMap.size) lgRes = lgWantRes();
  for (const [el, lens] of lgMap) {
    if (el.isConnected) continue;
    lens.destroy();
    lgMap.delete(el);
  }
  const fresh = [...document.querySelectorAll(LG_TARGETS)]
    .filter(el => !lgMap.has(el) && !lgCssFallback.has(el));
  if (fresh.length) {
    const chrome = fresh.filter(el => el.matches('.sidebar, footer.player'));
    const cards = fresh.filter(el => !el.matches('.sidebar, footer.player'));
    lgAdd(chrome, true);
    lgAdd(cards, false);
    document.body.classList.toggle('liquid-on', lgMap.size > 0);
  }
  return lgMap.size > 0;
}

function lgAdd(elements, edge) {
  if (!elements.length) return;
  // A group shares one capability check. Resolve each new lens independently,
  // including a callback that runs synchronously on an already-warm renderer.
  const ready = new Map();
  const signals = new Map();
  for (const el of elements) {
    ready.set(el, new Promise(resolve => signals.set(el, resolve)));
  }
  try {
    const opts = lgOptsFor(elements, edge);
    opts.on = { init(lens) { signals.get(lens.el)?.(); signals.delete(lens.el); } };
    const result = window.liquidGL(opts);
    for (const lens of Array.isArray(result) ? result : [result]) {
      if (!lens) continue;
      const el = lens.el;
      if (!lens.renderer) {
        lens.destroy();
        lgCssFallback.add(el);
        continue;
      }
      lgMap.set(el, lens);
      lensReady.set(lens, ready.get(el));
      el.classList.add('lensed');
      lgWrapLens(lens);          // [本地补丁] 圆角跟 scale 缩放 + 出滚动区剔除
      lgHookRenderer(lens.renderer);  // [本地补丁] 接入库的渲染循环(动画先写位置)
      lgCreated++;
    }
  } catch (err) { console.warn('liquidGL 挂镜片失败, 退回 CSS 磨砂', err); }
}
/* 背景换档(动态↔静态)会改快照分辨率, 那是建渲染器时定死的, 只有这种时候才真的重建 */
function lgEnsureRes() {
  if (LOW_PERF.active || lgWebCssOnly) return false;
  const want = lgWantRes();
  if (want === lgRes) return false;
  const old = lgMap.size;
  for (const lens of lgMap.values()) { try { lens.destroy(); } catch (e) { } }
  lgMap.clear(); lgRes = want;
  if (old) lgSync();
  return true;
}
let lgCapTimer = 0;
function lgRecaptureSoon(delay = 120) {
  clearTimeout(lgCapTimer);
  if (LOW_PERF.active || lgWebCssOnly) return;
  lgCapTimer = setTimeout(() => {
    if (LOW_PERF.active) return;
    try { if (!lgEnsureRes()) window.liquidGL?.recapture?.(); } catch (e) { }
  }, delay);
}
/* [本地补丁] 露出动画的自愈。库把镜片元素和画布都设成 opacity 0, 靠 _reveal() 的
   requestAnimationFrame 动画拉起来 —— 窗口一旦被遮挡/最小化, 浏览器把 RAF 停掉, 动画就卡在
   半路, 而 renderer._revealAnimating 永远停在 true, 之后所有 _reveal() 直接 return。
   后果: 回到前台时玻璃整块不显示, 卡片还停在 opacity 0(整张卡看不见)。
   窗口重新可见或获得焦点时先重放，700ms 后恢复绘制状态。 */
function lgHealReveal() {
  if (LOW_PERF.active || lgWebCssOnly || document.documentElement.classList.contains('dd-boot')) return;
  try {
    const L = window.liquidGL;
    if (!L || !L.healReveal) return;
    L.healReveal(false);
    setTimeout(() => { try { L.healReveal(true); } catch (e) { } }, 700);
  } catch (e) { }
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) lgHealReveal(); });
window.addEventListener('focus', lgHealReveal);
function lgStop() {                      // 只在彻底关掉时用
  clearTimeout(lgCapTimer);
  lgCapTimer = 0;
  for (const el of lgMap.keys()) el.classList.remove('lensed');
  for (const lens of lgMap.values()) { try { lens.destroy(); } catch (e) { } }
  lgMap.clear();
  document.body.classList.remove('liquid-on');
}
/* 低档不是给镜片降帧，而是卸掉全部镜片：销毁库的 WebGL/WebGPU 后端、画布、观察器和循环。
   正在走的外壳过渡先落到终态；正常档再次进入时由 lgSync 用原正常参数重新建镜片。 */
function lgSuspendForLowPerf() {
  clearTimeout(lgCapTimer);
  lgCapTimer = 0;
  if (lgFallbackRaf) { cancelAnimationFrame(lgFallbackRaf); lgFallbackRaf = 0; }
  for (const [el] of [...lgAnims]) {
    const a = lgAnims.get(el);
    lgCancelAnim(el);
    // 关闭中的抽屉/歌词栏不能停在半路；正常收尾回调把终态（hidden）落实。
    if (a && a.onDone) { try { a.onDone(); } catch (e) { } }
  }
  try { lgStop(); } catch (err) { console.warn('低性能模式卸载玻璃失败', err); }
  lgHookedLoop = 0;
  lgActiveUntil = 0; lgLastAmbientAt = -1e9; lgBudgetAt = -1e9; lgLastTickAt = -1e9;
}

/* 网页壁纸走 CSS 光学层。
   liquidGL 的每块镜片是画在全屏 WebGPU/WebGL 画布上的：它只采样自己抓的整页快照，
   而快照里没有 iframe 的像素。画布压在网页壁纸上方时，卡片里的位置就被一块近乎
   纯黑的快照占住了；浏览器自己的 backdrop-filter 又只能看到画布，看不到画布后面的
   网页，于是卡片既没有折射也没有实时模糊，只剩底色。

   这里在网页壁纸期间彻底卸掉镜片（不占 GPU、也不留画布），恢复 .glass / .topic /
   .plcard 原生的 backdrop-filter。浏览器能直接对 iframe 的实时画面做高斯模糊，
   星星、动画、鼠标交互都会跟着变；切回图片、视频或纯色背景时再等素材就绪重建镜片。 */
function lgSetWebWallpaper(on) {
  on = !!on;
  if (lgWebCssOnly === on) return;
  lgWebCssOnly = on;
  document.body.classList.toggle('web-wallpaper', on);
  if (on) {
    clearTimeout(lgCapTimer);
    try { lgStop(); } catch (err) { console.warn('网页壁纸切换 CSS 磨砂失败', err); }
    return;
  }
  // 此时调用方已确认非网页背景就绪。网页阶段没有抓图，直接按新背景重建。
  lgRes = lgWantRes();
  lgSync();
  if (startupLayersReady) lgReveal();
}

/* ==========================================================================
   [本地补丁] 卡片动画 × 玻璃渲染: 统一时钟 (材质不动, 外壳动)
   --------------------------------------------------------------------------
   要解决的问题: 卡片带位移动画时, CSS 和 GPU 折射各算各的 —— 玻璃滞后、首帧
   缺折射、滚动区外留残影。这里的做法全部只用活源里真实存在的 API:

   ① 卡片外壳的位移/缩放由 lgAnims 这套管理器写 style.transform: 每帧一次推进,
      先把所有值算好再批量写, 避免读-写交错触发布局。
   ② 复用库自己的持续 rAF 循环(renderAll → renderer.render), 钩住 render: 在库
      读几何**之前**把这一帧的 transform 写完。于是顺序天然是
         [动画写位置] → [库 updateMetrics 读 rect] → [库裁剪] → [库绘制]
      不新建第二套循环; 只有 GPU 镜片一个都没建成时才退化成一条轻量 rAF。
   ③ 镜片圆角跟着外壳的 transform scale 一起缩放(缩放卡片时玻璃圆角不再错位)。
   ④ 出了滚动容器可视区的镜片整块剔除, 不在滚动区外留残影。
   ⑤ 打开页面/面板后在同一任务里同步"建镜片 → 读几何 → 画一帧", 首帧就有玻璃;
      不使用任何 setTimeout 等玻璃加载。GPU 没就绪时 CSS backdrop-filter 一直顶着
      (style.css 里那些 !important 的基础规则), 所以不会露出清晰背景。
   ⑥ 入场动画只做外壳的位移/缩放 + 内容层淡入 —— 材质层(卡片底色 / ::before 高光 /
      .frost 颗粒 / backdrop-filter)永远不参与透明度动画。
   ========================================================================== */
const lgAnims = new Map();                 // element → 动画参数(结构见 lgAnimate)
const lgEntering = new WeakSet();          // 正在走入场动画的卡片
const lgScrollBoxCache = new WeakMap();    // 卡片 → 最近的滚动容器(或 null)
const lgScrollRectCache = new Map();       // 滚动容器 → 本帧 rect
let lgLastTickAt = -1e9;                   // 上一次推进动画的真实时间(节流用)
let lgHookedLoop = 0;                      // 已接入库渲染循环的渲染器数
let lgFallbackRaf = 0;                     // 无 GPU 时的降级循环
let lgFrames = 0;                          // 库渲染循环跑过的帧数(自建, 供探针比对)
/* [本地补丁·环境帧预算] 镜片里的慢速镜面高光靠 u_time 连续变化，库因此把
   specular 当成"永远在动"，在 300Hz 屏上每帧都重画全部可见镜片。静止时降到
   24fps 只减少取样；真实时间仍传给着色器，高光路径/速度/形状原样保留。
   外壳入场、切页/弹层、悬停、按下、滚轮/滚动、键盘与窗口变化期间不降——
   这些帧走满显示刷新，保持跟手。显式首帧（lgReveal/兜底）也不受节流。 */
const LG_AMBIENT_FPS = 24;
const LG_INTERACTION_HOLD = 200;
let lgActiveUntil = 0, lgLastAmbientAt = -1e9, lgBudgetAt = -1e9;

/* ---- 动画参数表(要调手感只改这里, 数字对应用户给的规格) --------------------
   §1 页面切换 300ms / 16px→0 / easeOutCubic
   §2 推荐卡片 420ms / 24px 起 / .965→1 / 回弹封顶 1.006
   §6 歌词侧栏 360ms 从右进场    §7 播放队列 350ms 从右进场
   §8 错峰 20ms 一档, 封顶 100ms, 最多前 8 张可见卡片
   §9 弹窗 开 260ms(scale .96→1) / 关 180ms —— 时间写在 style.css 的 keyframes 上 */
const LG_A = {
  page: { dur: 300, dy: 16 },
  card: { dur: 420, dy: 24, scale: .965, over: 1.006 },
  lyric: { dur: 360 },
  queue: { dur: 350 },
  stagger: { step: 20, max: 100, count: 8 },
};
/* 回弹封顶 1.006 = 缓动峰值 1.1713 乘上 (.965→1) 这 0.035 的行程:
   cardSpring 的 c1 就取到刚好 1.1713(峰值缩放 1.00599)。lgTick 里还有一道
   maxScale 硬夹, 所以就算以后改缓动也不会弹过头。 */
const LG_CARD_C1 = 2.35;
/* 哪些算"卡片": 与 LG_TARGETS 里那些会挂镜片的元素一致(侧栏/播放栏/面板不算)。
   「我的」界面里除了歌单卡(.plcard)和我喜欢的音乐(.card), 还有三块同类东西一起走
   同一套入场曲线: 账号卡 .mine-head、私人FM 盒 .mine-fm、未登录卡 .mine-login。
   都是"玻璃壳", 只动外壳 transform, 材质层不参与。
   注意**不要**把曲目行 .row.mine-track 收进来: 私人FM / 每日推荐那两张表在曲目解析
   期间会整表重渲染(实测 12 秒内 4 次 × 20 个节点), 收进来就变成"每几秒滑一次"。
   行只做交互态(见 style.css 里 .row.mine-track 那组规则), 不做入场。 */
const LG_ENTER_SEL = '.plcard, .topic, .card, .we-card, .mine-head, .mine-fm, .mine-login';
/* 这些容器里的卡片不走入场动画(侧栏/播放栏/面板/抽屉) */
const LG_ENTER_SKIP = '#lyricsPane, #qDrawer, .sidebar, footer.player, #ctxMenu';
/* 滚动容器: 卡片实际被裁在谁里面(不写 overflow 的祖先不用找) */
const LG_SCROLL_HOST = '.view, .list, #fsLines, .lyrics-body';

/* 「动效」开关 + 系统级 prefers-reduced-motion: 两条都算关动画, 一律直接给终态 */
function lgMotionOff() {
  if (LOW_PERF.active || document.body.classList.contains('no-motion')) return true;
  try { return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); }
  catch (e) { return false; }
}

function lgEase(kind, t) {
  if (t <= 0) return 0;
  if (t >= 1) return 1;
  if (kind === 'cardSpring') {             // 卡片缩放: 峰值 1.1713 → 缩放峰值正好 1.006
    const c1 = LG_CARD_C1, p = t - 1;
    return 1 + (c1 + 1) * p * p * p + c1 * p * p;
  }
  if (kind === 'spring') {                 // 轻微回弹: 终点过冲一点点再收住
    const c1 = 1.35, p = t - 1;
    return 1 + (c1 + 1) * p * p * p + c1 * p * p;
  }
  if (kind === 'linear') return t;
  return 1 - Math.pow(1 - t, 3);           // easeOutCubic / --arrive: 快速起步, 缓收
}

function lgWriteTransform(el, x, y, s) {
  // 值不合法就这一帧先不写(宁可少写, 也不能把外壳写成 NaN —— 写进去浏览器会直接
  // 丢弃这条 transform, 卡片就卡在半路再也不动了)。收尾交给 lgTick 负责。
  if (!isFinite(x) || !isFinite(y) || !isFinite(s)) return;
  el.style.transform = 'translate3d(' + Math.round(x * 100) / 100 + 'px,' +
    Math.round(y * 100) / 100 + 'px,0) scale(' + Math.round(s * 100000) / 100000 + ')';
}

/* 注册一个"外壳"动画。start 允许在未来(delay), 但初值立刻写下去 ——
   这样第一帧看到的就是起始位置, 不会先闪一下终点位置。

   打断规则(§ 动画打断机制):
   · 同一个元素同一时刻只有一条动画 —— 再调一次就是覆盖 Map 里那一条, 旧的
     onDone 永远不会触发(所以旧的"关闭动画"不会把重新打开的面板隐藏)。
   · 覆盖时默认**从当前位置接着走**(fromCurrent): 拿上一帧已经写下去的值当起点,
     所以快速连点/反复切页不会突然跳回初始位置。
   · 每个元素一个状态, 不可能有两个动画同时写同一个 transform。 */
function lgAnimate(el, cfg) {
  if (LOW_PERF.active) return null;
  const prev = lgAnims.get(el);
  const fromCurrent = cfg.fromCurrent !== false;      // 默认续跑
  const cx = prev && isFinite(prev.curX) ? prev.curX : null;
  const cy = prev && isFinite(prev.curY) ? prev.curY : null;
  const cs = prev && isFinite(prev.curS) ? prev.curS : null;
  const a = {
    el,
    // start 不在这里定死: 锚到"真正出帧的那一帧"(见 lgTick)。
    // 否则切页/开面板那个同步任务本身要是重(新建镜片 + 快照), 动画会在第一帧
    // 之前就跑完, 卡片看上去根本没入场。
    start: null,
    delay: Math.max(0, cfg.delay || 0),
    duration: Math.max(0, cfg.duration || 0),
    fromX: (fromCurrent && cx !== null) ? cx : (cfg.fromX || 0), toX: cfg.toX || 0,
    fromY: (fromCurrent && cy !== null) ? cy : (cfg.fromY || 0), toY: cfg.toY || 0,
    fromScale: (fromCurrent && cs !== null) ? cs : (cfg.fromScale == null ? 1 : cfg.fromScale),
    toScale: cfg.toScale == null ? 1 : cfg.toScale,
    easeXY: cfg.easeXY || 'easeOutCubic',
    easeScale: cfg.easeScale || 'easeOutCubic',
    maxScale: cfg.maxScale == null ? null : cfg.maxScale,
    curX: null, curY: null, curS: null,
    onDone: cfg.onDone || null,
  };
  // 动画期间先关掉元素自己的 CSS transform 过渡: 我们每帧都在写值, 再叠一层
  // .22s 过渡, 视觉落点会比曲线慢两百来毫秒(玻璃跟着 rect 走所以不会脱节, 但会发闷)。
  // 结束时会把它原样还回去, hover/按压的手感不受影响。
  // 原值只在**第一次**动这个元素时取: 半路被打断再注册时, 元素上留着的
  // transition:none / will-change:transform 是我们自己刚写的, 继承上一条的原始值,
  // 否则收尾会把"临时关掉的过渡"当成原状还回去 —— 那张卡的 hover 过渡就永久没了。
  a.prevTransition = prev ? prev.prevTransition : el.style.transition;
  el.style.transition = 'none';
  // 只有真正在动的这一段时间才给 will-change, 收尾就摘掉 —— 不做永久提升
  a.prevWill = prev ? prev.prevWill : (el.style.willChange || '');
  el.style.willChange = 'transform';
  lgAnims.set(el, a);
  lgWriteTransform(el, a.fromX, a.fromY, a.fromScale);
  lgEnsureLoop();
  return a;
}
function lgCancelAnim(el) {
  const a = lgAnims.get(el);
  if (!a) return;
  lgAnims.delete(el);
  lgReleaseStyles(el, a);                     // 中途取消也要把内联样式/过渡/will-change 还回去
  // 入场登记也要一起撤销: 否则被取消过的卡片会被当成"还在入场", 永远轮不到下一次
  if (lgEntering.has(el)) {
    lgEntering.delete(el);
    el.classList.remove('lg-enter');
    el.style.removeProperty('--lg-delay');
  }
}

/* 动画收尾: 去掉内联 transform, 并且这一次样式重算不带过渡
   (否则 .plcard 自己的 transition 会把"回原位"再演一遍) —— 同 lgNavPill 的做法 */
function lgRestoreTransform(el, prevTransition) {
  const prev = prevTransition == null ? el.style.transition : prevTransition;
  el.style.transition = 'none';
  el.style.transform = '';
  void el.offsetWidth;
  el.style.transition = prev;
}

/* 收尾(动画正常结束或中途取消)统一走这里: 临时资源全部还回去(性能要求 6) */
function lgReleaseStyles(el, a) {
  lgRestoreTransform(el, a ? a.prevTransition : undefined);
  if (a && a.prevWill !== undefined) el.style.willChange = a.prevWill;
}

/* DOM 被移除的元素必须离开动画表(性能要求 6 / 打断机制), 顺手把临时样式摘掉 */
function lgDropDisconnected() {
  if (!lgAnims.size) return 0;
  let n = 0;
  for (const [el, a] of lgAnims) {
    if (el.isConnected) continue;
    lgAnims.delete(el);
    if (a.prevWill !== undefined) el.style.willChange = a.prevWill;
    n++;
  }
  return n;
}

/* 已经藏起来(.hidden 子树里)的元素就别再烧动画了 —— 看不见的地方不需要每帧写
   变换、也不需要每帧重画它的镜片(性能要求 4)。切视图/关面板时清一次。
   注意: 只丢"隐藏"的; 正在出场的那个视图和它的卡片不受影响。 */
function lgDropHiddenAnims() {
  if (!lgAnims.size) return 0;
  let n = 0;
  for (const [el] of lgAnims) {
    if (el.isConnected && !(el.closest && el.closest('.hidden'))) continue;
    lgCancelAnim(el);
    n++;
  }
  return n;
}

/* 每帧: ① 算进度 → ② 批量写位置/缩放 → (库随后读几何) */
function lgTick(now) {
  if (!lgAnims.size) return;
  const writes = [];
  for (const [el, a] of lgAnims) {
    if (!el.isConnected) { lgAnims.delete(el); continue; }   // 已经从 DOM 里拿掉的不再管
    if (a.start === null) a.start = now + a.delay;   // 第一帧才起表
    let t = a.duration <= 0 ? 1 : (now - a.start) / a.duration;
    if (!isFinite(t)) t = 1;              // 时间异常宁可立刻收尾, 也不把卡片冻在半路
    const tt = t < 0 ? 0 : (t > 1 ? 1 : t);
    const eXY = lgEase(a.easeXY, tt);
    let s = a.fromScale + (a.toScale - a.fromScale) * lgEase(a.easeScale, tt);
    if (a.maxScale != null && s > a.maxScale) s = a.maxScale;    // 回弹封顶(§2 的 1.006)
    writes.push([el, a,
      a.fromX + (a.toX - a.fromX) * eXY,
      a.fromY + (a.toY - a.fromY) * eXY,
      s, tt]);
  }
  // 批量写, 不夹读 —— 值先全部算完, 这里只落 style
  for (const w of writes) {
    lgWriteTransform(w[0], w[2], w[3], w[4]);
    w[1].curX = w[2]; w[1].curY = w[3]; w[1].curS = w[4];   // 记下当前位置: 下一段动画从这里续
  }
  for (const w of writes) {
    if (w[5] < 1) continue;
    lgAnims.delete(w[0]);
    const a = w[1];
    if (a.onDone) { try { a.onDone(); } catch (e) { } }
    // 收尾由管理器统一负责: 清掉内联 transform, 并把动画期间关掉的那个过渡原样还回去
    lgReleaseStyles(w[0], a);
  }
}

/* 接入库的持续渲染循环: 在它读几何之前推进动画。同一个渲染器只钩一次。 */
function lgHookRenderer(renderer) {
  if (!renderer || renderer._lgHooked || typeof renderer.render !== 'function') return;
  renderer._lgHooked = true;
  // 启动玻璃出场、首屏自适应和库自己的 reveal 给足满帧时间，之后才进入省帧待机。
  lgActiveUntil = Math.max(lgActiveUntil, performance.now() + 1500);
  const orig = renderer.render;
  renderer.render = function (force) {
    // 节流只看**真实时间**, 绝不用 document.timeline.currentTime 当判据 ——
    // 实测它会在某些合成器/无头状态下停住不动, 一旦拿它判断"是不是新一帧",
    // lgTick 就只在第一帧跑一次: 动画停在起始位, 而且永远不释放。
    const now = performance.now();
    const fullRate = force === true || lgAnims.size > 0 || now < lgActiveUntil;
    if (!fullRate) {
      if (now - lgLastAmbientAt < 1000 / LG_AMBIENT_FPS - .6) return;
      lgLastAmbientAt = now;
    }
    if (now - lgLastTickAt >= 2) {
      lgLastTickAt = now;
      lgScrollRectCache.clear();                 // 每帧重取滚动容器 rect(数量很少)
      lgTick(now);
    }
    const out = orig.apply(this, arguments);
    lgFrames++;                                  // 自建帧计数(库内部变量拿不到, 探针要用)
    // 逐帧滞后探针(默认关, 只在 ?dbg/lgLagProbe 时记): 这一帧画完之后,
    // 把"镜片几何"和"卡片真实 rect"的偏差记下来 —— 动画跟不跟手就看这串数字。
    if (window.__lgLagProbe) { try { window.__lgLagLog.push(lgProbeLag()); } catch (e) { } }
    return out;
  };
  lgHookedLoop++;
}

/* 这些输入都可能让 CSS 过渡、悬停抬升、滚动或镜片背景发生变化：从最后一次输入
   起留 200ms 满帧窗口（足够 0.22~0.32s 的界面过渡收尾）；输入连续发生时窗口续期。 */
function lgMarkActive() { lgActiveUntil = Math.max(lgActiveUntil, performance.now() + LG_INTERACTION_HOLD); }
for (const ev of ['pointermove', 'pointerover', 'pointerout', 'pointerdown', 'pointerup',
                  'pointercancel', 'wheel', 'touchstart', 'touchmove', 'touchend', 'keydown', 'scroll']) {
  window.addEventListener(ev, lgMarkActive, { capture: true, passive: true });
}
window.addEventListener('resize', () => { lgActiveUntil = Math.max(lgActiveUntil, performance.now() + 300); });
document.addEventListener('visibilitychange', () => { if (!document.hidden) lgMarkActive(); });

function lgProbeLag() {
  let worst = 0, n = 0;
  for (const [el, lens] of lgMap) {
    if (!el.isConnected || !lens.rectPx) continue;
    const r = el.getBoundingClientRect();
    if (!(r.width > 1) || lgOutOfScrollClip(el, r)) continue;
    const p = lens.rectPx;
    const d = Math.max(
      Math.abs(r.left - p.left), Math.abs(r.top - p.top),
      Math.abs(r.width - p.width), Math.abs(r.height - p.height));
    if (d > worst) worst = d;
    n++;
  }
  // 顺手记一个正在动画的外壳的当前 transform - 这样每一帧的入场曲线都留在日志里
  let py = null, ps = null;
  for (const [el] of lgAnims) {
    const tr = el.style.transform;
    if (!tr) continue;
    const m1 = /translate3d\([^,]+,\s*([-\d.]+)px/.exec(tr);
    const m2 = /scale\(([-\d.]+)\)/.exec(tr);
    py = m1 ? +m1[1] : null;
    ps = m2 ? +m2[1] : null;
    break;
  }
  return { t: Math.round(performance.now()), worst: +worst.toFixed(2), n,
           anims: lgAnims.size, y: py, s: ps };
}

/* 动画时钟 = 库的渲染循环(见 lgHookRenderer), 这里只做**卡住兜底**:
   库的循环在某些情况下会停(掉帧、后台化、软件渲染一帧要一两秒), 光等它的话外壳
   会停在半路再也不动。这里的轻量 rAF 只是盯着时间: 库超过 LG_STALL_MS 没喂帧,
   就自己走一步并把那一帧画出来; 库在正常喂帧时它一个像素都不做, 动画跑完即退出。
   GPU 镜片一个都没建成时, 它自然就是唯一的动画循环(§2 的降级路径)。 */
const LG_STALL_MS = 100;
function lgEnsureLoop() {
  if (!lgAnims.size || lgFallbackRaf) return;
  const step = () => {
    lgFallbackRaf = 0;
    if (!lgAnims.size) return;
    // 时间一律用 performance.now(), 不用 rAF 时间戳: 实测两者能差好几秒
    // (本机无头环境差 4639.5ms), 两套时钟一混, 动画会在一帧里"瞬间跑完"。
    const now = performance.now();
    if (now - lgLastTickAt >= LG_STALL_MS) {
      lgLastTickAt = now;
      lgScrollRectCache.clear();
      lgTick(now);
      try {
        const r = window.__liquidGLRenderer__;
        if (r && !r._destroyed) r.render(true);   // 库没喂帧, 这一帧得自己补上(绕过环境节流)
      } catch (e) { }
    }
    if (lgAnims.size) lgFallbackRaf = requestAnimationFrame(step);
  };
  lgFallbackRaf = requestAnimationFrame(step);
}

/* 元素当前的真实缩放(含正在跑的过渡/animation 的插值值) */
function lgScaleOf(el) {
  const tr = window.getComputedStyle(el).transform;
  if (!tr || tr === 'none') return 1;
  const open = tr.indexOf('(');
  if (open < 0) return 1;
  const m = tr.slice(open + 1, -1).split(',').map(parseFloat);
  let a, b, c, d;
  if (m.length === 16) { a = m[0]; b = m[1]; c = m[4]; d = m[5]; }
  else if (m.length === 6) { a = m[0]; b = m[1]; c = m[2]; d = m[3]; }
  else return 1;
  const k = Math.sqrt(Math.abs(a * d - b * c));
  return (isFinite(k) && k > 0.0001) ? k : 1;
}

function lgScrollBoxOf(el) {
  let box = lgScrollBoxCache.get(el);
  if (box === undefined) {
    box = (el.closest && el.closest(LG_SCROLL_HOST)) || null;
    lgScrollBoxCache.set(el, box);
  }
  return box;
}
/* 整块落在滚动容器可视区之外(或容器自己隐藏了) → 这一帧不要画 */
function lgOutOfScrollClip(el, rect) {
  if (!rect || !(rect.width > .5) || !(rect.height > .5)) return true;
  const box = lgScrollBoxOf(el);
  if (!box) return false;
  let br = lgScrollRectCache.get(box);
  if (!br) { br = box.getBoundingClientRect(); lgScrollRectCache.set(box, br); }
  if (!(br.height > 1) || !(br.width > 1)) return true;
  const m = 2;                                   // 2px 容差, 贴边不算出界
  return rect.bottom <= br.top + m || rect.top >= br.bottom - m ||
         rect.right <= br.left + m || rect.left >= br.right - m;
}

/* 给每个镜片做两件事: 圆角跟着 scale 缩放; 出滚动区就整块剔除。
   注意是覆盖写(不是累乘), 而且只在 rect/缩放变化时才算圆角 —— 不会越算越大。 */
function lgWrapLens(lens) {
  const el = lens.el;
  if (!lens || lens._lgWrapped || typeof lens.updateMetrics !== 'function') return;
  lens._lgWrapped = true;
  const origUM = lens.updateMetrics;
  lens.updateMetrics = function () {
    origUM.call(this);
    const rect = this.rectPx;
    if (!rect) return;
    if (lgOutOfScrollClip(el, rect)) {
      this.rectPx = { left: 0, top: 0, width: 0, height: 0 };
      this.radiusCss = 0;
      this.radiusGl = 0;
      this._lgRadSig = '';
      return;
    }
    const k = lgScaleOf(el);
    const sig = rect.width + '|' + rect.height + '|' + k;
    if (sig === this._lgRadSig) return;
    this._lgRadSig = sig;
    const style = window.getComputedStyle(el);
    const raw = String(style.borderTopLeftRadius || '0').split(' ')[0];
    let r = parseFloat(raw) || 0;
    if (raw.trim().endsWith('%')) r = Math.min(rect.width, rect.height) * r / 100;
    r = Math.min(r, Math.min(rect.width, rect.height) * .5);
    this.radiusCss = r * k;                       // 外壳被 scale 后, 视觉圆角也跟着变
    this.radiusGl = this.radiusCss * Math.min(2, window.devicePixelRatio || 1);
  };
}

/* ⑤ 首帧: 建/复用镜片 → 同一任务里同步几何 → 立刻画一帧。不排队、不 setTimeout。 */
function lgReveal(root) {
  if (LOW_PERF.active || !startupLayersReady || lgWebCssOnly || typeof window.liquidGL !== 'function') return false;
  lgSync();
  // 几何逐镜片同步, 但**整幅只画一次** —— 一个镜片一次全屏绘制的话,
  // 18 张卡片会在同一个任务里画 18 帧, 直接把这一帧拖到几百毫秒, rAF 跟着掉。
  let any = null;
  for (const [el, lens] of lgMap) {
    if (!el.isConnected) continue;
    if (root && !root.contains(el)) continue;
    try { lens.updateMetrics(); } catch (e) { }
    if (!any && lens.renderer && !lens.renderer._destroyed) any = lens.renderer;
  }
  const primary = (window.__liquidGLRenderer__ && !window.__liquidGLRenderer__._destroyed)
    ? window.__liquidGLRenderer__ : any;
  if (!primary) return false;
  try { primary.render(true); return true; } catch (e) { return false; }
}

/* §1 页面切换: 整页从下方 16px 滑到位, 300ms easeOutCubic。
   只写容器的 transform —— 玻璃参数、模糊、材质一律不碰。 */
function lgPageIn(view) {
  if (!view || !view.nodeType) return 0;
  if (lgMotionOff()) { lgRestoreTransform(view); return 0; }
  lgAnimate(view, {
    duration: LG_A.page.dur, fromY: LG_A.page.dy, toY: 0,
    fromScale: 1, toScale: 1, easeXY: 'easeOutCubic', easeScale: 'linear',
  });
  return 1;
}

/* ⑦ 入场动画(§2 卡片 / §8 错峰): 只动外壳位置+缩放, 内容层淡入交给 CSS(.lg-enter)。
   · 只挑**首屏可见**的卡片, 不可见的一张都不动(性能要求 4)
   · 最多前 8 张参与错峰, 间隔 20ms、封顶 100ms; 第 9 张往后保持原样直接显示
   · 材质层全程不动: 卡片自己的 backdrop-filter / 底色 / 颗粒一个字节都不改 */
function lgEnterCards(root) {
  if (!root || !root.querySelectorAll) return 0;
  if (lgMotionOff()) return 0;                   // 关动效 / prefers-reduced-motion
  const cfg = LG_A.card, st = LG_A.stagger;
  const list = [];
  for (const el of root.querySelectorAll(LG_ENTER_SEL)) {
    if (!el.isConnected || lgEntering.has(el) || lgAnims.has(el)) continue;
    if (el.closest('.hidden') || el.closest(LG_ENTER_SKIP)) continue;
    const r = el.getBoundingClientRect();
    if (!(r.width > 1) || !(r.height > 1)) continue;
    if (lgOutOfScrollClip(el, r)) continue;      // 滚在视口外/零尺寸: 不动它
    list.push(el);
    if (list.length >= st.count) break;
  }
  let i = 0;
  for (const el of list) {
    const delay = Math.min(st.max, i * st.step);
    i++;
    lgEntering.add(el);
    el.classList.add('lg-enter');
    el.style.setProperty('--lg-delay', delay + 'ms');   // 内容层跟着自己的档期淡入
    lgAnimate(el, {
      delay,
      duration: cfg.dur,
      fromY: cfg.dy, toY: 0,
      fromScale: cfg.scale, toScale: 1,
      easeXY: 'easeOutCubic',        // 位移不弹, 稳稳落到位置
      easeScale: 'cardSpring',       // 只有缩放轻微回弹, 峰值封在 1.006
      maxScale: cfg.over,
      onDone() {
        lgEntering.delete(el);
        el.classList.remove('lg-enter');
        el.style.removeProperty('--lg-delay');
      },
    });
  }
  if (i) lgEnsureLoop();
  return i;
}

/* 面板滑动(§6 歌词侧栏 / §7 播放队列): 整块面板从右侧滑进/滑出, 玻璃跟着面板走。
   · 起点取"当前真实位置": 连点开关时接着走, 不回跳
   · 每条动画带一个代次号, 关闭动画只有在"期间没人重新打开"时才真正隐藏面板
   · 面板自己的磨砂是 CSS backdrop-filter, 随元素一起移动, 全程完整 */
function lgSlidePanel(panel, open, dur, onClosed) {
  if (!panel || !panel.nodeType) return 0;
  const gen = (panel._lgGen = (panel._lgGen || 0) + 1);
  const w = Math.max(1, Math.round(panel.offsetWidth || panel.getBoundingClientRect().width || 300));
  if (lgMotionOff()) {                            // 关动效: 直接给终态
    if (lgAnims.has(panel)) lgCancelAnim(panel);
    lgRestoreTransform(panel);
    if (!open && onClosed) onClosed();
    return 0;
  }
  const live = lgAnims.get(panel);
  lgAnimate(panel, {
    duration: dur,
    fromX: live && isFinite(live.curX) ? live.curX : (open ? w : 0),
    toX: open ? 0 : w,
    fromY: 0, toY: 0, fromScale: 1, toScale: 1,
    easeXY: 'easeOutCubic', easeScale: 'linear',
    onDone() {
      if (panel._lgGen !== gen) return;           // 期间被重新打开 → 这条关闭作废
      if (!open && onClosed) onClosed();
    },
  });
  return 1;
}

/* §9 弹窗开合: 打开时加 .open(缩放 .96→1, 260ms), 关闭时加 .closing(180ms),
   等 CSS 那 180ms 跑完再真正 hidden —— 期间要是又打开了, 老动画不会把它藏掉。 */
function lgModal(show) {
  const m = $('#modal');
  if (!m) return 0;
  const gen = (m._lgGen = (m._lgGen || 0) + 1);
  if (show) {
    m.classList.remove('hidden', 'closing');
    m.classList.add('open');
    void m.offsetWidth;                           // 让 modalIn 从这一帧就开始
    lgReveal(m);                                  // 弹窗里的玻璃盒同帧对齐几何
    return 1;
  }
  m.classList.remove('open');
  const box = m.querySelector('.modal-box');
  const fin = () => {
    if (m._lgGen !== gen) return;
    m.classList.add('hidden');
    m.classList.remove('closing');
  };
  if (lgMotionOff() || !box || !box.getAnimations) { fin(); return 0; }
  m.classList.add('closing');
  const exit = box.getAnimations().find(a => a.animationName === 'modalOut');
  if (exit) exit.finished.then(fin, fin); else fin();
  return 1;
}

/* 异步渲染出来的卡片(拉歌单/搜索/推荐回来才插 DOM)也走同一套: 插进去的当帧就挂镜片+画 */
let lgViewObs = null;
function lgObserveViews() {
  if (lgViewObs || typeof MutationObserver === 'undefined') return;
  lgViewObs = new MutationObserver(muts => {
    const roots = new Set();
    let removed = false;
    for (const m of muts) {
      if (m.removedNodes && m.removedNodes.length) removed = true;
      for (const n of m.addedNodes) {
        if (!n || n.nodeType !== 1) continue;
        if (n.matches && n.matches(LG_ENTER_SEL)) { if (n.parentElement) roots.add(n.parentElement); }
        else if (n.querySelector && n.querySelector(LG_ENTER_SEL)) roots.add(n);
      }
    }
    // 列表被整块重渲染时, 旧卡片已经不在文档里了 —— 立刻从动画表里摘掉,
    // 否则它们会一直占着 Map(虽然 lgTick 也会兜底清理)
    if (removed) lgDropDisconnected();
    if (!roots.size) return;
    for (const r of roots) { lgReveal(r); lgEnterCards(r); }
  });
  document.querySelectorAll('.view').forEach(v => lgViewObs.observe(v, { childList: true, subtree: true }));
}

/* 自测探针: 卡片真实 rect 与镜片几何的最大偏差 / 圆角 / 缩放 / 是否被裁 */
window.__lgSyncCheck = () => {
  const rows = [];
  let worst = 0, culled = 0;
  for (const [el, lens] of lgMap) {
    if (!el.isConnected) continue;
    const r = el.getBoundingClientRect();
    const p = lens.rectPx || {};
    const off = lgOutOfScrollClip(el, r);
    if (off) culled++;
    const d = off ? 0 : Math.max(
      Math.abs(r.left - (p.left || 0)), Math.abs(r.top - (p.top || 0)),
      Math.abs(r.width - (p.width || 0)), Math.abs(r.height - (p.height || 0)));
    if (d > worst) worst = d;
    rows.push({
      cls: String(el.className || '').slice(0, 28),
      w: Math.round(r.width), h: Math.round(r.height),
      lw: Math.round(p.width || 0), lh: Math.round(p.height || 0),
      r: +(lens.radiusCss || 0).toFixed(2), k: +lgScaleOf(el).toFixed(3),
      off, d: +d.toFixed(2),
    });
  }
  return { lenses: lgMap.size, worstDelta: +worst.toFixed(2), culled,
    anims: lgAnims.size, hook: lgHookedLoop, fallback: !!lgFallbackRaf,
    frames: lgFrames, rows };
};
/* 自测探针用: 报"库里那些镜片现在真实持有的参数"(不是我以为的) */
window.__lgDebug = () => {
  const lens = [...lgMap.values()].find(l => l && l.options);
  if (!lens) return null;
  const o = lens.options;
  const sel = LG_TARGETS;
  return [o.refraction, o.bevelDepth, o.frost, lgMap.size,
          document.querySelectorAll('.glass').length, document.querySelectorAll(sel).length, S.view, lgRes,
          lgCreated, lgOverlapCount(), lgFrostPx()];
};
/* 探针专用: 换分辨率重建, 用来量帧率 */
window.__lgRes = r => { lgResOverride = r || 0; lgEnsureRes(); lgSync(); };
/* 探针专用: 某块玻璃现在真实持有的模糊值 / 基准值 / 当前有几块因重叠被加糊 */
window.__lgFrost = sel => {
  const el = document.querySelector(sel);
  const lens = el && lgMap.get(el);
  if (!lens || !lens.options) return null;
  return [lens.options.frost, lgFrostPx(), lgOverlapCount(), lens.options.tint];
};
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

// 只调文字所在的材质。图片解码后读一张小缩略图，不改壁纸文件、视频或玻璃的生命周期。
const wallText = (() => {
  const body = document.body, choice = document.getElementById('wallTextMode');
  const areas = [
    ['main', '.main'], ['side', '.sidebar'], ['head', '.topbar'], ['bar', 'footer.player']
  ].map(([name, selector]) => [name, document.querySelector(selector)]);
  const pref = 'dd.wall-text-mode';
  let mode = 'auto', photo = null, peaks = null, timer, layoutKey = '';
  try { mode = localStorage.getItem(pref) || 'auto'; } catch (_) {}
  if (!['auto', 'strong', 'custom', 'off'].includes(mode)) mode = 'auto';

  function paint() {
    const enabled = mode === 'custom' || mode === 'strong' || (body.classList.contains('has-bg') && mode === 'auto');
    if (enabled) body.dataset.wallText = mode;
    else delete body.dataset.wallText;
    const dim = Math.min(.9, Math.max(0, Number(S.look.bg_dim) / 100 || 0));
    function applyTint(zone, index, shade) {
      const key = '--wt-' + zone;
      if (!enabled) { body.style.removeProperty(key); return; }
      // 按局部亮部限值计算衬色。视频、网页与尚未就绪的图片使用固定保护值。
      let strength = .78;
      if (mode === 'custom') strength = manual.tint / 100;
      else if (mode === 'strong') strength = .87;
      else if (peaks) {
        const light = peaks[index] * (1 - shade) + 10 * shade;
        strength = Math.max(.20, Math.min(.78, 1 - 55 / Math.max(1, light - 12)));
      }
      body.style.setProperty(key, strength.toFixed(3));
    }
    // liquidGL 的折射纹理可能直接来自原图。只有普通 CSS 表面可计入壁纸压暗值。
    areas.forEach(([zone], i) => applyTint(zone, i, zone === 'head' ? dim : 0));
    applyTint('flat', 0, dim);
  }

  function measure() {
    clearTimeout(timer);
    peaks = null;
    if (photo && photo.parentNode === bgPic && mode === 'auto') {
      try {
        const box = photo.getBoundingClientRect();
        const w = 144, h = 88, sx = w / innerWidth, sy = h / innerHeight;
        if (!box.width || !box.height || !isFinite(sx + sy)) return paint();
        const canvas = document.createElement('canvas');
        canvas.width = w; canvas.height = h;
        const ctx = canvas.getContext('2d', { willReadFrequently: true });
        // 完整显示两侧和透明像素的下方仍可能有背景光斑。
        ctx.fillStyle = '#9298af';
        ctx.fillRect(0, 0, w, h);
        const fit = getComputedStyle(photo).objectFit;
        const iw = photo.naturalWidth, ih = photo.naturalHeight;
        const scale = fit === 'none' ? box.width / photo.offsetWidth :
          Math[fit === 'contain' ? 'min' : 'max'](box.width / iw, box.height / ih);
        const dw = iw * scale, dh = ih * scale;
        ctx.drawImage(photo, (box.x + (box.width-dw)/2)*sx, (box.y + (box.height-dh)/2)*sy, dw*sx, dh*sy);
        const pixels = ctx.getImageData(0, 0, w, h).data;
        const margin = 36 + 2 * (Number(S.look.bg_blur) || 0);
        peaks = areas.map(([area, el]) => {
          if (!el) return 255;
          const r = el.getBoundingClientRect();
          const x0 = Math.max(0, Math.floor((r.left - margin)*sx));
          const x1 = area === 'main' ? w : Math.min(w, Math.ceil((r.right + margin)*sx));
          const y0 = Math.max(0, Math.floor((r.top - margin)*sy));
          const y1 = Math.min(h, Math.ceil((r.bottom + margin)*sy));
          let peak = 0;
          for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) {
            const k = (y*w + x)*4;
            const a = pixels[k], b = pixels[k+1], c = pixels[k+2];
            peak = Math.max(peak, .2126*a*a + .7152*b*b + .0722*c*c);
          }
          return Math.min(255, Math.sqrt(peak) * 1.08 + 12);
        });
      } catch (_) { peaks = null; }
    }
    paint();
  }

  function onLayout() {
    clearTimeout(timer);
    if (!photo || mode !== 'auto') return;
    timer = setTimeout(measure, 120);
  }
  window.addEventListener('resize', onLayout);
  // 手动调节只写本地偏好和 CSS 变量。面板独立于被调节的前景，始终可读。
  const panel = document.getElementById('wtPanel');
  const buttons = [...document.querySelectorAll('[data-wt-open]')];
  const inside = id => panel.querySelector('#' + id);
  const inputs = [...panel.querySelectorAll('[data-wt-val]')];
  const keyManual = 'dd.wall-text-manual.v1';
  const defaults = { ink: '#ffffff', tint: 80, detail: 95, shadow: 50, size: 1, bold: false };
  let prefOK = true, lastButton = null;
  function loadManual() {
    const result = { ...defaults };
    try {
      const saved = JSON.parse(localStorage.getItem(keyManual) || '{}');
      if (/^#[0-9a-f]{6}$/i.test(saved.ink)) result.ink = saved.ink.toLowerCase();
      if (typeof saved.bold === 'boolean') result.bold = saved.bold;
      for (const el of inputs) {
        const k = el.dataset.wtVal, n = saved[k];
        if (Number.isFinite(n)) result[k] = Math.min(+el.max, Math.max(+el.min, Math.round(n)));
      }
    } catch (_) {}
    return result;
  }
  let manual = loadManual();
  function syncManual() {
    const rgb = [1,3,5].map(i => parseInt(manual.ink.slice(i, i + 2), 16));
    const channels = rgb.map(n => n < 11 ? n / 3294.6 : ((n / 255 + .055) / 1.055) ** 2.4);
    const lum = channels[0]*.2126 + channels[1]*.7152 + channels[2]*.0722;
    const deepInk = lum < .18;
    const paper = deepInk ? [249, 250, 255] : [7, 10, 20];
    const mix = t => 'rgb(' + rgb.map((v,i) => Math.round(v*t + paper[i]*(1-t))).join(',') + ')';
    const shadow = manual.shadow / 100;
    const shade = deepInk ? '255,255,255' : '0,0,0';
    const stroke = 'rgba(' + shade + ',' + shadow * .8 + ')';
    const vars = {
      'ink': manual.ink, 'muted': mix(manual.detail / 100), 'dim': mix(.5 + manual.detail / 200),
      'paper': paper.join(','), 'extra': manual.size + 'px', 'weight': manual.bold ? 650 : 400,
      'shadow': shadow > 0 ? '0 1px 3px rgba(' + shade + ',' + shadow + '), 0 0 1px ' + stroke +
        ', 0 0 ' + (shadow*5).toFixed(1) + 'px ' + stroke : 'none'
    };
    for (const [k,v] of Object.entries(vars)) {
      if (mode === 'custom') body.style.setProperty('--wm-' + k, v);
      else body.style.removeProperty('--wm-' + k);
    }
    if (mode === 'custom') {
      body.dataset.wtInk = deepInk ? 'dark' : 'light';
      body.classList.toggle('wt-bold', manual.bold);
    } else {
      delete body.dataset.wtInk;
      body.classList.remove('wt-bold');
    }
    if (choice) choice.value = mode;
    for (const b of panel.querySelectorAll('[data-wt-mode]')) b.setAttribute('aria-pressed', String(b.dataset.wtMode === mode));
    for (const b of panel.querySelectorAll('[data-ink]')) b.setAttribute('aria-pressed', String(b.dataset.ink === manual.ink));
    const custom = !panel.querySelector('[data-ink][aria-pressed="true"]');
    if (inside('wtColor').value !== manual.ink) inside('wtColor').value = manual.ink;
    inside('wtColor').parentElement.classList.toggle('is-picked', custom);
    inside('wtColor').parentElement.style.setProperty('--dot', manual.ink);
    inside('wtBold').setAttribute('aria-pressed', String(manual.bold));
    inside('wtPair').textContent = mode !== 'custom' ? '调节后进入自定义' : deepInk ? '深色字 · 浅色底' : '浅色字 · 深色底';
    inside('wtHint').textContent = prefOK ? '实时预览，自动保存' : '偏好无法保存，仅本次有效';
    for (const el of inputs) {
      const k = el.dataset.wtVal, n = manual[k];
      if (+el.value !== n) el.value = n;
      el.nextElementSibling.textContent = k === 'size' ? ('+' + n + ' px') : (n + '%');
      el.setAttribute('aria-valuetext', k === 'size' ? '放大 ' + n + ' 像素' : n + '%');
      el.style.setProperty('--fill', ((n - el.min) / (el.max - el.min) * 100) + '%');
    }
  }
  let navFrame, lastLayout = '';
  function setMode(next) {
    const old = mode;
    mode = next;
    try {
      localStorage.setItem(keyManual, JSON.stringify(manual));
      localStorage.setItem(pref, mode);
      prefOK = true;
    } catch (_) { prefOK = false; }
    syncManual();
    if (next === 'auto' && old !== next) measure();
    else paint();
    const layout = mode === 'custom' ? manual.size + '/' + manual.bold : 'normal';
    if (layout !== lastLayout) {
      lastLayout = layout;
      cancelAnimationFrame(navFrame);
      navFrame = requestAnimationFrame(() => lgNavPill(true));
    }
  }
  function closePanel(restoreFocus = true) {
    panel.classList.add('hidden');
    buttons.forEach(b => b.setAttribute('aria-expanded', 'false'));
    if (restoreFocus && lastButton) lastButton.focus({preventScroll: true});
  }
  function openPanel(b) {
    if (!panel.classList.contains('hidden') && b === lastButton) return closePanel();
    lastButton = b;
    panel.classList.remove('hidden');
    buttons.forEach(el => el.setAttribute('aria-expanded', 'true'));
    panel.querySelector('[data-wt-mode][aria-pressed="true"]').focus({preventScroll:true});
  }
  for (const b of buttons) {
    b.addEventListener('click', () => openPanel(b));
    b.addEventListener('keydown', e => { if (e.key === ' ') e.stopPropagation(); });
  }
  inside('wtMove').onclick = () => {
    const left = panel.classList.toggle('wt-left');
    const btn = inside('wtMove');
    btn.title = left ? '移到右侧' : '移到左侧';
    btn.setAttribute('aria-label', btn.title);
  };
  inside('wtClose').onclick = inside('wtDone').onclick = () => closePanel();
  document.addEventListener('pointerdown', e => {
    if (!panel.classList.contains('hidden') && !panel.contains(e.target) && !e.target.closest('[data-wt-open]')) closePanel(false);
  }, true);
  document.addEventListener('keydown', e => {
    if (panel.classList.contains('hidden') || e.isComposing) return;
    if (e.key === 'Escape') {
      e.preventDefault(); e.stopPropagation(); closePanel();
    } else if (panel.contains(e.target) && !e.key.startsWith('Media')) {
      // 调音量、空格播放等全局快捷键不能截走滑块和按钮的按键。
      if (e.key === 'Tab') {
        const list = [...panel.querySelectorAll('button, input')];
        if (e.shiftKey && e.target === list[0]) { e.preventDefault(); list.at(-1).focus(); }
        else if (!e.shiftKey && e.target === list.at(-1)) { e.preventDefault(); list[0].focus(); }
      }
      e.stopPropagation();
    }
  }, true);
  panel.querySelectorAll('[data-wt-mode]').forEach(b => b.onclick = () => setMode(b.dataset.wtMode));
  panel.querySelectorAll('[data-ink]').forEach(b => b.onclick = () => { manual.ink = b.dataset.ink; setMode('custom'); });
  inside('wtColor').oninput = e => { manual.ink = e.target.value; setMode('custom'); };
  inside('wtBold').onclick = () => { manual.bold = !manual.bold; setMode('custom'); };
  inside('wtClear').onclick = () => {
    manual = { ink:'#ffffff', tint:93, detail:100, size:2, shadow:75, bold:true };
    setMode('custom');
  };
  inside('wtReset').onclick = () => { manual = {...defaults}; setMode('auto'); };
  for (const el of inputs) el.oninput = () => {
    manual[el.dataset.wtVal] = el.valueAsNumber;
    setMode('custom');
  };
  if (choice) choice.addEventListener('change', () => {
    setMode(choice.value);
    if (mode === 'custom') openPanel(document.getElementById('wtSettings'));
  });
  syncManual();

  return {
    apply(changed, fit, blur) {
      const next = fit + '/' + blur;
      if (changed) {
        clearTimeout(timer);
        photo = null; peaks = null;
      } else if (next !== layoutKey) {
        if (fit !== layoutKey.split('/')[0]) measure();
        else onLayout();
      }
      layoutKey = next;
      paint();
    },
    decoded(image, key) {
      // GIF、动图 WebP、网页、预览图和视频不用单帧估计后续亮度。
      if (image.parentNode !== bgPic || !/\.(?:jpe?g|jfif|bmp|png)$/i.test(key)) return;
      photo = image;
      measure();
    }
  };
})();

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

function applyLook(patch, save = true) {
  if (!S.look) S.look = {};
  Object.assign(S.look, patch || {});
  const l = S.look, st = document.documentElement.style;
  for (const [k, v] of Object.entries(accentVars(l.accent))) st.setProperty(k, v);
  const g = Math.max(0, Math.min(100, +l.glass || 0)) / 100;
  st.setProperty('--glass-alpha', (0.03 + g * 0.11).toFixed(3));
  // 模糊度: 就是高斯模糊, 越糊 → 虚化越重(颗粒感已经取消, 不再叠砂面噪点了)
  // 走 gamma 曲线: 低档变化细腻(0→30 只有 1→7px), 高档照样狠(100 → 33px)
  const fr = Math.max(0, Math.min(100, l.frost == null ? 60 : +l.frost)) / 100;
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
  lgLive();                                    // 玻璃强度/模糊度直接写给镜片(下一帧生效, 不重建)
  document.body.classList.toggle('no-wave', !l.wave);
  document.body.classList.toggle('no-motion', !l.motion);
  document.body.classList.toggle('no-viz', !l.viz_on);
  l.low_perf = normalizeLowPerf(l.low_perf);
  if ($('#setLowPerf')) $('#setLowPerf').value = l.low_perf;
  syncLowPerf();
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
  const retryVideo = wallpaperVideo?.error && ('bg_image' in patch || 'we_pick' in patch || 'bg_kind' in patch);
  applyBackground(retryVideo);
  if (startupLayersReady && patch && ('bg_fit' in patch || 'bg_dim' in patch || 'bg_blur' in patch)) lgRecaptureSoon();
  try { localStorage.setItem('musicdl-look', JSON.stringify(l)); } catch (e) { }
  if (save) {
    lookRevision++;
    clearTimeout(lookTimer);
    // 快速换壁纸又返回设置页时，旧配置不能覆盖仍在保存的选择。
    lookTimer = setTimeout(() => {
      const revision = lookRevision;
      const appearance = { ...S.look };
      lookWrite = lookWrite.then(async () => {
        if (revision !== lookRevision) return;
        await post('/api/config', { appearance });
        savedLookRevision = revision;
      }).catch(() => toast('外观设置未能保存'));
    }, 450);
  }
}
function applyAppearance(a) {
  S.look = Object.assign({}, LOOK_DEFAULT, S.look || {}, a || {});
  applyLook({}, false);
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
let backgroundReady = Promise.resolve();
let backgroundSignature = '';
let wallpaperVideo = null;
let wallpaperFrame = null;
/* [本地补丁] 只有确认最上层壁纸铺满且完全不透明，才把其后的光斑/颗粒/背景频谱
   标成不可见并停掉它们的绘制。带透明通道的 PNG 继续保留原来的叠色，不凭扩展名猜。 */
let opaqueBackdrop = false, bgOpaque = false, bgOpaqueSig = '';
function setOpaqueBackdrop(on) {
  on = !!on;
  if (opaqueBackdrop === on) return;
  opaqueBackdrop = on;
  document.body.classList.toggle('opaque-bg', on);
}
function inspectOpaqueStill(im, signature) {
  if (backgroundSignature !== signature || !im.isConnected) return;
  let c = null;
  try {
    const w = im.naturalWidth, h = im.naturalHeight;
    if (!w || !h) return;
    c = document.createElement('canvas');
    c.width = w; c.height = h;
    const x = c.getContext('2d', { willReadFrequently: true });
    if (!x) return;
    x.drawImage(im, 0, 0);
    const px = x.getImageData(0, 0, w, h).data;
    for (let i = 3; i < px.length; i += 4) if (px[i] !== 255) return;
    bgOpaque = true; bgOpaqueSig = signature;
    if (backgroundSignature === signature && bgPic.classList.contains('fit-cover')) setOpaqueBackdrop(true);
  } catch (e) {
    // 画布不可读/内存不足时退回原样，不把未验证的图片当作不透明。
  } finally {
    if (c) { c.width = 0; c.height = 0; }
  }
}

function resumeWallpaper() {
  const video = wallpaperVideo;
  if (LOW_PERF.active || !video || !video.paused || video.error || document.hidden) return;
  video.play().catch(err => {
    if (video !== wallpaperVideo || err.name === 'AbortError') return;
    // 有些桌面 WebView 要等第一次点击或按键才允许自动播放。
    if (err.name !== 'NotAllowedError' && !video.error) {
      console.warn('视频壁纸播放失败', err);
    }
  });
}
document.addEventListener('visibilitychange', resumeWallpaper);
window.addEventListener('pageshow', resumeWallpaper);
window.addEventListener('focus', resumeWallpaper);
window.addEventListener('pointerdown', resumeWallpaper, true);
window.addEventListener('keydown', resumeWallpaper, true);

function stopWallpaper() {
  const video = wallpaperVideo;
  const frame = wallpaperFrame;
  wallpaperVideo = null;
  wallpaperFrame = null;
  if (video) {
    video.pause();
    video.removeAttribute('src');
    video.load();
  }
  if (frame) frame.remove();
}
/* 动态壁纸也属于动画：低档暂停视频解码；网页壁纸卸载到 about:blank，不能只藏起来让
   iframe 里的 rAF / 视频 / CSS 动画继续空转。静态封面留在底下；正常档再从原地址恢复。 */
function pauseLowPerfWallpaper() {
  const video = wallpaperVideo;
  if (video && !video.paused) video.pause();
  const fr = wallpaperFrame;
  if (fr && fr.isConnected && fr.dataset.ddSrc) {
    fr.style.visibility = 'hidden';
    fr.src = 'about:blank';
  }
}
function resumeLowPerfWallpaper() {
  if (LOW_PERF.active) return;
  resumeWallpaper();
  const fr = wallpaperFrame, want = fr && fr.dataset.ddSrc;
  if (!fr || !fr.isConnected || !want) return;
  fr.style.visibility = 'hidden';
  fr.addEventListener('load', () => {
    if (fr !== wallpaperFrame || !fr.isConnected || LOW_PERF.active) return;
    fr.style.visibility = '';
    if (startupLayersReady) lgRecaptureSoon(0);
  }, { once: true });
  fr.src = want;
}

// 某些解码器在循环时会反复跳回第 0 秒。只有检测到这种情况才改用重新加载循环。
function watchWallpaperLoop(video) {
  let lastRewind = -Infinity;
  const restart = () => {
    if (video !== wallpaperVideo || video.error) return;
    video.load();
    resumeWallpaper();
  };
  video.addEventListener('seeking', () => {
    if (!video.loop || video.currentTime > .05 || video.duration < .5) return;
    const now = performance.now();
    if (now - lastRewind < 250) {
      video.loop = false;
      restart();
    }
    lastRewind = now;
  });
  video.addEventListener('ended', restart);
}

function waitForMedia(el, event) {
  return new Promise(resolve => {
    el.addEventListener(event, () => resolve(true), { once: true });
    el.addEventListener('error', () => resolve(false), { once: true });
  });
}
function applyBackground(retryVideo = false) {
  const l = S.look;
  const dim = Math.max(0, Math.min(90, +l.bg_dim || 0));
  const blur = Math.max(0, Math.min(40, +l.bg_blur || 0));
  document.documentElement.style.setProperty('--bg-dim', (dim / 100).toFixed(2));
  document.documentElement.style.setProperty('--bg-blur', blur + 'px');
  document.body.classList.toggle('bg-blur', blur > 0);
  const fit = ['cover', 'contain', 'tile'].includes(l.bg_fit) ? l.bg_fit : 'cover';
  for (const mode of ['cover', 'contain', 'tile']) bgPic.classList.toggle('fit-' + mode, mode === fit);
  let src = '', video = false, key = '', webDir = '', live = true, how = '', stillSrc = '';
  if (l.bg_kind === 'image' && l.bg_image) {
    key = l.bg_image;
    video = isVideoExt(key);
    src = mediaUrl(key);
    how = '自己的文件';
  } else if (l.bg_kind === 'wallpaper') {
    const w = pickWallpaper();
    if (!weCache && lastBackground && lastBackground.kind !== 'image' &&
        lastBackground.mode === l.we_mode && (l.we_mode !== 'pick' || lastBackground.key === l.we_pick)) {
      ({ key, src, video, webDir, live, how, stillSrc } = lastBackground);
    } else if (w) {
      key = w.path;
      how = w.how || '';
      live = w.live !== false;
      video = w.kind === 'video' || (w.kind !== 'web' && isVideoExt(key));
      if (w.kind === 'web') webDir = w.dir || '';
      else src = mediaUrl(key);
      if (w.still) stillSrc = mediaUrl(w.still);
    }
  }
  document.body.classList.toggle('has-bg', !!key);
  // 网页壁纸：立刻停掉 GPU 镜片，让原生背景模糊直接采样正在运行的 iframe。
  // 退出网页壁纸时不在这里恢复：等下面新背景解码/出帧后再重建，免得镜片先露出旧快照。
  if (webDir) lgSetWebWallpaper(true);
  const signature = JSON.stringify([key, src, video, webDir, stillSrc]);
  setOpaqueBackdrop(!!key && !video && !webDir && fit === 'cover' && bgOpaque && bgOpaqueSig === signature);
  bgPic.classList.toggle('drift', !!key && !live && !video && !webDir);
  wallText.apply(signature !== backgroundSignature || !!retryVideo, fit, blur);
  if (signature === backgroundSignature && !retryVideo) {
    resumeWallpaper();
    if (!webDir && lgWebCssOnly) {
      backgroundReady.then(() => { if (backgroundSignature === signature) lgSetWebWallpaper(false); });
    }
    return;
  }
  backgroundSignature = signature;
  if (bgOpaqueSig !== signature) { bgOpaque = false; bgOpaqueSig = ''; }
  stopWallpaper();
  bgPic.replaceChildren();
  backgroundReady = Promise.resolve();
  if (!key && startupLayersReady) lgRecaptureSoon();
  try {
    if (key) {
      localStorage.setItem('dd-bg-last', JSON.stringify({
        key, src, video, webDir, live, how, stillSrc, kind: l.bg_kind, mode: l.we_mode,
      }));
    } else if (l.bg_kind !== 'wallpaper' || weCache) {
      localStorage.removeItem('dd-bg-last');
    }
  } catch (e) { }
  if (!key) return;
  let previewReady = Promise.resolve(false);
  let preview = null;
  if (stillSrc && (webDir || video)) {
    preview = document.createElement('img');
    preview.className = 'bg-still';
    preview.alt = '';
    preview.src = stillSrc;
    previewReady = preview.decode().then(() => true, () => false);
    bgPic.appendChild(preview);
  }
  if (webDir) {
    const fr = document.createElement('iframe');
    fr.style.visibility = 'hidden';
    fr.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-pointer-lock');
    fr.allow = 'autoplay; fullscreen';
    const frameReady = waitForMedia(fr, 'load').then(loaded => {
      if (loaded && fr.isConnected && !LOW_PERF.active) {
        fr.style.visibility = '';
        if (startupLayersReady) lgRecaptureSoon(0);
      }
      return loaded;
    });
    wallpaperFrame = fr;
    fr.dataset.ddSrc = wewebUrl(webDir);
    fr.src = LOW_PERF.active ? 'about:blank' : fr.dataset.ddSrc;
    bgPic.appendChild(fr);
    backgroundReady = Promise.race([
      previewReady.then(loaded => loaded || frameReady),
      frameReady.then(loaded => loaded || previewReady),
    ]);
  } else if (video) {
    const v = document.createElement('video');
    wallpaperVideo = v;
    v.defaultMuted = true;
    v.muted = true;
    v.loop = true;
    v.autoplay = true;
    v.playsInline = true;
    v.preload = 'auto';
    watchWallpaperLoop(v);
    const frameReady = waitForMedia(v, 'loadeddata');
    frameReady.then(loaded => {
      if (!loaded || v !== wallpaperVideo) return;
      // 解码后只保留视频。完整显示时留出的两侧也不能露出旧预览图。
      preview?.remove();
      v.removeAttribute('poster');
      if (startupLayersReady) lgRecaptureSoon(0);
    });
    v.addEventListener('playing', () => {
      if (v === wallpaperVideo && startupLayersReady) window.liquidGL?.rescanVideos?.();
    });
    v.addEventListener('error', () => {
      if (v !== wallpaperVideo) return;
      if (preview) bgPic.replaceChildren(preview);
      else v.remove();
      if (startupLayersReady) lgRecaptureSoon(0);
      toast('视频壁纸无法播放，请检查文件路径或换用 H.264 编码的 MP4 视频');
    }, { once: true });
    if (stillSrc) v.poster = stillSrc;
    v.src = src;
    bgPic.appendChild(v);
    resumeWallpaper();
    backgroundReady = Promise.race([
      previewReady.then(loaded => loaded || frameReady),
      frameReady.then(loaded => loaded || previewReady),
    ]);
  } else {
    const im = document.createElement('img');
    im.alt = '';
    im.src = src;
    bgPic.appendChild(im);
    backgroundReady = im.decode().then(() => {
      if (live && backgroundSignature === signature) wallText.decoded(im, key);
      if (backgroundSignature === signature) inspectOpaqueStill(im, signature);
    }).catch(() => {
      if (im.isConnected) toast('背景读不出来：' + key);
    });
  }
  backgroundReady.then(() => {
    if (backgroundSignature !== signature) return;
    if (webDir) { lgSetWebWallpaper(true); return; }
    if (lgWebCssOnly) lgSetWebWallpaper(false);
    if (startupLayersReady) lgRecaptureSoon(0);
  });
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
  // 交给 applyBackground 比较实际素材地址。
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
  const items = list.querySelectorAll('.we-item');
  items.forEach(el => el.onclick = () => {
    applyLook({ bg_kind: 'wallpaper', we_mode: 'pick', we_pick: el.dataset.p });
    items.forEach(item => item.classList.toggle('on', item === el));
  });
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

/* ---------------- 推荐页：滚动期间冻结悬停动画 ----------------
   指针停在推荐卡片上滚动时，卡片会逐张从指针下经过。若此时让 :hover 生效，
   每换一张就同时启动外壳上浮/放大、emoji 旋转和伪元素泛光；卡片离开指针时
   又开始反向回弹，于是卡片跟着滚动的同时还要追一段正在过渡的 CSS 状态，出现
   “卡顿/延迟”的拖尾观感。液体玻璃的逐帧几何由 lgTick/liquidGL 负责，不在
   这里动它；这里只维护一个视图级状态，CSS 在状态期间冻结装饰性的悬停动画。
   滚轮先于滚动发生，所以 wheel 阶段就加类，避免第一张卡片先卡一下；边界上
   根本没有位移的滚轮不触发。滚动停止（含惯性）后再留 140ms 静止期才解冻，
   解冻后指针下的卡片可以完整、正常地展示悬停效果，点击功能全程不受影响。 */
const RECO_SCROLL_REST_MS = 140;
let recoScrollTimer = 0;
function recoViewForEvent(e) {
  const t = e && e.target;
  const el = t && t.nodeType === 1 ? t : t && t.parentElement;
  const view = el && el.closest ? el.closest('#view-reco') : null;
  return view || null;
}
function holdRecoScrollMotion(view) {
  if (!view) return;
  view.classList.add('is-scrolling');
  clearTimeout(recoScrollTimer);
  recoScrollTimer = setTimeout(() => {
    recoScrollTimer = 0;
    view.classList.remove('is-scrolling');
  }, RECO_SCROLL_REST_MS);
}
document.addEventListener('wheel', e => {
  if (e.ctrlKey || e.defaultPrevented || !e.deltaY) return;
  const view = recoViewForEvent(e);
  if (!view) return;
  const max = view.scrollHeight - view.clientHeight;
  // 已经在顶/底又继续往外滚：没有位移，不应关掉原本正常的悬停反馈。
  if (max <= 1 || (e.deltaY < 0 && view.scrollTop <= .5) || (e.deltaY > 0 && view.scrollTop >= max - .5)) return;
  holdRecoScrollMotion(view);
}, { capture: true, passive: true });
document.addEventListener('scroll', e => {
  // scroll 不冒泡，但会在捕获阶段经过 document；拖动滚动条/键盘/程序滚动也走这里。
  if (e.target && e.target.id === 'view-reco') holdRecoScrollMotion(e.target);
}, { capture: true, passive: true });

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
  if (!list.classList.contains('hidden')) {
    weSetFold(false);            // 点「换一张」时如果列表是收起的, 先展开(见下面的收缩按钮)
    list.scrollIntoView({ block: 'nearest', behavior: LOW_PERF.active ? 'auto' : 'smooth' });
  }
};
$('#weTheme').onclick = () => {
  const cur = weCache && (pickWallpaper() || weCache.current);
  const h = cur ? rgbHue(cur.theme) : null;
  if (h == null) { toast('这张壁纸没写主题色，随便挑一个吧'); return; }
  applyLook({ accent: h });
  toast(`主题色跟着壁纸走：色相 ${h}°`);
};

/* [本地补丁] 壁纸选择界面: 收缩 / 展开按钮(带伸缩动画)
   动画本体在 style.css 的 .we-fold(grid-template-rows 0fr<->1fr), 这里只切状态类 + 记住选择;
   记住的选择存 localStorage(换个页面回来还是你上次的样子), 跟 config.json 无关。 */
function weSetFold(collapsed, save) {
  const fold = $('#weFold'), btn = $('#weFoldBtn');
  if (!fold || !btn) return;
  fold.classList.toggle('collapsed', !!collapsed);
  btn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
  btn.title = collapsed ? '展开壁纸列表' : '收起壁纸列表';
  const lbl = btn.querySelector('.fold-lbl');
  if (lbl) lbl.textContent = collapsed ? '展开列表' : '收起列表';
  if (save) { try { localStorage.setItem('dd.we.folded', collapsed ? '1' : '0'); } catch (err) { } }
}
$('#weFoldBtn').onclick = () => {
  const fold = $('#weFold');
  if (!fold) return;
  const collapsed = fold.classList.contains('collapsed');   // 当前是收起状态?
  weSetFold(!collapsed, true);                              // 翻过来, 并记住
  if (collapsed) {                                          // 刚展开: 滚到看得见
    const list = $('#weList');
    if (list && !list.classList.contains('hidden')) list.scrollIntoView({ block: 'nearest', behavior: LOW_PERF.active ? 'auto' : 'smooth' });
  }
};
(function () {
  let folded = false;
  try { folded = localStorage.getItem('dd.we.folded') === '1'; } catch (err) { }
  weSetFold(folded, false);
})();

/* ---------------- 窗口（无边框）---------------- */
async function winAct(action) {
  try { return await post('/api/window', { action }); }
  catch (err) { return { ok: false, error: err.message }; }
}
$('#winMin').onclick = () => winAct('minimize');
$('#winMax').onclick = async () => { const r = await winAct('toggle-max'); if (r && r.ok === false) toast(r.error); };
$('#winClose').onclick = async () => {
  const r = await winAct('close');
  if (!r || !r.ok) { toast((r && r.error) || '关闭窗口失败'); return; }
  if (r.hidden) toast(audio.paused ? '窗口已隐藏，后台继续运行' : '窗口已隐藏，音乐继续在后台播放');
};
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

let lastBackground = null;
async function prepareAppearance() {
  try {
    const cached = JSON.parse(localStorage.getItem('musicdl-look') || '{}');
    S.look = { ...LOOK_DEFAULT, ...cached };
    const saved = JSON.parse(localStorage.getItem('dd-bg-last') || 'null');
    if (saved && saved.key && (saved.src || saved.webDir)) {
      // Older builds did not record the wallpaper mode in the background cache.
      lastBackground = { kind: cached?.bg_kind, mode: cached?.we_mode, ...saved };
    }
  } catch (e) { }
  applyLook({}, false);
  await loadConfig();
  startLowPerfWatch();
  if (S.look.bg_kind === 'wallpaper') await loadWe();
  await backgroundReady;
}

init().catch(err => console.error('启动失败', err));
loadChangelog();
setTimeout(async () => {
  if (S.cfg && S.cfg.update_check === false) return;
  const r = await checkUpdate(false);
  if (r && r.has_update) {
    toast(`有新版本 v${r.latest}，到「关于」页看更新说明`);
    setStatus(`有新版本 v${r.latest}`, 'warn');
  }
}, 4000);
