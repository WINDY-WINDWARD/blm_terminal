/**
 * External AI client matrix and setup-prompt generator.
 *
 * BLM Terminal serves its research skills and 71 MCP tools over a
 * Streamable HTTP MCP endpoint at `http://127.0.0.1:<port>/api/mcp/mcp`.
 * This module describes how each supported client connects to that endpoint
 * and builds the copy-paste prompt the user gives their own AI agent.
 *
 * Pure data and string helpers: no browser APIs, safe to import anywhere.
 */

export const DEFAULT_MCP_PORT = 4747;
export const MCP_PATH = '/api/mcp/mcp';
export const SKILL_NAME = 'nse-stock-research';
export const SKILLS_CATALOG_PATH = '/api/skills/catalog/index.json';
export const MCP_SERVER_ALIAS = 'blm-terminal';

/**
 * Global skill folders written by every setup prompt. Four copies cover all
 * nine clients: the cross-client `~/.agents` folder plus the Claude, Copilot
 * and Antigravity folders. Each install is idempotent.
 */
export const SKILL_INSTALL_DIRECTORIES: readonly string[] = [
  '~/.agents/skills',
  '~/.claude/skills',
  '~/.copilot/skills',
  '~/.gemini/config/skills',
];

export type ExternalAiClientId =
  | 'claude-code'
  | 'codex'
  | 'antigravity'
  | 'gemini-cli'
  | 'opencode'
  | 'claude-desktop'
  | 'cursor'
  | 'copilot'
  | 'devin'
  | 'other';

export type ExternalAiClientKind = 'cli' | 'desktop' | 'ide';

export interface ExternalAiClient {
  id: ExternalAiClientId;
  label: string;
  kind: ExternalAiClientKind;
  /** One-line description shown in the client picker. */
  tagline: string;
  /** Where the connection is configured (file path or UI location). */
  configTarget: string;
  /** Command or config snippet. `{{url}}` is replaced with the MCP URL. */
  connection: string;
  /**
   * Primary global skills directory for this client, or null when the client
   * has no file-based skill install and needs the MCP or ZIP path instead.
   */
  skillDirectory: string | null;
  /** How the user confirms the server and skill loaded. */
  verification: string;
  /** Client-specific hazards the agent must respect. */
  warnings: string;
  /** Client-specific guidance appended to the setup prompt. */
  notes: string;
  /** Official documentation for MCP configuration. */
  docsUrl: string;
}

/** Validate a port and build the loopback MCP endpoint URL. */
export function buildMcpUrl(port: number = DEFAULT_MCP_PORT): string {
  if (!Number.isInteger(port) || port < 1024 || port > 65535) {
    throw new RangeError(`MCP port must be an integer between 1024 and 65535, got ${port}`);
  }
  return `http://127.0.0.1:${port}${MCP_PATH}`;
}

/** Build the live skill catalog URL (OpenCode and manual installs). */
export function buildSkillsCatalogUrl(port: number = DEFAULT_MCP_PORT): string {
  if (!Number.isInteger(port) || port < 1024 || port > 65535) {
    throw new RangeError(`MCP port must be an integer between 1024 and 65535, got ${port}`);
  }
  return `http://127.0.0.1:${port}${SKILLS_CATALOG_PATH}`;
}

/** Build the zip download URL for a skill. */
export function buildSkillDownloadUrl(
  port: number = DEFAULT_MCP_PORT,
  skillName: string = SKILL_NAME
): string {
  if (!Number.isInteger(port) || port < 1024 || port > 65535) {
    throw new RangeError(`MCP port must be an integer between 1024 and 65535, got ${port}`);
  }
  return `http://127.0.0.1:${port}/api/skills/${skillName}/download`;
}

/** Replace the `{{url}}` placeholder in a client connection snippet. */
export function renderClientConnection(client: ExternalAiClient, url: string): string {
  return client.connection.split('{{url}}').join(url);
}

