"""在 GitHub 上按收藏量搜"模糊"相关方案, 打印候选(星数 / 许可 / 最近更新 / 语言)。

用法: python -X utf8 tools/gh_search_blur.py
"""
import json
import subprocess

GH = r"C:\Users\wzq07\AppData\Local\Temp\ghportable\bin\gh.exe"

QUERIES = [
    "stackblur",
    "gaussian blur webgl",
    "gaussian blur shader",
    "frosted glass javascript",
    "glassmorphism library",
    "kawase blur",
    "blur canvas fast",
    "backdrop-filter polyfill",
    "webgl postprocessing blur",
    "liquid glass shader",
]


def search(q: str, n: int = 6):
    cmd = [GH, "api", "-X", "GET", "search/repositories", "-f", f"q={q}", "-f", "sort=stars",
           "-f", "order=desc", "-f", f"per_page={n}"]
    out = subprocess.run(cmd, capture_output=True, check=False).stdout
    try:
        data = json.loads(out.decode("utf-8", errors="replace"))
    except Exception as e:  # noqa: BLE001
        print(f"   [{q}] 解析失败: {e}")
        return
    items = data.get("items") or []
    print(f"\n=== {q} ===")
    for it in items:
        lic = (it.get("license") or {}).get("spdx_id") or "无"
        print(f"   {it['stargazers_count']:>7}★  {it['full_name']:<44} {lic:<12} "
              f"{it.get('language') or '-':<12} {it['pushed_at'][:10]}  {(it.get('description') or '')[:70]}")


for q in QUERIES:
    search(q)
