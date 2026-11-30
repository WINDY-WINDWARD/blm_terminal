import type { DocField, WidgetDoc } from '../types';

export const mcpDoc: WidgetDoc = {
  command: 'mcp',
  title: 'MCP SERVER',
  summary:
    'Local Model Context Protocol server exposing market data, fundamentals, filings, and terminal tools to external AI clients.',
  kind: 'panel',
  order: 210,
  sections: [
    {
      heading: 'Connection',
      body: 'The server endpoint is /api/mcp/mcp. The development server listens at http://127.0.0.1:4455/api/mcp/mcp. The desktop application listens at http://127.0.0.1:4747/api/mcp/mcp when enabled.',
    },
    {
      heading: 'Enabling on desktop',
      items: [
        'Open Settings > Intelligence in the terminal.',
        'Toggle the Local MCP Server setting to enabled.',
        'Set the port field between 1024 and 65535, or keep 4747.',
        'Restart the desktop application to apply the port changes.',
      ],
    },
    {
      heading: 'Transport facts',
      items: [
        {
          name: 'Protocol',
          desc: 'Streamable HTTP transport that operates in stateless mode with JSON responses.',
        },
        {
          name: 'Authentication',
          desc: 'No authentication header is required. The service binds to localhost only.',
        },
        {
          name: 'Headers',
          desc: "Clients should send Accept 'application/json, text/event-stream'. Most clients send this header automatically.",
        },
      ] as DocField[],
    },
    {
      heading: 'Client setup',
      body: 'Replace 4747 with your configured port if you use a custom port number.',
      items: [
        {
          name: 'Claude Code',
          desc: 'claude mcp add --transport http blm-terminal --scope user http://127.0.0.1:4747/api/mcp/mcp',
        },
        {
          name: 'Codex (~/.codex/config.toml)',
          desc: '[mcp_servers.blm-terminal]\nurl = "http://127.0.0.1:4747/api/mcp/mcp"\nstartup_timeout_sec = 30\ntool_timeout_sec = 120',
        },
        {
          name: 'Antigravity (mcp_config.json)',
          desc: '{"mcpServers":{"blm-terminal":{"serverUrl":"http://127.0.0.1:4747/api/mcp/mcp","timeoutSeconds":600}}}',
        },
        {
          name: 'More clients',
          desc: 'Open Settings > Intelligence > External AI access to pick a client and copy the full setup prompt. It covers Claude Code, Codex, Antigravity, Gemini CLI, OpenCode, Claude Desktop, Cursor, VS Code/Copilot, and Devin.',
        },
      ] as DocField[],
    },
    {
      heading: 'Skills',
      body: 'The nse-stock-research skill teaches a client how to research NSE stocks with these tools. Four delivery paths use one source.',
      items: [
        {
          name: 'Native extension',
          desc: 'Protocol 2026-07-28 clients call skills/list and skills/get, then read skill:// resources.',
        },
        {
          name: 'Universal MCP',
          desc: 'Every client can call blm_list_skills and blm_get_skill, or read the skill:// resources directly.',
        },
        {
          name: 'Global file install',
          desc: 'The setup prompt writes the skill to ~/.agents/skills, ~/.claude/skills, ~/.copilot/skills, and ~/.gemini/config/skills.',
        },
        {
          name: 'HTTP catalog',
          desc: 'GET /api/skills/catalog/index.json lists every skill and version. OpenCode can refresh from it.',
        },
      ] as DocField[],
    },
    {
      heading: 'Tools',
      body: 'The server provides 71 tools: 69 domain tools plus blm_list_skills and blm_get_skill. Send a tools/list request to enumerate all registered tools.',
      items: [
        {
          name: 'Health & Status',
          desc: 'Health checks and service status queries.',
        },
        {
          name: 'Watchlists & Positions',
          desc: 'CRUD operations for watchlists and trading positions.',
        },
        {
          name: 'Market Data & Screeners',
          desc: 'NSE quotes, gainers, losers, Screener metrics, and TQL scans.',
        },
        {
          name: 'Filings & News',
          desc: 'Corporate announcements, regulatory filings, and company news.',
        },
        {
          name: 'Documents & Analytics',
          desc: 'PDF parsing, CSV analysis, company FDM summaries, and portfolio optimization.',
        },
      ] as DocField[],
    },
  ],
};
