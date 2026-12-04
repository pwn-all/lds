"""network check history

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-19 12:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "network_checks",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("network_id", sa.String(length=36), nullable=True),
        sa.Column("trigger", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["network_id"], ["networks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("network_checks", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_network_checks_network_id"), ["network_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_network_checks_created_at"), ["created_at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("network_checks", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_network_checks_created_at"))
        batch_op.drop_index(batch_op.f("ix_network_checks_network_id"))
    op.drop_table("network_checks")
