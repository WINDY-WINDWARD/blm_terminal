# MCP Server Integration Guide

The BLM Analytics backend provides an embedded Model Context Protocol (MCP) server. External AI agents can connect over Streamable HTTP to query market data, fundamentals, filings, watchlists, positions, and analytics. The same server delivers the shipped NSE research skill, so a connected client can install it and use it in every session.

---

## 1. Overview & Connection Architecture

The server uses the Streamable HTTP transport in stateless mode with direct JSON responses. It mounts under the `/api/mcp` prefix. The full endpoint URL is `/api/mcp/mcp`.

- **Development endpoint**: `http://127.0.0.1:4455/api/mcp/mcp`
- **Desktop endpoint**: `http://127.0.0.1:4747/api/mcp/mcp` (once enabled)
- **Binding**: Loopback only (`127.0.0.1`).
- **Authentication**: No authentication token is required. The launch-token guard exempts `/api/mcp` and `/api/skills/`.
- **Research skills**: Served as MCP tools, `skill://` resources, a prompt, and the native skills extension (protocol `2026-07-28`). The HTTP fallback lives under `/api/skills`.

---

## 2. Server Setup

### Development Mode

To run the backend directly from source:

1. Navigate to the backend directory:
   ```bash
   cd backend
   ```
2. Activate your virtual environment:
   ```bash
   source .venv/bin/activate
   # On Windows: .venv\Scripts\activate
   ```
3. Install dependencies:
   ```bash
   pip install -e ".[dev]"
   ```
4. Start the FastAPI server:
   ```bash
   uvicorn main:app --port 4455
   ```

### Desktop Application

In the desktop application, the MCP server is optional and disabled by default.

To enable the server:

1. Open **Settings > Intelligence** in the desktop application.
2. Toggle **Local MCP Server** to enabled.
3. Configure your desired port (default: `4747`, allowed range: `1024-65535`).
4. Restart the desktop application to apply the change.

---

## 3. Protocol & JSON-RPC Requests

The server accepts standard JSON-RPC 2.0 requests over HTTP POST.

### Required Headers

Clients must send the following headers:
- `Content-Type: application/json`
- `Accept: application/json, text/event-stream`

### Protocol Eras

The server supports both MCP protocol eras:

- **Legacy handshake**: `initialize` negotiates up to `2025-11-25`. Most clients start here and work with the tools, resources, and prompts.
- **Modern handshake**: `server/discover` negotiates `2026-07-28`. A modern request must carry the `MCP-Protocol-Version: 2026-07-28` and `Mcp-Method: <method>` headers, and `params._meta` must contain `io.modelcontextprotocol/protocolVersion` and `io.modelcontextprotocol/clientCapabilities`. Without the headers the request falls back to legacy dispatch and unknown methods return `-32601`.

Clients that support protocol auto-negotiation send these headers for you. The native skills extension is only reachable on the modern era.

### Example Request (`tools/list`)

```bash
curl -X POST http://127.0.0.1:4455/api/mcp/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}'
```

### Python Example

```python
import requests

url = "http://127.0.0.1:4455/api/mcp/mcp"
headers = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
payload = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/list",
}

response = requests.post(url, json=payload, headers=headers, timeout=30)
data = response.json()
print(f"Discovered {len(data['result']['tools'])} tools")
```

---

## 4. Client Configurations

Use the server name `blm-terminal` in every client. If you changed the port from `4747`, replace `4747` with your configured port.

All clients use `http://127.0.0.1:<port>/api/mcp/mcp`. The endpoint has no authentication and binds to loopback only.

### Claude Code

```bash
claude mcp add --transport http blm-terminal --scope user http://127.0.0.1:4747/api/mcp/mcp
```

Set the request timeout to 600000 ms. Claude Code caps an idle session at five minutes. The native MCP skills extension needs Claude Code 2.1.331 or newer.

### Codex

```bash
codex mcp add blm-terminal --url http://127.0.0.1:4747/api/mcp/mcp
```

Or add this to `~/.codex/config.toml`:

```toml
mcp_optional_startup_grace_ms = 0

[mcp_servers.blm-terminal]
url = "http://127.0.0.1:4747/api/mcp/mcp"
startup_timeout_sec = 30
tool_timeout_sec = 120
default_tools_approval_mode = "auto"
```

Never set `required = true`. The Codex sandbox can block writes outside the workspace, so approve the skill install.

### Antigravity

