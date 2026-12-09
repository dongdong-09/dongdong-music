# -*- coding: utf-8 -*-
"""比两张同尺寸图差多少 —— 用来判断"玻璃里那张底图到底有没有在动"。

用法: python -X utf8 tools/img_diff.py a.png b.png
输出: 差异 X.XX  (灰度平均绝对差, 0 = 一模一样)
"""
import sys

from PIL import Image, ImageChops

def gray_small(path, size=(160, 120)):
    im = Image.open(path).convert('L').resize(size)
    return im

def main():
    if len(sys.argv) < 3:
        print('用法: python img_diff.py a.png b.png')
        return 1
    a, b = gray_small(sys.argv[1]), gray_small(sys.argv[2])
    d = ImageChops.difference(a, b)
    px = list(d.getdata())
    mean = sum(px) / max(1, len(px))
    hot = sum(1 for v in px if v > 8) / max(1, len(px))
    print(f'差异 {mean:.2f}   变化面积占比 {hot * 100:.1f}%')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
