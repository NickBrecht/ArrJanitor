"""Log events to a log server: what arrives, what is cut or lost, and that nobody ever waits for the network."""

from __future__ import annotations

import json
import random
import re
import shutil
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from arrjanitor.contracts.errors import ProtocolError
from arrjanitor.contracts.events import EventName, LogEvent, LogLevel, LogProtocol, LogTargetConfig
from arrjanitor.integrations.factory import make_log_sink
from arrjanitor.integrations.logs import RemoteLogSink, senders
from arrjanitor.integrations.logs.encode import (
    CHUNK_BYTES,
    CUT,
    MAX_BYTES,
    SYSLOG_TCP_MAX,
    SYSLOG_UDP_MAX,
    gelf,
    gelf_datagrams,
    syslog,
)
from arrjanitor_mocks.log_receivers import TcpReceiver, UdpReceiver, free_port, self_signed, wait_until

P = LogProtocol
T0 = datetime(2026, 12, 1, 12, 0, 0, 250_000, tzinfo=UTC)


def config(protocol: LogProtocol, port: int, **kw: Any) -> LogTargetConfig:
    return LogTargetConfig(**{"protocol": protocol, "host": "127.0.0.1", "port": port, **kw})


def event(message: str = "a sentence", level: LogLevel = LogLevel.INFO, **fields: Any) -> LogEvent:
    return LogEvent(T0, level, EventName.ACTION, message, fields)


@contextmanager
def sink(cfg: LogTargetConfig, **kw: Any) -> Iterator[RemoteLogSink]:
    s = RemoteLogSink(cfg, pause_first_s=0.02, pause_max_s=0.1, **kw)
    try:
        yield s
    finally:
        s.close()


@pytest.fixture(autouse=True)
def _source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(senders, "SOURCE", "nas")


# --------------------------------------------------------------------------------------------- GELF
def test_gelf_udp_event() -> None:
    e = event(
        "remove with data, candidate 12: ok",
        LogLevel.ERROR,
        run_id=3,
        dry_run=False,
        reason_codes=["a", "b"],
        counts={"removed": 2, "failed": 0},
        detail="two\nlines",
        cause=None,
    )
    with UdpReceiver() as r:
        s = make_log_sink(config(P.GELF_UDP, r.port))
        s.submit(e)
        r.wait(1)
        (m,) = r.gelf()
        assert wait_until(lambda: s.status().sent == 1 and s.status().last_sent_at is not None)
        s.close()
    version = m.pop("_aj_app_version")
    assert version
    assert m == {
        "version": "1.1",
        "host": "nas",
        "short_message": "remove with data, candidate 12: ok",
        "full_message": "two\nlines",
        "timestamp": T0.timestamp(),
        "level": 3,
        "_aj_app": "arrjanitor",
        "_aj_event": "action",
        "_aj_run_id": 3,
        "_aj_dry_run": "false",
        "_aj_reason_codes": "a, b",
        "_aj_counts_removed": 2,
        "_aj_counts_failed": 0,
    }


def test_large_event_is_chunked_and_whole() -> None:
    text = "".join(random.Random(1).choices("abcdefghijklmnopqrstuvwxyz0123456789 äß", k=7000))  # noqa: S311
    with UdpReceiver() as r, sink(config(P.GELF_UDP, r.port)) as s:
        s.submit(event(detail=text))
        r.wait(1)
        assert r.gelf()[0]["full_message"] == text
    assert len(r.datagrams) > 1 and all(len(d) <= CHUNK_BYTES for d in r.datagrams)


def test_a_lost_packet_loses_the_event_and_nobody_notices() -> None:
    text = "".join(random.Random(2).choices("abcdefghijklmnopqrstuvwxyz0123456789", k=7000))  # noqa: S311
    with UdpReceiver(lose=frozenset({0})) as r, sink(config(P.GELF_UDP, r.port)) as s:
        s.submit(event(detail=text))
        s.submit(event("small"))
        assert wait_until(lambda: s.status().sent == 2)
        r.wait(1)
        assert [m["short_message"] for m in r.gelf()] == ["small"] and s.status().last_error is None


@pytest.mark.parametrize("n", [10, 3_000, 60_000, 500_000])
@pytest.mark.parametrize("char", ["a", '"', "\n", "ß", "😀"])
def test_sizes_are_bounded(n: int, char: str) -> None:
    e = event("head " + char * n, detail=char * n, **{f"f{i}": char * n for i in range(20)})
    raw = gelf(e, "nas")
    assert len(raw) <= MAX_BYTES and json.loads(raw)["short_message"].startswith("head")
    assert 1 <= len(gelf_datagrams(raw)) <= 128
    for limit in (SYSLOG_UDP_MAX, SYSLOG_TCP_MAX):
        line = syslog(e, "nas", limit=limit)
        assert len(line) <= limit and b"head" in line and b"\n" not in line and 'aj_event="action"' in line.decode()


