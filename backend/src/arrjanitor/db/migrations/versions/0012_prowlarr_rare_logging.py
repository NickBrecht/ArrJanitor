"""Prowlarr (SPEC 5.9, 5.10), rare torrents (6.9), sending log events (11.1). Additive only: everything is off.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from arrjanitor.db.types import UTCDateTime

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "prowlarr",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("url", sa.String(length=512), nullable=False),
        sa.Column("api_key", sa.String(length=255), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("verify_tls", sa.Boolean(), nullable=False),
        sa.Column("timeout_s", sa.Float(), nullable=False),
        sa.Column("searches_per_day", sa.Integer(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.Column("last_ok_at", UTCDateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "indexer_pair",
        sa.Column("tracker_host", sa.String(length=255), nullable=False),
        sa.Column("indexer_id", sa.Integer(), nullable=True),
        sa.Column("indexer_name", sa.String(length=255), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("control_client_id", sa.Integer(), nullable=True),
        sa.Column("control_hash", sa.String(length=64), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("most_results", sa.Integer(), nullable=True),
        sa.Column("last_checked_at", UTCDateTime(), nullable=True),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("tracker_host"),
    )
    op.create_table(
        "listing_search",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("at", UTCDateTime(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("indexer_id", sa.Integer(), nullable=False),
        sa.Column("indexer_name", sa.String(length=255), nullable=False),
        sa.Column("control", sa.Boolean(), nullable=False),
        sa.Column("client_id", sa.Integer(), nullable=False),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=False),
        sa.Column("cause", sa.String(length=24), nullable=True),
        sa.Column("searches", sa.Integer(), nullable=False),
        sa.Column("results", sa.Integer(), nullable=False),
        sa.Column("same_title", sa.Integer(), nullable=False),
        sa.Column("by_hash", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_listing_search_torrent", "listing_search", ["client_id", "hash", "at"])
    op.create_index("ix_listing_search_indexer", "listing_search", ["indexer_id", "at"])
    op.create_table(
        "would_remove",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("client_id", sa.Integer(), nullable=False),
        sa.Column("client_name", sa.String(length=64), nullable=False),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("tracker_host", sa.String(length=255), nullable=True),
        sa.Column("tracker_message", sa.Text(), nullable=False),
        sa.Column("first_at", UTCDateTime(), nullable=False),
        sa.Column("reported_since", UTCDateTime(), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("outcome", sa.String(length=24), nullable=False),
        sa.Column("outcome_at", UTCDateTime(), nullable=False),
        sa.Column("last_seen_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_would_remove_torrent", "would_remove", ["client_id", "hash"], unique=True)
    op.create_table(
        "log_target",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("protocol", sa.String(length=16), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("tls", sa.Boolean(), nullable=False),
        sa.Column("verify_tls", sa.Boolean(), nullable=False),
        sa.Column("min_level", sa.String(length=8), nullable=False),
        sa.Column("include_names", sa.Boolean(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("torrent") as batch:
        batch.add_column(sa.Column("seeders", sa.Integer(), nullable=True))
    with op.batch_alter_table("rule") as batch:
        batch.add_column(sa.Column("rare_max_seeders", sa.Integer(), nullable=True))
    with op.batch_alter_table("candidate") as batch:
        batch.add_column(sa.Column("seeders", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("rare", sa.Boolean(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("auto_removal", sa.JSON(), nullable=True))
