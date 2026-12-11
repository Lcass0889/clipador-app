// Tarefas recentes da fila (processamento, render, publicação, pesquisa), com cancelar e repetir.
import { useState } from "react";
import { api, type Job, type ShutdownState } from "../api";
import { useToast } from "../components/Feedback";
import { JobList } from "../components/status";
import { Button, Empty, LoadError, PageHeader, Panel, Segmented, Skeleton, Switch } from "../components/ui";
import { isDesktop } from "../desktop";
import { usePolling } from "../hooks/usePolling";

type Filter = "all" | "active" | "failed";
const isActive = (j: Job) => j.status === "queued" || j.status === "running";

const EMPTY: Record<Filter, { title: string; text: string }> = {
  all: {
    title: "Nenhuma tarefa ainda",
    text: "As tarefas aparecem quando você adiciona um vídeo na Biblioteca, renderiza um corte, agenda uma publicação ou pesquisa referências.",
  },
  active: { title: "Nada em andamento", text: "A fila está vazia. Novas tarefas começam sozinhas quando há trabalho a fazer." },
  failed: { title: "Nenhuma tarefa com falha", text: "Tarefas que falharem aparecem aqui com o motivo e a opção de repetir." },
};

export function JobsPage() {
  const [filter, setFilter] = useState<Filter>("all");
  const jobs = usePolling(() => api.jobs({ limit: 100 }), [], { active: (list) => list.some(isActive) });
  const all = jobs.data ?? [];
  const activeCount = all.filter(isActive).length;
  const failedCount = all.filter((j) => j.status === "failed").length;
  const shown = filter === "active" ? all.filter(isActive) : filter === "failed" ? all.filter((j) => j.status === "failed") : all;
  const reload = jobs.reload;

  return (
    <div className="stack-lg">
      <PageHeader
        title="Tarefas"
        description="Fila de trabalho do Clipador. Tarefas canceladas ou com falha podem ser repetidas."
        help="Fila de trabalho do Clipador: validação, transcrição, análise, seleção, renderização, publicação e pesquisa. Uma tarefa cancelada ou com falha pode ser repetida."
      />

      <div className="list-page stack">
        {isDesktop && <ShutdownPanel activeCount={activeCount} />}
        <div className="jobs-filters">
          <Segmented
            label="Filtrar tarefas"
            value={filter}
            onChange={setFilter}
            options={[
              { value: "all", label: "Todas", count: jobs.data ? all.length : undefined },
              { value: "active", label: "Em andamento", count: jobs.data ? activeCount : undefined },
              { value: "failed", label: "Com falha", count: jobs.data ? failedCount : undefined },
            ]}
          />
        </div>

        {jobs.loading && !jobs.data ? (
          <Skeleton variant="rows" count={6} />
        ) : jobs.error && !jobs.data ? (
          <LoadError message={jobs.error} onRetry={reload} />
        ) : shown.length === 0 ? (
          <Empty icon="tasks" title={EMPTY[filter].title}>
            {EMPTY[filter].text}
          </Empty>
        ) : (
          <Panel flush className="jobs-panel">
            <JobList jobs={shown} groupByDay onChanged={() => void reload()} />
          </Panel>
        )}
        {all.length >= 100 && <p className="small muted jobs-foot">Mostrando as 100 tarefas mais recentes.</p>}
      </div>
    </div>
  );
}

/** Desligar o PC quando a fila terminar (do Clipador Pro Mark 3): de uma vez só, e só se tudo der certo. */
function ShutdownPanel({ activeCount }: { activeCount: number }) {
  const toast = useToast();
  const state = usePolling(() => api.shutdownState(), [activeCount], { active: (d) => d.armed });
  const [busy, setBusy] = useState(false);
  const d: ShutdownState | null = state.data;
  if (!d) return null;

  const toggle = async (on: boolean) => {
    setBusy(true);
    try {
      state.setData(await api.armShutdown(on));
      if (on) toast.info("O PC desliga 2 minutos depois que a fila terminar sem erros.");
    } catch (err) {
      toast.error(err);
    } finally {
      setBusy(false);
    }
  };
  const cancel = async () => {
    setBusy(true);
    try {
      const r = await api.cancelShutdown();
      state.setData(r);
      toast.ok(r.cancelled ? "Desligamento cancelado." : "Não havia desligamento agendado no Windows.");
    } catch (err) {
      toast.error(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel className={`shutdown-panel ${d.armed ? "is-armed" : ""}`}>
      <Switch
        label="Desligar o PC quando a fila terminar"
        hint={
          d.armed
            ? `Esperando ${d.pending} tarefa(s). Se alguma falhar ou for cancelada, o PC não desliga. Publicações agendadas não saem com o PC desligado.`
            : d.pending
              ? "Vale uma vez: renderizações, transcrições, histórias e downloads. Você recebe 2 minutos de aviso."
              : "Disponível quando houver algo na fila (vídeo, corte ou história)."
        }
        checked={d.armed}
        disabled={busy || (!d.armed && d.pending === 0)}
        onChange={(v) => void toggle(v)}
      />
      {d.fired_at && (
        <Button icon="x" busy={busy} onClick={() => void cancel()}>
          Cancelar o desligamento
        </Button>
      )}
    </Panel>
  );
}
