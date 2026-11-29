// Janela para escolher outra tela ou janela: usada quando a fonte da gravação sumiu (reconectando) e ao continuar
// uma gravação interrompida cuja janela não foi achada pelo nome.
import { useCallback, useEffect, useState } from "react";
import { Dialog } from "../../components/Dialog";
import { Icon } from "../../components/Icon";
import { Button, Empty, LoadError, Skeleton } from "../../components/ui";
import { desktop, desktopError, type CaptureSource } from "../../desktop";

export function SourceGrid({ sources, value, onChange }: { sources: CaptureSource[]; value: string; onChange: (id: string) => void }) {
  return (
    <div className="rec-sources" role="radiogroup" aria-label="Tela ou janela para gravar">
      {sources.map((s) => (
        <button
          key={s.id}
          type="button"
          role="radio"
          aria-checked={s.id === value}
          className={`rec-source ${s.id === value ? "is-selected" : ""}`}
          onClick={() => onChange(s.id)}
          title={s.name}
        >
          <span className="rec-source-thumb">{s.thumbnail ? <img src={s.thumbnail} alt="" /> : <Icon name="frame" size={20} />}</span>
          <span className="rec-source-name">
            <span className="rec-source-kind">{s.kind === "screen" ? "Tela" : "Janela"}</span>
            {s.name}
          </span>
        </button>
      ))}
    </div>
  );
}

export function SourcePickerDialog({
  title,
  intro,
  confirmLabel,
  preferName,
  onPick,
  onClose,
}: {
  title: string;
  intro: string;
  confirmLabel: string;
  /** Nome da fonte antiga: se uma janela com o mesmo nome aparecer, ela já vem escolhida. */
  preferName?: string;
  onPick: (source: CaptureSource) => Promise<void>;
  onClose: () => void;
}) {
  const [sources, setSources] = useState<CaptureSource[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    if (!desktop) return;
    setError(null);
    try {
      const list = await desktop.listCaptureSources();
      setSources(list);
      setValue((cur) => (list.some((s) => s.id === cur) ? cur : list.find((s) => preferName && s.name === preferName)?.id ?? ""));
    } catch (e) {
      setError(desktopError(e));
    }
  }, [preferName]);
  useEffect(() => {
    void load();
  }, [load]);

  const chosen = sources?.find((s) => s.id === value) ?? null;
  async function confirm() {
    if (!chosen) return;
    setBusy(true);
    try {
      await onPick(chosen);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      title={title}
      onClose={onClose}
      size="lg"
      locked={busy}
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Cancelar
          </Button>
          <Button variant="primary" icon="record" busy={busy} disabled={!chosen || busy} onClick={() => void confirm()}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className="stack">
        <div className="rec-sources-head">
          <span className="small muted">{intro}</span>
          <Button size="sm" variant="ghost" icon="refresh" onClick={() => void load()} disabled={busy}>
            Atualizar lista
          </Button>
        </div>
        {error ? (
          <LoadError message={error} onRetry={() => void load()} />
        ) : !sources ? (
          <Skeleton variant="cards" count={4} />
        ) : sources.length === 0 ? (
          <Empty compact title="Nenhuma tela ou janela encontrada.">Abra a live e clique em Atualizar lista.</Empty>
        ) : (
          <SourceGrid sources={sources} value={value} onChange={setValue} />
        )}
      </div>
    </Dialog>
  );
}
