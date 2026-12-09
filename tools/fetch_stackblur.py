"""把 StackBlur 的发布文件原样拉到 web/vendor/ (字节精确, 不经 PowerShell 转码)。

用法: python -X utf8 tools/fetch_stackblur.py
"""
import base64
import json
import pathlib
import subprocess

GH = r"C:\Users\wzq07\AppData\Local\Temp\ghportable\bin\gh.exe"
REPO = "flozz/StackBlur"
OUT = pathlib.Path(r"D:\吴智祺\软件\冬冬音乐\web\vendor")

FILES = {
    "dist/stackblur.js": "stackblur.js",
    "LICENSE-MIT.txt": "stackblur.LICENSE.txt",
}


def fetch(path: str) -> bytes:
    out = subprocess.run([GH, "api", f"repos/{REPO}/contents/{path}"],
                         capture_output=True, check=False).stdout
    data = json.loads(out.decode("utf-8", errors="replace"))
    return base64.b64decode(data["content"].replace("\n", ""))


def main() -> int:
    for src, dst in FILES.items():
        blob = fetch(src)
        (OUT / dst).write_bytes(blob)
        print(f"   {src:<24} -> web/vendor/{dst}  {len(blob)} bytes")
    head = (OUT / "stackblur.js").read_bytes()[:400].decode("utf-8", errors="replace")
    print("   文件开头:", head.splitlines()[0][:100])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
