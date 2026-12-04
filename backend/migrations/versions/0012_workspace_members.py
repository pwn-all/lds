"""Local workspace membership.

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("role", sa.String(length=8), nullable=False, server_default="owner"))


def downgrade() -> None:
    # Older versions treat every user as an administrator.
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM users WHERE role = 'member'")):
        raise RuntimeError("remove workspace members before downgrading LDS")
    op.drop_column("users", "role")
