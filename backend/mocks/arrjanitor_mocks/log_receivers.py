"""Receivers for remote logs on 127.0.0.1: UDP (GELF chunks reassembled) and TCP (NUL, line or octet-counted frames),
TCP optionally with TLS. They only collect.

    with UdpReceiver() as r: ...; r.wait(1); r.gelf()[0]["short_message"]
    with TcpReceiver(framing="nul") as r: ...
"""

from __future__ import annotations

import contextlib
import gzip
import json
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Literal

Framing = Literal["nul", "line", "octet"]


class _Receiver:
    def __init__(self) -> None:
        self.messages: list[bytes] = []
        self.cond = threading.Condition()
        self.port = 0

    def add(self, raw: bytes) -> None:
        with self.cond:
            self.messages.append(raw)
            self.cond.notify_all()

    def wait(self, n: int, timeout_s: float = 5.0) -> list[bytes]:
        """At least ``n`` messages, or whatever came within the time."""
        with self.cond:
            self.cond.wait_for(lambda: len(self.messages) >= n, timeout=timeout_s)
            return list(self.messages)

    def gelf(self) -> list[dict[str, Any]]:
        with self.cond:
            return [json.loads(m) for m in self.messages]

    def text(self) -> list[str]:
        with self.cond:
            return [m.decode() for m in self.messages]


class UdpReceiver(_Receiver):
    """``lose``: numbers (from 0) of datagrams that never arrive."""

    def __init__(self, *, port: int = 0, lose: frozenset[int] = frozenset()) -> None:
        super().__init__()
        self.lose = lose
        self.datagrams: list[bytes] = []
        self._chunks: dict[bytes, dict[int, bytes]] = {}
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("127.0.0.1", port))
        self._sock.settimeout(0.05)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> UdpReceiver:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(2)
        self._sock.close()

    def _run(self) -> None:
        n = -1
        while not self._stop.is_set():
            try:
                raw = self._sock.recv(65535)
            except TimeoutError:
                continue
            n += 1
            self.datagrams.append(raw)
            if n in self.lose:
                continue
            if raw[:2] == b"\x1e\x0f":
                got = self._chunks.setdefault(raw[2:10], {})
                got[raw[10]] = raw[12:]
                if len(got) < raw[11]:
                    continue
                self._chunks.pop(raw[2:10])
                raw = b"".join(got[i] for i in range(raw[11]))
            self.add(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)


class TcpReceiver(_Receiver):
    def __init__(self, *, framing: Framing, port: int = 0, tls: tuple[Path, Path] | None = None) -> None:
        super().__init__()
        self.framing = framing
        self._ctx: ssl.SSLContext | None = None
        if tls is not None:
            self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self._ctx.load_cert_chain(*map(str, tls))
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", port))
        self._srv.listen()
        self._srv.settimeout(0.05)
        self.port = self._srv.getsockname()[1]
        self.connections: list[socket.socket] = []
        self._stop = threading.Event()
        self._threads = [threading.Thread(target=self._accept, daemon=True)]

    def __enter__(self) -> TcpReceiver:
        self._threads[0].start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self.drop_connections()
        for t in self._threads:
            t.join(2)
        self._srv.close()

    def drop_connections(self) -> None:
        for c in self.connections:
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_RDWR)
            c.close()
        self.connections.clear()

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                c, _ = self._srv.accept()
                c.settimeout(5)
                if self._ctx is not None:
                    c = self._ctx.wrap_socket(c, server_side=True)
            except OSError:  # nobody connected, or the TLS handshake failed
                continue
            self.connections.append(c)
            t = threading.Thread(target=self._read, args=(c,), daemon=True)
            self._threads.append(t)
            t.start()

    def _read(self, c: socket.socket) -> None:
        buf = b""
        while not self._stop.is_set():
            try:
                data = c.recv(65535)
            except TimeoutError:
                continue
            except (OSError, ValueError):
                return
            if not data:
                return
            buf = self._split(buf + data)

    def _split(self, buf: bytes) -> bytes:
        while True:
            if self.framing == "octet":
                head, sep, rest = buf.partition(b" ")
                if not sep or len(rest) < int(head):
                    return buf
                self.add(rest[: int(head)])
                buf = rest[int(head) :]
                continue
            end = b"\x00" if self.framing == "nul" else b"\n"
            one, sep, rest = buf.partition(end)
            if not sep:
                return buf
            self.add(one)
            buf = rest


def self_signed(directory: Path) -> tuple[Path, Path]:
    """A throw-away certificate for 127.0.0.1 (needs the openssl program)."""
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(  # noqa: S603
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1"]  # noqa: S607
        + ["-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key), "-out", str(cert)],
        check=True,
        capture_output=True,
    )
    return cert, key


def free_port(kind: Literal["udp", "tcp"]) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM if kind == "udp" else socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_until(check: Any, timeout_s: float = 5.0) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return bool(check())
