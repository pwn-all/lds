"""Client Hints brand lists LDS wrote become the build's own

Before this migration the bundled templates, Device Lab and the profile editor wrote Chromium with the GREASE entry of
Chromium 131 ("Not_A Brand"/24) into client_hints.brands and full_version_list; Chromium 157 sends "Not-A.Brand"/99.
A list of only Chromium and GREASE entries is dropped, so patch 0001 (ch_build_grease) sends the build's own lists;
an empty list next to such a list was the old schema default and goes too. Both lists empty is a non-Chromium
identity (Device Lab: Safari, Firefox, Edge UAs) and stays empty.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-19 06:00:00.000000
"""

import re
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

GREASE = re.compile(r"^Not[ ():\-./;=?_]A[ ():\-./;=?_]Brand$")  # chrome_ranges.CH_GREASE_BRAND
KEYS = ("brands", "full_version_list")


def builds_own(ch: dict[str, Any]) -> bool:
    """Drop the brand lists of `ch` that LDS wrote; True when something changed."""
    if all(ch.get(k) == [] for k in KEYS):
        return False

    def lds(b: Any) -> bool:
        return isinstance(b, dict) and (b.get("brand") == "Chromium" or bool(GREASE.match(str(b.get("brand")))))

    gone = [k for k in KEYS if isinstance(ch.get(k), list) and all(lds(b) for b in ch[k])]
    for k in gone:
        del ch[k]
    return bool(gone)


def upgrade() -> None:
    conn = op.get_bind()
    for table, column, nested in (("profiles", "environment", False), ("device_templates", "data", True)):
        t = sa.table(table, sa.column("id", sa.String), sa.column(column, sa.JSON))
        for row_id, doc in conn.execute(sa.select(t.c.id, t.c[column])).all():
            env = (doc or {}).get("environment") if nested else doc
            ch = env.get("client_hints") if isinstance(env, dict) else None
            if isinstance(ch, dict) and builds_own(ch):
                conn.execute(t.update().where(t.c.id == row_id).values({column: doc}))


def downgrade() -> None:
    pass  # the dropped lists carried Chromium 131's GREASE entry: nothing worth restoring
