"""Sending the log to another system: GELF (UDP, TCP) and syslog RFC 5424 (UDP, TCP), TCP optionally with TLS.

    handler = RemoteLogHandler(LogTarget(protocol=LogProtocol.GELF_UDP, host="logs.example.org", port=12201))
    logging.getLogger().addHandler(handler); ...; handler.close()

Logging never waits for the network: a record goes into a bounded queue, one thread sends it. Standard library only.
"""

from .handler import RemoteLogHandler, RemoteLogStatus, send_test
from .target import LogProtocol, LogTarget

__all__ = ["LogProtocol", "LogTarget", "RemoteLogHandler", "RemoteLogStatus", "send_test"]
