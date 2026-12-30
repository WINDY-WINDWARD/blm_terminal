import { atom } from 'jotai';
import { atomFamily, atomWithStorage } from 'jotai/utils';
import type { FundsData } from '@/lib/openalgo';
import type { NewsArticle } from '@/lib/newsSocket';
import type { ActiveIndicator } from '@/lib/indicators/types';
import type { WidgetTourRequest } from '@/lib/widgetTours/types';
import type { ExternalAiClientId } from '@/lib/externalAiClients';
import { DEFAULT_MOVERS_COLUMN_ORDER } from '@/lib/moversColumns';

/** Live tick data shape — LTP-centric, populated by marketWs SymbolData */
export interface TickData {
  symbol: string;
  exchange: string;
  ltp: number;
  pChange?: number;
  yearHigh?: number;
  yearLow?: number;
  /** Epoch ms when this tick was received — enables tick-age staleness checks */
  updatedAt?: number;
}

// ─── Dual Storage (Syncs between window.localStorage and Electron appData) ───

declare global {
  interface Window {
    electronAPI?: {
      getAppVersion: () => Promise<string>;
      detectAiClients?: () => Promise<string[]>;
      checkForUpdates: () => Promise<unknown>;
      downloadUpdate: () => Promise<unknown>;
      installUpdate: () => Promise<unknown>;
      getUpdaterState?: () => Promise<unknown>;
      dismissPendingInstall?: () => Promise<unknown>;
      onUpdaterMessage: (callback: (msg: { status: string; data?: unknown }) => void) => (() => void) | void;
      getStoredItem?: (key: string) => Promise<unknown>;
      setStoredItem?: (key: string, value: unknown) => Promise<boolean>;
      removeStoredItem?: (key: string) => Promise<boolean>;
      getAllStoredItems?: () => Promise<Record<string, unknown>>;
      quitApp?: () => void;
      openExternal?: (url: string) => Promise<{ ok: boolean }>;
      openInApp?: (url: string) => Promise<{ ok: boolean }>;
    };
  }
}

const getLocalStorage = () =>
  typeof window !== 'undefined' ? window.localStorage : undefined;

const PERSIST_DEBOUNCE_MS = 200;

interface PendingPersistWrite {
  value: unknown;
  timer: ReturnType<typeof setTimeout>;
}

const pendingPersistWrites = new Map<string, PendingPersistWrite>();

function flushPersistWrite(key: string, newValue: unknown): void {
  const storage = getLocalStorage();
  const serialized = JSON.stringify(newValue);
  if (storage) {
    storage.setItem(key, serialized);
  }
  // Eagerly backup to Electron's disk-based store if in desktop environment.
  // Store the raw localStorage string so preload.js can restore it verbatim.
  if (typeof window !== 'undefined' && window.electronAPI?.setStoredItem) {
    window.electronAPI.setStoredItem(key, serialized).catch(() => {});
  }
}

export const persistentStorage = {
  getItem: <V>(key: string, initialValue: V): V => {
    const storage = getLocalStorage();
    if (!storage) return initialValue;
    const stored = storage.getItem(key);
    if (stored === null) return initialValue;
    try {
      return JSON.parse(stored) as V;
    } catch {
      return initialValue;
    }
  },
  setItem: <V>(key: string, newValue: V): void => {
    const pending = pendingPersistWrites.get(key);
    if (pending) {
      pending.value = newValue;
      return;
    }
    const timer = setTimeout(() => {
      const latest = pendingPersistWrites.get(key);
      pendingPersistWrites.delete(key);
      if (latest) flushPersistWrite(key, latest.value);
    }, PERSIST_DEBOUNCE_MS);
    pendingPersistWrites.set(key, { value: newValue, timer });
  },
  removeItem: (key: string): void => {
    const pending = pendingPersistWrites.get(key);
    if (pending) {
      clearTimeout(pending.timer);
      pendingPersistWrites.delete(key);
    }
    const storage = getLocalStorage();
    if (storage) {
      storage.removeItem(key);
    }
    if (typeof window !== 'undefined' && window.electronAPI?.removeStoredItem) {
      window.electronAPI.removeStoredItem(key).catch(() => {});
    }
  },
};

