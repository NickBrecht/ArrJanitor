"""Remote logs: what arrives, what is cut or lost, and that logging never waits for the network."""

from __future__ import annotations

import logging
import re
import shutil
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from arrjanitor.integrations.logs import LogProtocol, LogTarget, RemoteLogHandler, send_test
from arrjanitor.integrations.logs.encode import (
    CHUNK_BYTES,
    CUT,
    MAX_BYTES,
    SYSLOG_UDP_MAX,
    Entry,
    gelf,
    gelf_datagrams,
    syslog,
)
from arrjanitor_mocks.log_receivers import TcpReceiver, UdpReceiver, free_port, self_signed, wait_until

P = LogProtocol
NAME = "Some.Private.Title.2020-GRP"
SECRET = "s3cr3tValue0123"


def target(protocol: LogProtocol, port: int, **kw: Any) -> LogTarget:
    return LogTarget(protocol, "127.0.0.1", port, source="nas", **kw)


@contextmanager
def logger(t: LogTarget, **kw: Any) -> Iterator[tuple[logging.Logger, RemoteLogHandler]]:
    h = RemoteLogHandler(t, backoff_first_s=0.02, backoff_max_s=0.1, **kw)
    log = logging.getLogger("arrjanitor.test_remote")
    log.setLevel(logging.DEBUG)
    log.propagate = False
    log.addHandler(h)
    try:
        yield log, h
    finally:
        log.removeHandler(h)
        log.propagate = True
        h.close()


# --------------------------------------------------------------------------------------------- GELF
def test_gelf_udp_entry() -> None:
    with UdpReceiver() as r, logger(target(P.GELF_UDP, r.port)) as (log, h):
        log.warning("client %s failed", "x", extra={"fields": {"client id": 3, "ok": False, "none": None, "_id": "a"}})
        r.wait(1)
        (m,) = r.gelf()
        assert wait_until(lambda: h.status().sent == 1)
    assert m["version"] == "1.1" and m["host"] == "nas" and m["short_message"] == "client x failed" and m["level"] == 4
    assert abs(m["timestamp"] - time.time()) < 5 and isinstance(m["timestamp"], float)
    assert m["_aj_client_id"] == 3 and m["_aj_ok"] == "false" and m["_aj_id"] == "a" and "_aj_none" not in m
    assert m["_aj_logger"] == "arrjanitor.test_remote" and "full_message" not in m
    extra = [k for k in m if k.startswith("_")]
    assert all(re.fullmatch(r"_aj_[\w.\-]+", k) for k in extra)  # never _id, _source or a receiver's own names


def test_gelf_udp_large_entry_is_chunked_and_whole() -> None:
    import random

    text = "".join(random.Random(1).choices("abcdefghijklmnopqrstuvwxyz0123456789 äß", k=7000))  # noqa: S311
    with UdpReceiver() as r, logger(target(P.GELF_UDP, r.port)) as (log, _):
        log.error("first line\n%s", text)
        r.wait(1)
        (m,) = r.gelf()
    assert len(r.datagrams) > 1 and all(len(d) <= CHUNK_BYTES for d in r.datagrams)
    assert m["short_message"] == "first line" and text in m["full_message"]


def test_a_lost_chunk_loses_the_entry_and_nobody_notices() -> None:
    big = "x" * 50 + "".join(chr(33 + i * 7 % 90) + str(i * 7919) for i in range(2500))
    with UdpReceiver(lose=frozenset({0})) as r, logger(target(P.GELF_UDP, r.port)) as (log, h):
        log.error("%s", big)
        log.error("small")
        assert wait_until(lambda: h.status().sent == 2)
        r.wait(1)
        assert [m["short_message"] for m in r.gelf()] == ["small"] and h.status().error is None


@pytest.mark.parametrize("n", [10, 3_000, 60_000, 500_000])
@pytest.mark.parametrize("char", ["a", '"', "\n", "ß", "😀"])
def test_gelf_size_is_bounded(n: int, char: str) -> None:
    import json

    e = Entry(1.0, 40, "l", "head\n" + char * n, char * n, {f"f{i}": char * n for i in range(20)})
    raw = gelf(e, "nas")
    assert len(raw) <= MAX_BYTES and json.loads(raw)["short_message"] == "head"
    assert 1 <= len(gelf_datagrams(raw)) <= 128


