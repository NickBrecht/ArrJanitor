"""Sockets for the log targets. Each ``send`` either hands the entry over or raises OSError."""

from __future__ import annotations

import contextlib
import select
import socket
import ssl
import time
from typing import Protocol

from .encode import (
    SYSLOG_TCP_MAX,
    SYSLOG_UDP_MAX,
    Entry,
    gelf,
    gelf_datagrams,
    gelf_frame,
    syslog,
    syslog_frame,
)
from .target import LogTarget

CONNECT_TIMEOUT_S = 5.0
SEND_TIMEOUT_S = 5.0
RESOLVE_EVERY_S = 300.0


class Sender(Protocol):
    def send(self, entry: Entry) -> None: ...
    def close(self) -> None: ...


class UdpSender:
    """A connected socket: when nothing listens on the port, a host in the same network answers with ICMP, and the next
    call fails with ConnectionRefusedError. Without that answer a loss stays unnoticed."""

    def __init__(self, target: LogTarget) -> None:
        self.target = target
        self._sock: socket.socket | None = None
        self._until = 0.0

    def _socket(self) -> socket.socket:
        if self._sock is not None and time.monotonic() < self._until:
            return self._sock
        self.close()
        family, kind, proto, _, addr = socket.getaddrinfo(self.target.host, self.target.port, type=socket.SOCK_DGRAM)[0]
        s = socket.socket(family, kind, proto)
        s.settimeout(SEND_TIMEOUT_S)
        s.connect(addr)
        self._sock, self._until = s, time.monotonic() + RESOLVE_EVERY_S  # the name may point elsewhere later
        return s

    def datagrams(self, entry: Entry) -> list[bytes]:
        t = self.target
        if t.protocol.is_gelf:
            return gelf_datagrams(gelf(entry, t.source))
        return [syslog(entry, t.source, facility=t.facility, limit=SYSLOG_UDP_MAX)]

    def send(self, entry: Entry) -> None:
        try:
            for d in self.datagrams(entry):
                self._socket().send(d)
        except OSError:
            self.close()
            raise

    def refused(self, wait_s: float) -> bool:
        """True when the other side says that nothing listens there."""
        s = self._socket()
        s.settimeout(wait_s)
        try:
            s.recv(1)
        except ConnectionRefusedError:
            return True
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                s.settimeout(SEND_TIMEOUT_S)
        return False

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None


class TcpSender:
    def __init__(self, target: LogTarget) -> None:
        self.target = target
        self._sock: socket.socket | None = None

    def connect(self) -> None:
        t = self.target
        s = socket.create_connection((t.host, t.port), timeout=CONNECT_TIMEOUT_S)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            if t.tls:
                ctx = ssl.create_default_context()
                if not t.verify_tls:
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                s = ctx.wrap_socket(s, server_hostname=t.host)
            s.settimeout(SEND_TIMEOUT_S)
        except BaseException:
            s.close()
            raise
        self._sock = s

    def frame(self, entry: Entry) -> bytes:
        t = self.target
        if t.protocol.is_gelf:
            return gelf_frame(gelf(entry, t.source))
        return syslog_frame(syslog(entry, t.source, facility=t.facility, limit=SYSLOG_TCP_MAX), octet_counting=t.tls)

    def _closed_by_peer(self) -> bool:
        """The first write after the other side closed still succeeds and is lost, so look before writing."""
        s = self._sock
        if s is None:
            return False
        try:
            if not select.select([s], [], [], 0)[0]:
                return False
            s.setblocking(False)
            try:
                return s.recv(4096) == b""  # receivers send nothing; whatever comes is ignored
            except (BlockingIOError, ssl.SSLWantReadError):
                return False
            finally:
                s.settimeout(SEND_TIMEOUT_S)
        except (OSError, ValueError):
            return True

    def send(self, entry: Entry) -> None:
        if self._closed_by_peer():
            self.close()
        try:
            if self._sock is None:
                self.connect()
            assert self._sock is not None
            self._sock.sendall(self.frame(entry))
        except OSError:
            self.close()
            raise

    def close(self) -> None:
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None


def make_sender(target: LogTarget) -> UdpSender | TcpSender:
    return UdpSender(target) if target.protocol.is_udp else TcpSender(target)


def explain(target: LogTarget, exc: BaseException) -> str:
    """One sentence for the owner."""
    where = f"{target.host}:{target.port}"
    if isinstance(exc, socket.gaierror):
        return f"host name {target.host} not found"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"the TLS certificate of {where} is not trusted ({exc.verify_message})"
    if isinstance(exc, ssl.SSLError):
        return f"no TLS connection to {where}: does the input use TLS?"
    if isinstance(exc, ConnectionRefusedError):
        return f"nothing listens on {where} ({'UDP' if target.protocol.is_udp else 'TCP'})"
    if isinstance(exc, TimeoutError):
        return f"no answer from {where}"
    return f"sending to {where} failed ({type(exc).__name__})"
