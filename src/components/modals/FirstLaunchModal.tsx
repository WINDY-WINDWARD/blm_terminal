'use client';

import React, { useEffect, useRef, useState } from 'react';
import { useAtom } from 'jotai';
import { useQueryClient } from '@tanstack/react-query';
import {
  advancedScrapingConsentAtom,
  authAtom,
  externalAiClientIdAtom,
  onboardingCompletedAtom,
  showAiProvidersModalAtom,
  showExternalAiSetupAtom,
  tutorialStatusAtom,
} from '@/store/terminalStore';
import { EXTERNAL_AI_CLIENTS } from '@/lib/externalAiClients';
import {
  acceptEula,
  checkAiStatus,
  checkBackendHealth,
  completeFirstBoot,
  getEulaStatus,
  getFirstBootStatus,
  getSetupStatus,
  loginWithPassword,
  postScrapingConsent,
  saveSystemConfig,
  setupFirstAdmin,
  type AiStatus,
  type HealthResult,
} from '@/lib/onboarding';
import { ENGINE_WARM_LIMIT, useWarmupMessage } from '@/components/EngineWarmup';
import { RouteModelSelect } from '@/components/ai/RouteModelSelect';
import { useRouteModels } from '@/hooks/useRouteModels';
import { REASONING_LABELS, REASONING_LEVELS } from '@/lib/reasoningLevels';

type StepId = 'eula' | 'welcome' | 'backend' | 'admin' | 'consent' | 'ai' | 'models' | 'done';

const STEPS: { id: StepId; label: string }[] = [
  { id: 'eula', label: 'EULA' },
  { id: 'welcome', label: 'Welcome' },
  { id: 'backend', label: 'Backend' },
  { id: 'admin', label: 'Admin' },
  { id: 'consent', label: 'Privacy' },
  { id: 'ai', label: 'AI' },
  { id: 'models', label: 'Models' },
  { id: 'done', label: 'Done' },
];

function errText(err: unknown, fallback: string): string {
  return err instanceof Error ? err.message || fallback : fallback;
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <label className="block text-xs text-terminal-muted mb-1">{label}</label>
      {children}
    </div>
  );
}

const inputCls =
  'w-full bg-terminal-bg border border-terminal-border p-2 text-terminal-amber text-sm focus:outline-none focus:border-terminal-amber focus:ring-1 focus:ring-terminal-amber transition-colors';

