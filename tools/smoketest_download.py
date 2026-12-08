# -*- coding: utf-8 -*-
r'''
下载链路自检: 搜索 1 首 -> 落到指定目录 -> 校验文件
用法: python tools\smoketest_download.py [关键词] [音源]
默认: 关键词=晴天 周杰伦, 音源=NeteaseMusicClient
'''
import os
import sys
import time

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP_DIR)


def main():
    keyword = sys.argv[1] if len(sys.argv) > 1 else '晴天 周杰伦'
    source = sys.argv[2] if len(sys.argv) > 2 else 'NeteaseMusicClient'
    out_dir = os.path.join(APP_DIR, '下载')
    cache_dir = os.path.join(APP_DIR, 'cache', 'search')
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(cache_dir, exist_ok=True)

    from musicdl import musicdl as m
    mc = m.MusicClient(
        music_sources=[source],
        init_music_clients_cfg={source: {'work_dir': cache_dir, 'search_size_per_source': 3, 'disable_print': True}},
    )
    print(f'[1/3] 搜索「{keyword}」 @ {source}')
    results = mc.search(keyword=keyword)
    items = [i for i in (results.get(source) or []) if i.ext in {'mp3', 'flac', 'm4a', 'aac', 'ogg', 'wav'}]
    if not items:
        print('  [!] 没搜到可用结果')
        return 1
    pick = min(items, key=lambda i: (i.file_size_bytes or 0) or 10 ** 12)  # 挑体积最小的, 自检别下大文件
    print(f'  -> {pick.song_name} - {pick.singers} [{pick.ext}] {pick.file_size}')

    print('[2/3] 下载到', out_dir)
    pick.work_dir = out_dir
    pick._save_path = None
    t0 = time.time()
    done = mc.download(song_infos=[pick]) or []
    if not done:
        print('  [!] 下载返回空, 换首歌或换音源再试')
        return 1
    for info in done:
        path = getattr(info, 'save_path', None) or getattr(info, '_save_path', None)
        exists = bool(path) and os.path.exists(path)
        size = os.path.getsize(path) if exists else 0
        print(f'[3/3] {"PASS" if exists and size > 1024 else "FAIL"}  {path}  {size} bytes  ({time.time() - t0:.1f}s)')
        return 0 if (exists and size > 1024) else 1
    return 1


if __name__ == '__main__':
    sys.exit(main())
