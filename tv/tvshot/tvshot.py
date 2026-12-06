#!/usr/bin/env python3
"""Install, run and test HestiaShot on the TV (the measurement session in
docs/design/tv-screenshot.md §7). Standard library only.

  python3 tvshot.py info                 sdb banner and the TV's DUID
  python3 tvshot.py install <file.tpk>   push and install, then start it
  python3 tvshot.py start | stop | uninstall
  python3 tvshot.py ping
  python3 tvshot.py shot out.png [ui|video|screen] [WxH]   one screenshot (default ui, 960x540)

Env: HESTIA_TV_HOST (the TV's address), HESTIA_TVSHOT_KEY (the key built into the package).
"""
from __future__ import annotations

import os
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sdb import SDB  # noqa: E402

PKG = "io.github.hestia.shot"
REMOTE_TPK = "/home/owner/share/tmp/sdk_tools/hestiashot.tpk"
PORT = 18765


def host() -> str:
    h = os.environ.get("HESTIA_TV_HOST", "")
    if not h:
        sys.exit("set HESTIA_TV_HOST to the TV's address")
    return h


def ping() -> str:
    with urllib.request.urlopen(f"http://{host()}:{PORT}/ping", timeout=5) as r:
        return r.read().decode().strip()


def grab(mode: str = "ui", w: int = 960, h: int = 540) -> tuple[bytes | None, int, int, int, bytes, bytes, float]:
    """(png or None, width, height, format, Y, UV, seconds). Mode ui answers a PNG; the others NV12."""
    req = urllib.request.Request(f"http://{host()}:{PORT}/screenshot?mode={mode}&w={w}&h={h}",
                                 headers={"X-Hestia-Key": os.environ.get("HESTIA_TVSHOT_KEY", "")})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read()
        width, height = int(r.headers["X-Width"]), int(r.headers["X-Height"])
        if r.headers.get("Content-Type") == "image/png":
            return body, width, height, -1, b"", b"", time.monotonic() - t0
        fmt, ysize = int(r.headers["X-Format"]), int(r.headers["X-YSize"])
    return None, width, height, fmt, body[:ysize], body[ysize:], time.monotonic() - t0


def to_rgb(w: int, h: int, fmt: int, y: bytes, uv: bytes) -> bytearray:
    """NV12 (4:2:0, interleaved UV at half resolution), BT.601 limited range, to packed RGB.
    Other formats fall back to greyscale: enough to read the screen, and the session reports
    the format so we know if it matters."""
    out = bytearray(w * h * 3)
    clip = lambda v: 0 if v < 0 else 255 if v > 255 else int(v)
    for row in range(h):
        yrow, crow = row * w, (row // 2) * w
        for col in range(w):
            yy = 1.164 * (y[yrow + col] - 16)
            if fmt == 0:
                i = crow + (col & ~1)
                u, v = uv[i] - 128, uv[i + 1] - 128
            else:
                u = v = 0
            o = (yrow + col) * 3
            out[o] = clip(yy + 1.596 * v)
            out[o + 1] = clip(yy - 0.392 * u - 0.813 * v)
            out[o + 2] = clip(yy + 2.017 * u)
    return out


def write_png(path: str, w: int, h: int, rgb: bytes | bytearray) -> None:
    raw = b"".join(b"\x00" + bytes(rgb[r * w * 3:(r + 1) * w * 3]) for r in range(h))
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    Path(path).write_bytes(png)


def main(argv: list[str]) -> None:
    if not argv:
        sys.exit(__doc__)
    cmd = argv[0]
    if cmd == "ping":
        print(ping())
    elif cmd == "shot":
        out = argv[1] if len(argv) > 1 else "shot.png"
        mode = argv[2] if len(argv) > 2 else "ui"
        w, h = map(int, argv[3].split("x")) if len(argv) > 3 else (960, 540)
        try:
            png, width, height, fmt, y, uv, dt = grab(mode, w, h)
        except urllib.error.HTTPError as e:
            sys.exit(f"HTTP {e.code}: {e.read().decode().strip()}")
        if png is not None:
            Path(out).write_bytes(png)
        else:
            write_png(out, width, height, to_rgb(width, height, fmt, y, uv))
        print(f"{out}: {mode} {width}x{height}, fetched in {dt:.2f} s")
    else:
        s = SDB(host())
        if cmd == "info":
            print("banner:", s.banner)
            print("duid:", s.shell("0 getduid", timeout=20).strip())
        elif cmd == "install":
            s.push(REMOTE_TPK, Path(argv[1]).read_bytes())
            res = s.shell(f"0 vd_appinstall {PKG} {REMOTE_TPK}", timeout=180)
            print("install:", "completed" if "install completed" in res else res[-600:])
            print("start:", s.shell(f"0 execute {PKG}", timeout=30).strip()[:300])
        elif cmd == "start":
            print(s.shell(f"0 execute {PKG}", timeout=30).strip()[:300])
        elif cmd == "stop":
            print(s.shell(f"0 kill {PKG}", timeout=20).strip()[:300])
        elif cmd == "uninstall":
            print(s.shell(f"0 vd_appuninstall {PKG}", timeout=120).strip()[-300:])
        else:
            sys.exit(__doc__)
        s.close()


if __name__ == "__main__":
    main(sys.argv[1:])
