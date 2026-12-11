// Formatação (pt-BR), fusos horários e rótulos de status.
import type { Approval, ClipStatus, JobStatus, PlatformKey, PublicationStatus, VideoStatus } from "./api";

export type Tone = "neutral" | "info" | "ok" | "warn" | "danger" | "accent" | "outline";

// ---------------------------------------------------------------------------- datas
/** O backend manda ISO UTC com "Z"; alguns campos internos do plano vêm sem fuso e também são UTC. */
export function toDate(value: string | null | undefined): Date | null {
  if (!value) return null;
  const s = /(Z|[+-]\d\d:?\d\d)$/.test(value) ? value : value + "Z";
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function fmtDateTime(value: string | null | undefined, tz?: string): string {
  const d = toDate(value);
  if (!d) return "—";
  return new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: tz }).format(d);
}
export function fmtDayTime(value: string | null | undefined, tz?: string): string {
  const d = toDate(value);
  if (!d) return "—";
  return new Intl.DateTimeFormat("pt-BR", { weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: tz }).format(d);
}
export function fmtDate(value: string | null | undefined, tz?: string): string {
  const d = toDate(value);
  if (!d) return "—";
  return new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "2-digit", year: "numeric", timeZone: tz }).format(d);
}
export function fmtTime(value: string | null | undefined, tz?: string): string {
  const d = toDate(value);
  if (!d) return "—";
  return new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit", timeZone: tz }).format(d);
}
export function fmtRelative(value: string | null | undefined): string {
  const d = toDate(value);
  if (!d) return "—";
  const diff = (Date.now() - d.getTime()) / 1000;
  const abs = Math.abs(diff);
  const future = diff < 0;
  const wrap = (n: number, unit: string) => (future ? `em ${n} ${unit}` : `há ${n} ${unit}`);
  if (abs < 45) return future ? "em instantes" : "agora mesmo";
  if (abs < 3600) return wrap(Math.round(abs / 60), "min");
  if (abs < 86400) return wrap(Math.round(abs / 3600), "h");
  if (abs < 86400 * 14) {
    // arredonda para baixo: 36 h é "há 1 dia", igual ao grupo "Ontem" das listas
    const n = Math.floor(abs / 86400);
    return wrap(n, n === 1 ? "dia" : "dias");
  }
  return fmtDate(value);
}
/** Tempo relativo depois de um verbo ("terminou há pouco", "coletadas há 5 min"): sem o "agora mesmo" solto. */
export function fmtRelativeAfterVerb(value: string | null | undefined): string {
  const text = fmtRelative(value);
  return text === "agora mesmo" ? "há pouco" : text;
}

export interface TzParts {
  y: number;
  m: number;
  d: number;
  hh: number;
  mm: number;
}
/** Componentes de calendário de um instante, vistos no fuso informado. */
export function tzParts(date: Date, tz: string): TzParts {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: tz,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const pick = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0);
  return { y: pick("year"), m: pick("month"), d: pick("day"), hh: pick("hour"), mm: pick("minute") };
}
export const pad2 = (n: number) => String(n).padStart(2, "0");
export const ymd = (y: number, m: number, d: number) => `${y}-${pad2(m)}-${pad2(d)}`;
export function ymdInTz(value: string | null | undefined, tz: string): string {
  const d = toDate(value);
  if (!d) return "";
  const p = tzParts(d, tz);
  return ymd(p.y, p.m, p.d);
}
/** Horário de parede (no fuso informado) -> instante UTC. */
export function zonedToUtc(y: number, m: number, d: number, hh: number, mm: number, tz: string): Date {
  const wall = Date.UTC(y, m - 1, d, hh, mm);
  let guess = wall;
  for (let i = 0; i < 3; i++) {
    const p = tzParts(new Date(guess), tz);
    const shown = Date.UTC(p.y, p.m - 1, p.d, p.hh, p.mm);
    const delta = wall - shown;
    if (delta === 0) break;
    guess += delta;
  }
  return new Date(guess);
}
/** Valor para <input type="datetime-local"> no fuso informado. */
export function toLocalInput(value: string | null | undefined, tz: string): string {
  const d = toDate(value);
  if (!d) return "";
  const p = tzParts(d, tz);
  return `${ymd(p.y, p.m, p.d)}T${pad2(p.hh)}:${pad2(p.mm)}`;
}
/** "2026-11-12T18:30" digitado no fuso informado -> ISO UTC com Z. */
export function localInputToIso(value: string, tz: string): string | null {
  const m = /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)/.exec(value);
  if (!m) return null;
  return zonedToUtc(+m[1], +m[2], +m[3], +m[4], +m[5], tz).toISOString().replace(".000Z", "Z");
}
export function browserTz(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "America/Sao_Paulo";
  } catch {
    return "America/Sao_Paulo";
  }
}
export const tzLabel = (tz: string) => tz.replace(/_/g, " ");

