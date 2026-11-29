// Calendário de publicações: visão de mês e de semana, no fuso horário escolhido.
import { useEffect, useMemo, useState } from "react";
import { api, type Publication } from "../api";
import { PublicationDialog, PublishDialog } from "../components/publication";
import { PlatformName, PubStatusBadge } from "../components/status";
import { Icon } from "../components/Icon";
import { Button, Checkbox, Help, IconButton, LoadError, PageHeader, PlatformDot, Segmented, Select } from "../components/ui";
import { PUB_STATUS, browserTz, fmtTime, pad2, tzLabel, tzParts, ymd, ymdInTz, zonedToUtc } from "../format";
import { useMeta } from "../hooks/context";
import { usePolling } from "../hooks/usePolling";

type View = "month" | "week";
/** Data de calendário (sem horário), sempre interpretada no fuso escolhido. */
interface Civil {
  y: number;
  m: number;
  d: number;
}

const WEEKDAYS = ["Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb"];
const MONTH_LIMIT = 4; // itens visíveis por dia na visão de mês (telas largas)

const carrier = (c: Civil) => new Date(Date.UTC(c.y, c.m - 1, c.d));
const fromCarrier = (dt: Date): Civil => ({ y: dt.getUTCFullYear(), m: dt.getUTCMonth() + 1, d: dt.getUTCDate() });
const addDays = (c: Civil, n: number): Civil => {
  const dt = carrier(c);
  dt.setUTCDate(dt.getUTCDate() + n);
  return fromCarrier(dt);
};
const weekday = (c: Civil) => carrier(c).getUTCDay();
const keyOf = (c: Civil) => ymd(c.y, c.m, c.d);
const isoSeconds = (d: Date) => d.toISOString().replace(/\.\d{3}Z$/, "Z");
const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

