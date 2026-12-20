"""MCP over HTTP: POST /api/v1/mcp serves the agent's tools (lds.automation.tools) to MCP clients.

JSON-RPC 2.0 as in MCP's Streamable HTTP, without its optional parts: every answer is one application/json body (no
SSE stream, no Mcp-Session-Id), a notification or a client's response gets 202 without a body, GET is 405. Methods:
initialize, ping, tools/list, tools/call; anything else -32601 (also server/discover of the 2026-07-28 era, after
which clients fall back to initialize). An API token only (Authorization: Bearer); a foreign Origin is refused with
403 even with a token, against DNS rebinding.
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from lds import __version__
from lds.api.deps import C, principal
from lds.automation import agent_tools, handoff
from lds.automation import tools as T
from lds.core.errors import LdsError
from lds.security.auth import Principal
from lds.security.middleware import origin_allowed

router = APIRouter(tags=["mcp"])
assert agent_tools.PAGE_TOOLS and handoff.PENDING is not None  # imported for their registrations
# Newest first. 2025-11-25 is the newest handshake version of the pinned reference client (mcp 2.3.0, pyproject dev);
# a client asking for another version gets the newest, as the specification says.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
CALL_LIMIT_S = agent_tools.MAX_WAIT_S + 20  # a safety net under the stdio bridge's 150 s: each tool ends sooner
INSTRUCTIONS = (
    "LDS (Local Device Studio) runs browser profiles on this machine. Call profiles first: the page tools work only on "
    "profiles a person set up for an agent (Automation on in LDS); start them with start. Read a page with "
    "snapshot (its refs are targets for click and type), act with click, type, press and scroll, and use screenshot "
    "for what a snapshot cannot show (a cross-site iframe: click it by xy). click, type, press and scroll act as a "
    "person on the profile's device would (input natural, the default: menus open on hover, fields see each key); "
    "input instant sends the events at once. Use page_connection to read the "
    "observed HTTP and TLS details of the current page. Use flows to discover saved workflows "
    "and run_flow to execute one. When the page needs a person (a login, a "
    "consent screen), call handoff: LDS shows the request in the live view for the person to answer."
)


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def error(rid: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


async def mcp_principal(request: Request, c: C) -> Principal:
    origin = request.headers.get("origin")
    if origin is not None and not origin_allowed(origin, request.app.state.allowed_hosts):
        raise LdsError("bad_origin", "cross-origin request refused", status=403)
    if not request.headers.get("authorization", "").lower().startswith("bearer "):
        raise LdsError(
            "unauthenticated",
            "the MCP endpoint takes an API token: Authorization: Bearer <token>",
            status=401,
            hint="create an automation token in Settings → API tokens",
        )
    return await principal(request, c)


def description(name: str) -> str:
    kinds = T.TOOLS[name]
    return (kinds.get("profile") or next(iter(kinds.values()))).description


def tool_result(name: str, res: dict[str, Any]) -> dict[str, Any]:
    """A tool's JSON as MCP content: a screenshot as image content, a snapshot's or an extract's text as plain text."""
    content: list[dict[str, Any]] = []
    rest = dict(res)
    if name == "screenshot" and isinstance(rest.get("data"), str):
        content.append({"type": "image", "data": rest.pop("data"), "mimeType": rest.get("mime", "image/jpeg")})
    if name in {"snapshot", "extract"} and isinstance(rest.get("text"), str):
        content.append({"type": "text", "text": rest.pop("text")})
    content.append({"type": "text", "text": json.dumps(rest, ensure_ascii=False, default=str)})
    return {"content": content, "isError": False}


def tool_error(e: LdsError) -> dict[str, Any]:
    text = f"{e.code}: {e.message}" + (f"\nhint: {e.hint}" if e.hint else "")
    if e.details:
        text += "\ndetails: " + json.dumps(e.details, default=str)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": True,
        "structuredContent": {"code": e.code, "message": e.message, "hint": e.hint, "status": e.status},
    }


async def dispatch(c: Any, actor: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "initialize":
        asked = params.get("protocolVersion")
        return {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "lds", "title": "Local Device Studio", "version": __version__},
            "instructions": INSTRUCTIONS,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        tools = [{"name": n, "description": description(n), "inputSchema": T.input_schema(n)} for n in sorted(T.TOOLS)]
        return {"tools": tools}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or name not in T.TOOLS:
            raise RpcError(-32602, f"unknown tool {name!r}")
        if not isinstance(arguments, dict):
            raise RpcError(-32602, "arguments must be an object")
        try:
            subject, rest = T.subject_of(arguments)
            res = await asyncio.wait_for(T.call_tool(c, name, rest, actor, subject), CALL_LIMIT_S)
        except LdsError as e:
            return tool_error(e)
        except TimeoutError:
            return tool_error(LdsError("timeout", f"{name} did not answer within {CALL_LIMIT_S} s", status=504))
        return tool_result(name, res)
    raise RpcError(-32601, f"method not found: {method}")


@router.post("/mcp")
async def mcp(request: Request, c: C, u: Annotated[Principal, Depends(mcp_principal)]) -> Response:
    version = request.headers.get("mcp-protocol-version")
    if version is not None and version not in PROTOCOL_VERSIONS:
        return JSONResponse(error(None, -32600, f"unsupported MCP-Protocol-Version {version}"), status_code=400)
    try:
        msg = json.loads(await request.body())
    except ValueError:
        return JSONResponse(error(None, -32700, "parse error"), status_code=400)
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return JSONResponse(error(None, -32600, "one JSON-RPC 2.0 message (no batches)"), status_code=400)
    if "method" not in msg or "id" not in msg:  # a notification, or a response to a request we never send
        return Response(status_code=202)
    rid = msg["id"]
    method = msg["method"]
    if not isinstance(method, str):
        return JSONResponse(error(rid, -32600, "method must be a string"))
    params = msg.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return JSONResponse(error(rid, -32602, "params must be an object"))
    try:
        result = await dispatch(c, u.name, method, params)
    except RpcError as e:
        return JSONResponse(error(rid, e.code, e.message))
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})