Add this to `~/.gemini/config/mcp_config.json`:

```json
{
  "mcpServers": {
    "blm-terminal": {
      "serverUrl": "http://127.0.0.1:4747/api/mcp/mcp",
      "timeoutSeconds": 600
    }
  }
}
```

Antigravity has no MCP prompts and loads tools lazily. Delete any older duplicate entry, then restart.

### Gemini CLI

Add this to `~/.gemini/settings.json`. The key is `httpUrl`, not `url`:

```json
{
  "mcpServers": {
    "blm-terminal": {
      "httpUrl": "http://127.0.0.1:4747/api/mcp/mcp",
      "timeout": 600000
    }
  }
}
```

If the config has an `mcp.allowed` allowlist, add `blm-terminal` to it. Gemini CLI asks for consent on every skill trigger.

### OpenCode

Add this to `~/.config/opencode/opencode.json`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "blm-terminal": {
      "type": "remote",
      "url": "http://127.0.0.1:4747/api/mcp/mcp",
      "enabled": true,
      "oauth": false
    }
  }
}
```

Set `oauth` to `false` so OpenCode does not start an OAuth flow against the loopback server. OpenCode reloads config without a restart. It can also read the live skill catalog at `http://127.0.0.1:4747/api/skills/catalog/index.json`.

### Claude Desktop

Claude Desktop speaks stdio and cannot call a plain loopback HTTP URL. Bridge it with `mcp-remote` in `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "blm-terminal": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "--allow-http", "--transport", "http-only", "http://127.0.0.1:4747/api/mcp/mcp"]
    }
  }
}
```

Windows path: `%APPDATA%\Claude\claude_desktop_config.json`. macOS path: `~/Library/Application Support/Claude/claude_desktop_config.json`. Keep each npx argument in its own array element with no spaces inside an argument. Quit Claude Desktop fully, then reopen it. Claude Desktop has no global skill folder, so upload the skill zip through Settings > Capabilities > Skills. The upload needs a paid plan with code execution enabled.

### Cursor

Add this to `~/.cursor/mcp.json`. Do not add a `type` field:

```json
{
  "mcpServers": {
    "blm-terminal": { "url": "http://127.0.0.1:4747/api/mcp/mcp" }
  }
}
```

Restart Cursor. It must be version 3.30 or newer to negotiate the modern protocol.

### VS Code / Copilot

Add this to `~/.copilot/mcp-config.json`. The `timeout` is required because the default is 30 seconds:

```json
{
  "mcpServers": {
    "blm-terminal": {
      "type": "http",
      "url": "http://127.0.0.1:4747/api/mcp/mcp",
      "tools": ["*"],
      "timeout": 600000
    }
  }
}
```

Prefer `~/.copilot/mcp-config.json` because `.vscode/mcp.json` is deprecated. Copilot has no MCP prompts. The native skills extension needs Copilot 1.147 or newer and a per-server approval. Use `${NAME}` syntax, never `${env:NAME}`.

### Devin Desktop

```bash
devin mcp add -s user blm-terminal --url http://127.0.0.1:4747/api/mcp/mcp
```

Or add this to `%APPDATA%\devin\mcp_config.json`:

```json
{
  "mcpServers": {
    "blm-terminal": { "url": "http://127.0.0.1:4747/api/mcp/mcp" }
  }
}
```

The `devin mcp add` command defaults to local scope, so pass `-s user`. Do not target the legacy Windsurf config file.

### Other clients

Use the same URL with the key names your client documents. Some clients want `serverUrl` or `httpUrl` instead of `url`. Some need an explicit `type`.

The desktop app can generate the exact prompt for any of these clients. Open **Settings > Intelligence > External AI access**, pick the client, and copy the prompt.

---

## 5. Skills over MCP

The backend ships the `nse-stock-research` skill. It carries the NSE research workflow, the tool catalog, and reference files under `backend/app/skills/nse-stock-research/`.

Clients can load the skill through four layers:

1. **Native skills extension**: The server advertises `io.modelcontextprotocol/skills` and implements `skills/list` and `skills/get` on protocol `2026-07-28`. Each skill entry carries its URI, portable frontmatter, and a resource manifest with sha256 digests. Files are read through `resources/read` on `skill://` URIs.
2. **Universal MCP tools**: `blm_list_skills` returns every skill manifest. `blm_get_skill` takes a skill name and an optional file path. The `nse-stock-research` prompt returns the skill body directly.
3. **Resources**: Each skill file is a `skill://<name>/<path>` resource, including the generated `references/tool-catalog.md`.
4. **HTTP catalog**: `GET /api/skills/{name}/download` returns a zip of the folder (`?file=<relative-path>` returns one file). `GET /api/skills/catalog/index.json` lists the catalog. `GET /api/skills/catalog/{name}/{path}` returns one file.

