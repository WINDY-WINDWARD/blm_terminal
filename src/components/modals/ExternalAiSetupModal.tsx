'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useAtom } from 'jotai';
import { useQuery } from '@tanstack/react-query';
import { Check, Copy, Server, ShieldAlert, Sparkles, X } from 'lucide-react';
import {
  DEFAULT_MCP_PORT,
  EXTERNAL_AI_CLIENTS,
  generateSetupPrompt,
  type ExternalAiClientId,
  type ExternalAiClientKind,
} from '@/lib/externalAiClients';
import {
  externalAiClientIdAtom,
  mcpServerEnabledAtom,
  mcpServerPortAtom,
  showAiProvidersModalAtom,
} from '@/store/terminalStore';
import { useModalFocusTrap } from '@/hooks/useModalFocusTrap';
import { cn } from '@/lib/utils';

interface ExternalAiSetupModalProps {
  isOpen: boolean;
  onClose: () => void;
}

const KIND_LABEL: Record<ExternalAiClientKind, string> = {
  cli: 'TERMINAL',
  desktop: 'DESKTOP',
  ide: 'IDE',
};

function validPort(port: number): boolean {
  return Number.isInteger(port) && port >= 1024 && port <= 65535;
}

function persistStoredItem(key: string, value: string | number | boolean): void {
  window.electronAPI?.setStoredItem?.(key, value)?.catch?.(() => {});
}

