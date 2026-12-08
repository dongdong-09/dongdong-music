# -*- coding: utf-8 -*-
'''
MusicDL 桌面版图形界面 (Tkinter)
基于 CharlesPikachu/musicdl (pip 包 musicdl) 封装:
    https://github.com/CharlesPikachu/musicdl
功能: 多音源搜索 -> 勾选 -> 批量下载 / 歌单链接直接下载 / 无损筛选 / 日志
'''
from __future__ import annotations

import io
import os
import re
import sys
import json
import queue
import shutil
import traceback
import subprocess
import threading
import webbrowser

# ----------------------------------------------------------------------------
# 路径 / 配置
# ----------------------------------------------------------------------------
APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, 'config.json')
ICON_PATH = os.path.join(APP_DIR, 'icon.ico')
DEFAULT_DOWNLOAD_DIR = os.path.join(APP_DIR, '下载')
SEARCH_CACHE_DIR = os.path.join(APP_DIR, 'cache', 'search')

LOSSLESS_EXTS = {'flac', 'wav', 'alac', 'ape', 'wv', 'tta', 'dsf', 'dff'}
VALID_AUDIO_EXTS = {'mp3', 'flac', 'wav', 'm4a', 'aac', 'ogg', 'oga', 'opus', 'wma', 'ape', 'alac', 'wv', 'tta', 'dsf', 'dff', 'mp4', 'webm'}

COMMON_SOURCES = [
    'NeteaseMusicClient', 'QQMusicClient', 'KugouMusicClient', 'KuwoMusicClient',
    'MiguMusicClient', 'QianqianMusicClient', 'BilibiliMusicClient', 'SodaMusicClient',
    'MyFreeMP3MusicClient', 'GequbaoMusicClient', 'YinyuedaoMusicClient', 'BuguyyMusicClient',
]
AGGREGATE_SOURCES = [
    'GDStudioMusicClient', 'JBSouMusicClient', 'TuneHubMusicClient', 'XiaoBaiMusicClient',
    'MyFreeMP3MusicClient', 'MP3JuiceMusicClient', 'MituMusicClient', 'FiveSongMusicClient',
]
RADIO_SOURCES = ['XimalayaMusicClient', 'LizhiMusicClient', 'QingtingMusicClient', 'LRTSMusicClient', 'ITunesMusicClient']
GLOBAL_SOURCES = ['AppleMusicClient', 'SpotifyMusicClient', 'YouTubeMusicClient', 'SoundCloudMusicClient', 'DeezerMusicClient', 'QobuzMusicClient', 'TIDALMusicClient']
SOURCES_ORDER = COMMON_SOURCES + AGGREGATE_SOURCES + RADIO_SOURCES + GLOBAL_SOURCES

ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]')
BAR_JUNK_RE = re.compile(r'^[\s\-━─█▉▊▋▌▍▎▏|/=>\.·•0123456789%:（）()\[\]]*$')


