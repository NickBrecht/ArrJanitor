"""cross_seed_link table, torrent/candidate.cross_seed_parents (SPEC 5.6 superseded cross-seeds)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from arrjanitor.db.types import UTCDateTime

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cross_seed_link",
        sa.Column(
            "child_client_id", sa.Integer(), sa.ForeignKey("download_client.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("child_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "parent_client_id", sa.Integer(), sa.ForeignKey("download_client.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("parent_hash", sa.String(length=64), nullable=False),
        sa.Column("parent_name", sa.Text(), nullable=False),
        sa.Column("parent_size", sa.BigInteger(), nullable=False),
        sa.Column("parent_files", sa.JSON(), nullable=False),
        sa.Column("parent_file_sizes", sa.JSON(), nullable=False),
        sa.Column("parent_instance_ids", sa.JSON(), nullable=False),
        sa.Column("parent_media", sa.JSON(), nullable=False),
        sa.Column("parent_superseded", sa.Boolean(), nullable=False),
        sa.Column("parent_superseded_at", UTCDateTime(), nullable=True),
        sa.Column("parent_last_seen_at", UTCDateTime(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("child_client_id", "child_hash", "parent_client_id", "parent_hash"),
    )
    op.create_index("ix_cross_seed_link_parent", "cross_seed_link", ["parent_client_id", "parent_hash"])
    with op.batch_alter_table("torrent") as batch:
        batch.add_column(sa.Column("cross_seed_parents", sa.JSON(), nullable=False, server_default="[]"))
    with op.batch_alter_table("candidate") as batch:
        batch.add_column(sa.Column("cross_seed_parents", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:  # not used by the app (SPEC 3 migration policy)
    with op.batch_alter_table("candidate") as batch:
        batch.drop_column("cross_seed_parents")
    with op.batch_alter_table("torrent") as batch:
        batch.drop_column("cross_seed_parents")
    op.drop_index("ix_cross_seed_link_parent", table_name="cross_seed_link")
    op.drop_table("cross_seed_link")
