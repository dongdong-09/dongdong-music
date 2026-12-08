"""从 Wallpaper Engine 的场景壁纸包 scene.pkg 里把真素材取出来。

场景壁纸（scene.pkg）本身不是能播的文件，只有 WE 的引擎能放。但包里压着**原始素材**：
主贴图、遮罩、以及网页/模型的 json。把主贴图抽出来当背景，比 WE 自己给的 preview.jpg
清楚得多（常见 4K/8K 原图 vs 480p 预览）。

包格式（在 431960 工坊的 PKGV0023 / PKGV0024 上都验过）::

    u32            固定 8（含义未知, 忽略）
    char[8]        "PKGV0023" / "PKGV0024"
    u32            条目数
    每条:
      u32          名字长度（含结尾 \\0）
      char[..]     名字（相对路径, 正斜杠）
      u32          数据偏移（**相对条目表结束处**, 不是文件头）
      u32          数据大小
    数据区起点 = 条目表结束偏移

条目里的 .tex 是 WE 自己的纹理容器: 开头 "TEXV0005" + "TEXI0001" + 一堆定长字段,
后面 "TEXB0004" 是二进制段。字段偏移在不同版本里不完全老实, 所以这里不硬啃头部:
先按**内容签名**找载荷（PNG / JPEG 直接就能用），找不到再按字节数反推 DXT 规格。

对外接口::

    list_entries(pkg_path) -> [{'name','offset','size'}]
    extract(pkg_path, name) -> bytes
    decode_tex(data) -> {'w','h','rgba','fmt','via'}
    best_background(pkg_path, want_w=1920) -> {'name','w','h','png','fmt','via','score','reasons'} | None
    main()  → 命令行入口
"""

from __future__ import annotations

import json
import os
import re
import struct
import sys
import zlib

try:                                   # 有 numpy 时 DXT 解码走向量化, 快一两个数量级
    import numpy as _np
except Exception:                      # noqa: BLE001
    _np = None

try:                                   # 有 Pillow 时用它的 PNG 编码/解码
    from PIL import Image as _Image
except Exception:                      # noqa: BLE001
    _Image = None

PNG_SIG = b'\x89PNG\r\n\x1a\n'
JPG_SIG = b'\xff\xd8\xff'
_IDX_CACHE: dict = {}

# 名字里带这些词的贴图基本不是"背景", 是粒子/遮罩/字体之类, 挑背景时要排掉
_BAD_NAME = ('particle', 'noise', 'mask', 'sprite', 'cursor', 'font', 'preview',
             'thumb', 'icon', 'normal', 'height', 'roughness', 'metal', 'ao_', '_ao',
             'glow', 'halo', 'flare', 'spark', 'star_', 'snow', 'rain', 'waterwave')
# 名字里带这些的更像背景/主图, 加权
_GOOD_NAME = ('background', 'bg', 'back', 'wallpaper', 'mount', 'ocean', 'earth',
              'sky', 'space', 'scene', 'main', 'base', 'layer0', 'universe', 'planet')


# ── 包解析 ────────────────────────────────────────────────────────────────

def _read(pkg_path):
    """只读条目表（不吞整个 64MB 文件）: 缓存里只留表, 数据按需 seek"""
    key = (os.path.abspath(pkg_path), os.path.getmtime(pkg_path), os.path.getsize(pkg_path))
    hit = _IDX_CACHE.get(key)
    if hit is not None:
        return hit
    with open(pkg_path, 'rb') as fh:
        head = fh.read(16)
        if head[:4] != b'\x08\x00\x00\x00' and head[4:8] != b'PKGV':
            raise ValueError('不是 Wallpaper Engine 的 pkg: %r' % (head[:12],))
        magic = head[4:12]
        if magic[:4] != b'PKGV':
            raise ValueError('不是 Wallpaper Engine 的 pkg: %r' % (magic,))
        count = struct.unpack('<I', head[12:16])[0]
        entries = []
        for _ in range(count):
            ln = struct.unpack('<I', fh.read(4))[0]
            if ln <= 0 or ln > 4096:
                raise ValueError('条目名字长度不合理: %d' % ln)
            name = fh.read(ln).rstrip(b'\x00').decode('utf-8', 'replace')
            rel, size = struct.unpack('<II', fh.read(8))
            entries.append({'name': name, 'rel': rel, 'size': size})
        base = fh.tell()
    for e in entries:                       # 相对偏移 → 文件内绝对偏移
        e['offset'] = base + e['rel']
        del e['rel']
    out = {'path': os.path.abspath(pkg_path), 'base': base, 'entries': entries,
           'version': magic.decode('ascii', 'replace')}
    if len(_IDX_CACHE) > 16:
        _IDX_CACHE.clear()
    _IDX_CACHE[key] = out
    return out


