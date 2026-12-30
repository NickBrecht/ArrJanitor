"""Receivers of log events on 127.0.0.1, and hostile ones (SPEC 11.1). Written from the RFCs and the GELF text, not
from the sender's code. They keep the raw bytes: what matters is what left the machine, readable or not."""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import re
import socket
import struct
import threading
import time
import zlib
from typing import Any

SYSLOG = re.compile(
    rb"<(?P<pri>\d{1,3})>1 (?P<ts>\S+) (?P<host>\S+) (?P<app>\S+) (?P<proc>\S+) (?P<msgid>\S+) "
    rb"(?P<sd>-|(?:\[(?:[^\]\\]|\\.)*\])+)(?: (?:\xef\xbb\xbf)?(?P<msg>.*))?",
    re.DOTALL,
)


class Udp:
    def __init__(self, port: int = 0) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4_000_000)
        self.sock.bind(("127.0.0.1", port))
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.got: list[bytes] = []
        self.open = True
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        while self.open:
            with contextlib.suppress(TimeoutError, OSError):
                self.got.append(self.sock.recv(65535))

    def close(self) -> None:
        self.open = False
        self.thread.join(2)
        self.sock.close()

    def frames(self) -> list[bytes]:
        """Whole messages: chunks joined, compression undone."""
        out: list[bytes] = []
        parts: dict[bytes, dict[int, bytes]] = {}
        for raw in list(self.got):
            if raw[:2] == b"\x1e\x0f":
                have = parts.setdefault(raw[2:10], {})
                have[raw[10]] = raw[12:]
                if len(have) < raw[11]:
                    continue
                raw = b"".join(have[i] for i in range(raw[11]))
            out.append(unpacked(raw))
        return out


class Tcp:
    """``how``: collect; silent (accepts, never reads); full (never accepts); reset (closes hard at once); garbage
    (answers every connection with random bytes, reads nothing useful)."""

    def __init__(self, how: str = "collect", port: int = 0) -> None:
        self.how, self.got, self.accepted = how, {}, 0
        self.keep: list[socket.socket] = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if how != "collect":
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(0 if how == "full" else 16)
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.open = True
        if how == "full":  # fill the queue of waiting connections, so that connecting hangs
            for _ in range(3):
                c = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                c.setblocking(False)
                c.connect_ex(("127.0.0.1", self.port))
                self.keep.append(c)
        else:
            threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while self.open:
            try:
                c, _ = self.sock.accept()
            except (TimeoutError, OSError):
                continue
            self.accepted += 1
            self.keep.append(c)
            if self.how == "reset":
                c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                c.close()
            elif self.how != "silent":
                threading.Thread(target=self._talk, args=(c, self.accepted), daemon=True).start()

    def _talk(self, c: socket.socket, n: int) -> None:
        c.settimeout(0.1)
        while self.open:
            try:
                if self.how == "garbage":
                    c.sendall(b"HTTP/1.1 400 Bad\x00\r\n" + os.urandom(2000))
                data = c.recv(65535)
            except TimeoutError:
                continue
            except OSError:
                return
            if not data:
                return
            self.got[n] = self.got.get(n, b"") + data

    def close(self) -> None:
        self.open = False
        for c in self.keep:
            with contextlib.suppress(OSError):
                c.close()
        self.sock.close()

    def raw(self) -> bytes:
        return b"\n".join(self.got.values())

    def frames(self) -> list[bytes]:
        out: list[bytes] = []
        for data in list(self.got.values()):
            if data[:1].isdigit():
                out += octets(data)
            else:  # GELF ends with NUL; syslog without TLS may send one message per line (RFC 6587 3.4.2)
                *whole, _ = data.split(b"\n" if data[:1] == b"<" else b"\x00")
                out += [x for x in whole if x]
        return out


def octets(data: bytes) -> list[bytes]:
    """RFC 6587 octet counting: "<length> <message>", nothing between the messages."""
    out = []
    while data:
        head, sep, rest = data.partition(b" ")
        assert sep and head.isdigit(), f"no octet count: {data[:80]!r}"
        n = int(head)
        if len(rest) < n:
            break  # still on its way
        out.append(rest[:n])
        data = rest[n:]
    return out


def unpacked(raw: bytes) -> bytes:
    if raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    if raw[:1] == b"\x78" and raw[:1] != b"{":
        with contextlib.suppress(zlib.error):
            return zlib.decompress(raw)
    return raw


def event(frame: bytes, protocol: str) -> dict[str, Any]:
    """One message as a flat dict of its fields: ``event``, ``message``, ``level`` (syslog number) and the rest. Fails
    when the message breaks the format."""
    if protocol.startswith("gelf"):
        x = json.loads(frame)
        assert x["version"] == "1.1" and x["host"] and x["short_message"] and "_id" not in x, x
        assert all(k.startswith("_aj_") for k in x if k.startswith("_")), "no name of ours may meet one of the receiver"
        extra = {k for k in x if not k.startswith("_")} - {
            "version", "host", "short_message", "full_message", "timestamp", "level",
        }  # fmt: skip
        assert not extra and isinstance(x.get("level"), int) and 0 <= x["level"] <= 7, x
        assert all(re.fullmatch(r"_[\w.\-]+", k) for k in x if k.startswith("_")), x
        assert all(isinstance(v, str | int | float) for v in x.values()), "GELF knows only texts and numbers"
        if "timestamp" in x:
            assert abs(x["timestamp"] - time.time()) < 5 * 86400, x
        out = {k[1:].removeprefix("aj_"): v for k, v in x.items() if k.startswith("_")}
        out |= {"detail": x["full_message"]} if "full_message" in x else {}
        return {**out, "message": x["short_message"], "level": x["level"]}
    m = SYSLOG.fullmatch(frame)
    assert m, f"not RFC 5424: {frame[:200]!r}"
    assert m["app"] == b"arrjanitor" and int(m["pri"]) <= 191 and re.match(rb"\d{4}-\d\d-\d\dT[\d:.]+(Z|[+-])", m["ts"])
    pairs = re.findall(rb' ([!-<>-~]+)="((?:[^"\\\]]|\\.)*)"', m["sd"])
    fields = {k.decode().removeprefix("aj_"): re.sub(rb"\\(.)", rb"\1", v).decode() for k, v in pairs}
    out: dict[str, Any] = {k: int(v) if re.fullmatch(r"-?\d{1,15}", v) else v for k, v in fields.items()}
    return {"event": m["msgid"].decode(), **out, "message": (m["msg"] or b"").decode(), "level": int(m["pri"]) % 8}


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
