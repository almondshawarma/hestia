"""Camera pictures, one fresh frame on request (docs/design/printer-jobs.md, "/snapshot").

A device's own camera that serves MJPEG over HTTP (the 3D printer's is inside its enclosure: it
sees the bed and the toolhead, not the room). The gateway decides who may look and logs every
picture under their name; this module only pulls one JPEG out of the stream and hangs up.
Nothing is cached or stored, so an AI never acts on an old picture.

Configured by env on the gateway:
    HESTIA_CAMERAS   "HES:LR:PRINT1=http://<printer>:8080/"  (comma-separated, one per device)
"""
from __future__ import annotations

import http.client
import time
from urllib.parse import urlparse

from screens import parse_config  # noqa: F401  (same "PREFIX=url, ..." format as HESTIA_SCREENS)

FETCH_S = 5.0                 # the first frame of a 5 fps stream comes in well under a second
MAX_BYTES = 2 * 1024 * 1024   # a 640x360 frame is ~30 KB; past this it isn't a frame we want
SOI, EOI = b"\xff\xd8", b"\xff\xd9"


class CameraUnavailable(Exception):
    """No frame: the device is off, the camera isn't serving, or what came back isn't a picture."""


def grab_jpeg(url: str, timeout: float = FETCH_S) -> bytes:
    """One whole JPEG frame from an MJPEG stream (or a still-image URL). The stream is closed as
    soon as a frame is complete, so a look holds the camera for well under a second."""
    u = urlparse(url)
    deadline = time.monotonic() + timeout
    conn = http.client.HTTPConnection(u.hostname or "", u.port or 80, timeout=timeout)
    try:
        conn.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""))
        r = conn.getresponse()
        if r.status != 200:
            raise CameraUnavailable(f"camera said {r.status}")
        ctype = (r.getheader("Content-Type") or "").lower()
        if ctype.startswith("image/jpeg"):                         # a still endpoint: the body is it
            body = r.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES or not (body.startswith(SOI) and body.rstrip().endswith(EOI)):
                raise CameraUnavailable("not a whole JPEG")
            return body.rstrip()
        if not ctype.startswith("multipart/"):
            raise CameraUnavailable(f"not a camera stream ({ctype[:40] or 'no content type'})")
        buf = b""
        while (left := deadline - time.monotonic()) > 0:
            if conn.sock is not None:
                conn.sock.settimeout(left)                         # the whole grab, not each read
            try:
                chunk = r.read1(65536)
            except TimeoutError:
                break                                              # it answered, then went quiet
            if not chunk:
                raise CameraUnavailable("the stream ended before a whole frame")
            buf += chunk
            start = buf.find(SOI)
            if start >= 0:
                end = buf.find(EOI, start + 2)
                if end >= 0:
                    return buf[start:end + 2]
                buf = buf[start:]                                  # drop what came before the frame
            if len(buf) > MAX_BYTES:
                raise CameraUnavailable("no whole frame in the first 2 MB")
        raise CameraUnavailable(f"no whole frame within {timeout:.0f} s")
    except (OSError, http.client.HTTPException) as exc:
        raise CameraUnavailable(f"device off or camera unreachable ({exc.__class__.__name__})") from None
    finally:
        conn.close()


def capture(url: str) -> tuple[bytes, float]:
    """-> (JPEG bytes, the time it was taken, epoch seconds). Raises CameraUnavailable."""
    taken = time.time()
    return grab_jpeg(url), taken
