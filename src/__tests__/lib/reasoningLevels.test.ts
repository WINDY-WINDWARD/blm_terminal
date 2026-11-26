import { describe, expect, it } from 'vitest';
import {
  REASONING_LABELS,
  levelsForModel,
  reasoningNoteForModel,
  snapReasoningLevel,
} from '@/lib/reasoningLevels';
import type { ModelOption } from '@/types/aiWidgetTypes';

const models: ModelOption[] = [
  { id: 'blm:oauth:kimi/kimi-k2.6', label: 'kimi-k2.6', reasoning_levels: ['low', 'high'] },
  {
    id: 'blm:oauth:antigravity/gemini-3.8-flash',
    label: 'gemini-3.8-flash',
    reasoning_levels: ['high', 'low', 'medium'],
  },
  { id: 'blm:endpoint:custom/mystery', label: 'mystery' },
];

describe('levelsForModel', () => {
  it('returns the model levels in canonical order', () => {
    expect(levelsForModel(models, 'blm:oauth:antigravity/gemini-3.8-flash')).toEqual([
      'low',
      'medium',
      'high',
    ]);
  });

  it('returns an empty list when the model has no capability data', () => {
    expect(levelsForModel(models, 'blm:endpoint:custom/mystery')).toEqual([]);
  });
});

describe('snapReasoningLevel', () => {
  it('keeps a supported level', () => {
    expect(snapReasoningLevel('low', ['low', 'high'])).toBe('low');
  });

  it('falls back to high when medium is unsupported', () => {
    expect(snapReasoningLevel('medium', ['low', 'high'])).toBe('high');
  });

  it('keeps default when default is selected', () => {
    expect(snapReasoningLevel('default', ['low', 'high'])).toBe('default');
  });

  it('returns default when the model exposes no levels', () => {
    expect(snapReasoningLevel('medium', [])).toBe('default');
  });
});

describe('reasoningNoteForModel', () => {
  it('warns about GPT-6 with tools', () => {
    expect(reasoningNoteForModel('gpt-6.2-astra')).toContain('GPT-6');
  });

  it('returns no note for other models', () => {
    expect(reasoningNoteForModel('gemini-3.8-flash')).toBeNull();
  });
});

describe('REASONING_LABELS', () => {
  it('labels xhigh for people', () => {
    expect(REASONING_LABELS.xhigh).toBe('Extra high');
  });
});
