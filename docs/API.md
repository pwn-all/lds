# API

Base path `/api/v1`. The running server documents every endpoint: OpenAPI at `/api/v1/openapi.json`, an interactive
reference at `/api/docs`. The UI, the CLI and the SDKs (`sdk/python`, `sdk/node`, `sdk/rust`) use the same API.

## Authentication

- **Scripts, CLI, SDKs:** `Authorization: Bearer <token>`. Create tokens in **Settings → API tokens**: `full`, or
  `automation` (agents: only the tools of profiles with Automation on, see [AGENTS.md](AGENTS.md)).
- **Browser:** `POST /auth/login` sets a session cookie; changing requests also send the `X-CSRF-Token` header.
- The `Host` header must be `127.0.0.1:<port>`, `localhost:<port>` or one of `allowed_hosts`.

Errors are JSON with a stable code and a hint:

```json
{"code": "validation_failed", "message": "…", "hint": "what to do", "details": {}, "correlation_id": "…"}
```

## Main endpoints

| Area | Endpoints |
|---|---|
| Profiles | `GET/POST /profiles`, `GET/PATCH/DELETE /profiles/{id}`, `POST /profiles/{id}/start`, `/stop`, `/clone`, `/validate`, `/password` |
| Running profiles | `GET /profiles/{id}/runtime`, `POST /profiles/{id}/diagnostics`; CDP for Playwright and Puppeteer over WebSocket at `/profiles/{id}/cdp?token=` (full token) |
| Agents | `GET /profiles/{id}/agent`, `POST /profiles/{id}/agent/{tool}`, `GET/POST /profiles/{id}/handoff`, MCP at `POST /mcp` |
| Data | `POST /profiles/{id}/export`, `POST /imports/package`, `/imports/profiles`, `/imports/browser`, `POST /profiles/{id}/snapshot`, `POST /snapshots/{id}/restore`, `/verify` |
| Networks | `GET/POST /networks`, `GET /networks/{id}`, `POST /networks/check`, `GET /networks/{id}/checks`, `GET/POST /networks/blocklists` |
| Templates | `GET/POST /device-templates`, `POST /device-templates/import` |
| Cameras and media | `/cameras`, `/media` |
| Android | `GET/POST /devices`, `POST /devices/{id}/start`, `/stop`, `/snapshot` |
| Device Lab | `/device-lab/devices`, `/device-lab/snapshots`, `/device-lab/profiles`, `/device-lab/sessions`, `/device-lab/capabilities`, `/device-lab/fonts`, `POST /device-lab/import`, `GET /device-lab/export` |
| System | `GET /health`, `/system`, `/capabilities`, `/diagnostics`, `/jobs`, `/events`, `/browser-builds`, `POST /browser-builds/refresh` |

## Example

```sh
API=http://127.0.0.1:8765/api/v1; H="Authorization: Bearer $TOKEN"
curl -s -H "$H" $API/profiles | jq '.[].name'
curl -s -H "$H" -X POST $API/profiles/<id>/start
```

## CLI

`lds --help` lists the commands: `serve`, `doctor`, `profile`, `network`, `camera`, `device`, `template`, `job`,
`fonts`, `secrets`, `mcp`, `flow`, `open`, `default-browser`. The CLI uses its own token in the data directory.