const monthName = (c: Civil) => new Intl.DateTimeFormat("pt-BR", { month: "long", timeZone: "UTC" }).format(carrier(c));
const dayLabel = (c: Civil) => new Intl.DateTimeFormat("pt-BR", { weekday: "short", day: "2-digit", month: "2-digit", timeZone: "UTC" }).format(carrier(c)).replace(".", "");
const longLabel = (c: Civil) => new Intl.DateTimeFormat("pt-BR", { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" }).format(carrier(c));

function safeTz(tz: string): string {
  try {
    new Intl.DateTimeFormat("pt-BR", { timeZone: tz });
    return tz;
  } catch {
    return browserTz();
  }
}

function visibleDays(view: View, focus: Civil): Civil[] {
  if (view === "week") {
    const start = addDays(focus, -weekday(focus));
    return Array.from({ length: 7 }, (_, i) => addDays(start, i));
  }
  const first: Civil = { y: focus.y, m: focus.m, d: 1 };
  const lead = weekday(first);
  const daysInMonth = new Date(Date.UTC(focus.y, focus.m, 0)).getUTCDate();
  const weeks = Math.ceil((lead + daysInMonth) / 7);
  const start = addDays(first, -lead);
  return Array.from({ length: weeks * 7 }, (_, i) => addDays(start, i));
}

function periodTitle(view: View, focus: Civil, days: Civil[]): string {
  if (view === "month") return capitalize(`${monthName(focus)} de ${focus.y}`);
  const a = days[0];
  const b = days[days.length - 1];
  if (a.m === b.m) return `${a.d} a ${b.d} de ${monthName(b)} de ${b.y}`;
  if (a.y === b.y) return `${a.d} de ${monthName(a)} a ${b.d} de ${monthName(b)} de ${b.y}`;
  return `${a.d} de ${monthName(a)} de ${a.y} a ${b.d} de ${monthName(b)} de ${b.y}`;
}

function CalendarItem({ pub, tz, detailed, onOpen }: { pub: Publication; tz: string; detailed: boolean; onOpen: () => void }) {
  const status = PUB_STATUS[pub.status] ?? { label: pub.status, tone: "neutral" as const };
  const title = pub.clip_title || `Corte ${pub.clip_id}`;
  const hint = `${fmtTime(pub.scheduled_at, tz)}, ${pub.platform_name}${pub.account_label ? ` (${pub.account_label})` : ""}: ${title}. ${status.label}`;
  if (detailed) {
    return (
      <button type="button" className={`cal-entry ${pub.status === "cancelled" ? "is-cancelled" : ""}`} data-platform={pub.platform} onClick={onOpen}>
        <span className="row-between">
          <span className="mono strong">{fmtTime(pub.scheduled_at, tz)}</span>
          <span className="small muted">{pub.mode === "manual" ? "manual" : pub.account_label}</span>
        </span>
        <span className="cal-entry-title">{title}</span>
        <PlatformName platform={pub.platform} name={pub.platform_name} />
        <span>
          <PubStatusBadge status={pub.status} />
        </span>
      </button>
    );
  }
  return (
    <button type="button" className={`cal-item ${pub.status === "cancelled" ? "is-cancelled" : ""}`} data-platform={pub.platform} title={hint} onClick={onOpen}>
      <PlatformDot platform={pub.platform} />
      <span className="mono cal-item-time">{fmtTime(pub.scheduled_at, tz)}</span>
      <span className="cal-item-title">{title}</span>
      <span className={`cal-status tone-${status.tone}`} aria-hidden="true" />
      <span className="sr-only">
        {pub.platform_name}. {status.label}
      </span>
    </button>
  );
}

export function CalendarPage() {
  const meta = useMeta();
  const [view, setView] = useState<View>("month");
  const [defaultTz, setDefaultTz] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const [zones, setZones] = useState<string[]>([]);
  const [tzChoice, setTzChoice] = useState<string | null>(null);
  const [anchor, setAnchor] = useState<Civil | null>(null);
  const [showCancelled, setShowCancelled] = useState(false);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [creating, setCreating] = useState<{ date?: string } | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .settings()
      .then(
        (s) => !cancelled && setDefaultTz(safeTz(s.default_timezone)),
        () => undefined,
      )
      .finally(() => !cancelled && setReady(true));
    api.accounts().then(
      (r) => !cancelled && setZones(r.timezones),
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, []);

  const tz = tzChoice ?? defaultTz ?? browserTz();
  const nowParts = tzParts(new Date(), tz);
  const today: Civil = { y: nowParts.y, m: nowParts.m, d: nowParts.d };
  const todayKey = keyOf(today);
  const focus = anchor ?? today;
  const focusKey = keyOf(focus);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const days = useMemo(() => visibleDays(view, focus), [view, focusKey]);
  const first = days[0];
  const last = days[days.length - 1];
  const startIso = isoSeconds(zonedToUtc(first.y, first.m, first.d, 0, 0, tz));
  const endIso = isoSeconds(new Date(zonedToUtc(last.y, last.m, last.d, 23, 59, tz).getTime() + 59_000));

  const pubs = usePolling(() => api.publications({ start: startIso, end: endIso, limit: 1000 }), [startIso, endIso], {
    enabled: ready,
    active: (list) => list.some((p) => p.status === "queued" || p.status === "publishing"),
  });
  const all = useMemo(() => pubs.data ?? [], [pubs.data]);
  const cancelledCount = all.filter((p) => p.status === "cancelled").length;
  const visible = useMemo(() => (showCancelled ? all : all.filter((p) => p.status !== "cancelled")), [all, showCancelled]);

  const byDay = useMemo(() => {
    const map = new Map<string, Publication[]>();
    for (const p of visible) {
      const k = ymdInTz(p.scheduled_at, tz);
      if (!k) continue;
      const list = map.get(k);
      if (list) list.push(p);
      else map.set(k, [p]);
    }
    for (const list of map.values()) list.sort((a, b) => (a.scheduled_at ?? "").localeCompare(b.scheduled_at ?? "") || a.id - b.id);
    return map;
  }, [visible, tz]);

  const zoneOptions = useMemo(() => {
    const set = new Set<string>([...zones, tz, browserTz()]);
    if (defaultTz) set.add(defaultTz);
    return Array.from(set)
      .sort()
      .map((z) => ({ value: z, label: tzLabel(z) + (z === defaultTz ? " (padrão)" : "") }));
  }, [zones, tz, defaultTz]);

  const shift = (dir: -1 | 1) => {
    setAnchor(view === "week" ? addDays(focus, 7 * dir) : fromCarrier(new Date(Date.UTC(focus.y, focus.m - 1 + dir, 1))));
  };
  const selected = selectedId != null ? (all.find((p) => p.id === selectedId) ?? null) : null;
  const reload = pubs.reload;
  const waiting = !ready || (pubs.loading && !pubs.data);
  const unit = view === "week" ? "semana" : "mês";
  // a grade do mês também mostra dias dos meses vizinhos; a contagem considera só o período do título
  const inPeriod = view === "week" ? visible : visible.filter((p) => ymdInTz(p.scheduled_at, tz).slice(0, 7) === focusKey.slice(0, 7));
  const todayInPeriod = days.some((d) => keyOf(d) === todayKey && (view === "week" || d.m === focus.m));
  const gridClass = [view === "week" ? "cal-grid cal-week" : "cal-grid cal-month", inPeriod.length === 0 && !todayInPeriod ? "is-blank" : ""].filter(Boolean).join(" ");

  const emptyPeriod = !waiting && !pubs.error && inPeriod.length === 0;

  return (
    <div className="stack">
      <PageHeader
        title="Calendário"
        description="Publicações agendadas, enviadas e planejadas para postagem manual."
        help={
          <>
            <p>Publicações agendadas, enviadas e planejadas para postagem manual. Os horários aparecem no fuso escolhido na barra do calendário.</p>
            <p>
              Para agendar, use “Nova publicação” ou o “+” de um dia e escolha um corte renderizado. Cortes aprovados também entram aqui sozinhos quando a conta está com a publicação
              automática ligada em Contas. Publicações sem data marcada ficam só em Publicações.
            </p>
          </>
        }
        actions={
          <Button variant="primary" icon="plus" onClick={() => setCreating({})}>
            Nova publicação
          </Button>
        }
      />

      <div className="cal-bar">
        <div className="cal-stepper" role="group" aria-label="Navegar no calendário">
          <IconButton icon="chevron-left" label={view === "week" ? "Semana anterior" : "Mês anterior"} onClick={() => shift(-1)} />
          <Button size="sm" onClick={() => setAnchor(null)} disabled={todayInPeriod}>
            Hoje
          </Button>
          <IconButton icon="chevron-right" label={view === "week" ? "Próxima semana" : "Próximo mês"} onClick={() => shift(1)} />
        </div>
        <h2 className="cal-title" aria-live="polite">
          {periodTitle(view, focus, days)}
        </h2>
        {waiting && (
          <span className="small muted" role="status">
            Carregando…
          </span>
        )}
        <span className="grow" />
        <div className="cal-legend" aria-label="Plataformas">
          {Object.entries(meta.platforms).map(([key, name]) => (
            <PlatformName key={key} platform={key} name={name} />
          ))}
        </div>
        {cancelledCount > 0 && <Checkbox label={`Mostrar canceladas (${cancelledCount})`} checked={showCancelled} onChange={setShowCancelled} />}
        <Segmented
          label="Visão do calendário"
          value={view}
          onChange={setView}
          options={[
            { value: "month", label: "Mês" },
            { value: "week", label: "Semana" },
          ]}
        />
        <span className="input-affix cal-tz" title={`Fuso horário: ${tzLabel(tz)}`}>
          <Icon name="clock" size={14} className="input-prefix" />
          <Select aria-label="Fuso horário" value={tz} onChange={setTzChoice} options={zoneOptions} />
        </span>
      </div>

      {pubs.error && !pubs.data && <LoadError message={pubs.error} onRetry={reload} />}

      <div className={gridClass}>
        {WEEKDAYS.map((name) => (
          <div key={name} className="cal-weekday" aria-hidden="true">
            {name}
          </div>
        ))}
        {days.map((day) => {
          const k = keyOf(day);
          const items = byDay.get(k) ?? [];
          const cls = ["cal-day", view === "month" && day.m !== focus.m ? "is-outside" : "", k === todayKey ? "is-today" : "", items.length === 0 ? "is-empty" : ""]
            .filter(Boolean)
            .join(" ");
          return (
            <section key={k} className={cls} aria-label={longLabel(day)}>
              <header className="cal-dayhead">
                <span className="cal-daynum num">{day.d}</span>
                <span className="cal-daylabel">
                  {dayLabel(day)}
                  {k === todayKey && <span className="cal-today-tag">hoje</span>}
                </span>
                {k >= todayKey && (
                  <IconButton icon="plus" className="cal-add" label={`Nova publicação em ${pad2(day.d)}/${pad2(day.m)}`} onClick={() => setCreating({ date: k })} />
                )}
              </header>
              {items.length > 0 ? (
                <div className="cal-items">
                  {items.map((p) => (
                    <CalendarItem key={p.id} pub={p} tz={tz} detailed={view === "week"} onOpen={() => setSelectedId(p.id)} />
                  ))}
                </div>
              ) : (
                <p className="cal-none small muted">Nada neste dia</p>
              )}
              {view === "month" && items.length > MONTH_LIMIT && (
                <button
                  type="button"
                  className="link-btn small cal-more"
                  onClick={() => {
                    setAnchor(day);
                    setView("week");
                  }}
                >
                  mais {items.length - MONTH_LIMIT} na semana
                </button>
              )}
            </section>
          );
        })}
      </div>
      <div className="cal-foot">
        {emptyPeriod ? (
          <Help>
            {view === "week" ? "Nenhuma publicação nesta semana." : "Nenhuma publicação neste mês."} Para agendar, use “Nova publicação” ou o “+” de um dia. Publicações sem data
            marcada ficam só em Publicações.
          </Help>
        ) : (
          <p className="small muted">
            <span className="mono">{inPeriod.length}</span> {inPeriod.length === 1 ? "publicação" : "publicações"} {view === "week" ? "nesta" : "neste"} {unit}. Publicações sem data
            marcada ficam só em Publicações.
          </p>
        )}
      </div>

      {selected && (
        <PublicationDialog
          pub={selected}
          tz={tz}
          onClose={() => setSelectedId(null)}
          onChanged={() => {
            setSelectedId(null);
            void reload();
          }}
        />
      )}
      {creating && (
        <PublishDialog
          initialDate={creating.date}
          onClose={() => setCreating(null)}
          onCreated={() => {
            setCreating(null);
            void reload();
          }}
        />
      )}
    </div>
  );
}