export const tabStorage = persistentStorage;

// ─── Legacy LocalStorage Keys ──────────────────────────────────────────────────

export const OLD_LOCAL_STORAGE_KEYS: string[] = [];

/** No-op cleanup maintained for backward compatibility. */
export function cleanupOldLocalStorage(): void {
  // Retained as a safe no-op so persistent layout keys are not deleted.
}

// ─── Auth State ───────────────────────────────────────────────────────────────

export interface AuthUser {
  id: number;
  username: string;
  is_admin: boolean;
}

export interface AuthState {
  user: AuthUser;
}

/** User info persisted in localStorage (token lives in HTTP-only cookie) */
export const authAtom = atomWithStorage<AuthState | null>('terminal.auth', null, persistentStorage);

export const isAuthenticatedAtom = atom((get) => get(authAtom) !== null);

/** Legal consent for generic browser automation / advanced scraping */
export const advancedScrapingConsentAtom = atomWithStorage<boolean | null>(
  'terminal.advancedScrapingConsent',
  null,
  persistentStorage,
);

// ─── First-Launch Onboarding ────────────────────────────────────────────────

/** True once the user has completed (or finished) the first-launch setup wizard */
export const onboardingCompletedAtom = atomWithStorage<boolean>(
  'terminal.onboarding.v1',
  false,
  persistentStorage,
);

/** Guided tutorial lifecycle: pending → active → done */
export type TutorialStatus = 'pending' | 'active' | 'done';

export const tutorialStatusAtom = atomWithStorage<TutorialStatus>(
  'terminal.tutorial.v1',
  'pending',
  persistentStorage,
);

export const widgetTourQueueAtom = atom<WidgetTourRequest[]>([]);
export const activeWidgetTourAtom = atom<WidgetTourRequest | null>(null);

// ─── Existing Atoms ───────────────────────────────────────────────────────────

export const activeCommandAtom = atom<string>('');

export type PanelCount = 2 | 4 | 6 | 8;

export interface PanelSplitSizes {
  rowSizes: number[];
  colSizes: number[][];
  mergedColSizes?: number[];
}

export const PANEL_LAYOUTS: Record<PanelCount, { rows: number; cols: number }> = {
  2: { rows: 1, cols: 2 },
  4: { rows: 2, cols: 2 },
  6: { rows: 2, cols: 3 },
  8: { rows: 2, cols: 4 },
};

export function createDefaultPanelSizes(panelCount: PanelCount): PanelSplitSizes {
  const layout = PANEL_LAYOUTS[panelCount];
  const rowSizes = Array.from({ length: layout.rows }, () => 100 / layout.rows);
  const colSizes = Array.from({ length: layout.rows }, () =>
    Array.from({ length: layout.cols }, () => 100 / layout.cols),
  );

  return { rowSizes, colSizes };
}

export const DEFAULT_ACTIVE_PANELS: Record<string, string> = {
  'panel-1': 'CHART',
  'panel-2': 'WATCH',
  'panel-3': 'TOP',
  'panel-4': 'POS',
  'panel-5': 'NEWS',
  'panel-6': 'ANALYSIS',
  'panel-7': 'DEALS',
  'panel-8': 'PORTFOLIO',
};

export const activePanelsAtom = atomWithStorage<Record<string, string>>(
  'terminal.activePanels',
  DEFAULT_ACTIVE_PANELS,
  persistentStorage,
);

export const panelCountAtom = atomWithStorage<PanelCount>('terminal.panelCount', 4, persistentStorage);

export const panelSizesAtom = atomWithStorage<PanelSplitSizes | null>('terminal.panelSizes', null, persistentStorage);

export const focusedPanelAtom = atomWithStorage<string>('terminal.focusedPanel', 'panel-1', persistentStorage);

