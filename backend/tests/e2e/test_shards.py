"""The shards CI uses (AJ_E2E_SHARD) must run every e2e test, each exactly once, and take about the same time."""

from __future__ import annotations

import json

import pytest

from .conftest import DURATIONS, UNKNOWN, seconds, shard


@pytest.mark.parametrize("count", [0, 1, 5, 6, 250])
@pytest.mark.parametrize("total", [1, 6, 7])
def test_every_test_is_in_exactly_one_shard(count, total):
    costs = [float(i * 37 % 90) for i in range(count)]
    parts = [shard(costs, i, total) for i in range(1, total + 1)]
    assert sorted(x for p in parts for x in p) == list(range(count))
    times = [sum(costs[i] for i in p) for p in parts]
    assert max(times) - min(times) <= 90


@pytest.mark.parametrize("index", [0, 7])
def test_a_wrong_shard_number_is_an_error(index):
    with pytest.raises(ValueError, match="shard"):
        shard([1.0] * 10, index, 6)


def test_measured_times_are_used():
    known = json.loads(DURATIONS.read_text())
    name, value = max(known.items(), key=lambda x: x[1])
    assert seconds([f"tests/e2e/{name}[a/b]", f"tests/e2e/{name}", "tests/e2e/test_x.py::test_new"]) != [UNKNOWN] * 3
    assert seconds([f"tests/e2e/{name}", "tests/e2e/test_x.py::test_new"]) == [value, UNKNOWN]
