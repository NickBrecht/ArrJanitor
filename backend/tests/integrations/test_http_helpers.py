from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from arrjanitor.contracts.errors import ProtocolError
from arrjanitor.integrations.common import epoch_to_dt, parse_dt, sanitize_tracker, seconds
from arrjanitor.integrations.http import RetryPolicy, parse_base_url, safe_url


@pytest.mark.parametrize(
    ("url", "base"),
    [
        ("http://127.0.0.1:8989", "http://127.0.0.1:8989"),
        ("http://127.0.0.1:8989/", "http://127.0.0.1:8989"),
        ("127.0.0.1:8989", "http://127.0.0.1:8989"),
        ("HTTP://Host.Example:8989/sonarr/", "http://host.example:8989/sonarr"),
        ("http://h:8989/sonarr/api/v3", "http://h:8989/sonarr"),
        ("http://h:8989/sonarr/api/v3/", "http://h:8989/sonarr"),
        ("http://h:8989/api", "http://h:8989"),
        ("https://h/sonarr?apikey=SECRET#x", "https://h/sonarr"),
        ("http://[::1]:8989", "http://[::1]:8989"),
    ],
)
def test_parse_base_url(url: str, base: str) -> None:
    assert parse_base_url(url, strip_suffixes=("/api/v3", "/api")).base == base


def test_parse_base_url_userinfo_is_split_off() -> None:
    b = parse_base_url("http://user:p%40ss@h:8080/x")
    assert (b.base, b.username, b.password) == ("http://h:8080/x", "user", "p@ss")


@pytest.mark.parametrize("url", ["ftp://h", "http://", "http://h:99999", ""])
def test_parse_base_url_rejects(url: str) -> None:
    with pytest.raises(ProtocolError) as e:
        parse_base_url(url)
    assert url not in str(e.value) or not url


def test_safe_url_drops_query_and_userinfo() -> None:
    assert safe_url("http://u:pw@h:1/a/b?apikey=K") == "http://h:1/a/b"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-26T13:08:52Z", datetime(2026, 12, 26, 13, 8, 52, tzinfo=UTC)),
        ("2026-12-26T13:08:52.1234567Z", datetime(2026, 12, 26, 13, 8, 52, 123456, tzinfo=UTC)),
        ("2026-12-26T14:08:52+01:00", datetime(2026, 12, 26, 13, 8, 52, tzinfo=UTC)),
        ("2026-12-26T13:08:52", datetime(2026, 12, 26, 13, 8, 52, tzinfo=UTC)),
        ("0001-01-01T00:00:00Z", None),
        ("garbage", None),
        (None, None),
        (12, None),
    ],
)
def test_parse_dt(value: object, expected: datetime | None) -> None:
    assert parse_dt(value) == expected


def test_epoch_and_seconds_sentinels() -> None:
    assert epoch_to_dt(0) is None
    assert epoch_to_dt(-1) is None
    assert epoch_to_dt(4294967295) is None
    assert epoch_to_dt(1_700_000_000) == datetime.fromtimestamp(1_700_000_000, UTC)
    assert seconds(-1) is None
    assert seconds("90") == timedelta(seconds=90)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://tracker.example.org/0123456789abcdef/announce?passkey=abc", "https://tracker.example.org"),
        ("udp://Tracker.Example.org:6969/announce", "udp://tracker.example.org:6969"),
        ("http://user:pass@t.example.org:8080/a", "http://t.example.org:8080"),
        ("** [DHT] **", None),
        ("", None),
        (None, None),
        ("http://[bad", None),
    ],
)
def test_sanitize_tracker(url: object, expected: str | None) -> None:
    assert sanitize_tracker(url) == expected


def test_retry_policy_backoff() -> None:
    p = RetryPolicy(attempts=5, base_delay_s=0.5, factor=2, max_delay_s=3, jitter=0)
    assert [p.delay(n) for n in (1, 2, 3, 4)] == [0.5, 1.0, 2.0, 3.0]
    assert p.delay(1, retry_after=2.5) == 2.5