// ─── Panel Selection & Merging ────────────────────────────────────────────────

/** Panels currently selected with Ctrl+Click (ephemeral — not persisted) */
export const selectedPanelsAtom = atom<string[]>([]);

export interface MergedGroup {
  panels: string[];
  primary: string;
}

/** Map from primary panel ID to its merge group (persisted across sessions) */
export const mergedGroupsAtom = atomWithStorage<Record<string, MergedGroup>>(
  'terminal.mergedGroups',
  {},
  persistentStorage,
);

/**
 * Returns the MergedGroup that contains `panelId`, or `undefined` if none.
 */
export function getMergedGroupForPanel(
  panelId: string,
  mergedGroups: Record<string, MergedGroup>,
): MergedGroup | undefined {
  for (const group of Object.values(mergedGroups)) {
    if (group.panels.includes(panelId)) {
      return group;
    }
  }
  return undefined;
}

/**
 * Validates whether a set of selected panel IDs can be merged.
 * Rules:
 *   - Must be at least 2 panels.
 *   - Must be an even number of panels.
 *   - Must form a solid rectangle (no L-shapes, no gaps).
 *   - No panel may already belong to an existing merge group.
 */
export function validateMergeSelection(
  panelIds: string[],
  panelCount: PanelCount,
  mergedGroups: Record<string, MergedGroup>,
): { valid: boolean; error?: string } {
  if (panelIds.length < 2) {
    return { valid: false, error: 'Select at least 2 panels' };
  }

  if (panelIds.length % 2 !== 0) {
    return { valid: false, error: 'Select an even number of panels' };
  }

  const validPanelIds = new Set(
    Array.from({ length: panelCount }, (_, index) => `panel-${index + 1}`),
  );

  for (const panelId of panelIds) {
    if (!validPanelIds.has(panelId)) {
      return { valid: false, error: 'Selected panels must be in the current layout' };
    }
  }

  for (const panelId of panelIds) {
    for (const group of Object.values(mergedGroups)) {
      if (group.panels.includes(panelId)) {
        return { valid: false, error: 'Selected panels must not already be merged' };
      }
    }
  }

  const layout = PANEL_LAYOUTS[panelCount];
  const positions = panelIds.map((id) => {
    const num = Number(id.split('-')[1]);
    const zeroBasedIndex = num - 1;
    const row = Math.floor(zeroBasedIndex / layout.cols);
    const col = zeroBasedIndex % layout.cols;
    return { id, row, col };
  });

  const rows = positions.map((p) => p.row);
  const cols = positions.map((p) => p.col);
  const minRow = Math.min(...rows);
  const maxRow = Math.max(...rows);
  const minCol = Math.min(...cols);
  const maxCol = Math.max(...cols);

  const expectedCount = (maxRow - minRow + 1) * (maxCol - minCol + 1);
  if (expectedCount !== panelIds.length) {
    return { valid: false, error: 'Selection must form a solid rectangle' };
  }

  const selectedSet = new Set(panelIds);
  for (let r = minRow; r <= maxRow; r++) {
    for (let c = minCol; c <= maxCol; c++) {
      const expectedNum = r * layout.cols + c + 1;
      const expectedId = `panel-${expectedNum}`;
      if (!selectedSet.has(expectedId)) {
        return { valid: false, error: 'Selection must form a solid rectangle' };
      }
    }
  }

  return { valid: true };
}

// ─── Global Active Symbol ─────────────────────────────────────────────────────

/** The currently active trading symbol — global across tabs via localStorage */
export const activeSymbolAtom = atomWithStorage<string>('terminal.activeSymbol', 'RELIANCE', persistentStorage);

/** The currently active exchange — global across tabs via localStorage */
export const activeExchangeAtom = atomWithStorage<string>('terminal.activeExchange', 'NSE', persistentStorage);

/**
 * Per-chart symbol overrides keyed by panelId. When a chart panel has an
 * entry it renders that symbol/exchange independently of the global atoms
 * (link toggle in the panel header / search inside the chart writes here).
 * Absent entry = linked, follows global.
 */
