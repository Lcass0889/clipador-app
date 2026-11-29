// Histórico de publicações com as ações possíveis em cada status.
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, media, type Publication } from "../api";
import { Icon } from "../components/Icon";
import { PublicationActions, PublicationDialog, PublishDialog } from "../components/publication";
import { PlatformName, PubStatusBadge } from "../components/status";
import { Button, Empty, LoadError, PageHeader, Panel, Segmented, Skeleton, Thumb } from "../components/ui";
import { fmtCompact, fmtDateTime, fmtRelativeAfterVerb } from "../format";
import { usePolling } from "../hooks/usePolling";

type Filter = "all" | "attention" | "scheduled" | "published" | "cancelled";
const FILTERS: { id: Filter; label: string; status: string }[] = [
  { id: "all", label: "Todas", status: "" },
  { id: "attention", label: "Precisa de você", status: "needs_action,failed,sent_to_inbox,ready_manual,pending_approval" },
  { id: "scheduled", label: "Agendadas", status: "scheduled,queued,publishing" },
  { id: "published", label: "Publicadas", status: "published" },
  { id: "cancelled", label: "Canceladas", status: "cancelled" },
];
const EMPTY_TEXT: Record<Filter, { title: string; text: string }> = {
  all: {
    title: "Nenhuma publicação ainda",
    text: "Aprove um corte e ele aparece aqui com o dia e a hora em que vai ao ar nas contas conectadas. Também dá para criar uma publicação por aqui.",
  },
  attention: { title: "Nada esperando por você", text: "Falhas, aprovações pendentes, envios à caixa de entrada do TikTok e pacotes manuais aparecem aqui." },
  scheduled: { title: "Nenhuma publicação agendada", text: "Agende um corte renderizado em “Nova publicação” ou pelo calendário." },
  published: { title: "Nenhuma publicação concluída", text: "As publicações confirmadas pela plataforma, ou marcadas por você como postadas, aparecem aqui." },
  cancelled: { title: "Nenhuma publicação cancelada", text: "Publicações canceladas ficam guardadas aqui só para consulta." },
};
// mesmos status em que o backend aceita edição (PATCH /api/publications/{id})
const EDITABLE: Publication["status"][] = ["scheduled", "pending_approval", "failed", "needs_action", "ready_manual"];

function When({ pub }: { pub: Publication }) {
  if (!pub.scheduled_at && !pub.published_at) return <span>Sem data</span>;
  return (
    <>
      {pub.published_at && (
        <span>
          {pub.status === "sent_to_inbox" ? "Enviado em " : "Publicado em "}
          <span className="mono nowrap">{fmtDateTime(pub.published_at)}</span>
        </span>
      )}
      {pub.scheduled_at && (
        <span>
          {pub.mode === "manual" ? "Planejado para " : "Agendado para "}
          <span className="mono nowrap">{fmtDateTime(pub.scheduled_at)}</span>
        </span>
      )}
    </>
  );
}

function MetricsLine({ pub }: { pub: Publication }) {
  const m = pub.metrics;
  if (!m) return null;
  const rows: [string, number | null][] = [
    ["visualizações", m.views],
    ["curtidas", m.likes],
    ["comentários", m.comments],
    ["compartilhamentos", m.shares],
  ];
  return (
    <div className="meta-line pub-metrics">
      {rows
        .filter(([, value]) => value != null)
        .map(([label, value]) => (
          <span key={label} className="nowrap">
            <span className="mono pub-metric-value">{fmtCompact(value)}</span> {label}
          </span>
        ))}
      <span>coletadas {fmtRelativeAfterVerb(m.collected_at)}</span>
    </div>
  );
}

const countFor = (list: Publication[] | null, f: Filter): number | undefined => {
  if (!list) return undefined;
  const status = FILTERS.find((x) => x.id === f)?.status ?? "";
  if (!status) return list.length;
  const wanted = status.split(",");
  return list.filter((p) => wanted.includes(p.status)).length;
};

