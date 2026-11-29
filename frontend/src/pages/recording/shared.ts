// Regras pequenas da tela "Gravar live" usadas em mais de um bloco (marcas, retomada, chat, disco).
import type { LiveMark, LiveMarkStatus, LiveSession, Project } from "../../api";
import type { LivePlatform, MarkPreset } from "../../desktop";

/** Predefinições de marca (as mesmas do gravador): segundos antes e depois do instante marcado. */
export const MARK_PRESETS: Record<MarkPreset, { label: string; button: string; before: number; after: number; key: string }> = {
  mark: { label: "Momento", button: "Marcar momento", before: 60, after: 20, key: "F8" },
  short: { label: "Lance curto", button: "Lance curto", before: 30, after: 10, key: "Shift+F8" },
  long: { label: "Lance longo", button: "Lance longo", before: 180, after: 30, key: "Ctrl+F8" },
};

/** Nome da predefinição usada numa marca, ou "1:00 antes, 0:20 depois" quando não bate com nenhuma. */
export function presetLabel(mark: Pick<LiveMark, "before" | "after">): string {
  const before = mark.before ?? 60;
  const after = mark.after ?? 20;
  const hit = Object.values(MARK_PRESETS).find((p) => p.before === before && p.after === after);
  return hit ? hit.label : `${before} s antes, ${after} s depois`;
}

/** "done" é o nome antigo de "extracted". */
export function markStatus(mark: LiveMark): Exclude<LiveMarkStatus, "done"> {
  return mark.status === "done" ? "extracted" : mark.status;
}

/** Marcas que contam como momento (sugestões do chat ainda não aceitas, ignoradas e desfeitas ficam fora). */
export function countedMarks(live: Pick<LiveSession, "marks">): LiveMark[] {
  return live.marks.filter((m) => !["suggested", "dismissed", "cancelled"].includes(markStatus(m)));
}

/** Tamanho máximo do rótulo de um momento (o mesmo do motor e do programa). */
export const LABEL_MAX = 80;

/** Partida cancelada pelo botão "Cancelar" (mensagem do programa): não é erro para mostrar. */
export const START_CANCELLED = "A gravação foi cancelada antes de começar.";

/** Sugestões do chat esperando "Cortar agora" ou "Ignorar". */
export function chatSuggestions(live: Pick<LiveSession, "marks">): LiveMark[] {
  return live.marks.filter((m) => markStatus(m) === "suggested");
}

/** Uma gravação interrompida (ou sem sinal do programa) nas últimas 12 h ainda pode continuar. A referência é a
 * mesma do motor (live.py, _too_old): o fim, senão o último sinal, senão o começo. */
export const RESUME_WINDOW_MS = 12 * 3600 * 1000;
export function isResumable(live: LiveSession, now = Date.now()): boolean {
  if (live.status !== "interrupted" && live.status !== "orphan") return false;
  const ref = live.ended_at || live.last_seen_at || live.started_at;
  const t = ref ? Date.parse(ref) : NaN;
  return Number.isFinite(t) && now - t < RESUME_WINDOW_MS;
}

/** Partes e marcas ainda sendo cortadas. Usa o número do motor; em backends antigos, conta pelas partes e vídeos. */
export function pendingWork(live: LiveSession): number {
  if (typeof live.pending === "number") return live.pending;
  const videos = new Map((live.videos ?? []).map((v) => [v.id, v]));
  const busy = (id: number | null) => {
    const v = id ? videos.get(id) : undefined;
    return !!v && (v.status === "queued" || v.status === "processing");
  };
  const segs = live.segments.filter((s) => s.state === "open" || s.state === "processing" || (s.state === "closed" && busy(s.video_id)));
  const marks = live.marks.filter((m) => markStatus(m) === "waiting" || (markStatus(m) === "extracted" && busy(m.video_id)));
  return segs.length + marks.length;
}

/** Partes cortadas (vídeo pronto) e o total de partes válidas. */
export function partsProgress(live: LiveSession): { done: number; total: number } {
  const videos = new Map((live.videos ?? []).map((v) => [v.id, v]));
  const segs = live.segments.filter((s) => s.state !== "discarded");
  const done = segs.filter((s) => s.video_id && videos.get(s.video_id)?.status === "ready").length;
  return { done, total: segs.length };
}

/** Contagem do chat: o motor manda um número (a lista inteira também é aceita). */
export function chatCount(value: unknown): number {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (Array.isArray(value)) return value.length;
  return 0;
}

