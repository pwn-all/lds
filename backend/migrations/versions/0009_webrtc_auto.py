"""webrtc_policy auto for stored profiles and templates (stored data is migrated)

disable_non_proxied_udp was the schema default until then, and migration 0003 wrote it into every profile and template
(LDS stores the whole environment, so a default cannot be told from a choice). In Chromium 157 it sends no WebRTC UDP
at all, with or without a proxy. It becomes auto, which the launch resolves to disable_non_proxied_udp for a proxy whose
UDP LDS does not carry and to default_public_interface_only for direct, VPN and relayed SOCKS5 UDP.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-19 22:00:00
"""

import json
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def env_upgrade(env: Any) -> Any:
    if isinstance(env, dict) and env.get("webrtc_policy") == "disable_non_proxied_udp":
        return {**env, "webrtc_policy": "auto"}
    return env


def _template(data: Any) -> Any:
    if isinstance(data, dict) and isinstance(data.get("environment"), dict):
        return {**data, "environment": env_upgrade(data["environment"])}
    return data


def _rewrite(table: str, column: str, change: Any) -> None:
    conn = op.get_bind()
    update = sa.text(f"UPDATE {table} SET {column} = :v WHERE id = :id")  # noqa: S608 (fixed names)
    for row_id, raw in conn.execute(sa.text(f"SELECT id, {column} FROM {table}")).all():  # noqa: S608
        old = json.loads(raw) if isinstance(raw, str) else raw
        new = change(old)
        if new != old:
            conn.execute(update, {"v": json.dumps(new), "id": row_id})


def upgrade() -> None:
    _rewrite("profiles", "environment", env_upgrade)
    _rewrite("device_templates", "data", _template)


def downgrade() -> None:
    pass  # data only: an explicit disable_non_proxied_udp cannot be told from the old default
