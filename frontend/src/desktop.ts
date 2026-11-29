// Ponte com o app desktop (Electron). `window.clipador` so existe dentro do programa de Windows;
// no navegador (modo web) `desktop` e null e nada daqui e usado.
// O formato segue docs/desktop-contrato.md, secao 5.

export interface DesktopState {
  packaged: boolean;
  dataDir: string;
  logsDir: string;
  envFile: string;
  port: number;
  autoStart: boolean;
  closeToTray: boolean;
  gpu: { installed: boolean; dir: string; installing: boolean };
}

export type DesktopPathKind = "data" | "logs" | "exports" | "env" | "ready";

/** Tela ou janela que o programa pode gravar (miniatura em data URL). */
export interface CaptureSource {
  id: string;
  name: string;
  kind: "screen" | "window";
  thumbnail: string;
}
export type RecordingQuality = "720p30" | "1080p30" | "1080p60";
/** Área da live dentro da fonte, em frações da imagem (0 a 1). */
export interface CaptureCrop {
  x: number;
  y: number;
  w: number;
  h: number;
}
/** Plataforma de uma live gravada pelo link (o player toca escondido dentro do programa). */
export type LivePlatform = "twitch" | "youtube" | "kick";
/**
 * Partida de uma gravação. Tela ou janela: `sourceId` (de listCaptureSources). Link da live: `sourceUrl` (https da
 * Twitch, do YouTube ou da Kick); o programa toca a live num player escondido, sem som no PC.
 */
export interface RecordingStart {
  sessionId: number;
  sourceId?: string;
  sourceUrl?: string;
  sourceName: string;
  title: string;
  segmentSeconds: number;
  overlapSeconds: number;
  quality: RecordingQuality;
  crop: CaptureCrop | null;
}
/** Retomada de uma gravação que já existe no backend (POST /api/lives/{id}/resume) ou troca da fonte durante "reconnecting". */
export interface RecordingResume extends RecordingStart {
  /** Índice do próximo trecho e relógio da sessão, como o backend devolveu no resume. Faltam na troca de fonte. */
  nextIndex?: number;
  offset?: number;
}
export type RecordingStatus = "idle" | "starting" | "recording" | "reconnecting" | "stopping";
/** Predefinições de marca: F8 = 60/20 s, Shift+F8 = 30/10 s, Ctrl+F8 = 180/30 s (docs/gravacao-contrato-v2.md, seção 4). */
export type MarkPreset = "mark" | "short" | "long";
/** Aceleradores registrados de verdade no Windows; null = a tecla está em uso por outro programa. */
export interface RecordingShortcuts {
  mark: string | null;
  short: string | null;
  long: string | null;
  undo: string | null;
  /** F9 e F10: marcam o momento já com o rótulo "Bug" e "Polícia". Versões antigas do programa não mandam. */
  bug?: string | null;
  police?: string | null;
}
/** Saúde da captura medida na janela do gravador. Tempos em segundos. */
export interface RecordingHealth {
  fps: number | null;
  /** Nível do som em dBFS (0 = no máximo; −60 ou menos = silêncio). */
  audioDb: number | null;
  silentFor: number;
  frozenFor: number;
  black: boolean;
  /** null antes do primeiro pedaço de vídeo. */
  lastChunkAgo: number | null;
  sizeChanged: boolean;
  encoder: "hardware" | "software" | "unknown";
  codec: string;
  keyframeSec: number | null;
  warnings: string[];
}
export interface RecordingDisk {
  /** Bytes livres no disco da pasta de dados (null se o Windows não informou). */
  free: number | null;
  /** Horas de gravação que ainda cabem nesta qualidade. */
  hoursLeft: number | null;
}
export interface RecordingLastMark {
  n: number | null;
  t: number;
  label: string;
  merged: boolean;
  state: "sent" | "pending" | "error";
  message: string;
  /** A marca foi desfeita (Ctrl+Shift+F8 ou o botão Desfazer). */
  undone?: boolean;
}
export interface RecordingReconnect {
  attempt: number;
  nextInMs: number;
  reason: string;
}
/** Estado do player escondido no modo link. */
export type PlayerState = "loading" | "playing" | "ad" | "buffering" | "paused" | "offline" | "error";
export interface RecordingPlayer {
  platform: LivePlatform;
  state: PlayerState;
  /** Tamanho do vídeo que o player está tocando (0 ou null antes de começar). */
  width?: number | null;
  height?: number | null;
  message?: string;
}
/** Estado do gravador no processo principal (desktop/src/recorder.js), canal `clipador:recording`. */
export interface RecordingState {
  status: RecordingStatus;
  /** Formato antigo (só a tecla de marcar). O novo é `shortcuts`. */
  shortcut?: string | null;
  shortcuts?: RecordingShortcuts;
  last: { sessionId: number; status: "stopped" | "interrupted"; elapsed: number; bytes: number; segments: number; marks: number; message: string } | null;
  sessionId?: number;
  title?: string;
  sourceName?: string;
  /** "link": a live toca num player escondido do programa; "screen"/"window": captura da tela. */
  sourceKind?: "screen" | "window" | "link";
  /** Só no modo link. */
  player?: RecordingPlayer | null;
  quality?: RecordingQuality;
  elapsed?: number;
  bytes?: number;
  segments?: number;
  marks?: number;
  audio?: boolean | null;
  cropped?: boolean;
  width?: number;
  height?: number;
  fps?: number;
  warning?: string;
  error?: string;
  health?: RecordingHealth;
  disk?: RecordingDisk;
  /** Bytes gravados por minuto. */
  rate?: number;
  /** JPEG de ~320 px da área da live (data URL), a cada ~5 s. */
  preview?: string;
  lastMark?: RecordingLastMark | null;
  /** Marcas guardadas no diário do PC que o motor ainda não aceitou. */
  pendingMarks?: number;
  reconnect?: RecordingReconnect | null;
  /** A última marca ainda pode ser desfeita (até 10 s depois, se não foi juntada nem recusada). */
  canUndo?: boolean;
  /** Continuação de uma gravação que já existia: cancelar a partida nunca a apaga. */
  resumed?: boolean;
}
/** Resposta de markMoment: o mesmo formato de `lastMark`. */
export type MarkResult = RecordingLastMark;

