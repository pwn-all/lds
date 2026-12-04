"""`lds flow list` and `lds flow run FLOW --profile ID [--var k=v] [--rows FILE]`."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from lds.core.config import Settings

DONE = {"succeeded", "failed", "cancelled", "interrupted"}


def add_parsers(sub: Any) -> None:
    f = sub.add_parser("flow", help="flows of the automation builder")
    fsub = f.add_subparsers(dest="action", required=True)
    fsub.add_parser("list")
    r = fsub.add_parser("run", help="run a flow on a profile with Automation or Stealth on, and wait for it")
    r.add_argument("flow", help="the flow's id or name")
    r.add_argument("--profile", required=True, help="the profile's id")
    r.add_argument("--var", action="append", default=[], metavar="NAME=VALUE", help="a variable; secret:<id> for one")
    r.add_argument("--rows", help="a JSON file: a list of objects, one run of the flow per object")
    r.add_argument("--start-at", type=int, help="from this step on (0-based)")
    r.add_argument("--only", type=int, help="only this step (0-based)")
    r.add_argument("--no-wait", action="store_true", help="print the job id and return")
    f.set_defaults(fn=cmd_flow)


def cmd_flow(args: argparse.Namespace, settings: Settings) -> int:
    from lds.cli.main import Client, _print, _table

    c = Client(settings)
    flows = c.call("GET", "/automation/flows")
    if args.action == "list":
        _table([{**f, "steps": len(f["steps"])} for f in flows], ["id", "name", "steps", "updated_at"])
        return 0
    flow = next((f for f in flows if args.flow in (f["id"], f["name"])), None)
    if flow is None:
        sys.exit(f"no flow {args.flow}")
    pairs = [v.partition("=") for v in args.var]
    if bad := [k for k, eq, _v in pairs if not eq]:
        sys.exit(f"--var takes NAME=VALUE, not {bad[0]}")
    body: dict[str, Any] = {"profile_id": args.profile, "vars": {k: v for k, _eq, v in pairs}}
    if args.rows:
        body["rows"] = json.loads(Path(args.rows).read_text(encoding="utf-8"))
    for key in ("start_at", "only"):
        if getattr(args, key) is not None:
            body[key] = getattr(args, key)
    job_id = c.call("POST", f"/automation/flows/{flow['id']}/run", json=body)["job_id"]
    if args.no_wait:
        print(job_id)
        return 0
    while (job := c.call("GET", f"/jobs/{job_id}"))["status"] not in DONE:
        print(
            f"\r{round(job['progress'] * 100):3d}%  {job['message'] or job['status']}"[:120].ljust(80),
            end="",
            file=sys.stderr,
            flush=True,
        )
        time.sleep(1)
    print(file=sys.stderr)
    _print({k: job[k] for k in ("id", "status", "result", "error")})
    return 0 if job["status"] == "succeeded" else 1
