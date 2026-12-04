"""profile password: profiles.data_key

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-19 06:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("profiles", sa.Column("data_key", sa.JSON(), nullable=True))


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT count(*) FROM profiles WHERE data_key IS NOT NULL")).scalar():
        # the column holds each password profile's only key: without it data.sealed cannot be opened
        raise RuntimeError("profiles have a password: remove them first (lds profile password <id> --remove)")
    with op.batch_alter_table("profiles") as batch:
        batch.drop_column("data_key")
