"""A stand-in for the Centauri Carbon 2, behind the real driver's calls, for testing real starts and
stops with no printer (test_printer_start.py, gateway/tests/test_real_start.py).

It answers as ours did on 2026-12-28 (docs/design/printer-session.md): a file name it doesn't have is an
error (for a delete that's a guess), a start that names no usable tray is accepted and prints from tray 1, and uploads go over HTTP, which
here is the driver's own upload code talking to a small server.

    python standin_printer.py LOGFILE        # printer_ioc.py's real loop against it, over Channel Access
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from pycentauri import upload
from pycentauri.client import PrinterError, RequestTimeoutError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import printer_ioc as p  # noqa: E402

CODE = "stand-in-code"


class StandIn:
    def __init__(self, log: Path | None = None, upload_s: float = 0.0, speed: float = 1.0):
        self.asked: list[tuple[float, str, object]] = []        # every request but uploads, with its time
        self.files: dict[str, bytes] = {}
        self.log, self.upload_s, self.speed = log, upload_s, speed
        self.light, self.t0, self.job, self.n, self.stopped = 1, None, "", 0, None
        self.tray = None                # what the running job prints from
        self.canvas = p.sim_canvas()
        self.on = {}                    # request name -> called just before it's answered (may raise)
        stand_in = self

        class Upload(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_PUT(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                first, last, total = map(int, re.findall(r"\d+", self.headers["Content-Range"]))
                name = self.headers["X-File-Name"]
                ok = self.headers["X-Token"] == CODE and last - first + 1 == len(body)
                time.sleep(stand_in.upload_s)
                if ok:
                    stand_in.files[name] = (stand_in.files.get(name, b"") if first else b"") + body
                answer = json.dumps({"error_code": 0 if ok else 1}).encode()
                self.send_response(200 if ok else 401)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Upload)
        upload.UPLOAD_PORT = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def shut(self):
        self.server.shutdown()
        self.server.server_close()

    async def connect(self, host, **_kw):
        return self

    async def close(self):
        pass

    def _ask(self, what: str, detail=None):
        self.asked.append((time.monotonic(), what, detail))
        if self.log:
            with self.log.open("a", encoding="utf-8") as f:
                f.write(json.dumps([what, detail]) + "\n")
        if what in self.on:
            self.on[what]()

    async def status(self):
        self._ask("status")
        elapsed = p.SIM_NEVER if self.t0 is None else (time.monotonic() - self.t0) * self.speed
        return p.sim_status(elapsed, self.job, f"task-{self.n}", self.light, self.stopped)

    async def canvas_status(self):
        self._ask("trays")
        return self.canvas

    async def set_light(self, on: bool):
        self._ask("light", bool(on))
        self.light = int(on)

    async def upload_file(self, path, *, remote_name=None, timeout=180.0, progress=None):
        return await upload.upload_cc2("127.0.0.1", path, access_code=CODE, remote_name=remote_name,
                                       timeout=timeout, progress=progress)

    async def _cc2_request(self, method, params, *, timeout=15.0):
        self._ask(f"method {method}", params)
        if method == 1047 and set(params["file_path"]) <= set(self.files):
            for name in params["file_path"]:
                del self.files[name]
            return {"error_code": 0}
        if method != 1020 or params.get("filename") not in self.files:
            raise PrinterError(f"CC2 method {method} returned error_code=1003")
        slots = params.get("config", {}).get("slot_map") or [{}]
        tray = slots[0].get("tray_id") if {"t", "canvas_id", "tray_id"} <= set(slots[0]) else None
        self.begin(params["filename"], tray + 1 if tray in range(p.TRAYS) else 1)
        return {"error_code": 0}

    async def list_files(self, storage="local", *, offset=0, limit=100):
        self._ask("files")
        names = sorted(self.files)
        return {"file_list": [{"filename": n} for n in names[offset:offset + limit]], "total": len(names)}

    def begin(self, name: str, tray: int = 1):
        """Also what someone pressing Print on its touchscreen looks like."""
        self.job, self.tray, self.stopped, self.t0, self.n = name, tray, None, time.monotonic(), self.n + 1

    async def stop(self):
        self._ask("stop")
        if self.t0 is not None and self.stopped is None:
            self.stopped = (time.monotonic() - self.t0) * self.speed


def lost_answer():
    raise RequestTimeoutError("CC2 method 1020 timed out after 15.0s")


if __name__ == "__main__":
    import pycentauri
    stand_in = StandIn(log=Path(sys.argv[1]), upload_s=3.0)
    pycentauri.CC2Printer = SimpleNamespace(connect=stand_in.connect)
    p.POLL_S, p.BLINK_S, p.TRAY_POLL_S, p.KEEP_S = 0.2, 1.0, 2.0, 3.0
    p.main(cc2_host="stand-in")
