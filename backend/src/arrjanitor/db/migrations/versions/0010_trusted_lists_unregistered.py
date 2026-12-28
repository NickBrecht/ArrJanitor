"""Trusted torrent lists (SPEC 4.6), vanished torrents (6.4c), reappearance and confirmed removals (6.6, 7),
unregistered torrents (5.7). Additive only.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from arrjanitor.db.types import UTCDateTime

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vanished_torrent",
        sa.Column("client_id", sa.Integer(), nullable=False),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("save_path", sa.Text(), nullable=False),
        sa.Column("content_path", sa.Text(), nullable=False),
        sa.Column("files", sa.JSON(), nullable=True),
        sa.Column("file_sizes", sa.JSON(), nullable=True),
        sa.Column("last_seen_at", UTCDateTime(), nullable=False),
        sa.Column("vanished_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["download_client.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("client_id", "hash"),
    )
    op.create_table(
        "unregistered_watch",
        sa.Column("client_id", sa.Integer(), nullable=False),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("since", UTCDateTime(), nullable=True),
        sa.Column("scans", sa.Integer(), nullable=False),
        sa.Column("baseline", sa.Boolean(), nullable=False),
        sa.Column("guard_released", sa.Boolean(), nullable=False),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column("known_before", sa.Boolean(), nullable=False),
        sa.Column("message_key", sa.Text(), nullable=True),
        sa.Column("message_since", UTCDateTime(), nullable=True),
        sa.Column("message_scans", sa.Integer(), nullable=False),
        sa.Column("message_baseline", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["download_client.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("client_id", "hash"),
    )
    op.create_table(
        "tracker_host_state",
        sa.Column("tracker_host", sa.String(length=255), nullable=False),
        sa.Column("working", sa.Integer(), nullable=False),
        sa.Column("problems", sa.Integer(), nullable=False),
        sa.Column("unregistered", sa.Integer(), nullable=False),
        sa.Column("silent", sa.Integer(), nullable=False),
        sa.Column("healthy", sa.Boolean(), nullable=True),
        sa.Column("hold", sa.String(length=16), nullable=True),
        sa.Column("held", sa.Integer(), nullable=False),
        sa.Column("hold_since", UTCDateTime(), nullable=True),
        sa.Column("hold_until", UTCDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("tracker_host"),
    )
    op.create_table(
        "tracker_message_mark",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("message_key", sa.Text(), nullable=False),
        sa.Column("tracker_host", sa.String(length=255), nullable=False),
        sa.Column("meaning", sa.String(length=16), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("message_key", "tracker_host"),
    )
    with op.batch_alter_table("download_client") as batch:
        batch.add_column(sa.Column("list_hold", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("list_accepted", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("daemon_identity", sa.String(length=255), nullable=True))
    with op.batch_alter_table("torrent") as batch:
        batch.add_column(sa.Column("tracker_status", sa.JSON(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("tracker_count", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("trackers_read_at", UTCDateTime(), nullable=True))
    with op.batch_alter_table("candidate") as batch:
        batch.add_column(sa.Column("kind", sa.String(length=16), nullable=False, server_default="superseded"))
        batch.add_column(sa.Column("unregistered", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("owner_delete_data", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("shares_data_with_vanished", sa.JSON(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("reappeared_at", UTCDateTime(), nullable=True))
        batch.add_column(sa.Column("absent_since", UTCDateTime(), nullable=True))
        batch.add_column(sa.Column("removal_confirmed", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("requires_approval", sa.Boolean(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("unaccounted_files", sa.Integer(), nullable=False, server_default="0"))
