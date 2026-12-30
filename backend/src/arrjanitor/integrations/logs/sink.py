"""The queue and the sending thread (contracts.events.LogSink)."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from datetime import UTC, datetime

from arrjanitor.contracts.errors import ProtocolError
from arrjanitor.contracts.events import LogEvent, LogSinkStatus, LogTargetConfig

from .senders import Sender, UdpSender, explain, invalid, make_sender

QUEUE_SIZE = 10_000
PAUSE_FIRST_S = 1.0
PAUSE_MAX_S = 60.0
UDP_ANSWER_S = 1.0  # how long a test waits for "nothing listens here"

log = logging.getLogger(__name__)  # local lines only: services.events never sends lines of this package


class RemoteLogSink:
    """An event that was being sent when a TCP connection broke may be lost or arrive twice."""

    def __init__(
        self,
        config: LogTargetConfig,
        *,
        queue_size: int = QUEUE_SIZE,
        sender: Sender | None = None,
        pause_first_s: float = PAUSE_FIRST_S,
        pause_max_s: float = PAUSE_MAX_S,
    ) -> None:
        problem = invalid(config)
        if problem:
            raise ProtocolError(f"log server: {problem}")
        self.config = config
        self._sender = sender or make_sender(config)
        self._queue: deque[LogEvent] = deque()
        self._size = max(1, queue_size)
        self._cond = threading.Condition()
        self._first, self._max = pause_first_s, pause_max_s
        self._stop = False
        self._deadline = 0.0
        self._sent = self._dropped = 0
        self._failing = False
        self._lost_before = 0  # dropped when the current failure began
        self._last_sent: datetime | None = None
        self._error: str | None = None
        self._error_at: datetime | None = None
        self._thread = threading.Thread(target=self._run, name="log-sender", daemon=True)
        self._thread.start()

    def submit(self, event: LogEvent) -> None:
        with self._cond:
            if self._stop:
                return
            if len(self._queue) >= self._size:
                self._queue.popleft()
                self._dropped += 1
            self._queue.append(event)
            self._cond.notify()

    def status(self) -> LogSinkStatus:
        with self._cond:
            return LogSinkStatus(
                queued=len(self._queue),
                sent=self._sent,
                dropped=self._dropped,
                last_sent_at=self._last_sent,
                last_error=self._error,
                last_error_at=self._error_at,
            )

    def send_test(self, event: LogEvent, timeout_s: float = 5.0) -> str | None:
        sender = make_sender(self.config, timeout_s=timeout_s)
        try:
            sender.send(event)
            if isinstance(sender, UdpSender) and sender.refused(min(timeout_s, UDP_ANSWER_S)):
                raise ConnectionRefusedError
        except Exception as exc:  # noqa: BLE001 - whatever it is, it is the answer
            return explain(self.config, exc)
        finally:
            sender.close()
        return None

    def close(self, timeout_s: float = 2.0) -> None:
        with self._cond:
            if not self._stop:
                self._stop, self._deadline = True, time.monotonic() + timeout_s
            self._cond.notify_all()
        self._thread.join(timeout_s + 0.5)

    # --------------------------------------------------------------------------------------- sending thread
    def _run(self) -> None:
        pause = self._first
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._queue or self._stop)
                if self._stop and (not self._queue or time.monotonic() >= self._deadline):
                    break
                event = self._queue[0]
            try:
                self._sender.send(event)
            except Exception as exc:  # noqa: BLE001 - whatever it is, the app keeps running
                self._failed(exc)
                with self._cond:
                    if self._stop:
                        break
                    self._cond.wait_for(lambda: self._stop, timeout=pause)
                pause = min(self._max, pause * 2)
                continue
            pause = self._first
            self._worked(event)
        self._sender.close()

    def _worked(self, event: LogEvent) -> None:
        with self._cond:
            if self._queue and self._queue[0] is event:  # else it was pushed out while being sent
                self._queue.popleft()
            self._sent += 1
            self._last_sent = datetime.now(UTC)
            recovered, self._failing, self._error = self._failing, False, None
            lost = self._dropped - self._lost_before
        if recovered:
            log.info("log server %s:%d takes events again, %d were lost", self.config.host, self.config.port, lost)

    def _failed(self, exc: Exception) -> None:
        text = explain(self.config, exc)
        with self._cond:
            new = not self._failing
            if new:
                self._failing, self._lost_before = True, self._dropped
            self._error, self._error_at = text, datetime.now(UTC)
        if new:
            log.warning("log events do not arrive: %s", text)