export function PublicationsPage() {
  const [filter, setFilter] = useState<Filter>("all");
  const [openId, setOpenId] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const status = FILTERS.find((f) => f.id === filter)?.status ?? "";

  const pubs = usePolling(() => api.publications({ status: status || undefined, limit: 300 }), [status], {
    active: (list) => list.some((p) => p.status === "queued" || p.status === "publishing"),
  });
  // contagem de cada filtro: com "Todas" aberta a própria lista serve; nos outros filtros, uma consulta sem filtro
  const everything = usePolling(() => api.publications({ limit: 300 }), [], { enabled: filter !== "all" });
  const countSource = filter === "all" ? pubs.data : everything.data;
  // guarda a última contagem conhecida: ao trocar de filtro os números não somem enquanto a consulta volta
  const [counts, setCounts] = useState<Partial<Record<Filter, number>>>({});
  useEffect(() => {
    if (countSource) setCounts(Object.fromEntries(FILTERS.map((f) => [f.id, countFor(countSource, f.id)])));
  }, [countSource]);
  const rows = pubs.data ?? [];
  const reload = () => {
    void pubs.reload();
    if (filter !== "all") void everything.reload();
  };
  const open = openId != null ? (rows.find((p) => p.id === openId) ?? null) : null;
  const emptyWithCta = Boolean(pubs.data) && rows.length === 0 && (filter === "all" || filter === "scheduled");

  return (
    <div className="stack-lg">
      <PageHeader
        title="Publicações"
        description="Tudo o que foi agendado, enviado ou preparado para postagem manual."
        help={
          <>
            <p>
              Tudo o que foi agendado, enviado ou preparado para postagem manual. Uma publicação só aparece como publicada depois da confirmação da plataforma, ou quando você mesmo marca
              como postada.
            </p>
            <p>Ao aprovar um corte, ele entra na fila de cada conta conectada com postagem automática, no próximo horário livre, e aparece aqui com o dia e a hora em que vai ao ar; depois de postado, mostra quando foi e o link. Também dá para criar uma publicação por aqui. Sem conta conectada, dá para exportar o pacote e postar manualmente.</p>
          </>
        }
        actions={
          <Button variant={emptyWithCta ? "default" : "primary"} icon="plus" onClick={() => setCreating(true)}>
            Nova publicação
          </Button>
        }
      />

      <div className="pub-list">
        <div className="pub-filters">
          <Segmented
            label="Filtrar publicações por status"
            options={FILTERS.map((f) => ({ value: f.id, label: f.label, count: counts[f.id] }))}
            value={filter}
            onChange={setFilter}
          />
        </div>
        {pubs.loading && !pubs.data ? (
          <Skeleton variant="rows" count={4} />
        ) : pubs.error && !pubs.data ? (
          <LoadError message={pubs.error} onRetry={reload} />
        ) : rows.length === 0 ? (
          <Empty
            icon="send"
            title={EMPTY_TEXT[filter].title}
            action={
              filter === "all" || filter === "scheduled" ? (
                <Button variant="primary" icon="plus" onClick={() => setCreating(true)}>
                  Nova publicação
                </Button>
              ) : undefined
            }
          >
            {EMPTY_TEXT[filter].text}
          </Empty>
        ) : (
          <Panel flush>
            <ul className="pub-rows" aria-label="Publicações">
              {rows.map((pub) => (
                <li key={pub.id} className="pub-row">
                  <div className="pub-thumb">
                    <Thumb src={pub.clip_has_cover ? media.clipCover(pub.clip_id) : null} alt="" ratio="9 / 16" />
                  </div>
                  <div className="pub-main">
                    <Link to={`/clips/${pub.clip_id}`} className="pub-title clamp-1" title={pub.clip_title || undefined}>
                      {pub.clip_title || `Corte ${pub.clip_id}`}
                    </Link>
                    <div className="meta-line">
                      <PlatformName platform={pub.platform} name={pub.platform_name} />
                      <span className="break">{pub.mode === "manual" ? "Postagem manual" : pub.account_label || "Conta desconectada"}</span>
                      <When pub={pub} />
                      {pub.attempts > 1 && <span className="mono">{pub.attempts} tentativas</span>}
                      {pub.external_url && (
                        <a href={pub.external_url} target="_blank" rel="noreferrer" className="pub-link">
                          <Icon name="external" size={12} />
                          Abrir post
                        </a>
                      )}
                    </div>
                    {pub.detail && (
                      <p className="pub-detail clamp-1" title={pub.detail}>
                        {pub.detail}
                      </p>
                    )}
                    {pub.last_error && (
                      <p className="pub-error clamp-1" title={pub.last_error}>
                        {pub.last_error}
                      </p>
                    )}
                    <MetricsLine pub={pub} />
                  </div>
                  <div className="pub-state">
                    <PubStatusBadge status={pub.status} />
                  </div>
                  <div className="pub-row-actions">
                    <PublicationActions pub={pub} quiet onChanged={reload} onEdit={() => setOpenId(pub.id)} />
                    {!EDITABLE.includes(pub.status) && (
                      <Button size="sm" variant="ghost" icon="eye" onClick={() => setOpenId(pub.id)}>
                        Detalhes
                      </Button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </Panel>
        )}
        {rows.length >= 300 && <p className="small muted">Mostrando as 300 publicações mais recentes deste filtro.</p>}
      </div>

      {open && (
        <PublicationDialog
          pub={open}
          onClose={() => setOpenId(null)}
          onChanged={() => {
            setOpenId(null);
            reload();
          }}
        />
      )}
      {creating && (
        <PublishDialog
          onClose={() => setCreating(false)}
          onCreated={() => {
            setCreating(false);
            reload();
          }}
        />
      )}
    </div>
  );
}
