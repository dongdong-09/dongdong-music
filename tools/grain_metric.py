"""量两张截图的高频能量(拉普拉斯绝对值均值)—— 颗粒感就是被它量出来的。

用法: python -X utf8 tools/grain_metric.py 图1.png 图2.png ...
比值 = 玻璃区高频 / 同屏背景区高频。高斯模糊会把高频压掉(比值 < 0.3),
砂面颗粒会把它顶回去甚至更高(接近或超过 1)。
"""
import sys

from PIL import Image


def hf(path: str) -> float:
    im = Image.open(path).convert("L")
    w, h = im.size
    px = im.load()
    tot, n = 0, 0
    for y in range(1, h - 1):
        for x in range(1, w - 1):
            c = px[x, y]
            tot += abs(4 * c - px[x - 1, y] - px[x + 1, y] - px[x, y - 1] - px[x, y + 1])
            n += 1
    return tot / max(1, n)


def main() -> int:
    vals = {}
    for p in sys.argv[1:]:
        vals[p] = hf(p)
        print(f"   {p.split(chr(92))[-1]:<34} 高频能量 {vals[p]:6.2f}")
    for tag, label in (("stock", "原版库(逐像素随机撒点)"), ("patched", "补丁版(黄金角螺旋)"),
                       ("blurlib", "现成库 StackBlur(缩小→糊→放大)")):
        g = next((v for k, v in vals.items() if f"{tag}-glass" in k), None)
        b = next((v for k, v in vals.items() if f"{tag}-backdrop" in k), None)
        if g is None or b is None:
            continue
        print(f"   → {label}: 玻璃/背景 = {g / b:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
