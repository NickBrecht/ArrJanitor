"""candidate.data_group/group_waiting_for, audit_log.group (SPEC 5.6 X9-X11 data groups)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("candidate") as batch:
        batch.add_column(sa.Column("data_group", sa.JSON(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("group_waiting_for", sa.JSON(), nullable=False, server_default="[]"))
    with op.batch_alter_table("audit_log") as batch:
        batch.add_column(sa.Column("group", sa.String(length=160), nullable=True))
    op.create_index("ix_audit_group", "audit_log", ["group"])


def downgrade() -> None:  # not used by the app (SPEC 3 migration policy)
    op.drop_index("ix_audit_group", table_name="audit_log")
    with op.batch_alter_table("audit_log") as batch:
        batch.drop_column("group")
    with op.batch_alter_table("candidate") as batch:
        batch.drop_column("group_waiting_for")
        batch.drop_column("data_group")
