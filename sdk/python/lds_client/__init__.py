"""lds-client: the Local Device Studio API from Python, standard library only.

    from lds_client import Client

    lds = Client()  # LDS_URL (default http://127.0.0.1:8765), LDS_TOKEN or LDS_TOKEN_FILE
    pid = lds.profiles()[0]["id"]
    lds.start(pid)
    lds.navigate(pid, "http://127.0.0.1:8000/")
    print(lds.snapshot(pid)["text"])
    lds.click(pid, {"role": "link", "name": "More information"})

The Python, Node and Rust clients expose the same tools. Enable Automation in the profile in LDS. click, type, press and
scroll act as a person on the profile's device by default (input "natural", the result's duration_ms says how long it
took); input="instant" sends the events at once: lds.type(pid, "hello", input="instant").
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

__version__ = "0.1.0"
__all__ = ["Client", "LdsError"]
DEFAULT_URL = "http://127.0.0.1:8765"
JOB_DONE = {"succeeded", "failed", "cancelled", "interrupted"}
Target = dict[str, Any]  # exactly one of css, text, role (+ name), ref, xy; exact: whole text


class LdsError(Exception):
    """An error answer of LDS ({code, message, hint, correlation_id} with the HTTP status), or no answer (status 0)."""

    def __init__(
        self, code: str, message: str, hint: str | None = None, status: int = 0, correlation_id: str | None = None
    ) -> None:
        super().__init__(message)
        self.code, self.message, self.hint, self.status, self.correlation_id = (
            code,
            message,
            hint,
            status,
            correlation_id,
        )

    def __str__(self) -> str:
        return f"{self.status} {self.code}: {self.message}" + (f" (hint: {self.hint})" if self.hint else "")


def _q(part: str) -> str:
    return urllib.parse.quote(str(part), safe="")


class Client:
    def __init__(
        self, url: str | None = None, token: str | None = None, token_file: str | None = None, timeout: float = 150
    ) -> None:
        self.url = (url or os.environ.get("LDS_URL") or DEFAULT_URL).rstrip("/")
        if not self.url.startswith(("http://", "https://")):
            raise LdsError("bad_url", f"{self.url}: LDS's URL starts with http:// or https://")
        file = token_file or os.environ.get("LDS_TOKEN_FILE")
        token = token or os.environ.get("LDS_TOKEN") or (Path(file).read_text().strip() if file else None)
        if not token:
            raise LdsError("no_token", "set LDS_TOKEN or LDS_TOKEN_FILE, or pass token= or token_file=")
        self.token = token
        self.timeout = timeout  # past the server's longest wait (120 s)

    def request(self, method: str, path: str, body: Any = None, query: dict[str, Any] | None = None) -> Any:
        """One call of the REST API (/api/v1/<path>): the answer's JSON, or LdsError."""
        url = f"{self.url}/api/v1/{path.lstrip('/')}"
        if query := {k: ("true" if v is True else "false" if v is False else v) for k, v in (query or {}).items()
                     if v is not None}:  # fmt: skip
            url += "?" + urllib.parse.urlencode(query)
        data = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310 (http(s) only)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 (the user's LDS URL)
                raw = resp.read()
        except urllib.error.HTTPError as e:
            with e:
                raw = e.read()
            try:
                err = json.loads(raw)
            except ValueError:
                err = {"message": raw.decode(errors="replace")[:500]}
            cid = err.get("correlation_id") or e.headers.get("X-Correlation-ID")
            raise LdsError(
                err.get("code", "http_error"), err.get("message", ""), err.get("hint"), e.code, cid
            ) from None
        except urllib.error.URLError as e:
            raise LdsError("unreachable", f"cannot reach LDS at {self.url}: {e.reason}") from None
        return json.loads(raw) if raw else None

    # ---- profiles ----------------------------------------------------------------------------------------------------
    def profiles(self) -> list[dict[str, Any]]:
        return list(self.request("GET", "profiles")["items"])

    def profile(self, profile_id: str) -> dict[str, Any]:
        return dict(self.request("GET", f"profiles/{_q(profile_id)}"))

    def start(self, profile_id: str, wait: bool = True) -> dict[str, Any]:
        return dict(self.request("POST", f"profiles/{_q(profile_id)}/start", query={"wait": wait}))

    def stop(self, profile_id: str) -> dict[str, Any]:
        return dict(self.request("POST", f"profiles/{_q(profile_id)}/stop"))

    def runtime(self, profile_id: str) -> dict[str, Any]:
        return dict(self.request("GET", f"profiles/{_q(profile_id)}/runtime"))

    # ---- the agent's tools -------------------------------------------------------------------------------------------
    def tool(self, profile_id: str, name: str, **args: Any) -> dict[str, Any]:
        """Any tool (POST /profiles/{id}/agent/{name}); arguments left None are not sent."""
        body = {k: v for k, v in args.items() if v is not None}
        return dict(self.request("POST", f"profiles/{_q(profile_id)}/agent/{_q(name)}", body))

    def tabs(self, profile_id: str) -> list[dict[str, Any]]:
        return list(self.tool(profile_id, "tabs")["tabs"])

    def open(self, profile_id: str, url: str = "about:blank") -> dict[str, Any]:
        return self.tool(profile_id, "open", url=url)

    def navigate(self, profile_id: str, url: str, target_id: str | None = None) -> dict[str, Any]:
        return self.tool(profile_id, "navigate", url=url, target_id=target_id)

    def snapshot(self, profile_id: str, target_id: str | None = None) -> dict[str, Any]:
        return self.tool(profile_id, "snapshot", target_id=target_id)

    def page_connection(self, profile_id: str, target_id: str | None = None) -> dict[str, Any]:
        return self.tool(profile_id, "page_connection", target_id=target_id)

    def screenshot(self, profile_id: str, target_id: str | None = None) -> bytes:
        """The viewport as JPEG bytes."""
        return base64.b64decode(self.tool(profile_id, "screenshot", target_id=target_id)["data"])

    def click(self, profile_id: str, target: Target, **kw: Any) -> dict[str, Any]:
        return self.tool(profile_id, "click", target=target, **kw)

    def type(self, profile_id: str, text: str, target: Target | None = None, **kw: Any) -> dict[str, Any]:
        return self.tool(profile_id, "type", text=text, target=target, **kw)

    def press(self, profile_id: str, key: str, **kw: Any) -> dict[str, Any]:
        return self.tool(profile_id, "press", key=key, **kw)

    def scroll(
        self, profile_id: str, dx: float = 0, dy: float = 0, target: Target | None = None, **kw: Any
    ) -> dict[str, Any]:
        return self.tool(profile_id, "scroll", dx=dx, dy=dy, target=target, **kw)

    def wait(
        self, profile_id: str, target: Target | None = None, timeout_ms: int = 10_000, **kw: Any
    ) -> dict[str, Any]:
        return self.tool(profile_id, "wait", target=target, timeout_ms=timeout_ms, **kw)

    def extract(self, profile_id: str, target: Target | None = None, **kw: Any) -> dict[str, Any]:
        return self.tool(profile_id, "extract", target=target, **kw)

    def locate(self, profile_id: str, target: Target, **kw: Any) -> dict[str, Any]:
        return self.tool(profile_id, "locate", target=target, **kw)

    def handoff(self, profile_id: str, message: str, timeout_s: int = 300) -> dict[str, Any]:
        """Ask a person to act in the live view; returns their answer (done or cancelled), calling again while the
        server answers waiting."""
        while (res := self.tool(profile_id, "handoff", message=message, timeout_s=timeout_s))["status"] == "waiting":
            pass
        return res

    # ---- flows and jobs ----------------------------------------------------------------------------------------------
    def run_flow(
        self,
        flow_id: str,
        profile_id: str,
        vars: dict[str, Any] | None = None,
        rows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        body = {"profile_id": profile_id, "vars": vars, "rows": rows}
        return dict(
            self.request(
                "POST", f"automation/flows/{_q(flow_id)}/run", {k: v for k, v in body.items() if v is not None}
            )
        )

    def wait_job(self, job_id: str, timeout: float = 600, poll: float = 1) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while (job := dict(self.request("GET", f"jobs/{_q(job_id)}")))["status"] not in JOB_DONE:
            if time.monotonic() > deadline:
                raise LdsError("timeout", f"job {job_id} is still {job['status']} after {timeout:g} s")
            time.sleep(poll)
        return job

    # ---- MCP, and function calling of OpenAI-compatible chat APIs ----------------------------------------------------
    def mcp(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """One MCP request to POST /api/v1/mcp (initialize, tools/list, tools/call): its result; an RPC error (an
        unknown tool, bad arguments) is LdsError mcp_error."""
        out = self.request("POST", "mcp", {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
        if "error" in out:
            raise LdsError("mcp_error", f"{out['error'].get('code')}: {out['error'].get('message')}")
        return out["result"]

    def openai_tools(self) -> list[dict[str, Any]]:
        """Every agent tool (MCP's tools/list; profile_id is one of the arguments) as OpenAI's function-calling
        format has it, for chat APIs that take it: DeepSeek, Qwen on Alibaba Model Studio, vLLM, Ollama. The schemas
        stay as MCP gives them (JSON Schema with $defs and anyOf): for the APIs' default, non-strict mode."""
        return [
            {"type": "function",
             "function": {"name": t["name"], "description": t["description"], "parameters": t["inputSchema"]}}
            for t in self.mcp("tools/list")["tools"]
        ]  # fmt: skip

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run a tool as MCP's tools/call does: {"content": [text and image blocks], "isError": ...}. A tool that
        fails (no such element, a stopped profile) is a result with isError for the model to read, not LdsError."""
        return dict(self.mcp("tools/call", {"name": name, "arguments": arguments or {}}))

    # ---- CDP ---------------------------------------------------------------------------------------------------------
    def cdp_url(self, profile_id: str) -> str:
        """Build the CDP URL for Playwright, Puppeteer or chromiumoxide. Use a full API token and a profile with
        Automation enabled."""
        ws = "wss" + self.url[5:] if self.url.startswith("https") else "ws" + self.url[4:]
        return f"{ws}/api/v1/profiles/{_q(profile_id)}/cdp?token={_q(self.token)}"
