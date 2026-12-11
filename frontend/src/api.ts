// Cliente da API do Clipador. Os tipos espelham backend/clipador/api/serializers.py.

export class ApiError extends Error {
  status: number;
  detail: string;
  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
    this.detail = detail;
  }
}

let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(fn: (() => void) | null) {
  onUnauthorized = fn;
}

function detailFrom(payload: unknown, status: number): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const d = (payload as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) {
      // erros de validação do FastAPI: [{loc, msg}] com mensagens em inglês do pydantic
      const msgs = d.map((item) => {
        const raw = String(item?.msg ?? "");
        // validadores próprios do motor já escrevem em português ("Value error, ...")
        if (raw.startsWith("Value error, ")) return raw.slice("Value error, ".length);
        const loc = Array.isArray(item?.loc)
          ? item.loc.filter((p: unknown) => p !== "body" && p !== "query" && p !== "path").join(" › ")
          : "";
        return loc ? `Valor inválido em “${loc}”.` : "Algum valor enviado é inválido.";
      });
      return Array.from(new Set(msgs)).join(" ");
    }
  }
  if (status === 413) return "O arquivo é grande demais para o servidor.";
  if (status === 502 || status === 503 || status === 504) return "O servidor do Clipador não respondeu. Verifique se ele está rodando.";
  return `Erro inesperado (${status}).`;
}

async function parse(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

type Query = Record<string, string | number | boolean | null | undefined>;

export function qs(params?: Query): string {
  if (!params) return "";
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

async function request<T>(method: string, path: string, body?: unknown, opts: { silent401?: boolean } = {}): Promise<T> {
  const init: RequestInit = { method, credentials: "same-origin", headers: {} };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body instanceof Blob) {
    init.body = body; // arquivo enviado como corpo da requisição (ex.: chat da live)
    (init.headers as Record<string, string>)["Content-Type"] = "application/octet-stream";
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    (init.headers as Record<string, string>)["Content-Type"] = "application/json";
  }
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch {
    throw new ApiError(0, "Não foi possível falar com o servidor do Clipador. Verifique se ele está rodando.");
  }
  const payload = await parse(res);
  if (!res.ok) {
    if (res.status === 401 && !opts.silent401) onUnauthorized?.();
    throw new ApiError(res.status, detailFrom(payload, res.status));
  }
  return payload as T;
}

const get = <T>(path: string, params?: Query) => request<T>("GET", path + qs(params));
const post = <T>(path: string, body?: unknown) => request<T>("POST", path, body ?? {});
const patch = <T>(path: string, body: unknown) => request<T>("PATCH", path, body);
const put = <T>(path: string, body: unknown) => request<T>("PUT", path, body);
const del = <T>(path: string) => request<T>("DELETE", path);

// ---------------------------------------------------------------------------- tipos
export interface User {
  id: number;
  username: string;
}
export interface AuthStatus {
  needs_setup: boolean;
  user: User | null;
}

export interface CaptionOptions {
  enabled?: boolean;
  style?: string;
  font?: string;
  size?: number;
  primary?: string;
  highlight?: string;
  outline?: string;
  position?: number;
  uppercase?: boolean;
  max_words?: number;
}

export interface Brand {
  has_logo?: boolean;
  cta_text?: string;
  cta_duration?: number;
  accent?: string;
  logo_position?: string;
  logo_width?: number;
  logo_opacity?: number;
  hook_background?: string;
  captions?: CaptionOptions;
  streamer?: Streamer;
  nametag?: NameTag;
}

export type StreamerPlatform = "twitch" | "kick" | "youtube" | "tiktok" | "instagram" | "outra";
export interface Streamer {
  name: string;
  handle: string;
  platform: StreamerPlatform;
  official: boolean;
}
export interface NameTag {
  enabled: boolean;
  position: "auto" | "top_left" | "top_right" | "bottom_left" | "bottom_right";
}
export type SourceRights = "own" | "authorized" | "third_party";

export interface Prefs {
  min_duration: number;
  max_duration: number;
  clips_per_video: number;
  priorities: string[];
  avoid_words: string[];
  themes: string;
  intensity: number;
  layout: string;
  fps: number;
  variant_min_days: number;
  reference_refresh_days: number;
  auto_render: boolean;
  clips_per_hour: number;
  glossary: [string, string][];
  cam_rect: Rect | null;
  source_rights: SourceRights;
  bleep: "off" | "start" | "all" | "mute_all";
  /** Chave de meta.edit_styles: "cortes" (direto, sem efeitos) ou "dinamico". */
  edit_style: string;
  /** Fração da altura da tela ocupada pela câmera no layout câmera + jogo (0,28 a 0,50). */
  cam_height: number;
  /** Quanto o chat demora para reagir ao lance, em segundos (3 a 40). */
  chat_lag_s: number;
  /** Espera mínima entre a live e a publicação, em horas (0 a 168). */
  publish_delay_hours: number;
  title_style: TitleStyle;
}
export type TitleStyle = "cortes" | "normal";

export interface Project {
  id: number;
  name: string;
  game: string;
  channel_name: string;
  niche: string;
  audience: string;
  language: string;
  tone: string;
  mode: "review" | "auto";
  prefs: Prefs;
  brand: Brand;
  created_at: string | null;
  video_count?: number;
  clip_count?: number;
}

export interface ProjectInput {
  name: string;
  game: string;
  channel_name: string;
  niche: string;
  audience: string;
  language: string;
  tone: string;
  mode: "review" | "auto";
  prefs: Partial<Prefs>;
  brand: Brand;
}

export type JobStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";
export interface Job {
  id: number;
  type: string;
  status: JobStatus;
  progress: number;
  stage: string;
  error: string;
  attempts: number;
  max_attempts: number;
  video_id: number | null;
  clip_id: number | null;
  cancel_requested: boolean;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  run_after: string | null;
  label?: string;
}

export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
  manual?: boolean;
  /** Veio da câmera marcada no projeto (prefs.cam_rect). */
  project?: boolean;
  hits?: number;
  samples?: number;
}