/** Login da Twitch a partir do que a pessoa digitou: "@Gaules", "twitch.tv/gaules" ou "gaules". Vazio se não der. */
export function twitchLogin(text: string): string {
  let s = text.trim().toLowerCase();
  const url = s.match(/twitch\.tv\/([^/?#\s]+)/);
  if (url) s = url[1];
  s = s.replace(/^[@#]/, "");
  return /^[a-z0-9_]{2,25}$/.test(s) ? s : "";
}

/** Canal da Twitch do streamer do projeto, se o projeto tiver um. */
export function projectTwitch(project: Project | undefined | null): string {
  const st = project?.brand?.streamer;
  if (!st || st.platform !== "twitch") return "";
  return twitchLogin(st.handle || st.name || "");
}

/** 3,2 h; 45 min; abaixo de 1 min vira "menos de 1 min". */
export function fmtHours(hours: number | null | undefined): string {
  if (hours == null || !Number.isFinite(hours) || hours < 0) return "—";
  if (hours >= 1) return `${hours.toLocaleString("pt-BR", { maximumFractionDigits: hours >= 10 ? 0 : 1 })} h`;
  const min = Math.floor(hours * 60);
  return min < 1 ? "menos de 1 min" : `${min} min`;
}

/** Nível do som em dBFS: "−23 dB"; null ou muito baixo vira "silêncio". */
export function fmtDb(db: number | null | undefined): string {
  if (db == null || !Number.isFinite(db) || db <= -90) return "silêncio";
  return `${Math.round(db).toLocaleString("pt-BR")} dB`.replace("-", "−");
}

// ---------------------------------------------------------------------------- link da live
/** Link da live entendido: plataforma, quem está ao vivo e o link limpo que vai para o motor e o programa. */
export interface LiveLink {
  platform: LivePlatform;
  /** Canal (Twitch, Kick), @canal ou id do vídeo/canal (YouTube). */
  id: string;
  url: string;
  /** "Twitch · gaules", "YouTube · @canal", "Kick · canal": o mesmo formato que o motor guarda. */
  label: string;
  /** Login da Twitch para ler o chat (só links da Twitch). */
  twitch: string;
}
export const PLATFORM_NAME: Record<LivePlatform, string> = { twitch: "Twitch", youtube: "YouTube", kick: "Kick" };
/** "da Twitch", "do YouTube", "do Kick" (o motor trata a Kick no masculino: "o Kick"). */
export const PLATFORM_OF: Record<LivePlatform, string> = { twitch: "da Twitch", youtube: "do YouTube", kick: "do Kick" };

// Espelho de backend/clipador/livelink.py (o motor valida de novo e é quem decide): mesmas regras e mensagens.
const TWITCH_RESERVED = new Set([
  "directory", "videos", "search", "settings", "subscriptions", "inventory", "wallet", "drops", "turbo",
  "friends", "messages", "following", "login", "signup", "store", "prime", "downloads", "jobs", "p", "u",
  "moderator", "popout", "embed", "broadcast", "dashboard", "payments", "bits", "privacy", "team", "user",
]);
const KICK_RESERVED = new Set([
  "categories", "category", "browse", "following", "search", "video", "videos", "clips", "settings",
  "dashboard", "login", "signup", "privacy-policy", "terms-of-service", "community-guidelines", "dmca-policy",
  "help", "subscriptions", "wallet", "messages", "notifications",
]);
const TWITCH_CHANNEL = /^[a-z0-9_]{2,25}$/;
const KICK_CHANNEL = /^[a-z0-9_-]{2,30}$/;
const YT_ID = /^[A-Za-z0-9_-]{11}$/;
const YT_HANDLE = /^@[A-Za-z0-9._-]{3,30}$/;
const YT_CHANNEL_ID = /^UC[A-Za-z0-9_-]{22}$/;

const ERR_HTTPS = "Use o link completo da live, começando com https://.";
const ERR_PLATFORM = "Só dá para gravar lives da Twitch, do YouTube ou do Kick pelo link.";
const ERR_TWITCH = "Use o link do canal da Twitch, como twitch.tv/canal.";
const ERR_TWITCH_VOD = "Esse link é de um vídeo já gravado ou de um clipe da Twitch. Use o link do canal ao vivo, como twitch.tv/canal.";
const ERR_YOUTUBE = "Use o link da live do YouTube, como youtube.com/watch?v=... ou youtube.com/@canal/live.";
const ERR_YOUTUBE_SHORTS = "Shorts não são lives. Use o link da live do YouTube.";
const ERR_KICK = "Use o link do canal do Kick, como kick.com/canal.";
const ERR_KICK_VOD = "Esse link é de um vídeo já gravado ou de um clipe do Kick. Use o link do canal ao vivo, como kick.com/canal.";

/**
 * Lê o link que a pessoa colou: só https (http vira https; sem o começo ganha https://) de twitch.tv,
 * player.twitch.tv, youtube.com, youtu.be e kick.com, e só páginas que tocam uma live. Devolve `{ error }` com a
 * explicação para mostrar (vazia quando o campo está vazio).
 */
export function parseLiveLink(text: string): LiveLink | { error: string } {
  let raw = text.trim();
  if (!raw) return { error: "" };
  if (raw.length > 2000 || /\s/.test(raw)) return { error: ERR_HTTPS };
  const low = raw.toLowerCase();
  if (low.startsWith("http://")) raw = "https://" + raw.slice(7);
  else if (!low.startsWith("https://")) {
    if (raw.includes("://") || /^(javascript|data|file|about):/.test(low)) return { error: ERR_HTTPS };
    raw = "https://" + raw;
  }
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    return { error: ERR_HTTPS };
  }
  if (u.protocol !== "https:" || !u.hostname) return { error: ERR_HTTPS };
  if (u.username || u.password || (u.port !== "" && u.port !== "443")) return { error: ERR_PLATFORM };
  const host = u.hostname.toLowerCase().replace(/\.$/, "");
  // o URL do navegador codifica acentos e espaços; o motor lê o caminho como veio
  const segs = u.pathname.split("/").filter(Boolean).map((p) => {
    try {
      return decodeURIComponent(p);
    } catch {
      return p;
    }
  });
  const q = (k: string) => (u.searchParams.get(k) || "").trim();

  if (host === "player.twitch.tv" || host === "twitch.tv" || host === "www.twitch.tv" || host === "m.twitch.tv") {
    let name: string;
    if (host === "player.twitch.tv") {
      if (q("video") || q("collection")) return { error: ERR_TWITCH_VOD };
      name = q("channel").toLowerCase();
    } else {
      if (!segs.length) return { error: ERR_TWITCH };
      let first = segs[0].toLowerCase();
      const second = (segs[1] || "").toLowerCase();
      if (first === "videos" || first === "v" || ["clip", "clips", "videos", "v"].includes(second)) return { error: ERR_TWITCH_VOD };
      if (first === "popout" && segs.length >= 2) first = second; // twitch.tv/popout/<canal>/...
      else if (TWITCH_RESERVED.has(first)) return { error: ERR_TWITCH };
      name = first;
    }
    if (!TWITCH_CHANNEL.test(name) || TWITCH_RESERVED.has(name)) return { error: ERR_TWITCH };
    return { platform: "twitch", id: name, url: `https://www.twitch.tv/${name}`, label: `Twitch · ${name}`, twitch: name };
  }

  if (host === "youtu.be" || host === "www.youtu.be") {
    return segs.length === 1 ? youtubeVideo(segs[0]) : { error: ERR_YOUTUBE };
  }
  if (host === "youtube.com" || host === "www.youtube.com" || host === "m.youtube.com") {
    if (!segs.length) return { error: ERR_YOUTUBE };
    const first = segs[0];
    const lowFirst = first.toLowerCase();
    const tail = (segs[segs.length - 1] || "").toLowerCase();
    if (lowFirst === "shorts") return { error: ERR_YOUTUBE_SHORTS };
    if (lowFirst === "watch" && segs.length === 1) return youtubeVideo(q("v"));
    if ((lowFirst === "live" || lowFirst === "embed") && segs.length === 2) return youtubeVideo(segs[1]);
    // página "ao vivo" de um canal: youtube.com/@canal/live ou youtube.com/channel/UC.../live
    if (first.startsWith("@") && segs.length <= 2 && (segs.length === 1 || tail === "live" || tail === "streams")) {
      if (!YT_HANDLE.test(first)) return { error: ERR_YOUTUBE };
      return { platform: "youtube", id: first, url: `https://www.youtube.com/${first}/live`, label: `YouTube · ${first}`, twitch: "" };
    }
    if (lowFirst === "channel" && (segs.length === 2 || (segs.length === 3 && (tail === "live" || tail === "streams")))) {
      if (!YT_CHANNEL_ID.test(segs[1])) return { error: ERR_YOUTUBE };
      const id = segs[1];
      return { platform: "youtube", id, url: `https://www.youtube.com/channel/${id}/live`, label: `YouTube · ${id}`, twitch: "" };
    }
    return { error: ERR_YOUTUBE };
  }

  if (host === "kick.com" || host === "www.kick.com") {
    if (!segs.length) return { error: ERR_KICK };
    const first = segs[0].toLowerCase();
    const second = (segs[1] || "").toLowerCase();
    if (first === "video" || first === "videos" || ["videos", "clips", "clip"].includes(second)) return { error: ERR_KICK_VOD };
    if (KICK_RESERVED.has(first) || !KICK_CHANNEL.test(first)) return { error: ERR_KICK };
    return { platform: "kick", id: first, url: `https://kick.com/${first}`, label: `Kick · ${first}`, twitch: "" };
  }
  return { error: ERR_PLATFORM };
}

function youtubeVideo(id: string): LiveLink | { error: string } {
  if (!YT_ID.test(id)) return { error: ERR_YOUTUBE };
  return { platform: "youtube", id, url: `https://www.youtube.com/watch?v=${id}`, label: `YouTube · ${id}`, twitch: "" };
}

/** A gravação foi feita pelo link da live (player escondido), não pela tela. */
export function isLinkLive(live: Pick<LiveSession, "capture">): boolean {
  return live.capture?.kind === "link" && typeof live.capture.url === "string" && live.capture.url.length > 0;
}
