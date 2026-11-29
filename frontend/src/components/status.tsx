// Etiquetas de status e a lista de tarefas com progresso.
import { Link } from "react-router-dom";
import { api, type Clip, type ClipPosting, type Job, type Publication, type Video } from "../api";
import { APPROVAL, CLIP_STATUS, JOB_STATUS, PUB_STATUS, VIDEO_STATUS, fmtDayTime, fmtPercent, fmtRelativeAfterVerb, isHorizontalClip, jobLabel } from "../format";
import { useBusy } from "../hooks/useBusy";
import { Icon, type IconName } from "./Icon";
import { Badge, Button, PlatformDot, Progress } from "./ui";

export function VideoStatusBadge({ video }: { video: Pick<Video, "status"> }) {
  const s = VIDEO_STATUS[video.status] ?? { label: video.status, tone: "neutral" as const };
  return <Badge tone={s.tone}>{s.label}</Badge>;
}

export function ClipBadges({ clip }: { clip: Pick<Clip, "status" | "approval" | "dirty" | "variant_of" | "variant_label" | "format" | "layout"> }) {
  const s = CLIP_STATUS[clip.status] ?? { label: clip.status, tone: "neutral" as const };
  const a = APPROVAL[clip.approval] ?? { label: clip.approval, tone: "neutral" as const };
  return (
    <span className="badges">
      {/* corte pronto é estado estável: sem cor. Em andamento e com falha continuam coloridos. */}
      <Badge tone={clip.status === "rendered" ? "neutral" : s.tone}>{s.label}</Badge>
      {clip.dirty && <Badge tone="warn">Desatualizado</Badge>}
      {(clip.status === "rendered" || clip.approval !== "pending") && <Badge tone={a.tone}>{a.label}</Badge>}
      {/* atributos do corte (não são estado): etiqueta só com contorno */}
      {clip.variant_of != null && (
        <Badge tone="outline" title={clip.variant_label}>
          Variação
        </Badge>
      )}
      {isHorizontalClip(clip) && (
        <Badge tone="outline" title="Corte longo 16:9, para o YouTube">
          Horizontal
        </Badge>
      )}
    </span>
  );
}

export function PubStatusBadge({ status }: { status: Publication["status"] }) {
  const s = PUB_STATUS[status] ?? { label: status, tone: "neutral" as const };
  return <Badge tone={s.tone}>{s.label}</Badge>;
}

/** Frase de quando o corte foi ou vai ser postado numa conta ("Postado sáb., 24/11, 14:30"). */
function postingPhrase(p: ClipPosting): { text: string; tone: "ok" | "wait" | "warn" } {
  const when = p.at ? fmtDayTime(p.at) : "";
  switch (p.status) {
    case "published":
      return { text: `Postado ${when}`, tone: "ok" };
    case "sent_to_inbox":
      return { text: `Nos rascunhos do TikTok desde ${when}: toque em Publicar no app`, tone: "warn" };
    case "publishing":
    case "queued":
      return { text: "Postando agora…", tone: "wait" };
    case "scheduled":
      return { text: when ? `Vai ao ar ${when}` : "Na fila para postar", tone: "wait" };
    case "pending_approval":
      return { text: "Aprove o corte para postar", tone: "wait" };
    case "needs_action":
      return { text: p.error ? `Precisa de você: ${p.error}` : "Precisa de você", tone: "warn" };
    default:
      return { text: p.error ? `Não postou: ${p.error}` : "Não postou", tone: "warn" };
  }
}

/** Onde e quando o corte foi postado sozinho, uma linha por conta. */
export function ClipPostingList({ posting }: { posting?: ClipPosting[] }) {
  if (!posting || posting.length === 0) return null;
  return (
    <ul className="clip-posting" aria-label="Postagens deste corte">
      {posting.map((p) => {
        const { text, tone } = postingPhrase(p);
        return (
          <li key={p.id} className={`clip-posting-${tone}`} title={p.account ? `${p.platform_name} · ${p.account}` : p.platform_name}>
            <PlatformName platform={p.platform} name={p.platform_name} />
            {p.url ? (
              <a href={p.url} target="_blank" rel="noreferrer">
                {text}
              </a>
            ) : (
              <span>{text}</span>
            )}
          </li>
        );
      })}
    </ul>
  );
}

export function PlatformName({ platform, name }: { platform: string; name: string }) {
  return (
    <span className="platform-name">
      <PlatformDot platform={platform} />
      {name}
    </span>
  );
}

function jobTarget(job: Job): { to: string; label: string } | null {
  if (job.clip_id) return { to: `/clips/${job.clip_id}`, label: `corte ${job.clip_id}` };
  if (job.video_id) return { to: `/videos/${job.video_id}`, label: `vídeo ${job.video_id}` };
  return null;
}

function jobWhen(job: Job): string {
  if (job.finished_at) return `terminou ${fmtRelativeAfterVerb(job.finished_at)}`;
  if (job.started_at) return `começou ${fmtRelativeAfterVerb(job.started_at)}`;
  return `criada ${fmtRelativeAfterVerb(job.created_at)}`;
}

