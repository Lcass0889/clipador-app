// Fila de envio de vídeos: um arquivo por vez, com progresso e cancelamento.
// Vive acima das rotas para o envio continuar enquanto você navega pelo painel.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError, errorMessage, uploadVideo, type Video } from "../api";
import { isDesktop } from "../desktop";
import { useToast } from "./Feedback";

export type UploadStatus = "waiting" | "uploading" | "done" | "error" | "cancelled";
export interface UploadItem {
  id: number;
  file: File;
  projectId: number;
  game: string;
  status: UploadStatus;
  loaded: number;
  total: number;
  error?: string;
  duplicate?: boolean;
  allowDuplicate?: boolean;
  video?: Video;
}
interface UploadsApi {
  items: UploadItem[];
  /** Muda a cada envio concluído; as listas usam para recarregar. */
  completed: number;
  add: (files: File[], opts: { projectId: number; game: string }) => void;
  cancel: (id: number) => void;
  retry: (id: number, allowDuplicate?: boolean) => void;
  clearFinished: () => void;
}

const UploadsContext = createContext<UploadsApi | null>(null);
export function useUploads(): UploadsApi {
  const ctx = useContext(UploadsContext);
  if (!ctx) throw new Error("useUploads fora do UploadsProvider");
  return ctx;
}

export function UploadsProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<UploadItem[]>([]);
  const [completed, setCompleted] = useState(0);
  const itemsRef = useRef<UploadItem[]>([]);
  const current = useRef<{ id: number; abort: () => void } | null>(null);
  const nextId = useRef(1);
  const toast = useToast();

  const commit = useCallback((next: UploadItem[]) => {
    itemsRef.current = next;
    setItems(next);
  }, []);
  const update = useCallback(
    (id: number, changes: Partial<UploadItem>) => {
      commit(itemsRef.current.map((it) => (it.id === id ? { ...it, ...changes } : it)));
    },
    [commit],
  );

  const pump = useCallback(() => {
    if (current.current) return;
    const next = itemsRef.current.find((it) => it.status === "waiting");
    if (!next) return;
    update(next.id, { status: "uploading", loaded: 0, error: undefined, duplicate: false });
    let lastPaint = 0;
    const { promise, abort } = uploadVideo(
      { project_id: next.projectId, filename: next.file.name, rights_confirmed: true, game: next.game || undefined, allow_duplicate: next.allowDuplicate || undefined },
      next.file,
      (loaded, total) => {
        const now = performance.now();
        if (now - lastPaint > 200 || loaded === total) {
          lastPaint = now;
          update(next.id, { loaded, total });
        }
      },
    );
    current.current = { id: next.id, abort };
    promise
      .then(
        (video) => {
          update(next.id, { status: "done", loaded: next.file.size, video });
          setCompleted((n) => n + 1);
          toast.ok(`“${video.title}” enviado. O processamento já começou.`);
        },
        (err) => {
          if (err instanceof ApiError && err.status === -1) {
            update(next.id, { status: "cancelled" });
          } else {
            update(next.id, { status: "error", error: errorMessage(err), duplicate: err instanceof ApiError && err.status === 409 });
            toast.error(`${next.file.name}: ${errorMessage(err)}`);
          }
        },
      )
      .finally(() => {
        current.current = null;
        pump();
      });
  }, [toast, update]);

  const add = useCallback<UploadsApi["add"]>(
    (files, opts) => {
      const fresh = files.map<UploadItem>((file) => ({
        id: nextId.current++,
        file,
        projectId: opts.projectId,
        game: opts.game,
        status: "waiting",
        loaded: 0,
        total: file.size,
      }));
      commit([...itemsRef.current, ...fresh]);
      pump();
    },
    [commit, pump],
  );
  const cancel = useCallback(
    (id: number) => {
      if (current.current?.id === id) current.current.abort();
      else update(id, { status: "cancelled" });
    },
    [update],
  );
  const retry = useCallback(
    (id: number, allowDuplicate?: boolean) => {
      update(id, { status: "waiting", loaded: 0, error: undefined, allowDuplicate: allowDuplicate || undefined });
      pump();
    },
    [pump, update],
  );
  const clearFinished = useCallback(() => {
    commit(itemsRef.current.filter((it) => it.status === "waiting" || it.status === "uploading"));
  }, [commit]);

  const busy = items.some((it) => it.status === "uploading" || it.status === "waiting");
  useEffect(() => {
    // no app desktop o aviso do navegador não existe: o evento só impediria a janela de fechar, sem explicar
    if (!busy || isDesktop) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);

  const value = useMemo(() => ({ items, completed, add, cancel, retry, clearFinished }), [items, completed, add, cancel, retry, clearFinished]);
  return <UploadsContext.Provider value={value}>{children}</UploadsContext.Provider>;
}

/** Resumo da fila para a barra lateral. */
export function uploadSummary(items: UploadItem[]) {
  const pending = items.filter((it) => it.status === "waiting" || it.status === "uploading");
  const active = items.find((it) => it.status === "uploading") ?? null;
  const finished = items.filter((it) => it.status === "done").length;
  const position = active ? finished + 1 : 0;
  const totalInBatch = finished + pending.length;
  return { pending: pending.length, active, position, totalInBatch };
}
