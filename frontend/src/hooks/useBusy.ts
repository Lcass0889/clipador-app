import { useCallback, useRef, useState } from "react";
import { useToast } from "../components/Feedback";

/**
 * Controla requisições em andamento por chave (para desabilitar o botão certo) e mostra
 * o resultado em um aviso: sucesso opcional, erro sempre com a mensagem do servidor.
 */
export function useBusy() {
  const [keys, setKeys] = useState<ReadonlySet<string>>(new Set());
  const active = useRef(new Set<string>());
  const toast = useToast();

  const run = useCallback(
    async <R,>(key: string, fn: () => Promise<R>, success?: string | ((result: R) => string | null | undefined)): Promise<R | undefined> => {
      if (active.current.has(key)) return undefined;
      active.current.add(key);
      setKeys(new Set(active.current));
      try {
        const result = await fn();
        const msg = typeof success === "function" ? success(result) : success;
        if (msg) toast.ok(msg);
        return result;
      } catch (err) {
        toast.error(err);
        return undefined;
      } finally {
        active.current.delete(key);
        setKeys(new Set(active.current));
      }
    },
    [toast],
  );

  return { run, is: (key: string) => keys.has(key), any: keys.size > 0 };
}
