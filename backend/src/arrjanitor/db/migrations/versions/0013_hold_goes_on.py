"""Outage holds that no longer end by time alone (SPEC 5.7 U5): what is known about each hold is kept. Torrents held now
stay held with the start they have.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-30
"""

import json
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("tracker_host_state") as batch:
        batch.add_column(sa.Column("hold_state", sa.JSON(), nullable=True))
    db = op.get_bind()
    rows = db.execute(
        sa.text(
            "select w.client_id, w.hash, w.since, w.baseline, t.tracker_hosts from unregistered_watch w"
            " join candidate c on c.client_id = w.client_id and c.hash = w.hash"
            " join torrent t on t.client_id = w.client_id and t.hash = w.hash"
            " where w.guard_released = 0 and w.since is not null and c.status in ('waiting', 'kept')"
            " and c.reasons like '%\"unregistered_tracker_hold\"%'"
        )
    ).all()
    states = db.execute(
        sa.text("select tracker_host, working, problems from tracker_host_state where hold in ('share', 'burst')")
    ).all()
    for host, working, problems in states:
        held = [r for r in rows if host in json.loads(r.tracker_hosts or "[]")]
        if not held:
            continue
        state = {
            # small enough that the hold goes on until torrents work again
            "size": min(working + problems + len(held), 10 * len(held)),
            "held": [[r.client_id, r.hash] for r in held],
            "trouble": [
                [r.client_id, r.hash, None if r.baseline else datetime.fromisoformat(r.since).replace(tzinfo=UTC).isoformat()]
                for r in held
            ],
        }
        db.execute(
            sa.text("update tracker_host_state set hold_state = :s where tracker_host = :h"),
            {"s": json.dumps(state), "h": host},
        )
