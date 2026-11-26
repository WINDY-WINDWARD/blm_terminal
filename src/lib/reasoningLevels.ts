import type { ModelOption } from '@/types/aiWidgetTypes';

/** Canonical reasoning levels, lowest to highest. */
export const REASONING_LEVELS = [
  'none',
  'minimal',
  'low',
  'medium',
  'high',
  'xhigh',
  'max',
] as const;

export const DEFAULT_REASONING_LEVEL = 'medium';

export const REASONING_LABELS: Record<string, string> = {
  none: 'None',
  minimal: 'Minimal',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra high',
  max: 'Max',
};

/** Levels the selected model accepts. An empty list means Default only. */
export function levelsForModel(models: ModelOption[], modelId: string): string[] {
  const found = models.find((model) => model.id === modelId);
  const provided = new Set(found?.reasoning_levels ?? []);
  return (REASONING_LEVELS as readonly string[]).filter((level) => provided.has(level));
}

/**
 * Pick a level the model supports.
 *
 * Order: the requested level, then medium, then high, then the highest level.
 * `default` means the app omits the parameter.
 */
export function snapReasoningLevel(requested: string, levels: string[]): string {
  if (!requested || requested === 'default') return 'default';
  if (levels.length === 0) return 'default';
  if (levels.includes(requested)) return requested;
  if (levels.includes(DEFAULT_REASONING_LEVEL)) return DEFAULT_REASONING_LEVEL;
  if (levels.includes('high')) return 'high';
  const graded = levels.filter((level) => level !== 'none');
  return graded[graded.length - 1] ?? 'default';
}

/** GPT-6 rejects graded effort on Chat Completions when tools are present. */
export function reasoningNoteForModel(modelId: string): string | null {
  const name = modelId.toLowerCase();
  if (name.includes('gpt-6')) {
    return 'GPT-6 does not accept a reasoning level with tools on Chat Completions. The app omits it.';
  }
  return null;
}