The setup prompt writes the skill to four global folders. Four copies cover every file-based client:

- `~/.agents/skills/<name>/SKILL.md` for Codex, Cursor, Gemini CLI, OpenCode, Devin, and Antigravity CLI.
- `~/.claude/skills/<name>/SKILL.md` for Claude Code.
- `~/.copilot/skills/<name>/SKILL.md` for VS Code / Copilot.
- `~/.gemini/config/skills/<name>/SKILL.md` for Antigravity.

Claude Desktop has no global folder and uses the manual zip upload. All installs are idempotent. Re-running the prompt updates the skill and keeps the existing server entry.

---

## 6. Tools & Capabilities

The server registers 71 tools (69 market tools plus `blm_list_skills` and `blm_get_skill`). Call `tools/list` to inspect the full tool schemas.

Every tool carries MCP annotations. Read tools set `readOnlyHint: true`. Write tools set `readOnlyHint: false`. The destructive writes (`remove_watchlist_item`, `bulk_replace_watchlist`, `update_position_leg`, `delete_position_leg`, `delete_position`) also set `destructiveHint: true`, so clients ask before they run.

Large results are paged:

- `list_stock_universe` accepts `limit` (1-2000, default 200) and `fields`.
- `search_stock_universe` accepts `limit` (1-500, default 100) and `fields`.
- `company_fdm` accepts `sections` to fetch only the sections you need.

The tools cover five functional categories:
1. **Health & Status**: Verify backend connectivity and system health.
2. **Watchlists & Positions**: Manage watchlists and track user positions.
3. **Market Data & Screeners**: Query NSE quotes, movers, Screener fundamentals, and run TQL queries.
4. **Filings & News**: Read corporate filings, announcements, and sentiment-tagged news.
5. **Documents & Analytics**: Parse PDFs, analyze CSV data, view company FDM profiles, and optimize portfolios.

---

## 7. Implementation Details & Lifespan Architecture

The backend uses the official MCP Python SDK (`mcp>=2,<3`). It instantiates the `MCPServer` class in `app/mcp_server.py`.

FastAPI does not run sub-app lifespans when an application mounts via `app.mount("/api/mcp", ...)`. To ensure the MCP session manager starts correctly, `main.py` enters the session manager explicitly within its main lifespan context:

```python
async with mcp_server.mcp._lowlevel_server._session_manager.run():
    yield
```

This workaround uses a private SDK API (`_lowlevel_server._session_manager`).

### Testing

The MCP transport, annotations, skill tools, and native extension have in-process tests. They need no server and no NSE calls:

- `tests/test_mcp_transport.py` — dual-era handshake, unknown method, GET stream.
- `tests/test_mcp_annotations.py` — read, write, and destructive hints in `tools/list`.
- `tests/test_mcp_skills_layer.py` — skill tools, `skill://` resources, prompt.
- `tests/test_mcp_skills_extension.py` — `skills/list` and `skills/get` on the modern era.
- `tests/test_skills.py` — skill service, HTTP endpoints, token-guard wiring.

Run them from `backend/`:

```bash
pytest tests/test_mcp_transport.py tests/test_mcp_annotations.py tests/test_mcp_skills_layer.py tests/test_mcp_skills_extension.py tests/test_skills.py
```

`tests/test_mcp.py` remains the live-server integration suite. Start `uvicorn main:app --port 4455` before running it.

---

## 8. History

The backend previously used a stdio transport (`run_mcp_stdio.py`) and a Claude Desktop extension bundle (`blm-mcp-bundle`). Both were removed intentionally in commit `10b22408` during desktop app conversion. Modern clients support direct Streamable HTTP connections, and the HTTP mount was restored to provide native loopback connectivity.

The research-skill layer was added later: the `nse-stock-research` asset, the `/api/skills` HTTP endpoints, the universal MCP tools/resources/prompt, and the native `io.modelcontextprotocol/skills` extension. The PyInstaller build scripts bundle `app/skills` so the frozen executable serves the same skill files.
