"""retired_torrent (last-seen torrents of removed download clients), candidate.shares_data_with_unread (SPEC 6.4b), torrent.file_list_problem (4.4)

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from arrjanitor.db.types import UTCDateTime

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "retired_torrent",
        sa.Column("former_client_id", sa.Integer(), nullable=False),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("client_name", sa.String(length=64), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("save_path", sa.Text(), nullable=False),
        sa.Column("content_path", sa.Text(), nullable=False),
        sa.Column("files", sa.JSON(), nullable=True),
        sa.Column("file_sizes", sa.JSON(), nullable=True),
        sa.Column("last_seen_at", UTCDateTime(), nullable=False),
        sa.Column("retired_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("former_client_id", "hash"),
    )
    with op.batch_alter_table("candidate") as batch:
        batch.add_column(sa.Column("shares_data_with_unread", sa.JSON(), nullable=False, server_default="[]"))
    with op.batch_alter_table("torrent") as batch:
        batch.add_column(sa.Column("file_list_problem", sa.Text(), nullable=True))


def downgrade() -> None:  # not used by the app (SPEC 3 migration policy)
    with op.batch_alter_table("torrent") as batch:
        batch.drop_column("file_list_problem")
    with op.batch_alter_table("candidate") as batch:
        batch.drop_column("shares_data_with_unread")
    op.drop_table("retired_torrent")
