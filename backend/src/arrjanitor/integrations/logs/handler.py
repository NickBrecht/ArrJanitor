"""The logging handler: bounded queue in front, one sending thread behind."""

from __future__ import annotations

import logging
import secrets
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from arrjanitor.contracts.models import ConnectionTestResult
from arrjanitor.logging_setup import message_parts, redact

from .encode import Entry, field_value
from .senders import Sender, UdpSender, explain, make_sender
from .target import LogTarget

QUEUE_SIZE = 10_000
BACKOFF_FIRST_S = 1.0
BACKOFF_MAX_S = 300.0
NAME_HIDDEN = "<name>"
UDP_TEST_WAIT_S = 1.0


@dataclass(frozen=True, slots=True)
class RemoteLogStatus:
    queued: int
    sent: int
    dropped: int  # queue was full
    last_sent_at: datetime | None
    error: str | None  # why sending fails right now, None while it works
    failing_since: datetime | None


class RemoteLogHandler(logging.Handler):
    """``emit`` never blocks, never raises and never touches the network.

    Per record (``extra=``): ``fields`` = structured values, sent as own fields; ``names`` = torrent names occurring in
    the message, traceback or fields, replaced by "<name>" unless the target includes them; ``no_redact`` records (the
    setup token) are dropped. When the queue is full the oldest entry goes, and the number lost is reported once sending
    works again. An entry that was being sent when a TCP connection broke may be lost or arrive twice."""

    def __init__(
        self,
        target: LogTarget,
        *,
        queue_size: int = QUEUE_SIZE,
        sender: Sender | None = None,
        backoff_first_s: float = BACKOFF_FIRST_S,
        backoff_max_s: float = BACKOFF_MAX_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(target.min_level)
        problem = target.problem()
        if problem:
            raise ValueError(problem)
        self.target = target
        self._sender = sender or make_sender(target)
        self._queue: deque[Entry] = deque()
        self._size = max(1, queue_size)
        self._cond = threading.Condition()
        self._first, self._max = backoff_first_s, backoff_max_s
        self._clock = clock
        self._stop = False
        self._deadline = 0.0
        self._sent = self._dropped = self._unreported = 0
        self._last_sent: float | None = None
        self._error: str | None = None
        self._failing_since: float | None = None
        self._thread = threading.Thread(target=self._run, name="log-sender", daemon=True)
        self._thread.start()

    # --------------------------------------------------------------------------------------- caller's thread
    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "no_redact", False) or threading.current_thread() is self._thread:
            return
        try:
            entry = self._entry(record)
        except Exception:  # noqa: BLE001 - logging must never break the caller
            return
        self._put(entry)

    def _entry(self, record: logging.LogRecord) -> Entry:
        message, trace = message_parts(record)
        names = [] if self.target.include_names else _names(getattr(record, "names", ()))
        fields: dict[str, str | int | float] = {}
        given = getattr(record, "fields", None)
        for k, v in given.items() if isinstance(given, dict) else ():
            value = field_value(v)
            if value is not None:
                fields[str(k)] = _hide(redact(value), names) if isinstance(value, str) else value
        return Entry(record.created, record.levelno, record.name, _hide(message, names), _hide(trace, names), fields)

    def _put(self, entry: Entry) -> None:
        with self._cond:
            if self._stop:
                return
            if len(self._queue) >= self._size:
                self._queue.popleft()
                self._dropped += 1
                self._unreported += 1
            self._queue.append(entry)
            self._cond.notify()

    def status(self) -> RemoteLogStatus:
        with self._cond:
            return RemoteLogStatus(
                queued=len(self._queue),
                sent=self._sent,
                dropped=self._dropped,
                last_sent_at=_dt(self._last_sent),
                error=self._error,
                failing_since=_dt(self._failing_since),
            )

    def close(self, timeout_s: float = 2.0) -> None:
        """Send what is left for at most ``timeout_s`` seconds, then stop."""
        with self._cond:
            self._stop = True
            self._deadline = time.monotonic() + timeout_s
            self._cond.notify_all()
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout_s + 0.5)
        super().close()

    # --------------------------------------------------------------------------------------- sending thread
    def _run(self) -> None:
        delay = self._first
        while True:
            with self._cond:
                while not self._queue and not self._stop:
                    self._cond.wait()
                if self._stop and (not self._queue or time.monotonic() >= self._deadline):
                    break
                entry, lost = self._queue[0], self._unreported
            try:
                if lost:
                    self._sender.send(self._lost_entry(lost))
                    with self._cond:
                        self._unreported -= lost
                self._sender.send(entry)
            except Exception as exc:  # noqa: BLE001 - whatever it is, the app keeps running
                self._failed(exc)
                with self._cond:
                    if self._stop:
                        break
                    self._cond.wait_for(lambda: self._stop, timeout=delay)
                delay = min(self._max, delay * 2)
                continue
            delay = self._first
            self._worked(entry)
        self._sender.close()

    def _lost_entry(self, n: int) -> Entry:
        text = f"{n} log entries were lost: the log server could not be reached or was too slow"
        return Entry(self._clock(), logging.WARNING, __name__, text, fields={"lost": n})

    def _worked(self, entry: Entry) -> None:
        with self._cond:
            if self._queue and self._queue[0] is entry:  # else it was pushed out while being sent
                self._queue.popleft()
            self._sent += 1
            self._last_sent = self._clock()
            recovered = self._error is not None
            self._error = self._failing_since = None
        if recovered:
            _local_note(f"log server {self.target.host}:{self.target.port}: sending works again")

    def _failed(self, exc: Exception) -> None:
        text = explain(self.target, exc)
        with self._cond:
            changed = text != self._error
            self._error = text
            self._failing_since = self._failing_since or self._clock()
        if changed:
            _local_note(f"log server: {text}; ArrJanitor keeps trying")


