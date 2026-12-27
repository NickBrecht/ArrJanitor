"""candidate.approval_revoked (SPEC 6.6 approval scope)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("candidate") as batch:
        batch.add_column(sa.Column("approval_revoked", sa.JSON(), nullable=True))


def downgrade() -> None:  # not used by the app (SPEC 3 migration policy)
    with op.batch_alter_table("candidate") as batch:
        batch.drop_column("approval_revoked")