export interface ClipadorDesktop {
  isDesktop: true;
  version: string;
  getState(): Promise<DesktopState>;
  /** Iniciar com o Windows. */
  setAutoStart(enabled: boolean): Promise<DesktopState>;
  /** Fechar a janela mantem o programa na bandeja. */
  setCloseToTray(enabled: boolean): Promise<DesktopState>;
  /** Escolhe a pasta de dados e reinicia o backend. */
  chooseDataDir(): Promise<{ changed: boolean; state: DesktopState }>;
  /** 1024 a 65535; reinicia o backend. */
  setPort(port: number): Promise<DesktopState>;
  openPath(kind: DesktopPathKind): Promise<void>;
  /** So http/https; abre no navegador padrao. */
  openExternal(url: string): Promise<void>;
  /** Dialogo nativo; devolve caminhos locais. */
  pickVideoFiles(): Promise<string[]>;
  /** Caminho de um arquivo arrastado para a janela. */
  getPathForFile(file: File): string;
  restartBackend(): Promise<void>;
  installGpuPack(): Promise<{ ok: boolean; message: string }>;
  onGpuProgress(cb: (line: string) => void): () => void;
  /** Bandeja ou notificacao pedem uma rota do painel. */
  onNavigate(cb: (path: string) => void): () => void;
  /** Telas e janelas abertas, para gravar a live. */
  listCaptureSources(): Promise<CaptureSource[]>;
  /** Imagem grande (até 1280×720) da fonte, para escolher a área da live. */
  capturePreview(sourceId: string): Promise<{ image: string; width: number; height: number }>;
  /** Comeca a gravar (a gravacao ja criada no backend); a gravacao continua com o painel fechado ou recarregado. */
  startRecording(options: RecordingStart): Promise<RecordingState>;
  /**
   * Continua uma gravação que já existe no backend (interrompida ou órfã), com o mesmo formato de startRecording.
   * Durante "reconnecting", troca a fonte (outra janela) sem encerrar a sessão.
   */
  resumeRecording(options: RecordingResume): Promise<RecordingState>;
  stopRecording(): Promise<RecordingState>;
  /** O mesmo que as teclas globais (F8, Shift+F8, Ctrl+F8): marca o instante atual da live. */
  markMoment(options?: { preset?: MarkPreset; label?: string }): Promise<MarkResult>;
  /** Desfaz a última marca (só nos primeiros 10 s, como Ctrl+Shift+F8). */
  undoMark(): Promise<unknown>;
  getRecording(): Promise<RecordingState>;
  onRecording(cb: (state: RecordingState) => void): () => void;
}