def _names(value: Any) -> list[str]:
    raw = [value] if isinstance(value, str) else list(value) if isinstance(value, Iterable) else []
    return sorted({n for n in raw if isinstance(n, str) and n.strip()}, key=len, reverse=True)


def _hide(text: str, names: list[str]) -> str:
    for n in names:
        text = text.replace(n, NAME_HIDDEN)
    return text


def _dt(epoch: float | None) -> datetime | None:
    return datetime.fromtimestamp(epoch, UTC) if epoch is not None else None


def _local_note(text: str) -> None:
    """Straight to the container output, not through logging: that would put it into the failing queue."""
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S,000")
    print(f"{stamp} WARNING {__name__}: {text}", file=sys.stderr, flush=True)  # noqa: T201


def send_test(target: LogTarget, *, wait_s: float = UDP_TEST_WAIT_S) -> ConnectionTestResult:
    """Send one entry with a random code to look for. TCP: the entry was handed over. UDP: nobody confirms receipt, so
    the message says "sent", never "received"."""
    problem = target.problem()
    if problem:
        return ConnectionTestResult(ok=False, message=f"Log server: {problem}")
    code = secrets.token_hex(4)
    where = f"{target.host}:{target.port}"
    sender = make_sender(target)
    try:
        sender.send(
            Entry(time.time(), logging.INFO, __name__, f"ArrJanitor test message {code}", fields={"test_code": code})
        )
        if isinstance(sender, UdpSender) and sender.refused(wait_s):
            raise ConnectionRefusedError
    except OSError as exc:
        return ConnectionTestResult(ok=False, message=f"Log server: {explain(target, exc)}")
    finally:
        sender.close()
    if target.protocol.is_udp:
        text = f'Sent to {where}. UDP does not confirm receipt: search your log server for "{code}"'
    else:
        text = f'{where} accepted the test message. Search your log server for "{code}" to see that it was stored'
    return ConnectionTestResult(ok=True, message=text)