def test_gelf_tcp_reconnects_and_keeps_the_order() -> None:
    port = free_port("tcp")
    with logger(target(P.GELF_TCP, port)) as (log, h):
        log.info("one")
        assert wait_until(lambda: h.status().error is not None)
        assert "nothing listens on" in str(h.status().error) and h.status().queued == 1
        with TcpReceiver(framing="nul", port=port) as r:
            r.wait(1)
            r.drop_connections()
            time.sleep(0.05)
            for t in ("two", "three"):
                log.info(t)
            r.wait(3)
            assert [m["short_message"] for m in r.gelf()] == ["one", "two", "three"]
            assert wait_until(lambda: h.status().error is None and h.status().queued == 0)


# ------------------------------------------------------------------------------------------- syslog
LINE = re.compile(r"<(\d+)>1 (\S+Z) nas arrjanitor - (\S+) (-|\[.*?[^\\]\]) (.*)", re.DOTALL)


@pytest.mark.parametrize("protocol", [P.SYSLOG_UDP, P.SYSLOG_TCP])
def test_syslog_entry(protocol: LogProtocol) -> None:
    receiver = UdpReceiver() if protocol.is_udp else TcpReceiver(framing="line")
    with receiver as r, logger(target(protocol, r.port)) as (log, _):
        log.error("two\nlines ü", extra={"fields": {"q": 'a"b]c\\'}})
        log.debug("not sent: below the level")
        log.info("next")
        r.wait(2)
        one, two = (LINE.fullmatch(t) for t in r.text())
    assert one and two
    assert one[1] == str(16 * 8 + 3) and one[3] == "arrjanitor.test_remote" and one[5] == "two | lines ü"
    assert one[4] == r'[arrjanitor@32473 aj_q="a\"b\]c\\"]'
    assert two[1] == str(16 * 8 + 6) and two[4] == "-" and two[5] == "next"


def test_syslog_size_is_bounded() -> None:
    raw = syslog(Entry(1.0, 40, "l", "ß" * 5000, fields={"a": "x" * 3000}), "nas", facility=1, limit=SYSLOG_UDP_MAX)
    assert len(raw) <= SYSLOG_UDP_MAX and raw.decode().endswith(CUT)


