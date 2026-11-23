"""拉取 echarts-for-weixin 官方组件到 miniprogram/ec-canvas/。

网络到 jsdelivr 间歇性抽风, 故每文件多重试+大超时。已存在且非空的文件跳过。
用法: .venv/Scripts/python.exe scripts/fetch_ec_canvas.py
"""
import os
import socket
import urllib.request

BASE = "https://cdn.jsdelivr.net/gh/ecomfe/echarts-for-weixin@master/ec-canvas/"
DST = os.path.abspath(os.path.join(os.path.dirname(__file__),
                                  "..", "..", "miniprogram", "ec-canvas"))
FILES = ["ec-canvas.js", "ec-canvas.json", "ec-canvas.wxml",
         "ec-canvas.wxss", "wx-canvas.js", "echarts.js"]
MAX_ATTEMPTS = 10
PER_FILE_TIMEOUT = 280


def need(f: str) -> bool:
    # 阈值要小: ec-canvas.json/wxss 本就是几十字节的合法文件
    p = os.path.join(DST, f)
    return not (os.path.exists(p) and os.path.getsize(p) > 10)


def main() -> int:
    os.makedirs(DST, exist_ok=True)
    socket.setdefaulttimeout(PER_FILE_TIMEOUT)
    missing = []
    for f in FILES:
        if not need(f):
            print("SKIP", f)
            continue
        ok = False
        for i in range(MAX_ATTEMPTS):
            try:
                data = urllib.request.urlopen(BASE + f, timeout=PER_FILE_TIMEOUT).read()
                with open(os.path.join(DST, f), "wb") as fh:
                    fh.write(data)
                print("DONE", f, len(data))
                ok = True
                break
            except Exception as e:  # noqa: BLE001
                print("retry", f, i, type(e).__name__, str(e)[:60])
        if not ok:
            missing.append(f)
    if missing:
        print("MISSING:", missing)
        return 1
    print("ALL PRESENT")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
