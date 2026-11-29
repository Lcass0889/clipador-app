import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { ApiError, api, errorMessage, media, type Clip, type Signals, type Transcript, type Video } from "../api";
import { ClipCard } from "../components/ClipCard";
import { Dialog } from "../components/Dialog";
import { VideoAiRedoDialog } from "../components/AiTools";
import { useConfirm, useToast } from "../components/Feedback";
import { Icon } from "../components/Icon";
import { JobList, VideoStatusBadge } from "../components/status";
import { Timeline, type TimelineRange } from "../components/Timeline";
import {
  Badge,
  Button,
  ButtonLink,
  CountedField,
  Checkbox,
  Empty,
  Field,
  IconButton,
  LoadError,
  Loading,
  Notice,
  NumberInput,
  PageHeader,
  Panel,
  Progress,
  Segmented,
  Select,
  Skeleton,
  TextInput,
} from "../components/ui";
import { GAME_SOURCE, LANGUAGES, clamp, fmtBytes, fmtClock, fmtClockPrecise, fmtPercent, languageLabel, round } from "../format";
import { optionsFrom, useMeta } from "../hooks/context";
import { useBusy } from "../hooks/useBusy";
import { usePolling } from "../hooks/usePolling";
import { ChatPanel } from "./video/ChatPanel";
import { TwitchClipsPanel } from "./video/TwitchClipsPanel";
import { LongCutDialog } from "./video/LongCutDialog";

// Fatia do progresso total que cabe a cada etapa (igual ao backend, para preencher a etapa atual).
const STAGE_WEIGHT: Record<string, [number, number]> = {
  ingest: [0, 0.04],
  transcribe: [0.04, 0.44],
  analyze: [0.44, 0.74],
  select: [0.74, 0.86],
  render: [0.86, 1],
};

function stageFill(video: Video, i: number, current: number) {
  const allDone = video.status === "ready";
  const stopped = video.status === "failed" || video.status === "cancelled";
  const isCurrent = !allDone && i === current;
  const done = allDone || i < current;
  const [lo, hi] = STAGE_WEIGHT[video.stages[i].key] ?? [0, 1];
  const fill = done ? 1 : isCurrent && !stopped ? clamp((video.progress - lo) / (hi - lo || 1), 0.04, 1) : isCurrent ? 1 : 0;
  const state = done ? "done" : isCurrent ? (stopped ? "error" : "active") : "pending";
  return { isCurrent, done, fill, state };
}