export type VideoStatus = "queued" | "processing" | "ready" | "failed" | "cancelled";
export interface VideoSummary {
  game_evidence?: string;
  selection?: { picos?: number; ia?: boolean; provedor?: string; aviso?: string; ajuste_por_resultados?: Record<string, number> };
  research?: string;
  clips_created?: number;
  chat?: ChatSummary;
  twitch?: TwitchClipsSummary;
}
/** Clipes que os espectadores fizeram da VOD na Twitch (dados públicos da API Helix). */
export interface TwitchClipsSummary {
  vod_id: string;
  titulo: string;
  canal: string;
  duracao_vod: number;
  /** Segundo da VOD em que este arquivo começa. */
  inicio_no_vod: number;
  /** Clipes cujo meio cai dentro deste vídeo. */
  clipes: number;
  clipes_na_vod: number;
  /** Clipes sobrepostos contam como um momento. */
  momentos: number;
  visualizacoes: number;
  buscado_em: string;
}
export interface ChatSummary {
  mensagens: number;
  inicio: number;
  fim: number;
  cobertura: number | null;
  formato: string;
  arquivo: string;
}
export interface Video {
  id: number;
  project_id: number;
  title: string;
  source_type: "upload" | "url" | "local";
  source_url: string;
  original_filename: string;
  size_bytes: number;
  duration: number;
  width: number;
  height: number;
  fps: number;
  has_audio: boolean;
  language: string;
  language_confidence: number;
  game: string;
  game_confidence: number;
  game_source: string;
  rights_confirmed: boolean;
  status: VideoStatus;
  stage: string;
  progress: number;
  error: string;
  facecam: Rect | null;
  summary: VideoSummary;
  created_at: string | null;
  stages: { key: string; label: string }[];
  has_file: boolean;
  clip_count: number | null;
  jobs?: Job[];
}

export interface Transcript {
  language: string;
  language_probability?: number;
  model?: string;
  device?: string;
  segments: { start: number; end: number; text: string }[];
}
export interface Signals {
  duration: number;
  curve: number[];
  peaks: { t: number; strength: number }[];
  cuts?: number[];
  chat?: boolean;
}

export interface Word {
  t0: number;
  t1: number;
  text: string;
}
export interface Hook {
  text: string;
  start: number;
  end: number;
  position?: number;
  uppercase?: boolean;
  background?: string;
  color?: string;
  font?: string;
  /** Fica na tela o corte inteiro (barra de título). */
  persistent?: boolean;
  /** Chave de meta.hook_styles: "outline", "card" ou "box". */
  style?: string;
}
/** Trecho em que a câmera do streamer ocupa a tela inteira (layout câmera + jogo). Tempos do corte, em s. */
export interface CamFocus {
  start: number;
  end: number;
}
export interface Teaser {
  enabled: boolean;
  start: number;
  end: number;
  sfx?: string;
}
export interface PlanNameTag {
  enabled: boolean;
  text: string;
  position: string;
}
export type BleepMode = "off" | "beep" | "mute";
export interface TextItem {
  text: string;
  start: number;
  end: number;
  position?: number;
}
export interface Zoom {
  t: number;
  duration: number;
  scale: number;
  ease: "punch" | "smooth";
}
export interface Sfx {
  t: number;
  name: string;
  gain_db: number;
}
export interface Feature {
  feature: string;
  value: string;
  source: string;
  evidence: string;
  sample: number;
  applied: boolean;
  confidence: string;
}
export interface Plan {
  version?: number;
  /** "horizontal" nos cortes longos 16:9. */
  format?: ClipFormat;
  profile?: string;
  kind?: string;
  intensity?: number;
  layout?: string;
  layout_reason?: string;
  layout_manual?: boolean;
  crop_manual?: boolean;
  crop?: { keyframes: [number, number][] };
  facecam?: Rect | null;
  captions?: CaptionOptions;
  words?: Word[];
  hook?: Hook | null;
  texts?: TextItem[];
  zooms?: Zoom[];
  sfx?: Sfx[];
  transitions?: { intro?: string; outro?: string };
  /** Nos cortes longos: mode "dead_time", com o tempo morto removido (removed_s) em `cuts` trechos. */
  silence?: { enabled?: boolean; max_pause?: number; keep?: [number, number][]; mode?: string; min_dead_s?: number; removed_s?: number; cuts?: number };
  audio?: { normalize?: boolean; denoise?: boolean; gain_db?: number; music_id?: number | null; music_gain_db?: number; tame_peaks?: boolean; bleep?: { mode: BleepMode; until: number } };
  brand?: { logo?: boolean; cta?: boolean };
  nametag?: PlanNameTag;
  teaser?: Teaser | null;
  cam_focus?: CamFocus[];
  /** Altura da faixa da câmera no layout câmera + jogo, em px de um quadro de 1920 (520 a 960). */
  split?: { cam_h: number };
  edit_style?: string;
  fps?: number;
  cover_t?: number;
  references?: {
    profile?: { id: number | null; game: string; sample: number; analyzed_at: string | null; reference_ids: number[] };
    features?: Feature[];
  } | null;
}

export interface ClipMeta {
  youtube?: { title?: string; description?: string; hashtags?: string[] };
  instagram?: { caption?: string; hashtags?: string[] };
  tiktok?: { caption?: string; hashtags?: string[] };
  cover_text?: string;
  source?: string;
  title_patterns?: string[];
}

export type ClipStatus = "candidate" | "rendering" | "rendered" | "failed";
export type ClipFormat = "vertical" | "horizontal";
export type Approval = "pending" | "approved" | "rejected";
export interface Clip {
  id: number;
  video_id: number;
  project_id: number;
  start: number;
  end: number;
  duration: number;
  output_duration: number;
  title: string;
  kind: string;
  kind_label: string;
  reason: string;
  score: number;
  signals: Record<string, unknown>;
  profile_key: string;
  profile_name: string;
  profile_reason: string;
  status: ClipStatus;
  approval: Approval;
  error: string;
  variant_of: number | null;
  variant_label: string;
  layout: string;
  layout_reason: string;
  has_output: boolean;
  has_cover: boolean;
  rendered_at: string | null;
  created_at: string | null;
  meta: ClipMeta;
  hook_text: string;
  caption_style: string;
  dirty: boolean;
  /** Corte vertical 9:16 (padrão) ou corte longo horizontal 16:9. Falta em backends antigos. */
  format?: ClipFormat;
  /** Onde e quando o corte foi (ou vai ser) postado sozinho. Falta em respostas que não trazem isso. */
  posting?: ClipPosting[];
}
export interface ClipPosting {
  id: number;
  platform: PlatformKey;
  platform_name: string;
  account: string;
  status: Publication["status"];
  /** Quando foi postado (publicado/enviado) ou quando vai ao ar (agendado). */
  at: string | null;
  url: string;
  error: string;
}
export interface ClipFull extends Clip {
  plan: Plan;
  /** `has_file`: o arquivo original ainda existe no disco (sem ele não dá para conferir o trecho nem renderizar). */
  video: { id: number; title: string; duration: number; width: number; height: number; game: string; facecam: Rect | null; has_file: boolean } | null;
  job: Job | null;
  variants: Clip[];
}
export interface ClipPatch {
  start?: number;
  end?: number;
  title?: string;
  kind?: string;
  plan?: Partial<Plan>;
  meta?: ClipMeta;
  resync_captions?: boolean;
}
/** Corte longo horizontal (POST /api/videos/{id}/long-cuts). Tempos em segundos do vídeo original. */
export interface LongCutInput {
  start: number;
  end: number;
  title: string;
  /** Tira os trechos sem fala e sem movimento na imagem. */
  remove_dead: boolean;
  /** Tempo mínimo (s) de um trecho morto para ele ser removido. */
  min_dead_s: number;
  render: boolean;
  /** Texto curto da miniatura (3 a 6 palavras). */
  thumb_text: string;
}
/** Trecho sugerido para um corte longo (uma sessão de jogo, uma história, um assunto). */
export interface LongCutSession {
  start: number;
  end: number;
  title?: string;
  label?: string;
  reason?: string;
  duration?: number;
  /** Começo do que é falado no trecho. */
  preview?: string;
  /** Duração que sobra depois de remover o tempo morto, quando o servidor calcula. */
  kept?: number;
  score?: number;
}
/** Resposta de GET /api/videos/{id}/long-cuts/suggest. `notice` é o aviso do servidor sobre como os trechos saíram. */
export interface LongCutSuggestions {
  sessions: LongCutSession[];
  notice: string;
}
export interface VariantInput {
  label?: string;
  caption_style?: string | null;
  caption_font?: string | null;
  hook_text?: string | null;
  intensity?: number | null;
  start_offset?: number;
}

