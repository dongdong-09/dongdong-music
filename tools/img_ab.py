# -*- coding: utf-8 -*-
"""两张图差多少: 平均绝对差 + 变化面积占比。用法: python tools/img_ab.py a.png b.png [x,y,w,h]"""
import sys
from PIL import Image, ImageChops

a, b = sys.argv[1], sys.argv[2]
ia, ib = Image.open(a).convert('RGB'), Image.open(b).convert('RGB')
if len(sys.argv) > 3:
    x, y, w, h = [int(v) for v in sys.argv[3].split(',')]
    ia, ib = ia.crop((x, y, x + w, y + h)), ib.crop((x, y, x + w, y + h))
if ia.size != ib.size:
    print('尺寸不同: %s vs %s' % (ia.size, ib.size))
    sys.exit(1)
d = ImageChops.difference(ia, ib).convert('L')
px = list(d.getdata())
n = len(px)
mean = sum(px) / n
big = sum(1 for v in px if v > 8)
print('  平均差 %.2f   变化面积占比 %.1f%%   (图 %dx%d)' % (mean, big * 100.0 / n, ia.size[0], ia.size[1]))