export interface ChartSymbolOverride {
  symbol: string;
  exchange: string;
}
type ChartOverrides = Record<string, ChartSymbolOverride>;
type ChartOverridesUpdate = ChartOverrides | ((prev: ChartOverrides) => ChartOverrides);
const chartSymbolOverridesBaseAtom = atomWithStorage<ChartOverrides>(
  'terminal.chartOverrides',
  {},
  persistentStorage,
);
/** Read-guarded view: corrupt localStorage (string/null/array from manual
 * edits or truncated writes) degrades to {} instead of throwing in every
 * chart/panel that indexes it. Cross-window policy is last-writer-wins
 * (whole-blob overwrite, no live sync) — documented limitation. */
export const chartSymbolOverridesAtom = atom(
  (get): ChartOverrides => {
    const v = get(chartSymbolOverridesBaseAtom);
    if (v !== null && typeof v === 'object' && !Array.isArray(v)) return v;
    return {};
  },
  (_get, set, update: ChartOverridesUpdate) => {
    // Sanitize the base too: a functional update over a corrupt blob would
    // otherwise spread garbage (`{... "x"}` → `{0:"x", ...}`) back to disk.
    const base = _get(chartSymbolOverridesBaseAtom);
    const clean: ChartOverrides =
      base !== null && typeof base === 'object' && !Array.isArray(base) ? base : {};
    set(
      chartSymbolOverridesBaseAtom,
      typeof update === 'function'
        ? (update as (prev: ChartOverrides) => ChartOverrides)(clean)
        : update,
    );
  },
);

export interface CompanySymbolOverride {
  symbol: string;
}
type CompanyOverrides = Record<string, CompanySymbolOverride>;
type CompanyOverridesUpdate = CompanyOverrides | ((prev: CompanyOverrides) => CompanyOverrides);
const companySymbolOverridesBaseAtom = atomWithStorage<CompanyOverrides>(
  'terminal.companyOverrides',
  {},
  persistentStorage,
);
export const companySymbolOverridesAtom = atom(
  (get): CompanyOverrides => {
    const v = get(companySymbolOverridesBaseAtom);
    if (v !== null && typeof v === 'object' && !Array.isArray(v)) return v;
    return {};
  },
  (_get, set, update: CompanyOverridesUpdate) => {
    const base = _get(companySymbolOverridesBaseAtom);
    const clean: CompanyOverrides =
      base !== null && typeof base === 'object' && !Array.isArray(base) ? base : {};
    set(
      companySymbolOverridesBaseAtom,
      typeof update === 'function'
        ? (update as (prev: CompanyOverrides) => CompanyOverrides)(clean)
        : update,
    );
  },
);

// ─── Other Atoms ─────────────────────────────────────────────────────────────

/** Live tick data keyed by "SYMBOL.EXCHANGE" — updated by marketWs */
export const tickDataAtom = atom<Record<string, TickData>>({});

/**
 * Per-symbol view of tickDataAtom so subscribers re-render only when their own tick changes.
 */
export const tickBySymbolAtomFamily = atomFamily((key: string) =>
  atom((get) => get(tickDataAtom)[key]),
);

/** WebSocket connection status */
export const wsConnectedAtom = atom<boolean>(false);

/** Whether OpenAlgo broker is configured and reachable */
export const openAlgoAvailableAtom = atom<boolean>(true);

/** Account funds data — updated periodically */
export const fundsAtom = atom<FundsData | null>(null);

// ─── Column Configuration ───────────────────────────────────────────────────

export const DEFAULT_WATCHLIST_COLUMNS = ['ltp', 'chg', 'msfv', 'momentum', '1w', '1m', '3m', '6m', '1y', 'results', 'alerts'];
export const DEFAULT_MOVERS_COLUMNS = ['vol'];

