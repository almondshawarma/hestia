"""A stand-in Tuya fan for the tests: protocol 3.4 on loopback, with the faults a real one has.

It speaks the real handshake and encryption (tinytuya's own packing functions), serves one connection
at a time, pushes a status when something changes, and, like the OmniBreeze in room B, **locks up
after too many handshakes**: it then takes a connection and hangs up at once, until it is unplugged
(tinytuya issue 581). `lock_after` is a made-up number; nobody has published the real one.
"""
from __future__ import annotations

import hmac
import json
import os
import socket
import struct
import threading
import time
from hashlib import sha256

from tinytuya.core import command_types as CT
from tinytuya.core import header as H
from tinytuya.core.crypto_helper import AESCipher
from tinytuya.core.message_helper import TuyaMessage, pack_message, parse_header, unpack_message

KEY = "0123456789abcdef"
DEV_ID = "standin0fan0room0b00"
HEADER_LEN = struct.calcsize(H.MESSAGE_HEADER_FMT_55AA)


class StandinFan:
    def __init__(self, lock_after: int | None = None, port: int = 0):
        self.lock_after = lock_after
        self.dps = {"1": False, "2": "0", "3": 1, "5": False, "21": 72, "22": "cancel"}
        self.locked = False
        self.knocks = 0                 # TCP connections taken
        self.handshakes = 0             # since it was last plugged in
        self.commands: list[dict] = []  # every change it was sent, in order
        self.push_before_answer: dict | None = None     # a late push that lands ahead of an answer
        self.encrypts_empty = False     # some 3.4 devices encrypt even an empty acknowledgement
        self.answers = True             # False: it goes quiet but keeps the connection
        self.hangs_up_on = 0            # how many more commands it hangs up on instead of obeying
        self.resets_mid_answer = False  # once: a push, then a reset instead of the answer
        self._conn = self._skey = None
        self._seq = 0
        self._tx = threading.Lock()
        self._srv = socket.create_server(("127.0.0.1", port))
        self.port = self._srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    # --- what a person or the network does to it
    def press(self, **dps) -> None:
        """Someone uses its buttons: the state changes and it pushes what changed."""
        change = {k.lstrip("d"): v for k, v in dps.items()}
        self.dps.update(change)
        self._push(change)

    def drop(self) -> None:
        """It closes the connection, as an idle Tuya device may."""
        c, self._conn = self._conn, None
        if c:
            c.shutdown(socket.SHUT_RDWR)
            c.close()

    def power_cycle(self) -> None:
        self.drop()
        self.locked, self.handshakes = False, 0

    def close(self) -> None:
        self._srv.close()
        try:
            self.drop()
        except OSError:
            pass

    # --- the protocol
    def _serve(self) -> None:
        while True:
            try:
                c, _ = self._srv.accept()
            except OSError:
                return
            self.knocks += 1
            if self.locked or self._conn is not None:
                c.close()
                continue
            self._conn = c
            threading.Thread(target=self._talk, args=(c,), daemon=True).start()

    def _send(self, c, cmd, plain: bytes, key: bytes) -> None:
        with self._tx:
            self._seq += 1
            sealed = AESCipher(key).encrypt(plain, False) if plain or self.encrypts_empty else b""
            body = struct.pack(">I", 0) + sealed
            c.sendall(pack_message(TuyaMessage(self._seq, cmd, 0, body, 0, True, H.PREFIX_55AA_VALUE,
                                               False), hmac_key=key))

    def _push(self, dps: dict) -> None:
        if self._conn is not None and self._skey:
            self._send(self._conn, CT.STATUS, H.PROTOCOL_34_HEADER + json.dumps(
                {"protocol": 4, "t": int(time.time()), "data": {"dps": dps}}).encode(), self._skey)

    @staticmethod
    def _read(c, n: int) -> bytes:
        data = b""
        while len(data) < n:
            more = c.recv(n - len(data))
            if not more:
                raise ConnectionError("closed")
            data += more
        return data

    def _talk(self, c) -> None:
        real = KEY.encode()
        key, nxt = real, b""
        try:
            while True:
                head = self._read(c, HEADER_LEN)
                h = parse_header(head)
                raw = head + self._read(c, h.total_length - HEADER_LEN)
                m = unpack_message(raw, hmac_key=key, header=h, no_retcode=True)
                assert m.crc_good, "bad HMAC: the client's key is wrong"
                plain = AESCipher(key).decrypt(m.payload, False, decode_text=False)
                if m.cmd == CT.SESS_KEY_NEG_START:
                    self.handshakes += 1
                    if self.lock_after is not None and self.handshakes > self.lock_after:
                        self.locked = True
                        raise ConnectionError("locked up")
                    client, mine = plain[:16], os.urandom(16)
                    self._send(c, CT.SESS_KEY_NEG_RESP, mine + hmac.new(real, client, sha256).digest(), real)
                    nxt = AESCipher(real).encrypt(bytes(a ^ b for a, b in zip(client, mine)), False, pad=False)
                elif m.cmd == CT.SESS_KEY_NEG_FINISH:
                    key = self._skey = nxt
                elif not self.answers:
                    continue
                elif m.cmd == CT.DP_QUERY_NEW:
                    if self.resets_mid_answer:
                        self.resets_mid_answer = False
                        self._push({"3": 1})
                        time.sleep(0.1)
                        c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack(
                            "hh" if os.name == "nt" else "ii", 1, 0))
                        raise ConnectionError("reset")
                    if self.push_before_answer:
                        self._push(self.push_before_answer)
                        self.push_before_answer = None
                    self._send(c, m.cmd, json.dumps({"dps": self.dps}).encode(), key)
                elif m.cmd == CT.CONTROL_NEW:
                    if self.hangs_up_on:
                        self.hangs_up_on -= 1
                        raise ConnectionError("hung up")
                    dps = json.loads(plain[len(H.PROTOCOL_34_HEADER):])["data"]["dps"]
                    self.commands.append(dps)
                    self._send(c, m.cmd, b"", key)              # an empty "got it", then the change
                    self.press(**dps)
        except (OSError, ConnectionError, AssertionError):
            pass
        finally:
            if self._conn is c:
                self._conn = self._skey = None
            c.close()


if __name__ == "__main__":
    import sys
    fan = StandinFan(lock_after=int(sys.argv[1]) if len(sys.argv) > 1 else None, port=6668)
    print(f"stand-in fan on 127.0.0.1:6668, id {DEV_ID}, key {KEY}, locks after {fan.lock_after}", flush=True)
    while True:
        time.sleep(5)
        print(f"handshakes {fan.handshakes} knocks {fan.knocks} locked {fan.locked} {fan.dps}", flush=True)