// ---------------------------------------------------------------------------- números
/** 83.4 -> "1:23"; 3723 -> "1:02:03" */
export function fmtClock(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return h > 0 ? `${h}:${pad2(m)}:${pad2(sec)}` : `${m}:${pad2(sec)}`;
}
/**
 * Lê um tempo digitado: "1:02:03", "12:34", "95" ou "12:34,5" -> segundos. Minutos e segundos depois do
 * primeiro pedaço vão de 0 a 59; só o último aceita fração. Devolve null quando não dá para ler.
 */
export function parseClock(text: string): number | null {
  const parts = text.trim().replace(",", ".").split(":");
  if (parts.length > 3 || parts.some((p) => !/^\d+(\.\d+)?$/.test(p))) return null;
  if (parts.slice(0, -1).some((p) => p.includes("."))) return null;
  if (parts.slice(1).some((p) => Number(p) >= 60)) return null;
  return parts.reduce((total, p) => total * 60 + Number(p), 0);
}
/** Tempo com décimos, para pontos de corte: 83.42 -> "1:23,4" */
export function fmtClockPrecise(seconds: number): string {
  const s = Math.max(0, seconds);
  const whole = Math.floor(s);
  const tenth = Math.floor((s - whole) * 10);
  return `${fmtClock(whole)},${tenth}`;
}
export function fmtSeconds(seconds: number | null | undefined, digits = 0): string {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  return `${seconds.toLocaleString("pt-BR", { minimumFractionDigits: digits, maximumFractionDigits: digits })} s`;
}
export function fmtBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes)) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = bytes;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toLocaleString("pt-BR", { maximumFractionDigits: v >= 100 || i === 0 ? 0 : 1 })} ${units[i]}`;
}
export function fmtNumber(n: number | null | undefined, digits = 0): string {
  if (n == null || !Number.isFinite(n)) return "—";
  return n.toLocaleString("pt-BR", { maximumFractionDigits: digits });
}
export function fmtCompact(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return "—";
  return new Intl.NumberFormat("pt-BR", { notation: "compact", maximumFractionDigits: 1 }).format(n);
}
export function fmtPercent(fraction: number | null | undefined, digits = 0): string {
  if (fraction == null || !Number.isFinite(fraction)) return "—";
  return `${(fraction * 100).toLocaleString("pt-BR", { maximumFractionDigits: digits })}%`;
}
export function fmtUsd(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return "—";
  return `US$ ${n.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}
/** "1 corte", "3 cortes": quantidade com a palavra concordando, sem "corte(s)". */
export const plural = (n: number, one: string, many: string) => `${fmtNumber(n)} ${n === 1 ? one : many}`;
export const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
export const round = (v: number, digits = 2) => {
  const f = 10 ** digits;
  return Math.round(v * f) / f;
};

// ---------------------------------------------------------------------------- rótulos
/**
 * Corte longo horizontal (16:9). O servidor marca `format` no corte e no plano; o layout "horizontal" cobre
 * listas que só trazem o layout.
 */
export const isHorizontalClip = (clip: { format?: string; layout?: string; plan?: { format?: string } | null }) =>
  clip.format === "horizontal" || clip.plan?.format === "horizontal" || clip.layout === "horizontal";

export const LANGUAGES: Record<string, string> = { pt: "Português", en: "Inglês", es: "Espanhol" };
export const languageLabel = (code: string) => LANGUAGES[code?.slice(0, 2)] ?? (code || "não detectado");

export const PLATFORM_SHORT: Record<PlatformKey, string> = { youtube: "YouTube", instagram: "Instagram", tiktok: "TikTok" };