export interface Reference {
  id: number;
  platform: string;
  external_id: string;
  url: string;
  title: string;
  channel_title: string;
  channel_url: string;
  published_at: string | null;
  duration: number;
  views: number | null;
  likes: number | null;
  comments: number | null;
  channel_subs: number | null;
  channel_median_views: number | null;
  views_per_day: number | null;
  engagement_rate: number | null;
  outlier_ratio: number | null;
  score: number;
  score_parts: Record<string, number | null>;
  game: string;
  language: string;
  scope: string;
  category: string;
  category_name: string;
  category_source: string;
  features: Record<string, unknown>;
  thumbnail_url: string;
  fetched_at: string | null;
  analyzed_at: string | null;
}
export interface ReferenceList {
  items: Reference[];
  disclosure: string;
  configured: boolean;
  games: { game: string; language: string; count: number; analyzed_at: string | null }[];
}
export interface DerivedItem {
  value: unknown;
  display?: string;
  label?: string;
  n?: number;
  apply?: boolean;
  confidence?: string;
  evidence?: string;
}
export interface ProfileValues {
  duration?: { min?: number; target?: number; max?: number };
  pre_roll?: number;
  post_roll?: number;
  captions?: CaptionOptions;
  zoom?: { style?: string; scale?: number; max?: number };
  sfx?: { hook?: string; peak?: string; gain_db?: number; max?: number };
  silence?: { enabled?: boolean; max_pause?: number };
  hook?: { enabled?: boolean; duration?: number; font?: string };
  transitions?: { intro?: string; outro?: string };
  notes?: string;
}
export interface Profile {
  id: number;
  key: string;
  name: string;
  game: string;
  language: string;
  sample_size: number;
  analyzed_at: string | null;
  updated_at: string | null;
  values: ProfileValues;
  base: ProfileValues;
  derived: Record<string, DerivedItem>;
  overrides: Record<string, unknown>;
  features: Feature[];
  references: Reference[];
  disclosure?: string;
}

export type PlatformKey = "youtube" | "instagram" | "tiktok";
export interface Account {
  id: number;
  platform: PlatformKey;
  platform_name: string;
  label: string;
  username: string;
  external_id: string;
  status: string;
  status_detail: string;
  project_id: number | null;
  timezone: string;
  daily_limit: number;
  min_interval_minutes: number;
  slots: string[];
  weekdays: number[];
  auto_publish: boolean;
  paused: boolean;
  options: Record<string, unknown>;
  scopes: string;
  created_at: string | null;
}
export interface PlatformInfo {
  key: PlatformKey;
  name: string;
  configured: boolean;
  redirect_uri: string;
  notes: string[];
  env: string[];
  /** Painel de desenvolvedor onde o app da plataforma é criado. */
  console_url?: string;
  console_label?: string;
  /** Passo a passo para criar o app (assistente de conexão). */
  steps?: string[];
  /** O que esperar da plataforma depois de conectar. */
  limits?: string[];
  /** Campos do app (os mesmos de Configurações › Chaves). Segredos vêm só com `configured`. */
  app_fields?: IntegrationField[];
}
export interface AccountsResponse {
  accounts: Account[];
  platforms: PlatformInfo[];
  timezones: string[];
  /** O arquivo de configuração aceita gravar as chaves do app. */
  app_writable?: boolean;
}
export interface OAuthAttempt {
  platform: string;
  status: "pending" | "ok" | "error";
  message: string;
  names: string;
}
export interface AccountPatch {
  label?: string;
  project_id?: number;
  clear_project?: boolean;
  timezone?: string;
  daily_limit?: number;
  min_interval_minutes?: number;
  slots?: string[];
  weekdays?: number[];
  auto_publish?: boolean;
  paused?: boolean;
  options?: Record<string, unknown>;
}
export interface TikTokInfo {
  creator_username?: string;
  creator_nickname?: string;
  privacy_level_options?: string[];
  comment_disabled?: boolean;
  duet_disabled?: boolean;
  stitch_disabled?: boolean;
  max_video_post_duration_sec?: number;
}

export type PublicationStatus =
  | "pending_approval"
  | "scheduled"
  | "queued"
  | "publishing"
  | "published"
  | "sent_to_inbox"
  | "needs_action"
  | "ready_manual"
  | "failed"
  | "cancelled";
export interface PublicationMetrics {
  views: number | null;
  likes: number | null;
  comments: number | null;
  shares: number | null;
  extra: Record<string, unknown>;
  collected_at: string;
}
export interface Publication {
  id: number;
  clip_id: number;
  account_id: number | null;
  platform: PlatformKey;
  platform_name: string;
  mode: "api" | "manual";
  title: string;
  description: string;
  hashtags: string[];
  options: Record<string, unknown>;
  scheduled_at: string | null;
  status: PublicationStatus;
  attempts: number;
  last_error: string;
  external_id: string;
  external_url: string;
  detail: string;
  has_export: boolean;
  published_at: string | null;
  created_at: string | null;
  clip_title: string;
  clip_has_cover: boolean;
  account_label: string;
  metrics?: PublicationMetrics | null;
}
export interface PublicationInput {
  clip_id: number;
  platform: PlatformKey;
  account_id?: number | null;
  mode: "api" | "manual";
  scheduled_at?: string | null;
  publish_now?: boolean;
  title?: string;
  description?: string;
  hashtags?: string[];
}
export interface PublicationPatch {
  scheduled_at?: string;
  title?: string;
  description?: string;
  hashtags?: string[];
}

