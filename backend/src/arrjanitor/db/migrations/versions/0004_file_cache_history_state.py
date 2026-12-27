"""torrent file-list cache columns and arr_history_state (two-phase file fetch, persisted history sync)

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import arrjanitor.db.types

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("torrent") as batch:
        batch.add_column(sa.Column("files", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("file_sizes", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("files_for_name", sa.Text(), nullable=True))
        batch.add_column(sa.Column("files_for_size", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("files_fetched_at", arrjanitor.db.types.UTCDateTime(), nullable=True))
    op.create_table(
        "arr_history_state",
        sa.Column("instance_id", sa.Integer(), nullable=False),
        sa.Column("blob", sa.LargeBinary(), nullable=False),
        sa.Column("updated_at", arrjanitor.db.types.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["instance_id"], ["arr_instance.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("instance_id"),
    )


def downgrade() -> None:
    op.drop_table("arr_history_state")
    with op.batch_alter_table("torrent") as batch:
        for col in ("files_fetched_at", "files_for_size", "files_for_name", "file_sizes", "files"):
            batch.drop_column(col)
