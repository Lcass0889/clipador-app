// Conectar uma conta. No app desktop a autorização acontece no navegador padrão (o Google bloqueia login em
// janelas embutidas): o painel abre a página oficial e acompanha a tentativa pelo backend, que guarda o
// resultado quando o navegador volta. Assim o sucesso ou o erro aparecem na hora, dentro do programa.
// No modo web a própria janela vai para a plataforma e volta para /contas.
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, errorMessage, type Account, type AccountsResponse, type PlatformKey } from "../api";
import { desktop, desktopError } from "../desktop";

const POLL_MS = 1500;
const TIMEOUT_MS = 10 * 60 * 1000;

export type OAuthPhase =
  | { kind: "idle" }
  | { kind: "opening" }
  | { kind: "waiting"; url: string }
  | { kind: "error"; message: string }
  | { kind: "done"; names: string; account: Account | null; restored: boolean };

const sleep = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));

/** A conta que apareceu (ou voltou a ficar conectada) desde `before`. */
function findChanged(before: Account[], now: Account[], platform: PlatformKey): { account: Account; restored: boolean } | null {
  const mine = now.filter((a) => a.platform === platform);
  const added = mine.find((a) => !before.some((b) => b.id === a.id));
  if (added) return { account: added, restored: false };
  const restored = mine.find((a) => a.status === "connected" && before.some((b) => b.id === a.id && b.status !== "connected"));
  return restored ? { account: restored, restored: true } : null;
}

export function useOAuthConnect(platform: PlatformKey, onAccounts: (data: AccountsResponse) => void) {
  const [phase, setPhase] = useState<OAuthPhase>({ kind: "idle" });
  /** Cada tentativa tem um número; cancelar (ou começar outra) invalida a anterior. */
  const attempt = useRef(0);
  const onAccountsRef = useRef(onAccounts);
  onAccountsRef.current = onAccounts;
  const urlRef = useRef("");

  useEffect(
    () => () => {
      attempt.current++;
    },
    [],
  );

  const cancel = useCallback(() => {
    attempt.current++;
    setPhase({ kind: "idle" });
  }, []);

  const reopen = useCallback(async () => {
    if (!urlRef.current || !desktop) return;
    try {
      await desktop.openExternal(urlRef.current);
    } catch (e) {
      setPhase({ kind: "error", message: desktopError(e) });
    }
  }, []);

  const start = useCallback(
    async (current: Account[]) => {
      const id = ++attempt.current;
      const alive = () => attempt.current === id;
      const before = current.filter((a) => a.platform === platform);
      setPhase({ kind: "opening" });
      let started: { url: string; attempt?: string };
      try {
        started = await api.oauthStart(platform);
      } catch (e) {
        if (alive()) setPhase({ kind: "error", message: errorMessage(e) });
        return;
      }
      if (!alive()) return;
      urlRef.current = started.url;
      if (!desktop) {
        window.location.href = started.url; // modo web: volta para /contas?conectado=…
        return;
      }
      try {
        await desktop.openExternal(started.url);
      } catch (e) {
        if (alive()) setPhase({ kind: "error", message: desktopError(e) });
        return;
      }
      if (!alive()) return;
      setPhase({ kind: "waiting", url: started.url });

      let tracked = Boolean(started.attempt);
      const deadline = Date.now() + TIMEOUT_MS;
      const finish = async (names: string) => {
        let data: AccountsResponse | null = null;
        try {
          data = await api.accounts();
        } catch {
          /* a lista volta na próxima atualização da página */
        }
        if (!alive()) return;
        if (data) onAccountsRef.current(data);
        const changed = data ? findChanged(before, data.accounts, platform) : null;
        setPhase({ kind: "done", names: names || changed?.account.label || changed?.account.username || "", account: changed?.account ?? null, restored: changed?.restored ?? false });
      };

      while (alive()) {
        await sleep(POLL_MS);
        if (!alive()) return;
        if (Date.now() > deadline) {
          setPhase({ kind: "error", message: "A autorização não foi concluída em 10 minutos. Abra a página de novo para tentar outra vez." });
          return;
        }
        if (tracked && started.attempt) {
          try {
            const r = await api.oauthAttempt(started.attempt);
            if (!alive()) return;
            if (r.status === "ok") return void (await finish(r.names));
            if (r.status === "error") return void setPhase({ kind: "error", message: r.message || "A plataforma recusou a autorização." });
          } catch (e) {
            // backend sem acompanhamento da tentativa: compara a lista de contas
            if (e instanceof ApiError && e.status === 404) tracked = false;
          }
          continue;
        }
        let data: AccountsResponse;
        try {
          data = await api.accounts();
        } catch {
          continue; // falha passageira: tenta de novo na próxima volta
        }
        if (!alive()) return;
        const changed = findChanged(before, data.accounts, platform);
        if (!changed) continue;
        onAccountsRef.current(data);
        setPhase({ kind: "done", names: changed.account.label || changed.account.username, account: changed.account, restored: changed.restored });
        return;
      }
    },
    [platform],
  );

  return { phase, start, cancel, reopen, setPhase };
}