export const watchlistColumnsAtom = atomWithStorage<string[]>('terminal.watchlistColumns', DEFAULT_WATCHLIST_COLUMNS, persistentStorage);
export const moversColumnsAtom = atomWithStorage<string[]>('terminal.moversColumns', DEFAULT_MOVERS_COLUMNS, persistentStorage);
export const moversColumnOrderAtom = atomWithStorage<string[]>(
  'terminal.moversColumnOrder',
  [...DEFAULT_MOVERS_COLUMN_ORDER],
  persistentStorage,
);

/** Currently selected category for top-gainers/top-losers (e.g. "allSec", "NIFTY") */
export const moversCategoryAtom = atomWithStorage<string>('terminal.moversCategory', 'allSec', persistentStorage);

// ─── AI Chat ─────────────────────────────────────────────────────────────────

/** Last model picked in the AI widget. Reused for new chats and after a restart. */
export const aiChatModelAtom = atomWithStorage<string>('terminal.aiChatModel', '', persistentStorage);

/** Last reasoning level picked in the AI widget. `default` omits the parameter. */
export const aiChatReasoningAtom = atomWithStorage<string>('terminal.aiChatReasoning', 'medium', persistentStorage);

/** Show the AI disclaimer overlays and banner inside the AI widgets. */
export const showAiDisclaimerAtom = atomWithStorage<boolean>('terminal.showAiDisclaimer', true, persistentStorage, {
  getOnInit: true,
});

// ─── Local MCP Server ────────────────────────────────────────────────────────

/** Fixed port opt-in for external MCP clients (Claude Code, Codex, Antigravity) */
export const mcpServerEnabledAtom = atomWithStorage<boolean>('terminal.mcpServerEnabled', false, persistentStorage);
export const mcpServerPortAtom = atomWithStorage<number>('terminal.mcpServerPort', 4747, persistentStorage);

/** Open the bring-your-own-AI setup modal (external MCP clients). */
export const showExternalAiSetupAtom = atom<boolean>(false);

/** Last external AI client picked in the setup modal. */
export const externalAiClientIdAtom = atomWithStorage<ExternalAiClientId>(
  'terminal.externalAiClientId',
  'claude-code'
, persistentStorage);

// ─── Ticker Bar ──────────────────────────────────────────────────────────────

/** Ticker source preference. Values: 'default' | 'top' | 'watchlist:<id>' */
export const tickerSourceAtom = atomWithStorage<string>('terminal.tickerSource', 'default', persistentStorage);

// ─── Watchlists ─────────────────────────────────────────────────────────────

export interface Watchlist {
  id: number;
  name: string;
  created_at: string;
  item_count?: number;
}

export const watchlistsAtom = atom<Watchlist[]>([]);

export const activeWatchlistIdAtom = atomWithStorage<number>('terminal.activeWatchlistId', 1, persistentStorage);

export const showTradingViewImportModalAtom = atom<boolean>(false);

export type SettingsTabId = 'workspace' | 'connections' | 'intelligence' | 'automation' | 'system';
export const showSettingsModalAtom = atom<boolean>(false);
export const settingsModalTabAtom = atom<SettingsTabId>('workspace');

export type AiProvidersTabId = 'oauth' | 'custom' | 'direct';
export const showAiProvidersModalAtom = atom<boolean>(false);
export const aiProvidersModalTabAtom = atom<AiProvidersTabId>('oauth');

// ─── Notif / Scan Sub-Filters ─────────────────────────────────────────────────

/**
 * Sub-filter state for NotifWidget and ScanWidget.
 * Keys are tab ids (e.g. "technical", "streaks"), values are arrays of
 * selected trigger_type strings (e.g. ["rsi_oversold", "macd_bullish_cross"]).
 * An empty array means no sub-filter active for that tab (show all).
 */
export type SubFilterMap = Partial<Record<string, string[]>>;

/** NotifWidget — selected trigger_type bubbles per tab */
export const notifSubFiltersAtom = atomWithStorage<SubFilterMap>('notif.subFilters', {}, persistentStorage);

