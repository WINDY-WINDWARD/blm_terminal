import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@/__tests__/utils/renderWithProviders';
import { ExternalAiSetupModal } from '@/components/modals/ExternalAiSetupModal';
import { mcpServerEnabledAtom, mcpServerPortAtom } from '@/store/terminalStore';

function renderModal(enabled = false) {
  return render(<ExternalAiSetupModal isOpen onClose={() => {}} />, {
    wrapperProps: {
      initialAtomValues: [
        [mcpServerEnabledAtom, enabled],
        [mcpServerPortAtom, 4747],
      ],
    },
  });
}

describe('ExternalAiSetupModal', () => {
  beforeEach(() => {
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
    });
  });

  it('generates the Claude Code prompt by default', () => {
    renderModal();
    const prompt = screen.getByTestId('external-ai-setup-prompt') as HTMLTextAreaElement;

    expect(prompt.value).toContain('Claude Code');
    expect(prompt.value).toContain('claude mcp add --transport http blm-terminal --scope user');
    expect(prompt.value).toContain('health_check');
    expect(prompt.value).toContain('~/.claude/skills/nse-stock-research/');
    expect(prompt.value).toContain('~/.agents/skills/nse-stock-research/');
    expect(prompt.value).toContain('skills/list');
    expect(prompt.value).toContain('http://127.0.0.1:4747/api/mcp/mcp');
  });

  it('switches the prompt when another client is picked', () => {
    renderModal();
    fireEvent.click(screen.getByRole('button', { name: /OpenCode/ }));

    const prompt = screen.getByTestId('external-ai-setup-prompt') as HTMLTextAreaElement;
    expect(prompt.value).toContain('~/.agents/skills/nse-stock-research/');
    expect(prompt.value).toContain('"type": "remote"');
    expect(prompt.value).toContain('"oauth": false');
    expect(prompt.value).toContain('http://127.0.0.1:4747/api/skills/catalog/index.json');
  });

  it('enables the fixed port when the server is disabled', () => {
    renderModal(false);
    expect(screen.getByText(/Local MCP Server is disabled/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Enable fixed port/ }));
    expect(screen.getByText(/Local MCP Server is enabled on fixed port 4747/)).toBeInTheDocument();
  });

  it('copies the generated prompt', async () => {
    renderModal(true);
    const prompt = screen.getByTestId('external-ai-setup-prompt') as HTMLTextAreaElement;

    fireEvent.click(screen.getByRole('button', { name: /Copy prompt/ }));

    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(prompt.value);
    expect(await screen.findByRole('button', { name: /Copied/ })).toBeInTheDocument();
  });
});