export function FirstLaunchModal({ initialStep }: { initialStep?: StepId } = {}) {
  const [completed, setCompleted] = useAtom(onboardingCompletedAtom);
  const [, setTutorialStatus] = useAtom(tutorialStatusAtom);
  const [auth, setAuth] = useAtom(authAtom);
  const [consent, setConsent] = useAtom(advancedScrapingConsentAtom);
  const [showAiProvidersModal, setShowAiProvidersModal] = useAtom(showAiProvidersModalAtom);
  const [, setShowExternalAiSetup] = useAtom(showExternalAiSetupAtom);
  const [externalAiClientId] = useAtom(externalAiClientIdAtom);
  const selectedExternalClient =
    EXTERNAL_AI_CLIENTS.find((client) => client.id === externalAiClientId) ?? EXTERNAL_AI_CLIENTS[0];
  const queryClient = useQueryClient();

  const [mounted, setMounted] = useState(false);
  const [stepIdx, setStepIdx] = useState(() => {
    if (initialStep) {
      const idx = STEPS.findIndex((s) => s.id === initialStep);
      return idx >= 0 ? idx : 0;
    }
    return 0;
  });

  // backend step
  const [health, setHealth] = useState<HealthResult | null>(null);
  const [healthChecking, setHealthChecking] = useState(false);
  const [healthAttempts, setHealthAttempts] = useState(0);

  // admin step
  const [needsSetup, setNeedsSetup] = useState<boolean | null>(null);
  const [setupError, setSetupError] = useState('');
  const [adminUser, setAdminUser] = useState('admin');
  const [adminPass, setAdminPass] = useState('');
  const [adminPass2, setAdminPass2] = useState('');
  const [adminBusy, setAdminBusy] = useState(false);

  // eula step — DB (system_config.app.eula_accepted) is the source of truth,
  // re-checked every launch; localStorage is never trusted for this.
  const [eulaStatus, setEulaStatus] = useState<{
    reachable: boolean;
    accepted: boolean;
    version: string | null;
  } | null>(null);
  const [eulaAgreed, setEulaAgreed] = useState(false);
  const [eulaBusy, setEulaBusy] = useState(false);
  const [eulaError, setEulaError] = useState('');

  // After ~30s of unresolved setup polls the packaged backend is usually
  // just still booting (30-90s cold start) — say so instead of looking
  // frozen. One-shot after mount; only rendered by the pending states.
  const [showStartingHint, setShowStartingHint] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setShowStartingHint(true), 30000);
    return () => clearTimeout(t);
  }, []);

  // consent step
  const [consentChoice, setConsentChoice] = useState<boolean | null>(null);
  const [consentBusy, setConsentBusy] = useState(false);
  const [consentError, setConsentError] = useState('');

  // ai step
  const [aiStatus, setAiStatus] = useState<AiStatus | null>(null);
  const [aiMsg, setAiMsg] = useState('');
  // Guards async continuations (debounced saves, OAuth polling) against
  // setting state after the modal unmounts.
  const isMountedRef = useRef(true);
  const previousAiProvidersModalOpenRef = useRef(showAiProvidersModal);
  // background worker (AI picks) model selection
  const [hunterModel, setHunterModel] = useState('');
  const [verifierModel, setVerifierModel] = useState('');
  const [workerReasoning, setWorkerReasoning] = useState('medium');

  useEffect(() => {
    setMounted(true);
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  const step = STEPS[stepIdx].id;
  const routeModelsQuery = useRouteModels({ enabled: step === 'models' });
  const routeModels = React.useMemo(
    () => routeModelsQuery.data?.routes ?? [],
    [routeModelsQuery.data],
  );

  // Offer every level that the chosen hunter or verifier model accepts.
  const workerLevels = React.useMemo<string[]>(() => {
    const found = new Set<string>();
    const matches = (modelId: string, label: string, value: string) =>
      Boolean(value) &&
      (value === modelId || value === label || value.endsWith(`/${modelId}`) || value.endsWith(`/${label}`));
    for (const route of routeModels) {
      for (const model of route.models) {
        if (!matches(model.id, model.label, hunterModel) && !matches(model.id, model.label, verifierModel)) continue;
        for (const level of model.reasoning_levels ?? []) found.add(level);
      }
    }
    return REASONING_LEVELS.filter((level) => found.has(level));
  }, [routeModels, hunterModel, verifierModel]);

  const workerLevelOptions = React.useMemo<string[]>(() => {
    if (!workerReasoning || workerReasoning === 'default') return workerLevels;
    return workerLevels.includes(workerReasoning) ? workerLevels : [workerReasoning, ...workerLevels];
  }, [workerReasoning, workerLevels]);

  // Still in the warm-up window (no result yet, or failing for less than
  // ENGINE_WARM_LIMIT probes) — show lively loading copy instead of an error.
  const warming =
    step === 'backend' &&
    (!health || (!health.ok && healthAttempts < ENGINE_WARM_LIMIT));
  const warmupMsg = useWarmupMessage(mounted && !completed && warming);

  const recordHealth = (st: HealthResult) => {
    setHealth(st);
    if (st.ok) {
      setHealthAttempts(0);
    } else {
      setHealthAttempts((n) => n + 1);
    }
  };

  // Lazily probe when entering gated steps
  useEffect(() => {
    if (!mounted || completed) return;
    if (step === 'backend' && health === null && !healthChecking) {
      setHealthChecking(true);
      checkBackendHealth()
        .then(recordHealth)
        .finally(() => setHealthChecking(false));
    }
    if (step === 'admin' && needsSetup === null && !auth) {
      getSetupStatus()
        .then((s) => setNeedsSetup(s.needsSetup))
        .catch((err: unknown) => setSetupError(errText(err, 'Could not reach the backend.')));
    }
    if (step === 'ai' && aiStatus === null) {
      checkAiStatus()
        .then(setAiStatus)
        .catch(() => setAiStatus(null));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, mounted, completed]);

  useEffect(() => {
    if (previousAiProvidersModalOpenRef.current && !showAiProvidersModal) {
      checkAiStatus()
        .then((status) => {
          if (!isMountedRef.current) return;
          setAiStatus(status);
          setAiMsg('');
        })
        .catch((err: unknown) => {
          if (isMountedRef.current) setAiMsg(errText(err, 'Could not refresh AI status'));
        });
    }
    previousAiProvidersModalOpenRef.current = showAiProvidersModal;
  }, [showAiProvidersModal]);

  // Backend flag resolution (single path): the check can fire while the
  // backend is still cold (refused/timeout), so poll until the first
  // REACHABLE answer instead of treating "unreachable" as "not completed".
  // - reachable + true  -> close the wizard (previous install completed it)
  // - reachable + false + local atom true -> self-heal: converge the missed
  //   config-table write from an earlier failed finish()
  // - reachable + false + local false -> genuine first boot, wizard proceeds
  // - unreachable -> keep polling (5s, ~5min cap); on exhaustion resolve
  //   false (show the wizard, never trap the user behind a spinner)
  // backendFlag mirrors the first authoritative answer (null = unread) and
  // drives the loading gate below the early return.
  // This effect intentionally lives above the early return so it also runs
  // while the wizard is closed (self-heal path).
  const [backendFlag, setBackendFlag] = useState<boolean | null>(null);
  const completedRef = useRef(false);
  useEffect(() => { completedRef.current = completed; });
  useEffect(() => {
    let cancelled = false;
    let attempts = 0;
    const MAX_ATTEMPTS = 60;
    const poll = async () => {
      if (cancelled || !isMountedRef.current) return;
      attempts += 1;
      let s;
      try {
        s = await getFirstBootStatus();
      } catch {
        s = { reachable: false, onboardingCompleted: false };
      }
      if (cancelled || !isMountedRef.current) return;
      if (!s.reachable) {
        if (attempts < MAX_ATTEMPTS) {
          setTimeout(() => { void poll(); }, 5000);
        } else {
          setBackendFlag(false);
        }
        return;
      }
      if (s.onboardingCompleted) {
        setBackendFlag(true);
        setCompleted(true);
        return;
      }
      setBackendFlag(false);
      if (completedRef.current) {
        try {
          await completeFirstBoot();
        } catch (err: unknown) {
          console.error('[onboarding] self-heal persist failed:', err);
        }
      }
    };
    void poll();
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mounted]);

  // EULA resolution (every launch): poll the DB-backed status like the
  // first-boot flag above. Only an explicit accepted:true passes — unknown
  // (cold backend/404) reads as NOT accepted so the agreement is re-flashed,
  // which is also what makes a hand-edited/reverted DB row re-prompt.
  // - reachable + true  -> accepted: skip straight past the EULA to 'welcome'
  // - reachable + false -> force the wizard open at the EULA step even when
  //   onboarding was already completed (tamper re-flash path)
  // - unreachable -> keep polling (5s, ~5min cap), then resolve
  //   {reachable:false}: never re-flashes a completed install (see the gate
  //   below); a healthy boot later re-flashes if the accept is still missing
  useEffect(() => {
    let cancelled = false;
    let attempts = 0;
    const MAX_ATTEMPTS = 60;
    const pollEula = async () => {
      if (cancelled || !isMountedRef.current) return;
      attempts += 1;
      let s;
      try {
        s = await getEulaStatus();
      } catch {
        s = { reachable: false, accepted: false, version: null, acceptedAt: null };
      }
      if (cancelled || !isMountedRef.current) return;
      if (!s.reachable) {
        if (attempts < MAX_ATTEMPTS) {
          setTimeout(() => { void pollEula(); }, 5000);
        } else {
          setEulaStatus({ reachable: false, accepted: false, version: null });
        }
        return;
      }
      setEulaStatus({ reachable: true, accepted: s.accepted, version: s.version });
      if (s.accepted) {
        setEulaAgreed(true);
        setStepIdx((i) => (i === 0 ? 1 : i)); // already agreed: start at 'welcome'
      } else {
        setStepIdx(0);
      }
    };
    void pollEula();
    return () => { cancelled = true; };
  }, [mounted]);

  // Auto-retry the engine probe while it keeps failing. The packaged
  // backend can take 30-90s to boot on first launch, and the one-shot
  // probe above never refires on its own (health stays non-null), which
  // used to leave users permanently stuck on the error state.
  // NOTE: this hook must stay above the early return below — a hook after
  // a conditional return crashes React (#310, more hooks than last render).
  useEffect(() => {
    if (!mounted || completed || step !== 'backend') return;
    if (!health || health.ok || healthChecking) return;
    const t = setTimeout(() => {
      setHealthChecking(true);
      setHealth(null);
      checkBackendHealth()
        .then(recordHealth)
        .finally(() => setHealthChecking(false));
    }, 5000);
    return () => clearTimeout(t);
  }, [mounted, completed, step, health, healthChecking]);

  // EULA overrides a completed onboarding ONLY on an authoritative answer:
  // reachable + accepted:false (pre-EULA install, declined accept, or a
  // tampered/removed DB row) re-opens the wizard at the EULA step.
  // "Unreachable" (cold backend, 404 from a stale build, exhausted retries)
  // must NEVER re-flash a completed install — that was the 2026-09-28 loop:
  // the modal reappeared mid-session and the unrecorded accept trapped the
  // user in the tour forever. An accept made while unreachable re-flashes
  // on the next healthy boot instead of trapping the user here.
    if (!mounted) return null;
  if (completed && !(eulaStatus?.reachable === true && eulaStatus?.accepted === false)) return null;

  // Loading gate: while the backend flag is unread, show a spinner instead
  // of the wizard. The wizard used to render immediately on mount while the
  // poll ran in the background, so every fresh install flashed the setup
  // flow before the backend could report "already completed".
  if (backendFlag === null) {
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm p-4">
        <div className="w-full max-w-lg rounded border border-[#2d3139] bg-[#121418] p-6 text-[#e1e4ea] shadow-2xl font-mono">
          <div className="text-center mb-4">
            <h2 className="text-xl text-terminal-amber font-bold tracking-wider">BLM TERMINAL</h2>
          </div>
          <div className="rounded bg-[#1a1d23] border border-[#2d3139] p-3 flex items-center gap-3">
            <span className="h-6 w-6 shrink-0 rounded-full border-2 border-[#2d3139] border-t-terminal-amber animate-spin" />
            <p className="text-xs text-terminal-amber animate-pulse leading-relaxed">
              Reading setup state…
            </p>
            {showStartingHint && (
              <p className="text-[11px] text-white/50 mt-2 leading-relaxed">
                Still waiting for the backend to start — first launch can take up to a minute…
              </p>
            )}
          </div>
        </div>
      </div>
    );
  }

  const runBackendCheck = () => {
    setHealthChecking(true);
    setHealth(null);
    checkBackendHealth()
      .then(recordHealth)
      .finally(() => setHealthChecking(false));
  };

  const applyAuth = (next: { user: { id: number; username: string; is_admin: boolean } }) => {
    setAuth(next);
    queryClient.invalidateQueries();
  };

  const handleCreateAdmin = async (e: React.FormEvent) => {
    e.preventDefault();
    setSetupError('');
    if (adminPass.length < 8) {
      setSetupError('Password must be at least 8 characters.');
      return;
    }
    if (adminPass !== adminPass2) {
      setSetupError('Passwords do not match.');
      return;
    }
    setAdminBusy(true);
    try {
      applyAuth(await setupFirstAdmin(adminUser.trim() || 'admin', adminPass));
    } catch (err: unknown) {
      const msg = errText(err, 'Setup failed');
      setSetupError(msg);
      if (msg.includes('already completed')) setNeedsSetup(false);
    } finally {
      setAdminBusy(false);
    }
  };

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setSetupError('');
    setAdminBusy(true);
    try {
      applyAuth(await loginWithPassword(adminUser, adminPass));
    } catch (err: unknown) {
      setSetupError(errText(err, 'Login failed'));
    } finally {
      setAdminBusy(false);
    }
  };

  const handleConsent = async (value: boolean) => {
    setConsentChoice(value);
    setConsentError('');
    setConsentBusy(true);
    try {
      await postScrapingConsent(value);
      setConsent(value);
      if (value) {
        // When user agrees, immediately advance to next step without asking to continue
        setStepIdx((i) => Math.min(i + 1, STEPS.length - 1));
      }
    } catch (err: unknown) {
      setConsentError(errText(err, 'Could not save consent'));
    } finally {
      setConsentBusy(false);
    }
  };

  const handleWorkerModelChange = async (slot: 'ai.hunter_model' | 'ai.verifier_model', value: string) => {
    if (slot === 'ai.hunter_model') setHunterModel(value);
    else setVerifierModel(value);
    try {
      await saveSystemConfig(slot, value);
      queryClient.invalidateQueries({ queryKey: ['ai', 'routes'] });
      queryClient.invalidateQueries({ queryKey: ['ai', 'status'] });
      queryClient.invalidateQueries({ queryKey: ['ai', 'catalog'] });
      queryClient.invalidateQueries({ queryKey: ['ai-chat-models'] });
      queryClient.invalidateQueries({ queryKey: ['system-config'] });
    } catch (err: unknown) {
      if (isMountedRef.current) setAiMsg(errText(err, 'Could not save worker model'));
    }
  };

  const handleWorkerReasoningChange = async (value: string) => {
    setWorkerReasoning(value);
    try {
      await saveSystemConfig('ai.worker_reasoning_level', value);
      queryClient.invalidateQueries({ queryKey: ['ai', 'routes'] });
      queryClient.invalidateQueries({ queryKey: ['ai', 'status'] });
      queryClient.invalidateQueries({ queryKey: ['ai', 'catalog'] });
      queryClient.invalidateQueries({ queryKey: ['ai-chat-models'] });
      queryClient.invalidateQueries({ queryKey: ['system-config'] });
    } catch (err: unknown) {
      if (isMountedRef.current) setAiMsg(errText(err, 'Could not save worker reasoning level'));
    }
  };

  const finish = async () => {
    setTutorialStatus('active');
    setCompleted(true);
    // Persist to the backend config table (survives origin changes); the
    // local atom write above keeps the UI instant. Retry once, then loud:
    // a silent failure here diverges local vs backend state (the mount
    // poller self-heals it next boot, but we should still see it).
    try {
      await completeFirstBoot();
    } catch (err: unknown) {
      console.error('[onboarding] completeFirstBoot failed, retrying once:', err);
      try {
        await completeFirstBoot();
      } catch (err2: unknown) {
        console.error('[onboarding] completeFirstBoot retry failed; self-heal on next boot:', err2);
      }
    }
  };

  const canContinue =
    (step === 'eula' && eulaStatus !== null && eulaAgreed && !eulaBusy) ||
    step === 'welcome' ||
    (step === 'backend' && health?.ok === true) ||
    (step === 'admin' && auth !== null) ||
    (step === 'consent' && consent !== null && !consentBusy) ||
    step === 'ai' ||
    step === 'models' ||
    step === 'done';

  const handleEulaContinue = async () => {
    if (step !== 'eula') return;
    if (!eulaStatus || !eulaAgreed) return;
    if (eulaStatus.accepted || !eulaStatus.version) {
      next();
      return;
    }
    setEulaBusy(true);
    setEulaError('');
    try {
      await acceptEula(eulaStatus.version);
      setEulaStatus((s) => (s ? { ...s, accepted: true } : s));
      next();
    } catch (err: unknown) {
      setEulaError(errText(err, 'Could not record your agreement — please retry.'));
    } finally {
      setEulaBusy(false);
    }
  };

  // Decline closes the whole app; nothing is written, so the next launch
  // prompts again. Web dev fallback: close the tab.
  const handleEulaDecline = () => {
    if (window.electronAPI?.quitApp) window.electronAPI.quitApp();
    else window.close();
  };

  const next = () => setStepIdx((i) => Math.min(i + 1, STEPS.length - 1));
  const back = () => setStepIdx((i) => Math.max(i - 1, 0));

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm p-4">
      <div className="w-full max-w-lg rounded border border-[#2d3139] bg-[#121418] p-6 text-[#e1e4ea] shadow-2xl font-mono max-h-[90vh] overflow-y-auto">
        <div className="text-center mb-4">
          <h2 className="text-xl text-terminal-amber font-bold tracking-wider">BLM TERMINAL</h2>
          <p className="text-xs text-terminal-muted mt-1">FIRST-TIME SETUP · STEP {stepIdx + 1} OF {STEPS.length}</p>
        </div>

        <div className="flex items-center gap-1.5 mb-6" data-tour="setup-progress">
          {STEPS.map((s, i) => (
            <div
              key={s.id}
              title={s.label}
              className={`h-1.5 flex-1 rounded ${i <= stepIdx ? 'bg-terminal-amber' : 'bg-terminal-border'}`}
            />
          ))}
        </div>

        {step === 'eula' && (
          <div className="space-y-3 text-sm">
            <p className="text-base text-white font-semibold">End-User License Agreement</p>
            {eulaStatus === null ? (
              <p className="text-xs text-terminal-muted animate-pulse">Checking agreement status…</p>
            ) : (
              <>
                <div className="rounded bg-[#1a1d23] border border-[#2d3139] p-3 max-h-[45vh] overflow-y-auto select-text text-[11px] leading-relaxed text-[#d1d5db] space-y-3">
                  <p>
                    This End-User License Agreement (&quot;Agreement&quot;) is a legal agreement
                    between you and the creator of BLM Terminal (&quot;Creator&quot;) for the use of
                    BLM Terminal software (the &quot;Software&quot;). By clicking &quot;I Agree&quot;,
                    you confirm that you have read, understood, and accept all terms below. If you
                    decline, the Software will close and you may not use it.
                  </p>
                  <p>
                    <strong className="text-white">1. No investment advice.</strong> The Software
                    provides market data, analytics, screeners, and AI-generated commentary for
                    informational and educational purposes only. Nothing in the Software is an
                    investment recommendation, an offer, or a solicitation. The Creator is not a
                    SEBI-registered investment adviser, research analyst, or broker and does not
                    provide advisory services of any kind.
                  </p>
                  <p>
                    <strong className="text-white">2. You are solely responsible.</strong> You alone
                    are responsible for every decision and action you take using the Software,
                    including all trades, investments, and resulting profits or losses. You must
                    independently verify all information before acting on it. The Creator does not
                    guarantee any outcome.
                  </p>
                  <p>
                    <strong className="text-white">3. Provided &quot;AS-IS&quot;.</strong> The
                    Software is provided &quot;AS IS&quot; without warranties of any kind, whether
                    express, implied, or statutory, including warranties of accuracy, timeliness,
                    merchantability, fitness for a particular purpose, and non-infringement. Market
                    data may be delayed, incomplete, or incorrect.
                  </p>
                  <p>
                    <strong className="text-white">4. No liability.</strong> To the maximum extent
                    permitted by law, the Creator and contributors shall not be liable for any
                    direct, indirect, incidental, special, consequential, or punitive damages,
                    including lost profits, lost capital, trading losses, business interruption,
                    or data loss, arising out of or related to your use of (or inability to use)
                    the Software, even if advised of the possibility of such damages.
                  </p>
                  <p>
                    <strong className="text-white">5. Third-party data.</strong> Market data and
                    other content are supplied by third parties (including exchanges such as NSE)
                    and are subject to those third parties&apos; terms, licenses, and acceptable-use
                    policies. Your use of that data is your responsibility.
                  </p>
                  <p>
                    <strong className="text-white">6. Your accounts and credentials.</strong> You
                    are solely responsible for API keys, credentials, session cookies, and license
                    keys you provide to the Software, and for keeping them confidential. You are
                    also solely responsible for ensuring your data extraction and use comply with
                    all applicable laws and the terms of each data source.
                  </p>
                  <p>
                    <strong className="text-white">7. Alpha software.</strong> The Software is
                    alpha-stage and may contain bugs, change without notice, or experience data
                    loss. You use it at your own risk.
                  </p>
                  <p>
                    <strong className="text-white">8. Indemnity.</strong> You agree to indemnify,
                    defend, and hold harmless the Creator and contributors from and against any
                    claims, damages, losses, liabilities, costs, and expenses (including reasonable
                    legal fees) arising from your use of the Software or breach of this Agreement.
                  </p>
                  <p>
                    <strong className="text-white">9. Waiver.</strong> To the extent permitted by
                    law, you waive any claim, recourse, or right of action against the Creator and
                    contributors relating to your use of the Software.
                  </p>
                  <p className="text-terminal-muted">Version eula-v1</p>
                </div>

                {eulaError && (
                  <div className="p-2 text-xs border bg-red-900/50 border-red-500 text-red-200">
                    {eulaError}
                  </div>
                )}

                <label className="flex items-start gap-2 text-xs text-[#d1d5db] cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={eulaAgreed}
                    onChange={(e) => setEulaAgreed(e.target.checked)}
                    className="mt-0.5 accent-[#f59e0b]"
                  />
                  <span>
                    I have read and agree to the End-User License Agreement (Version eula-v1).
                  </span>
                </label>

                <button
                  type="button"
                  onClick={handleEulaDecline}
                  className="rounded px-4 py-2 text-xs font-medium text-red-300 hover:text-red-100 bg-[#1a1d23] hover:bg-[#252830] transition border border-[#2d3139]"
                >
                  Decline &amp; Exit
                </button>
              </>
            )}
          </div>
        )}

        {step === 'welcome' && (
          <div className="space-y-3 text-sm">
            <p className="text-base text-white font-semibold">Welcome to BLM Terminal.</p>
            <p className="text-xs text-terminal-muted leading-relaxed">
              Welcome to the future of financial intelligence. In a few quick steps,
              we&apos;ll activate your real-time analytics engine.
            </p>
            <div className="rounded bg-[#1a1d23] border border-[#2d3139] p-3">
              <p className="text-xs text-white font-semibold">
                New here? Watch the setup walkthrough.
              </p>
              <p className="text-xs text-terminal-muted leading-relaxed mt-1">
                A short video covering install, license activation, and your first
                chart — recommended before you continue.
              </p>
              <a
                href="https://youtu.be/wmbhDGowNbM"
                target="_blank"
                rel="noopener noreferrer"
                className="inline-block mt-2 text-xs font-medium text-terminal-amber hover:text-amber-300 underline"
              >
                Watch the setup video on YouTube
              </a>
            </div>
          </div>
        )}

        {step === 'backend' && (
          <div className="space-y-3 text-sm">
            <p className="text-base text-white font-semibold">Checking engine status</p>
            <p className="text-xs text-terminal-muted leading-relaxed">
              Connecting to the local analytics and data processing engine.
            </p>
            {health?.ok ? (
              <div className="p-2 text-xs border bg-green-900/40 border-green-600 text-green-200">
                Engine active
              </div>
            ) : warming ? (
              <div className="rounded bg-[#1a1d23] border border-[#2d3139] p-3 flex items-center gap-3">
                <span className="h-6 w-6 shrink-0 rounded-full border-2 border-[#2d3139] border-t-terminal-amber animate-spin" />
                <div>
                  <p key={warmupMsg} className="text-xs text-terminal-amber animate-pulse leading-relaxed">
                    {warmupMsg}
                  </p>
                  <p className="text-[11px] text-terminal-muted mt-1 leading-relaxed">
                    First boot can take up to ~90 seconds. Retrying automatically…
                  </p>
                </div>
              </div>
            ) : (
              <>
                {health && (
                  <div className="p-2 text-xs border bg-red-900/50 border-red-500 text-red-200">
                    {health.message}
                  </div>
                )}
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={runBackendCheck}
                    disabled={healthChecking}
                    className="rounded px-4 py-2 text-xs font-medium text-[#9ca3af] hover:text-white bg-[#1a1d23] hover:bg-[#252830] transition border border-[#2d3139] disabled:opacity-50"
                  >
                    {healthChecking ? 'Checking…' : 'Retry check'}
                  </button>
                  <span className="text-[11px] text-terminal-muted">Retrying automatically every 5s…</span>
                </div>
              </>
            )}
          </div>
        )}

        {step === 'admin' && (
          <div className="space-y-3 text-sm">
            <p className="text-base text-white font-semibold">
              {needsSetup === false ? 'Log in' : 'Create your administrator account'}
            </p>
            {needsSetup === null && !setupError && (
              <p className="text-xs text-terminal-amber animate-pulse">CHECKING…</p>
            )}
            {setupError && (
              <div className="p-2 bg-red-900/50 border border-red-500 text-red-200 text-xs">{setupError}</div>
            )}
            {auth ? (
              <div className="p-2 bg-green-900/40 border border-green-600 text-green-200 text-xs">
                Signed in as {auth.user.username} (admin). You can continue.
              </div>
            ) : (
              needsSetup !== null && (
                <form onSubmit={needsSetup ? handleCreateAdmin : handleLogin} className="space-y-3">
                  {needsSetup && (
                    <p className="text-xs text-terminal-muted leading-relaxed">
                      First boot: no accounts exist yet. Create the admin account that will own
                      OpenAlgo, AI, and scan settings.
                    </p>
                  )}
                  <Field label="USERNAME">
                    <input
                      type="text"
                      value={adminUser}
                      onChange={(e) => setAdminUser(e.target.value)}
                      className={inputCls}
                      required
                      minLength={3}
                      maxLength={64}
                      autoFocus
                    />
                  </Field>
                  <Field label="PASSWORD (MIN 8 CHARACTERS)">
                    <input
                      type="password"
                      value={adminPass}
                      onChange={(e) => setAdminPass(e.target.value)}
                      className={inputCls}
                      required
                      minLength={needsSetup ? 8 : 1}
                    />
                  </Field>
                  {needsSetup && (
                    <Field label="CONFIRM PASSWORD">
                      <input
                        type="password"
                        value={adminPass2}
                        onChange={(e) => setAdminPass2(e.target.value)}
                        className={inputCls}
                        required
                        minLength={8}
                      />
                    </Field>
                  )}
                  <button
                    type="submit"
                    disabled={adminBusy}
                    className="w-full bg-terminal-amber text-terminal-bg font-bold py-2 px-4 hover:bg-yellow-500 disabled:opacity-50 transition-colors text-sm"
                  >
                    {adminBusy ? 'WORKING…' : needsSetup ? 'CREATE ADMIN & CONTINUE' : 'LOGIN'}
                  </button>
                </form>
              )
            )}
          </div>
        )}

        {step === 'consent' && (
          <div className="space-y-3 text-sm">
            <p className="text-base text-white font-semibold">Data extraction & privacy</p>
            <div className="rounded bg-[#1a1d23] p-3 text-xs leading-relaxed text-[#d1d5db] border border-[#2d3139] select-text">
              This software contains generic web automation capabilities. By enabling Advanced
              Extraction, you authorize the software to navigate target websites on your behalf.
              You warrant that you have the legal right to access this data and assume all legal
              liability for its extraction.
            </div>
            {consentError && (
              <div className="p-2 bg-red-900/50 border border-red-500 text-red-200 text-xs">{consentError}</div>
            )}
            {consent !== null && !consentError && (
              <div className="p-2 bg-green-900/40 border border-green-600 text-green-200 text-xs">
                Choice saved: {consent ? 'Advanced Extraction enabled.' : 'Safe Mode (extraction disabled).'}
              </div>
            )}
            <div className="flex gap-2.5 pt-1">
              <button
                type="button"
                onClick={() => void handleConsent(false)}
                disabled={consentBusy}
                className="px-3.5 py-2.5 text-xs font-medium border border-terminal-border text-terminal-muted hover:text-white bg-[#1a1d23] hover:bg-[#252830] transition rounded disabled:opacity-50"
              >
                Decline (Safe Mode)
              </button>
              <button
                type="button"
                onClick={() => void handleConsent(true)}
                disabled={consentBusy}
                className="flex-1 px-4 py-2.5 text-xs font-bold bg-terminal-amber text-terminal-bg hover:bg-yellow-400 border border-terminal-amber rounded shadow-[0_0_15px_rgba(245,158,11,0.35)] hover:shadow-[0_0_20px_rgba(245,158,11,0.5)] transition-all disabled:opacity-50 flex items-center justify-center gap-1.5 uppercase tracking-wider"
              >
                {consentBusy ? 'Enabling…' : '★ I Agree, Enable'}
              </button>
            </div>
          </div>
        )}

        {step === 'ai' && (
          <div className="space-y-3 text-sm">
            <p className="text-base text-white font-semibold">Choose how the terminal uses AI</p>
            <p className="text-xs text-terminal-muted leading-relaxed">
              Pick one now. You can change it later in Settings &gt; Intelligence.
            </p>

            <div className="grid gap-3 md:grid-cols-2">
              <div className="rounded border border-amber-700/50 bg-amber-950/20 p-3 flex flex-col gap-2">
                <p className="text-[10px] uppercase tracking-wider font-mono text-amber-300">
                  A &middot; Built-in AI (CLIProxy)
                </p>
                <p className="text-xs text-[#d1d5db] leading-relaxed">
                  Run AI inside the terminal through the provider manager. Choose this only with a
                  permissive provider or an API-key provider.
                </p>
                <p className="text-[11px] text-amber-200/90 leading-relaxed">
                  OAuth subscription routes use unofficial clients. The provider can detect the use
                  and suspend or permanently ban the account. A ban can also block other services
                  tied to it, and BLM Terminal cannot recover a banned account.
                </p>
                <p className="text-[11px] text-terminal-muted leading-relaxed">
                  Using a Claude, Codex, or Antigravity subscription? Card B avoids the proxy ban
                  risk.
                </p>
                <div
                  className={`p-2 text-[11px] border ${aiStatus?.isConfigured ? 'bg-green-900/40 border-green-600 text-green-200' : 'bg-[#1a1d23] border-terminal-border text-terminal-muted'}`}
                  role="status"
                >
                  Status: {aiStatus ? (aiStatus.isConfigured ? 'connected' : 'not configured') : 'checking'}
                </div>
                <button
                  type="button"
                  onClick={() => setShowAiProvidersModal(true)}
                  className="mt-auto w-full bg-terminal-amber text-terminal-bg font-bold py-2 px-4 hover:bg-yellow-500 transition-colors text-xs uppercase flex items-center justify-center gap-2"
                >
                  OPEN PROVIDER MANAGER &rarr;
                </button>
              </div>

              <div className="rounded border border-emerald-800/60 bg-emerald-950/20 p-3 flex flex-col gap-2">
                <p className="text-[10px] uppercase tracking-wider font-mono text-emerald-300">
                  B &middot; Use your own AI app
                </p>
                <p className="text-xs text-[#d1d5db] leading-relaxed">
                  Recommended for subscriptions. Connect Claude Code, Codex, Antigravity, OpenCode,
                  Copilot, Cursor, or another MCP client. No proxy and no shared account.
                </p>
                <p className="text-[11px] text-terminal-muted leading-relaxed">
                  Selected client: <span className="text-white font-semibold">{selectedExternalClient.label}</span>.
                  The NSE research skill installs globally for that client.
                </p>
                <ul className="text-[11px] text-terminal-muted space-y-1 leading-relaxed">
                  <li>&#9744; Server added to the client config as <span className="font-mono">blm-terminal</span></li>
                  <li>&#9744; <span className="font-mono">health_check</span> passes</li>
                  <li>&#9744; Skill installed in all four global folders</li>
                  <li>&#9744; Smoke test answers from live NSE data</li>
                </ul>
                <p className="text-[10px] text-terminal-muted/80 leading-relaxed">
                  Privacy: your AI provider sees the data it researches. The terminal sends nothing
                  to any provider.
                </p>
                <button
                  type="button"
                  onClick={() => setShowExternalAiSetup(true)}
                  className="mt-auto w-full bg-emerald-700 hover:bg-emerald-600 text-white font-bold py-2 px-4 transition-colors text-xs uppercase flex items-center justify-center gap-2"
                >
                  CONNECT YOUR OWN AI &rarr;
                </button>
              </div>
            </div>

            {aiMsg && (
              <div className="p-2 border border-terminal-border bg-[#1a1d23] text-terminal-muted text-xs">
                {aiMsg}
              </div>
            )}
          </div>
        )}

        {step === 'models' && (
          <div className="space-y-3 text-sm">
            <p className="text-base text-white font-semibold">Background worker models (AI picks)</p>
            {routeModelsQuery.isLoading && routeModels.length === 0 ? (
              <div className="rounded bg-[#1a1d23] p-3 text-xs leading-relaxed text-terminal-amber border border-[#2d3139] animate-pulse">
                Loading models from configured providers…
              </div>
            ) : (
              <div className="space-y-3">
                <RouteModelSelect
                  label="HUNTER MODEL"
                  value={hunterModel}
                  routes={routeModels}
                  helperText="Hunter scans the market for opportunities — pick a smarter, more capable model."
                  isLoading={routeModelsQuery.isLoading}
                  loadError={routeModelsQuery.isError}
                  onRetry={() => void routeModelsQuery.refetch()}
                  onChange={(id) => void handleWorkerModelChange('ai.hunter_model', id)}
                />
                <RouteModelSelect
                  label="VERIFIER MODEL"
                  value={verifierModel}
                  routes={routeModels}
                  helperText="Verifier double-checks the hunter's picks — a faster, less capable model is fine."
                  isLoading={routeModelsQuery.isLoading}
                  loadError={routeModelsQuery.isError}
                  onRetry={() => void routeModelsQuery.refetch()}
                  onChange={(id) => void handleWorkerModelChange('ai.verifier_model', id)}
                />
                <div className="flex flex-col gap-1 text-xs">
                  <label htmlFor="onboarding-worker-reasoning" className="text-white/70 text-[10px]">
                    WORKER REASONING EFFORT
                  </label>
                  <select
                    id="onboarding-worker-reasoning"
                    value={workerReasoning}
                    onChange={(event) => void handleWorkerReasoningChange(event.target.value)}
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
                  <span className="text-white/50 text-[10px]">
                    Thinking depth for the hunter and verifier. Unsupported levels fall back to medium, then high.
                  </span>
                </div>
              </div>
            )}
          </div>
        )}

        {step === 'done' && (
          <div className="space-y-3 text-sm">
            <p className="text-base text-white font-semibold">Setup complete</p>
            <ul className="text-xs text-terminal-muted space-y-1.5 leading-relaxed">
              <li>Backend: {health?.ok ? 'connected' : 'not verified'}.</li>
              <li>Signed in as {auth?.user.username ?? '—'}.</li>
              <li>Extraction: {consent === true ? 'enabled' : consent === false ? 'Safe Mode' : '—'}.</li>
              <li>AI: {aiStatus?.isConfigured ? `connected (${aiStatus.provider})` : 'skipped — configure providers later in the provider manager'}.</li>
              <li>Worker models: hunter {hunterModel || 'not set'}, verifier {verifierModel || 'not set'}, reasoning {workerReasoning}.</li>
              <li>Trading (OpenAlgo): add later in the Settings widget.</li>
            </ul>
            <p className="text-xs text-terminal-muted">
              Next: a short guided tour of the terminal. You can replay it anytime with the TOUR command or from DOCS.
            </p>
          </div>
        )}

        <div className="flex items-center justify-between gap-3 pt-4 mt-6 border-t border-[#2d3139]/60">
          {stepIdx > 0 ? (
            <button
              type="button"
              onClick={back}
              className="rounded px-4 py-2 text-xs font-medium text-[#9ca3af] hover:text-white bg-[#1a1d23] hover:bg-[#252830] transition border border-[#2d3139]"
            >
              Back
            </button>
          ) : (
            <div />
          )}
          {stepIdx < STEPS.length - 1 ? (
            <div className="flex items-center gap-2">
              {step === 'ai' && (
                <button
                  type="button"
                  onClick={next}
                  className="rounded px-4 py-2 text-xs font-medium text-[#9ca3af] hover:text-white transition"
                >
                  Set up later
                </button>
              )}
              <button
                type="button"
                onClick={step === 'eula' ? () => void handleEulaContinue() : next}
                disabled={!canContinue}
                className="rounded px-4 py-2 text-xs font-semibold text-white bg-[#2563eb] hover:bg-[#1d4ed8] transition shadow-sm disabled:opacity-40"
              >
                {step === 'eula' && eulaBusy ? 'Recording…' : 'Continue'}
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={finish}
              className="rounded px-4 py-2 text-xs font-semibold text-white bg-[#2563eb] hover:bg-[#1d4ed8] transition shadow-sm"
            >
              Finish & start tour
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
