"""`lds mcp`: the stdio bridge for MCP clients (Claude Code, Claude Desktop) to LDS's POST /api/v1/mcp.

Each JSON-RPC line on stdin is one POST and its answer one line on stdout; a notification is POSTed and prints
nothing. The token comes only from LDS_TOKEN or --token-file: the CLI's own cli-token has full rights, an agent gets an
automation token (the profile editor's Automation tab makes one).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import IO, Any

from lds.core.config import Settings

TIMEOUT_S = 150  # past every server-side wait (120 s)


def add_parser(sub: Any) -> None:
    p = sub.add_parser("mcp", help="MCP stdio bridge to this LDS (Claude Code and other MCP clients)")
    p.add_argument("--url", help="LDS's URL (default: LDS_URL, else http://127.0.0.1:<port>)")
    p.add_argument("--token-file", help="a file with an API token (else LDS_TOKEN); never the CLI's own token")
    p.set_defaults(fn=run)


def _error(rid: Any, message: str, code: int = -32000) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def bridge(lines: Iterable[str], out: IO[str], post: Callable[[bytes], Any]) -> None:
    """`post(body)` sends one message and returns an httpx.Response (or raises httpx.HTTPError)."""
    import httpx

    for line in lines:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            answer: Any = _error(None, "parse error", -32700)
        else:
            rid = msg.get("id") if isinstance(msg, dict) else None
            notification = (
                isinstance(msg, dict)
                and msg.get("jsonrpc") == "2.0"
                and (
                    (isinstance(msg.get("method"), str) and "id" not in msg)
                    or ("method" not in msg and "id" in msg and ("result" in msg or "error" in msg))
                )
            )
            try:
                r = post(line.strip().encode())
            except httpx.HTTPError as e:
                if notification:
                    continue
                answer = _error(rid, f"LDS is unreachable: {e}")
            else:
                if notification or r.status_code == 202:
                    continue
                try:
                    answer = r.json()
                except ValueError:
                    answer = None
                if not (isinstance(answer, dict) and answer.get("jsonrpc") == "2.0"):
                    why = answer.get("message") if isinstance(answer, dict) else r.text[:200]
                    answer = _error(rid, f"LDS answered HTTP {r.status_code}: {why}")
                elif answer.get("id") is None:
                    answer["id"] = rid
        out.write(json.dumps(answer, separators=(",", ":"), ensure_ascii=False) + "\n")
        out.flush()


def run(args: argparse.Namespace, settings: Settings) -> int:
    import httpx

    token = os.environ.get("LDS_TOKEN") or (
        Path(args.token_file).read_text(encoding="utf-8").strip() if args.token_file else ""
    )
    if not token:
        print("lds mcp: set LDS_TOKEN or pass --token-file (an automation token: profile editor → Automation)",
              file=sys.stderr)  # fmt: skip
        return 2
    base = (args.url or os.environ.get("LDS_URL") or f"http://127.0.0.1:{settings.port}").rstrip("/")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}  # fmt: skip
    with httpx.Client(timeout=TIMEOUT_S, headers=headers) as http:
        bridge(iter(sys.stdin.readline, ""), sys.stdout, lambda body: http.post(f"{base}/api/v1/mcp", content=body))
    return 0