declare global {
  interface Window {
    clipador?: ClipadorDesktop;
  }
}

/** A ponte do app desktop, ou null no navegador. */
export const desktop: ClipadorDesktop | null = typeof window !== "undefined" && window.clipador?.isDesktop === true ? window.clipador : null;
export const isDesktop = desktop !== null;

/** Mantem a classe do <html> (posta pelo preload) de acordo com a ponte: o CSS do desktop depende dela. */
export function syncDesktopClass() {
  document.documentElement.classList.toggle("is-desktop", isDesktop);
}

/** Erros da ponte chegam como "Error invoking remote method 'x': Error: mensagem"; fica so a mensagem. */
export function desktopError(err: unknown): string {
  const raw = err instanceof Error ? err.message : typeof err === "string" ? err : "";
  const text = raw.replace(/^Error invoking remote method '[^']*':\s*/, "").replace(/^(Error:\s*)+/, "").trim();
  return text || "O programa não conseguiu concluir a ação. Tente de novo.";
}

/** Rota interna do painel pedida pelo programa: so caminhos da propria origem. */
export function isPanelPath(path: unknown): path is string {
  return typeof path === "string" && path.startsWith("/") && !path.startsWith("//") && !path.startsWith("/api/");
}

/** Caminhos locais dos arquivos de um arrastar-e-soltar (vazio fora do desktop ou se nao forem arquivos). */
export function droppedPaths(files: FileList | File[] | null | undefined): string[] {
  if (!desktop || !files) return [];
  const out: string[] = [];
  for (const file of Array.from(files)) {
    try {
      const path = desktop.getPathForFile(file);
      if (path && !out.includes(path)) out.push(path);
    } catch {
      // item que nao e um arquivo do disco (texto, imagem de uma pagina): ignorado
    }
  }
  return out;
}

// ---------------------------------------------------------------------------- arquivos soltos na janela
// Soltar videos em qualquer ponto da janela leva para "Adicionar video". Se o dialogo ja esta aberto ele
// recebe os caminhos na hora; senao ficam guardados ate ele abrir.
type DropListener = (paths: string[]) => void;
const dropListeners = new Set<DropListener>();
let pendingDrop: string[] = [];

/** Entrega os caminhos ao dialogo aberto; devolve false se nao ha nenhum ouvindo. */
export function offerDroppedPaths(paths: string[]): boolean {
  if (dropListeners.size === 0) return false;
  dropListeners.forEach((fn) => fn(paths));
  return true;
}
/** Guarda os caminhos para o proximo "Adicionar video" que abrir. */
export function stashDroppedPaths(paths: string[]) {
  pendingDrop = paths;
}
export function takePendingDrop(): string[] {
  const paths = pendingDrop;
  pendingDrop = [];
  return paths;
}
export function onDroppedPaths(fn: DropListener): () => void {
  dropListeners.add(fn);
  return () => {
    dropListeners.delete(fn);
  };
}

// ---------------------------------------------------------------------------- reinicio do backend
/** Espera o backend voltar a responder (GET /api/health) depois de um reinicio. */
export async function waitForBackend(timeoutMs = 90_000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  // da tempo de o processo antigo sair antes da primeira consulta
  await new Promise((r) => window.setTimeout(r, 700));
  while (Date.now() < deadline) {
    try {
      const res = await fetch("/api/health", { cache: "no-store", credentials: "same-origin" });
      if (res.ok) return true;
    } catch {
      // ainda fora do ar
    }
    await new Promise((r) => window.setTimeout(r, 600));
  }
  return false;
}
