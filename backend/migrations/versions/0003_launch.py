"""WebRTC and QUIC defaults for every profile and template

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-19 18:00:00.000000

The old defaults move to the new one: WebRTC "off" (new profiles until 2026-11-19, no RTCPeerConnection) and
"default_public_interface_only" (the schema's until then) become disable_non_proxied_udp; quic false (new profiles until
2026-11-19) is dropped, so Chromium's own QUIC applies. A policy chosen as "default" or "public and private" stays.
"""

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

OLD_WEBRTC = ("off", "default_public_interface_only")


def _env(env: Any) -> Any:
    if not isinstance(env, dict):
        return env
    out = dict(env)
    if out.get("webrtc_policy") in OLD_WEBRTC:
        out["webrtc_policy"] = "disable_non_proxied_udp"
    if out.get("quic") is False:
        del out["quic"]
    return out


def upgrade() -> None:
    conn = op.get_bind()
    profiles = sa.table("profiles", sa.column("id", sa.String), sa.column("environment", sa.JSON))
    for pid, env in conn.execute(sa.select(profiles.c.id, profiles.c.environment)).all():
        if (new := _env(env)) != env:
            conn.execute(profiles.update().where(profiles.c.id == pid).values(environment=new))
    templates = sa.table("device_templates", sa.column("id", sa.String), sa.column("data", sa.JSON))
    for tid, data in conn.execute(sa.select(templates.c.id, templates.c.data)).all():
        if isinstance(data, dict) and (new := _env(data.get("environment"))) != data.get("environment"):
            conn.execute(templates.update().where(templates.c.id == tid).values(data={**data, "environment": new}))


def downgrade() -> None:
    pass  # data only: the old defaults are not written back
