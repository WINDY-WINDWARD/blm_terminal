import { describe, expect, it } from 'vitest';
import {
  DEFAULT_MCP_PORT,
  EXTERNAL_AI_CLIENTS,
  buildMcpUrl,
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

  it('rejects invalid ports', () => {
    expect(() => buildSkillsCatalogUrl(80)).toThrow(RangeError);
  });
});

describe('EXTERNAL_AI_CLIENTS', () => {
  it('covers the popular clients including OpenCode', () => {
    const ids = EXTERNAL_AI_CLIENTS.map((client) => client.id);
    expect(ids).toEqual(
      expect.arrayContaining([
        'claude-code',
        'codex',
        'antigravity',
        'gemini-cli',
        'opencode',
        'claude-desktop',
        'cursor',
        'cline',
        'windsurf',
      ])
    );
    expect(new Set(ids).size).toBe(ids.length);
  });

  it('gives every client a complete, renderable config', () => {
    for (const client of EXTERNAL_AI_CLIENTS) {
      expect(client.label.length).toBeGreaterThan(0);
      expect(client.tagline.length).toBeGreaterThan(0);
      expect(client.configTarget.length).toBeGreaterThan(0);
      expect(client.docsUrl.startsWith('https://')).toBe(true);
      expect(client.connection).toContain('{{url}}');

      const rendered = renderClientConnection(client, 'http://127.0.0.1:4747/api/mcp/mcp');
      expect(rendered).toContain('http://127.0.0.1:4747/api/mcp/mcp');
      expect(rendered).not.toContain('{{url}}');
    }
  });

  it('exposes the global skill folder only where it is documented', () => {
    expect(getExternalAiClient('claude-code').skillDirectory).toBe('~/.claude/skills');
    expect(getExternalAiClient('codex').skillDirectory).toBe('~/.codex/skills');
    expect(getExternalAiClient('opencode').skillDirectory).toBe('~/.config/opencode/skills');
    expect(getExternalAiClient('claude-desktop').skillDirectory).toBeNull();
  });

  it('throws for an unknown id', () => {
    expect(() => getExternalAiClient('nope' as never)).toThrow('Unknown external AI client');
  });
});

describe('generateSetupPrompt', () => {
  it('builds the Claude Code prompt with both connection and skill install', () => {
    const prompt = generateSetupPrompt({ clientId: 'claude-code' });

    expect(prompt).toContain('Claude Code');
    expect(prompt).toContain('http://127.0.0.1:4747/api/mcp/mcp');
    expect(prompt).toContain('claude mcp add --transport http --scope user blm');
    expect(prompt).toContain('health_check');
    expect(prompt).toContain('blm_list_skills');
    expect(prompt).toContain('blm_get_skill');
    expect(prompt).toContain('skills/list');
    expect(prompt).toContain('skills/get');
    expect(prompt).toContain('2026-07-28');
    expect(prompt).toContain('~/.claude/skills/nse-stock-research/');
    expect(prompt).toContain('http://127.0.0.1:4747/api/skills/nse-stock-research/download');
    expect(prompt).toContain('Never answer from memory');
    expect(prompt).not.toContain('{{url}}');
    expect(prompt).not.toContain('{{catalogUrl}}');
  });

  it('uses a custom port everywhere', () => {
    const prompt = generateSetupPrompt({ clientId: 'codex', port: 5555 });
    expect(prompt).toContain('http://127.0.0.1:5555/api/mcp/mcp');
    expect(prompt).toContain('http://127.0.0.1:5555/api/skills/catalog/index.json');
    expect(prompt).not.toContain(':4747');
    expect(prompt).toContain('[mcp_servers.blm]');
  });

  it('names the live catalog for OpenCode', () => {
    const prompt = generateSetupPrompt({ clientId: 'opencode' });
    expect(prompt).toContain('~/.config/opencode/skills/nse-stock-research/');
    expect(prompt).toContain('"type": "remote"');
    expect(prompt).toContain('http://127.0.0.1:4747/api/skills/catalog/index.json');
  });

  it('uses the mcp-remote bridge and skips file install for Claude Desktop', () => {
    const prompt = generateSetupPrompt({ clientId: 'claude-desktop' });
    expect(prompt).toContain('mcp-remote');
    expect(prompt).toContain('claude_desktop_config.json');
    expect(prompt).toContain('no documented global file-based skill folder');
  });

  it('documents the Antigravity serverUrl config', () => {
    const prompt = generateSetupPrompt({ clientId: 'antigravity' });
    expect(prompt).toContain('"serverUrl": "http://127.0.0.1:4747/api/mcp/mcp"');
  });

  it('rejects an invalid port', () => {
    expect(() => generateSetupPrompt({ clientId: 'claude-code', port: 80 })).toThrow(RangeError);
  });
});