export interface Notification {
  id: number;
  level: "info" | "warning" | "action";
  title: string;
  body: string;
  link: string;
  read: boolean;
  created_at: string | null;
}

export interface StorageUsage {
  videos_bytes: number;
  clips_bytes: number;
  temp_bytes: number;
  lives_bytes?: number;
  exports_bytes?: number;
  models_bytes: number;
  used_bytes: number;
  limit_bytes: number;
  disk_free_bytes: number;
}
export interface Dashboard {
  counts: {
    projects: number;
    videos: number;
    videos_processing: number;
    clips: number;
    clips_pending_review: number;
    published_7d: number;
    scheduled: number;
    accounts: number;
    accounts_attention: number;
  };
  active_jobs: Job[];
  upcoming: Publication[];
  attention: Publication[];
  unread_notifications: number;
  automation_paused: boolean;
  storage: StorageUsage;
}

export interface Settings {
  automation_paused: boolean;
  default_timezone: string;
  base_url: string;
  integrations: { youtube_research: boolean; youtube_oauth: boolean; instagram_oauth: boolean; tiktok_oauth: boolean; anthropic: boolean; twitch_clips: boolean };
  ai: {
    provider: string;
    model: string;
    detail: string;
    vision_provider: string;
    vision_model: string;
    whisper_model: string;
    whisper_device: string;
  };
  media: { encoder: string; render_fps: number };
  limits: {
    max_upload_gb: number;
    storage_limit_gb: number;
    max_video_hours: number;
    monthly_budget_usd: number;
    youtube_daily_quota: number;
    youtube_search_daily_calls: number;
    youtube_upload_daily_calls: number;
  };
  storage: StorageUsage;
  /** Backend iniciado pelo app desktop (CLIPADOR_DESKTOP=1). Falta em backends antigos. */
  desktop?: boolean;
  /** Aceleração por placa NVIDIA. Falta em backends antigos. */
  gpu?: GpuInfo;
}
export interface GpuInfo {
  device_count: number;
  /** Bibliotecas CUDA presentes: a transcrição roda na placa. */
  cuda_libs: boolean;
  /** Codificação de vídeo pela placa (não depende das bibliotecas CUDA). */
  nvenc: boolean;
  gpu_dir?: string | null;
  detail: string;
}

// Formulário de chaves e ajustes (GET/PUT /api/settings/integrations).
export interface IntegrationField {
  key: string;
  label: string;
  /** Campo secreto: o valor guardado nunca volta (`value` é null); só `configured`. */
  secret: boolean;
  configured: boolean;
  /** Valor em uso (campos não secretos); quando nada foi salvo é o valor padrão. */
  value: string | number | boolean | null;
  /** Valor padrão, como texto. */
  placeholder?: string;
  type: "text" | "number" | "select";
  options?: { value: string; label: string }[];
  /** Faixa aceita nos campos numéricos. */
  min?: number | null;
  max?: number | null;
  help?: string;
  /** A chave está gravada no arquivo de configuração. */
  in_file?: boolean;
  /** Uma variável de ambiente real com o mesmo nome vence o valor do arquivo. */
  overridden?: boolean;
  /** Texto pronto do aviso acima (vazio quando não se aplica). */
  notice?: string;
}
export interface IntegrationGroup {
  key: string;
  label: string;
  help?: string;
  doc_anchor?: string;
  fields: IntegrationField[];
}
export interface Integrations {
  env_file: string;
  writable: boolean;
  groups: IntegrationGroup[];
}
// IA pelo painel (backend/clipador/api/ia.py): gasto do mês, teste da chave e "Refazer com IA".
export interface AiStatus {
  provider: string;
  model: string;
  /** Provedor pago (Anthropic): o gasto conta no limite mensal. */
  paid: boolean;
  detail: string;
  key_configured: boolean;
  anthropic_model: string;
  spent_usd: number;
  /** 0 = sem limite. */
  budget_usd: number;
  remaining_usd: number | null;
  budget_reached: boolean;
  month_start: string | null;
  /** Uma variável de ambiente do sistema define o limite: o valor salvo pelo painel não vale. */
  budget_overridden: boolean;
}
export type AiKeyStatus = "ok" | "no_key" | "invalid_key" | "no_credit" | "no_permission" | "model_not_found" | "rate_limited" | "offline" | "unavailable" | "budget" | "error";
export interface AiKeyTest {
  ok: boolean;
  status: AiKeyStatus;
  message: string;
  model: string;
  cost_usd: number;
  spend?: AiStatus;
}
export interface AiEstimate {
  provider: string;
  model: string;
  paid: boolean;
  calls: number;
  usd: number;
  usd_high: number;
  items: { key: string; label: string; calls: number; input_tokens: number; output_tokens: number; usd: number }[];
  spent_usd: number;
  budget_usd: number;
  remaining_usd: number | null;
  budget_reached: boolean;
  fits_budget: boolean;
  basis: string;
}
export interface VideoAiPreview {
  estimate: AiEstimate;
  replace: { id: number; title: string; start: number; end: number; status: string; approval: string }[];
  kept: { approved: number; published: number; manual: number; other: number };
}
export interface ClipAiPreview {
  estimate: AiEstimate;
  /** Motivo de a IA não poder mexer neste corte ("" = pode). */
  blocked: string;
}
export interface ClipAiResult {
  clip: ClipFull;
  changed: string[];
  needs_render: boolean;
  cost_usd: number;
  notes: string[];
  spend: AiStatus;
}

export interface Usage {
  month_start: string | null;
  ai: { cost_usd_month: number; budget_usd: number; by_provider: { provider: string; tokens: number; cost_usd: number }[]; note: string };
  youtube: { search_calls_24h: number; search_limit: number; units_24h: number; units_limit: number; uploads_24h: number; uploads_limit: number };
  processing: { transcribed_minutes_month: number; rendered_minutes_month: number };
  storage: StorageUsage;
  /** Estimativa de custo de IA por hora de vídeo e por corte (pode faltar em backends antigos). */
  estimate?: { provider: string; per_video_hour_usd: number; per_clip_usd: number; basis: string };
}

