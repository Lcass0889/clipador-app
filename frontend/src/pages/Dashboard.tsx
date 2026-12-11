import { Link } from "react-router-dom";
import { api, media, type AiStatus, type Clip, type Dashboard, type Story } from "../api";
import { AiSpend } from "../components/AiTools";
import { useConfirm } from "../components/Feedback";
import { Icon, type IconName } from "../components/Icon";
import { PublicationActions } from "../components/publication";
import { JobList, PlatformName, PubStatusBadge } from "../components/status";
import { OpenReadyFolder } from "../components/OpenReadyFolder";
import { ButtonLink, Empty, LoadError, Meter, Notice, PageHeader, Panel, Skeleton, Switch, Thumb } from "../components/ui";
import { fmtBytes, fmtClock, fmtDayTime, fmtNumber, fmtRelative, isHorizontalClip } from "../format";
import { useBusy } from "../hooks/useBusy";
import { usePolling } from "../hooks/usePolling";

/** Gasto com IA no mês (Claude) com o limite editável ali mesmo. Com IA local ou sem IA, só diz o que está em uso. */
function AiPanel({ status, reload }: { status: AiStatus; reload: () => void }) {
  const label = status.provider === "anthropic" ? `Claude (${status.model})` : status.provider === "ollama" ? `Ollama local (${status.model})` : "Sem IA: regras locais";
  return (
    <Panel
      title="IA"
      quiet
      actions={
        <Link to="/configuracoes?aba=chaves" className="link-btn">
          Configurar
        </Link>
      }
    >
      <div className="stack-sm">
        <p className="small soft">Em uso: {label}</p>
        <AiSpend status={status} onChanged={reload} compact />
      </div>
    </Panel>
  );
}

/** Quantos cortes pendentes aparecem na faixa de revisão antes do link "Ver os N". */
const REVIEW_SHOWN = 12;

function Stat({ label, value, note, to, tone }: { label: string; value: number; note?: string; to: string; tone?: "warn" }) {
  const action = tone === "warn" && !!note;
  return (
    <Link to={to} className={["stat", value === 0 ? "is-zero" : "", action ? "has-action" : ""].filter(Boolean).join(" ")}>
      <span className="stat-value num">{fmtNumber(value)}</span>
      <span className="stat-label">{label}</span>
      {note && <span className="stat-note">{note}</span>}
    </Link>
  );
}

function ReviewItem({ clip }: { clip: Clip }) {
  const wide = isHorizontalClip(clip);
  return (
    <li>
      <Link to={`/clips/${clip.id}`} className="review-item">
        <span className={`review-media ${wide ? "is-wide" : ""}`}>
          <Thumb src={clip.has_cover ? media.clipCover(clip.id, clip.rendered_at) : null} alt="" ratio="9 / 16" icon="scissors" />
          {wide && (
            <span className="media-tag media-tl" title="Corte longo 16:9">
              16:9
            </span>
          )}
          <span className="media-tag media-br clip-time">{fmtClock(clip.output_duration || clip.duration)}</span>
        </span>
        <span className="review-title clamp-2">{clip.title || `Corte ${clip.id}`}</span>
        {clip.score > 0 && (
          <span className="meta-line no-sep">
            <span className="mono" title="Nota de seleção calculada pelo Clipador (0 a 100)">
              nota {fmtNumber(clip.score)}
            </span>
          </span>
        )}
      </Link>
    </li>
  );
}

/** Atalhos do "Começar": o que dá para produzir no Clipador, a um clique. */
const STARTS: { to: string; icon: IconName; title: string; text: string }[] = [
  { to: "/biblioteca?adicionar=1", icon: "film", title: "Cortar um vídeo", text: "Envie uma live gravada ou cole um link: o Clipador acha os melhores momentos." },
  { to: "/gravar", icon: "record", title: "Gravar uma live", text: "Grava a live enquanto ela acontece e já corta no fim." },
  { to: "/historias", icon: "book", title: "Criar uma história", text: "Roteiro com IA, narração neural e vídeo 16:9 com cortes 9:16." },
];

