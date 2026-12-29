"""Moves the clock of the e2e server process (never shipped, not in the image: only on PYTHONPATH of these tests).

The product has no switch for its clock on purpose. The daily check (SPEC 6.7) needs days, time zones and daylight
saving time, so the tests start the unchanged server with this module first on its path: Python imports
``sitecustomize`` before anything else. AJ_E2E_CLOCK names a file holding the offset in seconds; the test rewrites it
while the server runs. Only wall-clock time moves. Waits (``asyncio.sleep``, ``time.monotonic``) stay real.
"""

import ctypes
import datetime as _dt
import gc
import os
import time as _time

_FILE = os.environ.get("AJ_E2E_CLOCK")


def _offset() -> float:
    with open(_FILE) as f:
        return float(f.read() or 0)


if _FILE:
    _real_time, _real_ns = _time.time, _time.time_ns
    _time.time = lambda: _real_time() + _offset()
    _time.time_ns = lambda: _real_ns() + int(_offset() * 1e9)

    def _now(cls, tz=None):
        return cls.fromtimestamp(_time.time(), tz)

    def _utcnow(cls):
        return cls.fromtimestamp(_time.time(), _dt.UTC).replace(tzinfo=None)

    # The class itself must stay the same object (pydantic, SQLAlchemy and sqlite3 compare it), so the method is
    # replaced in the type's own namespace.
    _ns = gc.get_referents(_dt.datetime.__dict__)[0]
    _ns["now"], _ns["utcnow"] = classmethod(_now), classmethod(_utcnow)
    ctypes.pythonapi.PyType_Modified(ctypes.py_object(_dt.datetime))
    assert abs(_dt.datetime.now(_dt.UTC).timestamp() - _real_time() - _offset()) < 5, "the test clock does not work"
