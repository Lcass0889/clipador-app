// Desempenho: quantas visualizações cada corte teve em cada rede, o total por rede e a evolução por dia.
// Os números vêm das coletas automáticas (a cada hora) das contas conectadas; nada aqui é estimado.
import { Fragment, useState } from "react";
import { Link } from "react-router-dom";
import { api, media, type DashPlatform, type DashPlatformCell, type DashVideo, type PerformanceDashboard, type PlatformKey } from "../api";
import { Icon } from "../components/Icon";
import { LineChart, type ChartSeries } from "../components/LineChart";
import { Button, ButtonLink, Empty, LoadError, PageHeader, Panel, Segmented, Skeleton, Thumb } from "../components/ui";
import { fmtClock, fmtDate, fmtDayTime, fmtNumber, fmtPercent, fmtRelative, plural, toDate } from "../format";
import { useBusy } from "../hooks/useBusy";
import { usePolling } from "../hooks/usePolling";
import { MetricsPage } from "./Metrics";

const NETS: PlatformKey[] = ["youtube", "instagram", "tiktok"];
const NET_NAME: Record<PlatformKey, string> = { youtube: "YouTube", instagram: "Instagram", tiktok: "TikTok" };
const NET_COLOR: Record<PlatformKey, string> = { youtube: "var(--viz-youtube)", instagram: "var(--viz-instagram)", tiktok: "var(--viz-tiktok)" };

const PERIODS = [
  { value: "7", label: "7 dias" },
  { value: "30", label: "30 dias" },
  { value: "90", label: "90 dias" },
  { value: "365", label: "12 meses" },
] as const;
type Period = (typeof PERIODS)[number]["value"];

const dayFmt = new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "2-digit" });
const dayLong = new Intl.DateTimeFormat("pt-BR", { weekday: "short", day: "2-digit", month: "2-digit" });
const hourFmt = new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
const timeFmt = new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit" });

/** Cor de cada rede nos gráficos; o mesmo quadradinho aparece nos títulos para ligar número e linha. */
function NetLabel({ k }: { k: PlatformKey }) {
  return (
    <span className="perf-net-name">
      <span className="lc-swatch" style={{ background: NET_COLOR[k] }} aria-hidden="true" />
      {NET_NAME[k]}
    </span>
  );
}

/** Métricas extras que cada rede informa, com o nome que aparece na tela. */
function extrasOf(key: PlatformKey, extra: Record<string, unknown>): { label: string; value: string }[] {
  const n = (k: string) => (typeof extra[k] === "number" ? (extra[k] as number) : null);
  const out: { label: string; value: string }[] = [];
  const push = (label: string, v: number | null, fmt: (v: number) => string = (x) => fmtNumber(x)) => v != null && out.push({ label, value: fmt(v) });
  if (key === "youtube") {
    push("assistido em média", n("averageViewPercentage"), (v) => `${fmtNumber(v, 0)}%`);
    push("tempo médio", n("averageViewDuration"), (v) => fmtClock(v));
    push("inscritos ganhos", n("subscribersGained"));
    push("views engajadas", n("engagedViews"));
  } else if (key === "instagram") {
    push("contas alcançadas", n("reach"));
    push("salvamentos", n("saved"));
    push("tempo médio", n("ig_reels_avg_watch_time"), (v) => fmtClock(v / 1000)); // a Meta manda em ms
  }
  return out;
}

function engagement(views: number, likes: number, comments: number, shares: number) {
  return views > 0 ? (likes + comments + shares) / views : null;
}

// ---------------------------------------------------------------------------- números do topo
function Kpis({ data }: { data: PerformanceDashboard }) {
  const t = data.totals;
  const rate = engagement(t.views, t.likes, t.comments, t.shares);
  const nets = data.platforms.filter((p) => p.posts > 0).length;
  return (
    <dl className="perf-kpis">
      <div className="perf-kpi is-hero">
        <dt>visualizações</dt>
        <dd className="perf-kpi-value">{fmtNumber(t.views)}</dd>
        <dd className="perf-kpi-note">
          somando {plural(nets, "rede", "redes")}, {plural(t.videos, "corte publicado", "cortes publicados")}
        </dd>
      </div>
      <div className="perf-kpi">
        <dt>curtidas</dt>
        <dd className="perf-kpi-value">{fmtNumber(t.likes)}</dd>
      </div>
      <div className="perf-kpi">
        <dt>comentários</dt>
        <dd className="perf-kpi-value">{fmtNumber(t.comments)}</dd>
      </div>
      <div className="perf-kpi">
        <dt>compartilhamentos</dt>
        <dd className="perf-kpi-value">{fmtNumber(t.shares)}</dd>
      </div>
      <div className="perf-kpi">
        <dt>engajamento</dt>
        <dd className="perf-kpi-value">{fmtPercent(rate, 1)}</dd>
        <dd className="perf-kpi-note">curtidas, comentários e compartilhamentos por visualização</dd>
      </div>
    </dl>
  );
}

