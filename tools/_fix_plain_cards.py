# -*- coding: utf-8 -*-
"""抢不到 WebGL 镜片的卡片, 用 CSS backdrop-filter 兜底(一样糊背后的真实画面)。

背景: 库一开, body.liquid-on .glass / .topic / .pl-item 的 backdrop-filter 被设成 none,
模糊全交给镜片。镜片有数量上限(WebGL 上下文有限), 超出的卡片就"既没有镜片也没有 CSS 模糊"
= 一点糊都没有。这里给它们加 .lg-plain: 恢复 CSS backdrop-filter, 强度跟模糊度滑块走。
"""
import io
import re
import sys

# 1. style.css: 兜底规则(追加在末尾; 选择器比 body.liquid-on .glass 更具体, 位置不影响优先级)
css = 'web/style.css'
src = io.open(css, encoding='utf-8').read()
if '.lg-plain' in src:
    print('   CSS 里已经有 .lg-plain, 跳过')
else:
    src = src.rstrip('\n') + '''

/* 抢不到 WebGL 镜片的卡片(镜片数量有上限): 用 CSS backdrop-filter 兜底 ——
   糊的同样是它背后的真实画面, 只是没有折射和斜面高光。强度跟"模糊度"滑块走。 */
body.liquid-on .lg-plain.glass,
body.liquid-on .lg-plain.topic,
body.liquid-on .lg-plain.pl-item {
  backdrop-filter: blur(var(--lg-plain-blur, 8px)) saturate(var(--frost-sat));
  -webkit-backdrop-filter: blur(var(--lg-plain-blur, 8px)) saturate(var(--frost-sat));
}
'''
    io.open(css, 'w', encoding='utf-8', newline='\n').write(src)
    print('   style.css 追加了 .lg-plain 兜底规则')

# 2. app.js: 滑块一变就把兜底模糊强度写进 CSS 变量(跟 --bg-blur 放一起)
p = 'web/app.js'
src = io.open(p, encoding='utf-8').read()
anchor = "  document.documentElement.style.setProperty('--bg-blur', blur + 'px');\n"
if '--lg-plain-blur' in src:
    print('   已经会写 --lg-plain-blur, 跳过')
else:
    if anchor not in src:
        print('!! 找不到 --bg-blur 那行')
        sys.exit(1)
    src = src.replace(anchor, anchor +
        "  // 没镜片的卡片走 CSS 模糊: 库的采样半径是 frost*4, CSS blur 取它的一半看着最接近\n"
        "  document.documentElement.style.setProperty('--lg-plain-blur', Math.round(lgBlurPx() * 2) + 'px');\n", 1)
    print('   app.js 会在 applyLook 里写 --lg-plain-blur')

# 3. app.js: lgSync 里给没有镜片的镜片目标打上 .lg-plain
old = 'for (const el of [...want].sort(lgPriority)) lgAdd(el);\n'
if 'lg-plain' in src:
    print('   lgSync 里已经会打 .lg-plain, 跳过')
else:
    if old not in src:
        print('!! 找不到建镜片那行')
        sys.exit(1)
    src = src.replace(old, old +
        "  for (const el of want) el.classList.toggle('lg-plain', !lgMap.has(el));   // 没镜片的用 CSS 糊\n", 1)
    print('   app.js 的 lgSync 会给没镜片的卡片打 .lg-plain')

io.open(p, 'w', encoding='utf-8', newline='\n').write(src)
for need in ('--lg-plain-blur', "classList.toggle('lg-plain'"):
    if need not in src:
        print('!! 缺: ' + need)
        sys.exit(1)
print('改完')