function StartPanel() {
  return (
    <Panel title="Começar">
      <ul className="start-grid">
        {STARTS.map((s) => (
          <li key={s.to}>
            <Link to={s.to} className="start-tile">
              <span className="start-icon" aria-hidden="true">
                <Icon name={s.icon} size={18} />
              </span>
              <span className="start-title">{s.title}</span>
              <span className="start-text small soft">{s.text}</span>
            </Link>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

const STORY_STATE: Record<Story["status"], string> = {
  queued: "Na fila",
  running: "Em produção",
  done: "Pronta",
  failed: "Falhou",
  cancelled: "Cancelada",
};

function RecentStories({ stories }: { stories: Story[] }) {
  return (
    <Panel
      title="Histórias recentes"
      actions={
        <Link to="/historias" className="link-btn">
          Abrir Histórias
        </Link>
      }
    >
      <ul className="list upcoming-list">
        {stories.slice(0, 4).map((st) => (
          <li key={st.id} className="upcoming-row">
            <span className="mono upcoming-when">{st.duration > 0 ? fmtClock(st.duration) : "--:--"}</span>
            <Link to="/historias" className="clamp-1 upcoming-title" title={st.title || undefined}>
              {st.title || "História sem título"}
            </Link>
            <span className="upcoming-side small soft">
              {st.status === "running" && st.job ? `${Math.round(st.job.progress * 100)}%` : STORY_STATE[st.status]}
              {st.status === "done" && st.cuts.length > 0 && ` · ${st.cuts.length} corte${st.cuts.length > 1 ? "s" : ""}`}
            </span>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function isBusy(d: Dashboard) {
  return d.active_jobs.length > 0 || d.counts.videos_processing > 0 || d.upcoming.some((p) => p.status === "queued" || p.status === "publishing");
}

export function DashboardPage() {
  const dash = usePolling(api.dashboard, [], { active: isBusy });
  const review = usePolling(() => api.clips({ status: "rendered", approval: "pending" }), []);
  const unread = usePolling(() => api.notifications({ unread: true, limit: 5 }), []);
  const ai = usePolling(() => api.aiStatus(), []);
  const stories = usePolling(() => api.stories(), [], {
    active: (list) => list.some((st) => st.status === "queued" || st.status === "running"),
  });
  const busy = useBusy();
  const confirm = useConfirm();
  const d = dash.data;

  if (!d) {
    return dash.error ? (
      <LoadError message={dash.error} onRetry={dash.reload} />
    ) : (
      <div className="stack-lg">
        <PageHeader title="Painel" />
        <Skeleton variant="stats" />
        <Skeleton variant="review" count={7} />
      </div>
    );
  }

  const reloadAll = () => {
    void dash.reload();
    void review.reload();
  };
  const togglePause = async (paused: boolean) => {
    if (paused) {
      const ok = await confirm({
        title: "Pausar automação",
        message:
          "Enquanto estiver pausada, nenhuma publicação agendada é enviada, cortes aprovados não são agendados sozinhos e a pesquisa periódica de referências para. O processamento de vídeos continua.",
        confirmLabel: "Pausar",
      });
      if (!ok) return;
    }
    await busy.run("pause", () => api.patchSettings({ automation_paused: paused }), paused ? "Automação pausada." : "Automação retomada.");
    void dash.reload();
  };

  const c = d.counts;
  const pending = review.data ?? [];
  const storage = d.storage;
  const storyList = stories.data ?? [];
  const storiesRunning = storyList.filter((st) => st.status === "queued" || st.status === "running").length;
  const noVideos = c.projects > 0 && c.videos === 0;
  const hasAttention = d.attention.length > 0 || c.accounts_attention > 0;
  const nothingNeeded = !hasAttention && pending.length === 0;
  // um amarelo por tela: com cortes para revisar, a ação principal é revisar; sem vídeo, é o vazio que chama
  const addPrimary = pending.length === 0 && c.clips_pending_review === 0 && !noVideos;
  const pauseHint = d.automation_paused
    ? "Nada é publicado nem agendado sozinho até você desligar a chave."
    : "Publicações agendadas saem no horário e, no modo automático, cortes aprovados são agendados sozinhos.";

  return (
    <div className="stack-lg">
      <PageHeader
        title="Painel"
        actions={
          <>
            <OpenReadyFolder />
            <ButtonLink to="/biblioteca?adicionar=1" variant={addPrimary ? "primary" : "default"} icon="plus">
              Adicionar vídeo
            </ButtonLink>
          </>
        }
      />

      {c.projects === 0 && (
        <Notice
          tone="info"
          title="Comece criando um projeto"
          action={
            <ButtonLink to="/projetos" size="sm">
              Criar projeto
            </ButtonLink>
          }
        >
          O projeto guarda o jogo, o tom do canal e as preferências de corte. Depois é só adicionar um vídeo na Biblioteca.
        </Notice>
      )}

      {noVideos && (
        <Empty
          title="Nenhum vídeo ainda"
          icon="film"
          action={
            <ButtonLink to="/biblioteca?adicionar=1" variant="primary" icon="plus">
              Adicionar vídeo
            </ButtonLink>
          }
        >
          Envie uma gravação longa: o Clipador transcreve, analisa e sugere cortes verticais para você revisar.
        </Empty>
      )}

      <div className="dash-top">
        <section className={`pause-box ${d.automation_paused ? "is-paused" : ""}`} aria-label="Automação">
          <span className="pause-dot" aria-hidden="true" />
          <span className="pause-state">{d.automation_paused ? "Automação pausada" : "Automação ativa"}</span>
          <span className="pause-hint" title={pauseHint}>
            {pauseHint}
          </span>
          <Switch label="Pausar automação" checked={d.automation_paused} disabled={busy.is("pause")} onChange={togglePause} />
        </section>

        <section className="stats" aria-label="Resumo">
          <Stat label="Vídeos" value={c.videos} note={c.videos_processing > 0 ? `${c.videos_processing} em processamento` : undefined} to="/biblioteca" />
          <Stat
            label="Cortes"
            value={c.clips}
            note={c.clips_pending_review > 0 ? `${c.clips_pending_review} aguardando revisão` : undefined}
            tone="warn"
            to="/biblioteca?aba=cortes"
          />
          <Stat
            label="Publicados"
            value={c.published_7d}
            note={c.scheduled > 0 ? `nos últimos 7 dias · ${c.scheduled} agendado${c.scheduled > 1 ? "s" : ""}` : "nos últimos 7 dias"}
            to="/publicacoes"
          />
          <Stat
            label="Histórias"
            value={storyList.length}
            note={storiesRunning > 0 ? `${storiesRunning} em produção` : undefined}
            to="/historias"
          />
          <Stat
            label="Contas"
            value={c.accounts}
            note={c.accounts_attention > 0 ? `${c.accounts_attention} para reconectar` : undefined}
            tone="warn"
            to="/contas"
          />
        </section>
      </div>

      <Panel
        className="review-panel"
        title={
          pending.length > 0 ? (
            <>
              Cortes aguardando revisão <span className="tab-count">{pending.length}</span>
            </>
          ) : (
            "Precisa de você"
          )
        }
        actions={
          pending.length > 0 && (
            <ButtonLink to={`/clips/${pending[0].id}`} variant="primary" size="sm" icon="play" title="Abre o primeiro corte pendente no editor; de lá você passa de corte em corte">
              {pending.length === 1 ? "Revisar 1 corte" : `Revisar ${pending.length} cortes`}
            </ButtonLink>
          )
        }
      >
        {!review.data && !review.error && c.clips_pending_review > 0 ? (
          <Skeleton variant="review" count={Math.min(c.clips_pending_review, 7)} />
        ) : nothingNeeded ? (
          <Empty compact title="Nada pendente.">
            Cortes para revisar e publicações com problema aparecem aqui.
          </Empty>
        ) : (
          <div className="stack">
            {pending.length > 0 && (
              <div className="stack-sm">
                <ul className="review-list" aria-label="Cortes aguardando revisão">
                  {pending.slice(0, REVIEW_SHOWN).map((clip) => (
                    <ReviewItem key={clip.id} clip={clip} />
                  ))}
                </ul>
                {pending.length > REVIEW_SHOWN && (
                  <Link to="/biblioteca?aba=cortes&aprovacao=pending&status=rendered" className="small review-more">
                    Ver os {pending.length} cortes aguardando revisão
                  </Link>
                )}
              </div>
            )}
            {hasAttention && (
              <div className="attention">
                {pending.length > 0 && <h3>Publicações e contas que pedem ação</h3>}
                <ul className="list attention-list">
                  {c.accounts_attention > 0 && (
                    <li className="attention-row">
                      <Icon name="alert" size={16} className="attention-icon" />
                      <span className="attention-main">
                        {c.accounts_attention === 1 ? "Uma conta precisa ser reconectada." : `${c.accounts_attention} contas precisam ser reconectadas.`}
                      </span>
                      <ButtonLink to="/contas" size="sm">
                        Abrir contas
                      </ButtonLink>
                    </li>
                  )}
                  {d.attention.map((p) => (
                    <li key={p.id} className="attention-row">
                      <Icon name="send" size={16} className="attention-icon" />
                      <div className="attention-main">
                        <div className="attention-line">
                          <Link to={`/clips/${p.clip_id}`} className="card-title clamp-1">
                            {p.clip_title || `Corte ${p.clip_id}`}
                          </Link>
                          <PlatformName platform={p.platform} name={p.platform_name} />
                          <PubStatusBadge status={p.status} />
                        </div>
                        {(p.last_error || p.detail) && (
                          <p className="small soft clamp-1 break" title={p.last_error || p.detail}>
                            {p.last_error || p.detail}
                          </p>
                        )}
                      </div>
                      <PublicationActions pub={p} onChanged={reloadAll} />
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}
      </Panel>

      <div className="cols-main">
        <div className="stack">
          {d.active_jobs.length > 0 && (
            <Panel
              title="Em andamento"
              actions={
                <Link to="/tarefas" className="link-btn">
                  Ver todas as tarefas
                </Link>
              }
            >
              <JobList jobs={d.active_jobs} onChanged={dash.reload} />
            </Panel>
          )}

          {d.upcoming.length > 0 && (
          <Panel
            title="Próximas publicações"
            actions={
              <Link to="/calendario" className="link-btn">
                Abrir calendário
              </Link>
            }
          >
            {d.upcoming.length === 0 ? (
              <Empty compact title="Nenhuma publicação agendada.">
                Aprove um corte e use “Salvar vídeo” no editor.
              </Empty>
            ) : (
              <ul className="list upcoming-list">
                {d.upcoming.map((p) => (
                  <li key={p.id} className="upcoming-row">
                    <span className="mono upcoming-when">{fmtDayTime(p.scheduled_at)}</span>
                    <Link to={`/clips/${p.clip_id}`} className="clamp-1 upcoming-title" title={p.clip_title || undefined}>
                      {p.clip_title || `Corte ${p.clip_id}`}
                    </Link>
                    <span className="upcoming-side">
                      {p.status !== "scheduled" && <PubStatusBadge status={p.status} />}
                      <PlatformName platform={p.platform} name={p.account_label || p.platform_name} />
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
          )}

          {storyList.length > 0 && <RecentStories stories={storyList} />}
          <StartPanel />
        </div>

        <div className="stack">
          {ai.data && <AiPanel status={ai.data} reload={() => void ai.reload()} />}
          <Panel title="Armazenamento" quiet>
            <div className="stack-sm">
              <Meter
                label="Arquivos do Clipador"
                value={storage.used_bytes}
                max={storage.limit_bytes}
                caption={`${fmtBytes(storage.used_bytes)} de ${fmtBytes(storage.limit_bytes)}`}
              />
              <dl className="kv small storage-kv">
                <dt>Vídeos originais</dt>
                <dd className="mono">{fmtBytes(storage.videos_bytes)}</dd>
                <dt>Cortes renderizados</dt>
                <dd className="mono">{fmtBytes(storage.clips_bytes)}</dd>
                {(storage.lives_bytes ?? 0) > 0 && (
                  <>
                    <dt>Gravações de live</dt>
                    <dd className="mono">{fmtBytes(storage.lives_bytes ?? 0)}</dd>
                  </>
                )}
                {(storage.exports_bytes ?? 0) > 0 && (
                  <>
                    <dt>Pacotes para postar</dt>
                    <dd className="mono">{fmtBytes(storage.exports_bytes ?? 0)}</dd>
                  </>
                )}
                <dt>Livre no disco</dt>
                <dd className="mono">{fmtBytes(storage.disk_free_bytes)}</dd>
              </dl>
            </div>
          </Panel>

          <Panel
            title="Notificações não lidas"
            quiet
            actions={
              <Link to="/notificacoes" className="link-btn">
                Ver todas
              </Link>
            }
          >
            {!unread.data || unread.data.length === 0 ? (
              <Empty compact title="Nenhuma notificação nova." />
            ) : (
              <ul className="list unread-list">
                {unread.data.map((n) => (
                  <li key={n.id}>
                    {n.link.startsWith("/") ? (
                      <Link to={n.link} className="strong clamp-2">
                        {n.title}
                      </Link>
                    ) : (
                      <span className="strong clamp-2">{n.title}</span>
                    )}
                    <p className="small muted">{fmtRelative(n.created_at)}</p>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </div>
      </div>
    </div>
  );
}