/** NotifWidget — minimum streak day count for the streaks tab (floor = 5) */
export const notifStreakMinDaysAtom = atomWithStorage<number>('notif.streakMinDays', 5, persistentStorage);

/** ScanWidget — selected trigger_type bubbles per tab */
export const scanSubFiltersAtom = atomWithStorage<SubFilterMap>('scan.subFilters', {}, persistentStorage);

/** ScanWidget — minimum streak day count for the streaks tab (floor = 5) */
export const scanStreakMinDaysAtom = atomWithStorage<number>('scan.streakMinDays', 5, persistentStorage);

// ─── Notif Symbol Filter ──────────────────────────────────────────────────────

/**
 * Symbol filter set by WatchWidget when an alert count badge is clicked.
 * NotifWidget reads this and filters its list to only show the chosen symbol.
 * null = no filter active.
 */
export const notifSymbolFilterAtom = atom<string | null>(null);

// ─── Global Notification Alert Modal ──────────────────────────────────────────

/** IDs the alert modal has already notified for (persisted, capped at 1000) — global across tabs */
export const seenNotifIdsAtom = atomWithStorage<number[]>('notif.seenIds', [], persistentStorage);

/** Whether the global notification alert modal is visible */
export const notifAlertVisibleAtom = atom<boolean>(false);

/** Number of new notifications shown in the alert modal */
export const notifAlertCountAtom = atom<number>(0);

/** Timestamp bump to trigger NOTIF panel highlight flash */
export const notifPanelHighlightAtom = atom<number>(0);

// ─── News ──────────────────────────────────────────────────────────────────────

export const newsWsConnectedAtom = atom<boolean>(false);

export const liveNewsArticlesAtom = atom<NewsArticle[]>([]);

export interface NewsFilters {
  excludedSources: string[];
  sentiment: string | null;
  threatLevel: string | null;
  searchQuery: string;
}

export const newsFiltersAtom = atomWithStorage<NewsFilters>('news.filters', {
  excludedSources: [],
  sentiment: null,
  threatLevel: null,
  searchQuery: '',
}, persistentStorage);

// ─── Saved Layouts ────────────────────────────────────────────────────────────

export interface SavedLayout {
  name: string;
  activePanels: Record<string, string>;
  panelCount: PanelCount;
  mergedGroups: Record<string, MergedGroup>;
  savedAt: number;
}

/** All saved layouts, keyed by lowercase name. Persisted in localStorage (cross-tab). */
export const savedLayoutsAtom = atomWithStorage<Record<string, SavedLayout>>(
  'terminal.savedLayouts',
  {},
  persistentStorage,
);

// ─── Layout Toast & Confirm ──────────────────────────────────────────────────

export const layoutToastAtom = atom<{ visible: boolean; message: string; type: 'success' | 'error'; source?: string }>({
  visible: false,
  message: '',
  type: 'success',
});

export const layoutConfirmAtom = atom<{
  visible: boolean;
  layoutName: string;
  pendingLayout: SavedLayout | null;
}>({
  visible: false,
  layoutName: '',
  pendingLayout: null,
});

export interface LayoutSyncStatus {
  status: 'synced' | 'pending' | 'error';
  pendingCount: number;
  lastError?: string;
}

export const layoutSyncStatusAtom = atom<LayoutSyncStatus>({
  status: 'synced',
  pendingCount: 0,
});

// ─── Chart Indicators ────────────────────────────────────────────────────────

/** Persisted chart indicator set — clamped via clampIndicators() on load. */
export const chartIndicatorsAtom = atomWithStorage<{ v: number; items: ActiveIndicator[] }>(
  'terminal.chartIndicators',
  { v: 1, items: [] },
  persistentStorage,
);

// ─── Script Lab v1 ─────────────────────────────────────────────────────────

/**
 * AI → chart handoff. Set by the AI Script mode when the user accepts a
 * script_card; consumed by the matching ChartWidget (enables the slot),
 * which clears it. Ephemeral — never persisted.
 */
