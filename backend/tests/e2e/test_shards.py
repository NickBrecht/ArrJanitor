"""The shards CI uses (AJ_E2E_SHARD) must run every e2e test, each exactly once."""

from __future__ import annotations

import pytest

from .conftest import shard


@pytest.mark.parametrize("count", [0, 1, 5, 6, 250])
@pytest.mark.parametrize("total", [1, 6, 7])
def test_every_test_is_in_exactly_one_shard(count, total):
    parts = [shard(count, i, total) for i in range(1, total + 1)]
    assert sorted(x for p in parts for x in p) == list(range(count))
    assert max(map(len, parts)) - min(map(len, parts)) <= 1


@pytest.mark.parametrize("index", [0, 7])
def test_a_wrong_shard_number_is_an_error(index):
    with pytest.raises(ValueError, match="shard"):
        shard(10, index, 6)
