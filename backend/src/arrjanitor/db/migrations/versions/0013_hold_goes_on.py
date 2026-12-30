"""Outage holds that no longer end by time alone (SPEC 5.7 U5): which torrents are held is kept. Torrents held now stay
held with the start they have.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("unregistered_watch") as batch:
        batch.add_column(sa.Column("held", sa.Boolean(), nullable=False, server_default="0"))
    op.execute(
        "update unregistered_watch set held = 1 where guard_released = 0 and exists (select 1 from candidate c"
        " where c.client_id = unregistered_watch.client_id and c.hash = unregistered_watch.hash"
        " and c.status in ('waiting', 'kept') and c.reasons like '%\"unregistered_tracker_hold\"%')"
    )
