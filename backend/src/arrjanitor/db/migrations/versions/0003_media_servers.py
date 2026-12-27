"""media_server table and candidate.media_server_checks (Addendum 1)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import arrjanitor.db.types

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "media_server",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("url", sa.String(length=512), nullable=False),
        sa.Column("token", sa.String(length=255), nullable=False),
        sa.Column("path_mappings", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("verify_tls", sa.Boolean(), nullable=False),
        sa.Column("timeout_s", sa.Float(), nullable=False),
        sa.Column("created_at", arrjanitor.db.types.UTCDateTime(), nullable=False),
        sa.Column("updated_at", arrjanitor.db.types.UTCDateTime(), nullable=False),
        sa.Column("last_sync_at", arrjanitor.db.types.UTCDateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_file_count", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    with op.batch_alter_table("candidate") as batch:
        batch.add_column(sa.Column("media_server_checks", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    with op.batch_alter_table("candidate") as batch:
        batch.drop_column("media_server_checks")
    op.drop_table("media_server")