export interface MetricRow {
  publication_id: number;
  clip_id: number;
  title: string;
  platform: PlatformKey;
  url: string;
  published_at: string | null;
  views: number;
  likes: number | null;
  comments: number | null;
  shares: number | null;
  extra: Record<string, unknown>;
  views_per_day: number;
  collected_at: string | null;
  game: string;
  duration: string;
  opening: string;
  caption_style: string;
  profile: string;
  kind: string;
  layout: string;
}
export interface MetricGroup {
  value: string;
  n: number;
  median_views: number;
  mean_views: number;
  median_views_per_day: number;
  confidence: string;
}
export interface Metrics {
  total: number;
  rows: MetricRow[];
  comparison: Record<string, { label: string; groups: MetricGroup[] }>;
  hypotheses: { dimension: string; text: string; caveat: string }[];
  disclaimer: string;
}

// ---------------------------------------------------------------------------- painel de desempenho
export interface DashPlatformCell {
  publication_id: number;
  status: string;
  url: string;
  published_at: string | null;
  scheduled_at: string | null;
  views: number | null;
  likes: number | null;
  comments: number | null;
  shares: number | null;
  extra: Record<string, number | string | null>;
  collected_at: string | null;
  /** [quando, visualizações], um ponto por coleta (no máximo um por hora). */
  history: [string, number][];
}

export interface DashVideo {
  clip_id: number;
  title: string;
  has_cover: boolean;
  rendered_at: string | null;
  first_published_at: string;
  views: number;
  likes: number;
  comments: number;
  shares: number;
  platforms: Partial<Record<PlatformKey, DashPlatformCell>>;
}

export interface DashPlatform {
  key: PlatformKey;
  name: string;
  posts: number;
  with_metrics: number;
  inbox: number;
  views: number;
  likes: number;
  comments: number;
  shares: number;
  connected: boolean;
  account: string;
  extra: Record<string, number>;
}

export interface PerformanceDashboard {
  days: number;
  updated_at: string | null;
  next_post_at: string | null;
  totals: { views: number; likes: number; comments: number; shares: number; videos: number; posts: number; scheduled: number };
  platforms: DashPlatform[];
  series: { dates: string[] } & Record<PlatformKey, number[]>;
  videos: DashVideo[];
}

export interface MusicTrack {
  id: number;
  name: string;
  license_note: string;
  licensed: boolean;
  created_at: string | null;
}

export interface PlatformSpec {
  min_s: number;
  max_s: number;
  max_bytes: number;
  min_fps: number;
  max_fps: number;
  codecs: string[];
  note: string;
}
export interface Meta {
  layouts: Record<string, string>;
  caption_styles: Record<string, string>;
  hook_styles: Record<string, string>;
  edit_styles: Record<string, string>;
  fonts: string[];
  sfx: Record<string, string>;
  kinds: Record<string, string>;
  profiles: Record<string, string>;
  platforms: Record<PlatformKey, string>;
  specs: Record<PlatformKey, PlatformSpec>;
  kind_to_profile: Record<string, string>;
  default_prefs: Prefs;
  profile_bases: Record<string, { duration: { min: number; target: number; max: number }; notes: string }>;
}

// ---------------------------------------------------------------------------- gravação de live (backend: api/lives.py)
// Contrato: docs/gravacao-contrato-v2.md. "orphan" = o motor reiniciou e ainda espera o programa dar sinal.
export type LiveStatus = "recording" | "orphan" | "stopped" | "interrupted";
export interface LiveSegment {
  index: number;
  file: string;
  start: number;
  duration: number;
  state: "open" | "processing" | "closed" | "discarded";
  video_id: number | null;
  final?: boolean;
  fixed?: string;
  error?: string;
  damaged?: boolean;
}
/** "done" é o nome antigo de "extracted" (gravações de antes da v2). */
export type LiveMarkStatus = "suggested" | "waiting" | "extracted" | "clip_ready" | "failed" | "cancelled" | "dismissed" | "done";
export type LiveMarkSource = "key" | "panel" | "tray" | "chat";
export interface LiveMark {
  n: number;
  t: number;
  /** Segundos antes e depois do instante marcado (padrão 60/20). Faltam em marcas antigas. */
  before?: number;
  after?: number;
  label?: string;
  source?: LiveMarkSource;
  client_id?: string;
  status: LiveMarkStatus;
  /** Força da sugestão do chat (z do detector: quantas vezes acima do normal da live). */
  score?: number | null;
  /** Motivo da sugestão do chat, em palavras ("O chat explodiu de rir: 70 mensagens de 40 pessoas em 10 s"). */
  reason?: string;
  video_id: number | null;
  error: string;
  at: string;
}
export interface LiveVideo {
  id: number;
  title: string;
  kind: "segment" | "mark" | "";
  index: number | null;
  mark: number | null;
  status: VideoStatus;
  stage: string;
  progress: number;
  error: string;
  duration: number;
  clips: number;
  clips_ready: number;
}
export type LiveChatStatus = "off" | "connecting" | "live" | "error";
/** Chat da Twitch lido ao vivo (anônimo, só leitura). `messages`/`suggestions` são contagens. */
export interface LiveChat {
  platform: "twitch" | "youtube";
  channel: string;
  enabled: boolean;
  status: LiveChatStatus;
  messages?: number;
  suggestions?: number;
  error?: string;
}
/** Como a live é gravada. No modo link o motor guarda o link normalizado e a plataforma (sem área da live). */
export interface LiveCapture {
  crop: { x: number; y: number; w: number; h: number } | null;
  fps: number;
  kind?: "screen" | "link";
  url?: string;
  platform?: "twitch" | "youtube" | "kick";
}
export interface LiveSession {
  id: number;
  project_id: number;
  title: string;
  source_label: string;
  status: LiveStatus;
  segment_seconds: number;
  overlap_seconds: number;
  capture: LiveCapture;
  elapsed: number;
  started_at: string | null;
  ended_at: string | null;
  /** Último sinal do programa (heartbeat, trecho ou marca). Falta em backends antigos. */
  last_seen_at?: string | null;
  chat?: LiveChat | null;
  /** Bytes da gravação bruta (seg-*) ainda no disco: o que "Liberar espaço" apaga. */
  raw_bytes?: number;
  /** Partes e marcas ainda sendo cortadas. */
  pending?: number;
  marks: LiveMark[];
  segments: LiveSegment[];
  clips: number;
  clips_ready: number;
  has_files: boolean;
  folder?: string;
  videos?: LiveVideo[];
}
export interface LiveInput {
  project_id: number;
  title: string;
  source_label: string;
  segment_seconds: number;
  capture: { crop: { x: number; y: number; w: number; h: number } | null; fps: number };
  /** "link": o programa toca a live num player escondido; padrão "screen" (tela ou janela). */
  source_kind?: "screen" | "link";
  /** Link https da live (Twitch, YouTube ou Kick), só com source_kind "link". */
  source_url?: string;
  rights_confirmed: boolean;
  /** Login do canal da Twitch cujo chat é lido ao vivo. */
  chat_channel?: string;
  chat_enabled?: boolean;
}
/** Corte de uma live: `live_start` é o instante no relógio da gravação. */
export interface LiveClip extends Clip {
  live_start: number;
  origin: "mark" | "segment";
  mark_n: number | null;
}
export interface LiveResume {
  status: "recording";
  next_index: number;
  offset: number;
}
export interface LiveMarkResult {
  mark: LiveMark;
  merged: boolean;
  duplicate: boolean;
}

