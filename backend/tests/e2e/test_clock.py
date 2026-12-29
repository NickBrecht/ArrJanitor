"""The moving clock of the daily-check tests really moves the server, and only its wall clock."""

from __future__ import annotations

import time
from datetime import datetime, timedelta

import pytest

from .safety import base, start


@pytest.mark.parametrize("backend_env", ["clocked"], indirect=True)
def test_the_server_and_its_scheduler_follow_the_clock(stack, mocks_mod, clock):
    s, _ = start(stack, base(mocks_mod), scan_interval_minutes=60)
    assert s.api.get("/runs")["total"] == 0, "the first scheduled scan is due 60 s after the start"
    real = time.monotonic()
    clock.forward(timedelta(days=40))
    while not (runs := s.api.page("/runs")):
        assert time.monotonic() - real < 40, "the scheduler did not notice"
        time.sleep(0.5)
    assert time.monotonic() - real < 40
    run = s.wait_run(runs[0]["id"])
    assert run["trigger"] == "scheduled" and run["status"] == "succeeded", run
    assert abs(datetime.fromisoformat(run["started_at"]) - clock.now()) < timedelta(minutes=2)
    s.backend.stop()
    s.backend.start()  # the offset survives a restart
    run = s.scan()
    assert abs(datetime.fromisoformat(run["started_at"]) - clock.now()) < timedelta(minutes=2)