function StageStepper({ video }: { video: Video }) {
  const current = Math.max(
    0,
    video.stages.findIndex((s) => s.key === video.stage),
  );
  return (
    <ol className="stages">
      {video.stages.map((stage, i) => {
        const { isCurrent, done, fill, state } = stageFill(video, i, current);
        return (
          <li key={stage.key} className={`stage is-${state}`} aria-current={isCurrent ? "step" : undefined}>
            <span className="stage-bar">
              <span className="stage-fill" style={{ transform: `scaleX(${fill})` }} />
            </span>
            <span className="stage-label">
              {done && <Icon name="check" size={13} />}
              {state === "error" && <Icon name="alert" size={13} />}
              <span className="clamp-1">{stage.label}</span>
              {state === "active" && <span className="mono stage-pct">{fmtPercent(fill)}</span>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

type ClipFilter = "all" | "pending" | "approved" | "rejected";
const FILTER_KEY = "clipador.video.cortes.filtro";
function readClipFilter(): ClipFilter {
  try {
    const stored = window.localStorage.getItem(FILTER_KEY);
    return stored === "pending" || stored === "approved" || stored === "rejected" ? stored : "all";
  } catch {
    return "all";
  }
}

function ManualClipDialog({ video, initialStart, onClose, onCreated }: { video: Video; initialStart: number; onClose: () => void; onCreated: (clip: Clip) => void }) {
  const meta = useMeta();
  const [start, setStart] = useState(round(clamp(initialStart, 0, Math.max(0, video.duration - 3)), 1));
  const [end, setEnd] = useState(round(Math.min(video.duration, initialStart + 30), 1));
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState("jogada");
  const [hook, setHook] = useState("");
  const [render, setRender] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const player = useRef<HTMLVideoElement>(null);
  const length = end - start;
  const problem = length < 3 ? "O corte precisa ter pelo menos 3 segundos." : length > 180 ? "O corte pode ter no máximo 3 minutos." : null;

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      onCreated(await api.createClip(video.id, { start, end, title: title.trim(), kind, hook_text: hook.trim(), render }));
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };
  const now = () => round(player.current?.currentTime ?? 0, 1);

  return (
    <Dialog
      title="Criar corte manual"
      onClose={onClose}
      locked={busy}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            Voltar
          </Button>
          <Button variant="primary" busy={busy} disabled={problem != null} onClick={submit}>
            Criar corte
          </Button>
        </>
      }
    >
      <div className="stack">
        {error && <Notice tone="danger">{error}</Notice>}
        {video.has_file && (
          <div className="stack-sm">
            <video
              ref={player}
              className="source-player"
              src={media.videoFile(video.id)}
              controls
              controlsList="nodownload"
              disablePictureInPicture
              preload="metadata"
              onLoadedMetadata={(e) => {
                e.currentTarget.currentTime = start;
              }}
            />
            <div className="row">
              <Button size="sm" className="btn-mark" onClick={() => setStart(Math.min(now(), Math.max(0, video.duration - 3)))}>
                Marcar início aqui
              </Button>
              <Button size="sm" className="btn-mark" onClick={() => setEnd(Math.max(now(), 0.1))}>
                Marcar fim aqui
              </Button>
            </div>
          </div>
        )}
        <div className="grid-3">
          <Field label="Início" hint={<span className="field-hint-2">em segundos</span>}>
            <span className="input-affix">
              <NumberInput value={start} onChange={setStart} min={0} max={Math.max(0, video.duration)} step={0.1} aria-label="Início, em segundos" />
              <span className="input-suffix mono" aria-hidden="true">
                {fmtClockPrecise(start)}
              </span>
            </span>
          </Field>
          <Field label="Fim" hint={<span className="field-hint-2">em segundos</span>}>
            <span className="input-affix">
              <NumberInput value={end} onChange={setEnd} min={0} max={Math.max(0, video.duration)} step={0.1} aria-label="Fim, em segundos" />
              <span className="input-suffix mono" aria-hidden="true">
                {fmtClockPrecise(end)}
              </span>
            </span>
          </Field>
          <Field label="Duração" hint={<span className="field-hint-2">{problem ? <span className="text-danger">{problem}</span> : "Entre 3 s e 3 min."}</span>}>
            <input className="input input-num duration-out mono" readOnly value={`${round(Math.max(0, length), 1).toLocaleString("pt-BR")} s`} aria-label="Duração do corte" />
          </Field>
        </div>
        <div className="grid-2">
          <Field label="Título de trabalho">
            <TextInput value={title} onChange={setTitle} maxLength={300} placeholder="Corte manual" />
          </Field>
          <Field label="Tipo de momento" hint="Define o perfil de edição usado no corte.">
            <Select value={kind} onChange={setKind} options={optionsFrom(meta.kinds)} />
          </Field>
        </div>
        <CountedField label="Texto de gancho (opcional)" value={hook} onChange={setHook} max={60} hint="Aparece nos primeiros segundos do corte." />
        <Checkbox label="Renderizar logo depois de criar" checked={render} onChange={setRender} />
      </div>
    </Dialog>
  );
}

function TranscriptPanel({ videoId, onSeek }: { videoId: number; onSeek: (t: number) => void }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Transcript | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || data) return;
    let cancelled = false;
    api.transcript(videoId).then(
      (t) => !cancelled && setData(t),
      (e) => !cancelled && setError(errorMessage(e)),
    );
    return () => {
      cancelled = true;
    };
  }, [open, data, videoId]);

  return (
    <details className="panel fold" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>
        <Icon name="chevron-right" size={14} className="fold-chevron" />
        <h2>Transcrição</h2>
        <span className="fold-note">{data ? (data.segments.length === 1 ? "1 trecho de fala" : `${data.segments.length} trechos de fala`) : "Abra para carregar"}</span>
      </summary>
      <div className="fold-body">
        {error ? (
          <Notice tone="danger">{error}</Notice>
        ) : !data ? (
          <Loading />
        ) : data.segments.length === 0 ? (
          <p className="muted">Ainda não há transcrição (o vídeo não tem fala ou a etapa de transcrição não terminou).</p>
        ) : (
          <>
            <p className="small muted">
              Idioma detectado: {languageLabel(data.language)}
              {data.language_probability ? ` (confiança ${fmtPercent(data.language_probability)})` : ""}
              {data.model ? `, modelo ${data.model}` : ""}. Clique em um tempo para ir até ele no vídeo original.
            </p>
            <ol className="transcript">
              {data.segments.map((s, i) => (
                <li key={i}>
                  <button type="button" className="link-btn mono" onClick={() => onSeek(s.start)}>
                    {fmtClock(s.start)}
                  </button>
                  <span>{s.text}</span>
                </li>
              ))}
            </ol>
          </>
        )}
      </div>
    </details>
  );
}

function GameAndLanguage({ video, onChanged }: { video: Video; onChanged: () => void }) {
  const busy = useBusy();
  const confirm = useConfirm();
  const [game, setGame] = useState(video.game);
  const [language, setLanguage] = useState(video.language.slice(0, 2));
  useEffect(() => setGame(video.game), [video.game]);
  useEffect(() => setLanguage(video.language.slice(0, 2)), [video.language]);
  const langOptions = { ...LANGUAGES, ...(language && !LANGUAGES[language] ? { [language]: language } : {}) };
  const langChanged = language !== video.language.slice(0, 2);

  const retranscribe = async () => {
    const ok = await confirm({
      title: "Transcrever de novo",
      message: `Refaz a transcrição em ${languageLabel(language)}, depois a análise e a seleção. Cortes ainda não renderizados nem aprovados são substituídos.`,
      confirmLabel: "Transcrever de novo",
    });
    if (ok) void busy.run("lang", () => api.reprocessVideo(video.id, "transcribe", language), "Transcrição colocada na fila.").then(onChanged);
  };

  return (
    <div className="stack game-form">
      {video.game_source === "ai" && video.game && (
        <Notice
          tone="warn"
          title={`A IA sugeriu o jogo “${video.game}”. Está certo?`}
          action={
            <Button
              size="sm"
              variant="primary"
              busy={busy.is("confirm")}
              onClick={() => busy.run("confirm", () => api.patchVideo(video.id, { game: video.game }), "Jogo confirmado.").then(onChanged)}
            >
              Confirmar
            </Button>
          }
        >
          {video.summary.game_evidence || "Confirme ou corrija abaixo: o jogo define quais referências e perfis de edição são usados."}
        </Notice>
      )}
      <div className="grid-2">
        <Field
          label="Jogo"
          hint={
            video.game
              ? `Origem: ${GAME_SOURCE[video.game_source] ?? "não informada"}${video.game_source !== "manual" && video.game_confidence ? ` (confiança ${fmtPercent(video.game_confidence)})` : ""}.`
              : "Não identificado. Informe o jogo para pesquisar referências específicas."
          }
        >
          <span className="chips-add">
            <TextInput value={game} onChange={setGame} maxLength={160} aria-label="Jogo" />
            <Button
              size="sm"
              busy={busy.is("game")}
              disabled={game.trim() === video.game}
              onClick={() =>
                busy.run("game", () => api.patchVideo(video.id, { game: game.trim() }), "Jogo atualizado. Use “Refazer seleção” para aplicar aos cortes.").then(onChanged)
              }
            >
              Salvar
            </Button>
          </span>
        </Field>
        <Field
          label="Idioma da fala"
          hint={
            video.language ? (video.language_confidence ? `Detectado na transcrição (confiança ${fmtPercent(video.language_confidence)}).` : undefined) : "Ainda não detectado."
          }
        >
          <span className="chips-add">
            <Select value={language} onChange={setLanguage} aria-label="Idioma da fala">
              {!language && <option value="">Não detectado</option>}
              {Object.entries(langOptions).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </Select>
            <Button
              size="sm"
              busy={busy.is("lang-save")}
              disabled={!langChanged || !language}
              onClick={() => busy.run("lang-save", () => api.patchVideo(video.id, { language }), "Idioma atualizado.").then(onChanged)}
            >
              Salvar
            </Button>
          </span>
        </Field>
      </div>
      {video.has_file && video.status !== "processing" && language && (
        <p className="small muted">
          A transcrição saiu no idioma errado?{" "}
          <button type="button" className="link-btn" onClick={retranscribe} disabled={busy.is("lang")}>
            Transcrever de novo em {languageLabel(language)}
          </button>
        </p>
      )}
    </div>
  );
}

export function VideoDetailPage() {
  const id = Number(useParams().id);
  const navigate = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const busy = useBusy();
  const processingRef = useRef(false);
  const player = useRef<HTMLVideoElement>(null);
  const [signals, setSignals] = useState<Signals | null>(null);
  const [cursor, setCursor] = useState<number | null>(null);
  const [manualOpen, setManualOpen] = useState(false);
  const [longOpen, setLongOpen] = useState(false);
  const [aiOpen, setAiOpen] = useState(false);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [filter, setFilterState] = useState<ClipFilter>(readClipFilter);
  const [projectName, setProjectName] = useState("");
  const setFilter = (next: ClipFilter) => {
    setFilterState(next);
    try {
      window.localStorage.setItem(FILTER_KEY, next);
    } catch {
      /* sem armazenamento local: o filtro vale só nesta visita */
    }
  };

  const video = usePolling(() => api.video(id), [id], {
    active: (v) => v.status === "processing" || v.status === "queued" || (v.jobs ?? []).some((j) => j.status === "queued" || j.status === "running"),
  });
  const clips = usePolling(() => api.clips({ video_id: id }), [id], {
    active: (list) => processingRef.current || list.some((c) => c.status === "rendering"),
  });
  const v = video.data;
  processingRef.current = v?.status === "processing";

  // nome do projeto, para a linha de dados do cabeçalho
  const projectId = v?.project_id;
  useEffect(() => {
    if (projectId == null) return;
    let cancelled = false;
    api.projects().then(
      (list) => !cancelled && setProjectName(list.find((p) => p.id === projectId)?.name ?? ""),
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  // a curva de intensidade existe depois da etapa de análise
  const analyzed = !!v && (v.status === "ready" || ["select", "render", "done"].includes(v.stage));
  useEffect(() => {
    setSignals(null);
    if (!analyzed) return;
    let cancelled = false;
    api.signals(id, 1200).then(
      (s) => !cancelled && setSignals(s),
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, [id, analyzed]);

  // quando o processamento termina, a lista de cortes muda
  const reloadClips = clips.reload;
  const status = v?.status;
  const stage = v?.stage;
  useEffect(() => {
    if (status) void reloadClips();
  }, [status, stage, reloadClips]);

  const ranges = useMemo<TimelineRange[]>(
    () =>
      (clips.data ?? []).map((c) => ({
        id: c.id,
        start: c.start,
        end: c.end,
        label: c.title || `Corte ${c.id}`,
        to: `/clips/${c.id}`,
        tone: c.approval === "approved" ? "approved" : c.approval === "rejected" ? "rejected" : "default",
      })),
    [clips.data],
  );

  if (!v) {
    if (video.errorStatus === 404) {
      return (
        <Empty title="Este vídeo não existe" action={<ButtonLink to="/biblioteca" variant="primary">Ir para a Biblioteca</ButtonLink>}>
          Ele pode ter sido apagado. Os vídeos que existem estão na Biblioteca.
        </Empty>
      );
    }
    return video.error ? <LoadError message={video.error} onRetry={video.reload} /> : <Loading />;
  }

  const reload = () => {
    void video.reload();
    void clips.reload();
  };
  const seek = (t: number) => {
    if (player.current) {
      player.current.currentTime = t;
      player.current.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
    setCursor(t);
  };
  const processing = v.status === "processing" || v.status === "queued";
  const stopped = v.status === "failed" || v.status === "cancelled";

  const retry = async () => {
    const last = (v.jobs ?? []).find((j) => j.type.startsWith("video."));
    // Parou na renderização (ou depois dela): retoma só os renders interrompidos. Refazer a seleção aqui
    // trocaria, sem aviso, os cortes ainda não renderizados, inclusive os manuais e os já editados.
    const stageKey = (["ingest", "transcribe", "analyze", "select"] as const).find((s) => s === v.stage) ?? "render";
    const flow = { reselect: false };
    await busy.run<unknown>(
      "retry",
      () =>
        last && (last.status === "failed" || last.status === "cancelled")
          ? api.retryJob(last.id)
          : api.reprocessVideo(v.id, stageKey).catch((err: unknown) => {
              // servidor que ainda não retoma renders recusa a etapa (422): resta refazer a seleção, que pede confirmação
              if (stageKey !== "render" || !(err instanceof ApiError) || err.status !== 422) throw err;
              flow.reselect = true;
            }),
      () => (flow.reselect ? null : "Processamento retomado."),
    );
    if (flow.reselect) await reselect();
    else reload();
  };
  const reselect = async () => {
    const ok = await confirm({
      title: "Refazer seleção",
      message:
        "A seleção de momentos roda de novo com as preferências atuais do projeto. Cortes ainda não renderizados nem aprovados são substituídos; os renderizados e os aprovados são mantidos.",
      confirmLabel: "Refazer seleção",
    });
    if (ok) void busy.run("reselect", () => api.reprocessVideo(v.id, "select"), "Nova seleção colocada na fila.").then(reload);
  };
  const cancel = async () => {
    const ok = await confirm({
      title: "Cancelar processamento",
      message: "As etapas em andamento deste vídeo são interrompidas. Você pode retomar depois.",
      confirmLabel: "Cancelar processamento",
      danger: true,
    });
    if (ok) void busy.run("cancel", () => api.cancelVideo(v.id), "Processamento cancelado.").then(reload);
  };
  const remove = async () => {
    const ok = await confirm({
      title: "Excluir vídeo",
      message: `Exclui “${v.title}”, a transcrição, a análise e todos os cortes deste vídeo. Publicações já feitas continuam nas plataformas. ${v.source_type === "local" ? "O arquivo original, que está fora da pasta do Clipador, não é apagado." : "O arquivo enviado também é apagado."}`,
      confirmLabel: "Excluir vídeo",
      danger: true,
    });
    if (!ok) return;
    const done = await busy.run("delete", () => api.deleteVideo(v.id), "Vídeo excluído.");
    if (done) navigate("/biblioteca");
  };
  const rename = async () => {
    const title = (renaming ?? "").trim();
    if (!title || title === v.title) return setRenaming(null);
    await busy.run("rename", () => api.patchVideo(v.id, { title }), "Título atualizado.");
    setRenaming(null);
    void video.reload();
  };

  const sel = v.summary.selection;
  const clipList = clips.data ?? [];
  const ready = v.status === "ready";
  const clipCounts = {
    pending: clipList.filter((c) => c.approval === "pending").length,
    approved: clipList.filter((c) => c.approval === "approved").length,
    rejected: clipList.filter((c) => c.approval === "rejected").length,
  };
  const shownClips = filter === "all" ? clipList : clipList.filter((c) => c.approval === filter);
  const canCreate = analyzed && v.has_file;
  // um amarelo por tela: "Criar corte manual" só é a ação principal quando o vídeo ainda não tem corte
  const manualPrimary = !!clips.data && clipList.length === 0 && canCreate && !processing;
  const aiGame = v.game_source === "ai" && !!v.game;
  const curveNote = `A curva combina volume, ataques de som, movimento e trocas de cena${signals?.chat ? ", mais a atividade do chat da live" : ""}. É uma medida do Clipador.`;
  const jobCount = (v.jobs ?? []).length;

  const factsLine = (
    <>
      {v.duration > 0 && <span className="mono">{fmtClock(v.duration)}</span>}
      {v.width > 0 && v.height > 0 && (
        <span className="mono">
          {v.width}×{v.height}
        </span>
      )}
      {v.size_bytes > 0 && <span className="mono">{fmtBytes(v.size_bytes)}</span>}
    </>
  );

  const processingBody = (
    <div className="stack">
      <StageStepper video={v} />
      {stopped && (
        <Notice
          tone={v.status === "failed" ? "danger" : "warn"}
          title={v.status === "failed" ? "O processamento falhou" : "Processamento cancelado"}
          action={
            <Button size="sm" icon="refresh" busy={busy.is("retry")} onClick={retry}>
              Tentar de novo
            </Button>
          }
        >
          {v.error || "Sem detalhes."}
        </Notice>
      )}
      {sel?.aviso && (
        <Notice tone="warn" title="Sobre a seleção">
          {sel.aviso}
        </Notice>
      )}
      {v.summary.research && (
        <Notice tone="info" title="Referências">
          {v.summary.research}
        </Notice>
      )}
      {sel && !sel.aviso && sel.ia && (
        <p className="small muted">
          Seleção feita com IA (<code className="mono model-id">{sel.provedor}</code>) e sinais de áudio e imagem; <span className="mono">{sel.picos ?? 0}</span> picos de
          intensidade considerados.
        </p>
      )}
      <dl className="kv small video-facts">
        <dt>Arquivo</dt>
        <dd className="break">
          {v.original_filename || v.source_url || "—"} {v.size_bytes > 0 && <span className="muted mono">({fmtBytes(v.size_bytes)})</span>}
        </dd>
        <dt>Origem</dt>
        <dd>{v.source_type === "upload" ? "Enviado pelo painel" : v.source_type === "url" ? "Importado por link direto" : "Caminho local neste computador"}</dd>
        {v.duration > 0 && (
          <>
            <dt>Formato</dt>
            <dd className="mono">
              {fmtClock(v.duration)}, {v.width}×{v.height}, {v.fps > 0 ? `${round(v.fps, 2).toLocaleString("pt-BR")} qps` : "taxa de quadros variável"}{v.has_audio ? "" : ", sem áudio"}
            </dd>
          </>
        )}
        {v.facecam && (
          <>
            <dt>Facecam</dt>
            <dd>
              {v.facecam.manual
                ? "Área definida por você"
                : v.facecam.project
                  ? "Câmera marcada no projeto (vale para todas as lives dele)"
                  : "Detectada automaticamente (estimativa, ajustável no editor do corte)"}
            </dd>
          </>
        )}
      </dl>
    </div>
  );

  // pronto: o processamento recolhe numa linha; antes disso fica aberto no topo, com o progresso
  const processingSection = ready ? (
    <details className="panel fold" open={!!sel?.aviso}>
      <summary>
        <Icon name="chevron-right" size={14} className="fold-chevron" />
        <h2>Processamento</h2>
        <VideoStatusBadge video={v} />
        <span className="fold-note meta-line">
          <span>{v.stages.length} etapas concluídas</span>
          {factsLine}
        </span>
      </summary>
      <div className="fold-body">{processingBody}</div>
    </details>
  ) : (
    <Panel
      title={
        <>
          Processamento <VideoStatusBadge video={v} />
        </>
      }
      actions={
        <>
          {processing && <span className="mono soft">{fmtPercent(v.progress)}</span>}
          {processing && (
            <Button size="sm" busy={busy.is("cancel")} onClick={cancel}>
              Cancelar processamento
            </Button>
          )}
        </>
      }
    >
      {processingBody}
    </Panel>
  );

  const gameSection = ready ? (
    <details key="game" className="panel fold" open={aiGame}>
      <summary>
        <Icon name="chevron-right" size={14} className="fold-chevron" />
        <h2>Jogo e idioma</h2>
        {aiGame && <Badge tone="warn">Confirme o jogo</Badge>}
        <span className="fold-note meta-line">
          <span>{v.game || "jogo não identificado"}</span>
          <span>{v.language ? languageLabel(v.language) : "idioma não detectado"}</span>
        </span>
      </summary>
      <div className="fold-body">
        <GameAndLanguage video={v} onChanged={reload} />
      </div>
    </details>
  ) : (
    <Panel key="game" title="Jogo e idioma">
      <GameAndLanguage video={v} onChanged={reload} />
    </Panel>
  );

  const clipsSection = (
    <section className="stack video-clips" aria-labelledby="video-clips-title">
      <div className="section-head">
        <h2 id="video-clips-title">Cortes {clipList.length > 0 && <span className="tab-count">{clipList.length}</span>}</h2>
        {clipList.length > 0 && (
          <Segmented
            label="Filtrar cortes"
            value={filter}
            onChange={setFilter}
            options={[
              { value: "all", label: "Todos" },
              { value: "pending", label: "Aguardando revisão", count: clipCounts.pending },
              { value: "approved", label: "Aprovados", count: clipCounts.approved },
              { value: "rejected", label: "Rejeitados", count: clipCounts.rejected },
            ]}
          />
        )}
      </div>
      {clips.error && !clips.data ? (
        <LoadError message={clips.error} onRetry={clips.reload} />
      ) : !clips.data ? (
        <Skeleton variant="clips" count={3} />
      ) : clipList.length === 0 ? (
        <Empty
          title={processing ? "Os cortes aparecem aqui quando a seleção terminar" : "Nenhum corte neste vídeo"}
          icon="scissors"
          action={
            !processing && canCreate ? (
              <Button icon="scissors" onClick={() => setManualOpen(true)}>
                Criar corte manual
              </Button>
            ) : undefined
          }
        >
          {processing ? (
            <Progress value={v.progress} label="Processamento do vídeo" />
          ) : (
            "A análise não encontrou trechos dentro das regras do projeto. Ajuste as preferências em Projetos e refaça a seleção, ou crie um corte manualmente."
          )}
        </Empty>
      ) : shownClips.length === 0 ? (
        <Empty
          compact
          title="Nenhum corte neste filtro."
          action={
            <Button size="sm" variant="ghost" onClick={() => setFilter("all")}>
              Ver todos os cortes
            </Button>
          }
        />
      ) : (
        <div className="clip-grid">
          {shownClips.map((c) => (
            <ClipCard key={c.id} clip={c} onChanged={reload} />
          ))}
        </div>
      )}
    </section>
  );

  return (
    <div className="stack-lg">
      <div className="stack video-head">
        <PageHeader
          back={{ to: "/biblioteca", label: "Biblioteca" }}
          title={
            renaming != null ? (
              <span className="rename">
                <TextInput value={renaming} onChange={setRenaming} aria-label="Título do vídeo" maxLength={300} autoFocus onKeyDown={(e) => e.key === "Enter" && rename()} />
                <Button size="sm" variant="primary" busy={busy.is("rename")} onClick={rename}>
                  Salvar
                </Button>
                <Button size="sm" onClick={() => setRenaming(null)}>
                  Voltar
                </Button>
              </span>
            ) : (
              <span className="break">{v.title}</span>
            )
          }
          meta={renaming == null && <IconButton icon="edit" label="Renomear vídeo" onClick={() => setRenaming(v.title)} />}
          description={
            <span className="meta-line video-meta">
              {factsLine}
              {(v.original_filename || v.source_url) && (
                <span className="video-file" title={v.original_filename || v.source_url}>
                  {v.original_filename || v.source_url}
                </span>
              )}
              {projectName && <span>{projectName}</span>}
            </span>
          }
        />

        <div className="video-bar">
          <Button
            icon="scissors"
            variant={manualPrimary ? "primary" : "default"}
            onClick={() => setManualOpen(true)}
            disabled={!canCreate}
            title={!analyzed ? "Disponível depois da análise do vídeo" : undefined}
          >
            Criar corte manual
          </Button>
          <Button
            icon="film"
            onClick={() => setLongOpen(true)}
            disabled={!canCreate}
            title={
              !analyzed
                ? "Disponível depois da análise do vídeo"
                : !v.has_file
                  ? "O arquivo original não está mais disponível"
                  : "Vídeo horizontal 16:9 com uma sessão inteira da live, para o YouTube"
            }
          >
            Criar corte longo
          </Button>
          <span className="video-bar-sep" aria-hidden="true" />
          <Button icon="refresh" busy={busy.is("reselect")} onClick={reselect} disabled={processing || !canCreate}>
            Refazer seleção
          </Button>
          <Button
            icon="spark"
            onClick={() => setAiOpen(true)}
            disabled={processing || !canCreate}
            title="A IA escolhe os momentos de novo. Mostra o custo estimado antes de confirmar; aprovados e publicados ficam como estão."
          >
            Refazer com IA
          </Button>
          <span className="video-bar-grow" />
          <Button variant="danger" icon="trash" busy={busy.is("delete")} onClick={remove}>
            Excluir
          </Button>
        </div>
      </div>

      {!v.has_file && v.source_type !== "url" && (
        <Notice tone="warn">O arquivo original não está mais disponível neste computador. Os cortes já renderizados continuam, mas não dá para criar nem renderizar novos.</Notice>
      )}

      {aiOpen && <VideoAiRedoDialog videoId={v.id} onClose={() => setAiOpen(false)} onDone={reload} />}

      {processingSection}

      {!ready && gameSection}

      {clipsSection}

      <details className="panel fold" open>
        <summary>
          <Icon name="chevron-right" size={14} className="fold-chevron" />
          <h2>Vídeo original e intensidade</h2>
          {signals && signals.peaks.length > 0 && (
            <span className="fold-note">
              <span className="mono">{signals.peaks.length}</span> {signals.peaks.length === 1 ? "pico detectado" : "picos detectados"}
            </span>
          )}
        </summary>
        <div className="fold-body">
          <div className={`source-grid ${v.has_file && analyzed ? "" : "is-single"}`}>
            <div className="source-curve">
              {!analyzed ? (
                <p className="muted">A curva aparece quando a etapa de análise de áudio e imagem terminar.</p>
              ) : !signals ? (
                <Loading />
              ) : signals.curve.length < 2 ? (
                <p className="muted">Sem dados de intensidade para este vídeo.</p>
              ) : (
                <div className="stack-sm">
                  <Timeline
                    label="Curva de intensidade do vídeo com picos e cortes"
                    duration={signals.duration || v.duration}
                    curve={signals.curve}
                    peaks={signals.peaks}
                    ranges={ranges}
                    cursor={cursor}
                    onSeek={v.has_file ? seek : undefined}
                    height={132}
                  />
                  <ul className="tl-legend">
                    <li>
                      <span className="legend-key legend-peak" /> pico detectado
                    </li>
                    <li>
                      <span className="legend-key" /> corte
                    </li>
                    <li>
                      <span className="legend-key legend-approved" /> corte aprovado
                    </li>
                    <li className="tl-legend-help" title={curveNote}>
                      <Icon name="info" size={12} />
                      <span aria-hidden="true">como a curva é medida</span>
                      <span className="sr-only">{curveNote}</span>
                    </li>
                  </ul>
                </div>
              )}
            </div>
            {v.has_file && analyzed && (
              <div className="source-wrap">
                <video
                  ref={player}
                  className="source-player"
                  src={media.videoFile(v.id)}
                  controls
                  controlsList="nodownload"
                  disablePictureInPicture
                  preload="metadata"
                  onTimeUpdate={(e) => setCursor(e.currentTarget.currentTime)}
                />
              </div>
            )}
          </div>
        </div>
      </details>

      {ready && gameSection}

      <ChatPanel video={v} canReselect={analyzed && v.has_file && !processing} onChanged={reload} onReselect={() => void reselect()} />
      <TwitchClipsPanel video={v} canReselect={analyzed && v.has_file && !processing} onChanged={reload} onReselect={() => void reselect()} />

      <TranscriptPanel key={v.id} videoId={v.id} onSeek={seek} />

      {jobCount > 0 && (
        <details className="panel fold">
          <summary>
            <Icon name="chevron-right" size={14} className="fold-chevron" />
            <h2>Tarefas deste vídeo</h2>
            <span className="fold-note">
              <span className="mono">{jobCount}</span> {jobCount === 1 ? "tarefa" : "tarefas"}
            </span>
          </summary>
          <div className="fold-body">
            <JobList jobs={v.jobs ?? []} onChanged={reload} />
          </div>
        </details>
      )}

      {longOpen && (
        <LongCutDialog
          video={v}
          playerTime={player.current?.currentTime ?? 0}
          onClose={() => setLongOpen(false)}
          onCreated={(clip, rendering) => {
            setLongOpen(false);
            toast.ok(rendering ? "Corte longo criado. O render já está na fila." : "Corte longo criado.");
            if (clip?.id) navigate(`/clips/${clip.id}`);
            else reload();
          }}
        />
      )}

      {manualOpen && (
        <ManualClipDialog
          video={v}
          initialStart={player.current?.currentTime ?? 0}
          onClose={() => setManualOpen(false)}
          onCreated={(clip) => {
            toast.ok("Corte criado.");
            navigate(`/clips/${clip.id}`);
          }}
        />
      )}
    </div>
  );
}
