"""Sockets for the log targets. Each ``send`` either hands the entry over or raises OSError."""

from __future__ import annotations

import contextlib
import select
import socket
import ssl
import time
from typing import Protocol

from arrjanitor.contracts.events import LogEvent, LogProtocol, LogTargetConfig

from .encode import (
    SYSLOG_TCP_MAX,
    SYSLOG_UDP_MAX,
    gelf,
    gelf_datagrams,
    gelf_frame,
    syslog,
    syslog_frame,
)

UDP = (LogProtocol.GELF_UDP, LogProtocol.SYSLOG_UDP)
GELF = (LogProtocol.GELF_UDP, LogProtocol.GELF_TCP)
TIMEOUT_S = 5.0
SOURCE = socket.gethostname() or "arrjanitor"  # the "host" of the events; in a container its host name
RESOLVE_EVERY_S = 300.0


class Sender(Protocol):
    def send(self, event: LogEvent) -> None: ...
    def close(self) -> None: ...


class UdpSender:
    """A connected socket: when nothing listens on the port, a host in the same network answers with ICMP, and the next
    call fails with ConnectionRefusedError. Without that answer a loss stays unnoticed."""

    def __init__(self, target: LogTargetConfig, *, timeout_s: float = TIMEOUT_S) -> None:
        self.target = target
        self.timeout_s = timeout_s
        self._sock: socket.socket | None = None
        self._until = 0.0

    def _socket(self) -> socket.socket:
        if self._sock is not None and time.monotonic() < self._until:
            return self._sock
        self.close()
        family, kind, proto, _, addr = socket.getaddrinfo(self.target.host, self.target.port, type=socket.SOCK_DGRAM)[0]
        s = socket.socket(family, kind, proto)
        s.settimeout(self.timeout_s)
        s.connect(addr)
        self._sock, self._until = s, time.monotonic() + RESOLVE_EVERY_S  # the name may point elsewhere later
        return s

    def datagrams(self, event: LogEvent) -> list[bytes]:
        t = self.target
        if t.protocol in GELF:
            return gelf_datagrams(gelf(event, SOURCE))
        return [syslog(event, SOURCE, limit=SYSLOG_UDP_MAX)]

    def send(self, event: LogEvent) -> None:
        try:
            for d in self.datagrams(event):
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
                s.settimeout(self.timeout_s)
        return False

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None


class TcpSender:
    def __init__(self, target: LogTargetConfig, *, timeout_s: float = TIMEOUT_S) -> None:
        self.target = target
        self.timeout_s = timeout_s
        self._sock: socket.socket | None = None

    def connect(self) -> None:
        t = self.target
        s = socket.create_connection((t.host, t.port), timeout=self.timeout_s)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            if t.tls:
                ctx = ssl.create_default_context()
                if not t.verify_tls:
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                s = ctx.wrap_socket(s, server_hostname=t.host)
            s.settimeout(self.timeout_s)
        except BaseException:
            s.close()
            raise
        self._sock = s

    def frame(self, event: LogEvent) -> bytes:
        t = self.target
        if t.protocol in GELF:
            return gelf_frame(gelf(event, SOURCE))
        return syslog_frame(syslog(event, SOURCE, limit=SYSLOG_TCP_MAX))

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
                s.settimeout(self.timeout_s)
        except (OSError, ValueError):
            return True

    def send(self, event: LogEvent) -> None:
        if self._closed_by_peer():
            self.close()
        try:
            if self._sock is None:
                self.connect()
            assert self._sock is not None
            self._sock.sendall(self.frame(event))
        except OSError:
            self.close()
            raise

    def close(self) -> None:
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None


def make_sender(target: LogTargetConfig, *, timeout_s: float = TIMEOUT_S) -> UdpSender | TcpSender:
    return (UdpSender if target.protocol in UDP else TcpSender)(target, timeout_s=timeout_s)


def invalid(target: LogTargetConfig) -> str | None:
    """Why this target cannot be used, None if it can."""
    host = target.host.strip()
    if not host or any(c.isspace() or c in "/@" for c in host):
        return "enter a host name or IP address, without http:// or a path"
    if not 1 <= target.port <= 65535:
        return "the port must be between 1 and 65535"
    if target.tls and target.protocol in UDP:
        return "TLS needs TCP"
    return None


def explain(target: LogTargetConfig, exc: BaseException) -> str:
    """One sentence for the owner."""
    where = f"{target.host}:{target.port}"
    if isinstance(exc, socket.gaierror):
        return f"host name {target.host} not found"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"the TLS certificate of {where} is not trusted ({exc.verify_message})"
    if isinstance(exc, ssl.SSLError):
        return f"no TLS connection to {where}: does the input use TLS?"
    if isinstance(exc, ConnectionRefusedError):
        return f"nothing listens on {where} ({'UDP' if target.protocol in UDP else 'TCP'})"
    if isinstance(exc, TimeoutError):
        return f"no answer from {where}"
    return f"sending to {where} failed ({type(exc).__name__})"