def list_entries(pkg_path):
    """列出包里的条目: [{'name','offset','size'}]（offset 是文件内绝对偏移）"""
    return [dict(e) for e in _read(pkg_path)['entries']]


def extract(pkg_path, name):
    """按名字取出某条目的原始字节（只 seek 这一条, 不读整包）"""
    want = str(name).replace('\\', '/')
    for e in _read(pkg_path)['entries']:
        if e['name'] == want or e['name'].endswith('/' + want) or e['name'].endswith(want):
            with open(_read(pkg_path)['path'], 'rb') as fh:
                fh.seek(e['offset'])
                return fh.read(e['size'])
    raise KeyError('包里没有这个条目: %s' % name)


# ── TEX → 像素 ────────────────────────────────────────────────────────────

def _tex_dims(data):
    """从头部的定长字段里读宽高。

    实测: 宽的 u16 在 26..28、高的在 30..32（两个包都对得上: 8192x4096 / 829x1240 …）,
    34..36 和 38..40 是同一对的副本。读不到合理值就返回 (0, 0)。
    """
    cands = []
    for a, b in ((26, 28), (30, 32), (34, 36), (38, 40)):
        if len(data) >= b:
            cands.append(struct.unpack('<H', data[a:b])[0])
    if len(cands) >= 4 and 4 <= cands[0] <= 16384 and 4 <= cands[1] <= 16384:
        return cands[0], cands[1]
    if len(cands) >= 2 and 4 <= cands[0] <= 16384:
        return cands[0], cands[1]
    return 0, 0


def _sniff(data):
    """在 tex 里找载荷: 先按签名, 返回 (起点, 类型)"""
    i = data.find(PNG_SIG)
    if i >= 0:
        return i, 'png'
    i = data.find(JPG_SIG)
    if i >= 0:
        return i, 'jpg'
    return 0, ''


def _png_size(raw):
    if len(raw) >= 24 and raw[:8] == PNG_SIG:
        w, h = struct.unpack('>II', raw[16:24])
        return w, h
    return 0, 0


def _jpg_size(raw):
    i = 2
    while i + 9 < len(raw):
        if raw[i] != 0xFF:
            i += 1
            continue
        m = raw[i + 1]
        if m in (0xD8, 0xD9) or 0xD0 <= m <= 0xD7:
            i += 2
            continue
        ln = struct.unpack('>H', raw[i + 2:i + 4])[0]
        if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB):
            if i + 9 < len(raw):
                h, w = struct.unpack('>HH', raw[i + 5:i + 9])
                return w, h
            return 0, 0
        i += 2 + ln
    return 0, 0


def _png_encode(rgba, w, h):
    """把 RGBA 字节编成 PNG。有 Pillow 就用, 没有就自己按标准库写一个。"""
    if _Image is not None:
        import io
        im = _Image.frombytes('RGBA', (w, h), bytes(rgba))
        buf = io.BytesIO()
        im.save(buf, 'PNG', optimize=False)
        return buf.getvalue()

    def chunk(tag, payload):
        return (struct.pack('>I', len(payload)) + tag + payload
                + struct.pack('>I', zlib.crc32(tag + payload) & 0xFFFFFFFF))

    raw = bytearray()
    stride = w * 4
    src = bytes(rgba)
    for y in range(h):
        raw.append(0)                                   # filter type 0
        raw += src[y * stride:(y + 1) * stride]
    return (PNG_SIG
            + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes(raw), 6))
            + chunk(b'IEND', b''))


# ── DXT (BC1/2/3) 解码 ────────────────────────────────────────────────────

def _c565(v):
    r = (v >> 11) & 0x1F
    g = (v >> 5) & 0x3F
    b = v & 0x1F
    return (r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2)