const JOB_ICON: Record<string, { icon: IconName; cls: string }> = {
  succeeded: { icon: "check", cls: "is-muted" },
  failed: { icon: "alert", cls: "is-danger" },
  cancelled: { icon: "x", cls: "is-muted" },
  queued: { icon: "clock", cls: "is-muted" },
};

type JobGroup = "active" | "today" | "yesterday" | "older";
const GROUP_LABEL: Record<JobGroup, string> = { active: "Em andamento", today: "Hoje", yesterday: "Ontem", older: "Anteriores" };

function jobGroup(job: Job, today: Date): JobGroup {
  if (job.status === "queued" || job.status === "running") return "active";
  const raw = job.finished_at ?? job.started_at ?? job.created_at;
  const d = raw ? new Date(raw) : null;
  if (!d || Number.isNaN(d.getTime())) return "older";
  const day = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  if (day >= start) return "today";
  if (day >= start - 86400000) return "yesterday";
  return "older";
}

function JobRow({ job, onChanged, busy }: { job: Job; onChanged: () => void; busy: ReturnType<typeof useBusy> }) {
  const status = JOB_STATUS[job.status] ?? { label: job.status, tone: "neutral" as const };
  const target = jobTarget(job);
  const active = job.status === "queued" || job.status === "running";
  const label = job.cancel_requested && active ? "Cancelando" : status.label;
  const icon = JOB_ICON[job.status];
  const hasError = Boolean(job.error) && job.status !== "succeeded";
  return (
    <li className={`job job-${job.status}`}>
      <div className="job-line">
        <span className="job-state" title={status.label}>
          {job.status === "running" ? <span className="spinner" aria-hidden="true" /> : icon ? <Icon name={icon.icon} size={14} className={icon.cls} /> : null}
          <span className="sr-only">{label}</span>
        </span>
        <span className="job-title">{jobLabel(job)}</span>
        {target && (
          <Link to={target.to} className="job-target link-btn">
            Abrir {target.label}
          </Link>
        )}
        {job.attempts > 1 && (
          <span className="job-attempts">
            tentativa {job.attempts} de {job.max_attempts}
          </span>
        )}
        <span className="job-when">{jobWhen(job)}</span>
        <span className="job-badge">{job.status !== "succeeded" && <Badge tone={status.tone}>{label}</Badge>}</span>
        <span className="job-actions">
          {active && (
            <Button
              size="sm"
              variant="ghost"
              busy={busy.is(`cancel-${job.id}`)}
              disabled={job.cancel_requested}
              onClick={() => busy.run(`cancel-${job.id}`, () => api.cancelJob(job.id), "Cancelamento pedido.").then(onChanged)}
            >
              Cancelar
            </Button>
          )}
          {(job.status === "failed" || job.status === "cancelled") && (
            <Button
              size="sm"
              icon="refresh"
              busy={busy.is(`retry-${job.id}`)}
              onClick={() => busy.run(`retry-${job.id}`, () => api.retryJob(job.id), "Tarefa colocada na fila de novo.").then(onChanged)}
            >
              Repetir
            </Button>
          )}
        </span>
      </div>
      {job.status === "running" && (
        <div className="job-progress">
          <Progress value={job.progress} label={jobLabel(job)} />
          <span className="job-stage">
            {job.stage && <span>{job.stage}</span>}
            <span className="mono">{fmtPercent(job.progress)}</span>
          </span>
        </div>
      )}
      {hasError && (
        <p className="job-error" title={job.error}>
          {job.error}
        </p>
      )}
    </li>
  );
}

/**
 * Lista de tarefas da fila: uma linha por tarefa, com progresso, cancelar e repetir.
 * `groupByDay` separa em "Em andamento", "Hoje", "Ontem" e "Anteriores".
 */
export function JobList({ jobs, onChanged, groupByDay }: { jobs: Job[]; onChanged: () => void; groupByDay?: boolean }) {
  const busy = useBusy();
  if (!groupByDay) {
    return (
      <ul className="list job-list">
        {jobs.map((job) => (
          <JobRow key={job.id} job={job} onChanged={onChanged} busy={busy} />
        ))}
      </ul>
    );
  }
  const today = new Date();
  const groups = new Map<JobGroup, Job[]>();
  for (const job of jobs) {
    const g = jobGroup(job, today);
    groups.set(g, [...(groups.get(g) ?? []), job]);
  }
  const order: JobGroup[] = ["active", "today", "yesterday", "older"];
  return (
    <div className="job-groups">
      {order
        .filter((g) => groups.has(g))
        .map((g) => (
          <section key={g} className="job-group" aria-label={GROUP_LABEL[g]}>
            <h3 className="list-group-head">{GROUP_LABEL[g]}</h3>
            <ul className="list job-list">
              {groups.get(g)!.map((job) => (
                <JobRow key={job.id} job={job} onChanged={onChanged} busy={busy} />
              ))}
            </ul>
          </section>
        ))}
    </div>
  );
}
