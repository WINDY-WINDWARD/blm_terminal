import { describe, expect, it } from 'vitest';
import {
  DEFAULT_MCP_PORT,
  EXTERNAL_AI_CLIENTS,
  MCP_SERVER_ALIAS,
  SKILL_INSTALL_DIRECTORIES,
  buildMcpUrl,
  buildSkillDownloadUrl,
  buildSkillsCatalogUrl,
  generateSetupPrompt,
  getExternalAiClient,
  renderClientConnection,
} from './externalAiClients';

describe('buildMcpUrl', () => {
  it('builds the default loopback endpoint', () => {
    expect(buildMcpUrl()).toBe(`http://127.0.0.1:${DEFAULT_MCP_PORT}/api/mcp/mcp`);
  });

  it('builds a custom port endpoint', () => {
    expect(buildMcpUrl(5555)).toBe('http://127.0.0.1:5555/api/mcp/mcp');
  });

  it.each([0, 1023, 65536, 4747.5, Number.NaN])('rejects invalid port %s', (port) => {
    expect(() => buildMcpUrl(port)).toThrow(RangeError);
  });
});

describe('buildSkillsCatalogUrl', () => {
  it('builds the catalog URL', () => {
    expect(buildSkillsCatalogUrl(4747)).toBe('http://127.0.0.1:4747/api/skills/catalog/index.json');
  });

  it('builds the skill download URL', () => {
    expect(buildSkillDownloadUrl(4747)).toBe(
      'http://127.0.0.1:4747/api/skills/nse-stock-research/download'
    );
  });

  it('rejects invalid ports', () => {
    expect(() => buildSkillsCatalogUrl(80)).toThrow(RangeError);
  });
});

