'use client';

import React from 'react';
import { useAtom } from 'jotai';
import { useQuery, type UseQueryResult } from '@tanstack/react-query';
import type { RouteModelCatalogResponse, RouteModelCatalogEntry } from '@/types/aiRoutes';
import { RouteModelSelect } from '@/components/ai/RouteModelSelect';
import { cn } from '@/lib/utils';
import { REASONING_LABELS, REASONING_LEVELS } from '@/lib/reasoningLevels';
import { EXTERNAL_AI_CLIENTS, buildMcpUrl, type ExternalAiClientId } from '@/lib/externalAiClients';
import {
  externalAiClientIdAtom,
  mcpServerEnabledAtom,
  mcpServerPortAtom,
  showAiDisclaimerAtom,
  showExternalAiSetupAtom,
} from '@/store/terminalStore';
import { BentoCard } from './BentoCard';
import { CliproxyCoreCard } from './CliproxyCoreCard';
import type { BrowserProvision } from './types';

export interface IntelligenceTabProps {
  scrapingConsent: boolean | null;
  onUpdateConsent: (val: boolean) => void;
  consentSyncStatus: string | null;
  browserProvision: BrowserProvision | null;
  browserFetchBusy: boolean;
  onBrowserRetry: () => void;
  isAdmin: boolean;
  aiAuthStatus: { provider: string; is_configured: boolean } | null;
  activeRoute: { display_label?: string; id?: string } | undefined;
  activeRouteId?: string;
  isRoutesLoading: boolean;
  oauthAccountCount: number;
  customEndpointCount: number;
  directKeyCount: number;
  onOpenManageProviders: () => void;
  configError: string | null;
  onRetryConfig: () => void;
  aiHunterModel: string;
  onAiHunterModelChange: (value: string) => void;
  aiVerifierModel: string;
  onAiVerifierModelChange: (value: string) => void;
  aiWorkerReasoning: string;
  onAiWorkerReasoningChange: (value: string) => void;
  routeModels: RouteModelCatalogEntry[];
  routeModelsQuery: UseQueryResult<RouteModelCatalogResponse, Error>;
  configLoading: boolean;
}

