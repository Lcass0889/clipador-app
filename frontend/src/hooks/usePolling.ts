import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, errorMessage } from "../api";

export const POLL_FAST = 2500;
export const POLL_SLOW = 15000;

interface Options<T> {
  /** Devolve true enquanto houver algo em andamento (atualiza a cada ~2,5 s em vez de ~15 s). */
  active?: (data: T) => boolean;
  enabled?: boolean;
}

/**
 * Busca dados e mantém atualizados por polling. Para de consultar quando a aba fica oculta
 * e volta a consultar assim que ela reaparece.
 */
export function usePolling<T>(fetcher: () => Promise<T>, deps: unknown[], opts: Options<T> = {}) {
  const [data, setDataState] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** Código HTTP da última falha (404 = o item não existe mais), ou null quando a falha não veio do servidor. */
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const activeRef = useRef(opts.active);
  activeRef.current = opts.active;
  const dataRef = useRef<T | null>(null);
  const runRef = useRef<() => Promise<void>>(async () => {});
  const enabled = opts.enabled !== false;

  useEffect(() => {
    dataRef.current = null;
    setDataState(null);
    setError(null);
    setErrorStatus(null);
    if (!enabled) {
      setLoading(false);
      return;
    }
    setLoading(true);
    let cancelled = false;
    let timer: number | undefined;
    let inFlight = false;
    let again = false;

    const schedule = () => {
      window.clearTimeout(timer);
      if (cancelled || document.hidden) return;
      const d = dataRef.current;
      const isActive = d != null && activeRef.current ? activeRef.current(d) : false;
      timer = window.setTimeout(run, isActive ? POLL_FAST : POLL_SLOW);
    };
    const run = async () => {
      if (cancelled) return;
      if (inFlight) {
        again = true;
        return;
      }
      inFlight = true;
      window.clearTimeout(timer);
      try {
        const d = await fetcherRef.current();
        if (!cancelled) {
          dataRef.current = d;
          setDataState(d);
          setError(null);
          setErrorStatus(null);
        }
      } catch (e) {
        if (!cancelled) {
          setError(errorMessage(e));
          setErrorStatus(e instanceof ApiError ? e.status : null);
        }
      } finally {
        inFlight = false;
        if (!cancelled) {
          setLoading(false);
          if (again) {
            again = false;
            void run();
          } else {
            schedule();
          }
        }
      }
    };
    const onVisibility = () => {
      if (document.hidden) window.clearTimeout(timer);
      else void run();
    };
    document.addEventListener("visibilitychange", onVisibility);
    runRef.current = run;
    void run();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, enabled]);

  const reload = useCallback(() => runRef.current(), []);
  const setData = useCallback((next: T | null | ((prev: T | null) => T | null)) => {
    const value = typeof next === "function" ? (next as (prev: T | null) => T | null)(dataRef.current) : next;
    dataRef.current = value;
    setDataState(value);
  }, []);

  return { data, error, errorStatus, loading, reload, setData };
}
