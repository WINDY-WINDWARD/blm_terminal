import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { DataMaintenanceBanner } from './DataMaintenanceBanner';

function renderBanner(payload: object) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: true, json: async () => payload })),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <DataMaintenanceBanner />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe('DataMaintenanceBanner', () => {
  it('shows the stage message and a progress bar while running', async () => {
    renderBanner({
      state: 'running',
      status: 'running',
      stage: 3,
      attempts: 0,
      message: 'Stage 3/9: updating pending indicators',
      progress_percent: 35,
    });

    expect(
      await screen.findByText('Stage 3/9: updating pending indicators'),
    ).toBeTruthy();
    expect(screen.getByText('Data upgrade')).toBeTruthy();
    expect(
      screen.queryByText('Runs again automatically after the next update.'),
    ).toBeNull();
  });

  it('shows the completion notice after a successful run', async () => {
    renderBanner({
      state: 'done',
      status: 'idle',
      stage: 9,
      attempts: 0,
      notice: 'Missed sessions were not replayed.',
      message: 'Data maintenance complete',
      progress_percent: 100,
    });

    expect(
      await screen.findByText('Missed sessions were not replayed.'),
    ).toBeTruthy();
    expect(screen.getByText('Data upgrade complete')).toBeTruthy();
  });

  it('shows the failure notice and the retry promise', async () => {
    renderBanner({
      state: 'failed',
      status: 'failed',
      stage: 4,
      attempts: 3,
      notice: 'Data maintenance failed after three starts.',
      message: 'boom',
      progress_percent: 0,
    });

    expect(
      await screen.findByText('Data maintenance failed after three starts.'),
    ).toBeTruthy();
    expect(
      screen.getByText('Runs again automatically after the next update.'),
    ).toBeTruthy();
  });

  it('has no trigger control, only a dismiss button', async () => {
    renderBanner({
      state: 'done',
      status: 'idle',
      stage: 9,
      attempts: 0,
      notice: 'Missed sessions were not replayed.',
      progress_percent: 100,
    });

    await screen.findByText('Missed sessions were not replayed.');
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(1);
    expect(buttons[0].getAttribute('aria-label')).toBe(
      'Hide data repair notice',
    );
  });

  it('keeps a dismissed notice hidden across renders', async () => {
    const payload = {
      state: 'done',
      status: 'idle',
      stage: 9,
      attempts: 0,
      notice: 'Missed sessions were not replayed.',
      progress_percent: 100,
    };
    const first = renderBanner(payload);
    await screen.findByText('Missed sessions were not replayed.');

    await userEvent.click(
      screen.getByRole('button', { name: 'Hide data repair notice' }),
    );

    await waitFor(() =>
      expect(screen.queryByText('Missed sessions were not replayed.')).toBeNull(),
    );
    expect(
      window.localStorage.getItem('blm.dataMaintenance.dismissed'),
    ).toBe('Missed sessions were not replayed.');

    first.unmount();
    renderBanner(payload);
    // Give the query one tick to resolve, then confirm the notice stays hidden.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByText('Missed sessions were not replayed.')).toBeNull();
  });
});
