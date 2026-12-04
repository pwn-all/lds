# AI agents

An agent works in a profile the way a person on that device would: it opens pages, reads them, clicks, types and
scrolls. LDS gives it the tools over [MCP](https://modelcontextprotocol.io), so any MCP client works (Claude Code,
Codex, Qwen Code, Cursor and others); models without MCP (DeepSeek, Qwen and others through an API) get the same tools
as OpenAI-style functions.

- An agent sees only the profiles where a person turned **Automation** on, and works with an `automation` token, which
  cannot change settings, read cookies or open a raw browser connection (that needs a full token).
- Tools: `profiles`, `start`, `stop`, `tabs`, `open`, `navigate`, `snapshot`, `screenshot`, `locate`, `extract`,
  `click`, `type`, `press`, `scroll`, `wait`, `page_connection`, `handoff`, `flows`, `run_flow`.
- `click`, `type`, `press` and `scroll` move at a person's pace by default (`natural`); `instant` sends events at once.
- `handoff` passes the page to a person (sign-in, consent, a challenge): the request appears in Live View and the agent
  waits for the answer.

| Connection | Address | For |
|---|---|---|
| MCP over stdio | `lds mcp --url http://127.0.0.1:8765 --token-file <file>` | clients that start the MCP server themselves |
| MCP over HTTP | `POST http://127.0.0.1:8765/api/v1/mcp`, `Authorization: Bearer <token>` | clients with Streamable HTTP |
| Function calling | SDK `openai_tools()` and `call_tool()` | models behind an OpenAI-compatible API |
| REST and SDKs | `POST /api/v1/profiles/{id}/agent/{tool}`, `sdk/python`, `sdk/node`, `sdk/rust` | your own code |

## Setup

1. Turn on **Automation** in the profile.
2. In **Settings → API tokens** create a token with the `automation` scope and keep it in a file only you can read:

   ```sh
   mkdir -p ~/.config/lds && (umask 077 && cat > ~/.config/lds/agent-token)   # paste the token, then Ctrl-D
   ```

3. On another machine, forward the port (`ssh -N -L 8765:127.0.0.1:8765 user@host`) and connect over HTTP.

Use the full path of the token file (clients do not expand `~`), and keep the token out of files that go into a
repository: `--token-file` or the `LDS_TOKEN` environment variable.

## Clients

**Claude Code**

```sh
claude mcp add lds -- lds mcp --url http://127.0.0.1:8765 --token-file /home/me/.config/lds/agent-token
```

or over HTTP in the project's `.mcp.json`:

```json
{"mcpServers": {"lds": {"type": "http", "url": "http://127.0.0.1:8765/api/v1/mcp",
                        "headers": {"Authorization": "Bearer ${LDS_TOKEN}"}}}}
```

**Codex CLI** (`~/.codex/config.toml`):

```toml
[mcp_servers.lds]
url = "http://127.0.0.1:8765/api/v1/mcp"
bearer_token_env_var = "LDS_TOKEN"
```

**Claude Desktop, Qwen Code, Gemini CLI** (stdio):

```json
{"mcpServers": {"lds": {"command": "lds",
  "args": ["mcp", "--url", "http://127.0.0.1:8765", "--token-file", "/home/me/.config/lds/agent-token"]}}}
```

Over HTTP, Qwen Code and Gemini CLI use `httpUrl` (their `url` means SSE, which LDS does not serve).

**Cursor** (`~/.cursor/mcp.json`):

```json
{"mcpServers": {"lds": {"url": "http://127.0.0.1:8765/api/v1/mcp",
                        "headers": {"Authorization": "Bearer ${env:LDS_TOKEN}"}}}}
```

**Cline**: stdio as above (over HTTP it needs `"type": "streamableHttp"`). **VS Code / GitHub Copilot**: `.mcp.json`
as for Claude Code, with `"tools": ["*"]`.

## Models through an API

```python
from lds_client import Client

lds = Client()                     # LDS_URL, LDS_TOKEN or LDS_TOKEN_FILE
tools = lds.openai_tools()         # [{"type": "function", "function": {...}}]
res = lds.call_tool("snapshot", {"profile_id": pid})
```

Node: `openaiTools()` and `callTool()`; Rust: `openai_tools()` and `call_tool()`. A complete agent loop:
[sdk/python/examples/openai_compatible.py](../sdk/python/examples/openai_compatible.py):

```sh
pip install ./sdk/python openai
export LDS_TOKEN_FILE=$HOME/.config/lds/agent-token OPENAI_API_KEY=... OPENAI_BASE_URL=https://api.deepseek.com
python sdk/python/examples/openai_compatible.py <model> <profile_id> "Open example.com and name the heading"
```

Use the normal function-calling mode: strict mode makes every argument required.