export const EXTERNAL_AI_CLIENTS: readonly ExternalAiClient[] = [
  {
    id: 'claude-code',
    label: 'Claude Code',
    kind: 'cli',
    tagline: 'Anthropic terminal agent. Native MCP skills support.',
    configTarget: 'Claude Code CLI (user scope, no file edit needed)',
    connection: 'claude mcp add --transport http blm-terminal --scope user {{url}}',
    skillDirectory: '~/.claude/skills',
    verification: 'Run `claude mcp list`. It must show `blm-terminal` as connected. Then run `/skills` inside Claude Code and confirm `nse-stock-research` is listed.',
    warnings:
      'Raise the request timeout to 600000 ms. Claude Code caps idle sessions at five minutes. The native MCP skills extension needs Claude Code 2.1.331 or newer. On older versions use the file install.',
    notes:
      'Claude Code reads personal skills from ~/.claude/skills/<name>/SKILL.md. ' +
      'Use user scope so the server and skill are available in every project.',
    docsUrl: 'https://docs.claude.com/en/docs/claude-code/mcp',
  },
  {
    id: 'codex',
    label: 'Codex',
    kind: 'cli',
    tagline: 'OpenAI coding agent. TOML MCP config.',
    configTarget: '~/.codex/config.toml',
    connection:
      'codex mcp add blm-terminal --url {{url}}\n\n' +
      '# or add to ~/.codex/config.toml:\n' +
      '[mcp_servers.blm-terminal]\n' +
      'url = "{{url}}"\n' +
      'startup_timeout_sec = 30\n' +
      'tool_timeout_sec = 120\n' +
      'default_tools_approval_mode = "auto"',
    skillDirectory: '~/.agents/skills',
    verification: 'Restart Codex, then run `codex mcp list`. It must show `blm-terminal`. Start a session and confirm the BLM tools appear.',
    warnings:
      'Never set `required = true` on the server entry. Add `mcp_optional_startup_grace_ms = 0` at the top level of the config. The Codex sandbox can block writes outside the workspace, so approve the skill install or run it with write approval.',
    notes:
      'Codex reads the cross-client skill folder ~/.agents/skills/<name>/SKILL.md. ' +
      'Keep the server entry in the user-level config, not a project config.',
    docsUrl: 'https://developers.openai.com/codex/mcp',
  },
  {
    id: 'antigravity',
    label: 'Antigravity',
    kind: 'ide',
    tagline: 'Google agentic IDE. JSON MCP config.',
    configTarget: '~/.gemini/config/mcp_config.json',
    connection:
      '// ~/.gemini/config/mcp_config.json\n' +
      '{\n' +
      '  "mcpServers": {\n' +
      '    "blm-terminal": {\n' +
      '      "serverUrl": "{{url}}",\n' +
      '      "timeoutSeconds": 600\n' +
      '    }\n' +
      '  }\n' +
      '}',
    skillDirectory: '~/.gemini/config/skills',
    verification: 'Restart Antigravity. Open the MCP panel and confirm `blm-terminal` is connected with 71 tools.',
    warnings:
      'Antigravity has no MCP prompts, so the `nse-stock-research` prompt is not listed. Delete any older duplicate server entry. Antigravity loads tools lazily, so mark three to six BLM tools as eager if the panel offers that setting.',
    notes:
      'Antigravity reads skills from ~/.gemini/config/skills/<name>/SKILL.md. ' +
      'It also needs the ~/.agents/skills copy because the CLI shares that folder.',
    docsUrl: 'https://antigravity.google/docs/mcp',
  },
  {
    id: 'gemini-cli',
    label: 'Gemini CLI',
    kind: 'cli',
    tagline: 'Google terminal agent. HTTP MCP transport.',
    configTarget: '~/.gemini/settings.json',
    connection:
      '// ~/.gemini/settings.json\n' +
      '{\n' +
      '  "mcpServers": {\n' +
      '    "blm-terminal": {\n' +
      '      "httpUrl": "{{url}}",\n' +
      '      "timeout": 600000\n' +
      '    }\n' +
      '  }\n' +
      '}',
    skillDirectory: '~/.agents/skills',
    verification: 'Restart Gemini CLI, then run `/mcp`. It must list `blm-terminal` as connected.',
    warnings:
      'Gemini CLI uses the key `httpUrl`, not `url`. If the config has an `mcp.allowed` allowlist, add `blm-terminal` to it. Gemini CLI asks for consent on every skill trigger, so tell the user to expect that prompt.',
    notes:
      'Gemini CLI reads the cross-client skill folder ~/.agents/skills/<name>/SKILL.md.',
    docsUrl: 'https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md',
  },
  {
    id: 'opencode',
    label: 'OpenCode',
    kind: 'cli',
    tagline: 'Open-source terminal agent. JSON config + live skill catalog.',
    configTarget: '~/.config/opencode/opencode.json',
    connection:
      '// ~/.config/opencode/opencode.json\n' +
      '{\n' +
      '  "$schema": "https://opencode.ai/config.json",\n' +
      '  "mcp": {\n' +
      '    "blm-terminal": {\n' +
      '      "type": "remote",\n' +
      '      "url": "{{url}}",\n' +
      '      "enabled": true,\n' +
      '      "oauth": false\n' +
      '    }\n' +
      '  }\n' +
      '}',
    skillDirectory: '~/.agents/skills',
    verification: 'OpenCode reloads config without a restart. Confirm `blm-terminal` is listed as a connected MCP server and the BLM tools are available.',
    warnings:
      'Set `oauth` to false so OpenCode does not start an OAuth flow against the loopback server. Keep the protocol mode on auto so the server can negotiate the version. OpenCode also reads the live HTTP skill catalog, so it can refresh the skill without a reinstall.',
    notes:
      'OpenCode reads the cross-client skill folder ~/.agents/skills/<name>/SKILL.md. ' +
      'It can also refresh the skill from the live HTTP catalog at {{catalogUrl}}.',
    docsUrl: 'https://opencode.ai/docs/mcp-servers/',
  },
  {
    id: 'claude-desktop',
    label: 'Claude Desktop',
    kind: 'desktop',
    tagline: 'Claude desktop app. Connects through the mcp-remote bridge.',
    configTarget: 'claude_desktop_config.json',
    connection:
      '// Windows: %APPDATA%\\Claude\\claude_desktop_config.json\n' +
      '// macOS: ~/Library/Application Support/Claude/claude_desktop_config.json\n' +
      '{\n' +
      '  "mcpServers": {\n' +
      '    "blm-terminal": {\n' +
      '      "command": "npx",\n' +
      '      "args": ["-y", "mcp-remote", "--allow-http", "--transport", "http-only", "{{url}}"]\n' +
      '    }\n' +
      '  }\n' +
      '}',
    skillDirectory: null,
    verification: 'Quit Claude Desktop completely, then open it again. Open the connector menu and confirm `blm-terminal` is connected.',
    warnings:
      'Claude Desktop cannot call a plain loopback HTTP URL, so it must use the mcp-remote bridge with `--allow-http` and `--transport http-only`. Keep every npx argument in its own array element with no spaces inside an argument. Claude Desktop has no global skill folder: upload the skill zip through Settings > Capabilities > Skills. The upload needs a paid plan with code execution enabled.',
    notes:
      'Claude Desktop keeps the skill as an uploaded zip, not a file on disk. ' +
      'Use the mcp-remote bridge for MCP and the manual zip upload for the skill.',
    docsUrl: 'https://modelcontextprotocol.io/docs/develop/connect-local-servers',
  },
  {
    id: 'cursor',
    label: 'Cursor',
    kind: 'ide',
    tagline: 'AI code editor. Remote MCP via mcp.json.',
    configTarget: '~/.cursor/mcp.json',
    connection:
      '// ~/.cursor/mcp.json\n' +
      '{\n' +
      '  "mcpServers": {\n' +
      '    "blm-terminal": { "url": "{{url}}" }\n' +
      '  }\n' +
      '}',
    skillDirectory: '~/.agents/skills',
    verification: 'Restart Cursor. Open Settings > MCP and confirm `blm-terminal` is connected and lists the BLM tools.',
    warnings:
      'Do not add a `type` field to the Cursor entry. Cursor must be version 3.30 or newer to negotiate the modern protocol. The skill folder name must match the skill name exactly.',
    notes:
      'Cursor reads the cross-client skill folder ~/.agents/skills/<name>/SKILL.md.',
    docsUrl: 'https://docs.cursor.com/context/model-context-protocol',
  },
  {
    id: 'copilot',
    label: 'VS Code / Copilot',
    kind: 'ide',
    tagline: 'GitHub Copilot in VS Code. Native skills support.',
    configTarget: '~/.copilot/mcp-config.json',
    connection:
      '// ~/.copilot/mcp-config.json\n' +
      '{\n' +
      '  "mcpServers": {\n' +
      '    "blm-terminal": {\n' +
      '      "type": "http",\n' +
      '      "url": "{{url}}",\n' +
      '      "tools": ["*"],\n' +
      '      "timeout": 600000\n' +
      '    }\n' +
      '  }\n' +
      '}',
    skillDirectory: '~/.copilot/skills',
    verification: 'Reload the VS Code window. Open the Copilot chat tools picker and confirm `blm-terminal` is connected with all tools enabled.',
    warnings:
      'Set the timeout to 600000. The default is 30 seconds and will cut off research calls. Prefer ~/.copilot/mcp-config.json because .vscode/mcp.json is deprecated. Copilot has no MCP prompts. The native skills extension needs VS Code with Copilot 1.147 or newer and a per-server approval. Use `${NAME}` syntax, never `${env:NAME}`.',
    notes:
      'Copilot reads skills from ~/.copilot/skills/<name>/SKILL.md. ' +
      'The disk copy avoids the per-server skill approval prompt.',
    docsUrl: 'https://code.visualstudio.com/docs/copilot/customization/mcp-servers',
  },
  {
    id: 'devin',
    label: 'Devin Desktop',
    kind: 'desktop',
    tagline: 'Devin desktop agent. JSON MCP config.',
    configTarget: '%APPDATA%\\devin\\mcp_config.json',
    connection:
      'devin mcp add -s user blm-terminal --url {{url}}\n\n' +
      '// or %APPDATA%\\devin\\mcp_config.json\n' +
      '{\n' +
      '  "mcpServers": {\n' +
      '    "blm-terminal": { "url": "{{url}}" }\n' +
      '  }\n' +
      '}',
    skillDirectory: '~/.agents/skills',
    verification: 'Refresh the Devin MCP panel and confirm `blm-terminal` is connected. Restart Devin if the panel does not refresh.',
    warnings:
      'The `devin mcp add` command defaults to local scope, so pass `-s user`. Do not target the legacy Windsurf config file, which is editor-only.',
    notes:
      'Devin reads the cross-client skill folder ~/.agents/skills/<name>/SKILL.md.',
    docsUrl: 'https://docs.devin.ai/',
  },
  {
    id: 'other',
    label: 'Other client',
    kind: 'cli',
    tagline: 'Any MCP client that supports Streamable HTTP.',
    configTarget: 'Your client MCP configuration',
    connection:
      '// Generic Streamable HTTP server entry\n' +
      '{\n' +
      '  "mcpServers": {\n' +
      '    "blm-terminal": { "url": "{{url}}" }\n' +
      '  }\n' +
      '}',
    skillDirectory: '~/.agents/skills',
    verification: 'Reload the client and confirm `blm-terminal` is connected and lists the BLM tools.',
    warnings:
      'Use the key names your client documents. Some clients use `serverUrl` or `httpUrl` instead of `url`, and some need an explicit `type` field.',
    notes:
      'If the client supports the cross-client skill folder, install to ~/.agents/skills. ' +
      'Otherwise use `blm_get_skill` at runtime.',
    docsUrl: 'https://modelcontextprotocol.io/docs/develop/connect-local-servers',
  },
];

