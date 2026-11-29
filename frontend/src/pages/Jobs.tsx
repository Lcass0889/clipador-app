// Tarefas recentes da fila (processamento, render, publicação, pesquisa), com cancelar e repetir.
import { useState } from "react";
import { api, type Job } from "../api";
import { JobList } from "../components/status";
import { Empty, LoadError, PageHeader, Panel, Segmented, Skeleton } from "../components/ui";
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
