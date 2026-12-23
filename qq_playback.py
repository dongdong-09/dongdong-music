# -*- coding: utf-8 -*-
"""QQ 音乐登录态的原生点播适配器（只在内存中持有票据）。

职责严格限制在取流：
  * 用账号已有的 QQ 音乐刷新凭据向官方 LoginServer 续期；
  * 用续期后的票据读取曲目权威媒体标识、各档真实文件字节数；
  * 用续期后的票据走官方签名 Vkey 接口，只在拿到非空链接且经 Range
    验证为完整文件时放行；
  * 失败只返回固定的错误类别，不返回上游正文、票据、链接或带签名的请求。

它不参加会员身份展示，不判断账号“应不应该”有权益，也不伪造播放授权。
搜索、歌词和已发布的普通音质链仍由现有 go-music-lib 适配器负责。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from Crypto.Cipher import AES


# 续期必须走音乐登录态自己的 LoginServer，而不是授权码兑换的 QQLogin。
# 后者也会返回 Q_H_L_ 票，但换来的票过不了播放授权（104009/10006）。
WEB_RENEW_URL = 'https://u.y.qq.com/cgi-bin/musicu.fcg'
SIGNED_URL = 'https://u.y.qq.com/cgi-bin/musics.fcg'
CGI_URL = 'https://u6.y.qq.com/cgi-bin/musics.fcg'
STREAM_FALLBACK_BASE = 'https://ws.stream.qqmusic.qq.com/'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
HEADERS = {'User-Agent': UA, 'Referer': 'https://y.qq.com/', 'Origin': 'https://y.qq.com'}
AUTH_CODES = frozenset((1000, 2000, 2001, 10004, 104009))
REJECT_BACKOFF = 30.0

# 新版官方网页把取流请求放进 ag-1 通道：请求是随机的 AES-128-GCM nonce，
# 响应则是同长度的固定协议流掩码。下面只含公开线协议的掩码，不含任何账号、
# 响应明文、票据或授权链接；掩码长度覆盖一次四档取流及受控错误响应。
_CGI_GCM_KEY = bytes.fromhex('bd305f10d0ff74b6ef54dab835b5e1cf')
_CGI_RESPONSE_MASK = base64.b64decode('''
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6L
HzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qB
ej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwps
TX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4r
b0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6b
LwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpc
nQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzpcnQ4rb0qBej+M
HV6bLwpsTX6LHzpcnQ4rb0qBej+MHV6bLwpsTX6LHzo=
''')

# 官方网页签发的 Q_H_L_ 票据与同批浏览器 Cookie 绑定。只向签名音乐接口
# 回传 QQ 自己写入的会话字段，不把任意调用方字段塞进 Cookie 请求头。
_WIRE_COOKIE_NAMES = (
    'uin', 'qqmusic_uin', 'wxuin', 'p_uin', 'login_type', 'tmeLoginType',
    'qm_keyst', 'qqmusic_key', 'music_key', 'musickey', 'wxskey',
    'p_skey', 'skey', 'qsid', 'music_ignore_pskey',
    'psrf_qqopenid', 'psrf_qqunionid', 'psrf_qqaccess_token',
    'psrf_qqrefresh_token', 'psrf_musickey_createtime',
    'psrf_access_token_expiresAt', 'euin', 'qlogin_uid',
    'wxopenid', 'wxunionid', 'wxrefresh_token',
    'pgv_pvid', 'pgv_info', 'fqm_pvqid', 'fqm_sessionid',
    '_tme_did', '_tme_cid', 'ts_last', 'ts_uid',
)


@dataclass(frozen=True)
class Tier:
    prefix: str
    ext: str
    size_key: str
    code: str
    label: str
    bitrate_kbps: int


# 由高到低；不根据扩展名倒推已经拿到的授权，报告的是最终通过校验的那一档。
TIERS = (
    Tier('RS01', 'flac', 'size_hires', 'flac24bit', 'Hi-Res FLAC', 0),
    Tier('F000', 'flac', 'size_flac', 'flac', '无损 FLAC', 0),
    Tier('M800', 'mp3', 'size_320mp3', '320k', '高品质 320K', 320),
    Tier('M500', 'mp3', 'size_128mp3', '128k', '标准 128K', 128),
)


class PlaybackFailure(Exception):
    """内部错误类别；str() 也不得包含上游自由文本或凭据。"""

    def __init__(self, category, node=None, item_result=None, granted=0, tier=None):
        super().__init__(category)
        self.category = category
        self.node = node if isinstance(node, int) else None
        self.item_result = item_result if isinstance(item_result, int) else None
        self.granted = int(granted or 0)
        self.tier = tier or ''


def sign_payload(text):
    """QQ 音乐 Web 请求的公开 zzc 摘要协议。

    算法与 Apache-2.0 的 TuneFree/RustMusic 互操作实现一致；下面的测试向量
    是公开线协议向量，和本项目登录凭据无关。
    """
    digest = hashlib.sha1(text.encode('utf-8')).digest()
    upper_hex = digest.hex().upper()
    mask = bytes((89, 39, 179, 150, 218, 82, 58, 252, 177, 52, 186, 123,
                  120, 64, 242, 133, 143, 161, 121, 179))
    encoded = base64.b64encode(bytes(a ^ b for a, b in zip(digest, mask))).decode('ascii')
    encoded = ''.join(ch for ch in encoded if ch not in '/\\+=')
    first = ''.join(upper_hex[i] for i in (23, 14, 6, 36, 16, 7, 19))
    second = ''.join(upper_hex[i] for i in (16, 1, 32, 12, 19, 27, 8, 5))
    return ('zzc' + first + encoded + second).lower()


def hash33(token):
    """QQ Web 的 g_tk（不是密码学签名，也不能单独授权取流）。"""
    value = 5381
    for ch in str(token or ''):
        value = ((value << 5) + value + ord(ch)) & 0x7fffffff
    return value


def _int(value):
    try:
        if isinstance(value, bool):
            return 0
        number = int(value)
        return number if 0 <= number <= 9_000_000_000_000_000 else 0
    except Exception:
        return 0


def _code(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _safe_value(value, limit=2048):
    if not isinstance(value, str):
        return ''
    if not value or len(value) > limit or any(ch in value for ch in '\r\n;\x00'):
        return ''
    return value


def _valid_mid(value):
    return isinstance(value, str) and 1 <= len(value) <= 128 and value.isascii() and value.isalnum()


def _human_size(size):
    try:
        size = int(size or 0)
    except Exception:
        size = 0
    if size >= 1024 * 1024:
        return f'{size / (1024 * 1024):.2f} MB'
    return f'{max(0, size) // 1024} KB'


def _error_category(node, item_result=None, granted=0):
    if node in AUTH_CODES:
        return 'credential_rejected'
    if node == 104003:
        return 'quality_not_granted'
    if item_result == 104003:
        return 'quality_not_granted'
    if node not in (None, 0):
        return 'upstream_refused'
    if granted:
        return 'incomplete_stream'
    return 'no_grant'


# 稳定、面向用户的类别说明。具体上游 msg 不展示，避免带出出口信息或诊断细节。
FAILURE_TEXT = {
    'credential_missing': 'QQ 音乐登录信息不完整，请重新登录后再试会员音质',
    'credential_rejected': 'QQ 音乐播放服务未接受当前登录票据，请重新登录后再试会员音质',
    'credential_refresh_failed': 'QQ 音乐登录票据续期失败，已改用普通音源回退',
    'quality_not_granted': '当前账号没有这首歌所选音质的播放授权，已尝试其他可用音质或音源',
    'no_grant': 'QQ 音乐没有返回这首歌的完整播放授权，已尝试其他可用音质或音源',
    'incomplete_stream': '平台只返回了试听或长度不符的音频，未当作会员音质播放',
    'stream_not_seekable': '平台没有返回可按范围读取的完整音频，未当作会员音质播放',
    'metadata_missing': '无法确认这首歌可用的完整音质档位',
    'protocol_changed': 'QQ 音乐取流响应格式有变化，已保留普通音源回退',
    'upstream_refused': 'QQ 音乐暂时拒绝这次取流，已保留普通音源回退',
    'transport_failed': 'QQ 音乐取流网络暂时不可用，已保留普通音源回退',
}


def failure_text(category):
    return FAILURE_TEXT.get(category, '所选会员音质暂时不可用，已保留普通音源回退')


class QQMusicPlayback:
    """一个有界内存缓存的原生取流客户端；不写磁盘、不读取浏览器。"""

    def __init__(self, *, clock=None, transport=None, allowed_stream_hosts=None, on_renew=None):
        self._clock = clock or time.time
        self._transport = transport or self._new_transport
        self._allowed_hosts = tuple(allowed_stream_hosts or ())
        # 可选持久化钩子；只在官方明确续期成功后收到旧/新 Cookie 快照。
        # 钩子不得 reset 本实例，异常也不能把已经成功的续期变成播放失败。
        self._on_renew = on_renew
        self._lock = threading.RLock()
        self._source_fingerprint = ''
        self._lineage_fingerprints = set()
        self._working = {}
        self._expires_at = 0.0
        self._rejected_until = 0.0
        self._rejected_category = ''
        self.renew_count = 0
        self.resolve_count = 0

    @staticmethod
    def _new_transport():
        import requests
        # 不使用 netscape cookie jar；每项请求自己带所需的短 Cookie，不串平台、不写文件。
        return requests.Session()

    def reset(self):
        """登录、退出、粘贴新 Cookie 或切换账号时清掉全部派生状态。"""
        with self._lock:
            self._source_fingerprint = ''
            self._lineage_fingerprints.clear()
            self._working = {}
            self._expires_at = 0.0
            self._rejected_until = 0.0
            self._rejected_category = ''

    @staticmethod
    def _identity(cookies):
        if not isinstance(cookies, dict):
            raise PlaybackFailure('credential_missing')
        uid = ''
        for key in ('uin', 'musicid'):
            raw = str(cookies.get(key) or '').strip()
            if raw.startswith('o'):
                raw = raw[1:]
            if raw.isdigit() and 5 <= len(raw) <= 24:
                uid = raw
                break
        if not uid:
            raise PlaybackFailure('credential_missing')
        token = _safe_value(cookies.get('qm_keyst')) or _safe_value(cookies.get('qqmusic_key'))
        if not token or len(token) < 16:
            raise PlaybackFailure('credential_missing')
        return uid, token

    @staticmethod
    def _fingerprint(uid, token):
        return hashlib.sha256((uid + '\0' + token).encode('utf-8')).hexdigest()

    @staticmethod
    def _wire_cookie(uid, token, cookies=None):
        """只向 QQ 官方签名接口回传当前会话自己的白名单 Cookie。

        新式 Q_H_L_ 播放票据需要同一官方会话的身份、刷新和设备字段配套；
        只发四个键会让取流接口拒绝整张票据。调用方任意键不转发，值里的
        控制字符/分号不允许破坏请求头。音频 CDN 探测绝不使用这份头部。
        """
        jar = dict(cookies) if isinstance(cookies, dict) else {}
        # 以本次实际使用的身份与票据为准，避免续期后仍发旧值。
        jar.update({'uin': uid, 'qqmusic_uin': uid, 'qm_keyst': token, 'qqmusic_key': token})
        parts = []
        for name in _WIRE_COOKIE_NAMES:
            value = _safe_value(str(jar.get(name) or ''))
            if value:
                parts.append(f'{name}={value}')
        return '; '.join(parts)

    @staticmethod
    def _device_guid(uid):
        # 十位十进制，同一登录稳定；仅作设备标识，不持有或代替任何授权。
        value = int.from_bytes(hashlib.md5(('DongDongMusic:qq:' + uid).encode('utf-8')).digest()[:8], 'big')
        return str(1_000_000_000 + value % 9_000_000_000)

    def _session(self):
        return self._transport()

    @staticmethod
    def _json(response):
        if getattr(response, 'status_code', 0) != 200:
            raise PlaybackFailure('transport_failed')
        try:
            value = response.json()
        except Exception:
            raise PlaybackFailure('protocol_changed') from None
        if not isinstance(value, dict):
            raise PlaybackFailure('protocol_changed')
        return value

    def _renew(self, base, uid, token, now):
        """用音乐账号的 refresh_token 走官方续期，生成当前可播放的新票据。

        QQConnectLogin.LoginServer/QQLogin 是授权码兑换；用刷新凭据误调它虽会
        返回一张 Q_H_L_ 票，却不能通过播放授权。音乐登录态的正式续期入口是
        music.login.LoginServer/Login，并需带数值型 tmeLoginType=2、当前
        musickey/openid/access_token 和 refresh_token。失败只留类别，仍允许
        用尚未过期的旧票尝试；绝不把错误应答里夹带的字段收进工作集。
        """
        session = self._session()
        openid = _safe_value(str(base.get('psrf_qqopenid') or ''))
        refresh_token = _safe_value(str(base.get('psrf_qqrefresh_token') or ''))
        access_token = _safe_value(str(base.get('psrf_qqaccess_token') or ''))
        if not (openid and refresh_token and access_token):
            raise PlaybackFailure('credential_refresh_failed')
        param = {
            'openid': openid,
            'access_token': access_token,
            'refresh_token': refresh_token,
            'expired_in': _int(base.get('psrf_access_token_expiresAt')),
            'musicid': _int(uid),
            'musickey': token,
            'refresh_key': '',
            'loginMode': 2,
        }
        body = {
            'comm': {'tmeLoginType': 2, 'g_tk': 5381, 'platform': 'yqq', 'ct': 24, 'cv': 0},
            'req': {'module': 'music.login.LoginServer', 'method': 'Login', 'param': param},
        }
        try:
            response = session.post(
                WEB_RENEW_URL, data=json.dumps(body, separators=(',', ':')).encode('utf-8'),
                headers={**HEADERS, 'Content-Type': 'application/x-www-form-urlencoded'},
                timeout=(5, 12), allow_redirects=False)
            value = self._json(response)
            block = value.get('req') if isinstance(value.get('req'), dict) else (
                value.get('req_0') if isinstance(value.get('req_0'), dict) else {})
            data = block.get('data') if isinstance(block.get('data'), dict) else {}
            new_token = data.get('musickey') if isinstance(data.get('musickey'), str) else ''
            top_code, node_code = _code(value.get('code')), _code(block.get('code'))
            if top_code != 0 or node_code != 0 or not _safe_value(new_token) or len(new_token) < 16:
                raise PlaybackFailure('credential_refresh_failed', node=node_code or top_code)
            updated = dict(base)
            updated['qm_keyst'] = new_token
            updated['qqmusic_key'] = new_token
            updated['musickey'] = new_token
            created = _int(data.get('musickeyCreateTime'))
            # 官方响应只用于更新播放相关票据，空值不回写；不把响应正文或 Cookie jar 保存。
            try:
                jar = getattr(response, 'cookies', None)
                if created == 0 and jar is not None:
                    created = _int(jar.get('psrf_musickey_createtime'))
                for name in ('qsid', 'p_skey', 'skey', 'music_ignore_pskey'):
                    fresh = _safe_value(jar.get(name)) if jar is not None else ''
                    if fresh:
                        updated[name] = fresh
                # 官方既可能在 data 里轮换 token，也可能只发 Set-Cookie；非空的新值优先。
                for data_key, name in (
                        ('refresh_token', 'psrf_qqrefresh_token'), ('access_token', 'psrf_qqaccess_token'),
                        ('unionid', 'psrf_qqunionid'), ('openid', 'psrf_qqopenid'),
                        ('encryptUin', 'euin')):
                    fresh = _safe_value(data.get(data_key))
                    if not fresh and jar is not None:
                        fresh = _safe_value(jar.get(name))
                    if fresh:
                        updated[name] = fresh
                expires = _int(data.get('expired_at'))
                if expires == 0 and jar is not None:
                    expires = _int(jar.get('psrf_access_token_expiresAt'))
                if expires > 0:
                    updated['psrf_access_token_expiresAt'] = str(expires)
            except Exception:
                pass
            if created > 0:
                updated['psrf_musickey_createtime'] = str(created)
            ttl = _int(data.get('keyExpiresIn')) or 3 * 24 * 3600
            self._working = updated
            self._expires_at = now + max(60.0, min(float(ttl) - 300.0, 3 * 24 * 3600.0))
            self.renew_count += 1
            if callable(self._on_renew):
                try:
                    safe_fresh = {key: value for key, value in updated.items()
                                  if key in _WIRE_COOKIE_NAMES or key == 'refresh_key'}
                    self._on_renew(dict(base), safe_fresh)
                except Exception:
                    pass
        except PlaybackFailure as err:
            if err.category not in ('credential_refresh_failed',):
                # 网络类续期失败不是“票据无效”，不拿它给账号下结论。
                raise PlaybackFailure('credential_refresh_failed', node=err.node) from None
            raise
        except Exception:
            raise PlaybackFailure('credential_refresh_failed') from None

    def _signed(self, uid, token, module, method, param, now, comm_overrides=None, cookies=None):
        comm = {'ct': 19, 'cv': 1859, 'format': 'json', 'uin': uid, 'authst': token,
                'tmeLoginType': 2, 'g_tk': hash33(token), 'g_tk_new_20200303': hash33(token),
                'qq': uid, 'qqmusic_key': token}
        if comm_overrides:
            comm.update(comm_overrides)
        payload = {'comm': comm, 'req': {'module': module, 'method': method, 'param': param}}
        body = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
        try:
            response = self._session().post(
                SIGNED_URL, params={'sign': sign_payload(body)}, data=body.encode('utf-8'),
                headers={**HEADERS, 'Content-Type': 'application/json',
                         'Cookie': self._wire_cookie(uid, token, cookies)}, timeout=(5, 15), allow_redirects=False)
        except PlaybackFailure:
            raise
        except Exception:
            raise PlaybackFailure('transport_failed') from None
        value = self._json(response)
        block = value.get('req') if isinstance(value.get('req'), dict) else {}
        data = block.get('data') if isinstance(block.get('data'), dict) else {}
        top_code, node_code, data_code = _code(value.get('code')), _code(block.get('code')), _code(data.get('code'))
        failed_code = node_code if node_code not in (None, 0) else (top_code if top_code not in (None, 0) else data_code)
        if failed_code not in (None, 0):
            raise PlaybackFailure(_error_category(failed_code), node=failed_code)
        if top_code != 0 or node_code != 0 or not data:
            raise PlaybackFailure('protocol_changed', node=failed_code)
        return data

    def _encrypted(self, uid, token, module, method, param, now, cookies=None):
        """经官方 ag-1 通道取流；明文正文使用 Web 的 AES-128-GCM 封装。

        新式 Q_H_L_ 登录态在旧明文 vkey 接口会被拒绝，实际网页播放走这里。
        请求签名与请求体来自同一段明文字节；音频 CDN 探测仍不带任何 Cookie。
        响应只交给调用方结构校验，错误不回显正文或链接。
        """
        comm = {
            'cv': 4747474, 'ct': 24, 'format': 'json',
            'inCharset': 'utf-8', 'outCharset': 'utf-8', 'notice': 0,
            'platform': 'yqq.json', 'needNewCode': 1,
            'uin': int(uid), 'g_tk_new_20200303': hash33(token), 'g_tk': hash33(token),
        }
        payload = {'comm': comm, 'req_1': {'module': module, 'method': method, 'param': param}}
        plain = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        nonce = os.urandom(12)
        encryptor = AES.new(_CGI_GCM_KEY, AES.MODE_GCM, nonce=nonce)
        ciphertext, tag = encryptor.encrypt_and_digest(plain)
        encoded = base64.b64encode(nonce + ciphertext + tag).decode('ascii')
        try:
            response = self._session().post(
                CGI_URL,
                params={'_': str(int(now * 1000)), 'encoding': 'ag-1',
                        'sign': sign_payload(plain.decode('utf-8'))},
                data=encoded.encode('ascii'),
                headers={**HEADERS, 'Content-Type': 'text/plain',
                         'Cookie': self._wire_cookie(uid, token, cookies),
                         'Accept-Encoding': 'identity'},
                timeout=(5, 15), allow_redirects=False)
        except PlaybackFailure:
            raise
        except Exception:
            raise PlaybackFailure('transport_failed') from None
        if getattr(response, 'status_code', 0) != 200:
            raise PlaybackFailure('transport_failed')
        raw = getattr(response, 'content', None)
        if not isinstance(raw, (bytes, bytearray)) or not raw or len(raw) > len(_CGI_RESPONSE_MASK):
            raise PlaybackFailure('protocol_changed')
        try:
            clear = bytes(a ^ b for a, b in zip(raw, _CGI_RESPONSE_MASK))
            value = json.loads(clear.decode('utf-8'))
        except Exception:
            raise PlaybackFailure('protocol_changed') from None
        if not isinstance(value, dict):
            raise PlaybackFailure('protocol_changed')
        block = value.get('req_1') if isinstance(value.get('req_1'), dict) else {}
        data = block.get('data') if isinstance(block.get('data'), dict) else {}
        top_code, node_code = _code(value.get('code')), _code(block.get('code'))
        data_code, ret_code = _code(data.get('code')), _code(data.get('retcode'))
        failed_code = node_code if node_code not in (None, 0) else (
            top_code if top_code not in (None, 0) else (
                data_code if data_code not in (None, 0) else ret_code))
        if failed_code not in (None, 0):
            raise PlaybackFailure(_error_category(failed_code), node=failed_code)
        if top_code != 0 or node_code != 0 or not data:
            raise PlaybackFailure('protocol_changed', node=failed_code)
        return data

    @staticmethod
    def _tier_rungs(file_info, song_mid, media_mid):
        rungs, available_names = [], []
        for tier in TIERS:
            expected = _int((file_info or {}).get(tier.size_key))
            if expected < 1024 or expected > 1024 ** 3:
                continue
            name = f'{tier.prefix}{media_mid}.{tier.ext}'
            rungs.append((name, tier, expected))
            available_names.append(name)
        return rungs, available_names

    def _allowed(self, url):
        try:
            parts = urlsplit(url)
            host = (parts.hostname or '').lower()
            if parts.scheme != 'https' or parts.username or parts.password or not host:
                return False
            if self._allowed_hosts:
                return host in self._allowed_hosts
            return host == 'qq.com' or host.endswith('.qq.com')
        except Exception:
            return False

    def _probe_stream(self, url, expected, http_session):
        """读取授权音频的首两个字节，核对真实总长；绝不把试听当完整歌曲。"""
        current = url
        for _ in range(4):
            if not self._allowed(current):
                raise PlaybackFailure('incomplete_stream')
            try:
                response = http_session.get(
                    current, headers={'User-Agent': UA, 'Referer': 'https://y.qq.com/',
                                      'Range': 'bytes=0-1'},
                    timeout=(5, 12), stream=True, allow_redirects=False)
            except Exception:
                raise PlaybackFailure('transport_failed') from None
            try:
                if response.status_code in (301, 302, 303, 307, 308):
                    target = response.headers.get('Location') or ''
                    if not target:
                        raise PlaybackFailure('incomplete_stream')
                    current = urljoin(current, target)
                    continue
                if response.status_code == 416:
                    raise PlaybackFailure('incomplete_stream')
                if response.status_code >= 400:
                    raise PlaybackFailure('transport_failed')
                ctype = (response.headers.get('Content-Type') or '').split(';')[0].strip().lower()
                if ctype.startswith('text/') or ctype in ('application/json', 'application/xml'):
                    raise PlaybackFailure('incomplete_stream')
                if response.status_code != 206:
                    raise PlaybackFailure('stream_not_seekable')
                match = re.fullmatch(r'bytes\s+0-1/(\d+)', (response.headers.get('Content-Range') or '').strip(), re.I)
                if not match:
                    raise PlaybackFailure('incomplete_stream')
                total = _int(match.group(1))
                # 权威字节数与返回总长必须实质一致。给封装/标签微差留 5%，但四分之一的试听必拒。
                if total <= 0 or total < expected * 0.95 or total > expected * 1.05:
                    raise PlaybackFailure('incomplete_stream')
                length = _int(response.headers.get('Content-Length'))
                if length not in (2, 0):
                    raise PlaybackFailure('incomplete_stream')
                return total, current
            finally:
                response.close()
        raise PlaybackFailure('stream_not_seekable')

    def _refresh_locked(self, base, uid, token, now):
        if self._working and now < self._expires_at:
            return self._working
        self._working = {}
        try:
            self._renew(base, uid, token, now)
        except PlaybackFailure:
            # 没有可用刷新结果时仍可用尚未过期的原票据尝试。不缓存失败的自造票据。
            return dict(base)
        return self._working

    def resolve(self, meta, cookies):
        """返回完整流已核验的 inspect 形状；任何异常都收束为无敏感信息的回退结果。"""
        started = self._clock()
        song_mid = str((meta or {}).get('id') or '') if isinstance(meta, dict) else ''
        if not _valid_mid(song_mid):
            return {'valid': False, 'native_qq': True, 'category': 'metadata_missing', 'reason': 'metadata_missing'}
        try:
            uid, token = self._identity(cookies)
            fingerprint = self._fingerprint(uid, token)
            with self._lock:
                if fingerprint != self._source_fingerprint:
                    # 续期成功后账号文件会保存新票；下一次调用传入的是同一登录
                    # 谱系的新票（或轮换后的 refresh_token），不能把它当换号清掉
                    # 刚取得的有效票据、又重新续期一次。
                    derived = set(self._lineage_fingerprints)
                    if self._working:
                        for name in ('qm_keyst', 'psrf_qqrefresh_token'):
                            value = _safe_value(str(self._working.get(name) or ''))
                            if value:
                                derived.add(self._fingerprint(uid, value))
                    if fingerprint in derived:
                        self._source_fingerprint = fingerprint
                        self._lineage_fingerprints.add(fingerprint)
                    else:
                        self.reset()
                        self._source_fingerprint = fingerprint
                        self._lineage_fingerprints.add(fingerprint)
                if started < self._rejected_until:
                    return {'valid': False, 'native_qq': True, 'category': self._rejected_category,
                            'reason': self._rejected_category}
                self.resolve_count += 1
                active = self._refresh_locked(dict(cookies), uid, token, started)
                uid, token = self._identity(active)
                try:
                    return self._resolve_locked(active, uid, token, song_mid, started)
                except PlaybackFailure as err:
                    if err.category == 'credential_rejected':
                        self._rejected_until = started + REJECT_BACKOFF
                        self._rejected_category = err.category
                    return {'valid': False, 'native_qq': True, 'category': err.category,
                            'reason': err.category, 'node': err.node}
        except PlaybackFailure as err:
            return {'valid': False, 'native_qq': True, 'category': err.category,
                    'reason': err.category, 'node': err.node}
        except Exception:
            # 不把意外异常的自由文本（可能含 URL）传到上层日志或页面。
            return {'valid': False, 'native_qq': True, 'category': 'protocol_changed',
                    'reason': 'protocol_changed'}

    def _resolve_locked(self, active, uid, token, song_mid, started):
        data = self._signed(uid, token, 'music.trackInfo.UniformRuleCtrl', 'CgiGetTrackInfo',
                            {'types': [1], 'ids': [0], 'mids': [song_mid]}, started, cookies=active)
        tracks = data.get('tracks')
        if not isinstance(tracks, list) or not tracks or not isinstance(tracks[0], dict):
            raise PlaybackFailure('metadata_missing')
        track = tracks[0]
        if track.get('mid') is not None and track.get('mid') != song_mid:
            raise PlaybackFailure('protocol_changed')
        file_info = track.get('file') if isinstance(track.get('file'), dict) else {}
        media_mid = file_info.get('media_mid')
        if not _valid_mid(media_mid):
            media_mid = song_mid
        rungs, names = self._tier_rungs(file_info, song_mid, media_mid)
        if not rungs:
            raise PlaybackFailure('metadata_missing')
        guid = self._device_guid(uid)
        # 正确续期后的新式票可由官方签名 GetEVkey/CgiGetEVkey 直接授权。
        # 实测同一新票走 ag-1 的 GetUrl 只回空 data/10006，而这里逐档返回
        # result=0 和非空 purl，并由下面的全长 Range 校验确认是整曲。
        data = self._signed(
            uid, token, 'music.vkey.GetEVkey', 'CgiGetEVkey',
            {'uin': uid, 'filename': names, 'guid': guid,
             'songmid': [song_mid] * len(names), 'songtype': [0] * len(names), 'ctx': 0},
            started, cookies=active)
        infos = data.get('midurlinfo')
        if not isinstance(infos, list) or len(infos) != len(rungs):
            raise PlaybackFailure('protocol_changed')
        sips = data.get('sip') if isinstance(data.get('sip'), list) else []
        base = next((s for s in sips if isinstance(s, str) and s.startswith('https://')), STREAM_FALLBACK_BASE)
        if not base.endswith('/'):
            base += '/'
        granted, first_code, first_result = [], None, None
        for (name, tier, expected), info in zip(rungs, infos):
            if not isinstance(info, dict):
                raise PlaybackFailure('protocol_changed')
            returned_name = info.get('filename')
            if isinstance(returned_name, str) and returned_name and returned_name != name:
                raise PlaybackFailure('protocol_changed')
            result = _code(info.get('result'))
            if first_result is None and result is not None:
                first_result = result
            if result not in (None, 0):
                if first_code is None:
                    first_code = result
                continue
            purl = info.get('purl') if isinstance(info.get('purl'), str) else ''
            # 空链接不是“已授权但待下载”，绝不拼接、猜测或从 metadata 自造。
            if purl and len(purl) <= 4096 and not any(ch in purl for ch in '\r\n\x00'):
                joined = urljoin(base, purl)
                if joined.startswith('http://'):
                    joined = 'https://' + joined[7:]
                granted.append((joined, tier, expected))
        if not granted:
            node = first_code if first_code not in (None, 0) else None
            raise PlaybackFailure(_error_category(node, first_result, 0), node=node, item_result=first_result)
        # 只用不带登录 Cookie 的新会话访问授权流；CDN 不应收到账号票据。
        stream_session = self._session()
        last = PlaybackFailure('incomplete_stream')
        for url, tier, expected in granted:
            try:
                total, final_url = self._probe_stream(url, expected, stream_session)
            except PlaybackFailure as err:
                last = err
                continue
            return {
                'valid': True, 'preview_only': False, 'status': 'valid', 'reason': '',
                'native_qq': True, 'category': 'ok', 'native_quality_verified': True,
                # 标准 128K 可能无需会员；只有实际协商到高档才可计作会员音质命中。
                'vip_quality_verified': tier.code != '128k',
                'url': final_url, 'ext': tier.ext, 'size_bytes': total, 'size': _human_size(total),
                'bitrate_kbps': tier.bitrate_kbps, 'quality': tier.code,
                'quality_label': tier.label, 'expected_size_bytes': expected,
                'headers': {'User-Agent': UA, 'Referer': 'https://y.qq.com/'},
            }
        raise last
