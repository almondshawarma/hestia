"""Screenshots of a TV, fetched on request from the capture service on the TV (tv/tvshot/).

The gateway is the only thing that holds the service's key, and it decides who may capture
(docs/design/tv-screenshot.md). This module only fetches one frame and turns it into a PNG.
Nothing is cached or stored: every call is a fresh capture, so an AI never acts on an old screen.

Configured by env on the gateway:
    HESTIA_SCREENS     "HES:LR:TV1=http://<tv>:18765"  (comma-separated, one per TV)
    HESTIA_SCREEN_KEY  the key built into the capture service
"""
from __future__ import annotations

import http.client
import io
import time
from urllib.parse import urlparse

FETCH_S = 5.0                     # a capture takes ~0.2 s; past this the TV is off or the service gone
OUT_W, OUT_H = 960, 540           # the screen is 16:9; the capture hardware gives 720x540 (4:3)


class ScreenUnavailable(Exception):
    """No frame: the TV is off, the service isn't running, or the screen is protected content."""


def parse_config(spec: str) -> dict[str, str]:
    """"HES:LR:TV1=http://h:18765, ..." -> {"HES:LR:TV1": "http://h:18765"}."""
    out = {}
    for item in (spec or "").split(","):
        if "=" in item:
            tv, url = item.split("=", 1)
            if tv.strip() and url.strip():
                out[tv.strip()] = url.strip()
    return out


def fetch_nv12(base_url: str, key: str, timeout: float = FETCH_S) -> tuple[int, int, bytes, bytes]:
    """One `screen` capture from the service: (width, height, Y plane, UV plane)."""
    u = urlparse(base_url)
    conn = http.client.HTTPConnection(u.hostname or "", u.port or 18765, timeout=timeout)
    try:
        conn.request("GET", "/screenshot?mode=screen&w=960&h=540", headers={"X-Hestia-Key": key})
        r = conn.getresponse()
        body = r.read()
        if r.status != 200:
            raise ScreenUnavailable(f"capture service said {r.status}: "
                                    f"{body.decode(errors='replace').strip()[:200]}")
        w, h = int(r.headers["X-Width"]), int(r.headers["X-Height"])
        ysize = int(r.headers["X-YSize"])
        if int(r.headers.get("X-Format", "0")) != 0:
            raise ScreenUnavailable(f"unexpected pixel format {r.headers.get('X-Format')}")
    except (OSError, http.client.HTTPException, KeyError, ValueError) as exc:
        raise ScreenUnavailable(f"TV off or capture service unreachable ({exc.__class__.__name__})") from None
    finally:
        conn.close()
    y, uv = body[:ysize], body[ysize:]
    if len(y) != w * h or len(uv) < (w * h) // 2:
        raise ScreenUnavailable(f"short frame ({len(y)}+{len(uv)} bytes for {w}x{h})")
    return w, h, y, uv


# The TV's video is limited range (Y 16-235, chroma 16-240); Pillow's YCbCr->RGB assumes full range.
_Y_LUT = [max(0, min(255, round((v - 16) * 255 / 219))) for v in range(256)]
_C_LUT = [max(0, min(255, round((v - 128) * 255 / 224 + 128))) for v in range(256)]


def nv12_to_png(w: int, h: int, y: bytes, uv: bytes, out=(OUT_W, OUT_H)) -> bytes:
    """NV12 (UV interleaved at half resolution) -> RGB, stretched to 16:9 -> PNG bytes."""
    from PIL import Image
    uv = uv[: (w * h) // 2]
    Y = Image.frombytes("L", (w, h), y).point(_Y_LUT)
    U = Image.frombytes("L", (w // 2, h // 2), uv[0::2]).resize((w, h)).point(_C_LUT)
    V = Image.frombytes("L", (w // 2, h // 2), uv[1::2]).resize((w, h)).point(_C_LUT)
    img = Image.merge("YCbCr", (Y, U, V)).convert("RGB").resize(out)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False)
    return buf.getvalue()


def capture(base_url: str, key: str) -> tuple[bytes, float]:
    """-> (PNG bytes, the time it was taken, epoch seconds). Raises ScreenUnavailable."""
    taken = time.time()
    w, h, y, uv = fetch_nv12(base_url, key)
    return nv12_to_png(w, h, y, uv), taken
