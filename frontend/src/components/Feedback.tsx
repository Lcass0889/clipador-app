// Avisos rápidos (toasts) e confirmação de ações destrutivas.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { errorMessage } from "../api";
import { Dialog } from "./Dialog";
import { Icon } from "./Icon";
import { Button } from "./ui";

type ToastTone = "ok" | "error" | "info";
interface ToastItem {
  id: number;
  tone: ToastTone;
  text: string;
}
interface ToastApi {
  ok: (text: string) => void;
  info: (text: string) => void;
  error: (err: unknown) => void;
}
interface ConfirmOptions {
  title: string;
  message: ReactNode;
  confirmLabel?: string;
  danger?: boolean;
}
type ConfirmFn = (opts: ConfirmOptions) => Promise<boolean>;

const ToastContext = createContext<ToastApi | null>(null);
const ConfirmContext = createContext<ConfirmFn | null>(null);

export function useToast(): ToastApi {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast fora do FeedbackProvider");
  return ctx;
}
export function useConfirm(): ConfirmFn {
  const ctx = useContext(ConfirmContext);
  if (!ctx) throw new Error("useConfirm fora do FeedbackProvider");
  return ctx;
}

export function FeedbackProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const [pending, setPending] = useState<(ConfirmOptions & { resolve: (ok: boolean) => void }) | null>(null);
  const nextId = useRef(1);
  // contagem para sumir de cada aviso (id do aviso -> id do temporizador)
  const timers = useRef(new Map<number, number>());

  const hold = useCallback((id: number) => {
    window.clearTimeout(timers.current.get(id));
    timers.current.delete(id);
  }, []);
  const dismiss = useCallback(
    (id: number) => {
      hold(id);
      setToasts((list) => list.filter((t) => t.id !== id));
    },
    [hold],
  );
  const arm = useCallback(
    (id: number, ms: number) => {
      window.clearTimeout(timers.current.get(id));
      timers.current.set(
        id,
        window.setTimeout(() => dismiss(id), ms),
      );
    },
    [dismiss],
  );
  const push = useCallback(
    (tone: ToastTone, text: string) => {
      const id = nextId.current++;
      setToasts((list) => [...list.slice(-3), { id, tone, text }]);
      arm(id, tone === "error" ? 9000 : 4500);
    },
    [arm],
  );
  useEffect(() => {
    const pendingTimers = timers.current;
    return () => pendingTimers.forEach((timer) => window.clearTimeout(timer));
  }, []);
  const toastApi = useMemo<ToastApi>(
    () => ({
      ok: (text) => push("ok", text),
      info: (text) => push("info", text),
      error: (err) => push("error", typeof err === "string" ? err : errorMessage(err)),
    }),
    [push],
  );
  const confirm = useCallback<ConfirmFn>((opts) => new Promise<boolean>((resolve) => setPending({ ...opts, resolve })), []);
  const answer = (ok: boolean) => {
    pending?.resolve(ok);
    setPending(null);
  };

  return (
    <ToastContext.Provider value={toastApi}>
      <ConfirmContext.Provider value={confirm}>
        {children}
        <div className="toasts" role="status" aria-live="polite">
          {toasts.map((t) => (
            // com o ponteiro ou o foco em cima, o aviso espera; ao sair, some depois de 3 s
            <div
              key={t.id}
              className={`toast toast-${t.tone}`}
              role={t.tone === "error" ? "alert" : undefined}
              onMouseEnter={() => hold(t.id)}
              onMouseLeave={(e) => {
                if (!e.currentTarget.contains(document.activeElement)) arm(t.id, 3000);
              }}
              onFocus={() => hold(t.id)}
              onBlur={(e) => {
                if (!e.currentTarget.contains(e.relatedTarget) && !e.currentTarget.matches(":hover")) arm(t.id, 3000);
              }}
            >
              <Icon name={t.tone === "ok" ? "check" : t.tone === "error" ? "alert" : "info"} size={16} />
              <span>{t.text}</span>
              <button type="button" className="toast-close icon-btn icon-btn-sm" onClick={() => dismiss(t.id)} aria-label="Fechar aviso" title="Fechar aviso">
                <Icon name="x" size={14} />
              </button>
            </div>
          ))}
        </div>
        {pending && (
          <Dialog
            title={pending.title}
            onClose={() => answer(false)}
            size="sm"
            role="alertdialog"
            footer={
              <>
                {/* ação destrutiva: o foco começa em "Voltar", para um Enter apressado não excluir nada */}
                <Button onClick={() => answer(false)} autoFocus={pending.danger === true}>
                  Voltar
                </Button>
                <Button variant={pending.danger ? "danger" : "primary"} onClick={() => answer(true)} autoFocus={!pending.danger}>
                  {pending.confirmLabel ?? "Confirmar"}
                </Button>
              </>
            }
          >
            <div className="confirm-body">{pending.message}</div>
          </Dialog>
        )}
      </ConfirmContext.Provider>
    </ToastContext.Provider>
  );
}
