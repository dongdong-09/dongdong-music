# -*- coding: utf-8 -*-
r'''
生成 冬冬音乐 图标 (icon.ico): 圆角渐变底 + 白色音符
需要 Pillow, 只跑一次即可。
用法: python tools\make_icon.py
'''
import os
from PIL import Image, ImageDraw

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(APP_DIR, 'icon.ico')
S = 1024


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def main():
    top, bottom = (124, 58, 237), (236, 72, 153)          # 紫 -> 粉
    img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    grad = Image.new('RGBA', (S, S))
    px = grad.load()
    for y in range(S):
        color = lerp(top, bottom, y / (S - 1))
        for x in range(S):
            px[x, y] = color + (255,)
    mask = Image.new('L', (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.22), fill=255)
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    # 顶部高光 (单独图层做 alpha 合成, 直接 draw 会覆盖像素)
    hl = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(hl).ellipse([int(S * 0.10), int(-S * 0.46), int(S * 0.90), int(S * 0.38)],
                               fill=(255, 255, 255, 38))
    img = Image.alpha_composite(img, hl)
    d = ImageDraw.Draw(img)

    white = (241, 245, 249, 255)
    # 两个符头
    head_r = S * 0.088
    x1, y1 = S * 0.345, S * 0.715
    x2, y2 = S * 0.665, S * 0.645
    d.ellipse([x1 - head_r * 1.3, y1 - head_r, x1 + head_r * 1.3, y1 + head_r], fill=white)
    d.ellipse([x2 - head_r * 1.3, y2 - head_r, x2 + head_r * 1.3, y2 + head_r], fill=white)
    # 符杆
    stem_w = S * 0.032
    d.rectangle([x1 + head_r * 1.10, S * 0.305, x1 + head_r * 1.10 + stem_w, y1], fill=white)
    d.rectangle([x2 + head_r * 1.10, S * 0.235, x2 + head_r * 1.10 + stem_w, y2], fill=white)
    # 连梁
    d.polygon([(x1 + head_r * 1.10, S * 0.305), (x2 + head_r * 1.10 + stem_w, S * 0.235),
               (x2 + head_r * 1.10 + stem_w, S * 0.330), (x1 + head_r * 1.10, S * 0.400)], fill=white)

    img.save(OUT, format='ICO',
             sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    img.resize((256, 256), Image.LANCZOS).save(os.path.join(APP_DIR, 'tools', 'icon_preview.png'))
    print('written:', OUT, os.path.getsize(OUT), 'bytes')


if __name__ == '__main__':
    main()
