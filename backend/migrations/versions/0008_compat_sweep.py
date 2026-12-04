"""stored data without the keys and rows earlier versions left: no compatibility branch reads them any more

Stored data is migrated and the legacy code deleted. A profile stored before
storage.third_party_cookies gets "allow", what it ran with (LDS wrote no pref, Chromium's own default); network configs
lose ssh.local_forwards (never started) and kill_switch (always on, not a setting); browser_builds rows of stock
Chromium an earlier LDS discovered (source system or playwright) go, and a profile pinned to one gets the default build.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-19 20:00:00
"""

import json
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def storage(doc: Any) -> Any:
    if isinstance(doc, dict) and "third_party_cookies" not in doc:
        return {**doc, "third_party_cookies": "allow"}
    return doc


def network(cfg: Any) -> Any:
    if not isinstance(cfg, dict):
        return cfg
    cfg = {k: v for k, v in cfg.items() if k != "kill_switch"}
    if isinstance(cfg.get("ssh"), dict):
        cfg["ssh"] = {k: v for k, v in cfg["ssh"].items() if k != "local_forwards"}
    return cfg


def _rewrite(table: str, column: str, change: Any) -> None:
    conn = op.get_bind()
    update = sa.text(f"UPDATE {table} SET {column} = :v WHERE id = :id")  # noqa: S608 (fixed names)
    for row_id, raw in conn.execute(sa.text(f"SELECT id, {column} FROM {table}")).all():  # noqa: S608
        old = json.loads(raw) if isinstance(raw, str) else raw
        new = change(old)
        if new != old:
            conn.execute(update, {"v": json.dumps(new), "id": row_id})


def upgrade() -> None:
    _rewrite("profiles", "storage", storage)
    _rewrite("networks", "config", network)
    conn = op.get_bind()
    stock = "SELECT id FROM browser_builds WHERE source IN ('system', 'playwright')"
    conn.execute(sa.text(f"UPDATE profiles SET browser_build_id = NULL WHERE browser_build_id IN ({stock})"))  # noqa: S608
    conn.execute(sa.text("DELETE FROM browser_builds WHERE source IN ('system', 'playwright')"))


def downgrade() -> None:
    pass  # data only: nothing worth writing back
