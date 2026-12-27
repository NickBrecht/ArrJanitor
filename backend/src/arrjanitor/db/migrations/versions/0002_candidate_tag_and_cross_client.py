"""candidate.action_tag and candidate.shares_data_with_other_clients

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("candidate") as batch:
        batch.add_column(sa.Column("shares_data_with_other_clients", sa.JSON(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("action_tag", sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("candidate") as batch:
        batch.drop_column("action_tag")
        batch.drop_column("shares_data_with_other_clients")
