'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import {
  emptySessionState,
  NEW_CHAT_KEY,
  type AttachedDocument,
  type ChatMessage,
  type ScriptCard,
  type SessionState,
  type AiMode,
} from '@/types/aiWidgetTypes';

export type { AiMode, SessionState };
export { emptySessionState, NEW_CHAT_KEY };

// Module-level persistence (survives unmount/remount)
const _persistedMap = new Map<number | null, SessionState>();
let _persistedActiveKey: number | null = null;
let _persistedHasSent = false;

export interface UseAiSessionPersistenceReturn {
  sessionMap: Map<number | null, SessionState>;
  setSessionMap: React.Dispatch<React.SetStateAction<Map<number | null, SessionState>>>;
  activeKey: number | null;
  setActiveKey: React.Dispatch<React.SetStateAction<number | null>>;
  hasSentRef: React.MutableRefObject<boolean>;
  patchSession: (key: number | null, patch: Partial<SessionState>) => void;
}

export function useAiSessionPersistence(defaultModel: string): UseAiSessionPersistenceReturn {
  const [sessionMap, setSessionMap] = useState<Map<number | null, SessionState>>(() => {
    if (_persistedMap.size > 0) {
      const restored = new Map<number | null, SessionState>();
      for (const [k, v] of _persistedMap) {
        restored.set(k, { ...v, isStreaming: false, abortController: null });
      }
      return restored;
    }
    return new Map([[NEW_CHAT_KEY, emptySessionState(defaultModel)]]);
  });

  const [activeKey, setActiveKey] = useState<number | null>(() => {
    if (_persistedMap.size > 0) return _persistedActiveKey;
    return NEW_CHAT_KEY;
  });

  const hasSentRef = useRef(_persistedHasSent);

  // Sync back to module-level cache. Only changed sessions are staged, and the
  // write is debounced so streaming updates do not rewrite the whole map.
  const prevMapRef = useRef<Map<number | null, SessionState> | null>(null);
  const pendingRef = useRef<Map<number | null, SessionState | null>>(new Map());
  const persistTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const flushPersist = useCallback(() => {
    if (persistTimerRef.current !== null) {
      clearTimeout(persistTimerRef.current);
      persistTimerRef.current = null;
    }
    const pending = pendingRef.current;
    if (pending.size === 0) return;
    for (const [key, value] of pending) {
      if (value === null) {
        _persistedMap.delete(key);
      } else {
        const { abortController: _, ...rest } = value;
        _persistedMap.set(key, rest as SessionState);
      }
    }
    pending.clear();
  }, []);

  useEffect(() => {
    const prev = prevMapRef.current;
    prevMapRef.current = sessionMap;

    let changed = prev === null || prev.size !== sessionMap.size;
    if (!changed && prev) {
      for (const [key, value] of sessionMap) {
        if (prev.get(key) !== value) {
          changed = true;
          break;
        }
      }
    }
    if (!changed) return;

    const pending = pendingRef.current;
    if (prev) {
      for (const key of prev.keys()) {
        if (!sessionMap.has(key)) pending.set(key, null);
      }
    }
    for (const [key, value] of sessionMap) {
      if (!prev || prev.get(key) !== value) pending.set(key, value);
    }

    if (persistTimerRef.current === null) {
      persistTimerRef.current = setTimeout(() => {
        persistTimerRef.current = null;
        flushPersist();
      }, 250);
    }
  }, [sessionMap, flushPersist]);

  useEffect(() => {
    return () => {
      flushPersist();
    };
  }, [flushPersist]);

  useEffect(() => {
    _persistedActiveKey = activeKey;
  }, [activeKey]);

  useEffect(() => {
    _persistedHasSent = hasSentRef.current;
  });

  const patchSession = useCallback(
    (key: number | null, patch: Partial<SessionState>) => {
      setSessionMap((prev) => {
        const next = new Map(prev);
        const existing = next.get(key) ?? emptySessionState(defaultModel);
        next.set(key, { ...existing, ...patch });
        return next;
      });
    },
    [defaultModel],
  );

  return {
    sessionMap,
    setSessionMap,
    activeKey,
    setActiveKey,
    hasSentRef,
    patchSession,
  };
}
