"""Where and how to send the log."""

from __future__ import annotations

import logging
import socket
from dataclasses import dataclass, field
from enum import StrEnum


class LogProtocol(StrEnum):
    GELF_UDP = "gelf_udp"  # default: needs no connection, cannot slow anything down; losses go unnoticed
    GELF_TCP = "gelf_tcp"
    SYSLOG_UDP = "syslog_udp"
    SYSLOG_TCP = "syslog_tcp"

    @property
    def is_udp(self) -> bool:
        return self in (LogProtocol.GELF_UDP, LogProtocol.SYSLOG_UDP)

    @property
    def is_gelf(self) -> bool:
        return self in (LogProtocol.GELF_UDP, LogProtocol.GELF_TCP)


@dataclass(frozen=True, slots=True)
class LogTarget:
    protocol: LogProtocol
    host: str
    port: int
    tls: bool = False  # TCP only
    verify_tls: bool = True
    min_level: int = logging.INFO
    source: str = field(default_factory=lambda: socket.gethostname() or "arrjanitor")  # the "host" the entries show
    include_names: bool = False  # torrent names; off: replaced by "<name>"
    facility: int = 16  # syslog: local0

    def problem(self) -> str | None:
        """Why this target cannot be used, None if it can."""
        if not self.host.strip() or any(c.isspace() or c in "/@" for c in self.host.strip()):
            return "enter a host name or IP address, without http:// or a path"
        if not 1 <= self.port <= 65535:
            return "the port must be between 1 and 65535"
        if self.tls and self.protocol.is_udp:
            return "TLS needs TCP"
        if not 0 <= self.facility <= 23:
            return "the syslog facility must be between 0 and 23"
        return None
