'use client';

import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';

interface MaintenanceStatus {
  state: string;
  stage: number;
  attempts: number;
  notice?: string | null;
  message?: string | null;
  progress_percent: number;
  status: string;
}

const DISMISS_KEY = 'blm.dataMaintenance.dismissed';

/**
 * Read-only strip for the automatic post-update data repair.
 *
 * The backend starts the repair by itself after an upgrade and resumes it
 * on the next start.  This component only shows progress or the final
 * notice.  It has no trigger, button or modal.  A user can hide one notice,
 * and the repair keeps running.
 */
export function DataMaintenanceBanner() {
  const [dismissed, setDismissed] = useState<string | null>(null);

  useEffect(() => {
    setDismissed(window.localStorage.getItem(DISMISS_KEY));
  }, []);

  const { data } = useQuery<MaintenanceStatus | null>({
    queryKey: ['job-status', 'job.data_maintenance'],
    queryFn: async () => {
      const res = await fetch('/api/py/jobs/data-maintenance');
      if (!res.ok) return null;
      return res.json();
    },
    refetchInterval: (query) => {
      const current = query.state.data;
      const running =
        current?.state === 'running' || current?.status === 'running';
      return running ? 2000 : 60000;
    },
    staleTime: 1000,
  });

  const isRunning =
    data?.state === 'running' ||
    data?.status === 'running' ||
    data?.status === 'waiting';
  const isFailed = data?.state === 'failed' || data?.status === 'failed';
  const notice = isFailed
    ? data?.notice || data?.message
    : data?.notice || null;
  const text = isRunning
    ? data?.message || `Stage ${data?.stage ?? 1}/9`
    : notice;

  if (!data || !text) return null;
  if (dismissed === text) return null;

  const progress = Math.max(0, Math.min(100, data.progress_percent ?? 0));

  const hide = () => {
    window.localStorage.setItem(DISMISS_KEY, text);
    setDismissed(text);
  };

  return (
    <div
      className={`fixed bottom-9 right-2 z-50 max-w-sm rounded border bg-[#0a0a0a]/95 px-2.5 py-1.5 shadow-lg backdrop-blur-sm ${
        isFailed ? 'border-terminal-red/60' : 'border-terminal-amber/40'
      }`}
      role="status"
      aria-live="polite"
    >
      <div className="flex items-start gap-2">
        <span
          className={`mt-0.5 inline-block h-1.5 w-1.5 shrink-0 rounded-full ${
            isFailed
              ? 'bg-terminal-red'
              : isRunning
                ? 'animate-pulse bg-terminal-amber'
                : 'bg-terminal-amber'
          }`}
        />
        <div className="min-w-0 flex-1">
          <div className="text-[10px] font-bold uppercase tracking-wide text-terminal-amber">
            {isFailed ? 'Data repair notice' : isRunning ? 'Data upgrade' : 'Data upgrade complete'}
          </div>
          <div className="text-[10px] text-white/70" title={text}>
            {text}
          </div>
          {isFailed && (
            <div className="mt-0.5 text-[10px] text-white/40">
              Runs again automatically after the next update.
            </div>
          )}
          {isRunning && (
            <div className="mt-1 h-0.5 w-full overflow-hidden rounded bg-terminal-gray/40">
              <div
                className="h-full bg-terminal-amber transition-all duration-500"
                style={{ width: `${progress}%` }}
              />
            </div>
          )}
        </div>
        <button
          type="button"
          onClick={hide}
          className="shrink-0 text-[10px] leading-none text-white/40 hover:text-white"
          aria-label="Hide data repair notice"
        >
          x
        </button>
      </div>
    </div>
  );
}
