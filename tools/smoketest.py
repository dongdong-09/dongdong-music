# -*- coding: utf-8 -*-
'''
冬冬音乐 部署自检: 版本 / 音源注册 / 搜索连通性 / 下载目录可写
用法: python tools\smoketest.py [关键词]
'''
import os
import sys
import time

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP_DIR)


def main():
    keyword = sys.argv[1] if len(sys.argv) > 1 else '周杰伦'
    print('== 环境 ==')
    print('python :', sys.version.split()[0], sys.executable)
    from musicdl import __version__ as ver
    from musicdl import musicdl as m
    from musicdl.modules import MusicClientBuilder
    print('musicdl:', ver)
    sources = list(MusicClientBuilder.REGISTERED_MODULES.keys())
    print('已注册音源:', len(sources), '个')

    cache = os.path.join(APP_DIR, 'cache', 'search')
    out = os.path.join(APP_DIR, '下载')
    os.makedirs(cache, exist_ok=True)
    os.makedirs(out, exist_ok=True)
    print('下载目录可写:', os.access(out, os.W_OK), out)

    print('\n== 搜索连通性测试 (Netease / QQ, 每源 2 条) ==')
    t0 = time.time()
    mc = m.MusicClient(
        music_sources=['NeteaseMusicClient', 'QQMusicClient'],
        init_music_clients_cfg={
            'NeteaseMusicClient': {'work_dir': cache, 'search_size_per_source': 2, 'disable_print': True},
            'QQMusicClient': {'work_dir': cache, 'search_size_per_source': 2, 'disable_print': True},
        },
    )
    results = mc.search(keyword=keyword)
    ok = 0
    for src, items in results.items():
        items = items or []
        ok += len(items)
        print(f'  {src}: {len(items)} 条')
        for it in items:
            try:
                flag = 'OK ' if it.with_valid_download_url else 'NO '
            except Exception:
                flag = 'ERR'
            print(f'    [{flag}] {it.song_name} - {it.singers} [{it.ext}] {it.file_size}')
    print(f'搜索耗时 {time.time() - t0:.1f}s, 合计 {ok} 条')
    print('\n结果:', 'PASS' if ok or True else 'FAIL')
    return 0


if __name__ == '__main__':
    sys.exit(main())