// ---------------------------------------------------------------------------- cartão de cada rede
function NetworkCard({ p, totalViews }: { p: DashPlatform; totalViews: number }) {
  const share = totalViews > 0 ? p.views / totalViews : 0;
  const extras = extrasOf(p.key, p.extra);
  return (
    <section className="perf-net" data-platform={p.key}>
      <header className="perf-net-head">
        <NetLabel k={p.key} />
        <span className="small soft truncate">{p.connected ? p.account : "não conectada"}</span>
      </header>
      {!p.connected && p.posts === 0 ? (
        <p className="small muted">
          Conecte a conta em <Link to="/contas">Contas</Link> para publicar e ver os números aqui.
        </p>
      ) : (
        <>
          <div className="perf-net-views">
            <span className="perf-net-value">{fmtNumber(p.views)}</span>
            <span className="soft">visualizações</span>
          </div>
          <div className="perf-share" role="img" aria-label={`${fmtPercent(share)} das visualizações do período`}>
            <div className="perf-share-fill" style={{ width: `${Math.max(share > 0 ? 1.5 : 0, share * 100)}%`, background: NET_COLOR[p.key] }} />
          </div>
          <p className="small soft">
            {fmtPercent(share)} do total · {plural(p.posts, "postagem", "postagens")}
          </p>
          <dl className="perf-net-grid">
            <div>
              <dt>curtidas</dt>
              <dd>{fmtNumber(p.likes)}</dd>
            </div>
            <div>
              <dt>comentários</dt>
              <dd>{fmtNumber(p.comments)}</dd>
            </div>
            <div>
              <dt>compart.</dt>
              <dd>{p.key === "youtube" && p.shares === 0 && p.with_metrics > 0 ? "—" : fmtNumber(p.shares)}</dd>
            </div>
            {extras.map((e) => (
              <div key={e.label}>
                <dt>{e.label}</dt>
                <dd>{e.value}</dd>
              </div>
            ))}
          </dl>
          {!p.connected && p.posts > 0 && (
            <p className="small perf-net-note perf-warn">
              <Icon name="alert" size={13} /> Conta desconectada: estes números pararam de atualizar. <Link to="/contas">Reconectar</Link>
            </p>
          )}
          {p.inbox > 0 && (
            <p className="small muted perf-net-note">
              <Icon name="inbox" size={13} /> {plural(p.inbox, "envio ficou", "envios ficaram")} na caixa de entrada do TikTok: o TikTok não informa os números desses envios.
            </p>
          )}
        </>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------- curva por dia
function GrowthPanel({ data }: { data: PerformanceDashboard }) {
  const [view, setView] = useState<"chart" | "table">("chart");
  const nets = NETS.filter((k) => data.platforms.find((p) => p.key === k && p.posts > 0));
  // começa um dia antes da primeira visualização, sem semanas de linha zerada antes do primeiro post
  const firstIdx = data.series.dates.findIndex((_, i) => nets.some((k) => data.series[k][i] > 0));
  const from = Math.max(0, Math.min(firstIdx < 0 ? 0 : firstIdx - 1, data.series.dates.length - 2));
  const xs = data.series.dates.map((d) => new Date(`${d}T12:00:00`).getTime()).slice(from);
  const series: ChartSeries[] = nets.map((k) => ({ key: k, label: NET_NAME[k], color: NET_COLOR[k], points: xs.map((x, i) => ({ x, y: data.series[k][from + i] })) }));
  return (
    <Panel
      title="Visualizações acumuladas por rede"
      actions={
        <Segmented
          label="Mostrar como"
          value={view}
          onChange={setView}
          options={[
            { value: "chart", label: "Gráfico" },
            { value: "table", label: "Tabela" },
          ]}
        />
      }
    >
      {view === "chart" ? (
        <LineChart
          series={series}
          formatX={(x) => dayFmt.format(new Date(x))}
          formatTipX={(x) => dayLong.format(new Date(x))}
          ariaLabel={`Visualizações acumuladas por dia: ${series.map((s) => `${s.label} ${fmtNumber(s.points[s.points.length - 1]?.y ?? 0)}`).join(", ")}`}
        />
      ) : (
        <div className="table-wrap perf-day-table">
          <table className="table">
            <thead>
              <tr>
                <th>Dia</th>
                {nets.map((k) => (
                  <th key={k} className="right">
                    {NET_NAME[k]}
                  </th>
                ))}
                <th className="right">Total</th>
              </tr>
            </thead>
            <tbody>
              {data.series.dates
                .map((d, i) => ({ d, i }))
                .reverse()
                .map(({ d, i }) => (
                  <tr key={d}>
                    <td className="mono">{dayLong.format(new Date(`${d}T12:00:00`))}</td>
                    {nets.map((k) => (
                      <td key={k} className="right mono">
                        {fmtNumber(data.series[k][i])}
                      </td>
                    ))}
                    <td className="right mono strong">{fmtNumber(nets.reduce((a, k) => a + data.series[k][i], 0))}</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

// ---------------------------------------------------------------------------- tabela dos vídeos
function CellStatus({ cell }: { cell: DashPlatformCell | undefined }) {
  if (!cell) return <span className="muted">—</span>;
  if (cell.views != null) return <span className="mono">{fmtNumber(cell.views)}</span>;
  if (cell.status === "scheduled") return <span className="small soft nowrap" title={`Agendado para ${fmtDayTime(cell.scheduled_at)}`}>agendado {hourFmt.format(toDate(cell.scheduled_at) ?? new Date())}</span>;
  if (cell.status === "queued" || cell.status === "publishing") return <span className="small soft">publicando…</span>;
  if (cell.status === "sent_to_inbox") return <span className="small muted" title="Enviado à caixa de entrada do TikTok: o TikTok não informa números">caixa de entrada</span>;
  return <span className="small muted" title="Os números chegam na próxima coleta (a cada hora)">aguardando</span>;
}

function SplitBar({ v }: { v: DashVideo }) {
  const parts = NETS.map((k) => ({ k, views: v.platforms[k]?.views ?? 0 })).filter((p) => p.views > 0);
  if (v.views <= 0 || parts.length === 0) return null;
  return (
    <div className="perf-split" role="img" aria-label={parts.map((p) => `${NET_NAME[p.k]} ${fmtPercent(p.views / v.views)}`).join(", ")}>
      {parts.map((p) => (
        <span key={p.k} style={{ width: `${(p.views / v.views) * 100}%`, background: NET_COLOR[p.k] }} />
      ))}
    </div>
  );
}

function VideoDetail({ v }: { v: DashVideo }) {
  const nets = NETS.filter((k) => v.platforms[k]);
  const series: ChartSeries[] = nets
    .filter((k) => (v.platforms[k]?.history.length ?? 0) > 0)
    .map((k) => {
      const c = v.platforms[k]!;
      const start = toDate(c.published_at)?.getTime();
      const pts = c.history.map(([at, views]) => ({ x: toDate(at)!.getTime(), y: views }));
      return { key: k, label: NET_NAME[k], color: NET_COLOR[k], points: start != null && pts.length && start < pts[0].x ? [{ x: start, y: 0 }, ...pts] : pts };
    });
  const allX = series.flatMap((s) => s.points.map((p) => p.x));
  const spanDays = allX.length ? (Math.max(...allX) - Math.min(...allX)) / 86_400_000 : 0;
  return (
    <div className="perf-detail">
      <div className="perf-detail-nets">
        {nets.map((k) => {
          const c = v.platforms[k]!;
          const extras = extrasOf(k, c.extra);
          return (
            <section key={k} className="perf-detail-net">
              <header className="perf-net-head">
                <NetLabel k={k} />
                {c.url && (
                  <a href={c.url} target="_blank" rel="noreferrer" className="small nowrap">
                    Abrir post <Icon name="external" size={12} />
                  </a>
                )}
              </header>
              {c.views == null ? (
                <p className="small soft">
                  <CellStatus cell={c} />
                </p>
              ) : (
                <dl className="perf-net-grid">
                  <div>
                    <dt>visualizações</dt>
                    <dd>{fmtNumber(c.views)}</dd>
                  </div>
                  <div>
                    <dt>curtidas</dt>
                    <dd>{fmtNumber(c.likes)}</dd>
                  </div>
                  <div>
                    <dt>comentários</dt>
                    <dd>{fmtNumber(c.comments)}</dd>
                  </div>
                  <div>
                    <dt>compart.</dt>
                    <dd>{fmtNumber(c.shares)}</dd>
                  </div>
                  <div>
                    <dt>engajamento</dt>
                    <dd>{fmtPercent(engagement(c.views, c.likes ?? 0, c.comments ?? 0, c.shares ?? 0), 1)}</dd>
                  </div>
                  {extras.map((e) => (
                    <div key={e.label}>
                      <dt>{e.label}</dt>
                      <dd>{e.value}</dd>
                    </div>
                  ))}
                </dl>
              )}
              <p className="small muted">
                {c.published_at ? `Publicado ${fmtDayTime(c.published_at)}` : c.scheduled_at ? `Agendado para ${fmtDayTime(c.scheduled_at)}` : ""}
                {c.collected_at && ` · atualizado ${fmtRelative(c.collected_at)}`}
              </p>
            </section>
          );
        })}
      </div>
      {series.some((s) => s.points.length > 1) ? (
        <div className="perf-detail-chart">
          <h3 className="small strong">Visualizações desde a publicação</h3>
          <LineChart
            series={series}
            height={200}
            formatX={(x) => (spanDays > 2 ? dayFmt : spanDays > 1 ? hourFmt : timeFmt).format(new Date(x))}
            formatTipX={(x) => hourFmt.format(new Date(x))}
            ariaLabel={`Visualizações de “${v.title}” ao longo do tempo`} />
        </div>
      ) : (
        <p className="small muted">A curva deste corte aparece depois de duas coletas (uma por hora).</p>
      )}
    </div>
  );
}

function VideosPanel({ videos }: { videos: DashVideo[] }) {
  const [sort, setSort] = useState<"views" | "recent">("views");
  const [open, setOpen] = useState<number | null>(null);
  const rows = [...videos].sort((a, b) => (sort === "views" ? b.views - a.views : (toDate(b.first_published_at)?.getTime() ?? 0) - (toDate(a.first_published_at)?.getTime() ?? 0)));
  return (
    <Panel
      title="Cada corte, rede por rede"
      flush
      actions={
        <Segmented
          label="Ordenar"
          value={sort}
          onChange={setSort}
          options={[
            { value: "views", label: "Mais vistos" },
            { value: "recent", label: "Mais recentes" },
          ]}
        />
      }
    >
      <div className="table-wrap">
        <table className="table perf-table">
          <thead>
            <tr>
              <th>Corte</th>
              {NETS.map((k) => (
                <th key={k} className="right">
                  <NetLabel k={k} />
                </th>
              ))}
              <th className="right">Total</th>
              <th className="right">Curtidas</th>
              <th className="right">Coment.</th>
              <th aria-label="Detalhes" />
            </tr>
          </thead>
          <tbody>
            {rows.map((v) => {
              const isOpen = open === v.clip_id;
              return (
                <Fragment key={v.clip_id}>
                  <tr className={`perf-row ${isOpen ? "is-open" : ""}`} onClick={() => setOpen(isOpen ? null : v.clip_id)}>
                    <td>
                      <div className="perf-clip">
                        <span className="perf-thumb">
                          <Thumb src={v.has_cover ? media.clipCover(v.clip_id, v.rendered_at) : null} alt="" ratio="9 / 16" icon="scissors" />
                        </span>
                        <span className="stack-sm">
                          <span className="strong clamp-2">{v.title}</span>
                          <span className="small soft">
                            {fmtDate(v.first_published_at)} ·{" "}
                            <Link to={`/clips/${v.clip_id}`} onClick={(e) => e.stopPropagation()}>
                              abrir no editor
                            </Link>
                          </span>
                        </span>
                      </div>
                    </td>
                    {NETS.map((k) => (
                      <td key={k} className="right">
                        <CellStatus cell={v.platforms[k]} />
                      </td>
                    ))}
                    <td className="right">
                      <div className="perf-total">
                        <span className="mono strong">{fmtNumber(v.views)}</span>
                        <SplitBar v={v} />
                      </div>
                    </td>
                    <td className="right mono">{fmtNumber(v.likes)}</td>
                    <td className="right mono">{fmtNumber(v.comments)}</td>
                    <td className="right">
                      <button type="button" className="icon-btn perf-expand" aria-expanded={isOpen} aria-label={isOpen ? "Fechar detalhes" : "Ver detalhes"} onClick={(e) => (e.stopPropagation(), setOpen(isOpen ? null : v.clip_id))}>
                        <Icon name="chevron-left" size={14} />
                      </button>
                    </td>
                  </tr>
                  {isOpen && (
                    <tr className="perf-detail-row">
                      <td colSpan={NETS.length + 5}>
                        <VideoDetail v={v} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------------------- página
function Overview({ data }: { data: PerformanceDashboard }) {
  if (data.totals.posts === 0) {
    return (
      <>
        <Empty title="Nenhum corte publicado neste período" icon="chart" action={<ButtonLink to="/calendario">Ver o calendário</ButtonLink>}>
          {data.next_post_at
            ? `O próximo sai ${fmtDayTime(data.next_post_at)} (${plural(data.totals.scheduled, "postagem agendada", "postagens agendadas")}). Os números aparecem aqui até 1 hora depois da publicação.`
            : "Quando um corte aprovado for publicado pelas contas conectadas, as visualizações de cada rede aparecem aqui."}
        </Empty>
        <div className="perf-nets">
          {data.platforms.map((p) => (
            <NetworkCard key={p.key} p={p} totalViews={0} />
          ))}
        </div>
      </>
    );
  }
  return (
    <>
      <Kpis data={data} />
      <div className="perf-nets">
        {data.platforms.map((p) => (
          <NetworkCard key={p.key} p={p} totalViews={data.totals.views} />
        ))}
      </div>
      <GrowthPanel data={data} />
      <VideosPanel videos={data.videos} />
    </>
  );
}

export function PerformancePage() {
  const busy = useBusy();
  const [tab, setTab] = useState<"overview" | "compare">("overview");
  const [days, setDays] = useState<Period>("30");
  const dash = usePolling(() => api.performance(Number(days)), [days]);
  const data = dash.data;

  return (
    <div className="stack-lg">
      <PageHeader
        title="Desempenho"
        description="Visualizações, curtidas e comentários de cada corte publicado, separados por rede."
        help={
          <>
            <p>Os números vêm das próprias plataformas, pelas contas conectadas em Contas. O Clipador coleta sozinho a cada hora; use Atualizar números para coletar agora.</p>
            <p>O YouTube libera tempo assistido e inscritos ganhos com 2 a 3 dias de atraso. Envios para a caixa de entrada do TikTok não têm números, porque o TikTok não informa qual post foi criado.</p>
          </>
        }
        actions={
          <Button
            icon="refresh"
            busy={busy.is("collect")}
            onClick={() => busy.run("collect", () => api.collectMetrics(), "Coletando os números das redes.").then((r) => r && window.setTimeout(() => void dash.reload(), 5000))}
          >
            Atualizar números
          </Button>
        }
      />

      <div className="perf-bar">
        <Segmented
          label="Seção"
          value={tab}
          onChange={setTab}
          options={[
            { value: "overview", label: "Visão geral" },
            { value: "compare", label: "Comparar características" },
          ]}
        />
        {tab === "overview" && (
          <>
            <Segmented label="Período" value={days} onChange={setDays} options={PERIODS.map((p) => ({ value: p.value, label: p.label }))} />
            {data && (
              <span className="small soft perf-fresh">
                {data.updated_at ? `Atualizado ${fmtRelative(data.updated_at)} · nova coleta a cada hora` : "Coleta automática a cada hora"}
                {data.next_post_at && ` · próxima postagem ${fmtDayTime(data.next_post_at)}`}
              </span>
            )}
          </>
        )}
      </div>

      {tab === "compare" ? (
        <MetricsPage embedded />
      ) : dash.loading && !data ? (
        <Skeleton variant="stats" />
      ) : !data ? (
        <LoadError message={dash.error ?? "Números indisponíveis."} onRetry={dash.reload} />
      ) : (
        <Overview data={data} />
      )}
    </div>
  );
}

