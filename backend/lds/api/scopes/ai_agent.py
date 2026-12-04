"""The routes of the agent's tools, MCP and the SDKs for an automation token: reading profiles, running the
tools with Automation enabled (PROFILE). The handoff controls belong to the browser session. Raw CDP requires a
full token because it gives direct access to DevTools commands."""

from lds.api.scopes import PROFILE, Check, Route

P = "/api/v1/profiles/{profile_id}"
AUTOMATION: dict[Route, Check | None] = {
    ("GET", "/api/v1/profiles"): None,
    ("GET", P): None,
    ("GET", f"{P}/runtime"): PROFILE,
    ("POST", f"{P}/start"): PROFILE,
    ("POST", f"{P}/stop"): PROFILE,
    ("POST", f"{P}/agent/{{tool}}"): PROFILE,
    ("GET", f"{P}/agent"): PROFILE,
    ("POST", "/api/v1/mcp"): None,
}
