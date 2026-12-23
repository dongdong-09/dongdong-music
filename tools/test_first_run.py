# -*- coding: utf-8 -*-
"""首次运行安装器的快速回归；不联网、不创建环境、不修改真实配置。

运行：python -X utf8 tools\\test_first_run.py
完整联网安装及真实播放器窗口验收记录在 CHANGELOG.md，由临时解压包单独执行。
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('dd_first_run', ROOT / 'tools' / 'first_run.py')
first = importlib.util.module_from_spec(spec)
spec.loader.exec_module(first)
checks = []


def ok(name, cond, detail=''):
    if not cond:
        raise AssertionError(f'{name}: {detail}')
    checks.append(name)
    print(f'[PASS] {name}' + (f' — {detail}' if detail else ''))


TMP = Path(tempfile.mkdtemp(prefix='ddmusic-first-run-unit-'))
orig_import = first.dependencies_import
try:
    # 1) 只隔离子进程环境变量，不改调用者的进程环境。
    keys = ('PYTHONPATH', 'PYTHONHOME', 'PIP_USER', 'PIP_TARGET', 'PIP_PREFIX', 'PIP_ROOT', 'VIRTUAL_ENV')
    with tempfile.TemporaryDirectory() as td:
        old = {k: os.environ.get(k) for k in keys}
        try:
            for k in keys:
                os.environ[k] = 'hostile-' + k
            os.environ.pop('PYTHONUTF8', None)
            clean = first.sanitized_env()
            ok('安装子进程清除外部重定向和注入包路径', all(k not in clean for k in keys))
            ok('隔离环境开启 UTF-8 与 pip 版本检查关闭', clean.get('PYTHONUTF8') == '1'
               and clean.get('PIP_DISABLE_PIP_VERSION_CHECK') == '1')
            ok('构建子进程环境不篡改当前解释器环境', all(os.environ.get(k) == 'hostile-' + k for k in keys))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    # 2) 校验文件哈希函数与安装标记；探针用桩函数，不实际启动 Python。
    sample = TMP / 'requirements.txt'
    sample.write_bytes(b'musicdl==2.14.2\r\n')
    expected = hashlib.sha256(sample.read_bytes()).hexdigest()
    ok('requirements 哈希按原始字节计算', first.sha256_file(sample) == expected)
    stamp = TMP / 'stamp.json'
    first.dependencies_import = lambda py, env: (True, b'')
    stamp.write_text(json.dumps({'schema': 1, 'requirementsSha256': expected}), encoding='utf-8')
    ok('标记版本、依赖清单哈希和导入探针都通过才算已就绪',
       first.already_ready(TMP / 'python.exe', {}, stamp, expected) is True)
    ok('依赖清单更新后旧标记失效，会重新安装',
       first.already_ready(TMP / 'python.exe', {}, stamp, 'different') is False)
    stamp.write_text('{broken', encoding='utf-8')
    ok('损坏的标记文件按未就绪处理，不会启动半装环境',
       first.already_ready(TMP / 'python.exe', {}, stamp, expected) is False)
    stamp.write_text(json.dumps({'schema': 999, 'requirementsSha256': expected}), encoding='utf-8')
    ok('旧/未知标记模式不会被误认为已安装',
       first.already_ready(TMP / 'python.exe', {}, stamp, expected) is False)
    first.dependencies_import = lambda py, env: (False, b'ImportError fixture')
    stamp.write_text(json.dumps({'schema': 1, 'requirementsSha256': expected}), encoding='utf-8')
    ok('标记存在但导入探针失败时仍判定需要修复',
       first.already_ready(TMP / 'python.exe', {}, stamp, expected) is False)
finally:
    first.dependencies_import = orig_import
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)

print(f'\nALL PASS: {len(checks)} checks')
