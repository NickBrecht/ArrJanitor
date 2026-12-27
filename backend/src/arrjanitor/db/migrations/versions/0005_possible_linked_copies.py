"""candidate.possible_linked_copies and candidate.reclaimable_uncertain (SPEC 6.4 possible linked copies)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("candidate") as batch:
        batch.add_column(sa.Column("possible_linked_copies", sa.JSON(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("reclaimable_uncertain", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:  # not used by the app (SPEC 3 migration policy)
    with op.batch_alter_table("candidate") as batch:
        batch.drop_column("reclaimable_uncertain")
        batch.drop_column("possible_linked_copies")