// ---------------------------------------------------------------------------- chamadas

// ---------------------------------------------------------------------------- Fábrica de Histórias e IA local (do Clipador Pro Mark 3)
export interface StoryVoice {
  id: string;
  label: string;
  engine: "kokoro" | "piper" | "edge";
  gender: "F" | "M";
  online: boolean;
  installed: boolean;
  download_mb: number;
}
export interface StoryOptions {
  genres: { id: string; label: string }[];
  voices: StoryVoice[];
  default_voice: string;
  caption_styles: { id: string; label: string }[];
  backgrounds: { name: string; size_mb: number }[];
  ai: { provider: string; model: string; detail: string };
}
export interface StoryParams {
  genre: string;
  premise: string;
  voice: string;
  speed: number;
  minutes: number;
  cuts: number;
  allow_online: boolean;
  caption_style: string;
  highlight: string;
  background: string;
}
export interface StoryCut {
  n: number;
  start: number;
  end: number;
  duration: number;
  hook: string;
  category: string;
  title: string;
  description: string;
}
export interface Story {
  id: number;
  title: string;
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  params: Partial<StoryParams>;
  synopsis: string;
  description: string;
  hashtags: string;
  duration: number;
  words: number;
  engine: string;
  ai_model: string;
  error: string;
  job: { id: number; status: string; progress: number; stage: string; error: string } | null;
  has_full: boolean;
  cuts: StoryCut[];
  export_dir: string;
  created_at: string | null;
  finished_at: string | null;
}
export interface LocalAiStatus {
  hardware: {
    os: string;
    cpu: string;
    threads: number;
    ram_total_gb: number;
    ram_free_gb: number;
    disk_free_gb: number;
    gpu_vendor: string;
    gpus: string[];
    vram_gb: number;
    recommended_text: string;
    recommended_vision: string;
    notes: string[];
  };
  ollama: { running: boolean; url: string; installed: { name: string; size_gb: number }[] };
  catalog: { name: string; size_gb: number; kind: "text" | "vision"; desc: string; recommended: boolean; installed: boolean }[];
  confirm_above_gb: number;
  pulls: { job_id: number; model: string; progress: number; stage: string; status: string }[];
  in_use: { provider: string; model: string };
}
export interface ShutdownState {
  armed: boolean;
  armed_at: string | null;
  fired_at: string | null;
  pending: number;
  delay_seconds: number;
  cancelled?: boolean;
}

