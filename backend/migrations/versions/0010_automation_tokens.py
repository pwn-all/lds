"""automation tokens: api_tokens.scope (full | automation)

An automation token reaches only the routes of lds.api.scopes; every existing token keeps full rights.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-20 07:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("api_tokens", sa.Column("scope", sa.String(16), nullable=False, server_default="full"))


def downgrade() -> None:
    # an automation token would get full rights without its scope: such tokens go with the column
    op.get_bind().execute(sa.text("DELETE FROM api_tokens WHERE scope != 'full'"))
    with op.batch_alter_table("api_tokens") as batch:
        batch.drop_column("scope")
