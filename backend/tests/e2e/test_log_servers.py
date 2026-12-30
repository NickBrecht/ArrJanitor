"""The receivers of the log tests read the formats correctly and complain about wrong ones; otherwise "no secret found"
would mean nothing."""

from __future__ import annotations

import gzip
import json
import socket
import time

import pytest

from .log_servers import Tcp, Udp, event, octets

GELF = {"version": "1.1", "host": "h", "short_message": "m", "level": 6, "_aj_event": "action", "_aj_run_id": 3}


def test_gelf_chunks_and_compression():
    r = Udp()
    raw = gzip.compress(json.dumps(GELF).encode())
    half = len(raw) // 2
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as c:
        for n, part in ((1, raw[half:]), (0, raw[:half])):  # in the wrong order
            c.sendto(b"\x1e\x0f" + b"12345678" + bytes((n, 2)) + part, ("127.0.0.1", r.port))
        c.sendto(json.dumps(GELF).encode(), ("127.0.0.1", r.port))
    time.sleep(0.3)
    r.close()
    got = [event(f, "gelf_udp") for f in r.frames()]
    assert got == [{"event": "action", "run_id": 3, "message": "m", "level": 6}] * 2


def test_syslog_octet_counting():
    m = b'<14>1 2026-12-29T10:00:00.123Z nas arrjanitor - action [aj@32473 aj_run_id="3" aj_cause="a \\"b\\" \\]"] a b'
    r = Tcp()
    with socket.create_connection(("127.0.0.1", r.port)) as c:
        c.sendall(b"%d %s%d %s" % (len(m), m, len(m), m) + b"99 <14>1 cut")
    time.sleep(0.4)
    r.close()
    got = [event(f, "syslog_tcp") for f in r.frames()]
    assert got == [{"run_id": 3, "cause": 'a "b" ]', "message": "a b", "event": "action", "level": 6}] * 2


@pytest.mark.parametrize("wrong", [{"_id": 1}, {"run_id": 3}, {"_run_id": 3}, {"_list": ["a"]}, {"version": "1.0"}])
def test_wrong_gelf(wrong):
    with pytest.raises(AssertionError):
        event(json.dumps({**GELF, **wrong}).encode(), "gelf_tcp")


@pytest.mark.parametrize("raw", [b"<14>Dec 29 10:00:00 nas arrjanitor: text", b"plain text"])
def test_wrong_syslog(raw):
    with pytest.raises(AssertionError):
        event(raw, "syslog_udp")
    with pytest.raises(AssertionError):
        octets(raw + b"\n")