export const api = {
  // autenticação
  authStatus: () => request<AuthStatus>("GET", "/api/auth/status", undefined, { silent401: true }),
  setup: (username: string, password: string) =>
    request<{ user: User }>("POST", "/api/auth/setup", { username, password }, { silent401: true }),
  login: (username: string, password: string) =>
    request<{ user: User }>("POST", "/api/auth/login", { username, password }, { silent401: true }),
  logout: () => post<{ ok: boolean }>("/api/auth/logout"),
  changePassword: (current: string, next: string) => post<{ ok: boolean }>("/api/auth/password", { current, new: next }),

  meta: () => get<Meta>("/api/meta"),

  // gravação de live (o programa grava; o backend organiza os trechos e os momentos marcados)
  lives: () => get<LiveSession[]>("/api/lives"),
  live: (id: number) => get<LiveSession>(`/api/lives/${id}`),
  createLive: (body: LiveInput) => post<LiveSession>("/api/lives", body),
  stopLive: (id: number, body: { elapsed?: number; status?: "stopped" | "interrupted" }) =>
    post<LiveSession>(`/api/lives/${id}/stop`, body),
  deleteLiveFiles: (id: number) => del<LiveSession>(`/api/lives/${id}/files`),
  deleteLive: (id: number) => del<{ ok: boolean }>(`/api/lives/${id}`),
  resumeLive: (id: number) => post<LiveResume>(`/api/lives/${id}/resume`, {}),
  liveClips: (id: number) => get<LiveClip[]>(`/api/lives/${id}/clips`),
  patchLiveMark: (id: number, n: number, body: { label?: string; before?: number; after?: number }) =>
    patch<LiveMark>(`/api/lives/${id}/marks/${n}`, body),
  deleteLiveMark: (id: number, n: number) => del<LiveMark>(`/api/lives/${id}/marks/${n}`),
  acceptLiveMark: (id: number, n: number) => post<LiveMark>(`/api/lives/${id}/marks/${n}/accept`),
  dismissLiveMark: (id: number, n: number) => post<LiveMark>(`/api/lives/${id}/marks/${n}/dismiss`),

  // projetos
  projects: () => get<Project[]>("/api/projects"),
  createProject: (body: ProjectInput) => post<Project>("/api/projects", body),
  updateProject: (id: number, body: ProjectInput) => put<Project>(`/api/projects/${id}`, body),
  deleteProject: (id: number) => del<{ ok: boolean }>(`/api/projects/${id}`),
  uploadLogo: (id: number, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<Project>("POST", `/api/projects/${id}/logo`, fd);
  },
  deleteLogo: (id: number) => del<Project>(`/api/projects/${id}/logo`),

  // vídeos
  videos: (projectId?: number | null) => get<Video[]>("/api/videos", { project_id: projectId || undefined }),
  video: (id: number) => get<Video>(`/api/videos/${id}`),
  importVideo: (body: { project_id: number; url?: string; local_path?: string; title?: string; game?: string; rights_confirmed: boolean }) =>
    post<Video>("/api/videos/import", body),
  patchVideo: (id: number, body: { title?: string; game?: string; language?: string; facecam?: Rect; clear_facecam?: boolean }) =>
    patch<Video>(`/api/videos/${id}`, body),
  reprocessVideo: (id: number, stage: "ingest" | "transcribe" | "analyze" | "select" | "render", language?: string) =>
    post<Video>(`/api/videos/${id}/reprocess`, { stage, language: language || undefined }),
  cancelVideo: (id: number) => post<{ cancelled_jobs: number }>(`/api/videos/${id}/cancel`),
  deleteVideo: (id: number) => del<{ ok: boolean }>(`/api/videos/${id}`),
  transcript: (id: number) => get<Transcript>(`/api/videos/${id}/transcript`),
  signals: (id: number, points = 600) => get<Signals>(`/api/videos/${id}/signals`, { points }),
  uploadChat: (id: number, file: File) => request<{ chat: ChatSummary; video: Video }>("POST", `/api/videos/${id}/chat` + qs({ filename: file.name }), file),
  deleteChat: (id: number) => del<{ video: Video }>(`/api/videos/${id}/chat`),
  fetchTwitchClips: (id: number, url: string, offset: number) =>
    post<{ twitch: TwitchClipsSummary; video: Video }>(`/api/videos/${id}/twitch-clips`, { url, offset }),
  deleteTwitchClips: (id: number) => del<{ video: Video }>(`/api/videos/${id}/twitch-clips`),

  // cortes
  clips: (params: { video_id?: number; project_id?: number | null; approval?: string; status?: string } = {}) =>
    get<Clip[]>("/api/clips", params),
  clip: (id: number) => get<ClipFull>(`/api/clips/${id}`),
  createClip: (videoId: number, body: { start: number; end: number; title: string; kind: string; hook_text: string; render: boolean }) =>
    post<ClipFull>(`/api/videos/${videoId}/clips`, body),
  patchClip: (id: number, body: ClipPatch) => patch<Clip & { plan: Plan }>(`/api/clips/${id}`, body),
  renderClip: (id: number, refreshMeta = false) => post<{ job: Job }>(`/api/clips/${id}/render`, { refresh_meta: refreshMeta }),
  cancelClip: (id: number) => post<{ cancelled_jobs: number }>(`/api/clips/${id}/cancel`),
  approveClip: (id: number) => post<Clip & { scheduled: number; auto_accounts?: boolean }>(`/api/clips/${id}/approve`),
  rejectClip: (id: number) => post<Clip>(`/api/clips/${id}/reject`),
  createVariant: (id: number, body: VariantInput) => post<ClipFull>(`/api/clips/${id}/variant`, body),
  createLongCut: (videoId: number, body: LongCutInput) =>
    post<ClipFull | { clip: ClipFull }>(`/api/videos/${videoId}/long-cuts`, body).then((res) => (res && "clip" in res ? res.clip : res)),
  suggestLongCuts: (videoId: number) => get<unknown>(`/api/videos/${videoId}/long-cuts/suggest`).then(suggestionsFrom),
  deleteClip: (id: number) => del<{ ok: boolean }>(`/api/clips/${id}`),

  // referências e perfis
  references: (params: { game?: string; language?: string; category?: string; limit?: number } = {}) =>
    get<ReferenceList>("/api/references", params),
  refreshReferences: (game: string, language: string) => post<{ job: Job }>("/api/references/refresh", { game, language }),
  profiles: (game?: string) => get<Profile[]>("/api/profiles", { game }),
  profile: (id: number) => get<Profile>(`/api/profiles/${id}`),
  patchProfile: (id: number, body: { derived_apply?: Record<string, boolean>; overrides?: Record<string, unknown> }) =>
    patch<Profile>(`/api/profiles/${id}`, body),

  // contas
  accounts: () => get<AccountsResponse>("/api/accounts"),
  oauthStart: (platform: PlatformKey) => post<{ url: string; attempt?: string }>(`/api/oauth/${platform}/start`),
  oauthAttempt: (attempt: string) => get<OAuthAttempt>(`/api/oauth/attempts/${encodeURIComponent(attempt)}`),
  instagramToken: (token: string) => post<{ connected: string }>("/api/accounts/instagram/token", { token }),
  patchAccount: (id: number, body: AccountPatch) => patch<Account>(`/api/accounts/${id}`, body),
  deleteAccount: (id: number) => del<{ ok: boolean }>(`/api/accounts/${id}`),
  tiktokInfo: (id: number) => get<TikTokInfo>(`/api/accounts/${id}/tiktok-info`),
  nextSlot: (id: number) => get<{ scheduled_at: string; timezone: string }>(`/api/accounts/${id}/next-slot`),

  // publicações
  publications: (params: { status?: string; clip_id?: number; start?: string; end?: string; limit?: number } = {}) =>
    get<Publication[]>("/api/publications", params),
  createPublication: (body: PublicationInput) => post<Publication>("/api/publications", body),
  patchPublication: (id: number, body: PublicationPatch) => patch<Publication>(`/api/publications/${id}`, body),
  approvePublication: (id: number) => post<Publication>(`/api/publications/${id}/approve`),
  cancelPublication: (id: number) => post<Publication>(`/api/publications/${id}/cancel`),
  retryPublication: (id: number) => post<Publication>(`/api/publications/${id}/retry`),
  markPosted: (id: number, url: string) => post<Publication>(`/api/publications/${id}/mark-posted`, { url }),
  toManual: (id: number) => post<Publication>(`/api/publications/${id}/to-manual`),

  // sistema
  dashboard: () => get<Dashboard>("/api/dashboard"),
  jobs: (params: { active?: boolean; limit?: number } = {}) => get<Job[]>("/api/jobs", params),
  cancelJob: (id: number) => post<Job>(`/api/jobs/${id}/cancel`),
  retryJob: (id: number) => post<Job>(`/api/jobs/${id}/retry`),
  notifications: (params: { unread?: boolean; limit?: number } = {}) => get<Notification[]>("/api/notifications", params),
  readNotification: (id: number) => post<{ ok: boolean }>(`/api/notifications/${id}/read`),
  readAllNotifications: () => post<{ ok: boolean }>("/api/notifications/read-all"),
  settings: () => get<Settings>("/api/settings"),
  patchSettings: (body: { automation_paused?: boolean; default_timezone?: string }) => patch<Settings>("/api/settings", body),
  integrations: () => get<Integrations>("/api/settings/integrations"),
  /** string = gravar; null ou "" = remover do arquivo; chave ausente = não mexer. */
  saveIntegrations: (values: Record<string, string | null>) => put<Integrations>("/api/settings/integrations", { values }),
  usage: () => get<Usage>("/api/usage"),
  aiStatus: () => get<AiStatus>("/api/ai/status"),
  aiTestKey: () => post<AiKeyTest>("/api/ai/test-key"),
  videoAiPreview: (id: number) => get<VideoAiPreview>(`/api/videos/${id}/ai-redo`),
  videoAiRedo: (id: number, replacePending = true) =>
    post<{ video: Video; replaced: number; estimate: AiEstimate }>(`/api/videos/${id}/ai-redo`, { replace_pending: replacePending }),
  clipAiPreview: (id: number) => get<ClipAiPreview>(`/api/clips/${id}/ai-texts`),
  clipAiTexts: (id: number) => post<ClipAiResult>(`/api/clips/${id}/ai-texts`),
  metrics: (params: { project_id?: number | null; days?: number } = {}) => get<Metrics>("/api/metrics", params),
  collectMetrics: () => post<{ job: Job }>("/api/metrics/collect"),
  performance: (days: number) => get<PerformanceDashboard>("/api/metrics/dashboard", { days }),
  music: () => get<MusicTrack[]>("/api/music"),
  uploadMusic: (file: File, name: string, licenseNote: string, licensed: boolean) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("name", name);
    fd.append("license_note", licenseNote);
    fd.append("licensed", licensed ? "true" : "false");
    return request<{ id: number; name: string }>("POST", "/api/music", fd);
  },
  deleteMusic: (id: number) => del<{ ok: boolean }>(`/api/music/${id}`),

  // Fábrica de Histórias
  storyOptions: () => get<StoryOptions>("/api/stories/options"),
  stories: () => get<Story[]>("/api/stories"),
  story: (id: number) => get<Story>(`/api/stories/${id}`),
  createStory: (body: StoryParams) => post<Story>("/api/stories", body),
  cancelStory: (id: number) => post<Story>(`/api/stories/${id}/cancel`),
  retryStory: (id: number) => post<Story>(`/api/stories/${id}/retry`),
  deleteStory: (id: number) => del<{ ok: boolean }>(`/api/stories/${id}`),
  storyScript: async (id: number) => {
    const res = await fetch(`/api/stories/${id}/script`, { credentials: "same-origin" });
    if (!res.ok) throw new ApiError(res.status, "O roteiro ainda não foi escrito.");
    return res.text();
  },
  storyFullUrl: (id: number) => `/api/stories/${id}/full`,
  storyCutUrl: (id: number, n: number) => `/api/stories/${id}/cuts/${n}`,
  voicePreview: async (voice: string, speed: number) => {
    const res = await fetch("/api/stories/voice-preview", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ voice, speed }),
    });
    if (!res.ok) throw new ApiError(res.status, detailFrom(await parse(res), res.status));
    return res.blob();
  },
  uploadStoryBackground: (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<{ name: string; size_mb: number }>("POST", "/api/stories/backgrounds", fd);
  },
  deleteStoryBackground: (name: string) => del<{ ok: boolean }>(`/api/stories/backgrounds/${encodeURIComponent(name)}`),

  // IA local (hardware e modelos do Ollama)
  localAi: () => get<LocalAiStatus>("/api/local-ai"),
  pullModel: (model: string, confirmLarge: boolean) =>
    post<{ job_id: number; model: string; size_gb: number }>("/api/local-ai/pull", { model, confirm_large: confirmLarge }),

  // desligar o PC quando a fila terminar
  shutdownState: () => get<ShutdownState>("/api/system/shutdown-when-idle"),
  armShutdown: (on: boolean) => put<ShutdownState>("/api/system/shutdown-when-idle", { on }),
  cancelShutdown: () => post<ShutdownState>("/api/system/shutdown-when-idle/cancel"),
};