export const VIDEO_STATUS: Record<VideoStatus, { label: string; tone: Tone }> = {
  queued: { label: "Na fila", tone: "neutral" },
  processing: { label: "Processando", tone: "info" },
  ready: { label: "Pronto", tone: "neutral" },
  failed: { label: "Falhou", tone: "danger" },
  cancelled: { label: "Cancelado", tone: "neutral" },
};
export const CLIP_STATUS: Record<ClipStatus, { label: string; tone: Tone }> = {
  candidate: { label: "Não renderizado", tone: "neutral" },
  rendering: { label: "Renderizando", tone: "info" },
  rendered: { label: "Renderizado", tone: "neutral" },
  failed: { label: "Falha no render", tone: "danger" },
};
export const APPROVAL: Record<Approval, { label: string; tone: Tone }> = {
  pending: { label: "Aguardando revisão", tone: "warn" },
  approved: { label: "Aprovado", tone: "ok" },
  rejected: { label: "Rejeitado", tone: "neutral" },
};
export const PUB_STATUS: Record<PublicationStatus, { label: string; tone: Tone }> = {
  pending_approval: { label: "Aguardando sua aprovação", tone: "warn" },
  scheduled: { label: "Agendado", tone: "neutral" },
  queued: { label: "Na fila de envio", tone: "info" },
  publishing: { label: "Enviando", tone: "info" },
  published: { label: "Publicado", tone: "ok" },
  sent_to_inbox: { label: "Enviado à caixa de entrada — conclua no app", tone: "warn" },
  needs_action: { label: "Precisa de você", tone: "warn" },
  ready_manual: { label: "Pronto para postar manualmente", tone: "warn" },
  failed: { label: "Falhou", tone: "danger" },
  cancelled: { label: "Cancelado", tone: "neutral" },
};
export const JOB_STATUS: Record<JobStatus, { label: string; tone: Tone }> = {
  queued: { label: "Na fila", tone: "neutral" },
  running: { label: "Em andamento", tone: "info" },
  succeeded: { label: "Concluída", tone: "neutral" },
  failed: { label: "Falhou", tone: "danger" },
  cancelled: { label: "Cancelada", tone: "neutral" },
};
export const JOB_LABELS: Record<string, string> = {
  "story.produce": "Fábrica de Histórias",
  "ollama.pull": "Download de modelo de IA local",
  "video.import_url": "Importação por link",
  "video.ingest": "Validação do vídeo",
  "video.transcribe": "Transcrição",
  "video.analyze": "Análise de áudio e imagem",
  "video.select": "Seleção dos cortes",
  "clip.render": "Renderização do corte",
  "publication.publish": "Publicação",
  "references.refresh": "Pesquisa de referências",
  "references.refresh_all": "Atualização periódica de referências",
  "metrics.collect": "Coleta de métricas",
  "accounts.check": "Conferência das contas conectadas",
  "maintenance.cleanup": "Limpeza de arquivos temporários",
  "live.segment": "Preparação de parte da gravação",
  "live.mark": "Recorte do momento marcado (F8)",
  "live.raw_cleanup": "Limpeza do arquivo bruto da gravação",
  "live.orphan_check": "Verificação de gravação interrompida",
};
/** Rótulo por família, para um tipo novo do motor que ainda não tem nome próprio aqui (nunca o nome interno cru). */
const JOB_FAMILY: Record<string, string> = {
  video: "Processamento de vídeo",
  clip: "Tarefa de corte",
  live: "Tarefa da gravação de live",
  publication: "Tarefa de publicação",
  references: "Tarefa de referências",
  metrics: "Tarefa de métricas",
  maintenance: "Manutenção",
};
/**
 * Nome da tarefa para o usuário. O motor manda `label`, mas devolve o próprio tipo ("live.segment") quando não
 * conhece o nome; esse valor cru nunca aparece no painel.
 */
export const jobLabel = (job: { type: string; label?: string }) =>
  JOB_LABELS[job.type] ||
  (job.label && job.label !== job.type ? job.label : "") ||
  JOB_FAMILY[job.type.split(".")[0]] ||
  "Tarefa do sistema";

export const GAME_SOURCE: Record<string, string> = {
  manual: "informado por você",
  project: "definido no projeto",
  ai: "sugestão da IA",
  heuristic: "pelo nome do arquivo ou título",
};
export const WEEKDAYS_SHORT = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]; // 0 = segunda (como no backend)
export const TIKTOK_PRIVACY: Record<string, string> = {
  PUBLIC_TO_EVERYONE: "Público",
  MUTUAL_FOLLOW_FRIENDS: "Amigos (seguidores mútuos)",
  FOLLOWER_OF_CREATOR: "Seguidores",
  SELF_ONLY: "Somente eu",
};

export function parseHashtags(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((t) => t.replace(/^#+/, "").trim())
    .filter(Boolean);
}
export const joinHashtags = (tags: string[] | undefined) => (tags ?? []).map((t) => `#${t}`).join(" ");

export function sameJson(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** Aviso depois de aprovar um corte: em que contas e quando ele vai ao ar. */
export function approvedMessage(r: { scheduled: number; auto_accounts?: boolean; posting?: { platform_name: string; status: PublicationStatus; at: string | null }[] }): string {
  const next = (r.posting ?? []).filter((p) => p.status === "scheduled" || p.status === "queued" || p.status === "publishing");
  if (next.length > 0) {
    const parts = next.map((p) => (p.at && p.status === "scheduled" ? `${p.platform_name} ${fmtDayTime(p.at)}` : `${p.platform_name} agora`));
    return `Corte aprovado. Vai ao ar: ${parts.join(" · ")}.`;
  }
  if (r.auto_accounts === false) return "Corte aprovado. Para ele postar sozinho, conecte uma conta em Contas.";
  return "Corte aprovado.";
}