/** Look up a client by id. Throws when the id is not in the matrix. */
export function getExternalAiClient(id: ExternalAiClientId): ExternalAiClient {
  const client = EXTERNAL_AI_CLIENTS.find((entry) => entry.id === id);
  if (!client) {
    throw new Error(`Unknown external AI client: ${id}`);
  }
  return client;
}

export interface SetupPromptOptions {
  clientId: ExternalAiClientId;
  port?: number;
  skillName?: string;
}

function skillInstallSection(client: ExternalAiClient, skillName: string, baseUrl: string): string {
  const folders = SKILL_INSTALL_DIRECTORIES.map(
    (dir) => `   - \`${dir}/${skillName}/\``
  ).join('\n');

  const shared =
    `Install the skill into all four global folders below. Overwrite only the files that belong to \`${skillName}\`. ` +
    'Create a folder when it is missing. Never delete or rewrite unrelated skills or config.\n\n' +
    `${folders}\n\n` +
    `   Download the skill zip from \`${baseUrl}/api/skills/${skillName}/download\` and extract it. ` +
    `The zip has a top-level \`${skillName}/\` folder. ` +
    `If the client cannot unzip, fetch each file from \`${baseUrl}/api/skills/${skillName}/download?file=<relative-path>\`.\n`;

  if (client.id === 'claude-desktop') {
    return (
      'Claude Desktop cannot read a global skill folder. Skip the four folder installs and upload the skill zip manually.\n\n' +
      `1. Open Settings > Capabilities > Skills in Claude Desktop.\n` +
      `2. Upload the zip from \`${baseUrl}/api/skills/${skillName}/download\`.\n` +
      '3. Confirm the upload succeeded. It needs a paid plan with code execution enabled.\n'
    );
  }

  if (client.id === 'opencode') {
    return (
      `${shared}\n` +
      '   OpenCode also reads the live HTTP catalog, so it can refresh the skill without a reinstall. ' +
      'Register the catalog URL if OpenCode asks for a skill source.'
    );
  }

  return shared;
}

