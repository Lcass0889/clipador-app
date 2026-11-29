// Contextos da sessão: usuário logado e enumerações do backend (GET /api/meta).
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { api, errorMessage, type Meta, type User } from "../api";
import { LoadError, Loading } from "../components/ui";

interface Session {
  user: User;
  logout: () => Promise<void>;
}
export const SessionContext = createContext<Session | null>(null);
export function useSession(): Session {
  const ctx = useContext(SessionContext);
  if (!ctx) throw new Error("useSession fora da sessão");
  return ctx;
}

const MetaContext = createContext<Meta | null>(null);
export function useMeta(): Meta {
  const ctx = useContext(MetaContext);
  if (!ctx) throw new Error("useMeta fora do MetaProvider");
  return ctx;
}

export function MetaProvider({ children }: { children: ReactNode }) {
  const [meta, setMeta] = useState<Meta | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    api.meta().then(
      (m) => !cancelled && setMeta(m),
      (e) => !cancelled && setError(errorMessage(e)),
    );
    return () => {
      cancelled = true;
    };
  }, [attempt]);

  if (error) {
    return (
      <div className="auth">
        <div className="auth-box">
          <LoadError message={error} onRetry={() => setAttempt((n) => n + 1)} />
        </div>
      </div>
    );
  }
  if (!meta) {
    return (
      <div className="auth">
        <Loading />
      </div>
    );
  }
  return <MetaContext.Provider value={meta}>{children}</MetaContext.Provider>;
}

/** Opções de <select> a partir de um dicionário {chave: rótulo} do backend. */
export function optionsFrom(map: Record<string, string>) {
  return Object.entries(map).map(([value, label]) => ({ value, label }));
}