def load_config() -> dict:
    cfg = {
        'save_dir': DEFAULT_DOWNLOAD_DIR,
        'music_sources': ['NeteaseMusicClient', 'QQMusicClient', 'KugouMusicClient', 'KuwoMusicClient', 'MiguMusicClient'],
        'search_size_per_source': 5,
        'source_subfolder': False,
        'clients_cfg': {},
        'requests_overrides': {},
        'clients_threadings': {},
    }
    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as fp:
            user_cfg = json.load(fp)
        if isinstance(user_cfg, dict):
            for k, v in user_cfg.items():
                if k == 'clients_cfg' and isinstance(v, dict):
                    cfg[k].update(v)
                elif k == 'requests_overrides' and isinstance(v, dict):
                    cfg[k].update(v)
                elif k == 'clients_threadings' and isinstance(v, dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
    except FileNotFoundError:
        save_config(cfg)
    except Exception:
        pass
    if not cfg.get('save_dir'):
        cfg['save_dir'] = DEFAULT_DOWNLOAD_DIR
    return cfg


def save_config(cfg: dict) -> None:
    try:
        with open(CONFIG_PATH, 'w', encoding='utf-8') as fp:
            json.dump(cfg, fp, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ----------------------------------------------------------------------------
# 标准输出重定向: musicdl 会用 rich 往终端刷进度条, pythonw 下没有终端
# ----------------------------------------------------------------------------
class StreamSink:
    '''把 musicdl/rich 的输出转成干净的日志行; 同时保证 sys.stdout 不为 None'''
    encoding = 'utf-8'
    errors = 'replace'

    def __init__(self, on_line=None):
        self._buf = ''
        self.on_line = on_line

    def write(self, text):
        try:
            self._buf += text if isinstance(text, str) else str(text)
            while True:
                positions = [i for i in (self._buf.find('\n'), self._buf.find('\r')) if i >= 0]
                if not positions:
                    if len(self._buf) > 8192:
                        self._buf = self._buf[-2048:]
                    break
                idx = min(positions)
                line, self._buf = self._buf[:idx], self._buf[idx + 1:]
                self._emit(line)
        except Exception:
            pass
        return len(text) if isinstance(text, str) else 0

    def _emit(self, line):
        if self.on_line is None:
            return
        try:
            clean = ANSI_RE.sub('', line).strip()
            if not clean or BAR_JUNK_RE.match(clean):
                return
            self.on_line(clean)
        except Exception:
            pass

    def flush(self):
        pass

    def isatty(self):
        return False

    def fileno(self):
        raise OSError('StreamSink has no fileno')

    def writable(self):
        return True

    def readable(self):
        return False

    def seekable(self):
        return False

    def close(self):
        pass


STD_SINK = StreamSink()
if sys.stdout is None:
    sys.stdout = STD_SINK
if sys.stderr is None:
    sys.stderr = STD_SINK

# ----------------------------------------------------------------------------
# 依赖检查 (在 import musicdl 之前给出人类可读的提示)
# ----------------------------------------------------------------------------
IMPORT_ERROR = ''
try:
    from musicdl import musicdl as musicdl_mod
    from musicdl.modules import MusicClientBuilder
    try:
        from musicdl import __version__ as MUSICDL_VERSION
    except Exception:
        MUSICDL_VERSION = 'unknown'
except Exception as err:  # pragma: no cover
    musicdl_mod = None
    MusicClientBuilder = None
    MUSICDL_VERSION = 'missing'
    IMPORT_ERROR = ''.join(traceback.format_exception_only(type(err), err)).strip()

ALL_SOURCES = []
if MusicClientBuilder is not None:
    try:
        ALL_SOURCES = list(MusicClientBuilder.REGISTERED_MODULES.keys())
    except Exception:
        ALL_SOURCES = []


def ordered_sources() -> list:
    ordered = [s for s in SOURCES_ORDER if s in ALL_SOURCES]
    ordered += [s for s in ALL_SOURCES if s not in ordered]
    return ordered


def source_label(name: str) -> str:
    cn = {
        'NeteaseMusicClient': '网易云音乐', 'QQMusicClient': 'QQ音乐', 'KugouMusicClient': '酷狗音乐',
        'KuwoMusicClient': '酷我音乐', 'MiguMusicClient': '咪咕音乐', 'QianqianMusicClient': '千千音乐',
        'BilibiliMusicClient': 'B站音频', 'SodaMusicClient': '汽水音乐', 'MyFreeMP3MusicClient': 'MyFreeMP3',
        'GequbaoMusicClient': '歌曲宝', 'YinyuedaoMusicClient': '音乐岛', 'BuguyyMusicClient': '布谷音乐',
        'GDStudioMusicClient': 'GD音乐台', 'JBSouMusicClient': '煎饼搜', 'TuneHubMusicClient': 'TuneHub',
        'XiaoBaiMusicClient': '小白音乐', 'MP3JuiceMusicClient': 'MP3Juice', 'MituMusicClient': '米兔音乐',
        'XimalayaMusicClient': '喜马拉雅', 'LizhiMusicClient': '荔枝FM', 'QingtingMusicClient': '蜻蜓FM',
        'LRTSMusicClient': '懒人听书', 'ITunesMusicClient': '苹果播客', 'AppleMusicClient': 'Apple Music',
        'SpotifyMusicClient': 'Spotify', 'YouTubeMusicClient': 'YouTube Music', 'SoundCloudMusicClient': 'SoundCloud',
    }
    return cn.get(name, name)


def human_size(nbytes) -> str:
    try:
        nbytes = float(nbytes)
    except Exception:
        return ''
    if nbytes <= 0:
        return ''
    for unit in ('B', 'KB', 'MB', 'GB'):
        if nbytes < 1024 or unit == 'GB':
            return f'{nbytes:.2f} {unit}' if unit != 'B' else f'{int(nbytes)} B'
        nbytes /= 1024
    return ''


def open_path(path: str) -> None:
    try:
        os.startfile(path)  # noqa: S606  (Windows only)
    except Exception:
        try:
            subprocess.Popen(['explorer', os.path.normpath(path)])
        except Exception:
            pass


# ----------------------------------------------------------------------------
# 主界面
# ----------------------------------------------------------------------------
def main(selftest: bool = False) -> int:
    '''selftest=True 时只构建界面并跑两帧 update, 用于部署自检 (python MusicDL.pyw --selftest)'''
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    cfg = load_config()

    class MusicDLApp:
        def __init__(self, root: 'tk.Tk'):
            self.root = root
            self.cfg = cfg
            self.q = queue.Queue()
            self.rows = []                 # [{'song': SongInfo, 'checked': bool, 'iid': str}]
            self.check_state = {}          # iid -> bool
            self.client_pool = {}          # source -> BaseMusicClient
            self.busy = False
            self.sort_state = {}
            self._build_ui()
            self.root.after(120, self._pump)
            if IMPORT_ERROR:
                self.log('!! 未检测到 musicdl 库: ' + IMPORT_ERROR)
                self.log('!! 请先执行:  pip install musicdl')

        # ---------------- UI ----------------
        def _build_ui(self):
            root = self.root
            root.title(f'MusicDL 音乐下载器  v{MUSICDL_VERSION}   —   {APP_DIR}')
            root.geometry('1300x950')
            root.minsize(1000, 700)
            try:
                if os.path.exists(ICON_PATH):
                    root.iconbitmap(ICON_PATH)
            except Exception:
                pass

            style = ttk.Style()
            with_suppress = ('vista', 'winnative', 'clam')
            for theme in with_suppress:
                try:
                    style.theme_use(theme)
                    break
                except Exception:
                    continue
            base_font = ('Microsoft YaHei UI', 10)
            root.option_add('*Font', base_font)
            style.configure('Treeview', font=base_font, rowheight=26)
            style.configure('Treeview.Heading', font=('Microsoft YaHei UI', 10, 'bold'))
            style.configure('Accent.TButton', font=('Microsoft YaHei UI', 10, 'bold'))
            style.configure('Hint.TLabel', foreground='#666666')

            pad = {'padx': 6, 'pady': 4}

            # ---- 搜索区 ----
            root.columnconfigure(0, weight=1)
            root.rowconfigure(2, weight=1)
            box = ttk.LabelFrame(root, text=' 1. 搜索 ')
            box.grid(row=0, column=0, sticky='ew', padx=10, pady=(10, 4))
            row = ttk.Frame(box)
            row.pack(fill='x', **pad)
            ttk.Label(row, text='关键词').pack(side='left')
            self.kw_var = tk.StringVar()
            ent = ttk.Entry(row, textvariable=self.kw_var, font=('Microsoft YaHei UI', 11))
            ent.pack(side='left', fill='x', expand=True, padx=6)
            ent.bind('<Return>', lambda e: self.on_search())
            self.search_btn = ttk.Button(row, text='搜索', style='Accent.TButton', width=10, command=self.on_search)
            self.search_btn.pack(side='left', padx=4)

            row2 = ttk.Frame(box)
            row2.pack(fill='x', **pad)
            ttk.Label(row2, text='保存到').pack(side='left')
            self.save_var = tk.StringVar(value=self.cfg['save_dir'])
            ttk.Entry(row2, textvariable=self.save_var, font=base_font).pack(side='left', fill='x', expand=True, padx=6)
            ttk.Button(row2, text='浏览…', width=8, command=self.on_pick_dir).pack(side='left')
            ttk.Button(row2, text='打开', width=6, command=lambda: open_path(self.save_dir())).pack(side='left', padx=4)
            self.subdir_var = tk.BooleanVar(value=bool(self.cfg.get('source_subfolder')))
            ttk.Checkbutton(row2, text='按音源分子文件夹', variable=self.subdir_var).pack(side='left', padx=6)

            row3 = ttk.Frame(box)
            row3.pack(fill='x', **pad)
            ttk.Label(row3, text='歌单链接').pack(side='left')
            self.pl_var = tk.StringVar()
            ttk.Entry(row3, textvariable=self.pl_var, font=base_font).pack(side='left', fill='x', expand=True, padx=6)
            self.pl_btn = ttk.Button(row3, text='解析歌单并下载', width=16, command=self.on_playlist)
            self.pl_btn.pack(side='left')

            # ---- 音源区 ----
            box2 = ttk.LabelFrame(root, text=' 2. 音源 (Ctrl/Shift 多选) ')
            box2.grid(row=1, column=0, sticky='ew', padx=10, pady=4)
            left = ttk.Frame(box2)
            left.pack(side='left', fill='both', expand=True, padx=6, pady=6)
            self.src_list = tk.Listbox(left, selectmode='extended', height=6, font=base_font,
                                       activestyle='none', exportselection=False)
            self.src_list.pack(side='left', fill='both', expand=True)
            sb = ttk.Scrollbar(left, orient='vertical', command=self.src_list.yview)
            sb.pack(side='left', fill='y')
            self.src_list.configure(yscrollcommand=sb.set)
            self.src_names = ordered_sources()
            for name in self.src_names:
                self.src_list.insert('end', f'{source_label(name)}  ({name})')
            self._select_sources(self.cfg.get('music_sources') or [])

            right = ttk.Frame(box2)
            right.pack(side='left', fill='y', padx=6, pady=6)
            presets = (('常用国内', lambda: self._select_sources(COMMON_SOURCES)),
                       ('聚合源', lambda: self._select_sources(AGGREGATE_SOURCES)),
                       ('电台/播客', lambda: self._select_sources(RADIO_SOURCES)),
                       ('海外源', lambda: self._select_sources(GLOBAL_SOURCES)),
                       ('全部', lambda: self._select_sources(self.src_names)),
                       ('清空', lambda: self.src_list.selection_clear(0, 'end')))
            for idx, (text, cmd) in enumerate(presets):
                ttk.Button(right, text=text, width=9, command=cmd).grid(
                    row=idx // 2, column=idx % 2, padx=2, pady=2, sticky='ew')
            sizebox = ttk.Frame(right)
            sizebox.grid(row=3, column=0, columnspan=2, pady=(6, 0))
            ttk.Label(sizebox, text='每源结果数').pack(side='left')
            self.size_var = tk.StringVar(value=str(self.cfg.get('search_size_per_source', 5)))
            ttk.Spinbox(sizebox, from_=1, to=50, width=4, textvariable=self.size_var).pack(side='left', padx=4)

            # ---- 结果区 ----
            box3 = ttk.LabelFrame(root, text=' 3. 搜索结果 (点行/空格 勾选, 双击试听) ')
            box3.grid(row=2, column=0, sticky='nsew', padx=10, pady=4)
            bar = ttk.Frame(box3)
            bar.pack(fill='x', padx=6, pady=(6, 2))
            ttk.Button(bar, text='全选', width=7, command=lambda: self.set_all(True)).pack(side='left')
            ttk.Button(bar, text='全不选', width=7, command=lambda: self.set_all(False)).pack(side='left', padx=4)
            ttk.Button(bar, text='反选', width=7, command=self.invert_all).pack(side='left')
            ttk.Button(bar, text='只勾无损', width=9, command=lambda: self.checked_only_lossless()).pack(side='left', padx=4)
            ttk.Button(bar, text='只勾可下载', width=11, command=lambda: self.check_only_downloadable()).pack(side='left')
            self.dl_btn = ttk.Button(bar, text='↓ 下载选中', style='Accent.TButton', width=12, command=self.on_download)
            self.dl_btn.pack(side='left', padx=12)
            self.count_lbl = ttk.Label(bar, text='已勾选 0 / 0', style='Hint.TLabel')
            self.count_lbl.pack(side='left', padx=6)
            self.progress = ttk.Progressbar(bar, mode='indeterminate', length=180)
            self.progress.pack(side='right')

            treewrap = ttk.Frame(box3)
            treewrap.pack(fill='both', expand=True, padx=6, pady=6)
            cols = ('chk', 'idx', 'name', 'singer', 'album', 'ext', 'size', 'dur', 'ok', 'source')
            heads = {'chk': '选', 'idx': '#', 'name': '歌名', 'singer': '歌手', 'album': '专辑',
                     'ext': '格式', 'size': '大小', 'dur': '时长', 'ok': '可取', 'source': '来源'}
            widths = {'chk': 36, 'idx': 44, 'name': 260, 'singer': 150, 'album': 180,
                      'ext': 60, 'size': 86, 'dur': 82, 'ok': 46, 'source': 130}
            anchors = {'chk': 'center', 'idx': 'center', 'ext': 'center', 'size': 'e', 'dur': 'center', 'ok': 'center'}
            self.tree = ttk.Treeview(treewrap, columns=cols, show='headings', selectmode='extended', height=8)
            for c in cols:
                self.tree.heading(c, text=heads[c], command=lambda cc=c: self.sort_by(cc))
                self.tree.column(c, width=widths[c], anchor=anchors.get(c, 'w'),
                                 stretch=(c in ('name', 'singer', 'album', 'source')))
            vsb = ttk.Scrollbar(treewrap, orient='vertical', command=self.tree.yview)
            hsb = ttk.Scrollbar(treewrap, orient='horizontal', command=self.tree.xview)
            self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
            self.tree.grid(row=0, column=0, sticky='nsew')
            vsb.grid(row=0, column=1, sticky='ns')
            hsb.grid(row=1, column=0, sticky='ew')
            treewrap.rowconfigure(0, weight=1)
            treewrap.columnconfigure(0, weight=1)
            self.tree.tag_configure('odd', background='#f7f7fb')
            self.tree.tag_configure('bad', foreground='#999999')
            self.tree.tag_configure('lossless', foreground='#0a7a35')
            self.tree.bind('<Button-1>', self.on_tree_click)
            self.tree.bind('<space>', self.on_tree_space)
            self.tree.bind('<Double-1>', self.on_tree_play)
            self.tree.bind('<Button-3>', self.on_tree_menu)

            self.menu = tk.Menu(root, tearoff=0)
            self.menu.add_command(label='浏览器试听', command=lambda: self.open_url_of(self.tree.focus()))
            self.menu.add_command(label='复制 歌名 - 歌手', command=self.copy_selected)
            self.menu.add_command(label='复制下载直链', command=self.copy_url)
            self.menu.add_separator()
            self.menu.add_command(label='勾选', command=lambda: self.toggle_rows(self.tree.selection(), True))
            self.menu.add_command(label='取消勾选', command=lambda: self.toggle_rows(self.tree.selection(), False))

            # ---- 日志区 ----
            box4 = ttk.LabelFrame(root, text=' 4. 运行日志 ')
            box4.grid(row=3, column=0, sticky='ew', padx=10, pady=(4, 6))
            self.log_text = tk.Text(box4, height=5, wrap='none', font=('Consolas', 9), bg='#101418', fg='#d5e2ea')
            self.log_text.pack(side='left', fill='both', expand=True, padx=6, pady=6)
            lsb = ttk.Scrollbar(box4, orient='vertical', command=self.log_text.yview)
            lsb.pack(side='left', fill='y', pady=6)
            self.log_text.configure(yscrollcommand=lsb.set)
            bottom = ttk.Frame(box4)
            bottom.pack(side='left', fill='y', padx=6, pady=6)
            ttk.Button(bottom, text='打开下载文件夹', width=15, command=lambda: open_path(self.save_dir())).pack(pady=2)
            ttk.Button(bottom, text='编辑配置', width=15, command=self.edit_config).pack(pady=2)
            ttk.Button(bottom, text='清空日志', width=15, command=lambda: self.log_text.delete('1.0', 'end')).pack(pady=2)

            self.status = ttk.Label(root, text='就绪', anchor='w', style='Hint.TLabel')
            self.status.grid(row=4, column=0, sticky='ew', padx=12, pady=(0, 6))
            STD_SINK.on_line = self.q.put
            self.log(f'MusicDL v{MUSICDL_VERSION} / Python {sys.version.split()[0]} / 音源 {len(self.src_names)} 个')
            self.log(f'下载目录: {self.cfg["save_dir"]}')

        # ---------------- 工具 ----------------
        def save_dir(self) -> str:
            d = (self.save_var.get() or '').strip() or DEFAULT_DOWNLOAD_DIR
            os.makedirs(d, exist_ok=True)
            return d

        def _select_sources(self, names):
            names = set(names)
            self.src_list.selection_clear(0, 'end')
            for i, name in enumerate(self.src_names):
                if name in names:
                    self.src_list.selection_set(i)

        def selected_sources(self) -> list:
            return [self.src_names[i] for i in self.src_list.curselection()]

        def log(self, text: str):
            self.q.put(text)

        def _append_log(self, text: str):
            self.log_text.insert('end', text + '\n')
            if int(self.log_text.index('end-1c').split('.')[0]) > 800:
                self.log_text.delete('1.0', '200.0')
            self.log_text.see('end')

        def _pump(self):
            try:
                while True:
                    self._append_log(self.q.get_nowait())
            except queue.Empty:
                pass
            self.root.after(120, self._pump)

        def set_busy(self, busy: bool, text: str = ''):
            self.busy = busy
            state = 'disabled' if busy else 'normal'
            for w in (self.search_btn, self.dl_btn, self.pl_btn):
                try:
                    w.configure(state=state)
                except Exception:
                    pass
            if busy:
                self.progress.start(60)
                self.status.configure(text=text or '处理中…')
            else:
                self.progress.stop()
                self.status.configure(text=text or '就绪')

        def spawn(self, target, *args):
            if self.busy:
                messagebox.showinfo('提示', '当前还有任务在跑, 等它结束再操作。')
                return
            self.set_busy(True)
            th = threading.Thread(target=self._guard, args=(target, args), daemon=True)
            th.start()

        def _guard(self, target, args):
            try:
                target(*args)
            except Exception as err:
                self.log('!! 出错: ' + repr(err))
                self.log(traceback.format_exc(limit=3))
            finally:
                self.root.after(0, lambda: self.set_busy(False))

        # ---------------- 搜索 ----------------
        def build_client(self, sources, size, work_dir):
            clients_cfg = {}
            for s in sources:
                per = {'work_dir': work_dir, 'search_size_per_source': int(size), 'disable_print': True}
                extra = (self.cfg.get('clients_cfg') or {}).get(s)
                if isinstance(extra, dict):
                    per.update(extra)
                clients_cfg[s] = per
            mc = musicdl_mod.MusicClient(
                music_sources=list(sources),
                init_music_clients_cfg=clients_cfg,
                clients_threadings=self.cfg.get('clients_threadings') or {},
                requests_overrides=self.cfg.get('requests_overrides') or {},
            )
            self.client_pool.update(mc.music_clients)
            return mc

        def on_search(self):
            keyword = self.kw_var.get().strip()
            sources = self.selected_sources()
            if not keyword:
                messagebox.showinfo('提示', '先输入关键词。')
                return
            if not sources:
                messagebox.showinfo('提示', '至少勾一个音源。')
                return
            self.cfg['music_sources'] = sources
            try:
                size = max(1, min(50, int(self.size_var.get())))
            except Exception:
                size = 5
            self.cfg['search_size_per_source'] = size
            self.cfg['save_dir'] = self.save_var.get().strip() or DEFAULT_DOWNLOAD_DIR
            self.cfg['source_subfolder'] = bool(self.subdir_var.get())
            save_config(self.cfg)
            self.spawn(self._search_worker, keyword, sources, size)

        def _search_worker(self, keyword, sources, size):
            os.makedirs(SEARCH_CACHE_DIR, exist_ok=True)
            self.log(f'— 开始搜索「{keyword}」 音源 {len(sources)} 个, 每源 {size} 条')
            mc = self.build_client(sources, size, SEARCH_CACHE_DIR)
            results = mc.search(keyword=keyword)
            flat = []
            for src, items in results.items():
                flat.extend(items or [])
            self.root.after(0, lambda: self._fill_results(flat, keyword))
            got = sum(len(v or []) for v in results.values())
            self.log(f'— 搜索完成, 共 {got} 条结果')
            empty = [source_label(s) for s, v in results.items() if not (v or [])]
            if empty:
                self.log('  无结果音源: ' + ', '.join(empty))

        def _fill_results(self, songs, keyword):
            tree = self.tree
            tree.delete(*tree.get_children())
            self.rows = []
            self.check_state = {}
            for i, song in enumerate(songs):
                ok = self._downloadable(song)[0]
                ext = (getattr(song, 'ext', '') or '').lower()
                size_text = getattr(song, 'file_size', '') or human_size(getattr(song, 'file_size_bytes', 0))
                vals = ('☐', str(i + 1), getattr(song, 'song_name', '') or '', getattr(song, 'singers', '') or '',
                        getattr(song, 'album', '') or '', ext, size_text, getattr(song, 'duration', '') or '',
                        '✓' if ok else '✗', source_label(getattr(song, 'source', '') or ''))
                tags = ['odd'] if i % 2 else []
                if not ok:
                    tags.append('bad')
                elif ext in LOSSLESS_EXTS:
                    tags.append('lossless')
                iid = tree.insert('', 'end', values=vals, tags=tuple(tags))
                self.check_state[iid] = False
                self.rows.append({'song': song, 'iid': iid})
            self.checked_only_lossless()
            self._update_count()
            if not songs:
                self.log('  没搜到歌: 换个关键词, 或多勾几个音源再试。')

        def _downloadable(self, song):
            try:
                if getattr(song, 'episodes', None):
                    return True, ''
                ext = (getattr(song, 'ext', '') or '').lower()
                if ext and ext not in VALID_AUDIO_EXTS:
                    return False, f'格式 {ext} 不支持'
                return bool(song.with_valid_download_url), ''
            except Exception as err:
                return False, str(err)

        def row_of(self, iid):
            for r in self.rows:
                if r['iid'] == iid:
                    return r
            return None

        def toggle_rows(self, iids, value=None):
            for iid in iids:
                r = self.row_of(iid)
                if not r:
                    continue
                new = (not self.check_state.get(iid, False)) if value is None else bool(value)
                self.check_state[iid] = new
                self.tree.set(iid, 'chk', '☑' if new else '☐')
            self._update_count()

        def on_tree_click(self, event):
            if self.tree.identify('region', event.x, event.y) != 'cell':
                return
            if self.tree.identify_column(event.x) != '#1':
                return
            iid = self.tree.identify_row(event.y)
            if iid:
                self.toggle_rows([iid])
                return 'break'

        def on_tree_space(self, event):
            self.toggle_rows(self.tree.selection())
            return 'break'

        def on_tree_play(self, event):
            iid = self.tree.identify_row(event.y)
            if iid:
                self.open_url_of(iid)

        def on_tree_menu(self, event):
            iid = self.tree.identify_row(event.y)
            if iid:
                if iid not in self.tree.selection():
                    self.tree.selection_set(iid)
                self.tree.focus(iid)
                try:
                    self.menu.tk_popup(event.x_root, event.y_root)
                finally:
                    self.menu.grab_release()

        def set_all(self, value: bool):
            self.toggle_rows(self.tree.get_children(), value)

        def invert_all(self):
            for iid in self.tree.get_children():
                self.toggle_rows([iid])

        def checked_only_lossless(self):
            for iid in self.tree.get_children():
                r = self.row_of(iid)
                if not r:
                    continue
                ext = (getattr(r['song'], 'ext', '') or '').lower()
                self.toggle_rows([iid], ext in LOSSLESS_EXTS)

        def check_only_downloadable(self):
            for iid in self.tree.get_children():
                r = self.row_of(iid)
                if r:
                    self.toggle_rows([iid], self._downloadable(r['song'])[0])

        def _update_count(self):
            total = len(self.rows)
            checked = sum(1 for v in self.check_state.values() if v)
            self.count_lbl.configure(text=f'已勾选 {checked} / {total}')

        def sort_by(self, col):
            if not self.rows:
                return
            desc = self.sort_state.get(col, False)
            self.sort_state[col] = not desc
            key_map = {'name': lambda r: (getattr(r['song'], 'song_name', '') or '').lower(),
                       'singer': lambda r: (getattr(r['song'], 'singers', '') or '').lower(),
                       'album': lambda r: (getattr(r['song'], 'album', '') or '').lower(),
                       'source': lambda r: (getattr(r['song'], 'source', '') or '').lower(),
                       'ext': lambda r: (getattr(r['song'], 'ext', '') or '').lower(),
                       'size': lambda r: float(getattr(r['song'], 'file_size_bytes', 0) or 0),
                       'dur': lambda r: float(getattr(r['song'], 'duration_s', 0) or 0),
                       'chk': lambda r: self.check_state.get(r['iid'], False)}
            key = key_map.get(col)
            if key is None:
                return
            try:
                self.rows.sort(key=key, reverse=desc)
            except Exception:
                return
            # 用 move 调整显示顺序, 勾选状态和行 id 都不会丢
            for pos, r in enumerate(self.rows):
                self.tree.move(r['iid'], '', pos)

        # ---------------- 下载 ----------------
        def _checked_song_infos(self, only=None):
            out = []
            for r in self.rows:
                if only is not None and r['iid'] not in only:
                    continue
                if only is None and not self.check_state.get(r['iid'], False):
                    continue
                song = r['song']
                target_dir = self._target_dir(getattr(song, 'source', '') or '')
                infos = song.episodes if getattr(song, 'episodes', None) else [song]
                for info in infos:
                    try:
                        info.work_dir = (os.path.join(target_dir, f'{song.song_name} - {song.singers}') if getattr(song, 'episodes', None) else target_dir)
                        info._save_path = None   # 让 save_path 按新的 work_dir 重新计算
                    except Exception:
                        pass
                out.extend(infos)
            return out

        def _target_dir(self, source: str) -> str:
            base = self.save_dir()
            if self.subdir_var.get():
                base = os.path.join(base, source_label(source))
            os.makedirs(base, exist_ok=True)
            return base

        def on_download(self):
            infos = self._checked_song_infos()
            if not infos:
                messagebox.showinfo('提示', '先在列表里勾选要下载的歌。')
                return
            if not self.client_pool:
                messagebox.showinfo('提示', '请先搜索一次 (搜索会建立对应音源的连接)。')
                return
            self.spawn(self._download_worker, infos, None)

        def _download_worker(self, infos, keyword):
            todo = [i for i in infos if self._downloadable(i)[0]]
            skipped = len(infos) - len(todo)
            if skipped:
                self.log(f'— 跳过 {skipped} 条没有有效下载链接的条目')
            if not todo:
                self.log('— 没有可下载的条目')
                return
            groups = {}
            unknown = []
            for info in todo:
                src = getattr(info, 'source', None)
                if src in self.client_pool:
                    groups.setdefault(src, []).append(info)
                else:
                    unknown.append(info)
            if unknown:
                self.log(f'— {len(unknown)} 条记录的音源客户端不在内存里, 先搜索一次同音源的歌再下载')
            done_total, fail_total = 0, 0
            for src, group in groups.items():
                client = self.client_pool[src]
                threads = (self.cfg.get('clients_threadings') or {}).get(src, 5)
                self.log(f'— 下载 {len(group)} 首 << {source_label(src)}')
                finished = client.download(song_infos=group, num_threadings=threads)
                finished = finished or []
                done_total += len(finished)
                fail_total += max(0, len(group) - len(finished))
                for info in finished:
                    try:
                        self.log(f'   ✓ {info.song_name} - {info.singers}  ->  {info.save_path}')
                    except Exception:
                        self.log(f'   ✓ {info.song_name} - {info.singers}')
                for info in (finished or []):
                    try:
                        self.log(f'   ✓ {info.song_name} - {info.singers}  ->  {info.save_path}')
                    except Exception:
                        self.log(f'   ✓ {info.song_name} - {info.singers}')
            self.log(f'— 完成: 成功 {done_total} 首, 失败/跳过 {fail_total} 首')
            open_q = self.save_dir()
            self.log(f'  下载目录: {open_q}')

        # ---------------- 歌单 ----------------
        def on_playlist(self):
            url = self.pl_var.get().strip()
            if not url.lower().startswith('http'):
                messagebox.showinfo('提示', '贴一个歌单链接, 例如 https://music.163.com/#/playlist?id=xxxx')
                return
            sources = self.selected_sources() or list(self.cfg.get('music_sources') or [])
            self.spawn(self._playlist_worker, url, sources)

        def _playlist_worker(self, url, sources):
            os.makedirs(SEARCH_CACHE_DIR, exist_ok=True)
            self.log(f'— 解析歌单: {url}')
            mc = self.build_client(sources, 1, SEARCH_CACHE_DIR)
            infos = mc.parseplaylist(url)
            if not infos:
                self.log('— 没解析出歌曲: 该类歌单可能不被已选音源支持, 勾上对应平台音源再试')
                return
            self.log(f'— 歌单解析到 {len(infos)} 首, 开始下载')
            for info in infos:
                try:
                    info.work_dir = self._target_dir(getattr(info, 'source', '') or '')
                    info._save_path = None
                except Exception:
                    pass
            self.root.after(0, lambda: self._fill_results(infos, ''))
            self._download_worker(infos, None)

        # ---------------- 杂项 ----------------
        def on_pick_dir(self):
            d = filedialog.askdirectory(title='选择下载目录', initialdir=self.save_dir())
            if d:
                self.save_var.set(os.path.normpath(d))
                self.cfg['save_dir'] = os.path.normpath(d)
                save_config(self.cfg)
                self.log(f'下载目录改为: {self.cfg["save_dir"]}')

        def edit_config(self):
            if not os.path.exists(CONFIG_PATH):
                save_config(self.cfg)
            try:
                os.startfile(CONFIG_PATH)  # noqa: S606
            except Exception:
                pass
            self.log(f'配置文件: {CONFIG_PATH}  (改完关掉编辑器, 重启本程序生效)')

        def open_url_of(self, iid):
            r = self.row_of(iid)
            if not r:
                return
            url = getattr(r['song'], 'download_url', None)
            if isinstance(url, str) and url.startswith('http'):
                webbrowser.open(url)
            else:
                messagebox.showinfo('提示', '这条没有可直接播放的直链 (可能是加密流或需要重新搜索)。')

        def copy_selected(self):
            texts = []
            for iid in self.tree.selection():
                r = self.row_of(iid)
                if r:
                    texts.append(f"{r['song'].song_name} - {r['song'].singers}")
            if texts:
                self.root.clipboard_clear()
                self.root.clipboard_append('\n'.join(texts))
                self.log(f'已复制 {len(texts)} 行到剪贴板')

        def copy_url(self):
            urls = []
            for iid in self.tree.selection():
                r = self.row_of(iid)
                url = getattr(r['song'], 'download_url', None) if r else None
                if isinstance(url, str) and url.startswith('http'):
                    urls.append(url)
            if urls:
                self.root.clipboard_clear()
                self.root.clipboard_append('\n'.join(urls))
                self.log(f'已复制 {len(urls)} 条直链')

    root = tk.Tk()
    app = MusicDLApp(root)
    if selftest:
        root.update_idletasks()
        root.update()
        root.update()
        print('UI OK: %dx%d, 音源 %d 个, 已勾选音源 %d 个, 下载目录 %s'
              % (root.winfo_width(), root.winfo_height(), len(app.src_names),
                 len(app.selected_sources()), app.save_dir()))
        print('IMPORT_ERROR =', repr(IMPORT_ERROR))
        root.destroy()
        return 0
    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main('--selftest' in sys.argv))