/**
 * Build the prompt the user pastes into their own AI client.
 *
 * The prompt tells the agent to add the MCP server, verify it, install the
 * skill globally, and fetch every market fact from the terminal.
 */
export function generateSetupPrompt({
  clientId,
  port = DEFAULT_MCP_PORT,
  skillName = SKILL_NAME,
}: SetupPromptOptions): string {
  const client = getExternalAiClient(clientId);
  const url = buildMcpUrl(port);
  const catalogUrl = buildSkillsCatalogUrl(port);
  const baseUrl = `http://127.0.0.1:${port}`;
  const downloadUrl = buildSkillDownloadUrl(port, skillName);
  const connection = renderClientConnection(client, url);
  const notes = client.notes.split('{{catalogUrl}}').join(catalogUrl);

  return `You are connecting ${client.label} on this machine to BLM Terminal, a local NSE India market-research service. Follow every step in order. Do not skip a step. If a step fails, stop and report the exact command and error to the user. Do not invent a workaround and do not pretend a failed step passed.

## Connection facts
- MCP endpoint: ${url}
- Transport: Streamable HTTP, stateless. No authentication. Loopback only.
- Server name: \`${MCP_SERVER_ALIAS}\`
- Skills catalog: ${catalogUrl}
- Skill download: ${downloadUrl}
- BLM Terminal must be running. The endpoint exists only while the app runs.
- If the connection fails, ask the user to open BLM Terminal, go to Settings > Intelligence, turn on Local MCP Server, set port ${port}, and restart the app. Do not guess another port.

## Step 1 - Inspect this machine
1. Detect the operating system and the user home directory.
2. Use \`127.0.0.1\`, never \`localhost\`.
3. When you write JSON, write UTF-8 without a BOM. PowerShell 5.1 \`Out-File\` writes UTF-16 and the client rejects it. Use PowerShell 7 \`Set-Content -Encoding utf8\`, or \`[IO.File]::WriteAllText(path, text, [Text.UTF8Encoding]::new($false))\`.

## Step 2 - Add the MCP server
Configure ${client.configTarget}:

\`\`\`
${connection}
\`\`\`

Merge the entry into the existing config. Never replace the whole file and never remove other servers. Client note: ${notes}

## Step 3 - Verify the connection
1. Reload or restart ${client.label} so it reads the new configuration.
2. Call \`tools/list\`. It must contain \`health_check\`, \`blm_list_skills\`, and \`blm_get_skill\`, plus the market, news, screener, and portfolio tools.
3. Call \`health_check\`. It must return a healthy status.
4. If either check fails, stop. Report the exact error and tell the user that the terminal must be open and the MCP server must be enabled. Do not continue.

Client-specific warning: ${client.warnings}

## Step 4 - Download the skill
Fetch the shipped skill \`${skillName}\` from the terminal:

\`\`\`
GET ${baseUrl}/api/skills/${skillName}/download
\`\`\`

The zip contains \`${skillName}/SKILL.md\` and the \`references/\` folder. Fetch a single file with \`GET ${baseUrl}/api/skills/${skillName}/download?file=SKILL.md\` when the client cannot unzip. Never write your own version of the skill.

## Step 5 - Install the skill globally
${skillInstallSection(client, skillName, baseUrl)}

If the client has native skills support and negotiated protocol 2026-07-28 with the \`io.modelcontextprotocol/skills\` capability, also call \`skills/list\` and \`skills/get\` and read the \`skill://\` resources. The file install is still required, because it works for every client and every version.

## Step 6 - Verify the skill is visible
${client.verification}

## Step 7 - Smoke test
Ask the user to run this prompt in ${client.label}:

\`\`\`
Research RELIANCE on NSE and give me the current price, valuation, and the main catalyst and risk.
\`\`\`

The client must load \`${skillName}\`, call BLM tools, and quote the data timestamp. If it answers from memory without a tool call, the skill is not loaded. Fix the install and repeat.

## Step 8 - Report
Report exactly these facts:
1. The config file or command you changed.
2. The tool count from \`tools/list\`.
3. The skill folders you wrote, or the zip upload result for Claude Desktop.
4. The result of the smoke test.

If a step failed, say which step failed and show the error. Never report success for a step you did not complete.

## Step 9 - Re-run safety
Re-running this prompt must update the skill and keep the existing server entry. It must not duplicate the server entry, remove other servers, or touch unrelated config.`;
}