def test_gelf_tcp_reconnects_and_keeps_the_order(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    port = free_port("tcp")
    with sink(config(P.GELF_TCP, port)) as s:
        s.submit(event("one"))
        assert wait_until(lambda: s.status().last_error is not None)
        assert "nothing listens on" in str(s.status().last_error) and s.status().queued == 1
        time.sleep(0.15)
        with TcpReceiver(framing="nul", port=port) as r:
            r.wait(1)
            r.drop_connections()
            time.sleep(0.05)
            for t in ("two", "three"):
                s.submit(event(t))
            r.wait(3)
            assert [m["short_message"] for m in r.gelf()] == ["one", "two", "three"]
            assert wait_until(lambda: s.status().last_error is None and s.status().queued == 0)
            assert s.status().last_error_at is not None
    ours = [r.levelname for r in caplog.records if r.name.startswith("arrjanitor.integrations.logs")]
    assert ours == ["WARNING", "INFO"]  # one line when it starts, one when it ends, however many tries


# ------------------------------------------------------------------------------------------- syslog
LINE = re.compile(r"<(\d+)>1 (\S+Z) nas arrjanitor - (\S+) \[(.*?[^\\])\] (.*)", re.DOTALL)


@pytest.mark.parametrize("protocol", [P.SYSLOG_UDP, P.SYSLOG_TCP])
def test_syslog(protocol: LogProtocol) -> None:
    receiver = UdpReceiver() if protocol is P.SYSLOG_UDP else TcpReceiver(framing="octet")
    with receiver as r, sink(config(protocol, r.port)) as s:
        s.submit(event("two\nlines ü", LogLevel.WARNING, client_name='a"b]c\\'))
        s.submit(event("next", LogLevel.DEBUG))
        r.wait(2)
        one, two = (LINE.fullmatch(t) for t in r.text())
    assert one and two
    assert (one[1], one[2], one[3]) == (str(16 * 8 + 4), "2026-12-01T12:00:00.250Z", "action")
    assert one[4].startswith("arrjanitor@32473 ") and one[4].endswith(r'aj_client_name="a\"b\]c\\"')
    assert one[5] == "two lines ü"
    assert two[1] == str(16 * 8 + 7) and two[5] == "next"


def test_long_syslog_text_is_marked() -> None:
    assert syslog(event("ß" * 5000), "nas", limit=SYSLOG_UDP_MAX).decode().endswith(CUT)


# ---------------------------------------------------------------------------------------------- TLS
@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl program for a certificate")
def test_tls(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    cert, key = self_signed(tmp_path)
    with TcpReceiver(framing="octet", tls=(cert, key)) as r:
        with sink(config(P.SYSLOG_TCP, r.port, tls=True)) as s:
            assert "certificate" in str(s.send_test(event()))
        with sink(config(P.SYSLOG_TCP, r.port, tls=True, verify_tls=False)) as s:
            s.submit(event("a"))
            s.submit(event("b"))
            assert [t.decode()[-1] for t in r.wait(2)] == ["a", "b"]
        monkeypatch.setenv("SSL_CERT_FILE", str(cert))
        with sink(config(P.SYSLOG_TCP, r.port, tls=True)) as s:
            assert s.send_test(event()) is None
    with TcpReceiver(framing="nul") as r, sink(config(P.GELF_TCP, r.port, tls=True)) as s:
        assert s.send_test(event(), timeout_s=0.5) is not None


# ------------------------------------------------------------------------------------- never in the way
class Stuck:
    def __init__(self) -> None:
        self.go = threading.Event()
        self.sent: list[str] = []

    def send(self, event: LogEvent) -> None:
        self.go.wait(10)
        self.sent.append(event.message)

    def close(self) -> None:
        pass


def test_a_stuck_server_never_blocks() -> None:
    stuck = Stuck()
    with sink(config(P.GELF_TCP, 1), sender=stuck, queue_size=100) as s:
        started = time.monotonic()
        for i in range(5000):
            s.submit(event(f"n{i}"))
        assert time.monotonic() - started < 2
        st = s.status()
        assert st.queued == 100 and st.dropped == 4900
        stuck.go.set()
        assert wait_until(lambda: s.status().queued == 0)
        assert stuck.sent[-100:] == [f"n{i}" for i in range(4900, 5000)]  # the newest stay


@pytest.mark.parametrize("protocol", [P.GELF_TCP, P.GELF_UDP])
def test_close_is_quick_when_the_server_is_away(protocol: LogProtocol) -> None:
    s = RemoteLogSink(config(protocol, free_port("tcp" if protocol is P.GELF_TCP else "udp")))
    for _ in range(3):
        s.submit(event())
    started = time.monotonic()
    s.close()
    assert time.monotonic() - started < 3 and not s._thread.is_alive()
    s.submit(event())  # after the end: ignored
    s.close()


def test_close_sends_what_is_left() -> None:
    with UdpReceiver() as r:
        s = RemoteLogSink(config(P.GELF_UDP, r.port))
        for i in range(50):
            s.submit(event(f"m{i}"))
        s.close()
        assert len(r.wait(50)) == 50


# ---------------------------------------------------------------------------------------- test button
def test_send_test() -> None:
    with UdpReceiver() as r, sink(config(P.GELF_UDP, r.port)) as s:
        assert s.send_test(event("code 1234"), timeout_s=0.1) is None
        r.wait(1)
        assert r.gelf()[0]["short_message"] == "code 1234"
    with TcpReceiver(framing="octet") as r, sink(config(P.SYSLOG_TCP, r.port)) as s:
        assert s.send_test(event()) is None
    for p, kind in ((P.GELF_UDP, "udp"), (P.GELF_TCP, "tcp")):
        with sink(config(p, free_port(kind))) as s:  # type: ignore[arg-type]
            assert "nothing listens on" in str(s.send_test(event()))
    with sink(config(P.GELF_UDP, 12201, host="no-such-host.invalid")) as s:
        assert "not found" in str(s.send_test(event()))


@pytest.mark.parametrize(
    ("kw", "text"),
    [
        ({"host": "http://x"}, "without http"),
        ({"host": " "}, "enter a host"),
        ({"port": 0}, "port"),
        ({"tls": True}, "TLS needs TCP"),
    ],
)
def test_invalid_targets(kw: dict[str, Any], text: str) -> None:
    with pytest.raises(ProtocolError, match=text):
        make_log_sink(LogTargetConfig(**{"protocol": P.GELF_UDP, "host": "h", "port": 1, **kw}))


def test_a_server_that_comes_and_goes_is_reported_once_in_ten_minutes(caplog: pytest.LogCaptureFixture) -> None:
    class Flaky:
        """Refuses every second time."""

        n = 0

        def send(self, e: LogEvent) -> None:
            self.n += 1
            if self.n % 2:
                raise ConnectionResetError

        def close(self) -> None: ...

    now = [0.0]
    caplog.set_level("INFO", logger="arrjanitor.integrations.logs.sink")
    warnings = lambda: [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]  # noqa: E731
    with sink(config(P.SYSLOG_TCP, 9), sender=Flaky(), clock=lambda: now[0]) as s:
        for n in range(6):
            s.submit(event(str(n)))
            assert wait_until(lambda n=n: s.status().sent == n + 1)
        assert len(warnings()) == 1, warnings()
        assert sum("takes events again" in r.getMessage() for r in caplog.records) == 1
        now[0] = 601
        s.submit(event("later"))
        assert wait_until(lambda: s.status().sent == 7)
    assert len(warnings()) == 2 and "5 more interruptions" in warnings()[1]


@pytest.mark.parametrize("protocol", [P.GELF_TCP, P.SYSLOG_TCP])
def test_a_name_that_is_no_text_arrives_all_the_same(protocol: LogProtocol) -> None:
    with (
        TcpReceiver(framing="nul" if protocol is P.GELF_TCP else "octet") as got,
        sink(config(protocol, got.port)) as s,
    ):
        s.submit(event("one", torrent_name="Odd\udce9Name"))
        s.submit(event("two"))
        assert wait_until(lambda: s.status().sent == 2)


def test_an_event_that_cannot_be_encoded_is_dropped_and_blocks_nothing() -> None:
    class Picky:
        got: list[str] = []

        def send(self, e: LogEvent) -> None:
            if e.message == "bad":
                raise UnicodeEncodeError("utf-8", "x", 0, 1, "no")
            self.got.append(e.message)

        def close(self) -> None: ...

    with sink(config(P.GELF_UDP, 9), sender=Picky()) as s:
        for m in ("a", "bad", "b"):
            s.submit(event(m))
        assert wait_until(lambda: s.status().sent == 2)
        assert Picky.got == ["a", "b"] and s.status().dropped == 1 and s.status().queued == 0
        assert s.status().last_error is None, "the network is fine"
