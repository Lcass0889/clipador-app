// Notificações: avisos do processamento e das publicações. Clicar abre a tela relacionada.
import { Fragment, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { api, type Notification } from "../api";
import { Icon, type IconName } from "../components/Icon";
import { Badge, Button, Empty, LoadError, PageHeader, Panel, Segmented, Skeleton } from "../components/ui";
import { fmtDateTime, fmtRelative } from "../format";
import { useBusy } from "../hooks/useBusy";
import { usePolling } from "../hooks/usePolling";

// "action" espera você (âmbar); "warning" vem de falhas (vermelho); "info" é neutro
const LEVELS: Record<Notification["level"], { label: string; icon: IconName; badge: boolean }> = {
  info: { label: "Informação", icon: "info", badge: false },
  warning: { label: "Aviso", icon: "alert", badge: false },
  action: { label: "Precisa de você", icon: "bell", badge: true },
};

type DayGroup = "today" | "yesterday" | "older";
const DAY_LABEL: Record<DayGroup, string> = { today: "Hoje", yesterday: "Ontem", older: "Anteriores" };

function dayGroup(value: string | null | undefined, today: Date): DayGroup {
  const d = value ? new Date(value) : null;
  if (!d || Number.isNaN(d.getTime())) return "older";
  const day = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  if (day >= start) return "today";
  if (day >= start - 86400000) return "yesterday";
  return "older";
}

/** Transforma endereços http(s) do texto em links clicáveis. */
function linkify(text: string): ReactNode {
  const parts = text.split(/(https?:\/\/[^\s]+)/g);
  return parts.map((part, i) =>
    /^https?:\/\//.test(part) ? (
      <a key={i} href={part} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>
        {part}
      </a>
    ) : (
      <Fragment key={i}>{part}</Fragment>
    ),
  );
}

export function NotificationsPage() {
  const navigate = useNavigate();
  const busy = useBusy();
  const [filter, setFilter] = useState<"all" | "unread">("all");
  const list = usePolling(() => api.notifications({ limit: 100 }), []);
  const items = list.data ?? [];
  const unread = items.filter((n) => !n.read);
  const shown = filter === "unread" ? unread : items;
  const { reload, setData } = list;

  const markLocal = (id: number) => setData((prev) => (prev ? prev.map((n) => (n.id === id ? { ...n, read: true } : n)) : prev));
  const markRead = (n: Notification) =>
    busy.run(`read-${n.id}`, async () => {
      await api.readNotification(n.id);
      markLocal(n.id);
    });
  const open = (n: Notification) => {
    if (!n.read) {
      markLocal(n.id);
      api.readNotification(n.id).catch(() => undefined);
    }
    if (n.link.startsWith("/")) navigate(n.link);
  };
  const markAll = () =>
    busy
      .run("all", () => api.readAllNotifications(), "Todas as notificações foram marcadas como lidas.")
      .then(() => reload());

  const today = new Date();
  const groups = new Map<DayGroup, Notification[]>();
  for (const n of shown) {
    const g = dayGroup(n.created_at, today);
    groups.set(g, [...(groups.get(g) ?? []), n]);
  }
  const order: DayGroup[] = ["today", "yesterday", "older"];

  const row = (n: Notification) => {
    const level = LEVELS[n.level] ?? LEVELS.info;
    const clickable = n.link.startsWith("/");
    const body = (
      <>
        <span className="notif-head">
          <span className="notif-title break">{n.title}</span>
          {level.badge ? <Badge tone="warn">{level.label}</Badge> : <span className="sr-only">{level.label}.</span>}
        </span>
        {n.body && <span className="notif-body break">{linkify(n.body)}</span>}
        <span className="notif-when" title={fmtDateTime(n.created_at)}>
          {fmtRelative(n.created_at)}
        </span>
      </>
    );
    return (
      <li key={n.id} className={`notif notif-${n.level} ${n.read ? "" : "is-unread"}`}>
        <span className="notif-mark" aria-hidden="true" />
        <Icon name={level.icon} size={16} className="notif-icon" />
        {clickable ? (
          <div
            className="notif-main is-link"
            role="link"
            tabIndex={0}
            onClick={() => open(n)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && e.target === e.currentTarget) open(n);
            }}
          >
            {!n.read && <span className="sr-only">Não lida. </span>}
            {body}
          </div>
        ) : (
          <div className="notif-main">
            {!n.read && <span className="sr-only">Não lida. </span>}
            {body}
          </div>
        )}
        <div className="notif-actions">
          {clickable && (
            <Button size="sm" onClick={() => open(n)}>
              Revisar
            </Button>
          )}
          {!n.read && (
            <Button size="sm" variant="ghost" busy={busy.is(`read-${n.id}`)} onClick={() => markRead(n)}>
              Marcar como lida
            </Button>
          )}
        </div>
      </li>
    );
  };

  return (
    <div className="stack-lg">
      <PageHeader
        title="Notificações"
        description="Avisos sobre processamento, renderização, contas e publicações."
        help="Avisos sobre processamento, renderização, contas e publicações. Os que pedem uma ação sua aparecem como “Precisa de você”. Clique em um aviso para abrir a tela relacionada."
        actions={
          <Button icon="check" busy={busy.is("all")} disabled={unread.length === 0} onClick={markAll}>
            Marcar todas como lidas
          </Button>
        }
      />

      <div className="list-page stack">
        <div className="notif-filters">
          <Segmented
            label="Filtrar notificações"
            value={filter}
            onChange={setFilter}
            options={[
              { value: "all", label: "Todas", count: list.data ? items.length : undefined },
              { value: "unread", label: "Não lidas", count: list.data ? unread.length : undefined },
            ]}
          />
        </div>

        {list.loading && !list.data ? (
          <Skeleton variant="rows" count={4} />
        ) : list.error && !list.data ? (
          <LoadError message={list.error} onRetry={reload} />
        ) : shown.length === 0 ? (
          <Empty icon="bell" title={filter === "unread" ? "Nenhuma notificação por ler" : "Nenhuma notificação ainda"}>
            {filter === "unread"
              ? "Você está em dia. Avisos novos aparecem aqui e no contador do menu."
              : "Quando um vídeo terminar de processar, um corte ficar pronto para revisão ou uma publicação precisar de você, o aviso aparece aqui."}
          </Empty>
        ) : (
          <Panel flush className="notif-panel">
            {order
              .filter((g) => groups.has(g))
              .map((g) => (
                <section key={g} className="notif-group" aria-label={DAY_LABEL[g]}>
                  <h3 className="list-group-head">{DAY_LABEL[g]}</h3>
                  <ul className="notif-list">{groups.get(g)!.map(row)}</ul>
                </section>
              ))}
          </Panel>
        )}
        {items.length >= 100 && <p className="small muted notif-foot">Mostrando as 100 notificações mais recentes.</p>}
      </div>
    </div>
  );
}
