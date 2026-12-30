"""Makes the e2e server log what a test wants (never shipped, only on PYTHONPATH of these tests).

A bug anywhere may log any text: a torrent name in an exception, a URL with a key. The tests of what leaves the machine
(SPEC 11.1) need such lines on demand. AJ_E2E_LOG_BOMB names a file; when it appears, the server logs its lines
(a JSON list of {"logger", "text", "how", "times"}) from a thread of its own and removes the file.
"""

import json
import logging
import os
import threading
import time

_FILE = os.environ.get("AJ_E2E_LOG_BOMB")


def _raise(text):
    try:
        raise ValueError(text)
    except ValueError as exc:
        raise RuntimeError("while handling: " + text) from exc


def _write(line):
    log, text = logging.getLogger(line["logger"]), line["text"]
    for _ in range(line.get("times", 1)):
        if line["how"] == "message":
            log.warning(text)
        elif line["how"] == "args":
            log.error("failed for %s (%r)", text, {"detail": text})
        elif line["how"] == "stack":
            log.warning("where", stack_info=True, exc_info=ValueError(text))
        else:
            try:
                _raise(text)
            except RuntimeError:
                log.exception("unexpected error")


def _watch():
    while True:
        time.sleep(0.1)
        if os.path.exists(_FILE):
            with open(_FILE) as f:
                lines = json.load(f)
            for line in lines:
                _write(line)
            os.remove(_FILE)


if _FILE:
    threading.Thread(target=_watch, daemon=True).start()