/**
 * Aceita a lista pura ou um objeto com a lista ({sessions}, {suggestions} ou {items}) e o aviso do servidor
 * ({aviso}); ignora itens sem tempos válidos.
 */
function suggestionsFrom(payload: unknown): LongCutSuggestions {
  const box = payload && typeof payload === "object" && !Array.isArray(payload) ? (payload as Record<string, unknown>) : null;
  const raw = Array.isArray(payload) ? payload : (box?.sessions ?? box?.suggestions ?? box?.items ?? []);
  const notice = typeof box?.aviso === "string" ? box.aviso : "";
  if (!Array.isArray(raw)) return { sessions: [], notice };
  const sessions = raw
    .filter((s) => s && typeof s === "object")
    .map((s) => ({ ...(s as LongCutSession), start: Number((s as LongCutSession).start), end: Number((s as LongCutSession).end) }))
    .filter((s) => Number.isFinite(s.start) && Number.isFinite(s.end) && s.end > s.start);
  return { sessions, notice };
}

// ---------------------------------------------------------------------------- mídia
const bust = (v?: string | number | null) => (v ? `?v=${encodeURIComponent(String(v))}` : "");
export const media = {
  clipFile: (id: number, v?: string | null) => `/api/clips/${id}/file${bust(v)}`,
  clipCover: (id: number, v?: string | null) => `/api/clips/${id}/cover${bust(v)}`,
  clipDownload: (id: number) => `/api/clips/${id}/file?download=true`,
  coverDownload: (id: number) => `/api/clips/${id}/cover?download=true`,
  clipSrt: (id: number) => `/api/clips/${id}/srt`,
  videoFile: (id: number) => `/api/videos/${id}/file`,
  videoPoster: (id: number) => `/api/videos/${id}/poster`,
  projectLogo: (id: number, v?: string | number) => `/api/projects/${id}/logo${bust(v)}`,
  publicationExport: (id: number) => `/api/publications/${id}/export`,
};

// ---------------------------------------------------------------------------- upload de vídeo (corpo bruto, com progresso)
export interface UploadParams {
  project_id: number;
  filename: string;
  rights_confirmed: boolean;
  title?: string;
  game?: string;
  allow_duplicate?: boolean;
}
export function uploadVideo(params: UploadParams, file: File, onProgress: (loaded: number, total: number) => void) {
  const xhr = new XMLHttpRequest();
  const promise = new Promise<Video>((resolve, reject) => {
    xhr.open("POST", "/api/videos/upload" + qs({ ...params }));
    xhr.withCredentials = true;
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded, e.total);
    };
    xhr.onload = () => {
      let payload: unknown = null;
      try {
        payload = JSON.parse(xhr.responseText);
      } catch {
        payload = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(payload as Video);
      } else {
        if (xhr.status === 401) onUnauthorized?.();
        reject(new ApiError(xhr.status, detailFrom(payload, xhr.status)));
      }
    };
    xhr.onerror = () => reject(new ApiError(0, "A conexão caiu durante o envio. Tente de novo."));
    xhr.onabort = () => reject(new ApiError(-1, "Envio cancelado."));
    xhr.send(file);
  });
  return { promise, abort: () => xhr.abort() };
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail;
  if (err instanceof Error && err.message) return err.message;
  return "Algo deu errado. Tente de novo.";
}
