"""gpu_identity_auto: a Device Lab profile's GPU identity "host", the default until now, becomes "auto"

Where a machine renders WebGL on its own GPU a page reads the captured device's GPU strings,
never that GPU's; without one SwiftShader's strings stay (every LDS host's alike). LDS stores the whole configuration,
so the old default cannot be told from a choice (as 0009). A session's stored profile_doc is its record: unchanged.

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-22 20:00:00
"""

import json
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def lab_upgrade(cfg: Any) -> Any:
    if isinstance(cfg, dict) and isinstance(cfg.get("webgl"), dict) and cfg["webgl"].get("identity") == "host":
        return {**cfg, "webgl": {**cfg["webgl"], "identity": "auto"}}
    return cfg


def upgrade() -> None:
    conn = op.get_bind()
    update = sa.text("UPDATE lab_profiles SET configuration_settings = :v WHERE id = :id")
    for row_id, raw in conn.execute(sa.text("SELECT id, configuration_settings FROM lab_profiles")).all():
        old = json.loads(raw) if isinstance(raw, str) else raw
        new = lab_upgrade(old)
        if new != old:
            conn.execute(update, {"v": json.dumps(new), "id": row_id})


def downgrade() -> None:
    pass  # data only: "host" is still accepted, and an explicit choice of it cannot be told from the old default
