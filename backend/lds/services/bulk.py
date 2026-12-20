"""Bulk profile operations, run as jobs (progress, cancel, scheduled start via `not_before`)."""

from __future__ import annotations

from typing import Any

from lds.core.errors import LdsError
from lds.core.jobs import JobContext
from lds.schemas.profile import ProfileUpdate


async def bulk_handler(c: Any, ctx: JobContext) -> dict[str, Any]:
    p = ctx.params
    action, ids, actor = p["action"], list(p["ids"]), p.get("actor", "system")
    results: dict[str, str] = {}
    for i, pid in enumerate(ids):
        try:
            if action in {"start", "stop"} and (prof := await c.profiles.get(pid)).runtime == "android_avd":
                await c.extras["android"].profile_action(prof, action, actor)
            elif action == "start":
                await c.browsers.request_start(pid, actor)
            elif action == "stop":
                await c.browsers.stop(pid, actor)
            elif action == "delete":
                await c.profiles.delete(pid, actor)
                if p.get("delete_backups"):
                    await c.extras["snapshots"].profile_backups(pid, delete=True, actor=actor)
            elif action == "archive":
                await c.profiles.set_archived(pid, True, actor)
            elif action == "unarchive":
                await c.profiles.set_archived(pid, False, actor)
            elif action == "move_group":
                await c.profiles.update(pid, ProfileUpdate(group_name=p.get("group_name") or "default"), actor)
            elif action == "set_network":
                await c.profiles.update(pid, ProfileUpdate(network_id=p.get("network_id")), actor)
            elif action == "export":
                exporter = c.extras.get("packages")
                if exporter is None:
                    raise LdsError("unavailable", "export subsystem missing")
                path = await exporter.export_profile(pid, include_user_data=False, passphrase=None, actor=actor)
                results[pid] = f"ok: {path}"
                await ctx.progress((i + 1) / len(ids), f"{i + 1}/{len(ids)}")
                continue
            else:
                raise LdsError("bad_action", action)
            results[pid] = "ok"
        except LdsError as e:
            results[pid] = f"error: {e.message}"
        await ctx.progress((i + 1) / len(ids), f"{i + 1}/{len(ids)}")
    failed = sum(1 for v in results.values() if v.startswith("error"))
    return {"action": action, "total": len(ids), "failed": failed, "results": results}
