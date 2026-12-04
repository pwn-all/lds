"""gpu: GPU identity masked is the generalised bucket for every profile, WebGL auto

Stored profiles get the improvements too. The masked style split ("masked_style") and the
per-profile "webgpu_adapter_masked" are gone (a bucket reports its own GPUAdapterInfo), and WebGL "gpu", the old
default, becomes "auto" (this machine's GPU, or SwiftShader where none renders WebGL).

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-19 09:00:00
"""

import json
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def env_upgrade(env: Any) -> Any:
    """A browser environment in the current form (stored profiles, templates, Device Lab session docs)."""
    if not isinstance(env, dict):
        return env
    env = {k: v for k, v in env.items() if k != "webgpu_adapter_masked"}
    if isinstance(env.get("webgl_identity"), dict):
        env["webgl_identity"] = {k: v for k, v in env["webgl_identity"].items() if k != "masked_style"}
    if env.get("webgl", "gpu") == "gpu":  # absent was "gpu" too
        env["webgl"] = "auto"
    return env


def lab_upgrade(cfg: Any) -> Any:
    """A Device Lab profile's configuration_settings: masked reports the bucket's GPUAdapterInfo, no flag."""
    if isinstance(cfg, dict) and isinstance(cfg.get("webgl"), dict):
        cfg = {**cfg, "webgl": {k: v for k, v in cfg["webgl"].items() if k != "webgpu_adapter_masked"}}
    return cfg


def _rewrite(table: str, column: str, change: Any) -> None:
    conn = op.get_bind()
    update = sa.text(f"UPDATE {table} SET {column} = :v WHERE id = :id")  # noqa: S608 (fixed names)
    for row_id, raw in conn.execute(sa.text(f"SELECT id, {column} FROM {table}")).all():  # noqa: S608
        if raw is None:
            continue
        old = json.loads(raw) if isinstance(raw, str) else raw
        new = change(old)
        if new != old:
            conn.execute(update, {"v": json.dumps(new), "id": row_id})


def _template(data: Any) -> Any:
    if isinstance(data, dict) and isinstance(data.get("environment"), dict):
        return {**data, "environment": env_upgrade(data["environment"])}
    return data


def _session(doc: Any) -> Any:
    if not isinstance(doc, dict):
        return doc
    doc = dict(doc)
    if isinstance(doc.get("resolved"), dict) and "env" in doc["resolved"]:
        doc["resolved"] = {**doc["resolved"], "env": env_upgrade(doc["resolved"]["env"])}
    if isinstance(doc.get("profile"), dict) and "configuration_settings" in doc["profile"]:
        cfg = lab_upgrade(doc["profile"]["configuration_settings"])
        doc["profile"] = {**doc["profile"], "configuration_settings": cfg}
    return doc


def upgrade() -> None:
    _rewrite("profiles", "environment", env_upgrade)
    _rewrite("device_templates", "data", _template)
    _rewrite("lab_profiles", "configuration_settings", lab_upgrade)
    _rewrite("lab_sessions", "profile_doc", _session)


def _auto_to_gpu(env: Any) -> Any:
    return {**env, "webgl": "gpu"} if isinstance(env, dict) and env.get("webgl") == "auto" else env


def downgrade() -> None:
    """The old schema has no WebGL "auto"; the removed keys keep their old defaults (style removed, host adapter)."""
    _rewrite("profiles", "environment", _auto_to_gpu)
    _rewrite(
        "device_templates",
        "data",
        lambda d: {**d, "environment": _auto_to_gpu(d["environment"])} if "environment" in d else d,
    )