export interface ScriptChartHandoff {
  scriptId: number;
  panelId: string;
  ts: number;
}
export const scriptChartHandoffAtom = atom<ScriptChartHandoff | null>(null);

/** Last script run error per panel (strike-outs, gating) — display only. */
export interface ScriptLastError {
  panelId: string;
  scriptId: number;
  message: string;
  ts: number;
}
export const scriptLastErrorAtom = atom<ScriptLastError | null>(null);

/**
 * Chart → AI refine request. Set by the chart Scripts menu ("refine with
 * AI"); consumed by AiWidget into the active session's input (same window).
 * Ephemeral — never persisted.
 */
export interface AiPrefill {
  text: string;
  ts: number;
}
export const aiPrefillAtom = atom<AiPrefill | null>(null);

/**
 * localStorage bridge for the grid → AI-popout refine path. The menu writes
 * this key then opens /widget/AI; the popout AiWidget consumes it on mount
 * and deletes it. Same key must not be used for same-window flow (the
 * storage event does not fire in the writing window).
 */
export const AI_REFINE_REQUEST_KEY = '__AI_REFINE_REQUEST';

// ─── AI Alert Summaries Cache ────────────────────────────────────────────────

export interface AlertSummarySourceItem {
  id?: number;
  trigger_type: string;
  message: string;
  triggered_at?: string;
  triggered_date?: string;
}

export type AlertDigestBias = 'bullish' | 'bearish' | 'mixed' | 'neutral';

export const ALERT_SUMMARY_CACHE_VERSION = 2;

export function isAlertDigestBias(value: unknown): value is AlertDigestBias {
  return value === 'bullish' || value === 'bearish' || value === 'mixed' || value === 'neutral';
}

export interface CachedAlertSummary {
  symbol: string;
  summary: string;
  bias: AlertDigestBias;
  trigger: string;
  invalidation: string;
  risk: string;
  cachedAt: number;
  localDate: string;
  alertCount: number;
  latestAlertFingerprint: string;
  cacheVersion: number;
  model?: string;
}

/**
 * Generates a stable fingerprint representing the alert set.
 * If new alerts are added (newer timestamps or new IDs), this fingerprint changes.
 */
export function getAlertsSnapshotFingerprint(alerts: AlertSummarySourceItem[]): string {
  if (!alerts || alerts.length === 0) return '';
  let maxId = 0;
  let latestTime = '';
  for (const a of alerts) {
    if (a.id && a.id > maxId) maxId = a.id;
    const t = a.triggered_at || a.triggered_date || '';
    if (t > latestTime) latestTime = t;
  }
  return `${alerts.length}_${maxId}_${latestTime}`;
}

export function getTodayLocalDateString(): string {
  const now = new Date();
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

/**
 * Checks if a cached alert summary is still valid.
 * Valid only if:
 * 1. It belongs to today (same calendar date).
 * 2. No new alert has arrived (alerts snapshot fingerprint matches).
 */
export function isAlertSummaryValid(
  cached: CachedAlertSummary | undefined | null,
  alerts: AlertSummarySourceItem[],
  currentDate: string = getTodayLocalDateString(),
): boolean {
  if (!cached || !cached.summary) return false;
  if (cached.cacheVersion !== ALERT_SUMMARY_CACHE_VERSION) return false;
  if (!isAlertDigestBias(cached.bias)) return false;
  if (!cached.trigger || !cached.invalidation || !cached.risk) return false;
  if (cached.localDate !== currentDate) return false;
  if (!alerts || alerts.length === 0) return false;
  const currentFingerprint = getAlertsSnapshotFingerprint(alerts);
  return cached.latestAlertFingerprint === currentFingerprint;
}

/** Cached AI alert summaries per symbol, persisted across sessions */
export const alertSummariesCacheAtom = atomWithStorage<Record<string, CachedAlertSummary>>(
  'terminal.alertSummaries',
  {},
  persistentStorage,
);