export function ExternalAiSetupModal({ isOpen, onClose }: ExternalAiSetupModalProps) {
  const modalRef = useRef<HTMLDivElement>(null);
  const [mcpEnabled, setMcpEnabled] = useAtom(mcpServerEnabledAtom);
  const [mcpPort, setMcpPort] = useAtom(mcpServerPortAtom);
  const [storedClientId, setStoredClientId] = useAtom(externalAiClientIdAtom);
  const [, setShowAiProvidersModal] = useAtom(showAiProvidersModalAtom);
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'error'>('idle');
  const copyTimer = useRef<number | null>(null);

  const detectionQuery = useQuery({
    queryKey: ['detected-ai-clients'],
    queryFn: async () => {
      const api = window.electronAPI;
      if (!api?.detectAiClients) return [] as string[];
      return api.detectAiClients();
    },
    enabled: isOpen,
    staleTime: Infinity,
  });
  const detectedClientIds = new Set(detectionQuery.data ?? []);

  const handleClose = useCallback(() => onClose(), [onClose]);
  useModalFocusTrap({
    id: 'external-ai-setup-modal',
    isOpen,
    onClose: handleClose,
    containerRef: modalRef,
  });

  useEffect(() => {
    return () => {
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    };
  }, []);

  if (!isOpen) return null;

  const selected =
    EXTERNAL_AI_CLIENTS.find((client) => client.id === storedClientId) ?? EXTERNAL_AI_CLIENTS[0];
  const port = validPort(mcpPort) ? mcpPort : DEFAULT_MCP_PORT;
  const prompt = generateSetupPrompt({ clientId: selected.id, port });

  const selectClient = (id: ExternalAiClientId) => {
    setStoredClientId(id);
  };

  const handleEnable = () => {
    setMcpEnabled(true);
    persistStoredItem('terminal.mcpServerEnabled', true);
    if (!validPort(mcpPort)) {
      setMcpPort(DEFAULT_MCP_PORT);
      persistStoredItem('terminal.mcpServerPort', DEFAULT_MCP_PORT);
    }
  };

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(prompt);
      setCopyState('copied');
    } catch {
      setCopyState('error');
    }
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    copyTimer.current = window.setTimeout(() => setCopyState('idle'), 2000);
  };

  return (
    <div
      ref={modalRef}
      tabIndex={-1}
      role="dialog"
      aria-modal="true"
      aria-labelledby="external-ai-setup-title"
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 backdrop-blur-sm animate-in fade-in duration-200 outline-none"
      onClick={(event) => {
        if (event.target === event.currentTarget) handleClose();
      }}
    >
      <div className="relative w-full max-w-4xl bg-[#09090b] border border-[#27272a] rounded-lg shadow-2xl flex flex-col max-h-[90vh] overflow-hidden">
        <div className="flex items-center justify-between px-5 py-3 border-b border-[#27272a] bg-[#121216] shrink-0">
          <div className="flex items-center gap-2.5">
            <div className="p-1.5 rounded bg-terminal-amber/10 border border-terminal-amber/30 text-terminal-amber">
              <Server className="w-4 h-4" />
            </div>
            <div>
              <h2
                id="external-ai-setup-title"
                className="text-sm font-bold tracking-wider text-white uppercase font-mono"
              >
                Connect Your Own AI
              </h2>
              <p className="text-[11px] text-zinc-400 font-sans">
                Use Claude Code, Codex, OpenCode, or another MCP client with the terminal&apos;s live
                NSE tools and research skill.
              </p>
            </div>
          </div>
          <button
            type="button"
            aria-label="Close external AI setup"
            onClick={handleClose}
            className="p-1 rounded text-zinc-500 hover:text-white hover:bg-zinc-800 transition"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4 flex flex-col gap-4">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="rounded border border-amber-700/50 bg-amber-950/20 p-3 flex flex-col gap-1.5">
              <div className="flex items-center gap-1.5 text-amber-300 font-mono text-[10px] uppercase tracking-wider">
                <ShieldAlert className="w-3.5 h-3.5" />
                A · Terminal AI routes
              </div>
              <p className="text-[11px] text-zinc-300 leading-relaxed">
                Use the built-in provider manager for AI inside the terminal. OAuth subscription
                routes use unofficial clients: the provider can detect the use and suspend or
                permanently ban the account. A ban can also block other services tied to it, and
                BLM Terminal cannot recover a banned account.
              </p>
              <button
                type="button"
                onClick={() => {
                  handleClose();
                  setShowAiProvidersModal(true);
                }}
                className="self-start mt-1 rounded px-3 py-1.5 text-[11px] font-medium bg-[#1a1d23] hover:bg-[#252830] text-zinc-200 border border-[#2d3139] transition"
              >
                Open AI Provider Manager
              </button>
            </div>

            <div className="rounded border border-emerald-800/60 bg-emerald-950/20 p-3 flex flex-col gap-1.5">
              <div className="flex items-center gap-1.5 text-emerald-300 font-mono text-[10px] uppercase tracking-wider">
                <Sparkles className="w-3.5 h-3.5" />
                B · Your own AI client
              </div>
              <p className="text-[11px] text-zinc-300 leading-relaxed">
                Your client connects directly to the local MCP endpoint. No OAuth, no shared
                account, and no provider ban risk. All 71 terminal tools stay available, and the
                NSE research skill installs globally for that client.
              </p>
              <p className="text-[10px] font-mono text-emerald-400/80 mt-1">
                Endpoint: http://127.0.0.1:{port}/api/mcp/mcp
              </p>
            </div>
          </div>

          <div
            className={cn(
              'flex flex-wrap items-center justify-between gap-2 rounded border px-3 py-2 text-[11px]',
              mcpEnabled
                ? 'bg-emerald-950/30 border-emerald-800/60 text-emerald-200'
                : 'bg-amber-950/30 border-amber-800/60 text-amber-200'
            )}
          >
            <span>
              {mcpEnabled
                ? `Local MCP Server is enabled on fixed port ${port}. Restart the app after port changes.`
                : `Local MCP Server is disabled. The endpoint will not stay on port ${port} until you enable it and restart.`}
            </span>
            {!mcpEnabled && (
              <button
                type="button"
                onClick={handleEnable}
                className="rounded px-3 py-1 text-[10px] font-mono font-semibold bg-emerald-700 hover:bg-emerald-600 text-white transition"
              >
                Enable fixed port
              </button>
            )}
          </div>

          <div>
            <div className="text-[10px] uppercase font-mono tracking-wider text-terminal-amber mb-2">
              Choose your client
            </div>
            {detectedClientIds.size > 0 && (
              <p className="text-[10px] text-terminal-muted mb-2">
                Detected on this machine:{' '}
                {EXTERNAL_AI_CLIENTS.filter((client) => detectedClientIds.has(client.id))
                  .map((client) => client.label)
                  .join(', ')}
              </p>
            )}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2">
              {EXTERNAL_AI_CLIENTS.map((client) => {
                const active = client.id === selected.id;
                return (
                  <button
                    key={client.id}
                    type="button"
                    aria-pressed={active}
                    onClick={() => selectClient(client.id)}
                    className={cn(
                      'rounded border px-3 py-2 text-left transition',
                      active
                        ? 'bg-[#18181b] border-terminal-amber text-white'
                        : 'bg-[#0c0c0f] border-[#27272a] text-zinc-400 hover:text-zinc-200 hover:border-zinc-700'
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs font-semibold text-white truncate">
                        {client.label}
                      </span>
                      <span className="flex items-center gap-1 shrink-0">
                        {detectedClientIds.has(client.id) && (
                          <span className="text-[9px] font-mono px-1 py-0.5 rounded bg-emerald-950 text-emerald-400 border border-emerald-800">
                            DETECTED
                          </span>
                        )}
                        <span className="text-[9px] font-mono px-1 py-0.5 rounded bg-zinc-800 text-zinc-400">
                          {KIND_LABEL[client.kind]}
                        </span>
                      </span>
                    </div>
                    <p className="text-[10px] mt-1 leading-snug text-zinc-500">{client.tagline}</p>
                  </button>
                );
              })}
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between gap-2 mb-2">
              <div>
                <div className="text-[10px] uppercase font-mono tracking-wider text-terminal-amber">
                  Setup prompt for {selected.label}
                </div>
                <p className="text-[10px] text-zinc-500">
                  Paste this into a new chat with {selected.label}. The agent configures the server,
                  verifies it, and installs the skill globally.
                </p>
              </div>
              <button
                type="button"
                onClick={handleCopy}
                className="rounded px-3 py-1.5 text-[11px] font-mono font-semibold bg-blue-600 hover:bg-blue-500 text-white transition flex items-center gap-1.5 shrink-0"
              >
                {copyState === 'copied' ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                {copyState === 'copied' ? 'Copied' : copyState === 'error' ? 'Copy failed' : 'Copy prompt'}
              </button>
            </div>
            <textarea
              readOnly
              aria-label={`Setup prompt for ${selected.label}`}
              data-testid="external-ai-setup-prompt"
              value={prompt}
              rows={14}
              className="w-full resize-y bg-black border border-[#27272a] rounded p-3 font-mono text-[10px] leading-relaxed text-zinc-300 outline-none focus:border-terminal-amber"
            />
          </div>

          <p className="text-[10px] font-mono text-zinc-500 leading-relaxed">
            Security: the endpoint binds to 127.0.0.1 only and has no authentication. Keep it on
            loopback. Do not expose or forward the port to a network.
          </p>
        </div>
      </div>
    </div>
  );
}
