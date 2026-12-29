"""Migration 0010: a 2.0.0-rc.4 database (0009) with data keeps it, and upgrading makes nothing newly eligible."""

from __future__ import annotations

import sqlite3

import pytest

from arrjanitor.config import EnvConfig
from arrjanitor.db import models

from .conftest import Harness
from .test_real_engine import OLD_HASH, rh  # noqa: F401 - fixture
from .test_trusted_lists import db_of, superseded_movie


def test_0009_with_data_migrates(env: EnvConfig) -> None:
    from alembic import command

    from arrjanitor.db.session import alembic_config, make_engine, migrate

    eng = make_engine(env.db_path)
    command.upgrade(alembic_config(eng), "0009")
    with eng.begin() as conn:
        conn.exec_driver_sql(
            "insert into download_client (name, kind, url, enabled, verify_tls, timeout_s, created_at, updated_at)"
            " values ('d', 'deluge', 'http://127.0.0.1:1', 1, 1, 30, '2026-01-01', '2026-01-01')"
        )
        for h, status in (("aa", "gone"), ("bb", "done"), ("cc", "approved")):
            conn.exec_driver_sql(
                "insert into candidate (client_id, hash, name, size_bytes, reclaimable_bytes, status, decision,"
                " superseded_at, delete_data, shares_data_with, instance_ids, media, reasons, created_at, updated_at,"
                " planned_action, decided_by) values (1, ?, 'x', 1, 0, ?, 'eligible', '2026-01-01', 0, '[]', '[]',"
                " '[]', '[]', '2026-01-01', '2026-01-01', 'remove_with_data', 'user:admin')",
                (h, status),
            )
            conn.exec_driver_sql(
                "insert into torrent (client_id, hash, name, size_bytes, state, progress, save_path, content_path,"
                " tracker_hosts, tags, arr_instance_ids, superseded, headline_reason, reasons, first_seen_at,"
                " last_seen_at) values (1, ?, 'x', 1, 'seeding', 1, '/d', '/d/x', '[]', '[]', '[]', 1, 'superseded',"
                " '[]', '2026-01-01', '2026-01-01')",
                (h,),
            )
    assert migrate(eng, backup_dir=env.backup_dir) == "0011"
    assert len(list(env.backup_dir.glob("arrjanitor-0009-*.db"))) == 1
    con = sqlite3.connect(env.db_path)
    assert con.execute(
        "select hash, status, decided_by, kind, unregistered, owner_delete_data, shares_data_with_vanished,"
        " reappeared_at, absent_since, removal_confirmed from candidate order by hash"
    ).fetchall() == [
        (h, st, "user:admin", "superseded", None, None, "[]", None, None, None)
        for h, st in (("aa", "gone"), ("bb", "done"), ("cc", "approved"))
    ]
    assert con.execute("select distinct tracker_status, tracker_count, trackers_read_at from torrent").fetchall() == [
        ("[]", None, None)
    ]
    assert con.execute("select list_hold, list_accepted, daemon_identity from download_client").fetchone() == (
        None,
        None,
        None,
    )
    for table in ("vanished_torrent", "unregistered_watch", "tracker_message_mark", "tracker_host_state"):
        assert con.execute(f"select count(*) from {table}").fetchone() == (0,)  # noqa: S608
    con.close()


@pytest.mark.parametrize("status", ["gone", "done"])
def test_upgrade_makes_nothing_newly_eligible(rh: Harness, status: str) -> None:  # noqa: F811
    """rc.4 left ``gone``/``done`` candidates alone for good, also when the torrent is in the client again."""
    cid = superseded_movie(rh, cross_seed=False)
    rh.scan()
    with db_of(rh) as db:  # as migrated from rc.4: no absent_since, no removal_confirmed
        db.query(models.Candidate).one().status = status
        db.commit()
    rh.set_mode("auto")
    for _ in range(3):
        rh.scan()
    cand = rh.candidates()[0]
    assert cand["hash"] == OLD_HASH and rh.world.clients[cid].calls == []
    if status == "done":
        assert cand["status"] == "done"
    else:  # the documented exception (SPEC Q11): evaluated again, after a new grace period
        assert cand["status"] == "waiting" and "grace_not_elapsed" in str(cand["reasons"])
        assert cand["reappeared_at"] is not None
