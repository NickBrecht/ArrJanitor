"""Log events (SPEC 11.1) to a log server: GELF or syslog RFC 5424, over UDP or TCP, TCP optionally with TLS.
Standard library only. Nobody waits for the network: a bounded queue in front, one thread behind."""

from .sink import RemoteLogSink

__all__ = ["RemoteLogSink"]