export function IntelligenceTab({
  scrapingConsent,
  onUpdateConsent,
  consentSyncStatus,
  browserProvision,
  browserFetchBusy,
  onBrowserRetry,
  isAdmin,
  aiAuthStatus,
  activeRoute,
  activeRouteId,
  isRoutesLoading,
  oauthAccountCount,
  customEndpointCount,
  directKeyCount,
  onOpenManageProviders,
  configError,
  onRetryConfig,
  aiHunterModel,
  onAiHunterModelChange,
  aiVerifierModel,
  onAiVerifierModelChange,
  aiWorkerReasoning,
  onAiWorkerReasoningChange,
  routeModels,
  routeModelsQuery,
  configLoading,
}: IntelligenceTabProps) {
  const [mcpEnabled, setMcpEnabled] = useAtom(mcpServerEnabledAtom);
  const [mcpPort, setMcpPort] = useAtom(mcpServerPortAtom);
  const [, setShowExternalAiSetup] = useAtom(showExternalAiSetupAtom);
  const [externalAiClientId, setExternalAiClientId] = useAtom(externalAiClientIdAtom);
  const [showAiDisclaimer, setShowAiDisclaimer] = useAtom(showAiDisclaimerAtom);
  const [portInput, setPortInput] = React.useState<string>(String(mcpPort));
  const [portError, setPortError] = React.useState<string | null>(null);

  const selectedExternalClient =
    EXTERNAL_AI_CLIENTS.find((client) => client.id === externalAiClientId) ?? EXTERNAL_AI_CLIENTS[0];

  const skillCatalogQuery = useQuery({
    queryKey: ['skills-catalog'],
    queryFn: async () => {
      const response = await fetch('/api/skills-catalog');
      if (!response.ok) {
        throw new Error(`Skill catalog request failed (${response.status})`);
      }
      return (await response.json()) as {
        skills?: Array<{ name: string; version: string }>;
      };
    },
    staleTime: 5 * 60 * 1000,
    retry: 1,
  });
  const researchSkill = skillCatalogQuery.data?.skills?.find(
    (skill) => skill.name === 'nse-stock-research'
  );
  const effectivePort =
    Number.isInteger(mcpPort) && mcpPort >= 1024 && mcpPort <= 65535 ? mcpPort : 4747;
  const mcpEndpoint = buildMcpUrl(effectivePort);

  React.useEffect(() => {
    setPortInput(String(mcpPort));
    setPortError(null);
  }, [mcpPort]);

  // The hunter and verifier can run different models. Offer every level that
  // either model accepts, and keep a stored level visible when none accepts it.
  const workerLevels = React.useMemo<string[]>(() => {
    const found = new Set<string>();
    const matches = (modelId: string, label: string, value: string) =>
      Boolean(value) &&
      (value === modelId || value === label || value.endsWith(`/${modelId}`) || value.endsWith(`/${label}`));
    for (const route of routeModels) {
      for (const model of route.models) {
        const selected =
          matches(model.id, model.label, aiHunterModel) ||
          matches(model.id, model.label, aiVerifierModel);
        if (!selected) continue;
        for (const level of model.reasoning_levels ?? []) found.add(level);
      }
    }
    return REASONING_LEVELS.filter((level) => found.has(level));
  }, [routeModels, aiHunterModel, aiVerifierModel]);

  const workerLevelOptions = React.useMemo<string[]>(() => {
    if (!aiWorkerReasoning || aiWorkerReasoning === 'default') return workerLevels;
    return workerLevels.includes(aiWorkerReasoning)
      ? workerLevels
      : [aiWorkerReasoning, ...workerLevels];
  }, [aiWorkerReasoning, workerLevels]);

  const handleToggle = (nextEnabled: boolean) => {
    setMcpEnabled(nextEnabled);
    if (typeof window !== 'undefined' && window.electronAPI?.setStoredItem) {
      window.electronAPI.setStoredItem('terminal.mcpServerEnabled', nextEnabled).catch(() => {});
    }
  };

  const handleDisclaimerToggle = (nextEnabled: boolean) => {
    setShowAiDisclaimer(nextEnabled);
    if (typeof window !== 'undefined' && window.electronAPI?.setStoredItem) {
      window.electronAPI.setStoredItem('terminal.showAiDisclaimer', nextEnabled).catch(() => {});
    }
  };

  const handlePortChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const rawValue = e.target.value;
    setPortInput(rawValue);
    const trimmed = rawValue.trim();
    if (!trimmed || !/^\d+$/.test(trimmed)) {
      setPortError('Port must be an integer between 1024 and 65535');
      return;
    }
    const parsed = parseInt(trimmed, 10);
    if (parsed < 1024 || parsed > 65535) {
      setPortError('Port must be between 1024 and 65535');
      return;
    }
    setPortError(null);
    setMcpPort(parsed);
    if (typeof window !== 'undefined' && window.electronAPI?.setStoredItem) {
      window.electronAPI.setStoredItem('terminal.mcpServerPort', parsed).catch(() => {});
    }
  };

  return (
    <>
      {/* Data Extraction & Privacy */}
      <BentoCard
        icon="◐"
        title="Data Extraction & Privacy"
        blurb="Controls whether the terminal may run headless browser automation to harvest deep fundamentals and premium news tokens. Safe Mode disables all external scraping."
        badge={
          <span
            className={`text-[10px] px-1.5 py-0.5 font-mono ${
              scrapingConsent === true
                ? 'bg-emerald-950 text-emerald-400 border border-emerald-800'
                : scrapingConsent === null
                ? 'bg-amber-950 text-amber-400 border border-amber-800'
                : 'bg-zinc-800 text-zinc-400 border border-zinc-700'
            }`}
          >
            {scrapingConsent === true
              ? 'Advanced Extraction Active'
              : scrapingConsent === null
              ? 'Consent Required'
              : 'Safe Mode (Anonymous)'}
          </span>
        }
        className="col-span-1 md:col-span-2 lg:col-span-4"
      >
        <div className="flex flex-col gap-1.5">
          <p className="text-[10px] text-white/60 leading-relaxed">
            When Advanced Extraction is enabled, the terminal operates generic headless automation on your behalf to harvest deep company fundamentals and premium news tokens. In Safe Mode, external scraping is disabled.
          </p>
          <div className="flex items-center gap-2 mt-1">
            <button
              type="button"
              onClick={() => onUpdateConsent(false)}
              disabled={scrapingConsent !== true}
              className={`px-3 py-1 text-[11px] font-mono rounded border transition ${
                scrapingConsent !== true
                  ? 'bg-zinc-800/60 text-zinc-500 border-zinc-700/50 cursor-not-allowed opacity-60'
                  : 'bg-zinc-800 text-zinc-300 border-zinc-600 hover:bg-zinc-700 hover:text-white cursor-pointer'
              }`}
            >
              Disable (Safe Mode)
            </button>
            <button
              type="button"
              onClick={() => onUpdateConsent(true)}
              disabled={scrapingConsent === true}
              className={`px-3 py-1 text-[11px] font-mono rounded border transition ${
                scrapingConsent === true
                  ? 'bg-zinc-800/60 text-zinc-500 border-zinc-700/50 cursor-not-allowed opacity-60'
                  : 'bg-blue-600 text-white border-blue-500 hover:bg-blue-500 cursor-pointer font-semibold shadow-sm'
              }`}
            >
              Enable Advanced Extraction
            </button>
          </div>
          {consentSyncStatus && (
            <div className="text-[10px] text-terminal-amber animate-pulse mt-0.5">
              {consentSyncStatus}
            </div>
          )}
          {scrapingConsent === true && browserProvision && browserProvision.state !== 'ready' && (
            <div className="mt-1 rounded border border-zinc-700/60 bg-zinc-900/60 px-2.5 py-2 text-[10px] font-mono">
              <div className="flex items-center justify-between gap-2">
                <span
                  className={
                    browserProvision.state === 'failed'
                      ? 'text-red-400'
                      : browserProvision.state === 'downloading'
                      ? 'text-terminal-amber animate-pulse'
                      : 'text-zinc-400'
                  }
                >
                  {browserProvision.state === 'downloading'
                    ? `Downloading extraction browser${
                        browserProvision.total > 0
                          ? ` — ${Math.round((browserProvision.downloaded / browserProvision.total) * 100)}%`
                          : '…'
                      }`
                    : browserProvision.state === 'failed'
                    ? `Browser download failed${browserProvision.error ? `: ${browserProvision.error}` : ''}`
                    : 'Extraction browser not installed yet — starting download…'}
                </span>
                {(browserProvision.state === 'failed' || browserProvision.state === 'missing') && (
                  <button
                    type="button"
                    onClick={onBrowserRetry}
                    disabled={browserFetchBusy}
                    className="shrink-0 px-2 py-0.5 rounded border border-blue-500 bg-blue-600 text-white hover:bg-blue-500 disabled:opacity-60 cursor-pointer"
                  >
                    {browserFetchBusy ? 'Starting…' : 'Retry'}
                  </button>
                )}
              </div>
              {browserProvision.state === 'downloading' && browserProvision.total > 0 && (
                <div className="mt-1.5 h-1 rounded bg-zinc-800 overflow-hidden">
                  <div
                    className="h-full bg-terminal-amber transition-all"
                    style={{
                      width: `${Math.min(
                        100,
                        Math.round((browserProvision.downloaded / browserProvision.total) * 100),
                      )}%`,
                    }}
                  />
                </div>
              )}
            </div>
          )}
        </div>
      </BentoCard>

      {isAdmin && (
        <>
          {/* AI Provider */}
          <BentoCard
            icon="✦"
            title="AI Provider"
            blurb="Your active route and configured provider resources. Add and manage accounts, endpoints, and keys in the provider manager."
            badge={
              <span className="inline-flex items-center gap-1.5 font-mono text-[10px]">
                <span
                  className={`inline-block w-2 h-2 rounded-full ${
                    aiAuthStatus?.is_configured
                      ? 'bg-terminal-green'
                      : aiAuthStatus
                      ? 'bg-terminal-red'
                      : 'bg-zinc-500'
                  }`}
                />
                <span className={aiAuthStatus?.is_configured ? 'text-terminal-green' : 'text-zinc-400'}>
                  {aiAuthStatus ? (aiAuthStatus.is_configured ? 'CONNECTED' : 'NOT CONNECTED') : 'CHECKING'}
                </span>
              </span>
            }
            className="col-span-1 md:col-span-2 lg:col-span-2"
          >
            <div className="flex flex-col gap-3">
              <div className="flex flex-col gap-1">
                <span className="text-terminal-amber text-[10px] uppercase tracking-widest">Active Route</span>
                <span className="text-white text-xs font-mono">
                  {activeRoute?.display_label ?? (isRoutesLoading ? 'Loading routes…' : 'No active route')}
                </span>
                <span className="text-white/50 text-[10px] font-mono">
                  {activeRouteId ?? 'No route selected'}
                </span>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-[10px] font-mono">
                <span className="text-white/70">OAuth accounts: {oauthAccountCount}</span>
                <span className="text-white/70">Custom endpoints: {customEndpointCount}</span>
                <span className="text-white/70">Direct keys: {directKeyCount}</span>
              </div>
              <button
                type="button"
                onClick={onOpenManageProviders}
                className="self-start px-2.5 py-1 rounded bg-terminal-amber/10 hover:bg-terminal-amber/20 text-terminal-amber font-mono text-[10px] font-bold border border-terminal-amber/40 transition-colors cursor-pointer"
              >
                MANAGE PROVIDERS →
              </button>
            </div>
          </BentoCard>

          <CliproxyCoreCard isAdmin={isAdmin} />

          {/* Background Worker Models */}
          <BentoCard
            icon="◇"
            title="Background Worker Models"
            blurb="Models for the background AI-picks worker. The hunter scans the market; the verifier double-checks. Applies to future runs."
            className="col-span-1 md:col-span-2 lg:col-span-2"
          >
            <div className="flex flex-col gap-2">
              {configError && (
                <div
                  role="alert"
                  className="flex items-center justify-between text-xs text-red-400 bg-red-950/40 border border-red-800/50 px-2.5 py-1.5 rounded"
                >
                  <span>{configError}</span>
                  <button
                    type="button"
                    onClick={onRetryConfig}
                    className="text-terminal-amber underline hover:text-terminal-amber/80 cursor-pointer text-[11px] font-mono"
                  >
                    Retry
                  </button>
                </div>
              )}
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                <RouteModelSelect
                  label="Hunter Model"
                  value={aiHunterModel}
                  routes={routeModels}
                  helperText="Scans the market for opportunities — pick a smarter, more capable model."
                  isLoading={routeModelsQuery.isLoading || configLoading}
                  loadError={routeModelsQuery.isError || Boolean(configError)}
                  onRetry={() => {
                    if (routeModelsQuery.isError) void routeModelsQuery.refetch();
                    if (configError) onRetryConfig();
                  }}
                  onChange={onAiHunterModelChange}
                />
                <RouteModelSelect
                  label="Verifier Model"
                  value={aiVerifierModel}
                  routes={routeModels}
                  helperText="Double-checks the hunter's picks — a faster, less capable model is fine."
                  isLoading={routeModelsQuery.isLoading || configLoading}
                  loadError={routeModelsQuery.isError || Boolean(configError)}
                  onRetry={() => {
                    if (routeModelsQuery.isError) void routeModelsQuery.refetch();
                    if (configError) onRetryConfig();
                  }}
                  onChange={onAiVerifierModelChange}
                />
              </div>
              <div className="flex flex-col gap-1 max-w-xs text-xs">
                <label htmlFor="worker-reasoning-select" className="text-white/70 text-[10px]">
                  Reasoning Effort
                </label>
                <select
                  id="worker-reasoning-select"
                  value={aiWorkerReasoning}
                  disabled={configLoading}
                  aria-describedby="worker-reasoning-helper"
                  onChange={(event) => onAiWorkerReasoningChange(event.target.value)}
                  className="bg-terminal-bg border border-terminal-border px-2 py-1 text-white font-mono text-xs focus:outline-none focus:border-terminal-amber disabled:opacity-50"
                >
                  <option value="default">Default</option>
                  {workerLevelOptions
                    .filter((level) => level !== 'default')
                    .map((level) => (
                      <option key={level} value={level}>
                        {REASONING_LABELS[level] ?? level}
                        {workerLevels.includes(level) ? '' : ' (falls back)'}
                      </option>
                    ))}
                </select>
                <span id="worker-reasoning-helper" className="text-white/50 text-[10px]">
                  Thinking depth for the hunter and verifier. Unsupported levels fall back to medium, then high.
                </span>
              </div>
            </div>
          </BentoCard>
        </>
      )}

      {/* Local MCP Server */}
      <BentoCard
        icon="⛁"
        title="Local MCP Server"
        blurb="Controls the localhost MCP server port so external tools can connect to the terminal's financial tools."
        badge={
          <span
            className={cn(
              'text-[10px] px-1.5 py-0.5 font-mono border',
              mcpEnabled
                ? 'bg-emerald-950 text-emerald-400 border-emerald-800'
                : 'bg-zinc-800 text-zinc-400 border-zinc-700'
            )}
          >
            {mcpEnabled ? `PORT ${mcpPort}` : 'DISABLED (EPHEMERAL)'}
          </span>
        }
        className="col-span-1 md:col-span-2 lg:col-span-4"
      >
        <div className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <button
                type="button"
                role="switch"
                aria-checked={mcpEnabled}
                aria-label="Local MCP Server"
                onClick={() => handleToggle(!mcpEnabled)}
                className={cn(
                  'px-3 py-1 text-[11px] font-mono rounded border transition cursor-pointer',
                  mcpEnabled
                    ? 'bg-blue-600 text-white border-blue-500 hover:bg-blue-500 font-semibold shadow-sm'
                    : 'bg-zinc-800 text-zinc-300 border-zinc-600 hover:bg-zinc-700 hover:text-white'
                )}
              >
                {mcpEnabled ? 'Enabled' : 'Disabled'}
              </button>
              <span className="text-[11px] font-mono text-zinc-300">
                Opt-in fixed port for external MCP clients
              </span>
            </div>

            <div className="flex items-center gap-2">
              <label htmlFor="mcp-server-port" className="text-[10px] uppercase font-mono tracking-wider text-terminal-amber">
                Port
              </label>
              <input
                id="mcp-server-port"
                aria-label="MCP Server Port"
                type="number"
                min={1024}
                max={65535}
                value={portInput}
                onChange={handlePortChange}
                className={cn(
                  'w-24 bg-black border text-white text-xs font-mono px-2 py-1 outline-none transition',
                  portError
                    ? 'border-red-600 focus:border-red-500'
                    : 'border-terminal-gray focus:border-terminal-amber'
                )}
                placeholder="4747"
              />
            </div>
          </div>

          {portError && (
            <div role="alert" className="text-[10px] font-mono text-red-400">
              {portError}
            </div>
          )}

          <p className="text-[10px] text-white/60 leading-relaxed font-mono">
            Fixed IP:PORT required for external MCP clients (Claude Code, Codex, Antigravity). Requires app restart to take effect.
          </p>
        </div>
      </BentoCard>

      {/* External AI access */}
      <BentoCard
        icon="⇄"
        title="External AI access"
        blurb="Your own AI client connects to the local MCP endpoint and installs the NSE research skill globally."
        badge={
          <span className="text-[10px] px-1.5 py-0.5 font-mono border bg-zinc-800 text-zinc-300 border-zinc-700">
            {selectedExternalClient.label}
          </span>
        }
        className="col-span-1 md:col-span-2 lg:col-span-4"
      >
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-end gap-3">
            <div className="flex flex-col gap-1">
              <label
                htmlFor="external-ai-client"
                className="text-[10px] uppercase font-mono tracking-wider text-terminal-amber"
              >
                Client
              </label>
              <select
                id="external-ai-client"
                value={selectedExternalClient.id}
                onChange={(event) =>
                  setExternalAiClientId(event.target.value as ExternalAiClientId)
                }
                className="bg-black border border-terminal-gray text-white text-xs font-mono px-2 py-1.5 outline-none focus:border-terminal-amber"
              >
                {EXTERNAL_AI_CLIENTS.map((client) => (
                  <option key={client.id} value={client.id}>
                    {client.label}
                  </option>
                ))}
              </select>
            </div>

            <button
              type="button"
              onClick={() => setShowExternalAiSetup(true)}
              className="rounded px-3 py-1.5 text-[11px] font-medium bg-[#1a1d23] hover:bg-[#252830] text-zinc-200 border border-[#2d3139] transition"
            >
              Re-copy setup prompt
            </button>
          </div>

          <dl className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-[10px] font-mono">
            <div className="rounded border border-[#27272a] bg-black/40 px-3 py-2">
              <dt className="text-zinc-500 uppercase tracking-wider">MCP server</dt>
              <dd className={mcpEnabled ? 'text-emerald-400' : 'text-amber-400'}>
                {mcpEnabled ? `Enabled on port ${effectivePort}` : 'Disabled (ephemeral)'}
              </dd>
            </div>
            <div className="rounded border border-[#27272a] bg-black/40 px-3 py-2">
              <dt className="text-zinc-500 uppercase tracking-wider">Endpoint</dt>
              <dd className="text-zinc-300 truncate" title={mcpEndpoint}>
                {mcpEndpoint}
              </dd>
            </div>
            <div className="rounded border border-[#27272a] bg-black/40 px-3 py-2">
              <dt className="text-zinc-500 uppercase tracking-wider">Research skill</dt>
              <dd className="text-zinc-300">
                {skillCatalogQuery.isLoading
                  ? 'Checking…'
                  : researchSkill
                    ? `nse-stock-research v${researchSkill.version}`
                    : 'Unavailable'}
              </dd>
            </div>
          </dl>

          <p className="text-[10px] text-white/50 leading-relaxed font-mono">
            The setup prompt installs the skill into four global folders: ~/.agents/skills,
            ~/.claude/skills, ~/.copilot/skills, and ~/.gemini/config/skills. Re-running it
            updates the skill and keeps existing config.
          </p>
        </div>
      </BentoCard>

      {/* AI Disclaimer */}
      <BentoCard
        icon="⚠"
        title="AI Disclaimer"
        blurb="Show the AI risk disclaimer overlay in the AI widget and AI Picks, and the persistent AI Picks footer banner."
        badge={
          <span
            className={cn(
              'text-[10px] px-1.5 py-0.5 font-mono border',
              showAiDisclaimer
                ? 'bg-emerald-950 text-emerald-400 border-emerald-800'
                : 'bg-zinc-800 text-zinc-400 border-zinc-700'
            )}
          >
            {showAiDisclaimer ? 'SHOWN' : 'HIDDEN'}
          </span>
        }
        className="col-span-1 md:col-span-2 lg:col-span-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <button
              type="button"
              role="switch"
              aria-checked={showAiDisclaimer}
              aria-label="Show AI disclaimer"
              onClick={() => handleDisclaimerToggle(!showAiDisclaimer)}
              className={cn(
                'px-3 py-1 text-[11px] font-mono rounded border transition cursor-pointer',
                showAiDisclaimer
                  ? 'bg-blue-600 text-white border-blue-500 hover:bg-blue-500 font-semibold shadow-sm'
                  : 'bg-zinc-800 text-zinc-300 border-zinc-600 hover:bg-zinc-700 hover:text-white'
              )}
            >
              {showAiDisclaimer ? 'Enabled' : 'Disabled'}
            </button>
            <span className="text-[11px] font-mono text-zinc-300">
              Show AI disclaimers in AI widgets
            </span>
          </div>
        </div>
      </BentoCard>
    </>
  );
}
