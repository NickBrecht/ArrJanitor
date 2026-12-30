"""Migration 0011: a 2.0.0-rc.5 database (0010) keeps its data, and the upgrade approves and removes nothing."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from arrjanitor.config import EnvConfig
from arrjanitor.db import models

from .conftest import Harness
from .movies import Movies, old
from .test_real_engine import rh  # noqa: F401 - fixture


def test_0010_with_data_migrates_and_back(env: EnvConfig) -> None:
    from alembic import command

    from arrjanitor.db.session import alembic_config, make_engine, migrate

    eng = make_engine(env.db_path)
    command.upgrade(alembic_config(eng), "0010")
    states = [("aa", "approved"), ("bb", "pending_approval"), ("cc", "waiting"), ("dd", "done")]
    with eng.begin() as conn:
        conn.exec_driver_sql(
            "insert into download_client (name, kind, url, enabled, verify_tls, timeout_s, created_at, updated_at)"
            " values ('d', 'deluge', 'http://127.0.0.1:1', 1, 1, 30, '2026-01-01', '2026-01-01')"
        )
        for h, status in states:
            conn.exec_driver_sql(
                "insert into candidate (client_id, hash, name, size_bytes, reclaimable_bytes, status, decision,"
                " superseded_at, delete_data, shares_data_with, instance_ids, media, reasons, created_at, updated_at,"
                " planned_action, decided_by) values (1, ?, 'x', 1, 0, ?, 'eligible', '2026-01-01', 0, '[]', '[]',"
                " '[]', '[]', '2026-01-01', '2026-01-01', 'remove_with_data', 'user:admin')",
                (h, status),
            )
    assert migrate(eng, backup_dir=env.backup_dir) == "0013"
    assert len(list(env.backup_dir.glob("arrjanitor-0010-*.db"))) == 1
    con = sqlite3.connect(env.db_path)
    got = con.execute(
        "select hash, status, decided_by, advance_approval, unmet, force_blockers, hit_and_run"
        " from candidate order by hash"
    ).fetchall()
    assert got == [(h, st, "user:admin", None, "[]", "[]", 0) for h, st in states]
    for table in ("job_state", "force_request"):
        assert con.execute(f"select count(*) from {table}").fetchone() == (0,)  # noqa: S608
    con.close()


def test_the_daily_check_does_nothing_after_the_upgrade(rh: Harness) -> None:  # noqa: F811
    """On by default, and still no run, no read and no removal: nothing is approved in advance."""
    m = Movies(rh)
    rh.patch("/api/v1/settings", {"full_scan_daily": False, "recheck_enabled": False})  # as an upgraded one (7.1 S5)
    rh.set_mode("manual")
    rh.scan()
    with rh.client.app.state.sessionmaker() as db:  # as left by rc.5
        db.query(models.JobState).delete()
        db.query(models.Candidate).one().unmet = []
        db.commit()
    settings = rh.client.get("/api/v1/settings").json()
    assert settings["daily_check_enabled"] is True and settings["daily_check_time"] == "04:00"
    m.now += timedelta(days=30)
    m.change(old(0), seeding_time=timedelta(days=40))
    assert m.tick() == 0
    m.now += timedelta(days=1)
    assert m.tick() == 0 and m.calls == []
    rh.scan()
    assert m.cand(old(0))["status"] == "pending_approval" and m.calls == []
