// Métricas dos próprios vídeos publicados. As comparações são associações com amostra pequena:
// aparecem sempre com o tamanho do grupo e o rótulo de confiança que o backend calcula.
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type MetricGroup, type MetricRow, type Metrics, type Project } from "../api";
import { PlatformName } from "../components/status";
import { Button, ButtonLink, Empty, Field, LoadError, Notice, PageHeader, Panel, Select, Skeleton } from "../components/ui";
import { fmtDate, fmtNumber } from "../format";
import { useMeta } from "../hooks/context";
import { useBusy } from "../hooks/useBusy";
import { usePolling } from "../hooks/usePolling";

const PERIODS = [
  { value: "30", label: "Últimos 30 dias" },
  { value: "90", label: "Últimos 90 dias" },
  { value: "180", label: "Últimos 180 dias" },
  { value: "365", label: "Últimos 12 meses" },
];

function ComparisonBlock({ label, groups, display }: { label: string; groups: MetricGroup[]; display: (value: string) => string }) {
  const top = Math.max(1, ...groups.map((g) => g.median_views));
  return (
    <Panel title={label}>
      <ul className="cmp-list">
        {groups.map((g) => (
          <li key={g.value} className="cmp-row">
            <div className="cmp-head">
              <span className="strong break">{display(g.value)}</span>
              <span className="nowrap">
                <span className="mono">{fmtNumber(g.median_views)}</span> <span className="muted">visualizações (mediana)</span>
              </span>
            </div>
            <div className="cmp-bar" role="img" aria-label={`${display(g.value)}: mediana de ${fmtNumber(g.median_views)} visualizações`}>
              <div className={`cmp-fill ${g.n < 5 ? "is-weak" : ""} ${g.median_views === top && groups.length > 1 ? "is-top" : ""}`} style={{ width: `${Math.max(1.5, (g.median_views / top) * 100)}%` }} />
            </div>
            <div className="meta-line">
              <span>
                <span className="mono">{fmtNumber(g.median_views_per_day, 1)}</span> views/dia (mediana)
              </span>
              <span>
                média de <span className="mono">{fmtNumber(g.mean_views)}</span>
              </span>
              <span>{g.n === 1 ? "1 vídeo" : `${fmtNumber(g.n)} vídeos`}</span>
              <span className={g.n < 5 ? "cmp-weak" : ""}>{g.confidence}</span>
            </div>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function VideosTable({ rows, platformName }: { rows: MetricRow[]; platformName: (key: string) => string }) {
  return (
    <div className="table-wrap">
      <table className="table metrics-table">
        <thead>
          <tr>
            <th>Vídeo</th>
            <th>Plataforma</th>
            <th>Publicado em</th>
            <th className="right">Visualizações</th>
            <th className="right">Curtidas</th>
            <th className="right">Comentários</th>
            <th className="right">Compartilhamentos</th>
            <th className="right">Views/dia</th>
            <th>Jogo</th>
            <th>Tipo de momento</th>
            <th>Perfil de edição</th>
            <th>Duração</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.publication_id}>
              <td>
                <div className="stack-sm metrics-title">
                  {r.url ? (
                    <a href={r.url} target="_blank" rel="noreferrer" className="strong clamp-2">
                      {r.title || `Corte ${r.clip_id}`}
                    </a>
                  ) : (
                    <span className="strong clamp-2">{r.title || `Corte ${r.clip_id}`}</span>
                  )}
                  <Link to={`/clips/${r.clip_id}`} className="small soft">
                    Abrir o corte no editor
                  </Link>
                </div>
              </td>
              <td className="nowrap">
                <PlatformName platform={r.platform} name={platformName(r.platform)} />
              </td>
              <td className="mono nowrap metrics-date">{fmtDate(r.published_at)}</td>
              <td className="right mono">{fmtNumber(r.views)}</td>
              <td className="right mono">{fmtNumber(r.likes)}</td>
              <td className="right mono">{fmtNumber(r.comments)}</td>
              <td className="right mono">{fmtNumber(r.shares)}</td>
              <td className="right mono">{fmtNumber(r.views_per_day, 1)}</td>
              <td>{r.game}</td>
              <td>{r.kind}</td>
              <td>{r.profile}</td>
              <td className="nowrap mono metrics-date">{r.duration}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const sumOf = (values: (number | null)[]) => values.reduce<number>((acc, v) => acc + (v ?? 0), 0);
const median = (values: number[]) => {
  if (values.length === 0) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
};

/** Faixa de números do período, no mesmo estilo das estatísticas do Painel. */
function MetricsKpis({ data }: { data: Metrics }) {
  const rows = data.rows;
  const items: { label: string; value: string; note?: string }[] = [
    { label: data.total === 1 ? "vídeo publicado" : "vídeos publicados", value: fmtNumber(data.total) },
    { label: "visualizações", value: fmtNumber(sumOf(rows.map((r) => r.views))) },
    { label: "curtidas", value: fmtNumber(sumOf(rows.map((r) => r.likes))) },
    { label: "comentários", value: fmtNumber(sumOf(rows.map((r) => r.comments))) },
    { label: "views/dia", value: fmtNumber(median(rows.map((r) => r.views_per_day)), 1), note: "mediana por vídeo" },
  ];
  return (
    <dl className="metric-stats">
      {items.map((it) => (
        <div key={it.label} className="metric-stat">
          <dt className="metric-stat-label">{it.label}</dt>
          <dd className="metric-stat-value">{it.value}</dd>
          {it.note && <dd className="metric-stat-note">{it.note}</dd>}
        </div>
      ))}
    </dl>
  );
}

function MetricsBody({ data }: { data: Metrics }) {
  const meta = useMeta();
  const platformName = (key: string) => (meta.platforms as Record<string, string>)[key] ?? key;
  // as dimensões de legenda e layout chegam com a chave interna; aqui viram o nome que aparece no editor
  const displayFor = (dimension: string) => (value: string) => {
    if (dimension === "caption_style") return meta.caption_styles[value] ?? value;
    if (dimension === "layout") return meta.layouts[value] ?? value;
    return value;
  };
  const blocks = Object.entries(data.comparison).filter(([, block]) => block.groups.length > 0);

  return (
    <>
      <MetricsKpis data={data} />
      <section className="stack">
        <div className="stack-sm">
          <h2>Comparações</h2>
          <p className="section-desc">
            Cada barra é a mediana de visualizações de um grupo dos seus vídeos, com <span className="mono">{fmtNumber(data.total)}</span> {data.total === 1 ? "vídeo" : "vídeos"} no período. Grupos com menos de 5 vídeos aparecem mais apagados: são
            só uma tendência.
          </p>
        </div>
        <div className="cmp-grid">
          {blocks.map(([dimension, block]) => (
            <ComparisonBlock key={dimension} label={block.label} groups={block.groups} display={displayFor(dimension)} />
          ))}
        </div>
      </section>

      <Panel title="Hipóteses para testar">
        {data.hypotheses.length === 0 ? (
          <p className="empty-inline">Ainda não há amostra para sugerir hipóteses. Elas aparecem quando dois grupos da mesma comparação têm pelo menos 5 vídeos cada e uma diferença clara entre eles.</p>
        ) : (
          <ul className="list">
            {data.hypotheses.map((h, i) => (
              <li key={i} className="stack-sm">
                <p>{h.text}</p>
                <p className="small muted">{h.caveat}</p>
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel title="Seus vídeos publicados" actions={<span className="small muted">{data.rows.length === 1 ? "1 vídeo" : `${fmtNumber(data.rows.length)} vídeos`}, do mais visto para o menos visto</span>} flush>
        <VideosTable rows={data.rows} platformName={platformName} />
      </Panel>
    </>
  );
}

/** `embedded`: dentro da página Desempenho, sem o cabeçalho próprio. */
export function MetricsPage({ embedded = false }: { embedded?: boolean } = {}) {
  const busy = useBusy();
  const [projects, setProjects] = useState<Project[]>([]);
  const [hasAccount, setHasAccount] = useState<boolean | null>(null);
  const [projectId, setProjectId] = useState<number | null>(null);
  const [days, setDays] = useState(180);
  const metrics = usePolling(() => api.metrics({ project_id: projectId, days }), [projectId, days]);
  const data = metrics.data;
  const noData = data != null && data.total === 0;

  useEffect(() => {
    let cancelled = false;
    api.projects().then(
      (list) => !cancelled && setProjects(list),
      () => undefined,
    );
    // sem conta conectada não há o que coletar: "Coletar agora" fica discreto
    api.accounts().then(
      (r) => !cancelled && setHasAccount(r.accounts.some((a) => a.status === "connected")),
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="stack-lg">
      {embedded ? null : <PageHeader
        title="Métricas"
        description="Desempenho dos cortes publicados pelas suas contas, comparado por característica."
        help={
          <>
            <p>Desempenho dos seus próprios vídeos publicados pelas contas conectadas, com comparações por característica do corte.</p>
            <p>
              As métricas aparecem depois que um corte é publicado por uma conta conectada (YouTube, Instagram ou TikTok). A coleta roda sozinha a cada poucas horas, ou use Coletar agora.
              Postagens manuais e envios à caixa de entrada do TikTok não têm métricas, porque o Clipador não recebe o identificador do post.
            </p>
          </>
        }
        actions={
          <Button
            variant={hasAccount === false ? "ghost" : "default"}
            icon="refresh"
            busy={busy.is("collect")}
            onClick={() => busy.run("collect", () => api.collectMetrics(), "Coleta colocada na fila.").then((r) => r && window.setTimeout(() => void metrics.reload(), 4000))}
          >
            Coletar agora
          </Button>
        }
      />}

      {data && data.total > 0 && (
        <Notice tone="info" title="Como ler estes números" collapsible storageKey="metricas-como-ler">
          {data.disclaimer}
        </Notice>
      )}

      <div className={`filters metrics-filters ${noData ? "is-idle" : ""}`}>
        <Field label="Projeto">
          <Select value={projectId == null ? "" : String(projectId)} onChange={(v) => setProjectId(v ? Number(v) : null)}>
            <option value="">Todos os projetos</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Período">
          <Select value={String(days)} onChange={(v) => setDays(Number(v))} options={PERIODS} />
        </Field>
      </div>

      {metrics.loading && !data ? (
        <Skeleton variant="stats" />
      ) : !data ? (
        <LoadError message={metrics.error ?? "Métricas indisponíveis."} onRetry={metrics.reload} />
      ) : data.total === 0 ? (
        <Empty
          title="Ainda não há métricas neste período"
          icon="chart"
          action={
            <>
              <ButtonLink to="/contas" variant="primary">
                Conectar uma conta
              </ButtonLink>
              <ButtonLink to="/publicacoes">Ver publicações</ButtonLink>
            </>
          }
        >
          As métricas aparecem depois que um corte é publicado por uma conta conectada.
        </Empty>
      ) : (
        <MetricsBody data={data} />
      )}
    </div>
  );
}