# ---------------------------------------------------------------------------------------------- TLS
@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl program for a certificate")
def test_tls(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    cert, key = self_signed(tmp_path)
    with TcpReceiver(framing="octet", tls=(cert, key)) as r:
        untrusted = send_test(target(P.SYSLOG_TCP, r.port, tls=True))
        assert not untrusted.ok and "certificate" in untrusted.message
        with logger(target(P.SYSLOG_TCP, r.port, tls=True, verify_tls=False)) as (log, _):
            log.info("a\nb")
            log.info("c")
            assert [t.rsplit(" - ", 1)[1] for t in map(bytes.decode, r.wait(2))] == ["a | b", "c"]
        monkeypatch.setenv("SSL_CERT_FILE", str(cert))
        assert send_test(target(P.SYSLOG_TCP, r.port, tls=True)).ok
    with TcpReceiver(framing="nul") as r:
        res = send_test(target(P.GELF_TCP, r.port, tls=True))
        assert not res.ok


# ----------------------------------------------------------------------------- what must never be sent
def test_secrets_names_and_the_setup_token_stay_here() -> None:
    def fail() -> None:
        raise RuntimeError(f"{NAME}: password={SECRET}")

    with UdpReceiver() as r, logger(target(P.GELF_UDP, r.port)) as (log, _):
        log.warning("Setup token: %s", SECRET, extra={"no_redact": True})
        try:
            fail()
        except RuntimeError:
            log.exception(
                "%s failed, apikey=%s", NAME, SECRET, extra={"names": (NAME,), "fields": {"torrent": NAME, "k": "v"}}
            )
        r.wait(1)
        time.sleep(0.05)
        (m,) = r.gelf()
    assert SECRET not in str(m) and NAME not in str(m)
    assert m["short_message"].startswith("<name> failed") and m["_aj_torrent"] == "<name>" and "RuntimeError" in str(m)


def test_names_are_sent_when_the_owner_wants_them() -> None:
    with UdpReceiver() as r, logger(target(P.GELF_UDP, r.port, include_names=True)) as (log, _):
        log.info("removed %s", NAME, extra={"names": (NAME,)})
        r.wait(1)
        assert r.gelf()[0]["short_message"] == f"removed {NAME}"


# ------------------------------------------------------------------------------------- never in the way
class Stuck:
    def __init__(self) -> None:
        self.go = threading.Event()
        self.sent: list[Entry] = []

    def send(self, entry: Entry) -> None:
        self.go.wait(10)
        self.sent.append(entry)

    def close(self) -> None:
        pass


def test_a_stuck_server_never_blocks_and_losses_are_reported() -> None:
    s = Stuck()
    with logger(target(P.GELF_TCP, 1), sender=s, queue_size=100) as (log, h):
        started = time.monotonic()
        for i in range(5000):
            log.info("n%d", i)
        assert time.monotonic() - started < 3
        st = h.status()
        assert st.queued == 100 and st.dropped == 4900
        s.go.set()
        assert wait_until(lambda: h.status().queued == 0)
        lost = [e for e in s.sent if "were lost" in e.message]
        assert sum(int(e.fields["lost"]) for e in lost) == 4900
        assert [e.message for e in s.sent][-1] == "n4999"


def test_close_is_quick_when_the_server_is_away() -> None:
    h = RemoteLogHandler(target(P.GELF_TCP, free_port("tcp")))
    h.handle(logging.LogRecord("x", 40, "f", 1, "m", None, None))
    started = time.monotonic()
    h.close()
    assert time.monotonic() - started < 3 and not h._thread.is_alive()


def test_close_sends_what_is_left() -> None:
    with UdpReceiver() as r:
        h = RemoteLogHandler(target(P.GELF_UDP, r.port))
        for i in range(50):
            h.handle(logging.LogRecord("x", 40, "f", 1, f"m{i}", None, None))
        h.close()
        assert len(r.wait(50)) == 50


def test_its_own_troubles_do_not_feed_the_queue(capsys: pytest.CaptureFixture[str]) -> None:
    root = logging.getLogger()
    h = RemoteLogHandler(target(P.GELF_TCP, free_port("tcp")), backoff_first_s=0.01, backoff_max_s=0.01)
    root.addHandler(h)
    try:
        logging.getLogger("x").error("one")
        assert wait_until(lambda: h.status().error is not None)
        time.sleep(0.1)
        assert h.status().queued == 1
    finally:
        root.removeHandler(h)
        h.close()
    assert capsys.readouterr().err.count("nothing listens on") == 1  # said once, not at every try


# ---------------------------------------------------------------------------------------- test button
def test_test_button() -> None:
    with UdpReceiver() as r:
        res = send_test(target(P.GELF_UDP, r.port), wait_s=0.1)
        code = re.search(r'"([0-9a-f]{8})"', res.message)
        assert res.ok and code and "does not confirm" in res.message
        r.wait(1)
        assert code[1] in r.gelf()[0]["short_message"]
    with TcpReceiver(framing="line") as r:
        res = send_test(target(P.SYSLOG_TCP, r.port))
        assert res.ok and "accepted" in res.message
    for p, kind in ((P.GELF_UDP, "udp"), (P.GELF_TCP, "tcp")):
        res = send_test(target(p, free_port(kind)))
        assert not res.ok and "nothing listens on" in res.message
    res = send_test(LogTarget(P.GELF_UDP, "no-such-host.invalid", 12201))
    assert not res.ok and "not found" in res.message


@pytest.mark.parametrize(
    ("kw", "text"),
    [
        ({"host": "http://x"}, "without http"),
        ({"host": " "}, "enter a host"),
        ({"port": 0}, "port"),
        ({"tls": True}, "TLS needs TCP"),
        ({"facility": 24}, "facility"),
    ],
)
def test_invalid_targets(kw: dict[str, Any], text: str) -> None:
    t = LogTarget(**{"protocol": P.GELF_UDP, "host": "h", "port": 1, **kw})
    assert text in send_test(t).message
    with pytest.raises(ValueError, match=text):
        RemoteLogHandler(t)
