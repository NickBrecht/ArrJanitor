from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from arrjanitor.api.schemas import CandidateStatus as S
from arrjanitor.contracts.models import ActionStatus, Mode, tracker_hosts
from arrjanitor.contracts.models import DecisionStatus as D
from arrjanitor.services.lifecycle import next_status, status_when_not_superseded
from arrjanitor.services.urls import UrlError, check_target, normalize_service_url, same_origin


@pytest.mark.parametrize(
    "url,expected",
    [
        ("http://127.0.0.1:8989/", "http://127.0.0.1:8989"),
        ("https://NAS.local:7878/radarr/", "https://nas.local:7878/radarr"),
        ("http://192.168.1.10:8112", "http://192.168.1.10:8112"),
        ("http://[::1]:9091", "http://[::1]:9091"),
    ],
)
def test_url_normalize_ok(url: str, expected: str) -> None:
    assert normalize_service_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "ftp://127.0.0.1",
        "file:///etc/passwd",
        "http://user:pw@127.0.0.1",
        "http://127.0.0.1/?apikey=x",
        "http://127.0.0.1/#x",
        "http://169.254.169.254/latest/meta-data",
        "http://[fe80::1]/",
        "http://0.0.0.0:80",
        "http://metadata.google.internal/",
        "http://224.0.0.1",
        "http://127.0.0.1:99999",
        "http:///x",
        "http://[::ffff:169.254.169.254]/",
    ],
)
def test_url_rejected(url: str) -> None:
    with pytest.raises(UrlError):
        normalize_service_url(url)


def test_check_target_resolves_and_blocks_link_local() -> None:
    check_target("http://127.0.0.1:1")  # loopback allowed
    check_target("http://no-such-host.invalid")  # unresolvable passes; the client will fail
    with pytest.raises(UrlError):
        check_target("http://169.254.169.254")


def test_same_origin() -> None:
    assert same_origin("http://a:80/x", "http://A/y")
    assert not same_origin("http://a:8989", "http://b:8989")
    assert not same_origin("http://a", "https://a")


def test_tracker_hosts_never_keep_path() -> None:
    assert tracker_hosts(("https://T.example.org./announce/x", "https://t.example.org/y")) == ("t.example.org",)
    assert tracker_hosts(("https://T.example.org/announce/PASSKEY", "udp://x.org:6969", "garbage", "")) == (
        "t.example.org",
        "x.org",
    )


def test_lifecycle_table() -> None:
    assert next_status(None, D.KEEP, Mode.AUTO) is S.KEPT
    assert next_status(None, D.WAITING, Mode.AUTO) is S.WAITING
    assert next_status(None, D.ELIGIBLE, Mode.REPORT) is S.ELIGIBLE
    assert next_status(None, D.ELIGIBLE, Mode.MANUAL) is S.PENDING_APPROVAL
    assert next_status(S.APPROVED, D.ELIGIBLE, Mode.MANUAL) is S.APPROVED  # deferred by cap
    assert next_status(S.APPROVED, D.WAITING, Mode.MANUAL) is S.WAITING  # approval revoked
    assert next_status(S.FAILED, D.ELIGIBLE, Mode.MANUAL) is S.PENDING_APPROVAL  # needs new approval
    assert next_status(S.ELIGIBLE, D.ELIGIBLE, Mode.AUTO, ActionStatus.OK) is S.DONE
    assert next_status(S.ELIGIBLE, D.ELIGIBLE, Mode.AUTO, ActionStatus.GONE) is S.GONE
    assert next_status(S.ELIGIBLE, D.ELIGIBLE, Mode.AUTO, ActionStatus.FAILED) is S.FAILED
    for sticky in (S.SKIPPED, S.EXCLUDED, S.DONE, S.GONE):
        assert next_status(sticky, D.ELIGIBLE, Mode.AUTO) is sticky
        assert status_when_not_superseded(sticky, False) is sticky
    assert status_when_not_superseded(S.WAITING, True) is S.NOT_SUPERSEDED
    assert status_when_not_superseded(S.WAITING, False) is S.GONE


def test_next_run(env) -> None:  # noqa: ANN001
    from arrjanitor.db import models
    from arrjanitor.db.session import make_engine, make_sessionmaker, migrate
    from arrjanitor.scheduler import compute_next_run
    from arrjanitor.services.bootstrap import seed_defaults

    eng = make_engine(env.db_path)
    migrate(eng)
    factory = make_sessionmaker(eng)
    start = datetime(2026, 12, 1, tzinfo=UTC)
    with factory() as db:
        seed_defaults(db)
        assert compute_next_run(db, start) is None  # no admin, no sources: the scheduler waits
        db.add(models.AdminUser(username="admin", password_hash="x"))
        db.add(models.ArrInstance(name="tv", kind="sonarr", url="http://127.0.0.1:1", api_key="k"))
        db.commit()
        assert compute_next_run(db, start) is None  # still no download client
        client = models.DownloadClient(name="d", kind="deluge", url="http://127.0.0.1:2", password="p")
        db.add(client)
        db.commit()
        assert compute_next_run(db, start) == start + timedelta(seconds=60)
        client.enabled = False
        db.commit()
        assert compute_next_run(db, start) is None  # only disabled clients
        client.enabled = True
        db.commit()
        db.add(models.Run(trigger="manual", mode="report", started_at=start + timedelta(hours=2)))
        db.commit()
        db.get(models.Setting, "full_scan_daily").value = False
        db.commit()
        assert compute_next_run(db, start) == start + timedelta(hours=3)
        db.get(models.Setting, "scheduler_enabled").value = False
        db.commit()
        assert compute_next_run(db, start) is None


def test_log_redaction() -> None:
    from arrjanitor.logging_setup import redact

    assert "s3cr3t" not in redact("GET /api/v3/history?apikey=s3cr3t&page=1")
    assert "hunter2" not in redact('{"password": "hunter2"}')
    assert "pw" not in redact("http://user:pw@host:8112/json")
    assert "abcdef0123456789abcdef0123" not in redact("https://t.org/announce/abcdef0123456789abcdef0123")
    assert redact("nothing secret here") == "nothing secret here"


def test_apply_path_mappings() -> None:
    from arrjanitor.contracts.models import PathMapping as P
    from arrjanitor.contracts.models import apply_path_mappings as apply

    m = (P("/data/media", "/media"), P("/data/media/tv", "/tv"))
    assert apply("/data/media/movies/x.mkv", m) == "/media/movies/x.mkv"
    assert apply("/data/media/tv/s/e.mkv", m) == "/tv/s/e.mkv"  # longest prefix wins
    assert apply("/data/media2/x.mkv", m) == "/data/media2/x.mkv"  # whole components only
    assert apply("/data/media//movies/../movies/x.mkv", m) == "/media/movies/x.mkv"
    assert apply("/other/x.mkv", ()) == "/other/x.mkv"


def test_approval_covers_only_equal_or_less_destructive_actions() -> None:
    from arrjanitor.services.lifecycle import approval_covers

    assert approval_covers("remove_with_data", True, "remove_with_data", True)
    assert approval_covers("remove_with_data", True, "remove_keep_data", False)
    assert approval_covers("remove_keep_data", False, "pause", False)
    assert approval_covers("pause", False, "tag", False)
    assert approval_covers("remove_keep_data", False, None, False)  # not actionable now
    assert not approval_covers("remove_keep_data", False, "remove_with_data", True)
    assert not approval_covers("tag", False, "pause", False)
    assert not approval_covers("pause", False, "remove_keep_data", False)
    assert not approval_covers(None, False, "remove_keep_data", False)
    assert not approval_covers("unknown", False, "tag", False)
