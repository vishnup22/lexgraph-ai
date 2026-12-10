import { useCallback, useEffect, useState } from "react";

export interface AsyncState<T> {
  data: T | null;
  error: string | null;
  reload: () => void;
}

interface Loaded<T> {
  key: string;
  data: T | null;
  error: string | null;
}

/**
 * Load data for ``key``. Errors are surfaced, never replaced with placeholder data. While a
 * reload is in flight the previous result for the same key stays visible; results for a
 * different key are never shown.
 */
export function useAsync<T>(load: () => Promise<T>, key: string): AsyncState<T> {
  const [tick, setTick] = useState(0);
  const [loaded, setLoaded] = useState<Loaded<T> | null>(null);
  const token = `${key}#${tick}`;
  const reload = useCallback(() => {
    setTick((t) => t + 1);
  }, []);
  useEffect(() => {
    let active = true;
    load().then(
      (data) => {
        if (active) setLoaded({ key, data, error: null });
      },
      (error: unknown) => {
        const message = error instanceof Error ? error.message : String(error);
        if (active) setLoaded({ key, data: null, error: message });
      },
    );
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reload only when key or tick change
  }, [token]);
  const current = loaded?.key === key ? loaded : null;
  return {
    data: current?.data ?? null,
    error: current?.error ?? null,
    reload,
  };
}