def _dxt_rows(data, w, h, fmt):
    """解 DXT1/3/5 的**一行块**版本, 返回 (RGBA 字节, 宽度, 高度)。纯 Python 兜底用。"""
    bw = (w + 3) // 4
    bh = (h + 3) // 4
    need = bw * bh * (8 if fmt == 'dxt1' else 16)
    if len(data) < need:
        return None
    out = bytearray(w * h * 4)
    p = 0
    for by in range(bh):
        for bx in range(bw):
            if fmt == 'dxt1':
                blk = data[p:p + 8]
                p += 8
                a_bytes = None
            else:
                blk = data[p:p + 16]
                p += 16
                a_bytes = None
            if fmt == 'dxt3':
                al = int.from_bytes(blk[:8], 'little')
            elif fmt == 'dxt5':
                a0, a1 = blk[0], blk[1]
                bits = int.from_bytes(blk[2:8], 'little')
            c0, c1, idx = struct.unpack('<HHI', blk[8:16] if fmt != 'dxt1' else blk)
            rgb = [_c565(c0), _c565(c1)]
            if c0 > c1:
                rgb.append(tuple((2 * rgb[0][i] + rgb[1][i]) // 3 for i in range(3)))
                rgb.append(tuple((rgb[0][i] + 2 * rgb[1][i]) // 3 for i in range(3)))
                opaque3 = True
            else:
                rgb.append(tuple((rgb[0][i] + rgb[1][i]) // 2 for i in range(3)))
                rgb.append((0, 0, 0))
                opaque3 = False
            for j in range(16):
                x = bx * 4 + (j % 4)
                y = by * 4 + (j // 4)
                if x >= w or y >= h:
                    continue
                k = (idx >> (2 * j)) & 3
                r, g, b = rgb[k]
                if fmt == 'dxt3':
                    a = ((al >> (4 * j)) & 0xF) * 17
                elif fmt == 'dxt5':
                    code = (bits >> (3 * j)) & 7
                    if code == 0:
                        a = a0
                    elif code == 1:
                        a = a1
                    elif a0 > a1:
                        a = ((8 - code) * a0 + (code - 1) * a1) // 7
                    else:
                        if code == 6:
                            a = 0
                        elif code == 7:
                            a = 255
                        else:
                            a = ((6 - code) * a0 + (code - 1) * a1) // 5
                else:
                    a = 0 if (k == 3 and not opaque3) else 255
                o = (y * w + x) * 4
                out[o] = r
                out[o + 1] = g
                out[o + 2] = b
                out[o + 3] = a
    return bytes(out), w, h


def _dxt_np(data, w, h, fmt, opaque=False):
    """numpy 版 DXT 解码（快路径）"""
    bw, bh = (w + 3) // 4, (h + 3) // 4
    blk_size = 8 if fmt == 'dxt1' else 16
    need = bw * bh * blk_size
    if len(data) < need:
        return None
    b = _np.frombuffer(data[:need], dtype=_np.uint8).reshape(bh, bw, blk_size)
    cb = b[:, :, :8] if fmt == 'dxt1' else b[:, :, blk_size - 8:]

    c0 = cb[:, :, 0].astype(_np.uint16) | (cb[:, :, 1].astype(_np.uint16) << 8)
    c1 = cb[:, :, 2].astype(_np.uint16) | (cb[:, :, 3].astype(_np.uint16) << 8)
    idx = (cb[:, :, 4].astype(_np.uint32)
           | (cb[:, :, 5].astype(_np.uint32) << 8)
           | (cb[:, :, 6].astype(_np.uint32) << 16)
           | (cb[:, :, 7].astype(_np.uint32) << 24))

    def expand(c):
        r = ((c >> 11) & 0x1F).astype(_np.int16)
        g = ((c >> 5) & 0x3F).astype(_np.int16)
        bl = (c & 0x1F).astype(_np.int16)
        return _np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (bl << 3) | (bl >> 2)], -1)

    e0, e1 = expand(c0), expand(c1)
    four = (c0 > c1)
    e2 = _np.where(four[..., None], (2 * e0 + e1) // 3, (e0 + e1) // 2)
    e3 = _np.where(four[..., None], (e0 + 2 * e1) // 3, _np.zeros_like(e0))
    cols = _np.stack([e0, e1, e2, e3], axis=2)                  # (bh,bw,4,3)

    # 16 个 2bit 码 → (bh,bw,4,4): 每块 4x4 像素, 行优先
    codes = _np.stack([(idx >> (2 * j)) & 3 for j in range(16)], -1).reshape(bh, bw, 4, 4)
    rgb = _np.take(cols, codes, axis=2)                         # (bh,bw,4,4,3)
    rgb = _np.transpose(rgb, (0, 2, 1, 3, 4)).reshape(bh * 4, bw * 4, 3)

    if fmt == 'dxt1':
        a = _np.where((codes == 3) & (~four[..., None]), 0, 255).astype(_np.uint8)
    elif fmt == 'dxt3':
        ab = b[:, :, :8].astype(_np.uint64)
        al = _np.zeros(bh * bw, dtype=_np.uint64)
        al = (ab[:, :, 0] | (ab[:, :, 1] << _np.uint64(8)) | (ab[:, :, 2] << _np.uint64(16))
              | (ab[:, :, 3] << _np.uint64(24)) | (ab[:, :, 4] << _np.uint64(32))
              | (ab[:, :, 5] << _np.uint64(40)) | (ab[:, :, 6] << _np.uint64(48))
              | (ab[:, :, 7] << _np.uint64(56)))
        a = ((al[..., None] >> (4 * _np.arange(16, dtype=_np.uint64))) & 15).astype(_np.uint8) * 17
        a = a.reshape(bh, bw, 4, 4)
    else:                                                        # dxt5
        a0 = b[:, :, 0].astype(_np.int32)
        a1 = b[:, :, 1].astype(_np.int32)
        bb = b[:, :, 2:8].astype(_np.uint64)
        bits = (bb[:, :, 0] | (bb[:, :, 1] << _np.uint64(8)) | (bb[:, :, 2] << _np.uint64(16))
                | (bb[:, :, 3] << _np.uint64(24)) | (bb[:, :, 4] << _np.uint64(32))
                | (bb[:, :, 5] << _np.uint64(40)))
        code = ((bits[..., None] >> (3 * _np.arange(16, dtype=_np.uint64))) & 7).astype(_np.int32)
        aa0, aa1 = a0[..., None, None], a1[..., None, None]
        pos = ((8 - code) * aa0 + (code - 1) * aa1) // 7
        neg = _np.where(code == 6, 0, _np.where(code == 7, 255, ((6 - code) * aa0 + (code - 1) * aa1) // 5))
        av = _np.where(code == 0, aa0, _np.where(code == 1, aa1, _np.where(aa0 > aa1, pos, neg)))
        a = _np.clip(av, 0, 255).astype(_np.uint8).reshape(bh, bw, 4, 4)

    a = _np.transpose(a, (0, 2, 1, 3)).reshape(bh * 4, bw * 4)
    if opaque:
        a = _np.full_like(a, 255)
    rgb = rgb[:h, :w].astype(_np.uint8)
    a = a[:h, :w]
    return _np.dstack([rgb, a]).tobytes(), w, h


def _dxt(data, w, h, fmt, opaque=False):
    if w < 4 or h < 4:
        return None
    if _np is not None:
        try:
            return _dxt_np(data, w, h, fmt, opaque)
        except Exception:                                   # noqa: BLE001
            pass
    got = _dxt_rows(data, w, h, fmt)
    if got and opaque:
        buf = bytearray(got[0])
        buf[3::4] = b'\xff' * (len(buf) // 4)
        got = (bytes(buf), got[1], got[2])
    return got


def _noise_score(rgba, w, h):
    """图糊不糊: 正确解码的贴图相邻像素差很小, 解错格式会满屏噪点。"""
    if _np is not None:
        a = _np.frombuffer(rgba[:w * h * 4], dtype=_np.uint8).reshape(h, w, 4)[:, :, :3].astype(_np.int16)
        if w < 3:
            return 255.0
        return float(_np.abs(a[:, 1:] - a[:, :-1]).mean())
    step = max(1, w // 200)
    tot = cnt = 0
    for y in range(0, h, 7):
        base = y * w * 4
        for x in range(0, w - step, step):
            o1, o2 = base + x * 4, base + (x + step) * 4
            tot += abs(rgba[o1] - rgba[o2]) + abs(rgba[o1 + 1] - rgba[o2 + 1]) + abs(rgba[o1 + 2] - rgba[o2 + 2])
            cnt += 3
    return tot / max(1, cnt)


def _blank_score(rgba, w, h):
    """是不是空图(全透明/纯色)"""
    if _np is not None:
        a = _np.frombuffer(rgba[:w * h * 4], dtype=_np.uint8).reshape(h, w, 4)
        return float(a[:, :, 3].mean()), float(a[:, :, :3].std())
    step = max(1, (w * h) // 4000)
    n = al = 0
    vals = []
    for i in range(0, w * h, step):
        o = i * 4
        al += rgba[o + 3]
        vals.append(rgba[o])
        n += 1
    mean = sum(vals) / max(1, len(vals))
    var = sum((v - mean) ** 2 for v in vals) / max(1, len(vals))
    return al / max(1, n), var ** 0.5


def _all_embedded(data):
    """找出所有内嵌的 PNG/JPEG: [(w,h,kind,start)]

    **必须用 PIL 复核**: DXT 载荷里会偶然出现 ff d8 ff 之类的假魔数, 只看签名会挑出
    一个 10414x27390 的"图"然后打不开。没装 Pillow 时退化成只看签名。
    """
    found = []
    for sig, kind, step in ((PNG_SIG, 'png', 8), (JPG_SIG, 'jpg', 3)):
        i = 0
        while True:
            i = data.find(sig, i)
            if i < 0:
                break
            if _Image is not None:
                import io as _io
                try:
                    im = _Image.open(_io.BytesIO(data[i:]))
                    im.load()
                    if im.width >= 64 and im.height >= 64:
                        found.append((im.width, im.height, kind, i))
                except Exception:                           # noqa: BLE001
                    pass                                    # 假魔数, 丢掉
            else:
                w, h = (_png_size(data[i:i + 24]) if kind == 'png' else _jpg_size(data[i:]))
                if w >= 64 and h >= 64:
                    found.append((w, h, kind, i))
            i += step
    found.sort(key=lambda t: -(t[0] * t[1]))
    dedup, seen = [], set()
    for w, h, kind, start in found:
        if (w, h) in seen:
            continue
        seen.add((w, h))
        dedup.append((w, h, kind, start))
    return dedup


def _load_embedded(data, start, kind):
    if _Image is None:
        return None
    import io
    try:
        im = _Image.open(io.BytesIO(data[start:])).convert('RGBA')
        return im.tobytes(), im.width, im.height
    except Exception:                                       # noqa: BLE001
        return None


def _dxt_strip(data, w, h, fmt, block_rows=6, row0=0, opaque=False):
    """解其中几**条块行** —— 快速判断"这个起点/格式/尺寸对不对", 别为打分全解一遍。

    块行是连续存放的, 所以切一段就是一张 w x (rows*4) 的窄图。row0 取中间时,
    尺寸猜错的候选会在中段糊成噪点, 一眼就能挑出来。
    """
    bw = (w + 3) // 4
    bh = (h + 3) // 4
    per = 8 if fmt == 'dxt1' else 16
    rows = max(1, min(block_rows, bh))
    r0 = max(0, min(row0, bh - rows))
    begin = r0 * bw * per
    need = rows * bw * per
    if len(data) < begin + need:
        return None
    return _dxt(data[begin:begin + need], w, rows * 4, fmt, opaque)


def _lz4_block(src, dst_size):
    """裸 LZ4 块解压（WE 用的是块格式, 没有 frame 头, 目标长度得由头部给）"""
    out = bytearray()
    i, n = 0, len(src)
    while i < n and len(out) < dst_size:
        token = src[i]
        i += 1
        lit = token >> 4
        if lit == 15:
            while i < n:
                b = src[i]
                i += 1
                lit += b
                if b != 255:
                    break
        if lit:
            out += src[i:i + lit]
            i += lit
        if i + 2 > n:
            break
        off = src[i] | (src[i + 1] << 8)
        i += 2
        if off == 0 or off > len(out):
            return None
        m = token & 15
        if m == 15:
            while i < n:
                b = src[i]
                i += 1
                m += b
                if b != 255:
                    break
        m += 4
        s = len(out) - off
        if off >= m:
            out += out[s:s + m]
        else:
            for k in range(m):
                out.append(out[s + k])
    if len(out) < dst_size:
        return None
    return bytes(out[:dst_size])


def _tex_head(data):
    """读 TEXV0005/TEXI0001 头: 两个魔数都是**含结尾 NUL 的 9 字节**, 按 8 字节读会全错位。

    返回 {'fmt','tex_w','tex_h','img_w','img_h','blk','arrays'}
    """
    if data[:9] != b'TEXV0005\x00' or data[9:18] != b'TEXI0001\x00':
        return None
    num = lambda off: struct.unpack('<I', data[off:off + 4])[0]        # noqa: E731
    out = {'fmt': num(18), 'flags': num(22)}
    out['tex_w'], out['tex_h'] = num(26), num(30)          # 每个字段占 4 字节, 不是紧凑 2H
    out['img_w'], out['img_h'] = num(34), num(38)
    blk = None
    for tag in (b'TEXB0003\x00', b'TEXB0004\x00'):
        k = data.find(tag)
        if k >= 0:
            blk = tag.decode('ascii').rstrip('\x00')
            count = struct.unpack('<I', data[k + 9:k + 13])[0]
            n = 7 if blk == 'TEXB0003' else 8
            arrays = list(struct.unpack('<%dI' % n, data[k + 13:k + 13 + 4 * n]))
            out['blk'] = blk
            out['start'] = k + 9 + 4 + 4 * n                            # 载荷起点
            out['arrays'] = arrays
            return out
    return None


def decode_tex(data, want_w=1920):
    """把一条 .tex 解成像素: {'w','h','rgba','fmt','via'}

    fmt=0 → 载荷就是 PNG/JPEG 文件串（mip0 在前, 取最大那张）
    fmt=4 → LZ4 块 + 16 字节/块 DXT5; fmt=8 → LZ4 + 2Bpp; fmt=9 → LZ4 + 1Bpp
    """
    data = bytes(data)
    hd = _tex_head(data)
    if hd:
        fmt = hd['fmt']
        if fmt == 0:
            emb = _all_embedded(data)
            if emb:
                w, h, kind, start = emb[0]
                got = _load_embedded(data, start, kind)
                if got:
                    rgba, w, h = got
                    return {'w': w, 'h': h, 'rgba': rgba, 'fmt': kind,
                            'via': '%s 内嵌图（%d 级里的最大一级）' % (kind.upper(), len(emb))}
                return {'w': w, 'h': h, 'rgba': b'', 'fmt': kind,
                        'via': '%s 内嵌图（无 Pillow 不解码）' % kind.upper()}
        elif fmt in (4, 8, 9):
            arr = hd['arrays']
            packed, unpacked = arr[-1], arr[-2]
            start = hd['start']
            w, h = hd['tex_w'], hd['tex_h']
            if not (w and h):                               # 头部没写就退回数组里那对
                w, h = (arr[3], arr[4]) if hd['blk'] == 'TEXB0004' else (arr[2], arr[3])
            if packed and unpacked and 0 < packed <= len(data) - start:
                raw = _lz4_block(data[start:start + packed], unpacked)
                if raw and w >= 4 and h >= 4:
                    if fmt == 4:
                        got = _dxt_strip_scale(raw, w, h, want_w)
                        if got:
                            rgba, ow, oh = got
                            via = 'LZ4 + DXT5 原图 %dx%d' % (w, h)
                            if (ow, oh) != (w, h):
                                via += '（已缩到 %dx%d）' % (ow, oh)
                            return {'w': ow, 'h': oh, 'orig_w': w, 'orig_h': h,
                                    'rgba': rgba, 'fmt': 'lz4+dxt5', 'via': via}
                    else:
                        per = 2 if fmt == 8 else 1
                        if len(raw) >= w * h * per:
                            if _np is not None:
                                a = _np.frombuffer(raw[:w * h * per], dtype=_np.uint8).reshape(h, w, per)
                                rgba = _np.dstack([a[:, :, 0], a[:, :, 0], a[:, :, 0],
                                                   a[:, :, 1] if per == 2 else _np.full((h, w), 255, _np.uint8)])
                            else:
                                out = bytearray(w * h * 4)
                                for i in range(w * h):
                                    v = raw[i * per]
                                    o = i * 4
                                    out[o] = out[o + 1] = out[o + 2] = v
                                    out[o + 3] = raw[i * per + 1] if per == 2 else 255
                                rgba = out
                            return {'w': w, 'h': h, 'rgba': bytes(rgba), 'fmt': 'lz4+%dbpp' % (per * 8),
                                    'via': 'LZ4 + %d 字节/像素 %dx%d' % (per, w, h)}

    # 兜底: 没吃透的版本拿签名/尺寸慢慢试（老包 fmt=12/21 之类）。大包不试 —— 试一小时都不一定对,
    # 不如老老实实用预览图。
    if len(data) > 12 * 1024 * 1024:
        return {'w': 0, 'h': 0, 'rgba': b'', 'fmt': '', 'via': '版本没吃透且包太大, 跳过（用预览图）'}
    emb = _all_embedded(data)
    if emb:
        w, h, kind, start = emb[0]
        got = _load_embedded(data, start, kind)
        if got:
            rgba, w, h = got
            return {'w': w, 'h': h, 'rgba': rgba, 'fmt': kind,
                    'via': '%s 内嵌图（%d 级里的最大一级）' % (kind.upper(), len(emb))}
    return _decode_tex_guess(data)


def _decode_tex_guess(data):
    """兜底路径: 老版本包的头部吃不准, 就拿签名/尺寸慢慢试 DXT（有窄条打分兜着）"""
    # 没有现成图片: 按 DXT 解。头部字段偏移在不同版本里不老实, 所以起点和宽高一起试,
    # 先用窄条快速打分, 选中最靠谱的一组再全图解码。
    tw, th = _tex_dims(data)
    ratio_guess = (tw / th) if th else 1.6
    starts = [44]
    for extra in (48, 52, 56, 64, 72, 96):
        starts.append(extra)
    cands = []
    for mips in (1.0, 1.34):
        for per_div, fmt in ((8.0, 'dxt1'), (16.0, 'dxt5'), (16.0, 'dxt3')):
            px = (len(data) - 44) / (per_div / 16.0) / mips
            if px < 640 * 360 or px > 40_000_000:
                continue
            w0 = int((px * ratio_guess) ** 0.5)
            for w1 in (w0, w0 * 2, w0 // 2):
                w1 = (w1 // 4) * 4
                if not (640 <= w1 <= 8192):
                    continue
                h1 = max(4, int(round(w1 / ratio_guess)) // 4 * 4)
                if 360 <= h1 <= 8192 and w1 * h1 <= 40_000_000:
                    cands.append((w1, h1, fmt, 0))
    if 640 <= tw <= 8192 and 360 <= th <= 8192:
        cands.append((tw, th, 'dxt1', 3))
        cands.append((tw, th, 'dxt5', 3))

    seen, probes = set(), []
    for w, h, fmt, pri in cands:
        if (w, h, fmt) in seen:
            continue
        seen.add((w, h, fmt))
        for start in starts[:3] if pri else starts:
            probes.append((start, w, h, fmt))
    probes.sort(key=lambda p: -p[1] * p[2])                 # 大图优先, 先试出最像样的

    best = None
    for start, w, h, fmt in probes[:24]:
        noises = []
        for row0 in (0, max(0, ((h + 3) // 4) // 2 - 3)):    # 顶部 + 正中各取一条
            strip = _dxt_strip(data[start:], w, h, fmt, 6, row0)
            if not strip:
                noises = None
                break
            srgba, sw, sh = strip
            alpha, std = _blank_score(srgba, sw, sh)
            if std < 1.5:
                noises = None
                break
            noises.append(_noise_score(srgba, sw, sh))
        if not noises:
            continue
        noise = max(noises)                                  # 最差的那条说了算
        sc = -noise + min(w, 8192) / 512.0
        if best is None or sc > best[0]:
            best = (sc, start, w, h, fmt, noise)

    if best:
        sc, start, w, h, fmt, noise = best
        got = _dxt(data[start:], w, h, fmt)
        if got:
            rgba, w, h = got
            alpha, std = _blank_score(rgba, w, h)
            if alpha >= 4 and std >= 1.0:
                return {'w': w, 'h': h, 'rgba': rgba, 'fmt': fmt, 'noise': noise, 'start': start,
                        'via': 'DXT 解码 %dx%d（载荷 @%d, 噪点 %.1f）' % (w, h, start, noise)}
    return {'w': 0, 'h': 0, 'rgba': b'', 'fmt': '', 'via': '解不出来'}


# ── 挑背景 ────────────────────────────────────────────────────────────────

def _dxt_strip_scale(raw, w, h, want_w, rows=64):
    """大图按块行条带解 DXT, 每条立刻缩小再拼起来。

    8K 直接整张解会瞬时吃几百 MB（int32 调色板中间数组 + 全尺寸 RGBA），
    条带+缩放能把峰值压到十几 MB —— 设置页一次可能连着处理好几个包, 这个很有必要。
    没装 Pillow 就退回整张解。
    """
    if _Image is None or w * h <= 4_000_000 or want_w <= 0 or w <= want_w * 1.2:
        got = _dxt(raw, w, h, 'dxt5', opaque=True)       # fmt=4 的 alpha 是细节通道, 不是透明度
        return (got[0], got[1], got[2]) if got else None
    import io
    scale = float(want_w) / float(w)
    ow, oh = max(4, int(round(w * scale))), max(4, int(round(h * scale)))
    canvas = _Image.new('RGBA', (ow, oh))
    bh = (h + 3) // 4
    for r0 in range(0, bh, rows):
        strip = _dxt_strip(raw, w, h, 'dxt5', rows, r0, opaque=True)
        if not strip:
            return None
        srgba, sw, sh = strip
        im = _Image.frombytes('RGBA', (sw, sh), srgba)
        y0 = int(round(r0 * 4 * scale))
        nh = max(1, int(round(sh * scale)))
        canvas.paste(im.resize((ow, nh), _Image.LANCZOS), (0, min(y0, max(0, oh - 1))))
    buf = io.BytesIO()
    if canvas.mode != 'RGBA':
        canvas = canvas.convert('RGBA')
    return canvas.tobytes(), ow, oh


def _name_score(name):
    """名字打分: 遮罩/粒子/材质一律打入冷宫, 背景类词加权"""
    low = name.lower()
    if any(bad in low for bad in _BAD_NAME):
        return -100
    s = 5.0 if low.endswith('.tex') else 0.0
    if any(k in low for k in ('bg', 'background', 'wallpaper')):
        s += 60                                             # 明确叫背景的, 优先
    for good in _GOOD_NAME:
        if good in low and good not in ('bg', 'background', 'wallpaper'):
            s += 25
    for soft in ('daymap', 'map', 'specular', 'spec_', 'cloud', 'skybox'):
        if soft in low:
            s -= 15                                         # 是材质贴图, 不是整张画面
    return s


def best_background(pkg_path, want_w=1920):
    """从包里挑一张最适合当桌面背景的原图, 返回 {'name','w','h','png','fmt','via','score','reasons'}"""
    reasons = []
    try:
        ents = _read(pkg_path)['entries']
    except Exception as err:                                # noqa: BLE001
        return {'error': str(err), 'reasons': ['包读不了']}
    tex = [e for e in ents if e['name'].lower().endswith(('.tex', '.png', '.jpg', '.jpeg', '.dds'))]
    tex = [e for e in tex if e['size'] <= 24 * 1024 * 1024]      # 几十兆的多半是云层/图层合集
    if not tex:
        return None
    tex.sort(key=lambda e: -e['size'])
    best = None
    soft = None                                             # 比例不像桌面, 但实在没别的就用它
    for e in tex[:12]:
        ns = _name_score(e['name'])
        if ns <= -40:
            reasons.append('跳过 %s（名字像遮罩/粒子）' % e['name'].split('/')[-1])
            continue
        try:
            raw = extract(pkg_path, e['name'])
            got = decode_tex(raw)
        except Exception as err:                            # noqa: BLE001
            reasons.append('跳过 %s（%s）' % (e['name'].split('/')[-1], err))
            continue
        w, h = got.get('w') or 0, got.get('h') or 0
        if w < 640 or h < 360:
            reasons.append('跳过 %s（%dx%d 太小）' % (e['name'].split('/')[-1], w, h))
            continue
        if not got.get('rgba'):
            reasons.append('跳过 %s（解不出像素）' % e['name'].split('/')[-1])
            continue
        alpha, std = _blank_score(got['rgba'], w, h)
        if alpha < 4 or std < 1.0:
            reasons.append('跳过 %s（空图/纯色）' % e['name'].split('/')[-1])
            continue
        noise = _noise_score(got['rgba'], w, h)
        score = min(w, 8192) / 256.0 + min(h, 8192) / 512.0 + ns - noise
        ratio = w / float(h or 1)
        if ratio < 0.9 or ratio > 3.2:
            if soft is None or score > soft[0]:
                soft = (score, e, got, noise, reasons[:])
            reasons.append('跳过 %s（比例 %.2f 不像桌面）' % (e['name'].split('/')[-1], ratio))
            continue
        if best is None or score > best[0]:
            best = (score, e, got, noise, reasons[:])
    if best is None and soft is not None:
        best = soft
        reasons = soft[4] + ['没有桌面比例的贴图, 退而用 %s（比例 %.2f）' % (
            soft[1]['name'].split('/')[-1], soft[2]['w'] / float(soft[2]['h'] or 1))]
    if not best:
        return {'error': '没有可用贴图', 'reasons': reasons or ['包里没有贴图']}
    score, e, got, noise, why = best
    w, h = got['w'], got['h']
    png = _png_encode(got['rgba'], w, h)
    why = why + ['选它: %s（%dx%d，%s，噪点评分 %.1f，得分 %.0f）' % (e['name'], w, h, got['via'], noise, score)]
    if w < want_w:
        why.append('注意: 最宽只有 %dpx, 没到 %dpx' % (w, want_w))
    return {'name': e['name'], 'w': w, 'h': h, 'png': png, 'fmt': got['fmt'],
            'via': got['via'], 'score': score, 'reasons': why,
            'bytes': len(png)}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 1
    pkg = argv[0]
    out_dir = '.'
    if '--out' in argv:
        out_dir = argv[argv.index('--out') + 1]
    ents = list_entries(pkg)
    print('包: %s  条目 %d 个' % (pkg, len(ents)))
    for e in ents[:20]:
        print('   %-58s %9d 字节' % (e['name'][:58], e['size']))
    got = best_background(pkg)
    if not got or got.get('error'):
        print('挑图失败: %s' % ((got or {}).get('error'),))
        for r in (got or {}).get('reasons', []):
            print('   ', r)
        return 2
    os.makedirs(out_dir, exist_ok=True)
    name = os.path.splitext(os.path.basename(pkg))[0] + '-' + os.path.basename(os.path.dirname(pkg)) + '.png'
    dest = os.path.join(out_dir, name)
    with open(dest, 'wb') as fh:
        fh.write(got['png'])
    print('选出: %s  %dx%d  %s' % (got['name'], got['w'], got['h'], got['via']))
    print('写出: %s  (%.1f KB)' % (dest, len(got['png']) / 1024))
    for r in got['reasons']:
        print('   ', r)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
