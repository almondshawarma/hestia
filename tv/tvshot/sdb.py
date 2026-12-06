"""A small Tizen sdb client (the ADB wire protocol), enough to push a package and run the TV's
`0 <command>` shell forms. No Tizen Studio needed. The TV must be in Developer Mode with this
machine's IP as its host. Written for Hestia after the client in getuliobr/samsung-tv-remote (MIT).
"""
from __future__ import annotations

import socket
import struct
import time

def _word(tag: bytes) -> int:
    return int.from_bytes(tag, "little")

CNXN, OPEN, OKAY, CLSE, WRTE = map(_word, (b"CNXN", b"OPEN", b"OKAY", b"CLSE", b"WRTE"))
VERSION = 0x01000000
MAX_PAYLOAD = 4096
PORT = 26101


class SDB:
    def __init__(self, host: str, port: int = PORT, timeout: float = 15):
        self.next_id = 1
        self._early = b""
        for _ in range(6):                     # the TV sometimes resets a quick second connection
            try:
                self.sock = socket.create_connection((host, port), timeout=timeout)
                self._send(CNXN, VERSION, MAX_PAYLOAD, b"host::\x00")
                cmd, _a0, a1, data = self._recv()
                break
            except ConnectionError:
                time.sleep(1.5)
        else:
            raise ConnectionError("sdb handshake failed")
        if cmd != CNXN:
            raise ConnectionError(f"unexpected first reply {cmd:#x}")
        self.banner = data.decode(errors="replace")
        self.max_payload = min(a1 or MAX_PAYLOAD, MAX_PAYLOAD)

    def _send(self, cmd: int, a0: int, a1: int, data: bytes = b"") -> None:
        head = struct.pack("<6I", cmd, a0, a1, len(data), sum(data) & 0xFFFFFFFF, cmd ^ 0xFFFFFFFF)
        self.sock.sendall(head + data)

    def _exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("sdb connection closed")
            buf += chunk
        return buf

    def _recv(self) -> tuple[int, int, int, bytes]:
        cmd, a0, a1, length, _sum, _magic = struct.unpack("<6I", self._exact(24))
        return cmd, a0, a1, (self._exact(length) if length else b"")

    def _open(self, service: str) -> tuple[int, int]:
        local = self.next_id
        self.next_id += 1
        self._send(OPEN, local, 0, service.encode() + b"\x00")
        while True:
            cmd, a0, a1, _ = self._recv()
            if a1 != local:
                continue
            if cmd == OKAY:
                return local, a0
            if cmd == CLSE:
                raise ConnectionError(f"the TV refused {service!r}")

    def shell(self, command: str, timeout: float = 120) -> str:
        """Run `shell:<command>`; the TV allows only its `0 <command>` forms. Returns the output."""
        local, remote = self._open(f"shell:{command}")
        out, deadline = b"", time.time() + timeout
        while time.time() < deadline:
            cmd, _a0, a1, data = self._recv()
            if a1 != local:
                continue
            if cmd == WRTE:
                out += data
                self._send(OKAY, local, remote)
            elif cmd == CLSE:
                self._send(CLSE, local, remote)
                break
        return out.decode(errors="replace")

    def _write(self, local: int, remote: int, data: bytes) -> None:
        self._send(WRTE, local, remote, data)
        while True:                            # flow control: wait for the TV's OKAY
            cmd, _a0, a1, d = self._recv()
            if a1 != local:
                continue
            if cmd == OKAY:
                return
            if cmd == WRTE:                    # the sync status can arrive before the OKAY
                self._early += d
                self._send(OKAY, local, remote)
            elif cmd == CLSE:
                raise ConnectionError("the TV closed the stream mid-write")

    def push(self, remote_path: str, data: bytes, mode: int = 0o644) -> None:
        local, remote = self._open("sync:")
        self._early = b""
        spec = f"{remote_path},{mode}".encode()
        self._write(local, remote, b"SEND" + struct.pack("<I", len(spec)) + spec)
        step = self.max_payload - 8
        for i in range(0, len(data), step):
            chunk = data[i:i + step]
            self._write(local, remote, b"DATA" + struct.pack("<I", len(chunk)) + chunk)
        self._write(local, remote, b"DONE" + struct.pack("<I", int(time.time())))
        status = self._early
        while len(status) < 8:
            cmd, _a0, a1, d = self._recv()
            if a1 == local and cmd == WRTE:
                status += d
                self._send(OKAY, local, remote)
            elif a1 == local and cmd == CLSE:
                break
        if not status.startswith(b"OKAY"):
            raise IOError(f"push failed: {status!r}")
        self._send(WRTE, local, remote, b"QUIT" + b"\x00" * 4)
        self._send(CLSE, local, remote)

    def close(self) -> None:
        self.sock.close()