describe('EXTERNAL_AI_CLIENTS', () => {
  it('covers the planned nine clients plus a generic entry', () => {
    const ids = EXTERNAL_AI_CLIENTS.map((client) => client.id);
    expect(ids).toEqual([
      'claude-code',
      'codex',
      'antigravity',
      'gemini-cli',
      'opencode',
      'claude-desktop',
      'cursor',
      'copilot',
      'devin',
      'other',
    ]);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it('does not target clients that are outside the plan', () => {
    const ids = EXTERNAL_AI_CLIENTS.map((client) => client.id);
    expect(ids).not.toContain('cline');
    expect(ids).not.toContain('windsurf');
  });

  it('uses the blm-terminal alias and never the old alias', () => {
    expect(MCP_SERVER_ALIAS).toBe('blm-terminal');
    for (const client of EXTERNAL_AI_CLIENTS) {
      const rendered = renderClientConnection(client, 'http://127.0.0.1:4747/api/mcp/mcp');
      expect(rendered).not.toMatch(/"blm"\s*:/);
      expect(rendered).not.toMatch(/\bblm\b(?!-)/);
    }
  });

  it('gives every client a complete, renderable config', () => {
    for (const client of EXTERNAL_AI_CLIENTS) {
      expect(client.label.length).toBeGreaterThan(0);
      expect(client.tagline.length).toBeGreaterThan(0);
      expect(client.configTarget.length).toBeGreaterThan(0);
      expect(client.verification.length).toBeGreaterThan(0);
      expect(client.warnings.length).toBeGreaterThan(0);
      expect(client.docsUrl.startsWith('https://')).toBe(true);
      expect(client.connection).toContain('{{url}}');

      const rendered = renderClientConnection(client, 'http://127.0.0.1:4747/api/mcp/mcp');
      expect(rendered).toContain('http://127.0.0.1:4747/api/mcp/mcp');
      expect(rendered).not.toContain('{{url}}');
    }
  });

  it('maps each client to its documented skill folder', () => {
    expect(getExternalAiClient('claude-code').skillDirectory).toBe('~/.claude/skills');
    expect(getExternalAiClient('copilot').skillDirectory).toBe('~/.copilot/skills');
    expect(getExternalAiClient('antigravity').skillDirectory).toBe('~/.gemini/config/skills');
    expect(getExternalAiClient('codex').skillDirectory).toBe('~/.agents/skills');
    expect(getExternalAiClient('opencode').skillDirectory).toBe('~/.agents/skills');
    expect(getExternalAiClient('claude-desktop').skillDirectory).toBeNull();
  });

  it('writes all four shared skill folders', () => {
    expect(SKILL_INSTALL_DIRECTORIES).toEqual([
      '~/.agents/skills',
      '~/.claude/skills',
      '~/.copilot/skills',
      '~/.gemini/config/skills',
    ]);
  });

  it('throws for an unknown id', () => {
    expect(() => getExternalAiClient('nope' as never)).toThrow('Unknown external AI client');
  });
});

describe('generateSetupPrompt', () => {
  it('builds the Claude Code prompt with the nine-step procedure', () => {
    const prompt = generateSetupPrompt({ clientId: 'claude-code' });

    expect(prompt).toContain('Claude Code');
    expect(prompt).toContain('http://127.0.0.1:4747/api/mcp/mcp');
    expect(prompt).toContain('claude mcp add --transport http blm-terminal --scope user');
    expect(prompt).toContain('health_check');
    expect(prompt).toContain('blm_list_skills');
    expect(prompt).toContain('blm_get_skill');
    expect(prompt).toContain('skills/list');
    expect(prompt).toContain('skills/get');
    expect(prompt).toContain('2026-07-28');
    expect(prompt).toContain('UTF-8 without a BOM');
    expect(prompt).toContain('Merge the entry into the existing config');
    expect(prompt).toContain('Research RELIANCE on NSE');
    expect(prompt).toContain('~/.claude/skills/nse-stock-research/');
    expect(prompt).toContain('http://127.0.0.1:4747/api/skills/nse-stock-research/download');
    expect(prompt).toContain('Never report success for a step you did not complete');
    expect(prompt).not.toContain('{{url}}');
    expect(prompt).not.toContain('{{catalogUrl}}');
  });

  it('installs the skill to all four shared folders for every file-based client', () => {
    for (const clientId of ['claude-code', 'codex', 'antigravity', 'gemini-cli', 'opencode', 'cursor', 'copilot', 'devin', 'other'] as const) {
      const prompt = generateSetupPrompt({ clientId });
      expect(prompt).toContain('~/.agents/skills/nse-stock-research/');
      expect(prompt).toContain('~/.claude/skills/nse-stock-research/');
      expect(prompt).toContain('~/.copilot/skills/nse-stock-research/');
      expect(prompt).toContain('~/.gemini/config/skills/nse-stock-research/');
    }
  });

  it('uses a custom port everywhere', () => {
    const prompt = generateSetupPrompt({ clientId: 'codex', port: 5555 });
    expect(prompt).toContain('http://127.0.0.1:5555/api/mcp/mcp');
    expect(prompt).toContain('http://127.0.0.1:5555/api/skills/catalog/index.json');
    expect(prompt).not.toContain(':4747');
    expect(prompt).toContain('[mcp_servers.blm-terminal]');
    expect(prompt).toContain('startup_timeout_sec = 30');
    expect(prompt).toContain('tool_timeout_sec = 120');
    expect(prompt).toContain('mcp_optional_startup_grace_ms');
  });

  it('names the live catalog and disables oauth for OpenCode', () => {
    const prompt = generateSetupPrompt({ clientId: 'opencode' });
    expect(prompt).toContain('~/.agents/skills/nse-stock-research/');
    expect(prompt).toContain('"type": "remote"');
    expect(prompt).toContain('"oauth": false');
    expect(prompt).toContain('http://127.0.0.1:4747/api/skills/catalog/index.json');
  });

  it('uses the correct bridge flags and zip upload for Claude Desktop', () => {
    const prompt = generateSetupPrompt({ clientId: 'claude-desktop' });
    expect(prompt).toContain('mcp-remote');
    expect(prompt).toContain('--allow-http');
    expect(prompt).toContain('http-only');
    expect(prompt).toContain('claude_desktop_config.json');
    expect(prompt).toContain('Settings > Capabilities > Skills');
    expect(prompt).not.toContain('~/.agents/skills/nse-stock-research/');
  });

  it('documents the Antigravity serverUrl and timeout', () => {
    const prompt = generateSetupPrompt({ clientId: 'antigravity' });
    expect(prompt).toContain('"serverUrl": "http://127.0.0.1:4747/api/mcp/mcp"');
    expect(prompt).toContain('"timeoutSeconds": 600');
  });

  it('uses httpUrl and a long timeout for Gemini CLI', () => {
    const prompt = generateSetupPrompt({ clientId: 'gemini-cli' });
    expect(prompt).toContain('"httpUrl": "http://127.0.0.1:4747/api/mcp/mcp"');
    expect(prompt).toContain('"timeout": 600000');
    expect(prompt).not.toContain('gemini mcp add');
  });

  it('enables all tools and a long timeout for Copilot', () => {
    const prompt = generateSetupPrompt({ clientId: 'copilot' });
    expect(prompt).toContain('"type": "http"');
    expect(prompt).toContain('"tools": ["*"]');
    expect(prompt).toContain('"timeout": 600000');
  });

  it('uses a base URL without a trailing path for the skill download', () => {
    const prompt = generateSetupPrompt({ clientId: 'cursor' });
    expect(prompt).toContain('GET http://127.0.0.1:4747/api/skills/nse-stock-research/download');
  });

  it('rejects an invalid port', () => {
    expect(() => generateSetupPrompt({ clientId: 'claude-code', port: 80 })).toThrow(RangeError);
  });
});
